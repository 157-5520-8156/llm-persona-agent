from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
import pytest
from world_v2_application import compose_fixture_character_interior

from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
)
from companion_daemon.world_v2.event_identity import domain_idempotency_key
from companion_daemon.world_v2.life_content_store import (
    InMemoryImmutableLifeContentStore,
    StoredLifeContent,
    life_content_payload_hash,
)
from companion_daemon.world_v2.life_ecology_contract import (
    LifeEcologyRunClaim,
    LifeEcologyRunKey,
)
from companion_daemon.world_v2.life_ecology_runtime import (
    LifeEcologyAvailability,
    LifeEcologyRuntime,
)
from companion_daemon.world_v2.life_events import (
    NpcRegisteredPayload,
    OutcomeObservationRecordedPayload,
    OutcomeProposalRecordedPayload,
    WorldOccurrenceActivatedPayload,
    WorldOccurrenceSettledPayload,
    outcome_mutation_hash,
)
from companion_daemon.world_v2.npc_ecology import (
    NpcEcology,
    NpcEcologyStimulus,
    _cursor,
    _digest,
)
from companion_daemon.world_v2.npc_ecology_health import npc_ecology_health_snapshot
from companion_daemon.world_v2.npc_ecology_occasion import (
    count_npc_actor_model_calls,
    npc_weekly_actor_cap_exceeded,
)
from companion_daemon.world_v2.npc_identity_view import npc_identity_views
from companion_daemon.world_v2.npc_relationship_view import (
    build_observable_npc_updates_view,
    extract_observable_npc_drama_hooks,
    npc_relationship_advisories,
    protagonist_npc_slow_trajectories,
)
from companion_daemon.world_v2.occurrence_content_coordinator import (
    OccurrenceContentCommitRequest,
    OccurrenceContentCoordinator,
    OutcomeCandidateContent,
)
from companion_daemon.world_v2.plugins.campus_life.walking_in import (
    _walking_in_npc_drama_updates,
)
from companion_daemon.world_v2.plugins.memory_atlas.disclosure_ledger import (
    build_npc_asymmetry_context_view,
    chat_disclosure_ledger_scope,
    compile_chat_disclosure_ledger,
)
from companion_daemon.world_v2.production_turn_application import (
    LifeEcologyComposition,
    WorldV2TurnApplicationConfig,
    build_sqlite_world_v2_turn_application,
)
from companion_daemon.world_v2.schemas import (
    ClockObservation,
    CommittedWorldEventRef,
    DueWindow,
    EvidenceRef,
    FactAssertionBinding,
    FactOrigin,
    FactProjection,
    FactValues,
    NpcProjection,
    NpcSocialVariables,
    NpcSubjectiveState,
    OutcomeCandidateDescriptor,
    OutcomeObservationProjection,
    PlanStateProjection,
    ProjectionCursor,
    RelationshipAdjustmentProjection,
    RelationshipHysteresisProjection,
    RelationshipStateOrigin,
    RelationshipStateProjection,
    RelationshipVariableDeltas,
    RelationshipVariablesProjection,
    WorldEvent,
    WorldOccurrenceProjection,
    fact_conflict_key,
    fact_semantic_fingerprint,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger

WORLD_ID = "world:wave-b1-test"
PROTAGONIST = "agent:companion"
COUNTERPART = "user:geoff"
NOW = datetime(2026, 11, 21, 14, 0, tzinfo=UTC)


def _commit_at_head(ledger: SQLiteWorldLedger, events: tuple[WorldEvent, ...]) -> None:
    proj = ledger.project()
    ledger.commit_at_cursor(
        events,
        expected_cursor=ProjectionCursor(
            world_revision=proj.world_revision,
            deliberation_revision=proj.deliberation_revision,
            ledger_sequence=proj.ledger_sequence,
        ),
    )


def _advance_clock(ledger: SQLiteWorldLedger, *, at: datetime, tick_id: str) -> str:
    prev = ledger.project().logical_time or (at - timedelta(minutes=1))
    clock = ClockObservation(
        schema_version="world-v2.1",
        tick_id=tick_id,
        world_id=ledger.world_id,
        logical_time=at,
        created_at=at,
        trace_id=f"trace:{tick_id}",
        causation_id=f"cause:{tick_id}",
        correlation_id=f"corr:{tick_id}",
        logical_time_from=prev,
        logical_time_to=at,
        reason="wave_b1_test",
    )
    event_id = f"event:clock:{tick_id}"
    event = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=ledger.world_id,
        event_type="ClockAdvanced",
        logical_time=at,
        created_at=at,
        actor="system:clock",
        source="test:wave-b1",
        trace_id=clock.trace_id,
        causation_id=clock.causation_id,
        correlation_id=clock.correlation_id,
        idempotency_key=f"clock:{tick_id}",
        payload=clock.model_dump(mode="json"),
    )
    _commit_at_head(ledger, (event,))
    return event_id


def _register_npc(
    ledger: SQLiteWorldLedger,
    store: InMemoryImmutableLifeContentStore | None,
    *,
    npc_id: str,
    stable_identity_ref: str,
    descriptor_text: str | None,
    at: datetime,
    wake_event_ref: str,
    privacy_class: str = "personal",
) -> str:
    if store is not None and descriptor_text is not None:
        store.put_if_absent(
            StoredLifeContent(
                content_ref=stable_identity_ref,
                content_kind="provisional_npc_introduction",
                content_payload_hash=life_content_payload_hash(descriptor_text),
                text=descriptor_text,
            )
        )
    proj = ledger.project()
    wake_ref = next(r for r in proj.committed_world_event_refs if r.event_id == wake_event_ref)
    ev_ref = EvidenceRef(
        ref_id=wake_ref.event_id,
        evidence_type="committed_world_event",
        claim_purpose="life_transition",
        source_world_revision=wake_ref.world_revision,
        immutable_hash=wake_ref.payload_hash,
    )
    event_id = f"event:npc-register:{npc_id}"
    npc = NpcProjection(
        npc_id=npc_id,
        entity_revision=1,
        status="active",
        privacy_class=privacy_class,  # type: ignore[arg-type]
        stable_identity_ref=stable_identity_ref,
        current_location_ref="location:ecnu-dorm-room",
        registration_event_ref=event_id,
    )
    payload = NpcRegisteredPayload(
        change_id=f"change:register:{npc_id}",
        transition_id=f"transition:register:{npc_id}",
        expected_entity_revision=0,
        evidence_refs=(ev_ref,),
        policy_refs=("policy:npc-register.1",),
        npc=npc,
    ).model_dump(mode="json")
    event = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=ledger.world_id,
        event_type="NpcRegistered",
        logical_time=at,
        created_at=at,
        actor="worker:test",
        source="test:wave-b1",
        trace_id=f"trace:{event_id}",
        causation_id=wake_event_ref,
        correlation_id=f"corr:{event_id}",
        idempotency_key=domain_idempotency_key(
            event_type="NpcRegistered",
            world_id=ledger.world_id,
            payload=payload,
        )
        or event_id,
        payload=payload,
    )
    _commit_at_head(ledger, (event,))
    return event_id


def _commit_and_settle_occurrence(
    ledger: SQLiteWorldLedger,
    coordinator: OccurrenceContentCoordinator,
    *,
    occurrence_id: str,
    participant_refs: tuple[str, ...],
    text: str,
    at: datetime,
    wake_event_ref: str,
    visibility: str = "personal",
    outcome_privacy: str = "personal",
) -> str:
    proj = ledger.project()
    wake_ref = next(r for r in proj.committed_world_event_refs if r.event_id == wake_event_ref)
    ev_ref = EvidenceRef(
        ref_id=wake_ref.event_id,
        evidence_type="committed_world_event",
        claim_purpose="life_transition",
        source_world_revision=wake_ref.world_revision,
        immutable_hash=wake_ref.payload_hash,
    )
    cand = OutcomeCandidateContent(
        candidate_result_ref=f"candidate:{occurrence_id}:1",
        result_id=f"result:{occurrence_id}:1",
        result_payload_ref=f"content:result:{occurrence_id}:1",
        result_payload_hash=life_content_payload_hash(text),
        privacy_class=outcome_privacy,  # type: ignore[arg-type]
        content_ref=f"content:outcome:{occurrence_id}:1",
        text=text,
        causal_authority="character_choice",
    )
    occ = WorldOccurrenceProjection(
        occurrence_id=occurrence_id,
        entity_revision=1,
        trigger_ref=wake_event_ref,
        participant_refs=participant_refs,
        location_ref="location:ecnu-dorm-room",
        time_window=DueWindow(opens_at=at, closes_at=at + timedelta(minutes=20)),
        candidate_outcome_refs=(cand.candidate_result_ref,),
        visibility=visibility,  # type: ignore[arg-type]
        status="committed",
    )
    coordinator.commit(
        OccurrenceContentCommitRequest(
            world_id=ledger.world_id,
            occurrence=occ,
            candidate_contents=(cand,),
            change_id=f"change:occ:{occurrence_id}",
            transition_id=f"transition:occ:{occurrence_id}",
            evidence_refs=(ev_ref,),
            policy_refs=("policy:test.1",),
            logical_time=at,
            created_at=at,
            actor="worker:test",
            source="test:wave-b1",
            trace_id=f"trace:occ:{occurrence_id}",
            causation_id=wake_event_ref,
            correlation_id=f"corr:occ:{occurrence_id}",
        )
    )
    proj = ledger.project()
    occ_now = next(o for o in proj.world_occurrences if o.occurrence_id == occurrence_id)
    act_payload = WorldOccurrenceActivatedPayload(
        change_id=f"change:act:{occurrence_id}",
        transition_id=f"transition:act:{occurrence_id}",
        expected_entity_revision=occ_now.entity_revision,
        evidence_refs=(ev_ref,),
        policy_refs=("policy:test.1",),
        occurrence_id=occurrence_id,
        activated_at=at,
        satisfied_precondition_refs=(),
    ).model_dump(mode="json")
    act_ev = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=f"event:activate:{occurrence_id}",
        world_id=ledger.world_id,
        event_type="WorldOccurrenceActivated",
        logical_time=at,
        created_at=at,
        actor="worker:test",
        source="test:wave-b1",
        trace_id=f"trace:act:{occurrence_id}",
        causation_id=wake_event_ref,
        correlation_id=f"corr:act:{occurrence_id}",
        idempotency_key=domain_idempotency_key(
            event_type="WorldOccurrenceActivated",
            world_id=ledger.world_id,
            payload=act_payload,
        )
        or f"activate:{occurrence_id}",
        payload=act_payload,
    )
    _commit_at_head(ledger, (act_ev,))

    proj = ledger.project()
    occ_now = next(o for o in proj.world_occurrences if o.occurrence_id == occurrence_id)
    obs_id = f"obs:{occurrence_id}"
    obs_payload = OutcomeObservationRecordedPayload(
        change_id=f"change:obs:{occurrence_id}",
        transition_id=f"transition:obs:{occurrence_id}",
        expected_entity_revision=occ_now.entity_revision,
        evidence_refs=(ev_ref,),
        policy_refs=("policy:outcome-v1",),
        observation=OutcomeObservationProjection(
            observation_id=obs_id,
            occurrence_id=occurrence_id,
            source_kind="committed_world_event",
            source_refs=(wake_event_ref,),
            observed_payload_ref=cand.result_payload_ref,
            observed_payload_hash=cand.result_payload_hash,
            observed_at=at,
            confidence_bp=10_000,
        ),
    ).model_dump(mode="json")
    obs_ev = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=f"event:obs:{occurrence_id}",
        world_id=ledger.world_id,
        event_type="OutcomeObservationRecorded",
        logical_time=at,
        created_at=at,
        actor="worker:test",
        source="test:wave-b1",
        trace_id=f"trace:obs:{occurrence_id}",
        causation_id=act_ev.event_id,
        correlation_id=f"corr:obs:{occurrence_id}",
        idempotency_key=domain_idempotency_key(
            event_type="OutcomeObservationRecorded",
            world_id=ledger.world_id,
            payload=obs_payload,
        )
        or f"obs:{occurrence_id}",
        payload=obs_payload,
    )
    _commit_at_head(ledger, (obs_ev,))

    proj = ledger.project()
    occ_now = next(o for o in proj.world_occurrences if o.occurrence_id == occurrence_id)
    prop_id = f"proposal:outcome:{occurrence_id}"
    change_id = f"change:settle:{occurrence_id}"
    change_hash = outcome_mutation_hash(
        change_id=change_id,
        occurrence_id=occurrence_id,
        evaluated_entity_revision=occ_now.entity_revision,
        evaluated_world_revision=proj.world_revision,
        candidate_result_ref=cand.candidate_result_ref,
        result_id=cand.result_id,
        result_payload_ref=cand.result_payload_ref,
        result_payload_hash=cand.result_payload_hash,
        observation_refs=(obs_id,),
    )
    prop_payload = OutcomeProposalRecordedPayload(
        outcome_proposal_id=prop_id,
        decision_proposal_id=f"decision:{prop_id}",
        change_id=change_id,
        occurrence_id=occurrence_id,
        evaluated_entity_revision=occ_now.entity_revision,
        evaluated_world_revision=proj.world_revision,
        trigger_ref=wake_event_ref,
        candidate_result_ref=cand.candidate_result_ref,
        proposed_result_id=cand.result_id,
        proposed_result_payload_ref=cand.result_payload_ref,
        proposed_result_payload_hash=cand.result_payload_hash,
        proposed_change_hash=change_hash,
        observation_refs=(obs_id,),
        evidence_refs=(ev_ref,),
        confidence_bp=10_000,
        expires_at=at + timedelta(hours=1),
    ).model_dump(mode="json")
    prop_ev = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=f"event:outcome-proposal:{occurrence_id}",
        world_id=ledger.world_id,
        event_type="OutcomeProposalRecorded",
        logical_time=at,
        created_at=at,
        actor="worker:test",
        source="test:wave-b1",
        trace_id=f"trace:prop:{occurrence_id}",
        causation_id=obs_ev.event_id,
        correlation_id=f"corr:prop:{occurrence_id}",
        idempotency_key=domain_idempotency_key(
            event_type="OutcomeProposalRecorded",
            world_id=ledger.world_id,
            payload=prop_payload,
        )
        or f"prop:{occurrence_id}",
        payload=prop_payload,
    )
    acc_id = f"acceptance:settle:{occurrence_id}"
    acc_payload = {
        "status": "accepted",
        "acceptance_id": acc_id,
        "proposal_id": prop_id,
        "evaluated_world_revision": proj.world_revision,
        "accepted_change_id": change_id,
        "accepted_change_hash": change_hash,
    }
    acc_ev = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=f"event:acceptance:{occurrence_id}",
        world_id=ledger.world_id,
        event_type="AcceptanceRecorded",
        logical_time=at,
        created_at=at,
        actor="worker:test",
        source="test:wave-b1",
        trace_id=f"trace:acc:{occurrence_id}",
        causation_id=prop_ev.event_id,
        correlation_id=f"corr:acc:{occurrence_id}",
        idempotency_key=domain_idempotency_key(
            event_type="AcceptanceRecorded",
            world_id=ledger.world_id,
            payload=acc_payload,
        )
        or f"acc:{occurrence_id}",
        payload=acc_payload,
    )
    settle_id = f"event:life-aftermath:settlement:{occurrence_id}"
    settle_payload = WorldOccurrenceSettledPayload(
        change_id=change_id,
        transition_id=f"transition:settle:{occurrence_id}",
        expected_entity_revision=occ_now.entity_revision,
        evidence_refs=(ev_ref,),
        policy_refs=("policy:outcome-v1",),
        acceptance_id=acc_id,
        evaluated_world_revision=proj.world_revision,
        accepted_change_hash=change_hash,
        occurrence_id=occurrence_id,
        outcome_proposal_id=prop_id,
        candidate_result_ref=cand.candidate_result_ref,
        result_id=cand.result_id,
        observation_refs=(obs_id,),
        result_payload_ref=cand.result_payload_ref,
        result_payload_hash=cand.result_payload_hash,
        settled_at=at,
    ).model_dump(mode="json")
    settle_ev = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=settle_id,
        world_id=ledger.world_id,
        event_type="WorldOccurrenceSettled",
        logical_time=at,
        created_at=at,
        actor="worker:test",
        source="test:wave-b1",
        trace_id=f"trace:settle:{occurrence_id}",
        causation_id=acc_ev.event_id,
        correlation_id=f"corr:settle:{occurrence_id}",
        idempotency_key=domain_idempotency_key(
            event_type="WorldOccurrenceSettled",
            world_id=ledger.world_id,
            payload=settle_payload,
        )
        or f"settle:{occurrence_id}",
        payload=settle_payload,
    )
    _commit_at_head(ledger, (prop_ev, acc_ev, settle_ev))
    return settle_id


class _NoOpNpcModel:
    model = "fake-npc-actor"

    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []

    async def complete(self, messages: list[dict[str, str]], *, temperature: float = 0.2) -> str:
        return await self.complete_json(messages, temperature=temperature)

    async def complete_json(self, messages: list[dict[str, str]], *, temperature: float = 0.2) -> str:
        payload = json.loads(messages[1]["content"])
        self.calls.append(payload)
        npc_ref = payload["authority"]["selected_npc_ref"]
        source_refs = payload["authority"]["input_event_refs"][:1]
        return json.dumps(
            {
                "decision": "no_op",
                "npc_ref": npc_ref,
                "impulse_summary": "先把排期表理清再决定明天要不要再找她聊。",
                "inner_state_summary": "刚把分工摊开说完，心里还有点别扭，但决定先按表把自己的活做完。",
                "source_refs": source_refs,
                "relationship_to_protagonist": {
                    "closeness_bp": 3200,
                    "trust_bp": 3100,
                    "reliability_bp": 3400,
                    "repair_confidence_bp": 3200,
                    "mutuality_bp": 2900,
                    "respect_bp": 3300,
                    "tension_bp": 450,
                    "friction_bp": 400,
                },
                "current_goal_summaries": ["把周一分工排期落实下来"],
                "proposal": None,
            },
            ensure_ascii=False,
        )


@pytest.mark.asyncio
async def test_npc_ecology_advances_state_on_sqlite_enforces_deliberation_weekly_cap_and_filters_unclosed(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "wave_b1_npc.sqlite"
    ledger = SQLiteWorldLedger(path=db_path, world_id=WORLD_ID)
    store = InMemoryImmutableLifeContentStore()
    coordinator = OccurrenceContentCoordinator(ledger=ledger, store=store)
    try:
        t0 = NOW - timedelta(days=3)
        w0 = _advance_clock(ledger, at=t0, tick_id="t0")
        _register_npc(
            ledger,
            store,
            npc_id="roommate-lin",
            stable_identity_ref="reviewed-person:lin-wan",
            descriptor_text="林晚，知知的室友。",
            at=t0,
            wake_event_ref=w0,
        )
        # Register an active NPC with NO content blob (mirrors the 5 unclosed epoch-1 NPCs in epoch2)
        _register_npc(
            ledger,
            None,
            npc_id="open-life-npc:unclosed-orphan",
            stable_identity_ref="content:missing-blob:orphan",
            descriptor_text=None,
            at=t0,
            wake_event_ref=w0,
        )
        # Also register a second source-closed NPC who was NOT in the recent beat
        _register_npc(
            ledger,
            store,
            npc_id="literature-fan",
            stable_identity_ref="reviewed-person:fan-yuan",
            descriptor_text="范予安，文学社朋友。",
            at=t0,
            wake_event_ref=w0,
        )

        t1 = NOW - timedelta(hours=2)
        w1 = _advance_clock(ledger, at=t1, tick_id="t1")
        _commit_and_settle_occurrence(
            ledger,
            coordinator,
            occurrence_id="occurrence:lin-beat-1",
            participant_refs=(PROTAGONIST, "npc:roommate-lin"),
            text=json.dumps(
                {
                    "contract": "world-consequence.2",
                    "environment_text": "林晚把联名分工表摊在桌上，说盯场摊位下周再核一遍。",
                },
                ensure_ascii=False,
            ),
            at=t1,
            wake_event_ref=w1,
        )

        t2 = NOW
        w2 = _advance_clock(ledger, at=t2, tick_id="t2")

        actor_model = _NoOpNpcModel()
        eco = NpcEcology(
            ledger=ledger,
            content_store=store,
            occurrence_content=coordinator,
            actor_model=actor_model,
            world_author=actor_model,
            protagonist_actor_ref=PROTAGONIST,
            weekly_actor_decision_cap=1,
        )

        proj_before = ledger.project()
        views_before = npc_identity_views(proj_before, content_store=store)
        health_before = npc_ecology_health_snapshot(
            projection=proj_before,
            ledger=ledger,
            identity_views=views_before,
            protagonist_actor_ref=PROTAGONIST,
        )
        assert health_before["active_npc_count"] == 3
        assert health_before["source_closed_active_npc_count"] == 2
        assert health_before["unclosed_active_npc_count"] == 1
        assert health_before["state_stalled"] is True
        assert "npc_ecology_state_stalled" in health_before["warning_reasons"]

        # Must detect actionable stimulus and prioritize the participating source-closed NPC
        assert eco.has_stimulus(projection=proj_before) is True
        res = await eco.advance_once(wake_event_ref=w2, trace_id="tr:1", correlation_id="co:1")
        assert res.status == "state_advanced"
        assert res.npc_ref == "npc:roommate-lin"
        assert len(actor_model.calls) == 1

        # Verify ongoing_continuity was supplied to the NPC actor prompt
        profile = actor_model.calls[0]["npc_actor_profile"]
        assert isinstance(profile, dict)
        continuity = profile["ongoing_continuity"]
        assert len(continuity["recent_observable_beats"]) == 1
        assert "联名分工表" in continuity["recent_observable_beats"][0]["summary"]

        # Verify ModelResultRecorded (RevisionClass.DELIBERATION) IS now counted accurately!
        proj_after = ledger.project()
        assert not any(
            ref.event_type == "ModelResultRecorded"
            for ref in proj_after.committed_world_event_refs
        )
        assert (
            count_npc_actor_model_calls(
                projection=proj_after,
                ledger=ledger,
                logical_time=t2,
            )
            == 1
        )
        assert npc_weekly_actor_cap_exceeded(
            projection=proj_after,
            ledger=ledger,
            logical_time=t2,
            weekly_cap=1,
        ) is True

        # Weekly cap reached -> has_stimulus MUST return False (never starve WorldOutlook!)
        t3 = NOW + timedelta(minutes=30)
        w3 = _advance_clock(ledger, at=t3, tick_id="t3")
        _commit_and_settle_occurrence(
            ledger,
            coordinator,
            occurrence_id="occurrence:lin-beat-2",
            participant_refs=(PROTAGONIST, "npc:roommate-lin"),
            text="林晚发来更新后的排期截图。",
            at=t3,
            wake_event_ref=w3,
        )
        t4 = NOW + timedelta(hours=1)
        w4 = _advance_clock(ledger, at=t4, tick_id="t4")
        proj_capped = ledger.project()
        assert eco.has_stimulus(projection=proj_capped) is False
        capped_res = await eco.advance_once(wake_event_ref=w4, trace_id="tr:2", correlation_id="co:2")
        assert capped_res.status == "no_op"
        assert capped_res.reason_code == "npc_ecology.weekly_decision_cap_exceeded"
        assert len(actor_model.calls) == 1

        # Health snapshot now shows weekly call count=1 and NOT stalled
        views_after = npc_identity_views(proj_capped, content_store=store)
        health_after = npc_ecology_health_snapshot(
            projection=proj_capped,
            ledger=ledger,
            identity_views=views_after,
            protagonist_actor_ref=PROTAGONIST,
        )
        assert health_after["evolved_npc_count"] == 1
        assert health_after["weekly_actor_call_count"] == 1
        assert health_after["state_stalled"] is False

        # Cold replay determinism check
        replayed = SQLiteWorldLedger(path=db_path, world_id=WORLD_ID)
        try:
            assert replayed.project().npcs == ledger.project().npcs
        finally:
            replayed.close()
    finally:
        ledger.close()


class _FakeTriggerStore:
    def __init__(self) -> None:
        self.completed: list[tuple[str, str]] = []

    async def claim_or_join(
        self, *, key: LifeEcologyRunKey, trace_id: str, correlation_id: str
    ) -> LifeEcologyRunClaim:
        return LifeEcologyRunClaim(
            state="owned",
            trigger_id=f"trigger:{key.wake_event_ref}",
        )

    async def complete(self, *, key: LifeEcologyRunKey, trigger_id: str, outcome: str, **kwargs) -> None:
        self.completed.append((trigger_id, outcome))

    async def fail_safe(self, *, key: LifeEcologyRunKey, trigger_id: str) -> None:
        self.completed.append((trigger_id, "failed_safe"))


class _FakeOutlook:
    def __init__(self, *, ready_nodes: list[dict[str, object]], exec_status: str = "no_op") -> None:
        self._ready_nodes = ready_nodes
        self._exec_status = exec_status
        self.executed: list[str] = []
        self.reconciled = 0

    def reconcile_accepted_offers(self, *, wake_event_ref: str) -> int:
        self.reconciled += 1
        return 0

    def advance_prepaid_npcs(self, *, wake_event_ref: str) -> None:
        return None

    def ready(self) -> list[dict[str, object]]:
        return list(self._ready_nodes)

    def execute_offer(self, node: dict[str, object], *, wake_event_ref: str):
        self.executed.append(str(node["opportunity_id"]))
        return SimpleNamespace(status=self._exec_status)

    def record_failure(self, exc: BaseException) -> None:
        return None


class _FakeNpcFollowup:
    def __init__(self, *, has_stimulus: bool = True, has_due_work: bool = False) -> None:
        self._has_stimulus = has_stimulus
        self._has_due_work = has_due_work
        self.calls: list[str] = []

    def has_due_work(self, *, projection: object) -> bool:
        return self._has_due_work

    def has_stimulus(self, *, projection: object) -> bool:
        return self._has_stimulus

    async def advance_once(self, *, wake_event_ref: str, trace_id: str, correlation_id: str):
        self.calls.append(wake_event_ref)
        return SimpleNamespace(status="state_advanced", reason_code="npc_ecology.npc_chose_no_occurrence")


class _FakeLifeDevFollowup:
    async def advance_once(self, *, wake_event_ref: str, trace_id: str, correlation_id: str):
        return SimpleNamespace(status="no_op")

    def discretionary_consequence_cooldown_active(self, projection: object) -> bool:
        return True


class _FakeMediaFollowup:
    def drain_once(
        self,
        *,
        wake_event_ref: str,
        logical_time: datetime,
        actor: str,
        trace_id: str,
        correlation_id: str,
    ):
        return SimpleNamespace(status="idle")


@pytest.mark.asyncio
async def test_life_ecology_runtime_runs_npc_ecology_alongside_world_outlook_without_starvation(
    tmp_path: Path,
) -> None:
    ledger = SQLiteWorldLedger(path=tmp_path / "coexist.sqlite", world_id=WORLD_ID)
    try:
        w1 = _advance_clock(ledger, at=NOW, tick_id="coexist-1")
        # Case 1: WorldOutlook is active with NO ready offer; NpcEcology MUST run!
        outlook_idle = _FakeOutlook(ready_nodes=[])
        npc_followup = _FakeNpcFollowup(has_stimulus=True)
        runtime_idle = LifeEcologyRuntime(
            ledger=ledger,
            trigger_store=_FakeTriggerStore(),
            media_followup=_FakeMediaFollowup(),
            life_development_followup=_FakeLifeDevFollowup(),
            npc_initiative_followup=npc_followup,
            availability=LifeEcologyAvailability(state="installed_and_active"),
            world_outlook=outlook_idle,
        )
        res1 = await runtime_idle.advance_once(wake_event_ref=w1, trace_id="t1", correlation_id="c1")
        assert res1.npc_initiative_followup_status == "state_advanced"
        assert npc_followup.calls == [w1]

        # Case 2: WorldOutlook HAS a ready prepaid offer AND npc_has_stimulus=True:
        # WorldOutlook prepaid offer MUST NOT be starved by npc_has_stimulus,
        # and when prepaid commits an occurrence, NpcEcology defers to the next wake.
        w2 = _advance_clock(ledger, at=NOW + timedelta(minutes=10), tick_id="coexist-2")
        outlook_ready = _FakeOutlook(
            ready_nodes=[{"opportunity_id": "opp:1", "opens_at": NOW.isoformat()}],
            exec_status="occurrence_committed",
        )
        npc_followup_2 = _FakeNpcFollowup(has_stimulus=True)
        runtime_ready = LifeEcologyRuntime(
            ledger=ledger,
            trigger_store=_FakeTriggerStore(),
            media_followup=_FakeMediaFollowup(),
            life_development_followup=_FakeLifeDevFollowup(),
            npc_initiative_followup=npc_followup_2,
            availability=LifeEcologyAvailability(state="installed_and_active"),
            world_outlook=outlook_ready,
        )
        res2 = await runtime_ready.advance_once(wake_event_ref=w2, trace_id="t2", correlation_id="c2")
        assert outlook_ready.executed == ["opp:1"]
        assert res2.prepaid_outlook_followup_status == "occurrence_committed"
        assert npc_followup_2.calls == []
    finally:
        ledger.close()


def test_production_turn_application_wires_npc_ecology_when_world_outlook_enabled(
    tmp_path: Path,
) -> None:
    class _DummyModel:
        model = "fake-bg"

        async def complete(self, messages, *, temperature=0.2):
            return "{}"

        async def complete_json(self, messages, *, temperature=0.2):
            return "{}"

    class _DummyRouter:
        def route_for(self, *args, **kwargs):
            return SimpleNamespace(tier="thinking", reason_code="test", router_version="test.1")

    class _DummyIdentities:
        def resolve(self, *args, **kwargs):
            return None

    class _DummyTransport:
        provider = "platform:test"

        async def send(self, *args, **kwargs):
            raise AssertionError("not called")

        async def lookup(self, *args, **kwargs):
            return None

    class _DummyInboundAuthor:
        async def propose(self, _request):
            return SimpleNamespace(model_id="test-main", model_version="test.1", raw_proposal={})

    cfg = WorldV2TurnApplicationConfig(
        world_id="world:b1-wiring",
        companion_actor_ref=PROTAGONIST,
        reply_target="qq:c2c:test",
        action_pump_owner="pump:test",
        counterpart_actor_ref=COUNTERPART,
        world_outlook_enabled=True,
        npc_ecology_enabled=True,
        life_ecology=LifeEcologyComposition.production_v1(),
    )
    app = build_sqlite_world_v2_turn_application(
        path=tmp_path / "wiring.sqlite",
        config=cfg,
        identities=_DummyIdentities(),
        router=_DummyRouter(),
        character_interior=compose_fixture_character_interior(
            inbound_author=_DummyInboundAuthor(),
        ),
        transport=_DummyTransport(),
        now=NOW,
        life_world_author_model=_DummyModel(),
        npc_actor_model=_DummyModel(),
        warm_semantic_recall=False,
    )
    try:
        ecology = app._life_ecology  # noqa: SLF001
        assert ecology is not None
        assert ecology._world_outlook is not None  # noqa: SLF001
        assert ecology._npc_initiative_followup is not None  # noqa: SLF001
        assert isinstance(ecology._npc_initiative_followup, NpcEcology)  # noqa: SLF001
    finally:
        app.close()


def _make_rich_projection(
    store: InMemoryImmutableLifeContentStore,
    *,
    companion_texts: tuple[str, ...] = (),
    disclosed_refs: tuple[str, ...] = (),
) -> SimpleNamespace:
    def _put(ref: str, text: str, kind: str = "outcome_candidate") -> str:
        h = life_content_payload_hash(text)
        store.put_if_absent(
            StoredLifeContent(
                content_ref=ref,
                content_kind=kind,
                content_payload_hash=h,
                text=text,
            )
        )
        return h

    _put("reviewed-person:lin-wan", "林晚，知知的室友。", "provisional_npc_introduction")
    _put("reviewed-person:fan-yuan", "范予安，文学社朋友。", "provisional_npc_introduction")

    # 1. Protagonist-observable personal occurrence (nested JSON world-consequence -> npc_statement)
    lin_personal_json = json.dumps(
        {
            "contract": "world-consequence.2",
            "environment_text": json.dumps(
                {
                    "kind": "npc_statement",
                    "speaker_ref": "npc:roommate-lin",
                    "utterance": "林晚把分工表拍在桌上说「考试周前那个周末盯场谁也别甩锅」。",
                },
                ensure_ascii=False,
            ),
        },
        ensure_ascii=False,
    )
    h_lin_p = _put("content:occ:lin-personal", lin_personal_json)

    # 2. Protagonist-observable private occurrence (keep_private_from_counterpart=True)
    h_lin_priv = _put(
        "content:occ:lin-private",
        "寝室关灯后林晚小声说起她家里最近欠债的难处，叮嘱知栀别对外说。",
    )

    # 3. Withheld occurrence (MUST NEVER LEAK ANYWHERE)
    h_lin_withhold = _put(
        "content:occ:lin-withhold",
        "绝密撤回条目SECRET_WITHHOLD_MARKER绝不可泄露。",
    )

    # 4. Off-screen NPC-only occurrence (protagonist did NOT participate -> MUST NEVER LEAK)
    h_offscreen = _put(
        "content:occ:fan-offscreen",
        "范予安独自在操场偷偷写日记OFFSCREEN_SECRET_MARKER。",
    )

    # 5. Protagonist-observable personal occurrence with Fan Yuan (for testing disclosed vs unshared)
    h_fan_p = _put(
        "content:occ:fan-personal",
        "范予安在文学社群里说月底周六旧书市场刚腾出摊位，问大家要不要去淘旧书。",
    )

    # 6. NPC private inner state (MUST NEVER LEAK to protagonist hooks/disclosure)
    h_lin_inner = _put(
        "content:npc:lin-inner",
        "NPC私有内心独白PRIVATE_MONOLOGUE_MARKER。",
        "npc_inner_state",
    )

    npcs = (
        NpcProjection(
            npc_id="roommate-lin",
            entity_revision=3,
            status="active",
            privacy_class="personal",
            stable_identity_ref="reviewed-person:lin-wan",
            current_location_ref="location:ecnu-dorm-room",
            registration_event_ref="event:reg:lin",
            subjective_state=NpcSubjectiveState(
                subject_ref=PROTAGONIST,
                inner_state_content_ref="content:npc:lin-inner",
                inner_state_payload_hash=h_lin_inner,
                relationship_to_subject=NpcSocialVariables(
                    closeness_bp=3000,
                    trust_bp=3000,
                    reliability_bp=3200,
                    repair_confidence_bp=3000,
                    mutuality_bp=2600,
                    respect_bp=3100,
                    tension_bp=700,
                    friction_bp=600,
                ),
                source_event_refs=("event:life-aftermath:settlement:occurrence:lin-personal",),
                evolved_at=NOW - timedelta(hours=5),
            ),
        ),
        NpcProjection(
            npc_id="literature-fan",
            entity_revision=2,
            status="active",
            privacy_class="personal",
            stable_identity_ref="reviewed-person:fan-yuan",
            current_location_ref="location:ecnu-library",
            registration_event_ref="event:reg:fan",
        ),
    )

    occurrences = (
        WorldOccurrenceProjection(
            occurrence_id="occurrence:lin-personal",
            entity_revision=3,
            trigger_ref="trigger:1",
            participant_refs=(PROTAGONIST, "npc:roommate-lin"),
            location_ref="location:ecnu-dorm-room",
            time_window=DueWindow(opens_at=NOW - timedelta(days=2), closes_at=NOW - timedelta(days=2) + timedelta(minutes=30)),
            candidate_outcome_refs=("cand:lin-p",),
            candidate_outcomes=(
                OutcomeCandidateDescriptor(
                    candidate_result_ref="cand:lin-p",
                    result_id="res:lin-p",
                    result_payload_ref="content:occ:lin-personal",
                    result_payload_hash=h_lin_p,
                    privacy_class="personal",
                    content_ref="content:occ:lin-personal",
                    content_payload_hash=h_lin_p,
                ),
            ),
            settled_outcome_ref="cand:lin-p",
            visibility="personal",
            status="settled",
            settled_at=NOW - timedelta(days=2),
            result_id="res:lin-p",
            settlement_event_ref="event:life-aftermath:settlement:occurrence:lin-personal",
        ),
        WorldOccurrenceProjection(
            occurrence_id="occurrence:lin-private",
            entity_revision=3,
            trigger_ref="trigger:2",
            participant_refs=(PROTAGONIST, "npc:roommate-lin"),
            location_ref="location:ecnu-dorm-room",
            time_window=DueWindow(opens_at=NOW - timedelta(days=1), closes_at=NOW - timedelta(days=1) + timedelta(minutes=30)),
            candidate_outcome_refs=("cand:lin-priv",),
            candidate_outcomes=(
                OutcomeCandidateDescriptor(
                    candidate_result_ref="cand:lin-priv",
                    result_id="res:lin-priv",
                    result_payload_ref="content:occ:lin-private",
                    result_payload_hash=h_lin_priv,
                    privacy_class="private",
                    content_ref="content:occ:lin-private",
                    content_payload_hash=h_lin_priv,
                ),
            ),
            settled_outcome_ref="cand:lin-priv",
            visibility="private",
            status="settled",
            settled_at=NOW - timedelta(days=1),
            result_id="res:lin-priv",
            settlement_event_ref="event:life-aftermath:settlement:occurrence:lin-private",
        ),
        WorldOccurrenceProjection(
            occurrence_id="occurrence:lin-withhold",
            entity_revision=3,
            trigger_ref="trigger:3",
            participant_refs=(PROTAGONIST, "npc:roommate-lin"),
            location_ref="location:ecnu-dorm-room",
            time_window=DueWindow(opens_at=NOW - timedelta(hours=3), closes_at=NOW - timedelta(hours=2)),
            candidate_outcome_refs=("cand:lin-w",),
            candidate_outcomes=(
                OutcomeCandidateDescriptor(
                    candidate_result_ref="cand:lin-w",
                    result_id="res:lin-w",
                    result_payload_ref="content:occ:lin-withhold",
                    result_payload_hash=h_lin_withhold,
                    privacy_class="withhold",
                    content_ref="content:occ:lin-withhold",
                    content_payload_hash=h_lin_withhold,
                ),
            ),
            settled_outcome_ref="cand:lin-w",
            visibility="personal",
            status="settled",
            settled_at=NOW - timedelta(hours=3),
            result_id="res:lin-w",
            settlement_event_ref="event:life-aftermath:settlement:occurrence:lin-withhold",
        ),
        WorldOccurrenceProjection(
            occurrence_id="occurrence:fan-offscreen",
            entity_revision=3,
            trigger_ref="trigger:4",
            participant_refs=("npc:literature-fan",),  # protagonist NOT present!
            location_ref="location:ecnu-playground",
            time_window=DueWindow(opens_at=NOW - timedelta(hours=4), closes_at=NOW - timedelta(hours=3)),
            candidate_outcome_refs=("cand:off",),
            candidate_outcomes=(
                OutcomeCandidateDescriptor(
                    candidate_result_ref="cand:off",
                    result_id="res:off",
                    result_payload_ref="content:occ:fan-offscreen",
                    result_payload_hash=h_offscreen,
                    privacy_class="shareable",
                    content_ref="content:occ:fan-offscreen",
                    content_payload_hash=h_offscreen,
                ),
            ),
            settled_outcome_ref="cand:off",
            visibility="shareable",
            status="settled",
            settled_at=NOW - timedelta(hours=4),
            result_id="res:off",
            settlement_event_ref="event:life-aftermath:settlement:occurrence:fan-offscreen",
        ),
        WorldOccurrenceProjection(
            occurrence_id="occurrence:fan-personal",
            entity_revision=3,
            trigger_ref="trigger:5",
            participant_refs=(PROTAGONIST, "npc:literature-fan"),
            location_ref="location:ecnu-library",
            time_window=DueWindow(opens_at=NOW - timedelta(hours=6), closes_at=NOW - timedelta(hours=5)),
            candidate_outcome_refs=("cand:fan-p",),
            candidate_outcomes=(
                OutcomeCandidateDescriptor(
                    candidate_result_ref="cand:fan-p",
                    result_id="res:fan-p",
                    result_payload_ref="content:occ:fan-personal",
                    result_payload_hash=h_fan_p,
                    privacy_class="personal",
                    content_ref="content:occ:fan-personal",
                    content_payload_hash=h_fan_p,
                ),
            ),
            settled_outcome_ref="cand:fan-p",
            visibility="personal",
            status="settled",
            settled_at=NOW - timedelta(hours=6),
            result_id="res:fan-p",
            settlement_event_ref="event:life-aftermath:settlement:occurrence:fan-personal",
        ),
    )

    rel_states = (
        RelationshipStateProjection(
            relationship_id="rel:npc:roommate-lin",
            subject_ref="npc:roommate-lin",
            entity_revision=3,
            stage="acquaintance",
            variables=RelationshipVariablesProjection(
                closeness_bp=150,
                trust_bp=260,
                reliability_bp=260,
                repair_confidence_bp=680,
                mutuality_bp=150,
                respect_bp=130,
            ),
            hysteresis=RelationshipHysteresisProjection(),
            policy_version="relationship-policy.1",
            policy_digest="a" * 64,
            last_adjusted_at=NOW - timedelta(hours=2),
            origin=RelationshipStateOrigin(
                change_id="ch:rel:lin:3",
                transition_id="tr:rel:lin:3",
                accepted_event_ref="event:rel:lin:3",
                policy_refs=("policy:relationship-v1",),
            ),
        ),
        RelationshipStateProjection(
            relationship_id="rel:npc:literature-fan",
            subject_ref="npc:literature-fan",
            entity_revision=1,
            stage="acquaintance",
            variables=RelationshipVariablesProjection(
                closeness_bp=120,
                trust_bp=180,
                reliability_bp=140,
                repair_confidence_bp=200,
                mutuality_bp=110,
                respect_bp=160,
            ),
            hysteresis=RelationshipHysteresisProjection(),
            policy_version="relationship-policy.1",
            policy_digest="a" * 64,
            last_adjusted_at=NOW - timedelta(hours=7),
            origin=RelationshipStateOrigin(
                change_id="ch:rel:fan:1",
                transition_id="tr:rel:fan:1",
                accepted_event_ref="event:rel:fan:1",
                policy_refs=("policy:relationship-v1",),
            ),
        ),
    )

    rel_adjs = (
        RelationshipAdjustmentProjection(
            adjustment_id="adj:lin:1",
            subject_ref="npc:roommate-lin",
            relationship_revision=2,
            operation="adjust",
            persistence="durable",
            signal_refs=("sig:1",),
            proposed_deltas=RelationshipVariableDeltas(closeness_bp=-60, trust_bp=-80, respect_bp=-100),
            accepted_deltas=RelationshipVariableDeltas(closeness_bp=-60, trust_bp=-80, respect_bp=-100),
            variables_before=RelationshipVariablesProjection(closeness_bp=190, trust_bp=300, reliability_bp=230, repair_confidence_bp=640, mutuality_bp=140, respect_bp=180),
            variables_after=RelationshipVariablesProjection(closeness_bp=130, trust_bp=220, reliability_bp=230, repair_confidence_bp=640, mutuality_bp=110, respect_bp=80),
            stage_before="acquaintance",
            stage_after="acquaintance",
            hysteresis_before=RelationshipHysteresisProjection(),
            hysteresis_after=RelationshipHysteresisProjection(),
            confidence_bp=7000,
            rationale_code="擅自把最累的盯场排给我，心里堵得慌。",
            policy_version="relationship-policy.1",
            policy_digest="a" * 64,
            adjusted_at=NOW - timedelta(days=2),
        ),
        RelationshipAdjustmentProjection(
            adjustment_id="adj:lin:2",
            subject_ref="npc:roommate-lin",
            relationship_revision=3,
            operation="adjust",
            persistence="session",
            signal_refs=("sig:2",),
            proposed_deltas=RelationshipVariableDeltas(closeness_bp=20, trust_bp=40, respect_bp=50, mutuality_bp=40),
            accepted_deltas=RelationshipVariableDeltas(closeness_bp=20, trust_bp=40, respect_bp=50, mutuality_bp=40),
            variables_before=RelationshipVariablesProjection(closeness_bp=130, trust_bp=220, reliability_bp=230, repair_confidence_bp=640, mutuality_bp=110, respect_bp=80),
            variables_after=RelationshipVariablesProjection(closeness_bp=150, trust_bp=260, reliability_bp=260, repair_confidence_bp=680, mutuality_bp=150, respect_bp=130),
            stage_before="acquaintance",
            stage_after="acquaintance",
            hysteresis_before=RelationshipHysteresisProjection(),
            hysteresis_after=RelationshipHysteresisProjection(),
            confidence_bp=6800,
            rationale_code="肯摊开说清比背着压人强，剩下的看周一排期落不落实。",
            policy_version="relationship-policy.1",
            policy_digest="a" * 64,
            adjusted_at=NOW - timedelta(hours=2),
        ),
        RelationshipAdjustmentProjection(
            adjustment_id="adj:fan:1",
            subject_ref="npc:literature-fan",
            relationship_revision=1,
            operation="adjust",
            persistence="session",
            signal_refs=("sig:3",),
            proposed_deltas=RelationshipVariableDeltas(closeness_bp=30, trust_bp=40, respect_bp=30),
            accepted_deltas=RelationshipVariableDeltas(closeness_bp=30, trust_bp=40, respect_bp=30),
            variables_before=RelationshipVariablesProjection(),
            variables_after=RelationshipVariablesProjection(closeness_bp=120, trust_bp=180, reliability_bp=140, repair_confidence_bp=200, mutuality_bp=110, respect_bp=160),
            stage_before="stranger",
            stage_after="acquaintance",
            hysteresis_before=RelationshipHysteresisProjection(),
            hysteresis_after=RelationshipHysteresisProjection(),
            confidence_bp=6500,
            rationale_code="说话很有分寸，挺让人放心的。",
            policy_version="relationship-policy.1",
            policy_digest="a" * 64,
            adjusted_at=NOW - timedelta(hours=7),
        ),
    )

    h_fact_user = _put("content:fact:user-exam", "Geoff 下周三下午三点开题答辩。")
    h_fact_priv = _put("content:fact:self-diary", "我偷偷藏了一张旧车票在诗集里。")
    h_fact_withhold = _put("content:fact:withhold", "WITHHOLD_FACT_SECRET_MARKER")
    ev_anchor = EvidenceRef(
        ref_id="obs:1",
        evidence_type="observed_message",
        claim_purpose="current_fact",
        source_world_revision=10,
        immutable_hash="b" * 64,
    )
    def _make_fact(
        *,
        fact_id: str,
        accepted_event_ref: str,
        subject_ref: str,
        predicate_code: str,
        value_ref: str,
        value_hash: str,
        binding: FactAssertionBinding,
        privacy_class: str,
        at: datetime,
    ) -> FactProjection:
        conflict_key = fact_conflict_key(subject_ref=subject_ref, predicate_code=predicate_code)
        policy_refs = ("policy:fact-commit.2",)
        return FactProjection(
            fact_id=fact_id,
            entity_revision=1,
            semantic_fingerprint=fact_semantic_fingerprint(
                subject_ref=subject_ref,
                predicate_code=predicate_code,
                cardinality="single",
                conflict_key=conflict_key,
                value_hash=value_hash,
                assertion_binding=binding,
                anchor_evidence_refs=(ev_anchor,),
                policy_refs=policy_refs,
            ),
            committed_at=at,
            updated_at=at,
            origin=FactOrigin(
                change_id=f"ch:{fact_id}",
                transition_id=f"tr:{fact_id}",
                accepted_event_ref=accepted_event_ref,
                policy_refs=policy_refs,
            ),
            values=FactValues(
                subject_ref=subject_ref,
                predicate_code=predicate_code,
                cardinality="single",
                conflict_key=conflict_key,
                value_ref=value_ref,
                value_hash=value_hash,
                assertion_binding=binding,
                anchor_evidence_refs=(ev_anchor,),
                source_evidence_refs=(ev_anchor,),
                confidence_bp=9000,
                privacy_class=privacy_class,  # type: ignore[arg-type]
                status="active",
            ),
        )

    facts = (
        _make_fact(
            fact_id="fact:user-exam",
            accepted_event_ref="event:fact:user-exam",
            subject_ref=COUNTERPART,
            predicate_code="schedule",
            value_ref="content:fact:user-exam",
            value_hash=h_fact_user,
            binding=FactAssertionBinding(
                source_kind="observed_message",
                source_ref="obs:1",
                asserted_subject_ref=COUNTERPART,
                actor_ref=COUNTERPART,
                channel="qq:c2c",
                payload_ref="payload:1",
                content_payload_hash=h_fact_user,
            ),
            privacy_class="personal",
            at=NOW - timedelta(days=1),
        ),
        _make_fact(
            fact_id="fact:self-private",
            accepted_event_ref="event:fact:self-private",
            subject_ref=PROTAGONIST,
            predicate_code="private_keepsake",
            value_ref="content:fact:self-diary",
            value_hash=h_fact_priv,
            binding=FactAssertionBinding(
                source_kind="operator_observation",
                source_ref="op:2",
                asserted_subject_ref=PROTAGONIST,
                content_payload_hash=h_fact_priv,
            ),
            privacy_class="private",
            at=NOW - timedelta(hours=12),
        ),
        _make_fact(
            fact_id="fact:withhold",
            accepted_event_ref="event:fact:withhold",
            subject_ref=PROTAGONIST,
            predicate_code="withheld",
            value_ref="content:fact:withhold",
            value_hash=h_fact_withhold,
            binding=FactAssertionBinding(
                source_kind="operator_observation",
                source_ref="op:3",
                asserted_subject_ref=PROTAGONIST,
                content_payload_hash=h_fact_withhold,
            ),
            privacy_class="withhold",
            at=NOW - timedelta(hours=10),
        ),
    )

    committed_refs = tuple(
        CommittedWorldEventRef(
            event_id=eid,
            event_type="WorldOccurrenceSettled" if "settlement" in eid else "RelationshipSlowVariableAdjusted",
            world_revision=idx + 1,
            logical_time=NOW - timedelta(hours=idx),
            payload_hash=f"{idx:064x}",
        )
        for idx, eid in enumerate(
            (
                "event:life-aftermath:settlement:occurrence:lin-personal",
                "event:life-aftermath:settlement:occurrence:lin-private",
                "event:life-aftermath:settlement:occurrence:lin-withhold",
                "event:life-aftermath:settlement:occurrence:fan-offscreen",
                "event:life-aftermath:settlement:occurrence:fan-personal",
                "event:rel:lin:3",
                "event:rel:fan:1",
            )
        )
    )

    receipts = []
    manifests = []
    audits = []
    for idx, text in enumerate(companion_texts):
        act_id = f"action:msg:{idx}"
        prop_id = f"proposal:expression:msg:{idx}"
        receipts.append(SimpleNamespace(action_id=act_id, observed_state="delivered"))
        manifests.append(
            SimpleNamespace(
                proposal_id=prop_id,
                acceptance_event_ref=f"event:acc:{idx}",
                beats=(SimpleNamespace(action_id=act_id, text=text, payload_ref=None),),
            )
        )
    if disclosed_refs:
        act_id = "action:disclosed:claim"
        prop_id = "proposal:expression:disclosed:claim"
        receipts.append(SimpleNamespace(action_id=act_id, observed_state="delivered"))
        manifests.append(
            SimpleNamespace(
                proposal_id=prop_id,
                acceptance_event_ref="event:acc:disclosed",
                beats=(SimpleNamespace(action_id=act_id, text="之前聊过这事", payload_ref=None),),
            )
        )
        canonical_json = json.dumps(
            {
                "world_claims": [
                    {
                        "claim_text": "之前聊过这事",
                        "scope": "world_fact",
                        "source_refs": list(disclosed_refs),
                    }
                ]
            },
            ensure_ascii=False,
        )
        audits.append(
            SimpleNamespace(
                proposal_id=prop_id,
                proposal_json=json.dumps(
                    {
                        "proposed_changes": [
                            {
                                "kind": "expression_plan_transition",
                                "payload": {"canonical_json": canonical_json},
                            }
                        ]
                    },
                    ensure_ascii=False,
                ),
            )
        )

    return SimpleNamespace(
        world_id=WORLD_ID,
        world_revision=100,
        deliberation_revision=50,
        ledger_sequence=150,
        logical_time=NOW,
        npcs=npcs,
        world_occurrences=occurrences,
        plans=(),
        external_perceptions=(),
        relationship_states=rel_states,
        relationship_adjustments=rel_adjs,
        facts=facts,
        committed_world_event_refs=committed_refs,
        execution_receipts=tuple(receipts),
        expression_plan_manifests=tuple(manifests),
        proposal_audits=tuple(audits),
        stored_message_payloads=(),
        minimal_reply_manifests=(),
    )


def test_serial_npc_drama_hooks_and_slow_trajectories_enforce_observability_and_privacy() -> None:
    store = InMemoryImmutableLifeContentStore()
    proj = _make_rich_projection(store)

    trajectories = protagonist_npc_slow_trajectories(
        proj,
        protagonist_actor_ref=PROTAGONIST,
        content_store=store,
    )
    traj_by_ref = {t.npc_ref: t for t in trajectories}
    assert set(traj_by_ref) == {"npc:literature-fan", "npc:roommate-lin"}

    lin_traj = traj_by_ref["npc:roommate-lin"]
    assert lin_traj.display_name == "林晚"
    assert lin_traj.trust_bp == 260
    assert lin_traj.warmth_bp == (150 + 150 + 130) // 3
    assert lin_traj.tension_bp == 240  # |-60| + |-80| + |-100|
    assert lin_traj.trend == "mixed_unresolved"
    assert lin_traj.recent_adjustment_count == 2
    assert lin_traj.recent_deltas["trust_bp"] == -40

    fan_traj = traj_by_ref["npc:literature-fan"]
    assert fan_traj.display_name == "范予安"
    assert fan_traj.trend == "warming"
    assert fan_traj.tension_bp == 0

    hooks = extract_observable_npc_drama_hooks(
        proj,
        protagonist_actor_ref=PROTAGONIST,
        content_store=store,
        limit=4,
    )
    # Deterministic replay check
    hooks_again = extract_observable_npc_drama_hooks(
        proj,
        protagonist_actor_ref=PROTAGONIST,
        content_store=store,
        limit=4,
    )
    assert hooks == hooks_again
    assert len(hooks) == 2

    all_hook_blob = json.dumps([h.model_dump(mode="json") for h in hooks], ensure_ascii=False)
    assert "SECRET_WITHHOLD_MARKER" not in all_hook_blob
    assert "OFFSCREEN_SECRET_MARKER" not in all_hook_blob
    assert "PRIVATE_MONOLOGUE_MARKER" not in all_hook_blob
    assert "「" not in all_hook_blob and "」" not in all_hook_blob
    assert all(h.privacy_class != "withhold" for h in hooks)

    # Advisories include both npc_relationships (ordered by recency) and npc_drama_hooks
    advs = npc_relationship_advisories(
        proj,
        protagonist_actor_ref=PROTAGONIST,
        content_store=store,
    )
    kinds = [a.kind for a in advs]
    assert kinds == ["npc_relationships", "npc_drama_hooks"]
    assert "林晚" in advs[1].candidates[0].value

    view = build_observable_npc_updates_view(
        proj,
        protagonist_actor_ref=PROTAGONIST,
        content_store=store,
    )
    assert len(view["npc_updates"]) == 2
    assert len(view["social_drama_hooks"]) == 2


def test_n09_disclosure_ledger_information_asymmetry_zero_leakage_and_zero_false_positives() -> None:
    store = InMemoryImmutableLifeContentStore()

    # Case A: Empty chat history -> ZERO false positives (neither Fan nor Lin marked counterpart_aware)
    proj_empty_chat = _make_rich_projection(store, companion_texts=())
    ledger_empty = compile_chat_disclosure_ledger(
        proj_empty_chat,
        content_store=store,
        protagonist_actor_ref=PROTAGONIST,
        counterpart_actor_ref=COUNTERPART,
    )
    unshared_refs = {u.npc_ref for u in ledger_empty.unshared_npc_updates}
    assert unshared_refs == {"npc:roommate-lin", "npc:literature-fan"}
    for u in ledger_empty.unshared_npc_updates:
        assert u.counterpart_aware is False
        assert u.keep_private_from_counterpart is False
        assert u.privacy_label in {"public", "shareable", "personal"}
        assert "{" not in u.summary  # nested npc_statement JSON cleanly unwrapped!
        assert "「" not in u.summary and "」" not in u.summary

    # Verify strict zero leakage across ALL annotations and asymmetry view
    all_ann_blob = json.dumps(
        [
            {
                "subject_ref": a.subject_ref,
                "source_ref": a.source_ref,
                "summary": a.summary,
                "privacy_label": a.privacy_label,
                "known_by_actors": list(a.known_by_actors),
                "counterpart_aware": a.counterpart_aware,
                "keep_private_from_counterpart": a.keep_private_from_counterpart,
            }
            for a in ledger_empty.subject_knowledge_annotations
        ],
        ensure_ascii=False,
    )
    assert "SECRET_WITHHOLD_MARKER" not in all_ann_blob
    assert "WITHHOLD_FACT_SECRET_MARKER" not in all_ann_blob
    assert "OFFSCREEN_SECRET_MARKER" not in all_ann_blob
    assert "PRIVATE_MONOLOGUE_MARKER" not in all_ann_blob
    assert all(a.privacy_label != "withhold" for a in ledger_empty.subject_knowledge_annotations)

    # Verify private records carry keep_private_from_counterpart=True and NEVER enter unshared_npc_updates
    ann_by_source = {a.source_ref: a for a in ledger_empty.subject_knowledge_annotations}
    lin_priv_ann = ann_by_source["event:life-aftermath:settlement:occurrence:lin-private"]
    assert lin_priv_ann.keep_private_from_counterpart is True
    assert lin_priv_ann.counterpart_aware is False
    assert lin_priv_ann.known_by_actors == (PROTAGONIST, "npc:roommate-lin")
    assert all("欠债" not in u.summary for u in ledger_empty.unshared_npc_updates)

    # Verify facts: counterpart-asserted fact is counterpart_aware=True; private self fact is keep_private=True
    user_fact_ann = ann_by_source["event:fact:user-exam"]
    assert user_fact_ann.counterpart_aware is True
    assert COUNTERPART in user_fact_ann.known_by_actors
    assert user_fact_ann.keep_private_from_counterpart is False

    self_priv_fact = ann_by_source["event:fact:self-private"]
    assert self_priv_fact.counterpart_aware is False
    assert self_priv_fact.keep_private_from_counterpart is True

    # Case B: Companion already told Geoff about Fan Yuan's old book market -> Fan Yuan excluded from unshared!
    proj_fan_shared = _make_rich_projection(
        store,
        companion_texts=("对了范予安在文学社群里说月底周六旧书市场腾出摊位了，问大家去不去淘旧书",),
    )
    ledger_fan_shared = compile_chat_disclosure_ledger(
        proj_fan_shared,
        content_store=store,
        protagonist_actor_ref=PROTAGONIST,
        counterpart_actor_ref=COUNTERPART,
    )
    assert [u.npc_ref for u in ledger_fan_shared.unshared_npc_updates] == ["npc:roommate-lin"]
    fan_ann = next(
        a
        for a in ledger_fan_shared.subject_knowledge_annotations
        if a.source_ref == "event:life-aftermath:settlement:occurrence:fan-personal"
    )
    assert fan_ann.counterpart_aware is True

    # Case C: Explicit world_claim ref disclosure also marks occurrence counterpart_aware=True
    proj_ref_disclosed = _make_rich_projection(
        store,
        disclosed_refs=("occurrence:lin-personal",),
    )
    ledger_ref_disclosed = compile_chat_disclosure_ledger(
        proj_ref_disclosed,
        content_store=store,
        protagonist_actor_ref=PROTAGONIST,
        counterpart_actor_ref=COUNTERPART,
    )
    assert [u.npc_ref for u in ledger_ref_disclosed.unshared_npc_updates] == ["npc:literature-fan"]

    # Asymmetry context view hides private prose inside private_subject_markers (metadata only!)
    view = build_npc_asymmetry_context_view(ledger_fan_shared)
    assert len(view["npc_updates"]) == 1
    assert view["npc_updates"][0]["npc_ref"] == "npc:roommate-lin"
    markers_blob = json.dumps(view["private_subject_markers"], ensure_ascii=False)
    assert "欠债" not in markers_blob
    assert "旧车票" not in markers_blob
    assert "keep_private_from_counterpart" in markers_blob


def test_walking_in_npc_drama_updates_compact_deduped_and_slim4_healthy() -> None:
    store = InMemoryImmutableLifeContentStore()
    proj = _make_rich_projection(
        store,
        companion_texts=("范予安在文学社群里说月底周六旧书市场腾出摊位了",),
    )
    ledger = compile_chat_disclosure_ledger(
        proj,
        content_store=store,
        protagonist_actor_ref=PROTAGONIST,
        counterpart_actor_ref=COUNTERPART,
    )
    view = build_npc_asymmetry_context_view(ledger)

    with chat_disclosure_ledger_scope(ledger):
        line = _walking_in_npc_drama_updates(companion_texts=ledger.all_companion_texts)
        assert line is not None
        assert line.startswith("身边熟人近期未聊起的新动静：")
        assert "林晚" in line
        assert "欠债" not in line
        assert "SECRET_WITHHOLD_MARKER" not in line
        assert "「" not in line and "」" not in line
        assert len(line) <= 140

        # Deduplicates when already rendered in recent_self_stories
        deduped = _walking_in_npc_drama_updates(
            already_rendered_text="林晚把分工表拍在桌上说考试周前那个周末盯场谁也别甩锅",
            companion_texts=ledger.all_companion_texts,
        )
        assert deduped is None

        # Passes slim4 context health audit with 0 violations
        audit = audit_slim4_context_health(
            {
                "inner_life_snapshot": {
                    "materials": {
                        "npc_updates": view["npc_updates"],
                    }
                },
                "context_window": {
                    "core_life_atlas": {
                        "social_drama_hooks": view["social_drama_hooks"],
                    }
                },
                "current_trigger_message": {
                    "current_inner_moment": line,
                },
            }
        )
        assert audit.violations == ()
        assert audit.legacy_corner_bracket_count == 0


def test_external_perception_and_shared_plans_surface_with_strict_privacy_boundaries() -> None:
    store = InMemoryImmutableLifeContentStore()
    proj = _make_rich_projection(store)
    ev_anchor = EvidenceRef(
        ref_id="event:plan:anchor",
        evidence_type="committed_world_event",
        claim_purpose="life_transition",
        source_world_revision=10,
        immutable_hash="c" * 64,
    )
    # 1. Shared planned activity with Fan Yuan (personal -> shareable in unshared updates)
    shared_plan = PlanStateProjection(
        plan_id="plan:fan-book-fair",
        activity_id="activity:fan-book-fair",
        entity_revision=1,
        activity_kind="周六一起去旧书市集看摊位",
        evidence_refs=(ev_anchor,),
        status="planned",
        importance_bp=5000,
        scheduled_window=DueWindow(opens_at=NOW + timedelta(days=1), closes_at=NOW + timedelta(days=1, hours=2)),
        participant_refs=(PROTAGONIST, "npc:literature-fan"),
        location_ref="location:ecnu-library",
        last_transitioned_at=NOW - timedelta(hours=1),
        privacy_class="personal",
        owner_actor_ref="npc:literature-fan",
    )
    # 2. Private plan with Lin Wan -> MUST stay keep_private_from_counterpart=True & NOT enter unshared_npc_updates
    private_plan = PlanStateProjection(
        plan_id="plan:lin-private-chat",
        activity_id="activity:lin-private-chat",
        entity_revision=1,
        activity_kind="PRIVATE_PLAN_SECRET_MARKER",
        evidence_refs=(ev_anchor,),
        status="active",
        importance_bp=6000,
        participant_refs=(PROTAGONIST, "npc:roommate-lin"),
        last_transitioned_at=NOW - timedelta(minutes=30),
        privacy_class="private",
        owner_actor_ref="npc:roommate-lin",
    )
    # 3. Accepted ExternalPerceptionRecorded referencing Fan Yuan (using real field encountered_world_time)
    accepted_perc = SimpleNamespace(
        actor_ref=PROTAGONIST,
        privacy_class="shareable",
        attended_context_refs=("npc:literature-fan",),
        accepted_event_ref="event:ext-perc:fan-prize",
        encountered_world_time=NOW - timedelta(minutes=45),
        subjective_summary="看到校刊官微发了范予安的散文入围校内征文复赛的通知。",
    )
    # 4. Stale ExternalPerceptionRecorded (>14d old) -> excluded by recency window
    stale_perc = SimpleNamespace(
        actor_ref=PROTAGONIST,
        privacy_class="shareable",
        attended_context_refs=("npc:literature-fan",),
        accepted_event_ref="event:ext-perc:fan-stale",
        encountered_world_time=NOW - timedelta(days=20),
        subjective_summary="STALE_PERCEPTION_SHOULD_NOT_SURFACE",
    )
    # 5. ExternalPerceptionRecorded observed by another actor (not protagonist) -> excluded
    other_actor_perc = SimpleNamespace(
        actor_ref="npc:roommate-lin",
        privacy_class="shareable",
        attended_context_refs=("npc:literature-fan",),
        accepted_event_ref="event:ext-perc:other-actor",
        encountered_world_time=NOW - timedelta(minutes=10),
        subjective_summary="OTHER_ACTOR_PERCEPTION_SECRET",
    )

    proj.plans = (shared_plan, private_plan)
    proj.external_perceptions = (accepted_perc, stale_perc, other_actor_perc)

    hooks = extract_observable_npc_drama_hooks(
        proj,
        protagonist_actor_ref=PROTAGONIST,
        content_store=store,
        limit=4,
    )
    fan_hook = next(h for h in hooks if h.npc_ref == "npc:literature-fan")
    assert fan_hook.arc_status == "active_shared_plan"
    assert "event:ext-perc:fan-prize" in fan_hook.observable_event_refs
    assert "入围校内征文复赛" in fan_hook.latest_beat_summary
    hooks_blob = json.dumps([h.model_dump(mode="json") for h in hooks], ensure_ascii=False)
    assert "STALE_PERCEPTION_SHOULD_NOT_SURFACE" not in hooks_blob
    assert "OTHER_ACTOR_PERCEPTION_SECRET" not in hooks_blob

    ledger = compile_chat_disclosure_ledger(
        proj,
        content_store=store,
        protagonist_actor_ref=PROTAGONIST,
        counterpart_actor_ref=COUNTERPART,
    )
    # Per-NPC freshness cap surfaces the newest unshared item for Fan Yuan (the 45m-old perception)
    unshared_sources = {u.source_ref for u in ledger.unshared_npc_updates}
    assert "event:ext-perc:fan-prize" in unshared_sources
    assert "plan:lin-private-chat" not in unshared_sources
    assert "event:ext-perc:fan-stale" not in unshared_sources
    assert "event:ext-perc:other-actor" not in unshared_sources
    assert all("PRIVATE_PLAN_SECRET_MARKER" not in u.summary for u in ledger.unshared_npc_updates)

    ann_by_source = {a.source_ref: a for a in ledger.subject_knowledge_annotations}
    priv_plan_ann = ann_by_source["plan:lin-private-chat"]
    assert priv_plan_ann.keep_private_from_counterpart is True
    assert priv_plan_ann.counterpart_aware is False
    shared_plan_ann = ann_by_source["plan:fan-book-fair"]
    assert shared_plan_ann.keep_private_from_counterpart is False
    assert shared_plan_ann.counterpart_aware is False
    assert shared_plan_ann.known_by_actors == (PROTAGONIST, "npc:literature-fan")
    perc_ann = ann_by_source["event:ext-perc:fan-prize"]
    assert perc_ann.counterpart_aware is False
    assert perc_ann.keep_private_from_counterpart is False
    # ExternalPerceptionRecorded is observed by protagonist only (do not assume NPC knows she read it)
    assert perc_ann.known_by_actors == (PROTAGONIST,)

    # Once the perception is disclosed, the shared plan surfaces as Fan Yuan's next unshared update
    proj_after_perc = _make_rich_projection(store, disclosed_refs=("event:ext-perc:fan-prize",))
    proj_after_perc.plans = (shared_plan, private_plan)
    proj_after_perc.external_perceptions = (accepted_perc,)
    ledger_after_perc = compile_chat_disclosure_ledger(
        proj_after_perc,
        content_store=store,
        protagonist_actor_ref=PROTAGONIST,
        counterpart_actor_ref=COUNTERPART,
    )
    assert "plan:fan-book-fair" in {u.source_ref for u in ledger_after_perc.unshared_npc_updates}
