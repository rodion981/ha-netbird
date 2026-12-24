"""Audit endpoint parsing and response limits."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any, Self, cast

import pytest
from aiohttp import ClientSession, ClientTimeout

from custom_components.netbird.api import (
    NetBirdApiClient,
    NetBirdDataError,
    NetBirdSchemaError,
)
from custom_components.netbird.const import API_BASE_URL, API_TIMEOUT_SECONDS
from custom_components.netbird.models import AUDIT_EVENT_CODES, NetBirdAuditRecord


class AuditResponse:
    """Synthetic response with no private audit payload."""

    def __init__(self, payload: Any) -> None:
        self.body = json.dumps(payload).encode()
        self.content = self
        self.status = 200
        self.headers: dict[str, str] = {}

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None

    async def iter_chunked(self, size: int) -> AsyncIterator[bytes]:
        for start in range(0, len(self.body), size):
            yield self.body[start : start + size]


class AuditSession:
    """Capture request options while returning one synthetic response."""

    def __init__(self, payload: Any) -> None:
        self.response = AuditResponse(payload)
        self.url = ""
        self.kwargs: dict[str, Any] = {}

    def get(self, url: str, **kwargs: Any) -> AuditResponse:
        self.url = url
        self.kwargs = kwargs
        return self.response


def _client(payload: Any) -> tuple[NetBirdApiClient, AuditSession]:
    session = AuditSession(payload)
    return NetBirdApiClient(cast(ClientSession, session), "synthetic"), session


async def test_audit_allowlist_and_get_transport() -> None:
    code = AUDIT_EVENT_CODES[0]
    event = {
        "id": "123",
        "timestamp": "2026-01-01T02:00:00+02:00",
        "activity_code": code,
        "initiator_name": "private-initiator",
        "meta": {"password": "private-secret"},
    }
    client, session = _client(
        [event, {**event, "id": "124", "activity_code": "unlisted.custom.event"}]
    )
    records = await client.async_get_audit_events()
    assert records == (
        NetBirdAuditRecord("123", datetime(2026, 1, 1, tzinfo=UTC), code),
        NetBirdAuditRecord("124", datetime(2026, 1, 1, tzinfo=UTC), None),
    )
    assert "private" not in repr(records)
    assert session.url == f"{API_BASE_URL}/api/events/audit"
    assert session.kwargs["allow_redirects"] is False
    assert session.kwargs["ssl"] is True
    assert session.kwargs["timeout"] == ClientTimeout(total=API_TIMEOUT_SECONDS)


@pytest.mark.parametrize(
    ("field", "invalid"),
    [
        ("id", ""),
        ("id", "../private"),
        ("id", "x" * 65),
        ("id", "приватний"),
        ("id", 10),
        ("timestamp", None),
        ("timestamp", "2026-01-01"),
        ("timestamp", "0001-01-01T00:00:00Z"),
        ("timestamp", "invalid-private-data"),
        ("activity_code", None),
        ("activity_code", ""),
        ("activity_code", "x" * 129),
    ],
)
async def test_invalid_audit_record_fails_without_exposing_payload(
    field: str, invalid: object
) -> None:
    event: dict[str, object] = {
        "id": "1",
        "timestamp": "2026-01-01T00:00:00Z",
        "activity_code": AUDIT_EVENT_CODES[0],
    }
    event[field] = invalid
    client, _ = _client([event])
    with pytest.raises(NetBirdSchemaError) as error:
        await client.async_get_audit_events()
    assert "invalid-private-data" not in str(error.value)


async def test_duplicate_id_requires_identical_timestamp_and_raw_activity() -> None:
    event = {
        "id": "1",
        "timestamp": "2026-01-01T00:00:00Z",
        "activity_code": "unknown.a",
    }
    client, _ = _client([event, event])
    assert len(await client.async_get_audit_events()) == 2
    for other in (
        {**event, "activity_code": "unknown.b"},
        {**event, "timestamp": "2026-01-02T00:00:00Z"},
    ):
        client, _ = _client([event, other])
        with pytest.raises(NetBirdSchemaError, match="identifier conflicts"):
            await client.async_get_audit_events()


async def test_response_count_bound_preserves_full_window() -> None:
    event = {
        "id": "1",
        "timestamp": "2026-01-01T00:00:00Z",
        "activity_code": AUDIT_EVENT_CODES[0],
    }
    client, _ = _client([event] * 10_000)
    assert len(await client.async_get_audit_events()) == 10_000
    client, _ = _client([event] * 10_001)
    with pytest.raises(NetBirdSchemaError, match="count exceeds limit"):
        await client.async_get_audit_events()


async def test_decompressed_audit_response_is_limited() -> None:
    client, _ = _client([{"meta": "x" * (8 * 1024 * 1024)}])
    with pytest.raises(NetBirdDataError, match="size limit"):
        await client.async_get_audit_events()


async def test_non_list_and_non_object_are_invalid() -> None:
    payloads: tuple[object, ...] = ({}, ["not-an-object"])
    for payload in payloads:
        client, _ = _client(payload)
        with pytest.raises(NetBirdSchemaError):
            await client.async_get_audit_events()
