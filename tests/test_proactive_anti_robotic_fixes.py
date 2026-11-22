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


def test_morning_release_is_non_clockwork_after_night_rest_and_varies_across_days() -> None:
    """Morning unprompted outreach must respect 00:00-08:00 night_rest and vary organically across days."""
    compiler = _dummy_compiler()
    tz = ZoneInfo("Asia/Shanghai")
    proj = SimpleNamespace(world_id="world:companion-v2:qq-c2c:geoff")

    seen_hm: set[tuple[int, int]] = set()
    for day in range(18, 28):
        dt = datetime(2026, 11, day, 7, 1, tzinfo=tz).astimezone(timezone.utc)
        release = compiler._morning_shared_outreach_release_at(proj, dt)
        local_rel = release.astimezone(tz)
        assert local_rel.date() == datetime(2026, 11, day, tzinfo=tz).date()
        # Strictly after 08:00 night_rest end and within 08:23..11:35
        total_min = local_rel.hour * 60 + local_rel.minute
        assert 8 * 60 + 23 <= total_min <= 11 * 60 + 35
        # Must block 07:01 sharp!
        assert dt < release
        seen_hm.add((local_rel.hour, local_rel.minute))
    assert len(seen_hm) >= 7, "Morning release must vary across days rather than repeating a clockwork hour"

    # Daytime situation brewing delay must be 7..41 minutes, never 0 on :00 ticks.
    delays = {
        compiler._situation_brewing_delay_seconds(anchor_event_id=f"ev:{i}")
        for i in range(12)
    }
    assert all(7 * 60 <= d <= 41 * 60 for d in delays)
    assert len(delays) >= 6


def test_progressive_unanswered_backoff_and_silent_streak_resilience() -> None:
    """Unanswered outreach waves must back off progressively (16h -> 42h -> 84h+) and tech errors must not break silent_streak."""
    compiler = _dummy_compiler()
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

    # 1 unanswered wave -> >= 16h cooldown, NOT allowed 4h later; daily cap = 1
    p1 = _make_proj(1)
    last1 = compiler._last_shared_outreach_at(p1)
    assert last1 is not None
    cd1 = compiler._shared_outreach_cooldown_seconds(p1, last_at=last1, logical_time=last1 + timedelta(hours=4))
    assert 16 * 3600 <= cd1 <= 22 * 3600
    assert compiler._shared_outreach_budget_allows(p1, last1 + timedelta(hours=4)) is False

    # 2 unanswered waves -> 42..60h cooldown
    p2 = _make_proj(2)
    last2 = compiler._last_shared_outreach_at(p2)
    assert last2 is not None
    cd2 = compiler._shared_outreach_cooldown_seconds(p2, last_at=last2, logical_time=last2 + timedelta(hours=24))
    assert 42 * 3600 <= cd2 <= 60 * 3600
    assert compiler._shared_outreach_budget_allows(p2, last2 + timedelta(hours=24)) is False

    # 3 unanswered waves -> 84..120h (3.5..5 days) cooldown
    p3 = _make_proj(3)
    last3 = compiler._last_shared_outreach_at(p3)
    assert last3 is not None
    cd3 = compiler._shared_outreach_cooldown_seconds(p3, last_at=last3, logical_time=last3 + timedelta(hours=48))
    assert 84 * 3600 <= cd3 <= 120 * 3600
    assert compiler._shared_outreach_budget_allows(p3, last3 + timedelta(hours=48)) is False

    # Technical error after silent must NOT reset silent_streak
    p_err = _make_proj(1, silent_count=1, include_tech_err=True)
    assert compiler._shared_outreach_silent_streak(p_err) == 1
    last_e = compiler._last_shared_outreach_at(p_err)
    assert last_e is not None
    cd_e = compiler._shared_outreach_cooldown_seconds(p_err, last_at=last_e, logical_time=last_e + timedelta(hours=6))
    assert cd_e >= 22 * 3600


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
