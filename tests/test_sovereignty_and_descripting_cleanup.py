"""Regression & Sovereignty Verification Suite for Package 2 (De-Scripting & Character Sovereignty Cleanup).

Verifies all 6 cleanup deliverables:
1. Deletion of 37+ hardcoded historical bad-line censorship markers in affect_relationship/walking_in.py
   while retaining technical UTF-8 / token-sampling garble detection.
2. Removal of keyword-based hobby emotion-soothing classifier (_SOOTHING_ACTIVITY_MARKERS) in
   affect_decay_runtime.py and scripted somatic/emotional outcome prose in walking_in.py;
   objective structured domain facts (sleep/rest activity_kind + negation guard, structured npc:* company,
   circadian 23:00-04:00, day-scale heart-worry, replay-safe Q48 fixed-point engine).
3. Removal of prescriptive reply-strategy advice from embodied_friction.py & campus_life/walking_in.py,
   preferring structured world_planning / activity_kind / location_ref / participant_refs metadata.
4. Balanced own-life + counterpart quota (50/50 floor) in memory_consolidation_runtime.balanced_memory_batch.
5. Generic structured subject_ref routing replacing hardcoded character/NPC proper names in
   affect_relationship/walking_in.py & memory_atlas/spontaneous_recall.py.
6. Strictly truthful calendar/season/time-of-day grounding replacing fabricated weather/lighting prose
   in fate_world/walking_in.py.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from companion_daemon.world_v2 import affect_decay_runtime
from companion_daemon.world_v2.affect_decay_runtime import (
    evaluate_live_affect_state,
    extract_living_regulation_context,
)
from companion_daemon.world_v2.affect_math import (
    ALGORITHM_VERSION,
    FACTOR_TABLE_DIGEST,
    DecayAnchor,
    DecayProfile,
    decay_intensity_bp,
)
from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
)
from companion_daemon.world_v2.memory_consolidation_runtime import (
    _is_counterpart_dyadic_candidate,
    balanced_memory_batch,
)
from companion_daemon.world_v2.plugins import default_plugin_registry
from companion_daemon.world_v2.plugins.affect_relationship import walking_in as affect_walking_in
from companion_daemon.world_v2.plugins.affect_relationship.walking_in import (
    _AFFECT_FELT_TEXTURE,
    _extract_authored_relationship_note,
    _felt_affect_experiential_gloss,
    _is_corrupted_sampling_text,
    _silence_wait_superseded,
    _strip_silence_clauses_from_text,
    _strip_superseded_silence_wait_clauses,
    _walking_in_impression,
    _walking_in_relational_habit,
    _walking_in_stage_posture,
    project_living_emotion_regulation_cue,
)
from companion_daemon.world_v2.plugins.campus_life.embodied_friction import (
    project_embodied_friction,
)
from companion_daemon.world_v2.plugins.campus_life.walking_in import (
    _walking_in_life_weight,
)
from companion_daemon.world_v2.plugins.fate_world import walking_in as fate_walking_in
from companion_daemon.world_v2.plugins.fate_world.walking_in import (
    _seasonal_sky_and_atmosphere_phrase,
    _walking_in_ambient_scene,
)
from companion_daemon.world_v2.plugins.memory_atlas import spontaneous_recall
from companion_daemon.world_v2.plugins.memory_atlas.spontaneous_recall import (
    _walking_in_shared_dialogue_callback,
    extract_wave_a1_spotlight_understandings,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
REPO_ROOT = Path(__file__).resolve().parents[1]


def _make_candidate(
    candidate_id: str,
    source_kinds: tuple[str, ...],
    *,
    subject_ref: str | None = None,
):
    now = datetime(2026, 11, 22, 6, 0, tzinfo=timezone.utc)
    return SimpleNamespace(
        candidate_id=candidate_id,
        updated_at=now - timedelta(hours=4),
        values=SimpleNamespace(
            status="active",
            subject_ref=subject_ref,
            subject_refs=None,
            reviewed_at=now - timedelta(days=2),
            review_due_at=now - timedelta(hours=1),
            source_bindings=tuple(
                SimpleNamespace(source_kind=k, source_id=f"{k}:{candidate_id}")
                for k in source_kinds
            ),
        ),
    )


def _make_affect_episode(
    *,
    episode_id: str,
    dimension: str,
    intensity_bp: int,
    half_life_seconds: int,
    anchored_at: datetime,
):
    return SimpleNamespace(
        episode_id=episode_id,
        status="active",
        opened_at=anchored_at,
        updated_at=anchored_at,
        components=(
            SimpleNamespace(
                component_id=f"comp:{episode_id}",
                dimension=dimension,
                intensity_bp=intensity_bp,
                decay_anchor_intensity_bp=intensity_bp,
                decay_anchor_at=anchored_at,
                residue_bp=300,
                decay_not_before=None,
                decay_profile=SimpleNamespace(
                    half_life_seconds=half_life_seconds,
                    floor_bp=300,
                    delay_seconds=0,
                    algorithm_version=ALGORITHM_VERSION,
                    config_version=ALGORITHM_VERSION,
                    table_digest=FACTOR_TABLE_DIGEST,
                    kind="exponential_half_life",
                ),
            ),
        ),
    )


# ---------------------------------------------------------------------------
# 1. Hardcoded historical bad-line censorship blacklist removed
# ---------------------------------------------------------------------------
def test_1_hardcoded_phrase_censorship_blacklists_deleted_and_past_feelings_preserved() -> None:
    assert not hasattr(affect_walking_in, "_GHOST_OLIVE_BRANCH_MARKERS")
    assert not hasattr(affect_walking_in, "_SILENCE_WAIT_MARKERS")
    assert not hasattr(affect_walking_in, "_STRIPPED_SILENCE_EXTRA_TOKENS")
    assert not hasattr(affect_walking_in, "_DAYS_SILENCE_RE")

    now = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
    mats = {
        "logical_time": now.isoformat(),
        "recent_dialogue": [
            {"speaker": "counterpart", "text": "刚才忙完开会回你消息", "occurred_at": "2026-11-22T10:00:00Z"},
            {"speaker": "counterpart", "text": "晚上一起聊聊最近的事吧", "occurred_at": "2026-11-22T11:30:00Z"},
        ],
    }

    # Previously censored historical phrases are NEVER silently stripped or dropped
    past_line = "刚发出去那条'修仙'的段子没下文，递过三回台阶和八天磨出来的分寸都算我自己记着的感受"
    assert _silence_wait_superseded(past_line, now - timedelta(days=3), materials=mats, logical_time=now) is False
    assert _strip_silence_clauses_from_text(past_line) == past_line
    assert (
        _strip_superseded_silence_wait_clauses(
            past_line, now - timedelta(days=3), materials=mats, logical_time=now
        )
        == past_line
    )

    imp = _walking_in_impression(
        [
            {
                "status": "active",
                "reflection_summary": past_line,
                "first_seen": (now - timedelta(days=2)).isoformat(),
                "last_supported": (now - timedelta(days=2)).isoformat(),
            }
        ],
        now,
        materials=mats,
    )
    assert imp is not None
    assert "递过三回台阶" in imp
    assert "八天磨出来的分寸" in imp

    posture = _walking_in_stage_posture(
        [{"status": "active", "facet": "private_self", "summary": past_line}],
        materials=mats,
        logical_time=now,
    )
    assert posture is not None
    assert "递过三回台阶" in posture

    rel_note = _extract_authored_relationship_note(
        {
            "recent_authored_signals": [
                {
                    "signal_code": "感觉回消息的节奏不太合拍",
                    "rationale_code": "八天磨出来的分寸还在心里",
                }
            ]
        },
        is_npc=False,
    )
    assert rel_note is not None
    assert "回消息的节奏" in rel_note

    habit = _walking_in_relational_habit(
        [{"status": "active", "facet": "relational_habit", "summary": "有事没回消息时会晚点补一句交代"}],
        materials=mats,
        logical_time=now,
    )
    assert habit is not None
    assert "没回消息" in habit

    # Technical UTF-8 / token-sampling garble filter stays active ONLY for corruption
    assert _is_corrupted_sampling_text("一段包含\ufffd乱码字节的文本") is True
    assert _is_corrupted_sampling_text("中,文;夹:杂") is True
    assert _is_corrupted_sampling_text(past_line) is False


# ---------------------------------------------------------------------------
# 2. Keyword soothing classifier removed & somatic cue de-scripted
# ---------------------------------------------------------------------------
def test_2_no_hobby_keyword_soothing_and_strictly_objective_somatic_cues() -> None:
    assert not hasattr(affect_decay_runtime, "_SOOTHING_ACTIVITY_MARKERS")
    assert not hasattr(affect_decay_runtime, "_is_soothing_activity_text")
    assert not hasattr(affect_decay_runtime, "_SLEEP_COMPLETION_MARKERS")

    anchor = datetime(2026, 11, 20, 10, 0, tzinfo=SHANGHAI).astimezone(timezone.utc)
    eval_at = anchor + timedelta(hours=6)

    # Solo hobby activities (drinking tea, petting cats, painting, milk tea, walking) MUST NOT
    # auto-declare emotional soothing via keyword matching.
    hobby_exps = tuple(
        SimpleNamespace(
            experience_id=f"exp:hobby:{idx}",
            status="committed",
            origin=SimpleNamespace(accepted_event_ref=f"event:exp:hobby:{idx}"),
            values=SimpleNamespace(
                occurred_from=anchor + timedelta(hours=1),
                occurred_to=anchor + timedelta(hours=2),
                participant_refs=("agent:companion",),
                source_bindings=(SimpleNamespace(response=SimpleNamespace(response_text=txt)),),
            ),
        )
        for idx, txt in enumerate(
            (
                "泡了一杯热茶慢慢喝茶",
                "在楼下草坪撸猫喂猫晒太阳",
                "下午戴耳机听歌画画买奶茶散步",
                "洗热水澡泡脚看书翻书听雨",
            )
        )
    )
    proj_hobby = SimpleNamespace(
        logical_time=eval_at,
        plans=(),
        experiences=hobby_exps,
        world_occurrences=(),
        threads=(),
    )
    reg_hobby = extract_living_regulation_context(proj_hobby, window_start=anchor, at=eval_at)
    assert reg_hobby.sleep_reset_completed is False
    assert reg_hobby.total_attenuation_boost_bp == 0
    assert reg_hobby.evidences == ()

    # Structured sleep/rest completion triggers physiological sleep_reset (unless negated by insomnia)
    for good_kind in ("sleep", "nap", "rest", "night_rest", "self_directed.sleep"):
        plan = SimpleNamespace(
            plan_id=f"plan:{good_kind}",
            activity_id=f"act:{good_kind}",
            activity_kind=good_kind,
            summary="回宿舍休息了一会",
            status="completed",
            owner_actor_ref="agent:companion",
            participant_refs=("agent:companion",),
            last_transitioned_at=anchor + timedelta(hours=3),
            authority_origin=SimpleNamespace(
                accepted_event_ref=f"event:act:{good_kind}",
                accepted_event_type="ActivityCompleted",
                accepted_at=anchor + timedelta(hours=3),
            ),
        )
        reg = extract_living_regulation_context(
            SimpleNamespace(logical_time=eval_at, plans=(plan,), experiences=(), world_occurrences=(), threads=()),
            window_start=anchor,
            at=eval_at,
        )
        assert reg.sleep_reset_completed is True, f"{good_kind} should trigger sleep_reset"

    # Negation guard: insomnia text blocks sleep_reset even on rest/sleep activity_kind
    insomnia_plan = SimpleNamespace(
        plan_id="plan:insomnia",
        activity_id="act:insomnia",
        activity_kind="night_rest",
        summary="翻来覆去失眠睡不着",
        status="completed",
        owner_actor_ref="agent:companion",
        participant_refs=("agent:companion",),
        last_transitioned_at=anchor + timedelta(hours=3),
        authority_origin=SimpleNamespace(
            accepted_event_ref="event:act:insomnia",
            accepted_event_type="ActivityCompleted",
            accepted_at=anchor + timedelta(hours=3),
        ),
    )
    reg_insomnia = extract_living_regulation_context(
        SimpleNamespace(logical_time=eval_at, plans=(insomnia_plan,), experiences=(), world_occurrences=(), threads=()),
        window_start=anchor,
        at=eval_at,
    )
    assert reg_insomnia.sleep_reset_completed is False

    # Structured npc:* social company (non-conflict) registers objective social company evidence
    npc_occ = SimpleNamespace(
        occurrence_id="occ:npc:1",
        status="settled",
        settled_at=anchor + timedelta(hours=3),
        settlement_event_ref="event:occ:npc:1",
        participant_refs=("agent:companion", "npc:friend-a"),
        summary="跟朋友在操场边走边聊了二十分钟",
    )
    reg_npc = extract_living_regulation_context(
        SimpleNamespace(logical_time=eval_at, plans=(), experiences=(), world_occurrences=(npc_occ,), threads=()),
        window_start=anchor,
        at=eval_at,
    )
    assert reg_npc.source_event_refs == ("event:occ:npc:1",)
    assert reg_npc.total_attenuation_boost_bp == 3_000

    # De-scripted project_living_emotion_regulation_cue: ONLY objective facts, ZERO emotional outcome claims
    forbidden_scripted = (
        "心口那股堵劲缓开了些",
        "急躁那股火气松了些",
        "人比之前平顺松快了一些",
        "心绪稍微平复了些",
        "越想越清醒",
        "「",
        "」",
    )
    sleep_cue = project_living_emotion_regulation_cue(
        dim_peak={"hurt": 6_200},
        recently_ended_activities=[
            {
                "activity_id": "act:sleep:1",
                "activity_kind": "night_rest",
                "ended_at": (eval_at - timedelta(hours=1)).isoformat(),
                "summary": "夜间休息结束",
            }
        ],
        logical_time=eval_at,
    )
    assert sleep_cue == "刚睡过一觉"

    social_cue = project_living_emotion_regulation_cue(
        dim_peak={"sadness": 4_200},
        regulation_context=reg_npc,
        logical_time=eval_at,
    )
    assert social_cue is not None
    assert social_cue.startswith("刚才跟身边人待过一阵")
    assert "操场" in social_cue

    late_night = datetime(2026, 11, 21, 1, 15, tzinfo=SHANGHAI).astimezone(timezone.utc)
    night_cue = project_living_emotion_regulation_cue(dim_peak={"hurt": 4_000}, logical_time=late_night)
    assert night_cue == "眼下夜深还没睡"

    gloss = _felt_affect_experiential_gloss(
        {"sadness": 4_200},
        regulation_context=reg_npc,
        logical_time=eval_at,
    )
    for rendered in (sleep_cue, social_cue, night_cue, gloss):
        assert rendered is not None
        for bad in forbidden_scripted:
            assert bad not in rendered, f"scripted phrase {bad!r} leaked into {rendered!r}"

    # _AFFECT_FELT_TEXTURE stays concise and non-melodramatic
    for _dim, (low, high) in _AFFECT_FELT_TEXTURE.items():
        for melodrama in ("太阳穴", "温水泡开", "飘起来", "硌得慌", "细弦"):
            assert melodrama not in low and melodrama not in high

    # Replay-safe 3-arg decay_intensity_bp and FACTOR_TABLE_DIGEST remain bit-for-bit intact
    assert FACTOR_TABLE_DIGEST == "6a3abe39937394f738dcd1563189086020127b7e1e7189868c84ae3f890ee49f"
    val = decay_intensity_bp(
        DecayAnchor(intensity_bp=6_000, anchored_at=anchor, baseline_bp=0, residue_bp=500),
        DecayProfile(half_life_seconds=3_600, floor_bp=500),
        anchor + timedelta(hours=1),
    )
    assert val == 3_250

    ep = _make_affect_episode(
        episode_id="ep:dyn",
        dimension="sadness",
        intensity_bp=5_600,
        half_life_seconds=14_400,
        anchored_at=anchor,
    )
    dyn_hobby = evaluate_live_affect_state(episodes=(ep,), at=eval_at, projection=proj_hobby)
    dyn_empty = evaluate_live_affect_state(
        episodes=(ep,),
        at=eval_at,
        projection=SimpleNamespace(logical_time=eval_at, plans=(), experiences=(), world_occurrences=(), threads=()),
    )
    assert dyn_hobby.components[0].modulated_intensity_bp == dyn_empty.components[0].modulated_intensity_bp


# ---------------------------------------------------------------------------
# 3. Embodied friction: zero reply-strategy advice, structured metadata first
# ---------------------------------------------------------------------------
def test_3_embodied_friction_projects_only_objective_physical_reality_zero_reply_advice() -> None:
    now = datetime(2026, 11, 23, 11, 5, 0, tzinfo=SHANGHAI)
    world_planning = [
        {
            "world_planning": {
                "upcoming": [
                    {
                        "title": "现代文学史",
                        "status": "scheduled",
                        "starts_at": "2026-11-23T09:50:00+08:00",
                        "ends_at": "2026-11-23T11:30:00+08:00",
                    }
                ]
            }
        }
    ]
    snap = project_embodied_friction(logical_time=now, world_planning=world_planning)
    assert snap.mode == "in_class"
    assert snap.voice_inconvenient is True
    assert snap.remaining_minutes == 25
    assert snap.ends_hhmm == "11:30"
    assert snap.occupied_clause is not None
    assert "现代文学史" in snap.occupied_clause
    assert "11:30" in snap.occupied_clause
    assert "25分钟" in snap.occupied_clause

    clauses = _walking_in_life_weight(
        logical_time=now,
        world_planning=world_planning,
    )
    sched_line = next((c for c in clauses if "今日近期课表/日程：" in c), "")
    assert "现代文学史" in sched_line
    assert "距11:30下课还剩约25分钟" in sched_line

    prescriptive_banned = (
        "come_back",
        "later",
        "简短回一句",
        "丢表情",
        "想细聊可",
        "细聊可等",
        "桌肚里瞄一眼",
        "「",
        "」",
    )
    for text in (snap.occupied_clause, snap.voice_friction_note or "", sched_line):
        for bad in prescriptive_banned:
            assert bad not in text, f"prescriptive reply advice {bad!r} found in {text!r}"

    # Structured metadata routing works with zero Chinese keywords in accepted_intention
    snap_struct_class = project_embodied_friction(
        logical_time=now,
        current_activities=[{"activity_kind": "course.lecture", "location_ref": "location:room-204"}],
    )
    assert snap_struct_class.mode == "in_class"
    assert snap_struct_class.voice_inconvenient is True

    snap_struct_lib = project_embodied_friction(
        logical_time=now,
        current_activities=[{"activity_kind": "solo.reading", "location_ref": "location:main-library"}],
    )
    assert snap_struct_lib.mode == "quiet_study"
    assert snap_struct_lib.voice_inconvenient is True

    snap_struct_company = project_embodied_friction(
        logical_time=now,
        current_activities=[{"activity_kind": "open_life.abc", "participant_refs": ["agent:companion", "npc:friend-b"]}],
    )
    assert snap_struct_company.mode == "with_company"
    assert snap_struct_company.voice_inconvenient is True


# ---------------------------------------------------------------------------
# 4. Balanced memory consolidation batch (no 8/0 or 0/8 starvation)
# ---------------------------------------------------------------------------
def test_4_memory_consolidation_balanced_50_50_quota_preserves_slideout_urgency() -> None:
    self_world = [
        *[_make_candidate(f"exp:{i:03d}", ("experience",)) for i in range(480)],
        *[_make_candidate(f"pre:{i:03d}", ("prehistory",)) for i in range(241)],
    ]
    counterpart = [_make_candidate(f"fact:{i:02d}", ("fact",), subject_ref="user:primary") for i in range(38)]
    pool = [*self_world, *counterpart]

    urgent_ids = frozenset({"fact:35", "exp:470"})
    batch = balanced_memory_batch(pool, limit=8, slideout_urgent_ids=urgent_ids)
    assert len(batch) == 8
    cp_items = [c for c in batch if _is_counterpart_dyadic_candidate(c)]
    sw_items = [c for c in batch if not _is_counterpart_dyadic_candidate(c)]
    assert len(cp_items) == 4
    assert len(sw_items) == 4
    # Urgent items take slot 0 inside their respective buckets
    assert cp_items[0].candidate_id == "fact:35"
    assert sw_items[0].candidate_id == "exp:470"

    # Leftover capacity fills cleanly when one side has fewer than 4 items
    few_self_batch = balanced_memory_batch([*counterpart, self_world[0], self_world[1]], limit=8)
    assert len(few_self_batch) == 8
    assert sum(1 for c in few_self_batch if _is_counterpart_dyadic_candidate(c)) == 6
    assert sum(1 for c in few_self_batch if not _is_counterpart_dyadic_candidate(c)) == 2


# ---------------------------------------------------------------------------
# 5. Generic subject_ref routing (no hardcoded character/NPC proper names)
# ---------------------------------------------------------------------------
def test_5_generic_subject_ref_routing_replaces_hardcoded_persona_names() -> None:
    assert not hasattr(spontaneous_recall, "_NPC_ONLY_TOPIC_NAMES")
    assert not hasattr(spontaneous_recall, "_DYADIC_COUNTERPART_TOKENS")

    # Works identically for arbitrary NPC and user IDs/names never seen in code
    mats = {
        "logical_time": "2026-11-22T09:00:00Z",
        "recent_dialogue": [{"speaker": "companion", "text": "刚吃完午饭"}],
        "memory_understandings": [
            {
                "status": "active",
                "subject_ref": "npc:chen-mo",
                "facet": "relational_norms",
                "summary": "陈默排练前总习惯提前十分钟到场热身。",
            },
            {
                "status": "active",
                "subject_ref": "user:alex",
                "facet": "relational_norms",
                "summary": "聊完正事顺手互相发一句到家报平安已经成为自然习惯。",
            },
        ],
    }
    spot = extract_wave_a1_spotlight_understandings(mats)
    norms_texts = [item["text"] for item in spot.inner if item["focus_kind"] == "relational_norms"]
    assert len(norms_texts) == 1
    assert "到家报平安" in norms_texts[0]
    assert "陈默" not in norms_texts[0]

    cb = _walking_in_shared_dialogue_callback(materials=mats)
    assert cb is not None
    assert "到家报平安" in cb
    assert "陈默" not in cb

    # affect_relationship._walking_in_stage_posture routes NPC vs user via subject_ref
    posture = _walking_in_stage_posture(
        [
            {
                "status": "active",
                "subject_ref": "npc:alice",
                "facet": "subjective_relationship",
                "summary": "爱丽丝借伞总是记得第二天还。",
            },
            {
                "status": "active",
                "subject_ref": "user:alex",
                "facet": "subjective_relationship",
                "summary": "跟对方聊起书和电影时节奏一直很顺。",
            },
        ],
        companion_texts=["中午吃了碗面"],
    )
    assert posture is not None
    assert "爱丽丝" not in posture
    assert "聊起书和电影" in posture
    assert "未在聊天提过" not in posture


# ---------------------------------------------------------------------------
# 6. Strictly truthful calendar/season/time-of-day grounding (zero fake weather)
# ---------------------------------------------------------------------------
def test_6_ambient_scene_uses_truthful_calendar_time_grounding_without_fake_weather() -> None:
    assert not hasattr(fate_walking_in, "_ATMOSPHERE_BANDS")

    fabricated_terms = (
        "起风",
        "偏凉",
        "屋里开着灯",
        "亮路灯",
        "太阳毒",
        "开空调",
        "风扇",
        "闷热",
        "潮气",
        "天黑透了",
        "挺冷",
        "「",
        "」",
    )
    sample_times = [
        datetime(2026, 1, 8, 6, 30, tzinfo=SHANGHAI),
        datetime(2026, 4, 15, 10, 0, tzinfo=SHANGHAI),
        datetime(2026, 7, 22, 14, 0, tzinfo=SHANGHAI),
        datetime(2026, 9, 18, 17, 30, tzinfo=SHANGHAI),
        datetime(2026, 11, 22, 20, 30, tzinfo=SHANGHAI),
        datetime(2026, 12, 29, 23, 45, tzinfo=SHANGHAI),
    ]
    bio = {
        "season": "autumn",
        "current_residence_context_tags": ["residence:campus_dorm"],
        "settled_biographical_coordinates": [],
    }
    for dt in sample_times:
        phrase = _seasonal_sky_and_atmosphere_phrase(dt, bio)
        assert phrase is not None
        ambient = _walking_in_ambient_scene(bio, logical_time=dt)
        assert ambient is not None
        for bad in fabricated_terms:
            assert bad not in phrase, f"fabricated weather/lighting {bad!r} in {phrase!r}"
            assert bad not in ambient, f"fabricated weather/lighting {bad!r} in {ambient!r}"

    # Verify exact calendar grounding examples
    assert _seasonal_sky_and_atmosphere_phrase(datetime(2026, 11, 22, 17, 30, tzinfo=SHANGHAI), bio) == "11月下旬·深秋傍晚"
    assert _seasonal_sky_and_atmosphere_phrase(datetime(2026, 7, 15, 14, 0, tzinfo=SHANGHAI), bio) == "7月中旬·夏日午后"
    assert _seasonal_sky_and_atmosphere_phrase(datetime(2026, 11, 17, 20, 15, tzinfo=SHANGHAI), bio) == "11月中旬·深秋晚间"


# ---------------------------------------------------------------------------
# 7. Hygiene & Plugin Ownership Invariants
# ---------------------------------------------------------------------------
def test_7_slim4_context_health_zero_violations_and_plugin_module_ownership_clean() -> None:
    ownership_errors = default_plugin_registry().verify_module_ownership(REPO_ROOT)
    assert ownership_errors == []

    now = datetime(2026, 11, 22, 20, 15, tzinfo=SHANGHAI)
    ambient = _walking_in_ambient_scene(
        {"season": "autumn", "current_residence_context_tags": ["residence:campus_dorm"]},
        logical_time=now,
    )
    cue = project_living_emotion_regulation_cue(
        dim_peak={"sadness": 4_200},
        recent_self_experiences=[
            {
                "experience_id": "exp:h:1",
                "occurred_to": (now - timedelta(minutes=30)).isoformat(),
                "participant_refs": ["agent:companion", "npc:peer-1"],
                "what_happened": "一起在食堂吃晚饭聊了会近况",
            }
        ],
        logical_time=now,
    )
    gloss = _felt_affect_experiential_gloss(
        {"sadness": 4_200},
        recent_self_experiences=[
            {
                "experience_id": "exp:h:1",
                "occurred_to": (now - timedelta(minutes=30)).isoformat(),
                "participant_refs": ["agent:companion", "npc:peer-1"],
                "what_happened": "一起在食堂吃晚饭聊了会近况",
            }
        ],
        logical_time=now,
    )
    packet = {
        "inner_life_snapshot": {
            "materials": {
                "lived_moment": f"{ambient or ''}；此刻情绪余波：低落/难过(4200bp){gloss}",
            }
        },
        "current_trigger_message": {
            "current_inner_moment": f"{ambient or ''}；{cue or ''}",
            "text": "晚饭吃啥了",
        },
    }
    audit = audit_slim4_context_health(packet)
    assert audit.violations == ()
