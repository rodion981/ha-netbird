"""Runtime regressions for opt-in Advanced Monitoring."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from unittest.mock import patch

import pytest
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (  # type: ignore[import-untyped]
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.netbird import NetBirdConfigEntry
from custom_components.netbird.api import (
    NetBirdAuthenticationError,
    NetBirdDataError,
    NetBirdPermissionError,
    NetBirdRateLimitError,
    NetBirdResponseError,
    version_is_newer,
)
from custom_components.netbird.const import (
    CONF_ACCOUNT_ID,
    CONF_API_TOKEN,
    CONF_API_URL,
    CONF_DEPLOYMENT_TYPE,
    DEPLOYMENT_CLOUD,
    DEPLOYMENT_SELF_HOSTED,
    DOMAIN,
)
from custom_components.netbird.monitoring import (
    MAP_INTERVAL,
    SETTINGS_INTERVAL,
    VERSION_INTERVAL,
)

ACCOUNT = "monitor-account"
SETTINGS = {
    "auto_update_version": "v0.85.2-rc.2",
    "peer_login_expiration_enabled": True,
    "peer_login_expiration": 3600,
    "peer_inactivity_expiration_enabled": True,
    "peer_inactivity_expiration": 7200,
    "unlisted": "private-policy-value",
}


def _entry(
    hass: HomeAssistant,
    *,
    self_hosted: bool = False,
    disable_polling: bool = False,
    **options: Any,
) -> NetBirdConfigEntry:
    data = {
        CONF_ACCOUNT_ID: ACCOUNT,
        CONF_API_TOKEN: "synthetic",
        CONF_DEPLOYMENT_TYPE: DEPLOYMENT_SELF_HOSTED
        if self_hosted
        else DEPLOYMENT_CLOUD,
    }
    if self_hosted:
        data[CONF_API_URL] = "https://192.0.2.20"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT,
        version=3,
        data=data,
        options=options,
        pref_disable_polling=disable_polling,
    )
    entry.add_to_hass(hass)
    return cast(NetBirdConfigEntry, entry)


def _state(hass: HomeAssistant, key: str, platform: str = "sensor") -> State:
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{ACCOUNT}:{key}"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def _advance(hass: HomeAssistant, freezer: Any, seconds: int) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, datetime.now(UTC))
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_monitoring_entities_requests_and_reload(
    hass: HomeAssistant, freezer: Any
) -> None:
    """Use real HA platforms and count GET paths through their normal entry setup."""
    entry = _entry(
        hass,
        self_hosted=True,
        peer_ids=["peer-a", "peer-b"],
        settings_refresh=True,
        sso_deadlines=True,
        client_comparison=True,
        management_version=True,
    )
    paths: Counter[str] = Counter()
    settings = SETTINGS.copy()
    version = {"management_current_version": "0.85.2-1"}
    peers = [
        {
            "id": "peer-a",
            "name": "Peer A",
            "user_id": "sso-user",
            "version": "0.85.2-rc.2+build.1",
            "connected": False,
            "last_seen": "2026-01-01T02:00:00Z",
            "last_login": "2026-01-01T00:00:00Z",
            "login_expiration_enabled": True,
            "inactivity_expiration_enabled": True,
            "accessible_peers_count": 17,
        },
        {"id": "peer-b", "version": "0.85.2", "connected": True},
    ]

    async def get_json(path: str) -> Any:
        paths[path] += 1
        if path == "/api/accounts":
            return [{"id": ACCOUNT, "settings": settings}]
        if path == "/api/peers":
            return peers
        if path == "/api/peers/peer-a/accessible-peers":
            return [{"id": "peer-b", "connected": False, "name": "private-map-data"}]
        if path == "/api/instance/version":
            return version
        return []

    with patch(
        "custom_components.netbird.api.NetBirdApiClient._async_get_json",
        side_effect=get_json,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert paths == {
            "/api/accounts": 1,
            "/api/networks": 1,
            "/api/peers": 1,
            "/api/peers/peer-a/accessible-peers": 1,
            "/api/peers/peer-b/accessible-peers": 1,
            "/api/instance/version": 1,
        }
        assert _state(hass, "peer-a:accessible_peers").state == "17"
        visible = _state(hass, "peer-a:visible_peer_map_count")
        assert visible.state == "1"
        assert "private-map-data" not in str(visible.attributes)
        assert _state(hass, "peer-b:visible_peer_map_count").state == STATE_UNKNOWN
        login = _state(hass, "peer-a:estimated_sso_login_deadline")
        inactivity = _state(hass, "peer-a:estimated_sso_inactivity_deadline")
        assert datetime.fromisoformat(login.state) == datetime(
            2026, 1, 1, 1, tzinfo=UTC
        )
        assert datetime.fromisoformat(inactivity.state) == datetime(
            2026, 1, 1, 4, tzinfo=UTC
        )
        assert _state(hass, "pinned_client_version_mismatch_count").state == "1"
        assert "unlisted" not in _state(hass, "refreshed_account_settings").attributes
        management = _state(hass, "management_version", "update")
        assert management.state == STATE_UNKNOWN
        assert management.attributes["installed_version"] == "0.85.2-1"
        assert management.attributes["supported_features"] == 0

        await _advance(hass, freezer, MAP_INTERVAL)
        assert paths["/api/peers/peer-a/accessible-peers"] == 2
        assert paths["/api/peers/peer-b/accessible-peers"] == 2
        assert paths["/api/accounts"] == paths["/api/instance/version"] == 1

        settings["peer_login_expiration_enabled"] = False
        settings["auto_update_version"] = "latest"
        peers[0]["connected"] = True
        await _advance(hass, freezer, SETTINGS_INTERVAL - MAP_INTERVAL)
        assert paths["/api/accounts"] == 2
        assert paths["/api/instance/version"] == 1
        assert (
            _state(hass, "peer-a:estimated_sso_login_deadline").state == STATE_UNKNOWN
        )
        assert _state(hass, "peer-a:estimated_sso_inactivity_deadline").state == (
            STATE_UNKNOWN
        )
        assert (
            _state(hass, "pinned_client_version_mismatch_count").state == STATE_UNKNOWN
        )

        version["management_available_version"] = "0.85.2-alpha"
        await _advance(hass, freezer, VERSION_INTERVAL - SETTINGS_INTERVAL)
        assert paths["/api/instance/version"] == 2
        assert paths["/api/accounts"] == 3
        assert _state(hass, "management_version", "update").state == "on"

        original_peer_entity = _state(hass, "peer-a:accessible_peers").entity_id
        hass.config_entries.async_update_entry(entry, options={})
        paths.clear()
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert paths == {"/api/accounts": 1, "/api/networks": 1, "/api/peers": 1}
        assert _state(hass, "peer-a:accessible_peers").entity_id == original_peer_entity
        dormant = _state(hass, "peer-a:visible_peer_map_count")
        assert dormant.state == STATE_UNAVAILABLE
        assert dormant.attributes["restored"] is True
        await _advance(hass, freezer, MAP_INTERVAL)
        assert paths["/api/peers/peer-a/accessible-peers"] == 0

        hass.config_entries.async_update_entry(entry, options={"peer_ids": ["peer-a"]})
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        restored = _state(hass, "peer-a:visible_peer_map_count")
        assert restored.entity_id == visible.entity_id
        assert restored.state == "1"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_optional_failure_isolated_and_honors_retry(
    hass: HomeAssistant, freezer: Any
) -> None:
    """Confirm a map's 404, 429 and 401 stay local and reauth remains reachable."""
    entry = _entry(hass, peer_ids=["peer-a", "peer-b"], settings_refresh=True)
    map_calls = 0
    account_id = ACCOUNT
    failure: Exception | None = NetBirdResponseError(404)

    async def get_json(path: str) -> Any:
        nonlocal map_calls
        if path == "/api/accounts":
            return [{"id": account_id, "settings": SETTINGS}]
        if path == "/api/peers":
            return [{"id": "peer-a"}, {"id": "peer-b"}]
        if path == "/api/peers/peer-a/accessible-peers":
            map_calls += 1
            if failure is not None:
                raise failure
            return [{"id": "peer-b"}]
        if path == "/api/peers/peer-b/accessible-peers":
            return [{"id": "peer-a"}]
        assert path == "/api/networks"
        return []

    with patch(
        "custom_components.netbird.api.NetBirdApiClient._async_request_json",
        side_effect=get_json,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        monitor = entry.runtime_data.monitoring
        assert monitor.settings is not None
        assert _state(hass, "peer_count").state == "2"
        assert _state(hass, "peer-a:visible_peer_map_count").state == STATE_UNAVAILABLE
        assert _state(hass, "peer-b:visible_peer_map_count").state == "1"

        account_id = "unexpected-account"
        await monitor.settings.async_refresh()
        assert _state(hass, "refreshed_account_settings").state == STATE_UNAVAILABLE
        assert _state(hass, "peer_count").state == "2"
        account_id = ACCOUNT
        await monitor.settings.async_refresh()
        assert _state(hass, "refreshed_account_settings").state != STATE_UNAVAILABLE

        failure = NetBirdRateLimitError("1800")
        await monitor.maps["peer-a"].async_refresh()
        assert map_calls == 2
        failure = None
        await monitor.maps["peer-a"].async_refresh()
        await _advance(hass, freezer, 1799)
        assert map_calls == 2
        await _advance(hass, freezer, 2)
        assert map_calls == 3
        assert _state(hass, "peer-a:visible_peer_map_count").state == "1"

        for error in (NetBirdPermissionError("denied"), NetBirdDataError("invalid")):
            failure = error
            await monitor.maps["peer-a"].async_refresh()
            assert (
                _state(hass, "peer-a:visible_peer_map_count").state == STATE_UNAVAILABLE
            )
        failure = NetBirdAuthenticationError("expired")
        await monitor.maps["peer-a"].async_refresh()
        await hass.async_block_till_done()
        assert any(
            flow["context"].get("source") == "reauth"
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
        )
        assert _state(hass, "peer-b:visible_peer_map_count").state == "1"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_optional_unload_cancels_requests_and_waiters(
    hass: HomeAssistant, freezer: Any
) -> None:
    """Unload without releasing a hung response or starting queued peer maps."""
    ids = [f"peer-{index}" for index in range(5)]
    entry = _entry(hass, peer_ids=ids)
    started = asyncio.Event()
    never = asyncio.Event()
    requests = 0
    cancelled = 0

    async def get_json(path: str) -> Any:
        nonlocal requests, cancelled
        if path == "/api/accounts":
            return [{"id": ACCOUNT}]
        if path == "/api/peers":
            return [{"id": peer_id} for peer_id in ids]
        if path == "/api/networks":
            return []
        requests += 1
        if requests == 2:
            started.set()
        try:
            await never.wait()
        finally:
            cancelled += 1

    with patch(
        "custom_components.netbird.api.NetBirdApiClient._async_get_json",
        side_effect=get_json,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await asyncio.wait_for(started.wait(), 3)
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert requests == cancelled == 2
        await _advance(hass, freezer, 2 * MAP_INTERVAL)
        assert requests == 2


async def test_settings_expire_if_polling_disabled(
    hass: HomeAssistant, freezer: Any
) -> None:
    """A setup policy cannot remain fresh indefinitely without a refresh."""
    entry = _entry(hass, settings_refresh=True, disable_polling=True)

    async def get_json(path: str) -> Any:
        if path == "/api/accounts":
            return [{"id": ACCOUNT, "settings": SETTINGS}]
        return []

    with patch(
        "custom_components.netbird.api.NetBirdApiClient._async_get_json",
        side_effect=get_json,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        assert _state(hass, "refreshed_account_settings").state != STATE_UNAVAILABLE
        await _advance(hass, freezer, SETTINGS_INTERVAL + 60)
        assert _state(hass, "refreshed_account_settings").state == STATE_UNAVAILABLE
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("latest", "installed", "newer"),
    [
        ("0.85.2-alpha", "0.85.2-1", True),
        ("0.85.2-rc.10", "0.85.2-rc.2", True),
        ("0.85.2-rc.2", "0.85.2-rc.10", False),
        ("0.85.2-rc.2.1", "0.85.2-rc.2", True),
        ("0.85.2", "0.85.2-rc.10", True),
        ("0.85.2-rc.10", "0.85.2", False),
        ("v0.85.2+a", "0.85.2+b", False),
        ("latest", "0.85.2", False),
    ],
)
def test_version_precedence(latest: str, installed: str, newer: bool) -> None:
    assert version_is_newer(latest, installed) is newer
