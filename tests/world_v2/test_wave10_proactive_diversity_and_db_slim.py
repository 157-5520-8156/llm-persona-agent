"""Wave 10 unit tests: rebalancing Bilibili/external-perception proactive spam,
prioritizing lived-life/inner outreach impulses, rendering inline [CQ:face,id=N],
tightening visible review compression & turn-store retention, and verifying
fail-closed offline DB slimming parity.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import pytest

from companion_daemon.onebot_adapter import _normalize_outbound_onebot_message
from companion_daemon.world_v2.life_content_store import (
    SQLiteImmutableLifeContentStore,
    StoredLifeContent,
    life_content_payload_hash,
)
from companion_daemon.world_v2.outreach_impulse_store import (
    SQLiteCharacterOutreachImpulseStore,
    authored_outreach_consideration_id,
)
from companion_daemon.world_v2.schemas import WorldEvent
from companion_daemon.world_v2.social_initiative import SocialInitiativeCompiler, SocialInitiativePolicy
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger
from companion_daemon.world_v2.visible_review_evidence_storage import (
    COMPRESS_ABOVE_BYTES,
    STORAGE_CONTRACT,
    read_review_evidence,
    store_review_evidence,
)
from companion_daemon.world_v2.visible_review_protocols import CONTENT_FIELD_PROTOCOLS


def _clock_event(event_id: str, *, world_id: str, at: datetime, prev: datetime) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=world_id,
        event_type="ClockAdvanced",
        logical_time=at,
        created_at=at,
        actor="system:clock",
        source="test:wave10",
        trace_id=f"trace:{event_id}",
        causation_id=f"cause:{event_id}",
        correlation_id=f"corr:{event_id}",
        idempotency_key=f"idem:{event_id}",
        payload={"logical_time_from": prev.isoformat(), "logical_time_to": at.isoformat()},
    )


def _ext_event(event_id: str, *, world_id: str, at: datetime) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=world_id,
        event_type="ObservationRecorded",
        logical_time=at,
        created_at=at,
        actor="user:primary",
        source="test:wave10",
        trace_id=f"trace:{event_id}",
        causation_id=f"cause:{event_id}",
        correlation_id=f"corr:{event_id}",
        idempotency_key=f"idem:{event_id}",
        payload={
            "observation_id": f"obs:{event_id}",
            "channel": "qq:c2c",
            "source_message_id": f"msg:{event_id}",
            "actor_ref": "user:primary",
            "text": "hi",
            "observed_at": at.isoformat(),
        },
    )


@pytest.mark.asyncio
async def test_wave10_social_initiative_prioritizes_life_over_bilibili_and_throttles_ext_18h(tmp_path: Path):
    db_path = tmp_path / "outreach.sqlite"
    world_id = "world:test:wave10-outreach"
    t0 = datetime(2026, 11, 24, 8, 0, tzinfo=UTC)
    ev1 = _ext_event("ev:ext:1", world_id=world_id, at=t0)
    ev2 = _ext_event("ev:life:2", world_id=world_id, at=t0 + timedelta(minutes=5))
    ev3 = _ext_event("ev:ext:3", world_id=world_id, at=t0 + timedelta(hours=3))

    events_by_id = {
        ev1.event_id: (ev1, SimpleNamespace(world_revision=1, ledger_sequence=1)),
        ev2.event_id: (ev2, SimpleNamespace(world_revision=2, ledger_sequence=2)),
        ev3.event_id: (ev3, SimpleNamespace(world_revision=3, ledger_sequence=3)),
    }
    stub_ledger = SimpleNamespace(
        world_id=world_id,
        blocks_event_loop=False,
        lookup_event_commit=lambda eid: events_by_id.get(eid),
    )
    proj = SimpleNamespace(
        world_id=world_id,
        world_revision=3,
        deliberation_revision=0,
        ledger_sequence=3,
        logical_time=t0 + timedelta(hours=3),
        committed_world_event_refs=tuple(
            SimpleNamespace(
                event_id=ev.event_id,
                event_type=ev.event_type,
                payload_hash=ev.payload_hash,
                world_revision=idx,
                logical_time=ev.logical_time,
            )
            for idx, ev in enumerate((ev1, ev2, ev3), start=1)
        ),
        trigger_processes=(),
        message_observations=(),
        completed_trigger_ids=(),
    )

    store = SQLiteCharacterOutreachImpulseStore(path=db_path, world_id=world_id)
    # Earlier external_perception impulse vs later world_stimulus_appraisal life impulse
    imp_ext = store.record(
        actor_ref="agent:companion",
        source_purpose="external_perception_attention",
        source_event_ref=ev1.event_id,
        source_event_hash=ev1.payload_hash,
        thought="刚刷到个B站鬼畜视频",
        created_at=t0,
    )
    imp_life = store.record(
        actor_ref="agent:companion",
        source_purpose="world_stimulus_appraisal",
        source_event_ref=ev2.event_id,
        source_event_hash=ev2.payload_hash,
        thought="刚从书店出来下小雨了，想顺口问问他那边冷不冷",
        created_at=t0 + timedelta(minutes=5),
    )

    compiler = SocialInitiativeCompiler(
        ledger=stub_ledger,
        actor_ref="agent:companion",
        policy=SocialInitiativePolicy(),
        outreach_impulse_store=store,
    )

    # 1. Life impulse wins priority over earlier external_perception impulse!
    opp = await compiler._authored_outreach_impulse_contact(
        proj,
        t0 + timedelta(minutes=10),
        excluded_consideration_ids=frozenset(),
    )
    assert opp is not None
    assert opp.authored_impulse_id == imp_life.impulse_id

    # 2. Mark imp_ext as consumed at t0 + 1h, then add another external_perception impulse at t0 + 3h
    store.mark_consumed(
        impulse_id=imp_life.impulse_id,
        consumed_by_consideration_id=authored_outreach_consideration_id(impulse_id=imp_life.impulse_id),
        consumed_at=t0 + timedelta(minutes=15),
    )
    store.mark_consumed(
        impulse_id=imp_ext.impulse_id,
        consumed_by_consideration_id=authored_outreach_consideration_id(impulse_id=imp_ext.impulse_id),
        consumed_at=t0 + timedelta(hours=1),
    )
    assert store.latest_consumed_at(
        actor_ref="agent:companion",
        source_purpose="external_perception_attention",
    ) == t0 + timedelta(hours=1)

    imp_ext2 = store.record(
        actor_ref="agent:companion",
        source_purpose="external_perception_attention",
        source_event_ref=ev3.event_id,
        source_event_hash=ev3.payload_hash,
        thought="又刷到一条热搜想转给他",
        created_at=t0 + timedelta(hours=3),
        ttl_seconds=86_400,
    )
    # Within 18h cooldown (only 2h since last external_perception outreach) -> blocked!
    blocked = await compiler._authored_outreach_impulse_contact(
        proj,
        t0 + timedelta(hours=3, minutes=5),
        excluded_consideration_ids=frozenset(),
    )
    assert blocked is None

    # After 18h cooldown elapses -> allowed again!
    allowed = await compiler._authored_outreach_impulse_contact(
        proj,
        t0 + timedelta(hours=19, minutes=5),
        excluded_consideration_ids=frozenset(),
    )
    assert allowed is not None
    assert allowed.authored_impulse_id == imp_ext2.impulse_id


def test_wave10_inline_cq_face_renders_as_native_face_segment():
    segs = _normalize_outbound_onebot_message("起名字的人是懂通宵的[CQ:face,id=14]")
    assert segs == [
        {"type": "text", "data": {"text": "起名字的人是懂通宵的"}},
        {"type": "face", "data": {"id": "14"}},
    ]


def test_wave10_visible_review_compresses_above_16kb_roundtrip():
    assert COMPRESS_ABOVE_BYTES == 16_384
    proto = next(iter(sorted(CONTENT_FIELD_PROTOCOLS)))
    med_req = json.dumps(
        {"review_protocol": proto, "rows": [{"id": f"r{i}", "txt": "今天天气不错" * 8} for i in range(400)]},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    med_raw = json.dumps(
        {"contract": "visible-source-runtime-evidence.3", "requirement_json": med_req},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    assert 16_384 < len(med_raw.encode("utf-8")) < 131_072
    stored = store_review_evidence(med_raw)
    assert json.loads(stored)["contract"] == STORAGE_CONTRACT
    assert read_review_evidence(stored) == json.loads(med_raw)


def test_wave10_offline_db_slim_preserves_semantic_hash_and_memories(tmp_path: Path):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
    from slim_world_v2_db import slim_world_v2_database

    db_path = tmp_path / "slim_test.sqlite"
    world_id = "world:test:wave10-slim"
    ledger = SQLiteWorldLedger(path=db_path, world_id=world_id)
    t0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    ledger.commit(
        (_clock_event("ev:clk:init", world_id=world_id, at=t0, prev=t0 - timedelta(minutes=1)),),
        expected_world_revision=0,
        expected_deliberation_revision=0,
        commit_id="commit:init",
    )
    ledger.close()

    # Seed ephemeral audit rows AND precious experience/memory rows into world_v2_life_content
    content_store = SQLiteImmutableLifeContentStore(path=db_path, world_id=world_id)
    audit_txt = "x" * 20_000
    keep_exp_txt = "在旧书店买到一本诗集"
    keep_mem_txt = json.dumps({"understandings": ["important"]})
    content_store.put_if_absent(
        StoredLifeContent(
            content_ref="content:world-author-request:" + "a" * 64,
            content_kind="raw_model_request",
            content_payload_hash=life_content_payload_hash(audit_txt),
            text=audit_txt,
        )
    )
    content_store.put_if_absent(
        StoredLifeContent(
            content_ref="content:experience:precious-1",
            content_kind="experience_summary",
            content_payload_hash=life_content_payload_hash(keep_exp_txt),
            text=keep_exp_txt,
        )
    )
    content_store.put_if_absent(
        StoredLifeContent(
            content_ref="memory-review-job:keep-1",
            content_kind="capability_manifest_audit",
            content_payload_hash=life_content_payload_hash(keep_mem_txt),
            text=keep_mem_txt,
        )
    )
    content_store.close()

    # Seed orphan junk world_id in head_state_items
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO world_v2_head_state_items(world_id, field, idx, item_json) VALUES (?, ?, ?, ?)",
        ("world:junk-orphan", "goals", 0, "{}"),
    )
    conn.commit()
    conn.close()

    backup_path = tmp_path / "backup.sqlite"
    report = slim_world_v2_database(
        db_path,
        world_id=world_id,
        apply=True,
        backup_path=backup_path,
        allow_running_daemon=True,
    )
    assert report["parity_ok"] is True
    assert report["integrity"] == "ok"
    assert report["prune_ephemeral_life_content_rows"] == 1
    assert report["prune_orphan_head_state_worlds"] == ["world:junk-orphan"]
    assert backup_path.exists()

    # Verify precious experience & memory-review-job rows survived untouched!
    conn = sqlite3.connect(str(db_path))
    remaining_refs = {
        r[0] for r in conn.execute("SELECT content_ref FROM world_v2_life_content").fetchall()
    }
    conn.close()
    assert "content:experience:precious-1" in remaining_refs
    assert "memory-review-job:keep-1" in remaining_refs
    assert "content:world-author-request:" + "a" * 64 not in remaining_refs
