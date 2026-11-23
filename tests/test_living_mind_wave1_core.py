from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import yaml

from companion_daemon.world_v2.affect_math import (
    FACTOR_TABLE_DIGEST,
    DecayAnchor,
    DecayProfile,
    apply_asymmetric_hysteresis_step_bp,
    decay_intensity_bp,
)
from companion_daemon.world_v2.affect_proposal_compiler import AffectProposalCompiler
from companion_daemon.world_v2.affect_target_bounds import (
    AFFECT_DIMENSIONS,
    DAY_SCALE_DECAY_DEFAULT_HALF_LIFE_SECONDS,
    DEEP_DECAY_HALF_LIFE_SECONDS,
    STANDARD_DECAY_DELAY_SECONDS,
    STANDARD_DECAY_FLOOR_BP,
    STANDARD_DECAY_HALF_LIFE_SECONDS,
    STANDARD_DECAY_SCHEMA_VERSION,
)
from companion_daemon.world_v2.character_interior.contracts import (
    FACET_NAMES,
    InnerLifeSnapshot,
    _InteriorBinding,
    _InteriorCapabilityManifest,
    _InteriorContextView,
    _InteriorFacet,
    _InteriorSourceInventoryItem,
    _canonical_json,
    _digest,
)
from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    CURRENT_INNER_MOMENT_MAX_CHARS,
    audit_slim4_context_health,
    enforce_single_place_slim4_hygiene,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    cache_ordered_inbound_material,
    compact_slim4_inbound_wire,
)
from companion_daemon.world_v2.character_interior.inbound_context_window import (
    bounded_inbound_context,
)
from companion_daemon.world_v2.character_interior.inbound_prompt import (
    _CONVERSATION_AUTHORITY,
    _CONVERSATION_FIELDS,
    conversation_atomic_slim_system_prompt,
)
from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
from companion_daemon.world_v2.character_interior.snapshot_compiler import (
    _curate_labile_interpretations,
)
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
    _INTERIOR_USER_PAYLOAD_ORDER,
    _build_proactive_qq_expressive_palette,
)
from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame
from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
from companion_daemon.world_v2.plugins.affect_relationship import (
    _AFFECT_FELT_TEXTURE_3TIER,
    _bp_intensity_label,
    _build_inner_continuity_narrative,
    _felt_affect_experiential_gloss,
    _walking_in_impression,
    compact_affect_relationship_slices,
)
from companion_daemon.world_v2.plugins.affect_relationship.walking_in import (
    project_living_emotion_regulation_cue,
)
from companion_daemon.world_v2.plugins.campus_life.embodied_friction import (
    project_somatic_rhythm_texture,
)
from companion_daemon.world_v2.private_impression_events import (
    offered_private_impression_reflection_bindings,
    select_reflection_existing_impressions,
)
from companion_daemon.world_v2.private_impression_producer import (
    compile_private_impression_reflection_capsule,
)
from companion_daemon.world_v2.schemas import (
    AffectComponentProjection,
    AffectDecayProfileProjection,
    AffectEpisodeProjection,
    AffectOrigin,
    AppraisalMeaningRef,
    EvidenceRef,
    ProjectionCursor,
    affect_decay_config_digest,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
REPO_ROOT = Path(__file__).resolve().parents[1]


# ---------------------------------------------------------------------------
# 1A. Ancient private_impressions metabolism & reflection cleanup unblinding
# ---------------------------------------------------------------------------


def test_1a_curate_labile_interpretations_recency_fade_and_near_dup_dedup() -> None:
    now = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)
    entries = [
        {
            "source_ref": "imp:fresh-1",
            "reflection_summary": "昨晚聊到杭州江边散步时他突然认真记下我喜欢桂花乌龙，心里觉得挺踏实。",
            "last_supported": (now - timedelta(days=2)).isoformat(),
            "first_seen": (now - timedelta(days=2)).isoformat(),
            "confidence_bp": 7000,
            "expiry_condition": "until_counter_evidence",
        },
        {
            "source_ref": "imp:fresh-dup",
            "reflection_summary": "昨晚聊到杭州江边散步时他认真记下了我喜欢桂花乌龙，让我心里觉得挺踏实。",
            "last_supported": (now - timedelta(days=3)).isoformat(),
            "first_seen": (now - timedelta(days=3)).isoformat(),
            "confidence_bp": 6500,
            "expiry_condition": "until_counter_evidence",
        },
        {
            "source_ref": "imp:stage-18d",
            "reflection_summary": "这段时间相处下来觉得我们之间默契比刚认识时稳了不少。",
            "last_supported": (now - timedelta(days=18)).isoformat(),
            "first_seen": (now - timedelta(days=18)).isoformat(),
            "confidence_bp": 8000,
            "expiry_condition": "until_relationship_stage_changes",
        },
        {
            "source_ref": "imp:stale-15d",
            "reflection_summary": "半个月前他忘了回复那个外卖链接，当时我有点介意。",
            "last_supported": (now - timedelta(days=15)).isoformat(),
            "first_seen": (now - timedelta(days=15)).isoformat(),
            "confidence_bp": 9500,
            "expiry_condition": "until_counter_evidence",
        },
        {
            "source_ref": "imp:stage-25d",
            "reflection_summary": "差不多一个月前觉得两人节奏有点错位，后面一直没再提过。",
            "last_supported": (now - timedelta(days=25)).isoformat(),
            "first_seen": (now - timedelta(days=25)).isoformat(),
            "confidence_bp": 9500,
            "expiry_condition": "until_relationship_stage_changes",
        },
    ]

    curated = _curate_labile_interpretations(
        entries,
        logical_time_raw=now.isoformat(),
        text_keys=("reflection_summary", "summary"),
        time_keys=("last_supported", "updated_at", "first_seen"),
        half_life_days=8.0,
        max_age_days=14.0,
        stage_change_max_age_days=21.0,
        deduplicate_near_dups=True,
        limit=10,
    )
    refs = [item["source_ref"] for item in curated]
    assert "imp:fresh-1" in refs
    assert "imp:fresh-dup" not in refs  # near-dup collapsed
    assert "imp:stage-18d" in refs  # <= 21d stage-change kept
    assert "imp:stale-15d" not in refs  # > 14d faded out
    assert "imp:stage-25d" not in refs  # > 21d stage-change faded out

    # Without opt-in max_age_days (e.g. memory_understandings), 15d+ entries stay intact
    unbounded = _curate_labile_interpretations(
        entries,
        logical_time_raw=now.isoformat(),
        text_keys=("reflection_summary", "summary"),
        time_keys=("last_supported", "updated_at", "first_seen"),
        half_life_days=10.0,
    )
    assert len(unbounded) == 5


def test_1a_inbound_window_and_walking_in_do_not_resurrect_stale_high_salience_impressions() -> None:
    now = datetime(2026, 11, 23, 14, 0, tzinfo=SHANGHAI).astimezone(UTC)
    stale_ordinary = {
        "source_ref": "imp:ancient-35d",
        "subject_ref": "user:geoff",
        "status": "active",
        "confidence_bp": 9500,
        "matters_bp": 9000,
        "expiry_condition": "until_appraisal_contradicted",
        "first_seen": (now - timedelta(days=35)).isoformat(),
        "last_supported": (now - timedelta(days=35)).isoformat(),
        "reflection_summary": "三十五天前那次没接话让我一直防着他敷衍我。",
    }
    stale_stage = {
        "source_ref": "imp:ancient-28d-stage",
        "subject_ref": "user:geoff",
        "status": "active",
        "confidence_bp": 9500,
        "expiry_condition": "until_relationship_stage_changes",
        "first_seen": (now - timedelta(days=28)).isoformat(),
        "last_supported": (now - timedelta(days=28)).isoformat(),
        "reflection_summary": "四周前觉得关系卡在礼貌客气上，怕自己太主动。",
    }
    fresh_imp = {
        "source_ref": "imp:fresh-3d",
        "subject_ref": "user:geoff",
        "status": "active",
        "confidence_bp": 7000,
        "expiry_condition": "until_counter_evidence",
        "first_seen": (now - timedelta(days=3)).isoformat(),
        "last_supported": (now - timedelta(days=3)).isoformat(),
        "reflection_summary": "前两天他记着帮我查展览时间，觉得他挺上心。",
    }

    # Direct walking_in and inner_continuity_narrative reject >14d / >21d entries
    walked = _walking_in_impression([stale_ordinary, stale_stage, fresh_imp], now)
    assert walked is not None
    assert "三十五天前" not in walked
    assert "四周前" not in walked
    assert "查展览时间" in walked

    mats_for_narrative = {
        "logical_time": now.isoformat(),
        "private_impressions": [stale_ordinary, stale_stage, fresh_imp],
    }
    narrative = _build_inner_continuity_narrative(mats_for_narrative, core_life_atlas={})
    assert "三十五天前" not in narrative
    assert "四周前" not in narrative
    assert "查展览时间" in narrative

    mats_for_compact = deepcopy(mats_for_narrative)
    compact_affect_relationship_slices(mats_for_compact)
    assert [row["source_ref"] for row in mats_for_compact["private_impressions"]] == ["imp:fresh-3d"]

    # bounded_inbound_context drops stale impressions even with high confidence_bp
    packet = {
        "inner_life_snapshot": {
            "logical_time": now.isoformat(),
            "cursor": {"logical_time": now.isoformat(), "ledger_sequence": 10},
            "materials": {
                "private_impressions": [stale_ordinary, stale_stage, fresh_imp],
                "recent_dialogue": [
                    {
                        "dialogue_id": "d1",
                        "speaker": "counterpart",
                        "text": "中午吃啥了",
                        "occurred_at": (now - timedelta(minutes=2)).isoformat(),
                        "delivery_state": "settled",
                    }
                ],
            },
        },
        "current_trigger_message": {"text": "中午吃啥了"},
    }
    bounded = bounded_inbound_context(packet)
    kept = bounded["inner_life_snapshot"]["materials"]["private_impressions"]
    assert [row["source_ref"] for row in kept] == ["imp:fresh-3d"]


def test_1a_private_impression_reflection_exposes_oldest_3_and_newest_6_in_chrono_order() -> None:
    t0 = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
    impressions = tuple(
        SimpleNamespace(
            impression_id=f"imp:{idx:02d}",
            subject_ref="user:geoff",
            status="active",
            reflection_summary=f"第 {idx} 条印象",
            confidence_bp=6500,
            first_seen=t0 + timedelta(days=idx),
            last_supported=t0 + timedelta(days=idx),
            expiry_condition="until_counter_evidence",
            interpretation_refs=(f"appraisal:app:{idx}:h1",),
            origin=SimpleNamespace(accepted_event_ref=f"event:imp:{idx:02d}"),
        )
        for idx in range(12)
    )
    selected = select_reflection_existing_impressions(impressions)
    assert [item.impression_id for item in selected] == [
        "imp:00",
        "imp:01",
        "imp:02",
        "imp:06",
        "imp:07",
        "imp:08",
        "imp:09",
        "imp:10",
        "imp:11",
    ]
    # Small lists (<=9) return all without duplicates
    assert [item.impression_id for item in select_reflection_existing_impressions(impressions[:7])] == [
        f"imp:{idx:02d}" for idx in range(7)
    ]

    anchor_appraisal = SimpleNamespace(
        appraisal_id="app:anchor",
        subject_ref="user:geoff",
        status="active",
        source_cluster_ref="cluster:1",
        confidence_bp=7000,
        hypotheses=(
            SimpleNamespace(
                hypothesis_id="h1",
                meaning="刚才聊得挺开心",
                attribution="counterpart",
                severity=3000,
                weight_bp=7000,
            ),
        ),
        origin=SimpleNamespace(
            accepted_event_ref="event:app:anchor",
            change_id="chg:app:anchor",
            transition_id="tr:app:anchor",
        ),
    )
    projection = SimpleNamespace(
        world_revision=50,
        deliberation_revision=20,
        ledger_sequence=200,
        logical_time=t0 + timedelta(days=40),
        appraisals=(anchor_appraisal,),
        character_core=None,
        relationship_states=(),
        affect_episodes=(),
        experiences=(),
        private_impressions=impressions,
    )
    bindings = offered_private_impression_reflection_bindings(projection, appraisal=anchor_appraisal)
    existing_refs = [b.source_ref for b in bindings if b.source_kind == "existing_impression"]
    assert existing_refs == [
        "private-impression:imp:00",
        "private-impression:imp:01",
        "private-impression:imp:02",
        "private-impression:imp:06",
        "private-impression:imp:07",
        "private-impression:imp:08",
        "private-impression:imp:09",
        "private-impression:imp:10",
        "private-impression:imp:11",
    ]

    capsule = compile_private_impression_reflection_capsule(
        projection=projection,
        appraisal=anchor_appraisal,
        identity_frame=CompanionIdentityFrame(
            companion_name="沈知栀",
            counterpart_name="Geoff",
        ),
        world_id="world:test:wave1",
    )
    cap_existing_refs = [
        item.source_ref for item in capsule.sources if item.source_kind == "existing_impression"
    ]
    assert cap_existing_refs == existing_refs


# ---------------------------------------------------------------------------
# 1B & 1D. Prompt symmetry, neutral outreach_urge, proactive photo hints, no hardcoded photo:false
# ---------------------------------------------------------------------------


def _stub_snapshot(
    *,
    logical_time: datetime,
    materials: dict[str, object] | None = None,
    source_refs: tuple[str, ...] = ("core:companion",),
) -> InnerLifeSnapshot:
    mats = {
        "stable_self": [{"text": "普通女生，过着自己的日常。", "source_ref": "core:companion"}],
        **(materials or {}),
    }
    inv_items: list[_InteriorSourceInventoryItem] = []
    seen_coords: set[tuple[str, str]] = set()
    for scope, value in mats.items():
        rows = value.get("items") if isinstance(value, dict) else value
        if isinstance(rows, list):
            for row in rows:
                if isinstance(row, dict) and isinstance(row.get("source_ref"), str):
                    coord = (row["source_ref"], scope)
                    if coord not in seen_coords:
                        seen_coords.add(coord)
                        inv_items.append(
                            _InteriorSourceInventoryItem(
                                source_ref=row["source_ref"],
                                scope=scope,
                                content_hash=_digest(row),
                            )
                        )
    for ref in source_refs:
        if not any(it.source_ref == ref for it in inv_items):
            inv_items.append(
                _InteriorSourceInventoryItem(
                    source_ref=ref,
                    scope="stable_self" if ref == "core:companion" else "world_event",
                    content_hash=_digest({"ref": ref}),
                )
            )
    inv = tuple(inv_items)
    return InnerLifeSnapshot.create(
        availability="available",
        world_id="world:test:prompts",
        actor_ref="actor:companion",
        cursor=ProjectionCursor(world_revision=5, deliberation_revision=2, ledger_sequence=20),
        logical_time=logical_time,
        situation=_InteriorContextView(
            availability="available",
            payload_json=_canonical_json({"activity": "在书桌前歇会儿"}),
            source_refs=("core:companion",),
            content_hash=_digest({"activity": "在书桌前歇会儿"}),
        ),
        continuity=_InteriorContextView(
            availability="available",
            payload_json=_canonical_json({"summary": "日常平稳"}),
            source_refs=("core:companion",),
            content_hash=_digest({"summary": "日常平稳"}),
        ),
        facet_views=tuple(
            _InteriorFacet(
                name=name,
                availability="available",
                payload_json=_canonical_json({"summary": name}),
                source_refs=("core:companion",),
                content_hash=_digest({"summary": name}),
            )
            for name in FACET_NAMES
        ),
        materials=mats,
        source_refs=tuple(item.source_ref for item in inv),
        source_inventory=inv,
        viewer_scope=_InteriorBinding.available("character_interior:actor:companion"),
        privacy_scope=_InteriorBinding.available("private"),
        capability_scope=_InteriorBinding.available("character_interior"),
        context_compiler=_InteriorBinding.available("test-context.1"),
        snapshot_compiler=_InteriorBinding.available("test-snapshot.1"),
        truncation=_InteriorBinding.available({"truncated": False}),
    )


def test_1b_1c4_1d_prompts_character_yaml_and_proactive_photo_palette() -> None:
    t0 = datetime(2026, 11, 23, 11, 0, tzinfo=UTC)

    class _DummyModel:
        supports_required_tool_choice = True

        async def complete(self, messages, *, temperature=0.8):
            del messages, temperature
            return "{}"

    faculty = StructuredCharacterRoleFaculty(
        model=_DummyModel(),
        model_id="deepseek-chat",
        reference_wire=True,
        character_disposition={"character_name": "沈知栀"},
    )

    # 1. world_stimulus_appraisal: no positive delta suppression, symmetric 500/1800/4500/6800,
    # full 14-dim affect symmetry, and neutral outreach_urge
    wsa_cap = {
        "contract": "character-interior-world-stimulus-capability.1",
        "process_kind": "settled_world_appraisal",
        "stimulus_kind": "settled_world_occurrence",
        "source_event": {"event_id": "event:occ:1", "event_type": "WorldOccurrenceSettled"},
        "result_choices": ["no_change", "activate"],
        "relationship_subject_refs": ["user:primary"],
        "active_affect_heads": [],
        "affect_target_lower_bounds": {"bounds": []},
    }
    wsa_req = _InteriorRoleRequest(
        inner_turn_id="turn:wsa:1",
        phase="experience",
        subject_ref="opp:wsa:1",
        trigger_ref="event:occ:1",
        purpose="world_stimulus_appraisal",
        context_note="wsa",
        subject_source_refs=("event:occ:1",),
        capability_manifest=_InteriorCapabilityManifest(
            capability_ref="cap:wsa:1",
            capability_kind="world_stimulus_appraisal",
            payload_json=_canonical_json(wsa_cap),
            payload_hash="sha256:" + _digest(wsa_cap),
            source_refs=("event:occ:1",),
        ),
        snapshot=_stub_snapshot(logical_time=t0, source_refs=("event:occ:1",)),
    )
    wsa_msgs, _, _ = faculty._prepare_request(wsa_req, contract=faculty._resolve_contract(wsa_req))
    wsa_sys = wsa_msgs[0]["content"]
    wsa_user = json.loads(wsa_msgs[1]["content"])
    wsa_inst = wsa_user["reflection_scope"]["instruction"]
    assert "重复累加正数" not in wsa_sys
    assert "joy" in wsa_sys and "warmth" in wsa_sys and "0..10000" in wsa_sys
    assert "500 / 1800 / 4500 / 6800" in wsa_inst
    assert "不必为了汇报日常或维持联系去打扰对方" not in wsa_inst
    assert "不必刻意克制" in wsa_inst

    # 2. external_perception_attention: neutral outreach_urge
    ext_cap = {"deployment_mode": "live", "candidates": []}
    ext_req = _InteriorRoleRequest(
        inner_turn_id="turn:ext:1",
        phase="consider",
        subject_ref="opp:ext:1",
        trigger_ref="attempt:ext:1",
        purpose="external_perception_attention",
        context_note="ext",
        subject_source_refs=("core:companion",),
        capability_manifest=_InteriorCapabilityManifest(
            capability_ref="cap:ext:1",
            capability_kind="external_perception_attention",
            payload_json=_canonical_json(ext_cap),
            payload_hash="sha256:" + _digest(ext_cap),
            source_refs=("core:companion",),
        ),
        snapshot=_stub_snapshot(logical_time=t0),
    )
    ext_msgs, _, _ = faculty._prepare_request(ext_req, contract=faculty._resolve_contract(ext_req))
    ext_inst = json.loads(ext_msgs[1]["content"])["purpose_instruction"]
    assert "大部分内容看过笑过就过去" not in ext_inst
    assert "不必刻意克制" in ext_inst

    # 3. private_impression_reflection: neutral outreach_urge + symmetric ladder
    pi_cap = {
        "short_tokens": ["a1"],
        "anchor_short_tokens": ["a1"],
        "existing_impression_short_tokens": [],
        "expiry_conditions": ["until_counter_evidence"],
        "token_map": {"a1": "appraisal:1"},
        "anchor_source_refs": ["appraisal:1"],
        "reflection_sources": [],
    }
    pi_req = _InteriorRoleRequest(
        inner_turn_id="turn:pi:1",
        phase="experience",
        subject_ref="opp:pi:1",
        trigger_ref="event:app:1",
        purpose="private_impression_reflection",
        context_note="pi",
        subject_source_refs=("core:companion",),
        capability_manifest=_InteriorCapabilityManifest(
            capability_ref="cap:pi:1",
            capability_kind="private_impression_reflection",
            payload_json=_canonical_json(pi_cap),
            payload_hash="sha256:" + _digest(pi_cap),
            source_refs=("core:companion",),
        ),
        snapshot=_stub_snapshot(logical_time=t0),
    )
    pi_msgs, _, _ = faculty._prepare_request(pi_req, contract=faculty._resolve_contract(pi_req))
    pi_inst = json.loads(pi_msgs[1]["content"])["purpose_instruction"]
    assert "完全不必联系对方" not in pi_inst
    assert "不必刻意克制" in pi_inst
    assert "500 / 1800 / 4500 / 6800" in pi_inst

    # 4. proactive_contact: symmetric relationship scale + live shareable photo hints in volatile palette
    pro_caps = {
        **QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
        "media_request_mode": "candidate_only",
    }
    moments = {
        "source_refs": ["exp:sunset:1", "exp:old:1"],
        "items": [
            {
                "candidate_id": "cand:sunset:1",
                "photo_in_hand": True,
                "caption": "操场看台边的橘色晚霞",
                "source_ref": "exp:sunset:1",
            },
            {
                "candidate_id": "cand:expired:1",
                "photo_in_hand": False,
                "hold_reason": "expired",
                "caption": "已过期照片不应出现",
                "source_ref": "exp:old:1",
            },
        ]
    }
    direct_palette = _build_proactive_qq_expressive_palette(
        pro_caps, rotation_seed="seed-1", moments_i_can_share=moments
    )
    assert direct_palette is not None
    assert "手头可分享画面" in direct_palette
    assert "操场看台边的橘色晚霞" in direct_palette
    assert "已过期照片不应出现" not in direct_palette

    pro_cap = {
        "contract": "character-interior-proactive-capability.1",
        "expression_capabilities": pro_caps,
        "source_opportunity": {"source_kind": "spontaneous_contact", "opportunity_id": "opp:1"},
        "target_ref": "user:primary",
    }
    pro_req = _InteriorRoleRequest(
        inner_turn_id="turn:pro:1",
        phase="consider",
        subject_ref="opp:pro:1",
        trigger_ref="event:pro:1",
        purpose="proactive_contact",
        context_note="proactive",
        subject_source_refs=("core:companion",),
        capability_manifest=_InteriorCapabilityManifest(
            capability_ref="cap:pro:1",
            capability_kind="proactive_contact",
            payload_json=_canonical_json(pro_cap),
            payload_hash="sha256:" + _digest(pro_cap),
            source_refs=("core:companion",),
        ),
        snapshot=_stub_snapshot(
            logical_time=t0,
            materials={"moments_i_can_share": moments},
            source_refs=("exp:sunset:1", "exp:old:1"),
        ),
    )
    pro_msgs, _, _ = faculty._prepare_request(pro_req, contract=faculty._resolve_contract(pro_req))
    pro_payload = json.loads(pro_msgs[1]["content"])
    assert "500 / 1800 / 4500 / 6800" in pro_payload["purpose_instruction"]
    assert "操场看台边的橘色晚霞" in pro_payload["qq_expressive_palette"]
    # Volatile palette MUST sit strictly after inner_life_snapshot
    assert _INTERIOR_USER_PAYLOAD_ORDER.index("qq_expressive_palette") > _INTERIOR_USER_PAYLOAD_ORDER.index("inner_life_snapshot")
    pro_keys = list(pro_payload.keys())
    assert pro_keys.index("qq_expressive_palette") > pro_keys.index("inner_life_snapshot")

    # 5. inbound_prompt.py: symmetric scale, 14-dim full range, no hardcoded "photo":false in skeleton, within budgets
    inbound_sys = conversation_atomic_slim_system_prompt(
        identity_instruction="沈知栀角色身份。",
        recall_available=True,
        private_cognition_scope=True,
        media_request_available=True,
    )
    assert "500/1800/4500/6800" in inbound_sys
    assert "正负向同等用满 0..10000 区间" in inbound_sys
    assert '"photo":false' not in inbound_sys
    assert "photo 可选" in inbound_sys
    assert "photo, later" in inbound_sys
    assert "「" not in inbound_sys and "」" not in inbound_sys
    assert len(_CONVERSATION_AUTHORITY) <= 1_550
    assert len(_CONVERSATION_FIELDS) <= 2_550
    assert len(_CONVERSATION_AUTHORITY) + len(_CONVERSATION_FIELDS) <= 4_050

    # 6. configs/character.yaml: de-blunted full emotional range, zero examples/style_rules/frozen anchors
    cfg = yaml.safe_load((REPO_ROOT / "configs" / "character.yaml").read_text(encoding="utf-8"))
    personality = str(cfg.get("personality") or "")
    assert "真遇到不舒服或被敷衍的事才会有脾气" not in personality
    assert "开心雀跃" in personality and "脆弱" in personality
    assert cfg.get("speech_examples") == []
    assert cfg.get("style_rules") == []
    assert "二十岁女生" not in personality


# ---------------------------------------------------------------------------
# 1C-1 & 1C-2. Symmetric affect math, replay safety, update half-life, 3-tier 14-dim texture
# ---------------------------------------------------------------------------


def test_1c_affect_math_replay_safety_symmetric_positive_rise_and_update_half_life() -> None:
    t0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)

    # Legacy replay math bit-for-bit intact
    assert FACTOR_TABLE_DIGEST == "6a3abe39937394f738dcd1563189086020127b7e1e7189868c84ae3f890ee49f"
    assert (
        decay_intensity_bp(
            DecayAnchor(intensity_bp=6_000, anchored_at=t0, baseline_bp=0, residue_bp=500),
            DecayProfile(half_life_seconds=3_600, floor_bp=500),
            t0 + timedelta(hours=1),
        )
        == 3_250
    )

    # Legacy default (allow_full_positive_rise=False) preserves exact damped single-shot positive rise
    legacy_warm = apply_asymmetric_hysteresis_step_bp(
        dimension="warmth",
        current_bp=1_000,
        proposed_target_bp=6_000,
        positive_micro_interactions=1,
    )
    assert legacy_warm == 4_750

    # Opt-in symmetric new-proposal path allows full rise across all 4 positive dims without halving > +2500
    for pos_dim in ("warmth", "joy", "relief", "curiosity"):
        full_rise = apply_asymmetric_hysteresis_step_bp(
            dimension=pos_dim,
            current_bp=1_000,
            proposed_target_bp=6_800,
            positive_micro_interactions=1,
            allow_full_positive_rise=True,
        )
        assert full_rise == 6_800

    # AffectProposalCompiler._compile_explicit_update forwards dimension to select_decay_half_life
    def _compile_update_half_life(dimension: str, target_bp: int) -> int:
        prof = AffectDecayProfileProjection(
            half_life_seconds=STANDARD_DECAY_HALF_LIFE_SECONDS,
            floor_bp=STANDARD_DECAY_FLOOR_BP,
            delay_seconds=STANDARD_DECAY_DELAY_SECONDS,
            config_version=STANDARD_DECAY_SCHEMA_VERSION,
            config_digest=affect_decay_config_digest(
                kind="exponential_half_life",
                half_life_seconds=STANDARD_DECAY_HALF_LIFE_SECONDS,
                floor_bp=STANDARD_DECAY_FLOOR_BP,
                delay_seconds=STANDARD_DECAY_DELAY_SECONDS,
                config_version=STANDARD_DECAY_SCHEMA_VERSION,
            ),
        )
        comp = AffectComponentProjection(
            component_id=f"comp:{dimension}:1",
            dimension=dimension,  # type: ignore[arg-type]
            source_cluster_ref="cluster:test",
            appraisal_refs=(
                AppraisalMeaningRef(
                    appraisal_id="app:1",
                    hypothesis_id="h1",
                    source_cluster_ref="cluster:test",
                    accepted_change_id="chg:1",
                    accepted_transition_id="tr:1",
                ),
            ),
            intensity_bp=2_000,
            decay_anchor_intensity_bp=2_000,
            opened_at=t0,
            decay_anchor_at=t0,
            decay_not_before=t0 + timedelta(seconds=STANDARD_DECAY_DELAY_SECONDS),
            last_stimulus_at=t0,
            last_updated_at=t0,
            decay_profile=prof,
            residue_bp=500,
        )
        episode = AffectEpisodeProjection(
            episode_id=f"ep:{dimension}:1",
            entity_revision=1,
            origin=AffectOrigin(
                change_id="chg:open:1",
                transition_id="tr:open:1",
                policy_refs=("policy:affect.1",),
                matrix_catalog_version="affect-matrix.1",
                accepted_event_ref="event:open:1",
            ),
            components=(comp,),
            evidence_refs=(
                EvidenceRef(
                    ref_id="obs:1",
                    evidence_type="observed_message",
                    claim_purpose="private_hypothesis",
                    source_world_revision=1,
                    immutable_hash="a" * 64,
                ),
            ),
            opened_at=t0,
            updated_at=t0,
            status="active",
        )
        compiler = AffectProposalCompiler(ledger=SimpleNamespace(world_id="world:test:aff"))
        raw_change = {
            "component_targets": [
                {
                    "component_id": comp.component_id,
                    "dimension": dimension,
                    "target_intensity_bp": target_bp,
                }
            ]
        }
        change = SimpleNamespace(
            change_id="chg:upd:1",
            payload=SimpleNamespace(value=lambda: raw_change, payload_hash="sha256:" + "b" * 64),
        )
        authority = SimpleNamespace(
            audit=SimpleNamespace(
                proposal_id="prop:src:1",
                event_ref="event:src:1",
                event_payload_hash="c" * 64,
                model_result_ref="mr:1",
                capsule_id="d" * 64,
            )
        )
        projection = SimpleNamespace(
            logical_time=t0 + timedelta(minutes=5),
            world_revision=2,
            affect_baselines=(),
            affect_episodes=(episode,),
        )
        compiled = compiler._compile_explicit_update(  # noqa: SLF001
            authority=authority,
            change=change,
            projection=projection,
            episode=episode,
            evidence=episode.evidence_refs,
            meanings=(
                AppraisalMeaningRef(
                    appraisal_id="app:2",
                    hypothesis_id="h2",
                    source_cluster_ref="cluster:test",
                    accepted_change_id="chg:2",
                    accepted_transition_id="tr:2",
                ),
            ),
            cluster="cluster:test",
            identity_world_revision=2,
        )
        payload = json.loads(compiled.proposed_mutation.payload_json)
        return int(payload["component_updates"][0]["updated_component"]["decay_profile"]["half_life_seconds"])

    # Heart-worry dim escalated to 6500bp gets day-scale half-life (129600s), not 43200s
    assert _compile_update_half_life("hurt", 6_500) == DAY_SCALE_DECAY_DEFAULT_HALF_LIFE_SECONDS
    # Positive joy at 6500bp uses deep 12h half-life (43200s)
    assert _compile_update_half_life("joy", 6_500) == DEEP_DECAY_HALF_LIFE_SECONDS


def test_1c_three_tier_14_dim_felt_texture_symmetric_regulation_and_bp_labels() -> None:
    assert set(_AFFECT_FELT_TEXTURE_3TIER) == set(AFFECT_DIMENSIONS)
    for dim in AFFECT_DIMENSIONS:
        subtle, vivid, intense = _AFFECT_FELT_TEXTURE_3TIER[dim]
        assert len({subtle, vivid, intense}) == 3
        for phrase in (subtle, vivid, intense):
            assert phrase and "「" not in phrase and "」" not in phrase
            for melodrama in ("太阳穴", "温水泡开", "飘起来", "硌得慌", "细弦"):
                assert melodrama not in phrase

        g_sub = _felt_affect_experiential_gloss({dim: 2_000})
        g_viv = _felt_affect_experiential_gloss({dim: 4_800})
        g_int = _felt_affect_experiential_gloss({dim: 7_200})
        assert subtle in g_sub
        assert vivid in g_viv
        assert intense in g_int
        assert len({g_sub, g_viv, g_int}) == 3

    # _bp_intensity_label distinguishes 4200+ / 6500+ / 8000+ without flattening
    assert _bp_intensity_label("3800") == "有些明显"
    assert _bp_intensity_label("4200") == "较明显"
    assert _bp_intensity_label("6499") == "较明显"
    assert _bp_intensity_label("6500") == "偏高"
    assert _bp_intensity_label("7200") == "偏高"
    assert _bp_intensity_label("8500") == "很强"

    # project_living_emotion_regulation_cue works symmetrically for positive affect (no neg_peak < 1500 abort)
    day_at = datetime(2026, 11, 23, 15, 0, tzinfo=SHANGHAI).astimezone(UTC)
    late_at = datetime(2026, 11, 23, 1, 20, tzinfo=SHANGHAI).astimezone(UTC)

    pos_sleep = project_living_emotion_regulation_cue(
        dim_peak={"joy": 5_000},
        recently_ended_activities=[
            {
                "activity_id": "act:sleep:pos",
                "activity_kind": "night_rest",
                "ended_at": (day_at - timedelta(hours=1)).isoformat(),
                "summary": "睡得挺沉",
            }
        ],
        logical_time=day_at,
    )
    assert pos_sleep == "刚睡过一觉"

    pos_social = project_living_emotion_regulation_cue(
        dim_peak={"warmth": 4_600},
        recent_self_experiences=[
            {
                "experience_id": "exp:npc:pos",
                "occurred_to": (day_at - timedelta(hours=1)).isoformat(),
                "participant_refs": ["agent:companion", "npc:lin-wan"],
                "what_happened": "和林晚逛完书店喝桂花乌龙",
            }
        ],
        logical_time=day_at,
    )
    assert pos_social is not None and "林晚" in pos_social

    pos_solo = project_living_emotion_regulation_cue(
        dim_peak={"joy": 5_200},
        recent_self_experiences=[
            {
                "experience_id": "exp:solo:pos",
                "occurred_to": (day_at - timedelta(hours=1)).isoformat(),
                "participant_refs": ["agent:companion"],
                "what_happened": "顺手在旧书摊淘到初版诗集",
            }
        ],
        logical_time=day_at,
    )
    assert pos_solo is not None and "初版诗集" in pos_solo

    pos_night = project_living_emotion_regulation_cue(
        dim_peak={"warmth": 3_800},
        logical_time=late_at,
    )
    assert pos_night == "眼下夜深还没睡"

    # Zero fabricated cue during daytime with no committed evidence
    assert project_living_emotion_regulation_cue(dim_peak={"joy": 5_000}, logical_time=day_at) is None


# ---------------------------------------------------------------------------
# 1C-3. Pure read-only 48-72h somatic/energy/rhythm projection + volatile-tail-only
# ---------------------------------------------------------------------------


def test_1c3_somatic_rhythm_bidirectional_and_volatile_tail_only_under_520_chars() -> None:
    # 1. Ordinary Tuesday afternoon with no stressors/deficit stays crisp (None)
    tue_day = datetime(2026, 11, 24, 14, 30, tzinfo=SHANGHAI).astimezone(UTC)
    ordinary = project_somatic_rhythm_texture(logical_time=tue_day)
    assert ordinary.rendered_clause is None

    # 2. Disturbed sleep via _SLEEP_NEGATION_MARKERS + multi-stressor 48-72h strain
    strain = project_somatic_rhythm_texture(
        logical_time=tue_day,
        recent_self_experiences=[
            {
                "experience_id": "exp:insomnia",
                "occurred_to": (tue_day - timedelta(hours=8)).isoformat(),
                "what_happened": "昨晚失眠翻到三点多才迷糊过去",
            },
            {
                "experience_id": "exp:conflict:1",
                "occurred_to": (tue_day - timedelta(hours=20)).isoformat(),
                "what_happened": "跟社团负责人在群里拌嘴闹得挺糟心",
            },
            {
                "experience_id": "exp:conflict:2",
                "occurred_to": (tue_day - timedelta(hours=40)).isoformat(),
                "what_happened": "被导师临时打回稿子，心里挺委屈",
            },
        ],
        affect=[
            {
                "status": "active",
                "opened_at": (tue_day - timedelta(hours=24)).isoformat(),
                "components": [{"dimension": "anxiety", "intensity_bp": 4_800}],
            }
        ],
    )
    assert strain.sleep_note is not None and "睡眠" in strain.sleep_note
    assert strain.cumulative_load_note is not None
    assert "精力充沛" not in strain.cumulative_load_note
    assert strain.rendered_clause is not None and strain.rendered_clause.startswith("此刻身心底色：")

    # 3. Restorative pleasant streak (bidirectional counterpart)
    restorative = project_somatic_rhythm_texture(
        logical_time=tue_day,
        recently_ended_activities=[
            {
                "activity_kind": "night_rest",
                "status": "completed",
                "ended_at": (tue_day - timedelta(hours=6)).isoformat(),
                "summary": "一觉睡到自然醒",
            }
        ],
        recent_self_experiences=[
            {
                "experience_id": "exp:good:1",
                "occurred_to": (tue_day - timedelta(hours=5)).isoformat(),
                "what_happened": "在梧桐道散步拍到很满意的一卷胶片",
            },
            {
                "experience_id": "exp:good:2",
                "occurred_to": (tue_day - timedelta(hours=26)).isoformat(),
                "what_happened": "跟室友去吃了顿热腾腾的牛肉面",
            },
        ],
        affect=[
            {
                "status": "active",
                "opened_at": (tue_day - timedelta(hours=4)).isoformat(),
                "components": [
                    {"dimension": "joy", "intensity_bp": 5_400},
                    {"dimension": "warmth", "intensity_bp": 4_600},
                ],
            }
        ],
    )
    assert restorative.sleep_note is None
    assert restorative.cumulative_load_note is not None and "精力充沛" in restorative.cumulative_load_note
    assert restorative.rendered_clause is not None

    # 4. Natural circadian / time-of-week textures (Fri evening, Sun night, early morning, late night)
    fri_eve = datetime(2026, 11, 20, 19, 30, tzinfo=SHANGHAI).astimezone(UTC)
    sun_night = datetime(2026, 11, 22, 21, 30, tzinfo=SHANGHAI).astimezone(UTC)
    early_am = datetime(2026, 11, 24, 6, 45, tzinfo=SHANGHAI).astimezone(UTC)
    late_night = datetime(2026, 11, 24, 1, 15, tzinfo=SHANGHAI).astimezone(UTC)
    assert "周五" in (project_somatic_rhythm_texture(logical_time=fri_eve).circadian_week_note or "")
    assert "周日" in (project_somatic_rhythm_texture(logical_time=sun_night).circadian_week_note or "")
    assert "清晨" in (project_somatic_rhythm_texture(logical_time=early_am).circadian_week_note or "")
    assert "深夜" in (project_somatic_rhythm_texture(logical_time=late_night).circadian_week_note or "")

    # 5. End-to-end volatile-tail-only surfacing & slim4 <= 520 chars health audit
    packet = {
        "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
        "inner_life_snapshot": {
            "logical_time": late_night.isoformat(),
            "cursor": {"logical_time": late_night.isoformat(), "ledger_sequence": 42},
            "materials": {
                "stable_self": [{"text": "沈知栀，喜欢读书与胶片摄影。", "source_ref": "core:1"}],
                "lived_moment": "眼前环境余光：宿舍台灯亮着，窗外风很静。",
                "recent_self_experiences": [
                    {
                        "experience_id": "exp:stayup",
                        "occurred_to": (late_night - timedelta(hours=3)).isoformat(),
                        "what_happened": "今晚熬夜整理底片有点困",
                    }
                ],
                "recent_dialogue": [
                    {
                        "dialogue_id": "d1",
                        "speaker": "counterpart",
                        "text": "还没睡啊",
                        "occurred_at": (late_night - timedelta(minutes=1)).isoformat(),
                        "delivery_state": "settled",
                    }
                ],
            },
        },
        "current_trigger_message": {"text": "还没睡啊"},
    }
    bounded = bounded_inbound_context(packet)
    # Static prefix materials.lived_moment MUST NOT receive dynamic somatic/hourly cue!
    assert "此刻身心底色：" not in str(bounded["inner_life_snapshot"]["materials"].get("lived_moment") or "")
    # Volatile current_trigger_message.current_inner_moment receives it!
    cur_im = str(bounded["current_trigger_message"].get("current_inner_moment") or "")
    assert "此刻身心底色：" in cur_im
    assert len(cur_im) <= CURRENT_INNER_MOMENT_MAX_CHARS

    # Full slim4 compaction + hygiene audit stays 0 violations & <= 520 chars
    slim_view = enforce_single_place_slim4_hygiene(
        compact_slim4_inbound_wire(cache_ordered_inbound_material(bounded))
    )
    audit = audit_slim4_context_health(slim_view)
    assert audit.violations == ()
    assert audit.current_inner_moment_chars <= CURRENT_INNER_MOMENT_MAX_CHARS


# ---------------------------------------------------------------------------
# Wave 1.1 Surgical Fixes: slim4 us_deltas preservation, Attempt-0 coercions,
# outer plan_response hoist, and decaying affect KV prefix ordering
# ---------------------------------------------------------------------------


def test_wave1_1_slim4_preserves_us_deltas_and_accepts_delta_aliases_losslessly() -> None:
    import pytest
    from companion_daemon.world_v2.character_interior.inbound_author_transport import (
        _parse_combined,
    )
    from companion_daemon.world_v2.character_interior.inbound_tool_contract import (
        expand_atomic_slim_payload,
    )

    # 1. Primary us_deltas survives expand_atomic_slim_payload AND downstream _parse_combined (never zeroed!)
    wire = {
        "result_kind": "decision",
        "payload_json": json.dumps(
            {
                "my_state": "心里一暖，防备松了一点",
                "my_stance": "顺着聊两句",
                "messages": ["你还真记着这事啊"],
                "world_claims": [],
                "about_us": "觉得他靠谱了点，防备松了些",
                "why_us": "顺手记着我前两天提过的小事",
                "us_deltas": {"trust_bp": 150, "closeness_bp": 120},
            },
            ensure_ascii=False,
        ),
    }
    expanded = expand_atomic_slim_payload(
        wire, recall_allowed=True, allow_nontext=True, require_media_choice=True
    )
    rel_sig = expanded["appraisal_draft"]["relationship_signal"]
    assert rel_sig["signal_code"] == "觉得他靠谱了点，防备松了些"
    assert rel_sig["suggested_deltas"]["trust_bp"] == 150
    assert rel_sig["suggested_deltas"]["closeness_bp"] == 120
    assert rel_sig["suggested_deltas"]["respect_bp"] == 0

    # Downstream _parse_combined (which receives already-expanded JSON) MUST preserve the non-zero deltas!
    inner_only = {k: v for k, v in expanded.items() if k != "result_kind"}
    combined = _parse_combined(json.dumps(inner_only, ensure_ascii=False))
    assert combined["appraisal_draft"]["relationship_signal"]["suggested_deltas"]["trust_bp"] == 150
    assert combined["appraisal_draft"]["relationship_signal"]["suggested_deltas"]["closeness_bp"] == 120

    # 2. Lossless format aliases suggested_deltas / deltas and pure signed ASCII int strings work cleanly
    for alias_key, raw_deltas in (
        ("suggested_deltas", {"trust_bp": "+140", "mutuality_bp": 90}),
        ("deltas", {"closeness_bp": "110", "reliability_bp": "-40"}),
    ):
        alias_wire = {
            "result_kind": "decision",
            "payload_json": json.dumps(
                {
                    "my_state": "心里有点触动",
                    "my_stance": "自然接住",
                    "messages": ["嗯 知道了"],
                    "world_claims": [],
                    "about_us": "这段相处比之前自在",
                    "why_us": "回得认真没敷衍",
                    alias_key: raw_deltas,
                },
                ensure_ascii=False,
            ),
        }
        exp_alias = expand_atomic_slim_payload(
            alias_wire, recall_allowed=False, allow_nontext=True
        )
        sd = exp_alias["appraisal_draft"]["relationship_signal"]["suggested_deltas"]
        if alias_key == "suggested_deltas":
            assert sd["trust_bp"] == 140 and sd["mutuality_bp"] == 90
        else:
            assert sd["closeness_bp"] == 110 and sd["reliability_bp"] == -40

    # 3. Conflicting aliases, unknown axis names, booleans, floats, and prose strings still fail loudly
    for bad_payload in (
        {
            "my_state": "嗯",
            "messages": ["好"],
            "about_us": "a",
            "why_us": "b",
            "us_deltas": {"trust_bp": 100},
            "deltas": {"trust_bp": 200},
        },
        {
            "my_state": "嗯",
            "messages": ["好"],
            "about_us": "a",
            "why_us": "b",
            "suggested_deltas": {"unknown_axis": 100},
        },
        {
            "my_state": "嗯",
            "messages": ["好"],
            "about_us": "a",
            "why_us": "b",
            "us_deltas": {"trust_bp": "120.5"},
        },
        {
            "my_state": "嗯",
            "messages": ["好"],
            "about_us": "a",
            "why_us": "b",
            "us_deltas": {"trust_bp": True},
        },
    ):
        with pytest.raises(ValueError):
            expand_atomic_slim_payload(
                {
                    "result_kind": "decision",
                    "payload_json": json.dumps(bad_payload, ensure_ascii=False),
                },
                recall_allowed=False,
                allow_nontext=True,
            )

    # 4. inbound_prompt.py explicitly shows compact us_deltas object syntax within KV budgets
    inbound_sys = conversation_atomic_slim_system_prompt(
        identity_instruction="沈知栀角色身份。",
        recall_available=True,
        private_cognition_scope=True,
        media_request_available=True,
    )
    assert '{"trust_bp":120,"closeness_bp":100}' in inbound_sys
    assert len(_CONVERSATION_AUTHORITY) <= 1_550
    assert len(_CONVERSATION_FIELDS) <= 2_550
    assert len(_CONVERSATION_AUTHORITY) + len(_CONVERSATION_FIELDS) <= 4_050


def test_wave1_1_slim4_attempt0_coercions_for_affect_intensity_and_outer_plan_response() -> None:
    import pytest
    from companion_daemon.world_v2.character_interior.inbound_tool_contract import (
        expand_atomic_slim_payload,
    )

    # 1. intensity_bp alias + ASCII numeric string "5600" -> integer target_intensity_bp: 5600
    affect_wire = {
        "result_kind": "decision",
        "payload_json": json.dumps(
            {
                "my_state": "松了口气，心里踏实不少",
                "my_stance": "轻快回一句",
                "messages": ["那就好 吓我一跳"],
                "world_claims": [],
                "affect": "update",
                "episode_id": "affect:compiled:ep1",
                "components": [
                    {
                        "component_id": "component:relief:compiled:c1",
                        "dimension": "relief",
                        "intensity_bp": "5600",
                    }
                ],
            },
            ensure_ascii=False,
        ),
    }
    expanded_aff = expand_atomic_slim_payload(
        affect_wire, recall_allowed=True, allow_nontext=True, require_media_choice=True
    )
    comps = expanded_aff["appraisal_draft"]["components"]
    assert expanded_aff["appraisal_draft"]["affect"] == "update"
    assert comps == [
        {
            "component_id": "component:relief:compiled:c1",
            "dimension": "relief",
            "target_intensity_bp": 5600,
        }
    ]
    assert type(comps[0]["target_intensity_bp"]) is int

    # Non-integer / out-of-range / conflicting affect strings MUST still be rejected
    for bad_comp in (
        {"dimension": "relief", "intensity_bp": "5600.5"},
        {"dimension": "relief", "intensity_bp": "high"},
        {"dimension": "relief", "intensity_bp": "0"},
        {"dimension": "relief", "intensity_bp": "12000"},
        {"dimension": "relief", "intensity_bp": True},
        {"dimension": "relief", "intensity_bp": "5600", "target_intensity_bp": 4000},
    ):
        with pytest.raises(ValueError):
            expand_atomic_slim_payload(
                {
                    "result_kind": "decision",
                    "payload_json": json.dumps(
                        {
                            "my_state": "松口气",
                            "messages": ["好"],
                            "affect": "open",
                            "components": [bad_comp],
                        },
                        ensure_ascii=False,
                    ),
                },
                recall_allowed=False,
                allow_nontext=True,
            )

    # 2. Outer sibling plan_response hoisted losslessly into inner slim payload -> appraisal_draft
    plan_obj = {"operation": "continue", "plan_id": "plan:library:1"}
    outer_plan_wire = {
        "result_kind": "decision",
        "payload_json": json.dumps(
            {
                "my_state": "顺手回一句继续看书",
                "my_stance": "短句带过",
                "messages": ["嗯 我还在图书馆"],
                "world_claims": [],
            },
            ensure_ascii=False,
        ),
        "plan_response": plan_obj,
    }
    expanded_plan = expand_atomic_slim_payload(
        outer_plan_wire, recall_allowed=True, allow_nontext=True, require_media_choice=True
    )
    assert expanded_plan["appraisal_draft"]["plan_response"] == plan_obj

    # Conflicting inner vs outer plan_response MUST still raise
    with pytest.raises(ValueError, match="ambiguous"):
        expand_atomic_slim_payload(
            {
                "result_kind": "decision",
                "payload_json": json.dumps(
                    {
                        "my_state": "嗯",
                        "messages": ["好"],
                        "plan_response": {"operation": "end", "plan_id": "plan:library:1"},
                    },
                    ensure_ascii=False,
                ),
                "plan_response": plan_obj,
            },
            recall_allowed=True,
            allow_nontext=True,
        )


def test_wave1_1_decaying_affect_placed_after_large_static_slices_for_kv_prefix_stability() -> None:
    import os
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        dialogue_tail_inbound_material,
    )
    from companion_daemon.world_v2.reference_wire import prepare_reference_view

    def _build_turn(turn: int, aff_bp: int, text: str, ts_iso: str) -> dict[str, object]:
        return {
            "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
            "inner_life_snapshot": {
                "cursor": {"ledger_sequence": 100 + turn, "logical_time": ts_iso},
                "materials": {
                    "stable_self": [{"text": "沈知栀，华东师大中文系。" * 100, "source_ref": "event:char:" + "a" * 64}],
                    "memory_understandings": [{"facet": "private_self", "summary": "把日子过稳。" * 120, "source_ref": "event:mu:" + "b" * 64}],
                    "relevant_facts": [{"summary": "对方在做个人项目。" * 100, "subject_ref": "user:primary", "source_ref": "event:fact:" + "c" * 64}],
                    "biographical_context": [
                        {
                            "age": 21,
                            "academic_year": 3,
                            "season": "autumn",
                            "logical_at": ts_iso,
                            "settled_biographical_coordinates": [
                                {"summary": "嘉兴书店成长背景。" * 150, "source_ref": "event:bio:" + "1" * 64}
                            ],
                        }
                    ],
                    "remembered_material": [{"text": "旧书摊记忆。" * 120, "source_ref": "event:mem:" + "2" * 64}],
                    "day_sheet": {"summary": "今日课程与日程安排。" * 120},
                    "automatic_prefetch": {"items": [{"text": "往事回响。" * 120, "source_ref": "event:pre:" + "3" * 64}]},
                    "affect": [
                        {
                            "episode_id": "affect:ep:1",
                            "status": "active",
                            "components": [{"component_id": "c:1", "dimension": "warmth", "intensity_bp": aff_bp}],
                        }
                    ],
                    "recent_dialogue": {
                        "stable_turns": [{"speaker": "counterpart", "text": "前文稳定对话"}],
                        "volatile_last_turn": {"speaker": "counterpart", "text": text},
                    },
                },
            },
            "current_trigger_message": {
                "text": text,
                "current_inner_moment": "此刻时间：15:00（下午）；眼前环境余光：在书桌前。",
            },
        }

    def _wire(pkt: dict[str, object]) -> tuple[str, list[str], dict[str, object]]:
        ordered = cache_ordered_inbound_material(pkt)
        compacted = compact_slim4_inbound_wire(ordered)
        encoded, _ = prepare_reference_view(compacted)
        view = dialogue_tail_inbound_material(encoded)
        keys = list(view["inner_life_snapshot"]["materials"].keys())
        return json.dumps(view, ensure_ascii=False, separators=(",", ":")), keys, view

    w1, keys1, v1 = _wire(_build_turn(1, 4597, "刚吃完午饭", "2026-11-23T07:00:00Z"))
    w2, keys2, v2 = _wire(_build_turn(2, 4583, "准备出门走走", "2026-11-23T07:00:45Z"))
    assert keys1 == keys2
    for static_slice in ("biographical_context", "remembered_material", "day_sheet", "automatic_prefetch"):
        assert keys1.index(static_slice) < keys1.index("affect")

    common = os.path.commonprefix([w1, w2])
    ratio = len(common) / min(len(w1), len(w2))
    assert ratio > 0.90
    for stable_marker in ("嘉兴书店成长背景", "旧书摊记忆", "今日课程与日程安排", "往事回响"):
        assert stable_marker in common
    assert audit_slim4_context_health(v1).violations == ()
    assert audit_slim4_context_health(v2).violations == ()

