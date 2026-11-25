from __future__ import annotations
import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
from typing import Literal
from zoneinfo import ZoneInfo
from pydantic import Field, model_validator
from .later_expression_freshness import (
    LATER_REFRESH_CONSIDERATION_PREFIX,
    due_stale_later_actions,
    later_refresh_action_id_matching,
    later_refresh_consideration_id,
    later_refresh_is_terminal,
    later_refresh_process,
)
from .ledger import LedgerPort
from .outreach_impulse_store import (
    AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX,
    AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON,
    AUTHORED_OUTREACH_SOURCE_EVENT_TYPES,
    CharacterOutreachImpulse,
    CharacterOutreachImpulseStore,
    authored_outreach_consideration_id,
    outreach_impulse_store_for_ledger,
)
from .projection_lookup import lookup_all, lookup_first, lookup_last
from .random_authority import RandomAuthority, RandomDrawRecordedPayload
from .response_expectation_view import (
    OPEN_HOPE_OVERNIGHT_END_HOUR,
    expired_expectation_consideration_id,
    is_overnight_local,
    pending_response_expectation,
    unanswered_response_expectations,
)
from .revisit_intention_view import (
    due_commitment_consideration_id,
    due_revisit_consideration_id,
    due_thread_consideration_id,
    revisit_source_plan_id,
    thread_due_schedule_sources,
    unfinished_revisits,
)
from .schema_core import FrozenModel
from .schemas import CommittedWorldEventRef, WorldEvent
_SITUATION_STIMULUS_EVENT_TYPES = frozenset(
    {
        "ActivityStarted",
        "ActivityPaused",
        "ActivityResumed",
        "ActivityCompleted",
        "ActivityAbandoned",
        "WorldOccurrenceActivated",
        "WorldOccurrenceSettled",
        "ExperienceCommitted",
        "ExternalPerceptionRecorded",
        "LifeArcChanged",
        "NpcStatusChanged",
        "AffectEpisodeOpened",
        "AffectEpisodeUpdated",
        "AffectEpisodeResolved",
        "AffectEpisodeSuperseded",
        "RelationshipSignalAccepted",
        "RelationshipSlowVariableAdjusted",
        "ThreadUpdated",
        "ThreadExpired",
        "PrivateCommitmentDue",
        "PrivateCommitmentDeadlineBroken",
    }
)
SITUATION_STIMULUS_EVENT_TYPES = _SITUATION_STIMULUS_EVENT_TYPES
_SITUATION_WINDOW = timedelta(minutes=10)
CARRIED_PERCEPTION_WINDOW = timedelta(minutes=60)
_ACTOR_SCOPED_SITUATION_EVENT_TYPES = frozenset(
    {
        "ActivityStarted",
        "ActivityPaused",
        "ActivityResumed",
        "ActivityCompleted",
        "ActivityAbandoned",
        "WorldOccurrenceActivated",
        "WorldOccurrenceSettled",
        "ExperienceCommitted",
        "ExternalPerceptionRecorded",
        "LifeArcChanged",
        "NpcStatusChanged",
    }
)
_INDEPENDENT_SITUATION_MINT_EVENT_TYPES = frozenset(
    {
        "ActivityCompleted",
        "WorldOccurrenceSettled",
        "ExperienceCommitted",
        "ExternalPerceptionRecorded",
        "LifeArcChanged",
        "AffectEpisodeOpened",
        "AffectEpisodeUpdated",
    }
)
def situation_stimulus_is_observable(
    *, projection, event: WorldEvent, actor_ref: str
) -> bool:
    """Return whether one committed situation event may enter ``actor_ref``'s mind.
    Privacy labels govern later sharing; they do not prove that the protagonist
    witnessed an NPC-owned event.  Actor-scoped sources therefore require an
    exact participation, ownership, or accepted perception binding.  An
    ``ExternalPerceptionRecorded`` event is the disclosure-safe authority for
    something learned indirectly; the private source it summarized is not
    promoted into the protagonist's context.
    """
    if event.event_type not in _SITUATION_STIMULUS_EVENT_TYPES:
        return False
    if event.event_type not in _ACTOR_SCOPED_SITUATION_EVENT_TYPES:
        return True
    payload = event.payload()
    if event.event_type in {"WorldOccurrenceActivated", "WorldOccurrenceSettled"}:
        occurrence_id = payload.get("occurrence_id")
        occurrence = next(
            (
                item
                for item in getattr(projection, "world_occurrences", ())
                if item.occurrence_id == occurrence_id
            ),
            None,
        )
        return occurrence is not None and actor_ref in occurrence.participant_refs
    if event.event_type == "ExperienceCommitted":
        experience = next(
            (
                item
                for item in getattr(projection, "experiences", ())
                if getattr(getattr(item, "origin", None), "accepted_event_ref", None)
                == event.event_id
            ),
            None,
        )
        if experience is not None:
            values = getattr(experience, "values", experience)
            return actor_ref in getattr(values, "participant_refs", ())
        participants = (
            payload.get("experience", {}).get("values", {}).get("participant_refs", ())
            if isinstance(payload.get("experience"), dict)
            else ()
        )
        return actor_ref in participants
    if event.event_type == "ExternalPerceptionRecorded":
        return payload.get("actor_ref") == actor_ref
    if event.event_type == "LifeArcChanged":
        arc_after = payload.get("arc_after")
        return isinstance(arc_after, dict) and arc_after.get("owner_actor_ref") == actor_ref
    if event.event_type.startswith("Activity"):
        plan_id = payload.get("plan_id")
        plan = next(
            (
                item
                for item in getattr(projection, "plans", ())
                if item.plan_id == plan_id
                or getattr(
                    getattr(item, "authority_origin", None),
                    "accepted_event_ref",
                    None,
                )
                == event.event_id
            ),
            None,
        )
        return plan is not None and getattr(plan, "owner_actor_ref", None) == actor_ref
    return False
_AMBIENT_EXPIRY_GRACE_SECONDS = 60
class SocialInitiativePolicy(FrozenModel):
    spontaneous_idle_seconds: int = Field(default=1_800, ge=60, le=172_800)
    spontaneous_expiry_seconds: int = Field(default=43_200, ge=120, le=604_800)
    contact_cooldown_seconds: int = Field(default=900, ge=60, le=86_400)
    local_timezone: str = Field(default="Asia/Shanghai", min_length=1, max_length=64)
    consideration_band_override_seconds: tuple[int, int] | None = None
    hot_chat_continuation_seconds: tuple[int, int] | None = None
    shared_outreach_daily_limit: int = Field(default=2, ge=0, le=4)
    shared_outreach_min_interval_seconds: int = Field(
        default=10_800, ge=3_600, le=172_800
    )
    long_silence_delay_band_seconds: tuple[int, int] = (21_600, 86_400)
    shared_outreach_silent_streak_threshold: int = Field(default=2, ge=1, le=8)
    shared_outreach_silent_extra_cooldown_seconds: int = Field(
        default=86_400, ge=0, le=604_800
    )
    inside_out_outreach_only: bool = True
    @model_validator(mode="after")
    def expiry_follows_opening(self) -> "SocialInitiativePolicy":
        if self.spontaneous_expiry_seconds <= self.spontaneous_idle_seconds:
            raise ValueError("spontaneous initiative expiry must follow idle opening")
        if self.consideration_band_override_seconds is not None:
            low, high = self.consideration_band_override_seconds
            if not 60 <= low <= high < self.spontaneous_expiry_seconds:
                raise ValueError(
                    "social initiative cadence override must fit the spontaneous window"
                )
        if self.hot_chat_continuation_seconds is not None:
            hot_low, hot_high = self.hot_chat_continuation_seconds
            if not 60 <= hot_low <= hot_high < self.spontaneous_idle_seconds:
                raise ValueError(
                    "hot chat continuation band must fit before spontaneous_idle_seconds"
                )
        delay_low, delay_high = self.long_silence_delay_band_seconds
        if not 3_600 <= delay_low <= delay_high <= 172_800:
            raise ValueError("long silence delay band must stay within 1h–48h")
        return self
SocialInitiativeSourceKind = Literal[
    "spontaneous_contact",
    "ambient_presence",
    "post_silent",
    "long_silence",
    "situation_change",
    "expired_expectation",
    "thread",
    "commitment",
    "revisit_intention",
    "private_impression",
    "later_expression_refresh",
]
PRIVATE_IMPRESSION_OCCASION_REASON = "private_impression:unresolved"
_PRIVATE_IMPRESSION_CONSIDERATION_PREFIX = (
    "consideration:social-initiative:private-impression:"
)
_LONG_SILENCE_CONSIDERATION_PREFIX = (
    "consideration:social-initiative:long-silence:"
)
_SITUATION_INDEPENDENT_CONSIDERATION_PREFIX = (
    "consideration:social-initiative:situation-independent:"
)
_COUNTERPART_INTERACTION_CONSIDERATION_PREFIX = (
    "consideration:social-initiative:counterpart-interaction:"
)
_COUNTERPART_CARE_CONSIDERATION_PREFIX = (
    "consideration:social-initiative:counterpart-care:"
)
_COUNTERPART_CARE_FACT_PREDICATES = frozenset(
    {"schedule.commitment", "health.condition", "situation.recent"}
)
SHARED_OUTREACH_BUDGET_REASON = "budget:shared_outreach"
LONG_SILENCE_OCCASION_REASON = "occasion:long_silence"
SITUATION_INDEPENDENT_OCCASION_REASON = "occasion:situation_independent"
COUNTERPART_INTERACTION_OCCASION_REASON = "occasion:counterpart_interaction"
COUNTERPART_CARE_OCCASION_REASON = "occasion:counterpart_care"
PRIVATE_IMPRESSION_OPPORTUNITY_CONTEXT = (
    "An unresolved private impression is eligible for consideration. "
    "Timing evidence only; she still decides whether to speak, wait, or stay silent."
)
LONG_SILENCE_OPPORTUNITY_CONTEXT = (
    "The short ambient contact window after his last message has closed. "
    "A sparse long-silence consideration is due. Verified idle duration, "
    "open leftovers, and recent life materials are timing and attention "
    "evidence only; she still decides whether to speak, wait, or stay silent."
)
def long_silence_consideration_id(
    *, observation_id: str, local_day: str, delay_seconds: int
) -> str:
    return _LONG_SILENCE_CONSIDERATION_PREFIX + hashlib.sha256(
        json.dumps(
            {
                "observation_id": observation_id,
                "local_day": local_day,
                "delay_seconds": delay_seconds,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
def situation_independent_consideration_id(*, stimulus_anchor_event_id: str) -> str:
    return _SITUATION_INDEPENDENT_CONSIDERATION_PREFIX + hashlib.sha256(
        json.dumps(
            {"stimulus_anchor_event_id": stimulus_anchor_event_id},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
def counterpart_interaction_consideration_id(*, settlement_event_id: str) -> str:
    return _COUNTERPART_INTERACTION_CONSIDERATION_PREFIX + hashlib.sha256(
        json.dumps(
            {"settlement_event_id": settlement_event_id},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
def counterpart_care_consideration_id(*, fact_id: str, accepted_event_ref: str) -> str:
    return _COUNTERPART_CARE_CONSIDERATION_PREFIX + hashlib.sha256(
        json.dumps(
            {
                "fact_id": fact_id,
                "accepted_event_ref": accepted_event_ref,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
def is_shared_outreach_consideration_id(consideration_id: str) -> bool:
    return (
        consideration_id.startswith(_LONG_SILENCE_CONSIDERATION_PREFIX)
        or consideration_id.startswith(_SITUATION_INDEPENDENT_CONSIDERATION_PREFIX)
        or consideration_id.startswith(_PRIVATE_IMPRESSION_CONSIDERATION_PREFIX)
        or consideration_id.startswith(_COUNTERPART_CARE_CONSIDERATION_PREFIX)
    )
def long_silence_opportunity_context() -> str:
    return LONG_SILENCE_OPPORTUNITY_CONTEXT
def private_impression_consideration_id(impression_id: str) -> str:
    return _PRIVATE_IMPRESSION_CONSIDERATION_PREFIX + hashlib.sha256(
        json.dumps(
            {"impression_id": impression_id},
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
def private_impression_opportunity_context() -> str:
    return PRIVATE_IMPRESSION_OPPORTUNITY_CONTEXT
def living_private_impression(projection, *, include_non_counterpart: bool = False):
    candidates = []
    for impression in getattr(projection, "private_impressions", ()):
        if getattr(impression, "status", None) != "active":
            continue
        if not include_non_counterpart:
            subject_ref = getattr(impression, "subject_ref", None)
            if isinstance(subject_ref, str) and subject_ref.startswith(
                ("agent:", "actor:", "npc:")
            ):
                continue
        impression_id = getattr(impression, "impression_id", None)
        origin = getattr(impression, "origin", None)
        accepted = getattr(origin, "accepted_event_ref", None)
        if not isinstance(impression_id, str) or not impression_id:
            continue
        if not isinstance(accepted, str) or not accepted:
            continue
        candidates.append(impression)
    candidates = [
        item
        for item in candidates
        if getattr(
            lookup_first(
                getattr(projection, "committed_world_event_refs", ()),
                "event_id",
                getattr(getattr(item, "origin", None), "accepted_event_ref", None),
            ),
            "event_type",
            None,
        )
        == "PrivateImpressionAccepted"
    ]
    if not candidates:
        return None
    candidates.sort(
        key=lambda item: (
            getattr(item, "last_supported", None) or getattr(item, "first_seen", None),
            getattr(item, "impression_id", ""),
        )
    )
    return candidates[-1]
def private_impression_source_binds_head(
    *, projection, event: WorldEvent, opportunity
) -> bool:
    impression = next(
        (
            item
            for item in getattr(projection, "private_impressions", ())
            if getattr(item, "impression_id", None) == opportunity.source_id
        ),
        None,
    )
    origin = getattr(impression, "origin", None)
    return (
        event.event_type == "PrivateImpressionAccepted"
        and impression is not None
        and getattr(impression, "status", None) == "active"
        and origin is not None
        and origin.accepted_event_ref == event.event_id
        and origin.accepted_event_ref == opportunity.source_event_ref
    )
class SocialInitiativeOpportunity(FrozenModel):
    source_kind: SocialInitiativeSourceKind
    source_id: str
    source_event_ref: str
    source_event_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_world_revision: int = Field(ge=1)
    trace_id: str
    correlation_id: str
    created_at: datetime
    consideration_id: str
    consideration_epoch: int = Field(default=0, ge=0)
    scheduled_for: datetime
    cadence_reason_codes: tuple[str, ...] = ()
    stimulus_event_refs: tuple[str, ...] = ()
    authored_impulse_id: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    authored_outreach_thought: str | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
class SocialInitiativeDecisionProfile(FrozenModel):
    consideration_band_seconds: tuple[int, int]
    delay_candidates_seconds: tuple[int, ...] = Field(min_length=1, max_length=3)
    candidate_weights: dict[str, int]
    reason_codes: tuple[str, ...]
class SocialInitiativeContextPolicy:
    version = "social-initiative-context.2"
    def __init__(self, *, policy: SocialInitiativePolicy) -> None:
        self._policy = policy
    def compile(self, *, projection, logical_time: datetime) -> SocialInitiativeDecisionProfile:
        user_relationships = [
            item
            for item in projection.relationship_states
            if str(getattr(item, "subject_ref", "")).startswith("user:")
        ]
        relationship = (
            user_relationships[-1]
            if user_relationships
            else (projection.relationship_states[-1] if projection.relationship_states else None)
        )
        variables = getattr(relationship, "variables", None)
        stage = str(getattr(relationship, "stage", "stranger"))
        trust = int(getattr(variables, "trust_bp", 0)) if variables is not None else 0
        closeness = int(getattr(variables, "closeness_bp", 0)) if variables is not None else 0
        mutuality = int(getattr(variables, "mutuality_bp", 0)) if variables is not None else 0
        highly_connected = min(trust, closeness, mutuality) >= 6_000 and (
            closeness + mutuality
        ) // 2 >= 7_000
        if stage in {"close_friend", "lover"} or highly_connected:
            low, high = 3_600, 7_200
            relationship_reason = f"relationship:{stage if relationship is not None else 'close'}"
        elif stage in {"friend", "ambiguous"} or (closeness + mutuality) // 2 >= 4_000:
            low, high = 7_200, 14_400
            relationship_reason = f"relationship:{stage if relationship is not None else 'friend'}"
        elif stage == "acquaintance":
            low, high = 10_800, 21_600
            relationship_reason = "relationship:acquaintance"
        else:
            low, high = 21_600, 28_800
            relationship_reason = "relationship:stranger"
        override = self._policy.consideration_band_override_seconds
        if override is not None:
            low, high = override
            relationship_reason = "relationship:test_override"
        connected = (
            stage in {"friend", "close_friend", "ambiguous", "lover"}
            or (closeness + mutuality) // 2 >= 4_000
        )
        approach = guarded = 0
        for episode in projection.affect_episodes:
            if getattr(episode, "status", None) != "active":
                continue
            for component in getattr(episode, "components", ()):
                intensity = int(getattr(component, "intensity_bp", 0))
                dimension = getattr(component, "dimension", None)
                if dimension in {"warmth", "joy"} or (
                    connected and dimension in {"loneliness", "anxiety"}
                ):
                    approach = max(approach, intensity)
                else:
                    guarded = max(guarded, intensity)
        if approach > guarded and approach >= 5_000:
            affect_reason = "affect:approach"
        elif guarded >= 5_000 or (guarded >= 3_200 and guarded > approach):
            affect_reason = "affect:guarded"
        else:
            affect_reason = "affect:neutral"
        engaged = any(getattr(plan, "status", None) == "active" for plan in projection.plans)
        if engaged:
            activity_reason = "activity:engaged"
        else:
            activity_reason = "activity:available"
        local_hour = logical_time.astimezone(ZoneInfo(self._policy.local_timezone)).hour
        if local_hour < 6:
            daypart_reason = "daypart:overnight"
        else:
            daypart_reason = "daypart:day"
        cadence_floor = 60 if override is not None else 2_700
        cadence_ceiling = min(28_800, self._policy.spontaneous_expiry_seconds - 1)
        low = min(max(cadence_floor, low), cadence_ceiling)
        high = min(max(low, high), cadence_ceiling)
        raw_candidates = (low, (low + high) // 2, high)
        candidates = tuple(dict.fromkeys(raw_candidates))
        early_bias = 0
        if affect_reason == "affect:approach":
            early_bias += 1_500
        elif affect_reason == "affect:guarded":
            early_bias -= 1_500
        if activity_reason == "activity:engaged":
            early_bias -= 1_000
        if daypart_reason == "daypart:overnight":
            early_bias -= 1_500
        early_bias = min(2_000, max(-2_000, early_bias))
        weights = (
            2_500 + early_bias,
            5_000,
            2_500 - early_bias,
        )
        candidate_weights: dict[str, int] = {}
        for delay, weight in zip(raw_candidates, weights, strict=True):
            ref = f"delay:{delay}"
            candidate_weights[ref] = candidate_weights.get(ref, 0) + weight
        return SocialInitiativeDecisionProfile(
            consideration_band_seconds=(low, high),
            delay_candidates_seconds=candidates,
            candidate_weights=candidate_weights,
            reason_codes=(
                relationship_reason,
                affect_reason,
                activity_reason,
                daypart_reason,
            ),
        )
def social_initiative_attempt_id(
    *, source_event_ref: str, profile: SocialInitiativeDecisionProfile,
    policy_version: str = SocialInitiativeContextPolicy.version,
) -> str:
    material = {
        "source_event_ref": source_event_ref,
        "policy_version": policy_version,
        "consideration_band_seconds": profile.consideration_band_seconds,
        "delay_candidates_seconds": profile.delay_candidates_seconds,
        "candidate_weights": profile.candidate_weights,
        "reason_codes": profile.reason_codes,
    }
    return "social-initiative:" + hashlib.sha256(
        json.dumps(
            material,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
def social_initiative_consideration_id(
    *,
    attempt_id: str,
    delay_seconds: int,
    epoch: int,
    source_kind: SocialInitiativeSourceKind,
) -> str:
    return "consideration:social-initiative:" + hashlib.sha256(
        json.dumps(
            {
                "attempt_id": attempt_id,
                "delay_seconds": delay_seconds,
                "epoch": epoch,
                "kind": source_kind,
            },
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
_POST_SILENT_CONSIDERATION_PREFIX = "consideration:social-initiative:post-silent:"
_NON_CHAINABLE_POST_SILENT_PREFIXES = (
    "proactive-consideration:consideration:social-initiative:revisit:",
    "proactive-consideration:consideration:social-initiative:expectation-expiry:",
    "proactive-consideration:consideration:social-initiative:due-thread:",
    "proactive-consideration:consideration:social-initiative:due-commitment:",
    "proactive-consideration:consideration:social-initiative:later-refresh:",
    "proactive-consideration:" + _POST_SILENT_CONSIDERATION_PREFIX,
    "proactive-consideration:" + _LONG_SILENCE_CONSIDERATION_PREFIX,
    "proactive-consideration:" + _SITUATION_INDEPENDENT_CONSIDERATION_PREFIX,
    "proactive-consideration:" + _PRIVATE_IMPRESSION_CONSIDERATION_PREFIX,
    "proactive-consideration:" + _COUNTERPART_INTERACTION_CONSIDERATION_PREFIX,
    "proactive-consideration:" + _COUNTERPART_CARE_CONSIDERATION_PREFIX,
    "proactive-consideration:" + AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX,
)
def _local_day_key(instant: datetime, *, timezone_name: str) -> str:
    return instant.astimezone(ZoneInfo(timezone_name)).date().isoformat()
def _committed_ref_by_id(projection, event_id: str | None):
    if not isinstance(event_id, str) or not event_id:
        return None
    refs = getattr(projection, "committed_world_event_refs", ()) or ()
    return lookup_first(refs, "event_id", event_id)
def _observation_ref_for_revision(projection, world_revision: int):
    refs = getattr(projection, "committed_world_event_refs", ()) or ()
    candidates = lookup_all(refs, "world_revision", world_revision)
    for item in candidates:
        if getattr(item, "event_type", None) == "ObservationRecorded":
            return item
    return None
def _clock_ref_in_window(projection, *, scheduled_for: datetime, logical_time: datetime):
    refs = getattr(projection, "committed_world_event_refs", ()) or ()
    clock_refs = lookup_all(refs, "event_type", "ClockAdvanced")
    return min(
        (
            item
            for item in clock_refs
            if scheduled_for <= item.logical_time <= logical_time
        ),
        key=lambda item: (item.logical_time, item.event_id),
        default=None,
    )
def _situation_stimulus_refs(projection) -> tuple:
    refs = getattr(projection, "committed_world_event_refs", ()) or ()
    items = []
    for event_type in _SITUATION_STIMULUS_EVENT_TYPES:
        items.extend(lookup_all(refs, "event_type", event_type))
    items.sort(key=lambda item: (item.world_revision, item.logical_time, item.event_id))
    return tuple(items)
def _failed_audit_for_result(projection, result_ref: str):
    audits = getattr(projection, "model_result_audits", ()) or ()
    return lookup_last(
        audits,
        "model_result_ref",
        result_ref,
        predicate=lambda item: getattr(item, "proposal_hash", None) is None,
    )
def unanswered_proactive_outreach_count(projection) -> int:
    observations = getattr(projection, "message_observations", ())
    latest_message_revision = observations[-1].world_revision if observations else 0
    latest_message_time = next(
        (
            item.logical_time
            for item in reversed(getattr(projection, "committed_world_event_refs", ()))
            if getattr(item, "world_revision", 0) == latest_message_revision
            and getattr(item, "event_type", None) == "ObservationRecorded"
        ),
        None,
    )
    action_groups = {
        getattr(item, "expression_plan_id", None) or getattr(item, "action_id", None)
        for item in getattr(projection, "actions", ())
        if getattr(item, "kind", None) in {"proactive_message", "followup"}
        and getattr(item, "state", None) not in {"failed", "cancelled", "expired"}
        and (
            (
                getattr(item, "last_updated_revision", 0)
                or getattr(item, "world_revision", 0)
            )
            > latest_message_revision
            if (
                getattr(item, "last_updated_revision", 0)
                or getattr(item, "world_revision", 0)
            )
            else (
                latest_message_time is None
                or (
                    getattr(item, "logical_time", None) is not None
                    and item.logical_time > latest_message_time
                )
            )
        )
    }
    action_groups.discard(None)
    authorized_processes: set[str] = set()
    for item in getattr(projection, "trigger_processes", ()):
        if (
            getattr(item, "process_kind", None) != "proactive_action_deliberation"
            or getattr(item, "state", None) != "terminal"
            or not str(getattr(item, "runtime_outcome_ref", "") or "").startswith(
                "proactive:authorized:"
            )
        ):
            continue
        source_ev_ref = getattr(item, "source_evidence_ref", None)
        if not source_ev_ref:
            continue
        committed_ref = _committed_ref_by_id(projection, str(source_ev_ref))
        src_rev = getattr(committed_ref, "world_revision", 1) if committed_ref is not None else 1
        if src_rev > latest_message_revision:
            ident = getattr(item, "trigger_id", None) or getattr(item, "trigger_ref", None)
            if ident is not None:
                authorized_processes.add(ident)
    return max(len(action_groups), len(authorized_processes))
def effective_contact_cooldown_seconds(
    projection, *, policy: SocialInitiativePolicy
) -> int:
    base = policy.contact_cooldown_seconds
    if policy.inside_out_outreach_only or policy.consideration_band_override_seconds is not None:
        return base
    unanswered = unanswered_proactive_outreach_count(projection)
    if unanswered == 0:
        return base
    logical_time = getattr(projection, "logical_time", None) or datetime(
        2026, 1, 1, 12, 0, tzinfo=ZoneInfo(policy.local_timezone)
    )
    profile = SocialInitiativeContextPolicy(policy=policy).compile(
        projection=projection,
        logical_time=logical_time,
    )
    if "affect:approach" in profile.reason_codes:
        return base
    if "affect:guarded" in profile.reason_codes:
        return max(
            base,
            min(profile.consideration_band_seconds[1], policy.spontaneous_expiry_seconds),
        )
    return max(
        base,
        min(profile.consideration_band_seconds[0], policy.spontaneous_expiry_seconds),
    )
def post_silent_consideration_id(
    *,
    attempt_id: str,
    delay_seconds: int,
    epoch: int,
    prior_trigger_id: str,
) -> str:
    base = social_initiative_consideration_id(
        attempt_id=attempt_id,
        delay_seconds=delay_seconds,
        epoch=epoch,
        source_kind="post_silent",
    )
    encoded_trigger = prior_trigger_id.encode("utf-8").hex()
    return _POST_SILENT_CONSIDERATION_PREFIX + encoded_trigger + ":" + base.rsplit(
        ":", 1
    )[-1]
def post_silent_attempt_id(
    *, completion_event_ref: str, prior_trigger_id: str, policy_version: str
) -> str:
    material = {
        "completion_event_ref": completion_event_ref,
        "prior_trigger_id": prior_trigger_id,
        "policy_version": policy_version,
    }
    return "social-initiative-post-silent:" + hashlib.sha256(
        json.dumps(material, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
def post_silent_prior_trigger_id(consideration_id: str) -> str | None:
    if not consideration_id.startswith(_POST_SILENT_CONSIDERATION_PREFIX):
        return None
    encoded = consideration_id[len(_POST_SILENT_CONSIDERATION_PREFIX) :].split(":", 1)[0]
    if not encoded:
        return None
    try:
        decoded = bytes.fromhex(encoded).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    return decoded or None
def scheduled_domain_consideration_kind(event_type: str, consideration_id: str) -> str | None:
    if event_type in {"ThreadOpened", "ThreadUpdated"} and consideration_id.startswith((
        "consideration:social-initiative:due-thread:", "consideration:proactive:",
    )):
        return "thread"
    if event_type in {"PrivateCommitmentOpened", "PrivateCommitmentDue"} and consideration_id.startswith((
        "consideration:social-initiative:due-commitment:", "consideration:proactive:",
    )):
        return "commitment"
    return None
def current_scheduled_domain_source_id(projection, *, source_kind: str, source_event_ref: str):
    if source_kind == "thread":
        return next((
            item.thread_id for item in projection.threads
            if item.values.status == "open"
            and source_event_ref in thread_due_schedule_sources(projection, thread=item)
        ), None)
    if source_kind == "commitment":
        return next((
            item.commitment_id for item in projection.commitments
            if item.values.status in {"open", "due"}
            and any(
                transition.commitment_id == item.commitment_id
                and transition.accepted_event_ref == source_event_ref
                and transition.values_after.due_window == item.values.due_window
                and transition.values_after.status in {"open", "due"}
                for transition in projection.commitment_transitions
            )
        ), None)
    return None
class SocialInitiativeCompiler:
    def __init__(
        self,
        *,
        ledger: LedgerPort,
        actor_ref: str,
        policy: SocialInitiativePolicy,
        outreach_impulse_store: CharacterOutreachImpulseStore | None = None,
    ) -> None:
        if not actor_ref:
            raise ValueError("social initiative requires an actor authority")
        self._ledger = ledger
        self._actor_ref = actor_ref
        self._policy = policy
        self._outreach_impulse_store = outreach_impulse_store
        self._context = SocialInitiativeContextPolicy(policy=policy)
        self._random = RandomAuthority(
            ledger=ledger, source="world-v2:social-initiative-random"
        )
    async def next_opportunity(
        self,
        projection,
        *,
        excluded_consideration_ids: frozenset[str] = frozenset(),
    ) -> SocialInitiativeOpportunity | None:
        logical_time = projection.logical_time
        if logical_time is None:
            return None
        pending = await self._pending_consideration(
            projection,
            excluded_consideration_ids=excluded_consideration_ids,
        )
        if pending is not None:
            return pending
        recent_contact = max(
            (
                item.logical_time
                for item in projection.actions
                if item.kind in {"proactive_message", "followup"}
                and item.state not in {"failed", "cancelled", "expired"}
            ),
            default=None,
        )
        retry = await self._failed_consideration_retry(projection)
        if (
            retry is not None
            and retry.source_kind in {"thread", "commitment", "revisit_intention"}
            and retry.consideration_id in excluded_consideration_ids
        ):
            retry = await self._failed_consideration_retry(
                projection, excluded_consideration_ids=excluded_consideration_ids,
            )
        if (
            retry is not None
            and retry.consideration_id not in excluded_consideration_ids
        ):
            if retry.source_kind in {
                "spontaneous_contact",
                "ambient_presence",
                "post_silent",
                "long_silence",
            }:
                adopted = await self._adopt_private_impression(
                    projection,
                    excluded_consideration_ids=excluded_consideration_ids,
                    timing=retry,
                )
                if adopted is not None:
                    return await self._hitch_situation_materials(
                        projection, logical_time, adopted
                    )
            return retry
        later_refresh = await self._later_expression_refresh(
            projection,
            logical_time,
            excluded_consideration_ids=excluded_consideration_ids,
        )
        if later_refresh is not None:
            return await self._hitch_situation_materials(
                projection, logical_time, later_refresh
            )
        declared = await self._declared_attention_opportunity(
            projection,
            logical_time,
            excluded_consideration_ids=excluded_consideration_ids,
        )
        if declared is not None:
            return await self._hitch_situation_materials(
                projection, logical_time, declared
            )
        declared_authored = await self._authored_outreach_impulse_contact(
            projection,
            logical_time,
            excluded_consideration_ids=excluded_consideration_ids,
            allowed_purposes=frozenset({"silent_revisit", "web_search_followup"}),
        )
        if declared_authored is not None:
            return declared_authored
        counterpart_ix = await self._counterpart_interaction_situation_contact(
            projection,
            logical_time,
            excluded_consideration_ids=excluded_consideration_ids,
        )
        if counterpart_ix is not None:
            return counterpart_ix
        if recent_contact is not None and (
            logical_time - recent_contact
        ).total_seconds() < effective_contact_cooldown_seconds(
            projection, policy=self._policy
        ):
            return None
        if retry is not None and retry.source_kind in {
            "spontaneous_contact",
            "ambient_presence",
            "post_silent",
            "long_silence",
        }:
            return None
        authored_impulse = await self._authored_outreach_impulse_contact(
            projection,
            logical_time,
            excluded_consideration_ids=excluded_consideration_ids,
        )
        if authored_impulse is not None:
            return authored_impulse
        post_silent = await self._post_silent_consideration(projection, logical_time)
        if post_silent is not None:
            adopted = await self._adopt_private_impression(
                projection,
                excluded_consideration_ids=excluded_consideration_ids,
                timing=post_silent,
            )
            return await self._hitch_situation_materials(
                projection, logical_time, adopted or post_silent
            )
        if await self._post_silent_chain_active(projection):
            return None
        situation = await self._situation_independent_contact(
            projection,
            logical_time,
            excluded_consideration_ids=excluded_consideration_ids,
        )
        if situation is not None:
            return situation
        spontaneous = await self._spontaneous_contact(projection, logical_time)
        if (
            spontaneous is not None
            and spontaneous.consideration_id in excluded_consideration_ids
        ):
            return None
        if spontaneous is not None:
            adopted = await self._adopt_private_impression(
                projection,
                excluded_consideration_ids=excluded_consideration_ids,
                timing=spontaneous,
            )
            return await self._hitch_situation_materials(
                projection, logical_time, adopted or spontaneous
            )
        care_contact = await self._counterpart_care_fact_contact(
            projection,
            logical_time,
            excluded_consideration_ids=excluded_consideration_ids,
        )
        if care_contact is not None:
            adopted = await self._adopt_private_impression(
                projection,
                excluded_consideration_ids=excluded_consideration_ids,
                timing=care_contact,
            )
            return await self._hitch_situation_materials(
                projection, logical_time, adopted or care_contact
            )
        long_silence = await self._long_silence_contact(
            projection,
            logical_time,
            excluded_consideration_ids=excluded_consideration_ids,
        )
        if long_silence is None:
            return None
        adopted = await self._adopt_private_impression(
            projection,
            excluded_consideration_ids=excluded_consideration_ids,
            timing=long_silence,
        )
        return await self._hitch_situation_materials(
            projection, logical_time, adopted or long_silence
        )
    async def peek_next_due(self, projection) -> datetime | None:
        logical_time = projection.logical_time
        if logical_time is None:
            return None
        pending = await self._pending_consideration(
            projection,
            excluded_consideration_ids=frozenset(),
        )
        if pending is not None:
            return pending.scheduled_for or logical_time
        declared = await self._declared_attention_opportunity(
            projection,
            logical_time,
            excluded_consideration_ids=frozenset(),
            allow_future=True,
        )
        declared_due = declared.scheduled_for if declared is not None else None
        def earliest(other: datetime | None) -> datetime | None:
            return min(
                (due for due in (declared_due, other) if due is not None),
                default=None,
            )
        if declared_due is not None and declared_due <= logical_time:
            return declared_due
        counterpart_ix = await self._counterpart_interaction_situation_contact(
            projection,
            logical_time,
            excluded_consideration_ids=frozenset(),
            allow_future=True,
        )
        if counterpart_ix is not None and counterpart_ix.scheduled_for is not None:
            if counterpart_ix.scheduled_for <= logical_time:
                return counterpart_ix.scheduled_for
            declared_due = earliest(counterpart_ix.scheduled_for)
        declared_authored_due = await self._authored_outreach_impulse_contact(
            projection,
            logical_time,
            excluded_consideration_ids=frozenset(),
            allow_future=True,
            allowed_purposes=frozenset({"silent_revisit", "web_search_followup"}),
        )
        if declared_authored_due is not None:
            declared_due = earliest(declared_authored_due.scheduled_for)
        recent_contact = max(
            (
                item.logical_time
                for item in projection.actions
                if item.kind in {"proactive_message", "followup"}
                and item.state not in {"failed", "cancelled", "expired"}
            ),
            default=None,
        )
        if recent_contact is not None:
            cooldown_until = recent_contact + timedelta(
                seconds=effective_contact_cooldown_seconds(
                    projection, policy=self._policy
                )
            )
            if logical_time < cooldown_until:
                return earliest(cooldown_until)
        authored_impulse = await self._authored_outreach_impulse_contact(
            projection,
            logical_time,
            excluded_consideration_ids=frozenset(),
            allow_future=True,
        )
        if authored_impulse is not None:
            return earliest(authored_impulse.scheduled_for)
        try:
            post_silent = await self._post_silent_consideration(
                projection,
                logical_time,
                record_draw=False,
                allow_future=True,
            )
        except ValueError:
            post_silent = None
        if post_silent is not None:
            due = post_silent.scheduled_for
            return earliest(due)
        if await self._post_silent_chain_active(projection):
            return declared_due
        try:
            situation = await self._situation_independent_contact(
                projection,
                logical_time,
                excluded_consideration_ids=frozenset(),
                record_draw=False,
                allow_future=True,
            )
        except ValueError:
            situation = None
        if situation is not None:
            return earliest(situation.scheduled_for)
        try:
            spontaneous = await self._spontaneous_contact(
                projection,
                logical_time,
                record_draw=False,
                allow_future=True,
            )
        except ValueError:
            spontaneous = None
        if spontaneous is not None:
            return earliest(spontaneous.scheduled_for)
        try:
            care_contact = await self._counterpart_care_fact_contact(
                projection,
                logical_time,
                excluded_consideration_ids=frozenset(),
                allow_future=True,
            )
        except ValueError:
            care_contact = None
        if care_contact is not None and care_contact.scheduled_for is not None:
            declared_due = earliest(care_contact.scheduled_for)
        try:
            long_silence = await self._long_silence_contact(
                projection,
                logical_time,
                excluded_consideration_ids=frozenset(),
                record_draw=False,
                allow_future=True,
            )
        except ValueError:
            return declared_due
        if long_silence is None:
            return declared_due
        return earliest(long_silence.scheduled_for)
    async def unrecorded_cadence_still_open(self, projection) -> bool:
        if (
            self._policy.inside_out_outreach_only
            and self._policy.consideration_band_override_seconds is None
        ):
            return False
        logical_time = projection.logical_time
        if logical_time is None:
            return False
        if await self._post_silent_chain_active(projection):
            return True
        if is_overnight_local(logical_time):
            return False
        if not projection.message_observations:
            return False
        latest = projection.message_observations[-1]
        source = await self._lookup(f"event:observation:{latest.observation_id}")
        if source is None:
            ref = _observation_ref_for_revision(projection, latest.world_revision)
            source = await self._lookup(ref.event_id) if ref is not None else None
        if source is None or source[0].event_type != "ObservationRecorded":
            return False
        elapsed = (logical_time - source[0].logical_time).total_seconds()
        hot_dropoff = (
            elapsed < self._policy.spontaneous_idle_seconds
            and self._policy.hot_chat_continuation_seconds is not None
            and elapsed >= self._policy.hot_chat_continuation_seconds[0]
            and self._is_hot_chat_dropoff(
                projection,
                latest_obs=latest,
                latest_source_time=source[0].logical_time,
            )
        )
        if not hot_dropoff and elapsed < self._policy.spontaneous_idle_seconds:
            return False
        if elapsed >= self._policy.spontaneous_expiry_seconds:
            if self._policy.consideration_band_override_seconds is not None:
                return False
            if elapsed >= self._policy.spontaneous_expiry_seconds + _AMBIENT_EXPIRY_GRACE_SECONDS:
                return False
        try:
            pending = pending_response_expectation(projection)
        except (TypeError, ValueError, AttributeError):
            pending = None
        return pending is None
    async def _pending_consideration(
        self,
        projection,
        *,
        excluded_consideration_ids: frozenset[str],
    ) -> SocialInitiativeOpportunity | None:
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if projection.message_observations
            else 0
        )
        for process in getattr(projection, "trigger_processes", ()):
            if (
                process.process_kind != "proactive_action_deliberation"
                or process.state not in {"open", "claimed"}
                or process.source_evidence_ref is None
                or not process.trigger_ref.startswith(
                    (
                        "proactive-consideration:consideration:social-initiative:",
                        "proactive-consideration:consideration:proactive:",
                    )
                )
            ):
                continue
            consideration_id = process.trigger_ref.removeprefix(
                "proactive-consideration:"
            )
            if consideration_id in excluded_consideration_ids:
                continue
            source_ref = _committed_ref_by_id(projection, process.source_evidence_ref)
            if source_ref is None:
                continue
            located = await self._lookup(source_ref.event_id)
            if located is None:
                continue
            event = located[0]
            if consideration_id.startswith("consideration:proactive:") and event.event_type not in {
                "ThreadOpened", "ThreadUpdated", "PrivateCommitmentOpened", "PrivateCommitmentDue",
            }:
                continue
            consideration_is_revisit = (
                event.event_type == "ExecutionReceiptRecorded"
                and consideration_id.startswith(
                    "consideration:social-initiative:revisit:"
                )
            )
            if (
                not consideration_is_revisit
                and scheduled_domain_consideration_kind(event.event_type, consideration_id) is None
                and latest_message_revision > source_ref.world_revision
            ):
                continue
            if consideration_id.startswith(AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX):
                impulse = await self._lookup_outreach_impulse_by_source(source_ref.event_id)
                if (
                    impulse is None
                    or authored_outreach_consideration_id(impulse_id=impulse.impulse_id)
                    != consideration_id
                    or event.event_type not in AUTHORED_OUTREACH_SOURCE_EVENT_TYPES
                    or event.payload_hash != impulse.source_event_hash
                ):
                    continue
                if (
                    event.event_type in _ACTOR_SCOPED_SITUATION_EVENT_TYPES
                    and not situation_stimulus_is_observable(
                        projection=projection,
                        event=event,
                        actor_ref=self._actor_ref,
                    )
                ):
                    continue
                return await self._from_source(
                    source_kind="situation_change",
                    source_id=f"authored-outreach-impulse:{impulse.impulse_id}",
                    source_event_ref=source_ref.event_id,
                    source_world_revision=source_ref.world_revision,
                    consideration_id=consideration_id,
                    scheduled_for=impulse.created_at,
                    cadence_reason_codes=(
                        AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON,
                        "recovery:persisted_process",
                    ),
                    stimulus_event_refs=(source_ref.event_id,),
                    authored_impulse_id=impulse.impulse_id,
                    authored_outreach_thought=impulse.thought,
                )
            if event.event_type == "ClockAdvanced":
                prior_trigger_id = post_silent_prior_trigger_id(consideration_id)
                if prior_trigger_id is not None:
                    source_kind = "post_silent"
                    source_id = prior_trigger_id
                elif consideration_id.startswith(_LONG_SILENCE_CONSIDERATION_PREFIX):
                    source_kind = "long_silence"
                    source_id = f"long-silence:recovery:{source_ref.world_revision}"
                else:
                    source_kind = "ambient_presence"
                    source_id = f"ambient:recovery:{source_ref.world_revision}"
                stimulus_event_refs: tuple[str, ...] = ()
            elif event.event_type == "ObservationRecorded":
                source_kind = "spontaneous_contact"
                message = next(
                    (
                        item
                        for item in projection.message_observations
                        if item.world_revision == source_ref.world_revision
                    ),
                    None,
                )
                if message is None:
                    continue
                source_id = message.observation_id
                stimulus_event_refs = ()
            elif event.event_type in {"ThreadOpened", "ThreadUpdated"}:
                source_kind = "thread"
                source_id = next(
                    (
                        item.thread_id
                        for item in getattr(projection, "threads", ())
                        if any(
                            transition.accepted_event_ref == source_ref.event_id
                            for transition in getattr(projection, "thread_transitions", ())
                            if transition.thread_id == item.thread_id
                        )
                    ),
                    source_ref.event_id,
                )
                stimulus_event_refs = ()
            elif event.event_type in {
                "PrivateCommitmentOpened",
                "PrivateCommitmentDue",
            }:
                source_kind = "commitment"
                source_id = next(
                    (
                        item.commitment_id
                        for item in getattr(projection, "commitments", ())
                        if any(
                            transition.accepted_event_ref == source_ref.event_id
                            for transition in getattr(
                                projection, "commitment_transitions", ()
                            )
                            if transition.commitment_id == item.commitment_id
                        )
                    ),
                    source_ref.event_id,
                )
                stimulus_event_refs = ()
            elif event.event_type == "ExecutionReceiptRecorded":
                if consideration_is_revisit:
                    leftover = next(
                        (
                            item
                            for item in unfinished_revisits(projection)
                            if due_revisit_consideration_id(item.plan_id) == consideration_id
                            and item.receipt_event_id == source_ref.event_id
                        ),
                        None,
                    )
                    if leftover is None:
                        continue
                    source_kind = "revisit_intention"
                    source_id = leftover.plan_id
                else:
                    expired = next(
                        (
                            item
                            for item in unanswered_response_expectations(projection)
                            if expired_expectation_consideration_id(item.plan_id) == consideration_id
                            and item.receipt_event_id == source_ref.event_id
                        ),
                        None,
                    )
                    if expired is None:
                        continue
                    source_kind = "expired_expectation"
                    source_id = expired.plan_id
                stimulus_event_refs = ()
            elif event.event_type == "PrivateImpressionAccepted":
                impression = living_private_impression(
                    projection, include_non_counterpart=True
                )
                if (
                    impression is None
                    or impression.origin.accepted_event_ref != source_ref.event_id
                ):
                    continue
                source_kind = "private_impression"
                source_id = impression.impression_id
                stimulus_event_refs = ()
            elif (
                event.event_type == "ExpressionBeatAuthorized"
                and consideration_id.startswith(LATER_REFRESH_CONSIDERATION_PREFIX)
            ):
                source_kind = "later_expression_refresh"
                source_id = later_refresh_action_id_matching(
                    projection, consideration_id
                )
                if source_id is None:
                    continue
                stimulus_event_refs = ()
            elif event.event_type in _SITUATION_STIMULUS_EVENT_TYPES:
                if not situation_stimulus_is_observable(
                    projection=projection,
                    event=event,
                    actor_ref=self._actor_ref,
                ):
                    continue
                source_kind = "situation_change"
                if consideration_id.startswith(
                    _COUNTERPART_INTERACTION_CONSIDERATION_PREFIX
                ):
                    source_id = "counterpart-interaction:" + source_ref.event_id
                elif consideration_id.startswith(
                    _SITUATION_INDEPENDENT_CONSIDERATION_PREFIX
                ):
                    source_id = "situation-independent:" + source_ref.event_id
                else:
                    source_id = "situation-window:" + source_ref.event_id
                stimulus_event_refs = tuple(
                    item.event_id
                    for item in await self._observable_stimulus_refs(
                        projection,
                        tuple(
                            item
                            for item in _situation_stimulus_refs(projection)
                            if event.logical_time
                            <= item.logical_time
                            < event.logical_time + _SITUATION_WINDOW
                            and item.world_revision >= source_ref.world_revision
                            and item.world_revision > latest_message_revision
                        ),
                    )
                )
                if source_ref.event_id not in stimulus_event_refs:
                    continue
            else:
                continue
            return await self._from_source(
                source_kind=source_kind,
                source_id=source_id,
                source_event_ref=source_ref.event_id,
                source_world_revision=source_ref.world_revision,
                consideration_id=consideration_id,
                scheduled_for=source_ref.logical_time,
                cadence_reason_codes=("recovery:persisted_process",),
                stimulus_event_refs=stimulus_event_refs,
            )
        return None
    async def _post_silent_chain_active(self, projection) -> bool:
        if (
            self._policy.inside_out_outreach_only
            and self._policy.consideration_band_override_seconds is None
        ):
            return False
        logical_time = projection.logical_time
        if logical_time is not None:
            outstanding = await self._post_silent_consideration(
                projection,
                logical_time,
                record_draw=False,
                allow_future=True,
            )
            if outstanding is not None:
                return True
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if projection.message_observations
            else 0
        )
        for process in reversed(getattr(projection, "trigger_processes", ())):
            if (
                process.process_kind != "proactive_action_deliberation"
                or process.state != "terminal"
                or process.runtime_outcome_ref != "proactive:silent"
                or process.source_evidence_ref is None
                or not process.trigger_ref.startswith(
                    "proactive-consideration:consideration:social-initiative:"
                )
                or process.trigger_ref.startswith(_NON_CHAINABLE_POST_SILENT_PREFIXES)
            ):
                continue
            source_ref = _committed_ref_by_id(projection, process.source_evidence_ref)
            if source_ref is None or source_ref.event_type != "ClockAdvanced":
                continue
            prior_trigger_id = getattr(process, "trigger_id", None)
            if not isinstance(prior_trigger_id, str) or not prior_trigger_id:
                continue
            completion_ref = await self._silent_completion_ref(projection, prior_trigger_id)
            if completion_ref is None or latest_message_revision > completion_ref.world_revision:
                return False
            saw_post_silent = False
            for other in getattr(projection, "trigger_processes", ()):
                if other.process_kind != "proactive_action_deliberation":
                    continue
                trigger_ref = getattr(other, "trigger_ref", None)
                if not isinstance(trigger_ref, str):
                    continue
                prefix = "proactive-consideration:" + _POST_SILENT_CONSIDERATION_PREFIX
                if not trigger_ref.startswith(prefix):
                    continue
                consideration_id = trigger_ref.removeprefix("proactive-consideration:")
                if post_silent_prior_trigger_id(consideration_id) != prior_trigger_id:
                    continue
                saw_post_silent = True
                if other.state != "terminal":
                    return True
            if saw_post_silent:
                return False
            return True
        return False
    async def _post_silent_consideration(
        self,
        projection,
        logical_time: datetime,
        *,
        record_draw: bool = True,
        allow_future: bool = False,
    ) -> SocialInitiativeOpportunity | None:
        if (
            self._policy.inside_out_outreach_only
            and self._policy.consideration_band_override_seconds is None
        ):
            return None
        if (
            not allow_future
            and is_overnight_local(logical_time)
            and self._policy.consideration_band_override_seconds is None
        ):
            return None
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if projection.message_observations
            else 0
        )
        for process in reversed(getattr(projection, "trigger_processes", ())):
            if (
                process.process_kind != "proactive_action_deliberation"
                or process.state != "terminal"
                or process.runtime_outcome_ref != "proactive:silent"
                or process.source_evidence_ref is None
                or not process.trigger_ref.startswith(
                    "proactive-consideration:consideration:social-initiative:"
                )
                or process.trigger_ref.startswith(_NON_CHAINABLE_POST_SILENT_PREFIXES)
            ):
                continue
            source_ref = _committed_ref_by_id(projection, process.source_evidence_ref)
            if source_ref is None or source_ref.event_type != "ClockAdvanced":
                continue
            prior_trigger_id = getattr(process, "trigger_id", None)
            if not isinstance(prior_trigger_id, str) or not prior_trigger_id:
                continue
            completion_ref = await self._silent_completion_ref(projection, prior_trigger_id)
            if completion_ref is None:
                continue
            if latest_message_revision > completion_ref.world_revision:
                return None
            profile = self._context.compile(projection=projection, logical_time=logical_time)
            attempt_id = post_silent_attempt_id(
                completion_event_ref=completion_ref.event_id,
                prior_trigger_id=prior_trigger_id,
                policy_version=self._context.version,
            )
            draw_kwargs = dict(
                attempt_id=attempt_id,
                candidate_refs=tuple(
                    f"delay:{seconds}" for seconds in profile.delay_candidates_seconds
                ),
                candidate_weights=profile.candidate_weights,
                weight_policy_version=self._context.version,
                catalog_version="social-initiative-post-silent-delay.1",
                logical_time=logical_time,
                seed_instant=completion_ref.logical_time,
                actor="system:social-initiative",
                trace_id="trace:social-initiative:post-silent:" + prior_trigger_id[-24:],
                correlation_id=(
                    "correlation:social-initiative:post-silent:" + prior_trigger_id[-24:]
                ),
            )
            draw = await self._recorded_random_draw(projection, attempt_id)
            if draw is None:
                if not record_draw:
                    return None
                draw = (
                    await asyncio.to_thread(self._random.draw, **draw_kwargs)
                    if self._ledger.blocks_event_loop
                    else self._random.draw(**draw_kwargs)
                )
            try:
                delay_seconds = int(draw.selected_candidate_ref.removeprefix("delay:"))
            except (AttributeError, ValueError):
                raise ValueError("post-silent initiative draw did not select a delay")
            recorded_delays = {
                int(ref.removeprefix("delay:"))
                for ref in draw.candidate_refs
                if ref.startswith("delay:")
            }
            if recorded_delays and delay_seconds not in recorded_delays:
                raise ValueError("post-silent initiative draw selected an unknown delay")
            scheduled_for = completion_ref.logical_time + timedelta(seconds=delay_seconds)
            consideration_id = post_silent_consideration_id(
                attempt_id=attempt_id,
                delay_seconds=delay_seconds,
                epoch=0,
                prior_trigger_id=prior_trigger_id,
            )
            current = next(
                (
                    item
                    for item in reversed(getattr(projection, "trigger_processes", ()))
                    if item.process_kind == "proactive_action_deliberation"
                    and item.trigger_ref == "proactive-consideration:" + consideration_id
                ),
                None,
            )
            if current is not None:
                return None
            if logical_time < scheduled_for and not allow_future:
                return None
            return await self._from_source(
                source_kind="post_silent",
                source_id=prior_trigger_id,
                source_event_ref=source_ref.event_id,
                source_world_revision=source_ref.world_revision,
                consideration_id=consideration_id,
                scheduled_for=scheduled_for,
                cadence_reason_codes=("after:role_silent", *profile.reason_codes),
            )
        return None
    async def _recorded_random_draw(
        self, projection, attempt_id: str
    ) -> RandomDrawRecordedPayload | None:
        for ref in reversed(projection.committed_world_event_refs):
            if ref.event_type != "RandomDrawRecorded":
                continue
            located = await self._lookup(ref.event_id)
            if located is None:
                continue
            payload = located[0].payload()
            if payload.get("attempt_id") == attempt_id:
                return RandomDrawRecordedPayload.model_validate_json(
                    json.dumps(payload, ensure_ascii=False)
                )
        return None
    async def _silent_completion_ref(self, projection, trigger_id: str):
        finder = getattr(self._ledger, "find_trigger_completion", None)
        if callable(finder):
            completion = (
                await asyncio.to_thread(finder, trigger_id)
                if self._ledger.blocks_event_loop
                else finder(trigger_id)
            )
            if completion is not None:
                located = await self._lookup(completion.event_id)
                if located is not None:
                    _event, commit = located
                    return CommittedWorldEventRef(
                        event_id=completion.event_id,
                        event_type=completion.event_type,
                        world_revision=commit.world_revision,
                        payload_hash=completion.payload_hash,
                        logical_time=completion.logical_time,
                    )
        return None
    async def _observable_stimulus_refs(
        self, projection, refs: tuple[object, ...]
    ) -> tuple[object, ...]:
        observable: list[object] = []
        for ref in refs:
            if ref.event_type not in _ACTOR_SCOPED_SITUATION_EVENT_TYPES:
                observable.append(ref)
                continue
            located = await self._lookup(ref.event_id)
            if located is None:
                continue
            event = located[0]
            if event.event_type != ref.event_type or event.logical_time != ref.logical_time:
                continue
            if situation_stimulus_is_observable(
                projection=projection,
                event=event,
                actor_ref=self._actor_ref,
            ):
                observable.append(ref)
        return tuple(observable)
    async def _recent_observable_situation_refs(
        self, projection, logical_time: datetime
    ) -> tuple[str, ...]:
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if projection.message_observations
            else 0
        )
        latest_authorized_proactive_revision = max(
            [
                *(
                    self._source_world_revision(projection, str(item.source_evidence_ref))
                    for item in getattr(projection, "trigger_processes", ())
                    if getattr(item, "process_kind", None) == "proactive_action_deliberation"
                    and getattr(item, "state", None) == "terminal"
                    and str(getattr(item, "runtime_outcome_ref", "") or "").startswith(
                        "proactive:authorized:"
                    )
                    and getattr(item, "source_evidence_ref", None)
                    and self._source_world_revision(projection, str(item.source_evidence_ref))
                    > latest_message_revision
                ),
                *(
                    ref.world_revision
                    for event_type in ("ActionAuthorized", "ExecutionReceiptRecorded")
                    for ref in lookup_all(
                        getattr(projection, "committed_world_event_refs", ()),
                        "event_type",
                        event_type,
                    )
                    if getattr(ref, "world_revision", 0) > latest_message_revision
                ),
            ],
            default=0,
        )
        candidate_refs = tuple(
            sorted(
                (
                    item
                    for item in _situation_stimulus_refs(projection)
                    if item.world_revision > latest_message_revision
                    and item.logical_time <= logical_time
                ),
                key=lambda item: (item.logical_time, item.world_revision, item.event_id),
            )
        )
        refs = await self._observable_stimulus_refs(projection, candidate_refs)
        if not refs:
            return ()
        latest_cluster = [refs[0]]
        for ref in refs[1:]:
            if ref.logical_time - latest_cluster[0].logical_time >= _SITUATION_WINDOW:
                cluster_is_unconsidered_mintable = (
                    any(
                        item.event_type in _INDEPENDENT_SITUATION_MINT_EVENT_TYPES
                        for item in latest_cluster
                    )
                    and not self._terminal_consideration(
                        projection,
                        situation_independent_consideration_id(
                            stimulus_anchor_event_id=latest_cluster[0].event_id
                        ),
                    )
                )
                if (
                    cluster_is_unconsidered_mintable
                    and ref.event_type not in _INDEPENDENT_SITUATION_MINT_EVENT_TYPES
                ):
                    # Preserve the unconsidered mintable cluster without pulling
                    # an out-of-window (>=10m later) non-mintable event into it.
                    continue
                else:
                    carried_perceptions = (
                        [
                            item
                            for item in latest_cluster
                            if item.event_type == "ExternalPerceptionRecorded"
                            and item.world_revision > latest_authorized_proactive_revision
                            and (ref.logical_time - item.logical_time)
                            <= CARRIED_PERCEPTION_WINDOW
                        ]
                        if cluster_is_unconsidered_mintable
                        else []
                    )
                    latest_cluster = [ref, *carried_perceptions]
            else:
                latest_cluster.append(ref)
        anchor = latest_cluster[0]
        in_window = sorted(
            (
                item
                for item in latest_cluster[1:]
                if item.world_revision > anchor.world_revision
            ),
            key=lambda item: (item.world_revision, item.logical_time, item.event_id),
        )
        carried = sorted(
            (
                item
                for item in latest_cluster[1:]
                if item.world_revision < anchor.world_revision
                and item.event_type == "ExternalPerceptionRecorded"
            ),
            key=lambda item: (item.world_revision, item.logical_time, item.event_id),
        )
        return tuple(item.event_id for item in (anchor, *in_window, *carried))
    async def _hitch_situation_materials(
        self,
        projection,
        logical_time: datetime,
        opportunity: SocialInitiativeOpportunity,
    ) -> SocialInitiativeOpportunity:
        if not isinstance(opportunity, SocialInitiativeOpportunity):
            return opportunity
        if opportunity.stimulus_event_refs:
            return opportunity
        refs = await self._recent_observable_situation_refs(projection, logical_time)
        if not refs:
            return opportunity
        reason_codes = opportunity.cadence_reason_codes
        if "stimulus:situation_change" not in reason_codes:
            reason_codes = (*reason_codes, "stimulus:situation_change")
        return opportunity.model_copy(
            update={
                "stimulus_event_refs": refs,
                "cadence_reason_codes": reason_codes,
            }
        )
    async def _failed_consideration_retry(
        self, projection, *, excluded_consideration_ids: frozenset[str] = frozenset(),
    ) -> SocialInitiativeOpportunity | None:
        settled_considerations = {
            item.trigger_ref
            for item in getattr(projection, "trigger_processes", ())
            if item.process_kind == "proactive_action_deliberation"
            and item.state == "terminal"
            and not str(item.runtime_outcome_ref).startswith(
                "proactive:deliberation-failed:"
            )
        }
        seen = settled_considerations | {
            "proactive-consideration:" + identity for identity in excluded_consideration_ids
        }
        completed_ids = getattr(projection, "completed_trigger_ids", ())
        completion_positions = {
            trigger_id: idx for idx, trigger_id in enumerate(completed_ids)
        }
        proactive_terminals = tuple(
            other
            for other in getattr(projection, "trigger_processes", ())
            if other.process_kind == "proactive_action_deliberation"
            and other.state == "terminal"
            and (
                str(other.runtime_outcome_ref)
                in {
                    "proactive:silent",
                    "proactive:grounding-rejected",
                }
                or str(other.runtime_outcome_ref).startswith("proactive:authorized:")
            )
        )
        for process in reversed(getattr(projection, "trigger_processes", ())):
            if (
                process.process_kind != "proactive_action_deliberation"
                or process.state != "terminal"
                or not str(process.runtime_outcome_ref).startswith(
                    "proactive:deliberation-failed:"
                )
                or process.trigger_ref in seen
                or not process.trigger_ref.startswith("proactive-consideration:")
                or process.source_evidence_ref is None
            ):
                continue
            seen.add(process.trigger_ref)
            retry = await self._retry_from_failed_process(
                projection,
                process=process,
                completion_positions=completion_positions,
                proactive_terminals=proactive_terminals,
            )
            if retry is not None:
                return retry
        return None
    async def _retry_from_failed_process(
        self,
        projection,
        *,
        process,
        completion_positions: dict[str, int] | None = None,
        proactive_terminals: tuple | None = None,
    ):
        source_ref = _committed_ref_by_id(projection, process.source_evidence_ref)
        if source_ref is None:
            return None
        result_ref = str(process.runtime_outcome_ref).removeprefix(
            "proactive:deliberation-failed:"
        )
        failed_audit = _failed_audit_for_result(projection, result_ref)
        if failed_audit is None:
            return None
        try:
            audit_value = json.loads(failed_audit.audit_json)
            failure_code = audit_value.get("failure_code")
            model_id = audit_value.get("model_id")
        except (TypeError, json.JSONDecodeError, AttributeError):
            failure_code = None
            model_id = None
        if failure_code in {
            "authored_expression_reselection_invalid",
            "recall_choice_reselection_invalid",
            "proactive_claim_binding_invalid",
            "affect_target_reselection_invalid",
            "inventory_invalid",
            "coverage_invalid",
            "required_tool_choice_unsupported",
        } or (
            failure_code in {"primary_invalid", "corrective_invalid", "main_invalid_output"}
            and model_id is not None
        ):
            return None
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if projection.message_observations
            else 0
        )
        located = await self._lookup(source_ref.event_id)
        if located is None:
            return None
        event = located[0]
        consideration_id = process.trigger_ref.removeprefix(
            "proactive-consideration:"
        )
        prior_trigger_id = post_silent_prior_trigger_id(consideration_id)
        domain_kind = scheduled_domain_consideration_kind(event.event_type, consideration_id)
        if domain_kind is None:
            if completion_positions is None:
                completed_ids = getattr(projection, "completed_trigger_ids", ())
                completion_positions = {
                    trigger_id: idx for idx, trigger_id in enumerate(completed_ids)
                }
            candidates_terminal = (
                proactive_terminals
                if proactive_terminals is not None
                else tuple(
                    other
                    for other in getattr(projection, "trigger_processes", ())
                    if other.process_kind == "proactive_action_deliberation"
                    and other.state == "terminal"
                    and (
                        str(other.runtime_outcome_ref)
                        in {
                            "proactive:silent",
                            "proactive:grounding-rejected",
                        }
                        or str(other.runtime_outcome_ref).startswith("proactive:authorized:")
                    )
                )
            )
            failure_pos = completion_positions.get(getattr(process, "trigger_id", None))
            if failure_pos is not None and any(
                completion_positions.get(getattr(other, "trigger_id", None), -1) > failure_pos
                for other in candidates_terminal
            ):
                return None
        if consideration_id.startswith(AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX):
            if latest_message_revision > failed_audit.evaluated_world_revision:
                return None
            impulse = await self._lookup_outreach_impulse_by_source(source_ref.event_id)
            logical_time = getattr(projection, "logical_time", None)
            if (
                impulse is None
                or impulse.consumed_at is not None
                or (logical_time is not None and impulse.expires_at <= logical_time)
                or authored_outreach_consideration_id(impulse_id=impulse.impulse_id)
                != consideration_id
                or event.event_type not in AUTHORED_OUTREACH_SOURCE_EVENT_TYPES
                or event.payload_hash != impulse.source_event_hash
            ):
                return None
            if (
                event.event_type in _ACTOR_SCOPED_SITUATION_EVENT_TYPES
                and not situation_stimulus_is_observable(
                    projection=projection,
                    event=event,
                    actor_ref=self._actor_ref,
                )
            ):
                return None
            return await self._from_source(
                source_kind="situation_change",
                source_id=f"authored-outreach-impulse:{impulse.impulse_id}",
                source_event_ref=source_ref.event_id,
                source_world_revision=source_ref.world_revision,
                consideration_id=consideration_id,
                scheduled_for=impulse.created_at,
                cadence_reason_codes=(
                    AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON,
                    "technical_failure:retry",
                ),
                stimulus_event_refs=(source_ref.event_id,),
                authored_impulse_id=impulse.impulse_id,
                authored_outreach_thought=impulse.thought,
            )
        source_kind = (
            "post_silent"
            if event.event_type == "ClockAdvanced" and prior_trigger_id is not None
            else "long_silence"
            if event.event_type == "ClockAdvanced"
            and consideration_id.startswith(_LONG_SILENCE_CONSIDERATION_PREFIX)
            else "ambient_presence"
            if event.event_type == "ClockAdvanced"
            else "spontaneous_contact"
            if event.event_type == "ObservationRecorded"
            else domain_kind
            if domain_kind is not None
            else "situation_change"
            if event.event_type in _SITUATION_STIMULUS_EVENT_TYPES
            else "revisit_intention"
            if event.event_type == "ExecutionReceiptRecorded"
            and consideration_id.startswith("consideration:social-initiative:revisit:")
            else "expired_expectation"
            if event.event_type == "ExecutionReceiptRecorded"
            else "private_impression"
            if event.event_type == "PrivateImpressionAccepted"
            else "later_expression_refresh"
            if event.event_type == "ExpressionBeatAuthorized"
            and consideration_id.startswith(LATER_REFRESH_CONSIDERATION_PREFIX)
            else None
        )
        if source_kind is None:
            return None
        if (
            latest_message_revision > failed_audit.evaluated_world_revision
            and source_kind not in {"thread", "commitment", "revisit_intention"}
        ):
            return None
        if source_kind == "situation_change" and not situation_stimulus_is_observable(
            projection=projection,
            event=event,
            actor_ref=self._actor_ref,
        ):
            return None
        source_id = prior_trigger_id or f"retry:{source_ref.event_id}"
        if source_kind == "spontaneous_contact":
            message = next(
                (
                    item
                    for item in projection.message_observations
                    if item.world_revision == source_ref.world_revision
                ),
                None,
            )
            if message is None:
                return None
            source_id = message.observation_id
        elif source_kind in {"thread", "commitment"}:
            source_id = current_scheduled_domain_source_id(
                projection, source_kind=source_kind, source_event_ref=source_ref.event_id,
            )
            if source_id is None:
                return None
        elif source_kind == "expired_expectation":
            source_id = next(
                (
                    manifest.plan_id
                    for manifest in projection.expression_plan_manifests
                    if expired_expectation_consideration_id(manifest.plan_id) == consideration_id
                ),
                None,
            )
            if source_id is None:
                return None
        elif source_kind == "revisit_intention":
            active_revisit = next(
                (
                    item
                    for item in unfinished_revisits(projection, due_only=False)
                    if due_revisit_consideration_id(item.plan_id) == consideration_id
                ),
                None,
            )
            if active_revisit is not None:
                source_id = active_revisit.plan_id
            elif any(
                due_revisit_consideration_id(manifest.plan_id) == consideration_id
                for manifest in getattr(projection, "expression_plan_manifests", ())
            ):
                return None
            elif latest_message_revision > failed_audit.evaluated_world_revision:
                return None
            else:
                source_id = f"retry:{source_ref.event_id}"
        elif source_kind == "private_impression":
            impression = living_private_impression(
                projection, include_non_counterpart=True
            )
            if (
                impression is None
                or impression.origin.accepted_event_ref != source_ref.event_id
            ):
                return None
            source_id = impression.impression_id
        elif source_kind == "later_expression_refresh":
            source_id = later_refresh_action_id_matching(
                projection, consideration_id
            )
            if source_id is None:
                return None
        stimulus_event_refs = ()
        if source_kind == "situation_change":
            observable = await self._observable_stimulus_refs(
                projection,
                tuple(
                    item
                    for item in _situation_stimulus_refs(projection)
                    if event.logical_time
                    <= item.logical_time
                    < event.logical_time + _SITUATION_WINDOW
                    and item.world_revision >= source_ref.world_revision
                    and item.world_revision > latest_message_revision
                    and item.world_revision <= failed_audit.evaluated_world_revision
                ),
            )
            stimulus_event_refs = tuple(item.event_id for item in observable)
            if source_ref.event_id not in stimulus_event_refs:
                return None
        return await self._from_source(
            source_kind=source_kind,
            source_id=source_id,
            source_event_ref=source_ref.event_id,
            source_world_revision=source_ref.world_revision,
            consideration_id=consideration_id,
            scheduled_for=source_ref.logical_time,
            cadence_reason_codes=("technical_failure:retry",),
            stimulus_event_refs=stimulus_event_refs,
        )
    async def _later_expression_refresh(
        self,
        projection,
        logical_time: datetime,
        *,
        excluded_consideration_ids: frozenset[str],
    ):
        from .expression_reconsideration import expression_beat_is_gated
        for action in due_stale_later_actions(projection, logical_time):
            plan_id = getattr(action, "expression_plan_id", None)
            beat_id = getattr(action, "expression_beat_id", None)
            action_id = getattr(action, "action_id", None)
            if (
                not isinstance(plan_id, str)
                or not isinstance(beat_id, str)
                or not isinstance(action_id, str)
            ):
                continue
            if expression_beat_is_gated(
                projection=projection, plan_id=plan_id, beat_id=beat_id
            ):
                continue
            consideration_id = later_refresh_consideration_id(action_id)
            sibling_cids = {
                later_refresh_consideration_id(str(getattr(item, "action_id", "")))
                for item in getattr(projection, "actions", ())
                if getattr(item, "expression_plan_id", None) == plan_id
                and isinstance(getattr(item, "action_id", None), str)
            }
            if consideration_id in excluded_consideration_ids or (
                sibling_cids & excluded_consideration_ids
            ):
                continue
            if later_refresh_is_terminal(projection, action_id):
                continue
            existing = later_refresh_process(projection, action_id=action_id)
            if existing is not None:
                continue
            beat = next(
                (
                    item
                    for item in getattr(projection, "expression_beats", ())
                    if getattr(item, "beat_id", None) == beat_id
                ),
                None,
            )
            event_ref = getattr(beat, "event_ref", None) if beat is not None else None
            if not isinstance(event_ref, str) or not event_ref:
                continue
            committed = _committed_ref_by_id(projection, event_ref)
            if committed is None:
                continue
            return await self._from_source(
                source_kind="later_expression_refresh",
                source_id=action_id,
                source_event_ref=event_ref,
                source_world_revision=committed.world_revision,
                consideration_id=consideration_id,
                scheduled_for=action.not_before,
                cadence_reason_codes=("later_expression:stale_before_dispatch",),
            )
        return None
    async def _declared_attention_opportunity(
        self,
        projection,
        logical_time: datetime,
        *,
        excluded_consideration_ids: frozenset[str],
        allow_future: bool = False,
    ) -> SocialInitiativeOpportunity | None:
        expectation = await self._expired_expectation_contact(
            projection,
            logical_time,
            excluded_consideration_ids=excluded_consideration_ids,
            allow_future=allow_future,
        )
        leftover = await self._due_leftover_contact(
            projection,
            logical_time,
            excluded_consideration_ids=excluded_consideration_ids,
            allow_future=allow_future,
        )
        return min(
            (item for item in (expectation, leftover) if item is not None),
            key=lambda item: (item.scheduled_for or logical_time, item.consideration_id),
            default=None,
        )
    def _first_unanswered_proactive_plan(
        self,
        projection,
        *,
        latest_message_revision: int,
    ) -> tuple[int | None, str | None, dict[str, object]]:
        manifest_action_kind_by_plan_id: dict[str, object] = {}
        plan_id_by_action_id: dict[str, str] = {}
        for manifest in getattr(projection, "expression_plan_manifests", ()):
            beats = getattr(manifest, "beats", ())
            if not beats:
                continue
            first_action = getattr(beats[0], "action", None)
            manifest_action_kind_by_plan_id[manifest.plan_id] = getattr(
                first_action,
                "kind",
                getattr(first_action, "action_type", None),
            )
            for beat in beats:
                act = getattr(beat, "action", None)
                act_id = getattr(act, "action_id", None)
                if isinstance(act_id, str) and act_id:
                    plan_id_by_action_id[act_id] = manifest.plan_id
        completed_unanswered: list[tuple[int, str | None]] = []
        for item in getattr(projection, "trigger_processes", ()):
            if (
                getattr(item, "process_kind", None) == "proactive_action_deliberation"
                and getattr(item, "state", None) == "terminal"
                and str(getattr(item, "trigger_ref", "") or "").startswith(
                    "proactive-consideration:consideration:social-initiative:"
                )
                and str(getattr(item, "runtime_outcome_ref", "") or "").startswith(
                    "proactive:authorized:"
                )
                and getattr(item, "source_evidence_ref", None)
            ):
                src_rev = self._source_world_revision(
                    projection, str(item.source_evidence_ref)
                )
                if src_rev > latest_message_revision:
                    act_id = str(item.runtime_outcome_ref).removeprefix(
                        "proactive:authorized:"
                    )
                    completed_unanswered.append(
                        (src_rev, plan_id_by_action_id.get(act_id))
                    )
        if not completed_unanswered:
            return None, None, manifest_action_kind_by_plan_id
        completed_unanswered.sort(key=lambda pair: (pair[0], pair[1] or ""))
        first_rev, first_plan_id = completed_unanswered[0]
        return first_rev, first_plan_id, manifest_action_kind_by_plan_id

    async def _expired_expectation_contact(
        self,
        projection,
        logical_time: datetime,
        *,
        excluded_consideration_ids: frozenset[str],
        allow_future: bool = False,
    ):
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if getattr(projection, "message_observations", ())
            else 0
        )
        (
            first_proactive_expectation_revision,
            first_proactive_plan_id,
            manifest_action_kind_by_plan_id,
        ) = self._first_unanswered_proactive_plan(
            projection, latest_message_revision=latest_message_revision
        )
        for expired in unanswered_response_expectations(projection, due_only=not allow_future):
            consideration_id = expired_expectation_consideration_id(expired.plan_id)
            if consideration_id in excluded_consideration_ids:
                continue
            if self._terminal_consideration(projection, consideration_id):
                continue
            if (
                first_proactive_expectation_revision is not None
                and manifest_action_kind_by_plan_id.get(expired.plan_id)
                in {"proactive_message", "followup"}
                and expired.plan_id != first_proactive_plan_id
                and expired.receipt_world_revision > first_proactive_expectation_revision
            ):
                continue
            opportunity = await self._from_source(
                source_kind="expired_expectation",
                source_id=expired.plan_id,
                source_event_ref=expired.receipt_event_id,
                source_world_revision=expired.receipt_world_revision,
                consideration_id=consideration_id,
                scheduled_for=expired.not_before,
                cadence_reason_codes=("expectation:expired_unanswered",),
            )
            if opportunity is not None:
                return opportunity
        return None
    def _leftover_already_materialized(self, projection, *, thread) -> bool:
        values = thread.values
        return any(
            commitment.values.status in {"open", "due"}
            and commitment.values.subject_ref == values.subject_ref
            and commitment.values.due_window == values.due_window
            and commitment.values.anchor_evidence_refs == values.anchor_evidence_refs
            and any(
                action.action_id == commitment.values.fulfillment_contract.expected_action_id
                for action in projection.actions
            )
            for commitment in getattr(projection, "commitments", ())
        )
    async def _due_leftover_contact(
        self,
        projection,
        logical_time: datetime,
        *,
        excluded_consideration_ids: frozenset[str],
        allow_future: bool = False,
    ):
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if getattr(projection, "message_observations", ())
            else 0
        )
        candidates: list[tuple[datetime, object]] = []
        for thread in getattr(projection, "threads", ()):
            values = getattr(thread, "values", None)
            due = getattr(values, "due_window", None)
            conversation_ref = str(getattr(values, "conversation_ref", "") or "")
            subject_ref = str(getattr(values, "subject_ref", "") or "")
            if (
                getattr(values, "status", None) != "open"
                or due is None
                or conversation_ref.startswith("clock:")
                or subject_ref.startswith("event:life-aftermath:settlement:")
                or (not allow_future and logical_time < due.opens_at)
                or logical_time >= due.closes_at
                or self._leftover_already_materialized(projection, thread=thread)
            ):
                continue
            latest = next(
                (
                    item
                    for item in reversed(getattr(projection, "thread_transitions", ()))
                    if item.thread_id == thread.thread_id
                    and item.entity_revision == thread.entity_revision
                    and item.values_after == values
                ),
                None,
            )
            if latest is None:
                continue
            schedule_sources = thread_due_schedule_sources(projection, thread=thread)
            if not schedule_sources:
                continue
            consideration_id = due_thread_consideration_id(
                thread.thread_id, schedule_event_ref=schedule_sources[0]
            )
            if consideration_id in excluded_consideration_ids:
                continue
            if self._terminal_consideration(projection, consideration_id):
                continue
            all_thread_consideration_refs = {
                "proactive-consideration:" + due_thread_consideration_id(thread.thread_id),
                *(
                    "proactive-consideration:"
                    + due_thread_consideration_id(
                        thread.thread_id, schedule_event_ref=t.accepted_event_ref
                    )
                    for t in getattr(projection, "thread_transitions", ())
                    if t.thread_id == thread.thread_id
                ),
            }
            if any(
                getattr(item, "process_kind", None) == "proactive_action_deliberation"
                and getattr(item, "state", None) == "terminal"
                and getattr(item, "trigger_ref", None) in all_thread_consideration_refs
                and str(getattr(item, "runtime_outcome_ref", "") or "").startswith(
                    "proactive:authorized:"
                )
                and getattr(item, "source_evidence_ref", None)
                and self._source_world_revision(projection, str(item.source_evidence_ref))
                > latest_message_revision
                for item in getattr(projection, "trigger_processes", ())
            ):
                continue
            if self._terminal_consideration(
                projection,
                due_thread_consideration_id(thread.thread_id),
                source_event_refs=frozenset(schedule_sources),
            ):
                continue
            if self._terminal_legacy_domain_consideration(
                projection, source_kind="thread", source_event_refs=schedule_sources,
            ):
                continue
            opportunity = await self._from_source(
                source_kind="thread",
                source_id=thread.thread_id,
                source_event_ref=latest.accepted_event_ref,
                source_world_revision=self._source_world_revision(
                    projection, latest.accepted_event_ref
                ),
                consideration_id=consideration_id,
                scheduled_for=due.opens_at,
                cadence_reason_codes=("leftover:due_thread",),
            )
            if opportunity is not None:
                candidates.append((due.opens_at, opportunity))
        for commitment in getattr(projection, "commitments", ()):
            values = getattr(commitment, "values", None)
            due = getattr(values, "due_window", None)
            bound_action = next(
                (
                    item
                    for item in projection.actions
                    if item.action_id
                    == getattr(
                        getattr(values, "fulfillment_contract", None),
                        "expected_action_id",
                        None,
                    )
                ),
                None,
            )
            if (
                getattr(values, "status", None) not in {"open", "due"}
                or due is None
                or (not allow_future and logical_time < due.opens_at)
                or logical_time >= due.closes_at
                or bound_action is not None
            ):
                continue
            latest = next(
                (
                    item
                    for item in reversed(getattr(projection, "commitment_transitions", ()))
                    if item.commitment_id == commitment.commitment_id
                    and item.entity_revision == commitment.entity_revision
                    and item.values_after == values
                ),
                None,
            )
            if latest is None:
                continue
            consideration_id = due_commitment_consideration_id(commitment.commitment_id)
            if consideration_id in excluded_consideration_ids:
                continue
            if self._terminal_consideration(projection, consideration_id):
                continue
            if self._terminal_legacy_domain_consideration(
                projection,
                source_kind="commitment",
                source_event_refs=tuple(
                    item.accepted_event_ref
                    for item in projection.commitment_transitions
                    if item.commitment_id == commitment.commitment_id
                    and item.values_after.due_window == due
                    and item.values_after.status in {"open", "due"}
                ),
            ):
                continue
            opportunity = await self._from_source(
                source_kind="commitment",
                source_id=commitment.commitment_id,
                source_event_ref=latest.accepted_event_ref,
                source_world_revision=self._source_world_revision(
                    projection, latest.accepted_event_ref
                ),
                consideration_id=consideration_id,
                scheduled_for=due.opens_at,
                cadence_reason_codes=("leftover:due_commitment",),
            )
            if opportunity is not None:
                candidates.append((due.opens_at, opportunity))
        (
            first_proactive_revisit_revision,
            first_proactive_revisit_plan_id,
            manifest_action_kind_by_plan_id,
        ) = self._first_unanswered_proactive_plan(
            projection, latest_message_revision=latest_message_revision
        )
        for leftover in unfinished_revisits(projection, due_only=not allow_future):
            consideration_id = due_revisit_consideration_id(leftover.plan_id)
            if (
                first_proactive_revisit_revision is not None
                and manifest_action_kind_by_plan_id.get(leftover.plan_id)
                in {"proactive_message", "followup"}
                and leftover.plan_id != first_proactive_revisit_plan_id
                and leftover.receipt_world_revision > first_proactive_revisit_revision
            ):
                continue
            if (
                consideration_id not in excluded_consideration_ids
                and not self._terminal_consideration(projection, consideration_id)
            ):
                opportunity = await self._from_source(
                    source_kind="revisit_intention",
                    source_id=leftover.plan_id,
                    source_event_ref=leftover.receipt_event_id,
                    source_world_revision=leftover.receipt_world_revision,
                    consideration_id=consideration_id,
                    scheduled_for=leftover.not_before,
                    cadence_reason_codes=("leftover:due_revisit",),
                )
                if opportunity is not None:
                    candidates.append((leftover.not_before, opportunity))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1].source_id))
        return candidates[0][1]
    def _terminal_legacy_domain_consideration(
        self, projection, *, source_kind: str, source_event_refs: tuple[str, ...],
    ) -> bool:
        return any(
            self._terminal_consideration(
                projection,
                "consideration:proactive:" + hashlib.sha256(
                    json.dumps(
                        {"source": ref, "kind": source_kind},
                        ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                    ).encode()
                ).hexdigest(),
                source_event_refs=frozenset({ref}),
            )
            for ref in source_event_refs
        )
    def _terminal_consideration(
        self,
        projection,
        consideration_id: str,
        *,
        source_event_refs: frozenset[str] | None = None,
    ) -> bool:
        prefix = "proactive-consideration:" + consideration_id
        existing = next(
            (
                item
                for item in getattr(projection, "trigger_processes", ())
                if item.process_kind == "proactive_action_deliberation"
                and item.trigger_ref == prefix
                and (
                    source_event_refs is None
                    or item.source_evidence_ref in source_event_refs
                )
            ),
            None,
        )
        return existing is not None and existing.state == "terminal"
    async def _adopt_private_impression(
        self,
        projection,
        *,
        excluded_consideration_ids: frozenset[str],
        timing: SocialInitiativeOpportunity,
    ) -> SocialInitiativeOpportunity | None:
        if unanswered_proactive_outreach_count(projection) >= 1:
            return None
        impression = living_private_impression(projection)
        if impression is None:
            return None
        consideration_id = private_impression_consideration_id(impression.impression_id)
        if consideration_id in excluded_consideration_ids:
            return None
        if self._terminal_consideration(projection, consideration_id):
            return None
        origin_ref = impression.origin.accepted_event_ref
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if projection.message_observations
            else 0
        )
        source_world_revision = self._source_world_revision(projection, origin_ref)
        if latest_message_revision > source_world_revision:
            return None
        reason_codes = timing.cadence_reason_codes
        if PRIVATE_IMPRESSION_OCCASION_REASON not in reason_codes:
            reason_codes = (PRIVATE_IMPRESSION_OCCASION_REASON, *reason_codes)
        return await self._from_source(
            source_kind="private_impression",
            source_id=impression.impression_id,
            source_event_ref=origin_ref,
            source_world_revision=source_world_revision,
            consideration_id=consideration_id,
            consideration_epoch=timing.consideration_epoch,
            scheduled_for=timing.scheduled_for,
            cadence_reason_codes=reason_codes,
            stimulus_event_refs=timing.stimulus_event_refs,
        )
    def _source_world_revision(self, projection, event_id: str) -> int:
        ref = _committed_ref_by_id(projection, event_id)
        return getattr(ref, "world_revision", 1)
    def _ambient_window_closed(self, *, elapsed_seconds: float) -> bool:
        return (
            elapsed_seconds
            >= self._policy.spontaneous_expiry_seconds + _AMBIENT_EXPIRY_GRACE_SECONDS
        )
    def _shared_outreach_processes(self, projection):
        seen_considerations: set[str] = set()
        for process in getattr(projection, "trigger_processes", ()):
            if process.process_kind != "proactive_action_deliberation":
                continue
            if not process.trigger_ref.startswith("proactive-consideration:"):
                continue
            outcome = str(getattr(process, "runtime_outcome_ref", "") or "")
            if getattr(process, "state", None) == "terminal" and (
                outcome.startswith("proactive:deliberation-failed:")
                or outcome == "proactive:grounding-rejected"
            ):
                continue
            consideration_id = process.trigger_ref.removeprefix(
                "proactive-consideration:"
            )
            if not (
                is_shared_outreach_consideration_id(consideration_id)
                or outcome.startswith("proactive:authorized:")
            ):
                continue
            if consideration_id in seen_considerations:
                continue
            seen_considerations.add(consideration_id)
            yield process, consideration_id
    def _shared_outreach_effective_time(
        self, projection, process
    ) -> datetime | None:
        candidates: list[datetime] = []
        source_ref = _committed_ref_by_id(projection, process.source_evidence_ref)
        if source_ref is not None and isinstance(source_ref.logical_time, datetime):
            candidates.append(source_ref.logical_time)
        outcome = str(getattr(process, "runtime_outcome_ref", "") or "")
        if outcome.startswith("proactive:authorized:"):
            action_id = outcome.removeprefix("proactive:authorized:")
            action = lookup_first(
                getattr(projection, "actions", ()), "action_id", action_id
            )
            action_at = getattr(action, "logical_time", None) if action is not None else None
            if isinstance(action_at, datetime):
                candidates.append(action_at)
        lease = getattr(process, "claim_lease", None)
        acquired_at = getattr(lease, "acquired_at", None) if lease is not None else None
        if isinstance(acquired_at, datetime):
            candidates.append(acquired_at)
        return max(candidates) if candidates else None
    def _shared_outreach_uses_on_local_day(
        self, projection, logical_time: datetime
    ) -> int:
        day = _local_day_key(
            logical_time, timezone_name=self._policy.local_timezone
        )
        count = 0
        for process, _consideration_id in self._shared_outreach_processes(projection):
            effective_at = self._shared_outreach_effective_time(projection, process)
            if effective_at is None:
                continue
            if _local_day_key(
                effective_at, timezone_name=self._policy.local_timezone
            ) == day:
                count += 1
        return count
    def _last_shared_outreach_at(self, projection) -> datetime | None:
        latest: datetime | None = None
        for process, _consideration_id in self._shared_outreach_processes(projection):
            effective_at = self._shared_outreach_effective_time(projection, process)
            if effective_at is None:
                continue
            if latest is None or effective_at > latest:
                latest = effective_at
        return latest
    def _shared_outreach_silent_streak(self, projection) -> int:
        streak = 0
        for process, _consideration_id in reversed(
            tuple(self._shared_outreach_processes(projection))
        ):
            if process.state != "terminal":
                continue
            outcome = str(getattr(process, "runtime_outcome_ref", "") or "")
            if outcome == "proactive:silent":
                streak += 1
                continue
            if outcome.startswith("proactive:authorized:"):
                break
            # Technical failures (e.g. proactive:source-binding-invalid) are not a
            # character decision to speak and must not erase a silent-restraint streak.
            continue
        return streak
    def _resolved_outreach_impulse_store(self) -> CharacterOutreachImpulseStore:
        return self._outreach_impulse_store or outreach_impulse_store_for_ledger(
            self._ledger
        )
    async def _lookup_outreach_impulse_by_source(
        self, source_event_ref: str
    ) -> CharacterOutreachImpulse | None:
        store = self._resolved_outreach_impulse_store()
        if getattr(self._ledger, "blocks_event_loop", False):
            return await asyncio.to_thread(store.get_by_source_event, source_event_ref)
        return store.get_by_source_event(source_event_ref)
    async def _authored_outreach_impulse_contact(
        self,
        projection,
        logical_time: datetime,
        *,
        excluded_consideration_ids: frozenset[str],
        allow_future: bool = False,
        allowed_purposes: frozenset[str] | None = None,
    ) -> SocialInitiativeOpportunity | None:
        store = self._resolved_outreach_impulse_store()
        active = (
            await asyncio.to_thread(
                store.list_active, actor_ref=self._actor_ref, now=logical_time
            )
            if getattr(self._ledger, "blocks_event_loop", False)
            else store.list_active(actor_ref=self._actor_ref, now=logical_time)
        )
        if not active:
            return None
        # Prioritize her own lived life & inner thoughts over external surfing shares,
        # and throttle repeated external_perception_attention outreach to at most once
        # every 18 hours so Bilibili/news shares never starve out real-life contact.
        ordered_active = sorted(
            active,
            key=lambda item: (
                1 if item.source_purpose == "external_perception_attention" else 0,
                item.created_at,
                item.impulse_id,
            ),
        )
        ext_cooldown_blocked = False
        if allowed_purposes is None and any(
            item.source_purpose == "external_perception_attention" for item in ordered_active
        ):
            latest_ext_fn = getattr(store, "latest_consumed_at", None)
            if callable(latest_ext_fn):
                latest_ext = (
                    await asyncio.to_thread(
                        latest_ext_fn,
                        actor_ref=self._actor_ref,
                        source_purpose="external_perception_attention",
                    )
                    if getattr(self._ledger, "blocks_event_loop", False)
                    else latest_ext_fn(
                        actor_ref=self._actor_ref,
                        source_purpose="external_perception_attention",
                    )
                )
                if (
                    latest_ext is not None
                    and (logical_time - latest_ext).total_seconds() < 18 * 3600
                ):
                    ext_cooldown_blocked = True
        for impulse in ordered_active:
            if allowed_purposes is not None and impulse.source_purpose not in allowed_purposes:
                continue
            if (
                ext_cooldown_blocked
                and impulse.source_purpose == "external_perception_attention"
            ):
                continue
            if not allow_future and impulse.created_at > logical_time:
                continue
            committed = _committed_ref_by_id(projection, impulse.source_event_ref)
            if committed is None or committed.payload_hash != impulse.source_event_hash:
                continue
            located = await self._lookup(impulse.source_event_ref)
            if located is None:
                continue
            event = located[0]
            if (
                event.event_type not in AUTHORED_OUTREACH_SOURCE_EVENT_TYPES
                or event.payload_hash != impulse.source_event_hash
            ):
                continue
            if (
                event.event_type in _ACTOR_SCOPED_SITUATION_EVENT_TYPES
                and not situation_stimulus_is_observable(
                    projection=projection,
                    event=event,
                    actor_ref=self._actor_ref,
                )
            ):
                continue
            consideration_id = authored_outreach_consideration_id(
                impulse_id=impulse.impulse_id
            )
            if consideration_id in excluded_consideration_ids:
                continue
            if self._terminal_consideration(projection, consideration_id):
                continue
            opportunity = await self._from_source(
                source_kind="situation_change",
                source_id=f"authored-outreach-impulse:{impulse.impulse_id}",
                source_event_ref=impulse.source_event_ref,
                source_world_revision=committed.world_revision,
                consideration_id=consideration_id,
                scheduled_for=impulse.created_at,
                cadence_reason_codes=(
                    AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON,
                    f"outreach_source:{impulse.source_purpose}",
                ),
                stimulus_event_refs=(impulse.source_event_ref,),
                authored_impulse_id=impulse.impulse_id,
                authored_outreach_thought=impulse.thought,
            )
            if opportunity is not None:
                return opportunity
        return None
    def _shared_outreach_budget_allows(
        self, projection, logical_time: datetime
    ) -> bool:
        if self._policy.shared_outreach_daily_limit <= 0:
            return False
        uses_today = self._shared_outreach_uses_on_local_day(projection, logical_time)
        if uses_today >= self._policy.shared_outreach_daily_limit:
            return False
        last_at = self._last_shared_outreach_at(projection)
        if last_at is not None:
            required = self._policy.shared_outreach_min_interval_seconds
            if (
                self._shared_outreach_silent_streak(projection)
                >= self._policy.shared_outreach_silent_streak_threshold
            ):
                required += self._policy.shared_outreach_silent_extra_cooldown_seconds
            if (logical_time - last_at).total_seconds() < required:
                return False
        return True
    async def _latest_user_observation_source(self, projection):
        if not projection.message_observations:
            return None
        latest = projection.message_observations[-1]
        source = await self._lookup(f"event:observation:{latest.observation_id}")
        if source is None:
            ref = _observation_ref_for_revision(projection, latest.world_revision)
            source = await self._lookup(ref.event_id) if ref is not None else None
        if source is None or source[0].event_type != "ObservationRecorded":
            return None
        return latest, source
    async def _counterpart_interaction_situation_contact(
        self,
        projection,
        logical_time: datetime,
        *,
        excluded_consideration_ids: frozenset[str],
        allow_future: bool = False,
    ):
        observed = await self._latest_user_observation_source(projection)
        if observed is None:
            return None
        latest_message_revision = (
            projection.message_observations[-1].world_revision
            if projection.message_observations
            else 0
        )
        counterpart_settlement_refs: set[str] = set()
        for occ in getattr(projection, "world_occurrences", ()):
            if getattr(occ, "status", None) != "settled":
                continue
            settlement_ref = getattr(occ, "settlement_event_ref", None)
            if not isinstance(settlement_ref, str) or not settlement_ref:
                continue
            participants = tuple(getattr(occ, "participant_refs", ()) or ())
            if self._actor_ref not in participants:
                continue
            occ_id = str(getattr(occ, "occurrence_id", "") or "")
            if any(str(p).startswith("user:") for p in participants) or occ_id.startswith(
                "occurrence:life-aftermath:counterpart-ix-"
            ):
                counterpart_settlement_refs.add(settlement_ref)
        if not counterpart_settlement_refs:
            return None
        candidate_refs = sorted(
            (
                ref
                for sref in counterpart_settlement_refs
                if (ref := _committed_ref_by_id(projection, sref)) is not None
                and ref.world_revision > latest_message_revision
                and (allow_future or ref.logical_time <= logical_time)
            ),
            key=lambda item: (item.logical_time, item.world_revision, item.event_id),
        )
        for ref in candidate_refs:
            consideration_id = counterpart_interaction_consideration_id(
                settlement_event_id=ref.event_id
            )
            if consideration_id in excluded_consideration_ids:
                continue
            if self._terminal_consideration(projection, consideration_id):
                continue
            if self._terminal_consideration(
                projection,
                situation_independent_consideration_id(
                    stimulus_anchor_event_id=ref.event_id
                ),
            ):
                continue
            observable = await self._observable_stimulus_refs(
                projection,
                tuple(
                    item
                    for item in _situation_stimulus_refs(projection)
                    if ref.logical_time
                    <= item.logical_time
                    < ref.logical_time + _SITUATION_WINDOW
                    and item.world_revision >= ref.world_revision
                    and item.world_revision > latest_message_revision
                ),
            )
            stimulus_event_refs = tuple(item.event_id for item in observable)
            if not stimulus_event_refs or stimulus_event_refs[0] != ref.event_id:
                stimulus_event_refs = (ref.event_id,)
            return await self._from_source(
                source_kind="situation_change",
                source_id="counterpart-interaction:" + ref.event_id,
                source_event_ref=ref.event_id,
                source_world_revision=ref.world_revision,
                consideration_id=consideration_id,
                scheduled_for=ref.logical_time,
                cadence_reason_codes=(
                    COUNTERPART_INTERACTION_OCCASION_REASON,
                    "stimulus:situation_change",
                ),
                stimulus_event_refs=stimulus_event_refs,
            )
        return None
    async def _situation_independent_contact(
        self,
        projection,
        logical_time: datetime,
        *,
        excluded_consideration_ids: frozenset[str],
        record_draw: bool = True,
        allow_future: bool = False,
    ):
        del record_draw  # No delay table; due at the stimulus cluster time.
        if self._policy.inside_out_outreach_only:
            return None
        if is_overnight_local(logical_time):
            return None
        if self._policy.consideration_band_override_seconds is not None:
            return None
        if not self._shared_outreach_budget_allows(projection, logical_time):
            return None
        observed = await self._latest_user_observation_source(projection)
        if observed is None:
            return None
        refs = await self._recent_observable_situation_refs(projection, logical_time)
        if not refs:
            return None
        has_mintable = False
        for event_id in refs:
            located = await self._lookup(event_id)
            if located is None:
                continue
            if located[0].event_type in _INDEPENDENT_SITUATION_MINT_EVENT_TYPES:
                has_mintable = True
                break
        if not has_mintable:
            return None
        anchor_id = refs[0]
        anchor_located = await self._lookup(anchor_id)
        if anchor_located is None:
            return None
        anchor = anchor_located[0]
        if logical_time < anchor.logical_time and not allow_future:
            return None
        consideration_id = situation_independent_consideration_id(
            stimulus_anchor_event_id=anchor.event_id
        )
        if consideration_id in excluded_consideration_ids:
            return None
        if self._terminal_consideration(projection, consideration_id):
            return None
        return await self._from_source(
            source_kind="situation_change",
            source_id="situation-independent:" + anchor.event_id,
            source_event_ref=anchor.event_id,
            source_world_revision=self._source_world_revision(
                projection, anchor.event_id
            ),
            consideration_id=consideration_id,
            scheduled_for=anchor.logical_time,
            cadence_reason_codes=(
                SHARED_OUTREACH_BUDGET_REASON,
                SITUATION_INDEPENDENT_OCCASION_REASON,
                "stimulus:situation_change",
            ),
            stimulus_event_refs=refs,
        )
    async def _long_silence_contact(
        self,
        projection,
        logical_time: datetime,
        *,
        excluded_consideration_ids: frozenset[str],
        record_draw: bool = True,
        allow_future: bool = False,
    ):
        if self._policy.inside_out_outreach_only:
            return None
        if is_overnight_local(logical_time):
            return None
        if self._policy.consideration_band_override_seconds is not None:
            return None
        if not self._shared_outreach_budget_allows(projection, logical_time):
            return None
        observed = await self._latest_user_observation_source(projection)
        if observed is None:
            return None
        latest, source = observed
        elapsed = (logical_time - source[0].logical_time).total_seconds()
        if not self._ambient_window_closed(elapsed_seconds=elapsed):
            return None
        try:
            pending = pending_response_expectation(projection)
        except (TypeError, ValueError, AttributeError):
            pending = None
        if pending is not None:
            return None
        delay_low, delay_high = self._policy.long_silence_delay_band_seconds
        mid = (delay_low + delay_high) // 2
        candidates = tuple(dict.fromkeys((delay_low, mid, delay_high)))
        earliest_possible = source[0].logical_time + timedelta(
            seconds=self._policy.spontaneous_expiry_seconds + delay_low
        )
        if logical_time < earliest_possible and not allow_future:
            return None
        weights = {f"delay:{seconds}": 3_333 for seconds in candidates}
        if len(candidates) == 3:
            weights = {
                f"delay:{candidates[0]}": 2_500,
                f"delay:{candidates[1]}": 5_000,
                f"delay:{candidates[2]}": 2_500,
            }
        attempt_id = (
            "social-initiative:long-silence:"
            + hashlib.sha256(
                json.dumps(
                    {
                        "source_event_ref": source[0].event_id,
                        "delay_candidates_seconds": candidates,
                        "policy": "long-silence.1",
                    },
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
        )
        draw = await self._recorded_random_draw(projection, attempt_id)
        if draw is None and not record_draw:
            earliest = source[0].logical_time + timedelta(
                seconds=self._policy.spontaneous_expiry_seconds + delay_low
            )
            if logical_time < earliest and not allow_future:
                return None
            local_day = _local_day_key(
                earliest, timezone_name=self._policy.local_timezone
            )
            consideration_id = long_silence_consideration_id(
                observation_id=latest.observation_id,
                local_day=local_day,
                delay_seconds=delay_low,
            )
            if consideration_id in excluded_consideration_ids:
                return None
            if self._terminal_consideration(projection, consideration_id):
                return None
            return SocialInitiativeOpportunity(
                source_kind="long_silence",
                source_id=f"long-silence:peek:{local_day}",
                source_event_ref=source[0].event_id,
                source_event_hash=source[0].payload_hash,
                source_world_revision=latest.world_revision,
                trace_id=source[0].trace_id,
                correlation_id=source[0].correlation_id,
                created_at=source[0].created_at,
                consideration_id=consideration_id,
                scheduled_for=earliest,
                cadence_reason_codes=(
                    SHARED_OUTREACH_BUDGET_REASON,
                    LONG_SILENCE_OCCASION_REASON,
                ),
            )
        if draw is None:
            draw_kwargs = dict(
                attempt_id=attempt_id,
                candidate_refs=tuple(f"delay:{seconds}" for seconds in candidates),
                candidate_weights=weights,
                weight_policy_version="long-silence.1",
                catalog_version="social-initiative-long-silence.1",
                logical_time=logical_time,
                seed_instant=source[0].logical_time,
                actor="system:social-initiative",
                trace_id=source[0].trace_id,
                correlation_id=source[0].correlation_id,
            )
            draw = (
                await asyncio.to_thread(self._random.draw, **draw_kwargs)
                if self._ledger.blocks_event_loop
                else self._random.draw(**draw_kwargs)
            )
        try:
            delay_seconds = int(draw.selected_candidate_ref.removeprefix("delay:"))
        except (AttributeError, ValueError):
            raise ValueError("long silence cadence draw did not select a delay")
        if delay_seconds not in candidates:
            raise ValueError("long silence cadence draw selected an unknown delay")
        chosen_scheduled_for: datetime | None = None
        chosen_local_day: str | None = None
        chosen_consideration_id: str | None = None
        for epoch in range(4):
            candidate_scheduled = source[0].logical_time + timedelta(
                seconds=self._policy.spontaneous_expiry_seconds + delay_seconds * (epoch + 1)
            )
            if logical_time < candidate_scheduled and not allow_future:
                break
            candidate_day = _local_day_key(
                candidate_scheduled, timezone_name=self._policy.local_timezone
            )
            candidate_cid = long_silence_consideration_id(
                observation_id=latest.observation_id,
                local_day=candidate_day,
                delay_seconds=delay_seconds if epoch == 0 else delay_seconds * (epoch + 1),
            )
            if candidate_cid in excluded_consideration_ids:
                continue
            if self._terminal_consideration(projection, candidate_cid):
                continue
            chosen_scheduled_for = candidate_scheduled
            chosen_local_day = candidate_day
            chosen_consideration_id = candidate_cid
            break
        if (
            chosen_scheduled_for is None
            or chosen_local_day is None
            or chosen_consideration_id is None
        ):
            return None
        scheduled_for = chosen_scheduled_for
        local_day = chosen_local_day
        consideration_id = chosen_consideration_id
        clock_ref = _clock_ref_in_window(
            projection, scheduled_for=scheduled_for, logical_time=logical_time
        )
        if clock_ref is None:
            return None
        return await self._from_source(
            source_kind="long_silence",
            source_id=f"long-silence:{local_day}",
            source_event_ref=clock_ref.event_id,
            source_world_revision=clock_ref.world_revision,
            consideration_id=consideration_id,
            scheduled_for=scheduled_for,
            cadence_reason_codes=(
                SHARED_OUTREACH_BUDGET_REASON,
                LONG_SILENCE_OCCASION_REASON,
            ),
        )
    async def _counterpart_care_fact_contact(
        self,
        projection,
        logical_time: datetime,
        *,
        excluded_consideration_ids: frozenset[str],
        allow_future: bool = False,
    ) -> SocialInitiativeOpportunity | None:
        if self._policy.inside_out_outreach_only:
            return None
        if not allow_future and is_overnight_local(logical_time):
            return None
        if self._policy.consideration_band_override_seconds is not None:
            return None
        if not self._shared_outreach_budget_allows(projection, logical_time):
            return None
        try:
            pending = pending_response_expectation(projection)
        except (TypeError, ValueError, AttributeError):
            pending = None
        if pending is not None:
            return None
        observed = await self._latest_user_observation_source(projection)
        latest_inbound_time = observed[1][0].logical_time if observed is not None else None
        if (
            latest_inbound_time is not None
            and (logical_time - latest_inbound_time) < timedelta(hours=4)
            and not allow_future
        ):
            return None
        facts = getattr(projection, "facts", ()) or ()
        candidates: list[tuple[datetime, str, str]] = []
        tz = ZoneInfo(self._policy.local_timezone)
        for fact in facts:
            values = getattr(fact, "values", None)
            origin = getattr(fact, "origin", None)
            fact_id = getattr(fact, "fact_id", None)
            accepted_ref = getattr(origin, "accepted_event_ref", None)
            if (
                values is None
                or not isinstance(fact_id, str)
                or not fact_id
                or not isinstance(accepted_ref, str)
                or not accepted_ref
                or getattr(values, "status", None) != "active"
                or getattr(values, "privacy_class", None) == "withhold"
                or not str(getattr(values, "subject_ref", "") or "").startswith("user:")
                or getattr(values, "predicate_code", None) not in _COUNTERPART_CARE_FACT_PREDICATES
            ):
                continue
            base_time = getattr(fact, "updated_at", None) or getattr(fact, "committed_at", None)
            if not isinstance(base_time, datetime):
                continue
            if (logical_time - base_time) > timedelta(days=5):
                continue
            cid = counterpart_care_consideration_id(
                fact_id=fact_id,
                accepted_event_ref=accepted_ref,
            )
            if cid in excluded_consideration_ids or self._terminal_consideration(projection, cid):
                continue
            digest_int = int(
                hashlib.sha256(f"care-delay.1:{fact_id}:{accepted_ref}".encode()).hexdigest()[:8],
                16,
            )
            delay_seconds = 50_400 + (digest_int % 43_201)  # 14h .. 26h
            scheduled_for = base_time + timedelta(seconds=delay_seconds)
            if latest_inbound_time is not None and scheduled_for < latest_inbound_time + timedelta(hours=4):
                scheduled_for = latest_inbound_time + timedelta(hours=4)
            if is_overnight_local(scheduled_for) or scheduled_for.astimezone(tz).hour < 8:
                local_sched = scheduled_for.astimezone(tz)
                morning_offset = 23 + (digest_int % 152)  # 08:23 .. 10:54 local
                scheduled_for = local_sched.replace(
                    hour=8 + (morning_offset // 60),
                    minute=morning_offset % 60,
                    second=0,
                    microsecond=0,
                ).astimezone(timezone.utc)
            if logical_time < scheduled_for and not allow_future:
                continue
            candidates.append((scheduled_for, fact_id, cid))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[2]))
        scheduled_for, fact_id, consideration_id = candidates[0]
        if logical_time < scheduled_for and allow_future:
            anchor = observed[1][0] if observed is not None else None
            if anchor is None and projection.committed_world_event_refs:
                anchor_ref = projection.committed_world_event_refs[-1]
                return SocialInitiativeOpportunity(
                    source_kind="ambient_presence",
                    source_id=f"counterpart-care:peek:{fact_id}",
                    source_event_ref=anchor_ref.event_id,
                    source_event_hash=anchor_ref.payload_hash,
                    source_world_revision=anchor_ref.world_revision,
                    trace_id="trace:social-initiative:counterpart-care",
                    correlation_id="correlation:social-initiative:counterpart-care",
                    created_at=anchor_ref.logical_time,
                    consideration_id=consideration_id,
                    scheduled_for=scheduled_for,
                    cadence_reason_codes=(
                        SHARED_OUTREACH_BUDGET_REASON,
                        COUNTERPART_CARE_OCCASION_REASON,
                    ),
                )
            if anchor is not None:
                return SocialInitiativeOpportunity(
                    source_kind="ambient_presence",
                    source_id=f"counterpart-care:peek:{fact_id}",
                    source_event_ref=anchor.event_id,
                    source_event_hash=anchor.payload_hash,
                    source_world_revision=projection.world_revision,
                    trace_id=anchor.trace_id,
                    correlation_id=anchor.correlation_id,
                    created_at=anchor.created_at,
                    consideration_id=consideration_id,
                    scheduled_for=scheduled_for,
                    cadence_reason_codes=(
                        SHARED_OUTREACH_BUDGET_REASON,
                        COUNTERPART_CARE_OCCASION_REASON,
                    ),
                )
            return None
        clock_ref = _clock_ref_in_window(
            projection, scheduled_for=scheduled_for, logical_time=logical_time
        )
        if clock_ref is None:
            return None
        return await self._from_source(
            source_kind="ambient_presence",
            source_id=f"counterpart-care:{fact_id}",
            source_event_ref=clock_ref.event_id,
            source_world_revision=clock_ref.world_revision,
            consideration_id=consideration_id,
            scheduled_for=scheduled_for,
            cadence_reason_codes=(
                SHARED_OUTREACH_BUDGET_REASON,
                COUNTERPART_CARE_OCCASION_REASON,
            ),
        )
    def _is_hot_chat_dropoff(
        self, projection, *, latest_obs, latest_source_time: datetime
    ) -> bool:
        if (
            self._policy.hot_chat_continuation_seconds is None
            or self._policy.consideration_band_override_seconds is not None
            or len(projection.message_observations) < 2
        ):
            return False
        prev_obs = projection.message_observations[-2]
        prev_ref = _observation_ref_for_revision(projection, prev_obs.world_revision)
        if prev_ref is None:
            return False
        turn_gap = (latest_source_time - prev_ref.logical_time).total_seconds()
        if not (0 <= turn_gap <= 600):
            return False
        replied_after_latest = any(
            getattr(action, "kind", None) == "reply"
            and getattr(action, "state", None) not in {"failed", "cancelled", "expired"}
            and getattr(action, "world_revision", 0) > latest_obs.world_revision
            for action in getattr(projection, "actions", ())
        )
        if not replied_after_latest:
            return False
        if unfinished_revisits(projection, due_only=False):
            return False
        return True
    async def _spontaneous_contact(
        self,
        projection,
        logical_time: datetime,
        *,
        record_draw: bool = True,
        allow_future: bool = False,
    ):
        if (
            self._policy.inside_out_outreach_only
            and self._policy.consideration_band_override_seconds is None
        ):
            return None
        if is_overnight_local(logical_time):
            return None
        if not projection.message_observations:
            return None
        latest = projection.message_observations[-1]
        source = await self._lookup(f"event:observation:{latest.observation_id}")
        if source is None:
            ref = _observation_ref_for_revision(projection, latest.world_revision)
            source = await self._lookup(ref.event_id) if ref is not None else None
        if source is None or source[0].event_type != "ObservationRecorded":
            return None
        elapsed = (logical_time - source[0].logical_time).total_seconds()
        try:
            pending = pending_response_expectation(projection)
        except (TypeError, ValueError, AttributeError):
            pending = None
        if pending is not None:
            return None
        if unanswered_proactive_outreach_count(projection) >= 1:
            return None
        hot_dropoff = (
            elapsed < self._policy.spontaneous_idle_seconds
            and self._is_hot_chat_dropoff(
                projection,
                latest_obs=latest,
                latest_source_time=source[0].logical_time,
            )
        )
        if not hot_dropoff and elapsed < self._policy.spontaneous_idle_seconds:
            return None
        if elapsed >= self._policy.spontaneous_expiry_seconds:
            if self._policy.consideration_band_override_seconds is not None:
                return None
            if elapsed >= self._policy.spontaneous_expiry_seconds + _AMBIENT_EXPIRY_GRACE_SECONDS:
                return None
        profile = self._context.compile(projection=projection, logical_time=logical_time)
        if hot_dropoff and self._policy.hot_chat_continuation_seconds is not None:
            hot_low, hot_high = self._policy.hot_chat_continuation_seconds
            if elapsed < hot_low and not allow_future:
                return None
            hot_mid = (hot_low + hot_high) // 2
            hot_candidates = tuple(dict.fromkeys((hot_low, hot_mid, hot_high)))
            hot_weights = (
                {
                    f"delay:{hot_candidates[0]}": 3_500,
                    f"delay:{hot_candidates[1]}": 4_500,
                    f"delay:{hot_candidates[2]}": 2_000,
                }
                if len(hot_candidates) == 3
                else {f"delay:{sec}": 10_000 // len(hot_candidates) for sec in hot_candidates}
            )
            profile = SocialInitiativeDecisionProfile(
                consideration_band_seconds=(hot_low, hot_high),
                delay_candidates_seconds=hot_candidates,
                candidate_weights=hot_weights,
                reason_codes=("conversation:hot_dropoff", *profile.reason_codes),
            )
        attempt_id = social_initiative_attempt_id(
            source_event_ref=source[0].event_id,
            profile=profile,
            policy_version=self._context.version,
        )
        draw_kwargs = dict(
            attempt_id=attempt_id,
            candidate_refs=tuple(
                f"delay:{seconds}" for seconds in profile.delay_candidates_seconds
            ),
            candidate_weights=profile.candidate_weights,
            weight_policy_version=self._context.version,
            catalog_version="social-initiative-delay.1",
            logical_time=logical_time,
            seed_instant=source[0].logical_time,
            actor="system:social-initiative",
            trace_id=source[0].trace_id,
            correlation_id=source[0].correlation_id,
        )
        draw = await self._recorded_random_draw(projection, attempt_id)
        if draw is None:
            if not record_draw:
                if hot_dropoff and allow_future and self._policy.hot_chat_continuation_seconds is not None:
                    hot_low = self._policy.hot_chat_continuation_seconds[0]
                    consideration_id = social_initiative_consideration_id(
                        attempt_id=attempt_id,
                        delay_seconds=hot_low,
                        epoch=0,
                        source_kind="spontaneous_contact",
                    )
                    if not self._terminal_consideration(projection, consideration_id):
                        return await self._from_source(
                            source_kind="spontaneous_contact",
                            source_id=latest.observation_id,
                            source_event_ref=source[0].event_id,
                            source_world_revision=latest.world_revision,
                            consideration_id=consideration_id,
                            consideration_epoch=0,
                            scheduled_for=source[0].logical_time + timedelta(seconds=hot_low),
                            cadence_reason_codes=profile.reason_codes,
                        )
                return None
            draw = (
                await asyncio.to_thread(self._random.draw, **draw_kwargs)
                if self._ledger.blocks_event_loop
                else self._random.draw(**draw_kwargs)
            )
        try:
            delay_seconds = int(draw.selected_candidate_ref.removeprefix("delay:"))
        except (AttributeError, ValueError):
            raise ValueError("social initiative cadence draw did not select a delay")
        if delay_seconds not in profile.delay_candidates_seconds:
            raise ValueError("social initiative cadence draw selected an unknown delay")
        if elapsed < delay_seconds and not allow_future:
            return None
        consideration_epoch = (
            0 if hot_dropoff else max(0, int(elapsed // delay_seconds) - 1)
        )
        ambient = elapsed >= self._policy.spontaneous_expiry_seconds
        consideration_id = social_initiative_consideration_id(
            attempt_id=attempt_id,
            delay_seconds=delay_seconds,
            epoch=consideration_epoch,
            source_kind="ambient_presence" if ambient else "spontaneous_contact",
        )
        source_kind = "ambient_presence" if ambient else "spontaneous_contact"
        source_id = latest.observation_id
        source_event_ref = source[0].event_id
        source_world_revision = latest.world_revision
        scheduled_for = source[0].logical_time + timedelta(
            seconds=delay_seconds * (consideration_epoch + 1)
        )
        if ambient:
            clock_ref = _clock_ref_in_window(
                projection, scheduled_for=scheduled_for, logical_time=logical_time
            )
            if clock_ref is None:
                return None
            source_id = f"ambient:{consideration_epoch}"
            source_event_ref = clock_ref.event_id
            source_world_revision = clock_ref.world_revision
        opportunity = await self._from_source(
            source_kind=source_kind,
            source_id=source_id,
            source_event_ref=source_event_ref,
            source_world_revision=source_world_revision,
            consideration_id=consideration_id,
            consideration_epoch=consideration_epoch,
            scheduled_for=scheduled_for,
            cadence_reason_codes=profile.reason_codes,
        )
        current = next(
            (
                item
                for item in reversed(getattr(projection, "trigger_processes", ()))
                if item.process_kind == "proactive_action_deliberation"
                and item.trigger_ref == "proactive-consideration:" + consideration_id
            ),
            None,
        )
        if current is not None and current.state == "terminal":
            return None
        return opportunity
    async def _from_source(
        self,
        *,
        source_kind,
        source_id: str,
        source_event_ref: str,
        source_world_revision: int,
        consideration_id: str | None = None,
        consideration_epoch: int = 0,
        scheduled_for: datetime | None = None,
        cadence_reason_codes: tuple[str, ...] = (),
        stimulus_event_refs: tuple[str, ...] = (),
        authored_impulse_id: str | None = None,
        authored_outreach_thought: str | None = None,
    ):
        located = await self._lookup(source_event_ref)
        if located is None:
            return None
        event, commit = located
        return SocialInitiativeOpportunity(
            source_kind=source_kind,
            source_id=source_id,
            source_event_ref=event.event_id,
            source_event_hash=event.payload_hash,
            source_world_revision=source_world_revision,
            trace_id=event.trace_id,
            correlation_id=event.correlation_id,
            created_at=event.created_at,
            consideration_id=(
                consideration_id
                or "consideration:social-initiative:"
                + hashlib.sha256(
                    f"{source_kind}:{event.event_id}".encode()
                ).hexdigest()
            ),
            consideration_epoch=consideration_epoch,
            scheduled_for=scheduled_for or event.logical_time,
            cadence_reason_codes=cadence_reason_codes,
            stimulus_event_refs=stimulus_event_refs,
            authored_impulse_id=authored_impulse_id,
            authored_outreach_thought=authored_outreach_thought,
        )
    async def _lookup(self, event_id: str):
        if self._ledger.blocks_event_loop:
            import asyncio
            return await asyncio.to_thread(self._ledger.lookup_event_commit, event_id)
        return self._ledger.lookup_event_commit(event_id)
def technical_failure_point(*, projection, process) -> tuple[int | None, datetime | None]:
    result_ref = str(process.runtime_outcome_ref).removeprefix(
        "proactive:deliberation-failed:"
    )
    audit = _failed_audit_for_result(projection, result_ref)
    if audit is None:
        return None, None
    committed = _committed_ref_by_id(projection, audit.event_ref)
    return (
        committed.world_revision
        if committed is not None
        else audit.evaluated_world_revision,
        committed.logical_time
        if committed is not None
        else (
            process.claim_lease.acquired_at
            if process.claim_lease is not None
            else None
        ),
    )
__all__ = [
    "AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX",
    "AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON",
    "CARRIED_PERCEPTION_WINDOW",
    "LONG_SILENCE_OCCASION_REASON",
    "LONG_SILENCE_OPPORTUNITY_CONTEXT",
    "PRIVATE_IMPRESSION_OCCASION_REASON",
    "PRIVATE_IMPRESSION_OPPORTUNITY_CONTEXT",
    "SHARED_OUTREACH_BUDGET_REASON",
    "SITUATION_INDEPENDENT_OCCASION_REASON",
    "SocialInitiativeCompiler",
    "SocialInitiativeContextPolicy",
    "SocialInitiativeDecisionProfile",
    "SocialInitiativeOpportunity",
    "SocialInitiativePolicy",
    "SocialInitiativeSourceKind",
    "authored_outreach_consideration_id",
    "effective_contact_cooldown_seconds",
    "is_shared_outreach_consideration_id",
    "living_private_impression",
    "long_silence_consideration_id",
    "long_silence_opportunity_context",
    "private_impression_consideration_id",
    "private_impression_opportunity_context",
    "private_impression_source_binds_head",
    "situation_independent_consideration_id",
    "situation_stimulus_is_observable",
    "social_initiative_attempt_id",
    "social_initiative_consideration_id",
    "post_silent_attempt_id",
    "post_silent_consideration_id",
    "post_silent_prior_trigger_id",
    "technical_failure_point",
    "unanswered_proactive_outreach_count",
]
