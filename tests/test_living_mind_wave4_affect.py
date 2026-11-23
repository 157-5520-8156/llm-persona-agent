from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
import os
import random

import pytest

from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    CURRENT_INNER_MOMENT_MAX_CHARS,
    _split_top_level_clauses,
    audit_slim4_context_health,
    clean_and_budget_current_inner_moment,
)
from companion_daemon.world_v2.character_interior.inbound_author import (
    _extract_arousal_level_from_snapshot,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    cache_ordered_background_material,
    cache_ordered_inbound_material,
    compact_slim4_inbound_wire,
    dialogue_tail_inbound_material,
)
from companion_daemon.world_v2.character_interior.inbound_context_window import (
    _clip_working_memory_gist,
    bounded_inbound_context,
)
from companion_daemon.world_v2.character_interior.unified_pre_impulse import (
    _PASS1_UNIFIED_FLASH_SUFFIX,
    UnifiedImpulseFlash,
    arousal_level_from_peak_bp,
    build_pass1_user_content,
    build_pass2_user_content,
    format_pass2_flash_cue,
    sample_tail_weighted_flash,
    sample_unified_pre_impulse,
)
from companion_daemon.world_v2.plugins.affect_relationship.walking_in import (
    _ALL_AFFECT_DIMS,
    CONTAINMENT_TENSION_CARRYOVER_CLAUSE,
    _walking_in_residue,
    compute_peak_arousal_bp,
    project_containment_tension_carryover,
)
from companion_daemon.world_v2.reference_wire import (
    expand_reference_view,
    prepare_reference_view,
)


ALL_14_EMOTIONS: tuple[str, ...] = (
    "joy",
    "warmth",
    "relief",
    "curiosity",
    "hurt",
    "anger",
    "sadness",
    "loneliness",
    "anxiety",
    "resentment",
    "guilt",
    "jealousy",
    "embarrassment",
    "boredom",
)


def _active_affect(dim: str, intensity_bp: int, *, opened_at: str | None = None, summary: str | None = None) -> list[dict[str, object]]:
    ep: dict[str, object] = {
        "episode_id": f"ep:{dim}:{intensity_bp}",
        "status": "active",
        "components": [
            {
                "component_id": f"comp:{dim}",
                "dimension": dim,
                "intensity_bp": intensity_bp,
            }
        ],
    }
    if opened_at is not None:
        ep["opened_at"] = opened_at
    if summary is not None:
        ep["summary"] = summary
    return [ep]


# ---------------------------------------------------------------------------
# 1. Hard Production Bug #1: Unclosed-Paren Decapitation
# ---------------------------------------------------------------------------


def test_clip_working_memory_gist_always_balances_delimiters_lifo() -> None:
    # Exact live epoch2 regression shape: unclosed full-width paren in trajectory clause
    trajectory = (
        "近期连续状态轨迹：今天已接连经历 2 段日常（上午在第三教学楼写作课上互评，"
        "中午回宿舍洗漱休息，下午在图书馆整理文学史读书笔记）"
    )
    clipped = _clip_working_memory_gist(trajectory, max_body=46)
    assert clipped.endswith("…）")
    assert clipped.count("（") == clipped.count("）")

    # Nested delimiters across Chinese/ASCII parens, brackets, and quotes close in strict LIFO order
    nested = (
        "近日亲历的具体经过：上午在教室（读到【现代文学史】“审美距离与日常感受的边界这"
        "一整章里最戳人的一段原话时记了整整两页纸"
    )
    clipped_nested = _clip_working_memory_gist(nested, max_body=34)
    assert clipped_nested.count("（") == clipped_nested.count("）")
    assert clipped_nested.count("【") == clipped_nested.count("】")
    assert clipped_nested.count("“") == clipped_nested.count("”")
    assert clipped_nested.endswith("…”）")

    # ASCII parens / square brackets / corner brackets also close LIFO
    ascii_nested = "刚经历：整理清单(第一项[子条目「还没整理完的那些零碎细节一直拖到晚上八点"
    clipped_ascii = _clip_working_memory_gist(ascii_nested, max_body=22)
    assert clipped_ascii.count("(") == clipped_ascii.count(")")
    assert clipped_ascii.count("[") == clipped_ascii.count("]")
    assert clipped_ascii.count("「") == clipped_ascii.count("」")
    assert clipped_ascii.endswith("…」])")

    # Opener sitting right at the clip boundary is stripped cleanly instead of emitting （…）
    edge = "近期连续状态轨迹：今天已接连经历一长串零零碎碎的日常安排（后面还有很多内容没有说完）"
    clipped_edge = _clip_working_memory_gist(edge, max_body=20)
    assert clipped_edge.count("（") == clipped_edge.count("）")
    assert "（…）" not in clipped_edge


def test_split_top_level_clauses_recovers_from_unbalanced_paren_without_swallowing_affect() -> None:
    malformed = (
        "此刻时间：20:15（晚上）；"
        "近期连续状态轨迹：今天已接连经历 2 段日常（上午写作课互评，中午回宿舍…；"
        "此刻情绪余波：郁结/闷气(较明显)（胸口憋着一股闷气；刚才跟身边人待过一阵）；"
        "此刻身心底色：连着忙了大半天，肩膀有点发沉"
    )
    clauses = _split_top_level_clauses(malformed)
    assert len(clauses) == 4
    assert clauses[0] == "此刻时间：20:15（晚上）"
    assert clauses[1].startswith("近期连续状态轨迹：")
    assert clauses[2] == "此刻情绪余波：郁结/闷气(较明显)（胸口憋着一股闷气；刚才跟身边人待过一阵）"
    assert clauses[3] == "此刻身心底色：连着忙了大半天，肩膀有点发沉"

    # Also handles ASCII unclosed paren + ASCII semicolon separator
    ascii_malformed = "轨迹：上午(未闭合;此刻情绪余波：雀跃/愉快(偏高);此刻身心底色：精力还挺足"
    ascii_clauses = _split_top_level_clauses(ascii_malformed)
    assert len(ascii_clauses) == 3
    assert any(c.startswith("此刻情绪余波：") for c in ascii_clauses)
    assert any(c.startswith("此刻身心底色：") for c in ascii_clauses)

    # clean_and_budget_current_inner_moment keeps both 此刻情绪余波 and 此刻身心底色 intact
    cleaned = clean_and_budget_current_inner_moment(malformed)
    assert "此刻情绪余波：" in cleaned
    assert "此刻身心底色：" in cleaned
    assert len(cleaned) <= CURRENT_INNER_MOMENT_MAX_CHARS


def test_end_to_end_long_trajectory_never_decapitates_affect_or_somatic_in_slim4() -> None:
    now_iso = "2026-11-23T12:15:00Z"
    packet = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": now_iso},
            "materials": {
                "lived_moment": (
                    "近期连续状态轨迹：今天已接连经历 2 段日常（上午在第三教学楼写作课上互评讨论，"
                    "中午回宿舍洗漱吃饭休息，下午又在图书馆整理了一大堆资料）。"
                    "此刻情绪余波：郁结/闷气(6800bp)（心里堵得发沉，积着很重的闷气放不下）。"
                ),
                "affect": _active_affect("resentment", 6800, opened_at="2026-11-23T11:50:00Z"),
                "recent_self_experiences": {
                    "items": [
                        {
                            "source_ref": "exp:1",
                            "settled_at": "2026-11-23T11:30:00Z",
                            "text": "连着忙完三场会和一份稿子，肩膀发紧。",
                        }
                    ]
                },
                "recent_dialogue": [
                    {
                        "dialogue_id": "d1",
                        "speaker": "counterpart",
                        "text": "今天过得怎么样",
                        "occurred_at": now_iso,
                        "continuity_reasons": ["current_turn"],
                    }
                ],
            },
        },
        "current_trigger_message": {
            "text": "今天过得怎么样",
            "dialogue_id": "d1",
        },
    }
    bounded = bounded_inbound_context(packet)
    compacted = compact_slim4_inbound_wire(bounded)
    im = compacted["current_trigger_message"]["current_inner_moment"]
    assert "此刻情绪余波：" in im
    assert im.count("（") == im.count("）")
    assert len(im) <= CURRENT_INNER_MOMENT_MAX_CHARS
    assert audit_slim4_context_health(compacted).violations == ()


# ---------------------------------------------------------------------------
# 2. Hard Production Bug #2: materials.perception KV Prefix Restoration
# ---------------------------------------------------------------------------


def test_perception_positioned_in_tail_after_day_sheet_and_toggle_preserves_prefix() -> None:
    stable_self_ref = "event:character:" + ("a" * 64)
    stable_fact_ref = "event:fact:" + ("b" * 64)
    stable_exp_ref = "event:exp:" + ("c" * 64)
    perc_ref = "life-influence:external-perception:" + ("d" * 64)

    def _make_turn(turn_idx: int, user_text: str, companion_mentioned_perc: bool) -> dict[str, object]:
        dialogue_turns: list[dict[str, object]] = [
            {
                "dialogue_id": "d0",
                "speaker": "counterpart",
                "text": "在干嘛呢",
                "occurred_at": "2026-11-23T11:55:00Z",
            },
        ]
        if companion_mentioned_perc:
            dialogue_turns.append(
                {
                    "dialogue_id": "d1",
                    "speaker": "companion",
                    "text": "刚刷到一个小猫趴在烤火炉边烤胡须的视频太好笑了",
                    "occurred_at": "2026-11-23T11:57:00Z",
                }
            )
        dialogue_turns.append(
            {
                "dialogue_id": f"d_cur_{turn_idx}",
                "speaker": "counterpart",
                "text": user_text,
                "occurred_at": f"2026-11-23T12:0{turn_idx}:00Z",
                "continuity_reasons": ["current_turn"],
            }
        )
        return {
            "inner_life_snapshot": {
                "cursor": {"ledger_sequence": 500 + turn_idx, "logical_time": f"2026-11-23T12:0{turn_idx}:00Z"},
                "materials": {
                    "perception": [
                        {
                            "source_ref": perc_ref,
                            "headline": "小猫趴在烤火炉边烤胡须",
                            "licensed_summary": "刷到一个小猫趴在烤火炉边烤胡须的视频，评论区都在喊救胡子。",
                        }
                    ],
                    "stable_self": [{"text": "固定人物底色段落内容很长" * 20, "source_ref": stable_self_ref}],
                    "relevant_facts": [
                        {"source_ref": stable_fact_ref, "subject_ref": "user:primary", "source_excerpt": "对方在做长期软件项目"}
                    ],
                    "recent_self_experiences": {
                        "items": [{"source_ref": stable_exp_ref, "settled_at": "2026-11-23T09:00:00Z", "text": "上午在图书馆看书"}]
                    },
                    "day_sheet": "2026-11-23 周一，当地12:01，秋季学期中",
                    "automatic_prefetch": {"items": [{"text": "旧记忆条目", "source_ref": stable_fact_ref}]},
                    "recent_dialogue": dialogue_turns,
                },
            },
            "current_trigger_message": {"text": user_text},
        }

    # Check ordering across background, inbound cache_ordered, AND slim4 compacted wire
    bg_ordered = cache_ordered_background_material(_make_turn(1, "你好", False))
    bg_keys = list(bg_ordered["inner_life_snapshot"]["materials"].keys())
    assert bg_keys.index("perception") > bg_keys.index("day_sheet")

    in_ordered = cache_ordered_inbound_material(_make_turn(1, "你好", False))
    in_keys = list(in_ordered["inner_life_snapshot"]["materials"].keys())
    assert in_keys.index("perception") > in_keys.index("day_sheet")

    # Consecutive turns: Turn 1 has unmentioned perception, Turn 2 flips already_mentioned_just_now=True
    wires: list[str] = []
    views: list[dict[str, object]] = []
    for idx, (utxt, mentioned) in enumerate((("在忙啥", False), ("哈哈真烤焦了吗", True)), start=1):
        ordered = cache_ordered_inbound_material(_make_turn(idx, utxt, mentioned))
        compacted = compact_slim4_inbound_wire(ordered)
        mat_keys = list(compacted["inner_life_snapshot"]["materials"].keys())
        assert mat_keys.index("perception") > mat_keys.index("day_sheet")
        assert mat_keys.index("perception") >= mat_keys.index("automatic_prefetch")
        expected_rt = deepcopy(compacted)
        encoded, bindings = prepare_reference_view(compacted)
        view = dialogue_tail_inbound_material(encoded)
        assert expand_reference_view(view, bindings) == expected_rt
        views.append(view)
        wires.append(json.dumps(view, ensure_ascii=False, separators=(",", ":")))

    assert views[0]["inner_life_snapshot"]["materials"]["perception"][0].get("already_mentioned_just_now") is None
    assert views[1]["inner_life_snapshot"]["materials"]["perception"][0].get("already_mentioned_just_now") is True

    shared_prefix = os.path.commonprefix(wires)
    # Every static/semi-static slice AND day_sheet survives intact in the Turn 1 <-> Turn 2 KV prefix!
    assert "固定人物底色段落内容很长" in shared_prefix
    assert "对方在做长期软件项目" in shared_prefix
    assert "上午在图书馆看书" in shared_prefix
    assert "2026-11-23 周一" in shared_prefix
    assert "already_mentioned_just_now" not in shared_prefix


# ---------------------------------------------------------------------------
# 3.1 Acute Stage-1 Raw Impact (_walking_in_residue + current_inner_moment)
# ---------------------------------------------------------------------------


def test_walking_in_residue_acute_stage1_prioritizes_raw_stimulus_symmetrically() -> None:
    now = datetime(2026, 11, 23, 12, 0, 0, tzinfo=UTC)
    acute_ts = (now - timedelta(minutes=30)).isoformat()
    stage2_ts = (now - timedelta(hours=3)).isoformat()

    neg_appraisals = [
        {
            "source_ref": "appraisal:neg",
            "accepted_at": acute_ts,
            "stimulus_excerpts": ["林晚在群里直接把方案延期全推到我头上"],
            "hypotheses": [
                {
                    "meaning": "心里挺恼火的，不过换个角度也有点松，止损不是摆烂，明天问条件不能拖",
                    "controllability": "partly_controllable",
                    "severity": "high",
                    "weight_bp": 7000,
                }
            ],
        }
    ]
    pos_appraisals = [
        {
            "source_ref": "appraisal:pos",
            "accepted_at": acute_ts,
            "stimulus_excerpts": ["巷口旧书摊老板居然翻出一本品相全新的初版绝版诗集"],
            "hypotheses": [
                {
                    "meaning": "特别雀跃开心，不过下个月生活费也得省着花，明天记账不能拖",
                    "controllability": "partly_controllable",
                    "severity": "high",
                    "weight_bp": 7000,
                }
            ],
        }
    ]

    # Acute (<= 2h) + high arousal (>= 4500bp): raw stimulus excerpt ONLY, NO rationalized caveats
    res_neg = _walking_in_residue(neg_appraisals, now, affect=_active_affect("resentment", 6800))
    res_pos = _walking_in_residue(pos_appraisals, now, affect=_active_affect("joy", 6800))
    assert res_neg == "还挂着（30 分钟前）：林晚在群里直接把方案延期全推到我头上"
    assert res_pos == "还挂着（30 分钟前）：巷口旧书摊老板居然翻出一本品相全新的初版绝版诗集"
    assert "也有点松" not in res_neg and "止损不是摆烂" not in res_neg and "→" not in res_neg
    assert "省着花" not in res_pos and "明天记账" not in res_pos and "→" not in res_pos

    # Calm (< 4500bp) within 30m: keeps full excerpt -> meaning normally
    res_calm = _walking_in_residue(neg_appraisals, now, affect=_active_affect("resentment", 2500))
    assert res_calm is not None and " → " in res_calm and "也有点松" in res_calm

    # Stage-2 (> 2h, <= 6h) even at high arousal: consolidation includes -> meaning normally
    stage2_appraisals = [{**neg_appraisals[0], "accepted_at": stage2_ts}]
    res_stage2 = _walking_in_residue(stage2_appraisals, now, affect=_active_affect("resentment", 6800))
    assert res_stage2 is not None and " → " in res_stage2 and "3 小时前" in res_stage2

    # When stimulus_excerpts is absent in acute Stage-1, takes raw opening impact clause only
    no_excerpt_appraisals = [
        {
            "source_ref": "appraisal:no-exc",
            "accepted_at": acute_ts,
            "hypotheses": [
                {
                    "meaning": "被当众甩锅心里堵得慌；不过换个角度也有点松，明天问条件不能拖",
                    "controllability": "partly_controllable",
                    "severity": "high",
                    "weight_bp": 6500,
                }
            ],
        }
    ]
    res_no_exc = _walking_in_residue(no_excerpt_appraisals, now, peak_arousal_bp=6000)
    assert res_no_exc == "还挂着（30 分钟前）：被当众甩锅心里堵得慌"
    assert "也有点松" not in res_no_exc

    # Compact literal-row-table appraisals are also supported cleanly
    table_appraisals = {
        "columns": ["ref", "conf", "since", "until", "readings", "excerpts"],
        "stable_rows": [
            [
                "appraisal:tbl",
                8000,
                acute_ts,
                None,
                [["心里很堵，不过也有点松", "npc", "partly_controllable", "high", 7000]],
                ["林晚当众把锅甩我头上了"],
            ]
        ],
    }
    res_tbl = _walking_in_residue(table_appraisals, now, peak_arousal_bp=5500)
    assert res_tbl == "还挂着（30 分钟前）：林晚当众把锅甩我头上了"


# ---------------------------------------------------------------------------
# 3.2 Arousal-Coupled Neutral Clutter Pruning (100% Symmetric Across All 14)
# ---------------------------------------------------------------------------


def _build_clutter_packet(affect: list[dict[str, object]], turn_idx: int = 1) -> dict[str, object]:
    return {
        "inner_life_snapshot": {
            "cursor": {"ledger_sequence": 100 + turn_idx, "logical_time": f"2026-11-23T12:0{turn_idx}:00Z"},
            "materials": {
                "stable_self": [{"text": "稳定人设不可删", "source_ref": "core:self"}],
                "relationship": [{"subject_ref": "user:primary", "stage": "close_friend"}],
                "relevant_facts": [{"subject_ref": "user:primary", "source_excerpt": "对方在写长期项目"}],
                "memory_understandings": [{"facet": "shared_callback", "summary": "之前聊过一起去看海"}],
                "current_activities": [{"activity_kind": "reading", "title": "正在翻书"}],
                "day_sheet": "2026-11-23 周一，秋季学期中",
                "week_diary": [
                    {"date": "2026-11-19", "lines": ["周四去了旧书店"]},
                    {"date": "2026-11-20", "lines": ["周五写了篇随笔"]},
                    {"date": "2026-11-21", "lines": ["周六去江边吹风"]},
                    {"date": "2026-11-22", "lines": ["周日在宿舍煮了红茶"]},
                ],
                "recent_self_experiences": {
                    "items": [
                        {"source_ref": "e1", "settled_at": "2026-11-23T11:30:00Z", "text": "最新经历1"},
                        {"source_ref": "e2", "settled_at": "2026-11-23T10:30:00Z", "text": "近期经历2"},
                        {"source_ref": "e3", "settled_at": "2026-11-23T09:30:00Z", "text": "近期经历3"},
                        {"source_ref": "e4", "settled_at": "2026-11-22T20:00:00Z", "text": "较早经历4"},
                        {"source_ref": "e5", "settled_at": "2026-11-22T15:00:00Z", "text": "最旧经历5"},
                    ]
                },
                "recently_ended_activities": [
                    {"plan_id": "a1", "ended_at": "2026-11-22T14:00:00Z", "title": "旧活动1"},
                    {"plan_id": "a2", "ended_at": "2026-11-22T18:00:00Z", "title": "旧活动2"},
                    {"plan_id": "a3", "ended_at": "2026-11-23T08:30:00Z", "title": "近活动3"},
                    {"plan_id": "a4", "ended_at": "2026-11-23T10:30:00Z", "title": "最新活动4"},
                ],
                "affect": affect,
                "recent_dialogue": [
                    {"speaker": "counterpart", "text": f"消息{turn_idx}", "occurred_at": f"2026-11-23T12:0{turn_idx}:00Z"}
                ],
            },
        },
        "current_trigger_message": {"text": f"消息{turn_idx}"},
    }


def test_arousal_clutter_pruning_is_100_percent_symmetric_and_preserves_core_slices() -> None:
    # Calm (2000bp): NO pruning at all
    calm = compact_slim4_inbound_wire(_build_clutter_packet(_active_affect("joy", 2000)))
    calm_mats = calm["inner_life_snapshot"]["materials"]
    assert len(calm_mats["week_diary"]) == 4
    assert len(calm_mats["recent_self_experiences"]) == 5
    assert len(calm_mats["recently_ended_activities"]) == 4

    # Moderate-high (5200bp): week_diary trimmed to 1 most recent, experiences <= 3, ended_activities <= 2
    mid_pos = compact_slim4_inbound_wire(_build_clutter_packet(_active_affect("joy", 5200)))
    mid_neg = compact_slim4_inbound_wire(_build_clutter_packet(_active_affect("resentment", 5200)))
    for res in (mid_pos, mid_neg):
        mats = res["inner_life_snapshot"]["materials"]
        assert len(mats["week_diary"]) == 1
        assert "2026-11-22" in mats["week_diary"][0]
        assert len(mats["recent_self_experiences"]) == 3
        assert any("最新经历1" in s for s in mats["recent_self_experiences"])
        assert all("最旧经历5" not in s for s in mats["recent_self_experiences"])
        assert len(mats["recently_ended_activities"]) == 2
        assert [a["plan_id"] for a in mats["recently_ended_activities"]] == ["a3", "a4"]

    # High (>= 5500bp): identical pruning for joy=7000 AND resentment=7000 (and ALL 14 emotions!)
    high_joy = compact_slim4_inbound_wire(_build_clutter_packet(_active_affect("joy", 7000)))
    high_res = compact_slim4_inbound_wire(_build_clutter_packet(_active_affect("resentment", 7000)))
    for res in (high_joy, high_res):
        mats = res["inner_life_snapshot"]["materials"]
        assert "week_diary" not in mats
        assert len(mats["recent_self_experiences"]) == 3
        assert len(mats["recently_ended_activities"]) == 2
        # Core slices are NEVER removed or altered!
        assert mats["stable_self"] == calm_mats["stable_self"]
        assert mats["relationship"] == calm_mats["relationship"]
        assert mats["relevant_facts"] == calm_mats["relevant_facts"]
        assert mats["memory_understandings"] == calm_mats["memory_understandings"]
        assert mats["current_activities"] == calm_mats["current_activities"]
        assert mats["day_sheet"] == calm_mats["day_sheet"]
        assert mats["recent_dialogue"] == calm_mats["recent_dialogue"]
        assert mats["affect"]

    # Every single one of the 14 emotions triggers identical pruning at 7000bp
    assert _ALL_AFFECT_DIMS == frozenset(ALL_14_EMOTIONS)
    for dim in ALL_14_EMOTIONS:
        out = compact_slim4_inbound_wire(_build_clutter_packet(_active_affect(dim, 7000)))
        m = out["inner_life_snapshot"]["materials"]
        assert "week_diary" not in m
        assert len(m["recent_self_experiences"]) == 3
        assert len(m["recently_ended_activities"]) == 2

    # Consecutive high-arousal turns share identical deterministic pruned prefix + roundtrip cleanly
    wires: list[str] = []
    for idx in (1, 2):
        pkt = _build_clutter_packet(_active_affect("resentment", 7000), turn_idx=idx)
        comp = compact_slim4_inbound_wire(cache_ordered_inbound_material(pkt))
        expected = deepcopy(comp)
        enc, bindings = prepare_reference_view(comp)
        view = dialogue_tail_inbound_material(enc)
        assert expand_reference_view(view, bindings) == expected
        wires.append(json.dumps(view, ensure_ascii=False, separators=(",", ":")))
    shared = os.path.commonprefix(wires)
    assert "稳定人设不可删" in shared
    assert "最新经历1" in shared
    assert "2026-11-23 周一" in shared


# ---------------------------------------------------------------------------
# 3.3 Objective Valence-Neutral Containment / Welling Tension Carryover
# ---------------------------------------------------------------------------


def test_containment_tension_carryover_symmetric_and_gated() -> None:
    now = datetime(2026, 11, 23, 12, 20, 0, tzinfo=UTC)
    opened = (now - timedelta(minutes=20)).isoformat()
    reply_5m_ago = (now - timedelta(minutes=5)).isoformat()
    reply_45m_ago = (now - timedelta(minutes=45)).isoformat()
    reply_before_onset = (now - timedelta(minutes=25)).isoformat()

    neg_appraisals = [
        {
            "source_ref": "appraisal:neg1",
            "accepted_at": opened,
            "stimulus_excerpts": ["林晚在社团群里把活动方案延期的锅全推到我头上"],
        }
    ]
    pos_appraisals = [
        {
            "source_ref": "appraisal:pos1",
            "accepted_at": opened,
            "stimulus_excerpts": ["在巷口旧书摊淘到一本品相全新的初版绝版诗集"],
        }
    ]

    # 1. Un-vented negative (resentment=6800): triggers exact neutral physiological line
    held_in_reply = [{"speaker": "companion", "text": "没事呀，刚回宿舍喝口水", "occurred_at": reply_5m_ago}]
    cue_neg = project_containment_tension_carryover(
        affect=_active_affect("resentment", 6800, opened_at=opened),
        appraisals=neg_appraisals,
        recent_dialogue=held_in_reply,
        logical_time=now,
    )
    assert cue_neg == CONTAINMENT_TENSION_CARRYOVER_CLAUSE

    # 2. Un-vented positive (joy=7200): triggers the EXACT SAME neutral physiological line!
    cue_pos = project_containment_tension_carryover(
        affect=_active_affect("joy", 7200, opened_at=opened),
        appraisals=pos_appraisals,
        recent_dialogue=held_in_reply,
        logical_time=now,
    )
    assert cue_pos == CONTAINMENT_TENSION_CARRYOVER_CLAUSE

    # 3. Disclosed/vented in Turn 1 (>= 2 anchor matches): does NOT trigger (both negative & positive)
    vented_neg = [{"speaker": "companion", "text": "别提了，林晚把活动方案的锅甩我头上了", "occurred_at": reply_5m_ago}]
    assert (
        project_containment_tension_carryover(
            affect=_active_affect("resentment", 6800, opened_at=opened),
            appraisals=neg_appraisals,
            recent_dialogue=vented_neg,
            logical_time=now,
        )
        is None
    )
    vented_pos = [
        {"speaker": "companion", "text": "刚才在旧书摊淘到一本绝版诗集！", "occurred_at": reply_5m_ago},
        {"speaker": "companion", "text": "超开心", "occurred_at": (now - timedelta(minutes=4, seconds=50)).isoformat()},
    ]
    assert (
        project_containment_tension_carryover(
            affect=_active_affect("joy", 7200, opened_at=opened),
            appraisals=pos_appraisals,
            recent_dialogue=vented_pos,
            logical_time=now,
        )
        is None
    )

    # 4. Below 5000bp: does NOT trigger
    assert (
        project_containment_tension_carryover(
            affect=_active_affect("resentment", 4900, opened_at=opened),
            appraisals=neg_appraisals,
            recent_dialogue=held_in_reply,
            logical_time=now,
        )
        is None
    )

    # 5. Companion reply older than 30 minutes: does NOT trigger
    stale_reply = [{"speaker": "companion", "text": "没事刚回宿舍", "occurred_at": reply_45m_ago}]
    assert (
        project_containment_tension_carryover(
            affect=_active_affect("resentment", 6800, opened_at=(now - timedelta(minutes=50)).isoformat()),
            appraisals=neg_appraisals,
            recent_dialogue=stale_reply,
            logical_time=now,
        )
        is None
    )

    # 6. Companion reply happened BEFORE emotion opened (new shock just arrived): does NOT trigger
    pre_onset_reply = [{"speaker": "companion", "text": "刚吃完饭", "occurred_at": reply_before_onset}]
    assert (
        project_containment_tension_carryover(
            affect=_active_affect("resentment", 6800, opened_at=opened),
            appraisals=neg_appraisals,
            recent_dialogue=pre_onset_reply,
            logical_time=now,
        )
        is None
    )

    # 7. Single coincidental 2-gram overlap (< 2 anchors) STILL detects containment
    one_hit = [{"speaker": "companion", "text": "刚从社团那边回来", "occurred_at": reply_5m_ago}]
    assert (
        project_containment_tension_carryover(
            affect=_active_affect("resentment", 6800, opened_at=opened),
            appraisals=neg_appraisals,
            recent_dialogue=one_hit,
            logical_time=now,
        )
        == CONTAINMENT_TENSION_CARRYOVER_CLAUSE
    )

    # 8. End-to-end bounded_inbound_context + compact_slim4_inbound_wire respects <= 520 cap
    #    and NEVER clips 此刻情绪余波 even when chat-appraisal pruning removes older excerpts!
    e2e_packet = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": now.isoformat()},
            "materials": {
                "lived_moment": (
                    "此刻正在：坐在宿舍书桌前看手机。"
                    "当下环境：窗外飘着细雨，楼道里偶尔有人经过。"
                    "近期连续状态轨迹：今天已接连经历 2 段日常（上午上课讨论，中午回宿舍洗漱吃饭，下午去图书馆整理资料）。"
                    "此刻情绪余波：郁结/闷气(6800bp)（心里堵得发沉，积着很重的闷气放不下）。"
                    "还挂着（20分钟前）：林晚在社团群里把活动方案延期的锅全推到我头上 → 心里很堵，不过也有点松，止损不是摆烂。"
                ),
                "affect": _active_affect("resentment", 6800, opened_at=opened),
                "appraisals": neg_appraisals,
                "recent_dialogue": [
                    {"dialogue_id": "d1", "speaker": "counterpart", "text": "在干嘛", "occurred_at": (now - timedelta(minutes=8)).isoformat()},
                    {"dialogue_id": "d2", "speaker": "companion", "text": "没事刚回宿舍", "occurred_at": reply_5m_ago},
                    {"dialogue_id": "d3", "speaker": "counterpart", "text": "怎么感觉你今天话少", "occurred_at": now.isoformat(), "continuity_reasons": ["current_turn"]},
                ],
            },
        },
        "current_trigger_message": {"text": "怎么感觉你今天话少", "dialogue_id": "d3"},
    }
    compacted_e2e = compact_slim4_inbound_wire(bounded_inbound_context(e2e_packet))
    im = compacted_e2e["current_trigger_message"]["current_inner_moment"]
    assert CONTAINMENT_TENSION_CARRYOVER_CLAUSE in im
    assert "此刻情绪余波：郁结/闷气(偏高)（心里堵得发沉，积着很重的闷气放不下）" in im
    assert "也有点松" not in im
    assert "止损不是摆烂" not in im
    assert len(im) <= CURRENT_INNER_MOMENT_MAX_CHARS
    assert audit_slim4_context_health(compacted_e2e).violations == ()


# ---------------------------------------------------------------------------
# 3.4 Neutralized 4-Slot Pass 1 + Arousal-Coupled Sampling Physics
# ---------------------------------------------------------------------------


def test_pass1_prompt_and_pass2_cue_are_balanced_and_autonomy_preserving() -> None:
    assert "极短的本能反应、随口应一句或丢个表情包" in _PASS1_UNIFIED_FLASH_SUFFIX
    assert "顺着眼下真正勾起兴致的点自然接茬、共鸣、好奇追问或玩梗" in _PASS1_UNIFIED_FLASH_SUFFIX
    assert "不被旧话头牵着走，顺着自己此刻手边在做的事或新冒出的念头自然聊开或换个频道" in _PASS1_UNIFIED_FLASH_SUFFIX
    assert "顺着当下真实情绪（无论开心上头、委屈发火、心里憋着别扭强忍、还是犯懒）直接流露、收着应一声或隔会儿再用 come_back 聊" in _PASS1_UNIFIED_FLASH_SUFFIX
    assert "淡淡应一声" not in _PASS1_UNIFIED_FLASH_SUFFIX

    cue_short = format_pass2_flash_cue("回一句刚吃完", shape="极短")
    assert "（篇幅感：极短）" in cue_short
    assert "你可以顺着它开口，也可以转弯或换种说法" in cue_short
    assert "反驳" not in cue_short

    cue_normal = format_pass2_flash_cue("顺口聊两句", shape="随口")
    assert "（篇幅感：随口）" in cue_normal


def test_sample_tail_weighted_flash_arousal_physics_and_inbound_author_symmetry() -> None:
    # Mapping 3000..6000 -> 0.0..1.0
    assert arousal_level_from_peak_bp(0) == 0.0
    assert arousal_level_from_peak_bp(3000) == 0.0
    assert arousal_level_from_peak_bp(4500) == 0.5
    assert arousal_level_from_peak_bp(6000) == 1.0
    assert arousal_level_from_peak_bp(8500) == 1.0

    flashes = [
        UnifiedImpulseFlash("顺口应一声", 0.55, "极短"),
        UnifiedImpulseFlash("顺着问一句", 0.25, "随口"),
        UnifiedImpulseFlash("换个自己手边的频道", 0.12, "随口"),
        UnifiedImpulseFlash("直接按真实情绪开口", 0.08, "展开"),
    ]
    _, exp_calm = sample_tail_weighted_flash(flashes, attenuation_level=0.0, rng=random.Random(1))
    _, exp_calm_explicit = sample_tail_weighted_flash(
        flashes, attenuation_level=0.0, arousal_level=0.0, rng=random.Random(1)
    )
    _, exp_mid = sample_tail_weighted_flash(
        flashes, attenuation_level=0.0, arousal_level=0.5, rng=random.Random(1)
    )
    _, exp_high = sample_tail_weighted_flash(
        flashes, attenuation_level=0.0, arousal_level=1.0, rng=random.Random(1)
    )
    _, exp_both = sample_tail_weighted_flash(
        flashes, attenuation_level=1.0, arousal_level=1.0, rng=random.Random(1)
    )
    assert exp_calm == 0.65
    assert exp_calm_explicit == 0.65
    assert exp_mid == 0.275
    assert exp_high == -0.10
    assert exp_both == -0.15

    # Statistical check: arousal_level=1.0 lifts tail draw rate significantly over calm (0.0)
    rng_c = random.Random(99)
    rng_h = random.Random(99)
    tail_calm = sum(
        1 for _ in range(600)
        if sample_tail_weighted_flash(flashes, arousal_level=0.0, rng=rng_c)[0].probability <= 0.15
    )
    tail_high = sum(
        1 for _ in range(600)
        if sample_tail_weighted_flash(flashes, arousal_level=1.0, rng=rng_h)[0].probability <= 0.15
    )
    assert tail_high > tail_calm + 60

    # inbound_author._extract_arousal_level_from_snapshot is 100% symmetric across ALL 14 emotions!
    for dim in ALL_14_EMOTIONS:
        disp_low = {"inner_life_snapshot": {"materials": {"affect": _active_affect(dim, 2800)}}}
        disp_mid = {"inner_life_snapshot": {"materials": {"affect": _active_affect(dim, 4500)}}}
        disp_high = {"inner_life_snapshot": {"materials": {"affect": _active_affect(dim, 6800)}}}
        assert _extract_arousal_level_from_snapshot(displayed=disp_low) == 0.0
        assert _extract_arousal_level_from_snapshot(displayed=disp_mid) == 0.5
        assert _extract_arousal_level_from_snapshot(displayed=disp_high) == 1.0

    # Closed / resolved affect episodes contribute 0 arousal
    resolved_affect = [
        {
            "episode_id": "ep:old",
            "status": "resolved",
            "components": [{"dimension": "anger", "intensity_bp": 9000}],
        }
    ]
    assert compute_peak_arousal_bp(resolved_affect) == 0
    assert _extract_arousal_level_from_snapshot(
        displayed={"inner_life_snapshot": {"materials": {"affect": resolved_affect}}}
    ) == 0.0


@pytest.mark.asyncio
async def test_sample_unified_pre_impulse_applies_arousal_level_and_preserves_prefix() -> None:
    class _StubProvider:
        async def complete_json_with_usage(self, messages, *, temperature=0.8, tools=None, tool_choice=None):
            return (
                json.dumps(
                    {
                        "flashes": [
                            {"thought": "先随口应一句", "p": 0.55, "shape": "极短"},
                            {"thought": "顺着聊开一点", "p": 0.25, "shape": "随口"},
                            {"thought": "直接流露当下心情", "p": 0.20, "shape": "展开"},
                        ]
                    },
                    ensure_ascii=False,
                ),
                {"prompt_tokens": 1000, "completion_tokens": 45},
            )

    base = '{"stable":"prefix","trigger":{"text":"在干嘛"}}'
    res = await sample_unified_pre_impulse(
        provider=_StubProvider(),
        system_content="SYS",
        base_user_content=base,
        temperature=0.78,
        tools=[{"type": "function", "function": {"name": "reply_fn", "parameters": {}}}],
        attenuation_level=0.0,
        arousal_level=1.0,
        rng=random.Random(11),
    )
    assert res is not None
    assert res.tail_exponent == -0.10
    p1 = build_pass1_user_content(base)
    p2 = build_pass2_user_content(base, res.chosen_thought, shape=res.chosen_shape)
    assert p1.startswith(base[:-1] + ",")
    assert p2.startswith(base[:-1] + ",")
