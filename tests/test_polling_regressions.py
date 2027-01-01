"""Regression proof for private failures, request lifetime and retry hints."""

from __future__ import annotations

import asyncio
import logging
from collections import Counter
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import UpdateFailed
from pytest_homeassistant_custom_component.common import (  # type: ignore[import-untyped]
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.netbird.api import (
    NetBirdApiClient,
    NetBirdAuthenticationError,
    NetBirdRateLimitError,
    NetBirdRateLimits,
    NetBirdSchemaError,
    NetBirdTransportError,
)
from custom_components.netbird.config_flow import (
    NetBirdConfigFlow,
    _async_validate_topology_contract,
)
from custom_components.netbird.const import (
    CONF_ACCOUNT_ID,
    CONF_API_TOKEN,
    CONF_API_URL,
    CONF_CA_CERTIFICATE,
    CONF_DEPLOYMENT_TYPE,
    DEPLOYMENT_CLOUD,
    DEPLOYMENT_SELF_HOSTED,
    DOMAIN,
    TOPOLOGY_REQUEST_CONCURRENCY,
)
from custom_components.netbird.coordinator import NetBirdPeerCoordinator
from custom_components.netbird.deployment import NetBirdResolutionError
from custom_components.netbird.diagnostics import async_get_config_entry_diagnostics
from custom_components.netbird.models import NetBirdNetwork
from custom_components.netbird.topology import NetBirdTopologyCoordinator
from custom_components.netbird.transport import async_get_rate_limits


@pytest.mark.parametrize(
    ("network_count", "deployment"),
    [
        (0, DEPLOYMENT_CLOUD),
        (1, DEPLOYMENT_CLOUD),
        (5, DEPLOYMENT_CLOUD),
        (1, DEPLOYMENT_SELF_HOSTED),
    ],
)
async def test_setup_reload_and_five_minute_polling_budget(
    hass: HomeAssistant, freezer: Any, network_count: int, deployment: str
) -> None:
    """Preserve the 1.0.6 request budget and registry choices across reload."""
    account_id = "polling-account"
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={
            CONF_ACCOUNT_ID: account_id,
            CONF_API_TOKEN: "synthetic",
            CONF_DEPLOYMENT_TYPE: deployment,
            **(
                {CONF_API_URL: "https://192.0.2.20"}
                if deployment == DEPLOYMENT_SELF_HOSTED
                else {}
            ),
        },
        unique_id=account_id,
        version=3,
    )
    entry.add_to_hass(hass)
    networks = [
        {"id": f"network-{index}", "name": f"Network {index}"}
        for index in range(network_count)
    ]
    expected_setup = Counter(
        ["/api/accounts", "/api/peers", "/api/networks"]
        + [
            f"/api/networks/network-{index}/{section}"
            for index in range(network_count)
            for section in ("resources", "routers")
        ]
    )
    requests: list[str] = []

    async def get_json(path: str) -> list[dict[str, Any]]:
        requests.append(path)
        if path == "/api/accounts":
            return [
                {"id": account_id, "settings": {"peer_login_expiration_enabled": True}}
            ]
        if path == "/api/peers":
            return [
                {
                    "id": f"peer-{index}",
                    "name": f"Peer {index}",
                    "version": "0.85.2",
                    "login_expired": False,
                    "approval_required": False,
                    "local_flags": {
                        "disable_dns": False,
                        "disable_client_routes": False,
                        "disable_firewall": False,
                        "server_ssh_allowed": False,
                    },
                }
                for index in range(1, 65 if network_count == 5 else 2)
            ]
        if path == "/api/networks":
            return networks
        return []

    with patch(
        "custom_components.netbird.api.NetBirdApiClient._async_get_json",
        side_effect=get_json,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert Counter(requests) == expected_setup

        registry = er.async_get(hass)
        unique_id = f"{account_id}:peer-1:connected"
        entity_id = registry.async_get_entity_id("binary_sensor", DOMAIN, unique_id)
        assert entity_id is not None
        registry.async_update_entity(
            entity_id, disabled_by=er.RegistryEntryDisabler.USER
        )
        await hass.async_block_till_done()

        requests.clear()
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert Counter(requests) == expected_setup
        assert (
            registry.async_get_entity_id("binary_sensor", DOMAIN, unique_id)
            == entity_id
        )
        entity = registry.async_get(entity_id)
        assert entity is not None
        assert entity.disabled_by is er.RegistryEntryDisabler.USER

        requests.clear()
        for _ in range(5):
            freezer.tick(timedelta(seconds=60))
            async_fire_time_changed(hass, datetime.now(UTC))
            await hass.async_block_till_done(wait_background_tasks=True)
        expected_window = expected_setup.copy()
        del expected_window["/api/accounts"]
        expected_window["/api/peers"] = 5
        assert Counter(requests) == expected_window
        assert await hass.config_entries.async_unload(entry.entry_id)


def _add_cloud_entry(hass: HomeAssistant, **options: Any) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ACCOUNT_ID: "regression-account", CONF_API_TOKEN: "synthetic"},
        unique_id="regression-account",
        version=3,
        options=options,
    )
    entry.add_to_hass(hass)
    return entry


@pytest.mark.parametrize("throttled_path", ["/api/accounts", "/api/peers"])
async def test_setup_rate_limit_survives_retry(
    hass: HomeAssistant, freezer: Any, throttled_path: str
) -> None:
    entry = _add_cloud_entry(hass)
    requests: list[str] = []
    throttled = True

    async def request_json(path: str) -> list[dict[str, str]]:
        requests.append(path)
        if path == throttled_path and throttled:
            raise NetBirdRateLimitError("900")
        return [{"id": "regression-account"}] if path == "/api/accounts" else []

    with patch.object(
        NetBirdApiClient, "_async_request_json", side_effect=request_json
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert requests[-1] == throttled_path
        requests.clear()
        throttled = False
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass, datetime.now(UTC))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert entry.state is ConfigEntryState.SETUP_RETRY
        assert not requests

        freezer.tick(timedelta(seconds=871))
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert requests == ["/api/accounts", "/api/peers", "/api/networks"]
        assert await hass.config_entries.async_unload(entry.entry_id)


async def test_pat_cooldown_spans_manual_and_optional_refreshes(
    hass: HomeAssistant, freezer: Any
) -> None:
    entry = _add_cloud_entry(hass, peer_ids=["peer-1"])
    requests: list[str] = []
    throttle_peers = False

    async def request_json(path: str) -> list[dict[str, str]]:
        requests.append(path)
        if path == "/api/peers":
            if throttle_peers:
                raise NetBirdRateLimitError("900")
            return [{"id": "peer-1"}]
        return [{"id": "regression-account"}] if path == "/api/accounts" else []

    with patch.object(
        NetBirdApiClient, "_async_request_json", side_effect=request_json
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        runtime = entry.runtime_data
        throttle_peers = True
        requests.clear()
        await runtime.coordinator.async_refresh()
        await runtime.coordinator.async_request_refresh()
        await runtime.topology_coordinator.async_refresh()
        await runtime.monitoring.maps["peer-1"].async_refresh()
        assert requests == ["/api/peers"]

        for token, origin in (
            ("different-pat", "https://api.netbird.io"),
            ("synthetic", "https://different.example"),
        ):
            other = NetBirdApiClient(
                AsyncMock(),
                token,
                base_url=origin,
                rate_limits=async_get_rate_limits(hass),
            )
            assert (await other.async_get_account()).id == "regression-account"

        throttle_peers = False
        freezer.tick(timedelta(seconds=901))
        await runtime.coordinator.async_refresh()
        assert runtime.coordinator.last_update_success
        assert requests == [
            "/api/peers",
            "/api/accounts",
            "/api/accounts",
            "/api/peers",
        ]
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("proxy_domains", [False, True])
async def test_queued_request_rechecks_cooldown_for_same_canonical_origin(
    proxy_domains: bool,
) -> None:
    requests: list[str] = []
    full = asyncio.Event()
    release = asyncio.Event()
    limits = NetBirdRateLimits(asyncio.get_running_loop().time)
    first = NetBirdApiClient(
        AsyncMock(), "synthetic", base_url="https://[fd00::123]", rate_limits=limits
    )
    second = NetBirdApiClient(
        AsyncMock(),
        "synthetic",
        base_url="https://[fd00:0:0:0:0:0:0:123]:443",
        rate_limits=limits,
    )

    async def request_json(path: str) -> list[dict[str, str]]:
        requests.append(path)
        if len(requests) == TOPOLOGY_REQUEST_CONCURRENCY:
            full.set()
        if path == "/api/accounts":
            return [{"id": "regression-account"}]
        await release.wait()
        if path.endswith("/network-0/resources"):
            raise NetBirdRateLimitError("900")
        return []

    with patch.object(
        NetBirdApiClient, "_async_request_json", side_effect=request_json
    ):
        tasks = [
            asyncio.create_task(first.async_get_network_resources(f"network-{i}"))
            for i in range(TOPOLOGY_REQUEST_CONCURRENCY)
        ]
        try:
            await asyncio.wait_for(full.wait(), 3)
            queued = asyncio.create_task(
                second.async_get_proxy_domains()
                if proxy_domains
                else second.async_get_account()
            )
            await asyncio.sleep(0)
            assert not queued.done()
        finally:
            release.set()
            results = await asyncio.gather(*tasks, return_exceptions=True)
        assert isinstance(results[0], NetBirdRateLimitError)
        with pytest.raises(NetBirdRateLimitError) as error:
            await asyncio.wait_for(queued, 3)
        assert error.value.from_cooldown
        assert len(requests) == TOPOLOGY_REQUEST_CONCURRENCY


@pytest.mark.parametrize("reload", [False, True])
async def test_unload_drains_manual_topology_batch_and_pending_refresh(
    hass: HomeAssistant, freezer: Any, reload: bool
) -> None:
    entry = _add_cloud_entry(hass)
    wave_started = asyncio.Event()
    hold_sections = asyncio.Event()
    section_requests: list[str] = []
    cancelled: list[str] = []
    network_requests = 0

    async def request_json(path: str) -> list[dict[str, str]]:
        nonlocal network_requests
        if path == "/api/accounts":
            return [{"id": "regression-account"}]
        if path == "/api/peers":
            return [{"id": "peer-1"}]
        if path == "/api/networks":
            network_requests += 1
            return (
                [{"id": f"network-{i}", "name": f"Network {i}"} for i in range(4)]
                if network_requests == 2
                else []
            )
        section_requests.append(path)
        if len(section_requests) == 6:
            wave_started.set()
        try:
            await hold_sections.wait()
        except asyncio.CancelledError:
            cancelled.append(path)
            raise
        return []

    with patch.object(
        NetBirdApiClient, "_async_request_json", side_effect=request_json
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        old = entry.runtime_data.topology_coordinator
        refresh = asyncio.create_task(old.async_request_refresh())
        try:
            await asyncio.wait_for(wave_started.wait(), 3)
            await old.async_request_refresh()
            action = (
                hass.config_entries.async_reload
                if reload
                else hass.config_entries.async_unload
            )
            assert await asyncio.wait_for(action(entry.entry_id), 10)
            await asyncio.wait_for(refresh, 3)
        finally:
            hold_sections.set()
        assert Counter(section_requests) == Counter(cancelled)
        assert len(cancelled) == 6
        assert not old.data.networks
        await hass.async_block_till_done(wait_background_tasks=True)
        freezer.tick(timedelta(seconds=11))
        async_fire_time_changed(hass, datetime.now(UTC))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert network_requests == (3 if reload else 2)
        if reload:
            assert await hass.config_entries.async_unload(entry.entry_id)


async def test_initial_topology_does_not_delay_peer_entities(
    hass: HomeAssistant,
) -> None:
    entry = _add_cloud_entry(hass)
    started = asyncio.Event()
    release = asyncio.Event()

    async def request_json(path: str) -> list[dict[str, str]]:
        if path == "/api/accounts":
            return [{"id": "regression-account"}]
        if path == "/api/peers":
            return [{"id": "peer-1"}]
        if path == "/api/networks":
            return [{"id": "network-1", "name": "Network"}]
        started.set()
        await release.wait()
        return []

    with patch.object(
        NetBirdApiClient, "_async_request_json", side_effect=request_json
    ):
        setup = asyncio.create_task(hass.config_entries.async_setup(entry.entry_id))
        try:
            await asyncio.wait_for(started.wait(), 3)
            assert await asyncio.wait_for(asyncio.shield(setup), 3)
            entity_id = er.async_get(hass).async_get_entity_id(
                "binary_sensor", DOMAIN, "regression-account:peer-1:connected"
            )
            assert entity_id is not None
            assert hass.states.get(entity_id) is not None
            initial = entry.runtime_data.topology_coordinator.data
            assert initial is None
            health_id = er.async_get(hass).async_get_entity_id(
                "binary_sensor", DOMAIN, "regression-account:collection_problem"
            )
            assert health_id is not None
            health = hass.states.get(health_id)
            assert health is not None
            assert health.state == STATE_UNKNOWN
            diagnostics = await async_get_config_entry_diagnostics(hass, entry)
            assert not diagnostics["topology"]["last_update_success"]
        finally:
            release.set()
        await hass.async_block_till_done(wait_background_tasks=True)
        snapshot = entry.runtime_data.topology_coordinator.data
        assert snapshot is not None
        assert snapshot.networks[0].network.id == "network-1"
        assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, 60),
        ("", 60),
        ("900", 900),
        ("1000000000000", 86400),
        ("0", 60),
        ("-1", 60),
        ("nan", 60),
        ("inf", 60),
        ("9" * 400, 60),
        ("1.5", 60),
        ("private-invalid-header", 60),
    ],
)
def test_retry_delay_rejects_invalid_or_short_hints(
    value: str | None, expected: float
) -> None:
    assert NetBirdRateLimitError(value).retry_delay(60) == expected


def test_retry_delay_accepts_http_dates() -> None:
    now = datetime(2026, 10, 9, tzinfo=UTC)
    with patch("custom_components.netbird.api.datetime") as clock:
        clock.now.return_value = now
        future = format_datetime(now + timedelta(seconds=900), usegmt=True)
        assert NetBirdRateLimitError(future).retry_delay(60) == 900
        past = format_datetime(now - timedelta(seconds=900), usegmt=True)
        assert NetBirdRateLimitError(past).retry_delay(60) == 60
        assert NetBirdRateLimitError("Fri, 09 Oct 2026 00:15:00").retry_delay(60) == 900


@pytest.mark.parametrize("nested", [False, True])
async def test_topology_debug_log_excludes_exception_details(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture, nested: bool
) -> None:
    """Neither transport causes nor unexpected nested failures reach logs."""
    client = AsyncMock()
    client.async_get_networks.return_value = (NetBirdNetwork("n-1", "Demo"),)
    secret = "private-transport-detail-sentinel"
    error = NetBirdTransportError("safe")
    error.__cause__ = OSError(secret)
    if nested:
        client.async_get_network_resources.side_effect = RuntimeError(secret)
        client.async_get_network_routers.return_value = ()
    else:
        client.async_get_networks.side_effect = error
    coordinator = NetBirdTopologyCoordinator(
        hass, MockConfigEntry(domain=DOMAIN), client
    )
    with caplog.at_level(logging.DEBUG, logger="custom_components.netbird.topology"):
        await coordinator.async_refresh()
    assert not coordinator.last_update_success
    assert secret not in caplog.text


@pytest.mark.parametrize("flow", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
async def test_request_batch_drains_before_returning(
    hass: HomeAssistant, flow: bool, cancel: bool
) -> None:
    """Authentication failure and caller cancellation leave no owned requests."""
    client = AsyncMock()
    client.async_get_networks.return_value = tuple(
        NetBirdNetwork(f"n-{index}", "Demo") for index in range(4)
    )
    started = asyncio.Event()
    release = asyncio.Event()
    active = 0

    async def request(network_id: str) -> tuple[()]:
        nonlocal active
        active += 1
        if active == 6:
            started.set()
        try:
            if network_id == "n-0" and not cancel:
                await started.wait()
                raise NetBirdAuthenticationError("safe")
            await release.wait()
            return ()
        finally:
            await asyncio.sleep(0)
            active -= 1

    client.async_get_network_resources.side_effect = request
    client.async_get_network_routers.side_effect = request
    coordinator = NetBirdTopologyCoordinator(
        hass, MockConfigEntry(domain=DOMAIN), client
    )
    task = asyncio.create_task(
        _async_validate_topology_contract(client)
        if flow
        else coordinator._async_update_data()
    )
    try:
        await asyncio.wait_for(started.wait(), timeout=2)
        if cancel:
            task.cancel()
        expected = (
            asyncio.CancelledError
            if cancel
            else NetBirdAuthenticationError
            if flow
            else ConfigEntryAuthFailed
        )
        with pytest.raises(expected):
            await task
        assert active == 0
    finally:
        release.set()
        await hass.async_block_till_done()


@pytest.mark.parametrize("kind", ["peers", "networks", "resources", "routers"])
async def test_rate_limit_reaches_coordinator_scheduler(
    hass: HomeAssistant, kind: str
) -> None:
    """A nested 429 must not become a successful, incomplete snapshot."""
    client = AsyncMock()
    client.async_get_networks.return_value = (NetBirdNetwork("n-1", "Demo"),)
    client.async_get_network_resources.return_value = ()
    client.async_get_network_routers.return_value = ()
    method = {
        "peers": client.async_get_peers,
        "networks": client.async_get_networks,
        "resources": client.async_get_network_resources,
        "routers": client.async_get_network_routers,
    }[kind]
    method.side_effect = NetBirdRateLimitError("900")
    coordinator = (
        NetBirdPeerCoordinator(hass, MockConfigEntry(domain=DOMAIN), client)
        if kind == "peers"
        else NetBirdTopologyCoordinator(hass, MockConfigEntry(domain=DOMAIN), client)
    )
    with pytest.raises(UpdateFailed) as caught:
        await coordinator._async_update_data()
    assert caught.value.retry_after == 900


async def test_self_hosted_dns_failure_is_retryable(hass: HomeAssistant) -> None:
    flow = NetBirdConfigFlow()
    flow.hass = hass
    with patch(
        "custom_components.netbird.config_flow.async_validate_https_origin",
        side_effect=NetBirdResolutionError("safe"),
    ):
        deployment, error = await flow._async_prepare_self_hosted(
            {CONF_API_URL: "https://netbird.example"}
        )
    assert deployment is None
    assert error == "cannot_connect"


async def test_self_hosted_non_ascii_ca_is_a_form_error(hass: HomeAssistant) -> None:
    flow = NetBirdConfigFlow()
    flow.hass = hass
    with patch(
        "custom_components.netbird.config_flow.async_validate_https_origin",
        return_value="https://netbird.example",
    ):
        deployment, error = await flow._async_prepare_self_hosted(
            {CONF_API_URL: "https://netbird.example", CONF_CA_CERTIFICATE: "сертифікат"}
        )
    assert deployment is None
    assert error == "invalid_ca"


@pytest.mark.parametrize("flow", [True, False])
async def test_rate_limit_stops_queued_requests(
    hass: HomeAssistant, flow: bool
) -> None:
    """A synchronous 429 must stop unstarted work even before gather wakes up."""
    client = AsyncMock()
    client.async_get_networks.return_value = tuple(
        NetBirdNetwork(str(i), "Test") for i in range(100)
    )
    client.async_get_network_resources.side_effect = NetBirdRateLimitError("900")
    coordinator = NetBirdTopologyCoordinator(
        hass, MockConfigEntry(domain=DOMAIN), client
    )
    request = (
        _async_validate_topology_contract(client)
        if flow
        else coordinator._async_update_data()
    )
    with pytest.raises(NetBirdRateLimitError if flow else UpdateFailed):
        await request
    assert client.async_get_network_resources.await_count == 1
    client.async_get_network_routers.assert_not_awaited()


@pytest.mark.parametrize("topology", [True, False])
async def test_listener_can_unsubscribe_during_refresh(
    hass: HomeAssistant, topology: bool
) -> None:
    client = AsyncMock()
    client.async_get_networks.return_value = ()
    client.async_get_peers.return_value = ()
    entry = MockConfigEntry(domain=DOMAIN)
    coordinator = (
        NetBirdTopologyCoordinator(hass, entry, client)
        if topology
        else NetBirdPeerCoordinator(hass, entry, client)
    )
    calls = []

    def once(data: object) -> None:
        calls.append(data)
        remove()

    remove = coordinator.async_add_successful_refresh_listener(once)
    await coordinator.async_refresh()
    await coordinator.async_refresh()
    assert calls == [coordinator.data]


@pytest.mark.parametrize("section", ["routers", "resources"])
@pytest.mark.parametrize("inventory", [{}, ["missing"]])
async def test_setup_and_runtime_agree_on_invalid_inventory(
    hass: HomeAssistant, section: str, inventory: object
) -> None:
    client = NetBirdApiClient(AsyncMock(), "synthetic")
    data = {
        "/api/networks": [{"id": "n", "name": "Test", section: inventory}],
        "/api/networks/n/resources": [],
        "/api/networks/n/routers": [],
    }
    with patch.object(
        NetBirdApiClient, "_async_get_json", side_effect=lambda path: data[path]
    ) as requests:
        with pytest.raises(NetBirdSchemaError):
            await _async_validate_topology_contract(client)
        assert requests.await_count <= 3
        requests.reset_mock()
        topology = NetBirdTopologyCoordinator(
            hass, MockConfigEntry(domain=DOMAIN), client
        )
        snapshot = await topology._async_update_data()
        assert snapshot.incomplete_sections == 1
        assert getattr(snapshot.networks[0], section) is None
        assert requests.await_count == 3
