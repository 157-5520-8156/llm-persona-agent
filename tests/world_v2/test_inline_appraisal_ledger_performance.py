"""Regression pins for the interaction-appraisal inline ledger hot path.

Production forensics (2026-07-20): the immediate-emotion inline phase spent
minutes per turn because ``observation_events_at`` re-verified its boundary
commit by replaying the whole ledger from genesis, and the affect rebase
re-read its audit cursor through another full-history replay.  These tests
pin the access *shape* through the ledger's own counters instead of wall
clocks, so they stay deterministic under load.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from companion_daemon.world_v2.clock_authority import append_clock_transition
from companion_daemon.world_v2.event_identity import domain_idempotency_key
from companion_daemon.world_v2.ledger import ObservationEventLocator
from companion_daemon.world_v2.reducers import ReducerState, reduce_event
from companion_daemon.world_v2.schemas import (
    CommittedWorldEventRef,
    Observation,
    ProjectionCursor,
    WorldEvent,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger


NOW = datetime(2026, 7, 20, 12, 0, tzinfo=UTC)
WORLD = "world:inline-appraisal-perf"


def _observation(marker: str) -> Observation:
    return Observation(
        schema_version="world-v2.1",
        observation_id=f"observation:perf:{marker}",
        world_id=WORLD,
        logical_time=NOW,
        created_at=NOW,
        trace_id=f"trace:perf:{marker}",
        causation_id=f"cause:perf:{marker}",
        correlation_id=f"correlation:perf:{marker}",
        source="perf-test",
        source_event_id=f"message:perf:{marker}",
        actor="user:perf",
        channel="test",
        payload_ref=f"payload:perf:{marker}",
        payload_hash="sha256:" + "a" * 64,
        text="小事一件。",
        received_at=NOW,
        reply_context={"target": "user:perf"},
    )


def _observation_event(observation: Observation) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=f"event:trigger:observation:{observation.source}:{observation.source_event_id}",
        world_id=WORLD,
        event_type="ObservationRecorded",
        logical_time=observation.logical_time,
        created_at=observation.created_at,
        actor=observation.actor,
        source=observation.source,
        trace_id=observation.trace_id,
        causation_id=observation.causation_id,
        correlation_id=observation.correlation_id,
        idempotency_key=domain_idempotency_key(
            event_type="ObservationRecorded",
            world_id=WORLD,
            payload=observation.model_dump(mode="json"),
        )
        or f"observation:{observation.source}:{observation.source_event_id}",
        payload=observation.model_dump(mode="json"),
    )


def _plain_event(event_id: str, observation_id: str) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=WORLD,
        event_type="ObservationRecorded",
        logical_time=NOW,
        created_at=NOW,
        actor="system:test",
        source="perf-test",
        trace_id=f"trace:{event_id}",
        causation_id=f"cause:{event_id}",
        correlation_id=f"correlation:{event_id}",
        idempotency_key=event_id,
        payload={"observation_id": observation_id},
    )


def _cursor(committed) -> ProjectionCursor:
    return ProjectionCursor(
        world_revision=committed.world_revision,
        deliberation_revision=committed.deliberation_revision,
        ledger_sequence=committed.ledger_sequence,
    )


def test_observation_events_at_verifies_boundary_without_history_replay(tmp_path) -> None:
    """The same-turn appraisal source read must stay O(commit), not O(history)."""

    ledger = SQLiteWorldLedger(path=tmp_path / "boundary.sqlite3", world_id=WORLD)
    try:
        ledger.commit(
            [_plain_event("event:perf:prefix", "obs:perf:prefix")],
            expected_world_revision=0,
            expected_deliberation_revision=0,
            commit_id="commit:perf:prefix",
        )
        observation = _observation("boundary")
        event = _observation_event(observation)
        committed = ledger.commit(
            [event],
            expected_world_revision=1,
            expected_deliberation_revision=0,
            commit_id="commit:perf:boundary",
        )
        locator = ObservationEventLocator.for_message(
            world_id=WORLD,
            observation_id=observation.observation_id,
            source=observation.source,
            source_event_id=observation.source_event_id,
        )
        before = ledger.performance_counters()

        located = ledger.observation_events_at((locator,), cursor=_cursor(committed))

        assert len(located) == 1
        assert located[0].event == event
        after = ledger.performance_counters()
        assert after.total_replay_calls == before.total_replay_calls
        assert after.historical_replay_calls == before.historical_replay_calls
    finally:
        ledger.close()


def test_idempotent_commit_retry_does_not_replay_history(tmp_path) -> None:
    ledger = SQLiteWorldLedger(path=tmp_path / "retry.sqlite3", world_id=WORLD)
    try:
        ledger.commit(
            [_plain_event("event:perf:first", "obs:perf:first")],
            expected_world_revision=0,
            expected_deliberation_revision=0,
            commit_id="commit:perf:first",
        )
        events = [_plain_event("event:perf:second", "obs:perf:second")]
        committed = ledger.commit(
            events,
            expected_world_revision=1,
            expected_deliberation_revision=0,
            commit_id="commit:perf:second",
        )
        before = ledger.performance_counters()

        retried = ledger.commit(
            events,
            expected_world_revision=1,
            expected_deliberation_revision=0,
            commit_id="commit:perf:second",
        )

        assert retried == committed
        after = ledger.performance_counters()
        assert after.total_replay_calls == before.total_replay_calls
    finally:
        ledger.close()


def test_project_at_recent_pre_commit_head_is_served_from_memory(tmp_path) -> None:
    """An audit cursor is typically the head from a few commits ago.

    The commit path must remember the projection it just displaced so a
    same-turn ``project_at`` (appraisal pin, affect rebase) never replays the
    ledger from genesis, and the remembered value must be byte-identical to
    an independent replay of that cursor.
    """

    ledger = SQLiteWorldLedger(path=tmp_path / "pre-commit-head.sqlite3", world_id=WORLD)
    try:
        first = ledger.commit(
            [_plain_event("event:perf:head-1", "obs:perf:head-1")],
            expected_world_revision=0,
            expected_deliberation_revision=0,
            commit_id="commit:perf:head-1",
        )
        audit_cursor = _cursor(first)
        assert ledger.project().world_revision == 1
        ledger.commit(
            [_plain_event("event:perf:head-2", "obs:perf:head-2")],
            expected_world_revision=1,
            expected_deliberation_revision=0,
            commit_id="commit:perf:head-2",
        )
        before = ledger.performance_counters()

        remembered = ledger.project_at(audit_cursor)

        after = ledger.performance_counters()
        assert after.historical_replay_calls == before.historical_replay_calls
        assert after.total_replay_calls == before.total_replay_calls
        assert after.historical_projection_hits == before.historical_projection_hits + 1
        assert remembered.observation_refs == ("obs:perf:head-1",)

        # Independent verification: a fresh adapter replaying the same cursor
        # must produce the exact same projection (same semantic hash contract).
        independent = SQLiteWorldLedger(
            path=tmp_path / "pre-commit-head.sqlite3", world_id=WORLD
        )
        try:
            assert independent.project_at(audit_cursor) == remembered
        finally:
            independent.close()
    finally:
        ledger.close()


def _clock_event(
    *,
    event_id: str,
    origin: datetime,
    target: datetime,
) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=WORLD,
        event_type="ClockAdvanced",
        logical_time=target,
        created_at=target,
        actor="clock:runtime",
        source="clock_runtime",
        trace_id=f"trace:{event_id}",
        causation_id=f"cause:{event_id}",
        correlation_id=f"correlation:{event_id}",
        idempotency_key=f"idempotency:{event_id}",
        payload={
            "logical_time_from": origin.isoformat(),
            "logical_time_to": target.isoformat(),
        },
    )


def _state_with_clock_history(length: int) -> ReducerState:
    state = ReducerState(
        logical_time=NOW,
        committed_world_event_refs=(
            CommittedWorldEventRef(
                event_id="event:world:start",
                event_type="WorldStarted",
                world_revision=1,
                payload_hash="a" * 64,
                logical_time=NOW,
            ),
        ),
    )
    for index in range(length):
        state = reduce_event(
            state,
            _clock_event(
                event_id=f"event:clock:{index}",
                origin=state.logical_time,
                target=state.logical_time + timedelta(minutes=1),
            ),
        )
    return state


def test_clock_advanced_incremental_validation_matches_full_validation() -> None:
    """The reducer's prefix-validated append must accept and reject exactly
    like the full-history validation it replaces."""

    state = _state_with_clock_history(4)
    event = _clock_event(
        event_id="event:clock:next",
        origin=state.logical_time,
        target=state.logical_time + timedelta(minutes=5),
    )
    revision = len(state.committed_world_event_refs) + 1

    full = append_clock_transition(
        state.clock_transition_history,
        event=event,
        current_logical_time=state.logical_time,
        computed_world_revision=revision,
    )
    incremental = append_clock_transition(
        state.clock_transition_history,
        event=event,
        current_logical_time=state.logical_time,
        computed_world_revision=revision,
        prefix_validated=True,
    )
    assert incremental == full

    rejections = (
        # Backwards interval.
        dict(
            event=_clock_event(
                event_id="event:clock:backwards",
                origin=state.logical_time,
                target=state.logical_time - timedelta(minutes=1),
            ),
            current_logical_time=state.logical_time,
            computed_world_revision=revision,
        ),
        # From does not match the current logical time.
        dict(
            event=_clock_event(
                event_id="event:clock:gap",
                origin=state.logical_time + timedelta(minutes=1),
                target=state.logical_time + timedelta(minutes=2),
            ),
            current_logical_time=state.logical_time,
            computed_world_revision=revision,
        ),
        # World revision does not advance.
        dict(
            event=event,
            current_logical_time=state.logical_time,
            computed_world_revision=state.clock_transition_history[-1].computed_world_revision,
        ),
        # Duplicate clock event ref.
        dict(
            event=_clock_event(
                event_id=state.clock_transition_history[-1].clock_event_ref,
                origin=state.logical_time,
                target=state.logical_time + timedelta(minutes=5),
            ),
            current_logical_time=state.logical_time,
            computed_world_revision=revision,
        ),
        # History already ahead of the supplied logical time.
        dict(
            event=event,
            current_logical_time=state.logical_time - timedelta(minutes=2),
            computed_world_revision=revision,
        ),
    )
    for kwargs in rejections:
        with pytest.raises(ValueError):
            append_clock_transition(state.clock_transition_history, **kwargs)
        with pytest.raises(ValueError):
            append_clock_transition(
                state.clock_transition_history, prefix_validated=True, **kwargs
            )


def test_clock_advanced_reducer_still_rejects_invalid_advance() -> None:
    state = _state_with_clock_history(2)
    stale = _clock_event(
        event_id="event:clock:stale",
        origin=state.logical_time - timedelta(minutes=1),
        target=state.logical_time + timedelta(minutes=1),
    )
    with pytest.raises(ValueError):
        reduce_event(state, stale)

    advanced = reduce_event(
        state,
        _clock_event(
            event_id="event:clock:ok",
            origin=state.logical_time,
            target=state.logical_time + timedelta(minutes=1),
        ),
    )
    assert advanced.clock_transition_history[-1].clock_event_ref == "event:clock:ok"


def test_world_stimulus_source_origin_uses_indexed_world_revision_and_bounded_clock_fallback() -> None:
    from types import SimpleNamespace
    from companion_daemon.world_v2.schemas import EvidenceRef
    from companion_daemon.world_v2.world_stimulus_choice_authority import (
        WorldStimulusChoiceAuthority,
        world_stimulus_source_origin,
    )

    t0 = NOW
    source_ref = CommittedWorldEventRef(
        event_id="event:occ:settled",
        event_type="WorldOccurrenceSettled",
        world_revision=5,
        payload_hash="f" * 64,
        logical_time=t0 + timedelta(minutes=2),
    )
    # Non-contiguous world_revision layout so refs[target_rev - 1] does NOT match
    # and lookup_first(..., "world_revision", target_rev, build_immediately=True) must hit.
    non_contiguous_refs = (
        CommittedWorldEventRef(
            event_id="event:world-started",
            event_type="WorldStarted",
            world_revision=1,
            payload_hash="1" * 64,
            logical_time=t0,
        ),
        source_ref,
        CommittedWorldEventRef(
            event_id="event:clock:pinned",
            event_type="ClockAdvanced",
            world_revision=42,
            payload_hash="2" * 64,
            logical_time=t0 + timedelta(minutes=5),
        ),
    )
    occurrence = SimpleNamespace(
        settlement_event_ref=source_ref.event_id,
        status="settled",
        participant_refs=("actor:companion",),
        settlement_world_revision=source_ref.world_revision,
        settlement_payload_hash=source_ref.payload_hash,
    )
    state = SimpleNamespace(
        committed_world_event_refs=non_contiguous_refs,
        world_occurrences=(occurrence,),
    )
    authority = WorldStimulusChoiceAuthority(
        proposal=SimpleNamespace(
            evidence_refs=(
                SimpleNamespace(
                    ref_id=source_ref.event_id,
                    evidence_kind="settled_world_event",
                    source_world_revision=source_ref.world_revision,
                    immutable_hash="sha256:" + source_ref.payload_hash,
                ),
            )
        ),
        audit=SimpleNamespace(
            proposal_id="prop:1",
            event_ref="event:prop:1",
            event_payload_hash="a" * 64,
            proposal_hash="b" * 64,
            evaluated_world_revision=42,
        ),
        model=SimpleNamespace(
            model_result_ref="model:1",
            event_payload_hash="c" * 64,
            model_call_id="call:1",
        ),
        lineage=SimpleNamespace(
            causal_source_refs=(source_ref.event_id,),
            causal_actor_ref="actor:companion",
            inner_turn_id="turn:1",
            opportunity_ref="opp:1",
            snapshot_id="snap:1",
            snapshot_hash="d" * 64,
        ),
    )
    returned_source, origin = world_stimulus_source_origin(
        state=state,
        authority=authority,
        source_event_ref=source_ref.event_id,
        change_id="chg:1",
        error_type=ValueError,
    )
    assert returned_source == source_ref
    assert origin["selected_at"] == t0 + timedelta(minutes=5)

    # Contiguous delayed-clock fallback path (> 128 refs) when pinned revision's
    # logical_time lags source.logical_time.
    large_refs = [
        CommittedWorldEventRef(
            event_id=f"event:pad:{idx}",
            event_type="ClockAdvanced" if idx == 129 else "ObservationRecorded",
            world_revision=idx + 1,
            payload_hash="e" * 64,
            logical_time=t0 + timedelta(minutes=10 if idx == 129 else 1),
        )
        for idx in range(134)
    ]
    large_refs[4] = source_ref
    large_refs[132] = CommittedWorldEventRef(
        event_id="event:delayed:133",
        event_type="ActionSettled",
        world_revision=133,
        payload_hash="3" * 64,
        logical_time=t0,
    )
    authority_large = WorldStimulusChoiceAuthority(
        proposal=authority.proposal,
        audit=SimpleNamespace(
            proposal_id="prop:2",
            event_ref="event:prop:2",
            event_payload_hash="a" * 64,
            proposal_hash="b" * 64,
            evaluated_world_revision=133,
        ),
        model=authority.model,
        lineage=authority.lineage,
    )
    _, origin_large = world_stimulus_source_origin(
        state=SimpleNamespace(
            committed_world_event_refs=tuple(large_refs),
            world_occurrences=(occurrence,),
        ),
        authority=authority_large,
        source_event_ref=source_ref.event_id,
        change_id="chg:2",
        error_type=ValueError,
    )
    assert origin_large["selected_at"] == t0 + timedelta(minutes=10)


def test_replay_lookup_indexes_keeps_reducers_and_response_runtime_o1(monkeypatch) -> None:
    import companion_daemon.world_v2.character_life_response_runtime as clrr_mod
    import companion_daemon.world_v2.projection_lookup as lookup_mod
    from companion_daemon.world_v2.character_life_response_contract import (
        CharacterLifeResponseOrigin,
        CharacterLifeResponseRecordedPayload,
    )
    from companion_daemon.world_v2.experience_events import LegacyExperienceCommittedPayload
    from companion_daemon.world_v2.life_reducers import commit_legacy_experience
    from companion_daemon.world_v2.projection_lookup import (
        append_indexed,
        lookup_first,
        replay_lookup_indexes,
    )

    build_sizes: list[int] = []
    original_build = lookup_mod._build_index

    def tracked_build(rows, attribute):
        build_sizes.append(len(rows))
        return original_build(rows, attribute)

    monkeypatch.setattr(lookup_mod, "_build_index", tracked_build)

    def _response_payload(suffix: str) -> CharacterLifeResponseRecordedPayload:
        return CharacterLifeResponseRecordedPayload(
            response_id=f"{clrr_mod.RESPONSE_PREFIX}{suffix}",
            actor_ref="actor:companion",
            response_text="好的",
            origin=CharacterLifeResponseOrigin(
                source_event_ref="event:obs:0",
                source_world_revision=1,
                source_payload_hash="1" * 64,
                proposal_id="prop:1",
                proposal_event_ref="event:prop:1",
                proposal_payload_hash="2" * 64,
                proposal_hash="sha256:" + "3" * 64,
                change_id="chg:1",
                evaluated_world_revision=1,
                selected_at=NOW,
                model_result_ref="mres:1",
                model_result_payload_hash="4" * 64,
                model_call_id="mcall:1",
                inner_turn_id="turn:1",
                opportunity_ref="opp:1",
                snapshot_id="snap:1",
                snapshot_hash="5" * 64,
            ),
        )

    dup_payload = _response_payload("dup0")
    miss_payload = _response_payload("miss64")
    monkeypatch.setattr(
        clrr_mod,
        "derive_character_life_responses",
        lambda **_: (dup_payload, miss_payload),
    )

    def _response_event(suffix: str, payload: CharacterLifeResponseRecordedPayload) -> WorldEvent:
        return WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=f"{clrr_mod.EVENT_PREFIX}{suffix}",
            world_id=WORLD,
            event_type="CharacterLifeResponseRecorded",
            logical_time=NOW,
            created_at=NOW,
            actor="actor:companion",
            source=clrr_mod.SOURCE,
            trace_id=f"trace:resp:{suffix}",
            causation_id=payload.origin.proposal_event_ref,
            correlation_id=f"corr:resp:{suffix}",
            idempotency_key=f"idem:resp:{suffix}",
            payload=payload.model_dump(mode="json"),
        )

    with replay_lookup_indexes():
        import json

        experiences = ()
        legacy_ev_ref = {
            "ref_id": "event:occ:1",
            "evidence_type": "settled_world_event",
            "claim_purpose": "past_experience",
        }
        for i in range(64):
            ts_from = (NOW + timedelta(minutes=i)).isoformat()
            ts_to = (NOW + timedelta(minutes=i + 1)).isoformat()
            payload = LegacyExperienceCommittedPayload.model_validate_json(
                json.dumps(
                    {
                        "change_id": f"chg:{i}",
                        "transition_id": f"tx:{i}",
                        "expected_entity_revision": 0,
                        "evidence_refs": [legacy_ev_ref],
                        "experience": {
                            "experience_id": f"exp:{i}",
                            "entity_revision": 1,
                            "summary_ref": f"sum:{i}",
                            "evidence_refs": [legacy_ev_ref],
                            "occurred_from": ts_from,
                            "occurred_to": ts_to,
                            "participant_refs": ["actor:companion"],
                            "occurrence_refs": [f"occ:{i}"],
                            "privacy_class": "personal",
                        },
                    }
                )
            )
            experiences = commit_legacy_experience(experiences, payload)
        with pytest.raises(ValueError):
            commit_legacy_experience(experiences, payload)

        # Verify committed_world_event_refs duplicate/missing lookup via reducers + response runtime
        state = ReducerState(logical_time=NOW)
        dup_ev_id = f"{clrr_mod.EVENT_PREFIX}dup0"
        state = reduce_event(state, _plain_event(dup_ev_id, "obs:dup:0"))
        for i in range(1, 64):
            ev = _plain_event(f"event:obs:{i}", f"obs:id:{i}")
            state = reduce_event(state, ev)
        assert lookup_first(
            state.committed_world_event_refs, "event_id", "event:obs:63"
        ) is not None
        with pytest.raises(clrr_mod.CharacterLifeResponseError, match="response_already_recorded"):
            clrr_mod.reduce_character_life_response(state, _response_event("dup0", dup_payload))
        assert (
            clrr_mod.reduce_character_life_response(state, _response_event("miss64", miss_payload))
            is state
        )

        # Verify append_indexed preserves transition_id O(1) lookup without prefix scans
        tx_rows = ()
        for i in range(64):
            tx_rows = append_indexed(
                tx_rows,
                CommittedWorldEventRef(
                    event_id=f"tx:{i}",
                    event_type="MemoryCandidateAccepted",
                    world_revision=i + 1,
                    payload_hash="1" * 64,
                    logical_time=NOW,
                ),
                "event_id",
            )
            assert lookup_first(tx_rows, "event_id", "tx:0") is tx_rows[0]

    assert not build_sizes or max(build_sizes) <= 1
