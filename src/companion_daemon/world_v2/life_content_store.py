from __future__ import annotations
from contextlib import contextmanager
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from sys import getsizeof
import hashlib
import sqlite3
from threading import RLock, get_ident
from typing import Literal, Protocol
from .context_read_scope import current_content_snapshot
from .sqlite_coordination import configure_shared_sqlite_connection, sqlite_write_lock
LifeContentKind = Literal[
    "outcome_candidate",
    "occurrence_result",
    "experience_summary",
    "provisional_npc_introduction",
    "provisional_place_introduction",
    "dynamic_life_arc_context",
    "npc_inner_state",
    "npc_goal",
    "raw_model_result",
    "raw_model_request",
    "capability_manifest_audit",
    "memory_representation_draft",
]
MAX_LIFE_CONTENT_CHARACTERS = 12_000
MAX_RAW_MODEL_RESULT_UTF8_BYTES = 64_000
MAX_RAW_MODEL_REQUEST_UTF8_BYTES = 256_000
MAX_CAPABILITY_MANIFEST_AUDIT_UTF8_BYTES = 256_000
def life_content_payload_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
@dataclass(frozen=True, slots=True)
class StoredLifeContent:
    content_ref: str
    content_kind: LifeContentKind
    content_payload_hash: str
    text: str
    def __post_init__(self) -> None:
        if not self.content_ref or len(self.content_ref) > 512:
            raise ValueError("life content ref must contain between 1 and 512 chars")
        if self.content_kind not in {
            "outcome_candidate",
            "occurrence_result",
            "experience_summary",
            "provisional_npc_introduction",
            "provisional_place_introduction",
            "dynamic_life_arc_context",
            "npc_inner_state",
            "npc_goal",
            "raw_model_result",
            "raw_model_request",
            "capability_manifest_audit",
            "memory_representation_draft",
        }:
            raise ValueError("unsupported life content kind")
        if (
            self.content_kind == "raw_model_result"
            and len(self.text.encode("utf-8")) > MAX_RAW_MODEL_RESULT_UTF8_BYTES
        ):
            raise ValueError("raw model result exceeds the audit byte limit")
        if (
            self.content_kind == "raw_model_request"
            and len(self.text.encode("utf-8")) > MAX_RAW_MODEL_REQUEST_UTF8_BYTES
        ):
            raise ValueError("raw model request exceeds the audit byte limit")
        if (
            self.content_kind == "capability_manifest_audit"
            and len(self.text.encode("utf-8")) > MAX_CAPABILITY_MANIFEST_AUDIT_UTF8_BYTES
        ):
            raise ValueError("capability manifest exceeds the audit byte limit")
        if (
            self.content_kind not in {"raw_model_result", "raw_model_request", "capability_manifest_audit"}
            and len(self.text) > MAX_LIFE_CONTENT_CHARACTERS
        ):
            raise ValueError("life content exceeds the maximum size")
        if self.content_payload_hash != life_content_payload_hash(self.text):
            raise ValueError("life content hash does not match exact UTF-8 text")
def _accept_existing_or_raise(existing: StoredLifeContent, record: StoredLifeContent) -> None:
    if (
        existing.content_payload_hash == record.content_payload_hash
        and existing.text == record.text
    ):
        return
    if existing != record:
        raise ValueError("life content ref is already bound to different immutable bytes")
class ImmutableLifeContentStore(Protocol):
    def put_if_absent(self, record: StoredLifeContent) -> None: ...
    def read_exact(self, *, content_ref: str) -> StoredLifeContent | None: ...
class _LifeContentSnapshot:
    def __init__(self, read, *, generations: tuple[int, int] | None = None):
        self._read = read
        self.generations = generations
        self._owner = get_ident()
        self._closed = False
        self._values = OrderedDict()
        self._bytes = 0
    def read_exact(self, *, content_ref):
        if self._closed or get_ident() != self._owner:
            raise RuntimeError("life content snapshot is closed or belongs to another thread")
        if content_ref in self._values:
            value, _ = self._values[content_ref]
            self._values.move_to_end(content_ref)
            return value
        value = self._read(content_ref)
        weight = getsizeof(content_ref) + 128
        if value is not None:
            weight += getsizeof(value.text) + getsizeof(value.content_payload_hash) + getsizeof(value.content_kind)
        if weight <= 16 * 1024 * 1024:
            self._values[content_ref] = (value, weight)
            self._bytes += weight
            while len(self._values) > 2048 or self._bytes > 16 * 1024 * 1024:
                _, (_, old_weight) = self._values.popitem(last=False)
                self._bytes -= old_weight
        return value
    def close(self):
        self._closed = True
        self._values.clear()
        self._bytes = 0
        self._read = None
class InMemoryImmutableLifeContentStore:
    def __init__(self) -> None:
        self._records: dict[str, StoredLifeContent] = {}
        self._lock = RLock()
    def put_if_absent(self, record: StoredLifeContent) -> None:
        with self._lock:
            existing = self._records.get(record.content_ref)
            if existing is None:
                self._records[record.content_ref] = record
            else:
                _accept_existing_or_raise(existing, record)
    @contextmanager
    def read_snapshot(self):
        with self._lock:
            records = dict(self._records)
        snapshot = _LifeContentSnapshot(records.get)
        try:
            yield snapshot
        finally:
            snapshot.close()
    def read_exact(self, *, content_ref: str) -> StoredLifeContent | None:
        snapshot = current_content_snapshot(self)
        if snapshot is not None:
            return snapshot.read_exact(content_ref=content_ref)
        with self._lock:
            return self._records.get(content_ref)
class SQLiteImmutableLifeContentStore:
    def __init__(self, *, path: str, world_id: str) -> None:
        if not path or not world_id:
            raise ValueError("life content SQLite store needs path and world id")
        self._world_id = world_id
        self._closed = False
        self._lock = RLock()
        self._verified_rows: OrderedDict[str, tuple[StoredLifeContent, int, int]] = OrderedDict()
        self._verified_rows_bytes = 0
        self._verified_rewritten: int | None = None
        self._database_write_lock = sqlite_write_lock(path)
        self._connection = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
        self._path = next(row[2] for row in self._connection.execute("PRAGMA database_list")
                          if row[1] == "main") or ":memory:"
        with self._database_write_lock:
            self._connection.execute("PRAGMA foreign_keys = ON")
            configure_shared_sqlite_connection(self._connection)
            self._connection.execute(
                """
                CREATE TABLE IF NOT EXISTS world_v2_life_content (
                    world_id TEXT NOT NULL,
                    content_ref TEXT NOT NULL,
                    content_kind TEXT NOT NULL,
                    content_payload_hash TEXT NOT NULL,
                    text TEXT NOT NULL,
                    PRIMARY KEY (world_id, content_ref)
                )
                """
            )
            self._connection.executescript("""
                CREATE TABLE IF NOT EXISTS world_v2_life_content_epochs (
                    singleton INTEGER PRIMARY KEY CHECK(singleton=1),
                    appended INTEGER NOT NULL, rewritten INTEGER NOT NULL);
                INSERT OR IGNORE INTO world_v2_life_content_epochs VALUES(1,0,0);
                CREATE TRIGGER IF NOT EXISTS world_v2_life_content_insert_epoch
                BEFORE INSERT ON world_v2_life_content BEGIN
                    UPDATE world_v2_life_content_epochs SET appended=appended+1,
                        rewritten=rewritten+EXISTS(SELECT 1 FROM world_v2_life_content
                            WHERE world_id=NEW.world_id AND content_ref=NEW.content_ref);
                END;
                CREATE TRIGGER IF NOT EXISTS world_v2_life_content_update_epoch
                AFTER UPDATE ON world_v2_life_content BEGIN
                    UPDATE world_v2_life_content_epochs SET rewritten=rewritten+1;
                END;
                CREATE TRIGGER IF NOT EXISTS world_v2_life_content_delete_epoch
                AFTER DELETE ON world_v2_life_content BEGIN
                    UPDATE world_v2_life_content_epochs SET rewritten=rewritten+1;
                END;
            """)
            self._connection.commit()
    def read_generations(self) -> tuple[int, int]:
        with self._lock:
            row = self._connection.execute(
                "SELECT appended,rewritten FROM world_v2_life_content_epochs WHERE singleton=1"
            ).fetchone()
            if row is None or any(type(value) is not int for value in row):
                raise ValueError("life content change generation unavailable")
            return tuple(row)
    def close(self) -> None:
        with self._lock:
            self._closed = True
            self._verified_rows.clear()
            self._verified_rows_bytes = 0
            self._verified_rewritten = None
            self._connection.close()
    def put_if_absent(self, record: StoredLifeContent) -> None:
        with self._database_write_lock, self._lock:
            row = self._connection.execute(
                """
                SELECT content_kind, content_payload_hash, text
                FROM world_v2_life_content
                WHERE world_id = ? AND content_ref = ?
                """,
                (self._world_id, record.content_ref),
            ).fetchone()
            if row is not None:
                existing = StoredLifeContent(
                    content_ref=record.content_ref,
                    content_kind=row[0],
                    content_payload_hash=row[1],
                    text=row[2],
                )
                _accept_existing_or_raise(existing, record)
                return
            self._connection.execute(
                """
                INSERT INTO world_v2_life_content
                    (world_id, content_ref, content_kind, content_payload_hash, text)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    self._world_id,
                    record.content_ref,
                    record.content_kind,
                    record.content_payload_hash,
                    record.text,
                ),
            )
            self._connection.commit()
    @contextmanager
    def read_snapshot(self):
        with self._lock:
            if self._closed:
                raise sqlite3.ProgrammingError("Cannot operate on a closed database.")
        if self._path == ":memory:":
            connection = sqlite3.connect(":memory:", isolation_level=None)
            with self._lock:
                self._connection.backup(connection)
        else:
            connection = sqlite3.connect(
                Path(self._path).resolve().as_uri() + "?mode=ro", uri=True,
                isolation_level=None,
            )
        snapshot = None
        try:
            connection.execute("PRAGMA query_only = ON")
            connection.execute("BEGIN")
            connection.execute("SELECT 1 FROM world_v2_life_content WHERE world_id=? LIMIT 1",
                               (self._world_id,)).fetchone()
            gen_row = connection.execute(
                "SELECT appended,rewritten FROM world_v2_life_content_epochs WHERE singleton=1"
            ).fetchone()
            generations = (
                (int(gen_row[0]), int(gen_row[1]))
                if gen_row is not None and len(gen_row) == 2
                else None
            )
            use_verified_cache = generations is not None and self._path != ":memory:"
            snap_appended, snap_rewritten = generations if generations is not None else (0, -1)
            if use_verified_cache:
                with self._lock:
                    if self._verified_rewritten != snap_rewritten:
                        self._verified_rows.clear()
                        self._verified_rows_bytes = 0
                        self._verified_rewritten = snap_rewritten
            def read(ref):
                if use_verified_cache:
                    with self._lock:
                        if self._verified_rewritten == snap_rewritten:
                            cached = self._verified_rows.get(ref)
                            if cached is not None and cached[1] <= snap_appended:
                                self._verified_rows.move_to_end(ref)
                                return cached[0]
                row = connection.execute(
                    "SELECT content_kind, content_payload_hash, text FROM world_v2_life_content "
                    "WHERE world_id=? AND content_ref=?", (self._world_id, ref),
                ).fetchone()
                if row is None:
                    return None
                record = StoredLifeContent(
                    content_ref=ref, content_kind=row[0], content_payload_hash=row[1], text=row[2],
                )
                if use_verified_cache:
                    weight = (
                        getsizeof(ref)
                        + getsizeof(record.text)
                        + getsizeof(record.content_payload_hash)
                        + getsizeof(record.content_kind)
                        + 128
                    )
                    if weight <= 8 * 1024 * 1024:
                        with self._lock:
                            if self._verified_rewritten == snap_rewritten:
                                existing = self._verified_rows.get(ref)
                                if existing is not None:
                                    # Preserve earliest known appended generation for MVCC reuse
                                    self._verified_rows[ref] = (
                                        record,
                                        min(existing[1], snap_appended),
                                        existing[2],
                                    )
                                    self._verified_rows.move_to_end(ref)
                                else:
                                    self._verified_rows[ref] = (record, snap_appended, weight)
                                    self._verified_rows_bytes += weight
                                    while (
                                        len(self._verified_rows) > 4096
                                        or self._verified_rows_bytes > 32 * 1024 * 1024
                                    ):
                                        _, (_, _, old_w) = self._verified_rows.popitem(last=False)
                                        self._verified_rows_bytes -= old_w
                return record
            snapshot = _LifeContentSnapshot(read, generations=generations)
            yield snapshot
        finally:
            if snapshot is not None:
                snapshot.close()
            try:
                connection.rollback()
            finally:
                connection.close()
    def read_exact(self, *, content_ref: str) -> StoredLifeContent | None:
        snapshot = current_content_snapshot(self)
        if snapshot is not None:
            return snapshot.read_exact(content_ref=content_ref)
        with self._lock:
            row = self._connection.execute(
                """
                SELECT content_kind, content_payload_hash, text
                FROM world_v2_life_content
                WHERE world_id = ? AND content_ref = ?
                """,
                (self._world_id, content_ref),
            ).fetchone()
        if row is None:
            return None
        return StoredLifeContent(
            content_ref=content_ref,
            content_kind=row[0],
            content_payload_hash=row[1],
            text=row[2],
        )
    def read_exact_many(
        self, *, content_refs: tuple[str, ...] | list[str] | set[str] | frozenset[str]
    ) -> dict[str, StoredLifeContent]:
        unique_refs = tuple(dict.fromkeys(content_refs))
        if not unique_refs:
            return {}
        snapshot = current_content_snapshot(self)
        if snapshot is not None:
            result: dict[str, StoredLifeContent] = {}
            for ref in unique_refs:
                item = snapshot.read_exact(content_ref=ref)
                if item is not None:
                    result[ref] = item
            return result
        result = {}
        with self._lock:
            for offset in range(0, len(unique_refs), 450):
                chunk = unique_refs[offset : offset + 450]
                placeholders = ",".join("?" for _ in chunk)
                for row in self._connection.execute(
                    f"""
                    SELECT content_ref, content_kind, content_payload_hash, text
                    FROM world_v2_life_content
                    WHERE world_id = ? AND content_ref IN ({placeholders})
                    """,
                    (self._world_id, *chunk),
                ):
                    ref = str(row[0])
                    result[ref] = StoredLifeContent(
                        content_ref=ref,
                        content_kind=row[1],
                        content_payload_hash=row[2],
                        text=row[3],
                    )
        return result
__all__ = [
    "ImmutableLifeContentStore",
    "InMemoryImmutableLifeContentStore",
    "LifeContentKind",
    "MAX_LIFE_CONTENT_CHARACTERS",
    "MAX_CAPABILITY_MANIFEST_AUDIT_UTF8_BYTES",
    "MAX_RAW_MODEL_RESULT_UTF8_BYTES",
    "SQLiteImmutableLifeContentStore",
    "StoredLifeContent",
    "life_content_payload_hash",
]
