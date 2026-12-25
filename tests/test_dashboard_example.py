"""Contract tests for the dependency-free NetBird dashboard example."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
import yaml  # type: ignore[import-untyped]
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.template import Template
from pytest_homeassistant_custom_component.common import (  # type: ignore[import-untyped]
    MockConfigEntry,
)

from custom_components.netbird.api import NetBirdTransportError
from custom_components.netbird.const import CONF_ACCOUNT_ID, CONF_API_TOKEN, DOMAIN
from custom_components.netbird.models import (
    NetBirdAccount,
    NetBirdNetwork,
    NetBirdPeer,
    NetBirdResource,
    NetBirdRouter,
)

ROOT = Path(__file__).parents[1]
DASHBOARD_EN = ROOT / "examples" / "netbird-dashboard.yaml"
DASHBOARD_UK = ROOT / "examples" / "netbird-dashboard.uk.yaml"
CARD_EN = ROOT / "examples" / "netbird-card.yaml"
CARD_UK = ROOT / "examples" / "netbird-card.uk.yaml"


def _dashboard(path: Path = DASHBOARD_EN) -> dict[str, Any]:
    """Load the dashboard example."""
    dashboard = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(dashboard, dict)
    return dashboard


def _markdown_contents(dashboard: dict[str, Any]) -> list[str]:
    """Return the six Markdown bodies from the Sections view."""
    return [
        card["content"]
        for section in dashboard["views"][0]["sections"]
        for card in section["cards"]
        if card["type"] == "markdown" and not card.get("text_only")
    ]


@pytest.mark.parametrize(
    ("path", "headings"),
    [
        (
            DASHBOARD_EN,
            [
                "Overview",
                "Networks",
                "Network resources",
                "Online peers",
                "Offline peers",
                "Warnings",
            ],
        ),
        (
            DASHBOARD_UK,
            [
                "Огляд",
                "Мережі",
                "Мережеві ресурси",
                "Піри онлайн",
                "Піри офлайн",
                "Попередження",
            ],
        ),
    ],
)
def test_dashboard_uses_native_dynamic_discovery(
    path: Path, headings: list[str]
) -> None:
    source = path.read_text(encoding="utf-8")
    dashboard = _dashboard(path)
    view = dashboard["views"][0]
    cards = [card for section in view["sections"] for card in section["cards"]]

    assert view["type"] == "sections"
    assert view["max_columns"] == 2
    assert {card["type"] for card in cards} == {"heading", "markdown"}
    assert [card["heading"] for card in cards if card["type"] == "heading"] == headings[
        :3
    ]
    titles = [card["content"] for card in cards if card.get("text_only")]
    assert len(titles) == 3
    for title, label in zip(titles, headings[3:], strict=True):
        assert label in title
        assert "<ha-icon" in title
    assert "custom:auto-entities" not in source
    assert 'integration_entities("netbird")' in source
    assert "netbird_key" in source
    assert "routing_available" in source
    assert "as_local" in source
    assert "device_id(" in source
    assert "device_entities(" in source
    assert "| Name |" not in source


@pytest.mark.parametrize(
    ("path", "empty_messages", "overview"),
    [
        (
            DASHBOARD_EN,
            (
                "No peer entities found",
                "No networks found",
                "No network resources found",
            ),
            "— / — · Connected peers",
        ),
        (
            DASHBOARD_UK,
            (
                "Пірів не знайдено",
                "Мереж не знайдено",
                "Мережевих ресурсів не знайдено",
            ),
            "— / — · Підключені піри",
        ),
    ],
)
def test_dashboard_jinja_is_valid_and_empty_state_renders(
    hass: HomeAssistant,
    path: Path,
    empty_messages: tuple[str, str, str],
    overview: str,
) -> None:
    rendered_cards: list[str] = []
    for content in _markdown_contents(_dashboard(path)):
        template = Template(content, hass)
        template.ensure_valid()
        rendered_cards.append(template.async_render(parse_result=False))

    rendered = "\n".join(rendered_cards)
    for message in empty_messages:
        assert message in rendered
    assert overview in rendered
    assert "<ha-alert" not in rendered


async def test_dashboard_populated_sections_are_compact_and_operational(
    hass: HomeAssistant,
) -> None:
    """Render concise mobile-safe summaries from real integration entities."""
    account_id = "dashboard-account"
    network = NetBirdNetwork(
        "network-1", "Home LAN", policy_ids=(), policies_present=True
    )
    resource = NetBirdResource(
        "resource-1", "network-1", "Home subnet", "192.0.2.0/24", "subnet", True
    )
    router = NetBirdRouter("router-1", "network-1", True, peer_id="peer-1")
    with patch("custom_components.netbird.NetBirdApiClient") as client_class:
        client = client_class.return_value
        client.async_get_account = AsyncMock(return_value=NetBirdAccount(account_id))
        client.async_get_peers = AsyncMock(
            return_value=(
                NetBirdPeer(
                    "peer-1",
                    name="Demo peer",
                    ip="192.0.2.10",
                    connected=True,
                    last_seen=datetime(2026, 9, 27, 18, 16, 5, tzinfo=UTC),
                    last_login=datetime(2026, 9, 27, 17, 5, 0, tzinfo=UTC),
                    ssh_enabled=True,
                    ephemeral=False,
                    login_expired=True,
                    accessible_peers_count=1,
                ),
            )
        )
        client.async_get_networks = AsyncMock(return_value=(network,))
        client.async_get_network_resources = AsyncMock(return_value=(resource,))
        client.async_get_network_routers = AsyncMock(return_value=(router,))
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_ACCOUNT_ID: account_id, CONF_API_TOKEN: "test-token"},
            title="Home Lab",
            unique_id=account_id,
            version=2,
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    rendered = "\n".join(
        Template(content, hass).async_render(parse_result=False)
        for content in _markdown_contents(_dashboard(DASHBOARD_EN))
    )
    assert "**🟢 1 / 1 · Connected peers" in rendered
    assert "Resources: **1 / 1 enabled" in rendered
    assert "Routers: **1 / 1 enabled" in rendered
    assert "**Demo peer** · `192.0.2.10`" in rendered
    assert "Last seen 27.09\u00a0·" in rendered
    assert "· Login\u00a027.09\u00a0·" in rendered
    assert "Accessible peers 1 · SSH" in rendered
    assert "<strong>Demo peer</strong> · Login expired" in rendered
    assert "Ephemeral" not in rendered
    assert "**Home LAN**" in rendered
    assert "Resources: **1/1** · Routers: **1/1**" in rendered
    assert "Connected routing peers: **1**" in rendered
    assert "Applied policies **0**" in rendered
    assert "⚠️ Enabled resources without network policies" in rendered
    assert "API collection problem" not in rendered
    assert "**Home subnet** · Home LAN" in rendered
    assert "`192.0.2.0/24` · subnet · 🟢 Connected routing peer" in rendered
    assert "2026-09-27T18:16:05+00:00" not in rendered

    rendered_uk = "\n".join(
        Template(content, hass).async_render(parse_result=False)
        for content in _markdown_contents(_dashboard(DASHBOARD_UK))
    )
    assert "**🟢 1 / 1 · Підключені піри" in rendered_uk
    assert "Ресурси: **1 / 1 увімкнено" in rendered_uk
    assert "**Demo peer** · `192.0.2.10`" in rendered_uk
    assert "Доступні піри 1" in rendered_uk
    assert "<strong>Demo peer</strong> · Термін входу минув" in rendered_uk
    assert "Ресурси: **1/1** · Маршрутизатори: **1/1**" in rendered_uk
    assert "Підключені піри маршрутизації: **1**" in rendered_uk
    assert "Застосовані політики **0**" in rendered_uk
    assert "⚠️ Активні ресурси без політик мережі" in rendered_uk
    assert "`192.0.2.0/24` · subnet · 🟢 Підключений пір маршрутизації" in rendered_uk

    for path in (CARD_EN, CARD_UK):
        card = _dashboard(path)
        assert card["type"] == "markdown"
        assert card["title"] == "NetBird"
        source = path.read_text(encoding="utf-8")
        assert 'integration_entities("netbird")' in source
        assert "binary_sensor.demo_peer_connection" not in source
        template = Template(card["content"], hass)
        template.ensure_valid()
        rendered_card = template.async_render(parse_result=False)
        assert "🟢 1 / 1" in rendered_card
        assert "Demo peer" in rendered_card
        assert "Home Lab" in rendered_card
        assert rendered_card.count("1/1") == 2

    connection = hass.states.get("binary_sensor.demo_peer_connection")
    ip_address = hass.states.get("sensor.demo_peer_ip_address")
    assert connection is not None
    assert ip_address is not None
    registry_entities = er.async_get(hass)
    peer_device = registry_entities.async_get(connection.entity_id)
    assert peer_device is not None
    diagnostics = {
        "hostname": "lab-node",
        "ipv6_address": "2001:db8:abcd:1234:abcd:1234:abcd:1234",
        "dns_label": "lab-node.example",
        "operating_system": "Linux",
    }
    for key, value in diagnostics.items():
        diagnostic = registry_entities.async_get_or_create(
            "sensor",
            DOMAIN,
            f"demo:{key}",
            config_entry=entry,
            device_id=peer_device.device_id,
        )
        hass.states.async_set(diagnostic.entity_id, value, {"netbird_key": key})
    for path in (DASHBOARD_EN, DASHBOARD_UK):
        peer_template = _markdown_contents(_dashboard(path))[3]
        details = Template(peer_template, hass).async_render(parse_result=False)
        for value in diagnostics.values():
            assert value in details

    dashboard = _dashboard(DASHBOARD_EN)
    groups = _markdown_contents(dashboard)
    counters = [
        Template(card["content"], hass)
        for card in dashboard["views"][0]["sections"][1]["cards"][:4:2]
    ]

    def check_counts(online: int, offline: int) -> None:
        for template, count in zip(counters, (online, offline), strict=True):
            assert template.async_render(parse_result=False).endswith(f"({count})")

    check_counts(1, 0)
    for state, label in (("unknown", "unknown"), ("unavailable", "unavailable")):
        hass.states.async_set(connection.entity_id, state, connection.attributes)
        online, offline, warnings = [
            Template(group, hass).async_render(parse_result=False)
            for group in groups[3:]
        ]
        check_counts(0, 0)
        assert "Demo peer" not in online + offline
        assert f"<strong>Demo peer</strong> · Connection {label}" in warnings
    hass.states.async_set(connection.entity_id, "off", connection.attributes)
    check_counts(0, 1)
    hass.states.async_set(ip_address.entity_id, "unavailable", ip_address.attributes)
    degraded = "\n".join(
        Template(content, hass).async_render(parse_result=False)
        for content in _markdown_contents(_dashboard(DASHBOARD_EN))
    )
    assert "**Demo peer** · `Unavailable`" in degraded
    assert "Last seen 27.09" in degraded

    client.async_get_network_routers.side_effect = NetBirdTransportError("safe")
    await entry.runtime_data.topology_coordinator.async_refresh()
    await hass.async_block_till_done()
    degraded_network = hass.states.get("sensor.home_lan_connected_routing_peers")
    assert degraded_network is not None
    assert degraded_network.state == "unavailable"
    assert degraded_network.attributes["netbird_key"] == "connected_routing_peers"
    degraded = "\n".join(
        Template(content, hass).async_render(parse_result=False)
        for content in _markdown_contents(_dashboard(DASHBOARD_EN))
    )
    assert "**Home LAN**" in degraded
    assert "Routers: **Unavailable/Unavailable**" in degraded

    registry = dr.async_get(hass)
    for device in dr.async_entries_for_config_entry(registry, entry.entry_id):
        registry.async_update_device(device.id, name_by_user=f"Custom {device.name}")
    for path in (DASHBOARD_EN, DASHBOARD_UK):
        renamed = "\n".join(
            Template(content, hass).async_render(parse_result=False)
            for content in _markdown_contents(_dashboard(path))
        )
        assert "**Custom Demo peer**" in renamed
        assert "**Custom Home LAN**" in renamed
        assert "**Custom Home subnet** · Custom Home LAN" in renamed


@pytest.mark.parametrize("path", [DASHBOARD_EN, DASHBOARD_UK])
def test_dashboard_overview_keeps_accounts_and_unknown_values_separate(
    hass: HomeAssistant, path: Path
) -> None:
    """Account discovery does not rely on a device name or mix entry totals."""
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    sources: dict[str, dict[str, str]] = {}
    for account, values in (
        ("Office", {"peer_count": "7", "connected_peer_count": "3"}),
        ("Lab", {"peer_count": "4", "connected_peer_count": "unavailable"}),
        ("Offline", {"peer_count": "7", "connected_peer_count": "0"}),
        ("Empty", {"peer_count": "0", "connected_peer_count": "0"}),
        ("Unknown", {"peer_count": "7", "connected_peer_count": "unknown"}),
    ):
        entry = MockConfigEntry(domain=DOMAIN, title=account, unique_id=account)
        entry.add_to_hass(hass)
        device = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={(DOMAIN, account)},
            name="Changed account device name",
        )
        for key, value in values.items():
            entity = entities.async_get_or_create(
                "sensor",
                DOMAIN,
                f"{account}:{key}",
                config_entry=entry,
                device_id=device.id,
            )
            hass.states.async_set(entity.entity_id, value, {"netbird_key": key})
            sources[entity.entity_id] = {"domain": DOMAIN}
    card_path = CARD_EN if path == DASHBOARD_EN else CARD_UK
    contents = (
        _markdown_contents(_dashboard(path))[0],
        _dashboard(card_path)["content"],
    )
    with patch("homeassistant.helpers.entity.entity_sources", return_value=sources):
        for content in contents:
            rendered = Template(content, hass).async_render(parse_result=False)
            assert "Office" in rendered
            assert "Lab" in rendered
            assert "🟠 3 / 7" in rendered
            assert "🔴 0 / 7" in rendered
            assert "⚪ 0 / 0" in rendered
            assert "⚫ Unavailable / 4" in rendered or "⚫ Недоступно / 4" in rendered
            assert "❔" in rendered
            assert "3 / 4" not in rendered


@pytest.mark.parametrize("path", [CARD_EN, CARD_UK])
def test_compact_card_limits_peers_per_account(hass: HomeAssistant, path: Path) -> None:
    template = Template(_dashboard(path)["content"], hass)
    assert "NetBird" in template.async_render(parse_result=False)
    devices = dr.async_get(hass)
    entities = er.async_get(hass)
    sources: dict[str, dict[str, str]] = {}
    for name, count in (("Office", 7), ("Lab", 1)):
        entry = MockConfigEntry(domain=DOMAIN, title=name, unique_id=name)
        entry.add_to_hass(hass)
        for index in range(count + 1):
            device = devices.async_get_or_create(
                config_entry_id=entry.entry_id,
                identifiers={(DOMAIN, f"{name}-{index}")},
                name=f"{name} node {index}",
            )
            values = (
                {"connected": "off" if index == 7 else "on"}
                if index
                else {
                    "peer_count": str(count),
                    "connected_peer_count": str(min(6, count)),
                }
            )
            for key, state in values.items():
                entity = entities.async_get_or_create(
                    "binary_sensor" if index else "sensor",
                    DOMAIN,
                    f"{name}:{index}:{key}",
                    config_entry=entry,
                    device_id=device.id,
                )
                hass.states.async_set(entity.entity_id, state, {"netbird_key": key})
                sources[entity.entity_id] = {"domain": DOMAIN}
    with patch("homeassistant.helpers.entity.entity_sources", return_value=sources):
        rendered = template.async_render(parse_result=False)
    assert rendered.count("Office node") == 5
    assert rendered.count("Lab node") == 1
    assert rendered.index("Office node 7") < rendered.index("Office node 1")
    assert "Office node 6" not in rendered
    assert "—/—" not in rendered
    assert "6 / 7" in rendered
    assert "1 / 1" in rendered
