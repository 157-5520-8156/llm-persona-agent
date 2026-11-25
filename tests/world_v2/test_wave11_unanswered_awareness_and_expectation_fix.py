"""Wave 11 unit tests:
1. Repairing the self-cancelling first-proactive expired_expectation / revisit bug
   where receipt_world_revision > source_world_revision suppressed her first
   unanswered proactive message's own wakeup.
2. Objective volatile-tail unanswered_gap_note when the counterpart ghosts her for
   >= 3 hours (and suppressing false positives on normal overnight goodnight sleep
   gaps < 12h or when the counterpart spoke last).
3. Prompt calibration preserving KV cache stability and natural emotional agency.
"""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    compact_slim4_inbound_wire,
)
from companion_daemon.world_v2.character_interior.inbound_prompt import (
    conversation_atomic_slim_system_prompt,
)
from companion_daemon.world_v2.schemas import WorldEvent
from companion_daemon.world_v2.social_initiative import (
    SocialInitiativeCompiler,
    SocialInitiativePolicy,
)


def _dummy_event(event_id: str, *, event_type: str, at: datetime) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id="world:test:wave11",
        event_type=event_type,
        logical_time=at,
        created_at=at,
        actor="agent:companion",
        source="test:wave11",
        trace_id=f"trace:{event_id}",
        causation_id=f"cause:{event_id}",
        correlation_id=f"corr:{event_id}",
        idempotency_key=f"idem:{event_id}",
        payload={"note": event_id},
    )


@pytest.mark.asyncio
async def test_wave11_first_proactive_expired_expectation_wakes_while_second_stays_blocked(monkeypatch):
    t0 = datetime(2026, 11, 25, 1, 0, tzinfo=UTC)
    t_exp = t0 + timedelta(hours=2)
    ev_src1 = _dummy_event("ev:src:1", event_type="ExternalPerceptionRecorded", at=t0)
    ev_rec1 = _dummy_event("ev:rec:1", event_type="ExecutionReceiptRecorded", at=t0 + timedelta(seconds=20))
    ev_src2 = _dummy_event("ev:src:2", event_type="ExternalPerceptionRecorded", at=t0 + timedelta(hours=1))
    ev_rec2 = _dummy_event("ev:rec:2", event_type="ExecutionReceiptRecorded", at=t0 + timedelta(hours=1, seconds=20))

    events_by_id = {
        ev_src1.event_id: (ev_src1, SimpleNamespace(world_revision=100, ledger_sequence=100)),
        ev_rec1.event_id: (ev_rec1, SimpleNamespace(world_revision=106, ledger_sequence=106)),
        ev_src2.event_id: (ev_src2, SimpleNamespace(world_revision=200, ledger_sequence=200)),
        ev_rec2.event_id: (ev_rec2, SimpleNamespace(world_revision=206, ledger_sequence=206)),
    }
    stub_ledger = SimpleNamespace(
        world_id="world:test:wave11",
        blocks_event_loop=False,
        lookup_event_commit=lambda eid: events_by_id.get(eid),
    )

    plan1 = SimpleNamespace(
        plan_id="plan:proactive:first",
        beats=(SimpleNamespace(action=SimpleNamespace(action_id="action:pro:1", kind="proactive_message")),),
    )
    plan2 = SimpleNamespace(
        plan_id="plan:proactive:second",
        beats=(SimpleNamespace(action=SimpleNamespace(action_id="action:pro:2", kind="proactive_message")),),
    )
    proc1 = SimpleNamespace(
        process_kind="proactive_action_deliberation",
        state="terminal",
        trigger_ref="proactive-consideration:consideration:social-initiative:authored-outreach-impulse:1",
        runtime_outcome_ref="proactive:authorized:action:pro:1",
        source_evidence_ref=ev_src1.event_id,
    )
    proc2 = SimpleNamespace(
        process_kind="proactive_action_deliberation",
        state="terminal",
        trigger_ref="proactive-consideration:consideration:social-initiative:authored-outreach-impulse:2",
        runtime_outcome_ref="proactive:authorized:action:pro:2",
        source_evidence_ref=ev_src2.event_id,
    )
    projection = SimpleNamespace(
        world_id="world:test:wave11",
        world_revision=210,
        deliberation_revision=0,
        ledger_sequence=210,
        logical_time=t_exp + timedelta(minutes=5),
        message_observations=(SimpleNamespace(world_revision=50),),
        expression_plan_manifests=(plan1, plan2),
        trigger_processes=(proc1, proc2),
        committed_world_event_refs=(
            SimpleNamespace(event_id=ev_src1.event_id, event_type=ev_src1.event_type, payload_hash=ev_src1.payload_hash, world_revision=100, logical_time=ev_src1.logical_time),
            SimpleNamespace(event_id=ev_rec1.event_id, event_type=ev_rec1.event_type, payload_hash=ev_rec1.payload_hash, world_revision=106, logical_time=ev_rec1.logical_time),
            SimpleNamespace(event_id=ev_src2.event_id, event_type=ev_src2.event_type, payload_hash=ev_src2.payload_hash, world_revision=200, logical_time=ev_src2.logical_time),
            SimpleNamespace(event_id=ev_rec2.event_id, event_type=ev_rec2.event_type, payload_hash=ev_rec2.payload_hash, world_revision=206, logical_time=ev_rec2.logical_time),
        ),
        completed_trigger_ids=(),
    )

    exp1 = SimpleNamespace(
        plan_id="plan:proactive:first",
        receipt_event_id=ev_rec1.event_id,
        receipt_world_revision=106,
        not_before=t0 + timedelta(minutes=30),
    )
    exp2 = SimpleNamespace(
        plan_id="plan:proactive:second",
        receipt_event_id=ev_rec2.event_id,
        receipt_world_revision=206,
        not_before=t0 + timedelta(hours=1, minutes=30),
    )

    from companion_daemon.world_v2 import social_initiative as si

    monkeypatch.setattr(si, "unanswered_response_expectations", lambda _p, due_only=True: (exp1, exp2))
    compiler = SocialInitiativeCompiler(
        ledger=stub_ledger,
        actor_ref="agent:companion",
        policy=SocialInitiativePolicy(),
    )

    # 1. First unanswered proactive expectation (rev 106 > src rev 100) MUST wake her up!
    opp1 = await compiler._expired_expectation_contact(
        projection,
        t_exp + timedelta(minutes=5),
        excluded_consideration_ids=frozenset(),
    )
    assert opp1 is not None
    assert opp1.source_kind == "expired_expectation"
    assert opp1.source_id == "plan:proactive:first"

    # 2. If first is already excluded/consumed, second consecutive unanswered proactive plan stays blocked!
    opp2 = await compiler._expired_expectation_contact(
        projection,
        t_exp + timedelta(minutes=5),
        excluded_consideration_ids=frozenset({opp1.consideration_id}),
    )
    assert opp2 is None


def test_wave11_unanswered_gap_note_triggers_on_ghosting_and_skips_goodnight_sleep():
    base_caps = {"modalities": ["text", "sticker"]}
    # Case 1: She shared something 9 hours ago, he left her on read and popped back with unrelated text
    pkt_ghosted = {
        "expression_capabilities": base_caps,
        "inner_life_snapshot": {
            "logical_time": "2026-11-25T10:37:00+00:00",
            "materials": {
                "logical_time": "2026-11-25T10:37:00+00:00",
                "recent_dialogue": [
                    {"speaker": "counterpart", "text": "在等你哄我", "occurred_at": "2026-11-24T16:04:48+00:00"},
                    {"speaker": "companion", "text": "刚才刷到今年Steam大奖提名", "occurred_at": "2026-11-25T01:37:29+00:00"},
                    {"speaker": "companion", "text": "居然有个叫“再五分钟就好奖”", "occurred_at": "2026-11-25T01:37:31+00:00"},
                    {"speaker": "counterpart", "text": "刚吃完晚饭，红烧肉好咸", "occurred_at": "2026-11-25T10:37:00+00:00", "continuity_reasons": ["current_turn"]},
                ],
            },
        },
        "current_trigger_message": {
            "text": "刚吃完晚饭，红烧肉好咸",
            "observed_at": "2026-11-25T10:37:00+00:00",
        },
    }
    out_ghosted = compact_slim4_inbound_wire(pkt_ghosted)
    note = out_ghosted["current_trigger_message"].get("unanswered_gap_note")
    assert isinstance(note, str)
    assert "约 9 小时前" in note
    assert "共 2 条" in note
    assert "Steam大奖提名" in note

    # Case 2: Normal overnight sleep after she literally said goodnight (<12h) -> NO false ghosting note!
    pkt_sleep = {
        "expression_capabilities": base_caps,
        "inner_life_snapshot": {
            "logical_time": "2026-11-25T00:35:00+00:00",
            "materials": {
                "logical_time": "2026-11-25T00:35:00+00:00",
                "recent_dialogue": [
                    {"speaker": "counterpart", "text": "那你早点睡", "occurred_at": "2026-11-24T16:30:00+00:00"},
                    {"speaker": "companion", "text": "嗯嗯晚安，赶紧闭眼睡吧你", "occurred_at": "2026-11-24T16:35:00+00:00"},
                    {"speaker": "counterpart", "text": "早安", "occurred_at": "2026-11-25T00:35:00+00:00", "continuity_reasons": ["current_turn"]},
                ],
            },
        },
        "current_trigger_message": {
            "text": "早安",
            "observed_at": "2026-11-25T00:35:00+00:00",
        },
    }
    out_sleep = compact_slim4_inbound_wire(pkt_sleep)
    assert "unanswered_gap_note" not in out_sleep["current_trigger_message"]

    # Case 3: Timely reply (20 min later) -> NO ghosting note!
    pkt_timely = {
        "expression_capabilities": base_caps,
        "inner_life_snapshot": {
            "logical_time": "2026-11-25T01:57:00+00:00",
            "materials": {
                "logical_time": "2026-11-25T01:57:00+00:00",
                "recent_dialogue": [
                    {"speaker": "companion", "text": "今天课上笔记好多", "occurred_at": "2026-11-25T01:37:00+00:00"},
                    {"speaker": "counterpart", "text": "哈哈辛苦了", "occurred_at": "2026-11-25T01:57:00+00:00", "continuity_reasons": ["current_turn"]},
                ],
            },
        },
        "current_trigger_message": {
            "text": "哈哈辛苦了",
            "observed_at": "2026-11-25T01:57:00+00:00",
        },
    }
    out_timely = compact_slim4_inbound_wire(pkt_timely)
    assert "unanswered_gap_note" not in out_timely["current_trigger_message"]

    # Case 4: live_chat_window fallback must NOT false-positive when counterpart already replied 2h ago
    pkt_lw_replied = {
        "expression_capabilities": base_caps,
        "inner_life_snapshot": {
            "logical_time": "2026-11-25T10:37:00+00:00",
            "materials": {"logical_time": "2026-11-25T10:37:00+00:00"},
        },
        "current_trigger_message": {
            "text": "顺便问下书店明天开不开门",
            "observed_at": "2026-11-25T10:37:00+00:00",
            "live_chat_window": [
                "我（6 小时前）：刚理完两箱书",
                "他（2 小时前）：辛苦啦",
                "他：顺便问下书店明天开不开门",
            ],
        },
    }
    out_lw_replied = compact_slim4_inbound_wire(pkt_lw_replied)
    assert "unanswered_gap_note" not in out_lw_replied["current_trigger_message"]

    # Case 5: live_chat_window fallback DOES trigger when her 6h-old message had zero prior counterpart reply
    pkt_lw_ghosted = {
        "expression_capabilities": base_caps,
        "inner_life_snapshot": {
            "logical_time": "2026-11-25T10:37:00+00:00",
            "materials": {"logical_time": "2026-11-25T10:37:00+00:00"},
        },
        "current_trigger_message": {
            "text": "晚饭红烧肉好咸",
            "observed_at": "2026-11-25T10:37:00+00:00",
            "live_chat_window": [
                "我（6 小时前）：刚理完两箱书累死了",
                "他：晚饭红烧肉好咸",
            ],
        },
    }
    out_lw_ghosted = compact_slim4_inbound_wire(pkt_lw_ghosted)
    assert "约 6 小时前" in str(out_lw_ghosted["current_trigger_message"].get("unanswered_gap_note") or "")


def test_wave11_inbound_prompt_allows_authentic_displeasure_when_ignored():
    prompt = conversation_atomic_slim_system_prompt(
        identity_instruction="你是沈知栀。",
        recall_available=True,
        private_cognition_scope=True,
        media_request_available=True,
    )
    assert "被晾着很久不回消息" in prompt
