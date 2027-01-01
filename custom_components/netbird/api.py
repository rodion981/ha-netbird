"""Async client for the NetBird API."""

from __future__ import annotations

import asyncio
import json
import math
import re
import ssl
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from hashlib import sha256
from time import monotonic
from typing import Any, Final
from weakref import WeakValueDictionary

from aiohttp import (
    ClientConnectorCertificateError,
    ClientConnectorSSLError,
    ClientError,
    ClientSession,
    ClientTimeout,
)
from yarl import URL

from .const import (
    API_BASE_URL,
    API_TIMEOUT_SECONDS,
    PEER_UPDATE_INTERVAL_SECONDS,
    TOPOLOGY_REQUEST_CONCURRENCY,
)
from .deployment import NetBirdBlockedAddressError
from .models import (
    AUDIT_EVENT_CODES,
    AUDIT_WINDOW_LIMIT,
    NetBirdAccount,
    NetBirdAccountSettings,
    NetBirdAuditRecord,
    NetBirdManagementVersion,
    NetBirdNetwork,
    NetBirdPeer,
    NetBirdPeerLocalFlags,
    NetBirdProxyClusters,
    NetBirdProxyDomains,
    NetBirdResource,
    NetBirdRouter,
    NetBirdSnapshot,
)

_ACCOUNTS_PATH: Final = "/api/accounts"
_PEERS_PATH: Final = "/api/peers"
_NETWORKS_PATH: Final = "/api/networks"
_INSTANCE_VERSION_PATH: Final = "/api/instance/version"
_AUDIT_PATH: Final = "/api/events/audit"
_PROXY_CLUSTERS_PATH: Final = "/api/reverse-proxies/clusters"
_PROXY_DOMAINS_PATH: Final = "/api/reverse-proxies/domains"
_MAX_AUDIT_RESPONSE_BYTES: Final = 8 * 1024 * 1024
_MAX_RESPONSE_BYTES: Final = 32 * 1024 * 1024
_MAX_RETRY_SECONDS: Final = 24 * 60 * 60
_TIMEOUT: Final = ClientTimeout(total=API_TIMEOUT_SECONDS)

# SemVer 2.0.0 with the existing optional NetBird "v" prefix.
_SEMVER_NUMBER: Final = r"(?:0|[1-9][0-9]*)"
_SEMVER_PRERELEASE_ID: Final = rf"(?:{_SEMVER_NUMBER}|[0-9]*[A-Za-z-][0-9A-Za-z-]*)"
_CLIENT_VERSION: Final = re.compile(
    rf"v?(?P<major>{_SEMVER_NUMBER})\.(?P<minor>{_SEMVER_NUMBER})\.{_SEMVER_NUMBER}"
    rf"(?:-{_SEMVER_PRERELEASE_ID}(?:\.{_SEMVER_PRERELEASE_ID})*)?"
    r"(?:\+[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*)?"
)


class NetBirdError(Exception):
    """Base exception for safe NetBird API failures."""


class NetBirdAuthenticationError(NetBirdError):
    """The NetBird PAT is invalid or expired."""


class NetBirdUpdateError(NetBirdError):
    """A refresh failed and can be retried by the coordinator."""


class NetBirdPermissionError(NetBirdUpdateError):
    """The NetBird PAT lacks a required permission without requiring reauth."""


class NetBirdResponseError(NetBirdUpdateError):
    """The NetBird API returned an unexpected HTTP response."""

    def __init__(self, status: int) -> None:
        super().__init__(f"NetBird API request failed with HTTP status {status}")
        self.status = status


class NetBirdRedirectError(NetBirdResponseError):
    """A redirect was rejected to avoid forwarding a PAT to another origin."""


class NetBirdEndpointUnavailableError(NetBirdResponseError):
    """An optional endpoint is unavailable on this deployment."""


class NetBirdRateLimitError(NetBirdResponseError):
    """The NetBird API rate limit was reached."""

    def __init__(
        self, retry_after: str | None, *, remaining: float | None = None
    ) -> None:
        super().__init__(429)
        self.retry_after = retry_after
        self._remaining = remaining

    @property
    def from_cooldown(self) -> bool:
        """Distinguish a locally deferred request from an HTTP response."""
        return self._remaining is not None

    def retry_delay(self, minimum: int) -> float:
        """Schedule after the shared deadline or the usual interval on HTTP 429."""
        if self._remaining is not None:
            # HA rounds down the scheduled loop time.
            return self._remaining + 1
        value = (self.retry_after or "").strip()
        try:
            if value.isascii() and value.isdecimal():
                delay = float(value)
            else:
                retry_at = parsedate_to_datetime(value)
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=UTC)
                delay = (retry_at - datetime.now(UTC)).total_seconds()
        except ValueError, TypeError, OverflowError:
            return float(minimum)
        if not math.isfinite(delay):
            return float(minimum)
        return max(float(minimum), min(delay, _MAX_RETRY_SECONDS))


class NetBirdServerError(NetBirdResponseError):
    """The NetBird API returned a server error."""


class NetBirdTransportError(NetBirdUpdateError):
    """A network transport failure prevented the request."""


class NetBirdTimeoutError(NetBirdTransportError):
    """A NetBird API request exceeded its total timeout."""


class NetBirdTlsError(NetBirdTransportError):
    """TLS verification failed while connecting to NetBird."""


class NetBirdAddressError(NetBirdTransportError):
    """The self-hosted API resolved to a blocked address."""


class NetBirdDataError(NetBirdUpdateError):
    """The NetBird API returned unusable data."""


class NetBirdJsonError(NetBirdDataError):
    """The NetBird API response was not valid JSON."""


class NetBirdSchemaError(NetBirdDataError):
    """The NetBird API response did not match the usable schema."""


class NetBirdRateLimits:
    """Keep one cooldown per API origin and PAT across client lifetimes."""

    def __init__(self, clock: Callable[[], float]) -> None:
        self._clock = clock
        self._deadlines: dict[tuple[str, bytes], float] = {}
        self._slots: WeakValueDictionary[tuple[str, bytes], asyncio.Semaphore] = (
            WeakValueDictionary()
        )

    def request_slots(self, key: tuple[str, bytes]) -> asyncio.Semaphore:
        if (slots := self._slots.get(key)) is None:
            slots = self._slots[key] = asyncio.Semaphore(TOPOLOGY_REQUEST_CONCURRENCY)
        return slots

    def check(self, key: tuple[str, bytes]) -> None:
        if (deadline := self._deadlines.get(key)) is None:
            return
        if (remaining := deadline - self._clock()) > 0:
            raise NetBirdRateLimitError(None, remaining=remaining)
        self._deadlines.pop(key)

    def record(self, key: tuple[str, bytes], error: NetBirdRateLimitError) -> None:
        now = self._clock()
        self._deadlines = {
            item: deadline
            for item, deadline in self._deadlines.items()
            if deadline > now
        }
        delay = error.retry_delay(PEER_UPDATE_INTERVAL_SECONDS)
        self._deadlines[key] = max(self._deadlines.get(key, now), now + delay)


class NetBirdApiClient:
    """Read-only async client for NetBird Cloud or a self-hosted server."""

    def __init__(
        self,
        session: ClientSession,
        token: str,
        *,
        base_url: str = API_BASE_URL,
        ssl_context: ssl.SSLContext | None = None,
        rate_limits: NetBirdRateLimits | None = None,
    ) -> None:
        """Initialize the client with Home Assistant's aiohttp session."""
        self._session = session
        self._token = token
        self._base_url = base_url
        self._ssl_context = ssl_context
        self._rate_limits = rate_limits or NetBirdRateLimits(monotonic)
        self._rate_limit_key = (
            str(URL(base_url).origin()),
            sha256(token.encode(errors="surrogatepass")).digest(),
        )
        self._request_slots = self._rate_limits.request_slots(self._rate_limit_key)

    async def async_get_account(self) -> NetBirdAccount:
        """Return the single account available to the PAT."""
        payload = await self._async_get_json(_ACCOUNTS_PATH)
        accounts = _require_list(payload, _ACCOUNTS_PATH)
        if len(accounts) != 1:
            raise NetBirdSchemaError(
                "NetBird accounts response must contain exactly one account"
            )

        account = _require_mapping(accounts[0], "account")
        return NetBirdAccount(
            id=_required_identifier(account, "account"),
            settings=_parse_account_settings(account.get("settings")),
        )

    async def async_get_visible_peer_count(self, peer_id: str) -> int | None:
        """Count unique visible peers without keeping private map details."""
        peer_id = _validated_path_id(peer_id, "peer")
        path = f"{_PEERS_PATH}/{peer_id}/accessible-peers"
        payload = await self._async_get_json(path)
        peers = _require_list(payload, "accessible peers")
        visible_ids = {
            _required_identifier(_require_mapping(peer, "accessible peer"), "peer")
            for peer in peers
        }
        # Restricted callers can also receive an empty map.
        return len(visible_ids) or None

    async def async_get_management_version(self) -> NetBirdManagementVersion:
        """Return only the installed and available Management versions."""
        payload = await self._async_get_json(_INSTANCE_VERSION_PATH)
        info = _require_mapping(payload, "instance version")
        return NetBirdManagementVersion(
            installed=reported_version(info.get("management_current_version")),
            latest=reported_version(info.get("management_available_version")),
        )

    async def _async_get_proxy_list(self, path: str) -> list[Any]:
        """Read a proxy list and identify unsupported optional endpoints."""
        try:
            payload = await self._async_get_json(path)
        except NetBirdResponseError as err:
            if err.status in (404, 501):
                raise NetBirdEndpointUnavailableError(err.status) from None
            raise
        return _require_list(payload, "reverse proxy")

    async def async_get_proxy_clusters(self) -> NetBirdProxyClusters:
        """Count visible clusters and connected proxies without retaining details."""
        items = await self._async_get_proxy_list(_PROXY_CLUSTERS_PATH)
        addresses: set[str] = set()
        online: int | None = 0
        connected: int | None = 0
        for item in items:
            cluster = _require_mapping(item, "proxy cluster")
            address = _required_string(cluster, "address", "proxy cluster")
            if address in addresses:
                raise NetBirdSchemaError("NetBird proxy cluster address is duplicated")
            addresses.add(address)
            reported_online = _reported_bool(cluster.get("online"))
            reported_connected = _reported_int(cluster.get("connected_proxies"))
            if reported_online is None:
                online = None
            elif online is not None:
                online += int(reported_online)
            if reported_connected is None:
                connected = None
            elif connected is not None:
                connected += reported_connected
        return NetBirdProxyClusters(len(items), online, connected)

    async def async_get_proxy_domains(self) -> NetBirdProxyDomains:
        """Count custom domains and unvalidated domains without retaining details."""
        items = await self._async_get_proxy_list(_PROXY_DOMAINS_PATH)
        domain_ids: set[str] = set()
        unvalidated: int | None = 0
        for item in items:
            domain = _require_mapping(item, "proxy domain")
            kind = domain.get("type")
            if kind == "free":
                continue
            if kind != "custom":
                raise NetBirdSchemaError("NetBird proxy domain type is invalid")
            domain_id = _required_identifier(domain, "proxy domain")
            if domain_id in domain_ids:
                raise NetBirdSchemaError("NetBird proxy domain id is duplicated")
            domain_ids.add(domain_id)
            validated = _reported_bool(domain.get("validated"))
            if validated is None:
                unvalidated = None
            elif unvalidated is not None:
                unvalidated += int(not validated)
        return NetBirdProxyDomains(len(domain_ids), unvalidated)

    async def async_get_audit_events(self) -> tuple[NetBirdAuditRecord, ...]:
        """Return bounded audit identities, timestamps and allowlisted codes."""
        payload = await self._async_get_json(_AUDIT_PATH)
        events = _require_list(payload, "audit events")
        if len(events) > AUDIT_WINDOW_LIMIT:
            raise NetBirdSchemaError("NetBird audit event count exceeds limit")

        seen: dict[str, tuple[datetime, str]] = {}
        records: list[NetBirdAuditRecord] = []
        for item in events:
            event = _require_mapping(item, "audit event")
            event_id = event.get("id")
            code = event.get("activity_code")
            timestamp = _optional_timestamp(event, "timestamp")
            if (
                not isinstance(event_id, str)
                or not re.fullmatch(r"[A-Za-z0-9._~-]{1,64}", event_id)
                or event_id in (".", "..")
                or not isinstance(code, str)
                or not code
                or len(code) > 128
                or timestamp is None
            ):
                raise NetBirdSchemaError("NetBird audit event fields are invalid")
            identity = (timestamp, code)
            if event_id in seen and seen[event_id] != identity:
                raise NetBirdSchemaError("NetBird audit event identifier conflicts")
            seen[event_id] = identity
            records.append(
                NetBirdAuditRecord(
                    id=event_id,
                    timestamp=timestamp,
                    code=code if code in AUDIT_EVENT_CODES else None,
                )
            )
        return tuple(records)

    async def async_get_peers(self) -> tuple[NetBirdPeer, ...]:
        """Return normalized peers available to the PAT."""
        payload = await self._async_get_json(_PEERS_PATH)
        peers = _require_list(payload, _PEERS_PATH)
        parsed_peers: list[NetBirdPeer] = []
        seen_ids: set[str] = set()
        for index, peer in enumerate(peers):
            parsed_peer = _parse_peer(_require_mapping(peer, f"peer[{index}]"))
            if parsed_peer.id in seen_ids:
                raise NetBirdSchemaError(
                    "NetBird peers response contains a duplicate peer id"
                )
            seen_ids.add(parsed_peer.id)
            parsed_peers.append(parsed_peer)
        return tuple(parsed_peers)

    async def async_get_snapshot(self) -> NetBirdSnapshot:
        """Return the account and peer data for one refresh."""
        account = await self.async_get_account()
        peers = await self.async_get_peers()
        return NetBirdSnapshot(account=account, peers=peers)

    async def async_get_networks(self) -> tuple[NetBirdNetwork, ...]:
        """Return the current Networks inventory."""
        payload = await self._async_get_json(_NETWORKS_PATH)
        return _unique_topology(
            tuple(
                _parse_network(_require_mapping(item, f"network[{index}]"))
                for index, item in enumerate(_require_list(payload, _NETWORKS_PATH))
            )
        )

    async def async_get_network_resources(
        self, network_id: str
    ) -> tuple[NetBirdResource, ...]:
        """Return resources attached to one network."""
        network_id = _validated_path_id(network_id, "network")
        path = f"/api/networks/{network_id}/resources"
        payload = await self._async_get_json(path)
        return _unique_topology(
            tuple(
                _parse_resource(
                    _require_mapping(item, f"resource[{index}]"), network_id
                )
                for index, item in enumerate(_require_list(payload, "network section"))
            )
        )

    async def async_get_network_routers(
        self, network_id: str
    ) -> tuple[NetBirdRouter, ...]:
        """Return routers attached to one network."""
        network_id = _validated_path_id(network_id, "network")
        path = f"/api/networks/{network_id}/routers"
        payload = await self._async_get_json(path)
        return _unique_topology(
            tuple(
                _parse_router(_require_mapping(item, f"router[{index}]"), network_id)
                for index, item in enumerate(_require_list(payload, "network section"))
            )
        )

    async def _async_get_json(self, path: str) -> Any:
        """Apply the shared PAT cooldown at the last boundary before HTTP."""
        self._rate_limits.check(self._rate_limit_key)
        try:
            async with asyncio.timeout(API_TIMEOUT_SECONDS), self._request_slots:
                # A response can set the cooldown while this request waits for a slot.
                self._rate_limits.check(self._rate_limit_key)
                try:
                    return await self._async_request_json(path)
                except NetBirdRateLimitError as error:
                    self._rate_limits.record(self._rate_limit_key, error)
                    raise
        except TimeoutError as error:
            raise NetBirdTimeoutError("NetBird API request timed out") from error

    async def _async_request_json(self, path: str) -> Any:
        """Request JSON and map all failures to integration-safe exceptions."""
        if (
            not self._token
            or not self._token.isascii()
            or not self._token.isprintable()
            or any(c.isspace() for c in self._token)
        ):
            raise NetBirdAuthenticationError("Invalid NetBird token format")
        headers = {
            "Accept": "application/json",
            "Authorization": f"Token {self._token}",
        }
        try:
            async with self._session.get(
                f"{self._base_url}{path}",
                headers=headers,
                timeout=_TIMEOUT,
                allow_redirects=False,
                ssl=self._ssl_context if self._ssl_context is not None else True,
            ) as response:
                _raise_for_status(
                    response.status,
                    response.headers.get("Retry-After"),
                )
                body = bytearray()
                max_bytes = (
                    _MAX_AUDIT_RESPONSE_BYTES
                    if path == _AUDIT_PATH
                    else _MAX_RESPONSE_BYTES
                )
                async for chunk in response.content.iter_chunked(65536):
                    if len(body) + len(chunk) > max_bytes:
                        raise NetBirdDataError("NetBird response exceeds size limit")
                    body.extend(chunk)
                try:
                    if len(body) >= 65536:
                        return await asyncio.to_thread(json.loads, body)
                    return json.loads(body)
                except ValueError, RecursionError:
                    raise NetBirdJsonError(
                        "NetBird API returned invalid JSON"
                    ) from None
        except NetBirdError:
            raise
        except NetBirdBlockedAddressError:
            raise NetBirdAddressError("NetBird API address is blocked") from None
        except TimeoutError as err:
            raise NetBirdTimeoutError("NetBird API request timed out") from err
        except (ClientConnectorCertificateError, ClientConnectorSSLError) as err:
            raise NetBirdTlsError("NetBird API TLS verification failed") from err
        except ClientError as err:
            raise NetBirdTransportError("NetBird API request failed") from err


def _raise_for_status(status: int, retry_after: str | None) -> None:
    """Map an HTTP status without reading or exposing its response body."""
    if status == 200:
        return
    if 300 <= status < 400:
        raise NetBirdRedirectError(status)
    if status == 401:
        raise NetBirdAuthenticationError("NetBird API authentication failed")
    if status == 403:
        raise NetBirdPermissionError("NetBird API permission denied")
    if status == 429:
        raise NetBirdRateLimitError(retry_after)
    if status >= 500:
        raise NetBirdServerError(status)
    raise NetBirdResponseError(status)


def _unique_topology[T: (NetBirdNetwork, NetBirdResource, NetBirdRouter)](
    items: tuple[T, ...],
) -> tuple[T, ...]:
    """Each identity can contribute only once to a snapshot or cleanup counter."""
    if len({item.id for item in items}) != len(items):
        raise NetBirdSchemaError("Duplicate NetBird topology identifier")
    return items


def _require_list(value: Any, context: str) -> list[Any]:
    """Return a JSON list or raise a safe schema error."""
    if not isinstance(value, list):
        raise NetBirdSchemaError(f"NetBird {context} response must be a list")
    return value


def _require_mapping(value: Any, context: str) -> Mapping[str, Any]:
    """Return a JSON object or raise a safe schema error."""
    if not isinstance(value, dict):
        raise NetBirdSchemaError(f"NetBird {context} must be an object")
    return value


def _required_identifier(data: Mapping[str, Any], context: str) -> str:
    """Return a non-empty resource identifier."""
    value = data.get("id")
    if not isinstance(value, str) or not value.strip():
        raise NetBirdSchemaError(f"NetBird {context} id must be a non-empty string")
    return value


def _required_string(data: Mapping[str, Any], field: str, context: str) -> str:
    value = data.get(field)
    if not isinstance(value, str) or not value.strip():
        raise NetBirdSchemaError(
            f"NetBird {context} {field} must be a non-empty string"
        )
    return value


def _required_bool(data: Mapping[str, Any], field: str, context: str) -> bool:
    value = data.get(field)
    if not isinstance(value, bool):
        raise NetBirdSchemaError(f"NetBird {context} {field} must be a boolean")
    return value


def _validated_path_id(value: str, context: str) -> str:
    if (
        not isinstance(value, str)
        or value in (".", "..")
        or not re.fullmatch(r"[A-Za-z0-9._~-]+", value)
    ):
        raise NetBirdSchemaError(f"NetBird {context} id is invalid")
    return value


def _optional_string(data: Mapping[str, Any], field: str) -> str | None:
    value = data.get(field)
    if value is None:
        return None
    if not isinstance(value, str):
        raise NetBirdSchemaError(f"NetBird peer {field} must be a string or null")
    return value


def _optional_bool(data: Mapping[str, Any], field: str) -> bool | None:
    value = data.get(field)
    if value is None:
        return None
    if not isinstance(value, bool):
        raise NetBirdSchemaError(f"NetBird peer {field} must be a boolean or null")
    return value


def _optional_int(data: Mapping[str, Any], field: str) -> int | None:
    value = data.get(field)
    if value is None:
        return None
    if not isinstance(value, int) or isinstance(value, bool):
        raise NetBirdSchemaError(f"NetBird peer {field} must be an integer or null")
    return value


def _optional_datetime(data: Mapping[str, Any], field: str) -> datetime | None:
    value = _optional_string(data, field)
    if value is None:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as err:
        raise NetBirdSchemaError(
            f"NetBird peer {field} must be an ISO 8601 timestamp"
        ) from err
    if parsed.tzinfo is None:
        raise NetBirdSchemaError(f"NetBird peer {field} must include a timezone offset")
    return parsed


def _optional_string_tuple(data: Mapping[str, Any], field: str) -> tuple[str, ...]:
    value = data.get(field)
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise NetBirdSchemaError(
            f"NetBird peer {field} must be a list of strings or null"
        )
    return tuple(value)


def _group_ids(
    data: Mapping[str, Any],
    context: str,
) -> tuple[bool, tuple[str, ...] | None]:
    """Preserve absent, null, empty, and populated group states."""
    if "groups" not in data:
        return False, None

    value = data["groups"]
    if value is None:
        return True, None
    if not isinstance(value, list):
        raise NetBirdSchemaError(
            f"NetBird {context} groups must be a list of objects or null"
        )

    group_ids = tuple(
        _required_identifier(
            _require_mapping(group, f"{context} group[{index}]"),
            f"{context} group[{index}]",
        )
        for index, group in enumerate(value)
    )
    return True, group_ids


def _reported_bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _reported_int(value: Any, minimum: int = 0) -> int | None:
    return value if type(value) is int and value >= minimum else None


def _reported_ids(value: Any) -> tuple[str, ...] | None:
    if isinstance(value, list) and all(
        isinstance(item, str) and item.strip() for item in value
    ):
        return tuple(value)
    return None


def _parse_account_settings(value: Any) -> NetBirdAccountSettings | None:
    if not isinstance(value, dict):
        return None
    update_version = value.get("auto_update_version")
    pq_mode = value.get("pq_mlkem_mode")
    settings = NetBirdAccountSettings(
        peer_login_expiration_enabled=_reported_bool(
            value.get("peer_login_expiration_enabled")
        ),
        peer_login_expiration=_reported_int(value.get("peer_login_expiration")),
        peer_inactivity_expiration_enabled=_reported_bool(
            value.get("peer_inactivity_expiration_enabled")
        ),
        peer_inactivity_expiration=_reported_int(
            value.get("peer_inactivity_expiration")
        ),
        auto_update_version=(
            update_version
            if update_version in ("disabled", "latest")
            else reported_version(update_version)
        ),
        auto_update_always=_reported_bool(value.get("auto_update_always")),
        pq_mlkem_mode=pq_mode if pq_mode in ("off", "permissive", "strict") else None,
    )
    return settings if settings != NetBirdAccountSettings() else None


def reported_version(value: object) -> str | None:
    """Accept a bounded SemVer, including NetBird's optional v prefix."""
    if (
        isinstance(value, str)
        and len(value) <= 100
        and _CLIENT_VERSION.fullmatch(value)
    ):
        return value
    return None


def comparable_version(value: object) -> str | None:
    """Use SemVer precedence identity, ignoring build metadata and the v prefix."""
    version = reported_version(value)
    return version.removeprefix("v").partition("+")[0] if version else None


def _version_precedence(
    version: str,
) -> tuple[tuple[int, ...], bool, tuple[tuple[bool, int, str], ...]]:
    core, separator, prerelease = version.partition("-")
    identifiers = (
        tuple(
            (not item.isdecimal(), len(item) if item.isdecimal() else 0, item)
            for item in prerelease.split(".")
        )
        if separator
        else ()
    )
    return tuple(map(int, core.split("."))), not separator, identifiers


def version_is_newer(latest: str, installed: str) -> bool:
    """Compare the precedence of two reported SemVer versions."""
    latest_version = comparable_version(latest)
    installed_version = comparable_version(installed)
    return (
        latest_version is not None
        and installed_version is not None
        and _version_precedence(latest_version) > _version_precedence(installed_version)
    )


def _parse_local_flags(value: Any, version: str | None) -> NetBirdPeerLocalFlags:
    if not isinstance(value, dict):
        return NetBirdPeerLocalFlags()

    # Management can serialize zero-valued flags for clients that never sent them.
    supports_flags = False
    if (client_version := _CLIENT_VERSION.fullmatch(version or "")) is not None:
        major, minor = client_version.group("major", "minor")
        # Check the feature threshold using the base major/minor version.
        supports_flags = major != "0" or len(minor) > 2 or int(minor) >= 61

    def reported_flag(key: str) -> bool | None:
        flag = _reported_bool(value.get(key))
        return flag if supports_flags or flag is True else None

    return NetBirdPeerLocalFlags(
        disable_dns=reported_flag("disable_dns"),
        disable_client_routes=reported_flag("disable_client_routes"),
        disable_firewall=reported_flag("disable_firewall"),
        server_ssh_allowed=reported_flag("server_ssh_allowed"),
    )


def _parse_peer(data: Mapping[str, Any]) -> NetBirdPeer:
    """Normalize one peer while tolerating omitted optional fields."""
    groups_present, group_ids = _group_ids(data, "peer")
    version = _optional_string(data, "version")
    return NetBirdPeer(
        id=_required_identifier(data, "peer"),
        name=_optional_string(data, "name"),
        created_at=_optional_timestamp(data, "created_at"),
        ip=_optional_string(data, "ip"),
        ipv6=_optional_string(data, "ipv6"),
        connection_ip=_optional_string(data, "connection_ip"),
        connected=_optional_bool(data, "connected"),
        last_seen=_optional_timestamp(data, "last_seen"),
        os=_optional_string(data, "os"),
        kernel_version=_optional_string(data, "kernel_version"),
        geoname_id=_optional_int(data, "geoname_id"),
        version=version,
        ssh_enabled=_optional_bool(data, "ssh_enabled"),
        user_id=_optional_string(data, "user_id"),
        hostname=_optional_string(data, "hostname"),
        ui_version=_optional_string(data, "ui_version"),
        dns_label=_optional_string(data, "dns_label"),
        login_expiration_enabled=_optional_bool(data, "login_expiration_enabled"),
        login_expired=_optional_bool(data, "login_expired"),
        last_login=_optional_timestamp(data, "last_login"),
        inactivity_expiration_enabled=_optional_bool(
            data, "inactivity_expiration_enabled"
        ),
        approval_required=_optional_bool(data, "approval_required"),
        country_code=_optional_string(data, "country_code"),
        city_name=_optional_string(data, "city_name"),
        serial_number=_optional_string(data, "serial_number"),
        extra_dns_labels=_optional_string_tuple(data, "extra_dns_labels"),
        ephemeral=_optional_bool(data, "ephemeral"),
        accessible_peers_count=_optional_int(data, "accessible_peers_count"),
        group_ids=group_ids,
        groups_present=groups_present,
        local_flags=_parse_local_flags(data.get("local_flags"), version),
    )


def _parse_network(data: Mapping[str, Any]) -> NetBirdNetwork:
    resource_ids = _reported_ids(data.get("resources"))
    router_ids = _reported_ids(data.get("routers"))
    return NetBirdNetwork(
        id=_validated_path_id(_required_identifier(data, "network"), "network"),
        name=_required_string(data, "name", "network"),
        description=_optional_string(data, "description"),
        policy_ids=_reported_ids(data.get("policies")),
        policies_present="policies" in data,
        resource_ids=resource_ids,
        router_ids=router_ids,
        resource_ids_valid=data.get("resources") is None or resource_ids is not None,
        router_ids_valid=data.get("routers") is None or router_ids is not None,
    )


def _parse_resource(data: Mapping[str, Any], network_id: str) -> NetBirdResource:
    try:
        groups_present, group_ids = _group_ids(data, "resource")
    except NetBirdSchemaError:
        groups_present, group_ids = True, None
    return NetBirdResource(
        id=_required_identifier(data, "resource"),
        network_id=network_id,
        name=_required_string(data, "name", "resource"),
        address=_required_string(data, "address", "resource"),
        type=_required_string(data, "type", "resource"),
        enabled=_required_bool(data, "enabled", "resource"),
        group_ids=group_ids,
        groups_present=groups_present,
    )


def _parse_router(data: Mapping[str, Any], network_id: str) -> NetBirdRouter:
    peer_group_ids = _optional_string_tuple(data, "peer_groups")
    peer_id = _optional_string(data, "peer") or None
    if (peer_id is not None and not peer_id.strip()) or any(
        not group.strip() for group in peer_group_ids
    ):
        raise NetBirdSchemaError("NetBird router target id is invalid")
    return NetBirdRouter(
        id=_required_identifier(data, "router"),
        network_id=network_id,
        enabled=_required_bool(data, "enabled", "router"),
        # Group routers can serialize the unused concrete peer as "".
        peer_id=peer_id,
        peer_group_ids=peer_group_ids,
        metric=_reported_int(data.get("metric"), minimum=1),
        masquerade=_reported_bool(data.get("masquerade")),
    )


def _optional_timestamp(data: Mapping[str, Any], field: str) -> datetime | None:
    """Treat an invalid optional timestamp as unknown, not a bad snapshot."""
    try:
        value = _optional_datetime(data, field)
        if value is None:
            return None
        normalized = value.astimezone(UTC)
    except NetBirdSchemaError, OverflowError:
        return None
    # NetBird returns Go's zero time when a peer has never logged in.
    return None if normalized == datetime.min.replace(tzinfo=UTC) else normalized
