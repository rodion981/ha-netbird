"""Synthetic Reverse Proxy API shapes and read-only request contracts."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any, Self, cast

import pytest
from aiohttp import ClientSession, ClientTimeout

from custom_components.netbird.api import (
    NetBirdApiClient,
    NetBirdAuthenticationError,
    NetBirdEndpointUnavailableError,
    NetBirdPermissionError,
    NetBirdRateLimitError,
    NetBirdSchemaError,
    NetBirdServerError,
)
from custom_components.netbird.const import API_BASE_URL, API_TIMEOUT_SECONDS
from custom_components.netbird.models import NetBirdProxyClusters, NetBirdProxyDomains


class Response:
    """A synthetic JSON response."""

    def __init__(self, payload: Any, status: int = 200) -> None:
        self.body = json.dumps(payload).encode()
        self.status = status
        self.headers: dict[str, str] = {}
        self.content = self

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        for start in range(0, len(self.body), size):
            yield self.body[start : start + size]


class Session:
    """Record each request and return the supplied responses."""

    def __init__(self, *responses: Response) -> None:
        self.responses = list(responses)
        self.requests: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, **kwargs: Any) -> Response:
        self.requests.append((url, kwargs))
        return self.responses.pop(0)


def make_client(
    *responses: Response, base_url: str = API_BASE_URL
) -> tuple[NetBirdApiClient, Session]:
    session = Session(*responses)
    return (
        NetBirdApiClient(cast(ClientSession, session), "synthetic", base_url=base_url),
        session,
    )


@pytest.mark.parametrize("origin", [API_BASE_URL, "https://management.example.test"])
async def test_lists_use_existing_guarded_transport_and_discard_details(
    origin: str,
) -> None:
    clusters = [
        {
            "id": "private-proxy-id",
            "address": "private-a.example",
            "type": "shared",
            "online": True,
            "connected_proxies": 2,
        },
        {
            "address": "private-b.example",
            "type": "account",
            "online": False,
            "connected_proxies": 0,
        },
    ]
    domains = [
        {"type": "free", "domain": "private-built-in.example", "validated": True},
        {
            "id": "private-id",
            "domain": "private.example",
            "type": "custom",
            "validated": False,
        },
        {"id": "private-other-id", "type": "custom", "validated": True},
    ]
    client, session = make_client(
        Response(clusters), Response(domains), base_url=origin
    )
    cluster_counts = await client.async_get_proxy_clusters()
    domain_counts = await client.async_get_proxy_domains()
    assert cluster_counts == NetBirdProxyClusters(2, 1, 2)
    assert domain_counts == NetBirdProxyDomains(2, 1)
    assert "private" not in repr((cluster_counts, domain_counts))
    assert [url for url, _ in session.requests] == [
        f"{origin}/api/reverse-proxies/clusters",
        f"{origin}/api/reverse-proxies/domains",
    ]
    for _, kwargs in session.requests:
        assert kwargs["headers"] == {
            "Accept": "application/json",
            "Authorization": "Token synthetic",
        }
        assert kwargs["allow_redirects"] is False
        assert kwargs["ssl"] is True
        assert kwargs["timeout"] == ClientTimeout(total=API_TIMEOUT_SECONDS)


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ([], NetBirdProxyClusters(0, 0, 0)),
        pytest.param(
            [{"address": "one", "connected_proxies": 3}],
            NetBirdProxyClusters(1, None, 3),
            id="self-hosted-0.70-and-0.71-shape",
        ),
        ([{"address": "one", "online": True}], NetBirdProxyClusters(1, 1, None)),
        (
            [{"address": "one", "online": 1, "connected_proxies": True}],
            NetBirdProxyClusters(1, None, None),
        ),
        (
            [{"address": "one", "online": False, "connected_proxies": -1}],
            NetBirdProxyClusters(1, 0, None),
        ),
        (
            [
                {"address": "one", "online": True, "connected_proxies": 2},
                {"address": "two", "connected_proxies": 3},
            ],
            NetBirdProxyClusters(2, None, 5),
        ),
    ],
)
async def test_cluster_counts_preserve_unknown_fields(
    payload: object, expected: NetBirdProxyClusters
) -> None:
    client, _ = make_client(Response(payload))
    assert await client.async_get_proxy_clusters() == expected


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ([], NetBirdProxyDomains(0, 0)),
        ([{"type": "free"}], NetBirdProxyDomains(0, 0)),
        ([{"type": "custom", "id": "one"}], NetBirdProxyDomains(1, None)),
        (
            [{"type": "custom", "id": "one", "validated": 0}],
            NetBirdProxyDomains(1, None),
        ),
        (
            [
                {"type": "custom", "id": "one", "validated": True},
                {"type": "custom", "id": "two", "validated": False},
            ],
            NetBirdProxyDomains(2, 1),
        ),
    ],
)
async def test_domain_counts_preserve_unknown_fields(
    payload: object, expected: NetBirdProxyDomains
) -> None:
    client, _ = make_client(Response(payload))
    assert await client.async_get_proxy_domains() == expected


@pytest.mark.parametrize(
    ("method", "payload"),
    [
        ("clusters", {}),
        ("clusters", [None]),
        ("clusters", [{"address": ""}]),
        ("clusters", [{"address": "same"}, {"address": "same"}]),
        ("domains", {}),
        ("domains", [None]),
        ("domains", [{"id": "x", "type": "new-private-type"}]),
        ("domains", [{"type": "custom", "id": ""}]),
        (
            "domains",
            [{"type": "custom", "id": "same"}, {"type": "custom", "id": "same"}],
        ),
    ],
)
async def test_invalid_lists_fail_without_echoing_private_values(
    method: str, payload: object
) -> None:
    client, _ = make_client(Response(payload))
    fetch = (
        client.async_get_proxy_clusters
        if method == "clusters"
        else client.async_get_proxy_domains
    )
    with pytest.raises(NetBirdSchemaError) as error:
        await fetch()
    assert "new-private-type" not in str(error.value)


@pytest.mark.parametrize("method", ["clusters", "domains"])
@pytest.mark.parametrize("status", [404, 501])
async def test_optional_endpoint_unavailable(method: str, status: int) -> None:
    client, _ = make_client(Response({}, status))
    fetch = (
        client.async_get_proxy_clusters
        if method == "clusters"
        else client.async_get_proxy_domains
    )
    with pytest.raises(NetBirdEndpointUnavailableError) as error:
        await fetch()
    assert error.value.status == status


@pytest.mark.parametrize(
    ("status", "error"),
    [
        (401, NetBirdAuthenticationError),
        (403, NetBirdPermissionError),
        (429, NetBirdRateLimitError),
        (500, NetBirdServerError),
    ],
)
async def test_other_errors_keep_existing_semantics(
    status: int, error: type[Exception]
) -> None:
    client, _ = make_client(Response({}, status))
    with pytest.raises(error):
        await client.async_get_proxy_clusters()
