from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from companion_daemon.world_v2.affect_decay_runtime import (
    build_due_affect_residue_close_events,
    evaluate_live_affect_state,
    extract_living_regulation_context,
)
from companion_daemon.world_v2.affect_math import (
    ALGORITHM_VERSION,
    FACTOR_TABLE_DIGEST,
    DecayAnchor,
    DecayProfile,
    apply_asymmetric_hysteresis_step_bp,
    compute_state_dependent_decay_modulation,
    decay_intensity_bp,
    evaluate_hysteresis_guard_active,
    is_late_night_rumination_hour,
    modulated_decay_intensity_bp,
)
from companion_daemon.world_v2.affect_reducers import decay_affect_episode
from companion_daemon.world_v2.affect_target_bounds import (
    DAY_SCALE_DECAY_DEFAULT_HALF_LIFE_SECONDS,
    DAY_SCALE_DECAY_MAX_HALF_LIFE_SECONDS,
    DAY_SCALE_DECAY_MIN_HALF_LIFE_SECONDS,
    DEEP_DECAY_HALF_LIFE_SECONDS,
    DEEP_DECAY_OBJECT_REF,
    STANDARD_DECAY_HALF_LIFE_SECONDS,
    STANDARD_DECAY_OBJECT_REF,
    SUSTAINED_DECAY_HALF_LIFE_SECONDS,
    SUSTAINED_DECAY_OBJECT_REF,
    select_decay_half_life,
    select_decay_object_ref,
    select_heart_worry_half_life_seconds,
)
from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
    enforce_single_place_slim4_hygiene,
)
from companion_daemon.world_v2.homeostatic_tension import project_homeostatic_tension
from companion_daemon.world_v2.memory_consolidation_runtime import (
    WINDOW_SLIDEOUT_APPROACH_HOURS,
    WINDOW_SLIDEOUT_HORIZON_HOURS,
    _memory_review_due_sort_key,
    audit_window_slideout_digestion_coverage,
    balanced_memory_batch,
)
from companion_daemon.world_v2.plugins.affect_relationship.walking_in import (
    _felt_affect_experiential_gloss,
    project_living_emotion_regulation_cue,
)
from companion_daemon.world_v2.plugins.memory_atlas.spontaneous_recall import (
    _walking_in_shared_dialogue_callback,
    _walking_in_spontaneous_memory_flash,
)
from companion_daemon.world_v2.recall_corpus import (
    RecallCorpusCompiler,
    RecallCorpusSources,
)
from companion_daemon.world_v2.recall_index import (
    RECALL_MODEL_READING_MAX_BYTES,
    FeatureHashRecallEmbedding,
    InMemoryRecallIndex,
    RecallCursor,
    RecallDocument,
    RecallQuery,
    classify_recall_time_bucket,
    document_time_bucket,
    evaluate_chinese_rerank_eligibility,
    extract_cjk_morphological_features,
    recall_source_binding,
)
from companion_daemon.world_v2.recall_model_reading import (
    DISTANT_HAZY_TAG,
    classify_autobiographical_granularity,
    interior_recall_item,
    render_autobiographical_granularity_text,
    render_faded_recall_reading,
)
from companion_daemon.world_v2.recall_runtime import RecallCoordinator
from companion_daemon.world_v2.recent_dialogue import (
    DialogueSourceClaim,
    RecentDialogueItem,
)
from companion_daemon.world_v2.schemas import (
    AffectComponentProjection,
    AffectDecayProfileProjection,
    AffectEpisodeProjection,
    AffectOrigin,
    AppraisalMeaningRef,
    ClockObservation,
    EvidenceRef,
    WorldEvent,
    affect_decay_config_digest,
)

SHANGHAI = ZoneInfo("Asia/Shanghai")
BASE_TIME = datetime(2026, 11, 21, 6, 0, tzinfo=timezone.utc)  # 14:00+08:00
HASH_A = "a" * 64
HASH_B = "b" * 64


def _make_dialogue_item(
    idx: int,
    *,
    speaker: str,
    text: str,
    at: datetime,
) -> RecentDialogueItem:
    ev_ref = f"event:diag:{idx:03d}"
    return RecentDialogueItem(
        dialogue_id=f"dialogue:{idx:03d}",
        sequence=idx + 1,
        speaker=speaker,
        speaker_ref="agent:companion" if speaker == "companion" else "user:geoff",
        text=text,
        occurred_at=at,
        privacy_class="private",
        delivery_state="delivered",
        source_claims=(
            DialogueSourceClaim(
                authority_event_ref=ev_ref,
                authority_world_revision=10 + idx,
                authority_payload_hash=f"{idx:064x}",
            ),
        ),
    )


def _make_recall_doc(
    *,
    doc_id: str,
    item_ref: str,
    text: str,
    occurred_from: datetime,
    occurred_to: datetime | None = None,
    source_slice: str = "recent_dialogue",
    memory_kind: str = "episodic",
    authority: str = "dialogue_record",
    epistemic_scope: str = "counterpart_report_only",
    speaker_ref: str | None = None,
    subject_refs: tuple[str, ...] = ("agent:companion", "user:geoff"),
    world_rev: int = 20,
) -> RecallDocument:
    ev_ref = f"event:src:{doc_id}"
    binding = recall_source_binding(
        source_kind="committed_event",
        authority_type="ObservationRecorded",
        ref=ev_ref,
        source_world_revision=world_rev,
        immutable_hash=f"{abs(hash(doc_id)) % (16 ** 16):064x}",
    )
    return RecallDocument(
        document_id=doc_id,
        memory_kind=memory_kind,
        source_item_ref=item_ref,
        source_slice=source_slice,
        source_refs=(ev_ref,),
        source_bindings=(binding,),
        source_world_revision=world_rev,
        text=text,
        actor_ref="agent:companion",
        subject_refs=subject_refs,
        occurred_from=occurred_from,
        occurred_to=occurred_to,
        privacy_class="private",
        authority=authority,
        epistemic_scope=epistemic_scope,
        speaker_ref=speaker_ref,
    )


def _make_affect_episode(
    *,
    episode_id: str = "affect:d1:1",
    dimension: str = "hurt",
    intensity_bp: int = 6_200,
    half_life_seconds: int = 14_400,
    anchored_at: datetime = BASE_TIME,
    floor_bp: int = 300,
    residue_bp: int = 500,
    delay_seconds: int = 120,
) -> AffectEpisodeProjection:
    config_digest = affect_decay_config_digest(
        kind="exponential_half_life",
        half_life_seconds=half_life_seconds,
        floor_bp=floor_bp,
        delay_seconds=delay_seconds,
        config_version="affect-decay.1",
    )
    profile = AffectDecayProfileProjection(
        half_life_seconds=half_life_seconds,
        floor_bp=floor_bp,
        delay_seconds=delay_seconds,
        config_version="affect-decay.1",
        algorithm_version=ALGORITHM_VERSION,
        table_digest=FACTOR_TABLE_DIGEST,
        config_digest=config_digest,
    )
    comp = AffectComponentProjection(
        component_id=f"component:{episode_id}:{dimension}",
        dimension=dimension,
        source_cluster_ref="conversation:1",
        appraisal_refs=(
            AppraisalMeaningRef(
                appraisal_id="appraisal:d1:1",
                hypothesis_id="meaning:d1:1",
                source_cluster_ref="conversation:1",
                accepted_change_id="change:app:1",
                accepted_transition_id="transition:app:1",
            ),
        ),
        intensity_bp=intensity_bp,
        decay_anchor_intensity_bp=intensity_bp,
        opened_at=anchored_at,
        decay_anchor_at=anchored_at,
        decay_not_before=anchored_at + timedelta(seconds=delay_seconds),
        last_stimulus_at=anchored_at,
        last_updated_at=anchored_at,
        decay_profile=profile,
        residue_bp=residue_bp,
    )
    return AffectEpisodeProjection(
        episode_id=episode_id,
        entity_revision=1,
        origin=AffectOrigin(
            change_id=f"change:{episode_id}",
            transition_id=f"transition:{episode_id}",
            policy_refs=("policy:affect-v1",),
            matrix_catalog_version="affect-matrix.1",
            accepted_event_ref=f"event:{episode_id}",
        ),
        components=(comp,),
        evidence_refs=(
            EvidenceRef(
                ref_id="message:d1:1",
                evidence_type="observed_message",
                claim_purpose="private_hypothesis",
            ),
        ),
        opened_at=anchored_at,
        updated_at=anchored_at,
        status="active",
    )


def _make_consolidation_candidate(
    candidate_id: str,
    source_kinds: tuple[str, ...],
    *,
    updated_at: datetime,
    reviewed_at: datetime | None = None,
    review_due_at: datetime | None = None,
    subject_ref: str | None = None,
    status: str = "active",
):
    bindings = tuple(
        SimpleNamespace(
            source_kind=kind,
            source_id=f"{kind}:{candidate_id}:{idx}",
            model_dump=lambda mode="json", _k=kind, _cid=candidate_id, _i=idx: {
                "source_kind": _k,
                "source_id": f"{_k}:{_cid}:{_i}",
            },
        )
        for idx, kind in enumerate(source_kinds)
    )
    values = SimpleNamespace(
        summary_ref=f"summary:{candidate_id}",
        summary_payload_hash=HASH_A,
        source_bindings=bindings,
        status=status,
        privacy_ceiling="private",
        reviewed_at=reviewed_at or updated_at,
        review_due_at=review_due_at,
        subject_ref=subject_ref,
        subject_refs=(subject_ref,) if subject_ref else None,
    )
    return SimpleNamespace(
        candidate_id=candidate_id,
        values=values,
        updated_at=updated_at,
    )


# ===========================================================================
# B09: Cohesive Episode Slicing + Time-Bucketed Recall + Chinese Rerank
# ===========================================================================


def test_b09_cohesive_episode_slicing_keeps_18_turn_deep_talk_intact() -> None:
    """An active 18-turn heart-to-heart must stay in ONE cohesive Episode instead of
    being truncated into orphaned 8-line stubs even under default RecallCorpusCompiler."""
    start = datetime(2026, 11, 20, 15, 0, tzinfo=timezone.utc)
    turns = tuple(
        _make_dialogue_item(
            i,
            speaker="counterpart" if i % 2 == 0 else "companion",
            text=(
                f"第{i}句深夜谈心关于毕业去向和心里真正害怕的事情，慢慢讲清楚"
                if i % 2 == 0
                else f"第{i}句我也把这阵子压在心底的顾虑和想法摊开跟你说"
            ),
            at=start + timedelta(minutes=2 * i),
        )
        for i in range(18)
    )
    cursor = RecallCursor(world_revision=100, deliberation_revision=1, ledger_sequence=100)
    for situational in (False, True):
        compiler = RecallCorpusCompiler(situational_resonance=situational)
        docs = compiler.compile(
            cursor=cursor,
            actor_ref="agent:companion",
            subject_refs=("agent:companion", "user:geoff"),
            sources=RecallCorpusSources(recent_dialogue=turns),
        )
        episodes = [d for d in docs if d.source_item_ref.startswith("dialogue-episode:")]
        assert len(episodes) == 1, f"expected 1 cohesive episode (situational={situational}), got {len(episodes)}"
        ep = episodes[0]
        assert "第0句" in ep.text and "第17句" in ep.text
        assert len(ep.source_bindings) == 18
        reading_bytes = len(
            str(interior_recall_item(ep)).encode("utf-8")
        )
        assert reading_bytes < RECALL_MODEL_READING_MAX_BYTES


def test_b09_episode_slicing_respects_real_session_gap_and_natural_internal_pause() -> None:
    """Real 45min+ gaps split cleanly; a 30-turn marathon with a 10min internal pause
    splits cleanly AT the pause instead of abruptly mid-sentence."""
    start = datetime(2026, 11, 20, 10, 0, tzinfo=timezone.utc)
    # Part A: 14 turns (0..13), 10-min pause between 13 and 14, then 16 turns (14..29) -> total 30 > 24 max lines
    marathon: list[RecentDialogueItem] = []
    t = start
    for i in range(30):
        if i == 14:
            t += timedelta(minutes=10)
        elif i > 0:
            t += timedelta(minutes=1)
        marathon.append(
            _make_dialogue_item(
                i,
                speaker="counterpart" if i % 2 == 0 else "companion",
                text=f"长聊回合{i:02d}聊聊最近在书店帮忙和论文节奏的拉扯",
                at=t,
            )
        )
    # Part B: after a 50-minute session gap -> separate sitting
    t_next = t + timedelta(minutes=50)
    marathon.append(
        _make_dialogue_item(
            30,
            speaker="counterpart",
            text="隔了快一小时回来问你晚饭吃了没",
            at=t_next,
        )
    )
    marathon.append(
        _make_dialogue_item(
            31,
            speaker="companion",
            text="刚在食堂买了个红豆面包垫肚子",
            at=t_next + timedelta(minutes=1),
        )
    )
    cursor = RecallCursor(world_revision=100, deliberation_revision=1, ledger_sequence=100)
    docs = RecallCorpusCompiler().compile(
        cursor=cursor,
        actor_ref="agent:companion",
        subject_refs=("agent:companion", "user:geoff"),
        sources=RecallCorpusSources(recent_dialogue=tuple(marathon)),
    )
    episodes = sorted(
        (d for d in docs if d.source_item_ref.startswith("dialogue-episode:")),
        key=lambda d: d.occurred_from,
    )
    assert len(episodes) == 3
    # First episode ends right before the 10-minute pause (turn 13), second starts cleanly at turn 14
    assert "长聊回合00" in episodes[0].text and "长聊回合13" in episodes[0].text
    assert "长聊回合14" not in episodes[0].text
    assert "长聊回合14" in episodes[1].text and "长聊回合29" in episodes[1].text
    assert "红豆面包" in episodes[2].text
    for ep in episodes:
        assert len(ep.source_bindings) <= 32
        assert len(ep.text.encode("utf-8")) <= 4_600


def test_b09_time_bucketed_recall_guarantees_medium_and_distant_representation() -> None:
    """Recent matches (<=7d) must not drown out strongly matching medium (8..30d) and
    distant (>30d) memories, while weak irrelevant old docs stay excluded."""
    now = BASE_TIME
    assert classify_recall_time_bucket(occurred_from=now - timedelta(days=3), at=now) == "recent"
    assert classify_recall_time_bucket(occurred_from=now - timedelta(days=7), at=now) == "recent"
    assert classify_recall_time_bucket(occurred_from=now - timedelta(days=8), at=now) == "medium"
    assert classify_recall_time_bucket(occurred_from=now - timedelta(days=30), at=now) == "medium"
    assert classify_recall_time_bucket(occurred_from=now - timedelta(days=31), at=now) == "distant"

    cursor = RecallCursor(world_revision=50, deliberation_revision=1, ledger_sequence=50)
    docs: list[RecallDocument] = []
    # 5 recent turns talking about rainy campus cinema
    for i in range(5):
        docs.append(
            _make_recall_doc(
                doc_id=f"doc:recent:{i}",
                item_ref=f"dialogue-episode:recent-{i}",
                text=f"一段聊天：\n他：今天下雨去校园影院看了部胶片老电影第{i}遍\n我：雨天看胶片老电影确实有氛围",
                occurred_from=now - timedelta(hours=4 + i * 6),
                world_rev=40 + i,
            )
        )
    # 1 strong medium memory (18d ago)
    docs.append(
        _make_recall_doc(
            doc_id="doc:medium:strong",
            item_ref="dialogue-episode:medium-cinema",
            text="一段聊天：\n他：上次暴雨夜在校园影院排队看胶片老电影，结果伞忘在门口\n我：那场胶片老电影我到现在都记得散场时的积水",
            occurred_from=now - timedelta(days=18),
            world_rev=30,
        )
    )
    # 1 strong distant memory (48d ago)
    docs.append(
        _make_recall_doc(
            doc_id="doc:distant:strong",
            item_ref="dialogue-episode:distant-cinema",
            text="一段聊天：\n他：开学初下雨天一起聊校园影院放映胶片老电影的事\n我：我从小就偏爱雨天去小影院看胶片老电影",
            occurred_from=now - timedelta(days=48),
            world_rev=15,
        )
    )
    # 1 unrelated distant noise doc (60d ago)
    docs.append(
        _make_recall_doc(
            doc_id="doc:distant:noise",
            item_ref="dialogue-episode:distant-noise",
            text="一段聊天：\n他：我今天去操场跑了五公里拉伸\n我：注意补水别抽筋",
            occurred_from=now - timedelta(days=60),
            world_rev=10,
        )
    )

    index = InMemoryRecallIndex(embedding=FeatureHashRecallEmbedding())
    index.rebuild(cursor=cursor, documents=tuple(docs))
    query = RecallQuery(
        query_text="下雨天去校园影院看胶片老电影",
        cursor=cursor,
        actor_ref="agent:companion",
        subject_refs=("agent:companion", "user:geoff"),
        viewer_privacy_ceiling="private",
        at=now,
        limit=4,
        accessibility_seed="wave-d1-bucket-test",
    )
    res1 = index.search(query)
    res2 = index.search(query)
    assert res1.result_hash == res2.result_hash
    hit_ids = [h.document.document_id for h in res1.hits]
    buckets = {document_time_bucket(h.document, at=now) for h in res1.hits}
    assert buckets == {"recent", "medium", "distant"}
    assert "doc:medium:strong" in hit_ids
    assert "doc:distant:strong" in hit_ids
    assert "doc:distant:noise" not in hit_ids


def test_b09_chinese_morphological_expansion_and_rerank_without_dense_service() -> None:
    """General CJK particle-elided morphological bigrams & Chinese rerank eligibility must
    match colloquial queries cleanly even when dense embedding is completely offline."""
    # General Mandarin morphosyntax: particle/aspect/classifier bridging
    assert "morph:买书" in extract_cjk_morphological_features("上次在旧街买的书")
    assert "morph:买书" in extract_cjk_morphological_features("去老街买书的时候")
    assert "morph:借伞" in extract_cjk_morphological_features("之前借给你的那把伞还在吗")
    assert "morph:借伞" in extract_cjk_morphological_features("雨天在门口借伞给你")

    # Chinese rerank eligibility rejects ASCII-only queries and rewards multi-cue CJK overlap
    assert evaluate_chinese_rerank_eligibility("hello world", "hello world").eligible is False
    weak_cjk = evaluate_chinese_rerank_eligibility("上次在旧书摊买的诗集和借给你的伞", "去旧书摊逛了一圈")
    strong_cjk = evaluate_chinese_rerank_eligibility(
        "上次在旧书摊买的诗集和借给你的伞",
        "那天在旧书摊买诗集，下雨顺手借伞给你撑回宿舍",
    )
    assert strong_cjk.eligible is True
    assert strong_cjk.boost_bp > weak_cjk.boost_bp

    # Full InMemoryRecallIndex search with a zero-vector degraded embedding adapter
    class _OfflineEmbedding:
        version = "offline-test.1"
        dimensions = 4

        def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
            return tuple((0.0, 0.0, 0.0, 0.0) for _ in texts)

    now = BASE_TIME
    cursor = RecallCursor(world_revision=20, deliberation_revision=1, ledger_sequence=20)
    doc_target = _make_recall_doc(
        doc_id="doc:umbrella",
        item_ref="dialogue-episode:umbrella",
        text="一段聊天：\n他：晚上突然下雨，多亏你在图书馆门口借伞给我\n我：别客气，记得晾干就行",
        occurred_from=now - timedelta(days=20),
        world_rev=12,
    )
    doc_distractor = _make_recall_doc(
        doc_id="doc:lunch",
        item_ref="dialogue-episode:lunch",
        text="一段聊天：\n他：中午食堂新出了番茄牛腩面\n我：我也想尝尝",
        occurred_from=now - timedelta(days=1),
        world_rev=18,
    )
    index = InMemoryRecallIndex(embedding=_OfflineEmbedding())
    index.rebuild(cursor=cursor, documents=(doc_target, doc_distractor))
    result = index.search(
        RecallQuery(
            query_text="之前借给你的那把伞",
            cursor=cursor,
            actor_ref="agent:companion",
            subject_refs=("agent:companion", "user:geoff"),
            viewer_privacy_ceiling="private",
            at=now,
            limit=4,
            accessibility_seed="wave-d1-morph",
        )
    )
    assert len(result.hits) == 1
    assert result.hits[0].document.document_id == "doc:umbrella"
    assert "lexical" in result.hits[0].match_channels


def test_b09_semantic_association_seeds_preserves_distant_counterpart_contrast() -> None:
    """When slot 1 of counterpart_contrast_refs is recent, slot 2 preserves a strong
    medium/distant counterpart memory instead of letting two recent turns occupy both slots."""
    now = BASE_TIME
    cursor = RecallCursor(world_revision=50, deliberation_revision=1, ledger_sequence=50)
    docs = (
        _make_recall_doc(
            doc_id="doc:cp:rec1",
            item_ref="dialogue-episode:rec1",
            text="一段聊天：\n他：今天熬夜改方案改到头疼\n我：别太拼了",
            occurred_from=now - timedelta(days=1),
            world_rev=45,
        ),
        _make_recall_doc(
            doc_id="doc:cp:rec2",
            item_ref="dialogue-episode:rec2",
            text="一段聊天：\n他：这周又在熬夜改方案真的累\n我：早点歇着",
            occurred_from=now - timedelta(days=2),
            world_rev=44,
        ),
        _make_recall_doc(
            doc_id="doc:cp:distant",
            item_ref="dialogue-episode:distant-arc",
            text="一段聊天：\n他：上个月熬夜改方案差点发烧，发誓以后不再拖延\n我：你上次也这么说",
            occurred_from=now - timedelta(days=36),
            world_rev=15,
        ),
    )

    class _ConstantMatchEmbedding:
        version = "unit-dense.1"
        dimensions = 4
        dense_match_threshold_bp = 4_500

        def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
            return tuple((1.0, 0.0, 0.0, 0.0) for _ in texts)

    index = InMemoryRecallIndex(embedding=FeatureHashRecallEmbedding())
    index.rebuild(cursor=cursor, documents=docs)
    coordinator = RecallCoordinator.from_built_index(
        index=index,
        cursor=cursor,
        actor_ref="agent:companion",
        subject_refs=("agent:companion", "user:geoff"),
        logical_time=now,
        semantic_embedding=_ConstantMatchEmbedding(),
        trigger_ref="trig:d1",
    )
    _pre_refs, cp_refs = coordinator.semantic_association_seeds(
        expected_cursor=cursor,
        trigger_ref="trig:d1",
        actor_ref="agent:companion",
        query_text="今晚又要熬夜改方案了",
    )
    assert len(cp_refs) == 2
    assert "dialogue-episode:distant-arc" in cp_refs


# ===========================================================================
# N11: Window Slide-Out Digestion Invariant + Lossy Autobiographical Fading
# ===========================================================================


def test_n11_window_slideout_priority_and_digestion_coverage_audit() -> None:
    """Unacknowledged dialogue/counterpart candidates approaching or past the verbatim
    window horizon must get #1 consolidation priority and accurate read-only audit telemetry."""
    now = BASE_TIME
    c_cp_past = _make_consolidation_candidate(
        "cp:past:22h",
        ("dialogue",),
        updated_at=now - timedelta(hours=22),
        review_due_at=now - timedelta(hours=2),
    )
    c_cp_approach = _make_consolidation_candidate(
        "cp:approach:14h",
        ("fact",),
        updated_at=now - timedelta(hours=14),
        review_due_at=now - timedelta(hours=1),
    )
    c_cp_fresh = _make_consolidation_candidate(
        "cp:fresh:5h",
        ("observation",),
        updated_at=now - timedelta(hours=5),
        review_due_at=now - timedelta(hours=3),
    )
    c_cp_ack = _make_consolidation_candidate(
        "cp:ack:30h",
        ("dialogue",),
        updated_at=now - timedelta(hours=30),
        review_due_at=now - timedelta(hours=5),
    )
    c_exp_past = _make_consolidation_candidate(
        "exp:past:24h",
        ("experience",),
        updated_at=now - timedelta(hours=24),
        review_due_at=now - timedelta(hours=1),
    )
    c_pre_old = _make_consolidation_candidate(
        "pre:old:200h",
        ("prehistory",),
        updated_at=now - timedelta(hours=200),
        review_due_at=now - timedelta(hours=10),
    )
    pool = [c_pre_old, c_exp_past, c_cp_ack, c_cp_fresh, c_cp_approach, c_cp_past]
    fp = lambda c: f"fp:{c.candidate_id}"
    acked = {fp(c_cp_ack)}

    # 1. Read-only audit BEFORE consolidation flags past-horizon unacknowledged candidates
    audit_before = audit_window_slideout_digestion_coverage(
        pool,
        acknowledged_fingerprints=acked,
        now=now,
        horizon_hours=WINDOW_SLIDEOUT_HORIZON_HOURS,
        approach_hours=WINDOW_SLIDEOUT_APPROACH_HOURS,
        fingerprint_fn=fp,
    )
    assert audit_before.invariant_satisfied is False
    assert audit_before.past_horizon_counterpart_unacknowledged_ids == ("cp:past:22h",)
    assert audit_before.past_horizon_unacknowledged_ids == ("cp:past:22h", "exp:past:24h")
    assert audit_before.approaching_slideout_unacknowledged_ids == ("cp:approach:14h",)
    # Archival prehistory is excluded from live verbatim slide-out risk
    assert "pre:old:200h" not in audit_before.past_horizon_unacknowledged_ids

    # 2. Sort key + balanced_memory_batch puts slide-out-urgent counterpart candidates strictly FIRST
    ordered = sorted(
        pool,
        key=lambda c: _memory_review_due_sort_key(
            c,
            now=now,
            due_at_value=c.values.review_due_at,
            acknowledged=(fp(c) in acked),
        ),
    )
    assert [c.candidate_id for c in ordered[:3]] == [
        "cp:past:22h",
        "cp:approach:14h",
        "cp:fresh:5h",
    ]
    urgent_ids = frozenset({"cp:past:22h", "cp:approach:14h", "exp:past:24h"})
    batch = balanced_memory_batch(ordered, limit=4, slideout_urgent_ids=urgent_ids)
    assert [c.candidate_id for c in batch[:2]] == ["cp:past:22h", "cp:approach:14h"]

    # 3. Once reviewed/acknowledged, invariant becomes satisfied
    audit_after = audit_window_slideout_digestion_coverage(
        pool,
        acknowledged_fingerprints=acked | {fp(c_cp_past), fp(c_cp_approach)},
        now=now,
        fingerprint_fn=fp,
    )
    assert audit_after.invariant_satisfied is True
    assert audit_after.past_horizon_counterpart_unacknowledged_ids == ()


def test_n11_lossy_autobiographical_granularity_three_tiers_and_ledger_immutability() -> None:
    """Read-only autobiographical granularity rendering separates recent (<=7d), medium (8..30d),
    and distant (>30d) memories without mutating immutable RecallDocuments or breaking defaults."""
    now = BASE_TIME
    verbatim_dialogue = (
        "一段聊天：\n"
        "[09-12 22:10] 他：刚才在操场边买到最后一份烤冷面，加了双倍香菜差点呛到\n"
        "[09-12 22:11] 我：谁让你大半夜非要加那么多香菜，活该\n"
        "[09-12 22:13] 他：下次一定听你的，改加洋葱\n"
        "[09-12 22:14] 我：洋葱也没好到哪去，笑死"
    )
    doc_recent = _make_recall_doc(
        doc_id="doc:g:recent",
        item_ref="dialogue-episode:g-recent",
        text=verbatim_dialogue,
        occurred_from=now - timedelta(days=3),
    )
    doc_medium = _make_recall_doc(
        doc_id="doc:g:medium",
        item_ref="dialogue-episode:g-medium",
        text=verbatim_dialogue,
        occurred_from=now - timedelta(days=18),
    )
    doc_distant = _make_recall_doc(
        doc_id="doc:g:distant",
        item_ref="dialogue-episode:g-distant",
        text=verbatim_dialogue,
        occurred_from=now - timedelta(days=48),
    )

    assert classify_autobiographical_granularity(doc_recent.occurred_from, as_of=now)[0] == "recent_verbatim"
    assert classify_autobiographical_granularity(doc_medium.occurred_from, as_of=now)[0] == "medium_gist"
    assert classify_autobiographical_granularity(doc_distant.occurred_from, as_of=now)[0] == "distant_hazy"

    # Default interior_recall_item remains 100% unchanged for existing callers/proofs
    legacy_view = interior_recall_item(doc_distant)
    assert legacy_view["text"] == verbatim_dialogue
    assert "memory_granularity" not in legacy_view

    # Faded read-only views differentiate all three tiers
    r_recent = render_faded_recall_reading(doc_recent, as_of=now)
    r_medium = render_faded_recall_reading(doc_medium, as_of=now, emotional_tone="当时斗嘴挺开心")
    r_distant = render_faded_recall_reading(doc_distant, as_of=now, emotional_tone="当时笑得挺轻松")

    assert r_recent["memory_granularity"] == "recent_verbatim"
    assert r_recent["text"] == verbatim_dialogue

    assert r_medium["memory_granularity"] == "medium_gist"
    assert "[09-12 22:10]" not in str(r_medium["text"])
    assert "余韵：当时斗嘴挺开心" in str(r_medium["text"])
    assert len(str(r_medium["text"])) < len(verbatim_dialogue)

    assert r_distant["memory_granularity"] == "distant_hazy"
    assert str(r_distant["text"]).startswith(DISTANT_HAZY_TAG)
    assert "当时笑得挺轻松" in str(r_distant["text"])
    assert "「" not in str(r_distant["text"]) and "」" not in str(r_distant["text"])
    # Immutable document text is NEVER mutated
    assert doc_distant.text == verbatim_dialogue

    # Semantic factual anchors never get blurred out even at >30d
    assert render_autobiographical_granularity_text(
        "他对花生过敏，生日是5月14日",
        tier="distant_hazy",
        is_factual_anchor=True,
    ) == "他对花生过敏，生日是5月14日"


def test_n11_spontaneous_recall_fading_and_slim4_health_zero_violations() -> None:
    """Spontaneous memory flashes & shared dialogue callbacks apply lossy distant fading
    at presentation time, leave materials unmutated, and pass audit_slim4_context_health."""
    now = BASE_TIME
    distant_iso = (now - timedelta(days=45)).isoformat()
    exp_item = {
        "source_ref": "experience:old-rainy-walk",
        "source_slice": "recent_experiences",
        "text": "一个多月前在丽娃河边散步遇到突然下阵雨，鞋子湿透了却碰巧看到一道双彩虹",
        "occurred_to": distant_iso,
        "emotional_tone": "狼狈但莫名畅快",
        "shared_in_chat": False,
    }
    flash = _walking_in_spontaneous_memory_flash(
        automatic_prefetch={"items": [exp_item]},
        logical_time=now,
    )
    assert flash is not None
    assert DISTANT_HAZY_TAG in flash
    assert "狼狈但莫名畅快" in flash
    assert "细节已有些模糊" in flash
    assert "「" not in flash and "」" not in flash
    # Input dict untouched
    assert DISTANT_HAZY_TAG not in exp_item["text"]

    diag_item = {
        "source_ref": "dialogue-episode:old-noodles",
        "source_slice": "recent_dialogue",
        "authority": "dialogue_record",
        "occurred_to": distant_iso,
        "text": "一段聊天：\n他：那天在老弄堂吃葱油拌面加了两个荷包蛋\n我：下次我也去试试那家老店",
    }
    materials = {
        "logical_time": now.isoformat(),
        "memory_understandings": [
            {
                "status": "active",
                "facet": "shared_callback",
                "summary": "聊起老弄堂葱油拌面那回特别馋，气氛很轻松",
            }
        ],
    }
    cb = _walking_in_shared_dialogue_callback(
        automatic_prefetch={"items": [diag_item]},
        materials=materials,
        logical_time=now,
    )
    assert cb is not None
    assert DISTANT_HAZY_TAG in cb
    assert "具体细节记不太清" in cb
    assert "「" not in cb and "」" not in cb

    # Verify full slim4 packet hygiene gate reports 0 violations
    # (spontaneous_flash & shared_callback live in lived_moment / current_inner_moment pre-gate,
    # while memory_understandings lives in materials — single-place projection!)
    raw_packet = {
        "inner_life_snapshot": {
            "materials": {
                "memory_understandings": materials["memory_understandings"],
                "private_impressions": [],
                "lived_moment": f"此刻时间：下午两点。{flash}。{cb}",
            }
        },
        "context_window": {
            "core_life_atlas": {
                "active_life_arcs_and_recent_clusters": ["近期在帮家里书店核对新书目录"],
            }
        },
        "current_trigger_message": {
            "text": "今天吃啥",
            "current_inner_moment": f"此刻时间：下午两点；{flash}；{cb}",
        },
    }
    cleaned = enforce_single_place_slim4_hygiene(raw_packet)
    audit = audit_slim4_context_health(cleaned)
    assert audit.violations == ()
    assert audit.legacy_corner_bracket_count == 0


# ===========================================================================
# N10: Day-Scale Heart-Worry + Asymmetric Hysteresis + Sleep/Rumination + §11.8
# ===========================================================================


def test_n10_day_scale_heart_worry_half_life_and_fixed_point_replay_compat() -> None:
    """Heavy sustained heart-worry affects (hurt/resentment/sadness/loneliness) extend into
    24-48h day-scale half-life while preserving legacy 3-arg decay_intensity_bp bit-for-bit."""
    # Existing policy object refs stay within the 3 installed compiler selectors
    assert select_decay_object_ref(1_500) == STANDARD_DECAY_OBJECT_REF
    assert select_decay_object_ref(3_000) == SUSTAINED_DECAY_OBJECT_REF
    assert select_decay_object_ref(6_500) == DEEP_DECAY_OBJECT_REF
    # Legacy 1-arg select_decay_half_life preserved
    assert select_decay_half_life(1_500) == STANDARD_DECAY_HALF_LIFE_SECONDS
    assert select_decay_half_life(3_000) == SUSTAINED_DECAY_HALF_LIFE_SECONDS
    assert select_decay_half_life(6_500) == DEEP_DECAY_HALF_LIFE_SECONDS

    # Day-scale heart-worry ladder (24h / 36h / 48h)
    for dim in ("hurt", "resentment", "sadness", "loneliness"):
        assert select_heart_worry_half_life_seconds(dimension=dim, intensity_bp=5_600) == DAY_SCALE_DECAY_MIN_HALF_LIFE_SECONDS
        assert select_heart_worry_half_life_seconds(dimension=dim, intensity_bp=6_500) == DAY_SCALE_DECAY_DEFAULT_HALF_LIFE_SECONDS
        assert select_heart_worry_half_life_seconds(dimension=dim, intensity_bp=7_500) == DAY_SCALE_DECAY_MAX_HALF_LIFE_SECONDS
        assert select_decay_half_life(4_500, dimension=dim, unresolved_cause=True) == DAY_SCALE_DECAY_MIN_HALF_LIFE_SECONDS

    # Acute anger/anxiety does NOT jump to 48h day-scale heart-worry
    assert select_heart_worry_half_life_seconds(dimension="anger", intensity_bp=7_500) == DEEP_DECAY_HALF_LIFE_SECONDS

    # Legacy 3-arg decay_intensity_bp stays bit-for-bit deterministic
    anchor = DecayAnchor(intensity_bp=6_200, anchored_at=BASE_TIME, baseline_bp=0, residue_bp=500)
    prof_4h = DecayProfile(half_life_seconds=14_400, floor_bp=300, delay_seconds=120)
    at_24h = BASE_TIME + timedelta(hours=24)
    legacy_after_24h = decay_intensity_bp(anchor, prof_4h, at_24h)
    # 6 half-lives of 4h -> nearly back to 500bp floor (~589bp)
    assert legacy_after_24h < 700

    # Under N10 multi-scale evaluation, heavy hurt (6200bp) persists at day-scale after 24h!
    ep = _make_affect_episode(dimension="hurt", intensity_bp=6_200, half_life_seconds=14_400, anchored_at=BASE_TIME)
    snap = evaluate_live_affect_state(episodes=(ep,), at=at_24h)
    assert snap.any_day_scale_heart_worry is True
    comp_dyn = snap.components[0]
    assert comp_dyn.base_intensity_bp == legacy_after_24h
    assert comp_dyn.modulation.effective_half_life_seconds >= DAY_SCALE_DECAY_MIN_HALF_LIFE_SECONDS
    assert comp_dyn.modulated_intensity_bp > 3_500
    assert comp_dyn.guard_hysteresis_active is True


def test_n10_asymmetric_hysteresis_negative_stickiness_and_positive_buildup() -> None:
    """Negative/hurt states escalate readily and resist unassisted downward relaxation;
    positive warmth damps single-spike jumps and compounds across micro-interactions."""
    # Schmitt-trigger guard thresholds (enter >=4500, exit <=2800)
    assert evaluate_hysteresis_guard_active(intensity_bp=4_400, previously_active=False) is False
    assert evaluate_hysteresis_guard_active(intensity_bp=4_500, previously_active=False) is True
    assert evaluate_hysteresis_guard_active(intensity_bp=3_200, previously_active=True) is True
    assert evaluate_hysteresis_guard_active(intensity_bp=2_800, previously_active=True) is False

    # Negative upward ease (with mild sensitization when already elevated)
    up = apply_asymmetric_hysteresis_step_bp(dimension="hurt", current_bp=3_000, proposed_target_bp=5_000)
    assert up >= 5_000

    # Negative downward stickiness: unassisted (55%) < living regulation (75%) < genuine repair (100%)
    drop_unassisted = apply_asymmetric_hysteresis_step_bp(
        dimension="hurt",
        current_bp=6_000,
        proposed_target_bp=2_000,
        has_genuine_repair=False,
        living_regulation_boost_bp=0,
    )
    drop_regulated = apply_asymmetric_hysteresis_step_bp(
        dimension="hurt",
        current_bp=6_000,
        proposed_target_bp=2_000,
        has_genuine_repair=False,
        living_regulation_boost_bp=3_000,
    )
    drop_repaired = apply_asymmetric_hysteresis_step_bp(
        dimension="hurt",
        current_bp=6_000,
        proposed_target_bp=2_000,
        has_genuine_repair=True,
    )
    assert drop_unassisted == 3_800
    assert drop_regulated == 3_000
    assert drop_repaired == 2_000
    assert drop_unassisted > drop_regulated > drop_repaired

    # Positive warmth: single-shot jump damped vs repeated micro-interactions compounding steadily
    warm_single = apply_asymmetric_hysteresis_step_bp(
        dimension="warmth",
        current_bp=1_000,
        proposed_target_bp=5_000,
        positive_micro_interactions=1,
    )
    warm_clustered = apply_asymmetric_hysteresis_step_bp(
        dimension="warmth",
        current_bp=1_000,
        proposed_target_bp=3_000,
        positive_micro_interactions=5,
    )
    assert warm_single < 5_000  # single-shot spike capped smoothly
    assert warm_clustered > 3_000  # repeated micro-interactions compound steadily


def test_n10_sleep_reset_vs_late_night_rumination_and_residue_close_guard() -> None:
    """Sleep accelerates acute anger/anxiety reset; late-night awake hours (23:00-04:00)
    slow decay; insomnia never triggers sleep-reset; residue close remains reducer-valid."""
    # Daytime anchor: 14:00+08:00 -> evaluate 6h later at 20:00+08:00 (daytime)
    day_anchor = datetime(2026, 11, 20, 14, 0, tzinfo=SHANGHAI).astimezone(timezone.utc)
    day_eval = day_anchor + timedelta(hours=6)
    # Late-night anchor: 19:30+08:00 -> evaluate 6h later at 01:30+08:00 (late night 23:00-04:00!)
    night_anchor = datetime(2026, 11, 20, 19, 30, tzinfo=SHANGHAI).astimezone(timezone.utc)
    night_eval = night_anchor + timedelta(hours=6)

    assert is_late_night_rumination_hour(day_eval) is False
    assert is_late_night_rumination_hour(night_eval) is True

    ep_day = _make_affect_episode(
        episode_id="affect:anger:day",
        dimension="anger",
        intensity_bp=4_800,
        half_life_seconds=14_400,
        anchored_at=day_anchor,
    )
    ep_night = _make_affect_episode(
        episode_id="affect:anger:night",
        dimension="anger",
        intensity_bp=4_800,
        half_life_seconds=14_400,
        anchored_at=night_anchor,
    )

    # Projection with completed sleep activity after anchor
    sleep_plan = SimpleNamespace(
        plan_id="plan:sleep:1",
        activity_id="activity:sleep:1",
        activity_kind="self_directed.sleep",
        summary="回寝室踏实睡了一觉",
        status="completed",
        owner_actor_ref="agent:companion",
        participant_refs=("agent:companion",),
        last_transitioned_at=day_anchor + timedelta(hours=4),
        authority_origin=SimpleNamespace(
            accepted_event_ref="event:activity-completed:sleep:1",
            accepted_event_type="ActivityCompleted",
            accepted_at=day_anchor + timedelta(hours=4),
        ),
    )
    # Projection with insomnia experience (MUST NOT trigger sleep_reset!)
    insomnia_exp = SimpleNamespace(
        experience_id="exp:insomnia:1",
        status="committed",
        origin=SimpleNamespace(accepted_event_ref="event:exp:insomnia:1"),
        values=SimpleNamespace(
            occurred_from=night_anchor + timedelta(hours=3),
            occurred_to=night_anchor + timedelta(hours=4),
            participant_refs=("agent:companion",),
            source_bindings=(
                SimpleNamespace(
                    response=SimpleNamespace(response_text="翻来覆去失眠睡不着，满脑子还是那句话")
                ),
            ),
        ),
    )
    proj_awake_day = SimpleNamespace(logical_time=day_eval, plans=(), experiences=(), world_occurrences=(), threads=())
    proj_sleep = SimpleNamespace(logical_time=day_eval, plans=(sleep_plan,), experiences=(), world_occurrences=(), threads=())
    proj_late_night = SimpleNamespace(logical_time=night_eval, plans=(), experiences=(insomnia_exp,), world_occurrences=(), threads=())

    snap_day = evaluate_live_affect_state(episodes=(ep_day,), at=day_eval, projection=proj_awake_day)
    snap_sleep = evaluate_live_affect_state(episodes=(ep_day,), at=day_eval, projection=proj_sleep)
    snap_night = evaluate_live_affect_state(episodes=(ep_night,), at=night_eval, projection=proj_late_night)

    # Sleep reset < daytime awake < late-night awake rumination (same 6h elapsed!)
    assert snap_sleep.any_sleep_reset_applied is True
    assert snap_night.any_sleep_reset_applied is False
    assert snap_night.any_late_night_rumination is True
    assert (
        snap_sleep.components[0].modulated_intensity_bp
        < snap_day.components[0].modulated_intensity_bp
        < snap_night.components[0].modulated_intensity_bp
    )

    # Verify build_due_affect_residue_close_events withholds premature close for day-scale heart-worry,
    # and once finally at floor emits an AffectEpisodeDecayed event accepted by affect_reducers!
    hw_ep = _make_affect_episode(
        episode_id="affect:hw:close",
        dimension="hurt",
        intensity_bp=6_200,
        half_life_seconds=3_600,
        anchored_at=day_anchor,
    )
    at_16h = day_anchor + timedelta(hours=16)
    clock_16h = ClockObservation(
        schema_version="world-v2.1",
        tick_id="tick:16h",
        world_id="world:d1",
        logical_time=at_16h,
        logical_time_from=day_anchor,
        logical_time_to=at_16h,
        created_at=at_16h,
        trace_id="trace:16h",
        causation_id="cause:16h",
        correlation_id="corr:16h",
        reason="scheduler_tick",
    )
    clock_ev_16h = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:clock:16h",
        world_id="world:d1",
        event_type="ClockAdvanced",
        logical_time=at_16h,
        created_at=at_16h,
        actor="system:clock",
        source="scheduler",
        trace_id="trace:16h",
        causation_id="cause:clock:16h",
        correlation_id="corr:16h",
        idempotency_key="clock:16h",
        payload={"tick_id": "tick:16h"},
    )
    # Without projection (legacy), 16h >> 1h half-life -> already at floor
    legacy_close = build_due_affect_residue_close_events(
        world_id="world:d1",
        episodes=(hw_ep,),
        baselines=(),
        clock=clock_16h,
        clock_event=clock_ev_16h,
    )
    assert len(legacy_close) == 1
    # With projection (N10 day-scale heart-worry), 16h is NOT closed yet!
    guarded_close = build_due_affect_residue_close_events(
        world_id="world:d1",
        episodes=(hw_ep,),
        baselines=(),
        clock=clock_16h,
        clock_event=clock_ev_16h,
        projection=SimpleNamespace(logical_time=at_16h, plans=(), experiences=(), world_occurrences=(), threads=()),
    )
    assert guarded_close == []

    # After 40 days even day-scale heart-worry reaches floor -> closes cleanly & passes affect_reducers!
    at_40d = day_anchor + timedelta(days=40)
    clock_40d = clock_16h.model_copy(
        update={
            "tick_id": "tick:40d",
            "logical_time": at_40d,
            "logical_time_to": at_40d,
            "created_at": at_40d,
        }
    )
    clock_ev_40d = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:clock:40d",
        world_id="world:d1",
        event_type="ClockAdvanced",
        logical_time=at_40d,
        created_at=at_40d,
        actor="system:clock",
        source="scheduler",
        trace_id="trace:40d",
        causation_id="cause:clock:40d",
        correlation_id="corr:40d",
        idempotency_key="clock:40d",
        payload={"tick_id": "tick:40d"},
    )
    final_close = build_due_affect_residue_close_events(
        world_id="world:d1",
        episodes=(hw_ep,),
        baselines=(),
        clock=clock_40d,
        clock_event=clock_ev_40d,
        projection=SimpleNamespace(logical_time=at_40d, plans=(), experiences=(), world_occurrences=(), threads=()),
    )
    assert len(final_close) == 1
    from companion_daemon.world_v2.affect_events import AffectEpisodeDecayedPayload

    reduced = decay_affect_episode(
        (hw_ep,),
        AffectEpisodeDecayedPayload.model_validate_json(final_close[0].payload_json),
        logical_time=at_40d,
        baselines=(),
    )
    assert reduced[0].status == "decayed"


def test_n10_living_emotion_regulation_closure_and_grounded_walking_in_cue() -> None:
    """Committed offline soothing/social experiences (walk, music, NPC hangout) produce
    source-bound attenuation in affect_decay_runtime + homeostatic_tension + walking_in gloss."""
    anchor = datetime(2026, 11, 20, 10, 0, tzinfo=SHANGHAI).astimezone(timezone.utc)
    eval_at = anchor + timedelta(hours=8)  # 18:00+08:00 daytime

    ep = _make_affect_episode(
        episode_id="affect:reg:1",
        dimension="sadness",
        intensity_bp=5_600,
        half_life_seconds=14_400,
        anchored_at=anchor,
    )
    walk_exp = SimpleNamespace(
        experience_id="exp:walk:1",
        status="committed",
        origin=SimpleNamespace(accepted_event_ref="event:exp:walk:1"),
        values=SimpleNamespace(
            occurred_from=anchor + timedelta(hours=2),
            occurred_to=anchor + timedelta(hours=3),
            participant_refs=("agent:companion",),
            source_bindings=(
                SimpleNamespace(
                    response=SimpleNamespace(response_text="戴着耳机在操场慢走吹风听歌，心里清静不少")
                ),
            ),
        ),
    )
    npc_occ = SimpleNamespace(
        occurrence_id="occ:npc-coffee:1",
        status="settled",
        settled_at=anchor + timedelta(hours=5),
        settlement_event_ref="event:occ:npc-coffee:1",
        participant_refs=("agent:companion", "npc:lin-wan"),
        result_payload_ref="content:occ:npc-coffee:1",
    )
    # Conflict with an NPC must NEVER count as soothing regulation!
    npc_fight_occ = SimpleNamespace(
        occurrence_id="occ:npc-fight:1",
        status="settled",
        settled_at=anchor + timedelta(hours=4),
        settlement_event_ref="event:occ:npc-fight:1",
        participant_refs=("agent:companion", "npc:zhou-xu"),
        result_payload_ref="content:occ:npc-fight:1",
    )
    content_texts = {
        "content:occ:npc-coffee:1": "和林晚在奶茶店坐着聊了半小时闲天",
        "content:occ:npc-fight:1": "和周叙因为社团排班拌嘴吵架很糟心",
    }

    proj_base = SimpleNamespace(
        logical_time=eval_at,
        relationship_states=(
            SimpleNamespace(
                subject_ref="user:geoff",
                stage="close_friend",
                variables=SimpleNamespace(closeness_bp=5_000),
            ),
        ),
        affect_episodes=(ep,),
        plans=(),
        experiences=(),
        world_occurrences=(npc_fight_occ,),
        threads=(),
        committed_world_event_refs=(),
    )
    proj_regulated = SimpleNamespace(
        logical_time=eval_at,
        relationship_states=proj_base.relationship_states,
        affect_episodes=(ep,),
        plans=(),
        experiences=(walk_exp,),
        world_occurrences=(npc_occ, npc_fight_occ),
        threads=(),
        committed_world_event_refs=(),
    )

    reg_base = extract_living_regulation_context(
        proj_base,
        window_start=anchor,
        at=eval_at,
        life_content_texts=content_texts,
    )
    assert reg_base.total_attenuation_boost_bp == 0
    assert reg_base.evidences == ()

    reg_ctx = extract_living_regulation_context(
        proj_regulated,
        window_start=anchor,
        at=eval_at,
        life_content_texts=content_texts,
    )
    # Solo hobby keywords (walk/music) never assert automatic soothing; structured NPC company does.
    assert reg_ctx.source_event_refs == ("event:occ:npc-coffee:1",)
    assert "event:exp:walk:1" not in reg_ctx.source_event_refs
    assert "event:occ:npc-fight:1" not in reg_ctx.source_event_refs
    assert reg_ctx.total_attenuation_boost_bp == 3_000

    # Affect decay & homeostatic tension both reflect structured NPC company attenuation deterministically
    dyn_base = evaluate_live_affect_state(
        episodes=(ep,),
        at=eval_at,
        projection=proj_base,
        life_content_texts=content_texts,
    )
    dyn_reg = evaluate_live_affect_state(
        episodes=(ep,),
        at=eval_at,
        projection=proj_regulated,
        life_content_texts=content_texts,
    )
    assert dyn_reg.components[0].modulated_intensity_bp < dyn_base.components[0].modulated_intensity_bp

    t_base = project_homeostatic_tension(
        proj_base,
        logical_time=eval_at,
        last_user_observation_at=anchor,
        life_content_texts=content_texts,
    )
    t_reg = project_homeostatic_tension(
        proj_regulated,
        logical_time=eval_at,
        last_user_observation_at=anchor,
        life_content_texts=content_texts,
    )
    assert t_base.heart_worry_active is True
    assert t_reg.living_regulation_attenuation_bp == 3_000
    assert t_reg.effective_neg_intensity_bp < t_base.effective_neg_intensity_bp

    # Walking-in somatic cue is strictly objective & source-bound: zero scripted emotional outcome, zero 「」
    dim_peak = {"sadness": dyn_reg.components[0].modulated_intensity_bp}
    cue = project_living_emotion_regulation_cue(dim_peak=dim_peak, regulation_context=reg_ctx, logical_time=eval_at)
    assert cue is not None
    assert "刚才跟身边人待过一阵" in cue
    assert "林晚" in cue or "奶茶店" in cue
    assert "心口那股堵劲缓开了些" not in cue
    assert "「" not in cue and "」" not in cue

    gloss = _felt_affect_experiential_gloss(dim_peak, regulation_context=reg_ctx, logical_time=eval_at)
    assert cue in gloss
    assert "「" not in gloss and "」" not in gloss

    # Zero fabricated cue when no committed sleep/NPC-company events exist during daytime
    assert project_living_emotion_regulation_cue(dim_peak=dim_peak, regulation_context=reg_base, logical_time=eval_at) is None

    # Late-night awake objective circadian cue at 01:30+08:00 (no scripted rumination assertion)
    late_night = datetime(2026, 11, 21, 1, 30, tzinfo=SHANGHAI).astimezone(timezone.utc)
    night_cue = project_living_emotion_regulation_cue(dim_peak={"hurt": 4_200}, logical_time=late_night)
    assert night_cue is not None
    assert "夜深" in night_cue
    assert "越想越清醒" not in night_cue
    assert "「" not in night_cue and "」" not in night_cue

    # Canonical JSON carriers in world_v2_life_content must unwrap to clean prose
    # (never leaking raw JSON keys and never false-matching 'nap' inside 'snapshot_id')
    json_exp = SimpleNamespace(
        experience_id="exp:json-carrier:1",
        status="committed",
        origin=SimpleNamespace(accepted_event_ref="event:exp:json-carrier:1"),
        values=SimpleNamespace(
            occurred_from=anchor + timedelta(hours=1),
            occurred_to=anchor + timedelta(hours=2),
            participant_refs=("agent:companion", "npc:lin-wan"),
            summary_ref="life:exp:json:1",
            source_bindings=(),
        ),
    )
    json_non_sleep_occ = SimpleNamespace(
        occurrence_id="occ:json-snapshot:1",
        status="settled",
        settled_at=anchor + timedelta(hours=3),
        settlement_event_ref="event:occ:json-snapshot:1",
        participant_refs=("agent:companion",),
        result_payload_ref="life:occ:json:2",
    )
    json_content = {
        "life:exp:json:1": '{"character_response":{"actor_ref":"agent:companion","response_text":"晚饭后顺着操场边散步吹风，听了两首轻音乐"}}',
        "life:occ:json:2": '{"contract":"world-consequence.3","snapshot_id":"snap-123","environment_text":"教务楼门口排队核对材料"}',
    }
    proj_json = SimpleNamespace(
        logical_time=eval_at,
        plans=(),
        experiences=(json_exp,),
        world_occurrences=(json_non_sleep_occ,),
        threads=(),
    )
    reg_json = extract_living_regulation_context(
        proj_json,
        window_start=anchor,
        at=eval_at,
        life_content_texts=json_content,
    )
    assert reg_json.sleep_reset_completed is False
    assert len(reg_json.evidences) == 1
    assert "{" not in reg_json.evidences[0].summary
    assert "散步吹风" in reg_json.evidences[0].summary
    json_cue = project_living_emotion_regulation_cue(dim_peak=dim_peak, regulation_context=reg_json, logical_time=eval_at)
    assert json_cue is not None
    assert "{" not in json_cue and "character_response" not in json_cue
    assert "散步吹风" in json_cue


def test_wave_d_coordinator_seams_lived_moment_and_runtime_forwarding() -> None:
    """Verify coordinator seams forward lived experiences & logical_time into _lived_moment and runtime decay."""
    import inspect
    from companion_daemon.world_v2.character_interior.contracts import _lived_moment
    from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import audit_slim4_context_health
    from companion_daemon.world_v2 import runtime as world_runtime_mod

    now = datetime(2026, 11, 21, 14, 0, tzinfo=timezone.utc)
    rendered = _lived_moment(
        week_diary=[],
        logical_time=now,
        affect=[{
            "status": "active",
            "components": [{"dimension": "sadness", "intensity_bp": 4200}],
        }],
        recent_self_experiences=[{
            "experience_id": "exp:walk:seam:1",
            "occurred_to": "2026-11-21T13:10:00+00:00",
            "participant_refs": ["agent:companion", "npc:linwan"],
            "what_happened": "跟林晚在操场散步吹风聊了一会儿",
        }],
        automatic_prefetch=[{
            "source_ref": "dialogue-episode:old:1",
            "source_slice": "dialogue_recall",
            "occurred_from": "2026-09-10T10:00:00+00:00",
            "occurred_to": "2026-09-10T10:15:00+00:00",
            "text": "一段聊天：\n他：那天在旧书店门口碰见一只橘猫\n我：对呀还蹲着蹭裤脚",
        }],
        materials={"logical_time": now.isoformat()},
    )
    assert rendered is not None
    assert "刚才跟身边人待过一阵（跟林晚在操场散步吹风聊了一会儿）" in rendered
    assert "心口那股堵劲缓开了些" not in rendered
    assert "「" not in rendered and "」" not in rendered
    health = audit_slim4_context_health({"walking_in": rendered})
    assert health.violations == ()

    # Ensure WorldRuntime forwards `projection=` to build_due_affect_residue_close_events
    decay_src = inspect.getsource(world_runtime_mod.WorldRuntime._affect_decay_events)
    assert "projection=projection" in decay_src

