"""Interactively chat through the production World-v2 host with captured delivery."""

from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict, is_dataclass
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import re
import sqlite3
import time
from typing import Mapping, Sequence, TextIO

from companion_daemon.config import Settings
from companion_daemon.llm import DeepSeekChatModel, QwenChatModel
from companion_daemon.world_v2.memory_understanding import MemoryUnderstandingReader
from companion_daemon.world_v2.qq_c2c_host import QQIngressFragment, build_qq_c2c_host


TRANSCRIPT_CONTRACT = "chat-world-v2-transcript.1"


def json_safe(value: object) -> object:
    """Convert runtime evidence into JSON without dropping observability fields."""

    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, Path):
        return str(value)
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return json_safe(model_dump(mode="json"))
    if is_dataclass(value):
        return json_safe(asdict(value))
    if isinstance(value, dict):
        return {str(key): json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [json_safe(item) for item in value]
    return str(value)


class JsonlTranscript:
    """Flush each manual-chat evidence record so a killed session remains useful."""

    def __init__(self, path: Path) -> None:
        self.path = path.expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._stream: TextIO = self.path.open("a", encoding="utf-8")

    def write(self, record: dict[str, object]) -> None:
        self._stream.write(
            json.dumps(json_safe(record), ensure_ascii=False, sort_keys=True) + "\n"
        )
        self._stream.flush()

    def close(self) -> None:
        self._stream.close()


def _replay_snapshot(host: object) -> dict[str, object]:
    evidence = host.export_replay_evidence()  # type: ignore[attr-defined]
    projection = evidence.projection
    replay = evidence.replay
    actions = getattr(projection, "actions", ())
    return {
        "world_id": evidence.world_id,
        "cursor": json_safe(evidence.cursor),
        "event_count": len(evidence.events),
        "action_count": len(actions) if hasattr(actions, "__len__") else None,
        "semantic_hash": getattr(projection, "semantic_hash", None),
        "replay_semantic_hash": getattr(replay, "semantic_hash", None),
        "replay_verified": True,
        "replay_matches_live": (
            getattr(projection, "semantic_hash", None)
            == getattr(replay, "semantic_hash", None)
        ),
    }


async def read_live_projection(host: object) -> object:
    """Read the live head projection quickly without replaying the full ledger."""

    inner_host = getattr(host, "_host", None)
    due_reader = getattr(inner_host, "action_due_projection", None)
    if callable(due_reader):
        return await due_reader()
    app = getattr(inner_host, "_application", None)
    ledger = getattr(app, "_ledger", None)
    project = getattr(ledger, "project", None)
    if callable(project):
        return await asyncio.to_thread(project)
    return host.export_replay_evidence().projection  # type: ignore[attr-defined]


def _projection_cursor_dict(projection: object) -> dict[str, object]:
    return {
        "world_revision": getattr(projection, "world_revision", None),
        "deliberation_revision": getattr(projection, "deliberation_revision", None),
        "ledger_sequence": getattr(projection, "ledger_sequence", None),
    }


def _live_evidence_dict(
    host: object,
    projection: object,
    *,
    replay_matches_live: bool | None = None,
    replay_error: str | None = None,
) -> dict[str, object]:
    inner_host = getattr(host, "_host", None)
    app = getattr(inner_host, "_application", None)
    actions = getattr(projection, "actions", ())
    payload: dict[str, object] = {
        "world_id": getattr(app, "_world_id", None)
        or getattr(projection, "world_id", None),
        "cursor": _projection_cursor_dict(projection),
        "event_count": getattr(projection, "ledger_sequence", None),
        "action_count": len(actions) if hasattr(actions, "__len__") else None,
        "semantic_hash": getattr(projection, "semantic_hash", None),
        "replay_semantic_hash": None,
        "replay_verified": False,
        "replay_matches_live": replay_matches_live,
    }
    if replay_error is not None:
        payload["replay_error"] = replay_error
    return payload


async def collect_evidence_snapshot(
    host: object, *, verify_replay: bool = False
) -> dict[str, object]:
    """Collect turn evidence fast from live head, or run full replay when requested."""

    if verify_replay:
        try:
            return _replay_snapshot(host)
        except Exception as exc:
            projection = await read_live_projection(host)
            return _live_evidence_dict(
                host,
                projection,
                replay_matches_live=False,
                replay_error=f"{type(exc).__name__}: {str(exc)[:500]}",
            )
    projection = await read_live_projection(host)
    return _live_evidence_dict(host, projection)


def build_chat_turn_record(
    *,
    turn_index: int,
    message_id: str,
    user_text: str,
    started_at: datetime,
    finished_at: datetime,
    result: object | None,
    drain_result: object | None,
    visible: tuple[tuple[str, str, str], ...],
    evidence: dict[str, object] | None,
    health: dict[str, object] | None,
    error: dict[str, object] | None = None,
) -> dict[str, object]:
    """Build one auditable user/role turn record for manual free dialogue."""

    result_status = getattr(result, "status", None)
    action_id = getattr(result, "action_id", None)
    record: dict[str, object] = {
        "contract": TRANSCRIPT_CONTRACT,
        "record_type": "turn",
        "turn_index": turn_index,
        "started_at": started_at,
        "finished_at": finished_at,
        "latency_ms": round((finished_at - started_at).total_seconds() * 1000, 3),
        "user": {"message_id": message_id, "text": user_text},
        "result": {"status": result_status, "action_id": action_id},
        "role_units": [
            {"kind": kind, "recipient_id": recipient_id, "body": body}
            for kind, recipient_id, body in visible
        ],
        "drain": (
            {
                "action_statuses": list(getattr(drain_result, "action_statuses", ())),
                "background_statuses": list(getattr(drain_result, "background_statuses", ())),
            }
            if drain_result is not None
            else None
        ),
        "evidence": evidence,
        "health": health,
    }
    if error is not None:
        record["error"] = error
    return json_safe(record)  # type: ignore[return-value]


def build_burst_result_records(
    *, burst_users: list[dict[str, object]], results: list[object]
) -> list[dict[str, object]]:
    """Keep each concurrent input's identity even when one task fails."""

    records: list[dict[str, object]] = []
    for index, result in enumerate(results, start=1):
        user = burst_users[index - 1]
        record: dict[str, object] = {
            "turn_index": user["turn_index"],
            "message_id": user["message_id"],
        }
        if isinstance(result, BaseException):
            record.update(
                {
                    "status": "error",
                    "error": {
                        "type": type(result).__name__,
                        "message": str(result)[:2_000],
                    },
                }
            )
        else:
            record.update(
                {
                    "status": getattr(result, "status", None),
                    "action_id": getattr(result, "action_id", None),
                }
            )
        records.append(record)
    return records


def build_session_failure_record(
    *, finished_at: datetime, error: BaseException
) -> dict[str, object]:
    """Build a durable startup failure record before re-raising the error."""

    return {
        "contract": TRANSCRIPT_CONTRACT,
        "record_type": "session_failed",
        "finished_at": finished_at,
        "error": {"type": type(error).__name__, "message": str(error)[:2_000]},
    }


def build_burst_drain_record(
    *, drain_result: object | None, error: BaseException | None = None
) -> dict[str, object]:
    """Serialize the burst drain outcome, including a failed drain attempt."""

    if error is not None:
        return {
            "status": "error",
            "error": {"type": type(error).__name__, "message": str(error)[:2_000]},
        }
    if drain_result is None:
        return {"status": "not_run"}
    return {
        "status": "ok",
        "action_statuses": list(getattr(drain_result, "action_statuses", ())),
        "background_statuses": list(getattr(drain_result, "background_statuses", ())),
    }


class ConsoleDelivery:
    """Capture the exact provider-visible output without sending it to QQ."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, str]] = []
        self._sent_ids: set[str] = set()

    def _next_message_id(self) -> str:
        message_id = f"world-v2-console-{len(self.sent)}"
        self._sent_ids.add(message_id)
        return message_id

    async def send_text(self, recipient_id: str, text: str) -> dict[str, object]:
        self.sent.append(("text", recipient_id, text))
        return {
            "status": "ok",
            "data": {"message_id": self._next_message_id()},
        }

    async def send_reaction(
        self, recipient_id: str, *, message_id: str, reaction_id: str
    ) -> dict[str, object]:
        self.sent.append(("reaction", recipient_id, f"{message_id}:{reaction_id}"))
        return {
            "status": "ok",
            "data": {"message_id": self._next_message_id()},
        }

    async def send_sticker(
        self, recipient_id: str, *, sticker_id: str
    ) -> dict[str, object]:
        self.sent.append(("sticker", recipient_id, sticker_id))
        return {
            "status": "ok",
            "data": {"message_id": self._next_message_id()},
        }

    async def send_typing(
        self, recipient_id: str, *, state: str
    ) -> dict[str, object]:
        self.sent.append(("typing", recipient_id, state))
        return {
            "status": "ok",
            "data": {"message_id": self._next_message_id()},
        }

    async def send_image_message(
        self, recipient_id: str, *, image_path: Path
    ) -> dict[str, object]:
        self.sent.append(("image", recipient_id, str(image_path)))
        return {
            "status": "ok",
            "data": {"message_id": self._next_message_id()},
        }

    async def send_poke(self, recipient_id: str) -> dict[str, object]:
        self.sent.append(("poke", recipient_id, "[poke]"))
        return {
            "status": "ok",
            "data": {"message_id": self._next_message_id()},
        }

    async def delete_message(
        self, recipient_id: str, *, message_id: str
    ) -> dict[str, object]:
        self.sent.append(("recall", recipient_id, message_id))
        self._sent_ids.discard(message_id)
        return {"status": "ok", "retcode": 0, "data": {}}

    async def get_message(
        self, recipient_id: str, *, message_id: str
    ) -> dict[str, object]:
        del recipient_id
        if message_id not in self._sent_ids:
            return {"status": "failed", "retcode": 1200, "data": None}
        return {"status": "ok", "retcode": 0, "data": {"message_id": message_id}}


_DURATION_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)\s*(ms|s|sec|m|min|h|hr|d)?\s*$", re.IGNORECASE)
_DURATION_FACTORS = {
    None: 1.0,
    "s": 1.0,
    "sec": 1.0,
    "ms": 0.001,
    "m": 60.0,
    "min": 60.0,
    "h": 3600.0,
    "hr": 3600.0,
    "d": 86400.0,
}


def parse_wait_duration(raw: str) -> timedelta:
    """Parse durations like '45s', '10m', '2h', '1d', or plain seconds."""

    match = _DURATION_RE.match(raw)
    if match is None:
        raise ValueError(f"invalid duration: {raw!r} (examples: 45s, 10m, 2h, 1d)")
    amount = float(match.group(1))
    unit = match.group(2).lower() if match.group(2) else None
    seconds = amount * _DURATION_FACTORS[unit]
    if seconds <= 0:
        raise ValueError("wait duration must be positive")
    return timedelta(seconds=seconds)


class SimClock:
    """Monotonic UTC simulation clock combining wall elapsed deltas and explicit jumps."""

    def __init__(self, base: datetime) -> None:
        if base.tzinfo is None or base.utcoffset() is None:
            raise ValueError("simulation clock base must be timezone-aware")
        self._base = base
        self._mono_start = time.monotonic()
        self._offset = timedelta()

    def now(self) -> datetime:
        elapsed = time.monotonic() - self._mono_start
        return self._base + timedelta(seconds=elapsed) + self._offset

    def advance(self, delta: timedelta) -> datetime:
        if delta < timedelta():
            raise ValueError("simulation clock cannot move backward")
        self._offset += delta
        return self.now()

    def ensure_at_least(self, floor_time: datetime) -> datetime:
        current = self.now()
        if floor_time > current:
            self._offset += floor_time - current
            return self.now()
        return current


async def _no_sleep(_seconds: float) -> None:
    return None


def next_wait_due_after_cursor(
    *,
    logical_time: datetime | None,
    sim_now: datetime,
    target_time: datetime,
    dues: object,
) -> datetime | None:
    """Return the earliest pending wake due strictly after the ledger cursor up to ``target_time``."""

    after_ts = logical_time if logical_time is not None else sim_now
    candidates = [
        due.due_at
        for due in dues  # type: ignore[attr-defined]
        if getattr(due, "due_at", None) is not None
        and after_ts < due.due_at <= target_time
    ]
    return min(candidates) if candidates else None


def provider_session_summary(settings: Settings) -> dict[str, object]:
    """Capture active character and background provider settings without exposing secrets."""

    char_provider = settings.world_v2_character_provider
    if char_provider == "qwen":
        char_key_configured = bool((settings.qwen_api_key or "").strip())
        char_base_url = settings.qwen_base_url
    else:
        char_key_configured = bool(
            (settings.deepseek_debug_api_key or settings.deepseek_api_key or "").strip()
        )
        char_base_url = settings.deepseek_base_url
    return {
        "character": {
            "provider": char_provider,
            "model": settings.world_v2_character_model,
            "temperature": settings.world_v2_character_temperature,
            "api_key_configured": char_key_configured,
            "base_url": char_base_url,
        },
        "background": {
            "provider": settings.world_v2_background_provider,
            "model": settings.world_v2_background_model,
            "api_key_configured": bool((settings.world_v2_background_api_key or "").strip()),
            "base_url": settings.world_v2_background_base_url,
        },
    }


def summarize_world_inspection(
    *,
    projection: object,
    wakes: object = None,
    understandings: tuple[object, ...] = (),
) -> dict[str, object]:
    """Build a compact structured inspection snapshot from WorldProjection + wakes."""

    relationships = []
    for rel in getattr(projection, "relationship_states", ()):
        relationships.append(
            {
                "subject_ref": rel.subject_ref,
                "stage": rel.stage,
                "temperature": rel.temperature,
                "variables": json_safe(rel.variables),
            }
        )
    recent_signals = [
        {
            "signal_code": sig.signal_code,
            "rationale_code": sig.rationale_code,
            "confidence_bp": sig.confidence_bp,
        }
        for sig in tuple(getattr(projection, "relationship_signals", ()))[-3:]
    ]
    active_affects = []
    for ep in getattr(projection, "affect_episodes", ()):
        if getattr(ep, "status", None) != "active":
            continue
        active_affects.append(
            {
                "episode_id": ep.episode_id,
                "opened_at": ep.opened_at,
                "components": [
                    {
                        "dimension": c.dimension,
                        "intensity_bp": c.intensity_bp,
                        "residue_bp": c.residue_bp,
                    }
                    for c in ep.components
                ],
            }
        )
    live_plans = [
        {
            "plan_id": plan.plan_id,
            "activity_kind": plan.activity_kind,
            "status": plan.status,
            "scheduled_window": json_safe(plan.scheduled_window),
            "importance_bp": plan.importance_bp,
        }
        for plan in getattr(projection, "plans", ())
        if getattr(plan, "status", None) in {"planned", "active", "paused"}
    ]
    pending_actions = [
        {
            "action_id": act.action_id,
            "kind": act.kind,
            "state": act.state,
            "not_before": act.not_before,
        }
        for act in getattr(projection, "pending_actions", ())
    ]
    understanding_items = [
        {
            "facet": getattr(item, "facet", ""),
            "summary": getattr(item, "summary", ""),
            "confidence_bp": getattr(item, "confidence_bp", None),
        }
        for item in understandings
    ]
    wake_dues = [
        {
            "kind": due.kind,
            "due_at": due.due_at,
            "reason": due.reason,
        }
        for due in getattr(wakes, "dues", ())
    ]
    return json_safe(  # type: ignore[return-value]
        {
            "logical_time": getattr(projection, "logical_time", None),
            "world_revision": getattr(projection, "world_revision", None),
            "ledger_sequence": getattr(projection, "ledger_sequence", None),
            "relationships": relationships,
            "recent_signals": recent_signals,
            "active_affects": active_affects,
            "live_plans": live_plans,
            "pending_actions": pending_actions,
            "active_understandings": understanding_items,
            "upcoming_wakes": wake_dues,
        }
    )


def format_inspection_lines(summary: dict[str, object]) -> list[str]:
    """Render inspection data into concise terminal lines."""

    lines = [
        f"INSPECT> time={summary.get('logical_time')} world_rev={summary.get('world_revision')} seq={summary.get('ledger_sequence')}"
    ]
    for rel in summary.get("relationships", []):
        lines.append(
            f"  rel[{rel.get('subject_ref')}]: stage={rel.get('stage')} temp={rel.get('temperature')} vars={rel.get('variables')}"
        )
    for sig in summary.get("recent_signals", []):
        lines.append(
            f"  rel_signal: {sig.get('signal_code')} | {sig.get('rationale_code')} (conf={sig.get('confidence_bp')})"
        )
    for aff in summary.get("active_affects", []):
        lines.append(f"  affect[{aff.get('episode_id')}]: {aff.get('components')}")
    for plan in summary.get("live_plans", []):
        lines.append(
            f"  plan[{plan.get('status')}]: {plan.get('activity_kind')} win={plan.get('scheduled_window')}"
        )
    for act in summary.get("pending_actions", []):
        lines.append(
            f"  action[{act.get('state')}]: {act.get('kind')} not_before={act.get('not_before')}"
        )
    understandings = summary.get("active_understandings", [])
    facet_counts: dict[str, int] = {}
    for u in understandings:
        facet = str(u.get("facet") or "unknown")
        facet_counts[facet] = facet_counts.get(facet, 0) + 1
    lines.append(f"  understandings({len(understandings)}): facets={facet_counts}")
    for u in understandings:
        lines.append(f"    [{u.get('facet')}] {u.get('summary')}")
    for wake in summary.get("upcoming_wakes", []):
        lines.append(
            f"  wake[{wake.get('kind')}]: due={wake.get('due_at')} reason={wake.get('reason')}"
        )
    return lines


def _backup_sqlite_file(source: Path, target: Path) -> None:
    if not source.exists():
        raise FileNotFoundError(
            f"Refusing to clone: source SQLite database does not exist: {source} "
            "(check whether --clone and --database were swapped)"
        )
    if target.resolve().name == "companion.epoch2.sqlite":
        raise ValueError(
            f"Refusing to overwrite production database {target} as a clone target!"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_target = target.with_name(target.name + ".cloning.tmp")
    for suffix in ("", "-wal", "-shm"):
        Path(f"{tmp_target}{suffix}").unlink(missing_ok=True)
    with sqlite3.connect(f"file:{source}?mode=ro", uri=True) as source_db:
        with sqlite3.connect(tmp_target) as target_db:
            source_db.backup(target_db)
    for suffix in ("", "-wal", "-shm"):
        Path(f"{target}{suffix}").unlink(missing_ok=True)
    tmp_target.replace(target)


def _clone_database(source: Path, target: Path) -> None:
    if source.resolve() == target.resolve():
        raise ValueError("source and target databases must differ")
    _backup_sqlite_file(source, target)
    for sidecar_suffix in (".style_memory.sqlite", ".subscription.sqlite"):
        src_sidecar = Path(f"{source}{sidecar_suffix}")
        if src_sidecar.exists():
            _backup_sqlite_file(src_sidecar, Path(f"{target}{sidecar_suffix}"))


def _read_turn_telemetry(
    database: Path,
    *,
    last_usage_id: int,
    last_turn_rowid: int,
) -> tuple[int, int, dict[str, object]]:
    """Read newest character inner mind, world_claims, and model usage from sandbox SQLite."""
    out: dict[str, object] = {"usage": [], "mind": None}
    try:
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as conn:
            urows = conn.execute(
                """
                SELECT id, purpose, model, status, prompt_tokens, completion_tokens,
                       cache_hit_tokens, cache_miss_tokens, cost_cny, latency_ms
                FROM world_v2_model_usage
                WHERE id > ?
                ORDER BY id ASC
                """,
                (last_usage_id,),
            ).fetchall()
            for r in urows:
                last_usage_id = max(last_usage_id, int(r[0]))
                pt = int(r[4] or 0)
                hit = int(r[6] or 0)
                out["usage"].append(
                    {
                        "purpose": r[1],
                        "model": r[2],
                        "status": r[3],
                        "in": pt,
                        "out": int(r[5] or 0),
                        "hit": hit,
                        "hit_pct": round(100.0 * hit / pt, 1) if pt else 0.0,
                        "cost_cny": round(float(r[8] or 0.0), 4),
                        "latency_ms": round(float(r[9] or 0.0), 1),
                    }
                )
            trow = conn.execute(
                """
                SELECT rowid, state, terminal_result_json
                FROM world_v2_character_interior_turns
                WHERE rowid > ? AND purpose = 'inbound_turn' AND terminal_result_json IS NOT NULL
                ORDER BY rowid DESC LIMIT 1
                """,
                (last_turn_rowid,),
            ).fetchone()
            if trow:
                last_turn_rowid = max(last_turn_rowid, int(trow[0]))
                d = json.loads(trow[2])
                dec_out = ((d.get("decision") or {}).get("output_record") or {}).get("output") or {}
                rp = dec_out.get("raw_proposal")
                if isinstance(rp, str):
                    rp = json.loads(rp)
                claims = []
                if isinstance(rp, dict):
                    for ch in rp.get("proposed_changes", []):
                        if ch.get("kind") == "expression_plan_transition":
                            cj = json.loads(ch["payload"]["canonical_json"])
                            claims = cj.get("world_claims") or []
                cim = None
                vsr_raw = dec_out.get("visible_source_review_json")
                if isinstance(vsr_raw, str):
                    try:
                        vsr = json.loads(vsr_raw)
                        ar = json.loads(vsr.get("author_request_json") or "{}")
                        msgs = ar.get("messages") or []
                        if len(msgs) >= 2:
                            up = json.loads(msgs[1]["content"])
                            cim = (up.get("current_trigger_message") or {}).get("current_inner_moment")
                    except Exception:
                        pass
                out["mind"] = {
                    "state": trow[1],
                    "status": d.get("status"),
                    "failure_code": d.get("failure_code"),
                    "my_state": (rp or {}).get("brief_rationale") if isinstance(rp, dict) else None,
                    "my_stance": ((rp or {}).get("private_turn_state") or {}).get("inner_state_summary")
                    if isinstance(rp, dict)
                    else None,
                    "timing_choice": (rp or {}).get("timing_choice") if isinstance(rp, dict) else None,
                    "world_claims": claims,
                    "current_inner_moment": cim,
                }
    except Exception as exc:
        out["telemetry_error"] = f"{type(exc).__name__}: {exc}"
    return last_usage_id, last_turn_rowid, out


def _print_turn_telemetry(tele: dict[str, object]) -> None:
    mind = tele.get("mind")
    if isinstance(mind, dict):
        print(
            f"MIND> status={mind.get('status')} timing={mind.get('timing_choice')} "
            f"state={mind.get('my_state')!r}",
            flush=True,
        )
        if mind.get("my_stance"):
            print(f"STANCE> {mind.get('my_stance')}", flush=True)
        claims = mind.get("world_claims") or []
        if claims:
            print(f"CLAIMS> {json.dumps(claims, ensure_ascii=False)}", flush=True)
    for u in tele.get("usage") or []:
        print(
            f"USAGE> {u['purpose']} ({u['model']}) {u['status']} "
            f"in={u['in']} out={u['out']} hit={u['hit']} ({u['hit_pct']}%) "
            f"¥{u['cost_cny']:.4f} {u['latency_ms']}ms",
            flush=True,
        )


def _seed_recent_dialogue_history(database: Path, limit: int = 8) -> list[dict[str, str]]:
    """Seed recent QQ dialogue lines from a cloned DB for --agent-chat continuity."""
    try:
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as conn:
            trow = conn.execute(
                """
                SELECT terminal_result_json
                FROM world_v2_character_interior_turns
                WHERE purpose = 'inbound_turn' AND terminal_result_json IS NOT NULL
                ORDER BY rowid DESC LIMIT 1
                """
            ).fetchone()
            if not trow:
                return []
            d = json.loads(trow[0])
            vsr_raw = (((d.get("decision") or {}).get("output_record") or {}).get("output") or {}).get(
                "visible_source_review_json"
            )
            if not isinstance(vsr_raw, str):
                return []
            vsr = json.loads(vsr_raw)
            ar = json.loads(vsr.get("author_request_json") or "{}")
            up = json.loads(ar["messages"][1]["content"])
            win = (up.get("current_trigger_message") or {}).get("live_chat_window") or []
            seeded: list[dict[str, str]] = []
            for line in win[-limit:]:
                if not isinstance(line, str):
                    continue
                if "：" in line:
                    head, body = line.split("：", 1)
                    speaker = "companion" if head.startswith("我") else "counterpart"
                    seeded.append({"speaker": speaker, "text": body.strip()})
            return seeded
    except Exception:
        return []


_REPL_HELP = (
    "Commands:\n"
    "  /help                     Show this command reference\n"
    "  /inspect                  Show current relationship, affects, plans, understandings, and wakes\n"
    "  /mind                     Show full current_inner_moment from latest turn\n"
    "  /burst m1 || m2 [|| ...]  Send rapid multi-bubble burst separated by ||\n"
    "  /wakes                    Show upcoming scheduled wake deadlines\n"
    "  /replay                   Verify full ledger replay consistency against live projection\n"
    "  /tick [bg_units]          Run one scheduler_once tick at the current simulated clock\n"
    "  /wait <dur> [bg] [ticks]  Advance simulated clock (e.g. 90s, 10m, 2h, 1d) and step scheduler\n"
    "  /recall-last              Simulate counterpart recalling their last message\n"
    "  /recall <message_id>      Simulate counterpart recalling a specific message_id\n"
    "  /quit | /exit             Close session"
)

_SLOP_CHECK_RE = re.compile(
    r"(?:不是.{0,28}而是|(?:^|[，,。！!？?\s])不是(?:说|指|因为|由于|故意|想要|刻意)"
    r"|之所以|综上所述|总而言之|值得一提的是|不可否认|不仅如此|话虽如此|换句话说)"
)
_STAGE_ACTION_CHECK_RE = re.compile(r"[（(][^（）()\n]{1,16}[）)]")


def build_counterpart_agent_model(
    settings: Settings,
    *,
    model_override: str = "",
) -> object:
    """Create a dedicated friend-persona LLM client for ``--agent-chat`` testing."""

    override = str(model_override or "").strip()
    deepseek_key = (settings.deepseek_debug_api_key or settings.deepseek_api_key or "").strip()
    if deepseek_key:
        model_name = override or (settings.deepseek_model or "").strip() or "deepseek-chat"
        return DeepSeekChatModel(
            api_key=deepseek_key,
            base_url=settings.deepseek_base_url,
            model=model_name,
            thinking_enabled=False,
            max_completion_tokens=512,
        )
    qwen_key = (settings.qwen_api_key or "").strip()
    if qwen_key:
        model_name = override or (settings.world_v2_character_model or "").strip() or "qwen3.5-plus"
        return QwenChatModel(
            api_key=qwen_key,
            base_url=settings.qwen_base_url,
            model=model_name,
            max_completion_tokens=512,
            presence_penalty=settings.world_v2_qwen_presence_penalty,
        )
    raise RuntimeError(
        "no DeepSeek or Qwen API key configured for --agent-chat counterpart agent"
    )


def build_counterpart_turn_prompt(
    *,
    history: Sequence[Mapping[str, object]],
    topic: str,
    exchange_index: int,
    total_exchanges: int,
    want_interrupt_followup: bool = False,
) -> list[dict[str, str]]:
    """Prompt a natural human QQ friend without rigid scripts or AI assistant stiffness."""

    system_prompt = (
        "你在参加一场真实QQ私聊，扮演和沈知栀同在读书/城市漫游群认识的普通同龄朋友（用‘我’的视角跟她聊天），"
        "你不是AI助手、不是采访者、也不是温柔体贴的心理咨询师。\n"
        "说话要求：\n"
        "1. 像普通大学生平时发QQ私聊：日常口语、长短随自然语境变化（有时一句短话，有时顺口发 1～2 条，每条不超过 35 字），"
        "自然连贯地接话，不必故意把每句砍成没头没尾的碎词或硬甩网络烂梗；平时句尾不加正式句号‘。’，也不要写括号动作描写（如（笑）/（揉眼睛）），少用 emoji 和‘……’。\n"
        "2. 严禁AI书面腔和哄人甜腻腔：不要说‘不是…而是…’‘不是说…只是…’‘综上所述’‘换句话说’‘值得一提的是’‘我完全理解你’‘哎你这委屈我懂’；"
        "也不要每轮都礼貌发问或当温柔倾听者，按普通熟人/朋友相处的分寸随口聊聊。\n"
        "3. 对话要连续：紧扣上一句她真实说过的话往下接，围绕同一件事多聊几句再自然拐到日常琐事（吃饭、赶工、出门、犯懒、吐槽）；"
        "如果她显得累、敷衍或有点小脾气，按真实普通朋友的反应自然接招。\n"
        "4. 只返回一个合法 JSON 对象，多条消息必须放进同一个 messages 数组里："
        '{"messages": ["短消息1", "短消息2"], "wait_seconds": 90'
        + (', "interrupt_followup": "突然想起忘了补充的短追发"' if want_interrupt_followup else "")
        + "}；其中 wait_seconds 为 20 到 240 的整数，表示这一轮发消息前经过了多少秒。"
    )
    payload: dict[str, object] = {
        "opening_topic": topic,
        "exchange": f"{exchange_index}/{total_exchanges}",
        "recent_history": list(history[-14:]),
    }
    if want_interrupt_followup:
        payload["special_instruction"] = (
            "本轮要模拟发完消息后半秒内自己突然想起忘了一件事，马上追加一条短追发到 interrupt_followup。"
        )
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(payload, ensure_ascii=False, separators=(",", ":"))},
    ]


def parse_agent_turn_response(
    raw: str,
    *,
    fallback_topic: str,
) -> tuple[list[str], int, str | None]:
    """Extract normalized friend messages, gap seconds, and optional interrupt follow-up."""

    text = str(raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    repaired = re.sub(r"\]\s*,\s*\[", ", ", text)
    parsed: object = None
    for candidate_text in (text, repaired):
        try:
            parsed = json.loads(candidate_text)
            break
        except (TypeError, ValueError):
            start = candidate_text.find("{")
            if start >= 0:
                try:
                    parsed, _ = json.JSONDecoder().raw_decode(candidate_text[start:])
                    break
                except ValueError:
                    parsed = None
    messages: list[str] = []
    wait_seconds = 75
    followup: str | None = None
    if isinstance(parsed, Mapping):
        raw_msgs = parsed.get("messages")
        if isinstance(raw_msgs, list):
            messages = [
                str(item).strip()
                for item in raw_msgs
                if isinstance(item, str) and str(item).strip()
            ][:2]
        raw_wait = parsed.get("wait_seconds")
        if isinstance(raw_wait, (int, float)) and not isinstance(raw_wait, bool):
            wait_seconds = max(15, min(600, int(raw_wait)))
        raw_follow = parsed.get("interrupt_followup")
        if isinstance(raw_follow, str) and raw_follow.strip():
            followup = raw_follow.strip()
    elif text and not text.lstrip().startswith("{"):
        messages = [line.strip() for line in text.splitlines() if line.strip()][:2]
    if not messages and "messages" in text:
        extracted = [
            item.strip()
            for item in re.findall(r'"((?:[^"\\]|\\.)+)"', text)
            if item.strip() not in {"messages", "wait_seconds", "interrupt_followup"}
        ]
        if extracted:
            messages = extracted[:2]
    if not messages:
        messages = [fallback_topic.strip() or "今天忙完啦？"]
    return messages, wait_seconds, followup


def compute_dialogue_hygiene_metrics(
    *,
    exchanges: Sequence[Mapping[str, object]],
    database: Path | None = None,
) -> dict[str, object]:
    """Summarize naturalness, slop-pattern counts, splitting, and sidecar style growth."""

    user_texts: list[str] = []
    role_texts: list[str] = []
    role_multi_bubble_turns = 0
    superseded_count = 0
    for item in exchanges:
        u = item.get("user_messages")
        if isinstance(u, Sequence) and not isinstance(u, (str, bytes)):
            user_texts.extend(str(x) for x in u if str(x).strip())
        statuses = item.get("statuses")
        if isinstance(statuses, Sequence):
            for st in statuses:
                if str(st) == "observed_only":
                    superseded_count += 1
        units = item.get("role_units")
        turn_role_texts: list[str] = []
        if isinstance(units, Sequence):
            for unit in units:
                if isinstance(unit, Mapping) and unit.get("kind") == "text":
                    body = str(unit.get("body") or "").strip()
                    if not body or re.fullmatch(r"\[CQ:[^\]]+\]", body):
                        continue
                    cleaned_voice = re.sub(
                        r"^\[CQ:voice\][（(][^（）()\n]{1,40}[）)]\s*",
                        "",
                        body,
                    ).strip()
                    role_texts.append(cleaned_voice or body)
                    turn_role_texts.append(cleaned_voice or body)
        if len(turn_role_texts) >= 2:
            role_multi_bubble_turns += 1

    style_habits_count: int | None = None
    jargon_count: int | None = None
    if database is not None:
        sidecar_path = Path(f"{database}.style_memory.sqlite")
        for db_candidate in (sidecar_path, database):
            if not db_candidate.exists():
                continue
            try:
                with sqlite3.connect(db_candidate) as conn:
                    tables = {
                        row[0]
                        for row in conn.execute(
                            "SELECT name FROM sqlite_master WHERE type='table'"
                        ).fetchall()
                    }
                    if "style_expression_habits" in tables and style_habits_count is None:
                        style_habits_count = int(
                            conn.execute("SELECT COUNT(*) FROM style_expression_habits").fetchone()[0]
                        )
                    if "counterpart_jargon" in tables and jargon_count is None:
                        jargon_count = int(
                            conn.execute("SELECT COUNT(*) FROM counterpart_jargon").fetchone()[0]
                        )
            except sqlite3.Error:
                continue

    return {
        "exchange_count": len(exchanges),
        "user_bubble_count": len(user_texts),
        "role_bubble_count": len(role_texts),
        "role_multi_bubble_turns": role_multi_bubble_turns,
        "role_slop_hits": sum(1 for t in role_texts if _SLOP_CHECK_RE.search(t)),
        "role_stage_action_hits": sum(
            1 for t in role_texts if _STAGE_ACTION_CHECK_RE.search(t)
        ),
        "role_avg_bubble_chars": (
            round(sum(len(t) for t in role_texts) / len(role_texts), 1)
            if role_texts
            else 0.0
        ),
        "user_slop_hits": sum(1 for t in user_texts if _SLOP_CHECK_RE.search(t)),
        "trailing_period_role_bubbles": sum(
            1 for t in role_texts if t.endswith("。") and not t.endswith("。。")
        ),
        "superseded_turns": superseded_count,
        "style_habits_count": style_habits_count,
        "jargon_count": jargon_count,
    }


async def _run(args: argparse.Namespace) -> None:
    database = args.database.resolve()
    if args.clone is not None:
        _clone_database(args.clone.resolve(), database)
    jsonl_path = getattr(args, "jsonl", None)
    recorder = JsonlTranscript(jsonl_path) if jsonl_path is not None else None
    background_units = int(getattr(args, "background_units", 0))
    disable_recall_embedding = bool(getattr(args, "disable_recall_embedding", False))
    fast_mode = bool(getattr(args, "fast", False))
    verify_replay = not bool(getattr(args, "no_verify_replay", False))
    start_at_raw = getattr(args, "start_at", None)
    initial_base = (
        datetime.fromisoformat(start_at_raw).astimezone(UTC)
        if start_at_raw
        else datetime.now(UTC)
    )
    sim_clock = SimClock(initial_base)
    delivery = ConsoleDelivery()
    env_files = getattr(args, "env_file", None)
    base_settings = Settings(
        database_path=database,
        PRIMARY_USER_ID=args.primary_user_id,
        **({"_env_file": tuple(env_files)} if env_files else {}),
    )
    settings_overrides: dict[str, object] = {}
    ext_src = base_settings.world_v2_external_perception_sidecar_path
    if ext_src is not None:
        ext_src_resolved = Path(ext_src).resolve()
        ext_isolated = Path(f"{database}.external_perception.sqlite")
        if ext_src_resolved != ext_isolated.resolve():
            if ext_src_resolved.exists():
                _backup_sqlite_file(ext_src_resolved, ext_isolated)
            settings_overrides["WORLD_V2_EXTERNAL_PERCEPTION_SIDECAR_PATH"] = ext_isolated
    bili_src = getattr(base_settings, "world_v2_bilibili_cache_db_path", None)
    if bili_src is not None:
        bili_src_resolved = Path(bili_src).resolve()
        bili_isolated = Path(f"{database}.bilibili_cache.sqlite")
        if bili_src_resolved != bili_isolated.resolve():
            if bili_src_resolved.exists():
                _backup_sqlite_file(bili_src_resolved, bili_isolated)
            settings_overrides["WORLD_V2_BILIBILI_CACHE_DB_PATH"] = str(bili_isolated)
    settings = (
        Settings(
            database_path=database,
            PRIMARY_USER_ID=args.primary_user_id,
            **settings_overrides,
            **({"_env_file": tuple(env_files)} if env_files else {}),
        )
        if settings_overrides
        else base_settings
    )
    resolved_recipient = str(args.recipient_id or "").strip()
    if not resolved_recipient:
        proactive_id = str(getattr(settings, "napcat_proactive_user_id", "") or "").strip()
        allowed_ids = getattr(settings, "napcat_allowed_private_user_ids", ()) or ()
        first_allowed = next((str(x).strip() for x in allowed_ids if str(x).strip()), "")
        resolved_recipient = proactive_id or first_allowed or "world-v2-console-user"
    args.recipient_id = resolved_recipient
    async def _fast_sleep(seconds: float) -> None:
        if seconds > 0:
            sim_clock.advance(timedelta(seconds=seconds))
        await asyncio.sleep(0)

    started = time.perf_counter()
    try:
        host = build_qq_c2c_host(
            settings=settings,
            recipient_id=args.recipient_id,
            bootstrap_at=sim_clock.now(),
            delivery=delivery,
            ingress_now=sim_clock.now,
            ingress_sleep=_fast_sleep if fast_mode else None,
            action_due_now=sim_clock.now,
            action_due_sleep=_fast_sleep if fast_mode else None,
            use_configured_recall_embedding=not disable_recall_embedding,
        )
    except Exception as exc:
        if recorder is not None:
            try:
                recorder.write(
                    build_session_failure_record(
                        finished_at=datetime.now(UTC), error=exc
                    )
                )
            finally:
                recorder.close()
        raise
    try:
        initial_projection = await read_live_projection(host)
        initial_logical_time = getattr(initial_projection, "logical_time", None)
        if initial_logical_time is not None:
            sim_clock.ensure_at_least(initial_logical_time)
    except Exception:
        pass
    session_started_at = datetime.now(UTC)
    providers = provider_session_summary(settings)
    print(
        f"READY database={database} clock={sim_clock.now().isoformat()} startup_ms={(time.perf_counter() - started) * 1000:.1f}",
        flush=True,
    )
    if recorder is not None:
        recorder.write(
            {
                "contract": TRANSCRIPT_CONTRACT,
                "record_type": "session_started",
                "started_at": session_started_at,
                "simulated_clock": sim_clock.now(),
                "database": database,
                "clone": args.clone,
                "primary_user_id": args.primary_user_id,
                "recipient_id": args.recipient_id,
                "provider": providers["character"],
                "providers": providers,
                "fast_mode": fast_mode,
                "recall_embedding_disabled": disable_recall_embedding,
                "memory_runtime_profile": host.memory_runtime_profile(),
                "settings_files": env_files or [Path(".env")],
                "evaluation_scope": "user_conversation_entrypoint",
                "input_mode": "user_text_only",
                "semantic_quality": "not_evaluated",
                "background_units": background_units,
            }
        )

    def _read_active_understandings(projection: object) -> tuple[object, ...]:
        inner_host = getattr(host, "_host", None)
        app = getattr(inner_host, "_application", None)
        ledger = getattr(app, "_ledger", None)
        store = getattr(app, "_life_content_store", None)
        if ledger is None or store is None:
            return ()
        try:
            reader = MemoryUnderstandingReader(
                ledger=ledger,
                content_store=store,
                actor_ref="agent:companion",
            )
            return reader.read(projection).active
        except Exception:
            return ()

    async def _collect_inspection() -> dict[str, object]:
        projection = await read_live_projection(host)
        wakes = await host.scheduler_wake_snapshot()
        understandings = _read_active_understandings(projection)
        return summarize_world_inspection(
            projection=projection,
            wakes=wakes,
            understandings=understandings,
        )

    async def _observability() -> tuple[dict[str, object] | None, dict[str, object] | None]:
        health: dict[str, object] | None = None
        evidence: dict[str, object] | None = None
        try:
            world_health = await host.world_health_diagnostics()
            health = json_safe(  # type: ignore[assignment]
                {
                    "world": world_health,
                    "usage_budget": host.usage_budget_health(),
                    "latency_samples": host.latency_samples(),
                    "external_perception": host.external_world_perception_health(),
                }
            )
        except Exception as exc:  # pragma: no cover - evidence must not hide a turn error
            health = {
                "observability_error": {
                    "type": type(exc).__name__,
                    "message": str(exc)[:2_000],
                }
            }
        try:
            evidence = await collect_evidence_snapshot(host, verify_replay=verify_replay)
        except Exception as exc:  # pragma: no cover - evidence error should not lose health
            evidence = {
                "replay_verified": False,
                "replay_matches_live": None,
                "evidence_error": f"{type(exc).__name__}: {str(exc)[:500]}",
            }
        return evidence, health

    last_usage_id = 0
    last_turn_rowid = 0
    last_mind_snapshot: dict[str, object] | None = None
    try:
        with sqlite3.connect(f"file:{database}?mode=ro", uri=True) as conn:
            u_max = conn.execute("SELECT COALESCE(MAX(id), 0) FROM world_v2_model_usage").fetchone()
            t_max = conn.execute(
                "SELECT COALESCE(MAX(rowid), 0) FROM world_v2_character_interior_turns"
            ).fetchone()
            last_usage_id = int(u_max[0]) if u_max else 0
            last_turn_rowid = int(t_max[0]) if t_max else 0
    except Exception:
        pass

    async def _drain_reply_beats(
        *, max_pacing_horizon_seconds: int = 25
    ) -> object | None:
        """Drain immediate and short-paced multi-bubble reply beats without skipping real `later` delays."""
        drain_result = await host.drain(
            max_action_units=16,
            max_background_units=background_units,
        )
        short_reply_kinds = {"reply", "followup", "sticker", "reaction", "typing"}
        for _ in range(12):
            proj = await read_live_projection(host)
            now_ts = sim_clock.now()
            horizon = now_ts + timedelta(seconds=max_pacing_horizon_seconds)
            due_candidates: list[datetime] = []
            for act in getattr(proj, "pending_actions", ()):
                kind = str(getattr(act, "kind", "") or "")
                state = str(getattr(act, "state", "") or "")
                nb = getattr(act, "not_before", None)
                if kind not in short_reply_kinds or state in {"settled", "completed", "cancelled", "failed"}:
                    continue
                if nb is None or nb <= now_ts:
                    due_candidates.append(now_ts)
                elif nb <= horizon:
                    due_candidates.append(nb)
            if not due_candidates:
                break
            next_due = min(due_candidates)
            if next_due > now_ts:
                sim_clock.ensure_at_least(next_due + timedelta(milliseconds=50))
            drain_result = await host.drain(
                max_action_units=8,
                max_background_units=0,
            )
            if not getattr(drain_result, "action_statuses", ()):
                break
        # Surface any genuinely delayed (>25s) pending actions honestly
        try:
            proj = await read_live_projection(host)
            now_ts = sim_clock.now()
            for act in getattr(proj, "pending_actions", ()):
                nb = getattr(act, "not_before", None)
                if nb is not None and nb > now_ts:
                    delta_s = int((nb - now_ts).total_seconds())
                    print(
                        f"PENDING_DELAYED> kind={getattr(act, 'kind', '?')} "
                        f"not_before={nb.isoformat()} (+{delta_s}s)",
                        flush=True,
                    )
        except Exception:
            pass
        return drain_result

    async def _process_turn(
        *,
        turn_index: int,
        message_id: str,
        user_text: str,
        recalled_message_id: str | None = None,
    ) -> tuple[object | None, object | None, tuple[tuple[str, str, str], ...], float, dict[str, object] | None]:
        nonlocal last_usage_id, last_turn_rowid, last_mind_snapshot
        before = len(delivery.sent)
        started_at = sim_clock.now()
        started_perf = time.perf_counter()
        result: object | None = None
        drain_result: object | None = None
        error: dict[str, object] | None = None
        try:
            if recalled_message_id is not None:
                result = await host.inbound_fragment(
                    QQIngressFragment(
                        source_event_id=f"qq-friend-recall:{recalled_message_id}",
                        recipient_id=args.recipient_id,
                        observed_at=started_at,
                        content_shape="text",
                        text=user_text,
                        reply_ref=f"qq-message:{recalled_message_id}",
                    )
                )
            else:
                result = await host.inbound_text(
                    message_id=message_id,
                    recipient_id=args.recipient_id,
                    text=user_text,
                    observed_at=started_at,
                )
            drain_result = await _drain_reply_beats()
        except Exception as exc:  # keep the failure visible and in the transcript
            error = {"type": type(exc).__name__, "message": str(exc)[:2_000]}
            print(f"ERROR> {error['type']}: {error['message']}", flush=True)
        finished_at = sim_clock.now()
        elapsed_ms = (time.perf_counter() - started_perf) * 1000
        visible = tuple(delivery.sent[before:])
        last_usage_id, last_turn_rowid, tele = _read_turn_telemetry(
            database, last_usage_id=last_usage_id, last_turn_rowid=last_turn_rowid
        )
        if isinstance(tele.get("mind"), dict):
            last_mind_snapshot = tele["mind"]
        evidence, health = await _observability()
        if recorder is not None:
            rec = build_chat_turn_record(
                turn_index=turn_index,
                message_id=message_id,
                user_text=user_text,
                started_at=started_at,
                finished_at=finished_at,
                result=result,
                drain_result=drain_result,
                visible=visible,
                evidence=evidence,
                health=health,
                error=error,
            )
            rec["telemetry"] = tele
            recorder.write(rec)
        _print_turn_telemetry(tele)
        return result, drain_result, visible, elapsed_ms, error

    async def _run_scheduler_step(
        *,
        target_delta: timedelta,
        wait_bg_units: int,
        label: str,
        max_ticks: int = 24,
    ) -> None:
        before = len(delivery.sent)
        started_perf = time.perf_counter()
        if target_delta > timedelta():
            try:
                initial_wakes = await host.scheduler_wake_snapshot()
                initial_logical = getattr(initial_wakes, "logical_time", None)
                if isinstance(initial_logical, datetime):
                    sim_clock.ensure_at_least(initial_logical)
            except Exception:
                pass
        raw_target = sim_clock.now() + target_delta
        ticks = 0
        last_drain: object | None = None
        step_errors: list[dict[str, object]] = []

        async def _tick_once() -> None:
            nonlocal ticks, last_drain
            ticks += 1
            try:
                last_drain = await host.scheduler_once(
                    observed_at=sim_clock.now(),
                    max_action_units=8,
                    max_background_units=wait_bg_units,
                )
            except Exception as exc:
                err = {"type": type(exc).__name__, "message": str(exc)[:2_000]}
                step_errors.append(err)
                print(f"ERROR> scheduler tick failed {err['type']}: {err['message']}", flush=True)

        hit_tick_limit = False
        stalled_ticks = 0
        if target_delta > timedelta():
            while ticks < max_ticks:
                wakes = await host.scheduler_wake_snapshot()
                logical_ts = getattr(wakes, "logical_time", None)
                if isinstance(logical_ts, datetime) and logical_ts >= raw_target:
                    break
                next_due = next_wait_due_after_cursor(
                    logical_time=logical_ts if isinstance(logical_ts, datetime) else None,
                    sim_now=sim_clock.now(),
                    target_time=raw_target,
                    dues=getattr(wakes, "dues", ()),
                )
                if next_due is None:
                    break
                sim_clock.ensure_at_least(next_due)
                await _tick_once()
                after_wakes = await host.scheduler_wake_snapshot()
                after_logical = getattr(after_wakes, "logical_time", None)
                drain_idle = (
                    last_drain is None
                    or (
                        not getattr(last_drain, "action_statuses", ())
                        and not getattr(last_drain, "background_statuses", ())
                    )
                )
                if after_logical == logical_ts and drain_idle:
                    stalled_ticks += 1
                    if stalled_ticks >= 2:
                        break
                else:
                    stalled_ticks = 0
            else:
                hit_tick_limit = True

        after_loop_wakes = await host.scheduler_wake_snapshot()
        final_logical = getattr(after_loop_wakes, "logical_time", None)
        need_final_tick = ticks == 0 or (
            target_delta > timedelta()
            and not hit_tick_limit
            and (not isinstance(final_logical, datetime) or final_logical < raw_target)
        )
        if need_final_tick:
            sim_clock.ensure_at_least(raw_target)
            await _tick_once()
            after_loop_wakes = await host.scheduler_wake_snapshot()
            final_logical = getattr(after_loop_wakes, "logical_time", None)

        partial = (
            target_delta > timedelta()
            and hit_tick_limit
            and isinstance(final_logical, datetime)
            and final_logical < raw_target
        )
        elapsed_ms = (time.perf_counter() - started_perf) * 1000
        visible = tuple(delivery.sent[before:])
        for kind, _recipient, body in visible:
            print(f"ROLE[{kind}]> {body}", flush=True)
        logical_part = (
            f" logical_time={final_logical.isoformat()}"
            if isinstance(final_logical, datetime)
            else ""
        )
        partial_part = (
            f" target={raw_target.isoformat()} partial=true" if partial else ""
        )
        print(
            f"META> {label} clock={sim_clock.now().isoformat()}{logical_part}"
            f" ticks={ticks} elapsed_ms={elapsed_ms:.1f} outputs={len(visible)}{partial_part}",
            flush=True,
        )
        if recorder is not None:
            evidence, health = await _observability()
            recorder.write(
                {
                    "contract": TRANSCRIPT_CONTRACT,
                    "record_type": "scheduler_step",
                    "label": label,
                    "simulated_clock": sim_clock.now(),
                    "logical_time": final_logical,
                    "target_clock": raw_target if target_delta > timedelta() else None,
                    "partial": partial,
                    "ticks": ticks,
                    "latency_ms": round(elapsed_ms, 3),
                    "role_units": [
                        {"kind": kind, "recipient_id": recipient_id, "body": body}
                        for kind, recipient_id, body in visible
                    ],
                    "drain": build_burst_drain_record(drain_result=last_drain),
                    "errors": step_errors,
                    "evidence": evidence,
                    "health": health,
                }
            )

    turn = 0
    last_user_message_id: str | None = None
    try:
        if getattr(args, "agent_chat", False):
            counterpart_model = build_counterpart_agent_model(
                settings,
                model_override=str(getattr(args, "agent_model", "") or ""),
            )
            total_exchanges = int(getattr(args, "agent_turns", 8))
            opening_topic = str(getattr(args, "agent_topic", "") or "").strip() or "刚忙完手头事，在QQ上顺口跟她闲聊几句"
            agent_temp = float(getattr(args, "agent_temperature", 1.2))
            interrupt_turn = int(getattr(args, "agent_interrupt_turn", 0))
            interrupt_delay_ms = max(50, int(getattr(args, "agent_interrupt_delay_ms", 450)))
            history: list[dict[str, str]] = _seed_recent_dialogue_history(database)
            exchanges: list[dict[str, object]] = []
            try:
                initial_summary = await _collect_inspection()
                for line in format_inspection_lines(initial_summary):
                    print(line, flush=True)
                for exchange_idx in range(1, total_exchanges + 1):
                    want_interrupt = exchange_idx == interrupt_turn
                    prompt_messages = build_counterpart_turn_prompt(
                        history=history,
                        topic=opening_topic,
                        exchange_index=exchange_idx,
                        total_exchanges=total_exchanges,
                        want_interrupt_followup=want_interrupt,
                    )
                    complete_json = getattr(counterpart_model, "complete_json", None)
                    raw_agent = await (
                        complete_json(prompt_messages, temperature=agent_temp)
                        if callable(complete_json)
                        else counterpart_model.complete(prompt_messages, temperature=agent_temp)
                    )
                    user_messages, wait_seconds, interrupt_followup = parse_agent_turn_response(
                        raw_agent,
                        fallback_topic=opening_topic,
                    )
                    if exchange_idx > 1:
                        sim_clock.advance(timedelta(seconds=wait_seconds))
                    before = len(delivery.sent)
                    started_perf = time.perf_counter()
                    sent_user_texts: list[str] = []
                    tasks: list[asyncio.Task[object]] = []
                    if want_interrupt:
                        followup_text = interrupt_followup or "等等刚才忘了补一句，你晚点还要出门吗"
                        turn += 1
                        msg1_id = f"world-v2-agent-{turn}-{time.time_ns()}"
                        last_user_message_id = msg1_id
                        t1_at = sim_clock.now()
                        sent_user_texts.append(user_messages[0])
                        print(f"\n[EXCHANGE {exchange_idx}/{total_exchanges} INTERRUPT_PROBE] clock={t1_at.isoformat()}", flush=True)
                        print(f"YOU[1]> {user_messages[0]}", flush=True)
                        tasks.append(
                            asyncio.create_task(
                                host.inbound_text(
                                    message_id=msg1_id,
                                    recipient_id=args.recipient_id,
                                    text=user_messages[0],
                                    observed_at=t1_at,
                                )
                            )
                        )
                        base_wait = 0.0 if fast_mode else float(settings.qq_message_batch_seconds)
                        await asyncio.sleep(base_wait + (interrupt_delay_ms / 1000.0))
                        sim_clock.advance(timedelta(seconds=2))
                        turn += 1
                        msg2_id = f"world-v2-agent-{turn}-{time.time_ns()}"
                        last_user_message_id = msg2_id
                        t2_at = sim_clock.now()
                        sent_user_texts.append(followup_text)
                        print(f"YOU[2/interrupt]> {followup_text}", flush=True)
                        tasks.append(
                            asyncio.create_task(
                                host.inbound_text(
                                    message_id=msg2_id,
                                    recipient_id=args.recipient_id,
                                    text=followup_text,
                                    observed_at=t2_at,
                                )
                            )
                        )
                    else:
                        t_start = sim_clock.now()
                        print(f"\n[EXCHANGE {exchange_idx}/{total_exchanges}] clock={t_start.isoformat()}", flush=True)
                        for b_idx, msg_text in enumerate(user_messages, start=1):
                            turn += 1
                            msg_id = f"world-v2-agent-{turn}-{time.time_ns()}"
                            last_user_message_id = msg_id
                            t_at = sim_clock.now()
                            sent_user_texts.append(msg_text)
                            label = f"YOU[{b_idx}]" if len(user_messages) > 1 else "YOU"
                            print(f"{label}> {msg_text}", flush=True)
                            tasks.append(
                                asyncio.create_task(
                                    host.inbound_text(
                                        message_id=msg_id,
                                        recipient_id=args.recipient_id,
                                        text=msg_text,
                                        observed_at=t_at,
                                    )
                                )
                            )
                            if b_idx < len(user_messages):
                                await asyncio.sleep(0.12 if fast_mode else min(0.25, float(args.burst_interval_seconds)))
                                sim_clock.advance(timedelta(seconds=1))
                    results = await asyncio.gather(*tasks, return_exceptions=True)
                    drain_result = await _drain_reply_beats()
                    elapsed_ms = (time.perf_counter() - started_perf) * 1000
                    visible = tuple(delivery.sent[before:])
                    for kind, _recipient, body in visible:
                        print(f"ROLE[{kind}]> {body}", flush=True)
                    last_usage_id, last_turn_rowid, tele = _read_turn_telemetry(
                        database, last_usage_id=last_usage_id, last_turn_rowid=last_turn_rowid
                    )
                    if isinstance(tele.get("mind"), dict):
                        last_mind_snapshot = tele["mind"]
                    _print_turn_telemetry(tele)
                    statuses = [
                        (f"error:{type(r).__name__}" if isinstance(r, BaseException) else getattr(r, "status", "unknown"))
                        for r in results
                    ]
                    deferred_refs = [
                        getattr(r, "deferred_refs", ())
                        for r in results
                        if not isinstance(r, BaseException) and getattr(r, "deferred_refs", ())
                    ]
                    print(
                        f"META> statuses={statuses} deferred={deferred_refs} "
                        f"elapsed_ms={elapsed_ms:.1f} outputs={len(visible)}",
                        flush=True,
                    )
                    for utext in sent_user_texts:
                        history.append({"speaker": "counterpart", "text": utext})
                    role_spoken = [body for kind, _r, body in visible if kind == "text" and str(body).strip()]
                    if role_spoken:
                        for rtext in role_spoken:
                            history.append({"speaker": "companion", "text": rtext})
                    elif visible:
                        history.append({"speaker": "companion", "text": "[发了个表情或动作]"})
                    else:
                        history.append({"speaker": "companion", "text": "[暂时没立即回复]"})

                    exchange_rec = {
                        "exchange_index": exchange_idx,
                        "interrupt_probe": want_interrupt,
                        "user_messages": sent_user_texts,
                        "statuses": statuses,
                        "deferred_refs": deferred_refs,
                        "role_units": [
                            {"kind": kind, "recipient_id": recipient_id, "body": body}
                            for kind, recipient_id, body in visible
                        ],
                        "drain": build_burst_drain_record(drain_result=drain_result),
                        "latency_ms": round(elapsed_ms, 3),
                    }
                    exchanges.append(exchange_rec)
                    if recorder is not None:
                        evidence, health = await _observability()
                        recorder.write(
                            {
                                "contract": TRANSCRIPT_CONTRACT,
                                "record_type": "agent_exchange",
                                "simulated_clock": sim_clock.now(),
                                **exchange_rec,
                                "evidence": evidence,
                                "health": health,
                            }
                        )
                    if exchange_idx in {1, total_exchanges} or exchange_idx % 3 == 0:
                        inspect_snap = await _collect_inspection()
                        for line in format_inspection_lines(inspect_snap):
                            print(line, flush=True)

                hygiene = compute_dialogue_hygiene_metrics(
                    exchanges=exchanges,
                    database=database,
                )
                print(f"HYGIENE> {json.dumps(hygiene, ensure_ascii=False)}", flush=True)
                if recorder is not None:
                    recorder.write(
                        {
                            "contract": TRANSCRIPT_CONTRACT,
                            "record_type": "agent_chat_summary",
                            "hygiene": hygiene,
                            "inspection": await _collect_inspection(),
                        }
                    )
            finally:
                aclose = getattr(counterpart_model, "aclose", None)
                if callable(aclose):
                    await aclose()
            return
        if args.burst_message:
            before = len(delivery.sent)
            started = time.perf_counter()
            tasks: list[asyncio.Task[object]] = []
            burst_users: list[dict[str, object]] = []
            for text in args.burst_message:
                turn += 1
                message_id = f"world-v2-console-{turn}-{time.time_ns()}"
                last_user_message_id = message_id
                observed_at = sim_clock.now()
                burst_users.append(
                    {
                        "text": text,
                        "turn_index": turn,
                        "message_id": message_id,
                        "observed_at": observed_at,
                    }
                )
                tasks.append(
                    asyncio.create_task(
                        host.inbound_text(
                            message_id=message_id,
                            recipient_id=args.recipient_id,
                            text=text,
                            observed_at=observed_at,
                        )
                    )
                )
                if args.burst_interval_seconds:
                    await asyncio.sleep(args.burst_interval_seconds)
            results = await asyncio.gather(*tasks, return_exceptions=True)
            drain_error: BaseException | None = None
            drain_result: object | None = None
            try:
                drain_result = await _drain_reply_beats()
            except Exception as exc:
                drain_error = exc
                print(f"ERROR> {type(exc).__name__}: {str(exc)[:2_000]}", flush=True)
            elapsed_ms = (time.perf_counter() - started) * 1000
            visible = delivery.sent[before:]
            for kind, _recipient, body in visible:
                print(f"ROLE[{kind}]> {body}", flush=True)
            last_usage_id, last_turn_rowid, tele = _read_turn_telemetry(
                database, last_usage_id=last_usage_id, last_turn_rowid=last_turn_rowid
            )
            _print_turn_telemetry(tele)
            result_records = build_burst_result_records(
                burst_users=burst_users, results=list(results)
            )
            print(
                "META> burst="
                f"{len(tasks)} statuses={[item['status'] for item in result_records]} "
                f"elapsed_ms={elapsed_ms:.1f} outputs={len(visible)}",
                flush=True,
            )
            if recorder is not None:
                evidence, health = await _observability()
                recorder.write(
                    {
                        "contract": TRANSCRIPT_CONTRACT,
                        "record_type": "burst",
                        "finished_at": datetime.now(UTC),
                        "latency_ms": round(elapsed_ms, 3),
                        "users": burst_users,
                        "results": result_records,
                        "role_units": [
                            {
                                "kind": kind,
                                "recipient_id": recipient_id,
                                "body": body,
                            }
                            for kind, recipient_id, body in visible
                        ],
                        "drain": build_burst_drain_record(
                            drain_result=drain_result, error=drain_error
                        ),
                        "evidence": evidence,
                        "health": health,
                    }
                )
            return
        while True:
            try:
                text = (await asyncio.to_thread(input, "YOU> ")).strip()
            except EOFError:
                break
            if not text:
                continue
            if text in {"/quit", "/exit"}:
                break
            if text == "/help":
                print(_REPL_HELP, flush=True)
                continue
            if text == "/inspect":
                summary = await _collect_inspection()
                for line in format_inspection_lines(summary):
                    print(line, flush=True)
                if recorder is not None:
                    recorder.write(
                        {
                            "contract": TRANSCRIPT_CONTRACT,
                            "record_type": "inspect",
                            "simulated_clock": sim_clock.now(),
                            "summary": summary,
                        }
                    )
                continue
            if text == "/mind":
                if last_mind_snapshot is None:
                    print("MIND> (no inbound turn recorded yet in this session)", flush=True)
                else:
                    print(
                        f"MIND_FULL> {json.dumps(last_mind_snapshot, ensure_ascii=False)}",
                        flush=True,
                    )
                print("TURN_DONE", flush=True)
                continue
            if text.startswith("/burst "):
                burst_items = [p.strip() for p in text[len("/burst "):].split("||") if p.strip()]
                if not burst_items:
                    print("ERROR> usage: /burst msg1 || msg2", flush=True)
                    print("TURN_DONE", flush=True)
                    continue
                before = len(delivery.sent)
                started_perf = time.perf_counter()
                burst_tasks: list[asyncio.Task[object]] = []
                base_burst_at = sim_clock.now()
                for b_idx, b_text in enumerate(burst_items, start=1):
                    turn += 1
                    b_id = f"world-v2-console-{turn}-{time.time_ns()}"
                    last_user_message_id = b_id
                    if fast_mode:
                        b_at = base_burst_at + timedelta(milliseconds=40 * (b_idx - 1))
                        sim_clock.ensure_at_least(b_at)
                    else:
                        b_at = sim_clock.now()
                    burst_tasks.append(
                        asyncio.create_task(
                            host.inbound_text(
                                message_id=b_id,
                                recipient_id=args.recipient_id,
                                text=b_text,
                                observed_at=b_at,
                            )
                        )
                    )
                    if b_idx < len(burst_items) and not fast_mode:
                        await asyncio.sleep(0.12)
                        sim_clock.advance(timedelta(milliseconds=80))
                b_results = await asyncio.gather(*burst_tasks, return_exceptions=True)
                await _drain_reply_beats()
                elapsed_ms = (time.perf_counter() - started_perf) * 1000
                visible = tuple(delivery.sent[before:])
                last_usage_id, last_turn_rowid, tele = _read_turn_telemetry(
                    database, last_usage_id=last_usage_id, last_turn_rowid=last_turn_rowid
                )
                if isinstance(tele.get("mind"), dict):
                    last_mind_snapshot = tele["mind"]
                for kind, _recipient, body in visible:
                    print(f"ROLE[{kind}]> {body}", flush=True)
                _print_turn_telemetry(tele)
                b_statuses = [
                    (f"error:{type(r).__name__}" if isinstance(r, BaseException) else getattr(r, "status", "unknown"))
                    for r in b_results
                ]
                print(
                    f"META> burst={len(burst_items)} statuses={b_statuses} "
                    f"elapsed_ms={elapsed_ms:.1f} outputs={len(visible)}",
                    flush=True,
                )
                print("TURN_DONE", flush=True)
                continue
            if text == "/wakes":
                wakes = await host.scheduler_wake_snapshot()
                print(f"WAKES> logical_time={json_safe(wakes.logical_time)}", flush=True)
                for due in wakes.dues:
                    print(
                        f"  wake[{due.kind}]: due={due.due_at.isoformat()} policy={due.wake_policy} reason={due.reason}",
                        flush=True,
                    )
                continue
            if text == "/replay":
                try:
                    snap = await asyncio.to_thread(_replay_snapshot, host)
                    print(
                        f"REPLAY> matches_live={snap.get('replay_matches_live')} "
                        f"events={snap.get('event_count')} semantic_hash={snap.get('semantic_hash')}",
                        flush=True,
                    )
                except Exception as exc:
                    print(f"REPLAY_ERROR> {type(exc).__name__}: {str(exc)[:1_000]}", flush=True)
                continue
            if text == "/tick" or text.startswith("/tick "):
                parts = text.split()
                try:
                    tick_bg = int(parts[1]) if len(parts) > 1 else max(background_units, 8)
                    if not 0 <= tick_bg <= 64:
                        raise ValueError("bg_units must be between 0 and 64")
                except ValueError as exc:
                    print(f"ERROR> {exc}", flush=True)
                    continue
                await _run_scheduler_step(
                    target_delta=timedelta(), wait_bg_units=tick_bg, label="tick"
                )
                print("TURN_DONE", flush=True)
                continue
            if text.startswith("/wait"):
                parts = text.split()
                if len(parts) < 2:
                    print(
                        "ERROR> usage: /wait <duration> [bg_units] [max_ticks]  (e.g. /wait 10m)",
                        flush=True,
                    )
                    print("TURN_DONE", flush=True)
                    continue
                try:
                    delta = parse_wait_duration(parts[1])
                    wait_bg = int(parts[2]) if len(parts) > 2 else max(background_units, 8)
                    if not 0 <= wait_bg <= 64:
                        raise ValueError("bg_units must be between 0 and 64")
                    max_ticks = int(parts[3]) if len(parts) > 3 else 24
                    if not 1 <= max_ticks <= 500:
                        raise ValueError("max_ticks must be between 1 and 500")
                except ValueError as exc:
                    print(f"ERROR> {exc}", flush=True)
                    print("TURN_DONE", flush=True)
                    continue
                await _run_scheduler_step(
                    target_delta=delta,
                    wait_bg_units=wait_bg,
                    label=f"wait({parts[1]})",
                    max_ticks=max_ticks,
                )
                print("TURN_DONE", flush=True)
                continue
            if text == "/recall-last" or text.startswith("/recall "):
                if text == "/recall-last":
                    target_id = last_user_message_id
                else:
                    target_id = text.split(maxsplit=1)[1].strip()
                if not target_id:
                    print("ERROR> no previous user message_id to recall", flush=True)
                    continue
                turn += 1
                msg_id = f"qq-friend-recall:{target_id}"
                result, _drain_result, visible, elapsed_ms, error = await _process_turn(
                    turn_index=turn,
                    message_id=msg_id,
                    user_text="[对方撤回了刚才发的一条消息]",
                    recalled_message_id=target_id,
                )
                for kind, _recipient, body in visible:
                    print(f"ROLE[{kind}]> {body}", flush=True)
                print(
                    f"META> recall={target_id} status={getattr(result, 'status', 'error')} "
                    f"elapsed_ms={elapsed_ms:.1f} outputs={len(visible)}",
                    flush=True,
                )
                print("TURN_DONE", flush=True)
                if error is not None:
                    continue
                continue
            turn += 1
            message_id = f"world-v2-console-{turn}-{time.time_ns()}"
            last_user_message_id = message_id
            result, _drain_result, visible, elapsed_ms, error = await _process_turn(
                turn_index=turn,
                message_id=message_id,
                user_text=text,
            )
            for kind, _recipient, body in visible:
                print(f"ROLE[{kind}]> {body}", flush=True)
            print(
                f"META> status={getattr(result, 'status', 'error')} elapsed_ms={elapsed_ms:.1f} "
                f"outputs={len(visible)}",
                flush=True,
            )
            print("TURN_DONE", flush=True)
            if error is not None:
                continue
    finally:
        if recorder is not None:
            try:
                evidence, health = await _observability()
                recorder.write(
                    {
                        "contract": TRANSCRIPT_CONTRACT,
                        "record_type": "session_closed",
                        "finished_at": datetime.now(UTC),
                        "simulated_clock": sim_clock.now(),
                        "turn_count": turn,
                        "evidence": evidence,
                        "health": health,
                    }
                )
            finally:
                recorder.close()
        await host.aclose()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--clone", type=Path)
    parser.add_argument("--env-file", type=Path, action="append", help="Explicit shared settings file(s), in precedence order; defaults to .env.")
    parser.add_argument("--primary-user-id", default="geoff")
    parser.add_argument(
        "--recipient-id",
        default="",
        help="QQ peer recipient ID (defaults to NAPCAT_PROACTIVE_USER_ID / allowed private ID from .env)",
    )
    parser.add_argument("--burst-message", action="append", default=[])
    parser.add_argument("--burst-interval-seconds", type=float, default=0.25)
    parser.add_argument(
        "--jsonl",
        type=Path,
        help="append session, turn, evidence, latency, usage, and error records to JSONL",
    )
    parser.add_argument(
        "--background-units",
        type=int,
        default=0,
        help="bounded background drain units after each manual turn (default: 0)",
    )
    parser.add_argument(
        "--disable-recall-embedding",
        action="store_true",
        help="disable configured semantic recall embedding for an isolated qualification run",
    )
    parser.add_argument(
        "--fast",
        action="store_true",
        help="skip UI/pacing sleeps on console ingress while keeping durable timestamps untouched",
    )
    parser.add_argument(
        "--start-at",
        help="optional ISO-8601 starting timestamp for the simulated UTC clock",
    )
    parser.add_argument(
        "--no-verify-replay",
        action="store_true",
        help="skip full export_replay_evidence() verification after every turn (recommended for large cloned snapshots)",
    )
    parser.add_argument(
        "--agent-chat",
        action="store_true",
        help="run an autonomous continuous LLM-to-role friend conversation over QQC2CHost",
    )
    parser.add_argument(
        "--agent-turns",
        type=int,
        default=8,
        help="number of conversational exchanges in --agent-chat mode (default: 8)",
    )
    parser.add_argument(
        "--agent-topic",
        default="刚忙完手头事，在QQ上顺口跟她闲聊，围绕日常作息、心情或身边小事自然聊下去",
        help="opening topic guidance for the simulated friend agent",
    )
    parser.add_argument(
        "--agent-temperature",
        type=float,
        default=1.0,
        help="sampling temperature for the simulated friend agent (default: 1.0)",
    )
    parser.add_argument(
        "--agent-interrupt-turn",
        type=int,
        default=0,
        help="optional 1-based exchange index to fire a mid-flight second message during LLM generation",
    )
    parser.add_argument(
        "--agent-interrupt-delay-ms",
        type=int,
        default=450,
        help="delay after inbound batching before firing the interrupting follow-up (default: 450ms)",
    )
    parser.add_argument(
        "--agent-model",
        default="",
        help="optional model ID override for the counterpart friend agent",
    )
    args = parser.parse_args()
    if not 0 <= args.background_units <= 64:
        parser.error("background units must be between 0 and 64")
    if args.agent_chat and not 1 <= args.agent_turns <= 30:
        parser.error("agent turns must be between 1 and 30")
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
