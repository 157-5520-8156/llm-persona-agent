from __future__ import annotations

from datetime import datetime, timedelta, timezone
import inspect
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from companion_daemon.onebot_adapter import _normalize_outbound_onebot_message
from companion_daemon.world_v2.proactive_action import compile_proactive_self_history_advisories
from companion_daemon.world_v2.social_initiative import (
    SocialInitiativeCompiler,
    SocialInitiativePolicy,
)


def _dummy_compiler(policy: SocialInitiativePolicy | None = None) -> SocialInitiativeCompiler:
    return SocialInitiativeCompiler(
        ledger=SimpleNamespace(world_id="world:test:proactive", blocks_event_loop=False),
        actor_ref="agent:companion",
        policy=policy or SocialInitiativePolicy(),
    )


def test_onebot_outbound_converts_inline_doge_and_qq_faces() -> None:
    """[doge] / [狗头] / [微笑] must become real OneBot face segments, never raw ASCII text."""
    segs = _normalize_outbound_onebot_message("你说这也能吵[doge]")
    assert isinstance(segs, list)
    assert segs == [
        {"type": "text", "data": {"text": "你说这也能吵"}},
        {"type": "face", "data": {"id": "179"}},
    ]

    reply_segs = _normalize_outbound_onebot_message("[CQ:reply,id=12345] 哈哈真行[狗头]服了[微笑]")
    assert reply_segs == [
        {"type": "reply", "data": {"id": "12345"}},
        {"type": "text", "data": {"text": "哈哈真行"}},
        {"type": "face", "data": {"id": "179"}},
        {"type": "text", "data": {"text": "服了"}},
        {"type": "face", "data": {"id": "14"}},
    ]

    plain = _normalize_outbound_onebot_message("普通文字保持纯字符串不变")
    assert plain == "普通文字保持纯字符串不变"


@pytest.mark.asyncio
async def test_inside_out_abolishes_morning_dam_and_disables_polling_alarm_clocks() -> None:
    """Inside-Out outreach disables alarm-clock polling and honors character-authored timing without a morning dam."""
    from companion_daemon.world_v2.outreach_impulse_store import (
        AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON,
        InMemoryCharacterOutreachImpulseStore,
    )
    from companion_daemon.world_v2.schemas import WorldEvent

    policy = SocialInitiativePolicy()
    assert policy.inside_out_outreach_only is True
    compiler = _dummy_compiler(policy)
    assert not hasattr(compiler, "_morning_shared_outreach_release_at")
    assert not hasattr(compiler, "_situation_brewing_delay_seconds")

    tz = ZoneInfo("Asia/Shanghai")
    # Late-night 23:30 character-authored urge must be honored immediately without holding behind a morning dam
    t_late = datetime(2026, 11, 21, 23, 30, tzinfo=tz).astimezone(timezone.utc)
    src_event = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:private-impression:accepted:late-urge",
        world_id="world:test:proactive",
        event_type="PrivateImpressionAccepted",
        logical_time=t_late,
        created_at=t_late,
        actor="agent:companion",
        source="test",
        trace_id="trace:late",
        causation_id="cause:late",
        correlation_id="corr:late",
        idempotency_key="idem:late",
        payload={"impression_id": "imp:late"},
    )
    store = InMemoryCharacterOutreachImpulseStore(world_id="world:test:proactive")
    impulse = store.record(
        actor_ref="agent:companion",
        source_purpose="private_impression_reflection",
        source_event_ref=src_event.event_id,
        source_event_hash=src_event.payload_hash,
        thought="忽然想起刚才翻到那本书里有一段跟他聊过的话挺像的，想发一句问问他",
        created_at=t_late,
    )
    ledger = SimpleNamespace(
        world_id="world:test:proactive",
        blocks_event_loop=False,
        lookup_event_commit=lambda eid: (src_event, SimpleNamespace(world_revision=12))
        if eid == src_event.event_id
        else None,
    )
    compiler_with_store = SocialInitiativeCompiler(
        ledger=ledger,
        actor_ref="agent:companion",
        policy=policy,
        outreach_impulse_store=store,
    )
    proj = SimpleNamespace(
        world_id="world:test:proactive",
        logical_time=t_late + timedelta(minutes=1),
        message_observations=(),
        committed_world_event_refs=(
            SimpleNamespace(
                event_id=src_event.event_id,
                event_type=src_event.event_type,
                payload_hash=src_event.payload_hash,
                world_revision=12,
                logical_time=t_late,
            ),
        ),
        actions=(),
        trigger_processes=(),
        relationship_states=(),
        affect_episodes=(),
        plans=(),
        threads=(),
        commitments=(),
        expression_plan_manifests=(),
        response_expectations=(),
        world_occurrences=(),
        facts=(),
        private_impressions=(),
    )

    # Alarm-clock polling paths are strictly disabled in inside_out_outreach_only mode
    assert (
        await compiler_with_store._situation_independent_contact(  # noqa: SLF001
            proj, t_late + timedelta(minutes=1), excluded_consideration_ids=frozenset()
        )
        is None
    )
    assert (
        await compiler_with_store._long_silence_contact(  # noqa: SLF001
            proj, t_late + timedelta(minutes=1), excluded_consideration_ids=frozenset()
        )
        is None
    )

    opp = await compiler_with_store.next_opportunity(proj)
    assert opp is not None
    assert opp.authored_impulse_id == impulse.impulse_id
    assert opp.authored_outreach_thought == impulse.thought
    assert AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON in opp.cadence_reason_codes


def test_inside_out_removes_artificial_84h_muzzle_and_keeps_silent_streak_resilience() -> None:
    """Inside-Out uses only the minimal anti-double-fire cooldown (no 84h muzzle), and tech errors never erase silent_streak."""
    from companion_daemon.world_v2.social_initiative import effective_contact_cooldown_seconds

    policy = SocialInitiativePolicy()
    compiler = _dummy_compiler(policy)
    t0 = datetime(2026, 11, 19, 10, 0, tzinfo=timezone.utc)
    obs = SimpleNamespace(observation_id="obs:1", world_revision=10)
    obs_ref = SimpleNamespace(
        event_id="event:observation:obs:1",
        event_type="ObservationRecorded",
        world_revision=10,
        logical_time=t0,
    )

    def _make_proj(unanswered_waves: int, *, silent_count: int = 0, include_tech_err: bool = False):
        actions = []
        procs = []
        refs = [obs_ref]
        last_t = t0 + timedelta(hours=3)
        for i in range(unanswered_waves):
            at = t0 + timedelta(hours=3 + i * 20)
            last_t = at
            aid = f"action:proactive:{i}"
            src_id = f"event:src:auth:{i}"
            refs.append(
                SimpleNamespace(
                    event_id=src_id,
                    event_type="WorldOccurrenceSettled",
                    world_revision=20 + i * 5,
                    logical_time=at,
                )
            )
            actions.append(
                SimpleNamespace(
                    action_id=aid,
                    kind="proactive_message",
                    state="delivered",
                    expression_plan_id=f"plan:proactive:{i}",
                    world_revision=21 + i * 5,
                    last_updated_revision=21 + i * 5,
                    logical_time=at,
                )
            )
            procs.append(
                SimpleNamespace(
                    process_kind="proactive_action_deliberation",
                    state="terminal",
                    trigger_id=f"proactive-consideration:consideration:social-initiative:situation-independent:auth{i}",
                    trigger_ref=f"proactive-consideration:consideration:social-initiative:situation-independent:auth{i}",
                    source_evidence_ref=src_id,
                    runtime_outcome_ref=f"proactive:authorized:{aid}",
                    claim_lease=SimpleNamespace(acquired_at=at),
                )
            )
        for j in range(silent_count):
            at = last_t + timedelta(hours=24 * (j + 1))
            src_id = f"event:src:silent:{j}"
            refs.append(
                SimpleNamespace(
                    event_id=src_id,
                    event_type="WorldOccurrenceSettled",
                    world_revision=100 + j * 5,
                    logical_time=at,
                )
            )
            procs.append(
                SimpleNamespace(
                    process_kind="proactive_action_deliberation",
                    state="terminal",
                    trigger_id=f"proactive-consideration:consideration:social-initiative:situation-independent:sil{j}",
                    trigger_ref=f"proactive-consideration:consideration:social-initiative:situation-independent:sil{j}",
                    source_evidence_ref=src_id,
                    runtime_outcome_ref="proactive:silent",
                    claim_lease=SimpleNamespace(acquired_at=at),
                )
            )
        if include_tech_err:
            at = last_t + timedelta(hours=24 * (silent_count + 1))
            src_id = "event:src:techerr"
            refs.append(
                SimpleNamespace(
                    event_id=src_id,
                    event_type="WorldOccurrenceSettled",
                    world_revision=200,
                    logical_time=at,
                )
            )
            procs.append(
                SimpleNamespace(
                    process_kind="proactive_action_deliberation",
                    state="terminal",
                    trigger_id="proactive-consideration:consideration:social-initiative:situation-independent:err",
                    trigger_ref="proactive-consideration:consideration:social-initiative:situation-independent:err",
                    source_evidence_ref=src_id,
                    runtime_outcome_ref="proactive:source-binding-invalid",
                    claim_lease=SimpleNamespace(acquired_at=at),
                )
            )
        return SimpleNamespace(
            world_id="world:companion-v2:qq-c2c:geoff",
            logical_time=last_t + timedelta(hours=4),
            message_observations=(obs,),
            committed_world_event_refs=tuple(refs),
            actions=tuple(actions),
            trigger_processes=tuple(procs),
            relationship_states=(),
            affect_episodes=(),
            plans=(),
        )

    # Even after 3 unanswered waves, Inside-Out imposes ONLY the minimal 15m anti-double-fire guard
    # (no artificial 16h/42h/84h muzzle — she owns her own silence or urge!).
    p3 = _make_proj(3)
    assert effective_contact_cooldown_seconds(p3, policy=policy) == policy.contact_cooldown_seconds == 900
    assert not hasattr(compiler, "_shared_outreach_cooldown_seconds")

    # Technical error after silent must STILL NOT reset silent_streak
    p_err = _make_proj(1, silent_count=1, include_tech_err=True)
    assert compiler._shared_outreach_silent_streak(p_err) == 1  # noqa: SLF001


def test_proactive_self_history_surfaces_recent_silent_restraint_without_corner_brackets() -> None:
    """Cross-day silent restraint stance must be objectively visible in proactive_self_history."""
    t_in = datetime(2026, 11, 19, 10, 0, tzinfo=timezone.utc)
    t_sil = datetime(2026, 11, 21, 2, 0, tzinfo=timezone.utc)
    t_now = datetime(2026, 11, 22, 1, 0, tzinfo=timezone.utc)
    proj = SimpleNamespace(
        logical_time=t_now,
        message_observations=(SimpleNamespace(observation_id="obs:1", world_revision=10),),
        committed_world_event_refs=(
            SimpleNamespace(event_id="event:obs:1", event_type="ObservationRecorded", world_revision=10, logical_time=t_in),
            SimpleNamespace(event_id="event:clock:now", event_type="ClockAdvanced", world_revision=50, logical_time=t_now),
        ),
        actions=(),
        execution_receipts=(),
        response_expectations=(),
        trigger_processes=(
            SimpleNamespace(
                process_kind="proactive_action_deliberation",
                state="terminal",
                runtime_outcome_ref="proactive:silent",
                source_evidence_ref="event:src:sil:1",
                completed_at=t_sil,
                updated_at=t_sil,
                claim_lease=SimpleNamespace(acquired_at=t_sil),
            ),
        ),
        appraisals=(
            SimpleNamespace(
                accepted_at=t_sil,
                hypotheses=(SimpleNamespace(meaning="这两天我已经发了十几条他一条没回，再往上堆没必要。"),),
                origin=SimpleNamespace(accepted_event_ref="event:appraisal:sil:1"),
            ),
        ),
    )
    advisories = compile_proactive_self_history_advisories(
        proj,
        actor_ref="agent:companion",
        target="conversation:qq:c2c:2759284998",
    )
    assert len(advisories) == 1
    cands = {c.candidate_ref: c.value for c in advisories[0].candidates}
    assert "self-history:recent_silent_restraint" in cands
    val = cands["self-history:recent_silent_restraint"]
    assert "1次主动考虑过联系他但自己选择了不发" in val
    assert "再往上堆没必要" in val
    assert "「" not in val and "」" not in val


def test_qq_c2c_host_paces_priority_proactive_beats_and_prompt_has_no_examples() -> None:
    """scheduler_once must call _pace_followup_beat before priority_action_ids, and proactive prompt stays example-free."""
    from companion_daemon.world_v2.qq_c2c_host import QQC2CHost
    from companion_daemon.world_v2.character_interior import structured_role

    src = inspect.getsource(QQC2CHost)
    idx_loop = src.index("for priority_action_id in priority_action_ids[:max_action_units]:")
    snippet = src[idx_loop : idx_loop + 320]
    assert "_pace_followup_beat(target_action_id=priority_action_id)" in snippet
    assert "_hold_before_send_while_peer_typing()" in snippet

    # Item 9 four-dilemma check: proactive prompt has zero concrete examples.
    sr_src = inspect.getsource(structured_role)
    assert "不必把毫不相干的两件事硬拼进同一段发言" in sr_src
    for bad in ("比如", "例如", "譬如"):
        idx = sr_src.index("这是你此刻私下的主动发消息判断")
        block = sr_src[idx : idx + 1500]
        assert bad not in block
