from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import pytest

from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
)
from companion_daemon.world_v2.character_interior.inbound_context_window import (
    bounded_inbound_context,
)
from companion_daemon.world_v2.character_media_fact_binder import (
    CharacterMediaFactBinder,
)
from companion_daemon.world_v2.event_ecology_media import (
    EcologyPolicy,
    EventEcologyMediaCandidateRuntime,
)
from companion_daemon.world_v2.image_evidence_contract import (
    CharacterMediaEvidenceV1,
    ImageEvidenceDeclaredPayload,
    ImageEvidenceV1,
    MediaSituationalContextV1,
)
from companion_daemon.world_v2.media_candidate_advisory import (
    MediaCandidateAdvisoryCompiler,
)
from companion_daemon.world_v2.media_conversation_window import (
    photo_delivery_aftermath_facts,
)
from companion_daemon.world_v2.media_delivery_interaction import (
    compile_photo_delivery_reaction_aftermath,
    format_photo_reaction_aftermath_line,
)
from companion_daemon.world_v2.media_evidence_snapshot import (
    MediaEvidenceCompileRequest,
    MediaEvidenceSnapshotCompiler,
)
from companion_daemon.world_v2.media_selection import (
    MediaSelection,
    media_selection_hash,
)
from companion_daemon.world_v2.media_selection_occasion import (
    compile_lived_facts,
    safe_summary_from_lived_facts,
)
from companion_daemon.world_v2.media_selection_proposal import (
    MediaSelectionProposalCompiler,
    MediaSelectionProposalError,
    MediaSelectionProposalRecordedPayload,
)
from companion_daemon.world_v2.media_selection_worker import MediaSelectionWorker
from companion_daemon.world_v2.media_v2 import (
    CharacterMediaCandidateContract,
    InMemoryImmutableMediaPayloadStore,
    MediaDeliveryShared,
    MediaDeliverySharedPayload,
    MediaEvidenceSource,
    MediaOpportunityFrozenPayload,
    MobilePhotoPerformanceLanguageV1,
    PhotoCandidate,
    PhotoCandidateOpenedPayload,
    character_media_contract_digest,
)
from companion_daemon.world_v2.photographable_inventory import (
    PhotographableMomentFact,
    compile_photographable_inventory,
    inventory_material,
    shareable_photo_facts,
    shareable_photo_slice_items,
)
from companion_daemon.world_v2.plugins import default_plugin_registry
from companion_daemon.world_v2.plugins.media_embodiment import (
    compact_media_embodiment_slices,
    enrich_hollow_image_evidence,
    extract_grounded_visual_evidence,
    is_non_visual_source_text,
    legal_performance_options_for_candidate,
    shot_perspective_for_candidate,
    validate_performance_language_for_candidate,
)
from companion_daemon.world_v2.schemas import (
    CommittedWorldEventRef,
    ProjectionCursor,
    WorldEvent,
)

NOW = datetime(2026, 11, 21, 8, 0, tzinfo=UTC)
WORLD = "world:wave-c1"


def _world_event(
    event_id: str,
    event_type: str,
    payload: dict[str, object],
    *,
    logical_time: datetime = NOW,
) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        event_type=event_type,
        world_id=WORLD,
        logical_time=logical_time,
        created_at=logical_time,
        actor="worker:wave-c1",
        source="test:wave-c1",
        trace_id="trace:c1",
        causation_id="cause:c1",
        correlation_id="corr:c1",
        idempotency_key="idem:" + event_id,
        payload=payload,
    )


def _event_ref(event: WorldEvent, revision: int) -> CommittedWorldEventRef:
    return CommittedWorldEventRef(
        event_id=event.event_id,
        event_type=event.event_type,
        world_revision=revision,
        payload_hash=event.payload_hash,
        logical_time=event.logical_time,
    )


def _fake_ledger(
    *,
    events: tuple[WorldEvent, ...],
    world_occurrences: tuple[object, ...] = (),
    photo_candidates: tuple[PhotoCandidate, ...] = (),
    media_opportunities: tuple[object, ...] = (),
    media_plans: tuple[object, ...] = (),
    media_deliveries: tuple[object, ...] = (),
    message_observations: tuple[object, ...] = (),
    logical_time: datetime = NOW,
):
    refs = tuple(_event_ref(ev, idx + 1) for idx, ev in enumerate(events))
    event_map = {ev.event_id: (ev, SimpleNamespace(world_revision=idx + 1)) for idx, ev in enumerate(events)}
    projection = SimpleNamespace(
        world_id=WORLD,
        world_revision=len(events),
        deliberation_revision=0,
        ledger_sequence=len(events),
        logical_time=logical_time,
        committed_world_event_refs=refs,
        plans=(),
        world_occurrences=world_occurrences,
        experiences=(),
        facts=(),
        npcs=(),
        message_observations=message_observations,
        photo_candidates=photo_candidates,
        media_opportunities=media_opportunities,
        media_plans=media_plans,
        media_deliveries=media_deliveries,
        proposal_revisions=(),
        media_declined_candidate_revisions=(),
        threads=(),
        conversation_threads=(),
        trigger_processes=(),
        expression_plan_manifests=(),
        expression_plans=(),
        affect_episodes=(),
        budget_accounts=(),
        appearance_states=(),
        visible_physical_states=(),
        actions=(),
    )

    class _Ledger:
        world_id = WORLD

        def project(self):
            return projection

        def project_at(self, cursor: ProjectionCursor):
            assert (
                cursor.world_revision,
                cursor.deliberation_revision,
                cursor.ledger_sequence,
            ) == (
                projection.world_revision,
                projection.deliberation_revision,
                projection.ledger_sequence,
            )
            return projection

        def lookup_event_commit(self, event_id: str):
            return event_map.get(event_id)

        def commit_at_cursor(self, new_events, *, expected_cursor, commit_id):
            del expected_cursor, commit_id
            cands = list(projection.photo_candidates)
            opps = list(projection.media_opportunities)
            refs_list = list(projection.committed_world_event_refs)
            for ev in new_events:
                projection.world_revision += 1
                projection.ledger_sequence += 1
                refs_list.append(_event_ref(ev, projection.world_revision))
                event_map[ev.event_id] = (
                    ev,
                    SimpleNamespace(world_revision=projection.world_revision),
                )
                if ev.event_type == "PhotoCandidateOpened":
                    cands.append(
                        PhotoCandidate.model_validate_json(
                            json.dumps(ev.payload()["candidate"])
                        )
                    )
                elif ev.event_type == "MediaOpportunityFrozen":
                    opps.append(
                        MediaOpportunityFrozenPayload.model_validate_json(
                            ev.payload_json
                        ).opportunity
                    )
            projection.committed_world_event_refs = tuple(refs_list)
            projection.photo_candidates = tuple(cands)
            projection.media_opportunities = tuple(opps)
            return SimpleNamespace(events=tuple(new_events))

    return _Ledger(), projection


# ---------------------------------------------------------------------------
# 1. Hollow ImageEvidenceDeclared Grounding & Non-Visual Filtering
# ---------------------------------------------------------------------------


def test_hollow_evidence_enrichment_grounds_real_scenes_without_fabrication() -> None:
    classroom_evidence = {
        "visibility": "personal",
        "activity": {
            "id": "occ:class",
            "kind": "open_life.world_consequence",
            "description": (
                "九十分钟处，课进入讨论环节。老师把一本三十年代大后方史料照片册在教室里传阅，"
                "老师当场把这三种说法写上黑板，标成'结构说''情感说''口号说'。"
            ),
        },
        "situational_context": {
            "season": "autumn",
            "current_residence_context_tags": ["residence:shanghai"],
        },
    }
    res = extract_grounded_visual_evidence(classroom_evidence, fallback_visibility="personal")
    assert res.photographable is True
    assert res.location is not None and res.location["kind"] == "classroom"
    assert res.location["city"] == "上海"
    assert res.environment is not None
    assert "weather" not in res.environment  # NEVER fabricates weather on dry indoor scene!
    assert "教室" in str(res.environment.get("structure"))
    obj_kinds = {item["kind"] for item in res.objects}
    assert {"blackboard", "book_or_album"} <= obj_kinds
    assert res.body_detail is not None and res.body_detail["body_region"] == "hand"
    assert res.richness_bp >= 8_500

    # Metaphorical shop mentions inside a classroom lecture must NOT fabricate food/drink objects!
    metaphor_lecture = {
        "visibility": "personal",
        "activity": {
            "id": "occ:metaphor",
            "kind": "open_life.world_consequence",
            "description": (
                "讲到叙述者与聚焦的错位，讲课人放下讲义，临时举了自己常去的一间老咖啡馆当例子，"
                "有人小声接话说小区门口的包子铺也是这样，课堂里响起一阵短促的笑。"
            ),
        },
    }
    met = extract_grounded_visual_evidence(metaphor_lecture, fallback_visibility="personal")
    assert met.photographable is True
    met_kinds = {item["kind"] for item in met.objects}
    assert "paper_handout" in met_kinds
    assert "drink" not in met_kinds
    assert "food" not in met_kinds


def test_non_visual_schedule_and_npc_statement_json_are_rejected() -> None:
    schedule_text = (
        "嘉兴家里书店经营季安排（2026-2027） 嘉兴家里的小书店按经营季推进。"
        "规划期间：2026-11-01 至 2027-10-31（北京时间）。"
        "这是客观安排，不证明角色参加、完成或同意了其中的活动。"
    )
    npc_json_text = json.dumps(
        {
            "kind": "npc_statement",
            "speaker_ref": "npc:literature-fan",
            "utterance": "范予安在群里发：月底旧书市场要不要一起？",
            "claim_authority": "speaker_report_only",
        },
        ensure_ascii=False,
    )
    assert is_non_visual_source_text(schedule_text)[0] is True
    assert is_non_visual_source_text(npc_json_text)[0] is True

    for bad_text in (schedule_text, npc_json_text):
        extracted = extract_grounded_visual_evidence(
            {"visibility": "personal", "activity": {"description": bad_text}}
        )
        assert extracted.photographable is False
        assert extracted.richness_bp == 0


def test_snapshot_compiler_enriches_hollow_declaration_with_exact_provenance() -> None:
    timeline = _world_event(
        "event:timeline:1",
        "BiographicalTimelineConfigured",
        {"timeline": "ecnu"},
        logical_time=NOW - timedelta(days=30),
    )
    settled = _world_event("event:settled:rain", "WorldOccurrenceSettled", {})
    decl_payload = ImageEvidenceDeclaredPayload(
        source_event_ref=settled.event_id,
        source_event_payload_hash=settled.payload_hash,
        source_event_type="WorldOccurrenceSettled",
        source_privacy_ceiling="shareable",
        image_evidence=ImageEvidenceV1(
            visibility="shareable",
            activity={
                "id": "occ:rain-library",
                "kind": "open_life.world_consequence",
                "description": "雨没有变大的迹象，图书馆一楼门厅不断有人抖着伞进来，暖气把进门那阵凉气慢慢烘散。",
            },
            situational_context=MediaSituationalContextV1(
                season="autumn",
                academic_phase="term",
                current_residence_context_tags=("residence:shanghai",),
                source_event_refs=(timeline.event_id,),
            ),
            character_media=CharacterMediaEvidenceV1(
                character_ref="agent:companion",
                present=True,
                capture_capabilities=("character_front_camera",),
            ),
        ),
        declared_at=NOW,
    )
    decl_ev = _world_event(
        "event:decl:rain", "ImageEvidenceDeclared", decl_payload.model_dump(mode="json")
    )
    ledger, projection = _fake_ledger(events=(timeline, settled, decl_ev))

    # Binder unlocks BOTH front & rear cameras AND body_detail/identifiable visibility!
    cursor = ProjectionCursor(
        world_revision=projection.world_revision,
        deliberation_revision=0,
        ledger_sequence=projection.ledger_sequence,
    )
    discovered = CharacterMediaFactBinder(ledger=ledger).discover(
        cursor=cursor, logical_time=NOW
    )
    assert len(discovered) == 1
    cand = discovered[0]
    assert cand.character_media_contract is not None
    assert cand.character_media_contract.allowed_capture_modes == (
        "character_front_camera",
        "character_rear_camera",
    )
    assert cand.character_media_contract.allowed_character_visibility == (
        "body_detail",
        "identifiable",
    )

    # Snapshot compiler compiles non-hollow snapshot + proves rear-camera contract + M6 framing!
    perf = MobilePhotoPerformanceLanguageV1(
        performance_authorship="unperformed_capture",
        social_display_strategy="avoiding_lens",
        preferred_capture_mode="character_rear_camera",
        avoid_face=True,
        capture_imperfection="off_center",
        scene_orderliness="lived_in",
        aesthetic_intent="documentary",
    )
    compiled = MediaEvidenceSnapshotCompiler(ledger=ledger).compile(
        MediaEvidenceCompileRequest(
            candidate=cand,
            category=cand.ecology_category or "character_media:selfie",
            cursor=cursor,
            performance_language=perf,
        )
    )
    snap = compiled.snapshot.image_event_snapshot
    assert snap is not None
    assert snap.location["kind"] == "library"
    assert "雨" in str(snap.environment.get("weather"))
    assert len(snap.objects) >= 1 and snap.objects[0]["kind"] == "umbrella"
    # Every enriched leaf is indexed directly to the exact ImageEvidenceDeclared event!
    assert snap.evidence_index["/location/kind"].source_event_ref == decl_ev.event_id
    assert snap.evidence_index["/environment/weather"].source_event_ref == decl_ev.event_id
    assert snap.evidence_index["/objects/0/kind"].source_event_ref == decl_ev.event_id
    # M6 performance language flows into visual_requirements and is covered by evidence_index!
    assert snap.visual_requirements["social_display_strategy"] == "avoiding_lens"
    assert snap.visual_requirements["aesthetic_intent"] == "documentary"
    assert snap.visual_requirements["requires_readable_text"] is False
    assert "/visual_requirements/social_display_strategy" in snap.evidence_index


# ---------------------------------------------------------------------------
# 2. P1 life_share frozen_snapshot_source_mismatch Fix + Non-Visual Skip
# ---------------------------------------------------------------------------


def test_ecology_direct_preview_propagates_expanded_situational_sources_and_skips_schedules() -> None:
    timeline = _world_event(
        "event:timeline:eco",
        "BiographicalTimelineConfigured",
        {"timeline": "ecnu"},
        logical_time=NOW - timedelta(days=20),
    )
    settled_good = _world_event("event:settled:good", "WorldOccurrenceSettled", {})
    settled_sched = _world_event("event:settled:sched", "WorldOccurrenceSettled", {})

    good_decl = _world_event(
        "event:decl:good",
        "ImageEvidenceDeclared",
        ImageEvidenceDeclaredPayload(
            source_event_ref=settled_good.event_id,
            source_event_payload_hash=settled_good.payload_hash,
            source_event_type="WorldOccurrenceSettled",
            source_privacy_ceiling="shareable",
            image_evidence=ImageEvidenceV1(
                visibility="shareable",
                activity={
                    "id": "occ:good",
                    "kind": "open_life.world_consequence",
                    "description": "课到中段，教员指着黑板上刚抄下的两个异文版本，靠窗有自然光。",
                },
                situational_context=MediaSituationalContextV1(
                    season="autumn",
                    source_event_refs=(timeline.event_id,),
                ),
            ),
            declared_at=NOW,
        ).model_dump(mode="json"),
    )
    sched_decl = _world_event(
        "event:decl:sched",
        "ImageEvidenceDeclared",
        ImageEvidenceDeclaredPayload(
            source_event_ref=settled_sched.event_id,
            source_event_payload_hash=settled_sched.payload_hash,
            source_event_type="WorldOccurrenceSettled",
            source_privacy_ceiling="personal",
            image_evidence=ImageEvidenceV1(
                visibility="personal",
                activity={
                    "id": "occ:sched",
                    "kind": "open_life.world_consequence",
                    "description": (
                        "嘉兴家里书店经营季安排（2026-2027） 规划期间：2026-11-01 至 2027-10-31。"
                        "这是客观安排，不证明角色参加、完成或同意了其中的活动。"
                    ),
                },
            ),
            declared_at=NOW,
        ).model_dump(mode="json"),
    )
    occ_good = SimpleNamespace(
        status="settled",
        settlement_event_ref=settled_good.event_id,
        visibility="shareable",
        settled_at=NOW,
        location_ref=None,
        participant_refs=("agent:companion",),
        settled_outcome_ref="outcome:good",
    )
    occ_sched = SimpleNamespace(
        status="settled",
        settlement_event_ref=settled_sched.event_id,
        visibility="personal",
        settled_at=NOW,
        location_ref=None,
        participant_refs=("agent:companion",),
        settled_outcome_ref="outcome:sched",
    )
    ledger, projection = _fake_ledger(
        events=(timeline, settled_good, settled_sched, good_decl, sched_decl),
        world_occurrences=(occ_good, occ_sched),
    )
    sidecar = InMemoryImmutableMediaPayloadStore()
    ecology = EventEcologyMediaCandidateRuntime(
        ledger=ledger,
        sidecar=sidecar,
        policy=EcologyPolicy(
            max_candidates_per_drain=2,
            max_opportunities_per_day=3,
            direct_preview_compatibility=True,
        ),
    )
    res = ecology.drain_once(
        wake_event_ref=good_decl.event_id,
        logical_time=NOW,
        actor="worker:eco",
        trace_id="trace:eco",
        correlation_id="corr:eco",
    )
    assert res.status == "created"
    assert len(res.candidate_ids) == 1  # schedule notice was cleanly excluded!
    assert len(projection.media_opportunities) == 1
    opp = projection.media_opportunities[0]
    # Expanded situational source (timeline) MUST be in opportunity.source_event_refs
    # matching sidecar snapshot.source_events (fixes frozen_snapshot_source_mismatch!)
    assert timeline.event_id in opp.source_event_refs
    assert set(opp.candidate_source_event_refs) == {settled_good.event_id, good_decl.event_id}
    stored = sidecar.read_exact(payload_ref=opp.event_snapshot_ref)
    assert stored is not None
    sidecar_refs = sorted(
        item["event_ref"] for item in json.loads(stored.body)["source_events"]
    )
    assert list(opp.source_event_refs) == sidecar_refs


# ---------------------------------------------------------------------------
# 3. M6 3-Layer Performance Language & MediaSelectionWorker End-to-End
# ---------------------------------------------------------------------------


def test_media_selection_hash_backward_compatible_and_m6_validated() -> None:
    sel_plain = MediaSelection(candidate_id="cand:1", family="life_share")
    dumped = sel_plain.model_dump(mode="json")
    assert "performance_language" not in dumped
    assert media_selection_hash(sel_plain) == hashlib.sha256(
        json.dumps(dumped, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()

    # life_share cannot claim private_recipient_performance authorship
    with pytest.raises(ValueError, match="private recipient performance"):
        MediaSelection(
            candidate_id="cand:1",
            family="life_share",
            performance_language=MobilePhotoPerformanceLanguageV1(
                performance_authorship="private_recipient_performance",
                social_display_strategy="warm_share",
            ),
        )


@pytest.mark.asyncio
async def test_media_selection_worker_exposes_rear_perspective_m6_options_and_accepts_framing() -> None:
    settled = _world_event("event:settled:cls", "WorldOccurrenceSettled", {})
    decl = _world_event(
        "event:decl:cls",
        "ImageEvidenceDeclared",
        ImageEvidenceDeclaredPayload(
            source_event_ref=settled.event_id,
            source_event_payload_hash=settled.payload_hash,
            source_event_type="WorldOccurrenceSettled",
            source_privacy_ceiling="personal",
            image_evidence=ImageEvidenceV1(
                visibility="personal",
                activity={
                    "id": "occ:cls",
                    "kind": "open_life.world_consequence",
                    "description": "课到中段，教员放出磁带录音，指着黑板上刚抄下的两个异文版本，靠窗有光。",
                },
                character_media=CharacterMediaEvidenceV1(
                    character_ref="agent:companion",
                    present=True,
                    capture_capabilities=("character_front_camera",),
                ),
            ),
            declared_at=NOW,
        ).model_dump(mode="json"),
    )
    sources = tuple(
        sorted(
            (
                MediaEvidenceSource(event_ref=settled.event_id, payload_hash=settled.payload_hash),
                MediaEvidenceSource(event_ref=decl.event_id, payload_hash=decl.payload_hash),
            ),
            key=lambda item: item.event_ref,
        )
    )
    life_cand = PhotoCandidate(
        candidate_id="photo-candidate:ecology:cls",
        source_event_refs=tuple(item.event_ref for item in sources),
        family="life_share",
        privacy_ceiling="personal",
        opened_at=NOW,
        expires_at=NOW + timedelta(hours=24),
        ecology_category="settled_outcome",
        ecology_observed_at=NOW,
        source_events=sources,
        opened_event_ref="event:open:eco",
        opened_event_payload_hash="a" * 64,
    )
    flex_contract = CharacterMediaCandidateContract(
        subject_ref="agent:companion",
        kind="selfie",
        allowed_capture_modes=("character_front_camera", "character_rear_camera"),
        allowed_character_visibility=("body_detail", "identifiable"),
        authority_digest=character_media_contract_digest(
            subject_ref="agent:companion",
            kind="selfie",
            source_events=sources,
            allowed_capture_modes=("character_front_camera", "character_rear_camera"),
            allowed_character_visibility=("body_detail", "identifiable"),
        ),
    )
    char_cand = PhotoCandidate(
        candidate_id="photo-candidate:character-media:cls",
        source_event_refs=tuple(item.event_ref for item in sources),
        family="character_media",
        privacy_ceiling="personal",
        opened_at=NOW,
        expires_at=NOW + timedelta(hours=24),
        ecology_category="character_media:selfie",
        ecology_observed_at=NOW,
        source_events=sources,
        character_media_contract=flex_contract,
        opened_event_ref="event:open:char",
        opened_event_payload_hash="b" * 64,
    )
    ledger, projection = _fake_ledger(
        events=(settled, decl),
        photo_candidates=(life_cand, char_cand),
    )

    from character_interior import canonical_inner_decision

    recorded_proposals: list[object] = []

    class _Recorder:
        def record(self, *, cursor, proposal, **_kwargs):
            del cursor
            recorded_proposals.append(proposal)
            return SimpleNamespace(proposal_event_ref="event:proposal:recorded")

    class _SelectRearInterior:
        def __init__(self) -> None:
            self.manifests: list[dict[str, object]] = []

        async def consider(self, opportunity):
            manifest = opportunity.capability_manifest
            assert manifest is not None
            payload = json.loads(manifest.payload_json)
            self.manifests.append(payload)
            rear_entry = next(
                item for item in payload["candidates"] if item["family"] == "life_share"
            )
            return canonical_inner_decision(
                opportunity,
                decision={
                    "contract": "character-interior-purpose-decision.1",
                    "purpose": "media_selection",
                    "source_refs": list(manifest.source_refs),
                    "capability_ref": manifest.capability_ref,
                    "capability_payload_hash": manifest.payload_hash,
                    "payload": {
                        "contract": "character-interior-media-selection-decision.1",
                        "decision": "select",
                        "selected_token": rear_entry["token"],
                        "performance_language": {
                            "performance_authorship": "unperformed_capture",
                            "social_display_strategy": "avoiding_lens",
                            "preferred_capture_mode": "character_rear_camera",
                            "avoid_face": True,
                            "capture_imperfection": "off_center",
                            "scene_orderliness": "lived_in",
                            "aesthetic_intent": "documentary",
                        },
                    },
                },
                identity="select-rear-m6",
            )

    interior = _SelectRearInterior()
    worker = MediaSelectionWorker(
        ledger=ledger,
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=_Recorder(),
        catalog_version="event-ecology-media-candidate.1:selection.1",
        require_conversation_occasion=False,
    )
    res = await worker.select_once(
        logical_time=NOW,
        actor="worker:select",
        trace_id="trace:sel",
        correlation_id="corr:sel",
    )
    assert res.status == "proposed"
    assert len(interior.manifests) == 1
    cands_in_manifest = interior.manifests[0]["candidates"]
    by_family = {item["family"]: item for item in cands_in_manifest}
    # Distinct shot perspectives & canonical event_media visibilities
    assert by_family["life_share"]["shot_perspective"] == "rear_scene_no_face"
    assert by_family["life_share"]["character_visibility"] == ["none", "trace_only"]
    assert "不露脸" in by_family["life_share"]["safe_summary"]
    assert by_family["character_media"]["shot_perspective"] == "rear_or_front_flexible"
    assert "character_rear_camera" in by_family["character_media"]["capture_modes"]
    assert by_family["life_share"]["safe_summary"] != by_family["character_media"]["safe_summary"]
    # Grounded environment + objects flow into lived_facts!
    img_fact = next(
        f for f in by_family["life_share"]["lived_facts"] if f.get("kind") == "image_evidence"
    )
    assert "environment" in img_fact and "objects" in img_fact
    # M6 performance_language bound cleanly onto the recorded proposal!
    assert len(recorded_proposals) == 1
    sel = recorded_proposals[0].selection
    assert sel.performance_language is not None
    assert sel.performance_language.social_display_strategy == "avoiding_lens"
    assert sel.performance_language.preferred_capture_mode == "character_rear_camera"


# ---------------------------------------------------------------------------
# 4. Photo Reaction & Evaluation Aftermath (B46 / S9)
# ---------------------------------------------------------------------------


def test_photo_delivery_reaction_aftermath_binds_compliment_and_silence() -> None:
    t0 = NOW - timedelta(hours=3)
    t_reply = t0 + timedelta(minutes=12)
    t_second = NOW - timedelta(hours=1)

    d1 = MediaDeliveryShared(
        delivery_id="media-delivery:d1",
        approval_id="approval:1",
        approval_revision=1,
        plan_id="plan:1",
        inspection_id="insp:1",
        artifact_id="art:1",
        artifact_hash="sha256:" + "1" * 64,
        recipient_ref="user:geoff",
        action_id="action:1",
        receipt_id="receipt:1",
        shared_at=t0,
    )
    d2 = MediaDeliveryShared(
        delivery_id="media-delivery:d2",
        approval_id="approval:2",
        approval_revision=1,
        plan_id="plan:2",
        inspection_id="insp:2",
        artifact_id="art:2",
        artifact_hash="sha256:" + "2" * 64,
        recipient_ref="user:geoff",
        action_id="action:2",
        receipt_id="receipt:2",
        shared_at=t_second,
    )
    ev_d1 = _world_event(
        "event:delivery:d1",
        "MediaDeliveryShared",
        MediaDeliverySharedPayload(delivery=d1).model_dump(mode="json"),
        logical_time=t0,
    )
    ev_reply = _world_event(
        "event:obs:reply1",
        "ObservationRecorded",
        {"actor": "user:geoff", "text": "这张拍得也太有感觉了吧"},
        logical_time=t_reply,
    )
    ev_d2 = _world_event(
        "event:delivery:d2",
        "MediaDeliveryShared",
        MediaDeliverySharedPayload(delivery=d2).model_dump(mode="json"),
        logical_time=t_second,
    )
    ledger, projection = _fake_ledger(
        events=(ev_d1, ev_reply, ev_d2),
        media_deliveries=(d1, d2),
        logical_time=NOW,
    )
    aftermaths = compile_photo_delivery_reaction_aftermath(
        projection, logical_time=NOW, ledger=ledger, limit=3
    )
    assert len(aftermaths) == 2
    latest, older = aftermaths[0], aftermaths[1]
    assert latest.delivery_id == "media-delivery:d2"
    assert latest.reaction_status == "unanswered_silence"
    assert latest.silence_seconds == 3600
    assert latest.source_refs == (ev_d2.event_id,)

    assert older.delivery_id == "media-delivery:d1"
    assert older.reaction_status == "replied"
    assert older.reaction_latency_seconds == 720
    assert older.reaction_event_refs == (ev_reply.event_id,)
    assert older.reaction_excerpts == ("这张拍得也太有感觉了吧",)
    assert older.source_refs == (ev_d1.event_id, ev_reply.event_id)

    line_replied = format_photo_reaction_aftermath_line(older)
    line_silent = format_photo_reaction_aftermath_line(latest)
    assert "12分钟" in line_replied and "这张拍得也太有感觉了吧" in line_replied
    assert "「" not in line_replied and "」" not in line_replied
    assert "1小时" in line_silent and "没对这张照片搭话" in line_silent

    facts = photo_delivery_aftermath_facts(projection, logical_time=NOW, ledger=ledger)
    assert len(facts) == 2
    assert facts[0]["kind"] == "photo_reaction_aftermath"


# ---------------------------------------------------------------------------
# 5. Plugin Ownership, PhotographableInventory & slim4 Context Health = 0
# ---------------------------------------------------------------------------


def test_plugin_ownership_and_slim4_context_health_zero_violations() -> None:
    reg = default_plugin_registry()
    assert reg.verify_module_ownership(Path.cwd()) == []

    inv = compile_photographable_inventory(
        moments=(
            PhotographableMomentFact(
                source_ref="event:open:rear",
                photo_in_hand=True,
                privacy_class="personal",
                settled_at=NOW,
                expires_at=NOW + timedelta(hours=12),
                location_ref="local:location:classroom",
                what_happened="教室里传阅史料照片册，黑板上写着三种说法",
                hold_reason=None,
                family="life_share",
                candidate_id="photo-candidate:ecology:1",
                taxonomy="settled_outcome",
                capture_modes=("character_rear_camera",),
                shot_perspective="rear_scene_no_face",
                visible_cues=("黑板", "史料照片册"),
            ),
        ),
        already_sent_count=1,
    )
    mat = inventory_material(inv)
    packet = {
        "current_trigger_message": {"text": "刚下课？", "current_inner_moment": "刚走出教室门厅，手边还拎着讲义。"},
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-21T16:00:00+08:00"},
            "materials": {
                "moments_i_can_share": mat,
                "photos_i_shared": [
                    {
                        "line": "昨天发完那张生活现场照后，他隔了29分钟回了我：“太御了我吱吱”",
                    }
                ],
            },
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {},
            "world_claim_source_refs": {},
        },
    }
    compact_media_embodiment_slices(packet["inner_life_snapshot"]["materials"])
    # English shot_perspective enum stripped in slim4 compaction in favor of Chinese label
    item0 = packet["inner_life_snapshot"]["materials"]["moments_i_can_share"]["items"][0]
    assert "shot_perspective" not in item0
    assert item0["shot_perspective_zh"] == "后摄随手拍现场/物件（不露脸）"

    bounded = bounded_inbound_context(packet)
    audit = audit_slim4_context_health(bounded)
    assert audit.violations == ()


def test_advisory_scores_honest_visual_richness_and_penalizes_non_visual_schedule() -> None:
    settled_rich = _world_event("event:settled:rich", "WorldOccurrenceSettled", {})
    decl_rich = _world_event(
        "event:decl:rich",
        "ImageEvidenceDeclared",
        ImageEvidenceDeclaredPayload(
            source_event_ref=settled_rich.event_id,
            source_event_payload_hash=settled_rich.payload_hash,
            source_event_type="WorldOccurrenceSettled",
            source_privacy_ceiling="shareable",
            image_evidence=ImageEvidenceV1(
                visibility="shareable",
                activity={
                    "id": "occ:rich",
                    "kind": "open_life.world_consequence",
                    "description": "下课铃后雨仍在下，教学楼门厅里排起等雨的小队，雨幕打在梧桐落叶上，教室里灯还亮着。",
                },
            ),
            declared_at=NOW,
        ).model_dump(mode="json"),
    )
    settled_sched = _world_event("event:settled:sched2", "WorldOccurrenceSettled", {})
    decl_sched = _world_event(
        "event:decl:sched2",
        "ImageEvidenceDeclared",
        ImageEvidenceDeclaredPayload(
            source_event_ref=settled_sched.event_id,
            source_event_payload_hash=settled_sched.payload_hash,
            source_event_type="WorldOccurrenceSettled",
            source_privacy_ceiling="personal",
            image_evidence=ImageEvidenceV1(
                visibility="personal",
                activity={
                    "id": "occ:sched2",
                    "kind": "open_life.world_consequence",
                    "description": (
                        "嘉兴家里书店经营季安排（2026-2027） 规划期间：2026-11-01 至 2027-10-31。"
                        "这是客观安排，不证明角色参加、完成或同意了其中的活动。"
                    ),
                },
            ),
            declared_at=NOW,
        ).model_dump(mode="json"),
    )
    ledger, projection = _fake_ledger(
        events=(settled_rich, decl_rich, settled_sched, decl_sched)
    )
    rich_sources = tuple(
        sorted(
            (
                MediaEvidenceSource(event_ref=settled_rich.event_id, payload_hash=settled_rich.payload_hash),
                MediaEvidenceSource(event_ref=decl_rich.event_id, payload_hash=decl_rich.payload_hash),
            ),
            key=lambda x: x.event_ref,
        )
    )
    sched_sources = tuple(
        sorted(
            (
                MediaEvidenceSource(event_ref=settled_sched.event_id, payload_hash=settled_sched.payload_hash),
                MediaEvidenceSource(event_ref=decl_sched.event_id, payload_hash=decl_sched.payload_hash),
            ),
            key=lambda x: x.event_ref,
        )
    )
    cand_rich = PhotoCandidate(
        candidate_id="cand:rich",
        source_event_refs=tuple(s.event_ref for s in rich_sources),
        family="life_share",
        privacy_ceiling="shareable",
        opened_at=NOW,
        expires_at=NOW + timedelta(hours=12),
        ecology_category="settled_outcome",
        ecology_observed_at=NOW,
        source_events=rich_sources,
    )
    cand_sched = PhotoCandidate(
        candidate_id="cand:sched",
        source_event_refs=tuple(s.event_ref for s in sched_sources),
        family="life_share",
        privacy_ceiling="personal",
        opened_at=NOW,
        expires_at=NOW + timedelta(hours=12),
        ecology_category="settled_outcome",
        ecology_observed_at=NOW,
        source_events=sched_sources,
    )
    compiler = MediaCandidateAdvisoryCompiler()
    adv_rich = compiler.compile(projection=projection, candidate=cand_rich, ledger=ledger)
    adv_sched = compiler.compile(projection=projection, candidate=cand_sched, ledger=ledger)
    assert adv_rich.visual_evidence_bp >= 8_500
    assert adv_sched.visual_evidence_bp == 0

    # PhotographableInventory also marks schedule notice as not_available and surfaces cues on rich
    projection.photo_candidates = (cand_rich, cand_sched)
    facts = shareable_photo_facts(projection, logical_time=NOW, ledger=ledger)
    by_cid = {f.candidate_id: f for f in facts}
    assert by_cid["cand:rich"].photo_in_hand is True
    assert by_cid["cand:rich"].shot_perspective == "rear_scene_no_face"
    assert by_cid["cand:rich"].capture_modes == ("character_rear_camera",)
    assert len(by_cid["cand:rich"].visible_cues) >= 1
    assert by_cid["cand:sched"].photo_in_hand is False
    assert by_cid["cand:sched"].hold_reason == "not_available"


def test_character_media_fact_binder_supports_rear_only_and_keeps_p3_strict() -> None:
    rear_only_ev = ImageEvidenceV1(
        visibility="shareable",
        activity={
            "id": "occ:desk",
            "kind": "open_life.world_consequence",
            "description": "图书馆桌上摊着笔记本和一杯热茶，窗外天色微暗。",
        },
        character_media=CharacterMediaEvidenceV1(
            character_ref="agent:companion",
            present=True,
            capture_capabilities=("character_rear_camera",),
        ),
    )
    contracts = CharacterMediaFactBinder._contracts(
        evidence=rear_only_ev, recipient_scoped=False
    )
    assert contracts == (("body_detail", ("character_rear_camera",), ("body_detail",)),)

    p3_ev = ImageEvidenceV1(
        visibility="private",
        activity={"id": "occ:priv", "kind": "wind_down", "description": "晚上在卧室休息"},
        character_media=CharacterMediaEvidenceV1(
            character_ref="agent:companion",
            present=True,
            capture_capabilities=("character_front_camera",),
        ),
    )
    p3_contracts = CharacterMediaFactBinder._contracts(
        evidence=p3_ev, recipient_scoped=True
    )
    assert p3_contracts == (("selfie", ("character_front_camera",), ("identifiable",)),)


@pytest.mark.asyncio
async def test_media_selection_worker_drops_schedule_junk_and_blocks_illegal_m6() -> None:
    settled_sched = _world_event("event:settled:sched3", "WorldOccurrenceSettled", {})
    decl_sched = _world_event(
        "event:decl:sched3",
        "ImageEvidenceDeclared",
        ImageEvidenceDeclaredPayload(
            source_event_ref=settled_sched.event_id,
            source_event_payload_hash=settled_sched.payload_hash,
            source_event_type="WorldOccurrenceSettled",
            source_privacy_ceiling="personal",
            image_evidence=ImageEvidenceV1(
                visibility="personal",
                activity={
                    "id": "occ:sched3",
                    "kind": "open_life.world_consequence",
                    "description": (
                        "嘉兴家里书店经营季安排（2026-2027） 规划期间：2026-11-01 至 2027-10-31。"
                        "这是客观安排，不证明角色参加、完成或同意了其中的活动。"
                    ),
                },
            ),
            declared_at=NOW,
        ).model_dump(mode="json"),
    )
    sched_sources = tuple(
        sorted(
            (
                MediaEvidenceSource(event_ref=settled_sched.event_id, payload_hash=settled_sched.payload_hash),
                MediaEvidenceSource(event_ref=decl_sched.event_id, payload_hash=decl_sched.payload_hash),
            ),
            key=lambda x: x.event_ref,
        )
    )
    sched_cand = PhotoCandidate(
        candidate_id="cand:sched-only",
        source_event_refs=tuple(s.event_ref for s in sched_sources),
        family="life_share",
        privacy_ceiling="personal",
        opened_at=NOW,
        expires_at=NOW + timedelta(hours=12),
        ecology_category="settled_outcome",
        ecology_observed_at=NOW,
        source_events=sched_sources,
    )
    ledger, _proj = _fake_ledger(
        events=(settled_sched, decl_sched),
        photo_candidates=(sched_cand,),
    )

    class _NeverCalled:
        calls = 0

        async def consider(self, opportunity):
            self.calls += 1
            raise AssertionError("should never ask character to photograph an annual schedule")

    interior = _NeverCalled()
    worker = MediaSelectionWorker(
        ledger=ledger,
        character_interior=interior,
        character_actor_ref="agent:companion",
        proposal_recorder=SimpleNamespace(),
        catalog_version="test.1",
        require_conversation_occasion=False,
    )
    res = await worker.select_once(
        logical_time=NOW, actor="worker", trace_id="t", correlation_id="c"
    )
    assert res.status == "no_op"
    assert interior.calls == 0

    # Illegal M6 framing (private_recipient_performance on ordinary life_share) must fail closed
    with pytest.raises(ValueError, match="performance_authorship"):
        validate_performance_language_for_candidate(
            {
                "performance_authorship": "private_recipient_performance",
                "social_display_strategy": "warm_share",
            },
            candidate=sched_cand,
            is_private_recipient=False,
        )


# ---------------------------------------------------------------------------
# 6. Read-Only Live epoch2 Forensic & Replay Proof (?mode=ro)
# ---------------------------------------------------------------------------


def test_readonly_epoch2_replay_hollow_rescue_rear_unlock_and_photo_aftermath() -> None:
    db_path = Path("/Users/geoff/Projects/Girl-Agent/data/companion.epoch2.sqlite")
    if not db_path.exists():
        pytest.skip("live companion.epoch2.sqlite not present on this host")

    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        cur = conn.cursor()
        # A. 100% replay validation of historical media events & exact selection hashes
        pc_count = 0
        for (pj,) in cur.execute(
            "SELECT json_extract(event_json, '$.payload_json') FROM world_v2_events "
            "WHERE json_extract(event_json, '$.event_type') = 'PhotoCandidateOpened'"
        ):
            PhotoCandidateOpenedPayload.model_validate_json(pj)
            pc_count += 1
        assert pc_count >= 288

        prop_count = 0
        for (pj,) in cur.execute(
            "SELECT json_extract(event_json, '$.payload_json') FROM world_v2_events "
            "WHERE json_extract(event_json, '$.event_type') = 'MediaSelectionProposalRecorded'"
        ):
            prop = MediaSelectionProposalRecordedPayload.model_validate_json(pj)
            assert prop.selection_hash == media_selection_hash(prop.selection)
            prop_count += 1
        assert prop_count >= 9

        # B. Last 10 ImageEvidenceDeclared: 0 hollow valid scenes, rear camera unlocked, junk filtered
        valid_checked = 0
        junk_filtered = 0
        for (pj,) in cur.execute(
            "SELECT json_extract(event_json, '$.payload_json') FROM world_v2_events "
            "WHERE json_extract(event_json, '$.event_type') = 'ImageEvidenceDeclared' "
            "ORDER BY ledger_sequence DESC LIMIT 10"
        ):
            decl = ImageEvidenceDeclaredPayload.model_validate_json(pj)
            ie = decl.image_evidence
            grounded = extract_grounded_visual_evidence(
                ie.planner_payload(), fallback_visibility=ie.visibility
            )
            if not grounded.photographable:
                junk_filtered += 1
                if ie.character_media is not None:
                    assert CharacterMediaFactBinder._contracts(evidence=ie, recipient_scoped=False) == ()
                continue
            valid_checked += 1
            enriched = enrich_hollow_image_evidence(
                ie.planner_payload(), fallback_visibility=ie.visibility
            )
            assert enriched.get("environment") is not None or enriched.get("objects")
            if ie.character_media is not None:
                contracts = CharacterMediaFactBinder._contracts(
                    evidence=ie, recipient_scoped=False
                )
                assert any("character_rear_camera" in modes for _k, modes, _v in contracts)
        assert valid_checked >= 7
        assert junk_filtered >= 1

        # C. B46/S9 Photo Reaction Aftermath on real MediaDeliveryShared records
        deliveries = []
        committed_refs = []
        events_by_id = {}
        for eid, etype, lt, phash, pj in cur.execute(
            "SELECT json_extract(event_json, '$.event_id'),"
            "       json_extract(event_json, '$.event_type'),"
            "       json_extract(event_json, '$.logical_time'),"
            "       json_extract(event_json, '$.payload_hash'),"
            "       json_extract(event_json, '$.payload_json') "
            "FROM world_v2_events "
            "WHERE json_extract(event_json, '$.event_type') IN ('MediaDeliveryShared', 'ObservationRecorded') "
            "ORDER BY ledger_sequence ASC"
        ):
            dt = datetime.fromisoformat(lt.replace("Z", "+00:00"))
            committed_refs.append(
                SimpleNamespace(event_id=eid, event_type=etype, logical_time=dt, payload_hash=phash)
            )
            ev = SimpleNamespace(
                event_id=eid,
                event_type=etype,
                logical_time=dt,
                payload_hash=phash,
                payload_json=pj,
                payload=lambda raw=pj: json.loads(raw),
            )
            events_by_id[eid] = (ev, SimpleNamespace())
            if etype == "MediaDeliveryShared":
                deliveries.append(MediaDeliverySharedPayload.model_validate_json(pj).delivery)
        assert len(deliveries) >= 6
        proj = SimpleNamespace(
            logical_time=datetime(2026, 11, 21, 12, 0, tzinfo=UTC),
            media_deliveries=tuple(deliveries),
            media_plans=(),
            media_opportunities=(),
            photo_candidates=(),
            committed_world_event_refs=tuple(committed_refs),
            message_observations=(),
        )
        aftermaths = compile_photo_delivery_reaction_aftermath(
            proj,
            logical_time=proj.logical_time,
            ledger=SimpleNamespace(lookup_event_commit=lambda ref: events_by_id.get(ref)),
            limit=6,
        )
        assert len(aftermaths) == 6
        replied_count = sum(1 for item in aftermaths if item.reaction_status == "replied")
        assert replied_count >= 5
        for item in aftermaths:
            assert item.source_refs
            line = format_photo_reaction_aftermath_line(item)
            assert "「" not in line and "」" not in line
    finally:
        conn.close()


def test_wave_c1_post_merge_seams_performance_language_and_photos_i_shared_reactions() -> None:
    """Verify M6 performance_language in _MediaSelectionPayload and verbatim reactions in _photos_i_shared_entry."""
    from companion_daemon.world_v2.character_interior.structured_role import _MediaSelectionPayload
    from companion_daemon.world_v2.character_interior.snapshot_compiler import _photos_i_shared_entry

    accepted = _MediaSelectionPayload(
        decision="select",
        selected_token="tok:cand:1",
        performance_language={"authenticity": "casual_lived", "display_strategy": "avoiding_lens"},
    )
    assert accepted.performance_language == {
        "authenticity": "casual_lived",
        "display_strategy": "avoiding_lens",
    }
    with pytest.raises(ValueError):
        _MediaSelectionPayload(
            decision="no_op",
            performance_language={"authenticity": "casual_lived"},
        )

    entry = _photos_i_shared_entry(
        {
            "source_ref": "event:media:delivery:1",
            "value": {
                "delivery_id": "del:1",
                "shared_at": "2026-11-21T10:00:00+00:00",
                "family": "character_media",
                "kind": "candid_partial",
                "privacy_layer": "ordinary",
                "about": "教室后排随手拍",
                "he_spoke_after": True,
            }
        },
        logical_time=datetime(2026, 11, 21, 10, 15, tzinfo=UTC),
        delivered_dialogue=[
            {
                "speaker": "counterpart",
                "occurred_at": "2026-11-21T10:03:00+00:00",
                "text": "这个角度拍得挺有氛围感的",
            }
        ],
    )
    assert entry is not None
    assert entry.get("reaction_excerpts") == ["这个角度拍得挺有氛围感的"]
    assert "这个角度拍得挺有氛围感的" in str(entry.get("line") or "")
    assert "「" not in str(entry.get("line") or "")

