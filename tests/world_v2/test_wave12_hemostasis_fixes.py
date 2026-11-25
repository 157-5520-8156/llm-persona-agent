"""Wave 12 regression tests for the 5 pure-technical hemostasis fixes:
1. NameError fixes: lived_story.expand_lived_story_hits (visited_keys + 2nd-hop BFS default),
   intimate_consent_contract UTC import, image_generation asyncio.sleep.
2. Inbound context 8-hour UTC->CST (Asia/Shanghai) timestamp fix + volatile_last_row appraisal preservation.
3. Static world_planning syllabus excluded from recent_self_experiences and week_diary.
4. NapCat receiptless actions (reaction/typing/poke/recall returning retcode=0, data=None)
   settle as terminal 'delivered' instead of dying as ActionUnknown after 120s.
5. proactive_contact canonical tool schema stays flat & compact (<25KB instead of 108KB O(N^2)).
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from types import SimpleNamespace

import pytest

from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    _short_iso_stamp,
    _short_local_hhmm,
    compact_slim4_inbound_wire,
)
from companion_daemon.world_v2.character_interior.snapshot_compiler import _week_diary
from companion_daemon.world_v2.character_interior.structured_role_tool_contract import (
    StructuredRoleToolContracts,
)
from companion_daemon.world_v2.intimate_consent_contract import (
    ADULT_MEDIA_CONSENT_ID,
    _select_latest_adult_media_consent,
)
from companion_daemon.world_v2.lived_story import expand_lived_story_hits
from companion_daemon.world_v2.platform_action_executor import PlatformDispatchRequest
from companion_daemon.world_v2.qq_c2c_transport import QQC2CPlatformTransport
from companion_daemon.world_v2.recall_index import (
    RecallCursor,
    RecallDocument,
    RecallHit,
    RecallQuery,
    RecallSourceBinding,
)


def _mk_doc(doc_id: str, at: datetime, text: str, links: tuple[str, ...]) -> RecallDocument:
    return RecallDocument(
        document_id=doc_id,
        memory_kind="episodic",
        source_item_ref=f"exp:{doc_id}",
        source_slice="recent_experiences",
        source_refs=(f"ev:{doc_id}",),
        source_bindings=(
            RecallSourceBinding(
                source_kind="committed_event",
                authority_type="ExperienceCommitted",
                ref=f"ev:{doc_id}",
                source_world_revision=1,
                immutable_hash="a" * 64,
            ),
        ),
        source_world_revision=1,
        text=text,
        actor_ref="agent:companion",
        subject_refs=("agent:companion",),
        link_refs=links,
        occurred_from=at,
        privacy_class="private",
    )


def test_wave12_lived_story_expand_handles_overflow_and_second_hop_without_nameerror() -> None:
    t0 = datetime(2026, 11, 24, 12, 0, tzinfo=UTC)
    doc_seed = _mk_doc("seed", t0, "A" * 1800, ("lived-story-link:l1",))
    doc_hop1 = _mk_doc("hop1", t0 + timedelta(minutes=1), "B" * 1800, ("lived-story-link:l1", "lived-story-link:l2"))
    doc_hop2 = _mk_doc("hop2", t0 + timedelta(minutes=2), "C" * 1800, ("lived-story-link:l2",))
    extra_hits = [
        RecallHit(
            document=_mk_doc(f"extra:{i}", t0 + timedelta(minutes=10 + i), "X" * 200, ()),
            match_channels=("lexical",),
            score_bp=5000,
            lexical_score_bp=5000,
            dense_score_bp=0,
            temporal_score_bp=0,
            structured_score_bp=0,
            accessibility_offset_bp=0,
        )
        for i in range(5)
    ]
    hits = (
        RecallHit(
            document=doc_seed,
            match_channels=("lexical",),
            score_bp=9000,
            lexical_score_bp=9000,
            dense_score_bp=0,
            temporal_score_bp=0,
            structured_score_bp=0,
            accessibility_offset_bp=0,
        ),
        *extra_hits,
    )
    query = RecallQuery(
        query_text="seed",
        cursor=RecallCursor(world_revision=1, deliberation_revision=0, ledger_sequence=1),
        actor_ref="agent:companion",
        subject_refs=("agent:companion",),
        viewer_privacy_ceiling="private",
        at=t0,
        accessibility_seed="seed-1",
        limit=6,
    )
    # Must NOT raise NameError('keys') or StopIteration on 2nd-hop doc_hop2
    out = expand_lived_story_hits(
        hits=hits,
        eligible_rows=[(doc_seed, ""), (doc_hop1, ""), (doc_hop2, "")],
        query=query,
        index_version="world-v2-recall-index.hybrid.20",
    )
    assert len(out) >= 1


def test_wave12_intimate_consent_handles_none_updated_at_without_nameerror() -> None:
    proj = SimpleNamespace(
        consent_grants=(
            SimpleNamespace(
                consent_id=ADULT_MEDIA_CONSENT_ID,
                entity_revision=1,
                updated_at=None,
                values=SimpleNamespace(
                    capability_id="capability:world-v2:adult-media",
                    grantor_ref="user:1",
                    status="granted",
                ),
            ),
        )
    )
    rec = _select_latest_adult_media_consent(proj, recipient_ref="user:1")
    assert rec is not None and rec.consent_id == ADULT_MEDIA_CONSENT_ID


def test_wave12_inbound_timestamps_convert_utc_to_shanghai_and_preserve_volatile_appraisal() -> None:
    # 2026-11-24T14:21:00Z -> 11-24 22:21 CST; 15:10-21:10Z -> 23:10-05:10 CST
    assert _short_iso_stamp("2026-11-24T14:21:00Z") == "11-24 22:21"
    assert _short_local_hhmm("2026-11-24T15:10:00Z") == "23:10"
    assert _short_local_hhmm("2026-11-24T21:10:00Z") == "05:10"

    pkt = {
        "expression_capabilities": {"modalities": ["text"]},
        "plan_management": {
            "plans": [
                {
                    "plan_id": "plan:sleep:1",
                    "status": "active",
                    "intention": "睡觉",
                    "scheduled_window": {
                        "opens_at": "2026-11-24T15:10:00Z",
                        "closes_at": "2026-11-24T21:10:00Z",
                    },
                }
            ]
        },
        "inner_life_snapshot": {
            "logical_time": "2026-11-24T16:35:00Z",
            "materials": {
                "logical_time": "2026-11-24T16:35:00Z",
                "relevant_facts": [
                    {
                        "subject_ref": "user:primary",
                        "predicate": "health.condition",
                        "value": "最近长胖了",
                        "updated_at": "2026-11-24T14:15:00Z",
                    }
                ],
                "appraisals": {
                    "columns": ["at", "readings"],
                    "stable_rows": [["2026-11-24T11:00:00Z", [["旧评估一条"]]]],
                    "volatile_last_row": ["2026-11-24T16:06:00Z", [["最新的一条评估不能丢"]]],
                },
            },
        },
        "current_trigger_message": {
            "text": "晚安",
            "observed_at": "2026-11-24T16:35:00Z",
        },
    }
    out = compact_slim4_inbound_wire(pkt)
    assert out["plan_management"]["plans"][0]["window"] == "23:10-05:10"
    facts = out["inner_life_snapshot"]["materials"]["relevant_facts"]
    assert any("11-24 22:15" in str(f) for f in facts)
    appraisals = out["inner_life_snapshot"]["materials"]["appraisals"]
    assert "旧评估一条" in appraisals
    assert "最新的一条评估不能丢" in appraisals


def test_wave12_week_diary_excludes_static_world_planning_boilerplate() -> None:
    lt = datetime(2026, 11, 24, 16, 35, tzinfo=UTC)
    entries = [
        {
            "source_ref": "event:plan:syllabus",
            "world_planning": {"title": "华东师大校园学期日常安排（2026-2027）"},
            "settled_at": "2026-11-24T10:00:00Z",
            "content": {"text": "华东师大校园学期日常安排（2026-2027）"},
        },
        {
            "source_ref": "event:real:1",
            "settled_at": "2026-11-24T12:00:00Z",
            "content": {"text": "下午去书店帮我妈拆了两箱新到的散文集"},
        },
    ]
    diary = _week_diary(entries, lt)
    assert len(diary) == 1
    assert "书店" in str(diary[0].get("line"))


@pytest.mark.asyncio
async def test_wave12_napcat_receiptless_actions_settle_as_delivered_not_unverified() -> None:
    class _StubNapCatDelivery:
        async def send_text(self, recipient_id: str, text: str) -> dict[str, object]:
            return {"status": "ok", "retcode": 0, "data": {"message_id": "msg-1"}}

        async def send_reaction(
            self, recipient_id: str, *, message_id: str, reaction_id: str
        ) -> dict[str, object]:
            return {"status": "ok", "retcode": 0, "data": None}

        async def send_typing(self, recipient_id: str, *, state: str) -> dict[str, object]:
            return {"status": "ok", "retcode": 0, "data": None}

        async def send_poke(self, recipient_id: str) -> dict[str, object]:
            return {"status": "ok", "retcode": 0, "data": None}

    transport = QQC2CPlatformTransport(
        delivery=_StubNapCatDelivery(),
        recipients_by_target={"qq:2759284998": "2759284998"},
        now=lambda: datetime(2026, 11, 25, 0, 0, tzinfo=UTC),
    )
    req_react = PlatformDispatchRequest(
        action_id="act:react:1",
        idempotency_key="idem:react:1",
        target="qq:2759284998",
        kind="reaction",
        payload_ref="payload:react:1",
        payload_hash="sha256:" + "a" * 64,
        content_type="application/vnd.world-v2.reaction+json",
        body=json.dumps(
            {
                "provider_message_id": "12345",
                "reaction_id": "thumbs_up",
                "version": "expression-reaction.1",
            }
        ),
    )
    rec_react = await transport.send(req_react)
    assert rec_react.status == "delivered"
    assert ":unverified:" not in rec_react.provider_ref

    req_typing = PlatformDispatchRequest(
        action_id="act:typing:1",
        idempotency_key="idem:typing:1",
        target="qq:2759284998",
        kind="typing",
        payload_ref="payload:typing:1",
        payload_hash="sha256:" + "b" * 64,
        content_type="application/vnd.world-v2.typing+json",
        body=json.dumps({"state": "composing", "version": "expression-typing.1"}),
    )
    rec_typing = await transport.send(req_typing)
    assert rec_typing.status == "delivered"

    req_poke = PlatformDispatchRequest(
        action_id="act:poke:1",
        idempotency_key="idem:poke:1",
        target="qq:2759284998",
        kind="reply",
        payload_ref="payload:poke:1",
        payload_hash="sha256:" + "c" * 64,
        content_type="text/plain",
        body="[CQ:poke]",
    )
    rec_poke = await transport.send(req_poke)
    assert rec_poke.status == "delivered"


def test_wave12_proactive_contact_tool_schema_is_compact_not_108kb_quadratic_explosion() -> None:
    caps = {
        "modalities": ["text", "sticker", "reaction", "typing"],
        "max_beats": 8,
        "max_later_beats": 4,
        "reaction_options": [{"option_id": f"react:{i}"} for i in range(12)],
        "sticker_options": [{"option_id": f"qq-face:{i}"} for i in range(41)],
    }
    contract = StructuredRoleToolContracts().proactive_contact(
        capability_payload={"expression_capabilities": caps},
        recall_allowed=True,
    )
    serialized = json.dumps(contract.provider_tools, ensure_ascii=False, separators=(",", ":"))
    # Previously 107,995 bytes due to 36x deepcopy prefixItems! Must now be < 25 KB.
    assert len(serialized) < 25_000, f"proactive tool schema bloated: {len(serialized)} bytes"
