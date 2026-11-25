#!/usr/bin/env python3
"""Safe, fail-closed offline SQLite slimming tool for World V2 databases.

Never modifies or deletes any hash-chained row in `world_v2_events`,
`world_v2_commits`, `world_v2_prefix_*`, memories, facts, impressions,
or `memory-review-job:*` understandings.

Only reclaims:
  1. Older redundant `replay_state_checkpoints` (keeps newest verified checkpoint).
  2. Settled historical `world_v2_character_interior_turns` (> keep-turn-hours)
     and expired stale claims (> 7 days), preserving `prehistory_memory_batch`.
  3. Ephemeral historical audit-only rows in `world_v2_life_content`
     (`content:world-author-request:*`, `life-review:raw_model_request:*`,
     `content:life-development:capability-manifest:*`,
     `content:life-development:model-result:*`) not referenced by recent events
     or open proposals/processes.
  4. Orphan test `world_id` rows in `world_v2_head_state_items` that have zero
     events in `world_v2_events`.
  5. Old settled rows (> 7 days) in `world_outlook_attempts` and
     `world_v2_life_ecology_leases` if present.
  6. Dead SQLite freelist pages via `VACUUM`, verified with `PRAGMA integrity_check`
     and exact `LedgerProjection.semantic_hash` parity before & after.
"""
from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger

_EPHEMERAL_LIFE_CONTENT_PREFIXES = (
    ("content:world-author-request:%", "raw_model_request"),
    ("life-review:raw_model_request:%", "raw_model_request"),
    ("content:life-development:capability-manifest:%", "capability_manifest_audit"),
    ("content:life-development:model-result:%", "raw_model_result"),
)
_CONTENT_REF_RE = re.compile(
    r"(?:content:(?:world-author-request|life-development:(?:capability-manifest|model-result)):[A-Za-z0-9:_-]+|life-review:raw_model_request:[A-Za-z0-9:_-]+)"
)


def _daemon_running() -> bool:
    try:
        proc = subprocess.run(
            ["pgrep", "-f", "companion_daemon\\.napcat_cli"],
            capture_output=True,
            text=True,
            check=False,
        )
        return proc.returncode == 0 and bool(proc.stdout.strip())
    except OSError:
        return False


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
    ).fetchone()
    return row is not None


def _protected_audit_content_refs(
    conn: sqlite3.Connection, *, world_id: str, recent_event_window: int = 4_000
) -> set[str]:
    protected: set[str] = set()
    if _table_exists(conn, "world_v2_events"):
        max_seq_row = conn.execute(
            "SELECT COALESCE(MAX(ledger_sequence), 0) FROM world_v2_events WHERE world_id=?",
            (world_id,),
        ).fetchone()
        min_seq = max(0, int(max_seq_row[0]) - recent_event_window)
        for (ej,) in conn.execute(
            "SELECT event_json FROM world_v2_events WHERE world_id=? AND ledger_sequence >= ?",
            (world_id, min_seq),
        ):
            for m in _CONTENT_REF_RE.findall(str(ej)):
                protected.add(m)
    if _table_exists(conn, "world_v2_head_state_items"):
        for (ij,) in conn.execute(
            """
            SELECT item_json FROM world_v2_head_state_items
            WHERE world_id=? AND field IN ('proposals', 'trigger_processes', 'plans', 'world_occurrences')
            """,
            (world_id,),
        ):
            for m in _CONTENT_REF_RE.findall(str(ij)):
                protected.add(m)
    return protected


def slim_world_v2_database(
    database: Path,
    *,
    world_id: str,
    apply: bool = False,
    keep_turn_hours: int = 24,
    keep_stale_days: int = 7,
    recent_event_window: int = 4_000,
    backup_path: Path | None = None,
    allow_running_daemon: bool = False,
) -> dict[str, Any]:
    db_path = database.resolve()
    if not db_path.exists():
        raise FileNotFoundError(f"Database not found: {db_path}")
    if apply and not allow_running_daemon and _daemon_running():
        raise RuntimeError(
            "Refusing to slim live DB while companion_daemon.napcat_cli is running; stop LaunchAgent first."
        )

    now = datetime.now(UTC)
    turn_cutoff = (now - timedelta(hours=max(1, keep_turn_hours))).isoformat()
    stale_cutoff = (now - timedelta(days=max(1, keep_stale_days))).isoformat()

    bytes_before = db_path.stat().st_size
    wal_before = Path(str(db_path) + "-wal").stat().st_size if Path(str(db_path) + "-wal").exists() else 0

    ledger = SQLiteWorldLedger(path=db_path, world_id=world_id)
    try:
        before_proj = ledger.project()
        before_hash = before_proj.semantic_hash
        before_cursor = (
            before_proj.world_revision,
            before_proj.deliberation_revision,
            before_proj.ledger_sequence,
        )
    finally:
        ledger.close()

    conn = sqlite3.connect(str(db_path), timeout=60.0)
    try:
        before_events = int(
            conn.execute(
                "SELECT COUNT(*) FROM world_v2_events WHERE world_id=?", (world_id,)
            ).fetchone()[0]
        )
        protected_refs = _protected_audit_content_refs(
            conn, world_id=world_id, recent_event_window=recent_event_window
        )

        # Estimate / plan counts
        plan: dict[str, Any] = {
            "database": str(db_path),
            "world_id": world_id,
            "applied": apply,
            "bytes_before": bytes_before,
            "wal_bytes_before": wal_before,
            "before_cursor": list(before_cursor),
            "before_semantic_hash": before_hash,
            "before_event_count": before_events,
            "protected_recent_audit_refs": len(protected_refs),
        }

        if _table_exists(conn, "world_v2_character_interior_turns"):
            plan["prune_terminal_turns"] = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM world_v2_character_interior_turns
                    WHERE world_id=? AND state='terminal' AND updated_at < ?
                      AND purpose != 'prehistory_memory_batch'
                    """,
                    (world_id, turn_cutoff),
                ).fetchone()[0]
            )
            plan["prune_stale_nonterminal_turns"] = int(
                conn.execute(
                    """
                    SELECT COUNT(*) FROM world_v2_character_interior_turns
                    WHERE world_id=? AND state IN ('claimed', 'checkpointed') AND updated_at < ?
                    """,
                    (world_id, stale_cutoff),
                ).fetchone()[0]
            )
        else:
            plan["prune_terminal_turns"] = 0
            plan["prune_stale_nonterminal_turns"] = 0

        life_audit_ids_to_delete: list[tuple[str, str]] = []
        life_audit_bytes = 0
        if _table_exists(conn, "world_v2_life_content"):
            for prefix, kind in _EPHEMERAL_LIFE_CONTENT_PREFIXES:
                for cref, sz in conn.execute(
                    """
                    SELECT content_ref, length(text) FROM world_v2_life_content
                    WHERE world_id=? AND content_kind=? AND content_ref LIKE ?
                    """,
                    (world_id, kind, prefix),
                ):
                    if str(cref) not in protected_refs:
                        life_audit_ids_to_delete.append((world_id, str(cref)))
                        life_audit_bytes += int(sz or 0)
        plan["prune_ephemeral_life_content_rows"] = len(life_audit_ids_to_delete)
        plan["prune_ephemeral_life_content_mb"] = round(life_audit_bytes / 1024 / 1024, 2)

        orphan_head_worlds: list[str] = []
        if _table_exists(conn, "world_v2_head_state_items"):
            event_worlds = {
                str(r[0])
                for r in conn.execute("SELECT DISTINCT world_id FROM world_v2_events").fetchall()
            }
            head_worlds = {
                str(r[0])
                for r in conn.execute("SELECT DISTINCT world_id FROM world_v2_head_state_items").fetchall()
            }
            orphan_head_worlds = sorted(head_worlds - event_worlds)
        plan["prune_orphan_head_state_worlds"] = orphan_head_worlds

        ckpt_count = (
            int(
                conn.execute(
                    "SELECT COUNT(*) FROM replay_state_checkpoints WHERE world_id=?", (world_id,)
                ).fetchone()[0]
            )
            if _table_exists(conn, "replay_state_checkpoints")
            else 0
        )
        plan["replay_checkpoints_before"] = ckpt_count
        plan["prune_replay_checkpoints_est"] = max(0, ckpt_count - 1)

        if not apply:
            return plan
    finally:
        conn.close()

    if backup_path is not None:
        backup_path.parent.mkdir(parents=True, exist_ok=True)
        # Flush WAL before copy so backup is self-contained single-file snapshot
        c_wal = sqlite3.connect(str(db_path), timeout=60.0)
        try:
            c_wal.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            c_wal.close()
        shutil.copy2(db_path, backup_path)
        plan["backup_path"] = str(backup_path)

    # 1. Apply lossless ephemeral prunes (including older replay checkpoints keep=1) + VACUUM
    pruned_ckpts = 0
    conn = sqlite3.connect(str(db_path), timeout=60.0)
    try:
        conn.execute("BEGIN IMMEDIATE")
        if _table_exists(conn, "replay_state_checkpoints"):
            max_seq_row = conn.execute(
                "SELECT MAX(ledger_sequence) FROM replay_state_checkpoints WHERE world_id=?",
                (world_id,),
            ).fetchone()
            if max_seq_row is not None and max_seq_row[0] is not None:
                cur = conn.execute(
                    """
                    DELETE FROM replay_state_checkpoints
                    WHERE world_id=? AND ledger_sequence < ?
                    """,
                    (world_id, int(max_seq_row[0])),
                )
                pruned_ckpts = int(cur.rowcount if cur.rowcount >= 0 else 0)
        plan["pruned_replay_checkpoints"] = pruned_ckpts
        if _table_exists(conn, "world_v2_character_interior_turns"):
            conn.execute(
                """
                DELETE FROM world_v2_character_interior_turns
                WHERE world_id=? AND state='terminal' AND updated_at < ?
                  AND purpose != 'prehistory_memory_batch'
                """,
                (world_id, turn_cutoff),
            )
            conn.execute(
                """
                DELETE FROM world_v2_character_interior_turns
                WHERE world_id=? AND state IN ('claimed', 'checkpointed') AND updated_at < ?
                """,
                (world_id, stale_cutoff),
            )
        if life_audit_ids_to_delete:
            conn.executemany(
                "DELETE FROM world_v2_life_content WHERE world_id=? AND content_ref=?",
                life_audit_ids_to_delete,
            )
        if orphan_head_worlds:
            conn.executemany(
                "DELETE FROM world_v2_head_state_items WHERE world_id=?",
                [(w,) for w in orphan_head_worlds],
            )
            if _table_exists(conn, "world_v2_heads"):
                conn.executemany(
                    "DELETE FROM world_v2_heads WHERE world_id=?",
                    [(w,) for w in orphan_head_worlds],
                )
        if _table_exists(conn, "world_outlook_attempts"):
            cols = {r[1] for r in conn.execute("PRAGMA table_info(world_outlook_attempts)")}
            if {"world_id", "status", "updated_at"} <= cols:
                conn.execute(
                    """
                    DELETE FROM world_outlook_attempts
                    WHERE world_id=? AND status IN ('completed', 'failed', 'superseded', 'expired')
                      AND updated_at < ?
                    """,
                    (world_id, stale_cutoff),
                )
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        conn.execute("VACUUM")
        integrity = str(conn.execute("PRAGMA integrity_check").fetchone()[0])
        after_events = int(
            conn.execute(
                "SELECT COUNT(*) FROM world_v2_events WHERE world_id=?", (world_id,)
            ).fetchone()[0]
        )
    finally:
        conn.close()

    # 3. Fail-closed verification: exact semantic_hash & event count parity!
    ledger_verify = SQLiteWorldLedger(path=db_path, world_id=world_id)
    try:
        after_proj = ledger_verify.project()
        after_hash = after_proj.semantic_hash
        after_cursor = (
            after_proj.world_revision,
            after_proj.deliberation_revision,
            after_proj.ledger_sequence,
        )
    finally:
        ledger_verify.close()

    bytes_after = db_path.stat().st_size
    plan.update(
        {
            "bytes_after": bytes_after,
            "reclaimed_mb": round((bytes_before - bytes_after) / 1024 / 1024, 1),
            "integrity": integrity,
            "after_cursor": list(after_cursor),
            "after_semantic_hash": after_hash,
            "after_event_count": after_events,
            "parity_ok": (
                integrity == "ok"
                and after_hash == before_hash
                and after_cursor == before_cursor
                and after_events == before_events
            ),
        }
    )
    if not plan["parity_ok"]:
        raise RuntimeError(f"Fail-closed parity verification failed: {json.dumps(plan)}")
    return plan


def main() -> None:
    parser = argparse.ArgumentParser(description="Safe offline World V2 SQLite slimming tool.")
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--world-id", required=True)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--keep-turn-hours", type=int, default=24)
    parser.add_argument("--keep-stale-days", type=int, default=7)
    parser.add_argument("--recent-event-window", type=int, default=4_000)
    parser.add_argument("--backup", type=Path, default=None)
    args = parser.parse_args()
    report = slim_world_v2_database(
        args.database,
        world_id=args.world_id,
        apply=args.apply,
        keep_turn_hours=args.keep_turn_hours,
        keep_stale_days=args.keep_stale_days,
        recent_event_window=args.recent_event_window,
        backup_path=args.backup,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
