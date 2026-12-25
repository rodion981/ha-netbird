"""Conservative delivery from NetBird's cursorless audit window."""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.storage import Store

from .api import NetBirdDataError
from .const import DOMAIN
from .models import AUDIT_WINDOW_LIMIT, NetBirdAuditRecord
from .monitoring import NetBirdMonitorCoordinator

if TYPE_CHECKING:
    from . import NetBirdConfigEntry
    from .api import NetBirdApiClient

AUDIT_INTERVAL = 15 * 60
HISTORY_LIMIT = 2048
DELIVERY_LIMIT = 32
_GAP_REASONS = frozenset(
    {
        "lost_overlap",
        "delivery_limit",
        "history_reset",
        "history_limit",
        "window_limit",
        "delivery_unconfirmed",
    }
)


@dataclass(frozen=True, slots=True)
class AuditUpdate:
    """Bounded, sanitized events to deliver after checkpointing."""

    events: tuple[NetBirdAuditRecord, ...] = ()
    gap_reason: str | None = None


@dataclass(frozen=True, slots=True)
class AuditHistory:
    """Retain IDs and UTC times, including unseen activity codes for continuity."""

    seen: dict[str, datetime]
    suppressed_through: datetime | None = None
    gap_reason: str | None = None
    delivery_pending: bool = False
    window_fingerprint: str | None = None

    def as_storage(self) -> dict[str, Any]:
        return {
            "seen": {
                key: timestamp.isoformat() for key, timestamp in self.seen.items()
            },
            "suppressed_through": (
                self.suppressed_through.isoformat() if self.suppressed_through else None
            ),
            "gap_reason": self.gap_reason,
            "delivery_pending": self.delivery_pending,
            "window_fingerprint": self.window_fingerprint,
        }

    @classmethod
    def from_storage(cls, data: object) -> AuditHistory | None:
        if not isinstance(data, dict) or not isinstance(seen := data.get("seen"), dict):
            return None
        gap = data.get("gap_reason")
        if gap is not None and (not isinstance(gap, str) or gap not in _GAP_REASONS):
            return None
        pending = data.get("delivery_pending")
        fingerprint = data.get("window_fingerprint")
        if fingerprint is not None and (
            not isinstance(fingerprint, str)
            or len(fingerprint) != 64
            or any(char not in "0123456789abcdef" for char in fingerprint)
        ):
            fingerprint = None
        if len(seen) > HISTORY_LIMIT or type(pending) is not bool:
            return None
        try:
            parsed = {key: _stored_time(value) for key, value in seen.items()}
            cutoff = data.get("suppressed_through")
            return cls(
                parsed,
                _stored_time(cutoff) if cutoff is not None else None,
                gap,
                pending,
                fingerprint,
            )
        except ValueError, OverflowError:
            return None


def _stored_time(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("Invalid audit checkpoint time")
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError("Naive audit checkpoint time")
    return timestamp.astimezone(UTC)


def reconcile_audit(
    previous: AuditHistory | None,
    records: tuple[NetBirdAuditRecord, ...],
) -> tuple[AuditHistory, AuditUpdate]:
    """Deliver only new allowlisted events from an overlapping window."""
    current = {record.id: record for record in records}
    fingerprint = hashlib.sha256(
        json.dumps(
            sorted(
                (record.id, record.timestamp.isoformat(), record.code)
                for record in current.values()
            ),
            ensure_ascii=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    if (
        previous is not None
        and previous.seen
        and (previous.window_fingerprint == fingerprint)
    ):
        return replace(previous, gap_reason=None, delivery_pending=False), AuditUpdate()
    seen = {key: record.timestamp for key, record in current.items()}
    cutoff = previous.suppressed_through if previous else None
    gap: str | None = None
    events: list[NetBirdAuditRecord] = []

    if (previous is None or not previous.seen) and len(records) >= AUDIT_WINDOW_LIMIT:
        gap = "window_limit"
    elif previous is not None:
        shared = previous.seen.keys() & seen.keys()
        if (previous.seen and not shared) or any(
            previous.seen[key] != seen[key] for key in shared
        ):
            # After losing the window, old events may reappear alongside the
            # new baseline. Preserve a timestamp barrier against their replay.
            newest_seen = max(previous.seen.values(), default=cutoff)
            if newest_seen is not None:
                cutoff = max(cutoff or newest_seen, newest_seen)
            gap = "lost_overlap"
        elif not previous.seen and previous.gap_reason == "lost_overlap":
            gap = "lost_overlap"
        else:
            for record in current.values():
                if record.code is not None and record.id not in previous.seen:
                    if cutoff is not None and record.timestamp <= cutoff:
                        gap = "history_limit"
                    else:
                        events.append(record)
            events.sort(key=lambda record: (record.timestamp, record.id))
            seen = previous.seen | seen
            if len(events) > DELIVERY_LIMIT:
                gap = "delivery_limit"

    if len(seen) > HISTORY_LIMIT:
        ordered = sorted(seen.items(), key=lambda item: (item[1], item[0]))
        discarded_through = ordered[-HISTORY_LIMIT - 1][1]
        cutoff = max(cutoff or discarded_through, discarded_through)
        seen = dict(ordered[-HISTORY_LIMIT:])

    return (
        AuditHistory(seen, cutoff, gap, bool(events), fingerprint),
        AuditUpdate(tuple(events[-DELIVERY_LIMIT:]), gap),
    )


def _audit_store(
    hass: HomeAssistant, entry: NetBirdConfigEntry
) -> Store[dict[str, Any]]:
    return Store(
        hass,
        1,
        f"{DOMAIN}.audit.{entry.entry_id}",
        private=True,
        atomic_writes=True,
        serialize_in_event_loop=False,
    )


async def async_remove_audit_history(
    hass: HomeAssistant, entry: NetBirdConfigEntry
) -> None:
    """Remove the private per-entry checkpoint when the entry is removed."""
    await _audit_store(hass, entry).async_remove()


def create_audit_coordinator(
    hass: HomeAssistant, entry: NetBirdConfigEntry, client: NetBirdApiClient
) -> NetBirdMonitorCoordinator[AuditUpdate]:
    """Fetch, reconcile and checkpoint before handing events to the platform."""
    store = _audit_store(hass, entry)
    history: AuditHistory | None = None

    async def refresh() -> AuditUpdate:
        nonlocal history
        records = await client.async_get_audit_events()
        if hass.is_stopping:
            raise asyncio.CancelledError
        loaded = await store.async_load() if history is None else None
        previous = AuditHistory.from_storage(loaded) if loaded is not None else history
        checkpoint, update = reconcile_audit(previous, records)
        if loaded is not None:
            if previous is None:
                checkpoint = replace(checkpoint, gap_reason="history_reset")
                update = AuditUpdate(gap_reason="history_reset")
            elif previous.delivery_pending and update.gap_reason is None:
                # A restart can interrupt delivery after the commit and before
                # the next successful poll confirms that the process survived.
                checkpoint = replace(checkpoint, gap_reason="delivery_unconfirmed")
                update = replace(update, gap_reason="delivery_unconfirmed")
        if checkpoint != previous:
            payload = checkpoint.as_storage()
            write = asyncio.create_task(store.async_save(payload))
            try:
                await asyncio.shield(write)
            except asyncio.CancelledError:
                # Wait for the atomic write before a reload opens the same Store.
                await write
                raise
            if await store.async_load() != payload:
                # Store logs write errors without propagating them.
                raise NetBirdDataError("NetBird audit checkpoint could not be saved")
        history = checkpoint
        return update

    return NetBirdMonitorCoordinator(
        hass, entry, "NetBird audit", AUDIT_INTERVAL, refresh
    )
