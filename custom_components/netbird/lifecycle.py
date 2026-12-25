"""Conservative lifecycle management for stale NetBird peers."""

from __future__ import annotations

from hashlib import sha256
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.issue_registry import IssueSeverity

from .const import DOMAIN, STALE_PEER_SNAPSHOT_THRESHOLD
from .coordinator import NetBirdPeerCoordinator
from .models import NetBirdPeer
from .topology import NetBirdTopologyCoordinator

if TYPE_CHECKING:
    from . import NetBirdConfigEntry

PEER_ISSUE_PREFIX = "peer_visibility_missing_"
_ROUTER_CONFLICT_ISSUE_PREFIX = "peer_visibility_router_conflict_"


class NetBirdPeerLifecycle:
    """Track successful peer absences and clean integration-owned registry data."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: NetBirdConfigEntry,
        coordinator: NetBirdPeerCoordinator,
        topology: NetBirdTopologyCoordinator,
        account_id: str,
    ) -> None:
        """Seed tracking from the registry and current entry snapshots."""
        self._hass = hass
        self._entry = entry
        self._coordinator = coordinator
        self._topology = topology
        self._account_id = account_id
        identifier_prefix = f"{self._account_id}:"
        registry_ids = {
            identifier.removeprefix(identifier_prefix)
            for device in dr.async_entries_for_config_entry(
                dr.async_get(hass), entry.entry_id
            )
            for domain, identifier in device.identifiers
            if domain == DOMAIN
            and identifier.startswith(identifier_prefix)
            and len(identifier) > len(identifier_prefix)
        }
        registry_peer_ids = {
            key for key in registry_ids if not key.startswith("network:")
        }
        self._present_peer_ids = {peer.id for peer in self._coordinator.data}
        self._known_peer_ids = registry_peer_ids | self._present_peer_ids
        self._missing_counts: dict[str, int] = {}
        self._confirmed = False
        self.incident: object | None = None
        self._candidate_devices: tuple[str, ...] = ()
        self._direct_refs: dict[str, set[str]] = {}
        self._update_direct_refs()
        self._coordinator.visibility_incomplete = self._visibility_incomplete()
        self._visibility_issues: set[str] = set()
        for peer_id in self._present_peer_ids:
            self._clear_repair(peer_id)

    @callback
    def async_start(self) -> None:
        """Track successful refreshes without changing either polling schedule."""
        self._entry.async_on_unload(
            self._coordinator.async_add_successful_refresh_listener(
                self._handle_successful_refresh
            )
        )
        self._entry.async_on_unload(
            self._topology.async_add_listener(self._handle_topology)
        )
        self._entry.async_on_unload(
            self._coordinator.async_add_listener(self._handle_failure)
        )
        self._entry.async_on_unload(self._invalidate)
        self._handle_topology()

    @callback
    def _invalidate(self) -> None:
        self._confirmed = False
        self._candidate_devices = ()
        self._missing_counts.clear()
        self._set_visibility_issues(set())

    @callback
    def _handle_failure(self) -> None:
        if not self._coordinator.last_update_success:
            self._invalidate()

    def _update_direct_refs(self) -> None:
        """Failed sections cannot disprove a previously observed router target."""
        snapshot = self._topology.data
        if not self._topology.last_update_success or snapshot is None:
            return
        self._direct_refs = {
            item.network.id: (
                self._direct_refs.get(item.network.id, set())
                if item.routers is None
                else {
                    router.peer_id
                    for router in item.routers
                    if router.enabled and router.peer_id is not None
                }
            )
            for item in snapshot.networks
        }

    def _visibility_incomplete(self) -> bool:
        return bool(self._known_peer_ids - self._present_peer_ids) or any(
            not refs.issubset(self._present_peer_ids)
            for refs in self._direct_refs.values()
        )

    @callback
    def _handle_topology(self) -> None:
        self._update_direct_refs()
        previous = self._coordinator.visibility_incomplete
        self._disputed_peer_ids()
        if previous != self._coordinator.visibility_incomplete:
            self._coordinator.async_update_listeners()

    @callback
    def _disputed_peer_ids(self) -> set[str]:
        """Require consent for the whole batch, even after partial visibility loss."""
        missing = self._known_peer_ids - self._present_peer_ids
        self._coordinator.visibility_incomplete = self._visibility_incomplete()
        if not missing or not self._coordinator.last_update_success:
            self._invalidate()
            return missing
        if self._topology.initial_refresh_pending:
            # Initial topology is pending. Keep cleanup suspended until its result.
            self._invalidate()
            return missing
        snapshot = self._topology.data
        if (
            not self._topology.last_update_success
            or snapshot is None
            or any(
                item.routers is None
                or any(
                    router.peer_id in missing
                    or (not router.peer_id and not router.peer_group_ids)
                    for router in item.routers
                )
                for item in snapshot.networks
            )
        ):
            self._confirmed = False
            self._missing_counts.clear()
            self._set_visibility_issues({_ROUTER_CONFLICT_ISSUE_PREFIX})
            return missing
        devices = self._device_ids(missing)
        if devices != self._candidate_devices:
            self._invalidate()
            self._candidate_devices = devices
        if not self._confirmed:
            self._set_visibility_issues({PEER_ISSUE_PREFIX})
            return missing
        self._set_visibility_issues(set())
        return set()

    def _device_ids(self, missing: set[str]) -> tuple[str, ...]:
        registry = dr.async_get(self._hass)
        return tuple(
            device.id
            for peer_id in sorted(missing)
            if (
                device := registry.async_get_device_by_identifier(
                    (DOMAIN, f"{self._account_id}:{peer_id}"), self._entry.entry_id
                )
            )
            is not None
        )

    def confirmation_details(self) -> dict[str, str] | None:
        """Never authorize a batch whose local devices cannot all be reviewed."""
        account = dr.async_get(self._hass).async_get_device_by_identifier(
            (DOMAIN, self._account_id), self._entry.entry_id
        )
        missing = self._known_peer_ids - self._present_peer_ids
        if (
            account is None
            or len(self._candidate_devices) != len(missing)
            or self._device_ids(missing) != self._candidate_devices
        ):
            return None
        links = [
            f"[{index}](/config/devices/device/{device_id})"
            for index, device_id in enumerate(self._candidate_devices, 1)
        ]
        return {
            "account": account.id,
            "entry": self._entry.entry_id,
            "devices": ", ".join(links),
            "count": str(len(missing)),
        }

    @callback
    def _set_visibility_issues(self, prefixes: set[str]) -> None:
        if PEER_ISSUE_PREFIX not in prefixes:
            self.incident = None
        elif PEER_ISSUE_PREFIX not in self._visibility_issues:
            self.incident = object()
        for prefix in self._visibility_issues - prefixes:
            ir.async_delete_issue(self._hass, DOMAIN, f"{prefix}{self._entry.entry_id}")
        for prefix in prefixes - self._visibility_issues:
            ir.async_create_issue(
                self._hass,
                DOMAIN,
                f"{prefix}{self._entry.entry_id}",
                is_fixable=prefix == PEER_ISSUE_PREFIX,
                is_persistent=False,
                severity=IssueSeverity.WARNING,
                translation_key=prefix.removesuffix("_"),
                translation_placeholders={"entry": self._entry.entry_id},
            )
        self._visibility_issues = prefixes

    @callback
    def async_confirm_missing(self, incident: object | None) -> bool:
        """Authorize counting new successful absences in this loaded entry."""
        if (
            self._entry.state is not ConfigEntryState.LOADED
            or self._entry.runtime_data.peer_lifecycle is not self
            or not self._coordinator.last_update_success
            or incident is None
            or incident is not self.incident
            or self.confirmation_details() is None
        ):
            return False
        self._confirmed = True
        self._missing_counts.clear()
        self._disputed_peer_ids()
        return True

    @callback
    def _handle_successful_refresh(self, peers: tuple[NetBirdPeer, ...]) -> None:
        """Advance stale tracking from one successful authoritative snapshot."""
        present_peer_ids = {peer.id for peer in peers}
        returned_peer_ids = present_peer_ids - self._present_peer_ids
        if present_peer_ids != self._present_peer_ids:
            self._invalidate()
        self._present_peer_ids = present_peer_ids
        for peer_id in returned_peer_ids:
            self._missing_counts.pop(peer_id, None)
            self._clear_repair(peer_id)

        self._known_peer_ids.update(self._present_peer_ids)
        disputed = self._disputed_peer_ids()
        candidates = self._known_peer_ids - self._present_peer_ids - disputed
        for peer_id in candidates:
            missing_count = min(
                self._missing_counts.get(peer_id, 0) + 1,
                STALE_PEER_SNAPSHOT_THRESHOLD,
            )
            self._missing_counts[peer_id] = missing_count
            if missing_count == STALE_PEER_SNAPSHOT_THRESHOLD:
                self._cleanup_peer(peer_id)
        if candidates - self._known_peer_ids:
            self._invalidate()
            self._disputed_peer_ids()
            # Identical payloads normally suppress the final visibility update.
            self._coordinator.async_update_listeners()

    @callback
    def _cleanup_peer(self, peer_id: str) -> None:
        """Remove one stale peer only when every registry association is owned."""
        entity_registry = er.async_get(self._hass)
        device_registry = dr.async_get(self._hass)
        unique_id_prefix = f"{self._account_id}:{peer_id}:"
        peer_entities = [
            entity
            for entity in er.async_entries_for_config_entry(
                entity_registry, self._entry.entry_id
            )
            if entity.platform == DOMAIN
            and entity.unique_id.startswith(unique_id_prefix)
        ]
        peer_entity_ids = {entity.entity_id for entity in peer_entities}
        entity_device_ids = {
            entity.device_id for entity in peer_entities if entity.device_id is not None
        }
        identified_device = device_registry.async_get_device_by_identifier(
            (DOMAIN, f"{self._account_id}:{peer_id}"), self._entry.entry_id
        )
        if identified_device is not None:
            entity_device_ids.add(identified_device.id)

        if len(entity_device_ids) > 1:
            self._create_repair(peer_id)
            return

        device: dr.DeviceEntry | None = None
        if entity_device_ids:
            device_id = next(iter(entity_device_ids))
            registry_device = device_registry.async_get(device_id)
            linked_entity_ids = {
                entity.entity_id
                for entity in entity_registry.entities.values()
                if entity.device_id == device_id
            }
            if (
                not isinstance(registry_device, dr.DeviceEntry)
                or registry_device.config_entry_id != self._entry.entry_id
                or registry_device.identifiers
                != {(DOMAIN, f"{self._account_id}:{peer_id}")}
                or linked_entity_ids != peer_entity_ids
            ):
                self._create_repair(peer_id)
                return
            device = registry_device

        for entity in peer_entities:
            entity_registry.async_remove(entity.entity_id)
        if device is not None:
            device_registry.async_remove_device(device.id)

        self._known_peer_ids.discard(peer_id)
        self._missing_counts.pop(peer_id, None)
        self._clear_repair(peer_id)

    def _repair_id(self, peer_id: str) -> str:
        """Return a stable opaque repair ID without exposing account or peer IDs."""
        digest = sha256(f"{self._account_id}:{peer_id}".encode()).hexdigest()[:16]
        return f"stale_peer_cleanup_{digest}"

    @callback
    def _create_repair(self, peer_id: str) -> None:
        """Expose safe guidance when registry ownership prevents cleanup."""
        ir.async_create_issue(
            self._hass,
            DOMAIN,
            self._repair_id(peer_id),
            is_fixable=False,
            is_persistent=True,
            severity=IssueSeverity.WARNING,
            translation_key="stale_peer_cleanup_blocked",
        )

    @callback
    def _clear_repair(self, peer_id: str) -> None:
        """Clear obsolete guidance after return or successful cleanup."""
        ir.async_delete_issue(self._hass, DOMAIN, self._repair_id(peer_id))
