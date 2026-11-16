from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
import json
from typing import Protocol
from .event_identity import domain_idempotency_key
from .minimal_reply_events import (
    ExpressionBeatTerminatedPayload,
    ExpressionPlanTerminatedPayload,
)
from .proposal_audit_schemas import (
    ModelResultAuditProjection,
    ProposalAuditProjection,
)
from .proposal_envelope import DecisionProposal, validate_proposal_envelope
from .schemas import (
    AcceptanceDecisionRef,
    Action,
    ClaimLease,
    CommittedWorldEventRef,
    ExpressionPlanManifestRef,
    MessageObservationRef,
    MinimalReplyManifestRef,
    Observation,
    ProjectionCursor,
    TriggerProcess,
    WorldEvent,
)
PROCESS_KIND = "expression_episode"
EXPRESSION_INFLIGHT_LEASE_SECONDS = 120
EXPRESSION_RETRY_DELAYS_SECONDS = (30, 1_800, 7_200)
EXPRESSION_FRESH_CONTEXT_REPIN_LIMIT = 2
EXPRESSION_TECHNICAL_NOTICE_POLICY_ID = (
    "expression-technical-notice-at-inflight-lease.1"
)
_QUICK_REACTION_PROPOSAL_PREFIX = "proposal:quick-reaction:"
_INBOUND_EXPRESSION_PROPOSAL_PREFIXES = (
    "proposal:expression:",
    "proposal:chat-reply:",
)
class _ExpressionRetryProjection(Protocol):
    logical_time: datetime | None
    trigger_processes: tuple[TriggerProcess, ...]
    message_observations: tuple[MessageObservationRef, ...]
    committed_world_event_refs: tuple[CommittedWorldEventRef, ...]
    model_result_audits: tuple[ModelResultAuditProjection, ...]
    proposal_audits: tuple[ProposalAuditProjection, ...]
    minimal_reply_manifests: tuple[MinimalReplyManifestRef, ...]
    expression_plan_manifests: tuple[ExpressionPlanManifestRef, ...]
    acceptance_decisions: tuple[AcceptanceDecisionRef, ...]
    actions: tuple[Action, ...]
@dataclass(frozen=True, slots=True)
class ExpressionTechnicalNoticeCandidate:
    trigger_id: str
    observation_id: str
    due_at: datetime
    policy_id: str = EXPRESSION_TECHNICAL_NOTICE_POLICY_ID
    @property
    def notice_key(self) -> str:
        return (
            "system-notice:expression-technical-pending:"
            f"{self.policy_id}:{self.trigger_id}"
        )
def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
def expression_episode_trigger_id(world_id: str, observation_id: str) -> str:
    if not world_id or not observation_id:
        raise ValueError("expression episode identity requires world and observation")
    return "trigger:expression-episode:" + _digest(
        {"world_id": world_id, "observation_id": observation_id}
    )
def expression_episode_attempt_id(*, trigger_id: str, attempt_ordinal: int) -> str:
    if not trigger_id or attempt_ordinal < 1:
        raise ValueError("expression attempt identity requires trigger and ordinal")
    return "attempt:expression-episode:" + _digest(
        {"trigger_id": trigger_id, "attempt": attempt_ordinal}
    )
def expression_episode_open_event(
    *, observation: Observation, observation_event: WorldEvent
) -> WorldEvent:
    if (
        observation_event.event_type != "ObservationRecorded"
        or observation_event.world_id != observation.world_id
    ):
        raise ValueError("expression episode requires its ObservationRecorded authority")
    process = TriggerProcess(
        trigger_id=expression_episode_trigger_id(
            observation.world_id, observation.observation_id
        ),
        trigger_ref=f"expression-episode:{observation.observation_id}",
        process_kind=PROCESS_KIND,
        source_evidence_ref=observation.observation_id,
        state="open",
    )
    payload = {"process": process.model_dump(mode="json")}
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:expression-episode:opened:" + _digest(payload),
        world_id=observation.world_id,
        event_type="TriggerProcessOpened",
        logical_time=observation.logical_time,
        created_at=observation.created_at,
        actor=observation.actor,
        source="world-runtime:expression-episode",
        trace_id=observation.trace_id,
        causation_id=observation_event.event_id,
        correlation_id=observation.correlation_id,
        idempotency_key=domain_idempotency_key(
            event_type="TriggerProcessOpened",
            world_id=observation.world_id,
            payload=payload,
        )
        or "expression-episode:opened:" + process.trigger_id,
        payload=payload,
    )
def expression_episode_claim_event(
    *,
    world_id: str,
    process: TriggerProcess,
    owner_id: str,
    at: datetime,
    trace_id: str,
    correlation_id: str,
    technical_failure_count: int | None = None,
    retry_projection: _ExpressionRetryProjection | None = None,
) -> tuple[WorldEvent, TriggerProcess]:
    if process.process_kind != PROCESS_KIND or process.state == "terminal":
        raise ValueError("only an active expression episode can be claimed")
    if process.state == "claimed":
        if process.claim_lease is None:
            raise ValueError("claimed expression episode is missing its active lease")
        if at < process.claim_lease.expires_at and not (
            retry_projection is not None
            and expression_episode_retry_reclaim_is_authorized(
                retry_projection,
                process,
                at=at,
            )
        ):
            raise ValueError(
                "expression episode cannot be reclaimed before its active lease expires"
            )
    attempt_ordinal = len(process.attempt_ids) + 1
    attempt_id = expression_episode_attempt_id(
        trigger_id=process.trigger_id,
        attempt_ordinal=attempt_ordinal,
    )
    if technical_failure_count is not None and technical_failure_count < 0:
        raise ValueError("expression technical failure count cannot be negative")
    lease_seconds = EXPRESSION_INFLIGHT_LEASE_SECONDS
    claimed = process.model_copy(
        update={
            "state": "claimed",
            "claim_lease": ClaimLease(
                owner_id=owner_id,
                attempt_id=attempt_id,
                acquired_at=at,
                expires_at=at + timedelta(seconds=lease_seconds),
            ),
            "attempt_ids": (*process.attempt_ids, attempt_id),
            "expression_repin_reservation_ids": (),
        }
    )
    event_type = (
        "TriggerProcessClaimed"
        if process.state == "open"
        else "TriggerProcessReclaimed"
    )
    payload = {"process": claimed.model_dump(mode="json")}
    return (
        WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=(
                "event:expression-episode:"
                + ("claimed:" if process.state == "open" else "reclaimed:")
                + _digest(payload)
            ),
            world_id=world_id,
            event_type=event_type,
            logical_time=at,
            created_at=at,
            actor=owner_id,
            source="world-runtime:expression-episode",
            trace_id=trace_id,
            causation_id=process.trigger_id,
            correlation_id=correlation_id,
            idempotency_key=domain_idempotency_key(
                event_type=event_type, world_id=world_id, payload=payload
            )
            or "expression-episode:"
            + ("claimed:" if process.state == "open" else "reclaimed:")
            + attempt_id,
            payload=payload,
        ),
        claimed,
    )
def expression_episode_repin_reservation_id(
    *,
    trigger_id: str,
    attempt_id: str,
    repin_ordinal: int,
    cursor: ProjectionCursor,
) -> str:
    if repin_ordinal < 1 or repin_ordinal > EXPRESSION_FRESH_CONTEXT_REPIN_LIMIT:
        raise ValueError("expression repin ordinal exceeds its bounded allowance")
    return "reservation:expression-fresh-context-repin:" + _digest(
        {
            "trigger_id": trigger_id,
            "attempt_id": attempt_id,
            "repin_ordinal": repin_ordinal,
            "cursor": cursor.model_dump(mode="json"),
        }
    )
def expression_episode_repin_reservation_event(
    *,
    world_id: str,
    process: TriggerProcess,
    cursor: ProjectionCursor,
    at: datetime,
    trace_id: str,
    correlation_id: str,
) -> tuple[WorldEvent, TriggerProcess]:
    if (
        process.process_kind != PROCESS_KIND
        or process.state != "claimed"
        or process.claim_lease is None
    ):
        raise ValueError("expression repin reservation requires a claimed episode")
    repin_ordinal = len(process.expression_repin_reservation_ids) + 1
    reservation_id = expression_episode_repin_reservation_id(
        trigger_id=process.trigger_id,
        attempt_id=process.claim_lease.attempt_id,
        repin_ordinal=repin_ordinal,
        cursor=cursor,
    )
    replacement = process.model_copy(
        update={
            "expression_repin_reservation_ids": (
                *process.expression_repin_reservation_ids,
                reservation_id,
            )
        }
    )
    payload = {
        "process": replacement.model_dump(mode="json"),
        "reservation_id": reservation_id,
        "attempt_id": process.claim_lease.attempt_id,
        "repin_ordinal": repin_ordinal,
        "reserved_world_revision": cursor.world_revision,
        "reserved_deliberation_revision": cursor.deliberation_revision,
        "reserved_ledger_sequence": cursor.ledger_sequence,
    }
    return (
        WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id="event:expression-fresh-context-repin:reserved:"
            + _digest(payload),
            world_id=world_id,
            event_type="ExpressionRepinReserved",
            logical_time=at,
            created_at=at,
            actor=process.claim_lease.owner_id,
            source="world-runtime:expression-episode",
            trace_id=trace_id,
            causation_id=process.trigger_id,
            correlation_id=correlation_id,
            idempotency_key=domain_idempotency_key(
                event_type="ExpressionRepinReserved",
                world_id=world_id,
                payload=payload,
            )
            or "expression-fresh-context-repin:reserved:" + reservation_id,
            payload=payload,
        ),
        replacement,
    )
def _observation_event_ref(
    projection: _ExpressionRetryProjection,
    process: TriggerProcess,
) -> str | None:
    if process.source_evidence_ref is None:
        return None
    observation = next(
        (
            item
            for item in projection.message_observations
            if item.observation_id == process.source_evidence_ref
        ),
        None,
    )
    if (
        observation is None
        or observation.world_revision < 1
        or observation.world_revision > len(projection.committed_world_event_refs)
    ):
        return None
    authority = projection.committed_world_event_refs[
        observation.world_revision - 1
    ]
    if (
        authority.world_revision != observation.world_revision
        or authority.event_type != "ObservationRecorded"
        or authority.payload_hash != observation.event_payload_hash
    ):
        return None
    return authority.event_id
def _reply_proposal_audits(
    projection: _ExpressionRetryProjection,
    *,
    process: TriggerProcess,
    observation_event_ref: str,
) -> tuple[ProposalAuditProjection, ...]:
    decided_proposal_ids = {
        decision.proposal_id
        for decision in getattr(projection, "acceptance_decisions", ())
        if decision.status in {"rejected", "stale"}
    }
    candidates = tuple(
        audit
        for audit in projection.proposal_audits
        if audit.trigger_ref == observation_event_ref
        and not audit.proposal_id.startswith(_QUICK_REACTION_PROPOSAL_PREFIX)
        and audit.proposal_id not in decided_proposal_ids
    )
    bound = tuple(
        audit
        for audit in candidates
        if audit.attempt_id in process.attempt_ids
    )
    family = tuple(
        audit
        for audit in candidates
        if audit.proposal_id.startswith(_INBOUND_EXPRESSION_PROPOSAL_PREFIXES)
    )
    return bound or family
def _current_attempt_has_terminal_technical_failure(
    projection: _ExpressionRetryProjection,
    *,
    process: TriggerProcess,
    observation_event_ref: str,
) -> bool:
    if process.claim_lease is None:
        return False
    current_attempt_id = process.claim_lease.attempt_id
    return any(
        audit.trigger_ref == observation_event_ref
        and audit.attempt_id == current_attempt_id
        and audit.proposal_hash is None
        and audit.attempt_index == audit.attempt_count - 1
        for audit in projection.model_result_audits
    )
def _current_attempt_acceptance_decisions(
    projection: _ExpressionRetryProjection,
    *,
    process: TriggerProcess,
    observation_event_ref: str,
) -> tuple[AcceptanceDecisionRef, ...]:
    if process.claim_lease is None:
        return ()
    current_attempt_id = process.claim_lease.attempt_id
    proposal_ids = {
        audit.proposal_id
        for audit in projection.proposal_audits
        if audit.trigger_ref == observation_event_ref
        and audit.attempt_id == current_attempt_id
        and not audit.proposal_id.startswith(_QUICK_REACTION_PROPOSAL_PREFIX)
    }
    return tuple(
        decision
        for decision in getattr(projection, "acceptance_decisions", ())
        if decision.proposal_id in proposal_ids
        and decision.status in {"rejected", "stale"}
    )
def _current_attempt_is_role_owned_non_immediate_choice(
    projection: _ExpressionRetryProjection,
    *,
    process: TriggerProcess,
    observation_event_ref: str,
) -> bool:
    if process.claim_lease is None:
        return False
    current_attempt_id = process.claim_lease.attempt_id
    for audit in reversed(projection.proposal_audits):
        if (
            audit.trigger_ref != observation_event_ref
            or audit.attempt_id != current_attempt_id
            or getattr(audit, "proposal_kind", "decision") != "decision"
        ):
            continue
        proposal_json = getattr(audit, "proposal_json", None)
        if not isinstance(proposal_json, str):
            continue
        try:
            proposal = validate_proposal_envelope(json.loads(proposal_json))
        except (TypeError, ValueError, json.JSONDecodeError):
            continue
        if isinstance(proposal, DecisionProposal):
            return proposal.timing_choice in {"later", "silent"}
    return False
def _has_outbound_delivery_since_observation(
    projection: _ExpressionRetryProjection,
    observation_world_revision: int,
) -> bool:
    if observation_world_revision <= 0:
        return False
    refs = tuple(
        item
        for item in getattr(projection, "committed_world_event_refs", ()) or ()
        if getattr(item, "event_type", None) == "ExecutionReceiptRecorded"
    )
    receipts = tuple(getattr(projection, "execution_receipts", ()) or ())
    if not refs or len(refs) != len(receipts):
        return False
    visible_action_ids = {
        action.action_id
        for action in getattr(projection, "actions", ()) or ()
        if getattr(action, "layer", None) == "external_action"
        and getattr(action, "kind", None)
        in {"reply", "followup", "proactive_message", "sticker", "media_delivery"}
    }
    if not visible_action_ids:
        return False
    return any(
        ref.world_revision > observation_world_revision
        and getattr(receipt, "action_id", None) in visible_action_ids
        and getattr(receipt, "observed_state", None) in {"provider_accepted", "delivered"}
        for ref, receipt in zip(refs, receipts, strict=True)
    )
def expression_episode_technical_notice_candidates(
    projection: _ExpressionRetryProjection,
) -> tuple[ExpressionTechnicalNoticeCandidate, ...]:
    observations = tuple(getattr(projection, "message_observations", ()) or ())
    processes = tuple(getattr(projection, "trigger_processes", ()) or ())
    if not observations or not processes:
        return ()
    latest = max(
        observations,
        key=lambda item: (
            int(getattr(item, "world_revision", 0) or 0),
            str(getattr(item, "observation_id", "")),
        ),
    )
    latest_observation_id = getattr(latest, "observation_id", None)
    if not isinstance(latest_observation_id, str) or not latest_observation_id:
        return ()
    latest_world_revision = int(getattr(latest, "world_revision", 0) or 0)
    if _has_outbound_delivery_since_observation(projection, latest_world_revision):
        return ()
    candidates: list[ExpressionTechnicalNoticeCandidate] = []
    for process in processes:
        if (
            process.process_kind != PROCESS_KIND
            or process.state != "claimed"
            or process.claim_lease is None
            or len(process.attempt_ids) < 2
            or process.source_evidence_ref != latest_observation_id
        ):
            continue
        observation_event_ref = _observation_event_ref(projection, process)
        if observation_event_ref is None:
            continue
        failed_acceptances = _current_attempt_acceptance_decisions(
            projection,
            process=process,
            observation_event_ref=observation_event_ref,
        )
        has_technical_terminal = _current_attempt_has_terminal_technical_failure(
            projection,
            process=process,
            observation_event_ref=observation_event_ref,
        ) or any(
            decision.status in {"rejected", "stale"}
            for decision in failed_acceptances
        )
        if not has_technical_terminal:
            continue
        if expression_episode_has_authorized_action(projection, process):
            continue
        if _current_attempt_is_role_owned_non_immediate_choice(
            projection,
            process=process,
            observation_event_ref=observation_event_ref,
        ):
            continue
        candidates.append(
            ExpressionTechnicalNoticeCandidate(
                trigger_id=process.trigger_id,
                observation_id=latest_observation_id,
                due_at=process.claim_lease.expires_at,
            )
        )
    return tuple(sorted(candidates, key=lambda item: (item.due_at, item.trigger_id)))
def expression_episode_technical_failure_count(
    projection: _ExpressionRetryProjection,
    process: TriggerProcess,
) -> int:
    """Count completed reply failures once per lifecycle attempt.
    One role attempt may persist several content-free ``ModelResultRecorded``
    rows: the returned author candidate, nested source-review provider calls,
    and the terminal validation result.  They are audit evidence for one
    expression attempt, not separate retry failures.  Likewise, nested
    reviewer results beside a reply Proposal must not be added to that
    Proposal's rejected Acceptance as another failure.
    """
    observation_event_ref = _observation_event_ref(projection, process)
    if observation_event_ref is None:
        return 0
    reply_audits = tuple(
        audit
        for audit in projection.proposal_audits
        if audit.trigger_ref == observation_event_ref
        and audit.attempt_id in process.attempt_ids
        and not audit.proposal_id.startswith(_QUICK_REACTION_PROPOSAL_PREFIX)
    )
    reply_attempt_ids = {audit.attempt_id for audit in reply_audits}
    failed_model_attempt_ids = {
        audit.attempt_id
        for audit in projection.model_result_audits
        if audit.trigger_ref == observation_event_ref
        and audit.attempt_id in process.attempt_ids
        and audit.attempt_id not in reply_attempt_ids
        and audit.proposal_hash is None
        and audit.attempt_index == audit.attempt_count - 1
    }
    rejected_proposal_ids = {
        decision.proposal_id
        for decision in getattr(projection, "acceptance_decisions", ())
        if decision.status == "rejected"
    }
    failed_acceptance_attempt_ids = {
        audit.attempt_id
        for audit in reply_audits
        if audit.proposal_id in rejected_proposal_ids
    }
    return len(failed_model_attempt_ids | failed_acceptance_attempt_ids)
def _technical_retry_due(
    projection: _ExpressionRetryProjection,
    process: TriggerProcess,
) -> datetime:
    if process.claim_lease is None:
        raise ValueError("technical retry deadline requires an active claim")
    failure_count = max(
        1,
        expression_episode_technical_failure_count(projection, process),
    )
    delay_seconds = EXPRESSION_RETRY_DELAYS_SECONDS[
        min(failure_count - 1, len(EXPRESSION_RETRY_DELAYS_SECONDS) - 1)
    ]
    return process.claim_lease.acquired_at + timedelta(seconds=delay_seconds)
def expression_episode_work_due(
    projection: _ExpressionRetryProjection,
    process: TriggerProcess,
    *,
    owner_id: str | None = None,
) -> datetime | None:
    if process.process_kind != PROCESS_KIND or process.state == "terminal":
        return None
    observation_event_ref = _observation_event_ref(projection, process)
    if observation_event_ref is None:
        return None
    if process.state == "open":
        return projection.logical_time
    if process.claim_lease is None:
        return None
    def lease_bound(local_due: datetime) -> datetime:
        if owner_id is not None and process.claim_lease is not None:
            if process.claim_lease.owner_id == owner_id:
                return local_due
        return max(local_due, process.claim_lease.expires_at)
    if _reply_proposal_audits(
        projection,
        process=process,
        observation_event_ref=observation_event_ref,
    ):
        return process.claim_lease.acquired_at
    failed_acceptances = _current_attempt_acceptance_decisions(
        projection,
        process=process,
        observation_event_ref=observation_event_ref,
    )
    if any(decision.status == "rejected" for decision in failed_acceptances):
        return _technical_retry_due(projection, process)
    if any(decision.status == "stale" for decision in failed_acceptances):
        return process.claim_lease.acquired_at
    if _current_attempt_has_terminal_technical_failure(
        projection,
        process=process,
        observation_event_ref=observation_event_ref,
    ):
        return _technical_retry_due(projection, process)
    return lease_bound(process.claim_lease.acquired_at)
def inbound_appraisal_retry_due(
    projection: _ExpressionRetryProjection,
    appraisal: TriggerProcess,
) -> datetime | None:
    from .appraisal_trigger import (
        CHARACTER_INTERIOR_INBOUND_ATTEMPT_PREFIX,
        is_interaction_appraisal_audit,
    )
    if (
        appraisal.process_kind != "interaction_appraisal"
        or appraisal.state != "claimed"
        or appraisal.claim_lease is None
        or not appraisal.claim_lease.attempt_id.startswith(CHARACTER_INTERIOR_INBOUND_ATTEMPT_PREFIX)
        or not appraisal.source_evidence_ref
    ):
        return None
    matches = tuple(process for process in projection.trigger_processes
        if process.process_kind == PROCESS_KIND
        and process.state == "claimed"
        and process.source_evidence_ref == appraisal.source_evidence_ref)
    if len(matches) != 1:
        return None
    expression = matches[0]
    observation_ref = _observation_event_ref(projection, expression)
    if observation_ref is None or not _current_attempt_has_terminal_technical_failure(
        projection, process=expression, observation_event_ref=observation_ref,
    ):
        return None
    if any(
        audit.trigger_ref == observation_ref
        and (
            audit.attempt_id in expression.attempt_ids
            or audit.proposal_id.startswith(_INBOUND_EXPRESSION_PROPOSAL_PREFIXES)
            or is_interaction_appraisal_audit(audit)
        )
        for audit in projection.proposal_audits
    ):
        return None
    return expression_episode_work_due(projection, expression)
def _eligible_expression_retry_processes(
    projection: _ExpressionRetryProjection,
    *,
    owner_id: str | None = None,
) -> tuple[TriggerProcess, ...]:
    eligible: list[TriggerProcess] = []
    for process in projection.trigger_processes:
        if (
            expression_episode_work_due(
                projection,
                process,
                owner_id=owner_id,
            )
            is None
        ):
            continue
        eligible.append(process)
    return tuple(eligible)
def next_expression_retry_due(
    projection: _ExpressionRetryProjection,
    *,
    owner_id: str | None = None,
) -> datetime | None:
    deadlines = tuple(
        due
        for process in _eligible_expression_retry_processes(
            projection,
            owner_id=owner_id,
        )
        if (
            due := expression_episode_work_due(
                projection,
                process,
                owner_id=owner_id,
            )
        )
        is not None
    )
    return min(deadlines, default=None)
def due_expression_retry_processes(
    projection: _ExpressionRetryProjection,
    *,
    at: datetime,
    owner_id: str | None = None,
) -> tuple[TriggerProcess, ...]:
    due_processes = tuple(
        process
        for process in _eligible_expression_retry_processes(
            projection,
            owner_id=owner_id,
        )
        if (
            deadline := expression_episode_work_due(
                projection,
                process,
                owner_id=owner_id,
            )
        )
        is not None
        and deadline <= at
    )
    return tuple(
        sorted(
            due_processes,
            key=lambda process: (
                expression_episode_work_due(
                    projection,
                    process,
                    owner_id=owner_id,
                ),
                process.trigger_id,
            ),
        )
    )
def expression_episode_complete_event(
    *,
    world_id: str,
    process: TriggerProcess,
    at: datetime,
    trace_id: str,
    correlation_id: str,
    outcome_ref: str,
    superseding_observation_event_ref: str | None = None,
) -> WorldEvent:
    if (
        process.process_kind != PROCESS_KIND
        or process.state != "claimed"
        or process.claim_lease is None
    ):
        raise ValueError("expression episode completion requires its claimed lifecycle")
    if (
        superseding_observation_event_ref is not None
        and outcome_ref != "expression-episode:superseded-by-newer-inbound"
    ):
        raise ValueError(
            "expression episode inbound supersession requires its exact outcome"
        )
    payload = {
        "trigger_id": process.trigger_id,
        "owner_id": process.claim_lease.owner_id,
        "attempt_id": process.claim_lease.attempt_id,
        "completed_at": at.isoformat(),
        "runtime_outcome_ref": outcome_ref,
        **(
            {
                "superseding_observation_event_ref": (
                    superseding_observation_event_ref
                )
            }
            if superseding_observation_event_ref is not None
            else {}
        ),
    }
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:expression-episode:completed:" + _digest(payload),
        world_id=world_id,
        event_type="TriggerProcessCompleted",
        logical_time=at,
        created_at=at,
        actor=process.claim_lease.owner_id,
        source="world-runtime:expression-episode",
        trace_id=trace_id,
        causation_id=superseding_observation_event_ref or process.trigger_id,
        correlation_id=correlation_id,
        idempotency_key="expression-episode:completed:" + _digest(
            {"world_id": world_id, "payload": payload}
        ),
        payload=payload,
    )
def expression_episode_has_authorized_action(
    projection: _ExpressionRetryProjection,
    process: TriggerProcess,
) -> bool:
    observation_event_ref = _observation_event_ref(projection, process)
    if observation_event_ref is None:
        return False
    proposal_ids = {
        audit.proposal_id
        for audit in _reply_proposal_audits(
            projection,
            process=process,
            observation_event_ref=observation_event_ref,
        )
    }
    if not proposal_ids:
        return False
    plan_ids = {
        manifest.plan_id
        for manifest in projection.minimal_reply_manifests
        if manifest.proposal_id in proposal_ids
    }
    plan_ids.update(
        manifest.plan_id
        for manifest in projection.expression_plan_manifests
        if manifest.proposal_id in proposal_ids
    )
    return any(
        action.expression_plan_id in plan_ids
        for action in projection.actions
        if action.expression_plan_id is not None
    )
def expression_episode_retry_reclaim_is_authorized(
    projection: _ExpressionRetryProjection,
    process: TriggerProcess,
    *,
    at: datetime,
) -> bool:
    if (
        process.process_kind != PROCESS_KIND
        or process.state != "claimed"
        or process.claim_lease is None
        or at >= process.claim_lease.expires_at
    ):
        return False
    observation_event_ref = _observation_event_ref(projection, process)
    if observation_event_ref is None:
        return False
    if _reply_proposal_audits(
        projection,
        process=process,
        observation_event_ref=observation_event_ref,
    ):
        return False
    failed_acceptances = _current_attempt_acceptance_decisions(
        projection,
        process=process,
        observation_event_ref=observation_event_ref,
    )
    current_attempt_is_terminal = _current_attempt_has_terminal_technical_failure(
        projection,
        process=process,
        observation_event_ref=observation_event_ref,
    ) or any(decision.status == "rejected" for decision in failed_acceptances)
    if not current_attempt_is_terminal:
        return False
    if expression_episode_has_authorized_action(projection, process):
        return False
    return at >= _technical_retry_due(projection, process)
__all__ = [
    "EXPRESSION_RETRY_DELAYS_SECONDS",
    "EXPRESSION_TECHNICAL_NOTICE_POLICY_ID",
    "ExpressionTechnicalNoticeCandidate",
    "PROCESS_KIND",
    "due_expression_retry_processes",
    "expression_episode_attempt_id",
    "expression_episode_claim_event",
    "expression_episode_complete_event",
    "expression_episode_has_authorized_action",
    "expression_episode_open_event",
    "expression_episode_retry_reclaim_is_authorized",
    "expression_episode_trigger_id",
    "expression_episode_technical_notice_candidates",
    "next_expression_retry_due",
    "inbound_appraisal_retry_due",
]
