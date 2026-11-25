from __future__ import annotations

from contextlib import closing
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Literal
from weakref import WeakKeyDictionary

from pydantic import Field

from .schema_core import FrozenModel
from .sqlite_coordination import configure_shared_sqlite_connection, sqlite_write_lock

OutreachImpulsePurpose = Literal[
    "world_stimulus_appraisal",
    "external_perception_attention",
    "private_impression_reflection",
    "silent_revisit",
    "web_search_followup",
]

DEFAULT_OUTREACH_IMPULSE_TTL_SECONDS = 43_200  # 12 hours

AUTHORED_OUTREACH_PURPOSES = frozenset(
    {
        "world_stimulus_appraisal",
        "external_perception_attention",
        "private_impression_reflection",
        "silent_revisit",
        "web_search_followup",
    }
)

AUTHORED_OUTREACH_SOURCE_EVENT_TYPES = frozenset(
    {
        "AppraisalAccepted",
        "WorldOccurrenceSettled",
        "ExperienceCommitted",
        "ExternalPerceptionRecorded",
        "PrivateImpressionAccepted",
        "ActivityCompleted",
        "ActivityAbandoned",
        "PerceptionResultAccepted",
        "ExecutionReceiptRecorded",
        "ObservationRecorded",
        "TriggerProcessCompleted",
    }
)

AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX = (
    "consideration:social-initiative:authored-outreach-impulse:"
)
AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON = "occasion:authored_outreach_impulse"

_IMPULSE_SCHEMA = """
CREATE TABLE IF NOT EXISTS world_v2_character_outreach_impulses (
    impulse_id TEXT PRIMARY KEY,
    world_id TEXT NOT NULL,
    actor_ref TEXT NOT NULL,
    source_purpose TEXT NOT NULL,
    source_event_ref TEXT NOT NULL,
    source_event_hash TEXT NOT NULL,
    thought TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    consumed_by_consideration_id TEXT,
    UNIQUE (world_id, source_event_ref)
);
CREATE INDEX IF NOT EXISTS world_v2_character_outreach_impulses_active
ON world_v2_character_outreach_impulses (
    world_id, actor_ref, consumed_at, expires_at, created_at
);
"""


def _ensure_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("outreach impulse timestamps must be timezone-aware")
    return value.astimezone(UTC)


def _parse_iso_utc(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(UTC)


def _normalize_hash(raw: str) -> str:
    cleaned = raw.strip().removeprefix("sha256:")
    if len(cleaned) != 64 or any(ch not in "0123456789abcdef" for ch in cleaned):
        raise ValueError("outreach impulse source_event_hash must be 64 lowercase hex chars")
    return cleaned


def authored_outreach_impulse_id(*, world_id: str, source_event_ref: str) -> str:
    digest = hashlib.sha256(
        json.dumps(
            {
                "world_id": world_id,
                "source_event_ref": source_event_ref,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return f"outreach-impulse:{digest}"


def authored_outreach_consideration_id(*, impulse_id: str) -> str:
    digest = hashlib.sha256(
        json.dumps(
            {"impulse_id": impulse_id},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    return AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX + digest


class CharacterOutreachImpulse(FrozenModel):
    impulse_id: str = Field(min_length=1, max_length=256)
    world_id: str = Field(min_length=1, max_length=256)
    actor_ref: str = Field(min_length=1, max_length=256)
    source_purpose: OutreachImpulsePurpose
    source_event_ref: str = Field(min_length=1, max_length=512)
    source_event_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    thought: str = Field(min_length=1, max_length=1_600)
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None = None
    consumed_by_consideration_id: str | None = None


class CharacterOutreachImpulseStore:
    def record(
        self,
        *,
        actor_ref: str,
        source_purpose: OutreachImpulsePurpose,
        source_event_ref: str,
        source_event_hash: str,
        thought: str,
        created_at: datetime,
        ttl_seconds: int = DEFAULT_OUTREACH_IMPULSE_TTL_SECONDS,
    ) -> CharacterOutreachImpulse:
        raise NotImplementedError

    def list_active(
        self,
        *,
        actor_ref: str,
        now: datetime,
    ) -> tuple[CharacterOutreachImpulse, ...]:
        raise NotImplementedError

    def latest_consumed_at(
        self,
        *,
        actor_ref: str,
        source_purpose: OutreachImpulsePurpose,
    ) -> datetime | None:
        return None

    def get_by_id(self, impulse_id: str) -> CharacterOutreachImpulse | None:
        raise NotImplementedError

    def get_by_source_event(
        self, source_event_ref: str
    ) -> CharacterOutreachImpulse | None:
        raise NotImplementedError

    def mark_consumed(
        self,
        *,
        impulse_id: str,
        consumed_by_consideration_id: str,
        consumed_at: datetime,
    ) -> bool:
        raise NotImplementedError


def _validate_record_inputs(
    *,
    world_id: str,
    actor_ref: str,
    source_purpose: OutreachImpulsePurpose,
    source_event_ref: str,
    source_event_hash: str,
    thought: str,
    created_at: datetime,
    ttl_seconds: int,
) -> CharacterOutreachImpulse:
    if not world_id:
        raise ValueError("outreach impulse requires world_id")
    if not actor_ref or not actor_ref.strip():
        raise ValueError("outreach impulse requires actor_ref")
    if source_purpose not in AUTHORED_OUTREACH_PURPOSES:
        raise ValueError(f"unsupported outreach impulse purpose: {source_purpose!r}")
    if not source_event_ref or not source_event_ref.strip():
        raise ValueError("outreach impulse requires source_event_ref")
    max_thought = 1_600 if source_purpose == "web_search_followup" else 240
    cleaned_thought = thought.strip()[:max_thought].strip()
    if not cleaned_thought:
        raise ValueError("outreach impulse thought cannot be blank")
    if ttl_seconds <= 0:
        raise ValueError("outreach impulse ttl_seconds must be positive")
    created_utc = _ensure_aware_utc(created_at)
    expires_utc = created_utc + timedelta(seconds=int(ttl_seconds))
    normalized_hash = _normalize_hash(source_event_hash)
    impulse_id = authored_outreach_impulse_id(
        world_id=world_id,
        source_event_ref=source_event_ref,
    )
    return CharacterOutreachImpulse(
        impulse_id=impulse_id,
        world_id=world_id,
        actor_ref=actor_ref,
        source_purpose=source_purpose,
        source_event_ref=source_event_ref,
        source_event_hash=normalized_hash,
        thought=cleaned_thought,
        created_at=created_utc,
        expires_at=expires_utc,
    )


class InMemoryCharacterOutreachImpulseStore(CharacterOutreachImpulseStore):
    def __init__(self, *, world_id: str = "world:test") -> None:
        if not world_id:
            raise ValueError("outreach impulse store requires world_id")
        self._world_id = world_id
        self._lock = RLock()
        self._by_id: dict[str, CharacterOutreachImpulse] = {}
        self._by_source: dict[str, str] = {}

    @property
    def world_id(self) -> str:
        return self._world_id

    def record(
        self,
        *,
        actor_ref: str,
        source_purpose: OutreachImpulsePurpose,
        source_event_ref: str,
        source_event_hash: str,
        thought: str,
        created_at: datetime,
        ttl_seconds: int = DEFAULT_OUTREACH_IMPULSE_TTL_SECONDS,
    ) -> CharacterOutreachImpulse:
        candidate = _validate_record_inputs(
            world_id=self._world_id,
            actor_ref=actor_ref,
            source_purpose=source_purpose,
            source_event_ref=source_event_ref,
            source_event_hash=source_event_hash,
            thought=thought,
            created_at=created_at,
            ttl_seconds=ttl_seconds,
        )
        with self._lock:
            existing_id = self._by_source.get(candidate.source_event_ref)
            if existing_id is not None:
                return self._by_id[existing_id]
            self._by_id[candidate.impulse_id] = candidate
            self._by_source[candidate.source_event_ref] = candidate.impulse_id
            return candidate

    def list_active(
        self,
        *,
        actor_ref: str,
        now: datetime,
    ) -> tuple[CharacterOutreachImpulse, ...]:
        now_utc = _ensure_aware_utc(now)
        with self._lock:
            active = [
                item
                for item in self._by_id.values()
                if item.actor_ref == actor_ref
                and item.consumed_at is None
                and item.expires_at > now_utc
            ]
        active.sort(key=lambda item: (item.created_at, item.impulse_id))
        return tuple(active)

    def latest_consumed_at(
        self,
        *,
        actor_ref: str,
        source_purpose: OutreachImpulsePurpose,
    ) -> datetime | None:
        with self._lock:
            consumed = [
                item.consumed_at
                for item in self._by_id.values()
                if item.actor_ref == actor_ref
                and item.source_purpose == source_purpose
                and item.consumed_at is not None
            ]
        return max(consumed) if consumed else None

    def get_by_id(self, impulse_id: str) -> CharacterOutreachImpulse | None:
        with self._lock:
            return self._by_id.get(impulse_id)

    def get_by_source_event(
        self, source_event_ref: str
    ) -> CharacterOutreachImpulse | None:
        with self._lock:
            impulse_id = self._by_source.get(source_event_ref)
            return self._by_id.get(impulse_id) if impulse_id is not None else None

    def mark_consumed(
        self,
        *,
        impulse_id: str,
        consumed_by_consideration_id: str,
        consumed_at: datetime,
    ) -> bool:
        if not consumed_by_consideration_id or not consumed_by_consideration_id.strip():
            raise ValueError("consumed_by_consideration_id is required")
        consumed_utc = _ensure_aware_utc(consumed_at)
        with self._lock:
            existing = self._by_id.get(impulse_id)
            if existing is None or existing.consumed_at is not None:
                return False
            self._by_id[impulse_id] = existing.model_copy(
                update={
                    "consumed_at": consumed_utc,
                    "consumed_by_consideration_id": consumed_by_consideration_id,
                }
            )
            return True


class SQLiteCharacterOutreachImpulseStore(CharacterOutreachImpulseStore):
    def __init__(self, *, path: str | Path, world_id: str) -> None:
        if not world_id:
            raise ValueError("outreach impulse store requires world_id")
        self._world_id = world_id
        self._path = Path(path).expanduser().absolute()
        self._lock = RLock()
        self._database_write_lock = sqlite_write_lock(self._path)
        with self._lock, self._database_write_lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                conn.executescript(_IMPULSE_SCHEMA)

    @property
    def world_id(self) -> str:
        return self._world_id

    @property
    def database_path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(
            self._path,
            isolation_level=None,
            check_same_thread=False,
        )
        conn.row_factory = sqlite3.Row
        return conn

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> CharacterOutreachImpulse:
        return CharacterOutreachImpulse(
            impulse_id=str(row["impulse_id"]),
            world_id=str(row["world_id"]),
            actor_ref=str(row["actor_ref"]),
            source_purpose=str(row["source_purpose"]),  # type: ignore[arg-type]
            source_event_ref=str(row["source_event_ref"]),
            source_event_hash=str(row["source_event_hash"]),
            thought=str(row["thought"]),
            created_at=_parse_iso_utc(str(row["created_at"])),
            expires_at=_parse_iso_utc(str(row["expires_at"])),
            consumed_at=(
                _parse_iso_utc(str(row["consumed_at"]))
                if row["consumed_at"] is not None
                else None
            ),
            consumed_by_consideration_id=(
                str(row["consumed_by_consideration_id"])
                if row["consumed_by_consideration_id"] is not None
                else None
            ),
        )

    def record(
        self,
        *,
        actor_ref: str,
        source_purpose: OutreachImpulsePurpose,
        source_event_ref: str,
        source_event_hash: str,
        thought: str,
        created_at: datetime,
        ttl_seconds: int = DEFAULT_OUTREACH_IMPULSE_TTL_SECONDS,
    ) -> CharacterOutreachImpulse:
        candidate = _validate_record_inputs(
            world_id=self._world_id,
            actor_ref=actor_ref,
            source_purpose=source_purpose,
            source_event_ref=source_event_ref,
            source_event_hash=source_event_hash,
            thought=thought,
            created_at=created_at,
            ttl_seconds=ttl_seconds,
        )
        with self._lock, self._database_write_lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO world_v2_character_outreach_impulses (
                        impulse_id,
                        world_id,
                        actor_ref,
                        source_purpose,
                        source_event_ref,
                        source_event_hash,
                        thought,
                        created_at,
                        expires_at,
                        consumed_at,
                        consumed_by_consideration_id
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
                    """,
                    (
                        candidate.impulse_id,
                        candidate.world_id,
                        candidate.actor_ref,
                        candidate.source_purpose,
                        candidate.source_event_ref,
                        candidate.source_event_hash,
                        candidate.thought,
                        candidate.created_at.isoformat(),
                        candidate.expires_at.isoformat(),
                    ),
                )
                row = conn.execute(
                    """
                    SELECT * FROM world_v2_character_outreach_impulses
                    WHERE world_id = ? AND source_event_ref = ?
                    """,
                    (self._world_id, candidate.source_event_ref),
                ).fetchone()
                if row is None:
                    raise RuntimeError("failed to persist character outreach impulse")
                return self._row_to_model(row)

    def list_active(
        self,
        *,
        actor_ref: str,
        now: datetime,
    ) -> tuple[CharacterOutreachImpulse, ...]:
        now_utc = _ensure_aware_utc(now)
        with self._lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                rows = conn.execute(
                    """
                    SELECT * FROM world_v2_character_outreach_impulses
                    WHERE world_id = ?
                      AND actor_ref = ?
                      AND consumed_at IS NULL
                    ORDER BY created_at ASC, impulse_id ASC
                    """,
                    (self._world_id, actor_ref),
                ).fetchall()
        active = [
            model
            for row in rows
            if (model := self._row_to_model(row)).expires_at > now_utc
        ]
        active.sort(key=lambda item: (item.created_at, item.impulse_id))
        return tuple(active)

    def latest_consumed_at(
        self,
        *,
        actor_ref: str,
        source_purpose: OutreachImpulsePurpose,
    ) -> datetime | None:
        with self._lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                row = conn.execute(
                    """
                    SELECT MAX(consumed_at) AS latest
                    FROM world_v2_character_outreach_impulses
                    WHERE world_id = ?
                      AND actor_ref = ?
                      AND source_purpose = ?
                      AND consumed_at IS NOT NULL
                    """,
                    (self._world_id, actor_ref, source_purpose),
                ).fetchone()
        if row is None or not row["latest"]:
            return None
        return _parse_iso_utc(str(row["latest"]))

    def get_by_id(self, impulse_id: str) -> CharacterOutreachImpulse | None:
        with self._lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                row = conn.execute(
                    """
                    SELECT * FROM world_v2_character_outreach_impulses
                    WHERE world_id = ? AND impulse_id = ?
                    """,
                    (self._world_id, impulse_id),
                ).fetchone()
                return self._row_to_model(row) if row is not None else None

    def get_by_source_event(
        self, source_event_ref: str
    ) -> CharacterOutreachImpulse | None:
        with self._lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                row = conn.execute(
                    """
                    SELECT * FROM world_v2_character_outreach_impulses
                    WHERE world_id = ? AND source_event_ref = ?
                    """,
                    (self._world_id, source_event_ref),
                ).fetchone()
                return self._row_to_model(row) if row is not None else None

    def mark_consumed(
        self,
        *,
        impulse_id: str,
        consumed_by_consideration_id: str,
        consumed_at: datetime,
    ) -> bool:
        if not consumed_by_consideration_id or not consumed_by_consideration_id.strip():
            raise ValueError("consumed_by_consideration_id is required")
        consumed_utc = _ensure_aware_utc(consumed_at)
        with self._lock, self._database_write_lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                cursor = conn.execute(
                    """
                    UPDATE world_v2_character_outreach_impulses
                    SET consumed_at = ?, consumed_by_consideration_id = ?
                    WHERE world_id = ? AND impulse_id = ? AND consumed_at IS NULL
                    """,
                    (
                        consumed_utc.isoformat(),
                        consumed_by_consideration_id,
                        self._world_id,
                        impulse_id,
                    ),
                )
                return cursor.rowcount == 1


_MEMORY_STORES: WeakKeyDictionary[object, InMemoryCharacterOutreachImpulseStore] = (
    WeakKeyDictionary()
)
_SQLITE_STORES: WeakKeyDictionary[object, SQLiteCharacterOutreachImpulseStore] = (
    WeakKeyDictionary()
)
_STORE_FACTORY_LOCK = RLock()


def outreach_impulse_store_for_ledger(
    ledger: object,
) -> CharacterOutreachImpulseStore:
    world_id = str(getattr(ledger, "world_id"))
    path = getattr(ledger, "_database_path", None)
    with _STORE_FACTORY_LOCK:
        if path is not None:
            existing_sql = _SQLITE_STORES.get(ledger)
            if existing_sql is not None:
                return existing_sql
            store = SQLiteCharacterOutreachImpulseStore(path=path, world_id=world_id)
            try:
                _SQLITE_STORES[ledger] = store
            except TypeError:
                pass
            return store
        existing_mem = _MEMORY_STORES.get(ledger)
        if existing_mem is None:
            existing_mem = InMemoryCharacterOutreachImpulseStore(world_id=world_id)
            try:
                _MEMORY_STORES[ledger] = existing_mem
            except TypeError:
                pass
        return existing_mem


__all__ = [
    "AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX",
    "AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON",
    "AUTHORED_OUTREACH_PURPOSES",
    "AUTHORED_OUTREACH_SOURCE_EVENT_TYPES",
    "CharacterOutreachImpulse",
    "CharacterOutreachImpulseStore",
    "DEFAULT_OUTREACH_IMPULSE_TTL_SECONDS",
    "InMemoryCharacterOutreachImpulseStore",
    "OutreachImpulsePurpose",
    "SQLiteCharacterOutreachImpulseStore",
    "authored_outreach_consideration_id",
    "authored_outreach_impulse_id",
    "outreach_impulse_store_for_ledger",
]
