"""Independent, rate-aware NetBird topology coordination."""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import override

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from .api import (
    NetBirdApiClient,
    NetBirdAuthenticationError,
    NetBirdDataError,
    NetBirdPermissionError,
    NetBirdRateLimitError,
    NetBirdUpdateError,
)
from .async_utils import async_fetch_sections
from .const import (
    DOMAIN,
    TOPOLOGY_UPDATE_INTERVAL_SECONDS,
)
from .coordinator import NetBirdCoordinator
from .models import NetBirdNetwork, NetBirdPeer, NetBirdResource, NetBirdRouter
from .routing import NetBirdRoutingHealth, routing_health

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class NetBirdNetworkTopology:
    """One network and independently available nested sections."""

    network: NetBirdNetwork
    resources: tuple[NetBirdResource, ...] | None
    routers: tuple[NetBirdRouter, ...] | None


@dataclass(frozen=True, slots=True)
class NetBirdTopologySnapshot:
    """Current Networks topology snapshot."""

    networks: tuple[NetBirdNetworkTopology, ...]

    @property
    def incomplete_sections(self) -> int:
        """Count unavailable resource and router sections independently."""
        return sum(
            (item.resources is None) + (item.routers is None) for item in self.networks
        )


def consistent_section[T: (NetBirdResource, NetBirdRouter)](
    items: tuple[T, ...] | None,
    expected_ids: tuple[str, ...] | None,
    inventory_valid: bool,
) -> tuple[T, ...] | None:
    """Discard a section that disagrees with the same refresh's network list."""
    if not inventory_valid or (
        items is not None
        and expected_ids is not None
        and {item.id for item in items} != set(expected_ids)
    ):
        return None
    return items


class NetBirdTopologyCoordinator(NetBirdCoordinator[NetBirdTopologySnapshot]):
    """Poll current Networks without affecting peer monitoring."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, client: NetBirdApiClient
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_topology",
            update_interval=timedelta(seconds=TOPOLOGY_UPDATE_INTERVAL_SECONDS),
            always_update=False,
        )
        self._client = client
        self.initial_refresh_pending = True
        self._indexed_snapshot: NetBirdTopologySnapshot | None = None
        self._networks: dict[str, NetBirdNetworkTopology] = {}
        self._resources: dict[tuple[str, str], NetBirdResource] = {}
        self._routing_peers: tuple[NetBirdPeer, ...] | None = None
        self._routing: dict[str, NetBirdRoutingHealth] = {}
        self._successful_refresh_listeners: set[
            Callable[[NetBirdTopologySnapshot], None]
        ] = set()

    def _ensure_index(self) -> None:
        """Replace lookup tables together when HA publishes a new snapshot."""
        if self.data is self._indexed_snapshot:
            return
        networks = self.data.networks if self.data is not None else ()
        self._networks = {item.network.id: item for item in networks}
        self._resources = {
            (item.network.id, resource.id): resource
            for item in networks
            for resource in item.resources or ()
        }
        self._indexed_snapshot = self.data
        self._routing.clear()

    def network_by_id(self, network_id: str) -> NetBirdNetworkTopology | None:
        self._ensure_index()
        return self._networks.get(network_id)

    def resource_by_id(
        self, network_id: str, resource_id: str
    ) -> NetBirdResource | None:
        self._ensure_index()
        return self._resources.get((network_id, resource_id))

    def routing_available(
        self, network_id: str, peers: tuple[NetBirdPeer, ...] | None
    ) -> bool | None:
        """Return the existing resource routing signal from cached resolution."""
        return self.network_routing_health(network_id, peers).available

    def network_routing_health(
        self, network_id: str, peers: tuple[NetBirdPeer, ...] | None
    ) -> NetBirdRoutingHealth:
        """All consumers in a network share the same router resolution."""
        network = self.network_by_id(network_id)
        if network is None:
            return NetBirdRoutingHealth()
        if peers is not self._routing_peers:
            self._routing.clear()
            self._routing_peers = peers
        if network_id not in self._routing:
            self._routing[network_id] = routing_health(network.routers, peers)
        return self._routing[network_id]

    @callback
    def async_add_successful_refresh_listener(
        self, update_callback: Callable[[NetBirdTopologySnapshot], None]
    ) -> Callable[[], None]:
        """Listen to every successful topology snapshot, including unchanged data."""
        self._successful_refresh_listeners.add(update_callback)
        return lambda: self._successful_refresh_listeners.discard(update_callback)

    @callback
    @override
    def _async_refresh_finished(self) -> None:
        try:
            if self.last_update_success and self.data is not None:
                for update_callback in tuple(self._successful_refresh_listeners):
                    update_callback(self.data)
        finally:
            self.initial_refresh_pending = False

    @override
    async def _async_fetch_data(self) -> NetBirdTopologySnapshot:
        try:
            networks = await self._client.async_get_networks()
        except NetBirdAuthenticationError:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from None
        except NetBirdPermissionError:
            raise UpdateFailed("NetBird topology permission denied") from None
        except NetBirdDataError:
            raise UpdateFailed("NetBird topology response is invalid") from None
        except NetBirdRateLimitError as err:
            raise UpdateFailed(
                "NetBird topology rate limit reached",
                retry_after=err.retry_delay(TOPOLOGY_UPDATE_INTERVAL_SECONDS),
            ) from None
        except NetBirdUpdateError:
            raise UpdateFailed("NetBird topology connection failed") from None
        except Exception:
            raise UpdateFailed("Unexpected NetBird topology failure") from None

        resources: dict[str, tuple[NetBirdResource, ...]] = {}
        routers: dict[str, tuple[NetBirdRouter, ...]] = {}

        async def resources_for(network_id: str) -> None:
            try:
                resources[network_id] = await self._client.async_get_network_resources(
                    network_id
                )
            except NetBirdAuthenticationError, NetBirdRateLimitError:
                raise
            except NetBirdUpdateError:
                return  # Missing section remains unavailable, never an empty list.

        async def routers_for(network_id: str) -> None:
            try:
                routers[network_id] = await self._client.async_get_network_routers(
                    network_id
                )
            except NetBirdAuthenticationError, NetBirdRateLimitError:
                raise
            except NetBirdUpdateError:
                return  # Other networks and the resource section remain usable.

        try:
            await async_fetch_sections(networks, resources_for, routers_for)
        except NetBirdAuthenticationError:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="invalid_auth"
            ) from None
        except NetBirdRateLimitError as err:
            raise UpdateFailed(
                "NetBird topology rate limit reached",
                retry_after=err.retry_delay(TOPOLOGY_UPDATE_INTERVAL_SECONDS),
            ) from None
        except Exception:
            raise UpdateFailed("Unexpected NetBird topology failure") from None
        return NetBirdTopologySnapshot(
            networks=tuple(
                NetBirdNetworkTopology(
                    network,
                    consistent_section(
                        resources.get(network.id),
                        network.resource_ids,
                        network.resource_ids_valid,
                    ),
                    consistent_section(
                        routers.get(network.id),
                        network.router_ids,
                        network.router_ids_valid,
                    ),
                )
                for network in networks
            )
        )
