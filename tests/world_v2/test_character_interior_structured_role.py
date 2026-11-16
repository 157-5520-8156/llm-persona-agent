from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
from time import perf_counter_ns

import httpx
from jsonschema import Draft202012Validator, ValidationError
import pytest

from companion_daemon.llm import DeepSeekChatModel, provider_invocation_request_hash
from companion_daemon.world_v2.character_interior import CharacterInterior, InteriorOpportunity
from companion_daemon.world_v2.character_interior.contracts import (
    FACET_NAMES,
    _InteriorCapabilityManifest,
)
from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
from companion_daemon.world_v2.character_interior.structured_role import (
    PurposeDecisionContract,
    StructuredCharacterRoleFaculty as _ProductionStructuredCharacterRoleFaculty,
    StructuredRoleResultError,
)
from companion_daemon.world_v2.character_interior.structured_role_tool_contract import (
    StructuredRoleToolContracts,
)
from companion_daemon.world_v2.character_interior.production import (
    compose_fixture_character_interior,
)
from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
from companion_daemon.world_v2.schemas import ProjectionCursor


_NOW = datetime(2026, 8, 4, 14, 0, tzinfo=UTC)
_CURSOR = ProjectionCursor(
    world_revision=23,
    deliberation_revision=11,
    ledger_sequence=71,
)

_TEST_GENERIC_CONTRACT = PurposeDecisionContract(
    purpose="generic",
    payload_contract="test-character-interior-generic-decision.1",
    capability_kind=None,
)


class StructuredCharacterRoleFaculty(_ProductionStructuredCharacterRoleFaculty):
    """Install the open generic purpose only inside this contract test module."""

    def __init__(self, *args, purpose_contracts=(), **kwargs):  # type: ignore[no-untyped-def]
        super().__init__(
            *args,
            purpose_contracts=(_TEST_GENERIC_CONTRACT, *purpose_contracts),
            **kwargs,
        )


class _Projection:
    async def project(self, *, subject):
        del subject
        return {
            "world_id": "world:test",
            "actor_ref": "character:zhizhi",
            "cursor": _CURSOR,
            "logical_time": _NOW,
            "situation": {
                "availability": "available",
                "content": {"activity": "sorting photos after lunch"},
                "source_refs": ("source:situation",),
            },
            "continuity": {
                "availability": "available",
                "content": {"open_thread": "a place mentioned earlier"},
                "source_refs": ("source:continuity",),
            },
            "facets": {
                name: {
                    "availability": "available",
                    "content": {"summary": f"current {name}"},
                    "source_refs": (f"source:{name}",),
                }
                for name in FACET_NAMES
            },
        }


class _ProjectionOnlyRole:
    name = "projection-only-test-role"

    async def experience(self, request):  # pragma: no cover - projection only
        raise AssertionError(request)

    async def consider(self, request):  # pragma: no cover - projection only
        raise AssertionError(request)


class _QueueModel:
    model = "deepseek-chat"

    def __init__(self, *responses: object) -> None:
        self.responses = list(responses)
        self.calls: list[tuple[list[dict[str, str]], float]] = []
        self.fallback = _ForbiddenFallback()

    async def complete(self, messages, *, temperature=0.8):
        self.calls.append((messages, temperature))
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    async def complete_json(
        self,
        messages,
        *,
        temperature=0.8,
        tools=None,
        tool_choice=None,
    ):
        del tools, tool_choice
        return await self.complete(messages, temperature=temperature)


class _RequiredToolQueueModel(_QueueModel):
    supports_required_tool_choice = True

    def __init__(self, *responses: object) -> None:
        super().__init__(*responses)
        self.tool_calls: list[tuple[list[dict[str, object]], object]] = []

    async def complete_json(
        self,
        messages,
        *,
        temperature=0.8,
        tools,
        tool_choice,
    ):
        self.calls.append((messages, temperature))
        self.tool_calls.append((tools, tool_choice))
        result = self.responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result


class _StrictToolQueueModel(_RequiredToolQueueModel):
    supports_strict_tool_choice = True


class _FailingRequiredToolModel:
    model = "required-tool-failure"
    supports_required_tool_choice = True

    def __init__(self) -> None:
        self.forced_calls = 0
        self.plain_calls = 0

    async def complete_json(
        self,
        messages,
        *,
        temperature=0.8,
        tools,
        tool_choice,
    ):
        del messages, temperature, tools, tool_choice
        self.forced_calls += 1
        raise TypeError("provider required-tool transport failed")

    async def complete(self, messages, *, temperature=0.8):
        del messages, temperature
        self.plain_calls += 1
        return _result(status="silent")


class _ForbiddenFallback:
    def __init__(self) -> None:
        self.calls = 0

    async def complete(self, messages, *, temperature=0.8):  # pragma: no cover
        del messages, temperature
        self.calls += 1
        return '{"status":"silent"}'


def _manifest(*tokens: str, kind: str = "media_selection") -> _InteriorCapabilityManifest:
    payload: dict[str, object] = {"offered_tokens": list(tokens)}
    if kind == "expression_reconsideration":
        payload["allowed_dispositions"] = list(tokens)
    if kind == "private_impression_reflection":
        payload.update(
            {
                "short_tokens": list(tokens),
                "anchor_short_tokens": list(tokens[:1]),
                "existing_impression_short_tokens": list(tokens[1:]),
                "expiry_conditions": [
                    "until_appraisal_contradicted",
                    "until_counter_evidence",
                    "until_relationship_stage_changes",
                    "one_month_without_support",
                ],
            }
        )
    payload_json = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _InteriorCapabilityManifest(
        capability_ref=f"capability:{kind}:71",
        capability_kind=kind,
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )


def _proactive_manifest() -> _InteriorCapabilityManifest:
    payload_json = json.dumps(
        {
            "contract": "character-interior-proactive-capability.1",
            "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
            "source_opportunity": {"source_kind": "spontaneous_contact"},
            "target_ref": "user:primary",
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _InteriorCapabilityManifest(
        capability_ref="capability:proactive:test",
        capability_kind="proactive_contact",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )


def _world_stimulus_manifest() -> _InteriorCapabilityManifest:
    payload_json = json.dumps(
        {
            "contract": "character-interior-world-stimulus-capability.1",
            "process_kind": "settled_world_appraisal",
            "stimulus_kind": "settled_world_occurrence",
            "source_event": {
                "event_id": "source:world-occurrence",
                "event_type": "WorldOccurrenceSettled",
            },
            "result_choices": ["no_change", "activate"],
            "relationship_subject_refs": [],
            "active_affect_heads": [],
            "affect_target_lower_bounds": {"bounds": []},
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _InteriorCapabilityManifest(
        capability_ref="capability:world-stimulus:test",
        capability_kind="world_stimulus_appraisal",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        source_refs=("source:private_self", "source:world-occurrence"),
    )


def _private_impression_manifest(
    *,
    existing_impression_short_tokens: tuple[str, ...] = ("s2",),
) -> _InteriorCapabilityManifest:
    payload_json = json.dumps(
        {
            "contract": "character-interior-private-impression-capability.1",
            "offered_tokens": ["s0", "s1", "s2"],
            "short_tokens": ["s0", "s1", "s2"],
            "anchor_short_tokens": ["s0"],
            "existing_impression_short_tokens": list(existing_impression_short_tokens),
            "expiry_conditions": [
                "until_appraisal_contradicted",
                "until_counter_evidence",
                "until_relationship_stage_changes",
                "one_month_without_support",
            ],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _InteriorCapabilityManifest(
        capability_ref="capability:private-impression:test",
        capability_kind="private_impression_reflection",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        source_refs=("source:private_self", "source:appraisal"),
    )


def _tokenized_private_impression_manifest() -> _InteriorCapabilityManifest:
    semantic_source_ref = "appraisal:source:0"
    authority_source_ref = "source:private_self"
    payload_json = json.dumps(
        {
            "contract": "character-interior-private-impression-capability.1",
            "reflection_sources": [
                {
                    "source_ref": semantic_source_ref,
                    "authority_event_ref": authority_source_ref,
                    "source_kind": "appraisal",
                    "short_token": "s0",
                    "value_json": json.dumps(
                        {"summary": "A source-bound tentative appraisal."},
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    ),
                }
            ],
            "short_tokens": ["s0"],
            "existing_impression_short_tokens": [],
            "anchor_short_tokens": ["s0"],
            "token_map": {"s0": semantic_source_ref},
            "anchor_source_refs": [semantic_source_ref],
            "expiry_conditions": ["until_counter_evidence"],
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _InteriorCapabilityManifest(
        capability_ref="capability:private-impression:tokenized",
        capability_kind="private_impression_reflection",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        source_refs=(authority_source_ref,),
    )


def _memory_retention_manifest(
    *,
    kind: str = "fact_memory_retention",
) -> _InteriorCapabilityManifest:
    payload = {
        "source_kind": (
            "verified_user_fact"
            if kind == "fact_memory_retention"
            else "companion_lived_experience"
        ),
        "predicate_code": "preference.likes",
        (
            "verified_source_text"
            if kind == "fact_memory_retention"
            else "verified_experience_text"
        ): (
            "用户明确说过自己喜欢乌龙茶。"
            if kind == "fact_memory_retention"
            else "她记得那次一起在雨里赶末班车。"
        ),
    }
    payload_json = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return _InteriorCapabilityManifest(
        capability_ref=f"capability:{kind}:71",
        capability_kind=kind,
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )


def _private_impression_result(*, status: str = "no_change") -> str:
    if status == "no_change":
        proposal = []
    else:
        proposal = [
            {
                "proposal_type": "private_impression_transition",
                "decision": "retain",
                "predecessor_refs": [],
                "source_refs": ["s0"],
                "reflection_summary": "A tentative interpretation remains revisable.",
                "confidence_bp": 5_500,
                "expiry_condition": "until_counter_evidence",
            }
        ]
    return json.dumps(
        {
            "status": status,
            "summary": "The moment has a tentative private meaning." if proposal else "No new private reading formed.",
            "attended_source_refs": ["source:private_self"],
            "decision": None,
            "recall_query": None,
            "proposals": proposal,
        },
        ensure_ascii=False,
    )


def _world_stimulus_no_change_result() -> str:
    return json.dumps(
        {
            "status": "no_change",
            "summary": "这次变化没有让我需要立刻调整什么。",
            "attended_source_refs": ["source:private_self"],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "world_stimulus_appraisal_result",
                    "decision": "no_change",
                    "brief_rationale": "我看到了，但现在没有形成新的感受。",
                    "behavior_tendency": "继续做自己的事",
                    "stance": "暂时保持原来的看法",
                    "display_strategy": "不对外表达",
                    "confidence": 5600,
                    "meaning_candidates": None,
                    "attribution": None,
                    "severity": None,
                    "expiry": None,
                    "affect_transition": None,
                    "relationship_signal": None,
                    "aspiration_transition": None,
                    "experience_transition": None,
                }
            ],
        },
        ensure_ascii=False,
    )


def _proactive_provider_payload_schema() -> dict[str, object]:
    contract = StructuredRoleToolContracts().proactive_contact(
        capability_payload=_proactive_manifest().payload,
        recall_allowed=True,
    )
    function = contract.provider_tools[0]["function"]
    parameters = function["parameters"]
    decision_branch = parameters["anyOf"][0]
    return decision_branch["properties"]["decision"]["properties"]["payload"]


def _strict_proactive_contract():
    return StructuredRoleToolContracts().proactive_contact(
        capability_payload=_proactive_manifest().payload,
        recall_allowed=True,
        schema_dialect="deepseek-strict",
    )


def _silent_proactive_role_object() -> dict[str, object]:
    return json.loads(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "timing_choice": "silent",
                    "cadence": "conversational",
                    "beats": [],
                    "stance": "private",
                    "brief_rationale": "not sending",
                    "impulse_summary": "thought of them",
                    "confidence": 5000,
                    "world_claims": [],
                },
            },
        )
    )


def _valid_proactive_payload(**updates: object) -> dict[str, object]:
    value: dict[str, object] = {
        "timing_choice": "now",
        "cadence": "conversational",
        "beats": [{"modality": "text", "text": "想到你了。"}],
        "stance": "warm",
        "brief_rationale": "I want to say this now.",
        "impulse_summary": "The counterpart crossed my mind.",
        "confidence": 6500,
        "world_claims": [],
    }
    value.update(updates)
    return value


def _source_bound_media_manifest() -> _InteriorCapabilityManifest:
    payload_json = json.dumps(
        {
            "candidates": [
                {
                    "token": "media-token:source-bound",
                    "source_refs": ["event:image-evidence:1"],
                }
            ]
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    import hashlib

    return _InteriorCapabilityManifest(
        capability_ref="capability:media-selection:source-bound",
        capability_kind="media_selection",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        source_refs=("source:private_self", "event:image-evidence:1"),
    )


def _life_development_manifest() -> _InteriorCapabilityManifest:
    opens_at = _NOW + timedelta(hours=2)
    closes_at = _NOW + timedelta(hours=4)
    opportunity = {
        "decision": "propose",
        "authored_subject_ref": "character:zhizhi",
        "causal_authority": "character_choice",
        "outcome_resolution_authority": "character_choice",
        "premise_scope": "external_opportunity",
        "premise": "朋友临时问她要不要一起去看露天电影。",
        "premise_claim_refs": ["local:claim:screening"],
        "claim_declarations": [
            {
                "claim_id": "local:claim:screening",
                "summary": "今晚有一场可以自由参加的露天电影。",
                "scope": "novel_world_generation",
                "subject_scope": "world_environment",
                "source_refs": [],
            }
        ],
        "timing": {
            "mode": "later",
            "opens_at": opens_at.isoformat(),
            "closes_at": closes_at.isoformat(),
        },
        "anchor_refs": ["source:private_self"],
        "entity_refs": ["npc:friend"],
        "privacy_class": "shareable",
        "outcomes": [
            {
                "experienced_by_ref": "character:zhizhi",
                "text": "电影按计划放完了。",
                "privacy_class": "shareable",
                "relative_plausibility_weight": 1,
                "claim_refs": ["local:claim:screening"],
                "provisional_npcs": [],
                "dynamic_life_direction": None,
            },
            {
                "experienced_by_ref": "character:zhizhi",
                "text": "临时下雨，放映提前结束了。",
                "privacy_class": "shareable",
                "relative_plausibility_weight": 1,
                "claim_refs": ["local:claim:screening"],
                "provisional_npcs": [],
                "dynamic_life_direction": None,
            },
        ],
    }
    payload_json = json.dumps(
        {
            "external_opportunity": opportunity,
            "executable_envelope": {
                "opens_at": opens_at.isoformat(),
                "closes_at": closes_at.isoformat(),
                "participant_refs": ["npc:friend"],
            },
            "active_aspiration_source_refs": ["aspiration:travel"],
            "output_contract": {
                "no_op": {"decision": "no_op"},
                "accept": {"decision": "accept"},
            },
            "cross_field_authority": {
                "contract_version": "life-development-character-choice-authority.2"
            },
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    import hashlib

    return _InteriorCapabilityManifest(
        capability_ref="capability:life-development-choice:71",
        capability_kind="life_development_choice",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )


async def _request(
    *,
    phase: str = "consider",
    purpose: str = "generic",
    capability_manifest: _InteriorCapabilityManifest | None = None,
    correction_ordinal: int = 0,
    correction_failure_code: str | None = None,
    correction_failure_detail: str | None = None,
) -> _InteriorRoleRequest:
    opportunity = InteriorOpportunity(
        opportunity_ref="opportunity:71",
        inner_turn_ref="turn:71",
        world_id="world:test",
        actor_ref="character:zhizhi",
        trigger_ref="trigger:71",
        cursor=_CURSOR,
        logical_time=_NOW,
        purpose=purpose,
        source_refs=("source:private_self",),
        capability_manifest=capability_manifest,
        context_note="One source-bound opportunity became available.",
    )
    interior = CharacterInterior(projection=_Projection(), role=_ProjectionOnlyRole())
    snapshot = await interior.project(opportunity)
    return _InteriorRoleRequest(
        inner_turn_id="character-inner-turn:test:71",
        phase=phase,
        subject_ref="subject:71",
        trigger_ref="trigger:71",
        purpose=purpose,
        context_note=opportunity.context_note,
        subject_source_refs=opportunity.source_refs,
        capability_manifest=capability_manifest,
        snapshot=snapshot,
        correction_ordinal=correction_ordinal,
        correction_failure_code=correction_failure_code,
        correction_failure_detail=correction_failure_detail,
    )


def _result(
    *,
    status: str,
    decision: dict[str, object] | None = None,
    recall_query: str | None = None,
) -> str:
    return json.dumps(
        {
            "status": status,
            "summary": f"private {status}",
            "attended_source_refs": ["source:private_self"],
            "decision": decision,
            "recall_query": recall_query,
            "proposals": [],
        },
        ensure_ascii=False,
    )


def _life_choice_result(completion: dict[str, object]) -> str:
    return _result(
        status="decision",
        decision={
            "source_refs": ["source:private_self"],
            "payload": {"completion": completion},
        },
    )


@pytest.mark.asyncio
async def test_consider_preserves_model_silence_without_substitute_message() -> None:
    model = _QueueModel(_result(status="silent"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.consider(await _request())

    assert result["status"] == "silent"
    assert result["decision"] is None
    assert result["summary"] == "private silent"
    assert result["author_lineage"]["model_id"] == "deepseek-chat"
    assert len(model.calls) == 1


@pytest.mark.asyncio
async def test_decision_is_source_capability_and_author_lineage_bound() -> None:
    manifest = _manifest("media-token:1", "media-token:2")
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "decision": "select",
                    "selected_token": "media-token:2",
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    result = await role.consider(
        await _request(purpose="media_selection", capability_manifest=manifest)
    )

    assert result["decision"] == {
        "contract": "character-interior-purpose-decision.1",
        "purpose": "media_selection",
        "source_refs": ["source:private_self"],
        "capability_ref": manifest.capability_ref,
        "capability_payload_hash": manifest.payload_hash,
        "payload": {
            "contract": "character-interior-media-selection-decision.1",
            "decision": "select",
            "selected_token": "media-token:2",
        },
    }
    lineage = result["author_lineage"]
    assert lineage["contract"] == "character-interior-author-lineage.1"
    assert lineage["model_id"] == "deepseek-chat-v4"
    assert lineage["model_call_id"].startswith("model-call:character-interior:sha256:")
    assert lineage["request_hash"].startswith("sha256:")
    assert lineage["response_hash"].startswith("sha256:")
    assert lineage["attempt_ordinal"] == 0
    assert lineage["parent_model_call_id"] is None


@pytest.mark.asyncio
async def test_bare_decision_payload_closes_over_pinned_attended_source_refs() -> None:

    manifest = _manifest("media-token:1", "media-token:2")
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "decision": "select",
                "selected_token": "media-token:2",
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    result = await role.consider(await _request(purpose="media_selection", capability_manifest=manifest))

    assert result["decision"] == {
        "contract": "character-interior-purpose-decision.1",
        "purpose": "media_selection",
        "source_refs": ["source:private_self"],
        "capability_ref": manifest.capability_ref,
        "capability_payload_hash": manifest.payload_hash,
        "payload": {
            "contract": "character-interior-media-selection-decision.1",
            "decision": "select",
            "selected_token": "media-token:2",
        },
    }


@pytest.mark.asyncio
async def test_bare_decision_payload_without_attended_sources_stays_invalid() -> None:
    manifest = _manifest("media-token:1", "media-token:2")
    model = _RequiredToolQueueModel(
        json.dumps(
            {
                "status": "decision",
                "summary": "A choice without an authored source binding.",
                "attended_source_refs": [],
                "decision": {"decision": "select", "selected_token": "media-token:2"},
                "recall_query": None,
                "proposals": [],
            }
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    with pytest.raises(StructuredRoleResultError, match="role_result_schema_invalid"):
        await role.consider(await _request(purpose="media_selection", capability_manifest=manifest))


@pytest.mark.asyncio
async def test_typed_proposal_duplicate_decision_echo_is_not_a_second_choice() -> None:
    manifest = _manifest("appraisal:h1", kind="private_impression_reflection")
    model = _RequiredToolQueueModel(
        _result(
            status="transition",
            decision=None,
        )
    )
    raw = json.loads(model.responses[0])
    raw["decision"] = "retain"
    raw["proposals"] = [
        {
            "proposal_type": "private_impression_transition",
            "decision": "retain",
            "predecessor_refs": [],
            "source_refs": ["appraisal:h1"],
            "reflection_summary": "A tentative impression remains open.",
            "confidence_bp": 5000,
            "expiry_condition": "one_month_without_support",
        }
    ]
    model.responses[0] = json.dumps(raw)
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    result = await role.experience(
        await _request(
            phase="experience",
            purpose="private_impression_reflection",
            capability_manifest=manifest,
        )
    )

    assert result["decision"] is None
    assert result["proposals"][0]["payload"]["decision"] == "retain"


@pytest.mark.asyncio
async def test_typed_proposal_in_generic_slot_keeps_its_authored_semantics() -> None:
    manifest = _manifest("appraisal:h1", kind="private_impression_reflection")
    proposal = {
        "proposal_type": "private_impression_transition",
        "decision": "retain",
        "predecessor_refs": [],
        "source_refs": ["appraisal:h1"],
        "reflection_summary": "A tentative impression remains open.",
        "confidence_bp": 5000,
        "expiry_condition": "one_month_without_support",
    }
    model = _RequiredToolQueueModel(
        json.dumps(
            {
                "status": "decision",
                "summary": "A tentative impression remains open.",
                "attended_source_refs": ["source:private_self"],
                "decision": proposal,
                "recall_query": None,
                "proposals": [],
            }
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    result = await role.experience(
        await _request(
            phase="experience",
            purpose="private_impression_reflection",
            capability_manifest=manifest,
        )
    )

    assert result["status"] == "transition"
    assert result["decision"] is None
    assert result["proposals"][0]["payload"]["decision"] == "retain"


@pytest.mark.asyncio
async def test_life_choice_nested_payload_is_wrapped_without_changing_authored_choice() -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"decision": "no_op"},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    result = await role.consider(
        await _request(
            purpose="life_development_choice",
            capability_manifest=_life_development_manifest(),
        )
    )

    assert result["decision"]["payload"]["completion"]["decision"] == "no_op"
    assert result["decision"]["payload"]["contract"] == (
        "character-interior-life-development-choice.2"
    )


@pytest.mark.asyncio
async def test_life_choice_uses_one_versioned_forced_tool_and_preserves_accept_choice() -> None:
    manifest = _life_development_manifest()
    completion = {
        "decision": "accept",
        "intention_summary": "我想和朋友一起去看露天电影。",
        "importance_bp": 5200,
        "opens_at": (_NOW + timedelta(hours=2, minutes=30)).isoformat(),
        "closes_at": (_NOW + timedelta(hours=3, minutes=30)).isoformat(),
        "participant_refs": ["npc:friend"],
        "crystallized_aspiration_source_ref": "aspiration:travel",
    }
    model = _RequiredToolQueueModel(_life_choice_result(completion))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.consider(
        await _request(
            purpose="life_development_choice",
            capability_manifest=manifest,
        )
    )

    assert result["decision"]["payload"]["completion"]["decision"] == "accept"
    assert result["decision"]["payload"]["contract"] == (
        "character-interior-life-development-choice.2"
    )
    assert result["decision"]["payload"]["completion"]["participant_refs"] == [
        "npc:friend"
    ]
    assert model.tool_calls[0][1] == {
        "type": "function",
        "function": {"name": "character_role_life_development_choice_v2"},
    }


def test_life_choice_tool_schema_binds_participants_and_aspiration_sources() -> None:
    manifest = _life_development_manifest()
    contract = StructuredRoleToolContracts().life_development_choice(
        capability_payload=manifest.payload,
        source_refs=manifest.source_refs,
        recall_allowed=False,
    )
    parameters = contract.provider_tools[0]["function"]["parameters"]
    Draft202012Validator.check_schema(parameters)

    decision_branch = parameters["anyOf"][0]
    payload = decision_branch["properties"]["decision"]["properties"]["payload"]
    completion = payload["properties"]["completion"]
    accept = next(
        branch
        for branch in completion["anyOf"]
        if branch["properties"]["decision"].get("const") == "accept"
    )
    assert accept["properties"]["participant_refs"]["items"]["enum"] == [
        "npc:friend"
    ]
    assert accept["properties"]["participant_refs"]["uniqueItems"] is True
    assert accept["properties"]["crystallized_aspiration_source_ref"]["anyOf"][0][
        "enum"
    ] == ["aspiration:travel"]

    validator = Draft202012Validator(parameters)
    valid = {
        "status": "decision",
        "summary": "I want to take this opportunity.",
        "attended_source_refs": ["source:private_self"],
        "decision": {
            "source_refs": ["source:private_self"],
            "payload": {
                "completion": {
                    "decision": "accept",
                    "intention_summary": "和朋友去看电影。",
                    "importance_bp": 5000,
                    "opens_at": (_NOW + timedelta(hours=2, minutes=30)).isoformat(),
                    "closes_at": (_NOW + timedelta(hours=3, minutes=30)).isoformat(),
                    "participant_refs": ["npc:friend"],
                    "crystallized_aspiration_source_ref": "aspiration:travel",
                }
            },
        },
        "recall_query": None,
        "proposals": [],
    }
    assert list(validator.iter_errors(valid)) == []
    invalid = json.loads(json.dumps(valid))
    invalid["decision"]["payload"]["completion"]["participant_refs"] = [
        "npc:not-offered"
    ]
    with pytest.raises(ValidationError):
        validator.validate(invalid)
    for missing_fields in (("opens_at",), ("closes_at",), ("opens_at", "closes_at")):
        missing_timing = json.loads(json.dumps(valid))
        for field in missing_fields:
            del missing_timing["decision"]["payload"]["completion"][field]
        with pytest.raises(ValidationError):
            validator.validate(missing_timing)
    for null_fields in (("opens_at",), ("closes_at",), ("opens_at", "closes_at")):
        null_timing = json.loads(json.dumps(valid))
        for field in null_fields:
            null_timing["decision"]["payload"]["completion"][field] = None
        with pytest.raises(ValidationError):
            validator.validate(null_timing)
    no_op = json.loads(_life_choice_result({"decision": "no_op"}))
    assert list(validator.iter_errors(no_op)) == []

    empty_participants = dict(manifest.payload)
    empty_participants["external_opportunity"] = dict(
        manifest.payload["external_opportunity"]
    )
    empty_participants["external_opportunity"]["entity_refs"] = []
    empty_contract = StructuredRoleToolContracts().life_development_choice(
        capability_payload=empty_participants,
        source_refs=manifest.source_refs,
        recall_allowed=False,
    )
    empty_parameters = empty_contract.provider_tools[0]["function"]["parameters"]
    Draft202012Validator.check_schema(empty_parameters)
    empty_decision_branch = empty_parameters["anyOf"][0]
    empty_payload = empty_decision_branch["properties"]["decision"]["properties"]["payload"]
    empty_accept = next(
        branch
        for branch in empty_payload["properties"]["completion"]["anyOf"]
        if branch["properties"]["decision"].get("const") == "accept"
    )
    assert empty_accept["properties"]["participant_refs"]["maxItems"] == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("choice", ["accept", "no_op", "accept_null", "accept_missing"])
async def test_life_choice_required_window_contract_reaches_deepseek_http_boundary(
    choice: str,
) -> None:
    captured: dict[str, object] = {}
    completion: dict[str, object] = {
        "decision": "accept",
        "intention_summary": "我想和朋友一起去看露天电影。",
        "importance_bp": 5200,
        "opens_at": "2026-08-04T16:30:00Z",
        "closes_at": "2026-08-04T17:30:00Z",
        "participant_refs": ["npc:friend"],
        "crystallized_aspiration_source_ref": "aspiration:travel",
    }
    if choice == "no_op":
        completion = {"decision": "no_op"}
    elif choice == "accept_null":
        completion.update(opens_at=None, closes_at=None)
    elif choice == "accept_missing":
        del completion["opens_at"]
        del completion["closes_at"]
    raw_result = _life_choice_result(completion)

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "character_role_life_development_choice_v2",
                                        "arguments": raw_result,
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        )

    model = DeepSeekChatModel(
        "key",
        "https://api.deepseek.com",
        "deepseek-v4-flash",
        thinking_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    try:
        role = StructuredCharacterRoleFaculty(
            model=model,
            model_id="deepseek-v4-flash",
        )
        request = await _request(
            purpose="life_development_choice",
            capability_manifest=_life_development_manifest(),
        )
        if choice in {"accept_null", "accept_missing"}:
            with pytest.raises(StructuredRoleResultError) as raised:
                await role.consider(request)
            assert raised.value.code == "invalid_character_output"
            assert "opens_at" in raised.value.detail
            assert "closes_at" in raised.value.detail
        else:
            result = await role.consider(request)
            assert result["decision"]["payload"] == {
                "contract": "character-interior-life-development-choice.2",
                "completion": completion,
            }
    finally:
        await model.aclose()

    assert "response_format" not in captured
    assert captured["tool_choice"] == {
        "type": "function",
        "function": {"name": "character_role_life_development_choice_v2"},
    }
    tools = captured["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    assert tools[0]["function"]["name"] == "character_role_life_development_choice_v2"
    validator = Draft202012Validator(tools[0]["function"]["parameters"])
    if choice in {"accept_null", "accept_missing"}:
        with pytest.raises(ValidationError):
            validator.validate(json.loads(raw_result))
    else:
        validator.validate(json.loads(raw_result))


@pytest.mark.asyncio
async def test_life_choice_without_required_tool_support_fails_closed() -> None:
    model = _QueueModel(_life_choice_result({"decision": "no_op"}))

    with pytest.raises(StructuredRoleResultError) as raised:
        await StructuredCharacterRoleFaculty(
            model=model,
            model_id="plain-json-only",
        ).consider(
            await _request(
                purpose="life_development_choice",
                capability_manifest=_life_development_manifest(),
            )
        )

    assert raised.value.code == "required_tool_choice_unsupported"
    assert model.calls == []


@pytest.mark.asyncio
async def test_correction_prompt_includes_exact_wire_failure_detail() -> None:
    model = _QueueModel(_result(status="silent"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    await role.consider(
        await _request(
            correction_ordinal=1,
            correction_failure_code="role_result_schema_invalid",
            correction_failure_detail=(
                "private impression predecessors must also be selected sources"
            ),
        )
    )

    correction = json.loads(model.calls[0][0][1]["content"])["correction"]
    assert correction["failure_detail"].startswith(
        "private impression predecessors must also be selected sources"
    )


@pytest.mark.asyncio
async def test_outcome_selection_is_one_capability_bound_interior_decision() -> None:
    manifest = _manifest(
        "candidate:quiet-afternoon",
        "candidate:unexpected-invitation",
        kind="outcome_selection",
    )
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "selected_token": "candidate:unexpected-invitation",
                    "adopt_proposed_life_direction": False,
                    "character_life_direction": None,
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    result = await role.consider(
        await _request(purpose="outcome_selection", capability_manifest=manifest)
    )

    assert result["decision"] == {
        "contract": "character-interior-purpose-decision.1",
        "purpose": "outcome_selection",
        "source_refs": ["source:private_self"],
        "capability_ref": manifest.capability_ref,
        "capability_payload_hash": manifest.payload_hash,
        "payload": {
            "contract": "character-interior-outcome-selection-decision.1",
            "selected_token": "candidate:unexpected-invitation",
            "adopt_proposed_life_direction": False,
            "character_life_direction": None,
        },
    }


@pytest.mark.asyncio
async def test_outcome_selection_rejects_a_candidate_outside_the_manifest() -> None:
    role = StructuredCharacterRoleFaculty(
        model=_RequiredToolQueueModel(
            _result(
                status="decision",
                decision={
                    "source_refs": ["source:private_self"],
                    "payload": {
                        "selected_token": "candidate:not-offered",
                        "adopt_proposed_life_direction": False,
                        "character_life_direction": None,
                    },
                },
            )
        ),
        model_id="deepseek-chat-v4",
    )

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="outcome_selection",
                capability_manifest=_manifest(
                    "candidate:offered",
                    kind="outcome_selection",
                ),
            )
        )

    assert raised.value.code == "selected_token_not_offered"


@pytest.mark.asyncio
async def test_outcome_selection_rejects_adopt_without_proposed_objective_direction() -> None:
    role = StructuredCharacterRoleFaculty(
        model=_RequiredToolQueueModel(
            _result(
                status="decision",
                decision={
                    "source_refs": ["source:private_self"],
                    "payload": {
                        "selected_token": "candidate:unexpected-invitation",
                        "adopt_proposed_life_direction": True,
                        "character_life_direction": None,
                    },
                },
            )
        ),
        model_id="deepseek-chat-v4",
    )

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="outcome_selection",
                capability_manifest=_manifest(
                    "candidate:unexpected-invitation",
                    kind="outcome_selection",
                ),
            )
        )

    assert raised.value.code == "role_result_schema_invalid"
    assert "proposed_objective_direction" in raised.value.detail


@pytest.mark.asyncio
async def test_outcome_selection_accepts_adopt_when_candidate_offers_objective_direction() -> None:
    payload = {
        "offered_tokens": ["candidate:unexpected-invitation"],
        "allow_character_life_direction": True,
        "candidates": [
            {
                "token": "candidate:unexpected-invitation",
                "proposed_objective_direction": {
                    "context_tags": ["role:intern"],
                    "supersedes_context_tag_prefixes": ["role:"],
                    "duration_days": 90,
                    "summary": "接下来几个月都在出版社实习。",
                },
            }
        ],
    }
    payload_json = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    manifest = _InteriorCapabilityManifest(
        capability_ref="capability:outcome_selection:adopt",
        capability_kind="outcome_selection",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )
    role = StructuredCharacterRoleFaculty(
        model=_RequiredToolQueueModel(
            _result(
                status="decision",
                decision={
                    "source_refs": ["source:private_self"],
                    "payload": {
                        "selected_token": "candidate:unexpected-invitation",
                        "adopt_proposed_life_direction": True,
                        "character_life_direction": None,
                    },
                },
            )
        ),
        model_id="deepseek-chat-v4",
    )

    result = await role.consider(
        await _request(purpose="outcome_selection", capability_manifest=manifest)
    )

    assert result["decision"]["payload"]["adopt_proposed_life_direction"] is True


@pytest.mark.asyncio
async def test_outcome_selection_uses_one_versioned_forced_tool() -> None:
    manifest = _manifest(
        "candidate:quiet-afternoon",
        "candidate:unexpected-invitation",
        kind="outcome_selection",
    )
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "selected_token": "candidate:unexpected-invitation",
                    "adopt_proposed_life_direction": False,
                    "character_life_direction": None,
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.consider(
        await _request(purpose="outcome_selection", capability_manifest=manifest)
    )

    assert result["decision"]["payload"]["selected_token"] == (
        "candidate:unexpected-invitation"
    )
    assert len(model.tool_calls) == 1
    tools, tool_choice = model.tool_calls[0]
    assert tool_choice == {
        "type": "function",
        "function": {"name": "character_role_outcome_selection_v1"},
    }
    assert len(tools) == 1
    assert tools[0]["function"]["name"] == "character_role_outcome_selection_v1"


def test_outcome_selection_tool_schema_closes_offered_tokens_and_direction() -> None:
    contract = StructuredRoleToolContracts().outcome_selection(
        capability_payload=_manifest(
            "candidate:quiet-afternoon",
            "candidate:unexpected-invitation",
            kind="outcome_selection",
        ).payload,
        source_refs=("source:private_self",),
        recall_allowed=True,
    )
    parameters = contract.provider_tools[0]["function"]["parameters"]
    Draft202012Validator.check_schema(parameters)
    decision = next(
        branch
        for branch in parameters["anyOf"]
        if branch["properties"]["status"]["enum"] == ["decision"]
    )
    payload = decision["properties"]["decision"]["properties"]["payload"]
    assert payload["properties"]["selected_token"]["enum"] == [
        "candidate:quiet-afternoon",
        "candidate:unexpected-invitation",
    ]
    decision_source_refs = decision["properties"]["decision"]["properties"]["source_refs"]
    assert decision_source_refs["minItems"] == 1
    assert decision_source_refs["maxItems"] == 1
    assert decision_source_refs["items"]["enum"] == ["source:private_self"]
    assert decision_source_refs["prefixItems"] == [{"const": "source:private_self"}]
    assert payload["required"] == [
        "selected_token",
        "adopt_proposed_life_direction",
        "character_life_direction",
    ]
    assert payload["properties"]["adopt_proposed_life_direction"]["type"] == "boolean"
    assert payload["properties"]["character_life_direction"] == {"type": "null"}
    assert set(parameters["anyOf"][1]["properties"]["status"]["enum"]) == {
        "recall_request"
    }

    direction_contract = StructuredRoleToolContracts().outcome_selection(
        capability_payload={
            **_manifest(
                "candidate:quiet-afternoon",
                "candidate:unexpected-invitation",
                kind="outcome_selection",
            ).payload,
            "allow_character_life_direction": True,
        },
        source_refs=("source:private_self",),
        recall_allowed=False,
    )
    direction_parameters = direction_contract.provider_tools[0]["function"]["parameters"]
    Draft202012Validator.check_schema(direction_parameters)
    direction_branch = direction_parameters["anyOf"][0]
    direction_payload = direction_branch["properties"]["decision"]["properties"]["payload"]
    assert direction_payload["properties"]["character_life_direction"].get("anyOf")
    assert len(direction_parameters["anyOf"]) == 1
    Draft202012Validator(direction_parameters).validate(
        {
            "status": "decision",
            "summary": "A possibility feels worth carrying.",
            "attended_source_refs": [],
            "decision": {
                "source_refs": ["source:private_self"],
                "payload": {
                    "selected_token": "candidate:unexpected-invitation",
                    "adopt_proposed_life_direction": False,
                    "character_life_direction": {
                        "coordinate_ref": "biography:direction.new-project",
                        "summary": "keep making room for work that feels like mine",
                        "context_tags": ["direction.experiment"],
                        "replaces_context_tag_prefixes": ["direction.old-plan"],
                        "privacy_class": "personal",
                    },
                },
            },
            "recall_query": None,
            "proposals": [],
        }
    )


@pytest.mark.asyncio
async def test_outcome_selection_without_required_tool_support_fails_closed() -> None:
    model = _QueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "selected_token": "candidate:offered",
                    "adopt_proposed_life_direction": False,
                    "character_life_direction": None,
                },
            },
        )
    )

    with pytest.raises(StructuredRoleResultError) as raised:
        await StructuredCharacterRoleFaculty(
            model=model,
            model_id="plain-json-only",
        ).consider(
            await _request(
                purpose="outcome_selection",
                capability_manifest=_manifest(
                    "candidate:offered",
                    kind="outcome_selection",
                ),
            )
        )

    assert raised.value.code == "required_tool_choice_unsupported"
    assert model.calls == []


@pytest.mark.asyncio
async def test_outcome_selection_required_tool_reaches_deepseek_http_boundary() -> None:
    captured: dict[str, object] = {}
    raw_result = _result(
        status="decision",
        decision={
            "source_refs": ["source:private_self"],
            "payload": {
                "selected_token": "candidate:unexpected-invitation",
                "adopt_proposed_life_direction": False,
                "character_life_direction": None,
            },
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "character_role_outcome_selection_v1",
                                        "arguments": raw_result,
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        )

    model = DeepSeekChatModel(
        "key",
        "https://api.deepseek.com",
        "deepseek-v4-flash",
        thinking_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await StructuredCharacterRoleFaculty(
            model=model,
            model_id="deepseek-v4-flash",
        ).consider(
            await _request(
                purpose="outcome_selection",
                capability_manifest=_manifest(
                    "candidate:quiet-afternoon",
                    "candidate:unexpected-invitation",
                    kind="outcome_selection",
                ),
            )
        )
    finally:
        await model.aclose()

    assert result["decision"]["payload"]["selected_token"] == (
        "candidate:unexpected-invitation"
    )
    assert "response_format" not in captured
    assert captured["tool_choice"] == {
        "type": "function",
        "function": {"name": "character_role_outcome_selection_v1"},
    }
    tools = captured["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    assert tools[0]["function"]["name"] == "character_role_outcome_selection_v1"


def _activity_lifecycle_result(
    *,
    decision: str = "select",
    selected_token: str | None = "opening:second",
) -> str:
    payload: dict[str, object] = {"decision": decision}
    if decision == "select":
        payload["selected_token"] = selected_token
    return _result(
        status="decision",
        decision={
            "source_refs": ["source:private_self"],
            "payload": payload,
        },
    )


@pytest.mark.asyncio
async def test_activity_lifecycle_choice_is_role_owned_and_capability_bound() -> None:
    manifest = _manifest(
        "opening:first",
        "opening:second",
        kind="activity_lifecycle_choice",
    )
    model = _RequiredToolQueueModel(
        _activity_lifecycle_result(selected_token="opening:second")
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.consider(
        await _request(
            purpose="activity_lifecycle_choice",
            capability_manifest=manifest,
        )
    )

    assert result["decision"] == {
        "contract": "character-interior-purpose-decision.1",
        "purpose": "activity_lifecycle_choice",
        "source_refs": ["source:private_self"],
        "capability_ref": manifest.capability_ref,
        "capability_payload_hash": manifest.payload_hash,
        "payload": {
            "contract": "character-interior-activity-lifecycle-choice.1",
            "decision": "select",
            "selected_token": "opening:second",
        },
    }
    assert model.tool_calls[0][1] == {
        "type": "function",
        "function": {"name": "character_role_activity_lifecycle_choice_v1"},
    }


@pytest.mark.asyncio
async def test_activity_lifecycle_choice_preserves_role_owned_no_op() -> None:
    manifest = _manifest("opening:first", kind="activity_lifecycle_choice")
    model = _RequiredToolQueueModel(_activity_lifecycle_result(decision="no_op"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.consider(
        await _request(
            purpose="activity_lifecycle_choice",
            capability_manifest=manifest,
        )
    )

    assert result["decision"]["payload"] == {
        "contract": "character-interior-activity-lifecycle-choice.1",
        "decision": "no_op",
    }


def test_activity_lifecycle_choice_tool_schema_closes_tokens_and_no_op_shape() -> None:
    contract = StructuredRoleToolContracts().activity_lifecycle_choice(
        capability_payload=_manifest(
            "opening:first",
            "opening:second",
            kind="activity_lifecycle_choice",
        ).payload,
        source_refs=("source:private_self",),
        recall_allowed=False,
    )
    parameters = contract.provider_tools[0]["function"]["parameters"]
    Draft202012Validator.check_schema(parameters)
    assert len(parameters["anyOf"]) == 1
    decision_branch = parameters["anyOf"][0]
    payload = decision_branch["properties"]["decision"]["properties"]["payload"]
    assert payload["properties"]["selected_token"]["anyOf"]
    select_branch = next(
        branch
        for branch in payload["anyOf"]
        if branch["properties"]["decision"]["enum"] == ["select"]
    )
    assert select_branch["properties"]["selected_token"]["enum"] == [
        "opening:first",
        "opening:second",
    ]
    Draft202012Validator(parameters).validate(
        {
            "status": "decision",
            "summary": "I am not taking this opening today.",
            "attended_source_refs": ["source:private_self"],
            "decision": {
                "source_refs": ["source:private_self"],
                "payload": {"decision": "no_op"},
            },
            "recall_query": None,
            "proposals": [],
        }
    )
    with pytest.raises(ValidationError):
        Draft202012Validator(parameters).validate(
            {
                "status": "decision",
                "summary": "I choose an unavailable opening.",
                "attended_source_refs": [],
                "decision": {
                    "source_refs": ["source:private_self"],
                    "payload": {
                        "decision": "select",
                        "selected_token": "opening:not-offered",
                    },
                },
                "recall_query": None,
                "proposals": [],
            }
        )


@pytest.mark.asyncio
async def test_activity_lifecycle_choice_required_tool_reaches_deepseek_http_boundary() -> None:
    captured: dict[str, object] = {}
    raw_result = _activity_lifecycle_result(selected_token="opening:second")

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "character_role_activity_lifecycle_choice_v1",
                                        "arguments": raw_result,
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        )

    model = DeepSeekChatModel(
        "key",
        "https://api.deepseek.com",
        "deepseek-v4-flash",
        thinking_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await StructuredCharacterRoleFaculty(
            model=model,
            model_id="deepseek-v4-flash",
        ).consider(
            await _request(
                purpose="activity_lifecycle_choice",
                capability_manifest=_manifest(
                    "opening:first",
                    "opening:second",
                    kind="activity_lifecycle_choice",
                ),
            )
        )
    finally:
        await model.aclose()

    assert result["decision"]["payload"]["selected_token"] == "opening:second"
    assert "response_format" not in captured
    assert captured["tool_choice"] == {
        "type": "function",
        "function": {"name": "character_role_activity_lifecycle_choice_v1"},
    }
    tools = captured["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    assert tools[0]["function"]["name"] == "character_role_activity_lifecycle_choice_v1"


@pytest.mark.asyncio
async def test_activity_lifecycle_choice_without_required_tool_support_fails_closed() -> None:
    model = _QueueModel(_activity_lifecycle_result())
    role = StructuredCharacterRoleFaculty(model=model, model_id="plain-json-only")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="activity_lifecycle_choice",
                capability_manifest=_manifest(
                    "opening:first",
                    kind="activity_lifecycle_choice",
                ),
            )
        )

    assert raised.value.code == "required_tool_choice_unsupported"
    assert model.calls == []


@pytest.mark.asyncio
async def test_proactive_contact_is_one_capability_bound_interior_decision() -> None:
    manifest = _proactive_manifest()
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "timing_choice": "silent",
                    "cadence": "conversational",
                    "beats": [],
                    "stance": "keeping the thought private",
                    "brief_rationale": "she does not want to send it now",
                    "impulse_summary": "the conversation crossed her mind",
                    "confidence": 6400,
                    "world_claims": [],
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    result = await role.consider(
        await _request(purpose="proactive_contact", capability_manifest=manifest)
    )

    assert result["decision"]["purpose"] == "proactive_contact"
    assert result["decision"]["payload"]["contract"] == (
        "character-interior-proactive-contact-decision.1"
    )
    assert result["decision"]["payload"]["timing_choice"] == "silent"


@pytest.mark.asyncio
async def test_proactive_contact_closes_a_flattened_decision_envelope() -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "timing_choice": "now",
                "cadence": "conversational",
                "beats": [
                    {
                        "modality": "text",
                        "text": "早上好呀～今天在旧书市集淘到一本诗集。",
                        "cadence": "hesitant",
                        "reaction_option_id": None,
                    }
                ],
                "stance": "warm and genuinely curious",
                "brief_rationale": "A small piece of the day felt worth sharing.",
                "impulse_summary": "I feel a pull to share the find and check in.",
                "confidence": 7500,
                "world_claims": [],
                "delay_seconds": None,
                "expires_after_seconds": None,
            },
        )
    )

    result = await StructuredCharacterRoleFaculty(
        model=model,
        model_id="deepseek-v4-flash",
    ).consider(
        await _request(
            purpose="proactive_contact",
            capability_manifest=_proactive_manifest(),
        )
    )

    assert result["decision"]["source_refs"] == ["source:private_self"]
    assert result["decision"]["payload"]["timing_choice"] == "now"
    assert result["decision"]["payload"]["beats"][0]["text"] == (
        "早上好呀～今天在旧书市集淘到一本诗集。"
    )


@pytest.mark.asyncio
async def test_proactive_contact_closes_a_flattened_silent_decision() -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "timing_choice": "silent",
                "beats": [],
                "confidence": 7500,
                "impulse_summary": (
                    "A slight pull to reach out again, but the morning "
                    "message already sits unanswered."
                ),
                "stance": "Respectful, patient, a bit withdrawn.",
                "world_claims": [],
                "brief_rationale": "He hasn't responded to the morning check-in.",
                "delay_seconds": None,
                "expires_after_seconds": None,
            },
        )
    )

    result = await StructuredCharacterRoleFaculty(
        model=model,
        model_id="deepseek-v4-flash",
    ).consider(
        await _request(
            purpose="proactive_contact",
            capability_manifest=_proactive_manifest(),
        )
    )

    assert result["decision"]["payload"]["timing_choice"] == "silent"
    assert result["decision"]["payload"]["beats"] == []


@pytest.mark.asyncio
@pytest.mark.parametrize("reviewed", [False, True])
@pytest.mark.parametrize("reference_wire", [False, True])
async def test_world_stimulus_appraisal_uses_one_versioned_forced_tool(
    reviewed, reference_wire,
) -> None:
    model = _RequiredToolQueueModel(_world_stimulus_no_change_result())
    if reviewed:
        from companion_daemon.world_v2.character_interior.proactive_visible_review import (
            ReviewedProactiveStructuredRoleFaculty,
        )
        role = ReviewedProactiveStructuredRoleFaculty(
            model=model, model_id="deepseek-v4-flash", reference_wire=reference_wire,
            reviewer=None, expression_capabilities=QQ_NAPCAT_EXPRESSION_CAPABILITIES,
        )
    else:
        role = StructuredCharacterRoleFaculty(
            model=model, model_id="deepseek-v4-flash", reference_wire=reference_wire,
        )

    result = await role.experience(
        await _request(
            phase="experience",
            purpose="world_stimulus_appraisal",
            capability_manifest=_world_stimulus_manifest(),
        )
    )

    assert result["status"] == "no_change"
    assert result["proposals"][0]["proposal_type"] == "world_stimulus_appraisal_result"
    assert len(model.tool_calls) == 1
    tools, tool_choice = model.tool_calls[0]
    assert tool_choice == {
        "type": "function",
        "function": {"name": "character_role_world_stimulus_appraisal_v8"},
    }
    assert len(tools) == 1
    assert tools[0]["function"]["name"] == "character_role_world_stimulus_appraisal_v8"


@pytest.mark.asyncio
async def test_private_impression_reflection_uses_one_versioned_forced_tool() -> None:
    model = _RequiredToolQueueModel(_private_impression_result(status="transition"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.experience(
        await _request(
            phase="experience",
            purpose="private_impression_reflection",
            capability_manifest=_private_impression_manifest(),
        )
    )

    assert result["status"] == "transition"
    assert result["proposals"][0]["payload"]["source_refs"] == ["s0"]
    provider_request = json.loads(model.calls[0][0][1]["content"])
    assert provider_request["purpose_contract"]["proposal_schema"]["decision"] == (
        "retain|consolidate|supersede|release"
    )
    meanings = provider_request["purpose_contract"]["proposal_schema"]["decision_meanings"]
    assert "release" in meanings
    assert "搁下" in meanings["release"]
    assert len(model.tool_calls) == 1
    tools, tool_choice = model.tool_calls[0]
    assert tool_choice == {
        "type": "function",
        "function": {"name": "character_role_private_impression_reflection_v1"},
    }
    assert len(tools) == 1
    assert tools[0]["function"]["name"] == "character_role_private_impression_reflection_v1"


@pytest.mark.asyncio
async def test_private_impression_provider_view_uses_tokens_not_authority_refs() -> None:
    secret_source = "private-impression:secret-compiled-source"
    secret_event = "event:secret-private-impression"
    payload = {
        "contract": "character-interior-private-impression-capability.1",
        "reflection_capsule": {
            "sources": [{"source_ref": secret_source, "authority_event_ref": secret_event}]
        },
        "reflection_sources": [
            {
                "source_ref": secret_source,
                "authority_event_ref": secret_event,
                "source_kind": "existing_impression",
                "short_token": "s0",
                "value_json": json.dumps(
                    {
                        "impression_id": "impression:secret",
                        "reflection_summary": "A tentative meaning remains open.",
                        "confidence_bp": 5100,
                    },
                    ensure_ascii=False,
                ),
            }
        ],
        "short_tokens": ["s0"],
        "existing_impression_short_tokens": ["s0"],
        "anchor_short_tokens": ["s0"],
        "token_map": {"s0": secret_source},
        "anchor_source_refs": [secret_source],
        "expiry_conditions": ["until_counter_evidence"],
    }
    payload_json = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    manifest = _InteriorCapabilityManifest(
        capability_ref="capability:private-impression:provider-view",
        capability_kind="private_impression_reflection",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )
    model = _RequiredToolQueueModel(_private_impression_result(status="transition"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    await role.experience(
        await _request(
            phase="experience",
            purpose="private_impression_reflection",
            capability_manifest=manifest,
        )
    )

    messages = model.calls[0][0]
    provider_user_content = messages[1]["content"]
    assert secret_source not in provider_user_content
    assert secret_event not in provider_user_content
    assert "impression:secret" not in provider_user_content
    assert '"short_token":"s0"' in provider_user_content
    assert "A tentative meaning remains open." in provider_user_content
    assert '"token_map"' not in provider_user_content


def test_private_impression_tool_schema_preserves_no_change_tokens_and_expiry() -> None:
    contract = StructuredRoleToolContracts().private_impression_reflection(
        capability_payload=_private_impression_manifest().payload,
        recall_allowed=True,
    )
    parameters = contract.provider_tools[0]["function"]["parameters"]
    Draft202012Validator.check_schema(parameters)

    statuses = {
        status
        for branch in parameters["anyOf"]
        for status in branch["properties"]["status"]["enum"]
    }
    assert {"transition", "no_change", "recall_request"} <= statuses
    transition = next(
        branch
        for branch in parameters["anyOf"]
        if branch["properties"]["status"]["enum"] == ["transition"]
    )
    proposal = transition["properties"]["proposals"]["items"]
    assert proposal["properties"]["decision"]["enum"] == [
        "retain",
        "consolidate",
        "supersede",
        "release",
    ]
    description = contract.provider_tools[0]["function"]["description"]
    assert "retain/consolidate/supersede/release" in description
    assert proposal["properties"]["source_refs"]["items"]["enum"] == ["s0", "s1", "s2"]
    assert proposal["properties"]["predecessor_refs"]["items"]["enum"] == ["s2"]
    assert proposal["properties"]["expiry_condition"]["enum"] == [
        "until_appraisal_contradicted",
        "until_counter_evidence",
        "until_relationship_stage_changes",
        "one_month_without_support",
    ]
    no_change = next(
        branch
        for branch in parameters["anyOf"]
        if branch["properties"]["status"]["enum"] == ["no_change"]
    )
    assert no_change["properties"]["proposals"]["maxItems"] == 0


def test_private_impression_tool_schema_removes_unavailable_replacement_choices() -> None:
    contract = StructuredRoleToolContracts().private_impression_reflection(
        capability_payload=_private_impression_manifest(
            existing_impression_short_tokens=()
        ).payload,
        recall_allowed=False,
    )
    parameters = contract.provider_tools[0]["function"]["parameters"]
    transition = next(
        branch
        for branch in parameters["anyOf"]
        if branch["properties"]["status"]["enum"] == ["transition"]
    )
    proposal = transition["properties"]["proposals"]["items"]

    assert proposal["properties"]["decision"]["enum"] == ["retain"]
    description = contract.provider_tools[0]["function"]["description"]
    assert "consolidate" not in description
    assert "supersede" not in description
    assert "release" not in description


@pytest.mark.asyncio
async def test_private_impression_correction_names_only_installed_transition_choices() -> None:
    model = _RequiredToolQueueModel(_private_impression_result(status="transition"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    await role.experience(
        await _request(
            phase="experience",
            purpose="private_impression_reflection",
            capability_manifest=_private_impression_manifest(
                existing_impression_short_tokens=()
            ),
            correction_ordinal=1,
            correction_failure_code="role_result_schema_invalid",
            correction_failure_detail=(
                "consolidate/supersede require predecessor refs"
            ),
        )
    )

    provider_request = json.loads(model.calls[0][0][1]["content"])
    proposal_schema = provider_request["purpose_contract"]["proposal_schema"]
    assert proposal_schema["decision"] == "retain"
    assert proposal_schema["predecessor_refs"] == "must be []"


@pytest.mark.asyncio
async def test_private_impression_attention_token_maps_to_its_pinned_authority_source() -> None:
    raw_result = json.loads(_private_impression_result())
    raw_result["attended_source_refs"] = ["s0"]
    model = _RequiredToolQueueModel(json.dumps(raw_result, ensure_ascii=False))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.experience(
        await _request(
            phase="experience",
            purpose="private_impression_reflection",
            capability_manifest=_tokenized_private_impression_manifest(),
        )
    )

    assert result["attended_source_refs"] == ("source:private_self",)


@pytest.mark.asyncio
async def test_private_impression_duplicate_attention_tokens_collapse_before_validation() -> None:
    raw_result = json.loads(_private_impression_result())
    raw_result["attended_source_refs"] = ["s0", "s0", "s0"]
    model = _RequiredToolQueueModel(json.dumps(raw_result, ensure_ascii=False))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.experience(
        await _request(
            phase="experience",
            purpose="private_impression_reflection",
            capability_manifest=_tokenized_private_impression_manifest(),
        )
    )

    assert result["attended_source_refs"] == ("source:private_self",)


@pytest.mark.asyncio
async def test_private_impression_unknown_attention_token_still_fails_closed() -> None:
    raw_result = json.loads(_private_impression_result())
    raw_result["attended_source_refs"] = ["s9"]
    model = _RequiredToolQueueModel(json.dumps(raw_result, ensure_ascii=False))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash", host_clerical_binding=False)

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.experience(
            await _request(
                phase="experience",
                purpose="private_impression_reflection",
                capability_manifest=_tokenized_private_impression_manifest(),
            )
        )

    assert raised.value.code == "attended_source_unpinned"


def test_private_impression_tool_schema_rejects_nonexistent_predecessor_token() -> None:
    contract = StructuredRoleToolContracts().private_impression_reflection(
        capability_payload=_private_impression_manifest().payload,
        recall_allowed=False,
    )
    parameters = contract.provider_tools[0]["function"]["parameters"]
    invalid = json.loads(_private_impression_result(status="transition"))
    invalid["proposals"][0].update(
        {
            "decision": "consolidate",
            "predecessor_refs": ["s1"],
            "source_refs": ["s0", "s1"],
        }
    )
    errors = list(Draft202012Validator(parameters).iter_errors(invalid))
    assert errors


@pytest.mark.parametrize("decision", ("consolidate", "supersede", "release"))
def test_private_impression_tool_schema_requires_a_predecessor_for_replacement(
    decision: str,
) -> None:
    contract = StructuredRoleToolContracts().private_impression_reflection(
        capability_payload=_private_impression_manifest().payload,
        recall_allowed=False,
    )
    parameters = contract.provider_tools[0]["function"]["parameters"]
    invalid = json.loads(_private_impression_result(status="transition"))
    invalid["proposals"][0].update(
        {
            "decision": decision,
            "predecessor_refs": [],
            "source_refs": ["s0"],
        }
    )

    assert list(Draft202012Validator(parameters).iter_errors(invalid))


@pytest.mark.asyncio
async def test_private_impression_required_tool_reaches_deepseek_http_boundary() -> None:
    captured: dict[str, object] = {}
    raw_result = _private_impression_result()

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "character_role_private_impression_reflection_v1",
                                        "arguments": raw_result,
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        )

    model = DeepSeekChatModel(
        "key",
        "https://api.deepseek.com",
        "deepseek-v4-flash",
        thinking_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await StructuredCharacterRoleFaculty(
            model=model,
            model_id="deepseek-v4-flash",
        ).experience(
            await _request(
                phase="experience",
                purpose="private_impression_reflection",
                capability_manifest=_private_impression_manifest(),
            )
        )
    finally:
        await model.aclose()

    assert result["status"] == "no_change"
    assert "response_format" not in captured
    assert captured["tool_choice"] == {
        "type": "function",
        "function": {"name": "character_role_private_impression_reflection_v1"},
    }
    tools = captured["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    assert tools[0]["function"]["name"] == "character_role_private_impression_reflection_v1"


@pytest.mark.asyncio
async def test_world_stimulus_required_tool_reaches_deepseek_http_boundary() -> None:
    captured: dict[str, object] = {}
    raw_result = json.dumps({"result": json.loads(_world_stimulus_no_change_result())})

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "character_role_world_stimulus_appraisal_v7",
                                        "arguments": raw_result,
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        )

    model = DeepSeekChatModel(
        "key",
        "https://api.deepseek.com",
        "deepseek-v4-flash",
        thinking_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await StructuredCharacterRoleFaculty(
            model=model,
            model_id="deepseek-v4-flash",
        ).experience(
            await _request(
                phase="experience",
                purpose="world_stimulus_appraisal",
                capability_manifest=_world_stimulus_manifest(),
            )
        )
    finally:
        await model.aclose()

    assert result["status"] == "no_change"
    assert "response_format" not in captured
    assert captured["tool_choice"] == {
        "type": "function",
        "function": {"name": "character_role_world_stimulus_appraisal_v7"},
    }
    tools = captured["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    assert tools[0]["type"] == "function"
    assert tools[0]["function"]["name"] == "character_role_world_stimulus_appraisal_v7"


def test_world_stimulus_tool_schema_keeps_no_change_and_transition_open() -> None:
    compiler = StructuredRoleToolContracts()
    contract = compiler.world_stimulus_appraisal(
        capability_payload=_world_stimulus_manifest().payload,
        recall_allowed=True,
    )
    function = contract.provider_tools[0]["function"]
    parameters = function["parameters"]
    Draft202012Validator.check_schema(parameters)

    assert parameters["type"] == "object"
    branches = parameters["anyOf"]
    statuses = {
        status
        for branch in branches
        for status in branch["properties"]["status"]["enum"]
    }
    assert {"no_change", "transition", "recall_request"} <= statuses
    proposal_items = next(
        branch["properties"]["proposals"]["items"]
        for branch in branches
        if "no_change" in branch["properties"]["status"]["enum"]
    )
    assert proposal_items["properties"]["proposal_type"]["const"] == (
        "world_stimulus_appraisal_result"
    )


@pytest.mark.asyncio
async def test_proactive_contact_uses_one_versioned_forced_tool_at_http_boundary() -> None:
    captured: dict[str, object] = {}
    captured_headers: dict[str, str] = {}
    captured_paths: list[str] = []
    raw_result = _result(
        status="decision",
        decision={
            "source_refs": ["source:private_self"],
                "payload": {
                    "timing_choice": "silent",
                    "turn_posture": None,
                    "cadence": "conversational",
                    "beats": [],
                    "delay_seconds": None,
                    "expires_after_seconds": None,
                    "stance": "keeping the thought private",
                    "brief_rationale": "she does not want to send it now",
                    "impulse_summary": "the conversation crossed her mind",
                    "confidence": 6400,
                    "variation_profile": None,
                    "response_expectation": None,
                    "response_expectation_assessment": None,
                    "revisit": None,
                    "world_claims": [],
                    "media_request": "none",
                    "media_source_refs": [],
                    "appraisal_draft": None,
                    "waiting_for": None,
                    "wait": None,
                    "pressure_bp": None,
                    "importance_bp": None,
                    "about_us": None,
                    "why_us": None,
                    "us_deltas": None,
                    "we_are": None,
                    "calling_it": None,
                    "said_as": None,
                    "keep_impression": None,
                    "stuck_with_me": None,
                    "noticed": None,
                    "declared_display": None,
                },
        },
    )
    arguments_json = json.dumps(
        {"result": json.loads(raw_result)},
        ensure_ascii=False,
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        captured_headers.update(request.headers)
        captured_paths.append(request.url.path)
        function = captured["tools"][0]["function"]
        arguments = json.loads(arguments_json)
        Draft202012Validator(function["parameters"]).validate(arguments)
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "character_role_proactive_contact_v1",
                                        "arguments": arguments_json,
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        )

    model = DeepSeekChatModel(
        "key",
        "http://127.0.0.1:32124",
        "deepseek-v4-flash",
        thinking_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    object.__setattr__(model, "_test_only_capture_exact_request_identity", True)
    try:
        result = await StructuredCharacterRoleFaculty(
            model=model,
            model_id="deepseek-v4-flash",
        ).consider(
            await _request(
                purpose="proactive_contact",
                capability_manifest=_proactive_manifest(),
            )
        )
    finally:
        await model.aclose()

    assert result["decision"]["payload"]["timing_choice"] == "silent"
    # Empty fixture context must not acquire example dialogue or motives from
    # protocol scaffolding. The role can still author any legal choice.
    request_text = json.dumps(captured["messages"], ensure_ascii=False)
    for scripted_content in (
        "突然想到你，在干嘛？", "你周末有空吗？", "自然想问候",
        "想等他回我", "心里是暖的",
    ):
        assert scripted_content not in request_text
    assert captured_paths == ["/beta/chat/completions"]
    assert captured_headers["x-girl-agent-request-identity"] == result["author_lineage"][
        "request_hash"
    ].removeprefix("sha256:")
    assert result["author_lineage"]["response_hash"] == (
        "sha256:" + hashlib.sha256(arguments_json.encode()).hexdigest()
    )
    assert "response_format" not in captured
    assert captured["tool_choice"] == {
        "type": "function",
        "function": {"name": "character_role_proactive_contact_v1"},
    }
    tools = captured["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    function = tools[0]["function"]
    assert function["name"] == "character_role_proactive_contact_v1"
    assert function["strict"] is True
    parameters = function["parameters"]
    assert parameters["type"] == "object"
    assert set(parameters["required"]) == set(parameters["properties"])
    assert set(parameters["properties"]) == {"result"}
    branches = parameters["properties"]["result"]["anyOf"]
    decision = branches[0]
    assert decision["properties"]["status"]["enum"] == ["decision"]
    assert {
        "status",
        "summary",
        "attended_source_refs",
        "decision",
        "recall_query",
        "proposals",
    } <= set(decision["required"])
    payload = decision["properties"]["decision"]["properties"]["payload"]
    assert {
        "timing_choice",
        "cadence",
        "beats",
        "stance",
        "brief_rationale",
        "impulse_summary",
        "confidence",
        "world_claims",
    } <= set(payload["required"])
    assert len(branches) == 2
    assert branches[1]["properties"]["status"]["enum"] == ["recall_request"]
    assert "maxItems" not in json.dumps(parameters)
    assert "allOf" not in json.dumps(parameters)
    assert "prefixItems" not in json.dumps(parameters)


def _deepseek_rejected_anyof_object_type_paths(schema: object, path: str = "$") -> list[str]:
    """Locate the DeepSeek strict 400 shape: anyOf branch with a type array including object."""

    hits: list[str] = []
    if isinstance(schema, dict):
        schema_type = schema.get("type")
        if isinstance(schema_type, list) and "object" in schema_type:
            hits.append(f"{path} type={schema_type}")
        variants = schema.get("anyOf")
        if isinstance(variants, list):
            for index, variant in enumerate(variants):
                if isinstance(variant, dict) and isinstance(variant.get("type"), list):
                    hits.append(f"{path}.anyOf[{index}] type={variant['type']}")
        for key, value in schema.items():
            hits.extend(_deepseek_rejected_anyof_object_type_paths(value, f"{path}.{key}"))
    elif isinstance(schema, list):
        for index, value in enumerate(schema):
            hits.extend(_deepseek_rejected_anyof_object_type_paths(value, f"{path}[{index}]"))
    return hits


def _strict_proactive_payload_schema() -> dict[str, object]:
    parameters = _strict_proactive_contract().provider_tools[0]["function"]["parameters"]
    return parameters["properties"]["result"]["anyOf"][0]["properties"]["decision"]["properties"][
        "payload"
    ]


def test_deepseek_strict_proactive_schema_has_no_object_type_arrays() -> None:
    parameters = _strict_proactive_contract().provider_tools[0]["function"]["parameters"]
    payload = _strict_proactive_payload_schema()["properties"]

    assert _deepseek_rejected_anyof_object_type_paths(parameters) == []
    assert "response_expectation" in payload
    assert "response_expectation_assessment" in payload
    assert "revisit" in payload
    assert "us_deltas" in payload
    assert "about_us" in payload
    assert "keep_impression" in payload
    assert "declared_display" in payload
    appraisal = payload["appraisal_draft"]["anyOf"][0]
    assert "relationship_signal" in appraisal["properties"]
    assert "mood" not in payload
    component = appraisal["properties"]["components"]["anyOf"][0]["items"]
    assert component["required"] == [
        "component_id",
        "dimension",
        "target_intensity_bp",
    ]


@pytest.mark.parametrize("strict", [False, True])
def test_proactive_transport_has_one_complete_expectation_representation(strict: bool) -> None:
    """A source correction must not strand strength values after removing a hope."""
    from companion_daemon.world_v2.expression_draft import bind_proactive_expression_wire

    schema = _strict_proactive_payload_schema() if strict else _proactive_provider_payload_schema()
    # Exercise the canonical object/null choice and each reserved legacy key
    # against the actual emitted provider schema.
    properties = schema["properties"]
    for name, bad_value in (
        ("waiting_for", "reply when free"), ("wait", 7200),
        ("pressure_bp", 1800), ("importance_bp", 3600),
    ):
        validator = Draft202012Validator(properties[name])
        validator.validate(None)
        assert list(validator.iter_errors(bad_value)), name
    hope = {
        "hoped_response": "reply when free", "wait_seconds": 7200,
        "expires_after_seconds": 14400, "pressure_bp": 1800, "importance_bp": 3600,
    }
    validator = Draft202012Validator(properties["response_expectation"])
    validator.validate(None)
    validator.validate(hope)
    incomplete = {key: item for key, item in hope.items() if key != "hoped_response"}
    assert list(validator.iter_errors(incomplete))
    payload = _valid_proactive_payload(response_expectation=hope)
    assert bind_proactive_expression_wire(payload)["response_expectation"] == hope
    # Historical aliases still decode identically; malformed ones still fail.
    legacy = _valid_proactive_payload(
        waiting_for=hope["hoped_response"], wait=7200, pressure_bp=1800, importance_bp=3600,
    )
    assert bind_proactive_expression_wire(legacy)["response_expectation"]["pressure_bp"] == 1800
    with pytest.raises(ValueError, match="盼头必须"):
        bind_proactive_expression_wire(_valid_proactive_payload(
            waiting_for=None, wait=None, pressure_bp=1800, importance_bp=3600,
        ))


def test_deepseek_strict_proactive_schema_does_not_weaken_host_object_validation() -> None:
    from pydantic import ValidationError

    from companion_daemon.world_v2.character_interior.inbound_appraisal_wire import (
        canonicalize_appraisal_draft_wire,
    )
    from companion_daemon.world_v2.proactive_action import ProactiveDraft

    payload_properties = _strict_proactive_payload_schema()["properties"]
    # Provider schema still exposes the optional object fields.  The host
    # canonical parsers below remain fail-closed even if a future projection
    # loosens those provider shapes further.
    assert "response_expectation" in payload_properties
    assert "revisit" in payload_properties
    assert "appraisal_draft" in payload_properties

    with pytest.raises(ValidationError, match="response_expectation"):
        ProactiveDraft.model_validate_json(
            json.dumps(
                {
                    **_valid_proactive_payload(),
                    "response_expectation": {"hoped_response": "just say something"},
                }
            )
        )
    with pytest.raises(ValidationError, match="revisit"):
        ProactiveDraft.model_validate_json(
            json.dumps(
                {
                    **_valid_proactive_payload(),
                    "revisit": {"thought": "still thinking about the walk"},
                }
            )
        )
    with pytest.raises(ValueError, match="AppraisalDraft"):
        canonicalize_appraisal_draft_wire({"not": "an appraisal"})
    with pytest.raises(ValueError, match="expiry must follow"):
        ProactiveDraft.model_validate_json(
            json.dumps(
                _valid_proactive_payload(
                    timing_choice="later",
                    delay_seconds=90,
                    expires_after_seconds=60,
                )
            )
        )


@pytest.mark.parametrize(
    "payload",
    [
        _valid_proactive_payload(beats=[]),
        _valid_proactive_payload(delay_seconds=30),
        _valid_proactive_payload(expires_after_seconds=90),
        _valid_proactive_payload(turn_posture="yield"),
        _valid_proactive_payload(
            beats=[
                {"modality": "text", "text": "先说一句。"},
                {"modality": "typing"},
            ]
        ),
        _valid_proactive_payload(
            timing_choice="later",
            turn_posture="interject",
            delay_seconds=30,
            expires_after_seconds=90,
        ),
        _valid_proactive_payload(
            timing_choice="later",
            beats=[],
            delay_seconds=30,
            expires_after_seconds=90,
        ),
        _valid_proactive_payload(
            timing_choice="later",
            delay_seconds=None,
            expires_after_seconds=None,
        ),
        _valid_proactive_payload(
            timing_choice="later",
            beats=[{"modality": "reaction", "reaction_id": "face:178"}],
            delay_seconds=30,
            expires_after_seconds=90,
        ),
        _valid_proactive_payload(impulse_summary=None),
        _valid_proactive_payload(
            beats=[{"modality": "text", "reaction_id": "heart"}],
        ),
        _valid_proactive_payload(
            world_claims=[
                {
                    "claim_text": "I am sorting photos now.",
                    "scope": "current_world",
                    "source_refs": [],
                }
            ],
        ),
        _valid_proactive_payload(
            timing_choice="silent",
            beats=[],
            delay_seconds=30,
            expires_after_seconds=90,
        ),
        _valid_proactive_payload(
            timing_choice="silent",
            beats=[],
            response_expectation={
                "hoped_response": "reply",
                "pressure_bp": 1,
                "importance_bp": 1,
                "wait_seconds": 30,
                "expires_after_seconds": 60,
            },
        ),
        _valid_proactive_payload(
            timing_choice="silent",
            turn_posture="interject",
            beats=[],
        ),
    ],
    ids=(
        "now-empty",
        "now-delay",
        "now-expiry",
        "now-yield",
        "terminal-typing",
        "later-interject",
        "later-empty",
        "later-null-due-window",
        "later-non-text",
        "null-impulse",
        "text-with-reaction-payload",
        "grounded-claim-without-sources",
        "silent-due-window",
        "silent-response-expectation",
        "silent-interject",
    ),
)
def test_proactive_provider_schema_rejects_host_invalid_timing_shapes(
    payload: dict[str, object],
) -> None:
    validator = Draft202012Validator(_proactive_provider_payload_schema())

    assert list(validator.iter_errors(payload))


@pytest.mark.parametrize(
    "payload",
    [
        _valid_proactive_payload(),
        _valid_proactive_payload(
            turn_posture="interject",
            beats=[
                {"modality": "typing"},
                {"modality": "reaction", "reaction_id": "heart"},
                {"modality": "text", "text": "刚刚忽然想到你。"},
            ],
        ),
        _valid_proactive_payload(
            timing_choice="later",
            turn_posture="yield",
            beats=[
                {"modality": "text", "text": "晚一点想跟你说件事。"},
                {"modality": "text", "text": "等我整理好思绪。"},
            ],
            delay_seconds=60,
            expires_after_seconds=600,
        ),
        _valid_proactive_payload(
            timing_choice="silent",
            turn_posture="yield",
            beats=[],
        ),
    ],
    ids=("now", "now-multibeat", "later", "silent"),
)
def test_proactive_provider_schema_preserves_all_legal_timing_coordinates(
    payload: dict[str, object],
) -> None:
    validator = Draft202012Validator(_proactive_provider_payload_schema())

    assert list(validator.iter_errors(payload)) == []


def test_proactive_provider_schema_documents_relative_expiry_dialect_gap() -> None:
    from companion_daemon.world_v2.proactive_action import ProactiveDraft

    payload = _valid_proactive_payload(
        timing_choice="later",
        delay_seconds=90,
        expires_after_seconds=60,
    )

    # Standard JSON Schema cannot compare two sibling numeric values.  The
    # provider receives the rule in the function description, while the same
    # canonical ProactiveDraft remains the fail-closed acceptance authority.
    assert (
        list(Draft202012Validator(_proactive_provider_payload_schema()).iter_errors(payload)) == []
    )
    with pytest.raises(ValueError, match="expiry must follow"):
        ProactiveDraft.model_validate_json(json.dumps(payload))


def test_proactive_tool_contract_hot_compile_is_cached_below_one_millisecond() -> None:
    compiler = StructuredRoleToolContracts()
    manifest = _proactive_manifest()
    expected = compiler.proactive_contact(
        capability_payload=manifest.payload,
        recall_allowed=True,
    )

    started = perf_counter_ns()
    observed = [
        compiler.proactive_contact(
            capability_payload=manifest.payload,
            recall_allowed=True,
        )
        for _ in range(100)
    ]
    elapsed_per_call_ns = (perf_counter_ns() - started) / len(observed)

    assert all(item is expected for item in observed)
    assert elapsed_per_call_ns < 1_000_000


def test_proactive_tool_contract_first_capability_specialization_stays_outside_ttft_budget() -> (
    None
):
    import gc

    StructuredRoleToolContracts.precompile()
    manifest = _proactive_manifest()
    unique_profile = dict(manifest.payload["expression_capabilities"])
    unique_profile["profile_id"] = "expression:cold-specialization-test.1"

    # Measure this cold specialization, not garbage left by earlier tests.
    # GC stays enabled during the call; this is not an end-to-end latency SLA.
    gc.collect()
    started = perf_counter_ns()
    contract = StructuredRoleToolContracts().proactive_contact(
        capability_payload={"expression_capabilities": unique_profile},
        recall_allowed=False,
    )
    elapsed_ns = perf_counter_ns() - started

    assert contract.identity.capabilities_sha256.startswith("sha256:")
    assert elapsed_ns < 30_000_000


@pytest.mark.asyncio
async def test_proactive_contact_without_required_tool_support_fails_closed() -> None:
    model = _QueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "timing_choice": "silent",
                    "cadence": "conversational",
                    "beats": [],
                    "stance": "private",
                    "brief_rationale": "not sending",
                    "impulse_summary": "thought of them",
                    "confidence": 5000,
                    "world_claims": [],
                },
            },
        )
    )

    with pytest.raises(StructuredRoleResultError) as raised:
        await StructuredCharacterRoleFaculty(
            model=model,
            model_id="plain-json-only",
        ).consider(
            await _request(
                purpose="proactive_contact",
                capability_manifest=_proactive_manifest(),
            )
        )

    assert raised.value.code == "required_tool_choice_unsupported"
    assert model.calls == []


@pytest.mark.asyncio
async def test_world_stimulus_without_required_tool_support_fails_closed() -> None:
    model = _QueueModel(_world_stimulus_no_change_result())

    with pytest.raises(StructuredRoleResultError) as raised:
        await StructuredCharacterRoleFaculty(
            model=model,
            model_id="plain-json-only",
        ).experience(
            await _request(
                phase="experience",
                purpose="world_stimulus_appraisal",
                capability_manifest=_world_stimulus_manifest(),
            )
        )

    assert raised.value.code == "required_tool_choice_unsupported"
    assert model.calls == []


@pytest.mark.asyncio
async def test_proactive_required_tool_failure_never_retries_as_plain_json() -> None:
    model = _FailingRequiredToolModel()

    with pytest.raises(TypeError, match="required-tool transport failed"):
        await StructuredCharacterRoleFaculty(
            model=model,
            model_id=model.model,
        ).consider(
            await _request(
                purpose="proactive_contact",
                capability_manifest=_proactive_manifest(),
            )
        )

    assert model.forced_calls == 1
    assert model.plain_calls == 0


@pytest.mark.asyncio
async def test_proactive_forced_tool_preserves_selective_recall_choice() -> None:
    model = _RequiredToolQueueModel(
        json.dumps(
            {
                "status": "recall_request",
                "summary": "A memory may matter before deciding whether to reach out.",
                "attended_source_refs": ["source:private_self"],
                "decision": None,
                "recall_query": "the last unfinished conversation",
                "proposals": [],
            }
        )
    )

    result = await StructuredCharacterRoleFaculty(
        model=model,
        model_id="deepseek-v4-flash",
    ).consider(
        await _request(
            purpose="proactive_contact",
            capability_manifest=_proactive_manifest(),
        )
    )

    assert result["status"] == "recall_request"
    assert result["recall_query"] == "the last unfinished conversation"
    assert result["decision"] is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {
            "timing_choice": "silent",
            "cadence": "hesitant",
            "beats": [],
            "stance": "keeping this private",
            "brief_rationale": "I do not want to send it now.",
            "impulse_summary": "The counterpart crossed my mind.",
            "confidence": 6100,
            "world_claims": [],
        },
        {
            "timing_choice": "now",
            "cadence": "rapid",
            "beats": [{"modality": "text", "text": "刚刚忽然想到你。"}],
            "stance": "openly warm",
            "brief_rationale": "I want to say this now.",
            "impulse_summary": "A present fact made me want contact.",
            "confidence": 7200,
            "world_claims": [
                {
                    "claim_text": "I am sorting photos now.",
                    "scope": "current_world",
                    "source_refs": ["source:private_self"],
                }
            ],
        },
        {
            "timing_choice": "later",
            "cadence": "conversational",
            "beats": [
                {"modality": "text", "text": "晚一点想跟你说件事。"},
                {"modality": "text", "text": "等我整理好思绪。"},
            ],
            "delay_seconds": 60,
            "expires_after_seconds": 600,
            "stance": "deliberate",
            "brief_rationale": "I want to wait, then send both beats.",
            "impulse_summary": "The thought matters but not immediately.",
            "confidence": 6800,
            "world_claims": [],
        },
    ],
)
async def test_proactive_forced_tool_preserves_every_role_owned_choice(
    payload: dict[str, object],
) -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": payload,
            },
        )
    )

    result = await StructuredCharacterRoleFaculty(
        model=model,
        model_id="deepseek-v4-flash",
    ).consider(
        await _request(
            purpose="proactive_contact",
            capability_manifest=_proactive_manifest(),
        )
    )

    assert result["summary"] == "private decision"
    assert result["attended_source_refs"] == ("source:private_self",)
    assert result["decision"]["source_refs"] == ["source:private_self"]
    assert result["decision"]["payload"] == {
        "contract": "character-interior-proactive-contact-decision.1",
        **payload,
    }


@pytest.mark.asyncio
async def test_proactive_correction_uses_the_same_forced_tool_and_parent_identity() -> None:
    payload = {
        "timing_choice": "silent",
        "cadence": "conversational",
        "beats": [],
        "stance": "quiet",
        "brief_rationale": "I choose not to send this.",
        "impulse_summary": "A passing thought stayed private.",
        "confidence": 5000,
        "world_claims": [],
    }
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={"source_refs": ["source:private_self"], "payload": payload},
        ),
        _result(
            status="decision",
            decision={"source_refs": ["source:private_self"], "payload": payload},
        ),
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")
    manifest = _proactive_manifest()

    initial = await role.consider(
        await _request(purpose="proactive_contact", capability_manifest=manifest)
    )
    corrected = await role.consider(
        await _request(
            purpose="proactive_contact",
            capability_manifest=manifest,
            correction_ordinal=1,
            correction_failure_code="role_result_schema_invalid",
            correction_failure_detail="timing_choice was missing",
        )
    )

    assert len(model.tool_calls) == 2
    assert model.tool_calls[0] == model.tool_calls[1]
    assert corrected["author_lineage"]["attempt_ordinal"] == 1
    assert (
        corrected["author_lineage"]["parent_model_call_id"]
        == (initial["author_lineage"]["model_call_id"])
    )
    assert (
        corrected["author_lineage"]["request_hash"] != (initial["author_lineage"]["request_hash"])
    )


@pytest.mark.asyncio
async def test_proactive_request_audit_binds_exact_tool_schema_and_identity() -> None:
    manifest = _proactive_manifest()
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "timing_choice": "silent",
                    "cadence": "conversational",
                    "beats": [],
                    "stance": "private",
                    "brief_rationale": "I choose silence.",
                    "impulse_summary": "A passing thought.",
                    "confidence": 5000,
                    "world_claims": [],
                },
            },
        )
    )
    result = await StructuredCharacterRoleFaculty(
        model=model,
        model_id="deepseek-v4-flash",
    ).consider(await _request(purpose="proactive_contact", capability_manifest=manifest))
    contract = StructuredRoleToolContracts().proactive_contact(
        capability_payload=manifest.payload,
        recall_allowed=True,
    )
    expected_hash = (
        "sha256:"
        + provider_invocation_request_hash(
            messages=model.calls[0][0],
            temperature=model.calls[0][1],
            tools=list(contract.provider_tools),
            tool_choice=contract.provider_tool_choice,
            identity_extras={
                "tool_contract_identity": contract.identity.request_identity_material()
            },
        )
    )

    assert result["author_lineage"]["request_hash"] == expected_hash
    identity = contract.identity.request_identity_material()
    assert identity["contract_id"] == "character-role-forced-tool"
    assert identity["purpose"] == "proactive_contact"
    assert identity["version"] == "1"
    assert identity["tool_name"] == "character_role_proactive_contact_v1"
    assert identity["schema_sha256"].startswith("sha256:")
    assert identity["contract_sha256"].startswith("sha256:")


@pytest.mark.asyncio
async def test_expression_reconsideration_requires_an_explicit_role_disposition() -> None:
    manifest = _manifest("continue", "cancel", kind="expression_reconsideration")
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"disposition": "cancel"},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    result = await role.consider(
        await _request(
            purpose="expression_reconsideration",
            capability_manifest=manifest,
        )
    )

    assert result["decision"]["payload"] == {
        "contract": "character-interior-expression-reconsideration-decision.1",
        "disposition": "cancel",
    }
    assert len(model.tool_calls) == 1
    tools, tool_choice = model.tool_calls[0]
    assert tools[0]["function"]["name"] == "character_role_expression_reconsideration_v1"
    assert tool_choice == {
        "type": "function",
        "function": {"name": "character_role_expression_reconsideration_v1"},
    }
    parameters = tools[0]["function"]["parameters"]
    Draft202012Validator.check_schema(parameters)
    decision_branch = parameters["anyOf"][0]
    payload_schema = decision_branch["properties"]["decision"]["properties"]["payload"]
    assert payload_schema["properties"]["disposition"]["enum"] == ["continue", "cancel"]
    Draft202012Validator(parameters).validate(
        json.loads(
            _result(
                status="decision",
                decision={
                    "source_refs": ["source:private_self"],
                    "payload": {"disposition": "cancel"},
                },
            )
        )
    )
    assert parameters["anyOf"][1]["properties"]["status"]["enum"] == ["recall_request"]


@pytest.mark.asyncio
async def test_expression_reconsideration_has_no_plain_provider_fallback() -> None:
    manifest = _manifest("continue", "cancel", kind="expression_reconsideration")
    model = _QueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"disposition": "cancel"},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="expression_reconsideration",
                capability_manifest=manifest,
            )
        )

    assert raised.value.code == "required_tool_choice_unsupported"
    assert model.calls == []


@pytest.mark.asyncio
async def test_expression_reconsideration_rejects_disposition_outside_capability() -> None:
    manifest = _manifest("continue", "cancel", kind="expression_reconsideration")
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"disposition": "merge"},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="expression_reconsideration",
                capability_manifest=manifest,
            )
        )

    assert raised.value.code == "role_result_schema_invalid"
    assert len(model.tool_calls) == 1


@pytest.mark.asyncio
async def test_expression_reconsideration_rejects_malformed_capability_before_provider() -> None:
    manifest = _manifest("not-a-disposition", kind="expression_reconsideration")
    model = _RequiredToolQueueModel(_result(status="silent"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="expression_reconsideration",
                capability_manifest=manifest,
            )
        )

    assert raised.value.code == "role_result_schema_invalid"
    assert model.calls == []


@pytest.mark.asyncio
async def test_fact_memory_retention_uses_one_versioned_forced_tool() -> None:
    manifest = _memory_retention_manifest()
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "retain": True,
                    "cue_kind": "relationship",
                    "retention_rationales": ["relationship_continuity"],
                    "salience": {
                        "autobiographical_relevance_bp": 6200,
                        "relationship_relevance_bp": 7800,
                        "emotional_residue_bp": 4200,
                        "unfinished_business_bp": 1200,
                        "recurrence_bp": 2400,
                        "novelty_bp": 3100,
                        "future_utility_bp": 6900,
                        "world_continuity_bp": 4800,
                    },
                },
            }
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.consider(
        await _request(
            purpose="fact_memory_retention",
            capability_manifest=manifest,
        )
    )

    assert result["decision"]["payload"]["retain"] is True
    assert len(model.tool_calls) == 1
    tools, tool_choice = model.tool_calls[0]
    assert tools[0]["function"]["name"] == "character_role_fact_memory_retention_v1"
    assert tool_choice == {
        "type": "function",
        "function": {"name": "character_role_fact_memory_retention_v1"},
    }


@pytest.mark.asyncio
async def test_memory_retention_without_required_tool_support_fails_closed() -> None:
    manifest = _memory_retention_manifest()
    model = _QueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"retain": False},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="fact_memory_retention",
                capability_manifest=manifest,
            )
        )

    assert raised.value.code == "required_tool_choice_unsupported"
    assert model.calls == []


@pytest.mark.asyncio
async def test_experience_memory_retention_uses_its_own_versioned_tool() -> None:
    manifest = _memory_retention_manifest(kind="experience_memory_retention")
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"retain": False},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.consider(
        await _request(
            purpose="experience_memory_retention",
            capability_manifest=manifest,
        )
    )

    assert result["decision"]["payload"] == {
        "contract": "character-interior-experience-memory-retention.1",
        "retain": False,
    }
    tools, tool_choice = model.tool_calls[0]
    assert tools[0]["function"]["name"] == (
        "character_role_experience_memory_retention_v1"
    )
    assert tool_choice == {
        "type": "function",
        "function": {"name": "character_role_experience_memory_retention_v1"},
    }


def test_memory_retention_tool_schema_closes_no_change_and_retain_branches() -> None:
    manifest = _memory_retention_manifest()
    contract = StructuredRoleToolContracts().memory_retention(
        purpose="fact_memory_retention",
        capability_payload=manifest.payload,
        source_refs=manifest.source_refs,
        recall_allowed=True,
    )
    parameters = contract.provider_tools[0]["function"]["parameters"]
    Draft202012Validator.check_schema(parameters)
    validator = Draft202012Validator(parameters)
    valid_no_change = json.loads(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"retain": False},
            },
        )
    )
    validator.validate(valid_no_change)
    valid_retain = json.loads(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "retain": True,
                    "cue_kind": "future_utility",
                    "retention_rationales": ["future_utility"],
                    "salience": {
                        name: 1000
                        for name in (
                            "autobiographical_relevance_bp",
                            "relationship_relevance_bp",
                            "emotional_residue_bp",
                            "unfinished_business_bp",
                            "recurrence_bp",
                            "novelty_bp",
                            "future_utility_bp",
                            "world_continuity_bp",
                        )
                    },
                },
            },
        )
    )
    validator.validate(valid_retain)
    with pytest.raises(ValidationError):
        validator.validate(
            {
                **valid_no_change,
                "decision": {
                    **valid_no_change["decision"],
                    "payload": {"retain": True},
                },
            }
        )


@pytest.mark.asyncio
async def test_fact_memory_retention_required_tool_reaches_deepseek_http_boundary() -> None:
    captured: dict[str, object] = {}
    raw_result = _result(
        status="decision",
        decision={
            "source_refs": ["source:private_self"],
            "payload": {"retain": False},
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "character_role_fact_memory_retention_v1",
                                        "arguments": raw_result,
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        )

    model = DeepSeekChatModel(
        "key",
        "https://api.deepseek.com",
        "deepseek-v4-flash",
        thinking_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await StructuredCharacterRoleFaculty(
            model=model,
            model_id="deepseek-v4-flash",
        ).consider(
            await _request(
                purpose="fact_memory_retention",
                capability_manifest=_memory_retention_manifest(),
            )
        )
    finally:
        await model.aclose()

    assert result["decision"]["payload"]["retain"] is False
    assert "response_format" not in captured
    assert captured["tool_choice"] == {
        "type": "function",
        "function": {"name": "character_role_fact_memory_retention_v1"},
    }
    tools = captured["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    assert tools[0]["function"]["name"] == "character_role_fact_memory_retention_v1"


@pytest.mark.asyncio
async def test_memory_withdrawal_review_uses_offered_disposition_tool() -> None:
    manifest = _manifest("retain", "forget", kind="memory_withdrawal_review")
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"selected_token": "forget"},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.consider(
        await _request(
            purpose="memory_withdrawal_review",
            capability_manifest=manifest,
        )
    )

    assert result["decision"]["payload"] == {
        "contract": "character-interior-memory-withdrawal-review.1",
        "selected_token": "forget",
    }
    tools, tool_choice = model.tool_calls[0]
    assert tools[0]["function"]["name"] == (
        "character_role_memory_withdrawal_review_v1"
    )
    payload_schema = tools[0]["function"]["parameters"]["anyOf"][0]["properties"][
        "decision"
    ]["properties"]["payload"]
    assert payload_schema["properties"]["selected_token"]["enum"] == [
        "retain",
        "forget",
    ]
    assert tool_choice == {
        "type": "function",
        "function": {"name": "character_role_memory_withdrawal_review_v1"},
    }


@pytest.mark.asyncio
async def test_memory_withdrawal_review_without_required_tool_support_fails_closed() -> None:
    manifest = _manifest("retain", "forget", kind="memory_withdrawal_review")
    model = _QueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"selected_token": "forget"},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="memory_withdrawal_review",
                capability_manifest=manifest,
            )
        )

    assert raised.value.code == "required_tool_choice_unsupported"
    assert model.calls == []


@pytest.mark.asyncio
async def test_private_impression_experience_normalizes_one_exact_typed_proposal() -> None:
    manifest = _manifest("appraisal:h1", kind="private_impression_reflection")
    model = _RequiredToolQueueModel(
        json.dumps(
            {
                "status": "transition",
                "summary": "She formed a tentative private reading.",
                "attended_source_refs": ["source:private_self"],
                "decision": None,
                "recall_query": None,
                "proposals": [
                    {
                        "proposal_type": "private_impression_transition",
                        "decision": "retain",
                        "predecessor_refs": [],
                        "source_refs": ["appraisal:h1"],
                        "reflection_summary": "Maybe this mattered more than he said.",
                        "confidence_bp": 6100,
                        "expiry_condition": "until_counter_evidence",
                    }
                ],
            }
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")

    result = await role.experience(
        await _request(
            phase="experience",
            purpose="private_impression_reflection",
            capability_manifest=manifest,
        )
    )

    assert result["proposals"] == (
        {
            "contract": "character-interior-typed-proposal.1",
            "proposal_type": "private_impression_transition",
            "purpose": "private_impression_reflection",
            "source_refs": ["source:private_self"],
            "capability_ref": manifest.capability_ref,
            "capability_payload_hash": manifest.payload_hash,
            "payload": {
                "contract": "character-interior-private-impression-transition.1",
                "decision": "retain",
                "predecessor_refs": [],
                "source_refs": ["appraisal:h1"],
                "reflection_summary": "Maybe this mattered more than he said.",
                "confidence_bp": 6100,
                "expiry_condition": "until_counter_evidence",
            },
        },
    )


def test_structured_role_declares_every_builtin_capability_purpose_to_registry() -> None:
    role = StructuredCharacterRoleFaculty(
        model=_QueueModel(_result(status="silent")),
        model_id="deepseek-chat-v4",
    )
    interior = CharacterInterior(projection=_Projection(), role=role)

    registered = set(interior.runtime_health()["purpose_faculties"])

    assert {
        "media_selection",
        "external_perception_attention",
        "qq_attachment_perception",
        "proactive_contact",
        "expression_reconsideration",
        "private_impression_reflection",
        "outcome_selection",
        "life_development_choice",
    } <= registered


@pytest.mark.asyncio
async def test_media_no_op_is_an_explicit_character_decision_without_a_token() -> None:
    manifest = _manifest("media-token:1")
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"decision": "no_op"},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.consider(
        await _request(purpose="media_selection", capability_manifest=manifest)
    )

    assert result["decision"]["payload"] == {
        "contract": "character-interior-media-selection-decision.1",
        "decision": "no_op",
    }


@pytest.mark.asyncio
async def test_media_no_op_with_null_token_is_an_explicit_decline() -> None:
    manifest = _manifest("media-token:1")
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"decision": "no_op", "selected_token": None},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.consider(
        await _request(purpose="media_selection", capability_manifest=manifest)
    )

    assert result["decision"]["payload"] == {
        "contract": "character-interior-media-selection-decision.1",
        "decision": "no_op",
    }
    assert "selected_token" not in result["decision"]["payload"]


@pytest.mark.asyncio
async def test_media_selection_uses_required_tool_and_offered_candidate_enum() -> None:
    manifest = _manifest("media-token:1", "media-token:2")
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "decision": "select",
                    "selected_token": "media-token:2",
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.consider(
        await _request(purpose="media_selection", capability_manifest=manifest)
    )

    assert result["decision"]["payload"]["selected_token"] == "media-token:2"
    tools, tool_choice = model.tool_calls[0]
    assert tools[0]["function"]["name"] == "character_role_media_selection_v1"
    payload_schema = tools[0]["function"]["parameters"]["anyOf"][0]["properties"][
        "decision"
    ]["properties"]["payload"]
    select_branch = next(
        branch
        for branch in payload_schema["anyOf"]
        if branch["properties"]["decision"]["enum"] == ["select"]
    )
    assert select_branch["properties"]["selected_token"]["enum"] == [
        "media-token:1",
        "media-token:2",
    ]
    assert tool_choice == {
        "type": "function",
        "function": {"name": "character_role_media_selection_v1"},
    }


@pytest.mark.asyncio
async def test_media_selection_without_required_tool_support_fails_closed() -> None:
    model = _QueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"decision": "no_op"},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="media_selection",
                capability_manifest=_manifest("media-token:1"),
            )
        )

    assert raised.value.code == "required_tool_choice_unsupported"
    assert model.calls == []


def test_media_selection_rejects_conflicting_candidate_token_views() -> None:
    with pytest.raises(ValueError, match="token views disagree"):
        StructuredRoleToolContracts().media_selection(
            capability_payload={
                "offered_tokens": ["media-token:offered"],
                "candidates": [{"token": "media-token:candidate"}],
            },
            source_refs=("source:private_self",),
            recall_allowed=False,
        )


@pytest.mark.asyncio
async def test_media_selection_required_tool_reaches_deepseek_http_boundary() -> None:
    captured: dict[str, object] = {}
    raw_result = _result(
        status="decision",
        decision={
            "source_refs": ["source:private_self"],
            "payload": {"decision": "no_op"},
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "character_role_media_selection_v1",
                                        "arguments": raw_result,
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        )

    model = DeepSeekChatModel(
        "key",
        "https://api.deepseek.com",
        "deepseek-v4-flash",
        thinking_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await _ProductionStructuredCharacterRoleFaculty(
            model=model,
            model_id="deepseek-v4-flash",
        ).consider(
            await _request(
                purpose="media_selection",
                capability_manifest=_manifest("media-token:1"),
            )
        )
    finally:
        await model.aclose()

    assert result["decision"]["payload"]["decision"] == "no_op"
    assert "response_format" not in captured
    assert captured["tool_choice"] == {
        "type": "function",
        "function": {"name": "character_role_media_selection_v1"},
    }
    tools = captured["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    assert tools[0]["function"]["name"] == "character_role_media_selection_v1"


@pytest.mark.asyncio
async def test_media_generic_silence_is_rejected_in_favor_of_explicit_no_op() -> None:
    role = StructuredCharacterRoleFaculty(
        model=_RequiredToolQueueModel(_result(status="silent")),
        model_id="deepseek-chat",
    )

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="media_selection",
                capability_manifest=_manifest("media-token:1"),
            )
        )

    assert raised.value.code == "phase_status_invalid"


@pytest.mark.asyncio
async def test_media_select_requires_the_selected_candidate_source_closure() -> None:
    manifest = _source_bound_media_manifest()
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "decision": "select",
                    "selected_token": "media-token:source-bound",
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="media_selection",
                capability_manifest=manifest,
            )
        )

    assert raised.value.code == "media_selection_source_unclosed"


@pytest.mark.asyncio
async def test_role_can_request_one_selective_recall() -> None:
    model = _QueueModel(
        _result(
            status="recall_request",
            recall_query="the previous time this place mattered to me",
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.consider(await _request())

    assert result["status"] == "recall_request"
    assert result["recall_query"] == "the previous time this place mattered to me"
    assert result["author_lineage"]["model_id"] == "deepseek-chat"


@pytest.mark.asyncio
async def test_experience_allows_private_transition_without_expression_script() -> None:
    model = _QueueModel(
        _result(status="transition").replace(
            '"proposals": []',
            '"proposals": [{"proposal_type":"affect","source_refs":["source:private_self"]}]',
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.experience(await _request(phase="experience"))

    assert result["status"] == "transition"
    assert result["proposals"][0]["proposal_type"] == "affect"


@pytest.mark.asyncio
async def test_unoffered_token_is_a_precise_structural_failure() -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "decision": "select",
                    "selected_token": "media-token:not-offered",
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="media_selection",
                capability_manifest=_manifest("media-token:1"),
            )
        )

    assert raised.value.code == "selected_token_not_offered"


@pytest.mark.asyncio
async def test_qq_perception_purpose_closes_selection_over_offered_tokens() -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "decision": "select",
                    "selected_token": "opaque-token:1",
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.consider(
        await _request(
            purpose="qq_attachment_perception",
            capability_manifest=_manifest("opaque-token:1", kind="qq_attachment_perception"),
        )
    )

    assert result["decision"]["payload"]["contract"] == (
        "character-interior-qq-attachment-perception-decision.1"
    )
    tools, tool_choice = model.tool_calls[0]
    assert tools[0]["function"]["name"] == "character_role_qq_attachment_perception_v1"
    payload_schema = tools[0]["function"]["parameters"]["anyOf"][0]["properties"][
        "decision"
    ]["properties"]["payload"]
    select_branch = next(
        branch
        for branch in payload_schema["anyOf"]
        if branch["properties"]["decision"]["enum"] == ["select"]
    )
    assert select_branch["properties"]["selected_token"]["enum"] == [
        "opaque-token:1"
    ]
    assert tool_choice == {
        "type": "function",
        "function": {"name": "character_role_qq_attachment_perception_v1"},
    }


@pytest.mark.asyncio
async def test_qq_perception_without_required_tool_support_fails_closed() -> None:
    model = _QueueModel(_result(status="silent"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="qq_attachment_perception",
                capability_manifest=_manifest(
                    "opaque-token:1", kind="qq_attachment_perception"
                ),
            )
        )

    assert raised.value.code == "required_tool_choice_unsupported"
    assert model.calls == []


@pytest.mark.asyncio
async def test_qq_perception_required_tool_reaches_deepseek_http_boundary() -> None:
    captured: dict[str, object] = {}
    raw_result = _result(
        status="decision",
        decision={
            "source_refs": ["source:private_self"],
            "payload": {"decision": "select", "selected_token": "opaque-token:1"},
        },
    )

    def handler(request: httpx.Request) -> httpx.Response:
        captured.update(json.loads(request.content))
        return httpx.Response(
            200,
            json={
                "choices": [
                    {
                        "message": {
                            "tool_calls": [
                                {
                                    "type": "function",
                                    "function": {
                                        "name": "character_role_qq_attachment_perception_v1",
                                        "arguments": raw_result,
                                    },
                                }
                            ]
                        }
                    }
                ]
            },
        )

    model = DeepSeekChatModel(
        "key",
        "https://api.deepseek.com",
        "deepseek-v4-flash",
        thinking_enabled=False,
        transport=httpx.MockTransport(handler),
    )
    try:
        result = await _ProductionStructuredCharacterRoleFaculty(
            model=model,
            model_id="deepseek-v4-flash",
        ).consider(
            await _request(
                purpose="qq_attachment_perception",
                capability_manifest=_manifest(
                    "opaque-token:1", kind="qq_attachment_perception"
                ),
            )
        )
    finally:
        await model.aclose()

    assert result["decision"]["payload"]["selected_token"] == "opaque-token:1"
    assert "response_format" not in captured
    assert captured["tool_choice"] == {
        "type": "function",
        "function": {"name": "character_role_qq_attachment_perception_v1"},
    }
    tools = captured["tools"]
    assert isinstance(tools, list) and len(tools) == 1
    assert tools[0]["function"]["name"] == "character_role_qq_attachment_perception_v1"


@pytest.mark.asyncio
async def test_qq_perception_preserves_role_owned_no_op() -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"decision": "no_op"},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.consider(
        await _request(
            purpose="qq_attachment_perception",
            capability_manifest=_manifest(
                "opaque-token:1", kind="qq_attachment_perception"
            ),
        )
    )

    assert result["decision"]["payload"] == {
        "contract": "character-interior-qq-attachment-perception-decision.1",
        "decision": "no_op",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("purpose", "manifest", "payload"),
    (
        ("media_selection", _manifest("media-token:1"), {"decision": "no_op"}),
        (
            "qq_attachment_perception",
            _manifest("opaque-token:1", kind="qq_attachment_perception"),
            {"selected_token": "opaque-token:1"},
        ),
        (
            "external_perception_attention",
            None,
            {"selections": []},
        ),
    ),
)
@pytest.mark.asyncio
async def test_pure_capability_purposes_reject_domain_proposals(
    purpose: str,
    manifest: _InteriorCapabilityManifest | None,
    payload: dict[str, object],
) -> None:
    if manifest is None:
        manifest = _external_manifest()
    response = _result(
        status="decision",
        decision={
            "source_refs": ["source:private_self"],
            "payload": payload,
        },
    ).replace(
        '"proposals": []',
        '"proposals": [{"proposal_type":"affect","source_refs":["source:private_self"]}]',
    )
    role = StructuredCharacterRoleFaculty(
        model=(
            _RequiredToolQueueModel(response)
            if purpose in {"media_selection", "qq_attachment_perception"}
            else _QueueModel(response)
        ),
        model_id="deepseek-chat",
    )

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose=purpose,
                capability_manifest=manifest,
            )
        )

    assert raised.value.code == "purpose_proposals_not_allowed"


def _external_manifest(*, deployment_mode: str = "shadow") -> _InteriorCapabilityManifest:
    candidates = [
        {
            "candidate_token": f"candidate:{index}",
            "candidate_ref": f"candidate:{index}",
            "exact_signal_revisions": [f"signal-revision:{index}"],
            "accessible_channels": [
                {
                    "channel_ref": "channel:public-feed",
                    "accessible_source_ids": ["source:public-feed"],
                    "evidence_refs": ["capability:public-feed"],
                }
            ],
            "model_visible_material": [
                {
                    "signal_revision_ref": f"signal-revision:{index}",
                    "source_id": "source:public-feed",
                }
            ],
        }
        for index in (1, 2)
    ]
    payload: dict[str, object] = {
        "contract": "external-perception-attention-capability.1",
        "deployment_mode": deployment_mode,
        "candidates": candidates,
    }
    if deployment_mode == "live":
        payload["durable_snapshots"] = [
            {
                "signal_revision_ref": f"signal-revision:{index}",
                "headline": f"fixture headline {index}",
                "licensed_summary": f"fixture summary {index}",
                "may_quote": False,
            }
            for index in (1, 2)
        ]
    payload_json = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    import hashlib

    return _InteriorCapabilityManifest(
        capability_ref="capability:external-perception:71",
        capability_kind="external_perception_attention",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
        # Revision ids are sidecar capability tokens.  Only the committed
        # channel authority is a source ref understood by the World ledger.
        source_refs=("capability:public-feed",),
    )


@pytest.mark.asyncio
async def test_external_attention_allows_character_to_select_zero_candidates() -> None:
    model = _QueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"selections": []},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.consider(
        await _request(
            purpose="external_perception_attention",
            capability_manifest=_external_manifest(),
        )
    )

    assert result["decision"]["payload"] == {
        "contract": "external-perception-attention-decision.1",
        "selections": [],
    }


@pytest.mark.asyncio
async def test_capability_proposal_failure_gets_one_same_author_correction() -> None:
    decision = {
        "source_refs": ["source:private_self"],
        "payload": {"selections": []},
    }
    invalid = _result(status="decision", decision=decision).replace(
        '"proposals": []',
        '"proposals": [{"proposal_type":"affect","source_refs":["source:private_self"]}]',
    )
    model = _QueueModel(invalid, _result(status="decision", decision=decision))
    manifest = _external_manifest()
    interior = CharacterInterior(
        projection=_Projection(),
        role=StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat"),
    )
    opportunity = InteriorOpportunity(
        opportunity_ref="opportunity:external:71",
        inner_turn_ref="turn:external:71",
        world_id="world:test",
        actor_ref="character:zhizhi",
        trigger_ref="trigger:external:71",
        cursor=_CURSOR,
        logical_time=_NOW,
        purpose="external_perception_attention",
        source_refs=("source:private_self",),
        capability_manifest=manifest,
    )

    result = await interior.consider(opportunity)

    assert result.status == "decided"
    assert len(model.calls) == 2
    correction = json.loads(model.calls[1][0][-1]["content"])["correction"]
    assert correction["failure_code"] == "purpose_proposals_not_allowed"
    assert "proposals" in correction["failure_detail"]


@pytest.mark.asyncio
async def test_external_attention_allows_multiple_source_closed_selections() -> None:
    selections = [
        {
            "candidate_ref": f"candidate:{index}",
            "exact_signal_revision_refs": [f"signal-revision:{index}"],
            "selected_channel_ref": "channel:public-feed",
            "subjective_summary": f"my reading {index}",
            "epistemic_notes": "",
            "attended_context_refs": ["source:private_self"],
        }
        for index in (1, 2)
    ]
    model = _QueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": [
                    "source:private_self",
                    "capability:public-feed",
                ],
                "payload": {"selections": selections},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    result = await role.consider(
        await _request(
            purpose="external_perception_attention",
            capability_manifest=_external_manifest(),
        )
    )

    assert result["decision"]["payload"]["selections"] == selections


@pytest.mark.asyncio
async def test_external_attention_rejects_unoffered_candidate_without_local_ignore() -> None:
    model = _QueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "selections": [
                        {
                            "candidate_ref": "candidate:not-offered",
                            "exact_signal_revision_refs": ["signal:not-offered"],
                            "selected_channel_ref": "channel:not-offered",
                            "subjective_summary": "invented",
                            "epistemic_notes": "",
                            "attended_context_refs": [],
                        }
                    ]
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(
            await _request(
                purpose="external_perception_attention",
                capability_manifest=_external_manifest(),
            )
        )

    assert raised.value.code == "external_attention_candidate_not_offered"


@pytest.mark.asyncio
async def test_additional_purpose_contract_extends_structure_not_role_behavior() -> None:
    contract = PurposeDecisionContract(
        purpose="future_private_capability",
        payload_contract="character-interior-future-private-decision.1",
        capability_kind="future_private_capability",
        offered_token_fields=("offered_tokens",),
        selected_token_required=True,
    )
    model = _QueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {"selected_token": "future-token:1", "free_reason": "mine"},
            },
        )
    )
    role = StructuredCharacterRoleFaculty(
        model=model,
        model_id="deepseek-chat",
        purpose_contracts=(contract,),
    )

    result = await role.consider(
        await _request(
            purpose="future_private_capability",
            capability_manifest=_manifest(
                "future-token:1",
                kind="future_private_capability",
            ),
        )
    )

    assert result["decision"]["payload"] == {
        "contract": "character-interior-future-private-decision.1",
        "selected_token": "future-token:1",
        "free_reason": "mine",
    }


@pytest.mark.asyncio
async def test_core_requested_correction_uses_same_author_and_names_exact_failure() -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "decision": "select",
                    "selected_token": "media-token:not-offered",
                },
            },
        ),
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "decision": "select",
                    "selected_token": "media-token:1",
                },
            },
        ),
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")
    manifest = _manifest("media-token:1")
    initial = await _request(purpose="media_selection", capability_manifest=manifest)
    with pytest.raises(StructuredRoleResultError):
        await role.consider(initial)

    corrected = await role.consider(
        await _request(
            purpose="media_selection",
            capability_manifest=manifest,
            correction_ordinal=1,
            correction_failure_code="selected_token_not_offered",
        )
    )

    assert len(model.calls) == 2
    correction_payload = json.loads(model.calls[1][0][-1]["content"])
    assert correction_payload["correction"]["failure_code"] == ("selected_token_not_offered")
    assert "offered token" in correction_payload["correction"]["failure_detail"]
    assert corrected["author_lineage"]["attempt_ordinal"] == 1
    assert corrected["author_lineage"]["parent_model_call_id"].startswith(
        "model-call:character-interior:sha256:"
    )


@pytest.mark.asyncio
async def test_character_interior_performs_same_author_structural_correction() -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "decision": "select",
                    "selected_token": "media-token:not-offered",
                },
            },
        ),
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "decision": "select",
                    "selected_token": "media-token:1",
                },
            },
        ),
    )
    manifest = _manifest("media-token:1")
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")
    interior = CharacterInterior(projection=_Projection(), role=role)
    opportunity = InteriorOpportunity(
        opportunity_ref="opportunity:71",
        inner_turn_ref="turn:71",
        world_id="world:test",
        actor_ref="character:zhizhi",
        trigger_ref="trigger:71",
        cursor=_CURSOR,
        logical_time=_NOW,
        purpose="media_selection",
        source_refs=("source:private_self",),
        capability_manifest=manifest,
        context_note="One source-bound media choice became available.",
    )

    decision = await interior.consider(opportunity)

    assert decision.status == "decided"
    assert decision.failure_code is None
    assert decision.decision is not None
    assert decision.decision["payload"]["selected_token"] == "media-token:1"
    assert decision.author_lineage is not None
    assert decision.author_lineage.attempt_ordinal == 1
    assert decision.instant_private_self is not None
    assert decision.instant_private_self.summary == "private decision"
    assert decision.instant_private_self.attended_source_refs == ("source:private_self",)
    assert len(model.calls) == 2
    correction_payload = json.loads(model.calls[1][0][-1]["content"])
    assert correction_payload["correction"]["failure_code"] == ("selected_token_not_offered")


@pytest.mark.asyncio
async def test_life_development_cross_field_failure_is_corrected_inside_one_inner_turn() -> None:
    manifest = _life_development_manifest()
    invalid = {
        "decision": "accept",
        "intention_summary": "我想去看看。",
        "importance_bp": 5200,
        "opens_at": (_NOW + timedelta(hours=2, minutes=30)).isoformat(),
        "closes_at": (_NOW + timedelta(hours=3, minutes=30)).isoformat(),
        "participant_refs": ["user:not-offered"],
        "crystallized_aspiration_source_ref": "aspiration:travel",
    }
    corrected = {**invalid, "participant_refs": ["npc:friend"]}
    model = _RequiredToolQueueModel(
        *(
            json.dumps(
                {
                    "status": "decision",
                    "summary": "private decision",
                    "attended_source_refs": ["source:private_self"],
                    "decision": {
                        "source_refs": ["source:private_self"],
                        "payload": {"completion": item},
                    },
                    "recall_query": None,
                    "proposals": [],
                },
                ensure_ascii=False,
            )
            for item in (invalid, corrected)
        ),
    )
    interior = CharacterInterior(
        projection=_Projection(),
        role=StructuredCharacterRoleFaculty(
            model=model,
            model_id="deepseek-chat",
        ),
    )
    opportunity = InteriorOpportunity(
        opportunity_ref="opportunity:life-development:71",
        inner_turn_ref="turn:life-development:71",
        world_id="world:test",
        actor_ref="character:zhizhi",
        trigger_ref="trigger:71",
        cursor=_CURSOR,
        logical_time=_NOW,
        purpose="life_development_choice",
        source_refs=("source:private_self",),
        capability_manifest=manifest,
        context_note="One executable life opportunity is available.",
    )

    result = await interior.consider(opportunity)

    assert result.status == "decided", result
    assert result.author_lineage is not None
    assert result.author_lineage.attempt_ordinal == 1
    assert result.author_lineage.parent_model_call_id is not None
    assert result.decision is not None
    assert result.decision["payload"]["completion"] == {
        **corrected,
        "opens_at": corrected["opens_at"].replace("+00:00", "Z"),
        "closes_at": corrected["closes_at"].replace("+00:00", "Z"),
    }
    assert len(model.calls) == 2
    initial_request = json.loads(model.calls[0][0][-1]["content"])
    corrected_request = json.loads(model.calls[1][0][-1]["content"])
    assert corrected_request["capability_manifest"] == initial_request["capability_manifest"]
    assert corrected_request["correction"]["failure_code"] == ("unsupported_character_participant")


@pytest.mark.asyncio
async def test_provider_failure_is_not_replaced_by_discovered_fallback() -> None:
    model = _QueueModel(TimeoutError("author provider unavailable"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    with pytest.raises(TimeoutError, match="author provider unavailable"):
        await role.consider(await _request())

    assert model.fallback.calls == 0
    assert len(model.calls) == 1


@pytest.mark.asyncio
async def test_prompt_exposes_all_facets_and_no_engagement_behavior_recipe() -> None:
    model = _QueueModel(_result(status="no_change"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat")

    await role.experience(await _request(phase="experience"))

    prompt = "\n".join(item["content"] for item in model.calls[0][0]).lower()
    assert all(name in prompt for name in FACET_NAMES)
    payload = json.loads(model.calls[0][0][-1]["content"])
    assert "inner_life_snapshot" in payload
    assert "instant_private_self" not in payload
    assert "instant private self" in prompt
    assert "selective_recall" in prompt
    wire = payload["wire_contract"]
    assert wire["placement_rules"]["generic_decision"].startswith(
        "When status is decision, decision MUST be an object"
    )
    assert wire["shape_example"]["generic_decision"]["decision"] == {
        "source_refs": ["<one supplied pinned source ref>"],
        "payload": {"<purpose-specific field>": "<role-authored value>"},
    }
    for forbidden in (
        "always reply",
        "never stay silent",
        "ask a question",
        "keep the conversation going",
        "be warm",
        "be helpful",
        "engagement objective",
    ):
        assert forbidden not in prompt


def test_fixture_composition_installs_the_structured_author_as_primary() -> None:
    interior = compose_fixture_character_interior(model=_QueueModel(_result(status="silent")))

    health = interior.runtime_health()

    assert health["primary_author_faculty"] == "structured-character-role"
    assert health["projection_contract"] == "subject_bound"


@pytest.mark.asyncio
async def test_bare_world_stimulus_proposal_is_rejected_without_host_authored_envelope() -> None:

    model = _RequiredToolQueueModel(
        json.dumps(
            {
                "proposal_type": "world_stimulus_appraisal_result",
                "decision": "activate",
                "brief_rationale": "this changed how I feel",
                "behavior_tendency": "respond",
                "stance": "moved",
                "display_strategy": "share softly",
                "confidence": 7000,
                "meaning_candidates": [{"meaning": "connection", "confidence": 7000}],
                "attribution": "situation",
                "severity": 4000,
            },
            ensure_ascii=False,
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-chat-v4")
    from companion_daemon.world_v2.schema_core import canonicalize_json_value

    stimulus_payload_json = json.dumps(
        canonicalize_json_value(
            {
                "contract": "character-interior-world-stimulus-capability.1",
                "process_kind": "npc_world_appraisal",
                "stimulus_kind": "settled_world_occurrence",
                "source_event": {
                    "event_id": "source:private_self",
                    "event_type": "WorldOccurrenceSettled",
                },
                "result_choices": ["no_change", "activate"],
            }
        ),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    manifest = _InteriorCapabilityManifest(
        capability_ref="capability:world-stimulus:1",
        capability_kind="world_stimulus_appraisal",
        payload_json=stimulus_payload_json,
        payload_hash=("sha256:" + hashlib.sha256(stimulus_payload_json.encode()).hexdigest()),
        source_refs=("source:private_self",),
    )
    with pytest.raises(StructuredRoleResultError, match="role_result_schema_invalid"):
        await role.experience(
            await _request(
                phase="experience",
                purpose="world_stimulus_appraisal",
                capability_manifest=manifest,
            )
        )


def test_strict_proactive_unwrap_accepts_already_unwrapped_role_json() -> None:
    contract = _strict_proactive_contract()
    inner = _silent_proactive_role_object()

    unwrapped = contract.unwrap(json.dumps(inner, ensure_ascii=False))

    assert json.loads(unwrapped)["status"] == "decision"
    assert json.loads(unwrapped)["summary"] == inner["summary"]


def test_strict_proactive_unwrap_closes_missing_result_wrapper_brace() -> None:
    contract = _strict_proactive_contract()
    inner = _silent_proactive_role_object()
    wrapped = json.dumps({"result": inner}, ensure_ascii=False)
    assert wrapped.endswith("}")

    unwrapped = contract.unwrap(wrapped[:-1])

    assert json.loads(unwrapped)["status"] == "decision"
    assert json.loads(unwrapped)["summary"] == inner["summary"]


def test_strict_proactive_unwrap_accepts_fenced_json_object() -> None:
    contract = _strict_proactive_contract()
    inner = _silent_proactive_role_object()
    raw = "```json\n" + json.dumps({"result": inner}, ensure_ascii=False) + "\n```"

    unwrapped = contract.unwrap(raw)

    assert json.loads(unwrapped)["status"] == "decision"
    assert json.loads(unwrapped)["summary"] == inner["summary"]


def test_strict_proactive_unwrap_decodes_string_encoded_result() -> None:
    contract = _strict_proactive_contract()
    inner = _silent_proactive_role_object()
    raw = json.dumps({"result": json.dumps(inner, ensure_ascii=False)}, ensure_ascii=False)

    unwrapped = contract.unwrap(raw)

    assert json.loads(unwrapped)["status"] == "decision"
    assert json.loads(unwrapped)["summary"] == inner["summary"]


def test_strict_proactive_unwrap_takes_the_first_complete_object() -> None:
    contract = _strict_proactive_contract()
    inner = _silent_proactive_role_object()
    raw = (
        json.dumps({"result": inner}, ensure_ascii=False)
        + json.dumps({"note": "trailing sibling object"}, ensure_ascii=False)
    )

    unwrapped = contract.unwrap(raw)

    assert json.loads(unwrapped)["status"] == "decision"
    assert json.loads(unwrapped)["summary"] == inner["summary"]


def test_strict_proactive_unwrap_still_rejects_truncated_string() -> None:
    contract = _strict_proactive_contract()
    inner = _silent_proactive_role_object()
    wrapped = json.dumps({"result": inner}, ensure_ascii=False)

    with pytest.raises(ValueError, match="must be one JSON object"):
        contract.unwrap(wrapped[:40])


def test_strict_proactive_unwrap_ignores_sibling_keys_beside_result() -> None:
    contract = _strict_proactive_contract()
    inner = _silent_proactive_role_object()

    unwrapped = contract.unwrap(
        json.dumps({"result": inner, "reasoning": "hidden chain"}, ensure_ascii=False)
    )

    decoded = json.loads(unwrapped)
    assert decoded["status"] == "decision"
    assert "reasoning" not in decoded


def test_strict_proactive_unwrap_failure_includes_actual_root_keys() -> None:
    contract = _strict_proactive_contract()

    with pytest.raises(ValueError, match=r"got keys=\['note', 'reasoning', 'status'\]") as caught:
        contract.unwrap(
            json.dumps(
                {
                    "status": "decision",
                    "reasoning": "the walk felt unfinished",
                    "note": "刚在傍晚散步呢",
                },
                ensure_ascii=False,
            )
        )

    assert "structured role tool result wrapper is invalid" in str(caught.value)


@pytest.mark.asyncio
async def test_strict_proactive_faculty_accepts_already_unwrapped_and_extra_siblings() -> None:
    inner = _silent_proactive_role_object()
    model = _StrictToolQueueModel(
        json.dumps(inner, ensure_ascii=False),
        json.dumps({"result": inner, "reasoning": "hidden chain"}, ensure_ascii=False),
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")
    manifest = _proactive_manifest()

    already_unwrapped = await role.consider(
        await _request(purpose="proactive_contact", capability_manifest=manifest)
    )
    with_siblings = await role.consider(
        await _request(purpose="proactive_contact", capability_manifest=manifest)
    )

    assert already_unwrapped["status"] == "decision"
    assert with_siblings["status"] == "decision"
    assert already_unwrapped["decision"]["payload"]["timing_choice"] == "silent"
    assert with_siblings["decision"]["payload"]["timing_choice"] == "silent"


@pytest.mark.asyncio
async def test_strict_proactive_unwrap_still_rejects_invalid_inner_payload() -> None:
    inner = _silent_proactive_role_object()
    inner["decision"]["payload"]["private_turn_state"] = {
        "inner_state_summary": "secret private state",
        "attended_source_refs": ["source:private_self"],
    }
    model = _StrictToolQueueModel(
        json.dumps({"result": inner, "reasoning": "hidden chain"}, ensure_ascii=False)
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    with pytest.raises(StructuredRoleResultError) as caught:
        await role.consider(
            await _request(
                purpose="proactive_contact",
                capability_manifest=_proactive_manifest(),
            )
        )

    assert caught.value.code == "role_result_schema_invalid"
    assert "got keys=" not in caught.value.detail
    assert "private_turn_state" in caught.value.detail


@pytest.mark.asyncio
async def test_strict_proactive_unwrap_logs_one_warning_with_actual_keys(
    caplog: pytest.LogCaptureFixture,
) -> None:
    model = _StrictToolQueueModel(
        json.dumps(
            {
                "status": "decision",
                "reasoning": "the walk felt unfinished",
                "note": "刚在傍晚散步呢",
            },
            ensure_ascii=False,
        )
    )
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    with caplog.at_level(
        logging.WARNING,
        logger="companion_daemon.world_v2.character_interior.structured_role",
    ):
        with pytest.raises(StructuredRoleResultError) as caught:
            await role.consider(
                await _request(
                    purpose="proactive_contact",
                    capability_manifest=_proactive_manifest(),
                )
            )

    records = [
        record
        for record in caplog.records
        if "structured role validation rejected" in record.getMessage()
    ]
    assert len(records) == 1
    message = records[0].getMessage()
    assert "purpose=proactive_contact" in message
    assert "code=role_result_schema_invalid" in message
    assert "got keys=" in message
    assert "got keys=" in caught.value.detail
    assert "刚在傍晚散步呢" in caught.value.rejected_raw


@pytest.mark.asyncio
async def test_proactive_contract_copy_keeps_private_state_out_of_payload() -> None:
    inner = _silent_proactive_role_object()
    model = _RequiredToolQueueModel(json.dumps(inner, ensure_ascii=False))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    await role.consider(
        await _request(purpose="proactive_contact", capability_manifest=_proactive_manifest())
    )

    system = model.calls[0][0][0]["content"]
    user = json.loads(model.calls[0][0][1]["content"])
    contract = user["purpose_contract"]["payload_schema"]
    instruction = user["purpose_instruction"]

    assert "payload 里禁止 private_turn_state" in system
    assert "inbound 相反" in system
    assert "world_claims 写 []" in system
    assert "对话 beat 不是 current_world" in system
    assert "payload 里禁止 private_turn_state" in instruction
    assert "inbound 相反" in instruction
    assert "world_claims 写 []" in instruction
    assert "对话 beat 不是 current_world" in instruction
    assert "subjective_or_hypothetical" in contract["world_claims"][0]["scope"]
    assert "payload 里禁止 private_turn_state" in contract["private_state_rule"]
    assert "world_claims 写 []" in contract["author_notes"]
    assert "对话 beat 不是 current_world" in contract["author_notes"]
    assert "citeable_sources" in user
    assert user["citeable_sources"]["items"]
    assert "只写下面的 id" in user["citeable_sources"]["instruction"]
    assert "基点" in instruction
    assert "不是百分制" in instruction
    assert "基点" in contract["response_expectation"]
    assert "about_us" in contract
    assert "us_deltas" in contract
    assert "keep_impression" in contract
    assert "declared_display" in contract


@pytest.mark.asyncio
async def test_proactive_contact_catalog_preserves_sources_beyond_eight_attention_slots() -> None:
    extra_refs = tuple(f"dialogue:observation:extra:{index}" for index in range(20))
    model = _RequiredToolQueueModel(json.dumps(_silent_proactive_role_object(), ensure_ascii=False))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    await role.consider(await _pinned_dialogue_request(extra_refs))

    user = json.loads(model.calls[0][0][1]["content"])
    items = user["citeable_sources"]["items"]
    assert set(extra_refs).issubset({item["ref"] for item in items})
    assert len(items) > 8
    assert "attended_source_refs 最多 8 条" in user["purpose_instruction"]


@pytest.mark.asyncio
async def test_proactive_contact_overflowing_attended_refs_bound_without_reselection() -> None:
    extra_refs = tuple(f"dialogue:observation:extra:{index}" for index in range(20))
    payload = _silent_proactive_role_object()
    payload["attended_source_refs"] = [
        "source:private_self",
        *list(extra_refs),
    ]
    model = _RequiredToolQueueModel(json.dumps(payload, ensure_ascii=False))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.consider(await _pinned_dialogue_request(extra_refs))

    assert len(result["attended_source_refs"]) == 8
    assert result["attended_source_refs"][0] == "source:private_self"
    assert len(model.calls) == 1


@pytest.mark.asyncio
async def test_background_reference_wire_decodes_only_the_pinned_dictionary() -> None:
    from companion_daemon.world_v2.reference_wire import expand_reference_view

    ref = "dialogue:observation:" + "a" * 64
    refs = (ref, *("dialogue:observation:" + hashlib.sha256(str(i).encode()).hexdigest() for i in range(20)))
    request = await _pinned_dialogue_request(
        refs, capability_manifest=_proactive_manifest().model_copy(
            update={"source_refs": ("source:private_self", *refs)},
        ),
    )

    class AliasModel:
        supports_required_tool_choice = True

        async def complete_json(self, messages, **kwargs):
            return await self.complete(messages, **kwargs)

        async def complete(self, messages, **kwargs):
            self.messages = messages
            body = json.loads(messages[1]["content"])
            self.alias = next(item["ref"] for item in body["citeable_sources"]["items"] if item["ref"].startswith("@r:"))
            assert self.alias in {item["ref"] for item in body["citeable_sources"]["items"]}
            assert "entries" not in body["reference_dictionary"]
            value = _silent_proactive_role_object()
            value["attended_source_refs"] = [self.alias]
            self.raw = json.dumps(value, ensure_ascii=False)
            return self.raw

    model = AliasModel()
    role = StructuredCharacterRoleFaculty(model=model, model_id="fixture", reference_wire=True)
    result = await role.consider(request)
    plain = StructuredCharacterRoleFaculty(model=model, model_id="fixture")
    # Changing transport must not invalidate a paid, already valid semantic
    # turn for the same source pin or introduce another character author.
    assert role.author_identity == plain.author_identity
    expected = json.loads(plain._messages(request, contract=plain._resolve_contract(request))[1]["content"])
    messages, tool, bindings = role._prepare_request(request, contract=role._resolve_contract(request))
    assert expand_reference_view(json.loads(model.messages[1]["content"]), bindings) == expected
    assert tuple(result["attended_source_refs"]) == (ref,)
    assert result["author_lineage"]["model_version"] == "fixture"
    assert json.loads(model.messages[1]["content"])["reference_dictionary"]["contract"] == "opaque-reference-wire.3"
    assert result["author_lineage"]["request_hash"] == role._provider_request_hash(
        messages=messages, tool_contract=tool, reference_bindings=bindings,
    )
    assert result["author_lineage"]["response_hash"] == "sha256:" + hashlib.sha256(model.raw.encode()).hexdigest()


def test_background_attention_wire_preserves_canonical_capacity():
    from companion_daemon.world_v2.character_interior.structured_role import _ExpandedAttentionWireRoleResult

    value = {"status": "no_change", "summary": "我注意到这些。",
             "attended_source_refs": [f"source:{i}" for i in range(32)]}
    assert _ExpandedAttentionWireRoleResult.model_validate(value).attended_source_refs == value["attended_source_refs"]
    with pytest.raises(ValueError):
        _ExpandedAttentionWireRoleResult.model_validate({**value, "attended_source_refs": value["attended_source_refs"] + ["source:overflow"]})


@pytest.mark.asyncio
async def test_background_prefix_preserves_environment_before_changing_capability():
    import os
    from companion_daemon.world_v2.reference_wire import expand_reference_view

    model = _RequiredToolQueueModel(_world_stimulus_no_change_result())
    plain = StructuredCharacterRoleFaculty(model=model, model_id="fixture")
    compact = StructuredCharacterRoleFaculty(model=model, model_id="fixture", reference_wire=True)
    request = await _request(
        phase="experience", purpose="world_stimulus_appraisal",
        capability_manifest=_world_stimulus_manifest(),
    )
    # Different opportunity bindings must still invalidate their request hash,
    # but must not renumber or precede the unchanged character environment.
    manifest = request.capability_manifest
    changed = request.model_copy(update={
        "inner_turn_id": "character-inner-turn:test:72",
        "capability_manifest": manifest.model_copy(update={
            "capability_ref": "capability:new:" + "a" * 64,
        }),
    })
    views = []
    for item in (request, changed):
        expected = json.loads(plain._base_messages(item, contract=plain._resolve_contract(item))[1]["content"])
        messages, tool, bindings = compact._prepare_request(item, contract=compact._resolve_contract(item))
        assert expand_reference_view(json.loads(messages[1]["content"]), bindings) == expected
        views.append(messages[1]["content"])
    prefix = os.path.commonprefix(views)
    assert '"inner_life_snapshot"' in prefix
    assert prefix.index('"inner_life_snapshot"') < prefix.index('"capability_manifest"')
    assert views[0] != views[1]


def test_compact_proactive_tool_preserves_the_complete_old_strict_schema():
    from companion_daemon.world_v2.character_interior.local_schema_references import expand_local_schema_references

    compiler = StructuredRoleToolContracts()
    arguments = dict(capability_payload=_proactive_manifest().payload, recall_allowed=True)
    old = compiler.proactive_contact(**arguments, schema_dialect="deepseek-strict")
    compact = compiler.proactive_contact(**arguments, schema_dialect="deepseek-strict-compact")
    before = old.provider_tools[0]["function"]["parameters"]
    after = compact.provider_tools[0]["function"]["parameters"]
    assert expand_local_schema_references(after) == before
    assert len(json.dumps(after)) < len(json.dumps(before)) * 0.7
    assert old.identity.version == "1" and compact.identity.version == "2"
    assert old.identity.tool_name != compact.identity.tool_name


class _PinnedDialogueProjection(_Projection):
    def __init__(self, extra_refs: tuple[str, ...]) -> None:
        self._extra_refs = extra_refs

    async def project(self, *, subject):
        material = await super().project(subject=subject)
        situation = dict(material["situation"])
        situation["source_refs"] = tuple(
            dict.fromkeys((*situation["source_refs"], *self._extra_refs))
        )
        material["situation"] = situation
        return material


async def _pinned_dialogue_request(
    extra_refs: tuple[str, ...],
    capability_manifest: _InteriorCapabilityManifest | None = None,
) -> _InteriorRoleRequest:
    manifest = capability_manifest or _proactive_manifest()
    opportunity = InteriorOpportunity(
        opportunity_ref="opportunity:71",
        inner_turn_ref="turn:71",
        world_id="world:test",
        actor_ref="character:zhizhi",
        trigger_ref="trigger:71",
        cursor=_CURSOR,
        logical_time=_NOW,
        purpose="proactive_contact",
        source_refs=("source:private_self",),
        capability_manifest=manifest,
        context_note="One source-bound opportunity became available.",
    )
    interior = CharacterInterior(
        projection=_PinnedDialogueProjection(extra_refs),
        role=_ProjectionOnlyRole(),
    )
    snapshot = await interior.project(opportunity)
    return _InteriorRoleRequest(
        inner_turn_id="character-inner-turn:test:71",
        phase="consider",
        subject_ref="subject:71",
        trigger_ref="trigger:71",
        purpose="proactive_contact",
        context_note=opportunity.context_note,
        subject_source_refs=opportunity.source_refs,
        capability_manifest=manifest,
        snapshot=snapshot,
    )


@pytest.mark.asyncio
async def test_proactive_unique_shape_repair_does_not_call_the_model_again() -> None:
    plan_hash = "8c27ad02" + "ab" * 28
    beat_hash = "b7e7e7e7" + "cd" * 28
    canonical = (
        f"dialogue:expression:plan:expression:{plan_hash}:beat:chat-reply:{beat_hash}:2"
    )
    damaged = f"dialogue:expression:plan:expression:{plan_hash}:2"
    payload = _silent_proactive_role_object()
    payload["attended_source_refs"] = [damaged]
    payload["decision"]["source_refs"] = [damaged]
    model = _RequiredToolQueueModel(json.dumps(payload, ensure_ascii=False))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.consider(await _pinned_dialogue_request((canonical,)))

    assert result["attended_source_refs"] == (canonical,)
    assert result["decision"]["source_refs"] == [canonical]
    assert len(model.calls) == 1


@pytest.mark.asyncio
async def test_proactive_extra_observation_segment_restores_without_reselection() -> None:
    obs_hash = "544acb33c0ffee" + "ab" * 28
    canonical = (
        "dialogue:observation:observation:qq:2759284998:"
        f"qq-coalesced:{obs_hash}"
    )
    damaged = (
        "dialogue:observation:observation:observation:qq:2759284998:"
        f"qq-coalesced:{obs_hash}"
    )
    payload = _silent_proactive_role_object()
    payload["attended_source_refs"] = [damaged]
    payload["decision"]["source_refs"] = [damaged]
    model = _RequiredToolQueueModel(json.dumps(payload, ensure_ascii=False))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.consider(await _pinned_dialogue_request((canonical,)))

    assert result["attended_source_refs"] == (canonical,)
    assert result["decision"]["source_refs"] == [canonical]
    assert len(model.calls) == 1


@pytest.mark.asyncio
async def test_private_impression_prompt_does_not_mint_citeable_source_ids() -> None:
    model = _RequiredToolQueueModel(_private_impression_result())
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    await role.experience(
        await _request(
            phase="experience",
            purpose="private_impression_reflection",
            capability_manifest=_private_impression_manifest(),
        )
    )

    user = json.loads(model.calls[0][0][1]["content"])
    assert "citeable_sources" not in user


@pytest.mark.asyncio
async def test_proactive_short_catalog_id_restores_canonical_ref() -> None:
    request = await _pinned_dialogue_request(())
    probe_model = _RequiredToolQueueModel(
        json.dumps(_silent_proactive_role_object(), ensure_ascii=False)
    )
    probe = StructuredCharacterRoleFaculty(
        model=probe_model, model_id="deepseek-v4-flash"
    )
    await probe.consider(request)
    items = json.loads(probe_model.calls[0][0][1]["content"])["citeable_sources"]["items"]
    token = items[0]["id"]
    canonical = items[0]["ref"]
    payload = _silent_proactive_role_object()
    payload["attended_source_refs"] = [token]
    payload["decision"]["source_refs"] = [token]
    model = _RequiredToolQueueModel(json.dumps(payload, ensure_ascii=False))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash")

    result = await role.consider(request)

    assert result["attended_source_refs"] == (canonical,)
    assert result["decision"]["source_refs"] == [canonical]


@pytest.mark.asyncio
async def test_ambiguous_beat_index_fails_closed_with_precise_chinese_detail() -> None:
    plan_hash = "8c27ad02" + "ab" * 28
    beat_hash = "b7e7e7e7" + "cd" * 28
    beat_one = (
        f"dialogue:expression:plan:expression:{plan_hash}:beat:chat-reply:{beat_hash}:1"
    )
    beat_two = (
        f"dialogue:expression:plan:expression:{plan_hash}:beat:chat-reply:{beat_hash}:2"
    )
    payload = _silent_proactive_role_object()
    payload["attended_source_refs"] = [
        f"dialogue:expression:plan:expression:{plan_hash}:3"
    ]
    payload["decision"]["source_refs"] = ["source:private_self"]
    model = _RequiredToolQueueModel(json.dumps(payload, ensure_ascii=False))
    role = StructuredCharacterRoleFaculty(model=model, model_id="deepseek-v4-flash", host_clerical_binding=False)

    with pytest.raises(StructuredRoleResultError) as raised:
        await role.consider(await _pinned_dialogue_request((beat_one, beat_two)))

    assert raised.value.code == "attended_source_unpinned"
    assert "attended_source_refs" in raised.value.detail
    assert plan_hash[:8] in raised.value.detail
    assert "不能猜" in raised.value.detail or "无法唯一" in raised.value.detail
    assert "s0" in raised.value.detail
    assert "不要手写拼接" in raised.value.detail


@pytest.mark.asyncio
async def test_proactive_role_can_select_late_fact_alias_with_exact_scope_permission():
    extra_refs = tuple(f"dialogue:observation:extra:{index}" for index in range(20))
    selected_ref = extra_refs[-1]
    base = _proactive_manifest()
    payload = json.loads(base.payload_json)
    payload["world_claim_source_lanes"] = {
        "contract": "proactive-world-claim-source-lanes.1",
        "source_refs_by_scope": {
            "counterpart_history": [selected_ref], "shared_history": [],
            "current_world": [], "past_world": [], "stable_identity": [],
        },
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    manifest = base.model_copy(update={
        "payload_json": raw, "payload_hash": "sha256:" + hashlib.sha256(raw.encode()).hexdigest(),
    })

    class LateSourceRole(_RequiredToolQueueModel):
        async def complete_json(self, messages, **kwargs):
            packet = json.loads(messages[1]["content"])
            catalog = packet["citeable_sources"]["items"]
            selected = next(item for item in catalog if item["ref"] == selected_ref)
            assert catalog.index(selected) >= 8
            assert selected["world_claim_scopes"] == ["counterpart_history"]
            private = next(item for item in catalog if item["ref"] == "source:private_self")
            assert private["world_claim_scopes"] == []
            value = _silent_proactive_role_object()
            value["attended_source_refs"] = [selected["id"]]
            value["decision"]["source_refs"] = [selected["id"]]
            value["decision"]["payload"].update(
                timing_choice="now", beats=[{"modality": "text", "text": "你说周五要分享。"}],
                world_claims=[{"claim_text": "你说周五要分享。", "scope": "counterpart_history",
                               "source_refs": [selected["id"]]}],
            )
            self.responses.append(json.dumps(value, ensure_ascii=False))
            return await super().complete_json(messages, **kwargs)

    model = LateSourceRole()
    role = StructuredCharacterRoleFaculty(model=model, model_id="fixture")
    request = await _pinned_dialogue_request(extra_refs, capability_manifest=manifest)
    result = await role.consider(request)
    assert len(model.calls) == 1
    assert tuple(result["attended_source_refs"]) == (selected_ref,)
    assert tuple(result["decision"]["payload"]["world_claims"][0]["source_refs"]) == (selected_ref,)


@pytest.mark.asyncio
async def test_root_field_error_explains_nesting_without_repairing_output():
    model = _QueueModel(_result(status="silent"))
    role = StructuredCharacterRoleFaculty(model=model, model_id="test")
    request = await _request(correction_ordinal=1,
        correction_failure_code="role_result_schema_invalid",
        correction_failure_detail=json.dumps([{"type":"extra_forbidden","loc":["source_refs"],"msg":"Extra inputs are not permitted"}]))
    await role.consider(request)
    correction = json.loads(model.calls[0][0][1]["content"])["correction"]
    placement = correction["field_placement"]
    assert "source_refs" not in placement["root_fields"]
    assert "source_refs" in placement["decision_fields"]
    assert placement["unexpected_root_fields"] == ["source_refs"]


@pytest.mark.asyncio
async def test_typed_proposal_correction_does_not_direct_fields_into_decision():
    model = _RequiredToolQueueModel(_world_stimulus_no_change_result())
    role = StructuredCharacterRoleFaculty(model=model, model_id='test')
    await role.experience(await _request(phase='experience', purpose='world_stimulus_appraisal',
        capability_manifest=_world_stimulus_manifest(), correction_ordinal=1,
        correction_failure_code='role_result_schema_invalid',
        correction_failure_detail=json.dumps([{'type':'extra_forbidden',
            'loc':['life_responses'], 'msg':'Extra inputs are not permitted'}])))
    packet = json.loads(model.calls[0][0][1]['content'])
    assert packet['wire_contract']['decision_shape'] is None
    correction = packet['correction']['field_placement']
    assert 'decision_fields' not in correction
    assert correction['placement_rules_ref'] == 'wire_contract.placement_rules'


@pytest.mark.parametrize('notice,completion,valid', [
    ('quiet',None,False),(None,'none',False),('quiet','none',True),(None,None,True),
])
def test_activity_notice_schema_matches_existing_pair_validator(notice, completion, valid):
    from companion_daemon.world_v2.character_interior.structured_role import _ActivityLifecyclePayload
    contract=StructuredRoleToolContracts().activity_lifecycle_choice(
        capability_payload=_manifest('opening:first',kind='activity_lifecycle_choice').payload,
        source_refs=('source:private_self',),recall_allowed=False)
    root=contract.provider_tools[0]['function']['parameters']['anyOf'][0]
    schema=root['properties']['decision']['properties']['payload']
    value={'decision':'no_op','noticed':notice,'user_channel_completion':completion}
    assert Draft202012Validator(schema).is_valid(value) is valid
    if valid:
        _ActivityLifecyclePayload.model_validate_json(json.dumps(value))
    else:
        with pytest.raises(ValueError):
            _ActivityLifecyclePayload.model_validate_json(json.dumps(value))


@pytest.mark.asyncio
@pytest.mark.parametrize("version", ["2", "3"])
async def test_state_choice_first_prompt_matches_its_actual_capability_and_preserves_old_scope(
    version,
):
    from companion_daemon.world_v2.character_interior.living_frame import (
        ACTIVITY_STATE_CHOICE_SCOPE,
        LIVING_CHOICE_SCOPE,
    )

    old = _manifest("opening:first", kind="activity_lifecycle_choice")
    payload = dict(old.payload)
    payload["contract"] = "character-interior-activity-lifecycle-capability." + version
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    manifest = old.model_copy(
        update={
            "payload_json": raw,
            "payload_hash": "sha256:" + hashlib.sha256(raw.encode()).hexdigest(),
        }
    )
    role = StructuredCharacterRoleFaculty(
        model=_RequiredToolQueueModel(),
        model_id="offline",
        character_disposition={"name": "fixture", "authority": "characterization_only"},
    )
    request = await _request(purpose="activity_lifecycle_choice", capability_manifest=manifest)
    messages = role._base_messages(request, contract=role._resolve_contract(request))
    material = json.loads(messages[1]["content"])
    assert material["living_choice_scope"] == (
        ACTIVITY_STATE_CHOICE_SCOPE if version == "3" else LIVING_CHOICE_SCOPE
    )
    if version == "3":
        assert len(ACTIVITY_STATE_CHOICE_SCOPE) < len(LIVING_CHOICE_SCOPE)
        assert "duration_seconds" not in material["living_choice_scope"]
        assert "noticed" in material["living_choice_scope"]


@pytest.mark.asyncio
@pytest.mark.parametrize('reference_wire', [False, True])
async def test_fresh_reference_contract_closes_attention_to_the_displayed_catalog(reference_wire):
    """A Plan/capability identifier must not pass the advertised attention grammar."""
    role = StructuredCharacterRoleFaculty(
        model=_RequiredToolQueueModel(), model_id='reference-test', reference_wire=reference_wire,
    )
    legacy = await _request(phase='experience', purpose='world_stimulus_appraisal',
                            capability_manifest=_world_stimulus_manifest())
    if reference_wire:
        opaque = 'source:' + 'b' * 480
        legacy = legacy.model_copy(update={'snapshot': legacy.snapshot.model_copy(
            update={'source_refs': (*legacy.snapshot.source_refs, opaque)})})
    original_legacy = role._prepare_request(legacy, contract=role._resolve_contract(legacy))
    request = legacy.model_copy(update={'source_reference_contract': 'pinned-role-sources.1'})
    messages, contract, bindings = role._prepare_request(request, contract=role._resolve_contract(request))
    assert (bindings is not None) == reference_wire
    body = json.loads(messages[1]['content'])
    offered = body['citeable_sources']['items']
    expected = {value for item in offered for value in (item['id'], item['ref'])}
    schema = contract.provider_tools[0]['function']['parameters']
    attention_fields = []
    def collect(node):
        if isinstance(node, dict):
            properties = node.get('properties', {})
            if 'attended_source_refs' in properties:
                attention_fields.append(properties['attended_source_refs'])
            for value in node.values():
                collect(value)
        elif isinstance(node, list):
            for value in node:
                collect(value)
    collect(schema)
    assert attention_fields
    for field in attention_fields:
        validator = Draft202012Validator(field)
        assert not validator.is_valid(['plan:not-an-offered-source'])
        assert not validator.is_valid(['capability:not-an-offered-source'])
        assert not validator.is_valid(['s9999'])
        assert validator.is_valid([])
        assert set(field['items']['enum']) == expected
        assert all(validator.is_valid([ref]) for ref in expected)
    # Pinning transport values does not select an action or invent an attention.
    assert role._prepare_request(legacy, contract=role._resolve_contract(legacy)) == original_legacy


@pytest.mark.asyncio
async def test_source_contract_preserves_pinned_plan_refs_and_separate_decision_authority():
    from companion_daemon.world_v2.pinned_source_ref import PinnedSourceCatalog

    legacy = await _request(purpose='life_development_choice', capability_manifest=_life_development_manifest())
    role = StructuredCharacterRoleFaculty(model=_RequiredToolQueueModel(), model_id='ref-authority')
    tool = role._tool_contract(legacy)
    catalog = PinnedSourceCatalog.from_refs(('source:private_self', 'source:attention-only', 'plan:actually-pinned'))
    fresh = tool.with_source_catalog(catalog, decision_refs={'source:private_self'})
    def fields(node, name):
        if isinstance(node, dict):
            if name in node.get('properties', {}):
                yield node['properties'][name]
            for value in node.values():
                yield from fields(value, name)
        elif isinstance(node, list):
            for value in node:
                yield from fields(value, name)
    for field in fields(fresh.provider_tools[0]['function']['parameters'], 'attended_source_refs'):
        validator = Draft202012Validator(field)
        assert validator.is_valid(['plan:actually-pinned'])
        assert validator.is_valid(['source:attention-only'])
        assert not validator.is_valid(['plan:unoffered'])
    # Attention eligibility does not become effect/decision source authority.
    for decision in fields(fresh.provider_tools[0]['function']['parameters'], 'decision'):
        for field in fields(decision, 'source_refs'):
            validator = Draft202012Validator(field)
            assert validator.is_valid(['source:private_self'])
            assert not validator.is_valid(['source:attention-only'])
            assert not validator.is_valid(['plan:actually-pinned'])
    empty = tool.with_source_catalog(PinnedSourceCatalog.from_refs(()), decision_refs=set())
    for field in fields(empty.provider_tools[0]['function']['parameters'], 'attended_source_refs'):
        Draft202012Validator.check_schema(field)
        assert Draft202012Validator(field).is_valid([])
        assert not Draft202012Validator(field).is_valid(['s0'])


@pytest.mark.asyncio
@pytest.mark.parametrize('contract', [None, 'pinned-role-sources.1'])
async def test_recall_checkpoint_pins_source_contract_without_changing_legacy_bytes(contract):
    from companion_daemon.world_v2.character_interior.core import (
        _InteriorTechnicalError, _TurnCacheEntry, _recall_turn_json, _restore_recall_turn,
    )
    from companion_daemon.world_v2.character_interior.ports import _InteriorRoleResult
    request = await _request()
    result = _InteriorRoleResult(status='recall_request', summary='想先查清这件事', recall_query='先前的安排')
    entry = _TurnCacheEntry(source_reference_contract=contract)
    raw = _recall_turn_json(stage='recall_choice_recorded', initial_result=result,
        initial_snapshot=request.snapshot, current_snapshot=request.snapshot, entry=entry)
    assert _restore_recall_turn(raw).source_reference_contract == contract
    assert ('source_reference_contract' in json.loads(raw)) == (contract is not None)
    payload = json.loads(raw)
    payload['source_reference_contract'] = 'unknown-policy'
    with pytest.raises(_InteriorTechnicalError, match='invalid_durable_turn_checkpoint'):
        _restore_recall_turn(json.dumps(payload))


@pytest.mark.asyncio
async def test_fresh_source_error_names_the_submitted_field_index_and_keeps_legacy_feedback():
    role = StructuredCharacterRoleFaculty(model=_RequiredToolQueueModel(), model_id='source-feedback', host_clerical_binding=False)
    legacy = await _request(phase='experience', purpose='world_stimulus_appraisal',
                            capability_manifest=_world_stimulus_manifest())
    raw = json.loads(_world_stimulus_no_change_result())
    raw['attended_source_refs'] = ['source:private_self', 'plan:unoffered']
    fresh = legacy.model_copy(update={'source_reference_contract': 'pinned-role-sources.1'})
    with pytest.raises(StructuredRoleResultError) as rejected:
        role._parse_and_validate(json.dumps(raw), request=fresh, contract=role._resolve_contract(fresh))
    detail = json.loads(rejected.value.detail)
    assert detail['code'] == 'attended_source_unpinned'
    assert detail['errors'][0]['path'] == '/attended_source_refs/1'
    assert detail['errors'][0]['value'] == 'plan:unoffered'
    assert detail['invalid_indices'] == [1]
    assert detail['catalog'] == 'citeable_sources.items'
    with pytest.raises(StructuredRoleResultError) as old_rejected:
        role._parse_and_validate(json.dumps(raw), request=legacy, contract=role._resolve_contract(legacy))
    assert old_rejected.value.code == 'attended_source_unpinned'
    assert old_rejected.value.detail.startswith('attended_source_refs 点名')


def test_ineligible_decision_source_feedback_keeps_original_short_token_position():
    from companion_daemon.world_v2.pinned_source_ref import (
        PinnedSourceCatalog, resolve_pinned_source_ref_list, unpinned_source_failure_detail,
    )
    # s1 was displayed for attention; it has no decision authority. The host
    # already decoded it before discovering that narrower permission boundary.
    eligible = PinnedSourceCatalog.for_resolution(('source:allowed',), tokens={'s0': 'source:allowed'})
    _, failures = resolve_pinned_source_ref_list(['source:attention-only'], eligible)
    detail = json.loads(unpinned_source_failure_detail(code='decision_source_unpinned',
        field='decision.source_refs', failures=failures, catalog=eligible,
        submitted_values=['s0', 's1', 's1']))
    assert detail['invalid_indices'] == [1, 2]
    assert [item['path'] for item in detail['errors']] == ['/decision/source_refs/1', '/decision/source_refs/2']
    assert all(item['value'] == 's1' for item in detail['errors'])


@pytest.mark.asyncio
async def test_host_drops_unoffered_attention_instead_of_rejecting_the_turn():
    role = StructuredCharacterRoleFaculty(model=_RequiredToolQueueModel(), model_id='host-clerical')
    request = await _request(phase='experience', purpose='world_stimulus_appraisal',
                             capability_manifest=_world_stimulus_manifest())
    raw = json.loads(_world_stimulus_no_change_result())
    raw['attended_source_refs'] = ['source:private_self', 'plan:unoffered', 'source:private_self']
    result, _hash = role._parse_and_validate(
        json.dumps(raw), request=request, contract=role._resolve_contract(request),
    )
    # Her status and summary are unchanged; only clerical noise is removed.
    assert result.status == json.loads(_world_stimulus_no_change_result())['status']
    assert result.summary == raw['summary']
    assert list(result.attended_source_refs) == ['source:private_self']


def test_host_clerical_binding_caps_attention_and_binds_host_owned_fields():
    from types import SimpleNamespace

    from companion_daemon.world_v2.character_interior.structured_role import (
        _bind_host_owned_source_lists,
    )

    offered = frozenset(f"source:{index}" for index in range(12))
    decoded = {"attended_source_refs": [f"source:{index}" for index in range(12)] + ["x:unknown"]}
    _bind_host_owned_source_lists(
        decoded,
        request=SimpleNamespace(purpose="world_stimulus_appraisal", capability_manifest=None),
        offered_attention=offered,
        max_attention=8,
    )
    assert decoded["attended_source_refs"] == [f"source:{index}" for index in range(8)]

    manifest = SimpleNamespace(source_refs=("event:a", "event:b"))
    memory = {"decision": {"source_refs": ["event:b"], "payload": {"keep": ["m1"]}}}
    _bind_host_owned_source_lists(
        memory,
        request=SimpleNamespace(purpose="memory_consolidation", capability_manifest=manifest),
        offered_attention=frozenset(),
        max_attention=8,
    )
    assert memory["decision"] == {"source_refs": ["event:a", "event:b"], "payload": {"keep": ["m1"]}}

    noticed = {"decision": {"payload": {"decision": "select", "selected_token": "t1", "noticed": "雨停了"}}}
    _bind_host_owned_source_lists(
        noticed,
        request=SimpleNamespace(purpose="activity_lifecycle_choice", capability_manifest=manifest),
        offered_attention=frozenset(),
        max_attention=8,
    )
    assert noticed["decision"]["payload"]["user_channel_completion"] == "none"
    assert noticed["decision"]["payload"]["noticed"] == "雨停了"
    assert noticed["decision"]["source_refs"] == ["event:a", "event:b"]

    quiet = {"decision": {"payload": {"decision": "no_op", "user_channel_completion": "none"}}}
    _bind_host_owned_source_lists(
        quiet,
        request=SimpleNamespace(purpose="activity_lifecycle_choice", capability_manifest=None),
        offered_attention=frozenset(),
        max_attention=8,
    )
    assert "user_channel_completion" not in quiet["decision"]["payload"]
    assert quiet["decision"]["payload"]["decision"] == "no_op"

    glm_echo = {
        "source_refs": ["event:a", "event:unoffered"],
        "decision": {
            "status": "decision",
            "type": "object",
            "proposal_extra": "ignored",
            "payload": {"decision": "no_op"},
        },
    }
    _bind_host_owned_source_lists(
        glm_echo,
        request=SimpleNamespace(purpose="activity_lifecycle_choice", capability_manifest=manifest),
        offered_attention=frozenset({"event:a"}),
        max_attention=8,
    )
    assert "source_refs" not in glm_echo
    assert glm_echo["attended_source_refs"] == ["event:a"]
    assert glm_echo["status"] == "decision"
    assert glm_echo["decision"] == {
        "source_refs": ["event:a", "event:b"],
        "payload": {"decision": "no_op"},
    }


@pytest.mark.asyncio
async def test_host_repairs_an_unescaped_inner_quote_instead_of_rejecting_the_turn():
    role = StructuredCharacterRoleFaculty(model=_RequiredToolQueueModel(), model_id='host-json')
    strict = StructuredCharacterRoleFaculty(
        model=_RequiredToolQueueModel(), model_id='host-json-strict', host_clerical_binding=False,
    )
    request = await _request(phase='experience', purpose='world_stimulus_appraisal',
                             capability_manifest=_world_stimulus_manifest())
    raw = json.loads(_world_stimulus_no_change_result())
    raw['summary'] = 'QUOTE_SLOT'
    text = json.dumps(raw, ensure_ascii=False).replace('"QUOTE_SLOT"', '"她说"算了"，就没再想"')
    with pytest.raises(StructuredRoleResultError) as rejected:
        strict._parse_and_validate(text, request=request, contract=strict._resolve_contract(request))
    assert rejected.value.code == 'role_result_not_json'
    result, _hash = role._parse_and_validate(
        text, request=request, contract=role._resolve_contract(request),
    )
    assert result.summary == '她说"算了"，就没再想'


@pytest.mark.asyncio
async def test_private_impression_selected_token_not_offered_includes_invalid_and_offered_detail() -> None:
    strict = StructuredCharacterRoleFaculty(
        model=_RequiredToolQueueModel(),
        model_id="pi-token-detail",
        host_clerical_binding=False,
    )
    manifest = _tokenized_private_impression_manifest()
    request = await _request(
        phase="experience",
        purpose="private_impression_reflection",
        capability_manifest=manifest,
    )
    raw = json.loads(_private_impression_result(status="transition"))
    raw["proposals"][0]["source_refs"] = ["s9"]
    with pytest.raises(StructuredRoleResultError) as rejected:
        strict._parse_and_validate(
            json.dumps(raw, ensure_ascii=False),
            request=request,
            contract=strict._resolve_contract(request),
        )
    assert rejected.value.code == "selected_token_not_offered"
    assert "s9" in rejected.value.detail
    assert "offered=" in rejected.value.detail


@pytest.mark.asyncio
async def test_external_attention_compiles_strict_tool_contract_for_required_tool_models() -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "selections": [
                        {
                            "candidate_ref": "candidate:1",
                            "exact_signal_revision_refs": ["signal-revision:1"],
                            "selected_channel_ref": "channel:public-feed",
                            "subjective_summary": "刷到一条公开动态，心里留了个印象。",
                            "epistemic_notes": "",
                            "attended_context_refs": [],
                            "privacy_class": "public",
                        }
                    ]
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(
        model=model,
        model_id="glm-5.3-flash",
    )
    manifest = _external_manifest(deployment_mode="live")
    request = await _request(
        purpose="external_perception_attention",
        capability_manifest=manifest,
    )

    result = await role.consider(request)

    assert result["decision"]["payload"]["selections"][0]["privacy_class"] == "public"
    assert len(model.tool_calls) == 1
    tools, tool_choice = model.tool_calls[0]
    assert tool_choice["type"] == "function"
    assert tool_choice["function"]["name"] == "character_role_external_perception_attention_v1"
    decision_schema = tools[0]["function"]["parameters"]["anyOf"][0]["properties"]["decision"]
    payload_schema = decision_schema["properties"]["payload"]
    assert "selection_count" not in payload_schema["properties"]
    selection_props = payload_schema["properties"]["selections"]["items"]["properties"]
    assert set(selection_props["candidate_ref"]["enum"]) == {"candidate:1", "candidate:2"}
    assert set(selection_props["exact_signal_revision_refs"]["items"]["enum"]) == {
        "signal-revision:1",
        "signal-revision:2",
    }
    assert set(selection_props["selected_channel_ref"]["enum"]) == {"channel:public-feed"}
    assert set(selection_props["privacy_class"]["enum"]) == {
        "public",
        "shareable",
        "personal",
        "private",
        "withhold",
    }
    user_envelope = json.loads(model.calls[0][0][-1]["content"])
    contract_view = user_envelope["purpose_contract"]
    assert "selection_count" not in contract_view["payload_schema"]
    assert contract_view["payload_rules"]["selection_count"] == "zero_or_many"


def test_world_stimulus_life_response_draft_coerces_null_tuples_and_lists() -> None:
    from companion_daemon.world_v2.character_interior.structured_role import (
        _WorldStimulusLifeResponseDraft,
    )

    with_nulls = _WorldStimulusLifeResponseDraft.model_validate(
        {
            "source_event_ref": "source:world-occurrence",
            "response_text": None,
            "appearance_attributes": None,
            "visible_physical_cues": None,
        }
    )
    assert with_nulls.response_text is None
    assert with_nulls.appearance_attributes == ()
    assert with_nulls.visible_physical_cues == ()

    with_cues = _WorldStimulusLifeResponseDraft.model_validate(
        {
            "source_event_ref": "source:world-occurrence",
            "response_text": "耳尖还有一点发烫。",
            "appearance_attributes": [{"aspect": "hair", "description": "头发微乱"}],
            "visible_physical_cues": [
                {
                    "cue_id": "flush",
                    "intensity": "light",
                    "visible_regions": ["face", "neck"],
                }
            ],
        }
    )
    assert len(with_cues.appearance_attributes) == 1
    assert with_cues.appearance_attributes[0].aspect == "hair"
    assert len(with_cues.visible_physical_cues) == 1
    assert with_cues.visible_physical_cues[0].visible_regions == ("face", "neck")


@pytest.mark.asyncio
async def test_host_clerical_binding_repairs_nested_stringified_json_and_strips_prose_aliases() -> None:
    from companion_daemon.world_v2.character_interior.structured_role import (
        _coerce_nested_stringified_dicts,
        _strip_prose_alias_tokens,
    )
    from companion_daemon.world_v2.reference_wire import expand_reference_values, prepare_reference_view

    # 1. Nested stringified dict with missing trailing '}' repairs only when allow_repair=True.
    truncated_proposal = (
        '{"proposal_type":"world_stimulus_appraisal_result",'
        '"decision":"no_change","brief_rationale":"安静看着。"'
    )
    wire = {"proposals": [truncated_proposal]}
    unrepaired = _coerce_nested_stringified_dicts(wire, allow_repair=False)
    assert isinstance(unrepaired["proposals"][0], str)
    repaired = _coerce_nested_stringified_dicts(wire, allow_repair=True)
    assert isinstance(repaired["proposals"][0], dict)
    assert repaired["proposals"][0]["decision"] == "no_change"

    # 2. Accidental @r: alias tokens are stripped in prose fields, while reference slots fail closed.
    source_refs = [f"source:item-{i}:{'a' * 64}" for i in range(20)]
    _, bindings = prepare_reference_view({"source_refs": source_refs})
    prefix = bindings["prefix"]
    bad_alias = prefix + "deadbeef"
    cleaned = _strip_prose_alias_tokens(
        {
            "summary": f"她心里想起了 {bad_alias} 的事情。",
            "attended_source_refs": [source_refs[0]],
        },
        reference_dictionary=bindings,
    )
    assert prefix not in cleaned["summary"]
    assert expand_reference_values(cleaned, bindings) == cleaned

    # Reference slot containing an unresolved alias still fails closed after prose cleaning.
    still_bad_ref = _strip_prose_alias_tokens(
        {
            "summary": "正常叙述。",
            "attended_source_refs": [bad_alias],
        },
        reference_dictionary=bindings,
    )
    with pytest.raises(ValueError, match="unresolved"):
        expand_reference_values(still_bad_ref, bindings)


@pytest.mark.asyncio
async def test_external_attention_normalizes_exact_signal_revisions_key() -> None:
    model = _RequiredToolQueueModel(
        _result(
            status="decision",
            decision={
                "source_refs": ["source:private_self"],
                "payload": {
                    "selections": [
                        {
                            "candidate_ref": "candidate:1",
                            "exact_signal_revisions": ["signal-revision:1"],
                            "selected_channel_ref": "channel:public-feed",
                            "subjective_summary": "刷到了一条感兴趣的消息。",
                            "epistemic_notes": "",
                            "attended_context_refs": [],
                            "privacy_class": "public",
                        }
                    ]
                },
            },
        )
    )
    role = StructuredCharacterRoleFaculty(
        model=model,
        model_id="deepseek-chat",
        host_clerical_binding=True,
    )
    manifest = _external_manifest(deployment_mode="live")
    request = await _request(
        purpose="external_perception_attention",
        capability_manifest=manifest,
    )

    result = await role.consider(request)
    selection = result["decision"]["payload"]["selections"][0]
    assert "exact_signal_revisions" not in selection
    assert selection["exact_signal_revision_refs"] == ["signal-revision:1"]


@pytest.mark.asyncio
async def test_proactive_instruction_and_life_choice_include_recall_and_micro_dilemma_affordances() -> None:
    model = _RequiredToolQueueModel(_result(status="decision", decision={"source_refs": ["source:private_self"], "payload": {"timing_choice": "silent", "cadence": "conversational", "beats": [], "stance": "private", "brief_rationale": "r", "impulse_summary": "s", "confidence": 5000, "world_claims": []}}))
    role = StructuredCharacterRoleFaculty(
        model=model,
        model_id="deepseek-chat",
        host_clerical_binding=True,
        character_disposition={"identity": "zhizhi"},
    )
    proactive_req = await _request(
        purpose="proactive_contact",
        capability_manifest=_proactive_manifest(),
    )
    proactive_messages, _proactive_tool, _proactive_bindings = role._prepare_request(
        proactive_req,
        contract=role._resolve_contract(proactive_req),
    )
    payload_proactive = json.loads(proactive_messages[1]["content"])
    assert "[CQ:recall,id=" in str(payload_proactive.get("purpose_instruction", ""))

    life_req = await _request(
        purpose="life_development_choice",
        capability_manifest=_life_development_manifest(),
    )
    life_messages, _life_tool, _life_bindings = role._prepare_request(
        life_req,
        contract=role._resolve_contract(life_req),
    )
    payload_life = json.loads(life_messages[1]["content"])
    assert "还没完全想通的生活小纠结" in str(payload_life.get("living_choice_scope", ""))
