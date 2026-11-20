"""Unit tests for Living-Presence Wave 1 harness upgrades and Same-Prefix NL-First."""
from __future__ import annotations

from datetime import datetime, timezone
import json
from zoneinfo import ZoneInfo

import pytest

from companion_daemon.world_v2.character_interior.counterpart_rhythm_contrast import (
    measure_counterpart_rhythm_contrast,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    compact_slim4_inbound_wire,
)
from companion_daemon.world_v2.character_interior.inbound_context_window import (
    bounded_inbound_context,
)
from companion_daemon.world_v2.character_interior.nl_first_wire import (
    extract_nl_first_slim_envelope,
    parse_nl_first_response,
)
from companion_daemon.world_v2.plugins.campus_life.embodied_friction import (
    project_embodied_friction,
)
from companion_daemon.world_v2.plugins.perception_bilibili.walking_in import (
    _walking_in_recent_browsed_tidbit,
)
from companion_daemon.world_v2.qq_ingress_policy import (
    QQIngressFragment,
    QQIngressPolicyCatalog,
    _StoredFragment,
    _build_batch,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")


def test_counterpart_rhythm_contrast_silent_on_ordinary_turns_and_detects_real_shifts() -> None:
    now = datetime(2026, 11, 21, 15, 20, 0, tzinfo=SHANGHAI)
    ordinary_history = [
        {"speaker": "counterpart", "text": "在干嘛呢", "occurred_at": "2026-11-21T14:00:00+08:00"},
        {"speaker": "companion", "text": "躺着刷手机", "occurred_at": "2026-11-21T14:01:00+08:00"},
        {"speaker": "counterpart", "text": "中午吃了啥", "occurred_at": "2026-11-21T14:05:00+08:00"},
        {"speaker": "companion", "text": "食堂面条", "occurred_at": "2026-11-21T14:06:00+08:00"},
        {"speaker": "counterpart", "text": "我也刚吃完", "occurred_at": "2026-11-21T14:10:00+08:00"},
        {"speaker": "counterpart", "text": "今天好冷啊", "occurred_at": "2026-11-21T14:12:00+08:00"},
        {"speaker": "counterpart", "text": "哈哈确实", "occurred_at": "2026-11-21T14:15:00+08:00"},
        {"speaker": "counterpart", "text": "晚点去买奶茶", "occurred_at": "2026-11-21T14:20:00+08:00"},
        {"speaker": "companion", "text": "少喝点冰的", "occurred_at": "2026-11-21T14:21:00+08:00"},
    ]

    # 1. Ordinary short casual message -> completely silent (None)
    ordinary = measure_counterpart_rhythm_contrast(
        dialogue_rows=ordinary_history,
        current_trigger_message={"text": "知道啦喝热的"},
        logical_time=now,
    )
    assert ordinary.render() is None

    # 2. Sudden overly formal / heavily punctuated long wall of text -> objective register shift
    formal_wall = measure_counterpart_rhythm_contrast(
        dialogue_rows=ordinary_history,
        current_trigger_message={
            "text": "好的，非常感谢你的认真反馈。关于这个安排我完全理解你的考量，首先时间确实需要统筹规划，其次个人精力也应当放在首位。祝你周末愉快，有任何需要可以随时告诉我。"
        },
        logical_time=now,
    )
    rendered_formal = formal_formal = formal_wall.render()
    assert rendered_formal is not None
    assert "表达习惯反差" in rendered_formal
    assert "AI" not in rendered_formal  # strictly objective, never labels intent/AI

    # 3. Adjacent-turn enthusiastic multi-bubble burst -> sudden tiny 2-char reply
    burst_history = [
        *ordinary_history,
        {
            "speaker": "counterpart",
            "text": "后天晚上外滩有个胶片电影放映\n放重庆森林\n我抢到两张靠前的位置诶\n要不要一起去看看",
            "occurred_at": "2026-11-21T15:10:00+08:00",
        },
        {
            "speaker": "companion",
            "text": "我后天可能要忙社团的事不太确定",
            "occurred_at": "2026-11-21T15:12:00+08:00",
        },
    ]
    drop = measure_counterpart_rhythm_contrast(
        dialogue_rows=burst_history,
        current_trigger_message={"text": "好吧"},
        logical_time=now,
    )
    rendered_drop = drop.render()
    assert rendered_drop is not None
    assert "对话节奏落差" in rendered_drop
    assert "2字" in rendered_drop
    assert "失落" not in rendered_drop  # strictly objective, zero emotion label


def test_embodied_friction_covers_class_countdown_library_company_and_live_photos() -> None:
    # 1. Live class with exact minutes remaining + live shareable photo hint
    snap_class = project_embodied_friction(
        logical_time=datetime(2026, 11, 23, 8, 35, 0, tzinfo=SHANGHAI),
        world_planning=[
            {
                "world_planning": {
                    "upcoming": [
                        {
                            "title": "古代文论",
                            "status": "scheduled",
                            "starts_at": "2026-11-23T08:00:00+08:00",
                            "ends_at": "2026-11-23T09:40:00+08:00",
                        }
                    ]
                }
            }
        ],
        moments_i_can_share={
            "items": [
                {"caption": "教室窗台外面一只橘猫晒太阳", "photo_in_hand": True, "source_ref": "cand:1"},
                {"caption": "过期旧照", "photo_in_hand": False, "hold_reason": "expired"},
            ]
        },
    )
    assert snap_class.mode == "in_class"
    assert snap_class.voice_inconvenient is True
    assert snap_class.remaining_minutes == 65
    assert snap_class.ends_hhmm == "09:40"
    assert "09:40" in (snap_class.voice_friction_note or "")
    assert "65分钟" in (snap_class.occupied_clause or "")
    assert len(snap_class.shareable_photo_hints) == 1
    assert "橘猫" in snap_class.shareable_photo_hints[0]

    # 2. Library quiet study (generic non-class friction)
    snap_lib = project_embodied_friction(
        logical_time=datetime(2026, 11, 23, 14, 15, 0, tzinfo=SHANGHAI),
        current_activities=[
            {
                "activity_kind": "study.reading",
                "accepted_intention": "在图书馆四楼看书理笔记",
                "location_ref": "location:ecnu-campus-library",
            }
        ],
    )
    assert snap_lib.mode == "quiet_study"
    assert snap_lib.voice_inconvenient is True

    # 3. With roommates / friends
    snap_company = project_embodied_friction(
        logical_time=datetime(2026, 11, 23, 18, 20, 0, tzinfo=SHANGHAI),
        current_activities=[
            {
                "activity_kind": "social.dinner",
                "accepted_intention": "和室友在食堂吃晚饭",
                "participant_refs": ["npc:lin-wan"],
            }
        ],
    )
    assert snap_company.mode == "with_company"
    assert snap_company.voice_inconvenient is True


def test_qq_ingress_batch_and_palette_expose_per_bubble_ids_for_quote_reply() -> None:
    catalog = QQIngressPolicyCatalog()
    t0 = datetime(2026, 11, 21, 4, 30, 0, tzinfo=timezone.utc)
    f1 = _StoredFragment(
        fragment=QQIngressFragment(
            source_event_id="990001",
            recipient_id="geoff",
            observed_at=t0,
            content_shape="text",
            text="刚才买了根淀粉肠",
        ),
        received_at=t0,
        due_at=t0,
    )
    f2 = _StoredFragment(
        fragment=QQIngressFragment(
            source_event_id="990002",
            recipient_id="geoff",
            observed_at=t0,
            content_shape="text",
            text="老板烤得像米其林三星",
        ),
        received_at=t0,
        due_at=t0,
    )
    batch = _build_batch([f1, f2], catalog=catalog)
    assert batch.metadata["inbound_bubbles"] == ["刚才买了根淀粉肠", "老板烤得像米其林三星"]
    assert batch.metadata["inbound_bubble_ids"] == ["990001", "990002"]

    pkt = {
        "expression_capabilities": {
            "modalities": ["text", "reaction", "sticker"],
            "media_request_mode": "candidate_only",
            "reaction_options": [{"option_id": "haha", "label": "laugh"}],
            "sticker_options": [{"option_id": "meme:cat_smug", "label": "猫猫偷笑"}],
        },
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-21T04:30:00Z"},
            "materials": {
                "lived_moment": "当下环境：宿舍休息。",
                "moments_i_can_share": {
                    "items": [{"caption": "阳台晚霞", "photo_in_hand": True}]
                },
            },
        },
        "current_trigger_message": {
            "text": "刚才买了根淀粉肠\n老板烤得像米其林三星",
            "inbound_bubbles": ["刚才买了根淀粉肠", "老板烤得像米其林三星"],
            "inbound_bubble_ids": ["990001", "990002"],
        },
    }
    bounded = bounded_inbound_context(pkt)
    pal = bounded["current_trigger_message"]["qq_expressive_palette"]
    assert "[CQ:reply,id=<ID>]" in pal
    assert "990001:刚才买了根淀粉肠" in pal
    assert "990002:老板烤得像米其林三星" in pal
    assert "阳台晚霞" in pal


def test_cross_turn_kv_prefix_stays_byte_identical_when_sxx_aliases_shift() -> None:
    def _make_pkt(alias_offset: int) -> dict:
        exp_ref = "experience:" + "a" * 64
        fact_ref = "fact:" + "b" * 64
        return {
            "expression_hard_boundaries": {
                "source_ref_aliases": {
                    f"S{10 + alias_offset}": exp_ref,
                    f"S{11 + alias_offset}": fact_ref,
                }
            },
            "inner_life_snapshot": {
                "materials": {
                    "recent_self_experiences": [
                        {
                            "source_ref": exp_ref,
                            "settled_at": "2026-11-20T09:00:00+08:00",
                            "text": "早上去食堂吃了豆浆油条。",
                            "shared_in_chat": False,
                        }
                    ],
                    "relevant_facts": [
                        {
                            "source_ref": fact_ref,
                            "subject_ref": "user:geoff",
                            "occurred_age": "3个月前",
                            "source_excerpt": "在成都理工读软件工程",
                        }
                    ],
                    "photos_i_shared": [
                        {"source_ref": "delivery:1", "line": "拍了窗外晚霞"}
                    ],
                }
            },
            "current_trigger_message": {"text": "在干嘛"},
        }

    c1 = compact_slim4_inbound_wire(_make_pkt(0))
    c2 = compact_slim4_inbound_wire(_make_pkt(5))
    # Static materials prefix must be 100% identical even when Sxx alias numbers shift!
    assert json.dumps(c1["inner_life_snapshot"]["materials"], ensure_ascii=False) == json.dumps(
        c2["inner_life_snapshot"]["materials"], ensure_ascii=False
    )


def test_bilibili_walking_in_preserves_verbatim_subtitle_and_video_quotes() -> None:
    perc = [
        {
            "influence_id": "life-influence:external-perception:bili-quote-1",
            "headline": "情感博主金句合集",
            "subjective_summary": "满屏鸡汤腔听得脚趾抠地",
            "may_quote": True,
            "licensed_summary": (
                "B站热门视频：情感博主金句；"
                "字幕原文实读：真正的成熟不是学会喧嚣，而是在风霜里保留那份克制的温柔；"
                "视频画面与声音实看：博主端着咖啡对着镜头深情朗诵“这就是成年人的体面”；"
                "高赞神评：路人甲：哪有人平时这么说话的哈哈哈(赞4200)"
            ),
        }
    ]
    clause = _walking_in_recent_browsed_tidbit(perception=perc)
    assert clause is not None
    assert "原声字幕：真正的成熟不是学会喧嚣" in clause
    assert "视频原话：“这就是成年人的体面”" in clause
    assert "哪有人平时这么说话的哈哈哈" in clause


@pytest.mark.asyncio
async def test_same_prefix_nl_first_pass2_reuses_exact_pass1_prefix() -> None:
    pkt = {
        "expression_capabilities": {"modalities": ["text"], "max_beats": 8},
        "expression_hard_boundaries": {
            "source_ref_aliases": {"S01": "fact:1"},
            "world_claim_source_refs": {"counterpart_history": ["S01"]},
        },
        "context_window": {},
        "inner_life_snapshot": {"materials": {}},
    }
    raw_p1 = "【第一反应】\n好笑死了。\n【水下心思】\n顺手接一句。\n【QQ发出】\n哈哈你这哪学来的词"
    parsed = parse_nl_first_response(
        raw_p1, packet=pkt, recall_available=False, media_request_available=False
    )
    p1_messages = [
        {"role": "system", "content": "IDENTICAL_SYSTEM_PREFIX"},
        {"role": "user", "content": "IDENTICAL_28K_USER_PREFIX"},
    ]
    captured: list[list[dict[str, str]]] = []

    class _StubProvider:
        async def complete_json_with_usage(self, messages, *, temperature: float = 0.0):
            captured.append(messages)
            return json.dumps({"world_claims": [], "ungrounded_claims": []}), {
                "input_tokens": 28000,
                "output_tokens": 20,
                "total_tokens": 28020,
            }

    outer, usage = await extract_nl_first_slim_envelope(
        provider=_StubProvider(),
        parsed=parsed,
        packet=pkt,
        media_request_available=False,
        strict_entailment=True,
        same_prefix_messages=p1_messages,
        raw_pass1=raw_p1,
    )
    assert usage is not None
    assert len(captured) == 1
    assert captured[0][0] == p1_messages[0]
    assert captured[0][1] == p1_messages[1]
    assert captured[0][2] == {"role": "assistant", "content": raw_p1}
    assert "协议提取" in captured[0][3]["content"]
    inner = json.loads(json.loads(outer)["payload_json"])
    assert inner["messages"] == ["哈哈你这哪学来的词"]


def test_epistemic_mismatch_blocks_false_positive_paranoia_on_self_stories_and_quotes() -> None:
    def _pkt_with_unshared(user_text: str) -> dict:
        return {
            "inner_life_snapshot": {
                "cursor": {"logical_time": "2026-11-21T15:10:00+08:00"},
                "materials": {
                    "lived_moment": "下午在宿舍歇着。",
                    "recent_self_experiences": {
                        "items": [
                            {
                                "source_ref": "exp:unshared-1",
                                "shared_in_chat": False,
                                "text": "前天花八块钱的淀粉做手工胶片模型，顺路去快递驿站拿了箱子，心里还挺温柔的",
                            },
                            {
                                "source_ref": "exp:unshared-2",
                                "shared_in_chat": False,
                                "text": "学工办305勤工助学排班和社团换届撞车了",
                            },
                        ]
                    },
                    "recent_dialogue": {
                        "stable_turns": [
                            {
                                "speaker": "companion",
                                "text": "刚吃完午饭回宿舍",
                                "occurred_at": "2026-11-21T12:00:00+08:00",
                            }
                        ],
                        "volatile_last_turn": {
                            "speaker": "counterpart",
                            "text": user_text,
                            "occurred_at": "2026-11-21T15:10:00+08:00",
                            "continuity_reasons": ["current_turn"],
                        },
                    },
                },
            },
            "current_trigger_message": {"text": user_text},
        }

    # False-positive regression cases: MUST NOT trigger epistemic paranoia!
    for benign in (
        "刚才在楼下小卖部买了根八块钱的淀粉肠\n老板烤的时候一脸神圣得像在给米其林三星浇汁",
        "我刚咬了一口，感觉像是古装剧里流放宁古塔路上驿站里唯一一根热乎碳水",
        "对了后天晚上外滩那边有个免费胶片老电影露天放映\n放的是王家卫的重庆森林\n你要不要一起去看看",
        "诶我刚在b站刷到个情感博主视频，里面一本正经念稿说什么“真正的成熟，不是你学会了喧嚣，而是你在风霜里保留了那份克制的温柔”，给我看乐了",
    ):
        out = bounded_inbound_context(_pkt_with_unshared(benign))
        assert "epistemic_prior_knowledge_mismatch" not in out["current_trigger_message"], benign

    # True positive MUST still trigger cleanly (with Chinese quotes, no 「」)!
    real_probe = bounded_inbound_context(_pkt_with_unshared("听说你最近在学工办勤工助学排班挺忙的？"))
    notice = real_probe["current_trigger_message"].get("epistemic_prior_knowledge_mismatch", "")
    assert "信息差提醒：" in notice and "勤工助学" in notice
    assert "「" not in notice and "」" not in notice


def test_latent_impulse_sampling_surfaces_come_back_recallable_and_live_photos() -> None:
    from companion_daemon.world_v2.character_interior.latent_impulse_sampling import (
        _compact_sampling_context,
    )

    full_mats = {
        "recent_dialogue": [{"speaker": "companion", "text": "等下我下课再跟你讲", "occurred_at": "2026-11-23T15:18:00+08:00"}],
        "advisories": {
            "items": [
                {
                    "value": {
                        "kind": "revisit_intention",
                        "candidates": [
                            {"value": "She asked to return to: 下课后回来问他头晕好点没、晚饭点了啥; its wait has opened."}
                        ],
                    }
                }
            ]
        },
        "recallable_own_messages": [
            {"message_id": "msg:own:888", "text": "刚才打错字那句"}
        ],
        "moments_i_can_share": {
            "items": [
                {"what_happened": "过期旧照", "photo_in_hand": False, "hold_reason": "expired"},
                {"what_happened": "夕阳照进中文系教室窗台", "photo_in_hand": True},
            ]
        },
    }
    ctx = _compact_sampling_context(
        purpose="proactive_contact",
        full_materials=full_mats,
        inner_continuity_narrative="刚下完古代文论课。",
        core_life_atlas={},
        logical_time_iso="2026-11-23T15:35:00+08:00",
    )
    assert any("下课后回来问他" in s for s in ctx.get("scheduled_come_back", []))
    assert ctx["recallable_own_messages"][0]["message_id"] == "msg:own:888"
    moms = ctx["shareable_visual_moments"]["available_moments"]
    assert moms == ["夕阳照进中文系教室窗台"]


def test_direction5_life_arc_freshly_settled_and_old_shared_turns_the_page() -> None:
    from companion_daemon.world_v2.plugins.campus_life.walking_in import _walking_in_life_weight

    now = datetime(2026, 11, 23, 18, 0, 0, tzinfo=SHANGHAI)
    clauses = _walking_in_life_weight(
        biographical_context={
            "settled_biographical_coordinates": [
                {
                    "coordinate_ref": "coord:old-shared",
                    "summary": "十月初体测八百米终于跑完达标了",
                    "settled_at": "2026-10-10T10:00:00+08:00",
                    "shared_in_chat": True,
                },
                {
                    "coordinate_ref": "coord:fresh-settled",
                    "summary": "大三学年综测评优公示结果落定，拿到二等奖学金",
                    "settled_at": "2026-11-22T16:00:00+08:00",
                    "shared_in_chat": False,
                },
                {
                    "coordinate_ref": "coord:stale-closed",
                    "context_tags": ["essay:team_invite_closed"],
                    "summary": "合写组队邀请已关闭：范予安在今晚七点半单独提交，不再处于待确认状态",
                    "settled_at": "2026-10-27T20:30:00+08:00",
                    "shared_in_chat": False,
                },
                {
                    "coordinate_ref": "coord:older-ongoing",
                    "context_tags": ["club:duty_event_watch"],
                    "summary": "文学社盯场职责压在考试周前",
                    "settled_at": "2026-11-09T08:45:00+08:00",
                    "shared_in_chat": False,
                },
            ]
        },
        logical_time=now,
    )
    joined = " ".join(clauses)
    assert "[刚落定·11-22]" in joined
    assert "二等奖学金" in joined
    assert "体测八百米" not in joined
    assert "合写组队邀请已关闭" not in joined
    assert "[11-09]文学社盯场职责" in joined


def test_slim4_private_impressions_and_recallable_palette_stay_cache_stable() -> None:
    def _pkt(age_text: str) -> dict:
        return {
            "expression_capabilities": {
                "modalities": ["text", "reaction", "sticker"],
                "reaction_options": [{"option_id": "like", "label": "like"}],
                "sticker_options": [{"option_id": "meme:cat_smug", "label": "偷笑"}],
            },
            "inner_life_snapshot": {
                "cursor": {"logical_time": "2026-11-21T15:10:00+08:00"},
                "materials": {
                    "private_impressions": [
                        {
                            "recorded_at": "2026-11-21T04:00:00+08:00",
                            "recorded_age": age_text,
                            "reflection_summary": "把力气留给自己眼前的事",
                        }
                    ],
                    "relevant_facts": [
                        {
                            "subject_ref": "user:geoff",
                            "occurred_at": "2026-11-18T10:00:00+08:00",
                            "occurred_age": age_text,
                            "source_excerpt": "在成都理工读书",
                        }
                    ],
                    "recallable_own_messages": [
                        {"message_id": "998877", "text": "刚才那句"}
                    ],
                },
            },
            "current_trigger_message": {"text": "在干嘛"},
        }

    b1 = compact_slim4_inbound_wire(bounded_inbound_context(_pkt("8 小时前")))
    b2 = compact_slim4_inbound_wire(bounded_inbound_context(_pkt("11 小时前")))
    assert b1["inner_life_snapshot"]["materials"]["private_impressions"] == b2["inner_life_snapshot"]["materials"]["private_impressions"]
    assert b1["inner_life_snapshot"]["materials"]["relevant_facts"] == b2["inner_life_snapshot"]["materials"]["relevant_facts"]
    assert "998877" in b1["current_trigger_message"]["qq_expressive_palette"]

