"""Read-only NetBird Management update entity."""

from __future__ import annotations

from typing import override

from homeassistant.components.update import UpdateEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import NetBirdConfigEntry
from .api import version_is_newer
from .const import DOMAIN
from .models import NetBirdManagementVersion
from .monitoring import NetBirdMonitorCoordinator

PARALLEL_UPDATES = 0


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: NetBirdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Management monitoring for an opted-in self-hosted entry."""
    coordinator = entry.runtime_data.monitoring.management
    assert coordinator is not None
    async_add_entities([NetBirdManagementUpdate(entry, coordinator)])


class NetBirdManagementUpdate(
    CoordinatorEntity[NetBirdMonitorCoordinator[NetBirdManagementVersion]], UpdateEntity
):
    """Display installed and available versions without installation support."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_translation_key = "management_version"

    def __init__(
        self,
        entry: NetBirdConfigEntry,
        coordinator: NetBirdMonitorCoordinator[NetBirdManagementVersion],
    ) -> None:
        super().__init__(coordinator)
        account_id = entry.runtime_data.account_id
        self._attr_unique_id = f"{account_id}:management_version"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, account_id)})

    @property
    @override
    def capability_attributes(self) -> dict[str, object]:
        return {"netbird_key": self._attr_translation_key}

    @property
    @override
    def installed_version(self) -> str | None:
        data = self.coordinator.data
        return data.installed if data is not None else None

    @property
    @override
    def latest_version(self) -> str | None:
        data = self.coordinator.data
        return data.latest if data is not None else None

    @override
    def version_is_newer(self, latest_version: str, installed_version: str) -> bool:
        return version_is_newer(latest_version, installed_version)
