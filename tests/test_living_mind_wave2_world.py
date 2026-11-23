from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from companion_daemon.world_v2.biographical_lifecycle import (
    BiographicalLifecycleCatalog,
)
from companion_daemon.world_v2.biographical_timeline_authority import (
    BiographicalTimelineConfiguredPayload,
)
from companion_daemon.world_v2.day_open_life_intent_runtime import (
    extract_active_aspirations,
    format_day_open_advisory_context_note,
    format_day_open_aspirations_note,
    format_day_open_weather_note,
)
from companion_daemon.world_v2.day_open_life_worker import DayOpenLifeWorker
from companion_daemon.world_v2.event_identity import domain_idempotency_key
from companion_daemon.world_v2.life_author_seed import (
    ReviewedLifeSeedCatalog,
    ReviewedLifeSeedNpc,
)
from companion_daemon.world_v2.life_content_store import (
    InMemoryImmutableLifeContentStore,
    StoredLifeContent,
    life_content_payload_hash,
)
from companion_daemon.world_v2.life_development_capability import (
    ProjectionLifeCapabilityManifestCompiler,
    active_capability_npc_refs,
    compute_recent_7d_distribution,
    npc_recurrence_stats,
)
from companion_daemon.world_v2.life_development_draft import (
    LifeDevelopmentCapabilityManifest,
    LifeDevelopmentNpcCapability,
)
from companion_daemon.world_v2.life_development_runtime import LifeDevelopmentRuntime
from companion_daemon.world_v2.life_events import (
    NpcRegisteredPayload,
    NpcStatusChangedPayload,
)
from companion_daemon.world_v2.local_chronology import LocalChronology
from companion_daemon.world_v2.npc_actor_profile import compile_npc_actor_profile
from companion_daemon.world_v2.npc_ecology import NpcEcology, NpcEcologyStimulus
from companion_daemon.world_v2.npc_identity_view import npc_identity_views
from companion_daemon.world_v2.npc_relationship_view import npc_display_name
from companion_daemon.world_v2.occurrence_content_coordinator import (
    OccurrenceContentCoordinator,
)
from companion_daemon.world_v2.production_turn_application import (
    LifeEcologyComposition,
    WorldV2TurnApplicationConfig,
    _bootstrap,
)
from companion_daemon.world_v2.schemas import (
    AspirationProjection,
    EvidenceRef,
    NpcProjection,
    NpcSocialVariables,
    NpcSubjectiveState,
    ProjectionCursor,
    WorldEvent,
)
from companion_daemon.world_v2.shanghai_weather import (
    WEATHER_ENV_FLAG,
    clear_shanghai_weather_cache,
    get_shanghai_weather_summary,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger
from companion_daemon.world_v2.world_environment_attention import environment_attention
from companion_daemon.world_v2.world_outlook_runtime import (
    WorldOutlookRuntime,
    _SYSTEM as WORLD_OUTLOOK_SYSTEM,
)
from companion_daemon.world_v2.world_outlook_store import SQLiteWorldOutlookStore

REPO_ROOT = Path(__file__).resolve().parents[1]
SEED_PATH = REPO_ROOT / "configs" / "world_seed.yaml"
PROTAGONIST = "agent:companion"
WORLD_ID = "world:wave2-world-test"


def _ev_ref(event_id: str, rev: int = 1, h: str = "a" * 64) -> EvidenceRef:
    return EvidenceRef(
        ref_id=event_id,
        evidence_type="committed_world_event",
        claim_purpose="current_fact",
        source_world_revision=rev,
        immutable_hash=h,
    )


def _start_ledger(tmp_path: Path, *, at: datetime) -> SQLiteWorldLedger:
    tmp_path.mkdir(parents=True, exist_ok=True)
    start_at = at - timedelta(minutes=1)
    ledger = SQLiteWorldLedger(path=str(tmp_path / "world.sqlite"), world_id=WORLD_ID)
    started = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:world-started",
        world_id=WORLD_ID,
        event_type="WorldStarted",
        logical_time=start_at,
        created_at=start_at,
        actor="system:test",
        source="test",
        trace_id="trace:start",
        causation_id="cause:start",
        correlation_id="corr:start",
        idempotency_key="idem:world-started",
        payload={},
    )
    clock = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:clock:0",
        world_id=WORLD_ID,
        event_type="ClockAdvanced",
        logical_time=at,
        created_at=at,
        actor="system:clock",
        source="test:clock",
        trace_id="trace:clock:0",
        causation_id="event:world-started",
        correlation_id="corr:clock:0",
        idempotency_key="idem:clock:0",
        payload={
            "tick_id": "tick:0",
            "logical_time_from": start_at.isoformat(),
            "logical_time_to": at.isoformat(),
            "reason": "wave2_world_test",
        },
    )
    ledger.commit((started, clock), expected_world_revision=0, expected_deliberation_revision=0)
    return ledger


def _register_npc(
    ledger: SQLiteWorldLedger,
    store: InMemoryImmutableLifeContentStore,
    *,
    npc_id: str,
    stable_identity_ref: str,
    summary: str,
    location_ref: str | None,
    at: datetime,
    traits: tuple[str, ...] = (),
) -> None:
    store.put_if_absent(
        StoredLifeContent(
            content_ref=stable_identity_ref,
            content_kind="provisional_npc_introduction",
            content_payload_hash=life_content_payload_hash(summary),
            text=summary,
        )
    )
    proj = ledger.project()
    ws = proj.committed_world_event_refs[0]
    payload = NpcRegisteredPayload(
        change_id=f"change:reg:{npc_id}",
        transition_id=f"transition:reg:{npc_id}",
        expected_entity_revision=0,
        evidence_refs=(_ev_ref(ws.event_id, ws.world_revision, ws.payload_hash),),
        policy_refs=("policy:test.1",),
        npc=NpcProjection(
            npc_id=npc_id,
            entity_revision=1,
            stable_identity_ref=stable_identity_ref,
            known_trait_refs=traits,
            privacy_class="personal",
            current_location_ref=location_ref,
            status="active",
        ),
    )
    payload_dict = payload.model_dump(mode="json")
    ev = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=f"event:reg:{npc_id}",
        world_id=WORLD_ID,
        event_type="NpcRegistered",
        logical_time=at,
        created_at=at,
        actor="system:test",
        source="test",
        trace_id=f"trace:reg:{npc_id}",
        causation_id=ws.event_id,
        correlation_id=f"corr:reg:{npc_id}",
        idempotency_key=domain_idempotency_key(
            event_type="NpcRegistered", world_id=WORLD_ID, payload=payload_dict
        ) or f"idem:reg:{npc_id}",
        payload=payload_dict,
    )
    ledger.commit(
        (ev,),
        expected_world_revision=proj.world_revision,
        expected_deliberation_revision=proj.deliberation_revision,
    )


def _dummy_capsule(wake_event_id: str) -> SimpleNamespace:
    empty_slice = SimpleNamespace(availability="available", source_refs=())
    return SimpleNamespace(
        model_content_json=json.dumps({"slices": {}, "anchor": wake_event_id}),
        character_core=empty_slice,
        current_situation=SimpleNamespace(availability="available", source_refs=(wake_event_id,)),
        recent_dialogue=empty_slice,
        relationship_slice=empty_slice,
        appraisals=empty_slice,
        affect_episodes=empty_slice,
        open_threads=empty_slice,
        relevant_facts=empty_slice,
        recent_experiences=empty_slice,
        world_life=empty_slice,
        perception_results=empty_slice,
        private_impressions=empty_slice,
    )


def _make_settled_occurrence(
    *,
    occ_id: str,
    settled_at: datetime,
    location_ref: str | None,
    participant_refs: tuple[str, ...],
) -> SimpleNamespace:
    return SimpleNamespace(
        occurrence_id=occ_id,
        status="settled",
        settled_at=settled_at,
        settlement_event_ref=f"event:settled:{occ_id}",
        location_ref=location_ref,
        participant_refs=participant_refs,
        candidate_outcomes=(),
        result_id=None,
        visibility="personal",
    )


# ---------------------------------------------------------------------------
# 2A: Remote Family/Friends, Non-Conflict Everyday Peers, Bootstrap Safety
# ---------------------------------------------------------------------------


def test_world_seed_invariants_remote_family_contact_mode_and_new_peers() -> None:
    # 1. biographical_lifecycle hash MUST stay byte-identical to epoch2 production
    bio = BiographicalLifecycleCatalog.from_yaml(path=SEED_PATH, timezone_name="Asia/Shanghai")
    assert bio.document_hash == "31a10467a65d969abeee82d9a1317e7af5519d8016055dea790631eff5a65ef9"

    # 2. All 5 existing reviewed-person:* identity_summary MUST stay byte-identical
    catalog = ReviewedLifeSeedCatalog.from_yaml(
        path=SEED_PATH, chronology=LocalChronology("Asia/Shanghai")
    )
    by_npc_id = {item.npc_id: item for item in catalog.reviewed_npcs}
    assert by_npc_id["literature-fan"].identity_summary == "范予安，知知在文学社认识的朋友。"
    assert by_npc_id["roommate-lin"].identity_summary == "林晚，知知的室友。"
    assert (
        by_npc_id["mother-shen"].identity_summary
        == "沈岚，知知的妈妈。暑假人在嘉兴家里，白天多半在自家书店。"
    )
    assert (
        by_npc_id["father-shen"].identity_summary
        == "陈远，知知的爸爸。暑假人在嘉兴，白天守着家里的书店。"
    )
    assert (
        by_npc_id["hometown-xu"].identity_summary
        == "徐青禾，知知嘉兴的旧友。她回家过暑假时，人还在本地。"
    )

    # 3. Remote family & hometown friend stay eligible across ALL phases with contact_mode projection
    term_ctx = catalog.biographical_context_at(
        instant=datetime(2026, 11, 20, 12, 0, tzinfo=UTC), life_arcs=()
    )
    break_ctx = catalog.biographical_context_at(
        instant=datetime(2026, 7, 20, 12, 0, tzinfo=UTC), life_arcs=()
    )
    grad_ctx = catalog.biographical_context_at(
        instant=datetime(2028, 9, 15, 12, 0, tzinfo=UTC), life_arcs=()
    )
    assert "residence:campus_dorm" in term_ctx.context_tags
    assert "residence:family_home_jiaxing" in break_ctx.context_tags
    assert "residence:shanghai_home" in grad_ctx.context_tags

    for npc_id in ("mother-shen", "father-shen", "hometown-xu"):
        npc = by_npc_id[npc_id]
        assert npc.requires_all_context_tags == ()
        assert npc.in_person_context_tags == ("residence:family_home_jiaxing",)
        assert npc.eligible_in_context(term_ctx) is True
        assert npc.eligible_in_context(break_ctx) is True
        assert npc.eligible_in_context(grad_ctx) is True
        assert npc.contact_mode_in_context(term_ctx) == "remote_only"
        assert npc.contact_mode_in_context(break_ctx) == "in_person"
        assert npc.contact_mode_in_context(grad_ctx) == "remote_only"
        assert catalog.npc_contact_mode(npc_id=npc_id, context=term_ctx) == "remote_only"
        assert catalog.npc_contact_mode(npc_id=npc_id, context=break_ctx) == "in_person"

    # Physical locations stay in Jiaxing
    assert by_npc_id["mother-shen"].location_id == "jiaxing-family-home"
    assert by_npc_id["father-shen"].location_id == "jiaxing-bookstore"
    assert by_npc_id["hometown-xu"].location_id == "jiaxing-bookstore"

    # 4. Non-conflict everyday peers registered with display names
    assert "roommate-qiao" in by_npc_id
    assert "photography-zhou" in by_npc_id
    qiao = by_npc_id["roommate-qiao"]
    zhou = by_npc_id["photography-zhou"]
    assert qiao.stable_identity_ref == "reviewed-person:qiao-ning"
    assert zhou.stable_identity_ref == "reviewed-person:zhou-xu"
    assert qiao.contact_mode_in_context(term_ctx) == "in_person"
    assert qiao.contact_mode_in_context(break_ctx) == "remote_only"
    assert zhou.contact_mode_in_context(term_ctx) == "in_person"
    assert zhou.contact_mode_in_context(grad_ctx) == "in_person"

    assert npc_display_name(SimpleNamespace(npc_id="roommate-qiao", stable_identity_ref="reviewed-person:qiao-ning")) == "乔宁"
    assert npc_display_name(SimpleNamespace(npc_id="photography-zhou", stable_identity_ref="reviewed-person:zhou-xu")) == "周栩"

    # 5. Backward compatibility of ReviewedLifeSeedNpc without in_person_context_tags
    legacy_npc = ReviewedLifeSeedNpc(
        id="legacy-peer",
        npc_id="legacy-peer",
        stable_identity_ref="reviewed-person:legacy-peer",
        privacy="personal",
        local_windows=("09:00-18:00",),
        weekdays=(0, 1, 2, 3, 4),
    )
    assert legacy_npc.in_person_context_tags == ()
    assert "in_person_context_tags" not in legacy_npc.model_dump(mode="json")
    assert legacy_npc.contact_mode_in_context(term_ctx) == "in_person"


def test_bootstrap_reactivates_retired_reviewed_npcs_and_is_idempotent(tmp_path: Path) -> None:
    summer_at = datetime(2026, 8, 18, 15, 0, tzinfo=UTC)
    term_at = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    ledger = _start_ledger(tmp_path, at=summer_at)
    catalog = ReviewedLifeSeedCatalog.from_yaml(
        path=SEED_PATH, chronology=LocalChronology("Asia/Shanghai")
    )
    bio_timeline = BiographicalTimelineConfiguredPayload.from_yaml(
        path=SEED_PATH, timezone_name="Asia/Shanghai"
    )
    config = WorldV2TurnApplicationConfig(
        world_id=WORLD_ID,
        companion_actor_ref=PROTAGONIST,
        reply_target="user:primary",
        action_pump_owner="test:action-pump",
    )

    # Simulate epoch2 history: register mother-shen, father-shen, hometown-xu, then retire them at term start
    store = InMemoryImmutableLifeContentStore()
    for npc_id, stable_ref, loc_ref, traits in (
        ("mother-shen", "reviewed-person:mother-shen", "location:jiaxing-family-home", ("trait:parent",)),
        ("father-shen", "reviewed-person:father-shen", "location:jiaxing-family-bookstore", ("trait:parent",)),
        ("hometown-xu", "reviewed-person:hometown-xu", "location:jiaxing-family-bookstore", ("trait:hometown_friend",)),
    ):
        _register_npc(
            ledger,
            store,
            npc_id=npc_id,
            stable_identity_ref=stable_ref,
            summary="placeholder",
            location_ref=loc_ref,
            at=summer_at,
            traits=traits,
        )

    # Advance clock to autumn term and retire the three Jiaxing NPCs (exact epoch2 state!)
    proj = ledger.project()
    clock_term = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:clock:term",
        world_id=WORLD_ID,
        event_type="ClockAdvanced",
        logical_time=term_at,
        created_at=term_at,
        actor="system:clock",
        source="test:clock",
        trace_id="trace:clock:term",
        causation_id="event:clock:0",
        correlation_id="corr:clock:term",
        idempotency_key="idem:clock:term",
        payload={
            "tick_id": "tick:term",
            "logical_time_from": summer_at.isoformat(),
            "logical_time_to": term_at.isoformat(),
            "reason": "wave2_world_test",
        },
    )
    ledger.commit(
        (clock_term,),
        expected_world_revision=proj.world_revision,
        expected_deliberation_revision=proj.deliberation_revision,
    )
    proj = ledger.project()
    ws = proj.committed_world_event_refs[0]
    retire_events = []
    for npc in proj.npcs:
        after = npc.model_copy(update={"entity_revision": npc.entity_revision + 1, "status": "retired"})
        payload = NpcStatusChangedPayload(
            change_id=f"change:retire:{npc.npc_id}",
            transition_id=f"transition:retire:{npc.npc_id}:2",
            expected_entity_revision=npc.entity_revision,
            evidence_refs=(_ev_ref(ws.event_id, ws.world_revision, ws.payload_hash),),
            policy_refs=("policy:biographical-lifecycle.1",),
            npc_before=npc,
            npc_after=after,
        )
        retire_dict = payload.model_dump(mode="json")
        retire_events.append(
            WorldEvent.from_payload(
                schema_version="world-v2.1",
                event_id=f"event:retire:{npc.npc_id}",
                world_id=WORLD_ID,
                event_type="NpcStatusChanged",
                logical_time=term_at,
                created_at=term_at,
                actor="worker:world-v2:biographical-lifecycle",
                source="test",
                trace_id="trace:retire",
                causation_id="event:clock:term",
                correlation_id="corr:retire",
                idempotency_key=domain_idempotency_key(
                    event_type="NpcStatusChanged", world_id=WORLD_ID, payload=retire_dict
                ) or f"idem:retire:{npc.npc_id}",
                payload=retire_dict,
            )
        )
    ledger.commit(
        tuple(retire_events),
        expected_world_revision=proj.world_revision,
        expected_deliberation_revision=proj.deliberation_revision,
    )
    assert all(n.status == "retired" for n in ledger.project().npcs)

    # First _bootstrap(): MUST reactivate all 3 retired NPCs and register missing reviewed NPCs cleanly
    _bootstrap(
        ledger=ledger,
        config=config,
        now=term_at,
        life_seed_catalog=catalog,
        biographical_timeline=bio_timeline,
    )
    after_first = ledger.project()
    npcs_by_id = {n.npc_id: n for n in after_first.npcs}
    for npc_id in ("mother-shen", "father-shen", "hometown-xu"):
        assert npcs_by_id[npc_id].status == "active"
        assert npcs_by_id[npc_id].entity_revision == 3
    assert npcs_by_id["mother-shen"].current_location_ref == "location:jiaxing-family-home"
    assert npcs_by_id["father-shen"].current_location_ref == "location:jiaxing-family-bookstore"
    assert npcs_by_id["roommate-qiao"].status == "active"
    assert npcs_by_id["photography-zhou"].status == "active"

    # Second _bootstrap(): MUST be 100% idempotent (no new commits, identical semantic_hash)
    rev_before = after_first.world_revision
    hash_before = after_first.semantic_hash
    _bootstrap(
        ledger=ledger,
        config=config,
        now=term_at,
        life_seed_catalog=catalog,
        biographical_timeline=bio_timeline,
    )
    after_second = ledger.project()
    assert after_second.world_revision == rev_before
    assert after_second.semantic_hash == hash_before


def test_contact_mode_projected_into_manifest_and_npc_actor_profile(tmp_path: Path) -> None:
    term_at = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    break_at = datetime(2026, 7, 20, 10, 0, tzinfo=UTC)
    catalog = ReviewedLifeSeedCatalog.from_yaml(
        path=SEED_PATH, chronology=LocalChronology("Asia/Shanghai")
    )

    for instant, expected_family_mode in (
        (term_at, "remote_only"),
        (break_at, "in_person"),
    ):
        sub_dir = tmp_path / expected_family_mode
        sub_dir.mkdir()
        ledger = _start_ledger(sub_dir, at=instant)
        store = InMemoryImmutableLifeContentStore()
        _register_npc(
            ledger,
            store,
            npc_id="mother-shen",
            stable_identity_ref="reviewed-person:mother-shen",
            summary="沈岚，知知的妈妈。暑假人在嘉兴家里，白天多半在自家书店。",
            location_ref="location:jiaxing-family-home",
            at=instant,
            traits=("trait:parent",),
        )
        _register_npc(
            ledger,
            store,
            npc_id="photography-zhou",
            stable_identity_ref="reviewed-person:zhou-xu",
            summary="周栩，知知在摄影社认识的朋友。",
            location_ref="location:shanghai-downtown-street",
            at=instant,
            traits=("trait:photography_society",),
        )
        proj = ledger.project()
        wake_event = ledger.lookup_event_commit("event:clock:0")[0]
        compiler = ProjectionLifeCapabilityManifestCompiler(
            owner_actor_ref=PROTAGONIST,
            catalog=catalog,
            content_store=store,
        )
        manifest = compiler.compile(
            projection=proj,
            wake=wake_event,
            capsule=_dummy_capsule(wake_event.event_id),
        )
        caps_by_ref = {c.npc_ref: c for c in manifest.npc_capabilities}
        assert caps_by_ref["npc:mother-shen"].contact_mode == expected_family_mode
        assert caps_by_ref["npc:mother-shen"].current_location_ref == "location:jiaxing-family-home"
        assert caps_by_ref["npc:photography-zhou"].contact_mode == "in_person"

        # Verify NpcEcology._actor_request surfaces contact_mode into npc_actor_profile
        eco = NpcEcology(
            ledger=ledger,
            content_store=store,
            occurrence_content=OccurrenceContentCoordinator(ledger=ledger, store=store),
            actor_model=SimpleNamespace(model="dummy"),
            world_author=SimpleNamespace(model="dummy"),
            protagonist_actor_ref=PROTAGONIST,
            catalog=catalog,
        )
        cursor = ProjectionCursor(
            world_revision=proj.world_revision,
            deliberation_revision=proj.deliberation_revision,
            ledger_sequence=proj.ledger_sequence,
        )
        stim = NpcEcologyStimulus(
            cursor=cursor,
            wake_event_ref=wake_event.event_id,
            source_event_refs=(wake_event.event_id,),
            epoch_ref="ambient:test",
            focus_npc_ref=None,
            focus_plan_ref=None,
            outreach_npc_ref="npc:mother-shen",
        )
        snap = eco.snapshot(cursor, focus_npc_ref="npc:mother-shen")
        prompt, payload = eco._actor_request(stimulus=stim, snapshot=snap)
        profile = payload["npc_actor_profile"]
        assert profile["contact_mode"] == expected_family_mode
        assert profile["who_i_am"]["contact_mode"] == expected_family_mode
        assert profile["now"]["current_location_ref"] == "location:jiaxing-family-home"
        if expected_family_mode == "remote_only":
            assert "remote_only" in prompt
        else:
            assert "remote_only" not in prompt

    # Direct compile_npc_actor_profile check
    identity = SimpleNamespace(
        npc_ref="npc:mother-shen",
        descriptor="沈岚",
        lifecycle_state="active",
        npc_relationship_to_protagonist=None,
        shared_history_with_protagonist=None,
        shared_experience_summaries=(),
        inner_state=None,
        goal_summaries=(),
        active_plan_refs=(),
        current_location_ref="location:jiaxing-family-home",
        private_source_refs=(),
    )
    prof_remote = compile_npc_actor_profile(
        identity=identity, logical_time=term_at, contact_mode="remote_only"
    )
    assert prof_remote["contact_mode"] == "remote_only"
    assert prof_remote["who_i_am"]["contact_mode"] == "remote_only"


# ---------------------------------------------------------------------------
# 2A: Natural Promotion of Recurring open-life-npc:* & Ambient Exclusion
# ---------------------------------------------------------------------------


def test_open_life_npc_promotion_exempt_from_8_slot_cap_and_ephemeral_excluded_from_ambient(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)

    # Build 12 open-life-npc:* entries:
    # - 1 recurring peer (3 settled occurrences) at index 0 (oldest — would be evicted without promotion!)
    # - 1 stateful peer (2 settled occs + NpcSubjectiveState) at index 1
    # - 1 relationship peer (1 settled occ + RelationshipStateProjection) at index 2
    # - 9 1-shot ephemeral passersby at indices 3..11
    stateful_subj = SimpleNamespace(
        subject_ref=PROTAGONIST,
        inner_state_content_ref="content:state:1",
        inner_state_payload_hash="b" * 64,
        source_event_refs=("event:clock:0",),
        evolved_at=now - timedelta(hours=2),
    )
    npcs = [
        SimpleNamespace(npc_id="literature-fan", status="active", subjective_state=None, promotion_edge=None, source_event_ref=None),
        SimpleNamespace(npc_id="open-life-npc:zhou-yuwei", status="active", subjective_state=None, promotion_edge=None, source_event_ref=None),
        SimpleNamespace(npc_id="open-life-npc:stateful-peer", status="active", subjective_state=stateful_subj, promotion_edge=None, source_event_ref=None),
        SimpleNamespace(npc_id="open-life-npc:rel-peer", status="active", subjective_state=None, promotion_edge=None, source_event_ref=None),
        *(
            SimpleNamespace(npc_id=f"open-life-npc:passerby-{i}", status="active", subjective_state=None, promotion_edge=None, source_event_ref=None)
            for i in range(9)
        ),
    ]
    occurrences = [
        _make_settled_occurrence(
            occ_id=f"occ:yuwei:{k}",
            settled_at=now - timedelta(days=3 - k),
            location_ref="location:shanghai-cafe-bookshop",
            participant_refs=(PROTAGONIST, "npc:open-life-npc:zhou-yuwei"),
        )
        for k in range(3)
    ] + [
        _make_settled_occurrence(
            occ_id="occ:stateful:0",
            settled_at=now - timedelta(days=2),
            location_ref="location:ecnu-library",
            participant_refs=(PROTAGONIST, "npc:open-life-npc:stateful-peer"),
        ),
        _make_settled_occurrence(
            occ_id="occ:stateful:1",
            settled_at=now - timedelta(days=1),
            location_ref="location:ecnu-library",
            participant_refs=(PROTAGONIST, "npc:open-life-npc:stateful-peer"),
        ),
        _make_settled_occurrence(
            occ_id="occ:rel:0",
            settled_at=now - timedelta(days=2),
            location_ref="location:shanghai-city-park",
            participant_refs=(PROTAGONIST, "npc:open-life-npc:rel-peer"),
        ),
        *(
            _make_settled_occurrence(
                occ_id=f"occ:passerby:{i}",
                settled_at=now - timedelta(hours=10 - i),
                location_ref="location:shanghai-subway-transit",
                participant_refs=(PROTAGONIST, f"npc:open-life-npc:passerby-{i}"),
            )
            for i in range(9)
        ),
    ]
    rel_state = SimpleNamespace(subject_ref="npc:open-life-npc:rel-peer")
    projection = SimpleNamespace(
        logical_time=now,
        npcs=tuple(npcs),
        plans=(),
        world_occurrences=tuple(occurrences),
        experiences=(),
        relationship_states=(rel_state,),
        relationship_adjustments=(),
    )

    stats = npc_recurrence_stats(projection)
    assert stats["npc:open-life-npc:zhou-yuwei"] == (3, True)
    assert stats["npc:open-life-npc:stateful-peer"] == (2, True)
    assert stats["npc:open-life-npc:rel-peer"] == (1, True)
    assert stats["npc:open-life-npc:passerby-0"] == (1, False)

    active_refs = active_capability_npc_refs(projection, owner_actor_ref=PROTAGONIST)
    # Canonical + all 3 promoted recurring open-life peers MUST survive despite 9 newer passersby
    assert "npc:literature-fan" in active_refs
    assert "npc:open-life-npc:zhou-yuwei" in active_refs
    assert "npc:open-life-npc:stateful-peer" in active_refs
    assert "npc:open-life-npc:rel-peer" in active_refs
    # Only 8 of the 9 ephemeral passersby fit in the 8-slot ephemeral budget (oldest passerby-0 evicted)
    kept_passersby = [ref for ref in active_refs if ref.startswith("npc:open-life-npc:passerby-")]
    assert len(kept_passersby) == 8
    assert "npc:open-life-npc:passerby-0" not in active_refs

    # Ambient actor selection in NpcEcology excludes 1-shot ephemeral passersby
    ledger = _start_ledger(tmp_path / "ambient", at=now)
    store = InMemoryImmutableLifeContentStore()
    eco = NpcEcology(
        ledger=ledger,
        content_store=store,
        occurrence_content=OccurrenceContentCoordinator(ledger=ledger, store=store),
        actor_model=SimpleNamespace(model="dummy"),
        world_author=SimpleNamespace(model="dummy"),
        protagonist_actor_ref=PROTAGONIST,
    )
    # Override _available_actor_refs to use our synthetic projection with canonical + recurring + 9 passersby
    all_refs = frozenset(f"npc:{n.npc_id}" for n in npcs)
    eco._available_actor_refs = lambda _p: all_refs  # type: ignore[method-assign]
    drawn = set()
    for i in range(60):
        stim = NpcEcologyStimulus(
            cursor=ProjectionCursor(world_revision=2, deliberation_revision=0, ledger_sequence=2),
            wake_event_ref="event:clock:0",
            source_event_refs=("event:clock:0",),
            epoch_ref=f"ambient:draw-{i}",
        )
        chosen = eco._selected_npc_ref_from_projection(stimulus=stim, projection=projection)
        drawn.add(chosen)
    assert drawn <= {
        "npc:literature-fan",
        "npc:open-life-npc:zhou-yuwei",
        "npc:open-life-npc:stateful-peer",
        "npc:open-life-npc:rel-peer",
    }
    assert not any(ref.startswith("npc:open-life-npc:passerby-") for ref in drawn)

    # World with ONLY 1-shot ephemeral passerby: _ambient_eligible_actor_refs returns empty
    ephemeral_only_proj = SimpleNamespace(
        logical_time=now,
        npcs=(SimpleNamespace(npc_id="open-life-npc:passerby-only", status="active", subjective_state=None, promotion_edge=None, source_event_ref=None),),
        world_occurrences=(
            _make_settled_occurrence(
                occ_id="occ:only",
                settled_at=now - timedelta(hours=1),
                location_ref=None,
                participant_refs=(PROTAGONIST, "npc:open-life-npc:passerby-only"),
            ),
        ),
        relationship_states=(),
        relationship_adjustments=(),
    )
    assert eco._ambient_eligible_actor_refs(ephemeral_only_proj, ("npc:open-life-npc:passerby-only",)) == ()

    # LifeDevelopmentNpcCapability backward compatibility with old serialized payloads
    old_payload = {
        "npc_ref": "npc:literature-fan",
        "lifecycle_state": "active",
        "identity_content_ref": "reviewed-person:fan-yuan",
        "identity_summary": "范予安",
        "identity_payload_hash": "c" * 64,
        "authority_refs": ["event:world-started"],
    }
    cap_old = LifeDevelopmentNpcCapability.model_validate_json(json.dumps(old_payload))
    assert cap_old.contact_mode is None
    assert cap_old.recurrence_count is None
    assert cap_old.tier is None
    dumped = cap_old.model_dump(mode="json")
    assert "contact_mode" not in dumped
    assert "recurrence_count" not in dumped
    assert "tier" not in dumped


# ---------------------------------------------------------------------------
# 2B: 5 Shanghai Public Spaces, 65% open_world_allowed, Shanghai Weather
# ---------------------------------------------------------------------------


def test_five_phase_agnostic_shanghai_locations_and_65_percent_open_world() -> None:
    catalog = ReviewedLifeSeedCatalog.from_yaml(
        path=SEED_PATH, chronology=LocalChronology("Asia/Shanghai")
    )
    locs_by_id = {loc.id: loc for loc in catalog.reviewed_locations}
    expected = {
        "shanghai-city-park": "location:shanghai-city-park",
        "shanghai-cafe-bookshop": "location:shanghai-cafe-bookshop",
        "shanghai-museum-gallery": "location:shanghai-museum-gallery",
        "shanghai-downtown-street": "location:shanghai-downtown-street",
        "shanghai-subway-transit": "location:shanghai-subway-transit",
    }
    term_ctx = catalog.biographical_context_at(
        instant=datetime(2026, 11, 20, 12, 0, tzinfo=UTC), life_arcs=()
    )
    break_ctx = catalog.biographical_context_at(
        instant=datetime(2026, 7, 20, 12, 0, tzinfo=UTC), life_arcs=()
    )
    grad_ctx = catalog.biographical_context_at(
        instant=datetime(2028, 9, 15, 12, 0, tzinfo=UTC), life_arcs=()
    )
    for loc_id, loc_ref in expected.items():
        loc = locs_by_id[loc_id]
        assert loc.location_ref == loc_ref
        assert loc.privacy == "shareable"
        assert loc.requires_all_context_tags == ()
        assert loc.eligible_in_context(term_ctx) is True
        assert loc.eligible_in_context(break_ctx) is True
        assert loc.eligible_in_context(grad_ctx) is True

    # Verify open_world_allowed probability is raised from 45% to 65%
    open_world_hits = 0
    total = 500
    for i in range(total):
        ctx = {
            "occasion_mode": "ordinary",
            "capability_manifest": {
                "pinned_cursor": {"world_revision": i + 1, "deliberation_revision": 0, "ledger_sequence": i + 1},
                "owner_actor_ref": PROTAGONIST,
                "anchor_refs": [f"event:clock:{i}"],
                "location_capabilities": [
                    {"location_ref": "location:shanghai-city-park", "capability_ref": "cap:park"}
                ],
            },
            "timing_coordinates": {
                "pinned_logical_time": {"utc": f"2026-11-20T{i % 24:02d}:00:00Z"},
                "location_capability_coordinates": [
                    {
                        "location_ref": "location:shanghai-city-park",
                        "capability_ref": "cap:park",
                        "maximum_now_duration_minutes": 60,
                    }
                ],
            },
        }
        att = environment_attention(ctx)
        assert att is not None
        if att["ambient_coordinates"]["spatial_horizon"] == "open_world_allowed":
            open_world_hits += 1
    ratio = open_world_hits / total
    assert 0.58 <= ratio <= 0.72, f"Expected ~0.65 open_world_allowed ratio, got {ratio:.3f}"


def test_shanghai_weather_ttl_cache_kill_switch_fail_open_and_injection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clear_shanghai_weather_cache()
    monkeypatch.setenv(WEATHER_ENV_FLAG, "1")

    calls = {"count": 0}
    fake_now = {"t": 1000.0}

    def fake_fetcher() -> dict[str, object]:
        calls["count"] += 1
        return {
            "current": {
                "temperature_2m": 11.2,
                "weather_code": 61,
                "wind_speed_10m": 10.5,
            },
            "daily": {
                "temperature_2m_min": [8.8],
                "temperature_2m_max": [14.3],
            },
        }

    # First call fetches & formats concise Chinese weather string
    first = get_shanghai_weather_summary(
        fetcher=fake_fetcher, clock=lambda: fake_now["t"]
    )
    assert first == "上海当前约11°C，小雨，微风（今日9~14°C）"
    assert calls["count"] == 1

    # Second call within 30m TTL hits cache without calling fetcher
    fake_now["t"] += 600.0
    second = get_shanghai_weather_summary(
        fetcher=fake_fetcher, clock=lambda: fake_now["t"]
    )
    assert second == first
    assert calls["count"] == 1

    # After 30m TTL expires, refetches
    fake_now["t"] += 1300.0
    third = get_shanghai_weather_summary(
        fetcher=fake_fetcher, clock=lambda: fake_now["t"]
    )
    assert third == first
    assert calls["count"] == 2

    # Injected into environment_attention ambient_coordinates when cached/enabled
    ctx = {
        "occasion_mode": "ordinary",
        "capability_manifest": {
            "pinned_cursor": {"world_revision": 1, "deliberation_revision": 0, "ledger_sequence": 1},
            "owner_actor_ref": PROTAGONIST,
            "anchor_refs": ["event:clock:0"],
            "location_capabilities": [
                {"location_ref": "location:shanghai-city-park", "capability_ref": "cap:park"}
            ],
        },
        "timing_coordinates": {
            "pinned_logical_time": {"utc": "2026-11-20T04:00:00Z"},
            "location_capability_coordinates": [
                {
                    "location_ref": "location:shanghai-city-park",
                    "capability_ref": "cap:park",
                    "maximum_now_duration_minutes": 60,
                }
            ],
        },
    }
    monkeypatch.setattr(
        "companion_daemon.world_v2.world_environment_attention.get_shanghai_weather_summary",
        lambda: first,
    )
    att = environment_attention(ctx)
    assert att is not None
    assert att["ambient_coordinates"]["shanghai_weather"] == first

    # Fail-open on network exception (NEVER raises)
    clear_shanghai_weather_cache()

    def broken_fetcher() -> object:
        raise TimeoutError("simulated offline network")

    assert (
        get_shanghai_weather_summary(
            fetcher=broken_fetcher, clock=lambda: fake_now["t"]
        )
        is None
    )

    # Env kill-switch WORLD_V2_WEATHER_FETCH_ENABLED=0 skips fetch entirely
    clear_shanghai_weather_cache()
    monkeypatch.setenv(WEATHER_ENV_FLAG, "0")
    calls_before = calls["count"]
    assert (
        get_shanghai_weather_summary(
            fetcher=fake_fetcher, clock=lambda: fake_now["t"]
        )
        is None
    )
    assert calls["count"] == calls_before
    clear_shanghai_weather_cache()


# ---------------------------------------------------------------------------
# 2B: Zero-Example 7-Day Abstract Saturation Stats & _SYSTEM Pruning
# ---------------------------------------------------------------------------


def test_recent_7d_distribution_pure_structural_stats_and_zero_topic_examples() -> None:
    now = datetime(2026, 11, 20, 12, 0, tzinfo=UTC)
    occurrences = (
        # Campus + fixed NPC
        _make_settled_occurrence(
            occ_id="occ:1",
            settled_at=now - timedelta(days=1),
            location_ref="location:ecnu-library",
            participant_refs=(PROTAGONIST, "npc:literature-fan"),
        ),
        # Off-campus + recurring peer
        _make_settled_occurrence(
            occ_id="occ:2",
            settled_at=now - timedelta(days=2),
            location_ref="location:shanghai-cafe-bookshop",
            participant_refs=(PROTAGONIST, "npc:open-life-npc:zhou-yuwei"),
        ),
        # Remote + family_remote (location_ref=None, mother-shen remote_only)
        _make_settled_occurrence(
            occ_id="occ:3",
            settled_at=now - timedelta(days=3),
            location_ref=None,
            participant_refs=(PROTAGONIST, "npc:mother-shen"),
        ),
        # Unlocated + solo
        _make_settled_occurrence(
            occ_id="occ:4",
            settled_at=now - timedelta(days=4),
            location_ref=None,
            participant_refs=(PROTAGONIST,),
        ),
        # Older than 7 days -> MUST be excluded
        _make_settled_occurrence(
            occ_id="occ:old",
            settled_at=now - timedelta(days=9),
            location_ref="location:ecnu-canteen",
            participant_refs=(PROTAGONIST,),
        ),
    )

    affect_episodes = (
        SimpleNamespace(
            opened_at=now - timedelta(days=1),
            updated_at=now - timedelta(days=1),
            components=(
                SimpleNamespace(dimension="anxiety", appraisal_refs=(SimpleNamespace(appraisal_id="app:1"),)),
                SimpleNamespace(dimension="warmth", appraisal_refs=(SimpleNamespace(appraisal_id="app:2"),)),
                SimpleNamespace(dimension="joy", appraisal_refs=()),
            ),
        ),
        SimpleNamespace(
            opened_at=now - timedelta(days=10),
            updated_at=now - timedelta(days=10),
            components=(SimpleNamespace(dimension="anger", appraisal_refs=()),),
        ),
    )
    appraisals = (
        SimpleNamespace(appraisal_id="app:1", accepted_at=now - timedelta(days=1)),
        SimpleNamespace(appraisal_id="app:2", accepted_at=now - timedelta(days=1)),
        SimpleNamespace(appraisal_id="app:neutral", accepted_at=now - timedelta(days=2)),
    )
    projection = SimpleNamespace(
        logical_time=now,
        npcs=(
            SimpleNamespace(npc_id="mother-shen", known_trait_refs=("trait:parent",), promotion_edge=None),
            SimpleNamespace(npc_id="literature-fan", known_trait_refs=("trait:literature-club",), promotion_edge=None),
            SimpleNamespace(npc_id="open-life-npc:zhou-yuwei", known_trait_refs=(), promotion_edge=None),
        ),
        world_occurrences=occurrences,
        affect_episodes=affect_episodes,
        appraisals=appraisals,
    )
    manifest = SimpleNamespace(
        biographical_context_tags=("academic:enrolled", "residence:campus_dorm"),
        npc_capabilities=(
            SimpleNamespace(npc_ref="npc:mother-shen", contact_mode="remote_only"),
            SimpleNamespace(npc_ref="npc:literature-fan", contact_mode="in_person"),
            SimpleNamespace(npc_ref="npc:open-life-npc:zhou-yuwei", contact_mode="in_person"),
        ),
    )
    outlook_view = {
        "threads": [
            {
                "thread_id": "thread:stale",
                "status": "open",
                "history_anchors": [{"occurred_at": (now - timedelta(days=6)).isoformat()}],
            },
            {
                "thread_id": "thread:fresh",
                "status": "open",
                "history_anchors": [{"occurred_at": (now - timedelta(days=1)).isoformat()}],
            },
            {
                "thread_id": "thread:done",
                "status": "closed",
                "history_anchors": [],
            },
        ],
        "opportunities": [
            {
                "opportunity_id": "opp:1",
                "thread_refs": ["thread:fresh"],
                "state": "considered",
                "opens_at": (now - timedelta(days=3)).isoformat(),
                "closes_at": (now - timedelta(days=3)).isoformat(),
            },
            {
                "opportunity_id": "opp:2",
                "thread_refs": ["thread:stale"],
                "state": "expired",
                "opens_at": (now - timedelta(days=2)).isoformat(),
                "closes_at": (now - timedelta(days=2)).isoformat(),
            },
            {
                "opportunity_id": "opp:3",
                "thread_refs": ["thread:stale"],
                "state": "considered",
                "opens_at": (now - timedelta(days=1)).isoformat(),
                "closes_at": (now - timedelta(days=1)).isoformat(),
            },
        ],
    }

    dist = compute_recent_7d_distribution(
        projection=projection,
        actor_ref=PROTAGONIST,
        manifest=manifest,
        outlook_view=outlook_view,
        logical_time=now,
    )
    assert dist["contract"] == "recent-7d-distribution.1"
    assert dist["settled_occurrences_7d"] == 4
    assert dist["location_scope_ratios"]["counts"] == {
        "campus": 1,
        "off_campus": 1,
        "remote": 1,
        "unlocated": 1,
    }
    assert dist["location_scope_ratios"]["ratios"] == {
        "campus": 0.25,
        "off_campus": 0.25,
        "remote": 0.25,
        "unlocated": 0.25,
    }
    assert dist["social_shape_ratios"]["counts"] == {
        "solo": 1,
        "fixed_npc": 1,
        "recurring_peer": 1,
        "family_remote": 1,
    }
    assert dist["affect_valence_7d"]["counts"] == {
        "negative": 1,
        "positive": 2,
        "neutral": 1,
    }
    assert dist["affect_valence_7d"]["affect_episode_count"] == 1
    assert dist["affect_valence_7d"]["appraisal_count"] == 3

    staleness = dist["thread_staleness"]
    assert [t["thread_id"] for t in staleness] == ["thread:stale", "thread:fresh"]
    assert staleness[0]["age_days"] == 6.0
    assert staleness[0]["consecutive_hits"] == 2
    assert staleness[0]["realized_or_expired_hits"] == 2
    assert staleness[1]["consecutive_hits"] == 0

    # Verify concrete stress/topic examples pruned from world_outlook_runtime._SYSTEM
    for banned_example in (
        "家中长辈病后复查与医药开销牵挂",
        "勤工助学",
        "全苦瓜局",
        "宿舍—食堂—教室四点一线",
        "网购/快递小插曲",
    ):
        assert banned_example not in WORLD_OUTLOOK_SYSTEM
    assert "recent_7d_distribution" in WORLD_OUTLOOK_SYSTEM
    assert "contact_mode" in WORLD_OUTLOOK_SYSTEM


# ---------------------------------------------------------------------------
# 2B: AspirationProjection Bug Fix in WorldOutlook & DayOpen Context
# ---------------------------------------------------------------------------


def test_aspiration_projection_surfaced_in_world_outlook_and_day_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    active_asp = AspirationProjection(
        aspiration_id="asp:film-roll",
        entity_revision=1,
        owner_actor_ref=PROTAGONIST,
        seed_id="seed:film",
        origin_kind="character_authored",
        text="想把这卷黑白胶片慢慢拍完并自己冲扫出来。",
        privacy_class="personal",
        status="active",
        planted_at=now - timedelta(days=2),
        planted_event_ref="event:asp:1",
        source_event_ref="event:clock:0",
        reinforcement_count=2,
        last_reinforced_at=now - timedelta(days=1),
    )
    withheld_asp = AspirationProjection(
        aspiration_id="asp:secret",
        entity_revision=1,
        owner_actor_ref=PROTAGONIST,
        seed_id="seed:secret",
        origin_kind="character_authored",
        text="不应该对外暴露的私密心愿。",
        privacy_class="withhold",
        status="active",
        planted_at=now - timedelta(days=1),
        planted_event_ref="event:asp:2",
        source_event_ref="event:clock:0",
    )
    faded_asp = AspirationProjection(
        aspiration_id="asp:old",
        entity_revision=2,
        owner_actor_ref=PROTAGONIST,
        seed_id="seed:old",
        origin_kind="reviewed_seed",
        text="已经淡掉的旧念头。",
        privacy_class="shareable",
        status="faded",
        planted_at=now - timedelta(days=20),
        planted_event_ref="event:asp:3",
        source_event_ref="event:clock:0",
        faded_at=now - timedelta(days=5),
    )
    other_actor_asp = AspirationProjection(
        aspiration_id="asp:other",
        entity_revision=1,
        owner_actor_ref="npc:literature-fan",
        seed_id="seed:other",
        origin_kind="reviewed_seed",
        text="别人的心愿。",
        privacy_class="shareable",
        status="active",
        planted_at=now - timedelta(days=1),
        planted_event_ref="event:asp:4",
        source_event_ref="event:clock:0",
    )

    # 1. Pure extraction filters correctly using real AspirationProjection fields
    proj_mock = SimpleNamespace(
        aspirations=(active_asp, withheld_asp, faded_asp, other_actor_asp)
    )
    extracted = extract_active_aspirations(projection=proj_mock, actor_ref=PROTAGONIST)
    assert len(extracted) == 1
    assert extracted[0]["aspiration_id"] == "asp:film-roll"
    assert extracted[0]["text"] == "想把这卷黑白胶片慢慢拍完并自己冲扫出来。"
    assert extracted[0]["reinforcement_count"] == 2
    assert extracted[0]["privacy_class"] == "personal"

    # 2. Day-open notes & DayOpenLifeWorker._opportunity enforce max_length=1024
    asp_note = format_day_open_aspirations_note(projection=proj_mock, actor_ref=PROTAGONIST)
    assert "想把这卷黑白胶片慢慢拍完" in asp_note
    assert "不应该对外暴露" not in asp_note

    weather_text = "上海当前约13°C，多云，微风（今日10~16°C）"
    weather_note = format_day_open_weather_note(weather_summary=weather_text)
    assert weather_text in weather_note

    combined = format_day_open_advisory_context_note(
        projection=proj_mock,
        actor_ref=PROTAGONIST,
        weather_summary=weather_text,
        max_chars=300,
    )
    assert weather_text in combined
    assert "想把这卷黑白胶片慢慢拍完" in combined
    assert len(combined) <= 300

    # Wire check through DayOpenLifeWorker._opportunity
    ledger = _start_ledger(tmp_path / "dayopen", at=now)
    proj = ledger.project().model_copy(update={"aspirations": (active_asp, withheld_asp)})
    monkeypatch.setattr(
        "companion_daemon.world_v2.day_open_life_intent_runtime.get_shanghai_weather_summary",
        lambda: weather_text,
    )
    worker = DayOpenLifeWorker(
        ledger=ledger,
        interior=SimpleNamespace(),
        actor_ref=PROTAGONIST,
        daily=SimpleNamespace(),
        spends=SimpleNamespace(),
        timezone="Asia/Shanghai",
    )
    opp = worker._opportunity(
        projection=proj,
        wake_event_ref="event:clock:0",
        catalog=SimpleNamespace(
            status="no_openings",
            catalog_version="activity-openings.1",
            catalog_hash="d" * 64,
        ),
    )
    assert opp.context_note is not None
    assert len(opp.context_note) <= 1024
    assert weather_text in opp.context_note
    assert "想把这卷黑白胶片慢慢拍完" in opp.context_note
    assert "不应该对外暴露" not in opp.context_note

    # 3. WorldOutlookRuntime._prepare_author_request surfaces active_aspirations,
    #    recent_7d_distribution, ambient_weather, and npc contact_mode/tier
    outlook_ledger = _start_ledger(tmp_path / "outlook", at=now)
    store = InMemoryImmutableLifeContentStore()
    catalog = ReviewedLifeSeedCatalog.from_yaml(
        path=SEED_PATH, chronology=LocalChronology("Asia/Shanghai")
    )
    _register_npc(
        outlook_ledger,
        store,
        npc_id="mother-shen",
        stable_identity_ref="reviewed-person:mother-shen",
        summary="沈岚，知知的妈妈。暑假人在嘉兴家里，白天多半在自家书店。",
        location_ref="location:jiaxing-family-home",
        at=now,
        traits=("trait:parent",),
    )
    outlook_proj = outlook_ledger.project().model_copy(
        update={"aspirations": (active_asp, withheld_asp, faded_asp)}
    )
    wake_event = outlook_ledger.lookup_event_commit("event:clock:0")[0]
    manifest = ProjectionLifeCapabilityManifestCompiler(
        owner_actor_ref=PROTAGONIST,
        catalog=catalog,
        content_store=store,
    ).compile(
        projection=outlook_proj,
        wake=wake_event,
        capsule=_dummy_capsule(wake_event.event_id),
    )
    monkeypatch.setattr(
        "companion_daemon.world_v2.world_outlook_runtime.get_shanghai_weather_summary",
        lambda: weather_text,
    )
    outlook_rt = WorldOutlookRuntime(
        ledger=outlook_ledger,
        store=SQLiteWorldOutlookStore(
            path=str(tmp_path / "outlook.sqlite"),
            world_id=WORLD_ID,
            actor_ref=PROTAGONIST,
        ),
        actor_ref=PROTAGONIST,
        author=SimpleNamespace(model="dummy"),
        content_store=store,
    )
    view = outlook_rt.view(projection=outlook_proj, npc_refs=("npc:mother-shen",))
    messages, _tools, _history = outlook_rt._prepare_author_request(
        projection=outlook_proj,
        context={"slices": {}},
        manifest=manifest,
        view=view,
        prior_head=None,
        npc_refs=("npc:mother-shen",),
        input_key="test-key",
        history_trigger_ref="event:clock:0",
        native_result=False,
    )
    from companion_daemon.world_v2.world_outlook_request import decode_outlook_request

    decoded = decode_outlook_request(messages[1]["content"])
    assert len(decoded["active_aspirations"]) == 1
    assert decoded["active_aspirations"][0]["aspiration_id"] == "asp:film-roll"
    assert decoded["active_aspirations"][0]["text"] == "想把这卷黑白胶片慢慢拍完并自己冲扫出来。"
    assert decoded["ambient_weather"]["summary"] == weather_text
    assert decoded["recent_7d_distribution"]["contract"] == "recent-7d-distribution.1"
    assert decoded["npc_capabilities"][0]["npc_ref"] == "npc:mother-shen"
    assert decoded["npc_capabilities"][0]["contact_mode"] == "remote_only"
    assert decoded["npc_capabilities"][0]["tier"] == "recurring"
    outlook_rt.close()

    # 4. LifeDevelopmentRuntime._world_author_messages injects recent_7d_distribution
    life_rt = LifeDevelopmentRuntime(
        ledger=outlook_ledger,
        content_store=store,
        world_author=SimpleNamespace(model="dummy"),
        character_interior=SimpleNamespace(),
        capsule_compiler=SimpleNamespace(),
        capability_manifest_compiler=SimpleNamespace(),
        owner_actor_ref=PROTAGONIST,
    )
    author_msgs = life_rt._world_author_messages(
        context={"slices": {}},
        logical_time=now,
        manifest=manifest,
        hard_boundary_contract={"contract": "test"},
    )
    author_packet = json.loads(author_msgs[1]["content"])
    assert author_packet["recent_7d_distribution"]["contract"] == "recent-7d-distribution.1"
    assert "location_scope_ratios" in author_packet["recent_7d_distribution"]
    assert "social_shape_ratios" in author_packet["recent_7d_distribution"]
    assert "affect_valence_7d" in author_packet["recent_7d_distribution"]
    assert "thread_staleness" in author_packet["recent_7d_distribution"]


def test_day_open_advisory_note_preserves_counterpart_leads_and_respects_1024_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    long_prior = "昨天的计划是" + ("去图书馆把那几章笔记整理完再顺路逛书店，" * 22)
    assert len(long_prior) > 400
    aspirations = tuple(
        AspirationProjection(
            aspiration_id=f"asp:multi:{i}",
            entity_revision=1,
            owner_actor_ref=PROTAGONIST,
            seed_id=f"seed:{i}",
            origin_kind="character_authored",
            text=f"持续想做的小事第{i}件：把这本长篇小说慢慢读完并整理摘抄。",
            privacy_class="personal",
            status="active",
            planted_at=now - timedelta(days=i + 1),
            planted_event_ref=f"event:asp:multi:{i}",
            source_event_ref="event:clock:0",
        )
        for i in range(4)
    )
    understandings = (
        SimpleNamespace(
            facet="shared_wishlist",
            summary="对方聊过周末可以去苏州河边走一圈顺便逛独立书店。",
            status="active",
            privacy_class="shareable",
            version_ref="mu:1",
            selected_at=now - timedelta(hours=3),
        ),
        SimpleNamespace(
            facet="open_curiosity",
            summary="对方顺口提过最近上映的一部冷门纪录片拍得很克制。",
            status="active",
            privacy_class="shareable",
            version_ref="mu:2",
            selected_at=now - timedelta(hours=2),
        ),
    )
    proj_mock = SimpleNamespace(aspirations=aspirations, facts=(), message_observations=())
    note = format_day_open_advisory_context_note(
        projection=proj_mock,
        understandings=understandings,
        actor_ref=PROTAGONIST,
        weather_summary="上海当前约12°C，晴，微风（今日8~16°C）",
        max_chars=360,
    )
    assert len(note) <= 360
    # Existing counterpart lead preserved intact without mid-line truncation
    assert "苏州河边走一圈顺便逛独立书店" in note
    assert "上海当前约12°C，晴，微风" in note

    # Also verify DayOpenLifeWorker._opportunity with long prior intention never exceeds 1024
    ledger = _start_ledger(tmp_path / "dayopen_cap", at=now)
    proj = ledger.project().model_copy(update={"aspirations": aspirations})
    monkeypatch.setattr(
        "companion_daemon.world_v2.day_open_life_intent_runtime.get_shanghai_weather_summary",
        lambda: "上海当前约12°C，晴，微风（今日8~16°C）",
    )
    worker = DayOpenLifeWorker(
        ledger=ledger,
        interior=SimpleNamespace(),
        actor_ref=PROTAGONIST,
        daily=SimpleNamespace(),
        spends=SimpleNamespace(),
        timezone="Asia/Shanghai",
        plan_material_reader=SimpleNamespace(
            read_for_plan=lambda *, plan_id: SimpleNamespace(character_intention=long_prior[:460])
        ),
    )
    opp = worker._opportunity(
        projection=proj,
        wake_event_ref="event:clock:0",
        catalog=SimpleNamespace(
            status="no_openings",
            catalog_version="activity-openings.1",
            catalog_hash="e" * 64,
        ),
    )
    assert opp.context_note is not None
    assert len(opp.context_note) <= 1024
    assert "上海当前约12°C，晴，微风" in opp.context_note


def test_npc_ecology_ambient_wake_no_ops_for_ephemeral_only_world(tmp_path: Path) -> None:
    now = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)
    ledger = _start_ledger(tmp_path / "eph_only", at=now)
    store = InMemoryImmutableLifeContentStore()
    _register_npc(
        ledger,
        store,
        npc_id="open-life-npc:one-shot-passerby",
        stable_identity_ref="content:npc:one-shot",
        summary="在地铁口借过一次充电宝的陌生路人。",
        location_ref=None,
        at=now,
    )

    class _FailIfCalledModel:
        model = "should-not-be-called"

        async def complete(self, messages, *, temperature: float = 0.2) -> str:
            raise AssertionError("ambient draw must not invoke model for 1-shot ephemeral passerby")

        async def complete_json(self, messages, *, temperature: float = 0.2) -> str:
            raise AssertionError("ambient draw must not invoke model for 1-shot ephemeral passerby")

    eco = NpcEcology(
        ledger=ledger,
        content_store=store,
        occurrence_content=OccurrenceContentCoordinator(ledger=ledger, store=store),
        actor_model=_FailIfCalledModel(),
        world_author=_FailIfCalledModel(),
        protagonist_actor_ref=PROTAGONIST,
        decision_opportunity_mass_bp=10_000,
    )
    result = asyncio.run(
        eco.advance_once(
            wake_event_ref="event:clock:0",
            trace_id="trace:test",
            correlation_id="corr:test",
        )
    )
    assert result.status == "no_op"
    assert result.reason_code == "npc_ecology.no_eligible_ambient_actor"

    # Also verify manifest compiler marks this 1-shot open-life-npc as tier="ephemeral", recurrence_count=0
    catalog = ReviewedLifeSeedCatalog.from_yaml(
        path=SEED_PATH, chronology=LocalChronology("Asia/Shanghai")
    )
    proj = ledger.project()
    wake_event = ledger.lookup_event_commit("event:clock:0")[0]
    manifest = ProjectionLifeCapabilityManifestCompiler(
        owner_actor_ref=PROTAGONIST,
        catalog=catalog,
        content_store=store,
    ).compile(
        projection=proj,
        wake=wake_event,
        capsule=_dummy_capsule(wake_event.event_id),
    )
    # Note: npc_identity_views requires promotion_edge for dynamic NPCs with source_event_ref;
    # here our registered NPC has source_event_ref=None so identity_views resolves it cleanly.
    cap = next(c for c in manifest.npc_capabilities if c.npc_ref == "npc:open-life-npc:one-shot-passerby")
    assert cap.tier == "ephemeral"
    assert cap.recurrence_count == 0
    assert cap.contact_mode == "in_person"


# ---------------------------------------------------------------------------
# Wave 2.1: Surgical Polish Tests (Defects #1 & #2)
# ---------------------------------------------------------------------------


def test_one_shot_stateful_open_life_npc_stays_ephemeral(tmp_path: Path) -> None:
    now = datetime(2026, 11, 23, 10, 0, tzinfo=UTC)
    subj = NpcSubjectiveState(
        subject_ref=PROTAGONIST,
        inner_state_content_ref="content:state:bg-worker",
        inner_state_payload_hash="b" * 64,
        source_event_refs=("event:clock:0",),
        evolved_at=now - timedelta(days=1),
    )

    # 0-shot and 1-shot background workers with subjective_state != None and no active relationship
    # MUST stay tier="ephemeral" and excluded from ambient actor selection.
    # Meanwhile: (state_change & occ_count >= 2), (occ_count >= 3), or active_relationship -> tier="recurring".
    projection = SimpleNamespace(
        logical_time=now,
        npcs=(
            SimpleNamespace(npc_id="open-life-npc:cleaner-0shot", status="active", subjective_state=subj, promotion_edge=None, source_event_ref=None),
            SimpleNamespace(npc_id="open-life-npc:sweeper-1shot", status="active", subjective_state=subj, promotion_edge=None, source_event_ref=None),
            SimpleNamespace(npc_id="open-life-npc:peer-stateful-2shot", status="active", subjective_state=subj, promotion_edge=None, source_event_ref=None),
            SimpleNamespace(npc_id="open-life-npc:peer-3shot", status="active", subjective_state=None, promotion_edge=None, source_event_ref=None),
            SimpleNamespace(npc_id="open-life-npc:peer-rel-1shot", status="active", subjective_state=None, promotion_edge=None, source_event_ref=None),
        ),
        world_occurrences=(
            _make_settled_occurrence(
                occ_id="occ:sweeper:0",
                settled_at=now - timedelta(days=3),
                location_ref="location:ecnu-campus-courtyard",
                participant_refs=(PROTAGONIST, "npc:open-life-npc:sweeper-1shot"),
            ),
            _make_settled_occurrence(
                occ_id="occ:stateful2:0",
                settled_at=now - timedelta(days=3),
                location_ref="location:shanghai-cafe-bookshop",
                participant_refs=(PROTAGONIST, "npc:open-life-npc:peer-stateful-2shot"),
            ),
            _make_settled_occurrence(
                occ_id="occ:stateful2:1",
                settled_at=now - timedelta(days=1),
                location_ref="location:shanghai-cafe-bookshop",
                participant_refs=(PROTAGONIST, "npc:open-life-npc:peer-stateful-2shot"),
            ),
            *(
                _make_settled_occurrence(
                    occ_id=f"occ:peer3:{i}",
                    settled_at=now - timedelta(days=4 - i),
                    location_ref="location:ecnu-library",
                    participant_refs=(PROTAGONIST, "npc:open-life-npc:peer-3shot"),
                )
                for i in range(3)
            ),
            _make_settled_occurrence(
                occ_id="occ:rel1:0",
                settled_at=now - timedelta(days=2),
                location_ref="location:shanghai-city-park",
                participant_refs=(PROTAGONIST, "npc:open-life-npc:peer-rel-1shot"),
            ),
        ),
        plans=(),
        experiences=(),
        relationship_states=(SimpleNamespace(subject_ref="npc:open-life-npc:peer-rel-1shot"),),
        relationship_adjustments=(),
    )

    stats = npc_recurrence_stats(projection)
    assert stats["npc:open-life-npc:cleaner-0shot"] == (0, False)
    assert stats["npc:open-life-npc:sweeper-1shot"] == (1, False)
    assert stats["npc:open-life-npc:peer-stateful-2shot"] == (2, True)
    assert stats["npc:open-life-npc:peer-3shot"] == (3, True)
    assert stats["npc:open-life-npc:peer-rel-1shot"] == (1, True)

    # Verify NpcEcology._ambient_eligible_actor_refs excludes both 0-shot and 1-shot stateful workers
    ledger = _start_ledger(tmp_path / "stateful_eph", at=now)
    store = InMemoryImmutableLifeContentStore()
    eco = NpcEcology(
        ledger=ledger,
        content_store=store,
        occurrence_content=OccurrenceContentCoordinator(ledger=ledger, store=store),
        actor_model=SimpleNamespace(model="dummy"),
        world_author=SimpleNamespace(model="dummy"),
        protagonist_actor_ref=PROTAGONIST,
    )
    all_refs = tuple(f"npc:{n.npc_id}" for n in projection.npcs)
    eligible = set(eco._ambient_eligible_actor_refs(projection, all_refs))
    assert "npc:open-life-npc:cleaner-0shot" not in eligible
    assert "npc:open-life-npc:sweeper-1shot" not in eligible
    assert eligible == {
        "npc:open-life-npc:peer-stateful-2shot",
        "npc:open-life-npc:peer-3shot",
        "npc:open-life-npc:peer-rel-1shot",
    }

    # Verify manifest compiler tags 1-shot stateful worker as tier="ephemeral"
    _register_npc(
        ledger,
        store,
        npc_id="open-life-npc:dorm-cleaner",
        stable_identity_ref="content:npc:dorm-cleaner",
        summary="宿舍楼保洁阿姨。",
        location_ref="location:ecnu-dorm",
        at=now,
    )
    proj = ledger.project()
    patched_npcs = tuple(
        n.model_copy(update={"subjective_state": subj}) if n.npc_id == "open-life-npc:dorm-cleaner" else n
        for n in proj.npcs
    )
    patched_proj = proj.model_copy(update={"npcs": patched_npcs})
    catalog = ReviewedLifeSeedCatalog.from_yaml(
        path=SEED_PATH, chronology=LocalChronology("Asia/Shanghai")
    )
    wake_event = ledger.lookup_event_commit("event:clock:0")[0]
    manifest = ProjectionLifeCapabilityManifestCompiler(
        owner_actor_ref=PROTAGONIST,
        catalog=catalog,
        content_store=store,
    ).compile(
        projection=patched_proj,
        wake=wake_event,
        capsule=_dummy_capsule(wake_event.event_id),
    )
    cleaner_cap = next(c for c in manifest.npc_capabilities if c.npc_ref == "npc:open-life-npc:dorm-cleaner")
    assert cleaner_cap.tier == "ephemeral"
    assert cleaner_cap.recurrence_count == 0


def test_recent_7d_distribution_resolves_ref_only_world_outlook_staleness_and_runtime_story_history(
    tmp_path: Path,
) -> None:
    now = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)

    # Deliberately choose occurrence IDs whose alphabetical order is the REVERSE of
    # chronological settled_at order:
    # - "occurrence:world-outlook:zzz-older" settled 4 days ago (thread:older-alphabetically-last)
    # - "occurrence:world-outlook:mmm-mid"   settled 2 days ago (thread:recent-streak)
    # - "occurrence:world-outlook:aaa-latest" settled 1 day ago  (thread:recent-streak)
    # Alphabetical sorting would place zzz-older LAST (wrong!); chronological lookup MUST place
    # aaa-latest and mmm-mid LAST so thread:recent-streak gets consecutive_hits=2!
    occ_anchor_old = _make_settled_occurrence(
        occ_id="occurrence:life-development:anchor-8d",
        settled_at=now - timedelta(days=8),
        location_ref="location:ecnu-library",
        participant_refs=(PROTAGONIST,),
    )
    occ_zzz_older = _make_settled_occurrence(
        occ_id="occurrence:world-outlook:zzz-older",
        settled_at=now - timedelta(days=4),
        location_ref="location:ecnu-canteen",
        participant_refs=(PROTAGONIST,),
    )
    occ_mmm_mid = _make_settled_occurrence(
        occ_id="occurrence:world-outlook:mmm-mid",
        settled_at=now - timedelta(days=2),
        location_ref="location:shanghai-cafe-bookshop",
        participant_refs=(PROTAGONIST,),
    )
    occ_aaa_latest = _make_settled_occurrence(
        occ_id="occurrence:world-outlook:aaa-latest",
        settled_at=now - timedelta(days=1),
        location_ref="location:shanghai-city-park",
        participant_refs=(PROTAGONIST,),
    )
    # Event-only authority_ref fallback (occurrence not in world_occurrences, timestamp in committed_world_event_refs)
    ev_authority_only = SimpleNamespace(
        event_id="event:life-aftermath:settlement:event-only-5d",
        event_type="WorldOccurrenceSettled",
        world_revision=42,
        payload_hash="f" * 64,
        logical_time=now - timedelta(days=5),
    )

    projection = SimpleNamespace(
        logical_time=now,
        npcs=(),
        world_occurrences=(occ_anchor_old, occ_zzz_older, occ_mmm_mid, occ_aaa_latest),
        committed_world_event_refs=(ev_authority_only,),
        plans=(),
        prehistory_records=(),
        affect_episodes=(),
        appraisals=(),
    )

    # Real epoch2 WorldOutlook schema: ZERO inline timestamps on history_anchors or realized_sources!
    outlook_view = {
        "contract": "world-outlook-view.1",
        "revision": "a" * 64,
        "threads": [
            {
                "thread_id": "thread:recent-streak",
                "situation": "近期连续推进中的一条线",
                "open_question": "接下来怎么走",
                "history_anchors": [
                    {
                        "source_kind": "occurrence",
                        "source_ref": "occurrence:life-development:anchor-8d",
                        "authority_ref": "event:settled:occurrence:life-development:anchor-8d",
                        "authority_hash": "1" * 64,
                        "authority_revision": 100,
                    }
                ],
            },
            {
                "thread_id": "thread:older-alphabetically-last",
                "situation": "较早推进过一次的线",
                "open_question": "后续待定",
                "history_anchors": [
                    {
                        "source_kind": "occurrence",
                        "source_ref": "occurrence:missing-from-projection",
                        "authority_ref": "event:life-aftermath:settlement:event-only-5d",
                        "authority_hash": "2" * 64,
                        "authority_revision": 42,
                    }
                ],
            },
        ],
        "opportunities": [],
    }
    story_history = (
        {
            "thread": {"thread_id": "thread:older-alphabetically-last"},
            "realized_sources": [
                {"source_ref": "occurrence:world-outlook:zzz-older", "status": "settled"},
            ],
        },
        {
            "thread": {"thread_id": "thread:recent-streak"},
            "realized_sources": [
                {"source_ref": "occurrence:world-outlook:aaa-latest", "status": "settled"},
                {"source_ref": "occurrence:world-outlook:mmm-mid", "status": "settled"},
            ],
        },
    )

    dist = compute_recent_7d_distribution(
        projection=projection,
        actor_ref=PROTAGONIST,
        outlook_view=outlook_view,
        story_history=story_history,
        logical_time=now,
    )
    staleness = dist["thread_staleness"]
    assert len(staleness) == 2
    assert [row["thread_id"] for row in staleness] == [
        "thread:recent-streak",
        "thread:older-alphabetically-last",
    ]
    by_tid = {row["thread_id"]: row for row in staleness}
    # Both threads MUST have non-null, accurate age_days resolved from projection refs!
    assert by_tid["thread:recent-streak"]["age_days"] == 8.0
    assert by_tid["thread:recent-streak"]["consecutive_hits"] == 2
    assert by_tid["thread:recent-streak"]["realized_or_expired_hits"] == 2
    assert by_tid["thread:older-alphabetically-last"]["age_days"] == 5.0
    assert by_tid["thread:older-alphabetically-last"]["consecutive_hits"] == 0
    assert by_tid["thread:older-alphabetically-last"]["realized_or_expired_hits"] == 1

    # Also verify LifeDevelopmentRuntime._world_author_messages passes story_history into
    # compute_recent_7d_distribution so thread_staleness is populated on the runtime path too!
    ledger = _start_ledger(tmp_path / "life_rt_staleness", at=now)
    store = InMemoryImmutableLifeContentStore()
    catalog = ReviewedLifeSeedCatalog.from_yaml(
        path=SEED_PATH, chronology=LocalChronology("Asia/Shanghai")
    )
    wake_event = ledger.lookup_event_commit("event:clock:0")[0]
    proj = ledger.project()
    manifest = ProjectionLifeCapabilityManifestCompiler(
        owner_actor_ref=PROTAGONIST,
        catalog=catalog,
        content_store=store,
    ).compile(
        projection=proj,
        wake=wake_event,
        capsule=_dummy_capsule(wake_event.event_id),
    )
    # Point outlook_view anchor to the real clock event committed in ledger so projection resolves it
    clock_ref = wake_event.event_id
    runtime_outlook_view = {
        "contract": "world-outlook-view.1",
        "revision": "b" * 64,
        "threads": [
            {
                "thread_id": "thread:rt-active",
                "situation": "运行期活跃线",
                "open_question": "下一步",
                "history_anchors": [
                    {
                        "source_kind": "occurrence",
                        "source_ref": "occurrence:missing-anchor",
                        "authority_ref": clock_ref,
                        "authority_hash": "3" * 64,
                        "authority_revision": 2,
                    }
                ],
            }
        ],
        "opportunities": [],
    }
    runtime_story_history = (
        {
            "thread": {"thread_id": "thread:rt-active"},
            "realized_sources": [
                {"source_ref": clock_ref, "status": "settled"},
            ],
        },
    )
    story_calls: list[dict[str, object]] = []

    class _FakeOutlook:
        event_details = None

        def view(self, *, projection=None):
            return runtime_outlook_view

        def story_history(self, *, projection=None, planning: bool = False):
            story_calls.append({"planning": planning})
            return runtime_story_history

        def advisory(self, *, projection=None):
            return {"contract": "world-outlook-advisory.1", "revision": "b" * 64, "threads": []}

    life_rt = LifeDevelopmentRuntime(
        ledger=ledger,
        content_store=store,
        world_author=SimpleNamespace(model="dummy"),
        character_interior=SimpleNamespace(),
        capsule_compiler=SimpleNamespace(),
        capability_manifest_compiler=SimpleNamespace(),
        owner_actor_ref=PROTAGONIST,
        world_outlook=_FakeOutlook(),
    )
    author_msgs = life_rt._world_author_messages(
        context={"slices": {}},
        logical_time=now + timedelta(days=3),
        manifest=manifest,
        hard_boundary_contract={"contract": "test"},
    )
    assert story_calls == [{"planning": True}]
    author_packet = json.loads(author_msgs[1]["content"])
    rt_staleness = author_packet["recent_7d_distribution"]["thread_staleness"]
    assert len(rt_staleness) == 1
    assert rt_staleness[0]["thread_id"] == "thread:rt-active"
    assert rt_staleness[0]["age_days"] == 3.0
    assert rt_staleness[0]["consecutive_hits"] == 1
    assert rt_staleness[0]["realized_or_expired_hits"] == 1
