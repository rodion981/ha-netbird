"""Local confirmation of missing NetBird peers."""

from __future__ import annotations

import voluptuous as vol
from homeassistant.components.repairs import RepairsFlow, RepairsFlowResult
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .const import DOMAIN
from .lifecycle import PEER_ISSUE_PREFIX, NetBirdPeerLifecycle


async def async_create_fix_flow(
    hass: HomeAssistant,
    issue_id: str,
    _data: dict[str, str | int | float | None] | None,
) -> RepairsFlow:
    """Tie the confirmation to the current loaded entry and runtime."""
    lifecycle = None
    if issue_id.startswith(PEER_ISSUE_PREFIX):
        entry = hass.config_entries.async_get_entry(
            issue_id.removeprefix(PEER_ISSUE_PREFIX)
        )
        if (
            entry is not None
            and entry.domain == DOMAIN
            and entry.state is ConfigEntryState.LOADED
        ):
            lifecycle = entry.runtime_data.peer_lifecycle
    return NetBirdConfirmMissingFlow(lifecycle)


class NetBirdConfirmMissingFlow(RepairsFlow):
    """Require explicit confirmation before counting additional absent snapshots."""

    def __init__(self, lifecycle: NetBirdPeerLifecycle | None) -> None:
        self._lifecycle = lifecycle
        self._incident = lifecycle.incident if lifecycle is not None else None

    async def async_step_init(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        if (
            self._lifecycle is None
            or self._incident is None
            or self._incident is not self._lifecycle.incident
            or (details := self._lifecycle.confirmation_details()) is None
        ):
            return self.async_abort(reason="peer_visibility_changed")
        return self.async_show_form(
            step_id="confirm",
            data_schema=vol.Schema({}),
            description_placeholders=details,
        )

    async def async_step_confirm(
        self, user_input: dict[str, str] | None = None
    ) -> RepairsFlowResult:
        """Apply explicit confirmation only to the still-current repair."""
        if user_input is None:
            return await self.async_step_init()
        if self._lifecycle is not None and self._lifecycle.async_confirm_missing(
            self._incident
        ):
            return self.async_create_entry(data={})
        return self.async_abort(reason="peer_visibility_changed")
