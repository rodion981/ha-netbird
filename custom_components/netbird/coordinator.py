"""Coordinated NetBird peer refresh."""

from __future__ import annotations

import asyncio
import logging
from abc import abstractmethod
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import override

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import (
    NetBirdApiClient,
    NetBirdAuthenticationError,
    NetBirdDataError,
    NetBirdPermissionError,
    NetBirdRateLimitError,
    NetBirdUpdateError,
)
from .const import DOMAIN, PEER_UPDATE_INTERVAL_SECONDS
from .models import NetBirdPeer

_LOGGER = logging.getLogger(__name__)

_FAILURE_MESSAGES = {
    "insufficient_permissions": "NetBird permission denied",
    "invalid_response": "NetBird response is invalid",
    "endpoint_unavailable": "NetBird endpoint is unavailable",
    "cannot_connect": "NetBird connection failed",
    "unknown": "Unexpected NetBird failure",
}


class NetBirdRefreshError(UpdateFailed):
    """A translated, secret-safe coordinator failure."""

    translation_domain = DOMAIN

    def __init__(self, reason: str, *, retry_after: float | None = None) -> None:
        """Initialize with a safe reason, never an API exception message."""
        super().__init__(_FAILURE_MESSAGES[reason], retry_after=retry_after)
        self.translation_key = reason


class NetBirdCoordinator[SnapshotT](DataUpdateCoordinator[SnapshotT]):
    """Own requests equally for scheduled and manually requested refreshes."""

    _active_request: asyncio.Task[SnapshotT] | None = None

    def _unloading(self) -> bool:
        return self._shutdown_requested or (
            self.config_entry is not None
            and self.config_entry.state is ConfigEntryState.UNLOAD_IN_PROGRESS
        )

    @override
    async def _async_update_data(self) -> SnapshotT:
        if self._unloading():
            raise asyncio.CancelledError

        request = self._active_request = asyncio.create_task(self._async_fetch_data())
        try:
            result = await request
        except Exception:
            if self._unloading():
                raise asyncio.CancelledError from None
            raise
        finally:
            self._active_request = None
        if self._unloading():
            raise asyncio.CancelledError
        return result

    @abstractmethod
    async def _async_fetch_data(self) -> SnapshotT:
        """Fetch and normalize one coordinator snapshot."""

    @override
    async def async_shutdown(self) -> None:
        await super().async_shutdown()
        if (request := self.async_cancel_request()) is not None:
            await asyncio.gather(request, return_exceptions=True)

    @callback
    def async_cancel_request(self) -> asyncio.Task[SnapshotT] | None:
        """Cancel an active fetch immediately and return the task for draining."""
        if (request := self._active_request) is None or request.done():
            return None
        if not request.cancelling():
            request.cancel()
        return request


class NetBirdPeerCoordinator(NetBirdCoordinator[tuple[NetBirdPeer, ...]]):
    """Fetch one authoritative peer list for all consumers of an entry."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: NetBirdApiClient
    ) -> None:
        """Configure one fixed-interval poll per config entry."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=PEER_UPDATE_INTERVAL_SECONDS),
            always_update=False,
        )
        self._client = client
        self.visibility_incomplete = False
        self._indexed_peers: tuple[NetBirdPeer, ...] | None = None
        self._peers_by_id: dict[str, NetBirdPeer] = {}
        self.last_successful_refresh: datetime | None = None
        self._successful_refresh_listeners: set[
            Callable[[tuple[NetBirdPeer, ...]], None]
        ] = set()

    def peer_by_id(self, peer_id: str) -> NetBirdPeer | None:
        """Build one index per immutable peer snapshot, including manual updates."""
        if self._indexed_peers is not self.data:
            self._peers_by_id = {peer.id: peer for peer in self.data}
            self._indexed_peers = self.data
        return self._peers_by_id.get(peer_id)

    @callback
    def async_add_successful_refresh_listener(
        self, update_callback: Callable[[tuple[NetBirdPeer, ...]], None]
    ) -> Callable[[], None]:
        """Listen to every successful snapshot, including unchanged data."""
        self._successful_refresh_listeners.add(update_callback)
        return lambda: self._successful_refresh_listeners.discard(update_callback)

    @callback
    @override
    def _async_refresh_finished(self) -> None:
        """Publish every completed successful snapshot, including unchanged data."""
        if not self.last_update_success:
            return
        for update_callback in tuple(self._successful_refresh_listeners):
            update_callback(self.data)

    @override
    async def _async_fetch_data(self) -> tuple[NetBirdPeer, ...]:
        """Fetch peers and map failures without exposing the API payload."""
        try:
            peers = await self._client.async_get_peers()
        except NetBirdAuthenticationError:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from None
        except NetBirdPermissionError:
            raise NetBirdRefreshError("insufficient_permissions") from None
        except NetBirdDataError:
            raise NetBirdRefreshError("invalid_response") from None
        except NetBirdRateLimitError as err:
            raise NetBirdRefreshError(
                "cannot_connect",
                retry_after=err.retry_delay(PEER_UPDATE_INTERVAL_SECONDS),
            ) from None
        except NetBirdUpdateError:
            raise NetBirdRefreshError("cannot_connect") from None
        except Exception:
            raise NetBirdRefreshError("unknown") from None
        self.last_successful_refresh = datetime.now(UTC)
        return peers
