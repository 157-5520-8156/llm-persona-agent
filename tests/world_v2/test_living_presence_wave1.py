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


def test_single_place_slim4_hygiene_and_context_health_auditor() -> None:
    from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
        audit_slim4_context_health,
        enforce_single_place_slim4_hygiene,
    )

    poisoned_summary = (
        "我跟他聊天口头总是互相抬杠，回一个好捏我非要按着他交代吃了啥，"
        "谁也不太认真但要有个准头这点我又较真。"
    )
    dirty_packet = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-21T16:22:00+08:00"},
            "materials": {
                "memory_understandings": [
                    {
                        "facet": "subjective_relationship",
                        "selected_at": "2026-11-20T19:42:00Z",
                        "summary": "他回不回我这几天没那么攥着了，先这样搁着吧。",
                    },
                    {
                        "facet": "subjective_relationship",
                        "selected_at": "2026-11-19T11:20:00Z",
                        "summary": "前十来天是我一个人在那儿等，等出委屈来，也骂过自己别倒贴。",
                    },
                    {
                        "facet": "relational_habit",
                        "selected_at": "2026-11-19T11:20:00Z",
                        "summary": poisoned_summary,
                    },
                ],
                "private_impressions": [
                    "最近把力气留给自己的事，不拿他的回话当尺子量一天过得好不好。",
                    "最近把力气留给自己的事，不拿他的回话当尺子量一天过得好不好了。",
                    "寄去成都的书他已经从驿站拿回去了，备注写着「别净吃青菜豆腐了」。",
                    "宿舍晚上挺安静，整理了一会儿笔记。",
                    "更早之前的一条旧反思，不应无限堆进前台窗口。",
                ],
            },
        },
        "context_window": {
            "core_life_atlas": {
                "shared_history_and_relationship_milestones": [
                    "[关系底色] 平时自然相处",
                    f"[共同经历与关系因果链] [S01] 聊过晚饭 ➔ 沉淀体会：{poisoned_summary} ➔ 当下定位：自然相处",
                    f"[长期体会:relational_habit] {poisoned_summary}",
                ],
                "active_life_arcs_and_recent_clusters": [
                    "[S02] 周六下午去旧书市场买了本诗集",
                ],
            },
            "inner_continuity_narrative": "重复第四层复读机：" + poisoned_summary,
        },
        "current_trigger_message": {
            "text": "下午好",
            "current_inner_moment": (
                "此刻时间：16:22（下午）；"
                "眼前环境余光：校内宿舍，11月21日周六（周末时段），下午天色晴朗；"
                "手边刚刷到的闲事：【单机游戏】村民装备演示（UP主：KQAQ）（画面反差好笑；网友原话：三发点射｜离谱）；"
                f"我们平时的相处默契：{poisoned_summary}；"
                "近期活法与心气：家里的账加上社团杂事一堆压着；"
                "脑海顺带闪过的旧事：大二那年修过一个白色机械计时器" + "细节" * 400
            ),
            "live_chat_window": [
                "他（1 天前）：昨天吃饭了吗",
                "我（1 天前）：吃了食堂面条",
                "我（1 天前）：顺便买了杯热美式",
                "我（1 天前）：外面风好大吹得头疼",
                "我（1 天前）：[一张照片：热美式]",
                "他（10 分钟前）：刚醒",
                "我（8 分钟前）：你居然睡到下午",
                "我（8 分钟前）：太爽了吧",
            ],
        },
    }

    before = audit_slim4_context_health(dirty_packet)
    assert before.max_self_prose_regions >= 3
    assert before.has_non_present_inner_moment_clauses is True
    assert before.inner_continuity_redundant is True
    assert before.legacy_corner_bracket_count == 2
    assert before.near_dup_reflection_pairs >= 1
    assert len(before.violations) >= 5

    cleaned = enforce_single_place_slim4_hygiene(dirty_packet)
    after = audit_slim4_context_health(cleaned)
    assert after.violations == (), f"unexpected hygiene violations: {after.violations}"
    assert after.max_self_prose_regions == 1
    assert after.legacy_corner_bracket_count == 0
    assert after.inner_continuity_redundant is False
    assert after.current_inner_moment_chars <= 520

    # Newest subjective_relationship kept, older duplicate dropped; private_impressions capped <= 3
    mus = cleaned["inner_life_snapshot"]["materials"]["memory_understandings"]
    subj_rel = [u for u in mus if u.get("facet") == "subjective_relationship"]
    assert len(subj_rel) == 1
    assert "没那么攥着了" in subj_rel[0]["summary"]
    assert len(cleaned["inner_life_snapshot"]["materials"]["private_impressions"]) <= 3

    # Bilibili clause with internal semicolon inside parentheses stays intact
    im = cleaned["current_trigger_message"]["current_inner_moment"]
    assert "网友原话：三发点射" in im
    assert "我们平时的相处默契：" not in im
    assert "脑海顺带闪过的旧事：" not in im

    # Older multi-bubble companion run folded to 1 line; media marker & newest turn verbatim
    lw = cleaned["current_trigger_message"]["live_chat_window"]
    assert "他（1 天前）：昨天吃饭了吗" in lw
    assert "我（1 天前）：[一张照片：热美式]" in lw
    assert "我（8 分钟前）：你居然睡到下午" in lw
    assert "我（8 分钟前）：太爽了吧" in lw
    older_comp_text = [ln for ln in lw if ln.startswith("我（1 天前）：") and "[一张" not in ln]
    assert len(older_comp_text) == 1
    assert " / " in older_comp_text[0]

    # Even a single stale >=2h/day-old multi-bubble companion run folds into 1 compact line
    from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
        fold_older_companion_multibubble_runs,
    )

    stale_only = [
        "他（1 天前）：好捏",
        "我（1 天前）：饭吃完了，你那个好捏还悬着",
        "我（1 天前）：今晚到底吃了什么",
        "我（1 天前）：早，今天写作课互评",
        "他（1 小时前）：在干嘛",
    ]
    folded_stale = fold_older_companion_multibubble_runs(stale_only, keep_recent_turns=1)
    assert len([ln for ln in folded_stale if ln.startswith("我（1 天前）：")]) == 1
    assert "他（1 天前）：好捏" in folded_stale
    assert "他（1 小时前）：在干嘛" in folded_stale


def test_writeprint_v2_micro_signal_contrast_and_zero_false_positives() -> None:
    now = datetime(2026, 11, 21, 16, 30, 0, tzinfo=SHANGHAI)
    casual_history = [
        {"speaker": "counterpart", "text": "刚下课好累啊", "occurred_at": "2026-11-21T11:00:00+08:00"},
        {"speaker": "companion", "text": "快去吃饭", "occurred_at": "2026-11-21T11:02:00+08:00"},
        {"speaker": "counterpart", "text": "食堂今天好挤呀", "occurred_at": "2026-11-21T12:00:00+08:00"},
        {"speaker": "counterpart", "text": "哈哈笑死我了", "occurred_at": "2026-11-21T12:15:00+08:00"},
        {"speaker": "counterpart", "text": "你在干嘛呢", "occurred_at": "2026-11-21T13:00:00+08:00"},
        {"speaker": "counterpart", "text": "买杯奶茶喝吧", "occurred_at": "2026-11-21T13:30:00+08:00"},
        {"speaker": "counterpart", "text": "成都今天阴天诶", "occurred_at": "2026-11-21T14:00:00+08:00"},
        {"speaker": "counterpart", "text": "晚点去逛逛哦", "occurred_at": "2026-11-21T14:30:00+08:00"},
        {"speaker": "counterpart", "text": "行嘛等下聊", "occurred_at": "2026-11-21T15:00:00+08:00"},
        {"speaker": "companion", "text": "好呀", "occurred_at": "2026-11-21T15:01:00+08:00"},
    ]

    # Controls: 0 false positives
    for ctrl in ("晚上吃啥", "刚下课好累啊", "哈哈笑死我了", "https://example.com/a.b"):
        res = measure_counterpart_rhythm_contrast(
            dialogue_rows=casual_history,
            current_trigger_message={"text": ctrl},
            logical_time=now,
        )
        assert res.render() is None, f"false positive on control {ctrl!r}: {res.render()}"

    # Subtle personal micro-shifts: period + dropped casual particles / rare ellipsis
    for subtle in ("嗯，我知道了。", "行吧，你先忙。", "好的。", "算了吧……"):
        res = measure_counterpart_rhythm_contrast(
            dialogue_rows=casual_history,
            current_trigger_message={"text": subtle},
            logical_time=now,
        )
        rendered = res.render()
        assert rendered is not None, f"missed subtle micro-shift {subtle!r}"
        assert "语气细节反差" in rendered
        assert "生气" not in rendered and "冷淡" not in rendered and "AI" not in rendered

    # Also verify bounded_inbound_context harvests verbatim counterpart quotes from
    # relevant_facts when recent_dialogue only holds 3 recent counterpart turns.
    short_rd_packet = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-21T16:35:00+08:00"},
            "materials": {
                "recent_dialogue": {
                    "stable_turns": [
                        {"speaker": "counterpart", "text": "刚睡醒，成都阴沉沉的"},
                        {"speaker": "companion", "text": "上海晴天"},
                        {"speaker": "counterpart", "text": "哈哈离大谱了呀"},
                        {"speaker": "companion", "text": "确实离谱"},
                        {"speaker": "counterpart", "text": "你在干嘛呢"},
                        {"speaker": "companion", "text": "躺着"},
                    ]
                },
                "relevant_facts": [
                    {"subject_ref": "user:geoff", "source_excerpt": "【对方本人自述】一觉睡到下午 嘻嘻 你们每周都有旧书市场吗"},
                    {"subject_ref": "user:geoff", "source_excerpt": "【对方本人自述】去呗去呗，我在成都的嘛"},
                    {"subject_ref": "user:geoff", "source_excerpt": "【对方本人自述】睡大觉多舒服 这会儿在健身呢"},
                    {"subject_ref": "user:geoff", "source_excerpt": "【对方本人自述】我在成都理工读软件工程，开学大四"},
                ],
            },
        },
        "current_trigger_message": {"text": "嗯，我知道了。"},
    }
    bounded_wp = bounded_inbound_context(short_rd_packet)
    assert "语气细节反差" in str(
        bounded_wp["current_trigger_message"].get("counterpart_rhythm_contrast") or ""
    )


def test_hot_leaf_cold_writer_temperature_domains() -> None:
    from companion_daemon.world_v2.character_interior.structured_role import (
        StructuredCharacterRoleFaculty,
    )

    class _StubModel:
        model = "deepseek-chat"
        provider = "deepseek"
        supports_required_tool_choice = False

        async def complete(self, *args, **kwargs):
            return "{}"

    role = StructuredCharacterRoleFaculty(
        model=_StubModel(),
        model_id="deepseek-chat",
        temperature=1.05,
    )
    assert role._temperature_for_purpose("proactive_contact") == 1.05
    assert role._temperature_for_purpose("outcome_selection") == 1.05
    for cold_purpose in (
        "memory_consolidation",
        "private_impression_reflection",
        "fact_memory_retention",
        "experience_memory_retention",
        "memory_withdrawal_review",
        "prehistory_memory_batch",
    ):
        assert role._temperature_for_purpose(cold_purpose) == 0.75


def test_stale_closed_biographical_coordinate_ttl_across_slim4_and_atlas() -> None:
    packet = {
        "expression_capabilities": {"modalities": ["text"]},
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-21T16:22:00+08:00"},
            "materials": {
                "biographical_context": [
                    {
                        "age": 20,
                        "academic_year": 3,
                        "season": "autumn",
                        "academic_phase": "term",
                        "logical_at": "2026-11-21T16:22:00+08:00",
                        "settled_biographical_coordinates": [
                            {
                                "coordinate_ref": "biography:invite-closed",
                                "summary": "合写组队邀请已关闭：范予安在今晚七点半单独提交了征文报名",
                                "context_tags": ["invite_closed"],
                                "settled_at": "2026-10-27T20:00:00+08:00",
                                "privacy_class": "personal",
                            },
                            {
                                "coordinate_ref": "biography:fresh-duty",
                                "summary": "本周六在文学社负责稿件汇总",
                                "context_tags": ["club_active"],
                                "settled_at": "2026-11-19T12:00:00+08:00",
                                "privacy_class": "personal",
                            },
                        ],
                    }
                ]
            },
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {
                "S01": "biography:invite-closed",
                "S02": "biography:fresh-duty",
            },
            "world_claim_source_refs": {"past_world": ["S01", "S02"]},
            "biographical_coordinate_authority": [
                {
                    "source_ref": "S01",
                    "field_path": "/settled_biographical_coordinates/biography:invite-closed",
                    "value": {
                        "coordinate_ref": "biography:invite-closed",
                        "summary": "合写组队邀请已关闭：范予安在今晚七点半单独提交了征文报名",
                        "context_tags": ["invite_closed"],
                        "settled_at": "2026-10-27T20:00:00+08:00",
                    },
                },
                {
                    "source_ref": "S02",
                    "field_path": "/settled_biographical_coordinates/biography:fresh-duty",
                    "value": {
                        "coordinate_ref": "biography:fresh-duty",
                        "summary": "本周六在文学社负责稿件汇总",
                        "context_tags": ["club_active"],
                        "settled_at": "2026-11-19T12:00:00+08:00",
                    },
                },
            ],
        },
        "current_trigger_message": {"text": "下午好"},
    }
    compacted = compact_slim4_inbound_wire(bounded_inbound_context(packet))
    bio_lines = compacted["inner_life_snapshot"]["materials"]["biographical_context"]
    bio_joined = " ".join(str(x) for x in bio_lines)
    assert "范予安" not in bio_joined
    assert "稿件汇总" in bio_joined
    arcs = compacted["context_window"]["core_life_atlas"]["active_life_arcs_and_recent_clusters"]
    assert not any("范予安" in a for a in arcs)
    assert any("稿件汇总" in a for a in arcs)
    # Wave 6 slim4 strips host-internal expression_hard_boundaries/biographical_coordinate_authority plumbing from LLM wire
    assert "expression_hard_boundaries" not in compacted


def test_unified_pre_impulse_shape_bandwidth_and_backward_compat() -> None:
    from companion_daemon.world_v2.character_interior.unified_pre_impulse import (
        _parse_unified_flashes,
        build_pass1_user_content,
        build_pass2_user_content,
    )

    flashes = _parse_unified_flashes(
        json.dumps(
            {
                "flashes": [
                    {"thought": "回一句刚吃完", "p": 0.5, "shape": "极短"},
                    {"thought": "顺口问他醒了没", "p": 0.3, "shape": "随口"},
                    {"thought": "忽略未知形状", "p": 0.2, "shape": "超长论文"},
                ]
            },
            ensure_ascii=False,
        )
    )
    assert len(flashes) == 3
    assert flashes[0].shape == "极短"
    assert flashes[1].shape == "随口"
    assert flashes[2].shape == ""

    # Backward compat without shape key
    legacy = _parse_unified_flashes(
        json.dumps({"flashes": [{"thought": "回一个问号", "p": 0.6}]}, ensure_ascii=False)
    )
    assert len(legacy) == 1 and legacy[0].shape == ""

    base = '{"pinned":"ok"}'
    p1 = build_pass1_user_content(base)
    p2 = build_pass2_user_content(base, "回一句刚吃完", shape="极短")
    assert p1.startswith(base[:-1] + ",")
    assert p2.startswith(base[:-1] + ",")
    assert "（篇幅感：极短）" in json.loads(p2)["momentary_flash"]


