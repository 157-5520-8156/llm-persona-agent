from __future__ import annotations
from collections.abc import Mapping
from contextlib import closing
from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
from typing import Literal
from weakref import WeakKeyDictionary
from zoneinfo import ZoneInfo
from pydantic import Field, model_validator
from .character_interior.contracts import InteriorOpportunity
from .schema_core import FrozenModel
from .activity_continuation_source import ActivityCompletionSource
from .sqlite_coordination import configure_shared_sqlite_connection, sqlite_write_lock
class DayOpenAttempt(FrozenModel):
    ordinal: int = Field(ge=1, le=3)
    opportunity: InteriorOpportunity
    failure_code: str | None = None
    next_retry_at: datetime | None = None
class DayOpenJournal(FrozenModel):
    contract: Literal["day-open-opportunity-journal.1", "day-open-opportunity-journal.2", "day-open-opportunity-journal.3"] = "day-open-opportunity-journal.1"
    actor_ref: str
    day_key: str
    completion_source: ActivityCompletionSource | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    attempts: tuple[DayOpenAttempt, ...] = Field(min_length=1, max_length=3)
    terminal: bool = False
    terminal_reason: str | None = None
    proposal_id: str | None = None
    reconsideration_ref: str | None = Field(default=None, pattern=r"^reconsider:[0-9a-f]{64}$", exclude_if=lambda v: v is None)
    reconsider_at: datetime | None = Field(default=None, exclude_if=lambda v: v is None)
    deferred_choice_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$", exclude_if=lambda v: v is None)
    @model_validator(mode="after")
    def explicit_continuation_version(self):
        if self.contract.endswith(".3"):
            if (self.reconsider_at is None) != (self.deferred_choice_hash is None):
                raise ValueError("reconsideration needs a bound choice and due time")
            if self.reconsider_at is not None:
                selected = self.attempts[-1].opportunity.logical_time
                seconds = (self.reconsider_at - selected).total_seconds()
                if not self.terminal or self.terminal_reason != "role_reconsider" or not 60 <= seconds <= 86400:
                    raise ValueError("reconsideration journal is not a bounded terminal choice")
            return self
        if self.completion_source and self.completion_source.terminal_kind != "completed":
            raise ValueError("legacy journal requires a completed activity")
        if any(x is not None for x in (self.reconsideration_ref, self.reconsider_at, self.deferred_choice_hash)):
            raise ValueError("legacy journal cannot schedule reconsideration")
        if self.contract.endswith(".2") != (self.completion_source is not None):
            raise ValueError("journal version disagrees with continuation source")
        return self
    @property
    def storage_key(self):
        if self.reconsideration_ref is not None:
            return self.reconsideration_ref
        return ("continuation:" + self.completion_source.event_ref
                if self.completion_source is not None else self.day_key)
_SCHEMA = """CREATE TABLE IF NOT EXISTS world_v2_day_open_opportunities (
world_id TEXT NOT NULL, actor_ref TEXT NOT NULL, day_key TEXT NOT NULL,
body TEXT NOT NULL, PRIMARY KEY(world_id,actor_ref,day_key))"""
class DayOpenOpportunityStore:
    def __init__(self, ledger):
        self._world = ledger.world_id
        path = getattr(ledger, "_database_path", None)
        self._path = Path(path) if path is not None else None
        self._memory = {}
        if self._path is not None:
            with sqlite_write_lock(self._path), closing(self._connect()) as connection:
                connection.execute(_SCHEMA)
    def _connect(self):
        connection = sqlite3.connect(self._path, isolation_level=None)
        configure_shared_sqlite_connection(connection)
        return connection
    def records(self, actor_ref):
        if self._path is None:
            values = [value for (actor, _), value in self._memory.items() if actor == actor_ref]
        else:
            with closing(self._connect()) as connection:
                values = [
                    row[0]
                    for row in connection.execute(
                        "SELECT body FROM world_v2_day_open_opportunities WHERE world_id=? AND actor_ref=? ORDER BY day_key",
                        (self._world, actor_ref),
                    )
                ]
        return tuple(DayOpenJournal.model_validate_json(value) for value in values)
    def save(self, value, *, expected=None):
        body = value.model_dump_json()
        old = expected.model_dump_json() if expected is not None else None
        key = (value.actor_ref, value.storage_key)
        if self._path is None:
            if self._memory.get(key) != old:
                raise ValueError("day_open.journal_conflict")
            self._memory[key] = body
            return value
        with sqlite_write_lock(self._path), closing(self._connect()) as connection:
            if expected is None:
                written = connection.execute(
                    "INSERT OR IGNORE INTO world_v2_day_open_opportunities VALUES(?,?,?,?)",
                    (self._world, *key, body),
                ).rowcount
            else:
                written = connection.execute(
                    "UPDATE world_v2_day_open_opportunities SET body=? WHERE world_id=? AND actor_ref=? AND day_key=? AND body=?",
                    (body, self._world, *key, old),
                ).rowcount
            if written != 1:
                raise ValueError("day_open.journal_conflict")
        return value
_STORES = WeakKeyDictionary()
def waiting_reconsiderations(records):
    consumed = {row.reconsideration_ref for row in records if row.reconsideration_ref}
    return tuple(row for row in records if row.reconsider_at is not None
                 and "reconsider:" + row.deferred_choice_hash not in consumed)
def day_open_store_for_ledger(ledger):
    store = _STORES.get(ledger)
    if store is None:
        store = DayOpenOpportunityStore(ledger)
        _STORES[ledger] = store
    return store
def day_open_retry_due(ledger, *, actor_ref):
    try:
        store = _STORES.get(ledger)
    except TypeError:
        store = None
    if store is None:
        return None
    records = store.records(actor_ref)
    return min(
        [
            row.attempts[-1].next_retry_at or row.attempts[-1].opportunity.logical_time
            for row in records
            if not row.terminal
        ],
        default=None,
    )
def day_open_reconsideration_due(ledger, *, actor_ref):
    try:
        store = _STORES.get(ledger)
    except TypeError:
        store = None
    if store is None:
        return None
    return min((row.reconsider_at for row in waiting_reconsiderations(store.records(actor_ref))), default=None)
TECHNICAL_RECOVERY_COOLDOWN_SECONDS = 900


def has_live_self_directed_agenda(projection, *, actor_ref: str) -> bool:
    return any(
        x.owner_actor_ref == actor_ref
        and x.status in {"planned", "active", "paused"}
        and (
            x.scheduled_window is None
            or projection.logical_time is None
            or x.scheduled_window.closes_at > projection.logical_time
        )
        for x in projection.plans
    )


def technical_recovery_eligible(
    row: DayOpenJournal,
    *,
    logical_time: datetime | None,
    min_interval: int,
    timezone: ZoneInfo | None = None,
) -> bool:
    """Allow same-day recovery when a day-open/continuation failed only for technical reasons.

    Never reopens genuine character decisions (plan_accepted, role_no_op, role_continued,
    role_reconsider, role_plan_response) or expired/superseded rows.
    """
    if (
        logical_time is None
        or not row.terminal
        or row.terminal_reason != "technical_attempts_exhausted"
        or not row.attempts
    ):
        return False
    last_attempt = row.attempts[-1]
    last_attempt_at = last_attempt.opportunity.logical_time
    if last_attempt_at is None:
        return False
    tz = timezone
    if tz is None:
        tz_name: str | None = None
        manifest = getattr(last_attempt.opportunity, "capability_manifest", None)
        payload = getattr(manifest, "payload", None) if manifest is not None else None
        if not isinstance(payload, Mapping) and manifest is not None:
            raw_pj = getattr(manifest, "payload_json", None)
            if isinstance(raw_pj, str) and raw_pj:
                try:
                    payload = json.loads(raw_pj)
                except Exception:
                    payload = None
        if isinstance(payload, Mapping):
            sdi = payload.get("self_directed_intent")
            if isinstance(sdi, Mapping) and isinstance(sdi.get("timezone_name"), str):
                tz_name = sdi["timezone_name"]
        try:
            tz = ZoneInfo(tz_name) if tz_name else ZoneInfo("UTC")
        except Exception:
            tz = ZoneInfo("UTC")
    from .daily_occasion import local_day_key
    if local_day_key(logical_time, tz) != row.day_key:
        return False
    cooldown_seconds = max(min_interval, TECHNICAL_RECOVERY_COOLDOWN_SECONDS)
    return logical_time >= last_attempt_at + timedelta(seconds=cooldown_seconds)


def pending_activity_continuation_source(ledger, *, actor_ref, projection):
    import os
    from .activity_continuation_source import latest_completion_source
    try:
        store = _STORES.get(ledger)
    except TypeError:
        store = None
    if store is None or projection.logical_time is None:
        return None
    records = store.records(actor_ref)
    if any(not row.terminal for row in records):
        return None  # Existing retries retain their own pin and deadline.
    raw_interval = os.environ.get("WORLD_V2_ACTIVITY_MIN_INTERVAL_SECONDS", "").strip()
    try:
        min_interval = int(raw_interval) if raw_interval else 0
    except ValueError:
        min_interval = 0
    live_agenda = has_live_self_directed_agenda(projection, actor_ref=actor_ref)
    if min_interval > 0:
        if live_agenda:
            return None
        last_attempt_at = max(
            (
                attempt.opportunity.logical_time
                for row in records
                for attempt in row.attempts
                if attempt.opportunity.logical_time is not None
            ),
            default=None,
        )
        if last_attempt_at is not None and projection.logical_time < last_attempt_at + timedelta(
            seconds=min_interval
        ):
            return None
    source = latest_completion_source(
        projection,
        actor_ref=actor_ref,
        include_abandoned=True,
        allow_existing_plans=(min_interval <= 0),
    )
    if source is None:
        return None
    matching = [
        row
        for row in records
        if row.completion_source is not None and row.completion_source.event_ref == source.event_ref
    ]
    if not matching:
        return source
    if not live_agenda and all(
        technical_recovery_eligible(
            row, logical_time=projection.logical_time, min_interval=min_interval
        )
        for row in matching
    ):
        return source
    return None
def activity_continuation_due(ledger, *, actor_ref, projection):
    if pending_activity_continuation_source(ledger,actor_ref=actor_ref,projection=projection) is not None:
        return projection.logical_time + timedelta(seconds=1)
    return None
