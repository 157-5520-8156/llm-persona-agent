from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
)
from companion_daemon.world_v2.character_interior.inbound_tool_contract import (
    expand_atomic_slim_payload,
)
from companion_daemon.world_v2.chat_life_intent_contract import (
    LifeIntentDraft,
    known_seed_location_refs,
)
from companion_daemon.world_v2.chat_life_intent_runtime import (
    ChatLifeIntentError,
    ChatLifeIntentPlannedReader,
    ChatLifeIntentRuntime,
    PLAN_PREFIX as CHAT_PLAN_PREFIX,
)
from companion_daemon.world_v2.chat_life_plan_consideration import pending_opportunities
from companion_daemon.world_v2.clock_authority import (
    CLOCK_AUTHORITY_POLICY_DIGEST,
    CLOCK_AUTHORITY_POLICY_VERSION,
)
from companion_daemon.world_v2.day_open_life_intent_runtime import (
    COUNTERPART_WORLD_LEAD_NOTE,
    extract_counterpart_world_leads,
    format_day_open_counterpart_leads_note,
)
from companion_daemon.world_v2.event_identity import domain_idempotency_key
from companion_daemon.world_v2.external_world_perception import (
    AuditedLiveCharacterAttentionResult,
    CapsuleBackedLiveAttentionContextPort,
    CapsuleBackedShadowAttentionContextPort,
    ExternalSignalSourceFailure,
    ExternalSignalSourceItem,
    ExternalSignalSourcePage,
    LiveAttentionRuntime,
    LiveCharacterAttentionContext,
    LiveCharacterAttentionResult,
    LiveCharacterAttentionSelection,
    PerceptionChannelProof,
    RecordedSignalSourceAdapter,
    SQLiteWorldPerceptionHub,
    SourcePolicyRevision,
    SourceProfile,
    StaticLiveAttentionChannelPort,
    build_production_source_profiles,
    collect_interest_and_lead_attention_items,
    load_external_perception_source_registry,
)
from companion_daemon.world_v2.external_world_perception.live_attention import (
    SQLiteLiveAttentionCoordinator,
)
from companion_daemon.world_v2.external_world_perception.registry import (
    external_perception_registry_health,
)
from companion_daemon.world_v2.ledger_context_resolver import (
    context_capsule_compiler_from_ledger,
)
from companion_daemon.world_v2.life_ecology_activity import ActivityOpeningCatalog
from companion_daemon.world_v2.model_context_reading import split_lived_moment_clauses
from companion_daemon.world_v2.plugins.perception_bilibili.walking_in import (
    _walking_in_recent_browsed_tidbit,
)
from companion_daemon.world_v2.proposal_audit_schemas import (
    ModelResultRecordedPayload,
    ProposalRecordedV2Payload,
    RecordedCharacterInteriorTurnLineage,
    RecordedModelDecisionContext,
    RecordedModelResultAudit,
    RecordedModelRoute,
    canonical_json as audit_canonical_json,
    model_audit_json,
    sha256 as audit_sha256,
)
from companion_daemon.world_v2.proposal_envelope import (
    CanonicalTypedPayload,
    DecisionProposal,
    ProposalEvidenceRef,
    TypedChange,
)
from companion_daemon.world_v2.schemas import (
    Observation,
    ProjectionCursor,
    WorldEvent,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger
from companion_daemon.world_v2.world_outlook_request import (
    decode_outlook_request,
    encode_outlook_request,
)
from companion_daemon.world_v2.world_outlook_runtime import (
    WorldOutlookRuntime,
    _encode_story_request,
)

NOW = datetime(2026, 11, 21, 6, 0, tzinfo=UTC)
WORLD_ID = "world:wave-b2:test"
ACTOR_REF = "agent:companion"
REPO_ROOT = Path(__file__).resolve().parents[1]
ACTIVE_REGISTRY_PATH = REPO_ROOT / "configs" / "external-perception-sources.multi.json"


def _policy(rev: str, *, may_quote: bool = True) -> SourcePolicyRevision:
    return SourcePolicyRevision(
        policy_revision=rev,
        may_fetch=True,
        may_cache_raw=True,
        may_store_normalized_summary=True,
        may_embed=False,
        may_expose_to_character_model=True,
        may_quote=may_quote,
        may_freeze_durable_snapshot=True,
        maximum_raw_retention_seconds=7200,
        maximum_signal_retention_seconds=86400,
        maximum_normalized_retention_seconds=86400,
    )


def _boot_world_ledger(tmp_path: Path, *, world_id: str = WORLD_ID) -> SQLiteWorldLedger:
    ledger = SQLiteWorldLedger(path=tmp_path / "world.sqlite", world_id=world_id)
    started = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:world-started:1",
        world_id=world_id,
        event_type="WorldStarted",
        logical_time=NOW,
        created_at=NOW,
        actor="system:bootstrap",
        source="world-v2:bootstrap",
        trace_id="trace:boot",
        causation_id="cause:boot",
        correlation_id="corr:boot",
        idempotency_key="idem:world-started:1",
        payload={},
    )
    ledger.commit_at_cursor(
        (started,),
        expected_cursor=ProjectionCursor(
            world_revision=0, deliberation_revision=0, ledger_sequence=0
        ),
        commit_id="commit:boot",
    )
    return ledger


def _advance_clock(ledger: SQLiteWorldLedger, target_time: datetime, *, seq: int) -> WorldEvent:
    proj = ledger.project()
    event_id = f"event:clock:{seq}"
    payload = {
        "logical_time_from": proj.logical_time.isoformat(),
        "logical_time_to": target_time.isoformat(),
        "reason": "scheduler_tick",
        "policy_version": CLOCK_AUTHORITY_POLICY_VERSION,
        "policy_digest": CLOCK_AUTHORITY_POLICY_DIGEST,
    }
    ev = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=ledger.world_id,
        event_type="ClockAdvanced",
        logical_time=target_time,
        created_at=target_time,
        actor="system:clock",
        source="world-v2:clock",
        trace_id=f"trace:clock:{seq}",
        causation_id=event_id,
        correlation_id="corr:clock",
        idempotency_key=domain_idempotency_key(
            event_type="ClockAdvanced", world_id=ledger.world_id, payload=payload
        )
        or f"idem:clock:{seq}",
        payload=payload,
    )
    ledger.commit_at_cursor(
        (ev,),
        expected_cursor=ProjectionCursor(
            world_revision=proj.world_revision,
            deliberation_revision=proj.deliberation_revision,
            ledger_sequence=proj.ledger_sequence,
        ),
        commit_id=f"commit:clock:{seq}",
    )
    return ev


# ---------------------------------------------------------------------------
# 1. B06 Part 1: Compliant Multi-Source Registry, Degradation & Walking-In
# ---------------------------------------------------------------------------


def test_active_registry_broadens_compliant_sources_and_preserves_d15_red_line() -> None:
    registry = load_external_perception_source_registry(ACTIVE_REGISTRY_PATH)
    health = external_perception_registry_health(registry)

    enabled = [src for src in registry.sources if src.enabled]
    enabled_ids = {src.source_id for src in enabled}

    assert health.enabled_source_count == 6
    assert enabled_ids == {
        "cn.social.bilibili.popular.v1",
        "cn.culture.sspai.feed.v1",
        "cn.culture.gcores.feed.v1",
        "cn.culture.ftchinese.lifestyle.v1",
        "cn.culture.chinanews.culture.v1",
        "cn.life.chinanews.life.v1",
    }

    # D15 red line: ZERO rsshub / unlicensed aggregation sources enabled
    for src in registry.sources:
        if src.adapter_kind == "rsshub":
            assert src.enabled is False
            assert src.policy.may_fetch is False

    # Every enabled RSS source is strictly compliant, HTTPS-only, and live-retention safe
    for src in enabled:
        assert src.endpoint.startswith("https://")
        assert src.policy.may_fetch is True
        assert src.policy.may_expose_to_character_model is True
        assert src.policy.may_freeze_durable_snapshot is True
        assert src.policy.may_store_normalized_summary is True
        assert src.policy.may_quote is True
        # Must outlive production WORLD_V2_EXTERNAL_PERCEPTION_MERGE_WAIT_SECONDS=1800 + tick
        assert src.raw_retention_seconds > 1800 + 60

    # Production factory builds all 6 live profiles without error
    async def _check_factory() -> None:
        async with httpx.AsyncClient(follow_redirects=False, trust_env=False) as client:
            result = build_production_source_profiles(
                deployment_mode="live",
                registry_path=ACTIVE_REGISTRY_PATH,
                http_client=client,
            )
            assert result.status == "ready"
            assert result.reason == "ready"
            assert len(result.source_profiles) == 6

    import asyncio

    asyncio.run(_check_factory())


@pytest.mark.asyncio
async def test_hub_cleanly_degrades_offline_source_without_blocking_healthy_sources(
    tmp_path: Path,
) -> None:
    failing_src = RecordedSignalSourceAdapter(
        source_id="cn.culture.offline.v1",
        pages=(ExternalSignalSourceFailure("source_timeout"),),
    )
    healthy_book_src = RecordedSignalSourceAdapter(
        source_id="cn.culture.ftchinese.lifestyle.v1",
        pages=(
            ExternalSignalSourcePage(
                evidence_media_type="application/xml",
                evidence_bytes=b"<rss>book review</rss>",
                items=(
                    ExternalSignalSourceItem(
                        upstream_item_id="ft:book-1",
                        gateway_ref="direct-rss:https://www.ftchinese.com/rss/lifestyle",
                        upstream_publisher_ref="publisher:ftchinese",
                        signal_kind="publisher_literary_essay_signal",
                        headline="对话布克奖得主：我想写崩塌世界中的人",
                        licensed_summary="作家谈写作不是预言灾难，而是回应此刻的焦虑与日常。",
                        canonical_url="https://www.ftchinese.com/story/001",
                        published_at=NOW - timedelta(hours=1),
                    ),
                ),
            ),
        ),
    )
    hub = SQLiteWorldPerceptionHub(
        path=tmp_path / "perception.sqlite",
        sources=(
            SourceProfile(
                adapter=failing_src,
                policy=_policy("policy:offline:1"),
                poll_interval_seconds=600,
                signal_ttl_seconds=21600,
                raw_retention_seconds=7200,
            ),
            SourceProfile(
                adapter=healthy_book_src,
                policy=_policy("policy:ft:1"),
                poll_interval_seconds=600,
                signal_ttl_seconds=21600,
                raw_retention_seconds=7200,
            ),
        ),
        wall_clock=lambda: NOW,
    )
    try:
        r1 = await hub.advance_once(observed_at=NOW)
        r2 = await hub.advance_once(observed_at=NOW)
        assert {r1.status, r2.status} == {"retry_wait", "progressed"}
        health = hub.health_snapshot()
        by_id = {s.source_id: s for s in health.source_states}
        assert by_id["cn.culture.offline.v1"].state == "retry_wait"
        assert by_id["cn.culture.ftchinese.lifestyle.v1"].state == "healthy"
        assert by_id["cn.culture.ftchinese.lifestyle.v1"].accepted_revision_count == 1
    finally:
        await hub.aclose()


@pytest.mark.asyncio
async def test_multi_source_attention_window_balances_candidates_round_robin(
    tmp_path: Path,
) -> None:
    source_ids = (
        "cn.social.bilibili.popular.v1",
        "cn.culture.sspai.feed.v1",
        "cn.culture.ftchinese.lifestyle.v1",
        "cn.culture.chinanews.culture.v1",
    )
    profiles = []
    for idx, sid in enumerate(source_ids):
        items = tuple(
            ExternalSignalSourceItem(
                upstream_item_id=f"{sid}:item:{j}",
                gateway_ref=f"direct:{sid}",
                upstream_publisher_ref=f"publisher:{idx}",
                signal_kind="publisher_culture_signal" if idx > 0 else "bilibili_popular_video",
                headline=f"主题{idx}-{j} 独立内容标题",
                licensed_summary=f"来自 {sid} 的第 {j} 条正文摘要。",
                canonical_url=f"https://example.com/{idx}/{j}",
                published_at=NOW - timedelta(minutes=10 + j),
            )
            for j in range(5)
        )
        profiles.append(
            SourceProfile(
                adapter=RecordedSignalSourceAdapter(
                    source_id=sid,
                    pages=(
                        ExternalSignalSourcePage(
                            evidence_media_type="application/xml",
                            evidence_bytes=f"<feed>{sid}</feed>".encode(),
                            items=items,
                        ),
                    ),
                ),
                policy=_policy(f"policy:{sid}:1"),
                poll_interval_seconds=600,
                signal_ttl_seconds=21600,
                raw_retention_seconds=7200,
            )
        )

    captured_windows = []

    class _ContextPort:
        async def freeze_attention_context(self, *, world_id, actor_ref, observed_at):
            return LiveCharacterAttentionContext(
                world_id=world_id,
                actor_ref=actor_ref,
                pinned_world_cursor=ProjectionCursor(
                    world_revision=1, deliberation_revision=1, ledger_sequence=1
                ),
                world_logical_time=observed_at,
                situation=(),
                relevant_context=(),
                available_channels=(
                    PerceptionChannelProof(
                        channel_ref="channel:multi",
                        channel_kind="public_information_feed",
                        evidence_refs=("event:cap:1",),
                        accessible_source_ids=source_ids,
                        valid_until=observed_at + timedelta(hours=2),
                    ),
                ),
            )

    class _NoSelectModel:
        model_id = "fixture-multi-source"

        async def consider_attention(self, request):
            captured_windows.append(request.window)
            decision = LiveCharacterAttentionResult(selections=())
            decision_json = audit_canonical_json(decision.model_dump(mode="json"))
            proposal_hash = "sha256:" + audit_sha256(decision_json)
            call_id = f"call:{request.attention_attempt_id}"
            resp_hash = audit_sha256(decision_json)
            result_ref = "model-result:" + audit_sha256(
                audit_canonical_json({"model_call_id": call_id, "response_hash": resp_hash})
            )
            audit = RecordedModelResultAudit(
                model_call_id=call_id,
                model_result_ref=result_ref,
                attempt_id=request.attention_attempt_id,
                route=RecordedModelRoute(
                    tier="flash",
                    reason_code="external_perception.character_attention",
                    router_version="fixture.1",
                ),
                model_id=self.model_id,
                model_version="1",
                request_hash=audit_sha256(request.model_dump_json()),
                response_hash=resp_hash,
                status="proposal_validated",
            )
            audit_json = model_audit_json(audit)
            return AuditedLiveCharacterAttentionResult(
                decision=decision,
                model_result=ModelResultRecordedPayload(
                    model_result_ref=result_ref,
                    deliberation_result_id="delib:" + audit_sha256(audit_json),
                    proposal_hash=proposal_hash,
                    model_call_id=call_id,
                    attempt_id=request.attention_attempt_id,
                    capsule_id=request.window.candidate_set_hash,
                    trigger_ref=request.attention_attempt_id,
                    evaluated_world_revision=1,
                    attempt_index=0,
                    attempt_count=1,
                    audit_json=audit_json,
                    audit_hash=audit_sha256(audit_json),
                ),
            )

    class _UnusedAcceptance:
        async def accept_external_perception(self, delivery):
            raise AssertionError("no selection should not accept")

    t = NOW
    hub = SQLiteWorldPerceptionHub(
        path=tmp_path / "multi.sqlite",
        sources=tuple(profiles),
        wall_clock=lambda: t,
        live_attention=LiveAttentionRuntime(
            world_id=WORLD_ID,
            actor_ref=ACTOR_REF,
            attention_policy_revision="external-attention:live:multi-test",
            deployment_mode_revision="live:multi-test",
            worker_id="worker:test",
            context_port=_ContextPort(),
            model=_NoSelectModel(),
            acceptance_port=_UnusedAcceptance(),
            merge_wait_seconds=60,
            max_candidate_dossiers=8,
        ),
    )
    try:
        # Advance through all 4 due sources + the merge_wait window opening step
        statuses: list[str] = []
        for _ in range(10):
            res = await hub.advance_once(observed_at=t)
            statuses.append(res.status)
            if not res.more_due:
                break
        assert statuses.count("progressed") == 4
        assert "window_wait" in statuses
        t = NOW + timedelta(seconds=65)
        att_res = await hub.advance_once(observed_at=t)
        assert att_res.status == "attention_no_selection"
        assert len(captured_windows) == 1
        window = captured_windows[0]
        assert len(window.candidates) == 8
        counts: dict[str, int] = {}
        for dossier in window.candidates:
            sid = dossier.model_visible_material[0].source_id
            counts[sid] = counts.get(sid, 0) + 1
        # Round-robin across 4 sources with limit 8 gives exact 2 per source!
        assert counts == {sid: 2 for sid in source_ids}
    finally:
        await hub.aclose()


def test_walking_in_browsed_tidbit_generalizes_across_all_sources_and_respects_slim4_hygiene() -> (
    None
):
    # 1. Literary / book editorial RSS source
    book_item = {
        "influence_id": "life-influence:external-perception:ft-1",
        "source_id": "cn.culture.ftchinese.lifestyle.v1",
        "signal_kind": "publisher_literary_essay_signal",
        "headline": "对话布克奖得主：我想写崩塌世界中的人",
        "subjective_summary": "她说科幻不是预言灾难而是回应此刻的焦虑，这句话有点戳我。",
        "may_quote": True,
        "licensed_summary": "这位作家认为写灾难故事并非为了预见未来，而是回应当下正身处其中的危机与人情。",
    }
    clause_book = _walking_in_recent_browsed_tidbit(perception=[book_item])
    assert clause_book is not None
    assert "手边刚刷到的闲事：对话布克奖得主" in clause_book
    assert "原文摘录：这位作家认为写灾难故事并非为了预见未来" in clause_book
    assert "书影/文化见闻" in clause_book
    assert "UP主" not in clause_book
    assert len(split_lived_moment_clauses(clause_book + "。")) == 1

    # 2. Social/life RSS source
    life_item = {
        "influence_id": "life-influence:external-perception:cns-life-1",
        "source_id": "cn.life.chinanews.life.v1",
        "signal_kind": "publisher_social_life_signal",
        "headline": "500元以下的羽绒服，到底能不能买？",
        "subjective_summary": "刚看到这篇挑羽绒服的实测，原来充绒量和蓬松度差这么多。",
        "may_quote": True,
        "licensed_summary": "今年秋冬基础款羽绒服热卖，绒子含量、充绒量、蓬松度决定保暖性。",
    }
    clause_life = _walking_in_recent_browsed_tidbit(perception=[life_item])
    assert clause_life is not None
    assert "生活/社会观察" in clause_life
    assert "原文摘录：" in clause_life
    assert len(split_lived_moment_clauses(clause_life + "。")) == 1

    # 3. Respects may_quote=False privacy/licensing boundary
    no_quote_clause = _walking_in_recent_browsed_tidbit(
        perception=[{**book_item, "may_quote": False}]
    )
    assert no_quote_clause is not None
    assert "原文摘录" not in no_quote_clause
    assert "网友原话" not in no_quote_clause

    # 4. Withhold item is skipped
    assert (
        _walking_in_recent_browsed_tidbit(
            perception=[{**book_item, "privacy_class": "withhold"}]
        )
        is None
    )

    # 5. slim4 context health audit stays 0 violations when embedded in current_inner_moment
    packet = {
        "current_trigger_message": {
            "current_inner_moment": f"当下环境：宿舍书桌前。{clause_book}。",
        },
        "inner_life_snapshot": {
            "materials": {
                "lived_moment": f"当下环境：宿舍书桌前。{clause_book}。",
                "perception": [book_item],
                "recent_dialogue": [],
            }
        },
    }
    health = audit_slim4_context_health(packet)
    assert health.violations == ()
    assert health.has_non_present_inner_moment_clauses is False


# ---------------------------------------------------------------------------
# 2. B06 Part 2: Interest <-> External Perception Bi-Directional Evolution
# ---------------------------------------------------------------------------


def test_collect_interest_and_lead_attention_items_projects_tastes_wishlists_and_leads() -> None:
    understandings = (
        SimpleNamespace(
            version_ref="memory-understanding:taste-1",
            facet="personal_taste",
            summary="偏爱冷静克制的城市散文和胶片摄影，不太喜欢强行煽情的鸡汤文。",
            selected_at=NOW - timedelta(hours=2),
            receipt_ref="event:mc:receipt:1",
            read_status="active",
        ),
        SimpleNamespace(
            version_ref="memory-understanding:wish-1",
            facet="shared_wishlist",
            summary="之前跟他随口说过等入冬想去逛一次旧书展再喝热美式。",
            selected_at=NOW - timedelta(hours=3),
            receipt_ref="event:mc:receipt:2",
            read_status="active",
        ),
        SimpleNamespace(
            version_ref="memory-understanding:longing-1",
            facet="personal_longing",
            summary="最近悄悄想找几本冷门译林口袋本随身看。",
            selected_at=NOW - timedelta(hours=4),
            receipt_ref="event:mc:receipt:3",
            read_status="active",
        ),
        SimpleNamespace(
            version_ref="memory-understanding:self-routine",
            facet="private_self",
            summary="这周早八比较多。",
            selected_at=NOW - timedelta(hours=1),
            receipt_ref="event:mc:receipt:4",
            read_status="active",
        ),
        SimpleNamespace(
            version_ref="memory-understanding:withheld",
            facet="personal_taste",
            summary="不可泄露",
            selected_at=NOW,
            receipt_ref="event:mc:receipt:5",
            read_status="active",
            privacy_class="withhold",
        ),
    )
    relevant_facts_slice = SimpleNamespace(
        availability="available",
        items=(
            SimpleNamespace(
                item_ref="fact:user-film-rec",
                privacy_class="personal",
                payload_json=json.dumps(
                    {
                        "fact_id": "fact:user-film-rec",
                        "subject_ref": "user:geoff",
                        "predicate_code": "recommended_film",
                        "source_excerpt": "他前几天顺口安利了是枝裕和的老片《步履不停》，说冬天看挺舒服。",
                        "privacy_class": "personal",
                        "status": "active",
                        "source_observation_id": "observation:qq:1",
                        "occurred_at": (NOW - timedelta(days=1)).isoformat(),
                    },
                    ensure_ascii=False,
                ),
                source_bindings=(
                    SimpleNamespace(
                        source_kind="committed_event",
                        authority_type="FactCommittedV2",
                        ref="event:fact:user-film-rec",
                        source_world_revision=10,
                        immutable_hash="a" * 64,
                    ),
                ),
            ),
            SimpleNamespace(
                item_ref="fact:npc-skip",
                privacy_class="personal",
                payload_json=json.dumps(
                    {
                        "fact_id": "fact:npc-skip",
                        "subject_ref": "npc:linwan",
                        "predicate_code": "schedule",
                        "source_excerpt": "林晚周五去社团。",
                        "privacy_class": "personal",
                        "status": "active",
                    },
                    ensure_ascii=False,
                ),
                source_bindings=(
                    SimpleNamespace(
                        source_kind="committed_event",
                        authority_type="FactCommittedV2",
                        ref="event:fact:npc-skip",
                        source_world_revision=11,
                        immutable_hash="b" * 64,
                    ),
                ),
            ),
        ),
    )
    fake_capsule = SimpleNamespace(relevant_facts=relevant_facts_slice)
    items = collect_interest_and_lead_attention_items(
        actor_ref=ACTOR_REF,
        capsule=fake_capsule,  # type: ignore[arg-type]
        understandings=understandings,
        limit=10,
    )
    refs = [it.context_ref for it in items]
    assert "context:interest_understanding:memory-understanding:taste-1" in refs
    assert "context:interest_understanding:memory-understanding:wish-1" in refs
    assert "context:interest_understanding:memory-understanding:longing-1" in refs
    assert "context:counterpart_cultural_lead:fact:user-film-rec" in refs
    assert "context:interest_understanding:memory-understanding:self-routine" not in refs
    assert "context:interest_understanding:memory-understanding:withheld" not in refs
    assert "context:counterpart_cultural_lead:fact:npc-skip" not in refs

    # Verify non-directive framing & imagination isolation on shared_wishlist / personal_longing
    wish_item = next(it for it in items if "wish-1" in it.context_ref)
    wish_payload = json.loads(wish_item.text)
    assert wish_payload["authority"] == "non_directive_background_interest_context"
    assert wish_payload["epistemic_status"] == "imagination_or_longing_not_committed_plan"


@pytest.mark.asyncio
async def test_capsule_backed_live_attention_context_enriches_and_validates_cited_taste_refs(
    tmp_path: Path,
) -> None:
    ledger = _boot_world_ledger(tmp_path)
    compiler = context_capsule_compiler_from_ledger(ledger=ledger)
    proj = ledger.project()
    cap_ev_ref = proj.committed_world_event_refs[0].event_id
    channel = StaticLiveAttentionChannelPort(
        (
            PerceptionChannelProof(
                channel_ref="channel:public:test",
                channel_kind="public_information_feed",
                evidence_refs=(cap_ev_ref,),
                accessible_source_ids=("cn.culture.ftchinese.lifestyle.v1",),
                valid_until=NOW + timedelta(hours=2),
            ),
        )
    )

    class _StubUnderstandingReader:
        def read(self, _projection):
            return SimpleNamespace(
                active=(
                    SimpleNamespace(
                        version_ref="memory-understanding:taste-book",
                        facet="personal_taste",
                        summary="最近对译林译本和文学访谈特别有兴致。",
                        selected_at=NOW - timedelta(hours=1),
                        receipt_ref=cap_ev_ref,
                        read_status="active",
                    ),
                )
            )

    live_port = CapsuleBackedLiveAttentionContextPort(
        ledger=ledger,
        capsule_compiler=compiler,
        channel_port=channel,
        understanding_reader=_StubUnderstandingReader(),
    )
    shadow_port = CapsuleBackedShadowAttentionContextPort(
        ledger=ledger,
        capsule_compiler=compiler,
        channel_port=channel,
        understanding_reader=_StubUnderstandingReader(),
    )
    live_ctx = await live_port.freeze_attention_context(
        world_id=WORLD_ID, actor_ref=ACTOR_REF, observed_at=NOW
    )
    shadow_ctx = await shadow_port.freeze_attention_context(
        world_id=WORLD_ID, actor_ref=ACTOR_REF, observed_at=NOW
    )
    assert any(
        item.context_kind == "interest_understanding"
        and "memory-understanding:taste-book" in item.context_ref
        for item in live_ctx.relevant_context
    )
    assert any(
        item.context_kind == "interest_understanding"
        and "memory-understanding:taste-book" in item.context_ref
        for item in shadow_ctx.relevant_context
    )

    # Verify _validate_result accepts citing the enriched understanding ref in attended_context_refs
    from companion_daemon.world_v2.external_world_perception.contracts import (
        LicensedEvidenceView,
        PerceptionDossier,
        PerceptionWindow,
    )

    dossier = PerceptionDossier(
        candidate_ref="perception-candidate:1",
        exact_signal_revisions=("signal:rev:1",),
        accessible_channels=shadow_ctx.available_channels,
        model_visible_material=(
            LicensedEvidenceView(
                signal_revision_ref="signal:rev:1",
                source_id="cn.culture.ftchinese.lifestyle.v1",
                upstream_publisher_ref="publisher:ftchinese",
                signal_kind="publisher_literary_essay_signal",
                headline="布克奖访谈",
                licensed_summary="关于文学与当下。",
                observed_at=NOW,
                expires_at=NOW + timedelta(hours=6),
            ),
        ),
        evidence_digest="c" * 64,
    )
    window = PerceptionWindow(
        window_id="win:1",
        attention_attempt_id="att:1",
        opportunity_id="opp:1",
        world_id=WORLD_ID,
        actor_ref=ACTOR_REF,
        pinned_world_cursor=shadow_ctx.pinned_world_cursor,
        attention_policy_revision="pol:1",
        deployment_mode_revision="shadow:1",
        generated_at=NOW,
        expires_at=NOW + timedelta(hours=2),
        candidates=(dossier,),
        candidate_set_hash="d" * 64,
        exposure_draw_ref="draw:1",
    )
    selection_result = LiveCharacterAttentionResult(
        selections=(
            LiveCharacterAttentionSelection(
                candidate_ref="perception-candidate:1",
                exact_signal_revision_refs=("signal:rev:1",),
                selected_channel_ref="channel:public:test",
                subjective_summary="刚刷到这篇文学访谈，刚好对上我最近想看书的胃口。",
                epistemic_notes="",
                attended_context_refs=("memory-understanding:taste-book",),
                privacy_class="shareable",
            ),
        )
    )
    failures = SQLiteLiveAttentionCoordinator._validate_result(
        result=selection_result,  # type: ignore[arg-type]
        window=window,
        context=shadow_ctx,
    )
    assert failures == ()
    ledger.close()


# ---------------------------------------------------------------------------
# 3. N14 Direction 7 Core: Counterpart -> World Causality (S13)
# ---------------------------------------------------------------------------


def test_extract_counterpart_world_leads_zero_keyword_and_privacy_safe() -> None:
    context = {
        "slices": {
            "relevant_facts": {
                "availability": "available",
                "items": [
                    {
                        "item_ref": "fact:c5-advice",
                        "value": {
                            "fact_id": "fact:c5-advice",
                            "subject_ref": "user:geoff",
                            "predicate_code": "shared_suggestion",
                            "source_excerpt": "他建议我周末先去旧书市转半小时，不耽误晚上社团聚餐。",
                            "privacy_class": "personal",
                            "status": "active",
                            "source_observation_id": "obs:101",
                            "occurred_at": (NOW - timedelta(hours=5)).isoformat(),
                        },
                    },
                    {
                        "item_ref": "fact:user-book-rec",
                        "value": {
                            "fact_id": "fact:user-book-rec",
                            "subject_ref": "user:geoff",
                            "predicate_code": "favorite_book",
                            "source_excerpt": "他提过很喜欢卡尔维诺《看不见的城市》，说地铁上翻两页很合适。",
                            "privacy_class": "shareable",
                            "status": "active",
                            "source_observation_id": "obs:99",
                            "occurred_at": (NOW - timedelta(days=1)).isoformat(),
                        },
                    },
                    {
                        "item_ref": "fact:withheld",
                        "value": {
                            "fact_id": "fact:withheld",
                            "subject_ref": "user:geoff",
                            "predicate_code": "secret",
                            "source_excerpt": "不应泄露的隐私",
                            "privacy_class": "withhold",
                            "status": "active",
                        },
                    },
                    {
                        "item_ref": "fact:npc",
                        "value": {
                            "fact_id": "fact:npc",
                            "subject_ref": "npc:suting",
                            "predicate_code": "habit",
                            "source_excerpt": "苏汀学姐借过胶片机。",
                            "privacy_class": "personal",
                            "status": "active",
                        },
                    },
                ],
            },
            "memory_understandings": {
                "availability": "available",
                "items": [
                    {
                        "item_ref": "mu:wishlist-cafe",
                        "value": {
                            "source_ref": "mu:wishlist-cafe",
                            "facet": "shared_wishlist",
                            "summary": "聊过武康路那家角落小咖啡馆，说有空各自去踩踩点。",
                            "selected_at": (NOW - timedelta(hours=3)).isoformat(),
                            "status": "active",
                        },
                    },
                    {
                        "item_ref": "mu:curiosity",
                        "value": {
                            "source_ref": "mu:curiosity",
                            "facet": "open_curiosity",
                            "summary": "好奇他平时听的独立乐队歌单到底什么风格。",
                            "selected_at": (NOW - timedelta(hours=8)).isoformat(),
                            "status": "active",
                        },
                    },
                    {
                        "item_ref": "mu:routine",
                        "value": {
                            "source_ref": "mu:routine",
                            "facet": "private_self",
                            "summary": "今天作业多。",
                            "selected_at": NOW.isoformat(),
                            "status": "active",
                        },
                    },
                ],
            },
        }
    }

    leads = extract_counterpart_world_leads(context=context, actor_ref=ACTOR_REF, limit=8)
    refs = {lead.get("source_ref") for lead in leads}
    assert refs == {"fact:c5-advice", "fact:user-book-rec", "mu:wishlist-cafe", "mu:curiosity"}
    assert "fact:withheld" not in refs
    assert "fact:npc" not in refs
    assert "mu:routine" not in refs

    wishlist = next(lead for lead in leads if lead.get("source_ref") == "mu:wishlist-cafe")
    assert wishlist["epistemic_status"] == "imagination_or_longing_not_committed_plan"

    note = format_day_open_counterpart_leads_note(context=context, actor_ref=ACTOR_REF, limit=4)
    assert COUNTERPART_WORLD_LEAD_NOTE in note
    assert "看不见的城市" in note
    assert "武康路那家角落小咖啡馆" in note
    assert "自主决定" in note


def test_world_outlook_request_encodes_and_decodes_counterpart_world_leads(tmp_path: Path) -> None:
    ledger = _boot_world_ledger(tmp_path)
    proj = ledger.project()
    # Minimal packet roundtrip verifying _encode_story_request + decode_outlook_request
    leads = extract_counterpart_world_leads(
        understandings=(
            SimpleNamespace(
                version_ref="memory-understanding:wish-book",
                facet="shared_wishlist",
                summary="他提过思南书局周末有诗歌朗读会，有空也许去看看。",
                selected_at=NOW,
                read_status="active",
            ),
        ),
        actor_ref=ACTOR_REF,
    )
    assert len(leads) == 1
    packet = {
        "contract": "world-outlook-request.1",
        "world_id": proj.world_id,
        "actor_ref": ACTOR_REF,
        "logical_time": NOW.isoformat(),
        "condition_sources": [],
        "counterpart_world_leads": {
            "authority": "low_pressure_objective_leads_only",
            "note": COUNTERPART_WORLD_LEAD_NOTE,
            "leads": list(leads),
        },
    }
    encoded = _encode_story_request(packet, byte_limit=100_000)
    decoded = decode_outlook_request(encoded)
    assert decoded["counterpart_world_leads"]["authority"] == "low_pressure_objective_leads_only"
    assert decoded["counterpart_world_leads"]["leads"][0]["source_ref"] == (
        "memory-understanding:wish-book"
    )
    # Also check direct encode_outlook_request roundtrip
    raw_encoded = encode_outlook_request(packet, byte_limit=100_000)
    assert decode_outlook_request(raw_encoded) == packet

    # Verify WorldOutlookRuntime._active_understandings gracefully degrades without content_store
    runtime = WorldOutlookRuntime(
        ledger=ledger,
        store=SimpleNamespace(),
        author=SimpleNamespace(),
        actor_ref=ACTOR_REF,
        content_store=None,
    )
    assert runtime._active_understandings(proj) == ()
    ledger.close()


# ---------------------------------------------------------------------------
# 4. N14 Direction 7 Core: Live Chat-Time life_intent Closure
# ---------------------------------------------------------------------------


def test_life_intent_draft_clerical_flexibility_and_strict_bounds() -> None:
    # 1. Omitted execution_scope defaults cleanly to "self_directed"
    slim_omitted_scope = {
        "my_state": "聊着聊着突然有点渴",
        "my_stance": "顺手去接杯热水再回来",
        "messages": ["等我一分钟，我去接杯热水"],
        "world_claims": [],
        "life_intent": {
            "intention": "  起身去饮水机接一杯热水  ",
            "start_after_seconds": 0,
            "duration_seconds": 120,
            "importance_bp": 4200,
            "location_ref": "   ",
        },
    }
    expanded = expand_atomic_slim_payload(
        {
            "result_kind": "decision",
            "payload_json": json.dumps(slim_omitted_scope, ensure_ascii=False),
        },
        recall_allowed=False,
    )
    draft = LifeIntentDraft.model_validate_json(
        json.dumps(expanded["appraisal_draft"]["life_intent"])
    )
    assert draft.execution_scope == "self_directed"
    assert draft.intention == "起身去饮水机接一杯热水"
    assert draft.location_ref is None

    # 2. Valid seed location_ref accepted
    valid_loc = next(iter(sorted(known_seed_location_refs())))
    draft_with_loc = LifeIntentDraft.model_validate_json(
        json.dumps(
            {
                "intention": "下楼去买杯热奶茶",
                "start_after_seconds": 60,
                "duration_seconds": 900,
                "importance_bp": 5500,
                "location_ref": valid_loc,
            }
        )
    )
    assert draft_with_loc.location_ref == valid_loc

    # 3. Unknown/free-form location_ref normalizes cleanly to None (Wave 2C) since
    # chat_life_intent_runtime always persists PlanStateProjection.location_ref=None
    draft_unknown_loc = LifeIntentDraft.model_validate_json(
        json.dumps(
            {
                "intention": "下楼去买杯热奶茶",
                "start_after_seconds": 60,
                "duration_seconds": 900,
                "importance_bp": 5500,
                "location_ref": "unknown_milk_tea_shop",
            }
        )
    )
    assert draft_unknown_loc.location_ref is None

    # 4. Blank intention and sub-60s duration remain strictly rejected
    with pytest.raises(ValueError):
        LifeIntentDraft.model_validate_json(
            json.dumps(
                {
                    "intention": "   ",
                    "start_after_seconds": 0,
                    "duration_seconds": 120,
                    "importance_bp": 4000,
                }
            )
        )
    with pytest.raises(ValueError):
        LifeIntentDraft.model_validate_json(
            json.dumps(
                {
                    "intention": "倒杯水",
                    "start_after_seconds": 0,
                    "duration_seconds": 30,
                    "importance_bp": 4000,
                }
            )
        )


def test_chat_life_intent_end_to_end_commit_read_and_open_without_location_deadlock(
    tmp_path: Path,
) -> None:
    ledger = _boot_world_ledger(tmp_path)
    proj = ledger.project()

    # 1. Commit an inbound counterpart ObservationRecorded event
    obs_id = "observation:qq:chat-life-intent-e2e:1"
    obs_event_id = "event:trigger:observation:chat-life-intent:1"
    obs_text = "你现在渴不渴？我刚点了一杯热奶茶"
    obs = Observation(
        schema_version="world-v2.1",
        observation_id=obs_id,
        world_id=WORLD_ID,
        logical_time=NOW,
        created_at=NOW,
        trace_id="trace:obs:1",
        causation_id=obs_event_id,
        correlation_id="corr:chat:1",
        source="world-v2:ingress",
        source_event_id="qq:msg:chat-life-intent:1",
        actor="user:geoff",
        channel="platform:qq",
        payload_ref="payload:obs:chat-life-intent:1",
        payload_hash=audit_sha256(obs_text),
        text=obs_text,
        received_at=NOW,
    )
    obs_payload = obs.model_dump(mode="json")
    obs_event = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=obs_event_id,
        world_id=WORLD_ID,
        event_type="ObservationRecorded",
        logical_time=NOW,
        created_at=NOW,
        actor="user:geoff",
        source="world-v2:ingress",
        trace_id="trace:obs:1",
        causation_id=obs_event_id,
        correlation_id="corr:chat:1",
        idempotency_key=domain_idempotency_key(
            event_type="ObservationRecorded", world_id=WORLD_ID, payload=obs_payload
        )
        or "idem:obs:1",
        payload=obs_payload,
    )
    ledger.commit_at_cursor(
        (obs_event,),
        expected_cursor=ProjectionCursor(
            world_revision=proj.world_revision,
            deliberation_revision=proj.deliberation_revision,
            ledger_sequence=proj.ledger_sequence,
        ),
        commit_id="commit:obs:1",
    )
    proj = ledger.project()
    obs_proj = proj.message_observations[0]

    # 2. Author an inbound_turn DecisionProposal with a live chat life_intent INCLUDING location_ref
    #    (Previously, any location_ref permanently deadlocked ActivityOpeningCatalog!)
    intent_value = {
        "execution_scope": "self_directed",
        "intention": "聊着聊着嘴馋了，下楼去买一杯桂花乌龙热奶茶",
        "start_after_seconds": 0,
        "duration_seconds": 900,
        "importance_bp": 5800,
        "location_ref": "location:ecnu-canteen",
        "actor_ref": ACTOR_REF,
        "source_observation_ref": obs_id,
    }
    change = TypedChange(
        change_id="change:chat-life-intent:e2e-1",
        target_id="intent:chat-life-intent:e2e-1",
        kind="life_intent",
        transition="plan",
        expected_entity_revision=0,
        evidence_refs=(obs_id,),
        payload=CanonicalTypedPayload.from_value(
            payload_schema="life_intent.v1",
            value=intent_value,
        ),
    )
    proposal = DecisionProposal(
        proposal_id="proposal:inbound:chat-life-intent:e2e-1",
        schema_registry_version="world-v2-proposals.3",
        trigger_ref=obs_event_id,
        evaluated_world_revision=obs_proj.world_revision,
        evidence_refs=(
            ProposalEvidenceRef(
                ref_id=obs_id,
                evidence_kind="observed_message",
                source_world_revision=obs_proj.world_revision,
                immutable_hash="sha256:" + obs_proj.event_payload_hash,
            ),
        ),
        proposed_changes=(change,),
        action_intents=(),
        confidence=7200,
        brief_rationale="聊起奶茶有点馋，决定下楼买一杯",
        behavior_tendency="self_directed_intent",
        stance="natural",
        display_strategy="direct",
        timing_choice="silent",
    )

    model_call_id = "model-call:inbound:e2e-1"
    attempt_id = "attempt:inbound:e2e-1"
    capsule_id = audit_sha256("capsule:inbound:e2e-1")
    proposal_json = audit_canonical_json(proposal.model_dump(mode="json"))
    req_hash = audit_sha256("req:e2e-1")
    resp_hash = audit_sha256(proposal_json)
    model_result_ref = "model-result:" + audit_sha256(
        audit_canonical_json({"model_call_id": model_call_id, "response_hash": resp_hash})
    )
    snap_hash = "e" * 64
    lineage = RecordedCharacterInteriorTurnLineage(
        inner_turn_id="inner-turn:inbound:e2e-1",
        purpose="inbound_turn",
        opportunity_ref=obs_id,
        snapshot_id=f"inner-life-snapshot:sha256:{snap_hash}",
        snapshot_hash=snap_hash,
        capability_ref="capability:inbound:e2e-1",
        author_model_id="deepseek-chat",
        author_model_version="deepseek-chat:slim4",
        author_model_call_id=model_call_id,
        author_attempt_ordinal=0,
        author_request_hash="sha256:" + req_hash,
        author_response_hash="sha256:" + resp_hash,
        private_self_lineage_hash="sha256:" + audit_sha256("private-self:e2e-1"),
        decision_hash=proposal.proposal_hash,
    )
    recorded_audit = RecordedModelResultAudit(
        model_call_id=model_call_id,
        model_result_ref=model_result_ref,
        attempt_id=attempt_id,
        route=RecordedModelRoute(
            tier="flash",
            reason_code="inbound_turn",
            router_version="character-interior.1",
        ),
        model_id="deepseek-chat",
        model_version="deepseek-chat:slim4",
        request_hash=req_hash,
        response_hash=resp_hash,
        decision_context=RecordedModelDecisionContext(
            decision_subject_hash=proposal.proposal_hash.removeprefix("sha256:"),
            world_revision=obs_proj.world_revision,
            deliberation_revision=proj.deliberation_revision,
            ledger_sequence=proj.ledger_sequence,
        ),
        character_interior_lineage=lineage,
        status="proposal_validated",
    )
    audit_json = model_audit_json(recorded_audit)
    delib_id = "deliberation:" + audit_sha256(
        audit_canonical_json(
            {
                "capsule_id": capsule_id,
                "proposal_hash": proposal.proposal_hash,
                "attempt_audits": [json.loads(audit_json)],
            }
        )
    )
    model_payload = ModelResultRecordedPayload(
        audit_contract="model-result-audit.7",
        model_result_ref=model_result_ref,
        deliberation_result_id=delib_id,
        proposal_hash=proposal.proposal_hash,
        model_call_id=model_call_id,
        attempt_id=attempt_id,
        capsule_id=capsule_id,
        trigger_ref=obs_event_id,
        evaluated_world_revision=obs_proj.world_revision,
        attempt_index=0,
        attempt_count=1,
        audit_json=audit_json,
        audit_hash=audit_sha256(audit_json),
    )
    proposal_payload = ProposalRecordedV2Payload(
        proposal_id=proposal.proposal_id,
        proposal_kind="decision",
        proposal_hash=proposal.proposal_hash,
        model_result_ref=model_result_ref,
        deliberation_result_id=delib_id,
        model_call_id=model_call_id,
        attempt_id=attempt_id,
        capsule_id=capsule_id,
        trigger_ref=obs_event_id,
        evaluated_world_revision=obs_proj.world_revision,
        proposal_json=proposal_json,
    )
    model_payload_dict = model_payload.model_dump(mode="json")
    proposal_payload_dict = proposal_payload.model_dump(mode="json")
    model_ev = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:model-result:e2e-1",
        world_id=WORLD_ID,
        event_type="ModelResultRecorded",
        logical_time=NOW,
        created_at=NOW,
        actor=ACTOR_REF,
        source="world-v2:deliberation",
        trace_id="trace:obs:1",
        causation_id=obs_event_id,
        correlation_id="corr:chat:1",
        idempotency_key=domain_idempotency_key(
            event_type="ModelResultRecorded", world_id=WORLD_ID, payload=model_payload_dict
        )
        or "idem:mr:e2e-1",
        payload=model_payload_dict,
    )
    prop_ev = WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id="event:proposal:e2e-1",
        world_id=WORLD_ID,
        event_type="ProposalRecorded",
        logical_time=NOW,
        created_at=NOW,
        actor=ACTOR_REF,
        source="world-v2:deliberation",
        trace_id="trace:obs:1",
        causation_id=obs_event_id,
        correlation_id="corr:chat:1",
        idempotency_key=domain_idempotency_key(
            event_type="ProposalRecorded", world_id=WORLD_ID, payload=proposal_payload_dict
        )
        or "idem:prop:e2e-1",
        payload=proposal_payload_dict,
    )
    audit_commit = ledger.commit_at_cursor(
        (model_ev, prop_ev),
        expected_cursor=ProjectionCursor(
            world_revision=proj.world_revision,
            deliberation_revision=proj.deliberation_revision,
            ledger_sequence=proj.ledger_sequence,
        ),
        commit_id="commit:audit:e2e-1",
    )
    audit_cursor = ProjectionCursor(
        world_revision=audit_commit.world_revision,
        deliberation_revision=audit_commit.deliberation_revision,
        ledger_sequence=audit_commit.ledger_sequence,
    )

    # 3. Accept chat_life_intent into the World V2 Ledger
    runtime = ChatLifeIntentRuntime(ledger=ledger, owner_actor_ref=ACTOR_REF)
    plan_commit = runtime.accept(
        world_id=WORLD_ID,
        audit_cursor=audit_cursor,
        proposal_id=proposal.proposal_id,
    )
    # Idempotent re-accept returns identical commit
    assert (
        runtime.accept(
            world_id=WORLD_ID,
            audit_cursor=audit_cursor,
            proposal_id=proposal.proposal_id,
        )
        == plan_commit
    )

    after_plan = ledger.project()
    chat_plans = [p for p in after_plan.plans if p.plan_id.startswith(CHAT_PLAN_PREFIX)]
    assert len(chat_plans) == 1
    plan = chat_plans[0]
    assert plan.status == "planned"
    # PlanStateProjection keeps location_ref=None so ActivityOpeningCatalog never deadlocks
    assert plan.location_ref is None

    # Audited character intention AND authored location_ref are preserved in read_for_plan
    material = runtime.read_for_plan(plan_id=plan.plan_id)
    assert material is not None
    assert material.character_intention == "聊着聊着嘴馋了，下楼去买一杯桂花乌龙热奶茶"
    assert material.location_ref == "location:ecnu-canteen"

    # Planned reader exposes the exact accepted intention at pinned cursor
    planned_reader = ChatLifeIntentPlannedReader(ledger=ledger)
    planned_item = planned_reader.read_planned_plan(
        plan_id=plan.plan_id,
        expected_cursor=ProjectionCursor(
            world_revision=after_plan.world_revision,
            deliberation_revision=after_plan.deliberation_revision,
            ledger_sequence=after_plan.ledger_sequence,
        ),
        actor_ref=ACTOR_REF,
        viewer_privacy_ceiling="private",
    )
    assert planned_item is not None
    assert planned_item.accepted_intention.text == "聊着聊着嘴馋了，下楼去买一杯桂花乌龙热奶茶"

    # 4. Advance clock by 5s -> pending_opportunities AND ActivityOpeningCatalog open "start"!
    clock_ev = _advance_clock(ledger, NOW + timedelta(seconds=5), seq=1)
    proj_after_clock = ledger.project()
    opps = pending_opportunities(ledger, owner_actor_ref=ACTOR_REF, projection=proj_after_clock)
    assert len(opps) == 1
    assert opps[0].plan_id == plan.plan_id
    assert opps[0].due_at <= proj_after_clock.logical_time

    catalog = ActivityOpeningCatalog(owner_actor_ref=ACTOR_REF).openings_for(
        projection=proj_after_clock,
        wake_event_ref=clock_ev.event_id,
    )
    assert catalog.status == "openings_available"
    assert catalog.blocked_plan_count == 0
    assert any(opening.operation == "start" for opening in catalog.openings)

    # 5. Source binding remains strict: wrong actor_ref is still rejected
    wrong_owner = ChatLifeIntentRuntime(ledger=ledger, owner_actor_ref="agent:other")
    with pytest.raises(ChatLifeIntentError, match="actor_mismatch"):
        wrong_owner.accept(
            world_id=WORLD_ID,
            audit_cursor=audit_cursor,
            proposal_id=proposal.proposal_id,
        )
    ledger.close()
