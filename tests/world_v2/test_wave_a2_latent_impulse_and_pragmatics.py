"""Unit tests for Wave A2 (B02 + N01 + N02 + N17):
- Full-horizon read-only context projection in latent_impulse_sampling
- [0..3] day prospective cue projection (facts, dialogue, memory_understandings)
- Non-suppression of confiding/consulting & 4-way orthogonal proactive draw
- Read-only prospective cue surfacing in proactive_action ambient_presence/long_silence
- N17 cognitive & pragmatic unshackling invariants and size budget in inbound_prompt
"""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from companion_daemon.world_v2.character_interior.inbound_prompt import (
    _CONVERSATION_AUTHORITY,
    _CONVERSATION_FIELDS,
    conversation_atomic_slim_system_prompt,
)
from companion_daemon.world_v2.character_interior.latent_impulse_sampling import (
    _build_latent_impulse_task_prompt,
    _compact_sampling_context,
    _resolve_prospective_date_window,
    sample_latent_impulse_spotlight,
)
from companion_daemon.world_v2.proactive_action import (
    ProactiveOpportunity,
    _ADVISORY_VALUE_MAX,
    _proactive_advisory_value,
    _proactive_opportunity_context,
    _proactive_prospective_cue_clause,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def test_prospective_date_window_matches_zero_to_three_days_and_excludes_outside() -> None:
    now_d = date(2026, 11, 23)  # Monday

    # 0d: spoken 2 days ago about "后天" (= today)
    hit_today = _resolve_prospective_date_window("后天下午有个算法面试", date(2026, 11, 21), now_d)
    assert hit_today is not None
    assert hit_today[0] == 0
    assert "今日到点" in hit_today[1]

    # -1d follow-up: spoken 3 days ago about "后天" (= yesterday)
    hit_yest = _resolve_prospective_date_window("后天去复诊拔智齿", date(2026, 11, 20), now_d)
    assert hit_yest is not None
    assert hit_yest[0] == 1
    assert "昨日刚过" in hit_yest[1]

    # +1d upcoming: spoken today about "明天" (no awkward "0天前")
    hit_tmrw = _resolve_prospective_date_window("明早八点考驾照科目三", date(2026, 11, 23), now_d)
    assert hit_tmrw is not None
    assert hit_tmrw[0] == 2
    assert "明日将至" in hit_tmrw[1]
    assert "0天前" not in hit_tmrw[1]
    assert "他今天曾提过" in hit_tmrw[1]

    # -2d follow-up: spoken on Nov 18 about "21号答辩" (2 days before Nov 23)
    hit_m2 = _resolve_prospective_date_window("11月21号课程答辩", date(2026, 11, 18), now_d)
    assert hit_m2 is not None
    assert hit_m2[0] == 3
    assert "2天前刚过" in hit_m2[1]

    # +2d upcoming: spoken today about "后天去体检"
    hit_p2 = _resolve_prospective_date_window("后天早上空腹去医院体检", date(2026, 11, 23), now_d)
    assert hit_p2 is not None
    assert hit_p2[0] == 4
    assert "2天后将至" in hit_p2[1]

    # -3d follow-up: spoken Nov 18 about "周五面试" (Nov 20 = 3 days before Nov 23)
    hit_m3 = _resolve_prospective_date_window("周五下午去终面", date(2026, 11, 18), now_d)
    assert hit_m3 is not None
    assert hit_m3[0] == 5
    assert "3天前刚过" in hit_m3[1]

    # +3d upcoming: spoken today about "大后天交毕设开题"
    hit_p3 = _resolve_prospective_date_window("大后天交毕设开题报告", date(2026, 11, 23), now_d)
    assert hit_p3 is not None
    assert hit_p3[0] == 6
    assert "3天后将至" in hit_p3[1]

    # Outside [0..3]d window -> must NOT match
    assert _resolve_prospective_date_window("明天答辩", date(2026, 11, 18), now_d) is None  # -4d
    assert _resolve_prospective_date_window("11月27号交作业", date(2026, 11, 23), now_d) is None  # +4d
    assert _resolve_prospective_date_window("12月15号期末考", date(2026, 11, 20), now_d) is None  # +22d
    assert _resolve_prospective_date_window("昨天刚考完试累死了", date(2026, 11, 22), now_d) is None


def test_compact_sampling_context_extracts_full_horizon_with_privacy_and_caps() -> None:
    logical_iso = "2026-11-23T19:00:00+08:00"
    core_life_atlas = {
        "active_life_arcs_and_recent_clusters": ["[S01] 文学社秋刊排版进入尾声"],
        "counterpart_recent_claims_and_facts": [
            "[S10][2天前] 最近在成都准备秋招后端面试",
            "[S11][昨天] 晚上喜欢去楼下买淀粉肠",
        ],
    }
    full_materials = {
        "recent_dialogue": [
            # Earlier turn (>6 turns ago) with a 2-day follow-up prospective anchor!
            {
                "speaker": "counterpart",
                "occurred_at": "2026-11-19T21:00:00+08:00",
                "text": "顺便说下，周六要去考软考中级，有点紧张",
            },
            # Out-of-window turn (+18 days)
            {
                "speaker": "counterpart",
                "occurred_at": "2026-11-20T10:00:00+08:00",
                "text": "12月11号公司团建",
            },
            # Six filler turns so the Nov 19 turn is outside the last-6 recent_dialogue window
            *[{"speaker": "companion", "occurred_at": f"2026-11-22T1{i}:00:00+08:00", "text": f"日常句{i}"} for i in range(6)],
            {
                "speaker": "counterpart",
                "occurred_at": "2026-11-23T11:00:00+08:00",
                "text": "明天早上要去医院复查膝盖",
            },
        ],
        "relevant_facts": [
            # Duplicate of atlas claim -> should dedup
            {
                "subject_ref": "user:geoff",
                "status": "active",
                "occurred_at": "2026-11-21T12:00:00+08:00",
                "source_excerpt": "最近在成都准备秋招后端面试",
            },
            # Self & NPC & withheld facts -> MUST BE EXCLUDED from counterpart_recent_facts & prospective_cues
            {
                "subject_ref": "agent:companion",
                "status": "active",
                "occurred_at": "2026-11-22T09:00:00+08:00",
                "source_excerpt": "明天早八古代文论交论文",
            },
            {
                "subject_ref": "npc:lin-wan",
                "status": "active",
                "occurred_at": "2026-11-22T09:00:00+08:00",
                "source_excerpt": "室友明天去实习面试",
            },
            {
                "subject_ref": "user:geoff",
                "status": "active",
                "privacy_class": "withhold",
                "occurred_at": "2026-11-22T09:00:00+08:00",
                "source_excerpt": "保密私事明天去签合同",
            },
            # Genuine non-self counterpart facts (including today's due date anchor!)
            {
                "subject_ref": "user:geoff",
                "status": "active",
                "occurred_at": "2026-11-21T15:00:00+08:00",
                "occurred_age": "2天前",
                "source_excerpt": "后天要交开源项目PR评审",
            },
            {
                "subject_ref": "user:geoff",
                "status": "active",
                "occurred_at": "2026-11-22T18:00:00+08:00",
                "source_excerpt": "平时喝美式不加糖，喜欢听老港乐",
            },
            {
                "subject_ref": "user:geoff",
                "status": "active",
                "occurred_at": "2026-11-22T19:00:00+08:00",
                "source_excerpt": "养了一只爱拆家的银渐层",
            },
        ],
        "memory_understandings": [
            {
                "facet": "prospective_concern",
                "status": "active",
                "selected_at": "2026-11-21T20:00:00+08:00",
                "summary": "他这周一直在等那家后端offer的二面通知，挺上心的",
            },
            {
                "facet": "prospective_concern",
                "status": "active",
                "privacy_class": "withhold",
                "summary": "不该泄露的保密前瞻线索",
            },
            {
                "facet": "counterpart_portrait",
                "status": "active",
                "summary": "平时嘴上爱抖机灵，真遇正事其实挺靠谱细腻",
            },
            {
                "facet": "open_curiosity",
                "status": "active",
                "summary": "一直好奇他大学时期为什么从物理转去读软件工程",
            },
            {
                "facet": "shared_callback",
                "status": "active",
                "summary": "“米其林三星淀粉肠”是我们互相打趣的专属老梗",
            },
            {
                "facet": "shared_wishlist",
                "status": "active",
                "summary": "哪天等两边都放假，想一块儿去逛外滩老胶片展再吃夜宵",
            },
            {
                "facet": "relational_norms",
                "status": "active",
                "summary": "各自忙起来可以隔半天再回，不兴查岗催命",
            },
            {
                "facet": "personal_taste",
                "status": "active",
                "summary": "偏爱带点克制留白的江南老电影，很受不了强行煽情鸡汤",
            },
            {
                "facet": "personal_longing",
                "status": "active",
                "summary": "存够兼职稿费想淘一台成色好的二手胶片傻瓜机",
            },
            {
                "facet": "cherished_object",
                "status": "active",
                "summary": "书桌角那只掉漆的白色机械计时器从大二陪到现在",
            },
        ],
        "unresolved": [
            {
                "status": "open",
                "summary": "下月文学社征文到底投散文还是改写那篇短篇小说，一直拿不定主意",
            },
            {
                "status": "open",
                "privacy_class": "withhold",
                "summary": "保密心事不该出现",
            },
        ],
        "planned_activities": [
            {
                "status": "planned",
                "accepted_intention": "犹豫周六下午去旧书市场淘诗集还是留在宿舍补觉",
                "scheduled_window": {
                    "opens_at": "2026-11-24T14:00:00+08:00",
                    "closes_at": "2026-11-24T17:00:00+08:00",
                },
            },
            {
                "status": "completed",
                "accepted_intention": "已经做完的旧计划不该出现",
            },
        ],
        "world_planning": [
            {
                "world_planning": {
                    "upcoming": [
                        {
                            "title": "古代文论必修课",
                            "status": "scheduled",
                            "starts_at": "2026-11-24T08:00:00+08:00",
                            "ends_at": "2026-11-24T09:40:00+08:00",
                        },
                        {
                            "title": "校内胶片社招新体验场（去不去待定）",
                            "status": "optional",
                            "starts_at": "2026-11-25T15:00:00+08:00",
                            "ends_at": "2026-11-25T17:00:00+08:00",
                        },
                    ],
                }
            }
        ],
    }

    ctx = _compact_sampling_context(
        purpose="proactive_contact",
        full_materials=full_materials,
        inner_continuity_narrative="晚饭刚吃过，在宿舍翻书。",
        core_life_atlas=core_life_atlas,
        logical_time_iso=logical_iso,
        actor_ref="agent:companion",
    )

    # 1. counterpart_recent_facts: non-self, non-npc, non-withheld, deduped, <= 4
    cp_facts = ctx["counterpart_recent_facts"]
    assert isinstance(cp_facts, list) and 1 <= len(cp_facts) <= 4
    joined_facts = " ".join(cp_facts)
    assert "秋招后端面试" in joined_facts
    assert "淀粉肠" in joined_facts
    assert "古代文论" not in joined_facts
    assert "室友明天去实习" not in joined_facts
    assert "保密私事" not in joined_facts

    # 2. prospective_cues: <= 3, includes today's due fact + tomorrow's dialogue + active prospective_concern
    cues = ctx["prospective_cues"]
    assert isinstance(cues, list) and len(cues) == 3
    joined_cues = " ".join(cues)
    assert "今日到点" in joined_cues and "开源项目PR评审" in joined_cues
    assert "明日将至" in joined_cues and "复查膝盖" in joined_cues
    assert "二面通知" in joined_cues
    assert "保密前瞻" not in joined_cues
    assert "公司团建" not in joined_cues

    # 3. counterpart_and_shared_understandings: <= 4, diverse facets, epistemic tag on shared_wishlist!
    shared = ctx["counterpart_and_shared_understandings"]
    assert isinstance(shared, list) and len(shared) == 4
    wishlist_entries = [s for s in shared if "老胶片展" in s]
    assert len(wishlist_entries) == 1
    assert "非承诺白日梦" in wishlist_entries[0]
    assert any("专属老梗" in s for s in shared)
    assert any("物理转去读软件工程" in s for s in shared)

    # 4. personal_taste_and_dilemmas: <= 4, mixes taste + unresolved + pending choice, excludes mandatory scheduled class & withheld
    dilemmas = ctx["personal_taste_and_dilemmas"]
    assert isinstance(dilemmas, list) and len(dilemmas) == 4
    joined_dilemmas = " ".join(dilemmas)
    assert "江南老电影" in joined_dilemmas
    assert "散文还是改写" in joined_dilemmas
    assert "旧书市场淘诗集" in joined_dilemmas or "胶片社招新" in joined_dilemmas
    assert "古代文论必修课" not in joined_dilemmas
    assert "保密心事" not in joined_dilemmas
    assert "已经做完的旧计划" not in joined_dilemmas

    # Total JSON remains compact & well-bounded
    serialized = json.dumps(ctx, ensure_ascii=False, separators=(",", ":"))
    assert len(serialized) < 3_500


@pytest.mark.asyncio
async def test_proactive_latent_impulse_four_way_prompt_and_confiding_unsuppressed() -> None:
    prompt = _build_latent_impulse_task_prompt("proactive_contact")

    # Open anti-collapse prompt (no rigid numbered slot menu; covers full materials + silence)
    for forbidden_slot in ("①", "②", "③", "④", "⑤", "⑥"):
        assert forbidden_slot not in prompt
    assert "自由写出 2 到 5 个彼此角度明显不同" in prompt
    assert "prospective_cues" in prompt and "无真实对方线索绝不硬凑尬问" in prompt
    assert "personal_taste_and_dilemmas" in prompt and "沉默" in prompt

    # Old suppressing line replaced with subject clarity + explicit confiding/consulting openness
    assert "不要把该找老师/同学处理的事混成找他" not in prompt
    assert "不要把该找校内人办的事误当成对方是当事人" in prompt
    assert "吐槽倾诉" in prompt and "抛日常小纠结让他参谋" in prompt
    assert "「" not in prompt and "」" not in prompt

    # End-to-end sample_latent_impulse_spotlight wires new context & draws via p^0.75
    captured_messages: list[list[dict[str, str]]] = []

    class _StubModel:
        async def complete_json(self, messages, *, temperature: float = 1.0):
            captured_messages.append(messages)
            return json.dumps(
                {
                    "candidates": [
                        {"id": "c1", "weight": 0.30, "impulse": "先甩半句悬念跟他说今天食堂遇到件怪事"},
                        {"id": "c2", "weight": 0.25, "impulse": "想起他明天去复查膝盖，顺口问一句紧张不"},
                        {"id": "c3", "weight": 0.25, "impulse": "征文投散文还是短篇拿不准，想问问他怎么看"},
                        {"id": "c4", "weight": 0.20, "impulse": "这会儿挺累的，先不发消息了自己歇着"},
                    ]
                },
                ensure_ascii=False,
            )

    snap = SimpleNamespace(
        world_id="world:a2",
        snapshot_id="snap:a2",
        actor_ref="agent:companion",
        logical_time=datetime(2026, 11, 23, 19, 30, tzinfo=SHANGHAI),
        model_view=lambda: {
            "materials": {
                "relevant_facts": [
                    {
                        "subject_ref": "user:geoff",
                        "status": "active",
                        "occurred_at": "2026-11-23T11:00:00+08:00",
                        "source_excerpt": "明天早上要去医院复查膝盖",
                    }
                ],
                "memory_understandings": [
                    {
                        "facet": "shared_wishlist",
                        "status": "active",
                        "summary": "以后放假一起逛胶片展",
                    },
                    {
                        "facet": "personal_taste",
                        "status": "active",
                        "summary": "不喜欢强行煽情的鸡汤视频",
                    },
                ],
            }
        },
    )
    req = SimpleNamespace(
        purpose="proactive_contact",
        snapshot=snap,
        trigger_ref="trig:a2:1",
        subject_ref="agent:companion",
    )

    spotlight = await sample_latent_impulse_spotlight(
        model=_StubModel(),
        living_frame_json=json.dumps({"base_prompt": "你是沈知栀。"}, ensure_ascii=False),
        request=req,
        temperature=1.05,
    )
    assert spotlight is not None
    assert spotlight["contract"] == "latent-impulse-spotlight.1"
    assert len(captured_messages) == 1
    sys_msg, usr_msg = captured_messages[0]
    assert "吐槽倾诉" in sys_msg["content"]
    user_ctx = json.loads(usr_msg["content"])
    assert any("复查膝盖" in c for c in user_ctx.get("prospective_cues", []))
    assert any("非承诺白日梦" in s for s in user_ctx.get("counterpart_and_shared_understandings", []))
    assert any("鸡汤视频" in s for s in user_ctx.get("personal_taste_and_dilemmas", []))


def test_proactive_action_ambient_presence_surfaces_read_only_prospective_cues_within_budget() -> None:
    now = datetime(2026, 11, 23, 10, 0, tzinfo=SHANGHAI)
    opp_ambient = ProactiveOpportunity(
        source_kind="ambient_presence",
        source_id="ambient:test:1",
        source_event_ref="evt:clock:1",
        source_event_hash="a" * 64,
        source_world_revision=10,
        trace_id="trace:1",
        correlation_id="corr:1",
        created_at=now,
    )
    opp_silence = ProactiveOpportunity(
        source_kind="long_silence",
        source_id="silence:test:1",
        source_event_ref="evt:clock:1",
        source_event_hash="a" * 64,
        source_world_revision=10,
        trace_id="trace:1",
        correlation_id="corr:1",
        created_at=now,
    )
    dummy_event = SimpleNamespace(event_id="evt:clock:1", payload_hash="a" * 64, payload=lambda: {})

    # 1. No prospective cues -> preserves exact baseline ambient_presence text
    empty_proj = SimpleNamespace(
        logical_time=now,
        facts=(),
        memory_understandings=(),
        message_observations=(),
        committed_world_event_refs=(),
        expression_plan_manifests=(),
    )
    assert _proactive_prospective_cue_clause(empty_proj) == ""
    base_ctx = _proactive_opportunity_context(
        opportunity=opp_ambient, event=dummy_event, head=None, projection=empty_proj
    )
    assert base_ctx.startswith("A durable ambient-presence consideration is due.")

    # 2. Active [0..3]d counterpart fact + prospective_concern + withheld/out-of-window noise
    proj_with_cues = SimpleNamespace(
        logical_time=now,
        facts=(
            SimpleNamespace(
                updated_at=now - timedelta(days=2),
                committed_at=now - timedelta(days=2),
                values=SimpleNamespace(
                    status="active",
                    privacy_class="personal",
                    subject_ref="user:geoff",
                    predicate_code="schedule.commitment",
                    source_excerpt="后天下午去参加算法面试",
                ),
            ),
            SimpleNamespace(
                updated_at=now - timedelta(days=1),
                committed_at=now - timedelta(days=1),
                values=SimpleNamespace(
                    status="active",
                    privacy_class="withhold",
                    subject_ref="user:geoff",
                    predicate_code="schedule.commitment",
                    source_excerpt="明天去办保密私事",
                ),
            ),
            SimpleNamespace(
                updated_at=now - timedelta(days=1),
                committed_at=now - timedelta(days=1),
                values=SimpleNamespace(
                    status="active",
                    privacy_class="personal",
                    subject_ref="user:geoff",
                    predicate_code="schedule.commitment",
                    source_excerpt="12月20号去旅游",
                ),
            ),
        ),
        memory_understandings=(
            {
                "facet": "prospective_concern",
                "status": "active",
                "privacy_class": "private",
                "summary": "他还在等二面结果",
            },
        ),
        message_observations=(),
        committed_world_event_refs=(),
        expression_plan_manifests=(),
    )
    clause = _proactive_prospective_cue_clause(proj_with_cues)
    assert "Prospective cues (read-only, optional):" in clause
    assert "算法面试" in clause
    assert "二面结果" in clause
    assert "保密私事" not in clause
    assert "去旅游" not in clause

    # Must survive _proactive_advisory_value 256-char cap intact!
    amb_ctx = _proactive_opportunity_context(
        opportunity=opp_ambient, event=dummy_event, head=None, projection=proj_with_cues
    )
    amb_adv = _proactive_advisory_value(opportunity_context=amb_ctx, source_kind="ambient_presence")
    assert len(amb_adv) <= _ADVISORY_VALUE_MAX
    assert "算法面试" in amb_adv
    assert "Choose freely: now, later, or silent" in amb_adv

    sil_ctx = _proactive_opportunity_context(
        opportunity=opp_silence, event=dummy_event, head=None, projection=proj_with_cues
    )
    sil_adv = _proactive_advisory_value(opportunity_context=sil_ctx, source_kind="long_silence")
    assert len(sil_adv) <= _ADVISORY_VALUE_MAX
    assert "算法面试" in sil_adv


def test_inbound_prompt_n17_pragmatic_unshackling_invariants_and_size_budget() -> None:
    prompt = conversation_atomic_slim_system_prompt(
        identity_instruction="沈知栀角色身份。",
        recall_available=True,
        private_cognition_scope=True,
        media_request_available=True,
    )

    # 1. Fact-boundary exemption for pure hypotheticals, absurd riffing (#2), harmless immediate sensory
    assert "纯假设" in _CONVERSATION_AUTHORITY
    assert "抽象胡说接梗" in _CONVERSATION_AUTHORITY
    assert "无害当下感官" in _CONVERSATION_AUTHORITY
    assert "world_claims=[]" in _CONVERSATION_AUTHORITY

    # 2. Equal pragmatic freedom across real chat rhythms (#5/#6/#10/#14/#20/#23, B04/B13)
    assert "不必逐条全答" in _CONVERSATION_AUTHORITY
    assert "催睡起居" in _CONVERSATION_AUTHORITY
    assert "留白不倒光底牌" in _CONVERSATION_AUTHORITY
    assert "困了干脆收尾" in _CONVERSATION_AUTHORITY
    assert "悬念" in _CONVERSATION_FIELDS
    assert "5–8 条短气泡" in _CONVERSATION_FIELDS
    assert "都与完整回应同等自然" in _CONVERSATION_AUTHORITY

    # 3. Preserve ALL existing anti-bias & hygiene invariants (zero banned words / zero 「」)
    assert "「" not in prompt and "」" not in prompt
    for banned_bias in (
        "掉价",
        "上赶着",
        "吃醋",
        "欲擒故纵",
        "暧昧试探",
        "摒弃两种一阶失真",
        "树洞顾问",
        "知心姐姐",
        "顺嘴损一句",
        "毒舌",
        "顾虑到家人规矩、彼此体面",
        "半开玩笑岔开半拍或先话留半截",
        "或者按条语音过去",
        "先确认他怎么知道的",
        "每个 decision 的 photo 必填",
    ):
        assert banned_bias not in prompt

    # 4. Tight KV-cache-friendly size budget for authority + fields (+139 chars over 3840 baseline)
    assert len(_CONVERSATION_AUTHORITY) <= 1_550
    assert len(_CONVERSATION_FIELDS) <= 2_550
    assert len(_CONVERSATION_AUTHORITY) + len(_CONVERSATION_FIELDS) <= 4_050
