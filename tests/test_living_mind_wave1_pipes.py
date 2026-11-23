"""Unit & real-ledger tests for Living Mind Wave 1 Pipes (1B + 1D Bug A + 1D Bug B).

Covers:
1B. RelationshipAdjustmentCompiler symmetric burst damping:
    - Tightened unanswered-silence negative cap (-80bp per silence gap) for user:*.
    - Symmetric rolling 24h negative-burst damping (-150bp per axis) for npc:* and
      direct (<30m) user:* hits while allowing genuine multi-day deterioration.
    - 100% untouched positive deltas (up to _DELTA_CAP_BP=500), strict
      abs(accepted) <= abs(proposed) + same-sign refinement invariant, and
      byte-identical RELATIONSHIP_POLICY_DIGEST.
1D Bug A. active_declined_candidate_revisions():
    - Resolves DELIBERATION-class MediaSelectionAttemptRecorded timestamps via
      ledger.recent_events_by_type (and fallback paths), releasing candidates once
      logical_time - declined_at >= MEDIA_DECLINE_COOLDOWN (4h) on real WorldLedger
      and SQLiteWorldLedger, including mixed-timezone (+08:00 / UTC) timestamps,
      with zero impact on LedgerProjection.state_hash or cold replay.
1D Bug B. WorldV2PlatformHost scheduled maintenance wiring of expire_media_candidates_once():
    - Invokes expire_media_candidates_once() inside drain_scheduled_work() with
      cadence throttling, inbound-turn preemption, zero-budget gating, transient
      failure isolation + retry, and real zombie-candidate expiry end-to-end.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
import pytest

from companion_daemon.world_v2.accepted_ledger_batch import AcceptedLedgerBatchIssuer
from companion_daemon.world_v2.event_identity import domain_idempotency_key
from companion_daemon.world_v2.ledger import WorldLedger
from companion_daemon.world_v2.media_candidate_maintenance import (
    MediaCandidateMaintenanceResult,
    MediaCandidateMaintenanceRuntime,
)
from companion_daemon.world_v2.media_conversation_window import (
    MEDIA_DECLINE_COOLDOWN,
    active_declined_candidate_revisions,
)
from companion_daemon.world_v2.media_selection_attempt import (
    MediaSelectionAttemptRecordedPayload,
    MediaSelectionCandidateRevision,
    media_selection_attempt_id,
)
from companion_daemon.world_v2.media_v2 import (
    MediaEvidenceSource,
    PhotoCandidate,
    PhotoCandidateOpenedPayload,
)
from companion_daemon.world_v2.platform_host import WorldV2PlatformHost
from companion_daemon.world_v2.random_authority import RandomAuthority
from companion_daemon.world_v2.relationship_acceptance_runtime import (
    RelationshipAcceptanceRuntime,
)
from companion_daemon.world_v2.relationship_adjustment_acceptance_runtime import (
    RelationshipAdjustmentAcceptanceRuntime,
)
from companion_daemon.world_v2.relationship_adjustment_compiler import (
    RelationshipAdjustmentCompiler,
)
from companion_daemon.world_v2.relationship_adjustment_trigger_runtime import (
    RelationshipAdjustmentTriggerRuntime,
)
from companion_daemon.world_v2.relationship_adjustment_worker import (
    RelationshipAdjustmentWorker,
)
from companion_daemon.world_v2.relationship_events import (
    RelationshipSignalAcceptedPayload,
    relationship_mutation_hash,
)
from companion_daemon.world_v2.relationship_proposal_compiler import (
    relationship_mutation_event_id,
)
from companion_daemon.world_v2.relationship_reducers import (
    RELATIONSHIP_POLICY_DIGEST,
    _validate_adjustment_deltas,
    relationship_policy_digest,
)
from companion_daemon.world_v2.schemas import (
    EvidenceRef,
    MessageObservationRef,
    ProjectionCursor,
    RelationshipAdjustmentProjection,
    RelationshipHysteresisProjection,
    RelationshipProposalProjection,
    RelationshipProposedMutation,
    RelationshipSignalOrigin,
    RelationshipSignalProjection,
    RelationshipVariableDeltas,
    RelationshipVariablesProjection,
    WorldEvent,
    relationship_signal_fingerprint,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger

NOW = datetime(2026, 11, 22, 10, 0, tzinfo=UTC)
SHANGHAI = timezone(timedelta(hours=8))
WORLD_ID = "world:wave1-pipes-test"


def _cursor(ledger) -> ProjectionCursor:
    proj = ledger.project()
    return ProjectionCursor(
        world_revision=proj.world_revision,
        deliberation_revision=proj.deliberation_revision,
        ledger_sequence=proj.ledger_sequence,
    )


def _commit(ledger, events: list[WorldEvent]):
    cur = _cursor(ledger)
    return ledger.commit_at_cursor(events, expected_cursor=cur)


def _world_event(
    *,
    event_id: str,
    event_type: str,
    logical_time: datetime,
    payload: dict[str, object],
    causation_id: str = "cause:wave1-pipes",
    world_id: str = WORLD_ID,
) -> WorldEvent:
    idempotency = (
        domain_idempotency_key(
            event_type=event_type, world_id=world_id, payload=payload
        )
        or f"idempotency:{event_id}"
    )
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        event_type=event_type,
        world_id=world_id,
        logical_time=logical_time,
        created_at=logical_time,
        actor="test:wave1-pipes",
        source="test:wave1-pipes",
        trace_id="trace:wave1-pipes",
        causation_id=causation_id,
        correlation_id="correlation:wave1-pipes",
        idempotency_key=idempotency,
        payload=payload,
    )


def _advance_clock(ledger, *, to: datetime, tick_num: int) -> WorldEvent:
    prev = ledger.project().logical_time
    assert prev is not None
    ev = _world_event(
        event_id=f"event:clock:{tick_num}",
        event_type="ClockAdvanced",
        logical_time=to,
        payload={
            "tick_id": f"tick:wave1:{tick_num}",
            "logical_time_from": prev.isoformat(),
            "logical_time_to": to.isoformat(),
            "reason": "wave1-test",
        },
        world_id=ledger.world_id,
    )
    _commit(ledger, [ev])
    return ev


def _make_adj(
    *,
    subject_ref: str,
    at: datetime,
    deltas: RelationshipVariableDeltas,
    operation: str = "adjust",
) -> RelationshipAdjustmentProjection:
    return RelationshipAdjustmentProjection(
        adjustment_id=f"adj:{subject_ref}:{at.isoformat()}:{operation}",
        subject_ref=subject_ref,
        relationship_revision=1,
        operation=operation,  # type: ignore[arg-type]
        signal_refs=("sig:prev",),
        proposed_deltas=deltas,
        accepted_deltas=deltas,
        variables_before=RelationshipVariablesProjection(),
        variables_after=RelationshipVariablesProjection(),
        stage_before="friend",
        stage_after="friend",
        hysteresis_before=RelationshipHysteresisProjection(),
        hysteresis_after=RelationshipHysteresisProjection(),
        confidence_bp=7000,
        persistence="durable",
        rationale_code="wave1-test",
        policy_version="relationship-policy.1",
        policy_digest=RELATIONSHIP_POLICY_DIGEST,
        adjusted_at=at,
    )


async def _seed_and_run_relationship_signal(
    *,
    ledger: WorldLedger,
    issuer: AcceptedLedgerBatchIssuer,
    subject_ref: str,
    signal_tag: str,
    suggested_deltas: RelationshipVariableDeltas,
    source_event: WorldEvent,
) -> tuple[str, RelationshipAdjustmentProjection | None]:
    logical_time = ledger.project().logical_time
    assert logical_time is not None
    located = ledger.lookup_event_commit(source_event.event_id)
    assert located is not None
    evidence = EvidenceRef(
        ref_id=source_event.event_id,
        evidence_type="committed_world_event",
        claim_purpose="life_transition",
        source_world_revision=located[1].world_revision,
        immutable_hash=source_event.payload_hash,
    )
    proposal_id = f"proposal:wave1:{signal_tag}"
    change_id = f"change:wave1:{signal_tag}"
    transition_id = f"transition:wave1:{signal_tag}"
    policy_refs = ("policy:relationship-signal-v1",)
    mutation_event_id = relationship_mutation_event_id(
        world_id=ledger.world_id,
        proposal_id=proposal_id,
        transition_id=transition_id,
        event_type="RelationshipSignalAccepted",
    )
    signal = RelationshipSignalProjection(
        signal_id=f"signal:wave1:{signal_tag}",
        semantic_fingerprint=relationship_signal_fingerprint(
            subject_ref=subject_ref,
            signal_code=f"signal_code:{signal_tag}",
            evidence_refs=(evidence,),
            policy_refs=policy_refs,
        ),
        entity_revision=1,
        subject_ref=subject_ref,
        signal_code=f"signal_code:{signal_tag}",
        confidence_bp=8000,
        persistence="durable",
        rationale_code=f"rationale:{signal_tag}",
        suggested_deltas=suggested_deltas,
        evidence_refs=(evidence,),
        origin=RelationshipSignalOrigin(
            change_id=change_id,
            transition_id=transition_id,
            policy_refs=policy_refs,
            accepted_event_ref=mutation_event_id,
        ),
        accepted_at=logical_time,
    )
    mutation: dict[str, object] = {
        "change_id": change_id,
        "transition_id": transition_id,
        "expected_entity_revision": 0,
        "evidence_refs": [evidence.model_dump(mode="json")],
        "policy_refs": list(policy_refs),
        "acceptance_id": f"acceptance:wave1:{signal_tag}",
        "proposal_id": proposal_id,
        "evaluated_world_revision": ledger.project().world_revision,
        "accepted_change_hash": "0" * 64,
        "signal": signal.model_dump(mode="json"),
    }
    mutation["accepted_change_hash"] = relationship_mutation_hash(mutation)
    RelationshipSignalAcceptedPayload.model_validate_json(
        json.dumps(mutation, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    )
    typed = RelationshipProposalProjection(
        proposal_id=proposal_id,
        proposal_encoding="typed-authority-v1",
        authority_contract_ref="proposal-contract:relationship.1",
        transition_kind="signal",
        change_id=change_id,
        transition_id=transition_id,
        evaluated_world_revision=ledger.project().world_revision,
        expected_entity_revision=0,
        proposed_change_hash=str(mutation["accepted_change_hash"]),
        evidence_refs=(evidence,),
        policy_refs=policy_refs,
        proposed_mutation=RelationshipProposedMutation(
            event_type="RelationshipSignalAccepted",
            payload_json=json.dumps(
                mutation, ensure_ascii=False, sort_keys=True, separators=(",", ":")
            ),
        ),
    )
    _commit(
        ledger,
        [
            _world_event(
                event_id=f"event:proposal:{signal_tag}",
                event_type="ProposalRecorded",
                logical_time=logical_time,
                payload=typed.model_dump(mode="json"),
                causation_id=source_event.event_id,
                world_id=ledger.world_id,
            )
        ],
    )
    acceptance = RelationshipAcceptanceRuntime(ledger=ledger, batch_issuer=issuer)
    acceptance.accept_runtime_owned(
        handle=acceptance.pin_proposal(cursor=_cursor(ledger), proposal_id=proposal_id),
        actor="test:wave1",
        source="test:wave1",
    )
    before_count = len(ledger.project().relationship_adjustments)
    result = await RelationshipAdjustmentTriggerRuntime(
        ledger=ledger,
        worker=RelationshipAdjustmentWorker(
            ledger=ledger,
            compiler=RelationshipAdjustmentCompiler(ledger=ledger),
            acceptance=RelationshipAdjustmentAcceptanceRuntime(
                ledger=ledger, batch_issuer=issuer
            ),
            actor="test:wave1",
        ),
        owner_id="test:wave1",
    ).drain_one()
    after = ledger.project().relationship_adjustments
    latest = after[-1] if len(after) > before_count else None
    return result.work_status or result.status, latest


# ---------------------------------------------------------------------------
# 1B: RelationshipAdjustmentCompiler symmetric burst damping
# ---------------------------------------------------------------------------


def test_relationship_compiler_npc_rolling_24h_burst_damping_and_multi_day_accumulation() -> None:
    fake_ledger = SimpleNamespace(world_id=WORLD_ID, lookup_event_commit=lambda _eid: None)
    compiler = RelationshipAdjustmentCompiler(ledger=fake_ledger)  # type: ignore[arg-type]

    # 1) Single-incident -350bp hit on npc:lin-yao is damped to -150bp per axis,
    #    while moderate negative (-100) and positive (+45) stay untouched.
    proj_day1 = SimpleNamespace(
        world_revision=10, message_observations=(), relationship_adjustments=()
    )
    d1 = compiler._apply_negative_burst_damping(
        subject_ref="npc:lin-yao",
        deltas=RelationshipVariableDeltas(
            trust_bp=-350, closeness_bp=-260, respect_bp=-100, mutuality_bp=45
        ),
        projection=proj_day1,
        logical_time=NOW,
    )
    assert d1.trust_bp == -150
    assert d1.closeness_bp == -150
    assert d1.respect_bp == -100
    assert d1.mutuality_bp == 45

    # 2) Second negative hit 2h later on the same NPC shares the 24h rolling budget:
    #    trust & closeness exhausted -> 0, respect has 50 left -> -50, positive untouched.
    proj_day1_b = SimpleNamespace(
        world_revision=11,
        message_observations=(),
        relationship_adjustments=(
            _make_adj(subject_ref="npc:lin-yao", at=NOW, deltas=d1),
        ),
    )
    d1_b = compiler._apply_negative_burst_damping(
        subject_ref="npc:lin-yao",
        deltas=RelationshipVariableDeltas(
            trust_bp=-120, closeness_bp=-80, respect_bp=-90, repair_confidence_bp=80
        ),
        projection=proj_day1_b,
        logical_time=NOW + timedelta(hours=2),
    )
    assert d1_b.trust_bp == 0
    assert d1_b.closeness_bp == 0
    assert d1_b.respect_bp == -50
    assert d1_b.repair_confidence_bp == 80

    # 3) Independent NPC in the same hour has its own untouched 24h budget.
    other_npc = compiler._apply_negative_burst_damping(
        subject_ref="npc:chen-mo",
        deltas=RelationshipVariableDeltas(trust_bp=-220, closeness_bp=-110),
        projection=proj_day1_b,
        logical_time=NOW + timedelta(hours=2),
    )
    assert other_npc.trust_bp == -150
    assert other_npc.closeness_bp == -110

    # 4) Genuine multi-day deterioration (+24h later): Day 1 ages out of rolling 24h window.
    d2 = compiler._apply_negative_burst_damping(
        subject_ref="npc:lin-yao",
        deltas=RelationshipVariableDeltas(trust_bp=-140, closeness_bp=-180),
        projection=proj_day1_b,
        logical_time=NOW + timedelta(hours=24),
    )
    assert d2.trust_bp == -140
    assert d2.closeness_bp == -150


def test_relationship_compiler_user_silence_tightened_to_80bp_and_direct_hit_damped() -> None:
    t_inbound = NOW
    t_direct = t_inbound + timedelta(minutes=10)
    t_silence_1 = t_inbound + timedelta(hours=6)
    t_silence_2 = t_inbound + timedelta(hours=8)
    t_inbound_2 = t_inbound + timedelta(hours=30)
    t_silence_day2 = t_inbound_2 + timedelta(hours=6)

    events = {
        "event:msg:1": (SimpleNamespace(logical_time=t_inbound), SimpleNamespace(world_revision=10)),
        "event:msg:2": (SimpleNamespace(logical_time=t_inbound_2), SimpleNamespace(world_revision=20)),
    }
    fake_ledger = SimpleNamespace(
        world_id=WORLD_ID,
        lookup_event_commit=lambda eid: events.get(eid),
    )
    compiler = RelationshipAdjustmentCompiler(ledger=fake_ledger)  # type: ignore[arg-type]

    obs_day1 = (
        MessageObservationRef(
            observation_id="obs:1",
            source="qq",
            source_event_id="event:msg:1",
            content_payload_hash="a" * 64,
            event_payload_hash="b" * 64,
            world_revision=10,
        ),
    )
    obs_day2 = (
        *obs_day1,
        MessageObservationRef(
            observation_id="obs:2",
            source="qq",
            source_event_id="event:msg:2",
            content_payload_hash="c" * 64,
            event_payload_hash="d" * 64,
            world_revision=20,
        ),
    )

    # 1) Direct (<30m) negative hit on user:* is damped to -150bp (not uncapped -300/-200).
    proj_direct = SimpleNamespace(
        world_revision=12, message_observations=obs_day1, relationship_adjustments=()
    )
    direct = compiler._apply_negative_burst_damping(
        subject_ref="user:geoff",
        deltas=RelationshipVariableDeltas(trust_bp=-300, reliability_bp=-200, respect_bp=60),
        projection=proj_direct,
        logical_time=t_direct,
    )
    assert direct.trust_bp == -150
    assert direct.reliability_bp == -150
    assert direct.respect_bp == 60

    # 2) Unanswered silence (>30m after last inbound): tightened cap -80bp per silence gap.
    proj_s1 = SimpleNamespace(
        world_revision=15, message_observations=obs_day1, relationship_adjustments=()
    )
    s1 = compiler._apply_negative_burst_damping(
        subject_ref="user:geoff",
        deltas=RelationshipVariableDeltas(reliability_bp=-200, trust_bp=-150, mutuality_bp=-50),
        projection=proj_s1,
        logical_time=t_silence_1,
    )
    assert s1.reliability_bp == -80
    assert s1.trust_bp == -80
    assert s1.mutuality_bp == -50

    # 3) Second overlapping worker in the same silence gap: reliability/trust 0, mutuality -30.
    proj_s2 = SimpleNamespace(
        world_revision=16,
        message_observations=obs_day1,
        relationship_adjustments=(
            _make_adj(subject_ref="user:geoff", at=t_silence_1, deltas=s1),
        ),
    )
    s2 = compiler._apply_negative_burst_damping(
        subject_ref="user:geoff",
        deltas=RelationshipVariableDeltas(
            reliability_bp=-100, trust_bp=-100, mutuality_bp=-60, respect_bp=25
        ),
        projection=proj_s2,
        logical_time=t_silence_2,
    )
    assert s2.reliability_bp == 0
    assert s2.trust_bp == 0
    assert s2.mutuality_bp == -30
    assert s2.respect_bp == 25

    # 4) Repeated multi-day neglect after a new inbound message resets the silence gap
    #    and rolling 24h window -> allows another -80bp.
    proj_day2 = SimpleNamespace(
        world_revision=25,
        message_observations=obs_day2,
        relationship_adjustments=(
            _make_adj(subject_ref="user:geoff", at=t_silence_1, deltas=s1),
            _make_adj(subject_ref="user:geoff", at=t_silence_2, deltas=s2),
        ),
    )
    s_day2 = compiler._apply_negative_burst_damping(
        subject_ref="user:geoff",
        deltas=RelationshipVariableDeltas(reliability_bp=-120, trust_bp=-90),
        projection=proj_day2,
        logical_time=t_silence_day2,
    )
    assert s_day2.reliability_bp == -80
    assert s_day2.trust_bp == -80


@pytest.mark.asyncio
async def test_relationship_compiler_end_to_end_real_ledger_preserves_positives_and_policy_digest() -> None:
    # Verify _POLICY digest was never mutated
    assert relationship_policy_digest() == RELATIONSHIP_POLICY_DIGEST

    issuer = AcceptedLedgerBatchIssuer()
    ledger = WorldLedger.in_memory(world_id=WORLD_ID, accepted_batch_issuer=issuer)
    start = _world_event(
        event_id="event:world-start",
        event_type="WorldStarted",
        logical_time=NOW,
        payload={},
    )
    _commit(ledger, [start])

    # Positive +500bp growth on npc:lin-yao must pass 100% untouched (never capped below 500)
    pos_deltas = RelationshipVariableDeltas(
        trust_bp=450, closeness_bp=500, respect_bp=300, reliability_bp=400, mutuality_bp=350
    )
    status_pos, adj_pos = await _seed_and_run_relationship_signal(
        ledger=ledger,
        issuer=issuer,
        subject_ref="npc:lin-yao",
        signal_tag="npc-positive",
        suggested_deltas=pos_deltas,
        source_event=start,
    )
    assert status_pos == "accepted"
    assert adj_pos is not None
    assert adj_pos.accepted_deltas == pos_deltas

    # Single harsh -350bp incident on npc:lin-yao 1h later -> damped to -150bp and accepted by reducer
    tick1 = _advance_clock(ledger, to=NOW + timedelta(hours=1), tick_num=1)
    harsh_deltas = RelationshipVariableDeltas(
        trust_bp=-350, closeness_bp=-280, respect_bp=-90, mutuality_bp=40
    )
    status_neg1, adj_neg1 = await _seed_and_run_relationship_signal(
        ledger=ledger,
        issuer=issuer,
        subject_ref="npc:lin-yao",
        signal_tag="npc-harsh-1",
        suggested_deltas=harsh_deltas,
        source_event=tick1,
    )
    assert status_neg1 == "accepted"
    assert adj_neg1 is not None
    assert adj_neg1.accepted_deltas == RelationshipVariableDeltas(
        trust_bp=-150, closeness_bp=-150, respect_bp=-90, mutuality_bp=40
    )
    _validate_adjustment_deltas(
        proposed_deltas=harsh_deltas, accepted_deltas=adj_neg1.accepted_deltas
    )

    # Immediate second -200bp hit on trust/closeness on same NPC -> all damped to 0 -> no_change!
    tick2 = _advance_clock(ledger, to=NOW + timedelta(hours=2), tick_num=2)
    status_neg2, adj_neg2 = await _seed_and_run_relationship_signal(
        ledger=ledger,
        issuer=issuer,
        subject_ref="npc:lin-yao",
        signal_tag="npc-harsh-2",
        suggested_deltas=RelationshipVariableDeltas(trust_bp=-200, closeness_bp=-200),
        source_event=tick2,
    )
    assert status_neg2 == "no_change"
    assert adj_neg2 is None


@pytest.mark.asyncio
async def test_relationship_compiler_end_to_end_real_ledger_user_silence_tightened_80bp() -> None:
    issuer = AcceptedLedgerBatchIssuer()
    ledger = WorldLedger.in_memory(world_id=WORLD_ID, accepted_batch_issuer=issuer)
    start = _world_event(
        event_id="event:world-start",
        event_type="WorldStarted",
        logical_time=NOW,
        payload={},
    )
    obs_payload: dict[str, object] = {
        "schema_version": "world-v2.1",
        "observation_kind": "message",
        "observation_id": "obs:wave1:msg:1",
        "world_id": WORLD_ID,
        "logical_time": NOW.isoformat(),
        "created_at": NOW.isoformat(),
        "trace_id": "trace:wave1-pipes",
        "causation_id": start.event_id,
        "correlation_id": "correlation:wave1-pipes",
        "source": "test:wave1-pipes",
        "source_event_id": "qq:msg:1",
        "actor": "user:geoff",
        "channel": "direct_message",
        "payload_ref": "payload:wave1:msg:1",
        "payload_hash": "a" * 64,
        "received_at": NOW.isoformat(),
    }
    msg_obs = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:obs:msg:1",
        event_type="ObservationRecorded",
        world_id=WORLD_ID,
        logical_time=NOW,
        created_at=NOW,
        actor="user:geoff",
        source="test:wave1-pipes",
        trace_id="trace:wave1-pipes",
        causation_id=start.event_id,
        correlation_id="correlation:wave1-pipes",
        idempotency_key=domain_idempotency_key(
            event_type="ObservationRecorded", world_id=WORLD_ID, payload=obs_payload
        )
        or "idempotency:obs:msg:1",
        payload=obs_payload,
    )
    _commit(ledger, [start, msg_obs])

    # Seed baseline user relationship (+300 reliability / +300 trust)
    status_seed, adj_seed = await _seed_and_run_relationship_signal(
        ledger=ledger,
        issuer=issuer,
        subject_ref="user:geoff",
        signal_tag="user-seed",
        suggested_deltas=RelationshipVariableDeltas(trust_bp=300, reliability_bp=300),
        source_event=msg_obs,
    )
    assert status_seed == "accepted"
    assert adj_seed is not None

    # Advance 6h with zero new user message -> unanswered silence gap tightens negative cap to -80bp!
    tick_silence_1 = _advance_clock(ledger, to=NOW + timedelta(hours=6), tick_num=1)
    status_s1, adj_s1 = await _seed_and_run_relationship_signal(
        ledger=ledger,
        issuer=issuer,
        subject_ref="user:geoff",
        signal_tag="user-silence-1",
        suggested_deltas=RelationshipVariableDeltas(reliability_bp=-200, trust_bp=-150),
        source_event=tick_silence_1,
    )
    assert status_s1 == "accepted"
    assert adj_s1 is not None
    assert adj_s1.accepted_deltas == RelationshipVariableDeltas(
        reliability_bp=-80, trust_bp=-80
    )

    # Overlapping second worker 2h later in the same silence gap -> completely damped to no_change!
    tick_silence_2 = _advance_clock(ledger, to=NOW + timedelta(hours=8), tick_num=2)
    status_s2, adj_s2 = await _seed_and_run_relationship_signal(
        ledger=ledger,
        issuer=issuer,
        subject_ref="user:geoff",
        signal_tag="user-silence-2",
        suggested_deltas=RelationshipVariableDeltas(reliability_bp=-100, trust_bp=-100),
        source_event=tick_silence_2,
    )
    assert status_s2 == "no_change"
    assert adj_s2 is None


# ---------------------------------------------------------------------------
# 1D Bug A: active_declined_candidate_revisions() with DELIBERATION attempts
# ---------------------------------------------------------------------------


def _open_candidate(
    ledger, *, candidate_id: str, opened_at: datetime, expires_at: datetime, source_event: WorldEvent
) -> PhotoCandidate:
    cand = PhotoCandidate(
        candidate_id=candidate_id,
        source_event_refs=(source_event.event_id,),
        family="life_share",
        privacy_ceiling="shareable",
        opened_at=opened_at,
        expires_at=expires_at,
        ecology_category="activity_result",
        ecology_observed_at=opened_at,
        source_events=(
            MediaEvidenceSource(
                event_ref=source_event.event_id, payload_hash=source_event.payload_hash
            ),
        ),
    )
    ev = _world_event(
        event_id=f"event:open:{candidate_id}",
        event_type="PhotoCandidateOpened",
        logical_time=opened_at,
        payload=PhotoCandidateOpenedPayload(candidate=cand).model_dump(mode="json"),
        causation_id=source_event.event_id,
        world_id=ledger.world_id,
    )
    _commit(ledger, [ev])
    return cand


def _record_real_decline(
    ledger, *, candidates: tuple[PhotoCandidate, ...], at: datetime
) -> WorldEvent:
    cand_revs = tuple(
        sorted(
            (
                MediaSelectionCandidateRevision(
                    candidate_id=c.candidate_id, entity_revision=c.entity_revision
                )
                for c in candidates
            ),
            key=lambda item: (item.candidate_id, item.entity_revision),
        )
    )
    attempt_id = media_selection_attempt_id(
        world_id=ledger.world_id, logical_time=at, candidates=cand_revs
    )
    draw = RandomAuthority(ledger=ledger).draw(
        attempt_id=attempt_id,
        candidate_refs=tuple(c.candidate_id for c in candidates),
        catalog_version="media-selection-random.1",
        logical_time=at,
        actor="test:wave1",
        trace_id="trace:wave1",
        correlation_id="correlation:wave1",
    )
    payload = MediaSelectionAttemptRecordedPayload(
        attempt_id=attempt_id,
        candidates=cand_revs,
        outcome="declined",
        model="deepseek-chat",
        raw_output_hash="sha256:" + hashlib.sha256(b"raw").hexdigest(),
        normalized_output_hash="sha256:" + hashlib.sha256(b"norm").hexdigest(),
        failure_code=None,
    ).model_dump(mode="json")
    attempt_ev = _world_event(
        event_id="event:media-selection-attempt:" + attempt_id,
        event_type="MediaSelectionAttemptRecorded",
        logical_time=at,
        payload=payload,
        causation_id="event:random-draw:" + draw.draw_id,
        world_id=ledger.world_id,
    )
    _commit(ledger, [attempt_ev])
    return attempt_ev


@pytest.mark.parametrize("backend", ["memory", "sqlite"])
def test_active_declined_releases_after_4h_cooldown_on_real_ledgers_and_mixed_tz(
    backend: str, tmp_path: Path
) -> None:
    if backend == "memory":
        ledger = WorldLedger.in_memory(world_id=WORLD_ID)
    else:
        ledger = SQLiteWorldLedger(path=tmp_path / "wave1_decline.sqlite", world_id=WORLD_ID)
    try:
        t0_sh = datetime(2026, 11, 22, 18, 0, tzinfo=SHANGHAI)  # 10:00 UTC
        start = _world_event(
            event_id="event:world-start",
            event_type="WorldStarted",
            logical_time=t0_sh,
            payload={},
        )
        _commit(ledger, [start])
        cand_a = _open_candidate(
            ledger,
            candidate_id="photo-candidate:wave1:a",
            opened_at=t0_sh,
            expires_at=t0_sh + timedelta(days=5),
            source_event=start,
        )
        cand_b = _open_candidate(
            ledger,
            candidate_id="photo-candidate:wave1:b",
            opened_at=t0_sh,
            expires_at=t0_sh + timedelta(days=5),
            source_event=start,
        )

        # Decline cand_a at t0_sh (+08:00)
        _record_real_decline(ledger, candidates=(cand_a,), at=t0_sh)
        proj_t0 = ledger.project()
        # Confirm the exact root cause of Bug A: DELIBERATION event is NOT in committed_world_event_refs!
        assert "MediaSelectionAttemptRecorded" not in {
            ref.event_type for ref in proj_t0.committed_world_event_refs
        }
        assert (cand_a.candidate_id, 1) in {
            (item.candidate_id, item.entity_revision)
            for item in proj_t0.media_declined_candidate_revisions
        }

        # Check at t0 + 2h in UTC (mixed timezone: +08:00 event vs UTC query!) -> still under 4h cooldown
        t_plus_2h_utc = t0_sh.astimezone(UTC) + timedelta(hours=2)
        active_2h = active_declined_candidate_revisions(
            proj_t0, logical_time=t_plus_2h_utc, ledger=ledger
        )
        assert active_2h == {(cand_a.candidate_id, 1)}

        # Advance clock to t0 + 3h (in UTC!) and decline cand_b at UTC timestamp
        t_plus_3h_utc = t0_sh.astimezone(UTC) + timedelta(hours=3)
        _advance_clock(ledger, to=t_plus_3h_utc, tick_num=1)
        _record_real_decline(ledger, candidates=(cand_b,), at=t_plus_3h_utc)

        # Advance clock to t0 + 4h (in +08:00!):
        # cand_a elapsed == 4h (>= MEDIA_DECLINE_COOLDOWN) -> RELEASED!
        # cand_b elapsed == 1h (< MEDIA_DECLINE_COOLDOWN, UTC event vs +08:00 query!) -> STILL ACTIVE!
        t_plus_4h_sh = t0_sh + MEDIA_DECLINE_COOLDOWN
        _advance_clock(ledger, to=t_plus_4h_sh, tick_num=2)
        proj_4h = ledger.project()
        active_4h = active_declined_candidate_revisions(
            proj_4h, logical_time=t_plus_4h_sh, ledger=ledger
        )
        assert (cand_a.candidate_id, 1) not in active_4h
        assert (cand_b.candidate_id, 1) in active_4h

        # Advance clock to t0 + 72h (beyond the 2-day recent_events_by_type lookback buffer):
        # BOTH cand_a and cand_b must be released!
        t_plus_72h = t0_sh + timedelta(hours=72)
        _advance_clock(ledger, to=t_plus_72h, tick_num=3)
        proj_72h = ledger.project()
        active_72h = active_declined_candidate_revisions(
            proj_72h, logical_time=t_plus_72h, ledger=ledger
        )
        assert active_72h == set()

        # Verify semantic_hash / cold replay determinism is 100% intact on SQLite reopen
        if backend == "sqlite":
            expected_semantic = proj_72h.semantic_hash
            ledger.close()
            reopened = SQLiteWorldLedger(path=tmp_path / "wave1_decline.sqlite", world_id=WORLD_ID)
            try:
                replayed = reopened.project()
                assert replayed.semantic_hash == expected_semantic
                assert replayed == proj_72h
            finally:
                reopened.close()
                ledger = None  # type: ignore[assignment]
    finally:
        if ledger is not None and hasattr(ledger, "close"):
            ledger.close()


def test_active_declined_lookup_only_wrapper_and_projection_only_fallbacks() -> None:
    ledger = WorldLedger.in_memory(world_id=WORLD_ID)
    start = _world_event(
        event_id="event:world-start",
        event_type="WorldStarted",
        logical_time=NOW,
        payload={},
    )
    _commit(ledger, [start])
    cand = _open_candidate(
        ledger,
        candidate_id="photo-candidate:wave1:fallback",
        opened_at=NOW,
        expires_at=NOW + timedelta(days=2),
        source_event=start,
    )
    _record_real_decline(ledger, candidates=(cand,), at=NOW)
    proj = ledger.project()

    # 1) Wrapped ledger exposing lookup_event_commit ONLY (no recent_events_by_type)
    lookup_only = SimpleNamespace(lookup_event_commit=ledger.lookup_event_commit)
    assert active_declined_candidate_revisions(
        proj, logical_time=NOW + timedelta(hours=2), ledger=lookup_only
    ) == {(cand.candidate_id, 1)}
    assert (
        active_declined_candidate_revisions(
            proj, logical_time=NOW + timedelta(hours=4), ledger=lookup_only
        )
        == set()
    )

    # 2) Projection-only caller (ledger=None): RandomDrawRecorded upper bound releases after 4h
    assert active_declined_candidate_revisions(
        proj, logical_time=NOW + timedelta(hours=2), ledger=None
    ) == {(cand.candidate_id, 1)}
    assert (
        active_declined_candidate_revisions(
            proj, logical_time=NOW + timedelta(hours=5), ledger=None
        )
        == set()
    )


# ---------------------------------------------------------------------------
# 1D Bug B: WorldV2PlatformHost scheduled maintenance expire_media_candidates_once()
# ---------------------------------------------------------------------------


class _SchedulerStubApp:
    def __init__(self, *, expiry_results: list[object]) -> None:
        self.calls: list[tuple[str, object]] = []
        self._expiry_results = list(expiry_results)

    async def drain_actions_once(self):
        self.calls.append(("actions", None))
        return SimpleNamespace(status="idle")

    async def drain_media_preview_once(self, **kwargs: object):
        self.calls.append(("media_preview", kwargs))
        return SimpleNamespace(
            status="blocked",
            reason_code="media_preview.conductor_unavailable",
            selection=None,
            planning=None,
        )

    async def drain_media_planning_once(self):
        self.calls.append(("media_planning", None))
        return SimpleNamespace(status="idle")

    async def drain_media_continuation_once(self, **_kwargs: object):
        return None

    async def drain_media_results_once(self, *, logical_time: datetime):
        del logical_time
        return None

    async def drain_media_auto_delivery_once(self, **_kwargs: object):
        return None

    async def drain_background_once(self):
        self.calls.append(("background", None))
        return None

    async def current_logical_time(self) -> datetime:
        self.calls.append(("logical_time", None))
        return NOW

    async def expire_media_candidates_once(
        self, *, logical_time: datetime, trace_id: str, correlation_id: str
    ):
        self.calls.append(
            (
                "expire_media_candidates",
                {
                    "logical_time": logical_time,
                    "trace_id": trace_id,
                    "correlation_id": correlation_id,
                },
            )
        )
        nxt = self._expiry_results.pop(0) if self._expiry_results else MediaCandidateMaintenanceResult(status="idle")
        if isinstance(nxt, BaseException):
            raise nxt
        return nxt


@pytest.mark.asyncio
async def test_platform_host_wires_media_expiry_with_cadence_preemption_and_budget_gates() -> None:
    app = _SchedulerStubApp(
        expiry_results=[
            MediaCandidateMaintenanceResult(
                status="expired", event_refs=("event:media-candidate:expired:1",)
            ),
            MediaCandidateMaintenanceResult(status="idle"),
        ]
    )
    host = WorldV2PlatformHost(
        application=app,  # type: ignore[arg-type]
        media_expiry_min_interval_seconds=300.0,
    )

    # 1) Preempted by in-flight inbound chat turn -> must NOT run media expiry
    preempted = await host.drain_scheduled_work(
        max_action_units=2,
        max_background_units=2,
        media_preview_trace_id="trace:preempt",
        media_preview_correlation_id="corr:preempt",
        should_preempt=lambda: True,
    )
    assert preempted.background_statuses == ()
    assert [op for op, _ in app.calls if op == "expire_media_candidates"] == []

    # 2) Zero action budget -> must NOT enter media expiry
    await host.drain_scheduled_work(
        max_action_units=0,
        max_background_units=2,
        media_preview_trace_id="trace:zero-action",
        media_preview_correlation_id="corr:zero-action",
    )
    assert [op for op, _ in app.calls if op == "expire_media_candidates"] == []

    # 3) First eligible pass -> runs expire_media_candidates_once() and records status
    first = await host.drain_scheduled_work(
        max_action_units=2,
        max_background_units=2,
        media_preview_trace_id="trace:first",
        media_preview_correlation_id="corr:first",
    )
    assert first.background_statuses == ("media-candidate:expired",)
    assert first.action_units_used == 0
    assert first.background_units_used == 0
    expiry_calls = [payload for op, payload in app.calls if op == "expire_media_candidates"]
    assert expiry_calls == [
        {
            "logical_time": NOW,
            "trace_id": "trace:first",
            "correlation_id": "corr:first",
        }
    ]

    # 4) Immediate second pass within 300s cadence -> throttled (no hot-loop overhead!)
    second = await host.drain_scheduled_work(
        max_action_units=2,
        max_background_units=2,
        media_preview_trace_id="trace:second",
        media_preview_correlation_id="corr:second",
    )
    assert second.background_statuses == ()
    assert len([op for op, _ in app.calls if op == "expire_media_candidates"]) == 1


@pytest.mark.asyncio
async def test_platform_host_media_expiry_isolates_transient_failures_and_retries() -> None:
    app = _SchedulerStubApp(
        expiry_results=[
            RuntimeError("transient sqlite busy"),
            MediaCandidateMaintenanceResult(
                status="blocked", reason_code="media_candidate.logical_time_not_current"
            ),
            MediaCandidateMaintenanceResult(
                status="expired", event_refs=("event:media-candidate:expired:2",)
            ),
            MediaCandidateMaintenanceResult(status="idle"),
        ]
    )
    host = WorldV2PlatformHost(
        application=app,  # type: ignore[arg-type]
        media_expiry_min_interval_seconds=0.0,
    )

    # Pass 1: transient exception is isolated; drain succeeds cleanly without crashing
    res1 = await host.drain_scheduled_work(
        max_action_units=2,
        max_background_units=2,
        media_preview_trace_id="trace:fail",
        media_preview_correlation_id="corr:fail",
    )
    assert res1.background_statuses == ()

    # Pass 2: blocked (clock tick race) is handled cleanly without polluting statuses
    res2 = await host.drain_scheduled_work(
        max_action_units=2,
        max_background_units=2,
        media_preview_trace_id="trace:blocked",
        media_preview_correlation_id="corr:blocked",
    )
    assert res2.background_statuses == ()

    # Pass 3: retry succeeds and transitions expired candidates
    res3 = await host.drain_scheduled_work(
        max_action_units=2,
        max_background_units=2,
        media_preview_trace_id="trace:ok",
        media_preview_correlation_id="corr:ok",
    )
    assert res3.background_statuses == ("media-candidate:expired",)

    # Pass 4: idle does not pollute background_statuses
    res4 = await host.drain_scheduled_work(
        max_action_units=2,
        max_background_units=2,
        media_preview_trace_id="trace:idle",
        media_preview_correlation_id="corr:idle",
    )
    assert res4.background_statuses == ()
    assert len([op for op, _ in app.calls if op == "expire_media_candidates"]) == 4


@pytest.mark.asyncio
async def test_platform_host_end_to_end_expires_zombie_candidates_on_real_ledger() -> None:
    ledger = WorldLedger.in_memory(world_id=WORLD_ID)
    start = _world_event(
        event_id="event:world-start",
        event_type="WorldStarted",
        logical_time=NOW,
        payload={},
    )
    _commit(ledger, [start])
    zombie = _open_candidate(
        ledger,
        candidate_id="photo-candidate:wave1:zombie",
        opened_at=NOW,
        expires_at=NOW + timedelta(hours=2),
        source_event=start,
    )
    fresh = _open_candidate(
        ledger,
        candidate_id="photo-candidate:wave1:fresh",
        opened_at=NOW,
        expires_at=NOW + timedelta(hours=24),
        source_event=start,
    )
    later = NOW + timedelta(hours=5)
    _advance_clock(ledger, to=later, tick_num=1)

    maintenance = MediaCandidateMaintenanceRuntime(ledger=ledger)

    class _RealExpiryApp(_SchedulerStubApp):
        async def current_logical_time(self) -> datetime:
            lt = ledger.project().logical_time
            assert lt is not None
            return lt

        async def expire_media_candidates_once(
            self, *, logical_time: datetime, trace_id: str, correlation_id: str
        ) -> MediaCandidateMaintenanceResult:
            return maintenance.expire_once(
                logical_time=logical_time,
                actor="world-v2:media-candidate-maintenance",
                trace_id=trace_id,
                correlation_id=correlation_id,
            )

    host = WorldV2PlatformHost(
        application=_RealExpiryApp(expiry_results=[]),  # type: ignore[arg-type]
        media_expiry_min_interval_seconds=0.0,
    )
    res1 = await host.drain_scheduled_work(
        max_action_units=2,
        max_background_units=2,
        media_preview_trace_id="trace:e2e-expiry",
        media_preview_correlation_id="corr:e2e-expiry",
    )
    assert res1.background_statuses == ("media-candidate:expired",)

    by_id = {c.candidate_id: c.status for c in ledger.project().photo_candidates}
    assert by_id[zombie.candidate_id] == "expired"
    assert by_id[fresh.candidate_id] == "available"

    # Subsequent pass finds nothing left to expire (idempotent -> idle)
    res2 = await host.drain_scheduled_work(
        max_action_units=2,
        max_background_units=2,
        media_preview_trace_id="trace:e2e-expiry-2",
        media_preview_correlation_id="corr:e2e-expiry-2",
    )
    assert res2.background_statuses == ()
