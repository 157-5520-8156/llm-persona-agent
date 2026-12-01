"""Anti-lazy invariant tests for Mind v3 Embodied & Sub-Personal Cognitive Physics.

Guards ALL 5 high-risk boundaries explicitly audited with Geoff:
1. Universal biological homeostasis (Borbély energy + Zillmann residual Core Affect) with
   equal treatment across stimuli & zero causal diagnosis / attitude commands.
2. Safe dynamic working-memory bandwidth + VAN phasic circuit-breaker: low energy NEVER
   starves focal cues or important commitments, and urgent reminders snap her awake!
3. Unified FTT & Source Monitoring decay: temporal precision drops after 48h, prospective
   time direction NEVER reverses, private ToM boundaries NEVER blur, and non-user prospective
   events route privately to solitary reflection.
4. Continuous physical sensory-arrival pressure R(t) × S(t): zero fixed minute/count cliffs,
   zero mood/relationship bias, hot-chat phone-in-hand continuity, and authentic sleep gating.
5. Pure IM affordances (`[引用回复]`, multimodal unbinding, and `[几秒后接着说]` short_continue
   with counterpart-interjection cancellation and anti-loop protection).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from companion_daemon.mind_v3.channel_qq import QQChannelPlugin, _compute_bubble_cadence_delays
from companion_daemon.mind_v3.config import MindV3Config
from companion_daemon.mind_v3.media_plugin import MediaPlugin
from companion_daemon.mind_v3.memory_river import MemoryRiver
from companion_daemon.mind_v3.mind_core import (
    MindCore,
    _anchor_relative_dates,
    _safe_clip_zh,
    compute_stimulus_salience,
    parse_plain_tag_action,
)
from companion_daemon.mind_v3.models import (
    SHANGHAI_TZ,
    CallTelemetry,
    ChatMessage,
    EmbodiedState,
    EmbodiedTransitionProposal,
    LivingNotebook,
    MindAction,
    ScheduledWake,
    WorldEvent,
)
from companion_daemon.mind_v3.outreach_governor import OutreachGovernor
from companion_daemon.mind_v3.runtime import MindV3Runtime
from companion_daemon.mind_v3.store import MindV3Store
from companion_daemon.mind_v3.world_engine import (
    WorldEngine,
    compute_borbely_energy,
    decay_core_affect,
    describe_raw_somatic_substrate,
    effective_activity_absorption,
)
from companion_daemon.onebot_adapter import OneBotReplyTarget


def _cst(year: int, month: int, day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, second, tzinfo=SHANGHAI_TZ)


def _make_config(tmp_path: Path | None = None) -> MindV3Config:
    root = Path(__file__).resolve().parents[2]
    db = (tmp_path / "mind_v3.sqlite") if tmp_path is not None else Path(":memory:")
    return MindV3Config(
        primary_provider="tokenhub",
        deepseek_api_key="",
        deepseek_base_url="http://127.0.0.1:1/v1",
        deepseek_model="deepseek-chat",
        gemini_api_key="",
        gemini_base_url="http://127.0.0.1:1",
        gemini_model="gemini-3-flash-preview",
        openai_proxy_url=None,
        db_path=db,
        prehistory_db_path=tmp_path / "missing.sqlite" if tmp_path else Path("/nonexistent/pre.sqlite"),
        character_yaml_path=root / "configs" / "character.yaml",
        sticker_vault_dir=tmp_path / "stickers" if tmp_path else Path("/tmp/stickers"),
        bge_base_url="http://127.0.0.1:1",
        bge_model="bge-m3",
        onebot_api_url="http://127.0.0.1:1",
        onebot_access_token=None,
        onebot_event_token=None,
        target_user_id="20002",
        counterpart_name="小林",
        mind_output_mode="plain_tags",
        ingress_coalesce_seconds=0.0,
        bookkeeper_debounce_seconds=0.0,
    )


class _StubPlainLLM:
    def __init__(self, responses: list[str] | None = None, json_responses: list[dict[str, Any]] | None = None):
        self.responses = list(responses or ["<想>先看一眼</想>\n<说>\n嗯\n</说>"])
        self.json_responses = list(json_responses or [{}])
        self.text_calls: list[dict[str, Any]] = []
        self.json_calls: list[dict[str, Any]] = []

    async def complete_text(self, **kwargs: Any) -> tuple[str, str, CallTelemetry]:
        self.text_calls.append(dict(kwargs))
        txt = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        return txt, "", CallTelemetry(
            recorded_at=_cst(2026, 11, 26, 14, 0),
            provider="stub",
            model="stub-plain",
            purpose=str(kwargs.get("purpose") or "test"),
            latency_ms=10,
            prompt_tokens=100,
            cache_hit_tokens=80,
            completion_tokens=20,
            cost_cny=0.0,
        )

    async def complete_json(self, **kwargs: Any) -> tuple[dict[str, Any], CallTelemetry]:
        self.json_calls.append(dict(kwargs))
        payload = self.json_responses.pop(0) if len(self.json_responses) > 1 else self.json_responses[0]
        return dict(payload), CallTelemetry(
            recorded_at=_cst(2026, 11, 26, 14, 0),
            provider="stub",
            model="stub-json",
            purpose=str(kwargs.get("purpose") or "test"),
            latency_ms=10,
            prompt_tokens=100,
            cache_hit_tokens=80,
            completion_tokens=20,
            cost_cny=0.0,
        )


class _FakeReplyTarget:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self._seq = 9000

    async def reply(self, content: str = "", reply_to_msg_id: str = "", **kwargs: Any) -> dict[str, Any]:
        self._seq += 1
        self.sent.append({"content": content, "reply_to_msg_id": reply_to_msg_id})
        return {"status": "ok", "retcode": 0, "data": {"message_id": self._seq}}

    async def send_face(self, face_id: str) -> dict[str, Any]:
        self._seq += 1
        self.sent.append({"face_id": face_id})
        return {"status": "ok", "retcode": 0, "data": {"message_id": self._seq}}

    async def send_poke(self) -> dict[str, Any]:
        self.sent.append({"poke": True})
        return {"status": "ok", "retcode": 0}


# ==============================================================================
# 1. Universal Biological Homeostasis & Zillmann Autonomic Residue
# ==============================================================================


def test_borbely_physiology_and_zillmann_residual_affect_equal_treatment(tmp_path: Path) -> None:
    # Borbély Two-Process energy curve sanity: fresh morning > post-lunch dip > deep night exhaustion
    e_morning = compute_borbely_energy(
        awake_hours=2.5, sleep_debt_hours=0.0, local=_cst(2026, 11, 26, 10, 30)
    )
    e_postlunch = compute_borbely_energy(
        awake_hours=6.5, sleep_debt_hours=0.0, local=_cst(2026, 11, 26, 14, 15)
    )
    e_late = compute_borbely_energy(
        awake_hours=16.5, sleep_debt_hours=2.5, local=_cst(2026, 11, 27, 1, 30)
    )
    assert e_morning > e_postlunch > e_late
    assert e_late < 0.30

    # Equal-treatment Zillmann residual arousal/valence from a non-user bookstore frustration
    cfg = _make_config(tmp_path)
    store = MindV3Store(cfg.db_path)
    world = WorldEngine(cfg, store)
    t0 = _cst(2026, 11, 26, 15, 0)
    world.save_embodied(EmbodiedState(awake_hours=7.0, energy_level=0.72, updated_at=t0))
    world.perturb_core_affect(valence_delta=-0.45, arousal_delta=0.48, now=t0)

    # 45 minutes later: autonomic residue still noticeably present WITHOUT causal diagnosis or attitude orders!
    t1 = t0 + timedelta(minutes=45)
    snap = world.live_physiology_snapshot(t1)
    assert float(snap["core_affect_arousal"]) >= 0.30
    assert float(snap["core_affect_valence"]) <= -0.30
    rendered = world.render_present_world(t1, compact_inbound=True)
    assert "心里莫名有点堵、不太痛快" in rendered
    assert "因为" not in rendered  # ZERO causal attribution triggering Schwarz & Clore discounting
    assert "敷衍" not in rendered and "冷淡" not in rendered  # ZERO behavioral directive

    # 6 hours later: decays substantially on its own
    v_6h, a_6h = decay_core_affect(-0.45, 0.48, updated_at=t0, now=t0 + timedelta(hours=6))
    assert abs(v_6h) < 0.15 and a_6h < 0.10

    # Sleep reset clears residual autonomic noise and restores energy
    world.reset_affect_on_sleep(now=t0 + timedelta(hours=16), slept_hours=8.0)
    after_sleep = world.load_embodied()
    assert after_sleep.core_affect_arousal < 0.10
    assert abs(after_sleep.core_affect_valence) < 0.15
    store.close()


# ==============================================================================
# 2. Geoff's Critical Safety Boundary: Low Energy + Important Promise + Urgent Cue
# ==============================================================================


@pytest.mark.asyncio
async def test_geoff_critical_scenario_low_energy_van_circuit_breaker_and_zero_cue_starvation(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=_FakeReplyTarget, pacing_enabled=False)
    try:
        t0 = _cst(2026, 11, 26, 14, 10)
        # Put her in genuine low-energy drowsy state (`energy_level = 0.18`)
        rt.world.save_embodied(
            EmbodiedState(
                location="华东师大宿舍",
                current_activity="刚写完一节笔记发呆",
                physical_feel="熬夜有点犯困",
                awake_hours=15.0,
                energy_level=0.18,
                updated_at=t0,
            )
        )
        # Seed an important shared promise + an unrelated tangential background memory
        await rt.memory.add_episodic(
            kind="counterpart_fact",
            text="和对方约好下午三点一起核对毕业申请材料",
            occurred_at=_cst(2026, 11, 25, 20, 0),
            known_by={"self", "user"},
            prospective_at=_cst(2026, 11, 26, 15, 0),
            embed=False,
        )
        await rt.memory.add_episodic(
            kind="episodic_world",
            text="上周路过校门口奶茶店看见换了冬季菜单",
            occurred_at=_cst(2026, 11, 20, 16, 0),
            known_by={"self"},
            embed=False,
        )
        nb = rt.store.load_notebook()
        nb.concrete_anchors.append("[11-25] 约好今天下午三点帮对方核对毕业申请材料")
        rt.store.save_notebook(nb, at=t0)
        rt.mind.notebook = nb

        # Case A: Routine casual low-salience ping -> stays in drowsy tonic state (NO false jolt)
        tripped_casual, _ = compute_stimulus_salience(
            "今天风好大啊",
            prospective_cues=rt.memory.prospective_countdown_cues(t0),
            concrete_anchors=nb.concrete_anchors,
            wakeup_kind="inbound_qq",
        )
        assert tripped_casual is False
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="今天风好大啊", at=t0, platform_msg_id="m-casual")],
            now=t0,
        )
        casual_prompt = llm.text_calls[-1]["user_prompt"]
        assert "很困，脑子转得慢" in casual_prompt
        assert "惊醒" not in casual_prompt
        # Even in low-energy casual turn, prospective commitment itself is NEVER deleted from storage/cues!
        assert "核对毕业申请材料" in casual_prompt

        # Case B: Geoff's exact critical scenario — user urgently reminds her about the promise!
        t1 = _cst(2026, 11, 26, 14, 15)
        await rt.handle_inbound_burst(
            [
                ChatMessage(
                    id=None,
                    speaker="user",
                    text="诶下午说好帮我看那个事你是不是忘了！！我这边挺急的",
                    at=t1,
                    platform_msg_id="m-urgent",
                )
            ],
            now=t1,
        )
        urgent_prompt = llm.text_calls[-1]["user_prompt"]
        # 1) VAN circuit-breaker snaps her awake (replaces flat sluggishness with physiological jolt!)
        assert "本来挺困的，刚被这事一下惊醒了" in urgent_prompt
        # 2) Important commitment is 100% present (ZERO mechanical amnesia!)
        assert "核对毕业申请材料" in urgent_prompt
        assert "还没开始" in urgent_prompt

        # Case C: Direct focal cue query even if `low_bandwidth=True` is forced -> focal memory NEVER dropped!
        recalled_focal = await rt.memory.spontaneous_recall(
            "毕业申请材料核对进展怎么样",
            now=t1,
            low_bandwidth=True,
        )
        assert any("核对毕业申请材料" in line for line in recalled_focal)
    finally:
        await rt.aclose()


# ==============================================================================
# 3. Unified FTT Temporal/Source Decay + Equal-Treatment Prospective Routing
# ==============================================================================


@pytest.mark.asyncio
async def test_unified_ftt_temporal_source_decay_and_strict_tom_privacy(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    store = MindV3Store(cfg.db_path)
    river = MemoryRiver(cfg, store)
    now = _cst(2026, 11, 26, 14, 10)

    m_fresh = await river.add_episodic(
        kind="episodic_chat",
        text="聊到愚园路那家老咖啡馆的肉桂卷特别香",
        occurred_at=now - timedelta(hours=10),
        known_by={"self", "user"},
        embed=False,
    )
    m_mid = await river.add_episodic(
        kind="episodic_chat",
        text="聊到周末去苏州河边吹风拍胶片",
        occurred_at=now - timedelta(days=4),
        known_by={"self", "user"},
        embed=False,
    )
    m_old_shared = await river.add_episodic(
        kind="episodic_chat",
        text="聊起他上次推荐的一部冷门文艺片叫《河岸边的长椅》，说镜头特别慢但看完心里很安静，当时还吐槽片尾字幕滚了整整十分钟。",
        occurred_at=now - timedelta(days=16),
        known_by={"self", "user"},
        embed=False,
    )
    m_old_private = await river.add_episodic(
        kind="episodic_world",
        text="跟妈妈沈岚通电话时她说老街书店角落漏水刚找师傅修好，还叮嘱我天冷别光顾着省电不开空调。",
        occurred_at=now - timedelta(days=16),
        known_by={"self"},
        embed=False,
    )

    f_fresh = river.format_with_fading(m_fresh, now)
    f_mid = river.format_with_fading(m_mid, now)
    f_old_shared = river.format_with_fading(m_old_shared, now)
    f_old_private = river.format_with_fading(m_old_private, now)

    # <= 48h retains HH:MM; > 48h drops exact minute clock!
    assert ":" in f_fresh.split("]", 1)[0]
    assert ":" not in f_mid.split("]", 1)[0]
    assert ":" not in f_old_shared.split("]", 1)[0]

    # 7-30d casual shared chat softens detail/source while keeping balanced delimiters
    assert "大致印象" in f_old_shared and "模糊" in f_old_shared
    assert f_old_shared.count("《") == f_old_shared.count("》")
    # Strict ToM privacy invariant: private undisclosed memory NEVER blurred into shared!
    assert "私下经历，对方按理不知情" in f_old_private

    # Equal-treatment prospective candidates: private appointment INCLUDED and flagged `is_private=True`!
    await river.add_episodic(
        kind="episodic_world",
        text="跟周祺约好今天下午三点去图书馆还绝版诗集",
        occurred_at=now - timedelta(hours=4),
        known_by={"self"},
        prospective_at=_cst(2026, 11, 26, 15, 0),
        embed=False,
    )
    # Normal energy sees pre-event private appointment; low energy skips unprompted post-event monitoring
    cands_normal = river.prospective_trigger_candidates(now, energy_level=0.80)
    assert any(c["is_private"] is True and "周祺" in c["hint"] for c in cands_normal)
    assert all("50 分钟" not in c["hint"] for c in cands_normal)

    # Post-event check at 15:40: normal energy triggers, exhausted energy (<0.35) skips unprompted self-check
    t_post = _cst(2026, 11, 26, 15, 40)
    assert len(river.prospective_trigger_candidates(t_post, energy_level=0.80)) == 1
    assert len(river.prospective_trigger_candidates(t_post, energy_level=0.22)) == 0
    store.close()


@pytest.mark.asyncio
async def test_private_prospective_event_routes_to_solitary_reflection_never_qq(tmp_path: Path) -> None:
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM(responses=["<想>差点忘了待会儿跟周祺去图书馆还书</想>"])
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=False)
    try:
        t0 = _cst(2026, 11, 26, 14, 25)
        await rt.memory.add_episodic(
            kind="episodic_world",
            text="跟周祺约好今天下午三点去图书馆还书",
            occurred_at=t0 - timedelta(hours=3),
            known_by={"self"},
            prospective_at=_cst(2026, 11, 26, 15, 0),
            embed=False,
        )
        triggered = await rt.run_organic_triggers(now=t0)
        assert triggered == "solitary_reflection"
        assert target.sent == []  # ZERO QQ leakage for private prospective schedule!
    finally:
        await rt.aclose()


# ==============================================================================
# 4. Continuous Physical Sensory Arrival Pressure R(t) x S(t) (Zero Mood Bias!)
# ==============================================================================


@pytest.mark.asyncio
async def test_continuous_sensory_arrival_pressure_zero_mood_bias_and_phone_in_hand_continuity(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    store = MindV3Store(cfg.db_path)
    gov = OutreachGovernor(store)
    t0 = _cst(2026, 11, 26, 16, 0)
    one_item = [{"id": 1, "at": (t0 - timedelta(minutes=2)).isoformat(), "modality": "text"}]

    # 1) Phone-in-hand continuity: if she replied 1 minute ago, even R=0.85 drops eff_R -> 0 -> instant!
    dec_hot = gov.evaluate_sensory_arrival(
        now=t0,
        activity_absorption=0.85,
        asleep=False,
        pending_items=one_item,
        last_self_reply_at=t0 - timedelta(minutes=1),
        rng_sample=0.99,
    )
    assert dec_hot.deliver_now is True
    assert dec_hot.reason == "phone_in_hand"
    assert dec_hot.effective_resistance == 0.0

    # 2) Continuous monotonicity (zero cliff): higher wait time & more buzzing raise probability smoothly
    dec_short = gov.evaluate_sensory_arrival(
        now=t0,
        activity_absorption=0.75,
        asleep=False,
        pending_items=[{"id": 1, "at": (t0 - timedelta(minutes=1)).isoformat(), "modality": "text"}],
        last_self_reply_at=t0 - timedelta(hours=1),
        rng_sample=0.5,
    )
    dec_longer = gov.evaluate_sensory_arrival(
        now=t0,
        activity_absorption=0.75,
        asleep=False,
        pending_items=[{"id": 1, "at": (t0 - timedelta(minutes=12)).isoformat(), "modality": "text"}],
        last_self_reply_at=t0 - timedelta(hours=1),
        rng_sample=0.5,
    )
    dec_buzz = gov.evaluate_sensory_arrival(
        now=t0,
        activity_absorption=0.75,
        asleep=False,
        pending_items=[
            {"id": i, "at": (t0 - timedelta(seconds=20 * i)).isoformat(), "modality": "text"}
            for i in range(1, 5)
        ],
        last_self_reply_at=t0 - timedelta(hours=1),
        rng_sample=0.5,
    )
    assert 0.0 < dec_short.glance_probability < dec_longer.glance_probability < 1.0
    assert dec_buzz.penetration_pressure > dec_short.penetration_pressure
    assert dec_buzz.glance_probability > dec_short.glance_probability

    # 3) ZERO mood/relationship coupling: angry vs warm notebook produces bit-for-bit identical physics!
    store.save_notebook(LivingNotebook(current_mood="气炸了极其恼火", relational_feel="极其冷淡想拉黑"), at=t0)
    dec_angry = gov.evaluate_sensory_arrival(
        now=t0,
        activity_absorption=0.60,
        asleep=False,
        pending_items=one_item,
        last_self_reply_at=t0 - timedelta(hours=1),
        rng_sample=0.5,
    )
    store.save_notebook(LivingNotebook(current_mood="超级开心甜蜜", relational_feel="特别喜欢黏人"), at=t0)
    dec_warm = gov.evaluate_sensory_arrival(
        now=t0,
        activity_absorption=0.60,
        asleep=False,
        pending_items=one_item,
        last_self_reply_at=t0 - timedelta(hours=1),
        rng_sample=0.5,
    )
    assert dec_angry == dec_warm

    # 4) Activity absorption naturally decays over time instead of getting permanently stuck at 0.85
    e_shower = EmbodiedState(activity_absorption=0.85, updated_at=t0)
    assert effective_activity_absorption(e_shower, t0 + timedelta(minutes=70)) < 0.40
    store.close()

    # 5) Full runtime sleep sensory isolation -> holds overnight message -> delivers on wake with wait note!
    llm = _StubPlainLLM(responses=["<想>刚醒看见消息了</想>\n<说>\n刚醒哈哈\n</说>"])
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=True)
    try:
        t_night = _cst(2026, 11, 27, 2, 30)
        rt.world.save_embodied(
            EmbodiedState(asleep=True, energy_level=0.05, activity_absorption=1.0, updated_at=t_night)
        )
        res = await rt.ingest_onebot_event(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 20002,
                "message_id": 55501,
                "time": int(t_night.timestamp()),
                "raw_message": "还没睡吗",
                "message": [{"type": "text", "data": {"text": "还没睡吗"}}],
            }
        )
        assert res["accepted"] is True
        assert res.get("sensory_deferred") == "sleeping"
        assert llm.text_calls == []  # ZERO telepathic wake while asleep!

        # Wake up 5 hours later -> poll_sensory_inbox drains with honest unread wait duration!
        t_morning = _cst(2026, 11, 27, 7, 45)
        rt.world.save_embodied(
            EmbodiedState(asleep=False, energy_level=0.82, activity_absorption=0.10, updated_at=t_morning)
        )
        act = await rt.poll_sensory_inbox(now=t_morning)
        assert act is not None and act.messages == ["刚醒哈哈"]
        assert "未读消息" in llm.text_calls[-1]["user_prompt"]
    finally:
        await rt.aclose()


# ==============================================================================
# 5. Quote Reply, Multimodal Unbinding, Motor Energy Scaling & Short-Continue
# ==============================================================================


@pytest.mark.asyncio
async def test_quote_reply_e2e_multimodal_unbinding_and_short_continue_interruption(
    tmp_path: Path,
) -> None:
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=False)
    try:
        # 1) Static prefix checks: "克制使用" artificial damper removed; new pure buttons present
        assert "克制使用" not in rt.mind.static_prefix
        assert "[引用回复]" in rt.mind.static_prefix
        assert "[几秒后接着说]" in rt.mind.static_prefix

        # 2) Plain-tag parsing for [引用回复] and [几秒后接着说]
        raw_out = (
            "<想>先回前面那句猫，顺便再想两秒接着吐槽</想>\n"
            "<说>\n橘猫胖成煤气罐了\n</说>\n"
            "[引用回复] 食堂那只橘猫\n"
            "[几秒后接着说] 10｜刚才还有句想补充的"
        )
        parsed, ok = parse_plain_tag_action(raw_out)
        assert ok is True
        assert parsed.reply_to_snippet == "食堂那只橘猫"
        assert parsed.continue_seconds == 10
        assert parsed.continue_note == "刚才还有句想补充的"

        # 3) Quote-reply end-to-end resolution + graceful fallback when snippet misses
        t0 = _cst(2026, 11, 26, 18, 0)
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="你今天去食堂那只橘猫还在吗",
                at=t0,
                platform_msg_id="778899",
            )
        )
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="顺便明天下雨记得带伞",
                at=t0 + timedelta(seconds=2),
                platform_msg_id="778900",
            )
        )
        delivered = await rt.qq.deliver_action(parsed, now=t0 + timedelta(seconds=5))
        assert any(d.startswith("message:") for d in delivered)
        assert any(d == "short_continue:10s" for d in delivered)
        assert target.sent[0]["reply_to_msg_id"] == "778899"

        # Verify OneBotReplyTarget emits standard OneBot reply + text segment array
        ob_sent: list[Any] = []

        async def _fake_send(msg: Any) -> dict[str, Any]:
            ob_sent.append(msg)
            return {"status": "ok", "retcode": 0, "data": {"message_id": 1}}

        ob = OneBotReplyTarget(api_url="http://127.0.0.1:1", user_id="20002")
        ob._send_message = _fake_send  # type: ignore[method-assign]
        await ob.reply(content="在的哈哈", reply_to_msg_id="778899")
        assert ob_sent[0] == [
            {"type": "reply", "data": {"id": "778899"}},
            {"type": "text", "data": {"text": "在的哈哈"}},
        ]

        # 4) Short-continue fires real 2nd wakeup if quiet AND hard-strips re-chaining (0 infinite loop!)
        llm.responses = [
            "<想>补上刚才没说完的</想>\n<说>\n而且今天它还抢了人家烤肠\n</说>\n[几秒后接着说] 10｜套娃测试"
        ]
        fired = await rt.process_due_wakes(now=t0 + timedelta(seconds=20))
        assert fired == 1
        assert target.sent[-1]["content"] == "而且今天它还抢了人家烤肠"
        # Anti-loop guard: no chained `short_continue` wake created!
        assert not any(w.kind == "short_continue" for w in rt.store.pending_wakes())

        # 5) Short-continue cancels cleanly if counterpart interjects before due_at!
        await rt.qq.deliver_action(
            MindAction(messages=["等等"], continue_seconds=15, continue_note="接着想"),
            now=t0 + timedelta(seconds=30),
        )
        assert any(w.kind == "short_continue" for w in rt.store.pending_wakes())
        # Counterpart interjects 4s later
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="怎么啦",
                at=t0 + timedelta(seconds=34),
                platform_msg_id="778905",
            )
        )
        fired_after_interject = await rt.process_due_wakes(now=t0 + timedelta(seconds=50))
        assert fired_after_interject == 0

        # 6) Motor typing speed scales gently with physiological energy (tired thumbs slightly slower)
        _, d_fresh = _compute_bubble_cadence_delays(["嗯", "刚才刚忙完"], plan_id="p1", energy_level=0.85)
        _, d_tired = _compute_bubble_cadence_delays(["嗯", "刚才刚忙完"], plan_id="p1", energy_level=0.18)
        assert d_tired[1] > d_fresh[1]

        # 7) Describe raw somatic substrate never emits attitude orders even on extreme states
        txt_jolt = describe_raw_somatic_substrate(
            energy_level=0.15,
            core_affect_valence=-0.4,
            core_affect_arousal=0.4,
            phasic_jolt=True,
        )
        assert "本来挺困的，刚被这事一下惊醒了" in txt_jolt
        assert "心里莫名有点堵、不太痛快" in txt_jolt
    finally:
        await rt.aclose()


# ==============================================================================
# 6. Round-2 Adversarial Audit Regression Suite (All 9 P0s + Key P1s!)
# ==============================================================================


@pytest.mark.asyncio
async def test_audit_p0_van_keyword_free_paraphrase_recall_and_chain_continuity(
    tmp_path: Path,
) -> None:
    """Repro guards for Auditor-1 P0-1: zero keyword false jolts, zero dense-cosine fatigue amnesia,
    and zero 2-turn chain snap-back to drowsiness!"""
    cfg = _make_config(tmp_path)
    store = MindV3Store(cfg.db_path)
    river = MemoryRiver(cfg, store)
    now = _cst(2026, 11, 26, 14, 15)

    # 1) Zero keyword false jolts on casual late-night texts
    for casual in ("哈哈救命这也太好笑了", "我马上睡了晚安", "别急，你先休息吧"):
        tripped, _ = compute_stimulus_salience(casual, wakeup_kind="inbound_qq")
        assert tripped is False, f"false keyword jolt on casual text: {casual}"

    # 2) Paraphrased commitment WITHOUT prospective_at and with 0 bigram overlap (dense cos=0.65)
    #    MUST still be retrieved even when `low_bandwidth=True`!
    vec_q = [1.0, 0.0, 0.0, 0.0]
    vec_doc = [0.65, (1.0 - 0.65**2) ** 0.5, 0.0, 0.0]

    async def _fake_embed(text: str) -> list[float] | None:
        return vec_doc if "简历" in text else vec_q

    river.embed_text = _fake_embed  # type: ignore[method-assign]
    await river.add_episodic(
        kind="counterpart_fact",
        text="这周末答应帮小林看秋招简历",
        occurred_at=now - timedelta(hours=18),
        known_by={"self", "user"},
        prospective_at=None,
        embed=True,
    )
    recalled = await river.spontaneous_recall("那个文件发你邮箱啦方便瞄一眼吗", now=now, low_bandwidth=True)
    assert any("秋招简历" in line for line in recalled)

    # 3) Single content-bigram match against imminent prospective cue trips VAN cleanly!
    tripped_1bi, _ = compute_stimulus_salience(
        "那个材料我发你邮箱啦，方便看一眼吗？",
        prospective_cues=["[还没开始｜大概就在待会儿这一个来小时里（今天下午）] 核对毕业申请材料"],
        wakeup_kind="inbound_qq",
    )
    assert tripped_1bi is True

    # 4) 2-turn chain continuity: Turn 2 short follow-up stays awake via chain_texts!
    tripped_chain, _ = compute_stimulus_salience(
        "那现在方便看一眼吗？",
        prospective_cues=["[还没开始｜大概就在待会儿这一个来小时里（今天下午）] 核对毕业申请材料"],
        chain_texts=["我毕业申请材料最后一步卡住了"],
        wakeup_kind="inbound_qq",
    )
    assert tripped_chain is True
    store.close()


def test_audit_p0_physiology_nan_self_intention_31h_no_rebound_and_sleep_reset(tmp_path: Path) -> None:
    """Repro guards for Auditor-1 P0-2: NaN safety, awake_hours=0.0, apply_self_intention no teleport,
    31h no rebound, and reset_affect_on_sleep consistency."""
    # 1) NaN & falsy-zero safety in EmbodiedState.from_dict
    e_nan = EmbodiedState.from_dict(
        {
            "energy_level": "nan",
            "sleep_debt_hours": "nan",
            "activity_absorption": "nan",
            "core_affect_valence": "nan",
            "core_affect_arousal": "inf",
            "awake_hours": 0.0,
        }
    )
    assert e_nan.energy_level == 0.78
    assert e_nan.sleep_debt_hours == 0.0
    assert e_nan.activity_absorption == 0.10
    assert e_nan.core_affect_valence == 0.0
    assert e_nan.core_affect_arousal == 0.0
    assert e_nan.awake_hours == 0.0

    # 2) apply_self_intention at 23:00 (15h after 08:00) NEVER teleports energy or re-arms stale absorption
    cfg = _make_config(tmp_path)
    store = MindV3Store(cfg.db_path)
    world = WorldEngine(cfg, store)
    t_am = _cst(2026, 11, 26, 8, 0)
    world.save_embodied(
        EmbodiedState(awake_hours=0.5, energy_level=0.80, activity_absorption=0.85, updated_at=t_am)
    )
    t_pm = _cst(2026, 11, 26, 23, 0)
    world.apply_self_intention("回宿舍躺着刷手机", now=t_pm)
    snap_after = world.live_physiology_snapshot(t_pm + timedelta(minutes=5))
    assert float(snap_after["energy_level"]) < 0.45
    assert float(snap_after["activity_absorption"]) < 0.45

    # 3) 31h continuous wakefulness NEVER rebounds energy above 0.38
    e_31h = compute_borbely_energy(
        awake_hours=31.0, sleep_debt_hours=0.0, local=_cst(2026, 11, 27, 15, 30)
    )
    assert e_31h < 0.30

    # 4) reset_affect_on_sleep updates awake_hours/updated_at so snapshot 5m later is fresh!
    t_wake = _cst(2026, 11, 27, 8, 0)
    world.reset_affect_on_sleep(now=t_wake, slept_hours=8.0)
    snap_wake = world.live_physiology_snapshot(t_wake + timedelta(minutes=5))
    assert float(snap_wake["awake_hours"]) < 1.0
    assert float(snap_wake["energy_level"]) > 0.70
    store.close()


@pytest.mark.asyncio
async def test_audit_p0_sensory_no_telepathic_leak_unseen_recall_and_native_arrival_note(
    tmp_path: Path,
) -> None:
    """Repro guards for Auditor-2 P0 #1, #2, #3, #4: deferred messages never leak into check-in/solitary,
    unseen recall while sleeping triggers ZERO ghost wakeups, and native_history_mode preserves wait note."""
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM(responses=["<想>安静独处一会儿</想>", "<想>嗯？</想>\n<说>\n嗯\n</说>"])
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=True)
    try:
        t0 = _cst(2026, 11, 26, 15, 0)
        rt.world.save_embodied(
            EmbodiedState(asleep=False, energy_level=0.75, activity_absorption=0.90, updated_at=t0)
        )
        # Send message while absorbed -> deferred into pending_sensory_inbox (force deferral via asleep)
        rt.world.save_embodied(
            EmbodiedState(asleep=True, energy_level=0.05, activity_absorption=1.0, updated_at=t0)
        )
        res = await rt.ingest_onebot_event(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 20002,
                "message_id": 66601,
                "time": int(t0.timestamp()),
                "raw_message": "秘密测试消息绝对不该在独处里透视到",
                "message": [{"type": "text", "data": {"text": "秘密测试消息绝对不该在独处里透视到"}}],
            }
        )
        assert res.get("sensory_deferred") == "sleeping"

        # Awake check-in & solitary_reflect while message is STILL in pending_sensory_inbox: ZERO telepathic leak!
        rt.world.save_embodied(
            EmbodiedState(asleep=False, energy_level=0.75, activity_absorption=0.90, updated_at=t0)
        )
        feed_non_inbound = rt.qq.render_sensory_feed(t0 + timedelta(minutes=1), is_inbound=False)
        assert "秘密测试消息" not in feed_non_inbound
        hist_non_inbound, burst_non_inbound = rt.mind._build_native_chat_history(
            now_cst=t0 + timedelta(minutes=1), is_inbound=False
        )
        assert "秘密测试消息" not in str(hist_non_inbound) + burst_non_inbound

        # Unseen friend_recall while still deferred -> removes from pending_sensory_inbox -> ZERO ghost wakeup!
        await rt.ingest_onebot_event(
            {
                "post_type": "notice",
                "notice_type": "friend_recall",
                "user_id": 20002,
                "message_id": 66601,
                "time": int((t0 + timedelta(minutes=2)).timestamp()),
            }
        )
        rt.world.save_embodied(
            EmbodiedState(asleep=False, energy_level=0.82, activity_absorption=0.05, updated_at=t0 + timedelta(minutes=5))
        )
        ghost_act = await rt.poll_sensory_inbox(now=t0 + timedelta(minutes=5))
        assert ghost_act is None
        assert target.sent == []

        # Native history mode preserves sensory_arrival_note!
        rt.store.add_message(
            ChatMessage(id=None, speaker="user", text="你洗完澡了吗", at=t0 + timedelta(minutes=6), platform_msg_id="66602")
        )
        _, latest_burst = rt.mind._build_native_chat_history(
            now_cst=t0 + timedelta(minutes=20),
            is_inbound=True,
            sensory_arrival_note="（刚腾出手或醒来拿起手机，看到 约 14 分钟 前发来的未读消息）",
        )
        assert "14 分钟" in latest_burst and "未读消息" in latest_burst
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_audit_p0_quote_reply_dedupe_tag_leak_and_short_continue_guards(tmp_path: Path) -> None:
    """Repro guards for Auditor-2 P0 #8, #9, #10, #12, #13, #14:
    - Quote reply slight-punct dedupe, wrong-bubble index, inline colon tag leak, numeric/exact/Dice match, face segs
    - Standalone [几秒后接着说] triggers confirm_silence (no black hole)
    - short_continue adds 0.0 ambient social pressure & cancels on mid-flight interjection
    - Standalone sticker/react not mislabeled as silence in bookkeeper."""
    # 1) Slight punctuation difference in [引用回复] MUST NOT duplicate bubbles; quotes exact bubble index!
    act_dup, ok = parse_plain_tag_action(
        "<想>回两条</想>\n<说>\n哈哈哈笑死\n在的，胖成煤气罐了！\n</说>\n[引用回复] 橘猫｜在的，胖成煤气罐了"
    )
    assert ok is True
    assert act_dup.messages == ["哈哈哈笑死", "在的，胖成煤气罐了！"]
    assert act_dup.reply_to_bubble_index == 1

    # 2) Inline-colon tag inside <说> MUST NOT leak raw control tag into QQ bubbles!
    act_inline, _ = parse_plain_tag_action(
        "<想>试试</想>\n<说>\n[引用回复：食堂那只橘猫] 胖成煤气罐了\n</说>"
    )
    assert act_inline.messages == ["胖成煤气罐了"]
    assert act_inline.reply_to_snippet == "食堂那只橘猫"

    # 3) Separatorless [几秒后接着说] with digit inside note MUST preserve note!
    act_note, _ = parse_plain_tag_action("<想>嗯</想>\n<说>\n等等\n</说>\n[几秒后接着说] 还有第2点想说")
    assert act_note.continue_seconds == 12
    assert act_note.continue_note == "还有第2点想说"

    # 4) Resolver guards: exclude poke:..., 1-char post-punct, exact `"哈哈"` over `"哈哈镜"`, Dice anti-hijack
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM(
        responses=[
            # Turn 1: standalone [几秒后接着说] without <说> -> confirm_silence fires!
            "<想>先缓两秒组织语言</想>\n[几秒后接着说] 10｜想好再回",
            "<想>还是回一句</想>\n<说>\n等等我刚看到\n</说>",
        ]
    )
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=False)
    try:
        t0 = _cst(2026, 11, 26, 18, 0)
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="[在QQ戳了戳你]", at=t0, modality="poke", platform_msg_id="poke:20002:999"))
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="哈哈", at=t0 + timedelta(seconds=1), platform_msg_id="101"))
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="你觉得哈哈镜好玩吗", at=t0 + timedelta(seconds=2), platform_msg_id="102"))
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="去食堂", at=t0 + timedelta(seconds=3), platform_msg_id="103"))
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="去食堂看橘猫结果橘猫跑了", at=t0 + timedelta(seconds=4), platform_msg_id="104"))

        assert rt.qq._resolve_reply_target_platform_id("你！") == ""
        assert rt.qq._resolve_reply_target_platform_id("哈哈") == "101"
        assert rt.qq._resolve_reply_target_platform_id("去食堂看橘猫结果跑了") == "104"
        assert rt.qq._resolve_reply_target_platform_id("根本不存在的一段话") == ""

        # OneBot quote-reply preserves inline [doge] face segments!
        ob_sent: list[Any] = []
        ob = OneBotReplyTarget(api_url="http://127.0.0.1:1", user_id="20002")

        async def _cap_send(msg: Any) -> dict[str, Any]:
            ob_sent.append(msg)
            return {"status": "ok", "retcode": 0, "data": {"message_id": 1}}

        ob._send_message = _cap_send  # type: ignore[method-assign]
        await ob.reply(content="真的假的[doge]", reply_to_msg_id="104")
        assert ob_sent[0][0] == {"type": "reply", "data": {"id": "104"}}
        assert any(seg.get("type") == "face" for seg in ob_sent[0])

        # Standalone [几秒后接着说] without <说> triggers confirm_silence recovery (ZERO black hole!)
        act_rec = await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="在干嘛呢", at=t0 + timedelta(seconds=10), platform_msg_id="105")],
            now=t0 + timedelta(seconds=10),
        )
        assert len(llm.text_calls) == 2
        assert act_rec.messages == ["等等我刚看到"]

        # short_continue adds 0.0 ambient social pressure!
        p_before = rt.governor.snapshot(t0 + timedelta(seconds=20))["social_pressure"]
        rt.governor.record_wakeup_outcome(wakeup_kind="short_continue", now=t0 + timedelta(seconds=20), spoke_qq=True)
        p_after = rt.governor.snapshot(t0 + timedelta(seconds=20))["social_pressure"]
        assert p_after == p_before

        # Calendar-factual fuzzy past label on Monday at age_days=7.0 MUST NOT say "这周早些时候"!
        from companion_daemon.mind_v3.memory_river import _fuzzy_past_time_label, _soft_hazy_clip

        mon_now = _cst(2026, 11, 23, 10, 0)
        assert _fuzzy_past_time_label(mon_now - timedelta(days=7), mon_now, 7.0) == "大约上周"
        assert _fuzzy_past_time_label(mon_now - timedelta(days=5), mon_now, 5.0) == "大约上周"

        # Delimiter clipping handles ASCII `"` and strips trailing `…`/`：`/`!` cleanly
        c_dq = _soft_hazy_clip('那天他很认真地跟我说:"其实我这段时间一直在犹豫要不要直接回老家找工作发展呢', max_chars=36)
        assert c_dq.count('"') % 2 == 0
        c_ell = _soft_hazy_clip("那天聊起去年的事，他沉默了好一会儿最后才轻轻叹了口气……真的挺无奈的", max_chars=29)
        assert not c_ell.endswith("……")
        c_col = _soft_hazy_clip("今天下午在图书馆三楼角落整理文献的时候学姐凑过来小声问了一句：你还好吗", max_chars=32)
        assert "：…" not in c_col
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_audit_r2_recall_anti_telepathy_negative_napcat_id_and_dual_quote(tmp_path: Path) -> None:
    """Repro guards for Round-2 P0 (proactive checkin + recall anti-telepathy) & P1s
    (NapCat signed negative message_id, dual [引用回复] non-cross-quoting, calm positive mood no false VAN)."""
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM(responses=["<想>刚忙完</想>\n<说>\n刚忙完出来\n</说>"])
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=True)
    try:
        t0 = _cst(2026, 11, 26, 15, 0)
        # 1) P0 anti-telepathy: secret deferred while absorbed -> check-in sends self msg -> user recalls secret ->
        #    _was_message_seen_before_recall MUST return False and NEVER leak secret to LLM!
        rt.world.save_embodied(
            EmbodiedState(asleep=True, energy_level=0.05, activity_absorption=1.0, updated_at=t0)
        )
        await rt.ingest_onebot_event(
            {
                "post_type": "message",
                "message_type": "private",
                "user_id": 20002,
                "message_id": -1928374651,  # NapCat negative 32-bit signed ID!
                "time": int(t0.timestamp()),
                "raw_message": "其实我偷偷暗恋你很久了",
                "message": [{"type": "text", "data": {"text": "其实我偷偷暗恋你很久了"}}],
            }
        )
        # Simulate intervening proactive check-in sending a `self` row while secret is STILL deferred
        rt.world.save_embodied(
            EmbodiedState(asleep=False, energy_level=0.78, activity_absorption=0.85, updated_at=t0 + timedelta(seconds=30))
        )
        await rt.run_living_checkin(now=t0 + timedelta(seconds=30), hint="忙完歇会儿", wakeup_kind="come_back")
        assert len(target.sent) == 1
        # User recalls secret BEFORE poll_sensory_inbox drains it
        rec_res = await rt.ingest_onebot_event(
            {
                "post_type": "notice",
                "notice_type": "friend_recall",
                "user_id": 20002,
                "message_id": -1928374651,
                "time": int((t0 + timedelta(seconds=35)).timestamp()),
            }
        )
        assert rec_res["seen_before_recall"] is False
        # Poll inbox -> ZERO ghost reply, ZERO secret leak!
        assert await rt.poll_sensory_inbox(now=t0 + timedelta(seconds=40)) is None
        assert len(target.sent) == 1

        # 2) NapCat negative 32-bit message_id resolves cleanly for [引用回复]
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="食堂那只橘猫还在吗",
                at=t0 + timedelta(minutes=2),
                platform_msg_id="-1928374652",
            )
        )
        assert rt.qq._resolve_reply_target_platform_id("食堂那只橘猫") == "-1928374652"

        # 3) Dual [引用回复] lines MUST NOT cross-quote bubble #2 onto snippet #1!
        act_dual, _ = parse_plain_tag_action(
            "<想>回两条</想>\n"
            "[引用回复] 食堂那只橘猫｜胖成煤气罐了\n"
            "[引用回复] 明天下雨记得带伞｜好嘞记着啦"
        )
        assert act_dual.reply_to_snippet == "食堂那只橘猫"
        assert act_dual.reply_to_bubble_index == 0
        assert act_dual.messages == ["胖成煤气罐了", "好嘞记着啦"]

        # 4) Structured wake transition clears physical_friction & physical_feel
        rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter", activity="睡觉"),
            now=_cst(2026, 11, 26, 23, 30),
        )
        rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="wake", activity="起床吃早饭"),
            now=_cst(2026, 11, 27, 8, 0),
        )
        w_wake = rt.world.render_present_world(_cst(2026, 11, 27, 8, 5))
        assert "入睡中" not in w_wake
        assert "正在睡觉，没看手机" not in w_wake

        # 5) Calm positive mood ("轻松"/"踏实") + mundane ping does NOT trip VAN phasic jolt!
        tripped_calm, _ = compute_stimulus_salience(
            "今天下午好冷啊",
            prospective_cues=["[还没开始｜大概就在今天下午] 核对毕业申请材料"],
            has_active_affect=False,
            wakeup_kind="inbound_qq",
        )
        assert tripped_calm is False
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_72h_universal_infra_fixes_unread_burst_clock_date_anchor_cot_and_sleep(tmp_path: Path) -> None:
    """Locks the 6 pure universal infrastructure/safety/cache fixes + adversarial boundary cases:
    1) `_build_native_chat_history` preserves ALL trailing unread user buckets spaced >3m apart (even >20 rows!),
       snaps cold-start existing DBs (>48 rows) & >40-row rollovers to the TRUE LIVE TAIL (never ancient rows 1..48),
       and renders `[贴表情]`, `[表情包]` (meme + `qq-face:N`), and `[引用回复]` cleanly;
    2) `deliver_action` with `pacing_enabled=True` on a simulated past clock (multi-bubble!) NEVER time-travels
       `emit_at` to wall-clock `now_shanghai()`, and pure/whitespace-only `react_emoji` persists `modality='react'`;
    3) Relative date anchoring (`明天` -> `明天（11-27）`) NEVER corrupts non-date Chinese compounds (`午后天气`,
       `下课后天都黑了`, `然后天天`, `后天努力`, `清明天气`, `如今天气`), NEVER produces unclosed `（` on truncation,
       and `prospective_countdown_cues` anchors ONLY cross-day records while treating shared & private cues equally;
    4) `parse_plain_tag_action` rejects truncated CoT & paired `<think>...<说>...</说>...</think>` leaks,
       strips stray `</think:HEX>`, and rescues clean trailing `<说>\n...\n</说>` blocks (even with everyday words
       like `包在我身上` / `第一条地铁` after an earlier unclosed draft);
    5) Sleep boundary reset clears overnight ephemeral `appearance` back to default & clears `sleep_started_at`.
    """
    store = MindV3Store(tmp_path / "audit72h.sqlite")
    cfg = _make_config(tmp_path)
    mem = MemoryRiver(cfg, store)
    mind = MindCore(cfg, store, mem, _StubPlainLLM())

    # 1a) 4 trailing unread user messages spaced 6 minutes apart + react/sticker/quote history rendering
    t_base = _cst(2026, 11, 27, 13, 0)
    store.add_message(ChatMessage(id=None, speaker="user", text="早安", at=_cst(2026, 11, 27, 8, 0), platform_msg_id="-1"))
    store.add_message(ChatMessage(id=None, speaker="self", text="早呀", at=_cst(2026, 11, 27, 8, 5), platform_msg_id="10", reply_to_msg_id="-1"))
    store.add_message(ChatMessage(id=None, speaker="self", text="[贴表情:笑哭]", at=_cst(2026, 11, 27, 8, 6), modality="react", reply_to_msg_id="-1"))
    store.add_message(ChatMessage(id=None, speaker="self", text="[QQ表情:qq-face:178]", at=_cst(2026, 11, 27, 8, 7), modality="sticker", platform_msg_id="11"))
    store.add_message(ChatMessage(id=None, speaker="self", text="[表情包:猫猫探头]", at=_cst(2026, 11, 27, 8, 8), modality="sticker", platform_msg_id="12"))
    burst_specs = [
        (_cst(2026, 11, 27, 13, 18), "食堂刷卡余额不足社死", "-2"),
        (_cst(2026, 11, 27, 13, 24), "东门难喝冰美式叫啥", "-3"),
        (_cst(2026, 11, 27, 13, 30), "刷到离谱猫视频", "-4"),
        (_cst(2026, 11, 27, 13, 36), "我平时不吃葱还是不吃香菜", "-5"),
    ]
    for ts, txt, pid in burst_specs:
        store.add_message(ChatMessage(id=None, speaker="user", text=txt, at=ts, platform_msg_id=pid))
    hist, latest = mind._build_native_chat_history(now_cst=_cst(2026, 11, 27, 13, 45), is_inbound=True)
    assert len(hist) == 2
    assert "[引用回复] 早安｜早呀" in hist[1]["content"]
    assert "[贴表情] 笑哭" in hist[1]["content"]
    assert "[表情包] qq-face:178" in hist[1]["content"]
    assert "[QQ表情:" not in hist[1]["content"]  # No broken unclosed bracket!
    assert "[表情包] 猫猫探头" in hist[1]["content"]
    for ts, txt, _ in burst_specs:
        assert txt in latest, f"Silently dropped unread bucket: {txt}"
        assert f"[{ts.strftime('%m-%d %H:%M')}]" in latest

    # 1b) Epoch-anchored chunking keeps history_messages[0] frozen across turns until >40 rows
    first_turn_before = hist[0]["content"]
    for i in range(10):
        store.add_message(
            ChatMessage(id=None, speaker="self", text=f"回{i}", at=t_base + timedelta(minutes=50 + i * 5), platform_msg_id=str(100 + i))
        )
        store.add_message(
            ChatMessage(id=None, speaker="user", text=f"问{i}", at=t_base + timedelta(minutes=52 + i * 5), platform_msg_id=str(-100 - i))
        )
    hist_after, _ = mind._build_native_chat_history(now_cst=_cst(2026, 11, 27, 16, 0), is_inbound=True)
    assert hist_after[0]["content"] == first_turn_before

    # 1c) Cold-start existing DB (>48 rows, unset anchor) MUST snap to TRUE LIVE TAIL (zero ancient rows 1..48 bug!)
    store_cold = MindV3Store(tmp_path / "cold60.sqlite")
    mind_cold = MindCore(cfg, store_cold, MemoryRiver(cfg, store_cold), _StubPlainLLM())
    t_cold = _cst(2026, 11, 27, 9, 0)
    for i in range(30):
        store_cold.add_message(ChatMessage(id=None, speaker="user", text=f"历史问{i}", at=t_cold + timedelta(minutes=i * 5), platform_msg_id=str(-1000 - i)))
        store_cold.add_message(ChatMessage(id=None, speaker="self", text=f"历史答{i}", at=t_cold + timedelta(minutes=i * 5 + 1), platform_msg_id=str(1000 + i)))
    store_cold.add_message(ChatMessage(id=None, speaker="user", text="最新现场消息999", at=t_cold + timedelta(minutes=200), platform_msg_id="-9999"))
    hist_cold, latest_cold = mind_cold._build_native_chat_history(now_cst=t_cold + timedelta(minutes=201), is_inbound=True)
    assert "最新现场消息999" in latest_cold
    assert "历史问0" not in (hist_cold[0]["content"] if hist_cold else "")
    assert int(store_cold.load_kv("native_history_anchor_id", 0) or 0) > 30

    # 1d) >40-row rollover with 25 trailing unread user messages MUST preserve ALL 25 unread messages!
    for u_i in range(25):
        store_cold.add_message(
            ChatMessage(id=None, speaker="user", text=f"连发未读第{u_i}条", at=t_cold + timedelta(minutes=205 + u_i * 4), platform_msg_id=str(-2000 - u_i))
        )
    _, latest_25 = mind_cold._build_native_chat_history(now_cst=t_cold + timedelta(minutes=350), is_inbound=True)
    for u_i in range(25):
        assert f"连发未读第{u_i}条" in latest_25
    store_cold.close()

    # 2) Simulated far-past clock with pacing_enabled=True & multi-bubble MUST NOT jump emit_at to wall-clock!
    class _MiniTarget:
        def __init__(self) -> None:
            self._seq = 500

        async def reply(self, content: str = "", reply_to_msg_id: str = "", **kw: Any) -> dict[str, Any]:
            self._seq += 1
            return {"status": "ok", "retcode": 0, "data": {"message_id": self._seq}}

        async def react_with_emoji(self, msg_id: str, emoji_id: str) -> dict[str, Any]:
            return {"status": "ok", "retcode": 0}

    target = _MiniTarget()
    qq = QQChannelPlugin(cfg, store, MediaPlugin(cfg, store), reply_target_factory=lambda: target, pacing_enabled=True)
    sim_now = _cst(2025, 3, 15, 8, 45)  # Far from wall-clock!
    await qq.deliver_action(MindAction(messages=["早，刚醒", "先去接杯水"]), now=sim_now)
    own_pair = store.recent_own_messages(2)
    assert len(own_pair) == 2
    for om in own_pair:
        assert abs((om.at.astimezone(SHANGHAI_TZ) - sim_now).total_seconds()) < 30.0
    assert own_pair[1].at >= own_pair[0].at

    # Pure / whitespace-only react_emoji persists modality='react' into history!
    await qq.deliver_action(
        MindAction(messages=["   "], react_emoji="笑哭"),
        now=_cst(2025, 3, 15, 8, 47),
        reply_to_platform_id="-5",
    )
    last_own = store.recent_own_messages(1)[-1]
    assert last_own.modality == "react"
    assert "笑哭" in last_own.text

    # 3) Compound-safe relative date anchoring + bracket-safe clipping + cross-day-only prospective cues
    ref_day = _cst(2026, 11, 26, 22, 30)
    non_date_compounds = (
        "下课后天都黑了",
        "午后天气转晴",
        "降温后天气变冷",
        "然后天天去图书馆",
        "以后天天早睡",
        "雨后天晴",
        "清明天气很好",
        "如今天气变冷了",
        "古今天下",
        "后天性近视",
        "后天努力比先天重要",
        "今天天气真好",
        "洗完澡后天冷了",
        "出门后天暗了",
    )
    for phrase in non_date_compounds:
        assert _anchor_relative_dates(phrase, ref_day) == phrase, f"Corrupted compound: {phrase}"

    assert _anchor_relative_dates("约好明天下午三点开会", ref_day) == "约好明天（11-27）下午三点开会"
    assert _anchor_relative_dates("他说明天下午三点一起核对比赛报名表", ref_day) == "他说明天（11-27）下午三点一起核对比赛报名表"
    assert _anchor_relative_dates("周祺说明晚去吃黄鱼面", ref_day) == "周祺说明晚（11-27）去吃黄鱼面"
    assert _anchor_relative_dates("导员说明早九点交材料", ref_day) == "导员说明早（11-27）九点交材料"
    assert _anchor_relative_dates("报名表明天截止", ref_day) == "报名表明天（11-27）截止"
    assert _anchor_relative_dates("学生证明天去领", ref_day) == "学生证明天（11-27）去领"
    assert _anchor_relative_dates("帮我查明天车票", ref_day) == "帮我查明天（11-27）车票"
    assert _anchor_relative_dates("小林明天生日", ref_day) == "小林明天（11-27）生日"
    assert _anchor_relative_dates("今天生病了没去上课", ref_day) == "今天（11-26）生病了没去上课"
    assert _anchor_relative_dates("今天下午三点去图书馆", ref_day) == "今天（11-26）下午三点去图书馆"
    assert _anchor_relative_dates("明天晴天就去公园", ref_day) == "明天（11-27）晴天就去公园"
    assert _anchor_relative_dates("约好后天下午去书店", ref_day) == "约好后天（11-28）下午去书店"
    assert _anchor_relative_dates("大后天交论文初稿", ref_day) == "大后天（11-29）交论文初稿"
    assert _anchor_relative_dates("今天晚上聚餐", ref_day) == "今天（11-26）晚上聚餐"
    # Bracket-safe clipping NEVER leaves unclosed `（`
    clipped = _safe_clip_zh("约好明天（11-27）下午三点", 7)
    assert "（" not in clipped and clipped == "约好明天"

    await mind._apply_notebook_update(
        MindAction(
            messages=["记着呢"],
            notebook_update={
                "new_concrete_anchor": "约好明天下午三点一起核对比赛报名表",
                "add_lingering_thought": "明天下午得记得核对报名表",
            },
        ),
        now_cst=ref_day,
        wakeup_kind="inbound_qq",
    )
    assert any("明天（11-27）" in a for a in mind.notebook.concrete_anchors)
    assert any("明天（11-27）" in t for t in mind.notebook.lingering_thoughts)

    await mem.add_episodic(
        kind="self_event",
        text="明天傍晚六点半把图书馆书续借",
        occurred_at=_cst(2026, 11, 26, 20, 0),
        known_by={"self"},
        prospective_at=_cst(2026, 11, 27, 18, 30),
        embed=False,
    )
    # Same calendar day: NO redundant double-anchoring!
    cues_same_day = mem.prospective_countdown_cues(_cst(2026, 11, 26, 22, 0))
    assert any("图书馆" in c and "实为" not in c and "私下安排" in c for c in cues_same_day)
    # Next calendar day: cross-day anchor attached cleanly, shared & private treated equally!
    cues_next_day = mem.prospective_countdown_cues(_cst(2026, 11, 27, 13, 30))
    assert any("图书馆" in c and "实为今天11-27" in c and "私下安排" in c for c in cues_next_day)

    # 4) Parser anti-leak (truncated CoT + paired <think> in content + orphan </think:HEX>) AND valid rescue
    cot_leak_act, cot_ok = parse_plain_tag_action(
        "",
        reasoning="用户发来哈哈。但协议说“每条气泡各占一行包在 <说> 和 </说> 之间”，第一条气泡写啥好呢",
    )
    assert cot_ok is False and cot_leak_act.messages == []
    paired_leak_act, paired_ok = parse_plain_tag_action(
        "<think>协议说包在 <说> 和 </说> 之间</think>\n<想>正常回就行</想>\n<说>\n好的呀\n</说>"
    )
    assert paired_ok is True and paired_leak_act.messages == ["好的呀"]
    hex_act, hex_ok = parse_plain_tag_action(
        "<想>笑一下就够了。</think:6124c78e></想>\n<说>\n知道就好\n</说>"
    )
    assert hex_ok is True and "think:6124" not in hex_act.inner_thought and hex_act.messages == ["知道就好"]
    # Valid trailing rescue in `reasoning` (even after an earlier unclosed draft and containing everyday words!)
    rescue_act, rescue_ok = parse_plain_tag_action(
        "",
        reasoning="先起个头 <说>\n算了重写\n<说>\n包在我身上\n第一条地铁发车了\n</说>",
    )
    assert rescue_ok is True and rescue_act.messages == ["包在我身上", "第一条地铁发车了"]

    # 5) Sleep boundary reset clears overnight ephemeral appearance & stale sleep_started_at!
    we_sleep = WorldEngine(cfg, store, _StubPlainLLM())
    meta0 = we_sleep._load_meta()
    meta0["sleep_started_at"] = _cst(2026, 11, 27, 1, 30).isoformat()
    we_sleep._save_meta(meta0, at=_cst(2026, 11, 27, 1, 30))
    we_sleep.save_embodied(
        EmbodiedState(
            asleep=True,
            appearance="刚洗完澡，头发半湿，肩上搭着毛巾",
            updated_at=_cst(2026, 11, 27, 2, 0),
        )
    )
    woke_e = we_sleep.reset_affect_on_sleep(now=_cst(2026, 11, 27, 8, 35), slept_hours=6.5, save=True)
    assert "半湿" not in woke_e.appearance
    assert woke_e.appearance == EmbodiedState().appearance
    assert "sleep_started_at" not in we_sleep._load_meta()
    store.close()


@pytest.mark.asyncio
async def test_track_a_due_wakes_fractional_seconds_and_world_engine_raw_entity_grounding(tmp_path: Path) -> None:
    """Locks two pure Track-A deterministic engineering fixes:
    1) `store.due_wakes(now)` parses datetimes instead of raw ISO string comparison so fractional-second
       `due_at` timestamps (e.g. from float typing cadence delays) NEVER fail `due_at <= now` at the same second;
    2) `WorldEngine` reads un-faded raw historical records from SQLite when grounding external world actions
       (so the physical world preserves true past entity names like `白雾` instead of fabricating new names,
       while `MindCore` / `MemoryRiver` keeps 100% authentic subjective FTT fading!).
    """
    store = MindV3Store(tmp_path / "track_a_infra.sqlite")
    cfg = _make_config(tmp_path)
    mem = MemoryRiver(cfg, store)

    # 1) Fractional-second `due_at` MUST be returned when `due_at <= now` (and NOT when `due_at > now`!)
    t_exact = _cst(2026, 11, 27, 15, 52, 20)
    t_frac_before = t_exact - timedelta(milliseconds=150)  # 15:52:19.850000+08:00
    t_frac_same_sec_after = t_exact + timedelta(milliseconds=370)  # 15:52:20.370000+08:00
    # Critically: t_exact_with_micros == t_exact (000000 vs no micros) & t_frac_equal_before
    store.schedule_wake(
        ScheduledWake(
            wake_id="w-before",
            kind="short_continue",
            due_at=t_frac_before,
            note="先到",
            messages=[],
            created_after_msg_id=1,
            status="pending",
        )
    )
    store.schedule_wake(
        ScheduledWake(
            wake_id="w-exact-frac",
            kind="short_continue",
            due_at=t_exact + timedelta(microseconds=500000),
            note="半秒后",
            messages=[],
            created_after_msg_id=1,
            status="pending",
        )
    )
    store.schedule_wake(
        ScheduledWake(
            wake_id="w-after",
            kind="short_continue",
            due_at=t_frac_same_sec_after + timedelta(seconds=2),
            note="未到",
            messages=[],
            created_after_msg_id=1,
            status="pending",
        )
    )
    # Query at 15:52:20.500000 -> both w-before and w-exact-frac are due, w-after is NOT!
    due1 = store.due_wakes(t_exact + timedelta(microseconds=500000))
    assert [w.wake_id for w in due1] == ["w-before", "w-exact-frac"]
    # Query at 15:52:21 (no microseconds!) -> previously `.500000+08:00 <= +08:00` failed on same second;
    # at 15:52:20.500000 <= 15:52:21 -> strictly due and sorted chronologically!
    due2 = store.due_wakes(t_exact + timedelta(seconds=1))
    assert [w.wake_id for w in due2] == ["w-before", "w-exact-frac"]
    # Same-second guard: 15:52:20.500000 MUST NOT fire at 15:52:20.000000!
    due0 = store.due_wakes(t_exact)
    assert [w.wake_id for w in due0] == ["w-before"]

    # 2) WorldEngine objective reality sees un-faded raw entity `白雾`, while MemoryRiver FTT still fades it!
    cafe = await mem.add_episodic(
        kind="episodic_chat",
        text=(
            "那天晚上聊起华师大周边几家网红咖啡馆和老食堂各种踩雷的奇葩经历，他说自己上次陪同学冒着小雨绕着校园东门外头逛了整整两大圈，"
            "连着踩了好几个又贵又难喝的坑，最后吐槽说以后再也不去东门拐角那家叫「白雾」的冰美式店了。"
        ),
        occurred_at=_cst(2026, 11, 4, 19, 20),
        known_by={"self", "user"},
        embed=False,
    )
    # Confirm subjective FTT STILL fades `白雾` for MindCore (zero compromise to subjective forgetting!)
    faded = mem.format_with_fading(cafe, _cst(2026, 11, 28, 13, 30))
    assert "白雾" not in faded

    # Confirm WorldEngine prompt builder grounds objective reality with the raw un-faded `白雾` record!
    we = WorldEngine(cfg, store, _StubPlainLLM())
    store.save_kv("pending_life_intention", "出门去东门那排咖啡馆看看上次吐槽那家招牌", at=_cst(2026, 11, 28, 12, 0))
    we_prompt = we._build_world_step_user_prompt(
        _cst(2026, 11, 28, 13, 30),
        just_woke_up=False,
        slept_hours=None,
        elapsed_hours=2.0,
        prev_location="宿舍",
        prev_activity="休息",
        needs_daily_outfit=False,
        texture_seed=None,
    )
    assert "客观历史事实底账" in we_prompt
    assert "白雾" in we_prompt
    store.close()


@pytest.mark.asyncio
async def test_track_b_direction_a_context_hygiene_anti_echo_and_tier1_promotion(tmp_path: Path) -> None:
    """Locks ALL Direction A structural context hygiene invariants (rollback-sensitive, ZERO vacuous checks):
    1) Runtime single-point Tier-1 `macro_life_horizon` projection across inbound, proactive, and solitary
       reflection (present in `system_prompt`, 0x duplicate in `user_prompt`) + OpenRouter Day-0 dual breakpoint;
    2) `_render_active_inner_thread` & `set_pending_inner_thoughts` anti-echo caps + `_soft_hazy_clip`
       leading-quote anti-decapitation;
    3) `_render_fresh_solitary_residue` preserves Equal Treatment (<=2 compact traces, 18h synced with WorldEngine,
       ZERO arbitrary QQ turn-count erasure) + leading-quote balanced clipping;
    4) Rollback-sensitive `_measure_self_repetition_cue`: verified `locked_opener == ""` with non-empty
       `repeated_bigrams` produces ZERO dynamic per-word nagging, while true `locked_opener` still fires;
    5) `MemoryRiver.spontaneous_recall` Step 3 dense/hybrid/low-bandwidth math (pure semantic works even on
       `low_bandwidth=True`, ungrounded lexical collisions with `dense < 0.56` rejected);
    6) `is_substantive_deep_turn` (`has_acute_tension_affect`) prevents calm short pings from mis-expanding
       prehistory while keeping mild hurt, long warm chat, and independent `low_bandwidth` intact;
    7) `apply_sleep_homeostasis` preserves dated overnight grievances; list `resolved_thought_keyword` clears errands.
    """
    import math as _math
    from companion_daemon.mind_v3.llm_client import build_openrouter_payload
    from companion_daemon.mind_v3.models import EpisodicMemory
    from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
        detect_opener_and_phrase_lockin,
    )

    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=_FakeReplyTarget, pacing_enabled=False)
    try:
        store = rt.store
        mem = rt.memory
        we = rt.world
        mind = rt.mind
        t0 = _cst(2026, 11, 27, 21, 0)

        # 1) Runtime single-point Tier-1 `macro_life_horizon` across ALL 3 MindCore entry points + OpenRouter Day-0 split
        store.save_kv(
            "macro_life_horizon",
            {
                "life_arcs": [{"arc": "嘉兴老街书店秋冬流水", "stage": "月底想回去看看爸爸的腰", "next_inflection": "月底周末"}],
                "settled_milestones": ["秋季校园征文已顺利提交"],
            },
            at=t0,
        )
        assert mind.evolving_chronicle_block == ""  # Day 0-6: no evolving_chronicle yet!
        sys_prompt = mind.effective_system_prompt
        assert "嘉兴老街书店秋冬流水" in sys_prompt and "秋季校园征文已顺利提交" in sys_prompt
        # W3 removed from render_present_world regardless of compact_inbound (single landing spot in Tier-1!)
        assert "近期跨周/跨月人生主线" not in we.render_present_world(t0, compact_inbound=True)
        assert "嘉兴老街书店秋冬流水" not in we.render_present_world(t0, compact_inbound=False)

        # OpenRouter dual-breakpoint preserves immutable Tier-0 static_prefix even on Day 0-6!
        or_payload = build_openrouter_payload(
            model="test-model",
            system_prompt=sys_prompt,
            user_prompt="hi",
            temperature=0.7,
        )
        sys_blocks = or_payload["messages"][0]["content"]
        assert isinstance(sys_blocks, list) and len(sys_blocks) == 2
        assert sys_blocks[0]["text"] == mind.static_prefix
        assert sys_blocks[0]["cache_control"] == {"type": "ephemeral"}
        assert "嘉兴老街书店秋冬流水" in sys_blocks[1]["text"]
        assert sys_blocks[1]["cache_control"] == {"type": "ephemeral"}

        # All 3 runtime entry points (inbound, proactive living_checkin, solitary_reflection): 1x Tier-1, 0x user_prompt dup!
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="今天挺凉的", at=t0, platform_msg_id="tb-1")],
            now=t0,
        )
        await rt.run_living_checkin(now=t0 + timedelta(minutes=15), wakeup_kind="living_checkin", hint="日常走神")
        await rt.run_solitary_reflection(now=t0 + timedelta(minutes=30), force=True, reason_hint="自己静静想一会儿")
        assert len(llm.text_calls) >= 3
        for call in llm.text_calls[-3:]:
            assert "嘉兴老街书店秋冬流水" in call["system_prompt"]
            assert "嘉兴老街书店秋冬流水" not in call["user_prompt"]

        # 2) Single-slot `active_inner_thread`: replaces older slot & leading-quote balanced clipping!
        long_quoted = "“" + "其实心里一直还在惦记月底回老街帮家里整理书架和看看爸爸复查的事，顺便把论文提纲再过一遍，" * 3 + "”"
        mind.record_inner_thought_thread("前两轮旧状态：吹风机还搁在腿边温温的，先慢慢把发尾吹干", now=t0)
        mind.record_inner_thought_thread(long_quoted, now=t0 + timedelta(minutes=6))
        rendered_thread = mind._render_active_inner_thread(now_cst=t0 + timedelta(minutes=10))
        assert rendered_thread.count("\n- [") == 1
        assert "吹风机还搁在腿边" not in rendered_thread
        assert rendered_thread.endswith("…”")

        # 3) Event-linked solitary reflection attaches 1 line under its WorldEvent (zero standalone section)
        ev_sol = WorldEvent(
            event_id="we:sol-attach-1",
            occurred_at=t0 - timedelta(hours=1),
            causal_weight="causal",
            summary="妈妈发来消息说老街书店门口雨棚修好了",
        )
        store.add_world_event(ev_sol)
        long_imp = "「" + "刚才听妈妈说老街书店门口雨棚修好了，爸爸的腰也缓和了不少，听完心里松了口气，" * 3 + "」"
        store.save_kv(
            "solitary_reflections",
            [{"at": t0.isoformat(), "event_id": "we:sol-attach-1", "impression": long_imp, "thought": "松口气"}],
            at=t0,
        )
        wb_sol = we.render_present_world(t0 + timedelta(minutes=25), compact_inbound=True)
        assert "当时心里记着：" in wb_sol and "老街书店门口雨棚" in wb_sol
        assert any("当时心里记着：" in ln and ln.endswith("…」）") for ln in wb_sol.splitlines())

        # 4) Rollback-sensitive `_measure_self_repetition_cue`: distinct openers => locked_opener == "" & repeated_bigrams!
        distinct_self_replies = [
            "打印件那边今天我核对好格式了，回头发你确认文件",
            "刚看了下打印件和这边文件，页码好像差了一页",
            "嗯这边打印件我重新导出了一版文件，晚点再核对",
        ]
        lockin_check = detect_opener_and_phrase_lockin(distinct_self_replies)
        assert lockin_check.locked_opener == ""
        assert bool(lockin_check.repeated_bigrams)  # Proves old code WOULD have fired `elif lockin.repeated_bigrams:`!
        for idx, txt in enumerate(distinct_self_replies):
            base = t0 + timedelta(minutes=40 + idx * 5)
            store.add_message(ChatMessage(id=None, speaker="user", text=f"聊{idx}", at=base))
            store.add_message(ChatMessage(id=None, speaker="self", text=txt, at=base + timedelta(seconds=10)))
        cue = mind._measure_self_repetition_cue(now=t0 + timedelta(minutes=60)) or ""
        assert "起头" not in cue
        assert "多次出现" not in cue
        assert "换种说法" not in cue

        # True `locked_opener` guard STILL fires cleanly!
        for idx in range(3):
            base = t0 + timedelta(minutes=70 + idx * 5)
            store.add_message(ChatMessage(id=None, speaker="user", text=f"再聊{idx}", at=base))
            store.add_message(
                ChatMessage(
                    id=None,
                    speaker="self",
                    text=f"哈哈其实吧第{idx}次说也是这样",
                    at=base + timedelta(seconds=10),
                )
            )
        cue_opener = mind._measure_self_repetition_cue(now=t0 + timedelta(minutes=90)) or ""
        assert "起头" in cue_opener

        # 5) MemoryRiver Step 3 dense/hybrid/low-bandwidth/noise-rejection math
        def _unit_vec(cos_x: float) -> list[float]:
            return [cos_x, _math.sqrt(max(0.0, 1.0 - cos_x * cos_x)), 0.0, 0.0]

        async def _fake_embed(_text: str) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

        mem.embed_text = _fake_embed  # type: ignore[method-assign]
        mem.prehistory = [
            EpisodicMemory(
                mem_id="pre:pure63",
                kind="prehistory",
                text="小学同桌搬家前送我一枚铁皮铅笔盒，后来一直收在抽屉最里层。",
                occurred_at=_cst(2016, 6, 1, 12, 0),
                known_by={"self"},
                embedding=_unit_vec(0.63),
            ),
            EpisodicMemory(
                mem_id="pre:pure70",
                kind="prehistory",
                text="高三寒假蹲在老街柜台后头帮爸妈核对年底进书账本到半夜。",
                occurred_at=_cst(2023, 1, 15, 22, 0),
                known_by={"self"},
                embedding=_unit_vec(0.70),
            ),
            EpisodicMemory(
                mem_id="pre:lex_noise45",
                kind="prehistory",
                text="下午连着改了三版活动方案，像个打字机一样机械核对表格。",
                occurred_at=_cst(2024, 5, 10, 15, 0),
                known_by={"self"},
                embedding=_unit_vec(0.45),
            ),
            EpisodicMemory(
                mem_id="pre:hybrid58",
                kind="prehistory",
                text="下午改完三版方案后沿着方案展板走廊走了两圈才松口气。",
                occurred_at=_cst(2024, 10, 10, 16, 0),
                known_by={"self"},
                embedding=_unit_vec(0.58),
            ),
        ]
        probe_q = "下午连着改了三版方案感觉像打字机"
        hits_normal = await mem.spontaneous_recall(probe_q, now=t0, top_k_prehistory=4, low_bandwidth=False)
        hits_low = await mem.spontaneous_recall(probe_q, now=t0, top_k_prehistory=4, low_bandwidth=True)
        joined_normal = "\n".join(hits_normal)
        joined_low = "\n".join(hits_low)
        assert "铁皮铅笔盒" in joined_normal  # pure dense=0.63 passes normal
        assert "进书账本" in joined_normal  # pure dense=0.70 passes normal
        assert "展板走廊" in joined_normal  # hybrid dense=0.58 + lex passes normal
        assert "机械核对表格" not in joined_normal  # casual lex noise with dense=0.45 REJECTED!
        assert "进书账本" in joined_low  # pure dense=0.70 passes even on low_bandwidth (was impossible before!)
        assert "铁皮铅笔盒" not in joined_low and "机械核对表格" not in joined_low

        # 6) `is_substantive_deep_turn` (`has_acute_tension_affect`) boundary + independent `low_bandwidth`
        recall_kwargs_log: list[dict[str, Any]] = []

        async def _spy_recall(query: str, *, now: datetime, **kwargs: Any) -> list[str]:
            recall_kwargs_log.append(dict(kwargs))
            return []

        mem.spontaneous_recall = _spy_recall  # type: ignore[method-assign]
        t_deep = t0 + timedelta(hours=3)
        # Clear recent chain so chain_substantive_count == 0
        mind.notebook.dominant_tide = ""
        mind.notebook.current_mood = "平静轻松"
        await mind._build_sensory_prompt(
            now_cst=t_deep,
            wakeup_kind="inbound_qq",
            world_block="安静宿舍",
            qq_feed_block="小林：今天风好大",
            query_hint="今天风好大",
            energy_level=0.80,
            phasic_jolt=False,
        )
        assert recall_kwargs_log[-1]["top_k_prehistory"] == 1
        assert recall_kwargs_log[-1]["prehistory_max_chars"] == 220
        assert recall_kwargs_log[-1]["low_bandwidth"] is False

        # Mild tension affect (`hurt`) unlocks full 460-char prehistory expansion
        mind.notebook.current_mood = "心里有点委屈难受"
        await mind._build_sensory_prompt(
            now_cst=t_deep,
            wakeup_kind="inbound_qq",
            world_block="安静宿舍",
            qq_feed_block="小林：今天风好大",
            query_hint="今天风好大",
            energy_level=0.80,
            phasic_jolt=False,
        )
        assert recall_kwargs_log[-1]["top_k_prehistory"] == 2
        assert recall_kwargs_log[-1]["prehistory_max_chars"] == 460
        assert recall_kwargs_log[-1]["low_bandwidth"] is False

        # Long warm substantive message unlocks full 460-char expansion even under calm warm mood
        mind.notebook.current_mood = "平静轻松"
        await mind._build_sensory_prompt(
            now_cst=t_deep,
            wakeup_kind="inbound_qq",
            world_block="安静宿舍",
            qq_feed_block="小林：我昨晚突然想起你之前提过小时候守着老街书店看雨的样子，觉得挺难得的",
            query_hint="我昨晚突然想起你之前提过小时候守着老街书店看雨的样子，觉得挺难得的",
            energy_level=0.80,
            phasic_jolt=False,
        )
        assert recall_kwargs_log[-1]["top_k_prehistory"] == 2
        assert recall_kwargs_log[-1]["prehistory_max_chars"] == 460
        assert recall_kwargs_log[-1]["low_bandwidth"] is False

        # Exhausted low energy independently flips `low_bandwidth=True`
        await mind._build_sensory_prompt(
            now_cst=t_deep,
            wakeup_kind="inbound_qq",
            world_block="安静宿舍",
            qq_feed_block="小林：睡了吗",
            query_hint="睡了吗",
            energy_level=0.15,
            phasic_jolt=False,
        )
        assert recall_kwargs_log[-1]["low_bandwidth"] is True

        # 7) Overnight sleep (<8h pre-sleep) keeps dated unresolved grievances once; >=8h archives to MemoryRiver!
        await mind._apply_notebook_update(
            MindAction(
                messages=["嗯"],
                notebook_update={"add_lingering_thought": "今晚他爽约还敷衍，心里还有点堵"},
            ),
            now_cst=_cst(2026, 11, 27, 23, 50),
            wakeup_kind="inbound_qq",
        )
        mind.notebook.lingering_thoughts.append("嘉兴老街书店年底的账")
        assert any("今晚（11-27）" in t for t in mind.notebook.lingering_thoughts)
        mind.apply_sleep_homeostasis(now=_cst(2026, 11, 28, 7, 40), slept_well=True)
        assert any("11-27" in t and "爽约" in t for t in mind.notebook.lingering_thoughts)
        assert any("嘉兴老街书店年底的账" in t for t in mind.notebook.lingering_thoughts)

        mind.notebook.lingering_thoughts.extend(["论文提纲第三部分", "借书到期日"])
        await mind._apply_notebook_update(
            MindAction(messages=[], notebook_update={"resolved_thought_keyword": ["论文提纲", "借书"]}),
            now_cst=_cst(2026, 11, 28, 10, 0),
            wakeup_kind="inbound_qq",
        )
        assert all("论文提纲" not in t and "借书" not in t for t in mind.notebook.lingering_thoughts)
        assert any("嘉兴老街书店" in t for t in mind.notebook.lingering_thoughts)
        assert any("爽约" in t for t in mind.notebook.lingering_thoughts)

        # Next night after >=8h daytime hang, "11-27 爽约" sinks as shared chat memory while
        # unknown-origin manual entry "嘉兴老街书店年底的账" fails closed to private `{"self"}`!
        mind.apply_sleep_homeostasis(now=_cst(2026, 11, 29, 7, 40), slept_well=True)
        assert all("爽约" not in t for t in mind.notebook.lingering_thoughts)
        assert any("爽约" in m.text and "user" in m.known_by for m in rt.store.all_active_memories(limit=50))
        ledger_mems = [m for m in rt.store.all_active_memories(limit=50) if "年底的账" in m.text]
        assert len(ledger_mems) == 1 and ledger_mems[0].known_by == {"self"}
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_track_a_wave2_unembedded_prehistory_guard_logical_chain_bookkeeper_world_sync_and_continue_flood(
    tmp_path: Path,
) -> None:
    """Locks 5 deterministic Track A Wave-2 engineering fixes:
    1) Mixed-corpus unembedded `prehistory` rows cannot bypass BGE floors on 2 generic bigrams,
       while exact high-overlap unembedded rows (>=4 bigrams, lex>=0.50) and fully offline corpora still work;
    2) `_collect_logical_chat_turns` prevents Celia's own multi-bubble Turn-1 reply from self-tripping VAN
       `ongoing_deep_chain`, and `_build_multicue_recall_query` never injects prior bubbles into `_LOW_INFO_RE` fillers;
    3) `bookkeep_turns` receives recent `WorldEvent` progress (across day boundaries) so completed errands resolve;
    4) `_apply_notebook_update` supersedes semantically duplicate `undercurrents` (BGE cos>=0.72) in-place
       without touching orthogonal topics, and accepts list `resolved_undercurrent_keyword`;
    5) `channel_qq.deliver_action` suppresses `short_continue` behind >=3-bubble bursts while allowing <=2 bubbles.
    """
    import math as _math
    from companion_daemon.mind_v3.models import EpisodicMemory, WorldEvent

    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=False)
    try:
        store = rt.store
        mem = rt.memory
        mind = rt.mind
        t0 = _cst(2026, 11, 28, 15, 0)

        # 1) Mixed-corpus unembedded prehistory guard
        async def _fake_embed_pre(_text: str) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

        mem.embed_text = _fake_embed_pre  # type: ignore[method-assign]
        mem.prehistory = [
            EpisodicMemory(
                mem_id="pre:emb_irrel",
                kind="prehistory",
                text="梅雨季在图书馆四楼窗边整理旧诗刊目录。",
                occurred_at=_cst(2025, 6, 1, 10, 0),
                known_by={"self"},
                embedding=[0.40, _math.sqrt(1.0 - 0.16), 0.0, 0.0],
            ),
            EpisodicMemory(
                mem_id="pre:unemb_2bi_noise",
                kind="prehistory",
                text="2021年妈妈固定每周抽一晚出门学跳舞，其实只是想放松一下心情。",
                occurred_at=_cst(2021, 5, 1, 19, 0),
                known_by={"self"},
                embedding=None,
            ),
            EpisodicMemory(
                mem_id="pre:unemb_exact",
                kind="prehistory",
                text="老街书店角落翻出表情包猫猫探头和旧诗集涂鸦本，逗得大家哈哈笑。",
                occurred_at=_cst(2022, 8, 1, 14, 0),
                known_by={"self"},
                embedding=None,
            ),
        ]
        # Query shares only 2 bigrams ("其实", "只是") with `unemb_2bi_noise` -> REJECTED in mixed corpus!
        q_mixed = "我其实只是随口问问猫猫探头表情包和旧诗集涂鸦本的事"
        hits_mixed = "\n".join(await mem.spontaneous_recall(q_mixed, now=t0, top_k_prehistory=3, low_bandwidth=False))
        assert "学跳舞" not in hits_mixed
        assert "旧诗集涂鸦本" in hits_mixed  # >=4 bigrams & lex>=0.50 still recalls!

        # Pure offline mode (ZERO embeddings in corpus): lexical fallback >=0.16 still works unchanged
        mem.prehistory = [r for r in mem.prehistory if r.embedding is None]
        hits_offline = "\n".join(await mem.spontaneous_recall("其实只是随便聊聊妈妈学跳舞放松心情", now=t0, top_k_prehistory=2))
        assert "学跳舞" in hits_offline

        # 2) Self multi-bubble Turn 1 does NOT self-trip VAN; pure `_LOW_INFO_RE` filler stays clean!
        t_chat = _cst(2026, 11, 28, 22, 40)
        store.add_message(ChatMessage(id=None, speaker="user", text="刚洗完澡躺平了你干嘛呢", at=t_chat))
        for idx, b in enumerate([
            "我这边刚把论文文档最小化了，本来想喘口气结果刷到点离谱东西",
            "刚才坐着盯屏幕太久了，感觉眼睛和脖子都有点发僵",
            "准备待会儿收拾一下就早点上床躺着刷手机了",
        ]):
            store.add_message(ChatMessage(id=None, speaker="self", text=b, at=t_chat + timedelta(seconds=10 + idx * 5)))
        t_next = t_chat + timedelta(minutes=5)
        store.add_message(ChatMessage(id=None, speaker="user", text="行吧哈哈", at=t_next))

        # `_LOW_INFO_RE` filler must return untouched without leaking prior self bubbles!
        q_filler = mind._build_multicue_recall_query(
            query_hint="行吧哈哈",
            recent_qq_texts=[m.text for m in store.recent_messages(limit=10)],
            world_block="",
            is_inbound=True,
            recent_qq_messages=store.recent_messages(limit=10),
            now_cst=t_next,
        )
        assert q_filler == "行吧哈哈"

        # Non-filler short follow-up ("那后来呢？") STILL inherits active session context cleanly!
        q_follow = mind._build_multicue_recall_query(
            query_hint="那后来呢？",
            recent_qq_texts=[m.text for m in store.recent_messages(limit=10)],
            world_block="",
            is_inbound=True,
            recent_qq_messages=store.recent_messages(limit=10),
            now_cst=t_next,
        )
        assert "刚洗完澡躺平" in q_follow and "早点上床" in q_follow

        # Spy on `spontaneous_recall`: drowsy Turn 2 with 1 prior user turn + 3 self bubbles stays `low_bandwidth=True`!
        spy_log: list[dict[str, Any]] = []

        async def _spy_rec(query: str, *, now: datetime, **kwargs: Any) -> list[str]:
            spy_log.append({"query": query, **kwargs})
            return []

        mem.spontaneous_recall = _spy_rec  # type: ignore[method-assign]
        mind.notebook.dominant_tide = ""
        mind.notebook.current_mood = "平静放松"
        await mind._build_sensory_prompt(
            now_cst=t_next,
            wakeup_kind="inbound_qq",
            world_block="宿舍",
            qq_feed_block="小林：行吧哈哈",
            query_hint="行吧哈哈",
            energy_level=0.20,
            phasic_jolt=False,
        )
        assert spy_log[-1]["query"] == "行吧哈哈"
        assert spy_log[-1]["low_bandwidth"] is True

        # 3) Bookkeeper receives recent WorldEvents across >24h day boundaries so completed tasks can resolve
        store.add_world_event(
            WorldEvent(
                event_id="we:whitefog-old-crossday",
                occurred_at=t_next - timedelta(hours=36),
                causal_weight="ambient",
                summary="昨天下午已交掉文学理论读书报告的电子版。",
                unknown_boundary="",
            )
        )
        store.add_world_event(
            WorldEvent(
                event_id="we:whitefog-done",
                occurred_at=t_next - timedelta(hours=2),
                causal_weight="ambient",
                summary="翻收藏夹找到了那家难喝咖啡馆叫「白雾」，已经截图发给对方确认完了。",
                unknown_boundary="",
            )
        )
        await mind.bookkeep_turns(
            [
                {
                    "at": t_next,
                    "wakeup_kind": "inbound_qq",
                    "user_text": "刚拍到食堂三花猫",
                    "inner_thought": "白雾刚才已经发完了，这次就聊聊猫",
                    "self_messages": ["好胖一只猫"],
                }
            ]
        )
        assert llm.json_calls
        bk_prompt = llm.json_calls[-1]["user_prompt"]
        assert "近期已发生的客观现实进展" in bk_prompt
        assert "白雾" in bk_prompt
        assert "读书报告" in bk_prompt

        # 4) Semantic undercurrent supersession (BGE cos>=0.72) + list `resolved_undercurrent_keyword`
        vec_map = {
            "u_grad": [1.0, 0.0, 0.0],
            "u_grad_new": [0.78, _math.sqrt(1.0 - 0.78**2), 0.0],
            "u_zhouqi": [0.0, 0.0, 1.0],
        }

        async def _fake_embed_u(text: str) -> list[float]:
            if "周祺" in text:
                return vec_map["u_zhouqi"]
            if "今晚跟他摊了点" in text:
                return vec_map["u_grad_new"]
            return vec_map["u_grad"]

        mem.embed_text = _fake_embed_u  # type: ignore[method-assign]
        mind.notebook.undercurrents = [
            "对明年到底读研还是直接找工作心里一直没底",
            "替周祺保密押金被骗的事，隐约觉得大家都在撑体面",
        ]
        await mind._apply_notebook_update(
            MindAction(
                messages=[],
                notebook_update={
                    "update_undercurrent": "今晚跟他摊了点开题和读研去向的纠结，说出来松快不少",
                },
            ),
            now_cst=t_next,
            wakeup_kind="inbound_qq",
        )
        assert len(mind.notebook.undercurrents) == 2
        assert any("说出来松快不少" in u for u in mind.notebook.undercurrents)
        assert any("周祺" in u for u in mind.notebook.undercurrents)
        assert all("心里一直没底" not in u for u in mind.notebook.undercurrents)

        await mind._apply_notebook_update(
            MindAction(messages=[], notebook_update={"resolved_undercurrent_keyword": ["说出来松快", "周祺"]}),
            now_cst=t_next + timedelta(minutes=5),
            wakeup_kind="inbound_qq",
        )
        assert mind.notebook.undercurrents == []

        # 5) `short_continue` anti-flood: suppressed behind >=3 bubbles, still scheduled behind <=2 bubbles!
        d_burst = await rt.qq.deliver_action(
            MindAction(messages=["一", "二", "三"], continue_seconds=12, continue_note="还想补一句"),
            now=t_next,
        )
        assert not any(x.startswith("short_continue:") for x in d_burst)
        assert not any(w.kind == "short_continue" for w in store.pending_wakes())

        d_short = await rt.qq.deliver_action(
            MindAction(messages=["等等", "先别急"], continue_seconds=12, continue_note="接着说"),
            now=t_next + timedelta(minutes=1),
        )
        assert any(x == "short_continue:12s" for x in d_short)
        assert any(w.kind == "short_continue" for w in store.pending_wakes())
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_track_b_wave2_tier0_spine_sensory_weather_tom_van_and_tokenhub_penalties(
    tmp_path: Path,
) -> None:
    """Locks Track B Wave-2 architecture upgrades with ZERO vacuous mocks and full reverse boundaries:
    1) Mind v3 mounts compact 9-arc Tier-0 spine (`include_standalone=False`, ~3.5k chars) while `world_v2`
       default stays 100% compatible, AND uncovered `standalone_sections` are supplemented into `self.prehistory`
       + short 6-char entity queries (`你外婆还在吗`) recall cleanly via BGE-M3 (zero amnesia!);
    2) `_render_sensory_weather` handles decimals (`14.5°C`), Unicode `℃`, `当前约`, `嘉兴`, negatives,
       and temp-free strings cleanly ONLY in `compact_inbound=True` (keeping `compact_inbound=False` exact);
    3) Zero silent hiding across consecutive turns (`co_presence`, `current_activity`, `physical_friction`,
       `今日日常足迹` all remain visible on Turn 2 of live chat);
    4) Unseen recalled message (`recalled=True, seen_before_recall=False`) NEVER leaks into `chain_texts`
       or trips VAN `phasic_jolt=True` in `MindV3Runtime.handle_inbound_burst` or `MindCore`;
    5) Positive pragmatic voice + de-biased scaffold (ZERO forced 2-bubble example, ZERO '只...' deep-talk cap);
    6) REAL `httpx.MockTransport` HTTP JSON body verification: `tokenhub/hy4` sends `frequency_penalty=0.12`
       and `presence_penalty=0.22` ONLY on foreground `MindCore.think`, and OMITS both on Cold-Writer
       `bookkeep_turns` and `solitary_reflect` (plus graceful 400 fallback);
    7) Dorm anti-lockin nudge triggers ONLY when `consecutive_dorm_ticks >= 3` (NOT on tick 1 back in dorm!).
    """
    from dataclasses import replace as _dc_replace
    import json as _json
    import math as _math
    import httpx
    from companion_daemon.mind_v3.llm_client import UnifiedLLMClient
    from companion_daemon.mind_v3.models import EpisodicMemory, WorldEvent
    from companion_daemon.mind_v3.world_engine import _render_sensory_weather
    from companion_daemon.world_v2.autobiographical_traces import format_autobiographical_trace_block

    # 1) Tier-0 compact spine vs world_v2 default full block
    full_atlas = format_autobiographical_trace_block() or ""
    compact_spine = format_autobiographical_trace_block(include_standalone=False) or ""
    assert len(full_atlas) > 8000
    assert 1500 < len(compact_spine) < 4800
    assert "嘉兴老街" in compact_spine and "许桥" in compact_spine and "周祺" in compact_spine
    assert "二十年分期鲜活记忆全集" not in compact_spine
    assert "全量常驻" not in compact_spine
    assert "二十年分期鲜活记忆全集" in full_atlas

    # 2) Sensory weather edge cases (decimals, ℃, 当前约, 嘉兴, negatives, temp-free)
    assert _render_sensory_weather("上海多云，14°C，微风（今日11~16°C）") == "室外偏凉，多云，微风"
    assert _render_sensory_weather("上海多云，14.5°C，微风") == "室外偏凉，多云，微风"
    assert _render_sensory_weather("上海阴，14℃") == "室外偏凉，阴"
    assert _render_sensory_weather("上海当前约13°C，多云，微风（今日10~16°C）") == "室外偏凉，多云，微风"
    assert _render_sensory_weather("嘉兴小雨，8°C，微风") == "室外偏凉，小雨，微风"
    assert _render_sensory_weather("上海多云，-2°C，微风（今日-5~3°C）") == "室外很冷，多云，微风"
    assert _render_sensory_weather("室外阴凉，有微风") == "室外阴凉，有微风"

    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=_FakeReplyTarget, pacing_enabled=False)
    try:
        # Standalone supplement populated even without legacy prehistory DB (zero amnesia!)
        assert len(rt.memory.prehistory) > 50
        assert any("外婆" in r.text for r in rt.memory.prehistory)

        # BGE-offline / timeout reverse boundary: short casual phrases ("晚安，早点睡", "今天好累") NEVER dump 20y essays!
        async def _offline_embed(_text: str) -> None:
            return None

        rt.memory.embed_text = _offline_embed  # type: ignore[method-assign]
        for casual_short in ("晚安，早点睡", "今天好累", "吃晚饭了"):
            offline_hits = await rt.memory.spontaneous_recall(
                casual_short, now=_cst(2026, 11, 28, 22, 0), top_k_episodic=0, top_k_semantic=0
            )
            assert [h for h in offline_hits if h.startswith("[过往记忆·")] == []

        # Short 6-char entity query (`你外婆还在吗`) recalls embedded prehistory cleanly via BGE-M3
        async def _fake_embed_short(_text: str) -> list[float]:
            return [1.0, 0.0, 0.0]

        rt.memory.embed_text = _fake_embed_short  # type: ignore[method-assign]
        rt.memory.prehistory = [
            EpisodicMemory(
                mem_id="pre:waipo",
                kind="prehistory",
                text="七月大中午外婆在竹榻上午睡，知栀光着凉鞋溜到南墙根捅无花果。",
                occurred_at=_cst(2013, 7, 15, 13, 0),
                known_by={"self"},
                embedding=[0.57, _math.sqrt(1.0 - 0.57**2), 0.0],
            )
        ]
        short_hits = "\n".join(await rt.memory.spontaneous_recall("你外婆还在吗", now=_cst(2026, 11, 28, 14, 0)))
        assert "外婆" in short_hits

        # 3) Compact vs non-compact weather + ZERO silent hiding on Turn 2 of live chat
        t0 = _cst(2026, 11, 28, 13, 30)
        rt.world.save_embodied(
            EmbodiedState(
                location="华东师大食堂二楼",
                current_activity="刚跟周祺打完饭坐下",
                physical_feel="精力正常",
                physical_friction="食堂有点吵不方便语音",
                weather="上海多云，14°C，微风（今日11~16°C）",
                co_presence="室友周祺在对面",
                awake_hours=5.0,
                energy_level=0.75,
                updated_at=t0,
            )
        )
        rt.store.add_world_event(
            WorldEvent(
                event_id="we:amb-scroll",
                occurred_at=t0 - timedelta(minutes=20),
                causal_weight="ambient",
                summary="午饭前摸鱼刷了会儿手机。",
            )
        )
        w_compact = rt.world.render_present_world(t0 + timedelta(minutes=10), compact_inbound=True)
        w_full = rt.world.render_present_world(t0 + timedelta(minutes=10), compact_inbound=False)
        assert "室外偏凉" in w_compact and "14°C" not in w_compact and "上海多云" not in w_compact
        assert "上海多云，14°C，微风" in w_full

        t1 = _cst(2026, 11, 28, 14, 15)
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="刚才路过食堂看见三花猫了", at=t1, platform_msg_id="hb-1")],
            now=t1,
        )
        t2 = _cst(2026, 11, 28, 14, 21)
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="你跟谁一起吃饭呢", at=t2, platform_msg_id="hb-2")],
            now=t2,
        )
        p2 = llm.text_calls[-1]["user_prompt"]
        assert "室友周祺在对面" in p2
        assert "刚跟周祺打完饭坐下" in p2
        assert "食堂有点吵不方便语音" in p2
        assert "今日日常足迹" in p2

        # 4) ToM privacy: unseen recalled urgent message NEVER leaks into chain_texts or trips VAN `phasic_jolt`!
        t_drowsy = _cst(2026, 11, 29, 0, 40)
        rt.world.save_embodied(
            EmbodiedState(
                location="华东师大宿舍",
                current_activity="半躺着刷手机",
                physical_feel="很困",
                awake_hours=16.0,
                energy_level=0.15,
                updated_at=t_drowsy - timedelta(minutes=5),
            )
        )
        rt.mind.notebook.dominant_tide = ""
        rt.mind.notebook.current_mood = "平静放松"
        rt.store.save_notebook(rt.mind.notebook, at=t_drowsy - timedelta(minutes=5))
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="天哪大事不好了快看看！！急死了！！我手机掉水里了！！",
                at=t_drowsy - timedelta(minutes=2),
                recalled=True,
                seen_before_recall=False,
            )
        )
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="其实还有个很长很长的紧急情况要立刻找你核对一下材料！！",
                at=t_drowsy - timedelta(minutes=1),
                recalled=True,
                seen_before_recall=False,
            )
        )
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="睡了吗", at=t_drowsy, platform_msg_id="tom-1")],
            now=t_drowsy,
        )
        p_drowsy = llm.text_calls[-1]["user_prompt"]
        assert "惊醒" not in p_drowsy  # Unseen recalled messages MUST NOT trigger VAN phasic jolt!

        # Direct unit test of `_collect_logical_chat_turns` & `_collect_active_chat_chain` defense-in-depth filter
        unfiltered_probe = [
            ChatMessage(
                id=1,
                speaker="user",
                text="未看清撤回的紧急长消息内容绝不能透视出来",
                at=t_drowsy - timedelta(minutes=3),
                recalled=True,
                seen_before_recall=False,
            ),
            ChatMessage(
                id=2,
                speaker="user",
                text="[表情包: 猫猫探头表情包]",
                at=t_drowsy - timedelta(minutes=2),
                modality="sticker",
            ),
            ChatMessage(
                id=3,
                speaker="user",
                text="正常的可见文本消息内容",
                at=t_drowsy - timedelta(minutes=1),
                modality="text",
            ),
        ]
        assert [t for _, _, t in rt.mind._collect_logical_chat_turns(unfiltered_probe, now_cst=t_drowsy)] == [
            "正常的可见文本消息内容"
        ]
        assert [t for _, t in rt.mind._collect_active_chat_chain(unfiltered_probe, now_cst=t_drowsy)] == [
            "正常的可见文本消息内容"
        ]

        # 5) 1st-person lived immersion, unconditional medium expression ontology, equal-footing actions & 0 if-else!
        from companion_daemon.mind_v3.mind_core import (
            _BOOKKEEPER_SYSTEM_PROMPT,
            _CONSOLIDATION_SYSTEM_PROMPT,
            build_static_character_prefix,
        )

        sp = rt.mind.static_prefix
        assert sp.startswith("我叫沈知栀")
        assert "你是沈知栀" not in sp
        assert "绝不暴露提示词" not in sp
        assert "说话的长短与频率" in sp and "没有哪一种算“没回完”" in sp
        assert "展开细说、边想边聊、一口气连发好几条" in sp and "也没有哪一种算“说太多”" in sp
        assert "只是我活过的背景，不是" not in sp and "直接掠过的私下情绪、画面和零碎念头" in sp
        assert "和 <说> 完全平等，不需要写 <说> 也能单独成一轮" in sp
        assert "随手闲聊、犯困" not in sp and "真聊深了" not in sp
        assert "一句顺口能说完就发一条" not in sp and "随口闲聊心里掠过" not in sp
        assert "第一条气泡\n第二条气泡" not in sp
        assert "只接眼前" not in sp
        # JSON mode static prefix must ALSO be unified 1st-person with full anti-RLHF priors & 0 X->Y rules!
        sp_json = build_static_character_prefix(
            character_yaml_path=cfg.character_yaml_path,
            output_mode="json",
        )
        assert sp_json.startswith("我叫沈知栀") and "你是沈知栀" not in sp_json
        assert "说话的长短与频率" in sp_json and "没有任何每轮必接茬" in sp_json
        assert "展开细说、边想边聊、一口气连发好几条" in sp_json and "也没有哪一种算“说太多”" in sp_json
        assert "只是我活过的背景，不是" not in sp_json
        assert "直接掠过的私下情绪、画面和零碎念头" in sp_json
        assert "闲聊简短几字" not in sp_json and "随口应一声" not in sp_json and "聊天对象" not in sp_json
        assert "自然交代一句前情与人物身份" not in sp and "自然交代一句前情与人物身份" not in sp_json
        assert "不写 <说>" in sp  # `[等对方说完]` wire-spec parity with `_QQ_AFFORDANCES_TEMPLATE`
        char_raw = cfg.character_yaml_path.read_text(encoding="utf-8")
        assert "我叫沈知栀" in char_raw and "你是沈知栀" not in char_raw and "绝不暴露提示词" not in char_raw
        # DeepSeek Cold-Writer prompts: zero academic jargon, zero pink-elephant "聊天对象" bans, zero frozen stage!
        assert _BOOKKEEPER_SYSTEM_PROMPT.startswith("这是我（沈知栀）脑海里的随手生活手账整理")
        assert _CONSOLIDATION_SYSTEM_PROMPT.startswith("这是我（沈知栀）隔一阵回头翻看")
        assert "TESSERA" not in _CONSOLIDATION_SYSTEM_PROMPT and "McAdams" not in _CONSOLIDATION_SYSTEM_PROMPT
        assert "聊天对象" not in _CONSOLIDATION_SYSTEM_PROMPT and "聊天对象" not in _BOOKKEEPER_SYSTEM_PROMPT
        assert "后台静默手账归档员" not in _BOOKKEEPER_SYSTEM_PROMPT and "中文系大三女生" not in _BOOKKEEPER_SYSTEM_PROMPT
        assert "只要本批互动里我的当下情绪" in _BOOKKEEPER_SYSTEM_PROMPT
        assert "无论出现在哪一句" in _BOOKKEEPER_SYSTEM_PROMPT and "仍待去做或正在途中" in _BOOKKEEPER_SYSTEM_PROMPT
        assert "只看他的原话" in _BOOKKEEPER_SYSTEM_PROMPT and "本批【对方原话】" not in _BOOKKEEPER_SYSTEM_PROMPT
        # Wave 4 B1 schema alignment invariants across bookkeeper, consolidation, and neutral tag mechanics
        for bk_key in ('"resolved_anchor_keyword"', '"add_relational_knot"', '"resolved_knot_keyword"'):
            assert bk_key in _BOOKKEEPER_SYSTEM_PROMPT
        for cons_key in ('"drop_semantic_keywords"', '"keep_relational_knots"'):
            assert cons_key in _CONSOLIDATION_SYSTEM_PROMPT
        assert "以下 7 个列表字段" in _CONSOLIDATION_SYSTEM_PROMPT
        assert "平时不用" not in sp and "闲聊时" not in sp
        assert "一行一条气泡" in sp and "紧接着补发的一句" in sp
        assert "延迟补发定时器" not in sp and "每换一次行就等于" not in sp
        assert "她自己的" not in _BOOKKEEPER_SYSTEM_PROMPT
        assert "21 岁" not in _BOOKKEEPER_SYSTEM_PROMPT and "21 岁" not in _CONSOLIDATION_SYSTEM_PROMPT
        # Live bookkeeper, consolidation (BOTH allow_tier1_update=False & ALL rendered sections), confirm_silence & solitary_reflect!
        from companion_daemon.mind_v3.mind_core import EVOLVING_CHRONICLE_KV_KEY

        probe_store = MindV3Store(tmp_path / "live_probe_w6.sqlite")
        try:
            t_c2 = _cst(2026, 11, 20, 21, 0)
            probe_store.add_memory(
                EpisodicMemory(
                    mem_id="sem-w6-probe",
                    kind="semantic_repertoire",
                    text="旧书店灯太暗反倒让人想多待一会儿｜来源印象：上次周末乱逛",
                    occurred_at=t_c2 - timedelta(days=4),
                    known_by={"self"},
                )
            )
            probe_store.add_memory(
                EpisodicMemory(
                    mem_id="ep-w6-probe",
                    kind="episodic_world",
                    text="周末在老街旧书店门口碰见那只三花猫一直蹭裤脚",
                    occurred_at=t_c2 - timedelta(days=3),
                    known_by={"self"},
                )
            )
            probe_store.add_memory(
                EpisodicMemory(
                    mem_id="chap-w6-probe",
                    kind="life_chapter",
                    text="2026年10月：开学第一个月把专业课节奏稳住了，晚上偶尔去旧书店发呆。",
                    occurred_at=t_c2 - timedelta(days=20),
                    known_by={"self"},
                )
            )
            probe_store.add_world_event(
                WorldEvent(
                    event_id="ev-w6-causal",
                    occurred_at=t_c2 - timedelta(days=1),
                    summary="去老街旧书店挑了本散文集，顺手给三花猫买了小鱼干",
                    causal_weight="causal",
                )
            )
            probe_store.add_world_event(
                WorldEvent(
                    event_id="ev-w6-ambient",
                    occurred_at=t_c2 - timedelta(hours=12),
                    summary="下午去便利店顺手买了瓶无糖乌龙茶",
                    causal_weight="ambient",
                )
            )
            probe_store.save_kv(
                "macro_life_horizon",
                {
                    "life_arcs": [{"arc": "大三课业推进", "stage": "论文初稿收尾中"}],
                    "settled_milestones": ["2026-09 升入大三"],
                },
                at=t_c2 - timedelta(days=2),
            )
            probe_store.save_kv(
                EVOLVING_CHRONICLE_KV_KEY,
                {"updated_at": (t_c2 - timedelta(days=2)).isoformat(), "post20_chapters": ["2026-09 大三秋季稳扎稳打"]},
                at=t_c2 - timedelta(days=2),
            )
            probe_store.save_kv(
                "last_consolidation_meta",
                {"last_at": (t_c2 - timedelta(days=5, hours=2)).isoformat()},
                at=t_c2 - timedelta(days=5, hours=2),
            )
            for idx_m in range(6):
                probe_store.add_message(
                    ChatMessage(
                        id=None,
                        speaker="user" if idx_m % 2 == 0 else "self",
                        text=f"老街旧书店和三花猫的话题第{idx_m}句",
                        at=t_c2 - timedelta(days=5) + timedelta(hours=idx_m * 6),
                    )
                )
            live_probe_llm = _StubPlainLLM(
                responses=[
                    "<想>先看一眼再决定</想>",
                    "[不回]",
                    "<想>安静走神一会儿</想>",
                ],
                json_responses=[
                    {"notebook_update": {}, "life_intention": None},
                    {"stable_portrait": [], "idioculture": [], "self_narrative": []},
                ],
            )
            live_probe_mind = MindCore(
                cfg,
                probe_store,
                MemoryRiver(cfg, probe_store),
                live_probe_llm,  # type: ignore[arg-type]
                bookkeeper_llm=live_probe_llm,  # type: ignore[arg-type]
            )
            await live_probe_mind.bookkeep_turns(
                [
                    {
                        "at": t_c2 - timedelta(minutes=10),
                        "wakeup_kind": "world_tick",
                        "user_text": "",
                        "inner_thought": "包理好了出去转转",
                        "self_messages": ["刚收拾完出门走走"],
                    },
                    {
                        "at": t_c2 - timedelta(minutes=5),
                        "wakeup_kind": "world_tick",
                        "user_text": "",
                        "inner_thought": "顺手回个语音贴个图",
                        "self_messages": [],
                        "voice_text": "风有点凉",
                        "sticker": "猫猫探头",
                    },
                    {
                        "at": t_c2,
                        "wakeup_kind": "world_tick",
                        "user_text": "",
                        "inner_thought": "先不说话继续走",
                        "self_messages": [],
                    },
                ]
            )
            assert live_probe_llm.json_calls
            bk_user_prompt = live_probe_llm.json_calls[-1]["user_prompt"]
            assert "我的现实生活锚点" in bk_user_prompt
            assert "我脑海里已沉淀的部分观点/审美梗" in bk_user_prompt
            assert "我（沈知栀）内心 <想>" in bk_user_prompt and "我实际发出 QQ：" in bk_user_prompt
            assert "我发出语音：风有点凉" in bk_user_prompt and "我非文字回应：[表情包:猫猫探头]" in bk_user_prompt
            assert "我实际发出 QQ：（保持沉默）" in bk_user_prompt
            assert "她的现实生活锚点" not in bk_user_prompt and "她脑海里" not in bk_user_prompt
            assert "防空转自激约束" not in bk_user_prompt and "对方又冷落/回得慢" not in bk_user_prompt

            # Non-force active-chat consolidation (<7d since chronicle update): exercises allow_tier1_update=False
            # AND verifies chapter_block, chronicle_preview, macro_block, existing_sem, consol_recall_block & world_lines ALL rendered!
            ran_non_force = await live_probe_mind.consolidate_long_term_memory(now=t_c2, force=False)
            assert ran_non_force is True
            consol_user_prompt = live_probe_llm.json_calls[-1]["user_prompt"]
            assert "为保护慢周期人格稳态" in consol_user_prompt
            assert "【现有二十岁后成长续篇】" in consol_user_prompt and "大三秋季稳扎稳打" in consol_user_prompt
            assert "【当前阶段的人生主线与已落定节点】" in consol_user_prompt
            assert "【已走过的跨月阶段章节记忆】" in consol_user_prompt
            assert "【我脑海里已沉淀的部分个人看法/梗（同主题可融合升级）】" in consol_user_prompt
            assert "以往沉淀的个人看法" in consol_user_prompt
            assert "·大事]" in consol_user_prompt and "·日常]" in consol_user_prompt
            assert "·causal]" not in consol_user_prompt and "·ambient]" not in consol_user_prompt
            assert "TESSERA" not in consol_user_prompt and "KV 缓存" not in consol_user_prompt
            assert "Tier-1" not in consol_user_prompt and "WorldEngine" not in consol_user_prompt
            assert "旧语义图式" not in consol_user_prompt and "已归档的跨月" not in consol_user_prompt

            # confirm_silence branch: must use 1st-person "我刚才脑海里", NOT 2nd-person "你刚才脑海里"!
            await live_probe_mind.think(
                now=t_c2,
                wakeup_kind="inbound_qq",
                world_block="宿舍",
                qq_feed_block="小林：在干嘛",
                query_hint="在干嘛",
            )
            assert len(live_probe_llm.text_calls) >= 2
            confirm_prompt_used = live_probe_llm.text_calls[1]["user_prompt"]
            assert "我刚才脑海里" in confirm_prompt_used and "你刚才脑海里" not in confirm_prompt_used

            await live_probe_mind.solitary_reflect(now=t_c2, world_block="宿舍", reason_hint="静静想会儿")
            sol_call = live_probe_llm.text_calls[-1]
            assert sol_call["temperature"] <= 0.75
            assert "TESSERA" not in sol_call["user_prompt"]
            assert "平淡日子" not in sol_call["user_prompt"]
            assert "承认自己此刻其实不太想跟人说" not in sol_call["user_prompt"]
            assert "他肯定也会笑" not in sol_call["user_prompt"]
            in_prompt = await live_probe_mind._build_sensory_prompt(
                now_cst=t_c2,
                wakeup_kind="inbound_qq",
                world_block="宿舍",
                qq_feed_block="小林：哈哈",
                query_hint="哈哈",
                web_search_result="上海今日晴 15°C",
            )
            assert "手机亮了一下，弹出小林刚发来的 QQ 消息" in in_prompt
            assert "报菜名" not in in_prompt
            wi_prompt = await live_probe_mind._build_sensory_prompt(
                now_cst=t_c2,
                wakeup_kind="world_interaction",
                world_block="宿舍",
                qq_feed_block="",
                query_hint="外卖已送达",
            )
            assert "写进 写进" not in wi_prompt and "写进 填" not in wi_prompt
            assert "自然带过必要背景" not in wi_prompt
        finally:
            probe_store.close()
        cold_store = MindV3Store(tmp_path / "cold_probe.sqlite")
        cold_mind = MindCore(cfg, cold_store, MemoryRiver(cfg, cold_store), live_probe_llm)  # type: ignore[arg-type]
        try:
            cold_prompt = await cold_mind._build_sensory_prompt(
                now_cst=t2,
                wakeup_kind="living_checkin",
                world_block="宿舍",
                qq_feed_block="",
                query_hint="",
            )
            assert "对方至今尚未发过一条消息" in cold_prompt
            assert "自然带过必要背景" not in cold_prompt
            assert "室友周祺" not in cold_prompt and "倾倒私事" not in cold_prompt
        finally:
            cold_store.close()

        # 6) Real HTTP transport test for `tokenhub/hy4`: penalties ONLY on foreground `think`, NOT Cold-Writer,
        #    with strict request-count progression AND real HTTP 400 -> 200 penalty-strip fallback!
        sent_payloads: list[dict[str, Any]] = []
        fail_next_with_400 = {"flag": False}

        def _th_handler(req: httpx.Request) -> httpx.Response:
            body = _json.loads(req.content.decode("utf-8"))
            sent_payloads.append(body)
            if fail_next_with_400["flag"] and "frequency_penalty" in body:
                fail_next_with_400["flag"] = False
                return httpx.Response(400, json={"error": "unsupported penalty"})
            is_json = bool(body.get("response_format"))
            content = (
                '{"notebook_update": {}}'
                if is_json
                else "<想>随口接一句</想>\n<说>\n哈哈行\n</说>"
            )
            return httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": content}}],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 20},
                },
            )

        hy4_cfg = _dc_replace(
            cfg,
            primary_provider="tokenhub",
            tokenhub_model="hy4",
            tokenhub_api_key="dummy-key",
            tokenhub_base_url="https://mock.tokenhub.local/v1",
        )
        hy4_client = UnifiedLLMClient(hy4_cfg)
        if hy4_client._http is not None:
            await hy4_client._http.aclose()
        hy4_client._http = httpx.AsyncClient(
            base_url=hy4_cfg.tokenhub_base_url,
            transport=httpx.MockTransport(_th_handler),
        )
        hy4_mind = MindCore(hy4_cfg, rt.store, rt.memory, hy4_client, bookkeeper_llm=hy4_client)
        try:
            await hy4_mind.think(
                now=t2,
                wakeup_kind="inbound_qq",
                world_block="宿舍",
                qq_feed_block="小林：哈哈",
                query_hint="哈哈",
            )
            assert len(sent_payloads) == 1
            assert sent_payloads[-1].get("frequency_penalty") == 0.12
            assert sent_payloads[-1].get("presence_penalty") == 0.22

            await hy4_mind.solitary_reflect(now=t2, world_block="宿舍", reason_hint="静静想会儿")
            assert len(sent_payloads) == 2
            assert "frequency_penalty" not in sent_payloads[-1]
            assert "presence_penalty" not in sent_payloads[-1]

            await hy4_mind.bookkeep_turns(
                [{"at": t2, "wakeup_kind": "inbound_qq", "user_text": "哈哈", "inner_thought": "还行", "self_messages": ["哈哈行"]}]
            )
            assert len(sent_payloads) == 3
            assert sent_payloads[-1].get("response_format") == {"type": "json_object"}
            assert "frequency_penalty" not in sent_payloads[-1]
            assert "presence_penalty" not in sent_payloads[-1]

            # Real HTTP 400 fallback: strips penalties cleanly and retries to 200!
            fail_next_with_400["flag"] = True
            act_fb, _ = await hy4_mind.think(
                now=t2 + timedelta(minutes=1),
                wakeup_kind="inbound_qq",
                world_block="宿舍",
                qq_feed_block="小林：回退测试",
                query_hint="回退测试",
            )
            assert len(sent_payloads) == 5
            assert "frequency_penalty" in sent_payloads[-2]
            assert "frequency_penalty" not in sent_payloads[-1]
            assert "presence_penalty" not in sent_payloads[-1]
            assert act_fb.messages == ["哈哈行"]
        finally:
            await hy4_client.aclose()

        # 7) Dorm anti-lockin: real `tick()` accumulation + outside reset + overnight sleep reset!
        t_day = _cst(2026, 11, 28, 15, 0)
        dorm_emb = EmbodiedState(location="华东师大宿舍", current_activity="看书", updated_at=t_day - timedelta(hours=2))
        rt.world.save_embodied(dorm_emb)
        rt.store.save_kv("world_meta", {"consecutive_dorm_ticks": 1}, at=t_day)
        prompt_streak_1 = rt.world._build_world_step_user_prompt(
            t_day, just_woke_up=False, slept_hours=None, elapsed_hours=1.5, prev_location="华东师大宿舍"
        )
        assert "空间呼吸提示" not in prompt_streak_1

        rt.store.save_kv("world_meta", {"consecutive_dorm_ticks": 3}, at=t_day)
        prompt_streak_3 = rt.world._build_world_step_user_prompt(
            t_day, just_woke_up=False, slept_hours=None, elapsed_hours=1.5, prev_location="华东师大宿舍"
        )
        assert "空间呼吸提示" in prompt_streak_3

        # Verify real `tick()` increments dorm streak, resets on leaving dorm, and resets on sleep!
        from companion_daemon.mind_v3.world_engine import compute_biographical_stage

        rt.world.feeds = None
        rt.world.llm = llm
        rt.store.save_kv(
            "macro_life_horizon",
            {"last_stage": compute_biographical_stage(t_day)["life_stage"], "last_updated_at": t_day.isoformat()},
            at=t_day,
        )
        llm.json_responses = [
            {
                "embodied_update": {"location": "华东师大宿舍", "current_activity": "写提纲", "asleep": False},
                "event": {"causal_weight": "ambient", "summary": "在宿舍继续写提纲"},
            },
            {
                "embodied_update": {"location": "华东师大图书馆四楼", "current_activity": "查资料", "asleep": False},
                "event": {"causal_weight": "ambient", "summary": "出门去图书馆查资料"},
            },
        ]
        rt.store.save_kv("world_meta", {"consecutive_dorm_ticks": 2}, at=t_day - timedelta(hours=3))
        await rt.world.tick(now=t_day)
        assert int(rt.world._load_meta().get("consecutive_dorm_ticks") or 0) == 3
        await rt.world.tick(now=t_day + timedelta(hours=2))
        assert int(rt.world._load_meta().get("consecutive_dorm_ticks") or 0) == 0
        # Sleep path resets stale dorm streak too!
        rt.store.save_kv("world_meta", {"consecutive_dorm_ticks": 3}, at=t_day + timedelta(hours=3))
        rt.world.save_embodied(
            EmbodiedState(location="华东师大宿舍", current_activity="睡觉中", asleep=True, awake_hours=0.0, updated_at=t_day + timedelta(hours=8))
        )
        await rt.world.tick(now=_cst(2026, 11, 29, 3, 0))
        assert int(rt.world._load_meta().get("consecutive_dorm_ticks") or 0) == 0
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_track_a_wave3_five_deterministic_harness_fixes(tmp_path: Path) -> None:
    """Locks 5 deterministic Track A Wave-3 Harness bug fixes:
    1) `_load_prehistory_readonly` drops redundant unembedded parent copies already >=90% covered by
       embedded chunks while keeping unique unembedded rows, AND mixed-corpus long queries scale
       denominator up to min(len(q_bi), 24) so 4 generic bigrams never leak;
    2) `_render_active_inner_thread` deduplicates verbatim `relational_feel` echoes without letting
       short labels wipe longer unspoken secrets;
    3) `_render_fresh_solitary_residue` deduplicates already-voiced solitary thoughts while keeping
       unspoken private reflections intact;
    4) `_build_sensory_prompt` never double-injects `_pending_inner_thoughts` + stale T-2
       `_render_active_inner_thread`, and `apply_sleep_homeostasis` clears `_pending_inner_thoughts`;
    5) Compound `update_undercurrent` uses clause-level BGE supersession (>=0.74) without evicting
       orthogonal threads, and relative dates are anchored in `undercurrents` / `counterpart_threads`.
    """
    from dataclasses import replace as _replace
    import hashlib as _hashlib
    import json as _json
    import math as _math
    import sqlite3 as _sqlite3
    from companion_daemon.mind_v3.models import EpisodicMemory

    # 1a) `_load_prehistory_readonly`: redundant unembedded parent dropped; unique unembedded kept!
    fake_db = tmp_path / "ro_dedup.sqlite"
    conn = _sqlite3.connect(str(fake_db))
    conn.executescript(
        """
        CREATE TABLE world_recall_embedding_cache (text_hash TEXT PRIMARY KEY, vector_json TEXT);
        CREATE TABLE world_v2_recall_documents (
            document_id TEXT PRIMARY KEY,
            occurred_from TEXT,
            document_json TEXT
        );
        """
    )
    chunk_a = "沈岚每周抽一晚去跟朋友学跳舞，知栀起初觉得晚饭少个人问父亲母亲是不是累着了。"
    chunk_b = "后来母亲回来眼角带着亮光，知栀才明白大人也需要有一小块只属于自己的轻松时间。"
    parent_dup = chunk_a + chunk_b
    unique_unemb = "小学五年级暴雨停电那晚，全家人点起白蜡烛在书店阁楼里轮流念聊斋故事。"
    vec_1024 = [0.02] * 1024
    for txt in (chunk_a, chunk_b):
        h = _hashlib.sha256(txt.encode("utf-8")).hexdigest()
        conn.execute("INSERT INTO world_recall_embedding_cache VALUES (?, ?)", (h, _json.dumps(vec_1024)))
    for did, txt in (
        ("pre:chunk_a", chunk_a),
        ("pre:chunk_b", chunk_b),
        ("pre:parent_dup", parent_dup),
        ("pre:unique_unemb", unique_unemb),
    ):
        conn.execute(
            "INSERT INTO world_v2_recall_documents VALUES (?, ?, ?)",
            (did, "2021-06-01T10:00:00+08:00", _json.dumps({"layer": "prehistory", "text": txt}, ensure_ascii=False)),
        )
    conn.commit()
    conn.close()

    cfg = _make_config(tmp_path)
    cfg = _replace(cfg, prehistory_db_path=fake_db)
    llm = _StubPlainLLM()
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=False)
    try:
        db_ids = {r.mem_id for r in rt.memory.prehistory if not r.mem_id.startswith("atlas:")}
        assert "pre:chunk_a" in db_ids and "pre:chunk_b" in db_ids
        assert "pre:parent_dup" not in db_ids  # 100%-covered unembedded parent dropped!
        assert "pre:unique_unemb" in db_ids  # genuinely unique unembedded row preserved!

        # 1b) Mixed-corpus long query (>=24 bigrams) with only 4 shared bigrams must NOT leak unembedded row!
        async def _fake_embed_q(_t: str) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

        rt.memory.embed_text = _fake_embed_q  # type: ignore[method-assign]
        rt.memory.prehistory = [
            EpisodicMemory(
                mem_id="pre:emb_low",
                kind="prehistory",
                text="梅雨季在图书馆整理旧期刊。",
                occurred_at=_cst(2025, 6, 1, 10, 0),
                known_by={"self"},
                embedding=[0.35, _math.sqrt(1.0 - 0.35**2), 0.0, 0.0],
            ),
            EpisodicMemory(
                mem_id="pre:unemb_long_test",
                kind="prehistory",
                text="小学五年级暴雨停电那晚，全家人点起白蜡烛在书店阁楼里轮流念聊斋故事。",
                occurred_at=_cst(2016, 7, 1, 20, 0),
                known_by={"self"},
                embedding=None,
            ),
        ]
        long_noisy_q = (
            "今天下午在操场打完羽毛球顺便买了杯桂花乌龙坐在长椅上晒太阳吹风，"
            "刚才路过校门口书店看见下暴雨停电顺口聊起明天交征文初稿的事情"
        )
        t0 = _cst(2026, 11, 28, 15, 30)
        hits_long = "\n".join(await rt.memory.spontaneous_recall(long_noisy_q, now=t0, top_k_prehistory=2))
        assert "白蜡烛" not in hits_long  # 4 shared bigrams over >=24-bigram query rejected!
        hits_direct = "\n".join(await rt.memory.spontaneous_recall("暴雨停电点白蜡烛念聊斋故事", now=t0, top_k_prehistory=2))
        assert "白蜡烛" in hits_direct  # direct entity probe still recalls!

        # 2) Unified single-slot `active_inner_thread`: replaces in-place, clears on bookkeeper archival, clears on sleep!
        mind = rt.mind
        mind.record_inner_thought_thread("R1旧念头：别只审我不交卷啊等他答表情包", now=t0 - timedelta(minutes=11))
        mind.record_inner_thought_thread("R2新念头：他说留熊猫头还挺符合他嘴欠路线的，手有点冷", now=t0 - timedelta(minutes=5))
        prompt_single = await mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="河边长椅",
            qq_feed_block="对方：算了不说这个了",
            query_hint="算了不说这个了",
        )
        assert "近四十五分钟聊天里自己心里还没说完的私下念头：" in prompt_single
        assert "R2新念头" in prompt_single
        assert "R1旧念头" not in prompt_single

        # 3) Event-linked solitary reflection attaches directly under that WorldEvent, and >18h drops off
        rt.world.add_event(
            WorldEvent(
                event_id="we:wave3-ev",
                occurred_at=t0 - timedelta(hours=1),
                causal_weight="causal",
                summary="期中论文刚交掉又滑到各校研究生方向",
            )
        )
        rt.store.save_kv(
            "solitary_reflections",
            [
                {
                    "at": (t0 - timedelta(minutes=15)).isoformat(),
                    "event_id": "we:wave3-ev",
                    "impression": "心里还是悄悄绷着，这事没想跟谁细聊。",
                    "thought": "其实昨晚偷偷哭过一场，这事绝对不能跟任何人提。",
                },
            ],
            at=t0,
        )
        wb_linked = rt.world.render_present_world(t0, compact_inbound=True)
        assert "当时心里记着：心里还是悄悄绷着" in wb_linked
        assert "第一人称余波" not in prompt_single

        # 4) Sleep homeostasis clears single-slot `active_inner_thread` cleanly!
        mind.apply_sleep_homeostasis(now=t0 + timedelta(hours=18), slept_well=True)
        assert rt.store.load_kv("active_inner_thread") == []

        # 5) Compound `update_undercurrent` clause-level BGE supersession + relative-date anchoring!
        async def _fake_embed_clause(text: str) -> list[float]:
            if "书店" in text and "毕业" in text:
                # Whole compound sentence sits at 0.70 < 0.72 against BOTH single-topic old slots
                return [0.70, 0.70, 0.14]
            if "书店" in text or "父亲" in text:
                return [1.0, 0.0, 0.0]
            if "毕业" in text or "去向" in text:
                return [0.0, 1.0, 0.0]
            return [0.0, 0.0, 1.0]

        rt.memory.embed_text = _fake_embed_clause  # type: ignore[method-assign]
        mind.notebook.undercurrents = [
            "对毕业去向心里一直没底，保研和工作两条路都悬着",
            "挂念嘉兴老街父母书店的生意和父亲的腰",
            "隐约觉得和高中旧友的步调正在慢慢错开",
        ]
        await mind._apply_notebook_update(
            MindAction(
                messages=[],
                notebook_update={
                    "update_undercurrent": "今天还没想好毕业往哪走，家里书店和爸的腰也一直搁在心里",
                    "update_counterpart_thread": "他明天要去参加终面心里挺紧张",
                },
            ),
            now_cst=t0,
            wakeup_kind="inbound_qq",
        )
        # Clause-level BGE superseded BOTH merged slots while preserving orthogonal old-friend slot!
        assert len(mind.notebook.undercurrents) == 2
        assert any("毕业往哪走" in u and "书店" in u for u in mind.notebook.undercurrents)
        assert any("高中旧友" in u for u in mind.notebook.undercurrents)
        assert all("保研和工作" not in u for u in mind.notebook.undercurrents)
        assert any("明天（11-29）" in c for c in mind.notebook.counterpart_threads)
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_track_b_wave3_terminal_recency_direction_b_and_silence_gap_guards(tmp_path: Path) -> None:
    """Locks Track B Wave-3/4 invariants (including all reverse boundaries):
    1) Native-history inbound QQ preserves `【此刻唤醒情境】` after `【对方刚刚发来的新消息】`
       (Arm 4 ablation proved removing it activates RLHF counselor sprawl on `hy4`), while legacy mode,
       non-inbound cold-start, and inbound fallback headers remain intact;
    2) `current_base_note` mounts inside Tier-1 `effective_system_prompt` even when `life_arcs` is empty
       (zero Shanghai/Jiaxing winter-break amnesia!), while `compact_inbound=True` omits duplicate
       `近期生活据点：` and preserves parenthetical `bio['life_stage']`;
    3) Shared `semantic_repertoire` already covered by visible bilateral recent chat collapses cleanly
       without blind clock blackouts (freshly consolidated non-visible shared views & private `{"self"}`
       views still recall cleanly!);
    4) Calm 21h overnight gap passes `silence_gap_hours=0.0` (both inbound & `solitary_reflect`), while
       21h with tension AND calm 40h (`>=36h`) pass the real silence gap;
    5) `WorldEngine.tick()` -> `runtime.run_world_tick()` threads `semantic_takeaway.replaces` end-to-end.
    """
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=False)
    try:
        t0 = _cst(2026, 11, 28, 15, 30)
        t_winter = _cst(2027, 1, 25, 14, 0)
        jiaxing_base = "浙江嘉兴老街家里与父母小书店（寒假返乡）"
        rt.store.save_kv(
            "macro_life_horizon",
            {
                "current_base_note": jiaxing_base,
                "life_arcs": [],
                "settled_milestones": [],
            },
            at=t_winter,
        )
        rt.mind.reload_evolving_chronicle()
        rt.world.save_embodied(
            EmbodiedState(location="老家卧室", current_activity="看书", asleep=False, updated_at=t_winter)
        )

        # 2) Tier-1 carries `current_base_note` even with empty arcs; render_present_world omits W3 in both modes
        assert jiaxing_base in rt.mind.effective_system_prompt
        wb_compact = rt.world.render_present_world(t_winter, compact_inbound=True)
        assert "当前人生阶段：" in wb_compact and "嘉兴" in wb_compact
        assert "近期生活据点：" not in wb_compact
        wb_full = rt.world.render_present_world(t_winter, compact_inbound=False)
        assert "近期生活据点：" not in wb_full
        assert "近期跨周/跨月人生主线" not in wb_full

        # 1) Inbound native-history preserves embodied agency `【此刻唤醒情境】` after `【对方刚刚发来的新消息】`
        #    (Arm 4 ablation proved removing `【此刻唤醒情境】` activates RLHF counselor sprawl on `hy4`!)
        p_native = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block=wb_compact,
            qq_feed_block="",
            query_hint="还没睡啊？",
            native_history_mode=True,
            latest_burst_block="【对方刚刚发来的新消息】\n[01:32] 还没睡啊？",
            energy_level=0.11,
        )
        assert "【此刻唤醒情境】" in p_native
        assert p_native.index("【对方刚刚发来的新消息】") < p_native.index("【此刻唤醒情境】")
        assert "见上方最新消息" in p_native

        # Reverse boundary A: inbound fallback header (`【此刻 QQ 窗口状态】...`) preserves `【此刻唤醒情境】`
        p_fallback_hdr = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block=wb_compact,
            qq_feed_block="",
            query_hint="",
            native_history_mode=True,
            latest_burst_block="【此刻 QQ 窗口状态】\n对方目前没有发新消息。",
        )
        assert "【此刻唤醒情境】" in p_fallback_hdr

        # Reverse boundary B: non-inbound cold-start (`native_history_mode=True`, 0 user msgs) preserves guard!
        p_cold = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="living_checkin",
            world_block=wb_compact,
            qq_feed_block="",
            query_hint="",
            native_history_mode=True,
            latest_burst_block="",
        )
        assert "【此刻唤醒情境】" in p_cold
        assert "对方至今尚未发过一条消息" in p_cold

        # Reverse boundary C: legacy non-native mode stays backwards-compatible
        p_legacy = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block=wb_compact,
            qq_feed_block="[01:32] 对方：还没睡啊？",
            query_hint="还没睡啊？",
            native_history_mode=False,
        )
        assert "【此刻唤醒情境】" in p_legacy
        assert p_legacy.index("【手机 QQ 感官窗口】") < p_legacy.index("【此刻唤醒情境】")

        # 3) Single-point visible-chat projection dedup for `semantic_repertoire` (zero 2h clock blackout!)
        #    Craft non-vacuous bilateral coverage: `self` bubble alone has <0.50 overlap with `takeaway`
        #    (so `recent_self_pool` does NOT match!), while `user + self` union (`recent_vis_union_bi`) >= 0.45!
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="我觉得停在原地打转也不算完全没动，至少顺手把不适合自己的方向排掉了",
                at=t0 - timedelta(minutes=8),
            )
        )
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="self",
                text="哈哈确实，排掉坑也算往前挪了半步",
                at=t0 - timedelta(minutes=6),
            )
        )
        await rt.memory.add_semantic_repertoire(
            takeaway="停在原地打转也不算完全没动，至少把不适合的方向排掉了",
            occurred_at=t0 - timedelta(minutes=5),
            origin_hint="刚才聊起转行试错时",
            known_by={"self", "user"},
            embed=False,
        )
        # Freshly stamped (<10m, e.g. consolidation of days-old chat) NOT in visible window -> MUST still recall!
        await rt.memory.add_semantic_repertoire(
            takeaway="挑二手书先看扉页藏书票比看出版年份更有意思",
            occurred_at=t0 - timedelta(minutes=2),
            origin_hint="上周逛旧书摊时聊出来的",
            known_by={"self", "user"},
            embed=False,
        )
        # Private `{"self"}` reverse boundary: `user` bubble has HIGH (>=0.80) bigram overlap with private
        # takeaway while `self` has never voiced it -> ONLY `is_shared` guard protects private recall!
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="刚才在食堂听隔壁桌吐槽逻辑不够闭环真好笑",
                at=t0 - timedelta(minutes=1),
            )
        )
        await rt.memory.add_semantic_repertoire(
            takeaway="私下在食堂听隔壁桌吐槽逻辑不够闭环真好笑",
            occurred_at=t0 - timedelta(minutes=15),
            origin_hint="食堂听见",
            known_by={"self"},
            embed=False,
        )
        p_dedup_shared = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="停在原地打转也不算完全没动把不适合的方向排掉了",
        )
        assert "[之前聊着聊着一起想明白的看法/梗] 停在原地打转" not in p_dedup_shared
        assert "刚才聊起转行试错时" not in p_dedup_shared

        p_consolidated_fresh = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="挑二手书先看扉页藏书票比看出版年份更有意思",
        )
        assert "扉页藏书票" in p_consolidated_fresh

        p_private_ok = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="食堂听隔壁桌吐槽逻辑不够闭环真好笑",
        )
        assert "逻辑不够闭环" in p_private_ok

        # 4) Calm 21h -> 0.0 (inbound + solitary_reflect); 21h w/ tension -> >=20h; calm 40h (>=36h) -> >=39h!
        t_21 = t0 + timedelta(hours=21)
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="交差啦", at=t_21))
        seen_silences: list[float] = []
        orig_rec = rt.memory.spontaneous_recall

        async def _spy_sil(query: str, *, now: datetime, **kw: Any) -> list[str]:
            seen_silences.append(float(kw.get("silence_gap_hours", -1.0)))
            return []

        rt.memory.spontaneous_recall = _spy_sil  # type: ignore[method-assign]
        rt.mind.notebook.dominant_tide = ""
        rt.mind.notebook.current_mood = "平静放松"
        await rt.mind._build_sensory_prompt(
            now_cst=t_21, wakeup_kind="inbound_qq", world_block="", qq_feed_block="", query_hint="交差啦"
        )
        assert len(seen_silences) == 1 and seen_silences[-1] == 0.0

        await rt.mind.solitary_reflect(now=t_21 + timedelta(hours=21), world_block="宿舍", reason_hint="午后发呆")
        assert len(seen_silences) == 2 and seen_silences[-1] == 0.0

        rt.mind.notebook.dominant_tide = "心里还是憋着股委屈"
        await rt.mind._build_sensory_prompt(
            now_cst=t_21, wakeup_kind="inbound_qq", world_block="", qq_feed_block="", query_hint="交差啦"
        )
        assert len(seen_silences) == 3 and seen_silences[-1] >= 20.0

        # True reverse boundary: calm 40h (`>=36h`) with NO tension/tide/asymmetry still passes real gap!
        rt.mind.notebook.dominant_tide = ""
        rt.mind.notebook.current_mood = "平静放松"
        t_40 = t_21 + timedelta(hours=40)
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="好久没聊啦", at=t_40))
        await rt.mind._build_sensory_prompt(
            now_cst=t_40, wakeup_kind="inbound_qq", world_block="", qq_feed_block="", query_hint="好久没聊啦"
        )
        assert len(seen_silences) == 4 and seen_silences[-1] >= 39.0
        rt.memory.spontaneous_recall = orig_rec  # type: ignore[method-assign]

        # 5) End-to-end `WorldEngine.tick()` -> `rt.run_world_tick()` threads `semantic_takeaway.replaces`!
        await rt.memory.add_semantic_repertoire(
            takeaway="总觉得冬天出门散步太冷还是窝宿舍舒服",
            occurred_at=t_40 - timedelta(days=2),
            origin_hint="旧体感",
            known_by={"self"},
            embed=False,
        )
        world_tick_llm = _StubPlainLLM(
            json_responses=[
                {
                    "embodied": {
                        "location": "丽娃河边",
                        "current_activity": "午后晒太阳散步",
                        "appearance": "浅灰卫衣配牛仔外套",
                        "physical_feel": "迎风有点凉但脑子很清醒",
                        "co_presence": "独自一人",
                        "asleep": False,
                        "energy_level": 0.72,
                        "physical_friction": "",
                    },
                    "event": {
                        "summary": "午后绕着丽娃河晒太阳走了二十分钟，人反而比窝宿舍清醒多了",
                        "causal_weight": "ambient",
                        "unknown_boundary": "",
                        "involved_npcs": [],
                    },
                    "semantic_takeaway": {
                        "takeaway": "晴冷天气去河边晒太阳走一圈其实比窝宿舍清醒",
                        "origin_hint": "丽娃河散步",
                        "replaces": "冬天出门散步",
                    },
                }
            ]
        )
        rt.world.llm = world_tick_llm  # type: ignore[assignment]
        await rt.run_world_tick(now=t_40 + timedelta(minutes=30))
        sems_now = [m.text for m in rt.store.all_active_memories_by_kind(("semantic_repertoire",), limit=20)]
        assert any("丽娃河" in s or "晴冷天气" in s for s in sems_now)
        assert all("冬天出门散步太冷" not in s for s in sems_now)
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_track_a_wave4_no_self_citation_recall_loop_and_time_bounded_30m_dedup(tmp_path: Path) -> None:
    """Locks Track A Wave-4 deterministic fixes:
    1) Substantive inbound user messages (`len >= 12`) inherit ONLY prior `speaker == "user"` turns in
       `_build_multicue_recall_query`, preventing Celia's own prior anecdotes/long bubbles from creating
       a self-citation prehistory feedback loop; short pronoun follow-ups (`< 12`, e.g. `"那后来呢？"`)
       still inherit the full bilateral chain!
    2) Time-bounded `<=30m` voiced-self & bilateral visible windows scan up to 40 recent bubbles (never
       resurrecting already-spoken solitary residue or `semantic_repertoire` after 16+ bubbles in 15m!).
    """
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=False)
    try:
        t0 = _cst(2026, 11, 28, 22, 0)
        msgs = [
            ChatMessage(id=1, speaker="user", text="今晚准备奖励自己吃顿好的", at=t0 - timedelta(minutes=8)),
            ChatMessage(
                id=2,
                speaker="self",
                text="老葱油拌面铺老板娘都记得我不要青葱只要油汁加辣酱油，别像我上次把两点打成凌晨两点",
                at=t0 - timedelta(minutes=6),
            ),
        ]
        # Substantive incoming user turn (>=12c) must NOT inherit Celia's self anecdote!
        q_subst = rt.mind._build_multicue_recall_query(
            query_hint="你今晚打算吃啥呀顺便问下咖啡馆名",
            recent_qq_texts=[m.text for m in msgs],
            world_block="",
            is_inbound=True,
            recent_qq_messages=msgs,
            now_cst=t0,
        )
        assert "老葱油拌面" not in q_subst and "凌晨两点" not in q_subst
        assert "奖励自己吃顿好的" in q_subst

        # Short pronoun follow-up (<12c) STILL inherits Celia's story anchor cleanly!
        q_short = rt.mind._build_multicue_recall_query(
            query_hint="那后来呢？",
            recent_qq_texts=[m.text for m in msgs],
            world_block="",
            is_inbound=True,
            recent_qq_messages=msgs,
            now_cst=t0,
        )
        assert "老葱油拌面" in q_short

        # 2) Visible-window scan across 20+ bubbles (aligned to native_history_anchor_id, starts on `user`)
        #    deduplicates BOTH unlinked solitary impression anchors AND shared `semantic_repertoire`!
        rt.mind.notebook.concrete_anchors.append(
            f"[{(t0 - timedelta(minutes=25)).strftime('%m-%d %H:%M')}·私下未提] 食堂后排那桌聊逻辑闭环真好笑，低头看自己论文全是没接上的段落"
        )
        rt.store.save_notebook(rt.mind.notebook, at=t0 - timedelta(minutes=25))
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="你今晚吃啥呢",
                at=t0 - timedelta(minutes=20),
            )
        )
        sensory_before_speech = await rt.mind._build_sensory_prompt(
            now_cst=t0 - timedelta(minutes=19),
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="论文写得怎么样了",
        )
        assert "后排那桌聊逻辑闭环" in sensory_before_speech
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="self",
                text="刚才在食堂听见后面吐槽逻辑闭环，低头看自己论文全是没接上的段落",
                at=t0 - timedelta(minutes=18),
            )
        )
        await rt.memory.add_semantic_repertoire(
            takeaway="看似把未来目录先摆出来了其实里头有没有写满外人看不出来",
            occurred_at=t0 - timedelta(minutes=16),
            origin_hint="刚才聊起身边人进度",
            known_by={"self", "user"},
            embed=False,
        )
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="self",
                text="身边人看起来有打算也只是把目录先摆出来了，里头有没有写满外人看不出来",
                at=t0 - timedelta(minutes=15),
            )
        )
        # Anchor native history epoch before the next 18 bubbles (total 21 <= 40 rows keep full epoch visible)
        rt.mind._build_native_chat_history(now_cst=t0 - timedelta(minutes=14), is_inbound=True)
        # Add 18 intervening bubbles within the last 12 minutes (> old `[-12:]/[-16:]` raw slice!)
        for i in range(18):
            rt.store.add_message(
                ChatMessage(
                    id=None,
                    speaker="user" if i % 3 == 0 else "self",
                    text=f"继续深聊第{i}句关于今晚烦心事和未来节奏的普通碎碎念",
                    at=t0 - timedelta(minutes=12) + timedelta(seconds=i * 30),
                )
            )
        sensory = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="感觉别人目录都摆出来了里头写满没写满外人看不出来",
        )
        assert "后排那桌聊逻辑闭环" not in sensory
        assert "[之前聊着聊着一起想明白的看法/梗] 看似把未来目录先摆出来了" not in sensory

        # 3) Track A hygiene: Tier-0 1p atlas avoids unnatural `"我妈沈岚"` & `"刚才我还帮她收齐折叠扇"` anachronism,
        #    and `parse_plain_tag_action` strips dangling orphan `<` fragments from `inner_thought`!
        from companion_daemon.mind_v3.mind_core import parse_plain_tag_action

        assert "我妈沈岚" not in rt.mind.static_prefix
        assert "刚才我还帮她收齐折叠扇" not in rt.mind.static_prefix
        act_dangling, ok_dangling = parse_plain_tag_action("<<说>\n哈哈确实\n</说>")
        assert ok_dangling is True and act_dangling.inner_thought == "" and act_dangling.messages == ["哈哈确实"]
        act_dangling2, _ = parse_plain_tag_action("<想><</想>\n<说>\n嗯\n</说>")
        assert act_dangling2.inner_thought == "" and act_dangling2.messages == ["嗯"]
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_track_a_wave5_sleep_location_reset_stale_intention_quarantine_and_ambient_voiced_dedup(
    tmp_path: Path,
) -> None:
    """Locks Track A Wave-5 deterministic world/state fixes (and reverse boundaries):
    1) `reset_affect_on_sleep()` resets yesterday's public venue (library/canteen) back to dorm
       (or Jiaxing home during winter/summer break), while preserving an existing home location;
    2) `apply_self_intention()` after >=1h stale gap with a non-moving intention NEVER resurrects
       a stale public venue in `render_present_world()`;
    3) `render_present_world(..., compact_inbound=True)` deduplicates already-voiced (<=30m)
       non-causal `ambient` traces while preserving unvoiced `ambient`, `causal` events, and
       user-probed `ambient` events!
    """
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=False)
    try:
        # 1a) Friday afternoon library -> Saturday morning wake resets location to dorm (no library teleport!)
        t_fri = _cst(2026, 11, 27, 14, 30)
        t_sat_wake = _cst(2026, 11, 28, 8, 40)
        rt.world.save_embodied(
            EmbodiedState(
                location="华东师大闵行校区图书馆三楼",
                location_kind="campus_study",
                current_activity="整理期刊笔记",
                co_presence="旁边有几个自习同学",
                asleep=False,
                updated_at=t_fri,
            )
        )
        woke = rt.world.reset_affect_on_sleep(now=t_sat_wake, slept_hours=7.5)
        assert "图书馆" not in woke.location and "宿舍" in woke.location
        assert woke.location_kind == "residence"
        assert "期刊笔记" not in woke.current_activity
        assert woke.co_presence == ""

        # 1b) Winter-break Jiaxing base -> wakes in Jiaxing bedroom, NOT Shanghai dorm!
        t_winter = _cst(2027, 1, 25, 9, 0)
        rt.store.save_kv(
            "macro_life_horizon",
            {"current_base_note": "浙江嘉兴老街家里与父母小书店（寒假返乡）"},
            at=t_winter,
        )
        rt.world.save_embodied(
            EmbodiedState(
                location="老街书店柜台后",
                location_kind="public_venue",
                current_activity="盘货",
                asleep=False,
                updated_at=t_winter - timedelta(hours=12),
            )
        )
        woke_jx = rt.world.reset_affect_on_sleep(now=t_winter, slept_hours=8.0)
        assert "嘉兴" in woke_jx.location

        # 2) Non-moving intention after >=1h stale gap must NEVER resurrect a stale public venue!
        t_pub = _cst(2026, 11, 28, 13, 0)
        t_later = _cst(2026, 11, 28, 15, 30)
        rt.world.save_embodied(
            EmbodiedState(
                location="华东师大闵行校区图书馆三楼",
                location_kind="campus_study",
                current_activity="翻资料",
                asleep=False,
                updated_at=t_pub,
            )
        )
        rt.world.apply_self_intention("把刚收到的消息看一眼", now=t_later)
        wb_after = rt.world.render_present_world(t_later + timedelta(minutes=5), compact_inbound=True)
        assert "图书馆三楼" not in wb_after
        assert "此刻活动：把刚收到的消息看一眼" in wb_after

        # 3) Compact inbound dedups voiced <=30m ambient trace while keeping unvoiced/causal/probed!
        t_now = _cst(2026, 11, 28, 15, 37)
        rt.world.save_embodied(
            EmbodiedState(location="华东师大宿舍", current_activity="准备出门", asleep=False, updated_at=t_now - timedelta(minutes=20))
        )
        rt.world.add_event(
            WorldEvent(
                event_id="ev-amb-voiced",
                occurred_at=t_now - timedelta(minutes=35),
                summary=(
                    "她在宿舍桌上看到周祺留的便条，说这周末实习要加班、晚上不回来吃饭，"
                    "顺手把两人上周说好要去的那家云南菜推到了下周。她回了句行，"
                    "然后把出门的目的地从市区书店改成了学校附近——单程去市区太赶，不如在校园周边转转。"
                ),
                causal_weight="ambient",
            )
        )
        rt.world.add_event(
            WorldEvent(
                event_id="ev-amb-unvoiced",
                occurred_at=t_now - timedelta(minutes=25),
                summary="阳台上晒的围巾被下午的风吹落在了椅子上",
                causal_weight="ambient",
            )
        )
        rt.world.add_event(
            WorldEvent(
                event_id="ev-causal-keep",
                occurred_at=t_now - timedelta(minutes=15),
                summary="收到社团学姐发来消息说下周展签印刷厂临时改了交稿时间",
                causal_weight="causal",
            )
        )
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="self",
                text="我刚也准备出门，三点多去市区有点晚，就学校附近随便转转吧",
                at=t_now - timedelta(minutes=5),
            )
        )
        wb_dedup = rt.world.render_present_world(t_now, compact_inbound=True, query_hint="操场打球的人脱外套了")
        assert "市区书店改成了学校附近" not in wb_dedup
        assert "校园周边转转" not in wb_dedup
        assert "晒的围巾" in wb_dedup
        assert "展签印刷厂" in wb_dedup
        # Reverse boundary: when user explicitly probes the voiced ambient event, it STILL renders!
        wb_probed = rt.world.render_present_world(t_now, compact_inbound=True, query_hint="你去市区还是学校附近转转")
        assert "市区书店改成了学校附近" in wb_probed
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_track_a_wave6_sleep_mood_clock_dates_clip_lingering_bge_single_opener_thread_and_deep_recall(
    tmp_path: Path,
) -> None:
    """Locks ALL 8 Track A Wave-6 deterministic engine fixes and their reverse boundaries:
    1) `apply_sleep_homeostasis` writes timeless mood (no '刚睡醒') + `render_notebook` strips stale (>=75m) wake prefix;
    2) `flush_bookkeeper_now` passes batch timestamp (not wall-clock `now_shanghai()`) to `observe_chat_cadence`;
    3) `_build_native_chat_history` renders `%m-%d %H:%M` dates across multi-day history (KV-safe);
    4) `render_present_world` ambient trace clip (<=72c) preserves key nouns ('冰美式') instead of amputating at 41c;
    5) `lingering_thoughts` uses BGE cosine in-place supersession while keeping distinct thoughts intact;
    6) Single-char standalone punctuated opener lock-in ('嗯，'/'嗯……') detected at >=2/3 without false-triggering on '我...' clauses;
    7) `_render_active_inner_thread` strips already-voiced sentences and keeps unvoiced residue (<=68c);
    8) Deep-water (`low_bandwidth=False`) BGE prehistory recall admits topical `dense=0.52` (`shared_ov>=2`) while rejecting on `low_bandwidth=True` and rejecting `dense=0.45` noise!
    """
    import math as _math
    from companion_daemon.mind_v3.mind_core import render_notebook
    from companion_daemon.mind_v3.models import EpisodicMemory
    from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import detect_opener_and_phrase_lockin

    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM(json_responses=[{"notebook_update": {}, "life_intention": None}])
    target = _FakeReplyTarget()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=lambda: target, pacing_enabled=False)
    try:
        # 1) Sleep homeostasis writes neutral mood (no '刚睡醒') & render_notebook renders it cleanly without regex hack
        t_night = _cst(2026, 11, 26, 23, 0)
        t_wake = _cst(2026, 11, 27, 8, 30)
        t_aft = _cst(2026, 11, 27, 16, 30)
        rt.mind.notebook.current_mood = "有点困"
        rt.mind.notebook.updated_at = t_night
        rt.store.save_notebook(rt.mind.notebook, at=t_night)
        rt.mind.apply_sleep_homeostasis(now=t_wake, slept_well=True)
        assert "刚睡醒" not in rt.mind.notebook.current_mood and "松弛平静" in rt.mind.notebook.current_mood
        rendered_late = render_notebook(rt.mind.notebook, now_cst=t_aft)
        assert "松弛平静" in rendered_late and "刚睡醒" not in rendered_late

        # 2) flush_bookkeeper_now passes batch timestamp (NOT wall-clock now_shanghai()) to observe_chat_cadence
        cadence_ts_seen: list[datetime] = []
        orig_obs = rt.qq.observe_chat_cadence

        def _spy_obs(now_arg: datetime | None = None) -> dict[str, Any]:
            if now_arg is not None:
                cadence_ts_seen.append(now_arg)
            return orig_obs(now_arg)

        rt.qq.observe_chat_cadence = _spy_obs  # type: ignore[method-assign]
        t_batch = _cst(2026, 11, 28, 11, 20)
        rt._pending_bookkeep_turns.append(
            {
                "at": t_batch.isoformat(),
                "wakeup_kind": "inbound_qq",
                "user_text": "中午去吃烤鱼不",
                "inner_thought": "先在宿舍待着",
                "self_messages": ["中午先不出去啦"],
            }
        )
        await rt.flush_bookkeeper_now()
        assert cadence_ts_seen and abs((cadence_ts_seen[-1] - t_batch).total_seconds()) < 1.0

        # 3) Multi-day native chat history stamps %m-%d %H:%M
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="东门难喝咖啡叫啥", at=_cst(2026, 11, 26, 19, 20)))
        rt.store.add_message(ChatMessage(id=None, speaker="self", text="记不太清店名了", at=_cst(2026, 11, 26, 19, 22)))
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="征文交上去了", at=_cst(2026, 11, 27, 16, 30)))
        rt.store.add_message(ChatMessage(id=None, speaker="self", text="交了就好", at=_cst(2026, 11, 27, 16, 32)))
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="路边三花像煤气罐", at=_cst(2026, 11, 28, 14, 15)))
        hist_msgs, latest_blk = rt.mind._build_native_chat_history(
            now_cst=_cst(2026, 11, 28, 14, 15),
            is_inbound=True,
        )
        assert any("[11-26 19:20]" in m["content"] for m in hist_msgs if m["role"] == "user")
        assert any("[11-27 16:30]" in m["content"] for m in hist_msgs if m["role"] == "user")
        assert "[11-28 14:15]" in latest_blk

        # 4) Ambient trace clip (<=72c) preserves 56-char '「白雾」的冰美式' without truncating at 41c
        t_day3 = _cst(2026, 11, 28, 14, 15)
        rt.world.add_event(
            WorldEvent(
                event_id="ev-baiwu-ice",
                occurred_at=t_day3 - timedelta(minutes=45),
                summary="中午在河东食堂吃了碗热汤面，出来时太阳晒得人发懒，她翻出聊天记录把那家叫「白雾」的冰美式店名发过去，附了句吐槽。",
                causal_weight="ambient",
            )
        )
        wb_ice = rt.world.render_present_world(t_day3, compact_inbound=True, query_hint="路边看见三花猫")
        assert "冰美式" in wb_ice

        # 5) lingering_thoughts BGE semantic supersession replaces paraphrased conflict while keeping distinct family note
        async def _lt_embed(text: str) -> list[float]:
            if "书店" in text:
                return [0.0, 1.0, 0.0, 0.0]
            if "闹脾气" in text or "闹情绪" in text:
                return [0.98, 0.0, 0.199, 0.0] if "解释" in text else [1.0, 0.0, 0.0, 0.0]
            return [0.0, 0.0, 1.0, 0.0]

        rt.memory.embed_text = _lt_embed  # type: ignore[method-assign]
        rt.mind.notebook.lingering_thoughts = [
            "月底书店进货款怕爸妈又报喜不报忧",
            "他把流程确认当成我闹情绪，心里还是有点堵",
        ]
        await rt.mind._apply_notebook_update(
            MindAction(notebook_update={"add_lingering_thought": "他又拿还气不气猜我闹脾气，连解释的劲都没了"}),
            now_cst=t_day3,
            wakeup_kind="inbound_qq",
        )
        assert len(rt.mind.notebook.lingering_thoughts) == 2
        assert any("书店进货款" in t for t in rt.mind.notebook.lingering_thoughts)
        assert any("解释的劲都没了" in t for t in rt.mind.notebook.lingering_thoughts)
        assert not any("流程确认" in t for t in rt.mind.notebook.lingering_thoughts)

        # 6) Single-char standalone punctuated opener lock-in ('嗯，'/'嗯……') + reverse boundaries
        r_en = detect_opener_and_phrase_lockin(["嗯……是有点闷", "是老街书店的事", "嗯，就是那种感觉"])
        assert r_en.locked_opener == "嗯" and r_en.locked_hits == 2
        r_en_once = detect_opener_and_phrase_lockin(["嗯……是有点闷", "是老街书店的事", "交房租我肯定认"])
        assert r_en_once.locked_opener == ""
        r_wo_normal = detect_opener_and_phrase_lockin(["我去食堂吃饭了", "我刚回到宿舍", "我在桌上写论文"])
        assert r_wo_normal.locked_opener == ""

        # 7) Single-slot _render_active_inner_thread renders <=45m thought cleanly & clears past 45m
        t_th = _cst(2026, 11, 28, 16, 0)
        rt.mind.record_inner_thought_thread(
            "其实昨晚把日期说岔了一句有点尴尬，但今天先不主动提这个小乌龙了。",
            now=t_th - timedelta(minutes=4),
        )
        th_block = rt.mind._render_active_inner_thread(now_cst=t_th)
        assert "日期说岔" in th_block
        assert rt.mind._render_active_inner_thread(now_cst=t_th + timedelta(minutes=45)) == ""

        # 8) Deep-water (`low_bandwidth=False`) BGE prehistory recall admits topical dense=0.52 + shared_ov>=2
        def _uvec(cx: float) -> list[float]:
            return [cx, _math.sqrt(max(0.0, 1.0 - cx * cx)), 0.0, 0.0]

        async def _q_embed(_text: str) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

        rt.memory.embed_text = _q_embed  # type: ignore[method-assign]
        rt.memory.prehistory = [
            EpisodicMemory(
                mem_id="pre:bookstore52",
                kind="prehistory",
                text="来上海读书一年总惦记去老福州路看看实体二手书店生态，老书架气味让人静下来。",
                occurred_at=_cst(2025, 3, 15, 14, 0),
                known_by={"self"},
                embedding=_uvec(0.52),
            ),
            EpisodicMemory(
                mem_id="pre:noise45",
                kind="prehistory",
                text="实体书店旁边有家卖蛋饼的小摊，早八路过偶尔买一个。",
                occurred_at=_cst(2025, 4, 10, 8, 0),
                known_by={"self"},
                embedding=_uvec(0.45),
            ),
        ]
        q_bk = "我觉得现在小城开实体书店纯属自我感动，早晚全倒闭"
        deep_hits = await rt.memory.spontaneous_recall(q_bk, now=t_th, top_k_prehistory=2, low_bandwidth=False)
        low_hits = await rt.memory.spontaneous_recall(q_bk, now=t_th, top_k_prehistory=2, low_bandwidth=True)
        assert any("老福州路" in h for h in deep_hits)
        assert not any("卖蛋饼" in h for h in deep_hits)
        assert not any("老福州路" in h for h in low_hits)
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_track_b_wave7_symmetric_medium_and_1p_world_memory_hygiene(
    tmp_path: Path,
) -> None:
    """Locks Track B Wave-7 live-rendered 1st-person world/memory prompts & zero legacy question brake."""
    from companion_daemon.mind_v3.mind_core import EVOLVING_CHRONICLE_KV_KEY
    from companion_daemon.mind_v3.models import EpisodicMemory
    from companion_daemon.mind_v3.world_engine import _CORE_NPCS, WorldEngine

    # 1) Core NPC bios unified to 1st-person
    npc_blob = "\n".join(row[3] for row in _CORE_NPCS)
    assert "给我发微信" in npc_blob and "很护着我" in npc_blob
    assert "给知栀" not in npc_blob and "护着女儿" not in npc_blob

    cfg = _make_config(tmp_path)
    store = MindV3Store(tmp_path / "w7_hygiene.sqlite")
    stub_llm = _StubPlainLLM(
        json_responses=[
            {
                "current_base_note": "上海华东师大宿舍",
                "life_arcs": [{"arc": "论文推进", "stage": "整理初稿中", "next_inflection": "下周导师答疑"}],
                "settled_milestones": ["2026-09 升入大三"],
                "undercurrents": [],
            }
        ]
    )
    try:
        t_bday = _cst(2026, 4, 12, 10, 0)
        world = WorldEngine(cfg, store, llm=stub_llm, bootstrap_day0_horizon=False)
        # 1b) Live-seeded store NPCs (both relation & recent_state)
        seeded_blob = "\n".join(f"{n.relation} {n.recent_state}" for n in world.store.all_npcs())
        assert "给我发微信" in seeded_blob and "很护着我" in seeded_blob
        assert "给知栀" not in seeded_blob and "护着女儿" not in seeded_blob

        # 2) Birthday calendar cues (delta 0, 1, 2) all 1st-person
        for delta_d, prefix in ((0, "今天是我的"), (1, "明天（4月12日）是我的"), (2, "后天（4月12日）是我的")):
            cues = world.special_date_cues(t_bday - timedelta(days=delta_d))
            joined = "\n".join(cues)
            assert prefix in joined and "沈知栀的" not in joined

        # 3) advance_macro_horizon live system_prompt & user_prompt with chronicle + open causal arc seeded!
        store.save_kv(
            EVOLVING_CHRONICLE_KV_KEY,
            {
                "active_strivings": ["把大三专业课论文写顺"],
                "post20_chapters": ["2026-09 升入大三，开始独立找史料"],
            },
            at=t_bday - timedelta(days=2),
        )
        store.add_world_event(
            WorldEvent(
                event_id="ev-w7-open",
                occurred_at=t_bday - timedelta(hours=5),
                summary="导师约了下周二下午面谈论文提纲",
                causal_weight="causal",
                unknown_boundary="还没定下具体修改方向",
            )
        )
        await world.advance_macro_horizon(now=t_bday, force=True)
        assert stub_llm.json_calls
        macro_sys = stub_llm.json_calls[-1]["system_prompt"]
        macro_prompt = stub_llm.json_calls[-1]["user_prompt"]
        assert macro_sys.startswith("这是我（沈知栀）隔一阵梳理近阶段生活重心")
        assert "宏观人生时间轴推演器" not in macro_sys and "Day 0 立人" not in macro_sys
        assert "不可逆传记坐标" not in macro_sys and "严禁第三人称" not in macro_sys
        assert "【近期个人成长与心里挂着的奔头（保持内外人生主线一致）】" in macro_prompt
        assert "[走过的成长节点]" in macro_prompt and "【上一次梳理的生活主线】" in macro_prompt
        assert "【近期还没落定的事】" in macro_prompt and "尚未落定：" in macro_prompt
        assert "已落定节点" in macro_prompt
        assert "Tier-1" not in macro_prompt and "角色近期" not in macro_prompt and "她此刻的" not in macro_prompt
        assert "已封存成长章节" not in macro_prompt and "客观传记阶段" not in macro_prompt
        assert "上一次宏观人生轴" not in macro_prompt and "未决因果线" not in macro_prompt

        # 4) MemoryRiver ToM / organic resonance (idioculture + 6d_ccrt!) / BGE prehistory resonance all 1st-person
        river = MemoryRiver(cfg, store)
        store.add_memory(
            EpisodicMemory(
                mem_id="priv-rent-w7",
                kind="episodic_world",
                text="室友周祺差点被中介骗走两千块实习短租押金，找辅导员才要回来",
                occurred_at=t_bday - timedelta(hours=3),
                known_by={"self"},
            )
        )
        mm = river.detect_prior_knowledge_mismatch("听说你室友周祺差点被中介骗走两千块实习短租押金啊")
        assert mm is not None and "我从未向对方提过这件事" in mm and "你从未向对方提过" not in mm

        res_idio = river.detect_organic_resonance(
            "路过街角看见一只胖得像煤气罐的三花猫蹲着晒太阳",
            now=t_bday,
            idioculture=["路边胖得像煤气罐的三花猫是咱俩的暗号"],
            allow_6d_ccrt=False,
        )
        assert res_idio is not None and "我们之间的老梗/默契" in res_idio["spark"]
        assert "你们之间的老梗" not in res_idio["spark"]

        # Non-vacuous 6d_ccrt branch check: zero raw English clinical keys (`ccrt` / `命中维度`)!
        res_6d = river.detect_organic_resonance(
            "老街书店进货账本算不清，我爸拿远进货单眯着眼核对，我替家里垫单不敢说手头紧，只能自己咬牙扛着啃白水挂面",
            now=t_bday,
            allow_6d_ccrt=True,
        )
        assert res_6d is not None and res_6d["source"] == "6d_ccrt"
        assert "勾起我心里那段" in res_6d["spark"]
        assert "命中维度" not in res_6d["spark"] and "ccrt" not in res_6d["spark"].lower()

        res_sil = river.detect_organic_resonance(
            "",
            now=t_bday,
            silence_gap_hours=24.0,
            lingering_thoughts=["昨天被冷落晾了一整天，心里堵得慌"],
            active_affect_dims=("hurt", "loneliness"),
            allow_6d_ccrt=True,
        )
        assert res_sil is not None and res_sil["source"] == "6d_ccrt_rumination"
        assert "隐约勾起过往那段" in res_sil["spark"] and "20 年成长记忆" not in res_sil["spark"]

        # 5) Pure neutral factual self-repetition & tool mirror (ZERO X->Y modality/reply prescriptions or pink-elephant bans!)
        mind_w7 = MindCore(cfg, store, river, stub_llm)  # type: ignore[arg-type]
        gov_w7 = OutreachGovernor(store)
        gov_w7.record_delivered_tools(["photo:老街门头"], now=t_bday - timedelta(minutes=90))
        gov_w7.record_delivered_tools([], now=t_bday - timedelta(minutes=75))
        gov_w7.record_delivered_tools(["photo:梧桐树"], now=t_bday - timedelta(minutes=60))
        photo_mirror_3h = " ".join(gov_w7.factual_tool_mirror(now=t_bday))
        assert "最近 3 小时已经发过 2 张照片" in photo_mirror_3h and "只打字更自然" not in photo_mirror_3h
        gov_w7.record_delivered_tools([], now=t_bday - timedelta(minutes=30))
        gov_w7.record_delivered_tools(["photo:热汤面"], now=t_bday - timedelta(minutes=12))
        photo_mirror = " ".join(gov_w7.factual_tool_mirror(now=t_bday))
        assert "发过一张照片" in photo_mirror and "只打字更自然" not in photo_mirror and "打字聊天更自然" not in photo_mirror
        store.add_message(ChatMessage(id=None, speaker="self", text="[表情包:摊会儿]", modality="sticker", at=t_bday - timedelta(minutes=8)))
        store.add_message(ChatMessage(id=None, speaker="self", text="嗯……刚才去食堂吃了碗热汤面准备回宿舍了", at=t_bday - timedelta(minutes=7)))
        store.add_message(ChatMessage(id=None, speaker="user", text="挺好的", at=t_bday - timedelta(minutes=5)))
        store.add_message(ChatMessage(id=None, speaker="self", text="嗯，刚才去食堂吃了碗热汤面准备回宿舍了", at=t_bday - timedelta(minutes=3)))
        rep_w7 = mind_w7._measure_self_repetition_cue(now=t_bday) or ""
        assert "刚才已经发过表情包了" in rep_w7 and "只打字更自然" not in rep_w7
        assert "我都用「嗯……」起头" in rep_w7 and "不要再用" not in rep_w7 and "务必换" not in rep_w7
        assert "刚才上一轮我已经讲过几乎一样的内容了" in rep_w7 and "直接顺着对方的新话往下聊" not in rep_w7

        async def _const_emb(_txt: str) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

        river.embed_text = _const_emb  # type: ignore[method-assign]
        river.prehistory = [
            EpisodicMemory(
                mem_id="pre-w7-res",
                kind="prehistory",
                text="高三晚自习回家撞见爸爸把进货单举远眯着眼看。",
                occurred_at=_cst(2023, 3, 1, 22, 0),
                known_by={"self"},
                embedding=[1.0, 0.0, 0.0, 0.0],
            )
        ]
        res_bge = await river.match_bge_prehistory_resonance("晚上视频看见爸爸把单子拿远眯着眼核对")
        assert res_bge is not None and "勾起我过往真实的一段记忆：" in res_bge["spark"]
        assert "勾起你过往" not in res_bge["spark"] and "可自然联想讲起" not in res_bge["spark"]
    finally:
        store.close()


@pytest.mark.asyncio
async def test_commit1_track_a_invariants_bigrams_tags_sticker_correct_fact_and_sleep_venue(
    tmp_path: Path,
) -> None:
    """Locks Commit 1 Track A deterministic fixes & reverse boundaries:
    1) `_prehistory_content_bigrams` splits across punctuation/stopwords without bridge-gluing;
    2) `_strip_prompt_line_tags` strips both leading stamps and trailing `（私下...）` tags;
    3) `_measure_self_repetition_cue` uses injected `now`/Clock with a 30m sticker window;
    4) `correct_fact()` updates matching `nb.concrete_anchors` in-place (both standalone and via `_apply_notebook_update`);
    5) Unified sleep-entry invariant snaps public venues back to home base (dorm or Jiaxing break bedroom),
       clears public `co_presence` and study/work `physical_friction` across all 3 entry paths.
    """
    import math as _math
    from companion_daemon.mind_v3.clock import FakeClock
    from companion_daemon.mind_v3.memory_river import _prehistory_content_bigrams
    from companion_daemon.mind_v3.mind_core import _strip_prompt_line_tags
    from companion_daemon.mind_v3.models import EpisodicMemory, LivingNotebook

    # 1) Prehistory content-bigram filtering
    cbi = _prehistory_content_bigrams("忘说了，刚被室友拽出来吃烤肉，自己直接回去")
    assert "说刚" not in cbi
    assert "出来" not in cbi and "自己" not in cbi and "直接" not in cbi
    assert "室友" in cbi and "烤肉" in cbi

    # 2) Leading and trailing meta-tag stripping
    assert _strip_prompt_line_tags("[11-27 21:15]（私下经历，对方按理不知情） 食堂改论文") == "食堂改论文"
    assert _strip_prompt_line_tags("[明天] 下午三点去图书馆（私下安排，对方按理不知情）") == "下午三点去图书馆"

    t0 = _cst(2026, 11, 27, 21, 40)
    clock = FakeClock(t0)
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    rt = MindV3Runtime(config=cfg, llm=llm, pacing_enabled=False, clock=clock)  # type: ignore[arg-type]
    try:
        def _uvec(cx: float) -> list[float]:
            return [cx, _math.sqrt(max(0.0, 1.0 - cx * cx)), 0.0, 0.0]

        async def _q_embed(_text: str) -> list[float]:
            return [1.0, 0.0, 0.0, 0.0]

        rt.memory.embed_text = _q_embed  # type: ignore[method-assign]
        rt.memory.prehistory = [
            EpisodicMemory(
                mem_id="pre:c1_filler",
                kind="prehistory",
                text="那天自己直接出来在走廊站了会儿，觉得刚才那阵风挺凉。",
                occurred_at=_cst(2024, 11, 1, 18, 0),
                known_by={"self"},
                embedding=_uvec(0.54),
            ),
            EpisodicMemory(
                mem_id="pre:c1_book",
                kind="prehistory",
                text="三月周末独自去老福州路逛实体二手书店，旧纸和樟脑味让人静下来。",
                occurred_at=_cst(2025, 3, 15, 14, 0),
                known_by={"self"},
                embedding=_uvec(0.53),
            ),
        ]
        hits_filler = await rt.memory.spontaneous_recall(
            "我刚才自己直接出来走走，觉得外面风好大", now=t0, top_k_prehistory=2, low_bandwidth=False
        )
        assert not any("走廊站了会儿" in h for h in hits_filler)
        hits_book = await rt.memory.spontaneous_recall(
            "现在很多实体书店其实早就变味了", now=t0, top_k_prehistory=2, low_bandwidth=False
        )
        assert any("老福州路" in h for h in hits_book)

        # 3) Sticker 30m window via FakeClock / explicit `now`
        rt.store.add_message(
            ChatMessage(id=None, speaker="self", text="[表情包:摊会儿]", modality="sticker", at=t0)
        )
        assert "刚才已经发过表情包了" in (rt.mind._measure_self_repetition_cue(now=t0 + timedelta(minutes=29)) or "")
        assert "刚才已经发过表情包了" not in (rt.mind._measure_self_repetition_cue(now=t0 + timedelta(minutes=31)) or "")
        clock.set(t0 + timedelta(minutes=35))
        assert "刚才已经发过表情包了" not in (rt.mind._measure_self_repetition_cue(now=clock.now()) or "")

        # 4) `correct_fact()` updates matching `nb.concrete_anchors` in-place
        rt.mind.notebook = LivingNotebook(
            concrete_anchors=[
                "[11-26 10:00] 对方住在杭州西湖区",
                "[11-26 12:00·私下未提] 下周要去医院复查牙科",
                "[11-26 18:00] 周末约好一起吃云南菜",
            ]
        )
        rt.store.save_notebook(rt.mind.notebook, at=t0)
        await rt.mind._apply_notebook_update(
            MindAction(
                notebook_update={
                    "correct_fact": {"old_keyword": "西湖区", "new_text": "对方刚搬到杭州滨江区了"}
                }
            ),
            now_cst=t0 + timedelta(hours=1),
            wakeup_kind="inbound_qq",
        )
        nb_corr = rt.store.load_notebook()
        assert any("滨江区" in a for a in nb_corr.concrete_anchors)
        assert not any("西湖区" in a for a in nb_corr.concrete_anchors)
        assert any("云南菜" in a for a in nb_corr.concrete_anchors)
        # Standalone `MemoryRiver.correct_fact()` preserves privacy tag on private anchor
        rt.memory.correct_fact("牙科", "复查牙科改期到下个月月初", now=t0 + timedelta(hours=2))
        nb_priv = rt.store.load_notebook()
        assert any("下个月月初" in a and "·私下未提]" in a for a in nb_priv.concrete_anchors)
        assert not any("下周要去医院复查牙科" in a for a in nb_priv.concrete_anchors)

        # 5) Unified sleep-entry venue invariant across all 3 paths
        # 5a) Structured `apply_state_proposal(sleep_transition="enter")` while at library
        rt.world.save_embodied(
            EmbodiedState(
                location="华东师大闵行校区图书馆三楼",
                location_kind="campus_study",
                current_activity="整理古代文学论文笔记",
                physical_friction="图书馆自习区不能发语音",
                co_presence="斜对面几个同学在敲键盘",
                asleep=False,
                updated_at=t0,
            )
        )
        rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter", activity="睡觉"),
            now=t0 + timedelta(minutes=10),
        )
        e1 = rt.world.load_embodied()
        assert e1.asleep is True
        assert e1.location_kind == "residence"
        assert "宿舍" in e1.location and "图书馆" not in e1.location
        assert e1.co_presence == ""
        assert e1.physical_friction == "正在睡觉，没看手机"

        # 5b) `_update_circadian(deep_night_settle)` while at study room during winter break
        t_win = _cst(2027, 1, 25, 2, 15)
        rt.store.save_kv("macro_life_horizon", {"current_base_note": "浙江嘉兴老家与父母书店（寒假返乡）"}, at=t_win)
        rt.world.save_embodied(
            EmbodiedState(
                location="校外通宵自习室",
                location_kind="campus_study",
                current_activity="赶提纲",
                physical_friction="不能大声说话",
                co_presence="旁边还有人在背书",
                awake_hours=15.0,
                asleep=False,
                updated_at=t_win - timedelta(minutes=30),
            )
        )
        meta_2 = rt.world._load_meta()
        e2 = rt.world.load_embodied()
        rt.world._update_circadian(e2, meta_2, t_win)
        assert e2.asleep is True
        assert e2.location_kind == "residence"
        assert "嘉兴" in e2.location and "自习室" not in e2.location
        assert e2.co_presence == ""
        assert e2.physical_friction == "正在睡觉，没看手机"

        # 5c) `WorldEngine.tick()` `embodied_update(asleep=True)` while in public venue
        class _SleepTickLLM:
            async def complete_json(self, **_kw: Any) -> tuple[dict[str, Any], CallTelemetry]:
                return (
                    {
                        "embodied_update": {
                            "asleep": True,
                            "current_activity": "关灯睡着了",
                        },
                        "event": None,
                    },
                    CallTelemetry(
                        recorded_at=t_win,
                        provider="stub",
                        model="stub",
                        purpose="world_engine_step",
                        latency_ms=1,
                        prompt_tokens=1,
                        cache_hit_tokens=0,
                        completion_tokens=1,
                        cost_cny=0.0,
                    ),
                )

        rt.store.save_kv("macro_life_horizon", {}, at=t_win)
        rt.world.llm = _SleepTickLLM()
        t_pub = _cst(2026, 11, 28, 23, 50)
        rt.world.save_embodied(
            EmbodiedState(
                location="华东师大河东食堂",
                location_kind="dining",
                current_activity="看手机",
                physical_friction="食堂里人挺吵",
                co_presence="旁边有人收拾餐盘",
                asleep=False,
                updated_at=t_pub - timedelta(hours=2),
            )
        )
        await rt.world.tick(now=t_pub)
        e3 = rt.world.load_embodied()
        assert e3.asleep is True
        assert "宿舍" in e3.location and "食堂" not in e3.location
        assert e3.co_presence == ""
        assert e3.physical_friction == "正在睡觉，没看手机"
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_commit2_tier1_convergence_and_native_history_copresence_comeback(tmp_path: Path) -> None:
    """Locks Commit 2 Track A single-point Tier-1 convergence & native_history_mode context bridge:
    1) `native_history_mode=True` surfaces active `shared_copresence` (respecting 30m TTL) and pending
       `come_back` wakes even though `qq_feed_block` is skipped;
    2) Fired `come_back` wakeup preserves its `query_hint` memo inside `【此刻唤醒情境】`;
    3) Non-native mode (`native_history_mode=False`) reads `qq_feed_block` once without double-printing.
    """
    from companion_daemon.mind_v3.models import ScheduledWake

    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=_FakeReplyTarget, pacing_enabled=False)
    try:
        t0 = _cst(2026, 11, 28, 20, 0)
        rt.qq.set_shared_copresence("B站视频 BV1xx411c7mD", at=t0 - timedelta(minutes=10))
        rt.store.schedule_wake(
            ScheduledWake(
                wake_id="cb-commit2-1",
                kind="come_back",
                due_at=t0 + timedelta(minutes=25),
                note="写完这节提纲回来问他展看咋样",
            )
        )

        p_native = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="当前时间：2026-11-28 20:00",
            qq_feed_block="",
            query_hint="这个视频剪辑有点意思",
            native_history_mode=True,
            latest_burst_block="【对方刚刚发来的新消息】\n[20:00] 这个视频剪辑有点意思",
        )
        assert "当前共同看着的内容：B站视频 BV1xx411c7mD" in p_native
        assert "此前记着待会儿补聊的念头：20:25（写完这节提纲回来问他展看咋样）" in p_native

        # Non-native mode receives qq_feed_block cleanly without duplicate extra block
        feed_txt = rt.qq.render_sensory_feed(t0, is_inbound=False)
        p_feed = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="living_checkin",
            world_block="当前时间：2026-11-28 20:00",
            qq_feed_block=feed_txt,
            query_hint="",
            native_history_mode=False,
        )
        assert p_feed.count("当前共同看着的内容：B站视频 BV1xx411c7mD") == 1
        assert p_feed.count("写完这节提纲回来问他展看咋样") == 1

        # Fired `come_back` wakeup preserves its memo note in `【此刻唤醒情境】` even after wake marked fired
        rt.store.mark_wake_status("cb-commit2-1", "fired")
        p_cb = await rt.mind._build_sensory_prompt(
            now_cst=t0 + timedelta(minutes=25),
            wakeup_kind="come_back",
            world_block="当前时间：2026-11-28 20:25",
            qq_feed_block="",
            query_hint="写完这节提纲回来问他展看咋样",
            native_history_mode=True,
        )
        assert "写完这节提纲回来问他展看咋样" in p_cb

        # Reverse boundary: expired (>30m) shared_copresence naturally disappears on native_history_mode=True too
        p_expired = await rt.mind._build_sensory_prompt(
            now_cst=t0 + timedelta(minutes=35),
            wakeup_kind="inbound_qq",
            world_block="当前时间：2026-11-28 20:35",
            qq_feed_block="",
            query_hint="睡前随便聊聊",
            native_history_mode=True,
        )
        assert "当前共同看着的内容" not in p_expired
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_commit3_world_events_weight_split_digested_visibility_and_single_slot_thread(
    tmp_path: Path,
) -> None:
    """Locks Commit 3 Track A invariants:
    1) Weight-split `render_present_world`: 48h `causal` events (even with empty `unknown_boundary`) survive
       flooding >=10 later `ambient` events, while today's `ambient` stays capped at max 2;
    2) Digested `WorldEvent` (in `digested_event_ids`) is NEVER hidden in `render_present_world`, while
       `evaluate_organic_solitary_trigger` still respects `digested_event_ids`;
    3) `run_solitary_reflection` propagates `event_id` into `solitary_reflections` so `render_present_world`
       attaches 1 indented line under that `WorldEvent` within 18h (and drops past 18h), with NO standalone
       `第一人称余波` section;
    4) Single-slot `active_inner_thread`: empty `bookkeeper` keeps it, archival `bookkeeper` clears it on write.
    """
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM(
        responses=[
            "<想>教务处把评奖通知提前了，这周得先把材料表补齐。</想>\n[眼里记下的] 教务处提前截止让我心里一下紧起来",
        ],
        json_responses=[
            {"notebook_update": {}, "life_intention": None, "aftermath_seconds": None},
            {
                "notebook_update": {
                    "add_lingering_thought": "实习答复这周应该有消息了，一直挂在心上",
                },
                "life_intention": None,
                "aftermath_seconds": None,
            },
        ],
    )
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=_FakeReplyTarget, pacing_enabled=False)
    try:
        t0 = _cst(2026, 11, 28, 10, 0)
        ev_causal = WorldEvent(
            event_id="we:causal-weight-split",
            occurred_at=t0 - timedelta(hours=20),
            causal_weight="causal",
            summary="教务处昨天发通知把评奖材料截止提前到了下周二",
            unknown_boundary="",
        )
        rt.world.add_event(ev_causal)
        for i in range(10):
            rt.world.add_event(
                WorldEvent(
                    event_id=f"we:amb-flood-{i}",
                    occurred_at=t0 - timedelta(minutes=120 - i * 10),
                    causal_weight="ambient",
                    summary=f"今天日常琐事片段第{i}条刚好路过便利店",
                )
            )
        wb_split = rt.world.render_present_world(t0, compact_inbound=True, query_hint="随便聊聊")
        assert "评奖材料截止提前" in wb_split
        assert "第8条" in wb_split and "第9条" in wb_split
        assert "第7条" not in wb_split

        # Trigger event_salience -> run_solitary_reflection persists event_id & marks digested_event_ids
        rt.world.save_embodied(EmbodiedState(location="华东师大宿舍", asleep=False, updated_at=t0))
        sol = await rt.run_solitary_reflection(now=t0)
        assert sol is not None
        meta = rt.store.load_kv("solitary_reflection_meta") or {}
        assert "we:causal-weight-split" in (meta.get("digested_event_ids") or [])
        assert rt.evaluate_organic_solitary_trigger(now=t0 + timedelta(minutes=45)) is None

        # Digested event STILL stays visible in WorldEngine, with 1-line solitary impression attached under it!
        wb_digested = rt.world.render_present_world(t0 + timedelta(minutes=30), compact_inbound=True, query_hint="晚饭吃啥")
        assert "评奖材料截止提前" in wb_digested
        assert "当时心里记着：教务处提前截止让我心里一下紧起来" in wb_digested

        # Past 18h solitary annotation falls off while causal event within 48h stays!
        wb_past_18h = rt.world.render_present_world(t0 + timedelta(hours=19), compact_inbound=True, query_hint="晚饭吃啥")
        assert "评奖材料截止提前" in wb_past_18h
        assert "当时心里记着：" not in wb_past_18h

        # Single-slot active_inner_thread protection against non-self archival, world_event batches, stale timestamps, and silent followups!
        t_chat = t0 + timedelta(hours=2)
        rt.mind.record_inner_thought_thread("等实习答复这事有点悬，先别主动跟他说", now=t_chat)
        await rt.mind.bookkeep_turns(
            [
                {
                    "at": (t_chat + timedelta(minutes=1)).isoformat(),
                    "wakeup_kind": "inbound_qq",
                    "user_text": "在忙啥",
                    "inner_thought": "等实习答复这事有点悬，先别主动跟他说",
                    "self_messages": ["在看书呢"],
                }
            ]
        )
        assert rt.store.load_kv("active_inner_thread")  # Survived `{}` flush!
        p_after_empty = await rt.mind._build_sensory_prompt(
            now_cst=t_chat + timedelta(minutes=5),
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="哦哦看什么书",
        )
        assert "等实习答复这事有点悬" in p_after_empty
        assert "第一人称余波" not in p_after_empty

        # Counterpart-thread / resolved-old-keyword bookkeep OR routine world_event bookkeep MUST NOT clear active_inner_thread!
        llm.json_responses = [
            {
                "notebook_update": {
                    "update_counterpart_thread": "他这周也在准备答辩PPT",
                    "resolved_thought_keyword": "早先别的旧事",
                }
            },
            {"notebook_update": {"add_lingering_thought": "图书馆二楼那盏台灯又闪了"}},  # world_event routine batch
            {"notebook_update": {"add_lingering_thought": "实习答复确实还悬着，先自己稳住"}},  # stale conv batch
            {"notebook_update": {"add_lingering_thought": "实习答复确实还悬着，先自己稳住"}},  # matching conv batch
        ]
        await rt.mind.bookkeep_turns(
            [
                {
                    "at": (t_chat + timedelta(minutes=6)).isoformat(),
                    "wakeup_kind": "inbound_qq",
                    "user_text": "我这周也在赶答辩",
                    "inner_thought": "等实习答复这事有点悬，先别主动跟他说",
                    "self_messages": ["那你先忙"],
                }
            ]
        )
        assert rt.store.load_kv("active_inner_thread")  # Preserved on counterpart_thread + resolved_*!

        await rt.mind.bookkeep_turns(
            [
                {
                    "at": (t_chat + timedelta(minutes=10)).isoformat(),
                    "wakeup_kind": "world_event",
                    "user_text": "去图书馆二楼自习发现台灯闪",
                    "inner_thought": "去换个座位吧",
                }
            ]
        )
        assert rt.store.load_kv("active_inner_thread")  # Preserved across routine world_event bookkeep!

        # Silent follow-up wakeup (`aftermath` with messages=[]) MUST NOT overwrite unexpired substantive slot!
        rt.mind._record_conversational_inner_thought(
            MindAction(inner_thought="算了先不追问了", messages=[]),
            now_cst=t_chat + timedelta(minutes=11),
            wakeup_kind="self_aftermath",
            is_inbound=False,
            parse_ok=True,
        )
        cur_th = rt.store.load_kv("active_inner_thread")
        assert cur_th and "等实习答复这事有点悬" in cur_th[0]["thought"]

        # Stale earlier batch (at < active_inner_thread.at) MUST NOT clear a newer slot!
        rt.mind.record_inner_thought_thread("刚又想到实习答复还是先不提", now=t_chat + timedelta(minutes=15))
        await rt.mind.bookkeep_turns(
            [
                {
                    "at": (t_chat + timedelta(minutes=12)).isoformat(),
                    "wakeup_kind": "inbound_qq",
                    "user_text": "旧回合消息",
                    "inner_thought": "旧回合内心",
                    "self_messages": ["嗯好"],
                }
            ]
        )
        assert "刚又想到实习答复" in rt.store.load_kv("active_inner_thread")[0]["thought"]

        # Current/later archival conversational batch -> clears active_inner_thread cleanly!
        await rt.mind.bookkeep_turns(
            [
                {
                    "at": (t_chat + timedelta(minutes=16)).isoformat(),
                    "wakeup_kind": "inbound_qq",
                    "user_text": "哦哦看什么书",
                    "inner_thought": "刚又想到实习答复还是先不提",
                    "self_messages": ["随便翻翻散文"],
                }
            ]
        )
        assert rt.store.load_kv("active_inner_thread") == []

        # Ambient WorldEvent with solitary reflection in compact_inbound STILL attaches residue inside `今日日常足迹`!
        rt.store.add_world_event(
            WorldEvent(
                event_id="we:amb-sol-attach",
                occurred_at=t_chat + timedelta(minutes=20),
                causal_weight="ambient",
                summary="傍晚在便利店挑了盒热红豆沙",
            )
        )
        rt.store.save_kv(
            "solitary_reflections",
            [
                {
                    "at": (t_chat + timedelta(minutes=22)).isoformat(),
                    "event_id": "we:amb-sol-attach",
                    "impression": "冬天捧热豆沙手心一下暖和了",
                    "thought": "暖和",
                }
            ],
            at=t_chat + timedelta(minutes=22),
        )
        wb_amb_sol = rt.world.render_present_world(
            t_chat + timedelta(minutes=30),
            compact_inbound=True,
            query_hint="晚上吃什么",
        )
        assert "今日日常足迹：" in wb_amb_sol and "冬天捧热豆沙手心一下暖和了" in wb_amb_sol
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_commit4_no_recent_facts_deterministic_exclude_and_asymmetric_visible_dedup(
    tmp_path: Path,
) -> None:
    """Locks Commit 4 Track A invariants (anti-amnesia + single-point projection + asymmetric coverage):
    1) Removes `近 48 小时记住的具体事` (`recent_facts`) and Slot B `recency_boost` (pure relevance wins);
    2) `spontaneous_recall(..., exclude_texts=...)` excludes items already rendered in `world_block`,
       `concrete_anchors[-10:]`, and `prospective` BEFORE top-k slicing, protects `{"self"}` privacy
       from un-tagged public text, and recovers 100% immediately when slid off `concrete_anchors[-10:]`;
    3) Aligned `native_history_anchor_id` visible pool pops pre-user leading `self` rows and respects
       `sleep_reset` (while catching >30m in-window echoes without time blackouts and recovering once
       messages roll out past `native_history_anchor_id`);
    4) Strict asymmetric coverage (`len(cand_bi)` denominator, NEVER `min()`): a short cover phrase
       NEVER masks a longer secret in `render_notebook` or `recalled`.
    """
    from companion_daemon.mind_v3.mind_core import render_notebook

    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=_FakeReplyTarget, pacing_enabled=False)
    try:
        t0 = _cst(2026, 11, 29, 15, 0)

        # 1) Slot B removes recency_boost: higher relevance 50h memory beats lower relevance 2h memory
        await rt.memory.add_episodic(
            kind="episodic_chat",
            text="上次聊到东门那家新开的旧书铺子里藏着绝版诗集和手写书签",
            occurred_at=t0 - timedelta(hours=50),
            known_by={"self", "user"},
            embed=False,
        )
        await rt.memory.add_episodic(
            kind="episodic_chat",
            text="中午顺路经过东门站了半分钟",
            occurred_at=t0 - timedelta(hours=2),
            known_by={"self", "user"},
            embed=False,
        )
        top1_rec = await rt.memory.spontaneous_recall(
            "东门旧书铺子绝版诗集手写书签",
            now=t0,
            top_k_episodic=1,
            top_k_semantic=0,
            top_k_prehistory=0,
        )
        assert len(top1_rec) == 1 and "绝版诗集" in top1_rec[0]

        # 2) exclude_texts skips already-projected items BEFORE top_k slicing, protects privacy, and
        #    recovers immediately when an anchor rolls past `concrete_anchors[-10:]`!
        rt.mind.notebook.concrete_anchors = [
            "[11-29 14:00] 东门那家新开的旧书铺子里藏着绝版诗集和手写书签",
        ]
        await rt.memory.add_episodic(
            kind="episodic_world",
            text="昨晚偷偷在图书馆顶楼走廊打电话哭了一场这事没跟任何人说",
            occurred_at=t0 - timedelta(hours=14),
            known_by={"self"},
            embed=False,
        )
        # Un-tagged public exclude string MUST NOT hide private `{"self"}` memory;
        # `concrete_anchors[-10:]` item IS excluded so top_k_episodic=1 yields the second hit!
        rec_excluded = await rt.memory.spontaneous_recall(
            "东门旧书铺子绝版诗集 经过东门站",
            now=t0,
            top_k_episodic=1,
            top_k_semantic=0,
            top_k_prehistory=0,
            exclude_texts=rt.mind.notebook.concrete_anchors[-10:],
        )
        assert all("绝版诗集" not in r for r in rec_excluded)
        assert any("东门站" in r for r in rec_excluded)

        priv_safe = await rt.memory.spontaneous_recall(
            "图书馆顶楼走廊打电话哭",
            now=t0,
            top_k_episodic=2,
            top_k_semantic=0,
            top_k_prehistory=0,
            exclude_texts=["[11-29 10:00] 昨晚在图书馆顶楼走廊打电话"],  # un-tagged!
        )
        assert any("哭了一场" in r for r in priv_safe)

        # Slide the poetry bookstore anchor past `concrete_anchors[-10:]` -> recovers immediately (0s blackout!)
        for k in range(10):
            rt.mind.notebook.concrete_anchors.append(f"[11-29 14:1{k}] 无关日常备忘第{k}件")
        p_recovered = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="东门旧书铺子绝版诗集和手写书签",
        )
        assert "近 48 小时记住的具体事" not in p_recovered
        assert "绝版诗集" in p_recovered

        # 3) Asymmetric short-cover protection in render_notebook & recalled
        long_secret_anchor = "[11-29 13:00·私下未提] 刚才去老街书店买纸发现抽屉里压着外婆病历单和三十万欠条"
        nb_cov = LivingNotebook(concrete_anchors=[long_secret_anchor])
        assert "三十万欠条" in render_notebook(
            nb_cov,
            recent_qq_texts=["刚才去老街书店买纸"],
            recent_self_texts=["刚才去老街书店买纸"],
        )

        # 4) Native history alignment: leading `self` before first `user` popped (does not suppress),
        #    >30m in-window echo DOES suppress, sleep_reset clears dedup, and anchor rollover recovers!
        rt.mind.notebook.concrete_anchors = []
        await rt.memory.add_semantic_repertoire(
            takeaway="深夜逛便利店买热豆浆时总觉得路灯下影子拉得老长",
            occurred_at=t0 - timedelta(days=5),
            origin_hint="大二冬天",
            known_by={"self", "user"},
            embed=False,
        )
        # Leading `self` BEFORE any `user` message: popped from visible window -> NOT suppressed!
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="self",
                text="深夜逛便利店买热豆浆时总觉得路灯下影子拉得老长",
                at=t0 - timedelta(hours=3),
            )
        )
        p_pre_user = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="深夜逛便利店买热豆浆路灯下影子拉得老长",
        )
        assert "影子拉得老长" in p_pre_user

        # Now add an opening `user` turn + `self` echo 2h ago (>30m!) inside same session -> suppressed!
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="夜里冷不冷", at=t0 - timedelta(hours=2, minutes=10)))
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="self",
                text="深夜逛便利店买热豆浆时总觉得路灯下影子拉得老长",
                at=t0 - timedelta(hours=2),
            )
        )
        p_in_window = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="深夜逛便利店买热豆浆路灯下影子拉得老长",
        )
        assert "[之前聊着聊着一起想明白的看法/梗] 深夜逛便利店买热豆浆时总觉得路灯下影子拉得老长" not in p_in_window

        # Sleep reset boundary clears pre-sleep suppression -> memory becomes recallable again!
        rt.store.save_kv("last_sleep_reset_at", (t0 - timedelta(minutes=30)).isoformat(), at=t0)
        p_post_sleep = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="深夜逛便利店买热豆浆路灯下影子拉得老长",
        )
        assert "影子拉得老长" in p_post_sleep

        # Clear sleep reset and push >40 messages so anchor_id rolls forward past the echo -> recovers too!
        rt.store.save_kv("last_sleep_reset_at", "", at=t0)
        for i in range(42):
            rt.store.add_message(
                ChatMessage(
                    id=None,
                    speaker="user" if i % 2 == 0 else "self",
                    text=f"换话题聊第{i}句明天早八课程表安排",
                    at=t0 - timedelta(minutes=45) + timedelta(seconds=i * 30),
                )
            )
        rt.mind._build_native_chat_history(now_cst=t0, is_inbound=True)
        p_scrolled = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="深夜逛便利店买热豆浆路灯下影子拉得老长",
        )
        assert "影子拉得老长" in p_scrolled
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_commit1_structured_embodied_invariants_and_bookkeeper_proposal(tmp_path: Path) -> None:
    """Locks Commit 1 Track A structured embodied invariants & zero-keyword transition validation:
    1) `EmbodiedState.from_dict` defaults missing `location_kind` to `"residence"` and unknown values to `"public_venue"`;
    2) Public-venue sleep entry (`enter`) normalizes back to residence, clears `co_presence`, sets sleep physics & `sleep_started_at`;
    3) Wake guard rejects `slept_hours < 0.5h` unless `force_wake=True`, and valid wake resets via `reset_affect_on_sleep`;
    4) Transit, cross-`location_kind` move, and `>=60m` stale gap clear residual `co_presence` and `physical_friction`;
    5) `apply_self_intention("我才不去图书馆")` / `"好困才不想睡觉"` never teleport or force sleep;
    6) Late-night `dining` staleness triggers without Chinese restaurant keywords;
    7) `flush_bookkeeper_now` delivers `embodied_proposal` even when `had_life_intention=True`.
    """
    from companion_daemon.mind_v3.clock import FakeClock

    # 1) EmbodiedState.from_dict backwards compatibility
    assert EmbodiedState.from_dict({"location": "华东师大宿舍"}).location_kind == "residence"
    assert EmbodiedState.from_dict({"location": "某处", "location_kind": "unknown_spot"}).location_kind == "public_venue"
    assert EmbodiedState.from_dict({"location": "食堂", "location_kind": "dining"}).location_kind == "dining"

    t0 = _cst(2026, 11, 29, 20, 0)
    clock = FakeClock(t0)
    cfg = _make_config(tmp_path)
    llm = _StubPlainLLM(
        responses=[
            "<想>去夜宵店喝碗热汤吧</想>\n<说>\n我去买碗热汤啦\n</说>\n[现实去做] 去吃热汤",
        ],
        json_responses=[
            {
                "notebook_update": {},
                "life_intention": "去吃热汤",
                "embodied_proposal": {
                    "location_kind": "dining",
                    "location": "Campus Bistro",
                    "activity": "喝热汤",
                },
            }
        ],
    )
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=_FakeReplyTarget, pacing_enabled=False, clock=clock)
    try:
        # 5) Pure negation/text intentions NEVER teleport or enter sleep
        rt.world.save_embodied(
            EmbodiedState(
                location="华东师大宿舍",
                location_kind="residence",
                current_activity="在屋里看书",
                co_presence="周祺在收拾书包",
                asleep=False,
                updated_at=t0,
            )
        )
        rt.world.apply_self_intention("我才不去图书馆", now=t0 + timedelta(minutes=2))
        e_neg1 = rt.world.load_embodied()
        assert e_neg1.location == "华东师大宿舍"
        assert e_neg1.location_kind == "residence"
        assert e_neg1.asleep is False
        assert rt.world.get_pending_intention() == "我才不去图书馆"

        rt.world.apply_self_intention("好困才不想睡觉", now=t0 + timedelta(minutes=4))
        assert rt.world.load_embodied().asleep is False

        # 7) Bookkeeper `embodied_proposal` flows through even when foreground set `had_life_intention=True`!
        await rt.handle_inbound_burst(
            [ChatMessage(id=None, speaker="user", text="晚上去哪吃", at=t0 + timedelta(minutes=6), platform_msg_id="u-c1")],
            now=t0 + timedelta(minutes=6),
        )
        assert await rt.flush_bookkeeper_now() is True
        e_dining = rt.world.load_embodied()
        assert e_dining.location == "Campus Bistro"
        assert e_dining.location_kind == "dining"
        assert e_dining.co_presence == ""  # Cross-kind move cleared dorm co_presence!

        # 6) Late-night dining quarantine WITHOUT Chinese canteen keywords!
        t_late = _cst(2026, 11, 29, 23, 45)
        e_dining.updated_at = t_late - timedelta(minutes=10)
        rt.world.save_embodied(e_dining)
        wb_late = rt.world.render_present_world(t_late)
        assert "Campus Bistro" not in wb_late
        assert "早已自然结束" in wb_late

        # 4) Transit & >=60m stale gap clear residual co_presence & physical_friction
        rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(
                location_kind="campus_study",
                location="二教 204",
                activity="自习",
                co_presence="前排两个同学在讨论",
                physical_friction="教室需要保持安静",
            ),
            now=t0 + timedelta(minutes=10),
        )
        e_study = rt.world.load_embodied()
        assert e_study.co_presence == "前排两个同学在讨论"
        assert e_study.physical_friction == "教室需要保持安静"
        rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(location_kind="transit", location="回宿舍路上", activity="走回宿舍"),
            now=t0 + timedelta(minutes=20),
        )
        e_transit = rt.world.load_embodied()
        assert e_transit.location_kind == "transit"
        assert e_transit.co_presence == ""
        assert e_transit.physical_friction == ""

        # 2) Public-venue sleep entry normalizes to residence & clears co_presence
        rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(
                location_kind="public_venue",
                location="校外通宵咖啡馆",
                activity="趴桌上",
                co_presence="店员在收拾杯子",
                physical_friction="环境吵",
            ),
            now=t0 + timedelta(minutes=25),
        )
        t_sleep = t0 + timedelta(minutes=30)
        e_sleep = rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="enter"),
            now=t_sleep,
        )
        assert e_sleep.asleep is True
        assert e_sleep.location_kind == "residence"
        assert "宿舍" in e_sleep.location and "咖啡馆" not in e_sleep.location
        assert e_sleep.co_presence == ""
        assert e_sleep.energy_level == 0.05
        assert e_sleep.activity_absorption == 1.0
        assert e_sleep.physical_friction == "正在睡觉，没看手机"
        assert e_sleep.physical_feel == "入睡中"
        assert rt.world._load_meta().get("sleep_started_at") == t_sleep.isoformat()

        # 3) Wake guard rejects slept_hours < 0.5h unless force_wake=True
        e_early = rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="wake"),
            now=t_sleep + timedelta(minutes=20),
        )
        assert e_early.asleep is True
        assert rt.world._load_meta().get("sleep_started_at") == t_sleep.isoformat()

        # Valid wake after >= 0.5h (or force_wake=True)
        t_wake = t_sleep + timedelta(hours=7, minutes=30)
        e_wake = rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="wake"),
            now=t_wake,
        )
        assert e_wake.asleep is False
        assert e_wake.location_kind == "residence"
        assert e_wake.co_presence == ""
        assert e_wake.appearance == EmbodiedState().appearance
        assert "sleep_started_at" not in rt.world._load_meta()
        assert rt.world._load_meta().get("last_woke_up_at") == t_wake.isoformat()

        # force_wake=True bypasses <0.5h check cleanly & preserves supplied appearance
        t_nap = t_wake + timedelta(hours=4)
        rt.world.apply_state_proposal(EmbodiedTransitionProposal(sleep_transition="enter"), now=t_nap)
        e_forced = rt.world.apply_state_proposal(
            EmbodiedTransitionProposal(sleep_transition="wake", appearance="米白针织衫配牛仔裤"),
            now=t_nap + timedelta(minutes=10),
            force_wake=True,
        )
        assert e_forced.asleep is False
        assert e_forced.appearance == "米白针织衫配牛仔裤"

        # Morning wake tick via WorldEngine.tick(): circadian wake + echoed `sleep_transition="wake"`
        # MUST NOT discard daily outfit (`appearance`), `location`, or `current_activity`!
        t_night = _cst(2026, 11, 30, 23, 30)
        rt.world.apply_state_proposal(EmbodiedTransitionProposal(sleep_transition="enter"), now=t_night)
        llm.json_responses = [
            {
                "embodied_update": {
                    "location": "华东师大宿舍书桌前",
                    "location_kind": "residence",
                    "current_activity": "起床换好衣服整理书包",
                    "appearance": "浅灰卫衣配藏青帆布包，黑发扎低马尾",
                    "physical_feel": "睡饱后头脑清醒",
                    "co_presence": "周祺在洗漱",
                    "sleep_transition": "wake",
                    "asleep": False,
                    "activity_absorption": 0.2,
                },
                "event": None,
            }
        ]
        t_morning = _cst(2026, 12, 1, 7, 30)
        await rt.world.tick(now=t_morning)
        e_morn = rt.world.load_embodied()
        assert e_morn.asleep is False
        assert e_morn.appearance == "浅灰卫衣配藏青帆布包，黑发扎低马尾"
        assert e_morn.location == "华东师大宿舍书桌前"
        assert e_morn.current_activity == "起床换好衣服整理书包"
        assert e_morn.co_presence == "周祺在洗漱"
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_commit2_consolidation_guard_cross_day_resolution_somatic_and_semantic_recall(
    tmp_path: Path,
) -> None:
    """Commit 2 Track A closure tests:
    1) `consolidate_long_term_memory` rejects `parse_error` without advancing `last_consolidation_meta`,
       and requests `max_tokens=2400` on valid runs;
    2) DeepSeek JSON retry forwards non-thinking `reasoning_effort` and `max_tokens >= 2400`;
    3) `_matches_resolution_cue` matches paraphrased cues (`下午改时间那事` -> `下午那事`) for both
       `lingering_thoughts` and `undercurrents`, while rejecting pure temporal-only coincidences;
    4) `WorldEngine` prompts numbered `[L0]..[L2]` lingering_thoughts and `MindV3Runtime.run_world_tick`
       clears `resolved_lingering_indices` through `MindCore`;
    5) Low-arousal somatic substrate (`affect=(-0.28, 0.14)`) renders non-empty texture;
    6) `semantic_repertoire` indexes `body + origin_hint` and recalls abstract cross-topic queries.
    """
    import dataclasses as _dataclasses
    import math as _math

    from companion_daemon.mind_v3.clock import FakeClock
    from companion_daemon.mind_v3.llm_client import UnifiedLLMClient

    cfg = _make_config(tmp_path)
    t0 = _cst(2026, 11, 28, 21, 0)

    class _StubConsolidationLLM:
        def __init__(self, json_replies: list[dict[str, Any]]) -> None:
            self._replies = list(json_replies)
            self.json_calls: list[dict[str, Any]] = []
            self.calls = self.json_calls

        async def complete_json(self, **kwargs: Any) -> tuple[dict[str, Any], CallTelemetry]:
            self.json_calls.append(kwargs)
            rep = self._replies.pop(0) if self._replies else {}
            return rep, CallTelemetry(
                recorded_at=t0,
                provider="test",
                model="test",
                purpose=str(kwargs.get("purpose") or ""),
                latency_ms=1,
                prompt_tokens=10,
                cache_hit_tokens=0,
                completion_tokens=10,
                cost_cny=0.0,
            )

        async def complete_text(self, **kwargs: Any) -> tuple[str, str, CallTelemetry]:
            return "", "", CallTelemetry(
                recorded_at=t0,
                provider="test",
                model="test",
                purpose=str(kwargs.get("purpose") or ""),
                latency_ms=1,
                prompt_tokens=10,
                cache_hit_tokens=0,
                completion_tokens=10,
                cost_cny=0.0,
            )

    llm = _StubConsolidationLLM(
        [
            {"parse_error": "truncated", "messages": []},
            {
                "evolving_chronicle": None,
                "semantic_repertoire_updates": [],
                "stable_portrait": None,
                "idioculture": None,
                "self_narrative": None,
                "keep_lingering_thoughts": None,
                "keep_undercurrents": None,
                "keep_counterpart_threads": None,
                "dominant_tide": None,
                "relational_feel": None,
                "chapter_memory": None,
                "chapter_known_by_user": False,
            },
            {
                "event": {
                    "causal_weight": "ambient",
                    "summary": "在二教走廊正好遇见他把改后的论文打印稿递过来，当面顺好了安排。",
                    "unknown_boundary": "",
                    "involved_npcs": [],
                    "irreversible": False,
                },
                "resolved_lingering_indices": ["L0"],
            },
        ]
    )
    rt = MindV3Runtime(cfg, llm=llm, feeds=None, clock=FakeClock(t0), pacing_enabled=False)  # type: ignore[arg-type]
    try:
        # 1) parse_error MUST return False and MUST NOT advance last_consolidation_meta
        rt.mind.notebook.concrete_anchors = ["[11-28 19:00] 晚饭吃了馄饨"]
        assert rt.store.load_kv("last_consolidation_meta") is None
        ran_fail = await rt.mind.consolidate_long_term_memory(now=t0, force=True)
        assert ran_fail is False
        assert rt.store.load_kv("last_consolidation_meta") is None
        assert llm.json_calls[-1]["max_tokens"] == 2400

        # Next valid response DOES succeed and advance meta
        ran_ok = await rt.mind.consolidate_long_term_memory(now=t0 + timedelta(minutes=5), force=True)
        assert ran_ok is True
        assert rt.store.load_kv("last_consolidation_meta") is not None

        # 2) DeepSeek JSON retry forwards reasoning_effort="disabled" & max_tokens >= 2400
        import json as _json

        import httpx as _httpx

        ds_cfg = _dataclasses.replace(
            _make_config(tmp_path),
            deepseek_api_key="sk-test",
            deepseek_model="deepseek-v4",
        )
        captured_ds_payloads: list[dict[str, Any]] = []

        def _ds_handler(request: _httpx.Request) -> _httpx.Response:
            captured_ds_payloads.append(_json.loads(request.content.decode("utf-8")))
            if len(captured_ds_payloads) == 1:
                return _httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": '{"bad": '}}],
                        "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                    },
                )
            return _httpx.Response(
                200,
                json={
                    "choices": [{"message": {"content": '{"ok": true}'}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )

        ds_client = UnifiedLLMClient(
            ds_cfg,
            provider_override="deepseek",
            transport=_httpx.MockTransport(_ds_handler),
            clock=FakeClock(t0),
        )
        try:
            parsed_ds, _ = await ds_client.complete_json(
                system_prompt="sys",
                user_prompt="user",
                purpose="mind_v3_consolidation",
                temperature=0.35,
                max_tokens=1200,
            )
            assert parsed_ds == {"ok": True}
            assert len(captured_ds_payloads) == 2
            assert captured_ds_payloads[1]["thinking"] == {"type": "disabled"}
            assert captured_ds_payloads[1]["max_tokens"] >= 2400
        finally:
            await ds_client.aclose()

        # Non-DeepSeek providers (`openrouter`, `tokenhub`, `gemini`) MUST ALSO survive parse_error retry!
        for prov_name, extra_cfg in (
            ("openrouter", {"openrouter_api_key": "sk-or-test"}),
            ("tokenhub", {"tokenhub_api_key": "sk-th-test"}),
            ("gemini", {"gemini_api_key": "sk-gem-test", "gemini_base_url": "https://generativelanguage.googleapis.com"}),
        ):
            prov_cfg = _dataclasses.replace(_make_config(tmp_path), **extra_cfg)
            prov_payloads: list[dict[str, Any]] = []

            def _make_handler(p_name: str, payloads_out: list[dict[str, Any]]):
                def _handler(request: _httpx.Request) -> _httpx.Response:
                    payloads_out.append(_json.loads(request.content.decode("utf-8")))
                    raw_txt = '{"bad": ' if len(payloads_out) == 1 else '{"ok": true}'
                    if p_name == "gemini":
                        return _httpx.Response(
                            200,
                            json={
                                "candidates": [{"content": {"parts": [{"text": raw_txt}]}}],
                                "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5},
                            },
                        )
                    return _httpx.Response(
                        200,
                        json={
                            "choices": [{"message": {"content": raw_txt}}],
                            "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                        },
                    )

                return _handler

            prov_client = UnifiedLLMClient(
                prov_cfg,
                provider_override=prov_name,
                transport=_httpx.MockTransport(_make_handler(prov_name, prov_payloads)),
                clock=FakeClock(t0),
            )
            try:
                parsed_prov, _ = await prov_client.complete_json(
                    system_prompt="sys",
                    user_prompt="user",
                    purpose="world_engine_step",
                    temperature=0.7,
                    max_tokens=900,
                )
                assert parsed_prov == {"ok": True}, f"retry failed on {prov_name}: {parsed_prov}"
                assert len(prov_payloads) == 2
                if prov_name in {"openrouter", "tokenhub"}:
                    assert prov_payloads[1]["max_tokens"] >= 2400
            finally:
                await prov_client.aclose()

        # 3) Paraphrased resolution cues clear lingering_thoughts + undercurrents without pure-temporal misfire
        rt.mind.notebook.lingering_thoughts = [
            "这人下午那事，今天还一直没给个准信",
            "图书馆借书下周三到期记得去续借",
            "今天下午还要去打印社取讲义",
        ]
        rt.mind.notebook.undercurrents = [
            "关于下午那事一直没个明确说法，心里有点悬着",
            "下个月回家给爸妈带点新茶叶",
        ]
        await rt.mind._apply_notebook_update(
            MindAction(
                messages=[],
                notebook_update={
                    "resolved_thought_keyword": "下午改时间那事",
                    "resolved_undercurrent_keyword": "下午改时间那事",
                },
            ),
            now_cst=t0 + timedelta(minutes=10),
            wakeup_kind="inbound_qq",
        )
        assert all("下午那事" not in x for x in rt.mind.notebook.lingering_thoughts)
        assert any("图书馆借书" in x for x in rt.mind.notebook.lingering_thoughts)
        assert any("打印社" in x for x in rt.mind.notebook.lingering_thoughts)  # "下午" alone must not misfire!
        assert rt.mind.notebook.undercurrents == ["下个月回家给爸妈带点新茶叶"]

        # Pure temporal coincidence ("今天下午" vs "今天下午") without content cue MUST NOT clear
        rt.mind.notebook.lingering_thoughts = ["今天下午要去校医院拿体检单"]
        await rt.mind._apply_notebook_update(
            MindAction(messages=[], notebook_update={"resolved_thought_keyword": "今天下午去喝咖啡"}),
            now_cst=t0 + timedelta(minutes=12),
            wakeup_kind="inbound_qq",
        )
        assert rt.mind.notebook.lingering_thoughts == ["今天下午要去校医院拿体检单"]

        # 4) WorldEngine lists numbered [L0]..[L2] and runtime.run_world_tick clears `resolved_lingering_indices`
        rt.mind.notebook.lingering_thoughts = [
            "昨天说好把论文打印稿带给我一直没见人影",
            "周五文学社讨论提纲还没整理",
            "嘉兴家里寄来的梅干菜快递还没查单号",
        ]
        rt.store.save_notebook(rt.mind.notebook, at=t0 + timedelta(minutes=15))
        t_world = t0 + timedelta(hours=3)
        emb_w = rt.world.load_embodied()
        emb_w.asleep = False
        emb_w.updated_at = t0 + timedelta(minutes=15)
        rt.world.save_embodied(emb_w)
        await rt.run_world_tick(now=t_world)
        world_user_prompt = llm.json_calls[-1]["user_prompt"]
        assert "[L0] 昨天说好把论文打印稿带给我" in world_user_prompt
        assert "[L1] 周五文学社讨论提纲" in world_user_prompt
        assert "[L2] 嘉兴家里寄来的梅干菜快递" in world_user_prompt
        assert len(rt.mind.notebook.lingering_thoughts) == 2
        assert all("论文打印稿" not in t for t in rt.mind.notebook.lingering_thoughts)
        assert rt.mind.notebook.lingering_thoughts == [
            "周五文学社讨论提纲还没整理",
            "嘉兴家里寄来的梅干菜快递还没查单号",
        ]

        # 5) Somatic low-arousal threshold widened: (-0.28, 0.14) and (0.28, 0.14) produce texture
        assert "整个人莫名提不起劲" in describe_raw_somatic_substrate(
            energy_level=0.75,
            core_affect_valence=-0.28,
            core_affect_arousal=0.14,
        )
        assert "心情莫名挺轻松" in describe_raw_somatic_substrate(
            energy_level=0.75,
            core_affect_valence=0.28,
            core_affect_arousal=0.14,
        )

        # 6) semantic_repertoire: origin_hint indexed at write+search & calibrated dense/content gate
        vec_q = [1.0, 0.0, 0.0, 0.0]
        vec_sem_direct = [0.60, _math.sqrt(1.0 - 0.60**2), 0.0, 0.0]  # cos = 0.60 >= 0.58, 0 shared bigrams -> recalled!
        vec_sem_cross = [0.52, 0.0, _math.sqrt(1.0 - 0.52**2), 0.0]   # cos = 0.52 >= 0.50 w/ >=1 content bigram -> recalled!
        vec_noise_bg = [0.48, 0.0, 0.0, _math.sqrt(1.0 - 0.48**2)]    # cos = 0.48 BGE background noise, 0 overlap -> rejected!
        vec_neg = [0.22, 0.0, -_math.sqrt(1.0 - 0.22**2), 0.0]        # cos = 0.22 -> rejected!
        seen_embed_inputs: list[str] = []

        async def _fake_embed_sem(text: str) -> list[float]:
            seen_embed_inputs.append(text)
            if "划痕" in text or "铅笔批注" in text:
                return vec_sem_direct
            if "老店木门" in text:
                return vec_sem_cross
            if "最容易被哪种不起眼的细节戳中" in text or "《一一》" in text or "木门" in text or "今晚加班好累" in text:
                return vec_q
            if "熟食摊" in text:
                return vec_noise_bg
            return vec_neg

        rt.memory.embed_text = _fake_embed_sem  # type: ignore[method-assign]
        await rt.memory.add_semantic_repertoire(
            takeaway="旧木桌划痕与旧书铅笔批注总比崭新东西更容易留住时间感",
            occurred_at=t_world - timedelta(days=3),
            origin_hint="重看《一一》随想",
            known_by={"self"},
            embed=True,
        )
        await rt.memory.add_semantic_repertoire(
            takeaway="巷口老店木门褪色后反而更有老城味道",
            occurred_at=t_world - timedelta(days=3),
            origin_hint="路过巷口",
            known_by={"self"},
            embed=True,
        )
        await rt.memory.add_semantic_repertoire(
            takeaway="超市晚上八点半以后的打折熟食摊永远挤满刚下班的大人",
            occurred_at=t_world - timedelta(days=3),
            origin_hint="路过菜市场门口",
            known_by={"self"},
            embed=True,
        )
        assert any("旧木桌划痕" in s and "重看《一一》随想" in s for s in seen_embed_inputs)
        recalled_cross = await rt.memory.spontaneous_recall(
            "最容易被哪种不起眼的细节戳中",
            now=t_world,
            top_k_prehistory=0,
            top_k_episodic=0,
            top_k_semantic=2,
        )
        assert any("旧木桌划痕与旧书铅笔批注" in r and "模糊印象：重看《一一》随想" in r for r in recalled_cross)
        assert all("打折熟食摊" not in r for r in recalled_cross)

        # Cross-topic content-word intersection (`木门` >= 1 content bigram) admits cos=0.52 >= 0.50!
        recalled_content = await rt.memory.spontaneous_recall(
            "刚才路过看到那扇木门掉漆了",
            now=t_world,
            top_k_prehistory=0,
            top_k_episodic=0,
            top_k_semantic=2,
        )
        assert any("老店木门" in r for r in recalled_content)

        # Reverse boundary: casual chat at BGE background noise cos=0.48 with 0 content overlap MUST NOT recall!
        recalled_noise = await rt.memory.spontaneous_recall(
            "今晚加班好累想早点回去休息",
            now=t_world,
            top_k_prehistory=0,
            top_k_episodic=0,
            top_k_semantic=2,
        )
        assert all("打折熟食摊" not in r for r in recalled_noise)

        # Also verify offline lexical matching hits `origin_hint` (`《一一》`) without BGE!
        async def _no_embed(_: str) -> list[float] | None:
            return None

        rt.memory.embed_text = _no_embed  # type: ignore[method-assign]
        recalled_origin_lex = await rt.memory.spontaneous_recall(
            "聊起《一一》里那些不起眼的片刻",
            now=t_world,
            top_k_prehistory=0,
            top_k_episodic=0,
            top_k_semantic=2,
        )
        assert any("旧木桌划痕与旧书铅笔批注" in r for r in recalled_origin_lex)
    finally:
        await rt.aclose()


@pytest.mark.asyncio
async def test_commit1_semantic_gate_clause_dedup_and_idioculture_river(tmp_path: Path) -> None:
    """Locks Commit 1 Track A invariants:
    1) `semantic_repertoire` & `idioculture` BGE relevance gate rejects 0.48-0.56 background noise
       with 0 content overlap, while admitting `dense >= 0.58`, `dense >= 0.50` + >=1 content bigram,
       `lex >= 0.25 and dense >= 0.45`, and offline `lex >= 0.16`;
    2) Visible-chat `exclude_texts` excludes discussed `semantic_repertoire` / `idioculture` BEFORE
       `top_k_semantic` (freeing slots for other memories, `recall_k_sem == 2`) without hiding
       undiscussed `{"self"}` private memories, and recovers cleanly once scrolled out;
    3) 60-110 char condensed `semantic_repertoire` with 12/35 or 9/22 content bigram / clause overlap
       is caught by `semantic_content_covered`, while a short filler never masks a longer secret;
    4) `render_notebook()` omits `idioculture` by default (`include_idioculture=True` keeps it for
       bookkeeper), while `idioculture` syncs to `episodic_memories` (`kind='idioculture'`), lazily
       backfills legacy notebook rows, surfaces `[我们之间的老梗/默契]` on topic, supersedes on
       consolidation removal, and skips `recent_memories_lines` / `_lookup_raw_grounding_facts`.
    """
    import math as _math
    from companion_daemon.mind_v3.clock import FakeClock
    from companion_daemon.mind_v3.memory_river import (
        _prehistory_content_bigrams,
        asymmetric_content_covered,
        semantic_content_covered,
    )
    from companion_daemon.mind_v3.mind_core import render_notebook

    cfg = _make_config(tmp_path)
    t0 = _cst(2026, 12, 1, 15, 0)
    clock = FakeClock(t0)
    llm = _StubPlainLLM()
    rt = MindV3Runtime(config=cfg, llm=llm, reply_target_factory=_FakeReplyTarget, pacing_enabled=False, clock=clock)
    try:
        # 1) Gate calibration: reject 0.48 & 0.55 BGE noise, admit >=0.58, >=0.50+content, lex>=0.25+dense>=0.45
        def _uvec(cx: float, axis: int = 1, dims: int = 10) -> list[float]:
            v = [0.0] * dims
            v[0] = cx
            if axis > 0:
                v[axis] = _math.sqrt(max(0.0, 1.0 - cx * cx))
            return v

        async def _gate_embed(text: str) -> list[float]:
            if "咖啡店排队" in text:
                return _uvec(0.48, 1)
            if "旧电影片尾字幕" in text:
                return _uvec(0.55, 2)
            if "顺手留电话" in text:
                return _uvec(0.52, 3)
            if "开一家半夜不睡书店" in text:
                return _uvec(0.46, 4)
            if "煤气罐" in text:
                return _uvec(0.40, 5)
            return _uvec(1.0, 0)

        rt.memory.embed_text = _gate_embed  # type: ignore[method-assign]
        await rt.memory.add_semantic_repertoire(
            takeaway="周末去新开的咖啡店排队半小时才拿到冰美式，店里放的爵士乐太吵",
            occurred_at=t0 - timedelta(days=2),
            known_by={"self"},
            embed=True,
        )
        await rt.memory.add_semantic_repertoire(
            takeaway="每次看老文艺片都要把旧电影片尾字幕慢慢听完才肯起身离场",
            occurred_at=t0 - timedelta(days=2),
            known_by={"self"},
            embed=True,
        )
        await rt.memory.add_semantic_repertoire(
            takeaway="雨天借伞给陌生同学时顺手留电话其实挺考验分寸",
            occurred_at=t0 - timedelta(days=2),
            known_by={"self"},
            embed=True,
        )
        rt.mind.notebook.idioculture = [
            "以后毕业一起在巷口开一家半夜不睡书店咖啡馆",
            "学校西门那只胖得像煤气罐的路边三花猫是咱俩的暗号",
        ]
        rt.store.save_notebook(rt.mind.notebook, at=t0)

        # Default render_notebook() MUST NOT broadcast idioculture; bookkeeper flag keeps it
        assert "我们之间的默契/老梗" not in render_notebook(rt.mind.notebook, now_cst=t0)
        assert "半夜不睡书店咖啡馆" not in render_notebook(rt.mind.notebook, now_cst=t0)
        assert "半夜不睡书店咖啡馆" in render_notebook(rt.mind.notebook, now_cst=t0, include_idioculture=True)

        # Casual unrelated query at 0.48 & 0.55 BGE background noise -> ZERO hits!
        casual_hits = await rt.memory.spontaneous_recall(
            "今天实验课提前下课了，晚上打算去食堂吃热面",
            now=t0,
            top_k_prehistory=0,
            top_k_episodic=0,
            top_k_semantic=4,
        )
        assert casual_hits == []
        # Lazy backfill happened once on notebook.idioculture -> indexed in episodic_memories!
        idio_rows = rt.store.all_active_memories_by_kind(("idioculture",), limit=20)
        assert len(idio_rows) == 2
        assert all(r.known_by == {"self", "user"} for r in idio_rows)
        # Skipped in recent_memories_lines and WorldEngine._lookup_raw_grounding_facts!
        assert all("半夜不睡书店" not in x for x in rt.memory.recent_memories_lines(t0))
        assert rt.world._lookup_raw_grounding_facts(["半夜不睡书店", "三花猫"]) == []

        # >= 0.50 + >=1 content bigram ("借伞") -> recalled!
        umbrella_hits = await rt.memory.spontaneous_recall(
            "下雨没带伞只能找同学借伞",
            now=t0,
            top_k_prehistory=0,
            top_k_episodic=0,
            top_k_semantic=2,
        )
        assert any("雨天借伞" in h for h in umbrella_hits)

        # Strong lex>=0.25 + dense=0.46 (>=0.45) -> idioculture recalled cleanly with full text!
        idio_hits = await rt.memory.spontaneous_recall(
            "以后毕业还想开半夜不睡书店咖啡馆吗",
            now=t0,
            top_k_prehistory=0,
            top_k_episodic=0,
            top_k_semantic=2,
        )
        assert any(h.startswith("[我们之间的老梗/默契]") and "半夜不睡书店咖啡馆" in h for h in idio_hits)
        # dense=0.40 (<0.45) with lex>=0.25 -> rejected when BGE is active!
        low_dense_idio = await rt.memory.spontaneous_recall(
            "今天路边三花猫蹲在花坛上",
            now=t0,
            top_k_prehistory=0,
            top_k_episodic=0,
            top_k_semantic=2,
        )
        assert all("煤气罐" not in h for h in low_dense_idio)

        # Offline fallback (embed_text -> None): lex >= 0.16 admits genuine lexical match
        async def _offline_embed(_t: str) -> list[float] | None:
            return None

        rt.memory.embed_text = _offline_embed  # type: ignore[method-assign]
        offline_idio = await rt.memory.spontaneous_recall(
            "今天看到路边三花猫蹲在花坛上",
            now=t0,
            top_k_prehistory=0,
            top_k_episodic=0,
            top_k_semantic=2,
        )
        assert any("煤气罐" in h for h in offline_idio)

        # 2) Clause-aware coverage on 60-110 char semantic_repertoire (e.g. ~11/31 bigrams)
        long_sem = (
            "总觉得很多长辈嘴上嫌年轻人太折腾安分不下来，"
            "其实只是怕自己半辈子守着的稳妥规矩在别人手里失灵，"
            "倒未必真把前程看得多透彻"
        )
        long_bi = _prehistory_content_bigrams(long_sem)
        spoken_clause = "很多长辈总嘴上嫌年轻人太折腾，觉得安分不下来才省心"
        spoken_bi = _prehistory_content_bigrams(spoken_clause)
        shared_n = len(long_bi & spoken_bi)
        assert 9 <= shared_n < len(long_bi) * 0.50
        assert asymmetric_content_covered(long_sem, spoken_bi, (spoken_clause,)) is False
        assert semantic_content_covered(long_sem, spoken_bi, (spoken_clause,)) is True
        # Reverse privacy boundary: short remark NEVER masks a long private secret!
        secret_anchor = "刚才去老街书店买纸发现抽屉里压着外婆病历单和三十万欠条一直没敢跟人讲"
        short_cover = "刚才去老街书店买纸"
        assert semantic_content_covered(secret_anchor, _prehistory_content_bigrams(short_cover), (short_cover,)) is False

        # 3) Visible window excludes spoken idioculture/semantic BEFORE top_k_semantic (freeing slot!)
        #    and recovers immediately once scrolled past native_history_anchor_id; recall_k_sem == 2.
        async def _all_high_embed(t: str) -> list[float]:
            if "安分不下来" in t:
                return _uvec(0.66, 6)
            if "真正合拍的朋友" in t:
                return _uvec(0.64, 7)
            if "热汤面" in t and "长辈" not in t:
                return _uvec(0.62, 8)
            if "全麦吐司" in t:
                return _uvec(0.61, 9)
            return _uvec(1.0, 0)

        rt.memory.embed_text = _all_high_embed  # type: ignore[method-assign]
        # Re-add two shared semantic entries on same high vector + 1 idioculture
        await rt.memory.add_semantic_repertoire(
            takeaway=long_sem,
            occurred_at=t0 - timedelta(days=1),
            known_by={"self", "user"},
            embed=True,
        )
        await rt.memory.add_semantic_repertoire(
            takeaway="真正合拍的朋友哪怕隔半个月不联系再开口也不会生分",
            occurred_at=t0 - timedelta(days=1),
            known_by={"self", "user"},
            embed=True,
        )
        await rt.memory.add_semantic_repertoire(
            takeaway="私下觉得冬天还是得靠一碗热汤面才算活过来",
            occurred_at=t0 - timedelta(days=1),
            known_by={"self"},
            embed=True,
        )
        rt.store.add_message(ChatMessage(id=None, speaker="user", text="怎么突然聊到长辈和老梗了", at=t0 - timedelta(minutes=10)))
        rt.store.add_message(ChatMessage(id=None, speaker="self", text=spoken_clause, at=t0 - timedelta(minutes=8)))
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="self",
                text="毕业后真想开一家半夜不睡书店咖啡馆",
                at=t0 - timedelta(minutes=7),
            )
        )
        # Untrue/un-tagged user message echoing private `热汤面` MUST NOT suppress `{"self"}` memory!
        rt.store.add_message(
            ChatMessage(
                id=None,
                speaker="user",
                text="私下觉得冬天还是得靠一碗热汤面才算活过来",
                at=t0 - timedelta(minutes=5),
            )
        )
        seen_top_k_sem: list[int] = []
        orig_sr = rt.memory.spontaneous_recall

        async def _spy_sr(query: str, *, now: datetime, **kw: Any) -> list[str]:
            seen_top_k_sem.append(int(kw.get("top_k_semantic", -1)))
            return await orig_sr(query, now=now, **kw)

        rt.memory.spontaneous_recall = _spy_sr  # type: ignore[method-assign]
        p_vis = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="长辈嫌年轻人折腾 半夜不睡书店咖啡馆 冬天热汤面",
        )
        assert seen_top_k_sem[-1] == 2
        assert "安分不下来" not in p_vis
        assert "半夜不睡书店咖啡馆" not in p_vis
        # Freed semantic slot lets `热汤面` (protected private) and/or `真正合拍的朋友` surface!
        assert "热汤面" in p_vis

        # Scroll past native_history_anchor_id -> discussed idioculture & long_sem recover!
        for k in range(42):
            rt.store.add_message(
                ChatMessage(
                    id=None,
                    speaker="user" if k % 2 == 0 else "self",
                    text=f"聊点明天课表安排第{k}句",
                    at=t0 - timedelta(minutes=4) + timedelta(seconds=k * 4),
                )
            )
        rt.mind._build_native_chat_history(now_cst=t0, is_inbound=True)
        p_scrolled = await rt.mind._build_sensory_prompt(
            now_cst=t0,
            wakeup_kind="inbound_qq",
            world_block="",
            qq_feed_block="",
            query_hint="突然想起毕业开半夜不睡书店咖啡馆那事",
        )
        assert "[我们之间的老梗/默契]" in p_scrolled and "半夜不睡书店咖啡馆" in p_scrolled

        # 4) _apply_notebook_update add_idioculture & consolidation removal supersede episodic_memories
        await rt.mind._apply_notebook_update(
            MindAction(notebook_update={"add_idioculture": "每次下雨就点全麦吐司当夜宵暗号"}),
            now_cst=t0 + timedelta(minutes=1),
            wakeup_kind="inbound_qq",
        )
        assert any("全麦吐司" in m.text for m in rt.store.all_active_memories_by_kind(("idioculture",), limit=20))

        # Consolidation drops "半夜不睡书店咖啡馆" -> superseded in episodic_memories!
        class _ConsolIdioLLM(_StubPlainLLM):
            async def complete_json(self, **kwargs: Any) -> tuple[dict[str, Any], CallTelemetry]:
                return {
                    "idioculture": ["每次下雨就点全麦吐司当夜宵暗号"],
                }, CallTelemetry(
                    recorded_at=t0,
                    provider="test",
                    model="test",
                    purpose=str(kwargs.get("purpose") or ""),
                    latency_ms=1,
                    prompt_tokens=10,
                    cache_hit_tokens=0,
                    completion_tokens=10,
                    cost_cny=0.0,
                )

        rt.mind.bookkeeper_llm = _ConsolIdioLLM()  # type: ignore[assignment]
        assert await rt.mind.consolidate_long_term_memory(now=t0 + timedelta(days=1), force=True) is True
        active_idio_after = [m.text for m in rt.store.all_active_memories_by_kind(("idioculture",), limit=20)]
        assert active_idio_after == ["每次下雨就点全麦吐司当夜宵暗号"]
    finally:
        await rt.aclose()
