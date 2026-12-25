"""Runtime privacy tests for allowlisted NetBird diagnostics."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.recorder.history import get_significant_states
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.recorder import async_initialize_recorder
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (  # type: ignore[import-untyped]
    MockConfigEntry,
)
from pytest_homeassistant_custom_component.components.recorder.common import (  # type: ignore[import-untyped]
    async_recorder_block_till_done,
)

from custom_components.netbird.api import NetBirdTransportError
from custom_components.netbird.const import CONF_ACCOUNT_ID, CONF_API_TOKEN, DOMAIN
from custom_components.netbird.diagnostics import async_get_config_entry_diagnostics
from custom_components.netbird.models import NetBirdAccount, NetBirdNetwork, NetBirdPeer

ACCOUNT = "account-private-id-sentinel"
SECRET_VALUES = (
    "pat-secret-sentinel",
    ACCOUNT,
    "peer-private-id-sentinel",
    "user-private-id-sentinel",
    "name-private-sentinel",
    "hostname-private-sentinel",
    "serial-private-sentinel",
    "203.0.113.44",
    "10.0.0.0/24",
    "person@example.invalid",
    "https://private.example.invalid/path",
    "connection-private-sentinel",
    "nested-secret-key-sentinel",
    "header-secret-sentinel",
    "raw-response-sentinel",
)


async def test_new_security_states_and_recorder_are_allowlisted(
    hass: HomeAssistant, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Record enabled security signals without copying unknown provider fields."""
    async_initialize_recorder(hass)
    assert await async_setup_component(
        hass,
        "recorder",
        {
            "recorder": {
                "db_url": f"sqlite:///{tmp_path / 'netbird.db'}",
                "commit_interval": 0,
            }
        },
    )
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: SECRET_VALUES[0]},
        unique_id=ACCOUNT,
        version=3,
    )
    entry.add_to_hass(hass)
    canary = "new-security-field-privacy-canary"
    with patch(
        "custom_components.netbird.api.NetBirdApiClient._async_get_json",
        side_effect=lambda path: {
            "/api/accounts": [
                {
                    "id": ACCOUNT,
                    "settings": {
                        "peer_login_expiration_enabled": True,
                        "auto_update_version": canary,
                        "unknown": {"secret": canary},
                    },
                }
            ],
            "/api/peers": [
                {
                    "id": "peer",
                    "version": "0.85.2",
                    "login_expired": True,
                    "approval_required": True,
                    "disapproval_reason": canary,
                    "local_flags": {"disable_firewall": True, "unknown": canary},
                }
            ],
            "/api/networks": [],
        }[path],
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        registry = er.async_get(hass)
        snapshot_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{ACCOUNT}:setup_settings_snapshot"
        )
        count_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{ACCOUNT}:firewall_disabled_count"
        )
        assert snapshot_id is not None
        assert count_id is not None
        registry.async_update_entity(snapshot_id, disabled_by=None)
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
        await async_recorder_block_till_done(hass)
        history = await hass.async_add_executor_job(
            get_significant_states,
            hass,
            datetime.now(UTC) - timedelta(minutes=5),
            None,
            [snapshot_id, count_id],
        )
        assert history[snapshot_id]
        assert history[count_id]
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)
        for value in (history, hass.states.get(snapshot_id), diagnostics, caplog.text):
            assert canary not in repr(value)
            assert SECRET_VALUES[0] not in repr(value)


async def test_diagnostics_allowlist_and_failure_privacy(hass: HomeAssistant) -> None:
    """Nested secrets never enter diagnostics; failure preserves cached counts."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ACCOUNT_ID: ACCOUNT,
            CONF_API_TOKEN: SECRET_VALUES[0],
            "headers": {SECRET_VALUES[12]: [SECRET_VALUES[13]]},
            "private_url": SECRET_VALUES[10],
            "nested": {SECRET_VALUES[12]: [{"body": SECRET_VALUES[14]}]},
        },
        unique_id=ACCOUNT,
    )
    entry.add_to_hass(hass)
    peers = (
        NetBirdPeer(
            id=SECRET_VALUES[2],
            name=SECRET_VALUES[4],
            user_id=SECRET_VALUES[3],
            hostname=SECRET_VALUES[5],
            serial_number=SECRET_VALUES[6],
            ip=SECRET_VALUES[7],
            connection_ip=SECRET_VALUES[11],
            connected=True,
        ),
        NetBirdPeer(id="another-peer", connected=False),
    )
    with patch("custom_components.netbird.NetBirdApiClient") as client_class:
        client = client_class.return_value
        client.async_get_account = AsyncMock(return_value=NetBirdAccount(id=ACCOUNT))
        client.async_get_peers = AsyncMock(return_value=peers)
        client.async_get_networks = AsyncMock(
            return_value=(NetBirdNetwork("network-private", "private-name"),)
        )
        client.async_get_network_resources = AsyncMock(return_value=())
        client.async_get_network_routers = AsyncMock(return_value=())
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        coordinator = entry.runtime_data.coordinator

        requests_before = client.async_get_peers.await_count
        success = await async_get_config_entry_diagnostics(hass, entry)
        manifest_path = (
            Path(__file__).parents[1] / "custom_components" / DOMAIN / "manifest.json"
        )
        manifest_bytes = await hass.async_add_executor_job(manifest_path.read_bytes)
        manifest = json.loads(manifest_bytes)
        assert success == {
            "integration_version": manifest["version"],
            "deployment_class": "cloud",
            "custom_ca": False,
            "coordinator": {
                "last_update_success": True,
                "last_successful_refresh": (
                    coordinator.last_successful_refresh.isoformat()
                ),
                "error_class": None,
            },
            "peers": {"total": 2, "connected": 1},
            "topology": {
                "last_update_success": True,
                "error_class": None,
                "networks": 1,
                "complete_resource_sections": 1,
                "complete_router_sections": 1,
            },
        }
        assert (
            datetime.fromisoformat(
                success["coordinator"]["last_successful_refresh"]
            ).tzinfo
            is not None
        )
        assert client.async_get_peers.await_count == requests_before
        assert client.async_get_account.await_count == 1

        client.async_get_peers.side_effect = NetBirdTransportError(SECRET_VALUES[14])
        await coordinator.async_refresh()
        failed = await async_get_config_entry_diagnostics(hass, entry)
        assert failed["coordinator"] == {
            "last_update_success": False,
            "last_successful_refresh": success["coordinator"][
                "last_successful_refresh"
            ],
            "error_class": "NetBirdRefreshError",
        }
        assert failed["peers"] == {"total": 2, "connected": 1}
        assert client.async_get_peers.await_count == requests_before + 1
        serialized = json.dumps((success, failed), sort_keys=True)
        for secret in SECRET_VALUES:
            assert secret not in serialized
        for forbidden_key in ("api_token", "account_id", "peer_id", "headers", "raw"):
            assert forbidden_key not in serialized
        await hass.config_entries.async_unload(entry.entry_id)


async def test_unloaded_entry_diagnostics_do_not_invent_zero_counts(
    hass: HomeAssistant,
) -> None:
    """Missing cached runtime is explicit, not misreported as zero peers."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: SECRET_VALUES[0]},
        unique_id=ACCOUNT,
    )
    entry.add_to_hass(hass)

    diagnostics = await async_get_config_entry_diagnostics(hass, entry)

    assert diagnostics["coordinator"] == {
        "last_update_success": False,
        "last_successful_refresh": None,
        "error_class": None,
    }
    assert diagnostics["peers"] == {"total": None, "connected": None}
    assert diagnostics["topology"] == {
        "last_update_success": False,
        "error_class": None,
        "networks": None,
        "complete_resource_sections": None,
        "complete_router_sections": None,
    }
