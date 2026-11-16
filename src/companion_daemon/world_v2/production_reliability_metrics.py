"""Process-local rolling reliability counters for the visible chat lane.
The ledger remains the durable audit authority (``ModelResultRecorded`` and
``MessagePayloadStored`` events); this module only makes the current failure
rate checkable at a glance from ``/health`` without a ledger scan.  Counters
are in-memory, thread-safe, bounded, and reset on process restart — the
``since`` field makes that window explicit.
"""
from __future__ import annotations
from collections import deque
from datetime import UTC, datetime
import threading
import time
_WINDOW_SECONDS = 24 * 3600.0
_MAX_EVENTS_PER_KIND = 20_000
_KINDS = (
    "dispatch_acks",
    "visible_replies",
    "failsafe",
    "claim_repair",
    "shape_repair",
    "source_closure_reselection",
    "claim_free",
    "backup_recovery",
    "compact_reply_only",
    "compact_full_turn",
    "compact_recall",
)
_lock = threading.Lock()
_events: dict[str, deque[float]] = {kind: deque(maxlen=_MAX_EVENTS_PER_KIND) for kind in _KINDS}
_process_started_at = datetime.now(UTC)
def _record(kind: str) -> None:
    now = time.time()
    with _lock:
        bucket = _events[kind]
        bucket.append(now)
        _prune(bucket, now)
def _prune(bucket: deque[float], now: float) -> None:
    horizon = now - _WINDOW_SECONDS
    while bucket and bucket[0] < horizon:
        bucket.popleft()
def record_visible_reply() -> None:
    _record("visible_replies")
def record_dispatch_ack() -> None:
    _record("dispatch_acks")
def record_failsafe() -> None:
    _record("failsafe")
def record_compact_inbound_branch(branch: str) -> None:
    kind = {
        "reply_only": "compact_reply_only",
        "full_turn": "compact_full_turn",
        "recall": "compact_recall",
    }.get(branch)
    if kind is None:
        raise ValueError("compact inbound branch is not installed")
    _record(kind)
def reliability_snapshot() -> dict[str, object]:
    now = time.time()
    with _lock:
        counts = {}
        for kind, bucket in _events.items():
            _prune(bucket, now)
            counts[kind] = len(bucket)
    visible = counts["visible_replies"]
    failsafe = counts["failsafe"]
    return {
        "window_hours": 24,
        "since": _process_started_at.isoformat(),
        "dispatch_acks_24h": counts["dispatch_acks"],
        "visible_replies_24h": visible,
        "failsafe_24h": failsafe,
        "failsafe_rate_24h": (round(failsafe / visible, 4) if visible else None),
        "claim_repair_24h": counts["claim_repair"],
        "shape_repair_24h": counts["shape_repair"],
        "source_closure_reselection_24h": counts["source_closure_reselection"],
        "claim_free_24h": counts["claim_free"],
        "backup_recovery_24h": counts["backup_recovery"],
        "compact_reply_only_24h": counts["compact_reply_only"],
        "compact_full_turn_24h": counts["compact_full_turn"],
        "compact_recall_24h": counts["compact_recall"],
    }
__all__ = [
    "record_compact_inbound_branch",
    "record_dispatch_ack",
    "record_failsafe",
    "record_visible_reply",
    "reliability_snapshot",
    ]
