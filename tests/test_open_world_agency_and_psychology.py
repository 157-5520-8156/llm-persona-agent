from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
import json
import pytest

from companion_daemon.world_v2.activity_continuation_source import (
    latest_completion_source,
)
from companion_daemon.world_v2.appearance_state import (
    AppearanceStateProjection,
    DEFAULT_APPEARANCE_STATE_LIFETIME,
    VisibleAppearanceAttribute,
    appearance_state_at,
)
from companion_daemon.world_v2.day_open_opportunity import (
    DayOpenAttempt,
    DayOpenJournal,
    day_open_store_for_ledger,
    pending_activity_continuation_source,
)
from companion_daemon.world_v2.intimate_consent_contract import (
    ADULT_MEDIA_ACTION_SCOPE,
    ADULT_MEDIA_CAPABILITY_ID,
    ADULT_MEDIA_CAPABILITY_KIND,
    ADULT_MEDIA_CONSENT_ID,
    evaluate_mutual_intimate_consent,
)
from companion_daemon.world_v2.life_development_draft import (
    LifeDevelopmentVisualEvidenceDraft,
)
from companion_daemon.world_v2.media_opportunity_authorizer import (
    MediaOpportunityAuthorizer,
)
from companion_daemon.world_v2.relationship_reducers import (
    RELATIONSHIP_POLICY_DIGEST,
    relationship_primary_id,
)
from companion_daemon.world_v2.schemas import (
    RelationshipStateProjection,
    RelationshipVariablesProjection,
)
from companion_daemon.world_v2.world_consequence_author_tool import (
    CONTRACT as AUTHOR_TOOL_CONTRACT,
    _static_author_tools,
)
from companion_daemon.world_v2.world_environment_attention import (
    environment_attention,
)


NOW = datetime(2026, 11, 22, 12, 0, 0, tzinfo=UTC)


def _dummy_plan(
    *,
    plan_id: str,
    status: str,
    closes_at: datetime | None,
    accepted_event_ref: str = "event:plan:1",
    world_revision: int = 10,
    actor: str = "agent:companion",
) -> SimpleNamespace:
    return SimpleNamespace(
        plan_id=plan_id,
        owner_actor_ref=actor,
        status=status,
        entity_revision=1,
        supersedes_plan_id=None,
        terminal_reason_ref=None,
        scheduled_window=(
            SimpleNamespace(opens_at=closes_at - timedelta(hours=1), closes_at=closes_at)
            if closes_at is not None
            else None
        ),
        authority_origin=SimpleNamespace(
            accepted_event_ref=accepted_event_ref,
            accepted_world_revision=world_revision,
            accepted_payload_hash="a" * 64,
        ),
    )


def _dummy_state_with_completion(
    *,
    completed_event_ref: str = "event:world-plan-response:done:1",
    extra_plans: tuple[object, ...] = (),
    logical_time: datetime = NOW,
) -> SimpleNamespace:
    completed = _dummy_plan(
        plan_id="plan:self:done",
        status="completed",
        closes_at=logical_time - timedelta(minutes=20),
        accepted_event_ref=completed_event_ref,
        world_revision=50,
    )
    event_ref = SimpleNamespace(
        event_id=completed_event_ref,
        event_type="ActivityCompleted",
        world_revision=50,
        payload_hash="a" * 64,
        logical_time=logical_time - timedelta(minutes=20),
    )
    return SimpleNamespace(
        world_id="world:test:day-open",
        logical_time=logical_time,
        world_revision=60,
        plans=(completed, *extra_plans),
        committed_world_event_refs=(event_ref,),
    )


def test_expired_legacy_planned_plan_does_not_starve_activity_continuation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Mimic the live epoch2 stale August 2026 planned plan
    stale_august = _dummy_plan(
        plan_id="plan:life-development:stale-aug",
        status="planned",
        closes_at=NOW - timedelta(days=90),
        accepted_event_ref="event:plan:stale-aug",
        world_revision=5,
    )
    state = _dummy_state_with_completion(extra_plans=(stale_august,))
    monkeypatch.setattr(
        "companion_daemon.world_v2.schemas.validate_plan_authority_state",
        lambda *_a, **_kw: None,
    )
    source = latest_completion_source(
        state,
        actor_ref="agent:companion",
        include_abandoned=True,
        allow_existing_plans=False,
    )
    assert source is not None
    assert source.plan_id == "plan:self:done"

    # A genuinely live future plan MUST still block continuation when allow_existing_plans=False
    live_future = _dummy_plan(
        plan_id="plan:self:upcoming",
        status="planned",
        closes_at=NOW + timedelta(hours=2),
        accepted_event_ref="event:plan:upcoming",
        world_revision=55,
    )
    state_live = _dummy_state_with_completion(extra_plans=(live_future,))
    assert (
        latest_completion_source(
            state_live,
            actor_ref="agent:companion",
            include_abandoned=True,
            allow_existing_plans=False,
        )
        is None
    )


def test_day_open_continuation_honors_min_interval_and_world_plan_response(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("WORLD_V2_ACTIVITY_MIN_INTERVAL_SECONDS", "900")
    monkeypatch.setattr(
        "companion_daemon.world_v2.schemas.validate_plan_authority_state",
        lambda *_a, **_kw: None,
    )

    class _FakeLedger:
        world_id = "world:test:day-open"

    ledger = _FakeLedger()
    store = day_open_store_for_ledger(ledger)
    # Record a terminal prior attempt 20 minutes ago (> 900s, < old hardcoded 14400s!)
    prior_time = NOW - timedelta(minutes=20)
    prior_opp = SimpleNamespace(
        model_dump_json=lambda: "{}",
        logical_time=prior_time,
    )
    # Bypass full InteriorOpportunity construction via model_construct for unit check
    attempt = DayOpenAttempt.model_construct(ordinal=1, opportunity=prior_opp)
    journal = DayOpenJournal.model_construct(
        contract="day-open-opportunity-journal.3",
        actor_ref="agent:companion",
        day_key="2026-11-22",
        completion_source=None,
        attempts=(attempt,),
        terminal=True,
        terminal_reason="role_planned",
    )
    store._memory[("agent:companion", "2026-11-22")] = json.dumps(
        {
            "contract": "day-open-opportunity-journal.3",
            "actor_ref": "agent:companion",
            "day_key": "2026-11-22",
            "attempts": [
                {
                    "ordinal": 1,
                    "opportunity": {
                        "inner_turn_ref": "turn:1",
                        "opportunity_ref": "opp:1",
                        "world_id": "world:test:day-open",
                        "actor_ref": "agent:companion",
                        "trigger_ref": "event:clock:1",
                        "cursor": {
                            "world_revision": 1,
                            "deliberation_revision": 0,
                            "ledger_sequence": 1,
                        },
                        "logical_time": prior_time.isoformat(),
                        "purpose": "activity_lifecycle_choice",
                        "source_refs": ["event:clock:1"],
                    },
                }
            ],
            "terminal": True,
            "terminal_reason": "role_planned",
        }
    )

    state = _dummy_state_with_completion(
        completed_event_ref="event:world-plan-response:abc123:end",
        logical_time=NOW,
    )
    source = pending_activity_continuation_source(
        ledger,
        actor_ref="agent:companion",
        projection=state,
    )
    assert source is not None
    assert source.event_ref == "event:world-plan-response:abc123:end"

    # Within the 900s cooldown (only 5m elapsed), it should still wait
    state_early = _dummy_state_with_completion(
        completed_event_ref="event:world-plan-response:abc123:end",
        logical_time=prior_time + timedelta(minutes=5),
    )
    assert (
        pending_activity_continuation_source(
            ledger,
            actor_ref="agent:companion",
            projection=state_early,
        )
        is None
    )


def test_environment_attention_exposes_open_world_and_anchored_horizons() -> None:
    horizons: set[str] = set()
    for hour in range(20):
        ctx = {
            "capability_manifest": {
                "owner_actor_ref": "agent:companion",
                "pinned_cursor": {
                    "world_revision": 100 + hour,
                    "deliberation_revision": 0,
                    "ledger_sequence": 100 + hour,
                },
                "anchor_refs": [f"event:clock:{hour}"],
                "location_capabilities": [
                    {"location_ref": "location:ecnu-dorm-room", "capability_ref": "cap:dorm"},
                    {"location_ref": "location:ecnu-canteen", "capability_ref": "cap:canteen"},
                ],
            },
            "timing_coordinates": {
                "pinned_logical_time": {"utc": f"2026-11-22T{hour:02d}:00:00Z"},
                "location_capability_coordinates": [
                    {
                        "location_ref": "location:ecnu-dorm-room",
                        "capability_ref": "cap:dorm",
                        "maximum_now_duration_minutes": 60,
                    },
                    {
                        "location_ref": "location:ecnu-canteen",
                        "capability_ref": "cap:canteen",
                        "maximum_now_duration_minutes": 60,
                    },
                ],
            },
        }
        focus = environment_attention(ctx)
        assert focus is not None
        horizons.add(focus["ambient_coordinates"]["spatial_horizon"])
    assert horizons == {"open_world_allowed", "anchored_setting"}


def test_appearance_state_ttl_and_legacy_zombie_expiry() -> None:
    assert DEFAULT_APPEARANCE_STATE_LIFETIME == timedelta(hours=8)
    stale_zombie = AppearanceStateProjection(
        appearance_state_id="appearance:agent:companion",
        subject_ref="agent:companion",
        entity_revision=6,
        source_event_ref="event:life:old",
        source_event_payload_hash="b" * 64,
        source_event_type="WorldOccurrenceSettled",
        valid_from=NOW - timedelta(days=7),
        valid_until=None,
        visibility="personal",
        visible_attributes=(
            VisibleAppearanceAttribute(aspect="outerwear", description="外套仍披在肩上，拉链拉到一半。"),
        ),
    )
    # Default replay mode preserves historical unbounded lookup
    assert appearance_state_at((stale_zombie,), subject_ref="agent:companion", at_logical_time=NOW) is not None
    # Live context mode expires 7-day-old zombie jacket
    assert (
        appearance_state_at(
            (stale_zombie,),
            subject_ref="agent:companion",
            at_logical_time=NOW,
            max_unbounded_age=timedelta(hours=12),
        )
        is None
    )
    # Fresh bounded state is valid during TTL and expires cleanly after valid_until
    fresh = AppearanceStateProjection(
        appearance_state_id="appearance:agent:companion",
        subject_ref="agent:companion",
        entity_revision=7,
        source_event_ref="event:life:new",
        source_event_payload_hash="c" * 64,
        source_event_type="WorldOccurrenceSettled",
        valid_from=NOW - timedelta(hours=1),
        valid_until=NOW + timedelta(hours=7),
        visibility="private",
        visible_attributes=(
            VisibleAppearanceAttribute(aspect="outfit", description="试穿刚拆封的浅杏色吊带裙"),
        ),
    )
    assert appearance_state_at((stale_zombie, fresh), subject_ref="agent:companion", at_logical_time=NOW) == fresh
    assert (
        appearance_state_at(
            (stale_zombie, fresh),
            subject_ref="agent:companion",
            at_logical_time=NOW + timedelta(hours=8),
            max_unbounded_age=timedelta(hours=12),
        )
        is None
    )


def test_world_author_tool_schema_unblocks_optional_appearance_attributes() -> None:
    tools = _static_author_tools(AUTHOR_TOOL_CONTRACT)
    raw = json.dumps(tools, ensure_ascii=False)
    assert "appearance_attributes" in raw
    assert "visible_physical_cues" in raw


def test_ambiguous_courtship_routes_to_suggestive_private_without_bureaucratic_declared_display() -> None:
    lane, ceiling = MediaOpportunityAuthorizer._p3_lane_for_stage(
        "ambiguous",
        adult_eligible=True,
        declared_intent=None,
        requested_charge="charged",
    )
    assert (lane, ceiling) == ("suggestive_private", "charged")

    # Ordinary subtle private photo stays alluring_life
    lane_subtle, ceiling_subtle = MediaOpportunityAuthorizer._p3_lane_for_stage(
        "ambiguous",
        adult_eligible=True,
        declared_intent=None,
        requested_charge="subtle",
    )
    assert (lane_subtle, ceiling_subtle) == ("alluring_life", "charged")

    # Disabled adult media stays alluring_life even in ambiguous
    lane_off, _ = MediaOpportunityAuthorizer._p3_lane_for_stage(
        "ambiguous",
        adult_eligible=False,
        declared_intent=None,
        requested_charge="charged",
    )
    assert lane_off == "alluring_life"


def test_intimate_consent_allows_ambiguous_reconsideration_while_user_switch_stays_fail_closed() -> None:
    rel_id = relationship_primary_id(subject_ref="user:geoff")
    ambiguous_state = RelationshipStateProjection(
        relationship_id=rel_id,
        subject_ref="user:geoff",
        entity_revision=5,
        stage="ambiguous",
        variables=RelationshipVariablesProjection(
            trust_bp=7200, closeness_bp=7300, respect_bp=7100, mutuality_bp=7200
        ),
        policy_version="relationship-policy.1",
        policy_digest=RELATIONSHIP_POLICY_DIGEST,
        commitment_refs=(),
    )
    active_cap = SimpleNamespace(
        grant_id=ADULT_MEDIA_CAPABILITY_ID,
        values=SimpleNamespace(
            state="active",
            capability_kind=ADULT_MEDIA_CAPABILITY_KIND,
            valid_from=NOW - timedelta(days=1),
            expires_at=NOW + timedelta(days=30),
        ),
        origin=SimpleNamespace(event_ref="event:cap:adult"),
    )
    active_consent = SimpleNamespace(
        consent_id=ADULT_MEDIA_CONSENT_ID,
        entity_revision=1,
        updated_at=NOW - timedelta(days=1),
        values=SimpleNamespace(
            grantor_ref="user:geoff",
            action_scope_refs=(ADULT_MEDIA_ACTION_SCOPE,),
            valid_from=NOW - timedelta(days=1),
            expires_at=NOW + timedelta(days=30),
            revocable=True,
            status="active",
        ),
        origin=SimpleNamespace(event_ref="event:consent:adult"),
    )
    proj = SimpleNamespace(
        relationship_states=(ambiguous_state,),
        relationship_commitments=(),
        capability_grants=(active_cap,),
        consent_grants=(active_consent,),
        consent_transitions=(),
        boundaries=(),
        committed_world_event_refs=(),
    )

    # Ambiguous courtship active sharing -> authorized without bureaucratic lover/DeclaredDisplay lock
    ok = evaluate_mutual_intimate_consent(
        enabled=True,
        projection=proj,
        character_ref="agent:companion",
        recipient_ref="user:geoff",
        intimacy_tier="suggestive_intimate",
        at_logical_time=NOW,
        character_actively_sharing=True,
        allow_character_reconsideration=True,
        allow_ambiguous_courtship=True,
    )
    assert ok.authorized is True

    ok_explicit = evaluate_mutual_intimate_consent(
        enabled=True,
        projection=proj,
        character_ref="agent:companion",
        recipient_ref="user:geoff",
        intimacy_tier="explicit_adult",
        at_logical_time=NOW,
        character_actively_sharing=True,
        allow_character_reconsideration=True,
        allow_ambiguous_courtship=True,
    )
    assert ok_explicit.authorized is True

    # User switch OFF -> ALWAYS fails closed immediately!
    user_off = evaluate_mutual_intimate_consent(
        enabled=False,
        projection=proj,
        character_ref="agent:companion",
        recipient_ref="user:geoff",
        intimacy_tier="suggestive_intimate",
        at_logical_time=NOW,
        character_actively_sharing=True,
        allow_character_reconsideration=True,
        allow_ambiguous_courtship=True,
    )
    assert user_off.authorized is False
    assert user_off.reason_code == "adult_media_disabled"


def test_organic_private_mirror_outfit_moment_declares_recipient_scoped_without_prior_declared_display(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent / "world_v2"))
    import test_life_visual_evidence_author as visual_mod

    ledger, settlement = visual_mod._open_life_world(visibility="private")
    ledger.relationship_states = (
        SimpleNamespace(subject_ref=visual_mod.RECIPIENT, stage="ambiguous"),
    )
    visual_mod._force_bucket(monkeypatch, 0)
    visual = LifeDevelopmentVisualEvidenceDraft(
        claim_refs=("local:claim:mirror-outfit",),
        activity_description="在房间镜子前试穿新拆的浅杏色吊带裙",
        location={
            "location_ref": "location:ecnu-dorm-room",
            "kind": "dorm_room",
            "city": "上海",
            "publicness": "private",
            "mirror_available": True,
        },
        environment={
            "light": "warm bedroom desk lamp light",
            "structure": "private room with full-length mirror",
        },
        appearance_attributes=(
            VisibleAppearanceAttribute(aspect="outfit", description="浅杏色细肩带连衣裙"),
        ),
    )
    author = visual_mod.LifeVisualEvidenceAuthor(
        ledger=ledger,
        catalog=visual_mod._catalog(tmp_path),
        content_store=visual_mod._ContentStore("在房间镜子前试了刚拆封的新裙子。"),
        character_ref=visual_mod.CHARACTER,
        recipient_ref=visual_mod.RECIPIENT,
        life_development_proposals=visual_mod._OpenLifeProposalReader(visual),
    )
    result = author.advance_once(
        wake_event_ref=settlement.event_id,
        trace_id="trace:mirror",
        correlation_id="corr:mirror",
    )
    assert result.status == "declared"
    assert result.lane == "private"
    decls = ledger.events_of_type("RecipientScopedImageEvidenceDeclared")
    assert len(decls) == 1
    ev = decls[0].payload()["image_evidence"]
    assert ev["activity"]["private_transition"] is True
    assert "mirror" in ev["character_media"]["capture_capabilities"]


def test_day_open_continuation_recovers_after_same_day_technical_exhaustion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A 402/503 outage exhausting 3 quick retries must NOT deadlock the rest of the day."""
    monkeypatch.setenv("WORLD_V2_ACTIVITY_MIN_INTERVAL_SECONDS", "900")
    monkeypatch.setattr(
        "companion_daemon.world_v2.schemas.validate_plan_authority_state",
        lambda *_a, **_kw: None,
    )

    class _FakeLedger:
        world_id = "world:test:day-open-recovery"

    ledger = _FakeLedger()
    store = day_open_store_for_ledger(ledger)
    completed_ref = "event:activity-lifecycle-effect:deadbeef"
    exhausted_at = datetime(2026, 11, 23, 2, 32, 31, tzinfo=UTC)  # 10:32 CST
    import hashlib

    sdi_payload = json.dumps(
        {
            "contract": "character-interior-activity-lifecycle-capability.9",
            "self_directed_intent": {
                "day_key": "2026-11-23",
                "timezone_name": "Asia/Shanghai",
            },
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    sdi_hash = "sha256:" + hashlib.sha256(sdi_payload.encode("utf-8")).hexdigest()

    def _put_journal(*, terminal_reason: str, day_key: str = "2026-11-23") -> None:
        raw_j = json.dumps(
            {
                "contract": "day-open-opportunity-journal.3",
                "actor_ref": "agent:companion",
                "day_key": day_key,
                "completion_source": {
                    "event_ref": completed_ref,
                    "world_revision": 1,
                    "payload_hash": "a" * 64,
                    "plan_id": "plan:morning-class",
                    "plan_revision": 2,
                },
                "attempts": [
                    {
                        "ordinal": 3,
                        "opportunity": {
                            "inner_turn_ref": "turn:3",
                            "opportunity_ref": "opp:3",
                            "world_id": ledger.world_id,
                            "actor_ref": "agent:companion",
                            "trigger_ref": "event:clock:3",
                            "cursor": {
                                "world_revision": 3,
                                "deliberation_revision": 3,
                                "ledger_sequence": 3,
                            },
                            "logical_time": exhausted_at.isoformat(),
                            "purpose": "activity_lifecycle_choice",
                            "source_refs": ["event:clock:3"],
                            "capability_manifest": {
                                "contract": "character-interior-capability-manifest.1",
                                "capability_ref": "capability:day-open:test",
                                "capability_kind": "activity_lifecycle_choice",
                                "payload_json": sdi_payload,
                                "payload_hash": sdi_hash,
                                "source_refs": ["event:clock:3"],
                            },
                        },
                        "failure_code": "role_faculty_unavailable",
                        "next_retry_at": None,
                    }
                ],
                "terminal": True,
                "terminal_reason": terminal_reason,
                "proposal_id": None,
            }
        )
        store._memory[("agent:companion", f"continuation:{completed_ref}")] = (
            DayOpenJournal.model_validate_json(raw_j).model_dump_json()
        )

    _put_journal(terminal_reason="technical_attempts_exhausted")

    # 1. Within 900s recovery cooldown (only 10m elapsed) -> still waits
    state_too_soon = _dummy_state_with_completion(
        completed_event_ref=completed_ref,
        logical_time=exhausted_at + timedelta(minutes=10),
    )
    assert (
        pending_activity_continuation_source(
            ledger, actor_ref="agent:companion", projection=state_too_soon
        )
        is None
    )

    # 2. After 900s cooldown on the same Asia/Shanghai day with no live agenda -> recovers!
    state_recovered = _dummy_state_with_completion(
        completed_event_ref=completed_ref,
        logical_time=exhausted_at + timedelta(minutes=20),
    )
    recovered_src = pending_activity_continuation_source(
        ledger, actor_ref="agent:companion", projection=state_recovered
    )
    assert recovered_src is not None
    assert recovered_src.event_ref == completed_ref

    # 3. Never resurrects next day (2026-11-24 CST = 2026-11-23T16:05Z)
    state_next_day = _dummy_state_with_completion(
        completed_event_ref=completed_ref,
        logical_time=datetime(2026, 11, 23, 16, 5, 0, tzinfo=UTC),
    )
    assert (
        pending_activity_continuation_source(
            ledger, actor_ref="agent:companion", projection=state_next_day
        )
        is None
    )

    # 4. Never reopens genuine character decisions (role_no_op / plan_accepted)
    for reason in ("plan_accepted", "role_no_op", "role_continued", "role_plan_response"):
        _put_journal(terminal_reason=reason)
        assert (
            pending_activity_continuation_source(
                ledger, actor_ref="agent:companion", projection=state_recovered
            )
            is None
        )

    # 5. Verify DayOpenLifeWorker.advance() actually CAS-replaces an exhausted continuation
    #    with a fresh ordinal=1 attempt pinned to the new clock wake!
    import asyncio
    from zoneinfo import ZoneInfo
    from companion_daemon.world_v2.day_open_life_worker import DayOpenLifeWorker

    _put_journal(terminal_reason="technical_attempts_exhausted")
    wake_time = exhausted_at + timedelta(minutes=20)
    wake_ref = "event:trigger:clock:tick:recovery-1"
    wake_hash = "d" * 64
    wake_rev = max(10, getattr(state_recovered, "world_revision", 10)) + 1
    state_wake = SimpleNamespace(
        logical_time=wake_time,
        world_revision=wake_rev,
        deliberation_revision=wake_rev,
        ledger_sequence=wake_rev,
        plans=state_recovered.plans,
        committed_world_event_refs=(
            *state_recovered.committed_world_event_refs,
            SimpleNamespace(
                event_id=wake_ref,
                event_type="ClockAdvanced",
                logical_time=wake_time,
                world_revision=wake_rev,
                payload_hash=wake_hash,
            ),
        ),
    )

    captured_opps = []

    class _FakeInterior:
        def completed_considerations_for_source(self, **_kw):
            return ()

        async def consider(self, opp):
            captured_opps.append(opp)
            return SimpleNamespace(status="unavailable", failure_code="simulated_outage")

    class _FakeDaily:
        def spent(self, *_a):
            return True

    class _FakeSpends:
        def spent(self, *_a):
            return True

    worker = DayOpenLifeWorker(
        ledger=ledger,
        interior=_FakeInterior(),
        actor_ref="agent:companion",
        daily=_FakeDaily(),
        spends=_FakeSpends(),
        timezone=ZoneInfo("Asia/Shanghai"),
    )
    catalog = SimpleNamespace(
        status="no_openings",
        catalog_version="activity-opening.10",
        catalog_hash="e" * 64,
    )
    res = asyncio.run(
        worker.advance(projection=state_wake, wake_event_ref=wake_ref, catalog=catalog)
    )
    assert res is not None
    assert res.status == "technical_failure"
    assert len(captured_opps) == 1
    new_sdi = captured_opps[0].capability_manifest.payload["self_directed_intent"]
    assert new_sdi["attempt_ordinal"] == 1
    assert new_sdi["first_clock_ref"] == wake_ref
    assert new_sdi["selected_clock_ref"] == wake_ref
    # Journal is now non-terminal with ordinal=1 retry scheduled (+30s)
    pending_row = worker.pending()
    assert pending_row is not None
    assert pending_row.terminal is False
    assert len(pending_row.attempts) == 1
    assert pending_row.attempts[0].ordinal == 1
    assert pending_row.attempts[0].next_retry_at == wake_time + timedelta(seconds=30)


def test_inbound_nl_first_silent_and_later_end_to_end_pipeline() -> None:
    """Verify Pass 1 -> Pass 2 -> slim4 expand -> ExpressionDraft -> DecisionProposal -> SocialActionWorker."""
    import asyncio
    from companion_daemon.world_v2.character_interior.inbound_tool_contract import (
        expand_atomic_slim_payload,
    )
    from companion_daemon.world_v2.character_interior.nl_first_wire import (
        extract_nl_first_slim_envelope,
        parse_nl_first_response,
    )
    from companion_daemon.world_v2.expression_draft import (
        ExpressionDraft,
        QQ_NAPCAT_EXPRESSION_CAPABILITIES,
        validate_expression_draft_capabilities,
    )
    from companion_daemon.world_v2.social_action_worker import SocialActionWorker

    packet = {
        "logical_time": "2026-11-23T05:00:00+00:00",
        "expression_hard_boundaries": {"world_claim_source_refs": {}},
        "appraisal_affect_hard_boundaries": {
            "active_affect_heads": [{"episode_id": "affect:ep:1"}]
        },
    }

    class _FakePass2:
        def __init__(self, payload: dict[str, object]) -> None:
            self._payload = payload

        async def complete_json(self, _messages, temperature=0.0) -> str:
            return json.dumps(self._payload, ensure_ascii=False)

    # 1. Pure silent (blank 【QQ发出】 AND bracketed sentinel like （暂不回复）)
    for raw_qq in ("", "（暂不回复）", "（不回）", "[留空]"):
        raw1 = f"【第一反应】\n挺冷的，不想接这个茬。\n\n【水下心思】\n先晾着，不想再解释了。\n\n【QQ发出】\n{raw_qq}"
        parsed = parse_nl_first_response(
            raw1, packet=packet, recall_available=False, media_request_available=False
        )
        assert parsed.messages == ()
        outer, usage = asyncio.run(
            extract_nl_first_slim_envelope(
                provider=_FakePass2({}),
                parsed=parsed,
                packet=packet,
                media_request_available=False,
            )
        )
        assert usage is None  # zero-cost fast path skips Pass 2!
        expanded = expand_atomic_slim_payload(
            json.loads(outer), recall_allowed=False, allow_nontext=True
        )
        draft = ExpressionDraft.model_validate_json(
            json.dumps(expanded["expression_draft"], ensure_ascii=False)
        )
        validate_expression_draft_capabilities(
            draft=draft,
            capabilities=QQ_NAPCAT_EXPRESSION_CAPABILITIES,
            provider_message_id=None,
        )
        assert draft.timing_choice == "silent"
        assert draft.beats == ()

    # 2. Delayed reply ("later": 180s with 2 text beats)
    raw1_later = (
        "【第一反应】\n老师在前排盯人，现在回就是自投罗网。\n\n"
        "【水下心思】\n等老师转身写板书或者下课再发。\n\n"
        "【QQ发出】\n刚上课没看手机\n晚上看几点，怎么啦？\n\n"
        "【顺带打算】\n上面两条先晾三分钟再发。"
    )
    parsed_later = parse_nl_first_response(
        raw1_later, packet=packet, recall_available=False, media_request_available=False
    )
    assert parsed_later.messages == ("刚上课没看手机", "晚上看几点，怎么啦？")
    outer_later, _ = asyncio.run(
        extract_nl_first_slim_envelope(
            provider=_FakePass2({"world_claims": [], "ungrounded_claims": [], "later": 180}),
            parsed=parsed_later,
            packet=packet,
            media_request_available=False,
        )
    )
    expanded_later = expand_atomic_slim_payload(
        json.loads(outer_later), recall_allowed=False, allow_nontext=True
    )
    draft_later = ExpressionDraft.model_validate_json(
        json.dumps(expanded_later["expression_draft"], ensure_ascii=False)
    )
    validate_expression_draft_capabilities(
        draft=draft_later,
        capabilities=QQ_NAPCAT_EXPRESSION_CAPABILITIES,
        provider_message_id=None,
    )
    assert draft_later.timing_choice == "later"
    assert draft_later.delay_seconds == 180
    assert draft_later.expires_after_seconds is not None and draft_later.expires_after_seconds > 180
    assert len(draft_later.beats) == 2

    # 3. Verify SocialActionWorker routes silent -> no_reply and later -> defer
    from companion_daemon.world_v2.proposal_envelope import DecisionProposal

    p_silent = DecisionProposal.model_construct(timing_choice="silent", action_intents=())
    p_later = DecisionProposal.model_construct(timing_choice="later", action_intents=())
    assert SocialActionWorker._proposal_choice(p_silent) == "no_reply"
    assert SocialActionWorker._proposal_choice(p_later) == "defer"


def test_world_outlook_voluntary_thread_closure_and_capacity_plus_npc_cadence() -> None:
    """World Author can voluntarily pause/close stale threads without a naming world_change,
    while silent prose rewrites of unaffected open threads remain rejected."""
    from datetime import date
    from pydantic import ValidationError
    from companion_daemon.world_v2.npc_ecology_occasion import (
        NPC_DECISION_OPPORTUNITY_MASS_BP,
        NPC_WEEKLY_ACTOR_DECISION_CAP,
    )
    from companion_daemon.world_v2.world_outlook import (
        OutlookChangeResponse,
        OutlookStage,
        OutlookThread,
        WorldOutlookDraft,
    )
    from companion_daemon.world_v2.world_outlook_runtime import WorldOutlookRuntime

    # 1. Named NPC ecology cadence raised from cramped 1/day (8/wk, 16%) to ~3/day (21/wk, 28%)
    assert NPC_WEEKLY_ACTOR_DECISION_CAP == 21
    assert NPC_DECISION_OPPORTUNITY_MASS_BP == 2_800

    # 2. WorldOutlookDraft accepts 8 threads and rejects 9
    now = datetime(2026, 11, 23, 5, 0, 0, tzinfo=UTC)
    horizon = now + timedelta(days=30)
    review = now + timedelta(days=3)

    def _mk_thread(tid: str, status: str = "open", situation: str = "现状") -> OutlookThread:
        return OutlookThread(
            thread_id=tid,
            situation=situation,
            open_question="悬念？",
            status=status,
            developments=("走向一", "走向二"),
        )

    stage = OutlookStage(
        stage_id="stage-1",
        starts_on=date(2026, 11, 23),
        ends_on=date(2027, 11, 23),
        situation="年度阶段",
        thread_refs=("t-1", "t-2"),
    )
    draft8 = WorldOutlookDraft(
        world_id="world:test",
        actor_ref="agent:companion",
        revise_reason="test 8 threads",
        review_at=review,
        horizon_end=horizon,
        threads=tuple(_mk_thread(f"t-{i}") for i in range(1, 9)),
        long_term=(stage,),
    )
    assert len(draft8.threads) == 8
    with pytest.raises(ValidationError):
        WorldOutlookDraft(
            world_id="world:test",
            actor_ref="agent:companion",
            revise_reason="too many threads",
            review_at=review,
            horizon_end=horizon,
            threads=tuple(_mk_thread(f"t-{i}") for i in range(1, 10)),
            long_term=(stage,),
        )

    # 3. _validate_story_revision permits voluntary open->closed & open->paused on unaffected threads
    t_affected_old = _mk_thread("t-1", "open", "旧现状1")
    t_stale_old = _mk_thread("t-2", "open", "拖了很久的老矛盾")
    t_keep_old = _mk_thread("t-3", "open", "保留线")
    pinned = {
        "response_tool_contract": "world-outlook-native.10",
        "draft_schema_contract": "world-outlook-author-schema.9",
        "world_changes": [{"source_ref": "event:change:1"}],
        "rolling_preparation": {"published": [], "known_publications": []},
        "history_offer": {"items": []},
        "current_outlook": {
            "threads": [
                t_affected_old.model_dump(mode="json"),
                t_stale_old.model_dump(mode="json"),
                t_keep_old.model_dump(mode="json"),
            ],
            "opportunities": [],
            "long_term": [stage.model_dump(mode="json")],
        },
    }
    rt = WorldOutlookRuntime.__new__(WorldOutlookRuntime)
    stage_after = OutlookStage(
        stage_id="stage-1",
        starts_on=date(2026, 11, 23),
        ends_on=date(2027, 11, 23),
        situation="年度阶段",
        thread_refs=("t-1", "t-3"),
    )
    for target_status in ("closed", "paused"):
        cand = WorldOutlookDraft(
            world_id="world:test",
            actor_ref="agent:companion",
            revise_reason="voluntary metabolism",
            review_at=review,
            horizon_end=horizon,
            threads=(
                _mk_thread("t-1", "open", "更新后的现状1"),
                _mk_thread("t-2", target_status, "阶段性收尾"),
                t_keep_old,
            ),
            long_term=(stage_after,),
            change_responses=(
                OutlookChangeResponse(
                    source_ref="event:change:1",
                    decision="revise",
                    thread_refs=("t-1",),
                    reason="t-1 updated",
                ),
            ),
        )
        rt._validate_story_revision(cand, pinned, kept_current=False)

    # Silent prose rewrite of unaffected OPEN thread must STILL raise
    cand_bad = WorldOutlookDraft(
        world_id="world:test",
        actor_ref="agent:companion",
        revise_reason="silent open rewrite",
        review_at=review,
        horizon_end=horizon,
        threads=(
            _mk_thread("t-1", "open", "更新后的现状1"),
            _mk_thread("t-2", "open", "偷偷改了开放线正文"),
            t_keep_old,
        ),
        long_term=(stage_after,),
        change_responses=(
            OutlookChangeResponse(
                source_ref="event:change:1",
                decision="revise",
                thread_refs=("t-1",),
                reason="t-1 updated",
            ),
        ),
    )
    with pytest.raises(ValueError, match="changed without a change response naming it"):
        rt._validate_story_revision(cand_bad, pinned, kept_current=False)
