"""Source Closure Evidence & Claim Support Review (`character_interior/inbound_source_closure.py`).

Extracted from `inbound_wire.py` to isolate typed recent-dialogue proof,
source-closure evidence compilation, and contextual claim support review.
"""

from __future__ import annotations
import asyncio
from collections.abc import Awaitable
from collections import OrderedDict
from contextlib import AbstractContextManager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass
import hashlib
import json
import logging
from threading import Lock
from typing import Any, Callable, Literal, NamedTuple, NoReturn, Protocol
from pydantic import Field, ValidationError
from companion_daemon.llm import (
    complete_with_timeout,
    model_call_scope,
    model_provider_request_identity_scope,
    model_request_emission_scope,
    model_turn_scope,
    provider_invocation_request_hash,
)
from ..qq_face_render_catalog import (
    INBOUND_SURFACE_PROMPT_CLAUSE,
    INBOUND_SURFACE_PROMPT_CLAUSE_ZH,
)
from ..biographical_claim_authority import (
    biographical_coordinate_authorities,
)
from ..companion_identity import (
    CompanionIdentityFrame,
    companion_identity_source_material,
    companion_identity_source_refs,
)
from ..present_prompt import (
    attach_hitchhiked_relationship_residue,
    compile_slim_consider_payload,
    identity_prose,
    normalize_text_beats,
    order_user_present_payload,
    present_hard_boundary_prompt,
)
from ..private_turn_state import validate_authored_impression_retention
from ..deliberation import (
    AuthoredCandidateInvocationAudit,
    ModelInput,
    ModelOutput,
    ModelUsageProvenance,
    PhysicalProviderInvocationAudit,
    ProviderSubcallAudit,
    ValidationTechnicalFailure,
    begin_validation_reselection_recovery,
    claim_secondary_provider_slot,
    expression_episode_provider_slots_active,
    fit_pre_provider_wait_timeout,
    fit_secondary_call_timeout,
    mark_first_role_provider_completion,
    mark_first_role_provider_entry,
    mark_interactive_turn_milestone,
    run_validation_review,
)
from ..expression_draft import (
    ExpressionDraft,
    ExpressionDraftCapabilities,
    PrivateTurnStateValidationError,
    SourceRefAliasTable,
    TEXT_ONLY_EXPRESSION_CAPABILITIES,
    build_source_ref_alias_table,
    current_counterpart_report_source_refs,
    expand_expression_source_ref_aliases,
    expression_hard_boundary_manifest,
    is_world_claim_violation,
    materialize_expression_draft,
    normalize_expression_draft_wire,
    required_authored_expression_fields,
    single_report_epistemic_scope_boundary,
    validate_expression_private_turn_state,
    world_source_scope_boundary,
)
from ..expression_episode import validate_provisional_proposal
from ..isolated_source_closure_trace import (
    SourceClosureTraceStage,
    emit_source_closure_candidate_materialization_failure_trace,
    emit_source_closure_trace,
    emit_source_closure_wire_failure_trace,
)
from ..json_wire_repair import loads_one_json_object
from ..model_facing_context import (
    compact_model_facing_context,
    compact_recovery_model_facing_context,
)
from ..model_completion import ChatCompletionModel
from .inbound_appraisal_wire import (
    _AFFECT_DIMENSIONS,
    canonicalize_appraisal_draft_wire,
)
from .inbound_tool_contract import (
    _deepseek_strict_union_padding_is_empty,
    _expand_compact_gate_payload,
    normalize_compact_gate_transport,
)
from ..visible_source_closure_protocol import (
    compact_source_reference_table,
)
from ..validation_failure_codes import sanitize_validation_technical_failure_code
from ..production_reliability_metrics import (
    record_compact_inbound_branch,
)
from ..proposal_envelope import (
    CanonicalTypedPayload,
    MinimalProposal,
    ProposalActionIntent,
    ProposalEvidenceRef,
    TypedChange,
)
from ..schema_core import FrozenModel
from ..recent_dialogue import RecentDialogueItem
from ..source_closure_verdict import (
    SourceClosureFailureDimension as _SourceClosureFailureDimension,
    SourceClosureFailureCategory as _SourceClosureFailureCategory,
    SourceClosureVisibleFinding,
    adjudicate_visible_source_findings,
)
from ..source_closure_lane import SourceClosureReselectionLane
from ..recall_index import RecallCursor
from ..recall_runtime import (
    CharacterRecallRequest,
    PREFETCH_FIRST_PASS_JOIN_SECONDS,
    PresentedPrefetchTrace,
    RecallCoordinator,
    TrustedRecallTrace,
    append_presented_prefetch,
    augment_model_content_with_recall,
    mark_recall_budget_consumed,
    model_content_allows_recall,
    perform_character_recall_with_prefetch,
    recall_followup_evidence_json,
    verify_trusted_recall_trace,
)
SOURCE_REVIEW_CALL_TIMEOUT_SECONDS = 22.0
logger = logging.getLogger(__name__)
_REJECTED_ROLE_RAW_EXCERPT_CHARS = 800
from .inbound_stream_wire import _parse_json_object

_SourceClosureReselectionFailureStage = Literal["candidate_inventory_incomplete",]
_SEMANTIC_REVIEW_TIMEOUT_SECONDS = 3.5
_SOURCE_CLOSURE_REVIEW_TIMEOUT_SECONDS = SOURCE_REVIEW_CALL_TIMEOUT_SECONDS
_MISSING_SOURCE_CLOSURE_REASON = "non_authoritative_diagnostic_omitted"
_WORLD_CLAIM_REPAIR_TIMEOUT_SECONDS = 8.0
_MAX_RECOVERY_CONTEXTS = 64
_OPTIONAL_INVENTORY_CANCEL_GRACE_SECONDS = 0.1
_VISIBLE_PINNED_CONTEXT_AUTHORITIES: tuple[tuple[str, str], ...] = (
    (
        "relationship_slice",
        "current_relationship_projection_exact_value_only",
    ),
    (
        "interaction_acts",
        "typed_interaction_act_projection_exact_value_only",
    ),
)

_UnclosedCandidateSemanticRole = Literal[
    "source_bearing_private_episode",
    "embedded_external_proposition",
    "standalone_external_proposition",
]
class _UnclosedSemanticRoleCount(FrozenModel):
    semantic_role: _UnclosedCandidateSemanticRole
    count: int = Field(ge=1, le=32)
_UNCLOSED_SEMANTIC_ROLE_ORDER: tuple[_UnclosedCandidateSemanticRole, ...] = (
    "source_bearing_private_episode",
    "embedded_external_proposition",
    "standalone_external_proposition",
)
class _ContextualClaimSupportReview(FrozenModel):
    decision: Literal["supported", "unsupported"]
    unsupported_claim_indexes: tuple[int, ...] = Field(default=(), max_length=8)
    visible_text_failures: tuple[_SourceClosureFailureCategory, ...] = Field(
        default=(),
        max_length=4,
    )
    private_turn_state_failures: tuple[_SourceClosureFailureCategory, ...] = Field(
        default=(),
        max_length=4,
    )
    visible_findings: tuple[SourceClosureVisibleFinding, ...] = Field(
        default=(),
        max_length=16,
    )
    discourse_resolved_visible_finding_indexes: tuple[int, ...] = Field(
        default=(),
        max_length=16,
    )
    semantic_failure_dimensions: tuple[_SourceClosureFailureDimension, ...] = Field(
        default=(),
        max_length=7,
    )
    unclosed_semantic_role_counts: tuple[_UnclosedSemanticRoleCount, ...] = Field(
        default=(),
        max_length=3,
    )
    brief_reason: str = Field(min_length=1, max_length=240)
    @property
    def unsupported_boundaries(
        self,
    ) -> tuple[Literal["visible_text"], ...]:
        boundaries: list[Literal["visible_text"]] = []
        if self.visible_text_failures:
            boundaries.append("visible_text")
        return tuple(boundaries)
class _SourceClosureReviewWire(FrozenModel):
    ci: tuple[int, ...] = Field(max_length=8)
    v: tuple[_SourceClosureFailureCategory, ...] = Field(max_length=4)
    p: tuple[_SourceClosureFailureCategory, ...] = Field(max_length=4)
    visible_findings: tuple[SourceClosureVisibleFinding, ...] = Field(
        default=(),
        max_length=16,
    )
    r: str = Field(
        default=_MISSING_SOURCE_CLOSURE_REASON,
        min_length=1,
        max_length=240,
    )
class _AuthoredExpressionDraftShapeError(ValueError):
    code = "authored_draft_missing_explicit_fields"
    def __init__(self, fields: tuple[str, ...]) -> None:
        self.fields = fields
        super().__init__("authored ExpressionDraft is missing explicit fields: " + ",".join(fields))
def is_authored_expression_draft_shape_violation(error: object) -> bool:
    return isinstance(error, _AuthoredExpressionDraftShapeError)
class SourceClosureReviewResult(NamedTuple):
    review: _ContextualClaimSupportReview | None
    usage: ModelUsageProvenance | None
    report_relative_adjudication_used: bool = False
    visible_authority_exhaustive: bool = False
    visible_authority_terminal_rejection: bool = False
class _SourceClosureReviewMaterial(NamedTuple):
    draft: ExpressionDraft
    visible_text: str
    source_evidence: dict[str, object] | None
    typed_recent_dialogue_proof: tuple["_TypedRecentDialogueProof", ...]
class _TypedRecentDialogueProof(FrozenModel):
    dialogue_ref: str = Field(min_length=1)
    speaker: Literal["counterpart", "companion"]
    speaker_ref: str = Field(min_length=1)
    text: str = Field(min_length=1, max_length=4_096)
    occurred_at: str = Field(min_length=1)
    delivery_state: Literal["observed", "delivered"]
    sequence: int = Field(ge=1)
    epistemic_status: Literal[
        "counterpart_report_record_only",
        "companion_delivered_expression_record_only",
    ]
def _context_item_source_refs(item: dict[str, object]) -> frozenset[str]:
    refs = {
        value
        for field in ("item_ref", "source_ref", "source_hash", "value_hash")
        for value in (item.get(field),)
        if isinstance(value, str) and value
    }
    attention_refs = item.get("attention_source_refs")
    if isinstance(attention_refs, list):
        refs.update(value for value in attention_refs if isinstance(value, str) and value)
    value = item.get("value")
    if isinstance(value, dict):
        nested_refs = value.get("source_refs")
        if isinstance(nested_refs, list):
            refs.update(nested for nested in nested_refs if isinstance(nested, str) and nested)
    bindings = item.get("source_bindings")
    if isinstance(bindings, list):
        refs.update(
            binding["ref"]
            for binding in bindings
            if isinstance(binding, dict) and isinstance(binding.get("ref"), str) and binding["ref"]
        )
    return frozenset(refs)
def _typed_recent_dialogue_proof(
    *,
    request: ModelInput,
    visible_context_json: str,
) -> tuple[_TypedRecentDialogueProof, ...]:
    trigger = request.trigger_message
    if trigger is None:
        return ()
    try:
        context = json.loads(visible_context_json)
    except (TypeError, json.JSONDecodeError):
        return ()
    if not isinstance(context, dict):
        return ()
    companion_actor_ref = context.get("actor_ref")
    if not isinstance(companion_actor_ref, str) or not companion_actor_ref:
        return ()
    slices = context.get("slices")
    recent_dialogue = slices.get("recent_dialogue") if isinstance(slices, dict) else None
    if not isinstance(recent_dialogue, dict) or recent_dialogue.get("availability") != "available":
        return ()
    raw_items = recent_dialogue.get("items")
    if not isinstance(raw_items, list):
        return ()
    current_report_refs = current_counterpart_report_source_refs(
        context=context,
        request=request,
    )
    proofs: list[_TypedRecentDialogueProof] = []
    seen_dialogue_refs: set[str] = set()
    for raw_item in raw_items:
        if not isinstance(raw_item, dict):
            continue
        value = raw_item.get("value")
        if not isinstance(value, dict):
            continue
        try:
            dialogue = RecentDialogueItem.model_validate_json(
                json.dumps(value, ensure_ascii=False, separators=(",", ":")),
                strict=True,
            )
        except ValueError:
            continue
        item_refs = _context_item_source_refs(raw_item)
        if (
            dialogue.dialogue_id not in item_refs
            or dialogue.dialogue_id in current_report_refs
            or dialogue.dialogue_id in seen_dialogue_refs
        ):
            continue
        if dialogue.speaker == "counterpart":
            if dialogue.speaker_ref != trigger.actor or dialogue.delivery_state != "observed":
                continue
            epistemic_status = "counterpart_report_record_only"
        else:
            if (
                dialogue.speaker_ref != companion_actor_ref
                or dialogue.delivery_state != "delivered"
            ):
                continue
            epistemic_status = "companion_delivered_expression_record_only"
        proofs.append(
            _TypedRecentDialogueProof(
                dialogue_ref=dialogue.dialogue_id,
                speaker=dialogue.speaker,
                speaker_ref=dialogue.speaker_ref,
                text=dialogue.text,
                occurred_at=dialogue.occurred_at.isoformat(),
                delivery_state=dialogue.delivery_state,
                sequence=dialogue.sequence,
                epistemic_status=epistemic_status,
            )
        )
        seen_dialogue_refs.add(dialogue.dialogue_id)
    return tuple(
        sorted(
            proofs,
            key=lambda proof: (
                proof.sequence,
                proof.occurred_at,
                proof.dialogue_ref,
            ),
        )[-16:]
    )
def _source_closure_lane_authority(lane: str) -> str | None:
    if lane == "pinned_time":
        return "private_attention_exact_time_only_not_world_claim"
    if lane == "advisories":
        return "non_authoritative_advisory_not_external_fact"
    return None
def _source_closure_item_authority(
    lane: str,
    item: dict[str, object],
    *,
    companion_actor_ref: str | None,
    counterpart_actor_ref: str | None,
) -> str | None:
    lane_authority = _source_closure_lane_authority(lane)
    if lane_authority is not None:
        return lane_authority
    value = item.get("value")
    if isinstance(value, dict) and value.get("context_kind") == "biographical_context":
        return (
            "attention_only_biographical_context_not_world_claim_authority;"
            "use_exact_biographical_coordinate_authority"
        )
    if isinstance(value, dict) and value.get("authority") == "dialogue_record":
        epistemic_scope = value.get("epistemic_scope")
        if epistemic_scope in {
            "counterpart_report_only",
            "companion_expression_record",
        }:
            return str(epistemic_scope)
    if lane == "recent_dialogue" and isinstance(value, dict):
        speaker = value.get("speaker")
        speaker_ref = value.get("speaker_ref")
        if speaker == "counterpart":
            if isinstance(speaker_ref, str) and (
                speaker_ref == companion_actor_ref
                or (counterpart_actor_ref is not None and speaker_ref != counterpart_actor_ref)
            ):
                return None
            return "counterpart_report_only"
        if speaker == "companion":
            if (
                isinstance(speaker_ref, str)
                and companion_actor_ref is not None
                and speaker_ref != companion_actor_ref
            ):
                return None
            return "companion_expression_record"
    return None
def _identity_source_material(
    identity: CompanionIdentityFrame,
    *,
    scope: str,
) -> dict[str, object]:
    if scope == "stable_identity":
        material = dict(companion_identity_source_material(identity, scope="stable_identity"))
        if identity.autobiographical_timeline:
            material["autobiographical_timeline"] = identity.autobiographical_timeline
        return material
    if scope == "shared_history":
        return companion_identity_source_material(identity, scope="shared_history")
    raise ValueError(f"unsupported identity source scope: {scope}")
def _source_closure_evidence(
    *,
    request: ModelInput,
    draft: ExpressionDraft,
    visible_context_json: str,
    identity_frame: CompanionIdentityFrame | None,
    include_visible_authorities: bool = False,
) -> dict[str, object]:
    try:
        context = json.loads(visible_context_json)
    except (TypeError, json.JSONDecodeError) as exc:
        raise ValueError("source-closure evidence requires visible Context JSON") from exc
    if not isinstance(context, dict):
        raise ValueError("source-closure evidence requires a visible Context object")
    required_refs = {source_ref for claim in draft.world_claims for source_ref in claim.source_refs}
    unresolved = set(required_refs)
    entries: list[dict[str, object]] = []
    trigger = request.trigger_message
    raw_companion_actor_ref = context.get("actor_ref")
    companion_actor_ref = (
        raw_companion_actor_ref if isinstance(raw_companion_actor_ref, str) else None
    )
    counterpart_actor_ref = trigger.actor if trigger is not None else None
    if trigger is not None:
        trigger_refs = current_counterpart_report_source_refs(
            context=context,
            request=request,
        )
        message_set: list[dict[str, object]] = []
        slices = context.get("slices")
        recent_dialogue = slices.get("recent_dialogue") if isinstance(slices, dict) else None
        raw_items = recent_dialogue.get("items") if isinstance(recent_dialogue, dict) else None
        if isinstance(raw_items, list):
            for raw_item in raw_items:
                if not isinstance(raw_item, dict):
                    continue
                value = raw_item.get("value")
                if not isinstance(value, dict):
                    continue
                dialogue_ref = value.get("dialogue_id")
                if (
                    not isinstance(dialogue_ref, str)
                    or dialogue_ref not in trigger_refs
                    or value.get("speaker") not in {"counterpart", "user"}
                    or value.get("speaker_ref") not in {None, trigger.actor}
                    or value.get("delivery_state") != "observed"
                ):
                    continue
                reasons = value.get("continuity_reasons")
                if not (
                    dialogue_ref == f"dialogue:observation:{trigger.observation_ref}"
                    or isinstance(reasons, list)
                    and "pending_interaction" in reasons
                ):
                    continue
                message_set.append(
                    {
                        "dialogue_ref": dialogue_ref,
                        "text": value.get("text"),
                        "occurred_at": value.get("occurred_at"),
                        "sequence": value.get("sequence"),
                        "continuity_reasons": reasons if isinstance(reasons, list) else [],
                    }
                )
        message_set.sort(
            key=lambda item: (int(item.get("sequence") or 0), str(item["dialogue_ref"]))
        )
        entries.append(
            {
                "kind": "current_counterpart_report",
                "packet_contract": "current-counterpart-report-packet.1",
                "authority": "report_only_not_external_truth",
                "epistemic_status": (
                    "counterpart_report_only_not_objective_truth_or_companion_experience"
                ),
                "permits_natural_visible_uptake_without_world_claim": True,
                "natural_uptake_does_not_need_attribution_phrase": True,
                "does_not_authorize": [
                    "added_or_changed_subject_time_occurrence_or_status",
                    "added_detail_or_motive",
                    "objective_world_fact",
                    "companion_experience",
                    "durable_world_mutation",
                ],
                "source_refs": sorted(trigger_refs),
                "message": trigger.model_dump(mode="json"),
                "messages": message_set,
            }
        )
        unresolved.difference_update(trigger_refs)
    if identity_frame is not None:
        for scope, source_ref in companion_identity_source_refs(identity_frame).items():
            if source_ref not in unresolved:
                continue
            entries.append(
                {
                    "kind": "identity_source",
                    "scope": scope,
                    "source_refs": [source_ref],
                    "material": _identity_source_material(
                        identity_frame,
                        scope=scope,
                    ),
                }
            )
            unresolved.remove(source_ref)
    coordinate_authorities = {
        item.source_ref: item for item in biographical_coordinate_authorities(context)
    }
    for source_ref in tuple(sorted(unresolved)):
        coordinate = coordinate_authorities.get(source_ref)
        if coordinate is None:
            continue
        entries.append(
            {
                "kind": "biographical_coordinate",
                "authority": ("exact_coordinate_only_not_unlisted_activity_or_occurrence_history"),
                "source_refs": [source_ref],
                "material": coordinate.evidence_material(),
            }
        )
        unresolved.remove(source_ref)
    slices = context.get("slices")
    if isinstance(slices, dict):
        for lane, raw_slice in slices.items():
            if (
                not unresolved
                or not isinstance(lane, str)
                or not isinstance(raw_slice, dict)
                or raw_slice.get("availability") != "available"
            ):
                continue
            raw_slice_refs = raw_slice.get("source_refs")
            explicit_slice_refs = (
                frozenset(
                    source_ref
                    for source_ref in raw_slice_refs
                    if isinstance(source_ref, str) and source_ref
                )
                if isinstance(raw_slice_refs, list)
                else frozenset()
            )
            raw_items = raw_slice.get("items")
            context_items = (
                [item for item in raw_items if isinstance(item, dict)]
                if isinstance(raw_items, list)
                else []
            )
            item_refs = tuple((item, _context_item_source_refs(item)) for item in context_items)
            if lane != "recent_dialogue" and unresolved & explicit_slice_refs:
                all_visible_refs = set(explicit_slice_refs)
                for _, refs in item_refs:
                    all_visible_refs.update(refs)
                lane_authority = _source_closure_lane_authority(lane)
                entries.append(
                    {
                        "kind": "pinned_context_slice",
                        "lane": lane,
                        "source_refs": sorted(all_visible_refs),
                        "slice": raw_slice,
                        **({"authority": lane_authority} if lane_authority is not None else {}),
                    }
                )
                unresolved.difference_update(all_visible_refs)
                continue
            for item, refs in item_refs:
                if not unresolved & refs:
                    continue
                lane_authority = _source_closure_item_authority(
                    lane,
                    item,
                    companion_actor_ref=companion_actor_ref,
                    counterpart_actor_ref=counterpart_actor_ref,
                )
                entries.append(
                    {
                        "kind": "pinned_context_item",
                        "lane": lane,
                        "source_refs": sorted(refs),
                        "item": item,
                        **({"authority": lane_authority} if lane_authority is not None else {}),
                    }
                )
                unresolved.difference_update(refs)
    for evidence in request.trigger_evidence:
        if evidence.ref_id not in unresolved:
            continue
        entries.append(
            {
                "kind": "trigger_evidence",
                "authority": "reference_metadata_only",
                "source_refs": [evidence.ref_id],
                "material": evidence.model_dump(mode="json"),
            }
        )
        unresolved.remove(evidence.ref_id)
    if unresolved:
        raise ValueError(
            "source-closure evidence could not resolve referenced source refs: "
            + ",".join(sorted(unresolved))
        )
    if include_visible_authorities:
        represented_refs = {
            source_ref
            for entry in entries
            for source_ref in entry.get("source_refs", ())
            if isinstance(source_ref, str) and source_ref
        }
        if identity_frame is not None:
            for scope, source_ref in companion_identity_source_refs(identity_frame).items():
                if source_ref in represented_refs:
                    continue
                entries.append(
                    {
                        "kind": "identity_source",
                        "scope": scope,
                        "source_refs": [source_ref],
                        "material": _identity_source_material(
                            identity_frame,
                            scope=scope,
                        ),
                    }
                )
                represented_refs.add(source_ref)
        if isinstance(slices, dict):
            for lane, authority in _VISIBLE_PINNED_CONTEXT_AUTHORITIES:
                raw_slice = slices.get(lane)
                raw_items = (
                    raw_slice.get("items")
                    if isinstance(raw_slice, dict) and raw_slice.get("availability") == "available"
                    else None
                )
                if not isinstance(raw_items, list):
                    continue
                for item in raw_items:
                    if not isinstance(item, dict):
                        continue
                    refs = _context_item_source_refs(item)
                    if not refs or refs.issubset(represented_refs):
                        continue
                    entries.append(
                        {
                            "kind": "pinned_context_item",
                            "lane": lane,
                            "authority": authority,
                            "source_refs": sorted(refs),
                            "item": item,
                        }
                    )
                    represented_refs.update(refs)
    subjects: dict[str, object] = {}
    actor_ref = context.get("actor_ref")
    if isinstance(actor_ref, str):
        subjects["companion_actor_ref"] = actor_ref
    if trigger is not None:
        subjects["counterpart_actor_ref"] = trigger.actor
    if identity_frame is not None:
        subjects.update(
            {
                "companion_name": identity_frame.companion_name,
                "companion_aliases": identity_frame.companion_aliases,
                "counterpart_name": identity_frame.counterpart_name,
            }
        )
    result: dict[str, object] = {
        "contract": "source-closure-evidence.3",
        "subjects": subjects,
        "required_source_refs": sorted(required_refs),
        "entries": entries,
    }
    logical_time = context.get("logical_time")
    if isinstance(logical_time, str):
        result["logical_time"] = logical_time
    return result
def _parse_contextual_claim_support_review(
    raw: str,
    *,
    require_visible_findings: bool = False,
) -> _ContextualClaimSupportReview:
    value = _parse_json_object(raw)
    if any(field not in value for field in ("ci", "v", "p")):
        raise ValueError("source-closure review requires ci, v, and p")
    if set(value) - {"ci", "v", "p", "visible_findings", "r"}:
        raise ValueError("source-closure review contains unknown fields")
    if value.get("r") is None:
        value = {**value, "r": _MISSING_SOURCE_CLOSURE_REASON}
    reason = value.get("r")
    if isinstance(reason, str) and len(reason) > 240:
        value = {**value, "r": reason[:240]}
    wire = _SourceClosureReviewWire.model_validate_json(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")),
        strict=True,
    )
    if len(wire.ci) != len(set(wire.ci)):
        raise ValueError("source-closure review returned duplicate claim indexes")
    if len(wire.v) != len(set(wire.v)):
        raise ValueError("source-closure review returned duplicate visible-text failures")
    if len(wire.p) != len(set(wire.p)):
        raise ValueError("source-closure review returned duplicate private-state failures")
    visible_failures = tuple(dict.fromkeys((*wire.v, *wire.p)))
    if require_visible_findings:
        accused_categories = frozenset(visible_failures)
        finding_categories = frozenset(finding.category for finding in wire.visible_findings)
        missing_categories = accused_categories - finding_categories
        extra_categories = finding_categories - accused_categories
        if missing_categories:
            raise ValueError(
                "source-closure visible failure lacks required visible_findings: "
                + ",".join(sorted(missing_categories))
            )
        if extra_categories:
            raise ValueError(
                "source-closure visible_findings name unaccused categories: "
                + ",".join(sorted(extra_categories))
            )
    rejected = bool(wire.ci or visible_failures)
    return _ContextualClaimSupportReview(
        decision="unsupported" if rejected else "supported",
        unsupported_claim_indexes=wire.ci,
        visible_text_failures=visible_failures,
        private_turn_state_failures=(),
        visible_findings=wire.visible_findings,
        brief_reason=wire.r,
    )
def _prepare_source_closure_review_material(
    *,
    request: ModelInput,
    raw: str,
    identity_frame: CompanionIdentityFrame | None,
    model_visible_context_json: str | None,
    source_ref_aliases: SourceRefAliasTable | None,
    include_visible_authorities: bool = False,
    effect_bearing_only: bool = False,
) -> _SourceClosureReviewMaterial:
    value = _parse_json_object(raw)
    wrapped = value.get("expression_draft")
    if set(value) == {"expression_draft"} and isinstance(wrapped, dict):
        value = wrapped
    if effect_bearing_only:
        value = {key: item for key, item in value.items() if key != "private_turn_state"}
    identity_source_refs = (
        frozenset(companion_identity_source_refs(identity_frame).values())
        if identity_frame is not None
        else frozenset()
    )
    visible_context_json = (
        compact_model_facing_context(request.model_content_json)
        if model_visible_context_json is None
        else model_visible_context_json
    )
    aliases = source_ref_aliases or build_source_ref_alias_table(
        request=request,
        stable_identity_source_refs=identity_source_refs,
        model_visible_context_json=visible_context_json,
    )
    value = expand_expression_source_ref_aliases(value, aliases=aliases)
    value = normalize_expression_draft_wire(value)
    draft = ExpressionDraft.model_validate_json(
        json.dumps(value, ensure_ascii=False, separators=(",", ":")),
        strict=True,
    )
    visible_text = "\n".join(beat.text for beat in draft.beats if beat.text is not None)
    if not visible_text and not draft.world_claims:
        return _SourceClosureReviewMaterial(
            draft=draft,
            visible_text=visible_text,
            source_evidence=None,
            typed_recent_dialogue_proof=(),
        )
    try:
        source_evidence = _source_closure_evidence(
            request=request,
            draft=draft,
            visible_context_json=visible_context_json,
            identity_frame=identity_frame,
            include_visible_authorities=include_visible_authorities,
        )
        typed_recent_dialogue_proof = _typed_recent_dialogue_proof(
            request=request,
            visible_context_json=visible_context_json,
        )
    except (TypeError, ValueError) as exc:
        raise ValidationTechnicalFailure("source_review_exception") from exc
    return _SourceClosureReviewMaterial(
        draft=draft,
        visible_text=visible_text,
        source_evidence=source_evidence,
        typed_recent_dialogue_proof=typed_recent_dialogue_proof,
    )
def _known_capsule_source_refs(source_evidence: dict[str, object]) -> frozenset[str]:
    rows = compact_source_reference_table(source_evidence)
    entries = source_evidence.get("entries", ())
    attention_only = {
        str(ref)
        for entry in entries
        if isinstance(entry, dict)
        and isinstance(entry.get("authority"), str)
        and (
            entry["authority"].startswith("private_attention_")
            or entry["authority"].startswith("attention_only_")
            or entry["authority"].startswith("non_authoritative_advisory")
        )
        for ref in entry.get("source_refs", ())
        if isinstance(ref, str)
    }
    known = {
        str(row["source_ref"])
        for row in rows
        if isinstance(row, dict)
        and row.get("source_ref")
        and str(row["source_ref"]) not in attention_only
    }
    required = source_evidence.get("required_source_refs", ())
    if isinstance(required, (list, tuple)):
        known.update(
            ref
            for ref in required
            if isinstance(ref, str) and ref and ref not in attention_only
        )
    return frozenset(known)
async def _deterministic_declared_claim_review(
    *,
    request: ModelInput,
    raw: str,
    identity_frame: CompanionIdentityFrame | None,
    model_visible_context_json: str | None = None,
    source_ref_aliases: SourceRefAliasTable | None = None,
    effect_bearing_only: bool = False,
) -> SourceClosureReviewResult:
    material = _prepare_source_closure_review_material(
        request=request,
        raw=raw,
        identity_frame=identity_frame,
        model_visible_context_json=model_visible_context_json,
        source_ref_aliases=source_ref_aliases,
        effect_bearing_only=effect_bearing_only,
    )
    if material.source_evidence is None:
        return SourceClosureReviewResult(review=None, usage=None)
    known = _known_capsule_source_refs(material.source_evidence)
    unsupported = tuple(
        index
        for index, claim in enumerate(material.draft.world_claims)
        if claim.source_refs and not set(claim.source_refs) <= known
    )
    if not unsupported:
        return SourceClosureReviewResult(review=None, usage=None)
    return SourceClosureReviewResult(
        review=_ContextualClaimSupportReview(
            decision="unsupported",
            unsupported_claim_indexes=unsupported,
            brief_reason="declared world claims cite sources absent from known capsule refs",
        ),
        usage=None,
    )
async def review_expression_source_closure(
    *,
    reviewer: ChatCompletionModel,
    report_relative_reviewer: ChatCompletionModel | None = None,
    request: ModelInput,
    raw: str,
    identity_frame: CompanionIdentityFrame | None,
    model_visible_context_json: str | None = None,
    source_ref_aliases: SourceRefAliasTable | None = None,
    allow_report_relative_adjudication: bool = True,
    declared_claims_only: bool = False,
    effect_bearing_only: bool = False,
    candidate_inventory_decomposition: (_CandidateExternalPropositionInventory | None) = None,
) -> SourceClosureReviewResult:
    del (
        reviewer,
        report_relative_reviewer,
        allow_report_relative_adjudication,
        declared_claims_only,
        candidate_inventory_decomposition,
    )
    return await _deterministic_declared_claim_review(
        request=request,
        raw=raw,
        identity_frame=identity_frame,
        model_visible_context_json=model_visible_context_json,
        source_ref_aliases=source_ref_aliases,
        effect_bearing_only=effect_bearing_only,
    )
async def review_expression_with_candidate_external_coverage(
    *,
    reviewer: ChatCompletionModel,
    inventory_model: ChatCompletionModel | None,
    report_relative_reviewer: ChatCompletionModel | None = None,
    request: ModelInput,
    raw: str,
    identity_frame: CompanionIdentityFrame | None,
    model_visible_context_json: str | None = None,
    source_ref_aliases: SourceRefAliasTable | None = None,
    allow_report_relative_adjudication: bool = True,
    effect_bearing_only: bool = False,
    review_claim_free_candidates: bool = False,
) -> SourceClosureReviewResult:
    del (
        reviewer,
        inventory_model,
        report_relative_reviewer,
        allow_report_relative_adjudication,
        review_claim_free_candidates,
    )
    return await _deterministic_declared_claim_review(
        request=request,
        raw=raw,
        identity_frame=identity_frame,
        model_visible_context_json=model_visible_context_json,
        source_ref_aliases=source_ref_aliases,
        effect_bearing_only=effect_bearing_only,
    )
async def review_expression_source_closure_appeal(
    *,
    reviewer: ChatCompletionModel,
    request: ModelInput,
    raw: str,
    disputed_review: _ContextualClaimSupportReview,
    identity_frame: CompanionIdentityFrame | None,
    model_visible_context_json: str | None = None,
    source_ref_aliases: SourceRefAliasTable | None = None,
) -> SourceClosureReviewResult:
    del reviewer, disputed_review
    return await _deterministic_declared_claim_review(
        request=request,
        raw=raw,
        identity_frame=identity_frame,
        model_visible_context_json=model_visible_context_json,
        source_ref_aliases=source_ref_aliases,
    )
def source_closure_violation(review: _ContextualClaimSupportReview) -> str:
    return (
        "semantic source closure rejected: "
        f"unsupported_claim_indexes={list(review.unsupported_claim_indexes)}; "
        f"unsupported_boundaries={list(review.unsupported_boundaries)}; "
        f"visible_text_failures={list(review.visible_text_failures)}; "
        f"semantic_failure_dimensions={list(review.semantic_failure_dimensions)}; "
        "private_turn_state_is_non_authoritative_shadow; "
        f"reason_hash={hashlib.sha256(review.brief_reason.encode()).hexdigest()[:16]}"
    )
