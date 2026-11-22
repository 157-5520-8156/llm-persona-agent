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
