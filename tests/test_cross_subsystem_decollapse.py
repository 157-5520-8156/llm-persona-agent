"""Regression tests for the 5 cross-subsystem de-collapse fixes:

1. media_selection accepts optional M6 performance_language without rejecting
   legitimate select decisions, and degrades gracefully if optional framing
   has non-canonical keys.
2. RelationshipAdjustmentCompiler caps cumulative negative drift across a
   single uninterrupted unanswered-silence window while preserving full
   emotional authority on direct conversational reactions and resets once a
   new inbound user message arrives.
3. External world perception supports multi-partition Bilibili ranking/v2
   sources with cross-feed bvid deduplication, plus natural-Chinese paraphrase
   detection for already_shared_in_chat.
4. Proactive contact exposes compact qq_expressive_palette (stickers/voice/poke)
   and inbound prompt surfaces multimodal options cleanly within N17 budget.
5. LifeEcologyRuntime gives npc_ecology its bounded discretionary turn when
   WorldOutlook has no ready prepaid offer; private_impressions render real
   first_seen/last_supported dates and age_days; world_stimulus surfaces
   aspiration_transition.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
import pytest

from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    _project_slim4_materials_to_chinese,
)
from companion_daemon.world_v2.character_interior.snapshot_compiler import (
    _perception_paraphrased_in_companion_texts,
)
from companion_daemon.world_v2.character_interior.structured_role import (
    _build_proactive_qq_expressive_palette,
    _validate_media_selection_payload,
)
from companion_daemon.world_v2.external_perception_events import (
    ExternalPerceptionChannelProof,
    compile_external_perception_life_influences,
)
from companion_daemon.world_v2.external_world_perception.bilibili import (
    BilibiliPopularAdapter,
)
from companion_daemon.world_v2.external_world_perception.registry import (
    load_external_perception_source_registry,
)
from companion_daemon.world_v2.life_ecology_runtime import (
    LifeEcologyAvailability,
    LifeEcologyRunClaim,
    LifeEcologyRunKey,
    LifeEcologyRuntime,
)
from companion_daemon.world_v2.private_impression_producer import (
    _impression_age_days,
)
from companion_daemon.world_v2.relationship_adjustment_compiler import (
    RelationshipAdjustmentCompiler,
)
from companion_daemon.world_v2.schemas import (
    MessageObservationRef,
    RelationshipAdjustmentProjection,
    RelationshipHysteresisProjection,
    RelationshipVariableDeltas,
    RelationshipVariablesProjection,
)
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger


def test_media_selection_validator_accepts_select_with_performance_language() -> None:
    offered = frozenset({"media-candidate:abc123"})
    # Plain select still works
    _validate_media_selection_payload(
        {"decision": "select", "selected_token": "media-candidate:abc123"},
        offered,
    )
    # Select with M6 performance_language object MUST pass (was wrongly rejected for 20 days!)
    _validate_media_selection_payload(
        {
            "decision": "select",
            "selected_token": "media-candidate:abc123",
            "performance_language": {
                "performance_authorship": "responsive_candid",
                "social_display_strategy": "perfunctory_checkin",
                "capture_imperfection": "clean",
            },
        },
        offered,
    )
    # Select with explicit null performance_language also passes
    _validate_media_selection_payload(
        {
            "decision": "select",
            "selected_token": "media-candidate:abc123",
            "performance_language": None,
        },
        offered,
    )
    # Non-mapping performance_language or unknown extra top-level keys still fail closed
    with pytest.raises(ValueError):
        _validate_media_selection_payload(
            {
                "decision": "select",
                "selected_token": "media-candidate:abc123",
                "performance_language": "invalid-string",
            },
            offered,
        )
    with pytest.raises(ValueError):
        _validate_media_selection_payload(
            {
                "decision": "select",
                "selected_token": "media-candidate:abc123",
                "unexpected_key": True,
            },
            offered,
        )


def test_relationship_adjustment_compiler_caps_repeated_unanswered_silence_deductions() -> None:
    t_inbound = datetime(2026, 11, 17, 10, 0, tzinfo=UTC)
    t_direct = t_inbound + timedelta(minutes=5)
    t_silence_1 = t_inbound + timedelta(hours=24)
    t_silence_2 = t_inbound + timedelta(hours=26)

    fake_event = SimpleNamespace(logical_time=t_inbound)
    fake_commit = SimpleNamespace(world_revision=10)
    fake_ledger = SimpleNamespace(
        world_id="world:test",
        lookup_event_commit=lambda event_id: (fake_event, fake_commit)
        if event_id == "event:msg:1"
        else None,
    )
    compiler = RelationshipAdjustmentCompiler(ledger=fake_ledger)  # type: ignore[arg-type]

    obs = (
        MessageObservationRef(
            observation_id="obs:1",
            source="qq",
            source_event_id="event:msg:1",
            content_payload_hash="a" * 64,
            event_payload_hash="b" * 64,
            world_revision=10,
        ),
    )

    def _make_adj(at: datetime, deltas: RelationshipVariableDeltas) -> RelationshipAdjustmentProjection:
        return RelationshipAdjustmentProjection(
            adjustment_id=f"adj:{at.isoformat()}",
            subject_ref="user:geoff",
            relationship_revision=1,
            operation="adjust",
            signal_refs=("sig:prev",),
            proposed_deltas=deltas,
            accepted_deltas=deltas,
            variables_before=RelationshipVariablesProjection(),
            variables_after=RelationshipVariablesProjection(),
            stage_before="friend",
            stage_after="friend",
            hysteresis_before=RelationshipHysteresisProjection(),
            hysteresis_after=RelationshipHysteresisProjection(),
            confidence_bp=7000,
            persistence="durable",
            rationale_code="silence",
            policy_version="relationship-policy.1",
            policy_digest="0" * 64,
            adjusted_at=at,
        )

    # 1) Direct reaction within 30 minutes of user message: FULL uncapped negative delta!
    proj_direct = SimpleNamespace(
        world_revision=12,
        message_observations=obs,
        relationship_adjustments=(),
    )
    direct_res = compiler._apply_unanswered_silence_cap(
        subject_ref="user:geoff",
        deltas=RelationshipVariableDeltas(trust_bp=-300, reliability_bp=-250),
        projection=proj_direct,
        logical_time=t_direct,
    )
    assert direct_res.trust_bp == -300
    assert direct_res.reliability_bp == -250

    # 2) First background silence adjustment (>30min after last inbound): capped at -120 per axis
    proj_s1 = SimpleNamespace(
        world_revision=15,
        message_observations=obs,
        relationship_adjustments=(),
    )
    s1_res = compiler._apply_unanswered_silence_cap(
        subject_ref="user:geoff",
        deltas=RelationshipVariableDeltas(trust_bp=-150, reliability_bp=-200, mutuality_bp=-80),
        projection=proj_s1,
        logical_time=t_silence_1,
    )
    assert s1_res.trust_bp == -120
    assert s1_res.reliability_bp == -120
    assert s1_res.mutuality_bp == -80

    # 3) Second overlapping background silence adjustment with ZERO new user message:
    # trust & reliability already spent their 120 budget -> 0; mutuality has 40 remaining; positive untouched!
    proj_s2 = SimpleNamespace(
        world_revision=16,
        message_observations=obs,
        relationship_adjustments=(_make_adj(t_silence_1, s1_res),),
    )
    s2_res = compiler._apply_unanswered_silence_cap(
        subject_ref="user:geoff",
        deltas=RelationshipVariableDeltas(
            trust_bp=-100,
            reliability_bp=-100,
            mutuality_bp=-90,
            respect_bp=30,
        ),
        projection=proj_s2,
        logical_time=t_silence_2,
    )
    assert s2_res.trust_bp == 0
    assert s2_res.reliability_bp == 0
    assert s2_res.mutuality_bp == -40
    assert s2_res.respect_bp == 30

    # 4) Synthetic ledger with empty message_observations: no cap applied (preserves compiler unit tests)
    proj_empty = SimpleNamespace(
        world_revision=16,
        message_observations=(),
        relationship_adjustments=(_make_adj(t_silence_1, s1_res),),
    )
    empty_res = compiler._apply_unanswered_silence_cap(
        subject_ref="user:geoff",
        deltas=RelationshipVariableDeltas(trust_bp=-250),
        projection=proj_empty,
        logical_time=t_silence_2,
    )
    assert empty_res.trust_bp == -250


def test_bilibili_multi_partition_registry_and_cross_feed_dedup() -> None:
    cfg_path = Path("configs/external-perception-sources.bilibili.json")
    registry = load_external_perception_source_registry(cfg_path)
    enabled = {item.source_id: item for item in registry.sources if item.enabled}
    assert len(enabled) >= 7
    assert "cn.social.bilibili.popular.v1" in enabled
    assert "cn.social.bilibili.life.v1" in enabled
    assert "cn.social.bilibili.food.v1" in enabled
    assert "cn.social.bilibili.cinephile.v1" in enabled
    assert "cn.social.bilibili.music.v1" in enabled
    assert "cn.social.bilibili.fashion.v1" in enabled
    assert "cn.social.bilibili.knowledge.v1" in enabled

    # Adapter accepts ranking/v2 URL cleanly
    import httpx
    client = httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200, json={"code": 0, "data": {"list": []}})))
    adapter = BilibiliPopularAdapter(
        http_client=client,
        source_id="cn.social.bilibili.life.v1",
        feed_url="https://api.bilibili.com/x/web-interface/ranking/v2?rid=160&type=all",
    )
    assert adapter.source_id == "cn.social.bilibili.life.v1"

    # Cross-feed same bvid dedupes to single life influence, preferring deep inspection
    ch = ExternalPerceptionChannelProof(
        channel_ref="channel:bilibili",
        channel_kind="social_feed",
        proof_refs=("ev:proof:1",),
        proof_hash="1" * 64,
        access_summary="public bilibili feed",
    )
    snap1 = SimpleNamespace(
        snapshot_ref="snap:1",
        signal_revision_ref="rev:1",
        source_id="cn.social.bilibili.popular.v1",
        upstream_item_id="bvid:BV1abc123456",
        headline="【日常】周末去公园晒太阳（UP主：小猫）",
        licensed_summary="B站热门视频《周末去公园晒太阳》",
        canonical_url="https://www.bilibili.com/video/BV1abc123456",
        may_quote=True,
        correction_lineage_refs=(),
        accepted_event_ref="ev:snap:1",
    )
    snap2 = SimpleNamespace(
        snapshot_ref="snap:2",
        signal_revision_ref="rev:2",
        source_id="cn.social.bilibili.life.v1",
        upstream_item_id="bvid:BV1abc123456",
        headline="【日常】周末去公园晒太阳（UP主：小猫）",
        licensed_summary="B站热门视频《周末去公园晒太阳》；高赞神评：这太阳真暖和",
        canonical_url="https://www.bilibili.com/video/BV1abc123456",
        may_quote=True,
        correction_lineage_refs=(),
        accepted_event_ref="ev:snap:2",
    )
    p1 = SimpleNamespace(
        perception_id="perc:1",
        snapshot_ref="snap:1",
        snapshot_event_ref="ev:snap:1",
        accepted_event_ref="ev:perc:1",
        accepted_event_payload_hash="2" * 64,
        accepted_world_revision=1,
        epistemic_notes="",
        channel=ch,
        subjective_summary="挺治愈的",
        attended_context_refs=(),
    )
    p2 = SimpleNamespace(
        perception_id="perc:2",
        snapshot_ref="snap:2",
        snapshot_event_ref="ev:snap:2",
        accepted_event_ref="ev:perc:2",
        accepted_event_payload_hash="3" * 64,
        accepted_world_revision=2,
        epistemic_notes="",
        channel=ch,
        subjective_summary="挺治愈的",
        attended_context_refs=(),
    )
    influences = compile_external_perception_life_influences(
        SimpleNamespace(
            external_signal_snapshots=(snap1, snap2),
            external_perceptions=(p1, p2),
        )
    )
    assert len(influences) == 1
    assert "高赞神评" in influences[0].licensed_summary


def test_perception_paraphrase_detector_catches_natural_chinese_reshare() -> None:
    assert _perception_paraphrased_in_companion_texts(
        headline="【AI整活】灭霸穿校服跑早操，鞋被人踩掉了当场暴怒（UP主：某个阿婆主）",
        subjective_summary="灭霸穿校服跑早操配草莓塔糊浣熊脸上也太荒唐了",
        companion_texts=[
            "刚刷到个巨离谱的视频，灭霸穿校服跑早操，鞋被人踩掉了当场暴怒😂",
        ],
    )
    assert not _perception_paraphrased_in_companion_texts(
        headline="【美食制作】秋冬季节家常板栗烧鸡做法（UP主：厨房老王）",
        subjective_summary="看着挺下饭的，周末可以试试",
        companion_texts=[
            "刚刷到个巨离谱的视频，灭霸穿校服跑早操，鞋被人踩掉了当场暴怒😂",
            "早，今天上午那节写作课要互评",
        ],
    )


def test_proactive_qq_expressive_palette_and_private_impression_dates() -> None:
    palette = _build_proactive_qq_expressive_palette(
        {
            "modalities": ["text", "sticker"],
            "sticker_options": [
                {"option_id": "meme:cat_smug", "label": "得意猫"},
                {"option_id": "qq-face:179", "label": "doge"},
            ],
        },
        rotation_seed="2026-11-22:seed",
    )
    assert palette is not None
    assert "meme:cat_smug" in palette
    assert "[CQ:voice]" in palette
    assert "[CQ:poke]" in palette

    # private_impressions fallback to last_supported / first_seen
    mats = {
        "private_impressions": [
            {
                "reflection_summary": "寄去成都的书已经签收了。",
                "first_seen": "2026-11-02T19:47:36Z",
                "last_supported": "2026-11-02T19:47:36Z",
            }
        ]
    }
    _project_slim4_materials_to_chinese(
        mats,
        ref_to_alias={},
        logical_time="2026-11-22T12:00:00+08:00",
    )
    assert mats["private_impressions"] == ["[11-02 19:47] 寄去成都的书已经签收了。"]

    # _impression_age_days computes deterministic age in days
    age = _impression_age_days(
        capsule_logical_time="2026-11-22T12:00:00+08:00",
        value_json=json.dumps({"first_seen": "2026-10-25T16:06:16Z"}),
    )
    assert age == 27


@pytest.mark.asyncio
async def test_life_ecology_discretionary_tick_does_not_starve_npc_stimulus_with_outlook(
    tmp_path: Path,
) -> None:
    from companion_daemon.world_v2.schemas import WorldEvent

    ledger = SQLiteWorldLedger(path=tmp_path / "npc_fair.sqlite", world_id="world:npc-fair")
    try:
        now = datetime(2026, 11, 22, 10, 0, tzinfo=UTC)
        wake_id = "event:clock:npc-fair-1"
        ledger.commit(
            [
                WorldEvent.from_payload(
                    schema_version="world-v2.1",
                    event_id=wake_id,
                    world_id="world:npc-fair",
                    event_type="ClockAdvanced",
                    logical_time=now,
                    created_at=now,
                    actor="system:clock",
                    source="scheduler",
                    trace_id="t1",
                    correlation_id="c1",
                    causation_id="sched:1",
                    idempotency_key="clock:npc-fair-1",
                    payload={
                        "logical_time_from": (now - timedelta(minutes=10)).isoformat(),
                        "logical_time_to": now.isoformat(),
                        "tick_id": "npc-fair-1",
                    },
                )
            ],
            expected_world_revision=0,
            expected_deliberation_revision=0,
            commit_id="commit:clock:1",
        )

        class _TriggerStore:
            async def claim_or_join(
                self, *, key: LifeEcologyRunKey, trace_id: str, correlation_id: str
            ) -> LifeEcologyRunClaim:
                return LifeEcologyRunClaim(
                    state="owned",
                    trigger_id=f"trigger:{key.wake_event_ref}",
                )

            async def complete(
                self, *, key: LifeEcologyRunKey, trigger_id: str, outcome: str, **kw
            ) -> None:
                return None

            async def fail_safe(self, *, key: LifeEcologyRunKey, trigger_id: str) -> None:
                return None

        class _IdleOutlook:
            def reconcile_accepted_offers(self, *, wake_event_ref: str) -> int:
                return 0

            def advance_prepaid_npcs(self, *, wake_event_ref: str) -> None:
                return None

            def ready(self) -> list[dict[str, object]]:
                return []

            def record_failure(self, exc: BaseException) -> None:
                return None

        class _DueLifeDev:
            def __init__(self) -> None:
                self.calls = 0

            def discretionary_consequence_cooldown_active(self, projection: object) -> bool:
                return False

            async def advance_once(self, **kw):
                self.calls += 1
                return SimpleNamespace(status="occurrence_committed")

        class _NpcStimulus:
            def __init__(self) -> None:
                self.calls: list[str] = []

            def has_due_work(self, **kw) -> bool:
                return False

            def has_stimulus(self, **kw) -> bool:
                return True

            async def advance_once(self, **kw):
                self.calls.append(kw["wake_event_ref"])
                return SimpleNamespace(status="state_advanced")

        class _Media:
            def drain_once(self, **kw):
                return SimpleNamespace(status="no_op")

        life_dev = _DueLifeDev()
        npc = _NpcStimulus()
        runtime = LifeEcologyRuntime(
            ledger=ledger,
            trigger_store=_TriggerStore(),
            media_followup=_Media(),
            life_development_followup=life_dev,
            npc_initiative_followup=npc,
            availability=LifeEcologyAvailability(state="installed_and_active"),
            world_outlook=_IdleOutlook(),
        )
        res = await runtime.advance_once(
            wake_event_ref=wake_id,
            trace_id="t1",
            correlation_id="c1",
        )
        assert res.npc_initiative_followup_status == "state_advanced"
        assert npc.calls == [wake_id]
        # NPC ran first without being starved by discretionary life_dev; when NPC
        # does not commit an occurrence, discretionary life_dev can still proceed cleanly.
        assert res.life_development_followup_status == "occurrence_committed"
        assert life_dev.calls == 1
    finally:
        ledger.close()
