from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
from typing import Literal, Protocol, get_args
import httpx
from pydantic import Field, model_validator
from .event_identity import domain_idempotency_key
from .life_content_store import (
    ImmutableLifeContentStore,
    StoredLifeContent,
    life_content_payload_hash,
)
from .life_events import (
    ActivityPlannedPayload,
    ActivityTransitionPayload,
    NpcStateChangedPayload,
    WorldOccurrenceActivatedPayload,
)
from .life_content_events import LifeContentRecordedPayload
from ..llm import model_call_scope
from .life_author_seed import ReviewedLifeSeedCatalog
from .life_development_capability import npc_recurrence_stats
from .npc_actor_profile import compile_npc_actor_profile
from .npc_civil_time import NpcCivilTime, compile_npc_civil_time
from .npc_ecology_occasion import (
    NPC_DECISION_OPPORTUNITY_MASS_BP,
    NPC_WEEKLY_ACTOR_DECISION_CAP,
    draw_npc_decision_occasion,
    npc_weekly_actor_cap_exceeded,
)
from .npc_identity_view import NpcIdentityView, npc_identity_views
from .npc_relationship_view import (
    _extract_stored_outcome_prose,
    _read_content_text,
    _to_utc,
    extract_observable_npc_drama_hooks,
    npc_relationship_readings,
    npc_shared_history_evidence,
    protagonist_npc_slow_trajectories,
)
from .occurrence_content_coordinator import (
    OccurrenceContentCommitRequest,
    OccurrenceContentCoordinator,
    OutcomeCandidateContent,
)
from .schema_core import FrozenModel, PrivacyClass
from .structured_completion import complete_json_object
from .proposal_audit_schemas import (
    ModelResultRecordedPayload,
    ProposalRecordedV2Payload,
    RecordedModelDecisionContext,
    RecordedModelResultAudit,
    RecordedModelRoute,
    canonical_json,
    model_audit_json,
    sha256,
)
from .proposal_envelope import MinimalProposal
from .schemas import (
    DueWindow,
    EvidenceRef,
    NpcSocialVariables,
    NpcSubjectiveState,
    PlanStateProjection,
    ProjectionCursor,
    WorldEvent,
    WorldOccurrenceProjection,
)
_POLICY = "policy:npc-ecology.2"
_PRIVACY_LEVELS = get_args(PrivacyClass)
def _npc_visibility_choices(projection, npc_ref, *, outcome_floor=None):
    npc = next(item for item in projection.npcs if f"npc:{item.npc_id}" == npc_ref)
    rank = _PRIVACY_LEVELS.index(npc.privacy_class)
    if outcome_floor is not None:
        rank = max(rank, _PRIVACY_LEVELS.index(outcome_floor))
    return _PRIVACY_LEVELS[rank:]
@dataclass(frozen=True, slots=True)
class _ModelAttempt:
    request_json: str
    raw: str | None
    status: Literal[
        "proposal_validated",
        "main_invalid",
        "main_invalid_recovered",
        "recovery_failed",
        "main_timeout",
        "main_exception",
    ]
    failure_code: str | None = None
class _NpcModelRunFailed(RuntimeError):
    def __init__(self, attempts: tuple[_ModelAttempt, ...], reason: str) -> None:
        super().__init__(reason)
        self.attempts = attempts
        self.reason = reason
def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()
def _provider_failure_reason(*, invalid_reason: str, failure_code: str) -> str:
    stem = invalid_reason.removesuffix("_invalid_after_repair")
    return f"{stem}_{failure_code}"
def _cursor(projection: object) -> ProjectionCursor:
    return ProjectionCursor(
        world_revision=getattr(projection, "world_revision"),
        deliberation_revision=getattr(projection, "deliberation_revision"),
        ledger_sequence=getattr(projection, "ledger_sequence"),
    )
class NpcEcologyModel(Protocol):
    model: str
    async def complete(
        self, messages: list[dict[str, str]], *, temperature: float = 0.2
    ) -> str: ...
    async def complete_json(
        self, messages: list[dict[str, str]], *, temperature: float = 0.2
    ) -> str: ...
class NpcEcologyStimulus(FrozenModel):
    cursor: ProjectionCursor
    wake_event_ref: str = Field(min_length=1)
    source_event_refs: tuple[str, ...] = Field(min_length=1, max_length=32)
    epoch_ref: str = Field(min_length=1, max_length=256)
    focus_npc_ref: str | None = Field(default=None, pattern=r"^npc:")
    focus_plan_ref: str | None = Field(default=None, min_length=1)
    outreach_npc_ref: str | None = Field(
        default=None, pattern=r"^npc:", exclude_if=lambda value: value is None
    )
    outreach_intent_text: str | None = Field(
        default=None, min_length=1, max_length=240, exclude_if=lambda value: value is None
    )
    outreach_request_id: str | None = Field(
        default=None, min_length=1, max_length=128, exclude_if=lambda value: value is None
    )
    @model_validator(mode="after")
    def refs_are_canonical(self) -> "NpcEcologyStimulus":
        if self.source_event_refs != tuple(sorted(set(self.source_event_refs))):
            raise ValueError("NPC ecology stimulus refs must be sorted and unique")
        if self.wake_event_ref not in self.source_event_refs:
            raise ValueError("NPC ecology stimulus must include its exact wake")
        if (self.focus_npc_ref is None) != (self.focus_plan_ref is None):
            raise ValueError("NPC ecology plan focus must be complete")
        return self
class NpcSocialWorldSnapshot(FrozenModel):
    cursor: ProjectionCursor
    logical_time: object
    identities: tuple[NpcIdentityView, ...]
    available_npc_refs: tuple[str, ...]
    available_location_refs: tuple[str, ...]
    recent_occurrence_refs: tuple[str, ...]
    civil_time: NpcCivilTime = Field(default_factory=NpcCivilTime)
class NpcActorDecision(FrozenModel):
    decision: Literal["no_op", "propose"]
    npc_ref: str = Field(pattern=r"^npc:")
    impulse_summary: str = Field(min_length=1, max_length=1_000)
    inner_state_summary: str = Field(min_length=1, max_length=4_000)
    source_refs: tuple[str, ...] = Field(min_length=1, max_length=32)
    relationship_to_protagonist: NpcSocialVariables
    current_goal_summaries: tuple[str, ...] = Field(default=(), max_length=4)
    proposal: NpcActorProposal | None = None
    @model_validator(mode="after")
    def refs_and_goals_are_canonical(self) -> "NpcActorDecision":
        if self.source_refs != tuple(sorted(set(self.source_refs))):
            raise ValueError("NPC decision refs must be sorted and unique")
        if any(not value.strip() or len(value) > 1_000 for value in self.current_goal_summaries):
            raise ValueError("NPC goal summary is empty or oversized")
        if (self.decision == "propose") != (self.proposal is not None):
            raise ValueError("NPC proposal binding must match the actor decision")
        return self
class NpcWorldOutcomeDraft(FrozenModel):
    text: str = Field(min_length=1, max_length=4_000)
    privacy: PrivacyClass
    user_channel_completion: Literal["none"] = "none"
class NpcActorProposal(FrozenModel):
    timing: Literal["now", "later"]
    premise: str = Field(min_length=1, max_length=4_000)
    participant_refs: tuple[str, ...] = Field(min_length=1, max_length=4)
    location_ref: str = Field(min_length=1, max_length=512)
    duration_minutes: int = Field(ge=5, le=24 * 60)
    visibility: PrivacyClass
    activity_kind: str | None = Field(default=None, min_length=1, max_length=128)
    scheduled_start_after_minutes: int | None = Field(default=None, ge=5, le=7 * 24 * 60)
    importance_bp: int | None = Field(default=None, ge=0, le=10_000)
    @model_validator(mode="after")
    def timing_shape_is_complete(self) -> "NpcActorProposal":
        if self.participant_refs != tuple(sorted(set(self.participant_refs))):
            raise ValueError("NPC actor participants must be canonical")
        future = (
            self.activity_kind,
            self.scheduled_start_after_minutes,
            self.importance_bp,
        )
        if self.timing == "now" and any(value is not None for value in future):
            raise ValueError("immediate NPC intent cannot smuggle a future plan")
        if self.timing == "later" and any(value is None for value in future):
            raise ValueError("future NPC intent is incomplete")
        return self
class NpcWorldDecision(FrozenModel):
    decision: Literal["no_op", "accept"]
    outcomes: tuple[NpcWorldOutcomeDraft, ...] = Field(default=(), max_length=4)
    @model_validator(mode="after")
    def adjudication_has_no_actor_choices(self) -> "NpcWorldDecision":
        if self.decision == "no_op" and self.outcomes:
            raise ValueError("NPC world no_op cannot smuggle outcomes")
        return self
class NpcEcologyResult(FrozenModel):
    status: Literal[
        "no_op",
        "state_advanced",
        "occurrence_committed",
        "plan_committed",
        "plan_completed",
        "already_considered",
        "not_due",
        "no_npcs",
        "stale_prefix",
        "technical_failure",
        "rejected",
        "recovered",
    ]
    reason_code: str
    npc_ref: str | None = None
    decision_event_ref: str | None = None
    occurrence_id: str | None = None
class NpcEcology:
    def __init__(
        self,
        *,
        ledger,
        content_store: ImmutableLifeContentStore,
        occurrence_content: OccurrenceContentCoordinator,
        actor_model: NpcEcologyModel,
        world_author: NpcEcologyModel,
        protagonist_actor_ref: str,
        catalog: ReviewedLifeSeedCatalog | None = None,
        worker_actor: str = "worker:world-v2:npc-ecology",
        user_channel_critic: NpcEcologyModel | None = None,
        decision_opportunity_mass_bp: int = NPC_DECISION_OPPORTUNITY_MASS_BP,
        weekly_actor_decision_cap: int = NPC_WEEKLY_ACTOR_DECISION_CAP,
    ) -> None:
        if occurrence_content.ledger is not ledger:
            raise ValueError("NPC ecology occurrence coordinator must own the exact ledger")
        if not protagonist_actor_ref or not worker_actor:
            raise ValueError("NPC ecology requires protagonist and worker actors")
        self._ledger = ledger
        self._store = content_store
        self._occurrence_content = occurrence_content
        self._actor_model = actor_model
        self._world_author = world_author
        self._user_channel_critic = user_channel_critic
        self._protagonist = protagonist_actor_ref
        self._worker_actor = worker_actor
        self._catalog = catalog
        self._decision_opportunity_mass_bp = int(decision_opportunity_mass_bp)
        self._weekly_actor_decision_cap = int(weekly_actor_decision_cap)
    def snapshot(
        self,
        cursor: ProjectionCursor,
        *,
        focus_npc_ref: str | None = None,
    ) -> NpcSocialWorldSnapshot:
        projection = self._ledger.project_at(cursor)
        requested_refs = None if focus_npc_ref is None else (focus_npc_ref,)
        if focus_npc_ref is not None and not focus_npc_ref.startswith("npc:"):
            raise ValueError("source-closed NPC identity must use an npc ref")
        if focus_npc_ref is not None and not any(
            f"npc:{item.npc_id}" == focus_npc_ref
            for item in getattr(projection, "npcs", ())
        ):
            raise ValueError("source-closed NPC identity is unavailable")
        focused_npc = next(
            (
                item
                for item in getattr(projection, "npcs", ())
                if f"npc:{item.npc_id}" == focus_npc_ref
            ),
            None,
        )
        focused_participant_refs = {focus_npc_ref} if focus_npc_ref is not None else set()
        if focused_npc is not None and focused_npc.promotion_edge is not None:
            focused_participant_refs.add(
                focused_npc.promotion_edge.provisional_entity_ref
            )
        shared_history = npc_shared_history_evidence(
            projection,
            protagonist_actor_ref=self._protagonist,
            npc_refs=requested_refs,
        )
        identities = npc_identity_views(
            projection,
            content_store=self._store,
            relationships=npc_relationship_readings(
                projection,
                protagonist_actor_ref=self._protagonist,
                npc_refs=requested_refs,
            ),
            shared_history=shared_history,
            reviewed_identity_summaries=(
                {
                    item.stable_identity_ref: item.identity_summary
                    for item in self._catalog.reviewed_npcs
                    if item.identity_summary is not None
                }
                if self._catalog is not None
                else None
            ),
            npc_refs=requested_refs,
        )
        available_npcs = tuple(
            item.npc_ref for item in identities if item.lifecycle_state == "active"
        )
        if focus_npc_ref is None:
            locations = {
                item.values.location_ref
                for item in projection.locations
                if isinstance(getattr(item.values, "location_ref", None), str)
            }
            locations.update(
                item.location_ref
                for item in projection.world_places
                if isinstance(getattr(item, "location_ref", None), str)
            )
            locations.update(
                item.location_ref
                for item in projection.plans
                if isinstance(getattr(item, "location_ref", None), str)
            )
            locations.update(
                item.current_location_ref
                for item in projection.npcs
                if isinstance(item.current_location_ref, str)
            )
            if self._catalog is not None and projection.logical_time is not None:
                biography = self._catalog.biographical_context_at(
                    instant=projection.logical_time,
                    life_arcs=projection.life_arcs,
                    biographical_coordinates=projection.biographical_coordinates,
                )
                local = self._catalog.localize(projection.logical_time)
                locations.update(
                    item.location_ref
                    for item in self._catalog.reviewed_locations
                    if item.eligible_in_context(biography) and item.available_at(local)
                )
        else:
            locations = {
                focused_npc.current_location_ref
            } if focused_npc is not None and isinstance(
                focused_npc.current_location_ref, str
            ) else set()
            locations.update(
                item.location_ref
                for item in projection.plans
                if (
                    item.owner_actor_ref == focus_npc_ref
                    or focused_participant_refs.intersection(item.participant_refs)
                )
                and isinstance(getattr(item, "location_ref", None), str)
            )
            locations.update(
                item.location_ref
                for item in projection.world_occurrences
                if focused_participant_refs.intersection(item.participant_refs)
                and isinstance(getattr(item, "location_ref", None), str)
            )
            if self._catalog is not None and isinstance(projection.logical_time, datetime):
                biography_arcs = getattr(projection, "life_arcs", ())
                locations.update(
                    item.location_ref
                    for item in self._catalog.npc_initiative_candidates_at(
                        instant=projection.logical_time,
                        npcs=projection.npcs,
                        life_arcs=biography_arcs,
                    )
                    if item.npc_ref == focus_npc_ref
                )
        occurrence_projection = projection.world_occurrences
        if focus_npc_ref is not None:
            occurrence_projection = tuple(
                item
                for item in occurrence_projection
                if focused_participant_refs.intersection(item.participant_refs)
            )
        recent_occurrences = tuple(
            item.occurrence_id
            for item in sorted(
                occurrence_projection,
                key=lambda value: value.settled_at or value.time_window.opens_at,
                reverse=True,
            )[:16]
        )
        return NpcSocialWorldSnapshot(
            cursor=cursor,
            logical_time=projection.logical_time,
            identities=identities,
            available_npc_refs=available_npcs,
            available_location_refs=tuple(sorted(locations)),
            recent_occurrence_refs=recent_occurrences,
            civil_time=compile_npc_civil_time(
                ledger=self._ledger, projection=projection,
                catalog_timezone_name=getattr(self._catalog, "timezone_name", None),
            ),
        )
    def has_due_work(self, *, projection: object) -> bool:
        available = self._available_actor_refs(projection)
        if not available:
            return False
        if self._pending_actor_event_ref(projection) is not None:
            return True
        if self._unresolved_active_plan(projection) is not None:
            return True
        if any(
            plan.status == "active"
            and isinstance(plan.owner_actor_ref, str)
            and plan.owner_actor_ref in available
            and any(
                occurrence.trigger_ref == plan.plan_id and occurrence.status == "settled"
                for occurrence in getattr(projection, "world_occurrences", ())
            )
            for plan in getattr(projection, "plans", ())
        ):
            return True
        logical_time = getattr(projection, "logical_time", None)
        if logical_time is None:
            return False
        active_npc_refs = {
            f"npc:{item.npc_id}"
            for item in getattr(projection, "npcs", ())
            if item.status == "active" and f"npc:{item.npc_id}" in available
        }
        if any(
            item.status == "planned"
            and item.owner_actor_ref in active_npc_refs
            and item.scheduled_window is not None
            and item.scheduled_window.opens_at <= logical_time
            for item in getattr(projection, "plans", ())
        ):
            return True
        try:
            from .npc_outreach_store import npc_outreach_store_for_ledger

            pending_outreach = npc_outreach_store_for_ledger(self._ledger).next_pending(
                as_of=logical_time,
                available_npc_refs=active_npc_refs,
            )
            if pending_outreach is not None:
                return True
        except Exception:
            pass
        return False
    def has_stimulus(self, *, projection: object) -> bool:
        available = self._available_actor_refs(projection)
        if not available:
            return False
        logical_time = getattr(projection, "logical_time", None)
        if isinstance(logical_time, datetime) and npc_weekly_actor_cap_exceeded(
            projection=projection,
            ledger=self._ledger,
            logical_time=logical_time,
            weekly_cap=self._weekly_actor_decision_cap,
        ):
            return False
        last_considered_at = max(
            (
                item.subjective_state.evolved_at
                for item in getattr(projection, "npcs", ())
                if item.subjective_state is not None and f"npc:{item.npc_id}" in available
            ),
            default=None,
        )
        return bool(
            self._npc_observable_recent_event_refs(
                projection=projection,
                after=last_considered_at,
                available_actor_refs=available,
            )
        )
    def _available_actor_refs(self, projection: object) -> frozenset[str]:
        return frozenset(
            item.npc_ref
            for item in npc_identity_views(projection, content_store=self._store)
            if item.lifecycle_state == "active"
        )
    async def advance(self, stimulus: NpcEcologyStimulus) -> NpcEcologyResult:
        projection = self._ledger.project()
        if _cursor(projection) != stimulus.cursor:
            return NpcEcologyResult(status="stale_prefix", reason_code="npc_ecology.stale_prefix")
        authority = {item.event_id: item for item in projection.committed_world_event_refs}
        wake = authority.get(stimulus.wake_event_ref)
        if wake is None or wake.event_type != "ClockAdvanced":
            return NpcEcologyResult(
                status="rejected", reason_code="npc_ecology.wake_not_exact_clock"
            )
        if any(ref not in authority for ref in stimulus.source_event_refs):
            return NpcEcologyResult(
                status="rejected", reason_code="npc_ecology.source_not_committed"
            )
        if not any(item.status == "active" for item in projection.npcs):
            return NpcEcologyResult(status="no_npcs", reason_code="npc_ecology.no_registered_npc")
        pending_actor_event_id = self._pending_actor_event_ref(projection)
        pending_npc_ref = self._pending_actor_npc_ref(
            projection=projection,
            actor_event_ref=pending_actor_event_id,
        )
        selected_npc_ref = self._selected_npc_ref_from_projection(
            stimulus=stimulus,
            projection=projection,
            preferred_npc_ref=(pending_npc_ref or stimulus.focus_npc_ref),
        )
        snapshot = self.snapshot(
            stimulus.cursor,
            focus_npc_ref=selected_npc_ref,
        )
        if selected_npc_ref not in snapshot.available_npc_refs:
            return NpcEcologyResult(
                status="rejected",
                reason_code="npc_ecology.actor_identity_unavailable",
                npc_ref=selected_npc_ref,
            )
        if pending_actor_event_id is not None:
            actor_event_id = pending_actor_event_id
            identity = pending_actor_event_id.removeprefix("event:npc-ecology:actor:")
        else:
            identity = _digest(
                {
                    "world": self._ledger.world_id,
                    "epoch": stimulus.epoch_ref,
                    "sources": stimulus.source_event_refs,
                }
            )
            actor_event_id = f"event:npc-ecology:actor:{identity}"
        existing_actor = self._ledger.lookup_event_commit(actor_event_id)
        actor_decision: NpcActorDecision
        if existing_actor is not None:
            actor_decision = NpcActorDecision.model_validate_json(
                _canonical(existing_actor[0].payload()["decision_payload"])
            )
        else:
            try:
                actor_decision, actor_raw, actor_attempts = await self._actor_decide(
                    stimulus=stimulus, snapshot=snapshot
                )
            except _NpcModelRunFailed as failure:
                self._commit_model_audits(
                    role="actor",
                    attempts=failure.attempts,
                    stimulus=stimulus,
                    wake=wake,
                    npc_ref=self._selected_npc_ref(stimulus=stimulus, snapshot=snapshot),
                )
                return NpcEcologyResult(
                    status="technical_failure",
                    reason_code=failure.reason,
                )
            self._commit_model_audits(
                role="actor",
                attempts=actor_attempts,
                stimulus=stimulus,
                wake=wake,
                npc_ref=actor_decision.npc_ref,
            )
            projection = self._ledger.project()
            committed = self._record_actor_state(
                projection=projection,
                wake=wake,
                stimulus=stimulus,
                decision=actor_decision,
                raw=actor_raw,
                event_id=actor_event_id,
            )
            if not committed:
                return NpcEcologyResult(
                    status="stale_prefix", reason_code="npc_ecology.state_cas_conflict"
                )
        if actor_decision.decision == "no_op":
            return NpcEcologyResult(
                status=("already_considered" if existing_actor else "state_advanced"),
                reason_code="npc_ecology.npc_chose_no_occurrence",
                npc_ref=actor_decision.npc_ref,
                decision_event_ref=actor_event_id,
            )
        return await self._materialize(
            stimulus=stimulus,
            snapshot=snapshot,
            wake=wake,
            actor_event_id=actor_event_id,
            actor_decision=actor_decision,
            identity=identity,
        )
    def _pending_actor_event_ref(self, projection) -> str | None:
        available = self._available_actor_refs(projection)
        candidates = sorted(
            (
                item.subjective_state
                for item in projection.npcs
                if item.subjective_state is not None
                and f"npc:{item.npc_id}" in available
                and item.subjective_state.pending_actor_event_ref is not None
            ),
            key=lambda item: item.evolved_at,
        )
        for state in candidates:
            actor_ref = state.pending_actor_event_ref
            assert actor_ref is not None
            identity = actor_ref.removeprefix("event:npc-ecology:actor:")
            if identity == actor_ref:
                continue
            if self._ledger.lookup_event_commit(actor_ref) is None:
                continue
            if self._ledger.lookup_event_commit(f"event:npc-ecology:world:{identity}") is None:
                return actor_ref
        return None
    @staticmethod
    def _pending_actor_npc_ref(
        *,
        projection: object,
        actor_event_ref: str | None,
    ) -> str | None:
        if actor_event_ref is None:
            return None
        for item in getattr(projection, "npcs", ()):
            subjective = getattr(item, "subjective_state", None)
            if (
                subjective is not None
                and subjective.pending_actor_event_ref == actor_event_ref
            ):
                return f"npc:{item.npc_id}"
        return None
    async def advance_once(
        self, *, wake_event_ref: str, trace_id: str, correlation_id: str
    ) -> NpcEcologyResult:
        del trace_id, correlation_id
        projection = self._ledger.project()
        wake = next(
            (
                item
                for item in projection.committed_world_event_refs
                if item.event_id == wake_event_ref
            ),
            None,
        )
        if wake is None or projection.logical_time is None:
            return NpcEcologyResult(status="rejected", reason_code="npc_ecology.wake_missing")
        if wake.event_type != "ClockAdvanced":
            return NpcEcologyResult(
                status="rejected", reason_code="npc_ecology.wake_not_exact_clock"
            )
        completed_plan = self._complete_settled_npc_plan(projection=projection, wake=wake)
        if completed_plan is not None:
            return NpcEcologyResult(
                status="plan_completed",
                reason_code="npc_ecology.settled_plan_completed",
                npc_ref=completed_plan.owner_actor_ref,
            )
        active_plan = self._unresolved_active_plan(projection)
        if active_plan is not None:
            return await self._resolve_active_plan(
                projection=projection, wake=wake, plan=active_plan
            )
        if self._plan_work_consumed_wake(projection=projection, wake_event_ref=wake.event_id):
            return NpcEcologyResult(
                status="already_considered", reason_code="npc_ecology.plan_wake_already_consumed"
            )
        if self._pending_actor_event_ref(projection) is None and any(
            item.subjective_state is not None
            and item.subjective_state.evolved_at == wake.logical_time
            and wake_event_ref in item.subjective_state.source_event_refs
            for item in projection.npcs
        ):
            return NpcEcologyResult(
                status="already_considered",
                reason_code="npc_ecology.wake_already_consumed",
            )
        pending_actor_event_ref = self._pending_actor_event_ref(projection)
        if pending_actor_event_ref is not None:
            return await self.advance(
                NpcEcologyStimulus(
                    cursor=_cursor(projection),
                    wake_event_ref=wake_event_ref,
                    source_event_refs=(wake_event_ref,),
                    epoch_ref=f"pending:{pending_actor_event_ref}",
                    focus_npc_ref=None,
                    focus_plan_ref=None,
                )
            )
        available = self._available_actor_refs(projection)
        active_npc_refs = {
            f"npc:{item.npc_id}"
            for item in projection.npcs
            if item.status == "active" and f"npc:{item.npc_id}" in available
        }
        due_plan = next(
            iter(
                sorted(
                    (
                        item
                        for item in projection.plans
                        if item.status == "planned"
                        and isinstance(item.owner_actor_ref, str)
                        and item.owner_actor_ref in active_npc_refs
                        and item.scheduled_window is not None
                        and item.scheduled_window.opens_at <= projection.logical_time
                    ),
                    key=lambda item: (item.scheduled_window.opens_at, item.plan_id),
                )
            ),
            None,
        )
        if due_plan is not None:
            if due_plan.authority_origin is None:
                return NpcEcologyResult(
                    status="technical_failure",
                    reason_code="npc_ecology.due_plan_authority_missing",
                )
            identity = _digest(
                {
                    "plan": due_plan.plan_id,
                    "revision": due_plan.entity_revision,
                    "start": wake_event_ref,
                }
            )
            self._transition_npc_plan(
                wake=wake,
                plan_id=due_plan.plan_id,
                target="start",
                reason_event_ref=due_plan.authority_origin.accepted_event_ref,
                identity=identity,
            )
            return NpcEcologyResult(
                status="state_advanced",
                reason_code="npc_ecology.due_plan_started",
                npc_ref=due_plan.owner_actor_ref,
            )
        if not available:
            return NpcEcologyResult(status="no_npcs", reason_code="npc_ecology.no_registered_npc")
        # Single-shot event-machine bridge for character-initiated named-NPC outreach
        if projection.logical_time is not None:
            try:
                from .npc_outreach_store import npc_outreach_store_for_ledger

                outreach_store = npc_outreach_store_for_ledger(self._ledger)
                pending_outreach = outreach_store.next_pending(
                    as_of=projection.logical_time,
                    available_npc_refs=active_npc_refs,
                )
            except Exception:
                outreach_store = None
                pending_outreach = None
            if pending_outreach is not None:
                outreach_result = await self.advance(
                    NpcEcologyStimulus(
                        cursor=_cursor(projection),
                        wake_event_ref=wake_event_ref,
                        source_event_refs=(wake_event_ref,),
                        epoch_ref=f"outreach:{pending_outreach.request_id}",
                        focus_npc_ref=None,
                        focus_plan_ref=None,
                        outreach_npc_ref=pending_outreach.target_npc_ref,
                        outreach_intent_text=pending_outreach.intent_text,
                        outreach_request_id=pending_outreach.request_id,
                    )
                )
                if outreach_store is not None and outreach_result.status not in {
                    "technical_failure",
                    "stale_prefix",
                    "rejected",
                }:
                    outreach_store.mark_consumed(
                        request_id=pending_outreach.request_id,
                        outcome_status=outreach_result.status,
                        consumed_at=projection.logical_time,
                    )
                return outreach_result
        last_considered_at = max(
            (
                item.subjective_state.evolved_at
                for item in projection.npcs
                if item.subjective_state is not None and f"npc:{item.npc_id}" in available
            ),
            default=None,
        )
        recent = self._npc_observable_recent_event_refs(
            projection=projection,
            after=last_considered_at,
            available_actor_refs=available,
        )
        if npc_weekly_actor_cap_exceeded(
            projection=projection,
            ledger=self._ledger,
            logical_time=projection.logical_time,
            weekly_cap=self._weekly_actor_decision_cap,
        ):
            return NpcEcologyResult(
                status="no_op",
                reason_code="npc_ecology.weekly_decision_cap_exceeded",
            )
        if recent:
            refs = (wake_event_ref,)
            epoch = "stimulus:" + _digest(recent)
        else:
            ambient_candidates = self._ambient_eligible_actor_refs(
                projection, tuple(sorted(available))
            )
            if not ambient_candidates:
                return NpcEcologyResult(
                    status="no_op",
                    reason_code="npc_ecology.no_eligible_ambient_actor",
                )
            if not draw_npc_decision_occasion(
                wake_event_ref=wake_event_ref,
                opportunity_mass_bp=self._decision_opportunity_mass_bp,
            ):
                return NpcEcologyResult(
                    status="no_op",
                    reason_code="npc_ecology.occasion_not_drawn",
                )
            epoch = f"ambient:{wake_event_ref}"
            refs = (wake_event_ref,)
        return await self.advance(
            NpcEcologyStimulus(
                cursor=_cursor(projection),
                wake_event_ref=wake_event_ref,
                source_event_refs=refs,
                epoch_ref=epoch,
                focus_npc_ref=None,
                focus_plan_ref=None,
            )
        )
    @staticmethod
    def _unresolved_active_plan(projection) -> PlanStateProjection | None:
        occurrences = {item.trigger_ref: item for item in projection.world_occurrences}
        return next(
            (
                plan for plan in projection.plans
                if plan.status == "active"
                and plan.plan_id.startswith("plan:npc-ecology:")
                and isinstance(plan.owner_actor_ref, str)
                and plan.owner_actor_ref.startswith("npc:")
                and (
                    plan.plan_id not in occurrences
                    or occurrences[plan.plan_id].status == "committed"
                )
            ),
            None,
        )
    def _plan_work_consumed_wake(self, *, projection, wake_event_ref: str) -> bool:
        for plan in projection.plans:
            if not plan.plan_id.startswith("plan:npc-ecology:"):
                continue
            identity = _digest({"world": self._ledger.world_id, "plan_consequence": plan.plan_id})
            located = self._ledger.lookup_event_commit("event:npc-ecology:world:" + identity)
            if located is not None and located[0].payload().get("resolution_wake_event_ref") == wake_event_ref:
                return True
            activated = self._ledger.lookup_event_commit("event:npc-ecology:activated:" + identity)
            if activated is not None and any(
                item.get("ref_id") == wake_event_ref
                for item in activated[0].payload().get("evidence_refs", ())
            ):
                return True
            if plan.status == "completed" and plan.authority_origin is not None:
                located = self._ledger.lookup_event_commit(plan.authority_origin.accepted_event_ref)
                if located is not None and any(
                    item.get("ref_id") == wake_event_ref
                    for item in located[0].payload().get("evidence_refs", ())
                ):
                    return True
        return False
    async def _resolve_active_plan(self, *, projection, wake, plan) -> NpcEcologyResult:
        original_identity = plan.plan_id.removeprefix("plan:npc-ecology:")
        located = self._ledger.lookup_event_commit(
            "event:npc-ecology:plan:" + original_identity
        )
        try:
            if located is None or plan.authority_origin is None:
                raise ValueError("accepted NPC plan is unavailable")
            planned_event = located[0]
            planned = ActivityPlannedPayload.model_validate_json(planned_event.payload_json).plan
            if planned_event.event_type != "ActivityPlanned" or any(
                getattr(planned, field) != getattr(plan, field)
                for field in (
                    "plan_id", "activity_id", "owner_actor_ref", "activity_kind",
                    "participant_refs", "location_ref", "scheduled_window", "privacy_class",
                )
            ):
                raise ValueError("accepted NPC plan binding changed")
            world_event = self._ledger.lookup_event_commit(planned_event.causation_id)
            if world_event is None:
                raise ValueError("NPC plan adjudication is unavailable")
            actor_event_ref = world_event[0].payload()["actor_decision_event_ref"]
            actor_event = self._ledger.lookup_event_commit(actor_event_ref)
            if actor_event is None:
                raise ValueError("NPC plan intent is unavailable")
            decision = NpcActorDecision.model_validate_json(_canonical(actor_event[0].payload()["decision_payload"]))
            if decision.npc_ref != plan.owner_actor_ref or decision.proposal is None:
                raise ValueError("NPC plan intent belongs to another actor")
        except (KeyError, TypeError, ValueError):
            return NpcEcologyResult(
                status="technical_failure", reason_code="npc_ecology.active_plan_authority_missing",
                npc_ref=plan.owner_actor_ref,
            )
        identity = _digest({"world": self._ledger.world_id, "plan_consequence": plan.plan_id})
        stimulus = NpcEcologyStimulus(
            cursor=_cursor(projection), wake_event_ref=wake.event_id,
            source_event_refs=tuple(sorted({
                wake.event_id, planned_event.event_id, plan.authority_origin.accepted_event_ref,
            })),
            epoch_ref="plan-consequence:" + plan.plan_id,
            focus_npc_ref=plan.owner_actor_ref, focus_plan_ref=plan.plan_id,
        )
        snapshot = self.snapshot(stimulus.cursor, focus_npc_ref=plan.owner_actor_ref)
        return await self._materialize(
            stimulus=stimulus, snapshot=snapshot, wake=wake,
            actor_event_id=actor_event_ref, actor_decision=decision, identity=identity,
        )
    @staticmethod
    def _npc_alias_to_ref_map(
        projection: object,
        *,
        available_actor_refs: frozenset[str] | None = None,
    ) -> dict[str, str]:
        alias_map: dict[str, str] = {}
        for item in getattr(projection, "npcs", ()):
            npc_ref = f"npc:{item.npc_id}"
            if available_actor_refs is not None and npc_ref not in available_actor_refs:
                continue
            alias_map[npc_ref] = npc_ref
            edge = getattr(item, "promotion_edge", None)
            provisional = getattr(edge, "provisional_entity_ref", None)
            if isinstance(provisional, str) and provisional:
                alias_map[provisional] = npc_ref
        return alias_map
    @classmethod
    def _npc_observable_recent_event_refs(
        cls,
        *,
        projection,
        after,
        available_actor_refs: frozenset[str] | None = None,
    ) -> tuple[str, ...]:
        logical_time = getattr(projection, "logical_time", None)
        if logical_time is None:
            return ()
        now_utc = _to_utc(logical_time)
        after_utc = _to_utc(after) if isinstance(after, datetime) else None
        authority = {
            item.event_id: item
            for item in projection.committed_world_event_refs
            if _to_utc(item.logical_time) <= now_utc
            and (after_utc is None or _to_utc(item.logical_time) > after_utc)
        }
        alias_map = cls._npc_alias_to_ref_map(
            projection,
            available_actor_refs=available_actor_refs,
        )
        registered_npc_refs = set(alias_map.keys())
        refs = {
            item.settlement_event_ref
            for item in projection.world_occurrences
            if item.status == "settled"
            and item.settlement_event_ref in authority
            and registered_npc_refs.intersection(item.participant_refs)
        }
        refs.update(
            item.origin.accepted_event_ref
            for item in projection.experiences
            if item.origin.accepted_event_ref in authority
            and registered_npc_refs.intersection(item.values.participant_refs)
        )
        return tuple(
            sorted(
                refs,
                key=lambda ref: (_to_utc(authority[ref].logical_time), ref),
            )[-31:]
        )
    @classmethod
    def _stimulus_participant_npc_refs(
        cls,
        *,
        projection: object,
        available_actor_refs: frozenset[str],
        expected_epoch: str,
    ) -> tuple[str, ...]:
        if not available_actor_refs or not expected_epoch.startswith("stimulus:"):
            return ()
        last_considered_at = max(
            (
                item.subjective_state.evolved_at
                for item in getattr(projection, "npcs", ())
                if item.subjective_state is not None
                and f"npc:{item.npc_id}" in available_actor_refs
            ),
            default=None,
        )
        recent = cls._npc_observable_recent_event_refs(
            projection=projection,
            after=last_considered_at,
            available_actor_refs=available_actor_refs,
        )
        if not recent or ("stimulus:" + _digest(recent)) != expected_epoch:
            return ()
        recent_set = frozenset(recent)
        alias_map = cls._npc_alias_to_ref_map(
            projection,
            available_actor_refs=available_actor_refs,
        )
        matched: set[str] = set()
        for occ in getattr(projection, "world_occurrences", ()):
            if occ.status == "settled" and occ.settlement_event_ref in recent_set:
                for p in occ.participant_refs:
                    if p in alias_map:
                        matched.add(alias_map[p])
        for exp in getattr(projection, "experiences", ()):
            if exp.origin.accepted_event_ref in recent_set:
                for p in exp.values.participant_refs:
                    if p in alias_map:
                        matched.add(alias_map[p])
        return tuple(sorted(matched))
    async def _actor_decide(
        self, *, stimulus: NpcEcologyStimulus, snapshot: NpcSocialWorldSnapshot
    ) -> tuple[NpcActorDecision, str, tuple[_ModelAttempt, ...]]:
        prompt, payload = self._actor_request(stimulus=stimulus, snapshot=snapshot)
        return await self._run_model_with_one_reselect(
            model=self._actor_model,
            prompt=prompt,
            payload=payload,
            parser=NpcActorDecision.model_validate_json,
            validator=lambda decision: self._validate_actor_decision(
                decision, stimulus=stimulus, snapshot=snapshot
            ),
            failure_reason="npc_ecology.actor_invalid_after_repair",
            purpose="npc_actor_decision",
            actor_ref=self._selected_npc_ref(stimulus=stimulus, snapshot=snapshot),
        )
    def _actor_request(self, *, stimulus, snapshot):
        selected_npc_ref = self._selected_npc_ref(stimulus=stimulus, snapshot=snapshot)
        selected_identity = next(
            item for item in snapshot.identities if item.npc_ref == selected_npc_ref
        )
        projection = self._ledger.project_at(stimulus.cursor)
        pending_impulse_summary = None
        prior_state_at = None
        for item in getattr(projection, "npcs", ()):
            if f"npc:{item.npc_id}" != selected_npc_ref:
                continue
            subjective = getattr(item, "subjective_state", None)
            if subjective is not None:
                pending_impulse_summary = subjective.pending_impulse_summary
                if selected_identity.inner_state is not None:
                    prior_state_at = subjective.evolved_at.isoformat()
            break
        contact_mode: Literal["in_person", "remote_only"] = "in_person"
        if (
            self._catalog is not None
            and getattr(projection, "logical_time", None) is not None
        ):
            biography = self._catalog.biographical_context_at(
                instant=projection.logical_time,
                life_arcs=tuple(getattr(projection, "life_arcs", ())),
                biographical_coordinates=tuple(
                    getattr(projection, "biographical_coordinates", ())
                ),
            )
            contact_mode = self._catalog.npc_contact_mode(
                npc_id=selected_npc_ref.removeprefix("npc:"),
                context=biography,
            )
        npc_actor_profile = compile_npc_actor_profile(
            identity=selected_identity,
            logical_time=snapshot.logical_time,
            pending_impulse_summary=pending_impulse_summary,
            civil_time=snapshot.civil_time,
            contact_mode=contact_mode,
        )
        npc_actor_profile["plan_context"] = [
            {"plan_ref": plan.plan_id, "owner_actor_ref": plan.owner_actor_ref,
             "status": plan.status, "participant_refs": list(plan.participant_refs),
             "window_state": (
                 "unavailable" if plan.scheduled_window is None or projection.logical_time is None else
                 "upcoming" if projection.logical_time < plan.scheduled_window.opens_at else
                 "open" if projection.logical_time < plan.scheduled_window.closes_at else "elapsed"
             ),
             "scheduled_window": plan.scheduled_window.model_dump(mode="json") if plan.scheduled_window else None}
            for plan in projection.plans if plan.plan_id in selected_identity.active_plan_refs
        ]
        npc_actor_profile["my_last_state_at"] = prior_state_at
        npc_actor_profile["ongoing_continuity"] = self._compile_actor_ongoing_continuity(
            projection=projection,
            selected_identity=selected_identity,
            selected_npc_ref=selected_npc_ref,
            pending_impulse_summary=pending_impulse_summary,
            logical_time=snapshot.logical_time,
        )
        payload = {
            "stimulus": stimulus.model_dump(mode="json"),
            "npc_actor_profile": npc_actor_profile,
            "public_world": {
                "logical_time": (
                    snapshot.logical_time.isoformat()
                    if hasattr(snapshot.logical_time, "isoformat")
                    else snapshot.logical_time
                ),
                "available_npc_refs": snapshot.available_npc_refs,
                "available_location_refs": snapshot.available_location_refs,
                "recent_occurrence_refs": snapshot.recent_occurrence_refs,
            },
            "authority": {
                "role": "one_npc_actor",
                "selected_npc_ref": selected_npc_ref,
                "system_does_not_choose_motive": True,
                "clock_proves_time_only": True,
                "allowed_visibility": _npc_visibility_choices(projection, selected_npc_ref),
                "input_event_refs": self._actor_context_event_refs(
                    stimulus=stimulus,
                    snapshot=snapshot,
                    npc_ref=selected_npc_ref,
                ),
            },
        }
        if stimulus.outreach_intent_text:
            payload["protagonist_outreach"] = {
                "from": self._protagonist,
                "intent": stimulus.outreach_intent_text,
                "note": (
                    "The protagonist initiated this outreach to you. As an independent person "
                    "with your own mood, schedule and personality, freely decide how (or whether) "
                    "you react or respond — proposing an immediate reply/action, scheduling a "
                    "later response, deflecting, or choosing no_op are all valid."
                ),
            }
        actor_schema = NpcActorDecision.model_json_schema(mode="validation")
        actor_schema["properties"]["source_refs"]["items"]["enum"] = list(payload["authority"]["input_event_refs"])
        proposal_schema = actor_schema["$defs"]["NpcActorProposal"]
        proposal_schema["properties"]["visibility"]["enum"] = list(payload["authority"]["allowed_visibility"])
        future_fields = ("activity_kind", "scheduled_start_after_minutes", "importance_bp")
        proposal_schema["anyOf"] = [
            {"properties": {"timing": {"const": "now"}, **{key: {"type": "null"} for key in future_fields}}},
            {"properties": {"timing": {"const": "later"}, **{
                key: next(item for item in proposal_schema["properties"][key]["anyOf"] if item.get("type") != "null")
                for key in future_fields
            }}, "required": list(future_fields)},
        ]
        output_contract = {"json_schema": actor_schema}
        prompt = (
            "Act as the exact selected NPC in this source-bound social world. Freely decide "
            "what they currently feel and want, and whether they propose doing anything. "
            "No motive catalogue or preferred social behavior exists. A no_op is valid. "
            + (
                "If protagonist_outreach is present in the payload, the protagonist just reached "
                "out to you with that exact intent — react honestly in character (respond now, "
                "plan a later follow-up, deflect, or stay busy/no_op as fits your own life). "
                if stimulus.outreach_intent_text
                else ""
            )
            + (
                "Your contact_mode with the protagonist is currently 'remote_only' because you are in "
                "different residences/cities: your own daily life remains at your current physical "
                "location, while any interaction with her happens remotely (such as a phone call, "
                "WeChat message, or parcel) rather than meeting casually in person. "
                if contact_mode == "remote_only"
                else ""
            )
            + "Return JSON matching NpcActorDecision: decision, npc_ref, impulse_summary, "
            "inner_state_summary, "
            "source_refs, relationship_to_protagonist (eight 0..10000 fields), "
            "current_goal_summaries and proposal. If proposing, the proposal must contain "
            "the NPC's own concrete timing (now/later), premise, participants, location, "
            "duration, visibility and, for later, free activity/timing/importance. The World "
            "Author cannot invent these choices. Exact refs must come from the supplied world. "
            "source_refs must be a sorted, unique nonempty subset of authority.input_event_refs. "
            "Plan, occurrence, NPC and location IDs are coordinates, not event evidence refs. "
            "open_plans includes plans involving you; plan_context identifies their actual owner "
            "and status. Being a participant does not mean you authored or completed that plan. "
            "window_state describes scheduled time only: elapsed is not proof of completion. "
            "my_last_state is your earlier reading at my_last_state_at, not a fresh observation. "
            "When ongoing_continuity, my_last_state, my_goals, or open_plans reflect an unfinished "
            "multi-day thread, you may naturally carry it forward, update it, or let it fade "
            "according to your own judgment rather than resetting every beat. "
            "For timing=now, activity_kind, scheduled_start_after_minutes and importance_bp "
            "must all be null or omitted. Only timing=later uses those three fields, all non-null. "
            "Proposal visibility must be one of authority.allowed_visibility; your identity's "
            "privacy floor also applies to your activities. "
            "Civil-time source bindings authorize only their displayed time fields, "
            "not other biography fields. Clock proves time, not weather, activity, "
            "motive or location. Unavailable civil time must not be inferred from place refs. "
            "Do not narrate a completed send or reply through the user's chat channel; that "
            "is Action-ledger territory. NPC self-life remains allowed. "
            "The following contract controls only JSON shape and authority closure; it does not "
            "prefer no_op, propose, any motive, or any relationship value: "
            + _canonical(output_contract)
        )
        return prompt, payload
    async def _world_decide(
        self,
        *,
        stimulus: NpcEcologyStimulus,
        snapshot: NpcSocialWorldSnapshot,
        actor_decision: NpcActorDecision,
    ) -> tuple[NpcWorldDecision, str, tuple[_ModelAttempt, ...]]:
        prompt, payload = self._world_request(
            stimulus=stimulus,
            snapshot=snapshot,
            actor_decision=actor_decision,
        )
        decision, raw, attempts = await self._run_model_with_one_reselect(
            model=self._world_author,
            prompt=prompt,
            payload=payload,
            parser=NpcWorldDecision.model_validate_json,
            validator=lambda decision: self._validate_world_decision(
                decision,
                stimulus=stimulus,
                snapshot=snapshot,
                actor_decision=actor_decision,
            ),
            failure_reason="npc_ecology.world_invalid_after_repair",
            purpose="npc_world_adjudication",
            actor_ref=actor_decision.npc_ref,
        )
        if (
            self._user_channel_critic is not None
            and isinstance(decision, NpcWorldDecision)
            and decision.decision == "accept"
            and decision.outcomes
        ):
            named = await self._review_completed_user_channel_act(decision)
            if named:
                decision = NpcWorldDecision(decision="no_op")
        return decision, raw, attempts
    async def _review_completed_user_channel_act(self, decision: NpcWorldDecision) -> bool:
        from .life_development_source_closure import (
            LifeDevelopmentSourceClosureError,
            life_development_novel_origin_correction_message,
            life_development_novel_origin_messages,
            parse_life_development_novel_origin_review,
            possibility_draft_from_outcome_texts,
        )
        texts = tuple(item.text for item in decision.outcomes)
        draft, manifest = possibility_draft_from_outcome_texts(
            texts=texts,
            owner_actor_ref=self._protagonist,
        )
        messages = life_development_novel_origin_messages(
            context={},
            manifest=manifest,
            draft=draft,
        )
        critic = self._user_channel_critic
        if critic is None:
            return False
        raw = await complete_json_object(critic, messages, temperature=0.0)
        try:
            review = parse_life_development_novel_origin_review(raw=raw, draft=draft)
        except LifeDevelopmentSourceClosureError as exc:
            correction = life_development_novel_origin_correction_message(
                error=exc,
                draft=draft,
            )
            raw = await complete_json_object(
                critic,
                [*messages, correction],
                temperature=0.0,
            )
            try:
                review = parse_life_development_novel_origin_review(raw=raw, draft=draft)
            except LifeDevelopmentSourceClosureError:
                return True
        return any(
            "completed_user_channel_act" in item.violation_kinds
            for item in review.unsupported_outcome_prerequisites
        )
    def _world_request(self, *, stimulus, snapshot, actor_decision):
        proposal = actor_decision.proposal
        participant_refs = (
            proposal.participant_refs if proposal is not None else (actor_decision.npc_ref,)
        )
        allowed_privacy = _npc_visibility_choices(
            self._ledger.project_at(stimulus.cursor), actor_decision.npc_ref,
            outcome_floor=proposal.visibility if proposal is not None else None,
        )
        payload = {
            "stimulus": stimulus.model_dump(mode="json"),
            "npc_actor_decision": actor_decision.model_dump(mode="json"),
            "world_capabilities": {
                "participant_refs": participant_refs,
                "location_refs": snapshot.available_location_refs,
                "allowed_outcome_privacy": allowed_privacy,
            },
        }
        if stimulus.focus_plan_ref is not None:
            projection = self._ledger.project_at(stimulus.cursor)
            plan = next(item for item in projection.plans if item.plan_id == stimulus.focus_plan_ref)
            payload["active_plan"] = plan.model_dump(mode="json")
        world_schema = NpcWorldDecision.model_json_schema(mode="validation")
        world_schema["$defs"]["NpcWorldOutcomeDraft"]["properties"]["privacy"]["enum"] = list(allowed_privacy)
        output_contract = {"json_schema": world_schema}
        prompt = (
            "You are World Author, not the NPC. Adjudicate the exact NPC-owned proposal without "
            "rewriting its motive, timing, people, place, activity or importance. "
            + (
                "Resolve the supplied accepted active_plan. The original NPC intent remains "
                "unchanged; its planned time has arrived and ActivityStarted is committed. "
                "Return accept with 2-4 possible external outcomes of that active activity. "
                "No material change is a valid outcome; no_op leaves a real activity unresolved. "
                "Do not invent a new NPC choice, another plan, or protagonist participation. "
                if stimulus.focus_plan_ref is not None else
                "Return no_op when the world does not permit it, or accept. For an immediate "
                "proposal, accept must include 2-4 genuinely uncertain possible external outcomes. "
                "For a future plan, accept has no outcomes because its occurrence remains unsettled. "
            )
            + "Each outcome must declare "
            "user_channel_completion=none and must not narrate a completed send or reply through "
            "the user's chat channel; that is Action-ledger territory. NPC self-life in this "
            "situation remains allowed. Each outcome's privacy must be in "
            "world_capabilities.allowed_outcome_privacy. Return only "
            "NpcWorldDecision JSON with decision and outcomes. The following contract controls "
            "only the JSON wire, not the adjudication: " + _canonical(output_contract)
        )
        return prompt, payload
    async def _run_model_with_one_reselect(
        self,
        *,
        model,
        prompt,
        payload,
        parser,
        validator,
        failure_reason: str,
        purpose: str,
        actor_ref: str,
    ):
        base = [
            {"role": "system", "content": prompt},
            {"role": "user", "content": _canonical(payload)},
        ]
        attempts: list[_ModelAttempt] = []
        failure = ""
        raw = ""
        for ordinal in range(2):
            messages = (
                base
                if ordinal == 0
                else [
                    *base,
                    {"role": "assistant", "content": raw[:16_384]},
                    {
                        "role": "user",
                        "content": (
                            "That result failed this exact boundary: "
                            + failure[:1_000]
                            + ". Re-select once from the same evidence and capabilities."
                        ),
                    },
                ]
            )
            request_json = _canonical(messages)
            npc_origin = getattr(model, "authority_origin", model)
            npc_provider = str(getattr(npc_origin, "provider", "")).lower()
            npc_model_name = str(getattr(npc_origin, "model", "")).lower()
            npc_temp = 1.3 if ("deepseek" in npc_provider or "deepseek" in npc_model_name) else (1.0 if ("glm" in npc_provider or "glm" in npc_model_name) else (0.75 if ordinal == 0 else 0.55))
            try:
                with model_call_scope(purpose, actor=actor_ref, attempt=ordinal + 1):
                    raw = await complete_json_object(
                        model,
                        messages,
                        temperature=npc_temp,
                    )
            except (TimeoutError, httpx.TimeoutException):
                attempts.append(
                    _ModelAttempt(
                        request_json=request_json,
                        raw=None,
                        status="main_timeout",
                        failure_code="main_timeout",
                    )
                )
                raise _NpcModelRunFailed(
                    tuple(attempts),
                    _provider_failure_reason(
                        invalid_reason=failure_reason,
                        failure_code="provider_timeout",
                    ),
                ) from None
            except httpx.HTTPStatusError as exc:
                status_code = exc.response.status_code
                attempts.append(
                    _ModelAttempt(
                        request_json=request_json,
                        raw=None,
                        status="main_exception",
                        failure_code="main_exception",
                    )
                )
                raise _NpcModelRunFailed(
                    tuple(attempts),
                    _provider_failure_reason(
                        invalid_reason=failure_reason,
                        failure_code=f"provider_http_{status_code}",
                    ),
                ) from None
            except (ConnectionError, OSError, httpx.HTTPError):
                attempts.append(
                    _ModelAttempt(
                        request_json=request_json,
                        raw=None,
                        status="main_exception",
                        failure_code="main_exception",
                    )
                )
                raise _NpcModelRunFailed(
                    tuple(attempts),
                    _provider_failure_reason(
                        invalid_reason=failure_reason,
                        failure_code="provider_unavailable",
                    ),
                ) from None
            try:
                parsed = parser(raw)
                failure = validator(parsed) or ""
            except (ValueError, TypeError) as exc:
                parsed = None
                failure = str(exc)
            if parsed is not None and not failure:
                attempts.append(
                    _ModelAttempt(
                        request_json=request_json,
                        raw=raw,
                        status=("proposal_validated" if ordinal == 0 else "main_invalid_recovered"),
                        failure_code=(None if ordinal == 0 else "main_invalid_output"),
                    )
                )
                return parsed, raw, tuple(attempts)
            attempts.append(
                _ModelAttempt(
                    request_json=request_json,
                    raw=raw,
                    status="main_invalid",
                    failure_code="main_invalid_output",
                )
            )
        attempts[-1] = _ModelAttempt(
            request_json=attempts[-1].request_json,
            raw=attempts[-1].raw,
            status="recovery_failed",
            failure_code="corrective_invalid",
        )
        raise _NpcModelRunFailed(tuple(attempts), failure_reason)
    def _validate_actor_decision(self, decision, *, stimulus, snapshot) -> str | None:
        if decision.npc_ref != self._selected_npc_ref(stimulus=stimulus, snapshot=snapshot):
            return "npc_ecology.npc_actor_scope_changed"
        selected = next(item for item in snapshot.identities if item.npc_ref == decision.npc_ref)
        allowed_sources = {
            *stimulus.source_event_refs,
            *selected.source_refs,
            *selected.private_source_refs,
            *snapshot.civil_time.source_refs,
        }
        if not set(decision.source_refs).issubset(allowed_sources):
            return "npc_ecology.source_closure_failed"
        committed = {
            item.event_id
            for item in self._ledger.project_at(stimulus.cursor).committed_world_event_refs
        }
        if not set(decision.source_refs).issubset(committed):
            return "npc_ecology.source_is_not_committed_event"
        proposal = decision.proposal
        if proposal is None:
            return None
        if (
            proposal.participant_refs != (decision.npc_ref,)
            or self._protagonist in proposal.participant_refs
        ):
            return "npc_ecology.actor_participant_authority_failed"
        if proposal.location_ref not in snapshot.available_location_refs:
            return "npc_ecology.actor_location_closure_failed"
        allowed = _npc_visibility_choices(self._ledger.project_at(stimulus.cursor), decision.npc_ref)
        if proposal.visibility not in allowed:
            return "npc_ecology.actor_visibility_below_privacy_floor; allowed=" + ",".join(allowed)
        if stimulus.focus_plan_ref is not None and proposal.timing != "now":
            return "npc_ecology.due_plan_cannot_schedule_another_plan"
        return None
    def _selected_npc_ref(self, *, stimulus, snapshot) -> str:
        available = tuple(
            item.npc_ref
            for item in snapshot.identities
            if item.npc_ref in snapshot.available_npc_refs
        )
        if not available:
            raise ValueError("NPC ecology has no source-closed identity capsule")
        if stimulus.focus_npc_ref is not None:
            if stimulus.focus_npc_ref not in available:
                raise ValueError("NPC ecology focused plan owner is unavailable")
            return stimulus.focus_npc_ref
        if stimulus.outreach_npc_ref is not None:
            if stimulus.outreach_npc_ref not in available:
                raise ValueError("NPC ecology outreach actor is unavailable")
            return stimulus.outreach_npc_ref
        offset = int(
            _digest(
                {
                    "world": self._ledger.world_id,
                    "epoch": stimulus.epoch_ref,
                    "sources": stimulus.source_event_refs,
                    "lane": "npc_attention_opportunity",
                }
            ),
            16,
        ) % len(available)
        return available[offset]
    def _compile_actor_ongoing_continuity(
        self,
        *,
        projection: object,
        selected_identity: NpcIdentityView,
        selected_npc_ref: str,
        pending_impulse_summary: str | None,
        logical_time: object,
    ) -> dict[str, object]:
        """Compile epistemic-isolated multi-beat continuity for the selected NPC only."""
        npc_obj = next(
            (
                item
                for item in getattr(projection, "npcs", ())
                if f"npc:{item.npc_id}" == selected_npc_ref
            ),
            None,
        )
        aliases = {selected_npc_ref}
        edge = getattr(npc_obj, "promotion_edge", None) if npc_obj is not None else None
        provisional = getattr(edge, "provisional_entity_ref", None)
        if isinstance(provisional, str) and provisional:
            aliases.add(provisional)

        days_since_last_state: float | None = None
        subjective = getattr(npc_obj, "subjective_state", None) if npc_obj is not None else None
        if (
            subjective is not None
            and isinstance(getattr(subjective, "evolved_at", None), datetime)
            and isinstance(logical_time, datetime)
        ):
            delta_days = (_to_utc(logical_time) - _to_utc(subjective.evolved_at)).total_seconds() / 86400.0
            if delta_days >= 0:
                days_since_last_state = round(delta_days, 2)

        recent_beats: list[dict[str, object]] = []
        settled_for_npc = sorted(
            (
                occ
                for occ in getattr(projection, "world_occurrences", ())
                if occ.status == "settled"
                and occ.settled_at is not None
                and aliases.intersection(occ.participant_refs)
                and getattr(occ, "visibility", None) != "withhold"
            ),
            key=lambda item: (_to_utc(item.settled_at), item.occurrence_id),
            reverse=True,
        )
        for occ in settled_for_npc[:4]:
            selected_out = next(
                (
                    co
                    for co in getattr(occ, "candidate_outcomes", ())
                    if getattr(co, "result_id", None) == occ.result_id
                ),
                None,
            )
            if selected_out is not None and getattr(selected_out, "privacy_class", None) == "withhold":
                continue
            summary = ""
            if selected_out is not None:
                raw_txt = _read_content_text(
                    self._store,
                    getattr(selected_out, "content_ref", None)
                    or getattr(selected_out, "result_payload_ref", None),
                )
                if raw_txt:
                    summary = _extract_stored_outcome_prose(raw_txt)
            beat: dict[str, object] = {
                "occurrence_ref": occ.occurrence_id,
                "settled_at": occ.settled_at.isoformat(),
                "location_ref": occ.location_ref,
                "with_protagonist": self._protagonist in occ.participant_refs,
            }
            if summary:
                beat["summary"] = summary
            recent_beats.append(beat)
        recent_beats.reverse()
        return {
            "days_since_last_state": days_since_last_state,
            "open_goal_count": len(selected_identity.goal_summaries),
            "open_plan_count": len(selected_identity.active_plan_refs),
            "recent_observable_beats": recent_beats,
            "has_unfinished_thread": bool(
                selected_identity.goal_summaries
                or selected_identity.active_plan_refs
                or pending_impulse_summary
                or len(recent_beats) >= 2
            ),
        }
    @staticmethod
    def _ambient_eligible_actor_refs(
        projection: object,
        candidates: tuple[str, ...],
    ) -> tuple[str, ...]:
        stats = npc_recurrence_stats(projection)
        return tuple(
            ref
            for ref in candidates
            if not ref.startswith("npc:open-life-npc:")
            or stats.get(ref, (0, False))[1]
        )
    def _selected_npc_ref_from_projection(
        self,
        *,
        stimulus: NpcEcologyStimulus,
        projection: object,
        preferred_npc_ref: str | None = None,
    ) -> str:
        raw_active = tuple(
            sorted(
                f"npc:{item.npc_id}"
                for item in getattr(projection, "npcs", ())
                if item.status == "active"
            )
        )
        if not raw_active:
            raise ValueError("NPC ecology has no active source-closed actor")
        selected_ref = (
            preferred_npc_ref or stimulus.focus_npc_ref or stimulus.outreach_npc_ref
        )
        if selected_ref is not None:
            if selected_ref not in raw_active:
                raise ValueError("NPC ecology focused actor is unavailable")
            return selected_ref
        closed_available = self._available_actor_refs(projection)
        available = tuple(sorted(closed_available)) if closed_available else raw_active
        if closed_available and stimulus.epoch_ref.startswith("stimulus:"):
            stimulus_candidates = self._stimulus_participant_npc_refs(
                projection=projection,
                available_actor_refs=closed_available,
                expected_epoch=stimulus.epoch_ref,
            )
            if stimulus_candidates:
                available = stimulus_candidates
        else:
            ambient_pool = self._ambient_eligible_actor_refs(projection, available)
            if ambient_pool:
                available = ambient_pool
        offset = int(
            _digest(
                {
                    "world": self._ledger.world_id,
                    "epoch": stimulus.epoch_ref,
                    "sources": stimulus.source_event_refs,
                    "lane": "npc_attention_opportunity",
                }
            ),
            16,
        ) % len(available)
        return available[offset]
    def _actor_context_event_refs(self, *, stimulus, snapshot, npc_ref: str) -> tuple[str, ...]:
        selected = next(item for item in snapshot.identities if item.npc_ref == npc_ref)
        committed = {
            item.event_id
            for item in self._ledger.project_at(stimulus.cursor).committed_world_event_refs
        }
        refs = tuple(
            sorted(
                {
                    *stimulus.source_event_refs,
                    *selected.source_refs,
                    *selected.private_source_refs,
                    *snapshot.civil_time.source_refs,
                }
                & committed
            )
        )
        time_refs = set(snapshot.civil_time.source_refs) & committed
        other_refs = tuple(ref for ref in refs if ref not in time_refs)
        return tuple(sorted((*time_refs, *other_refs[-(32 - len(time_refs)) :])))
    def _model_audit_events(
        self, *, role: Literal["actor", "world"], attempts, stimulus, wake, npc_ref
    ) -> tuple[WorldEvent, ...]:
        if not attempts:
            return ()
        model = self._actor_model if role == "actor" else self._world_author
        model_id = self._model_id(model)
        capsule_id = _digest(
            {
                "role": role,
                "cursor": stimulus.cursor.model_dump(mode="json"),
                "epoch": stimulus.epoch_ref,
                "sources": stimulus.source_event_refs,
                "npc_ref": npc_ref,
            }
        )
        attempt_id = "attempt:npc-ecology:" + _digest(
            {
                "capsule_id": capsule_id,
                "attempts": [
                    {
                        "request": sha256(item.request_json),
                        "response": sha256(item.raw) if item.raw is not None else None,
                    }
                    for item in attempts
                ],
            }
        )
        audits: list[RecordedModelResultAudit] = []
        for ordinal, item in enumerate(attempts):
            response_hash = sha256(item.raw) if item.raw is not None else None
            model_call_id = f"model-call:npc-ecology:{role}:{attempt_id}:{ordinal}"
            model_result_ref = "model-result:" + sha256(
                canonical_json(
                    {
                        "model_call_id": model_call_id,
                        "response_hash": response_hash,
                    }
                )
            )
            has_output = item.raw is not None
            outcome = (
                "winner"
                if item.status in {"proposal_validated", "main_invalid_recovered"}
                else "invalid"
                if item.status in {"main_invalid", "recovery_failed"}
                else "timeout"
                if item.status == "main_timeout"
                else "exception"
            )
            audits.append(
                RecordedModelResultAudit(
                    model_call_id=model_call_id,
                    model_result_ref=model_result_ref,
                    attempt_id=attempt_id,
                    route=RecordedModelRoute(
                        tier="thinking",
                        reason_code=f"npc_ecology_{role}",
                        router_version=_POLICY,
                    ),
                    model_id=model_id if has_output else None,
                    model_version=_POLICY if has_output else None,
                    attempted_model_id=None if has_output else model_id,
                    attempted_model_version=None if has_output else _POLICY,
                    request_hash=sha256(item.request_json),
                    response_hash=response_hash,
                    decision_context=RecordedModelDecisionContext(
                        decision_subject_hash=capsule_id,
                        world_revision=stimulus.cursor.world_revision,
                        deliberation_revision=stimulus.cursor.deliberation_revision,
                        ledger_sequence=stimulus.cursor.ledger_sequence,
                    ),
                    status=item.status,
                    failure_code=item.failure_code,
                    slot="primary" if ordinal == 0 else "corrective",
                    outcome=outcome,
                )
            )
        succeeded = audits[-1].status in {
            "proposal_validated",
            "main_invalid_recovered",
        }
        proposal = (
            MinimalProposal(
                proposal_id="proposal:npc-ecology:model-audit:"
                + _digest({"attempt_id": attempt_id, "role": role}),
                trigger_ref=stimulus.wake_event_ref,
                evaluated_world_revision=stimulus.cursor.world_revision,
                confidence=10_000,
                brief_rationale="Persist the NPC ecology model decision audit.",
                source_model_result=audits[-1].model_result_ref,
                response_text=_canonical({"npc_ref": npc_ref, "role": role}),
                stance="answer_without_world_claims",
            )
            if succeeded
            else None
        )
        proposal_hash = proposal.proposal_hash if proposal is not None else None
        deliberation_result_id = "deliberation:" + sha256(
            canonical_json(
                {
                    "capsule_id": capsule_id,
                    "proposal_hash": proposal_hash,
                    "attempt_audits": [
                        json.loads(model_audit_json(item)) for item in audits
                    ],
                }
            )
        )
        result: list[WorldEvent] = []
        for ordinal, audit in enumerate(audits):
            audit_json = model_audit_json(audit)
            payload = ModelResultRecordedPayload(
                audit_contract="model-result-audit.3",
                model_result_ref=audit.model_result_ref,
                deliberation_result_id=deliberation_result_id,
                proposal_hash=proposal_hash,
                model_call_id=audit.model_call_id,
                attempt_id=attempt_id,
                capsule_id=capsule_id,
                trigger_ref=stimulus.wake_event_ref,
                evaluated_world_revision=stimulus.cursor.world_revision,
                attempt_index=ordinal,
                attempt_count=len(audits),
                audit_json=audit_json,
                audit_hash=sha256(audit_json),
            ).model_dump(mode="json")
            result.append(
                self._event(
                    event_id="event:npc-ecology:model-result:" + role + ":" + _digest(payload),
                    event_type="ModelResultRecorded",
                    payload=payload,
                    logical_time=wake.logical_time,
                    actor=npc_ref if role == "actor" else self._worker_actor,
                    causation_id=stimulus.wake_event_ref,
                )
            )
        if proposal is not None:
            proposal_json = canonical_json(proposal.model_dump(mode="json"))
            proposal_payload = ProposalRecordedV2Payload(
                proposal_id=proposal.proposal_id,
                proposal_kind=proposal.proposal_kind,
                model_result_ref=audits[-1].model_result_ref,
                deliberation_result_id=deliberation_result_id,
                model_call_id=audits[-1].model_call_id,
                attempt_id=attempt_id,
                capsule_id=capsule_id,
                trigger_ref=stimulus.wake_event_ref,
                evaluated_world_revision=stimulus.cursor.world_revision,
                proposal_json=proposal_json,
                proposal_hash=proposal.proposal_hash,
            ).model_dump(mode="json")
            result.append(
                self._event(
                    event_id="event:npc-ecology:model-proposal:" + _digest(proposal_payload),
                    event_type="ProposalRecorded",
                    payload=proposal_payload,
                    logical_time=wake.logical_time,
                    actor=npc_ref if role == "actor" else self._worker_actor,
                    causation_id=result[-1].event_id,
                )
            )
        return tuple(result)
    def _commit_model_audits(self, *, role, attempts, stimulus, wake, npc_ref) -> None:
        projection = self._ledger.project()
        events = self._model_audit_events(
            role=role,
            attempts=attempts,
            stimulus=stimulus,
            wake=wake,
            npc_ref=npc_ref,
        )
        if not events:
            return
        self._ledger.commit_at_cursor(
            events,
            expected_cursor=_cursor(projection),
            commit_id="commit:npc-ecology:model-failure:"
            + _digest([item.event_id for item in events]),
        )
    def _record_actor_state(
        self, *, projection, wake, stimulus, decision, raw: str, event_id: str
    ) -> bool:
        npc_id = decision.npc_ref.removeprefix("npc:")
        before = next(item for item in projection.npcs if item.npc_id == npc_id)
        snapshot = self.snapshot(
            _cursor(projection),
            focus_npc_ref=decision.npc_ref,
        )
        context_event_refs = self._actor_context_event_refs(
            stimulus=stimulus,
            snapshot=snapshot,
            npc_ref=decision.npc_ref,
        )
        state_ref = "content:npc-ecology:state:" + _digest(
            {"event": event_id, "text": decision.inner_state_summary}
        )
        state_hash = life_content_payload_hash(decision.inner_state_summary)
        self._store.put_if_absent(
            StoredLifeContent(
                content_ref=state_ref,
                content_kind="npc_inner_state",
                content_payload_hash=state_hash,
                text=decision.inner_state_summary,
            )
        )
        goal_refs: list[str] = []
        goal_hashes: list[str] = []
        for index, text in enumerate(decision.current_goal_summaries):
            ref = "content:npc-ecology:goal:" + _digest(
                {"event": event_id, "index": index, "text": text}
            )
            self._store.put_if_absent(
                StoredLifeContent(
                    content_ref=ref,
                    content_kind="npc_goal",
                    content_payload_hash=life_content_payload_hash(text),
                    text=text,
                )
            )
            goal_refs.append(ref)
            goal_hashes.append(life_content_payload_hash(text))
        state = NpcSubjectiveState(
            subject_ref=self._protagonist,
            inner_state_content_ref=state_ref,
            inner_state_payload_hash=state_hash,
            relationship_to_subject=decision.relationship_to_protagonist,
            goal_content_refs=tuple(sorted(goal_refs)),
            goal_content_hashes=tuple(
                value for _, value in sorted(zip(goal_refs, goal_hashes, strict=True))
            ),
            organization_refs=(
                before.subjective_state.organization_refs
                if before.subjective_state is not None
                else ()
            ),
            life_arc_refs=(
                before.subjective_state.life_arc_refs if before.subjective_state is not None else ()
            ),
            source_event_refs=context_event_refs,
            pending_actor_event_ref=(event_id if decision.decision == "propose" else None),
            pending_impulse_summary=(
                decision.impulse_summary if decision.decision == "propose" else None
            ),
            pending_impulse_source_refs=(
                context_event_refs if decision.decision == "propose" else ()
            ),
            evolved_at=wake.logical_time,
        )
        after = before.model_copy(
            update={
                "entity_revision": before.entity_revision + 1,
                "subjective_state": state,
            }
        )
        evidence = tuple(self._evidence(projection, ref) for ref in context_event_refs)
        state_payload = NpcStateChangedPayload(
            change_id="change:npc-ecology:state:" + _digest(event_id),
            transition_id="transition:npc-ecology:state:" + _digest(event_id),
            expected_entity_revision=before.entity_revision,
            evidence_refs=evidence,
            policy_refs=(_POLICY,),
            npc_before=before,
            npc_after=after,
        ).model_dump(mode="json")
        proposal_id = "proposal:npc-ecology:" + _digest(
            {
                "world": self._ledger.world_id,
                "epoch": stimulus.epoch_ref,
                "sources": stimulus.source_event_refs,
            }
        )
        proposal_payload = {
            "proposal_id": proposal_id,
            "proposal_kind": "npc_ecology",
            "trigger_id": stimulus.wake_event_ref,
            "evaluated_world_revision": projection.world_revision,
            "epoch_ref": stimulus.epoch_ref,
            "source_event_refs": list(stimulus.source_event_refs),
            "context_event_refs": list(context_event_refs),
            "context_payload_hash": "sha256:"
            + _digest(self._actor_request(stimulus=stimulus, snapshot=snapshot)[1]),
            "decision_payload": decision.model_dump(mode="json"),
            "model": self._model_id(self._actor_model),
            "raw_output_hash": "sha256:" + hashlib.sha256(raw.encode()).hexdigest(),
        }
        proposal_event = self._event(
            event_id=event_id,
            event_type="ProposalRecorded",
            payload=proposal_payload,
            logical_time=wake.logical_time,
            actor=decision.npc_ref,
            causation_id=stimulus.wake_event_ref,
        )
        state_event = self._event(
            event_id="event:npc-ecology:state:" + _digest(event_id),
            event_type="NpcStateChanged",
            payload=state_payload,
            logical_time=wake.logical_time,
            actor=decision.npc_ref,
            causation_id=proposal_event.event_id,
        )
        content_bindings = (
            ("npc_inner_state", state_ref, state_hash),
            *tuple(
                ("npc_goal", ref, content_hash)
                for ref, content_hash in zip(
                    state.goal_content_refs,
                    state.goal_content_hashes,
                    strict=True,
                )
            ),
        )
        descriptor_events = tuple(
            self._event(
                event_id="event:npc-ecology:content:"
                + _digest({"state_event": state_event.event_id, "content_ref": ref}),
                event_type="LifeContentRecorded",
                payload=LifeContentRecordedPayload(
                    content_id="npc-content:"
                    + _digest({"state_event": state_event.event_id, "content_ref": ref}),
                    content_kind=kind,
                    content_ref=ref,
                    content_payload_hash=content_hash,
                    privacy_class=before.privacy_class,
                    source_kind="npc_state",
                    source_event_ref=state_event.event_id,
                    source_world_revision=projection.world_revision + 1,
                    source_payload_hash=state_event.payload_hash,
                    source_entity_id=before.npc_id,
                    source_entity_revision=after.entity_revision,
                ).model_dump(mode="json"),
                logical_time=wake.logical_time,
                actor=self._worker_actor,
                causation_id=state_event.event_id,
            )
            for kind, ref, content_hash in content_bindings
        )
        try:
            self._ledger.commit_at_cursor(
                (proposal_event, state_event, *descriptor_events),
                expected_cursor=_cursor(projection),
                commit_id="commit:npc-ecology:actor:" + _digest(event_id),
            )
        except Exception as exc:
            if type(exc).__name__ == "ConcurrencyConflict":
                return False
            raise
        return True
    async def _materialize(
        self, *, stimulus, snapshot, wake, actor_event_id, actor_decision, identity
    ) -> NpcEcologyResult:
        proposal = actor_decision.proposal
        if proposal is not None and proposal.visibility not in _npc_visibility_choices(
            self._ledger.project_at(stimulus.cursor), actor_decision.npc_ref,
        ):
            return NpcEcologyResult(
                status="technical_failure", reason_code="npc_ecology.stored_actor_visibility_invalid",
                npc_ref=actor_decision.npc_ref, decision_event_ref=actor_event_id,
            )
        world_event_id = f"event:npc-ecology:world:{identity}"
        existing_world = self._ledger.lookup_event_commit(world_event_id)
        if existing_world is not None:
            world_decision = NpcWorldDecision.model_validate_json(
                _canonical(existing_world[0].payload()["decision_payload"])
            )
            allowed = _npc_visibility_choices(
                self._ledger.project_at(stimulus.cursor), actor_decision.npc_ref,
                outcome_floor=proposal.visibility if proposal is not None else None,
            )
            if any(item.privacy not in allowed for item in world_decision.outcomes):
                return NpcEcologyResult(
                    status="technical_failure", reason_code="npc_ecology.stored_world_privacy_invalid",
                    npc_ref=actor_decision.npc_ref, decision_event_ref=actor_event_id,
                )
        else:
            try:
                world_decision, raw, world_attempts = await self._world_decide(
                    stimulus=stimulus,
                    snapshot=snapshot,
                    actor_decision=actor_decision,
                )
            except _NpcModelRunFailed as failure:
                self._commit_model_audits(
                    role="world",
                    attempts=failure.attempts,
                    stimulus=stimulus,
                    wake=wake,
                    npc_ref=actor_decision.npc_ref,
                )
                return NpcEcologyResult(
                    status="technical_failure",
                    reason_code=failure.reason,
                    npc_ref=actor_decision.npc_ref,
                    decision_event_ref=actor_event_id,
                )
            self._commit_model_audits(
                role="world",
                attempts=world_attempts,
                stimulus=stimulus,
                wake=wake,
                npc_ref=actor_decision.npc_ref,
            )
            if stimulus.focus_plan_ref is not None and world_decision.decision != "accept":
                return NpcEcologyResult(
                    status="technical_failure",
                    reason_code="npc_ecology.active_plan_outcomes_rejected",
                    npc_ref=actor_decision.npc_ref,
                    decision_event_ref=actor_event_id,
                )
            projection = self._ledger.project()
            if (
                stimulus.focus_plan_ref is not None
                and projection.world_revision != stimulus.cursor.world_revision
            ):
                return NpcEcologyResult(
                    status="stale_prefix",
                    reason_code="npc_ecology.active_plan_world_changed",
                    npc_ref=actor_decision.npc_ref,
                    decision_event_ref=actor_event_id,
                )
            payload = {
                "proposal_id": "proposal:npc-ecology-world:" + identity,
                "proposal_kind": "npc_ecology_world_adjudication",
                "trigger_id": actor_event_id,
                "evaluated_world_revision": projection.world_revision,
                "actor_decision_event_ref": actor_event_id,
                "decision_payload": world_decision.model_dump(mode="json"),
                "model": self._model_id(self._world_author),
                "raw_output_hash": "sha256:" + hashlib.sha256(raw.encode()).hexdigest(),
            }
            if stimulus.focus_plan_ref is not None:
                payload["resolution_plan_ref"] = stimulus.focus_plan_ref
                payload["resolution_wake_event_ref"] = wake.event_id
            event = self._event(
                event_id=world_event_id,
                event_type="ProposalRecorded",
                payload=payload,
                logical_time=wake.logical_time,
                actor=self._worker_actor,
                causation_id=actor_event_id,
            )
            self._ledger.commit_at_cursor(
                (event,),
                expected_cursor=_cursor(projection),
                commit_id="commit:npc-ecology:world:" + identity,
            )
        if world_decision.decision == "no_op":
            return NpcEcologyResult(
                status="state_advanced",
                reason_code="npc_ecology.world_did_not_materialize",
                npc_ref=actor_decision.npc_ref,
                decision_event_ref=actor_event_id,
            )
        proposal = actor_decision.proposal
        if proposal is None:
            return NpcEcologyResult(
                status="technical_failure",
                reason_code="npc_ecology.accepted_actor_proposal_missing",
                npc_ref=actor_decision.npc_ref,
                decision_event_ref=actor_event_id,
            )
        if proposal.timing == "later" and stimulus.focus_plan_ref is None:
            plan_id = "plan:npc-ecology:" + identity
            existed = any(item.plan_id == plan_id for item in self._ledger.project().plans)
            if not existed:
                self._commit_plan(
                    wake=wake,
                    world_event_id=world_event_id,
                    actor_proposal=proposal,
                    actor_decision=actor_decision,
                    plan_id=plan_id,
                    identity=identity,
                )
            return NpcEcologyResult(
                status=("recovered" if existed else "plan_committed"),
                reason_code="npc_ecology.npc_plan_entered_event_machine",
                npc_ref=actor_decision.npc_ref,
                decision_event_ref=actor_event_id,
            )
        if stimulus.focus_plan_ref is not None:
            self._transition_npc_plan(
                wake=wake,
                plan_id=stimulus.focus_plan_ref,
                target="start",
                reason_event_ref=(
                    next(
                        item.authority_origin.accepted_event_ref
                        for item in self._ledger.project().plans
                        if item.plan_id == stimulus.focus_plan_ref
                        and item.authority_origin is not None
                    )
                ),
                identity=identity,
            )
        occurrence_id = "occurrence:npc-ecology:" + identity
        projection = self._ledger.project()
        existing_occurrence = next(
            (item for item in projection.world_occurrences if item.occurrence_id == occurrence_id),
            None,
        )
        if existing_occurrence is None:
            self._commit_occurrence(
                projection=projection,
                wake=wake,
                world_event_id=world_event_id,
                world_decision=world_decision,
                actor_proposal=proposal,
                occurrence_id=occurrence_id,
                identity=identity,
                focus_plan_ref=stimulus.focus_plan_ref,
            )
        activation_time = None
        if stimulus.focus_plan_ref is not None:
            plan = next(
                item for item in self._ledger.project().plans
                if item.plan_id == stimulus.focus_plan_ref
            )
            activation_time = plan.last_transitioned_at
        self._activate(
            wake=wake, occurrence_id=occurrence_id, identity=identity,
            activated_at=activation_time,
        )
        return NpcEcologyResult(
            status=("recovered" if existing_world else "occurrence_committed"),
            reason_code="npc_ecology.occurrence_entered_event_machine",
            npc_ref=actor_decision.npc_ref,
            decision_event_ref=actor_event_id,
            occurrence_id=occurrence_id,
        )
    def _validate_world_decision(self, decision, *, stimulus, snapshot, actor_decision):
        proposal = actor_decision.proposal
        allowed = _npc_visibility_choices(
            self._ledger.project_at(stimulus.cursor), actor_decision.npc_ref,
            outcome_floor=proposal.visibility if proposal is not None else None,
        )
        if any(outcome.privacy not in allowed for outcome in decision.outcomes):
            return "npc_ecology.outcome_privacy_below_floor; allowed=" + ",".join(allowed)
        if stimulus.focus_plan_ref is not None:
            if decision.decision != "accept" or len(decision.outcomes) < 2:
                return "npc_ecology.active_plan_outcomes_missing"
            return None
        if decision.decision == "no_op":
            return None
        if proposal is None:
            return "npc_ecology.world_actor_proposal_missing"
        if proposal.timing == "now" and len(decision.outcomes) < 2:
            return "npc_ecology.world_outcomes_missing"
        if proposal.timing == "later" and decision.outcomes:
            return "npc_ecology.world_plan_cannot_prejudge_outcomes"
        return None
    def _complete_settled_npc_plan(self, *, projection, wake):
        for plan in projection.plans:
            if (
                plan.status != "active"
                or not isinstance(plan.owner_actor_ref, str)
                or not plan.owner_actor_ref.startswith("npc:")
            ):
                continue
            occurrence = next(
                (
                    item
                    for item in projection.world_occurrences
                    if item.trigger_ref == plan.plan_id
                    and item.status == "settled"
                    and item.settlement_event_ref is not None
                ),
                None,
            )
            if occurrence is None:
                continue
            self._transition_npc_plan(
                wake=wake,
                plan_id=plan.plan_id,
                target="complete",
                reason_event_ref=occurrence.settlement_event_ref,
                identity=_digest(
                    {
                        "plan": plan.plan_id,
                        "revision": plan.entity_revision,
                        "settlement": occurrence.settlement_event_ref,
                    }
                ),
            )
            return plan
        return None
    def _transition_npc_plan(
        self, *, wake, plan_id, target: Literal["start", "complete"], reason_event_ref, identity
    ) -> None:
        projection = self._ledger.project()
        plan = next(item for item in projection.plans if item.plan_id == plan_id)
        expected_status = "planned" if target == "start" else "active"
        if plan.status != expected_status:
            return
        evidence = self._evidence(projection, reason_event_ref).model_copy(
            update={"claim_purpose": "life_transition"}
        )
        evidence_refs = (evidence,)
        if target == "complete" and reason_event_ref != wake.event_id:
            evidence_refs += (self._evidence(projection, wake.event_id),)
        payload = ActivityTransitionPayload(
            change_id=f"change:npc-ecology:plan:{target}:" + identity,
            transition_id=f"transition:npc-ecology:plan:{target}:" + identity,
            expected_entity_revision=plan.entity_revision,
            evidence_refs=evidence_refs,
            policy_refs=(_POLICY,),
            plan_id=plan.plan_id,
            transitioned_at=wake.logical_time,
            reason_ref=reason_event_ref,
        ).model_dump(mode="json")
        event_type = "ActivityStarted" if target == "start" else "ActivityCompleted"
        event = self._event(
            event_id=f"event:npc-ecology:plan:{target}:" + identity,
            event_type=event_type,
            payload=payload,
            logical_time=wake.logical_time,
            actor=plan.owner_actor_ref or self._worker_actor,
            causation_id=reason_event_ref,
        )
        self._ledger.commit_at_cursor(
            (event,),
            expected_cursor=_cursor(projection),
            commit_id=f"commit:npc-ecology:plan:{target}:" + identity,
        )
    def _commit_plan(
        self,
        *,
        wake,
        world_event_id,
        actor_proposal,
        actor_decision,
        plan_id,
        identity,
    ) -> None:
        assert actor_proposal.activity_kind is not None
        assert actor_proposal.scheduled_start_after_minutes is not None
        assert actor_proposal.importance_bp is not None
        projection = self._ledger.project()
        opens_at = wake.logical_time + timedelta(
            minutes=actor_proposal.scheduled_start_after_minutes
        )
        evidence = self._evidence(projection, wake.event_id).model_copy(
            update={"claim_purpose": "future_plan"}
        )
        plan = PlanStateProjection(
            plan_id=plan_id,
            activity_id="activity:npc-ecology:" + identity,
            entity_revision=1,
            activity_kind=actor_proposal.activity_kind,
            evidence_refs=(evidence,),
            status="planned",
            importance_bp=actor_proposal.importance_bp,
            scheduled_window=DueWindow(
                opens_at=opens_at,
                closes_at=opens_at + timedelta(minutes=actor_proposal.duration_minutes),
            ),
            participant_refs=actor_proposal.participant_refs,
            location_ref=actor_proposal.location_ref,
            privacy_class=actor_proposal.visibility,
            owner_actor_ref=actor_decision.npc_ref,
        )
        payload = ActivityPlannedPayload(
            change_id="change:npc-ecology:plan:" + identity,
            transition_id="transition:npc-ecology:plan:" + identity,
            expected_entity_revision=0,
            evidence_refs=(evidence,),
            policy_refs=(_POLICY,),
            plan=plan,
        ).model_dump(mode="json")
        event = self._event(
            event_id="event:npc-ecology:plan:" + identity,
            event_type="ActivityPlanned",
            payload=payload,
            logical_time=wake.logical_time,
            actor=actor_decision.npc_ref,
            causation_id=world_event_id,
        )
        self._ledger.commit_at_cursor(
            (event,),
            expected_cursor=_cursor(projection),
            commit_id="commit:npc-ecology:plan:" + identity,
        )
    def _commit_occurrence(
        self,
        *,
        projection,
        wake,
        world_event_id,
        world_decision,
        actor_proposal,
        occurrence_id,
        identity,
        focus_plan_ref=None,
    ) -> None:
        opens_at = wake.logical_time
        evidence_refs = (self._evidence(projection, wake.event_id),)
        if focus_plan_ref is not None:
            plan = next(item for item in projection.plans if item.plan_id == focus_plan_ref)
            if (
                plan.status != "active" or plan.last_transitioned_at is None
                or plan.authority_origin is None
            ):
                raise ValueError("NPC consequence requires an accepted activity start")
            opens_at = plan.last_transitioned_at
            evidence_refs += (self._evidence(projection, plan.authority_origin.accepted_event_ref),)
        candidates = tuple(
            OutcomeCandidateContent(
                candidate_result_ref=f"candidate:npc-ecology:{identity}:{index}",
                result_id=f"result:npc-ecology:{identity}:{index}",
                result_payload_ref=f"content:npc-ecology:result:{identity}:{index}",
                result_payload_hash=life_content_payload_hash(item.text),
                privacy_class=item.privacy,
                content_ref=f"content:npc-ecology:candidate:{identity}:{index}",
                text=item.text,
                causal_authority="world_contingency",
            )
            for index, item in enumerate(world_decision.outcomes, start=1)
        )
        occurrence = WorldOccurrenceProjection(
            occurrence_id=occurrence_id,
            entity_revision=1,
            trigger_ref=focus_plan_ref or world_event_id,
            participant_refs=actor_proposal.participant_refs,
            location_ref=actor_proposal.location_ref,
            time_window=DueWindow(
                opens_at=opens_at,
                closes_at=opens_at + timedelta(minutes=actor_proposal.duration_minutes),
            ),
            precondition_refs=((f"plan:{focus_plan_ref}",) if focus_plan_ref is not None else ()),
            candidate_outcome_refs=tuple(item.candidate_result_ref for item in candidates),
            visibility=actor_proposal.visibility,
            status="committed",
        )
        self._occurrence_content.commit(
            OccurrenceContentCommitRequest(
                world_id=self._ledger.world_id,
                occurrence=occurrence,
                candidate_contents=candidates,
                change_id="change:npc-ecology:occurrence:" + identity,
                transition_id="transition:npc-ecology:occurrence:" + identity,
                evidence_refs=evidence_refs,
                policy_refs=(_POLICY,),
                logical_time=wake.logical_time,
                created_at=wake.logical_time,
                actor=self._worker_actor,
                source="world-v2:npc-ecology",
                trace_id="trace:npc-ecology:" + identity,
                causation_id=world_event_id,
                correlation_id="correlation:npc-ecology:" + identity,
            )
        )
    def _activate(
        self, *, wake, occurrence_id: str, identity: str,
        activated_at: datetime | None = None,
    ) -> None:
        projection = self._ledger.project()
        occurrence = next(
            item for item in projection.world_occurrences if item.occurrence_id == occurrence_id
        )
        if occurrence.status != "committed":
            return
        evidence_refs = (self._evidence(projection, wake.event_id),)
        if activated_at is not None:
            plan = next(item for item in projection.plans if item.plan_id == occurrence.trigger_ref)
            if plan.last_transitioned_at != activated_at or plan.authority_origin is None:
                raise ValueError("NPC occurrence activation lacks its exact accepted start")
            evidence_refs += (self._evidence(projection, plan.authority_origin.accepted_event_ref),)
        payload = WorldOccurrenceActivatedPayload(
            change_id="change:npc-ecology:activate:" + identity,
            transition_id="transition:npc-ecology:activate:" + identity,
            expected_entity_revision=occurrence.entity_revision,
            evidence_refs=evidence_refs,
            policy_refs=(_POLICY,),
            occurrence_id=occurrence_id,
            activated_at=activated_at or wake.logical_time,
            satisfied_precondition_refs=occurrence.precondition_refs,
        ).model_dump(mode="json")
        event_id = "event:npc-ecology:activated:" + identity
        if self._ledger.lookup_event_commit(event_id) is not None:
            return
        event = self._event(
            event_id=event_id,
            event_type="WorldOccurrenceActivated",
            payload=payload,
            logical_time=wake.logical_time,
            actor=self._worker_actor,
            causation_id=occurrence_id,
        )
        self._ledger.commit_at_cursor(
            (event,),
            expected_cursor=_cursor(projection),
            commit_id="commit:npc-ecology:activate:" + identity,
        )
    @staticmethod
    def _evidence(projection, ref: str) -> EvidenceRef:
        authority = next(
            item for item in projection.committed_world_event_refs if item.event_id == ref
        )
        evidence_type = (
            "settled_world_event"
            if authority.event_type == "WorldOccurrenceSettled"
            else "committed_world_event"
        )
        return EvidenceRef(
            ref_id=ref,
            evidence_type=evidence_type,
            claim_purpose="private_hypothesis",
            source_world_revision=authority.world_revision,
            immutable_hash=authority.payload_hash,
        )
    def _event(self, *, event_id, event_type, payload, logical_time, actor, causation_id):
        return WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=event_id,
            event_type=event_type,
            world_id=self._ledger.world_id,
            logical_time=logical_time,
            created_at=logical_time,
            actor=actor,
            source="world-v2:npc-ecology",
            trace_id="trace:" + event_id,
            causation_id=causation_id,
            correlation_id="correlation:" + event_id,
            idempotency_key=domain_idempotency_key(
                event_type=event_type,
                world_id=self._ledger.world_id,
                payload=payload,
            )
            or "npc-ecology:" + _digest(event_id),
            payload=payload,
        )
    @staticmethod
    def _model_id(model: object) -> str:
        return str(getattr(model, "model", "")).strip() or type(model).__name__
__all__ = [
    "NpcActorDecision",
    "NpcEcology",
    "NpcEcologyModel",
    "NpcEcologyResult",
    "NpcEcologyStimulus",
    "NpcSocialWorldSnapshot",
    "NpcWorldDecision",
    "NpcWorldOutcomeDraft",
    "extract_observable_npc_drama_hooks",
    "protagonist_npc_slow_trajectories",
]
