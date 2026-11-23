from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import json

import pytest

from companion_daemon.world_v2.background_context_profile import (
    background_context_profile_for_purpose,
    slice_background_inner_life_snapshot,
)
from companion_daemon.world_v2.character_interior.contracts import (
    FACET_NAMES,
    InnerLifeSnapshot,
    _InteriorBinding,
    _InteriorCapabilityManifest,
    _InteriorContextView,
    _InteriorFacet,
    _InteriorSourceInventoryItem,
    _canonical_json,
    _digest,
)
from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
    _WorldStimulusAppraisalResult,
)
from companion_daemon.world_v2.context_resolver import query_from_projection
from companion_daemon.world_v2.event_identity import domain_idempotency_key
from companion_daemon.world_v2.ledger import WorldLedger
from companion_daemon.world_v2.ledger_context_resolver import (
    context_capsule_compiler_from_ledger,
)
from companion_daemon.world_v2.recall_attention import build_automatic_recall_request
from companion_daemon.world_v2.recall_audit import CharacterRecallRequest
from companion_daemon.world_v2.recall_index import (
    FeatureHashRecallEmbedding,
    InMemoryRecallIndex,
    RecallCursor,
    RecallDocument,
    RecallSourceBinding,
)
from companion_daemon.world_v2.recall_runtime import (
    RecallCoordinator,
    extract_saturated_recent_dialogue_tokens,
    is_low_info_automatic_recall_utterance,
    verify_trusted_recall_trace,
)
from companion_daemon.world_v2.schemas import Observation, ProjectionCursor, WorldEvent

NOW = datetime(2026, 11, 23, 12, 0, tzinfo=UTC)


def _doc(
    *,
    doc_id: str,
    text: str,
    source_slice: str = "relevant_facts",
    memory_kind: str = "semantic",
    authority: str = "world_fact",
    epistemic_scope: str | None = None,
    speaker_ref: str | None = None,
    source_item_ref: str | None = None,
    occurred_from: datetime = NOW - timedelta(days=2),
    rev: int = 2,
) -> RecallDocument:
    ref = f"event:test:{doc_id}"
    h = hashlib.sha256(f"{doc_id}:{text}".encode("utf-8")).hexdigest()
    subject_refs = (
        ("agent:companion", "user:primary")
        if source_slice == "recent_dialogue"
        else ("user:primary",)
    )
    return RecallDocument(
        document_id=doc_id,
        memory_kind=memory_kind,  # type: ignore[arg-type]
        source_item_ref=source_item_ref or doc_id,
        source_slice=source_slice,  # type: ignore[arg-type]
        source_refs=(ref,),
        source_bindings=(
            RecallSourceBinding(
                source_kind="committed_event",
                authority_type=(
                    "ObservationRecorded"
                    if source_slice == "recent_dialogue"
                    else "FactCommitted"
                ),
                ref=ref,
                source_world_revision=rev,
                immutable_hash=h,
            ),
        ),
        source_world_revision=rev,
        text=text,
        actor_ref="agent:companion",
        subject_refs=subject_refs,
        occurred_from=occurred_from,
        privacy_class="personal",
        authority=authority,  # type: ignore[arg-type]
        epistemic_scope=epistemic_scope,  # type: ignore[arg-type]
        speaker_ref=speaker_ref,
    )


def _world_started(world_id: str) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:world-started",
        world_id=world_id,
        event_type="WorldStarted",
        logical_time=NOW,
        created_at=NOW,
        actor="system:bootstrap",
        source="world-v2:test",
        trace_id="trace:boot",
        causation_id="event:world-started",
        correlation_id="corr:boot",
        idempotency_key=f"idem:{world_id}:boot",
        payload={},
    )


def _msg_event(
    world_id: str,
    index: int,
    text: str,
    *,
    received_at: datetime,
    actor: str = "user:primary",
) -> WorldEvent:
    payload_hash = "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()
    obs = Observation(
        schema_version="world-v2.1",
        observation_id=f"observation:message:{index}",
        world_id=world_id,
        logical_time=NOW,
        created_at=received_at,
        trace_id=f"trace:msg:{index}",
        causation_id=f"platform:msg:{index}",
        correlation_id="conversation:wave4",
        source="platform:test",
        source_event_id=f"message:{index}",
        actor=actor,
        channel="qq_c2c",
        payload_ref=f"payload:msg:{index}",
        payload_hash=payload_hash,
        text=text,
        received_at=received_at,
    )
    payload = obs.model_dump(mode="json")
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=f"event:message:{index}",
        world_id=world_id,
        event_type="ObservationRecorded",
        logical_time=NOW,
        created_at=received_at,
        actor=obs.actor,
        source=obs.source,
        trace_id=obs.trace_id,
        causation_id=obs.causation_id,
        correlation_id=obs.correlation_id,
        idempotency_key=domain_idempotency_key(
            event_type="ObservationRecorded",
            world_id=world_id,
            payload=payload,
        )
        or f"idem:{world_id}:msg:{index}",
        payload=payload,
    )


class _CountingEmbedding:
    """Deterministic semantic embedding that counts calls and maps topics to orthogonal axes."""

    version = "wave4-topic-embedding.1"
    dimensions = 4
    dense_match_threshold_bp = 4500

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []

    def _vec(self, text: str) -> tuple[float, ...]:
        dental = 1.0 if any(k in text for k in ("根管", "牙科", "牙疼", "复诊")) else 0.0
        hotpot = 1.0 if any(k in text for k in ("火锅", "毛肚", "牛油")) else 0.0
        book = 1.0 if any(k in text for k in ("旧书摊", "书摊", "画册", "上海")) else 0.0
        base = 0.05
        return (dental, hotpot, book, base)

    def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        self.calls.append(tuple(texts))
        return tuple(self._vec(t) for t in texts)


class _NoopModel:
    model = "deepseek-chat"
    supports_required_tool_choice = True
    supports_strict_tool_choice = True

    async def complete(self, messages, *, temperature: float = 0.8) -> str:  # type: ignore[no-untyped-def]
        return "{}"


def _stub_snapshot(
    *,
    logical_time: datetime = NOW,
    source_refs: tuple[str, ...] = ("core:companion",),
) -> InnerLifeSnapshot:
    core = {"text": "沈知栀，杭州平面设计师", "source_ref": "core:companion"}
    materials = {"stable_self": [core]}
    inv = tuple(
        _InteriorSourceInventoryItem(
            source_ref=ref,
            scope="stable_self",
            content_hash=_digest({"ref": ref}),
        )
        for ref in source_refs
    )
    return InnerLifeSnapshot.create(
        availability="available",
        world_id="world:wave4:test",
        actor_ref="agent:companion",
        cursor=ProjectionCursor(world_revision=1, deliberation_revision=1, ledger_sequence=1),
        logical_time=logical_time,
        situation=_InteriorContextView(
            availability="available",
            payload_json=_canonical_json({"activity": "在书桌边歇着"}),
            source_refs=("core:companion",),
            content_hash=_digest({"activity": "在书桌边歇着"}),
        ),
        continuity=_InteriorContextView(
            availability="available",
            payload_json=_canonical_json({"summary": "日常"}),
            source_refs=("core:companion",),
            content_hash=_digest({"summary": "日常"}),
        ),
        facet_views=tuple(
            _InteriorFacet(
                name=name,
                availability="available",
                payload_json=_canonical_json({"summary": name}),
                source_refs=("core:companion",),
                content_hash=_digest({"summary": name}),
            )
            for name in FACET_NAMES
        ),
        materials=materials,
        source_refs=source_refs,
        source_inventory=inv,
        viewer_scope=_InteriorBinding.available("character_interior:agent:companion"),
        privacy_scope=_InteriorBinding.available("private"),
        capability_scope=_InteriorBinding.available("character_interior"),
        context_compiler=_InteriorBinding.available("test-context-compiler.1"),
        snapshot_compiler=_InteriorBinding.available("test-snapshot-compiler.1"),
        truncation=_InteriorBinding.available({"truncated": False}),
    )


# ---------------------------------------------------------------------------
# 1. Short / Low-Info Utterance Automatic Prefetch Gate
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "utterance",
    [
        "知道啦",
        "你在干啥呢",
        "嗯哼",
        "晚安",
        "早安",
        "嗯",
        "好的",
        "好吧",
        "哈哈",
        "哈哈哈哈哈",
        "在吗",
        "干嘛呢",
        "没事",
        "行吧",
        "收到",
        "OK",
        "OK! 😊",
        "知道啦！",
        "晚安💤",
        "好的，知道啦",
        "在吗？干嘛呢",
        "[CQ:face,id=178]",
        "   ",
        "😂😂😂",
    ],
)
def test_low_info_gate_detects_short_generic_social_utterances(utterance: str) -> None:
    assert is_low_info_automatic_recall_utterance(utterance) is True


@pytest.mark.parametrize(
    "utterance",
    [
        "我突然好想吃火锅",
        "去上海逛旧书摊",
        "上海旧书摊",
        "根管治疗怎么样了",
        "成都牙科医院",
        "凤凰单丛",
        "桂花糕",
        "吃火锅",
        "牙疼",
        "嗯，我突然好想吃火锅",
        "好的，上海旧书摊还在吗",
    ],
)
def test_low_info_gate_preserves_concrete_topic_and_entity_anchors(utterance: str) -> None:
    assert is_low_info_automatic_recall_utterance(utterance) is False


@pytest.mark.asyncio
async def test_low_info_utterances_skip_automatic_prefetch_while_concrete_queries_and_explicit_recall_work() -> None:
    cursor = RecallCursor(world_revision=3, deliberation_revision=1, ledger_sequence=5)
    docs = (
        _doc(doc_id="fact:hotpot", text="他冬天最喜欢去吃成都牛油火锅和毛肚。"),
        _doc(doc_id="fact:bookstall", text="上次去上海逛旧书摊淘到了一本老画册。"),
        _doc(doc_id="fact:dental", text="他在成都牙科医院预约了根管治疗复诊。"),
    )
    embedding = _CountingEmbedding()
    index = InMemoryRecallIndex(embedding=FeatureHashRecallEmbedding())
    index.rebuild(cursor=cursor, documents=docs)
    coordinator = RecallCoordinator.from_built_index(
        index=index,
        cursor=cursor,
        actor_ref="agent:companion",
        subject_refs=("agent:companion", "user:primary"),
        logical_time=NOW,
        semantic_embedding=embedding,
    )

    try:
        # Low-info utterances (both bare and wrapped with recent_dialogue context) skip automatic prefetch cleanly (0 hits, 0 embedding calls)
        for idx, low_info in enumerate(("知道啦", "你在干啥呢", "嗯哼", "晚安")):
            auto_req = build_automatic_recall_request(
                observation_text=low_info,
                recent_dialogue_values=(
                    {"speaker": "counterpart", "text": "我去成都牙科医院做了根管治疗"},
                    {"speaker": "companion", "text": "根管治疗完好好休息"},
                ),
            )
            direct_trace = coordinator.prefetch(
                expected_cursor=cursor,
                query_text=auto_req.query_text,
                lexical_text=auto_req.lexical_text,
                accessibility_seed=f"seed:low:{idx}",
                trigger_ref=f"trigger:low:{idx}",
            )
            assert verify_trusted_recall_trace(direct_trace).hits == ()

            token = coordinator.schedule_prefetch(
                expected_cursor=cursor,
                query_text=auto_req.query_text,
                lexical_text=auto_req.lexical_text,
                accessibility_seed=f"seed:sched-low:{idx}",
                trigger_ref=f"trigger:sched-low:{idx}",
            )
            scheduled_trace = await coordinator.await_scheduled_prefetch(
                expected_cursor=cursor,
                trigger_ref=f"trigger:sched-low:{idx}",
                job_token=token,
            )
            assert scheduled_trace is not None
            assert verify_trusted_recall_trace(scheduled_trace).hits == ()

        assert embedding.calls == []

        # Concrete queries still trigger automatic prefetch cleanly
        for idx, (query, expected_doc_id) in enumerate(
            (
                ("我突然好想吃火锅", "fact:hotpot"),
                ("上海旧书摊", "fact:bookstall"),
                ("成都牙科医院", "fact:dental"),
            )
        ):
            trace = coordinator.prefetch(
                expected_cursor=cursor,
                query_text=query,
                lexical_text=query,
                accessibility_seed=f"seed:concrete:{idx}",
                trigger_ref=f"trigger:concrete:{idx}",
            )
            hit_ids = [hit.document.document_id for hit in verify_trusted_recall_trace(trace).hits]
            assert expected_doc_id in hit_ids

        # Explicit recall tool (automatic_attention=False) stays 100% enabled and unblocked
        assert coordinator.is_available(cursor, trigger_ref="trigger:low:0") is True
        explicit_trace = coordinator.recall(
            request=CharacterRecallRequest(query_text="火锅"),
            accessibility_seed="seed:explicit",
            expected_cursor=cursor,
            trigger_ref="trigger:low:0",
        )
        explicit_ids = [hit.document.document_id for hit in verify_trusted_recall_trace(explicit_trace).hits]
        assert "fact:hotpot" in explicit_ids
    finally:
        coordinator.close()


def test_ledger_context_resolver_skips_schedule_prefetch_for_low_info_and_keeps_explicit_recall_available() -> None:
    world_id = "world:wave4:resolver-gate"
    ledger = WorldLedger.in_memory(world_id=world_id)
    low_msg = _msg_event(world_id, 1, "你在干啥呢", received_at=NOW - timedelta(minutes=2))
    concrete_msg = _msg_event(world_id, 2, "我突然好想吃火锅", received_at=NOW)
    ledger.commit(
        [_world_started(world_id), low_msg],
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )

    coordinator = RecallCoordinator(
        index=InMemoryRecallIndex(embedding=FeatureHashRecallEmbedding())
    )
    try:
        compiler = context_capsule_compiler_from_ledger(
            ledger=ledger,
            recall_coordinator=coordinator,
        )
        proj1 = ledger.project()
        compiler.compile(
            query_from_projection(
                proj1,
                actor_ref="actor:companion",
                trigger_ref=low_msg.event_id,
            )
        )
        cursor1 = RecallCursor(
            world_revision=proj1.world_revision,
            deliberation_revision=proj1.deliberation_revision,
            ledger_sequence=proj1.ledger_sequence,
        )
        # Explicit recall MUST remain available, while automatic prefetch was cleanly skipped
        assert coordinator.is_available(cursor1, trigger_ref=low_msg.event_id) is True
        assert (
            coordinator.scheduled_prefetch_token(
                expected_cursor=cursor1,
                trigger_ref=low_msg.event_id,
            )
            is None
        )

        # Concrete follow-up message schedules prefetch normally
        ledger.commit(
            [concrete_msg],
            expected_world_revision=proj1.world_revision,
            expected_deliberation_revision=proj1.deliberation_revision,
        )
        proj2 = ledger.project()
        compiler.compile(
            query_from_projection(
                proj2,
                actor_ref="actor:companion",
                trigger_ref=concrete_msg.event_id,
            )
        )
        cursor2 = RecallCursor(
            world_revision=proj2.world_revision,
            deliberation_revision=proj2.deliberation_revision,
            ledger_sequence=proj2.ledger_sequence,
        )
        assert coordinator.is_available(cursor2, trigger_ref=concrete_msg.event_id) is True
        assert (
            coordinator.scheduled_prefetch_token(
                expected_cursor=cursor2,
                trigger_ref=concrete_msg.event_id,
            )
            is not None
        )
    finally:
        coordinator.close()


# ---------------------------------------------------------------------------
# 2. Recent-Dialogue Active Masking / Topic-Echo Decay on Automatic Prefetch
# ---------------------------------------------------------------------------


def test_active_masking_drops_saturated_echo_on_topic_pivot_preserves_explicit_reraise_and_never_masks_tool_recall() -> None:
    recent_turns = (
        "我昨天去成都牙科医院做了根管治疗，麻药退了牙疼得要命",
        "根管治疗后这几天别吃硬的，注意按时去牙科医院复诊",
        "医生说下周还要再去成都牙科医院做一次根管治疗封药",
        "那你复诊前记得少熬夜，别让根管治疗那颗牙又肿起来",
    )

    # Saturated tokens extracted when pivoting to hotpot exclude hotpot tokens and include root-canal/dental tokens
    masked_on_pivot = extract_saturated_recent_dialogue_tokens(
        recent_dialogue_turns=recent_turns,
        current_utterance="我突然好想吃火锅",
    )
    assert "根管" in masked_on_pivot
    assert "治疗" in masked_on_pivot
    assert "牙科" in masked_on_pivot
    assert "火锅" not in masked_on_pivot

    # When user explicitly re-raises root canal, those tokens are removed from the mask
    masked_on_reraise = extract_saturated_recent_dialogue_tokens(
        recent_dialogue_turns=recent_turns,
        current_utterance="根管治疗怎么样了",
    )
    assert "根管" not in masked_on_reraise
    assert "治疗" not in masked_on_reraise

    cursor = RecallCursor(world_revision=4, deliberation_revision=1, ledger_sequence=9)
    docs = (
        _doc(
            doc_id="fact:dental:1",
            text="他在成都牙科医院做根管治疗，医生嘱咐按时复诊。",
        ),
        _doc(
            doc_id="fact:dental:2",
            text="上次聊起根管治疗和牙科医院麻药退后特别酸胀。",
        ),
        _doc(
            doc_id="fact:hotpot",
            text="冬天最想约朋友吃一顿热乎乎的牛油火锅涮毛肚。",
        ),
        _doc(
            doc_id="fact:bridge",
            text="之前在成都吃牛油火锅那天刚好路过一家牙科医院。",
        ),
    )
    embedding = _CountingEmbedding()
    index = InMemoryRecallIndex(embedding=FeatureHashRecallEmbedding())
    index.rebuild(cursor=cursor, documents=docs)
    coordinator = RecallCoordinator.from_built_index(
        index=index,
        cursor=cursor,
        actor_ref="agent:companion",
        subject_refs=("agent:companion", "user:primary"),
        logical_time=NOW,
        semantic_embedding=embedding,
    )

    try:
        # 1) Topic pivot with recent_dialogue packed into query_text (which would otherwise pull dental docs via dense vector!)
        pivot_req = build_automatic_recall_request(
            observation_text="我突然好想吃火锅",
            recent_dialogue_values=tuple(
                {"speaker": "counterpart" if i % 2 == 0 else "companion", "text": text}
                for i, text in enumerate(recent_turns)
            ),
        )
        pivot_trace = coordinator.prefetch(
            expected_cursor=cursor,
            query_text=pivot_req.query_text,
            lexical_text=pivot_req.lexical_text,
            accessibility_seed="seed:pivot",
            trigger_ref="trigger:pivot",
            recent_dialogue_texts=recent_turns,
        )
        pivot_hit_ids = [hit.document.document_id for hit in verify_trusted_recall_trace(pivot_trace).hits]
        assert "fact:dental:1" not in pivot_hit_ids
        assert "fact:dental:2" not in pivot_hit_ids
        assert "fact:hotpot" in pivot_hit_ids

        # Also works when recent_dialogue_texts is NOT explicitly passed (parses `最近对话：` from query_text)
        pivot_trace_parsed = coordinator.prefetch(
            expected_cursor=cursor,
            query_text=pivot_req.query_text,
            lexical_text=pivot_req.lexical_text,
            accessibility_seed="seed:pivot-parsed",
            trigger_ref="trigger:pivot-parsed",
        )
        parsed_hit_ids = [
            hit.document.document_id for hit in verify_trusted_recall_trace(pivot_trace_parsed).hits
        ]
        assert "fact:dental:1" not in parsed_hit_ids
        assert "fact:dental:2" not in parsed_hit_ids
        assert "fact:hotpot" in parsed_hit_ids

        # 2) Explicit re-raise of the old topic preserves dental hits
        reraise_req = build_automatic_recall_request(
            observation_text="根管治疗怎么样了",
            recent_dialogue_values=tuple(
                {"speaker": "counterpart" if i % 2 == 0 else "companion", "text": text}
                for i, text in enumerate(recent_turns)
            ),
        )
        reraise_trace = coordinator.prefetch(
            expected_cursor=cursor,
            query_text=reraise_req.query_text,
            lexical_text=reraise_req.lexical_text,
            accessibility_seed="seed:reraise",
            trigger_ref="trigger:reraise",
            recent_dialogue_texts=recent_turns,
        )
        reraise_hit_ids = [
            hit.document.document_id for hit in verify_trusted_recall_trace(reraise_trace).hits
        ]
        assert any(doc_id.startswith("fact:dental:") for doc_id in reraise_hit_ids)

        # 3) Explicit recall tool (automatic_attention=False) is 100% unmasked even when querying dental docs
        explicit_trace = coordinator.recall(
            request=CharacterRecallRequest(query_text="成都牙科医院 根管治疗"),
            accessibility_seed="seed:explicit-dental",
            expected_cursor=cursor,
            trigger_ref="trigger:pivot",
        )
        explicit_hit_ids = [
            hit.document.document_id for hit in verify_trusted_recall_trace(explicit_trace).hits
        ]
        assert "fact:dental:1" in explicit_hit_ids
    finally:
        coordinator.close()


@pytest.mark.asyncio
async def test_active_masking_works_via_schedule_prefetch_and_snapshot_dialogue_fallback() -> None:
    cursor = RecallCursor(world_revision=5, deliberation_revision=1, ledger_sequence=12)
    docs = (
        _doc(
            doc_id="dlg:1",
            text="我昨天去成都牙科医院做了根管治疗",
            source_slice="recent_dialogue",
            memory_kind="episodic",
            authority="dialogue_record",
            epistemic_scope="counterpart_report_only",
            speaker_ref="user:primary",
            occurred_from=NOW - timedelta(minutes=20),
        ),
        _doc(
            doc_id="dlg:2",
            text="根管治疗后这几天去牙科医院复诊要小心",
            source_slice="recent_dialogue",
            memory_kind="episodic",
            authority="dialogue_record",
            epistemic_scope="companion_expression_record",
            speaker_ref="agent:companion",
            occurred_from=NOW - timedelta(minutes=15),
        ),
        _doc(
            doc_id="fact:dental:echo",
            text="成都牙科医院根管治疗后不能咬硬物。",
            occurred_from=NOW - timedelta(days=3),
        ),
        _doc(
            doc_id="fact:bookstall:fresh",
            text="上海旧书摊里翻到一本八十年代老建筑画册。",
            occurred_from=NOW - timedelta(days=4),
        ),
    )
    embedding = _CountingEmbedding()
    index = InMemoryRecallIndex(embedding=FeatureHashRecallEmbedding())
    index.rebuild(cursor=cursor, documents=docs)
    coordinator = RecallCoordinator.from_built_index(
        index=index,
        cursor=cursor,
        actor_ref="agent:companion",
        subject_refs=("agent:companion", "user:primary"),
        logical_time=NOW,
        semantic_embedding=embedding,
    )
    try:
        token = coordinator.schedule_prefetch(
            expected_cursor=cursor,
            query_text="用户刚说：去上海逛旧书摊\n当前感受：curiosity:5000",
            lexical_text="去上海逛旧书摊",
            accessibility_seed="seed:sched-mask",
            trigger_ref="trigger:sched-mask",
        )
        trace = await coordinator.await_scheduled_prefetch(
            expected_cursor=cursor,
            trigger_ref="trigger:sched-mask",
            job_token=token,
        )
        assert trace is not None
        hit_ids = [hit.document.document_id for hit in verify_trusted_recall_trace(trace).hits]
        assert "fact:dental:echo" not in hit_ids
        assert "fact:bookstall:fresh" in hit_ids
    finally:
        coordinator.close()


# ---------------------------------------------------------------------------
# 3. external_perception_attention Depth-of-Field Single-Place Quiet Memory
# ---------------------------------------------------------------------------


def test_external_perception_attention_profile_single_place_quiet_memory_and_dedup() -> None:
    profile = background_context_profile_for_purpose("external_perception_attention")
    assert profile.profile_id == "external_perception_attention"

    # Keeps her own context + quiet counterpart continuity (zero amnesia)
    assert profile.snapshot_material_keys == (
        "stable_self",
        "situation",
        "current_activities",
        "recently_ended_activities",
        "affect",
        "relationship",
        "relevant_facts",
        "memory_understandings",
    )
    assert dict(profile.snapshot_material_limits) == {
        "relevant_facts": 6,
        "memory_understandings": 6,
    }

    # Drops verbatim chat-exam & multi-echo slices
    for removed in (
        "perception",
        "recent_dialogue",
        "since_he_last_spoke",
        "private_impressions",
        "moments_i_can_share",
        "photos_i_shared",
        "interaction_acts",
    ):
        assert removed not in profile.snapshot_material_keys

    # Other interaction_background purposes keep their full context intact
    for other_purpose in ("media_selection", "qq_attachment_perception", "expression_reconsideration"):
        other = background_context_profile_for_purpose(other_purpose)
        assert other.profile_id == "interaction_background"
        assert "recent_dialogue" in other.snapshot_material_keys
        assert "perception" in other.snapshot_material_keys

    # Cross-slice single-place dedup drops overlapping memory_understandings against relevant_facts
    snapshot = {
        "materials": {
            "stable_self": [{"text": "沈知栀，喜欢老电影和独立书店", "source_ref": "core:companion"}],
            "relationship": [{"subject_ref": "user:primary", "stage": "friend", "source_ref": "rel:1"}],
            "affect": [{"summary": "今晚挺松快", "source_ref": "aff:1"}],
            "relevant_facts": [
                {
                    "text": "他最近在成都华西牙科医院做根管治疗，预约了下周复诊。",
                    "subject_ref": "user:primary",
                    "source_ref": "fact:dental",
                },
                {
                    "text": "他在写一个长期个人软件项目，经常深夜调代码。",
                    "subject_ref": "user:primary",
                    "source_ref": "fact:project",
                },
            ],
            "memory_understandings": [
                {
                    "facet": "prospective_concern",
                    "summary": "他去成都牙科医院做根管治疗，下周还得去复诊。",
                    "source_ref": "mu:dental-echo",
                },
                {
                    "facet": "shared_wishlist",
                    "summary": "以后有机会想一起去上海法租界逛旧书摊、喝手冲咖啡。",
                    "source_ref": "mu:bookstall",
                },
                {
                    "facet": "personal_taste",
                    "summary": "平时偏爱胶片色调和安静的雨夜爵士乐。",
                    "source_ref": "mu:taste",
                },
            ],
            "recent_dialogue": [{"speaker": "counterpart", "text": "根管治疗好疼", "source_ref": "dlg:1"}],
            "since_he_last_spoke": [{"text": "距离上次聊天2小时", "source_ref": "since:1"}],
            "private_impressions": [{"summary": "觉得他做根管治疗挺能忍的", "source_ref": "imp:1"}],
            "moments_i_can_share": [{"text": "今天画完一张海报", "source_ref": "mom:1"}],
            "photos_i_shared": [{"text": "上次发的咖啡照片", "source_ref": "photo:1"}],
            "interaction_acts": [{"text": "昨晚道了晚安", "source_ref": "act:1"}],
            "perception": [{"subjective_summary": "之前刷到的旧视频", "source_ref": "perc:old"}],
        },
        "source_refs": [
            "core:companion",
            "rel:1",
            "aff:1",
            "fact:dental",
            "fact:project",
            "mu:dental-echo",
            "mu:bookstall",
            "mu:taste",
            "dlg:1",
            "since:1",
            "imp:1",
            "mom:1",
            "photo:1",
            "act:1",
            "perc:old",
        ],
        "source_inventory": [
            {"source_ref": ref, "scope": "test", "privacy_class": "personal"}
            for ref in (
                "core:companion",
                "rel:1",
                "aff:1",
                "fact:dental",
                "fact:project",
                "mu:dental-echo",
                "mu:bookstall",
                "mu:taste",
                "dlg:1",
                "since:1",
                "imp:1",
                "mom:1",
                "photo:1",
                "act:1",
                "perc:old",
            )
        ],
    }

    sliced = slice_background_inner_life_snapshot(snapshot, profile)
    mats = sliced["materials"]

    # Zero amnesia: quiet counterpart continuity stays in ONE place
    assert "relationship" in mats
    assert "relevant_facts" in mats
    assert [item["source_ref"] for item in mats["relevant_facts"]] == ["fact:dental", "fact:project"]

    # Multi-echo slices removed
    for removed in (
        "recent_dialogue",
        "since_he_last_spoke",
        "private_impressions",
        "moments_i_can_share",
        "photos_i_shared",
        "interaction_acts",
        "perception",
    ):
        assert removed not in mats

    # Overlapping root-canal echo dropped from memory_understandings; distinct understandings kept!
    kept_mu_refs = [item["source_ref"] for item in mats["memory_understandings"]]
    assert "mu:dental-echo" not in kept_mu_refs
    assert kept_mu_refs == ["mu:bookstall", "mu:taste"]
    assert "mu:dental-echo" not in sliced["source_refs"]
    assert all(item["source_ref"] != "mu:dental-echo" for item in sliced["source_inventory"])


def test_external_perception_attention_dedup_runs_before_limit_and_avoids_over_dedup() -> None:
    profile = background_context_profile_for_purpose("external_perception_attention")
    snapshot = {
        "materials": {
            "relevant_facts": {
                "items": [
                    {
                        "text": "他最近在成都华西牙科医院做根管治疗，预约了下周复诊。",
                        "source_ref": "fact:dental",
                    }
                ]
            },
            "memory_understandings": {
                "items": [
                    {"summary": "他去成都牙科医院做根管治疗后很疼。", "source_ref": "mu:dup:1"},
                    {"summary": "下周复诊成都华西牙科医院的根管治疗。", "source_ref": "mu:dup:2"},
                    {"summary": "他在成都长大，爱吃微辣干锅。", "source_ref": "mu:distinct:1"},
                    {"summary": "周末爱去植物园拍胶片银杏。", "source_ref": "mu:distinct:2"},
                    {"summary": "晚上喜欢听独立摇滚黑胶。", "source_ref": "mu:distinct:3"},
                    {"summary": "想一起去上海法租界逛旧书摊。", "source_ref": "mu:distinct:4"},
                    {"summary": "偏爱浅烘耶加雪菲手冲咖啡。", "source_ref": "mu:distinct:5"},
                    {"summary": "平时随身带一本素描本画街景。", "source_ref": "mu:distinct:6"},
                    {"summary": "第七条超出上限会被截断。", "source_ref": "mu:distinct:7"},
                ]
            },
        },
        "source_refs": [
            "fact:dental",
            "mu:dup:1",
            "mu:dup:2",
            *(f"mu:distinct:{i}" for i in range(1, 8)),
        ],
    }
    sliced = slice_background_inner_life_snapshot(snapshot, profile)
    mu_items = sliced["materials"]["memory_understandings"]["items"]
    kept_refs = [item["source_ref"] for item in mu_items]
    # 2 echoes dropped BEFORE applying the 6-item cap, so all 6 distinct understandings survive;
    # mu:distinct:1 shares only "成都" (1 bigram < 3) so it is NOT over-deduplicated!
    assert kept_refs == [f"mu:distinct:{i}" for i in range(1, 7)]
    assert "mu:dup:1" not in sliced["source_refs"]
    assert "mu:dup:2" not in sliced["source_refs"]


def test_external_perception_and_world_stimulus_appraisal_instruction_framing_and_schema() -> None:
    faculty = StructuredCharacterRoleFaculty(model=_NoopModel(), model_id="deepseek-chat")

    # 1. external_perception_attention: first-hand feeling + optional unforced outreach_urge
    ext_cap = {"deployment_mode": "live", "candidates": []}
    ext_req = _InteriorRoleRequest(
        inner_turn_id="turn:ext:wave4",
        phase="consider",
        subject_ref="opp:ext:wave4",
        trigger_ref="attempt:ext:wave4",
        purpose="external_perception_attention",
        context_note="ext",
        subject_source_refs=("core:companion",),
        capability_manifest=_InteriorCapabilityManifest(
            capability_ref="cap:ext:wave4",
            capability_kind="external_perception_attention",
            payload_json=_canonical_json(ext_cap),
            payload_hash="sha256:" + _digest(ext_cap),
            source_refs=("core:companion",),
        ),
        snapshot=_stub_snapshot(),
    )
    ext_msgs, _, _ = faculty._prepare_request(ext_req, contract=faculty._resolve_contract(ext_req))
    ext_user = json.loads(ext_msgs[1]["content"])
    ext_inst = ext_user["purpose_instruction"]
    ext_schema = ext_user["purpose_contract"]["payload_schema"]
    assert "第一手" in ext_inst
    assert "不需要把它硬扯到对方过去的某个话题" in ext_inst
    assert "不必刻意克制" in ext_inst
    assert "first-hand" in ext_schema["selections"][0]["subjective_summary"]
    assert "does not require tying" in ext_schema["outreach_urge"]

    # 2. world_stimulus_appraisal: Stage-1 raw first-moment impact framing + identical schema compatibility
    wsa_cap = {
        "contract": "character-interior-world-stimulus-capability.1",
        "process_kind": "settled_world_appraisal",
        "stimulus_kind": "settled_world_occurrence",
        "source_event": {"event_id": "event:occ:wave4", "event_type": "WorldOccurrenceSettled"},
        "result_choices": ["no_change", "activate"],
        "relationship_subject_refs": ["user:primary"],
        "active_affect_heads": [],
        "affect_target_lower_bounds": {"bounds": []},
    }
    wsa_req = _InteriorRoleRequest(
        inner_turn_id="turn:wsa:wave4",
        phase="experience",
        subject_ref="opp:wsa:wave4",
        trigger_ref="event:occ:wave4",
        purpose="world_stimulus_appraisal",
        context_note="wsa",
        subject_source_refs=("event:occ:wave4",),
        capability_manifest=_InteriorCapabilityManifest(
            capability_ref="cap:wsa:wave4",
            capability_kind="world_stimulus_appraisal",
            payload_json=_canonical_json(wsa_cap),
            payload_hash="sha256:" + _digest(wsa_cap),
            source_refs=("event:occ:wave4",),
        ),
        snapshot=_stub_snapshot(source_refs=("core:companion", "event:occ:wave4")),
    )
    wsa_msgs, _, _ = faculty._prepare_request(wsa_req, contract=faculty._resolve_contract(wsa_req))
    wsa_sys = wsa_msgs[0]["content"]
    wsa_user = json.loads(wsa_msgs[1]["content"])
    wsa_inst = wsa_user["reflection_scope"]["instruction"]
    wsa_schema = wsa_user["purpose_contract"]["proposal_schema"]

    assert "第一秒" in wsa_inst
    assert "还没消化完" in wsa_inst
    assert "冷静复盘" in wsa_inst
    assert "第一秒" in wsa_sys
    assert "joy" in wsa_sys and "warmth" in wsa_sys and "0..10000" in wsa_sys
    assert "first-moment subjective impact" in wsa_schema["meaning_candidates"]

    # Replay / schema compatibility: both activate and no_change validate cleanly with identical fields
    activated = _WorldStimulusAppraisalResult.model_validate(
        {
            "proposal_type": "world_stimulus_appraisal_result",
            "decision": "activate",
            "brief_rationale": "刚听到这个消息心里咯噔一下，挺憋屈的。",
            "reflection_depth": "brief",
            "behavior_tendency": None,
            "stance": None,
            "display_strategy": None,
            "confidence": 7500,
            "meaning_candidates": [
                {"meaning": "怎么突然就换人了，心里一下子很委屈也很窝火", "confidence": 8000},
            ],
            "attribution": "situation",
            "severity": 6500,
            "expiry": "2026-11-24T12:00:00Z",
            "affect_transition": {
                "operation": "open",
                "component_targets": [
                    {"dimension": "hurt", "target_intensity_bp": 6200},
                ],
            },
        }
    )
    assert activated.decision == "activate"
    unchanged = _WorldStimulusAppraisalResult.model_validate(
        {
            "proposal_type": "world_stimulus_appraisal_result",
            "decision": "no_change",
            "brief_rationale": "小插曲没往心里去。",
            "reflection_depth": "brief",
            "behavior_tendency": None,
            "stance": None,
            "display_strategy": None,
            "confidence": 6000,
        }
    )
    assert unchanged.decision == "no_change"
