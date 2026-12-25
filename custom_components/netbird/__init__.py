"""The NetBird integration."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryError,
    ConfigEntryNotReady,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.typing import ConfigType

from .api import (
    NetBirdApiClient,
    NetBirdAuthenticationError,
    NetBirdDataError,
    NetBirdPermissionError,
    NetBirdUpdateError,
)
from .audit import AuditUpdate, async_remove_audit_history, create_audit_coordinator
from .const import (
    CONF_ACCOUNT_ID,
    CONF_API_TOKEN,
    CONF_DEPLOYMENT_TYPE,
    DEPLOYMENT_CLOUD,
    DOMAIN,
)
from .coordinator import NetBirdCoordinator, NetBirdPeerCoordinator
from .deployment import (
    NetBirdDeploymentError,
    NetBirdResolutionError,
    async_resolve_deployment,
)
from .lifecycle import NetBirdPeerLifecycle
from .models import NetBirdAccount
from .monitoring import NetBirdMonitorCoordinator, NetBirdMonitoring
from .topology import NetBirdTopologyCoordinator
from .topology_lifecycle import async_setup_topology_lifecycle
from .transport import async_get_netbird_session, async_get_rate_limits

PLATFORMS = (Platform.BINARY_SENSOR, Platform.SENSOR)
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


@dataclass(frozen=True, slots=True)
class NetBirdRuntimeData:
    """Runtime data owned by a NetBird config entry."""

    client: NetBirdApiClient
    coordinator: NetBirdPeerCoordinator
    topology_coordinator: NetBirdTopologyCoordinator
    account: NetBirdAccount
    deployment_type: str
    dashboard_url: str | None
    custom_ca: bool
    settings_captured_at: datetime
    peer_lifecycle: NetBirdPeerLifecycle
    monitoring: NetBirdMonitoring
    audit: NetBirdMonitorCoordinator[AuditUpdate] | None

    @property
    def account_id(self) -> str:
        """Return the stable account identity for future platforms."""
        return self.account.id


type NetBirdConfigEntry = ConfigEntry[NetBirdRuntimeData]


async def async_setup(_hass: HomeAssistant, _config: ConfigType) -> bool:
    """Set up the NetBird integration package."""
    return True


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate useful diagnostics while preserving explicit user choices."""
    if entry.version > 3:
        return False
    if entry.version == 1:
        registry = er.async_get(hass)
        promoted_keys = (":last_seen", ":approval_required")
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            if (
                entity.platform == DOMAIN
                and entity.unique_id.endswith(promoted_keys)
                and entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
            ):
                registry.async_update_entity(entity.entity_id, disabled_by=None)
        hass.config_entries.async_update_entry(entry, version=2)
    if entry.version == 2:
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_DEPLOYMENT_TYPE: DEPLOYMENT_CLOUD},
            version=3,
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: NetBirdConfigEntry) -> bool:
    """Validate account identity and load the first authoritative peer snapshot."""
    account_id = entry.unique_id
    token = entry.data.get(CONF_API_TOKEN)
    if not isinstance(account_id, str) or not account_id.strip():
        raise ConfigEntryError("NetBird account identity is missing")
    if entry.data.get(CONF_ACCOUNT_ID) != account_id:
        raise ConfigEntryError("NetBird account identity does not match")
    if not isinstance(token, str) or not token:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        )

    try:
        deployment = await async_resolve_deployment(hass, entry.data)
    except NetBirdResolutionError:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from None
    except NetBirdDeploymentError as err:
        raise ConfigEntryError("NetBird deployment profile is invalid") from err

    session = async_get_netbird_session(hass, deployment)
    if deployment.deployment_type != DEPLOYMENT_CLOUD:
        entry.async_on_unload(session.close)
    client = NetBirdApiClient(
        session,
        token,
        base_url=deployment.api_url,
        ssl_context=deployment.ssl_context,
        rate_limits=async_get_rate_limits(hass),
    )
    try:
        account = await client.async_get_account()
        settings_captured_at = datetime.now(UTC)
    except NetBirdAuthenticationError:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="invalid_auth"
        ) from None
    except NetBirdPermissionError:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="insufficient_permissions"
        ) from None
    except NetBirdDataError:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="invalid_response"
        ) from None
    except NetBirdUpdateError:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="cannot_connect"
        ) from None
    except Exception:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="unknown"
        ) from None

    if account.id != account_id:
        raise ConfigEntryError("NetBird account identity changed")

    coordinator = NetBirdPeerCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    topology_coordinator = NetBirdTopologyCoordinator(hass, entry, client)
    peer_lifecycle = NetBirdPeerLifecycle(
        hass, entry, coordinator, topology_coordinator, account.id
    )
    monitoring = NetBirdMonitoring(
        hass, entry, client, coordinator, account, settings_captured_at
    )
    audit = (
        create_audit_coordinator(hass, entry, client)
        if monitoring.options.audit_events
        else None
    )
    entry.runtime_data = NetBirdRuntimeData(
        client=client,
        coordinator=coordinator,
        topology_coordinator=topology_coordinator,
        account=account,
        deployment_type=deployment.deployment_type,
        dashboard_url=deployment.dashboard_url,
        custom_ca=deployment.custom_ca,
        settings_captured_at=settings_captured_at,
        peer_lifecycle=peer_lifecycle,
        monitoring=monitoring,
        audit=audit,
    )
    await hass.config_entries.async_forward_entry_setups(entry, _platforms(entry))
    peer_lifecycle.async_start()
    async_setup_topology_lifecycle(hass, entry)
    entry.async_create_background_task(
        hass, topology_coordinator.async_refresh(), "NetBird initial topology refresh"
    )
    monitoring.async_start(hass, entry)
    if audit is not None:
        monitoring.async_start_poller(hass, entry, audit)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: NetBirdConfigEntry) -> bool:
    """Unload platforms and their coordinator listeners."""
    runtime = entry.runtime_data
    coordinators: list[NetBirdCoordinator[Any]] = [
        runtime.coordinator,
        runtime.topology_coordinator,
        *runtime.monitoring.coordinators,
    ]
    if runtime.audit is not None:
        coordinators.append(runtime.audit)
    active_requests = [
        request for item in coordinators if (request := item.async_cancel_request())
    ]
    await asyncio.gather(*active_requests, return_exceptions=True)
    if not await hass.config_entries.async_unload_platforms(entry, _platforms(entry)):
        return False
    await asyncio.gather(*(item.async_shutdown() for item in coordinators))
    return True


async def async_remove_entry(hass: HomeAssistant, entry: NetBirdConfigEntry) -> None:
    """Remove the checkpoint even if auditing is currently disabled."""
    await async_remove_audit_history(hass, entry)


def _platforms(entry: NetBirdConfigEntry) -> tuple[Platform, ...]:
    runtime = entry.runtime_data
    platforms = (
        (*PLATFORMS, Platform.UPDATE) if runtime.monitoring.management else PLATFORMS
    )
    return (*platforms, Platform.EVENT) if runtime.audit else platforms
