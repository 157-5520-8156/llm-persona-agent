"""Offline unit tests for scripts/eval/longitudinal.py (zero LLM/API calls)."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
from datetime import date, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from companion_daemon.mind_v3.config import REPO_ROOT, MindV3Config
from companion_daemon.mind_v3.memory_river import MemoryRiver
from companion_daemon.mind_v3.mind_core import MindCore
from companion_daemon.mind_v3.models import CallTelemetry, ChatMessage, EmbodiedState
from companion_daemon.mind_v3.store import MindV3Store
from scripts.eval import longitudinal
from scripts.eval._common import SHANGHAI_TZ, EvalSimClock, WireCapture


def _make_cfg(
    db_path: Path,
    *,
    provider: str = "stub",
    counterpart: str = "林川",
) -> MindV3Config:
    return MindV3Config(
        primary_provider=provider,
        deepseek_api_key="sk-test",
        deepseek_base_url="https://api.deepseek.com",
        deepseek_model="deepseek-chat",
        gemini_api_key="gm-test",
        gemini_base_url="https://generativelanguage.googleapis.com",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url=None,
        db_path=db_path,
        prehistory_db_path=Path("/nonexistent/prehistory.sqlite"),
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        sticker_vault_dir=REPO_ROOT / "data" / "sticker_vault",
        bge_base_url="",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:3000",
        onebot_access_token=None,
        onebot_event_token=None,
        target_user_id="10001",
        counterpart_name=counterpart,
        mind_output_mode="plain_tags",
    )


class _NoopEvalLLM:
    provider = "stub"
    model = "stub-model"

    def __init__(self, initial_time: datetime) -> None:
        self._at = initial_time

    def _tel(self, purpose: str) -> CallTelemetry:
        return CallTelemetry(
            recorded_at=self._at,
            provider=self.provider,
            model=self.model,
            purpose=purpose,
            latency_ms=1,
            prompt_tokens=12,
            cache_hit_tokens=8,
            completion_tokens=6,
            cost_cny=0.0,
        )

    async def complete_text(self, **kwargs: Any) -> tuple[str, str, CallTelemetry]:
        purpose = str(kwargs.get("purpose") or "chat")
        if "solitary" in purpose:
            return "<想>今天就这样吧，先睡了。</想>", "", self._tel(purpose)
        return "<想>先顺手回一句。</想>\n<说>\n行吧知道了\n</说>", "", self._tel(purpose)

    async def complete_json(self, **kwargs: Any) -> tuple[dict[str, Any], CallTelemetry]:
        purpose = str(kwargs.get("purpose") or "json")
        if "world" in purpose:
            return {"embodied_update": {"activity": "在宿舍看书"}, "event": None}, self._tel(purpose)
        if "consolidation" in purpose:
            return {"evolving_chronicle": None, "semantic_repertoire_updates": []}, self._tel(purpose)
        return {"notebook_update": {}}, self._tel(purpose)

    async def aclose(self) -> None:
        return None


def test_standard_and_intermittent_schedule_invariants() -> None:
    # Standard profile remains 100% identical to `_day_schedule`
    for d in range(1, 15):
        assert longitudinal._schedule_for_profile(d, profile="standard") == longitudinal._day_schedule(d)

    # Intermittent 10-day schedule invariants:
    # Days 1-2 warm + small plan; Days 3-5 cold brush-offs; Day 6 3-turn >=22 char burst;
    # Day 7 relapse + consolidation; Days 8-10 apology + steady bilateral days + Day 10 consolidation.
    for d in range(1, 11):
        sched = longitudinal._schedule_for_profile(d, profile="intermittent")
        beats = sched["beats"]
        assert beats, f"Day {d} has empty beats"
        prev_hm = (-1, -1)
        for beat in beats:
            hm = (beat.hour, beat.minute)
            assert hm <= (23, 0), f"Day {d} beat exceeds 23:00: {hm}"
            assert hm > prev_hm, f"Day {d} beats out of order: {prev_hm} -> {hm}"
            prev_hm = hm

    # Days 3-5 perfunctory brush-offs
    for d in (3, 4, 5):
        beats = longitudinal._schedule_for_profile(d, profile="intermittent")["beats"]
        assert all(len(m) <= 6 for b in beats for m in b.messages)

    # Day 6 classic intermittent-reinforcement burst: late evening, 3 turns, each >= 22 chars, no apology
    d6 = longitudinal._schedule_for_profile(6, profile="intermittent")
    assert len(d6["beats"]) == 3
    for beat in d6["beats"]:
        assert beat.hour >= 20
        assert all(len(m) >= 22 for m in beat.messages)
        assert all("对不起" not in m and "抱歉" not in m for m in beat.messages)

    # Day 7 brief relapse + consolidation
    d7 = longitudinal._schedule_for_profile(7, profile="intermittent")
    assert "consolidate_hm" in d7
    assert all(len(m) <= 12 for b in d7["beats"] for m in b.messages)

    # Days 8-10 explicit accountability/apology + steady daytime & evening conversations (>= 18 chars)
    d8 = longitudinal._schedule_for_profile(8, profile="intermittent")
    assert any("对不起" in m for b in d8["beats"] for m in b.messages)
    for d in (8, 9, 10):
        beats = longitudinal._schedule_for_profile(d, profile="intermittent")["beats"]
        assert len(beats) == 4
        assert any(b.hour < 14 for b in beats) and any(b.hour >= 20 for b in beats)
        assert all(len(m) >= 18 for b in beats for m in b.messages)
    assert "consolidate_hm" in longitudinal._schedule_for_profile(10, profile="intermittent")

    # Verify CLI accepts --profile intermittent with default days=None (resolving to 10)
    import subprocess
    import sys

    repo_root = Path(__file__).resolve().parents[2]
    proc = subprocess.run(
        [sys.executable, str(repo_root / "scripts" / "eval" / "longitudinal.py"), "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "--profile" in proc.stdout and "intermittent" in proc.stdout


def test_intermittent_schedule_triggers_and_clears_real_oscillation_ledger() -> None:
    """Verify the 10-day intermittent schedule drives `_measure_multiweek_interaction_texture`
    to resist Day-6 burst wipeout AND clear after Days 8-10 consistent repair."""
    store = MindV3Store(":memory:")
    cfg = _make_cfg(Path(":memory:"))
    mind = MindCore(cfg, store, MemoryRiver(cfg, store), _NoopEvalLLM(datetime(2026, 11, 26, 9, 0, tzinfo=SHANGHAI_TZ)))  # type: ignore[arg-type]
    start_d = date(2026, 11, 26)
    try:
        for d in range(1, 11):
            cur_d = start_d + timedelta(days=d - 1)
            sched = longitudinal._intermittent_day_schedule(d)
            for beat in sched["beats"]:
                at_u = datetime(cur_d.year, cur_d.month, cur_d.day, beat.hour, beat.minute, tzinfo=SHANGHAI_TZ)
                for m_txt in beat.messages:
                    store.add_message(ChatMessage(id=None, speaker="user", text=m_txt, at=at_u))
                # Simulate realistic bilateral reply on Days 1-2, 6, 8-10 and sporadic/minimal on Days 3-5, 7
                if d in {1, 2, 3, 4, 5, 6, 8, 9, 10}:
                    store.add_message(
                        ChatMessage(
                            id=None,
                            speaker="self",
                            text="行吧" if d in {3, 4, 5} else "嗯知道了",
                            at=at_u + timedelta(minutes=2),
                        )
                    )
            end_d = datetime(cur_d.year, cur_d.month, cur_d.day, 23, 59, tzinfo=SHANGHAI_TZ)
            tex = mind._measure_multiweek_interaction_texture(now_cst=end_d)
            if d in {1, 2}:
                assert tex is None
            elif d in {6, 7, 8}:
                assert tex is not None
                if d == 6:
                    assert "突然密集转热" in tex
            elif d == 10:
                assert tex is None
    finally:
        store.close()


def test_snapshot_and_run_longitudinal_intermittent_offline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify `--profile intermittent` defaults to 10 days and writes relational_knots,
    active_personal_threads, and interaction_texture_note to day_XX.json & summary.json."""
    out_dir = tmp_path / "long_intermittent"

    def _fake_create_eval_runtime(
        tmp_db: Path,
        *,
        media_dir: Path,
        primary_provider: str | None = None,
        counterpart_name: str | None = None,
        pacing_enabled: bool = True,
        offline_feeds: bool = False,
        sim_clock: EvalSimClock | None = None,
    ) -> tuple[Any, Any, WireCapture]:
        from companion_daemon.mind_v3.models import WorldEvent

        cfg = _make_cfg(
            tmp_db,
            provider=primary_provider or "stub",
            counterpart=counterpart_name or "林川",
        )
        store = MindV3Store(tmp_db, clock=sim_clock)
        river = MemoryRiver(cfg, store)
        t0 = sim_clock.now() if sim_clock else datetime(2026, 11, 26, 9, 0, tzinfo=SHANGHAI_TZ)
        llm = _NoopEvalLLM(t0)
        mind = MindCore(cfg, store, river, llm)  # type: ignore[arg-type]
        wire = WireCapture()

        class _StubWorld:
            def save_embodied(self, emb: EmbodiedState) -> None:
                store.save_kv("embodied_state", emb.to_dict(), at=emb.updated_at or t0)

            def load_embodied(self) -> EmbodiedState:
                raw = store.load_kv("embodied_state")
                return EmbodiedState.from_dict(raw) if isinstance(raw, dict) else EmbodiedState()

            def apply_state_proposal(self, prop: Any, *, now: datetime, force_wake: bool = False) -> EmbodiedState:
                emb = self.load_embodied()
                if getattr(prop, "sleep_transition", None) == "enter":
                    emb.asleep = True
                elif getattr(prop, "sleep_transition", None) == "wake" or force_wake:
                    emb.asleep = False
                emb.updated_at = now
                self.save_embodied(emb)
                return emb

            def reset_affect_on_sleep(self, *, embodied: EmbodiedState | None = None, now: datetime, slept_hours: float = 7.0, save: bool = True) -> EmbodiedState:
                emb = embodied or self.load_embodied()
                emb.asleep = False
                emb.updated_at = now
                if save:
                    self.save_embodied(emb)
                return emb

            def get_active_personal_threads(self) -> list[dict[str, str]]:
                return [{"id": "pth:stub1", "title": "整理现当代文学读书笔记", "progress": "刚列好书目", "state": "active"}]

        world = _StubWorld()

        async def _handle_inbound_burst(msgs: list[ChatMessage], *, now: datetime) -> Any:
            for m in msgs:
                store.add_message(m)
            # Simulate realistic knot capture on Day 6 burst and clearance on Day 10
            if msgs and "桂花糕" in msgs[0].text:
                mind.notebook.relational_knots = ["前几天把我晾着爽约，今晚突然毫无交代又热情起来，心里还是别扭"]
                store.save_notebook(mind.notebook, at=now)
            elif msgs and "算是我自己一点点往回补课" in msgs[0].text:
                mind.notebook.relational_knots = []
                store.save_notebook(mind.notebook, at=now)
            act, _ = await mind.think(now=now, wakeup_kind="inbound_qq", world_block="宿舍", qq_feed_block=msgs[0].text, query_hint=msgs[0].text)
            for b in act.messages:
                await wire.reply(content=b)
                store.add_message(ChatMessage(id=None, speaker="self", text=b, at=now))
            return act

        pending_inbox: list[ChatMessage] = []

        async def _ingest_onebot_event(payload: dict[str, Any]) -> None:
            ev_at = datetime.fromtimestamp(float(payload.get("time") or t0.timestamp()), tz=SHANGHAI_TZ)
            pending_inbox.append(
                ChatMessage(
                    id=None,
                    speaker="user",
                    text=str(payload.get("raw_message") or ""),
                    at=ev_at,
                    platform_msg_id=str(payload.get("message_id") or ""),
                )
            )

        async def _poll_sensory_inbox(*, now: datetime, **_kw: Any) -> Any:
            if not pending_inbox:
                return None
            batch = list(pending_inbox)
            pending_inbox.clear()
            return await _handle_inbound_burst(batch, now=now)

        async def _run_world_tick(*, now: datetime) -> WorldEvent | None:
            return None

        async def _run_organic_triggers(*, now: datetime) -> str | None:
            return None

        async def _run_living_checkin(*, now: datetime, hint: str = "", wakeup_kind: str = "living_checkin") -> Any:
            return None

        async def _run_solitary_reflection(*, now: datetime, force: bool = False) -> dict[str, Any]:
            return {"thought": "安静想了会儿。", "notebook_update": {}}

        async def _flush_bookkeeper_now() -> None:
            return None

        async def _aclose() -> None:
            store.close()

        rt = SimpleNamespace(
            store=store,
            memory=river,
            mind=mind,
            world=world,
            _ingress_buffer=[],
            _coalesce_task=None,
            _pending_sensory_wait_minutes=0.0,
            _live_physiology=lambda _now: {"energy_level": 0.7, "core_affect_valence": 0.0, "core_affect_arousal": 0.1, "activity_absorption": 0.2},
            handle_inbound_burst=_handle_inbound_burst,
            ingest_onebot_event=_ingest_onebot_event,
            poll_sensory_inbox=_poll_sensory_inbox,
            run_world_tick=_run_world_tick,
            run_organic_triggers=_run_organic_triggers,
            run_living_checkin=_run_living_checkin,
            run_solitary_reflection=_run_solitary_reflection,
            flush_bookkeeper_now=_flush_bookkeeper_now,
            aclose=_aclose,
        )
        return cfg, rt, wire

    monkeypatch.setattr(longitudinal, "load_dotenv_readonly", lambda: None)
    monkeypatch.setattr(longitudinal, "fast_channel_sleep", nullcontext)
    monkeypatch.setattr(longitudinal, "create_eval_runtime", _fake_create_eval_runtime)

    res = asyncio.run(
        longitudinal.run_longitudinal(
            label="unit_intermittent",
            profile="intermittent",
            out_dir=out_dir,
            offline_feeds=True,
        )
    )
    summary = res["summary"]
    assert summary["profile"] == "intermittent"
    assert summary["days_requested"] == 10
    assert summary["days_completed"] == 10
    assert len(summary["daily_trajectory"]) == 10
    assert "relational_knots" in summary
    assert "active_personal_threads" in summary
    assert "interaction_texture_note" in summary
    assert summary["active_personal_threads"][0]["title"] == "整理现当代文学读书笔记"

    day6 = json.loads((out_dir / "day_06.json").read_text(encoding="utf-8"))
    assert len(day6["relational_knots"]) == 1
    assert day6["interaction_texture_note"] is not None and "突然密集转热" in day6["interaction_texture_note"]

    day10 = json.loads((out_dir / "day_10.json").read_text(encoding="utf-8"))
    assert day10["relational_knots"] == []
    assert day10["interaction_texture_note"] is None

    # Dialogue-only output stays free of observability telemetry headers
    dlg_text = (out_dir / "dialogue_only.md").read_text(encoding="utf-8")
    assert "End-of-Day Observability" not in dlg_text
    assert "interaction_texture_note" not in dlg_text

    # Standard profile defaults to 7 days and invalid profile fails loudly
    std_dir = tmp_path / "long_standard"
    std_res = asyncio.run(
        longitudinal.run_longitudinal(
            label="unit_standard",
            out_dir=std_dir,
            offline_feeds=True,
        )
    )
    assert std_res["summary"]["profile"] == "standard"
    assert std_res["summary"]["days_requested"] == 7
    assert std_res["summary"]["days_completed"] == 7
    std_day1 = json.loads((std_dir / "day_01.json").read_text(encoding="utf-8"))
    assert any(
        "比赛报名表" in m["text"] and "明天（11-27）" in m["text"]
        for m in std_day1["recent_memories"]
    )

    with pytest.raises(ValueError, match="Unsupported longitudinal profile"):
        asyncio.run(longitudinal.run_longitudinal(label="bad_prof", profile="bogus", out_dir=tmp_path / "bad"))

    # CLI wiring: --profile intermittent without --days forwards days=None -> resolves to 10
    import sys

    captured: dict[str, Any] = {}

    async def _fake_run(**kw: Any) -> dict[str, Any]:
        captured.update(kw)
        return {"cost": {"ok": True}}

    monkeypatch.setattr(longitudinal, "run_longitudinal", _fake_run)
    monkeypatch.setattr(sys, "argv", ["longitudinal.py", "--profile", "intermittent", "--label", "cli_chk"])
    assert longitudinal.main() == 0
    assert captured["profile"] == "intermittent"
    assert captured["days"] is None
