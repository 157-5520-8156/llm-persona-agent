"""FakeClock regression tests for simulated-time bookkeeper, cross-day history, and sleep/wake."""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from companion_daemon.mind_v3.clock import SHANGHAI_TZ, FakeClock
from companion_daemon.mind_v3.config import MindV3Config, REPO_ROOT
from companion_daemon.mind_v3.models import (
    CallTelemetry,
    ChatMessage,
    EmbodiedTransitionProposal,
    LivingNotebook,
)
from companion_daemon.mind_v3.runtime import MindV3Runtime


def _cst(year: int, month: int, day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=SHANGHAI_TZ)


def _make_config(tmp_path: Path) -> MindV3Config:
    return MindV3Config(
        primary_provider="deepseek",
        deepseek_api_key="",
        deepseek_base_url="http://127.0.0.1:1",
        deepseek_model="deepseek-chat",
        gemini_api_key="",
        gemini_base_url="http://127.0.0.1:1",
        gemini_model="gemini-3.8-flash",
        openai_proxy_url=None,
        db_path=tmp_path / "mind_v3.sqlite",
        prehistory_db_path=tmp_path / "missing_prehistory.sqlite",
        character_yaml_path=REPO_ROOT / "configs" / "character.yaml",
        sticker_vault_dir=tmp_path / "stickers",
        bge_base_url="",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:1",
        onebot_access_token=None,
        onebot_event_token=None,
        target_user_id="20002",
        counterpart_name="小林",
        mind_output_mode="plain_tags",
        ingress_coalesce_seconds=0.0,
        bookkeeper_debounce_seconds=60.0,
    )


class _ClockAwareStubLLM:
    provider = "deepseek"
    model = "deepseek-chat"

    def __init__(
        self,
        clock: FakeClock,
        *,
        text_responses: list[str] | None = None,
        json_responses: list[dict[str, Any]] | None = None,
    ) -> None:
        self._clock = clock
        self._text_responses = list(text_responses or ["<想>先回一句</想>\n<说>\n嗯嗯\n</说>"])
        self._json_responses = list(json_responses or [{"notebook_update": {}}])
        self.text_calls: list[dict[str, Any]] = []
        self.json_calls: list[dict[str, Any]] = []

    async def complete_text(self, **kwargs: Any) -> tuple[str, str, CallTelemetry]:
        self.text_calls.append(dict(kwargs))
        txt = self._text_responses.pop(0) if len(self._text_responses) > 1 else self._text_responses[0]
        return txt, "", CallTelemetry(
            recorded_at=self._clock.now(),
            provider=self.provider,
            model=self.model,
            purpose=str(kwargs.get("purpose") or "test"),
            latency_ms=10,
            prompt_tokens=100,
            cache_hit_tokens=80,
            completion_tokens=20,
            cost_cny=0.0,
        )

    async def complete_json(self, **kwargs: Any) -> tuple[dict[str, Any], CallTelemetry]:
        self.json_calls.append(dict(kwargs))
        payload = self._json_responses.pop(0) if len(self._json_responses) > 1 else self._json_responses[0]
        return dict(payload), CallTelemetry(
            recorded_at=self._clock.now(),
            provider=self.provider,
            model=self.model,
            purpose=str(kwargs.get("purpose") or "test"),
            latency_ms=10,
            prompt_tokens=100,
            cache_hit_tokens=80,
            completion_tokens=20,
            cost_cny=0.0,
        )

    async def aclose(self) -> None:
        return None


class _FakeReplyTarget:
    def __init__(self) -> None:
        self.sent: list[str] = []
        self._seq = 100

    async def reply(self, *, content: str, **kwargs: Any) -> dict[str, Any]:
        self._seq += 1
        self.sent.append(content)
        return {"status": "ok", "retcode": 0, "data": {"message_id": str(self._seq)}}

    async def send_poke(self, **kwargs: Any) -> dict[str, Any]:
        return {"status": "ok", "retcode": 0}


@pytest.mark.asyncio
async def test_fake_clock_bookkeeper_silence_and_wake_scheduling(tmp_path: Path) -> None:
    """Bookkeeper and governor measure silence and schedule wakes in simulated time, not wall-clock."""
    sim_start = _cst(2025, 5, 10, 10, 0, 0)
    clock = FakeClock(sim_start)
    cfg = _make_config(tmp_path)
    llm = _ClockAwareStubLLM(
        clock,
        text_responses=[
            "<想>先简单回一句</想>\n<说>\n刚下课啦，正回宿舍呢\n</说>",
            "<想>刚才顺口说太快了</想>\n<说>\n对了，你中午吃啥\n</说>",
        ],
        json_responses=[
            {
                "notebook_update": {"current_mood": "刚下课有点松快"},
                "aftermath_seconds": 45,
                "afterglow": {"wait_minutes": 15, "thought": "看他回不回中午吃啥", "stage": 1},
            }
        ],
    )
    target = _FakeReplyTarget()
    rt = MindV3Runtime(
        config=cfg,
        llm=llm,
        reply_target_factory=lambda: target,
        pacing_enabled=False,
        clock=clock,
    )
    try:
        # Inbound message arrives at simulated 2025-05-10 10:00 (no explicit `now` passed!)
        await rt.ingest_onebot_event(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": "20002",
                "self_id": "99999",
                "message_id": "u-1",
                "message": [{"type": "text", "data": {"text": "下课了吗"}}],
            }
        )
        await rt.flush_ingress_now()

        # Advance 10 seconds in simulated time, then flush bookkeeper.
        # Previously, `now_real = now_shanghai()` compared 2026 wall-clock against 2025 `turn_at`,
        # dropping the 45s aftermath and scheduling afterglow into 2026 wall-clock!
        clock.advance(seconds=10)
        flushed = await rt.flush_bookkeeper_now()
        assert flushed is True

        bk_prompt = llm.json_calls[-1]["user_prompt"]
        assert "当前时间：2025-05-10 10:00" in bk_prompt
        # Cadence must NOT compute multi-hour/multi-day fake silence against system wall-clock
        assert "小时" not in bk_prompt and " 天" not in bk_prompt

        pending = rt.store.pending_wakes()
        kinds = {w.kind: w for w in pending}
        assert "aftermath" in kinds
        assert "afterglow_w1" in kinds
        assert kinds["aftermath"].due_at == sim_start + timedelta(seconds=45)
        assert kinds["afterglow_w1"].due_at == sim_start + timedelta(minutes=15)

        # Advance past aftermath due_at (10:00:50) -> due wake fires in simulated time
        clock.advance(seconds=40)
        fired = await rt.process_due_wakes()
        assert fired == 1
        assert rt.store.recent_own_messages(1)[-1].at == _cst(2025, 5, 10, 10, 0, 50)
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_fake_clock_cross_day_chat_history_dates_and_memory_fading(tmp_path: Path) -> None:
    """Multi-day chat history stamps and relative memory fading follow FakeClock across day boundaries."""
    day1 = _cst(2025, 5, 10, 21, 30)
    clock = FakeClock(day1)
    cfg = _make_config(tmp_path)
    llm = _ClockAwareStubLLM(
        clock,
        text_responses=[
            "<想>记下他后天出差</想>\n<说>\n一路顺风呀\n</说>",
            "<想>提醒他带伞</想>\n<说>\n记得带伞\n</说>",
            "<想>三天过去了他落地了</想>\n<说>\n到杭州啦？\n</说>",
        ],
    )
    target = _FakeReplyTarget()
    rt = MindV3Runtime(
        config=cfg,
        llm=llm,
        reply_target_factory=lambda: target,
        pacing_enabled=False,
        clock=clock,
    )
    try:
        # Day 1 (05-10 21:30)
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="我后天要去杭州出差", at=clock.now(), platform_msg_id="m1")]
        )
        # Day 2 (05-11 10:15)
        clock.set(_cst(2025, 5, 11, 10, 15))
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="今天上海下雨了", at=clock.now(), platform_msg_id="m2")]
        )
        # Day 3 (05-12 22:00 — >48h after Day 1 morning memory!)
        clock.set(_cst(2025, 5, 12, 22, 0))
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="刚落地杭州了", at=clock.now(), platform_msg_id="m3")]
        )

        # Both `render_sensory_feed` (inside user_prompt) and `_build_native_chat_history` reflect
        # simulated 05-10 / 05-11 / 05-12 dates (NOT wall-clock!)
        last_prompt = llm.text_calls[-1]["user_prompt"]
        assert "[05-10 21:30]" in last_prompt
        assert "[05-11 10:15]" in last_prompt
        assert "[05-12 22:00]" in last_prompt

        hist_msgs, _latest_blk = rt.mind._build_native_chat_history(
            now_cst=clock.now(),
            is_inbound=True,
        )
        history_blob = "\n".join(m["content"] for m in hist_msgs)
        assert "[05-10 21:30]" in history_blob
        assert "[05-11 10:15]" in history_blob
        assert "[05-12 22:00]" in history_blob

        # Episodic memory from 05-10 10:00 viewed at 05-12 22:00 (>48h, day_diff == 2) -> "前天上午"
        mem = await rt.memory.add_episodic(
            kind="episodic_world",
            text="在文学院资料室翻到一本旧诗集",
            occurred_at=_cst(2025, 5, 10, 10, 0),
            known_by={"self"},
            embed=False,
        )
        faded_day3 = rt.memory.format_with_fading(mem, clock.now())
        assert "前天上午" in faded_day3

        # Advance 1 more day to 05-13 -> same memory becomes "前几天上午" (not stuck on wall-clock!)
        clock.advance(days=1)
        faded_day4 = rt.memory.format_with_fading(mem, clock.now())
        assert "前几天上午" in faded_day4
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_fake_clock_sleep_wake_duration_and_afternoon_mood_cleanup(tmp_path: Path) -> None:
    """Sleep duration, wake-up boundary, and stale '刚睡醒' cleanup follow FakeClock cleanly."""
    clock = FakeClock(_cst(2025, 5, 10, 23, 10))
    cfg = _make_config(tmp_path)
    llm = _ClockAwareStubLLM(
        clock,
        text_responses=[
            "<想>刚醒打个招呼</想>\n<说>\n早呀，刚才吃了一碗豆浆油条，昨晚睡得挺好的\n</说>",
            "<想>午后有点犯懒</想>\n<说>\n下午都在宿舍看书\n</说>",
        ],
        json_responses=[{}],
    )
    target = _FakeReplyTarget()
    rt = MindV3Runtime(
        config=cfg,
        llm=llm,
        reply_target_factory=lambda: target,
        pacing_enabled=False,
        clock=clock,
    )
    try:
        # Disable world LLM so deterministic circadian wake produces exact wake duration check
        rt.world.llm = None

        # 23:10 -> goes to sleep under FakeClock via structured proposal
        rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter", activity="洗漱睡觉")
        )
        emb_sleep = rt.world.load_embodied()
        assert emb_sleep.asleep is True
        assert rt.world._load_meta()["sleep_started_at"] == "2025-05-10T23:10:00+08:00"

        # 23:40 (30 min later) -> still asleep, no false wake
        clock.advance(minutes=30)
        assert await rt.world.tick(now=clock.now()) is None
        assert rt.world.load_embodied().asleep is True

        # 07:40 next morning (8.5h slept) -> deterministic wake!
        clock.set(_cst(2025, 5, 11, 7, 40))
        wake_ev = await rt.run_world_tick()
        assert wake_ev is not None
        assert "8.5 小时" in wake_ev.summary
        emb_woke = rt.world.load_embodied()
        assert emb_woke.asleep is False
        assert emb_woke.slept_well is True
        assert emb_woke.awake_hours == 0.5
        assert rt.world._load_meta()["last_woke_up_at"] == "2025-05-11T07:40:00+08:00"

        # Sleep homeostasis sets neutral mood directly without writing somatic '刚睡醒' into LivingNotebook,
        # while WorldEngine handles somatic waking state (`已醒约 ...`).
        rt.mind.notebook = LivingNotebook(
            current_mood="有点困但平稳",
            concrete_anchors=["[05-11 07:40·私下未提] 早上醒来吃了一碗豆浆油条真香"],
            updated_at=_cst(2025, 5, 11, 2, 0),
        )
        rt.mind.apply_sleep_homeostasis(now=clock.now(), slept_well=True)
        assert "刚睡醒" not in rt.mind.notebook.current_mood
        assert "松弛平静" in rt.mind.notebook.current_mood

        clock.set(_cst(2025, 5, 11, 8, 10))
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="早呀昨晚睡得咋样", at=clock.now(), platform_msg_id="m-morn")]
        )
        morning_prompt = llm.text_calls[-1]["user_prompt"]
        assert "此刻心境：松弛平静" in morning_prompt
        assert "此刻心境：刚睡醒" not in morning_prompt
        assert "已醒约" in morning_prompt

        clock.set(_cst(2025, 5, 11, 14, 30))
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="下午在干嘛呢", at=clock.now(), platform_msg_id="m-aft")]
        )
        afternoon_prompt = llm.text_calls[-1]["user_prompt"]
        assert "此刻心境：松弛平静" in afternoon_prompt
        assert "此刻心境：刚睡醒" not in afternoon_prompt
        assert "2025-05-11 14:30" in afternoon_prompt
    finally:
        await rt.aclose()
