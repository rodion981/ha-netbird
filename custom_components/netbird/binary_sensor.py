"""NetBird peer connectivity and problem binary sensors."""

from __future__ import annotations

from collections.abc import Callable
from typing import override

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import NetBirdConfigEntry
from .audit import AuditUpdate
from .const import DOMAIN
from .entity import NetBirdPeerEntity
from .models import NetBirdPeer, NetBirdResource
from .monitoring import NetBirdMonitorCoordinator
from .topology_entity import NetBirdNetworkEntity, NetBirdResourceEntity

PARALLEL_UPDATES = 0

LOCAL_FLAG_KEYS = (
    "disable_dns",
    "disable_client_routes",
    "disable_firewall",
    "server_ssh_allowed",
)

NETWORK_HEALTH_KEYS = ("enabled_resources_without_policies", "routing_redundancy_lost")

DESCRIPTIONS = (
    BinarySensorEntityDescription(
        key="connected",
        translation_key="connected",
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
    ),
    BinarySensorEntityDescription(
        key="login_expired",
        translation_key="login_expired",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key="approval_required",
        translation_key="approval_required",
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key="ssh_enabled",
        translation_key="ssh_enabled",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    BinarySensorEntityDescription(
        key="ephemeral",
        translation_key="ephemeral",
        entity_category=EntityCategory.DIAGNOSTIC,
    ),
    *(
        BinarySensorEntityDescription(
            key=key,
            translation_key=key,
            entity_category=EntityCategory.DIAGNOSTIC,
            entity_registry_enabled_default=False,
        )
        for key in LOCAL_FLAG_KEYS
    ),
)

BINARY_VALUE_GETTERS: dict[str, Callable[[NetBirdPeer], bool | None]] = {
    "connected": lambda peer: peer.connected,
    "login_expired": lambda peer: peer.login_expired,
    "approval_required": lambda peer: peer.approval_required,
    "ssh_enabled": lambda peer: peer.ssh_enabled,
    "ephemeral": lambda peer: peer.ephemeral,
    "disable_dns": lambda peer: peer.local_flags.disable_dns,
    "disable_client_routes": lambda peer: peer.local_flags.disable_client_routes,
    "disable_firewall": lambda peer: peer.local_flags.disable_firewall,
    "server_ssh_allowed": lambda peer: peer.local_flags.server_ssh_allowed,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: NetBirdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create applicable entities now and when new peers are discovered."""
    coordinator = entry.runtime_data.coordinator
    known_entities: set[tuple[str, str]] = set()
    async_add_entities([NetBirdCollectionHealthBinarySensor(entry)])
    if (audit := entry.runtime_data.audit) is not None:
        async_add_entities(
            [NetBirdAuditGapSensor(entry.runtime_data.account_id, audit)]
        )

    @callback
    def add_new_entities() -> None:
        """Add entity descriptions newly supported by a successful snapshot."""
        if not coordinator.last_update_success:
            return

        registry = er.async_get(hass)
        account_id = entry.runtime_data.account_id
        known_entities.intersection_update(
            identity
            for identity in known_entities
            if registry.async_get_entity_id(
                "binary_sensor",
                DOMAIN,
                f"{account_id}:{identity[0]}:{identity[1]}",
            )
            is not None
        )

        entities: list[NetBirdPeerBinarySensor] = []
        for peer in coordinator.data:
            for description in DESCRIPTIONS:
                identity = (peer.id, description.key)
                if identity in known_entities or (
                    (
                        description.key == "approval_required"
                        or description.key in LOCAL_FLAG_KEYS
                    )
                    and BINARY_VALUE_GETTERS[description.key](peer) is None
                ):
                    continue
                known_entities.add(identity)
                entities.append(NetBirdPeerBinarySensor(entry, peer, description))

        if entities:
            async_add_entities(entities)

    add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(add_new_entities))

    topology = entry.runtime_data.topology_coordinator
    known_resource_entities: set[str] = set()
    device_registry = dr.async_get(hass)
    account_device = device_registry.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={(DOMAIN, entry.runtime_data.account_id)},
        manufacturer="NetBird",
        name="NetBird account",
    )

    @callback
    def add_new_resource_entities() -> None:
        if not topology.last_update_success or topology.data is None:
            return
        registry = er.async_get(hass)
        known_resource_entities.intersection_update(
            unique_id
            for unique_id in known_resource_entities
            if registry.async_get_entity_id("binary_sensor", DOMAIN, unique_id)
            is not None
        )
        entities: list[
            NetBirdNetworkHealthBinarySensor
            | NetBirdResourceEnabledBinarySensor
            | NetBirdResourceRoutingAvailableBinarySensor
        ] = []
        for item in topology.data.networks:
            network_device = device_registry.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={
                    (
                        DOMAIN,
                        f"{entry.runtime_data.account_id}:network:{item.network.id}",
                    )
                },
                manufacturer="NetBird",
                name=item.network.name,
                via_device_id=account_device.id,
            )
            for key in NETWORK_HEALTH_KEYS:
                unique_id = (
                    f"{entry.runtime_data.account_id}:network:{item.network.id}:{key}"
                )
                if unique_id not in known_resource_entities:
                    known_resource_entities.add(unique_id)
                    entities.append(
                        NetBirdNetworkHealthBinarySensor(
                            entry, item.network.id, key, account_device.id
                        )
                    )
            for resource in item.resources or ():
                enabled_unique_id = (
                    f"{entry.runtime_data.account_id}:network:{item.network.id}:"
                    f"resource:{resource.id}:enabled"
                )
                if enabled_unique_id not in known_resource_entities:
                    known_resource_entities.add(enabled_unique_id)
                    entities.append(
                        NetBirdResourceEnabledBinarySensor(
                            entry, item.network.id, resource, network_device.id
                        )
                    )

                routing_unique_id = (
                    f"{entry.runtime_data.account_id}:network:{item.network.id}:"
                    f"resource:{resource.id}:routing_available"
                )
                if routing_unique_id not in known_resource_entities:
                    known_resource_entities.add(routing_unique_id)
                    entities.append(
                        NetBirdResourceRoutingAvailableBinarySensor(
                            entry, item.network.id, resource, network_device.id
                        )
                    )
        if entities:
            async_add_entities(entities)

    add_new_resource_entities()
    entry.async_on_unload(topology.async_add_listener(add_new_resource_entities))


class NetBirdAuditGapSensor(
    CoordinatorEntity[NetBirdMonitorCoordinator[AuditUpdate]], BinarySensorEntity
):
    """Flag a poll with intentionally skipped or potentially missing events."""

    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "audit_history_gap"

    def __init__(
        self, account_id: str, audit: NetBirdMonitorCoordinator[AuditUpdate]
    ) -> None:
        super().__init__(audit)
        self._attr_unique_id = f"{account_id}:audit_history_gap"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, account_id)})

    @property
    @override
    def is_on(self) -> bool | None:
        data = self.coordinator.data
        return data.gap_reason is not None if data is not None else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, str] | None:
        data = self.coordinator.data
        if data is None or data.gap_reason is None:
            return None
        return {"reason": data.gap_reason}

    @override
    async def async_update(self) -> None:
        """Keep audit requests on their configured polling interval."""


class NetBirdCollectionHealthBinarySensor(BinarySensorEntity):
    """Report collection failures even when affected data entities are unavailable."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "collection_problem"

    def __init__(self, entry: NetBirdConfigEntry) -> None:
        runtime = entry.runtime_data
        self._peers = runtime.coordinator
        self._topology = runtime.topology_coordinator
        self._attr_unique_id = f"{runtime.account_id}:collection_problem"
        self._attr_capability_attributes = {"netbird_key": "collection_problem"}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, runtime.account_id)},
            manufacturer="NetBird",
            name="NetBird account",
        )

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._last_status = self._status()
        self.async_on_remove(self._peers.async_add_listener(self._handle_update))
        self.async_on_remove(self._topology.async_add_listener(self._handle_update))

    @callback
    def _handle_update(self) -> None:
        status = self._status()
        if status != self._last_status:
            self._last_status = status
            self.async_write_ha_state()

    def _status(self) -> tuple[bool, bool, int | None, bool]:
        topology_failed = not self._topology.last_update_success
        snapshot = self._topology.data
        return (
            not self._peers.last_update_success,
            topology_failed,
            snapshot.incomplete_sections
            if not topology_failed and snapshot is not None
            else None,
            self._peers.visibility_incomplete,
        )

    @property
    @override
    def is_on(self) -> bool | None:
        peer_failed, topology_failed, incomplete, visibility = self._status()
        if peer_failed or topology_failed or incomplete or visibility:
            return True
        return False if incomplete is not None else None

    @property
    @override
    def extra_state_attributes(self) -> dict[str, object]:
        peer_failed, topology_failed, incomplete, visibility = self._status()
        return {
            "peer_collection_failed": peer_failed,
            "topology_collection_failed": topology_failed,
            "incomplete_topology_sections": incomplete,
            "peer_visibility_incomplete": visibility,
        }


class NetBirdNetworkHealthBinarySensor(NetBirdNetworkEntity, BinarySensorEntity):
    """Report policy review and Management routing redundancy signals."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self, entry: NetBirdConfigEntry, network_id: str, key: str, via_device_id: str
    ) -> None:
        super().__init__(entry, network_id, key, via_device_id)
        self._attr_translation_key = key
        self._checks_routing = key == "routing_redundancy_lost"
        self._peers = entry.runtime_data.coordinator

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._checks_routing:
            self.async_on_remove(
                self._peers.async_add_listener(self._handle_coordinator_update)
            )

    @property
    @override
    def available(self) -> bool:
        item = self.network_topology
        return (
            super().available
            and item is not None
            and (
                item.routers is not None and self._peers.last_update_success
                if self._checks_routing
                else item.resources is not None
            )
        )

    @property
    @override
    def is_on(self) -> bool | None:
        item = self.network_topology
        if item is None or not self.available:
            return None
        if self._checks_routing:
            if self._peers.visibility_incomplete:
                return None
            return self.coordinator.network_routing_health(
                self._network_id, self._peers.data
            ).redundancy_lost
        policies = item.network.policy_ids
        if policies is None:
            return None
        return not policies and any(
            resource.enabled for resource in item.resources or ()
        )


class NetBirdPeerBinarySensor(NetBirdPeerEntity, BinarySensorEntity):
    """A peer field with availability independent from its boolean state."""

    entity_description: BinarySensorEntityDescription

    def __init__(
        self,
        entry: NetBirdConfigEntry,
        peer: NetBirdPeer,
        description: BinarySensorEntityDescription,
    ) -> None:
        """Initialize the binary sensor from an entity description."""
        super().__init__(entry, peer, description.key)
        self.entity_description = description

    @property
    @override
    def available(self) -> bool:
        """Missing boolean data is unknown, not a false problem/offline state."""
        peer = self.peer
        return super().available and peer is not None and self._value(peer) is not None

    @property
    @override
    def is_on(self) -> bool | None:
        """Return the current peer field, including an unknown optional value."""
        peer = self.peer
        return self._value(peer) if peer is not None else None

    def _value(self, peer: NetBirdPeer) -> bool | None:
        """Select only approved typed peer fields."""
        return BINARY_VALUE_GETTERS[self.entity_description.key](peer)


class NetBirdResourceEnabledBinarySensor(NetBirdResourceEntity, BinarySensorEntity):
    """Whether one network resource is enabled."""

    _attr_translation_key = "resource_enabled"

    def __init__(
        self,
        entry: NetBirdConfigEntry,
        network_id: str,
        resource: NetBirdResource,
        via_device_id: str,
    ) -> None:
        super().__init__(entry, network_id, resource, "enabled", via_device_id)

    @property
    @override
    def is_on(self) -> bool | None:
        resource = self.resource
        return resource.enabled if resource is not None else None


class NetBirdResourceRoutingAvailableBinarySensor(
    NetBirdResourceEntity, BinarySensorEntity
):
    """Whether one resource currently has a known connected routing peer."""

    _attr_translation_key = "resource_routing_available"

    def __init__(
        self,
        entry: NetBirdConfigEntry,
        network_id: str,
        resource: NetBirdResource,
        via_device_id: str,
    ) -> None:
        super().__init__(
            entry, network_id, resource, "routing_available", via_device_id
        )
        self._peer_coordinator = entry.runtime_data.coordinator

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._peer_coordinator.async_add_listener(self.async_write_ha_state)
        )

    @property
    @override
    def available(self) -> bool:
        return super().available and self._routing_available() is not None

    @property
    @override
    def is_on(self) -> bool | None:
        return self._routing_available()

    def _routing_available(self) -> bool | None:
        resource = self.resource
        if resource is None:
            return None
        if not resource.enabled:
            return False
        peers = (
            self._peer_coordinator.data
            if self._peer_coordinator.last_update_success
            else None
        )
        result = self.coordinator.routing_available(self._network_id, peers)
        if result is False and self._peer_coordinator.visibility_incomplete:
            item = self.coordinator.network_by_id(self._network_id)
            if item and any(r.enabled and r.peer_group_ids for r in item.routers or ()):
                return None
        return result
