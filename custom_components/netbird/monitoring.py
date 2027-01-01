"""Optional, independently scheduled NetBird monitoring."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any, override

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import (
    NetBirdAuthenticationError,
    NetBirdDataError,
    NetBirdEndpointUnavailableError,
    NetBirdPermissionError,
    NetBirdRateLimitError,
    NetBirdUpdateError,
)
from .const import API_TIMEOUT_SECONDS, DOMAIN
from .coordinator import NetBirdCoordinator, NetBirdRefreshError
from .models import (
    NetBirdAccount,
    NetBirdAccountSettings,
    NetBirdManagementVersion,
    NetBirdProxyClusters,
    NetBirdProxyDomains,
)
from .options import MonitoringOptions

if TYPE_CHECKING:
    from . import NetBirdConfigEntry
    from .api import NetBirdApiClient
    from .coordinator import NetBirdPeerCoordinator

_LOGGER = logging.getLogger(__name__)
MAP_INTERVAL = 15 * 60
SETTINGS_INTERVAL = 6 * 60 * 60
VERSION_INTERVAL = 12 * 60 * 60
PROXY_CLUSTER_INTERVAL = 5 * 60
PROXY_DOMAIN_INTERVAL = 6 * 60 * 60
_MAP_CONCURRENCY = 2
# Allow the scheduled refresh its request timeout before expiring the snapshot.
_SETTINGS_MAX_AGE = timedelta(seconds=SETTINGS_INTERVAL + API_TIMEOUT_SECONDS + 1)


class NetBirdMonitorCoordinator[SnapshotT](NetBirdCoordinator[SnapshotT]):
    """Normalize the outcome of an optional poll."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: NetBirdConfigEntry,
        name: str,
        interval: int,
        fetch: Callable[[], Coroutine[Any, Any, SnapshotT]],
        *,
        access_retry_interval: int | None = None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=name,
            update_interval=timedelta(seconds=interval),
            always_update=False,
        )
        self._interval = interval
        self._fetch = fetch
        self._access_retry_interval = access_retry_interval
        self._retry_at = 0.0
        self._retry_reason = "cannot_connect"

    @override
    async def _async_fetch_data(self) -> SnapshotT:
        if (remaining := self._retry_at - self.hass.loop.time()) > 0:
            raise NetBirdRefreshError(self._retry_reason, retry_after=remaining + 1)
        failure: NetBirdRefreshError | ConfigEntryAuthFailed
        try:
            return await self._fetch()
        except NetBirdAuthenticationError:
            failure = ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            )
        except (NetBirdPermissionError, NetBirdEndpointUnavailableError) as err:
            reason = (
                "insufficient_permissions"
                if isinstance(err, NetBirdPermissionError)
                else "endpoint_unavailable"
            )
            if self._access_retry_interval is None:
                failure = NetBirdRefreshError(reason)
            else:
                self._retry_reason = reason
                self._retry_at = self.hass.loop.time() + self._access_retry_interval
                failure = NetBirdRefreshError(
                    reason, retry_after=self._access_retry_interval + 1
                )
        except NetBirdDataError:
            failure = NetBirdRefreshError("invalid_response")
        except NetBirdRateLimitError as err:
            delay = err.retry_delay(self._interval)
            if not err.from_cooldown:
                self._retry_reason = "cannot_connect"
                self._retry_at = self.hass.loop.time() + delay
                delay += 1
            failure = NetBirdRefreshError("cannot_connect", retry_after=delay)
        except NetBirdUpdateError:
            failure = NetBirdRefreshError("cannot_connect")
        except Exception:
            failure = NetBirdRefreshError("unknown")
        # HA retains the error. Drop the original traceback and API payload frames.
        raise failure


@dataclass(frozen=True, slots=True)
class SettingsSnapshot:
    """Allowlisted policy plus its last successful capture time."""

    settings: NetBirdAccountSettings | None
    captured_at: datetime


class NetBirdSettingsCoordinator(NetBirdMonitorCoordinator[SettingsSnapshot]):
    """Share one fresh account policy across all dependent entities."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: NetBirdConfigEntry,
        client: NetBirdApiClient,
        account: NetBirdAccount,
        captured_at: datetime,
    ) -> None:
        async def fetch() -> SettingsSnapshot:
            refreshed = await client.async_get_account()
            if refreshed.id != account.id:
                raise NetBirdDataError("NetBird account identity changed")
            return SettingsSnapshot(refreshed.settings, datetime.now(UTC))

        super().__init__(hass, entry, "NetBird settings", SETTINGS_INTERVAL, fetch)
        self.data = SettingsSnapshot(account.settings, captured_at)
        self._cancel_expiration: Callable[[], None] | None = None
        self._async_schedule_expiration()

    @property
    def fresh(self) -> bool:
        """Withhold stale data even if the scheduled refresh never runs."""
        return (
            self.last_update_success
            and datetime.now(UTC) < self.data.captured_at + _SETTINGS_MAX_AGE
        )

    @callback
    def _async_schedule_expiration(self) -> None:
        if self._cancel_expiration is not None:
            self._cancel_expiration()

        @callback
        def expire(_now: datetime) -> None:
            self._cancel_expiration = None
            self.async_update_listeners()

        self._cancel_expiration = async_track_point_in_utc_time(
            self.hass, expire, self.data.captured_at + _SETTINGS_MAX_AGE
        )

    @callback
    @override
    def _async_refresh_finished(self) -> None:
        if self.last_update_success:
            self._async_schedule_expiration()

    @override
    async def async_shutdown(self) -> None:
        if self._cancel_expiration is not None:
            self._cancel_expiration()
            self._cancel_expiration = None
        await super().async_shutdown()


class NetBirdMonitoring:
    """Own only the pollers enabled for this entry."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: NetBirdConfigEntry,
        client: NetBirdApiClient,
        peers: NetBirdPeerCoordinator,
        account: NetBirdAccount,
        captured_at: datetime,
    ) -> None:
        self.options = MonitoringOptions.from_entry(entry)
        self.settings = (
            NetBirdSettingsCoordinator(hass, entry, client, account, captured_at)
            if self.options.needs_settings
            else None
        )
        self.management: NetBirdMonitorCoordinator[NetBirdManagementVersion] | None = (
            NetBirdMonitorCoordinator(
                hass,
                entry,
                "NetBird Management version",
                VERSION_INTERVAL,
                client.async_get_management_version,
            )
            if self.options.management_version
            else None
        )

        semaphore = asyncio.Semaphore(_MAP_CONCURRENCY)

        async def fetch_map(peer_id: str) -> int | None:
            async with semaphore:
                if peers.peer_by_id(peer_id) is None:
                    return None
                return await client.async_get_visible_peer_count(peer_id)

        self.maps = {
            peer_id: NetBirdMonitorCoordinator(
                hass,
                entry,
                "NetBird visible peer map",
                MAP_INTERVAL,
                partial(fetch_map, peer_id),
            )
            for peer_id in self.options.peer_ids
        }
        self._pollers: list[NetBirdCoordinator[Any]] = list(self.maps.values())
        if self.management is not None:
            self._pollers.append(self.management)
        self.proxy_clusters: NetBirdMonitorCoordinator[NetBirdProxyClusters] | None = (
            None
        )
        self.proxy_domains: NetBirdMonitorCoordinator[NetBirdProxyDomains] | None = None
        if self.options.reverse_proxy:
            self.proxy_clusters = NetBirdMonitorCoordinator(
                hass,
                entry,
                "NetBird Reverse Proxy clusters",
                PROXY_CLUSTER_INTERVAL,
                client.async_get_proxy_clusters,
                access_retry_interval=PROXY_DOMAIN_INTERVAL,
            )
            self.proxy_domains = NetBirdMonitorCoordinator(
                hass,
                entry,
                "NetBird Reverse Proxy domains",
                PROXY_DOMAIN_INTERVAL,
                client.async_get_proxy_domains,
                access_retry_interval=PROXY_DOMAIN_INTERVAL,
            )
            self._pollers.extend((self.proxy_clusters, self.proxy_domains))

    @callback
    def async_start(self, hass: HomeAssistant, entry: NetBirdConfigEntry) -> None:
        """Start optional polling outside setup and reuse setup's account response."""
        if self.settings is not None:
            entry.async_on_unload(self.settings.async_add_listener(_poll_listener))
        for poller in self._pollers:
            self.async_start_poller(hass, entry, poller)

    @staticmethod
    @callback
    def async_start_poller(
        hass: HomeAssistant,
        entry: NetBirdConfigEntry,
        poller: DataUpdateCoordinator[Any],
    ) -> None:
        """Schedule an enabled optional poll independently of its entities."""
        entry.async_on_unload(poller.async_add_listener(_poll_listener))
        if not entry.pref_disable_polling:
            entry.async_create_background_task(
                hass, poller.async_refresh(), poller.name
            )

    @property
    def coordinators(self) -> tuple[NetBirdCoordinator[Any], ...]:
        """Return the optional coordinators owned by the entry."""
        settings = (self.settings,) if self.settings is not None else ()
        return (*self._pollers, *settings)


@callback
def _poll_listener() -> None:
    """Keep explicitly enabled monitoring scheduled without enabled entities."""
