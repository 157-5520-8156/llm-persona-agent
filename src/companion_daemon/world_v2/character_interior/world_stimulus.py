"""One CharacterInterior lane for committed life, silence, and plan stimuli.

The module preserves the three historical durable trigger identities while
removing their three independent semantic authors.  Scheduling, claims, CAS,
typed Appraisal authority and downstream Affect opening remain deterministic;
only the character decides whether a pinned stimulus changes her private
appraisal and what that appraisal means.
"""

from __future__ import annotations

import asyncio
from collections import OrderedDict
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
import logging
import time
import sqlite3
from threading import RLock
from weakref import finalize
from typing import Protocol

from ..affect_target_bounds import (
    STANDARD_DECAY_OBJECT_REF,
    STANDARD_DECAY_SCHEMA_VERSION,
    STANDARD_RESIDUE_OBJECT_REF,
    STANDARD_RESIDUE_SCHEMA_VERSION,
    lower_bounds_from_projection,
    select_decay_object_ref,
)
from ..aspiration_events import (
    ASPIRATION_POLICY_REF,
    AspirationAbandonedPayload,
    AspirationPlantedPayload,
    AspirationReinforcedPayload,
    AspirationRevisedPayload,
)
from ..character_life_response_contract import (
    CHARACTER_LIFE_RESPONSE_POLICY_REF,
    CHARACTER_LIFE_RESPONSE_REGISTRY_VERSION,
    validate_character_life_response_coverage,
)
from ..character_life_experience_runtime import CharacterLifeExperienceRuntime
from ..occurrence_result_content_runtime import require_published_world_consequence
from ..character_life_response_runtime import (
    CharacterLifeResponseRuntime,
    character_life_response_id,
    EVENT_PREFIX as _RESPONSE_EVENT_PREFIX,
    RESPONSE_PREFIX as _RESPONSE_PREFIX,
)
from ..world_stimulus_choice_authority import world_life_response_capability
from ..event_identity import domain_idempotency_key
from ..errors import ConcurrencyConflict, LedgerIntegrityError
from ..immediate_emotion_proposal_worker import ImmediateEmotionProposalWorker
from ..perception import PerceptionResultAcceptedPayload, perception_result_trigger_id
from ..perception_result_context import PerceptionResultReader
from ..projection import InternalAuthorityReader
from ..proposal_audit_schemas import (
    ModelResultRecordedPayload,
    RecordedCharacterInteriorTurnLineage,
    ProposalRecordedV2Payload,
    RecordedModelResultAudit,
    RecordedModelRoute,
    canonical_json,
    decode_recorded_proposal,
    model_audit_json,
    sha256,
)
from ..proposal_envelope import (
    AspirationTransitionPayload,
    CanonicalTypedPayload,
    DecisionProposal,
    InteriorDecisionProposal,
    ProposalEvidenceRef,
    TypedChange,
    validate_proposal_envelope,
)
from ..schemas import (
    AffectProposalProjection,
    AspirationProjection,
    ClaimLease,
    ExperienceOccurrenceSettlementBinding,
    ExperienceProjection,
    ProjectionCursor,
    TriggerProcess,
    WorldEvent,
)
from ..relationship_acceptance_runtime import RelationshipAcceptanceRuntime
from ..relationship_proposal_compiler import RelationshipProposalCompiler
from ..schema_core import EvidenceRef, FrozenModel
from ..world_life_intent_contract import (
    WORLD_LIFE_INTENT_REGISTRY_VERSION,
    world_life_intent_capability,
)
from ..world_life_intent_runtime import WorldLifeIntentRuntime, world_life_plan_id
from .contracts import (
    InteriorAffectOpenTransition,
    InteriorAffectResolveTransition,
    InteriorAffectSupersedeTransition,
    InteriorAffectUpdateTransition,
    _InteriorAuthorLineage,
    _InteriorCapabilityManifest,
    InteriorStimulus,
)
from .audit import (
    causal_opportunity_lineage_fields,
    technical_character_interior_model_result,
)
from .run_result import (
    CAUSAL_OPPORTUNITY_CONTRACT_VERSION,
    CausalOpportunityHealth,
    CausalOpportunityIdentity,
    CausalOpportunityPolicy,
    CausalOpportunityRuntime,
    CausalOpportunitySource,
    CharacterInteriorRunResult,
    causal_opportunity_policy_from_attempt_id,
    DEFAULT_CAUSAL_OPPORTUNITY_POLICY,
)
from .core import CharacterInterior
from .experience_transitions import (
    ExperienceTransitionSettlement,
    ExperienceTransitionCapability,
    build_experience_transition_capability,
    materialize_experience_transition_change,
    validate_experience_transition_draft,
)
from .ports import _AuthorityRequest
from .relationship_context import relationship_transition_subject_refs
from .structured_role import _WorldStimulusAppraisalResult
from .world_stimulus_retry import WorldStimulusRetrySchedule


_LOG = logging.getLogger(__name__)


PURPOSE = "world_stimulus_appraisal"
PROPOSAL_TYPE = "world_stimulus_appraisal_result"
PAYLOAD_CONTRACT = "character-interior-world-stimulus-appraisal-result.1"
def _silence_context_note():
    from ..silence_observation import SILENCE_CONTEXT_NOTE
    return SILENCE_CONTEXT_NOTE


_PROCESS_PRIORITY = (
    "perception_result_deliberation",
    "npc_world_appraisal",
    "silence_appraisal",
    "plan_disruption_appraisal",
    "life_reflection",
)
_SOURCE_EVENT_TYPE = {
    "perception_result_deliberation": "PerceptionResultAccepted",
    "npc_world_appraisal": "WorldOccurrenceSettled",
    "silence_appraisal": "ExecutionReceiptRecorded",
    "plan_disruption_appraisal": "ActivityAbandoned",
    "life_reflection": "AppraisalAccepted",
}
_STIMULUS_KIND = {
    "perception_result_deliberation": "attended_perception_result",
    "npc_world_appraisal": "settled_world_occurrence",
    "silence_appraisal": "unanswered_visible_expression",
    "plan_disruption_appraisal": "abandoned_activity_plan",
    "life_reflection": "settled_world_occurrence_reflection",
}
_EVIDENCE_KIND = {
    "perception_result_deliberation": "committed_world_event",
    "npc_world_appraisal": "settled_world_event",
    "silence_appraisal": "committed_world_event",
    "plan_disruption_appraisal": "committed_world_event",
    "life_reflection": "committed_world_event",
}

_PERCEPTION_RESULT_CONTEXT_LIMIT = 720
_TECHNICAL_FAILURE_DEFER_SECONDS = 30.0
_DEFAULT_OPPORTUNITY_MERGE_WINDOW_SECONDS = 300
_DEFAULT_OPPORTUNITY_EXPIRY_SECONDS = 7 * 24 * 60 * 60
_CURRENT_TRIGGER_ID: ContextVar[str | None] = ContextVar(
    "world_stimulus_current_trigger_id",
    default=None,
)
_CURRENT_TRIGGER_IDS: ContextVar[tuple[str, ...]] = ContextVar(
    "world_stimulus_current_trigger_ids",
    default=(),
)


def _canonical(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _cursor(projection: object) -> ProjectionCursor:
    return ProjectionCursor(
        world_revision=projection.world_revision,
        deliberation_revision=projection.deliberation_revision,
        ledger_sequence=projection.ledger_sequence,
    )


def _perception_result_material(
    *,
    source_event: WorldEvent,
    reader: PerceptionResultReader | None,
) -> dict[str, object]:
    """Resolve a provider descriptor without promoting it to a World fact."""

    if source_event.event_type != "PerceptionResultAccepted" or reader is None:
        raise ValueError("perception result content authority is unavailable")
    result = PerceptionResultAcceptedPayload.model_validate_json(source_event.payload_json).result
    content = reader.read_exact(result_ref=result.result_ref)
    if (
        content is None
        or content.result_ref != result.result_ref
        or content.result_hash != result.result_hash
        or "sha256:" + hashlib.sha256(content.text.encode("utf-8")).hexdigest()
        != result.result_hash
    ):
        raise ValueError("perception result content does not bind its accepted descriptor")
    text = content.text[:_PERCEPTION_RESULT_CONTEXT_LIMIT]
    return {
        "kind": "external_perception_descriptor",
        "epistemic_status": "provider_observation_not_world_fact",
        "result_id": result.result_id,
        "request_id": result.request_id,
        "analysis_kind": result.analysis_kind,
        "content_privacy_class": result.content_privacy_class,
        "accepted_at": result.accepted_at.isoformat(),
        "result_ref": result.result_ref,
        "result_hash": result.result_hash,
        "receipt_event_ref": result.receipt_event_ref,
        "receipt_event_payload_hash": result.receipt_event_payload_hash,
        "text": text,
        "truncated": text != content.text,
    }


def _active_aspiration_capability(
    projection: object,
    *,
    actor_ref: str,
) -> list[dict[str, object]]:
    """Exact active heads offered as capability, never as a direction menu."""

    active = sorted(
        (
            item
            for item in projection.aspirations
            if item.owner_actor_ref == actor_ref and item.status == "active"
        ),
        key=lambda item: (
            item.last_revised_at or item.last_reinforced_at or item.planted_at,
            item.aspiration_id,
        ),
        reverse=True,
    )[:16]
    return [
        {
            "aspiration_id": item.aspiration_id,
            "entity_revision": item.entity_revision,
            "text": item.text,
            "privacy_class": item.privacy_class,
            "planted_event_ref": item.planted_event_ref,
            "authority_source_ref": item.revision_event_ref or item.planted_event_ref,
            "origin_kind": item.origin_kind,
            "tension_summary": item.tension_summary,
            "tension_source_refs": list(item.tension_source_refs),
        }
        for item in active
    ]


def _active_affect_capability(projection: object) -> list[dict[str, object]]:
    """Expose exact mutable Affect heads without suggesting a transition."""

    baseline_by_dimension = {
        item.dimension: item.baseline_bp for item in projection.affect_baselines
    }
    active = sorted(
        (item for item in projection.affect_episodes if item.status == "active"),
        key=lambda item: (item.updated_at, item.episode_id),
        reverse=True,
    )[:16]
    return [
        {
            "episode_id": episode.episode_id,
            "entity_revision": episode.entity_revision,
            "origin_event_ref": episode.origin.accepted_event_ref,
            "opened_at": episode.opened_at.isoformat(),
            "updated_at": episode.updated_at.isoformat(),
            "components": [
                {
                    "component_id": component.component_id,
                    "dimension": component.dimension,
                    "current_intensity_bp": component.intensity_bp,
                    "minimum_target_intensity_bp": max(
                        component.decay_profile.floor_bp,
                        component.residue_bp,
                        baseline_by_dimension.get(component.dimension, 0),
                    ),
                    "source_cluster_ref": component.source_cluster_ref,
                }
                for component in episode.components
            ],
        }
        for episode in active
    ]


@dataclass(frozen=True, slots=True)
class _PreparedWorldStimulusAudit:
    request: _AuthorityRequest
    source_event: WorldEvent
    decision: DecisionProposal
    lineage: _InteriorAuthorLineage
    opportunity_identity: CausalOpportunityIdentity
    plan_response: bool = False


@dataclass(frozen=True, slots=True)
class _WorldStimulusOpportunityBatch:
    """One merge-window batch routed through one CharacterInterior turn."""

    processes: tuple[TriggerProcess, ...]
    source_events: tuple[WorldEvent, ...]
    identity: CausalOpportunityIdentity


@dataclass(frozen=True, slots=True)
class _WorldStimulusLocatedSource:
    process: TriggerProcess
    source_event: WorldEvent
    policy: CausalOpportunityPolicy

    @property
    def route_source(self) -> CausalOpportunitySource:
        return CausalOpportunitySource(
            source_ref=self.source_event.event_id,
            process_ref=self.process.trigger_id,
            process_kind=self.process.process_kind,
            causal_key=self.source_event.correlation_id,
            logical_time=self.source_event.logical_time,
            policy=self.policy,
        )


class _WorldStimulusRelationshipSettlement(Protocol):
    """Optional deterministic consumer of this exact authored audit."""

    @property
    def ledger(self) -> object: ...

    async def process(
        self,
        *,
        world_id: str,
        audit_cursor: ProjectionCursor,
        current_cursor: ProjectionCursor,
        proposal_id: str,
        source_event: WorldEvent,
    ) -> object: ...

    def is_pending(
        self,
        *,
        world_id: str,
        audit_cursor: ProjectionCursor,
        current_cursor: ProjectionCursor,
        proposal_id: str,
        source_event: WorldEvent,
    ) -> bool: ...


class _WorldStimulusRelationshipWorkResult(FrozenModel):
    status: str
    source_proposal_id: str
    typed_proposal_id: str | None = None
    replayed: bool = False


class _WorldStimulusAspirationWorkResult(FrozenModel):
    status: str
    source_proposal_id: str
    event_ref: str | None = None
    replayed: bool = False


class _WorldStimulusRelationshipSignalSettlement:
    """Deterministically settle one signal from the same CharacterInterior audit.

    There is intentionally no model port here.  The source purpose has already
    authored and validated the optional signal; this object only re-proves its
    durable source/capability closure, records typed authority and accepts it.
    """

    def __init__(
        self,
        *,
        ledger: object,
        compiler: RelationshipProposalCompiler,
        acceptance: RelationshipAcceptanceRuntime,
        owner_id: str,
        source: str = "world-v2:character-interior-world-relationship",
    ) -> None:
        if not owner_id:
            raise ValueError("world stimulus relationship settlement needs an owner")
        if compiler.ledger is not ledger or acceptance.ledger is not ledger:
            raise ValueError("world stimulus relationship dependencies must own the exact ledger")
        self._ledger = ledger
        self._compiler = compiler
        self._acceptance = acceptance
        self._owner_id = owner_id
        self._source = source

    @property
    def ledger(self) -> object:
        return self._ledger

    async def process(
        self,
        *,
        world_id: str,
        audit_cursor: ProjectionCursor,
        current_cursor: ProjectionCursor,
        proposal_id: str,
        source_event: WorldEvent,
    ) -> _WorldStimulusRelationshipWorkResult:
        accepted = await self._accepted_descendant(
            world_id=world_id,
            audit_cursor=audit_cursor,
            current_cursor=current_cursor,
            proposal_id=proposal_id,
            source_event=source_event,
        )
        if accepted is not None:
            return _WorldStimulusRelationshipWorkResult(
                status="accepted",
                source_proposal_id=proposal_id,
                typed_proposal_id=accepted,
                replayed=True,
            )
        compiled = await self._compile(
            world_id=world_id,
            audit_cursor=audit_cursor,
            current_cursor=current_cursor,
            proposal_id=proposal_id,
            source_event=source_event,
        )
        if compiled.status == "no_change":
            return _WorldStimulusRelationshipWorkResult(
                status="no_change",
                source_proposal_id=proposal_id,
            )
        if compiled.typed_proposal_id is None or compiled.acceptance_cursor is None:
            raise RuntimeError("world stimulus relationship candidate is incomplete")

        def accept():
            return self._acceptance.accept_runtime_owned(
                handle=self._acceptance.pin_proposal(
                    cursor=compiled.acceptance_cursor,
                    proposal_id=compiled.typed_proposal_id,
                ),
                actor=self._owner_id,
                source=self._source,
            )

        try:
            if self._ledger.blocks_event_loop:
                await asyncio.to_thread(accept)
            else:
                accept()
        except ConcurrencyConflict:
            head = await self._current_cursor()
            accepted = await self._accepted_descendant(
                world_id=world_id,
                audit_cursor=audit_cursor,
                current_cursor=head,
                proposal_id=proposal_id,
                source_event=source_event,
            )
            if accepted is None:
                raise
            return _WorldStimulusRelationshipWorkResult(
                status="accepted",
                source_proposal_id=proposal_id,
                typed_proposal_id=accepted,
                replayed=True,
            )
        return _WorldStimulusRelationshipWorkResult(
            status="accepted",
            source_proposal_id=proposal_id,
            typed_proposal_id=compiled.typed_proposal_id,
        )

    def is_pending(
        self,
        *,
        world_id: str,
        audit_cursor: ProjectionCursor,
        current_cursor: ProjectionCursor,
        proposal_id: str,
        source_event: WorldEvent,
    ) -> bool:
        accepted = self._compiler.accepted_world_stimulus_descendant(
            world_id=world_id,
            audit_cursor=audit_cursor,
            current_cursor=current_cursor,
            proposal_id=proposal_id,
            source_event_id=source_event.event_id,
        )
        if accepted is not None:
            return False
        return self._compiler.world_stimulus_signal_present(
            world_id=world_id,
            audit_cursor=audit_cursor,
            current_cursor=current_cursor,
            proposal_id=proposal_id,
            source_event_id=source_event.event_id,
        )

    def is_pending_in_projection(self, *, projection, audit) -> bool:
        return self._compiler.is_world_stimulus_pending_in_projection(
            projection=projection, audit=audit,
        )

    async def _compile(self, **kwargs):  # type: ignore[no-untyped-def]
        source_event = kwargs.pop("source_event")

        def run():
            return self._compiler.record_world_stimulus_rebased(
                **kwargs,
                source_event_id=source_event.event_id,
            )

        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(run)
        return run()

    async def _accepted_descendant(self, **kwargs):  # type: ignore[no-untyped-def]
        source_event = kwargs.pop("source_event")

        def run():
            return self._compiler.accepted_world_stimulus_descendant(
                **kwargs,
                source_event_id=source_event.event_id,
            )

        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(run)
        return run()

    async def _current_cursor(self) -> ProjectionCursor:
        projection = (
            await asyncio.to_thread(self._ledger.project)
            if self._ledger.blocks_event_loop
            else self._ledger.project()
        )
        return _cursor(projection)


class _WorldStimulusInteriorAuthorityHandler:
    """Persist one role-authored result in the existing proposal authority."""

    proposal_type = PROPOSAL_TYPE

    def __init__(
        self,
        *,
        ledger: object,
        owner_id: str,
        perception_result_reader: PerceptionResultReader | None = None,
        life_content_store=None,
        source: str = "world-v2:character-interior-world-stimulus-authority",
    ) -> None:
        if not owner_id:
            raise ValueError("world stimulus authority needs an owner")
        self._ledger = ledger
        self._owner_id = owner_id
        self._perception_result_reader = perception_result_reader
        self._source = source
        self._life_content_store = life_content_store

    async def prepare(
        self,
        request: _AuthorityRequest,
        proposal: dict[str, object],
    ) -> object:
        manifest = request.capability_manifest
        if (
            request.purpose != PURPOSE
            or manifest is None
            or manifest.capability_kind != PURPOSE
            or proposal.get("contract") != "character-interior-typed-proposal.1"
            or proposal.get("proposal_type") != PROPOSAL_TYPE
            or proposal.get("purpose") != PURPOSE
            or proposal.get("capability_ref") != manifest.capability_ref
            or proposal.get("capability_payload_hash") != manifest.payload_hash
            or proposal.get("source_refs") != list(manifest.source_refs)
        ):
            raise ValueError("world stimulus proposal authority binding is invalid")
        payload = proposal.get("payload")
        if not isinstance(payload, dict) or payload.get("contract") != PAYLOAD_CONTRACT:
            raise ValueError("world stimulus proposal payload is invalid")
        raw = dict(payload)
        raw.pop("contract")
        raw["proposal_type"] = PROPOSAL_TYPE
        result = _WorldStimulusAppraisalResult.model_validate(raw)
        raw_identity = manifest.payload.get("causal_opportunity")
        try:
            if isinstance(raw_identity, dict) and isinstance(raw_identity.get("source_refs"), list):
                raw_identity = {
                    **raw_identity,
                    "source_refs": tuple(raw_identity["source_refs"]),
                }
            opportunity_identity = CausalOpportunityIdentity.model_validate(raw_identity)
        except ValueError as exc:
            raise ValueError("world stimulus capability lacks a valid causal opportunity") from exc
        if (
            opportunity_identity.world_id != request.world_id
            or opportunity_identity.actor_ref != request.actor_ref
            or opportunity_identity.purpose != request.purpose
            or opportunity_identity.opportunity_ref != request.subject_ref
            or opportunity_identity.source_refs != tuple(manifest.source_refs)
            or request.subject_source_refs != tuple(manifest.source_refs)
        ):
            raise ValueError("world stimulus InnerTurn is not actor-bound to its opportunity")
        source_refs = tuple(manifest.source_refs)
        if request.trigger_ref not in source_refs or request.subject_source_refs != source_refs:
            raise ValueError("world stimulus InnerTurn is not bound to its source")
        source_events: list[WorldEvent] = []
        source_commits: list[object] = []
        for source_ref in source_refs:
            located = await self._lookup(source_ref)
            if located is None:
                raise ValueError("world stimulus source event is unavailable")
            source_events.append(located[0])
            source_commits.append(located[1])
        primary_index = source_refs.index(request.trigger_ref)
        source_event = source_events[primary_index]
        source_ref = request.trigger_ref
        pinned = await self._project_at(request.cursor)
        source_authorities = {
            item.event_id: item
            for item in pinned.committed_world_event_refs
            if item.event_id in source_refs
        }
        source_view = manifest.payload.get("source_event")
        source_views = manifest.payload.get("source_events")
        process_kind = manifest.payload.get("process_kind")
        expected_source_views = [
            {
                "event_id": source_event.event_id,
                "event_type": source_event.event_type,
                "logical_time": source_event.logical_time.isoformat(),
                "payload": json.loads(source_event.payload_json),
                "payload_hash": source_event.payload_hash,
            }
            for source_event in source_events
        ]
        if not isinstance(source_view, dict) or process_kind not in _PROCESS_PRIORITY:
            raise ValueError("world stimulus source material is not exact authority")
        if source_view != expected_source_views[primary_index]:
            raise ValueError("world stimulus source material is not exact authority")
        if source_views != expected_source_views:
            raise ValueError("world stimulus source set material is not exact authority")
        if any(
            event.event_type != _SOURCE_EVENT_TYPE[process_kind]
            or commit.world_revision > request.cursor.world_revision
            or commit.ledger_sequence > request.cursor.ledger_sequence
            or source_authorities.get(event.event_id) is None
            or source_authorities[event.event_id].event_type != event.event_type
            or source_authorities[event.event_id].payload_hash != event.payload_hash
            for event, commit in zip(source_events, source_commits, strict=True)
        ):
            raise ValueError("world stimulus source material is not exact authority")
        expected_perception_results = (
            {
                event.event_id: _perception_result_material(
                    source_event=event,
                    reader=self._perception_result_reader,
                )
                for event in source_events
            }
            if process_kind == "perception_result_deliberation"
            else {}
        )
        expected_perception_result = expected_perception_results.get(source_event.event_id)
        if (
            process_kind == "perception_result_deliberation"
            and manifest.payload.get("perception_results") != expected_perception_results
        ):
            raise ValueError("world stimulus perception material is not exact authority")
        if expected_perception_result is not None:
            receipt_ref = expected_perception_result["receipt_event_ref"]
            receipt = next(
                (
                    item
                    for item in pinned.committed_world_event_refs
                    if item.event_id == receipt_ref
                ),
                None,
            )
            if (
                receipt is None
                or receipt.event_type != "ExecutionReceiptRecorded"
                or receipt.payload_hash != expected_perception_result["receipt_event_payload_hash"]
            ):
                raise ValueError("world stimulus perception receipt is not pinned authority")
        if "silence_observation" in manifest.payload:
            from ..silence_observation import silence_observation
            expected_silence = silence_observation(
                pinned, anchor_event_ref=source_event.event_id, actor_ref=request.actor_ref
            )
            recorded_silence = manifest.payload["silence_observation"]
            if (
                process_kind != "silence_appraisal"
                or not isinstance(recorded_silence, dict)
                or {k: v for k, v in recorded_silence.items() if k != "instruction"}
                != {k: v for k, v in expected_silence.items() if k != "instruction"}
            ):
                raise ValueError("silence observation differs from its original World pin")
        pinned_affect_bounds = lower_bounds_from_projection(pinned)
        if manifest.payload.get("affect_target_lower_bounds") != pinned_affect_bounds.model_dump(
            mode="json"
        ):
            raise ValueError("world stimulus Affect capability is not cursor exact")
        active_affect_heads = manifest.payload.get("active_affect_heads")
        if active_affect_heads != _active_affect_capability(pinned):
            raise ValueError("world stimulus active Affect heads are not cursor exact")
        relationship_subject_refs = manifest.payload.get("relationship_subject_refs")
        known_relationship_subjects = tuple(
            sorted(
                {
                    subject_ref
                    for event in source_events
                    for subject_ref in relationship_transition_subject_refs(
                        projection=pinned,
                        source_event=event,
                    )
                }
            )
        )
        if not isinstance(relationship_subject_refs, list) or relationship_subject_refs not in (
            [],
            list(known_relationship_subjects),
        ):
            raise ValueError("world stimulus relationship capability is not cursor exact")
        active_aspirations = manifest.payload.get("active_aspirations")
        if active_aspirations != _active_aspiration_capability(
            pinned,
            actor_ref=request.actor_ref,
        ):
            raise ValueError("world stimulus aspiration capability is not cursor exact")
        expected_experience_capability = build_experience_transition_capability(
            projection=pinned,
            actor_ref=request.actor_ref,
            source_event=source_event,
        )
        raw_experience_capability = manifest.payload.get("experience_transitions")
        try:
            experience_capability = ExperienceTransitionCapability.model_validate_json(
                _canonical(raw_experience_capability)
            )
        except ValueError as exc:
            raise ValueError("world stimulus experience capability is invalid") from exc
        if experience_capability != expected_experience_capability:
            raise ValueError("world stimulus experience capability is not cursor exact")
        lineage = request.author_lineage
        if lineage is None:
            raise ValueError("world stimulus proposal lacks character author lineage")
        considered_at = manifest.payload.get("considered_at")
        if not isinstance(considered_at, str):
            raise ValueError("world stimulus capability lacks authoritative time")
        at = datetime.fromisoformat(considered_at)
        if result.expiry is not None and result.expiry <= at:
            raise ValueError("world stimulus appraisal expiry must be future")
        affect_transition = result.affect_transition
        if affect_transition is not None:
            heads_by_id = {
                item["episode_id"]: item
                for item in active_affect_heads
                if isinstance(item, dict) and isinstance(item.get("episode_id"), str)
            }
            if isinstance(affect_transition, InteriorAffectOpenTransition):
                for target in affect_transition.component_targets:
                    if target.target_intensity_bp < pinned_affect_bounds.minimum_for(
                        target.dimension
                    ):
                        raise ValueError("world stimulus Affect target is outside authority")
            else:
                head = heads_by_id.get(affect_transition.episode_id)
                if head is None:
                    raise ValueError("world stimulus Affect target head is outside authority")
                if isinstance(affect_transition, InteriorAffectUpdateTransition):
                    components = {
                        item["component_id"]: item
                        for item in head["components"]
                        if isinstance(item, dict) and isinstance(item.get("component_id"), str)
                    }
                    for target in affect_transition.component_targets:
                        offered = components.get(target.component_id)
                        if (
                            offered is None
                            or offered.get("dimension") != target.dimension
                            or target.target_intensity_bp
                            < offered.get("minimum_target_intensity_bp", 10_001)
                        ):
                            raise ValueError(
                                "world stimulus Affect component target is outside authority"
                            )
                elif isinstance(affect_transition, InteriorAffectSupersedeTransition):
                    for target in affect_transition.component_targets:
                        if target.target_intensity_bp < pinned_affect_bounds.minimum_for(
                            target.dimension
                        ):
                            raise ValueError(
                                "world stimulus Affect successor target is outside authority"
                            )
        if (
            result.relationship_signal is not None
            and result.relationship_signal.subject_ref not in relationship_subject_refs
        ):
            raise ValueError("world stimulus relationship subject is outside authority")
        if result.aspiration_transition is not None:
            transition = result.aspiration_transition
            active_by_id = {item["aspiration_id"]: item for item in active_aspirations}
            selected_sources = set(transition.source_refs)
            offered_sources = (
                set(source_refs)
                | {str(item["authority_source_ref"]) for item in active_aspirations}
                | {str(item["planted_event_ref"]) for item in active_aspirations}
            )
            if not set(source_refs).intersection(selected_sources) or not selected_sources.issubset(
                offered_sources
            ):
                raise ValueError("world stimulus aspiration evidence is outside authority")
            if transition.operation != "plant":
                selected = active_by_id.get(transition.aspiration_id)
                if (
                    selected is None
                    or selected["authority_source_ref"] not in selected_sources
                    or selected["planted_event_ref"] not in selected_sources
                ):
                    raise ValueError("world stimulus aspiration target is outside authority")
        if result.experience_transition is not None:
            validate_experience_transition_draft(
                result.experience_transition,
                capability=experience_capability,
            )
        if result.life_intent is not None:
            expected_life_capability = world_life_intent_capability(
                state=pinned,
                source_events=tuple(source_events),
                owner_actor_ref=request.actor_ref,
            )
            if (
                expected_life_capability is None
                or manifest.payload.get("world_life_intent") != expected_life_capability
                or result.life_intent.source_event_ref
                not in expected_life_capability["source_event_refs"]
            ):
                raise ValueError("world stimulus life intent is outside exact source authority")
        plan_response_contract = manifest.payload.get("plan_response_contract")
        if plan_response_contract not in {None, "role-plan-response.1"}:
            raise ValueError("Unsupported World Plan response contract")
        if result.plan_response is not None:
            from ..world_plan_management import capability, reader_for, validate_choice

            management_arguments = dict(
                state=pinned,
                actor_ref=request.actor_ref,
                source_refs=manifest.payload.get("world_life_intent", {}).get(
                    "source_event_refs", ()
                ),
                reader=reader_for(self._ledger, request.actor_ref, self._life_content_store),
            )
            expected_management = (
                await asyncio.to_thread(capability, **management_arguments)
                if self._ledger.blocks_event_loop
                else capability(**management_arguments)
            )
            if manifest.payload.get("world_plan_management") != expected_management:
                raise ValueError(
                    "world Plan management differs from its exact actor and accepted heads"
                )
            validate_choice(result.plan_response, expected_management)
        expected_response_capability = world_life_response_capability(
            state=pinned, source_events=tuple(source_events), owner_actor_ref=request.actor_ref
        )
        if manifest.payload.get("world_life_response") != expected_response_capability:
            raise ValueError(
                "world stimulus life response capability is not exact source authority"
            )
        validate_character_life_response_coverage(
            result.life_responses, expected_response_capability
        )
        identity = _digest(
            {
                "contract": PAYLOAD_CONTRACT,
                "inner_turn_id": request.inner_turn_id,
                "source_ref": source_ref,
                "payload": result.model_dump(mode="json"),
            }
        )
        evidence_refs = list(source_refs)
        if result.plan_response is not None:
            plan = next(p for p in pinned.plans if p.plan_id == result.plan_response.plan_id)
            evidence_refs.append(plan.authority_origin.accepted_event_ref)
        if result.aspiration_transition is not None:
            evidence_refs.extend(result.aspiration_transition.source_refs)
        if result.experience_transition is not None:
            evidence_refs.extend(result.experience_transition.source_refs)
        evidence_refs = list(dict.fromkeys(evidence_refs))
        committed_by_ref = {item.event_id: item for item in pinned.committed_world_event_refs}
        evidence: list[ProposalEvidenceRef] = []
        for ref in evidence_refs:
            authority = committed_by_ref.get(ref)
            if authority is None:
                raise ValueError("world stimulus aspiration evidence is not committed")
            evidence.append(
                ProposalEvidenceRef(
                    ref_id=ref,
                    evidence_kind=(
                        "settled_world_event"
                        if (
                            result.life_intent is not None
                            and ref == result.life_intent.source_event_ref
                        )
                        or any(item.source_event_ref == ref for item in result.life_responses or ())
                        else (
                            _EVIDENCE_KIND[process_kind]
                            if ref == source_ref
                            else "committed_world_event"
                        )
                    ),
                    source_world_revision=authority.world_revision,
                    immutable_hash="sha256:" + authority.payload_hash,
                )
            )
        changes: list[TypedChange] = []
        if result.plan_response is not None:
            if plan_response_contract == "role-plan-response.1":
                from ..world_plan_management import prepare_role_change, response_input, reader_for
                from ..chat_life_intent_contract import PlanResponseDraft

                bounds = response_input(
                    ledger=self._ledger,
                    projection=pinned,
                    actor_ref=request.actor_ref,
                    reader=reader_for(self._ledger, request.actor_ref, self._life_content_store),
                    source_refs=manifest.payload["world_plan_management"]["source_event_refs"],
                )
                choice = PlanResponseDraft.model_validate_json(
                    json.dumps(
                        {
                            k: v
                            for k, v in result.plan_response.model_dump(mode="json").items()
                            if k in PlanResponseDraft.model_fields
                        }
                    )
                )
                changes.append(
                    prepare_role_change(
                        bounds=bounds,
                        choice=choice,
                        source_ref=result.plan_response.source_event_ref,
                        purpose="world_stimulus_appraisal",
                    )
                )
            else:
                from ..world_life_intent_contract import WorldPlanResponsePayload
                from ..world_plan_management import POLICY

                head, _ = await self._lookup(plan.authority_origin.accepted_event_ref)
                changes.append(
                    TypedChange(
                        change_id="change:world-plan-response:" + identity,
                        kind="world_plan_response",
                        target_id=plan.plan_id,
                        transition=result.plan_response.operation,
                        expected_entity_revision=plan.entity_revision,
                        evidence_refs=(result.plan_response.source_event_ref, head.event_id),
                        policy_refs=(POLICY,),
                        payload=CanonicalTypedPayload.from_value(
                            payload_schema="world_plan_response.v1",
                            value=WorldPlanResponsePayload(
                                **result.plan_response.model_dump(mode="json"),
                                actor_ref=request.actor_ref,
                                expected_plan_json=plan.model_dump_json(),
                                head_event_json=head.model_dump_json(),
                            ).model_dump(mode="json"),
                        ),
                    )
                )
        if result.decision == "activate":
            appraisal_change_id = f"change:character-interior-world-stimulus:appraisal:{identity}"
            appraisal_id = f"appraisal:character-interior-world-stimulus:{identity}"
            changes.append(
                TypedChange(
                    change_id=appraisal_change_id,
                    kind="appraisal_transition",
                    target_id=appraisal_id,
                    transition="activate",
                    expected_entity_revision=0,
                    evidence_refs=source_refs,
                    payload=CanonicalTypedPayload.from_value(
                        payload_schema="appraisal_transition.v1",
                        value={
                            "appraisal_id": appraisal_id,
                            "meaning_candidates": [
                                item.model_dump(mode="json")
                                for item in result.meaning_candidates or ()
                            ],
                            "attribution": result.attribution,
                            "severity": result.severity,
                            "confidence": result.confidence,
                            "expiry": (
                                result.expiry.isoformat() if result.expiry is not None else None
                            ),
                        },
                    ),
                )
            )
            if result.affect_transition is not None:
                affect_transition = result.affect_transition
                affect_change_id = f"change:character-interior-world-stimulus:affect:{identity}"
                if isinstance(affect_transition, InteriorAffectOpenTransition):
                    affect_episode_id = "affect:character-interior-world-stimulus:" + identity
                    expected_affect_revision = 0
                else:
                    affect_episode_id = affect_transition.episode_id
                    selected_head = next(
                        item
                        for item in active_affect_heads
                        if item["episode_id"] == affect_episode_id
                    )
                    expected_affect_revision = int(selected_head["entity_revision"])
                affect_payload: dict[str, object] = {
                    "episode_id": affect_episode_id,
                    "appraisal_change_refs": [appraisal_change_id],
                }
                if isinstance(affect_transition, InteriorAffectResolveTransition):
                    affect_payload["resolution_summary"] = affect_transition.resolution_summary
                elif (
                    isinstance(affect_transition, InteriorAffectUpdateTransition)
                    and process_kind in {"npc_world_appraisal", "plan_disruption_appraisal"}
                    and not any(str(ref).startswith("user:") for ref in relationship_subject_refs)
                ):
                    offered_by_id = {
                        item["component_id"]: item
                        for item in selected_head.get("components", ())
                        if isinstance(item, dict) and isinstance(item.get("component_id"), str)
                    }
                    kept_targets = [
                        item
                        for item in affect_transition.component_targets
                        if not (
                            item.dimension in {"resentment", "hurt", "loneliness"}
                            and item.target_intensity_bp
                            < int(
                                offered_by_id.get(item.component_id, {}).get(
                                    "current_intensity_bp", 0
                                )
                            )
                        )
                    ]
                    if kept_targets:
                        affect_payload["component_targets"] = [
                            item.model_dump(mode="json") for item in kept_targets
                        ]
                    else:
                        affect_payload["component_targets"] = [
                            {
                                **item.model_dump(mode="json"),
                                "target_intensity_bp": max(
                                    item.target_intensity_bp,
                                    int(
                                        offered_by_id.get(item.component_id, {}).get(
                                            "current_intensity_bp", 0
                                        )
                                    ),
                                ),
                            }
                            for item in affect_transition.component_targets
                        ]
                else:
                    affect_payload["component_targets"] = [
                        item.model_dump(mode="json") for item in affect_transition.component_targets
                    ]
                if isinstance(
                    affect_transition,
                    (InteriorAffectOpenTransition, InteriorAffectSupersedeTransition),
                ):
                    peak_intensity_bp = max(
                        (item.target_intensity_bp for item in affect_transition.component_targets),
                        default=0,
                    )
                    decay_object_ref = select_decay_object_ref(peak_intensity_bp)
                    affect_payload.update(
                        {
                            "decay_config": {
                                "object_ref": decay_object_ref,
                                "schema_version": STANDARD_DECAY_SCHEMA_VERSION,
                                "payload_hash": "sha256:" + _digest(decay_object_ref),
                            },
                            "residue_config": {
                                "object_ref": STANDARD_RESIDUE_OBJECT_REF,
                                "schema_version": STANDARD_RESIDUE_SCHEMA_VERSION,
                                "payload_hash": "sha256:" + _digest(STANDARD_RESIDUE_OBJECT_REF),
                            },
                        }
                    )
                changes.append(
                    TypedChange(
                        change_id=affect_change_id,
                        kind="affect_transition",
                        target_id=affect_episode_id,
                        transition=affect_transition.operation,
                        expected_entity_revision=expected_affect_revision,
                        evidence_refs=source_refs,
                        payload=CanonicalTypedPayload.from_value(
                            payload_schema="affect_transition.v1",
                            value=affect_payload,
                        ),
                    )
                )
            if result.relationship_signal is not None:
                signal = result.relationship_signal
                changes.append(
                    TypedChange(
                        change_id=(
                            "change:character-interior-world-stimulus:relationship:" + identity
                        ),
                        kind="relationship_signal",
                        target_id=(
                            "relationship-signal:character-interior-world-stimulus:" + identity
                        ),
                        transition="suggest",
                        expected_entity_revision=0,
                        evidence_refs=source_refs,
                        payload=CanonicalTypedPayload.from_value(
                            payload_schema="relationship_signal.v1",
                            value=signal.model_dump(mode="json"),
                        ),
                    )
                )
        if result.aspiration_transition is not None:
            aspiration = result.aspiration_transition
            existing = {
                item.aspiration_id: item
                for item in pinned.aspirations
                if item.owner_actor_ref == request.actor_ref and item.status == "active"
            }
            current = (
                existing.get(aspiration.aspiration_id)
                if aspiration.aspiration_id is not None
                else None
            )
            target_id = (
                current.aspiration_id
                if current is not None
                else f"aspiration:character-interior:{identity}"
            )
            changes.append(
                TypedChange(
                    change_id=("change:character-interior-world-stimulus:aspiration:" + identity),
                    kind="aspiration_transition",
                    target_id=target_id,
                    transition=aspiration.operation,
                    expected_entity_revision=(
                        current.entity_revision if current is not None else 0
                    ),
                    evidence_refs=tuple(aspiration.source_refs),
                    policy_refs=(ASPIRATION_POLICY_REF,),
                    payload=CanonicalTypedPayload.from_value(
                        payload_schema="aspiration_transition.v1",
                        value=aspiration.model_dump(mode="json"),
                    ),
                )
            )
        if result.experience_transition is not None:
            changes.append(
                materialize_experience_transition_change(
                    result.experience_transition,
                    capability=experience_capability,
                    projection=pinned,
                    identity=identity,
                )
            )
        if result.life_intent is not None:
            intent = result.life_intent
            changes.append(
                TypedChange(
                    change_id="change:character-interior-world-stimulus:life-intent:" + identity,
                    kind="world_life_intent",
                    target_id=world_life_plan_id(
                        world_id=request.world_id,
                        actor_ref=request.actor_ref,
                        source_event_ref=intent.source_event_ref,
                    ),
                    transition="plan",
                    expected_entity_revision=0,
                    evidence_refs=(intent.source_event_ref,),
                    policy_refs=("policy:world-life-intent.1",),
                    payload=CanonicalTypedPayload.from_value(
                        payload_schema="world_life_intent.v1",
                        value={**intent.model_dump(mode="json"), "actor_ref": request.actor_ref},
                    ),
                )
            )
        for response in result.life_responses or ():
            response_identity = character_life_response_id(
                world_id=request.world_id,
                actor_ref=request.actor_ref,
                source_event_ref=response.source_event_ref,
            )
            changes.append(
                TypedChange(
                    change_id="change:character-interior-world-stimulus:life-response:"
                    + _digest([identity, response.source_event_ref]),
                    kind="world_life_response",
                    target_id=response_identity,
                    transition="record",
                    expected_entity_revision=0,
                    evidence_refs=(response.source_event_ref,),
                    policy_refs=(CHARACTER_LIFE_RESPONSE_POLICY_REF,),
                    payload=CanonicalTypedPayload.from_value(
                        payload_schema="world_life_response.v1",
                        value={**response.model_dump(mode="json"), "actor_ref": request.actor_ref},
                    ),
                )
            )
        decision_type = (
            InteriorDecisionProposal if result.reflection_depth is not None else DecisionProposal
        )
        decision = decision_type(
            **(
                {"interior_reflection_depth": result.reflection_depth}
                if result.reflection_depth is not None
                else {}
            ),
            **(
                {
                    "schema_registry_version": "world-v2-proposals.9"
                    if plan_response_contract == "role-plan-response.1"
                    else "world-v2-proposals.8"
                }
                if result.plan_response is not None
                else {"schema_registry_version": CHARACTER_LIFE_RESPONSE_REGISTRY_VERSION}
                if expected_response_capability is not None
                else {"schema_registry_version": WORLD_LIFE_INTENT_REGISTRY_VERSION}
                if result.life_intent is not None
                else {}
            ),
            proposal_id=f"proposal:character-interior-world-stimulus:{identity}",
            trigger_ref=source_ref,
            evaluated_world_revision=request.cursor.world_revision,
            evidence_refs=tuple(evidence) if changes else (),
            proposed_changes=tuple(changes),
            action_intents=(),
            confidence=result.confidence,
            brief_rationale=result.brief_rationale,
            affect_decision=("propose" if result.affect_transition is not None else "no_change"),
            behavior_tendency=result.behavior_tendency,
            stance=result.stance,
            display_strategy=result.display_strategy,
            timing_choice="silent",
        )
        return _PreparedWorldStimulusAudit(
            request=request,
            source_event=source_event,
            decision=decision,
            lineage=lineage,
            opportunity_identity=opportunity_identity,
            plan_response=result.plan_response is not None,
        )

    async def submit(
        self,
        request: _AuthorityRequest,
        prepared: tuple[object, ...],
    ) -> tuple[str, ...]:
        if (
            len(prepared) != 1
            or not isinstance(prepared[0], _PreparedWorldStimulusAudit)
            or prepared[0].request != request
        ):
            raise ValueError("world stimulus authority needs one prepared result")
        item = prepared[0]
        decision = item.decision
        lineage = item.lineage
        model_result_ref = "model-result:" + _digest(
            {
                "model_call_id": lineage.model_call_id,
                "response_hash": lineage.response_hash.removeprefix("sha256:"),
            }
        )
        model_event_id = f"event:character-interior-world-stimulus:model:{model_result_ref}"
        proposal_event_id = (
            "event:character-interior-world-stimulus:proposal:" + decision.proposal_id
        )
        existing_model = await self._lookup(model_event_id)
        existing_proposal = await self._lookup(proposal_event_id)
        if existing_model is not None or existing_proposal is not None:
            if existing_model is None or existing_proposal is None:
                raise ValueError("world stimulus author audit is only partly durable")
            if not item.plan_response:
                return (decision.proposal_id,)
        audit = RecordedModelResultAudit(
            model_call_id=lineage.model_call_id,
            parent_model_call_id=lineage.parent_model_call_id,
            model_result_ref=model_result_ref,
            attempt_id=request.inner_turn_id,
            route=RecordedModelRoute(
                tier="flash",
                reason_code="character_interior_world_stimulus",
                router_version=PAYLOAD_CONTRACT,
            ),
            model_id=lineage.model_id,
            model_version=lineage.model_version,
            attempted_model_id=lineage.model_id,
            attempted_model_version=lineage.model_version,
            request_hash=lineage.request_hash.removeprefix("sha256:"),
            response_hash=lineage.response_hash.removeprefix("sha256:"),
            character_interior_lineage=RecordedCharacterInteriorTurnLineage(
                inner_turn_id=request.inner_turn_id,
                purpose=request.purpose,
                opportunity_ref=request.subject_ref,
                **causal_opportunity_lineage_fields(
                    item.opportunity_identity,
                    subject_ref=request.subject_ref,
                ),
                snapshot_id=request.snapshot_id,
                snapshot_hash=request.snapshot_hash,
                capability_ref=(
                    request.capability_manifest.capability_ref
                    if request.capability_manifest is not None
                    else "character-interior-capability:absent"
                ),
                author_model_id=lineage.model_id,
                author_model_version=lineage.model_version,
                author_model_call_id=lineage.model_call_id,
                author_request_hash=lineage.request_hash,
                author_response_hash=lineage.response_hash,
                author_attempt_ordinal=lineage.attempt_ordinal,
                author_parent_model_call_id=lineage.parent_model_call_id,
                private_self_lineage_hash=request.private_self_lineage_hash,
                decision_hash=request.decision_hash,
            ),
            status="proposal_validated",
        )
        audit_json = model_audit_json(audit)
        deliberation_result_id = "deliberation:" + sha256(
            canonical_json(
                {
                    "capsule_id": request.snapshot_hash,
                    "proposal_hash": decision.proposal_hash,
                    "attempt_audits": [json.loads(audit_json)],
                }
            )
        )
        model_payload = ModelResultRecordedPayload(
            audit_contract="model-result-audit.7",
            model_result_ref=model_result_ref,
            deliberation_result_id=deliberation_result_id,
            proposal_hash=decision.proposal_hash,
            model_call_id=lineage.model_call_id,
            parent_model_call_id=lineage.parent_model_call_id,
            attempt_id=request.inner_turn_id,
            capsule_id=request.snapshot_hash,
            trigger_ref=item.source_event.event_id,
            evaluated_world_revision=request.cursor.world_revision,
            attempt_index=0,
            attempt_count=1,
            audit_json=audit_json,
            audit_hash=sha256(audit_json),
        )
        proposal_json = canonical_json(decision.model_dump(mode="json"))
        proposal_payload = ProposalRecordedV2Payload(
            proposal_id=decision.proposal_id,
            proposal_kind="decision",
            model_result_ref=model_result_ref,
            deliberation_result_id=deliberation_result_id,
            model_call_id=lineage.model_call_id,
            attempt_id=request.inner_turn_id,
            capsule_id=request.snapshot_hash,
            trigger_ref=item.source_event.event_id,
            evaluated_world_revision=request.cursor.world_revision,
            proposal_json=proposal_json,
            proposal_hash=decision.proposal_hash,
        )
        events = (
            self._event(
                event_id=model_event_id,
                event_type="ModelResultRecorded",
                source_event=item.source_event,
                payload=model_payload.model_dump(mode="json"),
            ),
            self._event(
                event_id=proposal_event_id,
                event_type="ProposalRecorded",
                source_event=item.source_event,
                payload=proposal_payload.model_dump(mode="json"),
            ),
        )
        if item.plan_response:
            from ..world_plan_management import commit_response
            arguments = dict(ledger=self._ledger,decision=decision,
                             audit_events=events,cursor=request.cursor)
            if self._ledger.blocks_event_loop:
                await asyncio.to_thread(commit_response, **arguments)
            else:
                commit_response(**arguments)
            return (decision.proposal_id,)
        await self._commit_at_cursor(
            events,
            cursor=request.cursor,
            commit_id="commit:character-interior-world-stimulus:audit:"
            + _digest([model_result_ref, decision.proposal_id]),
        )
        return (decision.proposal_id,)

    def _event(
        self,
        *,
        event_id: str,
        event_type: str,
        source_event: WorldEvent,
        payload: dict[str, object],
    ) -> WorldEvent:
        identity = domain_idempotency_key(
            event_type=event_type,
            world_id=self._ledger.world_id,
            payload=payload,
        )
        return WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=event_id,
            world_id=self._ledger.world_id,
            event_type=event_type,
            logical_time=source_event.logical_time,
            created_at=source_event.created_at,
            actor=self._owner_id,
            source=self._source,
            trace_id=source_event.trace_id,
            causation_id=source_event.event_id,
            correlation_id=source_event.correlation_id,
            idempotency_key=identity
            or "world-v2:character-interior-world-stimulus:" + _digest([event_type, payload]),
            payload=payload,
        )

    async def _lookup(self, event_id: str):
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(self._ledger.lookup_event_commit, event_id)
        return self._ledger.lookup_event_commit(event_id)

    async def _project_at(self, cursor: ProjectionCursor):
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(self._ledger.project_at, cursor)
        return self._ledger.project_at(cursor)

    async def _commit_at_cursor(self, events, *, cursor, commit_id):
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(
                self._ledger.commit_at_cursor,
                events,
                expected_cursor=cursor,
                commit_id=commit_id,
            )
        return self._ledger.commit_at_cursor(
            events,
            expected_cursor=cursor,
            commit_id=commit_id,
        )


class CharacterInteriorWorldStimulusRuntime:
    """Drain every committed protagonist stimulus through one Interior purpose."""

    def __init__(
        self,
        *,
        ledger: object,
        character_interior: CharacterInterior,
        emotion_worker: ImmediateEmotionProposalWorker,
        owner_id: str,
        companion_actor_ref: str,
        perception_result_reader: PerceptionResultReader | None = None,
        relationship_settlement: _WorldStimulusRelationshipSettlement | None = None,
        experience_settlement: ExperienceTransitionSettlement | None = None,
        life_content_store=None,
        lease_seconds: int = 120,
        merge_window_seconds: int = _DEFAULT_OPPORTUNITY_MERGE_WINDOW_SECONDS,
        expiry_seconds: int = _DEFAULT_OPPORTUNITY_EXPIRY_SECONDS,
        source: str = "world-v2:character-interior-world-stimulus-runtime",
    ) -> None:
        if (
            not owner_id
            or not companion_actor_ref
            or lease_seconds <= 0
            or merge_window_seconds < 0
            or expiry_seconds <= 0
        ):
            raise ValueError("world stimulus runtime composition is incomplete")
        if emotion_worker.ledger is not ledger:
            raise ValueError("world stimulus emotion worker must own the exact ledger")
        if relationship_settlement is not None and relationship_settlement.ledger is not ledger:
            raise ValueError("world stimulus relationship worker must own the exact ledger")
        if experience_settlement is not None and experience_settlement.ledger is not ledger:
            raise ValueError("world stimulus experience worker must own the exact ledger")
        self._ledger = ledger
        self._interior = character_interior
        self._emotion_worker = emotion_worker
        self._owner_id = owner_id
        self._companion_actor_ref = companion_actor_ref
        self._life_content_store = life_content_store
        self._world_life_response = CharacterLifeResponseRuntime(
            ledger=ledger, owner_actor_ref=companion_actor_ref,
        )
        self._world_life_experience = (
            CharacterLifeExperienceRuntime(
                ledger=ledger, content_store=life_content_store,
                owner_actor_ref=companion_actor_ref,
            ) if life_content_store is not None else None
        )
        self._world_life_intent = WorldLifeIntentRuntime(
            ledger=ledger, owner_actor_ref=companion_actor_ref
        )
        self._perception_result_reader = perception_result_reader
        self._relationship_settlement = relationship_settlement
        # Answering "is this audit still pending" re-projects the ledger at the
        # proposal's own cursor, which is a full replay. The crash-recovery scan
        # asks the same questions about the same audits on every scheduler pass
        # while nothing commits in between, so the answers cannot change.
        self._settlement_pending_memo: dict[tuple, bool] = {}
        self._work_index_lock = RLock()
        self._work_index = None
        self._work_index_generation = None
        self._work_index_projection = None
        self._work_index_sequence = 0
        self._work_model_count = self._work_proposal_count = self._work_acceptance_count = 0
        self._experience_settlement = experience_settlement or ExperienceTransitionSettlement(
            ledger=ledger,
            owner_id=owner_id,
            companion_actor_ref=companion_actor_ref,
        )
        self._lease_seconds = lease_seconds
        self._policy = CausalOpportunityPolicy(
            merge_window_seconds=merge_window_seconds,
            expiry_seconds=expiry_seconds,
        )
        self._opportunity_runtime = CausalOpportunityRuntime(
            world_id=ledger.world_id,
            actor_ref=companion_actor_ref,
            purpose=PURPOSE,
            contract_version=CAUSAL_OPPORTUNITY_CONTRACT_VERSION,
        )
        # Retain these names as read-only diagnostic compatibility for old
        # fixtures; routing uses the immutable policy below.
        self._merge_window_seconds = self._policy.merge_window_seconds
        self._expiry_seconds = self._policy.expiry_seconds
        self._source = source
        # Technical scheduling state only.  A malformed/provider-failed
        # trigger must not monopolize the host's bounded background budget;
        # the immutable trigger remains open/claimed and is retried after this
        # short wall-clock defer. This also covers exceptions before an audit
        # can be written. Recorded model failures additionally use the durable
        # journal-derived schedule below, which survives a restart.
        self._technical_failure_deferred_until: dict[str, float] = {}
        self._audited_opportunity_identities: OrderedDict[
            tuple[str, str, str], CausalOpportunityIdentity | None
        ] = OrderedDict()
        self._technical_retry_schedule = WorldStimulusRetrySchedule(
            ledger=ledger,
            identity_for_audit=self._retry_opportunity_identity,
        )

    def _route_groups(
        self,
        located_sources: tuple[_WorldStimulusLocatedSource, ...],
    ) -> tuple[tuple[_WorldStimulusLocatedSource, ...], ...]:
        by_process_ref = {
            item.process.trigger_id: item
            for item in located_sources
        }
        return tuple(
            tuple(by_process_ref[item.process_ref] for item in group)
            for group in self._opportunity_runtime.group_sources(
                tuple(item.route_source for item in located_sources)
            )
        )

    async def advance_due_once(self) -> CharacterInteriorRunResult:
        """Route one due opportunity for the background producer/consumer seam."""

        return await self._run_one()

    async def drain_one(self) -> CharacterInteriorRunResult:
        """Compatibility entry point for replay/tests; production uses ``advance_due_once``."""

        return await self.advance_due_once()

    async def advance_once(
        self,
        wake_event_ref: str,
        *,
        actor_ref: str | None = None,
    ) -> CharacterInteriorRunResult:
        """Advance only the opportunity opened by one accepted source event.

        This is a source-bound scheduler seam, not a second semantic author:
        it selects an already-open durable trigger and then crosses the same
        existing Interior/model/authority path as :meth:`drain_one`.  An
        unrelated source is an ordinary idle result and cannot claim a sibling
        trigger.
        """

        if not isinstance(wake_event_ref, str) or not wake_event_ref:
            raise ValueError("causal opportunity wake event ref is required")
        if actor_ref is not None and actor_ref != self._companion_actor_ref:
            raise ValueError("causal opportunity actor does not match this consumer")
        return await self._run_one(wake_event_ref=wake_event_ref)

    def health_snapshot(self, world_id: str) -> CausalOpportunityHealth:
        """Expose the source→opportunity projection without model material."""

        if world_id != self._ledger.world_id:
            raise ValueError("causal opportunity health world does not match the ledger")
        projection = self._ledger.project()
        processes = tuple(
            sorted(
                (
                    item
                    for item in projection.trigger_processes
                    if item.process_kind in _PROCESS_PRIORITY
                    and item.source_evidence_ref is not None
                ),
                key=self._health_process_sort_key,
            )
        )
        identity_by_trigger = self._health_opportunity_identities(
            projection=projection,
            processes=processes,
        )
        last = processes[-1] if processes else None
        last_identity = identity_by_trigger.get(last.trigger_id) if last is not None else None
        durable_deferred = self._durable_deferred_triggers(projection, identity_by_trigger)
        deferred = sum(
            1
            for item in processes
            if item.trigger_id in self._technical_failure_deferred_until
            or item.trigger_id in durable_deferred
        )
        outcomes = tuple(item.runtime_outcome_ref or "" for item in processes)
        return CausalOpportunityHealth(
            world_id=world_id,
            actor_ref=self._companion_actor_ref,
            purpose=PURPOSE,
            open_count=sum(item.state == "open" for item in processes),
            claimed_count=sum(item.state == "claimed" for item in processes),
            terminal_count=sum(item.state == "terminal" for item in processes),
            deferred_count=deferred,
            opportunity_count=len(
                {item.opportunity_ref for item in identity_by_trigger.values()}
            ),
            last_source_ref=(last.source_evidence_ref if last is not None else None),
            last_opportunity_ref=(last_identity.opportunity_ref if last_identity else None),
            no_change_count=sum(
                item.endswith(":no-change") or ":no-change:expired:" in item
                for item in outcomes
            ),
            ignored_count=sum(":ignored" in item for item in outcomes),
            expired_count=sum(":expired:" in item for item in outcomes),
            accepted_count=sum(
                process.state == "terminal"
                and (outcome.endswith(":accepted") or ":accepted:" in outcome)
                for process, outcome in zip(processes, outcomes, strict=True)
            ),
            technical_failure_count=sum(
                self._process_has_technical_failure(projection, process)
                for process in processes
            ),
        )

    def _health_opportunity_identities(
        self,
        *,
        projection: object,
        processes: tuple[TriggerProcess, ...],
    ) -> dict[str, CausalOpportunityIdentity]:
        """Project merged open work and durable lineage as one health view."""

        identities: dict[str, CausalOpportunityIdentity] = {}
        unresolved: list[_WorldStimulusLocatedSource] = []
        terminal_groups: dict[tuple[str, str], list[_WorldStimulusLocatedSource]] = {}
        for process in sorted(processes, key=self._health_process_sort_key):
            durable = self._durable_opportunity_identity(
                projection,
                process.source_evidence_ref,
                process=process,
            )
            if durable is not None:
                identities[process.trigger_id] = durable
                continue
            if process.state == "terminal":
                policy = self._policy_for_process(process)
                located = self._health_source_event(process.source_evidence_ref)
                if located is not None and process.runtime_outcome_ref:
                    terminal_groups.setdefault(
                        (process.runtime_outcome_ref, policy.policy_ref), []
                    ).append(
                        _WorldStimulusLocatedSource(
                            process=process,
                            source_event=located,
                            policy=policy,
                        )
                    )
                else:
                    identities[process.trigger_id] = self._opportunity_identity(
                        process=process,
                        source_refs=(process.source_evidence_ref,),
                        policy=policy,
                    )
                continue
            located = self._health_source_event(process.source_evidence_ref)
            if located is None:
                identities[process.trigger_id] = self._opportunity_identity(
                    process=process,
                    source_refs=(process.source_evidence_ref,),
                    policy=self._policy_for_process(process),
                )
                continue
            unresolved.append(
                _WorldStimulusLocatedSource(
                    process=process,
                    source_event=located,
                    policy=self._policy_for_process(process),
                )
            )
        for group in terminal_groups.values():
            anchor = group[0].process
            identity = self._opportunity_identity(
                process=anchor,
                source_refs=tuple(item.source_event.event_id for item in group),
                policy=group[0].policy,
            )
            for item in group:
                identities[item.process.trigger_id] = identity
        unresolved_by_policy: dict[str, list[_WorldStimulusLocatedSource]] = {}
        for item in unresolved:
            unresolved_by_policy.setdefault(item.policy.policy_ref, []).append(item)
        for policy_ref in sorted(unresolved_by_policy):
            policy_sources = tuple(unresolved_by_policy[policy_ref])
            for group in self._route_groups(tuple(policy_sources)):
                anchor = group[0].process
                identity = self._opportunity_identity(
                    process=anchor,
                    source_refs=tuple(item.source_event.event_id for item in group),
                    policy=group[0].policy,
                )
                for item in group:
                    identities[item.process.trigger_id] = identity
        return identities

    def _durable_opportunity_identity(
        self,
        projection: object,
        source_ref: str | None,
        *,
        model_audits=None,
        process: TriggerProcess | None = None,
    ) -> CausalOpportunityIdentity | None:
        if source_ref is None:
            return None
        revisit_epoch: str | None = None
        if process is not None:
            candidate_epoch = self._opportunity_identity(
                process=process,
                source_refs=(source_ref,),
            ).epoch
            if candidate_epoch == process.trigger_id:
                revisit_epoch = process.trigger_id
        identities: dict[str, CausalOpportunityIdentity] = {}
        for model_audit in reversed(
            self._indexed_models(projection, source_ref) if model_audits is None else model_audits
        ):
            identity = self._audited_opportunity_identity(model_audit)
            if identity is None or source_ref not in identity.source_refs:
                continue
            if revisit_epoch is not None:
                if identity.epoch != revisit_epoch:
                    continue
            elif identity.epoch.startswith("trigger:"):
                continue
            identities[identity.opportunity_ref] = identity
        if len(identities) != 1:
            return None
        return next(iter(identities.values()))

    def _audited_opportunity_identity(self, model_audit) -> CausalOpportunityIdentity | None:
        # Cache only immutable audit interpretation, never a semantic verdict.
        # Current projection membership is still checked by each caller; a
        # rewind cannot see an identity merely because a later audit was cached.
        key = (getattr(model_audit, "event_ref", ""), getattr(model_audit, "audit_hash", ""),
               model_audit.audit_json)
        if key in self._audited_opportunity_identities:
            self._audited_opportunity_identities.move_to_end(key)
            return self._audited_opportunity_identities[key]
        identity = None
        try:
            recorded = RecordedModelResultAudit.model_validate_json(model_audit.audit_json)
            lineage = recorded.character_interior_lineage
            if (lineage is not None and lineage.purpose == PURPOSE
                    and lineage.causal_actor_ref == self._companion_actor_ref):
                policy = (CausalOpportunityPolicy.from_ref(lineage.causal_policy_ref)
                          if lineage.causal_policy_ref is not None
                          else DEFAULT_CAUSAL_OPPORTUNITY_POLICY)
                candidate = CausalOpportunityRuntime(
                    world_id=lineage.causal_world_id, actor_ref=lineage.causal_actor_ref,
                    purpose=lineage.purpose, contract_version=lineage.causal_contract_version,
                ).identity_for_refs(lineage.causal_source_refs, epoch=lineage.causal_epoch,
                                    policy=policy)
                if (candidate.opportunity_ref == lineage.opportunity_ref
                        and (lineage.causal_policy_version is None
                             or candidate.policy_version == lineage.causal_policy_version)):
                    identity = candidate
        except (TypeError, ValueError):
            pass  # Preserve the existing invalid/legacy audit exclusion.
        self._audited_opportunity_identities[key] = identity
        while len(self._audited_opportunity_identities) > 1024:
            self._audited_opportunity_identities.popitem(last=False)
        return identity

    def _retry_opportunity_identity(
        self,
        model_audit,
    ) -> CausalOpportunityIdentity | None:
        """Read the exact failure-time grouping, without replaying history."""

        successful_identity = self._audited_opportunity_identity(model_audit)
        if successful_identity is not None:
            return successful_identity
        try:
            recorded = RecordedModelResultAudit.model_validate_json(model_audit.audit_json)
            source = recorded.causal_opportunity_identity
            if (
                source is None
                or source.world_id != self._ledger.world_id
                or source.actor_ref != self._companion_actor_ref
                or source.purpose != PURPOSE
            ):
                return None
            policy = CausalOpportunityPolicy.from_ref(source.policy_ref)
            candidate = CausalOpportunityRuntime(
                world_id=source.world_id,
                actor_ref=source.actor_ref,
                purpose=source.purpose,
                contract_version=source.contract_version,
            ).identity_for_refs(source.source_refs, epoch=source.epoch, policy=policy)
            if candidate.model_dump(mode="json") != source.model_dump(mode="json"):
                return None
            return candidate
        except (TypeError, ValueError):
            return None

    def _health_source_event(self, source_ref: str | None) -> WorldEvent | None:
        if source_ref is None:
            return None
        located = self._ledger.lookup_event_commit(source_ref)
        return located[0] if located is not None else None

    def _health_process_sort_key(
        self,
        process: TriggerProcess,
    ) -> tuple[datetime, str, str]:
        source_event = self._health_source_event(process.source_evidence_ref)
        return (
            source_event.logical_time if source_event is not None else datetime.min.replace(tzinfo=UTC),
            source_event.event_id if source_event is not None else "",
            process.trigger_id,
        )

    def _policy_for_process(self, process: TriggerProcess) -> CausalOpportunityPolicy:
        lease = process.claim_lease
        if lease is None:
            return self._policy
        try:
            persisted = causal_opportunity_policy_from_attempt_id(lease.attempt_id)
        except ValueError as exc:
            raise ValueError("causal opportunity claim has an invalid durable policy") from exc
        return persisted or self._policy

    @staticmethod
    def _process_has_technical_failure(projection: object, process: TriggerProcess) -> bool:
        attempt_ids = set(process.attempt_ids)
        for item in projection.model_result_audits:
            if item.trigger_ref != process.source_evidence_ref or item.attempt_id not in attempt_ids:
                continue
            try:
                audit = RecordedModelResultAudit.model_validate_json(item.audit_json)
            except ValueError:
                continue
            if audit.failure_code is not None:
                return True
        return False

    async def _run_one(
        self,
        *,
        wake_event_ref: str | None = None,
    ) -> CharacterInteriorRunResult:
        trigger_ids: tuple[str, ...] = ()
        try:
            result = await self._drain_one_impl(wake_event_ref=wake_event_ref)
            trigger_ids = _CURRENT_TRIGGER_IDS.get()
        except Exception:
            trigger_ids = _CURRENT_TRIGGER_IDS.get()
            trigger_id = _CURRENT_TRIGGER_ID.get()
            if not trigger_ids and trigger_id:
                trigger_ids = (trigger_id,)
            if trigger_ids:
                # A crash before the runtime can return its typed technical
                # result must receive the same scheduler isolation, including
                # a terminal source whose authored aftermath is still pending.
                # The defer is process-local and non-durable: it lets another
                # recovery proceed now while a restarted runtime can resume
                # this immutable aftermath from its audit.
                self._defer_technical_failures(trigger_ids)
            raise
        finally:
            _CURRENT_TRIGGER_ID.set(None)
            _CURRENT_TRIGGER_IDS.set(())
        if result.work_status == "technical_failure" and result.trigger_id:
            self._defer_technical_failures(trigger_ids or (result.trigger_id,))
        elif result.trigger_id:
            for trigger_id in trigger_ids or (result.trigger_id,):
                self._technical_failure_deferred_until.pop(trigger_id, None)
        return await self._attach_opportunity_lineage(result)

    def _defer_technical_failure(self, trigger_id: str) -> None:
        self._defer_technical_failures((trigger_id,))

    def _defer_technical_failures(self, trigger_ids: tuple[str, ...]) -> None:
        deferred_until = time.monotonic() + _TECHNICAL_FAILURE_DEFER_SECONDS
        for trigger_id in trigger_ids:
            if not trigger_id:
                continue
            self._technical_failure_deferred_until[trigger_id] = deferred_until

    async def _drain_one_impl(
        self,
        *,
        wake_event_ref: str | None = None,
    ) -> CharacterInteriorRunResult:
        projection = await self._project()
        process = (
            await asyncio.to_thread(self._next_process, projection, wake_event_ref=wake_event_ref)
            if self._ledger.blocks_event_loop
            else self._next_process(projection, wake_event_ref=wake_event_ref)
        )
        if process is None:
            return CharacterInteriorRunResult(trigger_id="", status="idle")
        _CURRENT_TRIGGER_ID.set(process.trigger_id)
        batch = await self._opportunity_batch(process=process, projection=projection)
        identity = batch.identity
        source_events_by_trigger = {
            candidate.trigger_id: source_event
            for candidate, source_event in zip(
                batch.processes,
                batch.source_events,
                strict=True,
            )
        }
        source_event = source_events_by_trigger[process.trigger_id]
        _CURRENT_TRIGGER_IDS.set(tuple(item.trigger_id for item in batch.processes))

        def result(
            *,
            work_status: str | None = None,
            status: str = "processed",
        ) -> CharacterInteriorRunResult:
            return CharacterInteriorRunResult(
                trigger_id=process.trigger_id,
                status=status,
                work_status=work_status,  # type: ignore[arg-type]
                opportunity_ref=identity.opportunity_ref,
                source_refs=identity.source_refs,
                epoch=identity.epoch,
                contract_version=identity.contract_version,
            )

        terminal_recovery = process.state == "terminal"
        active_processes: list[TriggerProcess] = []
        newly_claimed_any = False
        if terminal_recovery:
            active_processes.append(process)
        else:
            for candidate in batch.processes:
                current_projection = await self._project()
                current_process = next(
                    item
                    for item in current_projection.trigger_processes
                    if item.trigger_id == candidate.trigger_id
                )
                active_candidate, newly_claimed = await self._claim_or_reclaim(
                    process=current_process,
                    source_event=source_events_by_trigger[candidate.trigger_id],
                    projection=current_projection,
                )
                if active_candidate is None:
                    return result(status="owned_elsewhere")
                active_processes.append(active_candidate)
                newly_claimed_any = newly_claimed_any or newly_claimed
        active = next(
            item for item in active_processes if item.trigger_id == process.trigger_id
        )
        current = await self._project()
        audit = self._existing_audit_for_opportunity(
            current,
            identity=identity,
            source_ref=source_event.event_id,
        )
        if audit is None and not newly_claimed_any:
            return result(status="owned_elsewhere")
        if audit is None:
            if self._opportunity_is_expired(
                source_events=batch.source_events,
                at=current.logical_time or source_event.logical_time,
                policy=identity.opportunity_policy,
                processes=batch.processes,
                projection=current,
            ):
                await self._complete_opportunity_processes(
                    processes=active_processes,
                    source_events=source_events_by_trigger,
                    outcome_ref=f"outcome:causal-opportunity:expired:{identity.opportunity_ref}",
                )
                return result(work_status="expired")
            cursor = _cursor(current)
            manifest = await self._manifest(
                process=active,
                source_event=source_event,
                projection=current,
                opportunity_identity=identity,
                source_events=batch.source_events,
            )
            try:
                required = manifest.payload.get("world_life_response", {}).get("source_event_refs", ())
                for ref in required:
                    occurrence = next(item for item in current.world_occurrences
                                      if item.settlement_event_ref == ref)
                    check = dict(projection=current, occurrence=occurrence,
                                 content_store=self._life_content_store)
                    if self._ledger.blocks_event_loop:
                        await asyncio.to_thread(require_published_world_consequence, **check)
                    else:
                        require_published_world_consequence(**check)
            except (ValueError, OSError):
                await self._record_technical_failure(
                    process=active, source_event=source_event,
                    opportunity_identity=identity,
                    failure_code="world_consequence_published_source_unavailable",
                )
                return result(work_status="technical_failure")
            transition = await self._interior.experience(
                InteriorStimulus(
                    inner_turn_ref=f"world-stimulus:{active.trigger_id}:{active.claim_lease.attempt_id}",
                    world_id=self._ledger.world_id,
                    actor_ref=self._companion_actor_ref,
                    trigger_ref=source_event.event_id,
                    cursor=cursor,
                    logical_time=current.logical_time or source_event.logical_time,
                    purpose=PURPOSE,
                    source_refs=identity.source_refs,
                    stimulus_ref=identity.opportunity_ref,
                    capability_manifest=manifest,
                    context_note=(
                        _silence_context_note() if active.process_kind == "silence_appraisal" else
                        "A committed change is available for the character's own private "
                        "interpretation. It may matter in any way or not change her at all."
                    ),
                )
            )
            if transition.status == "technical_failure":
                _LOG.warning(
                    "world stimulus technical failure trigger=%s code=%s",
                    active.trigger_id,
                    transition.failure_code,
                )
                await self._record_technical_failure(
                    process=active,
                    source_event=source_event,
                    opportunity_identity=identity,
                    failure_code=transition.failure_code or "interior_technical_failure",
                )
                return result(work_status="technical_failure")
            if transition.status == "model_no_change" and not transition.proposal_refs:
                await self._complete_opportunity_processes(
                    processes=active_processes,
                    source_events=source_events_by_trigger,
                    outcome_ref=f"outcome:{active.trigger_id}:no-change",
                )
                return result(work_status="no_change")
            if len(transition.proposal_refs) != 1:
                await self._record_technical_failure(
                    process=active,
                    source_event=source_event,
                    opportunity_identity=identity,
                    failure_code="invalid_proposal_count",
                )
                return result(work_status="technical_failure")
            proposal_id = transition.proposal_refs[0]
            after = await self._project()
            audit = self._existing_audit_for_opportunity(
                after,
                identity=identity,
                source_ref=source_event.event_id,
            )
            if audit is not None and audit.proposal_id != proposal_id:
                audit = next(
                    item
                    for item in after.proposal_audits
                    if item.proposal_id == proposal_id
                    and item.trigger_ref == source_event.event_id
                )
            if audit is None:
                raise RuntimeError("world stimulus result audit was not durably recorded")
        durable_identity = self._durable_opportunity_identity(
            await self._project(),
            source_event.event_id,
            process=active,
        )
        if durable_identity is not None:
            identity = durable_identity
        authority_source_event = source_event
        if audit.trigger_ref != source_event.event_id:
            located_authority_source = await self._lookup(audit.trigger_ref)
            if located_authority_source is None:
                raise RuntimeError("world stimulus audit anchor source is unavailable")
            authority_source_event = located_authority_source[0]
        located_audit = await self._lookup(audit.event_ref)
        if located_audit is None:
            raise RuntimeError("world stimulus result audit event is unavailable")
        authored_proposal = validate_proposal_envelope(json.loads(audit.proposal_json))
        if not isinstance(authored_proposal, DecisionProposal):
            raise RuntimeError("world stimulus result audit is not a decision proposal")
        audit_cursor = ProjectionCursor(
            world_revision=located_audit[1].world_revision,
            deliberation_revision=located_audit[1].deliberation_revision,
            ledger_sequence=located_audit[1].ledger_sequence,
        )
        if any(change.kind == 'world_plan_response' for change in authored_proposal.proposed_changes):
            from ..world_plan_management import recover_response
            try:
                if self._ledger.blocks_event_loop:
                    await asyncio.to_thread(recover_response, ledger=self._ledger, audit=audit)
                else:
                    recover_response(ledger=self._ledger, audit=audit)
            except (ConcurrencyConflict, ValueError):
                await self._record_technical_failure(process=active, source_event=source_event,
                    opportunity_identity=identity, failure_code='world_plan_response_settlement_failure')
                return result(work_status='technical_failure')
        # Persist the same paid role's explicit response (including null)
        # before any optional sibling can terminalize its source process.
        if any(change.kind == "world_life_response" for change in authored_proposal.proposed_changes):
            try:
                arguments = dict(
                    world_id=self._ledger.world_id, audit_cursor=audit_cursor,
                    proposal_id=audit.proposal_id,
                )
                if self._ledger.blocks_event_loop:
                    await asyncio.to_thread(self._world_life_response.accept, **arguments)
                else:
                    self._world_life_response.accept(**arguments)
                if self._world_life_experience is None:
                    raise ValueError("world life response experience content store is not configured")
                response_projection = await self._project()
                response_cursor = _cursor(response_projection)
                for change in authored_proposal.proposed_changes:
                    if change.kind != "world_life_response":
                        continue
                    compose = dict(
                        world_id=self._ledger.world_id, audit_cursor=response_cursor,
                        response_event_ref=(
                            _RESPONSE_EVENT_PREFIX + change.target_id.removeprefix(_RESPONSE_PREFIX)
                        ),
                    )
                    if self._ledger.blocks_event_loop:
                        await asyncio.to_thread(self._world_life_experience.accept, **compose)
                    else:
                        self._world_life_experience.accept(**compose)
            except (ConcurrencyConflict, ValueError):
                await self._record_technical_failure(
                    process=active, source_event=source_event,
                    opportunity_identity=identity,
                    failure_code="world_life_response_settlement_failure",
                )
                return result(work_status="technical_failure")
        has_life_intent = any(
            change.kind == "world_life_intent" for change in authored_proposal.proposed_changes
        )
        if has_life_intent:
            try:
                arguments = dict(
                    world_id=self._ledger.world_id,
                    audit_cursor=audit_cursor,
                    proposal_id=audit.proposal_id,
                )
                if self._ledger.blocks_event_loop:
                    await asyncio.to_thread(self._world_life_intent.accept, **arguments)
                else:
                    self._world_life_intent.accept(**arguments)
            except (ConcurrencyConflict, ValueError):
                await self._record_technical_failure(
                    process=active,
                    source_event=source_event,
                    opportunity_identity=identity,
                    failure_code="world_life_intent_settlement_failure",
                )
                return result(work_status="technical_failure")
        try:
            experience = await self._experience_settlement.process(
                audit_cursor=audit_cursor,
                current_cursor=_cursor(await self._project()),
                proposal_id=audit.proposal_id,
                source_event=authority_source_event,
            )
        except (ConcurrencyConflict, ValueError):
            # A stale head or incomplete content authority is a technical
            # failure, never a character choice.  The source trigger remains
            # claimed/recoverable and no local after-image is invented.
            await self._record_technical_failure(
                process=active,
                source_event=source_event,
                opportunity_identity=identity,
                failure_code="experience_settlement_failure",
            )
            return result(work_status="technical_failure")
        aspiration = await self._process_aspiration(
            audit_cursor=audit_cursor,
            current_cursor=_cursor(await self._project()),
            proposal_id=audit.proposal_id,
            source_event=authority_source_event,
        )
        if aspiration.status not in {"no_change", "accepted"}:
            await self._record_technical_failure(
                process=active,
                source_event=source_event,
                opportunity_identity=identity,
                failure_code="aspiration_settlement_failure",
            )
            return result(work_status="technical_failure")
        # Settle the optional relationship signal while the exact historical
        # source trigger is still claimed. Appraisal acceptance terminalizes
        # that trigger, so doing this first removes the crash gap instead of
        # teaching the generic relationship reducer a second rebase bypass.
        relationship_status = "no_change"
        if self._relationship_settlement is not None:
            try:
                relationship = await self._relationship_settlement.process(
                    world_id=self._ledger.world_id,
                    audit_cursor=audit_cursor,
                    current_cursor=_cursor(await self._project()),
                    proposal_id=audit.proposal_id,
                    source_event=authority_source_event,
                )
            except ConcurrencyConflict:
                # CAS contention is an ordinary retry signal owned by the
                # surrounding world runtime, not a semantic/technical model
                # failure and therefore must not create a failure audit.
                raise
            except ValueError as exc:
                # A compiler or acceptance failure is durable technical work.
                # Do not crash the whole scheduler or let a claimed trigger
                # silently spin. The model-result failure code has a compact
                # identifier contract, so the compiler's dotted diagnostic
                # stays in sanitized logs instead of breaking failure audit.
                _LOG.warning(
                    "world stimulus relationship settlement failed; "
                    "keeping trigger retryable type=%s compiler_code=%s error=%s",
                    type(exc).__name__,
                    getattr(exc, "code", "unavailable"),
                    exc,
                )
                await self._record_technical_failure(
                    process=active,
                    source_event=source_event,
                    opportunity_identity=identity,
                    failure_code="relationship_settlement_failure",
                )
                return result(work_status="technical_failure")
            relationship_status = getattr(relationship, "status", "")
            if relationship_status not in {"no_change", "accepted"}:
                # The exact source trigger stays claimed/retryable. Contention
                # and settlement errors are never converted into a choice.
                await self._record_technical_failure(
                    process=active,
                    source_event=source_event,
                    opportunity_identity=identity,
                    failure_code="relationship_settlement_failure",
                )
                return result(work_status="technical_failure")
        current_cursor = _cursor(await self._project())
        try:
            emotion = await self._process_emotion(
                audit_cursor=audit_cursor,
                current_cursor=current_cursor,
                proposal_id=audit.proposal_id,
            )
        except (ConcurrencyConflict, ValueError) as exc:
            # A compiler/acceptance failure is technical work, never a role
            # choice.  In particular, do not infer ``appraisal_only`` merely
            # because the exception happened while processing the combined
            # emotion lane: before Appraisal acceptance there is no durable
            # semantic result to settle.  The claimed trigger remains
            # recoverable and the next scheduler pass can retry it.
            _LOG.warning(
                "world stimulus affect leg failed; keeping trigger retryable "
                "trigger=%s error=%s",
                active.trigger_id,
                exc,
            )
            await self._record_technical_failure(
                process=active,
                source_event=source_event,
                opportunity_identity=identity,
                failure_code="emotion_settlement_failure",
            )
            return result(work_status="technical_failure")
        emotion_status = emotion.status
        if emotion_status not in {"no_change", "appraisal_only", "accepted"}:
            raise RuntimeError("world stimulus emotion settlement returned invalid status")
        completed_status = (
            "no-change"
            if emotion_status == "no_change"
            and relationship_status == "no_change"
            and aspiration.status == "no_change"
            and experience.status in {"no_change", "expired"}
            and not has_life_intent
            and not any(change.kind == 'world_plan_response' for change in authored_proposal.proposed_changes)
            else "accepted"
        )
        experience_outcome = (
            ":expired:experience-thread-intent"
            if getattr(experience, "outcome_code", None) == "thread_intent_expired"
            else ""
        )
        # Appraisal acceptance may already terminalize the primary source in
        # its own atomic batch.  The helper skips that terminal process and
        # closes every other claimed source in the same merged opportunity.
        if not terminal_recovery:
            await self._complete_opportunity_processes(
                processes=active_processes,
                source_events=source_events_by_trigger,
                outcome_ref=(
                    f"outcome:{active.trigger_id}:{completed_status}{experience_outcome}"
                ),
            )
        if not self._process_is_terminal(await self._project(), trigger_id=active.trigger_id):
            raise RuntimeError("accepted world stimulus did not terminalize its source trigger")
        return result(
            work_status=("no_change" if completed_status == "no-change" else "accepted")
        )

    async def _opportunity_batch(
        self,
        *,
        process: TriggerProcess,
        projection: object,
    ) -> _WorldStimulusOpportunityBatch:
        """Collect open source processes inside one explicit merge window."""

        if process.state == "terminal":
            source_event = await self._source_event(process, cursor=_cursor(projection))
            policy = self._policy_for_process(process)
            return _WorldStimulusOpportunityBatch(
                processes=(process,),
                source_events=(source_event,),
                identity=self._opportunity_identity(
                    process=process,
                    source_refs=(source_event.event_id,),
                    policy=policy,
                ),
            )
        policy = self._policy_for_process(process)
        candidates = tuple(
            item
            for item in projection.trigger_processes
            if item.process_kind == process.process_kind
            and item.state != "terminal"
            and item.source_evidence_ref is not None
            and self._policy_for_process(item).policy_ref == policy.policy_ref
        )
        located: list[tuple[TriggerProcess, WorldEvent]] = []
        for candidate in candidates:
            located.append(
                (
                    candidate,
                    await self._source_event(candidate, cursor=_cursor(projection)),
                )
            )
        groups = self._route_groups(
            tuple(
                _WorldStimulusLocatedSource(
                    process=candidate,
                    source_event=source_event,
                    policy=policy,
                )
                for candidate, source_event in located
            )
        )
        selected_group = next(
            (
                group
                for group in groups
                if any(item.process.trigger_id == process.trigger_id for item in group)
            ),
            None,
        )
        if selected_group is None:
            raise ValueError("causal opportunity process is absent from its source groups")
        selected_processes = tuple(item.process for item in selected_group)
        selected_events = tuple(item.source_event for item in selected_group)
        identity = self._opportunity_identity(
            process=selected_processes[0],
            source_refs=tuple(item.event_id for item in selected_events),
            policy=policy,
        )
        return _WorldStimulusOpportunityBatch(
            processes=selected_processes,
            source_events=selected_events,
            identity=identity,
        )

    def _opportunity_is_expired(
        self,
        *,
        source_events: tuple[WorldEvent, ...],
        at: datetime,
        policy: CausalOpportunityPolicy,
        processes: tuple[TriggerProcess, ...] = (),
        projection: object = None,
    ) -> bool:
        import hashlib
        import os

        if os.environ.get("WORLD_V2_PRIVATE_IMPRESSION_MIN_INTERVAL_SECONDS", "").strip():
            if source_events and all(
                event.event_type in {"TriggerSettlementRecorded", "ExecutionReceiptRecorded"}
                and event.logical_time is not None
                for event in source_events
            ):
                silence_opened_times: list[datetime] = []
                if processes and projection is not None and all(
                    p.process_kind == "silence_appraisal" for p in processes
                ):
                    world_id = str(getattr(projection, "world_id", "") or self._world_id)
                    committed_refs = getattr(projection, "committed_world_event_refs", ()) or ()
                    ref_by_id = {
                        getattr(e, "event_id", None): getattr(e, "logical_time", None)
                        for e in committed_refs
                    }
                    for proc in processes:
                        digest_hex = hashlib.sha256(
                            json.dumps(
                                {"world_id": world_id, "trigger_id": proc.trigger_id},
                                ensure_ascii=False,
                                sort_keys=True,
                                separators=(",", ":"),
                            ).encode("utf-8")
                        ).hexdigest()
                        opened_at = ref_by_id.get("event:silence-appraisal:opened:" + digest_hex)
                        if isinstance(opened_at, datetime):
                            silence_opened_times.append(opened_at)
                if silence_opened_times and len(silence_opened_times) == len(processes):
                    if all(opened_at + timedelta(hours=2) < at for opened_at in silence_opened_times):
                        return True
                elif all(
                    event.logical_time is not None and event.logical_time + timedelta(hours=1) < at
                    for event in source_events
                ):
                    return True
        return self._opportunity_runtime.is_expired(
            tuple(
                CausalOpportunitySource(
                    source_ref=event.event_id,
                    process_ref=event.event_id,
                    process_kind="world_stimulus",
                    causal_key=event.correlation_id,
                    logical_time=event.logical_time,
                    policy=policy,
                )
                for event in source_events
            ),
            at=at,
        )

    async def _complete_opportunity_processes(
        self,
        *,
        processes: list[TriggerProcess],
        source_events: dict[str, WorldEvent],
        outcome_ref: str,
    ) -> None:
        """Terminalize every claimed source without duplicating the turn."""

        for process in processes:
            current = await self._project()
            current_process = next(
                item
                for item in current.trigger_processes
                if item.trigger_id == process.trigger_id
            )
            if current_process.state == "terminal":
                continue
            if (
                current_process.state != "claimed"
                or current_process.claim_lease is None
                or current_process.claim_lease.owner_id != self._owner_id
            ):
                raise RuntimeError("causal opportunity source is not owned for completion")
            await self._complete(
                process=current_process,
                source_event=source_events[process.trigger_id],
                cursor=_cursor(current),
                outcome_ref=outcome_ref,
            )

    def _prepare_work_index(self, projection):
        """Maintain recovery candidates over a verified append-only prefix.

        This selects work only. Late audits and related acceptance changes put
        old sources back into the set; execution still proves every authority.
        Unknown ledgers, historical projections and substituted receipt readers
        retain the original full scan.
        """
        from ..sqlite_ledger import SQLiteWorldLedger

        if (type(self._ledger) is not SQLiteWorldLedger
                or "lookup_event_commit" in vars(self._ledger)
                or projection is not self._ledger.project()):
            self._work_index_projection = None
            return
        generation = self._ledger.verified_history_generation()
        contract = (self._companion_actor_ref, self._affect_is_pending, self._world_life_intent_is_pending,
                    self._world_life_response_is_pending, self._relationship_is_pending, self._experience_is_pending)
        with self._work_index_lock:
            previous_generation = self._work_index_generation
            self._work_index_generation = None
            self._work_index_projection = None
            if self._work_index is None:
                self._work_index = sqlite3.connect("", isolation_level=None, check_same_thread=False)
                finalize(self, self._work_index.close)
                self._work_index.executescript("""
                    PRAGMA cache_size=-1024;
                    CREATE TABLE processes(trigger_id TEXT PRIMARY KEY, ordinal INTEGER, source_ref TEXT,
                        terminal INTEGER, pending INTEGER, dirty_sequence INTEGER);
                    CREATE INDEX processes_source ON processes(source_ref);
                    CREATE INDEX processes_pending ON processes(pending,ordinal);
                    CREATE TABLE models(source_ref TEXT, idx INTEGER, result_ref TEXT, PRIMARY KEY(source_ref,idx));
                    CREATE INDEX models_result ON models(result_ref);
                    CREATE TABLE attempts(attempt_id TEXT, idx INTEGER, PRIMARY KEY(attempt_id,idx));
                    CREATE TABLE proposals(idx INTEGER PRIMARY KEY, result_ref TEXT, source_ref TEXT, event_ref TEXT UNIQUE);
                    CREATE INDEX proposals_result ON proposals(result_ref,idx);
                """)
            db = self._work_index
            reset = (previous_generation != (generation, contract)
                     or projection.ledger_sequence < self._work_index_sequence)
            if reset:
                db.executescript("DELETE FROM processes; DELETE FROM models; DELETE FROM attempts; DELETE FROM proposals;")
                self._work_index_sequence = 0
                self._work_model_count = self._work_proposal_count = self._work_acceptance_count = 0
                db.executemany("INSERT INTO processes VALUES(?,?,?,?,1,?)", (
                    (p.trigger_id, i, p.source_evidence_ref, int(p.state == "terminal"), projection.ledger_sequence)
                    for i, p in enumerate(projection.trigger_processes) if p.process_kind in _PROCESS_PRIORITY))
            dirty = set()
            for index in range(self._work_model_count, len(projection.model_result_audits)):
                audit = projection.model_result_audits[index]
                db.execute("INSERT INTO attempts VALUES(?,?)", (audit.attempt_id, index))
                identity = self._audited_opportunity_identity(audit)
                if identity is not None:
                    db.executemany("INSERT INTO models VALUES(?,?,?)", (
                        (source, index, audit.model_result_ref) for source in identity.source_refs))
                    dirty.update(identity.source_refs)
            for index in range(self._work_proposal_count, len(projection.proposal_audits)):
                audit = projection.proposal_audits[index]
                if audit.proposal_kind == "decision":
                    db.execute("INSERT INTO proposals VALUES(?,?,?,?)", (
                        index, audit.model_result_ref, audit.trigger_ref, audit.event_ref))
                    dirty.add(audit.trigger_ref)
                    dirty.update(row[0] for row in db.execute("SELECT source_ref FROM models WHERE result_ref=?",
                                                             (audit.model_result_ref,)))
            if not reset:
                after = self._work_index_sequence
                while after < projection.ledger_sequence:
                    page = self._ledger.events_after(cursor=_cursor(projection), after_sequence=after,
                        event_types=frozenset({"TriggerProcessOpened", "TriggerProcessCompleted"}))
                    if not page:
                        break
                    identities = {}
                    for sequence, event in page:
                        identity = event.payload().get("trigger_id") or event.payload().get("process", {}).get("trigger_id")
                        if identity is not None:
                            identities.setdefault(identity, sequence)
                    processes = self._ledger.trigger_processes_at(tuple(identities), cursor=_cursor(projection))
                    for identity, process in processes.items():
                        if process.process_kind not in _PROCESS_PRIORITY:
                            continue
                        db.execute("""INSERT INTO processes VALUES(?,?,?,?,1,?) ON CONFLICT(trigger_id) DO UPDATE SET
                            terminal=excluded.terminal,pending=1,dirty_sequence=excluded.dirty_sequence""",
                            (identity, identities[identity], process.source_evidence_ref,
                             int(process.state == "terminal"), projection.ledger_sequence))
                    after = page[-1][0]
            for decision in projection.acceptance_decisions[self._work_acceptance_count:]:
                if decision.manifest_version != "relationship-acceptance.1" or not decision.acceptance_event_ref:
                    continue
                accepted = self._ledger.lookup_event_commit(decision.acceptance_event_ref)
                ref = accepted[0].payload().get("proposal_event_ref") if accepted else None
                proposal = self._ledger.lookup_event_commit(ref) if isinstance(ref, str) else None
                binding = proposal[0].payload().get("source_audit") if proposal else None
                if isinstance(binding, dict):
                    row = db.execute("SELECT result_ref,source_ref FROM proposals WHERE event_ref=?",
                                     (binding.get("proposal_event_ref"),)).fetchone()
                    if row:
                        dirty.add(row[1])
                        dirty.update(item[0] for item in db.execute("SELECT source_ref FROM models WHERE result_ref=?", (row[0],)))
                    else:
                        # An unindexed legacy proof cannot certify a closed work set.
                        db.execute("UPDATE processes SET pending=1,dirty_sequence=?", (projection.ledger_sequence,))
            db.executemany("UPDATE processes SET pending=1,dirty_sequence=? WHERE source_ref=?",
                           ((projection.ledger_sequence, source) for source in dirty))
            if self._ledger.verified_history_generation() != generation:
                self._work_index_generation = None
                self._work_index_projection = None
                return
            self._work_index_sequence = projection.ledger_sequence
            self._work_model_count = len(projection.model_result_audits)
            self._work_proposal_count = len(projection.proposal_audits)
            self._work_acceptance_count = len(projection.acceptance_decisions)
            self._work_index_generation = generation, contract
            self._work_index_projection = projection

    def _work_processes(self, projection, *, nonterminal=False):
        if projection is not self._work_index_projection or not self._work_index_lock.acquire(blocking=False):
            return projection.trigger_processes
        try:
            if projection is not self._work_index_projection:
                return projection.trigger_processes
            identities = [row[0] for row in self._work_index.execute(
                "SELECT trigger_id FROM processes WHERE pending=1 AND (?=0 OR terminal=0) ORDER BY ordinal",
                (int(nonterminal),))]
        finally:
            self._work_index_lock.release()
        current = {}
        for offset in range(0, len(identities), 256):
            current.update(self._ledger.trigger_processes_at(identities[offset:offset+256], cursor=_cursor(projection)))
        return tuple(current[identity] for identity in identities if identity in current)

    def _indexed_models(self, projection, source_ref):
        if projection is not self._work_index_projection or not self._work_index_lock.acquire(blocking=False):
            return projection.model_result_audits
        try:
            if projection is not self._work_index_projection:
                return projection.model_result_audits
            indices = tuple(row[0] for row in self._work_index.execute(
                "SELECT idx FROM models WHERE source_ref=? ORDER BY idx", (source_ref,)))
        finally:
            self._work_index_lock.release()
        return tuple(projection.model_result_audits[index] for index in indices)

    def _indexed_proposals(self, projection, model_result_ref):
        if projection is not self._work_index_projection or not self._work_index_lock.acquire(blocking=False):
            return projection.proposal_audits
        try:
            if projection is not self._work_index_projection:
                return projection.proposal_audits
            indices = tuple(row[0] for row in self._work_index.execute(
                "SELECT idx FROM proposals WHERE result_ref=? ORDER BY idx", (model_result_ref,)))
        finally:
            self._work_index_lock.release()
        return tuple(projection.proposal_audits[index] for index in indices)

    def _indexed_attempt_audits(self, projection, attempt_ids):
        if projection is not self._work_index_projection or not self._work_index_lock.acquire(blocking=False):
            return projection.model_result_audits
        try:
            if projection is not self._work_index_projection:
                return projection.model_result_audits
            indices = set()
            ids = tuple(attempt_ids)
            for offset in range(0, len(ids), 256):
                page = ids[offset:offset + 256]
                placeholders = ",".join("?" for _ in page)
                indices.update(row[0] for row in self._work_index.execute(
                    f"SELECT idx FROM attempts WHERE attempt_id IN ({placeholders})", page))  # noqa: S608
        finally:
            self._work_index_lock.release()
        return tuple(projection.model_result_audits[index] for index in sorted(indices))

    def _close_recovery_candidate(self, projection, process):
        if not self._work_index_lock.acquire(blocking=False):
            return
        try:
            if projection is self._work_index_projection:
                self._work_index.execute("UPDATE processes SET pending=0 WHERE trigger_id=? AND dirty_sequence<=?",
                                         (process.trigger_id, projection.ledger_sequence))
        finally:
            self._work_index_lock.release()

    def _next_process(
        self,
        projection: object,
        *,
        wake_event_ref: str | None = None,
    ) -> TriggerProcess | None:
        try:
            self._prepare_work_index(projection)
        except BaseException:
            self._work_index_generation = None
            self._work_index_projection = None
            raise
        processes = self._work_processes(projection)
        now = time.monotonic()
        self._technical_failure_deferred_until = {
            trigger_id: deferred_until
            for trigger_id, deferred_until in self._technical_failure_deferred_until.items()
            if deferred_until > now
        }
        durable_deferred = self._durable_deferred_triggers(projection)

        def eligible(process: TriggerProcess) -> bool:
            return (
                process.state != "terminal"
                and process.trigger_id not in self._technical_failure_deferred_until
                and process.trigger_id not in durable_deferred
                and (
                    wake_event_ref is None
                    or process.source_evidence_ref == wake_event_ref
                )
            )

        for kind in _PROCESS_PRIORITY:
            match = next(
                (
                    item
                    for item in processes
                    if item.process_kind == kind and eligible(item)
                ),
                None,
            )
            if match is not None:
                return match
        # Appraisal Acceptance terminalizes the historical source trigger in
        # the same batch. If the process crashes before its authored Affect is
        # accepted, resume from the immutable audit instead of silently losing
        # that part of the same CharacterInterior decision.
        # Group this projection's audits once. Scanning the complete journal
        # twice for every terminal process makes an idle pass quadratic in
        # history size. Keep journal order and every matching audit so exact,
        # merged and ambiguous identities retain their existing interpretation.
        audits_by_source: dict[str, list] = {}
        indexed_read = projection is self._work_index_projection
        if not indexed_read:
            for model_audit in projection.model_result_audits:
                identity = self._audited_opportunity_identity(model_audit)
                if identity is not None:
                    for source_ref in identity.source_refs:
                        audits_by_source.setdefault(source_ref, []).append(model_audit)
        for kind in _PROCESS_PRIORITY:
            for process in processes:
                if (
                    process.process_kind != kind
                    or process.state != "terminal"
                    or process.trigger_id in self._technical_failure_deferred_until
                    or (
                        wake_event_ref is not None
                        and process.source_evidence_ref != wake_event_ref
                    )
                ):
                    continue
                source_ref = process.source_evidence_ref
                model_audits = (self._indexed_models(projection, source_ref)
                                if indexed_read else audits_by_source.get(source_ref, ()))
                durable_identity = self._durable_opportunity_identity(
                    projection,
                    source_ref,
                    model_audits=model_audits,
                    process=process,
                )
                identity = (
                    durable_identity
                    if durable_identity is not None
                    else (
                        self._opportunity_identity(
                            process=process,
                            source_refs=(source_ref,),
                        )
                        if source_ref is not None
                        else None
                    )
                )
                audit = (
                    self._existing_audit_for_opportunity(
                        projection,
                        identity=identity,
                        source_ref=source_ref,
                        model_audits=model_audits,
                    )
                    if source_ref is not None and identity is not None
                    else None
                )
                if audit is not None and (
                    self._affect_is_pending(projection, audit=audit)
                    or self._world_life_intent_is_pending(projection, audit=audit)
                    or self._world_life_response_is_pending(projection, audit=audit)
                    or self._relationship_is_pending(
                        projection,
                        audit=audit,
                        source_ref=source_ref,
                    )
                    or self._experience_is_pending(
                        projection,
                        audit=audit,
                        source_ref=source_ref,
                    )
                ):
                    return process
                if audit is not None or (process.runtime_outcome_ref or "").startswith("outcome:causal-opportunity:expired:"):
                    self._close_recovery_candidate(projection, process)
        return None

    async def retry_next_due(self):
        """Expose existing paid-retry deadlines without authoring or claiming work."""
        projection = await self._project()
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(self._future_retry_due, projection)
        return self._future_retry_due(projection)

    def _future_retry_due(self, projection):
        try:
            self._prepare_work_index(projection)
        except BaseException:
            self._work_index_generation = None
            self._work_index_projection = None
            raise
        now = projection.logical_time
        return min((due for _, due, unresolved in self._retry_waits(projection)
                    if due is not None and not unresolved and (now is None or due > now)),
                   default=None)

    def _durable_deferred_triggers(self, projection, identities=None) -> frozenset[str]:
        now = projection.logical_time
        return frozenset(trigger_id for trigger_id, due, unresolved in self._retry_waits(projection, identities)
                         if unresolved or (due is not None and (now is None or now < due)))

    def _retry_waits(self, projection, identities=None):
        processes = tuple(item for item in self._work_processes(projection, nonterminal=True)
                          if item.process_kind in _PROCESS_PRIORITY
                          and item.source_evidence_ref is not None
                          and item.state != "terminal")
        if not processes:
            return ()
        attempt_ids = frozenset(attempt for process in processes for attempt in process.attempt_ids)
        deadlines, unresolved = self._technical_retry_schedule.retry_deadlines(
            projection,
            attempt_ids=attempt_ids,
            model_audits=self._indexed_attempt_audits(projection, attempt_ids),
        )
        if not deadlines and not unresolved:
            return ()
        if identities is None:
            identities = self._health_opportunity_identities(
                projection=projection, processes=processes,
            )
        return tuple(
            (process.trigger_id, deadlines.get(identities[process.trigger_id].opportunity_ref),
             bool(unresolved.intersection(process.attempt_ids)))
            for process in processes
            # Settlement recovery reuses accepted author output, with no paid
            # call. It must not wait behind model retry backoff.
            if self._existing_audit_for_opportunity(
                projection, identity=identities[process.trigger_id],
                source_ref=process.source_evidence_ref,
            ) is None
            and not self._retry_opportunity_expired(projection, process, identities[process.trigger_id])
        )

    def _retry_opportunity_expired(self, projection, process, identity):
        """An unreadable retry identity cannot override a proved original TTL.

        This only releases the retry wait. The existing worker records its
        technical expiry receipt; it does not reconstruct an author identity,
        call a model, erase the failure, or label it a character no-change.
        """
        if projection.logical_time is None or not process.attempt_ids:
            return False
        try:
            policies = tuple(causal_opportunity_policy_from_attempt_id(a) for a in process.attempt_ids)
            if any(p is None or p.policy_ref != identity.opportunity_policy.policy_ref for p in policies):
                return False
            sources = tuple(self._health_source_event(ref) for ref in identity.source_refs)
            if any(source is None for source in sources):
                return False
            return self._opportunity_is_expired(
                source_events=sources,
                at=projection.logical_time,
                policy=identity.opportunity_policy,
                processes=(process,),
                projection=projection,
            )
        except (ValueError, LedgerIntegrityError):
            return False

    @staticmethod
    def _world_life_response_is_pending(projection, *, audit) -> bool:
        proposal = decode_recorded_proposal(audit)
        if not isinstance(proposal, DecisionProposal):
            return False
        accepted_refs = {ref.event_id for ref in projection.committed_world_event_refs
                         if ref.event_type == "CharacterLifeResponseRecorded"}
        composed_refs = {
            binding.response_event_ref
            for experience in projection.experiences
            if getattr(experience, "authority_contract_version", None) == "experience.2"
            for binding in experience.values.source_bindings
            if binding.source_kind == "world_life_response"
        }
        return any(
            change.kind == "world_life_response"
            and (
                _RESPONSE_EVENT_PREFIX + change.target_id.removeprefix(_RESPONSE_PREFIX)
                not in accepted_refs
                or _RESPONSE_EVENT_PREFIX + change.target_id.removeprefix(_RESPONSE_PREFIX)
                not in composed_refs
            )
            for change in proposal.proposed_changes
        )

    @staticmethod
    def _world_life_intent_is_pending(projection, *, audit) -> bool:
        proposal = decode_recorded_proposal(audit)
        if not isinstance(proposal, DecisionProposal):
            return False
        accepted_ids = {plan.plan_id for plan in projection.plans}
        response_ref = ('event:world-plan-response:' + _digest(audit.proposal_id)
                        if any(c.kind == 'world_plan_response' for c in proposal.proposed_changes) else None)
        return any(
            change.kind == "world_life_intent" and change.target_id not in accepted_ids
            or change.kind == 'world_plan_response' and not any(
                ref.event_id == response_ref
                for ref in projection.committed_world_event_refs)
            for change in proposal.proposed_changes
        )

    def _opportunity_identity(
        self,
        *,
        process: TriggerProcess,
        source_refs: tuple[str, ...],
        policy: CausalOpportunityPolicy | None = None,
    ) -> CausalOpportunityIdentity:
        canonical_refs = tuple(sorted(set(source_refs)))
        if not canonical_refs:
            raise ValueError("causal opportunity requires source refs")
        epoch = canonical_refs[0]
        if len(canonical_refs) == 1 and process.process_kind == "silence_appraisal":
            from ..batch_invariants import silence_appraisal_trigger_identity

            if process.trigger_id != silence_appraisal_trigger_identity(
                self._ledger.world_id, canonical_refs[0]
            ):
                epoch = process.trigger_id
        elif (
            len(canonical_refs) == 1
            and process.process_kind == "life_reflection"
            and process.trigger_id != f"reflection:{canonical_refs[0]}"
        ):
            epoch = process.trigger_id
        return self._opportunity_runtime.identity_for_refs(
            canonical_refs,
            epoch=epoch,
            policy=policy or self._policy_for_process(process),
        )

    async def _attach_opportunity_lineage(
        self,
        result: CharacterInteriorRunResult,
    ) -> CharacterInteriorRunResult:
        if not result.trigger_id or result.opportunity_ref is not None:
            return result
        projection = await self._project()
        process = next(
            (
                item
                for item in projection.trigger_processes
                if item.trigger_id == result.trigger_id
            ),
            None,
        )
        if process is None or process.source_evidence_ref is None:
            raise RuntimeError("completed world stimulus has no source-bound opportunity")
        source_refs = (process.source_evidence_ref,)
        identity = self._opportunity_identity(process=process, source_refs=source_refs)
        return result.model_copy(
            update={
                "opportunity_ref": identity.opportunity_ref,
                "source_refs": source_refs,
                "epoch": identity.epoch,
                "contract_version": identity.contract_version,
            }
        )

    @staticmethod
    def _process_is_terminal(projection: object, *, trigger_id: str) -> bool:
        return any(
            item.trigger_id == trigger_id and item.state == "terminal"
            for item in projection.trigger_processes
        )

    def _affect_is_pending(self, projection: object, *, audit: object) -> bool:
        try:
            proposal = decode_recorded_proposal(audit)
        except (TypeError, ValueError, json.JSONDecodeError):
            return False
        if not isinstance(proposal, DecisionProposal):
            return False
        from ..affect_source_lifecycle import source_appraisal_closed
        if source_appraisal_closed(proposal=proposal, projection=projection):
            # Appraisal expiry/supersession is authoritative World history.
            # It does not mean the role chose silence or no emotion. It means
            # this old, not-yet-applied effect can no longer be accepted.
            return False
        affect_changes = tuple(
            item for item in proposal.proposed_changes if item.kind == "affect_transition"
        )
        if not affect_changes:
            return False
        authored_change_ids = {item.change_id for item in affect_changes}
        for decision in projection.acceptance_decisions:
            if (
                decision.status != "accepted"
                or decision.manifest_version != "affect-acceptance.1"
                or decision.acceptance_event_ref is None
            ):
                continue
            accepted = self._ledger.lookup_event_commit(decision.acceptance_event_ref)
            proposal_event_ref = (
                accepted[0].payload().get("proposal_event_ref") if accepted is not None else None
            )
            recorded = (
                self._ledger.lookup_event_commit(proposal_event_ref)
                if isinstance(proposal_event_ref, str)
                else None
            )
            if recorded is None or recorded[0].event_type != "ProposalRecorded":
                continue
            try:
                typed = AffectProposalProjection.model_validate_json(recorded[0].payload_json)
            except ValueError:
                continue
            if (
                typed.source_audit is not None
                and typed.source_audit.proposal_event_ref == audit.event_ref
                and typed.source_audit.change_id in authored_change_ids
            ):
                return False
        return True

    def _memo_settlement_pending(self, key: tuple, question) -> bool:
        """Memoize one settlement question against its own exact inputs.

        Every input is part of ``key``, including both cursors, so a commit that
        changes the world moves ``current_cursor`` and this misses instead of
        answering from a projection that no longer describes the ledger.
        """
        cached = self._settlement_pending_memo.get(key)
        if cached is None:
            cached = question()
            if len(self._settlement_pending_memo) >= 8192:
                self._settlement_pending_memo.clear()
            self._settlement_pending_memo[key] = cached
        return cached

    def _relationship_is_pending(
        self,
        projection: object,
        *,
        audit: object,
        source_ref: str | None,
    ) -> bool:
        if self._relationship_settlement is None or source_ref is None:
            return False
        located_audit = self._ledger.lookup_event_commit(audit.event_ref)
        located_source = self._ledger.lookup_event_commit(source_ref)
        if located_audit is None or located_source is None:
            raise RuntimeError("world stimulus relationship recovery authority is unavailable")
        audit_commit = located_audit[1]
        audit_cursor = ProjectionCursor(
            world_revision=audit_commit.world_revision,
            deliberation_revision=audit_commit.deliberation_revision,
            ledger_sequence=audit_commit.ledger_sequence,
        )
        current_cursor = _cursor(projection)
        source_event = located_source[0]
        return self._memo_settlement_pending(
            (
                "relationship",
                self._ledger.world_id,
                audit_cursor.world_revision,
                audit_cursor.deliberation_revision,
                audit_cursor.ledger_sequence,
                current_cursor.world_revision,
                current_cursor.deliberation_revision,
                current_cursor.ledger_sequence,
                audit.proposal_id,
                source_event.event_id,
            ),
            lambda: self._relationship_settlement.is_pending_in_projection(
                projection=projection, audit=audit,
            ),
        )

    def _experience_is_pending(
        self,
        projection: object,
        *,
        audit: object,
        source_ref: str | None,
    ) -> bool:
        if source_ref is None:
            return False
        located_audit = self._ledger.lookup_event_commit(audit.event_ref)
        located_source = self._ledger.lookup_event_commit(source_ref)
        if located_audit is None or located_source is None:
            raise RuntimeError("world stimulus experience recovery authority is unavailable")
        commit = located_audit[1]
        audit_cursor = ProjectionCursor(
            world_revision=commit.world_revision,
            deliberation_revision=commit.deliberation_revision,
            ledger_sequence=commit.ledger_sequence,
        )
        current_cursor = _cursor(projection)
        source_event = located_source[0]
        return self._memo_settlement_pending(
            (
                "experience",
                audit_cursor.world_revision,
                audit_cursor.deliberation_revision,
                audit_cursor.ledger_sequence,
                current_cursor.world_revision,
                current_cursor.deliberation_revision,
                current_cursor.ledger_sequence,
                audit.proposal_id,
                source_event.event_id,
            ),
            lambda: self._experience_settlement.is_pending_in_projection(
                projection=projection, audit=audit, source_event=source_event,
            ),
        )

    async def _process_aspiration(
        self,
        *,
        audit_cursor: ProjectionCursor,
        current_cursor: ProjectionCursor,
        proposal_id: str,
        source_event: WorldEvent,
    ) -> _WorldStimulusAspirationWorkResult:
        """Settle the optional aspiration change from this exact InnerTurn.

        This is deterministic typed authority, not another character author.
        The immutable DecisionProposal supplies the free direction and tension;
        this method only re-proves evidence, materializes the lifecycle event,
        and crosses one cursor-CAS boundary.
        """

        read = InternalAuthorityReader(ledger=self._ledger).proposal_audit_by_id
        kwargs = dict(world_id=self._ledger.world_id, cursor=audit_cursor, proposal_id=proposal_id)
        audit = (await asyncio.to_thread(read, **kwargs)
                 if getattr(self._ledger, "blocks_event_loop", False) else read(**kwargs))
        if audit is None or audit.trigger_ref != source_event.event_id:
            raise ValueError("world stimulus aspiration source audit is unavailable")
        proposal = validate_proposal_envelope(json.loads(audit.proposal_json))
        if not isinstance(proposal, DecisionProposal):
            raise ValueError("world stimulus aspiration source is not a decision")
        changes = tuple(
            item for item in proposal.proposed_changes if item.kind == "aspiration_transition"
        )
        if not changes:
            return _WorldStimulusAspirationWorkResult(
                status="no_change",
                source_proposal_id=proposal_id,
            )
        if len(changes) != 1:
            raise ValueError("world stimulus authored multiple aspiration transitions")
        change = changes[0]
        transition = AspirationTransitionPayload.model_validate(
            change.payload.value(),
            strict=True,
        )
        if transition.operation != change.transition:
            raise ValueError("aspiration transition changed across typed authority")
        evidence_by_ref = {item.ref_id: item for item in proposal.evidence_refs}
        if set(change.evidence_refs) != set(transition.source_refs) or any(
            ref not in evidence_by_ref for ref in change.evidence_refs
        ):
            raise ValueError("aspiration transition evidence is not source closed")

        event_id = "event:character-interior:aspiration:" + _digest(
            [self._ledger.world_id, change.change_id]
        )
        existing = await self._lookup(event_id)
        if existing is not None:
            if (
                existing[0].causation_id != audit.event_ref
                or existing[0].payload().get("change_id") != change.change_id
            ):
                raise ValueError("aspiration effect identity collides with another authority")
            return _WorldStimulusAspirationWorkResult(
                status="accepted",
                source_proposal_id=proposal_id,
                event_ref=event_id,
                replayed=True,
            )

        projection = await self._project_at(current_cursor)
        logical_time = projection.logical_time or source_event.logical_time
        evidence = tuple(
            EvidenceRef(
                ref_id=ref,
                evidence_type=evidence_by_ref[ref].evidence_kind,
                claim_purpose="private_hypothesis",
                source_world_revision=evidence_by_ref[ref].source_world_revision,
                immutable_hash=evidence_by_ref[ref].immutable_hash.removeprefix("sha256:"),
            )
            for ref in change.evidence_refs
        )
        common = {
            "change_id": change.change_id,
            "transition_id": "transition:character-interior:aspiration:"
            + _digest([proposal_id, change.change_id]),
            "expected_entity_revision": change.expected_entity_revision,
            "evidence_refs": evidence,
            "policy_refs": change.policy_refs,
        }
        current = next(
            (
                item
                for item in projection.aspirations
                if item.aspiration_id == change.target_id
                and item.owner_actor_ref == self._companion_actor_ref
            ),
            None,
        )
        if transition.operation == "plant":
            if current is not None or change.expected_entity_revision != 0:
                raise ValueError("aspiration planting target already exists")
            assert transition.text is not None
            assert transition.privacy_class is not None
            after = AspirationProjection(
                aspiration_id=change.target_id,
                entity_revision=1,
                owner_actor_ref=self._companion_actor_ref,
                seed_id="character-interior:"
                + _digest([proposal_id, change.change_id, transition.text]),
                origin_kind="character_authored",
                text=transition.text,
                privacy_class=transition.privacy_class,
                status="active",
                planted_at=logical_time,
                planted_event_ref=event_id,
                source_event_ref=source_event.event_id,
                tension_summary=transition.tension_summary,
                tension_source_refs=tuple(transition.tension_source_refs),
            )
            payload = AspirationPlantedPayload(
                **common,
                aspiration=after,
            )
            event_type = "AspirationPlanted"
        else:
            if (
                current is None
                or current.status != "active"
                or current.entity_revision != change.expected_entity_revision
                or transition.aspiration_id != current.aspiration_id
            ):
                raise ValueError("aspiration transition target is stale")
            if transition.operation == "reinforce":
                payload = AspirationReinforcedPayload(
                    **common,
                    aspiration_id=current.aspiration_id,
                    reinforced_at=logical_time,
                    reinforcement_evidence_ref=source_event.event_id,
                )
                event_type = "AspirationReinforced"
            elif transition.operation == "revise":
                assert transition.text is not None
                assert transition.privacy_class is not None
                after = current.model_copy(
                    update={
                        "entity_revision": current.entity_revision + 1,
                        "text": transition.text,
                        "privacy_class": transition.privacy_class,
                        "tension_summary": transition.tension_summary,
                        "tension_source_refs": tuple(transition.tension_source_refs),
                        "last_revised_at": logical_time,
                        "revision_event_ref": event_id,
                    }
                )
                payload = AspirationRevisedPayload(
                    **common,
                    aspiration_before=current,
                    aspiration_after=after,
                )
                event_type = "AspirationRevised"
            else:
                after = current.model_copy(
                    update={
                        "entity_revision": current.entity_revision + 1,
                        "status": "abandoned",
                        "abandoned_at": logical_time,
                        "abandonment_event_ref": event_id,
                        "abandonment_summary": transition.reason_summary,
                        "abandonment_source_refs": tuple(transition.source_refs),
                    }
                )
                payload = AspirationAbandonedPayload(
                    **common,
                    aspiration_before=current,
                    aspiration_after=after,
                )
                event_type = "AspirationAbandoned"

        raw_payload = payload.model_dump(mode="json")
        identity = domain_idempotency_key(
            event_type=event_type,
            world_id=self._ledger.world_id,
            payload=raw_payload,
        )
        if identity is None:
            raise ValueError("aspiration transition identity is incomplete")
        event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=event_id,
            world_id=self._ledger.world_id,
            event_type=event_type,
            logical_time=logical_time,
            created_at=source_event.created_at,
            actor=self._owner_id,
            source=self._source,
            trace_id=source_event.trace_id,
            causation_id=audit.event_ref,
            correlation_id=source_event.correlation_id,
            idempotency_key=identity,
            payload=raw_payload,
        )
        try:
            await self._commit(
                (event,),
                cursor=current_cursor,
                commit_id="commit:character-interior:aspiration:"
                + _digest([proposal_id, change.change_id]),
            )
        except ConcurrencyConflict:
            existing = await self._lookup(event_id)
            if existing is None:
                raise
            return _WorldStimulusAspirationWorkResult(
                status="accepted",
                source_proposal_id=proposal_id,
                event_ref=event_id,
                replayed=True,
            )
        return _WorldStimulusAspirationWorkResult(
            status="accepted",
            source_proposal_id=proposal_id,
            event_ref=event_id,
        )

    async def _source_event(
        self,
        process: TriggerProcess,
        *,
        cursor: ProjectionCursor,
    ) -> WorldEvent:
        source_ref = process.source_evidence_ref
        if source_ref is None:
            raise ValueError("world stimulus trigger has no source evidence")
        located = await self._lookup(source_ref)
        expected_type = _SOURCE_EVENT_TYPE.get(process.process_kind)
        if located is None or expected_type is None or located[0].event_type != expected_type:
            raise ValueError("world stimulus source authority is unavailable")
        event, commit = located
        if process.process_kind == "perception_result_deliberation":
            expected_trigger_ref = self._perception_result_trigger_ref(event)
        elif process.process_kind == "npc_world_appraisal":
            expected_trigger_ref = process.trigger_id
        elif process.process_kind == "silence_appraisal":
            expected_trigger_ref = f"silence:{source_ref}"
        elif process.process_kind == "plan_disruption_appraisal":
            expected_trigger_ref = f"plan-disruption:{source_ref}"
        elif process.process_kind == "life_reflection":
            expected_trigger_ref = f"reflection:{source_ref}"
        else:  # pragma: no cover - guarded by _SOURCE_EVENT_TYPE above
            raise ValueError("unsupported world stimulus trigger kind")
        if (
            commit.world_revision > cursor.world_revision
            or process.trigger_ref != expected_trigger_ref
            or (
                process.process_kind == "perception_result_deliberation"
                and process.trigger_id
                != perception_result_trigger_id(
                    world_id=self._ledger.world_id,
                    result_id=PerceptionResultAcceptedPayload.model_validate_json(
                        event.payload_json
                    ).result.result_id,
                )
            )
        ):
            raise ValueError("world stimulus trigger does not bind its source event")
        return event

    async def _claim_or_reclaim(self, *, process, source_event, projection):
        at = projection.logical_time or source_event.logical_time
        if process.state == "claimed" and process.claim_lease is not None:
            lease = process.claim_lease
            if at <= lease.expires_at:
                if lease.owner_id == self._owner_id:
                    return process, False
                return None, False
        attempt_id = (
            "attempt:character-interior-world-stimulus:"
            + _digest({"trigger_id": process.trigger_id, "attempt": len(process.attempt_ids) + 1})
            + ":policy="
            + self._policy_for_process(process).policy_ref
        )
        claimed = process.model_copy(
            update={
                "state": "claimed",
                "claim_lease": ClaimLease(
                    owner_id=self._owner_id,
                    attempt_id=attempt_id,
                    acquired_at=at,
                    expires_at=at + timedelta(seconds=self._lease_seconds),
                ),
                "attempt_ids": (*process.attempt_ids, attempt_id),
            }
        )
        event_type = (
            "TriggerProcessClaimed" if process.state == "open" else "TriggerProcessReclaimed"
        )
        payload = {"process": claimed.model_dump(mode="json")}
        identity = domain_idempotency_key(
            event_type=event_type,
            world_id=self._ledger.world_id,
            payload=payload,
        )
        if identity is None:
            raise ValueError("world stimulus claim identity is missing")
        event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id="event:character-interior-world-stimulus:claim:"
            + _digest([process.trigger_id, attempt_id]),
            world_id=self._ledger.world_id,
            event_type=event_type,
            logical_time=at,
            created_at=source_event.created_at,
            actor=self._owner_id,
            source=self._source,
            trace_id=source_event.trace_id,
            causation_id=source_event.event_id,
            correlation_id=source_event.correlation_id,
            idempotency_key=identity,
            payload=payload,
        )
        await self._commit(
            (event,),
            cursor=_cursor(projection),
            commit_id="commit:character-interior-world-stimulus:claim:"
            + _digest([process.trigger_id, attempt_id]),
        )
        return claimed, True

    def _stimulus_source_refs(
        self, *, projection, source_event
    ) -> tuple[str, ...]:
        """Return the source-event plus every Experience the character can
        legitimately cite from this settlement.

        The role model naturally attends to the committed Experience and its
        memory candidate that a settlement produced.  Pinning only the bare
        settlement event made every such citation an unpinned-ref failure.
        These refs stay source-bound: they are exactly the experiences whose
        settlement binding names this source event.
        """

        refs: list[str] = [source_event.event_id]
        occurrence_id = None
        for ref in getattr(projection, "committed_world_event_refs", ()):
            if ref.event_id == source_event.event_id:
                continue
        for occurrence in getattr(projection, "world_occurrences", ()):
            if getattr(occurrence, "settlement_event_ref", None) == source_event.event_id:
                occurrence_id = occurrence.occurrence_id
                break
        if occurrence_id is not None:
            for exp in getattr(projection, "experiences", ()):
                if not isinstance(exp, ExperienceProjection):
                    continue
                bindings = getattr(exp.values, "source_bindings", ())
                if any(
                    isinstance(binding, ExperienceOccurrenceSettlementBinding)
                    and binding.occurrence_id == occurrence_id
                    for binding in bindings
                ):
                    refs.append(exp.origin.accepted_event_ref)
        return tuple(dict.fromkeys(refs))

    async def _manifest(
        self,
        *,
        process,
        source_event,
        projection,
        opportunity_identity: CausalOpportunityIdentity,
        source_events: tuple[WorldEvent, ...],
    ):
        logical_time = projection.logical_time or source_event.logical_time
        source_event_by_ref = {item.event_id: item for item in source_events}
        ordered_source_events = tuple(
            source_event_by_ref[ref] for ref in opportunity_identity.source_refs
        )
        payload = {
            "contract": "character-interior-world-stimulus-capability.1",
            "process_kind": process.process_kind,
            "stimulus_kind": _STIMULUS_KIND[process.process_kind],
            "considered_at": logical_time.isoformat(),
            "causal_opportunity": opportunity_identity.model_dump(mode="json"),
            "source_event": {
                "event_id": source_event.event_id,
                "event_type": source_event.event_type,
                "logical_time": source_event.logical_time.isoformat(),
                "payload": json.loads(source_event.payload_json),
                "payload_hash": source_event.payload_hash,
            },
            "source_events": [
                {
                    "event_id": item.event_id,
                    "event_type": item.event_type,
                    "logical_time": item.logical_time.isoformat(),
                    "payload": json.loads(item.payload_json),
                    "payload_hash": item.payload_hash,
                }
                for item in ordered_source_events
            ],
            "result_choices": ["no_change", "activate"],
            "affect_target_lower_bounds": lower_bounds_from_projection(projection).model_dump(
                mode="json"
            ),
            "active_affect_heads": _active_affect_capability(projection),
            # The deterministic settlement capability, not the system, decides
            # whether relationship effects are available. The model remains
            # free to omit the signal even when subjects are offered.
            "relationship_subject_refs": (
                list(
                    sorted(
                        {
                            subject_ref
                            for item in ordered_source_events
                            for subject_ref in relationship_transition_subject_refs(
                                projection=projection,
                                source_event=item,
                            )
                        }
                    )
                )
                if self._relationship_settlement is not None
                else []
            ),
            "active_aspirations": _active_aspiration_capability(
                projection,
                actor_ref=self._companion_actor_ref,
            ),
            "experience_transitions": build_experience_transition_capability(
                projection=projection,
                actor_ref=self._companion_actor_ref,
                source_event=source_event,
            ).model_dump(mode="json"),
        }
        if process.process_kind == "silence_appraisal":
            from ..silence_observation import silence_observation

            payload["silence_observation"] = silence_observation(
                projection,
                anchor_event_ref=source_event.event_id,
                actor_ref=self._companion_actor_ref,
            )
        if process.process_kind == "perception_result_deliberation":
            payload["perception_result"] = await self._read_perception_result(source_event)
            payload["perception_results"] = {
                item.event_id: await self._read_perception_result(item)
                for item in ordered_source_events
            }
        life_capability = world_life_intent_capability(
            state=projection,
            source_events=ordered_source_events,
            owner_actor_ref=self._companion_actor_ref,
        )
        if life_capability is not None:
            payload["world_life_intent"] = life_capability
            from ..world_plan_management import capability, reader_for
            arguments = dict(state=projection, actor_ref=self._companion_actor_ref,
                source_refs=life_capability['source_event_refs'],
                reader=reader_for(self._ledger, self._companion_actor_ref, self._life_content_store))
            management = (await asyncio.to_thread(capability, **arguments)
                          if self._ledger.blocks_event_loop else capability(**arguments))
            if management is not None:
                payload['world_plan_management'] = management
                payload["plan_response_contract"] = "role-plan-response.1"
        response_capability = world_life_response_capability(
            state=projection, source_events=ordered_source_events,
            owner_actor_ref=self._companion_actor_ref,
        )
        if response_capability is not None:
            payload["world_life_response"] = response_capability
        payload_json = _canonical(payload)
        return _InteriorCapabilityManifest(
            capability_ref=f"capability:world-stimulus:{process.trigger_id}:{process.claim_lease.attempt_id}",
            capability_kind=PURPOSE,
            payload_json=payload_json,
            payload_hash="sha256:" + hashlib.sha256(payload_json.encode()).hexdigest(),
            source_refs=opportunity_identity.source_refs,
        )

    async def _read_perception_result(
        self,
        source_event: WorldEvent,
    ) -> dict[str, object]:
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(
                _perception_result_material,
                source_event=source_event,
                reader=self._perception_result_reader,
            )
        return _perception_result_material(
            source_event=source_event,
            reader=self._perception_result_reader,
        )

    @staticmethod
    def _perception_result_trigger_ref(source_event: WorldEvent) -> str:
        result = PerceptionResultAcceptedPayload.model_validate_json(
            source_event.payload_json
        ).result
        return f"perception-result:{result.result_id}"

    @staticmethod
    def _existing_audit(projection, *, source_ref: str):
        matches = tuple(
            item
            for item in projection.proposal_audits
            if item.proposal_kind == "decision"
            and item.trigger_ref == source_ref
            and item.proposal_id.startswith("proposal:character-interior-world-stimulus:")
        )
        return matches[-1] if matches else None

    def _existing_audit_for_opportunity(
        self,
        projection,
        *,
        identity: CausalOpportunityIdentity,
        source_ref: str,
        model_audits=None,
    ):
        """Find a proposal only through an exact or contained durable identity."""

        exact_matches = []
        contained_matches = []
        for model_audit in reversed(
            self._indexed_models(projection, source_ref) if model_audits is None else model_audits
        ):
            durable_identity = self._audited_opportunity_identity(model_audit)
            if durable_identity is None or source_ref not in durable_identity.source_refs:
                continue
            proposal = next(
                (
                    item
                    for item in reversed(self._indexed_proposals(projection, model_audit.model_result_ref))
                    if item.model_result_ref == model_audit.model_result_ref
                    and item.proposal_kind == "decision"
                ),
                None,
            )
            if proposal is None:
                continue
            if durable_identity.opportunity_ref == identity.opportunity_ref and all(
                getattr(durable_identity, field) == getattr(identity, field)
                for field in (
                    "world_id",
                    "actor_ref",
                    "purpose",
                    "source_refs",
                    "epoch",
                    "contract_version",
                    "policy_version",
                    "policy_ref",
                )
            ):
                exact_matches.append((durable_identity.opportunity_ref, proposal))
            elif (
                durable_identity.world_id == identity.world_id
                and durable_identity.actor_ref == identity.actor_ref
                and durable_identity.purpose == identity.purpose
                and durable_identity.epoch == identity.epoch
                and durable_identity.contract_version == identity.contract_version
                and durable_identity.policy_version == identity.policy_version
                and durable_identity.policy_ref == identity.policy_ref
                and source_ref in identity.source_refs
                and set(identity.source_refs).issubset(durable_identity.source_refs)
            ):
                contained_matches.append((durable_identity.opportunity_ref, proposal))
        if exact_matches:
            return exact_matches[0][1]
        durable_refs = {opportunity_ref for opportunity_ref, _ in contained_matches}
        if len(durable_refs) == 1:
            return contained_matches[0][1]
        return None

    async def _process_emotion(self, *, audit_cursor, current_cursor, proposal_id):
        def run():
            return self._emotion_worker.process(
                world_id=self._ledger.world_id,
                audit_cursor=audit_cursor,
                proposal_id=proposal_id,
                current_cursor=(current_cursor if current_cursor != audit_cursor else None),
            )

        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(run)
        return run()

    async def _record_technical_failure(
        self,
        *,
        process: TriggerProcess,
        source_event: WorldEvent,
        opportunity_identity: CausalOpportunityIdentity,
        failure_code: str,
    ) -> None:
        if process.claim_lease is None:
            raise ValueError("technical failure audit requires a claimed process")
        current = await self._project()
        model_payload = technical_character_interior_model_result(
            purpose=PURPOSE,
            trigger_ref=source_event.event_id,
            attempt_id=process.claim_lease.attempt_id,
            evaluated_world_revision=current.world_revision,
            failure_code=failure_code,
            causal_opportunity=opportunity_identity,
        )
        if any(
            item.model_result_ref == model_payload.model_result_ref
            for item in current.model_result_audits
        ):
            return
        at = current.logical_time or source_event.logical_time
        payload = model_payload.model_dump(mode="json")
        identity = domain_idempotency_key(
            event_type="ModelResultRecorded",
            world_id=self._ledger.world_id,
            payload=payload,
        )
        event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id="event:character-interior-world-stimulus:technical:" + model_payload.model_result_ref,
            world_id=self._ledger.world_id,
            event_type="ModelResultRecorded",
            logical_time=at,
            created_at=max(source_event.created_at, at),
            actor=self._owner_id,
            source=self._source,
            trace_id=source_event.trace_id,
            causation_id=source_event.event_id,
            correlation_id=source_event.correlation_id,
            idempotency_key=identity or "world-v2:character-interior-world-stimulus:technical:" + model_payload.model_result_ref,
            payload=payload,
        )
        await self._commit(
            (event,),
            cursor=_cursor(current),
            commit_id="commit:character-interior-world-stimulus:technical:" + model_payload.model_result_ref,
        )

    async def _complete(self, *, process, source_event, cursor, outcome_ref):
        if process.claim_lease is None:
            raise ValueError("world stimulus completion needs a claimed process")
        projection = await self._project_at(cursor)
        at = max(
            projection.logical_time or source_event.logical_time,
            process.claim_lease.acquired_at,
        )
        if at > process.claim_lease.expires_at:
            raise ValueError("world stimulus lease expired before completion")
        payload = {
            "trigger_id": process.trigger_id,
            "owner_id": process.claim_lease.owner_id,
            "attempt_id": process.claim_lease.attempt_id,
            "completed_at": at.isoformat(),
            "runtime_outcome_ref": outcome_ref,
        }
        event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id="event:character-interior-world-stimulus:completed:"
            + _digest([process.trigger_id, process.claim_lease.attempt_id]),
            world_id=self._ledger.world_id,
            event_type="TriggerProcessCompleted",
            logical_time=at,
            created_at=source_event.created_at,
            actor=self._owner_id,
            source=self._source,
            trace_id=source_event.trace_id,
            causation_id=source_event.event_id,
            correlation_id=source_event.correlation_id,
            idempotency_key="world-v2:character-interior-world-stimulus:completion:"
            + _digest([self._ledger.world_id, process.trigger_id, process.claim_lease.attempt_id]),
            payload=payload,
        )
        await self._commit(
            (event,),
            cursor=cursor,
            commit_id="commit:character-interior-world-stimulus:completed:"
            + _digest([process.trigger_id, process.claim_lease.attempt_id, outcome_ref]),
        )

    async def _project(self):
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(self._ledger.project)
        return self._ledger.project()

    async def _project_at(self, cursor):
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(self._ledger.project_at, cursor)
        return self._ledger.project_at(cursor)

    async def _lookup(self, event_id):
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(self._ledger.lookup_event_commit, event_id)
        return self._ledger.lookup_event_commit(event_id)

    async def _commit(self, events, *, cursor, commit_id):
        if self._ledger.blocks_event_loop:
            return await asyncio.to_thread(
                self._ledger.commit_at_cursor,
                events,
                expected_cursor=cursor,
                commit_id=commit_id,
            )
        return self._ledger.commit_at_cursor(
            events,
            expected_cursor=cursor,
            commit_id=commit_id,
        )


__all__ = ["CharacterInteriorWorldStimulusRuntime"]
