"""Six-peer scenario for both dashboard examples."""

from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch

import yaml  # type: ignore[import-untyped]
from homeassistant.core import HomeAssistant
from homeassistant.helpers.template import Template
from pytest_homeassistant_custom_component.common import (  # type: ignore[import-untyped]
    MockConfigEntry,
)

from custom_components.netbird.const import CONF_ACCOUNT_ID, CONF_API_TOKEN, DOMAIN
from custom_components.netbird.models import (
    NetBirdAccount,
    NetBirdNetwork,
    NetBirdPeer,
    NetBirdResource,
    NetBirdRouter,
)


async def test_six_peers(hass: HomeAssistant) -> None:
    """Render both dashboards with realistic unsorted peer names."""
    account_id = "scenario-account"
    names = (
        "Zulu workstation",
        "Beta",
        "Omega server",
        "Alpha laptop",
        "Gamma",
        "Delta tablet",
    )
    peers = tuple(
        NetBirdPeer(
            f"peer-{index}",
            name=name,
            ip=f"192.0.2.{index + 10}",
            connected=index % 2 == 0,
            last_seen=datetime(2026, 9, index + 1, 12, tzinfo=UTC),
            last_login=datetime(2026, 8, index + 1, 10, tzinfo=UTC),
            ssh_enabled=False,
            ephemeral=False,
            login_expired=index == 1,
            accessible_peers_count=0,
        )
        for index, name in enumerate(names)
    )
    with patch("custom_components.netbird.NetBirdApiClient") as client_class:
        client = client_class.return_value
        client.async_get_account = AsyncMock(return_value=NetBirdAccount(account_id))
        client.async_get_peers = AsyncMock(return_value=peers)
        client.async_get_networks = AsyncMock(
            return_value=(NetBirdNetwork("network-1", "Example LAN"),)
        )
        client.async_get_network_resources = AsyncMock(
            return_value=(
                NetBirdResource(
                    "resource-1",
                    "network-1",
                    "Example subnet",
                    "192.0.2.0/24",
                    "subnet",
                    True,
                ),
            )
        )
        client.async_get_network_routers = AsyncMock(
            return_value=(
                NetBirdRouter("router-1", "network-1", True, peer_id="peer-0"),
                NetBirdRouter("router-2", "network-1", True, peer_id="peer-2"),
            )
        )
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={CONF_ACCOUNT_ID: account_id, CONF_API_TOKEN: "test-token"},
            title="NetBird Cloud",
            unique_id=account_id,
            version=2,
        )
        entry.add_to_hass(hass)
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)

    examples = Path(__file__).parents[1] / "examples"
    for filename in ("netbird-dashboard.yaml", "netbird-dashboard.uk.yaml"):
        dashboard = yaml.safe_load((examples / filename).read_text(encoding="utf-8"))
        sections = dashboard["views"][0]["sections"]
        assert len(sections) == 2
        rendered: list[list[str]] = []
        for index, section in enumerate(sections):
            cards = section["cards"]
            assert len(cards) == 6
            if index == 1:
                for header in cards[::2]:
                    assert header["text_only"] is True
                    title = Template(header["content"], hass).async_render(
                        parse_result=False
                    )
                    if "lan-" in title:
                        assert title.endswith("(3)")
            rendered.append(
                [
                    Template(card["content"], hass).async_render(parse_result=False)
                    for card in cards
                    if card["type"] == "markdown" and not card.get("text_only")
                ]
            )
        overview, networks, resources = rendered[0]
        online, offline, warnings = rendered[1]
        assert "3 / 6" in overview
        assert "Example LAN" in networks
        assert "Example subnet" in resources
        for card, expected, excluded in (
            (online, sorted(names[::2]), names[1::2]),
            (offline, sorted(names[1::2]), names[::2]),
        ):
            assert all(name in card for name in expected)
            assert all(name not in card for name in excluded)
            assert [card.index(name) for name in expected] == sorted(
                card.index(name) for name in expected
            )
        assert '<ha-alert alert-type="warning">' in warnings
        assert "Beta" in warnings
        assert "2 / 2" in overview
        assert "SSH" not in online + offline
        assert "API: 0" not in online + offline
