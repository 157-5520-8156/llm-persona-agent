"""Mind v3 — Lightweight 8-Table SQLite WAL Persistence Store.

Zero Merkle MMR trees, zero CAS proposal leases, zero 58KB affect events,
zero 396MB head_state_items leaks. Target steady growth < 5 MB/month.
"""
from __future__ import annotations

from datetime import datetime, timedelta
import json
from pathlib import Path
import sqlite3
import threading
from typing import Any

from .clock import Clock, resolve_clock
from .models import (
    SHANGHAI_TZ,
    CallTelemetry,
    ChatMessage,
    EpisodicMemory,
    LivingNotebook,
    NPCProfile,
    ScheduledWake,
    WorldEvent,
    to_shanghai,
)

_SCHEMA_SQL = """
PRAGMA journal_mode=WAL;
PRAGMA synchronous=NORMAL;
PRAGMA busy_timeout=5000;

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    speaker TEXT NOT NULL,
    text TEXT NOT NULL,
    at TEXT NOT NULL,
    modality TEXT NOT NULL DEFAULT 'text',
    platform_msg_id TEXT NOT NULL DEFAULT '',
    recalled INTEGER NOT NULL DEFAULT 0,
    seen_before_recall INTEGER NOT NULL DEFAULT 1,
    attachments_json TEXT NOT NULL DEFAULT '[]',
    reply_to_msg_id TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_messages_at ON messages(at);
CREATE INDEX IF NOT EXISTS idx_messages_platform_id ON messages(platform_msg_id);

CREATE TABLE IF NOT EXISTS world_events (
    event_id TEXT PRIMARY KEY,
    occurred_at TEXT NOT NULL,
    causal_weight TEXT NOT NULL DEFAULT 'ambient',
    summary TEXT NOT NULL,
    unknown_boundary TEXT NOT NULL DEFAULT '',
    involved_npcs_json TEXT NOT NULL DEFAULT '[]',
    shared_with_user INTEGER NOT NULL DEFAULT 0,
    irreversible INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_world_events_at ON world_events(occurred_at);

CREATE TABLE IF NOT EXISTS episodic_memories (
    mem_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    text TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    known_by_json TEXT NOT NULL DEFAULT '["self"]',
    embedding_json TEXT,
    prospective_at TEXT,
    superseded_by TEXT
);
CREATE INDEX IF NOT EXISTS idx_memories_at ON episodic_memories(occurred_at);
CREATE INDEX IF NOT EXISTS idx_memories_prospective ON episodic_memories(prospective_at);

CREATE TABLE IF NOT EXISTS npcs (
    npc_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    relation TEXT NOT NULL,
    recent_state TEXT NOT NULL,
    open_notes_json TEXT NOT NULL DEFAULT '[]',
    last_updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS living_notebook (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    updated_at TEXT NOT NULL,
    notebook_json TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS scheduled_wakes (
    wake_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    due_at TEXT NOT NULL,
    note TEXT NOT NULL DEFAULT '',
    messages_json TEXT NOT NULL DEFAULT '[]',
    created_after_msg_id INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'pending'
);
CREATE INDEX IF NOT EXISTS idx_wakes_status_due ON scheduled_wakes(status, due_at);

CREATE TABLE IF NOT EXISTS media_assets (
    asset_id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    file_path TEXT NOT NULL DEFAULT '',
    caption TEXT NOT NULL DEFAULT '',
    metadata_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS model_usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    recorded_at TEXT NOT NULL,
    provider TEXT NOT NULL,
    model TEXT NOT NULL,
    purpose TEXT NOT NULL,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    cache_hit_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost_cny REAL NOT NULL DEFAULT 0.0,
    error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_usage_recorded_at ON model_usage(recorded_at);

CREATE TABLE IF NOT EXISTS kv_state (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


class MindV3Store:
    """Thread-safe SQLite WAL store for Mind v3."""

    def __init__(self, db_path: Path | str, *, clock: Clock | None = None) -> None:
        self.db_path = Path(db_path)
        self._clock: Clock = resolve_clock(clock)
        if str(db_path) != ":memory:":
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(
            str(db_path),
            check_same_thread=False,
            isolation_level=None,
        )
        self._conn.row_factory = sqlite3.Row
        with self._lock:
            self._conn.executescript(_SCHEMA_SQL)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # -------------------- Messages --------------------
    def add_message(self, msg: ChatMessage) -> int:
        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO messages (
                    speaker, text, at, modality, platform_msg_id,
                    recalled, seen_before_recall, attachments_json, reply_to_msg_id
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    msg.speaker,
                    msg.text,
                    msg.at.astimezone(SHANGHAI_TZ).isoformat(),
                    msg.modality,
                    msg.platform_msg_id,
                    1 if msg.recalled else 0,
                    1 if msg.seen_before_recall else 0,
                    json.dumps(msg.attachments, ensure_ascii=False),
                    msg.reply_to_msg_id,
                ),
            )
            msg_id = int(cur.lastrowid or 0)
            msg.id = msg_id
            return msg_id

    def recent_messages(self, limit: int = 30) -> list[ChatMessage]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        out = [self._row_to_msg(r) for r in reversed(rows)]
        return out

    def recent_own_messages(self, limit: int = 8) -> list[ChatMessage]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE speaker='self' ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_msg(r) for r in reversed(rows)]

    def messages_since(
        self,
        since: datetime,
        *,
        until: datetime | None = None,
        limit: int = 300,
    ) -> list[ChatMessage]:
        """Fetch chronological messages within a time window for multi-week rhythm observation."""
        since_iso = since.astimezone(SHANGHAI_TZ).isoformat()
        with self._lock:
            if until is not None:
                until_iso = until.astimezone(SHANGHAI_TZ).isoformat()
                rows = self._conn.execute(
                    "SELECT * FROM messages WHERE at >= ? AND at <= ? ORDER BY at DESC, id DESC LIMIT ?",
                    (since_iso, until_iso, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM messages WHERE at >= ? ORDER BY at DESC, id DESC LIMIT ?",
                    (since_iso, limit),
                ).fetchall()
        return [self._row_to_msg(r) for r in reversed(rows)]

    def messages_by_ids(self, msg_ids: set[int] | list[int] | tuple[int, ...]) -> list[ChatMessage]:
        """Fetch exact messages by SQLite row id in chronological order (no tail-window truncation)."""
        ids = sorted({int(i) for i in msg_ids if i is not None})
        if not ids:
            return []
        placeholders = ",".join("?" for _ in ids)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM messages WHERE id IN ({placeholders}) ORDER BY at ASC, id ASC",
                ids,
            ).fetchall()
        return [self._row_to_msg(r) for r in rows]

    def messages_from_id(self, min_id: int, *, limit: int = 48) -> list[ChatMessage]:
        """Fetch messages with id >= min_id in chronological order for append-only KV-cached history."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM messages WHERE id >= ? ORDER BY id ASC LIMIT ?",
                (max(0, int(min_id)), max(1, int(limit))),
            ).fetchall()
        return [self._row_to_msg(r) for r in rows]

    def latest_message_id(self) -> int:
        with self._lock:
            r = self._conn.execute("SELECT MAX(id) FROM messages").fetchone()
            return int(r[0] or 0) if r else 0

    def earliest_message_at(self) -> datetime | None:
        with self._lock:
            r = self._conn.execute("SELECT MIN(at) FROM messages").fetchone()
            if not r or not r[0]:
                return None
            return to_shanghai(r[0])

    def latest_message_at(self) -> datetime | None:
        with self._lock:
            r = self._conn.execute("SELECT MAX(at) FROM messages").fetchone()
            if not r or not r[0]:
                return None
            return to_shanghai(r[0])

    def has_user_message(self) -> bool:
        """Return True if the counterpart has sent at least one message in this conversation."""
        with self._lock:
            r = self._conn.execute(
                "SELECT 1 FROM messages WHERE speaker='user' LIMIT 1"
            ).fetchone()
            return r is not None

    def message_exists_by_platform_id(self, platform_msg_id: str) -> bool:
        if not platform_msg_id:
            return False
        with self._lock:
            r = self._conn.execute(
                "SELECT 1 FROM messages WHERE platform_msg_id=? LIMIT 1",
                (platform_msg_id,),
            ).fetchone()
            return r is not None

    def mark_message_recalled(
        self, platform_msg_id: str, *, seen_before_recall: bool = True
    ) -> bool:
        if not platform_msg_id:
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE messages SET recalled=1, seen_before_recall=? WHERE platform_msg_id=?",
                (1 if seen_before_recall else 0, platform_msg_id),
            )
            return cur.rowcount > 0

    def update_message_text(self, msg_id: int, text: str) -> bool:
        if not msg_id:
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE messages SET text=? WHERE id=?",
                (text, int(msg_id)),
            )
            return cur.rowcount > 0

    def _row_to_msg(self, r: sqlite3.Row) -> ChatMessage:
        return ChatMessage(
            id=int(r["id"]),
            speaker=str(r["speaker"]),
            text=str(r["text"]),
            at=to_shanghai(r["at"]) or self._clock.now(),
            modality=str(r["modality"]),
            platform_msg_id=str(r["platform_msg_id"]),
            recalled=bool(r["recalled"]),
            seen_before_recall=bool(r["seen_before_recall"]),
            attachments=json.loads(r["attachments_json"] or "[]"),
            reply_to_msg_id=str(r["reply_to_msg_id"]),
        )

    # -------------------- World Events --------------------
    def add_world_event(self, ev: WorldEvent) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO world_events (
                    event_id, occurred_at, causal_weight, summary, unknown_boundary,
                    involved_npcs_json, shared_with_user, irreversible
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ev.event_id,
                    ev.occurred_at.astimezone(SHANGHAI_TZ).isoformat(),
                    ev.causal_weight,
                    ev.summary,
                    ev.unknown_boundary,
                    json.dumps(list(ev.involved_npcs), ensure_ascii=False),
                    1 if ev.shared_with_user else 0,
                    1 if ev.irreversible else 0,
                ),
            )

    def recent_world_events(self, limit: int = 12, *, since: datetime | None = None) -> list[WorldEvent]:
        with self._lock:
            if since is not None:
                rows = self._conn.execute(
                    "SELECT * FROM world_events WHERE occurred_at >= ? ORDER BY occurred_at DESC LIMIT ?",
                    (since.astimezone(SHANGHAI_TZ).isoformat(), limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM world_events ORDER BY occurred_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [
            WorldEvent(
                event_id=str(r["event_id"]),
                occurred_at=to_shanghai(r["occurred_at"]) or self._clock.now(),
                causal_weight=str(r["causal_weight"]),
                summary=str(r["summary"]),
                unknown_boundary=str(r["unknown_boundary"]),
                involved_npcs=tuple(json.loads(r["involved_npcs_json"] or "[]")),
                shared_with_user=bool(r["shared_with_user"]),
                irreversible=bool(r["irreversible"]),
            )
            for r in reversed(rows)
        ]

    def earliest_world_event_at(self) -> datetime | None:
        """Earliest recorded world event timestamp (for accurate solo-life span calculation)."""
        with self._lock:
            row = self._conn.execute(
                "SELECT MIN(occurred_at) AS earliest_at FROM world_events"
            ).fetchone()
        if not row or not row["earliest_at"]:
            return None
        return to_shanghai(row["earliest_at"])

    def recent_world_events_by_weight(
        self,
        *,
        causal_weight: str,
        since: datetime | None = None,
        limit: int = 30,
    ) -> list[WorldEvent]:
        """Fetch world events filtered by causal_weight so high-frequency ambient ticks never evict causal arcs."""
        with self._lock:
            if since is not None:
                rows = self._conn.execute(
                    "SELECT * FROM world_events WHERE causal_weight=? AND occurred_at >= ? "
                    "ORDER BY occurred_at DESC LIMIT ?",
                    (causal_weight, since.astimezone(SHANGHAI_TZ).isoformat(), limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM world_events WHERE causal_weight=? ORDER BY occurred_at DESC LIMIT ?",
                    (causal_weight, limit),
                ).fetchall()
        return [
            WorldEvent(
                event_id=str(r["event_id"]),
                occurred_at=to_shanghai(r["occurred_at"]) or self._clock.now(),
                causal_weight=str(r["causal_weight"]),
                summary=str(r["summary"]),
                unknown_boundary=str(r["unknown_boundary"]),
                involved_npcs=tuple(json.loads(r["involved_npcs_json"] or "[]")),
                shared_with_user=bool(r["shared_with_user"]),
                irreversible=bool(r["irreversible"]),
            )
            for r in reversed(rows)
        ]

    def mark_world_event_shared(self, event_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE world_events SET shared_with_user=1 WHERE event_id=?",
                (event_id,),
            )

    def open_causal_events(
        self,
        limit: int = 4,
        *,
        since: datetime | None = None,
    ) -> list[WorldEvent]:
        """Unresolved causal life arcs that must NEVER be evicted by ambient dorm noise."""
        with self._lock:
            if since is not None:
                since_cst = to_shanghai(since) or since
                rows = self._conn.execute(
                    "SELECT * FROM world_events WHERE causal_weight='causal' AND TRIM(unknown_boundary) != '' "
                    "AND occurred_at >= ? ORDER BY occurred_at DESC LIMIT ?",
                    (since_cst.isoformat(), limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM world_events WHERE causal_weight='causal' AND TRIM(unknown_boundary) != '' "
                    "ORDER BY occurred_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [
            WorldEvent(
                event_id=str(r["event_id"]),
                occurred_at=to_shanghai(r["occurred_at"]) or self._clock.now(),
                causal_weight=str(r["causal_weight"]),
                summary=str(r["summary"]),
                unknown_boundary=str(r["unknown_boundary"]),
                involved_npcs=tuple(json.loads(r["involved_npcs_json"] or "[]")),
                shared_with_user=bool(r["shared_with_user"]),
                irreversible=bool(r["irreversible"]),
            )
            for r in reversed(rows)
        ]

    def resolve_world_event_boundary(self, event_id: str) -> bool:
        clean = str(event_id or "").strip()
        if not clean:
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE world_events SET unknown_boundary='' WHERE event_id=?",
                (clean,),
            )
            return cur.rowcount > 0

    # -------------------- Episodic Memories --------------------
    def add_memory(self, mem: EpisodicMemory) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO episodic_memories (
                    mem_id, kind, text, occurred_at, known_by_json,
                    embedding_json, prospective_at, superseded_by
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    mem.mem_id,
                    mem.kind,
                    mem.text,
                    mem.occurred_at.astimezone(SHANGHAI_TZ).isoformat(),
                    json.dumps(sorted(mem.known_by), ensure_ascii=False),
                    json.dumps(mem.embedding) if mem.embedding is not None else None,
                    mem.prospective_at.astimezone(SHANGHAI_TZ).isoformat()
                    if mem.prospective_at is not None
                    else None,
                    mem.superseded_by,
                ),
            )

    def all_active_memories(self, limit: int = 500) -> list[EpisodicMemory]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM episodic_memories WHERE superseded_by IS NULL ORDER BY occurred_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [self._row_to_mem(r) for r in reversed(rows)]

    def all_active_memories_by_kind(
        self,
        kinds: tuple[str, ...] | list[str] | set[str],
        *,
        limit: int = 400,
    ) -> list[EpisodicMemory]:
        """Query active memories strictly within selected `kind`s so long-term repertoire/chapters never starve."""
        clean_kinds = [str(k).strip() for k in kinds if str(k).strip()]
        if not clean_kinds:
            return []
        placeholders = ",".join("?" for _ in clean_kinds)
        with self._lock:
            rows = self._conn.execute(
                f"SELECT * FROM episodic_memories WHERE superseded_by IS NULL AND kind IN ({placeholders}) "
                "ORDER BY occurred_at DESC LIMIT ?",
                (*clean_kinds, limit),
            ).fetchall()
        return [self._row_to_mem(r) for r in reversed(rows)]

    def recent_memories(self, *, since: datetime, limit: int = 20) -> list[EpisodicMemory]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM episodic_memories WHERE superseded_by IS NULL AND occurred_at >= ? "
                "ORDER BY occurred_at DESC LIMIT ?",
                (since.astimezone(SHANGHAI_TZ).isoformat(), limit),
            ).fetchall()
        return [self._row_to_mem(r) for r in reversed(rows)]

    def prospective_memories(
        self,
        *,
        window_start: datetime | None = None,
        window_end: datetime | None = None,
    ) -> list[EpisodicMemory]:
        clauses = ["superseded_by IS NULL", "prospective_at IS NOT NULL"]
        params: list[Any] = []
        ws = to_shanghai(window_start) if window_start is not None else None
        we = to_shanghai(window_end) if window_end is not None else None
        if ws is not None and we is not None:
            clauses.append("prospective_at BETWEEN ? AND ?")
            params.extend([ws.isoformat(), we.isoformat()])
        elif ws is not None:
            clauses.append("prospective_at >= ?")
            params.append(ws.isoformat())
        elif we is not None:
            clauses.append("prospective_at <= ?")
            params.append(we.isoformat())
        sql = (
            "SELECT * FROM episodic_memories WHERE "
            + " AND ".join(clauses)
            + " ORDER BY prospective_at ASC"
        )
        with self._lock:
            rows = self._conn.execute(sql, params).fetchall()
        return [self._row_to_mem(r) for r in rows]

    def clear_prospective_at(self, mem_id: str) -> bool:
        """Clear `prospective_at` once a scheduled event completes early while keeping the memory text intact."""
        clean_id = str(mem_id or "").strip()
        if not clean_id:
            return False
        with self._lock:
            cur = self._conn.execute(
                "UPDATE episodic_memories SET prospective_at=NULL WHERE mem_id=? AND prospective_at IS NOT NULL",
                (clean_id,),
            )
            return cur.rowcount > 0

    def supersede_memory(self, old_mem_id: str, new_mem_id: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE episodic_memories SET superseded_by=? WHERE mem_id=?",
                (new_mem_id, old_mem_id),
            )

    def touch_memory_timestamp(self, mem_id: str, at: datetime) -> bool:
        """Refresh `occurred_at` on an active memory when reconsolidated without duplicating rows."""
        clean_id = str(mem_id or "").strip()
        if not clean_id:
            return False
        ts = (to_shanghai(at) or self._clock.now()).isoformat()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE episodic_memories SET occurred_at=? WHERE mem_id=? AND superseded_by IS NULL",
                (ts, clean_id),
            )
            return cur.rowcount > 0

    def mark_memory_known_by_user(self, mem_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT known_by_json FROM episodic_memories WHERE mem_id=?",
                (mem_id,),
            ).fetchone()
            if not row:
                return False
            known = set(json.loads(row["known_by_json"] or '["self"]'))
            if "user" in known:
                return False
            known.add("user")
            self._conn.execute(
                "UPDATE episodic_memories SET known_by_json=? WHERE mem_id=?",
                (json.dumps(sorted(known), ensure_ascii=False), mem_id),
            )
            return True

    def _row_to_mem(self, r: sqlite3.Row) -> EpisodicMemory:
        emb_raw = r["embedding_json"]
        emb = json.loads(emb_raw) if emb_raw else None
        return EpisodicMemory(
            mem_id=str(r["mem_id"]),
            kind=str(r["kind"]),
            text=str(r["text"]),
            occurred_at=to_shanghai(r["occurred_at"]) or self._clock.now(),
            known_by=set(json.loads(r["known_by_json"] or '["self"]')),
            embedding=emb if isinstance(emb, list) else None,
            prospective_at=to_shanghai(r["prospective_at"]),
            superseded_by=r["superseded_by"],
        )

    # -------------------- NPCs --------------------
    def upsert_npc(self, npc: NPCProfile) -> None:
        ts = (npc.last_updated_at or self._clock.now()).astimezone(SHANGHAI_TZ).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO npcs (
                    npc_id, name, relation, recent_state, open_notes_json, last_updated_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    npc.npc_id,
                    npc.name,
                    npc.relation,
                    npc.recent_state,
                    json.dumps(npc.open_notes[-8:], ensure_ascii=False),
                    ts,
                ),
            )

    def all_npcs(self) -> list[NPCProfile]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM npcs ORDER BY npc_id ASC").fetchall()
        return [
            NPCProfile(
                npc_id=str(r["npc_id"]),
                name=str(r["name"]),
                relation=str(r["relation"]),
                recent_state=str(r["recent_state"]),
                open_notes=list(json.loads(r["open_notes_json"] or "[]")),
                last_updated_at=to_shanghai(r["last_updated_at"]),
            )
            for r in rows
        ]

    def append_npc_note(self, npc_id_or_name: str, note: str, *, at: datetime | None = None) -> bool:
        clean = note.strip()
        if not clean:
            return False
        for npc in self.all_npcs():
            if npc.npc_id == npc_id_or_name or npc.name == npc_id_or_name:
                if clean not in npc.open_notes:
                    npc.open_notes.append(clean)
                    npc.open_notes = npc.open_notes[-8:]
                npc.last_updated_at = at or self._clock.now()
                self.upsert_npc(npc)
                return True
        return False

    # -------------------- Living Notebook --------------------
    def load_notebook(self) -> LivingNotebook:
        with self._lock:
            row = self._conn.execute(
                "SELECT notebook_json FROM living_notebook ORDER BY id DESC LIMIT 1"
            ).fetchone()
        if not row:
            return LivingNotebook()
        return LivingNotebook.from_dict(json.loads(row["notebook_json"]))

    def save_notebook(self, nb: LivingNotebook, *, at: datetime | None = None) -> None:
        ts = (at or self._clock.now()).astimezone(SHANGHAI_TZ)
        nb.updated_at = ts
        with self._lock:
            self._conn.execute(
                "INSERT INTO living_notebook (updated_at, notebook_json) VALUES (?, ?)",
                (ts.isoformat(), json.dumps(nb.to_dict(), ensure_ascii=False)),
            )
            # Keep last 200 notebook snapshots to bound storage forever
            self._conn.execute(
                "DELETE FROM living_notebook WHERE id NOT IN "
                "(SELECT id FROM living_notebook ORDER BY id DESC LIMIT 200)"
            )

    # -------------------- Scheduled Wakes (come_back / micro_followup) --------------------
    def schedule_wake(self, wake: ScheduledWake) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO scheduled_wakes (
                    wake_id, kind, due_at, note, messages_json, created_after_msg_id, status
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    wake.wake_id,
                    wake.kind,
                    wake.due_at.astimezone(SHANGHAI_TZ).isoformat(),
                    wake.note,
                    json.dumps(wake.messages, ensure_ascii=False),
                    wake.created_after_msg_id,
                    wake.status,
                ),
            )

    def due_wakes(self, now: datetime) -> list[ScheduledWake]:
        """Return pending wakes whose parsed due_at <= now (avoids ISO fractional-second string compare bugs)."""
        now_cst = (to_shanghai(now) or self._clock.now()).astimezone(SHANGHAI_TZ)
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM scheduled_wakes WHERE status='pending'"
            ).fetchall()
        due: list[ScheduledWake] = []
        for r in rows:
            dt = to_shanghai(r["due_at"])
            if dt is None:
                continue
            if dt.astimezone(SHANGHAI_TZ) <= now_cst:
                due.append(
                    ScheduledWake(
                        wake_id=str(r["wake_id"]),
                        kind=str(r["kind"]),
                        due_at=dt.astimezone(SHANGHAI_TZ),
                        note=str(r["note"]),
                        messages=list(json.loads(r["messages_json"] or "[]")),
                        created_after_msg_id=int(r["created_after_msg_id"]),
                        status=str(r["status"]),
                    )
                )
        due.sort(key=lambda w: w.due_at)
        return due

    def pending_wakes(self) -> list[ScheduledWake]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM scheduled_wakes WHERE status='pending' ORDER BY due_at ASC"
            ).fetchall()
        return [
            ScheduledWake(
                wake_id=str(r["wake_id"]),
                kind=str(r["kind"]),
                due_at=to_shanghai(r["due_at"]) or self._clock.now(),
                note=str(r["note"]),
                messages=list(json.loads(r["messages_json"] or "[]")),
                created_after_msg_id=int(r["created_after_msg_id"]),
                status=str(r["status"]),
            )
            for r in rows
        ]

    def mark_wake_status(self, wake_id: str, status: str) -> None:
        with self._lock:
            self._conn.execute(
                "UPDATE scheduled_wakes SET status=? WHERE wake_id=?",
                (status, wake_id),
            )

    def cancel_pending_micro_followups(self) -> int:
        """Deterministic cancellation of pending short ephemeral wakes on counterpart interjection."""
        with self._lock:
            cur = self._conn.execute(
                "UPDATE scheduled_wakes SET status='cancelled' "
                "WHERE status='pending' AND kind IN ('micro_followup', 'aftermath', 'short_continue')"
            )
            return int(cur.rowcount or 0)

    # -------------------- Media Assets --------------------
    def record_media_asset(
        self,
        *,
        asset_id: str,
        kind: str,
        file_path: str = "",
        caption: str = "",
        metadata: dict[str, Any] | None = None,
        at: datetime | None = None,
    ) -> None:
        ts = (at or self._clock.now()).astimezone(SHANGHAI_TZ).isoformat()
        with self._lock:
            self._conn.execute(
                """
                INSERT OR REPLACE INTO media_assets (
                    asset_id, kind, file_path, caption, metadata_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    asset_id,
                    kind,
                    file_path,
                    caption,
                    json.dumps(metadata or {}, ensure_ascii=False),
                    ts,
                ),
            )

    def recent_media_assets(
        self, limit: int = 24, *, kind: str | None = None
    ) -> list[dict[str, Any]]:
        with self._lock:
            if kind:
                rows = self._conn.execute(
                    "SELECT * FROM media_assets WHERE kind=? ORDER BY created_at DESC LIMIT ?",
                    (kind, limit),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    "SELECT * FROM media_assets ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [
            {
                "asset_id": str(r["asset_id"]),
                "kind": str(r["kind"]),
                "file_path": str(r["file_path"]),
                "caption": str(r["caption"]),
                "metadata": json.loads(r["metadata_json"] or "{}"),
                "created_at": str(r["created_at"]),
            }
            for r in rows
        ]

    def get_media_asset(self, asset_id: str) -> dict[str, Any] | None:
        if not asset_id:
            return None
        with self._lock:
            r = self._conn.execute(
                "SELECT * FROM media_assets WHERE asset_id=? LIMIT 1",
                (asset_id,),
            ).fetchone()
        if not r:
            return None
        return {
            "asset_id": str(r["asset_id"]),
            "kind": str(r["kind"]),
            "file_path": str(r["file_path"]),
            "caption": str(r["caption"]),
            "metadata": json.loads(r["metadata_json"] or "{}"),
            "created_at": str(r["created_at"]),
        }

    # -------------------- Model Usage --------------------
    def record_usage(self, tel: CallTelemetry) -> None:
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO model_usage (
                    recorded_at, provider, model, purpose, latency_ms,
                    prompt_tokens, cache_hit_tokens, completion_tokens, cost_cny, error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tel.recorded_at.astimezone(SHANGHAI_TZ).isoformat(),
                    tel.provider,
                    tel.model,
                    tel.purpose,
                    tel.latency_ms,
                    tel.prompt_tokens,
                    tel.cache_hit_tokens,
                    tel.completion_tokens,
                    tel.cost_cny,
                    tel.error,
                ),
            )

    def usage_summary(self, *, hours: float = 24.0, now: datetime | None = None) -> dict[str, Any]:
        now_cst = to_shanghai(now) or self._clock.now()
        cutoff = (now_cst - timedelta(hours=hours)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM model_usage WHERE recorded_at >= ?", (cutoff,)
            ).fetchall()
        total_calls = len(rows)
        errors = sum(1 for r in rows if str(r["error"] or "").strip())
        pt = sum(int(r["prompt_tokens"] or 0) for r in rows)
        hit = sum(int(r["cache_hit_tokens"] or 0) for r in rows)
        ct = sum(int(r["completion_tokens"] or 0) for r in rows)
        cost = sum(float(r["cost_cny"] or 0.0) for r in rows)
        lats = [int(r["latency_ms"] or 0) for r in rows if int(r["latency_ms"] or 0) > 0]
        return {
            "window_hours": hours,
            "calls": total_calls,
            "errors": errors,
            "prompt_tokens": pt,
            "cache_hit_tokens": hit,
            "cache_hit_pct": round(100.0 * hit / max(1, pt), 1) if pt else 0.0,
            "completion_tokens": ct,
            "avg_latency_ms": round(sum(lats) / len(lats), 1) if lats else 0.0,
            "cost_cny": round(cost, 4),
        }

    def usage_breakdown(
        self,
        *,
        hours: float = 168.0,
        recent_limit: int = 24,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        now_cst = to_shanghai(now) or self._clock.now()
        cutoff = (now_cst - timedelta(hours=hours)).isoformat()
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM model_usage WHERE recorded_at >= ? ORDER BY id DESC",
                (cutoff,),
            ).fetchall()
        by_model: dict[str, dict[str, Any]] = {}
        by_purpose: dict[str, dict[str, Any]] = {}
        by_day: dict[str, dict[str, Any]] = {}
        for r in rows:
            model = f"{r['provider']}/{r['model']}"
            purpose = str(r["purpose"] or "unknown")
            day = str(r["recorded_at"] or "")[:10]
            cost = float(r["cost_cny"] or 0.0)
            pt = int(r["prompt_tokens"] or 0)
            hit = int(r["cache_hit_tokens"] or 0)
            is_fg = "inbound" in purpose or "living_checkin" in purpose or "world_event" in purpose
            for bucket, key in ((by_model, model), (by_purpose, purpose)):
                entry = bucket.setdefault(key, {"calls": 0, "cost_cny": 0.0, "prompt_tokens": 0, "cache_hit_tokens": 0})
                entry["calls"] += 1
                entry["cost_cny"] += cost
                entry["prompt_tokens"] += pt
                entry["cache_hit_tokens"] += hit
            d_entry = by_day.setdefault(day, {"day": day, "calls": 0, "fg_cny": 0.0, "bg_cny": 0.0, "total_cny": 0.0})
            d_entry["calls"] += 1
            d_entry["total_cny"] += cost
            if is_fg:
                d_entry["fg_cny"] += cost
            else:
                d_entry["bg_cny"] += cost
        return {
            "window_hours": hours,
            "by_model": [
                {
                    "name": k,
                    "calls": v["calls"],
                    "cost_cny": round(v["cost_cny"], 4),
                    "cache_hit_pct": round(100.0 * v["cache_hit_tokens"] / max(1, v["prompt_tokens"]), 1)
                    if v["prompt_tokens"]
                    else 0.0,
                }
                for k, v in sorted(by_model.items(), key=lambda kv: kv[1]["cost_cny"], reverse=True)
            ],
            "by_purpose": [
                {"name": k, "calls": v["calls"], "cost_cny": round(v["cost_cny"], 4)}
                for k, v in sorted(by_purpose.items(), key=lambda kv: kv[1]["cost_cny"], reverse=True)
            ],
            "by_day": [
                {
                    "day": v["day"],
                    "calls": v["calls"],
                    "fg_cny": round(v["fg_cny"], 4),
                    "bg_cny": round(v["bg_cny"], 4),
                    "total_cny": round(v["total_cny"], 4),
                }
                for v in sorted(by_day.values(), key=lambda item: item["day"])
            ],
            "recent_calls": [
                {
                    "recorded_at": str(r["recorded_at"]),
                    "provider": str(r["provider"]),
                    "model": str(r["model"]),
                    "purpose": str(r["purpose"]),
                    "latency_ms": int(r["latency_ms"] or 0),
                    "prompt_tokens": int(r["prompt_tokens"] or 0),
                    "cache_hit_tokens": int(r["cache_hit_tokens"] or 0),
                    "cost_cny": round(float(r["cost_cny"] or 0.0), 5),
                    "error": str(r["error"] or ""),
                }
                for r in rows[:recent_limit]
            ],
        }

    # -------------------- KV State --------------------
    def save_kv(self, key: str, value: Any, *, at: datetime | None = None) -> None:
        ts = (at or self._clock.now()).astimezone(SHANGHAI_TZ).isoformat()
        with self._lock:
            self._conn.execute(
                "INSERT OR REPLACE INTO kv_state (key, value_json, updated_at) VALUES (?, ?, ?)",
                (key, json.dumps(value, ensure_ascii=False), ts),
            )

    def load_kv(self, key: str, default: Any = None) -> Any:
        with self._lock:
            row = self._conn.execute(
                "SELECT value_json FROM kv_state WHERE key=?", (key,)
            ).fetchone()
        if not row:
            return default
        try:
            return json.loads(row["value_json"])
        except Exception:
            return default

    def active_shared_copresence(self, now: datetime, *, ttl_minutes: float = 30.0) -> str:
        """Return active shared co-viewing context within TTL, expiring stale entries on read."""
        raw = self.load_kv("shared_copresence", "")
        if isinstance(raw, dict):
            text = str(raw.get("text") or "").strip()
            ts = to_shanghai(raw.get("at"))
            if not text:
                return ""
            if ts is not None and (now.astimezone(SHANGHAI_TZ) - ts).total_seconds() > ttl_minutes * 60.0:
                self.save_kv("shared_copresence", "", at=now)
                return ""
            return text
        return str(raw or "").strip()


def deferred_sensory_msg_ids(store: Any) -> set[int]:
    """Return message IDs currently sitting unread in the physical phone notification tray."""
    try:
        raw = store.load_kv("pending_sensory_inbox")
    except Exception:
        return set()
    if not isinstance(raw, list):
        return set()
    out: set[int] = set()
    for item in raw:
        if isinstance(item, dict) and item.get("id") is not None:
            try:
                out.add(int(item["id"]))
            except (TypeError, ValueError):
                continue
    return out


def latest_sleep_reset_at(store: Any) -> datetime | None:
    """Return the latest physical sleep-wake boundary across kv_state and world_meta."""
    cands: list[datetime] = []
    s1 = to_shanghai(store.load_kv("last_sleep_reset_at"))
    if s1 is not None:
        cands.append(s1)
    world_meta = store.load_kv("world_meta")
    if isinstance(world_meta, dict):
        s2 = to_shanghai(world_meta.get("last_woke_up_at"))
        if s2 is not None:
            cands.append(s2)
    return max(cands) if cands else None


def _compute_tail_slice_start(
    tail: list[ChatMessage],
    deferred_ids: set[int],
    *,
    max_read_tail: int,
    sleep_reset: datetime | None = None,
) -> int:
    """Compute a clean history slice start preserving unread bursts, deferred sensory turns, and post-sleep turns."""
    first_protected_idx = len(tail)
    idx = len(tail) - 1
    while idx >= 0 and tail[idx].speaker == "user":
        first_protected_idx = idx
        idx -= 1
    for i, m in enumerate(tail):
        if deferred_ids and m.id is not None and m.id in deferred_ids:
            first_protected_idx = min(first_protected_idx, i)
            break
    if sleep_reset is not None:
        for i, m in enumerate(tail):
            m_at = to_shanghai(getattr(m, "at", None))
            if m_at is not None and m_at >= sleep_reset:
                first_protected_idx = min(first_protected_idx, i)
                break
    if sleep_reset is not None and first_protected_idx <= max_read_tail:
        return 0
    slice_start = (
        max(0, first_protected_idx - max_read_tail)
        if sleep_reset is not None
        else max(0, min(len(tail) - max_read_tail, first_protected_idx))
    )
    # Never split an adjacent <=3m same-speaker user burst at slice_start
    while (
        slice_start > 0
        and tail[slice_start].speaker == "user"
        and tail[slice_start - 1].speaker == "user"
        and abs((tail[slice_start].at - tail[slice_start - 1].at).total_seconds()) <= 180.0
    ):
        slice_start -= 1
    # Snap forward to a clean `user` turn boundary when strictly before protected messages
    if slice_start < first_protected_idx and tail[slice_start].speaker != "user":
        cand = slice_start
        while cand < first_protected_idx and tail[cand].speaker != "user":
            cand += 1
        if cand < first_protected_idx:
            slice_start = cand
    return slice_start


def select_native_history_messages(
    store: Any,
    *,
    now_cst: datetime,
    is_inbound: bool,
    persist_anchor: bool = False,
) -> tuple[list[ChatMessage], set[int]]:
    """Align visible chat window strictly with `native_history_anchor_id` (plus overnight page-turn)."""
    deferred_ids = set() if is_inbound else deferred_sensory_msg_ids(store)
    if hasattr(store, "messages_from_id"):
        anchor_id = int(store.load_kv("native_history_anchor_id", 0) or 0)
        recent = store.messages_from_id(anchor_id, limit=49) if anchor_id > 0 else []
        sleep_reset = latest_sleep_reset_at(store)
        anchor_at = to_shanghai(getattr(recent[0], "at", None)) if recent else None
        crossed_sleep = bool(sleep_reset is not None and anchor_at is not None and anchor_at < sleep_reset)
        if anchor_id <= 0 or not recent or len(recent) > 40:
            # Cold-start existing DB, >40-row epoch rollover, or >48-msg backlog:
            # ALWAYS snap to the TRUE LIVE TAIL (never head-capped ASC rows 1..48!).
            tail = store.recent_messages(limit=48)
            slice_start = _compute_tail_slice_start(tail, deferred_ids, max_read_tail=20)
            recent = tail[slice_start:]
        elif crossed_sleep:
            # Cross-sleep page-turn: keep last 1-2 pre-sleep turns (<=6 read rows) + ALL sleep/post-sleep/unread rows
            slice_start = _compute_tail_slice_start(
                recent,
                deferred_ids,
                max_read_tail=6,
                sleep_reset=sleep_reset,
            )
            if slice_start > 0:
                recent = recent[slice_start:]
        if persist_anchor and recent and recent[0].id is not None:
            new_anchor = int(recent[0].id)
            if new_anchor != anchor_id:
                store.save_kv("native_history_anchor_id", new_anchor, at=now_cst)
    else:
        recent = store.recent_messages(limit=24)
    visible = [
        m
        for m in recent
        if not (m.recalled and not m.seen_before_recall)
        and (m.text or "").strip()
        and not (m.id is not None and m.id in deferred_ids)
    ]
    return visible, deferred_ids


def select_visible_chat_messages(
    store: Any,
    *,
    now_cst: datetime,
    is_inbound: bool = True,
    allow_unanchored_self: bool = False,
) -> list[ChatMessage]:
    """Return text/voice messages aligned with the visible chat window post-sleep_reset."""
    raw_visible, _ = select_native_history_messages(
        store,
        now_cst=now_cst,
        is_inbound=is_inbound,
        persist_anchor=False,
    )
    first_vis_user = next((i for i, m in enumerate(raw_visible) if m.speaker == "user"), None)
    if first_vis_user is not None:
        aligned = raw_visible[first_vis_user:]
    elif allow_unanchored_self and not (hasattr(store, "has_user_message") and store.has_user_message()):
        aligned = raw_visible
    else:
        aligned = []
    sleep_reset = latest_sleep_reset_at(store)
    out: list[ChatMessage] = []
    for m in aligned:
        if getattr(m, "modality", "text") not in {"text", "voice"}:
            continue
        m_at = to_shanghai(getattr(m, "at", None))
        if m_at is None or (m_at <= now_cst and (sleep_reset is None or m_at >= sleep_reset)):
            out.append(m)
    return out
