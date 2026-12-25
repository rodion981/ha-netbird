"""Home Assistant tests for topology summary and resource entities."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateReportedData, HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_state_report_event
from pytest_homeassistant_custom_component.common import (  # type: ignore[import-untyped]
    MockConfigEntry,
)

from custom_components.netbird.api import NetBirdPermissionError, NetBirdTransportError
from custom_components.netbird.const import CONF_ACCOUNT_ID, CONF_API_TOKEN, DOMAIN
from custom_components.netbird.models import (
    NetBirdAccount,
    NetBirdNetwork,
    NetBirdPeer,
    NetBirdResource,
    NetBirdRouter,
)
from custom_components.netbird.routing import routing_health

ACCOUNT = "topology-account"
NETWORK = NetBirdNetwork("network-1", "Home LAN")
RESOURCE = NetBirdResource(
    "resource-1", "network-1", "Home subnet", "192.0.2.0/24", "subnet", True
)
ROUTER = NetBirdRouter("router-1", "network-1", True, peer_id="peer-1")


@pytest.fixture
def topology_client() -> Iterator[MagicMock]:
    """Provide one complete topology and peer snapshot."""
    with patch("custom_components.netbird.NetBirdApiClient") as client_class:
        client = client_class.return_value
        client.async_get_account = AsyncMock(return_value=NetBirdAccount(ACCOUNT))
        client.async_get_peers = AsyncMock(
            return_value=(NetBirdPeer("peer-1", name="Router", connected=True),)
        )
        client.async_get_networks = AsyncMock(return_value=(NETWORK,))
        client.async_get_network_resources = AsyncMock(return_value=(RESOURCE,))
        client.async_get_network_routers = AsyncMock(return_value=(ROUTER,))
        yield client


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: "test-token"},
        unique_id=ACCOUNT,
        version=2,
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return entry


def _entity_id(hass: HomeAssistant, platform: str, unique_id: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    assert entity_id is not None
    return entity_id


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


async def test_account_network_and_resource_entities(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    """A complete snapshot exposes useful totals and resource details."""
    entry = await _setup(hass)
    assert _state(hass, _entity_id(hass, "sensor", f"{ACCOUNT}:network_count")) == "1"
    assert _state(hass, _entity_id(hass, "sensor", f"{ACCOUNT}:resource_count")) == "1"
    assert (
        _state(
            hass,
            _entity_id(hass, "sensor", f"{ACCOUNT}:network:network-1:router_count"),
        )
        == "1"
    )
    assert (
        _state(
            hass,
            _entity_id(
                hass,
                "sensor",
                f"{ACCOUNT}:network:network-1:connected_routing_peers",
            ),
        )
        == "1"
    )
    assert (
        _state(
            hass,
            _entity_id(
                hass,
                "sensor",
                f"{ACCOUNT}:network:network-1:resource:resource-1:address",
            ),
        )
        == "192.0.2.0/24"
    )
    assert (
        _state(
            hass,
            _entity_id(
                hass,
                "binary_sensor",
                f"{ACCOUNT}:network:network-1:resource:resource-1:enabled",
            ),
        )
        == "on"
    )
    assert (
        _state(
            hass,
            _entity_id(
                hass,
                "binary_sensor",
                f"{ACCOUNT}:network:network-1:resource:resource-1:routing_available",
            ),
        )
        == "on"
    )

    devices = dr.async_get(hass)
    network_device = devices.async_get_device_by_identifier(
        (DOMAIN, f"{ACCOUNT}:network:network-1"), entry.entry_id
    )
    resource_device = devices.async_get_device_by_identifier(
        (DOMAIN, f"{ACCOUNT}:network:network-1:resource:resource-1"), entry.entry_id
    )
    assert network_device is not None
    assert resource_device is not None
    assert resource_device.via_device_id == network_device.id
    assert (
        network_device.configuration_url
        == "https://app.netbird.io/network?id=network-1"
    )
    assert (
        resource_device.configuration_url
        == "https://app.netbird.io/network?id=network-1&resource=resource-1"
    )


async def test_partial_resource_failure_is_not_reported_as_zero(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    """Failed nested sections become unavailable while routers remain usable."""
    entry = await _setup(hass)
    topology_client.async_get_network_resources.side_effect = NetBirdTransportError(
        "safe"
    )

    await entry.runtime_data.topology_coordinator.async_refresh()
    await hass.async_block_till_done()

    assert (
        _state(hass, _entity_id(hass, "sensor", f"{ACCOUNT}:resource_count"))
        == STATE_UNAVAILABLE
    )
    assert (
        _state(
            hass,
            _entity_id(hass, "sensor", f"{ACCOUNT}:network:network-1:resource_count"),
        )
        == STATE_UNAVAILABLE
    )
    assert (
        _state(
            hass,
            _entity_id(hass, "sensor", f"{ACCOUNT}:network:network-1:router_count"),
        )
        == "1"
    )


async def test_group_router_connected_peers_are_counted_once(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    """Group-derived peers participate in the network summary without duplicates."""
    topology_client.async_get_peers.return_value = (
        NetBirdPeer(
            "peer-1", connected=True, group_ids=("group-1",), groups_present=True
        ),
        NetBirdPeer(
            "peer-2", connected=False, group_ids=("group-1",), groups_present=True
        ),
    )
    topology_client.async_get_network_routers.return_value = (
        ROUTER,
        NetBirdRouter("router-2", "network-1", True, peer_group_ids=("group-1",)),
    )

    await _setup(hass)

    assert (
        _state(
            hass,
            _entity_id(
                hass,
                "sensor",
                f"{ACCOUNT}:network:network-1:connected_routing_peers",
            ),
        )
        == "1"
    )


@pytest.mark.parametrize(
    "peers",
    [
        (NetBirdPeer("peer-1", connected=True),),
        (
            NetBirdPeer(
                "peer-1",
                connected=None,
                group_ids=("group-1",),
                groups_present=True,
            ),
        ),
    ],
    ids=("missing-group-membership", "unknown-connected-state"),
)
async def test_incomplete_connected_routing_count_is_unavailable(
    hass: HomeAssistant,
    topology_client: MagicMock,
    peers: tuple[NetBirdPeer, ...],
) -> None:
    """Incomplete routing or connection data never appears as a lower count."""
    topology_client.async_get_peers.return_value = peers
    topology_client.async_get_network_routers.return_value = (
        NetBirdRouter("router-2", "network-1", True, peer_group_ids=("group-1",)),
    )

    await _setup(hass)

    assert (
        _state(
            hass,
            _entity_id(
                hass,
                "sensor",
                f"{ACCOUNT}:network:network-1:connected_routing_peers",
            ),
        )
        == STATE_UNAVAILABLE
    )


async def test_resource_routing_availability_reacts_to_both_coordinators(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    """Routing availability follows peer state and resource/router topology."""
    group_router = NetBirdRouter(
        "router-2", "network-1", True, peer_group_ids=("group-1",)
    )
    topology_client.async_get_peers.return_value = (
        NetBirdPeer(
            "peer-1", connected=True, group_ids=("group-1",), groups_present=True
        ),
    )
    topology_client.async_get_network_routers.return_value = (group_router,)
    entry = await _setup(hass)
    entity_id = _entity_id(
        hass,
        "binary_sensor",
        f"{ACCOUNT}:network:network-1:resource:resource-1:routing_available",
    )

    assert _state(hass, entity_id) == "on"

    topology_client.async_get_peers.return_value = (
        NetBirdPeer(
            "peer-1", connected=False, group_ids=("group-1",), groups_present=True
        ),
    )
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, entity_id) == "off"

    topology_client.async_get_peers.return_value = (
        NetBirdPeer(
            "peer-1", connected=None, group_ids=("group-1",), groups_present=True
        ),
    )
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, entity_id) == STATE_UNAVAILABLE

    topology_client.async_get_network_resources.return_value = (
        NetBirdResource(
            "resource-1",
            "network-1",
            "Home subnet",
            "192.0.2.0/24",
            "subnet",
            False,
        ),
    )
    await entry.runtime_data.topology_coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, entity_id) == "off"


async def test_resource_routing_availability_handles_router_sections(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    """No routers is false while a failed router section is unavailable."""
    topology_client.async_get_network_routers.return_value = ()
    entry = await _setup(hass)
    entity_id = _entity_id(
        hass,
        "binary_sensor",
        f"{ACCOUNT}:network:network-1:resource:resource-1:routing_available",
    )

    assert _state(hass, entity_id) == "off"

    topology_client.async_get_network_routers.side_effect = NetBirdTransportError(
        "safe"
    )
    await entry.runtime_data.topology_coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, entity_id) == STATE_UNAVAILABLE


async def test_stale_resource_and_network_devices_are_removed(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    """Ten complete absences remove only integration-owned topology devices."""
    entry = await _setup(hass)
    devices = dr.async_get(hass)
    resource_id = _entity_id(
        hass,
        "sensor",
        f"{ACCOUNT}:network:network-1:resource:resource-1:address",
    )
    topology_client.async_get_networks.return_value = ()

    for _ in range(10):
        await entry.runtime_data.topology_coordinator.async_refresh()
    await hass.async_block_till_done()

    assert er.async_get(hass).async_get(resource_id) is None
    assert (
        devices.async_get_device_by_identifier(
            (DOMAIN, f"{ACCOUNT}:network:network-1:resource:resource-1"),
            entry.entry_id,
        )
        is None
    )
    assert (
        devices.async_get_device_by_identifier(
            (DOMAIN, f"{ACCOUNT}:network:network-1"), entry.entry_id
        )
        is None
    )

    topology_client.async_get_networks.return_value = (NETWORK,)
    await entry.runtime_data.topology_coordinator.async_refresh()
    await hass.async_block_till_done()

    assert (
        _state(
            hass,
            _entity_id(
                hass,
                "sensor",
                f"{ACCOUNT}:network:network-1:connected_routing_peers",
            ),
        )
        == "1"
    )
    assert (
        _state(
            hass,
            _entity_id(
                hass,
                "sensor",
                f"{ACCOUNT}:network:network-1:resource:resource-1:address",
            ),
        )
        == "192.0.2.0/24"
    )
    assert (
        _state(
            hass,
            _entity_id(
                hass,
                "binary_sensor",
                f"{ACCOUNT}:network:network-1:resource:resource-1:enabled",
            ),
        )
        == "on"
    )


async def test_reload_preserves_retained_resource_entities(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    """Reload retains unavailable resources until the cleanup threshold."""
    entry = await _setup(hass)
    registry = er.async_get(hass)
    devices = dr.async_get(hass)
    address_id = _entity_id(
        hass,
        "sensor",
        f"{ACCOUNT}:network:network-1:resource:resource-1:address",
    )
    enabled_id = _entity_id(
        hass,
        "binary_sensor",
        f"{ACCOUNT}:network:network-1:resource:resource-1:enabled",
    )
    resource_device = devices.async_get_device_by_identifier(
        (DOMAIN, f"{ACCOUNT}:network:network-1:resource:resource-1"),
        entry.entry_id,
    )
    assert resource_device is not None

    topology_client.async_get_network_resources.return_value = ()
    await entry.runtime_data.topology_coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, address_id) == STATE_UNAVAILABLE
    assert _state(hass, enabled_id) == STATE_UNAVAILABLE

    old_topology = entry.runtime_data.topology_coordinator
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)

    assert entry.runtime_data.topology_coordinator is not old_topology
    assert registry.async_get(address_id) is not None
    assert registry.async_get(enabled_id) is not None
    assert _state(hass, address_id) == STATE_UNAVAILABLE
    assert _state(hass, enabled_id) == STATE_UNAVAILABLE
    reloaded_device = devices.async_get_device_by_identifier(
        (DOMAIN, f"{ACCOUNT}:network:network-1:resource:resource-1"),
        entry.entry_id,
    )
    assert reloaded_device is not None
    assert reloaded_device.id == resource_device.id

    topology_client.async_get_network_resources.return_value = (RESOURCE,)
    await entry.runtime_data.topology_coordinator.async_refresh()
    await hass.async_block_till_done()

    assert (
        _entity_id(
            hass,
            "sensor",
            f"{ACCOUNT}:network:network-1:resource:resource-1:address",
        )
        == address_id
    )
    assert (
        _entity_id(
            hass,
            "binary_sensor",
            f"{ACCOUNT}:network:network-1:resource:resource-1:enabled",
        )
        == enabled_id
    )
    assert _state(hass, address_id) == "192.0.2.0/24"
    assert _state(hass, enabled_id) == "on"


async def test_foreign_device_association_blocks_topology_cleanup(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    """Cleanup preserves a resource device shared with another config entry."""
    entry = await _setup(hass)
    devices = dr.async_get(hass)
    identifier = (DOMAIN, f"{ACCOUNT}:network:network-1:resource:resource-1")
    resource_device = devices.async_get_device_by_identifier(identifier, entry.entry_id)
    assert resource_device is not None
    foreign = MockConfigEntry(domain="test", unique_id="foreign")
    foreign.add_to_hass(hass)
    er.async_get(hass).async_get_or_create(
        "sensor",
        "test",
        "foreign-resource-association",
        config_entry=foreign,
        device_id=resource_device.id,
    )
    topology_client.async_get_networks.return_value = ()

    for _ in range(10):
        await entry.runtime_data.topology_coordinator.async_refresh()
    await hass.async_block_till_done()

    assert devices.async_get(resource_device.id) is not None


@pytest.mark.parametrize("reload_entry", [False, True])
async def test_peer_cleanup_preserves_active_topology(
    hass: HomeAssistant, topology_client: MagicMock, reload_entry: bool
) -> None:
    """Peer absences must never classify network/resource devices as peers."""
    entry = await _setup(hass)
    if reload_entry:
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
    registry = er.async_get(hass)
    before = {
        entity.unique_id: entity.entity_id
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
        if ":network:" in entity.unique_id
    }
    for _ in range(11):
        await entry.runtime_data.coordinator.async_refresh()
        await hass.async_block_till_done()
    after = {
        entity.unique_id: entity.entity_id
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id)
        if ":network:" in entity.unique_id
    }
    assert after == before
    assert not [key for key in ir.async_get(hass).issues if key[0] == DOMAIN]


async def test_resource_name_refresh_preserves_user_name_and_entity_id(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    entry = await _setup(hass)
    registry = er.async_get(hass)
    unique_id = f"{ACCOUNT}:network:network-1:resource:resource-1:address"
    entity_id = _entity_id(hass, "sensor", unique_id)
    entity = registry.async_get(entity_id)
    assert entity is not None
    assert entity.device_id is not None
    devices = dr.async_get(hass)
    devices.async_update_device(entity.device_id, name_by_user="My resource")
    topology_client.async_get_network_resources.return_value = (
        replace(RESOURCE, name="Renamed resource"),
    )
    await entry.runtime_data.topology_coordinator.async_refresh()
    await hass.async_block_till_done()
    device = devices.async_get(entity.device_id)
    assert device is not None
    assert device.name == "Renamed resource"
    assert device.name_by_user == "My resource"
    assert _entity_id(hass, "sensor", unique_id) == entity_id


async def test_partial_sections_do_not_advance_cleanup(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    entry = await _setup(hass)
    coordinator = entry.runtime_data.topology_coordinator
    registry = er.async_get(hass)
    entity_id = _entity_id(
        hass, "sensor", f"{ACCOUNT}:network:network-1:resource:resource-1:address"
    )
    topology_client.async_get_network_resources.return_value = ()
    for _ in range(9):
        await coordinator.async_refresh()
    topology_client.async_get_network_resources.side_effect = NetBirdTransportError(
        "safe"
    )
    for _ in range(2):
        await coordinator.async_refresh()
    assert registry.async_get(entity_id) is not None
    topology_client.async_get_network_resources.side_effect = None
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert registry.async_get(entity_id) is None


async def test_routing_cache_scoped_to_network_and_snapshot(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    topology_client.async_get_network_resources.return_value = tuple(
        replace(RESOURCE, id=f"r-{i}") for i in range(8)
    )
    with patch(
        "custom_components.netbird.topology.routing_health",
        wraps=routing_health,
    ) as resolve:
        entry = await _setup(hass)
        assert resolve.call_count == 1
        topology_client.async_get_peers.return_value = ()
        await entry.runtime_data.coordinator.async_refresh()
        assert resolve.call_count == 2
        topology_client.async_get_network_routers.return_value = ()
        await entry.runtime_data.topology_coordinator.async_refresh()
        assert resolve.call_count == 3


async def test_ambiguous_resource_device_is_preserved(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    entry = await _setup(hass)
    devices = dr.async_get(hass)
    identifier = (DOMAIN, f"{ACCOUNT}:network:network-1:resource:resource-1")
    device = devices.async_get_device_by_identifier(identifier, entry.entry_id)
    assert device is not None
    devices.async_update_device(
        device.id, new_identifiers={identifier, ("other", "foreign")}
    )
    topology_client.async_get_network_resources.return_value = ()
    for _ in range(10):
        await entry.runtime_data.topology_coordinator.async_refresh()
    assert devices.async_get(device.id) is not None
    assert _entity_id(hass, "sensor", f"{identifier[1]}:address")


async def test_routing_redundancy_tracks_only_known_management_peers(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    peers = (
        NetBirdPeer(
            "peer-1", connected=True, group_ids=("group",), groups_present=True
        ),
        NetBirdPeer(
            "peer-2", connected=True, group_ids=("group",), groups_present=True
        ),
    )
    topology_client.async_get_peers.return_value = peers
    topology_client.async_get_network_routers.return_value = (
        ROUTER,
        replace(ROUTER, id="group-router", peer_id=None, peer_group_ids=("group",)),
        replace(ROUTER, id="disabled-router", peer_id="missing", enabled=False),
    )
    entry = await _setup(hass)
    prefix = f"{ACCOUNT}:network:network-1"
    redundancy = _entity_id(hass, "binary_sensor", f"{prefix}:routing_redundancy_lost")
    routing = _entity_id(
        hass, "binary_sensor", f"{prefix}:resource:resource-1:routing_available"
    )
    assert _state(hass, redundancy) == "off"
    assert _state(hass, routing) == "on"
    for states, expected in (
        ((True, False), ("on", "on")),
        ((False, False), ("on", "off")),
        ((True, None), (STATE_UNKNOWN, "on")),
    ):
        topology_client.async_get_peers.return_value = tuple(
            replace(peer, connected=connected)
            for peer, connected in zip(peers, states, strict=True)
        )
        await entry.runtime_data.coordinator.async_refresh()
        assert (_state(hass, redundancy), _state(hass, routing)) == expected

    topology_client.async_get_peers.return_value = (
        peers[0],
        replace(peers[1], group_ids=None),
    )
    await entry.runtime_data.coordinator.async_refresh()
    assert _state(hass, redundancy) == STATE_UNKNOWN
    assert _state(hass, routing) == "on"
    topology_client.async_get_network_routers.assert_awaited_once()

    topology_client.async_get_peers.return_value = (peers[0],)
    await entry.runtime_data.coordinator.async_refresh()
    assert _state(hass, redundancy) == STATE_UNKNOWN
    assert _state(hass, routing) == "on"
    topology_client.async_get_network_routers.side_effect = NetBirdPermissionError(
        "private-canary"
    )
    await entry.runtime_data.topology_coordinator.async_refresh()
    assert _state(hass, redundancy) == STATE_UNAVAILABLE
    assert _state(hass, routing) == STATE_UNAVAILABLE


async def test_policy_and_collection_health_recover_independently(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    entry = await _setup(hass)
    prefix = f"{ACCOUNT}:network:network-1"
    applied = _entity_id(hass, "sensor", f"{prefix}:applied_policy_count")
    policy_warning = _entity_id(
        hass, "binary_sensor", f"{prefix}:enabled_resources_without_policies"
    )
    collection = _entity_id(hass, "binary_sensor", f"{ACCOUNT}:collection_problem")
    assert _state(hass, applied) == _state(hass, policy_warning) == STATE_UNKNOWN
    assert _state(hass, collection) == "off"
    topology = entry.runtime_data.topology_coordinator
    peers = entry.runtime_data.coordinator

    reports: list[Event[EventStateReportedData]] = []

    @callback
    def report(event: Event[EventStateReportedData]) -> None:
        reports.append(event)

    cancel = async_track_state_report_event(hass, collection, report)
    try:
        for policy_ids, count, warning in (
            ((), "0", "on"),
            (("one", "one", "two"), "2", "off"),
        ):
            topology_client.async_get_networks.return_value = (
                replace(NETWORK, policy_ids=policy_ids, policies_present=True),
            )
            await topology.async_refresh()
            await hass.async_block_till_done()
            assert _state(hass, applied) == count
            assert _state(hass, policy_warning) == warning
        assert not reports
    finally:
        cancel()

    empty_policy_network = replace(NETWORK, policy_ids=(), policies_present=True)
    topology_client.async_get_networks.return_value = (empty_policy_network,)
    topology_client.async_get_network_resources.return_value = (
        replace(RESOURCE, enabled=False),
    )
    await topology.async_refresh()
    assert _state(hass, policy_warning) == "off"

    topology_client.async_get_networks.return_value = (
        replace(empty_policy_network, resource_ids=("resource-1",)),
    )
    topology_client.async_get_network_resources.return_value = ()
    for _ in range(11):
        await topology.async_refresh()
    assert _state(hass, applied) == "0"
    assert _state(hass, policy_warning) == STATE_UNAVAILABLE
    assert _state(hass, collection) == "on"
    health = hass.states.get(collection)
    assert health is not None
    assert health.attributes["incomplete_topology_sections"] == 1
    assert health.attributes["topology_collection_failed"] is False
    assert _entity_id(hass, "sensor", f"{prefix}:resource:resource-1:address")

    topology_client.async_get_networks.side_effect = NetBirdTransportError(
        "private-canary"
    )
    await topology.async_refresh()
    topology_client.async_get_peers.side_effect = NetBirdTransportError(
        "private-canary"
    )
    await peers.async_refresh()
    health = hass.states.get(collection)
    assert health is not None
    assert health.attributes["peer_collection_failed"] is True
    assert health.attributes["topology_collection_failed"] is True
    assert health.attributes["incomplete_topology_sections"] is None
    assert health.state == "on"
    topology_client.async_get_networks.side_effect = None
    topology_client.async_get_network_resources.return_value = (RESOURCE,)
    await topology.async_refresh()
    assert _state(hass, policy_warning) == "on"
    assert _state(hass, collection) == "on"
    topology_client.async_get_peers.side_effect = None
    await peers.async_refresh()
    assert _state(hass, collection) == "off"


@pytest.mark.parametrize("groups", [("g",), ()], ids=["group", "missing-target"])
async def test_disputed_group_visibility_and_recovery(
    hass: HomeAssistant, topology_client: MagicMock, groups: tuple[str, ...]
) -> None:
    peers = tuple(
        NetBirdPeer(
            key,
            connected=True,
            group_ids=("g",),
            groups_present=True,
            login_expired=False,
        )
        for key in ("a", "b")
    )
    topology_client.async_get_peers.return_value = peers
    topology_client.async_get_network_routers.return_value = (
        replace(ROUTER, peer_id=None, peer_group_ids=groups),
    )
    entry = await _setup(hass)
    prefix = f"{ACCOUNT}:network:network-1"
    problem = _entity_id(hass, "binary_sensor", f"{ACCOUNT}:collection_problem")
    expired = _entity_id(hass, "sensor", f"{ACCOUNT}:expired_login_count")
    lost = _entity_id(hass, "binary_sensor", f"{prefix}:routing_redundancy_lost")
    route = _entity_id(
        hass, "binary_sensor", f"{prefix}:resource:resource-1:routing_available"
    )
    count = _entity_id(hass, "sensor", f"{prefix}:connected_routing_peers")
    topology_client.async_get_peers.return_value = ()
    coordinator = entry.runtime_data.coordinator
    await coordinator.async_refresh()
    assert _state(hass, lost) == _state(hass, expired) == STATE_UNKNOWN
    assert _state(hass, count) == _state(hass, route) == STATE_UNAVAILABLE
    status = hass.states.get(problem)
    assert status
    assert status.state == "on"
    assert status.attributes["peer_visibility_incomplete"]
    if not groups:
        assert entry.runtime_data.peer_lifecycle.incident is None
        topology_client.async_get_network_routers.return_value = (
            replace(ROUTER, peer_id=None, peer_group_ids=("g",)),
        )
        await entry.runtime_data.topology_coordinator.async_refresh()
    topology_client.async_get_peers.return_value = peers
    await coordinator.async_refresh()
    assert _state(hass, problem) == _state(hass, lost) == "off"
    assert _state(hass, expired) == "0"
    assert _state(hass, count) == "2"
    assert _state(hass, route) == "on"


async def test_new_router_reveals_missing_peer_without_cleanup_candidate(
    hass: HomeAssistant, topology_client: MagicMock
) -> None:
    topology_client.async_get_peers.return_value = (
        NetBirdPeer("peer-1", connected=True, login_expired=False),
    )
    entry = await _setup(hass)
    problem = _entity_id(hass, "binary_sensor", f"{ACCOUNT}:collection_problem")
    expired = _entity_id(hass, "sensor", f"{ACCOUNT}:expired_login_count")
    topology = entry.runtime_data.topology_coordinator
    topology_client.async_get_network_routers.return_value = (
        replace(ROUTER, peer_id="never-seen"),
    )
    await topology.async_refresh()
    assert _state(hass, problem) == "on"
    assert _state(hass, expired) == STATE_UNKNOWN
    assert not [key for key in ir.async_get(hass).issues if key[0] == DOMAIN]
    topology_client.async_get_networks.side_effect = NetBirdPermissionError("denied")
    await topology.async_refresh()
    assert _state(hass, expired) == STATE_UNKNOWN
    topology_client.async_get_networks.side_effect = None
    topology_client.async_get_network_routers.side_effect = NetBirdPermissionError(
        "denied"
    )
    await topology.async_refresh()
    assert _state(hass, expired) == STATE_UNKNOWN
    topology_client.async_get_network_routers.side_effect = None
    topology_client.async_get_network_routers.return_value = (ROUTER,)
    await topology.async_refresh()
    assert _state(hass, problem) == "off"
    assert _state(hass, expired) == "0"
    topology_client.async_get_peers.assert_awaited_once()
