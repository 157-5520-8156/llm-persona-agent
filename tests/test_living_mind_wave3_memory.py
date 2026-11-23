from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import json
from types import SimpleNamespace

import pytest

from companion_daemon.world_v2.background_context_profile import (
    background_context_profile_for_purpose,
    slice_background_inner_life_snapshot,
)
from companion_daemon.world_v2.character_interior.contracts import (
    InnerDecision,
    _InstantPrivateSelf,
    _InteriorAuthorLineage,
    _PrivateSelfLineage,
)
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
    _memory_consolidation_provider_payload,
)
from companion_daemon.world_v2.context_capsule import FactRecallItem
from companion_daemon.world_v2.event_identity import domain_idempotency_key
from companion_daemon.world_v2.fact_events import FactChangedPayload, fact_mutation_hash
from companion_daemon.world_v2.ledger import WorldLedger
from companion_daemon.world_v2.life_content_store import SQLiteImmutableLifeContentStore
from companion_daemon.world_v2.memory_consolidation_contract import (
    CONTRACT,
    HOST_SOURCE_BINDING,
    UNDERSTANDING_CONTRACT,
    MemoryReviewBatch,
    capability_reading_map,
    expand_named_choices,
    expand_quote_handles,
    expand_understanding_dispositions,
    quote_handle_view,
    tool_contract,
    validate_payload,
)
from companion_daemon.world_v2.memory_consolidation_runtime import (
    UNDERSTANDING_INSTRUCTION,
    MemoryConsolidationRuntime,
)
from companion_daemon.world_v2.memory_events import (
    MemoryCandidateChangedPayload,
    memory_candidate_mutation_hash,
    memory_source_evidence,
)
from companion_daemon.world_v2.memory_reducers import MEMORY_POLICY_REFS
from companion_daemon.world_v2.memory_understanding import (
    MemoryUnderstandingReader,
    UnderstandingSnapshot,
    UnderstandingVersion,
    install_understanding_context,
)
from companion_daemon.world_v2.private_impression_events import (
    PRIVATE_IMPRESSION_USER_CHANNEL_AUTHORITY_LIMITED,
    private_impression_mutation_hash,
)
from companion_daemon.world_v2.recall_corpus import (
    RecallCorpusCompiler,
    RecallCorpusSources,
    required_recall_authority_refs,
)
from companion_daemon.world_v2.recall_index import (
    FeatureHashRecallEmbedding,
    InMemoryRecallIndex,
    RecallCursor,
    RecallQuery,
    recall_source_binding,
)
from companion_daemon.world_v2.recent_dialogue import (
    DialogueSourceClaim,
    RecentDialogueItem,
)
from companion_daemon.world_v2.schemas import (
    AppraisalHypothesis,
    AppraisalMeaningRef,
    AppraisalOrigin,
    AppraisalProjection,
    ClockObservation,
    CommittedWorldEventRef,
    EvidenceRef,
    FactAssertionBinding,
    FactOrigin,
    FactProjection,
    FactProposalProjection,
    FactProposedMutation,
    FactValues,
    MEMORY_SALIENCE_MATRIX_DIGEST,
    MemoryCandidateOrigin,
    MemoryCandidateProjection,
    MemoryCandidateProposedMutation,
    MemoryCandidateProposalProjection,
    MemoryCandidateValues,
    MemorySalienceVector,
    MemorySourceBinding,
    PrivateImpressionOrigin,
    PrivateImpressionProjection,
    WorldEvent,
    fact_conflict_key,
    fact_semantic_fingerprint,
    memory_candidate_semantic_fingerprint,
    memory_retrieval_strength_bp,
    memory_source_authority_id,
    memory_source_cluster_fingerprint,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger


UTC = timezone.utc
BASE_TIME = datetime(2026, 11, 21, 12, 0, tzinfo=UTC)
WORLD_ID = "world:wave3a-memory-test"
ACTOR_REF = "agent:companion"
COUNTERPART_REF = "user:geoff"


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _make_memory_candidate(
    candidate_id: str,
    *,
    source_kind: str = "fact",
    source_id: str = "fact:0",
    authority_event_ref: str = "event:fact:0",
    authority_world_revision: int = 2,
    authority_payload_hash: str | None = None,
    accepted_event_ref: str = "event:mc:open:0",
    opened_at: datetime = BASE_TIME - timedelta(days=2),
    updated_at: datetime = BASE_TIME - timedelta(days=2),
    review_due_at: datetime | None = BASE_TIME - timedelta(hours=1),
) -> MemoryCandidateProjection:
    payload_hash = authority_payload_hash or _sha256(authority_event_ref)
    source_values_hash = _sha256(f"values:{source_id}")
    binding = MemorySourceBinding(
        source_kind=source_kind,
        source_id=source_id,
        source_entity_revision=1,
        authority_event_ref=authority_event_ref,
        authority_world_revision=authority_world_revision,
        authority_payload_hash=payload_hash,
        source_values_hash=source_values_hash,
    )
    salience = MemorySalienceVector(
        autobiographical_relevance_bp=7000,
        relationship_relevance_bp=6500,
        emotional_residue_bp=6000,
        unfinished_business_bp=4000,
        recurrence_bp=5000,
        novelty_bp=5500,
        future_utility_bp=6000,
        world_continuity_bp=5000,
        matrix_version="memory-salience-matrix.1",
        matrix_digest=MEMORY_SALIENCE_MATRIX_DIGEST,
    )
    values = MemoryCandidateValues(
        cue_kind="relationship",
        summary_ref=f"summary:source:{authority_event_ref}",
        summary_payload_hash=payload_hash,
        source_bindings=(binding,),
        consumed_source_authority_ids=(memory_source_authority_id(binding),),
        retention_rationales=("relationship_continuity",),
        salience=salience,
        retrieval_strength_bp=memory_retrieval_strength_bp(salience),
        reinforcement_count=0,
        privacy_ceiling="private",
        status="active",
        reviewed_at=updated_at,
        review_due_at=review_due_at,
    )
    cluster_fp = memory_source_cluster_fingerprint(values=values, policy_refs=MEMORY_POLICY_REFS)
    return MemoryCandidateProjection(
        candidate_id=candidate_id,
        entity_revision=1,
        semantic_fingerprint=memory_candidate_semantic_fingerprint(
            values=values, policy_refs=MEMORY_POLICY_REFS
        ),
        source_cluster_fingerprint=cluster_fp,
        source_cluster_lineage=(cluster_fp,),
        values=values,
        origin=MemoryCandidateOrigin(
            change_id=f"change:{candidate_id}",
            transition_id=f"transition:{candidate_id}",
            policy_refs=MEMORY_POLICY_REFS,
            accepted_event_ref=accepted_event_ref,
        ),
        opened_at=opened_at,
        updated_at=updated_at,
    )


def _make_understanding_version(
    idx: int,
    *,
    facet: str,
    summary: str,
    selected_at: datetime,
    sources: tuple[MemoryCandidateProjection, ...] = (),
    context_source_refs: tuple[str, ...] = (),
    context_subject_refs: tuple[str, ...] = (),
    read_status: str = "active",
    receipt_ref: str | None = None,
) -> UnderstandingVersion:
    ref = receipt_ref or f"event:memory-review:completed:{idx:04d}"
    return UnderstandingVersion(
        version_ref=f"memory-understanding:v{idx:04d}",
        facet=facet,
        summary=summary,
        confidence_bp=8000,
        selected_at=selected_at,
        actor_ref=ACTOR_REF,
        sources=sources,
        dependencies=sources,
        predecessor_refs=(),
        receipt_ref=ref,
        receipt_world_revision=10 + idx,
        receipt_hash=_sha256(f"receipt:{idx}"),
        operation="retain",
        read_status=read_status,
        context_source_refs=context_source_refs,
        context_subject_refs=context_subject_refs,
    )


def _make_private_impression(
    imp_id: str,
    *,
    subject_ref: str,
    summary: str,
    event_ref: str,
    last_supported: datetime,
    status: str = "active",
    interpretation_refs: tuple[str, ...] = ("appraisal:app:1:hyp:1",),
    source_refs: tuple[str, ...] = ("event:obs:1",),
) -> PrivateImpressionProjection:
    return PrivateImpressionProjection(
        impression_id=imp_id,
        entity_revision=1,
        subject_ref=subject_ref,
        interpretation_refs=interpretation_refs,
        source_refs=source_refs,
        reflection_summary=summary,
        confidence_bp=7500,
        first_seen=last_supported - timedelta(hours=1),
        last_supported=last_supported,
        expiry_condition="until_counter_evidence",
        status=status,
        origin=PrivateImpressionOrigin(
            change_id=f"change:{imp_id}",
            transition_id=f"transition:{imp_id}",
            policy_refs=("policy:private-impression.1",),
            accepted_event_ref=event_ref,
        ),
    )


def _committed_ref(
    event_id: str,
    *,
    event_type: str,
    world_revision: int,
    logical_time: datetime = BASE_TIME,
    payload_hash: str | None = None,
) -> CommittedWorldEventRef:
    return CommittedWorldEventRef(
        event_id=event_id,
        event_type=event_type,
        world_revision=world_revision,
        logical_time=logical_time,
        payload_hash=payload_hash or _sha256(event_id),
    )


# ===========================================================================
# 1. Input Starvation Fix: p* (private_impressions) & d* (dyadic dialogue)
# ===========================================================================


def test_collect_context_impressions_stratifies_counterpart_and_self_and_filters_limited() -> None:
    runtime = object.__new__(MemoryConsolidationRuntime)
    runtime._actor_ref = ACTOR_REF

    impressions = [
        # 5 active counterpart impressions (4 freshest should be selected)
        *[
            _make_private_impression(
                f"impression:cp:{i}",
                subject_ref=COUNTERPART_REF,
                summary=f"寄去成都的书他已经签收了，还发来消息打趣我第{i}回。",
                event_ref=f"event:pi:cp:{i}",
                last_supported=BASE_TIME - timedelta(hours=10 - i),
            )
            for i in range(5)
        ],
        # 3 active self impressions (2 freshest should be selected alongside 4 counterpart)
        *[
            _make_private_impression(
                f"impression:self:{i}",
                subject_ref=ACTOR_REF,
                summary=f"手里拎着热奶茶冻得通红但心里踏实第{i}回。",
                event_ref=f"event:pi:self:{i}",
                last_supported=BASE_TIME - timedelta(hours=5 - i),
            )
            for i in range(3)
        ],
        # Non-active / superseded / contradicted / user-channel-limited must be excluded
        _make_private_impression(
            "impression:superseded",
            subject_ref=COUNTERPART_REF,
            summary="旧的已经被替代的印象。",
            event_ref="event:pi:superseded",
            last_supported=BASE_TIME,
            status="superseded",
        ),
        _make_private_impression(
            "impression:contradicted",
            subject_ref=COUNTERPART_REF,
            summary="已被证伪的印象。",
            event_ref="event:pi:contradicted",
            last_supported=BASE_TIME,
            status="contradicted",
        ),
        _make_private_impression(
            "impression:limited",
            subject_ref=COUNTERPART_REF,
            summary="被用户通道限制的私密印象。",
            event_ref="event:pi:limited",
            last_supported=BASE_TIME + timedelta(minutes=1),
            status="active",
        ),
    ]
    limit_payload = {
        "impression_ids": ["impression:limited"],
        "limitation": "not_user_channel_authority",
        "reason_code": "impression_prose_is_not_user_channel_authority",
        "inspected_media_delivery_count": 0,
        "inspected_media_delivery_action_count": 0,
    }
    limit_payload_json = _canonical_json(limit_payload)
    limit_hash = _sha256(limit_payload_json)
    limit_event = WorldEvent(
        schema_version="world-v2.1",
        event_id="event:pi:limit:1",
        world_id=WORLD_ID,
        event_type=PRIVATE_IMPRESSION_USER_CHANNEL_AUTHORITY_LIMITED,
        idempotency_key="idem:pi:limit:1",
        actor=ACTOR_REF,
        source="test",
        trace_id="trace:limit:1",
        causation_id="cause:limit:1",
        correlation_id="corr:limit:1",
        logical_time=BASE_TIME,
        created_at=BASE_TIME,
        payload_json=limit_payload_json,
        payload_hash=limit_hash,
    )
    committed = tuple(
        [
            *(
                _committed_ref(
                    imp.origin.accepted_event_ref,
                    event_type="PrivateImpressionAccepted",
                    world_revision=idx + 1,
                )
                for idx, imp in enumerate(impressions)
            ),
            _committed_ref(
                limit_event.event_id,
                event_type=PRIVATE_IMPRESSION_USER_CHANNEL_AUTHORITY_LIMITED,
                world_revision=50,
                payload_hash=limit_hash,
            ),
        ]
    )
    runtime._ledger = SimpleNamespace(
        lookup_event_commit=lambda eid: (limit_event, None) if eid == limit_event.event_id else None
    )
    projection = SimpleNamespace(
        private_impressions=tuple(impressions),
        committed_world_event_refs=committed,
    )

    collected = runtime._collect_context_impressions(projection, limit=6)
    assert len(collected) == 6
    ids = {item["impression_id"] for item in collected}
    assert "impression:superseded" not in ids
    assert "impression:contradicted" not in ids
    assert "impression:limited" not in ids
    assert sum(1 for item in collected if item["subject_ref"] == COUNTERPART_REF) == 4
    assert sum(1 for item in collected if item["subject_ref"] == ACTOR_REF) == 2
    # Exact provenance & reading excerpt structure
    for item in collected:
        assert item["authority_event_ref"].startswith("event:pi:")
        assert len(item["authority_payload_hash"]) == 64
        excerpts = item["reading"]["source_excerpts"]
        assert len(excerpts) == 1
        assert excerpts[0]["source_kind"] == "private_impression"
        assert excerpts[0]["text"]


def test_collect_context_dialogues_chunks_sessions_cleanly_and_binds_ledger_claims(
    monkeypatch,
) -> None:
    runtime = object.__new__(MemoryConsolidationRuntime)
    runtime._actor_ref = ACTOR_REF
    runtime._ledger = SimpleNamespace(lookup_event_commit=lambda _eid: None)

    t0 = BASE_TIME - timedelta(hours=3)
    # Session 1: 7 turns (must split cleanly into 4 + 3, never orphan a 1-turn tail!)
    s1_turns = []
    committed = []
    for i in range(7):
        ev_id = f"event:diag:s1:{i}"
        ev_hash = _sha256(ev_id)
        committed.append(
            _committed_ref(
                ev_id,
                event_type="ObservationRecorded" if i % 2 == 0 else "ExpressionAccepted",
                world_revision=10 + i,
                logical_time=t0 + timedelta(minutes=2 * i),
                payload_hash=ev_hash,
            )
        )
        s1_turns.append(
            RecentDialogueItem(
                dialogue_id=f"dialogue:s1:{i}",
                speaker="counterpart" if i % 2 == 0 else "companion",
                speaker_ref=COUNTERPART_REF if i % 2 == 0 else ACTOR_REF,
                text=(
                    f"昨晚给你点到宿舍楼下的热外卖还热着吗第{i}句"
                    if i % 2 == 0
                    else f"刚捧着热汤上楼手都不冷了第{i}句"
                ),
                occurred_at=t0 + timedelta(minutes=2 * i),
                delivery_state="observed" if i % 2 == 0 else "delivered",
                sequence=100 + i,
                privacy_class="private",
                source_claims=(
                    DialogueSourceClaim(
                        authority_event_ref=ev_id,
                        authority_world_revision=10 + i,
                        authority_payload_hash=ev_hash,
                    ),
                ),
            )
        )
    # Session 2: 2 turns after 60-min gap, plus 1 withhold turn that must be excluded
    t1 = t0 + timedelta(minutes=80)
    s2_turns = []
    for idx, (sp, txt, priv) in enumerate(
        (
            ("counterpart", "以后有空一起去成都吃那家蹄花汤", "private"),
            ("companion", "好啊那说好了到时候你带路", "private"),
            ("counterpart", "这条是withhold不该泄露", "withhold"),
        )
    ):
        ev_id = f"event:diag:s2:{idx}"
        ev_hash = _sha256(ev_id)
        committed.append(
            _committed_ref(
                ev_id,
                event_type="ObservationRecorded" if sp == "counterpart" else "ExpressionAccepted",
                world_revision=30 + idx,
                logical_time=t1 + timedelta(minutes=idx),
                payload_hash=ev_hash,
            )
        )
        s2_turns.append(
            RecentDialogueItem(
                dialogue_id=f"dialogue:s2:{idx}",
                speaker=sp,
                speaker_ref=COUNTERPART_REF if sp == "counterpart" else ACTOR_REF,
                text=txt,
                occurred_at=t1 + timedelta(minutes=idx),
                delivery_state="observed" if sp == "counterpart" else "delivered",
                sequence=200 + idx,
                privacy_class=priv,
                source_claims=(
                    DialogueSourceClaim(
                        authority_event_ref=ev_id,
                        authority_world_revision=30 + idx,
                        authority_payload_hash=ev_hash,
                    ),
                ),
            )
        )

    all_turns = tuple(reversed([*s1_turns, *s2_turns]))
    monkeypatch.setattr(
        "companion_daemon.world_v2.memory_consolidation_runtime.RecentDialogueCompiler",
        lambda **_kw: SimpleNamespace(compile=lambda **_ckw: all_turns),
    )

    projection = SimpleNamespace(
        message_observations=(SimpleNamespace(actor=COUNTERPART_REF),),
        committed_world_event_refs=tuple(committed),
        expression_plans=(),
        expression_plan_manifests=(),
        minimal_reply_manifests=(),
        actions=(),
        stored_message_payloads=(),
        expression_payload_descriptors=(),
        execution_receipts=(),
        proposal_audits=(),
    )

    episodes = runtime._collect_context_dialogues(projection, max_episodes=4, max_lines=6)
    # 7-turn session splits into 4+3 (2 episodes) + 2-turn session 2 (1 episode) = 3 episodes
    assert len(episodes) == 3
    # Newest episode first (session 2)
    assert "成都吃那家蹄花汤" in episodes[0]["reading"]["source_excerpts"][0]["text"]
    assert "withhold不该泄露" not in episodes[0]["reading"]["source_excerpts"][0]["text"]
    # Session 1 split 4 + 3 (no 1-turn orphan!)
    for ep in episodes:
        lines = ep["reading"]["source_excerpts"][0]["text"].splitlines()
        assert 2 <= len(lines) <= 6
        assert len(ep["authority_claims"]) == len(lines)
        assert set(ep["subject_refs"]) == {ACTOR_REF, COUNTERPART_REF}


def test_quote_handle_contract_accepts_p_and_d_handles_and_rejects_misuse() -> None:
    cap = {
        "world_id": WORLD_ID,
        "source_binding": HOST_SOURCE_BINDING,
        "understanding_contract": UNDERSTANDING_CONTRACT,
        "offered_tokens": ["m0"],
        "understanding_tokens": [],
        "understanding_source_tokens": ["m0", "p0", "d0"],
        "memories": [
            {
                "token": "m0",
                "candidate": {"candidate_id": "mc:0"},
                "reading": {"source_excerpts": [{"text": "今天社团例会分活撞了复习时间"}]},
            }
        ],
        "related_memories": [],
        "related_impressions": [
            {
                "token": "p0",
                "reading": {
                    "source_excerpts": [
                        {
                            "source_kind": "private_impression",
                            "text": "寄去成都的那箱书他已经从驿站拿回去了，还发了个欠揍的表情包招我。",
                        }
                    ]
                },
            }
        ],
        "related_dialogues": [
            {
                "token": "d0",
                "reading": {
                    "source_excerpts": [
                        {
                            "source_kind": "dialogue_episode",
                            "text": "他：以后有空一起去成都吃那家老蹄花汤\n我：说好了到时候你带路",
                        }
                    ]
                },
            }
        ],
        "standing_understandings": [],
        "understanding_instruction": UNDERSTANDING_INSTRUCTION,
    }

    # 1. quote_handle_view generates handles for m0, p0, and d0
    quoted = quote_handle_view(cap)
    assert "m0.q0" in quoted["quote_options"]
    assert "p0.q0" in quoted["quote_options"]
    assert "d0.q0" in quoted["quote_options"]
    assert quoted["quote_options"]["p0.q0"]["source_token"] == "p0"
    assert quoted["quote_options"]["d0.q0"]["source_token"] == "d0"

    # 2. Compact provider payload preserves related_impressions / related_dialogues & mentions p*/d*
    provider_payload = _memory_consolidation_provider_payload(cap, compact=True)
    assert "p0.q0" in provider_payload["quote_options"]
    assert "d0.q0" in provider_payload["quote_options"]
    assert "related_impressions" in provider_payload
    assert "related_dialogues" in provider_payload
    assert "p*" in provider_payload["understanding_instruction"]
    assert "d*" in provider_payload["understanding_instruction"]

    # 3. Expand compact wire response citing p0.q0 and d0.q0 into idioculture facets
    raw_wire = {
        "choices": {"m0": {"disposition": "retain", "next_review_hours": 72}},
        "understandings": [
            {
                "disposition": "retain",
                "predecessor_tokens": [],
                "facet": "cherished_object",
                "summary": "寄去成都的那箱书他已经签收了，等他哪天翻开就能看到我专门挑的那本。",
                "confidence_bp": 8100,
                "evidence_quotes": [{"quote_ref": "p0.q0"}],
            },
            {
                "disposition": "retain",
                "predecessor_tokens": [],
                "facet": "shared_wishlist",
                "summary": "两人随口聊过以后有空一起去成都喝蹄花汤，目前只是轻松畅想并非已定行程。",
                "confidence_bp": 7600,
                "evidence_quotes": [{"quote_ref": "d0.q0"}],
            },
        ],
    }
    expanded = expand_named_choices(raw_wire, offered_tokens=cap["offered_tokens"])
    expanded = expand_quote_handles(expanded, capability_payload=cap)
    expanded = expand_understanding_dispositions(expanded)
    validate_payload(
        {"contract": CONTRACT, **expanded},
        frozenset(cap["offered_tokens"]),
        source_tokens=set(cap["understanding_source_tokens"]),
        predecessor_tokens=set(cap["understanding_tokens"]),
        readings=capability_reading_map(cap),
    )
    batch = MemoryReviewBatch.model_validate_json(_canonical_json({"contract": CONTRACT, **expanded}))
    assert [u.facet for u in batch.understandings or ()] == ["cherished_object", "shared_wishlist"]
    assert batch.understandings[0].selected_source_tokens == ("p0",)
    assert batch.understandings[1].selected_source_tokens == ("d0",)

    # 4. Zero forced quotas: understandings=[] remains completely valid
    empty_wire = {
        "contract": CONTRACT,
        "choices": [{"candidate_token": "m0", "disposition": "retain", "next_review_hours": 48}],
        "understandings": [],
    }
    validate_payload(
        empty_wire,
        frozenset(cap["offered_tokens"]),
        source_tokens=set(cap["understanding_source_tokens"]),
        predecessor_tokens=set(),
        readings=capability_reading_map(cap),
    )

    # 5. Putting p0 or d0 in choices is strictly rejected
    with pytest.raises(ValueError, match="unoffered"):
        expand_named_choices(
            {
                "choices": {
                    "m0": {"disposition": "retain", "next_review_hours": 72},
                    "p0": {"disposition": "retain", "next_review_hours": 72},
                },
                "understandings": [],
            },
            offered_tokens=cap["offered_tokens"],
        )

    # 6. Unoffered quote handle p9.q0 is strictly rejected
    with pytest.raises(ValueError, match="unoffered quote handle"):
        expand_quote_handles(
            {
                "choices": [{"candidate_token": "m0", "disposition": "retain", "next_review_hours": 72}],
                "understandings": [
                    {
                        "disposition": "retain",
                        "predecessor_tokens": [],
                        "facet": "shared_callback",
                        "summary": "测试非法引用",
                        "confidence_bp": 7000,
                        "evidence_quotes": [{"quote_ref": "p9.q0"}],
                    }
                ],
            },
            capability_payload=cap,
        )

    # 7. Tampered quote prose not in p0 reading is strictly rejected
    with pytest.raises(ValueError, match="does not occur in the exact memory source prose"):
        validate_payload(
            {
                "contract": CONTRACT,
                "choices": [{"candidate_token": "m0", "disposition": "retain", "next_review_hours": 72}],
                "understandings": [
                    {
                        "operation": "retain",
                        "predecessor_tokens": [],
                        "facet": "cherished_object",
                        "summary": "凭空捏造的物件。",
                        "confidence_bp": 7000,
                        "evidence_quotes": [{"source_token": "p0", "quote": "根本没写过的原文"}],
                    }
                ],
            },
            frozenset(cap["offered_tokens"]),
            source_tokens=set(cap["understanding_source_tokens"]),
            predecessor_tokens=set(),
            readings=capability_reading_map(cap),
        )


def test_consolidation_end_to_end_p_and_d_handles_persist_read_and_respect_revocation(
    tmp_path,
    monkeypatch,
) -> None:
    """Full end-to-end SQLiteWorldLedger + MemoryConsolidationRuntime + MemoryUnderstandingReader:
    - Surfaces active private_impression (p0) & dyadic dialogue episode (d0) alongside candidate (m0)
    - Compiles p0/d0 quote-handle understandings (shared_callback, cherished_object, open_curiosity)
    - Survives subsequent normal supersession of private_impression
    - Immediately suppresses & invalidates proven cache upon PrivateImpressionUserChannelAuthorityLimited
    """
    db_path = tmp_path / "wave3_e2e.sqlite"
    ledger = SQLiteWorldLedger(path=db_path, world_id=WORLD_ID)
    store = SQLiteImmutableLifeContentStore(path=str(db_path), world_id=WORLD_ID)

    def _commit(events: tuple[WorldEvent, ...], commit_id: str) -> None:
        proj = ledger.project()
        ledger.commit(
            events,
            commit_id=commit_id,
            expected_world_revision=proj.world_revision,
            expected_deliberation_revision=proj.deliberation_revision,
        )

    def _ev(
        event_id: str,
        event_type: str,
        payload: dict[str, object],
        *,
        at: datetime,
        cause: str | None = None,
        actor: str = ACTOR_REF,
        source: str = "test:wave3",
    ) -> WorldEvent:
        pj = _canonical_json(payload)
        idem = (
            domain_idempotency_key(
                world_id=WORLD_ID,
                event_type=event_type,
                payload=payload,
            )
            or f"idem:{event_id}"
        )
        return WorldEvent(
            schema_version="world-v2.1",
            event_id=event_id,
            world_id=WORLD_ID,
            event_type=event_type,
            idempotency_key=idem,
            actor=actor,
            source=source,
            logical_time=at,
            created_at=at,
            trace_id="trace:wave3",
            causation_id=cause or f"cause:{event_id}",
            correlation_id="corr:wave3",
            payload_json=pj,
            payload_hash=_sha256(pj),
        )

    # 1. Seed ClockAdvanced + 2 committed observations + due MemoryCandidateOpened
    clock_at = BASE_TIME - timedelta(days=2)
    clock_obs = ClockObservation(
        schema_version="world-v2.1",
        tick_id="tick:wave3:0",
        world_id=WORLD_ID,
        logical_time=clock_at,
        created_at=clock_at,
        trace_id="trace:wave3",
        causation_id="cause:clock:0",
        correlation_id="corr:wave3",
        logical_time_from=clock_at - timedelta(minutes=1),
        logical_time_to=clock_at,
        reason="scheduled_tick",
    )
    _commit(
        (_ev("event:clock:0", "ClockAdvanced", clock_obs.model_dump(mode="json"), at=clock_at),),
        "commit:clock:0",
    )
    obs_events = []
    for idx, text in enumerate(
        (
            "昨晚手冻得通红还替你把热奶茶拎到楼下，你后来喝完暖和点没",
            "对了寄去成都的那箱书我今天从驿站搬回来了，里面夹的那张明信片真好看",
        )
    ):
        obs_at = clock_at
        obs_payload = {
            "schema_version": "world-v2.1",
            "observation_kind": "message",
            "observation_id": f"obs:wave3:{idx}",
            "world_id": WORLD_ID,
            "logical_time": obs_at.isoformat(),
            "created_at": obs_at.isoformat(),
            "trace_id": "trace:wave3",
            "causation_id": f"cause:obs:{idx}",
            "correlation_id": "corr:wave3",
            "source": "qq",
            "source_event_id": f"qq:msg:{idx}",
            "actor": COUNTERPART_REF,
            "channel": "qq",
            "payload_ref": f"payload:obs:{idx}",
            "payload_hash": _sha256(text),
            "text": text,
            "received_at": obs_at.isoformat(),
        }
        obs_events.append(
            _ev(
                f"event:obs:wave3:{idx}",
                "ObservationRecorded",
                obs_payload,
                at=obs_at,
                cause=f"cause:obs:{idx}",
                actor=COUNTERPART_REF,
                source="qq",
            )
        )
    _commit(tuple(obs_events), "commit:obs:wave3")

    proj = ledger.project()
    obs0_ref = next(e for e in proj.committed_world_event_refs if e.event_id == "event:obs:wave3:0")
    obs0_text = "昨晚手冻得通红还替你把热奶茶拎到楼下，你后来喝完暖和点没"
    fact_ev_ref = EvidenceRef(
        ref_id="obs:wave3:0",
        evidence_type="observed_message",
        claim_purpose="current_fact",
        source_world_revision=obs0_ref.world_revision,
        immutable_hash=obs0_ref.payload_hash,
    )
    fact_values = FactValues(
        subject_ref=COUNTERPART_REF,
        predicate_code="location.current",
        cardinality="single",
        conflict_key=fact_conflict_key(
            subject_ref=COUNTERPART_REF, predicate_code="location.current"
        ),
        value_ref="value:wave3:milktea",
        value_hash=_sha256(obs0_text),
        assertion_binding=FactAssertionBinding(
            source_kind="observed_message",
            source_ref="obs:wave3:0",
            asserted_subject_ref=COUNTERPART_REF,
            actor_ref=COUNTERPART_REF,
            channel="qq",
            payload_ref="payload:obs:0",
            content_payload_hash=_sha256(obs0_text),
        ),
        anchor_evidence_refs=(fact_ev_ref,),
        source_evidence_refs=(fact_ev_ref,),
        confidence_bp=9000,
        privacy_class="private",
        status="active",
    )
    fact_origin = FactOrigin(
        change_id="change:fact:wave3:0",
        transition_id="transition:fact:wave3:0",
        policy_refs=("policy:fact-v1",),
        accepted_event_ref="event:fact:wave3:0",
    )
    fact_proj = FactProjection(
        fact_id="fact:wave3:0",
        entity_revision=1,
        semantic_fingerprint=fact_semantic_fingerprint(
            subject_ref=fact_values.subject_ref,
            predicate_code=fact_values.predicate_code,
            cardinality=fact_values.cardinality,
            conflict_key=fact_values.conflict_key,
            value_hash=fact_values.value_hash,
            assertion_binding=fact_values.assertion_binding,
            anchor_evidence_refs=fact_values.anchor_evidence_refs,
            policy_refs=fact_origin.policy_refs,
        ),
        values=fact_values,
        origin=fact_origin,
        committed_at=clock_at,
        updated_at=clock_at,
    )
    fact_raw = {
        "change_id": fact_origin.change_id,
        "transition_id": fact_origin.transition_id,
        "expected_entity_revision": 0,
        "evidence_refs": (fact_ev_ref,),
        "policy_refs": fact_origin.policy_refs,
        "acceptance_id": "acceptance:fact:wave3:0",
        "proposal_id": "proposal:fact:wave3:0",
        "evaluated_world_revision": proj.world_revision,
        "accepted_change_hash": "0" * 64,
        "operation": "commit",
        "fact_before": None,
        "fact_after": fact_proj,
    }
    fact_raw["accepted_change_hash"] = fact_mutation_hash(
        FactChangedPayload.model_construct(**fact_raw)
    )
    fact_mut = FactChangedPayload.model_validate(fact_raw)
    fact_prop = FactProposalProjection(
        proposal_id=fact_mut.proposal_id,
        proposal_encoding="typed-authority-v1",
        authority_contract_ref="proposal-contract:fact.1",
        transition_kind="commit",
        change_id=fact_mut.change_id,
        transition_id=fact_mut.transition_id,
        evaluated_world_revision=fact_mut.evaluated_world_revision,
        expected_entity_revision=0,
        proposed_change_hash=fact_mut.accepted_change_hash,
        evidence_refs=fact_mut.evidence_refs,
        policy_refs=fact_origin.policy_refs,
        proposed_mutation=FactProposedMutation(
            event_type="FactCommitted",
            payload_json=_canonical_json(fact_mut.model_dump(mode="json")),
        ),
    )
    ev_f_prop = _ev("event:prop:fact:0", "ProposalRecorded", fact_prop.model_dump(mode="json"), at=clock_at)
    ev_f_acc = _ev(
        "event:acc:fact:0",
        "AcceptanceRecorded",
        {
            "acceptance_id": fact_mut.acceptance_id,
            "status": "accepted",
            "proposal_id": fact_mut.proposal_id,
            "evaluated_world_revision": fact_mut.evaluated_world_revision,
            "accepted_change_id": fact_mut.change_id,
            "accepted_change_hash": fact_mut.accepted_change_hash,
        },
        at=clock_at,
        cause=ev_f_prop.event_id,
    )
    ev_f_commit = _ev(
        fact_origin.accepted_event_ref,
        "FactCommitted",
        fact_mut.model_dump(mode="json"),
        at=clock_at,
        cause=ev_f_acc.event_id,
    )
    _commit((ev_f_prop,), "commit:fact:prop:0")
    _commit((ev_f_acc, ev_f_commit), "commit:fact:commit:0")

    proj_after_fact = ledger.project()
    fact_committed_ref = next(
        e for e in proj_after_fact.committed_world_event_refs if e.event_id == fact_origin.accepted_event_ref
    )
    # Seed a due MemoryCandidateOpened (m0) backed by the REAL committed fact alongside p0 & d0!
    fact_values_hash = _sha256(_canonical_json(fact_proj.values.model_dump(mode="json")))
    mc0_binding = MemorySourceBinding(
        source_kind="fact",
        source_id=fact_proj.fact_id,
        source_entity_revision=1,
        authority_event_ref=fact_committed_ref.event_id,
        authority_world_revision=fact_committed_ref.world_revision,
        authority_payload_hash=fact_committed_ref.payload_hash,
        source_values_hash=fact_values_hash,
    )
    mc0_salience = MemorySalienceVector(
        autobiographical_relevance_bp=7000,
        relationship_relevance_bp=6500,
        emotional_residue_bp=6000,
        unfinished_business_bp=4000,
        recurrence_bp=5000,
        novelty_bp=5500,
        future_utility_bp=6000,
        world_continuity_bp=5000,
        matrix_version="memory-salience-matrix.1",
        matrix_digest=MEMORY_SALIENCE_MATRIX_DIGEST,
    )
    mc0_pending_values = MemoryCandidateValues(
        cue_kind="relationship",
        summary_ref=f"summary:source:{fact_committed_ref.event_id}",
        summary_payload_hash=fact_committed_ref.payload_hash,
        source_bindings=(mc0_binding,),
        consumed_source_authority_ids=(memory_source_authority_id(mc0_binding),),
        retention_rationales=("relationship_continuity",),
        salience=mc0_salience,
        retrieval_strength_bp=memory_retrieval_strength_bp(mc0_salience),
        reinforcement_count=0,
        privacy_ceiling="private",
        status="pending",
    )
    mc0_cluster = memory_source_cluster_fingerprint(
        values=mc0_pending_values, policy_refs=MEMORY_POLICY_REFS
    )
    mc0_pending = MemoryCandidateProjection(
        candidate_id="mc:wave3:0",
        entity_revision=1,
        semantic_fingerprint=memory_candidate_semantic_fingerprint(
            values=mc0_pending_values, policy_refs=MEMORY_POLICY_REFS
        ),
        source_cluster_fingerprint=mc0_cluster,
        source_cluster_lineage=(mc0_cluster,),
        values=mc0_pending_values,
        origin=MemoryCandidateOrigin(
            change_id="change:mc:wave3:open:0",
            transition_id="transition:mc:wave3:open:0",
            policy_refs=MEMORY_POLICY_REFS,
            accepted_event_ref="event:mc:wave3:open:0",
        ),
        opened_at=clock_at,
        updated_at=clock_at,
    )
    mc0_active_values = mc0_pending_values.model_copy(
        update={
            "status": "active",
            "reviewed_at": clock_at,
        }
    )
    mc0_active = mc0_pending.model_copy(
        update={
            "entity_revision": 2,
            "values": mc0_active_values,
            "semantic_fingerprint": memory_candidate_semantic_fingerprint(
                values=mc0_active_values, policy_refs=MEMORY_POLICY_REFS
            ),
            "origin": MemoryCandidateOrigin(
                change_id="change:mc:wave3:accept:0",
                transition_id="transition:mc:wave3:accept:0",
                policy_refs=MEMORY_POLICY_REFS,
                accepted_event_ref="event:mc:wave3:accept:0",
            ),
        }
    )

    def _commit_mc_step(
        *,
        operation: str,
        event_type: str,
        before: MemoryCandidateProjection | None,
        after: MemoryCandidateProjection,
        tag: str,
    ) -> None:
        raw = {
            "change_id": after.origin.change_id,
            "transition_id": after.origin.transition_id,
            "expected_entity_revision": 0 if before is None else before.entity_revision,
            "evidence_refs": tuple(memory_source_evidence(b) for b in after.values.source_bindings),
            "policy_refs": MEMORY_POLICY_REFS,
            "acceptance_id": f"acceptance:mc:wave3:{tag}",
            "proposal_id": f"proposal:mc:wave3:{tag}",
            "evaluated_world_revision": ledger.project().world_revision,
            "accepted_change_hash": "0" * 64,
            "operation": operation,
            "candidate_before": before,
            "candidate_after": after,
        }
        for k in (
            "revise_kind",
            "reinforcement_reason",
            "rejection_reason",
            "forget_authority",
            "strength_before_bp",
            "strength_after_bp",
            "reinforcement_count_before",
            "reinforcement_count_after",
            "policy_version",
            "policy_digest",
        ):
            raw[k] = None
        raw["accepted_change_hash"] = memory_candidate_mutation_hash(raw)
        mut = MemoryCandidateChangedPayload.model_validate(raw)
        prop = MemoryCandidateProposalProjection(
            proposal_id=mut.proposal_id,
            proposal_encoding="typed-authority-v1",
            authority_contract_ref="proposal-contract:memory-candidate.1",
            transition_kind=operation,
            change_id=mut.change_id,
            transition_id=mut.transition_id,
            evaluated_world_revision=mut.evaluated_world_revision,
            expected_entity_revision=mut.expected_entity_revision,
            proposed_change_hash=mut.accepted_change_hash,
            evidence_refs=mut.evidence_refs,
            policy_refs=MEMORY_POLICY_REFS,
            proposed_mutation=MemoryCandidateProposedMutation(
                event_type=event_type,
                payload_json=_canonical_json(mut.model_dump(mode="json")),
            ),
        )
        ev_p = _ev(f"event:prop:mc:{tag}", "ProposalRecorded", prop.model_dump(mode="json"), at=clock_at)
        ev_a = _ev(
            f"event:acc:mc:{tag}",
            "AcceptanceRecorded",
            {
                "acceptance_id": mut.acceptance_id,
                "status": "accepted",
                "proposal_id": mut.proposal_id,
                "evaluated_world_revision": mut.evaluated_world_revision,
                "accepted_change_id": mut.change_id,
                "accepted_change_hash": mut.accepted_change_hash,
            },
            at=clock_at,
            cause=ev_p.event_id,
        )
        ev_e = _ev(
            after.origin.accepted_event_ref,
            event_type,
            mut.model_dump(mode="json"),
            at=clock_at,
            cause=ev_a.event_id,
        )
        _commit((ev_p,), f"commit:mc:prop:{tag}")
        _commit((ev_a, ev_e), f"commit:mc:eff:{tag}")

    _commit_mc_step(
        operation="open",
        event_type="MemoryCandidateOpened",
        before=None,
        after=mc0_pending,
        tag="open0",
    )
    _commit_mc_step(
        operation="accept",
        event_type="MemoryCandidateAccepted",
        before=mc0_pending,
        after=mc0_active,
        tag="accept0",
    )

    # Advance clock to BASE_TIME so mc0 is due for review
    clock_obs_1 = ClockObservation(
        schema_version="world-v2.1",
        tick_id="tick:wave3:1",
        world_id=WORLD_ID,
        logical_time=BASE_TIME,
        created_at=BASE_TIME,
        trace_id="trace:wave3",
        causation_id="cause:clock:1",
        correlation_id="corr:wave3",
        logical_time_from=clock_at,
        logical_time_to=BASE_TIME,
        reason="scheduled_tick",
    )
    _commit(
        (
            _ev(
                "event:clock:1",
                "ClockAdvanced",
                clock_obs_1.model_dump(mode="json"),
                at=BASE_TIME,
            ),
        ),
        "commit:clock:1",
    )

    # Seed a committed impression-anchor event in the ledger (using ClockAdvanced / ObservationRecorded
    # is fine for authority_event_ref check, or let's mock _collect_context_impressions / _collect_context_dialogues
    # bound directly to the real committed obs_events so ledger lookup & payload_hash verification are 100% real!)
    proj_now = ledger.project()
    obs0_committed = next(e for e in proj_now.committed_world_event_refs if e.event_id == "event:obs:wave3:0")
    obs1_committed = next(e for e in proj_now.committed_world_event_refs if e.event_id == "event:obs:wave3:1")

    imp_text = "寄去成都的那箱书他已经从驿站搬回来了，还夸里面夹的明信片好看。"
    dlg_text = "他：昨晚手冻得通红还替你把热奶茶拎到楼下，你后来喝完暖和点没\n我：捧着热奶茶上楼手一下子就不冷了"
    fake_imp = _make_private_impression(
        "impression:wave3:books",
        subject_ref=COUNTERPART_REF,
        summary=imp_text,
        event_ref=obs1_committed.event_id,
        last_supported=BASE_TIME - timedelta(hours=2),
    )

    # Real MemoryRetrievalCompiler runs end-to-end against our real committed FactCommitted & MemoryCandidateAccepted!

    # Inject our active PrivateImpression into ledger.project() view for the test lifecycle
    imp_status_holder = {"status": "active", "limit_event": None}
    orig_project = ledger.project
    orig_lookup = ledger.lookup_event_commit

    def _project_with_imp(*args, **kwargs):
        p = orig_project(*args, **kwargs)
        cur_imp = fake_imp.model_copy(update={"status": imp_status_holder["status"]})
        committed = p.committed_world_event_refs
        lim_ev = imp_status_holder["limit_event"]
        if lim_ev is not None:
            committed = (
                *committed,
                _committed_ref(
                    lim_ev.event_id,
                    event_type=lim_ev.event_type,
                    world_revision=p.world_revision + 1,
                    logical_time=BASE_TIME,
                    payload_hash=lim_ev.payload_hash,
                ),
            )
        return p.model_copy(
            update={
                "private_impressions": (cur_imp,),
                "committed_world_event_refs": committed,
                "semantic_hash": _sha256(
                    f"{p.semantic_hash}:{imp_status_holder['status']}:{lim_ev.event_id if lim_ev else ''}"
                ),
            }
        )

    def _lookup_with_limit(eid: str):
        lim_ev = imp_status_holder["limit_event"]
        if lim_ev is not None and eid == lim_ev.event_id:
            return lim_ev, SimpleNamespace(world_revision=999, ledger_sequence=999)
        return orig_lookup(eid)

    monkeypatch.setattr(ledger, "project", _project_with_imp)
    monkeypatch.setattr(ledger, "lookup_event_commit", _lookup_with_limit)

    # Provide a verified 2-turn dialogue episode via RecentDialogueCompiler stub backed by real committed obs0_committed
    stub_turns = (
        RecentDialogueItem(
            dialogue_id="dialogue:wave3:1",
            speaker="companion",
            speaker_ref=ACTOR_REF,
            text="捧着热奶茶上楼手一下子就不冷了",
            occurred_at=clock_at + timedelta(minutes=2),
            delivery_state="delivered",
            sequence=202,
            source_claims=(
                DialogueSourceClaim(
                    authority_event_ref=obs1_committed.event_id,
                    authority_world_revision=obs1_committed.world_revision,
                    authority_payload_hash=obs1_committed.payload_hash,
                ),
            ),
        ),
        RecentDialogueItem(
            dialogue_id="dialogue:wave3:0",
            speaker="counterpart",
            speaker_ref=COUNTERPART_REF,
            text="昨晚手冻得通红还替你把热奶茶拎到楼下，你后来喝完暖和点没",
            occurred_at=clock_at + timedelta(minutes=1),
            delivery_state="observed",
            sequence=201,
            source_claims=(
                DialogueSourceClaim(
                    authority_event_ref=obs0_committed.event_id,
                    authority_world_revision=obs0_committed.world_revision,
                    authority_payload_hash=obs0_committed.payload_hash,
                ),
            ),
        ),
    )
    monkeypatch.setattr(
        "companion_daemon.world_v2.memory_consolidation_runtime.RecentDialogueCompiler",
        lambda **_kw: SimpleNamespace(compile=lambda **_ckw: stub_turns),
    )

    captured_opportunities = []

    class _FakeInterior:
        async def consider(self, opportunity):
            captured_opportunities.append(opportunity)
            cap = opportunity.capability_manifest.payload
            # Verify both p0 and d0 were surfaced in capability & source_refs
            assert "p0" in cap["understanding_source_tokens"]
            assert "d0" in cap["understanding_source_tokens"]
            assert len(cap["related_impressions"]) == 1
            assert len(cap["related_dialogues"]) == 1
            assert obs0_committed.event_id in opportunity.source_refs
            assert obs1_committed.event_id in opportunity.source_refs

            # Simulate provider returning compact quote handles for p0.q0 & d0.q0
            wire = {
                "choices": {"m0": {"disposition": "retain", "next_review_hours": 72}},
                "understandings": [
                    {
                        "disposition": "retain",
                        "predecessor_tokens": [],
                        "facet": "cherished_object",
                        "summary": "寄去成都的那箱书和他喜欢的明信片都已经安稳到他手里了。",
                        "confidence_bp": 8400,
                        "evidence_quotes": [{"quote_ref": "p0.q0"}],
                    },
                    {
                        "disposition": "retain",
                        "predecessor_tokens": [],
                        "facet": "shared_callback",
                        "summary": "天冷手冻得通红还拎热奶茶到宿舍楼下那回，之后聊到冷天顺手就能拿来打趣。",
                        "confidence_bp": 8100,
                        "evidence_quotes": [{"quote_ref": "d0.q0"}],
                    },
                    {
                        "disposition": "retain",
                        "predecessor_tokens": [],
                        "facet": "open_curiosity",
                        "summary": "挺好奇他拆开那箱书后最先翻的是哪一本、对那张明信片还有什么看法。",
                        "confidence_bp": 7400,
                        "evidence_quotes": [{"quote_ref": "p0.q0"}, {"quote_ref": "d0.q0"}],
                    },
                ],
            }
            exp = expand_named_choices(wire, offered_tokens=cap["offered_tokens"])
            exp = expand_quote_handles(exp, capability_payload=cap)
            exp = expand_understanding_dispositions(exp)
            payload = {"contract": CONTRACT, **exp}
            summary_text = "复核记忆并记下了热奶茶和成都寄书的共同印记。"
            attended = (obs0_committed.event_id, obs1_committed.event_id)
            snap_hash = _sha256("snapshot:wave3:0")
            snap_id = f"inner-life-snapshot:sha256:{snap_hash}"
            instant_self = _InstantPrivateSelf(
                summary=summary_text,
                attended_source_refs=attended,
            )
            author_lin = _InteriorAuthorLineage(
                model_id="glm-5.3-flash",
                model_version="glm-5.3-flash",
                model_call_id="call:wave3:0",
                request_hash="sha256:" + _sha256("req:wave3"),
                response_hash="sha256:" + _sha256("resp:wave3"),
                attempt_ordinal=0,
            )
            return InnerDecision(
                inner_turn_id="inner-turn:wave3:0",
                opportunity_ref=opportunity.opportunity_ref,
                actor_ref=ACTOR_REF,
                cursor=opportunity.cursor,
                snapshot_id=snap_id,
                snapshot_hash=snap_hash,
                status="decided",
                summary=summary_text,
                attended_source_refs=attended,
                instant_private_self=instant_self,
                private_self_lineage=_PrivateSelfLineage(
                    relation="single_pass",
                    initial_private_self=instant_self,
                    initial_snapshot_id=snap_id,
                    initial_snapshot_hash=snap_hash,
                    initial_author_lineage=author_lin,
                    final_private_self=instant_self,
                    final_snapshot_id=snap_id,
                    final_snapshot_hash=snap_hash,
                    final_author_lineage=author_lin,
                ),
                decision={
                    "contract": "character-interior-purpose-decision.1",
                    "purpose": "memory_consolidation",
                    "capability_ref": opportunity.capability_manifest.capability_ref,
                    "capability_payload_hash": opportunity.capability_manifest.payload_hash,
                    "source_refs": list(opportunity.source_refs),
                    "payload": payload,
                },
                author_lineage=author_lin,
            )

    runtime = MemoryConsolidationRuntime(
        ledger=ledger,
        character_interior=_FakeInterior(),
        actor_ref=ACTOR_REF,
        owner_id="worker:wave3",
        content_store=store,
    )

    run_result = asyncio.run(runtime.drain_one())
    assert run_result.status == "processed"
    assert run_result.work_status == "reviewed"
    assert len(captured_opportunities) == 1

    # Read back via MemoryUnderstandingReader (fresh & repeated proven-cache read)
    reader = MemoryUnderstandingReader(ledger=ledger, content_store=store, actor_ref=ACTOR_REF)
    snap1 = reader.read(ledger.project())
    assert len(snap1.active) == 3
    by_facet = {u.facet: u for u in snap1.active}
    assert set(by_facet) == {"cherished_object", "shared_callback", "open_curiosity"}
    assert by_facet["cherished_object"].context_source_refs == (obs1_committed.event_id,)
    assert by_facet["cherished_object"].context_subject_refs == (COUNTERPART_REF,)
    assert by_facet["shared_callback"].context_source_refs == (
        obs0_committed.event_id,
        obs1_committed.event_id,
    )
    assert COUNTERPART_REF in by_facet["shared_callback"].context_subject_refs
    assert by_facet["open_curiosity"].model_view()["subject_refs"]
    assert by_facet["open_curiosity"].model_view()["context_source_refs"]

    # Normal supersession of the underlying PrivateImpression does NOT wipe durable MemoryUnderstanding
    imp_status_holder["status"] = "superseded"
    snap_superseded = reader.read(ledger.project())
    assert len(snap_superseded.active) == 3

    # Contradiction of the underlying PrivateImpression DOES suppress understandings derived from p0
    imp_status_holder["status"] = "contradicted"
    snap_contradicted = reader.read(ledger.project())
    assert {u.facet for u in snap_contradicted.active} == {"shared_callback"}

    # Restore active, then record PrivateImpressionUserChannelAuthorityLimited -> must suppress p0-derived understandings
    imp_status_holder["status"] = "active"
    assert len(reader.read(ledger.project()).active) == 3
    limit_payload = {
        "impression_ids": ["impression:wave3:books"],
        "limitation": "not_user_channel_authority",
        "reason_code": "impression_prose_is_not_user_channel_authority",
        "inspected_media_delivery_count": 0,
        "inspected_media_delivery_action_count": 0,
    }
    imp_status_holder["limit_event"] = _ev(
        "event:pi:limit:wave3",
        PRIVATE_IMPRESSION_USER_CHANNEL_AUTHORITY_LIMITED,
        limit_payload,
        at=BASE_TIME,
    )
    snap_limited = reader.read(ledger.project())
    assert {u.facet for u in snap_limited.active} == {"shared_callback"}


def test_consolidation_prompts_clarify_first_class_idioculture_without_quotas_or_examples() -> None:
    # Must NOT open with the over-conservative "understandings=[] is completely normal" phrasing
    assert not UNDERSTANDING_INSTRUCTION.startswith("understandings=[]")
    # Must surface p* and d* handles and first-class idioculture facets
    for token in (
        "related_impressions",
        "related_dialogues",
        "shared_callback",
        "shared_wishlist",
        "cherished_object",
        "open_curiosity",
        "relational_habit",
        "relational_norms",
        "不设任何方向的强制配额",
    ):
        assert token in UNDERSTANDING_INSTRUCTION
    # Zero concrete topic examples
    assert "三花猫" not in UNDERSTANDING_INSTRUCTION

    # tool_contract description reflects p*/d* & equal footing without quotas
    contract = tool_contract(
        capability_payload={
            "world_id": WORLD_ID,
            "offered_tokens": ["m0"],
            "understanding_tokens": [],
            "understanding_source_tokens": ["m0", "p0", "d0"],
            "understanding_contract": UNDERSTANDING_CONTRACT,
            "source_binding": HOST_SOURCE_BINDING,
        },
        source_refs=("event:m0", "event:p0", "event:d0"),
        recall_allowed=False,
        compact_synthesis_transport=True,
        named_choices=True,
        quote_handles=True,
    )
    desc = contract.provider_tools[0]["function"]["description"]
    assert "related_impressions" in desc
    assert "related_dialogues" in desc
    assert "first-class facets" in desc
    assert "no quotas" in desc


# ===========================================================================
# 2. Facet-Diverse Stratified Projection (limit=12, KV-cache deterministic)
# ===========================================================================


def test_install_understanding_context_limit_12_stratifies_facets_and_preserves_kv_order() -> None:
    # 8 newest entries are ALL private_self; 7 older entries span 7 distinct idioculture/core facets
    active = [
        *[
            _make_understanding_version(
                100 + i,
                facet="private_self",
                summary=f"近期自己的生活和作息状态记录第{i}条。",
                selected_at=BASE_TIME - timedelta(hours=8 - i),
            )
            for i in range(8)
        ],
        _make_understanding_version(
            10,
            facet="shared_callback",
            summary="之前聊到天冷拎热奶茶的共同小梗。",
            selected_at=BASE_TIME - timedelta(days=3),
        ),
        _make_understanding_version(
            11,
            facet="shared_wishlist",
            summary="以后有空一起去成都喝蹄花汤的轻畅想。",
            selected_at=BASE_TIME - timedelta(days=4),
        ),
        _make_understanding_version(
            12,
            facet="cherished_object",
            summary="寄去成都的那箱书和手写明信片。",
            selected_at=BASE_TIME - timedelta(days=5),
        ),
        _make_understanding_version(
            13,
            facet="open_curiosity",
            summary="还没听他细讲过老家夏天的生活。",
            selected_at=BASE_TIME - timedelta(days=6),
        ),
        _make_understanding_version(
            14,
            facet="relational_norms",
            summary="平时互损完都知道只是开玩笑不会真急眼。",
            selected_at=BASE_TIME - timedelta(days=7),
        ),
        _make_understanding_version(
            15,
            facet="counterpart_portrait",
            summary="他忙起来顾不上看手机但记得提前报备。",
            selected_at=BASE_TIME - timedelta(days=8),
        ),
        _make_understanding_version(
            16,
            facet="personal_taste",
            summary="更偏爱慢节奏胶片电影和安静书店。",
            selected_at=BASE_TIME - timedelta(days=9),
        ),
    ]
    snapshot = UnderstandingSnapshot(
        versions=tuple(active),
        active=tuple(active),
        acknowledged=frozenset(),
        suppressions=(),
        pending_count=0,
        recallable=tuple(active),
    )

    installed = install_understanding_context({"slices": {}}, snapshot)
    items = installed["slices"]["memory_understandings"]["items"]
    assert len(items) == 12
    facets = [it["value"]["facet"] for it in items]
    # Every single one of the 8 distinct facets is represented (old limit=6 hid ALL 7 non-private_self facets!)
    assert {
        "private_self",
        "shared_callback",
        "shared_wishlist",
        "cherished_object",
        "open_curiosity",
        "relational_norms",
        "counterpart_portrait",
        "personal_taste",
    }.issubset(set(facets))
    # Remaining 4 slots filled by newest private_self entries (5 private_self total: 1 primary + 4 recency fill)
    assert facets.count("private_self") == 5
    # Deterministic newest-first ordering
    selected_times = [it["value"]["selected_at"] for it in items]
    assert selected_times == sorted(selected_times, reverse=True)

    # Shuffling input order produces byte-for-byte identical JSON (KV prefix cache stability!)
    baseline_json = _canonical_json(items)
    for perm in (
        list(reversed(active)),
        [*active[7:], *active[:7]],
        [*active[::2], *active[1::2]],
    ):
        perm_snap = UnderstandingSnapshot(
            versions=tuple(perm),
            active=tuple(perm),
            acknowledged=frozenset(),
            suppressions=(),
            pending_count=0,
            recallable=tuple(perm),
        )
        perm_items = install_understanding_context({"slices": {}}, perm_snap)["slices"][
            "memory_understandings"
        ]["items"]
        assert _canonical_json(perm_items) == baseline_json

    # Background context profile preserves all 12 stratified items (not clipped to 6!)
    proactive_profile = background_context_profile_for_purpose("proactive_contact")
    assert proactive_profile.snapshot_material_limits["memory_understandings"] == 12
    sliced = slice_background_inner_life_snapshot(
        {"materials": {"memory_understandings": [it["value"] for it in items]}},
        proactive_profile,
    )
    assert len(sliced["materials"]["memory_understandings"]) == 12


def test_install_understanding_context_balances_dyadic_and_core_when_facets_exceed_12() -> None:
    # 8 newer core facets + 8 older dyadic/idioculture facets = 16 distinct facets
    core_facets = [
        "private_self",
        "self_narrative",
        "personal_taste",
        "personal_longing",
        "study_rhythm",
        "money_posture",
        "sleep_habit",
        "creative_mood",
    ]
    dyadic_facets = [
        "shared_callback",
        "shared_wishlist",
        "cherished_object",
        "open_curiosity",
        "relational_habit",
        "relational_norms",
        "counterpart_portrait",
        "prospective_concern",
    ]
    active = [
        *[
            _make_understanding_version(
                i,
                facet=f,
                summary=f"自身核心切面 {f}",
                selected_at=BASE_TIME - timedelta(hours=i + 1),
            )
            for i, f in enumerate(core_facets)
        ],
        *[
            _make_understanding_version(
                100 + i,
                facet=f,
                summary=f"双人默契切面 {f}",
                selected_at=BASE_TIME - timedelta(days=5 + i),
            )
            for i, f in enumerate(dyadic_facets)
        ],
    ]
    snapshot = UnderstandingSnapshot(
        versions=tuple(active),
        active=tuple(active),
        acknowledged=frozenset(),
        suppressions=(),
        pending_count=0,
        recallable=tuple(active),
    )

    items = install_understanding_context({"slices": {}}, snapshot)["slices"][
        "memory_understandings"
    ]["items"]
    assert len(items) == 12
    chosen_facets = {it["value"]["facet"] for it in items}
    assert len(chosen_facets & set(dyadic_facets)) == 6
    assert len(chosen_facets & set(core_facets)) == 6


def test_install_understanding_context_offered_refs_preserves_exact_offered_set() -> None:
    active = [
        _make_understanding_version(
            i,
            facet=f"facet_{i}",
            summary=f"理解{i}",
            selected_at=BASE_TIME - timedelta(hours=i),
        )
        for i in range(15)
    ]
    snapshot = UnderstandingSnapshot(
        versions=tuple(active),
        active=tuple(active),
        acknowledged=frozenset(),
        suppressions=(),
        pending_count=0,
        recallable=tuple(active),
    )
    offered = {active[0].version_ref, active[14].version_ref}
    items = install_understanding_context({"slices": {}}, snapshot, offered_refs=offered)["slices"][
        "memory_understandings"
    ]["items"]
    assert {it["source_ref"] for it in items} == offered


# ===========================================================================
# 3. Internal Associative Recall Visibility (recall_corpus.py)
# ===========================================================================


def test_recall_corpus_private_impressions_are_private_not_withhold_and_blocked_externally() -> None:
    obs_ref = "event:obs:books:1"
    app_ref = "event:app:books:1"
    imp_ref = "event:pi:books:1"
    appraisal = AppraisalProjection(
        appraisal_id="appraisal:books:1",
        entity_revision=1,
        subject_ref=COUNTERPART_REF,
        source_cluster_ref="cluster:books:1",
        evidence_refs=(
            EvidenceRef(
                ref_id=obs_ref,
                evidence_type="observed_message",
                claim_purpose="private_hypothesis",
                immutable_hash=_sha256(obs_ref),
            ),
        ),
        hypotheses=(
            AppraisalHypothesis(
                hypothesis_id="hyp:books",
                meaning="寄去成都的书平安到了他手里",
                attribution="user",
                controllability="partly_controllable",
                severity="low",
                weight_bp=10_000,
            ),
        ),
        accepted_at=BASE_TIME - timedelta(hours=3),
        confidence_bp=8000,
        expires_at=BASE_TIME + timedelta(days=7),
        status="active",
        origin=AppraisalOrigin(
            change_id="change:app:books:1",
            transition_id="transition:app:books:1",
            policy_refs=("policy:appraisal.1",),
            accepted_event_ref=app_ref,
            matrix_catalog_version="appraisal-matrix-catalog.1",
            clustering_policy_version="appraisal-clustering-policy.1",
        ),
    )
    impression = _make_private_impression(
        "impression:chengdu-books",
        subject_ref=COUNTERPART_REF,
        summary="寄去成都的那箱书他已经从驿站拿回去了，还顺手回了我一个欠揍的表情包。",
        event_ref=imp_ref,
        last_supported=BASE_TIME - timedelta(hours=2),
        interpretation_refs=("appraisal:appraisal:books:1:hyp:books",),
        source_refs=(obs_ref,),
    )
    bindings = tuple(
        recall_source_binding(
            source_kind="committed_event",
            authority_type=atype,
            ref=ref,
            source_world_revision=rev,
            immutable_hash=_sha256(ref),
        )
        for ref, atype, rev in (
            (obs_ref, "ObservationRecorded", 1),
            (app_ref, "AppraisalAccepted", 2),
            (imp_ref, "PrivateImpressionAccepted", 3),
        )
    )
    cursor = RecallCursor(world_revision=10, deliberation_revision=1, ledger_sequence=10)
    docs = RecallCorpusCompiler().compile(
        cursor=cursor,
        actor_ref=ACTOR_REF,
        subject_refs=(ACTOR_REF, COUNTERPART_REF),
        sources=RecallCorpusSources(
            reflection_appraisals=(appraisal,),
            private_impressions=(impression,),
            authority_bindings=bindings,
        ),
    )
    imp_docs = [d for d in docs if d.source_item_ref == "impression:chengdu-books"]
    assert len(imp_docs) == 1
    assert imp_docs[0].privacy_class == "private"

    # Reachable by internal companion recall at viewer_privacy_ceiling="private"
    index = InMemoryRecallIndex(embedding=FeatureHashRecallEmbedding())
    index.rebuild(cursor=cursor, documents=docs)
    snap = index.snapshot()
    internal_hits = snap.search(
        RecallQuery(
            query_text="寄去成都的那箱书 驿站",
            cursor=cursor,
            actor_ref=ACTOR_REF,
            subject_refs=(ACTOR_REF, COUNTERPART_REF),
            viewer_privacy_ceiling="private",
            at=BASE_TIME,
            limit=6,
            accessibility_seed="wave3-internal",
        )
    ).hits
    assert any(h.document.source_item_ref == "impression:chengdu-books" for h in internal_hits)

    # Strictly blocked at EVERY external / shareable / personal ceiling!
    for lower_ceiling in ("public", "shareable", "personal"):
        lower_hits = snap.search(
            RecallQuery(
                query_text="寄去成都的那箱书 驿站",
                cursor=cursor,
                actor_ref=ACTOR_REF,
                subject_refs=(ACTOR_REF, COUNTERPART_REF),
                viewer_privacy_ceiling=lower_ceiling,
                at=BASE_TIME,
                limit=6,
                accessibility_seed=f"wave3-{lower_ceiling}",
            )
        ).hits
        assert not any(
            h.document.source_item_ref == "impression:chengdu-books" for h in lower_hits
        ), f"private_impression leaked at ceiling={lower_ceiling}"


def test_recall_corpus_memory_understandings_include_counterpart_subject_refs() -> None:
    cand_self = _make_memory_candidate(
        "mc:self:exp",
        source_kind="experience",
        source_id="exp:self:1",
        authority_event_ref="event:exp:self:1",
        authority_world_revision=2,
    )
    cand_cp_fact = _make_memory_candidate(
        "mc:cp:fact",
        source_kind="fact",
        source_id="fact:cp:1",
        authority_event_ref="event:fact:cp:1",
        authority_world_revision=3,
    )
    cp_fact_item = FactRecallItem(
        fact_id="fact:cp:1",
        subject_ref=COUNTERPART_REF,
        predicate_code="routine.late_night",
        source_excerpt="他经常熬夜调试代码",
        confidence_bp=8500,
        privacy_class="private",
        occurred_at=BASE_TIME - timedelta(days=2),
        committed_at=BASE_TIME - timedelta(days=2),
        updated_at=BASE_TIME - timedelta(days=2),
        accepted_fact_event_ref="event:fact:cp:1",
        accepted_fact_world_revision=3,
        accepted_fact_payload_hash=_sha256("event:fact:cp:1"),
        observation_event_ref="event:obs:cp:1",
        observation_world_revision=2,
        observation_event_payload_hash=_sha256("event:obs:cp:1"),
        source_observation_id="obs:cp:1",
        assertion_payload_ref="payload:obs:cp:1",
        assertion_payload_hash=_sha256("payload:obs:cp:1"),
    )

    u_self = _make_understanding_version(
        1,
        facet="private_self",
        summary="这阵子早睡早起后白天画图效率明显高了很多。",
        selected_at=BASE_TIME - timedelta(hours=5),
        sources=(cand_self,),
        receipt_ref="event:mu:receipt:1",
    )
    u_callback = _make_understanding_version(
        2,
        facet="shared_callback",
        summary="天冷拎热奶茶到宿舍楼下成了两人一提就笑的共同小梗。",
        selected_at=BASE_TIME - timedelta(hours=4),
        sources=(cand_self,),
        receipt_ref="event:mu:receipt:2",
    )
    u_wishlist = _make_understanding_version(
        3,
        facet="shared_wishlist",
        summary="两人随口聊过以后去成都喝老蹄花汤的轻畅想。",
        selected_at=BASE_TIME - timedelta(hours=3),
        sources=(cand_self,),
        receipt_ref="event:mu:receipt:3",
    )
    u_curiosity = _make_understanding_version(
        4,
        facet="open_curiosity",
        summary="心里一直有点好奇他老家那条老街夏天晚上是什么样。",
        selected_at=BASE_TIME - timedelta(hours=2),
        sources=(cand_self,),
        receipt_ref="event:mu:receipt:4",
    )
    u_portrait = _make_understanding_version(
        5,
        facet="counterpart_portrait",
        summary="他嘴硬但真遇上冷天还是会偷偷记着替我带热饮。",
        selected_at=BASE_TIME - timedelta(hours=2),
        sources=(cand_self,),
        receipt_ref="event:mu:receipt:5",
    )
    u_habit = _make_understanding_version(
        6,
        facet="relational_habit",
        summary="两人平时互损斗嘴很轻松，有事也会直说。",
        selected_at=BASE_TIME - timedelta(hours=2),
        sources=(cand_self,),
        receipt_ref="event:mu:receipt:6",
    )
    u_subj_rel = _make_understanding_version(
        7,
        facet="subjective_relationship",
        summary="这阵子聊下来觉得跟他说话越来越自在。",
        selected_at=BASE_TIME - timedelta(hours=2),
        sources=(cand_cp_fact,),
        receipt_ref="event:mu:receipt:7",
    )
    # p*-sourced cherished_object with empty candidate sources, anchored via context_source_refs + context_subject_refs
    u_from_impression = _make_understanding_version(
        8,
        facet="cherished_object",
        summary="寄去成都的那箱书和里面的明信片一直是我们之间的纪念。",
        selected_at=BASE_TIME - timedelta(hours=1),
        sources=(),
        context_source_refs=("event:pi:books:accepted",),
        context_subject_refs=(COUNTERPART_REF,),
        receipt_ref="event:mu:receipt:8",
    )
    # Non-dyadic facet name, but sourced from a counterpart fact candidate -> still counterpart-linked!
    u_from_cp_fact = _make_understanding_version(
        9,
        facet="private_self",
        summary="看他总熬夜写代码，我也提醒自己别跟着晚睡。",
        selected_at=BASE_TIME - timedelta(minutes=30),
        sources=(cand_cp_fact,),
        receipt_ref="event:mu:receipt:9",
    )

    understandings = (
        u_self,
        u_callback,
        u_wishlist,
        u_curiosity,
        u_portrait,
        u_habit,
        u_subj_rel,
        u_from_impression,
        u_from_cp_fact,
    )
    sources_stub = RecallCorpusSources(
        relevant_facts=(cp_fact_item,),
        memory_understandings=understandings,
    )
    req_refs = required_recall_authority_refs(sources_stub)
    assert "event:pi:books:accepted" in req_refs

    rev_by_ref = {
        "event:fact:cp:1": 3,
        "event:obs:cp:1": 2,
    }
    authority_bindings = tuple(
        recall_source_binding(
            source_kind="committed_event",
            authority_type=(
                "FactCommitted"
                if ref == "event:fact:cp:1"
                else "ObservationRecorded"
                if ref == "event:obs:cp:1"
                else "TriggerProcessCompleted"
            ),
            ref=ref,
            source_world_revision=rev_by_ref.get(ref, 5),
            immutable_hash=_sha256(ref),
        )
        for ref in sorted(req_refs)
    )
    cursor = RecallCursor(world_revision=20, deliberation_revision=1, ledger_sequence=20)
    docs = RecallCorpusCompiler().compile(
        cursor=cursor,
        actor_ref=ACTOR_REF,
        subject_refs=(ACTOR_REF, COUNTERPART_REF),
        sources=RecallCorpusSources(
            relevant_facts=(cp_fact_item,),
            memory_understandings=understandings,
            authority_bindings=authority_bindings,
        ),
    )
    by_item_ref = {d.source_item_ref: d for d in docs}

    # Pure self-only understanding remains actor-only
    assert by_item_ref[u_self.version_ref].subject_refs == (ACTOR_REF,)

    # All dyadic-faceted AND counterpart-sourced understandings include COUNTERPART_REF alongside ACTOR_REF
    for u in (
        u_callback,
        u_wishlist,
        u_curiosity,
        u_portrait,
        u_habit,
        u_subj_rel,
        u_from_impression,
        u_from_cp_fact,
    ):
        assert by_item_ref[u.version_ref].subject_refs == (ACTOR_REF, COUNTERPART_REF), (
            f"expected dyadic subject_refs for facet={u.facet} ({u.version_ref})"
        )

    # Counterpart-anchored recall query retrieves dyadic MemoryUnderstanding docs (e.g., cherished_object & shared_callback)
    # while excluding pure self-only u_self!
    index = InMemoryRecallIndex(embedding=FeatureHashRecallEmbedding())
    index.rebuild(cursor=cursor, documents=docs)
    snap = index.snapshot()
    cp_hits = snap.search(
        RecallQuery(
            query_text="寄去成都的那箱书 明信片 热奶茶",
            cursor=cursor,
            actor_ref=ACTOR_REF,
            subject_refs=(COUNTERPART_REF,),
            viewer_privacy_ceiling="private",
            at=BASE_TIME,
            limit=8,
            accessibility_seed="wave3-cp-query",
        )
    ).hits
    hit_refs = {h.document.source_item_ref for h in cp_hits}
    assert u_from_impression.version_ref in hit_refs
    assert u_callback.version_ref in hit_refs
    assert u_self.version_ref not in hit_refs


def test_structured_role_memory_consolidation_accepts_p_and_d_quote_handles_and_keeps_prefix_order() -> None:
    from companion_daemon.world_v2.character_interior.contracts import (
        FACET_NAMES,
        InnerLifeSnapshot,
        _InteriorBinding,
        _InteriorCapabilityManifest,
        _InteriorContextView,
        _InteriorFacet,
        _InteriorSourceInventoryItem,
        _canonical_json as _ci_canonical,
        _digest as _ci_digest,
    )
    from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
    from companion_daemon.world_v2.schemas import ProjectionCursor

    raw_response = _canonical_json(
        {
            "status": "decision",
            "summary": "复核候选并记下寄书与蹄花汤畅想。",
            "attended_source_refs": ["p0", "d0"],
            "decision": {
                "payload": {
                    "choices": {"m0": {"disposition": "retain", "next_review_hours": 72}},
                    "understandings": [
                        {
                            "disposition": "retain",
                            "predecessor_tokens": [],
                            "facet": "cherished_object",
                            "summary": "寄去成都的那箱书和明信片已经签收了。",
                            "confidence_bp": 8000,
                            "evidence_quotes": [{"quote_ref": "p0.q0"}],
                        },
                        {
                            "disposition": "retain",
                            "predecessor_tokens": [],
                            "facet": "shared_wishlist",
                            "summary": "两人随口约了以后一起去吃老蹄花汤，目前只是轻松畅想。",
                            "confidence_bp": 7500,
                            "evidence_quotes": [{"quote_ref": "d0.q0"}],
                        },
                    ],
                }
            },
        }
    )

    class _DummyModel:
        model = "glm-5.3-flash"
        supports_required_tool_choice = True
        supports_strict_tool_choice = True

        async def complete(self, messages, *, temperature=0.8):
            return raw_response

        async def complete_json(self, messages, *, temperature=0.8, tools=None, tool_choice=None):
            return raw_response

        async def complete_json_with_usage(
            self, messages, *, temperature=0.8, tools=None, tool_choice=None
        ):
            return raw_response, {"prompt_tokens": 200, "completion_tokens": 80}

    cap_payload = {
        "source_binding": HOST_SOURCE_BINDING,
        "understanding_contract": UNDERSTANDING_CONTRACT,
        "offered_tokens": ["m0"],
        "understanding_tokens": [],
        "understanding_source_tokens": ["m0", "p0", "d0"],
        "attention_token_map": {
            "m0": "event:m0",
            "p0": "event:p0",
            "d0": "event:d0",
        },
        "memories": [
            {
                "token": "m0",
                "candidate": {"candidate_id": "mc:0"},
                "reading": {"source_excerpts": [{"text": "复习排班的候选记忆"}]},
            }
        ],
        "related_memories": [],
        "related_impressions": [
            {
                "token": "p0",
                "reading": {
                    "source_excerpts": [
                        {"text": "寄去成都的书他已经签收了，还专门夸了明信片。"}
                    ]
                },
            }
        ],
        "related_dialogues": [
            {
                "token": "d0",
                "reading": {
                    "source_excerpts": [
                        {"text": "他：下次一起去吃老蹄花汤\n我：好啊你带路"}
                    ]
                },
            }
        ],
        "standing_understandings": [],
        "understanding_instruction": UNDERSTANDING_INSTRUCTION,
    }
    cap_json = _canonical_json(cap_payload)
    manifest = _InteriorCapabilityManifest(
        capability_ref="capability:memory_consolidation:test",
        capability_kind="memory_consolidation",
        payload_json=cap_json,
        payload_hash="sha256:" + _sha256(cap_json),
        source_refs=("event:m0", "event:p0", "event:d0"),
    )
    materials = {
        "stable_self": [{"text": "普通大学生女生。", "source_ref": "core:companion"}],
        "relationship": [{"subject_ref": COUNTERPART_REF, "source_ref": "relationship:user:geoff"}],
    }
    inv = tuple(
        _InteriorSourceInventoryItem(
            source_ref=ref,
            scope=scope,
            content_hash=_ci_digest(val),
        )
        for ref, scope, val in (
            ("core:companion", "stable_self", materials["stable_self"][0]),
            ("relationship:user:geoff", "relationship", materials["relationship"][0]),
            ("event:m0", "capability_evidence", {"ref": "event:m0"}),
            ("event:p0", "capability_evidence", {"ref": "event:p0"}),
            ("event:d0", "capability_evidence", {"ref": "event:d0"}),
        )
    )
    sit = _InteriorContextView(
        availability="available",
        payload_json=_ci_canonical({"activity": "在书桌前整理笔记"}),
        source_refs=("core:companion",),
        content_hash=_ci_digest({"activity": "在书桌前整理笔记"}),
    )
    cont = _InteriorContextView(
        availability="available",
        payload_json=_ci_canonical({"note": "日常"}),
        source_refs=("core:companion",),
        content_hash=_ci_digest({"note": "日常"}),
    )
    facets = tuple(
        _InteriorFacet(
            name=n,
            availability="available",
            payload_json=_ci_canonical({"s": n}),
            source_refs=("core:companion",),
            content_hash=_ci_digest({"s": n}),
        )
        for n in FACET_NAMES
    )
    snapshot = InnerLifeSnapshot.create(
        availability="available",
        world_id=WORLD_ID,
        actor_ref=ACTOR_REF,
        cursor=ProjectionCursor(world_revision=5, deliberation_revision=1, ledger_sequence=5),
        logical_time=BASE_TIME,
        situation=sit,
        continuity=cont,
        facet_views=facets,
        materials=materials,
        source_refs=tuple(i.source_ref for i in inv),
        source_inventory=inv,
        viewer_scope=_InteriorBinding.available(f"character_interior:{ACTOR_REF}"),
        privacy_scope=_InteriorBinding.available("private"),
        capability_scope=_InteriorBinding.available("character_interior"),
        context_compiler=_InteriorBinding.available("test.1"),
        snapshot_compiler=_InteriorBinding.available("test.1"),
        truncation=_InteriorBinding.available({"truncated": False}),
    )
    req = _InteriorRoleRequest(
        inner_turn_id="turn:mc:wave3",
        phase="consider",
        subject_ref="subject:mc:wave3",
        trigger_ref="memory-review-job:" + "a" * 64,
        purpose="memory_consolidation",
        context_note="wave3 test",
        subject_source_refs=("core:companion",),
        capability_manifest=manifest,
        snapshot=snapshot,
        recall_completed=True,
        source_reference_contract="pinned-role-sources.1",
    )
    faculty = StructuredCharacterRoleFaculty(
        model=_DummyModel(),
        model_id="glm-5.3-flash",
        reference_wire=True,
    )
    contract = faculty._resolve_contract(req)
    msgs, _tool, _bindings = faculty._prepare_request(req, contract=contract)
    user_payload = json.loads(msgs[1]["content"])
    keys = list(user_payload.keys())
    assert "purpose_instruction" in keys
    assert keys.index("purpose_instruction") < keys.index("inner_life_snapshot")
    assert "related_impressions" in user_payload["purpose_instruction"]
    assert "related_dialogues" in user_payload["purpose_instruction"]
    cap_wire = user_payload["capability_manifest"]["payload"]
    assert "p0.q0" in cap_wire["quote_options"]
    assert "d0.q0" in cap_wire["quote_options"]

    # Validate a full structured role JSON response citing p0.q0 & d0.q0 via StructuredCharacterRoleFaculty.consider
    result = asyncio.run(faculty.consider(req))
    assert result["status"] == "decision"
    assert "event:p0" in result["attended_source_refs"]
    assert "event:d0" in result["attended_source_refs"]
    assert len(result["decision"]["payload"]["understandings"]) == 2
    assert [u["facet"] for u in result["decision"]["payload"]["understandings"]] == [
        "cherished_object",
        "shared_wishlist",
    ]


# ===========================================================================
# Wave 3.1 Regression Tests (Bug #1: 45+ source_refs & Bug #4: NPC isolation)
# ===========================================================================


def test_wave31_consolidation_drain_one_handles_45_plus_source_refs_end_to_end(
    tmp_path,
    monkeypatch,
) -> None:
    """Bug #1 regression: full epoch2-scale consolidation batch (1 clock + 8 m* + 8 k*
    + 8 u* + 6 p* + 4x4 d* = 47 unique source_refs) must run _open() + drain_one()
    end-to-end with zero ValidationError and commit valid MemoryUnderstanding records.
    Also verifies >64 source_refs cap and clean technical_failure recovery on error.
    """
    from companion_daemon.world_v2.memory_consolidation_runtime import (
        MAX_CONSOLIDATION_SOURCE_REFS,
        _bounded_consolidation_source_refs,
    )

    db_path = tmp_path / "wave31_full_batch.sqlite"
    ledger = SQLiteWorldLedger(path=db_path, world_id=WORLD_ID)
    store = SQLiteImmutableLifeContentStore(path=str(db_path), world_id=WORLD_ID)

    def _commit(events: tuple[WorldEvent, ...], commit_id: str) -> None:
        proj = ledger.project()
        ledger.commit(
            events,
            commit_id=commit_id,
            expected_world_revision=proj.world_revision,
            expected_deliberation_revision=proj.deliberation_revision,
        )

    def _ev(
        event_id: str,
        event_type: str,
        payload: dict[str, object],
        *,
        at: datetime,
        cause: str | None = None,
        actor: str = ACTOR_REF,
        source: str = "test:wave31",
    ) -> WorldEvent:
        pj = _canonical_json(payload)
        idem = (
            domain_idempotency_key(
                world_id=WORLD_ID,
                event_type=event_type,
                payload=payload,
            )
            or f"idem:{event_id}"
        )
        return WorldEvent(
            schema_version="world-v2.1",
            event_id=event_id,
            world_id=WORLD_ID,
            event_type=event_type,
            idempotency_key=idem,
            actor=actor,
            source=source,
            logical_time=at,
            created_at=at,
            trace_id="trace:wave31",
            causation_id=cause or f"cause:{event_id}",
            correlation_id="corr:wave31",
            payload_json=pj,
            payload_hash=_sha256(pj),
        )

    def _seed_active_fact_candidate(
        target_ledger: SQLiteWorldLedger,
        *,
        idx: int,
        at: datetime,
        review_due_at: datetime | None,
        tag_prefix: str = "wave31",
    ) -> tuple[str, MemoryCandidateProjection]:
        def _c(evs: tuple[WorldEvent, ...], cid: str) -> None:
            pr = target_ledger.project()
            target_ledger.commit(
                evs,
                commit_id=cid,
                expected_world_revision=pr.world_revision,
                expected_deliberation_revision=pr.deliberation_revision,
            )

        obs_id = f"obs:{tag_prefix}:{idx:02d}"
        obs_ev_id = f"event:obs:{tag_prefix}:{idx:02d}"
        text = f"测试日常记录第{idx:02d}条，记着去成都吃蹄花汤和书店逛逛。"
        obs_payload = {
            "schema_version": "world-v2.1",
            "observation_kind": "message",
            "observation_id": obs_id,
            "world_id": WORLD_ID,
            "logical_time": at.isoformat(),
            "created_at": at.isoformat(),
            "trace_id": "trace:wave31",
            "causation_id": f"cause:obs:{tag_prefix}:{idx:02d}",
            "correlation_id": "corr:wave31",
            "source": "qq",
            "source_event_id": f"qq:{tag_prefix}:{idx:02d}",
            "actor": COUNTERPART_REF,
            "channel": "qq",
            "payload_ref": f"payload:obs:{tag_prefix}:{idx:02d}",
            "payload_hash": _sha256(text),
            "text": text,
            "received_at": at.isoformat(),
        }
        _c(
            (
                _ev(
                    obs_ev_id,
                    "ObservationRecorded",
                    obs_payload,
                    at=at,
                    cause=f"cause:obs:{tag_prefix}:{idx:02d}",
                    actor=COUNTERPART_REF,
                    source="qq",
                ),
            ),
            f"commit:obs:{tag_prefix}:{idx:02d}",
        )
        proj = target_ledger.project()
        obs_ref = next(e for e in proj.committed_world_event_refs if e.event_id == obs_ev_id)
        pred_code = "preference.likes"
        fact_ev_ref = EvidenceRef(
            ref_id=obs_id,
            evidence_type="observed_message",
            claim_purpose="current_fact",
            source_world_revision=obs_ref.world_revision,
            immutable_hash=obs_ref.payload_hash,
        )
        fact_vals = FactValues(
            subject_ref=COUNTERPART_REF,
            predicate_code=pred_code,
            cardinality="set",
            conflict_key=fact_conflict_key(subject_ref=COUNTERPART_REF, predicate_code=pred_code),
            value_ref=f"value:{tag_prefix}:{idx:02d}",
            value_hash=_sha256(text),
            assertion_binding=FactAssertionBinding(
                source_kind="observed_message",
                source_ref=obs_id,
                asserted_subject_ref=COUNTERPART_REF,
                actor_ref=COUNTERPART_REF,
                channel="qq",
                payload_ref=f"payload:obs:{tag_prefix}:{idx:02d}",
                content_payload_hash=_sha256(text),
            ),
            anchor_evidence_refs=(fact_ev_ref,),
            source_evidence_refs=(fact_ev_ref,),
            confidence_bp=9000,
            privacy_class="private",
            status="active",
        )
        fact_ev_id = f"event:fact:{tag_prefix}:{idx:02d}"
        fact_origin = FactOrigin(
            change_id=f"change:fact:{tag_prefix}:{idx:02d}",
            transition_id=f"transition:fact:{tag_prefix}:{idx:02d}",
            policy_refs=("policy:fact-v1",),
            accepted_event_ref=fact_ev_id,
        )
        fact_proj = FactProjection(
            fact_id=f"fact:{tag_prefix}:{idx:02d}",
            entity_revision=1,
            semantic_fingerprint=fact_semantic_fingerprint(
                subject_ref=fact_vals.subject_ref,
                predicate_code=fact_vals.predicate_code,
                cardinality=fact_vals.cardinality,
                conflict_key=fact_vals.conflict_key,
                value_hash=fact_vals.value_hash,
                assertion_binding=fact_vals.assertion_binding,
                anchor_evidence_refs=fact_vals.anchor_evidence_refs,
                policy_refs=fact_origin.policy_refs,
            ),
            values=fact_vals,
            origin=fact_origin,
            committed_at=at,
            updated_at=at,
        )
        f_raw = {
            "change_id": fact_origin.change_id,
            "transition_id": fact_origin.transition_id,
            "expected_entity_revision": 0,
            "evidence_refs": (fact_ev_ref,),
            "policy_refs": fact_origin.policy_refs,
            "acceptance_id": f"acceptance:fact:{tag_prefix}:{idx:02d}",
            "proposal_id": f"proposal:fact:{tag_prefix}:{idx:02d}",
            "evaluated_world_revision": proj.world_revision,
            "accepted_change_hash": "0" * 64,
            "operation": "commit",
            "fact_before": None,
            "fact_after": fact_proj,
        }
        f_raw["accepted_change_hash"] = fact_mutation_hash(FactChangedPayload.model_construct(**f_raw))
        f_mut = FactChangedPayload.model_validate(f_raw)
        f_prop = FactProposalProjection(
            proposal_id=f_mut.proposal_id,
            proposal_encoding="typed-authority-v1",
            authority_contract_ref="proposal-contract:fact.1",
            transition_kind="commit",
            change_id=f_mut.change_id,
            transition_id=f_mut.transition_id,
            evaluated_world_revision=f_mut.evaluated_world_revision,
            expected_entity_revision=0,
            proposed_change_hash=f_mut.accepted_change_hash,
            evidence_refs=f_mut.evidence_refs,
            policy_refs=fact_origin.policy_refs,
            proposed_mutation=FactProposedMutation(
                event_type="FactCommitted",
                payload_json=_canonical_json(f_mut.model_dump(mode="json")),
            ),
        )
        ev_fp = _ev(f"event:prop:fact:{tag_prefix}:{idx:02d}", "ProposalRecorded", f_prop.model_dump(mode="json"), at=at)
        ev_fa = _ev(
            f"event:acc:fact:{tag_prefix}:{idx:02d}",
            "AcceptanceRecorded",
            {
                "acceptance_id": f_mut.acceptance_id,
                "status": "accepted",
                "proposal_id": f_mut.proposal_id,
                "evaluated_world_revision": f_mut.evaluated_world_revision,
                "accepted_change_id": f_mut.change_id,
                "accepted_change_hash": f_mut.accepted_change_hash,
            },
            at=at,
            cause=ev_fp.event_id,
        )
        ev_fc = _ev(fact_ev_id, "FactCommitted", f_mut.model_dump(mode="json"), at=at, cause=ev_fa.event_id)
        _c((ev_fp,), f"commit:fact:prop:{tag_prefix}:{idx:02d}")
        _c((ev_fa, ev_fc), f"commit:fact:eff:{tag_prefix}:{idx:02d}")

        proj = target_ledger.project()
        fact_ref = next(e for e in proj.committed_world_event_refs if e.event_id == fact_ev_id)
        fact_vals_hash = _sha256(_canonical_json(fact_proj.values.model_dump(mode="json")))
        binding = MemorySourceBinding(
            source_kind="fact",
            source_id=fact_proj.fact_id,
            source_entity_revision=1,
            authority_event_ref=fact_ref.event_id,
            authority_world_revision=fact_ref.world_revision,
            authority_payload_hash=fact_ref.payload_hash,
            source_values_hash=fact_vals_hash,
        )
        sal = MemorySalienceVector(
            autobiographical_relevance_bp=7000,
            relationship_relevance_bp=6500,
            emotional_residue_bp=6000,
            unfinished_business_bp=4000,
            recurrence_bp=5000,
            novelty_bp=5500,
            future_utility_bp=6000,
            world_continuity_bp=5000,
            matrix_version="memory-salience-matrix.1",
            matrix_digest=MEMORY_SALIENCE_MATRIX_DIGEST,
        )
        pending_vals = MemoryCandidateValues(
            cue_kind="relationship",
            summary_ref=f"summary:source:{fact_ref.event_id}",
            summary_payload_hash=fact_ref.payload_hash,
            source_bindings=(binding,),
            consumed_source_authority_ids=(memory_source_authority_id(binding),),
            retention_rationales=("relationship_continuity",),
            salience=sal,
            retrieval_strength_bp=memory_retrieval_strength_bp(sal),
            reinforcement_count=0,
            privacy_ceiling="private",
            status="pending",
        )
        cluster = memory_source_cluster_fingerprint(values=pending_vals, policy_refs=MEMORY_POLICY_REFS)
        pending = MemoryCandidateProjection(
            candidate_id=f"mc:{tag_prefix}:{idx:02d}",
            entity_revision=1,
            semantic_fingerprint=memory_candidate_semantic_fingerprint(
                values=pending_vals, policy_refs=MEMORY_POLICY_REFS
            ),
            source_cluster_fingerprint=cluster,
            source_cluster_lineage=(cluster,),
            values=pending_vals,
            origin=MemoryCandidateOrigin(
                change_id=f"change:mc:{tag_prefix}:open:{idx:02d}",
                transition_id=f"transition:mc:{tag_prefix}:open:{idx:02d}",
                policy_refs=MEMORY_POLICY_REFS,
                accepted_event_ref=f"event:mc:{tag_prefix}:open:{idx:02d}",
            ),
            opened_at=at,
            updated_at=at,
        )
        active_vals = pending_vals.model_copy(
            update={"status": "active", "reviewed_at": at}
        )
        active = pending.model_copy(
            update={
                "entity_revision": 2,
                "values": active_vals,
                "semantic_fingerprint": memory_candidate_semantic_fingerprint(
                    values=active_vals, policy_refs=MEMORY_POLICY_REFS
                ),
                "origin": MemoryCandidateOrigin(
                    change_id=f"change:mc:{tag_prefix}:accept:{idx:02d}",
                    transition_id=f"transition:mc:{tag_prefix}:accept:{idx:02d}",
                    policy_refs=MEMORY_POLICY_REFS,
                    accepted_event_ref=f"event:mc:{tag_prefix}:accept:{idx:02d}",
                ),
            }
        )
        for op, ev_t, before, after, step_tag in (
            ("open", "MemoryCandidateOpened", None, pending, f"open:{tag_prefix}:{idx:02d}"),
            ("accept", "MemoryCandidateAccepted", pending, active, f"accept:{tag_prefix}:{idx:02d}"),
        ):
            raw = {
                "change_id": after.origin.change_id,
                "transition_id": after.origin.transition_id,
                "expected_entity_revision": 0 if before is None else before.entity_revision,
                "evidence_refs": tuple(memory_source_evidence(b) for b in after.values.source_bindings),
                "policy_refs": MEMORY_POLICY_REFS,
                "acceptance_id": f"acceptance:mc:{step_tag}",
                "proposal_id": f"proposal:mc:{step_tag}",
                "evaluated_world_revision": target_ledger.project().world_revision,
                "accepted_change_hash": "0" * 64,
                "operation": op,
                "candidate_before": before,
                "candidate_after": after,
                **{
                    k: None
                    for k in (
                        "revise_kind",
                        "reinforcement_reason",
                        "rejection_reason",
                        "forget_authority",
                        "strength_before_bp",
                        "strength_after_bp",
                        "reinforcement_count_before",
                        "reinforcement_count_after",
                        "policy_version",
                        "policy_digest",
                    )
                },
            }
            raw["accepted_change_hash"] = memory_candidate_mutation_hash(raw)
            mut = MemoryCandidateChangedPayload.model_validate(raw)
            prop = MemoryCandidateProposalProjection(
                proposal_id=mut.proposal_id,
                proposal_encoding="typed-authority-v1",
                authority_contract_ref="proposal-contract:memory-candidate.1",
                transition_kind=op,
                change_id=mut.change_id,
                transition_id=mut.transition_id,
                evaluated_world_revision=mut.evaluated_world_revision,
                expected_entity_revision=mut.expected_entity_revision,
                proposed_change_hash=mut.accepted_change_hash,
                evidence_refs=mut.evidence_refs,
                policy_refs=MEMORY_POLICY_REFS,
                proposed_mutation=MemoryCandidateProposedMutation(
                    event_type=ev_t,
                    payload_json=_canonical_json(mut.model_dump(mode="json")),
                ),
            )
            ev_p = _ev(f"event:prop:mc:{step_tag}", "ProposalRecorded", prop.model_dump(mode="json"), at=at)
            ev_a = _ev(
                f"event:acc:mc:{step_tag}",
                "AcceptanceRecorded",
                {
                    "acceptance_id": mut.acceptance_id,
                    "status": "accepted",
                    "proposal_id": mut.proposal_id,
                    "evaluated_world_revision": mut.evaluated_world_revision,
                    "accepted_change_id": mut.change_id,
                    "accepted_change_hash": mut.accepted_change_hash,
                },
                at=at,
                cause=ev_p.event_id,
            )
            ev_e = _ev(after.origin.accepted_event_ref, ev_t, mut.model_dump(mode="json"), at=at, cause=ev_a.event_id)
            _c((ev_p,), f"commit:mc:prop:{step_tag}")
            _c((ev_a, ev_e), f"commit:mc:eff:{step_tag}")
        return obs_ev_id, active

    # 1. Seed ClockAdvanced
    clock_at = BASE_TIME - timedelta(days=2)
    clock_obs = ClockObservation(
        schema_version="world-v2.1",
        tick_id="tick:wave31:0",
        world_id=WORLD_ID,
        logical_time=clock_at,
        created_at=clock_at,
        trace_id="trace:wave31",
        causation_id="cause:clock:0",
        correlation_id="corr:wave31",
        logical_time_from=clock_at - timedelta(minutes=1),
        logical_time_to=clock_at,
        reason="scheduled_tick",
    )
    _commit(
        (_ev("event:clock:wave31:0", "ClockAdvanced", clock_obs.model_dump(mode="json"), at=clock_at),),
        "commit:clock:wave31:0",
    )

    # 2. Seed 16 active candidates:
    #    - 8 due now (m0..m7) seeded at clock_at (BASE_TIME - 2d -> due at BASE_TIME - 1d <= BASE_TIME)
    #    - 8 future context candidates (k0..k7) seeded at k_at (BASE_TIME - 2h -> due at BASE_TIME + 22h > BASE_TIME)
    all_candidates: list[MemoryCandidateProjection] = []
    obs_event_ids: list[str] = []
    for idx in range(8):
        obs_ev_id, cand = _seed_active_fact_candidate(
            ledger,
            idx=idx,
            at=clock_at,
            review_due_at=None,
        )
        obs_event_ids.append(obs_ev_id)
        all_candidates.append(cand)

    k_at = BASE_TIME - timedelta(hours=2)
    clock_k = ClockObservation(
        schema_version="world-v2.1",
        tick_id="tick:wave31:k",
        world_id=WORLD_ID,
        logical_time=k_at,
        created_at=k_at,
        trace_id="trace:wave31",
        causation_id="cause:clock:k",
        correlation_id="corr:wave31",
        logical_time_from=clock_at,
        logical_time_to=k_at,
        reason="scheduled_tick",
    )
    _commit(
        (_ev("event:clock:wave31:k", "ClockAdvanced", clock_k.model_dump(mode="json"), at=k_at),),
        "commit:clock:wave31:k",
    )
    for idx in range(8, 16):
        obs_ev_id, cand = _seed_active_fact_candidate(
            ledger,
            idx=idx,
            at=k_at,
            review_due_at=None,
        )
        obs_event_ids.append(obs_ev_id)
        all_candidates.append(cand)

    # 3. Advance clock to BASE_TIME so m0..m7 are due (and k0..k7 remain future context candidates)
    clock_now = ClockObservation(
        schema_version="world-v2.1",
        tick_id="tick:wave31:1",
        world_id=WORLD_ID,
        logical_time=BASE_TIME,
        created_at=BASE_TIME,
        trace_id="trace:wave31",
        causation_id="cause:clock:1",
        correlation_id="corr:wave31",
        logical_time_from=k_at,
        logical_time_to=BASE_TIME,
        reason="scheduled_tick",
    )
    _commit(
        (_ev("event:clock:wave31:1", "ClockAdvanced", clock_now.model_dump(mode="json"), at=BASE_TIME),),
        "commit:clock:wave31:1",
    )

    # 4. Seed 6 distinct committed events for p0..p5
    imp_event_refs: list[str] = []
    for p_idx in range(6):
        p_ev_id = f"event:obs:wave31:imp:{p_idx}"
        p_txt = f"私下印象来源第{p_idx}条，记着成都书店和手写明信片。"
        p_payload = {
            "schema_version": "world-v2.1",
            "observation_kind": "message",
            "observation_id": f"obs:wave31:imp:{p_idx}",
            "world_id": WORLD_ID,
            "logical_time": BASE_TIME.isoformat(),
            "created_at": BASE_TIME.isoformat(),
            "trace_id": "trace:wave31",
            "causation_id": f"cause:imp:{p_idx}",
            "correlation_id": "corr:wave31",
            "source": "qq",
            "source_event_id": f"qq:wave31:imp:{p_idx}",
            "actor": COUNTERPART_REF,
            "channel": "qq",
            "payload_ref": f"payload:imp:{p_idx}",
            "payload_hash": _sha256(p_txt),
            "text": p_txt,
            "received_at": BASE_TIME.isoformat(),
        }
        _commit(
            (
                _ev(
                    p_ev_id,
                    "ObservationRecorded",
                    p_payload,
                    at=BASE_TIME,
                    cause=f"cause:imp:{p_idx}",
                    actor=COUNTERPART_REF,
                    source="qq",
                ),
            ),
            f"commit:imp:{p_idx}",
        )
        imp_event_refs.append(p_ev_id)

    proj_now = ledger.project()
    committed_by_id = {e.event_id: e for e in proj_now.committed_world_event_refs}
    stub_impressions = tuple(
        _make_private_impression(
            f"impression:wave31:{p_idx}",
            subject_ref=COUNTERPART_REF if p_idx < 4 else ACTOR_REF,
            summary=f"私下印象第{p_idx}条：寄去成都的书和手写明信片让他挺开心。",
            event_ref=imp_event_refs[p_idx],
            last_supported=BASE_TIME - timedelta(hours=6 - p_idx),
        )
        for p_idx in range(6)
    )

    # 4 dialogue sessions x 4 turns = 16 unique dialogue event refs (using obs_event_ids[0..15])
    stub_turns = []
    for ep_idx in range(4):
        base_t = clock_at + timedelta(hours=ep_idx * 2)
        for t_idx in range(4):
            flat_idx = ep_idx * 4 + t_idx
            ev_ref = committed_by_id[obs_event_ids[flat_idx]]
            sp = "counterpart" if t_idx % 2 == 0 else "companion"
            stub_turns.append(
                RecentDialogueItem(
                    dialogue_id=f"dialogue:wave31:ep{ep_idx}:t{t_idx}",
                    speaker=sp,
                    speaker_ref=COUNTERPART_REF if sp == "counterpart" else ACTOR_REF,
                    text=f"第{ep_idx}段对话第{t_idx}句：有空一起去成都吃蹄花汤。",
                    occurred_at=base_t + timedelta(minutes=t_idx * 2),
                    delivery_state="observed" if sp == "counterpart" else "delivered",
                    sequence=300 + flat_idx,
                    source_claims=(
                        DialogueSourceClaim(
                            authority_event_ref=ev_ref.event_id,
                            authority_world_revision=ev_ref.world_revision,
                            authority_payload_hash=ev_ref.payload_hash,
                        ),
                    ),
                )
            )
    monkeypatch.setattr(
        "companion_daemon.world_v2.memory_consolidation_runtime.RecentDialogueCompiler",
        lambda **_kw: SimpleNamespace(compile=lambda **_ckw: tuple(reversed(stub_turns))),
    )

    # 8 standing understandings u0..u7 referencing k0..k7 (all_candidates[8..15])
    standing_u = tuple(
        _make_understanding_version(
            u_idx,
            facet=f"facet_wave31_{u_idx}",
            summary=f"既有理解第{u_idx}条，跟成都蹄花汤和书店有关。",
            selected_at=BASE_TIME - timedelta(hours=10 - u_idx),
            sources=(all_candidates[8 + u_idx],),
            receipt_ref=f"event:memory-review:completed:wave31:{u_idx}",
        )
        for u_idx in range(8)
    )
    # Mark k0..k7 as already acknowledged so _incremental_due does NOT pull k0..k7 into primary m*!
    from companion_daemon.world_v2.memory_understanding import support_fingerprint

    ack_k = frozenset(support_fingerprint(c) for c in all_candidates[8:])
    standing_snap = UnderstandingSnapshot(
        versions=standing_u,
        active=standing_u,
        acknowledged=ack_k,
        suppressions=(),
        pending_count=8,
        recallable=standing_u,
    )

    real_project = ledger.project

    def _patched_project(*args, **kwargs):
        p = real_project(*args, **kwargs)
        return p.model_copy(update={"private_impressions": stub_impressions})

    monkeypatch.setattr(ledger, "project", _patched_project)

    captured_opportunities = []

    class _FakeInterior47:
        async def consider(self, opportunity):
            captured_opportunities.append(opportunity)
            cap = opportunity.capability_manifest.payload
            # 1 clock + 8 m* + 8 k* + 6 p* + 16 d* + 8 u* = 47 unique source_refs!
            assert len(opportunity.source_refs) == 47
            assert len(cap["offered_tokens"]) == 8
            assert len(cap["related_memories"]) == 8
            assert len(cap["related_impressions"]) == 6
            assert len(cap["related_dialogues"]) == 4
            assert len(cap["standing_understandings"]) == 8
            assert "event:clock:wave31:1" in opportunity.source_refs
            for p_ref in imp_event_refs:
                assert p_ref in opportunity.source_refs
            for o_ref in obs_event_ids:
                assert o_ref in opportunity.source_refs
            for u in standing_u:
                assert u.version_ref in opportunity.source_refs

            wire = {
                "choices": {
                    tok: {"disposition": "retain", "next_review_hours": 72}
                    for tok in cap["offered_tokens"]
                },
                "understandings": [
                    {
                        "disposition": "retain",
                        "predecessor_tokens": [],
                        "facet": "shared_wishlist",
                        "summary": "聊过几次有空一起去成都吃蹄花汤和逛书店，留作轻松畅想。",
                        "confidence_bp": 8000,
                        "evidence_quotes": [{"quote_ref": "p0.q0"}, {"quote_ref": "d0.q0"}],
                    }
                ],
            }
            exp = expand_named_choices(wire, offered_tokens=cap["offered_tokens"])
            exp = expand_quote_handles(exp, capability_payload=cap)
            exp = expand_understanding_dispositions(exp)
            payload = {"contract": CONTRACT, **exp}
            summary_text = "完成47条来源批次复核并记录共同畅想。"
            attended = (imp_event_refs[0], obs_event_ids[0])
            snap_hash = _sha256("snapshot:wave31:47")
            snap_id = f"inner-life-snapshot:sha256:{snap_hash}"
            instant_self = _InstantPrivateSelf(summary=summary_text, attended_source_refs=attended)
            author_lin = _InteriorAuthorLineage(
                model_id="glm-5.3-flash",
                model_version="glm-5.3-flash",
                model_call_id="call:wave31:47",
                request_hash="sha256:" + _sha256("req:wave31:47"),
                response_hash="sha256:" + _sha256("resp:wave31:47"),
                attempt_ordinal=0,
            )
            return InnerDecision(
                inner_turn_id="inner-turn:wave31:47",
                opportunity_ref=opportunity.opportunity_ref,
                actor_ref=ACTOR_REF,
                cursor=opportunity.cursor,
                snapshot_id=snap_id,
                snapshot_hash=snap_hash,
                status="decided",
                summary=summary_text,
                attended_source_refs=attended,
                instant_private_self=instant_self,
                private_self_lineage=_PrivateSelfLineage(
                    relation="single_pass",
                    initial_private_self=instant_self,
                    initial_snapshot_id=snap_id,
                    initial_snapshot_hash=snap_hash,
                    initial_author_lineage=author_lin,
                    final_private_self=instant_self,
                    final_snapshot_id=snap_id,
                    final_snapshot_hash=snap_hash,
                    final_author_lineage=author_lin,
                ),
                decision={
                    "contract": "character-interior-purpose-decision.1",
                    "purpose": "memory_consolidation",
                    "capability_ref": opportunity.capability_manifest.capability_ref,
                    "capability_payload_hash": opportunity.capability_manifest.payload_hash,
                    "source_refs": list(opportunity.source_refs),
                    "payload": payload,
                },
                author_lineage=author_lin,
            )

    runtime = MemoryConsolidationRuntime(
        ledger=ledger,
        character_interior=_FakeInterior47(),
        actor_ref=ACTOR_REF,
        owner_id="worker:wave31",
        content_store=store,
    )
    # Provide standing_snap for _open() & drain_one() so all 8 u* and 8 k* are populated
    monkeypatch.setattr(runtime._understandings, "schedule", lambda _proj: standing_snap)
    monkeypatch.setattr(runtime._understandings, "read", lambda _proj: standing_snap)

    run_result = asyncio.run(runtime.drain_one())
    assert run_result.status == "processed"
    assert run_result.work_status == "reviewed"
    assert len(captured_opportunities) == 1

    # Verify committed understanding is readable cleanly via MemoryUnderstandingReader
    reader = MemoryUnderstandingReader(ledger=ledger, content_store=store, actor_ref=ACTOR_REF)
    committed_snap = reader.read(ledger.project())
    assert len(committed_snap.active) == 1
    created = committed_snap.active[0]
    assert created.facet == "shared_wishlist"
    assert len(created.context_source_refs) <= 24
    # p0 is the freshest impression (imp:5), and d0 is the newest dialogue episode (obs 12..15)
    assert imp_event_refs[-1] in created.context_source_refs
    assert set(obs_event_ids[12:16]).issubset(set(created.context_source_refs))

    # Verify >64 source_refs helper deterministically caps at 64 while preserving all primary refs
    huge_dialogues = [
        {
            "authority_claims": [
                {"authority_event_ref": f"event:diag:ep{ep}:turn{t}"}
                for t in range(15)
            ]
        }
        for ep in range(4)
    ]
    bounded = _bounded_consolidation_source_refs(
        clock_event_ref="event:clock:cap",
        candidates=all_candidates[:8],
        context_candidates=all_candidates[8:16],
        context_impressions=[{"authority_event_ref": f"event:imp:cap:{i}"} for i in range(6)],
        context_dialogues=huge_dialogues,
        understanding_refs=[f"memory-understanding:cap:{i}" for i in range(8)],
    )
    assert len(bounded) == MAX_CONSOLIDATION_SOURCE_REFS == 64
    assert len(set(bounded)) == 64
    assert "event:clock:cap" in bounded
    for ep in range(4):
        assert f"event:diag:ep{ep}:turn0" in bounded
    for i in range(8):
        assert f"memory-understanding:cap:{i}" in bounded

    # Verify InteriorPurposeContext / _memory_opportunity error after claim is cleanly caught (not uncaught crash)
    monkeypatch.setattr(
        "companion_daemon.world_v2.memory_consolidation_runtime._memory_opportunity",
        lambda **_kw: (_ for _ in ()).throw(ValueError("synthetic opportunity construction error")),
    )
    # Re-open a fresh review job by making all_candidates[0] due again via monkeypatched _open
    # Simpler: directly force a fresh clock tick + re-run on a fresh ledger-backed runtime
    db_path2 = tmp_path / "wave31_guarded_err.sqlite"
    ledger2 = SQLiteWorldLedger(path=db_path2, world_id=WORLD_ID)
    store2 = SQLiteImmutableLifeContentStore(path=str(db_path2), world_id=WORLD_ID)
    try:
        ledger2.commit(
            (_ev("event:clock:err:0", "ClockAdvanced", clock_obs.model_dump(mode="json"), at=clock_at),),
            expected_world_revision=0,
            expected_deliberation_revision=0,
            commit_id="commit:clock:err:0",
        )
        _seed_active_fact_candidate(
            ledger2,
            idx=0,
            at=clock_at,
            review_due_at=BASE_TIME - timedelta(hours=1),
            tag_prefix="err",
        )
        p2 = ledger2.project()
        clock_err_now = clock_now.model_copy(update={"logical_time_from": clock_at})
        ledger2.commit(
            (_ev("event:clock:err:1", "ClockAdvanced", clock_err_now.model_dump(mode="json"), at=BASE_TIME),),
            expected_world_revision=p2.world_revision,
            expected_deliberation_revision=p2.deliberation_revision,
            commit_id="commit:clock:err:1",
        )
        rt_err = MemoryConsolidationRuntime(
            ledger=ledger2,
            character_interior=_FakeInterior47(),
            actor_ref=ACTOR_REF,
            owner_id="worker:wave31:err",
            content_store=store2,
        )
        err_res = asyncio.run(rt_err.drain_one())
        assert err_res.status == "processed"
        assert err_res.work_status == "technical_failure"
    finally:
        ledger2.close()
        ledger.close()


def test_wave31_recall_corpus_subjective_relationship_isolates_npc_without_hardcoding() -> None:
    """Bug #4 regression: NPC-only subjective_relationship understandings (even without
    explicit npc:* in subject_refs, matching real epoch2 prehistory/campus experience rows)
    must NOT be tagged with 'user:geoff'; counterpart subjective_relationship and strictly
    dyadic facets MUST be tagged with 'user:geoff'.
    """
    from companion_daemon.world_v2.life_content import (
        LifeContentExcerpt,
        RecentExperienceContextItem,
    )
    from companion_daemon.world_v2.schemas import (
        ExperienceOccurrenceSettlementBinding,
        ExperienceOrigin,
        ExperienceValues,
        experience_semantic_fingerprint,
    )

    cand_prehistory_npc = _make_memory_candidate(
        "mc:prehistory:npc",
        source_kind="prehistory",
        source_id="prehistory-record:past-friend-g20",
        authority_event_ref="event:prehistory:past-friend",
        authority_world_revision=2,
    )
    cand_campus_no_npc_ref = _make_memory_candidate(
        "mc:exp:campus-no-npc-ref",
        source_kind="experience",
        source_id="experience:character-life-response:campus-1",
        authority_event_ref="event:character-life-experience:campus-1",
        authority_world_revision=3,
    )
    cand_campus_with_npc_ref = _make_memory_candidate(
        "mc:exp:campus-with-npc",
        source_kind="experience",
        source_id="experience:character-life-response:campus-npc-1",
        authority_event_ref="event:character-life-experience:campus-npc-1",
        authority_world_revision=4,
    )
    cand_cp_interaction_exp = _make_memory_candidate(
        "mc:exp:counterpart-ix",
        source_kind="experience",
        source_id="experience:life-aftermath:counterpart-ix-abc123",
        authority_event_ref="event:life-aftermath:experience:counterpart-ix-abc123",
        authority_world_revision=5,
    )
    cand_cp_fact = _make_memory_candidate(
        "mc:fact:cp-rel",
        source_kind="fact",
        source_id="fact:cp:rel:1",
        authority_event_ref="event:fact:cp:rel:1",
        authority_world_revision=6,
    )

    cp_fact_item = FactRecallItem(
        fact_id="fact:cp:rel:1",
        subject_ref=COUNTERPART_REF,
        predicate_code="routine.reply_rhythm",
        source_excerpt="他忙起来回消息没那么及时，但看到还是会认真接茬",
        confidence_bp=8500,
        privacy_class="private",
        occurred_at=BASE_TIME - timedelta(days=2),
        committed_at=BASE_TIME - timedelta(days=2),
        updated_at=BASE_TIME - timedelta(days=2),
        accepted_fact_event_ref="event:fact:cp:rel:1",
        accepted_fact_world_revision=6,
        accepted_fact_payload_hash=_sha256("event:fact:cp:rel:1"),
        observation_event_ref="event:obs:cp:rel:1",
        observation_world_revision=5,
        observation_event_payload_hash=_sha256("event:obs:cp:rel:1"),
        source_observation_id="obs:cp:rel:1",
        assertion_payload_ref="payload:obs:cp:rel:1",
        assertion_payload_hash=_sha256("payload:obs:cp:rel:1"),
    )
    npc_exp_vals = ExperienceValues(
        summary_ref="content:campus-npc-1",
        summary_payload_hash=_sha256("社团分工表的事当面说清了"),
        participant_refs=(ACTOR_REF, "npc:roommate-lin"),
        occurred_from=BASE_TIME - timedelta(days=1),
        occurred_to=BASE_TIME - timedelta(days=1) + timedelta(hours=1),
        privacy_class="private",
        source_bindings=(
            ExperienceOccurrenceSettlementBinding(
                occurrence_id="occ:campus-npc-1",
                occurrence_entity_revision=1,
                result_id="result:campus-npc-1",
                result_payload_ref="payload:campus-npc-1",
                result_payload_hash=_sha256("payload:campus-npc-1"),
                authority_event_ref="event:character-life-experience:campus-npc-1",
                authority_world_revision=4,
                authority_payload_hash=_sha256("event:character-life-experience:campus-npc-1"),
            ),
        ),
    )
    npc_exp_origin = ExperienceOrigin(
        change_id="change:exp:campus-npc-1",
        transition_id="transition:exp:campus-npc-1",
        policy_refs=("policy:experience-v1",),
        accepted_event_ref="event:character-life-experience:campus-npc-1",
    )
    npc_exp_item = RecentExperienceContextItem(
        experience_id="experience:character-life-response:campus-npc-1",
        entity_revision=1,
        semantic_fingerprint=experience_semantic_fingerprint(
            values=npc_exp_vals, policy_refs=npc_exp_origin.policy_refs
        ),
        values=npc_exp_vals,
        origin=npc_exp_origin,
        content=LifeContentExcerpt(
            content_id="content-id:campus-npc-1",
            content_kind="experience_summary",
            content_ref="content:campus-npc-1",
            content_payload_hash=_sha256("社团分工表的事当面说清了"),
            text="社团分工表的事当面说清了",
            truncated=False,
            privacy_class="private",
            source_entity_id="experience:character-life-response:campus-npc-1",
            source_entity_revision=1,
            authority_event_ref="event:character-life-experience:campus-npc-1",
            authority_world_revision=4,
            authority_payload_hash=_sha256("event:character-life-experience:campus-npc-1"),
            descriptor_event_ref="event:life-desc:campus-npc-1",
            descriptor_world_revision=4,
            descriptor_payload_hash=_sha256("event:life-desc:campus-npc-1"),
        ),
    )

    # 1. NPC-only subjective_relationship (prehistory, NO npc:* in subject_refs) -> actor only!
    u_npc_prehistory = _make_understanding_version(
        101,
        facet="subjective_relationship",
        summary="当年方案落选那次我没道歉，后来在公园当面讲清楚了，剩下的顺其自然。",
        selected_at=BASE_TIME - timedelta(hours=6),
        sources=(cand_prehistory_npc,),
        receipt_ref="event:mu:w31:101",
    )
    # 2. NPC-only subjective_relationship (campus experience, NO npc:* in subject_refs) -> actor only!
    u_npc_campus_no_ref = _make_understanding_version(
        102,
        facet="subjective_relationship",
        summary="社团排班和分工那摊事，不在群里起哄，周五前当面把规矩说清楚。",
        selected_at=BASE_TIME - timedelta(hours=5),
        sources=(cand_campus_no_npc_ref,),
        receipt_ref="event:mu:w31:102",
    )
    # 3. NPC-only subjective_relationship (experience with npc:roommate-lin participant) -> actor + npc, NO user!
    u_npc_campus_with_ref = _make_understanding_version(
        103,
        facet="subjective_relationship",
        summary="分工表那摊撞复习的盯场我可以接，但期末前那周得给个准话。",
        selected_at=BASE_TIME - timedelta(hours=4),
        sources=(cand_campus_with_npc_ref,),
        receipt_ref="event:mu:w31:103",
    )
    # 4. Counterpart subjective_relationship (backed by counterpart-ix experience) -> actor + user:geoff!
    u_cp_ix_rel = _make_understanding_version(
        104,
        facet="subjective_relationship",
        summary="他直接点热外卖到楼下这种行动派的在意我心里受用。",
        selected_at=BASE_TIME - timedelta(hours=3),
        sources=(cand_cp_interaction_exp,),
        receipt_ref="event:mu:w31:104",
    )
    # 5. Counterpart subjective_relationship (backed by counterpart fact) -> actor + user:geoff!
    u_cp_fact_rel = _make_understanding_version(
        105,
        facet="subjective_relationship",
        summary="他回消息的节奏跟我不太一样，但认真接茬的时候还是挺自在。",
        selected_at=BASE_TIME - timedelta(hours=2),
        sources=(cand_cp_fact,),
        receipt_ref="event:mu:w31:105",
    )
    # 6. Counterpart subjective_relationship (backed by dialogue/context_subject_refs) -> actor + user:geoff!
    u_cp_ctx_rel = _make_understanding_version(
        106,
        facet="subjective_relationship",
        summary="聊了几回之后，斗嘴的分寸越来越合拍。",
        selected_at=BASE_TIME - timedelta(hours=1),
        sources=(),
        context_source_refs=("event:obs:w31:chat:1",),
        context_subject_refs=(COUNTERPART_REF,),
        receipt_ref="event:mu:w31:106",
    )
    # 7. Strictly dyadic facets -> MUST still receive user:geoff even without explicit fact!
    strict_dyadic_units = [
        _make_understanding_version(
            200 + i,
            facet=f,
            summary=f"双人切面 {f} 的真实记录。",
            selected_at=BASE_TIME - timedelta(minutes=30 - i),
            sources=(cand_campus_no_npc_ref,),
            receipt_ref=f"event:mu:w31:dyadic:{i}",
        )
        for i, f in enumerate(
            (
                "shared_callback",
                "shared_wishlist",
                "counterpart_portrait",
                "relational_habit",
                "relational_norms",
                "open_curiosity",
            )
        )
    ]

    all_u = (
        u_npc_prehistory,
        u_npc_campus_no_ref,
        u_npc_campus_with_ref,
        u_cp_ix_rel,
        u_cp_fact_rel,
        u_cp_ctx_rel,
        *strict_dyadic_units,
    )
    stub_sources = RecallCorpusSources(
        relevant_facts=(cp_fact_item,),
        recent_experiences=(npc_exp_item,),
        memory_understandings=all_u,
    )
    req_refs = required_recall_authority_refs(stub_sources)
    auth_type_by_ref = {
        "event:fact:cp:rel:1": ("FactCommitted", 6),
        "event:obs:cp:rel:1": ("ObservationRecorded", 5),
        "event:character-life-experience:campus-npc-1": ("ExperienceCommitted", 4),
        "event:life-desc:campus-npc-1": ("LifeContentRecorded", 4),
    }
    bindings = tuple(
        recall_source_binding(
            source_kind="committed_event",
            authority_type=auth_type_by_ref.get(ref, ("TriggerProcessCompleted", 10))[0],
            ref=ref,
            source_world_revision=auth_type_by_ref.get(ref, ("TriggerProcessCompleted", 10))[1],
            immutable_hash=_sha256(ref),
        )
        for ref in sorted(req_refs)
    )
    cursor = RecallCursor(world_revision=20, deliberation_revision=1, ledger_sequence=20)
    docs = RecallCorpusCompiler().compile(
        cursor=cursor,
        actor_ref=ACTOR_REF,
        subject_refs=(ACTOR_REF, COUNTERPART_REF),
        sources=RecallCorpusSources(
            relevant_facts=(cp_fact_item,),
            recent_experiences=(npc_exp_item,),
            memory_understandings=all_u,
            authority_bindings=bindings,
        ),
    )
    by_ref = {d.source_item_ref: d for d in docs}

    # NPC-only subjective_relationship MUST NOT carry COUNTERPART_REF!
    assert COUNTERPART_REF not in by_ref[u_npc_prehistory.version_ref].subject_refs
    assert by_ref[u_npc_prehistory.version_ref].subject_refs == (ACTOR_REF,)
    assert COUNTERPART_REF not in by_ref[u_npc_campus_no_ref.version_ref].subject_refs
    assert by_ref[u_npc_campus_no_ref.version_ref].subject_refs == (ACTOR_REF,)
    assert COUNTERPART_REF not in by_ref[u_npc_campus_with_ref.version_ref].subject_refs
    assert by_ref[u_npc_campus_with_ref.version_ref].subject_refs == (ACTOR_REF, "npc:roommate-lin")

    # Counterpart subjective_relationship MUST carry COUNTERPART_REF!
    for u in (u_cp_ix_rel, u_cp_fact_rel, u_cp_ctx_rel):
        assert by_ref[u.version_ref].subject_refs == (ACTOR_REF, COUNTERPART_REF), (
            f"expected counterpart tag for {u.version_ref}"
        )

    # Strictly dyadic facets MUST carry COUNTERPART_REF!
    for u in strict_dyadic_units:
        assert by_ref[u.version_ref].subject_refs == (ACTOR_REF, COUNTERPART_REF), (
            f"expected counterpart tag for strictly dyadic facet={u.facet}"
        )


