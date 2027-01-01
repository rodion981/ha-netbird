"""Tests for per-entry optional monitoring settings."""

from __future__ import annotations

from unittest.mock import AsyncMock, patch

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import (  # type: ignore[import-untyped]
    MockConfigEntry,
)

from custom_components.netbird.const import (
    CONF_ACCOUNT_ID,
    CONF_API_TOKEN,
    CONF_DEPLOYMENT_TYPE,
    DEPLOYMENT_SELF_HOSTED,
    DOMAIN,
)
from custom_components.netbird.models import NetBirdAccount, NetBirdPeer
from custom_components.netbird.options import MonitoringOptions


async def test_options_reload_and_limit_selected_peers(hass: HomeAssistant) -> None:
    """Options use cached peers, bound the selection and reload on save."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="options-account",
        data={CONF_ACCOUNT_ID: "options-account", CONF_API_TOKEN: "test-token"},
    )
    entry.add_to_hass(hass)
    peers = tuple(NetBirdPeer(id=f"peer-{i}") for i in range(6))
    with patch("custom_components.netbird.NetBirdApiClient") as client_class:
        client = client_class.return_value
        client.async_get_account = AsyncMock(
            return_value=NetBirdAccount(id=entry.unique_id)
        )
        client.async_get_peers = AsyncMock(return_value=peers)
        client.async_get_networks = AsyncMock(return_value=())
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        initial = MonitoringOptions.from_entry(entry)
        assert initial == MonitoringOptions()
        calls = client.async_get_peers.await_count
        form = await hass.config_entries.options.async_init(entry.entry_id)
        assert form["type"] is FlowResultType.FORM
        inputs = {
            "settings_refresh": True,
            "sso_deadlines": False,
            "client_comparison": False,
            "audit_events": True,
            "reverse_proxy": True,
            "peer_ids": [peer.id for peer in peers],
        }
        invalid = await hass.config_entries.options.async_configure(
            form["flow_id"], inputs
        )
        assert invalid["errors"] == {"base": "invalid_peers"}
        selected_peers = [peer.id for peer in peers[:5]]
        inputs["peer_ids"] = selected_peers
        with patch.object(
            hass.config_entries, "async_reload", new_callable=AsyncMock
        ) as reload_entry:
            result = await hass.config_entries.options.async_configure(
                form["flow_id"], inputs
            )
            await hass.async_block_till_done()
            assert result["type"] is FlowResultType.CREATE_ENTRY
            reload_entry.assert_awaited_once_with(entry.entry_id)
        assert client.async_get_peers.await_count == calls
        assert MonitoringOptions.from_entry(entry).peer_ids == tuple(selected_peers)
        assert MonitoringOptions.from_entry(entry).needs_settings
        assert MonitoringOptions.from_entry(entry).audit_events
        assert MonitoringOptions.from_entry(entry).reverse_proxy


def test_options_ignore_management_on_cloud_and_validate_stored_values() -> None:
    """Old entries default off and invalid stored peer selections fail closed."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        options={
            "management_version": True,
            "peer_ids": ["one", "one"],
            "reverse_proxy": "true",
        },
    )
    assert not MonitoringOptions.from_entry(entry).management_version
    assert not MonitoringOptions.from_entry(entry).reverse_proxy
    assert MonitoringOptions.from_entry(entry).peer_ids == ()
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_DEPLOYMENT_TYPE: DEPLOYMENT_SELF_HOSTED},
        options={"management_version": True, "sso_deadlines": True},
    )
    assert MonitoringOptions.from_entry(entry).management_version
    assert MonitoringOptions.from_entry(entry).needs_settings
