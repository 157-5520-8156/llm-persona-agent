from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace
import pytest

from companion_daemon.world_v2.character_interior.contracts import _InteriorCapabilityManifest
from companion_daemon.world_v2.character_interior.latent_impulse_sampling import (
    LATENT_IMPULSE_SPOTLIGHT,
    draw_weighted_latent_impulse,
)
from companion_daemon.world_v2.character_interior.living_frame import configured_living_frame
from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
from companion_daemon.world_v2.character_interior.snapshot_compiler import (
    _curate_labile_interpretations,
    _relationship_entry,
)
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
)
from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame
from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
from companion_daemon.world_v2.homeostatic_tension import project_homeostatic_tension
from companion_daemon.world_v2.memory_consolidation_runtime import UNDERSTANDING_INSTRUCTION


def test_sol3_snapshot_compiler_filters_corrupted_signals_dedups_and_decays() -> None:
    rel_item = {
        "source_ref": "relationship:primary:test",
        "value": {
            "subject_ref": "user:geoff",
            "stage": "friend",
            "recent_authored_signals": [
                {
                    "signal_code": "这不能算我被摸的鼻子被白费了",
                    "rationale_code": "乱码信号",
                    "confidence_bp": 5000,
                },
                {
                    "signal_code": "不回我也不硬下没两没了的等让我不亲自那单簿子和账闷在筐里烂下去",
                    "rationale_code": "乱码2",
                    "confidence_bp": 5500,
                },
                {
                    "signal_code": "今天聊得挺轻松，互相吐槽了一下选课",
                    "rationale_code": "正常相处记录",
                    "confidence_bp": 6000,
                },
            ],
        },
    }
    compiled = _relationship_entry(
        rel_item,
        fields=("subject_ref", "stage", "recent_authored_signals"),
    )
    assert compiled is not None
    sigs = compiled["recent_authored_signals"]
    assert len(sigs) == 1
    assert sigs[0]["signal_code"] == "今天聊得挺轻松，互相吐槽了一下选课"

    # Cloned memory_understandings under same facet collapse to newest; fresh corroborated entry outranks stale one
    now_iso = "2026-11-19T20:00:00+08:00"
    understandings = [
        {
            "facet": "private_self",
            "selected_at": "2026-11-17T06:00:00+08:00",
            "confidence_bp": 8500,
            "summary": "家里生活费减半、勤工助学排班还没确认，我得先把自己的日子过稳。",
        },
        {
            "facet": "private_self",
            "selected_at": "2026-11-18T17:00:00+08:00",
            "confidence_bp": 8500,
            "summary": "家里生活费减半、勤工助学排班还没确认，我得先把自己的日子过稳（更新版）。",
        },
        {
            "facet": "subjective_relationship",
            "selected_at": "2026-11-01T10:00:00+08:00",
            "confidence_bp": 9000,
            "summary": "两周多以前的陈旧猜想，后面一直没有新事实支撑。",
        },
        {
            "facet": "relational_habit",
            "selected_at": "2026-11-19T19:20:00+08:00",
            "confidence_bp": 6800,
            "summary": "今天互相调侃打卡挺轻松，聊起来没什么负担。",
        },
    ]
    curated = _curate_labile_interpretations(
        understandings,
        logical_time_raw=now_iso,
        text_keys=("summary",),
        time_keys=("selected_at",),
        facet_key="facet",
        half_life_days=10.0,
    )
    assert len(curated) == 3  # two identical private_self clones collapsed to newest
    ps = [u for u in curated if u["facet"] == "private_self"]
    assert len(ps) == 1 and "更新版" in ps[0]["summary"]
    # 18-day stale item (9000 * 0.5^1.8 = 2585) sinks behind fresh 1-hour item (6800)
    facets_in_order = [u["facet"] for u in curated]
    assert facets_in_order.index("relational_habit") < facets_in_order.index("subjective_relationship")

    # Consolidation instruction no longer locks in corrupted baselines
    assert "严禁直接抹掉前情基线" not in UNDERSTANDING_INSTRUCTION
    assert "release" in UNDERSTANDING_INSTRUCTION


def test_sol4_homeostatic_tension_throttles_idle_friend_but_preserves_cold_war_and_crush() -> None:
    now = datetime(2026, 11, 19, 12, 0, tzinfo=timezone.utc)

    # 1. Idle ordinary friend (5 days quiet, no conflict) -> long cooldown (~67h)
    proj_idle_friend = SimpleNamespace(
        logical_time=now,
        relationship_states=(
            SimpleNamespace(
                subject_ref="user:geoff",
                stage="friend",
                variables=SimpleNamespace(closeness_bp=1835),
            ),
        ),
        affect_episodes=(),
        threads=(),
    )
    t_idle = project_homeostatic_tension(
        proj_idle_friend,
        logical_time=now,
        last_user_observation_at=now - timedelta(days=5),
    )
    assert t_idle.effective_min_interval_seconds(14_400) >= 180_000  # >= 50h
    assert t_idle.warm_recall_weight == 1.0

    # 2. Close friend Day 1 cold war (high anger + open conflict thread) -> short cooldown (~4.5h) & low warm recall
    proj_cold_war_d1 = SimpleNamespace(
        logical_time=now,
        relationship_states=(
            SimpleNamespace(
                subject_ref="user:geoff",
                stage="close_friend",
                variables=SimpleNamespace(closeness_bp=5200),
            ),
        ),
        affect_episodes=(
            SimpleNamespace(
                status="active",
                components=(
                    SimpleNamespace(
                        dimension="anger",
                        decay_anchor_intensity_bp=5500,
                        decay_anchor_at=now - timedelta(hours=12),
                        decay_not_before=now - timedelta(hours=12),
                        decay_profile=SimpleNamespace(half_life_seconds=48 * 3600),
                    ),
                ),
            ),
        ),
        threads=(SimpleNamespace(status="open", kind="conflict"),),
    )
    t_cw1 = project_homeostatic_tension(
        proj_cold_war_d1,
        logical_time=now,
        last_user_observation_at=now - timedelta(hours=20),
    )
    assert t_cw1.effective_min_interval_seconds(14_400) <= 25_000
    assert t_cw1.warm_recall_weight < 0.65

    # 3. Same cold war at Day 7 (anger naturally decayed) -> still ruminating, AND warm_recall_weight recovered!
    t_cw7 = project_homeostatic_tension(
        proj_cold_war_d1,
        logical_time=now + timedelta(days=7),
        last_user_observation_at=now - timedelta(hours=20),
    )
    assert t_cw7.effective_min_interval_seconds(14_400) <= 72_000
    assert t_cw7.warm_recall_weight > t_cw1.warm_recall_weight + 0.2


@pytest.mark.asyncio
async def test_sol1_latent_impulse_weighted_draw_is_deterministic_and_non_collapsing() -> None:
    cands = [
        {"id": "c1", "weight": 0.40, "impulse": "顺手问他今天吃晚饭了没"},
        {"id": "c2", "weight": 0.28, "impulse": "想起刚才有点欠人情，心里别扭先不回"},
        {"id": "c3", "weight": 0.20, "impulse": "忽然想起他上周保研委屈还逗我笑，心里一软想关心他"},
        {"id": "c4", "weight": 0.12, "impulse": "太困了什么都不想发"},
    ]
    # Determinism: identical seed -> identical draw
    d1 = draw_weighted_latent_impulse(
        cands, world_id="w:1", snapshot_id="s:1", trigger_ref="t:1", purpose="proactive_contact"
    )
    d2 = draw_weighted_latent_impulse(
        cands, world_id="w:1", snapshot_id="s:1", trigger_ref="t:1", purpose="proactive_contact"
    )
    assert d1 is not None and d1 == d2
    assert d1["contract"] == "latent-impulse-spotlight.1"

    # Diversity across 20 triggers: must not collapse 100% to c1
    drawn_ids = {
        draw_weighted_latent_impulse(
            cands, world_id="w:1", snapshot_id="s:1", trigger_ref=f"t:{i}", purpose="proactive_contact"
        )["selected_id"]
        for i in range(20)
    }
    assert len(drawn_ids) >= 3

    # Integration with StructuredCharacterRoleFaculty._base_messages via LATENT_IMPULSE_SPOTLIGHT
    class _DummyModel:
        model = "fixture-role-model"
        supports_required_tool_choice = True

        async def complete(self, *args: object, **kwargs: object) -> str:
            return "{}"

        async def complete_json(self, *args: object, **kwargs: object) -> str:
            return json.dumps({"candidates": cands}, ensure_ascii=False)

    frame = CompanionIdentityFrame(
        companion_name="沈知栀",
        counterpart_name="Geoff",
        base_prompt="你是沈知栀。",
        speech_frame="说话轻巧平实。",
    )
    faculty = StructuredCharacterRoleFaculty(
        model=_DummyModel(),
        model_id="fixture-role-model",
        character_disposition=configured_living_frame(frame),
        reference_wire=True,
        latent_impulse_sampling_enabled=True,
    )
    cap_json = json.dumps(
        {
            "contract": "character-interior-proactive-capability.1",
            "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
            "source_opportunity": {"source_kind": "spontaneous_contact"},
            "target_ref": "user:primary",
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    cap = _InteriorCapabilityManifest(
        capability_ref="capability:proactive:test",
        capability_kind="proactive_contact",
        payload_json=cap_json,
        payload_hash="sha256:" + hashlib.sha256(cap_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )
    snap = SimpleNamespace(
        snapshot_id="inner-life-snapshot:sha256:" + ("2" * 64),
        world_id="world:test",
        actor_ref="agent:companion",
        logical_time=datetime(2026, 11, 19, 13, 0, tzinfo=timezone.utc),
        snapshot_compiler=SimpleNamespace(value="test-compiler.1"),
        life_source_origin=None,
        source_refs=("source:private_self",),
        materials={"stable_self": [{"source_ref": "source:private_self", "text": "上海女生"}]},
        model_view=lambda *, include_lifecycle_states=False: {
            "contract": "inner-life-snapshot.1",
            "availability": "available",
            "snapshot_id": "inner-life-snapshot:sha256:" + ("2" * 64),
            "world_id": "world:test",
            "actor_ref": "agent:companion",
            "materials": {"stable_self": [{"source_ref": "source:private_self", "text": "上海女生"}]},
            "source_refs": ["source:private_self"],
            "source_inventory": [{"source_ref": "source:private_self", "scope": "stable_self"}],
        },
    )
    req = _InteriorRoleRequest.model_construct(
        inner_turn_id="turn:vs:1",
        phase="consider",
        subject_ref="subj:vs:1",
        trigger_ref="trig:vs:1",
        purpose="proactive_contact",
        context_note="vs test",
        subject_source_refs=("source:private_self",),
        capability_manifest=cap,
        snapshot=snap,
        source_reference_contract=None,
        recall_completed=False,
        recall_parent_author_lineage=None,
        recall_parent_usage_json=None,
        correction_ordinal=0,
        correction_failure_code=None,
        correction_failure_detail=None,
        correction_rejected_expression=None,
        correction_rejected_role_result=None,
    )
    tok = LATENT_IMPULSE_SPOTLIGHT.set(d1)
    try:
        msgs = faculty._base_messages(req, contract=faculty._resolve_contract(req))
        user_payload = json.loads(msgs[1]["content"])
        assert user_payload["attention_spotlight"]["contract"] == "latent-impulse-spotlight.1"
        assert user_payload["attention_spotlight"]["selected_id"] == d1["selected_id"]
    finally:
        LATENT_IMPULSE_SPOTLIGHT.reset(tok)



def test_subject_generic_homeostatic_tension_warm_cluster_and_refractory_scaling() -> None:
    now = datetime(2026, 11, 20, 14, 0, tzinfo=timezone.utc)
    last_refl = now - timedelta(hours=10)
    proj = SimpleNamespace(
        logical_time=now,
        relationship_states=(
            SimpleNamespace(
                subject_ref="user:geoff",
                stage="acquaintance",
                variables=SimpleNamespace(closeness_bp=1835, reliability_bp=0),
            ),
            SimpleNamespace(
                subject_ref="npc:lin-wan",
                stage="friend",
                variables=SimpleNamespace(closeness_bp=4600, reliability_bp=4000),
            ),
        ),
        affect_episodes=(
            SimpleNamespace(
                status="active",
                components=(
                    SimpleNamespace(
                        dimension="warmth",
                        decay_anchor_intensity_bp=3600,
                        decay_anchor_at=now - timedelta(hours=2),
                        decay_not_before=now - timedelta(hours=2),
                        decay_profile=SimpleNamespace(half_life_seconds=24 * 3600),
                    ),
                ),
            ),
        ),
        threads=(),
        committed_world_event_refs=(
            SimpleNamespace(event_type="ObservationRecorded", logical_time=now - timedelta(hours=4)),
            SimpleNamespace(event_type="ObservationRecorded", logical_time=now - timedelta(hours=3)),
            SimpleNamespace(event_type="ObservationRecorded", logical_time=now - timedelta(hours=2)),
        ),
    )

    # Subject-generic projection differentiates user:geoff vs npc:lin-wan cleanly
    t_user = project_homeostatic_tension(
        proj,
        subject_ref="user:geoff",
        logical_time=now,
        last_user_observation_at=now - timedelta(hours=2),
        last_reflection_at=last_refl,
    )
    t_npc = project_homeostatic_tension(
        proj,
        subject_ref="npc:lin-wan",
        logical_time=now,
        last_user_observation_at=now - timedelta(hours=24),
        last_reflection_at=last_refl,
    )
    assert t_user.subject_ref == "user:geoff"
    assert t_npc.subject_ref == "npc:lin-wan"
    assert t_user.closeness_bp == 1835 and t_npc.closeness_bp == 4600
    assert t_user.new_observations_since_last_reflection == 3
    # Warm cluster consolidation boost keeps salience >= 0.40 even at low acquaintance closeness
    assert t_user.affinity_momentum >= 0.40
    assert t_user.rumination_salience >= 0.40

    # Refractory scaling stretches cooldown smoothly as daily_calls increases: 1x -> 2.2x -> 4.84x
    i0 = t_user.effective_min_interval_seconds(14_400, daily_calls=0)
    i1 = t_user.effective_min_interval_seconds(14_400, daily_calls=1)
    i2 = t_user.effective_min_interval_seconds(14_400, daily_calls=2)
    assert i0 == 14_400
    assert i1 > i0 * 2
    assert i2 > i1 * 1.8


@pytest.mark.asyncio
async def test_private_impression_reflection_settles_optional_relationship_signal_end_to_end() -> None:
    from companion_daemon.world_v2.accepted_ledger_batch import AcceptedLedgerBatchIssuer
    from companion_daemon.world_v2.character_interior import CharacterInterior
    from companion_daemon.world_v2.character_interior.authority import (
        _DeferredInteriorAuthority,
    )
    from companion_daemon.world_v2.character_interior.inbound_relationship import (
        InboundRelationshipSignalWorker,
    )
    from companion_daemon.world_v2.character_interior.structured_role import (
        StructuredCharacterRoleFaculty,
    )
    from companion_daemon.world_v2.character_interior.world_stimulus import (
        _WorldStimulusRelationshipSignalSettlement,
    )
    from companion_daemon.world_v2.ledger import WorldLedger
    from companion_daemon.world_v2.private_impression_producer import (
        PrivateImpressionTriggerOpener,
        PrivateImpressionTriggerRuntime,
        _PrivateImpressionInteriorAuthorityHandler,
    )
    from companion_daemon.world_v2.relationship_acceptance_runtime import (
        RelationshipAcceptanceRuntime,
    )
    from companion_daemon.world_v2.relationship_adjustment_acceptance_runtime import (
        RelationshipAdjustmentAcceptanceRuntime,
    )
    from companion_daemon.world_v2.relationship_adjustment_compiler import (
        RelationshipAdjustmentCompiler,
    )
    from companion_daemon.world_v2.relationship_adjustment_trigger_runtime import (
        RelationshipAdjustmentTriggerRuntime,
    )
    from companion_daemon.world_v2.relationship_adjustment_worker import (
        RelationshipAdjustmentWorker,
    )
    from companion_daemon.world_v2.relationship_proposal_compiler import (
        RelationshipProposalCompiler,
    )
    from companion_daemon.world_v2.schemas import ProjectionCursor
    from test_appraisal_authority import (
        accepted_payload as appraisal_payload,
        authorized_batch as appraisal_authorized_batch,
        commit,
        event,
        prepare_claimed_interaction,
        record_proposal as record_appraisal_proposal,
    )
    from test_character_interior_inbound_relationship import (
        _record_relationship_decision,
    )
    from test_private_impression_producer import (
        OWNER,
        WORLD_ID,
        _Model,
        _PrivateInteriorProjection,
        _PrivateInteriorWireModel,
    )

    batch_issuer = AcceptedLedgerBatchIssuer()
    ledger = WorldLedger.in_memory(world_id=WORLD_ID, accepted_batch_issuer=batch_issuer)
    commit(ledger, [event("world-start", "WorldStarted", {})])
    ledger, trigger, evidence = prepare_claimed_interaction(ledger)

    # First settle a genuine baseline relationship state via inbound signal + adjustment worker
    seed_proposal, seed_audit_cursor, seed_source_event = _record_relationship_decision(ledger)
    proj_cur = ledger.project()
    await InboundRelationshipSignalWorker(
        ledger=ledger,
        compiler=RelationshipProposalCompiler(ledger=ledger),
        acceptance=RelationshipAcceptanceRuntime(ledger=ledger, batch_issuer=batch_issuer),
        owner_id="worker:test:seed-inbound-rel",
    ).process(
        world_id=WORLD_ID,
        audit_cursor=seed_audit_cursor,
        current_cursor=ProjectionCursor(
            world_revision=proj_cur.world_revision,
            deliberation_revision=proj_cur.deliberation_revision,
            ledger_sequence=proj_cur.ledger_sequence,
        ),
        proposal_id=seed_proposal.proposal_id,
        source_event=seed_source_event,
    )
    adj_runtime = RelationshipAdjustmentTriggerRuntime(
        ledger=ledger,
        worker=RelationshipAdjustmentWorker(
            ledger=ledger,
            compiler=RelationshipAdjustmentCompiler(ledger=ledger),
            acceptance=RelationshipAdjustmentAcceptanceRuntime(
                ledger=ledger, batch_issuer=batch_issuer
            ),
            actor="worker:test:rel-adj",
        ),
        owner_id="worker:test:rel-adj-trigger",
    )
    seed_adj = await adj_runtime.drain_one()
    assert seed_adj.status == "processed"

    before_rel = next(r for r in ledger.project().relationship_states if r.subject_ref == "user:test")
    before_reliability = before_rel.variables.reliability_bp
    before_closeness = before_rel.variables.closeness_bp
    before_trust = before_rel.variables.trust_bp

    # Commit an accepted appraisal and open the private_impression trigger
    app_payload = appraisal_payload(ledger, trigger, evidence)
    record_appraisal_proposal(ledger, trigger, evidence, app_payload)
    commit(ledger, appraisal_authorized_batch(trigger, app_payload))

    subject_ref = "user:test"
    assert await PrivateImpressionTriggerOpener(ledger=ledger, owner_id=OWNER).open_once() is not None

    rel_signal = {
        "subject_ref": subject_ref,
        "signal_code": "回头想想他这几天记住桂花乌龙又认真接住我吐槽，比我想的靠谱也更让我动心",
        "confidence_bp": 7600,
        "persistence": "durable",
        "rationale_code": "连续几次兑现和记住小细节打破了我原先的低预期",
        "suggested_deltas": {
            "trust_bp": 260,
            "closeness_bp": 380,
            "respect_bp": 180,
            "reliability_bp": 450,
            "mutuality_bp": 240,
            "repair_confidence_bp": 160,
        },
    }

    class _WireWithRelSignal(_PrivateInteriorWireModel):
        async def complete(self, messages, *, temperature: float = 0.8):
            request = json.loads(messages[-1]["content"])
            # Capability manifest must explicitly advertise authorized relationship_subject_refs
            assert subject_ref in request["capability_manifest"]["payload"]["relationship_subject_refs"]
            source_refs = request["inner_life_snapshot"]["source_refs"]
            return json.dumps(
                {
                    "status": "transition",
                    "summary": "独处回头细想，他比我原本以为的靠谱多了，心里有点悄悄发软。",
                    "attended_source_refs": source_refs,
                    "decision": None,
                    "recall_query": None,
                    "proposals": [
                        {
                            "proposal_type": "private_impression_transition",
                            "decision": "retain",
                            "predecessor_refs": [],
                            "source_refs": ["s0"],
                            "reflection_summary": "回头串联这几次相处，他记住我爱喝什么也没敷衍，我对他的看法真改观了不少。",
                            "confidence_bp": 7600,
                            "expiry_condition": "until_counter_evidence",
                            "relationship_signal": rel_signal,
                        }
                    ],
                },
                ensure_ascii=False,
            )

    wire_model = _WireWithRelSignal(_Model([]))
    authority = _DeferredInteriorAuthority()
    interior = CharacterInterior(
        projection=_PrivateInteriorProjection(),
        role=StructuredCharacterRoleFaculty(
            model=wire_model,
            model_id="deepseek-chat",
            temperature=1.05,
        ),
        authority=authority,
    )
    settlement = _WorldStimulusRelationshipSignalSettlement(
        ledger=ledger,
        compiler=RelationshipProposalCompiler(ledger=ledger),
        acceptance=RelationshipAcceptanceRuntime(ledger=ledger, batch_issuer=batch_issuer),
        owner_id=OWNER,
        source="world-v2:private-impression-relationship-settlement",
    )
    runtime = PrivateImpressionTriggerRuntime(
        ledger=ledger,
        character_interior=interior,
        companion_actor_ref="actor:companion",
        owner_id=OWNER,
        relationship_settlement=settlement,
    )
    authority.bind((_PrivateImpressionInteriorAuthorityHandler(runtime),))

    res = await runtime.drain_one()
    assert res.work_status == "accepted"

    after_signal = ledger.project()
    assert len(after_signal.private_impressions) == 1
    assert any(
        s.subject_ref == subject_ref and "桂花乌龙" in s.signal_code
        for s in after_signal.relationship_signals
    )

    # Now let RelationshipAdjustmentTriggerRuntime apply the accepted offline signal to the 6 slow variables
    adj_res = await adj_runtime.drain_one()
    assert adj_res.status == "processed"
    assert adj_res.work_status == "accepted"

    after_adj = ledger.project()
    updated_rel = next(r for r in after_adj.relationship_states if r.subject_ref == subject_ref)
    assert updated_rel.variables.reliability_bp == before_reliability + 450
    assert updated_rel.variables.closeness_bp == before_closeness + 380
    assert updated_rel.variables.trust_bp == before_trust + 260

    # Strict idempotency: draining again is idle and never double-applies deltas
    second_adj = await adj_runtime.drain_one()
    assert second_adj.status == "idle"
    after_second = ledger.project()
    rel_again = next(r for r in after_second.relationship_states if r.subject_ref == subject_ref)
    assert rel_again.variables == updated_rel.variables


@pytest.mark.asyncio
async def test_private_impression_reflection_rejects_unauthorized_relationship_subject_ref() -> None:
    from companion_daemon.world_v2.accepted_ledger_batch import AcceptedLedgerBatchIssuer
    from companion_daemon.world_v2.character_interior import CharacterInterior
    from companion_daemon.world_v2.character_interior.authority import (
        _DeferredInteriorAuthority,
    )
    from companion_daemon.world_v2.character_interior.inbound_relationship import (
        InboundRelationshipSignalWorker,
    )
    from companion_daemon.world_v2.character_interior.structured_role import (
        StructuredCharacterRoleFaculty,
    )
    from companion_daemon.world_v2.character_interior.world_stimulus import (
        _WorldStimulusRelationshipSignalSettlement,
    )
    from companion_daemon.world_v2.ledger import WorldLedger
    from companion_daemon.world_v2.private_impression_producer import (
        PrivateImpressionTriggerOpener,
        PrivateImpressionTriggerRuntime,
        _PrivateImpressionInteriorAuthorityHandler,
    )
    from companion_daemon.world_v2.relationship_acceptance_runtime import (
        RelationshipAcceptanceRuntime,
    )
    from companion_daemon.world_v2.relationship_adjustment_acceptance_runtime import (
        RelationshipAdjustmentAcceptanceRuntime,
    )
    from companion_daemon.world_v2.relationship_adjustment_compiler import (
        RelationshipAdjustmentCompiler,
    )
    from companion_daemon.world_v2.relationship_adjustment_trigger_runtime import (
        RelationshipAdjustmentTriggerRuntime,
    )
    from companion_daemon.world_v2.relationship_adjustment_worker import (
        RelationshipAdjustmentWorker,
    )
    from companion_daemon.world_v2.relationship_proposal_compiler import (
        RelationshipProposalCompiler,
    )
    from companion_daemon.world_v2.schemas import ProjectionCursor
    from test_appraisal_authority import (
        accepted_payload as appraisal_payload,
        authorized_batch as appraisal_authorized_batch,
        commit,
        event,
        prepare_claimed_interaction,
        record_proposal as record_appraisal_proposal,
    )
    from test_character_interior_inbound_relationship import (
        _record_relationship_decision,
    )
    from test_private_impression_producer import (
        OWNER,
        WORLD_ID,
        _Model,
        _PrivateInteriorProjection,
        _PrivateInteriorWireModel,
    )

    batch_issuer = AcceptedLedgerBatchIssuer()
    ledger = WorldLedger.in_memory(world_id=WORLD_ID, accepted_batch_issuer=batch_issuer)
    commit(ledger, [event("world-start", "WorldStarted", {})])
    ledger, trigger, evidence = prepare_claimed_interaction(ledger)
    seed_proposal, seed_audit_cursor, seed_source_event = _record_relationship_decision(ledger)
    proj_cur = ledger.project()
    await InboundRelationshipSignalWorker(
        ledger=ledger,
        compiler=RelationshipProposalCompiler(ledger=ledger),
        acceptance=RelationshipAcceptanceRuntime(ledger=ledger, batch_issuer=batch_issuer),
        owner_id="worker:test:seed-inbound-rel",
    ).process(
        world_id=WORLD_ID,
        audit_cursor=seed_audit_cursor,
        current_cursor=ProjectionCursor(
            world_revision=proj_cur.world_revision,
            deliberation_revision=proj_cur.deliberation_revision,
            ledger_sequence=proj_cur.ledger_sequence,
        ),
        proposal_id=seed_proposal.proposal_id,
        source_event=seed_source_event,
    )
    adj_runtime = RelationshipAdjustmentTriggerRuntime(
        ledger=ledger,
        worker=RelationshipAdjustmentWorker(
            ledger=ledger,
            compiler=RelationshipAdjustmentCompiler(ledger=ledger),
            acceptance=RelationshipAdjustmentAcceptanceRuntime(
                ledger=ledger, batch_issuer=batch_issuer
            ),
            actor="worker:test:rel-adj",
        ),
        owner_id="worker:test:rel-adj-trigger",
    )
    await adj_runtime.drain_one()
    app_payload = appraisal_payload(ledger, trigger, evidence)
    record_appraisal_proposal(ledger, trigger, evidence, app_payload)
    commit(ledger, appraisal_authorized_batch(trigger, app_payload))
    assert await PrivateImpressionTriggerOpener(ledger=ledger, owner_id=OWNER).open_once() is not None

    signals_before = len(ledger.project().relationship_signals)

    class _WireUnauthorizedSubject(_PrivateInteriorWireModel):
        async def complete(self, messages, *, temperature: float = 0.8):
            request = json.loads(messages[-1]["content"])
            source_refs = request["inner_life_snapshot"]["source_refs"]
            return json.dumps(
                {
                    "status": "transition",
                    "summary": "试图越权写未登记的 NPC 关系。",
                    "attended_source_refs": source_refs,
                    "decision": None,
                    "recall_query": None,
                    "proposals": [
                        {
                            "proposal_type": "private_impression_transition",
                            "decision": "retain",
                            "predecessor_refs": [],
                            "source_refs": ["s0"],
                            "reflection_summary": "随便写一个未登记的对象。",
                            "confidence_bp": 7000,
                            "expiry_condition": "until_counter_evidence",
                            "relationship_signal": {
                                "subject_ref": "npc:ghost-unregistered",
                                "signal_code": "越权测试",
                                "confidence_bp": 7000,
                                "persistence": "durable",
                                "rationale_code": "越权测试",
                                "suggested_deltas": {
                                    "trust_bp": 300,
                                    "closeness_bp": 300,
                                    "respect_bp": 0,
                                    "reliability_bp": 300,
                                    "mutuality_bp": 0,
                                    "repair_confidence_bp": 0,
                                },
                            },
                        }
                    ],
                },
                ensure_ascii=False,
            )

    authority = _DeferredInteriorAuthority()
    interior = CharacterInterior(
        projection=_PrivateInteriorProjection(),
        role=StructuredCharacterRoleFaculty(
            model=_WireUnauthorizedSubject(_Model([])),
            model_id="deepseek-chat",
            temperature=1.05,
        ),
        authority=authority,
    )
    settlement = _WorldStimulusRelationshipSignalSettlement(
        ledger=ledger,
        compiler=RelationshipProposalCompiler(ledger=ledger),
        acceptance=RelationshipAcceptanceRuntime(ledger=ledger, batch_issuer=batch_issuer),
        owner_id=OWNER,
        source="world-v2:private-impression-relationship-settlement",
    )
    runtime = PrivateImpressionTriggerRuntime(
        ledger=ledger,
        character_interior=interior,
        companion_actor_ref="actor:companion",
        owner_id=OWNER,
        relationship_settlement=settlement,
    )
    authority.bind((_PrivateImpressionInteriorAuthorityHandler(runtime),))

    res = await runtime.drain_one()
    assert res.work_status != "accepted"
    assert len(ledger.project().relationship_signals) == signals_before


def test_fuzzy_trace_self_repetition_and_working_memory_window() -> None:
    from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
        apply_fuzzy_trace_live_window,
        measure_self_repetition,
    )

    clean = [
        "刚下课，风好大吹得耳朵疼",
        "食堂今天有糖醋小排，排了好久队",
        "笑死，你居然还记得我怕酸",
        "等下回宿舍洗个热水澡再说",
        "不对呀，昨天不是说周四截止吗",
        "桂花乌龙三分糖刚刚好，不腻",
        "哎你那边下雨没，上海阴沉沉的",
        "先不聊了，老师在前面点名呢",
    ]
    r_clean = measure_self_repetition(clean)
    assert r_clean.attenuation_active is False
    assert r_clean.attenuation_level == 0.0
    assert r_clean.working_memory_companion_bubbles == 6

    snowball = [
        "你刚才那句“好啦”听着就敷衍",
        "我这会儿可没空在这儿陪你贫",
        "你那个表情包都快用烂了吧",
        "就是这种小事才让人心里堵得慌",
        "你刚才那句“在忙”又是糊弄我",
        "这会儿饭还没打上呢你别催",
        "你那个借口我听着都想笑",
        "这人怎么每次都拿这招糊弄",
    ]
    r_snow = measure_self_repetition(snowball)
    assert r_snow.attenuation_active is True
    assert r_snow.attenuation_level > 0.5
    assert r_snow.working_memory_companion_bubbles == 3

    # Fuzzy-Trace keeps 100% of user lines, 100% of media lines, and newest 3 companion bubbles
    live = [
        "他（2 小时前）：昨晚睡得怎么样",
        "我（2 小时前）：旧气泡1",
        "我（2 小时前）：[一张照片：路灯]",
        "我（1 小时前）：旧气泡2",
        "他（30 分钟前）：午饭吃啥",
        "我（25 分钟前）：旧气泡3",
        "我（10 分钟前）：近气泡4",
        "他（5 分钟前）：真的吗",
        "我（3 分钟前）：近气泡5",
        "我（1 分钟前）：近气泡6",
    ]
    pruned = apply_fuzzy_trace_live_window(live, working_memory_companion_bubbles=3)
    assert "他（2 小时前）：昨晚睡得怎么样" in pruned
    assert "他（30 分钟前）：午饭吃啥" in pruned
    assert "他（5 分钟前）：真的吗" in pruned
    assert "我（2 小时前）：[一张照片：路灯]" in pruned
    assert "我（2 小时前）：旧气泡1" not in pruned
    assert "我（1 小时前）：旧气泡2" not in pruned
    assert "我（25 分钟前）：旧气泡3" not in pruned
    assert "我（10 分钟前）：近气泡4" in pruned
    assert "我（3 分钟前）：近气泡5" in pruned
    assert "我（1 分钟前）：近气泡6" in pruned


@pytest.mark.asyncio
async def test_unified_pre_impulse_shares_exact_prefix_and_tools_and_scales_tail_sampling() -> None:
    import random
    from companion_daemon.world_v2.character_interior.unified_pre_impulse import (
        build_pass2_user_content,
        sample_tail_weighted_flash,
        sample_unified_pre_impulse,
    )

    seen_calls: list[dict[str, object]] = []

    class _StubProvider:
        async def complete_json_with_usage(
            self,
            messages,
            *,
            temperature: float = 0.8,
            tools=None,
            tool_choice=None,
        ):
            seen_calls.append(
                {
                    "messages": messages,
                    "temperature": temperature,
                    "tools": tools,
                    "tool_choice": tool_choice,
                }
            )
            return (
                json.dumps(
                    {
                        "flashes": [
                            {"thought": "顺口应一声说刚吃完饭", "p": 0.55},
                            {"thought": "故意反问他自己昨晚又熬到几点", "p": 0.22},
                            {"thought": "突然想起楼下猫趴在保温箱上晒太阳", "p": 0.14},
                            {"thought": "有点想皮一下逗他叫一声姐姐试试", "p": 0.09},
                        ]
                    },
                    ensure_ascii=False,
                ),
                {"prompt_tokens": 1000, "completion_tokens": 60},
            )

    sys_content = "SYS_PREFIX_EXACT"
    user_content = '{"pinned_world_context":"EXACT_JSON"}'
    tools = [{"type": "function", "function": {"name": "reply_tool", "parameters": {}}}]

    res = await sample_unified_pre_impulse(
        provider=_StubProvider(),
        system_content=sys_content,
        base_user_content=user_content,
        temperature=1.05,
        tools=tools,
        attenuation_level=0.0,
        rng=random.Random(7),
    )
    assert res is not None
    assert len(res.flashes) == 4
    assert res.used_prefix_tools is True
    assert len(seen_calls) == 1
    call = seen_calls[0]
    assert call["tools"] == tools
    assert call["tool_choice"] == "auto"
    assert call["temperature"] == 1.05
    pass1_msgs = call["messages"]
    assert isinstance(pass1_msgs, list)
    assert len(pass1_msgs) == 3
    assert pass1_msgs[0] == {"role": "system", "content": sys_content}
    assert pass1_msgs[2]["role"] == "user"
    # Byte-for-byte identical JSON prefix up to final key between Pass 1 and Pass 2, and BOTH are valid JSON!
    pass2_user = build_pass2_user_content(user_content, res.chosen_thought)
    shared_prefix = user_content[:-1] + ","
    assert pass1_msgs[1]["content"].startswith(shared_prefix)
    assert pass2_user.startswith(shared_prefix)
    assert isinstance(json.loads(pass1_msgs[1]["content"]), dict)
    assert "momentary_flash" in json.loads(pass2_user)

    # Under snowball attenuation (1.0), tail flashes get higher relative draw share than healthy (0.0)
    rng_healthy = random.Random(42)
    rng_snowball = random.Random(42)
    flashes = list(res.flashes)
    tail_healthy = sum(
        1
        for _ in range(500)
        if sample_tail_weighted_flash(flashes, attenuation_level=0.0, rng=rng_healthy)[0].probability <= 0.15
    )
    tail_snowball = sum(
        1
        for _ in range(500)
        if sample_tail_weighted_flash(flashes, attenuation_level=1.0, rng=rng_snowball)[0].probability <= 0.15
    )
    assert tail_snowball > tail_healthy + 40


@pytest.mark.asyncio
async def test_unified_pre_impulse_degrades_gracefully_on_provider_error() -> None:
    from companion_daemon.world_v2.character_interior.unified_pre_impulse import (
        sample_unified_pre_impulse,
    )

    class _FailingProvider:
        async def complete_json_with_usage(self, *args, **kwargs):
            raise TimeoutError("simulated timeout")

    res = await sample_unified_pre_impulse(
        provider=_FailingProvider(),
        system_content="sys",
        base_user_content="{}",
        temperature=1.05,
        tools=[{"type": "function", "function": {"name": "t"}}],
    )
    assert res is None


def test_long_horizon_register_hygiene_strips_parenthetical_stance_and_caps_prose_bloat() -> None:
    from companion_daemon.world_v2.plugins.campus_life import _compact_world_consequence_item
    from companion_daemon.world_v2.plugins.memory_atlas.disclosure_ledger import (
        _clip_inner_stream_thought,
    )

    legacy_thought = "（刚忙完手头的事有点累（分寸：先简单回一句不硬聊））"
    clipped = _clip_inner_stream_thought(legacy_thought)
    assert "（分寸：" not in clipped
    assert "分寸：先简单回一句不硬聊" in clipped

    long_prose = (
        "十点整，第三教学楼写作课教室开始互评，教员布置了三百字改写任务。"
        + "窗玻璃外的细雨把走廊洗出一道深色，桌椅挪动发出轻微声响。" * 18
    )
    compacted = _compact_world_consequence_item(
        {
            "character_response": {"response_text": "（群里那句话摆上台面时我盯着屏幕坐了一会儿。）"},
            "world_consequence": {
                "contract": "world-consequence.2",
                "environment": {"text": long_prose},
            },
        },
        seen_env_texts=set(),
    )
    # When objective world_consequence.environment exists, background-authored first-person
    # character_response is stripped from foreground inbound materials to stop script copying.
    assert "character_response" not in compacted
    env_out = compacted["world_consequence"]["environment"]["text"]
    assert len(env_out) <= 205
    assert "写作课教室开始互评" in env_out

    # Pure character_response entry without world_consequence event text keeps cleaned prose
    cr_only = _compact_world_consequence_item(
        {"character_response": {"response_text": "（群里那句话摆上台面时我盯着屏幕坐了一会儿。）"}},
        seen_env_texts=set(),
    )
    assert cr_only["character_response"]["response_text"] == "群里那句话摆上台面时我盯着屏幕坐了一会儿。"


def test_direction5_salience_decay_demotes_recently_mentioned_tasks_unless_asked() -> None:
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )

    lived = (
        "当下环境：寝室书桌前台灯开着。"
        "此刻间隙：距写作课互评还有约11分钟，正处在课前/行前空档。"
        "近期身上悬着的处境：明早写作课互评稿子改了一半还没定稿。"
        "手边刚刷到的闲事：倒放挑战（第四个跑法太离谱了）。"
    )
    base_packet = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-20T01:45:00Z"},
            "materials": {
                "lived_moment": lived,
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "dialogue_id": "d1",
                            "speaker": "companion",
                            "text": "早，今天上午那节写作课要互评，我稿子昨晚改到一半还没定稿",
                            "occurred_at": "2026-11-20T01:40:00Z",
                        }
                    ]
                },
            },
        },
        "current_trigger_message": {
            "text": "如果突然能隐身一天，你会干嘛",
            "live_chat_window": [
                "我（5 分钟前）：早，今天上午那节写作课要互评，我稿子昨晚改到一半还没定稿",
                "他（1 分钟前）：如果突然能隐身一天，你会干嘛",
            ],
        },
    }
    # 1. Unrelated trigger -> recently mentioned draft/class clauses demoted behind fresh tidbit
    bounded_unrelated = bounded_inbound_context(base_packet)
    inner_unrelated = bounded_unrelated["current_trigger_message"]["current_inner_moment"]
    assert "刚在聊天提过，暂作心底底色即可" in inner_unrelated
    assert inner_unrelated.index("手边刚刷到的闲事") < inner_unrelated.index("近期身上悬着的处境")

    # 2. Directly asked about draft/class -> stays at high-salience front without demotion
    asked_packet = {
        **base_packet,
        "current_trigger_message": {
            **base_packet["current_trigger_message"],
            "text": "你那个写作课互评稿子改完了没",
        },
    }
    bounded_asked = bounded_inbound_context(asked_packet)
    inner_asked = bounded_asked["current_trigger_message"]["current_inner_moment"]
    assert inner_asked.index("近期身上悬着的处境") < inner_asked.index("手边刚刷到的闲事")


def test_direction3_bilibili_raw_netizen_flavor_passthrough_and_split_safety() -> None:
    from companion_daemon.world_v2.model_context_reading import split_lived_moment_clauses
    from companion_daemon.world_v2.plugins.perception_bilibili.walking_in import (
        _walking_in_recent_browsed_tidbit,
    )

    perc = [
        {
            "influence_id": "life-influence:external-perception:bili-1",
            "headline": "倒放挑战谁最自然",
            "subjective_summary": "第四个跑法太像奇行种了笑死",
            "may_quote": True,
            "licensed_summary": (
                "B站热门视频：倒放挑战；"
                "时间轴弹幕：[0s]跳转至01:03 / [21s]嫁祸给ai / [59s]监控室的保安：精彩；"
                "高赞神评：无天主义：只有第四个用的是奇行种跑法。正放倒放都自然(赞1896) ｜ dash94：另一条(赞100)；"
                "链接：https://www.bilibili.com/video/BV1test"
            ),
        }
    ]
    clause = _walking_in_recent_browsed_tidbit(perception=perc)
    assert clause is not None
    assert "手边刚刷到的闲事：倒放挑战" in clause
    assert "奇行种跑法" in clause
    assert "嫁祸给ai" in clause
    assert "跳转至" not in clause
    assert "除非正聊到相关话题，否则不必特地提起" not in clause
    # Must stay a single lived_moment clause when split_lived_moment_clauses runs
    assert len(split_lived_moment_clauses(clause + "。")) == 1

    # Respects may_quote=False privacy/licensing boundary
    no_quote_perc = [{**perc[0], "may_quote": False}]
    clause_no_q = _walking_in_recent_browsed_tidbit(perception=no_quote_perc)
    assert clause_no_q is not None
    assert "网友原话" not in clause_no_q


def test_novelty_ratio_guard_preserves_evolving_developments_and_working_memory_gradient() -> None:
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )

    lived = (
        "当下环境：宿舍桌前刚下课坐下。"
        "刚经历：写作课互评时老师当场把我的开头当范文念了两遍，还夸比上回有灵气，下周一要再改一稿两页以内注明每处对应哪条评语。"
        "今日近期课表/日程：14:00–15:30 民间文学概论（今日稍晚）。"
        "手边刚刷到的闲事：倒放挑战（第四个跑法太离谱了）。"
    )
    base_packet = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-20T04:15:00Z"},
            "materials": {
                "lived_moment": lived,
                "recent_dialogue": {
                    "stable_turns": [
                        {
                            "dialogue_id": "d1",
                            "speaker": "companion",
                            "text": "早，今天上午那节写作课要互评，我稿子昨晚改到一半",
                            "occurred_at": "2026-11-20T01:40:00Z",
                        }
                    ]
                },
            },
        },
        "current_trigger_message": {
            "text": "中午吃了啥",
            "live_chat_window": [
                "我（2 小时前）：早，今天上午那节写作课要互评，我稿子昨晚改到一半",
                "他（1 分钟前）：中午吃了啥",
            ],
        },
    }
    # 1. Evolving development (teacher read opening aloud & praised it) has high novelty_ratio -> NOT demoted!
    bounded = bounded_inbound_context(base_packet)
    inner = bounded["current_trigger_message"]["current_inner_moment"]
    assert "刚在聊天提过，暂作心底底色即可" not in inner
    assert "当范文念了两遍" in inner
    # Distant afternoon timetable (今日稍晚) stays out of current_inner_moment unless asked
    assert "民间文学概论" not in inner
    # Working-memory gist trims long trailing assignment parameters when not asked for details
    assert "注明每处对应哪条评语" not in inner

    # 2. When user explicitly asks for details or afternoon schedule -> full clause & schedule appear cleanly
    detail_pkt = {
        **base_packet,
        "current_trigger_message": {
            **base_packet["current_trigger_message"],
            "text": "老师具体怎么说要怎么改啊，你下午还有课吗",
        },
    }
    bounded_detail = bounded_inbound_context(detail_pkt)
    inner_detail = bounded_detail["current_trigger_message"]["current_inner_moment"]
    assert "民间文学概论" in inner_detail
    assert "注明每处对应哪条评语" in inner_detail


def test_proactive_latent_impulse_context_surfaces_scarce_shareable_moments_and_browsed_tidbit() -> None:
    from companion_daemon.world_v2.character_interior.latent_impulse_sampling import (
        _compact_sampling_context,
    )

    mats = {
        "recent_dialogue": [],
        "relationship": [{"subject_ref": "user:geoff", "stage": "friend"}],
        "present_moment": {"photographable": True},
        "moments_i_can_share": {
            "items": [{"caption": "教室窗外一只橘猫趴在窗台晒太阳"}]
        },
        "perception": [
            {
                "influence_id": "life-influence:external-perception:b2",
                "headline": "搞笑倒放挑战",
                "subjective_summary": "第四个奇行种跑法笑死",
                "may_quote": True,
                "licensed_summary": "高赞神评：无天主义：只有第四个是奇行种跑法(赞1896)",
            }
        ],
    }
    ctx = _compact_sampling_context(
        purpose="proactive_contact",
        full_materials=mats,
        inner_continuity_narrative="刚坐在教室听课。",
        core_life_atlas={},
        logical_time_iso="2026-11-20T06:10:00Z",
    )
    assert ctx["shareable_visual_moments"]["photographable_now"] is True
    assert "教室窗外一只橘猫" in ctx["shareable_visual_moments"]["available_moments"][0]
    assert "奇行种跑法" in ctx["fresh_browsed_tidbit"]


def test_direction4_compact_qq_expressive_palette_and_in_class_voice_friction() -> None:
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )

    caps = {
        "modalities": ["text", "reaction", "sticker", "typing"],
        "reaction_options": [{"option_id": "haha", "label": "laughing"}],
        "sticker_options": [
            {"option_id": "meme:cat_smug", "label": "猫猫偷笑[画面:小猫捂嘴弯眼偷笑]"},
            {
                "option_id": "meme:user_781034a56c",
                "label": "收存表情包[静态表情包：简笔画猫头，下方配字“好耶！”。]",
            },
        ],
    }
    # 1. Free time in dorm -> voice + cat memes + user-saved meme + reaction + poke all surfaced cleanly
    free_pkt = {
        "expression_capabilities": caps,
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-20T12:00:00Z"},
            "materials": {"lived_moment": "当下环境：在宿舍书桌前休息。"},
        },
        "current_trigger_message": {"text": "晚上吃什么呀"},
    }
    b_free = bounded_inbound_context(free_pkt)
    pal_free = b_free["current_trigger_message"]["qq_expressive_palette"]
    assert "meme:cat_smug(猫猫偷笑)" in pal_free
    assert "meme:user_781034a56c(收存:好耶！)" in pal_free
    assert "haha" in pal_free
    assert '{"voice":"（平实语气）口语台词"}' in pal_free
    assert '{"poke":true}' in pal_free

    # 2. Objectively in ongoing class -> voice notes physical friction automatically
    class_pkt = {
        **free_pkt,
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-20T06:15:00Z"},
            "materials": {
                "lived_moment": "今日近期课表/日程：14:00–15:30 民间文学概论（正在进行，此刻在现场不方便长时间连打或发长语音）。"
            },
        },
    }
    b_class = bounded_inbound_context(class_pkt)
    pal_class = b_class["current_trigger_message"]["qq_expressive_palette"]
    assert "此刻正上课暂不便发长语音" in pal_class
    assert "meme:cat_smug" in pal_class

    # 3. Text-only host -> palette omitted cleanly
    text_only_pkt = {
        "expression_capabilities": {"modalities": ["text"]},
        "inner_life_snapshot": {"materials": {"lived_moment": "当下环境：在宿舍。"}},
        "current_trigger_message": {"text": "在干嘛"},
    }
    b_text = bounded_inbound_context(text_only_pkt)
    assert "qq_expressive_palette" not in b_text["current_trigger_message"]


def test_direction2_shared_callback_idioculture_prioritized_and_deduplicated() -> None:
    from companion_daemon.world_v2.plugins.memory_atlas.spontaneous_recall import (
        _walking_in_shared_dialogue_callback,
    )

    unresolved = [{"status": "open", "summary": "普通待跟进事项"}]
    mats = {
        "logical_time": "2026-11-20T06:00:00Z",
        "recent_dialogue": [
            {"speaker": "companion", "text": "今天中午食堂排队人好多"},
        ],
        "memory_understandings": [
            {
                "status": "active",
                "facet": "shared_callback",
                "summary": "上次说好要拍空餐盘打卡结果俩人都笑场了",
            }
        ],
    }
    cb = _walking_in_shared_dialogue_callback(unresolved=unresolved, materials=mats)
    assert cb is not None
    assert "空餐盘打卡" in cb

    # If just mentioned in recent live chat, skip stale callback cleanly instead of repeating
    mats_recent = {
        **mats,
        "recent_dialogue": [
            {"speaker": "companion", "text": "上次说好要拍空餐盘打卡结果俩人都笑场了哈哈"},
        ],
    }
    cb2 = _walking_in_shared_dialogue_callback(unresolved=unresolved, materials=mats_recent)
    assert cb2 is not None
    assert "空餐盘打卡" not in cb2
    assert "普通待跟进事项" in cb2


def test_memory_consolidation_preserves_duplicate_offered_understandings_without_invalid_projection() -> None:
    from companion_daemon.world_v2.character_interior.snapshot_compiler import (
        compile_inner_life_snapshot,
    )

    u_ref_1 = "memory-understanding:aaa111"
    u_ref_2 = "memory-understanding:bbb222"
    u_ref_3 = "memory-understanding:ccc333"
    shared_text = "家里生活费减半、勤工助学排班还没确认、林晚把盯场的事压我头上，这些事一件件摆在那儿让我绷得很紧。"
    ctx = {
        "world_id": "world:test",
        "actor_ref": "agent:companion",
        "logical_time": "2026-11-20T06:00:00Z",
        "cursor": {"world_revision": 10, "deliberation_revision": 2, "ledger_sequence": 12},
        "slices": {
            "memory_understandings": {
                "availability": "available",
                "items": [
                    {
                        "item_ref": u_ref_1,
                        "source_ref": u_ref_1,
                        "privacy_class": "private",
                        "value": {
                            "source_ref": u_ref_1,
                            "facet": "private_self",
                            "summary": shared_text,
                            "selected_at": "2026-11-18T17:00:00+08:00",
                            "confidence_bp": 8000,
                        },
                    },
                    {
                        "item_ref": u_ref_2,
                        "source_ref": u_ref_2,
                        "privacy_class": "private",
                        "value": {
                            "source_ref": u_ref_2,
                            "facet": "private_self",
                            "summary": shared_text,
                            "selected_at": "2026-11-17T06:30:02+00:00",
                            "confidence_bp": 8000,
                        },
                    },
                    {
                        "item_ref": u_ref_3,
                        "source_ref": u_ref_3,
                        "privacy_class": "private",
                        "value": {
                            "source_ref": u_ref_3,
                            "facet": "private_self",
                            "summary": shared_text,
                            "selected_at": "2026-11-16T22:10:00+08:00",
                            "confidence_bp": 8000,
                        },
                    },
                ],
            }
        },
    }

    # Normal chat snapshot collapses near-duplicate clones cleanly
    chat_snap = compile_inner_life_snapshot(ctx)
    assert len(chat_snap.materials["memory_understandings"]) == 1
    assert u_ref_1 in chat_snap.source_refs
    assert u_ref_2 not in chat_snap.source_refs

    # memory_consolidation snapshot preserves ALL offered understandings + source_refs so
    # _bind_capability_evidence never deadlocks with invalid_projection when merging clones!
    consolidation_snap = compile_inner_life_snapshot(
        ctx,
        preserve_offered_understandings=True,
    )
    assert len(consolidation_snap.materials["memory_understandings"]) == 3
    assert {u_ref_1, u_ref_2, u_ref_3}.issubset(set(consolidation_snap.source_refs))


def test_world_side_fuzzy_trace_self_healing_attenuates_verbose_literary_snowball() -> None:
    from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
        apply_world_texture_self_healing,
    )
    from companion_daemon.world_v2.plugins.campus_life import _compact_world_consequence_item

    # 1. Small/healthy world history passes through byte-for-byte untouched
    healthy = [
        {
            "source_ref": "occ:1",
            "world_consequence": {"environment": {"text": "午饭去食堂打了一份糖醋小排。"}},
        },
        {
            "source_ref": "occ:2",
            "world_consequence": {"environment": {"text": "下午两点正常上民间文学概论。"}},
        },
    ]
    out_healthy, rep_healthy = apply_world_texture_self_healing(healthy)
    assert rep_healthy.attenuation_active is False
    assert out_healthy == healthy

    # 2. Bloated/repetitive literary snowball triggers statistical self-healing
    bloated_rows = [
        {
            "source_ref": f"occ:bloated:{i}",
            "settled_at": f"2026-11-20T0{i}:00:00+08:00",
            "privacy_class": "personal",
            "world_consequence": {
                "environment": {
                    "text": (
                        f"第{i}场：今晨上海阴冷，昨夜有细雨没停透，窗玻璃上贴着阴天的灰白，走廊里滴水声不断。"
                        "教室里的挂钟和窗外灰蒙蒙的天色一起压着整堂课的节奏，直到下课铃响起大家才慢慢收拾书本散去。"
                        "微风从走廊吹进来，留下漫长的下课余韵与淡淡的纸张墨水气味。"
                    )
                }
            },
            "character_response": {
                "response_text": "（课就这么下了，心里空了一下，看着窗外的阴天愣了好一会儿——回头再慢慢磨吧，总归还得往前走。）"
            },
        }
        for i in range(5)
    ]
    healed, rep_bloated = apply_world_texture_self_healing(bloated_rows)
    assert rep_bloated.attenuation_active is True
    assert len(healed) == 5
    # Metadata & source_refs stay 100% intact
    for orig, row in zip(bloated_rows, healed, strict=True):
        assert row["source_ref"] == orig["source_ref"]
        assert row["settled_at"] == orig["settled_at"]
    # Older items (idx >= 2) are attenuated to concise gist & outer brackets stripped
    older_env = healed[4]["world_consequence"]["environment"]["text"]
    older_cr = healed[4]["character_response"]["response_text"]
    assert len(older_env) <= 95
    assert not older_cr.startswith("（")

    # 3. Read-side inbound compaction normalizes translationese "教员" -> "老师" and caps prose
    compacted = _compact_world_consequence_item(
        {
            "world_consequence": {
                "contract": "world-consequence.2",
                "environment": {
                    "text": "写作课按部就班开讲。教员把复印稿挨排传下来，四人组围桌轮读。" + "窗玻璃外细雨不断。" * 25
                },
            }
        },
        seen_env_texts=set(),
    )
    txt = compacted["world_consequence"]["environment"]["text"]
    assert "教员" not in txt
    assert "老师把复印稿" in txt
    assert len(txt) <= 205


def test_foreground_strips_bg_script_reaction_and_deduplicates_inner_stream_echo() -> None:
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment

    pkt = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-20T07:45:00Z"},
            "materials": {
                "lived_moment": (
                    "当下环境：刚下课在楼道里。"
                    "近日亲历的具体经过：[今天10:00]写作课四人组轮读互评（当时反应：轮到我那篇时前后桌静了几秒，页边勾了几个小框，心里空了一下｜今日刚发生的亲身新近况，尚未在聊天提过）。"
                )
            },
        },
        "current_trigger_message": {"text": "上午写作课怎么样啊"},
    }
    b = bounded_inbound_context(pkt)
    lm = str(b["inner_life_snapshot"]["materials"].get("lived_moment") or "")
    cur = str(b["current_trigger_message"].get("current_inner_moment") or "")
    assert "当时反应：" not in lm
    assert "页边勾了几个小框" not in lm
    assert "当时反应：" not in cur
    assert "写作课四人组轮读互评" in lm
    assert "尚未在聊天提过" in lm

    # inner_stream repetition guard stops looping clichés like "脑子还嗡嗡的/磁带沙沙声"
    mats_echo = {
        "chat_disclosure_ledger": {
            "recent_inner_stream": [
                "刚下课脑子还嗡嗡的，磁带沙沙声还在耳朵里",
                "刚散课脑子还嗡嗡的，磁带沙沙声还在耳朵里转",
            ]
        }
    }
    lm_echo = _rendered_lived_moment(mats_echo, logical_time=None) or ""
    assert "刚刚延续的心绪" not in lm_echo

    mats_fresh = {
        "chat_disclosure_ledger": {
            "recent_inner_stream": [
                "刚下课有点累",
                "被他说烤红薯馋到了，晚上想去校门口买一个",
            ]
        }
    }
    lm_fresh = _rendered_lived_moment(mats_fresh, logical_time=None) or ""
    assert "刚刚延续的心绪：" in lm_fresh and "被他说烤红薯馋到了" in lm_fresh


def test_live_window_prettifies_wire_json_cq_reply_and_preserves_folded_active_turns() -> None:
    from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
        extract_recent_companion_texts_from_displayed,
        measure_self_repetition,
    )
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        compact_slim4_inbound_wire,
    )
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )

    turns = [
        ("counterpart", "Ai 视频都这样啦哈哈哈哈", "2026-11-22T15:05:05Z", "d0"),
        (
            "companion",
            '{"provider_message_id":"191643653","reaction_id":"fire","version":"expression-reaction.1"}',
            "2026-11-22T15:05:06Z",
            "d1",
        ),
        ("counterpart", "牙微微有点疼", "2026-11-22T17:30:54Z", "d2"),
        ("companion", "[CQ:reply,id=614238732]还微微疼啊，那今晚先别硬扛着睡", "2026-11-22T17:30:55Z", "d3"),
        ("companion", '{"sticker_id":"meme:cat_eyeroll","version":"expression-sticker.1"}', "2026-11-22T17:30:56Z", "d4"),
        ("companion", "明天真去看一下，拖成我小时候那样就麻烦了", "2026-11-22T17:30:57Z", "d5"),
        ("counterpart", "可以哄哄我嘛", "2026-11-22T17:31:53Z", "d6"),
        ("companion", "[CQ:reply,id=2536347]哄哄你，乖一点，别拿舌头顶了", "2026-11-22T17:31:54Z", "d7"),
        ("companion", '{"sticker_id":"meme:cat_bonk","version":"expression-sticker.1"}', "2026-11-22T17:31:55Z", "d8"),
        ("companion", "再顶成小时候那样我可真笑你", "2026-11-22T17:31:56Z", "d9"),
        ("counterpart", "但是它就是裂开了", "2026-11-22T17:32:35Z", "d10"),
        ("companion", "[CQ:reply,id=2087978835]裂开了也不准再顶，越顶越像找事", "2026-11-22T17:32:36Z", "d11"),
        ("companion", '{"sticker_id":"meme:cat_eyeroll","version":"expression-sticker.1"}', "2026-11-22T17:32:37Z", "d12"),
        ("companion", "乖，明天去看牙医，先别折腾它了", "2026-11-22T17:32:38Z", "d13"),
        ("counterpart", "你还没睡吗", "2026-11-22T17:33:18Z", "d14"),
        ("companion", "还没，刚收拾完桌面", "2026-11-22T17:33:19Z", "d15"),
        ("companion", "你怎么也还没睡，牙还疼就别熬了", "2026-11-22T17:33:20Z", "d16"),
        ("counterpart", "有没有可能就是牙疼才没睡着呢", "2026-11-22T17:33:57Z", "d17"),
        ("companion", "那确实怪疼的", "2026-11-22T17:34:00Z", "d18"),
        ("companion", "乖乖睡吧，别一直盯着牙看", "2026-11-22T17:34:01Z", "d19"),
        ("counterpart", "室友还在聊天", "2026-11-22T17:37:22Z", "d20"),
    ]
    stable = [
        {"speaker": sp, "text": txt, "occurred_at": ts, "dialogue_id": did}
        for sp, txt, ts, did in turns
    ]
    conv_entries = [
        {
            "source_ref": did,
            "display_prefix": ("他" if sp == "counterpart" else "我")
            + (
                "（2 小时前）："
                if ts.startswith("2026-11-22T15:")
                else "（6 分钟前）："
                if ts.startswith("2026-11-22T17:30")
                else "（5 分钟前）："
                if ts.startswith("2026-11-22T17:31")
                else "（4 分钟前）："
                if ts.startswith("2026-11-22T17:32") or ts.startswith("2026-11-22T17:33")
                else "（3 分钟前）："
                if ts.startswith("2026-11-22T17:34")
                else "："
            ),
        }
        for sp, txt, ts, did in turns
    ] + [{"line": "他：有点睡不着"}]

    pkt = {
        "expression_capabilities": {
            "modalities": ["text", "reaction", "sticker", "typing"],
            "sticker_options": [
                {"option_id": "meme:cat_eyeroll", "label": "无语沉默[画面:橘白猫]"},
                {"option_id": "meme:cat_bonk", "label": "举锤敲打[画面:小狗]"},
            ],
            "reaction_options": [{"option_id": "fire", "label": "fire"}],
        },
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-22T17:37:25Z"},
            "materials": {
                "conversation": {"entries": conv_entries},
                "recent_dialogue": {
                    "stable_turns": stable,
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "有点睡不着",
                        "occurred_at": "2026-11-22T17:37:25Z",
                        "dialogue_id": "d21",
                    },
                },
                "perception": [
                    {
                        "headline": "收拾桌面小技巧",
                        "licensed_summary": "刚收拾完桌面把票根和便签理整齐了",
                    },
                ],
                "recallable_own_messages": [
                    {
                        "message_id": "1627523091",
                        "text": '{"sticker_id":"meme:cat_eyeroll","version":"expression-sticker.1"}',
                        "sent_ago_seconds": 34,
                    },
                    {
                        "message_id": "1064692056",
                        "text": "[CQ:reply,id=614238732]还微微疼啊，那今晚先别硬扛着睡",
                        "sent_ago_seconds": 36,
                    },
                ],
            },
        },
        "current_trigger_message": {
            "text": "有点睡不着",
            "platform_message_id": "1118700219",
        },
    }

    # 1. Pre-window extraction sees all 10 real spoken utterances (ignoring raw JSON stickers,
    #    including [CQ:reply] text) and triggers genuine self-repetition attenuation.
    pre_texts = extract_recent_companion_texts_from_displayed(pkt)
    assert len(pre_texts) == 10
    assert all("sticker_id" not in t and "[CQ:reply" not in t for t in pre_texts)
    pre_rep = measure_self_repetition(pre_texts)
    assert pre_rep.attenuation_active is True
    assert pre_rep.attenuation_level > 0.5

    # 2. Bounded + slim4 compacted live_chat_window keeps all 5 active-session turns cleanly
    #    (T1..T4 folded into 1 compact line each, T5 verbatim) with zero raw JSON / [CQ:reply] leaks.
    compacted = compact_slim4_inbound_wire(bounded_inbound_context(pkt))
    live_win = compacted["current_trigger_message"]["live_chat_window"]
    joined_lw = "\n".join(live_win)
    assert '{"sticker_id"' not in joined_lw
    assert '{"provider_message_id"' not in joined_lw
    assert "[CQ:reply,id=" not in joined_lw
    assert "[表情回应：火]" in joined_lw
    assert any("还微微疼啊，那今晚先别硬扛着睡" in ln for ln in live_win)
    assert any("哄哄你，乖一点，别拿舌头顶了" in ln for ln in live_win)
    assert any("裂开了也不准再顶" in ln for ln in live_win)
    assert any("还没，刚收拾完桌面" in ln for ln in live_win)
    assert "我（3 分钟前）：那确实怪疼的" in live_win
    assert "我（3 分钟前）：乖乖睡吧，别一直盯着牙看" in live_win

    # 3. 2-minute recall preview renders human-readable sticker & stripped reply text (no raw JSON/CQ).
    pal = compacted["current_trigger_message"]["qq_expressive_palette"]
    assert '1627523091“[发了个表情包：无语沉默]”(34秒前)' in pal
    assert '1064692056“还微微疼啊，那今晚先别硬扛着睡”(36秒前)' in pal
    assert '1627523091“{"sticker_id"' not in pal
    assert '1064692056“[CQ:reply' not in pal

    # 4. Timestamped companion lines (`我（4 分钟前）：...`) also trigger already_mentioned_just_now.
    perc_out = compacted["inner_life_snapshot"]["materials"]["perception"]
    assert perc_out[0].get("already_mentioned_just_now") is True


def test_compact_recent_dialogue_prettifies_sticker_and_cq_reply_deterministically() -> None:
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        _compact_recent_dialogue_turn,
    )

    sticker_turn = _compact_recent_dialogue_turn(
        {
            "speaker": "companion",
            "text": '{"sticker_id":"meme:cat_eyeroll","version":"expression-sticker.1"}',
            "occurred_at": "2026-11-22T17:30:56Z",
        },
        {},
    )
    assert sticker_turn["text"] == "[发了个表情包：无语沉默]"

    reply_turn = _compact_recent_dialogue_turn(
        {
            "speaker": "companion",
            "text": "[CQ:reply,id=614238732]还微微疼啊，那今晚先别硬扛着睡",
            "occurred_at": "2026-11-22T17:30:55Z",
        },
        {},
    )
    assert reply_turn["text"] == "还微微疼啊，那今晚先别硬扛着睡"

    plain_turn = _compact_recent_dialogue_turn(
        {
            "speaker": "counterpart",
            "text": "牙微微有点疼",
            "occurred_at": "2026-11-22T17:30:54Z",
        },
        {},
    )
    assert plain_turn["text"] == "牙微微有点疼"


def test_inbound_author_forwards_pre_window_attenuation_level_to_pass1() -> None:
    from companion_daemon.world_v2.character_interior.inbound_context_window import (
        bounded_inbound_context,
    )
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        compact_slim4_inbound_wire,
    )
    from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
        extract_recent_companion_texts_from_displayed,
        measure_self_repetition,
    )

    # Verify the exact defect fixed in inbound_author.py: after bounded_inbound_context +
    # compact_slim4_inbound_wire, stable_turns keeps only 2 companion rows and conversation
    # is dropped, whereas pre-window extraction preserves full repetition signal (> 0.5).
    snowball_rows = [
        {"speaker": "counterpart", "text": f"消息{i}", "occurred_at": f"2026-11-22T17:3{i % 6}:00Z", "dialogue_id": f"u{i}"}
        for i in range(8)
    ]
    comp_texts = [
        "你刚才那句好啦听着就敷衍",
        "我这会儿可没空在这儿陪你贫",
        "你那个表情包都快用烂了吧",
        "就是这种小事才让人心里堵得慌",
        "你刚才那句在忙又是糊弄我",
        "这会儿饭还没打上呢你别催",
        "你那个借口我听着都想笑",
        "这人怎么每次都拿这招糊弄",
    ]
    interleaved = []
    for i, (u_row, c_txt) in enumerate(zip(snowball_rows, comp_texts, strict=True)):
        interleaved.append(u_row)
        interleaved.append(
            {
                "speaker": "companion",
                "text": c_txt,
                "occurred_at": f"2026-11-22T17:3{i % 6}:05Z",
                "dialogue_id": f"c{i}",
            }
        )
    pkt = {
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-22T17:38:00Z"},
            "materials": {
                "recent_dialogue": {
                    "stable_turns": interleaved,
                    "volatile_last_turn": {
                        "speaker": "counterpart",
                        "text": "还在忙吗",
                        "occurred_at": "2026-11-22T17:38:00Z",
                        "dialogue_id": "u_cur",
                    },
                }
            },
        },
        "current_trigger_message": {"text": "还在忙吗"},
    }
    pre = extract_recent_companion_texts_from_displayed(pkt)
    pre_rep = measure_self_repetition(pre)
    assert pre_rep.attenuation_active is True
    assert pre_rep.attenuation_level > 0.5

    # Even after slim4 windowing, live_chat_window fallback also preserves non-zero sample size
    compacted = compact_slim4_inbound_wire(bounded_inbound_context(pkt))
    post = extract_recent_companion_texts_from_displayed(compacted)
    assert len(post) >= 6
    assert measure_self_repetition(post).attenuation_active is True
