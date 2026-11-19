from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import importlib.util
import json
from pathlib import Path
import pytest

from companion_daemon.config import Settings

_SCRIPT = Path(__file__).parents[1] / "scripts" / "chat_with_world_v2.py"
_SPEC = importlib.util.spec_from_file_location("chat_with_world_v2_script", _SCRIPT)
assert _SPEC is not None and _SPEC.loader is not None
_MODULE = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(_MODULE)
build_chat_turn_record = _MODULE.build_chat_turn_record
build_burst_result_records = _MODULE.build_burst_result_records
build_burst_drain_record = _MODULE.build_burst_drain_record
build_session_failure_record = _MODULE.build_session_failure_record
json_safe = _MODULE.json_safe
ConsoleDelivery = _MODULE.ConsoleDelivery
SimClock = _MODULE.SimClock
format_inspection_lines = _MODULE.format_inspection_lines
parse_wait_duration = _MODULE.parse_wait_duration
provider_session_summary = _MODULE.provider_session_summary
summarize_world_inspection = _MODULE.summarize_world_inspection
read_live_projection = _MODULE.read_live_projection
collect_evidence_snapshot = _MODULE.collect_evidence_snapshot
next_wait_due_after_cursor = _MODULE.next_wait_due_after_cursor
build_counterpart_turn_prompt = _MODULE.build_counterpart_turn_prompt
parse_agent_turn_response = _MODULE.parse_agent_turn_response
compute_dialogue_hygiene_metrics = _MODULE.compute_dialogue_hygiene_metrics


@dataclass(frozen=True)
class _Value:
    name: str
    count: int


def test_json_safe_preserves_nested_observability_values() -> None:
    observed_at = datetime(2026, 8, 9, 12, 34, 56, tzinfo=UTC)

    value = json_safe(
        {
            "when": observed_at,
            "path": Path("scratch.sqlite"),
            "tuple": ("a", _Value("b", 2)),
        }
    )

    assert value == {
        "when": "2026-08-09T12:34:56+00:00",
        "path": "scratch.sqlite",
        "tuple": ["a", {"name": "b", "count": 2}],
    }
    json.dumps(value, ensure_ascii=False)


def test_build_chat_turn_record_keeps_user_role_latency_and_evidence() -> None:
    started = datetime(2026, 8, 9, 12, 0, tzinfo=UTC)
    finished = datetime(2026, 8, 9, 12, 0, 5, 123000, tzinfo=UTC)
    result = type("Result", (), {"status": "action_authorized", "action_id": "action:1"})()
    drain = type(
        "Drain",
        (),
        {"action_statuses": ("delivered",), "background_statuses": ("appraisal:accepted",)},
    )()

    record = build_chat_turn_record(
        turn_index=3,
        message_id="message:3",
        user_text="你好",
        started_at=started,
        finished_at=finished,
        result=result,
        drain_result=drain,
        visible=(
            ("text", "user", "你好呀"),
            ("sticker", "user", "sticker:1"),
        ),
        evidence={"cursor": {"sequence": 9}, "semantic_hash": "a" * 64},
        health={"status": "healthy"},
    )

    assert record["record_type"] == "turn"
    assert record["turn_index"] == 3
    assert record["user"] == {"message_id": "message:3", "text": "你好"}
    assert record["role_units"] == [
        {"kind": "text", "recipient_id": "user", "body": "你好呀"},
        {"kind": "sticker", "recipient_id": "user", "body": "sticker:1"},
    ]
    assert record["latency_ms"] == 5123.0
    assert record["result"] == {"status": "action_authorized", "action_id": "action:1"}
    assert record["drain"] == {
        "action_statuses": ["delivered"],
        "background_statuses": ["appraisal:accepted"],
    }
    assert record["evidence"]["semantic_hash"] == "a" * 64


def test_burst_records_keep_message_ids_when_one_task_fails() -> None:
    users = [
        {"turn_index": 1, "message_id": "message:1", "text": "一"},
        {"turn_index": 2, "message_id": "message:2", "text": "二"},
    ]
    result = type("Result", (), {"status": "action_authorized", "action_id": "action:1"})()

    records = build_burst_result_records(
        burst_users=users,
        results=[result, RuntimeError("provider timeout")],
    )

    assert records == [
        {
            "turn_index": 1,
            "message_id": "message:1",
            "status": "action_authorized",
            "action_id": "action:1",
        },
        {
            "turn_index": 2,
            "message_id": "message:2",
            "status": "error",
            "error": {"type": "RuntimeError", "message": "provider timeout"},
        },
    ]


def test_session_failure_record_is_json_safe_and_does_not_hide_error() -> None:
    record = build_session_failure_record(
        finished_at=datetime(2026, 8, 9, 12, 0, tzinfo=UTC),
        error=ValueError("database is unavailable"),
    )

    assert record["record_type"] == "session_failed"
    assert record["error"] == {
        "type": "ValueError",
        "message": "database is unavailable",
    }
    json.dumps(json_safe(record), ensure_ascii=False)


def test_burst_drain_record_preserves_drain_failure() -> None:
    record = build_burst_drain_record(
        drain_result=None, error=RuntimeError("drain failed")
    )

    assert record == {
        "status": "error",
        "error": {"type": "RuntimeError", "message": "drain failed"},
    }


@pytest.mark.asyncio
async def test_console_delivery_supports_image_recall_and_get_message() -> None:
    delivery = ConsoleDelivery()
    sent = await delivery.send_text("user:1", "刚发错一句")
    msg_id = sent["data"]["message_id"]
    lookup = await delivery.get_message("user:1", message_id=msg_id)
    assert lookup["status"] == "ok" and lookup["retcode"] == 0

    recalled = await delivery.delete_message("user:1", message_id=msg_id)
    assert recalled["status"] == "ok" and recalled["retcode"] == 0
    assert (await delivery.get_message("user:1", message_id=msg_id))["retcode"] != 0

    img = await delivery.send_image_message("user:1", image_path=Path("/tmp/test.png"))
    assert img["status"] == "ok"
    assert [kind for kind, _r, _b in delivery.sent] == ["text", "recall", "image"]


def test_parse_wait_duration_and_sim_clock() -> None:
    assert parse_wait_duration("45s") == timedelta(seconds=45)
    assert parse_wait_duration("10m") == timedelta(minutes=10)
    assert parse_wait_duration("2h") == timedelta(hours=2)
    assert parse_wait_duration("1d") == timedelta(days=1)
    assert parse_wait_duration("30") == timedelta(seconds=30)
    with pytest.raises(ValueError):
        parse_wait_duration("0s")
    with pytest.raises(ValueError):
        parse_wait_duration("abc")

    base = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    clock = SimClock(base)
    clock.advance(timedelta(minutes=15))
    assert clock.now() >= base + timedelta(minutes=15)
    clock.ensure_at_least(base + timedelta(hours=1))
    assert clock.now() >= base + timedelta(hours=1)
    with pytest.raises(ValueError):
        clock.advance(timedelta(seconds=-1))


def test_provider_session_summary_reflects_active_providers_without_secrets() -> None:
    settings = Settings(
        _env_file=None,
        WORLD_V2_CHARACTER_PROVIDER="qwen",
        WORLD_V2_CHARACTER_MODEL="qwen3.5-plus",
        WORLD_V2_CHARACTER_TEMPERATURE=1.3,
        QWEN_API_KEY="secret-qwen-key",
        WORLD_V2_BACKGROUND_PROVIDER="glm",
        WORLD_V2_BACKGROUND_MODEL="GLM-5.3-Flash",
        WORLD_V2_BACKGROUND_API_KEY="secret-glm-key",
    )
    summary = provider_session_summary(settings)
    serialized = json.dumps(summary, ensure_ascii=False)
    assert "secret-qwen-key" not in serialized
    assert "secret-glm-key" not in serialized
    assert summary["character"]["provider"] == "qwen"
    assert summary["character"]["model"] == "qwen3.5-plus"
    assert summary["character"]["temperature"] == 1.3
    assert summary["character"]["api_key_configured"] is True
    assert summary["background"]["provider"] == "glm"
    assert summary["background"]["model"] == "GLM-5.3-Flash"


def test_summarize_world_inspection_and_format_lines() -> None:
    t0 = datetime(2026, 11, 14, 12, 0, tzinfo=UTC)
    rel = type("Rel", (), {"subject_ref": "user:geoff", "stage": "friend", "temperature": "warm", "variables": {"closeness_bp": 1800}})()
    aff = type("Aff", (), {"episode_id": "ep:1", "status": "active", "opened_at": t0, "components": [type("C", (), {"dimension": "joy", "intensity_bp": 4000, "residue_bp": 500})()]})()
    plan = type("Plan", (), {"plan_id": "p:1", "activity_kind": "逛超市", "status": "planned", "scheduled_window": None, "importance_bp": 5000})()
    u1 = type("U", (), {"facet": "open_curiosity", "summary": "好奇他新项目。", "confidence_bp": 7000})()
    wakes = type("Wakes", (), {"dues": [type("Due", (), {"kind": "social.initiative.cadence", "due_at": t0 + timedelta(hours=1), "reason": "cadence"})()]})()
    proj = type(
        "Proj",
        (),
        {
            "logical_time": t0,
            "world_revision": 42,
            "ledger_sequence": 99,
            "relationship_states": (rel,),
            "relationship_signals": (),
            "affect_episodes": (aff,),
            "plans": (plan,),
            "pending_actions": (),
        },
    )()

    summary = summarize_world_inspection(projection=proj, wakes=wakes, understandings=(u1,))
    lines = format_inspection_lines(summary)
    text = "\n".join(lines)
    assert "stage=friend" in text
    assert "open_curiosity" in text
    assert "逛超市" in text
    assert "social.initiative.cadence" in text


@pytest.mark.asyncio
async def test_read_live_projection_and_collect_evidence_snapshot() -> None:
    proj = type(
        "Proj",
        (),
        {
            "world_id": "world:test",
            "world_revision": 12,
            "deliberation_revision": 15,
            "ledger_sequence": 44,
            "actions": ("a", "b"),
            "semantic_hash": "hash-live",
        },
    )()

    class _InnerHost:
        async def action_due_projection(self) -> object:
            return proj

    class _OuterHost:
        _host = _InnerHost()

        def export_replay_evidence(self) -> object:
            raise RuntimeError("replay mismatch")

    host = _OuterHost()
    live = await read_live_projection(host)
    assert live is proj

    fast_snap = await collect_evidence_snapshot(host, verify_replay=False)
    assert fast_snap["world_id"] == "world:test"
    assert fast_snap["event_count"] == 44
    assert fast_snap["action_count"] == 2
    assert fast_snap["replay_verified"] is False
    assert fast_snap["replay_matches_live"] is None

    fallback_snap = await collect_evidence_snapshot(host, verify_replay=True)
    assert fallback_snap["semantic_hash"] == "hash-live"
    assert fallback_snap["replay_verified"] is False
    assert fallback_snap["replay_matches_live"] is False
    assert "RuntimeError: replay mismatch" in str(fallback_snap["replay_error"])


def test_next_wait_due_after_cursor_tracks_logical_time() -> None:
    logical = datetime(2026, 11, 14, 10, 24, 21, tzinfo=UTC)
    sim_now = logical + timedelta(minutes=25)
    target = sim_now + timedelta(minutes=20)
    dues = [
        type("Due", (), {"due_at": logical - timedelta(minutes=1)})(),
        type("Due", (), {"due_at": logical + timedelta(minutes=2)})(),
        type("Due", (), {"due_at": logical + timedelta(minutes=30)})(),
        type("Due", (), {"due_at": target + timedelta(minutes=5)})(),
    ]

    assert next_wait_due_after_cursor(
        logical_time=logical,
        sim_now=sim_now,
        target_time=target,
        dues=dues,
    ) == logical + timedelta(minutes=2)

    assert next_wait_due_after_cursor(
        logical_time=None,
        sim_now=sim_now,
        target_time=target,
        dues=dues,
    ) == logical + timedelta(minutes=30)


def test_agent_chat_prompt_parser_and_hygiene_metrics() -> None:
    prompt = build_counterpart_turn_prompt(
        history=[{"speaker": "companion", "text": "刚忙完准备去吃晚饭"}],
        topic="聊聊晚饭和作息",
        exchange_index=2,
        total_exchanges=8,
        want_interrupt_followup=True,
    )
    assert len(prompt) == 2
    assert "interrupt_followup" in prompt[0]["content"]

    msgs, wait_s, follow = parse_agent_turn_response(
        '```json\n{"messages": ["这么巧，我也在找吃的", "你打算吃啥"], "wait_seconds": 45, "interrupt_followup": "等等别点辣的"}\n```',
        fallback_topic="晚安",
    )
    assert msgs == ["这么巧，我也在找吃的", "你打算吃啥"]
    assert wait_s == 45
    assert follow == "等等别点辣的"

    repaired_msgs, repaired_wait, _ = parse_agent_turn_response(
        '{"messages":["我的早就泡开了"],["谁先睡谁赢"],"wait_seconds":38}',
        fallback_topic="晚安",
    )
    assert repaired_msgs == ["我的早就泡开了", "谁先睡谁赢"]
    assert repaired_wait == 38

    hygiene = compute_dialogue_hygiene_metrics(
        exchanges=[
            {
                "user_messages": ["吃啥"],
                "statuses": ["action_authorized"],
                "role_units": [
                    {"kind": "text", "body": "刚煮了点面"},
                    {"kind": "text", "body": "你吃了吗？"},
                ],
            },
            {
                "user_messages": ["还没", "突然想起来忘了买鸡蛋"],
                "statuses": ["observed_only", "action_authorized"],
                "role_units": [
                    {"kind": "text", "body": "[CQ:voice]（语气轻松）那你先泡杯热奶"},
                    {"kind": "text", "body": "[CQ:face:21]"},
                    {"kind": "text", "body": "这不是你的问题，而是天气太冷。"},
                ],
            },
        ]
    )
    assert hygiene["exchange_count"] == 2
    assert hygiene["role_bubble_count"] == 4
    assert hygiene["role_multi_bubble_turns"] == 2
    assert hygiene["role_slop_hits"] == 1
    assert hygiene["role_stage_action_hits"] == 0
    assert hygiene["trailing_period_role_bubbles"] == 1
    assert hygiene["superseded_turns"] == 1


@pytest.mark.asyncio
async def test_console_delivery_send_poke_and_clone_database_copies_sidecars(tmp_path: Path) -> None:
    import sqlite3
    from scripts.chat_with_world_v2 import _clone_database

    delivery = ConsoleDelivery()
    res = await delivery.send_poke("2759284998")
    assert res["status"] == "ok"
    assert delivery.sent[-1] == ("poke", "2759284998", "[poke]")

    src = tmp_path / "src.sqlite"
    src_style = Path(f"{src}.style_memory.sqlite")
    src_sub = Path(f"{src}.subscription.sqlite")
    for p, tbl in ((src, "main_t"), (src_style, "style_t"), (src_sub, "sub_t")):
        with sqlite3.connect(p) as conn:
            conn.execute(f"CREATE TABLE {tbl} (v TEXT)")
            conn.execute(f"INSERT INTO {tbl} VALUES (?)", (tbl,))

    dst = tmp_path / "dst.sqlite"
    _clone_database(src, dst)
    assert dst.exists()
    assert Path(f"{dst}.style_memory.sqlite").exists()
    assert Path(f"{dst}.subscription.sqlite").exists()
    with sqlite3.connect(Path(f"{dst}.style_memory.sqlite")) as conn:
        assert conn.execute("SELECT v FROM style_t").fetchone() == ("style_t",)


def test_read_turn_telemetry_reads_state_column_and_usage(tmp_path: Path) -> None:
    import json
    import sqlite3
    from scripts.chat_with_world_v2 import _read_turn_telemetry

    db = tmp_path / "tele.sqlite"
    with sqlite3.connect(db) as conn:
        conn.execute(
            """
            CREATE TABLE world_v2_model_usage (
                id INTEGER PRIMARY KEY, purpose TEXT, model TEXT, status TEXT,
                prompt_tokens INTEGER, completion_tokens INTEGER,
                cache_hit_tokens INTEGER, cache_miss_tokens INTEGER,
                cost_cny REAL, latency_ms REAL
            )
            """
        )
        conn.execute(
            "INSERT INTO world_v2_model_usage VALUES (1, 'inbound_turn', 'deepseek-chat', 'succeeded', 30000, 150, 27000, 3000, 0.004, 2100.5)"
        )
        conn.execute(
            """
            CREATE TABLE world_v2_character_interior_turns (
                purpose TEXT, state TEXT, terminal_result_json TEXT
            )
            """
        )
        payload = {
            "status": "decided",
            "failure_code": None,
            "decision": {
                "output_record": {
                    "output": {
                        "raw_proposal": {
                            "brief_rationale": "刚看到消息",
                            "timing_choice": "immediate",
                            "private_turn_state": {"inner_state_summary": "在宿舍歇着"},
                            "proposed_changes": [],
                        }
                    }
                }
            },
        }
        conn.execute(
            "INSERT INTO world_v2_character_interior_turns VALUES ('inbound_turn', 'terminal', ?)",
            (json.dumps(payload, ensure_ascii=False),),
        )

    u_id, t_id, tele = _read_turn_telemetry(db, last_usage_id=0, last_turn_rowid=0)
    assert u_id == 1
    assert t_id == 1
    assert tele["usage"][0]["hit_pct"] == 90.0
    assert tele["mind"]["my_state"] == "刚看到消息"
    assert tele["mind"]["status"] == "decided"
