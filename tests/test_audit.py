"""Audit delivery, durable history, API isolation and Recorder bounds."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.const import EVENT_STATE_CHANGED, STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store
from pytest_homeassistant_custom_component.common import (  # type: ignore[import-untyped]
    MockConfigEntry,
    async_fire_time_changed,
    async_test_home_assistant,
)

from custom_components.netbird import NetBirdConfigEntry
from custom_components.netbird.api import NetBirdApiClient, NetBirdPermissionError
from custom_components.netbird.audit import (
    AUDIT_INTERVAL,
    DELIVERY_LIMIT,
    HISTORY_LIMIT,
    AuditHistory,
    AuditUpdate,
    create_audit_coordinator,
    reconcile_audit,
)
from custom_components.netbird.const import CONF_ACCOUNT_ID, CONF_API_TOKEN, DOMAIN
from custom_components.netbird.models import AUDIT_WINDOW_LIMIT, NetBirdAuditRecord

ACCOUNT = "audit-demo"
NOW = datetime(2026, 12, 23, tzinfo=UTC)
AUDIT_PATH = "/api/events/audit"


@pytest.fixture
def hass_storage() -> dict[str, Any]:
    """Use HA's real atomic Store rather than the fixture's in-memory replacement."""
    return {}


@pytest.fixture
def hass_config_dir(tmp_path: Path) -> str:
    """Write test storage only into a disposable configuration directory."""
    (tmp_path / "custom_components").symlink_to(
        Path(__file__).parents[1] / "custom_components"
    )
    return str(tmp_path)


def _entry(hass: HomeAssistant, *, enabled: bool = True) -> NetBirdConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=ACCOUNT,
        version=3,
        data={CONF_ACCOUNT_ID: ACCOUNT, CONF_API_TOKEN: "synthetic"},
        options={"audit_events": True} if enabled else {},
    )
    entry.add_to_hass(hass)
    return cast(NetBirdConfigEntry, entry)


def _entity_id(hass: HomeAssistant, platform: str, key: str) -> str:
    entity_id = er.async_get(hass).async_get_entity_id(
        platform, DOMAIN, f"{ACCOUNT}:{key}"
    )
    assert entity_id is not None
    return entity_id


def _state(hass: HomeAssistant, entity_id: str) -> str:
    state = hass.states.get(entity_id)
    assert state is not None
    return state.state


def _record(id_: str, timestamp: datetime = NOW) -> NetBirdAuditRecord:
    return NetBirdAuditRecord(id_, timestamp, "policy.add")


def _payload(id_: str, *, code: str = "policy.add") -> dict[str, Any]:
    return {
        "id": id_,
        "timestamp": NOW.isoformat(),
        "activity_code": code,
        "activity": "private activity description",
        "initiator_email": "fixture@example.invalid",
        "target_id": "private-target",
        "meta": {"name": "private-metadata"},
    }


async def test_opt_in_audit_at_runtime_with_reload_and_gap_recovery(
    hass: HomeAssistant, freezer: Any
) -> None:
    """Exercise the real platforms, files, scheduler and event state changes."""
    entry = _entry(hass)
    initial = _payload("anchor", code="unlisted.activity")
    window: list[dict[str, Any]] = [initial]
    paths: list[str] = []
    denied = False

    async def get_json(path: str) -> Any:
        paths.append(path)
        if path == "/api/accounts":
            return [{"id": ACCOUNT}]
        if path == AUDIT_PATH:
            if denied:
                raise NetBirdPermissionError("denied")
            return window
        return []

    with patch(
        "custom_components.netbird.api.NetBirdApiClient._async_get_json",
        side_effect=get_json,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert paths.count(AUDIT_PATH) == 1
        audit = entry.runtime_data.audit
        assert audit is not None
        event_id = _entity_id(hass, "event", "audit_events")
        gap_id = _entity_id(hass, "binary_sensor", "audit_history_gap")
        account_count = _entity_id(hass, "sensor", "peer_count")
        assert _state(hass, event_id) == STATE_UNKNOWN
        assert _state(hass, gap_id) == "off"

        deliveries: list[dict[str, Any]] = []

        @callback
        def capture(event: Event[Any]) -> None:
            if event.data.get("entity_id") != event_id:
                return
            state = event.data.get("new_state")
            if state is not None and state.attributes.get("event_id") is not None:
                deliveries.append(dict(state.attributes))

        remove = hass.bus.async_listen(EVENT_STATE_CHANGED, capture)
        window = [_payload("c"), initial, _payload("b"), _payload("b")]
        freezer.tick(timedelta(seconds=AUDIT_INTERVAL))
        async_fire_time_changed(hass, datetime.now(UTC))
        await hass.async_block_till_done(wait_background_tasks=True)
        assert paths.count(AUDIT_PATH) == 2
        assert [item["event_id"] for item in deliveries] == ["b", "c"]
        assert all(item["event_type"] == "policy.add" for item in deliveries)
        assert all(item["source_timestamp"] == NOW.isoformat() for item in deliveries)
        assert "private-" not in str(deliveries)
        assert "fixture@example.invalid" not in str(deliveries)

        denied = True
        window.append(_payload("during-denial"))
        await audit.async_refresh()
        assert _state(hass, gap_id) == STATE_UNAVAILABLE
        assert _state(hass, account_count) == "0"
        assert len(deliveries) == 2

        denied = False
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        audit = entry.runtime_data.audit
        assert audit is not None
        assert _entity_id(hass, "event", "audit_events") == event_id
        assert [item["event_id"] for item in deliveries] == ["b", "c", "during-denial"]
        assert _state(hass, gap_id) == "on"

        window = [_payload("independent-window")]
        await audit.async_refresh()
        assert _state(hass, gap_id) == "on"
        window.extend([_payload("b"), _payload("c")])
        await audit.async_refresh()
        assert len(deliveries) == 3
        window.append(
            {
                **_payload("after-gap"),
                "timestamp": (NOW + timedelta(seconds=1)).isoformat(),
            }
        )
        await audit.async_refresh()
        assert deliveries[-1]["event_id"] == "after-gap"
        assert _state(hass, gap_id) == "off"

        checkpoint_file = Path(
            hass.config.path(".storage", f"netbird.audit.{entry.entry_id}")
        )
        stored = await asyncio.to_thread(checkpoint_file.read_text, encoding="utf-8")
        assert "after-gap" in stored
        assert "policy.add" not in stored
        assert "private-" not in stored
        remove()
        await hass.config_entries.async_remove(entry.entry_id)
        assert not await asyncio.to_thread(checkpoint_file.exists)


async def test_no_audit_api_or_entity_without_opt_in(hass: HomeAssistant) -> None:
    entry = _entry(hass, enabled=False)
    paths: list[str] = []

    async def get_json(path: str) -> Any:
        paths.append(path)
        return [{"id": ACCOUNT}] if path == "/api/accounts" else []

    with patch(
        "custom_components.netbird.api.NetBirdApiClient._async_get_json",
        side_effect=get_json,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert AUDIT_PATH not in paths
        assert entry.runtime_data.audit is None
        assert (
            er.async_get(hass).async_get_entity_id(
                "event", DOMAIN, f"{ACCOUNT}:audit_events"
            )
            is None
        )


async def test_audit_does_not_publish_when_checkpoint_write_fails(
    hass: HomeAssistant,
) -> None:
    entry = _entry(hass)
    window = [_payload("existing")]

    async def get_json(path: str) -> Any:
        if path == AUDIT_PATH:
            return window
        return [{"id": ACCOUNT}] if path == "/api/accounts" else []

    with patch(
        "custom_components.netbird.api.NetBirdApiClient._async_get_json",
        side_effect=get_json,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        event_id = _entity_id(hass, "event", "audit_events")
        audit = entry.runtime_data.audit
        assert audit is not None
        window.append(_payload("new"))
        with patch.object(Store, "async_save", return_value=None):
            await audit.async_refresh()
            assert _state(hass, event_id) == STATE_UNKNOWN
            assert not audit.last_update_success
        await audit.async_refresh()
        state = hass.states.get(event_id)
        assert state is not None
        assert state.attributes["event_id"] == "new"


async def test_audit_reload_during_checkpoint_marks_unconfirmed_delivery(
    hass: HomeAssistant,
) -> None:
    entry = _entry(hass)
    window = [_payload("existing")]
    saving = asyncio.Event()
    release_write = asyncio.Event()
    unloading = asyncio.Event()
    original_save = Store.async_save

    async def get_json(path: str) -> Any:
        if path == AUDIT_PATH:
            return window
        return [{"id": ACCOUNT}] if path == "/api/accounts" else []

    async def slow_save(store: Store[dict[str, Any]], data: dict[str, Any]) -> None:
        if store.key.startswith("netbird.audit.") and data["delivery_pending"]:
            saving.set()
            await release_write.wait()
        await original_save(store, data)

    with patch(
        "custom_components.netbird.api.NetBirdApiClient._async_get_json",
        side_effect=get_json,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        audit = entry.runtime_data.audit
        assert audit is not None
        event_id = _entity_id(hass, "event", "audit_events")
        original_cancel = audit.async_cancel_request

        def observe_cancellation() -> asyncio.Task[AuditUpdate] | None:
            unloading.set()
            return original_cancel()

        window.append(_payload("interrupted"))
        with (
            patch.object(Store, "async_save", slow_save),
            patch.object(audit, "async_cancel_request", observe_cancellation),
        ):
            refresh = hass.async_create_task(audit.async_refresh())
            await asyncio.wait_for(saving.wait(), timeout=5)
            reload = hass.async_create_task(
                hass.config_entries.async_reload(entry.entry_id)
            )
            try:
                await asyncio.wait_for(unloading.wait(), timeout=5)
            finally:
                release_write.set()
            assert await reload
            await asyncio.gather(refresh, return_exceptions=True)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert _state(hass, event_id) == STATE_UNKNOWN
        gap = hass.states.get(_entity_id(hass, "binary_sensor", "audit_history_gap"))
        assert gap is not None
        assert gap.state == "on"
        assert gap.attributes["reason"] == "delivery_unconfirmed"


async def test_audit_checkpoint_survives_fresh_home_assistant_runtime(
    hass: HomeAssistant,
) -> None:
    """A second HA instance reads the persisted file from the same config path."""
    entry = _entry(hass)
    client = AsyncMock(spec=NetBirdApiClient)
    anchor, delivered, next_event = map(_record, ("anchor", "delivered", "next"))
    client.async_get_audit_events.return_value = (anchor,)
    original = create_audit_coordinator(hass, entry, client)
    await original.async_refresh()
    client.async_get_audit_events.return_value = (anchor, delivered)
    await original.async_refresh()
    assert original.data.events == (delivered,)
    await original.async_shutdown()

    async with async_test_home_assistant(
        load_registries=False, config_dir=hass.config.config_dir
    ) as restarted:
        restored_entry = MockConfigEntry(
            domain=DOMAIN,
            entry_id=entry.entry_id,
            unique_id=entry.unique_id,
            data=entry.data,
            options=entry.options,
            version=entry.version,
        )
        restored_entry.add_to_hass(restarted)
        client.async_get_audit_events.return_value = (next_event, delivered, anchor)
        recovered = create_audit_coordinator(restarted, restored_entry, client)
        await recovered.async_refresh()
        assert recovered.data.events == (next_event,)
        assert recovered.data.gap_reason == "delivery_unconfirmed"
        await recovered.async_shutdown()


def test_audit_caps_history_and_delivery() -> None:
    older = tuple(_record(f"initial-{index:04}") for index in range(HISTORY_LIMIT + 5))
    history, first = reconcile_audit(None, older)
    assert not first.events
    assert len(history.seen) == HISTORY_LIMIT
    assert history.suppressed_through == NOW
    assert AuditHistory.from_storage(history.as_storage()) == history
    newer = tuple(
        _record(f"new-{index:02}", NOW + timedelta(seconds=index + 1))
        for index in range(DELIVERY_LIMIT + 3)
    )
    batch = (*older, *reversed(newer))
    history, update = reconcile_audit(history, batch)
    assert len(history.seen) == HISTORY_LIMIT
    assert update.events == newer[-DELIVERY_LIMIT:]
    assert update.gap_reason == "delivery_limit"
    _, unchanged = reconcile_audit(history, batch)
    assert not unchanged.events
    assert unchanged.gap_reason is None


def test_audit_oversized_unchanged_window_recovers_after_restart() -> None:
    records = tuple(_record(f"event-{index:04}") for index in range(HISTORY_LIMIT + 1))
    history, _ = reconcile_audit(None, records)
    restored = AuditHistory.from_storage(history.as_storage())
    history, unchanged = reconcile_audit(restored, tuple(reversed(records)))
    assert not unchanged.events
    assert unchanged.gap_reason is None
    history, changed = reconcile_audit(history, (*records, _record("new")))
    assert not changed.events
    assert changed.gap_reason == "history_limit"
    _, unchanged = reconcile_audit(history, (*records, _record("new")))
    assert unchanged.gap_reason is None


@pytest.mark.parametrize("fingerprint", [None, "invalid"])
def test_audit_checkpoint_without_valid_fingerprint(fingerprint: str | None) -> None:
    history, _ = reconcile_audit(None, (_record("anchor"),))
    stored = history.as_storage()
    if fingerprint is None:
        del stored["window_fingerprint"]
    else:
        stored["window_fingerprint"] = fingerprint
    restored = AuditHistory.from_storage(stored)
    assert restored is not None
    assert restored.seen == history.seen
    _, update = reconcile_audit(restored, (_record("anchor"), _record("new")))
    assert update.events == (_record("new"),)


def test_audit_saturated_window_after_empty_baseline_is_silent() -> None:
    history, _ = reconcile_audit(None, ())
    records = tuple(_record(str(i)) for i in range(AUDIT_WINDOW_LIMIT))
    _, update = reconcile_audit(history, records)
    assert not update.events
    assert update.gap_reason == "window_limit"


def test_audit_reports_new_id_on_a_forgotten_timestamp_boundary() -> None:
    with patch("custom_components.netbird.audit.HISTORY_LIMIT", 2):
        history, _ = reconcile_audit(None, tuple(map(_record, ("a", "b", "c"))))
        _, update = reconcile_audit(history, tuple(map(_record, ("b", "c", "d"))))
    assert not update.events
    assert update.gap_reason == "history_limit"


def test_audit_empty_baseline_and_empty_recovery() -> None:
    history, initial = reconcile_audit(None, ())
    assert not initial.events
    event = _record("first")
    history, update = reconcile_audit(history, (event,))
    assert update.events == (event,)
    history, update = reconcile_audit(history, ())
    assert update.gap_reason == "lost_overlap"
    history, update = reconcile_audit(history, (event,))
    assert update.gap_reason == "lost_overlap"
    assert not update.events
    _, update = reconcile_audit(history, (event,))
    assert update.gap_reason is None
    assert not update.events


@pytest.mark.parametrize(
    "stored",
    [
        {},
        {"seen": {}, "gap_reason": []},
        {"seen": {"event": "2026-01-02"}, "delivery_pending": False},
        {"seen": {"event": None}, "delivery_pending": False},
    ],
)
def test_audit_rejects_invalid_checkpoint(stored: dict[str, Any]) -> None:
    assert AuditHistory.from_storage(stored) is None
