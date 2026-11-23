from __future__ import annotations
import ast
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal
WakePolicy = Literal["exact_future", "wall_catchup"]
COMPUTED_CLOCK_WAKE_KINDS = frozenset(
    {
        "social.initiative.cadence",
        "private_impression.interval",
        "memory.candidate_consolidation",
        "world_stimulus.technical_retry",
        "life.ecology",
    }
)
NON_WAKING_PROJECTION_DUE_FIELDS = frozenset(
    {
        "SilenceOpportunity.anchored_at",
        "SilenceOpportunity.idle_seconds",
    }
)
_FIELD_COMPUTED_COVER: Mapping[str, str] = {
    "ProactiveOpportunity.scheduled_for": "social.initiative.cadence",
    "MemoryCandidateValues.review_due_at": "memory.candidate_consolidation",
}
_KIND_WAKE_REASONS: Mapping[str, str] = {
    "action.authorized_due": "qq_c2c_action_due_wake",
    "expression.technical_retry": "qq_c2c_expression_retry_wake",
    "proactive.technical_retry": "qq_c2c_proactive_retry_wake",
    "life.ecology": "qq_c2c_life_ecology_due_wake",
    "social.initiative.cadence": "qq_c2c_social_initiative_due_wake",
}
_WALL_CATCHUP_KINDS = frozenset({"life.ecology"})
_ACTION_DUE_STATES = frozenset({"authorized", "scheduled"})
_ACTION_LEASE_STATES = frozenset({"claimed", "dispatch_started", "provider_accepted"})
_LIVE_COMMITMENT_STATUSES = frozenset({"open", "due"})
_LIVE_THREAD_STATUSES = frozenset({"open"})
_LIVE_PLAN_STATUSES = frozenset({"planned", "active", "paused"})
_LIVE_OCCURRENCE_STATUSES = frozenset({"committed", "active"})
_LIVE_GOAL_STATUSES = frozenset({"active", "paused", "blocked"})
_LIVE_APPRAISAL_STATUSES = frozenset({"active"})
_LIVE_AFFECT_STATUSES = frozenset({"active"})
@dataclass(frozen=True, slots=True)
class DeclaredDueTarget:
    kind: str
    due_at: datetime
    reason: str
    wake_policy: WakePolicy = "exact_future"
    field: str | None = None
@dataclass(frozen=True, slots=True)
class SchedulerWakeSnapshot:
    logical_time: datetime | None
    dues: tuple[DeclaredDueTarget, ...]
@dataclass(frozen=True, slots=True)
class _ProjectionExtractor:
    name: str
    kinds: frozenset[str]
    fields: frozenset[str]
    extract: Callable[[object], tuple[DeclaredDueTarget, ...]]
    wake_collects: bool = True
def clock_wake_reason(kind: str) -> str:
    known = _KIND_WAKE_REASONS.get(kind)
    if known is not None:
        return known
    return f"qq_c2c_declared_due_wake:{kind}"
def _as_datetime(value: object) -> datetime | None:
    return value if isinstance(value, datetime) else None
def _coordinate_passed(projection: object, due: datetime | None) -> bool:
    now = _as_datetime(getattr(projection, "logical_time", None))
    return due is not None and now is not None and due <= now
def _window_open(value: object) -> datetime | None:
    if value is None:
        return None
    opens = getattr(value, "opens_at", None)
    if isinstance(opens, datetime):
        return opens
    starts = getattr(value, "starts_at", None)
    if isinstance(starts, datetime):
        return starts
    if isinstance(value, tuple) and value and isinstance(value[0], datetime):
        return value[0]
    return None
def _iter(value: object) -> tuple[object, ...]:
    if value is None or isinstance(value, (str, bytes)):
        return ()
    if isinstance(value, Sequence):
        return tuple(value)
    return ()
def _extract_action_authorized_due(projection: object) -> tuple[DeclaredDueTarget, ...]:
    from .post_send_micro_followup import (
        collect_micro_followup_wake_dues,
        derive_cancellation_token_for_action,
        is_micro_followup_beat_or_action,
    )
    beats_by_id = {
        getattr(beat, "beat_id", None): beat
        for beat in _iter(getattr(projection, "expression_beats", ()))
        if getattr(beat, "beat_id", None)
    }
    has_logical_time = isinstance(getattr(projection, "logical_time", None), datetime)
    found: list[DeclaredDueTarget] = []
    delegated_micro_followup = False
    for action in _iter(getattr(projection, "actions", ())):
        state = getattr(action, "state", None)
        if state in _ACTION_DUE_STATES:
            beat = beats_by_id.get(getattr(action, "expression_beat_id", None))
            if (
                has_logical_time
                and is_micro_followup_beat_or_action(action, beat)
                and derive_cancellation_token_for_action(projection, action) is not None
            ):
                delegated_micro_followup = True
                continue
            due = _as_datetime(getattr(action, "not_before", None))
            field = "Action.not_before"
        elif state in _ACTION_LEASE_STATES:
            lease = getattr(action, "claim_lease", None)
            due = _as_datetime(getattr(lease, "expires_at", None)) if lease is not None else None
            field = "ClaimLease.expires_at"
        else:
            due = None
            field = None
        if due is None:
            expires = _as_datetime(getattr(action, "expires_at", None))
            if expires is not None and state in _ACTION_DUE_STATES:
                due = expires
                field = "Action.expires_at"
        if due is not None and field is not None:
            found.append(
                DeclaredDueTarget(
                    kind="action.authorized_due",
                    due_at=due,
                    reason=clock_wake_reason("action.authorized_due"),
                    field=field,
                )
            )
    if delegated_micro_followup:
        found.extend(collect_micro_followup_wake_dues(projection))
    return tuple(found)
def _extract_life_ecology(projection: object) -> tuple[DeclaredDueTarget, ...]:
    schedule = getattr(projection, "life_ecology_schedule", None)
    due = _as_datetime(getattr(schedule, "next_consideration_at", None)) if schedule is not None else None
    if due is None:
        return ()
    return (
        DeclaredDueTarget(
            kind="life.ecology",
            due_at=due,
            reason=clock_wake_reason("life.ecology"),
            wake_policy="wall_catchup",
            field="LifeEcologyScheduleProjection.next_consideration_at",
        ),
    )
def _extract_expression_beats(projection: object) -> tuple[DeclaredDueTarget, ...]:
    from .post_send_micro_followup import (
        MICRO_FOLLOWUP_CANCEL_POLICY,
        iter_pending_micro_followups,
    )
    from .response_expectation_view import unanswered_response_expectations
    hopes = {
        item.plan_id for item in unanswered_response_expectations(projection, due_only=False)
    }
    suppressed_micro_beat_ids: set[str] = {
        item.beat_id
        for item in iter_pending_micro_followups(projection)
        if item.verdict.status not in {"pending", "due"}
    }
    terminal_action_beat_ids = {
        getattr(action, "expression_beat_id", None)
        for action in _iter(getattr(projection, "actions", ()))
        if getattr(action, "state", None)
        in {"delivered", "provider_accepted", "cancelled", "expired", "failed"}
        and getattr(action, "expression_beat_id", None)
    }
    found: list[DeclaredDueTarget] = []
    for manifest in _iter(getattr(projection, "expression_plan_manifests", ())):
        expectation = getattr(manifest, "response_expectation", None)
        if expectation is not None:
            for field_name, attr in (
                ("ResponseExpectationAuthority.not_before", "not_before"),
                ("ResponseExpectationAuthority.expires_at", "expires_at"),
            ):
                due = _as_datetime(getattr(expectation, attr, None))
                if attr == "not_before" and getattr(manifest, "plan_id", None) not in hopes:
                    continue
                if attr == "expires_at" and _coordinate_passed(projection, due):
                    continue
                if due is not None:
                    found.append(
                        DeclaredDueTarget(
                            kind="conversation.expectation_expiry",
                            due_at=due,
                            reason=clock_wake_reason("conversation.expectation_expiry"),
                            field=field_name,
                        )
                    )
        for beat in _iter(getattr(manifest, "beats", ())):
            beat_id = getattr(beat, "beat_id", None)
            if isinstance(beat_id, str) and (
                beat_id in suppressed_micro_beat_ids
                or (
                    getattr(beat, "cancel_policy", None) == MICRO_FOLLOWUP_CANCEL_POLICY
                    and beat_id in terminal_action_beat_ids
                )
            ):
                continue
            for field_name, attr in (
                ("ExpressionPlanManifestBeatRef.not_before", "not_before"),
                ("ExpressionPlanManifestBeatRef.expires_at", "expires_at"),
            ):
                due = _as_datetime(getattr(beat, attr, None))
                if due is not None:
                    found.append(
                        DeclaredDueTarget(
                            kind="expression.multibeat",
                            due_at=due,
                            reason=clock_wake_reason("expression.multibeat"),
                            field=field_name,
                        )
                    )
    return tuple(found)
def _extract_commitments(projection: object) -> tuple[DeclaredDueTarget, ...]:
    found: list[DeclaredDueTarget] = []
    for commitment in _iter(getattr(projection, "commitments", ())):
        values = getattr(commitment, "values", None)
        if values is None or getattr(values, "status", None) not in _LIVE_COMMITMENT_STATUSES:
            continue
        window = getattr(values, "due_window", None)
        due = (
            _window_open(window) if values.status == "open"
            else _as_datetime(getattr(window, "closes_at", None))
        )
        if due is not None:
            found.append(
                DeclaredDueTarget(
                    kind="conversation.commitment_due",
                    due_at=due,
                    reason=clock_wake_reason("conversation.commitment_due"),
                    field="CommitmentValues.due_window",
                )
            )
    return tuple(found)
def _extract_threads(projection: object) -> tuple[DeclaredDueTarget, ...]:
    found: list[DeclaredDueTarget] = []
    for thread in _iter(getattr(projection, "threads", ())):
        values = getattr(thread, "values", None)
        status = getattr(values, "status", None) if values is not None else getattr(thread, "status", None)
        if status not in _LIVE_THREAD_STATUSES:
            continue
        due_window = getattr(values, "due_window", None) if values is not None else getattr(thread, "due_window", None)
        due = _window_open(due_window)
        if _coordinate_passed(projection, due):
            continue
        if due is not None:
            found.append(
                DeclaredDueTarget(
                    kind="conversation.commitment_due",
                    due_at=due,
                    reason=clock_wake_reason("conversation.commitment_due"),
                    field="CommitmentValues.due_window",
                )
            )
    return tuple(found)
def _extract_plans(projection: object) -> tuple[DeclaredDueTarget, ...]:
    found: list[DeclaredDueTarget] = []
    considered = {
        item.opportunity.plan_id
        for item in _iter(getattr(projection, "chat_life_plan_considerations", ()))
    }
    for plan in _iter(getattr(projection, "plans", ())):
        status = getattr(plan, "status", None)
        if status not in _LIVE_PLAN_STATUSES:
            continue
        window = getattr(plan, "scheduled_window", None)
        due = (
            _window_open(window)
            if status == "planned" and getattr(plan, "plan_id", None) not in considered
            else _as_datetime(getattr(window, "closes_at", None))
        )
        started_at = _as_datetime(getattr(plan, "last_transitioned_at", None))
        if status == "active" and due is not None and started_at is not None:
            from .activity_timing import activity_minimum_completion_delta
            due = max(due, started_at + activity_minimum_completion_delta(plan))
        if due is not None:
            found.append(
                DeclaredDueTarget(
                    kind="life.activity_occurrence",
                    due_at=due,
                    reason=clock_wake_reason("life.activity_occurrence"),
                    field="PlanStateProjection.scheduled_window",
                )
            )
    return tuple(found)
def _extract_occurrences(projection: object) -> tuple[DeclaredDueTarget, ...]:
    found: list[DeclaredDueTarget] = []
    for occurrence in _iter(getattr(projection, "world_occurrences", ())):
        status = getattr(occurrence, "status", None)
        if status not in _LIVE_OCCURRENCE_STATUSES:
            continue
        window = getattr(occurrence, "time_window", None)
        due = (
            _as_datetime(getattr(window, "closes_at", None))
            if status == "active"
            else _window_open(window)
        )
        if due is not None:
            found.append(
                DeclaredDueTarget(
                    kind="life.activity_occurrence",
                    due_at=due,
                    reason=clock_wake_reason("life.activity_occurrence"),
                    field="WorldOccurrenceProjection.time_window",
                )
            )
    return tuple(found)
def _extract_appraisals(projection: object) -> tuple[DeclaredDueTarget, ...]:
    found: list[DeclaredDueTarget] = []
    for appraisal in _iter(getattr(projection, "appraisals", ())):
        if getattr(appraisal, "status", None) not in _LIVE_APPRAISAL_STATUSES:
            continue
        due = _as_datetime(getattr(appraisal, "expires_at", None))
        if due is not None:
            found.append(
                DeclaredDueTarget(
                    kind="appraisal.expiry",
                    due_at=due,
                    reason=clock_wake_reason("appraisal.expiry"),
                    field="AppraisalProjection.expires_at",
                )
            )
    return tuple(found)
def _extract_affect(projection: object) -> tuple[DeclaredDueTarget, ...]:
    found: list[DeclaredDueTarget] = []
    for episode in _iter(getattr(projection, "affect_episodes", ())):
        if getattr(episode, "status", None) not in _LIVE_AFFECT_STATUSES:
            continue
        for component in _iter(getattr(episode, "components", ())):
            due = _as_datetime(getattr(component, "decay_not_before", None))
            if _coordinate_passed(projection, due):
                from .affect_live import episode_at_residue_floor
                try:
                    pending_close = episode_at_residue_floor(
                        episode,
                        logical_time=projection.logical_time,
                        baselines=getattr(projection, "affect_baselines", ()),
                    )
                except (AttributeError, TypeError, ValueError):
                    pending_close = True
                if not pending_close:
                    continue
            if due is not None:
                found.append(
                    DeclaredDueTarget(
                        kind="affect.decay",
                        due_at=due,
                        reason=clock_wake_reason("affect.decay"),
                        field="AffectComponentProjection.decay_not_before",
                    )
                )
    return tuple(found)
def _extract_goals(projection: object) -> tuple[DeclaredDueTarget, ...]:
    found: list[DeclaredDueTarget] = []
    for goal in _iter(getattr(projection, "goals", ())):
        values = getattr(goal, "values", goal)
        if getattr(values, "status", None) not in _LIVE_GOAL_STATUSES:
            continue
        due = _window_open(getattr(values, "due_window", None))
        if due is not None:
            found.append(
                DeclaredDueTarget(
                    kind="goal.expiry",
                    due_at=due,
                    reason=clock_wake_reason("goal.expiry"),
                    field="V2GoalValues.due_window",
                )
            )
    return tuple(found)
def _extract_media_opportunities(projection: object) -> tuple[DeclaredDueTarget, ...]:
    found: list[DeclaredDueTarget] = []
    for opportunity in _iter(getattr(projection, "media_opportunities", ())):
        due = _as_datetime(getattr(opportunity, "expires_at", None))
        if due is not None:
            found.append(
                DeclaredDueTarget(
                    kind="media.planning",
                    due_at=due,
                    reason=clock_wake_reason("media.planning"),
                    field="MediaOpportunity.expires_at",
                )
            )
    for candidate in _iter(getattr(projection, "photo_candidates", ())):
        due = _as_datetime(getattr(candidate, "expires_at", None))
        if due is not None and getattr(candidate, "status", None) in {None, "available", "open"}:
            found.append(
                DeclaredDueTarget(
                    kind="media.planning",
                    due_at=due,
                    reason=clock_wake_reason("media.planning"),
                    field="MediaOpportunity.expires_at",
                )
            )
    return tuple(found)
def _extract_trigger_leases(projection: object) -> tuple[DeclaredDueTarget, ...]:
    from .expression_episode_lifecycle import (
        expression_episode_work_due,
        inbound_appraisal_retry_due,
    )
    found: list[DeclaredDueTarget] = []
    for process in _iter(getattr(projection, "trigger_processes", ())):
        if getattr(process, "state", None) not in {"claimed", "open"}:
            continue
        lease = getattr(process, "claim_lease", None)
        due = _as_datetime(getattr(lease, "expires_at", None)) if lease is not None else None
        if due is None:
            continue
        kind = (
            "proactive.technical_retry"
            if getattr(process, "process_kind", None) == "proactive_action_deliberation"
            else "action.authorized_due"
        )
        try:
            if getattr(process, "process_kind", None) == "expression_episode":
                owned_due = expression_episode_work_due(projection, process)
                if owned_due is not None:
                    due = owned_due
                    kind = "expression.technical_retry"
            elif getattr(process, "process_kind", None) == "interaction_appraisal":
                due = inbound_appraisal_retry_due(projection, process) or due
        except AttributeError:
            pass
        found.append(
            DeclaredDueTarget(
                kind=kind,
                due_at=due,
                reason=clock_wake_reason(kind),
                field="ClaimLease.expires_at",
            )
        )
    return tuple(found)
def _extract_chat_life_intent_retry(projection: object) -> tuple[DeclaredDueTarget, ...]:
    accepted = {getattr(plan, "plan_id", None) for plan in _iter(getattr(projection, "plans", ()))}
    found: list[DeclaredDueTarget] = []
    kind = "life.chat_intent_acceptance"
    for failure in _iter(getattr(projection, "chat_life_intent_failures", ())):
        if getattr(failure, "terminal", True) or getattr(failure, "plan_id", None) in accepted:
            continue
        due = _as_datetime(getattr(failure, "next_retry_at", None))
        if due is not None:
            found.append(DeclaredDueTarget(
                kind=kind, due_at=due, reason=clock_wake_reason(kind),
                field="ChatLifeIntentFailure.next_retry_at",
            ))
    return tuple(found)
def _extract_proactive_technical_retry(projection: object) -> tuple[DeclaredDueTarget, ...]:
    from .proactive_action import next_proactive_retry_due
    try:
        due = next_proactive_retry_due(projection)
    except AttributeError:
        return ()
    if due is None:
        return ()
    return (
        DeclaredDueTarget(
            kind="proactive.technical_retry",
            due_at=due,
            reason=clock_wake_reason("proactive.technical_retry"),
            field="ProactiveTechnicalRetryState.next_retry_at",
        ),
    )
def _extract_expression_technical_retry(projection: object) -> tuple[DeclaredDueTarget, ...]:
    from .expression_episode_lifecycle import next_expression_retry_due
    try:
        due = next_expression_retry_due(projection)
    except AttributeError:
        return ()
    if due is None:
        return ()
    return (
        DeclaredDueTarget(
            kind="expression.technical_retry",
            due_at=due,
            reason=clock_wake_reason("expression.technical_retry"),
            field="ClaimLease.expires_at",
        ),
    )
def _extract_proactive_scheduled(projection: object) -> tuple[DeclaredDueTarget, ...]:
    found: list[DeclaredDueTarget] = []
    for opportunity in _iter(getattr(projection, "proactive_opportunities", ())):
        due = _as_datetime(getattr(opportunity, "scheduled_for", None))
        if due is None:
            continue
        found.append(
            DeclaredDueTarget(
                kind="social.initiative.cadence",
                due_at=due,
                reason=clock_wake_reason("social.initiative.cadence"),
                field="ProactiveOpportunity.scheduled_for",
            )
        )
    return tuple(found)
def _extract_silence_formula(projection: object) -> tuple[DeclaredDueTarget, ...]:
    return ()
def _extract_perception_refresh(projection: object) -> tuple[DeclaredDueTarget, ...]:
    snapshots = _iter(getattr(projection, "external_signal_snapshots", ()))
    found: list[DeclaredDueTarget] = []
    for snapshot in snapshots:
        due = _as_datetime(getattr(snapshot, "next_refresh_at", None))
        if due is not None:
            found.append(
                DeclaredDueTarget(
                    kind="perception.refresh_attention",
                    due_at=due,
                    reason=clock_wake_reason("perception.refresh_attention"),
                    field="SourceHealthSnapshot.next_refresh_at",
                )
            )
    return tuple(found)
_PROJECTION_EXTRACTORS: tuple[_ProjectionExtractor, ...] = (
    _ProjectionExtractor(
        name="_extract_action_authorized_due",
        kinds=frozenset(
            {
                "action.authorized_due",
                "media.execution",
                "media.delivery",
                "media.planning",
            }
        ),
        fields=frozenset({"Action.not_before", "Action.expires_at", "ClaimLease.expires_at"}),
        extract=_extract_action_authorized_due,
    ),
    _ProjectionExtractor(
        name="_extract_trigger_leases",
        kinds=frozenset({"action.authorized_due", "proactive.technical_retry", "expression.technical_retry"}),
        fields=frozenset({"ClaimLease.expires_at"}),
        extract=_extract_trigger_leases,
    ),
    _ProjectionExtractor(
        name="_extract_life_ecology",
        kinds=frozenset({"life.ecology"}),
        fields=frozenset({"LifeEcologyScheduleProjection.next_consideration_at"}),
        extract=_extract_life_ecology,
    ),
    _ProjectionExtractor(
        name="_extract_expression_beats",
        kinds=frozenset(
            {
                "expression.multibeat",
                "expression.deferred_reply",
                "conversation.expectation_expiry",
            }
        ),
        fields=frozenset(
            {
                "ExpressionPlanManifestBeatRef.not_before",
                "ExpressionPlanManifestBeatRef.expires_at",
                "ResponseExpectationAuthority.not_before",
                "ResponseExpectationAuthority.expires_at",
            }
        ),
        extract=_extract_expression_beats,
    ),
    _ProjectionExtractor(
        name="_extract_expression_technical_retry",
        kinds=frozenset({"expression.technical_retry"}),
        fields=frozenset({"ClaimLease.expires_at"}),
        extract=_extract_expression_technical_retry,
    ),
    _ProjectionExtractor(
        name="_extract_commitments",
        kinds=frozenset({"conversation.commitment_due"}),
        fields=frozenset({"CommitmentValues.due_window"}),
        extract=_extract_commitments,
    ),
    _ProjectionExtractor(
        name="_extract_threads",
        kinds=frozenset({"conversation.commitment_due"}),
        fields=frozenset({"CommitmentValues.due_window"}),
        extract=_extract_threads,
    ),
    _ProjectionExtractor(
        name="_extract_plans",
        kinds=frozenset({"life.activity_occurrence"}),
        fields=frozenset({"PlanStateProjection.scheduled_window"}),
        extract=_extract_plans,
    ),
    _ProjectionExtractor(
        name="_extract_occurrences",
        kinds=frozenset({"life.activity_occurrence"}),
        fields=frozenset({"WorldOccurrenceProjection.time_window"}),
        extract=_extract_occurrences,
    ),
    _ProjectionExtractor(
        name="_extract_appraisals",
        kinds=frozenset({"appraisal.expiry"}),
        fields=frozenset({"AppraisalProjection.expires_at"}),
        extract=_extract_appraisals,
    ),
    _ProjectionExtractor(
        name="_extract_affect",
        kinds=frozenset({"affect.decay"}),
        fields=frozenset({"AffectComponentProjection.decay_not_before"}),
        extract=_extract_affect,
    ),
    _ProjectionExtractor(
        name="_extract_goals",
        kinds=frozenset({"goal.expiry"}),
        fields=frozenset({"V2GoalValues.due_window"}),
        extract=_extract_goals,
    ),
    _ProjectionExtractor(
        name="_extract_media_opportunities",
        kinds=frozenset({"media.planning"}),
        fields=frozenset({"MediaOpportunity.expires_at"}),
        extract=_extract_media_opportunities,
    ),
    _ProjectionExtractor(
        name="_extract_chat_life_intent_retry",
        kinds=frozenset({"life.chat_intent_acceptance"}),
        fields=frozenset({"ChatLifeIntentFailure.next_retry_at"}),
        extract=_extract_chat_life_intent_retry,
    ),
    _ProjectionExtractor(
        name="_extract_proactive_technical_retry",
        kinds=frozenset({"proactive.technical_retry"}),
        fields=frozenset({"ProactiveTechnicalRetryState.next_retry_at"}),
        extract=_extract_proactive_technical_retry,
    ),
    _ProjectionExtractor(
        name="_extract_proactive_scheduled",
        kinds=frozenset(
            {
                "social.initiative.cadence",
                "proactive.event_driven",
                "proactive.ambient",
                "proactive.post_silent",
            }
        ),
        fields=frozenset({"ProactiveOpportunity.scheduled_for"}),
        extract=_extract_proactive_scheduled,
    ),
    _ProjectionExtractor(
        name="_extract_perception_refresh",
        kinds=frozenset({"perception.refresh_attention"}),
        fields=frozenset({"SourceHealthSnapshot.next_refresh_at"}),
        extract=_extract_perception_refresh,
    ),
    _ProjectionExtractor(
        name="_extract_silence_formula",
        kinds=frozenset({"relationship.silence_aftermath"}),
        fields=NON_WAKING_PROJECTION_DUE_FIELDS,
        extract=_extract_silence_formula,
        wake_collects=False,
    ),
)
def collect_projection_declared_dues(projection: object | None) -> tuple[DeclaredDueTarget, ...]:
    if projection is None:
        return ()
    collected: list[DeclaredDueTarget] = []
    for item in _PROJECTION_EXTRACTORS:
        if not item.wake_collects:
            continue
        collected.extend(item.extract(projection))
    return tuple(collected)
def computed_due(
    kind: str,
    due_at: datetime | None,
    *,
    wake_policy: WakePolicy | None = None,
    field: str | None = None,
) -> DeclaredDueTarget | None:
    if not isinstance(due_at, datetime):
        return None
    return DeclaredDueTarget(
        kind=kind,
        due_at=due_at,
        reason=clock_wake_reason(kind),
        wake_policy=wake_policy or ("wall_catchup" if kind in _WALL_CATCHUP_KINDS else "exact_future"),
        field=field,
    )
def collect_clock_wake_dues(
    projection: object | None,
    *,
    computed: Mapping[str, datetime | None],
) -> tuple[DeclaredDueTarget, ...]:
    missing = COMPUTED_CLOCK_WAKE_KINDS - frozenset(computed)
    extra = frozenset(computed) - COMPUTED_CLOCK_WAKE_KINDS
    if missing or extra:
        problems: list[str] = []
        if missing:
            problems.append("missing computed kinds: " + ", ".join(sorted(missing)))
        if extra:
            problems.append("unknown computed kinds: " + ", ".join(sorted(extra)))
        raise AssertionError("; ".join(problems))
    collected: list[DeclaredDueTarget] = [
        due for due in collect_projection_declared_dues(projection)
        if due.kind not in computed
    ]
    for kind in sorted(COMPUTED_CLOCK_WAKE_KINDS):
        wrapped = computed_due(kind, computed.get(kind))
        if wrapped is not None:
            collected.append(wrapped)
    return tuple(collected)
def select_clock_wake(
    *,
    after: datetime,
    through: datetime,
    dues: Iterable[DeclaredDueTarget],
) -> DeclaredDueTarget | None:
    candidates: list[DeclaredDueTarget] = []
    for due in dues:
        if due.wake_policy == "wall_catchup":
            if after < due.due_at <= through:
                candidates.append(due)
            elif due.due_at <= after < through:
                candidates.append(
                    DeclaredDueTarget(
                        kind=due.kind,
                        due_at=through,
                        reason=due.reason,
                        wake_policy=due.wake_policy,
                        field=due.field,
                    )
                )
            continue
        if after < due.due_at <= through:
            candidates.append(due)
    if not candidates:
        return None
    return min(candidates, key=lambda item: (item.due_at, item.kind, item.reason))
__all__ = [
    "COMPUTED_CLOCK_WAKE_KINDS",
    "NON_WAKING_PROJECTION_DUE_FIELDS",
    "DeclaredDueTarget",
    "SchedulerWakeSnapshot",
    "clock_wake_reason",
    "collect_clock_wake_dues",
    "collect_projection_declared_dues",
    "computed_due",
    "select_clock_wake",
]
