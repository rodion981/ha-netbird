"""Publish live allowlisted NetBird audit events through Home Assistant."""

from __future__ import annotations

from typing import override

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import NetBirdConfigEntry
from .audit import AuditUpdate
from .const import DOMAIN
from .models import AUDIT_EVENT_CODES
from .monitoring import NetBirdMonitorCoordinator

PARALLEL_UPDATES = 0


async def async_setup_entry(
    _hass: HomeAssistant,
    entry: NetBirdConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one account-level event entity when audit monitoring is enabled."""
    audit = entry.runtime_data.audit
    assert audit is not None
    async_add_entities([NetBirdAuditEventEntity(entry.runtime_data.account_id, audit)])


class NetBirdAuditEventEntity(EventEntity):
    """Emit checkpointed audit events without restoring or replaying an event."""

    _attr_has_entity_name = True
    _attr_should_poll = False
    _attr_translation_key = "audit_events"

    def __init__(
        self, account_id: str, audit: NetBirdMonitorCoordinator[AuditUpdate]
    ) -> None:
        self._audit = audit
        self._attr_event_types = list(AUDIT_EVENT_CODES)
        self._attr_unique_id = f"{account_id}:audit_events"
        self._attr_device_info = DeviceInfo(identifiers={(DOMAIN, account_id)})

    @override
    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(self._audit.async_add_listener(self._async_deliver_events))

    @override
    async def async_get_last_event_data(self) -> None:
        """Leave historical states in Recorder without restoring a trigger state."""
        return

    @callback
    def _async_deliver_events(self) -> None:
        if not self._audit.last_update_success:
            return
        for record in self._audit.data.events:
            if record.code is not None:
                self._trigger_event(
                    record.code,
                    {
                        "event_id": record.id,
                        "source_timestamp": record.timestamp.isoformat(),
                    },
                )
                self.async_write_ha_state()
