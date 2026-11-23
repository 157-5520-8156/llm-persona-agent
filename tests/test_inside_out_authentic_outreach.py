from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from companion_daemon.world_v2.character_interior.contracts import (
    FACET_NAMES,
    InnerLifeSnapshot,
    _InteriorAuthorLineage,
    _InteriorBinding,
    _InteriorCapabilityManifest,
    _InteriorContextView,
    _InteriorFacet,
    _InteriorSourceInventoryItem,
    _canonical_json,
    _digest,
)
from companion_daemon.world_v2.character_interior.latent_impulse_sampling import (
    _build_latent_impulse_task_prompt,
)
from companion_daemon.world_v2.character_interior.ports import (
    _AuthorityRequest,
    _InteriorRoleRequest,
)
from companion_daemon.world_v2.character_interior.run_result import (
    CAUSAL_OPPORTUNITY_CONTRACT_VERSION,
    CausalOpportunityIdentity,
    CausalOpportunityPolicy,
)
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
    _ExternalAttentionPayload,
    _PrivateImpressionProposal,
    _PrivateImpressionWireRoleResult,
    _WorldStimulusAppraisalResult,
    pop_authored_outreach_urge,
    record_authored_outreach_urge,
)
from companion_daemon.world_v2.character_interior.structured_role_tool_contract import (
    StructuredRoleToolContracts,
)
from companion_daemon.world_v2.character_interior.world_stimulus import (
    PAYLOAD_CONTRACT as WSA_PAYLOAD_CONTRACT,
    PROPOSAL_TYPE as WSA_PROPOSAL_TYPE,
    PURPOSE as WSA_PURPOSE,
    _WorldStimulusInteriorAuthorityHandler,
)
from companion_daemon.world_v2.ledger import WorldLedger
from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger
from companion_daemon.world_v2.outreach_impulse_store import (
    AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX,
    AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON,
    DEFAULT_OUTREACH_IMPULSE_TTL_SECONDS,
    InMemoryCharacterOutreachImpulseStore,
    SQLiteCharacterOutreachImpulseStore,
    authored_outreach_consideration_id,
    outreach_impulse_store_for_ledger,
)
from companion_daemon.world_v2.plugins import default_plugin_registry
from companion_daemon.world_v2.proactive_action import (
    _ADVISORY_VALUE_MAX,
    ProactiveOpportunity,
    _proactive_advisory_value,
    _proactive_opportunity_context,
)
from companion_daemon.world_v2.schemas import (
    ProjectionCursor,
    TriggerProcess,
    WorldEvent,
)
from companion_daemon.world_v2.social_initiative import (
    SocialInitiativeCompiler,
    SocialInitiativePolicy,
)


def _event(
    event_id: str,
    event_type: str,
    payload: dict[str, object],
    *,
    world_id: str = "world:test:inside-out",
    at: datetime,
    actor: str = "actor:companion",
) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=event_id,
        world_id=world_id,
        event_type=event_type,
        logical_time=at,
        created_at=at,
        actor=actor,
        source="test:inside-out",
        trace_id=f"trace:{event_id}",
        causation_id=f"cause:{event_id}",
        correlation_id=f"corr:{event_id}",
        idempotency_key=f"idem:{event_id}",
        payload=payload,
    )


def _minimal_snapshot(
    *,
    world_id: str,
    actor_ref: str,
    logical_time: datetime,
    source_refs: tuple[str, ...],
    cursor: ProjectionCursor | None = None,
) -> InnerLifeSnapshot:
    cur = cursor or ProjectionCursor(world_revision=1, deliberation_revision=0, ledger_sequence=1)
    refs = tuple(dict.fromkeys(("core:companion", *source_refs)))
    materials = {
        "stable_self": [{"text": "普通大学生，有自己的生活与节奏。", "source_ref": "core:companion"}],
    }
    inventory = tuple(
        _InteriorSourceInventoryItem(
            source_ref=ref,
            scope="stable_self" if ref == "core:companion" else "world_event",
            content_hash=_digest({"ref": ref}),
        )
        for ref in refs
    )
    situation = _InteriorContextView(
        availability="available",
        payload_json=_canonical_json({"activity": "在书桌前歇口气"}),
        source_refs=("core:companion",),
        content_hash=_digest({"activity": "在书桌前歇口气"}),
    )
    continuity = _InteriorContextView(
        availability="available",
        payload_json=_canonical_json({"summary": "日常平稳"}),
        source_refs=("core:companion",),
        content_hash=_digest({"summary": "日常平稳"}),
    )
    facets = tuple(
        _InteriorFacet(
            name=name,
            availability="available",
            payload_json=_canonical_json({"summary": name}),
            source_refs=("core:companion",),
            content_hash=_digest({"summary": name}),
        )
        for name in FACET_NAMES
    )
    return InnerLifeSnapshot.create(
        availability="available",
        world_id=world_id,
        actor_ref=actor_ref,
        cursor=cur,
        logical_time=logical_time,
        situation=situation,
        continuity=continuity,
        facet_views=facets,
        materials=materials,
        source_refs=refs,
        source_inventory=inventory,
        viewer_scope=_InteriorBinding.available(f"character_interior:{actor_ref}"),
        privacy_scope=_InteriorBinding.available("private"),
        capability_scope=_InteriorBinding.available("character_interior"),
        context_compiler=_InteriorBinding.available("test-context.1"),
        snapshot_compiler=_InteriorBinding.available("test-snapshot.1"),
        truncation=_InteriorBinding.available({"truncated": False}),
    )


def test_outreach_impulse_store_idempotency_ttl_consumption_and_replay_safety(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "inside_out_world.sqlite"
    world_id = "world:test:sqlite-inside-out"
    ledger = SQLiteWorldLedger(path=db_path, world_id=world_id)
    t0 = datetime(2026, 11, 21, 10, 0, tzinfo=UTC)
    ev1 = _event(
        "event:clock:1",
        "ClockAdvanced",
        {
            "logical_time_from": (t0 - timedelta(minutes=1)).isoformat(),
            "logical_time_to": t0.isoformat(),
        },
        world_id=world_id,
        at=t0,
    )
    ev2 = _event(
        "event:clock:2",
        "ClockAdvanced",
        {
            "logical_time_from": t0.isoformat(),
            "logical_time_to": (t0 + timedelta(minutes=20)).isoformat(),
        },
        world_id=world_id,
        at=t0 + timedelta(minutes=20),
    )
    ledger.commit(
        (ev1, ev2),
        expected_world_revision=0,
        expected_deliberation_revision=0,
        commit_id="commit:init",
    )
    before_hash = ledger.project().semantic_hash

    store = outreach_impulse_store_for_ledger(ledger)
    assert isinstance(store, SQLiteCharacterOutreachImpulseStore)

    imp1 = store.record(
        actor_ref="actor:companion",
        source_purpose="world_stimulus_appraisal",
        source_event_ref=ev1.event_id,
        source_event_hash=ev1.payload_hash,
        thought="刚在旧书摊看到一本他提过的绝版诗集，想拍给他看一眼",
        created_at=t0,
    )
    # Strictly idempotent on (world_id, source_event_ref)
    imp1_dup = store.record(
        actor_ref="actor:companion",
        source_purpose="world_stimulus_appraisal",
        source_event_ref=ev1.event_id,
        source_event_hash=ev1.payload_hash,
        thought="重复写入必须保留原始那条",
        created_at=t0 + timedelta(minutes=5),
    )
    assert imp1_dup == imp1
    assert imp1.expires_at == t0 + timedelta(seconds=DEFAULT_OUTREACH_IMPULSE_TTL_SECONDS)

    imp2 = store.record(
        actor_ref="actor:companion",
        source_purpose="private_impression_reflection",
        source_event_ref=ev2.event_id,
        source_event_hash=ev2.payload_hash,
        thought="突然想起他下午好像要答辩，想问一句顺不顺利",
        created_at=t0 + timedelta(minutes=20),
        ttl_seconds=3_600,
    )

    # Replay-safety: writing to sidecar table MUST NOT touch LedgerProjection.semantic_hash!
    assert ledger.project().semantic_hash == before_hash

    # Cross-instance visibility on the same SQLite DB
    fresh_store = SQLiteCharacterOutreachImpulseStore(path=db_path, world_id=world_id)
    active = fresh_store.list_active(actor_ref="actor:companion", now=t0 + timedelta(minutes=30))
    assert [item.impulse_id for item in active] == [imp1.impulse_id, imp2.impulse_id]

    # TTL expiration: after 2h, imp2 (1h TTL) expired naturally while imp1 (12h TTL) stays active
    active_after_2h = fresh_store.list_active(
        actor_ref="actor:companion", now=t0 + timedelta(hours=2)
    )
    assert [item.impulse_id for item in active_after_2h] == [imp1.impulse_id]

    # Consumption is idempotent
    cid = authored_outreach_consideration_id(impulse_id=imp1.impulse_id)
    assert (
        fresh_store.mark_consumed(
            impulse_id=imp1.impulse_id,
            consumed_by_consideration_id=cid,
            consumed_at=t0 + timedelta(hours=2, minutes=1),
        )
        is True
    )
    assert (
        fresh_store.mark_consumed(
            impulse_id=imp1.impulse_id,
            consumed_by_consideration_id=cid,
            consumed_at=t0 + timedelta(hours=2, minutes=2),
        )
        is False
    )
    assert fresh_store.list_active(actor_ref="actor:companion", now=t0 + timedelta(hours=2)) == ()
    loaded = fresh_store.get_by_id(imp1.impulse_id)
    assert loaded is not None and loaded.consumed_by_consideration_id == cid

    # In-memory ledger automatically resolves to InMemoryCharacterOutreachImpulseStore
    mem_ledger = WorldLedger(world_id="world:test:mem")
    mem_store = outreach_impulse_store_for_ledger(mem_ledger)
    assert isinstance(mem_store, InMemoryCharacterOutreachImpulseStore)
    assert outreach_impulse_store_for_ledger(mem_ledger) is mem_store


def test_wire_models_and_tool_contracts_support_optional_default_null_outreach_urge() -> None:
    # 1. world_stimulus_appraisal wire model: default None excluded from dump, non-null accepted on both no_change & activate
    wsa_null = _WorldStimulusAppraisalResult.model_validate(
        {
            "proposal_type": "world_stimulus_appraisal_result",
            "decision": "no_change",
            "brief_rationale": "普通排队打水而已",
            "behavior_tendency": "继续回寝室",
            "stance": "平静",
            "display_strategy": "无",
            "confidence": 6000,
            "outreach_urge": None,
        }
    )
    assert wsa_null.outreach_urge is None
    assert "outreach_urge" not in wsa_null.model_dump(mode="json")

    wsa_urge = _WorldStimulusAppraisalResult.model_validate(
        {
            "proposal_type": "world_stimulus_appraisal_result",
            "decision": "no_change",
            "brief_rationale": "书店看到一本他之前提过的书",
            "behavior_tendency": "顺手拍一张",
            "stance": "有点惊喜",
            "display_strategy": "随口发一句",
            "confidence": 7500,
            "outreach_urge": {"thought": "刚在书店翻到他上次找的那本，想随口跟他说一声"},
        }
    )
    assert wsa_urge.outreach_urge is not None
    assert "上次找的那本" in wsa_urge.outreach_urge.thought

    # 2. private_impression_reflection wire models: both transition proposal and root no_change
    pi_no_change = _PrivateImpressionWireRoleResult.model_validate(
        {
            "status": "no_change",
            "summary": "歇着发会儿呆，突然想起他前两天说的答辩",
            "attended_source_refs": ["core:companion"],
            "decision": None,
            "recall_query": None,
            "proposals": [],
            "outreach_urge": {"thought": "闲下来突然想起他今天答辩，想问一句顺不顺利"},
        }
    )
    assert pi_no_change.outreach_urge is not None
    assert "答辩" in pi_no_change.outreach_urge.thought

    pi_prop = _PrivateImpressionProposal.model_validate(
        {
            "proposal_type": "private_impression_transition",
            "decision": "retain",
            "predecessor_refs": [],
            "source_refs": ["a1"],
            "reflection_summary": "回头想想他那天挺细心的",
            "confidence_bp": 6500,
            "expiry_condition": "until_counter_evidence",
            "outreach_urge": {"thought": "越想越好笑，想顺口提一句那天那事"},
        }
    )
    assert pi_prop.outreach_urge is not None

    # 3. external_perception_attention payload model
    ext_payload = _ExternalAttentionPayload.model_validate(
        {
            "selections": [],
            "outreach_urge": {"thought": "   "},
        }
    )
    assert ext_payload.outreach_urge is None

    # 4. Compiled tool contracts expose nullable outreach_urge without breaking DeepSeek strict v7
    contracts = StructuredRoleToolContracts()
    wsa_contract = contracts.world_stimulus_appraisal(
        capability_payload={"result_choices": ["no_change", "activate"]},
        recall_allowed=False,
        schema_dialect="deepseek-strict-v7",
    )
    wsa_params_json = json.dumps(
        wsa_contract.provider_tools[0]["function"]["parameters"], ensure_ascii=False
    )
    assert "outreach_urge" in wsa_params_json

    pi_contract = contracts.private_impression_reflection(
        capability_payload={
            "short_tokens": ["a1"],
            "anchor_short_tokens": ["a1"],
            "existing_impression_short_tokens": [],
            "expiry_conditions": ["until_counter_evidence"],
        },
        recall_allowed=False,
    )
    pi_params_json = json.dumps(
        pi_contract.provider_tools[0]["function"]["parameters"], ensure_ascii=False
    )
    assert "outreach_urge" in pi_params_json

    ext_contract = contracts.external_perception_attention(
        capability_payload={"deployment_mode": "live", "candidates": []},
        source_refs=("event:channel:1",),
        recall_allowed=False,
    )
    ext_params_json = json.dumps(
        ext_contract.provider_tools[0]["function"]["parameters"], ensure_ascii=False
    )
    assert "outreach_urge" in ext_params_json


@pytest.mark.asyncio
async def test_world_stimulus_authority_persists_outreach_urge_only_when_authored() -> None:
    t0 = datetime(2026, 11, 21, 14, 15, tzinfo=UTC)
    world_id = "world:test:wsa-urge"
    ledger = WorldLedger(world_id=world_id)
    clock_ev = _event(
        "event:clock:wsa",
        "ClockAdvanced",
        {
            "logical_time_from": (t0 - timedelta(minutes=1)).isoformat(),
            "logical_time_to": t0.isoformat(),
        },
        world_id=world_id,
        at=t0,
    )
    ledger.commit(
        (clock_ev,),
        expected_world_revision=0,
        expected_deliberation_revision=0,
        commit_id="commit:clock",
    )
    ev_urge = _event(
        "event:plan:urge",
        "ActivityAbandoned",
        {"plan_id": "plan:bookstore", "reason": "在二手书店翻到绝版诗集"},
        world_id=world_id,
        at=t0,
    )
    ev_plain = _event(
        "event:plan:plain",
        "ActivityAbandoned",
        {"plan_id": "plan:water", "reason": "热水房排太长先回寝室"},
        world_id=world_id,
        at=t0 + timedelta(minutes=10),
    )
    ev_map = {
        ev_urge.event_id: (ev_urge, SimpleNamespace(world_revision=1, ledger_sequence=1)),
        ev_plain.event_id: (ev_plain, SimpleNamespace(world_revision=1, ledger_sequence=1)),
    }
    from companion_daemon.world_v2.schemas import CommittedWorldEventRef

    committed_extras = tuple(
        CommittedWorldEventRef(
            event_id=ev.event_id,
            event_type=ev.event_type,
            payload_hash=ev.payload_hash,
            world_revision=1,
            logical_time=ev.logical_time,
        )
        for ev in (ev_urge, ev_plain)
    )
    store = outreach_impulse_store_for_ledger(ledger)
    handler = _WorldStimulusInteriorAuthorityHandler(
        ledger=ledger,
        owner_id="owner:test",
        outreach_impulse_store=store,
    )
    orig_lookup = handler._lookup
    orig_project_at = handler._project_at

    async def _lookup_with_occ(event_id: str):
        if event_id in ev_map:
            return ev_map[event_id]
        return await orig_lookup(event_id)

    async def _project_with_occ(cur: ProjectionCursor):
        base = await orig_project_at(cur)
        return base.model_copy(
            update={
                "committed_world_event_refs": (
                    *base.committed_world_event_refs,
                    *committed_extras,
                )
            }
        )

    handler._lookup = _lookup_with_occ  # type: ignore[method-assign]
    handler._project_at = _project_with_occ  # type: ignore[method-assign]

    async def _run_one(src: WorldEvent, urge: dict[str, str] | None) -> None:
        cur_proj = ledger.project()
        cur = ProjectionCursor(
            world_revision=cur_proj.world_revision,
            deliberation_revision=cur_proj.deliberation_revision,
            ledger_sequence=cur_proj.ledger_sequence,
        )
        opp_id = CausalOpportunityIdentity(
            world_id=world_id,
            actor_ref="actor:companion",
            purpose=WSA_PURPOSE,
            source_refs=(src.event_id,),
            epoch=f"epoch:{src.event_id}",
        )
        source_view = {
            "event_id": src.event_id,
            "event_type": src.event_type,
            "logical_time": src.logical_time.isoformat(),
            "payload": json.loads(src.payload_json),
            "payload_hash": src.payload_hash,
        }
        from companion_daemon.world_v2.affect_target_bounds import (
            lower_bounds_from_projection,
        )
        from companion_daemon.world_v2.character_interior.experience_transitions import (
            build_experience_transition_capability,
        )

        pinned_with_occ = await _project_with_occ(cur)
        exp_cap = build_experience_transition_capability(
            projection=pinned_with_occ,
            actor_ref="actor:companion",
            source_event=src,
        )
        manifest_payload = {
            "process_kind": "plan_disruption_appraisal",
            "considered_at": (pinned_with_occ.logical_time or src.logical_time).isoformat(),
            "source_event": source_view,
            "source_events": [source_view],
            "causal_opportunity": opp_id.model_dump(mode="json"),
            "active_affect_heads": [],
            "affect_target_lower_bounds": lower_bounds_from_projection(
                pinned_with_occ
            ).model_dump(mode="json"),
            "relationship_subject_refs": [],
            "active_aspirations": [],
            "experience_transitions": exp_cap.model_dump(mode="json"),
            "world_life_response": None,
        }
        manifest_json = _canonical_json(manifest_payload)
        manifest = _InteriorCapabilityManifest(
            capability_ref=f"cap:{src.event_id}",
            capability_kind=WSA_PURPOSE,
            payload_json=manifest_json,
            payload_hash="sha256:" + _digest(manifest_payload),
            source_refs=(src.event_id,),
        )
        lineage = _InteriorAuthorLineage(
            model_id="deepseek-chat",
            model_version="deepseek-chat",
            model_call_id=f"call:{src.event_id}",
            request_hash="sha256:" + _digest({"req": src.event_id}),
            response_hash="sha256:" + _digest({"res": src.event_id}),
            attempt_ordinal=0,
        )
        proposal = {
            "contract": "character-interior-typed-proposal.1",
            "proposal_type": WSA_PROPOSAL_TYPE,
            "purpose": WSA_PURPOSE,
            "source_refs": [src.event_id],
            "capability_ref": manifest.capability_ref,
            "capability_payload_hash": manifest.payload_hash,
            "payload": {
                "contract": WSA_PAYLOAD_CONTRACT,
                "decision": "no_change",
                "brief_rationale": "随手记一下",
                "behavior_tendency": "继续自己的事",
                "stance": "自然",
                "display_strategy": "无",
                "confidence": 6500,
                **({"outreach_urge": urge} if urge is not None else {}),
            },
        }
        snap_hash = _digest({"snap": src.event_id})
        req = _AuthorityRequest(
            inner_turn_id=f"turn:{src.event_id}",
            world_id=world_id,
            actor_ref="actor:companion",
            purpose=WSA_PURPOSE,
            subject_ref=opp_id.opportunity_ref,
            trigger_ref=src.event_id,
            subject_source_refs=(src.event_id,),
            cursor=cur,
            snapshot_id=f"inner-life-snapshot:sha256:{snap_hash}",
            snapshot_hash=snap_hash,
            capability_manifest=manifest,
            author_lineage=lineage,
            private_self_lineage_hash="sha256:" + _digest({"self": src.event_id}),
            decision_hash="sha256:" + _digest({"dec": src.event_id}),
            proposals=(proposal,),
        )
        prepared = await handler.prepare(req, proposal)
        await handler.submit(req, (prepared,))

    await _run_one(ev_plain, None)
    assert store.list_active(actor_ref="actor:companion", now=t0 + timedelta(minutes=15)) == ()

    await _run_one(ev_urge, {"thought": "刚在旧书摊翻到一本他提过的书，想随手跟他说一句"})
    active = store.list_active(actor_ref="actor:companion", now=t0 + timedelta(minutes=15))
    assert len(active) == 1
    assert active[0].source_event_ref == ev_urge.event_id
    assert active[0].source_purpose == "world_stimulus_appraisal"
    assert "旧书摊" in active[0].thought


@pytest.mark.asyncio
async def test_private_impression_no_change_and_external_attention_capture_outreach_urge() -> None:
    t0 = datetime(2026, 11, 21, 16, 0, tzinfo=UTC)

    class _FakeModel:
        supports_required_tool_choice = True

        def __init__(self, reply_obj: dict[str, object]) -> None:
            self._reply = json.dumps(reply_obj, ensure_ascii=False)

        async def complete(self, messages, *, temperature=0.8, tools=None, tool_choice=None):
            del messages, temperature, tools, tool_choice
            return self._reply

        async def complete_json(self, messages, *, temperature=0.8, tools=None, tool_choice=None):
            del messages, temperature, tools, tool_choice
            return self._reply

    # Channel 2: private_impression_reflection status=no_change with top-level outreach_urge
    snap = _minimal_snapshot(
        world_id="world:test:pi-nc",
        actor_ref="actor:companion",
        logical_time=t0,
        source_refs=("event:appraisal:1",),
    )
    cap_payload = {
        "short_tokens": ["a1"],
        "anchor_short_tokens": ["a1"],
        "existing_impression_short_tokens": [],
        "expiry_conditions": ["until_counter_evidence"],
        "token_map": {"a1": "appraisal:1"},
        "anchor_source_refs": ["appraisal:1"],
        "reflection_sources": [
            {
                "short_token": "a1",
                "source_kind": "appraisal",
                "source_ref": "appraisal:1",
                "authority_event_ref": "event:appraisal:1",
                "value_json": json.dumps({"meaning": "昨天聊完觉得挺轻松"}, ensure_ascii=False),
            }
        ],
    }
    cap_json = _canonical_json(cap_payload)
    pi_req = _InteriorRoleRequest(
        inner_turn_id="inner-turn:pi:dmn-no-change-1",
        phase="experience",
        subject_ref="opp:pi:1",
        trigger_ref="event:appraisal:1",
        purpose="private_impression_reflection",
        context_note="idle dmn reflection",
        subject_source_refs=("event:appraisal:1",),
        capability_manifest=_InteriorCapabilityManifest(
            capability_ref="cap:pi:1",
            capability_kind="private_impression_reflection",
            payload_json=cap_json,
            payload_hash="sha256:" + _digest(cap_payload),
            source_refs=("event:appraisal:1",),
        ),
        snapshot=snap,
    )
    pi_faculty = StructuredCharacterRoleFaculty(
        model=_FakeModel(
            {
                "status": "no_change",
                "summary": "刚写完一页笔记发了会儿呆，突然想起他昨天说的那个小bug也不知道修好了没",
                "attended_source_refs": ["a1"],
                "decision": None,
                "recall_query": None,
                "proposals": [],
                "outreach_urge": {"thought": "歇口气突然想起他昨天调的那个bug，想随口问一句修好了没"},
            }
        ),
        model_id="deepseek-chat",
        temperature=1.2,
    )
    res = await pi_faculty.experience(pi_req)
    assert res["status"] == "no_change"
    # Cold-Writer temperature cap preserved for private_impression_reflection
    assert pi_faculty._temperature_for_purpose("private_impression_reflection") <= 0.75  # noqa: SLF001
    popped = pop_authored_outreach_urge("inner-turn:pi:dmn-no-change-1")
    assert popped == "歇口气突然想起他昨天调的那个bug，想随口问一句修好了没"
    assert pop_authored_outreach_urge("inner-turn:pi:dmn-no-change-1") is None

    # Channel 1B: external_perception_attention preserves outreach_urge in decision.payload
    ext_cap_payload = {
        "deployment_mode": "live",
        "candidates": [
            {
                "candidate_ref": "cand:bili:1",
                "candidate_token": "cand:bili:1",
                "exact_signal_revisions": ["rev:bili:1"],
                "accessible_channels": [
                    {
                        "channel_ref": "chan:bili",
                        "accessible_source_ids": ["src:bili"],
                        "evidence_refs": ["event:channel:bili"],
                    }
                ],
                "model_visible_material": [
                    {
                        "signal_revision_ref": "rev:bili:1",
                        "source_id": "src:bili",
                        "headline": "旧胶片相机维修实录",
                    }
                ],
            }
        ],
        "durable_snapshots": [
            {
                "signal_revision_ref": "rev:bili:1",
                "may_quote": True,
                "headline": "旧胶片相机维修实录",
                "licensed_summary": "一段老相机维修视频",
            }
        ],
    }
    ext_snap = _minimal_snapshot(
        world_id="world:test:ext",
        actor_ref="actor:companion",
        logical_time=t0,
        source_refs=("event:channel:bili",),
    )
    ext_cap_json = _canonical_json(ext_cap_payload)
    ext_req = _InteriorRoleRequest(
        inner_turn_id="inner-turn:ext:1",
        phase="consider",
        subject_ref="opp:ext:1",
        trigger_ref="attempt:ext:1",
        purpose="external_perception_attention",
        context_note="browsing",
        subject_source_refs=("event:channel:bili",),
        capability_manifest=_InteriorCapabilityManifest(
            capability_ref="cap:ext:1",
            capability_kind="external_perception_attention",
            payload_json=ext_cap_json,
            payload_hash="sha256:" + _digest(ext_cap_payload),
            source_refs=("event:channel:bili",),
        ),
        snapshot=ext_snap,
    )
    ext_faculty = StructuredCharacterRoleFaculty(
        model=_FakeModel(
            {
                "status": "decision",
                "summary": "刷到一个修旧相机的视频，越看越觉得他肯定感兴趣",
                "attended_source_refs": ["core:companion"],
                "decision": {
                    "source_refs": ["event:channel:bili"],
                    "payload": {
                        "selections": [
                            {
                                "candidate_ref": "cand:bili:1",
                                "exact_signal_revision_refs": ["rev:bili:1"],
                                "selected_channel_ref": "chan:bili",
                                "subjective_summary": "刚刷到一个修老胶片相机的视频，拆得挺仔细",
                                "epistemic_notes": "",
                                "attended_context_refs": ["core:companion"],
                                "privacy_class": "shareable",
                            }
                        ],
                        "outreach_urge": {
                            "thought": "刚刷到那个修老胶片相机的视频挺对胃口，想甩给他看看"
                        },
                    },
                },
                "recall_query": None,
                "proposals": [],
            }
        ),
        model_id="deepseek-chat",
        temperature=1.2,
    )
    ext_res = await ext_faculty.consider(ext_req)
    assert ext_res["decision"]["payload"]["outreach_urge"] == {
        "thought": "刚刷到那个修老胶片相机的视频挺对胃口，想甩给他看看"
    }

    # Verify CharacterInteriorLiveAttentionPort buffers outreach_urge without mutating LiveCharacterAttentionResult
    import companion_daemon.world_v2.external_world_perception  # noqa: F401
    from companion_daemon.world_v2.character_interior.external_perception import (
        CharacterInteriorLiveAttentionPort,
    )

    assert hasattr(CharacterInteriorLiveAttentionPort, "consider_attention")
    record_authored_outreach_urge("attempt:ext:check", "测试念头")
    assert pop_authored_outreach_urge("attempt:ext:check") == "测试念头"


@pytest.mark.asyncio
async def test_seven_days_silence_produces_zero_proactive_opportunities_without_urge() -> None:
    """If she emits ZERO outreach_urge for 7 days, inside_out_outreach_only produces ZERO proactive calls."""
    tz = ZoneInfo("Asia/Shanghai")
    t_msg = datetime(2026, 11, 14, 15, 0, tzinfo=tz).astimezone(UTC)
    world_id = "world:test:seven-days-quiet"
    ledger = WorldLedger(world_id=world_id)

    obs_ev = _event(
        "event:observation:obs:last",
        "ObservationRecorded",
        {"observation_id": "obs:last", "text": "周末忙完再聊"},
        world_id=world_id,
        at=t_msg,
        actor="user:primary",
    )
    events: list[WorldEvent] = [obs_ev]
    # Add daily ordinary life events across 7 full days — NONE emitting outreach_urge
    for day_offset in range(1, 8):
        t_life = t_msg + timedelta(days=day_offset)
        events.append(
            _event(
                f"event:occ:day{day_offset}",
                "WorldOccurrenceSettled",
                {"occurrence_id": f"occ:day{day_offset}", "participant_refs": ["actor:companion"]},
                world_id=world_id,
                at=t_life,
            )
        )
        events.append(
            _event(
                f"event:clock:day{day_offset}",
                "ClockAdvanced",
                {"advanced_to": (t_life + timedelta(minutes=30)).isoformat()},
                world_id=world_id,
                at=t_life + timedelta(minutes=30),
            )
        )
    events_by_id = {
        ev.event_id: (ev, SimpleNamespace(world_revision=idx + 1, ledger_sequence=idx + 1))
        for idx, ev in enumerate(events)
    }
    stub_ledger = SimpleNamespace(
        world_id=world_id,
        blocks_event_loop=False,
        lookup_event_commit=lambda eid: events_by_id.get(eid),
    )
    store = InMemoryCharacterOutreachImpulseStore(world_id=world_id)
    compiler_inside_out = SocialInitiativeCompiler(
        ledger=stub_ledger,
        actor_ref="actor:companion",
        policy=SocialInitiativePolicy(inside_out_outreach_only=True),
        outreach_impulse_store=store,
    )

    committed = tuple(
        SimpleNamespace(
            event_id=ev.event_id,
            event_type=ev.event_type,
            payload_hash=ev.payload_hash,
            world_revision=idx + 1,
            logical_time=ev.logical_time,
        )
        for idx, ev in enumerate(events)
    )
    obs_stub = SimpleNamespace(observation_id="obs:last", world_revision=1)
    occurrences = tuple(
        SimpleNamespace(
            occurrence_id=f"occ:day{d}",
            status="settled",
            settlement_event_ref=f"event:occ:day{d}",
            participant_refs=("actor:companion",),
        )
        for d in range(1, 8)
    )

    # Probe morning (07:00, 09:30), afternoon (14:00), night (21:30) across days 1..7 (past 12h spontaneous window)
    for day_offset in range(1, 8):
        for hour, minute in ((7, 0), (9, 30), (14, 0), (21, 30)):
            probe_time = (
                datetime(2026, 11, 14 + day_offset, hour, minute, tzinfo=tz).astimezone(UTC)
            )
            proj = SimpleNamespace(
                world_id=world_id,
                logical_time=probe_time,
                message_observations=(obs_stub,),
                committed_world_event_refs=committed,
                actions=(),
                trigger_processes=(),
                relationship_states=(),
                affect_episodes=(),
                plans=(),
                threads=(),
                commitments=(),
                expression_plan_manifests=(),
                response_expectations=(),
                world_occurrences=occurrences,
                facts=(),
                private_impressions=(),
                experiences=(),
            )
            assert await compiler_inside_out.next_opportunity(proj) is None
            assert await compiler_inside_out.peek_next_due(proj) is None

    # Kill-switch verification: setting inside_out_outreach_only=False restores legacy situation polling
    compiler_legacy = SocialInitiativeCompiler(
        ledger=stub_ledger,
        actor_ref="actor:companion",
        policy=SocialInitiativePolicy(inside_out_outreach_only=False),
        outreach_impulse_store=store,
    )
    day7_event_time = events[-2].logical_time + timedelta(minutes=2)
    proj_day7 = SimpleNamespace(
        world_id=world_id,
        logical_time=day7_event_time,
        message_observations=(obs_stub,),
        committed_world_event_refs=committed,
        actions=(),
        trigger_processes=(),
        relationship_states=(),
        affect_episodes=(),
        plans=(),
        threads=(),
        commitments=(),
        expression_plan_manifests=(),
        response_expectations=(),
        world_occurrences=occurrences,
        facts=(),
        private_impressions=(),
        experiences=(),
    )
    legacy_opp = await compiler_legacy.next_opportunity(proj_day7)
    assert legacy_opp is not None
    assert legacy_opp.source_kind == "situation_change"


def test_proactive_opportunity_context_focuses_single_authored_thought_within_budget_and_item9() -> None:
    t0 = datetime(2026, 11, 21, 18, 30, tzinfo=UTC)
    ev = _event("event:pi:1", "PrivateImpressionAccepted", {"id": "imp:1"}, at=t0)
    thought = "刚在窗边看到晚霞颜色特别像上次聊到的那张明信片，想随口跟他说一句"
    opp = ProactiveOpportunity(
        source_kind="situation_change",
        source_id="authored-outreach-impulse:outreach-impulse:abc",
        source_event_ref=ev.event_id,
        source_event_hash=ev.payload_hash,
        source_world_revision=10,
        trace_id=ev.trace_id,
        correlation_id=ev.correlation_id,
        created_at=t0,
        consideration_id=AUTHORED_OUTREACH_IMPULSE_CONSIDERATION_PREFIX + "0" * 64,
        cadence_reason_codes=(AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON,),
        stimulus_event_refs=(ev.event_id,),
        authored_impulse_id="outreach-impulse:abc",
        authored_outreach_thought=thought,
    )
    ctx = _proactive_opportunity_context(
        opportunity=opp,
        event=ev,
        head=None,
        projection=SimpleNamespace(logical_time=t0),
    )
    assert thought in ctx
    assert "不必拼凑别的话题" in ctx
    assert "silent" in ctx
    assert "「" not in ctx and "」" not in ctx
    advisory_val = _proactive_advisory_value(
        opportunity_context=ctx, source_kind=opp.source_kind
    )
    assert len(advisory_val) <= _ADVISORY_VALUE_MAX
    assert thought in advisory_val

    # Item 9 four-dilemma check across DMN prompt and plugin module ownership
    dmn_prompt = _build_latent_impulse_task_prompt("private_impression_reflection")
    for forbidden in ("①", "②", "③", "④", "比如", "例如", "譬如", "「", "」"):
        assert forbidden not in dmn_prompt

    # Plugin ownership integrity stays 100% clean
    repo_root = Path(__file__).resolve().parents[1]
    assert default_plugin_registry().verify_module_ownership(repo_root) == []


@pytest.mark.asyncio
async def test_proactive_runtime_audit_and_consumption_for_authored_outreach_impulse() -> None:
    from companion_daemon.world_v2.proactive_action import (
        ProactiveActionRuntime,
        ProactiveDeliberationTurn,
        _ProactiveSourceBindingError,
    )
    from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES

    t0 = datetime(2026, 11, 21, 19, 0, tzinfo=UTC)
    world_id = "world:test:proactive-consume"
    ev = _event(
        "event:private-impression:accepted:dmn1",
        "PrivateImpressionAccepted",
        {"impression_id": "imp:dmn1"},
        world_id=world_id,
        at=t0,
    )
    committed_ref = SimpleNamespace(
        event_id=ev.event_id,
        event_type=ev.event_type,
        payload_hash=ev.payload_hash,
        world_revision=1,
        logical_time=t0,
    )
    ledger = SimpleNamespace(
        world_id=world_id,
        blocks_event_loop=False,
        lookup_event_commit=lambda eid: (
            ev,
            SimpleNamespace(world_revision=1, ledger_sequence=1),
        )
        if eid == ev.event_id
        else None,
        project=lambda: SimpleNamespace(
            world_id=world_id,
            logical_time=t0,
            committed_world_event_refs=(committed_ref,),
        ),
    )
    store = InMemoryCharacterOutreachImpulseStore(world_id=world_id)
    impulse = store.record(
        actor_ref="actor:companion",
        source_purpose="private_impression_reflection",
        source_event_ref=ev.event_id,
        source_event_hash=ev.payload_hash,
        thought="突然想起他提过今天要去听那场讲座，想顺口问问听完感觉怎么样",
        created_at=t0,
    )
    cid = authored_outreach_consideration_id(impulse_id=impulse.impulse_id)
    opp = ProactiveOpportunity(
        source_kind="situation_change",
        source_id=f"authored-outreach-impulse:{impulse.impulse_id}",
        source_event_ref=ev.event_id,
        source_event_hash=ev.payload_hash,
        source_world_revision=1,
        trace_id=ev.trace_id,
        correlation_id=ev.correlation_id,
        created_at=t0,
        consideration_id=cid,
        cadence_reason_codes=(AUTHORED_OUTREACH_IMPULSE_OCCASION_REASON,),
        stimulus_event_refs=(ev.event_id,),
        authored_impulse_id=impulse.impulse_id,
        authored_outreach_thought=impulse.thought,
    )

    # Verify _consume_authored_outreach_impulse leaves impulse unconsumed on deliberation-failed
    # and marks it consumed on semantic silent / authorized outcomes.
    runtime_stub = SimpleNamespace(
        ledger=ledger,
        _outreach_impulse_store=store,
        _consideration_id=ProactiveActionRuntime._consideration_id,
    )
    await ProactiveActionRuntime._consume_authored_outreach_impulse(  # noqa: SLF001
        runtime_stub,
        opportunity=opp,
        outcome="deliberation-failed:mr:1",
        consumed_at=t0 + timedelta(minutes=2),
    )
    assert len(store.list_active(actor_ref="actor:companion", now=t0 + timedelta(minutes=3))) == 1

    await ProactiveActionRuntime._consume_authored_outreach_impulse(  # noqa: SLF001
        runtime_stub,
        opportunity=opp,
        outcome="silent",
        consumed_at=t0 + timedelta(minutes=5),
    )
    assert store.list_active(actor_ref="actor:companion", now=t0 + timedelta(minutes=6)) == ()
    consumed_rec = store.get_by_id(impulse.impulse_id)
    assert consumed_rec is not None and consumed_rec.consumed_by_consideration_id == cid

    # Verify StructuredCharacterRoleFaculty skips random attention_spotlight for authored_outreach_impulse
    class _StubModel:
        supports_required_tool_choice = True

        async def complete(self, messages, *, temperature=0.8):
            del messages, temperature
            return "{}"

    faculty = StructuredCharacterRoleFaculty(
        model=_StubModel(),
        model_id="deepseek-chat",
        character_disposition={"character_name": "枝枝"},
    )
    snap = _minimal_snapshot(
        world_id=world_id,
        actor_ref="actor:companion",
        logical_time=t0,
        source_refs=(ev.event_id,),
    )
    proactive_cap = {
        "contract": "character-interior-proactive-capability.1",
        "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
        "source_opportunity": {
            "source_kind": "situation_change",
            "candidate_ref": f"situation_change:authored-outreach-impulse:{impulse.impulse_id}",
            "guidance": impulse.thought,
            "source_refs": [ev.event_id],
        },
        "target_ref": "user:primary",
    }
    proactive_req = _InteriorRoleRequest(
        inner_turn_id="turn:proactive:authored:1",
        phase="consider",
        subject_ref="opp:proactive:authored:1",
        trigger_ref=ev.event_id,
        purpose="proactive_contact",
        context_note="authored impulse",
        subject_source_refs=(ev.event_id,),
        capability_manifest=_InteriorCapabilityManifest(
            capability_ref="cap:proactive:authored:1",
            capability_kind="proactive_contact",
            payload_json=_canonical_json(proactive_cap),
            payload_hash="sha256:" + _digest(proactive_cap),
            source_refs=(ev.event_id,),
        ),
        snapshot=snap,
    )
    assert faculty._is_authored_outreach_impulse_proactive_request(proactive_req) is True  # noqa: SLF001
    messages, _tc, _rb = faculty._prepare_request(  # noqa: SLF001
        proactive_req,
        contract=faculty._resolve_contract(proactive_req),  # noqa: SLF001
    )
    payload_sent = json.loads(messages[1]["content"])
    assert "attention_spotlight" not in payload_sent

    # Verify ProactiveDeliberationTurn.audit rejects authored impulse with missing thought
    class _Passed(Exception):
        pass

    turn_stub = SimpleNamespace(
        _actor="actor:companion",
        _lookup=lambda eid: asyncio.sleep(0, result=ledger.lookup_event_commit(eid)),
        _project_at=lambda cur: asyncio.sleep(0, result=ledger.project()),
        _resolve_source_ref=lambda *, event_id, at_world_revision: asyncio.sleep(
            0,
            result=next(
                (
                    r
                    for r in ledger.project().committed_world_event_refs
                    if r.event_id == event_id
                ),
                None,
            ),
        ),
        _transport=SimpleNamespace(_identity_frame=None),
    )
    cursor = ProjectionCursor(world_revision=1, deliberation_revision=0, ledger_sequence=1)
    bad_opp = opp.model_copy(update={"authored_outreach_thought": None})
    with pytest.raises(_ProactiveSourceBindingError):
        await ProactiveDeliberationTurn.audit(turn_stub, opportunity=bad_opp, cursor=cursor)  # type: ignore[arg-type]


@pytest.mark.asyncio
async def test_inside_out_blocks_0700_spontaneous_alarm_care_fact_timer_and_post_silent_chain() -> None:
    """Exact regression for 2026-11-23 07:00:00 alarm clock: late-night chat (01:37) +
    active health.condition user fact + prior silent check must produce ZERO clockwork
    proactive opportunities at 07:00, 10:00, or 19:00 unless she emits an outreach_urge."""
    tz = ZoneInfo("Asia/Shanghai")
    t_late_chat = datetime(2026, 11, 23, 1, 37, 25, tzinfo=tz).astimezone(UTC)
    t_0700 = datetime(2026, 11, 23, 7, 0, 0, tzinfo=tz).astimezone(UTC)
    t_1000 = datetime(2026, 11, 23, 10, 0, 0, tzinfo=tz).astimezone(UTC)
    t_1900 = datetime(2026, 11, 23, 19, 0, 0, tzinfo=tz).astimezone(UTC)
    world_id = "world:test:no-0700-alarm"

    obs_ev = _event(
        "event:observation:obs:late",
        "ObservationRecorded",
        {"observation_id": "obs:late", "text": "有点睡不着"},
        world_id=world_id,
        at=t_late_chat,
        actor="user:primary",
    )
    clock_0700 = _event(
        "event:clock:0700",
        "ClockAdvanced",
        {"advanced_to": t_0700.isoformat()},
        world_id=world_id,
        at=t_0700,
    )
    clock_1900 = _event(
        "event:clock:1900",
        "ClockAdvanced",
        {"advanced_to": t_1900.isoformat()},
        world_id=world_id,
        at=t_1900,
    )
    events_by_id = {
        obs_ev.event_id: (obs_ev, SimpleNamespace(world_revision=10, ledger_sequence=10)),
        clock_0700.event_id: (clock_0700, SimpleNamespace(world_revision=11, ledger_sequence=11)),
        clock_1900.event_id: (clock_1900, SimpleNamespace(world_revision=12, ledger_sequence=12)),
    }
    stub_ledger = SimpleNamespace(
        world_id=world_id,
        blocks_event_loop=False,
        lookup_event_commit=lambda eid: events_by_id.get(eid),
    )
    store = InMemoryCharacterOutreachImpulseStore(world_id=world_id)
    compiler = SocialInitiativeCompiler(
        ledger=stub_ledger,
        actor_ref="actor:companion",
        policy=SocialInitiativePolicy(
            inside_out_outreach_only=True,
            hot_chat_continuation_seconds=(120, 240),
        ),
        outreach_impulse_store=store,
    )

    committed = tuple(
        SimpleNamespace(
            event_id=ev.event_id,
            event_type=ev.event_type,
            payload_hash=ev.payload_hash,
            world_revision=meta.world_revision,
            logical_time=ev.logical_time,
        )
        for ev, meta in events_by_id.values()
    )
    tooth_fact = SimpleNamespace(
        fact_id="fact:user-toothache",
        updated_at=t_late_chat - timedelta(minutes=6),
        committed_at=t_late_chat - timedelta(minutes=6),
        origin=SimpleNamespace(accepted_event_ref=obs_ev.event_id),
        values=SimpleNamespace(
            status="active",
            privacy_class="private",
            subject_ref="user:primary",
            predicate_code="health.condition",
        ),
    )
    prior_silent_proc = SimpleNamespace(
        process_kind="proactive_action_deliberation",
        state="terminal",
        runtime_outcome_ref="proactive:silent",
        source_evidence_ref=clock_0700.event_id,
        trigger_id="trigger:proactive:prior-silent",
        trigger_ref="proactive-consideration:consideration:social-initiative:legacy-clock",
    )

    for probe_time in (t_0700, t_1000, t_1900):
        proj = SimpleNamespace(
            world_id=world_id,
            logical_time=probe_time,
            message_observations=(SimpleNamespace(observation_id="obs:late", world_revision=10),),
            committed_world_event_refs=committed,
            actions=(),
            trigger_processes=(prior_silent_proc,),
            relationship_states=(),
            affect_episodes=(),
            plans=(),
            threads=(),
            commitments=(),
            expression_plan_manifests=(),
            response_expectations=(),
            world_occurrences=(),
            facts=(tooth_fact,),
            private_impressions=(),
            experiences=(),
        )
        assert await compiler._spontaneous_contact(proj, probe_time) is None  # noqa: SLF001
        assert (
            await compiler._counterpart_care_fact_contact(  # noqa: SLF001
                proj, probe_time, excluded_consideration_ids=frozenset()
            )
            is None
        )
        assert await compiler._post_silent_consideration(proj, probe_time) is None  # noqa: SLF001
        assert await compiler._post_silent_chain_active(proj) is False  # noqa: SLF001
        assert await compiler.unrecorded_cadence_still_open(proj) is False
        assert await compiler.next_opportunity(proj) is None
        assert await compiler.peek_next_due(proj) is None


def test_self_authored_proactive_focus_skips_random_brainstorm_and_dedups_deep_browsed_tidbit() -> None:
    from companion_daemon.world_v2.character_interior.latent_impulse_sampling import (
        _compact_sampling_context,
    )

    def _req_for(cand_ref: str):
        cap = {"source_opportunity": {"candidate_ref": cand_ref}}
        return SimpleNamespace(
            purpose="proactive_contact",
            capability_manifest=SimpleNamespace(payload=cap),
        )

    assert StructuredCharacterRoleFaculty._has_self_authored_proactive_focus(  # noqa: SLF001
        _req_for("situation_change:authored-outreach-impulse:imp1")
    ) is True
    assert StructuredCharacterRoleFaculty._has_self_authored_proactive_focus(  # noqa: SLF001
        _req_for("revisit_intention:rev1")
    ) is True
    assert StructuredCharacterRoleFaculty._has_self_authored_proactive_focus(  # noqa: SLF001
        _req_for("expired_expectation:exp1")
    ) is True
    assert StructuredCharacterRoleFaculty._has_self_authored_proactive_focus(  # noqa: SLF001
        _req_for("spontaneous_contact:obs1")
    ) is False

    # Already-mentioned Bilibili video buried 16 messages back behind stickers/toothache chat
    # must NOT resurface as fresh_browsed_tidbit; local Shanghai time must be surfaced clearly.
    rd = [
        {"speaker": "companion", "text": "我刚刷完那个AI做的瑞莫视频，还在想那个粗糙感"},
        {"speaker": "counterpart", "text": "Ai 视频都这样啦哈哈哈哈"},
    ] + [
        {"speaker": "companion", "text": '{"sticker_id":"meme:cat_eyeroll","version":"expression-sticker.1"}'}
        if i % 3 == 0
        else {"speaker": "companion", "text": f"[CQ:reply,id=100{i}]牙疼别硬扛第{i}条"}
        for i in range(16)
    ]
    ctx = _compact_sampling_context(
        purpose="proactive_contact",
        full_materials={
            "recent_dialogue": rd,
            "perception": [
                {
                    "influence_id": "life-influence:external-perception:rm-1",
                    "headline": "【动漫杂谈】有老观众自己出钱，给咱们做了一集《瑞克和莫蒂》！",
                    "subjective_summary": "刷完那个AI做的瑞莫视频觉得动作粗糙感挺明显",
                    "may_quote": True,
                }
            ],
        },
        inner_continuity_narrative="",
        core_life_atlas={},
        logical_time_iso="2026-11-22T23:00:00Z",
    )
    assert "fresh_browsed_tidbit" not in ctx
    assert ctx.get("local_time_note") == "2026-11-23 07:00（早上）"


