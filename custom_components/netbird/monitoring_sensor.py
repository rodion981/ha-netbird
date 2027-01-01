"""Sensor entities for opt-in NetBird monitoring."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timedelta
from typing import override

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import NetBirdConfigEntry
from .api import comparable_version
from .const import DOMAIN
from .entity import NetBirdPeerEntity
from .models import NetBirdPeer
from .monitoring import NetBirdMonitorCoordinator, NetBirdSettingsCoordinator

LOGIN_DEADLINE = "estimated_sso_login_deadline"
INACTIVITY_DEADLINE = "estimated_sso_inactivity_deadline"
VISIBLE_MAP_COUNT = "visible_peer_map_count"


class NetBirdProxyCountSensor[SnapshotT](
    CoordinatorEntity[NetBirdMonitorCoordinator[SnapshotT]], SensorEntity
):
    """Expose an aggregate from one Reverse Proxy list."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        entry: NetBirdConfigEntry,
        coordinator: NetBirdMonitorCoordinator[SnapshotT],
        key: str,
        value: Callable[[SnapshotT], int | None],
    ) -> None:
        super().__init__(coordinator)
        self._value = value
        self._attr_translation_key = key
        account_id = entry.runtime_data.account_id
        self._attr_unique_id = f"{account_id}:{key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, account_id)})

    @property
    @override
    def capability_attributes(self) -> dict[str, object]:
        return {"netbird_key": self._attr_translation_key}

    @property
    @override
    def available(self) -> bool:
        return super().available and self.coordinator.data is not None

    @property
    @override
    def native_value(self) -> int | None:
        data = self.coordinator.data
        return self._value(data) if data is not None else None


class NetBirdSettingsSensor(
    CoordinatorEntity[NetBirdSettingsCoordinator], SensorEntity
):
    """Show the capture time and safe fields or the pinned-version mismatch count."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(
        self,
        entry: NetBirdConfigEntry,
        settings: NetBirdSettingsCoordinator,
        *,
        compare_versions: bool = False,
    ) -> None:
        super().__init__(settings)
        self._peers = entry.runtime_data.coordinator
        self._compare = compare_versions
        self._attr_translation_key = (
            "pinned_client_version_mismatch_count"
            if compare_versions
            else "refreshed_account_settings"
        )
        self._attr_device_class = (
            None if compare_versions else SensorDeviceClass.TIMESTAMP
        )
        account_id = entry.runtime_data.account_id
        self._attr_unique_id = f"{account_id}:{self._attr_translation_key}"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, account_id)})

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        if self._compare:
            self.async_on_remove(
                self._peers.async_add_listener(self.async_write_ha_state)
            )

    @property
    @override
    def capability_attributes(self) -> dict[str, object]:
        return {"netbird_key": self._attr_translation_key}

    @property
    @override
    def available(self) -> bool:
        return self.coordinator.fresh and (
            not self._compare or self._peers.last_update_success
        )

    @property
    @override
    def native_value(self) -> datetime | int | None:
        settings = self.coordinator.data.settings
        if not self.coordinator.fresh or settings is None:
            return None
        if not self._compare:
            return self.coordinator.data.captured_at
        pinned = comparable_version(settings.auto_update_version)
        if pinned is None or self._peers.visibility_incomplete:
            return None
        count = 0
        for peer in self._peers.data:
            version = comparable_version(peer.version)
            if version is None:
                return None
            count += version != pinned
        return count

    @property
    @override
    def extra_state_attributes(self) -> dict[str, object] | None:
        settings = self.coordinator.data.settings
        if not self.available or settings is None:
            return None
        if self._compare:
            pinned = comparable_version(settings.auto_update_version)
            return {"pinned_version": pinned} if pinned else None
        return {
            key: value for key, value in asdict(settings).items() if value is not None
        }


class NetBirdDeadlineSensor(NetBirdPeerEntity, SensorEntity):
    """Estimate a policy deadline from reported SSO timestamps."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(
        self,
        entry: NetBirdConfigEntry,
        peer: NetBirdPeer,
        key: str,
        settings: NetBirdSettingsCoordinator,
    ) -> None:
        super().__init__(entry, peer, key)
        self._attr_translation_key = key
        self._settings = settings

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self._settings.async_add_listener(self.async_write_ha_state)
        )

    @property
    @override
    def available(self) -> bool:
        return super().available and self._settings.fresh

    @property
    @override
    def native_value(self) -> datetime | None:
        peer = self.peer
        policy = self._settings.data.settings
        if (
            not self._settings.fresh
            or policy is None
            or peer is None
            or not (peer.user_id or "").strip()
        ):
            return None

        if self._netbird_key == INACTIVITY_DEADLINE:
            if (
                policy.peer_inactivity_expiration_enabled is not True
                or peer.inactivity_expiration_enabled is not True
                or peer.connected is not False
            ):
                return None
            observed = peer.last_seen
            seconds = policy.peer_inactivity_expiration
        else:
            if (
                policy.peer_login_expiration_enabled is not True
                or peer.login_expiration_enabled is not True
            ):
                return None
            observed = peer.last_login
            seconds = policy.peer_login_expiration

        if observed is None or seconds is None or seconds <= 0:
            return None
        try:
            return observed + timedelta(seconds=seconds)
        except OverflowError:
            return None


class NetBirdVisiblePeerMapSensor(NetBirdPeerEntity, SensorEntity):
    """Report visible map size independently of the bulk peer count field."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = VISIBLE_MAP_COUNT

    def __init__(
        self,
        entry: NetBirdConfigEntry,
        peer: NetBirdPeer,
        peer_map: NetBirdMonitorCoordinator[int | None],
    ) -> None:
        super().__init__(entry, peer, VISIBLE_MAP_COUNT)
        self._map = peer_map

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._map.async_add_listener(self.async_write_ha_state))

    @property
    @override
    def available(self) -> bool:
        return super().available and self._map.last_update_success

    @property
    @override
    def native_value(self) -> int | None:
        return self._map.data
