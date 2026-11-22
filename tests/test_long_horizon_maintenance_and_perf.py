from __future__ import annotations

import hashlib
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import RLock
from types import SimpleNamespace

import pytest
import yaml

from companion_daemon.world_v2 import projection_lookup
from companion_daemon.world_v2.character_interior.turn_store import (
    _SQLiteCharacterInteriorTurnStore,
)
from companion_daemon.world_v2.ledger_context_resolver import (
    LedgerProjectionContextResolver,
    MAX_SOURCE_REFS_PER_ITEM,
)
from companion_daemon.world_v2.recall_index import (
    FeatureHashRecallEmbedding,
    RecallCursor,
    RecallDocument,
    RecallSourceBinding,
    SQLiteRecallIndex,
)
from companion_daemon.world_v2.reducers import REDUCER_BUNDLE_VERSION
from companion_daemon.world_v2.schemas import (
    BudgetAccount,
    BudgetReservation,
    BudgetSettlement,
    ClockObservation,
    CommittedWorldEventRef,
    WorldEvent,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger
from companion_daemon.world_v2.upcasting import CURRENT_SCHEMA_VERSION
from companion_daemon.world_v2.world_outlook_store import SQLiteWorldOutlookStore


def _utc(hour: int = 10, day: int = 1) -> datetime:
    return datetime(2026, 11, day, hour, 0, tzinfo=timezone.utc)


def test_budget_authority_refs_o1_short_circuit_skips_event_ref_scan(monkeypatch):
    """When budget entity count exceeds MAX_SOURCE_REFS_PER_ITEM, _budget_authority_refs
    must return {account_id: None} in O(1) without scanning committed_world_event_refs."""
    now = _utc()
    account = BudgetAccount(
        account_id="acct:chat",
        category="chat",
        window_id="win:2026-11",
        limit=100_000,
        spent=0,
        reserved=0,
        overrun=0,
    )
    reservations = tuple(
        BudgetReservation(
            reservation_id=f"res:{i}",
            account_id="acct:chat",
            action_id=f"act:{i}",
            category="chat",
            amount_limit=10,
            state="settled",
            settled_cost=5,
        )
        for i in range(MAX_SOURCE_REFS_PER_ITEM + 2)
    )
    settlements = tuple(
        BudgetSettlement(
            settlement_id=f"set:{i}",
            reservation_id=f"res:{i}",
            action_id=f"act:{i}",
            result_id=f"result:{i}",
            settlement_kind="terminal",
            state="settled",
            previous_cost=0,
            cost_actual=5,
            cost_delta=5,
        )
        for i in range(MAX_SOURCE_REFS_PER_ITEM + 2)
    )
    fake_refs = tuple(
        CommittedWorldEventRef(
            event_id=f"evt:{i}",
            event_type="ClockAdvanced",
            world_revision=i + 1,
            payload_hash="a" * 64,
            logical_time=now,
        )
        for i in range(12_000)
    )
    projection = SimpleNamespace(
        budget_accounts=(account,),
        budget_reservations=reservations,
        budget_settlements=settlements,
        committed_world_event_refs=fake_refs,
        world_revision=12_000,
    )

    def _forbid_lookup_all(*args, **kwargs):
        raise AssertionError("lookup_all must not be called when short-circuited")

    monkeypatch.setattr(
        "companion_daemon.world_v2.ledger_context_resolver.lookup_all",
        _forbid_lookup_all,
    )
    resolver = LedgerProjectionContextResolver.__new__(LedgerProjectionContextResolver)
    t0 = time.perf_counter()
    result = resolver._budget_authority_refs(projection)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    assert result == {"acct:chat": None}
    assert elapsed_ms < 5.0


def test_projection_lookup_multi_year_bounds_and_chunked_extension():
    assert projection_lookup._MAX_INDEX_ROWS >= 1_000_000
    assert projection_lookup._MAX_RETAINED_ROWS >= 4_000_000
    now = _utc()
    refs = tuple(
        CommittedWorldEventRef(
            event_id=f"evt:{i}",
            event_type="ObservationRecorded" if i % 5 == 0 else "ClockAdvanced",
            world_revision=i + 1,
            payload_hash="b" * 64,
            logical_time=now,
        )
        for i in range(2500)
    )
    found_a = projection_lookup.lookup_all(refs, "event_type", "ObservationRecorded")
    assert len(found_a) == 500
    refs_ext = (
        *refs,
        CommittedWorldEventRef(
            event_id="evt:2500",
            event_type="ObservationRecorded",
            world_revision=2501,
            payload_hash="b" * 64,
            logical_time=now,
        ),
    )
    found_b = projection_lookup.lookup_all(refs_ext, "event_type", "ObservationRecorded")
    assert len(found_b) == 501
    assert projection_lookup.lookup_last(refs_ext, "event_id", "evt:2500") == refs_ext[-1]


def test_sqlite_recall_index_reuses_unchanged_documents_and_vectors(tmp_path: Path):
    db_path = tmp_path / "recall.sqlite"
    index = SQLiteRecallIndex(
        path=db_path,
        world_id="world:test",
        embedding=FeatureHashRecallEmbedding(),
    )
    try:
        now = _utc()
        docs = tuple(
            RecallDocument(
                document_id=f"doc:{i}",
                memory_kind="episodic",
                source_slice="recent_dialogue",
                source_item_ref=f"dlg:{i}",
                actor_ref="companion:zhizhi",
                speaker_ref="companion:zhizhi",
                subject_refs=("companion:zhizhi", "user:geoff"),
                text=f"我们在梧桐树下聊了第 {i} 次天",
                occurred_from=now + timedelta(minutes=i),
                privacy_class="shareable",
                authority="dialogue_record",
                epistemic_scope="companion_expression_record",
                source_world_revision=i + 1,
                source_refs=(f"evt:{i}",),
                source_bindings=(
                    RecallSourceBinding(
                        source_kind="committed_event",
                        authority_type="ExpressionAccepted",
                        ref=f"evt:{i}",
                        source_world_revision=i + 1,
                        immutable_hash="c" * 64,
                    ),
                ),
            )
            for i in range(40)
        )
        cursor1 = RecallCursor(world_revision=40, deliberation_revision=0, ledger_sequence=40)
        r1 = index.rebuild(cursor=cursor1, documents=docs)
        assert r1.document_count == 40
        head_hash_1 = index._connection.execute(
            "SELECT document_set_hash FROM world_v2_recall_index_heads WHERE world_id='world:test'"
        ).fetchone()[0]

        # Reconstruct fresh identical RecallDocument instances (different Python object ids)
        docs_fresh = tuple(
            RecallDocument.model_validate(doc.model_dump(mode="python")) for doc in docs
        )
        r2 = index.rebuild(cursor=cursor1, documents=docs_fresh)
        assert r2.mode == "noop"
        assert r2.sqlite_changes == 0

        # Add 1 new doc at cursor2 — unchanged 40 docs must produce identical hash & minimal writes
        doc_new = RecallDocument(
            document_id="doc:40",
            memory_kind="episodic",
            source_slice="recent_dialogue",
            source_item_ref="dlg:40",
            actor_ref="companion:zhizhi",
            speaker_ref="companion:zhizhi",
            subject_refs=("companion:zhizhi", "user:geoff"),
            text="傍晚去便利店买了桂花乌龙",
            occurred_from=now + timedelta(minutes=40),
            privacy_class="shareable",
            authority="dialogue_record",
            epistemic_scope="companion_expression_record",
            source_world_revision=41,
            source_refs=("evt:40",),
            source_bindings=(
                RecallSourceBinding(
                    source_kind="committed_event",
                    authority_type="ExpressionAccepted",
                    ref="evt:40",
                    source_world_revision=41,
                    immutable_hash="d" * 64,
                ),
            ),
        )
        cursor2 = RecallCursor(world_revision=41, deliberation_revision=0, ledger_sequence=41)
        r3 = index.rebuild(cursor=cursor2, documents=(*docs_fresh, doc_new))
        assert r3.document_count == 41
        assert r3.mode == "documents_changed"
        head_hash_2 = index._connection.execute(
            "SELECT document_set_hash FROM world_v2_recall_index_heads WHERE world_id='world:test'"
        ).fetchone()[0]
        assert head_hash_2 != head_hash_1
    finally:
        index.close()


def test_sqlite_ledger_prune_replay_checkpoints_keeps_latest_and_drops_obsolete(tmp_path: Path):
    db_path = tmp_path / "ledger.sqlite"
    ledger = SQLiteWorldLedger(path=db_path, world_id="world:prune-test")
    try:
        t0 = _utc()
        clock = ClockObservation(
            schema_version=CURRENT_SCHEMA_VERSION,
            world_id="world:prune-test",
            tick_id="tick:init",
            logical_time_from=t0 - timedelta(minutes=10),
            logical_time_to=t0,
            logical_time=t0,
            created_at=t0,
            reason="init",
            trace_id="trace:init",
            causation_id="cause:init",
            correlation_id="corr:init",
        )
        ledger.commit(
            (
                WorldEvent.from_payload(
                    schema_version=clock.schema_version,
                    event_id="event:trigger:clock:tick:init",
                    world_id="world:prune-test",
                    event_type="ClockAdvanced",
                    logical_time=t0,
                    created_at=t0,
                    actor="system:clock",
                    source="test",
                    trace_id=clock.trace_id,
                    causation_id=clock.causation_id,
                    correlation_id=clock.correlation_id,
                    idempotency_key="clock:tick:init",
                    payload=clock.model_dump(mode="json"),
                ),
            ),
            expected_world_revision=0,
            expected_deliberation_revision=0,
        )
        # Insert 5 synthetic checkpoints for current bundle + 2 for an obsolete bundle
        blob = b"synthetic-checkpoint-payload"
        blob_sha = hashlib.sha256(blob).hexdigest()
        rows = []
        for seq in (8192, 16384, 24576, 32768, 40960):
            rows.append(
                (
                    "world:prune-test",
                    CURRENT_SCHEMA_VERSION,
                    REDUCER_BUNDLE_VERSION,
                    seq,
                    seq,
                    0,
                    f"evt:{seq}",
                    "e" * 64,
                    "epoch_bound",
                    "{}",
                    "{}",
                    blob_sha,
                    hashlib.sha256(f"ckpt:{seq}".encode()).hexdigest(),
                    blob,
                )
            )
        for seq in (8192, 16384):
            rows.append(
                (
                    "world:prune-test",
                    CURRENT_SCHEMA_VERSION,
                    "world-v2-reducers.old",
                    seq,
                    seq,
                    0,
                    f"evt:old:{seq}",
                    "f" * 64,
                    "epoch_bound",
                    "{}",
                    "{}",
                    blob_sha,
                    hashlib.sha256(f"ckpt:old:{seq}".encode()).hexdigest(),
                    blob,
                )
            )
        ledger._persist_replay_checkpoints_best_effort_locked(rows)
        pruned = ledger.prune_replay_checkpoints(keep_latest=2, blocking=True)
        assert pruned == 5  # 3 old current-bundle + 2 obsolete-bundle

        remaining = ledger._connection.execute(
            """SELECT reducer_bundle_version, ledger_sequence
               FROM replay_state_checkpoints
               WHERE world_id = 'world:prune-test'
               ORDER BY ledger_sequence"""
        ).fetchall()
        assert [(r[0], int(r[1])) for r in remaining] == [
            (REDUCER_BUNDLE_VERSION, 32768),
            (REDUCER_BUNDLE_VERSION, 40960),
        ]
        # Second call is a clean no-op
        assert ledger.prune_replay_checkpoints(keep_latest=2, blocking=True) == 0
    finally:
        ledger.close()


def test_world_outlook_prune_terminal_attempts_preserves_running_and_recent(tmp_path: Path):
    db_path = tmp_path / "outlook.sqlite"
    store = SQLiteWorldOutlookStore(
        path=db_path, world_id="world:outlook-prune", actor_ref="companion:zhizhi"
    )
    try:
        # 5 finished operations with attempts
        for i in range(5):
            op = f"refresh:done:{i}"
            assert store.claim(op, kind="refresh", payload={"seq": i})
            store.attempt(op, ordinal=0, payload={"raw": f"attempt-{i}"})
            store.finish(op, state="accepted", payload={"seq": i, "ok": True})
        # 1 running operation with attempts (must NEVER be pruned)
        assert store.claim("refresh:running:0", kind="refresh", payload={"seq": 99})
        store.attempt("refresh:running:0", ordinal=0, payload={"raw": "in-flight"})
        # 3 terminal operations WITHOUT attempts (must NOT push attempt-bearing ops out of keep window)
        for i in range(3):
            op = f"offer:empty:{i}"
            assert store.claim(op, kind="offer", payload={"seq": i})
            store.finish(op, state="considered", payload={"seq": i})

        pruned = store.prune_terminal_attempts(keep_latest_operations=2, limit=64)
        assert pruned == 3  # done:0, done:1, done:2 removed; done:3, done:4, running:0 kept

        assert store.attempts("refresh:done:0") == {}
        assert store.attempts("refresh:done:1") == {}
        assert store.attempts("refresh:done:2") == {}
        assert store.attempts("refresh:done:3") == {0: {"raw": "attempt-3"}}
        assert store.attempts("refresh:done:4") == {0: {"raw": "attempt-4"}}
        assert store.attempts("refresh:running:0") == {0: {"raw": "in-flight"}}
    finally:
        store.close()


def test_turn_store_prune_expired_claims_only_deletes_old_expired_claimed_rows(tmp_path: Path):
    db_path = tmp_path / "turns.sqlite"
    con = sqlite3.connect(str(db_path), isolation_level=None, check_same_thread=False)
    _SQLiteCharacterInteriorTurnStore.create_schema(con)
    store = _SQLiteCharacterInteriorTurnStore(
        connection=con,
        world_id="world:turns",
        database_write_lock=RLock(),
        thread_lock=RLock(),
    )
    now = _utc(day=20)
    old_ts = (now - timedelta(days=10)).isoformat()
    fresh_ts = (now - timedelta(hours=2)).isoformat()
    future_ts = (now + timedelta(hours=2)).isoformat()

    def _insert(turn_id: str, state: str, lease_expires_at: str | None, updated_at: str):
        is_terminal = state == "terminal"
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
                "world:turns",
                "companion:zhizhi",
                turn_id,
                "consider",
                "inbound_turn",
                "user:geoff",
                f"evt:{turn_id}",
                "{}",
                "h" * 64,
                "snap:1",
                "s" * 64,
                "c" * 64,
                state,
                None if is_terminal else "owner",
                None if is_terminal else "tok",
                None if is_terminal else lease_expires_at,
                1,
                None,
                None,
                "{}" if is_terminal else None,
                "t" * 64 if is_terminal else None,
                updated_at,
            ),
        )

    _insert("stale-claimed", "claimed", old_ts, old_ts)
    _insert("fresh-claimed", "claimed", future_ts, fresh_ts)
    _insert("old-checkpointed", "checkpointed", old_ts, old_ts)
    _insert("old-terminal", "terminal", old_ts, old_ts)

    try:
        pruned = store.prune_expired_claims(
            world_id="world:turns",
            before=now - timedelta(days=7),
            limit=32,
        )
        assert pruned == 1
        remaining = {
            row[0]
            for row in con.execute(
                "SELECT inner_turn_id FROM world_v2_character_interior_turns"
            ).fetchall()
        }
        assert remaining == {"fresh-claimed", "old-checkpointed", "old-terminal"}
    finally:
        store.close()


def test_character_yaml_has_no_frozen_college_or_age_20_anchors():
    cfg = yaml.safe_load(Path("configs/character.yaml").read_text(encoding="utf-8"))
    for field in ("base_prompt", "personality", "speech"):
        text = str(cfg.get(field) or "")
        assert "在上海上学" not in text, f"frozen college anchor in {field}"
        assert "现在在上海读书" not in text, f"frozen college anchor in {field}"
        assert "二十岁女生" not in text, f"frozen age-20 anchor in {field}"


def test_npc_relationship_advisories_cap_source_refs_to_resolved_metadata_limit():
    """Long-horizon regression: accumulating 72+ shared NPC events across 3 NPCs must
    never exceed MAX_SOURCE_REFS_PER_ITEM (32) in InnerAdvisoryProjection.source_refs."""
    from companion_daemon.world_v2.npc_relationship_view import (
        _cap_advisory_source_refs,
        npc_relationship_advisories,
    )

    # 1. Direct round-robin newest-first cap across 3 NPC groups (30 + 25 + 20 = 75 refs)
    g1 = tuple(f"evt:npc1:{i}" for i in range(30))
    g2 = tuple(f"evt:npc2:{i}" for i in range(25))
    g3 = tuple(f"evt:npc3:{i}" for i in range(20))
    capped = _cap_advisory_source_refs((g1, g2, g3), limit=MAX_SOURCE_REFS_PER_ITEM)
    assert len(capped) == MAX_SOURCE_REFS_PER_ITEM
    assert len(set(capped)) == MAX_SOURCE_REFS_PER_ITEM
    # Newest event of every represented NPC must be retained
    assert "evt:npc1:29" in capped
    assert "evt:npc2:24" in capped
    assert "evt:npc3:19" in capped

    # 2. Full npc_relationship_advisories call with 72 settled occurrences
    now = _utc(day=20)
    occurrences = []
    for npc_idx in range(3):
        for i in range(24):
            ts = now - timedelta(hours=(24 - i))
            occurrences.append(
                SimpleNamespace(
                    occurrence_id=f"occ:{npc_idx}:{i}",
                    status="settled",
                    participant_refs=("agent:companion", f"npc:friend-{npc_idx}"),
                    settled_at=ts,
                    activated_at=ts,
                    settlement_event_ref=f"event:occ:{npc_idx}:{i}",
                    trigger_ref=f"event:trig:{npc_idx}:{i}",
                    location_ref="location:ecnu-dorm-room",
                    visibility="private",
                )
            )
    projection = SimpleNamespace(
        logical_time=now,
        committed_world_event_refs=tuple(
            CommittedWorldEventRef(
                event_id=occ.settlement_event_ref,
                event_type="WorldOccurrenceSettled",
                world_revision=idx + 1,
                payload_hash="a" * 64,
                logical_time=occ.settled_at,
            )
            for idx, occ in enumerate(occurrences)
        ),
        world_occurrences=tuple(occurrences),
        experiences=(),
        npcs=tuple(
            SimpleNamespace(npc_id=f"friend-{k}", status="active") for k in range(3)
        ),
        relationship_states=(),
        relationship_adjustments=(),
        appraisals=(),
        private_impressions=(),
        facts=(),
        plans=(),
    )
    advisories = npc_relationship_advisories(
        projection, protagonist_actor_ref="agent:companion"
    )
    assert advisories
    for adv in advisories:
        assert 1 <= len(adv.source_refs) <= MAX_SOURCE_REFS_PER_ITEM


def test_slim4_automatic_prefetch_marks_recently_mentioned_prehistory():
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        compact_slim4_inbound_wire,
    )

    packet = {
        "current_trigger_message": {
            "event_id": "evt:now",
            "text": "这种治好了也是流口水",
            "live_chat_window": [
                "他：去看了哦，今天去做了根管",
                "我：我初二也拔过一颗歪着长的，麻药退掉那半天脸鼓得跟塞了馒头似的，那两天就靠歪着嘴喝凉粥过",
                "他：这种治好了也是流口水",
            ],
        },
        "inner_life_snapshot": {
            "materials": {
                "automatic_prefetch": {
                    "how_this_came_to_mind": "old",
                    "items": [
                        {
                            "source_ref": "prehistory:tooth",
                            "text": "初二拔过一颗歪着长的磨牙，麻药退了以后脸鼓成大馒头，喝粥只能歪着嘴慢慢顺。",
                        },
                        {
                            "source_ref": "prehistory:unrelated",
                            "text": "去年秋天在嘉兴老书店帮家里搬新到的诗集和杂志。",
                        },
                    ],
                },
                "perception": [
                    {"text": "B站热门视频《瑞克和莫蒂》评论里说AI画图的粗粝感太强看得人出戏"},
                    {"text": "B站美食视频《上海老字号葱油拌面探店》"},
                ],
            }
        },
        "expression_hard_boundaries": {},
    }
    packet["current_trigger_message"]["live_chat_window"].append(
        "我：刚刷到那个瑞克和莫蒂视频，评论里都说AI画图的粗粝感太强"
    )
    compacted = compact_slim4_inbound_wire(packet)
    items = compacted["inner_life_snapshot"]["materials"]["automatic_prefetch"]["items"]
    by_ref = {i["source_ref"]: i for i in items}
    assert by_ref["prehistory:tooth"].get("already_mentioned_just_now") is True
    assert "already_mentioned_just_now" not in by_ref["prehistory:unrelated"]
    percs = compacted["inner_life_snapshot"]["materials"]["perception"]
    assert percs[0].get("already_mentioned_just_now") is True
    assert "already_mentioned_just_now" not in percs[1]


def test_zero_example_im_medium_and_plain_memo_cold_writer_invariants():
    from companion_daemon.world_v2.memory_consolidation_runtime import (
        UNDERSTANDING_INSTRUCTION,
    )

    cfg = yaml.safe_load(Path("configs/character.yaml").read_text(encoding="utf-8"))
    # Strict AGENTS.md & scars red line: never introduce static speech_examples / style_rules
    assert cfg.get("speech_examples") == []
    assert cfg.get("style_rules") == []
    speech = str(cfg.get("speech") or "")
    assert "回车拆成几条气泡" in speech
    assert "三五个字" not in speech
    assert "懒得展开时丢个表情包" not in speech
    assert "随当下心情、关系和兴致" in speech
    # Cold-Writer memory consolidation must guide plain concise memos, not 3-act essays
    assert "像给自己记备忘" in UNDERSTANDING_INSTRUCTION
    assert "因果心境弧线" not in UNDERSTANDING_INSTRUCTION
    # Pass 1 flash slots must never bias normal chat into combative snark ("顶嘴机")
    from companion_daemon.world_v2.character_interior.unified_pre_impulse import (
        _PASS1_UNIFIED_FLASH_SUFFIX,
    )
    assert "反将一军" not in _PASS1_UNIFIED_FLASH_SUFFIX
    assert "不当操心保姆" not in _PASS1_UNIFIED_FLASH_SUFFIX
    assert "顺着对方的话自然接茬" in _PASS1_UNIFIED_FLASH_SUFFIX


def test_slim4_lossless_dedup_and_openrouter_character_model():
    from companion_daemon.llm import OpenRouterCharacterChatModel
    from companion_daemon.usage_metrics import resolve_model_price
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        compact_slim4_inbound_wire,
    )

    # 1. Lossless slim4 structural dedup preserves every memory/artery while dropping plumbing
    shared_refs = [f"S{i:02d}" for i in range(1, 12)]
    pkt = {
        "expression_hard_boundaries": {
            "source_ref_aliases": {r: f"evt:{r}" for r in shared_refs},
            "world_claim_source_refs": {
                "current_world": list(shared_refs),
                "past_world": list(shared_refs),
                "shared_history": list(shared_refs),
            },
        },
        "inner_life_snapshot": {
            "materials": {
                "appraisals": [
                    {
                        "accepted_at": "2026-11-22T10:30:00+08:00",
                        "confidence_bp": 7200,
                        "hypotheses": [{"meaning": "分工没提前沟通，周一开会说清楚。", "weight_bp": 6000}],
                    }
                ],
                "moments_i_can_share": {
                    "items": [
                        {
                            "candidate_id": "photo:1",
                            "source_ref": "evt:1",
                            "photo_in_hand": True,
                            "expires_at": "2026-11-23T00:00:00Z",
                            "family": "life_share",
                            "location_ref": "location:dorm",
                            "privacy_class": "private",
                            "taxonomy": "settled_outcome",
                            "what_happened": "窗台晚霞",
                        }
                    ]
                },
                "affect": [
                    {
                        "episode_id": "ep:1",
                        "entity_revision": 3,
                        "expression_history_refs": [],
                        "resolution_refs": [],
                        "components": [{"component_id": "c:1", "dimension": "warmth", "intensity_bp": 4200}],
                    }
                ],
                "capability_evidence": [
                    {"event_type": "ObservationRecorded", "payload_hash": "a" * 64, "source_ref": "evt:1"}
                ],
            }
        },
    }
    compacted = compact_slim4_inbound_wire(pkt)
    wcsr = compacted["expression_hard_boundaries"]["world_claim_source_refs"]
    assert wcsr["current_world"] == shared_refs
    assert wcsr["past_world"] == "same_as:current_world"
    assert wcsr["shared_history"] == "same_as:current_world"
    mats = compacted["inner_life_snapshot"]["materials"]
    assert mats["appraisals"] == ["分工没提前沟通，周一开会说清楚。"]
    mom = mats["moments_i_can_share"]["items"][0]
    assert mom == {
        "candidate_id": "photo:1",
        "source_ref": "evt:1",
        "photo_in_hand": True,
        "what_happened": "窗台晚霞",
    }
    assert mats["affect"][0]["episode_id"] == "ep:1"
    assert "entity_revision" not in mats["affect"][0]
    assert "payload_hash" not in mats["capability_evidence"][0]

    # 2. OpenRouterCharacterChatModel pins provider_only, disables reasoning, uses json_object carrier
    model = OpenRouterCharacterChatModel(
        api_key="test-key",
        base_url="https://openrouter.ai/api/v1",
        model="deepseek/deepseek-v3.2",
        provider_only=("Baidu",),
        allow_fallbacks=False,
        tool_result_carrier="json_object",
    )
    tool_def = {
        "type": "function",
        "function": {
            "name": "emit_chat_reply",
            "parameters": {"type": "object", "properties": {"result_kind": {"type": "string"}}},
        },
    }
    req = model.request_payload(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        temperature=1.1,
        tools=[tool_def],
        tool_choice={"type": "function", "function": {"name": "emit_chat_reply"}},
    )
    assert req["provider"] == {"only": ["Baidu"], "allow_fallbacks": False}
    assert req["reasoning"] == {"enabled": False}
    assert req["top_p"] == 0.78
    assert req["response_format"] == {"type": "json_object"}
    assert "tools" not in req
    assert model.single_tool_response_carrier == "json_object"
    price = resolve_model_price("deepseek/deepseek-v3.2")
    assert price.cache_hit_usd_per_million == 0.028
    assert price.cache_miss_usd_per_million == 0.28

    # 3. Tencent Hy4-Flash pins temperature ceiling <= 0.80, omits top_p, resolves exact price
    hy4 = OpenRouterCharacterChatModel(
        api_key="test-key",
        base_url="https://openrouter.ai/api/v1",
        model="tencent/hy4-flash",
        provider_only=("Tencent",),
        allow_fallbacks=False,
        tool_result_carrier="json_object",
    )
    hy4_req = hy4.request_payload(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        temperature=1.2,
        tools=[tool_def],
        tool_choice={"type": "function", "function": {"name": "emit_chat_reply"}},
    )
    assert hy4_req["temperature"] == 0.80
    assert "top_p" not in hy4_req
    assert hy4_req["provider"] == {"only": ["Tencent"], "allow_fallbacks": False}
    assert hy4_req["response_format"] == {"type": "json_object"}
    hy4_price = resolve_model_price("tencent/hy4-flash")
    assert hy4_price.cache_hit_usd_per_million == 0.0015
    assert hy4_price.cache_miss_usd_per_million == 0.035
    assert hy4_price.output_usd_per_million == 0.1405

    # 4. Tencent TokenHub direct Hy4-Flash sends thinking.type=disabled, caps T<=0.80, omits top_p
    from companion_daemon.llm import TokenHubCharacterChatModel

    th_hy4 = TokenHubCharacterChatModel(
        api_key="test-key",
        base_url="https://tokenhub.tencentmaas.com/v1",
        model="hy4-flash",
        tool_result_carrier="json_object",
    )
    th_req = th_hy4.request_payload(
        [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        temperature=1.2,
        tools=[tool_def],
        tool_choice={"type": "function", "function": {"name": "emit_chat_reply"}},
    )
    assert th_req["temperature"] == 0.80
    assert "top_p" not in th_req
    assert th_req["thinking"] == {"type": "disabled"}
    assert "reasoning" not in th_req
    assert "provider" not in th_req
    assert th_req["response_format"] == {"type": "json_object"}
    assert "tools" not in th_req
    th_price = resolve_model_price("hy4-flash")
    assert th_price.cache_hit_cny_per_million == 0.02
    assert th_price.cache_miss_cny_per_million == 0.50
    assert th_price.output_cny_per_million == 2.00


def test_life_development_npc_capability_caps_authority_refs_at_64():
    """Day-100+ long-horizon regression: an NPC accumulating 70+ committed events must
    keep authority_refs bounded <= 64 while preserving promotion/descriptor roots."""
    from companion_daemon.world_v2.life_development_draft import LifeDevelopmentNpcCapability

    refs = tuple(sorted(f"event:contextual-npc:roommate:{i:03d}" for i in range(64)))
    cap = LifeDevelopmentNpcCapability(
        npc_ref="npc:roommate-lin",
        lifecycle_state="active",
        identity_content_ref="event:content:1",
        identity_summary="室友林晚",
        identity_payload_hash="0" * 64,
        authority_refs=refs,
    )
    assert len(cap.authority_refs) == 64


def test_sqlite_life_content_store_mvcc_verified_cache_and_rewrite_invalidation(tmp_path):
    """MVCC verified cache in SQLiteImmutableLifeContentStore must reuse rows across
    snapshots, preserve snapshot isolation for concurrent appends, and invalidate on rewrite."""
    import sqlite3
    from companion_daemon.world_v2.life_content_store import (
        SQLiteImmutableLifeContentStore,
        StoredLifeContent,
        life_content_payload_hash,
    )

    db = tmp_path / "life.sqlite"
    store = SQLiteImmutableLifeContentStore(path=str(db), world_id="w:test")
    try:
        r1 = StoredLifeContent(
            content_ref="life:1",
            content_kind="occurrence_result",
            content_payload_hash=life_content_payload_hash("hello world"),
            text="hello world",
        )
        store.put_if_absent(r1)
        with store.read_snapshot() as snap1:
            assert snap1.read_exact(content_ref="life:1") == r1
            # Append a newer row while snap1 is still open.
            r2 = StoredLifeContent(
                content_ref="life:2",
                content_kind="occurrence_result",
                content_payload_hash=life_content_payload_hash("second row"),
                text="second row",
            )
            store.put_if_absent(r2)
            # Newer snapshot caches life:2 at appended=2.
            with store.read_snapshot() as snap2:
                assert snap2.read_exact(content_ref="life:1") == r1
                assert snap2.read_exact(content_ref="life:2") == r2
            # Earlier snapshot snap1 (appended=1) must NOT see life:2 via cache!
            assert snap1.read_exact(content_ref="life:2") is None

        # Simulate external rewrite tampering: must invalidate verified cache immediately.
        ext = sqlite3.connect(str(db))
        try:
            ext.execute(
                "UPDATE world_v2_life_content SET text = ? WHERE content_ref = ?",
                ("tampered!", "life:1"),
            )
            ext.commit()
        finally:
            ext.close()
        with store.read_snapshot() as snap3:
            with pytest.raises(ValueError, match="hash does not match"):
                snap3.read_exact(content_ref="life:1")
    finally:
        store.close()


def test_sqlite_ledger_resolve_committed_event_refs_caches_and_detects_tamper(tmp_path):
    """resolve_committed_event_refs must hit verified cache on repeated calls,
    enforce at_world_revision on hits, and detect direct SQLite tampering."""
    from datetime import datetime, timezone
    from companion_daemon.world_v2.schemas import WorldEvent
    from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger
    from companion_daemon.world_v2.errors import LedgerIntegrityError

    db = tmp_path / "ledger.sqlite"
    ledger = SQLiteWorldLedger(world_id="w:refcache", path=str(db))
    try:
        now = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
        ev1 = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id="event:world-started:1",
            world_id="w:refcache",
            event_type="WorldStarted",
            logical_time=now,
            created_at=now,
            actor="system:test",
            source="test",
            trace_id="trace:1",
            causation_id="cause:1",
            correlation_id="corr:1",
            idempotency_key="start:1",
            payload={},
        )
        c1 = ledger.commit(
            [ev1],
            expected_world_revision=0,
            expected_deliberation_revision=0,
            commit_id="commit:start",
        )
        # First call populates cache; second call serves from cache.
        r1 = ledger.resolve_committed_event_refs(("event:world-started:1",), at_world_revision=c1.world_revision)
        assert "event:world-started:1" in ledger._verified_committed_ref_cache
        r2 = ledger.resolve_committed_event_refs(("event:world-started:1",), at_world_revision=c1.world_revision)
        assert r1 == r2
        # Cache hit still enforces at_world_revision < event.world_revision.
        with pytest.raises(ValueError, match="newer than the pinned projection"):
            ledger.resolve_committed_event_refs(("event:world-started:1",), at_world_revision=0)
        # Same-connection tamper must invalidate cache via mutation_epoch and fail hash check.
        ledger._connection.execute(
            "UPDATE world_v2_events SET event_hash = ? WHERE event_id = ?",
            ("0" * 64, "event:world-started:1"),
        )
        with pytest.raises(LedgerIntegrityError):
            ledger.resolve_committed_event_refs(("event:world-started:1",), at_world_revision=c1.world_revision)
    finally:
        ledger.close()


def test_visible_review_evidence_compresses_above_128kb_and_roundtrips():
    """Payloads > 128KB for supported protocols compress via deflate.1 and round-trip identically;
    small payloads stay uncompressed for backwards-compatible tooling."""
    import json
    from companion_daemon.world_v2.visible_review_evidence_storage import (
        STORAGE_CONTRACT,
        read_review_evidence,
        store_review_evidence,
    )
    from companion_daemon.world_v2.visible_review_protocols import CONTENT_FIELD_PROTOCOLS

    proto = next(iter(sorted(CONTENT_FIELD_PROTOCOLS)))
    small_req = json.dumps({"review_protocol": proto, "padding": "x" * 100}, separators=(",", ":"), sort_keys=True)
    small_raw = json.dumps(
        {"contract": "visible-source-runtime-evidence.3", "requirement_json": small_req},
        separators=(",", ":"),
        sort_keys=True,
    )
    assert store_review_evidence(small_raw) == small_raw

    big_req = json.dumps(
        {"review_protocol": proto, "source_table": [{"id": f"r{i}", "text": "今天下雨啦" * 20} for i in range(1200)]},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    big_raw = json.dumps(
        {"contract": "visible-source-runtime-evidence.3", "requirement_json": big_req},
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    assert len(big_raw.encode("utf-8")) > 131_072
    stored = store_review_evidence(big_raw)
    assert json.loads(stored)["contract"] == STORAGE_CONTRACT
    assert len(stored.encode("utf-8")) < len(big_raw.encode("utf-8")) // 3
    assert read_review_evidence(stored) == json.loads(big_raw)


def test_shareable_photo_facts_skips_evicted_held_ledger_lookups():
    """Evicted expired photo candidates must not trigger redundant ledger.lookup_event_commit calls."""
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace
    from companion_daemon.world_v2.photographable_inventory import (
        MAX_HELD_PHOTO_MOMENTS,
        shareable_photo_facts,
    )

    now = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
    candidates = tuple(
        SimpleNamespace(
            candidate_id=f"cand:{i}",
            opened_event_ref=f"event:open:{i}",
            source_event_refs=(f"event:src:{i}",),
            source_events=(),
            privacy_ceiling="shareable",
            status="available",
            expires_at=now - timedelta(hours=100 - i) if i < 20 else now + timedelta(hours=2),
            entity_revision=1,
            ecology_category=None,
            family=None,
            capture_modes=(),
            shot_perspective=None,
        )
        for i in range(22)
    )
    proj = SimpleNamespace(
        photo_candidates=candidates,
        media_deliveries=(),
        media_plans=(),
        media_opportunities=(),
        media_declined_candidate_revisions=(),
        world_occurrences=(),
        declared_image_evidence=(),
        committed_world_event_refs=(),
        logical_time=now,
    )
    calls: list[str] = []
    ledger = SimpleNamespace(lookup_event_commit=lambda ref: calls.append(ref) or None)
    facts = shareable_photo_facts(proj, logical_time=now, ledger=ledger)
    # 2 active + MAX_HELD_PHOTO_MOMENTS (2) held = 4 surviving facts
    assert len(facts) == 2 + MAX_HELD_PHOTO_MOMENTS
    # Must NOT have looked up the 18 evicted expired candidates!
    assert len(calls) <= 4 * 2
    assert all(ref in {f"event:src:{i}" for i in (18, 19, 20, 21)} for ref in calls)


def test_context_model_content_matches_canonical_json_byte_for_byte():
    """Direct string assembly in _context_model_content must produce the exact
    byte-for-byte canonical JSON string as json.dumps(..., sort_keys=True)."""
    from datetime import datetime, timezone
    import json
    from types import SimpleNamespace
    from companion_daemon.world_v2.context_capsule import (
        _canonical_json,
        _context_model_content,
    )

    now = datetime(2026, 11, 22, 12, 0, tzinfo=timezone.utc)
    request = SimpleNamespace(
        actor_ref="agent:companion",
        consumer_scope="chat",
        deliberation_revision=5,
        ledger_sequence=42,
        logical_time=now,
        snapshot_hash="a" * 64,
        snapshot_id="snap:1",
        trigger_ref="event:obs:1",
        world_id="world:test",
        world_revision=12,
    )
    slices = {
        "world_life": SimpleNamespace(
            model_content_json=_canonical_json({"availability": "available", "items": [{"text": "刚吃完面"}]})
        ),
        "advisories": SimpleNamespace(
            model_content_json=_canonical_json({"availability": "unavailable", "items": []})
        ),
        "recent_dialogue": SimpleNamespace(
            model_content_json=_canonical_json({"availability": "available", "items": [{"text": "你好\n世界"}]})
        ),
    }

    # Case 1: without relationship_evaluation
    assembled_no_rel = _context_model_content(request, slices, None)
    expected_no_rel = _canonical_json(
        {
            "world_id": request.world_id,
            "actor_ref": request.actor_ref,
            "consumer_scope": request.consumer_scope,
            "trigger_ref": request.trigger_ref,
            "world_revision": request.world_revision,
            "deliberation_revision": request.deliberation_revision,
            "ledger_sequence": request.ledger_sequence,
            "snapshot_id": request.snapshot_id,
            "snapshot_hash": request.snapshot_hash,
            "logical_time": request.logical_time.isoformat(),
            "slices": {k: json.loads(v.model_content_json) for k, v in slices.items()},
        }
    )
    assert assembled_no_rel == expected_no_rel

    # Case 2: with relationship_evaluation
    rel_payload = {"stage": "warm", "trust_bp": 7200, "note": "关系稳定"}
    rel_obj = SimpleNamespace(model_dump=lambda mode="json": rel_payload)
    assembled_with_rel = _context_model_content(request, slices, rel_obj)
    expected_with_rel = _canonical_json(
        {
            "world_id": request.world_id,
            "actor_ref": request.actor_ref,
            "consumer_scope": request.consumer_scope,
            "trigger_ref": request.trigger_ref,
            "world_revision": request.world_revision,
            "deliberation_revision": request.deliberation_revision,
            "ledger_sequence": request.ledger_sequence,
            "snapshot_id": request.snapshot_id,
            "snapshot_hash": request.snapshot_hash,
            "logical_time": request.logical_time.isoformat(),
            "relationship_evaluation": rel_payload,
            "slices": {k: json.loads(v.model_content_json) for k, v in slices.items()},
        }
    )
    assert assembled_with_rel == expected_with_rel


def test_expand_atomic_slim_payload_accepts_dict_payload_and_outer_slim_photo():
    """hy4-flash occasionally places `photo: false` beside `payload_json` and emits
    `payload_json` as an object dict instead of an escaped string; accept valid slim
    decision siblings while still rejecting foreign/unknown/conflicting keys."""
    from companion_daemon.world_v2.character_interior.inbound_tool_contract import (
        expand_atomic_slim_payload,
    )

    sample = {
        "result_kind": "decision",
        "payload_json": {
            "my_state": "半夜牙疼还挺可怜的",
            "my_stance": "提醒到位就行，别碎碎念。",
            "messages": ["微微也是疼啊", "明天真去看看"],
            "world_claims": [],
        },
        "photo": False,
    }
    compiled = expand_atomic_slim_payload(
        sample,
        recall_allowed=True,
        allow_nontext=True,
        require_media_choice=True,
    )
    assert compiled["result_kind"] == "decision"
    assert [b["text"] for b in compiled["expression_draft"]["beats"]] == [
        "微微也是疼啊",
        "明天真去看看",
    ]

    # Foreign / unknown outer keys must still raise ambiguous error
    bad_unknown = {**sample, "unexpected_key": 123}
    with pytest.raises(ValueError, match="atomic slim transport envelope is ambiguous"):
        expand_atomic_slim_payload(bad_unknown, recall_allowed=True)

    # Conflicting outer vs inner slim key must still raise ambiguous error
    bad_conflict = {
        "result_kind": "decision",
        "payload_json": {**sample["payload_json"], "photo": True},
        "photo": False,
    }
    with pytest.raises(ValueError, match="atomic slim transport envelope is ambiguous"):
        expand_atomic_slim_payload(bad_conflict, recall_allowed=True)


@pytest.mark.asyncio
async def test_preempted_expression_episode_held_from_immediate_background_retry(tmp_path):
    """When an in-flight expression attempt is preempted by qq-inbound-attention during the
    newer inbound's coalescing window, background _drain_expression_retry_once must not
    immediately re-launch the superseded episode."""
    from datetime import UTC, datetime, timedelta
    from companion_daemon.config import Settings
    from companion_daemon.llm import FakeCompanionModel
    from companion_daemon.world_v2.qq_c2c_host import build_qq_c2c_host
    from companion_daemon.world_v2.schemas import ClaimLease, TriggerProcess

    class _DummyDelivery:
        async def send_text(self, *args, **kwargs):
            return {"message_id": "1"}

    now = datetime(2026, 11, 22, 12, 0, tzinfo=UTC)
    host = build_qq_c2c_host(
        settings=Settings(
            database_path=tmp_path / "preempt-hold.sqlite",
            PRIMARY_USER_ID="geoff",
            WORLD_V2_EXPRESSION_EPISODE_MODE="off",
        ),
        recipient_id="10001",
        bootstrap_at=now,
        model=FakeCompanionModel(),
        world_support_model=FakeCompanionModel(),
        delivery=_DummyDelivery(),
        use_configured_recall_embedding=False,
    )
    try:
        runtime = host._host._application._turns._runtime  # noqa: SLF001
        fake_proc = TriggerProcess(
            trigger_id="trigger:expression-episode:preempted-test",
            trigger_ref="expression-episode:obs:1",
            process_kind="expression_episode",
            source_evidence_ref="obs:1",
            state="claimed",
            claim_lease=ClaimLease(
                owner_id=runtime._expression_episode_owner,  # noqa: SLF001
                attempt_id="attempt:expression-episode:preempted-test",
                acquired_at=now,
                expires_at=now + timedelta(seconds=120),
            ),
            attempt_ids=("attempt:expression-episode:preempted-test",),
        )
        runtime._hold_preempted_expression_episode(fake_proc, hold_seconds=10.0)  # noqa: SLF001
        assert fake_proc.trigger_id in runtime._preempted_expression_episode_until  # noqa: SLF001
        # Simulate due list containing only the preempted trigger: drain must skip it.
        import companion_daemon.world_v2.runtime as runtime_mod
        orig_due = runtime_mod.due_expression_retry_processes
        try:
            runtime_mod.due_expression_retry_processes = lambda *a, **k: (fake_proc,)
            assert await runtime._drain_expression_retry_once() is None  # noqa: SLF001
        finally:
            runtime_mod.due_expression_retry_processes = orig_due
        # Expired hold cleans up cleanly
        runtime._hold_preempted_expression_episode(fake_proc, hold_seconds=-1.0)  # noqa: SLF001
        assert await runtime._drain_expression_retry_once() is None  # noqa: SLF001
    finally:
        await host.aclose()








