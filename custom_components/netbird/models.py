"""Typed snapshots returned by the NetBird API."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

AUDIT_WINDOW_LIMIT = 10_000
AUDIT_EVENT_CODES = (
    "peer.user.add",
    "peer.setupkey.add",
    "user.peer.delete",
    "peer.login.expire",
    "peer.approve",
    "peer.approval.revoke",
    "policy.add",
    "policy.update",
    "policy.delete",
    "network.create",
    "network.update",
    "network.delete",
)


@dataclass(frozen=True, slots=True)
class NetBirdAuditRecord:
    """Minimal audit identity and its allowlisted type, if any."""

    id: str
    timestamp: datetime
    code: str | None


@dataclass(frozen=True, slots=True)
class NetBirdAccount:
    """Normalized NetBird account snapshot."""

    id: str
    settings: NetBirdAccountSettings | None = None


@dataclass(frozen=True, slots=True)
class NetBirdAccountSettings:
    """Allowlisted settings from the account response."""

    peer_login_expiration_enabled: bool | None = None
    peer_login_expiration: int | None = None
    peer_inactivity_expiration_enabled: bool | None = None
    peer_inactivity_expiration: int | None = None
    auto_update_version: str | None = None
    auto_update_always: bool | None = None
    pq_mlkem_mode: str | None = None


@dataclass(frozen=True, slots=True)
class NetBirdManagementVersion:
    """Management versions reported by a self-hosted deployment."""

    installed: str | None
    latest: str | None


@dataclass(frozen=True, slots=True)
class NetBirdProxyClusters:
    """Aggregate cluster counts without retaining addresses or identifiers."""

    total: int
    online: int | None
    connected_proxies: int | None


@dataclass(frozen=True, slots=True)
class NetBirdProxyDomains:
    """Aggregate custom-domain counts without retaining private names."""

    total: int
    unvalidated: int | None


@dataclass(frozen=True, slots=True)
class NetBirdPeerLocalFlags:
    """Selected client local settings as reported by Management."""

    disable_dns: bool | None = None
    disable_client_routes: bool | None = None
    disable_firewall: bool | None = None
    server_ssh_allowed: bool | None = None


@dataclass(frozen=True, slots=True)
class NetBirdPeer:
    """Normalized NetBird peer snapshot."""

    id: str
    name: str | None = None
    created_at: datetime | None = None
    ip: str | None = None
    ipv6: str | None = None
    connection_ip: str | None = None
    connected: bool | None = None
    last_seen: datetime | None = None
    os: str | None = None
    kernel_version: str | None = None
    geoname_id: int | None = None
    version: str | None = None
    ssh_enabled: bool | None = None
    user_id: str | None = None
    hostname: str | None = None
    ui_version: str | None = None
    dns_label: str | None = None
    login_expiration_enabled: bool | None = None
    login_expired: bool | None = None
    last_login: datetime | None = None
    inactivity_expiration_enabled: bool | None = None
    approval_required: bool | None = None
    country_code: str | None = None
    city_name: str | None = None
    serial_number: str | None = None
    extra_dns_labels: tuple[str, ...] = ()
    ephemeral: bool | None = None
    accessible_peers_count: int | None = None
    group_ids: tuple[str, ...] | None = None
    groups_present: bool = False
    local_flags: NetBirdPeerLocalFlags = NetBirdPeerLocalFlags()


@dataclass(frozen=True, slots=True)
class NetBirdSnapshot:
    """Normalized account and peer snapshot from one refresh."""

    account: NetBirdAccount
    peers: tuple[NetBirdPeer, ...]


@dataclass(frozen=True, slots=True)
class NetBirdNetwork:
    """A current NetBird network."""

    id: str
    name: str
    description: str | None = None
    policy_ids: tuple[str, ...] | None = None
    policies_present: bool = False
    resource_ids: tuple[str, ...] | None = None
    router_ids: tuple[str, ...] | None = None
    resource_ids_valid: bool = True
    router_ids_valid: bool = True


@dataclass(frozen=True, slots=True)
class NetBirdResource:
    """A resource exposed through a NetBird network."""

    id: str
    network_id: str
    name: str
    address: str
    type: str
    enabled: bool
    group_ids: tuple[str, ...] | None = None
    groups_present: bool = False


@dataclass(frozen=True, slots=True)
class NetBirdRouter:
    """A peer or peer-group router attached to a network."""

    id: str
    network_id: str
    enabled: bool
    peer_id: str | None = None
    peer_group_ids: tuple[str, ...] = ()
    metric: int | None = None
    masquerade: bool | None = None


def confirmed_connections(peers: tuple[NetBirdPeer, ...]) -> int | None:
    """Count confirmed connections without inventing zero from unknown states."""
    count = sum(peer.connected is True for peer in peers)
    if count == 0 and any(peer.connected is None for peer in peers):
        return None
    return count
