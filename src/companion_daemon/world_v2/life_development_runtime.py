"""Pinned, model-authored life development without a plot candidate library."""

from __future__ import annotations

from .world_consequence_contract import WORLD_CONSEQUENCE_CONTRACTS, publication_timing

from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
import hashlib
import json
import logging
import os
import sqlite3
from typing import Literal, Protocol
from zoneinfo import ZoneInfo

import httpx
from pydantic import Field

from .context_resolver import query_from_projection
from .character_interior import CharacterInterior, InnerDecision, InteriorOpportunity
from ..llm import model_call_scope
from .character_interior.contracts import _InteriorCapabilityManifest
from .character_interior.purpose_context import InteriorPurposeContext
from .appearance_state import appearance_state_at
from .aspiration_view import active_aspiration_advisories
from .aspiration_events import AspirationCrystallizedPayload
from .visible_physical_state import visible_physical_state_at
from .deliberation import ModelUsageProvenance, ProviderSubcallAudit
from .errors import ConcurrencyConflict
from .event_identity import domain_idempotency_key
from .life_context import (
    LifeContextCapsuleCompiler,
    read_life_source,
    compile_life_decision_context,
    compile_life_review_context,
)
from .background_context_profile import (
    background_context_profile_for_purpose,
    slice_background_capsule_context,
)
from .life_content_store import (
    ImmutableLifeContentStore,
    LifeContentKind,
    MAX_RAW_MODEL_RESULT_UTF8_BYTES,
    StoredLifeContent,
    life_content_payload_hash,
)
from .life_capability_manifest_audit import (
    read_capability_manifest_audit, record_capability_manifest_audit,
)
from .world_consequence_author_audit import read_world_consequence_author_evidence
from .world_consequence_authoring_context import build_world_consequence_authoring_context
from .world_consequence_author_tool import (
    CONTRACT as CURRENT_WORLD_AUTHOR_TOOL_CONTRACT,
    EVENT_CONTRACT as EVENT_WORLD_AUTHOR_TOOL_CONTRACT,
    REQUIRED_EVENT_CONTRACT as REQUIRED_EVENT_WORLD_AUTHOR_TOOL_CONTRACT,
    COURSE_EVENT_CONTRACT as COURSE_EVENT_WORLD_AUTHOR_TOOL_CONTRACT,
    RELEASABLE_COURSE_EVENT_CONTRACT as RELEASABLE_COURSE_WORLD_AUTHOR_TOOL_CONTRACT,
    bind_world_consequence_author_tool,
    recover_world_consequence_author_tool,
    world_consequence_author_tool_contract,
    supports_world_author_tools,
)
from .world_consequence_prompt import (
    compile_world_consequence_messages, validate_world_consequence_offered_bindings,
)
from .world_author_request_audit import (
    WorldAuthorRequestBinding,
    read_world_author_request,
    record_world_author_request,
)
from .life_development_draft import (
    CHARACTER_CHOICE_AUTHORITY_CONTRACT,
    CHARACTER_CHOICE_CONTRACT,
    LEGACY_CHARACTER_CHOICE_CONTRACT,
    CharacterChoiceAcceptDraft,
    CharacterChoiceNoOpDraft,
    LegacyCharacterChoiceAcceptDraft,
    LIFE_DEVELOPMENT_PRIVACY_ORDER,
    ORDINARY_LIFE_PHOTO_PRIVACY,
    LifeDevelopmentCapabilityManifest,
    LifeDevelopmentCapabilityManifestCompiler,
    LifeDevelopmentClaimDeclaration,
    LifeDevelopmentDraftError,
    LifeDevelopmentLocationCapability,
    LifeDevelopmentNoOpDraft,
    LifeDevelopmentNpcPrivacyFloor,
    LifeDevelopmentOutcomeDraft,
    LifeDevelopmentPossibilityDraft,
    LifeDevelopmentVisualEvidenceDraft,
    LifeDevelopmentWorldDraft,
    parse_character_choice,
    parse_legacy_character_choice,
    parse_world_author_draft,
)
from .life_development_output_schema import life_possibility_output_schema
from .life_development_model_adapter import (
    life_development_reviewer_is_independent,
)
from .life_development_deterministic_closure import (
    decode_historical_focused_origin,
    decode_historical_general_closure,
)
from .weighted_table import inject_nothing_mass, pick_weighted_token
from .life_development_source_closure import (
    LifeDevelopmentNovelOriginReview,
    LifeDevelopmentWorldConsequenceReview,
    LifeDevelopmentSourceClosureError,
    LifeDevelopmentSourceClosureReview,
    life_development_novel_origin_correction_message,
    life_development_novel_origin_messages,
    life_development_review_packet_identity,
    life_development_source_closure_correction_message,
    life_development_source_closure_messages,
    novel_origin_review_tool_contract,
    source_closure_review_tool_contract,
    parse_life_development_novel_origin_review,
    parse_life_development_source_closure_review,
    resolve_cited_pinned_material,
)
from .life_events import (
    ActivityPlannedPayload,
    WorldOccurrenceActivatedPayload,
    WorldOccurrenceCommittedPayload,
)
from .life_review_identity import (
    CURRENT_EXECUTION_INTENTION_SOURCES_VERSION,
    SOURCE_BOUND_LIFE_REVIEW_MANIFEST_VERSION,
    SOURCE_BOUND_NOVEL_EVIDENCE_PACKET_CONTRACT,
    novel_origin_evidence_packet_contract,
    GENERAL_EVIDENCE_PACKET_CONTRACT,
    NOVEL_EVIDENCE_PACKET_CONTRACT,
    PREVIOUS_NOVEL_EVIDENCE_PACKET_CONTRACT,
    WORLD_CONSEQUENCE_GENERAL_EVIDENCE_PACKET_CONTRACT,
    WORLD_CONSEQUENCE_NOVEL_EVIDENCE_PACKET_CONTRACT,
    current_novel_origin_review_subject_hash,
    current_source_review_subject_hash,
    legacy_novel_origin_review_subject_hashes,
    legacy_source_review_subject_hash,
)
from .proposal_audit_schemas import (
    ModelResultRecordedPayload,
    ProposalRecordedV2Payload,
    RecordedModelDecisionContext,
    RecordedModelResultAudit,
    RecordedModelResponseStorage,
    RecordedModelRoute,
    canonical_json,
    model_audit_json,
    sha256,
)
from .proposal_audit import provider_subcall_model_audit
from .proposal_envelope import MinimalProposal
from .schema_core import FrozenModel, PrivacyClass
from .structured_completion import complete_json_object
from .schemas import (
    BiographicalCoordinateReplacement,
    DueWindow,
    DynamicLifeArcContextDescriptor,
    EvidenceRef,
    OutcomeCandidateDescriptor,
    PlanStateProjection,
    ProjectionCursor,
    ProvisionalNpcIntroductionDescriptor,
    ProvisionalPlaceIntroductionDescriptor,
    WorldEvent,
    WorldOccurrenceProjection,
    validate_plan_authority_state,
)
from .world_life_context import (
    AcceptedActivityIntention,
    ActiveActivityContextItem,
    ActiveWorldOccurrenceContextItem,
    ActiveWorldOccurrencePremise,
    ActiveWorldOccurrenceProposalBinding,
    WorldLifeSourceBinding,
)


_LOG = logging.getLogger(__name__)
_WORLD_AUTHOR_SOURCE_REWRITE_CONTRACT = "world-author-source-rewrite.1"
_WORLD_AUTHOR_SOURCE_REWRITE_PROPOSE_REPAIR_CONTRACT = (
    "world-author-source-rewrite-propose-repair.1"
)
LIFE_DEVELOPMENT_OPPORTUNITY_REF = "life-development:opportunity"
LIFE_DEVELOPMENT_DISTURBANCE_REF = "life-development:disturbance"
LIFE_DEVELOPMENT_NOTHING_REF = "nothing:life-development"
LIFE_DEVELOPMENT_OPPORTUNITY_MASS_BP = 2_000
LIFE_DEVELOPMENT_DISTURBANCE_MASS_BP = 600
_DYNAMIC_LIFE_DIRECTION_AUTHORITY = {
    "status": "optional_per_outcome",
    "authority": "world_author_event_impact",
    "applied_when": "that_exact_candidate_is_accepted_and_settled",
    "must_be": "durable_life_context_entailed_by_candidate_branch",
    "must_not_be": [
        "character_motive",
        "desire",
        "subjective_direction_namespace",
        "predetermined_plot_type",
    ],
    "direction_namespace": "reserved_for_character_model",
}


def life_development_opportunity_weights() -> dict[str, int]:
    return inject_nothing_mass(
        {
            LIFE_DEVELOPMENT_OPPORTUNITY_REF: LIFE_DEVELOPMENT_OPPORTUNITY_MASS_BP,
            LIFE_DEVELOPMENT_DISTURBANCE_REF: LIFE_DEVELOPMENT_DISTURBANCE_MASS_BP,
        },
        nothing_ref=LIFE_DEVELOPMENT_NOTHING_REF,
    )


def occasion_mode_for_draw(token: str) -> Literal["ordinary", "disturbance"]:
    if token == LIFE_DEVELOPMENT_DISTURBANCE_REF:
        return "disturbance"
    return "ordinary"


def outcome_has_durable_world_consequence(outcome: LifeDevelopmentOutcomeDraft) -> bool:
    if outcome.dynamic_life_direction is not None:
        return True
    if outcome.objective_biographical_transition is not None:
        return True
    return bool(outcome.provisional_npcs or outcome.provisional_places)


def validate_disturbance_consequence_closure(draft: LifeDevelopmentPossibilityDraft) -> None:
    if not any(outcome_has_durable_world_consequence(item) for item in draft.outcomes):
        raise LifeDevelopmentDraftError(
            "disturbance_missing_consequence",
            "disturbance occasion requires at least one outcome with durable world consequence",
        )


def _plan_pressure_surface(plan: PlanStateProjection) -> dict[str, object]:
    window: dict[str, str] | None = None
    if plan.scheduled_window is not None:
        window = {
            "opens_at": plan.scheduled_window.opens_at.isoformat(),
            "closes_at": plan.scheduled_window.closes_at.isoformat(),
        }
    return {
        "plan_id": plan.plan_id,
        "owner_actor_ref": plan.owner_actor_ref,
        "status": plan.status,
        "activity_kind": plan.activity_kind,
        "location_ref": plan.location_ref,
        "scheduled_window": window,
        "importance_bp": plan.importance_bp,
        "participant_refs": list(plan.participant_refs),
    }


def _plans_from_projection(
    projection: object,
    *,
    owner_actor_ref: str | None,
) -> tuple[list[dict[str, object]], list[dict[str, object]], list[dict[str, object]]]:
    """Return protagonist plans, NPC plans, and time-bound constraints from ledger truth."""

    live_status = {"planned", "active", "paused"}
    protagonist: list[dict[str, object]] = []
    npc_plans: list[dict[str, object]] = []
    time_constraints: list[dict[str, object]] = []
    for plan in getattr(projection, "plans", ()) or ():
        if getattr(plan, "status", None) not in live_status:
            continue
        surface = _plan_pressure_surface(plan)
        owner = getattr(plan, "owner_actor_ref", None)
        if owner_actor_ref and owner == owner_actor_ref:
            protagonist.append(surface)
        elif isinstance(owner, str) and owner.startswith("npc:"):
            npc_plans.append(surface)
        elif any(
            isinstance(participant, str) and participant.startswith("npc:")
            for participant in getattr(plan, "participant_refs", ())
        ):
            npc_plans.append(surface)
    return protagonist, npc_plans, time_constraints


def _aspiration_surfaces(projection: object) -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    for item in getattr(projection, "aspirations", ()) or ():
        if getattr(item, "status", None) != "active":
            continue
        row: dict[str, object] = {
            "aspiration_id": item.aspiration_id,
            "text": item.text,
            "source_ref": item.revision_event_ref or item.planted_event_ref,
            "planted_event_ref": item.planted_event_ref,
            "reinforcement_count": item.reinforcement_count,
        }
        if item.last_revised_at is not None:
            row["last_revised_at"] = item.last_revised_at.isoformat()
        if item.tension_summary is not None:
            row["tension_summary"] = item.tension_summary
        items.append(row)
    return items


def _npc_pressure_surfaces(
    *,
    manifest: LifeDevelopmentCapabilityManifest,
    projection: object,
    plan_by_id: dict[str, PlanStateProjection],
    content_store: ImmutableLifeContentStore | None,
) -> list[dict[str, object]]:
    npc_by_ref = {
        f"npc:{item.npc_id}": item
        for item in getattr(projection, "npcs", ()) or ()
        if getattr(item, "status", None) == "active"
    }
    identity_by_ref: dict[str, object] = {}
    if content_store is not None:
        from .npc_identity_view import npc_identity_views
        from .npc_relationship_view import npc_relationship_readings

        for view in npc_identity_views(
            projection,
            content_store=content_store,
            relationships=npc_relationship_readings(
                projection,
                protagonist_actor_ref=manifest.owner_actor_ref,
            ),
        ):
            identity_by_ref[view.npc_ref] = view

    surfaces: list[dict[str, object]] = []
    for item in manifest.npc_capabilities:
        npc = npc_by_ref.get(item.npc_ref)
        identity = identity_by_ref.get(item.npc_ref)
        resolved_plans = [
            _plan_pressure_surface(plan_by_id[plan_id])
            for plan_id in item.active_plan_refs
            if plan_id in plan_by_id
        ]
        row: dict[str, object] = {
            "npc_ref": item.npc_ref,
            "lifecycle_state": item.lifecycle_state,
            "identity_summary": item.identity_summary,
            "active_plan_refs": list(item.active_plan_refs),
            "active_plans": resolved_plans,
            "current_location_ref": item.current_location_ref,
            "protagonist_closeness_bp": item.protagonist_closeness_bp,
        }
        subjective = getattr(npc, "subjective_state", None) if npc is not None else None
        if subjective is not None:
            if subjective.pending_impulse_summary:
                row["pending_impulse_summary"] = subjective.pending_impulse_summary
            if subjective.pending_actor_event_ref:
                row["pending_actor_event_ref"] = subjective.pending_actor_event_ref
        if identity is not None:
            if getattr(identity, "goal_summaries", ()):
                row["goal_summaries"] = list(identity.goal_summaries)
            if getattr(identity, "shared_experience_summaries", ()):
                row["shared_experience_summaries"] = list(identity.shared_experience_summaries)
        surfaces.append(row)
    return surfaces


def _coordinate_constraint_surfaces(
    *,
    manifest: LifeDevelopmentCapabilityManifest,
    projection: object,
    logical_time: datetime | None,
) -> list[dict[str, object]]:
    constraints: list[dict[str, object]] = []
    horizon = timedelta(hours=48)
    for item in manifest.location_capabilities:
        if item.availability_kind != "accepted_plan":
            continue
        if item.available_to is None:
            continue
        row: dict[str, object] = {
            "location_ref": item.location_ref,
            "availability_kind": item.availability_kind,
            "available_to": item.available_to.isoformat(),
            "authority_refs": list(item.authority_refs),
        }
        if logical_time is not None and item.available_to <= logical_time + horizon:
            row["closes_within_horizon"] = True
        constraints.append(row)
    for plan in getattr(projection, "plans", ()) or ():
        if getattr(plan, "status", None) not in {"planned", "active", "paused"}:
            continue
        window = getattr(plan, "scheduled_window", None)
        if window is None:
            continue
        if logical_time is not None and window.closes_at <= logical_time + horizon:
            constraints.append(
                {
                    "plan_id": plan.plan_id,
                    "owner_actor_ref": plan.owner_actor_ref,
                    "closes_at": window.closes_at.isoformat(),
                    "importance_bp": plan.importance_bp,
                }
            )
    return constraints[:8]


def _open_world_residue_surfaces(projection: object) -> list[dict[str, object]]:
    residue: list[dict[str, object]] = []
    for item in getattr(projection, "biographical_coordinates", ()) or ():
        residue.append(
            {
                "kind": "biographical_coordinate",
                "coordinate_ref": item.coordinate_ref,
                "summary": item.summary,
                "context_tags": list(item.context_tags),
                "settled_at": item.settled_at.isoformat(),
                "settlement_event_ref": item.settlement_event_ref,
            }
        )
    occurrences = sorted(
        (
            item
            for item in getattr(projection, "world_occurrences", ()) or ()
            if getattr(item, "status", None) == "settled"
        ),
        key=lambda value: getattr(value, "settled_at", None) or datetime.min.replace(tzinfo=UTC),
        reverse=True,
    )
    for item in occurrences[:4]:
        row: dict[str, object] = {
            "kind": "settled_occurrence",
            "occurrence_id": item.occurrence_id,
            "location_ref": item.location_ref,
            "settled_at": (
                item.settled_at.isoformat() if item.settled_at is not None else None
            ),
            "settlement_event_ref": item.settlement_event_ref,
            "participant_refs": list(item.participant_refs),
        }
        if item.settled_dynamic_life_direction_adopted:
            row["dynamic_life_direction_adopted"] = True
        residue.append(row)
    for item in getattr(projection, "world_occurrences", ()) or ():
        if getattr(item, "status", None) not in {"committed", "active"}:
            continue
        residue.append(
            {
                "kind": "open_occurrence",
                "occurrence_id": item.occurrence_id,
                "status": item.status,
                "location_ref": item.location_ref,
                "time_window": {
                    "opens_at": item.time_window.opens_at.isoformat(),
                    "closes_at": item.time_window.closes_at.isoformat(),
                },
                "participant_refs": list(item.participant_refs),
            }
        )
    return residue[:10]


def compile_pressure_surfaces(
    *,
    manifest: LifeDevelopmentCapabilityManifest,
    context: dict[str, object],
    projection: object | None = None,
    logical_time: datetime | None = None,
    owner_actor_ref: str | None = None,
    content_store: ImmutableLifeContentStore | None = None,
) -> dict[str, object]:
    """Expose active plans, NPC intents, and open obligations without steering content."""

    protagonist_plans: list[dict[str, object]] = []
    npc_owned_plans: list[dict[str, object]] = []
    plan_by_id: dict[str, PlanStateProjection] = {}
    if projection is not None:
        plan_by_id = {
            plan.plan_id: plan
            for plan in getattr(projection, "plans", ()) or ()
            if getattr(plan, "status", None) in {"planned", "active", "paused"}
        }
        protagonist_plans, npc_owned_plans, _ = _plans_from_projection(
            projection,
            owner_actor_ref=owner_actor_ref or manifest.owner_actor_ref,
        )
    else:
        for item in context.get("plans", ()) if isinstance(context.get("plans"), list) else []:
            if not isinstance(item, dict):
                continue
            status = item.get("status")
            if status not in {"planned", "active", "paused"}:
                continue
            protagonist_plans.append(
                {
                    "plan_id": item.get("plan_id"),
                    "status": status,
                    "location_ref": item.get("location_ref"),
                    "scheduled_window": item.get("scheduled_window"),
                    "importance_bp": item.get("importance_bp"),
                }
            )

    aspiration_items = (
        _aspiration_surfaces(projection)
        if projection is not None
        else (
            context.get("active_aspirations")
            if isinstance(context.get("active_aspirations"), list)
            else []
        )
    )
    npc_surfaces = (
        _npc_pressure_surfaces(
            manifest=manifest,
            projection=projection,
            plan_by_id=plan_by_id,
            content_store=content_store,
        )
        if projection is not None
        else [
            {
                "npc_ref": item.npc_ref,
                "lifecycle_state": item.lifecycle_state,
                "active_plan_refs": list(item.active_plan_refs),
                "current_location_ref": item.current_location_ref,
                "protagonist_closeness_bp": item.protagonist_closeness_bp,
            }
            for item in manifest.npc_capabilities
        ]
    )
    location_surfaces = [
        {
            "location_ref": item.location_ref,
            "availability_kind": item.availability_kind,
            "local_windows": list(item.local_windows),
            **(
                {"available_to": item.available_to.isoformat()}
                if item.available_to is not None
                else {}
            ),
        }
        for item in manifest.location_capabilities
    ]
    coordinate_constraints = (
        _coordinate_constraint_surfaces(
            manifest=manifest,
            projection=projection,
            logical_time=logical_time,
        )
        if projection is not None
        else []
    )
    open_world_residue = (
        _open_world_residue_surfaces(projection) if projection is not None else []
    )
    active_plans = protagonist_plans + npc_owned_plans
    return {
        "contract": "life-development-pressure-surfaces.2",
        "authority": "source_bound_advisory",
        "host_semantic_classification": False,
        "active_plans": active_plans[:8],
        "protagonist_plans": protagonist_plans[:6],
        "npc_owned_plans": npc_owned_plans[:6],
        "active_aspirations": aspiration_items[:4],
        "npc_capabilities": npc_surfaces[:6],
        "location_capabilities": location_surfaces[:8],
        "coordinate_constraints": coordinate_constraints,
        "open_world_residue": open_world_residue,
        "biographical_context_tags": list(manifest.biographical_context_tags),
        "biographical_coordinates": [
            {
                "coordinate_ref": item.coordinate_ref,
                "context_tags": list(item.context_tags),
            }
            for item in manifest.biographical_coordinates[:6]
        ],
    }


def draw_life_development_opportunity(
    *,
    catalog_hash: str,
    wake_event_ref: str,
) -> str:
    weights = life_development_opportunity_weights()
    return pick_weighted_token(
        weights,
        {
            "lane": "life_development_weighted_table",
            "wake_event_ref": wake_event_ref,
            "catalog_hash": catalog_hash,
            "weights": {key: weights[key] for key in sorted(weights)},
        },
    )


def disturbance_consequence_usage_specimen() -> dict[str, object]:
    """Concrete disturbance example: one outcome carries durable world consequence.

    Keep this separate from ``_WORLD_AUTHOR_COMPLIANT_PROPOSE_EXAMPLE``, which
    omits ``dynamic_life_direction``, ``objective_biographical_transition``, and
    provisional NPC/place fields entirely. That compliant example teaches the
    provider that prose-only outcomes are the mirror shape — the same failure
    mode as ``we_are: null``, ``affect: null``, and photo on a cold branch.
    """

    return {
        "when_required": "disturbance occasion: at least one outcome must carry one of these",
        "outcome_text": (
            "停电后父亲决定今晚提前关店，她帮忙收档；接下来几天书店都不营业。"
        ),
        "dynamic_life_direction": {
            "summary": "家庭书店因线路检修临时闭店数日，她的日常会围着这次停业安排。",
            "context_tags": ["constraint:bookstore-temporary-closure"],
            "duration_days": 4,
            "privacy_class": "personal",
        },
        "objective_biographical_transition_example": {
            "coordinate_ref": "biography:bookstore-evening-closed",
            "summary": "家庭书店今晚提前打烊，接下来几天不营业。",
            "context_tags": ["place:bookstore-closed"],
            "replaces_context_tag_prefixes": ["place:bookstore-open"],
            "privacy_class": "personal",
        },
        "provisional_npc_example": {
            "local_ref": "local:npc:electrician",
            "summary": "来查线路的电工师傅，说话简短。",
            "privacy_class": "shareable",
        },
    }


def compile_recent_life_texture(context: dict[str, object]) -> dict[str, object]:
    """Make recent lived history legible without classifying or steering it.

    The World Author receives exact source-bound samples and remains the only
    semantic judge of resemblance, repetition, novelty, or departure. This
    compiler neither labels topics nor changes candidate probability.
    """

    collected: list[dict[str, object]] = []
    seen_refs: set[str] = set()

    def include(raw: object, *, lane: str) -> None:
        if not isinstance(raw, dict):
            return
        source_ref = raw.get("source_ref") or raw.get("item_ref")
        if not isinstance(source_ref, str) or not source_ref or source_ref in seen_refs:
            return
        value = raw.get("value")
        if not isinstance(value, (dict, list, str, int, float, bool)):
            value = {
                key: item
                for key, item in raw.items()
                if key
                not in {
                    "source_ref",
                    "item_ref",
                    "source_bindings",
                    "source_hash",
                    "value_hash",
                    "rank_score_bp",
                }
            }
        seen_refs.add(source_ref)
        collected.append({"source_ref": source_ref, "lane": lane, "value": value})

    recent_world_life = context.get("recent_world_life")
    if isinstance(recent_world_life, list):
        for item in recent_world_life:
            include(item, lane="recent_world_life")

    current_self = context.get("inner_life_snapshot")
    if isinstance(current_self, dict):
        materials = current_self.get("materials")
        recent = materials.get("recent_self_experiences") if isinstance(materials, dict) else None
        if isinstance(recent, dict) and isinstance(recent.get("items"), list):
            for item in recent["items"]:
                include(item, lane="inner_life_snapshot.recent_self_experiences")

    slices = context.get("slices")
    if isinstance(slices, dict):
        for lane in ("world_life", "recent_experiences"):
            source_slice = slices.get(lane)
            if not isinstance(source_slice, dict) or not isinstance(
                source_slice.get("items"), list
            ):
                continue
            for item in source_slice["items"]:
                include(item, lane=lane)

    return {
        "contract": "recent-life-texture.1",
        "authority": "source_bound_history_advisory",
        "host_semantic_classification": False,
        "items": collected[:8],
    }


class LifeDevelopmentModel(Protocol):
    model: str

    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> str: ...


class LifeDevelopmentResult(FrozenModel):
    status: Literal[
        "no_op",
        "occurrence_committed",
        "plan_committed",
        "rejected",
        "stale_prefix",
        "technical_failure",
    ]
    reason_code: str
    proposal_event_ref: str | None = Field(default=None, min_length=1)
    occurrence_id: str | None = Field(default=None, min_length=1)
    plan_id: str | None = Field(default=None, min_length=1)


_AttemptStatus = Literal[
    "proposal_validated",
    "candidate_returned",
    "main_timeout",
    "main_invalid",
    "main_exception",
    "main_invalid_recovered",
    "recovery_failed",
]
_AttemptOutcome = Literal["winner", "returned", "invalid", "timeout", "exception"]
_LifeDevelopmentRole = Literal[
    "world_author",
    "world_author_source_reviewer",
    "world_author_novel_origin_critic",
]


@dataclass(frozen=True, slots=True)
class _ProviderLaneTrace:
    """Replay-compatible provider-lane evidence for historical ModelResult audits."""

    lane: str
    model_call_id: str
    request_hash: str
    model_id: str
    model_version: str
    outcome: str
    response_hash: str | None = None
    usage: object | None = None
    failure_code: str | None = None


@dataclass(frozen=True)
class _LifeDevelopmentAttempt:
    request_hash: str
    raw_output: str | None
    status: _AttemptStatus
    failure_code: str | None = None
    slot: Literal["primary", "corrective"] | None = None
    outcome: _AttemptOutcome | None = None
    source_review_attempts: tuple[_ProviderLaneTrace, ...] = ()
    request_binding: WorldAuthorRequestBinding | None = None


@dataclass(frozen=True)
class _LifeDevelopmentModelRun:
    model_id: str
    parsed: (
        LifeDevelopmentWorldDraft
        | LegacyCharacterChoiceAcceptDraft
        | CharacterChoiceNoOpDraft
        | LifeDevelopmentSourceClosureReview
        | LifeDevelopmentNovelOriginReview
        | None
    )
    attempts: tuple[_LifeDevelopmentAttempt, ...]

    @property
    def succeeded(self) -> bool:
        return self.parsed is not None

    @property
    def final_raw(self) -> str | None:
        return self.attempts[-1].raw_output

    @property
    def repair_ordinal(self) -> int:
        return int(len(self.attempts) > 1 and self.attempts[0].status != "candidate_returned")


@dataclass(frozen=True)
class _RecordedDeliberation:
    role: _LifeDevelopmentRole
    capsule_id: str
    context_cursor: ProjectionCursor
    request_hashes: tuple[str, ...]
    response_hashes: tuple[str | None, ...]
    raw_content_refs: tuple[str | None, ...]
    model_result_event_refs: tuple[str, ...]
    model_result_event_hashes: tuple[str, ...]
    audit_proposal_event_ref: str | None
    audit_proposal_event_hash: str | None
    deliberation_result_id: str
    final_model_result_ref: str
    context_model_content_hash: str
    context_snapshot_hash: str
    decision_subject_hash: str
    capability_manifest: dict[str, object] | None = None
    capability_manifest_content_ref: str | None = None
    capability_manifest_content_hash: str | None = None
    request_bindings: tuple[WorldAuthorRequestBinding | None, ...] | None = None
    world_consequence_content_hashes: tuple[str, ...] | None = None
    event_detail_program_hash: str | None = None

    def authority_payload(self) -> dict[str, object]:
        return {
            **({"event_detail_program_hash": self.event_detail_program_hash} if self.event_detail_program_hash is not None else {}),
            **(
                {"world_consequence_content_hashes": list(self.world_consequence_content_hashes)}
                if self.world_consequence_content_hashes is not None else {}
            ),
            **(
                {"request_bindings": [
                    item.model_dump(mode="json") if item is not None else None
                    for item in self.request_bindings
                ]}
                if self.request_bindings is not None else {}
            ),
            "role": self.role,
            "capsule_id": self.capsule_id,
            "context_cursor": self.context_cursor.model_dump(mode="json"),
            "request_hashes": list(self.request_hashes),
            "response_hashes": list(self.response_hashes),
            "raw_content_refs": list(self.raw_content_refs),
            "model_result_event_refs": list(self.model_result_event_refs),
            "model_result_event_hashes": list(self.model_result_event_hashes),
            "audit_proposal_event_ref": self.audit_proposal_event_ref,
            "audit_proposal_event_hash": self.audit_proposal_event_hash,
            "deliberation_result_id": self.deliberation_result_id,
            "final_model_result_ref": self.final_model_result_ref,
            "context_model_content_hash": self.context_model_content_hash,
            "context_snapshot_hash": self.context_snapshot_hash,
            "decision_subject_hash": self.decision_subject_hash,
            "capability_manifest": self.capability_manifest,
            "capability_manifest_content_ref": (self.capability_manifest_content_ref),
            "capability_manifest_content_hash": (self.capability_manifest_content_hash),
        }


@dataclass(frozen=True)
class _RecordedCharacterInteriorDecision:
    """Durable, reusable binding for one complete CharacterInterior result."""

    inner_decision: InnerDecision
    decision_subject_hash: str
    model_result_event_ref: str
    model_result_event_hash: str
    audit_proposal_event_ref: str
    audit_proposal_event_hash: str
    deliberation_result_id: str
    final_model_result_ref: str
    inner_decision_content_ref: str
    inner_decision_content_hash: str

    def authority_payload(self) -> dict[str, object]:
        lineage = self.inner_decision.author_lineage
        decision = self.inner_decision.decision
        if lineage is None or decision is None:
            raise ValueError("recorded CharacterInterior decision is incomplete")
        inner_value = self.inner_decision.model_dump(mode="json")
        return {
            "contract": "life-development-character-inner-decision.1",
            "inner_turn_id": self.inner_decision.inner_turn_id,
            "snapshot_id": self.inner_decision.snapshot_id,
            "snapshot_hash": self.inner_decision.snapshot_hash,
            "author_lineage": lineage.model_dump(mode="json"),
            "decision": decision,
            "decision_hash": _digest(decision),
            "inner_decision": inner_value,
            "inner_decision_hash": _digest(inner_value),
            "inner_decision_content_ref": self.inner_decision_content_ref,
            "inner_decision_content_hash": self.inner_decision_content_hash,
            "decision_subject_hash": self.decision_subject_hash,
            "model_result_event_ref": self.model_result_event_ref,
            "model_result_event_hash": self.model_result_event_hash,
            "audit_proposal_event_ref": self.audit_proposal_event_ref,
            "audit_proposal_event_hash": self.audit_proposal_event_hash,
            "deliberation_result_id": self.deliberation_result_id,
            "final_model_result_ref": self.final_model_result_ref,
        }


@dataclass(frozen=True)
class _PinnedIdentity:
    capsule_id: str
    snapshot_hash: str
    world_revision: int
    deliberation_revision: int
    ledger_sequence: int
    model_content_json: str


@dataclass(frozen=True)
class _SourceClosedWorldAuthorResult:
    draft: LifeDevelopmentWorldDraft
    raw: str
    repair_ordinal: int
    author_deliberation: _RecordedDeliberation
    source_closure_review: LifeDevelopmentSourceClosureReview | None = None
    source_closure_deliberation: _RecordedDeliberation | None = None
    novel_origin_review: LifeDevelopmentNovelOriginReview | None = None
    novel_origin_deliberation: _RecordedDeliberation | None = None


class LifeDevelopmentReadableOutcome(FrozenModel):
    descriptor: OutcomeCandidateDescriptor
    text: str = Field(min_length=1, max_length=12_000)
    visual_evidence: LifeDevelopmentVisualEvidenceDraft | None = None


class LifeDevelopmentPlanMaterial(FrozenModel):
    plan_id: str = Field(min_length=1)
    proposal_event_ref: str = Field(min_length=1)
    causal_authority: Literal["character_choice"]
    premise: str = Field(min_length=1, max_length=12_000)
    claim_declarations: tuple[LifeDevelopmentClaimDeclaration, ...]
    outcomes: tuple[LifeDevelopmentReadableOutcome, ...] = Field(min_length=2, max_length=4)
    character_intention: str = Field(min_length=1, max_length=4_000)


class LifeDevelopmentOccurrenceMaterial(FrozenModel):
    """Settled open-life material, including production world_contingency shape.

    Production world occurrences bind ``trigger_ref`` to the ProposalRecorded
    event id and never create ``ActivityPlanned``.  Character-choice Plans keep
    the older ``plan_id`` trigger.  This envelope is the visual-evidence
    author's one read shape for both.
    """

    proposal_event_ref: str = Field(min_length=1)
    activity_kind: str = Field(min_length=1)
    outcomes: tuple[LifeDevelopmentReadableOutcome, ...] = Field(min_length=2, max_length=4)


_OPEN_LIFE_WORLD_OCCURRENCE_KIND = "open_life.world_occurrence"
_LIFE_DEVELOPMENT_POSSIBILITY_VERSIONS = frozenset({
    "life-development-possibility.3",
    "life-development-possibility.4",
    "life-development-possibility.5",
    "life-development-possibility.6",
    "life-development-possibility.7",
    "life-development-possibility.8",
})


class LifeDevelopmentProposalReader:
    """Rehydrate one accepted open Plan from its exact Proposal sidecars."""

    def __init__(self, *, ledger, content_store: ImmutableLifeContentStore) -> None:
        self._ledger = ledger
        self._store = content_store

    def read_active_plan(
        self,
        *,
        plan_id: str,
        expected_cursor: ProjectionCursor,
        actor_ref: str,
        viewer_privacy_ceiling: PrivacyClass,
    ) -> ActiveActivityContextItem | None:
        """Read an accepted intention through the exact current activity chain.

        Unlike read_for_plan, this foreground seam never reads candidate
        outcomes or their prose. The intention is role-authored mental
        material; its embedded history and external assertions gain no proof.
        """
        try:
            return self._read_active_plan(
                plan_id=plan_id,
                expected_cursor=expected_cursor,
                actor_ref=actor_ref,
                viewer_privacy_ceiling=viewer_privacy_ceiling,
            )
        except Exception:
            # Optional life evidence must fail closed without replacing an
            # otherwise answerable conversation with a storage failure.
            return None

    def _read_active_plan(
        self,
        *,
        plan_id: str,
        expected_cursor: ProjectionCursor,
        actor_ref: str,
        viewer_privacy_ceiling: PrivacyClass,
    ) -> ActiveActivityContextItem | None:
        projection = self._ledger.project()
        if ProjectionCursor(
            world_revision=projection.world_revision,
            deliberation_revision=projection.deliberation_revision,
            ledger_sequence=projection.ledger_sequence,
        ) != expected_cursor or not plan_id.startswith("plan:life-development:"):
            return None
        plan = next((item for item in projection.plans if item.plan_id == plan_id), None)
        privacy_rank = {
            "public": 0,
            "shareable": 1,
            "personal": 2,
            "private": 3,
            "withhold": 4,
        }
        if (
            plan is None
            or plan.status != "active"
            or plan.owner_actor_ref != actor_ref
            or plan.authority_origin is None
            or plan.privacy_class == "withhold"
            or privacy_rank[plan.privacy_class] > privacy_rank[viewer_privacy_ceiling]
        ):
            return None
        validate_plan_authority_state(
            (plan,),
            projection.committed_world_event_refs,
            logical_time=projection.logical_time,
        )
        committed = {item.event_id: item for item in projection.committed_world_event_refs}

        def exact_event(event_ref, event_type):
            authority = committed.get(event_ref)
            located = self._ledger.lookup_event_commit(event_ref)
            if (
                authority is None
                or authority.event_type != event_type
                or located is None
                or located[0].world_id != projection.world_id
                or located[0].event_type != event_type
                or located[0].payload_hash != authority.payload_hash
                or located[0].logical_time != authority.logical_time
                or located[0].event_id not in located[1].event_ids
                or located[1].world_revision < authority.world_revision
                or located[1].world_revision > expected_cursor.world_revision
                or located[1].ledger_sequence > expected_cursor.ledger_sequence
            ):
                raise ValueError("current activity source is not exact")
            return authority, located[0], located[1]

        origin = plan.authority_origin
        active_ref, active_event, _ = exact_event(
            origin.accepted_event_ref, origin.accepted_event_type
        )
        if active_event.payload().get("plan_id") != plan_id:
            return None
        suffix = plan_id.removeprefix("plan:life-development:")
        planned_ref, planned_event, planned_commit = exact_event(
            "event:life-development:plan:" + suffix, "ActivityPlanned"
        )
        original = ActivityPlannedPayload.model_validate_json(planned_event.payload_json).plan
        if (
            planned_event.source != "world-v2:life-development"
            or original.plan_id != plan_id
            or original.owner_actor_ref != actor_ref
            or original.activity_kind != plan.activity_kind
            or original.location_ref != plan.location_ref
            or original.participant_refs != plan.participant_refs
            or original.privacy_class != plan.privacy_class
        ):
            return None
        located = self._ledger.lookup_event_commit(planned_event.causation_id)
        if (
            located is None
            or located[0].event_type != "ProposalRecorded"
            or located[0].source != "world-v2:life-development"
            or located[0].world_id != projection.world_id
            or located[0].event_id not in planned_commit.event_ids
            or located[1].event_ids != planned_commit.event_ids
            or located[1].ledger_sequence > expected_cursor.ledger_sequence
        ):
            return None
        proposal_event, proposal_commit = located
        proposal = proposal_event.payload()
        possibility = proposal.get("possibility_authority")
        choice = proposal.get("character_choice")
        if (
            proposal.get("proposal_kind") != "life_development"
            or proposal.get("effect_kind") != "character_plan"
            or proposal.get("effect_ref") != plan_id
            or proposal.get("possibility_authority_version")
            not in _LIFE_DEVELOPMENT_POSSIBILITY_VERSIONS
            or not isinstance(possibility, dict)
            or proposal.get("possibility_authority_hash") != _digest(possibility)
            or possibility.get("causal_authority") != "character_choice"
            or possibility.get("authored_subject_ref") != actor_ref
            or not isinstance(choice, dict)
            or choice.get("decision") != "accept"
            or proposal.get("character_choice_hash") != _digest(choice)
        ):
            return None
        descriptor = choice.get("intention")
        bindings = proposal.get("content_bindings")
        if not isinstance(descriptor, dict) or not isinstance(bindings, list):
            return None
        expected = {"role": "character_intention", **descriptor}
        if [
            item
            for item in bindings
            if isinstance(item, dict) and item.get("role") == "character_intention"
        ] != [expected]:
            return None
        stored = self._store.read_exact(content_ref=descriptor.get("content_ref", ""))
        if (
            stored is None
            or stored.content_kind != "outcome_candidate"
            or stored.content_payload_hash != descriptor.get("content_payload_hash")
            or life_content_payload_hash(stored.text) != stored.content_payload_hash
        ):
            return None
        return ActiveActivityContextItem(
            activity_event_ref=active_ref.event_id,
            plan_id=plan_id,
            plan_entity_revision=plan.entity_revision,
            owner_actor_ref=actor_ref,
            activity_kind=plan.activity_kind,
            participant_refs=plan.participant_refs,
            location_ref=plan.location_ref,
            active_since=origin.accepted_at,
            privacy_class=plan.privacy_class,
            accepted_intention=AcceptedActivityIntention(
                content_ref=stored.content_ref,
                content_payload_hash=stored.content_payload_hash,
                text=stored.text[:480],
                truncated=len(stored.text) > 480,
            ),
            proposal_source=ActiveWorldOccurrenceProposalBinding(
                authority_event_ref=proposal_event.event_id,
                authority_ledger_sequence=proposal_commit.ledger_sequence,
                authority_payload_hash=proposal_event.payload_hash,
            ),
            source_bindings=tuple(
                WorldLifeSourceBinding(
                    authority_event_ref=ref.event_id,
                    authority_world_revision=ref.world_revision,
                    authority_payload_hash=ref.payload_hash,
                )
                for ref in (planned_ref, active_ref)
            ),
        )

    def read_for_occurrence(
        self, *, occurrence: object
    ) -> LifeDevelopmentOccurrenceMaterial | None:
        """Read claim-closed visual annexes for one settled open-life occurrence.

        Production world_contingency occurrences store the ProposalRecorded
        event id in ``trigger_ref`` and have no ActivityPlanned row.  Character
        choice Plans still use ``plan_id`` as ``trigger_ref``.  Both shapes
        expose the same outcome visual_evidence bytes.
        """

        trigger_ref = getattr(occurrence, "trigger_ref", None)
        if not isinstance(trigger_ref, str) or not trigger_ref:
            return None
        plan_material = self.read_for_plan(plan_id=trigger_ref)
        if plan_material is not None:
            plan = next(
                (
                    item
                    for item in self._ledger.project().plans
                    if item.plan_id == trigger_ref
                ),
                None,
            )
            activity_kind = getattr(plan, "activity_kind", None)
            if not isinstance(activity_kind, str) or not activity_kind.startswith(
                "open_life."
            ):
                activity_kind = "open_life.character_plan"
            return LifeDevelopmentOccurrenceMaterial(
                proposal_event_ref=plan_material.proposal_event_ref,
                activity_kind=activity_kind,
                outcomes=plan_material.outcomes,
            )
        return self._read_world_occurrence_proposal(
            occurrence=occurrence, proposal_event_id=trigger_ref
        )

    def read_for_plan(self, *, plan_id: str) -> LifeDevelopmentPlanMaterial | None:
        plan = next(
            (item for item in self._ledger.project().plans if item.plan_id == plan_id),
            None,
        )
        if plan is None or not plan_id.startswith("plan:life-development:"):
            return None
        suffix = plan_id.removeprefix("plan:life-development:")
        plan_event_commit = self._ledger.lookup_event_commit(
            "event:life-development:plan:" + suffix
        )
        if (
            plan_event_commit is None
            or plan_event_commit[0].event_type != "ActivityPlanned"
            or plan_event_commit[0].source != "world-v2:life-development"
            or plan_event_commit[0].payload().get("plan", {}).get("plan_id") != plan_id
        ):
            return None
        proposal_commit = self._ledger.lookup_event_commit(plan_event_commit[0].causation_id)
        if proposal_commit is None:
            return None
        proposal_event = proposal_commit[0]
        payload = proposal_event.payload()
        possibility = payload.get("possibility_authority")
        character_choice = payload.get("character_choice")
        if (
            payload.get("proposal_kind") != "life_development"
            or payload.get("effect_kind") != "character_plan"
            or payload.get("effect_ref") != plan_id
            or not isinstance(possibility, dict)
            or payload.get("possibility_authority_hash") != _digest(possibility)
            or possibility.get("causal_authority") != "character_choice"
            or not isinstance(character_choice, dict)
            or payload.get("character_choice_hash") != _digest(character_choice)
            or character_choice.get("decision") != "accept"
        ):
            raise ValueError("accepted life-development Plan has invalid Proposal authority")
        if payload.get("possibility_authority_version") == "life-development-possibility.8":
            self._validate_active_source_closure(
                proposal=payload, possibility_version="life-development-possibility.8",
                proposal_event=proposal_event,
            )
        premise_descriptor = possibility.get("premise")
        outcome_values = possibility.get("outcomes")
        claims = possibility.get("claim_declarations")
        intention_descriptor = character_choice.get("intention")
        if (
            not isinstance(premise_descriptor, dict)
            or not isinstance(outcome_values, list)
            or not isinstance(claims, list)
            or not isinstance(intention_descriptor, dict)
        ):
            raise ValueError("life-development Plan material descriptor is incomplete")
        premise = self._read_bound_text(premise_descriptor)
        intention = self._read_bound_text(intention_descriptor)
        return LifeDevelopmentPlanMaterial(
            plan_id=plan_id,
            proposal_event_ref=proposal_event.event_id,
            causal_authority="character_choice",
            premise=premise,
            claim_declarations=tuple(
                LifeDevelopmentClaimDeclaration.model_validate_json(
                    json.dumps(
                        item,
                        ensure_ascii=False,
                        sort_keys=True,
                        separators=(",", ":"),
                    )
                )
                for item in claims
            ),
            outcomes=self._parse_readable_outcomes(outcome_values),
            character_intention=intention,
        )

    def _read_world_occurrence_proposal(
        self, *, occurrence: object, proposal_event_id: str
    ) -> LifeDevelopmentOccurrenceMaterial | None:
        located = self._ledger.lookup_event_commit(proposal_event_id)
        if (
            located is None
            or located[0].event_type != "ProposalRecorded"
            or located[0].source != "world-v2:life-development"
        ):
            return None
        proposal_event = located[0]
        payload = proposal_event.payload()
        possibility = payload.get("possibility_authority")
        occurrence_id = getattr(occurrence, "occurrence_id", None)
        if (
            payload.get("proposal_kind") != "life_development"
            or payload.get("effect_kind") != "world_occurrence"
            or payload.get("effect_ref") != occurrence_id
            or payload.get("possibility_authority_version")
            not in _LIFE_DEVELOPMENT_POSSIBILITY_VERSIONS
            or not isinstance(possibility, dict)
            or payload.get("possibility_authority_hash") != _digest(possibility)
        ):
            return None
        outcome_values = possibility.get("outcomes")
        if not isinstance(outcome_values, list):
            raise ValueError("open-life occurrence proposal outcomes are incomplete")
        return LifeDevelopmentOccurrenceMaterial(
            proposal_event_ref=proposal_event.event_id,
            activity_kind=_OPEN_LIFE_WORLD_OCCURRENCE_KIND,
            outcomes=self._parse_readable_outcomes(outcome_values),
        )

    def _parse_readable_outcomes(
        self, outcome_values: object
    ) -> tuple[LifeDevelopmentReadableOutcome, ...]:
        if not isinstance(outcome_values, list):
            raise ValueError("life-development outcome descriptor is malformed")
        outcomes: list[LifeDevelopmentReadableOutcome] = []
        for item in outcome_values:
            if not isinstance(item, dict) or not isinstance(item.get("descriptor"), dict):
                raise ValueError("life-development outcome descriptor is malformed")
            descriptor = OutcomeCandidateDescriptor.model_validate_json(
                json.dumps(
                    item["descriptor"],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                )
            )
            if descriptor.content_ref is None or descriptor.content_payload_hash is None:
                raise ValueError("life-development outcome has no readable sidecar binding")
            text = self._read_bound_text(
                {
                    "content_ref": descriptor.content_ref,
                    "content_payload_hash": descriptor.content_payload_hash,
                }
            )
            if descriptor.result_contract in WORLD_CONSEQUENCE_CONTRACTS:
                from .occurrence_result_content_runtime import read_world_consequence_candidate

                text = read_world_consequence_candidate(
                    content_store=self._store, candidate=descriptor,
                ).text
            outcomes.append(
                LifeDevelopmentReadableOutcome(
                    descriptor=descriptor,
                    text=text,
                    visual_evidence=(
                        LifeDevelopmentVisualEvidenceDraft.model_validate_json(
                            json.dumps(
                                item["visual_evidence"],
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            )
                        )
                        if item.get("visual_evidence") is not None
                        else None
                    ),
                )
            )
        return tuple(outcomes)

    def read_active_occurrence(
        self,
        *,
        occurrence_id: str,
        expected_cursor: ProjectionCursor,
        actor_ref: str,
        viewer_privacy_ceiling: PrivacyClass,
        max_premise_characters: int = 480,
    ) -> ActiveWorldOccurrenceContextItem | None:
        """Read only the established premise of one active occurrence.

        A proposal may contain several possible outcomes, provisional people
        and long-lived directions. None of those are current facts. This
        method therefore verifies the proposal/commit/activation chain and
        returns only its source-reviewed premise plus the active coordinates.
        Any missing or substituted authority makes the item unavailable.
        """

        try:
            return self._read_active_occurrence(
                occurrence_id=occurrence_id,
                expected_cursor=expected_cursor,
                actor_ref=actor_ref,
                viewer_privacy_ceiling=viewer_privacy_ceiling,
                max_premise_characters=max_premise_characters,
            )
        except Exception:
            # This reader feeds optional foreground Context. Corrupt, legacy or
            # temporarily unavailable sidecar authority must not take down an
            # otherwise answerable user turn.
            return None

    def _read_active_occurrence(
        self,
        *,
        occurrence_id: str,
        expected_cursor: ProjectionCursor,
        actor_ref: str,
        viewer_privacy_ceiling: PrivacyClass,
        max_premise_characters: int,
    ) -> ActiveWorldOccurrenceContextItem | None:
        if not 1 <= max_premise_characters <= 480:
            raise ValueError("active occurrence premise budget is invalid")
        projection = self._ledger.project()
        if (
            projection.world_revision != expected_cursor.world_revision
            or projection.deliberation_revision != expected_cursor.deliberation_revision
            or projection.ledger_sequence != expected_cursor.ledger_sequence
        ):
            return None
        occurrence = next(
            (item for item in projection.world_occurrences if item.occurrence_id == occurrence_id),
            None,
        )
        privacy_rank = {
            "public": 0,
            "shareable": 1,
            "personal": 2,
            "private": 3,
            "withhold": 4,
        }
        if (
            occurrence is None
            or occurrence.status != "active"
            or occurrence.activated_at is None
            or actor_ref not in occurrence.participant_refs
            or occurrence.visibility == "withhold"
            or privacy_rank[occurrence.visibility] > privacy_rank[viewer_privacy_ceiling]
        ):
            return None
        from .event_detail_contract import execution_authorities, activity_execution_plan, activity_execution_is_current
        for authority, proof in execution_authorities(occurrence, self._store):
            plan = activity_execution_plan(projection, occurrence, authority.source_event_ref, proof)
            if not activity_execution_is_current(plan, authority, projection=projection, occurrence=occurrence, world_id=projection.world_id):
                return None
        committed = {item.event_id: item for item in projection.committed_world_event_refs}

        def exact_event(event_ref: str, event_type: str):
            authority = committed.get(event_ref)
            located = self._ledger.lookup_event_commit(event_ref)
            if (
                authority is None
                or authority.event_type != event_type
                or located is None
                or located[0].event_type != event_type
                or located[0].payload_hash != authority.payload_hash
                or located[0].logical_time != authority.logical_time
                or located[0].event_id not in located[1].event_ids
                or located[1].world_revision < authority.world_revision
                or located[1].ledger_sequence > expected_cursor.ledger_sequence
                or authority.world_revision > expected_cursor.world_revision
            ):
                raise ValueError("active occurrence authority is not exact")
            return authority, located[0], located[1]

        proposal_located = self._ledger.lookup_event_commit(occurrence.trigger_ref)
        if (proposal_located is not None
                and proposal_located[0].source == "world-outlook-execution.1"
                and proposal_located[0].payload().get("central_authorship", {}).get("event_detail_origin")):
            return self._read_active_event_detail(
                occurrence=occurrence, proposal_located=proposal_located,
                projection=projection, actor_ref=actor_ref,
                max_premise_characters=max_premise_characters,
            )
        if (
            proposal_located is None
            or proposal_located[0].event_type != "ProposalRecorded"
            or proposal_located[0].source != "world-v2:life-development"
            or proposal_located[0].event_id not in proposal_located[1].event_ids
            or proposal_located[1].ledger_sequence > expected_cursor.ledger_sequence
            or proposal_located[1].world_revision > expected_cursor.world_revision
        ):
            return None
        proposal_event, proposal_commit = proposal_located
        proposal = proposal_event.payload()
        possibility = proposal.get("possibility_authority")
        version = proposal.get("possibility_authority_version")
        if (
            proposal.get("proposal_kind") != "life_development"
            or proposal.get("effect_kind") != "world_occurrence"
            or proposal.get("effect_ref") != occurrence.occurrence_id
            or version
            not in {
                "life-development-possibility.4",
                "life-development-possibility.5",
                "life-development-possibility.6",
                "life-development-possibility.7",
                "life-development-possibility.8",
            }
            or not isinstance(possibility, dict)
            or proposal.get("possibility_authority_hash") != _digest(possibility)
            or possibility.get("authored_subject_ref") != actor_ref
            or possibility.get("location_ref") != occurrence.location_ref
            or possibility.get("privacy_class") != occurrence.visibility
        ):
            return None
        entity_refs = possibility.get("entity_refs")
        if (
            not isinstance(entity_refs, list)
            or any(not isinstance(item, str) for item in entity_refs)
            or occurrence.participant_refs != (actor_ref, *entity_refs)
        ):
            return None
        self._validate_active_source_closure(
            proposal=proposal,
            possibility_version=version,
            proposal_event=proposal_event,
        )

        occurrence_events = []
        for event_ref in proposal_commit.event_ids:
            authority = committed.get(event_ref)
            if authority is None or authority.event_type != "WorldOccurrenceCommitted":
                continue
            _, candidate, _ = exact_event(
                event_ref,
                "WorldOccurrenceCommitted",
            )
            payload = WorldOccurrenceCommittedPayload.model_validate_json(candidate.payload_json)
            if payload.occurrence.occurrence_id == occurrence.occurrence_id:
                occurrence_events.append((authority, candidate, payload))
        if len(occurrence_events) != 1:
            return None
        occurrence_ref, occurrence_event, occurrence_payload = occurrence_events[0]
        if (
            occurrence_event.causation_id != proposal_event.event_id
            or occurrence_payload.occurrence.trigger_ref != proposal_event.event_id
        ):
            return None

        activation_events = []
        for authority in projection.committed_world_event_refs:
            if (
                authority.event_type != "WorldOccurrenceActivated"
                or authority.logical_time != occurrence.activated_at
            ):
                continue
            _, candidate, _ = exact_event(
                authority.event_id,
                "WorldOccurrenceActivated",
            )
            payload = WorldOccurrenceActivatedPayload.model_validate_json(candidate.payload_json)
            if payload.occurrence_id == occurrence.occurrence_id:
                activation_events.append((authority, payload))
        if len(activation_events) != 1:
            return None
        activation_ref, activation = activation_events[0]
        expected_active = occurrence_payload.occurrence.model_copy(
            update={
                "entity_revision": 2,
                "status": "active",
                "activated_at": activation.activated_at,
                "satisfied_precondition_refs": (activation.satisfied_precondition_refs),
            }
        )
        if activation.expected_entity_revision != 1 or expected_active != occurrence:
            return None

        premise_descriptor = possibility.get("premise")
        bindings = proposal.get("content_bindings")
        if (
            not isinstance(premise_descriptor, dict)
            or not isinstance(bindings, list)
            or not isinstance(premise_descriptor.get("claim_refs"), list)
            or not premise_descriptor["claim_refs"]
        ):
            return None
        content_ref = premise_descriptor.get("content_ref")
        content_payload_hash = premise_descriptor.get("content_payload_hash")
        if (
            not isinstance(content_ref, str)
            or not isinstance(content_payload_hash, str)
            or len(content_payload_hash) != 64
        ):
            return None
        matching_bindings = tuple(
            item
            for item in bindings
            if isinstance(item, dict)
            and item.get("role") == "premise"
            and item.get("content_ref") == content_ref
            and item.get("content_payload_hash") == content_payload_hash
        )
        roles = tuple(item.get("role") for item in bindings if isinstance(item, dict))
        refs = tuple(item.get("content_ref") for item in bindings if isinstance(item, dict))
        if (
            len(matching_bindings) != 1
            or len(roles) != len(bindings)
            or len(roles) != len(set(roles))
            or len(refs) != len(set(refs))
        ):
            return None
        stored = self._store.read_exact(content_ref=content_ref)
        if (
            stored is None
            or stored.content_kind != "outcome_candidate"
            or stored.content_payload_hash != content_payload_hash
            or not stored.text
        ):
            return None
        text = stored.text[:max_premise_characters]
        return ActiveWorldOccurrenceContextItem(
            occurrence_id=occurrence.occurrence_id,
            occurrence_entity_revision=occurrence.entity_revision,
            participant_refs=occurrence.participant_refs,
            location_ref=occurrence.location_ref,
            time_window=occurrence.time_window,
            activated_at=occurrence.activated_at,
            premise=ActiveWorldOccurrencePremise(
                content_ref=content_ref,
                content_payload_hash=content_payload_hash,
                text=text,
                truncated=text != stored.text,
            ),
            privacy_class=occurrence.visibility,
            proposal_source=ActiveWorldOccurrenceProposalBinding(
                authority_event_ref=proposal_event.event_id,
                authority_ledger_sequence=proposal_commit.ledger_sequence,
                authority_payload_hash=proposal_event.payload_hash,
            ),
            source_bindings=(
                WorldLifeSourceBinding(
                    authority_event_ref=occurrence_ref.event_id,
                    authority_world_revision=occurrence_ref.world_revision,
                    authority_payload_hash=occurrence_ref.payload_hash,
                ),
                WorldLifeSourceBinding(
                    authority_event_ref=activation_ref.event_id,
                    authority_world_revision=activation_ref.world_revision,
                    authority_payload_hash=activation_ref.payload_hash,
                ),
            ),
        )

    def _read_active_event_detail(
        self, *, occurrence, proposal_located, projection, actor_ref, max_premise_characters,
    ) -> ActiveWorldOccurrenceContextItem | None:
        """Expose only a released, reviewed event phase as an active premise."""
        from .event_detail_runtime import read_accepted_detail_program
        from .life_content_store import life_content_payload_hash
        from .life_events import WorldOccurrenceActivatedPayload, WorldOccurrenceCommittedPayload
        from .world_consequence_contract import WorldConsequenceV2

        proposal, proposal_commit = proposal_located
        committed = {ref.event_id: ref for ref in projection.committed_world_event_refs}
        if (proposal.event_id not in proposal_commit.event_ids
                or proposal_commit.ledger_sequence > projection.ledger_sequence):
            return None
        payload = proposal.payload()
        origin = payload["central_authorship"]["event_detail_origin"]
        parent = next((item for item in projection.world_occurrences
                       if item.trigger_ref == origin.get("proposal_event_ref")
                       and item.event_detail_program is not None), None)
        if parent is None:
            return None
        draft, index = read_accepted_detail_program(
            ledger=self._ledger, content_store=self._store,
            projection=projection, occurrence=parent,
        )
        phase = origin.get("phase")
        if (not isinstance(phase, int) or isinstance(phase, bool)
                or not 0 <= phase < index.step_count
                or origin.get("program_hash") != index.program_hash
                or origin.get("source_event_ref") != index.capability.source_event_ref):
            return None
        step = draft.event_details[phase]
        due = index.capability.starts_at + timedelta(seconds=step.after_seconds)
        source = next((item for item in projection.world_occurrences
                       if item.occurrence_id == index.capability.entity_ref), None)
        source_still_authorized = bool(source and (
            (source.status == "active" and source.entity_revision == index.capability.entity_revision)
            or (source.status == "settled" and source.entity_revision > index.capability.entity_revision
                and source.activated_at == index.capability.starts_at
                and source.settled_at is not None and source.settled_at < index.capability.ends_at
                and source.event_detail_program == index)
        ))
        if (origin.get("due_at") != due.isoformat() or due > projection.logical_time
                or not source_still_authorized
                or actor_ref not in source.participant_refs):
            return None
        if step.outcome_index is not None and (
            parent.status != "settled" or parent.settled_outcome_ref != parent.candidate_outcome_refs[step.outcome_index]
        ):
            return None
        script = payload.get("script", {})
        privacy_rank = {name: rank for rank, name in enumerate(
            ("public", "shareable", "personal", "private", "withhold"))}
        if (script.get("kind") != "environment" or script.get("text") != step.text
                or payload.get("occurrence_id") != occurrence.occurrence_id
                or occurrence.participant_refs != (actor_ref,)
                or occurrence.activation_authority != "world_outlook"
                or script.get("privacy_class") != occurrence.visibility
                or privacy_rank[occurrence.visibility] < max(
                    privacy_rank[index.capability.privacy_class],
                    privacy_rank[draft.privacy_class], privacy_rank[parent.visibility])
                or occurrence.time_window.closes_at != occurrence.activated_at + timedelta(minutes=1)
                or occurrence.time_window.closes_at > index.capability.ends_at):
            return None
        occurrence_ref = next((ref for ref in reversed(projection.committed_world_event_refs)
                               if ref.logical_time == occurrence.activated_at
                               if ref.event_type == "WorldOccurrenceCommitted"
                               and (located := self._ledger.lookup_event_commit(ref.event_id)) is not None
                               and located[0].payload().get("occurrence", {}).get("occurrence_id") == occurrence.occurrence_id), None)
        if occurrence_ref is None:
            return None
        committed_event = self._ledger.lookup_event_commit(occurrence_ref.event_id)
        if committed_event is None or committed_event[0].payload_hash != occurrence_ref.payload_hash:
            return None
        committed_payload = WorldOccurrenceCommittedPayload.model_validate_json(committed_event[0].payload_json)
        original = committed_payload.occurrence
        if (original.occurrence_id != occurrence.occurrence_id
                or original.trigger_ref != proposal.event_id
                or original.entity_revision != 1
                or original.visibility != occurrence.visibility):
            return None
        activation_ref = committed.get("event:activate:" + occurrence.occurrence_id)
        if activation_ref is None:
            return None
        activated_event = self._ledger.lookup_event_commit(activation_ref.event_id)
        if activated_event is None or activated_event[0].payload_hash != activation_ref.payload_hash:
            return None
        activation = WorldOccurrenceActivatedPayload.model_validate_json(activated_event[0].payload_json)
        if (activation.expected_entity_revision != 1
                or original.model_copy(update={"entity_revision": 2, "status": "active",
                    "activated_at": activation.activated_at,
                    "satisfied_precondition_refs": activation.satisfied_precondition_refs}) != occurrence):
            return None
        if len(occurrence.candidate_outcomes) != 1:
            return None
        candidate = occurrence.candidate_outcomes[0]
        stored = self._store.read_exact(content_ref=candidate.content_ref)
        consequence = WorldConsequenceV2.model_validate_json(stored.text) if stored is not None else None
        if (stored is None or stored.content_kind != "outcome_candidate"
                or stored.content_payload_hash != candidate.content_payload_hash
                or life_content_payload_hash(stored.text) != stored.content_payload_hash
                or consequence.contract != "world-consequence.2"
                or consequence.environment_text != step.text
                or consequence.world_planning is not None
                or consequence.story_navigation is not None):
            return None
        text = step.text[:max_premise_characters]
        return ActiveWorldOccurrenceContextItem(
            occurrence_id=occurrence.occurrence_id, occurrence_entity_revision=occurrence.entity_revision,
            participant_refs=occurrence.participant_refs, location_ref=occurrence.location_ref,
            time_window=occurrence.time_window, activated_at=occurrence.activated_at,
            premise=ActiveWorldOccurrencePremise(content_ref=candidate.content_ref,
                content_payload_hash=candidate.content_payload_hash, text=text, truncated=text != step.text),
            participation_scope="external_event_not_character_attendance_or_presence",
            privacy_class=occurrence.visibility,
            proposal_source=ActiveWorldOccurrenceProposalBinding(
                authority_event_ref=proposal.event_id, authority_ledger_sequence=proposal_commit.ledger_sequence,
                authority_payload_hash=proposal.payload_hash),
            source_bindings=(
                WorldLifeSourceBinding(authority_event_ref=occurrence_ref.event_id,
                    authority_world_revision=occurrence_ref.world_revision,
                    authority_payload_hash=occurrence_ref.payload_hash),
                WorldLifeSourceBinding(authority_event_ref=activation_ref.event_id,
                    authority_world_revision=activation_ref.world_revision,
                    authority_payload_hash=activation_ref.payload_hash),
            ),
        )

    @staticmethod
    def _validate_active_source_closure(
        *,
        proposal: dict[str, object],
        possibility_version: object,
        proposal_event: WorldEvent,
    ) -> None:
        review = proposal.get("world_author_source_closure_review")
        review_deliberation = proposal.get("world_author_source_closure_deliberation")
        author_deliberation = proposal.get("world_author_deliberation")
        if (
            not isinstance(review, dict)
            or not isinstance(review_deliberation, dict)
            or not isinstance(author_deliberation, dict)
        ):
            raise ValueError("active occurrence has no source-closure authority")
        parsed = LifeDevelopmentSourceClosureReview.model_validate(review)
        if (
            parsed.decision != "supported"
            or parsed.unsupported_claim_ids
            or parsed.undeclared_fact_fragments
            or parsed.undeclared_fact_paths
            or parsed.typed_location_conflicts
            or proposal.get("world_author_source_closure_review_hash") != _digest(review)
            or proposal.get("world_author_source_closure_deliberation_hash")
            != _digest(review_deliberation)
            or review_deliberation.get("role") != "world_author_source_reviewer"
            or review_deliberation.get("capsule_id") != author_deliberation.get("capsule_id")
            or review_deliberation.get("context_cursor")
            != author_deliberation.get("context_cursor")
            or review_deliberation.get("capability_manifest")
            != author_deliberation.get("capability_manifest")
        ):
            raise ValueError("active occurrence source closure is unsupported")
        raw_output_hash = proposal.get("world_author_raw_output_hash")
        manifest_hash = proposal.get("capability_manifest_hash")
        if not isinstance(raw_output_hash, str) or not isinstance(
            manifest_hash,
            str,
        ):
            raise ValueError("active occurrence review subject hashes are missing")
        legacy_subject = legacy_source_review_subject_hash(
            world_author_raw_output_hash=raw_output_hash,
            capability_manifest_hash=manifest_hash,
        )
        request_hashes = review_deliberation.get("request_hashes")
        review_cursor = review_deliberation.get("context_cursor")
        trigger_id = proposal.get("trigger_id")
        current_subject: str | None = None
        if (
            isinstance(request_hashes, list)
            and request_hashes
            and all(isinstance(item, str) for item in request_hashes)
            and isinstance(review_cursor, dict)
            and isinstance(trigger_id, str)
        ):
            current_subject = current_source_review_subject_hash(
                evidence_packet_contract=proposal.get(
                    "world_author_source_closure_evidence_packet_contract",
                    GENERAL_EVIDENCE_PACKET_CONTRACT,
                ),
                review_request_hashes=tuple(request_hashes),
                world_author_raw_output_hash=raw_output_hash,
                capability_manifest_hash=manifest_hash,
                context_cursor=review_cursor,
                wake_event_ref=trigger_id,
                wake_world_id=proposal_event.world_id,
                wake_logical_time=proposal_event.logical_time.isoformat(),
            )
        expected_source_subject = (
            current_subject
            if possibility_version
            in {
                "life-development-possibility.6",
                "life-development-possibility.7",
                "life-development-possibility.8",
            }
            else legacy_subject
        )
        if (
            expected_source_subject is None
            or review_deliberation.get("decision_subject_hash") != expected_source_subject
        ):
            raise ValueError("active occurrence source closure changed subject")
        if possibility_version not in {
            "life-development-possibility.5",
            "life-development-possibility.6",
            "life-development-possibility.7",
            "life-development-possibility.8",
        }:
            return
        novel_review = proposal.get("world_author_novel_origin_review")
        novel_deliberation = proposal.get("world_author_novel_origin_deliberation")
        if not isinstance(novel_review, dict) or not isinstance(novel_deliberation, dict):
            raise ValueError("active occurrence has no novel-origin authority")
        review_type = (
            LifeDevelopmentWorldConsequenceReview
            if possibility_version == "life-development-possibility.8"
            else LifeDevelopmentNovelOriginReview
        )
        parsed_novel = review_type.model_validate(novel_review)
        if (
            parsed_novel.decision != "supported"
            or parsed_novel.unsupported_claims
            or parsed_novel.unsupported_provisional_npcs
            or parsed_novel.unsupported_provisional_places
            or parsed_novel.unsupported_outcome_prerequisites
            or parsed_novel.unsupported_objective_transitions
            or parsed_novel.unsupported_dynamic_life_directions
            or parsed_novel.undeclared_premise_fragments
            or proposal.get("world_author_novel_origin_review_hash") != _digest(novel_review)
            or proposal.get("world_author_novel_origin_deliberation_hash")
            != _digest(novel_deliberation)
        ):
            raise ValueError("active occurrence novel origin is unsupported")
        legacy_novel_subjects = legacy_novel_origin_review_subject_hashes(
            world_author_raw_output_hash=raw_output_hash,
            capability_manifest_hash=manifest_hash,
        )
        novel_request_hashes = novel_deliberation.get("request_hashes")
        novel_cursor = novel_deliberation.get("context_cursor")
        current_novel_subject: str | None = None
        if (
            isinstance(novel_request_hashes, list)
            and novel_request_hashes
            and all(isinstance(item, str) for item in novel_request_hashes)
            and isinstance(novel_cursor, dict)
            and isinstance(trigger_id, str)
        ):
            current_novel_subject = current_novel_origin_review_subject_hash(
                evidence_packet_contract=proposal.get(
                    "world_author_novel_origin_evidence_packet_contract",
                    PREVIOUS_NOVEL_EVIDENCE_PACKET_CONTRACT,
                ),
                review_request_hashes=tuple(novel_request_hashes),
                world_author_raw_output_hash=raw_output_hash,
                capability_manifest_hash=manifest_hash,
                context_cursor=novel_cursor,
                wake_event_ref=trigger_id,
                wake_world_id=proposal_event.world_id,
                wake_logical_time=proposal_event.logical_time.isoformat(),
            )
        expected_novel_subjects = (
            {current_novel_subject}
            if possibility_version
            in {
                "life-development-possibility.6",
                "life-development-possibility.7",
                "life-development-possibility.8",
            }
            and current_novel_subject is not None
            else legacy_novel_subjects
        )
        if novel_deliberation.get("decision_subject_hash") not in expected_novel_subjects:
            raise ValueError("active occurrence novel origin changed subject")

    def _read_bound_text(self, descriptor: dict[str, object]) -> str:
        content_ref = descriptor.get("content_ref")
        expected_hash = descriptor.get("content_payload_hash")
        if not isinstance(content_ref, str) or not isinstance(expected_hash, str):
            raise ValueError("life-development content descriptor is malformed")
        stored = self._store.read_exact(content_ref=content_ref)
        if stored is None or stored.content_payload_hash != expected_hash:
            raise ValueError("life-development content sidecar is unavailable")
        return stored.text


class LifeDevelopmentRuntime:
    """One deep entry point from exact wake to an admitted life possibility."""

    def __init__(
        self,
        *,
        ledger,
        content_store: ImmutableLifeContentStore,
        world_author: LifeDevelopmentModel,
        world_author_source_rewriter: LifeDevelopmentModel | None = None,
        world_author_transport: Literal["auto", "json_object"] = "auto",
        world_author_cache_stable_prefix: bool = False,
        character_interior: CharacterInterior,
        source_closure_reviewer: LifeDevelopmentModel | None = None,
        capsule_compiler: LifeContextCapsuleCompiler,
        capability_manifest_compiler: LifeDevelopmentCapabilityManifestCompiler,
        owner_actor_ref: str,
        novel_origin_critic: LifeDevelopmentModel | None = None,
        world_outlook=None,
        actor: str = "worker:world-v2:life-development",
    ) -> None:
        if not owner_actor_ref or not actor:
            raise ValueError("Life Development requires owner and actor identities")
        if world_author_transport not in {"auto", "json_object"}:
            raise ValueError("world author transport must be auto or json_object")
        if world_author_transport == "json_object":
            origin = getattr(world_author, "authority_origin", world_author)
            if not all(callable(getattr(model, "complete_json", None)) for model in (world_author, origin)):
                raise TypeError("explicit World author JSON transport requires complete_json")
        self._ledger = ledger
        self._store = content_store
        self._world_outlook = world_outlook
        self._world_author = world_author
        self._world_author_transport = world_author_transport
        if type(world_author_cache_stable_prefix) is not bool:
            raise TypeError("World author cache prefix flag must be a boolean")
        self._world_author_cache_stable_prefix = world_author_cache_stable_prefix
        self._world_author_source_rewriter = (
            world_author_source_rewriter
            if world_author_source_rewriter is not None
            else world_author
        )
        self._character_interior = character_interior
        self._source_closure_reviewer = source_closure_reviewer
        self._novel_origin_critic = (
            novel_origin_critic if novel_origin_critic is not None else source_closure_reviewer
        )
        self._source_closure_reviewer_is_independent = (
            source_closure_reviewer is not None
            and life_development_reviewer_is_independent(
                author=world_author,
                reviewer=source_closure_reviewer,
            )
            and life_development_reviewer_is_independent(
                author=self._world_author_source_rewriter,
                reviewer=source_closure_reviewer,
            )
        )
        self._novel_origin_critic_is_independent = (
            self._novel_origin_critic is not None
            and life_development_reviewer_is_independent(
                author=world_author,
                reviewer=self._novel_origin_critic,
            )
            and life_development_reviewer_is_independent(
                author=self._world_author_source_rewriter,
                reviewer=self._novel_origin_critic,
            )
        )
        self._capsule_compiler = capsule_compiler
        self._manifest_compiler = capability_manifest_compiler
        self._owner = owner_actor_ref
        self._actor = actor
        self._world_author_model = (
            str(getattr(world_author, "model", "")).strip() or type(world_author).__name__
        )
        self._world_author_source_rewriter_model = (
            str(getattr(self._world_author_source_rewriter, "model", "")).strip()
            or type(self._world_author_source_rewriter).__name__
        )
        self._source_closure_reviewer_model_id = (
            (
                str(getattr(source_closure_reviewer, "model", "")).strip()
                or type(source_closure_reviewer).__name__
            )
            if source_closure_reviewer is not None
            else "unavailable:life-source-closure"
        )
        self._novel_origin_critic_model_id = (
            (
                str(getattr(self._novel_origin_critic, "model", "")).strip()
                or type(self._novel_origin_critic).__name__
            )
            if self._novel_origin_critic is not None
            else "unavailable:life-novel-origin"
        )

    async def prepare_outlook_once(self, *, wake_event_ref: str):
        if self._world_outlook is None:
            return {"status": "disabled"}
        state = self._ledger.project()
        view = await read_life_source(self._ledger, self._world_outlook.view, projection=state)
        if not view["needs_revision"]:
            return {"status": "unchanged"}
        next_prep = getattr(self._world_outlook, "next_preparation_due", None)
        if callable(next_prep):
            prep_due = next_prep(projection=state, view=view)
            if prep_due is not None and prep_due > state.logical_time:
                return {"status": "unchanged"}
        located = self._ledger.lookup_event_commit(wake_event_ref)
        if located is None or located[0].event_type != "ClockAdvanced":
            return {"status": "rejected", "failure_code": "outlook_requires_committed_clock"}
        pinned = await read_life_source(self._ledger, self._compile_pinned, projection=state, wake=located[0])
        if isinstance(pinned, LifeDevelopmentResult):
            return {"status": "technical_failure", "failure_code": pinned.reason_code}
        _capsule, _cursor_value, context, manifest = pinned
        profile = background_context_profile_for_purpose(
            "world_consequence_draft"
            if manifest.outcome_contract == "world-consequence.2"
            else "life_development_draft"
        )
        return await self._world_outlook.refresh(
            projection=state,
            context=slice_background_capsule_context(context, profile), manifest=manifest,
            history_trigger_ref=_capsule.trigger_ref,
            history_query_context=context,
        )

    def _resolve_occasion_draw(
        self,
        *,
        wake: WorldEvent,
        manifest: LifeDevelopmentCapabilityManifest,
    ) -> str:
        return draw_life_development_opportunity(
            catalog_hash=manifest.manifest_hash,
            wake_event_ref=wake.event_id,
        )

    def discretionary_consequence_cooldown_active(self, projection=None) -> bool:
        raw = os.environ.get("WORLD_V2_LIFE_DEVELOPMENT_MIN_INTERVAL_SECONDS", "").strip()
        if not raw:
            return False
        try:
            min_interval = int(raw)
        except ValueError:
            return False
        if min_interval <= 0:
            return False
        state = projection if projection is not None else self._ledger.project()
        candidates = [
            ref.logical_time
            for ref in reversed(state.committed_world_event_refs)
            if ref.event_id.startswith("event:life-development:")
            and ref.logical_time is not None
        ]
        last_author_time = getattr(self, "_last_author_logical_time", None)
        if last_author_time is not None:
            candidates.append(last_author_time)
        if not candidates:
            return False
        return state.logical_time < max(candidates) + timedelta(seconds=min_interval)

    def pending_completed_activity_ref(self, *, after_world_revision: int | None = None) -> str | None:
        """Latest completed attempt, without reviving a historical backlog."""
        from .completed_activity_consequence import read_completed_activity_consequence

        state = self._ledger.project()
        if self.discretionary_consequence_cooldown_active(state):
            return None
        for plan in sorted(
            (item for item in state.plans if item.owner_actor_ref == self._owner
             and item.status == "completed" and item.authority_origin is not None),
            key=lambda item: (item.authority_origin.accepted_world_revision, item.plan_id),
            reverse=True,
        ):
            origin = plan.authority_origin
            if after_world_revision is not None and origin.accepted_world_revision <= after_world_revision:
                continue
            # Queue membership is not a new use of the original intention.
            # Keep full source verification for genuinely unprocessed work.
            proposal_id = self._completed_activity_proposal_id(origin.accepted_event_ref)
            if self._ledger.lookup_event_commit("event:life-development:proposal:" + _digest(proposal_id)):
                return None
            source = read_completed_activity_consequence(
                ledger=self._ledger, pinned_state=state, actor_ref=self._owner,
                completion_event_ref=origin.accepted_event_ref,
            )
            # Missing/withheld authority for the latest completion must not
            # silently substitute an older activity as today's opportunity.
            if source is None:
                return None
            if os.environ.get("WORLD_V2_LIFE_DEVELOPMENT_MIN_INTERVAL_SECONDS", "").strip():
                active_proposal_id = self._active_attempt_proposal_id(
                    source.execution_binding.source_event_ref
                )
                if self._ledger.lookup_event_commit(
                    "event:life-development:proposal:" + _digest(active_proposal_id)
                ):
                    return None
            return origin.accepted_event_ref
        return None

    def _completed_activity_proposal_id(self, event_ref: str) -> str:
        from .completed_activity_consequence import completed_activity_proposal_id
        return completed_activity_proposal_id(
            world_id=self._ledger.world_id, completion_event_ref=event_ref,
        )

    def pending_active_attempt_ref(self, *, after_world_revision: int | None = None) -> str | None:
        """One latest readable unprocessed active head, within the existing retry schedule."""
        from .active_attempt_consequence import read_active_attempt_consequence

        state = self._ledger.project()
        if self.discretionary_consequence_cooldown_active(state):
            return None
        clock = max(
            (ref for ref in state.committed_world_event_refs if ref.event_type == "ClockAdvanced"),
            key=lambda ref: ref.world_revision, default=None,
        )
        if clock is None:
            return None
        for plan in sorted(
            (item for item in state.plans if item.owner_actor_ref == self._owner
             and item.status == "active" and item.authority_origin is not None),
            key=lambda item: (item.authority_origin.accepted_world_revision, item.plan_id),
            reverse=True,
        ):
            origin = plan.authority_origin
            if after_world_revision is not None and origin.accepted_world_revision <= after_world_revision:
                continue
            # Queue membership is not a new use of the original intention.
            # Keep full source verification for genuinely unprocessed work.
            proposal_id = self._active_attempt_proposal_id(origin.accepted_event_ref)
            if self._ledger.lookup_event_commit("event:life-development:proposal:" + _digest(proposal_id)):
                continue
            source = read_active_attempt_consequence(
                ledger=self._ledger, content_store=self._store,
                pinned_state=state, actor_ref=self._owner,
                execution_event_ref=origin.accepted_event_ref, clock_event_ref=clock.event_id,
                intention_reader_version=CURRENT_EXECUTION_INTENTION_SOURCES_VERSION,
            )
            if source is None:
                continue
            return origin.accepted_event_ref
        return None

    def _active_attempt_proposal_id(self, event_ref: str) -> str:
        return "proposal:life-development:" + _digest({
            "world_id": self._ledger.world_id, "active_attempt_event_ref": event_ref,
        })

    def pending_world_event_detail_ref(self, *, after_world_revision=None, required_planning_only=False,
                                       excluded_refs=frozenset()):
        refs = self.pending_world_event_detail_refs(after_world_revision=after_world_revision,
            required_planning_only=required_planning_only, excluded_refs=excluded_refs, limit=1)
        return refs[0] if refs else None

    def pending_world_event_detail_refs(self, *, after_world_revision=None, required_planning_only=False,
                                        excluded_refs=frozenset(), limit=8, projection=None):
        if self._world_outlook is None:
            return ()
        state = projection if projection is not None else self._ledger.project()
        if not required_planning_only and self.discretionary_consequence_cooldown_active(state):
            return ()
        found = []
        for occurrence in reversed(state.world_occurrences):
            if (occurrence.status != "active" or self._owner not in occurrence.participant_refs
                    or occurrence.time_window.closes_at <= state.logical_time
                    or occurrence.event_detail_program is not None):
                continue
            proposal = self._ledger.lookup_event_commit(occurrence.trigger_ref)
            if proposal is None or proposal[0].source != "world-outlook-execution.1":
                continue
            value = proposal[0].payload()
            if not value.get("script", {}).get("prepare_details") or value.get("central_authorship", {}).get("event_detail_origin"):
                continue
            is_required_course = (value.get("central_authorship", {}).get("planning_instance_origin", {})
                                  .get("planning_contract") == "world-planning.3")
            if required_planning_only and not is_required_course:
                continue
            source = "event:activate:" + occurrence.occurrence_id
            if source in excluded_refs:
                continue
            located = self._ledger.lookup_event_commit(source)
            if located is None:
                continue
            # This is scheduling freshness at a complete projection boundary,
            # not source authority; advance_once still validates the exact event.
            if after_world_revision is not None and located[1].world_revision <= after_world_revision:
                continue
            proposal_id = self._event_detail_proposal_id(source)
            if self._ledger.lookup_event_commit("event:life-development:proposal:" + _digest(proposal_id)) is None:
                found.append(source)
                if len(found) >= limit:
                    break
        return tuple(found)

    def _event_detail_proposal_id(self, event_ref):
        return "proposal:life-development:" + _digest({"world_id": self._ledger.world_id, "event_detail_source_ref": event_ref})

    async def advance_world_event_detail_once(self, *, event_ref, wake_event_ref, trace_id, correlation_id):
        return await self.advance_once(event_detail_source_ref=event_ref, wake_event_ref=wake_event_ref,
                                       trace_id=trace_id, correlation_id=correlation_id)

    async def advance_active_attempt_once(
        self, *, execution_event_ref: str, wake_event_ref: str,
        trace_id: str, correlation_id: str,
    ) -> LifeDevelopmentResult:
        return await self.advance_once(
            wake_event_ref=wake_event_ref, trace_id=trace_id, correlation_id=correlation_id,
            active_attempt_event_ref=execution_event_ref,
        )

    async def advance_completed_activity_once(
        self, *, completion_event_ref: str, wake_event_ref: str,
        trace_id: str, correlation_id: str,
    ) -> LifeDevelopmentResult:
        return await self.advance_once(
            wake_event_ref=wake_event_ref, trace_id=trace_id, correlation_id=correlation_id,
            completed_activity_event_ref=completion_event_ref,
        )

    async def advance_once(
        self,
        *,
        wake_event_ref: str,
        trace_id: str,
        correlation_id: str,
        completed_activity_event_ref: str | None = None,
        active_attempt_event_ref: str | None = None,
        event_detail_source_ref: str | None = None,
    ) -> LifeDevelopmentResult:
        if sum(value is not None for value in (completed_activity_event_ref, active_attempt_event_ref, event_detail_source_ref)) > 1:
            raise ValueError("a life consequence request can focus on only one lifecycle phase")
        proposal_id = (
            self._completed_activity_proposal_id(completed_activity_event_ref)
            if completed_activity_event_ref else
            self._active_attempt_proposal_id(active_attempt_event_ref)
            if active_attempt_event_ref else self._event_detail_proposal_id(event_detail_source_ref)
            if event_detail_source_ref else "proposal:life-development:" + _digest(
                {"world_id": self._ledger.world_id, "wake_event_ref": wake_event_ref}
            )
        )
        proposal_event_id = "event:life-development:proposal:" + _digest(proposal_id)
        existing = self._ledger.lookup_event_commit(proposal_event_id)
        if existing is not None:
            if active_attempt_event_ref is not None:
                from .active_attempt_consequence import validate_active_attempt_consequence
                from .reducers import _validate_one_life_development_deliberation

                # Recovery returns only an already accepted effect from its
                # original pin. Today's lifecycle/Clock cannot authorize a new
                # effect, nor invalidate the old effect's durable identity.
                try:
                    state = self._ledger.project()
                    payload = existing[0].payload()
                    binding = _validate_one_life_development_deliberation(
                        state, proposal=payload, field="world_author_deliberation",
                        expected_role="world_author",
                    )
                    original = LifeDevelopmentCapabilityManifest.model_validate_json(
                        json.dumps(binding["capability_manifest"])
                    )
                    marker = original.active_attempt_consequence
                    if (original.owner_actor_ref != self._owner or marker is None
                            or marker.execution_binding.source_event_ref != active_attempt_event_ref):
                        raise ValueError("active attempt recovery source differs")
                    stored = self._store.read_exact(content_ref=binding["capability_manifest_content_ref"])
                    if (stored is None or stored.content_payload_hash != binding["capability_manifest_content_hash"]
                            or json.loads(stored.text) != binding["capability_manifest"]):
                        raise ValueError("active attempt recovery manifest unavailable")
                    current_plan = next((item for item in state.plans
                                         if item.plan_id == marker.execution_binding.plan_id), None)
                    if (current_plan is None or current_plan.owner_actor_ref != self._owner
                            or current_plan.privacy_class == "withhold"):
                        raise ValueError("active attempt recovery owner or privacy differs")
                    validate_active_attempt_consequence(
                        ledger=self._ledger, content_store=self._store,
                        pinned_state=self._ledger.project_at(original.pinned_cursor),
                        actor_ref=self._owner, descriptor=marker,
                        intention_reader_version=original.execution_intention_sources_version or "2",
                    )
                except (KeyError, TypeError, ValueError, ConcurrencyConflict):
                    return LifeDevelopmentResult(
                        status="rejected", reason_code="life_development.active_attempt_source_unavailable",
                    )
            if completed_activity_event_ref is not None:
                from .completed_activity_consequence import read_completed_activity_consequence

                # Replaying an effect does not grant another actor access to
                # the completed activity. Apply the same exact owner/privacy
                # boundary before returning the durable result.
                try:
                    completion = read_completed_activity_consequence(
                        ledger=self._ledger, pinned_state=self._ledger.project(),
                        actor_ref=self._owner, completion_event_ref=completed_activity_event_ref,
                    )
                except (TypeError, ValueError, ConcurrencyConflict):
                    completion = None
                if completion is None:
                    return LifeDevelopmentResult(
                        status="rejected", reason_code="life_development.completed_activity_source_unavailable",
                    )
            return self._recovered_result(existing[0])

        from .world_plan_management import accepted_life_response,recover_response
        accepted=accepted_life_response(self._ledger.project(),wake_event_ref,proposal_id)
        if accepted is not None:
            recover_response(ledger=self._ledger,audit=accepted)
            return LifeDevelopmentResult(status="no_op",reason_code="life_development.plan_response_recovered",
                proposal_event_ref=accepted.event_ref)
        projection = self._ledger.project()
        wake = self._exact_wake(projection=projection, wake_event_ref=wake_event_ref)
        if wake is None:
            return LifeDevelopmentResult(
                status="rejected",
                reason_code="life_development.wake_not_exact",
            )
        if completed_activity_event_ref is not None and wake.logical_time != projection.logical_time:
            # A recovered old Clock cannot date a newly discovered completion
            # or its consequences in the past. Wait for a genuine current wake.
            return LifeDevelopmentResult(
                status="stale_prefix",
                reason_code="life_development.completion_requires_current_clock",
            )
        if active_attempt_event_ref is not None:
            from .active_attempt_consequence import read_active_attempt_consequence

            projection = self._ledger.project()
            wake = self._exact_wake(projection=projection, wake_event_ref=wake_event_ref)
            if wake is None or wake.logical_time != projection.logical_time:
                return LifeDevelopmentResult(
                    status="stale_prefix", reason_code="life_development.active_attempt_requires_current_clock",
                )
            try:
                active = read_active_attempt_consequence(
                    ledger=self._ledger, content_store=self._store,
                    pinned_state=projection, actor_ref=self._owner,
                    execution_event_ref=active_attempt_event_ref, clock_event_ref=wake_event_ref,
                    intention_reader_version=CURRENT_EXECUTION_INTENTION_SOURCES_VERSION,
                )
            except (TypeError, ValueError, ConcurrencyConflict):
                active = None
            if active is None:
                return LifeDevelopmentResult(
                    status="rejected", reason_code="life_development.active_attempt_source_unavailable",
                )
        pinned = await read_life_source(self._ledger, self._compile_pinned,
            projection=projection, wake=wake,
            completed_activity_event_ref=completed_activity_event_ref,
            active_attempt_event_ref=active_attempt_event_ref,
            event_detail_source_ref=event_detail_source_ref,
        )
        if isinstance(pinned, LifeDevelopmentResult):
            return pinned
        world_capsule, world_cursor, world_context, world_manifest = pinned
        world_subject_hash = _digest(
            {
                "role": "world_author",
                "wake_event_ref": wake.event_id,
                "world_revision": world_cursor.world_revision,
            }
        )
        occasion_mode: Literal["ordinary", "disturbance"] = "ordinary"

        recovered_world = self._recover_successful_model_run(
            proposal_id=proposal_id,
            role="world_author",
            current_world_revision=projection.world_revision,
            expected_subject_hash=world_subject_hash,
        )
        if recovered_world is None and self._recover_terminal_model_failure(
            proposal_id=proposal_id,
            role="world_author",
            wake_event_ref=wake.event_id,
            current_world_revision=projection.world_revision,
            expected_subject_hash=world_subject_hash,
        ):
            return LifeDevelopmentResult(
                status="technical_failure",
                reason_code="life_development.world_author_unavailable",
            )
        if recovered_world is None:
            if (world_manifest.completed_activity_consequence is None
                    and world_manifest.active_attempt_consequence is None
                    and world_manifest.event_detail_capability is None):
                occasion_draw = self._resolve_occasion_draw(
                    wake=wake, manifest=world_manifest,
                )
                occasion_mode = occasion_mode_for_draw(occasion_draw)
            self._last_author_logical_time = wake.logical_time
            world_run = await self._world_author_draft(
                context=world_context,
                logical_time=wake.logical_time,
                manifest=world_manifest,
                wake_event_ref=wake.event_id,
                occasion_mode=occasion_mode,
            )
            try:
                world_audit = self._record_model_run(
                    proposal_id=proposal_id,
                    role="world_author",
                    run=world_run,
                    wake=wake,
                    capsule=world_capsule,
                    manifest=world_manifest,
                    decision_subject_hash=world_subject_hash,
                    expected_cursor=world_cursor,
                    trace_id=trace_id,
                    correlation_id=correlation_id,
                )
            except ConcurrencyConflict:
                return LifeDevelopmentResult(
                    status="stale_prefix",
                    reason_code="life_development.model_result_prefix_stale",
                )
            if not world_run.succeeded:
                return LifeDevelopmentResult(
                    status="technical_failure",
                    reason_code="life_development.world_author_unavailable",
                )
            draft = world_run.parsed
            raw = world_run.final_raw
            world_repair_ordinal = world_run.repair_ordinal
        else:
            (
                raw,
                world_repair_ordinal,
                world_audit,
                _recovered_world_capsule,
                recovered_manifest,
            ) = recovered_world
            if recovered_manifest is None:
                raise ValueError("recovered World Author audit lacks its manifest")
            try:
                original = self._ledger.project_at(world_audit.context_cursor)
                if (
                    original.world_id != self._ledger.world_id
                    or _cursor(original) != world_audit.context_cursor
                ):
                    raise ValueError("recovered Context projection is not its original prefix")
                query = query_from_projection(
                    original, actor_ref=self._owner, trigger_ref=wake.event_id,
                )
                recover_capsule = getattr(
                    self._capsule_compiler, "compile_for_audit_recovery", None,
                )
                world_capsule = (
                    recover_capsule(query) if callable(recover_capsule)
                    else self._capsule_compiler.compile_for_deliberation(query).capsule
                )
                if (
                    _capsule_cursor(world_capsule) != world_audit.context_cursor
                    or world_capsule.capsule_id != world_audit.capsule_id
                    or world_capsule.snapshot_hash != world_audit.context_snapshot_hash
                    or hashlib.sha256(world_capsule.model_content_json.encode("utf-8")).hexdigest()
                    != world_audit.context_model_content_hash
                ):
                    raise ValueError("reconstructed Context differs from its original audit")
                world_context = compile_life_decision_context(world_capsule)
                aspirations = active_aspiration_advisories(original)
                if aspirations:
                    world_context = {
                        **world_context,
                        "active_aspirations": [item.model_dump(mode="json") for item in aspirations],
                    }
            except (OSError, sqlite3.Error, TypeError, ValueError, ConcurrencyConflict):
                return LifeDevelopmentResult(
                    status="technical_failure",
                    reason_code="life_development.recovered_context_bytes_unavailable",
                )
            # All reviewers and rewrites reuse the original capsule and
            # context bytes, including its original complete ledger cursor.
            world_manifest = recovered_manifest
            world_cursor = world_audit.context_cursor
            draft = parse_world_author_draft(
                raw=raw,
                manifest=world_manifest,
                logical_time=wake.logical_time,
            )
        if (
            not isinstance(
                draft,
                (LifeDevelopmentNoOpDraft, LifeDevelopmentPossibilityDraft),
            )
            or raw is None
        ):
            raise ValueError("validated World Author run has no usable draft")
        if (
            recovered_world is None
            and occasion_mode == "disturbance"
            and isinstance(draft, LifeDevelopmentPossibilityDraft)
        ):
            validate_disturbance_consequence_closure(draft)
        source_closed = await self._source_close_world_author_result(
            proposal_id=proposal_id,
            wake=wake,
            capsule=world_capsule,
            context=world_context,
            context_cursor=world_cursor,
            manifest=world_manifest,
            draft=draft,
            raw=raw,
            repair_ordinal=world_repair_ordinal,
            author_deliberation=world_audit,
            trace_id=trace_id,
            correlation_id=correlation_id,
        )
        if isinstance(source_closed, LifeDevelopmentResult):
            return source_closed
        draft = source_closed.draft
        raw = source_closed.raw
        world_repair_ordinal = source_closed.repair_ordinal
        world_audit = source_closed.author_deliberation
        source_closure_review = source_closed.source_closure_review
        source_closure_audit = source_closed.source_closure_deliberation
        novel_origin_review = source_closed.novel_origin_review
        novel_origin_audit = source_closed.novel_origin_deliberation

        # A model audit advances only Deliberation. The admitted effect may use
        # the original capsule iff no World fact changed in between; it must
        # never relabel these bytes as a decision made from a newer capsule.
        projection = self._ledger.project()
        acceptance_cursor = _cursor(projection)
        if projection.world_revision != world_cursor.world_revision:
            return LifeDevelopmentResult(
                status="stale_prefix",
                reason_code="life_development.world_author_result_stale",
            )
        if isinstance(draft, LifeDevelopmentNoOpDraft):
            proposal = self._proposal_event(
                proposal_event_id=proposal_event_id,
                proposal_id=proposal_id,
                wake=wake,
                context_cursor=world_cursor,
                capsule=world_capsule,
                manifest=world_manifest,
                draft=draft,
                raw=raw,
                repair_ordinal=world_repair_ordinal,
                trace_id=trace_id,
                correlation_id=correlation_id,
                world_author_deliberation=world_audit,
            )
            try:
                self._ledger.commit_at_cursor(
                    (proposal,),
                    expected_cursor=acceptance_cursor,
                    commit_id="commit:life-development:" + _digest(proposal_id),
                )
            except ConcurrencyConflict:
                existing = self._ledger.lookup_event_commit(proposal_event_id)
                if existing is not None:
                    return self._recovered_result(existing[0])
                return LifeDevelopmentResult(
                    status="stale_prefix",
                    reason_code="life_development.acceptance_prefix_stale",
                )
            return LifeDevelopmentResult(
                status="no_op",
                reason_code="life_development.world_author_no_op",
                proposal_event_ref=proposal.event_id,
            )
        if draft.causal_authority == "world_contingency":
            return self._commit_world_contingency(
                proposal_event_id=proposal_event_id,
                proposal_id=proposal_id,
                wake=wake,
                projection=projection,
                expected_cursor=acceptance_cursor,
                context_cursor=world_cursor,
                capsule=world_capsule,
                manifest=world_manifest,
                draft=draft,
                raw=raw,
                repair_ordinal=world_repair_ordinal,
                world_author_deliberation=world_audit,
                source_closure_review=source_closure_review,
                source_closure_deliberation=source_closure_audit,
                novel_origin_review=novel_origin_review,
                novel_origin_deliberation=novel_origin_audit,
                trace_id=trace_id,
                correlation_id=correlation_id,
            )
        offered_window = draft.timing.resolve(
            logical_time=wake.logical_time,
            manifest=world_manifest,
        )
        character_subject = {
            "external_opportunity": draft.model_dump(mode="json"),
            "offered_window": offered_window.model_dump(mode="json"),
            "active_aspiration_source_refs": world_manifest.active_aspiration_source_refs,
        }
        character_subject_hash = _digest(
            {**character_subject, "choice_contract": CHARACTER_CHOICE_CONTRACT}
        )
        legacy_choice_recovery = False
        recovered_character = self._recover_character_interior_decision(
            wake_event_ref=wake.event_id,
            current_world_revision=projection.world_revision,
            decision_subject_hash=character_subject_hash,
        )
        if recovered_character is None:
            # Only the old subject identity plus an exact durable ModelResult,
            # audit Proposal and hash-bound InnerDecision can select the v1
            # decoder. A new author cannot request a downgrade via its payload.
            legacy = self._recover_character_interior_decision(
                wake_event_ref=wake.event_id,
                current_world_revision=projection.world_revision,
                decision_subject_hash=_digest(character_subject),
            )
            if legacy is not None:
                legacy_payload = (legacy.inner_decision.decision or {}).get("payload")
                if not isinstance(legacy_payload, dict) or legacy_payload.get("contract") != (
                    LEGACY_CHARACTER_CHOICE_CONTRACT
                ):
                    return LifeDevelopmentResult(
                        status="technical_failure",
                        reason_code="life_development.historical_character_contract_invalid",
                    )
                recovered_character = legacy
                legacy_choice_recovery = True
        if recovered_character is not None:
            character_audit = recovered_character
            character_decision = recovered_character.inner_decision
        else:
            # A historical half-complete nested-Recall stage remains immutable
            # ledger evidence.  It is deliberately not resumed or interpreted
            # here: the only live continuation is a fresh, cursor-pinned
            # CharacterInterior turn whose own selective recall is effect-once.
            character_projection = self._ledger.project()
            character_cursor = _cursor(character_projection)
            character_decision = await self._character_initial_choice(
                draft=draft,
                offered_window=offered_window,
                npc_privacy_floors=world_manifest.npc_privacy_floors,
                active_aspiration_source_refs=(world_manifest.active_aspiration_source_refs),
                purpose_context=InteriorPurposeContext(
                    inner_turn_ref=f"life-development:{proposal_id}:initial",
                    trigger_ref=wake.event_id,
                    cursor=character_cursor,
                    logical_time=wake.logical_time,
                    source_refs=tuple(
                        dict.fromkeys((wake.event_id, *world_audit.model_result_event_refs))
                    ),
                ),
            )
            if character_decision.status != "decided":
                return LifeDevelopmentResult(
                    status="technical_failure",
                    reason_code="life_development.character_interior_unavailable",
                )
        character_cursor = character_decision.cursor
        try:
            character_choice, _character_completion_json = self._materialize_character_choice(
                decision=character_decision,
                draft=draft,
                offered_window=offered_window,
                active_aspiration_source_refs=(world_manifest.active_aspiration_source_refs),
                legacy_recovery=legacy_choice_recovery,
            )
        except (LifeDevelopmentDraftError, TypeError, ValueError):
            return LifeDevelopmentResult(
                status="technical_failure",
                reason_code="life_development.character_interior_decision_invalid",
            )
        if recovered_character is None:
            # Validate current contract/time authority before creating the
            # durable audit which a restart is allowed to recover.
            try:
                character_audit = self._record_character_interior_decision(
                    proposal_id=proposal_id,
                    decision=character_decision,
                    wake=wake,
                    decision_subject_hash=character_subject_hash,
                    expected_cursor=character_cursor,
                    trace_id=trace_id,
                    correlation_id=correlation_id,
                )
            except ConcurrencyConflict:
                return LifeDevelopmentResult(
                    status="stale_prefix",
                    reason_code="life_development.model_result_prefix_stale",
                )
        projection = self._ledger.project()
        acceptance_cursor = _cursor(projection)
        if (
            projection.world_revision != world_cursor.world_revision
            or projection.world_revision != character_cursor.world_revision
        ):
            return LifeDevelopmentResult(
                status="stale_prefix",
                reason_code="life_development.character_result_stale",
            )
        if isinstance(character_choice, CharacterChoiceNoOpDraft):
            records, bindings, outcome_descriptors = self._materialize_content(
                proposal_id=proposal_id,
                draft=draft,
            )
            for record in records:
                self._store.put_if_absent(record)
            proposal = self._proposal_event(
                proposal_event_id=proposal_event_id,
                proposal_id=proposal_id,
                wake=wake,
                context_cursor=world_cursor,
                capsule=world_capsule,
                manifest=world_manifest,
                draft=draft,
                raw=raw,
                repair_ordinal=world_repair_ordinal,
                trace_id=trace_id,
                correlation_id=correlation_id,
                final_decision="no_op",
                content_bindings=bindings,
                outcome_descriptors=outcome_descriptors,
                character_choice=character_choice,
                world_author_deliberation=world_audit,
                source_closure_review=source_closure_review,
                source_closure_deliberation=source_closure_audit,
                novel_origin_review=novel_origin_review,
                novel_origin_deliberation=novel_origin_audit,
                character_interior_decision=character_audit,
            )
            try:
                self._ledger.commit_at_cursor(
                    (proposal,),
                    expected_cursor=acceptance_cursor,
                    commit_id="commit:life-development:" + _digest(proposal_id),
                )
            except ConcurrencyConflict:
                existing = self._ledger.lookup_event_commit(proposal_event_id)
                if existing is not None:
                    return self._recovered_result(existing[0])
                return LifeDevelopmentResult(
                    status="stale_prefix",
                    reason_code="life_development.acceptance_prefix_stale",
                )
            if getattr(character_choice,"plan_response",None) is not None:
                return self._recovered_result(proposal)
            return LifeDevelopmentResult(
                status="no_op",
                reason_code="life_development.character_declined",
                proposal_event_ref=proposal.event_id,
            )
        return self._commit_character_plan(
            proposal_event_id=proposal_event_id,
            proposal_id=proposal_id,
            wake=wake,
            projection=projection,
            expected_cursor=acceptance_cursor,
            context_cursor=world_cursor,
            capsule=world_capsule,
            manifest=world_manifest,
            draft=draft,
            world_author_raw=raw,
            world_author_repair_ordinal=world_repair_ordinal,
            world_author_deliberation=world_audit,
            source_closure_review=source_closure_review,
            source_closure_deliberation=source_closure_audit,
            novel_origin_review=novel_origin_review,
            novel_origin_deliberation=novel_origin_audit,
            character_choice=character_choice,
            character_interior_decision=character_audit,
            offered_window=offered_window,
            trace_id=trace_id,
            correlation_id=correlation_id,
        )

    def _commit_character_plan(
        self,
        *,
        proposal_event_id: str,
        proposal_id: str,
        wake: WorldEvent,
        projection,
        expected_cursor: ProjectionCursor,
        context_cursor: ProjectionCursor,
        capsule,
        manifest: LifeDevelopmentCapabilityManifest,
        draft: LifeDevelopmentPossibilityDraft,
        world_author_raw: str,
        world_author_repair_ordinal: int,
        world_author_deliberation: _RecordedDeliberation,
        source_closure_review: LifeDevelopmentSourceClosureReview | None,
        source_closure_deliberation: _RecordedDeliberation | None,
        novel_origin_review: LifeDevelopmentNovelOriginReview | None,
        novel_origin_deliberation: _RecordedDeliberation | None,
        character_choice: LegacyCharacterChoiceAcceptDraft,
        character_interior_decision: _RecordedCharacterInteriorDecision,
        offered_window: DueWindow,
        trace_id: str,
        correlation_id: str,
    ) -> LifeDevelopmentResult:
        plan_id = "plan:life-development:" + _digest(proposal_id)
        records, bindings, outcome_descriptors = self._materialize_content(
            proposal_id=proposal_id,
            draft=draft,
        )
        intention_ref = "content:life-development:character-intention:" + _digest(proposal_id)
        intention_hash = life_content_payload_hash(character_choice.intention_summary)
        records = (
            *records,
            StoredLifeContent(
                content_ref=intention_ref,
                content_kind="outcome_candidate",
                content_payload_hash=intention_hash,
                text=character_choice.intention_summary,
            ),
        )
        bindings = (
            *bindings,
            {
                "role": "character_intention",
                "content_ref": intention_ref,
                "content_payload_hash": intention_hash,
            },
        )
        for record in records:
            self._store.put_if_absent(record)
        if isinstance(character_choice, CharacterChoiceAcceptDraft):
            selected_window = DueWindow(
                opens_at=character_choice.opens_at,
                closes_at=character_choice.closes_at,
            )
        else:
            # Frozen v1 semantics, reachable only after durable legacy recovery.
            selected_window = DueWindow(
                opens_at=character_choice.opens_at or offered_window.opens_at,
                closes_at=character_choice.closes_at or offered_window.closes_at,
            )
        proposal = self._proposal_event(
            proposal_event_id=proposal_event_id,
            proposal_id=proposal_id,
            wake=wake,
            context_cursor=context_cursor,
            capsule=capsule,
            manifest=manifest,
            draft=draft,
            raw=world_author_raw,
            repair_ordinal=world_author_repair_ordinal,
            trace_id=trace_id,
            correlation_id=correlation_id,
            effect_kind="character_plan",
            effect_ref=plan_id,
            content_bindings=bindings,
            final_decision="accept",
            outcome_descriptors=outcome_descriptors,
            character_choice=character_choice,
            world_author_deliberation=world_author_deliberation,
            source_closure_review=source_closure_review,
            source_closure_deliberation=source_closure_deliberation,
            novel_origin_review=novel_origin_review,
            novel_origin_deliberation=novel_origin_deliberation,
            character_interior_decision=character_interior_decision,
        )
        location_capability = self._selected_location_capability(
            draft=draft,
            manifest=manifest,
        )
        evidence = self._evidence_refs(
            projection=projection,
            anchor_refs=draft.anchor_refs,
            location_authority_refs=(
                location_capability.authority_refs if location_capability is not None else ()
            ),
            claim_purpose="future_plan",
        )
        policy_refs = self._policy_refs(
            projection=projection,
            location_authority_refs=(
                location_capability.authority_refs if location_capability is not None else ()
            ),
        )
        plan = PlanStateProjection(
            plan_id=plan_id,
            activity_id="activity:life-development:" + _digest(proposal_id),
            entity_revision=1,
            activity_kind=("open_life." + _digest(character_choice.intention_summary)[:24]),
            evidence_refs=evidence,
            status="planned",
            importance_bp=character_choice.importance_bp,
            scheduled_window=selected_window,
            participant_refs=character_choice.participant_refs,
            location_ref=draft.location_ref,
            privacy_class=draft.privacy_class,
            owner_actor_ref=self._owner,
        )
        plan_payload = ActivityPlannedPayload(
            change_id="change:life-development:plan:" + _digest(proposal_id),
            transition_id="transition:life-development:plan:" + _digest(proposal_id),
            expected_entity_revision=0,
            evidence_refs=evidence,
            policy_refs=policy_refs,
            plan=plan,
        ).model_dump(mode="json")
        plan_event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id="event:life-development:plan:" + _digest(proposal_id),
            world_id=self._ledger.world_id,
            event_type="ActivityPlanned",
            logical_time=wake.logical_time,
            created_at=wake.created_at,
            actor=self._actor,
            source="world-v2:life-development",
            trace_id=trace_id or wake.trace_id,
            causation_id=proposal.event_id,
            correlation_id=correlation_id or wake.correlation_id,
            idempotency_key=(
                domain_idempotency_key(
                    event_type="ActivityPlanned",
                    world_id=self._ledger.world_id,
                    payload=plan_payload,
                )
                or "life-development-plan:" + _digest(proposal_id)
            ),
            payload=plan_payload,
        )
        aspiration_event: WorldEvent | None = None
        aspiration_source_ref = character_choice.crystallized_aspiration_source_ref
        if aspiration_source_ref is not None:
            aspiration = next(
                (
                    item
                    for item in projection.aspirations
                    if item.status == "active" and item.planted_event_ref == aspiration_source_ref
                ),
                None,
            )
            authority = next(
                (
                    item
                    for item in projection.committed_world_event_refs
                    if item.event_id == aspiration_source_ref
                ),
                None,
            )
            if aspiration is None or authority is None:
                raise ValueError("accepted Character choice lost its active aspiration authority")
            aspiration_suffix = _digest(
                {
                    "aspiration_id": aspiration.aspiration_id,
                    "plan_id": plan.plan_id,
                    "proposal_id": proposal_id,
                }
            )
            aspiration_payload = AspirationCrystallizedPayload(
                change_id=("change:life-development:aspiration:" + aspiration_suffix),
                transition_id=("transition:life-development:aspiration:" + aspiration_suffix),
                expected_entity_revision=aspiration.entity_revision,
                evidence_refs=(
                    EvidenceRef(
                        ref_id=authority.event_id,
                        evidence_type="committed_world_event",
                        claim_purpose="life_transition",
                        source_world_revision=authority.world_revision,
                        immutable_hash=authority.payload_hash,
                    ),
                ),
                policy_refs=("policy:open-life-aspiration-crystallization.1",),
                aspiration_id=aspiration.aspiration_id,
                crystallized_at=wake.logical_time,
                plan_ref="plan:" + plan.plan_id,
            ).model_dump(mode="json")
            aspiration_event = WorldEvent.from_payload(
                schema_version="world-v2.1",
                event_id=("event:life-development:aspiration:" + aspiration_suffix),
                world_id=self._ledger.world_id,
                event_type="AspirationCrystallized",
                logical_time=wake.logical_time,
                created_at=wake.created_at,
                actor=self._actor,
                source="world-v2:life-development",
                trace_id=trace_id or wake.trace_id,
                causation_id=proposal.event_id,
                correlation_id=correlation_id or wake.correlation_id,
                idempotency_key=(
                    domain_idempotency_key(
                        event_type="AspirationCrystallized",
                        world_id=self._ledger.world_id,
                        payload=aspiration_payload,
                    )
                    or "life-development-aspiration:" + aspiration_suffix
                ),
                payload=aspiration_payload,
            )
        try:
            self._ledger.commit_at_cursor(
                (
                    proposal,
                    plan_event,
                    *((aspiration_event,) if aspiration_event is not None else ()),
                ),
                expected_cursor=expected_cursor,
                commit_id="commit:life-development:" + _digest(proposal_id),
            )
        except ConcurrencyConflict:
            existing = self._ledger.lookup_event_commit(proposal_event_id)
            if existing is not None:
                return self._recovered_result(existing[0])
            return LifeDevelopmentResult(
                status="stale_prefix",
                reason_code="life_development.acceptance_prefix_stale",
            )
        return LifeDevelopmentResult(
            status="plan_committed",
            reason_code="life_development.character_plan_committed",
            proposal_event_ref=proposal.event_id,
            plan_id=plan_id,
        )

    def _commit_world_contingency(
        self,
        *,
        proposal_event_id: str,
        proposal_id: str,
        wake: WorldEvent,
        projection,
        expected_cursor: ProjectionCursor,
        context_cursor: ProjectionCursor,
        capsule,
        manifest: LifeDevelopmentCapabilityManifest,
        draft: LifeDevelopmentPossibilityDraft,
        raw: str,
        repair_ordinal: int,
        world_author_deliberation: _RecordedDeliberation,
        source_closure_review: LifeDevelopmentSourceClosureReview | None,
        source_closure_deliberation: _RecordedDeliberation | None,
        novel_origin_review: LifeDevelopmentNovelOriginReview | None,
        novel_origin_deliberation: _RecordedDeliberation | None,
        trace_id: str,
        correlation_id: str,
    ) -> LifeDevelopmentResult:
        occurrence_id = "occurrence:life-development:" + _digest(proposal_id)
        records, bindings, candidates = self._materialize_content(
            proposal_id=proposal_id,
            draft=draft,
            distinguish_draft=(manifest.completed_activity_consequence is not None
                               or manifest.active_attempt_consequence is not None),
        )
        for record in records:
            self._store.put_if_absent(record)
        window = draft.timing.resolve(
            logical_time=wake.logical_time,
            manifest=manifest,
        )
        proposal = self._proposal_event(
            proposal_event_id=proposal_event_id,
            proposal_id=proposal_id,
            wake=wake,
            context_cursor=context_cursor,
            capsule=capsule,
            manifest=manifest,
            draft=draft,
            raw=raw,
            repair_ordinal=repair_ordinal,
            trace_id=trace_id,
            correlation_id=correlation_id,
            effect_kind="world_occurrence",
            effect_ref=occurrence_id,
            content_bindings=bindings,
            outcome_descriptors=candidates,
            world_author_deliberation=world_author_deliberation,
            source_closure_review=source_closure_review,
            source_closure_deliberation=source_closure_deliberation,
            novel_origin_review=novel_origin_review,
            novel_origin_deliberation=novel_origin_deliberation,
        )
        location_capability = self._selected_location_capability(
            draft=draft,
            manifest=manifest,
        )
        from .event_detail_contract import event_detail_index
        occurrence = WorldOccurrenceProjection(
            event_detail_program=event_detail_index(draft, manifest.event_detail_capability),
            occurrence_id=occurrence_id,
            entity_revision=1,
            trigger_ref=proposal.event_id,
            participant_refs=(self._owner, *draft.entity_refs),
            location_ref=draft.location_ref,
            time_window=window,
            candidate_outcome_refs=tuple(item.candidate_result_ref for item in candidates),
            candidate_outcomes=candidates,
            visibility=self._occurrence_privacy_ceiling(
                draft=draft,
                projection=projection,
            ),
            status="committed",
        )
        evidence = self._evidence_refs(
            projection=projection,
            anchor_refs=draft.anchor_refs,
            location_authority_refs=(
                location_capability.authority_refs if location_capability is not None else ()
            ),
            claim_purpose=(
                "current_fact" if window.opens_at == wake.logical_time else "future_plan"
            ),
        )
        policy_refs = self._policy_refs(
            projection=projection,
            location_authority_refs=(
                location_capability.authority_refs if location_capability is not None else ()
            ),
        )
        occurrence_payload = WorldOccurrenceCommittedPayload(
            change_id="change:life-development:occurrence:" + _digest(proposal_id),
            transition_id="transition:life-development:occurrence:" + _digest(proposal_id),
            expected_entity_revision=0,
            evidence_refs=evidence,
            policy_refs=policy_refs,
            occurrence=occurrence,
        ).model_dump(mode="json")
        occurrence_event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id="event:life-development:occurrence:" + _digest(proposal_id),
            world_id=self._ledger.world_id,
            event_type="WorldOccurrenceCommitted",
            logical_time=wake.logical_time,
            created_at=wake.created_at,
            actor=self._actor,
            source="world-v2:life-development",
            trace_id=trace_id or wake.trace_id,
            causation_id=proposal.event_id,
            correlation_id=correlation_id or wake.correlation_id,
            idempotency_key=(
                domain_idempotency_key(
                    event_type="WorldOccurrenceCommitted",
                    world_id=self._ledger.world_id,
                    payload=occurrence_payload,
                )
                or "life-development-occurrence:" + _digest(proposal_id)
            ),
            payload=occurrence_payload,
        )
        events: tuple[WorldEvent, ...] = (proposal, occurrence_event)
        if draft.timing.mode == "now":
            activation_payload = WorldOccurrenceActivatedPayload(
                change_id="change:life-development:activate:" + _digest(proposal_id),
                transition_id="transition:life-development:activate:" + _digest(proposal_id),
                expected_entity_revision=1,
                evidence_refs=evidence,
                policy_refs=policy_refs,
                occurrence_id=occurrence_id,
                activated_at=wake.logical_time,
                satisfied_precondition_refs=(),
            ).model_dump(mode="json")
            activation_event = WorldEvent.from_payload(
                schema_version="world-v2.1",
                event_id="event:life-development:activated:" + _digest(proposal_id),
                world_id=self._ledger.world_id,
                event_type="WorldOccurrenceActivated",
                logical_time=wake.logical_time,
                created_at=wake.created_at,
                actor=self._actor,
                source="world-v2:life-development",
                trace_id=trace_id or wake.trace_id,
                causation_id=occurrence_event.event_id,
                correlation_id=correlation_id or wake.correlation_id,
                idempotency_key=(
                    domain_idempotency_key(
                        event_type="WorldOccurrenceActivated",
                        world_id=self._ledger.world_id,
                        payload=activation_payload,
                    )
                    or "life-development-activated:" + _digest(proposal_id)
                ),
                payload=activation_payload,
            )
            events = (*events, activation_event)
        try:
            self._ledger.commit_at_cursor(
                events,
                expected_cursor=expected_cursor,
                commit_id="commit:life-development:" + _digest(proposal_id),
            )
        except ConcurrencyConflict:
            existing = self._ledger.lookup_event_commit(proposal_event_id)
            if existing is not None:
                return self._recovered_result(existing[0])
            return LifeDevelopmentResult(
                status="stale_prefix",
                reason_code="life_development.acceptance_prefix_stale",
            )
        return LifeDevelopmentResult(
            status="occurrence_committed",
            reason_code="life_development.world_contingency_committed",
            proposal_event_ref=proposal.event_id,
            occurrence_id=occurrence_id,
        )

    def _compile_pinned(
        self,
        *,
        projection,
        wake: WorldEvent,
        completed_activity_event_ref: str | None = None,
        active_attempt_event_ref: str | None = None,
        event_detail_source_ref: str | None = None,
    ) -> (
        tuple[
            object,
            ProjectionCursor,
            dict[str, object],
            LifeDevelopmentCapabilityManifest,
        ]
        | LifeDevelopmentResult
    ):
        try:
            capsule = self._capsule_compiler.compile_for_deliberation(
                query_from_projection(
                    projection,
                    actor_ref=self._owner,
                    trigger_ref=wake.event_id,
                )
            ).capsule
            context_cursor = _capsule_cursor(capsule)
            if context_cursor != _cursor(projection):
                raise ConcurrencyConflict("Life Development Context prefix changed")
            context = compile_life_decision_context(capsule)
            aspiration_advisories = active_aspiration_advisories(projection)
            if aspiration_advisories:
                context = {
                    **context,
                    "active_aspirations": [
                        item.model_dump(mode="json") for item in aspiration_advisories
                    ],
                }
            manifest = self._manifest_compiler.compile(
                projection=projection,
                wake=wake,
                capsule=capsule,
            )
            if completed_activity_event_ref is not None:
                from .completed_activity_consequence import read_completed_activity_consequence

                completion = read_completed_activity_consequence(
                    ledger=self._ledger, pinned_state=projection, actor_ref=self._owner,
                    completion_event_ref=completed_activity_event_ref,
                    include_lifecycle_reading=True,
                )
                if completion is None:
                    raise ValueError("completed activity source is unavailable")
                anchors = {wake.event_id, completion.completion.event_ref,
                           completion.execution_binding.source_event_ref}
                manifest = LifeDevelopmentCapabilityManifest.model_validate_json(
                    manifest.model_copy(update={
                        "completed_activity_consequence": completion,
                        "anchor_refs": tuple(sorted(anchors)),
                        "grounding_refs": tuple(sorted(set(manifest.grounding_refs) | anchors)),
                    }).model_dump_json(exclude_computed_fields=True)
                )
            if active_attempt_event_ref is not None:
                from .active_attempt_consequence import read_active_attempt_consequence

                active = read_active_attempt_consequence(
                    ledger=self._ledger, content_store=self._store,
                    pinned_state=projection, actor_ref=self._owner,
                    execution_event_ref=active_attempt_event_ref, clock_event_ref=wake.event_id,
                    intention_reader_version=manifest.execution_intention_sources_version or "2",
                )
                if active is None:
                    raise ValueError("active attempt source is unavailable")
                anchors = {wake.event_id, active.execution_binding.source_event_ref}
                manifest = LifeDevelopmentCapabilityManifest.model_validate_json(
                    manifest.model_copy(update={
                        "active_attempt_consequence": active,
                        "anchor_refs": tuple(sorted(anchors)),
                        "grounding_refs": tuple(sorted(set(manifest.grounding_refs) | anchors)),
                    }).model_dump_json(exclude_computed_fields=True)
                )
            if self._world_outlook is not None and self._world_outlook.event_details is not None and manifest.active_attempt_consequence is not None:
                from .event_detail_contract import EventDetailCapability
                active = manifest.active_attempt_consequence
                source = next(e for e in projection.committed_world_event_refs if e.event_id == active.execution_binding.source_event_ref)
                plan = next(p for p in projection.plans if p.plan_id == active.execution_binding.plan_id)
                if plan.scheduled_window is not None and plan.scheduled_window.closes_at > wake.logical_time and 60 <= (plan.scheduled_window.closes_at - source.logical_time).total_seconds() <= 86400:
                    capability = EventDetailCapability(
                        source_kind="activity_execution", source_event_ref=source.event_id,
                        source_payload_hash=source.payload_hash, source_world_revision=source.world_revision,
                        entity_ref=plan.plan_id, entity_revision=plan.entity_revision,
                        starts_at=source.logical_time, ends_at=plan.scheduled_window.closes_at, privacy_class=plan.privacy_class,
                    )
                    manifest = LifeDevelopmentCapabilityManifest.model_validate_json(manifest.model_copy(
                        update={"event_detail_capability": capability}).model_dump_json(exclude_computed_fields=True))
            if event_detail_source_ref is not None:
                from .event_detail_contract import EventDetailCapability
                located = self._ledger.lookup_event_commit(event_detail_source_ref)
                if located is None or located[0].event_type != "WorldOccurrenceActivated":
                    raise ValueError("world event detail source is unavailable")
                source = located[0]
                occurrence = next(o for o in projection.world_occurrences if o.occurrence_id == source.payload()["occurrence_id"])
                if occurrence.status != "active" or self._owner not in occurrence.participant_refs:
                    raise ValueError("world event detail source is no longer active")
                ref = next(r for r in projection.committed_world_event_refs if r.event_id == source.event_id)
                origin = self._ledger.lookup_event_commit(occurrence.trigger_ref)
                if origin is None or not origin[0].payload().get("script", {}).get("prepare_details"):
                    raise ValueError("world source did not authorize event detail preparation")
                source_tokens = origin[0].payload().get("prepared_detail_source_tokens", [])
                prepared_origin = origin[0].payload().get("central_authorship", {}).get("planning_instance_origin", {})
                required_course_detail = prepared_origin.get("planning_contract") == "world-planning.3"
                capability = EventDetailCapability(contract="event-detail-capability.2" if required_course_detail
                    else "event-detail-capability.1", source_kind="world_occurrence", source_event_ref=source.event_id,
                    source_payload_hash=source.payload_hash, source_world_revision=ref.world_revision,
                    entity_ref=occurrence.occurrence_id, entity_revision=occurrence.entity_revision,
                    starts_at=occurrence.activated_at, ends_at=occurrence.time_window.closes_at, privacy_class=occurrence.visibility,
                    source_tokens=tuple(source_tokens), required_program=required_course_detail,
                    **({"timed_release_contract": "course-outcome-after-window.1"} if required_course_detail else {}),
                    **({"closing_offset_seconds": int((occurrence.time_window.closes_at - occurrence.activated_at).total_seconds()) - 60}
                       if required_course_detail else {}))
                if not self._world_outlook.event_details._source_live(capability, projection):
                    raise ValueError("world event detail conditions changed before preparation")
                anchors = {wake.event_id, source.event_id}
                manifest = LifeDevelopmentCapabilityManifest.model_validate_json(manifest.model_copy(update={
                    "event_detail_capability": capability, "anchor_refs": tuple(sorted(anchors)),
                    "grounding_refs": tuple(sorted(set(manifest.grounding_refs) | anchors)),
                }).model_dump_json(exclude_computed_fields=True))
            if manifest.pinned_cursor != context_cursor:
                raise ConcurrencyConflict(
                    "Life Development capability manifest belongs to another prefix"
                )
            return capsule, context_cursor, context, manifest
        except ConcurrencyConflict:
            return LifeDevelopmentResult(
                status="stale_prefix",
                reason_code="life_development.context_prefix_stale",
            )
        except (TypeError, ValueError) as exc:
            _LOG.warning(
                "Life Development Context unavailable error_type=%s",
                type(exc).__name__,
                exc_info=True,
            )
            return LifeDevelopmentResult(
                status="technical_failure",
                reason_code="life_development.context_unavailable",
            )

    def _record_model_run(
        self,
        *,
        proposal_id: str,
        role: _LifeDevelopmentRole,
        run: _LifeDevelopmentModelRun,
        wake: WorldEvent,
        capsule,
        manifest: LifeDevelopmentCapabilityManifest | None,
        decision_subject_hash: str,
        expected_cursor: ProjectionCursor,
        commit_cursor: ProjectionCursor | None = None,
        trace_id: str,
        correlation_id: str,
    ) -> _RecordedDeliberation:
        if not run.attempts:
            raise ValueError("Life Development model run has no attempts")
        request_bindings = None
        consequence_content_hashes = None
        detail_program_hash = None
        if (
            role == "world_author"
            and manifest is not None
            and manifest.outcome_contract == "world-consequence.2"
        ):
            request_bindings = tuple(attempt.request_binding for attempt in run.attempts)
            if isinstance(run.parsed, LifeDevelopmentPossibilityDraft):
                if run.parsed.event_details:
                    from .event_detail_contract import event_detail_index, event_detail_authority_hash
                    detail_program_hash = event_detail_authority_hash(event_detail_index(run.parsed, manifest.event_detail_capability))
                consequence_content_hashes = tuple(
                    life_content_payload_hash(outcome.content_text) for outcome in run.parsed.outcomes
                )
            for attempt in run.attempts:
                if attempt.request_binding is None:
                    if run.succeeded:
                        raise ValueError("World Author request binding is absent")
                    continue
                read_world_author_request(
                    content_store=self._store,
                    binding=attempt.request_binding,
                    expected_request_hash=attempt.request_hash,
                )
        suffix = _digest(
            {
                "proposal_id": proposal_id,
                "model_role": role,
            }
        )
        epoch = _digest(
            {
                "attempt_request_hashes": [attempt.request_hash for attempt in run.attempts],
                "capsule_id": capsule.capsule_id,
                "context_cursor": expected_cursor.model_dump(mode="json"),
                "proposal_id": proposal_id,
                "role": role,
            }
        )
        retry_ordinal = self._next_model_retry_ordinal(
            proposal_id=proposal_id,
            role=role,
        )
        attempt_id = f"attempt:life-development:{role}:{suffix}:epoch:{epoch}:retry:{retry_ordinal}"
        route = RecordedModelRoute(
            tier="flash",
            reason_code=f"life_development.{role}",
            router_version="life-development-router.2",
        )
        decision_context = RecordedModelDecisionContext(
            decision_subject_hash=decision_subject_hash,
            world_revision=expected_cursor.world_revision,
            deliberation_revision=expected_cursor.deliberation_revision,
            ledger_sequence=expected_cursor.ledger_sequence,
        )
        audits: list[RecordedModelResultAudit] = []
        provider_audits: list[tuple[RecordedModelResultAudit, ...]] = []
        raw_content_refs: list[str | None] = []
        for index, attempt in enumerate(run.attempts):
            response_storage: RecordedModelResponseStorage | None = None
            response_hash = (
                life_content_payload_hash(attempt.raw_output)
                if attempt.raw_output is not None
                else None
            )
            if attempt.raw_output is not None and response_hash is not None:
                raw_utf8_bytes = len(attempt.raw_output.encode("utf-8"))
                content_ref = (
                    "content:life-development:model-result:"
                    f"{suffix}:{epoch}:{index}:{response_hash}"
                )
                if raw_utf8_bytes <= MAX_RAW_MODEL_RESULT_UTF8_BYTES:
                    try:
                        self._store.put_if_absent(
                            StoredLifeContent(
                                content_ref=content_ref,
                                content_kind="raw_model_result",
                                content_payload_hash=response_hash,
                                text=attempt.raw_output,
                            )
                        )
                    except (OSError, sqlite3.Error, ValueError) as exc:
                        if run.succeeded and index == len(run.attempts) - 1:
                            # Exact final bytes are recovery authority after a
                            # successful audit.  Unlike rejected-attempt
                            # diagnostics, losing them cannot be downgraded
                            # without making a crash replay call the provider
                            # again or reinterpret different bytes.
                            raise
                        _LOG.warning(
                            "Life Development model diagnostic storage unavailable "
                            "role=%s attempt_index=%d response_hash=%s "
                            "raw_utf8_bytes=%d error_type=%s",
                            role,
                            index,
                            response_hash,
                            raw_utf8_bytes,
                            type(exc).__name__,
                        )
                        raw_content_refs.append(None)
                        response_storage = RecordedModelResponseStorage(
                            disposition="store_unavailable",
                            original_response_hash=response_hash,
                            original_utf8_bytes=raw_utf8_bytes,
                            original_characters=len(attempt.raw_output),
                            truncated=True,
                        )
                    else:
                        raw_content_refs.append(content_ref)
                        response_storage = RecordedModelResponseStorage(
                            disposition="stored_exact",
                            original_response_hash=response_hash,
                            original_utf8_bytes=raw_utf8_bytes,
                            original_characters=len(attempt.raw_output),
                            truncated=False,
                            content_ref=content_ref,
                            content_payload_hash=response_hash,
                        )
                else:
                    raw_content_refs.append(None)
                    response_storage = RecordedModelResponseStorage(
                        disposition="omitted_oversize",
                        original_response_hash=response_hash,
                        original_utf8_bytes=raw_utf8_bytes,
                        original_characters=len(attempt.raw_output),
                        truncated=True,
                    )
            else:
                raw_content_refs.append(None)
            model_call_id = (
                f"model-call:life-development:{role}:{suffix}:epoch:{epoch}:"
                f"retry:{retry_ordinal}:call:{index}"
            )
            model_result_ref = "model-result:" + sha256(
                canonical_json(
                    {
                        "model_call_id": model_call_id,
                        "response_hash": response_hash,
                    }
                )
            )
            has_output = response_hash is not None
            audit = RecordedModelResultAudit(
                model_call_id=model_call_id,
                model_result_ref=model_result_ref,
                attempt_id=attempt_id,
                route=route,
                model_id=run.model_id if has_output else None,
                model_version=run.model_id if has_output else None,
                attempted_model_id=None if has_output else run.model_id,
                attempted_model_version=None if has_output else run.model_id,
                request_hash=attempt.request_hash,
                response_hash=response_hash,
                decision_context=decision_context,
                response_storage=response_storage,
                status=attempt.status,
                failure_code=attempt.failure_code,
                slot=attempt.slot,
                outcome=attempt.outcome,
            )
            audits.append(audit)
            provider_audits.append(
                tuple(
                    _recorded_source_review_provider_audit(
                        trace,
                        parent_model_call_id=model_call_id,
                        parent_attempt_id=attempt_id,
                        ordinal=provider_ordinal,
                    )
                    for provider_ordinal, trace in enumerate(attempt.source_review_attempts)
                )
            )

        final = audits[-1]
        manifest_value = (
            manifest.model_dump(
                mode="json",
                exclude_computed_fields=True,
            )
            if run.succeeded and manifest is not None
            else None
        )
        manifest_text = canonical_json(manifest_value) if manifest_value is not None else None
        manifest_content_hash = (
            life_content_payload_hash(manifest_text) if manifest_text is not None else None
        )
        manifest_content_ref = (
            f"content:life-development:capability-manifest-audit:{suffix}:{epoch}:{manifest_content_hash}"
            if manifest_content_hash is not None
            else None
        )
        manifest_audit_binding = None
        if (
            manifest_text is not None
            and manifest_content_hash is not None
            and manifest_content_ref is not None
        ):
            # Recovery needs these exact bytes. Storage failure must precede
            # any successful audit; it cannot be downgraded to a warning.
            manifest_audit_binding = record_capability_manifest_audit(
                content_store=self._store, content_ref=manifest_content_ref, manifest=manifest,
            )
        audit_proposal: MinimalProposal | None = None
        proposal_hash: str | None = None
        if run.succeeded:
            audit_metadata: dict[str, object] = {
                **({"event_detail_program_hash": detail_program_hash} if detail_program_hash is not None else {}),
                **(
                    {"world_consequence_content_hashes": list(consequence_content_hashes)}
                    if consequence_content_hashes is not None else {}
                ),
                **(
                    {"request_bindings": [
                        item.model_dump(mode="json") if item is not None else None
                        for item in request_bindings
                    ]}
                    if request_bindings is not None else {}
                ),
                "final_response_hash": final.response_hash,
                "model_role": role,
                "decision_subject_hash": decision_subject_hash,
                "repair_ordinal": run.repair_ordinal,
                "request_hashes": [attempt.request_hash for attempt in run.attempts],
                "response_hashes": [audit.response_hash for audit in audits],
                "raw_content_refs": raw_content_refs,
                "context_identity": {
                    "capsule_id": capsule.capsule_id,
                    "context_cursor": expected_cursor.model_dump(mode="json"),
                    "model_content_hash": hashlib.sha256(
                        capsule.model_content_json.encode("utf-8")
                    ).hexdigest(),
                    "snapshot_hash": capsule.snapshot_hash,
                },
                "capability_manifest_binding": (
                    manifest_audit_binding.model_dump(mode="json")
                    if manifest_audit_binding is not None else None
                ),
            }
            audit_proposal = MinimalProposal(
                proposal_id=(f"proposal:life-development:model-output:{role}:{suffix}:{epoch}"),
                trigger_ref=wake.event_id,
                evaluated_world_revision=expected_cursor.world_revision,
                evidence_refs=(),
                proposed_changes=(),
                action_intents=(),
                confidence=10_000,
                brief_rationale="Persist validated life-development model output.",
                source_model_result=final.model_result_ref,
                response_text=canonical_json(audit_metadata),
                stance="answer_without_world_claims",
            )
            proposal_hash = audit_proposal.proposal_hash
        deliberation_result_id = "deliberation:" + sha256(
            canonical_json(
                {
                    "capsule_id": capsule.capsule_id,
                    "proposal_hash": proposal_hash,
                    "attempt_audits": [json.loads(model_audit_json(audit)) for audit in audits],
                }
            )
        )
        events: list[WorldEvent] = []
        author_model_events: list[WorldEvent] = []
        for index, audit in enumerate(audits):
            audit_json = model_audit_json(audit)
            payload = ModelResultRecordedPayload(
                audit_contract=(
                    "model-result-audit.4"
                    if audit.recall_trace is not None
                    else "model-result-audit.3"
                    if audit.slot is not None
                    else "model-result-audit.1"
                ),
                model_result_ref=audit.model_result_ref,
                deliberation_result_id=deliberation_result_id,
                proposal_hash=proposal_hash,
                model_call_id=audit.model_call_id,
                attempt_id=attempt_id,
                capsule_id=capsule.capsule_id,
                trigger_ref=wake.event_id,
                evaluated_world_revision=expected_cursor.world_revision,
                attempt_index=index,
                attempt_count=len(audits),
                audit_json=audit_json,
                audit_hash=sha256(audit_json),
            ).model_dump(mode="json")
            event = WorldEvent.from_payload(
                schema_version="world-v2.1",
                event_id=(
                    f"event:life-development:model-"
                    f"{'result' if run.succeeded else 'failure'}:"
                    f"{suffix}:{epoch}:{index}"
                ),
                world_id=self._ledger.world_id,
                event_type="ModelResultRecorded",
                logical_time=wake.logical_time,
                created_at=wake.created_at,
                actor=self._actor,
                source="world-v2:life-development",
                trace_id=trace_id or wake.trace_id,
                causation_id=wake.event_id if not events else events[-1].event_id,
                correlation_id=correlation_id or wake.correlation_id,
                idempotency_key=(
                    domain_idempotency_key(
                        event_type="ModelResultRecorded",
                        world_id=self._ledger.world_id,
                        payload=payload,
                    )
                    or f"life-development-model-result:{suffix}:{epoch}:{index}"
                ),
                payload=payload,
            )
            events.append(event)
            author_model_events.append(event)
        # Keep all author/recovery attempts as the first contiguous
        # deliberation group. Actual provider calls made inside those attempts
        # are adjacent independent groups; interleaving them would make a
        # provider subcall look like the author's next retry during batch
        # validation and cold replay.
        for provider_attempts in provider_audits:
            for provider_audit in provider_attempts:
                provider_audit_json = model_audit_json(provider_audit)
                provider_deliberation_result_id = "deliberation:" + sha256(
                    canonical_json(
                        {
                            "capsule_id": capsule.capsule_id,
                            "proposal_hash": None,
                            "attempt_audits": [json.loads(provider_audit_json)],
                        }
                    )
                )
                provider_payload = ModelResultRecordedPayload(
                    audit_contract="model-result-audit.3",
                    model_result_ref=provider_audit.model_result_ref,
                    deliberation_result_id=provider_deliberation_result_id,
                    proposal_hash=None,
                    model_call_id=provider_audit.model_call_id,
                    parent_model_call_id=provider_audit.parent_model_call_id,
                    attempt_id=provider_audit.attempt_id,
                    capsule_id=capsule.capsule_id,
                    trigger_ref=wake.event_id,
                    evaluated_world_revision=expected_cursor.world_revision,
                    attempt_index=0,
                    attempt_count=1,
                    audit_json=provider_audit_json,
                    audit_hash=sha256(provider_audit_json),
                ).model_dump(mode="json")
                provider_event = WorldEvent.from_payload(
                    schema_version="world-v2.1",
                    event_id=(
                        "event:life-development:provider-subcall:"
                        + _digest(
                            {
                                "model_call_id": provider_audit.model_call_id,
                                "model_result_ref": (provider_audit.model_result_ref),
                            }
                        )
                    ),
                    world_id=self._ledger.world_id,
                    event_type="ModelResultRecorded",
                    logical_time=wake.logical_time,
                    created_at=wake.created_at,
                    actor=self._actor,
                    source="world-v2:life-development",
                    trace_id=trace_id or wake.trace_id,
                    causation_id=events[-1].event_id,
                    correlation_id=correlation_id or wake.correlation_id,
                    idempotency_key=(
                        domain_idempotency_key(
                            event_type="ModelResultRecorded",
                            world_id=self._ledger.world_id,
                            payload=provider_payload,
                        )
                        or "life-development-provider-subcall:" + _digest(provider_payload)
                    ),
                    payload=provider_payload,
                )
                events.append(provider_event)

        audit_proposal_event: WorldEvent | None = None
        if audit_proposal is not None and proposal_hash is not None:
            proposal_payload = ProposalRecordedV2Payload(
                proposal_id=audit_proposal.proposal_id,
                proposal_kind=audit_proposal.proposal_kind,
                model_result_ref=final.model_result_ref,
                deliberation_result_id=deliberation_result_id,
                model_call_id=final.model_call_id,
                attempt_id=attempt_id,
                capsule_id=capsule.capsule_id,
                trigger_ref=wake.event_id,
                evaluated_world_revision=expected_cursor.world_revision,
                proposal_json=canonical_json(audit_proposal.model_dump(mode="json")),
                proposal_hash=proposal_hash,
            ).model_dump(mode="json")
            audit_proposal_event = WorldEvent.from_payload(
                schema_version="world-v2.1",
                event_id=(f"event:life-development:model-proposal:{suffix}:{epoch}"),
                world_id=self._ledger.world_id,
                event_type="ProposalRecorded",
                logical_time=wake.logical_time,
                created_at=wake.created_at,
                actor=self._actor,
                source="world-v2:life-development",
                trace_id=trace_id or wake.trace_id,
                causation_id=events[-1].event_id,
                correlation_id=correlation_id or wake.correlation_id,
                idempotency_key=(
                    domain_idempotency_key(
                        event_type="ProposalRecorded",
                        world_id=self._ledger.world_id,
                        payload=proposal_payload,
                    )
                    or f"life-development-model-proposal:{suffix}:{epoch}"
                ),
                payload=proposal_payload,
            )
            events.append(audit_proposal_event)
        self._ledger.commit_at_cursor(
            tuple(events),
            expected_cursor=commit_cursor or expected_cursor,
            commit_id=f"commit:life-development:model-run:{suffix}:{epoch}",
        )
        return _RecordedDeliberation(
            role=role,
            capsule_id=capsule.capsule_id,
            context_cursor=expected_cursor,
            request_hashes=tuple(attempt.request_hash for attempt in run.attempts),
            response_hashes=tuple(audit.response_hash for audit in audits),
            raw_content_refs=tuple(raw_content_refs),
            model_result_event_refs=tuple(event.event_id for event in author_model_events),
            model_result_event_hashes=tuple(event.payload_hash for event in author_model_events),
            audit_proposal_event_ref=(
                audit_proposal_event.event_id if audit_proposal_event is not None else None
            ),
            audit_proposal_event_hash=(
                audit_proposal_event.payload_hash if audit_proposal_event is not None else None
            ),
            deliberation_result_id=deliberation_result_id,
            final_model_result_ref=final.model_result_ref,
            context_model_content_hash=hashlib.sha256(
                capsule.model_content_json.encode("utf-8")
            ).hexdigest(),
            context_snapshot_hash=capsule.snapshot_hash,
            decision_subject_hash=decision_subject_hash,
            capability_manifest=manifest_value,
            capability_manifest_content_ref=manifest_content_ref,
            capability_manifest_content_hash=manifest_content_hash,
            request_bindings=request_bindings,
            world_consequence_content_hashes=consequence_content_hashes,
            event_detail_program_hash=detail_program_hash,
        )

    def _record_character_interior_decision(
        self,
        *,
        proposal_id: str,
        decision: InnerDecision,
        wake: WorldEvent,
        decision_subject_hash: str,
        expected_cursor: ProjectionCursor,
        trace_id: str,
        correlation_id: str,
    ) -> _RecordedCharacterInteriorDecision:
        """Persist the actual InnerTurn lineage without inventing a role call."""

        lineage = decision.author_lineage
        if (
            decision.status != "decided"
            or decision.decision is None
            or decision.snapshot_id is None
            or decision.snapshot_hash is None
            or lineage is None
            or decision.cursor != expected_cursor
        ):
            raise ValueError("CharacterInterior life decision lineage is incomplete")
        request_hash = lineage.request_hash.removeprefix("sha256:")
        response_hash = lineage.response_hash.removeprefix("sha256:")
        route = RecordedModelRoute(
            tier="flash",
            reason_code="life_development.character_interior",
            router_version="character-interior-router.1",
        )
        decision_context = RecordedModelDecisionContext(
            decision_subject_hash=decision_subject_hash,
            world_revision=expected_cursor.world_revision,
            deliberation_revision=expected_cursor.deliberation_revision,
            ledger_sequence=expected_cursor.ledger_sequence,
        )
        model_result_ref = "model-result:" + sha256(
            canonical_json(
                {
                    "model_call_id": lineage.model_call_id,
                    "response_hash": response_hash,
                }
            )
        )
        audit = RecordedModelResultAudit(
            model_call_id=lineage.model_call_id,
            parent_model_call_id=lineage.parent_model_call_id,
            model_result_ref=model_result_ref,
            attempt_id=decision.inner_turn_id,
            route=route,
            model_id=lineage.model_id,
            model_version=lineage.model_version,
            request_hash=request_hash,
            response_hash=response_hash,
            decision_context=decision_context,
            status="proposal_validated",
        )
        inner_value = decision.model_dump(mode="json")
        inner_text = canonical_json(inner_value)
        inner_content_hash = life_content_payload_hash(inner_text)
        inner_content_ref = "content:life-development:character-inner-decision:" + _digest(
            {
                "proposal_id": proposal_id,
                "inner_turn_id": decision.inner_turn_id,
                "content_hash": inner_content_hash,
            }
        )
        self._store.put_if_absent(
            StoredLifeContent(
                content_ref=inner_content_ref,
                content_kind="raw_model_result",
                content_payload_hash=inner_content_hash,
                text=inner_text,
            )
        )
        metadata = {
            "contract": "character-interior-decision-audit.1",
            "decision_subject_hash": decision_subject_hash,
            "inner_decision_content_ref": inner_content_ref,
            "inner_decision_content_hash": inner_content_hash,
        }
        plan_response=(decision.decision.get("payload") or {}).get("completion",{}).get("plan_response")
        if plan_response is not None:
            from .chat_life_intent_contract import PlanResponseDraft
            from .world_plan_management import response_input,reader_for,role_proposal,role_audit_events
            pinned=self._ledger.project()
            bounds=response_input(ledger=self._ledger,projection=pinned,actor_ref=self._owner,
                reader=reader_for(self._ledger,self._owner,self._store),source_refs=(wake.event_id,))
            if bounds is None or _cursor(pinned)!=expected_cursor:
                raise ConcurrencyConflict("Plan target authority changed during life choice")
            metadata={**metadata,"life_proposal_id":proposal_id}
            operation=role_proposal(ledger=self._ledger,bounds=bounds,
                choice=PlanResponseDraft.model_validate_json(canonical_json(plan_response)),
                source_ref=wake.event_id,purpose="life_development_choice",
                proposal_id="proposal:life-development:character-interior-output:"+_digest({
                    "proposal_id":proposal_id,"inner_turn_id":decision.inner_turn_id}),
                context_json=canonical_json(metadata))
            events=role_audit_events(result=decision,proposal=operation,source=wake,
                logical_time=pinned.logical_time,route_reason_code="life_development.character_interior",
                router_version="character-interior-router.1")
            self._ledger.commit_at_cursor(events,expected_cursor=expected_cursor,
                commit_id="commit:life-development:character-interior-plan:"+_digest(operation.proposal_id))
            model=ModelResultRecordedPayload.model_validate_json(events[0].payload_json)
            return _RecordedCharacterInteriorDecision(inner_decision=decision,decision_subject_hash=decision_subject_hash,
                model_result_event_ref=events[0].event_id,model_result_event_hash=events[0].payload_hash,
                audit_proposal_event_ref=events[1].event_id,audit_proposal_event_hash=events[1].payload_hash,
                deliberation_result_id=model.deliberation_result_id,final_model_result_ref=model.model_result_ref,
                inner_decision_content_ref=inner_content_ref,inner_decision_content_hash=inner_content_hash)
        audit_proposal = MinimalProposal(
            proposal_id=(
                "proposal:life-development:character-interior-output:"
                + _digest(
                    {
                        "proposal_id": proposal_id,
                        "inner_turn_id": decision.inner_turn_id,
                    }
                )
            ),
            trigger_ref=wake.event_id,
            evaluated_world_revision=expected_cursor.world_revision,
            evidence_refs=(),
            proposed_changes=(),
            action_intents=(),
            confidence=10_000,
            brief_rationale="Persist one validated CharacterInterior decision.",
            source_model_result=model_result_ref,
            response_text=canonical_json(metadata),
            stance="answer_without_world_claims",
        )
        proposal_hash = audit_proposal.proposal_hash
        audit_json = model_audit_json(audit)
        deliberation_result_id = "deliberation:" + sha256(
            canonical_json(
                {
                    "capsule_id": decision.snapshot_hash,
                    "proposal_hash": proposal_hash,
                    "attempt_audits": [json.loads(audit_json)],
                }
            )
        )
        model_payload = ModelResultRecordedPayload(
            audit_contract="model-result-audit.1",
            model_result_ref=model_result_ref,
            deliberation_result_id=deliberation_result_id,
            proposal_hash=proposal_hash,
            model_call_id=lineage.model_call_id,
            parent_model_call_id=lineage.parent_model_call_id,
            attempt_id=decision.inner_turn_id,
            capsule_id=decision.snapshot_hash,
            trigger_ref=wake.event_id,
            evaluated_world_revision=expected_cursor.world_revision,
            attempt_index=0,
            attempt_count=1,
            audit_json=audit_json,
            audit_hash=sha256(audit_json),
        ).model_dump(mode="json")
        suffix = _digest(
            {
                "proposal_id": proposal_id,
                "inner_turn_id": decision.inner_turn_id,
                "model_call_id": lineage.model_call_id,
            }
        )
        model_event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=f"event:life-development:character-interior-result:{suffix}",
            world_id=self._ledger.world_id,
            event_type="ModelResultRecorded",
            logical_time=wake.logical_time,
            created_at=wake.created_at,
            actor=self._actor,
            source="world-v2:character-interior",
            trace_id=trace_id or wake.trace_id,
            causation_id=wake.event_id,
            correlation_id=correlation_id or wake.correlation_id,
            idempotency_key=(
                domain_idempotency_key(
                    event_type="ModelResultRecorded",
                    world_id=self._ledger.world_id,
                    payload=model_payload,
                )
                or f"life-development-character-interior-result:{suffix}"
            ),
            payload=model_payload,
        )
        proposal_payload = ProposalRecordedV2Payload(
            proposal_id=audit_proposal.proposal_id,
            proposal_kind=audit_proposal.proposal_kind,
            model_result_ref=model_result_ref,
            deliberation_result_id=deliberation_result_id,
            model_call_id=lineage.model_call_id,
            attempt_id=decision.inner_turn_id,
            capsule_id=decision.snapshot_hash,
            trigger_ref=wake.event_id,
            evaluated_world_revision=expected_cursor.world_revision,
            proposal_json=canonical_json(audit_proposal.model_dump(mode="json")),
            proposal_hash=proposal_hash,
        ).model_dump(mode="json")
        proposal_event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=f"event:life-development:character-interior-proposal:{suffix}",
            world_id=self._ledger.world_id,
            event_type="ProposalRecorded",
            logical_time=wake.logical_time,
            created_at=wake.created_at,
            actor=self._actor,
            source="world-v2:character-interior",
            trace_id=trace_id or wake.trace_id,
            causation_id=model_event.event_id,
            correlation_id=correlation_id or wake.correlation_id,
            idempotency_key=(
                domain_idempotency_key(
                    event_type="ProposalRecorded",
                    world_id=self._ledger.world_id,
                    payload=proposal_payload,
                )
                or f"life-development-character-interior-proposal:{suffix}"
            ),
            payload=proposal_payload,
        )
        self._ledger.commit_at_cursor(
            (model_event, proposal_event),
            expected_cursor=expected_cursor,
            commit_id=f"commit:life-development:character-interior:{suffix}",
        )
        return _RecordedCharacterInteriorDecision(
            inner_decision=decision,
            decision_subject_hash=decision_subject_hash,
            model_result_event_ref=model_event.event_id,
            model_result_event_hash=model_event.payload_hash,
            audit_proposal_event_ref=proposal_event.event_id,
            audit_proposal_event_hash=proposal_event.payload_hash,
            deliberation_result_id=deliberation_result_id,
            final_model_result_ref=model_result_ref,
            inner_decision_content_ref=inner_content_ref,
            inner_decision_content_hash=inner_content_hash,
        )

    def _recover_character_interior_decision(
        self,
        *,
        wake_event_ref: str,
        current_world_revision: int,
        decision_subject_hash: str,
    ) -> _RecordedCharacterInteriorDecision | None:
        """Recover a canonical InnerDecision, including its actual author lineage."""

        projection = self._ledger.project()
        terminals = tuple(
            item
            for item in projection.model_result_audits
            if item.trigger_ref == wake_event_ref
            and item.evaluated_world_revision == current_world_revision
            and item.proposal_hash is not None
        )
        for terminal in reversed(terminals):
            audit = RecordedModelResultAudit.model_validate_json(terminal.audit_json)
            context = audit.decision_context
            if (
                audit.route.reason_code != "life_development.character_interior"
                or audit.route.router_version != "character-interior-router.1"
                or context is None
                or (context.decision_subject_hash != decision_subject_hash and audit.character_interior_lineage is None)
                or terminal.attempt_count != 1
                or terminal.attempt_index != 0
            ):
                continue
            proposal_audits = tuple(
                item
                for item in projection.proposal_audits
                if item.deliberation_result_id == terminal.deliberation_result_id
                and item.model_result_ref == terminal.model_result_ref
            )
            if len(proposal_audits) != 1:
                raise ValueError("recoverable CharacterInterior audit lacks its proposal")
            proposal_audit = proposal_audits[0]
            try:
                envelope = json.loads(proposal_audit.proposal_json)
                from .world_plan_management import audit_context_metadata
                metadata = audit_context_metadata(envelope)
                inner_content_ref = metadata["inner_decision_content_ref"]
                inner_content_hash = metadata["inner_decision_content_hash"]
                if not isinstance(inner_content_ref, str) or not isinstance(
                    inner_content_hash, str
                ):
                    raise ValueError("CharacterInterior content descriptor is invalid")
                stored = self._store.read_exact(content_ref=inner_content_ref)
                if (
                    stored is None
                    or stored.content_kind != "raw_model_result"
                    or stored.content_payload_hash != inner_content_hash
                    or life_content_payload_hash(stored.text) != inner_content_hash
                ):
                    raise ValueError("CharacterInterior decision content is unavailable")
                inner_value = json.loads(stored.text)
                decision = InnerDecision.model_validate_json(canonical_json(inner_value))
            except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
                raise ValueError(
                    "recoverable CharacterInterior decision bytes are invalid"
                ) from exc
            lineage = decision.author_lineage
            expected_cursor = ProjectionCursor(
                world_revision=context.world_revision,
                deliberation_revision=context.deliberation_revision,
                ledger_sequence=context.ledger_sequence,
            )
            if (
                metadata.get("contract") != "character-interior-decision-audit.1"
                or metadata.get("decision_subject_hash") != decision_subject_hash
                or inner_content_hash != _digest(inner_value)
                or decision.status != "decided"
                or decision.decision is None
                or decision.snapshot_hash != terminal.capsule_id
                or decision.cursor != expected_cursor
                or lineage is None
                or lineage.model_call_id != audit.model_call_id
                or lineage.parent_model_call_id != audit.parent_model_call_id
                or lineage.model_id != audit.model_id
                or lineage.model_version != audit.model_version
                or lineage.request_hash.removeprefix("sha256:") != audit.request_hash
                or lineage.response_hash.removeprefix("sha256:") != audit.response_hash
                or proposal_audit.proposal_hash != terminal.proposal_hash
                or context.decision_subject_hash != (
                    _digest(inner_value) if envelope.get("schema_registry_version")=="world-v2-proposals.9"
                    and audit.character_interior_lineage is not None else decision_subject_hash)
            ):
                raise ValueError("recoverable CharacterInterior decision changed lineage")
            return _RecordedCharacterInteriorDecision(
                inner_decision=decision,
                decision_subject_hash=decision_subject_hash,
                model_result_event_ref=terminal.event_ref,
                model_result_event_hash=terminal.event_payload_hash,
                audit_proposal_event_ref=proposal_audit.event_ref,
                audit_proposal_event_hash=proposal_audit.event_payload_hash,
                deliberation_result_id=terminal.deliberation_result_id,
                final_model_result_ref=terminal.model_result_ref,
                inner_decision_content_ref=inner_content_ref,
                inner_decision_content_hash=inner_content_hash,
            )
        return None

    def _next_model_retry_ordinal(
        self,
        *,
        proposal_id: str,
        role: _LifeDevelopmentRole,
    ) -> int:
        suffix = _digest({"proposal_id": proposal_id, "model_role": role})
        prefix = f"attempt:life-development:{role}:{suffix}:"
        terminals = 0
        for item in self._ledger.project().model_result_audits:
            if (
                item.attempt_id.startswith(prefix)
                and item.attempt_index == item.attempt_count - 1
                and item.proposal_hash is None
            ):
                terminals += 1
        return terminals

    def _recoverable_review_subject_hash(
        self,
        *,
        proposal_id: str,
        role: Literal[
            "world_author_source_reviewer",
            "world_author_novel_origin_critic",
        ],
        current_world_revision: int,
        wake_event_ref: str,
        initial_messages: list[dict[str, str]],
        draft: LifeDevelopmentPossibilityDraft,
        raw: str,
        manifest: LifeDevelopmentCapabilityManifest,
        packet_contract: str,
        context_cursor: ProjectionCursor,
        wake: WorldEvent,
        succeeded: bool,
    ) -> str | None:
        """Recompile an audited review chain before treating it as replayable.

        A corrected review is a decision over both provider requests, not only
        the first evidence packet.  Rebuilding the corrective request from the
        exact first response makes compiler/feedback changes open a new chain
        while keeping the stable proposal family request/cursor/wake-bound.
        """

        suffix = _digest({"proposal_id": proposal_id, "model_role": role})
        prefix = f"attempt:life-development:{role}:{suffix}:"
        projection = self._ledger.project()
        terminals = tuple(
            item
            for item in projection.model_result_audits
            if item.attempt_id.startswith(prefix)
            and item.attempt_index == item.attempt_count - 1
            and (item.proposal_hash is not None) == succeeded
            and item.trigger_ref == wake_event_ref
            and item.evaluated_world_revision == current_world_revision
        )
        if succeeded:
            terminals = terminals[-1:]
        attempts_by_result = {item.deliberation_result_id: [] for item in terminals}
        if not attempts_by_result:
            return None
        for item in projection.model_result_audits:
            if item.deliberation_result_id in attempts_by_result:
                attempts_by_result[item.deliberation_result_id].append(item)
        for terminal in reversed(terminals):
            attempt_projections = tuple(sorted(
                attempts_by_result[terminal.deliberation_result_id],
                key=lambda item: item.attempt_index,
            ))
            if len(attempt_projections) != terminal.attempt_count or tuple(
                item.attempt_index for item in attempt_projections
            ) != tuple(range(terminal.attempt_count)):
                continue
            audits = tuple(
                RecordedModelResultAudit.model_validate_json(item.audit_json)
                for item in attempt_projections
            )
            # Historical deterministic checks established reference existence only.
            # They remain readable on committed history, but cannot authorize an
            # unfinished candidate under the semantic review boundary.
            if any(audit.model_id in {
                "deterministic:life-source-closure", "deterministic:life-novel-origin",
            } for audit in audits):
                continue
            request_hashes = self._recompiled_review_request_hashes(
                role=role,
                initial_messages=initial_messages,
                draft=draft,
                audits=audits,
            )
            if request_hashes is None or request_hashes != tuple(
                item.request_hash for item in audits
            ):
                continue
            if role == "world_author_source_reviewer":
                subject_hash = _source_closure_subject_hash(
                    raw=raw,
                    manifest=manifest,
                    packet_contract=packet_contract,
                    review_request_hashes=request_hashes,
                    context_cursor=context_cursor,
                    wake=wake,
                )
            else:
                subject_hash = _novel_origin_subject_hash(
                    raw=raw,
                    manifest=manifest,
                    packet_contract=packet_contract,
                    review_request_hashes=request_hashes,
                    context_cursor=context_cursor,
                    wake=wake,
                )
            decision_context = audits[0].decision_context
            if (
                decision_context is None
                or any(item.decision_context != decision_context for item in audits)
                or decision_context.decision_subject_hash != subject_hash
                or decision_context.world_revision != current_world_revision
            ):
                continue
            return subject_hash
        return None

    def _recompiled_review_request_hashes(
        self,
        *,
        role: Literal[
            "world_author_source_reviewer",
            "world_author_novel_origin_critic",
        ],
        initial_messages: list[dict[str, str]],
        draft: LifeDevelopmentPossibilityDraft,
        audits: tuple[RecordedModelResultAudit, ...],
    ) -> tuple[str, ...] | None:
        initial_hash = _messages_hash(initial_messages)
        if len(audits) == 1:
            return (initial_hash,)
        if len(audits) != 2:
            return None
        first = audits[0]
        storage = first.response_storage
        if (
            storage is None
            or storage.disposition != "stored_exact"
            or storage.truncated
            or storage.content_ref is None
            or storage.content_payload_hash is None
            or first.response_hash != storage.content_payload_hash
        ):
            return None
        stored = self._store.read_exact(content_ref=storage.content_ref)
        if (
            stored is None
            or stored.content_kind != "raw_model_result"
            or stored.content_payload_hash != storage.content_payload_hash
            or life_content_payload_hash(stored.text) != first.response_hash
        ):
            return None
        try:
            if role == "world_author_source_reviewer":
                decode_historical_general_closure(
                    raw=stored.text,
                    draft=draft,
                )
            else:
                decode_historical_focused_origin(
                    raw=stored.text,
                    draft=draft,
                )
        except LifeDevelopmentSourceClosureError as exc:
            correction = (
                life_development_source_closure_correction_message(
                    raw=stored.text,
                    error=exc,
                    draft=draft,
                )
                if role == "world_author_source_reviewer"
                else life_development_novel_origin_correction_message(
                    error=exc,
                    draft=draft,
                )
            )
        else:
            # A two-attempt record whose first bytes now parse successfully no
            # longer has the same deterministic correction lineage.
            return None
        correction_messages = [
            *initial_messages,
            {"role": "assistant", "content": stored.text},
            correction,
        ]
        return (initial_hash, _messages_hash(correction_messages))

    def _recover_terminal_model_failure(
        self,
        *,
        proposal_id: str,
        role: _LifeDevelopmentRole,
        wake_event_ref: str,
        current_world_revision: int,
        expected_subject_hash: str,
    ) -> bool:
        """Recognize one complete failed chain without repeating provider I/O."""

        return (
            self._recover_terminal_model_failure_code(
                proposal_id=proposal_id,
                role=role,
                wake_event_ref=wake_event_ref,
                current_world_revision=current_world_revision,
                expected_subject_hash=expected_subject_hash,
            )
            is not None
        )

    def _recover_terminal_model_failure_code(
        self,
        *,
        proposal_id: str,
        role: _LifeDevelopmentRole,
        wake_event_ref: str,
        current_world_revision: int,
        expected_subject_hash: str,
    ) -> str | None:
        """Return the durable terminal cause for one exact failed model chain."""

        suffix = _digest({"proposal_id": proposal_id, "model_role": role})
        role_prefix = f"attempt:life-development:{role}:{suffix}:"
        projection = self._ledger.project()
        terminals = tuple(
            item
            for item in projection.model_result_audits
            if item.attempt_id.startswith(role_prefix)
            and item.attempt_index == item.attempt_count - 1
            and item.proposal_hash is None
            and item.trigger_ref == wake_event_ref
            and item.evaluated_world_revision == current_world_revision
        )
        for terminal in reversed(terminals):
            attempt_projections = tuple(
                sorted(
                    (
                        item
                        for item in projection.model_result_audits
                        if item.deliberation_result_id == terminal.deliberation_result_id
                    ),
                    key=lambda item: item.attempt_index,
                )
            )
            if len(attempt_projections) != terminal.attempt_count or tuple(
                item.attempt_index for item in attempt_projections
            ) != tuple(range(terminal.attempt_count)):
                continue
            audits = tuple(
                RecordedModelResultAudit.model_validate_json(item.audit_json)
                for item in attempt_projections
            )
            decision_context = audits[0].decision_context
            if (
                decision_context is None
                or any(item.decision_context != decision_context for item in audits)
                or decision_context.decision_subject_hash != expected_subject_hash
                or decision_context.world_revision != current_world_revision
            ):
                continue
            context_cursor = ProjectionCursor(
                world_revision=decision_context.world_revision,
                deliberation_revision=decision_context.deliberation_revision,
                ledger_sequence=decision_context.ledger_sequence,
            )
            epoch = _digest(
                {
                    "attempt_request_hashes": [attempt.request_hash for attempt in audits],
                    "capsule_id": terminal.capsule_id,
                    "context_cursor": context_cursor.model_dump(mode="json"),
                    "proposal_id": proposal_id,
                    "role": role,
                }
            )
            retry_prefix = f"attempt:life-development:{role}:{suffix}:epoch:{epoch}:retry:"
            retry_ordinal = terminal.attempt_id.removeprefix(retry_prefix)
            if (
                not terminal.attempt_id.startswith(retry_prefix)
                or not retry_ordinal.isascii()
                or not retry_ordinal.isdecimal()
                or any(attempt.attempt_id != terminal.attempt_id for attempt in audits)
            ):
                continue
            return audits[-1].failure_code or "unknown_terminal_failure"
        return None

    def _recover_successful_model_run(
        self,
        *,
        proposal_id: str,
        role: _LifeDevelopmentRole,
        current_world_revision: int,
        expected_subject_hash: str,
    ) -> (
        tuple[
            str,
            int,
            _RecordedDeliberation,
            _PinnedIdentity,
            LifeDevelopmentCapabilityManifest | None,
        ]
        | None
    ):
        """Resume only an exact, already-audited deliberation at the same World."""

        suffix = _digest({"proposal_id": proposal_id, "model_role": role})
        prefix = f"attempt:life-development:{role}:{suffix}:"
        projection = self._ledger.project()
        terminals = [
            item
            for item in projection.model_result_audits
            if item.attempt_id.startswith(prefix)
            and item.attempt_index == item.attempt_count - 1
            and item.proposal_hash is not None
            and item.evaluated_world_revision == current_world_revision
        ]
        if not terminals:
            return None
        terminal = terminals[-1]
        attempts = tuple(
            sorted(
                (
                    item
                    for item in projection.model_result_audits
                    if item.deliberation_result_id == terminal.deliberation_result_id
                ),
                key=lambda item: item.attempt_index,
            )
        )
        if len(attempts) != terminal.attempt_count or tuple(
            item.attempt_index for item in attempts
        ) != tuple(range(terminal.attempt_count)):
            raise ValueError("recoverable Life Development audit is incomplete")
        proposal_audits = tuple(
            item
            for item in projection.proposal_audits
            if item.deliberation_result_id == terminal.deliberation_result_id
        )
        if len(proposal_audits) != 1:
            raise ValueError("recoverable Life Development audit lacks its exact proposal")
        audit_proposal = proposal_audits[0]
        proposal_value = json.loads(audit_proposal.proposal_json)
        response_text = proposal_value.get("response_text")
        if not isinstance(response_text, str):
            raise ValueError("recoverable Life Development metadata is absent")
        metadata = json.loads(response_text)
        context_identity = metadata.get("context_identity")
        raw_content_refs = metadata.get("raw_content_refs")
        request_hashes = metadata.get("request_hashes")
        response_hashes = metadata.get("response_hashes")
        repair_ordinal_value = metadata.get("repair_ordinal", len(attempts) - 1)
        if metadata.get("model_role") != role:
            raise ValueError("recoverable Life Development metadata changed its role")
        if metadata.get("decision_subject_hash") != expected_subject_hash:
            return None
        if (
            not isinstance(context_identity, dict)
            or not isinstance(raw_content_refs, list)
            or not isinstance(request_hashes, list)
            or not isinstance(response_hashes, list)
            or len(raw_content_refs) != len(attempts)
            or len(request_hashes) != len(attempts)
            or len(response_hashes) != len(attempts)
            or not isinstance(repair_ordinal_value, int)
            or isinstance(repair_ordinal_value, bool)
            or repair_ordinal_value < 0
            or repair_ordinal_value > 1
        ):
            raise ValueError("recoverable Life Development metadata changed its lineage")
        recorded_audits = tuple(
            RecordedModelResultAudit.model_validate_json(item.audit_json) for item in attempts
        )
        if (
            request_hashes != [item.request_hash for item in recorded_audits]
            or response_hashes != [item.response_hash for item in recorded_audits]
            or context_identity.get("capsule_id") != terminal.capsule_id
        ):
            raise ValueError("recoverable Life Development metadata is not audit-bound")
        cursor = ProjectionCursor.model_validate(context_identity.get("context_cursor"))
        if cursor.world_revision != current_world_revision:
            return None
        final_ref = raw_content_refs[-1]
        final_hash = recorded_audits[-1].response_hash
        if not isinstance(final_ref, str) or not isinstance(final_hash, str):
            raise ValueError("recoverable Life Development result has no bytes")
        stored = self._store.read_exact(content_ref=final_ref)
        if (
            stored is None
            or stored.content_payload_hash != final_hash
            or life_content_payload_hash(stored.text) != final_hash
        ):
            raise ValueError("recoverable Life Development result sidecar is unavailable")
        final_storage = recorded_audits[-1].response_storage
        if final_storage is None:
            if stored.content_kind != "outcome_candidate":
                raise ValueError("legacy Life Development result changed its content kind")
        elif (
            final_storage.disposition != "stored_exact"
            or final_storage.content_kind != "raw_model_result"
            or final_storage.content_ref != final_ref
            or final_storage.content_payload_hash != final_hash
            or final_storage.original_response_hash != final_hash
            or final_storage.original_utf8_bytes != len(stored.text.encode("utf-8"))
            or final_storage.original_characters != len(stored.text)
            or final_storage.truncated
            or stored.content_kind != "raw_model_result"
        ):
            raise ValueError("recoverable Life Development result storage binding changed")
        model_content_hash = context_identity.get("model_content_hash")
        snapshot_hash = context_identity.get("snapshot_hash")
        if not isinstance(model_content_hash, str) or not isinstance(
            snapshot_hash,
            str,
        ):
            raise ValueError("recoverable Life Development context identity is incomplete")
        manifest_binding = metadata.get("capability_manifest_binding")
        manifest_ref: str | None = None
        manifest_hash: str | None = None
        manifest_value: dict[str, object] | None = None
        manifest: LifeDevelopmentCapabilityManifest | None = None
        if manifest_binding is not None:
            stored_manifest, manifest = read_capability_manifest_audit(
                content_store=self._store, binding=manifest_binding,
            )
            manifest_value = json.loads(stored_manifest.text)
            manifest_ref = stored_manifest.content_ref
            manifest_hash = stored_manifest.content_payload_hash
        request_bindings = None
        if (
            role == "world_author"
            and manifest is not None
            and manifest.outcome_contract == "world-consequence.2"
        ):
            raw_bindings = metadata.get("request_bindings")
            if not isinstance(raw_bindings, list) or len(raw_bindings) != len(recorded_audits):
                raise ValueError("recoverable World Author request bindings are absent")
            request_bindings = tuple(
                WorldAuthorRequestBinding.model_validate(value) for value in raw_bindings
            )
            for request_binding, recorded_audit in zip(
                request_bindings, recorded_audits, strict=True,
            ):
                read_world_author_request(
                    content_store=self._store,
                    binding=request_binding,
                    expected_request_hash=recorded_audit.request_hash,
                )
        elif "request_bindings" in metadata:
            raise ValueError("historical author request cannot be upgraded during recovery")
        consequence_content_hashes = metadata.get("world_consequence_content_hashes")
        if consequence_content_hashes is not None:
            if (
                request_bindings is None
                or not isinstance(consequence_content_hashes, list)
                or not 2 <= len(consequence_content_hashes) <= 4
                or any(not isinstance(value, str) or len(value) != 64 for value in consequence_content_hashes)
            ):
                raise ValueError("recoverable world consequence output hashes are invalid")
        binding = _RecordedDeliberation(
            role=role,
            capsule_id=terminal.capsule_id,
            context_cursor=cursor,
            request_hashes=tuple(request_hashes),
            response_hashes=tuple(response_hashes),
            raw_content_refs=tuple(raw_content_refs),
            model_result_event_refs=tuple(item.event_ref for item in attempts),
            model_result_event_hashes=tuple(item.event_payload_hash for item in attempts),
            audit_proposal_event_ref=audit_proposal.event_ref,
            audit_proposal_event_hash=audit_proposal.event_payload_hash,
            deliberation_result_id=terminal.deliberation_result_id,
            final_model_result_ref=terminal.model_result_ref,
            context_model_content_hash=model_content_hash,
            context_snapshot_hash=snapshot_hash,
            decision_subject_hash=expected_subject_hash,
            capability_manifest=manifest_value,
            capability_manifest_content_ref=manifest_ref,
            capability_manifest_content_hash=manifest_hash,
            request_bindings=request_bindings,
            event_detail_program_hash=metadata.get("event_detail_program_hash"),
            world_consequence_content_hashes=(
                tuple(consequence_content_hashes) if consequence_content_hashes is not None else None
            ),
        )
        capsule = _PinnedIdentity(
            capsule_id=terminal.capsule_id,
            snapshot_hash=snapshot_hash,
            world_revision=cursor.world_revision,
            deliberation_revision=cursor.deliberation_revision,
            ledger_sequence=cursor.ledger_sequence,
            model_content_json="",
        )
        return (
            stored.text,
            repair_ordinal_value,
            binding,
            capsule,
            manifest,
        )

    def _materialize_content(
        self,
        *,
        proposal_id: str,
        draft: LifeDevelopmentPossibilityDraft,
        distinguish_draft: bool = False,
    ) -> tuple[
        tuple[StoredLifeContent, ...],
        tuple[dict[str, str], ...],
        tuple[OutcomeCandidateDescriptor, ...],
    ]:
        # A completion family survives new Clock wakes. An uncommitted
        # candidate may leave immutable sidecars after a CAS conflict, so a
        # newly authored draft needs distinct content refs. Effect IDs remain
        # tied to the completion, and historical ordinary refs stay unchanged.
        suffix = _digest(
            {"proposal_id": proposal_id, "completed_activity_draft": draft.model_dump(mode="json")}
            if distinguish_draft else proposal_id
        )
        records: list[StoredLifeContent] = []
        bindings: list[dict[str, str]] = []

        def store_binding(
            *,
            role: str,
            ref: str,
            text: str,
            content_kind: LifeContentKind = "outcome_candidate",
        ) -> None:
            payload_hash = life_content_payload_hash(text)
            records.append(
                StoredLifeContent(
                    content_ref=ref,
                    content_kind=content_kind,
                    content_payload_hash=payload_hash,
                    text=text,
                )
            )
            bindings.append(
                {
                    "role": role,
                    "content_ref": ref,
                    "content_payload_hash": payload_hash,
                }
            )

        premise_ref = f"content:life-development:premise:{suffix}"
        store_binding(role="premise", ref=premise_ref, text=draft.premise)
        candidates: list[OutcomeCandidateDescriptor] = []
        for index, outcome in enumerate(draft.outcomes, start=1):
            outcome_ref = f"content:life-development:outcome:{suffix}:{index}"
            outcome_hash = life_content_payload_hash(outcome.content_text)
            store_binding(
                role=f"outcome:{index}",
                ref=outcome_ref,
                text=outcome.content_text,
            )
            provisional: list[ProvisionalNpcIntroductionDescriptor] = []
            for npc_index, npc in enumerate(outcome.provisional_npcs, start=1):
                summary_ref = (
                    f"content:life-development:provisional-npc:{suffix}:{index}:{npc_index}"
                )
                summary_hash = life_content_payload_hash(npc.summary)
                store_binding(
                    role=f"outcome:{index}:provisional_npc:{npc_index}",
                    ref=summary_ref,
                    text=npc.summary,
                    content_kind="provisional_npc_introduction",
                )
                provisional.append(
                    ProvisionalNpcIntroductionDescriptor.create(
                        provisional_entity_ref="provisional:npc:"
                        + _digest(
                            {
                                "world_id": self._ledger.world_id,
                                "proposal_id": proposal_id,
                                "candidate_index": index,
                                "local_ref": npc.local_ref,
                            }
                        ),
                        summary_content_ref=summary_ref,
                        summary_payload_hash=summary_hash,
                        narrative_tags=npc.narrative_tags,
                        privacy_class=npc.privacy_class,
                    )
                )
            provisional_places: list[ProvisionalPlaceIntroductionDescriptor] = []
            for place_index, place in enumerate(outcome.provisional_places, start=1):
                summary_ref = (
                    f"content:life-development:provisional-place:{suffix}:{index}:{place_index}"
                )
                summary_hash = life_content_payload_hash(place.summary)
                store_binding(
                    role=f"outcome:{index}:provisional_place:{place_index}",
                    ref=summary_ref,
                    text=place.summary,
                    content_kind="provisional_place_introduction",
                )
                provisional_places.append(
                    ProvisionalPlaceIntroductionDescriptor.create(
                        provisional_place_ref="provisional:place:"
                        + _digest(
                            {
                                "world_id": self._ledger.world_id,
                                "proposal_id": proposal_id,
                                "candidate_index": index,
                                "local_ref": place.local_ref,
                            }
                        ),
                        summary_content_ref=summary_ref,
                        summary_payload_hash=summary_hash,
                        narrative_tags=place.narrative_tags,
                        timezone_name=place.timezone_name,
                        privacy_class=place.privacy_class,
                    )
                )
            if outcome.dynamic_life_direction is not None:
                store_binding(
                    role=f"outcome:{index}:dynamic_life_direction",
                    ref=f"content:life-development:dynamic-arc:{suffix}:{index}",
                    text=outcome.dynamic_life_direction.summary,
                    content_kind="dynamic_life_arc_context",
                )
            candidates.append(
                OutcomeCandidateDescriptor(
                    candidate_result_ref=(f"candidate:life-development:{suffix}:{index}"),
                    result_id=f"result:life-development:{suffix}:{index}",
                    result_payload_ref=(f"content:life-development:result:{suffix}:{index}"),
                    result_payload_hash=outcome_hash,
                    result_contract=(
                        "world-consequence.2" if outcome.world_consequence is not None else None
                    ),
                    privacy_class=outcome.privacy_class,
                    content_ref=outcome_ref,
                    content_payload_hash=outcome_hash,
                    causal_authority=draft.outcome_resolution_authority,
                    relative_plausibility_weight=outcome.relative_plausibility_weight,
                    provisional_npc_introductions=tuple(provisional),
                    provisional_place_introductions=tuple(provisional_places),
                    objective_biographical_transition=(
                        BiographicalCoordinateReplacement.create(
                            coordinate_ref=(
                                outcome.objective_biographical_transition.coordinate_ref
                            ),
                            summary=outcome.objective_biographical_transition.summary,
                            context_tags=(outcome.objective_biographical_transition.context_tags),
                            replaces_context_tag_prefixes=(
                                outcome.objective_biographical_transition.replaces_context_tag_prefixes
                            ),
                            privacy_class=(outcome.objective_biographical_transition.privacy_class),
                        )
                        if outcome.objective_biographical_transition is not None
                        else None
                    ),
                    dynamic_life_arc_context=(
                        DynamicLifeArcContextDescriptor.create(
                            summary_content_ref=(
                                f"content:life-development:dynamic-arc:{suffix}:{index}"
                            ),
                            summary_payload_hash=life_content_payload_hash(
                                outcome.dynamic_life_direction.summary
                            ),
                            narrative_tags=outcome.dynamic_life_direction.narrative_tags,
                            duration_days=outcome.dynamic_life_direction.duration_days,
                            privacy_class=outcome.dynamic_life_direction.privacy_class,
                            context_tags=outcome.dynamic_life_direction.context_tags,
                            supersedes_context_tag_prefixes=(
                                outcome.dynamic_life_direction.supersedes_context_tag_prefixes
                            ),
                        )
                        if outcome.dynamic_life_direction is not None
                        else None
                    ),
                )
            )
        return tuple(records), tuple(bindings), tuple(candidates)

    @staticmethod
    def _occurrence_privacy_ceiling(*, draft, projection) -> PrivacyClass:
        """Never let a proposed occurrence weaken a participant NPC's privacy.

        Design invariant: privacy ceiling is the strictest value across all
        evidence, participants, and the role's own choice.  The reducer
        rejects a weaker visibility, so compute the ceiling here instead of
        surfacing a hard failure that aborts the whole ecology pass.
        """

        rank = {
            "public": 0,
            "shareable": 1,
            "personal": 2,
            "private": 3,
            "withhold": 4,
        }
        ceiling = draft.privacy_class
        for npc in getattr(projection, "npcs", ()):
            npc_ref = f"npc:{getattr(npc, 'npc_id', None)}"
            if npc_ref in draft.entity_refs and rank[npc.privacy_class] > rank[ceiling]:
                ceiling = npc.privacy_class
        return ceiling

    @staticmethod
    def _evidence_refs(
        *,
        projection,
        anchor_refs: tuple[str, ...],
        location_authority_refs: tuple[str, ...] = (),
        claim_purpose: Literal["current_fact", "future_plan"],
    ) -> tuple[EvidenceRef, ...]:
        authority = {item.event_id: item for item in projection.committed_world_event_refs}
        return tuple(
            EvidenceRef(
                ref_id=ref,
                evidence_type="committed_world_event",
                claim_purpose=claim_purpose,
                source_world_revision=authority[ref].world_revision,
                immutable_hash=authority[ref].payload_hash,
            )
            for ref in tuple(
                sorted(
                    {
                        *anchor_refs,
                        *(ref for ref in location_authority_refs if ref in authority),
                    }
                )
            )
        )

    @staticmethod
    def _policy_refs(
        *,
        projection,
        location_authority_refs: tuple[str, ...],
    ) -> tuple[str, ...]:
        committed_refs = {item.event_id for item in projection.committed_world_event_refs}
        return tuple(
            sorted(
                {
                    "policy:life-development-v1",
                    *(ref for ref in location_authority_refs if ref not in committed_refs),
                }
            )
        )

    async def _source_close_world_author_result(
        self,
        *,
        proposal_id: str,
        wake: WorldEvent,
        capsule,
        context: dict[str, object],
        context_cursor: ProjectionCursor,
        manifest: LifeDevelopmentCapabilityManifest,
        draft: LifeDevelopmentWorldDraft,
        raw: str,
        repair_ordinal: int,
        author_deliberation: _RecordedDeliberation,
        trace_id: str,
        correlation_id: str,
    ) -> _SourceClosedWorldAuthorResult | LifeDevelopmentResult:
        """Adjudicate factual source closure without taking over World authorship."""

        if isinstance(draft, LifeDevelopmentNoOpDraft):
            return _SourceClosedWorldAuthorResult(
                draft=draft,
                raw=raw,
                repair_ordinal=repair_ordinal,
                author_deliberation=author_deliberation,
            )
        try:
            execution_authority = self._original_consequence_review_evidence(
                manifest=manifest, draft=draft, raw=raw,
                author_deliberation=author_deliberation,
            )
        except ValueError:
            return LifeDevelopmentResult(
                status="technical_failure",
                reason_code="life_development.world_consequence_author_evidence_unavailable",
            )
        reviewed = await self._review_world_author_candidate(
            proposal_id=proposal_id,
            wake=wake,
            capsule=capsule,
            context=context,
            context_cursor=context_cursor,
            manifest=manifest,
            draft=draft,
            raw=raw,
            execution_authority=execution_authority,
            trace_id=trace_id,
            correlation_id=correlation_id,
        )
        if isinstance(reviewed, LifeDevelopmentResult):
            return reviewed
        review, review_deliberation = reviewed
        novel_origin_review: LifeDevelopmentNovelOriginReview | None = None
        novel_origin_deliberation: _RecordedDeliberation | None = None
        if review.decision == "supported":
            focused = await self._review_world_author_candidate(
                kind="novel_origin",
                proposal_id=proposal_id,
                wake=wake,
                capsule=capsule,
                context=context,
                context_cursor=context_cursor,
                manifest=manifest,
                draft=draft,
                raw=raw,
                execution_authority=execution_authority,
                trace_id=trace_id,
                correlation_id=correlation_id,
            )
            if isinstance(focused, LifeDevelopmentResult):
                return focused
            novel_origin_review, novel_origin_deliberation = focused
            if novel_origin_review is None or novel_origin_review.decision == "supported":
                return _SourceClosedWorldAuthorResult(
                    draft=draft,
                    raw=raw,
                    repair_ordinal=repair_ordinal,
                    author_deliberation=author_deliberation,
                    source_closure_review=review,
                    source_closure_deliberation=review_deliberation,
                    novel_origin_review=novel_origin_review,
                    novel_origin_deliberation=novel_origin_deliberation,
                )

        rejection_review: LifeDevelopmentSourceClosureReview | LifeDevelopmentNovelOriginReview = (
            novel_origin_review or review
        )
        rejection_deliberation = novel_origin_deliberation or review_deliberation

        rewrite_proposal_id = (
            proposal_id
            + ":source-rewrite:"
            + _digest(
                {
                    "rejected_world_author_raw_hash": _digest(raw),
                    "rejection_decision_subject_hash": (
                        rejection_deliberation.decision_subject_hash
                    ),
                    "source_closure_coordinates": _world_author_rejection_coordinates(
                        rejection_review
                    ),
                }
            )
        )
        rewrite_subject_hash = _digest(
            {
                "role": "world_author",
                "source_closure_coordinates": _world_author_rejection_coordinates(rejection_review),
                "rejection_decision_subject_hash": (rejection_deliberation.decision_subject_hash),
                "rejected_world_author_raw_hash": _digest(raw),
                "capability_manifest_hash": manifest.manifest_hash,
            }
        )
        projection = self._ledger.project()
        if projection.world_revision != context_cursor.world_revision:
            return LifeDevelopmentResult(
                status="stale_prefix",
                reason_code="life_development.source_closure_result_stale",
            )
        recovered_rewrite = self._recover_successful_model_run(
            proposal_id=rewrite_proposal_id,
            role="world_author",
            current_world_revision=projection.world_revision,
            expected_subject_hash=rewrite_subject_hash,
        )
        if recovered_rewrite is None and self._recover_terminal_model_failure(
            proposal_id=rewrite_proposal_id,
            role="world_author",
            wake_event_ref=wake.event_id,
            current_world_revision=projection.world_revision,
            expected_subject_hash=rewrite_subject_hash,
        ):
            return LifeDevelopmentResult(
                status="technical_failure",
                reason_code="life_development.world_author_source_rewrite_unavailable",
            )
        if recovered_rewrite is None:
            if manifest.outcome_contract != "world-consequence.2":
                _LOG.warning(
                    "life development source closure unsupported; rejecting without a rewrite call"
                )
                return LifeDevelopmentResult(
                    status="technical_failure",
                    reason_code="life_development.source_closure_rejected",
                )
            rewrite_run = await self._world_consequence_source_rewrite(
                manifest=manifest, logical_time=wake.logical_time,
                rejected_raw=raw, review=rejection_review,
                author_deliberation=author_deliberation,
            )
            try:
                self._record_model_run(
                    proposal_id=rewrite_proposal_id, role="world_author", run=rewrite_run,
                    wake=wake, capsule=capsule, manifest=manifest,
                    decision_subject_hash=rewrite_subject_hash,
                    expected_cursor=context_cursor, commit_cursor=_cursor(self._ledger.project()),
                    trace_id=trace_id, correlation_id=correlation_id,
                )
            except ConcurrencyConflict:
                return LifeDevelopmentResult(
                    status="stale_prefix", reason_code="life_development.model_result_prefix_stale",
                )
            if not rewrite_run.succeeded:
                return LifeDevelopmentResult(
                    status="technical_failure",
                    reason_code="life_development.world_author_source_rewrite_unavailable",
                )
            recovered_rewrite = self._recover_successful_model_run(
                proposal_id=rewrite_proposal_id, role="world_author",
                current_world_revision=context_cursor.world_revision,
                expected_subject_hash=rewrite_subject_hash,
            )
            if recovered_rewrite is None:
                raise ValueError("recorded consequence rewrite is not recoverable")
        (
            rewritten_raw,
            rewrite_repair_ordinal,
            rewrite_deliberation,
            _rewrite_capsule,
            recovered_manifest,
        ) = recovered_rewrite
        if recovered_manifest is None:
            raise ValueError("recovered World Author source rewrite lacks its manifest")
        manifest = recovered_manifest
        rewritten_draft = parse_world_author_draft(
            raw=rewritten_raw,
            manifest=manifest,
            logical_time=wake.logical_time,
        )
        if (
            not isinstance(
                rewritten_draft,
                (LifeDevelopmentNoOpDraft, LifeDevelopmentPossibilityDraft),
            )
            or rewritten_raw is None
        ):
            raise ValueError("validated World Author source rewrite has no usable draft")
        total_repair_ordinal = repair_ordinal + 1 + rewrite_repair_ordinal
        if isinstance(rewritten_draft, LifeDevelopmentNoOpDraft):
            return _SourceClosedWorldAuthorResult(
                draft=rewritten_draft,
                raw=rewritten_raw,
                repair_ordinal=total_repair_ordinal,
                author_deliberation=rewrite_deliberation,
            )

        try:
            execution_authority = self._original_consequence_review_evidence(
                manifest=manifest, draft=rewritten_draft, raw=rewritten_raw,
                author_deliberation=rewrite_deliberation,
            )
        except ValueError:
            return LifeDevelopmentResult(
                status="technical_failure",
                reason_code="life_development.world_consequence_author_evidence_unavailable",
            )
        corrected_reviewed = await self._review_world_author_candidate(
            proposal_id=proposal_id,
            wake=wake,
            capsule=capsule,
            context=context,
            context_cursor=context_cursor,
            manifest=manifest,
            draft=rewritten_draft,
            raw=rewritten_raw,
            execution_authority=execution_authority,
            trace_id=trace_id,
            correlation_id=correlation_id,
        )
        if isinstance(corrected_reviewed, LifeDevelopmentResult):
            return corrected_reviewed
        corrected_review, corrected_review_deliberation = corrected_reviewed
        if corrected_review.decision != "supported":
            _LOG.warning(
                "World Author source rewrite remained unsupported decision=%s",
                corrected_review.decision,
            )
            return LifeDevelopmentResult(
                status="technical_failure",
                reason_code="life_development.world_author_source_closure_rejected",
            )
        corrected_novel_review: LifeDevelopmentNovelOriginReview | None = None
        corrected_novel_deliberation: _RecordedDeliberation | None = None
        corrected_focused = await self._review_world_author_candidate(
            kind="novel_origin",
            proposal_id=proposal_id,
            wake=wake,
            capsule=capsule,
            context=context,
            context_cursor=context_cursor,
            manifest=manifest,
            draft=rewritten_draft,
            raw=rewritten_raw,
            execution_authority=execution_authority,
            trace_id=trace_id,
            correlation_id=correlation_id,
        )
        if isinstance(corrected_focused, LifeDevelopmentResult):
            return corrected_focused
        corrected_novel_review, corrected_novel_deliberation = corrected_focused
        if corrected_novel_review.decision != "supported":
            _LOG.warning(
                "World Author source rewrite retained invalid novel origin decision=%s",
                corrected_novel_review.decision,
            )
            return LifeDevelopmentResult(
                status="technical_failure",
                reason_code="life_development.world_author_source_closure_rejected",
            )
        return _SourceClosedWorldAuthorResult(
            draft=rewritten_draft,
            raw=rewritten_raw,
            repair_ordinal=total_repair_ordinal,
            author_deliberation=rewrite_deliberation,
            source_closure_review=corrected_review,
            source_closure_deliberation=corrected_review_deliberation,
            novel_origin_review=corrected_novel_review,
            novel_origin_deliberation=corrected_novel_deliberation,
        )

    async def _review_world_author_candidate(
        self,
        *,
        proposal_id: str,
        wake: WorldEvent,
        capsule,
        context: dict[str, object],
        context_cursor: ProjectionCursor,
        manifest: LifeDevelopmentCapabilityManifest,
        draft: LifeDevelopmentPossibilityDraft,
        raw: str,
        execution_authority: dict[str, object] | None = None,
        trace_id: str,
        correlation_id: str,
        kind: Literal["source_closure", "novel_origin"] = "source_closure",
    ) -> tuple[
        LifeDevelopmentSourceClosureReview | LifeDevelopmentNovelOriginReview,
        _RecordedDeliberation,
    ] | LifeDevelopmentResult:
        """Admit/recover either review through one durable audit lifecycle.

        Evidence compilation, model identity and historical decoders remain
        purpose-specific. Recovery, failure recording and CAS use one path.
        """
        novel = kind == "novel_origin"
        if novel:
            reviewer = self._novel_origin_critic
            role = "world_author_novel_origin_critic"
            suffix = ":novel-origin-review:"
            hash_subject = _novel_origin_subject_hash
            decode_review = decode_historical_focused_origin
            review_type = LifeDevelopmentNovelOriginReview
            label = "novel-origin"
            missing_code = "life_development.world_consequence_critic_not_configured"
            evidence_code = "life_development.novel_origin_context_unavailable"
            stale_code = "life_development.novel_origin_context_stale"
            invalid_code = "life_development.novel_origin_critic_invalid_contract"
            unavailable_code = "life_development.novel_origin_critic_unavailable"
        else:
            reviewer = self._source_closure_reviewer
            role = "world_author_source_reviewer"
            suffix = ":source-review:"
            hash_subject = _source_closure_subject_hash
            decode_review = decode_historical_general_closure
            review_type = LifeDevelopmentSourceClosureReview
            label = "source-closure"
            missing_code = "life_development.source_closure_reviewer_not_configured"
            evidence_code = "life_development.source_closure_evidence_unavailable"
            stale_code = "life_development.source_closure_context_stale"
            invalid_code = "life_development.source_closure_reviewer_invalid_contract"
            unavailable_code = "life_development.source_closure_reviewer_unavailable"
        if reviewer is None:
            return LifeDevelopmentResult(status="technical_failure", reason_code=missing_code)
        review_context = context
        if novel and (
            manifest.version == SOURCE_BOUND_LIFE_REVIEW_MANIFEST_VERSION
            and manifest.outcome_contract == "world-consequence.2"
        ):
            try:
                review_context = {**context, **compile_life_review_context(capsule)}
            except (TypeError, ValueError):
                return LifeDevelopmentResult(status="technical_failure", reason_code=evidence_code)
        from .world_consequence_authoring_context import read_registered_npc_identity_sources
        cited_pinned_materials = ()
        try:
            if not novel:
                cited_events, cited_pinned_materials = self._source_closure_cited_sources(
                    draft=draft, context=context, manifest=manifest,
                )
            npc_identities = await read_life_source(self._ledger,
                read_registered_npc_identity_sources, ledger=self._ledger,
                content_store=self._store, manifest=manifest,
            )
        except ValueError as exc:
            if not novel:
                _LOG.warning(
                    "Life Development source evidence unavailable error_type=%s detail=%s",
                    type(exc).__name__, str(exc)[:300],
                )
            return LifeDevelopmentResult(status="technical_failure", reason_code=evidence_code)
        if novel:
            messages = life_development_novel_origin_messages(
                registered_npc_identities=npc_identities,
                context=review_context, manifest=manifest, draft=draft,
                execution_authority=execution_authority,
                reviewer_is_independent=self._novel_origin_critic_is_independent,
            )
        else:
            messages = life_development_source_closure_messages(
                registered_npc_identities=npc_identities,
                context=context, manifest=manifest, draft=draft,
                cited_events=cited_events, cited_pinned_materials=cited_pinned_materials,
                execution_authority=execution_authority,
                reviewer_is_independent=self._source_closure_reviewer_is_independent,
            )
        packet_contract, _packet_hash = life_development_review_packet_identity(messages)
        initial_request_hash = _messages_hash(messages)
        review_family_hash = hash_subject(
            raw=raw,
            manifest=manifest,
            packet_contract=packet_contract,
            review_request_hashes=(initial_request_hash,),
            context_cursor=context_cursor,
            wake=wake,
        )
        review_proposal_id = (
            proposal_id + suffix + _digest({"review_family_hash": review_family_hash})
        )
        projection = self._ledger.project()
        if projection.world_revision != context_cursor.world_revision:
            return LifeDevelopmentResult(
                status="stale_prefix",
                reason_code=stale_code,
            )
        recovered = None
        for succeeded in (True, False):
            subject_hash = self._recoverable_review_subject_hash(
                proposal_id=review_proposal_id,
                role=role,
                current_world_revision=projection.world_revision,
                wake_event_ref=wake.event_id,
                initial_messages=messages,
                draft=draft,
                raw=raw,
                manifest=manifest,
                packet_contract=packet_contract,
                context_cursor=context_cursor,
                wake=wake,
                succeeded=succeeded,
            )
            if subject_hash is None:
                continue
            if succeeded:
                recovered = self._recover_successful_model_run(
                    proposal_id=review_proposal_id, role=role,
                    current_world_revision=projection.world_revision,
                    expected_subject_hash=subject_hash,
                )
                if recovered is not None:
                    break
            else:
                failure_code = self._recover_terminal_model_failure_code(
                    proposal_id=review_proposal_id, role=role,
                    wake_event_ref=wake.event_id,
                    current_world_revision=projection.world_revision,
                    expected_subject_hash=subject_hash,
                )
                if failure_code is not None:
                    return LifeDevelopmentResult(
                        status="technical_failure",
                        reason_code=_review_terminal_reason_code(
                            failure_code=failure_code,
                            invalid_contract=invalid_code,
                            unavailable=unavailable_code,
                        ),
                    )
        # Historical bytes may be recompiled to identify an audit, but an
        # unfinished request cannot promote material rejected by today's hard
        # source boundary. Already committed proposals replay above unchanged.
        if not novel and any(
            resolve_cited_pinned_material(
                context=context, manifest=manifest, ref=material["source_ref"],
                version=manifest.pinned_source_materials_version or "2",
            ) != material
            for material in cited_pinned_materials
        ):
            return LifeDevelopmentResult(
                status="technical_failure",
                reason_code="life_development.source_closure_evidence_unavailable",
            )
        if recovered is None:
            review_run = await self._review_world_source(
                messages=messages, draft=draft, kind=kind,
            )
            subject_hash = hash_subject(
                raw=raw,
                manifest=manifest,
                packet_contract=packet_contract,
                review_request_hashes=tuple(
                    attempt.request_hash for attempt in review_run.attempts
                ),
                context_cursor=context_cursor,
                wake=wake,
            )
            try:
                review_deliberation = self._record_model_run(
                    proposal_id=review_proposal_id,
                    role=role,
                    run=review_run,
                    wake=wake,
                    capsule=capsule,
                    manifest=manifest,
                    decision_subject_hash=subject_hash,
                    expected_cursor=context_cursor,
                    commit_cursor=_cursor(self._ledger.project()),
                    trace_id=trace_id,
                    correlation_id=correlation_id,
                )
            except ConcurrencyConflict:
                return LifeDevelopmentResult(
                    status="stale_prefix",
                    reason_code="life_development.model_result_prefix_stale",
                )
            if not review_run.succeeded:
                return LifeDevelopmentResult(
                    status="technical_failure",
                    reason_code=_review_terminal_reason_code(
                        failure_code=review_run.attempts[-1].failure_code,
                        invalid_contract=invalid_code,
                        unavailable=unavailable_code,
                    ),
                )
            parsed = review_run.parsed
        else:
            (
                review_raw,
                _review_repair_ordinal,
                review_deliberation,
                _review_capsule,
                _review_manifest,
            ) = recovered
            parsed = decode_review(
                raw=review_raw,
                draft=draft,
            )
        if not isinstance(parsed, review_type):
            raise ValueError(f"validated {label} run has no usable review")
        return parsed, review_deliberation

    def _source_closure_cited_events(
        self,
        *,
        draft: LifeDevelopmentPossibilityDraft,
    ) -> tuple[WorldEvent, ...]:
        cited_refs = tuple(
            sorted(
                {
                    ref
                    for claim in draft.claim_declarations
                    if claim.scope == "existing_world"
                    for ref in claim.source_refs
                }
            )
        )
        events: list[WorldEvent] = []
        for ref in cited_refs:
            commit = self._ledger.lookup_event_commit(ref)
            if commit is None or commit[0].event_id != ref:
                raise ValueError(f"cited source event is unavailable: {ref}")
            events.append(commit[0])
        return tuple(events)

    def _source_closure_cited_sources(
        self,
        *,
        draft: LifeDevelopmentPossibilityDraft,
        context: dict[str, object],
        manifest: LifeDevelopmentCapabilityManifest,
    ) -> tuple[tuple[WorldEvent, ...], tuple[dict[str, object], ...]]:
        """Resolve every cited existing-world ref to exact reviewable material.

        Committed ledger events supply their full immutable payload.  The
        capability manifest also exposes reviewed catalog/location policies,
        biography coordinates, timeline refs and facts as citable refs; those
        must reach the reviewer as the exact pinned material the World Author
        read instead of failing as an unavailable event.
        """

        cited_refs = tuple(
            sorted(
                {
                    ref
                    for claim in draft.claim_declarations
                    if claim.scope == "existing_world"
                    for ref in claim.source_refs
                }
            )
        )
        events: list[WorldEvent] = []
        materials: list[dict[str, object]] = []
        for ref in cited_refs:
            commit = self._ledger.lookup_event_commit(ref)
            if commit is not None and commit[0].event_id == ref:
                events.append(commit[0])
                if manifest.pinned_source_materials_version == "3":
                    # Settlement payloads carry result identities, not their
                    # readable content. Preserve the event and the exact
                    # source-bound material already shown to this author.
                    material = resolve_cited_pinned_material(
                        context=context, manifest=manifest, ref=ref, version="3",
                    )
                    if material is not None and material["authority_kind"] == "pinned_context_item":
                        materials.append(material)
                continue
            if ref.startswith("event:"):
                raise ValueError(f"cited source event is unavailable: {ref}")
            material = resolve_cited_pinned_material(
                context=context,
                manifest=manifest,
                ref=ref,
                version=manifest.pinned_source_materials_version or "1",
            )
            if material is None:
                raise ValueError(f"cited source material is unavailable: {ref}")
            materials.append(material)
        return tuple(events), tuple(materials)

    async def _review_world_source(
        self,
        *,
        messages: list[dict[str, str]],
        draft: LifeDevelopmentPossibilityDraft,
        kind: Literal["source_closure", "novel_origin"],
    ) -> _LifeDevelopmentModelRun:
        """Keep both source-review purposes on one exact two-attempt lifecycle.

        Each purpose retains its own provider, wire contract, correction text
        and audit identity. This is technical review, never a character choice.
        """
        novel = kind == "novel_origin"
        reviewer = self._novel_origin_critic if novel else self._source_closure_reviewer
        model_id = (
            self._novel_origin_critic_model_id if novel else self._source_closure_reviewer_model_id
        )
        label = "novel-origin critic" if novel else "source-closure reviewer"
        if reviewer is None:
            raise ValueError(f"life {label} is not configured")
        parse_review = (
            parse_life_development_novel_origin_review if novel
            else parse_life_development_source_closure_review
        )
        attempts: list[_LifeDevelopmentAttempt] = []
        completion_reviewer = reviewer
        review_messages = list(messages)
        for ordinal in range(2):
            request_hash = _messages_hash(review_messages)
            try:
                tool_kwargs = {}
                if getattr(completion_reviewer, "supports_strict_tool_choice", False) is True:
                    if novel:
                        tool_kwargs = novel_origin_review_tool_contract(draft)
                    elif any(outcome.world_consequence is not None for outcome in draft.outcomes):
                        tool_kwargs = source_closure_review_tool_contract()
                with (
                    model_call_scope(
                        "life_development_novel_origin_review",
                        action_id=f"life-development-critic:{ordinal}",
                    ) if novel else model_call_scope(
                        "life_development_source_closure_review",
                        action_id=f"life-development-review:{ordinal}",
                    )
                ):
                    review_raw = await complete_json_object(
                        completion_reviewer,
                        review_messages,
                        temperature=0.0,
                        **tool_kwargs,
                    )
            except Exception as exc:
                if not _is_expected_model_transport_failure(exc):
                    raise
                provider_traces = _source_review_attempt_traces(exc)
                _LOG.warning(
                    "Life Development %s unavailable error_type=%s",
                    label, type(exc).__name__,
                )
                status, failure_code, outcome = _model_provider_failure(
                    exc,
                    corrective=ordinal > 0,
                    source_review=True,
                )
                if ordinal:
                    first = attempts[0]
                    attempts[0] = _LifeDevelopmentAttempt(
                        request_hash=first.request_hash,
                        raw_output=first.raw_output,
                        status=first.status,
                        failure_code=first.failure_code,
                        slot="primary",
                        outcome="invalid",
                        source_review_attempts=first.source_review_attempts,
                    )
                attempts.append(
                    _LifeDevelopmentAttempt(
                        request_hash=request_hash,
                        raw_output=None,
                        status=status,
                        failure_code=failure_code,
                        slot="corrective" if ordinal else "primary",
                        outcome=outcome,
                        source_review_attempts=provider_traces,
                    )
                )
                return _LifeDevelopmentModelRun(
                    model_id=model_id,
                    parsed=None,
                    attempts=tuple(attempts),
                )
            provider_traces = _source_review_attempt_traces(review_raw)
            try:
                parsed = parse_review(
                    raw=review_raw,
                    draft=draft,
                )
                attempts.append(
                    _LifeDevelopmentAttempt(
                        request_hash=request_hash,
                        raw_output=review_raw,
                        status=("main_invalid_recovered" if ordinal else "proposal_validated"),
                        failure_code=("main_invalid_output" if ordinal else None),
                        source_review_attempts=provider_traces,
                    )
                )
                return _LifeDevelopmentModelRun(
                    model_id=model_id,
                    parsed=parsed,
                    attempts=tuple(attempts),
                )
            except LifeDevelopmentSourceClosureError as exc:
                attempts.append(
                    _LifeDevelopmentAttempt(
                        request_hash=request_hash,
                        raw_output=review_raw,
                        status=("recovery_failed" if ordinal else "main_invalid"),
                        failure_code=("corrective_invalid" if ordinal else "main_invalid_output"),
                        slot="corrective" if ordinal else None,
                        outcome="invalid" if ordinal else None,
                        source_review_attempts=provider_traces,
                    )
                )
                if ordinal:
                    first = attempts[0]
                    attempts[0] = _LifeDevelopmentAttempt(
                        request_hash=first.request_hash,
                        raw_output=first.raw_output,
                        status=first.status,
                        failure_code=first.failure_code,
                        slot="primary",
                        outcome="invalid",
                        source_review_attempts=first.source_review_attempts,
                    )
                    return _LifeDevelopmentModelRun(
                        model_id=model_id,
                        parsed=None,
                        attempts=tuple(attempts),
                    )
                review_messages = [
                    *review_messages,
                    {"role": "assistant", "content": review_raw},
                    (life_development_novel_origin_correction_message(error=exc, draft=draft)
                     if novel else life_development_source_closure_correction_message(
                         error=exc, raw=review_raw, draft=draft,
                     )),
                ]
                completion_reviewer = _wire_reselection_route_or_self(reviewer)
        raise AssertionError(f"{label} retry loop did not terminate")

    def _original_consequence_review_evidence(
        self, *, manifest, draft, raw: str, author_deliberation: _RecordedDeliberation,
    ) -> dict[str, object] | None:
        if manifest.outcome_contract != "world-consequence.2":
            return None
        return read_world_consequence_author_evidence(
            ledger=self._ledger, content_store=self._store, manifest=manifest,
            actor_ref=self._owner, draft=draft, raw=raw,
            author_deliberation=author_deliberation.authority_payload(),
        )

    async def _world_consequence_source_rewrite(
        self, *, manifest: LifeDevelopmentCapabilityManifest, logical_time: datetime,
        rejected_raw: str,
        review: LifeDevelopmentSourceClosureReview | LifeDevelopmentNovelOriginReview,
        author_deliberation: _RecordedDeliberation,
    ) -> _LifeDevelopmentModelRun:
        """One same-author correction, with its original request and precise rejection."""
        if not author_deliberation.request_bindings:
            raise ValueError("consequence correction lacks original author request")
        original_binding = author_deliberation.request_bindings[-1]
        if original_binding is None:
            raise ValueError("consequence correction lacks original author request")
        messages = read_world_author_request(
            content_store=self._store, binding=original_binding,
            expected_request_hash=author_deliberation.request_hashes[-1],
        )
        origin = getattr(self._world_author, "authority_origin", self._world_author)
        carrier = getattr(origin, "single_tool_response_carrier", None)
        # A paid legacy draft keeps its exact request. Only this as-yet unpaid
        # correction may declare the actual text carrier in an appended message.
        text_transition = carrier if (
            carrier in {"json_object", "json_schema"} and _native_rejection_wire(messages)
        ) else None
        correction = _world_consequence_source_correction_message(
            original_messages=messages, rejected_raw=rejected_raw,
            manifest_hash=manifest.manifest_hash, review=review, response_carrier=text_transition,
        )
        if text_transition is None and _native_rejection_wire(messages):
            messages = _world_consequence_native_rejection_messages(messages, rejected_raw, correction)
        else:
            messages = [*messages, {"role": "assistant", "content": rejected_raw}, correction]
        request_hash = _messages_hash(messages)
        request_binding = record_world_author_request(content_store=self._store, messages=messages)
        origin = getattr(self._world_author, "authority_origin", self._world_author)
        author_provider = str(getattr(origin, "provider", "")).lower()
        author_model = str(getattr(origin, "model", "")).lower()
        author_temp = 1.3 if ("deepseek" in author_provider or "deepseek" in author_model) else (1.0 if ("glm" in author_provider or "glm" in author_model) else 0.6)
        try:
            with model_call_scope("life_development_source_rewrite"):
                tool_contract = recover_world_consequence_author_tool(
                    messages=messages, provider=self._world_author,
                )
                raw = await complete_json_object(
                    self._world_author, messages, temperature=author_temp, **tool_contract,
                )
        except Exception as exc:
            if not _is_expected_model_transport_failure(exc):
                raise
            status, code, outcome = _model_provider_failure(exc, corrective=False)
            return _LifeDevelopmentModelRun(
                model_id=self._world_author_model, parsed=None,
                attempts=(_LifeDevelopmentAttempt(
                    request_hash=request_hash, request_binding=request_binding, raw_output=None,
                    status=status, failure_code=code, slot="primary", outcome=outcome,
                ),),
            )
        try:
            parsed = parse_world_author_draft(raw=raw, manifest=manifest, logical_time=logical_time)
            if isinstance(parsed, LifeDevelopmentPossibilityDraft):
                validate_world_consequence_offered_bindings(draft=parsed, messages=messages)
        except LifeDevelopmentDraftError:
            return _LifeDevelopmentModelRun(
                model_id=self._world_author_model, parsed=None,
                attempts=(_LifeDevelopmentAttempt(
                    request_hash=request_hash, request_binding=request_binding, raw_output=raw,
                    status="main_invalid", failure_code="main_invalid_output",
                    slot="primary", outcome="invalid",
                ),),
            )
        return _LifeDevelopmentModelRun(
            model_id=self._world_author_model, parsed=parsed,
            attempts=(_LifeDevelopmentAttempt(
                request_hash=request_hash, request_binding=request_binding, raw_output=raw,
                status="proposal_validated",
            ),),
        )

    async def _world_author_source_rewrite(
        self,
        *,
        context: dict[str, object],
        logical_time: datetime,
        manifest: LifeDevelopmentCapabilityManifest,
        rejected_raw: str,
        review: LifeDevelopmentSourceClosureReview | LifeDevelopmentNovelOriginReview,
    ) -> _LifeDevelopmentModelRun:
        required_detail = bool(manifest.event_detail_capability and manifest.event_detail_capability.required_program)
        ordinary_course = required_detail and manifest.event_detail_capability.contract == "event-detail-capability.2"
        hard_boundary_contract = _world_author_hard_boundary_contract(
            manifest=manifest,
            owner_actor_ref=self._owner,
        )
        timing_coordinates = _world_author_timing_coordinate_contract(
            logical_time=logical_time,
            manifest=manifest,
        )
        original_messages = await read_life_source(self._ledger,
            self._world_author_messages, context=context, logical_time=logical_time,
            manifest=manifest, hard_boundary_contract=hard_boundary_contract,
        )
        messages = [
            *original_messages,
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "source_closure_failure": (_world_author_rejection_coordinates(review)),
                        "rejected_draft_hash": _digest(rejected_raw),
                        "same_pinned_authority": {
                            "capability_manifest_hash": manifest.manifest_hash,
                            "capability_manifest": manifest.model_dump(mode="json"),
                            "cross_field_authority": hard_boundary_contract,
                        },
                        "timing_coordinates": timing_coordinates,
                        "claim_classification_contract": (
                            _world_author_claim_classification_contract()
                        ),
                        "output_contract": (_world_author_source_rewrite_propose_repair_output_contract(
                            event_detail_capability=manifest.event_detail_capability) if required_detail
                            else _world_author_source_rewrite_output_contract()),
                        "correction_obligations": {
                            "unsupported_existing_claim": (
                                "either_cite_exact_entailing_pinned_sources_or_replace_"
                                "with_genuinely_new_proposal_scoped_material"
                            ),
                            "undeclared_fact_fragment": (
                                "if_current_or_prior_declare_it_in_the_matching_"
                                "authority_lane_and_reference_it_from_every_relying_"
                                "field"
                            ),
                            "unsettled_outcome": (
                                "keep_branch_events_conditional_and_do_not_present_"
                                "them_as_already_completed"
                            ),
                            "user_channel_completion": (
                                "keep_none_and_do_not_narrate_a_completed_send_or_"
                                "reply_through_the_user_channel"
                            ),
                        },
                        "replacement_contract": {
                            "allowed_decisions": ["propose"] if required_detail else ["no_op", "propose"],
                            "output": "one_complete_replacement_object",
                            "existing_world_claims": (
                                "must_be_semantically_entailed_by_exact_source_refs"
                            ),
                            "novel_world_generation": {
                                "proposal_scoped_environment": "allowed",
                                "adverse_or_unfavorable_event": "allowed",
                                "provisional_npc": "separate_fate_event_only" if ordinary_course else "allowed",
                                "scoped_novel_place": "separate_fate_event_only" if ordinary_course else "allowed",
                            },
                            "typed_location": (
                                "if_present_must_match_the_semantic_execution_coordinate"
                            ),
                        },
                        "bounded_wire_profile": {
                            "purpose": ("transport_completion_only_not_content_selection"),
                            "complete_json_required": True,
                            "maximum_outcomes": 2,
                            "maximum_claim_declarations": 12 if required_detail else 4,
                            "maximum_provisional_npcs_per_outcome": 0 if ordinary_course else 1,
                            "maximum_premise_characters": 480,
                            "maximum_claim_summary_characters": 360,
                            "maximum_outcome_text_characters": 600,
                            "maximum_optional_visual_objects": 0 if ordinary_course else 2,
                            "optional_annexes": (
                                "include_only_when_the_authored_possibility_needs_them"
                            ),
                        },
                        "instruction": (
                            "Return one complete replacement as the same World Author "
                            "using only the same pinned Context and capability manifest. "
                            "Resolve every exact source-closure coordinate, then "
                            "revalidate the whole replacement. "
                            + ("This active event still requires complete timed details; return propose. "
                               if required_detail else "You may freely choose no_op or a different possibility. ")
                            + ("Keep typed people/places, visual, biographical and life-direction "
                               "effects absent; author the complete external timed scene and two "
                               "outcomes instead. " if ordinary_course else
                               "You may author genuinely novel proposal-scoped people, places, "
                               "adverse events and outcomes. ")
                            + "An unsupported existing claim is not repaired by "
                            "attaching broad source ids: cite exact entailing evidence, "
                            "or replace it with genuinely new proposal-scoped material "
                            "and declare that material as novel_world_generation with "
                            "empty source_refs. Split a declaration if it mixes those "
                            "two authorities. Do not relabel prior relationships, shared "
                            "history, or completed experiences as novel; a new first "
                            "encounter or relationship starting point is allowed as an "
                            "unsettled proposal. Do not invent evidence or preserve a "
                            "typed location that contradicts the semantic Plan or "
                            "occurrence. "
                            + ("Check all visual_evidence fields in the replacement: each current "
                               "weather, light, object or activity assertion needs its own cited "
                               "claim in both visual_evidence.claim_refs and its outcome.claim_refs, "
                               "or omit the optional assertion. A course schedule proves "
                               "none of those scene details. " if required_detail else "")
                            + "The reviewer has not decided what story, motive, "
                            "mood, or behavior you should author."
                        ),
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            },
        ]
        attempts: list[_LifeDevelopmentAttempt] = []
        completion_rewriter = self._world_author_source_rewriter
        propose_repair_required = False
        for ordinal in range(2):
            request_hash = _messages_hash(messages)
            request_binding = None
            try:
                if manifest.outcome_contract == "world-consequence.2":
                    request_binding = record_world_author_request(
                        content_store=self._store, messages=messages,
                    )
                rewritten_origin = getattr(completion_rewriter, "authority_origin", completion_rewriter)
                rewritten_provider = str(getattr(rewritten_origin, "provider", "")).lower()
                rewritten_model = str(getattr(rewritten_origin, "model", "")).lower()
                rewritten_temp = 1.3 if ("deepseek" in rewritten_provider or "deepseek" in rewritten_model) else (1.0 if ("glm" in rewritten_provider or "glm" in rewritten_model) else (0.3 if ordinal else 0.6))
                rewritten_raw = await complete_json_object(
                    completion_rewriter,
                    messages,
                    temperature=rewritten_temp,
                )
            except Exception as exc:
                if not _is_expected_model_transport_failure(exc):
                    raise
                _LOG.warning(
                    "World Author source rewrite unavailable error_type=%s",
                    type(exc).__name__,
                )
                status, failure_code, outcome = _model_provider_failure(
                    exc,
                    corrective=ordinal > 0,
                )
                if ordinal:
                    first = attempts[0]
                    attempts[0] = _LifeDevelopmentAttempt(
                        request_hash=first.request_hash,
                        request_binding=first.request_binding,
                        raw_output=first.raw_output,
                        status=first.status,
                        failure_code=first.failure_code,
                        slot="primary",
                        outcome="invalid",
                    )
                attempts.append(
                    _LifeDevelopmentAttempt(
                        request_hash=request_hash,
                        request_binding=request_binding,
                        raw_output=None,
                        status=status,
                        failure_code=failure_code,
                        slot="corrective" if ordinal else "primary",
                        outcome=outcome,
                    )
                )
                return _LifeDevelopmentModelRun(
                    model_id=self._world_author_source_rewriter_model,
                    parsed=None,
                    attempts=tuple(attempts),
                )
            try:
                parsed = parse_world_author_draft(
                    raw=rewritten_raw,
                    manifest=manifest,
                    logical_time=logical_time,
                )
                if propose_repair_required and isinstance(parsed, LifeDevelopmentNoOpDraft):
                    raise LifeDevelopmentDraftError(
                        "repair_changed_decision",
                        (
                            "schema/capability repair must preserve the World Author's "
                            "already-selected propose decision"
                        ),
                        violations=(
                            {
                                "path": "decision",
                                "message": ("corrective decision must remain propose"),
                                "type": "literal_error",
                            },
                        ),
                    )
            except LifeDevelopmentDraftError as exc:
                attempts.append(
                    _LifeDevelopmentAttempt(
                        request_hash=request_hash,
                        request_binding=request_binding,
                        raw_output=rewritten_raw,
                        status=("recovery_failed" if ordinal else "main_invalid"),
                        failure_code=("corrective_invalid" if ordinal else "main_invalid_output"),
                        slot="corrective" if ordinal else None,
                        outcome="invalid" if ordinal else None,
                    )
                )
                if ordinal:
                    _LOG.warning(
                        "World Author source rewrite remained invalid error_type=%s",
                        type(exc).__name__,
                    )
                    first = attempts[0]
                    attempts[0] = _LifeDevelopmentAttempt(
                        request_hash=first.request_hash,
                        request_binding=first.request_binding,
                        raw_output=first.raw_output,
                        status=first.status,
                        failure_code=first.failure_code,
                        slot="primary",
                        outcome="invalid",
                    )
                    return _LifeDevelopmentModelRun(
                        model_id=self._world_author_source_rewriter_model,
                        parsed=None,
                        attempts=tuple(attempts),
                    )
                propose_repair_required = (
                    _world_author_rewrite_declared_decision(rewritten_raw) == "propose"
                )
                output_contract = (
                    _world_author_source_rewrite_propose_repair_output_contract(
                        event_detail_capability=manifest.event_detail_capability if required_detail else None)
                    if propose_repair_required or required_detail
                    else _world_author_source_rewrite_output_contract()
                )
                allowed_decisions = ["propose"] if propose_repair_required or required_detail else ["no_op", "propose"]
                messages = [
                    *messages,
                    {"role": "assistant", "content": rewritten_raw},
                    {
                        "role": "user",
                        "content": json.dumps(
                            {
                                "source_closure_failure": (
                                    _world_author_rejection_coordinates(review)
                                ),
                                "validation_failure": {
                                    "code": exc.code,
                                    "detail": exc.detail,
                                    "violations": list(exc.violations),
                                    "failure_context": exc.failure_context,
                                },
                                "repair_coordinates": (
                                    _world_author_repair_coordinates(
                                        raw=rewritten_raw,
                                        error=exc,
                                        manifest=manifest,
                                        hard_boundary_contract=hard_boundary_contract,
                                        logical_time=logical_time,
                                    )
                                ),
                                "same_pinned_authority": {
                                    "capability_manifest_hash": manifest.manifest_hash,
                                    "capability_manifest": manifest.model_dump(mode="json"),
                                    "cross_field_authority": hard_boundary_contract,
                                },
                                "timing_coordinates": timing_coordinates,
                                "output_contract": output_contract,
                                "replacement_contract": {
                                    "allowed_decisions": allowed_decisions,
                                    "output": "one_complete_replacement_object",
                                    "semantic_decision": (
                                        "preserve_initial_propose"
                                        if propose_repair_required or required_detail
                                        else "not_yet_parser_verified"
                                    ),
                                    "repair_obligation": (
                                        "resolve_validation_failure_and_revalidate_"
                                        "against_the_same_pinned_authority"
                                    ),
                                },
                                "instruction": (
                                    "Return one complete replacement for the same pinned "
                                    "World Author context. Resolve only the exact parser "
                                    "failure and source-closure coordinates, then revalidate "
                                    "the complete replacement. The host will not repair, "
                                    "delete, or author your story, privacy, premise, outcomes, "
                                    "or anchors. "
                                    + (
                                        "You already selected propose. This second call "
                                        "is transport/schema/capability repair of that "
                                        "same proposal decision, so return a complete "
                                        "propose and do not change the decision to no_op. "
                                        if propose_repair_required
                                        else ""
                                    )
                                    + "Return exactly one complete JSON object."
                                ),
                            },
                            ensure_ascii=False,
                            separators=(",", ":"),
                        ),
                    },
                ]
                completion_rewriter = _wire_reselection_route_or_self(
                    self._world_author_source_rewriter
                )
                continue
            attempts.append(
                _LifeDevelopmentAttempt(
                    request_hash=request_hash,
                    request_binding=request_binding,
                    raw_output=rewritten_raw,
                    status=("main_invalid_recovered" if ordinal else "proposal_validated"),
                    failure_code=("main_invalid_output" if ordinal else None),
                )
            )
            return _LifeDevelopmentModelRun(
                model_id=self._world_author_source_rewriter_model,
                parsed=parsed,
                attempts=tuple(attempts),
            )
        raise AssertionError("World Author source rewrite retry loop did not terminate")

    async def _world_author_draft(
        self,
        *,
        context: dict[str, object],
        logical_time: datetime,
        manifest: LifeDevelopmentCapabilityManifest,
        wake_event_ref: str,
        occasion_mode: Literal["ordinary", "disturbance"] = "ordinary",
    ) -> _LifeDevelopmentModelRun:
        # The weighted table used to answer here with `{"decision":"no_op"}` on
        # 80% of wakes without calling anyone, which is a deterministic answer
        # to a semantic question and left the world with almost nothing to
        # happen: four production days produced zero started activities.  The
        # Occasion cadence already owns *when* she gets an opportunity; the
        # World Author owns whether anything comes of it, and may still say
        # no_op itself.
        hard_boundary_contract = _world_author_hard_boundary_contract(
            manifest=manifest,
            owner_actor_ref=self._owner,
        )
        messages = await read_life_source(self._ledger, self._world_author_messages,
            context=context,
            logical_time=logical_time,
            manifest=manifest,
            hard_boundary_contract=hard_boundary_contract,
            model_purpose="life_development_draft",
            occasion_mode=occasion_mode,
        )
        tool_contract = {}
        if manifest.outcome_contract == "world-consequence.2":
            hard_boundary_contract = json.loads(messages[1]["content"])["cross_field_authority"]
            if self._world_author_transport == "json_object":
                user = json.loads(messages[1]["content"])
                user["world_author_json_transport"] = "json_object"
                messages = [
                    dict(message, content=json.dumps(user, ensure_ascii=False))
                    if index == 1 else dict(message)
                    for index, message in enumerate(messages)
                ]
            elif supports_world_author_tools(self._world_author):
                from .world_consequence_author_tool import EVENT_CONTRACT
                from .world_consequence_author_tool import REQUIRED_EVENT_CONTRACT
                from .world_consequence_author_tool import COURSE_EVENT_CONTRACT
                from .world_consequence_author_tool import RELEASABLE_COURSE_EVENT_CONTRACT
                required_detail = manifest.event_detail_capability is not None and manifest.event_detail_capability.required_program
                ordinary_course = required_detail and manifest.event_detail_capability.contract == "event-detail-capability.2"
                releasable_course = ordinary_course and manifest.event_detail_capability.timed_release_contract == "course-outcome-after-window.1"
                tool_contract = (world_consequence_author_tool_contract(provider=self._world_author,
                                     contract_id=RELEASABLE_COURSE_EVENT_CONTRACT if releasable_course else
                                                 COURSE_EVENT_CONTRACT if ordinary_course else
                                                 REQUIRED_EVENT_CONTRACT if required_detail else EVENT_CONTRACT,
                                     closing_offset_seconds=manifest.event_detail_capability.closing_offset_seconds if required_detail else None,
                                     event_detail_privacy_class=(manifest.event_detail_capability.privacy_class
                                         if ordinary_course else None),
                                     **({"exact_now_timing": True} if manifest.world_author_output_contract == "2" else {}))
                                 if manifest.event_detail_capability is not None
                                 else world_consequence_author_tool_contract(provider=self._world_author,
                                     **({"exact_now_timing": True} if manifest.world_author_output_contract == "2" and
                                         (manifest.completed_activity_consequence is not None or
                                          manifest.active_attempt_consequence is not None) else {})))
                origin = getattr(self._world_author, "authority_origin", self._world_author)
                carrier = getattr(origin, "single_tool_response_carrier", None)
                messages = bind_world_consequence_author_tool(
                    messages=messages, tool_contract=tool_contract,
                    response_carrier=carrier if carrier in {"json_object", "json_schema"} else None,
                )
        from companion_daemon.llm import ProviderResultFormatError

        def _build_correction(
            *,
            prior_messages: list[dict[str, str]],
            rejected_raw: str,
            error: LifeDevelopmentDraftError,
        ) -> list[dict[str, str]]:
            correction = {
                "rejected_draft_hash": _digest(rejected_raw),
                "validation_failure": {
                    "code": error.code,
                    "detail": error.detail,
                    "violations": list(_direct_authority_violations(error.violations)),
                    "failure_context": error.failure_context,
                },
                "capability_manifest": {
                    **manifest.model_dump(mode="json"),
                    "manifest_hash": manifest.manifest_hash,
                },
                "output_contract": {
                    **({} if manifest.event_detail_capability is not None and manifest.event_detail_capability.required_program
                       else {"no_op": {"decision": "no_op"}}),
                    "propose": (
                        life_possibility_output_schema(
                            outcome_contract=manifest.outcome_contract,
                            event_details=manifest.event_detail_capability is not None,
                            required_event_details=bool(manifest.event_detail_capability and manifest.event_detail_capability.required_program),
                            closing_offset_seconds=(manifest.event_detail_capability.closing_offset_seconds
                                if manifest.event_detail_capability else None),
                            ordinary_course_detail=bool(manifest.event_detail_capability and
                                manifest.event_detail_capability.contract == "event-detail-capability.2"),
                            unconditional_course_steps=bool(manifest.event_detail_capability and
                                manifest.event_detail_capability.timed_release_contract == "course-outcome-after-window.1"),
                            event_detail_privacy_class=(manifest.event_detail_capability.privacy_class
                                if manifest.event_detail_capability and
                                manifest.event_detail_capability.contract == "event-detail-capability.2"
                                else None),
                        )
                    ),
                },
                "hard_boundary_contract": hard_boundary_contract,
                "repair_coordinates": (
                    _world_author_repair_coordinates(
                        raw=rejected_raw,
                        error=error,
                        manifest=manifest,
                        hard_boundary_contract=hard_boundary_contract,
                        logical_time=logical_time,
                    )
                ),
                "timing_coordinates": (
                    _world_author_timing_coordinate_contract(
                        logical_time=logical_time,
                        manifest=manifest,
                    )
                ),
                "content_authority": {
                    "event_and_outcomes": "world_author",
                    "provisional_npcs": "world_author",
                    "provisional_places": "world_author",
                    "objective_biographical_transition": (
                        "world_author_objective_candidate_consequence"
                    ),
                    "dynamic_life_direction": (
                        "world_author_event_impact"
                    ),
                    "system_supplied_story_content": "none",
                },
                "replacement_contract": {
                    "allowed_decisions": (["propose"] if manifest.event_detail_capability is not None and manifest.event_detail_capability.required_program
                                          else ["no_op", "propose"]),
                    "authority_inputs": [
                        "capability_manifest",
                        "cross_field_authority",
                        "output_contract",
                        "timing_coordinates",
                    ],
                    "repair_obligation": {
                        "first": ("resolve_validation_failure.code_and_detail"),
                        "must_not_leave_failed_field_combination_unchanged": (True),
                        "then": (
                            "revalidate_complete_replacement_against_all_"
                            "authority_inputs"
                        ),
                    },
                    "output": "one_complete_replacement_object",
                },
                "instruction": _world_author_reselection_instruction(
                    failure_code=error.code,
                    allow_no_op=not bool(manifest.event_detail_capability and manifest.event_detail_capability.required_program),
                    outcome_contract=manifest.outcome_contract,
                ),
            }
            if manifest.outcome_contract == "world-consequence.2":
                return _world_consequence_structure_correction_messages(
                    original_messages=prior_messages,
                    rejected_raw=rejected_raw,
                    correction=correction,
                )
            return [
                *prior_messages,
                {
                    "role": "user",
                    "content": json.dumps(correction, ensure_ascii=False, separators=(",", ":")),
                },
            ]

        attempts: list[_LifeDevelopmentAttempt] = []
        for ordinal in range(2):
            request_hash = _messages_hash(messages)
            request_binding = None
            try:
                if manifest.outcome_contract == "world-consequence.2":
                    request_binding = record_world_author_request(
                        content_store=self._store, messages=messages,
                    )
                author_origin = getattr(self._world_author, "authority_origin", self._world_author)
                author_provider = str(getattr(author_origin, "provider", "")).lower()
                author_model = str(getattr(author_origin, "model", "")).lower()
                if manifest.outcome_contract == "world-consequence.2":
                    author_temp = (
                        1.3
                        if ("deepseek" in author_provider or "deepseek" in author_model)
                        else (
                            1.0
                            if ("glm" in author_provider or "glm" in author_model)
                            else (0.3 if ordinal else 0.6)
                        )
                    )
                else:
                    author_temp = 0.3 if ordinal else 0.6
                with model_call_scope(
                    "life_development_draft",
                    action_id=f"life-development:{logical_time.isoformat()}:{ordinal}",
                ):
                    raw = await complete_json_object(
                        self._world_author,
                        messages,
                        temperature=author_temp,
                        **tool_contract,
                    )
            except ProviderResultFormatError as exc:
                raw_text = exc.raw_result or ""
                if ordinal == 0:
                    attempts.append(
                        _LifeDevelopmentAttempt(
                            request_hash=request_hash,
                            request_binding=request_binding,
                            raw_output=raw_text,
                            status="main_invalid",
                            failure_code="main_invalid_output",
                        )
                    )
                    messages = _build_correction(
                        prior_messages=messages,
                        rejected_raw=raw_text,
                        error=LifeDevelopmentDraftError("invalid_json", str(exc)),
                    )
                    continue
                _LOG.warning(
                    "World Author unavailable error_type=%s",
                    type(exc).__name__,
                )
                status, failure_code, outcome = _model_provider_failure(
                    exc,
                    corrective=True,
                )
                first = attempts[0]
                attempts[0] = _LifeDevelopmentAttempt(
                    request_hash=first.request_hash,
                    request_binding=first.request_binding,
                    raw_output=first.raw_output,
                    status=first.status,
                    failure_code=first.failure_code,
                    slot="primary",
                    outcome="invalid",
                )
                attempts.append(
                    _LifeDevelopmentAttempt(
                        request_hash=request_hash,
                        request_binding=request_binding,
                        raw_output=raw_text,
                        status=status,
                        failure_code=failure_code,
                        slot="corrective",
                        outcome=outcome,
                    )
                )
                return _LifeDevelopmentModelRun(
                    model_id=self._world_author_model,
                    parsed=None,
                    attempts=tuple(attempts),
                )
            except (
                TimeoutError,
                ConnectionError,
                OSError,
                httpx.HTTPError,
                ValueError,
            ) as exc:
                _LOG.warning(
                    "World Author unavailable error_type=%s",
                    type(exc).__name__,
                )
                status, failure_code, outcome = _model_provider_failure(
                    exc,
                    corrective=ordinal > 0,
                )
                if ordinal:
                    first = attempts[0]
                    attempts[0] = _LifeDevelopmentAttempt(
                        request_hash=first.request_hash,
                        request_binding=first.request_binding,
                        raw_output=first.raw_output,
                        status=first.status,
                        failure_code=first.failure_code,
                        slot="primary",
                        outcome="invalid",
                    )
                attempts.append(
                    _LifeDevelopmentAttempt(
                        request_hash=request_hash,
                        request_binding=request_binding,
                        raw_output=None,
                        status=status,
                        failure_code=failure_code,
                        slot="corrective" if ordinal else "primary",
                        outcome=outcome,
                    )
                )
                return _LifeDevelopmentModelRun(
                    model_id=self._world_author_model,
                    parsed=None,
                    attempts=tuple(attempts),
                )
            try:
                parsed = parse_world_author_draft(
                    raw=raw,
                    manifest=manifest,
                    logical_time=logical_time,
                )
                if manifest.outcome_contract == "world-consequence.2":
                    validate_world_consequence_offered_bindings(draft=parsed, messages=messages)
                if occasion_mode == "disturbance" and isinstance(parsed, LifeDevelopmentPossibilityDraft):
                    validate_disturbance_consequence_closure(parsed)
                attempts.append(
                    _LifeDevelopmentAttempt(
                        request_hash=request_hash,
                        request_binding=request_binding,
                        raw_output=raw,
                        status=("main_invalid_recovered" if ordinal else "proposal_validated"),
                        failure_code=("main_invalid_output" if ordinal else None),
                    )
                )
                return _LifeDevelopmentModelRun(
                    model_id=self._world_author_model,
                    parsed=parsed,
                    attempts=tuple(attempts),
                )
            except LifeDevelopmentDraftError as exc:
                attempts.append(
                    _LifeDevelopmentAttempt(
                        request_hash=request_hash,
                        request_binding=request_binding,
                        raw_output=raw,
                        status=("recovery_failed" if ordinal else "main_invalid"),
                        failure_code=("corrective_invalid" if ordinal else "main_invalid_output"),
                        slot=("corrective" if ordinal else "primary") if ordinal else None,
                        outcome="invalid" if ordinal else None,
                    )
                )
                if ordinal == 1:
                    _LOG.warning(
                        "World Author returned two invalid drafts error_type=%s detail=%s",
                        type(exc).__name__,
                        str(exc)[:400],
                    )
                    first = attempts[0]
                    attempts[0] = _LifeDevelopmentAttempt(
                        request_hash=first.request_hash,
                        request_binding=first.request_binding,
                        raw_output=first.raw_output,
                        status=first.status,
                        failure_code=first.failure_code,
                        slot="primary",
                        outcome="invalid",
                    )
                    return _LifeDevelopmentModelRun(
                        model_id=self._world_author_model,
                        parsed=None,
                        attempts=tuple(attempts),
                    )
                messages = _build_correction(
                    prior_messages=messages,
                    rejected_raw=raw,
                    error=exc,
                )
        raise AssertionError("World Author retry loop did not terminate")

    def _character_choice_capability(
        self,
        *,
        draft: LifeDevelopmentPossibilityDraft,
        offered_window: DueWindow,
        active_aspiration_source_refs: tuple[str, ...],
        npc_privacy_floors: tuple[LifeDevelopmentNpcPrivacyFloor, ...] | None = None,
    ) -> dict[str, object]:
        output_contract = {
            "no_op": {"decision": "no_op"},
            "accept": CharacterChoiceAcceptDraft.model_json_schema(mode="validation"),
        }
        hard_boundary_contract = _character_choice_hard_boundary_contract(
            draft=draft,
            offered_window=offered_window,
        )
        capability = {
            "external_opportunity": draft.model_dump(mode="json"),
            "executable_envelope": {
                "opens_at": offered_window.opens_at.isoformat(),
                "closes_at": offered_window.closes_at.isoformat(),
                "participant_refs": list(draft.entity_refs),
                **(
                    {
                        "npc_privacy_floors": [
                            item.model_dump(mode="json")
                            for item in npc_privacy_floors
                            if item.npc_ref in draft.entity_refs
                        ],
                        "privacy_class": draft.privacy_class,
                    }
                    if npc_privacy_floors is not None
                    else {}
                ),
            },
            "active_aspiration_source_refs": list(active_aspiration_source_refs),
            "output_contract": output_contract,
            "cross_field_authority": hard_boundary_contract,
        }
        return capability

    async def _character_initial_choice(
        self,
        *,
        draft: LifeDevelopmentPossibilityDraft,
        offered_window: DueWindow,
        active_aspiration_source_refs: tuple[str, ...],
        purpose_context: InteriorPurposeContext,
        npc_privacy_floors: tuple[LifeDevelopmentNpcPrivacyFloor, ...] | None = None,
    ) -> InnerDecision:
        capability = self._character_choice_capability(
            draft=draft,
            offered_window=offered_window,
            active_aspiration_source_refs=active_aspiration_source_refs,
            npc_privacy_floors=npc_privacy_floors,
        )
        from .world_plan_management import capability as plan_capability,reader_for
        pinned=self._ledger.project_at(purpose_context.cursor)
        management=plan_capability(state=pinned,actor_ref=self._owner,source_refs=(purpose_context.trigger_ref,),
            reader=reader_for(self._ledger,self._owner,self._store))
        if management is not None:
            capability["plan_management"]=management
        return await self._consider_character_choice(
            capability=capability,
            context=purpose_context,
        )

    async def _consider_character_choice(
        self,
        *,
        capability: dict[str, object],
        context: InteriorPurposeContext,
    ) -> InnerDecision:
        """Call the one public CharacterInterior choice operation directly."""

        payload_json = canonical_json(capability)
        suffix = _digest(
            {
                "purpose": "life_development_choice",
                "context": context.model_dump(mode="json"),
                "capability": capability,
            }
        )
        manifest = _InteriorCapabilityManifest(
            capability_ref=f"capability:life-development-choice:{suffix}",
            capability_kind="life_development_choice",
            payload_json=payload_json,
            payload_hash="sha256:" + hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
            source_refs=context.source_refs,
        )
        opportunity = InteriorOpportunity(
            opportunity_ref=f"opportunity:life-development-choice:{suffix}",
            inner_turn_ref=context.inner_turn_ref,
            world_id=self._ledger.world_id,
            actor_ref=self._owner,
            trigger_ref=context.trigger_ref,
            cursor=context.cursor,
            logical_time=context.logical_time,
            purpose="life_development_choice",
            source_refs=context.source_refs,
            capability_manifest=manifest,
            context_note=(
                "A source-bound external Life possibility is available. The character "
                "owns accept/no-op; the system owns only execution authority. "
                + ("Declining this offered opportunity may independently carry plan_response: continue/revise/end "
                   "an exact own Plan in plan_management. These are intention operations, not claims about "
                   "the offered World's outcome. New independent intentions remain your choice." if capability.get("plan_management") else "")
            ),
        )
        result = await self._character_interior.consider(opportunity)
        if not isinstance(result, InnerDecision):
            raise TypeError("CharacterInterior returned no complete InnerDecision")
        decision = result.decision
        if result.status == "decided" and (
            not isinstance(decision, dict)
            or result.snapshot_id is None
            or result.snapshot_hash is None
            or result.author_lineage is None
            or result.cursor != context.cursor
            or result.opportunity_ref != opportunity.opportunity_ref
            or result.actor_ref != self._owner
            or result.inner_turn_id == ""
            or result.failure_code is not None
            or decision.get("contract") != "character-interior-purpose-decision.1"
            or decision.get("purpose") != "life_development_choice"
            or decision.get("capability_ref") != manifest.capability_ref
            or decision.get("capability_payload_hash") != manifest.payload_hash
            or tuple(decision.get("source_refs", ())) != context.source_refs
        ):
            raise ValueError("character_interior_life_decision_binding_invalid")
        return result

    @staticmethod
    def _materialize_character_choice(
        *,
        decision: InnerDecision,
        draft: LifeDevelopmentPossibilityDraft,
        offered_window: DueWindow,
        active_aspiration_source_refs: tuple[str, ...],
        legacy_recovery: bool = False,
    ) -> tuple[LegacyCharacterChoiceAcceptDraft | CharacterChoiceNoOpDraft, str]:
        outer = decision.decision
        if decision.status != "decided" or not isinstance(outer, dict):
            raise ValueError("CharacterInterior life decision is unavailable")
        payload = outer.get("payload")
        if (
            not isinstance(payload, dict)
            or payload.get("contract")
            != (LEGACY_CHARACTER_CHOICE_CONTRACT if legacy_recovery else CHARACTER_CHOICE_CONTRACT)
            or set(payload) != {"contract", "completion"}
            or not isinstance(payload.get("completion"), dict)
        ):
            raise ValueError("CharacterInterior life completion is invalid")
        raw = canonical_json(payload["completion"])
        parser = parse_legacy_character_choice if legacy_recovery else parse_character_choice
        parsed = parser(
            raw=raw,
            offered=draft,
            offered_window=offered_window,
            active_aspiration_source_refs=active_aspiration_source_refs,
        )
        return parsed, raw

    def _world_author_messages(
        self,
        *,
        context: dict[str, object],
        logical_time: datetime,
        manifest: LifeDevelopmentCapabilityManifest,
        hard_boundary_contract: dict[str, object] | None = None,
        model_purpose: str = "life_development_draft",
        occasion_mode: Literal["ordinary", "disturbance"] = "ordinary",
    ) -> list[dict[str, str]]:
        hard_boundary_contract = (
            hard_boundary_contract
            if hard_boundary_contract is not None
            else _world_author_hard_boundary_contract(
                manifest=manifest,
                owner_actor_ref=self._owner,
            )
        )
        profile = background_context_profile_for_purpose(
            "world_consequence_draft"
            if manifest.outcome_contract == "world-consequence.2"
            and model_purpose == "life_development_draft"
            else model_purpose
        )
        pinned_context = slice_background_capsule_context(context, profile)
        if isinstance(pinned_context.get("slices"), dict):
            pinned_context = {
                **pinned_context,
                "slices": {
                    name: (
                        {
                            key: val
                            for key, val in lane.items()
                            if key not in {"resolver_proof", "source_refs", "source_hash"}
                        }
                        if isinstance(lane, dict)
                        else lane
                    )
                    for name, lane in pinned_context["slices"].items()
                },
            }
        pinned_projection = (
            self._ledger.project_at(manifest.pinned_cursor)
            if manifest.outcome_contract == "world-consequence.2" else self._ledger.project()
        )
        pressure_surfaces = (
            compile_pressure_surfaces(
                manifest=manifest,
                context=pinned_context,
                projection=pinned_projection,
                logical_time=logical_time,
                owner_actor_ref=self._owner,
                content_store=self._store,
            )
            if occasion_mode == "disturbance"
            else None
        )
        active_appearance = appearance_state_at(
            tuple(getattr(pinned_projection, "appearance_states", ())),
            subject_ref=self._owner,
            at_logical_time=logical_time,
        )
        active_physical = visible_physical_state_at(
            tuple(getattr(pinned_projection, "visible_physical_states", ())),
            subject_ref=self._owner,
            at_logical_time=logical_time,
        )
        embodiment_context: dict[str, object] = {}
        if active_appearance is not None and active_appearance.visibility != "withhold":
            embodiment_context["appearance_state"] = {
                "visibility": active_appearance.visibility,
                "visible_attributes": [
                    item.model_dump(mode="json") for item in active_appearance.visible_attributes
                ],
            }
        if active_physical is not None and active_physical.visibility != "withhold":
            embodiment_context["visible_physical_state"] = {
                "visibility": active_physical.visibility,
                "positive_cues": [
                    item.model_dump(mode="json") for item in active_physical.positive_cues
                ],
                "negative_cues": [
                    item.model_dump(mode="json") for item in active_physical.negative_cues
                ],
            }
        disturbance_clause = (
            " This occasion is a sparse external-disturbance opportunity: the "
            "pressure_surfaces block lists active plans, NPC intents, open "
            "aspirations, and coordinate constraints you may use as factual "
            "input. You may still answer no_op. If you propose, prefer "
            "causal_authority=world_contingency when the world moves first, and "
            "at least one outcome must carry durable world consequence through "
            "dynamic_life_direction, objective_biographical_transition, or a "
            "provisional NPC/place that would persist beyond the moment. "
            "disturbance_consequence_usage_specimen shows the only useful filled "
            "shape; prose-only outcomes fail disturbance closure. Do not "
            "write atmosphere that rounds back in the same breath."
            if occasion_mode == "disturbance"
            else ""
        )
        messages = [
            {
                "role": "system",
                "content": (
                    "You are the World Author, not the Character Model. From the pinned "
                    "World Context, freely author no_op or one source-bound life "
                    "possibility. The current premise describes the external "
                    "environment and sourced existing context; it must not invent "
                    "her past activity, memory, present feelings, motives, attention "
                    "or response. Those present choices belong to the Character "
                    "Model after it receives the opportunity. A personality or "
                    "habit does not prove that she already did or felt something, "
                    "and a claim declaration cannot grant that authority. "
                    "The same actor boundary applies to every outcome: author "
                    "objective candidate actions and world consequences, never "
                    "her new feelings, motives, thoughts, intentions or subjective "
                    "reactions. Selecting your outcome token cannot substitute "
                    "for the Character Model authoring its own response. Exact "
                    "source-bound historical interior is context only, not a new "
                    "reaction to this opportunity. "
                    "There is no plot menu. causal_authority must be "
                    "world_contingency for an environmental occurrence or "
                    "character_choice for something the character may choose. An "
                    "environmental contingency cannot give its outcome selection to "
                    "the Character Model; use a recorded world contingency or an "
                    "external observation. You may "
                    "write an ordinary, long-running, pleasant, difficult, or adverse "
                    "premise and EXACTLY 2-4 free outcome texts (never 1, never 5+). "
                    + (
                        "Balance substantive life developments (an offer, a chance, a saving-money "
                        "milestone, a difficulty, or a change in a relationship) with vivid, "
                        "serendipitous slice-of-life episodes (e.g. spotting a cute stray cat on "
                        "the way back from class, a small campus or street encounter, a weather or "
                        "wardrobe moment, or a 2-3 episode everyday mini-series continuing a recent "
                        "incident from recent_life_texture), while avoiding empty static maintenance noise. "
                        if manifest.outcome_contract == "world-consequence.2"
                        else (
                            "Environmental color (rain, weather, small sights) is legal but a "
                            "low-cost default; do not let it crowd out premise kinds that move "
                            "her life or situation, such as an offer, a chance, a difficulty, "
                            "a change in a relationship, or a long-running circumstance. Those "
                            "belong to the world as much as the weather does. "
                        )
                    )
                    + "causal_authority=character_choice is for an opportunity she may "
                    "choose (an invitation, a way to change her situation); prefer it "
                    "over world_contingency when the premise exists to offer her a "
                    "choice rather than to impose an environment. "
                    + disturbance_clause
                    + " "
                    "recent_life_texture presents a bounded "
                    "source-bound sample "
                    "of lived history so its semantic texture is visible rather than buried in "
                    "proof material. It is not a novelty target or a repetition veto. "
                    + (
                        "You may naturally continue an unfinished small incident from recent_life_texture as a "
                        "2-3 part everyday mini-series (e.g. meeting the same stray cat again, recovering "
                        "from a slight cold, or adding to a small saving goal) or start a fresh scene; "
                        if manifest.outcome_contract == "world-consequence.2"
                        else "Repetition and departure are both available; "
                    )
                    + "judge resemblance, continuity, contrast, "
                    "and surprise yourself from the whole current life. Use only manifest-listed "
                    "existing refs. When using a location, copy both its location_ref "
                    "and the exact capability_ref whose privacy and complete time "
                    "window cover the proposal. Location binding is optional; an empty "
                    "location_capabilities list means both location fields must be "
                    "omitted, while a location-independent possibility or no_op remains "
                    "available for your own choice. An outcome MUST include "
                    "visual_evidence when the proposal has a location_ref, she is "
                    "present, and that outcome's privacy is public, shareable, personal, "
                    "or private. This annex is the structured visible slice of that same "
                    "located result — home thunderstorms, indoor private rooms, and "
                    "ordinary selfies included — not a decision to photograph. Bind "
                    "every visual field through visual_evidence "
                    "claim_refs to claims already used by that outcome, and copy the "
                    "authorized location_ref exactly. Omit it only for withhold, or when "
                    "the proposal has no location. Never infer a picture from appealing "
                    "prose after the fact. Intimate P3 "
                    "evidence is a different wire and must not be authored here. "
                    "Provisional NPC local refs "
                    "must be canonical narrative:<tag> tokens (e.g. narrative:poet) "
                    "and provisional_places are allowed inside outcomes; a selected "
                    "settlement gives a provisional place attempt-only future identity, "
                    "not proof of opening, entry, or visit success. "
                    "An outcome may also carry one open objective_biographical_transition "
                    "only when that exact candidate branch itself makes a present, "
                    "objective life coordinate true. This is not a plot type menu: use "
                    "no fixed career, school, residence, or milestone list. Never put a "
                    "motive, desire, intention, plan, or hoped-for future in this slot; "
        "those belong to the Character Model. Only include "
        "objective_biographical_transition when that exact candidate branch itself "
        "establishes an objective durable change; otherwise leave the key out or null—"
        "both mean you chose not to use it this turn. "
        "An outcome may also carry one optional dynamic_life_direction "
        "when that exact candidate branch itself reshapes the next stretch "
        "of her life: context_tags for the impact surface, optional "
        "supersedes_context_tag_prefixes for what it replaces, and "
        "duration_days for how long. This is event-machine consequence, "
        "not a plot type menu and not her subjective direction.* "
        "namespace; only include it when the candidate itself establishes "
        "a durable life context; otherwise leave the key out or null. Classify "
                    "claims by authority, not by whether their "
                    "content sounds realistic or familiar. Existing-world means the "
                    "material was already true before this proposal and therefore "
                    "needs exact semantically entailing pinned source refs. A novel "
                    "declaration creates candidate material only inside this unsettled "
                    "proposal: it may introduce a new current environmental contingency, "
                    "a provisional person and that person's new attributes, a first "
                    "encounter or relationship starting point, or a scoped novel place, "
                    "with scope novel_world_generation and empty source_refs. Each novel "
                    "claim summary must semantically cover every current proposal fact "
                    "it authorizes; a broad category label does not cover omitted "
                    "environmental, entity, or relationship details. It cannot "
                    "retroactively create prior friendship, shared/user history, or a "
                    "completed character experience. Every current or prior external "
                    "fact used by the premise or assumed by an outcome must be covered "
                    "by a matching claim declaration and referenced from each relying "
                    "field. Events generated inside outcome prose remain a candidate "
                    "branch until settlement and need no existing-world source; do not "
                    "phrase those events as already completed World history. A Clock "
                    "proves only time, residence context does not prove current physical "
                    "presence, and a reviewed-schedule location capability permits an "
                    "execution coordinate but does not prove the character is already "
                    "there. If exact evidence does not prove presence, omit that current "
                    "presence assertion; a location-independent possibility remains "
                    "available. Read timing_coordinates as exact instants, not "
                    "wall-clock labels: never preserve clock digits while changing "
                    "their UTC offset. A listed near-term interval is safe to copy "
                    "when you independently choose that capability; it does not select "
                    "a location or forbid other manifest-authorized future windows. "
                    "Privacy is one coupled hard boundary across the "
                    "selected location capability, proposal, outcomes, and optional "
                    "visual evidence; follow the rank relationships in "
                    "cross_field_authority, and omit optional visual evidence only when "
                    "the chosen privacy is withhold. "
                    "Author only the life possibilities of the owner_actor_ref named "
                    "in authored_subject. The user and user facts are context that may "
                    "affect that life; never author the user's choices, actions, inner "
                    "state, activities, commitments, or life direction. "
                    "Outcome text offers objective branch candidates: places visited, "
                    "actions, photographs and NPC conversation, subject to source "
                    "and actor authority. It is not the user-channel "
                    "Action ledger. Do not narrate a completed act that reached him "
                    "through chat or photo delivery — sending him a message or a photo, "
                    "his receiving it, or his reply on that channel — as something this "
                    "branch makes true. Those facts exist only as authorized Action and "
                    "receipt events. Photographing and NPC conversation remain "
                    "objective candidates; her own intentions remain hers to author. "
                    "Each outcome must set "
                    "user_channel_completion to none; this author has no Action "
                    "authority and cannot complete a send. "
                    "A long direction is allowed only when outcome_resolution_authority "
                    "is character_choice, because only her later choice may establish "
                    "it. Do not decide the character's motive or "
                    "acceptance. For character-caused opportunities only, "
                    "outcome_resolution_authority independently states who may resolve "
                    "later outcomes; it is not implied by participation. "
                    "When timing.mode is later, opens_at must be strictly after the "
                    "pinned logical_time; never propose a window that has already "
                    "opened or closed. "
                    "Here is one exact compliant propose example for ordinary branches. "
                    "Mirror its field names and structure precisely, but do not copy "
                    "this premise, claims, or timestamps. When pressure_surfaces is "
                    "present, disturbance_consequence_usage_specimen in the pinned "
                    "context shows how durable consequence fields are written — do not "
                    "mirror this ordinary example's omission of those fields. Copy "
                    "location_ref, location_capability_ref, anchor_refs, and later "
                    "windows from the pinned manifest and timing_coordinates. If "
                    "location_capabilities is empty, omit both location fields. "
                    "Weather-only color remains a legal chosen "
                    "premise, not the repair for a failed location window: "
                    + json.dumps(
                        _WORLD_AUTHOR_COMPLIANT_PROPOSE_EXAMPLE,
                        ensure_ascii=False,
                    )
                    + " Return exactly JSON."
                ),
            },
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "logical_time": logical_time.isoformat(),
                        "occasion_mode": occasion_mode,
                        "pinned_world_context": pinned_context,
                        **(
                            {"character_embodiment_context": embodiment_context}
                            if embodiment_context
                            else {}
                        ),
                        "recent_life_texture": compile_recent_life_texture(pinned_context),
                        **(
                            {
                                "private_world_outlook": (
                                    {
                                        "contract": "world-outlook-advisory.1",
                                        "authority": "private_draft_only_not_a_world_fact",
                                        "revision": self._world_outlook.view(
                                            projection=self._ledger.project_at(manifest.pinned_cursor)
                                        )["revision"],
                                        "scope": "omitted_for_bound_consequence_task",
                                    }
                                    if (
                                        manifest.completed_activity_consequence is not None
                                        or manifest.active_attempt_consequence is not None
                                        or manifest.event_detail_capability is not None
                                    )
                                    else self._world_outlook.advisory(
                                        projection=self._ledger.project_at(manifest.pinned_cursor)
                                    )
                                ),
                                "outlook_authority": "private draft only; never use as a factual source or prescribe protagonist choices",
                            }
                            if self._world_outlook is not None else {}
                        ),
                        **(
                            {
                                "pressure_surfaces": pressure_surfaces,
                                "disturbance_consequence_usage_specimen": (
                                    disturbance_consequence_usage_specimen()
                                ),
                            }
                            if pressure_surfaces is not None
                            else {}
                        ),
                        "authored_subject": {
                            "owner_actor_ref": self._owner,
                            "user_authority": "context_only",
                        },
                        "output_contract": {
                            **({} if manifest.event_detail_capability is not None
                               and manifest.event_detail_capability.timed_release_contract == "course-outcome-after-window.1"
                               else {"no_op": {"decision": "no_op"}}),
                            "propose": life_possibility_output_schema(
                                outcome_contract=manifest.outcome_contract,
                                event_details=manifest.event_detail_capability is not None,
                                **({"required_event_details": True,
                                    "closing_offset_seconds": manifest.event_detail_capability.closing_offset_seconds,
                                    "ordinary_course_detail": True,
                                    "unconditional_course_steps": True,
                                    "event_detail_privacy_class": manifest.event_detail_capability.privacy_class}
                                   if manifest.event_detail_capability is not None
                                   and manifest.event_detail_capability.timed_release_contract == "course-outcome-after-window.1" else {}),
                            ),
                        },
                        # Pydantic's generated JSON Schema cannot express the
                        # cross-field validators that carry World authority.
                        # Keep those invariants machine-readable beside the
                        # shape contract instead of relying on prose or asking
                        # deterministic code to repair a model-authored event.
                        "cross_field_authority": hard_boundary_contract,
                        "claim_classification_contract": (
                            _world_author_claim_classification_contract()
                        ),
                        "timing_coordinates": (
                            _world_author_timing_coordinate_contract(
                                logical_time=logical_time,
                                manifest=manifest,
                            )
                        ),
                        "capability_manifest": {
                            **manifest.model_dump(mode="json"),
                            "manifest_hash": manifest.manifest_hash,
                        },
                    },
                    ensure_ascii=False,
                    separators=(",", ":"),
                ),
            },
        ]
        if manifest.outcome_contract == "world-consequence.2":
            execution = build_world_consequence_authoring_context(
                ledger=self._ledger, content_store=self._store, manifest=manifest, actor_ref=self._owner,
            )
            return compile_world_consequence_messages(
                user_context=json.loads(messages[1]["content"]), authority=execution.authority,
                execution_materials=execution.execution_materials,
                cache_stable_prefix=self._world_author_cache_stable_prefix,
                temporal_publication=publication_timing(manifest=manifest, logical_time=logical_time),
            )
        if manifest.outcome_contract == "world-consequence.2":
            messages[0]["content"] += (
                " Reviewed schedules, open hours and catalog policy refs are affordances for "
                "choosing a location and timing, not existing_world claim declarations. "
                "Declare an existing_world claim only with an exact manifest.grounding_refs member. "
                "Visual location pairing: if location_ref is set, every outcome.visual_evidence.location "
                "must be null or exactly that same location_ref; never use a different place. If "
                "location_ref is omitted, every visual location must be null. If you are not certain how "
                "to bind a visual location, omit the location field entirely; null is always legal when "
                "location_ref is present. "
                "The current-contract compliant propose example below replaces the historical text-shaped "
                "example above for every outcome field. Mirror its field names and structure precisely, "
                "including world_consequence instead of text, and copy its privacy/location pairing. "
                + json.dumps(_WORLD_AUTHOR_COMPLIANT_PROPOSE_V2_EXAMPLE, ensure_ascii=False)
                + " Return exactly JSON."
            )
        return messages

    def _proposal_event(
        self,
        *,
        proposal_event_id: str,
        proposal_id: str,
        wake: WorldEvent,
        context_cursor: ProjectionCursor,
        capsule,
        manifest: LifeDevelopmentCapabilityManifest,
        draft: LifeDevelopmentWorldDraft,
        raw: str,
        repair_ordinal: int,
        trace_id: str,
        correlation_id: str,
        world_author_deliberation: _RecordedDeliberation,
        effect_kind: str | None = None,
        effect_ref: str | None = None,
        content_bindings: tuple[dict[str, str], ...] = (),
        final_decision: str | None = None,
        outcome_descriptors: tuple[OutcomeCandidateDescriptor, ...] = (),
        character_choice: LegacyCharacterChoiceAcceptDraft | CharacterChoiceNoOpDraft | None = None,
        character_interior_decision: _RecordedCharacterInteriorDecision | None = None,
        source_closure_review: LifeDevelopmentSourceClosureReview | None = None,
        source_closure_deliberation: _RecordedDeliberation | None = None,
        novel_origin_review: LifeDevelopmentNovelOriginReview | None = None,
        novel_origin_deliberation: _RecordedDeliberation | None = None,
    ) -> WorldEvent:
        if (
            world_author_deliberation.capsule_id != capsule.capsule_id
            or world_author_deliberation.context_cursor != context_cursor
        ):
            raise ValueError("life development Proposal changed the World Author pinned identity")
        if (source_closure_review is None) != (source_closure_deliberation is None):
            raise ValueError("life development source closure binding is partial")
        if (novel_origin_review is None) != (novel_origin_deliberation is None):
            raise ValueError("life development novel-origin binding is partial")
        if (character_choice is None) != (character_interior_decision is None):
            raise ValueError("life development CharacterInterior binding is partial")
        if isinstance(draft, LifeDevelopmentPossibilityDraft):
            if source_closure_review is None:
                raise ValueError("life development possibility bypassed source closure")
            if novel_origin_review is None or novel_origin_deliberation is None:
                raise ValueError(
                    "current life development possibility bypassed novel-origin review"
                )
            if source_closure_review is not None and (
                source_closure_review.decision != "supported"
                or source_closure_review.unsupported_claim_ids
                or source_closure_review.undeclared_fact_fragments
                or source_closure_review.undeclared_fact_paths
                or source_closure_review.typed_location_conflicts
            ):
                raise ValueError("life development possibility has no supported source closure")
            if (
                novel_origin_review is None
                or novel_origin_deliberation is None
                or novel_origin_review.decision != "supported"
                or novel_origin_review.unsupported_claims
                or novel_origin_review.unsupported_provisional_npcs
                or novel_origin_review.unsupported_provisional_places
                or novel_origin_review.unsupported_outcome_prerequisites
                or novel_origin_review.unsupported_objective_transitions
                or novel_origin_review.undeclared_premise_fragments
            ):
                raise ValueError(
                    "life development possibility has no supported novel-origin review"
                )
        current_consequence = manifest.outcome_contract == "world-consequence.2"
        general_packet = (
            WORLD_CONSEQUENCE_GENERAL_EVIDENCE_PACKET_CONTRACT
            if current_consequence else GENERAL_EVIDENCE_PACKET_CONTRACT
        )
        novel_packet = novel_origin_evidence_packet_contract(
            world_consequence=current_consequence, manifest_version=manifest.version,
        )
        if source_closure_deliberation is not None:
            expected_source_subject = _source_closure_subject_hash(
                raw=raw,
                manifest=manifest,
                packet_contract=general_packet,
                review_request_hashes=source_closure_deliberation.request_hashes,
                context_cursor=context_cursor,
                wake=wake,
            )
            if (
                source_closure_deliberation.role != "world_author_source_reviewer"
                or source_closure_deliberation.capsule_id != capsule.capsule_id
                or source_closure_deliberation.context_cursor != context_cursor
                or source_closure_deliberation.decision_subject_hash != expected_source_subject
            ):
                raise ValueError("life development source closure changed its reviewed subject")
        if novel_origin_deliberation is not None:
            expected_novel_subject = _novel_origin_subject_hash(
                raw=raw,
                manifest=manifest,
                packet_contract=novel_packet,
                review_request_hashes=novel_origin_deliberation.request_hashes,
                context_cursor=context_cursor,
                wake=wake,
            )
            if (
                novel_origin_deliberation.role != "world_author_novel_origin_critic"
                or novel_origin_deliberation.capsule_id != capsule.capsule_id
                or novel_origin_deliberation.context_cursor != context_cursor
                or novel_origin_deliberation.decision_subject_hash != expected_novel_subject
            ):
                raise ValueError(
                    "life development novel-origin review changed its reviewed subject"
                )
        self._validate_content_bindings(content_bindings)
        possibility_authority = (
            self._canonical_possibility(
                draft=draft,
                manifest=manifest,
                bindings=content_bindings,
                outcome_descriptors=outcome_descriptors,
            )
            if isinstance(draft, LifeDevelopmentPossibilityDraft)
            else None
        )
        character_choice_authority = self._canonical_character_choice(
            choice=character_choice,
            draft=draft,
            manifest=manifest,
            wake=wake,
            bindings=content_bindings,
        )
        payload = {
            "proposal_id": proposal_id,
            **(
                {"world_author_novel_origin_evidence_packet_contract": novel_packet}
                if novel_origin_deliberation is not None else {}
            ),
            **(
                {"world_author_source_closure_evidence_packet_contract": general_packet}
                if current_consequence and source_closure_deliberation is not None else {}
            ),
            "proposal_kind": "life_development",
            "trigger_id": wake.event_id,
            "evaluated_world_revision": context_cursor.world_revision,
            "decision": final_decision or draft.decision,
            "world_author_decision": draft.decision,
            "causal_authority": getattr(draft, "causal_authority", None),
            "model_role": "world_author",
            "world_author_model": self._world_author_model,
            "world_author_raw_output_hash": _digest(raw),
            "repair_ordinal": repair_ordinal,
            "world_author_deliberation": (world_author_deliberation.authority_payload()),
            "world_author_deliberation_hash": _digest(
                world_author_deliberation.authority_payload()
            ),
            "character_interior_decision": (
                character_interior_decision.authority_payload()
                if character_interior_decision is not None
                else None
            ),
            "character_interior_decision_hash": (
                _digest(character_interior_decision.authority_payload())
                if character_interior_decision is not None
                else None
            ),
            "world_author_source_closure_model": (
                self._source_closure_reviewer_model_id
                if source_closure_deliberation is not None
                else None
            ),
            "world_author_source_closure_review": (
                source_closure_review.model_dump(mode="json")
                if source_closure_review is not None
                else None
            ),
            "world_author_source_closure_review_hash": (
                _digest(source_closure_review.model_dump(mode="json"))
                if source_closure_review is not None
                else None
            ),
            "world_author_source_closure_deliberation": (
                source_closure_deliberation.authority_payload()
                if source_closure_deliberation is not None
                else None
            ),
            "world_author_source_closure_deliberation_hash": (
                _digest(source_closure_deliberation.authority_payload())
                if source_closure_deliberation is not None
                else None
            ),
            "world_author_novel_origin_model": (
                self._novel_origin_critic_model_id
                if novel_origin_deliberation is not None
                else None
            ),
            "world_author_novel_origin_review": (
                novel_origin_review.model_dump(mode="json")
                if novel_origin_review is not None
                else None
            ),
            "world_author_novel_origin_review_hash": (
                _digest(novel_origin_review.model_dump(mode="json"))
                if novel_origin_review is not None
                else None
            ),
            "world_author_novel_origin_deliberation": (
                novel_origin_deliberation.authority_payload()
                if novel_origin_deliberation is not None
                else None
            ),
            "world_author_novel_origin_deliberation_hash": (
                _digest(novel_origin_deliberation.authority_payload())
                if novel_origin_deliberation is not None
                else None
            ),
            "context_identity_version": "life-development-context.1",
            "context_capsule_id": capsule.capsule_id,
            "context_model_content_hash": (world_author_deliberation.context_model_content_hash),
            "context_snapshot_hash": (world_author_deliberation.context_snapshot_hash),
            "context_cursor": context_cursor.model_dump(mode="json"),
            "capability_manifest_version": manifest.version,
            "capability_manifest_hash": manifest.manifest_hash,
            "possibility_authority_version": (
                (
                    "life-development-possibility.8"
                    if current_consequence else "life-development-possibility.7"
                    if novel_origin_deliberation is not None
                    else "life-development-possibility.3"
                )
                if possibility_authority is not None
                else None
            ),
            "possibility_authority": possibility_authority,
            "possibility_authority_hash": (
                _digest(possibility_authority) if possibility_authority is not None else None
            ),
            "character_choice": character_choice_authority,
            "character_choice_hash": (
                _digest(character_choice_authority)
                if character_choice_authority is not None
                else None
            ),
            "content_bindings": list(content_bindings),
            "effect_kind": effect_kind,
            "effect_ref": effect_ref,
        }
        return WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=proposal_event_id,
            world_id=self._ledger.world_id,
            event_type="ProposalRecorded",
            logical_time=wake.logical_time,
            created_at=wake.created_at,
            actor=self._actor,
            source="world-v2:life-development",
            trace_id=trace_id or wake.trace_id,
            causation_id=wake.event_id,
            correlation_id=correlation_id or wake.correlation_id,
            idempotency_key=(
                domain_idempotency_key(
                    event_type="ProposalRecorded",
                    world_id=self._ledger.world_id,
                    payload=payload,
                )
                or "life-development-proposal:" + _digest(proposal_id)
            ),
            payload=payload,
        )

    def _canonical_possibility(
        self,
        *,
        draft: LifeDevelopmentPossibilityDraft,
        manifest: LifeDevelopmentCapabilityManifest,
        bindings: tuple[dict[str, str], ...],
        outcome_descriptors: tuple[OutcomeCandidateDescriptor, ...],
    ) -> dict[str, object]:
        if len(outcome_descriptors) != len(draft.outcomes):
            raise ValueError("canonical life possibility requires every outcome descriptor")
        from .event_detail_contract import event_detail_index, event_detail_authority_hash
        binding_by_role = {item["role"]: item for item in bindings}
        premise = binding_by_role.get("premise")
        if premise is None:
            raise ValueError("canonical life possibility requires premise sidecar")
        location_capability = self._selected_location_capability(
            draft=draft,
            manifest=manifest,
        )
        return {
            **({"event_detail_program_hash": event_detail_authority_hash(event_detail_index(draft, manifest.event_detail_capability))} if draft.event_details else {}),
            "authored_subject_ref": draft.authored_subject_ref,
            "causal_authority": draft.causal_authority,
            "outcome_resolution_authority": draft.outcome_resolution_authority,
            "premise": {
                "content_ref": premise["content_ref"],
                "content_payload_hash": premise["content_payload_hash"],
                "claim_refs": list(draft.premise_claim_refs),
            },
            "claim_declarations": [
                item.model_dump(mode="json") for item in draft.claim_declarations
            ],
            "timing": draft.timing.model_dump(mode="json"),
            "anchor_refs": list(draft.anchor_refs),
            "location_ref": draft.location_ref,
            "location_capability_ref": draft.location_capability_ref,
            "location_capability": (
                location_capability.model_dump(
                    mode="json",
                    exclude={"capability_ref"},
                )
                if location_capability is not None
                else None
            ),
            "entity_refs": list(draft.entity_refs),
            "privacy_class": draft.privacy_class,
            "outcomes": [
                {
                    "experienced_by_ref": outcome.experienced_by_ref,
                    "claim_refs": list(outcome.claim_refs),
                    "descriptor": descriptor.model_dump(mode="json"),
                    "visual_evidence": (
                        outcome.visual_evidence.model_dump(mode="json")
                        if outcome.visual_evidence is not None
                        else None
                    ),
                }
                for outcome, descriptor in zip(
                    draft.outcomes,
                    outcome_descriptors,
                    strict=True,
                )
            ],
        }

    @staticmethod
    def _selected_location_capability(
        *,
        draft: LifeDevelopmentPossibilityDraft,
        manifest: LifeDevelopmentCapabilityManifest,
    ) -> LifeDevelopmentLocationCapability | None:
        if draft.location_ref is None:
            return None
        capability = next(
            (
                item
                for item in manifest.location_capabilities
                if item.location_ref == draft.location_ref
                and item.capability_ref == draft.location_capability_ref
            ),
            None,
        )
        if capability is None:
            raise ValueError("life-development Proposal lost its selected location capability")
        return capability

    def _canonical_character_choice(
        self,
        *,
        choice: LegacyCharacterChoiceAcceptDraft | CharacterChoiceNoOpDraft | None,
        draft: LifeDevelopmentWorldDraft,
        manifest: LifeDevelopmentCapabilityManifest,
        wake: WorldEvent,
        bindings: tuple[dict[str, str], ...],
    ) -> dict[str, object] | None:
        if choice is None:
            return None
        if isinstance(choice, CharacterChoiceNoOpDraft):
            return {"decision": "no_op"}
        if not isinstance(draft, LifeDevelopmentPossibilityDraft):
            raise ValueError("Character choice requires a possibility")
        intention = next(
            (item for item in bindings if item["role"] == "character_intention"),
            None,
        )
        if intention is None:
            raise ValueError("accepted Character choice requires intention sidecar")
        offered = draft.timing.resolve(
            logical_time=wake.logical_time,
            manifest=manifest,
        )
        return {
            "decision": "accept",
            "intention": {
                "content_ref": intention["content_ref"],
                "content_payload_hash": intention["content_payload_hash"],
            },
            "importance_bp": choice.importance_bp,
            "opens_at": (choice.opens_at or offered.opens_at).isoformat(),
            "closes_at": (choice.closes_at or offered.closes_at).isoformat(),
            "participant_refs": list(choice.participant_refs),
            "crystallized_aspiration_source_ref": (choice.crystallized_aspiration_source_ref),
        }

    def _validate_content_bindings(
        self,
        bindings: tuple[dict[str, str], ...],
    ) -> None:
        roles = tuple(item["role"] for item in bindings)
        refs = tuple(item["content_ref"] for item in bindings)
        if len(roles) != len(set(roles)) or len(refs) != len(set(refs)):
            raise ValueError("life development sidecar bindings must be unique")
        for binding in bindings:
            stored = self._store.read_exact(content_ref=binding["content_ref"])
            if stored is None or stored.content_payload_hash != binding["content_payload_hash"]:
                raise ValueError("life development sidecar binding is unavailable or changed")

    def _exact_wake(self, *, projection, wake_event_ref: str) -> WorldEvent | None:
        ref = next(
            (
                item
                for item in projection.committed_world_event_refs
                if item.event_id == wake_event_ref
            ),
            None,
        )
        located = self._ledger.lookup_event_commit(wake_event_ref)
        if (
            ref is None
            or ref.event_type != "ClockAdvanced"
            or located is None
            or located[0].event_type != ref.event_type
            or located[0].payload_hash != ref.payload_hash
            or located[0].logical_time != ref.logical_time
            or located[0].world_id != self._ledger.world_id
            or located[0].event_id not in located[1].event_ids
        ):
            return None
        return located[0]

    def _recovered_result(self, event: WorldEvent) -> LifeDevelopmentResult:
        payload = event.payload()
        if payload.get("decision") == "no_op":
            binding=payload.get("character_interior_decision")
            if binding is not None:
                audit=next((a for a in self._ledger.project().proposal_audits
                            if a.event_ref==binding["audit_proposal_event_ref"]),None)
                if audit is not None and json.loads(audit.proposal_json).get("schema_registry_version")=="world-v2-proposals.9":
                    from .world_plan_management import recover_response
                    recover_response(ledger=self._ledger,audit=audit)
            return LifeDevelopmentResult(
                status="no_op",
                reason_code="life_development.world_author_no_op_recovered",
                proposal_event_ref=event.event_id,
            )
        if payload.get("effect_kind") == "world_occurrence":
            return LifeDevelopmentResult(
                status="occurrence_committed",
                reason_code="life_development.world_contingency_recovered",
                proposal_event_ref=event.event_id,
                occurrence_id=payload.get("effect_ref"),
            )
        if payload.get("effect_kind") == "character_plan":
            return LifeDevelopmentResult(
                status="plan_committed",
                reason_code="life_development.character_plan_recovered",
                proposal_event_ref=event.event_id,
                plan_id=payload.get("effect_ref"),
            )
        return LifeDevelopmentResult(
            status="technical_failure",
            reason_code="life_development.proposal_audit_incomplete",
            proposal_event_ref=event.event_id,
        )


def _character_choice_hard_boundary_contract(
    *,
    draft: LifeDevelopmentPossibilityDraft,
    offered_window: DueWindow,
) -> dict[str, object]:
    """Expose this planning phase's authority without choosing for the character."""

    return {
        "contract_version": CHARACTER_CHOICE_AUTHORITY_CONTRACT,
        "decision_phase": {
            "accept": "authorize_one_character_plan",
            "no_op": "decline_this_opportunity_without_a_plan",
            "future_outcome": (
                "remains_unsettled_until_later_evidence_and_its_authorized_resolver"
            ),
            "selected_outcome_index": "forbidden_in_this_phase",
        },
        "timing": {
            "accept_required_fields": ["opens_at", "closes_at"],
            "meaning": "your_own_planned_start_and_end_not_opportunity_availability",
            "ordering": "closes_at_strictly_after_opens_at",
            "must_stay_within_offered_window": {
                "opens_at": offered_window.opens_at.isoformat(),
                "closes_at": offered_window.closes_at.isoformat(),
            },
            "when_omitted_or_null": "invalid_accept_choose_times_or_no_op",
            "no_op_requires_timing": False,
        },
        "participants": {
            "field": "participant_refs",
            "allowed_values": list(draft.entity_refs),
            "relation": "subset",
        },
    }


def _world_author_timing_coordinate_contract(
    *,
    logical_time: datetime,
    manifest: LifeDevelopmentCapabilityManifest,
) -> dict[str, object]:
    """Expose exact time instants without selecting a model-owned opportunity."""

    logical_utc = logical_time.astimezone(UTC)
    timezone_names = tuple(
        sorted({capability.timezone_name for capability in manifest.location_capabilities})
    )
    return {
        "contract_version": "life-development-timing-coordinates.1",
        "pinned_logical_time": {
            "utc": logical_utc.isoformat(),
            "local_by_timezone": {
                name: logical_utc.astimezone(ZoneInfo(name)).isoformat() for name in timezone_names
            },
        },
        "timing_modes": {
            "now": {
                "required_fields": ["mode", "duration_minutes"],
                "forbidden_non_null_fields": ["opens_at", "closes_at"],
                "opens_at_instant": "pinned_logical_time",
            },
            "later": {
                "required_fields": ["mode", "opens_at", "closes_at"],
                "forbidden_non_null_fields": ["duration_minutes"],
                "opens_at_relation": "at_or_after_pinned_logical_time",
                "closes_at_relation": "strictly_after_opens_at",
            },
        },
        "location_capability_coordinates": [
            _location_capability_timing_coordinate(
                capability=capability,
                logical_time=logical_utc,
                max_future_days=manifest.max_future_days,
                max_window_minutes=manifest.max_window_minutes,
            )
            for capability in manifest.location_capabilities
        ],
    }


def _location_capability_timing_coordinate(
    *,
    capability: LifeDevelopmentLocationCapability,
    logical_time: datetime,
    max_future_days: int,
    max_window_minutes: int,
) -> dict[str, object]:
    zone = ZoneInfo(capability.timezone_name)
    local_logical_time = logical_time.astimezone(zone)
    horizon = logical_time + timedelta(days=max_future_days)
    intervals = _near_term_capability_intervals(
        capability=capability,
        local_logical_time=local_logical_time,
        horizon=horizon,
    )
    near_term: dict[str, str] | None = None
    maximum_now_duration: int | None = None
    for opens_at, closes_at in intervals:
        copyable_open = max(opens_at, local_logical_time)
        available_minutes = int((closes_at - copyable_open).total_seconds() // 60)
        if near_term is None and available_minutes >= 5:
            near_term = {
                "opens_at": copyable_open.isoformat(),
                "closes_at": closes_at.isoformat(),
                "status": "one_proven_near_term_interval_not_exhaustive",
            }
        if (
            capability.now_allowed
            and opens_at <= local_logical_time < closes_at
            and available_minutes >= 5
        ):
            candidate = min(max_window_minutes, available_minutes)
            maximum_now_duration = max(
                maximum_now_duration or 0,
                candidate,
            )
    coordinate: dict[str, object] = {
        "location_ref": capability.location_ref,
        "capability_ref": capability.capability_ref,
        "timezone_name": capability.timezone_name,
        "availability_kind": capability.availability_kind,
    }
    if capability.availability_kind == "reviewed_schedule":
        coordinate["schedule_formula"] = {
            "local_windows": list(capability.local_windows),
            "weekdays": list(capability.weekdays),
        }
    else:
        coordinate["absolute_authority_interval"] = {
            "available_from": (
                capability.available_from.astimezone(zone).isoformat()
                if capability.available_from is not None
                else None
            ),
            "available_to": (
                capability.available_to.astimezone(zone).isoformat()
                if capability.available_to is not None
                else None
            ),
        }
    coordinate["near_term_later_interval"] = near_term
    coordinate["maximum_now_duration_minutes"] = maximum_now_duration
    return coordinate


def _near_term_capability_intervals(
    *,
    capability: LifeDevelopmentLocationCapability,
    local_logical_time: datetime,
    horizon: datetime,
) -> tuple[tuple[datetime, datetime], ...]:
    if capability.availability_kind != "reviewed_schedule":
        if (
            capability.available_from is None
            or capability.available_to is None
            or capability.available_to <= local_logical_time
            or capability.available_from > horizon
        ):
            return ()
        zone = ZoneInfo(capability.timezone_name)
        return (
            (
                capability.available_from.astimezone(zone),
                capability.available_to.astimezone(zone),
            ),
        )

    candidates: list[tuple[datetime, datetime]] = []
    local_horizon = horizon.astimezone(ZoneInfo(capability.timezone_name))
    for day_offset in range(
        -1,
        (local_horizon.date() - local_logical_time.date()).days + 2,
    ):
        candidate_date = local_logical_time.date() + timedelta(days=day_offset)
        if candidate_date.weekday() not in capability.weekdays:
            continue
        for encoded in capability.local_windows:
            opens_at, closes_at = _reviewed_schedule_interval(
                candidate_date=candidate_date,
                encoded=encoded,
                zone=ZoneInfo(capability.timezone_name),
            )
            if closes_at <= local_logical_time or opens_at > horizon:
                continue
            candidates.append((opens_at, closes_at))
    return tuple(sorted(candidates))


def _reviewed_schedule_interval(
    *,
    candidate_date: date,
    encoded: str,
    zone: ZoneInfo,
) -> tuple[datetime, datetime]:
    start_text, end_text = encoded.split("-", 1)
    start_hour, start_minute = (int(value) for value in start_text.split(":"))
    end_hour, end_minute = (int(value) for value in end_text.split(":"))
    opens_at = datetime.combine(
        candidate_date,
        time(hour=start_hour, minute=start_minute),
        tzinfo=zone,
    )
    end_minutes = end_hour * 60 + end_minute
    start_minutes = start_hour * 60 + start_minute
    closes_on = (
        candidate_date + timedelta(days=1) if end_minutes <= start_minutes else candidate_date
    )
    closes_at = datetime.combine(
        closes_on,
        time(hour=end_hour, minute=end_minute),
        tzinfo=zone,
    )
    return opens_at, closes_at


def _world_author_source_rewrite_output_contract() -> dict[str, object]:
    return {
        "contract": _WORLD_AUTHOR_SOURCE_REWRITE_CONTRACT,
        "provider_wire_envelope": {
            "replacement": "exactly_one_complete_no_op_or_propose_object",
        },
        "no_op": {"decision": "no_op"},
        "propose": life_possibility_output_schema(),
    }


def _world_author_source_rewrite_propose_repair_output_contract(*, event_detail_capability=None) -> dict[str, object]:
    return {
        "contract": ("world-author-source-rewrite.5"
                     if event_detail_capability is not None
                     and event_detail_capability.timed_release_contract == "course-outcome-after-window.1"
                     else "world-author-source-rewrite.4"
                     if event_detail_capability is not None
                     and event_detail_capability.contract == "event-detail-capability.2"
                     else "world-author-source-rewrite.3" if event_detail_capability is not None
                     else _WORLD_AUTHOR_SOURCE_REWRITE_PROPOSE_REPAIR_CONTRACT),
        "provider_wire_envelope": {
            "replacement": "exactly_one_complete_propose_object",
        },
        "propose": (life_possibility_output_schema(outcome_contract="world-consequence.2",
            event_details=True, required_event_details=True,
            closing_offset_seconds=event_detail_capability.closing_offset_seconds,
            ordinary_course_detail=event_detail_capability.contract == "event-detail-capability.2",
            unconditional_course_steps=event_detail_capability.timed_release_contract == "course-outcome-after-window.1",
            event_detail_privacy_class=(event_detail_capability.privacy_class
                if event_detail_capability.contract == "event-detail-capability.2" else None))
            if event_detail_capability is not None else life_possibility_output_schema()),
    }


def _world_author_rewrite_declared_decision(raw: str) -> str | None:
    """Read only an intact transport discriminator; never repair model bytes."""

    text = raw.strip()
    if text.startswith("```") and text.endswith("```"):
        first_newline = text.find("\n")
        opening = text[:first_newline].strip().casefold()
        if first_newline > 0 and opening in {"```", "```json"}:
            text = text[first_newline + 1 : -3].strip()
    try:
        decoded = json.loads(text)
    except (TypeError, json.JSONDecodeError):
        return None
    if not isinstance(decoded, dict):
        return None
    replacement = decoded.get("replacement")
    if decoded.get("decision") not in {"no_op", "propose"} and isinstance(replacement, dict):
        # An invalid extra transport key does not erase the discriminator the
        # World Author already selected inside the provider envelope.
        decoded = replacement
    decision = decoded.get("decision")
    return decision if decision in {"no_op", "propose"} else None


def _world_author_claim_classification_contract() -> dict[str, object]:
    """Describe claim authority without choosing any World content."""

    return {
        "existing_world": {
            "meaning": "already_true_before_this_proposal",
            "requirements": {
                "scope": "existing_world",
                "source_refs": "exact_semantically_entailing_pinned_refs",
            },
            "common_non_entailments": {
                "clock": "time_only_not_weather_location_person_message_or_activity",
                "residence_context": "not_current_physical_presence",
                "reviewed_schedule_location_capability": (
                    "execution_permission_not_proof_the_character_is_already_there"
                ),
            },
        },
        "proposal_scoped_novel_world": {
            "meaning": (
                "new_current_environment_or_entity_material_created_only_as_part_"
                "of_this_unsettled_proposal"
            ),
            "requirements": {
                "scope": "novel_world_generation",
                "source_refs": "empty",
                "subject_scope": [
                    "provisional_entity",
                    "world_environment",
                ],
                "semantic_coverage": (
                    "claim_summary_must_entail_each_current_proposal_fact_it_"
                    "authorizes_not_merely_name_a_broad_category"
                ),
            },
            "allowed_examples": [
                "new_environmental_contingency_or_opportunity",
                "new_provisional_person_and_new_attributes",
                "first_encounter_or_relationship_starting_point",
                "scoped_novel_place",
            ],
            "forbidden_retroactive_claims": [
                "prior_friendship_or_relationship",
                "shared_or_user_history",
                "completed_character_experience",
            ],
        },
        "unsettled_outcome": {
            "status": "candidate_not_completed_fact",
            "claim_use": (
                "declare_and_reference_every_current_or_prior_external_fact_the_branch_relies_on"
            ),
            "branch_generated_events": ("remain_conditional_and_need_no_existing_world_source"),
            "user_channel_completion": "none",
            "must_not_complete_user_channel_act": True,
        },
    }


def _world_author_hard_boundary_contract(
    *,
    manifest: LifeDevelopmentCapabilityManifest,
    owner_actor_ref: str,
) -> dict[str, object]:
    """Expose validator-only authority without selecting any life content."""

    external_observation = (
        ["external_observation"] if manifest.allow_external_observation_outcomes else []
    )
    privacy_order = list(LIFE_DEVELOPMENT_PRIVACY_ORDER)
    allowed_outcomes = {
        privacy: privacy_order[index:] for index, privacy in enumerate(privacy_order)
    }
    allowed_visual_outcomes = {
        privacy: [
            candidate
            for candidate in allowed_outcomes[privacy]
            if candidate in ORDINARY_LIFE_PHOTO_PRIVACY
        ]
        for privacy in privacy_order
    }
    location_privacy_envelopes = [
        {
            "capability_ref": capability.capability_ref,
            "location_ref": capability.location_ref,
            "privacy_floor": capability.privacy_class,
            "allowed_proposal_privacy": allowed_outcomes[capability.privacy_class],
            "allowed_recipient_unbound_visual_proposal_privacy": (
                allowed_visual_outcomes[capability.privacy_class]
            ),
        }
        for capability in manifest.location_capabilities
    ]
    location_capabilities = [
        capability.model_dump(mode="json") for capability in manifest.location_capabilities
    ]
    required_event_detail = bool(manifest.event_detail_capability and manifest.event_detail_capability.required_program)
    ordinary_course_detail = required_event_detail and manifest.event_detail_capability.contract == "event-detail-capability.2"
    authority_version = (
        "life-development-world-author-authority.9" if ordinary_course_detail else
        "life-development-world-author-authority.8" if required_event_detail else
        "life-development-world-author-authority.7" if manifest.npc_privacy_floors is not None else
        "life-development-world-author-authority.6"
    )
    boundary = {
        "contract_version": authority_version,
        "canonical_reference_arrays": {
            "duplicates": "discarded_as_set_equivalent",
            "normal_form": "lexicographic_ascending",
        },
        "authority_pairings": {
            "character_choice": {
                "outcome_resolution_authority": [
                    "character_choice",
                    "world_contingency",
                    *external_observation,
                ],
            },
            "world_contingency": {
                "outcome_resolution_authority": [
                    "world_contingency",
                    *external_observation,
                ],
            },
        },
        "claim_declarations": {
            "existing_world": {
                "allowed_subject_scopes": [
                    "character_completed_experience",
                    "existing_entity",
                    "user_or_shared_history",
                    "world_environment",
                ],
                "source_refs": "one_or_more_from_capability_manifest.grounding_refs",
            },
            "novel_world_generation": {
                "allowed_subject_scopes": [
                    "provisional_entity",
                    "world_environment",
                ],
                "source_refs": "empty",
            },
            "unsettled_future_character_or_user_action": {
                "declaration_authority": "none",
                "instruction": (
                    "do_not_assert_as_user_or_shared_history_or_character_completed_experience"
                ),
            },
        },
        "decision_shapes": {
            "no_op": {
                "canonical_fields": ["decision"],
            },
            "propose": {
                "authored_subject_ref": owner_actor_ref,
                "outcomes_experienced_by_ref": owner_actor_ref,
            },
        },
        "entity_binding": {
            "allowed_existing_entity_refs": list(manifest.entity_refs),
            "owner_actor_ref": owner_actor_ref,
            "owner_is_implicit_not_entity_ref": True,
            "new_people": "outcomes.*.provisional_npcs_only",
        },
        "location_binding": {
            "status": "optional",
            "pairing": "both_or_neither",
            "available_capabilities": location_capabilities,
            "when_present": (
                "copy_one_exact_available_location_ref_and_capability_ref_pair_and_use_"
                "a_window_it_authorizes"
            ),
            "when_no_pair_matches": {
                "location_fields": "omit_both",
                "non_location_dependent_possibility": "allowed",
                "no_op": "allowed",
            },
        },
        "privacy_lattice": {
            "ordered_least_to_most_restrictive": privacy_order,
            "requirements": [
                *(
                    [
                        {
                            "when": "proposal.entity_refs contains an NPC ref",
                            "left": "proposal.privacy_class",
                            "relation": "rank_greater_than_or_equal",
                            "right": "each referenced NPC's pinned privacy_class",
                        }
                    ]
                    if manifest.npc_privacy_floors is not None
                    else []
                ),
                {
                    "when": "proposal.location_capability_ref is present",
                    "left": "proposal.privacy_class",
                    "relation": "rank_greater_than_or_equal",
                    "right": "selected_location_capability.privacy_class",
                },
                {
                    "when": "always",
                    "left": "each outcome.privacy_class",
                    "relation": "rank_greater_than_or_equal",
                    "right": "proposal.privacy_class",
                },
                {
                    "when": "outcome.visual_evidence is present",
                    "field": "outcome.privacy_class",
                    "allowed_values": list(ORDINARY_LIFE_PHOTO_PRIVACY),
                },
                {
                    "when": (
                        "proposal.location_ref is present and outcome.privacy_class "
                        "is ordinary life photo privacy"
                    ),
                    "field": "outcome.visual_evidence",
                    "required": True,
                },
            ],
            "allowed_outcome_privacy_by_proposal_privacy": allowed_outcomes,
            "allowed_visual_outcome_privacy_by_proposal_privacy": (allowed_visual_outcomes),
            "location_capability_privacy_envelopes": location_privacy_envelopes,
            **(
                {
                    "npc_privacy_floors": [
                        item.model_dump(mode="json") for item in manifest.npc_privacy_floors
                    ],
                }
                if manifest.npc_privacy_floors is not None
                else {}
            ),
            "recipient_unbound_visual_compatibility": {
                "compatible_proposal_privacy": list(ORDINARY_LIFE_PHOTO_PRIVACY),
                "compatible_location_capability_privacy": list(ORDINARY_LIFE_PHOTO_PRIVACY),
                "when_incompatible": "omit_visual_evidence",
            },
        },
        "dynamic_life_direction": _DYNAMIC_LIFE_DIRECTION_AUTHORITY,
        "objective_biographical_transition": {
            "status": "optional_per_outcome",
            "authority": "world_author_objective_candidate_consequence",
            "applied_when": "that_exact_candidate_is_accepted_and_settled",
            "must_be": "present_objective_state_entailed_by_candidate_branch",
            "must_not_be": [
                "character_motive",
                "desire",
                "plan",
                "hoped_future",
                "predetermined_plot_type",
            ],
            "direction_namespace": "reserved_for_character_model",
        },
        "provisional_places": {
            "status": "optional_per_outcome",
            "identity_before_settlement": "proposal_scoped_only",
            "identity_after_selected_outcome_settlement": "stable_world_place",
            "future_authority": "attempt_only",
            "does_not_prove": ["opening_hours", "presence", "entry", "visit_success"],
            "story_candidate_catalog": "none",
        },
        "outcome_text": {
            "authority_status": "unsettled_alternative",
            "does_not_establish_completed_experience": True,
            "must_not_author_user_choice_or_action": True,
            "must_not_author_companion_interior": True,
            "historical_interior": "exact_source_bound_context_only_not_new_reaction",
            "user_channel_completion": {
                "required_const": "none",
                "meaning": "this_branch_does_not_complete_a_user_channel_act",
                "user_channel_act": [
                    "message_delivered_to_him",
                    "media_delivered_to_him",
                    "he_received_or_replied_through_the_chat_channel",
                ],
                "allowed_in_outcome_text": [
                    "where_she_went",
                    "what_she_did_in_her_world",
                    "what_she_photographed",
                    "npc_talk",
                    "source_bound_prior_intention_as_context",
                ],
                "forbidden_as_completed_fact": [
                    "sending_him_a_message",
                    "sending_him_a_photo",
                    "his_receipt_or_reply_through_the_user_channel",
                ],
                "those_facts_exist_only_as": [
                    "ActionAuthorized",
                    "ActionDelivered",
                    "MediaDeliveryShared",
                ],
            },
        },
        "visual_evidence": {
            "status": "required_when_proposal_is_location_bound_and_outcome_privacy_is_ordinary",
            "claim_refs": "subset_of_outcome.claim_refs",
            "permitted_outcome_privacy": list(ORDINARY_LIFE_PHOTO_PRIVACY),
            "location_binding": {
                "when_proposal_location_ref_is_null": (
                    "every_outcome.visual_evidence.location_must_be_null"
                ),
                "when_proposal_location_ref_is_present": (
                    "every_present_outcome.visual_evidence.location.location_ref_"
                    "must_equal_proposal.location_ref"
                ),
                "semantic_kind_and_place": (
                    "must_describe_the_same_execution_coordinate_not_an_origin_or_background_place"
                ),
            },
            "when_absent": {
                "allowed_if": [
                    "proposal.location_ref is null",
                    "outcome.privacy_class is withhold",
                ],
            },
            "when_present": {
                "concrete_fields": {
                    "at_least_one_of": [
                        "activity_description",
                        "location",
                        "environment",
                        "objects",
                    ],
                },
                "recipient_binding": "absent",
            },
        },
    }
    if required_event_detail:
        boundary["decision_shapes"].pop("no_op")
        boundary["location_binding"]["when_no_pair_matches"].pop("no_op")
    if ordinary_course_detail:
        boundary["ordinary_course_detail"] = {
            "source_privacy": manifest.event_detail_capability.privacy_class,
            "output_scope": "two_external_outcomes_and_complete_timed_environment_only",
            "typed_location_people_places_visual_biography_direction": "absent",
            "character_attendance_and_response": "not_authored_by_world",
            **({"timed_release": "each detail step is independent of the course outcome, which settles only after the course closes; keep both objective outcome branches for aftermath"}
               if manifest.event_detail_capability.timed_release_contract == "course-outcome-after-window.1" else {}),
        }
    return boundary


_WORLD_AUTHOR_COMPLIANT_PROPOSE_V2_EXAMPLE = {
    "decision": "propose",
    "authored_subject_ref": "agent:companion",
    "causal_authority": "character_choice",
    "outcome_resolution_authority": "character_choice",
    "premise_scope": "external_opportunity",
    "premise": "One specific current possibility at an authorized location during a covered window, not a weather default.",
    "premise_claim_refs": ["local:claim:local-possibility"],
    "claim_declarations": [
        {
            "claim_id": "local:claim:local-possibility",
            "summary": "A time-bounded local possibility is available at an authorized place during a covered window.",
            "scope": "novel_world_generation",
            "subject_scope": "world_environment",
            "source_refs": [],
        }
    ],
    "timing": {"mode": "later", "opens_at": "2026-01-02T01:00:00+00:00", "closes_at": "2026-01-02T03:00:00+00:00"},
    "anchor_refs": ["event:anchor:1"],
    "location_ref": "location:reviewed-place",
    "location_capability_ref": "location-capability:" + ("0" * 64),
    "entity_refs": [],
    "privacy_class": "shareable",
    "outcomes": [
        {
            "experienced_by_ref": "agent:companion",
            "world_consequence": {
                "contract": "world-consequence.2",
                "environment_text": "A concrete candidate change at the authorized place during the covered window.",
            },
            "user_channel_completion": "none",
            "privacy_class": "shareable",
            "relative_plausibility_weight": 6000,
            "claim_refs": ["local:claim:local-possibility"],
            "visual_evidence": {
                "claim_refs": ["local:claim:local-possibility"],
                "activity_description": "At the authorized place during the covered window.",
                "environment": {"structure": "authorized place during a covered window"},
            },
        },
        {
            "experienced_by_ref": "agent:companion",
            "world_consequence": {
                "contract": "world-consequence.2",
                "environment_text": "A different concrete candidate change at the same authorized place and window.",
            },
            "user_channel_completion": "none",
            "privacy_class": "shareable",
            "relative_plausibility_weight": 4000,
            "claim_refs": ["local:claim:local-possibility"],
            "visual_evidence": {
                "claim_refs": ["local:claim:local-possibility"],
                "activity_description": "At the authorized place during the covered window.",
                "environment": {"structure": "authorized place during a covered window"},
            },
        },
    ],
}

_WORLD_AUTHOR_COMPLIANT_PROPOSE_EXAMPLE = {
    "decision": "propose",
    "authored_subject_ref": "agent:companion",
    "causal_authority": "character_choice",
    "outcome_resolution_authority": "character_choice",
    "premise_scope": "external_opportunity",
    "premise": (
        "One specific current possibility at an authorized location during a "
        "covered window, not a weather default."
    ),
    "premise_claim_refs": ["local:claim:local-possibility"],
    "claim_declarations": [
        {
            "claim_id": "local:claim:local-possibility",
            "summary": (
                "A time-bounded local possibility is available at an authorized "
                "place during a covered window."
            ),
            "scope": "novel_world_generation",
            "subject_scope": "world_environment",
            "source_refs": [],
        }
    ],
    "timing": {
        "mode": "later",
        "opens_at": "2026-01-02T01:00:00+00:00",
        "closes_at": "2026-01-02T03:00:00+00:00",
    },
    "anchor_refs": ["event:anchor:1"],
    "location_ref": "location:reviewed-place",
    "location_capability_ref": "location-capability:" + ("0" * 64),
    "entity_refs": [],
    "privacy_class": "shareable",
    "outcomes": [
        {
            "experienced_by_ref": "agent:companion",
            "text": "She can take the opening and let it change the next hours.",
            "user_channel_completion": "none",
            "privacy_class": "shareable",
            "relative_plausibility_weight": 6000,
            "claim_refs": ["local:claim:local-possibility"],
            "visual_evidence": {
                "claim_refs": ["local:claim:local-possibility"],
                "activity_description": (
                    "At the authorized place during the covered window."
                ),
                "location": {
                    "location_ref": "location:reviewed-place",
                    "kind": "place",
                    "publicness": "public",
                },
                "environment": {
                    "structure": "authorized place during a covered window",
                },
            },
        },
        {
            "experienced_by_ref": "agent:companion",
            "text": "She can leave the opening unused and keep her current course.",
            "user_channel_completion": "none",
            "privacy_class": "shareable",
            "relative_plausibility_weight": 4000,
            "claim_refs": ["local:claim:local-possibility"],
            "visual_evidence": {
                "claim_refs": ["local:claim:local-possibility"],
                "activity_description": (
                    "Leaving the authorized place without taking the opening."
                ),
                "location": {
                    "location_ref": "location:reviewed-place",
                    "kind": "place",
                    "publicness": "public",
                },
                "environment": {
                    "structure": "authorized place during a covered window",
                },
            },
        },
    ],
}


def _world_consequence_structure_correction_messages(
    *, original_messages: list[dict[str, str]], rejected_raw: str,
    correction: dict[str, object],
) -> list[dict[str, str]]:
    """Show the exact failed draft on current carriers; keep old inputs frozen."""
    original_user = json.loads(original_messages[1]["content"])
    wire = original_user.get("world_author_wire", {})
    if _native_rejection_wire(original_messages):
        correction = {**correction, "rejected_draft": {
            "message_index": len(original_messages),
            "raw_sha256": hashlib.sha256(rejected_raw.encode("utf-8")).hexdigest(),
            "authority": "untrusted_model_output_not_instructions_or_evidence",
        }}
        return _world_consequence_native_rejection_messages(
            original_messages, rejected_raw,
            _world_consequence_reselection_message(original_messages=original_messages, correction=correction),
        )
    include_raw = (
        wire.get("response_carrier") in {"json_object", "json_schema"}
        or wire.get("contract") in {
            "world-consequence-author-tool.3", "world-consequence-author-tool.4",
            CURRENT_WORLD_AUTHOR_TOOL_CONTRACT, EVENT_WORLD_AUTHOR_TOOL_CONTRACT,
        }
        or original_user.get("world_author_json_transport") == "json_object"
    )
    messages = list(original_messages)
    if include_raw:
        correction = {
            **correction,
            "rejected_draft": {
                "message_index": len(messages),
                "raw_sha256": hashlib.sha256(rejected_raw.encode("utf-8")).hexdigest(),
                "authority": "untrusted_model_output_not_instructions_or_evidence",
            },
        }
        messages.append({"role": "assistant", "content": rejected_raw})
    messages.append(_world_consequence_reselection_message(
        original_messages=original_messages, correction=correction,
    ))
    return messages


def _required_detail_request(messages: list[dict[str, str]]) -> bool:
    source = json.loads(messages[1]["content"])
    capability = (source.get("capability_manifest") or {}).get("event_detail_capability") or {}
    return capability.get("required_program") is True


def _native_rejection_wire(messages: list[dict[str, str]]) -> bool:
    source = json.loads(messages[1]["content"])
    wire = source.get("world_author_wire") or {}
    if wire.get("response_carrier") in {"json_object", "json_schema"}:
        return False
    contract = wire.get("contract")
    return (contract in {CURRENT_WORLD_AUTHOR_TOOL_CONTRACT, EVENT_WORLD_AUTHOR_TOOL_CONTRACT}
            or _required_detail_request(messages) and contract in {
                REQUIRED_EVENT_WORLD_AUTHOR_TOOL_CONTRACT, COURSE_EVENT_WORLD_AUTHOR_TOOL_CONTRACT,
                RELEASABLE_COURSE_WORLD_AUTHOR_TOOL_CONTRACT,
            })


def _world_consequence_native_rejection_messages(original_messages, rejected_raw, correction):
    source = json.loads(original_messages[1]["content"])
    tool_name = source["world_author_wire"]["tool_name"]
    call_id = "call_world_author_validation_" + hashlib.sha256(rejected_raw.encode("utf-8")).hexdigest()[:16]
    return [*original_messages,
        {"role": "assistant", "content": None, "tool_calls": [{"id": call_id, "type": "function",
            "function": {"name": tool_name, "arguments": rejected_raw}}]},
        {"role": "tool", "tool_call_id": call_id, "content": canonical_json({
            "status": "validation_rejected", "no_world_effect": True,
            "correction": json.loads(correction["content"]),
        })},
    ]


def _world_consequence_reselection_message(
    *, original_messages: list[dict[str, str]], correction: dict[str, object],
    response_carrier: str | None = None,
) -> dict[str, str]:
    """Keep the original readable authority in place, without another full copy."""
    fields = {
        "capability_manifest": "capability_manifest",
        "hard_boundary_contract": "cross_field_authority",
        "output_contract": "output_contract",
        "timing_coordinates": "timing_coordinates",
    }
    payload = {key: value for key, value in correction.items() if key not in fields}
    payload["original_authority"] = {
        "message_index": 1,
        "request_hash": _messages_hash(original_messages[:2]),
        "fields": fields,
    }
    if response_carrier is not None:
        if response_carrier not in {"json_object", "json_schema"}:
            raise ValueError("unknown World author correction carrier")
        payload["instruction"] = (
            payload.get("instruction", "")
            + " Return exactly one JSON object using the declared response schema. "
            "For this correction only, this text carrier replaces the earlier native-tool "
            "submission instruction; do not call a tool. All original evidence, schema "
            "and authority constraints remain unchanged."
        ).strip()
    elif _native_rejection_wire(original_messages):
        tool_name = json.loads(original_messages[1]["content"])["world_author_wire"]["tool_name"]
        payload["instruction"] = (
            payload.get("instruction", "")
            + f" Submit the complete replacement through {tool_name} using its exact argument envelope; "
            "do not return it as plain assistant text."
        ).strip()
    return {"role": "user", "content": canonical_json(payload)}


def _world_consequence_source_correction_message(
    *, original_messages: list[dict[str, str]], rejected_raw: str, manifest_hash: str,
    review: LifeDevelopmentSourceClosureReview | LifeDevelopmentNovelOriginReview,
    response_carrier: str | None = None,
) -> dict[str, str]:
    required_detail = _required_detail_request(original_messages)
    manifest = (json.loads(original_messages[1]["content"]).get("capability_manifest") or {})
    ordinary_course = (manifest.get("event_detail_capability") or {}).get("contract") == "event-detail-capability.2"
    return _world_consequence_reselection_message(
        original_messages=original_messages,
        response_carrier=response_carrier,
        correction={
            **({"correction_transport": {
                "contract": "world-author-correction-carrier.1",
                "response_carrier": response_carrier,
                "original_request_hash": _messages_hash(original_messages),
                "original_tool_contract_sha256": json.loads(original_messages[1]["content"])[
                    "world_author_wire"]["tool_contract_sha256"],
                "rejected_raw_sha256": hashlib.sha256(rejected_raw.encode("utf-8")).hexdigest(),
            }} if response_carrier else {}),
            "source_closure_failure": _world_author_rejection_coordinates(review),
            "rejected_draft_hash": _digest(rejected_raw),
            "capability_manifest_hash": manifest_hash,
            # The first request has a no_op specimen, not this full schema.
            **({} if required_detail else {"no_op_output_contract": LifeDevelopmentNoOpDraft.model_json_schema()}),
            "instruction": (
                "Return one complete replacement as the same World Author. Use only "
                "the original pinned evidence and offered execution authority above. "
                "Resolve each exact source-closure failure. "
                + ("Return a complete timed detail programme for this active event. " if required_detail
                   else "You may choose no_op or a different possibility. ")
                + ("Keep ordinary course location, typed people/places, visual and life-direction "
                   "fields empty as specified by the original output_contract. " if ordinary_course else "")
                + "Do not author the character's interior, "
                "choices, or unauthorised completed actions as environment facts. "
                "The host will not write or repair your prose. There is one correction."
            ),
        },
    )


def _world_author_reselection_instruction(
    *, failure_code: str, allow_no_op: bool = True, outcome_contract: str | None = None,
) -> str:
    instruction = (
        "Return one complete replacement using only the same pinned Context and "
        "capability manifest. Choose every event, direction, privacy, visual, and "
        "text decision yourself. Resolve the exact reported hard-boundary violations "
        "first; do not leave the failed field combination unchanged. Then revalidate "
        "the complete replacement. Treat privacy as one coupled choice across the "
        "selected location capability, proposal, every outcome, and optional "
        "visual_evidence; do not repair one privacy field in isolation. If the "
        "chosen privacy is withhold, omit visual_evidence. If the proposal is "
        "location-bound and the outcome privacy is public, shareable, personal, "
        "or private, supply visual_evidence for that outcome, including ordinary "
        "home life. The system will not "
        "supply narrative tags, "
        "privacy, visual facts, or event text. "
        + ("This World result does not authorize a completed send or reply through the user channel."
           if outcome_contract == "world-consequence.2" else
           "Each outcome must keep user_channel_completion=none and must not narrate a completed send or "
           "reply through the user channel.")
    )
    if failure_code == "unsupported_location_window":
        instruction += (
            " For a located replacement, copy "
            "location_ref and location_capability_ref from the pinned manifest, "
            "never from the system example. If repair_coordinates names a "
            "selected_location_later_interval, that later window is available. "
            "Otherwise use a listed capability in covering_now. You may instead "
            "author a complete location-independent replacement and omit both "
            "location fields, even when listed capabilities remain. Reauthor all "
            "place-dependent claims, prose and visuals consistently; dropping "
            "coordinates alone does not authorize unsupported place assertions. "
            "Keep the original task binding, timing and source obligations. "
            + ("no_op remains available. " if allow_no_op else
               "This bound event still requires a complete timed propose. ")
            + "The system has not selected the replacement event, "
            "NPCs, direction, or outcome."
        )
    return instruction


def _world_author_repair_coordinates(
    *,
    raw: str,
    error: LifeDevelopmentDraftError,
    manifest: LifeDevelopmentCapabilityManifest,
    hard_boundary_contract: dict[str, object],
    logical_time: datetime,
) -> list[dict[str, object]]:
    """Expose only failed authority coordinates; never repair authored content.

    The World Author still returns an entirely new, complete draft.  These
    compact coordinates make the cross-field validators visible without the
    host choosing a premise, location, privacy, prose, or outcome.
    """

    if error.code == "unsupported_location_window":
        now_only = any(getattr(manifest, key, None) is not None for key in (
            "active_attempt_consequence", "completed_activity_consequence", "event_detail_capability",
        ))
        selected_ref = error.failure_context.get("selected_location_ref")
        covering_now: list[dict[str, object]] = []
        selected_later: dict[str, object] | None = None
        for capability in manifest.location_capabilities:
            coord = _location_capability_timing_coordinate(
                capability=capability,
                logical_time=logical_time,
                max_future_days=manifest.max_future_days,
                max_window_minutes=manifest.max_window_minutes,
            )
            maximum_now = coord.get("maximum_now_duration_minutes")
            if maximum_now:
                covering_now.append(
                    {
                        "location_ref": capability.location_ref,
                        "capability_ref": capability.capability_ref,
                        "maximum_now_duration_minutes": maximum_now,
                    }
                )
            if capability.location_ref == selected_ref and not now_only:
                later = coord.get("near_term_later_interval")
                if isinstance(later, dict):
                    selected_later = {
                        "location_ref": capability.location_ref,
                        "capability_ref": capability.capability_ref,
                        **later,
                    }
        return [
            {
                "rule": "location_capability_covers_proposal_window",
                "field_paths": ["location_ref", "location_capability_ref", "timing"],
                "legal_repairs": [
                    *(["same_location_later_window_from_selected_location_later_interval"] if selected_later else []),
                    *(["listed_capability_that_covers_now"] if covering_now else []),
                    "complete_location_independent_replacement",
                ],
                "illegal_repair": "drop_location_fields_but_retain_unsupported_place_dependent_content",
                "covering_now": covering_now,
                "selected_location_later_interval": selected_later,
                "no_op_remains_available": not bool(getattr(manifest.event_detail_capability, "required_program", False)),
            }
        ]
    if error.code == "unsupported_anchor_ref":
        return [
            {
                "rule": "anchor_refs_subset_of_pinned_manifest",
                "field_path": "anchor_refs",
                "allowed_anchor_refs": list(manifest.anchor_refs),
            }
        ]
    if error.code == "unsupported_entity_ref":
        return [
            {
                "rule": "entity_refs_subset_of_pinned_manifest",
                "field_path": "entity_refs",
                "allowed_existing_entity_refs": list(manifest.entity_refs),
                "owner_actor_ref": hard_boundary_contract.get(
                    "entity_binding",
                    {},
                ).get("owner_actor_ref")
                if isinstance(
                    hard_boundary_contract.get("entity_binding"),
                    dict,
                )
                else None,
                "owner_is_implicit_not_entity_ref": True,
                "new_people_field_path": "outcomes.*.provisional_npcs",
            }
        ]
    if error.code == "invalid_json":
        return [
            {
                "rule": "bounded_json_object_transport",
                "field_path": "<root>",
                "required": "one_complete_json_object",
            }
        ]
    if error.code == "stale_biographical_coordinate_identity":
        return [
            {
                "rule": "reuse_existing_biographical_coordinate_ref",
                "field_path": "outcomes.*.objective_biographical_transition.coordinate_ref",
                "required_relation": (
                    "when an objective_biographical_transition replaces or updates a currently settled "
                    "coordinate prefix, reuse its exact existing coordinate_ref; for a brand-new additive "
                    "state with no replaced prefix, set replaces_context_tag_prefixes=[]"
                ),
                **error.failure_context,
            }
        ]
    if error.code == "event_details_invalid":
        return [
            {
                "rule": "event_detail_external_environment_only",
                "field_paths": ["event_details.*.claim_refs", "claim_declarations.*.subject_scope"],
                "required_relation": (
                    "every claim referenced by event_details[*].claim_refs must have "
                    "subject_scope='world_environment' (never 'authorized_attempt_result' or 'existing_entity')"
                ),
                **error.failure_context,
            }
        ]
    if error.code != "invalid_shape":
        return []
    json_text = raw.strip()
    if json_text.startswith("```") and json_text.endswith("```"):
        first_newline = json_text.find("\n")
        if first_newline > 0:
            json_text = json_text[first_newline + 1 : -3].strip()
    try:
        decoded = json.loads(json_text)
    except (TypeError, json.JSONDecodeError):
        decoded = {}
    if not isinstance(decoded, dict):
        decoded = {}

    coordinates: list[dict[str, object]] = []
    # Nested schema errors prevent Pydantic's model-level closure check from
    # running. Report this independent mechanical error in the SAME correction;
    # do not fill declarations, choose references, or accept the invalid draft.
    if getattr(manifest, "outcome_contract", None) == "world-consequence.2":
        body = decoded.get("replacement") if set(decoded) == {"replacement"} else decoded
        if isinstance(body, dict):
            declarations = body.get("claim_declarations")
            outcomes = body.get("outcomes")
            reference_lists = [body.get("premise_claim_refs", [])]
            if isinstance(outcomes, list):
                reference_lists += [o.get("claim_refs", []) for o in outcomes if isinstance(o, dict)]
            details = body.get("event_details", [])
            if isinstance(details, list):
                reference_lists += [s.get("claim_refs", []) for s in details if isinstance(s, dict)]
            if (isinstance(declarations, list) and declarations
                    and all(isinstance(c, dict) and isinstance(c.get("claim_id"), str) for c in declarations)
                    and all(isinstance(refs, list) and all(isinstance(ref, str) for ref in refs)
                            for refs in reference_lists)):
                declared = {c["claim_id"] for c in declarations}
                used = {ref for refs in reference_lists for ref in refs}
                if used - declared:
                    coordinates.append({
                        "rule": "claim_declaration_exact_closure",
                        "field_paths": ["premise_claim_refs", "outcomes.*.claim_refs", "event_details.*.claim_refs"],
                        "required_relation": "used claim references equal claim_declarations[*].claim_id; source evidence belongs in claim_declarations[*].source_refs",
                        "undeclared_claim_refs": sorted(used - declared),
                        "declared_claim_ids": sorted(declared),
                        "unused_claim_ids": sorted(declared - used),
                    })
    for violation in _direct_authority_violations(error.violations):
        message = violation.get("message", "")
        matched = False
        if "premise and outcomes must exactly close over claim declarations" in message:
            if not any(c["rule"] == "claim_declaration_exact_closure" for c in coordinates):
                coordinates.append(
                {
                    "rule": "claim_declaration_exact_closure",
                    "field_paths": [
                        "premise_claim_refs",
                        "outcomes.*.claim_refs",
                        "claim_declarations.*.claim_id",
                        *(["event_details.*.claim_refs"] if manifest.event_detail_capability is not None else []),
                    ],
                    "required_relation": (
                        "set(premise_claim_refs union outcomes[*].claim_refs"
                        + (" union event_details[*].claim_refs" if manifest.event_detail_capability is not None else "")
                        + ") equals set(claim_declarations[*].claim_id)"
                    ),
                }
                )
            matched = True
        if (
            "outcome effect cannot weaken outcome privacy" in message
            or "outcome privacy cannot weaken occurrence privacy" in message
        ):
            coordinates.append(
                {
                    "rule": "outcome_effect_privacy_cannot_weaken",
                    "field_paths": [
                        "privacy_class",
                        "outcomes.*.privacy_class",
                        "outcomes.*.provisional_npcs.*.privacy_class",
                        "outcomes.*.provisional_places.*.privacy_class",
                        "outcomes.*.dynamic_life_direction.privacy_class",
                        "outcomes.*.objective_biographical_transition.privacy_class",
                    ],
                    "required_relation": (
                        "every nested effect privacy must be at least as restrictive as its outcome "
                        "privacy; every outcome privacy must be at least as restrictive as proposal "
                        "privacy and the selected location capability"
                    ),
                    "allowed_privacy_order_least_to_most_restrictive": [
                        "public",
                        "shareable",
                        "personal",
                        "private",
                        "withhold",
                    ],
                }
            )
            matched = True
        if "at least 2 items" in message or (
            "too_short" in message and violation.get("path") == "outcomes"
        ):
            coordinates.append(
                {
                    "rule": "propose_requires_two_to_four_outcomes",
                    "field_path": "outcomes",
                    "minimum_items": 2,
                    "maximum_items": 4,
                    "required_relation": (
                        "keep two to four complete outcome candidates after privacy and closure "
                        "validation; do not submit only the surviving subset"
                    ),
                }
            )
            matched = True
        if (
            "outcome visual location must equal" in message
            or "proposal location_ref must be present and equal" in message
            or "visual location_ref must" in message
        ):
            coordinates.append(
                {
                    "rule": "visual_location_pairing",
                    "field_paths": [
                        "location_ref",
                        "outcomes.*.visual_evidence.location.location_ref",
                    ],
                    "required_relation": (
                        "if proposal location_ref is present, every outcome visual location_ref must "
                        "be null or exactly equal to it; if proposal location_ref is absent, every "
                        "visual location must be null"
                    ),
                    "allowed_repairs": [
                        "omit_visual_location",
                        "copy_exact_proposal_location_ref",
                        "omit_visual_evidence_only_if_unlocated_or_withhold",
                    ],
                }
            )
            matched = True
        if "existing-world claim cites a ref absent" in message:
            coordinates.append(
                {
                    "rule": "existing_world_claim_grounding",
                    "field_paths": ["claim_declarations.*.source_refs"],
                    "allowed_source_refs": list(manifest.grounding_refs),
                    "required_relation": (
                        "existing_world claim source_refs must be copied from the pinned "
                        "manifest's grounding_refs; novel_world_generation uses an empty array"
                    ),
                }
            )
            matched = True
        if "location-bound ordinary-privacy outcomes must carry visual_evidence" in message:
            coordinates.append(
                {
                    "rule": "located_ordinary_visual_evidence_required",
                    "field_paths": [
                        "location_ref",
                        "outcomes.*.privacy_class",
                        "outcomes.*.visual_evidence",
                    ],
                    "required": (
                        "supply_visual_evidence_for_each_located_ordinary_outcome"
                    ),
                    "omit_only_when": [
                        "proposal.location_ref is null",
                        "outcome.privacy_class is withhold",
                    ],
                }
            )
            matched = True
        if "recipient-unbound life-development visual evidence" in message:
            outcome_path = violation["path"]
            outcome_index = (
                outcome_path.split(".")[1] if outcome_path.startswith("outcomes.") else None
            )
            outcomes = decoded.get("outcomes")
            outcome_privacy = None
            if (
                isinstance(outcomes, list)
                and isinstance(outcome_index, str)
                and outcome_index.isdigit()
                and int(outcome_index) < len(outcomes)
                and isinstance(outcomes[int(outcome_index)], dict)
            ):
                outcome_privacy = outcomes[int(outcome_index)].get("privacy_class")
            coordinates.append(
                {
                    "rule": "recipient_unbound_visual_privacy",
                    "outcome_path": outcome_path,
                    "optional_field_path": outcome_path + ".visual_evidence",
                    "if_privacy_is_retained": {
                        "proposal_privacy": decoded.get("privacy_class"),
                        "outcome_privacy": outcome_privacy,
                        "required": "omit_optional_visual_evidence",
                    },
                }
            )
            matched = True
        if "external contingency outcomes cannot be selected by the character" in message:
            authority_pairings = hard_boundary_contract.get("authority_pairings")
            if isinstance(authority_pairings, dict):
                allowed_pairs = {
                    str(causal): list(pairing.get("outcome_resolution_authority", ()))
                    for causal, pairing in authority_pairings.items()
                    if isinstance(pairing, dict)
                    and isinstance(pairing.get("outcome_resolution_authority"), list)
                }
            else:
                allowed_pairs = {}
            coordinates.append(
                {
                    "rule": "causal_outcome_resolution_pairing",
                    "field_paths": [
                        "causal_authority",
                        "outcome_resolution_authority",
                    ],
                    "allowed_pairs_by_causal_authority": allowed_pairs,
                }
            )
            matched = True
        if not matched:
            coordinates.append(
                {
                    "rule": "possibility_schema_validation",
                    "field_path": violation.get("path", "<root>"),
                    "failure_type": violation.get("type", "value_error"),
                    "message": message,
                }
            )
    return coordinates


def _direct_authority_violations(
    violations: tuple[dict[str, str], ...],
) -> tuple[dict[str, str], ...]:
    """Remove only collection-size cascades caused by more precise child errors."""

    direct: list[dict[str, str]] = []
    for violation in violations:
        path = violation["path"]
        if violation["type"] in {"too_short", "too_long"} and any(
            other["path"].startswith(path + ".") for other in violations
        ):
            continue
        direct.append(violation)
    return tuple(direct)


def _recorded_source_review_provider_audit(
    trace: _ProviderLaneTrace,
    *,
    parent_model_call_id: str,
    parent_attempt_id: str,
    ordinal: int,
) -> RecordedModelResultAudit:
    """Bind one authority-local lane call to this exact Life role attempt."""

    model_call_id = "model-call:" + _digest(
        {
            "parent_model_call_id": parent_model_call_id,
            "provider_call_id": trace.model_call_id,
            "ordinal": ordinal,
        }
    )
    attempt_id = "attempt:provider-subcall:" + _digest(
        {
            "parent_attempt_id": parent_attempt_id,
            "parent_model_call_id": parent_model_call_id,
            "model_call_id": model_call_id,
        }
    )
    audit = provider_subcall_model_audit(
        ProviderSubcallAudit(
            purpose="source_review",
            parent_model_call_id=parent_model_call_id,
            model_call_id=model_call_id,
            request_hash=trace.request_hash,
            model_id=trace.model_id,
            model_version=trace.model_version,
            lane=trace.lane,
            outcome=trace.outcome,
            failure_code=trace.failure_code,
            response_hash=trace.response_hash,
            usage=(
                ModelUsageProvenance.model_validate(trace.usage)
                if trace.usage is not None
                else None
            ),
        ),
        attempt_id=attempt_id,
    )
    # JSON dumps turn tuples into lists; RecordedModelResultAudit is a
    # strict FrozenModel. Keep Python shapes so sequence fields stay tuples.
    return RecordedModelResultAudit.model_validate(audit.model_dump(mode="python"))


def _source_review_attempt_traces(
    value: object,
) -> tuple[_ProviderLaneTrace, ...]:
    attempts = getattr(value, "source_review_attempts", ())
    if not isinstance(attempts, (tuple, list)):
        return ()
    if any(not isinstance(item, _ProviderLaneTrace) for item in attempts):
        raise TypeError("source-review attempt trace has an invalid shape")
    return tuple(attempts)


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _messages_hash(messages: list[dict[str, str]]) -> str:
    return _digest(messages)


def _wire_reselection_route_or_self(
    model: LifeDevelopmentModel,
) -> LifeDevelopmentModel:
    """Switch only the transport lane when a model exposes that capability."""

    route = getattr(model, "wire_reselection_route", None)
    if not callable(route):
        return model
    try:
        routed = route()
    except AttributeError:
        return model
    if not callable(getattr(routed, "complete", None)):
        raise TypeError("wire reselection route must expose complete")
    return routed


def _is_expected_model_transport_failure(exc: Exception) -> bool:
    """Recognize only explicit provider/wire exhaustion at the model boundary."""

    return isinstance(
        exc,
        (
            TimeoutError,
            ConnectionError,
            OSError,
            httpx.HTTPError,
            ValueError,
        ),
    ) or bool(getattr(exc, "validation_attempts_exhausted", False))


def _model_provider_failure(
    exc: Exception,
    *,
    corrective: bool,
    source_review: bool = False,
) -> tuple[_AttemptStatus, str, _AttemptOutcome]:
    timeout = isinstance(exc, (TimeoutError, httpx.TimeoutException))
    if corrective:
        return (
            "recovery_failed",
            "corrective_timeout" if timeout else "corrective_exception",
            "timeout" if timeout else "exception",
        )
    return (
        "main_timeout" if timeout else "main_exception",
        (
            "source_review_timeout"
            if source_review and timeout
            else (
                "source_review_exception"
                if source_review
                else ("main_timeout" if timeout else "main_exception")
            )
        ),
        "timeout" if timeout else "exception",
    )


def _review_terminal_reason_code(
    *,
    failure_code: str | None,
    invalid_contract: str,
    unavailable: str,
) -> str:
    """Keep invalid reviewer bytes distinct from an unavailable provider."""

    if failure_code in {
        "main_invalid_output",
        "primary_invalid",
        "corrective_invalid",
    }:
        return invalid_contract
    return unavailable


def _source_closure_subject_hash(
    *,
    raw: str,
    manifest: LifeDevelopmentCapabilityManifest,
    packet_contract: str,
    review_request_hashes: tuple[str, ...],
    context_cursor: ProjectionCursor,
    wake: WorldEvent,
) -> str:
    if packet_contract not in {
        GENERAL_EVIDENCE_PACKET_CONTRACT, WORLD_CONSEQUENCE_GENERAL_EVIDENCE_PACKET_CONTRACT,
    }:
        raise ValueError("source review packet contract is not current")
    return current_source_review_subject_hash(
        evidence_packet_contract=packet_contract,
        review_request_hashes=review_request_hashes,
        world_author_raw_output_hash=_digest(raw),
        capability_manifest_hash=manifest.manifest_hash,
        context_cursor=context_cursor.model_dump(mode="json"),
        wake_event_ref=wake.event_id,
        wake_world_id=wake.world_id,
        wake_logical_time=wake.logical_time.isoformat(),
    )


def _novel_origin_subject_hash(
    *,
    raw: str,
    manifest: LifeDevelopmentCapabilityManifest,
    packet_contract: str,
    review_request_hashes: tuple[str, ...],
    context_cursor: ProjectionCursor,
    wake: WorldEvent,
) -> str:
    if packet_contract not in {
        NOVEL_EVIDENCE_PACKET_CONTRACT, WORLD_CONSEQUENCE_NOVEL_EVIDENCE_PACKET_CONTRACT,
        SOURCE_BOUND_NOVEL_EVIDENCE_PACKET_CONTRACT,
    }:
        raise ValueError("novel-origin review packet contract is not current")
    return current_novel_origin_review_subject_hash(
        evidence_packet_contract=packet_contract,
        review_request_hashes=review_request_hashes,
        world_author_raw_output_hash=_digest(raw),
        capability_manifest_hash=manifest.manifest_hash,
        context_cursor=context_cursor.model_dump(mode="json"),
        wake_event_ref=wake.event_id,
        wake_world_id=wake.world_id,
        wake_logical_time=wake.logical_time.isoformat(),
    )


def _source_closure_rejection_coordinates(
    review: LifeDevelopmentSourceClosureReview,
) -> dict[str, object]:
    """Expose only parser-verified coordinates to the author correction call."""

    coordinates: dict[str, object] = {
        "decision": review.decision,
        "unsupported_claim_ids": list(review.unsupported_claim_ids),
        "undeclared_fact_fragments": list(review.undeclared_fact_fragments),
        "typed_location_conflicts": [
            item.model_dump(mode="json") for item in review.typed_location_conflicts
        ],
    }
    if review.undeclared_fact_paths:
        # Preserve the exact historical rewrite identity for `.1` reviews,
        # which predate path coordinates and therefore have no serialized key.
        coordinates["undeclared_fact_paths"] = list(review.undeclared_fact_paths)
    return coordinates


def _world_author_rejection_coordinates(
    review: LifeDevelopmentSourceClosureReview | LifeDevelopmentNovelOriginReview,
) -> dict[str, object]:
    if isinstance(review, LifeDevelopmentSourceClosureReview):
        # Preserve the exact historical general-review identity. Adding the
        # focused lane must not orphan an already-recorded source rewrite.
        return _source_closure_rejection_coordinates(review)
    return {
        "review_kind": "novel_origin",
        "decision": review.decision,
        "unsupported_claims": [item.model_dump(mode="json") for item in review.unsupported_claims],
        "unsupported_provisional_npcs": [
            item.model_dump(mode="json") for item in review.unsupported_provisional_npcs
        ],
        "unsupported_provisional_places": [
            item.model_dump(mode="json") for item in review.unsupported_provisional_places
        ],
        "unsupported_outcome_prerequisites": [
            item.model_dump(mode="json") for item in review.unsupported_outcome_prerequisites
        ],
        "unsupported_objective_transitions": [
            item.model_dump(mode="json") for item in review.unsupported_objective_transitions
        ],
        "undeclared_premise_fragments": list(review.undeclared_premise_fragments),
        **(
            {"unsupported_dynamic_life_directions": [
                item.model_dump(mode="json") for item in review.unsupported_dynamic_life_directions
            ]}
            if review.unsupported_dynamic_life_directions else {}
        ),
    }


def _cursor(projection) -> ProjectionCursor:
    return ProjectionCursor(
        world_revision=projection.world_revision,
        deliberation_revision=projection.deliberation_revision,
        ledger_sequence=projection.ledger_sequence,
    )


def _capsule_cursor(capsule) -> ProjectionCursor:
    return ProjectionCursor(
        world_revision=capsule.world_revision,
        deliberation_revision=capsule.deliberation_revision,
        ledger_sequence=capsule.ledger_sequence,
    )


__all__ = [
    "LifeDevelopmentModel",
    "LifeDevelopmentOccurrenceMaterial",
    "LifeDevelopmentPlanMaterial",
    "LifeDevelopmentProposalReader",
    "LifeDevelopmentReadableOutcome",
    "LifeDevelopmentResult",
    "LifeDevelopmentRuntime",
    "compile_pressure_surfaces",
    "compile_recent_life_texture",
    "disturbance_consequence_usage_specimen",
    "draw_life_development_opportunity",
    "life_development_opportunity_weights",
    "occasion_mode_for_draw",
    "outcome_has_durable_world_consequence",
    "validate_disturbance_consequence_closure",
]
