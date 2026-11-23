"""Lightweight sidecar store for character-initiated named-NPC outreach (`world_v2/npc_outreach_store.py`).

Bridges a character's explicit desire to reach out to an active named NPC (from inbound chat
or solitary world-stimulus appraisal) directly into the existing single-shot `NpcEcologyRuntime`
event machine — ZERO per-NPC chat inbox state machines, ZERO new ledger event types, 100%
cold-replay safe.
"""
from __future__ import annotations

from collections.abc import Iterable
from contextlib import closing
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
from threading import RLock
from typing import Literal, Protocol
from weakref import WeakKeyDictionary

from pydantic import Field

from .schema_core import FrozenModel
from .sqlite_coordination import configure_shared_sqlite_connection, sqlite_write_lock

NpcOutreachSourcePurpose = Literal[
    "inbound_turn",
    "world_stimulus_appraisal",
]

DEFAULT_NPC_OUTREACH_TTL_SECONDS = 86_400  # 24 hours

_NPC_OUTREACH_SCHEMA = """
CREATE TABLE IF NOT EXISTS world_v2_npc_outreach_requests (
    request_id TEXT PRIMARY KEY,
    world_id TEXT NOT NULL,
    actor_ref TEXT NOT NULL,
    target_npc_ref TEXT NOT NULL,
    intent_text TEXT NOT NULL,
    source_purpose TEXT NOT NULL,
    source_event_ref TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    consumed_at TEXT,
    outcome_status TEXT,
    UNIQUE (world_id, source_event_ref, target_npc_ref)
);
CREATE INDEX IF NOT EXISTS world_v2_npc_outreach_requests_pending
ON world_v2_npc_outreach_requests (
    world_id, consumed_at, expires_at, created_at
);
"""


def _ensure_aware_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("npc outreach timestamps must be timezone-aware")
    return value.astimezone(UTC)


def _parse_iso_utc(raw: str) -> datetime:
    return datetime.fromisoformat(raw.replace("Z", "+00:00")).astimezone(UTC)


def npc_outreach_request_id(
    *, world_id: str, source_event_ref: str, target_npc_ref: str
) -> str:
    digest = hashlib.sha256(
        json.dumps(
            {
                "world_id": world_id,
                "source_event_ref": source_event_ref,
                "target_npc_ref": target_npc_ref,
            },
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()[:24]
    return f"npc-outreach:{digest}"


class CharacterNpcOutreachRequest(FrozenModel):
    request_id: str = Field(min_length=1, max_length=128)
    world_id: str = Field(min_length=1, max_length=256)
    actor_ref: str = Field(min_length=1, max_length=256)
    target_npc_ref: str = Field(pattern=r"^npc:[A-Za-z0-9._:-]+$", max_length=256)
    intent_text: str = Field(min_length=1, max_length=240)
    source_purpose: NpcOutreachSourcePurpose
    source_event_ref: str = Field(min_length=1, max_length=256)
    created_at: datetime
    expires_at: datetime
    consumed_at: datetime | None = None
    outcome_status: str | None = None


class CharacterNpcOutreachStore(Protocol):
    def record(
        self,
        *,
        actor_ref: str,
        target_npc_ref: str,
        intent_text: str,
        source_purpose: NpcOutreachSourcePurpose,
        source_event_ref: str,
        created_at: datetime,
        ttl_seconds: int = DEFAULT_NPC_OUTREACH_TTL_SECONDS,
    ) -> CharacterNpcOutreachRequest: ...

    def next_pending(
        self,
        *,
        as_of: datetime,
        available_npc_refs: Iterable[str],
    ) -> CharacterNpcOutreachRequest | None: ...

    def mark_consumed(
        self,
        *,
        request_id: str,
        outcome_status: str,
        consumed_at: datetime,
    ) -> bool: ...


def _validate_record_args(
    *,
    world_id: str,
    actor_ref: str,
    target_npc_ref: str,
    intent_text: str,
    source_purpose: NpcOutreachSourcePurpose,
    source_event_ref: str,
    created_at: datetime,
    ttl_seconds: int,
) -> CharacterNpcOutreachRequest:
    clean_npc = target_npc_ref.strip()
    if not clean_npc.startswith("npc:"):
        raise ValueError("target_npc_ref must start with 'npc:'")
    clean_intent = " ".join(intent_text.split()).strip()[:240]
    if not clean_intent:
        raise ValueError("intent_text must be non-empty")
    created_utc = _ensure_aware_utc(created_at)
    ttl = max(300, min(604_800, int(ttl_seconds)))
    return CharacterNpcOutreachRequest(
        request_id=npc_outreach_request_id(
            world_id=world_id,
            source_event_ref=source_event_ref,
            target_npc_ref=clean_npc,
        ),
        world_id=world_id,
        actor_ref=actor_ref,
        target_npc_ref=clean_npc,
        intent_text=clean_intent,
        source_purpose=source_purpose,
        source_event_ref=source_event_ref,
        created_at=created_utc,
        expires_at=created_utc + timedelta(seconds=ttl),
    )


class InMemoryCharacterNpcOutreachStore:
    def __init__(self, *, world_id: str) -> None:
        self._world_id = world_id
        self._lock = RLock()
        self._items: dict[str, CharacterNpcOutreachRequest] = {}

    def record(
        self,
        *,
        actor_ref: str,
        target_npc_ref: str,
        intent_text: str,
        source_purpose: NpcOutreachSourcePurpose,
        source_event_ref: str,
        created_at: datetime,
        ttl_seconds: int = DEFAULT_NPC_OUTREACH_TTL_SECONDS,
    ) -> CharacterNpcOutreachRequest:
        item = _validate_record_args(
            world_id=self._world_id,
            actor_ref=actor_ref,
            target_npc_ref=target_npc_ref,
            intent_text=intent_text,
            source_purpose=source_purpose,
            source_event_ref=source_event_ref,
            created_at=created_at,
            ttl_seconds=ttl_seconds,
        )
        with self._lock:
            existing = self._items.get(item.request_id)
            if existing is not None:
                return existing
            self._items[item.request_id] = item
            return item

    def next_pending(
        self,
        *,
        as_of: datetime,
        available_npc_refs: Iterable[str],
    ) -> CharacterNpcOutreachRequest | None:
        as_of_utc = _ensure_aware_utc(as_of)
        allowed = frozenset(ref for ref in available_npc_refs if isinstance(ref, str) and ref)
        if not allowed:
            return None
        with self._lock:
            candidates = [
                item
                for item in self._items.values()
                if item.consumed_at is None
                and item.target_npc_ref in allowed
                and item.expires_at > as_of_utc
            ]
            if not candidates:
                return None
            candidates.sort(key=lambda item: (item.created_at, item.request_id))
            return candidates[0]

    def mark_consumed(
        self,
        *,
        request_id: str,
        outcome_status: str,
        consumed_at: datetime,
    ) -> bool:
        consumed_utc = _ensure_aware_utc(consumed_at)
        with self._lock:
            existing = self._items.get(request_id)
            if existing is None or existing.consumed_at is not None:
                return False
            self._items[request_id] = existing.model_copy(
                update={
                    "consumed_at": consumed_utc,
                    "outcome_status": outcome_status[:64],
                }
            )
            return True


class SQLiteCharacterNpcOutreachStore:
    def __init__(self, *, path: str | Path, world_id: str) -> None:
        self._path = Path(path)
        self._world_id = world_id
        self._lock = RLock()
        self._database_write_lock = sqlite_write_lock(self._path)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._path, timeout=30.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, self._database_write_lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                conn.executescript(_NPC_OUTREACH_SCHEMA)

    @staticmethod
    def _row_to_model(row: sqlite3.Row) -> CharacterNpcOutreachRequest:
        return CharacterNpcOutreachRequest(
            request_id=str(row["request_id"]),
            world_id=str(row["world_id"]),
            actor_ref=str(row["actor_ref"]),
            target_npc_ref=str(row["target_npc_ref"]),
            intent_text=str(row["intent_text"]),
            source_purpose=row["source_purpose"],
            source_event_ref=str(row["source_event_ref"]),
            created_at=_parse_iso_utc(str(row["created_at"])),
            expires_at=_parse_iso_utc(str(row["expires_at"])),
            consumed_at=(
                _parse_iso_utc(str(row["consumed_at"]))
                if row["consumed_at"] is not None
                else None
            ),
            outcome_status=(
                str(row["outcome_status"]) if row["outcome_status"] is not None else None
            ),
        )

    def record(
        self,
        *,
        actor_ref: str,
        target_npc_ref: str,
        intent_text: str,
        source_purpose: NpcOutreachSourcePurpose,
        source_event_ref: str,
        created_at: datetime,
        ttl_seconds: int = DEFAULT_NPC_OUTREACH_TTL_SECONDS,
    ) -> CharacterNpcOutreachRequest:
        item = _validate_record_args(
            world_id=self._world_id,
            actor_ref=actor_ref,
            target_npc_ref=target_npc_ref,
            intent_text=intent_text,
            source_purpose=source_purpose,
            source_event_ref=source_event_ref,
            created_at=created_at,
            ttl_seconds=ttl_seconds,
        )
        with self._lock, self._database_write_lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                conn.execute(
                    """
                    INSERT OR IGNORE INTO world_v2_npc_outreach_requests (
                        request_id, world_id, actor_ref, target_npc_ref, intent_text,
                        source_purpose, source_event_ref, created_at, expires_at,
                        consumed_at, outcome_status
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, NULL)
                    """,
                    (
                        item.request_id,
                        item.world_id,
                        item.actor_ref,
                        item.target_npc_ref,
                        item.intent_text,
                        item.source_purpose,
                        item.source_event_ref,
                        item.created_at.isoformat(),
                        item.expires_at.isoformat(),
                    ),
                )
                row = conn.execute(
                    """
                    SELECT * FROM world_v2_npc_outreach_requests
                    WHERE world_id = ? AND request_id = ?
                    """,
                    (self._world_id, item.request_id),
                ).fetchone()
                return self._row_to_model(row) if row is not None else item

    def next_pending(
        self,
        *,
        as_of: datetime,
        available_npc_refs: Iterable[str],
    ) -> CharacterNpcOutreachRequest | None:
        as_of_utc = _ensure_aware_utc(as_of)
        allowed = sorted({ref for ref in available_npc_refs if isinstance(ref, str) and ref})
        if not allowed:
            return None
        placeholders = ",".join("?" for _ in allowed)
        with self._lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                row = conn.execute(
                    f"""
                    SELECT * FROM world_v2_npc_outreach_requests
                    WHERE world_id = ?
                      AND consumed_at IS NULL
                      AND expires_at > ?
                      AND target_npc_ref IN ({placeholders})
                    ORDER BY created_at ASC, request_id ASC
                    LIMIT 1
                    """,
                    (self._world_id, as_of_utc.isoformat(), *allowed),
                ).fetchone()
                return self._row_to_model(row) if row is not None else None

    def mark_consumed(
        self,
        *,
        request_id: str,
        outcome_status: str,
        consumed_at: datetime,
    ) -> bool:
        consumed_utc = _ensure_aware_utc(consumed_at)
        with self._lock, self._database_write_lock:
            with closing(self._connect()) as conn:
                configure_shared_sqlite_connection(conn)
                cursor = conn.execute(
                    """
                    UPDATE world_v2_npc_outreach_requests
                    SET consumed_at = ?, outcome_status = ?
                    WHERE world_id = ? AND request_id = ? AND consumed_at IS NULL
                    """,
                    (
                        consumed_utc.isoformat(),
                        outcome_status[:64],
                        self._world_id,
                        request_id,
                    ),
                )
                return cursor.rowcount == 1


_MEMORY_STORES: WeakKeyDictionary[object, InMemoryCharacterNpcOutreachStore] = WeakKeyDictionary()
_SQLITE_STORES: WeakKeyDictionary[object, SQLiteCharacterNpcOutreachStore] = WeakKeyDictionary()
_STORE_FACTORY_LOCK = RLock()


def npc_outreach_store_for_ledger(ledger: object) -> CharacterNpcOutreachStore:
    world_id = str(getattr(ledger, "world_id"))
    path = getattr(ledger, "_database_path", None)
    with _STORE_FACTORY_LOCK:
        if path is not None:
            existing_sql = _SQLITE_STORES.get(ledger)
            if existing_sql is not None:
                return existing_sql
            store = SQLiteCharacterNpcOutreachStore(path=path, world_id=world_id)
            try:
                _SQLITE_STORES[ledger] = store
            except TypeError:
                pass
            return store
        existing_mem = _MEMORY_STORES.get(ledger)
        if existing_mem is None:
            existing_mem = InMemoryCharacterNpcOutreachStore(world_id=world_id)
            try:
                _MEMORY_STORES[ledger] = existing_mem
            except TypeError:
                pass
        return existing_mem


# Bounded in-process handoff stash (same pattern as authored outreach urge stash)
_PENDING_NPC_OUTREACH: dict[str, tuple[str, str]] = {}
_PENDING_NPC_OUTREACH_LOCK = RLock()
_MAX_PENDING_STASH = 256


def stash_pending_npc_outreach(key: str, *, target_npc_ref: str, intent_text: str) -> None:
    clean_key = (key or "").strip()
    clean_npc = (target_npc_ref or "").strip()
    clean_intent = " ".join((intent_text or "").split()).strip()[:240]
    if not clean_key or not clean_npc.startswith("npc:") or not clean_intent:
        return
    with _PENDING_NPC_OUTREACH_LOCK:
        if len(_PENDING_NPC_OUTREACH) >= _MAX_PENDING_STASH:
            oldest = next(iter(_PENDING_NPC_OUTREACH))
            _PENDING_NPC_OUTREACH.pop(oldest, None)
        _PENDING_NPC_OUTREACH[clean_key] = (clean_npc, clean_intent)


def pop_pending_npc_outreach(key: str) -> tuple[str, str] | None:
    clean_key = (key or "").strip()
    if not clean_key:
        return None
    with _PENDING_NPC_OUTREACH_LOCK:
        return _PENDING_NPC_OUTREACH.pop(clean_key, None)


__all__ = [
    "CharacterNpcOutreachRequest",
    "CharacterNpcOutreachStore",
    "DEFAULT_NPC_OUTREACH_TTL_SECONDS",
    "InMemoryCharacterNpcOutreachStore",
    "NpcOutreachSourcePurpose",
    "SQLiteCharacterNpcOutreachStore",
    "npc_outreach_request_id",
    "npc_outreach_store_for_ledger",
    "pop_pending_npc_outreach",
    "stash_pending_npc_outreach",
]
