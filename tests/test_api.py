"""Tests for the async NetBird Cloud API client."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Mapping
from datetime import UTC, datetime
from typing import Any, Self, cast

import pytest
from aiohttp import ClientConnectionError, ClientSession, ClientTimeout

from custom_components.netbird.api import (
    NetBirdApiClient,
    NetBirdAuthenticationError,
    NetBirdDataError,
    NetBirdJsonError,
    NetBirdPermissionError,
    NetBirdRateLimitError,
    NetBirdRedirectError,
    NetBirdResponseError,
    NetBirdSchemaError,
    NetBirdServerError,
    NetBirdTimeoutError,
    NetBirdTransportError,
    NetBirdUpdateError,
)
from custom_components.netbird.const import API_BASE_URL, API_TIMEOUT_SECONDS
from custom_components.netbird.models import (
    NetBirdAccount,
    NetBirdAccountSettings,
    NetBirdManagementVersion,
    NetBirdNetwork,
    NetBirdPeer,
    NetBirdPeerLocalFlags,
    NetBirdResource,
    NetBirdRouter,
)
from custom_components.netbird.routing import (
    count_connected_routing_peers,
    resource_routing_available,
)

TOKEN = "test-pat-must-not-be-logged"


class FakeResponse:
    """Minimal async response used to isolate client behavior."""

    def __init__(
        self,
        payload: Any = None,
        *,
        status: int = 200,
        headers: Mapping[str, str] | None = None,
        raw: bytes | None = None,
    ) -> None:
        self.body = raw if raw is not None else json.dumps(payload).encode()
        self.status = status
        self.headers = headers or {}
        self.content = self

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        for start in range(0, len(self.body), size):
            yield self.body[start : start + size]


class FakeSession:
    """Record requests and return queued fake responses."""

    def __init__(self, *responses: FakeResponse | Exception) -> None:
        self.responses = list(responses)
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.requests.append((url, kwargs))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def make_client(
    *responses: FakeResponse | Exception,
) -> tuple[NetBirdApiClient, FakeSession]:
    """Return a client backed by a recording fake session."""
    session = FakeSession(*responses)
    return NetBirdApiClient(cast(ClientSession, session), TOKEN), session


async def test_optional_api_reads_use_guarded_transport_and_allowlisted_fields() -> (
    None
):
    client, session = make_client(
        FakeResponse([{"id": "p2", "connected": False}, {"id": "p2"}]),
        FakeResponse([]),
        FakeResponse([{"name": "private"}]),
        FakeResponse(
            {
                "management_current_version": "v0.85.2+build",
                "management_available_version": "not a version",
                "management_update_available": False,
                "dashboard_available_version": "2.10.0",
            }
        ),
    )
    assert await client.async_get_visible_peer_count("p1") == 1
    assert await client.async_get_visible_peer_count("p1") is None
    with pytest.raises(NetBirdSchemaError, match="peer id"):
        await client.async_get_visible_peer_count("../instance/version")
    with pytest.raises(NetBirdSchemaError, match="peer id"):
        await client.async_get_visible_peer_count("p1")
    assert await client.async_get_management_version() == NetBirdManagementVersion(
        installed="v0.85.2+build", latest=None
    )
    assert [url for url, _ in session.requests] == [
        f"{API_BASE_URL}/api/peers/p1/accessible-peers",
    ] * 3 + [f"{API_BASE_URL}/api/instance/version"]
    assert all(not kwargs["allow_redirects"] for _, kwargs in session.requests)


async def test_snapshot_success_and_request_contract(
    load_netbird_fixture: Any,
) -> None:
    """Test typed snapshots, Cloud URLs, headers, and timeout."""
    accounts = load_netbird_fixture("accounts.json")
    peers = load_netbird_fixture("peers.json")
    client, session = make_client(FakeResponse(accounts), FakeResponse(peers))

    snapshot = await client.async_get_snapshot()

    assert snapshot.account == NetBirdAccount(id="account-test-id")
    assert snapshot.peers == (
        NetBirdPeer(
            id="peer-test-id",
            name="test-peer",
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            ip="100.64.0.2",
            connected=True,
            last_seen=datetime(2026, 1, 1, 0, 1, tzinfo=UTC),
            os="linux",
            version="0.0.0-test",
        ),
    )
    assert [request[0] for request in session.requests] == [
        f"{API_BASE_URL}/api/accounts",
        f"{API_BASE_URL}/api/peers",
    ]
    for _, kwargs in session.requests:
        assert kwargs["headers"] == {
            "Accept": "application/json",
            "Authorization": f"Token {TOKEN}",
        }
        assert kwargs["timeout"] == ClientTimeout(total=API_TIMEOUT_SECONDS)
        assert kwargs["allow_redirects"] is False
        assert kwargs["ssl"] is True


async def test_custom_api_origin_is_used_without_following_redirects() -> None:
    """A self-hosted origin is explicit and redirects fail closed."""
    session = FakeSession(FakeResponse(status=302))
    client = NetBirdApiClient(
        cast(ClientSession, session), TOKEN, base_url="https://netbird.example.test"
    )

    with pytest.raises(NetBirdRedirectError) as error:
        await client.async_get_account()

    assert error.value.status == 302
    assert session.requests[0][0] == "https://netbird.example.test/api/accounts"
    assert session.requests[0][1]["allow_redirects"] is False
    assert len(session.requests) == 1


async def test_anonymized_live_bulk_shape_fixture(load_netbird_fixture: Any) -> None:
    """Parse synthetic values matching fields/types observed in Cloud bulk data."""
    payload = load_netbird_fixture("peers_live_shape.json")
    client, session = make_client(FakeResponse(payload))

    assert await client.async_get_peers() == (
        NetBirdPeer(
            id="peer-anonymized",
            name="test-peer",
            connected=True,
            created_at=datetime(2026, 1, 1, tzinfo=UTC),
            last_seen=datetime(2026, 1, 2, tzinfo=UTC),
            last_login=datetime(2026, 1, 1, 1, tzinfo=UTC),
            accessible_peers_count=2,
            login_expired=False,
            approval_required=False,
            ephemeral=False,
            group_ids=("group-anonymized",),
            groups_present=True,
        ),
    )
    assert len(session.requests) == 1


@pytest.mark.parametrize("connected", [True, False])
async def test_group_router_with_empty_peer(connected: bool) -> None:
    """The Go API serializes the unused peer ID even for a group router."""
    client, _ = make_client(
        FakeResponse([{"id": "r", "enabled": True, "peer": "", "peer_groups": ["g"]}])
    )
    routers = await client.async_get_network_routers("network")
    peers = (
        NetBirdPeer("p", connected=connected, group_ids=("g",), groups_present=True),
    )

    assert routers[0].peer_id is None
    assert count_connected_routing_peers(routers, peers) == int(connected)
    assert resource_routing_available(True, routers, peers) is connected


async def test_missing_optional_peer_fields_are_normalized() -> None:
    """Test omitted and unavailable optional fields do not fail a refresh."""
    client, _ = make_client(FakeResponse([{"id": "peer-minimal"}]))

    peers = await client.async_get_peers()

    assert peers == (NetBirdPeer(id="peer-minimal"),)


async def test_null_optional_peer_fields_are_normalized() -> None:
    """Optional null values do not reject an otherwise valid bulk list."""
    client, _ = make_client(
        FakeResponse(
            [
                {
                    "id": "peer",
                    "name": None,
                    "connected": None,
                    "created_at": None,
                    "last_seen": None,
                    "last_login": None,
                    "accessible_peers_count": None,
                    "extra_dns_labels": None,
                }
            ]
        )
    )

    assert await client.async_get_peers() == (NetBirdPeer(id="peer"),)


@pytest.mark.parametrize(
    ("peer", "expected_group_ids", "expected_groups_present"),
    [
        ({"id": "peer"}, None, False),
        ({"id": "peer", "groups": None}, None, True),
        ({"id": "peer", "groups": []}, (), True),
        (
            {
                "id": "peer",
                "groups": [{"id": "group-1"}, {"id": "group-2"}],
            },
            ("group-1", "group-2"),
            True,
        ),
    ],
    ids=("absent", "null", "empty", "memberships"),
)
async def test_peer_group_membership_preserves_source_state(
    peer: dict[str, object],
    expected_group_ids: tuple[str, ...] | None,
    expected_groups_present: bool,
) -> None:
    """Bulk peer groups retain absent, null, empty, and populated states."""
    client, session = make_client(FakeResponse([peer]))

    parsed_peer = (await client.async_get_peers())[0]

    assert parsed_peer.group_ids == expected_group_ids
    assert parsed_peer.groups_present is expected_groups_present
    assert len(session.requests) == 1


async def test_authentication_error_is_secret_safe(caplog: Any) -> None:
    """Test HTTP 401 is an authentication failure without secret leakage."""
    client, _ = make_client(FakeResponse(status=401))

    with pytest.raises(NetBirdAuthenticationError, match="authentication failed"):
        await client.async_get_account()

    assert TOKEN not in caplog.text


async def test_permission_error_is_distinct_and_secret_safe(caplog: Any) -> None:
    """Test HTTP 403 is not classified as an authentication failure."""
    client, _ = make_client(FakeResponse(status=403))

    with pytest.raises(NetBirdPermissionError, match="permission denied") as raised:
        await client.async_get_account()

    assert not isinstance(raised.value, NetBirdAuthenticationError)
    assert isinstance(raised.value, NetBirdUpdateError)
    assert TOKEN not in str(raised.value)
    assert TOKEN not in caplog.text


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (401, NetBirdAuthenticationError),
        (403, NetBirdPermissionError),
    ],
)
async def test_auth_and_permission_errors_hide_response_content(
    status: int, expected: type[Exception], caplog: Any
) -> None:
    """Neither HTTP error exposes response body, headers, or credentials."""
    response_secret = "private-response-content-sentinel"
    client, _ = make_client(
        FakeResponse(
            payload={"body": response_secret},
            status=status,
            headers={"X-Private": response_secret},
        )
    )

    with pytest.raises(expected) as raised:
        await client.async_get_peers()

    assert response_secret not in str(raised.value)
    assert TOKEN not in str(raised.value)
    assert response_secret not in caplog.text
    assert TOKEN not in caplog.text


@pytest.mark.parametrize("retry_after", [None, "30"])
async def test_rate_limit_preserves_only_supplied_retry_after(
    retry_after: str | None,
) -> None:
    """Test rate limits remain retryable without an implicit retry loop."""
    headers = {} if retry_after is None else {"Retry-After": retry_after}
    client, session = make_client(FakeResponse(status=429, headers=headers))

    with pytest.raises(NetBirdRateLimitError) as raised:
        await client.async_get_peers()

    assert raised.value.retry_after == retry_after
    assert len(session.requests) == 1


@pytest.mark.parametrize("status", [500, 502, 503])
async def test_server_errors_are_recoverable(status: int) -> None:
    """Test server failures map to a retryable update exception."""
    client, _ = make_client(FakeResponse(status=status))

    with pytest.raises(NetBirdServerError) as raised:
        await client.async_get_peers()

    assert raised.value.status == status


async def test_other_http_error_is_mapped_without_response_body() -> None:
    """Test unexpected HTTP failures remain safe and typed."""
    client, _ = make_client(FakeResponse(status=400))

    with pytest.raises(NetBirdResponseError) as raised:
        await client.async_get_peers()

    assert raised.value.status == 400
    assert TOKEN not in str(raised.value)


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (TimeoutError(), NetBirdTimeoutError),
        (ClientConnectionError(), NetBirdTransportError),
    ],
)
async def test_transport_failures_are_recoverable(
    failure: Exception, expected: type[Exception], caplog: Any
) -> None:
    """Test timeout and network failures map without leaking the PAT."""
    client, _ = make_client(failure)

    with pytest.raises(expected):
        await client.async_get_peers()

    assert TOKEN not in caplog.text


async def test_malformed_json_is_mapped_and_secret_safe(caplog: Any) -> None:
    """Test invalid JSON is a safe, retryable data failure."""
    client, _ = make_client(FakeResponse(raw=f"bad JSON containing {TOKEN}".encode()))

    with pytest.raises(NetBirdJsonError, match="invalid JSON") as raised:
        await client.async_get_account()

    assert TOKEN not in str(raised.value)
    assert TOKEN not in caplog.text


@pytest.mark.parametrize(
    "payload",
    [
        {},
        [],
        [{"id": "one"}, {"id": "two"}],
        [{}],
        [{"id": ""}],
    ],
)
async def test_invalid_account_schema(payload: Any) -> None:
    """Test account responses require exactly one usable identifier."""
    client, _ = make_client(FakeResponse(payload))

    with pytest.raises(NetBirdSchemaError):
        await client.async_get_account()


@pytest.mark.parametrize(
    "payload",
    [
        {},
        [None],
        [{}],
        [{"id": "peer", "connected": "yes"}],
        [{"id": "peer", "version": 86}],
        [{"id": "peer", "accessible_peers_count": True}],
        [{"id": "peer", "extra_dns_labels": ["valid", 3]}],
        [{"id": "peer", "groups": "group"}],
        [{"id": "peer", "groups": [{}]}],
        [{"id": "peer", "groups": [{"id": None}]}],
    ],
)
async def test_invalid_peer_schema(payload: Any) -> None:
    """Test unusable peer shapes and optional values are rejected."""
    client, _ = make_client(FakeResponse(payload))

    with pytest.raises(NetBirdSchemaError):
        await client.async_get_peers()


async def test_last_seen_with_offset_is_normalized_to_utc() -> None:
    """A valid offset timestamp represents the same UTC instant."""
    client, _ = make_client(
        FakeResponse([{"id": "peer", "last_seen": "2026-01-02T05:04:00+02:00"}])
    )

    assert (await client.async_get_peers())[0].last_seen == datetime(
        2026, 1, 2, 3, 4, tzinfo=UTC
    )


@pytest.mark.parametrize("field", ["created_at", "last_login", "last_seen"])
@pytest.mark.parametrize(
    "value",
    [
        "invalid",
        "2026-01-01",
        123,
        "0001-01-01T00:00:00Z",
        "0001-01-01T00:00:00+02:00",
        "9999-12-31T23:59:59-02:00",
    ],
)
async def test_invalid_optional_peer_timestamps_are_unknown(
    field: str, value: Any
) -> None:
    """An invalid optional timestamp cannot invalidate an authoritative peer."""
    client, _ = make_client(FakeResponse([{"id": "peer", field: value}]))

    assert getattr((await client.async_get_peers())[0], field) is None


@pytest.mark.parametrize("field", ["created_at", "last_login"])
async def test_optional_peer_timestamps_are_normalized_to_utc(field: str) -> None:
    """All parsed peer timestamps use the same UTC normalization."""
    client, _ = make_client(
        FakeResponse([{"id": "peer", field: "2026-01-02T05:04:00+02:00"}])
    )

    assert getattr((await client.async_get_peers())[0], field) == datetime(
        2026, 1, 2, 3, 4, tzinfo=UTC
    )


async def test_duplicate_peer_ids_invalidate_authoritative_snapshot() -> None:
    """One peer ID cannot identify two records in the same bulk response."""
    client, _ = make_client(
        FakeResponse([{"id": "peer"}, {"id": "peer", "connected": False}])
    )

    with pytest.raises(NetBirdSchemaError, match="duplicate peer id"):
        await client.async_get_peers()


async def test_bulk_peer_request_budget_for_large_snapshot() -> None:
    """A large bulk inventory still needs only one API request."""
    client, session = make_client(
        FakeResponse([{"id": f"peer-{index}"} for index in range(1000)])
    )

    peers = await client.async_get_peers()

    assert len(peers) == 1000
    assert [url for url, _ in session.requests] == [f"{API_BASE_URL}/api/peers"]


async def test_cancelled_bulk_request_is_not_mapped_to_transport_failure() -> None:
    """Cancellation propagates to Home Assistant instead of becoming a retry."""

    class CancelledSession:
        def get(self, _url: str, **_kwargs: Any) -> None:
            raise asyncio.CancelledError

    client = NetBirdApiClient(cast(ClientSession, CancelledSession()), TOKEN)

    with pytest.raises(asyncio.CancelledError):
        await client.async_get_peers()


async def test_topology_endpoints_and_typed_models(load_netbird_fixture: Any) -> None:
    """Current topology endpoints return typed, network-scoped records."""
    client, session = make_client(
        FakeResponse(load_netbird_fixture("networks.json")),
        FakeResponse(load_netbird_fixture("network_resources.json")),
        FakeResponse(load_netbird_fixture("network_routers.json")),
    )

    assert await client.async_get_networks() == (
        NetBirdNetwork(
            "network-test-id",
            "Home LAN",
            "Test network",
            policy_ids=("policy-test-id",),
            policies_present=True,
            resource_ids=("resource-test-id",),
            router_ids=("router-test-id",),
        ),
    )
    assert await client.async_get_network_resources("network-test-id") == (
        NetBirdResource(
            "resource-test-id",
            "network-test-id",
            "Home subnet",
            "192.0.2.0/24",
            "subnet",
            True,
            group_ids=(),
            groups_present=True,
        ),
    )
    assert await client.async_get_network_routers("network-test-id") == (
        NetBirdRouter(
            "router-test-id",
            "network-test-id",
            True,
            peer_id="peer-test-id",
            metric=100,
            masquerade=True,
        ),
    )
    assert [url for url, _ in session.requests] == [
        f"{API_BASE_URL}/api/networks",
        f"{API_BASE_URL}/api/networks/network-test-id/resources",
        f"{API_BASE_URL}/api/networks/network-test-id/routers",
    ]
    assert all(
        request[1]["headers"]["Authorization"] == f"Token {TOKEN}"
        for request in session.requests
    )


@pytest.mark.parametrize(
    "network_id",
    ["", " ", "network/id", ".", "..", "a?query", "a#frag", "a\\b", "%2e", "id\n"],
)
async def test_topology_rejects_invalid_network_path_id(network_id: str) -> None:
    """Untrusted IDs cannot alter endpoint paths."""
    client, session = make_client()

    with pytest.raises(NetBirdSchemaError):
        await client.async_get_network_resources(network_id)
    with pytest.raises(NetBirdSchemaError):
        await client.async_get_network_routers(network_id)

    assert not session.requests


async def test_partial_list_cannot_advance_cleanup() -> None:
    client, _ = make_client(FakeResponse([], status=206))
    with pytest.raises(NetBirdResponseError):
        await client.async_get_peers()


async def test_topology_duplicate_ids_rejected_before_use(
    load_netbird_fixture: Any,
) -> None:
    client, session = make_client(
        *(
            FakeResponse(load_netbird_fixture(name) * 10)
            for name in (
                "networks.json",
                "network_resources.json",
                "network_routers.json",
            )
        )
    )
    with pytest.raises(NetBirdSchemaError):
        await client.async_get_networks()
    assert len(session.requests) == 1
    with pytest.raises(NetBirdSchemaError):
        await client.async_get_network_resources("n")
    with pytest.raises(NetBirdSchemaError):
        await client.async_get_network_routers("n")


async def test_bounded_json_stream(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("custom_components.netbird.api._MAX_RESPONSE_BYTES", 65536)
    client, _ = make_client(
        FakeResponse(raw=b"[]" + b" " * 65534), FakeResponse(raw=b"[]" + b" " * 65535)
    )
    assert await client.async_get_peers() == ()
    with pytest.raises(NetBirdDataError):
        await client.async_get_peers()


@pytest.mark.parametrize("token", ["", "a b", "a\nb", "é"])
async def test_invalid_token_never_sent(token: str) -> None:
    session = FakeSession()
    client = NetBirdApiClient(cast(ClientSession, session), token)
    with pytest.raises(NetBirdAuthenticationError):
        await client.async_get_account()
    assert not session.requests


@pytest.mark.parametrize(
    ("version", "supports_flags"),
    [
        ("0.83.2", True),
        ("0.83.2+e1b317a4c", True),
        ("0.85.2", True),
        ("0.86.0-rc.2", True),
        ("0.86.0-rc.2+build.123", True),
        ("v0.61.0-rc.0+001", True),
        ("0.60.9+build.123", False),
        ("0.60.9-rc.2+build.123", False),
        ("00.86.0", False),
        ("0.86.0-rc.02", False),
        ("0.86.0+", False),
        ("0.86.0+build..123", False),
        ("0.86", False),
        (None, False),
    ],
)
async def test_firewall_flag_from_versioned_peer_payloads(
    version: str | None, supports_flags: bool
) -> None:
    """Trust only reported booleans and recognize valid SemVer suffixes."""
    flags: tuple[dict[str, object], ...] = (
        {"disable_firewall": False},
        {"disable_firewall": True},
        {"disable_firewall": "false"},
        {"disable_firewall": 0},
        {"disable_firewall": None},
        {},
    )
    version_field = {"version": version} if version is not None else {}
    client, session = make_client(
        FakeResponse(
            [
                {"id": f"peer-{i}", "local_flags": fields, **version_field}
                for i, fields in enumerate(flags)
            ]
        )
    )

    peers = await client.async_get_peers()
    assert tuple(peer.local_flags.disable_firewall for peer in peers) == (
        False if supports_flags else None,
        True,
        None,
        None,
        None,
        None,
    )
    assert len(session.requests) == 1


async def test_security_snapshot_parses_only_allowlisted_fields() -> None:
    canary = "private-unrecognized-setting-canary"
    client, session = make_client(
        FakeResponse(
            [
                {
                    "id": "account",
                    "settings": {
                        "peer_login_expiration_enabled": False,
                        "peer_login_expiration": 0,
                        "peer_inactivity_expiration_enabled": True,
                        "peer_inactivity_expiration": 3600,
                        "auto_update_version": "0.85.2",
                        "auto_update_always": False,
                        "pq_mlkem_mode": "permissive",
                        "extra": {"domain": canary},
                    },
                }
            ]
        ),
        FakeResponse(
            [
                {
                    "id": "current",
                    "version": "v0.85.2",
                    "ssh_enabled": True,
                    "approval_required": False,
                    "last_login": "0001-01-01T00:00:00Z",
                    "disapproval_reason": canary,
                    "local_flags": {
                        "disable_dns": False,
                        "disable_client_routes": "true",
                        "disable_firewall": True,
                        "server_ssh_allowed": False,
                        "future_flag": canary,
                    },
                },
                {
                    "id": "old",
                    "version": "0.60.0",
                    "local_flags": {"disable_firewall": False, "disable_dns": True},
                },
                {
                    "id": "unknown",
                    "local_flags": {"disable_firewall": False},
                },
                {"id": "legacy"},
                {"id": "invalid-flags", "local_flags": [canary]},
            ]
        ),
    )
    snapshot = await client.async_get_snapshot()
    assert snapshot.account.settings == NetBirdAccountSettings(
        peer_login_expiration_enabled=False,
        peer_login_expiration=0,
        peer_inactivity_expiration_enabled=True,
        peer_inactivity_expiration=3600,
        auto_update_version="0.85.2",
        auto_update_always=False,
        pq_mlkem_mode="permissive",
    )
    current, old, unknown, legacy, invalid = snapshot.peers
    assert current.local_flags == NetBirdPeerLocalFlags(
        disable_dns=False, disable_firewall=True, server_ssh_allowed=False
    )
    assert current.ssh_enabled is True
    assert current.approval_required is False
    assert current.last_login is None
    assert old.local_flags == NetBirdPeerLocalFlags(disable_dns=True)
    assert (
        unknown.local_flags
        == legacy.local_flags
        == invalid.local_flags
        == NetBirdPeerLocalFlags()
    )
    assert canary not in repr(snapshot)
    assert len(session.requests) == 2


async def test_malformed_optional_additions_preserve_usable_objects() -> None:
    resource_fields: tuple[dict[str, Any], ...] = (
        {},
        {"groups": None},
        {"groups": []},
        {"groups": [{"id": "group"}]},
        {"groups": [{}]},
    )
    network_fields: tuple[dict[str, Any], ...] = (
        {},
        {"policies": None},
        {"policies": []},
        {
            "policies": ["valid", ""],
            "resources": ["resource", 7],
            "routers": "broken",
        },
    )
    resources = [
        {
            "id": str(index),
            "name": "Resource",
            "type": "host",
            "enabled": True,
            "address": "example.invalid",
            **fields,
        }
        for index, fields in enumerate(resource_fields)
    ]
    client, _session = make_client(
        FakeResponse(
            [
                {
                    "id": "account",
                    "settings": {
                        "peer_login_expiration": True,
                        "peer_inactivity_expiration": -1,
                        "auto_update_version": "private-canary",
                        "pq_mlkem_mode": {"unknown": True},
                    },
                }
            ]
        ),
        FakeResponse(
            [
                {"id": str(index), "name": "Network", **fields}
                for index, fields in enumerate(network_fields)
            ]
        ),
        FakeResponse(resources),
        FakeResponse(
            [
                {
                    "id": "router",
                    "enabled": True,
                    "peer": "peer",
                    "metric": "1",
                    "masquerade": 0,
                }
            ]
        ),
    )
    assert (await client.async_get_account()).settings is None
    networks = await client.async_get_networks()
    assert [(item.policies_present, item.policy_ids) for item in networks] == [
        (False, None),
        (True, None),
        (True, ()),
        (True, None),
    ]
    assert not networks[-1].resource_ids_valid
    assert not networks[-1].router_ids_valid
    assert networks[0].resource_ids_valid
    assert networks[0].router_ids_valid
    parsed_resources = await client.async_get_network_resources("network")
    assert [(item.groups_present, item.group_ids) for item in parsed_resources] == [
        (False, None),
        (True, None),
        (True, ()),
        (True, ("group",)),
        (True, None),
    ]
    (router,) = await client.async_get_network_routers("network")
    assert router.metric is None
    assert router.masquerade is None
