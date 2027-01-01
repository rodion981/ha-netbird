"""Home Assistant runtime coverage for optional Reverse Proxy monitoring."""

from __future__ import annotations

import asyncio
from collections import Counter
from datetime import UTC, datetime, timedelta
from typing import Any, cast
from unittest.mock import patch

import pytest
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant, State
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import (  # type: ignore[import-untyped]
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.netbird import NetBirdConfigEntry
from custom_components.netbird.api import (
    NetBirdApiClient,
    NetBirdAuthenticationError,
    NetBirdPermissionError,
    NetBirdResponseError,
    NetBirdServerError,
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
from custom_components.netbird.diagnostics import async_get_config_entry_diagnostics
from custom_components.netbird.monitoring import (
    PROXY_CLUSTER_INTERVAL,
    PROXY_DOMAIN_INTERVAL,
)
from custom_components.netbird.options import REVERSE_PROXY

ACCOUNT = "reverse-proxy-account"
CLUSTERS = "/api/reverse-proxies/clusters"
DOMAINS = "/api/reverse-proxies/domains"
CORE_PATHS = {"/api/accounts": 1, "/api/networks": 1, "/api/peers": 1}


def _entry(
    hass: HomeAssistant,
    *,
    account: str = ACCOUNT,
    enabled: bool | None = None,
    self_hosted: bool = False,
    disable_polling: bool = False,
) -> NetBirdConfigEntry:
    data = {
        CONF_ACCOUNT_ID: account,
        CONF_API_TOKEN: "synthetic-original",
        CONF_DEPLOYMENT_TYPE: (
            DEPLOYMENT_SELF_HOSTED if self_hosted else DEPLOYMENT_CLOUD
        ),
    }
    if self_hosted:
        data[CONF_API_URL] = "https://192.0.2.20"
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=account,
        version=3,
        data=data,
        options={} if enabled is None else {REVERSE_PROXY: enabled},
        pref_disable_polling=disable_polling,
    )
    entry.add_to_hass(hass)
    return cast(NetBirdConfigEntry, entry)


def _state(hass: HomeAssistant, key: str, account: str = ACCOUNT) -> State:
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{account}:{key}"
    )
    assert entity_id is not None
    state = hass.states.get(entity_id)
    assert state is not None
    return state


async def _advance(hass: HomeAssistant, freezer: Any, seconds: int) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass, datetime.now(UTC))
    await hass.async_block_till_done(wait_background_tasks=True)


@pytest.mark.parametrize(("enabled", "disable_polling"), [(None, False), (True, True)])
async def test_no_requests_with_default_options_or_disabled_ha_polling(
    hass: HomeAssistant, freezer: Any, enabled: bool | None, disable_polling: bool
) -> None:
    entry = _entry(hass, enabled=enabled, disable_polling=disable_polling)
    paths: Counter[str] = Counter()

    async def get_json(path: str) -> list[dict[str, str]]:
        paths[path] += 1
        assert path in CORE_PATHS
        return [{"id": ACCOUNT}] if path == "/api/accounts" else []

    with patch.object(NetBirdApiClient, "_async_request_json", side_effect=get_json):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert paths == CORE_PATHS
        monitor = entry.runtime_data.monitoring
        if enabled:
            assert _state(hass, "proxy_cluster_count").state == STATE_UNAVAILABLE
            assert _state(hass, "proxy_custom_domain_count").state == STATE_UNAVAILABLE
        else:
            assert monitor.proxy_clusters is None
            assert monitor.proxy_domains is None
            assert (
                er.async_get(hass).async_get_entity_id(
                    "sensor", DOMAIN, f"{ACCOUNT}:proxy_cluster_count"
                )
                is None
            )
        await _advance(hass, freezer, PROXY_DOMAIN_INTERVAL)
        assert paths[CLUSTERS] == paths[DOMAINS] == 0
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("self_hosted", [False, True])
async def test_aggregates_device_identity_and_reenable(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, self_hosted: bool
) -> None:
    entry = _entry(hass, enabled=True, self_hosted=self_hosted)
    paths: Counter[str] = Counter()
    clusters: list[dict[str, Any]] = [
        {"address": "private-cluster.example", "connected_proxies": 3},
    ]
    if not self_hosted:
        clusters[0]["online"] = True
    domains = [
        {"type": "free", "domain": "private-built-in.example", "validated": True},
        {"type": "custom", "id": "private-id", "target_cluster": "private-target"},
    ]

    async def get_json(path: str) -> Any:
        paths[path] += 1
        if path == CLUSTERS:
            return clusters
        if path == DOMAINS:
            return domains
        assert path in CORE_PATHS
        return [{"id": ACCOUNT}] if path == "/api/accounts" else []

    with patch.object(NetBirdApiClient, "_async_request_json", side_effect=get_json):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert paths == {**CORE_PATHS, CLUSTERS: 1, DOMAINS: 1}
        expected = {
            "proxy_cluster_count": "1",
            "proxy_online_cluster_count": STATE_UNKNOWN if self_hosted else "1",
            "proxy_connected_count": "3",
            "proxy_custom_domain_count": "1",
            "proxy_unvalidated_domain_count": STATE_UNKNOWN,
        }
        registry = er.async_get(hass)
        peer_entity = registry.async_get(_state(hass, "peer_count").entity_id)
        assert peer_entity is not None
        assert peer_entity.device_id is not None
        for key, value in expected.items():
            state = _state(hass, key)
            assert state.state == value
            assert state.attributes["netbird_key"] == key
            assert "private-" not in str(state.attributes)
            entity = registry.async_get(state.entity_id)
            assert entity is not None
            assert entity.device_id == peer_entity.device_id
        diagnostics = await async_get_config_entry_diagnostics(hass, entry)
        assert "private-" not in str(diagnostics)
        domains.append({"type": "private-unknown"})
        coordinator = entry.runtime_data.monitoring.proxy_domains
        assert coordinator is not None
        await coordinator.async_refresh()
        assert _state(hass, "proxy_custom_domain_count").state == STATE_UNAVAILABLE
        assert _state(hass, "proxy_cluster_count").state == "1"
        assert coordinator.last_exception is not None
        assert coordinator.last_exception.__context__ is None
        assert "private-" not in caplog.text

        renamed = registry.async_update_entity(
            _state(hass, "proxy_custom_domain_count").entity_id,
            new_entity_id="sensor.my_custom_domains",
        )
        paths.clear()
        hass.config_entries.async_update_entry(entry, options={REVERSE_PROXY: False})
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert paths == CORE_PATHS
        assert registry.async_get(renamed.entity_id) is not None

        paths.clear()
        clusters.clear()
        domains.clear()
        hass.config_entries.async_update_entry(entry, options={REVERSE_PROXY: True})
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert paths == {**CORE_PATHS, CLUSTERS: 1, DOMAINS: 1}
        assert _state(hass, "proxy_custom_domain_count").entity_id == renamed.entity_id
        assert all(_state(hass, key).state == "0" for key in expected)
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_six_hour_request_budget(hass: HomeAssistant, freezer: Any) -> None:
    entry = _entry(hass, enabled=True)
    paths: Counter[str] = Counter()

    async def get_json(path: str) -> Any:
        paths[path] += 1
        if path == CLUSTERS:
            return [
                {"address": f"cluster-{index}", "online": True, "connected_proxies": 1}
                for index in range(15)
            ]
        if path == DOMAINS:
            return [
                {"type": "custom", "id": f"domain-{index}", "validated": False}
                for index in range(20)
            ]
        assert path in CORE_PATHS
        return [{"id": ACCOUNT}] if path == "/api/accounts" else []

    with patch.object(NetBirdApiClient, "_async_request_json", side_effect=get_json):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert paths == {**CORE_PATHS, CLUSTERS: 1, DOMAINS: 1}
        for _ in range(PROXY_DOMAIN_INTERVAL // PROXY_CLUSTER_INTERVAL):
            await _advance(hass, freezer, PROXY_CLUSTER_INTERVAL)
        assert paths[CLUSTERS] == 73
        assert paths[DOMAINS] == 2
        assert _state(hass, "proxy_connected_count").state == "15"
        assert _state(hass, "proxy_unvalidated_domain_count").state == "20"
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (NetBirdPermissionError("private-denial"), "insufficient_permissions"),
        (NetBirdResponseError(404), "endpoint_unavailable"),
        (NetBirdServerError(501), "endpoint_unavailable"),
    ],
)
async def test_endpoint_access_failure_is_local_and_retries_after_six_hours(
    hass: HomeAssistant, freezer: Any, error: Exception, reason: str
) -> None:
    entry = _entry(hass, enabled=True)
    paths: Counter[str] = Counter()
    cluster_error: Exception | None = error

    async def get_json(path: str) -> Any:
        paths[path] += 1
        if path == CLUSTERS and cluster_error is not None:
            raise cluster_error
        if path == DOMAINS:
            return [{"type": "custom", "id": "domain", "validated": False}]
        return [{"id": ACCOUNT}] if path == "/api/accounts" else []

    with patch.object(NetBirdApiClient, "_async_request_json", side_effect=get_json):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        monitor = entry.runtime_data.monitoring.proxy_clusters
        assert monitor is not None
        assert getattr(monitor.last_exception, "translation_key", None) == reason
        assert _state(hass, "peer_count").state == "0"
        assert _state(hass, "proxy_cluster_count").state == STATE_UNAVAILABLE
        assert _state(hass, "proxy_unvalidated_domain_count").state == "1"

        cluster_error = None
        await _advance(hass, freezer, PROXY_CLUSTER_INTERVAL)
        await monitor.async_refresh()
        assert paths[CLUSTERS] == 1
        assert _state(hass, "proxy_cluster_count").state == STATE_UNAVAILABLE
        await _advance(
            hass, freezer, PROXY_DOMAIN_INTERVAL - PROXY_CLUSTER_INTERVAL + 2
        )
        assert paths[CLUSTERS] == 2
        assert paths[DOMAINS] == 2
        assert _state(hass, "proxy_cluster_count").state == "0"
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_reload_and_unload_cancel_in_flight_lists(hass: HomeAssistant) -> None:
    entry = _entry(hass, enabled=True)
    started = asyncio.Event()
    block = asyncio.Event()
    started_paths: set[str] = set()
    cancelled_paths: set[str] = set()
    should_block = True

    async def get_json(path: str) -> Any:
        if path in {CLUSTERS, DOMAINS} and should_block:
            started_paths.add(path)
            if started_paths == {CLUSTERS, DOMAINS}:
                started.set()
            try:
                await block.wait()
            except asyncio.CancelledError:
                cancelled_paths.add(path)
                raise
        return [{"id": ACCOUNT}] if path == "/api/accounts" else []

    with patch.object(NetBirdApiClient, "_async_request_json", side_effect=get_json):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await asyncio.wait_for(started.wait(), timeout=3)
        should_block = False
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert cancelled_paths == {CLUSTERS, DOMAINS}
        assert _state(hass, "proxy_cluster_count").state == "0"

        started.clear()
        started_paths.clear()
        cancelled_paths.clear()
        should_block = True
        monitoring = entry.runtime_data.monitoring
        assert monitoring.proxy_clusters is not None
        assert monitoring.proxy_domains is not None
        tasks = [
            asyncio.create_task(coordinator.async_refresh())
            for coordinator in (monitoring.proxy_clusters, monitoring.proxy_domains)
        ]
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            assert await hass.config_entries.async_unload(entry.entry_id)
        finally:
            block.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        assert cancelled_paths == {CLUSTERS, DOMAINS}


async def test_proxy_auth_failure_uses_reauth_and_reloads_only_its_entry(
    hass: HomeAssistant,
) -> None:
    entry = _entry(hass, enabled=True)
    other = _entry(hass, account="other-proxy-account", self_hosted=True, enabled=True)
    accounts = {
        "https://api.netbird.io": ACCOUNT,
        "https://192.0.2.20": "other-proxy-account",
    }
    proxy_calls: Counter[tuple[str, str]] = Counter()

    async def get_json(client: NetBirdApiClient, path: str) -> Any:
        account = accounts[client._base_url]
        if path == "/api/accounts":
            return [{"id": account}]
        if path in {CLUSTERS, DOMAINS}:
            proxy_calls[account, path] += 1
        if (
            path == CLUSTERS
            and account == ACCOUNT
            and client._token == "synthetic-original"
        ):
            raise NetBirdAuthenticationError("expired")
        return []

    with patch.object(
        NetBirdApiClient, "_async_request_json", autospec=True, side_effect=get_json
    ):
        assert await hass.config_entries.async_setup(other.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.state is ConfigEntryState.LOADED
        flow = next(
            flow
            for flow in hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            if flow["context"].get("source") == SOURCE_REAUTH
        )
        assert flow["context"]["entry_id"] == entry.entry_id
        assert _state(hass, "proxy_cluster_count").state == STATE_UNAVAILABLE
        assert _state(hass, "proxy_cluster_count", other.unique_id or "").state == "0"
        result = await hass.config_entries.flow.async_configure(
            flow["flow_id"], {CONF_API_TOKEN: "synthetic-replacement"}
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "reauth_successful"
        await hass.async_block_till_done(wait_background_tasks=True)
        assert _state(hass, "proxy_cluster_count").state == "0"
        assert proxy_calls == {
            (ACCOUNT, CLUSTERS): 2,
            (ACCOUNT, DOMAINS): 2,
            ("other-proxy-account", CLUSTERS): 1,
            ("other-proxy-account", DOMAINS): 1,
        }
        assert await hass.config_entries.async_unload(entry.entry_id)
        assert await hass.config_entries.async_unload(other.entry_id)
