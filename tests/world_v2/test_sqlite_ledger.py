from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
import sqlite3

import pytest

from legacy_migration_support import (
    legacy_state_json,
    read_head_state_json,
    strip_v16_state_fields,
)

from companion_daemon.world_v2.errors import ConcurrencyConflict, LedgerIntegrityError
from companion_daemon.world_v2.event_identity import domain_idempotency_key
from companion_daemon.world_v2.aspiration_events import AspirationPlantedPayload
from companion_daemon.world_v2.schemas import (
    Action,
    AspirationProjection,
    BudgetAccount,
    BudgetReservation,
    BudgetSettlement,
    ClockObservation,
    EvidenceRef,
    ExpressionPlanManifestBeatRef,
    ExpressionPlanManifestRef,
    ProjectionCursor,
    ResponseExpectationAssessmentProjection,
    WorldEvent,
)
from companion_daemon.world_v2.reducers import (
    REDUCER_BUNDLE_VERSION,
    ReducerState,
    _expression_plan_manifest_semantic_dump,
    make_projection,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger, _json_ready_item


NOW = datetime(2026, 7, 14, 12, 0, tzinfo=UTC)


@pytest.mark.parametrize("state", [
    {},
    {"z": [], "a": None},
    {"引号\"换行\n": {"value": "雪☃\n\\"}, "records": [{"id": 1}, {"id": 2}]},
    {"large": ["记忆与来源" * 20_000], "clock": "2026-07-14T12:00:00Z"},
])
def test_streamed_state_hash_matches_full_canonical_material(tmp_path, state):
    ledger = SQLiteWorldLedger(path=tmp_path / "hash.sqlite", world_id='world:哈希"\\')
    cursor = ProjectionCursor(world_revision=17, deliberation_revision=31, ledger_sequence=48)
    def encode(value):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    try:
        fragments = {name: encode(value).encode("utf-8") for name, value in state.items()}
        expected = hashlib.sha256(ledger._state_hash_material(
            canonical_state=encode(state), cursor=cursor,
        )).hexdigest()
        assert ledger._state_hash_from_fragment_bytes(fragment_bytes=fragments, cursor=cursor) == expected
    finally:
        ledger.close()


def event(event_id: str, observation_id: str) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id="world-sqlite-test",
        event_type="ObservationRecorded",
        logical_time=NOW,
        created_at=NOW,
        actor="system:test",
        source="test",
        trace_id="trace-1",
        causation_id="cause-1",
        correlation_id="correlation-1",
        idempotency_key=event_id,
        payload={"observation_id": observation_id},
    )


def test_projection_state_round_trip_preserves_expectation_assessments() -> None:
    assessment = ResponseExpectationAssessmentProjection(
        assessment_id="assessment:sqlite-round-trip",
        source_plan_id="plan:sqlite-round-trip",
        source_acceptance_event_ref="event:acceptance:sqlite-round-trip",
        inbound_observation_id="observation:sqlite-round-trip",
        inbound_observation_event_ref="event:observation:sqlite-round-trip",
        status="fulfilled",
        reason="The later observation fulfilled the source-bound expectation.",
        assessed_at=NOW,
        event_ref="event:assessment:sqlite-round-trip",
        world_revision=1,
    )
    projection = make_projection(
        world_id="world-sqlite-test",
        world_revision=1,
        deliberation_revision=0,
        ledger_sequence=1,
        state=ReducerState(response_expectation_assessments=(assessment,)),
    )

    state = SQLiteWorldLedger._state_from_projection(projection)  # noqa: SLF001
    round_tripped = make_projection(
        world_id=projection.world_id,
        world_revision=projection.world_revision,
        deliberation_revision=projection.deliberation_revision,
        ledger_sequence=projection.ledger_sequence,
        state=state,
    )

    assert state.response_expectation_assessments == (assessment,)
    assert round_tripped.semantic_hash == projection.semantic_hash


def test_sqlite_ledger_survives_restart_and_retries_atomic_commit(tmp_path) -> None:
    path = tmp_path / "world-v2.sqlite3"
    first = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    events = [event("event-1", "obs-1"), event("event-2", "obs-2")]
    committed = first.commit(
        events,
        commit_id="commit-1",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    first.close()

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert reopened.project().observation_refs == ("obs-1", "obs-2")
    assert reopened.rebuild() == reopened.project()
    assert (
        reopened.commit(
            events,
            commit_id="commit-1",
            expected_world_revision=0,
            expected_deliberation_revision=0,
        )
        == committed
    )
    assert reopened.project().world_revision == 2
    reopened.close()


def test_wal_maintenance_is_thresholded_and_passive(tmp_path) -> None:
    path = tmp_path / "wal-maintenance.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-wal-maintenance", "obs-wal-maintenance")],
        commit_id="commit-wal-maintenance",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )

    skipped = ledger.maintain_wal_if_needed(threshold_bytes=10**12)
    assert skipped.status == "skipped"
    assert skipped.wal_bytes_before == skipped.wal_bytes_after

    checkpointed = ledger.maintain_wal_if_needed(
        threshold_bytes=1,
        min_interval_seconds=0,
    )
    assert checkpointed.status == "checkpointed"
    assert checkpointed.busy is False
    assert checkpointed.checkpointed_frames > 0
    assert checkpointed.wal_bytes_after <= checkpointed.wal_bytes_before

    throttled = ledger.maintain_wal_if_needed(
        threshold_bytes=1,
        min_interval_seconds=60,
    )
    assert throttled.status == "skipped"
    ledger.close()


def test_projection_performance_counters_distinguish_head_reads_from_history_replay(
    tmp_path,
) -> None:
    ledger = SQLiteWorldLedger(
        path=tmp_path / "projection-shape.sqlite3", world_id="world-sqlite-test"
    )
    startup = ledger.performance_counters()
    committed = ledger.commit(
        [event("event-perf-1", "obs-perf-1")],
        commit_id="commit-perf-1",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    cursor = ProjectionCursor(
        world_revision=committed.world_revision,
        deliberation_revision=committed.deliberation_revision,
        ledger_sequence=committed.ledger_sequence,
    )

    assert ledger.project_at(cursor).observation_refs == ("obs-perf-1",)
    assert ledger.project().observation_refs == ("obs-perf-1",)
    hot = ledger.performance_counters()
    assert hot.project_at_head_hits == startup.project_at_head_hits + 1
    assert hot.head_projection_cache_hits > startup.head_projection_cache_hits
    assert hot.historical_replay_calls == startup.historical_replay_calls
    assert hot.total_replay_calls == startup.total_replay_calls

    # The commit remembered the projection it displaced, so the pre-commit
    # cursor is served from memory rather than a replay.
    zero = ProjectionCursor(world_revision=0, deliberation_revision=0, ledger_sequence=0)
    assert ledger.project_at(zero).ledger_sequence == 0
    remembered = ledger.performance_counters()
    assert remembered.historical_projection_hits == hot.historical_projection_hits + 1
    assert remembered.historical_replay_calls == hot.historical_replay_calls
    assert remembered.total_replay_calls == hot.total_replay_calls
    ledger.close()

    # A fresh adapter has no in-memory history, so the same historical read
    # is the genuine replay the counters must distinguish.
    reopened = SQLiteWorldLedger(
        path=tmp_path / "projection-shape.sqlite3", world_id="world-sqlite-test"
    )
    baseline = reopened.performance_counters()
    assert reopened.project_at(zero).ledger_sequence == 0
    historical = reopened.performance_counters()
    assert historical.historical_replay_calls == baseline.historical_replay_calls + 1
    assert historical.total_replay_calls == baseline.total_replay_calls + 1
    reopened.close()


def test_sqlite_migrates_verified_v35_head_without_rewriting_events(tmp_path) -> None:
    path = tmp_path / "world-v2-v35-head.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-v35-migration", "obs-v35-migration")],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    expected = ledger.project()
    ledger.close()

    with sqlite3.connect(path) as connection:
        current_state = ReducerState.model_validate_json(
            read_head_state_json(connection, "world-sqlite-test")
        )
        legacy_hash = hashlib.sha256(
            json.dumps(
                current_state.semantic_payload(
                    world_id="world-sqlite-test",
                    world_revision=expected.world_revision,
                    reducer_bundle_version="world-v2-reducers.35",
                ),
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        legacy_state = current_state.model_dump(mode="json")
        legacy_state.pop("response_expectation_assessments")
        event_count = connection.execute(
            "SELECT COUNT(*) FROM world_v2_events WHERE world_id = ?",
            ("world-sqlite-test",),
        ).fetchone()[0]
        connection.execute(
            """
            UPDATE world_v2_heads
            SET state_json = ?, semantic_hash = ?, reducer_bundle_version = ?
            WHERE world_id = ?
            """,
            (
                json.dumps(legacy_state, ensure_ascii=False, separators=(",", ":")),
                legacy_hash,
                "world-v2-reducers.35",
                "world-sqlite-test",
            ),
        )

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert reopened.project() == expected
    assert reopened.rebuild() == expected
    reopened.close()
    with sqlite3.connect(path) as connection:
        migrated = connection.execute(
            """
            SELECT reducer_bundle_version
            FROM world_v2_heads
            WHERE world_id = ?
            """,
            ("world-sqlite-test",),
        ).fetchone()
        assert migrated == (REDUCER_BUNDLE_VERSION,)
        assert (
            connection.execute(
                "SELECT COUNT(*) FROM world_v2_events WHERE world_id = ?",
                ("world-sqlite-test",),
            ).fetchone()[0]
            == event_count
        )


def test_sqlite_migrates_verified_v39_head_and_cold_replays_same_history(tmp_path) -> None:
    """The immediately previous bundle remains an authenticated replay boundary."""

    path = tmp_path / "world-v2-v39-head.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-v39-migration", "obs-v39-migration")],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    expected = ledger.project()
    cursor = ProjectionCursor(
        world_revision=expected.world_revision,
        deliberation_revision=expected.deliberation_revision,
        ledger_sequence=expected.ledger_sequence,
    )
    legacy_state = ledger._state_from_projection(expected)  # noqa: SLF001
    legacy_state_json = ledger._encode_state(legacy_state)  # noqa: SLF001
    canonical_legacy_state = json.dumps(
        json.loads(legacy_state_json),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    legacy_semantic_hash = hashlib.sha256(
        json.dumps(
            legacy_state.semantic_payload(
                world_id="world-sqlite-test",
                world_revision=expected.world_revision,
                reducer_bundle_version="world-v2-reducers.39",
            ),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    legacy_state_hash = hashlib.sha256(
        ledger._state_hash_material(  # noqa: SLF001
            canonical_state=canonical_legacy_state,
            cursor=cursor,
            reducer_bundle_version="world-v2-reducers.39",
        )
    ).hexdigest()
    ledger.close()

    with sqlite3.connect(path) as connection:
        before = connection.execute(
            """
            SELECT COUNT(*), MAX(ledger_sequence), MAX(event_hash)
            FROM world_v2_events
            WHERE world_id = ?
            """,
            ("world-sqlite-test",),
        ).fetchone()
        connection.execute(
            "DELETE FROM world_v2_head_state_items WHERE world_id = ?",
            ("world-sqlite-test",),
        )
        connection.execute(
            """
            UPDATE world_v2_heads
            SET state_json = ?, semantic_hash = ?, state_hash = ?,
                reducer_bundle_version = ?
            WHERE world_id = ?
            """,
            (
                legacy_state_json,
                legacy_semantic_hash,
                legacy_state_hash,
                "world-v2-reducers.39",
                "world-sqlite-test",
            ),
        )

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    migrated = reopened.project()
    assert migrated == expected
    assert migrated.reducer_bundle_version == REDUCER_BUNDLE_VERSION
    assert (
        migrated.world_revision,
        migrated.deliberation_revision,
        migrated.ledger_sequence,
    ) == (
        cursor.world_revision,
        cursor.deliberation_revision,
        cursor.ledger_sequence,
    )
    assert reopened.rebuild() == migrated
    reopened.close()

    with sqlite3.connect(path) as connection:
        after = connection.execute(
            """
            SELECT COUNT(*), MAX(ledger_sequence), MAX(event_hash)
            FROM world_v2_events
            WHERE world_id = ?
            """,
            ("world-sqlite-test",),
        ).fetchone()
        assert after == before


@pytest.mark.parametrize(
    "source_bundle",
    (
        "world-v2-reducers.44",
        "world-v2-reducers.46",
        "world-v2-reducers.47",
        "world-v2-reducers.48",
        "world-v2-reducers.50",
        "world-v2-reducers.51",
        "world-v2-reducers.52",
    ),
)
def test_sqlite_migrates_recent_verified_head_without_rewriting_immutable_history(
    tmp_path,
    source_bundle: str,
) -> None:
    """Recent authenticated heads migrate without changing immutable history."""

    source_revision = source_bundle.rsplit(".", 1)[-1]
    path = tmp_path / f"world-v2-v{source_revision}-head.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    for index in range(2):
        head = ledger.project()
        ledger.commit(
            [event(f"event-v44-migration-{index}", f"obs-v44-migration-{index}")],
            expected_world_revision=head.world_revision,
            expected_deliberation_revision=head.deliberation_revision,
        )
    expected = ledger.project()
    cursor = ProjectionCursor(
        world_revision=expected.world_revision,
        deliberation_revision=expected.deliberation_revision,
        ledger_sequence=expected.ledger_sequence,
    )
    legacy_state = ledger._state_from_projection(expected)  # noqa: SLF001
    legacy_state_json = ledger._encode_state(legacy_state)  # noqa: SLF001
    if source_bundle == "world-v2-reducers.48":
        legacy_state_value = json.loads(legacy_state_json)
        for field in (
            "external_signal_snapshots",
            "external_perceptions",
            "external_perception_acceptance_manifests",
        ):
            legacy_state_value.pop(field, None)
        legacy_state_json = json.dumps(
            legacy_state_value,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    canonical_legacy_state = json.dumps(
        json.loads(legacy_state_json),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    legacy_semantic_hash = hashlib.sha256(
        json.dumps(
            legacy_state.semantic_payload(
                world_id="world-sqlite-test",
                world_revision=expected.world_revision,
                reducer_bundle_version=source_bundle,
            ),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    legacy_state_hash = hashlib.sha256(
        ledger._state_hash_material(  # noqa: SLF001
            canonical_state=canonical_legacy_state,
            cursor=cursor,
            reducer_bundle_version=source_bundle,
        )
    ).hexdigest()
    ledger.close()

    with sqlite3.connect(path) as connection:
        immutable_history_before = (
            connection.execute(
                "SELECT COUNT(*) FROM world_v2_events WHERE world_id = ?",
                ("world-sqlite-test",),
            ).fetchone()[0],
            connection.execute(
                """
                SELECT event_hash
                FROM world_v2_events
                WHERE world_id = ?
                ORDER BY ledger_sequence DESC
                LIMIT 1
                """,
                ("world-sqlite-test",),
            ).fetchone()[0],
        )
        connection.execute(
            "DELETE FROM world_v2_head_state_items WHERE world_id = ?",
            ("world-sqlite-test",),
        )
        connection.execute(
            """
            UPDATE world_v2_heads
            SET state_json = ?, semantic_hash = ?, state_hash = ?,
                reducer_bundle_version = ?
            WHERE world_id = ?
            """,
            (
                legacy_state_json,
                legacy_semantic_hash,
                legacy_state_hash,
                source_bundle,
                "world-sqlite-test",
            ),
        )

    tampered_state_path = tmp_path / (f"world-v2-v{source_revision}-head-state-tampered.sqlite3")
    with sqlite3.connect(path) as source, sqlite3.connect(tampered_state_path) as target:
        source.backup(target)
        target.execute(
            "UPDATE world_v2_heads SET state_hash = ? WHERE world_id = ?",
            ("0" * 64, "world-sqlite-test"),
        )
    with pytest.raises(LedgerIntegrityError, match="legacy head state hash is invalid"):
        SQLiteWorldLedger(path=tampered_state_path, world_id="world-sqlite-test")

    tampered_semantic_path = tmp_path / (
        f"world-v2-v{source_revision}-head-semantic-tampered.sqlite3"
    )
    with sqlite3.connect(path) as source, sqlite3.connect(tampered_semantic_path) as target:
        source.backup(target)
        target.execute(
            "UPDATE world_v2_heads SET semantic_hash = ? WHERE world_id = ?",
            ("0" * 64, "world-sqlite-test"),
        )
    with pytest.raises(LedgerIntegrityError, match="legacy head semantic hash is invalid"):
        SQLiteWorldLedger(path=tampered_semantic_path, world_id="world-sqlite-test")

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    migrated = reopened.project()
    assert migrated.reducer_bundle_version == REDUCER_BUNDLE_VERSION
    assert migrated.observation_refs == expected.observation_refs
    assert (
        migrated.world_revision,
        migrated.deliberation_revision,
        migrated.ledger_sequence,
    ) == (
        cursor.world_revision,
        cursor.deliberation_revision,
        cursor.ledger_sequence,
    )
    assert reopened.rebuild() == migrated
    reopened.close()

    with sqlite3.connect(path) as connection:
        immutable_history_after = (
            connection.execute(
                "SELECT COUNT(*) FROM world_v2_events WHERE world_id = ?",
                ("world-sqlite-test",),
            ).fetchone()[0],
            connection.execute(
                """
                SELECT event_hash
                FROM world_v2_events
                WHERE world_id = ?
                ORDER BY ledger_sequence DESC
                LIMIT 1
                """,
                ("world-sqlite-test",),
            ).fetchone()[0],
        )
        assert immutable_history_after == immutable_history_before


def test_v51_aspiration_head_hash_is_verified_then_cold_replayed_into_v54(
    tmp_path,
) -> None:
    """New default fields cannot rewrite one archived .51 aspiration head."""

    path = tmp_path / "world-v2-v51-aspiration-head.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    clock = ClockObservation(
        schema_version="world-v2.1",
        tick_id="v51-aspiration-migration",
        world_id=ledger.world_id,
        logical_time=NOW,
        created_at=NOW,
        trace_id="trace:v51-aspiration-migration",
        causation_id="scheduler:v51-aspiration-migration",
        correlation_id="correlation:v51-aspiration-migration",
        logical_time_from=NOW - timedelta(minutes=10),
        logical_time_to=NOW,
        reason="migration_fixture",
    )
    clock_event = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:v51-aspiration:clock",
        world_id=ledger.world_id,
        event_type="ClockAdvanced",
        logical_time=NOW,
        created_at=NOW,
        actor="system:clock",
        source="test:v51-aspiration-migration",
        trace_id=clock.trace_id,
        causation_id=clock.causation_id,
        correlation_id=clock.correlation_id,
        idempotency_key="clock:v51-aspiration-migration",
        payload=clock.model_dump(mode="json"),
    )
    head = ledger.project()
    ledger.commit(
        (clock_event,),
        expected_world_revision=head.world_revision,
        expected_deliberation_revision=head.deliberation_revision,
    )
    clock_ref = ledger.project().committed_world_event_refs[-1]
    aspiration_event_id = "event:v51-aspiration:planted"
    aspiration = AspirationProjection(
        aspiration_id="aspiration:v51-archive",
        entity_revision=1,
        owner_actor_ref="agent:companion",
        seed_id="reviewed-seed:v51-archive",
        text="以后想找机会学一次陶艺。",
        privacy_class="personal",
        planted_at=NOW,
        planted_event_ref=aspiration_event_id,
        source_event_ref=clock_event.event_id,
    )
    planting = AspirationPlantedPayload(
        change_id="change:v51-aspiration:plant",
        transition_id="transition:v51-aspiration:plant",
        expected_entity_revision=0,
        evidence_refs=(
            EvidenceRef(
                ref_id=clock_ref.event_id,
                evidence_type="committed_world_event",
                claim_purpose="life_transition",
                source_world_revision=clock_ref.world_revision,
                immutable_hash=clock_ref.payload_hash,
            ),
        ),
        policy_refs=("policy:aspiration.1",),
        aspiration=aspiration,
    )
    planting_payload = planting.model_dump(mode="json")
    # These bytes reproduce the pre-.52 event contract rather than relying on
    # a current model dump with defaulted future fields.
    for field in (
        "origin_kind",
        "tension_summary",
        "tension_source_refs",
        "last_revised_at",
        "revision_event_ref",
        "abandoned_at",
        "abandonment_event_ref",
        "abandonment_summary",
        "abandonment_source_refs",
    ):
        planting_payload["aspiration"].pop(field, None)
    aspiration_event = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=aspiration_event_id,
        world_id=ledger.world_id,
        event_type="AspirationPlanted",
        logical_time=NOW,
        created_at=NOW,
        actor="worker:v51-aspiration",
        source="test:v51-aspiration-migration",
        trace_id="trace:v51-aspiration-migration",
        causation_id=clock_event.event_id,
        correlation_id="correlation:v51-aspiration-migration",
        idempotency_key=(
            domain_idempotency_key(
                event_type="AspirationPlanted",
                world_id=ledger.world_id,
                payload=planting_payload,
            )
            or "aspiration:v51-archive"
        ),
        payload=planting_payload,
    )
    head = ledger.project()
    ledger.commit(
        (aspiration_event,),
        expected_world_revision=head.world_revision,
        expected_deliberation_revision=head.deliberation_revision,
    )
    expected_v54 = ledger.project()
    cursor = ProjectionCursor(
        world_revision=expected_v54.world_revision,
        deliberation_revision=expected_v54.deliberation_revision,
        ledger_sequence=expected_v54.ledger_sequence,
    )
    state = ledger._state_from_projection(expected_v54)  # noqa: SLF001
    state_value = json.loads(ledger._encode_state(state))  # noqa: SLF001
    for item in state_value["aspirations"]:
        for field in (
            "origin_kind",
            "tension_summary",
            "tension_source_refs",
            "last_revised_at",
            "revision_event_ref",
            "abandoned_at",
            "abandonment_event_ref",
            "abandonment_summary",
            "abandonment_source_refs",
        ):
            item.pop(field, None)
    legacy_state_json = json.dumps(
        state_value,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    legacy_hash = ledger._legacy_semantic_hash(  # noqa: SLF001
        state_json=legacy_state_json,
        world_revision=cursor.world_revision,
        reducer_bundle_version="world-v2-reducers.51",
    )
    legacy_state_hash = hashlib.sha256(
        ledger._state_hash_material(  # noqa: SLF001
            canonical_state=legacy_state_json,
            cursor=cursor,
            reducer_bundle_version="world-v2-reducers.51",
        )
    ).hexdigest()
    ledger.close()

    with sqlite3.connect(path) as connection:
        immutable_before = connection.execute(
            "SELECT COUNT(*), MAX(event_hash) FROM world_v2_events WHERE world_id = ?",
            ("world-sqlite-test",),
        ).fetchone()
        connection.execute(
            "DELETE FROM world_v2_head_state_items WHERE world_id = ?",
            ("world-sqlite-test",),
        )
        connection.execute(
            """UPDATE world_v2_heads
               SET state_json = ?, semantic_hash = ?, state_hash = ?,
                   reducer_bundle_version = ?
               WHERE world_id = ?""",
            (
                legacy_state_json,
                legacy_hash,
                legacy_state_hash,
                "world-v2-reducers.51",
                "world-sqlite-test",
            ),
        )

    migrated = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    projection = migrated.project()
    assert projection.reducer_bundle_version == "world-v2-reducers.56"
    assert projection == expected_v54
    assert migrated.rebuild() == projection
    migrated.close()
    same_bundle = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert same_bundle.project() == projection
    assert same_bundle.project().semantic_hash == projection.semantic_hash
    same_bundle.close()
    with sqlite3.connect(path) as connection:
        assert connection.execute(
            "SELECT COUNT(*), MAX(event_hash) FROM world_v2_events WHERE world_id = ?",
            ("world-sqlite-test",),
        ).fetchone() == immutable_before


def test_historical_projection_replay_reuses_verified_ascending_prefixes(tmp_path) -> None:
    path = tmp_path / "historical-prefix.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    cursors: list[ProjectionCursor] = []
    world_revision = 0
    for index in range(1, 26):
        committed = ledger.commit(
            [event(f"event-prefix-{index}", f"obs-prefix-{index}")],
            commit_id=f"commit-prefix-{index}",
            expected_world_revision=world_revision,
            expected_deliberation_revision=0,
        )
        world_revision = committed.world_revision
        cursors.append(
            ProjectionCursor(
                world_revision=committed.world_revision,
                deliberation_revision=committed.deliberation_revision,
                ledger_sequence=committed.ledger_sequence,
            )
        )
    expected = ledger.project()
    ledger.close()

    replay = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    baseline = replay.performance_counters()
    projections = tuple(replay.project_at(cursor) for cursor in cursors[:-1])
    after_first_pass = replay.performance_counters()

    assert projections[-1].observation_refs == expected.observation_refs[:-1]
    assert after_first_pass.historical_replay_calls == baseline.historical_replay_calls + 24
    assert after_first_pass.historical_prefix_hits == baseline.historical_prefix_hits + 23
    assert after_first_pass.replayed_events == baseline.replayed_events + 24

    # The projection cache is deliberately large enough for one 20+ cursor
    # production-turn sample. Re-reading it must not enter either replay path.
    assert tuple(replay.project_at(cursor) for cursor in cursors[:-1]) == projections
    after_hot_pass = replay.performance_counters()
    assert after_hot_pass.historical_replay_calls == after_first_pass.historical_replay_calls
    assert after_hot_pass.replayed_events == after_first_pass.replayed_events
    replay.close()

    # A separately reopened adapter still derives identical state/hash bytes
    # without trusting process-local prefixes from the previous instance.
    independent = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert independent.project_at(cursors[-2]) == projections[-1]
    independent.close()


def test_descending_cold_pins_reuse_a_verified_earlier_floor_without_growing_the_cache(tmp_path, monkeypatch):
    from companion_daemon.world_v2 import sqlite_ledger as module
    monkeypatch.setattr(module, "_HISTORICAL_REPLAY_FLOOR_GAP", 8, raising=False)
    path = tmp_path / "descending-prefix.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    cursors, projections = [], []
    try:
        for index in range(1, 33):
            committed = ledger.commit([event(f"floor-{index}", f"floor-obs-{index}")],
                commit_id=f"floor-commit-{index}", expected_world_revision=index-1,
                expected_deliberation_revision=0)
            cursors.append(ProjectionCursor(world_revision=committed.world_revision,
                deliberation_revision=committed.deliberation_revision, ledger_sequence=committed.ledger_sequence))
            projections.append(ledger.project())
    finally:
        ledger.close()
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    try:
        assert ledger.project_at(cursors[23]) == projections[23]
        baseline = ledger.performance_counters().replayed_events
        for index in range(22, 15, -1):
            assert ledger.project_at(cursors[index]) == projections[index]
            assert len(ledger._historical_replay_prefix_cache) <= 4
        assert ledger.performance_counters().replayed_events - baseline == sum(range(1, 8)), (
            "Earlier paid pins must continue from the validated floor instead of replaying genesis each time")
        assert ledger.rebuild() == projections[-1]
        # The floor is a derived process cache, never authority over later
        # external changes, including corruption before that cached floor.
        with sqlite3.connect(path) as changed:
            changed.execute("UPDATE world_v2_events SET event_hash=? WHERE event_id=?", ("0"*64, "floor-1"))
        with pytest.raises(LedgerIntegrityError):
            ledger.project_at(cursors[22])
    finally:
        ledger.close()


def test_commit_seeded_head_cache_invalidates_on_external_append(tmp_path) -> None:
    path = tmp_path / "commit-seeded-head-external-append.sqlite3"
    left = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    right = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    first = left.commit(
        [event("event-head-seed-1", "obs-head-seed-1")],
        commit_id="commit-head-seed-1",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    assert left.project().observation_refs == ("obs-head-seed-1",)
    seeded = left.performance_counters()
    assert seeded.head_projection_cache_hits >= 1

    right.commit(
        [event("event-head-seed-2", "obs-head-seed-2")],
        commit_id="commit-head-seed-2",
        expected_world_revision=first.world_revision,
        expected_deliberation_revision=first.deliberation_revision,
    )
    assert left.project().observation_refs == (
        "obs-head-seed-1",
        "obs-head-seed-2",
    )
    refreshed = left.performance_counters()
    assert refreshed.head_projection_cache_hits == seeded.head_projection_cache_hits
    assert left.project().observation_refs[-1] == "obs-head-seed-2"
    hot = left.performance_counters()
    assert hot.head_projection_cache_hits == refreshed.head_projection_cache_hits + 1
    left.close()
    right.close()


def test_commit_tail_cache_never_mutates_a_previously_returned_projection(tmp_path) -> None:
    ledger = SQLiteWorldLedger(
        path=tmp_path / "projection-snapshot-immutability.sqlite3",
        world_id="world-sqlite-test",
    )
    ledger.commit(
        [event("event-snapshot-a", "obs-snapshot-a")],
        commit_id="commit-snapshot-a",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    projection_a = ledger.project()
    cached_state = ledger._head_state_cache  # noqa: SLF001 - canonical-byte equivalence
    assert cached_state is not None
    cursor_a = ProjectionCursor(
        world_revision=projection_a.world_revision,
        deliberation_revision=projection_a.deliberation_revision,
        ledger_sequence=projection_a.ledger_sequence,
    )
    encoded_a, combined_hash_a = ledger._encode_state_and_hash(  # noqa: SLF001
        cached_state, cursor_a
    )
    assert ledger._decode_state(encoded_a) == cached_state  # noqa: SLF001
    assert combined_hash_a == ledger._state_hash(cached_state, cursor_a)  # noqa: SLF001
    frozen_json = projection_a.model_dump_json()
    frozen_hash = projection_a.semantic_hash
    ledger.commit(
        [event("event-snapshot-b", "obs-snapshot-b")],
        commit_id="commit-snapshot-b",
        expected_world_revision=projection_a.world_revision,
        expected_deliberation_revision=projection_a.deliberation_revision,
    )

    assert projection_a.model_dump_json() == frozen_json
    assert projection_a.semantic_hash == frozen_hash
    assert projection_a.observation_refs == ("obs-snapshot-a",)
    assert ledger.project().observation_refs == ("obs-snapshot-a", "obs-snapshot-b")
    ledger.close()


def test_verified_lookup_tracks_same_process_head_without_replay(tmp_path) -> None:
    ledger = SQLiteWorldLedger(
        path=tmp_path / "same-process-verified-prefix.sqlite3",
        world_id="world-sqlite-test",
    )
    assert ledger.project().ledger_sequence == 0
    before = ledger.performance_counters()
    committed = ledger.commit(
        [event("event-same-process", "obs-same-process")],
        commit_id="commit-same-process",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )

    located = ledger.lookup_event_commit("event-same-process")
    assert located == (event("event-same-process", "obs-same-process"), committed)
    assert ledger.project().ledger_sequence == committed.ledger_sequence
    after = ledger.performance_counters()
    assert after.total_replay_calls == before.total_replay_calls
    assert after.historical_replay_calls == before.historical_replay_calls
    ledger.close()


def test_verified_lookup_reuses_immutable_event_after_first_verification(tmp_path) -> None:
    ledger = SQLiteWorldLedger(
        path=tmp_path / "verified-event-cache.sqlite3",
        world_id="world-sqlite-test",
    )
    committed = ledger.commit(
        [event("event-cached", "obs-cached")],
        commit_id="commit-cached",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )

    assert ledger.lookup_event_commit("event-cached") == (
        event("event-cached", "obs-cached"),
        committed,
    )
    after_first = ledger.performance_counters()
    assert ledger.lookup_event_commit("event-cached") == (
        event("event-cached", "obs-cached"),
        committed,
    )
    after_second = ledger.performance_counters()

    # External writers are still checked by PRAGMA data_version before this
    # cache is consulted. Re-reading one immutable event in the same verified
    # history prefix must not re-project the head or re-hash its whole commit.
    assert after_second.head_projection_reads == after_first.head_projection_reads
    assert after_second.total_replay_calls == after_first.total_replay_calls
    ledger.close()


def test_verified_lookup_revalidates_cross_connection_change_fail_closed(tmp_path) -> None:
    path = tmp_path / "cross-connection-verified-prefix.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-cross-connection", "obs-cross-connection")],
        commit_id="commit-cross-connection",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    # Establish the process-local verified-prefix/head cache before an
    # unsupported writer changes immutable history through another connection.
    assert ledger.lookup_event_commit("event-cross-connection") is not None
    with sqlite3.connect(path) as connection:
        connection.execute(
            """UPDATE world_v2_events
               SET event_json = replace(event_json, 'obs-cross-connection', 'obs-tampered')
               WHERE event_id = 'event-cross-connection'"""
        )

    with pytest.raises(LedgerIntegrityError):
        ledger.lookup_event_commit("event-cross-connection")
    ledger.close()


def test_verified_lookup_accepts_cross_connection_append_only_after_revalidation(tmp_path) -> None:
    path = tmp_path / "cross-connection-append.sqlite3"
    left = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    right = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    before = left.performance_counters()
    committed = right.commit(
        [event("event-external-append", "obs-external-append")],
        commit_id="commit-external-append",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )

    assert left.lookup_event_commit("event-external-append") == (
        event("event-external-append", "obs-external-append"),
        committed,
    )
    after = left.performance_counters()
    assert after.total_replay_calls == before.total_replay_calls
    assert after.cold_history_replayed is False
    left.close()
    right.close()


def test_external_sidecar_write_does_not_replay_unchanged_ledger_history(tmp_path) -> None:
    path = tmp_path / "sidecar-data-version.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    committed = ledger.commit(
        [event("event-sidecar-version", "obs-sidecar-version")],
        commit_id="commit-sidecar-version",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    assert ledger.lookup_event_commit("event-sidecar-version") == (
        event("event-sidecar-version", "obs-sidecar-version"),
        committed,
    )
    before = ledger.performance_counters()
    with sqlite3.connect(path) as sidecar:
        sidecar.execute("CREATE TABLE IF NOT EXISTS benchmark_sidecar (value TEXT)")
        sidecar.execute("INSERT INTO benchmark_sidecar (value) VALUES ('immutable-content')")

    assert ledger.lookup_event_commit("event-sidecar-version") is not None
    after = ledger.performance_counters()
    assert after.total_replay_calls == before.total_replay_calls
    ledger.close()


@pytest.mark.parametrize(
    "tamper_sql",
    [
        "UPDATE world_v2_commits SET request_hash = 'bad' WHERE commit_id = 'commit-1'",
        """UPDATE world_v2_commits
           SET result_json = '{"world_revision":999,"deliberation_revision":0,
                               "ledger_sequence":999,"event_ids":["event-X"]}'
           WHERE commit_id = 'commit-1'""",
    ],
)
def test_lookup_event_commit_rejects_tampered_commit_metadata(tmp_path, tamper_sql) -> None:
    path = tmp_path / "world-v2.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-1", "obs-1")],
        commit_id="commit-1",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    ledger.close()

    with sqlite3.connect(path) as connection:
        connection.execute(tamper_sql)

    with pytest.raises(LedgerIntegrityError, match="commit (request hash|result)"):
        SQLiteWorldLedger(path=path, world_id="world-sqlite-test")


def test_lookup_event_commit_rejects_coordinated_predecessor_revision_tampering(
    tmp_path,
) -> None:
    path = tmp_path / "world-v2.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    first = ledger.commit(
        [event("event-1", "obs-1")],
        commit_id="commit-1",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    ledger.commit(
        [event("event-2", "obs-2")],
        commit_id="commit-2",
        expected_world_revision=first.world_revision,
        expected_deliberation_revision=first.deliberation_revision,
    )
    ledger.close()

    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE world_v2_events SET world_revision = world_revision + 100")
        connection.execute(
            """UPDATE world_v2_commits
               SET result_json = replace(result_json, '"world_revision":2',
                                                       '"world_revision":102')
               WHERE commit_id = 'commit-2'"""
        )

    with pytest.raises(
        LedgerIntegrityError,
        match="event envelope does not match its ledger row|revisions are discontinuous",
    ):
        SQLiteWorldLedger(path=path, world_id="world-sqlite-test")


def test_sqlite_ledger_compare_and_swap_across_instances(tmp_path) -> None:
    path = tmp_path / "world-v2.sqlite3"
    left = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    right = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")

    left.commit(
        [event("event-1", "obs-1")],
        commit_id="commit-left",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    with pytest.raises(ConcurrencyConflict):
        right.commit(
            [event("event-2", "obs-2")],
            commit_id="commit-right",
            expected_world_revision=0,
            expected_deliberation_revision=0,
        )
    left.close()
    right.close()


def test_sqlite_rebuild_detects_tampered_event_envelope(tmp_path) -> None:
    path = tmp_path / "world-v2.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-1", "obs-1")],
        commit_id="commit-1",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    ledger.close()

    with sqlite3.connect(path) as connection:
        connection.execute(
            "UPDATE world_v2_events SET event_json = replace(event_json, 'obs-1', 'obs-X')"
        )

    with pytest.raises(LedgerIntegrityError):
        SQLiteWorldLedger(path=path, world_id="world-sqlite-test")


def test_sqlite_rebuild_upcasts_verified_legacy_event_bytes(tmp_path) -> None:
    path = tmp_path / "world-v2-legacy.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-legacy", "obs-legacy")],
        commit_id="commit-legacy",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    expected = ledger.project()
    ledger.close()

    with sqlite3.connect(path) as connection:
        current_json = connection.execute(
            "SELECT event_json FROM world_v2_events WHERE event_id = 'event-legacy'"
        ).fetchone()[0]
        legacy = json.loads(current_json)
        legacy["schema_version"] = "world-v2.0"
        legacy_payload = json.dumps(
            {"observation_ref": "obs-legacy"},
            sort_keys=True,
            separators=(",", ":"),
        )
        legacy["payload_json"] = legacy_payload
        legacy["payload_hash"] = hashlib.sha256(legacy_payload.encode()).hexdigest()
        legacy_json = json.dumps(legacy, sort_keys=True, separators=(",", ":"))
        connection.execute(
            "UPDATE world_v2_events SET event_json = ?, event_hash = ? "
            "WHERE event_id = 'event-legacy'",
            (legacy_json, hashlib.sha256(legacy_json.encode()).hexdigest()),
        )

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert reopened.rebuild() == expected
    reopened.close()


def test_sqlite_rebuild_selects_only_installed_replay_artifacts(tmp_path) -> None:
    path = tmp_path / "world-v2-replay-target.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-replay-target", "obs-replay-target")],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )

    assert (
        ledger.rebuild(
            target_schema_version="world-v2.1",
            reducer_bundle_version=REDUCER_BUNDLE_VERSION,
        )
        == ledger.project()
    )
    with pytest.raises(ValueError, match="not installed"):
        ledger.rebuild(reducer_bundle_version="world-v2-reducers.13")
    with pytest.raises(ValueError, match="not installed"):
        ledger.rebuild(reducer_bundle_version="world-v1-reducers.9")
    with pytest.raises(ValueError, match="target schema.*not installed"):
        ledger.rebuild(target_schema_version="world-v3.0")
    ledger.close()


def test_sqlite_atomically_migrates_verified_v1_head_from_event_bytes(tmp_path) -> None:
    path = tmp_path / "world-v2-v1-head.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-v1-migration", "obs-v1-migration")],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    expected = ledger.project()
    ledger.close()

    with sqlite3.connect(path) as connection:
        head_state_json = read_head_state_json(connection, "world-sqlite-test")
        current_state = ReducerState.model_validate_json(head_state_json)
        legacy_payload = current_state.semantic_payload(
            world_id="world-sqlite-test",
            world_revision=1,
            reducer_bundle_version="world-v2-reducers.1",
        )
        legacy_payload.pop("pending_actions")
        for key in (
            "npcs",
            "plans",
            "world_occurrences",
            "outcome_observations",
            "experiences",
            "committed_world_event_refs",
            "appraisals",
            "affect_baselines",
            "affect_episodes",
            "relationship_signals",
            "relationship_adjustments",
            "relationship_states",
            "boundaries",
            "message_observations",
            "operator_observations",
            "actor_authorities",
            "actor_authority_transitions",
            "consumed_actor_root_nonces",
            "capability_grants",
            "capability_transitions",
            "consent_grants",
            "consent_transitions",
            "privacy_policies",
            "privacy_transitions",
            "consumed_authorization_root_nonces",
            "consumed_authorization_challenge_ids",
            "consumed_authorization_source_ids",
        ):
            legacy_payload.pop(key)
        legacy_hash = hashlib.sha256(
            json.dumps(
                legacy_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        legacy_state = current_state.model_dump(mode="json")
        strip_v16_state_fields(legacy_state)
        legacy_state.pop("pending_actions")
        connection.execute(
            "UPDATE world_v2_heads SET state_json = ?, semantic_hash = ?",
            (
                json.dumps(legacy_state, separators=(",", ":")),
                legacy_hash,
            ),
        )
        connection.execute("ALTER TABLE world_v2_heads DROP COLUMN reducer_bundle_version")

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert reopened.project() == expected
    assert reopened.rebuild() == expected
    reopened.close()

    with sqlite3.connect(path) as connection:
        migrated = connection.execute(
            "SELECT reducer_bundle_version FROM world_v2_heads"
        ).fetchone()
        assert migrated is not None
        assert migrated[0] == REDUCER_BUNDLE_VERSION
        assert "pending_actions" in json.loads(
            read_head_state_json(connection, "world-sqlite-test")
        )


def test_sqlite_atomically_migrates_verified_v2_head_to_life_bundle(tmp_path) -> None:
    path = tmp_path / "world-v2-v2-head.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-v2-migration", "obs-v2-migration")],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    expected = ledger.project()
    ledger.close()

    with sqlite3.connect(path) as connection:
        head_state_json = read_head_state_json(connection, "world-sqlite-test")
        state = ReducerState.model_validate_json(head_state_json)
        legacy_payload = state.semantic_payload(
            world_id="world-sqlite-test",
            world_revision=1,
            reducer_bundle_version="world-v2-reducers.2",
        )
        for key in (
            "npcs",
            "plans",
            "world_occurrences",
            "outcome_observations",
            "experiences",
            "committed_world_event_refs",
            "appraisals",
            "affect_baselines",
            "affect_episodes",
            "relationship_signals",
            "relationship_adjustments",
            "relationship_states",
            "boundaries",
            "message_observations",
            "operator_observations",
            "actor_authorities",
            "actor_authority_transitions",
            "consumed_actor_root_nonces",
            "capability_grants",
            "capability_transitions",
            "consent_grants",
            "consent_transitions",
            "privacy_policies",
            "privacy_transitions",
            "consumed_authorization_root_nonces",
            "consumed_authorization_challenge_ids",
            "consumed_authorization_source_ids",
        ):
            legacy_payload.pop(key)
        legacy_hash = hashlib.sha256(
            json.dumps(
                legacy_payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        connection.execute(
            """UPDATE world_v2_heads
               SET state_json = ?, semantic_hash = ?, reducer_bundle_version = ?
               WHERE world_id = ?""",
            (
                legacy_state_json(head_state_json),
                legacy_hash,
                "world-v2-reducers.2",
                "world-sqlite-test",
            ),
        )

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert reopened.project() == expected
    assert reopened.rebuild() == expected
    reopened.close()


def test_sqlite_atomically_migrates_verified_v3_head_to_appraisal_bundle(tmp_path) -> None:
    path = tmp_path / "world-v2-v3-head.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-v3-migration", "obs-v3-migration")],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    expected = ledger.project()
    ledger.close()

    with sqlite3.connect(path) as connection:
        state_json = read_head_state_json(connection, "world-sqlite-test")
        state = ReducerState.model_validate_json(state_json)
        payload = state.semantic_payload(
            world_id="world-sqlite-test",
            world_revision=1,
            reducer_bundle_version="world-v2-reducers.3",
        )
        payload.pop("appraisals")
        payload.pop("affect_baselines")
        payload.pop("affect_episodes")
        payload.pop("relationship_signals")
        payload.pop("relationship_adjustments")
        payload.pop("relationship_states")
        payload.pop("boundaries")
        payload.pop("message_observations")
        payload.pop("operator_observations")
        payload.pop("actor_authorities")
        payload.pop("actor_authority_transitions")
        payload.pop("consumed_actor_root_nonces")
        for key in (
            "capability_grants",
            "capability_transitions",
            "consent_grants",
            "consent_transitions",
            "privacy_policies",
            "privacy_transitions",
            "consumed_authorization_root_nonces",
            "consumed_authorization_challenge_ids",
            "consumed_authorization_source_ids",
        ):
            payload.pop(key)
        for ref in payload["committed_world_event_refs"]:
            ref.pop("continuation_refs", None)
        legacy_hash = hashlib.sha256(
            json.dumps(
                payload,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        connection.execute(
            """UPDATE world_v2_heads
               SET state_json = ?, semantic_hash = ?, reducer_bundle_version = ?
               WHERE world_id = ?""",
            (
                legacy_state_json(state_json),
                legacy_hash,
                "world-v2-reducers.3",
                "world-sqlite-test",
            ),
        )

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert reopened.project() == expected
    assert reopened.rebuild() == expected
    reopened.close()


def test_sqlite_rejects_unreleased_v4_bundle_instead_of_reinterpreting_it(
    tmp_path,
) -> None:
    path = tmp_path / "world-v2-unreleased-v4.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.close()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "UPDATE world_v2_heads SET reducer_bundle_version = ?",
            ("world-v2-reducers.4",),
        )

    with pytest.raises(LedgerIntegrityError, match="no migration path"):
        SQLiteWorldLedger(path=path, world_id="world-sqlite-test")


def test_sqlite_migrates_v5_head_without_affect_projection_fields(tmp_path) -> None:
    path = tmp_path / "world-v2-v5-head.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-v5-migration", "obs-v5-migration")],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    expected = ledger.project()
    ledger.close()

    with sqlite3.connect(path) as connection:
        raw_state = json.loads(read_head_state_json(connection, "world-sqlite-test"))
        state = ReducerState.model_validate_json(json.dumps(raw_state, separators=(",", ":")))
        semantic = state.semantic_payload(
            world_id="world-sqlite-test",
            world_revision=1,
            reducer_bundle_version="world-v2-reducers.5",
        )
        semantic.pop("affect_baselines")
        semantic.pop("affect_episodes")
        semantic.pop("relationship_signals")
        semantic.pop("relationship_adjustments")
        semantic.pop("relationship_states")
        semantic.pop("boundaries")
        semantic.pop("actor_authorities")
        semantic.pop("actor_authority_transitions")
        semantic.pop("consumed_actor_root_nonces")
        for key in (
            "capability_grants",
            "capability_transitions",
            "consent_grants",
            "consent_transitions",
            "privacy_policies",
            "privacy_transitions",
            "consumed_authorization_root_nonces",
            "consumed_authorization_challenge_ids",
            "consumed_authorization_source_ids",
        ):
            semantic.pop(key)
        legacy_hash = hashlib.sha256(
            json.dumps(
                semantic,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        raw_state.pop("affect_baselines", None)
        raw_state.pop("affect_episodes", None)
        raw_state.pop("affect_proposals", None)
        raw_state.pop("affect_proposal_ids", None)
        strip_v16_state_fields(raw_state)
        connection.execute(
            """UPDATE world_v2_heads
               SET state_json = ?, semantic_hash = ?, reducer_bundle_version = ?
               WHERE world_id = ?""",
            (
                json.dumps(raw_state, separators=(",", ":")),
                legacy_hash,
                "world-v2-reducers.5",
                "world-sqlite-test",
            ),
        )

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert reopened.project() == expected
    assert reopened.rebuild() == expected
    reopened.close()


@pytest.mark.parametrize(
    ("case", "legacy_payload"),
    [
        ("minimal", {"status": "rejected", "acceptance_id": "legacy:acceptance"}),
        (
            "partial",
            {
                "status": "rejected",
                "acceptance_id": "legacy:acceptance",
                "proposal_id": "legacy:proposal",
            },
        ),
        (
            "unknown-proposal",
            {
                "status": "rejected",
                "acceptance_id": "legacy:acceptance",
                "proposal_id": "legacy:unknown",
                "evaluated_world_revision": 0,
            },
        ),
    ],
)
def test_sqlite_isolates_legacy_v3_unbound_acceptance_audit(
    tmp_path, case: str, legacy_payload: dict[str, object]
) -> None:
    path = tmp_path / f"world-v2-v3-legacy-acceptance-{case}.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")

    def audit_event(event_id: str, event_type: str, payload: dict[str, object]) -> WorldEvent:
        identity = domain_idempotency_key(
            event_type=event_type,
            world_id="world-sqlite-test",
            payload=payload,
        )
        return WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=event_id,
            world_id="world-sqlite-test",
            event_type=event_type,
            logical_time=NOW,
            created_at=NOW,
            actor="system:test",
            source="test",
            trace_id="trace:legacy-acceptance",
            causation_id=f"cause:{event_id}",
            correlation_id="correlation:legacy-acceptance",
            idempotency_key=identity or f"identity:{event_id}",
            payload=payload,
        )

    ledger.commit(
        [
            audit_event(
                "legacy-proposal",
                "ProposalRecorded",
                {"proposal_id": "legacy:proposal", "evaluated_world_revision": 0},
            )
        ],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    ledger.commit(
        [
            audit_event(
                "legacy-acceptance",
                "AcceptanceRecorded",
                {
                    "status": "rejected",
                    "acceptance_id": "legacy:acceptance",
                    "proposal_id": "legacy:proposal",
                    "evaluated_world_revision": 0,
                },
            )
        ],
        expected_world_revision=0,
        expected_deliberation_revision=1,
    )
    ledger.close()

    with sqlite3.connect(path) as connection:
        raw_event = json.loads(
            connection.execute(
                "SELECT event_json FROM world_v2_events WHERE event_id = ?",
                ("legacy-acceptance",),
            ).fetchone()[0]
        )
        raw_event["payload_json"] = json.dumps(
            legacy_payload, sort_keys=True, separators=(",", ":")
        )
        raw_event["payload_hash"] = hashlib.sha256(
            raw_event["payload_json"].encode("utf-8")
        ).hexdigest()
        encoded_event = json.dumps(
            raw_event,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        )
        connection.execute(
            "UPDATE world_v2_events SET event_json = ?, event_hash = ? WHERE event_id = ?",
            (
                encoded_event,
                hashlib.sha256(encoded_event.encode("utf-8")).hexdigest(),
                "legacy-acceptance",
            ),
        )
        raw_state = json.loads(read_head_state_json(connection, "world-sqlite-test"))
        for key in ("proposal_ids", "proposal_revisions", "acceptance_decisions"):
            raw_state.pop(key, None)
        strip_v16_state_fields(raw_state)
        acceptance_ref = next(
            item
            for item in raw_state["committed_world_event_refs"]
            if item["event_id"] == "legacy-acceptance"
        )
        acceptance_ref["payload_hash"] = raw_event["payload_hash"]
        acceptance_ref.pop("continuation_refs", None)
        legacy_state = ReducerState.model_validate_json(
            json.dumps(raw_state, separators=(",", ":"))
        )
        semantic = legacy_state.semantic_payload(
            world_id="world-sqlite-test",
            world_revision=1,
            reducer_bundle_version="world-v2-reducers.3",
        )
        semantic.pop("appraisals")
        semantic.pop("affect_baselines")
        semantic.pop("affect_episodes")
        semantic.pop("relationship_signals")
        semantic.pop("relationship_adjustments")
        semantic.pop("relationship_states")
        semantic.pop("boundaries")
        semantic.pop("message_observations")
        semantic.pop("operator_observations")
        semantic.pop("actor_authorities")
        semantic.pop("actor_authority_transitions")
        semantic.pop("consumed_actor_root_nonces")
        for key in (
            "capability_grants",
            "capability_transitions",
            "consent_grants",
            "consent_transitions",
            "privacy_policies",
            "privacy_transitions",
            "consumed_authorization_root_nonces",
            "consumed_authorization_challenge_ids",
            "consumed_authorization_source_ids",
        ):
            semantic.pop(key)
        for ref in semantic["committed_world_event_refs"]:
            ref.pop("continuation_refs", None)
        legacy_hash = hashlib.sha256(
            json.dumps(
                semantic,
                ensure_ascii=False,
                sort_keys=True,
                separators=(",", ":"),
            ).encode("utf-8")
        ).hexdigest()
        connection.execute(
            """UPDATE world_v2_heads
               SET state_json = ?, semantic_hash = ?, reducer_bundle_version = ?
               WHERE world_id = ?""",
            (
                json.dumps(raw_state, separators=(",", ":")),
                legacy_hash,
                "world-v2-reducers.3",
                "world-sqlite-test",
            ),
        )

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert reopened.project().acceptance_decisions == ()
    assert reopened.project().committed_world_event_refs[-1].event_type == (
        "LegacyAcceptanceAuditRecorded"
    )
    assert reopened.rebuild() == reopened.project()
    reopened.close()


def test_sqlite_project_normalizes_malformed_head_as_integrity_error(tmp_path) -> None:
    path = tmp_path / "world-v2.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.close()
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE world_v2_heads SET world_revision = 'not-an-integer'")

    with pytest.raises(LedgerIntegrityError, match="cursor"):
        SQLiteWorldLedger(path=path, world_id="world-sqlite-test")


def test_sqlite_checkpoint_hash_binds_full_projection_cursor(tmp_path) -> None:
    path = tmp_path / "world-v2-cursor-tamper.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [event("event-cursor", "obs-cursor")],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    ledger.close()
    with sqlite3.connect(path) as connection:
        connection.execute(
            "UPDATE world_v2_heads SET deliberation_revision = 9, ledger_sequence = 9"
        )

    with pytest.raises(LedgerIntegrityError, match="state hash"):
        SQLiteWorldLedger(path=path, world_id="world-sqlite-test")


def test_sqlite_head_preserves_authorized_actions_across_restart(tmp_path) -> None:
    path = tmp_path / "world-v2.sqlite3"
    action = Action(
        schema_version="world-v2.1",
        action_id="action-1",
        world_id="world-sqlite-test",
        logical_time=NOW,
        created_at=NOW,
        trace_id="trace-action-1",
        causation_id="acceptance-1",
        correlation_id="conversation-1",
        kind="reply",
        layer="external_action",
        intent_ref="intent-1",
        actor="companion:test",
        target="user:test",
        payload_ref="payload:1",
        payload_hash="sha256:payload-1",
        idempotency_key="world-sqlite-test:intent-1:reply",
        budget_reservation_id="budget-1",
        state="authorized",
        recovery_policy="effect_once",
    )
    authorized = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event-action-authorized-1",
        world_id="world-sqlite-test",
        event_type="ActionAuthorized",
        logical_time=NOW,
        created_at=NOW,
        actor="system:acceptance",
        source="acceptance",
        trace_id="trace-action-1",
        causation_id="acceptance-1",
        correlation_id="conversation-1",
        idempotency_key="action-authorized:action-1",
        payload={"action": action.model_dump(mode="json")},
    )
    reservation = BudgetReservation(
        reservation_id="budget-1",
        account_id="budget-account-chat",
        action_id="action-1",
        category="chat",
        amount_limit=10_000,
    )
    account = BudgetAccount(
        account_id="budget-account-chat",
        category="chat",
        window_id="test-window",
        limit=1_000_000,
    )
    configured = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event-budget-account-configured",
        world_id="world-sqlite-test",
        event_type="BudgetAccountConfigured",
        logical_time=NOW,
        created_at=NOW,
        actor="system:acceptance",
        source="acceptance",
        trace_id="trace-action-1",
        causation_id="acceptance-1",
        correlation_id="conversation-1",
        idempotency_key="budget-account:chat:test-window",
        payload={"account": account.model_dump(mode="json")},
    )
    reserved = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event-budget-reserved-1",
        world_id="world-sqlite-test",
        event_type="BudgetReserved",
        logical_time=NOW,
        created_at=NOW,
        actor="system:acceptance",
        source="acceptance",
        trace_id="trace-action-1",
        causation_id="acceptance-1",
        correlation_id="conversation-1",
        idempotency_key="budget-reserved:budget-1",
        payload={"reservation": reservation.model_dump(mode="json")},
    )

    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [configured, reserved, authorized],
        commit_id="commit-action-1",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    ledger.close()

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    assert reopened.project().actions == (action,)
    assert reopened.rebuild() == reopened.project()
    reopened.close()


def test_budget_overrun_with_other_reservations_survives_restart(tmp_path) -> None:
    path = tmp_path / "world-v2-budget-overrun.sqlite3"

    def domain_event(event_id: str, event_type: str, payload: dict[str, object]):
        return WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=event_id,
            world_id="world-sqlite-test",
            event_type=event_type,
            logical_time=NOW,
            created_at=NOW,
            actor="system:test",
            source="test",
            trace_id="trace-budget-overrun",
            causation_id="acceptance-budget-overrun",
            correlation_id="conversation-budget-overrun",
            idempotency_key=event_id,
            payload=payload,
        )

    account = BudgetAccount(
        account_id="account-chat",
        category="chat",
        window_id="window-1",
        limit=100,
    )
    first = BudgetReservation(
        reservation_id="reservation-1",
        account_id=account.account_id,
        action_id="action-1",
        category="chat",
        amount_limit=60,
    )
    second = BudgetReservation(
        reservation_id="reservation-2",
        account_id=account.account_id,
        action_id="action-2",
        category="chat",
        amount_limit=40,
    )
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger.commit(
        [
            domain_event(
                "event-account",
                "BudgetAccountConfigured",
                {"account": account.model_dump(mode="json")},
            ),
            domain_event(
                "event-reservation-1",
                "BudgetReserved",
                {"reservation": first.model_dump(mode="json")},
            ),
            domain_event(
                "event-reservation-2",
                "BudgetReserved",
                {"reservation": second.model_dump(mode="json")},
            ),
        ],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    settlement = BudgetSettlement(
        settlement_id="settlement-1",
        reservation_id=first.reservation_id,
        action_id=first.action_id,
        result_id="result-1",
        state="settled",
        cost_actual=120,
        cost_delta=120,
    )
    ledger.commit(
        [
            domain_event(
                "event-settlement",
                "BudgetSettled",
                {"settlement": settlement.model_dump(mode="json")},
            )
        ],
        expected_world_revision=3,
        expected_deliberation_revision=0,
    )
    ledger.close()

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    projection = reopened.project()
    assert projection.budget_accounts[0].spent == 120
    assert projection.budget_accounts[0].reserved == 40
    assert projection.budget_accounts[0].overrun == 20
    assert reopened.rebuild() == projection
    reopened.close()


def test_empty_aspirations_stay_out_of_durable_state_bytes_and_hash() -> None:
    """A field added within one bundle must not invalidate pre-existing heads.

    ``aspirations`` joined ``ReducerState`` without a reducer-bundle bump, so
    worlds persisted before the field existed must recompute byte-identical
    state hashes.  An empty tuple therefore stays out of the durable dump
    entirely; the key may appear only once a world actually plants one.
    """

    dumped = SQLiteWorldLedger._state_dump(ReducerState())

    assert "aspirations" not in dumped
    assert '"aspirations"' not in SQLiteWorldLedger._encode_state(ReducerState())


def _legacy_expression_plan_manifest_without_revisit() -> ExpressionPlanManifestRef:
    digest = "a" * 64
    hashed = "sha256:" + digest
    action = Action(
        schema_version="world-v2.1",
        action_id="action:legacy-manifest",
        world_id="world-sqlite-test",
        logical_time=NOW,
        created_at=NOW,
        trace_id="trace-legacy-manifest",
        causation_id="event:proposal:legacy",
        correlation_id="conversation-legacy",
        kind="reply",
        layer="external_action",
        intent_ref="proposal:legacy:intent:1",
        actor="companion:test",
        target="user:test",
        payload_ref="payload:legacy:1",
        payload_hash=hashed,
        idempotency_key="world-sqlite-test:intent:1:reply",
        budget_reservation_id="reservation:legacy",
        state="authorized",
        recovery_policy="effect_once",
    )
    reservation = BudgetReservation(
        reservation_id="reservation:legacy",
        account_id="budget-account-chat",
        action_id=action.action_id,
        category="chat",
        amount_limit=10_000,
    )
    beat = ExpressionPlanManifestBeatRef(
        beat_id="beat:legacy:1",
        payload_ref="payload:legacy:1",
        payload_hash=hashed,
        text="先这样。",
        content_type="text/plain",
        cancel_policy="never",
        reconsider_policy="never",
        merge_policy="never",
        intent_id="intent:1",
        intent_hash=digest,
        message_hash=digest,
        beat_hash=digest,
        reservation=reservation,
        reservation_hash=digest,
        action=action,
        action_hash=digest,
    )
    return ExpressionPlanManifestRef(
        acceptance_id="acceptance:legacy",
        proposal_id="proposal:legacy",
        proposal_event_ref="event:proposal:legacy",
        proposal_event_payload_hash=digest,
        proposal_hash=hashed,
        evaluated_world_revision=1,
        policy_digest=digest,
        expression_change_id="change:legacy",
        expression_change_hash=hashed,
        plan_id="plan:legacy",
        ordering_policy="in_order",
        terminal_policy="complete",
        beats=(beat,),
        manifest_hash=digest,
        acceptance_event_ref="event:acceptance:legacy",
        acceptance_event_payload_hash=digest,
        recorded_at_world_revision=2,
    )


def test_absent_manifest_revisit_stays_out_of_durable_dump_and_hash() -> None:
    """A nested field added within one bundle must not invalidate old heads.

    ``revisit`` joined ``ExpressionPlanManifestRef`` inside
    ``world-v2-reducers.56``.  Legacy manifest JSON that never had the key
    must round-trip to a dump that still omits it, so the current-bundle
    state hash stays byte-identical.
    """

    manifest = _legacy_expression_plan_manifest_without_revisit()
    assert manifest.revisit is None
    assert "revisit" not in manifest.model_dump(mode="json")
    assert "revisit" not in _json_ready_item(manifest)
    assert "revisit" not in _expression_plan_manifest_semantic_dump(manifest)

    legacy_json = manifest.model_dump(mode="json")
    legacy_json.pop("revisit", None)
    restored = ExpressionPlanManifestRef.model_validate_json(
        json.dumps(legacy_json, ensure_ascii=False, separators=(",", ":"))
    )
    restored_dump = restored.model_dump(mode="json")
    assert "revisit" not in restored_dump
    assert restored_dump == legacy_json

    state = ReducerState.model_construct(expression_plan_manifests=(restored,))
    dumped = SQLiteWorldLedger._state_dump(state)
    assert "revisit" not in dumped["expression_plan_manifests"][0]
    encoded = SQLiteWorldLedger._encode_state(state)
    round_tripped = ReducerState.model_validate_json(encoded)
    assert SQLiteWorldLedger._state_dump(round_tripped) == dumped
    assert SQLiteWorldLedger._encode_state(round_tripped) == encoded


def test_fact_history_subject_query_uses_ordered_index_without_temp_sort(
    tmp_path,
) -> None:
    ledger = SQLiteWorldLedger(
        path=tmp_path / "fact-history-query-plan.sqlite3",
        world_id="world-sqlite-test",
    )
    plan = ledger._connection.execute(  # noqa: SLF001 - query-plan regression seam
        """
        EXPLAIN QUERY PLAN
        SELECT event_id, ledger_sequence
        FROM world_v2_events
        WHERE world_id = ?
          AND ledger_sequence <= ?
          AND json_extract(event_json, '$.event_type')
              IN ('FactCorrected', 'FactWithdrawn')
          AND json_extract(
                json_extract(event_json, '$.payload_json'),
                '$.fact_before.values.subject_ref'
              ) = ?
        ORDER BY ledger_sequence DESC
        LIMIT ?
        """,
        ("world-sqlite-test", 100, "user:one", 32),
    ).fetchall()
    details = tuple(str(row["detail"]) for row in plan)

    assert any("world_v2_events_fact_history_lookup" in item for item in details)
    assert all("USE TEMP B-TREE" not in item for item in details)
    ledger.close()


@pytest.mark.parametrize("sqlite", [False, True])
def test_event_page_uses_event_sequence_when_one_commit_spans_pages(tmp_path, sqlite):
    from companion_daemon.world_v2.ledger import WorldLedger

    ledger = (SQLiteWorldLedger(path=tmp_path / "pages.sqlite", world_id="world-sqlite-test") if sqlite
              else WorldLedger.in_memory(world_id="world-sqlite-test"))
    try:
        ledger.commit((event("page:a", "observation:a"), event("page:b", "observation:b")),
                      expected_world_revision=0, expected_deliberation_revision=0)
        state = ledger.project()
        cursor = ProjectionCursor(world_revision=state.world_revision, deliberation_revision=state.deliberation_revision,
                                  ledger_sequence=state.ledger_sequence)
        first = ledger.events_after(cursor=cursor, after_sequence=0, event_types=frozenset({"ObservationRecorded"}), limit=1)
        second = ledger.events_after(cursor=cursor, after_sequence=first[-1][0], event_types=frozenset({"ObservationRecorded"}), limit=1)
        assert [(seq, e.event_id) for seq, e in (*first, *second)] == [(1, "page:a"), (2, "page:b")]
        assert ledger.events_after(cursor=cursor, after_sequence=2, event_types=frozenset({"ObservationRecorded"}), limit=1) == ()
    finally:
        if sqlite:
            ledger.close()



@pytest.fixture
def cold_history_case(tmp_path):
    ledger = SQLiteWorldLedger(path=tmp_path / "cold.sqlite", world_id="world-sqlite-test")
    ledger.commit(
        [event("cold-1", "cold-obs-1")],
        commit_id="cold-1",
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    historical = ledger.project()
    cursor = ProjectionCursor(
        world_revision=historical.world_revision,
        deliberation_revision=0,
        ledger_sequence=historical.ledger_sequence,
    )
    ledger.commit(
        [event("cold-2", "cold-obs-2")],
        commit_id="cold-2",
        expected_world_revision=1,
        expected_deliberation_revision=0,
    )
    ledger._historical_projection_cache.clear()
    ledger._historical_replay_prefix_cache.clear()
    try:
        yield ledger, cursor, historical
    finally:
        ledger.close()


def test_cold_history_does_not_hold_the_live_head_or_append_lock(cold_history_case, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    ledger, cursor, historical = cold_history_case
    started, release = Event(), Event()
    original = SQLiteWorldLedger._replay_locked

    def paused(self, **kwargs):
        started.set()
        assert release.wait(5)
        return original(self, **kwargs)

    monkeypatch.setattr(SQLiteWorldLedger, "_replay_locked", paused)
    with ThreadPoolExecutor(max_workers=3) as pool:
        cold = pool.submit(ledger.project_at, cursor)
        assert started.wait(2)
        try:
            current = pool.submit(ledger.project).result(timeout=1)
            assert current.observation_refs == ("cold-obs-1", "cold-obs-2")
            pool.submit(
                ledger.commit,
                [event("cold-3", "cold-obs-3")],
                commit_id="cold-3",
                expected_world_revision=2,
                expected_deliberation_revision=0,
            ).result(timeout=1)
        finally:
            release.set()
        assert cold.result(timeout=3) == historical
    assert ledger.project().observation_refs == ("cold-obs-1", "cold-obs-2", "cold-obs-3")


def test_historical_reader_is_read_only_and_close_waits_for_it(cold_history_case, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
    from threading import Event

    ledger, cursor, historical = cold_history_case
    started, release = Event(), Event()
    original = SQLiteWorldLedger._replay_locked

    def paused(self, **kwargs):
        with pytest.raises(sqlite3.OperationalError):
            self._connection.execute("CREATE TEMP TABLE forbidden(v)")
        started.set()
        assert release.wait(5)
        return original(self, **kwargs)

    monkeypatch.setattr(SQLiteWorldLedger, "_replay_locked", paused)
    with ThreadPoolExecutor(max_workers=2) as pool:
        cold = pool.submit(ledger.project_at, cursor)
        assert started.wait(2)
        closing = pool.submit(ledger.close)
        try:
            with pytest.raises(FutureTimeout):
                closing.result(timeout=0.1)
        finally:
            release.set()
        assert cold.result(timeout=3) == historical
        closing.result(timeout=3)


def test_history_changed_during_snapshot_is_not_cached_or_returned(cold_history_case, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    ledger, cursor, _ = cold_history_case
    started, release = Event(), Event()
    original = SQLiteWorldLedger._replay_locked

    def paused(self, **kwargs):
        started.set()
        assert release.wait(5)
        return original(self, **kwargs)

    monkeypatch.setattr(SQLiteWorldLedger, "_replay_locked", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        cold = pool.submit(ledger.project_at, cursor)
        assert started.wait(2)
        try:
            with sqlite3.connect(ledger._database_path) as other:
                other.execute(
                    "UPDATE world_v2_events SET event_hash=? WHERE event_id=?", ("0" * 64, "cold-1")
                )
        finally:
            release.set()
        with pytest.raises(LedgerIntegrityError):
            cold.result(timeout=3)
    assert (
        cursor.world_revision,
        cursor.deliberation_revision,
        cursor.ledger_sequence,
    ) not in ledger._historical_projection_cache


def test_nested_historical_validation_retains_the_atomic_writer_view(
    cold_history_case, monkeypatch
):
    ledger, cursor, historical = cold_history_case
    receivers = []
    original = SQLiteWorldLedger._replay_locked

    def tracked(self, **kwargs):
        receivers.append(self)
        return original(self, **kwargs)

    monkeypatch.setattr(SQLiteWorldLedger, "_replay_locked", tracked)
    with ledger._thread_lock:
        assert ledger.project_at(cursor) == historical
    assert receivers == [ledger]


def test_wal_maintenance_triggers_truncate_when_idle_and_applies_noop_backoff(
    tmp_path, monkeypatch
) -> None:
    import companion_daemon.world_v2.sqlite_ledger as ledger_mod

    path = tmp_path / "wal-truncate-backoff.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    wal_path = path.parent / (path.name + "-wal")
    try:
        ledger.commit(
            [event("event-wal-1", "obs-wal-1")],
            commit_id="commit-wal-1",
            expected_world_revision=0,
            expected_deliberation_revision=0,
        )
        assert wal_path.stat().st_size > 0
        # When idle, reaching threshold_bytes runs TRUNCATE and shrinks the WAL file.
        idle = ledger.maintain_wal_if_needed(threshold_bytes=1, min_interval_seconds=0)
        assert idle.status == "checkpointed"
        assert idle.wal_bytes_after < idle.wal_bytes_before
        assert ledger._wal_noop_backoff_until_monotonic == 0.0

        # Pin an external reader snapshot so TRUNCATE cannot shrink the WAL,
        # triggering the 12x no-op backoff window.
        clock_now = [ledger_mod.time.monotonic() + 10.0]
        monkeypatch.setattr(ledger_mod.time, "monotonic", lambda: clock_now[0])
        ledger.commit(
            [event("event-wal-2", "obs-wal-2")],
            commit_id="commit-wal-2",
            expected_world_revision=1,
            expected_deliberation_revision=0,
        )
        reader = sqlite3.connect(str(path), isolation_level=None)
        try:
            reader.execute("BEGIN DEFERRED")
            reader.execute("SELECT COUNT(*) FROM world_v2_events").fetchone()
            ledger.commit(
                [event("event-wal-3", "obs-wal-3")],
                commit_id="commit-wal-3",
                expected_world_revision=2,
                expected_deliberation_revision=0,
            )
            noop = ledger.maintain_wal_if_needed(threshold_bytes=1024, min_interval_seconds=2.0)
            assert noop.wal_bytes_before >= 1024
            assert noop.wal_bytes_after >= noop.wal_bytes_before
            expected_backoff_until = clock_now[0] + 24.0
            assert ledger._wal_noop_backoff_until_monotonic == pytest.approx(expected_backoff_until)

            # Within the 12x window (+5s < +24s) with threshold <= wal_bytes < 4*threshold -> skipped by backoff.
            clock_now[0] += 5.0
            skipped = ledger.maintain_wal_if_needed(
                threshold_bytes=noop.wal_bytes_after, min_interval_seconds=2.0
            )
            assert skipped.status == "skipped"
        finally:
            reader.rollback()
            reader.close()
    finally:
        ledger.close()


def test_lookup_event_commits_matches_single_lookup_and_verifies_multi_event_commits(
    tmp_path,
) -> None:
    path = tmp_path / "batch-commits.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    ledger_closed = False
    try:
        ledger.commit(
            [event("batch-1", "obs-batch-1"), event("batch-2", "obs-batch-2")],
            commit_id="commit-batch-12",
            expected_world_revision=0,
            expected_deliberation_revision=0,
        )
        ledger.commit(
            [event("batch-3", "obs-batch-3")],
            commit_id="commit-batch-3",
            expected_world_revision=2,
            expected_deliberation_revision=0,
        )
        ledger.close()
        ledger_closed = True
        reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
        try:
            requested = ["batch-1", "batch-2", "missing-id", "batch-3", "batch-1"]
            batched = reopened.lookup_event_commits(requested)
            assert set(batched.keys()) == {"batch-1", "batch-2", "missing-id", "batch-3"}
            assert batched["missing-id"] is None
            for eid in ("batch-1", "batch-2", "batch-3"):
                single = reopened.lookup_event_commit(eid)
                assert batched[eid] == single
        finally:
            reopened.close()
    finally:
        if not ledger_closed:
            ledger.close()


def test_replay_state_checkpoints_not_created_below_8192_interval(tmp_path) -> None:
    import companion_daemon.world_v2.sqlite_ledger as ledger_mod

    assert ledger_mod._REPLAY_CHECKPOINT_INTERVAL == 8192
    path = tmp_path / "ckpt-small.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    try:
        for i in range(25):
            ledger.commit(
                [event(f"small-ev-{i}", f"small-obs-{i}")],
                commit_id=f"small-commit-{i}",
                expected_world_revision=i,
                expected_deliberation_revision=0,
            )
        count = ledger._connection.execute(
            "SELECT COUNT(*) FROM replay_state_checkpoints WHERE world_id = ?",
            ("world-sqlite-test",),
        ).fetchone()[0]
        assert count == 0
    finally:
        ledger.close()


def test_replay_state_checkpoints_accelerate_reopened_replay_and_persist_through_views(
    tmp_path, monkeypatch
) -> None:
    import companion_daemon.world_v2.sqlite_ledger as ledger_mod

    monkeypatch.setattr(ledger_mod, "_REPLAY_CHECKPOINT_INTERVAL", 16)
    path = tmp_path / "ckpt-accel.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    try:
        seq_cursor: dict[int, ProjectionCursor] = {}
        world_rev = 0
        # 1..30 single commits (hits checkpoint 16)
        for i in range(1, 31):
            res = ledger.commit(
                [event(f"ckpt-ev-{i}", f"ckpt-obs-{i}")],
                commit_id=f"ckpt-commit-{i}",
                expected_world_revision=world_rev,
                expected_deliberation_revision=0,
            )
            world_rev = res.world_revision
            seq_cursor[res.ledger_sequence] = ProjectionCursor(
                world_revision=res.world_revision,
                deliberation_revision=res.deliberation_revision,
                ledger_sequence=res.ledger_sequence,
            )
        # 31..36 in one batch spanning boundary 32 cleanly so seq=35 is historical
        batch_events = [event(f"ckpt-ev-{i}", f"ckpt-obs-{i}") for i in range(31, 37)]
        res_batch = ledger.commit(
            batch_events,
            commit_id="ckpt-commit-batch-31-36",
            expected_world_revision=world_rev,
            expected_deliberation_revision=0,
        )
        seq_cursor[35] = ProjectionCursor(
            world_revision=35,
            deliberation_revision=0,
            ledger_sequence=35,
        )
        seq_cursor[32] = ProjectionCursor(
            world_revision=32,
            deliberation_revision=0,
            ledger_sequence=32,
        )
        seq_cursor[16] = ProjectionCursor(
            world_revision=16,
            deliberation_revision=0,
            ledger_sequence=16,
        )
        seqs = [
            int(r[0])
            for r in ledger._connection.execute(
                "SELECT ledger_sequence FROM replay_state_checkpoints WHERE world_id = ? ORDER BY ledger_sequence",
                ("world-sqlite-test",),
            )
        ]
        assert seqs == [16, 32]
    finally:
        ledger.close()

    # Reopen cold: project_at(35) starts from checkpoint 32 -> replays ONLY 3 events (33, 34, 35)
    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    try:
        before = reopened.performance_counters()
        proj_35 = reopened.project_at(seq_cursor[35])
        after = reopened.performance_counters()
        assert after.replayed_events - before.replayed_events == 3
        assert len(proj_35.observation_refs) == 35

        # Exact boundary cursor 32 replays 0 events
        reopened._historical_replay_prefix_cache.clear()
        reopened._historical_projection_cache.clear()
        before_32 = reopened.performance_counters()
        proj_32 = reopened.project_at(seq_cursor[32])
        after_32 = reopened.performance_counters()
        assert after_32.replayed_events - before_32.replayed_events == 0
        assert len(proj_32.observation_refs) == 32

        # Delete checkpoint 32 -> cold read-only snapshot project_at(35) starts from 16 and backfills 32
        reopened._connection.execute(
            "DELETE FROM replay_state_checkpoints WHERE world_id = ? AND ledger_sequence = 32",
            ("world-sqlite-test",),
        )
        reopened._connection.commit()
        reopened._historical_replay_prefix_cache.clear()
        reopened._historical_projection_cache.clear()
        proj_35_backfill = reopened.project_at(seq_cursor[35])
        assert proj_35_backfill == proj_35
        seqs_after = [
            int(r[0])
            for r in reopened._connection.execute(
                "SELECT ledger_sequence FROM replay_state_checkpoints WHERE world_id = ? ORDER BY ledger_sequence",
                ("world-sqlite-test",),
            )
        ]
        assert seqs_after == [16, 32]

        # Below checkpoint threshold (< 16) never uses checkpoints
        reopened._historical_replay_prefix_cache.clear()
        reopened._historical_projection_cache.clear()
        cursor_10 = ProjectionCursor(world_revision=10, deliberation_revision=0, ledger_sequence=10)
        before_10 = reopened.performance_counters()
        proj_10 = reopened.project_at(cursor_10)
        after_10 = reopened.performance_counters()
        assert after_10.replayed_events - before_10.replayed_events == 10
        assert len(proj_10.observation_refs) == 10
    finally:
        reopened.close()


def test_replay_state_checkpoints_fail_closed_on_tamper(tmp_path, monkeypatch) -> None:
    import companion_daemon.world_v2.sqlite_ledger as ledger_mod

    monkeypatch.setattr(ledger_mod, "_REPLAY_CHECKPOINT_INTERVAL", 16)
    path = tmp_path / "ckpt-tamper.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    try:
        for i in range(20):
            ledger.commit(
                [event(f"tamper-ev-{i}", f"tamper-obs-{i}")],
                commit_id=f"tamper-commit-{i}",
                expected_world_revision=i,
                expected_deliberation_revision=0,
            )
        target_cursor = ProjectionCursor(
            world_revision=18, deliberation_revision=0, ledger_sequence=18
        )
    finally:
        ledger.close()

    # Case 1: Tamper blob bytes without updating hash
    conn = sqlite3.connect(str(path))
    row = conn.execute(
        "SELECT * FROM replay_state_checkpoints WHERE world_id = ? AND ledger_sequence = 16",
        ("world-sqlite-test",),
    ).fetchone()
    orig_blob = bytes(row[-1])
    conn.execute(
        "UPDATE replay_state_checkpoints SET state_compressed = ? WHERE world_id = ? AND ledger_sequence = 16",
        (orig_blob[:-1] + bytes([orig_blob[-1] ^ 0xFF]), "world-sqlite-test"),
    )
    conn.commit()
    conn.close()

    reopened = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    try:
        with pytest.raises(LedgerIntegrityError):
            reopened.project_at(target_cursor)
    finally:
        reopened.close()

    # Case 2: Restore blob, tamper event_id without fixing checkpoint_sha256
    conn = sqlite3.connect(str(path))
    conn.execute(
        "UPDATE replay_state_checkpoints SET state_compressed = ?, event_id = 'forged-event-id' WHERE world_id = ? AND ledger_sequence = 16",
        (orig_blob, "world-sqlite-test"),
    )
    conn.commit()
    conn.close()

    reopened2 = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    try:
        with pytest.raises(LedgerIntegrityError):
            reopened2.project_at(target_cursor)
    finally:
        reopened2.close()

    # Case 3: Re-sign checkpoint_sha256 with forged world_revision mismatched against world_v2_events
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    r = dict(
        conn.execute(
            "SELECT * FROM replay_state_checkpoints WHERE world_id = ? AND ledger_sequence = 16",
            ("world-sqlite-test",),
        ).fetchone()
    )
    forged_world_rev = 999
    forged_sha = ledger_mod._checkpoint_row_sha256(
        world_id="world-sqlite-test",
        target_schema_version=r["target_schema_version"],
        reducer_bundle_version=r["reducer_bundle_version"],
        ledger_sequence=16,
        world_revision=forged_world_rev,
        deliberation_revision=r["deliberation_revision"],
        event_id="tamper-ev-15",
        event_hash=r["event_hash"],
        epoch_binding_mode=r["epoch_binding_mode"],
        legacy_trigger_sources_json=r["legacy_trigger_sources_json"],
        legacy_settlement_sources_json=r["legacy_settlement_sources_json"],
        state_compressed_sha256=r["state_compressed_sha256"],
    )
    conn.execute(
        """UPDATE replay_state_checkpoints
           SET event_id = 'tamper-ev-15', world_revision = ?, checkpoint_sha256 = ?
           WHERE world_id = ? AND ledger_sequence = 16""",
        (forged_world_rev, forged_sha, "world-sqlite-test"),
    )
    conn.commit()
    conn.close()

    reopened3 = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    try:
        with pytest.raises(LedgerIntegrityError):
            reopened3.project_at(target_cursor)
    finally:
        reopened3.close()


def test_recent_events_by_type_multi_type_covering_index_and_tz_order(tmp_path) -> None:
    from zoneinfo import ZoneInfo

    path = tmp_path / "recent-events.sqlite3"
    ledger = SQLiteWorldLedger(path=path, world_id="world-sqlite-test")
    shanghai = ZoneInfo("Asia/Shanghai")
    try:
        t_old = datetime(2026, 8, 1, 10, 0, tzinfo=shanghai)
        t_mid = datetime(2026, 8, 2, 10, 0, tzinfo=shanghai)
        t_new = datetime(2026, 8, 2, 12, 0, tzinfo=shanghai)

        def make_obs(eid: str, oid: str, ts: datetime) -> WorldEvent:
            return WorldEvent.from_payload(
                schema_version="world-v2.1",
                event_id=eid,
                world_id="world-sqlite-test",
                event_type="ObservationRecorded",
                logical_time=ts,
                created_at=ts,
                actor="system:test",
                source="test",
                trace_id=f"trace:{eid}",
                causation_id=f"cause:{eid}",
                correlation_id=f"corr:{eid}",
                idempotency_key=eid,
                payload={"observation_id": oid},
            )

        def make_clock(eid: str, origin: datetime, target: datetime) -> WorldEvent:
            return WorldEvent.from_payload(
                schema_version="world-v2.1",
                event_id=eid,
                world_id="world-sqlite-test",
                event_type="ClockAdvanced",
                logical_time=target,
                created_at=target,
                actor="clock:runtime",
                source="clock_runtime",
                trace_id=f"trace:{eid}",
                causation_id=f"cause:{eid}",
                correlation_id=f"corr:{eid}",
                idempotency_key=eid,
                payload={
                    "logical_time_from": origin.isoformat(),
                    "logical_time_to": target.isoformat(),
                },
            )

        ledger.commit(
            [
                WorldEvent.from_payload(
                    schema_version="world-v2.1",
                    event_id="ev-0-start",
                    world_id="world-sqlite-test",
                    event_type="WorldStarted",
                    logical_time=t_old,
                    created_at=t_old,
                    actor="system:test",
                    source="test",
                    trace_id="trace:start",
                    causation_id="cause:start",
                    correlation_id="corr:start",
                    idempotency_key="ev-0-start",
                    payload={},
                ),
                make_obs("ev-1-old", "obs-1", t_old),
                make_clock("ev-2-clk", t_old, t_mid),
                make_obs("ev-3-mid", "obs-3", t_mid),
                make_clock("ev-4-clk", t_mid, t_new),
                make_obs("ev-5-new", "obs-5", t_new),
            ],
            commit_id="commit-recent-1",
            expected_world_revision=0,
            expected_deliberation_revision=0,
        )

        # Single type + limit
        obs_recent = ledger.recent_events_by_type(
            event_types=frozenset({"ObservationRecorded"}), since=t_mid, limit=1
        )
        assert [e.event_id for e in obs_recent] == ["ev-5-new"]

        # Multi-type UNION ALL preserves chronological ascending order of top-K most recent
        multi = ledger.recent_events_by_type(
            event_types=frozenset({"ObservationRecorded", "ClockAdvanced"}),
            since=t_mid,
            limit=3,
        )
        assert [e.event_id for e in multi] == ["ev-3-mid", "ev-4-clk", "ev-5-new"]

        # Verify SQLite uses the covering expression index
        plan = ledger._connection.execute(
            """EXPLAIN QUERY PLAN
               SELECT event_id, ledger_sequence FROM world_v2_events
               WHERE world_id = ?
                 AND json_extract(event_json, '$.event_type') = ?
                 AND json_extract(event_json, '$.logical_time') >= ?
               ORDER BY ledger_sequence DESC
               LIMIT ?""",
            ("world-sqlite-test", "ObservationRecorded", t_mid.isoformat(), 10),
        ).fetchall()
        assert any(
            "world_v2_events_type_logical_time_sequence_lookup" in " ".join(str(x) for x in row)
            and "COVERING INDEX" in " ".join(str(x) for x in row)
            for row in plan
        )
    finally:
        ledger.close()
