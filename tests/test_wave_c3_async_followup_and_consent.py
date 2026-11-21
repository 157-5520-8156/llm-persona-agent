"""Comprehensive Wave C3 verification suite.

Covers:
1. N08: True Async Secondary Follow-Up & 10-45s Post-Send Micro-Afterthought
   - Window bounds, deterministic hash-bound cancellation token, restart recovery
     via SQLite ledger projection + `collect_clock_wake_dues`, same-second and
     cross-turn counterpart interjection cancellation, and cold SQLite replay
     determinism.
2. B07: Direction 1 Async Closure (`come_back` / True `silent` / 5-8 Bubble Bursts)
   - Post-class `come_back` end-to-end delivery on `QQC2CHost` + `SQLiteWorldLedger`
     surviving both an in-class brief reply and daemon restart, plus grace-window
     survival and post-due supersession.
   - True `silent` (`messages=[]`) terminal settlement on inbound and proactive
     turns (never treated as technical failure or forced retry), plus
     reconsideration `beat=beat` replacement fallback fix.
   - 5-8 bubble burst integrity (`beat_composition_pacing.py` + 7-bubble burst
     end-to-end delivery on `QQC2CHost` + `SQLiteWorldLedger` with zero truncation
     and bounded cumulative pacing).
3. B10 (B57/B61): `we_are` Relationship Explicitness & Content-Level Mutual Consent Contract
   - Clean separation of organic `ambiguous` / verified mutual `we_are` `lover`
     stage from explicit, revocable, content-level mutual consent.
   - Warmth/closeness/lover stage NEVER fabricates consent.
   - Fail-closed unilateral instant veto/revocation (`ConsentRevoked`,
     `DeclaredDisplayWithdrawn`, active intimate `BoundaryProjection`),
     cooling-off enforcement, re-grant after cooling-off, and cold SQLite replay
     determinism.
4. Slim4 context health (`audit_slim4_context_health` == 0 violations) and
   `RELATIONSHIP_POLICY_DIGEST` compatibility with production `epoch2`.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import pytest

from companion_daemon.config import Settings
from companion_daemon.llm import FakeCompanionModel
from companion_daemon.world_v2.accepted_ledger_batch import AcceptedLedgerBatchIssuer
from companion_daemon.world_v2.actor_authority_events import (
    ROOT_KEYSET_DIGEST,
    actor_authority_mutation_hash,
    root_envelope_signature_message,
)
from companion_daemon.world_v2.actor_authority_reducers import ACTOR_AUTHORITY_POLICY_DIGEST
from companion_daemon.world_v2.adult_media_authority import (
    ADULT_MEDIA_ACTION_SCOPE,
    ADULT_MEDIA_CAPABILITY_ID,
    ADULT_MEDIA_CAPABILITY_KIND,
    ADULT_MEDIA_CONSENT_ID,
    adult_media_is_authorized,
    evaluate_adult_media_authority,
)
from companion_daemon.world_v2.authorization_events import (
    CAPABILITY_POLICY_DIGEST,
    CONSENT_POLICY_DIGEST,
    ENFORCEMENT_EXTERNAL_PRINCIPAL_AUTH_POLICY_DIGEST,
    authorization_intent_hash,
    authorization_mutation_hash,
    authorization_scope_hash,
)
from companion_daemon.world_v2.beat_composition_pacing import (
    DEFAULT_BURST_BEAT_MIN_SECONDS,
    DEFAULT_BURST_MAX_TOTAL_SECONDS,
    burst_composition_schedule,
    composition_seconds,
)
from companion_daemon.world_v2.character_interior.contracts import InnerDecision
from companion_daemon.world_v2.character_interior.expression_reconsideration import (
    CharacterInteriorExpressionReconsiderationReviewer,
)
from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
)
from companion_daemon.world_v2.declared_display_contract import (
    DECLARED_DISPLAY_RECORDED,
    DECLARED_DISPLAY_WITHDRAWN,
    DeclaredDisplayRecordedPayload,
    DeclaredDisplayWithdrawnPayload,
)
from companion_daemon.world_v2.declared_due import collect_clock_wake_dues
from companion_daemon.world_v2.deliberation import (
    DeliberationResult,
    ModelResultAudit,
    ModelRoute,
)
from companion_daemon.world_v2.event_identity import domain_idempotency_key
from companion_daemon.world_v2.expression_plan_acceptance import (
    ExpressionPlanBudgetPolicy,
    derive_expression_plan_material,
)
from companion_daemon.world_v2.expression_plan_atomic_recorder import (
    ExpressionPlanAtomicRecorder,
)
from companion_daemon.world_v2.expression_reconsideration import (
    beat_requires_deterministic_interjection_cancel,
    expression_beat_is_gated,
    expression_reconsideration_events_for_observation,
    pending_micro_followup_beats,
)
from companion_daemon.world_v2.expression_reconsideration_runtime import (
    ExpressionReconsiderationRuntime,
)
from companion_daemon.world_v2.intimate_consent_contract import (
    DEFAULT_CONSENT_COOLING_OFF_SECONDS,
    evaluate_mutual_intimate_consent,
    verify_we_are_stage,
)
from companion_daemon.world_v2.later_expression_freshness import (
    counterpart_spoke_after,
    is_short_window_micro_followup,
    later_dispatch_allowed,
    later_stale_reason,
)
from companion_daemon.world_v2.post_send_micro_followup import (
    MICRO_FOLLOWUP_CANCEL_POLICY,
    build_post_send_cancellation_token,
    collect_micro_followup_wake_dues,
    derive_cancellation_token_for_action,
    evaluate_micro_followup_cancellation,
    iter_pending_micro_followups,
    validate_micro_followup_window,
)
from companion_daemon.world_v2.private_turn_state import PrivateTurnState
from companion_daemon.world_v2.proposal_audit import (
    ProposalAuditContext,
    ProposalAuditRecorder,
)
from companion_daemon.world_v2.proposal_envelope import (
    CanonicalTypedPayload,
    DecisionProposal,
    MinimalProposal,
    ProposalActionIntent,
    ProposalEvidenceRef,
    TypedChange,
)
from companion_daemon.world_v2.qq_c2c_host import build_qq_c2c_host
from companion_daemon.world_v2.relationship_media_context import (
    DeclaredDisplayV1,
    RelationshipMediaContextResolver,
)
from companion_daemon.world_v2.relationship_reducers import (
    RELATIONSHIP_POLICY_DIGEST,
    relationship_primary_id,
    relationship_stage_is_mutually_confirmed_we_are,
)
from companion_daemon.world_v2.revisit_intention_view import (
    REVISIT_INTENTION_GRACE,
    attach_open_revisit_advisory,
    due_unfinished_revisit,
    next_revisit_wake_due,
    open_unfinished_revisit,
    revisit_window_status,
    unfinished_revisits,
)
from companion_daemon.world_v2.schemas import (
    Action,
    BoundaryProjection,
    BudgetAccount,
    BudgetReservation,
    ClaimLease,
    CommittedWorldEventRef,
    ExecutionReceipt,
    Observation,
    ProjectionCursor,
    RelationshipBoundaryOrigin,
    RelationshipCommitmentDeliveryProof,
    RelationshipCommitmentOrigin,
    RelationshipCommitmentProjection,
    RelationshipHysteresisProjection,
    RelationshipStateOrigin,
    RelationshipStateProjection,
    RelationshipVariablesProjection,
    RevisitIntentionAuthority,
    TriggerProcess,
    WorldEvent,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger
from companion_daemon.world_v2.visible_physical_state import (
    VisiblePhysicalCue,
    VisiblePhysicalStateProjection,
)
from nacl.signing import SigningKey

NOW = datetime(2026, 11, 21, 10, 15, 0, tzinfo=UTC)
WORLD_ID = "world:wave-c3-test"
ROOT_KEY = SigningKey(bytes.fromhex("11" * 32))
RECIPIENT_REF = "user:geoff"
CHARACTER_REF = "character:celia"


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()


def _text_hash(text: str) -> str:
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def _world_event(
    *,
    event_id: str,
    event_type: str,
    payload: dict[str, object],
    at: datetime,
    actor: str = "system:test",
    causation_id: str = "cause:test",
    world_id: str = WORLD_ID,
    idempotency_key: str | None = None,
) -> WorldEvent:
    identity = (
        idempotency_key
        or domain_idempotency_key(event_type=event_type, world_id=world_id, payload=payload)
        or f"idempotency:{event_id}"
    )
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=world_id,
        event_type=event_type,
        logical_time=at,
        created_at=at,
        actor=actor,
        source="test:wave-c3",
        trace_id="trace:wave-c3",
        causation_id=causation_id,
        correlation_id="correlation:wave-c3",
        idempotency_key=identity,
        payload=payload,
    )


def _open_sqlite_ledger(db_path: Path, *, started_at: datetime = NOW) -> SQLiteWorldLedger:
    ledger = SQLiteWorldLedger(
        path=db_path,
        world_id=WORLD_ID,
        accepted_batch_issuer=AcceptedLedgerBatchIssuer(),
    )
    proj = ledger.project()
    if proj.world_revision == 0 and proj.ledger_sequence == 0:
        start_ev = _world_event(
            event_id="event:world-started:wave-c3",
            event_type="WorldStarted",
            payload={},
            at=started_at,
            idempotency_key=f"world-started:{WORLD_ID}",
        )
        account = BudgetAccount(
            account_id="account:reply",
            category="chat",
            window_id="window:wave-c3",
            limit=10_000,
            reserved=0,
            spent=0,
        )
        acct_ev = _world_event(
            event_id="event:budget-account:reply",
            event_type="BudgetAccountConfigured",
            payload={"account": account.model_dump(mode="json")},
            at=started_at,
            idempotency_key=f"budget-account:{WORLD_ID}:account:reply",
        )
        ledger.commit(
            (start_ev, acct_ev),
            expected_world_revision=0,
            expected_deliberation_revision=0,
            commit_id="commit:bootstrap:wave-c3",
        )
    return ledger


def _commit_events(
    ledger: SQLiteWorldLedger,
    events: tuple[WorldEvent, ...],
    *,
    commit_id: str,
) -> None:
    proj = ledger.project()
    ledger.commit(
        events,
        expected_world_revision=proj.world_revision,
        expected_deliberation_revision=proj.deliberation_revision,
        commit_id=commit_id,
    )


def _make_obs(
    *,
    observation_id: str,
    at: datetime,
    text: str,
    source_event_id: str,
    actor: str = RECIPIENT_REF,
) -> Observation:
    return Observation(
        schema_version="world-v2.1",
        observation_id=observation_id,
        world_id=WORLD_ID,
        logical_time=at,
        created_at=at,
        trace_id=f"trace:{observation_id}",
        causation_id=source_event_id,
        correlation_id="correlation:wave-c3",
        source="platform:qq",
        source_event_id=source_event_id,
        actor=actor,
        channel="qq",
        payload_ref=f"payload:{observation_id}",
        payload_hash=_text_hash(text),
        text=text,
        received_at=at,
    )


def _obs_event(event_id: str, obs: Observation) -> WorldEvent:
    payload = obs.model_dump(mode="json")
    identity = (
        domain_idempotency_key(
            event_type="ObservationRecorded",
            world_id=obs.world_id,
            payload=payload,
        )
        or f"obs:{obs.observation_id}"
    )
    return WorldEvent.from_payload(
        schema_version=obs.schema_version,
        event_id=event_id,
        world_id=obs.world_id,
        event_type="ObservationRecorded",
        logical_time=obs.logical_time,
        created_at=obs.created_at,
        actor=obs.actor,
        source=obs.source,
        trace_id=obs.trace_id,
        causation_id=obs.causation_id,
        correlation_id=obs.correlation_id,
        idempotency_key=identity,
        payload=payload,
    )


def _advance_clock(ledger: SQLiteWorldLedger, *, to: datetime, tag: str) -> None:
    proj = ledger.project()
    assert proj.logical_time is not None
    if to <= proj.logical_time:
        return
    payload = {
        "logical_time_from": proj.logical_time.isoformat(),
        "logical_time_to": to.isoformat(),
    }
    ev = _world_event(
        event_id=f"event:clock:{tag}",
        event_type="ClockAdvanced",
        payload=payload,
        at=to,
        actor="system:clock",
        causation_id=f"cause:clock:{tag}",
    )
    _commit_events(ledger, (ev,), commit_id=f"commit:clock:{tag}")


def _commit_two_beat_micro_followup_plan(
    ledger: SQLiteWorldLedger,
    *,
    sent_at: datetime,
    delay_seconds: int = 18,
    expiry_slack_seconds: int = 120,
    plan_id: str = "plan:micro:1",
    cancel_policy: str = MICRO_FOLLOWUP_CANCEL_POLICY,
) -> tuple[str, str, str, str]:
    """Commit real Observation -> ProposalAudit -> ExpressionPlanAtomicRecorder -> Beat 1 delivered."""
    obs = _make_obs(
        observation_id="obs:initial:1",
        at=sent_at,
        text="明天去不去书店？",
        source_event_id="platform:msg:1",
    )
    obs_ev = _obs_event("event:observation:initial:1", obs)
    _commit_events(ledger, (obs_ev,), commit_id="commit:obs:initial:1")

    proj_after_obs = ledger.project()
    window = validate_micro_followup_window(
        sent_at=sent_at,
        delay_seconds=delay_seconds,
        expiry_slack_seconds=expiry_slack_seconds,
    )
    proposal_id = f"proposal:{plan_id}"
    change_id = f"change:{plan_id}"
    b1_id = f"beat:{plan_id}:1"
    b2_id = f"beat:{plan_id}:2"
    text1 = "行啊，明天下午有空"
    text2 = "对了记得别又迟到十分钟"
    h1 = _text_hash(text1)
    h2 = _text_hash(text2)

    evidence = ProposalEvidenceRef(
        ref_id=obs_ev.event_id,
        evidence_kind="observed_message",
        source_world_revision=proj_after_obs.world_revision,
        immutable_hash=f"sha256:{obs_ev.payload_hash}",
    )
    proposal = DecisionProposal(
        proposal_id=proposal_id,
        trigger_ref=obs_ev.event_id,
        evaluated_world_revision=proj_after_obs.world_revision,
        evidence_refs=(evidence,),
        proposed_changes=(
            TypedChange(
                change_id=change_id,
                kind="expression_plan_transition",
                target_id=plan_id,
                transition="accept",
                evidence_refs=(obs_ev.event_id,),
                payload=CanonicalTypedPayload.from_value(
                    payload_schema="expression_plan_transition.v1",
                    value={
                        "plan_id": plan_id,
                        "overall_intent": "quick reply followed by 18s micro-afterthought",
                        "ordering_policy": "dependencies",
                        "terminal_policy": "settle_after_terminal_beats",
                        "beat_drafts": [
                            {
                                "beat_id": b1_id,
                                "inline_text": text1,
                                "materialized_payload_ref": f"payload:{b1_id}",
                                "payload_hash": h1,
                                "content_type": "text/plain",
                                "dependency_beat_ids": [],
                                "delay_window": None,
                                "cancel_policy": "cancel-before-dispatch",
                                "reconsider_policy": "reconsider-on-new-observation",
                                "merge_policy": "never",
                            },
                            {
                                "beat_id": b2_id,
                                "inline_text": text2,
                                "materialized_payload_ref": f"payload:{b2_id}",
                                "payload_hash": h2,
                                "content_type": "text/plain",
                                "dependency_beat_ids": [b1_id],
                                "delay_window": {
                                    "not_before": window.not_before.isoformat(),
                                    "expires_at": window.expires_at.isoformat(),
                                },
                                "cancel_policy": cancel_policy,
                                "reconsider_policy": "reconsider-on-new-observation",
                                "merge_policy": "never",
                            },
                        ],
                    },
                ),
            ),
        ),
        action_intents=(
            ProposalActionIntent(
                intent_id=f"intent:{plan_id}:1",
                kind="reply",
                layer="external_action",
                target=RECIPIENT_REF,
                payload_ref=f"payload:{b1_id}",
                payload_hash=h1,
                causal_change_id=change_id,
                beat_ref=b1_id,
            ),
            ProposalActionIntent(
                intent_id=f"intent:{plan_id}:2",
                kind="followup",
                layer="external_action",
                target=RECIPIENT_REF,
                payload_ref=f"payload:{b2_id}",
                payload_hash=h2,
                causal_change_id=change_id,
                beat_ref=b2_id,
                dependencies=(f"intent:{plan_id}:1",),
                due_window=(window.not_before, window.expires_at),
            ),
        ),
        confidence=8_000,
        brief_rationale="Quick reply with optional short-window post-send afterthought.",
        behavior_tendency="respond",
        stance="warm",
        display_strategy="natural",
        timing_choice="now",
    )
    model_call_id = f"model-call:{plan_id}:1"
    response_hash = "b" * 64
    model_result_ref = (
        "model-result:"
        + _digest({"model_call_id": model_call_id, "response_hash": response_hash})
    )
    attempt_audit = ModelResultAudit(
        model_call_id=model_call_id,
        model_result_ref=model_result_ref,
        attempt_id=f"attempt:{plan_id}:1",
        route=ModelRoute(tier="flash", reason_code="ordinary", router_version="router.1"),
        model_id="fixture:wave-c3",
        model_version="fixture:wave-c3.1",
        request_hash="a" * 64,
        response_hash=response_hash,
        status="proposal_validated",
        input_tokens=10,
        output_tokens=20,
    )
    capsule_id = "c" * 64
    deliberation = DeliberationResult(
        result_id="deliberation:"
        + _digest(
            {
                "capsule_id": capsule_id,
                "proposal_hash": proposal.proposal_hash,
                "attempt_audits": [attempt_audit.model_dump(mode="json")],
            }
        ),
        capsule_id=capsule_id,
        proposal=proposal,
        audit=attempt_audit,
        attempt_audits=(attempt_audit,),
    )
    recorded = ProposalAuditRecorder(ledger=ledger).record(
        deliberation,
        ProposalAuditContext(
            world_id=WORLD_ID,
            trigger_ref=obs_ev.event_id,
            logical_time=sent_at,
            created_at=sent_at,
            actor=CHARACTER_REF,
            source="test:wave-c3",
            trace_id="trace:wave-c3",
            causation_id=obs_ev.event_id,
            correlation_id="correlation:wave-c3",
            evaluated_world_revision=proj_after_obs.world_revision,
            expected_commit_world_revision=proj_after_obs.world_revision,
            expected_deliberation_revision=proj_after_obs.deliberation_revision,
            expected_ledger_sequence=proj_after_obs.ledger_sequence,
        ),
    )
    proj_after_audit = ledger.project()
    audit_proj = next(
        item for item in proj_after_audit.proposal_audits if item.proposal_id == proposal_id
    )
    account = next(
        item for item in proj_after_audit.budget_accounts if item.account_id == "account:reply"
    )
    material = derive_expression_plan_material(
        audit=audit_proj,
        cursor=recorded.cursor,
        world_id=WORLD_ID,
        policy=ExpressionPlanBudgetPolicy(
            account_id="account:reply",
            amount_limit_per_action=1,
            actor=CHARACTER_REF,
            allowed_targets=(RECIPIENT_REF,),
            recovery_policy="effect_once",
        ),
        account=account,
        logical_time=sent_at,
        created_at=sent_at,
        trace_id="trace:wave-c3",
        correlation_id="correlation:wave-c3",
        source_observation=obs,
    )
    batch = ExpressionPlanAtomicRecorder(
        batch_issuer=ledger._accepted_batch_issuer  # type: ignore[arg-type]
    ).prepare_batch(
        acceptance_id=f"acceptance:{plan_id}",
        material=material,
        actor=CHARACTER_REF,
        source="test:wave-c3",
    )
    ledger.commit_accepted(batch, expected_cursor=material.cursor)

    a1_id = material.beats[0].action.action_id
    a2_id = material.beats[1].action.action_id

    # Deliver Beat 1 immediately (simulating quick first short reply)
    lease = ClaimLease(
        owner_id="worker:qq",
        attempt_id=f"attempt:{a1_id}:1",
        acquired_at=sent_at,
        expires_at=sent_at + timedelta(minutes=2),
    )
    receipt = ExecutionReceipt(
        receipt_id=f"receipt:{a1_id}",
        result_id=f"result:{a1_id}",
        action_id=a1_id,
        provider="qq",
        provider_ref="platform:message_id:9001",
        source_event_id="provider:event:9001",
        receipt_kind="terminal",
        observed_state="delivered",
        is_terminal=True,
        cost_actual=1,
        received_at=sent_at,
        raw_payload_hash="a" * 64,
    )
    receipt_ev = _world_event(
        event_id=f"event:receipt:{a1_id}",
        event_type="ExecutionReceiptRecorded",
        payload={"receipt": receipt.model_dump(mode="json")},
        at=sent_at,
    )
    deliver_b1 = (
        _world_event(
            event_id=f"event:schedule:{a1_id}",
            event_type="ActionScheduled",
            payload={"action_id": a1_id},
            at=sent_at,
        ),
        _world_event(
            event_id=f"event:claim:{a1_id}",
            event_type="ActionClaimed",
            payload={"action_id": a1_id, "claim_lease": lease.model_dump(mode="json")},
            at=sent_at,
        ),
        _world_event(
            event_id=f"event:dispatch:{a1_id}",
            event_type="ActionDispatchStarted",
            payload={
                "action_id": a1_id,
                "owner_id": lease.owner_id,
                "attempt_id": lease.attempt_id,
                "started_at": sent_at.isoformat(),
            },
            at=sent_at,
        ),
        _world_event(
            event_id=f"event:delivered:{a1_id}",
            event_type="ActionDelivered",
            payload={"action_id": a1_id},
            at=sent_at,
        ),
        receipt_ev,
        _world_event(
            event_id=f"event:beat-settled:{b1_id}",
            event_type="ExpressionBeatSettled",
            payload={
                "acceptance_id": f"acceptance:{plan_id}",
                "proposal_id": proposal_id,
                "plan_id": plan_id,
                "beat_id": b1_id,
                "action_id": a1_id,
                "receipt_id": receipt.receipt_id,
                "receipt_event_ref": receipt_ev.event_id,
                "receipt_event_payload_hash": receipt_ev.payload_hash,
                "terminal_action_state": "delivered",
            },
            at=sent_at,
        ),
    )
    _commit_events(ledger, deliver_b1, commit_id=f"commit:deliver:{a1_id}")
    return plan_id, b1_id, b2_id, a2_id


# =============================================================================
# 1. N08: True Async Secondary Follow-Up & 10-45s Post-Send Micro-Afterthought
# =============================================================================


def test_n08_micro_followup_window_validation() -> None:
    short = validate_micro_followup_window(sent_at=NOW, delay_seconds=18)
    assert short.not_before == NOW + timedelta(seconds=18)
    assert short.expires_at == NOW + timedelta(seconds=138)
    assert short.is_short_afterthought_band is True

    broader = validate_micro_followup_window(sent_at=NOW, delay_seconds=180)
    assert broader.is_short_afterthought_band is False

    with pytest.raises(ValueError, match="outside"):
        validate_micro_followup_window(sent_at=NOW, delay_seconds=5)
    with pytest.raises(ValueError, match="outside"):
        validate_micro_followup_window(sent_at=NOW, delay_seconds=301)
    with pytest.raises(ValueError, match="timezone-aware"):
        validate_micro_followup_window(sent_at=datetime(2026, 11, 21, 10, 0), delay_seconds=15)


def test_n08_micro_followup_survives_sqlite_restart_and_wakes_at_not_before(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "n08-restart.sqlite"
    ledger = _open_sqlite_ledger(db_path, started_at=NOW)
    plan_id, _b1_id, b2_id, a2_id = _commit_two_beat_micro_followup_plan(
        ledger,
        sent_at=NOW,
        delay_seconds=22,
    )
    proj_before = ledger.project()
    act2_before = next(item for item in proj_before.actions if item.action_id == a2_id)
    assert is_short_window_micro_followup(act2_before) is True
    token_before = derive_cancellation_token_for_action(proj_before, act2_before)
    assert token_before is not None

    # Simulate full daemon restart: close & reopen cold SQLiteWorldLedger
    ledger.close()
    reopened = SQLiteWorldLedger(
        path=db_path,
        world_id=WORLD_ID,
        accepted_batch_issuer=AcceptedLedgerBatchIssuer(),
    )
    try:
        proj_after = reopened.project()
        assert proj_after.semantic_hash == proj_before.semantic_hash

        # Wake discovery from cold ledger projection via both declared_due & micro_followup
        due_at = NOW + timedelta(seconds=22)
        micro_dues = collect_micro_followup_wake_dues(proj_after, at_logical_time=NOW + timedelta(seconds=10))
        assert len(micro_dues) == 1
        assert micro_dues[0].due_at == due_at
        assert micro_dues[0].kind == "action.authorized_due"

        clock_dues = collect_clock_wake_dues(
            proj_after,
            computed={
                "social.initiative.cadence": None,
                "private_impression.interval": None,
                "memory.candidate_consolidation": None,
                "world_stimulus.technical_retry": None,
                "life.ecology": None,
            },
        )
        assert any(item.due_at == due_at and item.kind == "action.authorized_due" for item in clock_dues)

        # Token identity & digest survive restart identically
        act2_after = next(item for item in proj_after.actions if item.action_id == a2_id)
        token_after = derive_cancellation_token_for_action(proj_after, act2_after)
        assert token_after == token_before

        # Pending at t0 + 10s, due at t0 + 22s
        pending_views = iter_pending_micro_followups(proj_after, at_logical_time=NOW + timedelta(seconds=10))
        assert len(pending_views) == 1
        assert pending_views[0].verdict.status == "pending"
        assert pending_views[0].verdict.remaining_seconds == 12
        assert pending_views[0].plan_id == plan_id
        assert pending_views[0].beat_id == b2_id

        due_views = iter_pending_micro_followups(proj_after, at_logical_time=due_at)
        assert len(due_views) == 1
        assert due_views[0].verdict.status == "due"
        assert later_dispatch_allowed(proj_after, act2_after, due_at) is True

        # Deliver Beat 2 at due_at on the restarted ledger (no counterpart interjection)
        _advance_clock(reopened, to=due_at, tag="n08:due")
        lease2 = ClaimLease(
            owner_id="worker:qq",
            attempt_id=f"attempt:{a2_id}:1",
            acquired_at=due_at,
            expires_at=due_at + timedelta(minutes=2),
        )
        receipt2 = ExecutionReceipt(
            receipt_id=f"receipt:{a2_id}",
            result_id=f"result:{a2_id}",
            action_id=a2_id,
            provider="qq",
            provider_ref="platform:message_id:9002",
            source_event_id="provider:event:9002",
            receipt_kind="terminal",
            observed_state="delivered",
            is_terminal=True,
            cost_actual=1,
            received_at=due_at,
            raw_payload_hash="b" * 64,
        )
        receipt2_ev = _world_event(
            event_id=f"event:receipt:{a2_id}",
            event_type="ExecutionReceiptRecorded",
            payload={"receipt": receipt2.model_dump(mode="json")},
            at=due_at,
        )
        _commit_events(
            reopened,
            (
                _world_event(
                    event_id=f"event:schedule:{a2_id}",
                    event_type="ActionScheduled",
                    payload={"action_id": a2_id},
                    at=due_at,
                ),
                _world_event(
                    event_id=f"event:claim:{a2_id}",
                    event_type="ActionClaimed",
                    payload={"action_id": a2_id, "claim_lease": lease2.model_dump(mode="json")},
                    at=due_at,
                ),
                _world_event(
                    event_id=f"event:dispatch:{a2_id}",
                    event_type="ActionDispatchStarted",
                    payload={
                        "action_id": a2_id,
                        "owner_id": lease2.owner_id,
                        "attempt_id": lease2.attempt_id,
                        "started_at": due_at.isoformat(),
                    },
                    at=due_at,
                ),
                _world_event(
                    event_id=f"event:delivered:{a2_id}",
                    event_type="ActionDelivered",
                    payload={"action_id": a2_id},
                    at=due_at,
                ),
                receipt2_ev,
                _world_event(
                    event_id=f"event:beat-settled:{b2_id}",
                    event_type="ExpressionBeatSettled",
                    payload={
                        "acceptance_id": f"acceptance:{plan_id}",
                        "proposal_id": f"proposal:{plan_id}",
                        "plan_id": plan_id,
                        "beat_id": b2_id,
                        "action_id": a2_id,
                        "receipt_id": receipt2.receipt_id,
                        "receipt_event_ref": receipt2_ev.event_id,
                        "receipt_event_payload_hash": receipt2_ev.payload_hash,
                        "terminal_action_state": "delivered",
                    },
                    at=due_at,
                ),
            ),
            commit_id=f"commit:deliver:{a2_id}",
        )
        delivered_proj = reopened.project()
        act2_done = next(item for item in delivered_proj.actions if item.action_id == a2_id)
        assert act2_done.state == "delivered"
        assert collect_micro_followup_wake_dues(delivered_proj) == ()
        delivered_hash = delivered_proj.semantic_hash
    finally:
        reopened.close()

    cold = SQLiteWorldLedger(
        path=db_path,
        world_id=WORLD_ID,
        accepted_batch_issuer=AcceptedLedgerBatchIssuer(),
    )
    try:
        assert cold.project().semantic_hash == delivered_hash
    finally:
        cold.close()


@pytest.mark.asyncio
async def test_n08_counterpart_interjection_deterministically_cancels_across_restart_and_cold_replay(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "n08-cancel.sqlite"
    ledger = _open_sqlite_ledger(db_path, started_at=NOW)
    plan_id, _b1_id, b2_id, a2_id = _commit_two_beat_micro_followup_plan(
        ledger,
        sent_at=NOW,
        delay_seconds=25,
        cancel_policy=MICRO_FOLLOWUP_CANCEL_POLICY,
    )
    proj = ledger.project()
    act2 = next(item for item in proj.actions if item.action_id == a2_id)
    beat2 = next(item for item in proj.expression_beats if item.beat_id == b2_id)
    assert beat_requires_deterministic_interjection_cancel(beat2, act2) is True
    assert len(pending_micro_followup_beats(proj)) == 1
    token = derive_cancellation_token_for_action(proj, act2)
    assert token is not None

    # Counterpart replies at t0 + 9s (before the 25s micro-afterthought fires)
    interject_at = NOW + timedelta(seconds=9)
    _advance_clock(ledger, to=interject_at, tag="interject:2")
    proj = ledger.project()
    interject_obs = _make_obs(
        observation_id="obs:interject:2",
        at=interject_at,
        text="好呀我提前十分钟出门！",
        source_event_id="platform:msg:2",
    )
    interject_ev = _obs_event("event:observation:interject:2", interject_obs)
    reconsider_events = expression_reconsideration_events_for_observation(
        projection=proj,
        observation=interject_obs,
        source_event=interject_ev,
    )
    assert len(reconsider_events) == 1
    _commit_events(
        ledger,
        (interject_ev, *reconsider_events),
        commit_id="commit:obs-and-gate:2",
    )

    # Immediately blocked from dispatch & marked cancelled by cancellation token
    gated_proj = ledger.project()
    act2_gated = next(item for item in gated_proj.actions if item.action_id == a2_id)
    assert expression_beat_is_gated(projection=gated_proj, plan_id=plan_id, beat_id=b2_id) is True
    assert later_stale_reason(gated_proj, act2_gated, NOW + timedelta(seconds=25)) == "counterpart_spoke"
    assert later_dispatch_allowed(gated_proj, act2_gated, NOW + timedelta(seconds=25)) is False
    verdict = evaluate_micro_followup_cancellation(
        projection=gated_proj,
        token=token,
        at_logical_time=interject_at,
        not_before=act2_gated.not_before,
        expires_at=act2_gated.expires_at,
        followup_action_id=a2_id,
        followup_plan_id=plan_id,
        followup_beat_id=b2_id,
    )
    assert verdict.status == "cancelled"
    assert verdict.reason == "counterpart_interjected"
    assert verdict.superseding_event_ref == interject_ev.event_id

    # Simulate daemon restart BEFORE draining the reconsideration trigger!
    ledger.close()
    reopened = SQLiteWorldLedger(
        path=db_path,
        world_id=WORLD_ID,
        accepted_batch_issuer=AcceptedLedgerBatchIssuer(),
    )
    try:
        # reviewer=None proves deterministic cross-turn cancellation requires NO LLM call
        runtime = ExpressionReconsiderationRuntime(
            ledger=reopened,
            owner_id="worker:wave-c3:reconsideration",
            reviewer=None,
        )
        run_result = await runtime.drain_one()
        assert run_result.status == "cancelled"
        assert run_result.disposition == "cancel"

        settled = reopened.project()
        act2_final = next(item for item in settled.actions if item.action_id == a2_id)
        plan_final = next(item for item in settled.expression_plans if item.plan_id == plan_id)
        res2_final = next(
            item
            for item in settled.budget_reservations
            if item.reservation_id == act2_final.budget_reservation_id
        )
        assert act2_final.state == "cancelled"
        assert plan_final.state == "terminated"
        assert res2_final.state == "released"
        # No transport receipt was ever created for Beat 2
        assert not any(r.action_id == a2_id for r in settled.execution_receipts)
        # Wake dues are now empty
        assert collect_micro_followup_wake_dues(settled) == ()
        final_hash = settled.semantic_hash
    finally:
        reopened.close()

    # Cold SQLite replay determinism check
    cold = SQLiteWorldLedger(
        path=db_path,
        world_id=WORLD_ID,
        accepted_batch_issuer=AcceptedLedgerBatchIssuer(),
    )
    try:
        assert cold.project().semantic_hash == final_hash
    finally:
        cold.close()


def test_n08_same_second_counterpart_interjection_caught_by_world_revision(
    tmp_path: Path,
) -> None:
    """Even when counterpart replies in the exact same logical second as authorization,
    world_revision catches the interjection deterministically."""
    db_path = tmp_path / "n08-same-second.sqlite"
    ledger = _open_sqlite_ledger(db_path, started_at=NOW)
    try:
        plan_id, _b1_id, b2_id, a2_id = _commit_two_beat_micro_followup_plan(
            ledger,
            sent_at=NOW,
            delay_seconds=15,
        )
        proj = ledger.project()
        act2 = next(item for item in proj.actions if item.action_id == a2_id)
        token = derive_cancellation_token_for_action(proj, act2)
        assert token is not None

        # Same exact timestamp NOW, strictly higher world_revision!
        same_sec_obs = _make_obs(
            observation_id="obs:same-second:2",
            at=NOW,
            text="等等先别急",
            source_event_id="platform:msg:same-sec",
        )
        same_sec_ev = _obs_event("event:observation:same-second:2", same_sec_obs)
        _commit_events(ledger, (same_sec_ev,), commit_id="commit:same-second:2")

        after = ledger.project()
        act2_after = next(item for item in after.actions if item.action_id == a2_id)
        assert later_stale_reason(after, act2_after, NOW + timedelta(seconds=15)) == "counterpart_spoke"
        assert later_dispatch_allowed(after, act2_after, NOW + timedelta(seconds=15)) is False
        verdict = evaluate_micro_followup_cancellation(
            projection=after,
            token=token,
            at_logical_time=NOW + timedelta(seconds=15),
            not_before=act2_after.not_before,
            expires_at=act2_after.expires_at,
            followup_action_id=a2_id,
            followup_plan_id=plan_id,
            followup_beat_id=b2_id,
        )
        assert verdict.status == "cancelled"
        assert verdict.reason == "counterpart_interjected"
    finally:
        ledger.close()


# =============================================================================
# 2. B07: Direction 1 Async Closure (`come_back` / True `silent` / 5-8 Bursts)
# =============================================================================


def test_b07_revisit_survives_in_class_brief_reply_and_grace_window_but_suppresses_post_due_speech() -> None:
    """Reproduces and proves the exact fix for the epoch2 revisit_intention_view.py bug."""
    t_class_msg = NOW  # 10:15:00
    t_brief_reply = NOW + timedelta(minutes=5)  # 10:20:00 (still in class!)
    t_class_end = NOW + timedelta(minutes=45)  # 11:00:00 (revisit not_before)
    t_expires = t_class_end + timedelta(seconds=60)  # 11:01:00 (inbound 60s expires_at)
    t_in_grace = t_class_end + timedelta(minutes=5)  # 11:05:00 (inside 1h grace)
    t_after_grace = t_expires + REVISIT_INTENTION_GRACE + timedelta(seconds=1)  # 12:01:01

    plan_a_id = "plan:expression:class-comeback"
    beat_a_id = "beat:expression:class-comeback:1"
    act_a_id = "action:expression-plan:class-comeback:1"

    plan_b_id = "plan:expression:in-class-en"
    act_b_id = "action:expression-plan:in-class-en:1"

    manifest_a = SimpleNamespace(
        plan_id=plan_a_id,
        acceptance_event_ref="event:acceptance:class-comeback",
        beats=(SimpleNamespace(beat_id=beat_a_id, action=SimpleNamespace(action_id=act_a_id)),),
        revisit=RevisitIntentionAuthority(
            source_plan_id=plan_a_id,
            source_beat_id=beat_a_id,
            thought="下课以后回来继续细说刚刚那个话题",
            not_before=t_class_end,
            expires_at=t_expires,
        ),
    )

    def make_projection(*, logical_time: datetime, include_post_due_speech: bool = False):
        refs = [
            CommittedWorldEventRef(
                event_id="event:expression-plan:plan:a",
                event_type="ExpressionPlanAccepted",
                world_revision=10,
                payload_hash="a" * 64,
                logical_time=t_class_msg,
            ),
            CommittedWorldEventRef(
                event_id="event:receipt:a",
                event_type="ExecutionReceiptRecorded",
                world_revision=11,
                payload_hash="b" * 64,
                logical_time=t_class_msg + timedelta(seconds=1),
            ),
            # She drops a quick 1-word "嗯" during class at 10:20 (BEFORE 11:00 not_before!)
            CommittedWorldEventRef(
                event_id="event:expression-plan:plan:b",
                event_type="ExpressionPlanAccepted",
                world_revision=20,
                payload_hash="c" * 64,
                logical_time=t_brief_reply,
            ),
            CommittedWorldEventRef(
                event_id="event:receipt:b",
                event_type="ExecutionReceiptRecorded",
                world_revision=21,
                payload_hash="d" * 64,
                logical_time=t_brief_reply + timedelta(seconds=1),
            ),
        ]
        receipts = [
            SimpleNamespace(action_id=act_a_id, observed_state="delivered"),
            SimpleNamespace(action_id=act_b_id, observed_state="delivered"),
        ]
        if include_post_due_speech:
            refs.append(
                CommittedWorldEventRef(
                    event_id="event:receipt:c-after-class",
                    event_type="ExecutionReceiptRecorded",
                    world_revision=30,
                    payload_hash="e" * 64,
                    logical_time=t_class_end + timedelta(minutes=2),
                )
            )
            receipts.append(
                SimpleNamespace(action_id="action:after-class-reply", observed_state="delivered")
            )
        return SimpleNamespace(
            logical_time=logical_time,
            committed_world_event_refs=tuple(refs),
            execution_receipts=tuple(receipts),
            expression_plan_manifests=(manifest_a,),
            expression_plans=(
                SimpleNamespace(plan_id=plan_a_id, event_ref="event:expression-plan:plan:a"),
                SimpleNamespace(plan_id=plan_b_id, event_ref="event:expression-plan:plan:b"),
            ),
            trigger_processes=(),
        )

    # 1. During class (10:30): open, wake scheduled for 11:00
    proj_mid = make_projection(logical_time=NOW + timedelta(minutes=15))
    open_view = open_unfinished_revisit(proj_mid)
    assert open_view is not None and open_view.plan_id == plan_a_id
    assert next_revisit_wake_due(proj_mid) == t_class_end
    assert revisit_window_status(open_view, logical_time=NOW + timedelta(minutes=15)) == "pending"
    assert due_unfinished_revisit(proj_mid) is None

    # 2. Class ends (11:00): due_only=True MUST return it (was previously dropped!)
    proj_due = make_projection(logical_time=t_class_end)
    due_view = due_unfinished_revisit(proj_due)
    assert due_view is not None and due_view.plan_id == plan_a_id
    assert revisit_window_status(due_view, logical_time=t_class_end) == "due"

    # 3. Past 60s expires_at (11:05, inside 1h grace): MUST still return it!
    proj_grace = make_projection(logical_time=t_in_grace)
    grace_view = due_unfinished_revisit(proj_grace)
    assert grace_view is not None and grace_view.plan_id == plan_a_id
    assert revisit_window_status(grace_view, logical_time=t_in_grace) == "in_grace"

    # 4. If she already came back and spoke AT/AFTER 11:00: cleanly superseded!
    proj_superseded = make_projection(logical_time=t_in_grace, include_post_due_speech=True)
    assert due_unfinished_revisit(proj_superseded) is None
    assert unfinished_revisits(proj_superseded, due_only=False) == ()

    # 5. Past expires_at + REVISIT_INTENTION_GRACE (12:01:01): expired!
    proj_expired = make_projection(logical_time=t_after_grace)
    assert due_unfinished_revisit(proj_expired) is None
    assert revisit_window_status(due_view, logical_time=t_after_grace) == "expired"


class _WaveC3DeliverySpy:
    def __init__(self) -> None:
        self.texts: list[str] = []
        self.messages: dict[str, str] = {}

    async def send_text(self, _recipient_id: str, text: str) -> dict[str, object]:
        message_id = f"qq-wave-c3-{len(self.texts) + 1}"
        self.texts.append(text)
        self.messages[message_id] = text
        return {"status": "ok", "data": {"message_id": message_id}}

    async def send_reaction(
        self, _recipient_id: str, *, message_id: str, reaction_id: str
    ) -> dict[str, object]:
        del message_id, reaction_id
        return {"status": "failed"}

    async def send_sticker(self, _recipient_id: str, *, sticker_id: str) -> dict[str, object]:
        del sticker_id
        return {"status": "failed"}

    async def send_typing(self, _recipient_id: str, *, state: str) -> dict[str, object]:
        del state
        return {"status": "ok", "data": {"message_id": "typing"}}

    async def get_message(self, _recipient_id: str, *, message_id: str) -> dict[str, object]:
        return {
            "status": "ok",
            "retcode": 0,
            "data": {"message_id": message_id, "message": self.messages[message_id]},
        }


def _json_material(messages: list[dict[str, str]]) -> dict[str, object]:
    for message in reversed(messages):
        try:
            material = json.loads(message["content"])
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
        if isinstance(material, dict):
            return material
    raise AssertionError("fixture did not receive a JSON turn capsule")


def _wrap_expression_response(
    messages: list[dict[str, str]], expression: dict[str, object]
) -> str:
    system = messages[0]["content"]
    if "appraisal_draft" not in system or "expression_draft" not in system:
        return json.dumps(expression, ensure_ascii=False)
    return json.dumps(
        {
            "appraisal_draft": {
                "appraise": False,
                "affect": "no_change",
                "brief_rationale": "No durable appraisal needed for this test turn.",
                "behavior_tendency": "choose_own_response",
                "stance": "self_directed",
                "display_strategy": "model_owned",
                "confidence": 7_000,
            },
            "expression_draft": expression,
        },
        ensure_ascii=False,
    )


def _extract_capability_source_ref(messages: list[dict[str, str]]) -> str:
    def walk(value: object) -> str | None:
        if isinstance(value, dict):
            manifest = value.get("capability_manifest")
            if isinstance(manifest, dict):
                refs = manifest.get("source_refs")
                if isinstance(refs, list) and refs and isinstance(refs[0], str):
                    return refs[0]
            for child in value.values():
                found = walk(child)
                if found is not None:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = walk(child)
                if found is not None:
                    return found
        return None

    for message in messages:
        try:
            decoded = json.loads(message["content"])
        except (json.JSONDecodeError, KeyError, TypeError):
            continue
        found = walk(decoded)
        if found is not None:
            return found
    raise AssertionError("proactive capability_manifest lacked source_refs")


class _ScriptedHostModel:
    model = "fixture:wave-c3-host"
    supports_required_tool_choice = True

    def __init__(self, *, inbound_routes: list[str], proactive_replies: list[dict[str, object]]) -> None:
        self._inbound_routes = list(inbound_routes)
        self._proactive_replies = list(proactive_replies)
        self.proactive_source_kinds: list[str] = []

    async def complete(
        self, messages: list[dict[str, str]], *, temperature: float = 0.8
    ) -> str:
        del temperature
        joined = "\n".join(item["content"] for item in messages)
        if "proactive_contact" in joined and "impulse_summary" in joined:
            for kind in ("revisit_intention", "post_silent", "ambient_presence", "spontaneous_contact"):
                if f'"source_kind":"{kind}"' in joined:
                    self.proactive_source_kinds.append(kind)
                    break
            reply = self._proactive_replies.pop(0)
            return json.dumps(
                {
                    "status": "decision",
                    "summary": "下课有空了，我自己决定回来接着说。",
                    "attended_source_refs": [],
                    "decision": {
                        "source_refs": [_extract_capability_source_ref(messages)],
                        "payload": reply,
                    },
                    "recall_query": None,
                    "proposals": [],
                },
                ensure_ascii=False,
            )

        material = _json_material(messages)
        obs_ref = material["current_trigger_message"]["observation_ref"]
        route = self._inbound_routes.pop(0)
        if route == "class_comeback":
            expression = {
                "private_turn_state": {
                    "contract": "private-turn-state.1",
                    "inner_state_summary": "正在上课，先简短说一声，下课再回来细聊。",
                    "attended_source_refs": [obs_ref],
                },
                "timing_choice": "now",
                "beats": [{"modality": "text", "text": "还在上课，下课了回来跟你说"}],
                "revisit": {
                    "thought": "下课回来把周末安排细说清楚",
                    "wait_seconds": 2700,
                    "expires_after_seconds": 2760,
                },
                "cadence": "conversational",
                "stance": "brief_in_class",
                "brief_rationale": "In class; schedule post-class revisit.",
                "confidence": 7_800,
                "world_claims": [],
            }
        elif route == "in_class_brief":
            expression = {
                "private_turn_state": {
                    "contract": "private-turn-state.1",
                    "inner_state_summary": "顺手回一个字，不影响下课再回来。",
                    "attended_source_refs": [obs_ref],
                },
                "timing_choice": "now",
                "beats": [{"modality": "text", "text": "嗯"}],
                "cadence": "conversational",
                "stance": "brief_ack",
                "brief_rationale": "Quick ack during class.",
                "confidence": 7_500,
                "world_claims": [],
            }
        elif route == "true_silent":
            expression = {
                "private_turn_state": {
                    "contract": "private-turn-state.1",
                    "inner_state_summary": "这会儿不想接话，先安静待着。",
                    "attended_source_refs": [obs_ref],
                },
                "timing_choice": "silent",
                "beats": [],
                "cadence": "conversational",
                "stance": "quiet_withhold",
                "brief_rationale": "Character chose genuine silence.",
                "confidence": 7_600,
                "world_claims": [],
            }
        elif route == "seven_bubble_burst":
            expression = {
                "private_turn_state": {
                    "contract": "private-turn-state.1",
                    "inner_state_summary": "情绪上头忍不住连发七条把委屈倒出来。",
                    "attended_source_refs": [obs_ref],
                },
                "timing_choice": "now",
                "beats": [
                    {"modality": "text", "text": "你刚才那句话真的把我气笑了"},
                    {"modality": "text", "text": "我明明前天就说过这周排得特别满"},
                    {"modality": "text", "text": "结果你一句轻飘飘的没事就糊弄过去"},
                    {"modality": "text", "text": "我不是非要你帮我解决什么"},
                    {"modality": "text", "text": "我就是想让你认真听我讲完"},
                    {"modality": "text", "text": "每次一到关键地方你就岔开"},
                    {"modality": "text", "text": "越想越憋屈"},
                ],
                "cadence": "conversational",
                "stance": "venting_burst",
                "brief_rationale": "High emotion 7-bubble burst.",
                "confidence": 8_200,
                "world_claims": [],
            }
        else:
            raise AssertionError(f"unknown route {route!r}")
        return _wrap_expression_response(messages, expression)

    async def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        tools: object | None = None,
        tool_choice: object | None = None,
    ) -> str:
        del tools, tool_choice
        return await self.complete(messages, temperature=temperature)


@pytest.mark.asyncio
async def test_b07_post_class_come_back_end_to_end_delivery_survives_in_class_reply_and_restart(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "b07-comeback-e2e.sqlite"
    clock = {"now": NOW}
    delivery = _WaveC3DeliverySpy()
    model = _ScriptedHostModel(
        inbound_routes=["class_comeback", "in_class_brief"],
        proactive_replies=[
            {
                "timing_choice": "now",
                "cadence": "conversational",
                "beats": [{"modality": "text", "text": "下课啦，刚才说周末去书店那个事我回来接上"}],
                "stance": "return_after_class",
                "brief_rationale": "Class ended; returning to unfinished thread.",
                "impulse_summary": "刚下课，记着刚才答应回来细说。",
                "confidence": 8_000,
                "world_claims": [],
            }
        ],
    )
    settings = Settings(
        _env_file=None,
        database_path=db_path,
        PRIMARY_USER_ID="geoff",
        WORLD_V2_EXPRESSION_EPISODE_MODE="off",
        WORLD_V2_TEXT_ENDPOINT_ENABLED=False,
    )

    async def skip_sleep(seconds: float) -> None:
        clock["now"] += timedelta(seconds=max(0.0, seconds))
        await asyncio.sleep(0)

    def make_host():
        return build_qq_c2c_host(
            settings=settings,
            recipient_id="10001",
            bootstrap_at=NOW,
            model=model,
            world_support_model=FakeCompanionModel(),
            delivery=delivery,
            ingress_now=lambda: clock["now"],
            ingress_sleep=skip_sleep,
            action_due_now=lambda: clock["now"],
            use_configured_recall_embedding=False,
        )

    # Phase 1: In class, she sends quick reply + schedules 45-min post-class come_back,
    # then 5 min later drops a quick "嗯" during class!
    host1 = make_host()
    try:
        out1 = await host1.inbound_text(
            message_id="msg:class:1",
            recipient_id="10001",
            text="周末去不去旧书市？",
            observed_at=NOW,
        )
        assert out1.status == "action_authorized"
        await host1.drain(max_action_units=8, max_background_units=8)

        t_brief = NOW + timedelta(minutes=5)
        clock["now"] = t_brief
        out2 = await host1.inbound_text(
            message_id="msg:class:2",
            recipient_id="10001",
            text="好哒你先认真听课",
            observed_at=t_brief,
        )
        assert out2.status == "action_authorized"
        await host1.drain(max_action_units=8, max_background_units=8)
        assert delivery.texts == ["还在上课，下课了回来跟你说", "嗯"]
    finally:
        await host1.aclose()

    # Phase 2: Simulated daemon restart + class finishes (NOW + 45m + 90s: inside grace!)
    t_after_class = NOW + timedelta(minutes=46, seconds=30)
    clock["now"] = t_after_class
    host2 = make_host()
    try:
        before_tick = host2.export_replay_evidence()
        logical_from = before_tick.projection.logical_time
        assert logical_from is not None
        await host2.tick(
            tick_id="tick:after-class-comeback",
            logical_time_from=logical_from,
            logical_time_to=t_after_class,
            observed_at=t_after_class,
            reason="class_finished_comeback_wake",
            run_life_ecology=False,
        )
        # Verify due_unfinished_revisit sees it even after in-class "嗯" and 90s past not_before!
        after_tick = host2.export_replay_evidence()
        assert due_unfinished_revisit(after_tick.projection) is not None

        await host2.drain(max_action_units=8, max_background_units=16)
        final = host2.export_replay_evidence()
        assert "revisit_intention" in model.proactive_source_kinds
        assert delivery.texts[-1] == "下课啦，刚才说周末去书店那个事我回来接上"
        assert final.projection.semantic_hash == final.replay.semantic_hash
        final_hash = final.projection.semantic_hash
    finally:
        await host2.aclose()

    # Phase 3: Cold restart replay check + effect-once check (no duplicate revisit send!)
    host3 = make_host()
    try:
        await host3.drain(max_action_units=8, max_background_units=16)
        replayed = host3.export_replay_evidence()
        assert len(delivery.texts) == 3
        assert replayed.projection.semantic_hash == final_hash
        assert replayed.replay.semantic_hash == final_hash
    finally:
        await host3.aclose()


@pytest.mark.asyncio
async def test_b07_true_silent_settles_cleanly_without_technical_failure_and_preserves_reconsideration(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "b07-true-silent.sqlite"
    clock = {"now": NOW}
    delivery = _WaveC3DeliverySpy()
    model = _ScriptedHostModel(
        inbound_routes=["true_silent"],
        proactive_replies=[],
    )
    settings = Settings(
        _env_file=None,
        database_path=db_path,
        PRIMARY_USER_ID="geoff",
        WORLD_V2_EXPRESSION_EPISODE_MODE="off",
        WORLD_V2_TEXT_ENDPOINT_ENABLED=False,
    )
    async def skip_sleep(seconds: float) -> None:
        clock["now"] += timedelta(seconds=max(0.0, seconds))
        await asyncio.sleep(0)

    host = build_qq_c2c_host(
        settings=settings,
        recipient_id="10001",
        bootstrap_at=NOW,
        model=model,
        world_support_model=FakeCompanionModel(),
        delivery=delivery,
        ingress_now=lambda: clock["now"],
        ingress_sleep=skip_sleep,
        action_due_now=lambda: clock["now"],
        use_configured_recall_embedding=False,
    )
    try:
        outcome = await host.inbound_text(
            message_id="msg:silent:1",
            recipient_id="10001",
            text="随便吧",
            observed_at=NOW,
        )
        assert outcome.status == "observed_only"
        assert delivery.texts == []

        await host.drain(max_action_units=8, max_background_units=8)
        ev = host.export_replay_evidence()
        episodes = [
            p for p in ev.projection.trigger_processes if p.process_kind == "expression_episode"
        ]
        assert len(episodes) == 1
        assert episodes[0].state == "terminal"
        assert "technical" not in str(episodes[0].runtime_outcome_ref or "")
        # Zero visible actions were created or forced
        assert not any(a.kind in {"reply", "followup"} for a in ev.projection.actions)
        assert ev.projection.semantic_hash == ev.replay.semantic_hash
    finally:
        await host.aclose()


@pytest.mark.asyncio
async def test_b07_reconsideration_reviewer_passes_beat_for_coalesced_replacement_lookup() -> None:
    """Proves character_interior/expression_reconsideration.py passes beat=beat to _accepted_replacement."""
    old_proposal = MinimalProposal(
        proposal_id="proposal:old-beat",
        trigger_ref="event:observation:old",
        evaluated_world_revision=4,
        confidence=7_000,
        brief_rationale="old pending beat",
        private_turn_state=PrivateTurnState(
            inner_state_summary="刚才想发的一句话。",
            attended_source_refs=("event:beat:old",),
        ),
        source_model_result="model-result:old",
        response_text="旧消息",
        stance="defer",
    )
    cursor = ProjectionCursor(world_revision=6, deliberation_revision=5, ledger_sequence=14)
    obs_event = _world_event(
        event_id="event:observation:interject-coalesced",
        event_type="ObservationRecorded",
        payload={"observation_id": "obs:coalesced:2", "text": "补充一句"},
        at=NOW,
        actor=RECIPIENT_REF,
    )
    process = TriggerProcess(
        trigger_id="trigger:reconsideration:coalesced",
        trigger_ref="expression-reconsideration:"
        + json.dumps(
            {"plan_id": "plan:old", "beat_id": "beat:old", "observation_id": "obs:coalesced:2"},
            separators=(",", ":"),
        ),
        process_kind="expression_reconsideration",
        source_evidence_ref=obs_event.event_id,
        state="claimed",
        claim_lease=ClaimLease(
            owner_id="worker:test",
            attempt_id="attempt:reconsider:coalesced",
            acquired_at=NOW,
            expires_at=NOW + timedelta(minutes=2),
        ),
        attempt_ids=("attempt:reconsider:coalesced",),
    )

    class _CoalescedLedger:
        blocks_event_loop = False

        def project_at(self, _cursor):
            return SimpleNamespace(
                logical_time=NOW,
                expression_beats=(
                    SimpleNamespace(
                        plan_id="plan:old",
                        beat_id="beat:old",
                        proposal_id=old_proposal.proposal_id,
                        event_ref="event:beat:old",
                        payload_ref="payload:old",
                        action_id="action:old",
                    ),
                ),
                stored_message_payloads=(
                    SimpleNamespace(payload_ref="payload:old", text="旧消息"),
                ),
                actions=(),
                # Notice replacement_audit has a DIFFERENT trigger_ref (coalesced observation!),
                # so finding it REQUIRES the beat=beat post-old-proposal lookup!
                proposal_audits=(
                    SimpleNamespace(
                        trigger_ref="event:observation:old",
                        proposal_id=old_proposal.proposal_id,
                        event_ref="event:proposal:old",
                        proposal_json=old_proposal.model_dump_json(),
                    ),
                    SimpleNamespace(
                        trigger_ref="event:observation:coalesced-batch-wrapper",
                        proposal_id="proposal:new-coalesced",
                        event_ref="event:proposal:new-coalesced",
                    ),
                ),
                expression_plan_manifests=(SimpleNamespace(proposal_id="proposal:new-coalesced"),),
            )

    class _SupersedeInterior:
        async def consider(self, opportunity):
            manifest = opportunity.capability_manifest
            assert manifest is not None
            author = {
                "model_id": "character-role:test",
                "model_version": "character-role:test.1",
                "model_call_id": "model-call:test",
                "request_hash": "sha256:" + "b" * 64,
                "response_hash": "sha256:" + "c" * 64,
                "attempt_ordinal": 0,
            }
            snap_hash = "a" * 64
            snap_id = f"inner-life-snapshot:sha256:{snap_hash}"
            return InnerDecision(
                inner_turn_id="character-inner-turn:coalesced",
                opportunity_ref=opportunity.opportunity_ref,
                actor_ref=opportunity.actor_ref,
                cursor=opportunity.cursor,
                snapshot_id=snap_id,
                snapshot_hash=snap_hash,
                status="decided",
                summary="用合并后的新回复替代旧气泡。",
                instant_private_self={"summary": "用合并后的新回复替代旧气泡。"},
                private_self_lineage={
                    "relation": "single_pass",
                    "initial_private_self": {"summary": "用合并后的新回复替代旧气泡。"},
                    "initial_snapshot_id": snap_id,
                    "initial_snapshot_hash": snap_hash,
                    "initial_author_lineage": author,
                    "final_private_self": {"summary": "用合并后的新回复替代旧气泡。"},
                    "final_snapshot_id": snap_id,
                    "final_snapshot_hash": snap_hash,
                    "final_author_lineage": author,
                },
                author_lineage=author,
                decision={
                    "contract": "character-interior-purpose-decision.1",
                    "purpose": "expression_reconsideration",
                    "source_refs": list(manifest.source_refs),
                    "capability_ref": manifest.capability_ref,
                    "capability_payload_hash": manifest.payload_hash,
                    "payload": {
                        "contract": "character-interior-expression-reconsideration-decision.1",
                        "disposition": "supersede",
                    },
                },
            )

    reviewer = CharacterInteriorExpressionReconsiderationReviewer(
        character_interior=_SupersedeInterior(),  # type: ignore[arg-type]
        ledger=_CoalescedLedger(),
        actor_ref=CHARACTER_REF,
    )
    decision = await reviewer.review(process=process, observation_event=obs_event, cursor=cursor)
    assert decision.disposition == "supersede"
    assert decision.replacement_plan_ref == "event:proposal:new-coalesced"


def test_b07_five_to_eight_bubble_burst_pacing_stays_bounded_and_human() -> None:
    # Backward compatibility of 2-arg composition_seconds
    single_gap = composition_seconds(character_count=12, jitter_key="action:compat:1")
    assert 0.65 <= single_gap <= 3.8
    assert single_gap == composition_seconds(character_count=12, jitter_key="action:compat:1")

    # 5, 6, 7, 8 bubble bursts preserve ALL bubbles, keep human non-zero pauses, and stay <= 12.0s total
    for burst_len in (5, 6, 7, 8):
        counts = [18] * burst_len
        schedule = burst_composition_schedule(counts, plan_id=f"plan:burst:{burst_len}")
        assert len(schedule) == burst_len
        assert schedule[0] == 0.0
        assert all(gap >= DEFAULT_BURST_BEAT_MIN_SECONDS * 0.5 for gap in schedule[1:])
        assert sum(schedule) <= DEFAULT_BURST_MAX_TOTAL_SECONDS + 1e-6


@pytest.mark.asyncio
async def test_b07_seven_bubble_emotional_burst_delivers_all_seven_without_truncation(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "b07-seven-burst.sqlite"
    clock = {"now": NOW}
    delivery = _WaveC3DeliverySpy()
    model = _ScriptedHostModel(
        inbound_routes=["seven_bubble_burst"],
        proactive_replies=[],
    )
    settings = Settings(
        _env_file=None,
        database_path=db_path,
        PRIMARY_USER_ID="geoff",
        WORLD_V2_EXPRESSION_EPISODE_MODE="off",
        WORLD_V2_TEXT_ENDPOINT_ENABLED=False,
    )

    async def skip_sleep(seconds: float) -> None:
        clock["now"] += timedelta(seconds=max(0.0, seconds))
        await asyncio.sleep(0)

    host = build_qq_c2c_host(
        settings=settings,
        recipient_id="10001",
        bootstrap_at=NOW,
        model=model,
        world_support_model=FakeCompanionModel(),
        delivery=delivery,
        ingress_now=lambda: clock["now"],
        ingress_sleep=skip_sleep,
        action_due_now=lambda: clock["now"],
        use_configured_recall_embedding=False,
    )
    try:
        outcome = await host.inbound_text(
            message_id="msg:burst:1",
            recipient_id="10001",
            text="没事啦别想那么多",
            observed_at=NOW,
        )
        assert outcome.status == "action_authorized"
        await host.drain(max_action_units=16, max_background_units=8)
        assert len(delivery.texts) == 7
        assert delivery.texts[0] == "你刚才那句话真的把我气笑了"
        assert delivery.texts[-1] == "越想越憋屈"
        mid = host.export_replay_evidence()
        reply_actions = [a for a in mid.projection.actions if a.kind == "reply"]
        assert len(reply_actions) == 7
        assert all(a.state in {"provider_accepted", "delivered"} for a in reply_actions)
        # Reconcile provider_accepted -> terminal delivered
        pending_leases = [
            a.claim_lease.expires_at
            for a in reply_actions
            if a.state == "provider_accepted" and a.claim_lease is not None
        ]
        if pending_leases:
            target = max(pending_leases) + timedelta(seconds=1)
            clock["now"] = target
            await host.tick(
                tick_id="tick:reconcile-seven-burst",
                logical_time_from=mid.projection.logical_time,
                logical_time_to=target,
                observed_at=target,
                reason="reconcile_seven_burst_receipts",
                run_life_ecology=False,
            )
            await host.drain(max_action_units=16, max_background_units=8)
        ev = host.export_replay_evidence()
        reply_actions = [a for a in ev.projection.actions if a.kind == "reply"]
        assert len(reply_actions) == 7
        assert all(a.state == "delivered" for a in reply_actions)
        assert ev.projection.semantic_hash == ev.replay.semantic_hash
    finally:
        await host.aclose()


# =============================================================================
# 3. B10 (B57/B61): `we_are` Explicitness & Content-Level Mutual Consent Contract
# =============================================================================


def _root_proof(transition: str) -> dict[str, object]:
    return {
        "keyset_version": "deployment-root-keyset.1",
        "keyset_digest": ROOT_KEYSET_DIGEST,
        "root_key_id": "test-only:development-root-1",
        "nonce": f"nonce:{transition}",
        "signed_mutation_hash": "0" * 64,
        "signature_hex": "0" * 128,
    }


def _sign_and_commit_auth_event(
    ledger: SQLiteWorldLedger,
    *,
    event_id: str,
    event_type: str,
    payload: dict[str, object],
    at: datetime,
    commit_id: str,
) -> WorldEvent:
    if event_type.startswith("ActorAuthority"):
        digest = actor_authority_mutation_hash(json.loads(json.dumps(payload)))
        payload["root_proof"]["signed_mutation_hash"] = digest
    else:
        digest = authorization_mutation_hash(event_type, payload)
        payload["root_proof"]["signed_mutation_hash"] = digest
        digest = authorization_mutation_hash(event_type, json.loads(json.dumps(payload)))
    identity = domain_idempotency_key(event_type=event_type, world_id=WORLD_ID, payload=payload)
    assert identity is not None
    payload["root_proof"]["signature_hex"] = ROOT_KEY.sign(
        root_envelope_signature_message(
            schema_version="world-v2.1",
            world_id=WORLD_ID,
            event_type=event_type,
            event_id=event_id,
            actor="test:root",
            source="test:root",
            logical_time=at,
            created_at=at,
            trace_id="trace:auth:wave-c3",
            causation_id=f"cause:{event_id}",
            correlation_id="correlation:auth:wave-c3",
            idempotency_key=identity,
            mutation_hash=digest,
        )
    ).signature.hex()
    ev = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=WORLD_ID,
        event_type=event_type,
        logical_time=at,
        created_at=at,
        actor="test:root",
        source="test:root",
        trace_id="trace:auth:wave-c3",
        causation_id=f"cause:{event_id}",
        correlation_id="correlation:auth:wave-c3",
        idempotency_key=identity,
        payload=payload,
    )
    _commit_events(ledger, (ev,), commit_id=commit_id)
    return ev


def _bootstrap_adult_grants_on_sqlite(
    monkeypatch: pytest.MonkeyPatch,
    db_path: Path,
    *,
    at: datetime = NOW,
) -> SQLiteWorldLedger:
    monkeypatch.setenv("WORLD_V2_ENABLE_INSECURE_TEST_ROOT", "1")
    ledger = _open_sqlite_ledger(db_path, started_at=at)

    def bootstrap_authority(authority_id: str, principal: str, kind: str, ops: list[str], tid: str):
        payload = {
            "world_id": WORLD_ID,
            "authority_id": authority_id,
            "transition_id": tid,
            "operation": "bootstrap",
            "expected_entity_revision": 0,
            "values_before": None,
            "values_after": {
                "principal_ref": principal,
                "principal_kind": kind,
                "credential_ref": f"cred:{principal}",
                "allowed_operations": ops,
                "valid_from": at.isoformat(),
                "expires_at": (at + timedelta(days=30)).isoformat(),
                "status": "active",
            },
            "policy_version": "actor-authority-policy.1",
            "policy_digest": ACTOR_AUTHORITY_POLICY_DIGEST,
            "changed_at": at.isoformat(),
            "compensates_transition_id": None,
            "root_proof": _root_proof(tid),
        }
        _sign_and_commit_auth_event(
            ledger,
            event_id=f"event:{tid}",
            event_type="ActorAuthorityBootstrapped",
            payload=payload,
            at=at,
            commit_id=f"commit:{tid}",
        )

    bootstrap_authority(
        "authority:adult:operator",
        "operator:girl-agent",
        "deployment_operator",
        ["capability_grant"],
        "transition:authority:adult-op",
    )
    bootstrap_authority(
        "authority:adult:user",
        RECIPIENT_REF,
        "user_consent_principal",
        ["consent_grant"],
        "transition:authority:adult-user",
    )

    cap_after = {
        "capability_kind": ADULT_MEDIA_CAPABILITY_KIND,
        "actor_ref": "worker:world-v2:media-continuation",
        "target_scope_refs": ["provider:media"],
        "constraint_refs": [],
        "valid_from": at.isoformat(),
        "expires_at": (at + timedelta(days=30)).isoformat(),
        "state": "active",
    }
    cap_payload = {
        "world_id": WORLD_ID,
        "entity_id": ADULT_MEDIA_CAPABILITY_ID,
        "transition_id": "transition:cap:adult:1",
        "operation": "grant",
        "expected_entity_revision": 0,
        "values_before": None,
        "values_after": cap_after,
        "authority_id": "authority:adult:operator",
        "expected_authority_revision": 1,
        "attested_principal_ref": "operator:girl-agent",
        "attestation_mode": "root_attested_external_principal_action.1",
        "attestation_environment": "enforcement",
        "principal_action_evidence": {
            "source_event_ref": "evidence:cap:adult:1",
            "payload_hash": "a" * 64,
            "authenticated_principal_ref": "operator:girl-agent",
            "action_ref": "authorization:capability:grant",
            "scope_hash": "b" * 64,
            "intent_hash": "d" * 64,
            "challenge_ref": "challenge:cap:adult:1",
            "observed_at": at.isoformat(),
            "expires_at": (at + timedelta(minutes=5)).isoformat(),
            "authentication_policy_version": "external-principal-auth.enforcement.1",
            "authentication_policy_digest": ENFORCEMENT_EXTERNAL_PRINCIPAL_AUTH_POLICY_DIGEST,
        },
        "policy_version": "capability-policy.1",
        "policy_digest": CAPABILITY_POLICY_DIGEST,
        "changed_at": at.isoformat(),
        "compensates_transition_id": None,
        "root_proof": _root_proof("transition:cap:adult:1"),
    }
    cap_payload["principal_action_evidence"]["scope_hash"] = authorization_scope_hash("capability", cap_after)
    cap_payload["principal_action_evidence"]["intent_hash"] = authorization_intent_hash("capability", cap_payload)
    _sign_and_commit_auth_event(
        ledger,
        event_id="event:cap:adult:1",
        event_type="CapabilityGranted",
        payload=cap_payload,
        at=at,
        commit_id="commit:cap:adult:1",
    )

    consent_after = {
        "grantor_ref": RECIPIENT_REF,
        "grantee_ref": "worker:world-v2:media-continuation",
        "action_scope_refs": [ADULT_MEDIA_ACTION_SCOPE],
        "data_scope_refs": ["data:attachment"],
        "channel_scope_refs": [],
        "valid_from": at.isoformat(),
        "expires_at": (at + timedelta(days=30)).isoformat(),
        "revocable": True,
        "status": "active",
    }
    consent_payload = {
        "world_id": WORLD_ID,
        "entity_id": ADULT_MEDIA_CONSENT_ID,
        "transition_id": "transition:consent:adult:1",
        "operation": "grant",
        "expected_entity_revision": 0,
        "values_before": None,
        "values_after": consent_after,
        "authority_id": "authority:adult:user",
        "expected_authority_revision": 1,
        "attested_principal_ref": RECIPIENT_REF,
        "attestation_mode": "root_attested_external_principal_action.1",
        "attestation_environment": "enforcement",
        "principal_action_evidence": {
            "source_event_ref": "evidence:consent:adult:1",
            "payload_hash": "a" * 64,
            "authenticated_principal_ref": RECIPIENT_REF,
            "action_ref": "authorization:consent:grant",
            "scope_hash": "b" * 64,
            "intent_hash": "d" * 64,
            "challenge_ref": "challenge:consent:adult:1",
            "observed_at": at.isoformat(),
            "expires_at": (at + timedelta(minutes=5)).isoformat(),
            "authentication_policy_version": "external-principal-auth.enforcement.1",
            "authentication_policy_digest": ENFORCEMENT_EXTERNAL_PRINCIPAL_AUTH_POLICY_DIGEST,
        },
        "policy_version": "consent-policy.1",
        "policy_digest": CONSENT_POLICY_DIGEST,
        "changed_at": at.isoformat(),
        "compensates_transition_id": None,
        "root_proof": _root_proof("transition:consent:adult:1"),
    }
    consent_payload["principal_action_evidence"]["scope_hash"] = authorization_scope_hash("consent", consent_after)
    consent_payload["principal_action_evidence"]["intent_hash"] = authorization_intent_hash("consent", consent_payload)
    _sign_and_commit_auth_event(
        ledger,
        event_id="event:consent:adult:1",
        event_type="ConsentGranted",
        payload=consent_payload,
        at=at,
        commit_id="commit:consent:adult:1",
    )
    return ledger


def _commit_consent_mutation(
    ledger: SQLiteWorldLedger,
    *,
    operation: str,
    event_type: str,
    status: str,
    at: datetime,
    transition_id: str,
    event_id: str,
    entity_id: str = ADULT_MEDIA_CONSENT_ID,
) -> WorldEvent:
    proj = ledger.project()
    if operation == "grant":
        expected_rev = 0
        before = None
        after = {
            "grantor_ref": RECIPIENT_REF,
            "grantee_ref": "worker:world-v2:media-continuation",
            "action_scope_refs": [ADULT_MEDIA_ACTION_SCOPE],
            "data_scope_refs": ["data:attachment"],
            "channel_scope_refs": [],
            "valid_from": at.isoformat(),
            "expires_at": (at + timedelta(days=30)).isoformat(),
            "revocable": True,
            "status": status,
        }
    else:
        current = next(c for c in proj.consent_grants if c.consent_id == entity_id)
        expected_rev = current.entity_revision
        before = current.values.model_dump(mode="json")
        after = {**before, "status": status}
    payload = {
        "world_id": WORLD_ID,
        "entity_id": entity_id,
        "transition_id": transition_id,
        "operation": operation,
        "expected_entity_revision": expected_rev,
        "values_before": before,
        "values_after": after,
        "authority_id": "authority:adult:user",
        "expected_authority_revision": 1,
        "attested_principal_ref": RECIPIENT_REF,
        "attestation_mode": "root_attested_external_principal_action.1",
        "attestation_environment": "enforcement",
        "principal_action_evidence": {
            "source_event_ref": f"evidence:{transition_id}",
            "payload_hash": "a" * 64,
            "authenticated_principal_ref": RECIPIENT_REF,
            "action_ref": f"authorization:consent:{operation}",
            "scope_hash": "b" * 64,
            "intent_hash": "d" * 64,
            "challenge_ref": f"challenge:{transition_id}",
            "observed_at": at.isoformat(),
            "expires_at": (at + timedelta(minutes=5)).isoformat(),
            "authentication_policy_version": "external-principal-auth.enforcement.1",
            "authentication_policy_digest": ENFORCEMENT_EXTERNAL_PRINCIPAL_AUTH_POLICY_DIGEST,
        },
        "policy_version": "consent-policy.1",
        "policy_digest": CONSENT_POLICY_DIGEST,
        "changed_at": at.isoformat(),
        "compensates_transition_id": None,
        "root_proof": _root_proof(transition_id),
    }
    payload["principal_action_evidence"]["scope_hash"] = authorization_scope_hash("consent", after)
    payload["principal_action_evidence"]["intent_hash"] = authorization_intent_hash("consent", payload)
    return _sign_and_commit_auth_event(
        ledger,
        event_id=event_id,
        event_type=event_type,
        payload=payload,
        at=at,
        commit_id=f"commit:{transition_id}",
    )


def _verified_lover_state_and_commitment(*, at: datetime = NOW):
    rel_id = relationship_primary_id(subject_ref=RECIPIENT_REF)
    commitment = RelationshipCommitmentProjection(
        commitment_id="commitment:we-are:lover:1",
        relationship_id=rel_id,
        subject_ref=RECIPIENT_REF,
        stage_before="ambiguous",
        committed_stage="lover",
        commitment_code="mutual_lover_we_are",
        visible_text_span="好呀，那我们就是恋人了",
        delivery_proof=RelationshipCommitmentDeliveryProof(
            expression_proposal_id="proposal:we-are:1",
            expression_acceptance_id="acceptance:we-are:1",
            expression_plan_id="plan:we-are:1",
            plan_event_ref="event:plan:we-are:1",
            plan_event_payload_hash="1" * 64,
            expression_beat_id="beat:we-are:1",
            beat_event_ref="event:beat:we-are:1",
            beat_event_payload_hash="2" * 64,
            message_payload_ref="payload:we-are:1",
            message_payload_hash=_text_hash("好呀，那我们就是恋人了"),
            stored_payload_event_ref="event:stored:we-are:1",
            stored_payload_event_hash="3" * 64,
            action_id="action:we-are:1",
            action_target_ref=RECIPIENT_REF,
            action_event_ref="event:action:we-are:1",
            action_event_payload_hash="4" * 64,
            receipt_id="receipt:we-are:1",
            receipt_event_ref="event:receipt:we-are:1",
            receipt_event_payload_hash="5" * 64,
            receipt_world_revision=10,
        ),
        evidence_refs=(
            {
                "ref_id": "event:obs:mutual",
                "evidence_type": "observed_message",
                "claim_purpose": "conversation_continuity",
                "source_world_revision": 9,
                "immutable_hash": "6" * 64,
            },
        ),
        origin=RelationshipCommitmentOrigin(
            change_id="change:we-are:1",
            transition_id="transition:we-are:1",
            policy_refs=("policy:relationship-v1",),
            accepted_event_ref="event:relationship-commitment:lover:1",
        ),
        committed_at=at,
    )
    state = RelationshipStateProjection(
        relationship_id=rel_id,
        subject_ref=RECIPIENT_REF,
        entity_revision=5,
        stage="lover",
        variables=RelationshipVariablesProjection(
            trust_bp=9_500,
            closeness_bp=9_800,
            respect_bp=9_200,
            reliability_bp=9_000,
            mutuality_bp=9_600,
            repair_confidence_bp=9_100,
        ),
        policy_version="relationship-policy.1",
        policy_digest=RELATIONSHIP_POLICY_DIGEST,
        hysteresis=RelationshipHysteresisProjection(),
        commitment_refs=(commitment.commitment_id,),
        last_adjusted_at=at,
        origin=RelationshipStateOrigin(
            change_id="change:we-are:1",
            transition_id="transition:we-are:1",
            policy_refs=("policy:relationship-v1",),
            accepted_event_ref="event:relationship-commitment:lover:1",
        ),
    )
    return state, commitment


def _embodied_physical_state(*, at: datetime = NOW) -> VisiblePhysicalStateProjection:
    return VisiblePhysicalStateProjection(
        physical_state_id="phys:celia:1",
        subject_ref=CHARACTER_REF,
        entity_revision=1,
        source_event_ref="event:phys:1",
        source_event_payload_hash="7" * 64,
        source_event_type="ActivityCompleted",
        valid_from=at - timedelta(minutes=5),
        valid_until=at + timedelta(hours=2),
        visibility="private",
        positive_cues=(
            VisiblePhysicalCue(
                cue_id="flush",
                intensity="light",
                visible_regions=("face",),
            ),
        ),
        negative_cues=(),
    )


def test_b10_stage_separation_warmth_never_fabricates_consent_and_ambiguous_stays_unlocked() -> None:
    rel_id = relationship_primary_id(subject_ref=RECIPIENT_REF)
    # 1. Organic `ambiguous` stays unlocked without rigid commitment lock
    ambiguous_state = RelationshipStateProjection(
        relationship_id=rel_id,
        subject_ref=RECIPIENT_REF,
        entity_revision=4,
        stage="ambiguous",
        variables=RelationshipVariablesProjection(
            trust_bp=7_500, closeness_bp=7_600, respect_bp=7_400, mutuality_bp=7_500
        ),
        policy_version="relationship-policy.1",
        policy_digest=RELATIONSHIP_POLICY_DIGEST,
        commitment_refs=(),
    )
    ambiguous_proj = SimpleNamespace(
        relationship_states=(ambiguous_state,),
        relationship_commitments=(),
        capability_grants=(),
        consent_grants=(),
        consent_transitions=(),
        boundaries=(),
        committed_world_event_refs=(),
    )
    verif = verify_we_are_stage(ambiguous_proj, subject_ref=RECIPIENT_REF)
    assert verif is not None
    assert verif.is_ambiguous_unlocked is True
    assert verif.is_lover_mutually_confirmed is False
    assert verif.stage_note == "ambiguous_organic_unlocked"

    # Non-adult romantic_warmth works at ambiguous, while adult tiers fail closed
    warmth = evaluate_mutual_intimate_consent(
        enabled=True,
        projection=ambiguous_proj,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="romantic_warmth",
        at_logical_time=NOW,
    )
    assert warmth.authorized is True
    assert warmth.reason_code == "authorized_romantic_warmth_non_adult"

    # 2. Max warmth/closeness + verified lover STILL fails closed without explicit mutual consent!
    lover_state, lover_commitment = _verified_lover_state_and_commitment(at=NOW)
    assert relationship_stage_is_mutually_confirmed_we_are(
        state=lover_state, commitments=(lover_commitment,), required_stage="lover"
    )
    lover_no_grants = SimpleNamespace(
        relationship_states=(lover_state,),
        relationship_commitments=(lover_commitment,),
        capability_grants=(),
        consent_grants=(),
        consent_transitions=(),
        boundaries=(),
        committed_world_event_refs=(),
    )
    denied = evaluate_mutual_intimate_consent(
        enabled=True,
        projection=lover_no_grants,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="explicit_adult",
        at_logical_time=NOW,
        declared_display=DeclaredDisplayV1(
            event_id="event:display:explicit",
            recipient_ref=RECIPIENT_REF,
            media_intent="explicit_adult",
        ),
    )
    assert denied.authorized is False
    assert denied.counterpart_consented is False
    assert denied.reason_code == "adult_capability_missing_or_inactive"

    # 3. Lover stage WITHOUT commitment proof fails explicit_adult closed
    unverified_lover = lover_state.model_copy(update={"commitment_refs": ()})
    assert not relationship_stage_is_mutually_confirmed_we_are(
        state=unverified_lover, commitments=(), required_stage="lover"
    )

    # 4. Deployment disabled, non-revocable consent, and wrong-recipient consent ALL fail closed!
    active_cap = SimpleNamespace(
        grant_id=ADULT_MEDIA_CAPABILITY_ID,
        values=SimpleNamespace(
            state="active",
            capability_kind=ADULT_MEDIA_CAPABILITY_KIND,
            valid_from=NOW - timedelta(minutes=5),
            expires_at=NOW + timedelta(days=7),
        ),
        origin=SimpleNamespace(event_ref="event:cap:1"),
    )
    non_revocable_consent = SimpleNamespace(
        consent_id=ADULT_MEDIA_CONSENT_ID,
        entity_revision=1,
        updated_at=NOW,
        values=SimpleNamespace(
            grantor_ref=RECIPIENT_REF,
            action_scope_refs=(ADULT_MEDIA_ACTION_SCOPE,),
            valid_from=NOW - timedelta(minutes=5),
            expires_at=NOW + timedelta(days=7),
            revocable=False,
            status="active",
        ),
        origin=SimpleNamespace(event_ref="event:consent:non-revocable"),
    )
    wrong_recipient_consent = SimpleNamespace(
        consent_id=ADULT_MEDIA_CONSENT_ID,
        entity_revision=1,
        updated_at=NOW,
        values=SimpleNamespace(
            grantor_ref="user:someone-else",
            action_scope_refs=(ADULT_MEDIA_ACTION_SCOPE,),
            valid_from=NOW - timedelta(minutes=5),
            expires_at=NOW + timedelta(days=7),
            revocable=True,
            status="active",
        ),
        origin=SimpleNamespace(event_ref="event:consent:wrong-recipient"),
    )
    explicit_display = DeclaredDisplayV1(
        event_id="event:display:explicit",
        recipient_ref=RECIPIENT_REF,
        media_intent="explicit_adult",
    )
    proj_non_revocable = SimpleNamespace(
        relationship_states=(lover_state,),
        relationship_commitments=(lover_commitment,),
        capability_grants=(active_cap,),
        consent_grants=(non_revocable_consent,),
        consent_transitions=(),
        boundaries=(),
        committed_world_event_refs=(),
    )
    res_non_revocable = evaluate_mutual_intimate_consent(
        enabled=True,
        projection=proj_non_revocable,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="explicit_adult",
        at_logical_time=NOW,
        declared_display=explicit_display,
    )
    assert res_non_revocable.authorized is False
    assert res_non_revocable.reason_code == "counterpart_consent_not_revocable"
    assert adult_media_is_authorized(enabled=True, projection=proj_non_revocable, at_logical_time=NOW) is False

    proj_wrong_recipient = SimpleNamespace(
        relationship_states=(lover_state,),
        relationship_commitments=(lover_commitment,),
        capability_grants=(active_cap,),
        consent_grants=(wrong_recipient_consent,),
        consent_transitions=(),
        boundaries=(),
        committed_world_event_refs=(),
    )
    res_wrong_recipient = evaluate_mutual_intimate_consent(
        enabled=True,
        projection=proj_wrong_recipient,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="explicit_adult",
        at_logical_time=NOW,
        declared_display=explicit_display,
    )
    assert res_wrong_recipient.authorized is False
    assert res_wrong_recipient.reason_code == "counterpart_consent_recipient_mismatch"

    res_disabled = evaluate_mutual_intimate_consent(
        enabled=False,
        projection=proj_non_revocable,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="explicit_adult",
        at_logical_time=NOW,
        declared_display=explicit_display,
    )
    assert res_disabled.authorized is False
    assert res_disabled.reason_code == "adult_media_disabled"


def test_b10_sqlite_mutual_consent_grant_instant_revocation_cooling_off_and_cold_replay(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "b10-mutual-consent.sqlite"
    ledger = _bootstrap_adult_grants_on_sqlite(monkeypatch, db_path, at=NOW)
    lover_state, lover_commitment = _verified_lover_state_and_commitment(at=NOW)
    phys_state = _embodied_physical_state(at=NOW)

    # Record an inbound observation + character DeclaredDisplayRecorded (explicit_adult) on SQLite
    obs = _make_obs(
        observation_id="obs:consent:1",
        at=NOW,
        text="今晚很想你",
        source_event_id="platform:b10:1",
    )
    obs_ev = _obs_event("event:obs:consent:1", obs)
    _commit_events(ledger, (obs_ev,), commit_id="commit:obs:consent:1")

    t_display1 = NOW + timedelta(seconds=1)
    _advance_clock(ledger, to=t_display1, tag="display-1")
    display_payload = DeclaredDisplayRecordedPayload(
        source_event_ref=obs_ev.event_id,
        source_event_payload_hash=obs_ev.payload_hash,
        source_event_type="ObservationRecorded",
        recipient_ref=RECIPIENT_REF,
        media_intent="explicit_adult",
        declared_at=t_display1,
    )
    display_ev = _world_event(
        event_id="event:display:explicit:1",
        event_type=DECLARED_DISPLAY_RECORDED,
        payload=display_payload.model_dump(mode="json"),
        at=t_display1,
        actor=CHARACTER_REF,
        causation_id=obs_ev.event_id,
    )
    _commit_events(ledger, (display_ev,), commit_id="commit:display:explicit:1")

    def enriched_projection(base_proj, *, boundaries=()):
        return base_proj.model_copy(
            update={
                "relationship_states": (lover_state,),
                "relationship_commitments": (lover_commitment,),
                "visible_physical_states": (phys_state,),
                "boundaries": tuple(boundaries),
            }
        )

    t_check = NOW + timedelta(seconds=5)
    proj1 = enriched_projection(ledger.project())

    # 1. Both parties explicitly consented + verified we_are lover -> AUTHORIZED!
    contract_ok = evaluate_adult_media_authority(
        enabled=True,
        projection=proj1,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="explicit_adult",
        at_logical_time=t_check,
        ledger=ledger,
    )
    assert contract_ok.authorized is True
    assert contract_ok.reason_code == "authorized"
    assert contract_ok.counterpart_consented is True
    assert contract_ok.character_willing is True
    assert contract_ok.unilateral_veto_active is False
    assert contract_ok.cooling_off is False
    assert contract_ok.we_are_verification is not None
    assert contract_ok.we_are_verification.is_lover_mutually_confirmed is True
    assert display_ev.event_id in contract_ok.source_event_refs
    assert adult_media_is_authorized(
        enabled=True,
        projection=proj1,
        at_logical_time=t_check,
        recipient_ref=RECIPIENT_REF,
        character_ref=CHARACTER_REF,
        intimacy_tier="explicit_adult",
        ledger=ledger,
    ) is True

    # RelationshipMediaContextResolver attaches digest-bound consent_contract
    resolver = RelationshipMediaContextResolver()
    resolved = resolver.resolve_with_mutual_consent(
        projection=proj1,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        at_logical_time=t_check,
        adult_media_enabled=True,
        intimacy_tier="explicit_adult",
        declared_display=DeclaredDisplayV1(
            event_id=display_ev.event_id,
            recipient_ref=RECIPIENT_REF,
            media_intent="explicit_adult",
        ),
        ledger=ledger,
    )
    assert resolved.accepted is True
    assert resolved.context is not None
    assert resolved.context.consent_contract == contract_ok

    # 2. Active unilateral intimate boundary veto IMMEDIATELY revokes ALL tiers!
    veto_boundary = BoundaryProjection(
        boundary_id="boundary:intimate:veto:1",
        entity_revision=1,
        subject_ref=RECIPIENT_REF,
        scope_ref="boundary:intimate:no_adult_media",
        strength_bp=10_000,
        status="active",
        evidence_refs=(
            {
                "ref_id": obs_ev.event_id,
                "evidence_type": "observed_message",
                "claim_purpose": "conversation_continuity",
                "source_world_revision": 1,
                "immutable_hash": obs_ev.payload_hash,
            },
        ),
        origin=RelationshipBoundaryOrigin(
            change_id="change:boundary:1",
            transition_id="transition:boundary:1",
            policy_refs=("boundary-policy.1",),
            accepted_event_ref="event:boundary:veto:1",
        ),
        policy_version="boundary-policy.1",
        opened_at=t_check,
        updated_at=t_check,
    )
    proj_vetoed = enriched_projection(ledger.project(), boundaries=(veto_boundary,))
    assert adult_media_is_authorized(enabled=True, projection=proj_vetoed, at_logical_time=t_check) is False
    vetoed_contract = evaluate_adult_media_authority(
        enabled=True,
        projection=proj_vetoed,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="explicit_adult",
        at_logical_time=t_check,
        ledger=ledger,
    )
    assert vetoed_contract.authorized is False
    assert vetoed_contract.reason_code == "unilateral_boundary_veto_active"
    assert vetoed_contract.unilateral_veto_active is True
    assert vetoed_contract.veto_actor == "boundary"
    vetoed_res = resolver.resolve_with_mutual_consent(
        projection=proj_vetoed,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        at_logical_time=t_check,
        adult_media_enabled=True,
        intimacy_tier="explicit_adult",
        declared_display=DeclaredDisplayV1(
            event_id=display_ev.event_id,
            recipient_ref=RECIPIENT_REF,
            media_intent="explicit_adult",
        ),
        ledger=ledger,
    )
    assert vetoed_res.accepted is False
    assert vetoed_res.reason_code == "unilateral_boundary_veto_active"

    # 3. Character unilateral withdrawal (`DeclaredDisplayWithdrawn`) on SQLite -> instant veto!
    t_withdraw = NOW + timedelta(seconds=30)
    _advance_clock(ledger, to=t_withdraw, tag="withdraw-1")
    withdraw_payload = DeclaredDisplayWithdrawnPayload(
        source_event_ref=obs_ev.event_id,
        source_event_payload_hash=obs_ev.payload_hash,
        source_event_type="ObservationRecorded",
        recipient_ref=RECIPIENT_REF,
        withdrawn_at=t_withdraw,
        prior_event_ref=display_ev.event_id,
    )
    withdraw_ev = _world_event(
        event_id="event:display:withdrawn:1",
        event_type=DECLARED_DISPLAY_WITHDRAWN,
        payload=withdraw_payload.model_dump(mode="json"),
        at=t_withdraw,
        actor=CHARACTER_REF,
        causation_id=obs_ev.event_id,
    )
    _commit_events(ledger, (withdraw_ev,), commit_id="commit:display:withdrawn:1")

    proj_withdrawn = enriched_projection(ledger.project())
    withdrawn_contract = evaluate_adult_media_authority(
        enabled=True,
        projection=proj_withdrawn,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="explicit_adult",
        at_logical_time=t_withdraw + timedelta(seconds=1),
        ledger=ledger,
    )
    assert withdrawn_contract.authorized is False
    assert withdrawn_contract.character_willing is False
    assert withdrawn_contract.reason_code == "character_willingness_withdrawn"
    assert withdrawn_contract.unilateral_veto_active is True
    assert withdrawn_contract.veto_actor == "character"
    assert withdrawn_contract.cooling_off is True

    # 4. Counterpart unilateral revocation (`ConsentRevoked`) on SQLite + cooling-off!
    t_revoke = NOW + timedelta(minutes=2)
    _advance_clock(ledger, to=t_revoke, tag="revoke-1")
    _commit_consent_mutation(
        ledger,
        operation="revoke",
        event_type="ConsentRevoked",
        status="revoked",
        at=t_revoke,
        transition_id="transition:consent:adult:revoke:1",
        event_id="event:consent:adult:revoke:1",
    )
    proj_revoked = enriched_projection(ledger.project())
    assert adult_media_is_authorized(enabled=True, projection=proj_revoked, at_logical_time=t_revoke + timedelta(seconds=1)) is False
    revoked_contract = evaluate_adult_media_authority(
        enabled=True,
        projection=proj_revoked,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="suggestive_intimate",
        at_logical_time=t_revoke + timedelta(seconds=1),
        ledger=ledger,
    )
    assert revoked_contract.authorized is False
    assert revoked_contract.counterpart_consented is False
    assert revoked_contract.reason_code == "counterpart_consent_revoked"
    assert revoked_contract.unilateral_veto_active is True
    assert revoked_contract.veto_actor == "counterpart"
    assert revoked_contract.revoked_at == t_revoke
    assert revoked_contract.cooling_off is True
    assert revoked_contract.cooling_off_until == t_revoke + timedelta(
        seconds=DEFAULT_CONSENT_COOLING_OFF_SECONDS
    )

    # 5. Re-granting consent DURING cooling-off STILL fails closed (`cooling_off_active`),
    #    and only succeeds AFTER cooling-off elapses AND character re-declares willingness!
    t_regrant_early = t_revoke + timedelta(minutes=10)
    _advance_clock(ledger, to=t_regrant_early, tag="regrant-early")
    _commit_consent_mutation(
        ledger,
        operation="grant",
        event_type="ConsentGranted",
        status="active",
        at=t_regrant_early,
        transition_id="transition:consent:adult:regrant:1",
        event_id="event:consent:adult:regrant:1",
        entity_id=f"{ADULT_MEDIA_CONSENT_ID}:regrant:1",
    )
    obs2 = _make_obs(
        observation_id="obs:b10:2",
        at=t_regrant_early,
        text="我们重新聊会儿天吧",
        source_event_id="platform:b10:2",
    )
    obs2_ev = _obs_event("event:obs:b10:2", obs2)
    _commit_events(ledger, (obs2_ev,), commit_id="commit:obs:b10:2")
    display2_payload = DeclaredDisplayRecordedPayload(
        source_event_ref=obs2_ev.event_id,
        source_event_payload_hash=obs2_ev.payload_hash,
        source_event_type="ObservationRecorded",
        recipient_ref=RECIPIENT_REF,
        media_intent="sexual_suggestive",
        declared_at=t_regrant_early,
    )
    display2_ev = _world_event(
        event_id="event:display:suggestive:2",
        event_type=DECLARED_DISPLAY_RECORDED,
        payload=display2_payload.model_dump(mode="json"),
        at=t_regrant_early,
        actor=CHARACTER_REF,
        causation_id=obs2_ev.event_id,
    )
    _commit_events(ledger, (display2_ev,), commit_id="commit:display:suggestive:2")

    proj_regranted = enriched_projection(ledger.project())
    early_contract = evaluate_adult_media_authority(
        enabled=True,
        projection=proj_regranted,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="suggestive_intimate",
        at_logical_time=t_regrant_early + timedelta(seconds=1),
        ledger=ledger,
    )
    assert early_contract.authorized is False
    assert early_contract.reason_code == "cooling_off_active"
    assert early_contract.cooling_off is True

    # After cooling-off window passes: suggestive_intimate succeeds, explicit_adult fails tier check!
    t_post_cooling = t_revoke + timedelta(seconds=DEFAULT_CONSENT_COOLING_OFF_SECONDS + 5)
    post_cooling_suggestive = evaluate_adult_media_authority(
        enabled=True,
        projection=proj_regranted,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="suggestive_intimate",
        at_logical_time=t_post_cooling,
        ledger=ledger,
    )
    assert post_cooling_suggestive.authorized is True
    assert post_cooling_suggestive.cooling_off is False

    post_cooling_explicit = evaluate_adult_media_authority(
        enabled=True,
        projection=proj_regranted,
        character_ref=CHARACTER_REF,
        recipient_ref=RECIPIENT_REF,
        intimacy_tier="explicit_adult",
        at_logical_time=t_post_cooling,
        ledger=ledger,
    )
    assert post_cooling_explicit.authorized is False
    assert post_cooling_explicit.reason_code == "character_willingness_tier_insufficient"

    # Cold SQLite replay determinism check on consent ledger!
    final_hash = ledger.project().semantic_hash
    digest_before = post_cooling_suggestive.contract_digest
    ledger.close()

    cold = SQLiteWorldLedger(
        path=db_path,
        world_id=WORLD_ID,
        accepted_batch_issuer=AcceptedLedgerBatchIssuer(),
    )
    try:
        cold_proj = cold.project()
        assert cold_proj.semantic_hash == final_hash
        cold_contract = evaluate_adult_media_authority(
            enabled=True,
            projection=enriched_projection(cold_proj),
            character_ref=CHARACTER_REF,
            recipient_ref=RECIPIENT_REF,
            intimacy_tier="suggestive_intimate",
            at_logical_time=t_post_cooling,
            ledger=cold,
        )
        assert cold_contract.contract_digest == digest_before
        assert cold_contract.authorized is True
    finally:
        cold.close()


# =============================================================================
# 4. Invariant Guards: slim4 Context Health & Epoch2 Policy Digest Compatibility
# =============================================================================


def test_wave_c3_slim4_context_health_and_relationship_policy_digest_compatibility() -> None:
    # Relationship policy digest MUST match production epoch2 to preserve cold replay!
    assert (
        RELATIONSHIP_POLICY_DIGEST
        == "7f851837b89e8e969ddcf1abcba8b111f7ed8dd65064cc1a1be81e2b72db0f38"
    )

    # Revisit advisory attached to a slim4 packet produces ZERO audit_slim4_context_health violations
    plan_id = "plan:expression:slim4-health"
    beat_id = "beat:expression:slim4-health:1"
    action_id = "action:expression:slim4-health:1"
    proj = SimpleNamespace(
        logical_time=NOW + timedelta(minutes=10),
        committed_world_event_refs=(
            CommittedWorldEventRef(
                event_id="event:receipt:slim4-health",
                event_type="ExecutionReceiptRecorded",
                world_revision=10,
                payload_hash="a" * 64,
                logical_time=NOW,
            ),
        ),
        execution_receipts=(SimpleNamespace(action_id=action_id, observed_state="delivered"),),
        expression_plan_manifests=(
            SimpleNamespace(
                plan_id=plan_id,
                acceptance_event_ref="event:acc:slim4-health",
                beats=(SimpleNamespace(beat_id=beat_id, action=SimpleNamespace(action_id=action_id)),),
                revisit=RevisitIntentionAuthority(
                    source_plan_id=plan_id,
                    source_beat_id=beat_id,
                    thought="下课回来接着聊周末计划",
                    not_before=NOW + timedelta(minutes=45),
                    expires_at=NOW + timedelta(minutes=46),
                ),
            ),
        ),
        expression_plans=(),
        trigger_processes=(),
    )
    slim4_packet: dict[str, object] = {
        "lived_moment": "上午在教学楼上古代汉语课，手边放着笔记本。",
        "current_inner_moment": "课上先简短回一句，下课再接着说。",
        "slices": {"advisories": {"availability": "available", "items": []}},
    }
    enriched = attach_open_revisit_advisory(slim4_packet, proj)
    health = audit_slim4_context_health(enriched)
    assert health.violations == ()
