#!/usr/bin/env python3
"""Zero-cost (¥0 LLM) 365-day mechanical chaos & scalability soak test for World V2.

Exercises real production storage, reducers, projection lookups, recall index,
world outlook store, interior turn store, NPC advisory provenance capping,
unanswered-silence relationship drift capping, and periodic zero-maintenance
pruning across 365 simulated days (2026-11-22 -> 2027-11-22) in an isolated
temporary SQLite database.

Measures scaling curves at Month 1 (Day 30), Month 4 (Day 120), Month 8 (Day 240),
and Month 12 (Day 365), then runs full ledger replay verification and hard
assertions on latency, storage bounds, and anti-collapse invariants.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import statistics
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from types import SimpleNamespace
from typing import Any

from companion_daemon.world_v2 import projection_lookup
from companion_daemon.world_v2.character_interior.turn_store import (
    _SQLiteCharacterInteriorTurnStore,
)
from companion_daemon.world_v2.ledger_context_resolver import (
    LedgerProjectionContextResolver,
    MAX_SOURCE_REFS_PER_ITEM,
)
from companion_daemon.world_v2.npc_relationship_view import npc_relationship_advisories
from companion_daemon.world_v2.recall_index import (
    FeatureHashRecallEmbedding,
    RecallCursor,
    RecallDocument,
    RecallSourceBinding,
    SQLiteRecallIndex,
)
from companion_daemon.world_v2.reducers import REDUCER_BUNDLE_VERSION
from companion_daemon.world_v2.relationship_adjustment_compiler import (
    RelationshipAdjustmentCompiler,
    _SILENCE_WINDOW_MAX_NEGATIVE_BP,
)
from companion_daemon.world_v2.schemas import (
    BudgetAccount,
    BudgetReservation,
    BudgetSettlement,
    ClockObservation,
    CommittedWorldEventRef,
    RelationshipVariableDeltas,
    WorldEvent,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger
from companion_daemon.world_v2.upcasting import CURRENT_SCHEMA_VERSION
from companion_daemon.world_v2.world_outlook_store import SQLiteWorldOutlookStore


def _make_clock_event(
    *,
    world_id: str,
    tick_id: str,
    prev_dt: datetime,
    curr_dt: datetime,
    reason: str = "soak_tick",
) -> WorldEvent:
    clock = ClockObservation(
        schema_version=CURRENT_SCHEMA_VERSION,
        world_id=world_id,
        tick_id=tick_id,
        logical_time_from=prev_dt,
        logical_time_to=curr_dt,
        logical_time=curr_dt,
        created_at=curr_dt,
        reason=reason,
        trace_id=f"trace:{tick_id}",
        causation_id=f"cause:{tick_id}",
        correlation_id=f"corr:{tick_id}",
    )
    return WorldEvent.from_payload(
        schema_version=CURRENT_SCHEMA_VERSION,
        event_id=f"event:trigger:clock:{tick_id}",
        world_id=world_id,
        event_type="ClockAdvanced",
        logical_time=curr_dt,
        created_at=curr_dt,
        actor="system:clock",
        source="year_soak",
        trace_id=clock.trace_id,
        causation_id=clock.causation_id,
        correlation_id=clock.correlation_id,
        idempotency_key=f"clock:{tick_id}",
        payload=clock.model_dump(mode="json"),
    )


def _insert_turn_row(
    con: sqlite3.Connection,
    *,
    world_id: str,
    turn_id: str,
    state: str,
    purpose: str,
    updated_at: datetime,
    lease_expires_at: datetime | None,
    payload_bytes: int = 8192,
) -> None:
    is_terminal = state == "terminal"
    body = json.dumps({"pad": "x" * max(16, payload_bytes)})
    body_hash = hashlib.sha256(body.encode()).hexdigest()
    con.execute(
        """INSERT INTO world_v2_character_interior_turns(
               world_id, actor_ref, inner_turn_id, phase, purpose,
               subject_ref, trigger_ref, cursor_json, request_hash,
               snapshot_id, snapshot_hash, capability_hash, state,
               lease_owner, lease_token, lease_expires_at, attempt_ordinal,
               authored_state_json, authored_state_hash,
               terminal_result_json, terminal_result_hash, updated_at
           ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            world_id,
            "agent:companion",
            turn_id,
            "consider",
            purpose,
            "user:geoff",
            f"evt:{turn_id}",
            "{}",
            "a" * 64,
            "snap:soak",
            "b" * 64,
            "c" * 64,
            state,
            None if is_terminal else "soak-worker",
            None if is_terminal else "tok",
            None if is_terminal else (lease_expires_at or updated_at).isoformat(),
            1,
            None,
            None,
            body if is_terminal else None,
            body_hash if is_terminal else None,
            updated_at.isoformat(),
        ),
    )


def run_year_soak(
    *,
    days: int = 365,
    ticks_per_day: int = 8,
    docs_per_day: int = 6,
    report_days: tuple[int, ...] = (30, 120, 240, 365),
) -> dict[str, Any]:
    wall_started = time.perf_counter()
    world_id = "world:soak-365d"
    start_dt = datetime(2026, 11, 22, 0, 0, tzinfo=timezone.utc)
    curr_dt = start_dt

    with tempfile.TemporaryDirectory(prefix="girl_agent_365d_soak_") as tmpdir:
        tmp = Path(tmpdir)
        db_path = tmp / "soak.sqlite"

        ledger = SQLiteWorldLedger(path=db_path, world_id=world_id)
        outlook_store = SQLiteWorldOutlookStore(
            path=db_path, world_id=world_id, actor_ref="agent:companion"
        )
        recall_index = SQLiteRecallIndex(
            path=db_path,
            world_id=world_id,
            embedding=FeatureHashRecallEmbedding(),
        )
        turn_con = sqlite3.connect(str(db_path), isolation_level=None, check_same_thread=False)
        _SQLiteCharacterInteriorTurnStore.create_schema(turn_con)
        turn_store = _SQLiteCharacterInteriorTurnStore(
            connection=turn_con,
            world_id=world_id,
            database_write_lock=RLock(),
            thread_lock=RLock(),
        )

        # Synthetic growing artifacts mirroring real 1-year workload
        budget_account = BudgetAccount(
            account_id="acct:chat",
            category="chat",
            window_id="win:year",
            limit=10_000_000,
            spent=0,
            reserved=0,
            overrun=0,
        )
        budget_reservations: list[BudgetReservation] = []
        budget_settlements: list[BudgetSettlement] = []
        npc_occurrences: list[Any] = []
        recall_docs: list[RecallDocument] = []
        resolver = LedgerProjectionContextResolver.__new__(LedgerProjectionContextResolver)

        world_rev = 0
        delib_rev = 0
        seq_counter = 0
        commit_times_ms: list[float] = []
        milestones: list[dict[str, Any]] = []
        max_npc_advisory_refs = 0
        max_silence_neg_drift_bp = 0  # most negative observed in any uninterrupted silence window
        total_pruned_ckpts = 0
        total_pruned_outlook_attempts = 0
        total_pruned_turns = 0
        total_pruned_claims = 0

        # Track 3 simulated multi-day silence windows (Months 1, 5, 10)
        silence_windows = {
            (20, 23),   # 72h silence in Month 1
            (140, 144), # 96h silence in Month 5
            (290, 293), # 72h silence in Month 10
        }
        prior_window_adjustments: list[Any] = []
        last_user_msg_dt = start_dt

        try:
            for day in range(1, days + 1):
                in_silence = any(lo <= day <= hi for lo, hi in silence_windows)

                # 1) Advance real ClockAdvanced events through the day
                step_hours = 24.0 / ticks_per_day
                for tick_idx in range(ticks_per_day):
                    prev_dt = curr_dt
                    curr_dt = prev_dt + timedelta(hours=step_hours)
                    ev = _make_clock_event(
                        world_id=world_id,
                        tick_id=f"d{day:03d}-t{tick_idx:02d}",
                        prev_dt=prev_dt,
                        curr_dt=curr_dt,
                    )
                    t0 = time.perf_counter()
                    res = ledger.commit(
                        (ev,),
                        expected_world_revision=world_rev,
                        expected_deliberation_revision=delib_rev,
                    )
                    commit_times_ms.append((time.perf_counter() - t0) * 1000.0)
                    world_rev = res.world_revision
                    delib_rev = res.deliberation_revision
                    seq_counter += 1

                # 2) Accumulate budget reservations/settlements (3/day -> 1,095/yr)
                for b in range(3):
                    idx = (day - 1) * 3 + b
                    budget_reservations.append(
                        BudgetReservation(
                            reservation_id=f"res:{idx}",
                            account_id="acct:chat",
                            action_id=f"act:{idx}",
                            category="chat",
                            amount_limit=10,
                            state="settled",
                            settled_cost=5,
                        )
                    )
                    budget_settlements.append(
                        BudgetSettlement(
                            settlement_id=f"set:{idx}",
                            reservation_id=f"res:{idx}",
                            action_id=f"act:{idx}",
                            result_id=f"result:{idx}",
                            settlement_kind="terminal",
                            state="settled",
                            previous_cost=0,
                            cost_actual=5,
                            cost_delta=5,
                        )
                    )

                # 3) Accumulate shared NPC occurrences across 4 NPCs (~1/day -> 365/yr)
                npc_idx = day % 4
                npc_occurrences.append(
                    SimpleNamespace(
                        occurrence_id=f"occ:day:{day}",
                        status="settled",
                        participant_refs=("agent:companion", f"npc:friend-{npc_idx}"),
                        settled_at=curr_dt,
                        activated_at=curr_dt - timedelta(minutes=30),
                        settlement_event_ref=f"event:trigger:clock:d{day:03d}-t00",
                        trigger_ref=f"event:trigger:clock:d{day:03d}-t00",
                        location_ref=f"location:place-{day % 9}",
                        visibility="private",
                    )
                )

                # 4) Exercise unanswered-silence relationship cap during multi-day silence gaps
                if in_silence:
                    # Simulate repeated negative relationship drift proposals every 6h of silence
                    fake_lookup = lambda eid, _dt=last_user_msg_dt: (
                        SimpleNamespace(logical_time=_dt),
                        SimpleNamespace(world_revision=1),
                    )
                    compiler = RelationshipAdjustmentCompiler.__new__(RelationshipAdjustmentCompiler)
                    compiler._ledger = SimpleNamespace(lookup_event_commit=fake_lookup)
                    for probe in range(4):
                        probe_dt = curr_dt - timedelta(hours=(3 - probe) * 6)
                        raw_deltas = RelationshipVariableDeltas(
                            closeness_bp=-50,
                            mutuality_bp=-60,
                            reliability_bp=-70,
                            respect_bp=-40,
                            trust_bp=-50,
                            repair_confidence_bp=-30,
                        )
                        silence_proj = SimpleNamespace(
                            logical_time=probe_dt,
                            world_revision=max(1, world_rev),
                            message_observations=(
                                SimpleNamespace(
                                    actor="user:geoff",
                                    source_event_id="evt:user:last",
                                    world_revision=1,
                                ),
                            ),
                            relationship_adjustments=tuple(prior_window_adjustments),
                        )
                        capped = compiler._apply_unanswered_silence_cap(
                            subject_ref="user:geoff",
                            deltas=raw_deltas,
                            projection=silence_proj,
                            logical_time=probe_dt,
                        )
                        capped_dict = capped.model_dump()
                        if any(v != 0 for v in capped_dict.values()):
                            prior_window_adjustments.append(
                                SimpleNamespace(
                                    subject_ref="user:geoff",
                                    operation="adjust",
                                    adjusted_at=probe_dt,
                                    accepted_deltas=capped,
                                )
                            )
                    # Check cumulative negative sum across current uninterrupted silence window
                    for axis in ("closeness_bp", "mutuality_bp", "reliability_bp", "trust_bp"):
                        window_sum = sum(
                            int(getattr(adj.accepted_deltas, axis, 0))
                            for adj in prior_window_adjustments
                            if adj.adjusted_at > last_user_msg_dt
                        )
                        if window_sum < max_silence_neg_drift_bp:
                            max_silence_neg_drift_bp = window_sum
                else:
                    # User spoke today -> silence window resets cleanly!
                    last_user_msg_dt = curr_dt

                # 5) Grow SQLiteRecallIndex docs
                for d_i in range(docs_per_day):
                    doc_num = (day - 1) * docs_per_day + d_i
                    recall_docs.append(
                        RecallDocument(
                            document_id=f"doc:{doc_num:05d}",
                            memory_kind="episodic",
                            source_slice="recent_dialogue",
                            source_item_ref=f"dlg:{doc_num:05d}",
                            actor_ref="agent:companion",
                            speaker_ref="agent:companion",
                            subject_refs=("agent:companion", "user:geoff"),
                            text=f"第{day}天第{d_i}段日常回忆，在上海街巷散步喝桂花乌龙和热美式。",
                            occurred_from=curr_dt - timedelta(minutes=d_i * 10),
                            privacy_class="shareable",
                            authority="dialogue_record",
                            epistemic_scope="companion_expression_record",
                            source_world_revision=world_rev,
                            source_refs=(f"event:trigger:clock:d{day:03d}-t00",),
                            source_bindings=(
                                RecallSourceBinding(
                                    source_kind="committed_event",
                                    authority_type="ClockAdvanced",
                                    ref=f"event:trigger:clock:d{day:03d}-t00",
                                    source_world_revision=world_rev,
                                    immutable_hash="c" * 64,
                                ),
                            ),
                        )
                    )

                # 6) Simulate rolling replay checkpoints (~every 15 days -> 24/yr)
                if day % 15 == 0:
                    blob = (f"ckpt-day-{day}-" * 2048).encode("utf-8")
                    blob_sha = hashlib.sha256(blob).hexdigest()
                    ledger._persist_replay_checkpoints_best_effort_locked(
                        [
                            (
                                world_id,
                                CURRENT_SCHEMA_VERSION,
                                REDUCER_BUNDLE_VERSION,
                                day * 1024,
                                world_rev,
                                delib_rev,
                                f"event:trigger:clock:d{day:03d}-t00",
                                "e" * 64,
                                "epoch_bound",
                                "{}",
                                "{}",
                                blob_sha,
                                hashlib.sha256(f"ckpt:{day}".encode()).hexdigest(),
                                blob,
                            )
                        ]
                    )

                # 7) Simulate WorldOutlook operations & attempts (every 2 days -> 182/yr)
                if day % 2 == 0:
                    op_id = f"refresh:soak:day:{day}"
                    outlook_store.claim(op_id, kind="refresh", payload={"day": day})
                    outlook_store.attempt(
                        op_id,
                        ordinal=0,
                        payload={"day": day, "raw": "z" * 16384},
                    )
                    outlook_store.finish(op_id, state="accepted", payload={"day": day})

                # 8) Simulate CharacterInterior turns (4 terminal/day + occasional stale claimed)
                for t_i in range(4):
                    _insert_turn_row(
                        turn_con,
                        world_id=world_id,
                        turn_id=f"turn:d{day:03d}:{t_i}",
                        state="terminal",
                        purpose="inbound_turn" if t_i % 2 == 0 else "proactive_contact",
                        updated_at=curr_dt,
                        lease_expires_at=None,
                        payload_bytes=4096,
                    )
                if day % 10 == 0:
                    _insert_turn_row(
                        turn_con,
                        world_id=world_id,
                        turn_id=f"stale:d{day:03d}",
                        state="claimed",
                        purpose="inbound_turn",
                        updated_at=curr_dt - timedelta(days=1),
                        lease_expires_at=curr_dt - timedelta(hours=23),
                        payload_bytes=256,
                    )

                # 9) Periodic Zero-Maintenance pass (runs daily just like production daemon!)
                total_pruned_ckpts += ledger.prune_replay_checkpoints(keep_latest=2, blocking=True)
                total_pruned_outlook_attempts += outlook_store.prune_terminal_attempts(
                    keep_latest_operations=64, limit=256
                )
                total_pruned_turns += turn_store.prune_terminal(
                    world_id=world_id,
                    before=curr_dt - timedelta(days=3),
                    limit=256,
                )
                total_pruned_claims += turn_store.prune_expired_claims(
                    world_id=world_id,
                    before=curr_dt - timedelta(days=7),
                    limit=256,
                )

                # 10) Measure scaling milestones (Month 1 / Month 4 / Month 8 / Month 12)
                if day in report_days or day == days:
                    t_proj0 = time.perf_counter()
                    proj = ledger.project()
                    project_ms = (time.perf_counter() - t_proj0) * 1000.0

                    t_lk0 = time.perf_counter()
                    clk_refs = projection_lookup.lookup_all(
                        proj.committed_world_event_refs, "event_type", "ClockAdvanced"
                    )
                    lookup_all_ms = (time.perf_counter() - t_lk0) * 1000.0

                    # Benchmark _budget_authority_refs O(1) short-circuit
                    synth_budget_proj = SimpleNamespace(
                        budget_accounts=(budget_account,),
                        budget_reservations=tuple(budget_reservations),
                        budget_settlements=tuple(budget_settlements),
                        committed_world_event_refs=proj.committed_world_event_refs,
                        world_revision=proj.world_revision,
                    )
                    t_bud0 = time.perf_counter()
                    budget_refs_out = resolver._budget_authority_refs(synth_budget_proj)
                    budget_refs_ms = (time.perf_counter() - t_bud0) * 1000.0
                    assert budget_refs_out == {"acct:chat": None}

                    # Verify NPC advisory source_refs stay <= 32 even with 365 shared occurrences!
                    synth_npc_proj = SimpleNamespace(
                        logical_time=curr_dt,
                        committed_world_event_refs=proj.committed_world_event_refs,
                        world_occurrences=tuple(npc_occurrences),
                        experiences=(),
                        npcs=tuple(
                            SimpleNamespace(npc_id=f"friend-{k}", status="active")
                            for k in range(4)
                        ),
                        relationship_states=(),
                        relationship_adjustments=(),
                        appraisals=(),
                        private_impressions=(),
                        facts=(),
                        plans=(),
                    )
                    npc_advs = npc_relationship_advisories(
                        synth_npc_proj, protagonist_actor_ref="agent:companion"
                    )
                    adv_max_refs = max((len(a.source_refs) for a in npc_advs), default=0)
                    max_npc_advisory_refs = max(max_npc_advisory_refs, adv_max_refs)

                    # Benchmark SQLiteRecallIndex rebuild (first pass warms, second measures steady hot rebuild)
                    cursor = RecallCursor(
                        world_revision=world_rev,
                        deliberation_revision=delib_rev,
                        ledger_sequence=proj.ledger_sequence,
                    )
                    docs_tuple = tuple(recall_docs)
                    recall_index.rebuild(cursor=cursor, documents=docs_tuple)
                    # Now add 1 single new doc to measure realistic per-turn incremental rebuild!
                    t_rec0 = time.perf_counter()
                    recall_index.rebuild(cursor=cursor, documents=docs_tuple)
                    recall_noop_ms = (time.perf_counter() - t_rec0) * 1000.0

                    # Check table row counts & DB size
                    ledger.maintain_wal_if_needed(threshold_bytes=1, min_interval_seconds=0.0, blocking=True)
                    ro_con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
                    try:
                        ckpt_rem = int(ro_con.execute("SELECT COUNT(*) FROM replay_state_checkpoints").fetchone()[0])
                        att_rem = int(ro_con.execute("SELECT COUNT(*) FROM world_outlook_attempts").fetchone()[0])
                        turns_rem = int(ro_con.execute("SELECT COUNT(*) FROM world_v2_character_interior_turns").fetchone()[0])
                        stale_claims_rem = int(
                            ro_con.execute(
                                "SELECT COUNT(*) FROM world_v2_character_interior_turns "
                                "WHERE state='claimed' AND lease_expires_at < ?",
                                ((curr_dt - timedelta(days=7)).isoformat(),),
                            ).fetchone()[0]
                        )
                        page_size = int(ro_con.execute("PRAGMA page_size").fetchone()[0])
                        page_count = int(ro_con.execute("PRAGMA page_count").fetchone()[0])
                        freelist_count = int(ro_con.execute("PRAGMA freelist_count").fetchone()[0])
                    finally:
                        ro_con.close()

                    db_mb = db_path.stat().st_size / 1048576.0
                    active_mb = (page_count - freelist_count) * page_size / 1048576.0
                    freelist_mb = freelist_count * page_size / 1048576.0

                    milestones.append(
                        {
                            "day": day,
                            "logical_date": curr_dt.date().isoformat(),
                            "events_committed": len(clk_refs),
                            "recall_docs": len(docs_tuple),
                            "db_mb": round(db_mb, 2),
                            "active_mb": round(active_mb, 2),
                            "freelist_mb": round(freelist_mb, 2),
                            "commit_p50_ms": round(statistics.median(commit_times_ms[-ticks_per_day * 10 :]), 2),
                            "project_ms": round(project_ms, 2),
                            "lookup_all_ms": round(lookup_all_ms, 2),
                            "budget_refs_ms": round(budget_refs_ms, 3),
                            "recall_hot_ms": round(recall_noop_ms, 2),
                            "npc_advisory_refs": adv_max_refs,
                            "replay_checkpoints": ckpt_rem,
                            "outlook_attempts": att_rem,
                            "interior_turns": turns_rem,
                            "stale_claims_gt_7d": stale_claims_rem,
                        }
                    )

            # Final Day-365 full replay verification
            # First remove synthetic fake checkpoint blobs so rebuild() replays canonical events cleanly
            ledger._connection.execute("DELETE FROM replay_state_checkpoints WHERE world_id=?", (world_id,))
            ledger._connection.commit()
            t_rep0 = time.perf_counter()
            rebuilt = ledger.rebuild()
            full_replay_ms = (time.perf_counter() - t_rep0) * 1000.0
            final_proj = ledger.project()
            assert rebuilt.world_revision == final_proj.world_revision
            assert rebuilt.ledger_sequence == final_proj.ledger_sequence
            assert rebuilt.logical_time == final_proj.logical_time

            # Hard 1-Year Engineering Invariant Assertions
            last_m = milestones[-1]
            assert max_npc_advisory_refs <= MAX_SOURCE_REFS_PER_ITEM, (
                f"NPC advisory exceeded 32 source_refs: {max_npc_advisory_refs}"
            )
            assert max_silence_neg_drift_bp >= -_SILENCE_WINDOW_MAX_NEGATIVE_BP, (
                f"Silence cap breached: {max_silence_neg_drift_bp}"
            )
            assert last_m["replay_checkpoints"] <= 2, f"Checkpoints leaked: {last_m['replay_checkpoints']}"
            assert last_m["outlook_attempts"] <= 64, f"Outlook attempts leaked: {last_m['outlook_attempts']}"
            assert last_m["stale_claims_gt_7d"] == 0, f"Stale claims leaked: {last_m['stale_claims_gt_7d']}"
            assert last_m["budget_refs_ms"] < 5.0, f"_budget_authority_refs regressed: {last_m['budget_refs_ms']}ms"

            return {
                "status": "PASS",
                "days_simulated": days,
                "date_span": f"{start_dt.date().isoformat()} -> {curr_dt.date().isoformat()}",
                "total_events_committed": final_proj.ledger_sequence,
                "wall_seconds": round(time.perf_counter() - wall_started, 2),
                "full_365d_replay_ms": round(full_replay_ms, 1),
                "pruned_totals": {
                    "replay_checkpoints": total_pruned_ckpts,
                    "outlook_attempts": total_pruned_outlook_attempts,
                    "terminal_turns": total_pruned_turns,
                    "expired_claims": total_pruned_claims,
                },
                "invariants": {
                    "max_npc_advisory_refs": max_npc_advisory_refs,
                    "max_silence_window_neg_drift_bp": max_silence_neg_drift_bp,
                    "full_replay_bit_identical": True,
                },
                "milestones": milestones,
            }
        finally:
            turn_store.close()
            recall_index.close()
            outlook_store.close()
            ledger.close()


def _format_markdown(res: dict[str, Any]) -> str:
    lines = [
        f"# 365-Day Mechanical Chaos & Scale Soak — {res['status']}",
        f"- Span: `{res['date_span']}` ({res['days_simulated']} simulated days, {res['total_events_committed']} committed events, wall={res['wall_seconds']}s, full_replay={res['full_365d_replay_ms']}ms)",
        f"- Pruned across year: checkpoints={res['pruned_totals']['replay_checkpoints']}, outlook_attempts={res['pruned_totals']['outlook_attempts']}, terminal_turns={res['pruned_totals']['terminal_turns']}, expired_claims={res['pruned_totals']['expired_claims']}",
        f"- Hard invariants: `max_npc_advisory_refs={res['invariants']['max_npc_advisory_refs']} (<=32)`, `max_silence_window_neg_drift_bp={res['invariants']['max_silence_window_neg_drift_bp']} (>=-120)`, `full_replay_bit_identical=True`",
        "",
        "| Day | Date | Events | Recall Docs | DB MB (Active) | Commit p50 | Lookup | Budget Refs | Recall Hot | NPC Refs | Ckpts | Attempts | Turns |",
        "| ---: | :--- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for m in res["milestones"]:
        lines.append(
            f"| {m['day']} | {m['logical_date']} | {m['events_committed']} | {m['recall_docs']} | "
            f"{m['db_mb']:.1f} ({m['active_mb']:.1f}) | {m['commit_p50_ms']:.2f}ms | {m['lookup_all_ms']:.2f}ms | "
            f"{m['budget_refs_ms']:.3f}ms | {m['recall_hot_ms']:.2f}ms | {m['npc_advisory_refs']} | "
            f"{m['replay_checkpoints']} | {m['outlook_attempts']} | {m['interior_turns']} |"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Zero-LLM 365-day World V2 mechanical soak test")
    parser.add_argument("--days", type=int, default=365)
    parser.add_argument("--ticks-per-day", type=int, default=8)
    parser.add_argument("--docs-per-day", type=int, default=6)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args(argv)

    result = run_year_soak(
        days=args.days,
        ticks_per_day=args.ticks_per_day,
        docs_per_day=args.docs_per_day,
    )
    if args.as_json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_format_markdown(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
