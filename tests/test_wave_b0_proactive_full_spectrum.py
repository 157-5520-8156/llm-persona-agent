"""Unit tests for Wave B0: Proactive Full-Spectrum C1-C10 Engine.

Covers:
1. 6-way orthogonal latent impulse sampling prompt & draw_weighted_latent_impulse cap (<= 8)
2. Read-only extractors in _compact_sampling_context:
   - npc_recent_drama (strict protagonist participation/exposure & anti-secret-leak)
   - fresh_world_tidbits (source-agnostic across books/film/culture/RSS/Bilibili + backward-compat fresh_browsed_tidbit)
   - private_afterglow (active strong affect, unresolved private impressions, self-expression aftermath)
   - special_date_cues (calendar / present_moment / advisories / biographical_context / memory_understandings)
   - Graceful empty/malformed handling & compact token budget
3. N17 pragmatic unshackling sync in structured_role.py proactive_contact system prompt
4. Hot-Leaf / Cold-Writer temperature baselines & audit_slim4_context_health 0-violation check
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from companion_daemon.world_v2.character_interior.contracts import _InteriorCapabilityManifest
from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
    enforce_single_place_slim4_hygiene,
)
from companion_daemon.world_v2.character_interior.latent_impulse_sampling import (
    _build_latent_impulse_task_prompt,
    _compact_sampling_context,
    _extract_fresh_world_tidbits,
    _extract_npc_recent_drama,
    _extract_private_afterglow,
    _extract_special_date_cues,
    draw_weighted_latent_impulse,
    sample_latent_impulse_spotlight,
)
from companion_daemon.world_v2.character_interior.living_frame import configured_living_frame
from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
)
from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame
from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES

SHANGHAI = ZoneInfo("Asia/Shanghai")


def test_proactive_six_way_orthogonal_prompt_covers_c1_to_c10_and_grounding() -> None:
    prompt = _build_latent_impulse_task_prompt("proactive_contact")

    # Anti-four-dilemma invariant: NO rigid numbered 6-slot fill-in-the-blank menu
    for forbidden_slot in ("①", "②", "③", "④", "⑤", "⑥"):
        assert forbidden_slot not in prompt
    assert "自由写出 2 到 5 个彼此角度明显不同、不换皮重复的自然念头" in prompt
    assert "切忌为了凑数硬编弱念头" in prompt
    assert "把沉默也作为一个真实选项标上对应权重" in prompt

    # All C1-C10 hooks and new context fields referenced cleanly
    for required_token in (
        "shareable_visual_moments",
        "fresh_world_tidbits",
        "fresh_browsed_tidbit",
        "scheduled_come_back",
        "recallable_own_messages",
        "npc_recent_drama",
        "prospective_cues",
        "counterpart_recent_facts",
        "counterpart_and_shared_understandings",
        "special_date_cues",
        "personal_taste_and_dilemmas",
        "private_afterglow",
        "无真实对方线索绝不硬凑尬问",
        "白日梦畅想不算既定承诺",
        "留白露半句心事",
        "也不必在结尾强行拐回关系敲打或说教",
        "沉默",
    ):
        assert required_token in prompt, f"missing expected token: {required_token}"

    # Strict grounding + pure hypothetical / idle chatter exemption
    assert "绝不无中生有虚构上下文之外的新物品、新场景或新经历" in prompt
    assert "纯假设脑洞与无目的轻闲扯不构成虚构世界事实" in prompt
    assert "「" not in prompt and "」" not in prompt

    # private_impression_reflection prompt is now liberated whole-life idle mind-wandering (DMN)
    refl_prompt = _build_latent_impulse_task_prompt("private_impression_reflection")
    assert "2 到 4 个" in refl_prompt
    assert "自己的生活和心绪为主" in refl_prompt
    for forbidden_slot in ("①", "②", "③", "④", "⑤", "⑥", "「", "」", "比如", "例如", "譬如"):
        assert forbidden_slot not in refl_prompt


def test_draw_weighted_latent_impulse_supports_six_to_eight_candidates_deterministically() -> None:
    six_cands = [
        {"id": "c1", "weight": 0.24, "impulse": "顺手把刚拍到的银杏叶发给他"},
        {"id": "c2", "weight": 0.18, "impulse": "先抛半句周祺那件离谱事吊他胃口"},
        {"id": "c3", "weight": 0.16, "impulse": "顺口问他今天下午答辩顺不顺利"},
        {"id": "c4", "weight": 0.15, "impulse": "社团征文投散文还是短篇拿不准想问他"},
        {"id": "c5", "weight": 0.14, "impulse": "刚看那篇华语文艺片影评有点不服想听他怎么看"},
        {"id": "c6", "weight": 0.13, "impulse": "这会儿挺累的先不发消息了自己歇着"},
    ]

    d1 = draw_weighted_latent_impulse(
        six_cands,
        world_id="world:b0",
        snapshot_id="snap:b0",
        trigger_ref="trig:b0:det",
        purpose="proactive_contact",
    )
    d2 = draw_weighted_latent_impulse(
        six_cands,
        world_id="world:b0",
        snapshot_id="snap:b0",
        trigger_ref="trig:b0:det",
        purpose="proactive_contact",
    )
    assert d1 is not None and d1 == d2
    assert d1["candidate_count"] == 6

    # Across 80 deterministic triggers, ALL 6 candidates (including c5 & c6) are reachable
    drawn_ids = {
        draw_weighted_latent_impulse(
            six_cands,
            world_id="world:b0",
            snapshot_id="snap:b0",
            trigger_ref=f"trig:b0:{i}",
            purpose="proactive_contact",
        )["selected_id"]
        for i in range(80)
    }
    assert drawn_ids == {"c1", "c2", "c3", "c4", "c5", "c6"}

    # Supports up to 8 candidates cleanly and caps 10 -> 8
    ten_cands = [
        {"id": f"c{i}", "weight": 0.1, "impulse": f"此刻浮现的第{i}种真实念头互不相同"}
        for i in range(1, 11)
    ]
    drawn_10 = draw_weighted_latent_impulse(
        ten_cands,
        world_id="world:b0",
        snapshot_id="snap:b0",
        trigger_ref="trig:b0:cap",
        purpose="proactive_contact",
    )
    assert drawn_10 is not None
    assert drawn_10["candidate_count"] == 8

    # Fewer than 2 valid candidates still returns None
    assert (
        draw_weighted_latent_impulse(
            [{"id": "c1", "weight": 1.0, "impulse": "只有一条有效潜念"}],
            world_id="world:b0",
            snapshot_id="snap:b0",
            trigger_ref="trig:b0:one",
            purpose="proactive_contact",
        )
        is None
    )


def test_extract_npc_recent_drama_enforces_protagonist_exposure_and_zero_secret_leaks() -> None:
    mats = {
        "social_drama_hooks": [
            {
                "npc_ref": "npc:lin-xia",
                "npc_name": "林夏",
                "hook": "林夏跟异地男友冷战三天了，刚才在群里甩了句“算了懒得解释”",
                "protagonist_exposed": True,
                "status": "open",
            },
            {
                "npc_ref": "npc:xu-qiao",
                "npc_name": "许桥",
                "hook": "许桥背着大家偷偷办休学",
                "visibility": "npc_private",
                "status": "open",
            },
            {
                "npc_ref": "npc:ye-nan",
                "npc_name": "叶楠",
                "hook": "已经翻篇的旧事不该出现",
                "protagonist_exposed": True,
                "status": "resolved",
            },
        ],
        "world_occurrences": [
            {
                "occurrence_id": "occ:shared-1",
                "participant_refs": ["agent:companion", "npc:zhou-qi"],
                "summary": "周祺下午在咖啡店悄悄说她打算辞掉系里助教，还没正式递申请",
                "status": "settled",
            },
            {
                "occurrence_id": "occ:offscreen-npc-only",
                "participant_refs": ["npc:zhou-qi", "npc:lin-xia"],
                "summary": "绝不可泄漏的幕后私聊：周祺暗地里吐槽主角太较真",
                "status": "settled",
            },
            {
                "occurrence_id": "occ:withheld",
                "participant_refs": ["agent:companion", "npc:zhou-qi"],
                "privacy_class": "withhold",
                "summary": "绝不可泄漏的保密事件",
                "status": "settled",
            },
        ],
        "npcs": [
            {
                "npc_id": "zhou-qi",
                "name": "周祺",
                "status": "active",
                "subjective_state": "绝不可泄漏的NPC内心秘密嫉妒情绪",
                "private_goal": "绝不可泄漏的NPC私下抢名额计划",
                "observable_updates": [
                    {
                        "summary": "朋友圈发了张打包行李箱照片说临时要出趟远门",
                        "protagonist_exposed": True,
                        "status": "open",
                    },
                    {
                        "summary": "绝不可泄漏的躲在楼梯间哭没人看见",
                        "protagonist_exposed": False,
                        "status": "open",
                    },
                ],
            }
        ],
        "recent_experiences": [
            {
                "participant_refs": ["npc:su-ting", "npc:qiao-ning"],
                "summary": "绝不可泄漏的非主角参与经历",
            },
            {
                "participant_refs": ["agent:companion", "npc:su-ting"],
                "npc_name": "苏汀",
                "summary": "苏汀排练到一半突然接到出版社约稿电话整个人乐疯了",
            },
        ],
    }

    drama = _extract_npc_recent_drama(
        full_materials=mats,
        actor_ref="agent:companion",
        limit=3,
    )
    assert isinstance(drama, list) and len(drama) == 3
    joined = " ".join(drama)
    assert "林夏" in joined and "冷战三天" in joined
    assert "周祺" in joined and ("辞掉系里助教" in joined or "打包行李箱" in joined)
    assert "苏汀" in joined and "出版社约稿" in joined

    # Strict anti-leak assertions
    for forbidden in (
        "绝不可泄漏",
        "休学",
        "已经翻篇的旧事",
        "吐槽主角",
        "保密事件",
        "内心秘密",
        "抢名额",
        "楼梯间哭",
        "非主角参与经历",
    ):
        assert forbidden not in joined


def test_extract_fresh_world_tidbits_generalizes_across_sources_and_skips_mentioned_or_withheld() -> None:
    mats = {
        "perception": [
            # Bilibili item already mentioned by companion -> MUST SKIP
            {
                "influence_id": "life-influence:external-perception:bili-old",
                "source_id": "bilibili_popular",
                "headline": "搞笑倒放挑战合集",
                "subjective_summary": "第四个奇行种跑法笑死人",
            },
            # Inbound QQ image attachment -> MUST SKIP (not external world perception)
            {
                "attachment_ref": "att:qq:123",
                "kind": "image_observation",
                "summary": "对方刚发来的晚饭照片",
            },
            # Fresh unmentioned Bilibili item -> KEEP
            {
                "influence_id": "life-influence:external-perception:bili-new",
                "source_id": "bilibili_popular",
                "headline": "复原宋代点茶全流程",
                "subjective_summary": "打出来的茶沫能挂杯十几分钟",
                "may_quote": True,
                "licensed_summary": "高赞神评：路人甲：古人喝个茶臂力得练成麒麟臂(赞4210)",
                "observed_at": "2026-11-23T18:00:00+08:00",
            },
            # Withheld perception -> MUST SKIP
            {
                "influence_id": "life-influence:external-perception:secret",
                "source_id": "rss_culture",
                "privacy_class": "withhold",
                "headline": "保密资讯不应出现",
                "summary": "不应泄漏的外部条目",
            },
        ],
        "external_perceptions": [
            # Book review -> KEEP
            {
                "perception_id": "ext:book:1",
                "source_id": "douban_books",
                "category": "book",
                "headline": "重读《额尔古纳河右岸》",
                "subjective_summary": "写部落衰落克制得像下雪，一点不强行煽情",
                "observed_at": "2026-11-23T17:30:00+08:00",
            },
            # Film/culture essay via nested ExternalPerceptionSelection snapshot shape -> KEEP
            {
                "perception_id": "ext:film:1",
                "subjective_summary": "评论区吵翻了，一派说华语文艺片逃避现实，一派说是在找精神锚点",
                "snapshot": {
                    "snapshot_ref": "snap:film:1",
                    "source_id": "rss_cinema_weekly",
                    "headline": "今年华语文艺片为什么集体怀旧",
                    "licensed_summary": "影评讨论节选",
                    "may_expose_to_character_model": True,
                    "observed_at": "2026-11-23T17:00:00+08:00",
                },
            },
            # Blocked by may_expose_to_character_model=False -> MUST SKIP
            {
                "perception_id": "ext:blocked:1",
                "subjective_summary": "不可暴露给模型的条目",
                "snapshot": {
                    "source_id": "rss_news",
                    "headline": "不该暴露的新闻",
                    "may_expose_to_character_model": False,
                },
            },
            # Already shared in chat -> MUST SKIP
            {
                "perception_id": "ext:shared:1",
                "source_id": "rss_culture",
                "shared_in_chat": True,
                "headline": "已经聊过的城市漫步文章",
                "summary": "此前在聊天里说过了",
            },
            # English title already mentioned in companion texts -> MUST SKIP
            {
                "perception_id": "ext:en-old:1",
                "source_id": "rss_cinema_weekly",
                "headline": "Dune Part Two visual essay",
                "summary": "Cinematography breakdown",
            },
        ],
    }
    comp_texts = [
        "哈哈我刚刷到那个搞笑倒放挑战，第四个奇行种跑法笑死人了",
        "刚看了个 Dune Part Two visual essay 讲摄影构图",
    ]

    tidbits = _extract_fresh_world_tidbits(
        full_materials=mats,
        companion_texts=comp_texts,
        limit=3,
    )
    assert isinstance(tidbits, list) and len(tidbits) == 3
    joined = " ".join(tidbits)
    # Diverse sources surfaced (Bilibili + Book + Film)
    assert "宋代点茶" in joined
    assert "额尔古纳河右岸" in joined
    assert "华语文艺片" in joined
    assert any(t.startswith("[书评/读书]") for t in tidbits)
    assert any(t.startswith("[影视]") for t in tidbits)
    assert any(t.startswith("[B站]") for t in tidbits)

    # Skipped items never leak
    for forbidden in (
        "奇行种跑法",
        "对方刚发来的晚饭照片",
        "保密资讯",
        "不该暴露的新闻",
        "已经聊过的城市漫步",
        "Dune Part Two",
    ):
        assert forbidden not in joined


def test_extract_private_afterglow_surfaces_strong_affect_impressions_and_aftermath() -> None:
    now_dt = datetime(2026, 11, 23, 21, 0, tzinfo=SHANGHAI)
    mats = {
        "affect": [
            # Strong active negative/relational affect -> KEEP
            {
                "episode_id": "ep:active-strong",
                "status": "active",
                "summary": "昨晚他只敷衍回了个哦，心里一直有点硌应",
                "components": [
                    {"dimension": "resentment", "intensity_bp": 5400},
                    {"dimension": "loneliness", "intensity_bp": 3600},
                ],
            },
            # Weak baseline warmth -> SKIP
            {
                "episode_id": "ep:mild-warmth",
                "status": "active",
                "components": [{"dimension": "warmth", "intensity_bp": 1600}],
            },
            # Resolved strong episode -> SKIP
            {
                "episode_id": "ep:resolved",
                "status": "resolved",
                "components": [{"dimension": "anger", "intensity_bp": 7800}],
            },
        ],
        "private_impressions": [
            {
                "status": "active",
                "last_supported": "2026-11-23T20:10:00+08:00",
                "reflection_summary": "冷静下来想想他上次其实悄悄记住了我随口提过的旧书名，嘴硬归嘴硬人还挺细心",
            },
            {
                "status": "active",
                "privacy_class": "withhold",
                "reflection_summary": "保密私下印象绝不可出现",
            },
            {
                "status": "superseded",
                "reflection_summary": "已替代的旧印象绝不可出现",
            },
        ],
    }

    afterglow = _extract_private_afterglow(full_materials=mats, now_dt=now_dt, limit=2)
    assert isinstance(afterglow, list) and len(afterglow) == 2
    assert any("[情绪余波]" in item and "郁结/闷气(5400bp)" in item for item in afterglow)
    assert any("[私下心事]" in item and "悄悄记住了我随口提过的旧书名" in item for item in afterglow)
    joined = " ".join(afterglow)
    assert "1600bp" not in joined
    assert "7800bp" not in joined
    assert "保密私下印象" not in joined
    assert "已替代的旧印象" not in joined

    # Also verify self_expression_aftermath_observation surfaces cleanly
    mats_aftermath = {
        **mats,
        "self_expression_aftermath_observation": {
            "delivered_text": "算了你忙吧我自己处理就行",
            "recall_window_open": True,
        },
    }
    afterglow_with_am = _extract_private_afterglow(
        full_materials=mats_aftermath, now_dt=now_dt, limit=2
    )
    assert len(afterglow_with_am) == 2
    assert any("[刚发消息余波]" in item and "2分钟撤回窗仍在" in item for item in afterglow_with_am)


def test_extract_special_date_cues_hooks_into_calendar_present_moment_advisories_and_bio() -> None:
    now_d = datetime(2026, 11, 23, 19, 0, tzinfo=SHANGHAI).date()
    mats = {
        "calendar": {
            "special_dates": [
                {"label": "和Geoff认识满半年纪念日", "days_until": 0},
                {"label": "半年后太远的活动不该出现", "days_until": 180},
                {"label": "保密纪念日不该出现", "days_until": 0, "privacy_class": "withhold"},
            ],
            "events": [
                {"kind": "routine_class", "label": "普通周例会不该出现"},
            ],
        },
        "present_moment": {
            "special_date_cues": ["后天是外婆阴历生日"],
        },
        "advisories": [
            {
                "value": {
                    "kind": "special_date_milestone",
                    "candidates": [{"value": "去年今天第一次聊到凌晨两点"}],
                }
            }
        ],
    }

    cues = _extract_special_date_cues(full_materials=mats, now_local_date=now_d, limit=2)
    assert isinstance(cues, list) and len(cues) == 2
    joined = " ".join(cues)
    assert "认识满半年纪念日" in joined and "今天" in joined
    assert "外婆阴历生日" in joined
    assert "太远的活动" not in joined
    assert "保密纪念日" not in joined
    assert "普通周例会" not in joined

    # Advisory-only path works too (Wave B3 advisory hook)
    adv_only = _extract_special_date_cues(
        full_materials={"advisories": mats["advisories"]},
        now_local_date=now_d,
        limit=2,
    )
    assert len(adv_only) == 1 and "第一次聊到凌晨两点" in adv_only[0]


@pytest.mark.asyncio
async def test_compact_sampling_context_full_spectrum_end_to_end_and_graceful_empty() -> None:
    # 1. Empty / malformed materials -> zero crashes, optional keys omitted
    empty_ctx = _compact_sampling_context(
        purpose="proactive_contact",
        full_materials={
            "world_occurrences": "malformed",
            "npcs": None,
            "perception": 123,
            "external_perceptions": [None, "bad"],
            "affect": "bad",
            "private_impressions": None,
            "calendar": 42,
            "present_moment": "bad",
            "advisories": [123],
        },
        inner_continuity_narrative="",
        core_life_atlas={},
        logical_time_iso="2026-11-23T19:00:00+08:00",
        actor_ref="agent:companion",
    )
    for key in (
        "npc_recent_drama",
        "fresh_world_tidbits",
        "fresh_browsed_tidbit",
        "private_afterglow",
        "special_date_cues",
    ):
        assert key not in empty_ctx

    # 2. Full-spectrum populated materials -> all 4 new keys + backward compat fresh_browsed_tidbit + compact size
    full_mats = {
        "relationship": [{"subject_ref": "user:geoff", "stage": "close_friend"}],
        "recent_dialogue": [
            {"speaker": "counterpart", "occurred_at": "2026-11-23T11:00:00+08:00", "text": "明天早上复查膝盖"},
            {"speaker": "companion", "occurred_at": "2026-11-23T11:05:00+08:00", "text": "早点睡别熬夜"},
        ],
        "social_drama_hooks": [
            {
                "npc_name": "林夏",
                "hook": "林夏和室友因为猫毛过敏在宿舍冷战两天了",
                "protagonist_exposed": True,
                "status": "open",
            }
        ],
        "perception": [
            {
                "influence_id": "life-influence:external-perception:bili-1",
                "source_id": "bilibili_popular",
                "headline": "宋代点茶实拍",
                "subjective_summary": "泡沫细腻得像拿铁拉花",
                "may_quote": True,
                "licensed_summary": "高赞神评：网友A：这手速单身二十年练不出来(赞1200)",
            }
        ],
        "external_perceptions": [
            {
                "source_id": "douban_books",
                "category": "book",
                "headline": "《冬牧场》读书笔记",
                "subjective_summary": "李娟写苦日子反而写得很亮堂",
            }
        ],
        "affect": [
            {
                "status": "active",
                "summary": "刚独自回寝室有点想念昨晚那阵热乎劲",
                "components": [{"dimension": "loneliness", "intensity_bp": 4100}],
            }
        ],
        "private_impressions": [
            {
                "status": "active",
                "reflection_summary": "他嘴上说随便，其实每次都记得避开我不爱吃的香菜",
            }
        ],
        "calendar": {
            "special_dates": [{"label": "第一次一起逛旧书展纪念日", "days_until": 1}],
        },
        "present_moment": {"photographable": True},
        "moments_i_can_share": {"items": [{"caption": "宿舍窗台晚霞烧成橘粉色"}]},
    }

    ctx = _compact_sampling_context(
        purpose="proactive_contact",
        full_materials=full_mats,
        inner_continuity_narrative="刚洗完澡坐在书桌前翻书。",
        core_life_atlas={"active_life_arcs_and_recent_clusters": ["[S01] 文学社秋刊校对"]},
        logical_time_iso="2026-11-23T20:30:00+08:00",
        actor_ref="agent:companion",
    )
    assert len(ctx["npc_recent_drama"]) == 1 and "林夏" in ctx["npc_recent_drama"][0]
    assert len(ctx["fresh_world_tidbits"]) == 2
    assert any("冬牧场" in t for t in ctx["fresh_world_tidbits"])
    assert any("宋代点茶" in t for t in ctx["fresh_world_tidbits"])
    assert "fresh_browsed_tidbit" in ctx and "宋代点茶" in ctx["fresh_browsed_tidbit"]
    assert len(ctx["private_afterglow"]) == 2
    assert len(ctx["special_date_cues"]) == 1 and "旧书展纪念日" in ctx["special_date_cues"][0]

    serialized = json.dumps(ctx, ensure_ascii=False, separators=(",", ":"))
    assert len(serialized) < 4_500
    assert "「" not in serialized and "」" not in serialized

    # Non-proactive purpose stays unaffected (doesn't attach proactive-only keys)
    refl_ctx = _compact_sampling_context(
        purpose="private_impression_reflection",
        full_materials=full_mats,
        inner_continuity_narrative="独处复盘。",
        core_life_atlas={},
        logical_time_iso="2026-11-23T20:30:00+08:00",
        actor_ref="agent:companion",
    )
    for key in ("npc_recent_drama", "fresh_world_tidbits", "private_afterglow", "special_date_cues"):
        assert key not in refl_ctx

    # 3. End-to-end sample_latent_impulse_spotlight returns 6-candidate draw
    class _SixWayStubModel:
        async def complete_json(self, messages, *, temperature: float = 1.0):
            return json.dumps(
                {
                    "candidates": [
                        {"id": "c1", "weight": 0.22, "impulse": "拍张窗台晚霞照片发给他看看"},
                        {"id": "c2", "weight": 0.18, "impulse": "先抛半句林夏宿舍猫毛冷战的瓜吊胃口"},
                        {"id": "c3", "weight": 0.16, "impulse": "顺口问他明天早上复查膝盖准备好了没"},
                        {"id": "c4", "weight": 0.15, "impulse": "这阵子校对有点累想随便吐槽两句"},
                        {"id": "c5", "weight": 0.15, "impulse": "看到《冬牧场》那句感慨想听他怎么看"},
                        {"id": "c6", "weight": 0.14, "impulse": "这会儿只想安静翻书先不发消息"},
                    ]
                },
                ensure_ascii=False,
            )

    snap = SimpleNamespace(
        world_id="world:b0:e2e",
        snapshot_id="snap:b0:e2e",
        actor_ref="agent:companion",
        logical_time=datetime(2026, 11, 23, 20, 30, tzinfo=SHANGHAI),
        model_view=lambda: {"materials": full_mats},
    )
    req = SimpleNamespace(
        purpose="proactive_contact",
        snapshot=snap,
        trigger_ref="trig:b0:e2e",
        subject_ref="agent:companion",
    )
    spotlight = await sample_latent_impulse_spotlight(
        model=_SixWayStubModel(),
        living_frame_json=json.dumps({"base_prompt": "你是沈知栀。"}, ensure_ascii=False),
        request=req,
        temperature=1.05,
    )
    assert spotlight is not None
    assert spotlight["candidate_count"] == 6
    assert spotlight["selected_id"] in {"c1", "c2", "c3", "c4", "c5", "c6"}


def test_proactive_contact_main_prompt_n17_sync_temperature_and_slim4_health() -> None:
    class _DummyModel:
        model = "deepseek-chat"
        supports_required_tool_choice = True

        async def complete(self, *args: object, **kwargs: object) -> str:
            return "{}"

    frame = CompanionIdentityFrame(
        companion_name="沈知栀",
        counterpart_name="Geoff",
        base_prompt="你是沈知栀。",
        speech_frame="说话轻巧平实。",
    )
    faculty = StructuredCharacterRoleFaculty(
        model=_DummyModel(),
        model_id="deepseek-chat",
        character_disposition=configured_living_frame(frame),
        reference_wire=True,
        temperature=1.05,
    )

    # Hot-Leaf / Cold-Writer temperature baseline invariants preserved
    assert faculty._temperature_for_purpose("proactive_contact") == 1.05
    assert faculty._temperature_for_purpose("memory_consolidation") <= 0.75
    assert faculty._temperature_for_purpose("private_impression_reflection") <= 0.75

    cap_json = json.dumps(
        {
            "contract": "character-interior-proactive-capability.1",
            "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
            "source_opportunity": {"source_kind": "ambient_presence"},
            "target_ref": "user:primary",
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    cap = _InteriorCapabilityManifest(
        capability_ref="capability:proactive:b0",
        capability_kind="proactive_contact",
        payload_json=cap_json,
        payload_hash="sha256:" + hashlib.sha256(cap_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )
    snap = SimpleNamespace(
        snapshot_id="inner-life-snapshot:sha256:" + ("3" * 64),
        world_id="world:b0:prompt",
        actor_ref="agent:companion",
        logical_time=datetime(2026, 11, 23, 12, 0, tzinfo=timezone.utc),
        snapshot_compiler=SimpleNamespace(value="test-compiler.1"),
        life_source_origin=None,
        source_refs=("source:private_self",),
        materials={"stable_self": [{"source_ref": "source:private_self", "text": "上海女生"}]},
        model_view=lambda *, include_lifecycle_states=False: {
            "contract": "inner-life-snapshot.1",
            "availability": "available",
            "snapshot_id": "inner-life-snapshot:sha256:" + ("3" * 64),
            "world_id": "world:b0:prompt",
            "actor_ref": "agent:companion",
            "materials": {"stable_self": [{"source_ref": "source:private_self", "text": "上海女生"}]},
            "source_refs": ["source:private_self"],
            "source_inventory": [{"source_ref": "source:private_self", "scope": "stable_self"}],
        },
    )
    req = _InteriorRoleRequest.model_construct(
        inner_turn_id="turn:b0:1",
        phase="consider",
        subject_ref="subj:b0:1",
        trigger_ref="trig:b0:1",
        purpose="proactive_contact",
        context_note="b0 prompt check",
        subject_source_refs=("source:private_self",),
        capability_manifest=cap,
        snapshot=snap,
        source_reference_contract=None,
        recall_completed=False,
        recall_parent_author_lineage=None,
        recall_parent_usage_json=None,
        correction_ordinal=0,
        correction_failure_code=None,
        correction_failure_detail=None,
        correction_rejected_expression=None,
        correction_rejected_role_result=None,
    )
    contract = faculty._resolve_contract(req)
    messages = faculty._base_messages(req, contract=contract)
    sys_prompt = messages[0]["content"]

    # N17 pragmatic unshackling synced cleanly into proactive_contact authoring prompt
    for expected in (
        "主动发言不必非得有“正事”或“汇报日常”",
        "纯闲扯、抽象假设、逗趣玩笑",
        "先抛半句吊胃口的悬念钩子",
        "world_claims 写 [] 即可",
        "严禁凭空编造上下文里未发生过的私人经历",
        "不必在结尾硬拐回关系敲打或催睡说教",
        "允许留白、只露半句",
        "sole semantic author",
        "payload 里禁止 private_turn_state",
    ):
        assert expected in sys_prompt

    # Zero legacy corner brackets & zero banned bias tokens
    assert "「" not in sys_prompt and "」" not in sys_prompt
    for banned_bias in (
        "掉价",
        "上赶着",
        "吃醋",
        "欲擒故纵",
        "暧昧试探",
        "树洞顾问",
        "知心姐姐",
        "毒舌",
    ):
        assert banned_bias not in sys_prompt

    # Slim4 context health invariant check = 0 violations
    slim_packet = {
        "inner_life_snapshot": {
            "materials": {
                "memory_understandings": [
                    {"facet": "shared_wishlist", "summary": "放假想去逛外滩老胶片展"},
                    {"facet": "personal_taste", "summary": "偏爱克制留白的华语老电影"},
                ],
                "private_impressions": [
                    {"reflection_summary": "他平时嘴硬但其实默默记住过我提过的旧书名"},
                ],
            }
        },
        "context_window": {
            "core_life_atlas": {
                "active_life_arcs_and_recent_clusters": ["[S01] 文学社秋刊排版收尾"],
            }
        },
        "current_trigger_message": {
            "current_inner_moment": "此刻在宿舍书桌前翻书，外面风微凉。",
        },
    }
    cleaned = enforce_single_place_slim4_hygiene(slim_packet)
    health = audit_slim4_context_health(cleaned)
    assert health.violations == ()


def test_wave_b0_b1_b3_cross_branch_integration_seams() -> None:
    """Verify B0 proactive sampler seamlessly consumes B1 npc_drama_hooks advisories & B3 grounded dates."""
    materials = {
        "advisories": [
            {
                "kind": "npc_drama_hooks",
                "candidates": [
                    {
                        "candidate_ref": "npc-drama-hook:linwan",
                        "value": "室友林晚昨晚回宿舍后情绪有点怪，把实习拒信塞进抽屉没细说（持续中）",
                    }
                ],
            }
        ],
        "relevant_facts": [
            {
                "status": "active",
                "subject_ref": "user:geoff",
                "predicate_code": "profile.birthday",
                "value": "11-22",
                "source_excerpt": "我生日是11月22日",
            }
        ],
        "memory_understandings": [],
        "recent_dialogue": [],
        "relationship": [],
    }
    ctx = _compact_sampling_context(
        purpose="proactive_contact",
        full_materials=materials,
        inner_continuity_narrative="周六晚上在宿舍看书。",
        core_life_atlas={},
        logical_time_iso="2026-11-21T13:00:00+00:00",
        actor_ref="agent:companion",
    )
    assert any("林晚" in line for line in ctx.get("npc_recent_drama", []))
    assert any("生日" in line and "11-22" in line for line in ctx.get("special_date_cues", []))

