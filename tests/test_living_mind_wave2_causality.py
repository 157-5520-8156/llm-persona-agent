from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import httpx
import pytest

from companion_daemon.config import Settings
from companion_daemon.world_v2.background_context_profile import (
    background_context_profile_for_purpose,
    slice_background_inner_life_snapshot,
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
    audit_slim4_context_health,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    cache_ordered_background_material,
    cache_ordered_inbound_material,
    compact_slim4_inbound_wire,
    dialogue_tail_inbound_material,
)
from companion_daemon.world_v2.character_interior.inbound_tool_contract import (
    InboundToolContracts,
    _atomic_slim_tool_description,
    expand_atomic_slim_payload,
)
from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
    StructuredRoleResultError,
)
from companion_daemon.world_v2.chat_life_intent_contract import (
    LifeIntentDraft,
    PlanResponseDraft,
    known_seed_location_refs,
)
from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
from companion_daemon.world_v2.external_perception_acceptance import (
    ExternalPerceptionAcceptanceRuntime,
    ExternalPerceptionDeliveryProducer,
)
from companion_daemon.world_v2.external_world_perception import (
    AuditedLiveCharacterAttentionResult,
    ExternalSignalSourceItem,
    ExternalSignalSourcePage,
    LiveAttentionRuntime,
    LiveCharacterAttentionContext,
    LiveCharacterAttentionRequest,
    LiveCharacterAttentionResult,
    LiveCharacterAttentionSelection,
    PerceptionChannelProof,
    RecordedSignalSourceAdapter,
    SQLiteWorldPerceptionHub,
    ShadowAttentionRuntime,
    SourceBoundAttentionContextItem,
    SourcePolicyRevision,
    SourceProfile,
)
from companion_daemon.world_v2.external_world_perception.deployment import (
    build_external_world_perception_deployment,
)
from companion_daemon.world_v2.external_world_perception.registry import (
    build_production_source_profiles,
    canonical_source_registry_content_hash,
    external_perception_registry_health,
    load_external_perception_source_registry,
)
from companion_daemon.world_v2.proposal_audit_schemas import (
    ModelResultRecordedPayload,
    RecordedModelResultAudit,
    RecordedModelRoute,
    canonical_json,
    model_audit_json,
    sha256,
)
from companion_daemon.world_v2.reference_wire import prepare_reference_view
from companion_daemon.world_v2.schemas import ProjectionCursor

REPO_ROOT = Path(__file__).resolve().parents[1]
ACTIVE_REGISTRY_PATH = REPO_ROOT / "configs" / "external-perception-sources.bilibili.json"
NOW = datetime(2026, 11, 23, 8, 0, tzinfo=UTC)
WORLD_ID = "world:wave2-causality"


# ---------------------------------------------------------------------------
# Helpers for StructuredCharacterRoleFaculty & Live Attention fixtures
# ---------------------------------------------------------------------------


class _QueueModel:
    supports_required_tool_choice = True

    def __init__(self, *responses: str) -> None:
        self._responses = list(responses)
        self.calls: list[list[dict[str, object]]] = []

    async def complete(self, messages: list[dict[str, object]], *, temperature: float = 0.8) -> str:
        del temperature
        self.calls.append(messages)
        if not self._responses:
            raise AssertionError("unexpected extra model call")
        return self._responses.pop(0)

    async def complete_json(
        self,
        messages: list[dict[str, object]],
        *,
        temperature: float = 0.8,
        tools=None,
        tool_choice=None,
    ) -> str:
        del temperature, tools, tool_choice
        self.calls.append(messages)
        if not self._responses:
            raise AssertionError("unexpected extra model call")
        return self._responses.pop(0)


def _make_snapshot(
    *,
    materials: dict[str, object],
    extra_source_refs: tuple[str, ...] = (),
) -> InnerLifeSnapshot:
    core_ref = "core:companion"
    all_refs = tuple(dict.fromkeys((core_ref, *extra_source_refs)))
    inventory = tuple(
        _InteriorSourceInventoryItem(
            source_ref=ref,
            scope="stable_self" if ref == core_ref else "perception",
            content_hash=_digest({"ref": ref}),
        )
        for ref in all_refs
    )
    situation = _InteriorContextView(
        availability="available",
        payload_json=_canonical_json({"activity": "在书桌前歇一会儿"}),
        source_refs=(core_ref,),
        content_hash=_digest({"activity": "在书桌前歇一会儿"}),
    )
    continuity = _InteriorContextView(
        availability="available",
        payload_json=_canonical_json({"open_thread": "none"}),
        source_refs=(core_ref,),
        content_hash=_digest({"open_thread": "none"}),
    )
    facets = tuple(
        _InteriorFacet(
            name=name,
            availability="available",
            payload_json=_canonical_json({"summary": name}),
            source_refs=(core_ref,),
            content_hash=_digest({"summary": name}),
        )
        for name in FACET_NAMES
    )
    return InnerLifeSnapshot.create(
        availability="available",
        world_id=WORLD_ID,
        actor_ref="agent:companion",
        cursor=ProjectionCursor(world_revision=10, deliberation_revision=5, ledger_sequence=20),
        logical_time=NOW,
        situation=situation,
        continuity=continuity,
        facet_views=facets,
        materials=materials,
        source_refs=all_refs,
        source_inventory=inventory,
        viewer_scope=_InteriorBinding.available("character_interior:agent:companion"),
        privacy_scope=_InteriorBinding.available("private"),
        capability_scope=_InteriorBinding.available("character_interior"),
        context_compiler=_InteriorBinding.available("test-compiler.1"),
        snapshot_compiler=_InteriorBinding.available("test-snapshot.1"),
        truncation=_InteriorBinding.available({"truncated": False}),
    )


def _wsa_manifest(
    *,
    source_refs: tuple[str, ...],
    active_aspirations: list[dict[str, object]] | None = None,
) -> _InteriorCapabilityManifest:
    payload: dict[str, object] = {
        "contract": "character-interior-world-stimulus-capability.1",
        "process_kind": "settled_world_appraisal",
        "stimulus_kind": "settled_world_occurrence",
        "source_event": {
            "event_id": source_refs[0],
            "event_type": "WorldOccurrenceSettled",
        },
        "result_choices": ["no_change", "activate"],
        "relationship_subject_refs": ["user:primary"],
        "active_affect_heads": [],
        "affect_target_lower_bounds": {"bounds": []},
        "active_aspirations": active_aspirations or [],
    }
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _InteriorCapabilityManifest(
        capability_ref="capability:wsa:wave2",
        capability_kind="world_stimulus_appraisal",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
        source_refs=source_refs,
    )


def _external_attention_manifest() -> _InteriorCapabilityManifest:
    payload = {
        "contract": "external-perception-attention-capability.1",
        "deployment_mode": "live",
        "candidates": [
            {
                "candidate_token": "candidate:1",
                "candidate_ref": "candidate:1",
                "exact_signal_revisions": ["signal-revision:1"],
                "accessible_channels": [
                    {
                        "channel_ref": "channel:public-feed",
                        "accessible_source_ids": ["cn.culture.toodaylab.lifestyle.v1"],
                        "evidence_refs": ["capability:public-feed"],
                    }
                ],
                "model_visible_material": [
                    {
                        "signal_revision_ref": "signal-revision:1",
                        "source_id": "cn.culture.toodaylab.lifestyle.v1",
                    }
                ],
            }
        ],
        "durable_snapshots": [
            {
                "signal_revision_ref": "signal-revision:1",
                "headline": "横跨 135 年的德国现代设计发展史",
                "licensed_summary": "一本梳理德国现代设计的图文新书。",
                "may_quote": True,
            }
        ],
    }
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _InteriorCapabilityManifest(
        capability_ref="capability:ext-att:wave2",
        capability_kind="external_perception_attention",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
        source_refs=("capability:public-feed",),
    )


# ---------------------------------------------------------------------------
# 2C.1: Unblock chat_life_intent & slim4 tool description
# ---------------------------------------------------------------------------


def test_atomic_slim_tool_description_surfaces_life_intent_and_relationship_fields() -> None:
    for recall_allowed in (True, False):
        for include_stance in (True, False):
            desc = _atomic_slim_tool_description(
                recall_allowed=recall_allowed,
                include_stance=include_stance,
            )
            assert "life_intent" in desc
            assert "about_us" in desc
            assert "why_us" in desc
            assert "us_deltas" in desc
            for existing in ("meaning_of_this", "world_claims", "affect", "wait", "come_back"):
                assert existing in desc
            assert len(desc) < 900

    slim4 = InboundToolContracts().contract_for(
        phase="initial",
        capabilities=QQ_NAPCAT_EXPRESSION_CAPABILITIES,
        recall_allowed=True,
        schema_dialect="deepseek-strict",
        atomic_envelope_version="slim4",
    )
    tool_desc = slim4.provider_tools[0]["function"]["description"]
    assert "life_intent" in tool_desc
    assert "about_us/why_us/us_deltas" in tool_desc


def test_slim4_life_intent_compiles_with_safe_defaults_and_normalizes_unknown_location() -> None:
    # 1. Concise life_intent with only intention + start_after_seconds
    concise = {
        "my_state": "刚聊到那本旧诗集，晚点真想去图书馆翻翻",
        "my_stance": "随口回他一句",
        "messages": ["好啊，我晚点也去图书馆找找看"],
        "world_claims": [],
        "life_intent": {
            "intention": "  去图书馆借那本现代诗集  ",
            "start_after_seconds": 3600,
        },
    }
    expanded = expand_atomic_slim_payload(
        {"result_kind": "decision", "payload_json": json.dumps(concise, ensure_ascii=False)},
        recall_allowed=False,
    )
    draft = LifeIntentDraft.model_validate_json(
        json.dumps(expanded["appraisal_draft"]["life_intent"], ensure_ascii=False)
    )
    assert draft.execution_scope == "self_directed"
    assert draft.intention == "去图书馆借那本现代诗集"
    assert draft.start_after_seconds == 3600
    assert draft.duration_seconds == 3600
    assert draft.importance_bp == 5000
    assert draft.location_ref is None

    # 2. Omitted start_after_seconds gets sensible default (1800) & int strings parse cleanly
    string_fields = {
        "my_state": "心里记下这件小事",
        "my_stance": "自然接一句",
        "messages": ["记下了"],
        "world_claims": [],
        "life_intent": {
            "intention": "晚点去校门口买热豆浆",
            "duration_seconds": "1800",
            "importance_bp": "6200",
            "location_ref": "华师大校门口早餐摊",
        },
    }
    expanded_str = expand_atomic_slim_payload(
        {"result_kind": "decision", "payload_json": json.dumps(string_fields, ensure_ascii=False)},
        recall_allowed=False,
    )
    draft_str = LifeIntentDraft.model_validate_json(
        json.dumps(expanded_str["appraisal_draft"]["life_intent"], ensure_ascii=False)
    )
    assert draft_str.start_after_seconds == 1800
    assert draft_str.duration_seconds == 1800
    assert draft_str.importance_bp == 6200
    assert draft_str.location_ref is None

    # 3. Explicit zero values (start_after_seconds=0, importance_bp=0) are preserved
    explicit_zeros = {
        "my_state": "现在就起身接水",
        "my_stance": "短句",
        "messages": ["我先接杯水"],
        "world_claims": [],
        "life_intent": {
            "intention": "起身接杯温水",
            "start_after_seconds": 0,
            "duration_seconds": 120,
            "importance_bp": 0,
            "location_ref": "unknown_water_dispenser",
        },
    }
    expanded_zero = expand_atomic_slim_payload(
        {"result_kind": "decision", "payload_json": json.dumps(explicit_zeros, ensure_ascii=False)},
        recall_allowed=False,
    )
    draft_zero = LifeIntentDraft.model_validate_json(
        json.dumps(expanded_zero["appraisal_draft"]["life_intent"], ensure_ascii=False)
    )
    assert draft_zero.start_after_seconds == 0
    assert draft_zero.importance_bp == 0
    assert draft_zero.location_ref is None

    # 4. Known seed location_ref is preserved; unknown location_ref becomes None directly too
    known_loc = next(iter(sorted(known_seed_location_refs())))
    preserved = LifeIntentDraft.model_validate(
        {
            "intention": "回宿舍看书",
            "start_after_seconds": 600,
            "duration_seconds": 1800,
            "importance_bp": 5000,
            "location_ref": known_loc,
        }
    )
    assert preserved.location_ref == known_loc
    normalized_unknown = LifeIntentDraft.model_validate(
        {
            "intention": "去巷口买糖炒栗子",
            "start_after_seconds": 600,
            "duration_seconds": 1800,
            "importance_bp": 5000,
            "location_ref": "巷口栗子店",
        }
    )
    assert normalized_unknown.location_ref is None

    # 5. PlanResponse revise replacement also receives safe defaults
    revise_slim = {
        "my_state": "改个时间去",
        "my_stance": "嗯",
        "messages": ["晚半小时再去"],
        "world_claims": [],
        "plan_response": {
            "operation": "revise",
            "plan_id": "plan:chat-life-intent:abc",
            "replacement": {
                "intention": "晚点去买热奶茶",
                "start_after_seconds": "2400",
            },
        },
    }
    expanded_pr = expand_atomic_slim_payload(
        {"result_kind": "decision", "payload_json": json.dumps(revise_slim, ensure_ascii=False)},
        recall_allowed=False,
    )
    pr = PlanResponseDraft.model_validate_json(
        json.dumps(expanded_pr["appraisal_draft"]["plan_response"], ensure_ascii=False)
    )
    assert pr.replacement is not None
    assert pr.replacement.start_after_seconds == 2400
    assert pr.replacement.duration_seconds == 3600
    assert pr.replacement.importance_bp == 5000

    # 6. Blank intention and sub-60s duration still strictly fail
    with pytest.raises(ValueError):
        LifeIntentDraft.model_validate(
            {
                "intention": "   ",
                "start_after_seconds": 0,
                "duration_seconds": 600,
                "importance_bp": 5000,
            }
        )
    with pytest.raises(ValueError):
        LifeIntentDraft.model_validate(
            {
                "intention": "倒水",
                "start_after_seconds": 0,
                "duration_seconds": 30,
                "importance_bp": 5000,
            }
        )


# ---------------------------------------------------------------------------
# 2C.2: Aspiration authoring unblocked (host-fill, intersection, neutral wording)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_aspiration_transition_host_fills_source_refs_and_uses_intersection() -> None:
    ev1 = "event:world-occurrence:1111"
    ev2 = "event:world-occurrence:2222"
    manifest = _wsa_manifest(source_refs=(ev1, ev2))
    snapshot = _make_snapshot(
        materials={"stable_self": [{"text": "沈知栀", "source_ref": "core:companion"}]},
        extra_source_refs=(ev1, ev2),
    )

    # 1. Verify reflection_scope removes discouraging wording & widens neutrally
    probe_role = StructuredCharacterRoleFaculty(model=_QueueModel(), model_id="deepseek-chat")
    probe_req = _InteriorRoleRequest(
        inner_turn_id="turn:wsa:probe",
        phase="experience",
        subject_ref="agent:companion",
        trigger_ref=ev1,
        purpose="world_stimulus_appraisal",
        context_note="probe",
        subject_source_refs=(ev1,),
        capability_manifest=manifest,
        snapshot=snapshot,
        source_reference_contract="pinned-role-sources.1",
    )
    msgs, _, _ = probe_role._prepare_request(probe_req, contract=probe_role._resolve_contract(probe_req))
    refl_instr = json.loads(msgs[1]["content"])["reflection_scope"]["instruction"]
    assert "普通日常无此必要" not in refl_instr
    assert "跨天" in refl_instr and "aspiration_transition" in refl_instr

    # 2. Plant with omitted source_refs + tension_summary without tension_source_refs -> host-filled cleanly
    omitted_payload = json.dumps(
        {
            "status": "transition",
            "summary": "这几天想把这本设计史翻完。",
            "attended_source_refs": [ev1],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "world_stimulus_appraisal_result",
                    "decision": "no_change",
                    "brief_rationale": "一件轻巧的跨天小兴致。",
                    "behavior_tendency": None,
                    "stance": None,
                    "display_strategy": None,
                    "confidence": 6500,
                    "aspiration_transition": {
                        "operation": "plant",
                        "aspiration_id": None,
                        "text": "这周晚上抽空把那本德国设计史小册子翻完。",
                        "privacy_class": "private",
                        "tension_summary": "晚上功课多，怕拖到周末。",
                        "reason_summary": "刷完片段后起了连续几天翻完的兴致。",
                    },
                }
            ],
        },
        ensure_ascii=False,
    )
    role1 = StructuredCharacterRoleFaculty(model=_QueueModel(omitted_payload), model_id="deepseek-chat")
    res1 = await role1.experience(probe_req)
    asp1 = res1["proposals"][0]["payload"]["aspiration_transition"]
    assert asp1["source_refs"] == [ev1, ev2]
    assert asp1["tension_source_refs"] == [ev1, ev2]

    # 3. Plant citing ONLY ONE of two manifest.source_refs passes intersection validation
    partial_payload = json.dumps(
        {
            "status": "transition",
            "summary": "想练几天速写。",
            "attended_source_refs": [ev1],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "world_stimulus_appraisal_result",
                    "decision": "no_change",
                    "brief_rationale": "单条刺激已足够支撑。",
                    "behavior_tendency": None,
                    "stance": None,
                    "display_strategy": None,
                    "confidence": 6200,
                    "aspiration_transition": {
                        "operation": "plant",
                        "aspiration_id": None,
                        "text": "这几天顺手画几张窗外梧桐速写。",
                        "privacy_class": "private",
                        "tension_summary": None,
                        "tension_source_refs": [],
                        "source_refs": [ev1],
                        "reason_summary": "刚才窗边光线挺好看。",
                    },
                }
            ],
        },
        ensure_ascii=False,
    )
    role2 = StructuredCharacterRoleFaculty(model=_QueueModel(partial_payload), model_id="deepseek-chat")
    res2 = await role2.experience(probe_req)
    assert res2["proposals"][0]["payload"]["aspiration_transition"]["source_refs"] == [ev1]

    # 4. Revise existing active aspiration with omitted source_refs -> host fills target refs + manifest refs
    asp_id = "aspiration:sketch:1"
    planted_ref = "event:aspiration-planted:999"
    auth_ref = "event:aspiration-auth:888"
    revise_manifest = _wsa_manifest(
        source_refs=(ev1, ev2),
        active_aspirations=[
            {
                "aspiration_id": asp_id,
                "authority_source_ref": auth_ref,
                "planted_event_ref": planted_ref,
                "text": "这几天画几张梧桐速写。",
            }
        ],
    )
    revise_req = _InteriorRoleRequest(
        inner_turn_id="turn:wsa:revise",
        phase="experience",
        subject_ref="agent:companion",
        trigger_ref=ev1,
        purpose="world_stimulus_appraisal",
        context_note="revise",
        subject_source_refs=(ev1,),
        capability_manifest=revise_manifest,
        snapshot=snapshot,
        source_reference_contract="pinned-role-sources.1",
    )
    revise_payload = json.dumps(
        {
            "status": "transition",
            "summary": "改成只画两张轻快的。",
            "attended_source_refs": [ev1],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "world_stimulus_appraisal_result",
                    "decision": "no_change",
                    "brief_rationale": "调整节奏。",
                    "behavior_tendency": None,
                    "stance": None,
                    "display_strategy": None,
                    "confidence": 6100,
                    "aspiration_transition": {
                        "operation": "revise",
                        "aspiration_id": asp_id,
                        "text": "这周只轻松画两张窗外梧桐速写，不赶进度。",
                        "privacy_class": "private",
                        "tension_summary": None,
                        "tension_source_refs": [],
                        "reason_summary": "把步子放缓一点更舒服。",
                    },
                }
            ],
        },
        ensure_ascii=False,
    )
    role3 = StructuredCharacterRoleFaculty(model=_QueueModel(revise_payload), model_id="deepseek-chat")
    res3 = await role3.experience(revise_req)
    rev_refs = set(res3["proposals"][0]["payload"]["aspiration_transition"]["source_refs"])
    assert {auth_ref, planted_ref, ev1}.issubset(rev_refs)

    # 5. Unoffered source_ref is STILL strictly rejected
    bad_payload = json.dumps(
        {
            "status": "transition",
            "summary": "无依据。",
            "attended_source_refs": [ev1],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "world_stimulus_appraisal_result",
                    "decision": "no_change",
                    "brief_rationale": "无依据。",
                    "behavior_tendency": None,
                    "stance": None,
                    "display_strategy": None,
                    "confidence": 5000,
                    "aspiration_transition": {
                        "operation": "plant",
                        "aspiration_id": None,
                        "text": "想去一个没依据的地方。",
                        "privacy_class": "private",
                        "tension_summary": None,
                        "tension_source_refs": [],
                        "source_refs": ["event:not-offered"],
                        "reason_summary": "无依据。",
                    },
                }
            ],
        },
        ensure_ascii=False,
    )
    role4 = StructuredCharacterRoleFaculty(model=_QueueModel(bad_payload), model_id="deepseek-chat")
    with pytest.raises(StructuredRoleResultError) as exc_info:
        await role4.experience(probe_req)
    assert exc_info.value.code == "world_stimulus_aspiration_source_outside_capability"


# ---------------------------------------------------------------------------
# 2C.3: KV cache ordering (day_sheet before query-dependent remembered_material)
# ---------------------------------------------------------------------------


def test_day_sheet_precedes_remembered_material_for_kv_cache_stability() -> None:
    def _packet(turn: int, mem: str, aff_bp: int, text: str, ts_iso: str) -> dict[str, object]:
        return {
            "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
            "inner_life_snapshot": {
                "cursor": {"ledger_sequence": 100 + turn, "logical_time": ts_iso},
                "materials": {
                    "stable_self": [{"text": "沈知栀，华东师大中文系。" * 30, "source_ref": "event:char:" + "a" * 64}],
                    "biographical_context": [
                        {
                            "age": 21,
                            "academic_year": 3,
                            "season": "autumn",
                            "logical_at": ts_iso,
                            "settled_biographical_coordinates": [
                                {"summary": "嘉兴老街书店长大。" * 25, "source_ref": "event:bio:" + "1" * 64}
                            ],
                        }
                    ],
                    "remembered_material": [{"text": mem, "source_ref": f"event:mem:{turn:064x}"}],
                    "day_sheet": "今天是2026-11-23（周一），当地15:00。21岁。" + "惯常作息：上午上课下午自习。" * 24,
                    "current_activities": [{"text": "在书桌前喝热水。" * 15, "source_ref": "event:cur:" + "4" * 64}],
                    "automatic_prefetch": {"items": [{"text": f"勾起：{mem[:40]}", "source_ref": f"event:pre:{turn:064x}"}]},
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
                "current_inner_moment": "此刻时间：15:00（下午）；在书桌前。",
            },
        }

    # Check background ordering too
    bg = cache_ordered_background_material(_packet(1, "旧书摊记忆。", 4500, "嗨", "2026-11-23T07:00:10Z"))
    bg_keys = list(bg["inner_life_snapshot"]["materials"].keys())
    assert bg_keys.index("day_sheet") < bg_keys.index("remembered_material") < bg_keys.index("affect")

    # Check inbound ordering + slim4 wire
    p1 = _packet(1, "上周在旧书摊淘到一本泛黄诗集。" * 10, 4597, "刚吃完午饭", "2026-11-23T07:00:10Z")
    p2 = _packet(2, "去年冬天在老街喝热米酒的故事。" * 10, 4583, "今天冷不冷", "2026-11-23T07:00:45Z")

    def _wire(pkt: dict[str, object]) -> tuple[str, list[str], dict[str, object]]:
        ordered = cache_ordered_inbound_material(pkt)
        ord_keys = list(ordered["inner_life_snapshot"]["materials"].keys())
        assert ord_keys.index("day_sheet") < ord_keys.index("remembered_material")
        compacted = compact_slim4_inbound_wire(ordered)
        encoded, _ = prepare_reference_view(compacted)
        view = dialogue_tail_inbound_material(encoded)
        keys = list(view["inner_life_snapshot"]["materials"].keys())
        return json.dumps(view, ensure_ascii=False, separators=(",", ":")), keys, view

    w1, k1, v1 = _wire(p1)
    w2, k2, v2 = _wire(p2)
    assert k1 == k2
    assert k1.index("current_activities") < k1.index("day_sheet") < k1.index("remembered_material") < k1.index("affect")
    common = os.path.commonprefix([w1, w2])
    assert "今天是2026-11-23" in common
    assert "在书桌前喝热水" in common
    assert "上周在旧书摊" not in common
    assert len(common) / min(len(w1), len(w2)) > 0.74
    assert audit_slim4_context_health(v1).violations == ()
    assert audit_slim4_context_health(v2).violations == ()


# ---------------------------------------------------------------------------
# 2D.1: External Perception Echo-Duplicate Fix (profile exclusion + bigram Jaccard)
# ---------------------------------------------------------------------------


def test_external_perception_attention_profile_excludes_perception_slice() -> None:
    ext_profile = background_context_profile_for_purpose("external_perception_attention")
    assert ext_profile.profile_id == "external_perception_attention"
    assert "perception" not in ext_profile.snapshot_material_keys
    for required_key in (
        "stable_self",
        "situation",
        "relationship",
        "affect",
        "relevant_facts",
        "memory_understandings",
    ):
        assert required_key in ext_profile.snapshot_material_keys
    # Wave 4 Depth-of-Field: verbatim chat transcript slices are excluded from self-browsing
    for excluded_key in ("recent_dialogue", "private_impressions"):
        assert excluded_key not in ext_profile.snapshot_material_keys

    # Other interaction purposes keep perception intact
    for other_purpose in ("media_selection", "qq_attachment_perception", "expression_reconsideration"):
        other = background_context_profile_for_purpose(other_purpose)
        assert other.profile_id == "interaction_background"
        assert "perception" in other.snapshot_material_keys

    sliced = slice_background_inner_life_snapshot(
        {
            "materials": {
                "stable_self": [{"text": "沈知栀", "source_ref": "core:companion"}],
                "perception": [{"subjective_summary": "之前刷到的一条旧视频", "source_ref": "perc:old:1"}],
                "relevant_facts": [{"text": "事实", "source_ref": "fact:1"}],
            },
            "source_refs": ["core:companion", "perc:old:1", "fact:1"],
        },
        ext_profile,
    )
    assert "perception" not in sliced["materials"]
    assert "perc:old:1" not in sliced["source_refs"]
    assert "stable_self" in sliced["materials"]


@pytest.mark.asyncio
async def test_external_attention_rejects_exact_and_bigram_jaccard_paraphrase_duplicates() -> None:
    prior_text = "刚刷到一个讲上海老洋房秋日梧桐散步路线的视频，看着挺舒服的。"
    snapshot = _make_snapshot(
        materials={
            "stable_self": [{"text": "沈知栀", "source_ref": "core:companion"}],
            "perception": [
                {
                    "source_ref": "perc:prior:1",
                    "subjective_summary": prior_text,
                }
            ],
        },
        extra_source_refs=("perc:prior:1",),
    )
    manifest = _external_attention_manifest()
    req = _InteriorRoleRequest(
        inner_turn_id="turn:ext:paraphrase",
        phase="consider",
        subject_ref="agent:companion",
        trigger_ref="opp:ext:1",
        purpose="external_perception_attention",
        context_note="attention",
        subject_source_refs=("core:companion",),
        capability_manifest=manifest,
        snapshot=snapshot,
        source_reference_contract="pinned-role-sources.1",
    )

    def _response_with_summary(summary: str) -> str:
        return json.dumps(
            {
                "status": "decision",
                "summary": "随手刷到一条。",
                "attended_source_refs": ["core:companion"],
                "decision": {
                    "source_refs": ["core:companion", "capability:public-feed"],
                    "payload": {
                        "selections": [
                            {
                                "candidate_ref": "candidate:1",
                                "exact_signal_revision_refs": ["signal-revision:1"],
                                "selected_channel_ref": "channel:public-feed",
                                "subjective_summary": summary,
                                "epistemic_notes": "",
                                "attended_context_refs": ["core:companion"],
                                "privacy_class": "public",
                            }
                        ]
                    },
                },
                "recall_query": None,
                "proposals": [],
            },
            ensure_ascii=False,
        )

    # 1. Exact duplicate rejected
    role_exact = StructuredCharacterRoleFaculty(
        model=_QueueModel(_response_with_summary(prior_text)),
        model_id="glm-5.3-flash",
    )
    with pytest.raises(StructuredRoleResultError) as exc_exact:
        await role_exact.consider(req)
    assert exc_exact.value.code == "role_result_schema_invalid"

    # 2. High bigram-Jaccard paraphrase rejected
    paraphrase = "刚刷到一个上海老洋房秋日梧桐散步路线的视频，看着蛮舒服的！"
    role_para = StructuredCharacterRoleFaculty(
        model=_QueueModel(_response_with_summary(paraphrase)),
        model_id="glm-5.3-flash",
    )
    with pytest.raises(StructuredRoleResultError) as exc_para:
        await role_para.consider(req)
    assert exc_para.value.code == "role_result_schema_invalid"

    # 3. Genuinely distinct reaction about the actual candidate accepted
    distinct = "这本梳理德国现代设计发展史的新书看着挺有意思，里头包豪斯那一章想去翻翻。"
    role_ok = StructuredCharacterRoleFaculty(
        model=_QueueModel(_response_with_summary(distinct)),
        model_id="glm-5.3-flash",
    )
    res_ok = await role_ok.consider(req)
    assert res_ok["decision"]["payload"]["selections"][0]["subjective_summary"] == distinct

    # 4. Short (<12 chars) non-exact reaction is not falsely rejected by bigram check
    short_snapshot = _make_snapshot(
        materials={
            "stable_self": [{"text": "沈知栀", "source_ref": "core:companion"}],
            "perception": [{"source_ref": "perc:short:1", "subjective_summary": "看着挺有意思的"}],
        },
        extra_source_refs=("perc:short:1",),
    )
    short_req = _InteriorRoleRequest(
        inner_turn_id="turn:ext:short",
        phase="consider",
        subject_ref="agent:companion",
        trigger_ref="opp:ext:short",
        purpose="external_perception_attention",
        context_note="attention",
        subject_source_refs=("core:companion",),
        capability_manifest=manifest,
        snapshot=short_snapshot,
        source_reference_contract="pinned-role-sources.1",
    )
    role_short = StructuredCharacterRoleFaculty(
        model=_QueueModel(_response_with_summary("看着蛮有意思的")),
        model_id="glm-5.3-flash",
    )
    res_short = await role_short.consider(short_req)
    assert res_short["decision"]["payload"]["selections"][0]["subjective_summary"] == "看着蛮有意思的"


# ---------------------------------------------------------------------------
# 2D.2: Cross-live:% exposure dedup + canonical_url & (publisher, item_id) dedup
# ---------------------------------------------------------------------------


_LIVE_POLICY = SourcePolicyRevision(
    policy_revision="policy:wave2-dedup:1",
    may_fetch=True,
    may_cache_raw=True,
    may_store_normalized_summary=True,
    may_embed=False,
    may_expose_to_character_model=True,
    may_quote=True,
    may_freeze_durable_snapshot=True,
    maximum_raw_retention_seconds=86_400,
    maximum_signal_retention_seconds=86_400,
    maximum_normalized_retention_seconds=2_592_000,
)


class _LedgerContextPort:
    def __init__(self, acceptance: ExternalPerceptionAcceptanceRuntime, source_ids: tuple[str, ...]) -> None:
        self._acceptance = acceptance
        self._source_ids = source_ids

    async def freeze_attention_context(self, *, world_id: str, actor_ref: str, observed_at: datetime):
        projection = self._acceptance.ledger.project()
        return LiveCharacterAttentionContext(
            world_id=world_id,
            actor_ref=actor_ref,
            pinned_world_cursor=ProjectionCursor(
                world_revision=projection.world_revision,
                deliberation_revision=projection.deliberation_revision,
                ledger_sequence=projection.ledger_sequence,
            ),
            world_logical_time=observed_at,
            situation=(
                SourceBoundAttentionContextItem(
                    context_ref="event:act:1",
                    context_kind="current_situation",
                    text='{"activity":"reading"}',
                    source_refs=("event:act:1",),
                ),
            ),
            relevant_context=(),
            available_channels=(
                PerceptionChannelProof(
                    channel_ref="channel:public-feed",
                    channel_kind="public_online_feed",
                    evidence_refs=("capability:public-feed:1",),
                    accessible_source_ids=self._source_ids,
                    valid_until=observed_at + timedelta(hours=1),
                ),
            ),
        )


class _SimpleLiveModel:
    model_id = "character-attention:wave2-fixture:1"

    def __init__(self) -> None:
        self.requests: list[LiveCharacterAttentionRequest] = []

    async def consider_attention(self, request: LiveCharacterAttentionRequest):
        self.requests.append(request)
        dossier = request.window.candidates[0]
        decision = LiveCharacterAttentionResult(
            selections=(
                LiveCharacterAttentionSelection(
                    candidate_ref=dossier.candidate_ref,
                    exact_signal_revision_refs=(dossier.exact_signal_revisions[0],),
                    selected_channel_ref=dossier.accessible_channels[0].channel_ref,
                    subjective_summary="刷到了一条设计书资讯，觉得蛮好看的。",
                    epistemic_notes="",
                    attended_context_refs=("event:act:1",),
                    privacy_class="public",
                ),
            )
        )
        decision_json = canonical_json(decision.model_dump(mode="json"))
        proposal_hash = "sha256:" + sha256(decision_json)
        call_id = f"model-call:{request.attention_attempt_id}:{request.selection_ordinal}"
        response_hash = sha256(decision_json)
        result_ref = "model-result:" + sha256(
            canonical_json({"model_call_id": call_id, "response_hash": response_hash})
        )
        audit = RecordedModelResultAudit(
            model_call_id=call_id,
            model_result_ref=result_ref,
            attempt_id=request.attention_attempt_id,
            route=RecordedModelRoute(
                tier="flash",
                reason_code="external_perception_attention",
                router_version="external-perception-attention-router.1",
            ),
            model_id=self.model_id,
            model_version="1",
            request_hash=sha256(request.model_dump_json()),
            response_hash=response_hash,
            status="proposal_validated",
        )
        audit_json = model_audit_json(audit)
        model_result = ModelResultRecordedPayload(
            model_result_ref=result_ref,
            deliberation_result_id="deliberation:"
            + sha256(
                canonical_json(
                    {
                        "capsule_id": request.window.candidate_set_hash,
                        "proposal_hash": proposal_hash,
                        "attempt_audits": [json.loads(audit_json)],
                    }
                )
            ),
            proposal_hash=proposal_hash,
            model_call_id=call_id,
            attempt_id=request.attention_attempt_id,
            capsule_id=request.window.candidate_set_hash,
            trigger_ref=request.attention_attempt_id,
            evaluated_world_revision=request.window.pinned_world_cursor.world_revision,
            attempt_index=0,
            attempt_count=1,
            audit_json=audit_json,
            audit_hash=sha256(audit_json),
        )
        return AuditedLiveCharacterAttentionResult(decision=decision, model_result=model_result)


class _SimpleAcceptancePort:
    def __init__(self, runtime: ExternalPerceptionAcceptanceRuntime, producer: ExternalPerceptionDeliveryProducer) -> None:
        self._runtime = runtime
        self._producer = producer

    async def accept_external_perception(self, delivery):
        return self._runtime.accept(self._producer.prepare(delivery))


@pytest.mark.asyncio
async def test_live_exposure_dedup_survives_registry_revision_bump_and_cross_source_duplicates(
    tmp_path: Path,
) -> None:
    sidecar_db = tmp_path / "sidecar.sqlite3"
    clock = [NOW]
    producer = ExternalPerceptionDeliveryProducer()
    acceptance = ExternalPerceptionAcceptanceRuntime.in_memory(
        world_id=WORLD_ID, delivery_producer=producer
    )
    acc_port = _SimpleAcceptancePort(acceptance, producer)

    shared_url = "https://www.chinanews.com.cn/cul/2026/11-23/story-001.shtml"
    src_culture = RecordedSignalSourceAdapter(
        source_id="cn.culture.chinanews.culture.v1",
        pages=(
            ExternalSignalSourcePage(
                evidence_media_type="application/rss+xml",
                evidence_bytes=b"<rss>culture-1</rss>",
                items=(
                    ExternalSignalSourceItem(
                        upstream_item_id="cn-article-001",
                        gateway_ref="direct-rss:https://www.chinanews.com.cn/rss/culture.xml",
                        upstream_publisher_ref="publisher:chinanews",
                        signal_kind="publisher_culture_signal",
                        headline="秋日书展在上海开幕",
                        licensed_summary="书展带来了多家独立出版品牌的新书。",
                        canonical_url=shared_url,
                        published_at=NOW,
                    ),
                ),
            ),
        ),
    )

    # Phase 1: Expose article under live revision .1
    model1 = _SimpleLiveModel()
    hub1 = SQLiteWorldPerceptionHub(
        path=sidecar_db,
        sources=(
            SourceProfile(
                adapter=src_culture,
                policy=_LIVE_POLICY,
                poll_interval_seconds=86_400,
                signal_ttl_seconds=86_400,
                raw_retention_seconds=86_400,
            ),
        ),
        wall_clock=lambda: clock[0],
        live_attention=LiveAttentionRuntime(
            world_id=WORLD_ID,
            actor_ref="agent:companion",
            attention_policy_revision="external-attention:live:rev1hash",
            deployment_mode_revision="live:cn-domestic-12source-live-2026-11-23.1",
            worker_id="worker:live",
            context_port=_LedgerContextPort(acceptance, ("cn.culture.chinanews.culture.v1",)),
            model=model1,
            acceptance_port=acc_port,
            merge_wait_seconds=1,
        ),
    )
    try:
        assert (await hub1.advance_once(observed_at=clock[0])).status == "progressed"
        assert (await hub1.advance_once(observed_at=clock[0])).status == "window_wait"
        clock[0] += timedelta(seconds=2)
        res1 = await hub1.advance_once(observed_at=clock[0])
        assert res1.status == "perception_committed"
        assert len(model1.requests) == 1
    finally:
        await hub1.aclose()

    # Phase 2: Registry revision bumps to .2 AND second RSS feed carries BOTH:
    # (a) same canonical_url with different upstream_item_id, AND
    # (b) same (upstream_publisher_ref, upstream_item_id) without canonical_url
    src_life = RecordedSignalSourceAdapter(
        source_id="cn.life.chinanews.life.v1",
        pages=(
            ExternalSignalSourcePage(
                evidence_media_type="application/rss+xml",
                evidence_bytes=b"<rss>life-dup</rss>",
                items=(
                    ExternalSignalSourceItem(
                        upstream_item_id="cn-life-alias-999",
                        gateway_ref="direct-rss:https://www.chinanews.com.cn/rss/life.xml",
                        upstream_publisher_ref="publisher:chinanews",
                        signal_kind="publisher_social_life_signal",
                        headline="秋日书展在上海开幕",
                        licensed_summary="同篇稿件同步到生活频道。",
                        canonical_url=shared_url,
                        published_at=NOW,
                    ),
                    ExternalSignalSourceItem(
                        upstream_item_id="cn-article-001",
                        gateway_ref="direct-rss:https://www.chinanews.com.cn/rss/life.xml",
                        upstream_publisher_ref="publisher:chinanews",
                        signal_kind="publisher_social_life_signal",
                        headline="秋日书展在上海开幕（无链接镜像）",
                        licensed_summary="同 publisher + 同 upstream_item_id。",
                        canonical_url=None,
                        published_at=NOW,
                    ),
                ),
            ),
        ),
    )
    model2 = _SimpleLiveModel()
    hub2 = SQLiteWorldPerceptionHub(
        path=sidecar_db,
        sources=(
            SourceProfile(
                adapter=src_culture,
                policy=_LIVE_POLICY,
                poll_interval_seconds=86_400,
                signal_ttl_seconds=86_400,
                raw_retention_seconds=86_400,
            ),
            SourceProfile(
                adapter=src_life,
                policy=_LIVE_POLICY,
                poll_interval_seconds=86_400,
                signal_ttl_seconds=86_400,
                raw_retention_seconds=86_400,
            ),
        ),
        wall_clock=lambda: clock[0],
        live_attention=LiveAttentionRuntime(
            world_id=WORLD_ID,
            actor_ref="agent:companion",
            attention_policy_revision="external-attention:live:rev2hash",
            deployment_mode_revision="live:cn-domestic-12source-live-2026-11-23.2",
            worker_id="worker:live",
            context_port=_LedgerContextPort(
                acceptance,
                ("cn.culture.chinanews.culture.v1", "cn.life.chinanews.life.v1"),
            ),
            model=model2,
            acceptance_port=acc_port,
            merge_wait_seconds=1,
        ),
    )
    try:
        # Polls src_life (ingests 2 duplicate revisions), then attention must find ZERO eligible rows
        assert (await hub2.advance_once(observed_at=clock[0])).status == "progressed"
        assert (await hub2.advance_once(observed_at=clock[0])).status == "idle"
        assert model2.requests == []
    finally:
        await hub2.aclose()


@pytest.mark.asyncio
async def test_within_opportunity_cross_source_dedup_collapses_same_publisher_duplicates(
    tmp_path: Path,
) -> None:
    sidecar_db = tmp_path / "within-opp.sqlite3"
    clock = [NOW]
    producer = ExternalPerceptionDeliveryProducer()
    acceptance = ExternalPerceptionAcceptanceRuntime.in_memory(
        world_id=WORLD_ID, delivery_producer=producer
    )
    acc_port = _SimpleAcceptancePort(acceptance, producer)

    shared_url = "https://www.chinanews.com.cn/cul/2026/11-23/same-window.shtml"
    src_a = RecordedSignalSourceAdapter(
        source_id="cn.culture.chinanews.culture.v1",
        pages=(
            ExternalSignalSourcePage(
                evidence_media_type="application/rss+xml",
                evidence_bytes=b"<rss>a</rss>",
                items=(
                    ExternalSignalSourceItem(
                        upstream_item_id="same-pub-item-1",
                        gateway_ref="direct-rss:https://www.chinanews.com.cn/rss/culture.xml",
                        upstream_publisher_ref="publisher:chinanews",
                        signal_kind="publisher_culture_signal",
                        headline="同窗口跨频道文章",
                        licensed_summary="文化频道摘要。",
                        canonical_url=shared_url,
                        published_at=NOW,
                    ),
                ),
            ),
        ),
    )
    src_b = RecordedSignalSourceAdapter(
        source_id="cn.life.chinanews.life.v1",
        pages=(
            ExternalSignalSourcePage(
                evidence_media_type="application/rss+xml",
                evidence_bytes=b"<rss>b</rss>",
                items=(
                    ExternalSignalSourceItem(
                        upstream_item_id="same-pub-item-1-copy",
                        gateway_ref="direct-rss:https://www.chinanews.com.cn/rss/life.xml",
                        upstream_publisher_ref="publisher:chinanews",
                        signal_kind="publisher_social_life_signal",
                        headline="同窗口跨频道文章",
                        licensed_summary="生活频道摘要。",
                        canonical_url=shared_url,
                        published_at=NOW,
                    ),
                ),
            ),
        ),
    )
    model = _SimpleLiveModel()
    hub = SQLiteWorldPerceptionHub(
        path=sidecar_db,
        sources=(
            SourceProfile(
                adapter=src_a,
                policy=_LIVE_POLICY,
                poll_interval_seconds=86_400,
                signal_ttl_seconds=86_400,
                raw_retention_seconds=86_400,
            ),
            SourceProfile(
                adapter=src_b,
                policy=_LIVE_POLICY,
                poll_interval_seconds=86_400,
                signal_ttl_seconds=86_400,
                raw_retention_seconds=86_400,
            ),
        ),
        wall_clock=lambda: clock[0],
        live_attention=LiveAttentionRuntime(
            world_id=WORLD_ID,
            actor_ref="agent:companion",
            attention_policy_revision="external-attention:live:within1",
            deployment_mode_revision="live:within.1",
            worker_id="worker:live",
            context_port=_LedgerContextPort(
                acceptance,
                ("cn.culture.chinanews.culture.v1", "cn.life.chinanews.life.v1"),
            ),
            model=model,
            acceptance_port=acc_port,
            merge_wait_seconds=1,
        ),
    )
    try:
        # Poll both sources before merge window closes
        saw_window_wait = False
        for _ in range(4):
            step = await hub.advance_once(observed_at=clock[0])
            if step.status == "window_wait":
                saw_window_wait = True
                break
            assert step.status == "progressed"
        assert saw_window_wait
        clock[0] += timedelta(seconds=2)
        res = await hub.advance_once(observed_at=clock[0])
        assert res.status == "perception_committed"
        assert len(model.requests) == 1
        assert len(model.requests[0].window.candidates) == 1
        assert len(model.requests[0].window.candidates[0].exact_signal_revisions) == 1
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_shadow_exposure_does_not_suppress_live_exposure(tmp_path: Path) -> None:
    import sqlite3

    sidecar_db = tmp_path / "shadow-live-isolation.sqlite3"
    clock = [NOW]
    producer = ExternalPerceptionDeliveryProducer()
    acceptance = ExternalPerceptionAcceptanceRuntime.in_memory(
        world_id=WORLD_ID, delivery_producer=producer
    )
    acc_port = _SimpleAcceptancePort(acceptance, producer)

    src = RecordedSignalSourceAdapter(
        source_id="cn.culture.toodaylab.lifestyle.v1",
        pages=(
            ExternalSignalSourcePage(
                evidence_media_type="application/rss+xml",
                evidence_bytes=b"<rss>shadow-vs-live</rss>",
                items=(
                    ExternalSignalSourceItem(
                        upstream_item_id="tooday-84300",
                        gateway_ref="direct-rss:https://www.toodaylab.com/feed",
                        upstream_publisher_ref="publisher:toodaylab",
                        signal_kind="publisher_lifestyle_culture_signal",
                        headline="德国现代设计发展史新书",
                        licensed_summary="一本梳理德国现代设计的图文新书。",
                        canonical_url="https://www.toodaylab.com/84300",
                        published_at=NOW,
                    ),
                ),
            ),
        ),
    )
    model = _SimpleLiveModel()
    hub = SQLiteWorldPerceptionHub(
        path=sidecar_db,
        sources=(
            SourceProfile(
                adapter=src,
                policy=_LIVE_POLICY,
                poll_interval_seconds=86_400,
                signal_ttl_seconds=86_400,
                raw_retention_seconds=86_400,
            ),
        ),
        wall_clock=lambda: clock[0],
        live_attention=LiveAttentionRuntime(
            world_id=WORLD_ID,
            actor_ref="agent:companion",
            attention_policy_revision="external-attention:live:iso1",
            deployment_mode_revision="live:iso.1",
            worker_id="worker:live",
            context_port=_LedgerContextPort(acceptance, ("cn.culture.toodaylab.lifestyle.v1",)),
            model=model,
            acceptance_port=acc_port,
            merge_wait_seconds=1,
        ),
    )
    try:
        # Poll first so revision exists, then inject a shadow:* exposure row for that exact revision
        assert (await hub.advance_once(observed_at=clock[0])).status == "progressed"
        conn = sqlite3.connect(sidecar_db)
        try:
            rev_ref = conn.execute(
                "SELECT signal_revision_ref FROM external_signal_revisions LIMIT 1"
            ).fetchone()[0]
            conn.execute(
                """
                INSERT INTO external_perception_attention_exposures (
                    signal_revision_ref, attention_policy_revision,
                    deployment_mode_revision, attention_attempt_id, result, exposed_at
                ) VALUES (?, 'external-attention:shadow:s1', 'shadow:rev1', 'att:shadow:1', 'exposed', ?)
                """,
                (rev_ref, NOW.isoformat()),
            )
            conn.commit()
        finally:
            conn.close()

        # Live attention must NOT be suppressed by shadow:* exposure
        assert (await hub.advance_once(observed_at=clock[0])).status == "window_wait"
        clock[0] += timedelta(seconds=2)
        res = await hub.advance_once(observed_at=clock[0])
        assert res.status == "perception_committed"
        assert len(model.requests) == 1
    finally:
        await hub.aclose()


# ---------------------------------------------------------------------------
# 2D.3: Updated 12-source registry validation (toodaylab replaces ftchinese)
# ---------------------------------------------------------------------------


def test_updated_domestic_registry_replaces_ftchinese_and_passes_deployment_validation(
    tmp_path: Path,
) -> None:
    registry = load_external_perception_source_registry(ACTIVE_REGISTRY_PATH)
    health = external_perception_registry_health(registry)

    assert registry.registry_revision == "cn-domestic-12source-live-2026-11-23.2"
    expected_hash = canonical_source_registry_content_hash(
        registry.model_dump(mode="json", exclude={"content_hash"}, exclude_defaults=True)
    )
    assert registry.content_hash == expected_hash
    assert health.enabled_source_count == 12

    all_ids = {src.source_id for src in registry.sources}
    enabled_ids = {src.source_id for src in registry.sources if src.enabled}
    assert all("ftchinese" not in sid for sid in all_ids)
    assert "cn.culture.toodaylab.lifestyle.v1" in enabled_ids

    tooday = next(src for src in registry.sources if src.source_id == "cn.culture.toodaylab.lifestyle.v1")
    assert tooday.adapter_kind == "rss_atom"
    assert tooday.endpoint == "https://www.toodaylab.com/feed"
    assert tooday.allowed_item_hosts == ("www.toodaylab.com",)
    assert tooday.allow_undated_items is False
    assert tooday.policy.may_fetch is True
    assert tooday.policy.may_expose_to_character_model is True
    assert tooday.policy.may_freeze_durable_snapshot is True
    assert tooday.raw_retention_seconds > 1800 + 60

    # D15 red line: zero rsshub sources enabled
    for src in registry.sources:
        if src.adapter_kind == "rsshub":
            assert src.enabled is False
            assert src.policy.may_fetch is False

    # Production factory builds all 12 live source profiles cleanly
    async def _check_factory() -> None:
        async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
            result = build_production_source_profiles(
                deployment_mode="live",
                registry_path=ACTIVE_REGISTRY_PATH,
                http_client=client,
            )
            assert result.status == "ready"
            assert result.reason == "ready"
            assert len(result.source_profiles) == 12
            assert result.registry_content_hash == registry.content_hash

    asyncio.run(_check_factory())

    # deployment.py preflight validation passes live retention & schema checks
    settings = Settings(
        database_path=str(tmp_path / "preflight.sqlite3"),
        world_v2_external_perception_mode="live",
        world_v2_external_perception_source_registry_path=str(ACTIVE_REGISTRY_PATH),
        world_v2_external_perception_sidecar_path=str(tmp_path / "sidecar.sqlite3"),
        world_v2_external_perception_merge_wait_seconds=1800,
    )
    dep = build_external_world_perception_deployment(
        settings=settings,
        world_id=WORLD_ID,
        actor_ref="agent:companion",
        character_interior=object(),  # not reached when ledger has no grant yet
        life=object(),
        scheduler_interval_seconds=60.0,
    )
    # Without a CapabilityGranted row on empty tmp DB, deployment cleanly passes all
    # schema & live retention checks and returns channel_not_configured with exact new hash
    assert dep.status == "disabled"
    assert dep.reason == "channel_not_configured"
    assert dep.registry_revision == registry.registry_revision
    assert dep.registry_content_hash == registry.content_hash


# ---------------------------------------------------------------------------
# Wave 2.1: Multi-Minute slim4 day_sheet KV Stability & aspiration_transition Schema
# ---------------------------------------------------------------------------


def test_slim4_day_sheet_strips_minute_clock_for_multi_minute_kv_cache_stability() -> None:
    from companion_daemon.world_v2.day_skeleton import compile_day_sheet, load_world_day_skeleton

    skeleton = load_world_day_skeleton()
    t1 = datetime(2026, 11, 23, 10, 56, 10, tzinfo=UTC)  # 18:56 Asia/Shanghai
    t2 = datetime(2026, 11, 23, 10, 58, 40, tzinfo=UTC)  # 18:58 Asia/Shanghai
    ds1 = compile_day_sheet(
        logical_at=t1, skeleton=skeleton, academic_phase="学期中", academic_year=3, age=21, season="秋季"
    )
    ds2 = compile_day_sheet(
        logical_at=t2, skeleton=skeleton, academic_phase="学期中", academic_year=3, age=21, season="秋季"
    )
    assert "当地18:56" in ds1
    assert "当地18:58" in ds2

    def _build_wire(turn: int, dt: datetime, day_sheet: str, hhmm: str, mem: str, text: str) -> tuple[str, dict[str, object]]:
        pkt = {
            "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
            "inner_life_snapshot": {
                "cursor": {"ledger_sequence": 200 + turn, "logical_time": dt.isoformat()},
                "materials": {
                    "stable_self": [{"text": "沈知栀，华东师大中文系大三。" * 20, "source_ref": "event:char:" + "a" * 64}],
                    "biographical_context": [
                        {
                            "age": 21,
                            "academic_year": 3,
                            "season": "autumn",
                            "logical_at": dt.isoformat(),
                            "settled_biographical_coordinates": [
                                {"summary": "嘉兴老街书店长大。" * 20, "source_ref": "event:bio:" + "1" * 64}
                            ],
                        }
                    ],
                    "current_activities": [{"text": "在书桌前喝热水整理笔记。" * 10, "source_ref": "event:cur:" + "4" * 64}],
                    "day_sheet": day_sheet,
                    "remembered_material": [{"text": mem, "source_ref": f"event:mem:{turn:064x}"}],
                    "automatic_prefetch": {"items": [{"text": f"勾起：{mem[:40]}", "source_ref": f"event:pre:{turn:064x}"}]},
                    "affect": [
                        {
                            "episode_id": "affect:ep:1",
                            "status": "active",
                            "components": [{"component_id": "c:1", "dimension": "warmth", "intensity_bp": 4500 - turn * 10}],
                        }
                    ],
                    "logical_time": dt.isoformat(),
                    "recent_dialogue": {
                        "stable_turns": [{"speaker": "counterpart", "text": "前文稳定对话"}],
                        "volatile_last_turn": {"speaker": "counterpart", "text": text},
                    },
                },
            },
            "current_trigger_message": {
                "text": text,
                "current_inner_moment": f"此刻时间：{hhmm}（傍晚）；在书桌前。",
            },
        }
        ordered = cache_ordered_inbound_material(pkt)
        # Non-slim4 cache ordering preserves original minute-level day_sheet verbatim
        assert ordered["inner_life_snapshot"]["materials"]["day_sheet"] == day_sheet
        compacted = compact_slim4_inbound_wire(ordered)
        encoded, _ = prepare_reference_view(compacted)
        view = dialogue_tail_inbound_material(encoded)
        return json.dumps(view, ensure_ascii=False, separators=(",", ":")), view

    w1, v1 = _build_wire(1, t1, ds1, "18:56", "上周旧书摊淘到一本泛黄诗集。" * 5, "刚吃完晚饭")
    w2, v2 = _build_wire(2, t2, ds2, "18:58", "去年冬天在老街喝热米酒的故事。" * 5, "今晚冷不冷")

    # 1. slim4 day_sheet is byte-identical across 18:56 and 18:58 and carries date/weekday without minute clock
    slim_ds1 = v1["inner_life_snapshot"]["materials"]["day_sheet"]
    slim_ds2 = v2["inner_life_snapshot"]["materials"]["day_sheet"]
    assert slim_ds1 == slim_ds2
    assert "今天是2026-11-23（周一）" in slim_ds1
    assert "当地18:56" not in slim_ds1
    assert "当地18:58" not in slim_ds2

    # 2. Exact minute clock remains present at the volatile tail
    assert "18:56" in v1["current_trigger_message"]["current_inner_moment"]
    assert "18:58" in v2["current_trigger_message"]["current_inner_moment"]

    # 3. Byte prefix spans the ENTIRE day_sheet right up to remembered_material
    common = os.path.commonprefix([w1, w2])
    assert slim_ds1 in common
    assert "睡前收拾与休息" in common
    assert len(common) / min(len(w1), len(w2)) > 0.72
    assert audit_slim4_context_health(v1).violations == ()
    assert audit_slim4_context_health(v2).violations == ()


def test_aspiration_transition_tool_schema_omits_source_refs_from_required() -> None:
    from companion_daemon.world_v2.character_interior.structured_role import (
        _WorldStimulusAppraisalResult,
    )
    from companion_daemon.world_v2.character_interior.structured_role_tool_contract import (
        StructuredRoleToolContracts,
    )

    def _find_aspiration_object_schema(node: object) -> dict[str, object] | None:
        if isinstance(node, dict):
            if "aspiration_transition" in node:
                asp = node["aspiration_transition"]
                if isinstance(asp, dict) and isinstance(asp.get("anyOf"), list):
                    for branch in asp["anyOf"]:
                        if isinstance(branch, dict) and branch.get("type") == "object":
                            return branch
            for val in node.values():
                found = _find_aspiration_object_schema(val)
                if found is not None:
                    return found
        elif isinstance(node, list):
            for item in node:
                found = _find_aspiration_object_schema(item)
                if found is not None:
                    return found
        return None

    # 1. Direct Pydantic JSON schema omits source_refs from required while keeping it optional in properties
    raw_defs = _WorldStimulusAppraisalResult.model_json_schema(mode="validation")["$defs"]
    asp_def = next(v for k, v in raw_defs.items() if "Aspiration" in k)
    assert "source_refs" not in asp_def.get("required", [])
    assert set(asp_def.get("required", [])) == {"operation", "reason_summary"}
    assert "source_refs" in asp_def["properties"]
    assert "minItems" not in asp_def["properties"]["source_refs"]

    # 2. Forced tool schemas for standard & standard-v8 (hy4-flash / GLM) do NOT require source_refs
    contracts = StructuredRoleToolContracts()
    cap = {"contract": "character-interior-world-stimulus-capability.1", "active_aspirations": []}
    for dialect in ("standard", "standard-v8"):
        contract = contracts.world_stimulus_appraisal(
            capability_payload=cap,
            recall_allowed=False,
            schema_dialect=dialect,
        )
        params = contract.provider_tools[0]["function"]["parameters"]
        asp_obj = _find_aspiration_object_schema(params)
        assert asp_obj is not None
        assert "source_refs" not in asp_obj.get("required", [])
        assert asp_obj.get("required") == ["operation", "reason_summary"]
        assert "source_refs" in asp_obj["properties"]
        assert "minItems" not in asp_obj["properties"]["source_refs"]

    # 3. deepseek-strict-v7 still compiles cleanly and allows empty source_refs array
    strict_contract = contracts.world_stimulus_appraisal(
        capability_payload=cap,
        recall_allowed=False,
        schema_dialect="deepseek-strict-v7",
    )
    strict_asp = _find_aspiration_object_schema(
        strict_contract.provider_tools[0]["function"]["parameters"]
    )
    assert strict_asp is not None
    assert "minItems" not in strict_asp["properties"]["source_refs"]
