"""Optional monitoring settings for each NetBird config entry."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.helpers import selector

from .const import CONF_DEPLOYMENT_TYPE, DEPLOYMENT_SELF_HOSTED

SETTINGS_REFRESH = "settings_refresh"
SSO_DEADLINES = "sso_deadlines"
CLIENT_COMPARISON = "client_comparison"
MANAGEMENT_VERSION = "management_version"
AUDIT_EVENTS = "audit_events"
REVERSE_PROXY = "reverse_proxy"
PEER_IDS = "peer_ids"
MAX_SELECTED_PEERS = 5


@dataclass(frozen=True, slots=True)
class MonitoringOptions:
    """Validated optional features from an existing config entry."""

    settings_refresh: bool = False
    sso_deadlines: bool = False
    client_comparison: bool = False
    management_version: bool = False
    audit_events: bool = False
    reverse_proxy: bool = False
    peer_ids: tuple[str, ...] = ()

    @classmethod
    def from_entry(cls, entry: ConfigEntry) -> MonitoringOptions:
        """Read options conservatively, including entries created before options."""
        options = entry.options
        selected = options.get(PEER_IDS, [])
        if (
            not isinstance(selected, (list, tuple))
            or len(selected) > MAX_SELECTED_PEERS
            or any(not isinstance(item, str) or not item for item in selected)
            or len(set(selected)) != len(selected)
        ):
            selected = []
        return cls(
            settings_refresh=options.get(SETTINGS_REFRESH) is True,
            sso_deadlines=options.get(SSO_DEADLINES) is True,
            client_comparison=options.get(CLIENT_COMPARISON) is True,
            management_version=(
                entry.data.get(CONF_DEPLOYMENT_TYPE) == DEPLOYMENT_SELF_HOSTED
                and options.get(MANAGEMENT_VERSION) is True
            ),
            audit_events=options.get(AUDIT_EVENTS) is True,
            reverse_proxy=options.get(REVERSE_PROXY) is True,
            peer_ids=tuple(selected),
        )

    @property
    def needs_settings(self) -> bool:
        """Share one settings refresh across dependent features."""
        return self.settings_refresh or self.sso_deadlines or self.client_comparison


class NetBirdOptionsFlow(OptionsFlowWithReload):
    """Configure optional polling using the existing peer inventory."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and validate monitoring options without accessing the API."""
        current = MonitoringOptions.from_entry(self.config_entry)
        runtime = getattr(self.config_entry, "runtime_data", None)
        peers = runtime.coordinator.data if runtime is not None else ()
        choices = {peer.id: peer.name or peer.hostname or peer.id for peer in peers}
        for peer_id in current.peer_ids:
            choices.setdefault(peer_id, peer_id)
        errors: dict[str, str] = {}
        if user_input is not None:
            selected = user_input.get(PEER_IDS, [])
            if (
                not isinstance(selected, list)
                or len(selected) > MAX_SELECTED_PEERS
                or any(
                    not isinstance(item, str) or item not in choices
                    for item in selected
                )
                or len(set(selected)) != len(selected)
            ):
                errors["base"] = "invalid_peers"
            else:
                options = {
                    **self.config_entry.options,
                    **user_input,
                    PEER_IDS: selected,
                }
                if (
                    self.config_entry.data.get(CONF_DEPLOYMENT_TYPE)
                    != DEPLOYMENT_SELF_HOSTED
                ):
                    options.pop(MANAGEMENT_VERSION, None)
                return self.async_create_entry(title="", data=options)

        fields: dict[Any, Any] = {
            vol.Required(SETTINGS_REFRESH, default=current.settings_refresh): bool,
            vol.Required(SSO_DEADLINES, default=current.sso_deadlines): bool,
            vol.Required(CLIENT_COMPARISON, default=current.client_comparison): bool,
            vol.Required(AUDIT_EVENTS, default=current.audit_events): bool,
            vol.Required(REVERSE_PROXY, default=current.reverse_proxy): bool,
            vol.Optional(
                PEER_IDS, default=list(current.peer_ids)
            ): selector.SelectSelector(
                selector.SelectSelectorConfig(
                    options=[
                        selector.SelectOptionDict(value=peer_id, label=name)
                        for peer_id, name in choices.items()
                    ],
                    multiple=True,
                )
            ),
        }
        if self.config_entry.data.get(CONF_DEPLOYMENT_TYPE) == DEPLOYMENT_SELF_HOSTED:
            fields[
                vol.Required(MANAGEMENT_VERSION, default=current.management_version)
            ] = bool
        return self.async_show_form(
            step_id="init", data_schema=vol.Schema(fields), errors=errors
        )
