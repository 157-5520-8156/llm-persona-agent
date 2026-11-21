from __future__ import annotations

from datetime import UTC, datetime, timedelta
from hashlib import sha256
import json
from types import SimpleNamespace
import pytest

from companion_daemon.world_v2.accepted_ledger_batch import AcceptedLedgerBatchIssuer
from companion_daemon.world_v2.affect_acceptance_runtime import AffectAcceptanceRuntime
from companion_daemon.world_v2.affect_proposal_compiler import AffectProposalCompiler
from companion_daemon.world_v2.appraisal_acceptance_runtime import AppraisalAcceptanceRuntime
from companion_daemon.world_v2.appraisal_proposal_compiler import AppraisalProposalCompiler
from companion_daemon.world_v2.appraisal_proposal_worker import AppraisalProposalWorker
from companion_daemon.world_v2.batch_invariants import (
    self_expression_aftermath_trigger_identity,
)
from companion_daemon.world_v2.character_interior import CharacterInterior
from companion_daemon.world_v2.character_interior.authority import _DeferredInteriorAuthority
from companion_daemon.world_v2.character_interior.contracts import FACET_NAMES
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
)
from companion_daemon.world_v2.character_interior.world_stimulus import (
    CharacterInteriorWorldStimulusRuntime,
    _WorldStimulusInteriorAuthorityHandler,
    _WorldStimulusRelationshipSignalSettlement,
)
from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame
from companion_daemon.world_v2.deliberation import (
    Deliberation,
    ModelInput,
    ModelOutput,
    ModelRoute,
    RouteRequest,
)
from companion_daemon.world_v2.homeostatic_tension import project_homeostatic_tension
from companion_daemon.world_v2.immediate_emotion_proposal_worker import (
    ImmediateEmotionProposalWorker,
)
from companion_daemon.world_v2.ledger import WorldLedger
from companion_daemon.world_v2.ledger_context_resolver import (
    context_capsule_compiler_from_ledger,
)
from companion_daemon.world_v2.ledger_payload_reader import LedgerAuthorizedPayloadReader
from companion_daemon.world_v2.minimal_reply_acceptance import ReplyBudgetPolicy
from companion_daemon.world_v2.minimal_reply_atomic_recorder import (
    MinimalReplyAtomicRecorder,
)
from companion_daemon.world_v2.pinned_turn import PinnedTurnCompiler
from companion_daemon.world_v2.platform_action_executor import (
    PlatformActionExecutor,
    PlatformDispatchReceipt,
    PlatformDispatchRequest,
)
from companion_daemon.world_v2.private_impression_producer import (
    PrivateImpressionTriggerOpener,
    PrivateImpressionTriggerRuntime,
    _PrivateImpressionInteriorAuthorityHandler,
)
from companion_daemon.world_v2.private_turn_state import PrivateTurnState
from companion_daemon.world_v2.proposal_envelope import (
    CanonicalTypedPayload,
    MinimalProposal,
    ProposalActionIntent,
    TypedChange,
)
from companion_daemon.world_v2.relationship_acceptance_runtime import (
    RelationshipAcceptanceRuntime,
)
from companion_daemon.world_v2.relationship_proposal_compiler import (
    RelationshipProposalCompiler,
)
from companion_daemon.world_v2.runtime import WorldRuntime
from companion_daemon.world_v2.schemas import (
    BudgetAccount,
    ClockObservation,
    WorldEvent,
)
from companion_daemon.world_v2.self_expression_aftermath import (
    SelfExpressionAftermathTriggerOpener,
    self_expression_aftermath_observation,
    self_expression_aftermath_opportunity,
)
from companion_daemon.world_v2.silence_appraisal_trigger import (
    SilenceAppraisalTriggerOpener,
)
from companion_daemon.world_v2.world_turn_runtime import InboundTurn, WorldTurnRuntime

from test_appraisal_authority import (
    accepted_payload as appraisal_payload,
    authorized_batch as appraisal_authorized_batch,
    commit,
    event,
    prepare_claimed_interaction,
    record_proposal as record_appraisal_proposal,
)
from test_private_impression_producer import (
    OWNER as PI_OWNER,
    WORLD_ID as PI_WORLD_ID,
    _append_second_appraisal,
    _PrivateInteriorProjection,
)

AFTERMATH_WORLD_ID = "world:wave-a3:self-expression-aftermath"
NOW = datetime(2026, 7, 15, 12, 0, tzinfo=UTC)


def _ledger_with_active_appraisal_and_issuer() -> tuple[WorldLedger, AcceptedLedgerBatchIssuer]:
    issuer = AcceptedLedgerBatchIssuer()
    ledger = WorldLedger.in_memory(world_id=PI_WORLD_ID, accepted_batch_issuer=issuer)
    commit(ledger, [event("world-start", "WorldStarted", {})])
    ledger, trigger, evidence = prepare_claimed_interaction(ledger)
    payload = appraisal_payload(ledger, trigger, evidence)
    record_appraisal_proposal(ledger, trigger, evidence, payload)
    commit(ledger, appraisal_authorized_batch(trigger, payload))
    return ledger, issuer


def _private_impression_runtime_with_affect(
    ledger: WorldLedger,
    issuer: AcceptedLedgerBatchIssuer | None,
    model: object,
    *,
    wire_affect: bool = True,
) -> tuple[PrivateImpressionTriggerRuntime, CharacterInterior]:
    authority = _DeferredInteriorAuthority()
    interior = CharacterInterior(
        projection=_PrivateInteriorProjection(),
        role=StructuredCharacterRoleFaculty(model=model, model_id=model.model),
        authority=authority,
    )
    affect_settlement = (
        AffectAcceptanceRuntime(ledger=ledger, batch_issuer=issuer)
        if wire_affect and issuer is not None
        else None
    )
    runtime = PrivateImpressionTriggerRuntime(
        ledger=ledger,
        character_interior=interior,
        companion_actor_ref="agent:companion",
        identity_frame=CompanionIdentityFrame(companion_name="枝枝", counterpart_name="对方"),
        owner_id=PI_OWNER,
        affect_settlement=affect_settlement,
    )
    authority.bind((_PrivateImpressionInteriorAuthorityHandler(runtime),))
    return runtime, interior


class _ReflectionAffectModel:
    model = "deepseek-v4-flash"
    supports_required_tool_choice = True

    def __init__(self, builder) -> None:
        self._builder = builder
        self.calls: int = 0
        self.requests: list[dict[str, object]] = []

    async def complete(self, messages, *, temperature: float = 0.2) -> str:  # type: ignore[no-untyped-def]
        del temperature
        self.calls += 1
        request = json.loads(messages[-1]["content"])
        self.requests.append(request)
        return json.dumps(self._builder(request, self.calls), ensure_ascii=False)

    async def complete_json(self, messages, *, temperature: float = 0.2, tools=None, tool_choice=None) -> str:  # type: ignore[no-untyped-def]
        del tools, tool_choice
        return await self.complete(messages, temperature=temperature)


# ---------------------------------------------------------------------------
# B08: Zero-cost affect_transition inside private_impression_reflection
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_private_impression_reflection_zero_cost_affect_open_and_escalation() -> None:
    ledger, issuer = _ledger_with_active_appraisal_and_issuer()
    await PrivateImpressionTriggerOpener(ledger=ledger, owner_id=PI_OWNER).open_once()

    def _open_hurt(request: dict[str, object], _call: int) -> dict[str, object]:
        payload = request["capability_manifest"]["payload"]
        assert "active_affect_heads" in payload
        assert "affect_target_lower_bounds" in payload
        anchor = payload["anchor_short_tokens"][0]
        return {
            "status": "transition",
            "summary": "回头再想刚才那件事，越想越觉得有点委屈。",
            "attended_source_refs": request["inner_life_snapshot"]["source_refs"],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "private_impression_transition",
                    "decision": "retain",
                    "predecessor_refs": [],
                    "source_refs": [anchor],
                    "reflection_summary": "当时没多说，后来安静下来回想，还是觉得挺委屈的。",
                    "confidence_bp": 7_400,
                    "expiry_condition": "until_counter_evidence",
                    "affect_transition": {
                        "operation": "open",
                        "component_targets": [
                            {"dimension": "hurt", "target_intensity_bp": 4_800},
                        ],
                    },
                }
            ],
        }

    model_open = _ReflectionAffectModel(_open_hurt)
    runtime, _ = _private_impression_runtime_with_affect(ledger, issuer, model_open)
    result_open = await runtime.drain_one()
    assert result_open.work_status == "accepted"
    assert model_open.calls == 1  # Zero extra LLM calls!

    proj_after_open = ledger.project()
    assert len([imp for imp in proj_after_open.private_impressions if imp.status == "active"]) == 1
    active_eps = [ep for ep in proj_after_open.affect_episodes if ep.status == "active"]
    assert len(active_eps) == 1
    hurt_comp = active_eps[0].components[0]
    assert hurt_comp.dimension == "hurt"
    assert hurt_comp.intensity_bp == 4_800
    assert ledger.rebuild() == proj_after_open

    # Second reflection: "越想越气" escalates the active affect component via update
    _append_second_appraisal(ledger)
    await PrivateImpressionTriggerOpener(ledger=ledger, owner_id=PI_OWNER).open_once()

    def _escalate_hurt(request: dict[str, object], _call: int) -> dict[str, object]:
        payload = request["capability_manifest"]["payload"]
        heads = payload["active_affect_heads"]
        assert len(heads) == 1
        head = heads[0]
        assert head["episode_id"] == active_eps[0].episode_id
        comp = head["components"][0]
        assert comp["component_id"] == hurt_comp.component_id
        assert comp["dimension"] == "hurt"
        assert comp["intensity_bp"] == 4_800
        anchor = payload["anchor_short_tokens"][0]
        return {
            "status": "transition",
            "summary": "又琢磨了一会儿，越想越气，心里的委屈更重了。",
            "attended_source_refs": request["inner_life_snapshot"]["source_refs"],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "private_impression_transition",
                    "decision": "retain",
                    "predecessor_refs": [],
                    "source_refs": [anchor],
                    "reflection_summary": "越想越觉得这事他处理得太敷衍，火气反而上来了。",
                    "confidence_bp": 8_200,
                    "expiry_condition": "until_counter_evidence",
                    "affect_transition": {
                        "operation": "update",
                        "episode_id": head["episode_id"],
                        "component_targets": [
                            {
                                "component_id": comp["component_id"],
                                "dimension": "hurt",
                                "target_intensity_bp": 6_800,
                            }
                        ],
                    },
                }
            ],
        }

    model_escalate = _ReflectionAffectModel(_escalate_hurt)
    runtime2, _ = _private_impression_runtime_with_affect(ledger, issuer, model_escalate)
    result_escalate = await runtime2.drain_one()
    assert result_escalate.work_status == "accepted"
    assert model_escalate.calls == 1

    proj_after_escalate = ledger.project()
    active_eps_2 = [ep for ep in proj_after_escalate.affect_episodes if ep.status == "active"]
    assert len(active_eps_2) == 1
    assert active_eps_2[0].episode_id == active_eps[0].episode_id
    assert active_eps_2[0].components[0].intensity_bp == 6_800
    assert ledger.rebuild() == proj_after_escalate


@pytest.mark.asyncio
async def test_private_impression_reflection_zero_cost_affect_resolution() -> None:
    ledger, issuer = _ledger_with_active_appraisal_and_issuer()
    await PrivateImpressionTriggerOpener(ledger=ledger, owner_id=PI_OWNER).open_once()

    def _open_hurt(request: dict[str, object], _call: int) -> dict[str, object]:
        anchor = request["capability_manifest"]["payload"]["anchor_short_tokens"][0]
        return {
            "status": "transition",
            "summary": "先留个委屈的情绪头。",
            "attended_source_refs": request["inner_life_snapshot"]["source_refs"],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "private_impression_transition",
                    "decision": "retain",
                    "predecessor_refs": [],
                    "source_refs": [anchor],
                    "reflection_summary": "刚发生那会儿有点堵得慌。",
                    "confidence_bp": 6_800,
                    "expiry_condition": "until_counter_evidence",
                    "affect_transition": {
                        "operation": "open",
                        "component_targets": [
                            {"dimension": "resentment", "target_intensity_bp": 5_200},
                        ],
                    },
                }
            ],
        }

    runtime1, _ = _private_impression_runtime_with_affect(
        ledger, issuer, _ReflectionAffectModel(_open_hurt)
    )
    assert (await runtime1.drain_one()).work_status == "accepted"
    opened_ep = next(ep for ep in ledger.project().affect_episodes if ep.status == "active")

    # Second reflection: "越想越释怀" resolves the active affect episode
    _append_second_appraisal(ledger)
    await PrivateImpressionTriggerOpener(ledger=ledger, owner_id=PI_OWNER).open_once()

    def _resolve_affect(request: dict[str, object], _call: int) -> dict[str, object]:
        payload = request["capability_manifest"]["payload"]
        anchor = payload["anchor_short_tokens"][0]
        heads = payload["active_affect_heads"]
        assert len(heads) == 1
        return {
            "status": "transition",
            "summary": "冷静下来想通了，心里那点闷气散开了。",
            "attended_source_refs": request["inner_life_snapshot"]["source_refs"],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "private_impression_transition",
                    "decision": "retain",
                    "predecessor_refs": [],
                    "source_refs": [anchor],
                    "reflection_summary": "其实也没多大事，冷静下来反而释怀了。",
                    "confidence_bp": 7_100,
                    "expiry_condition": "until_counter_evidence",
                    "affect_transition": {
                        "operation": "resolve",
                        "episode_id": heads[0]["episode_id"],
                        "resolution_summary": "回头想明白了，本来就是小误会，心头这口气松开了。",
                    },
                }
            ],
        }

    model_resolve = _ReflectionAffectModel(_resolve_affect)
    runtime2, _ = _private_impression_runtime_with_affect(ledger, issuer, model_resolve)
    result_resolve = await runtime2.drain_one()
    assert result_resolve.work_status == "accepted"
    assert model_resolve.calls == 1

    proj = ledger.project()
    resolved = next(ep for ep in proj.affect_episodes if ep.episode_id == opened_ep.episode_id)
    assert resolved.status == "resolved"
    assert all(ep.status != "active" for ep in proj.affect_episodes)
    assert ledger.rebuild() == proj


@pytest.mark.asyncio
async def test_private_impression_reflection_omitted_affect_is_clean_noop() -> None:
    ledger, issuer = _ledger_with_active_appraisal_and_issuer()
    await PrivateImpressionTriggerOpener(ledger=ledger, owner_id=PI_OWNER).open_once()

    def _no_affect(request: dict[str, object], _call: int) -> dict[str, object]:
        anchor = request["capability_manifest"]["payload"]["anchor_short_tokens"][0]
        return {
            "status": "transition",
            "summary": "记下一条平静的私人印象，不动情绪。",
            "attended_source_refs": request["inner_life_snapshot"]["source_refs"],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "private_impression_transition",
                    "decision": "retain",
                    "predecessor_refs": [],
                    "source_refs": [anchor],
                    "reflection_summary": "先记在心里观察看看。",
                    "confidence_bp": 6_000,
                    "expiry_condition": "until_counter_evidence",
                }
            ],
        }

    model = _ReflectionAffectModel(_no_affect)
    runtime, _ = _private_impression_runtime_with_affect(ledger, issuer, model)
    result = await runtime.drain_one()
    assert result.work_status == "accepted"
    assert model.calls == 1
    proj = ledger.project()
    assert len(proj.affect_episodes) == 0
    assert len(proj.private_impressions) == 1
    assert ledger.rebuild() == proj

    # Also verify affect_settlement=None skips affect cleanly without failing
    _append_second_appraisal(ledger)
    await PrivateImpressionTriggerOpener(ledger=ledger, owner_id=PI_OWNER).open_once()

    def _with_affect(request: dict[str, object], _call: int) -> dict[str, object]:
        anchor = request["capability_manifest"]["payload"]["anchor_short_tokens"][0]
        return {
            "status": "transition",
            "summary": "带了 affect_transition 但未配置 settlement 时安静跳过。",
            "attended_source_refs": request["inner_life_snapshot"]["source_refs"],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "private_impression_transition",
                    "decision": "retain",
                    "predecessor_refs": [],
                    "source_refs": [anchor],
                    "reflection_summary": "还是留下一条印象。",
                    "confidence_bp": 6_200,
                    "expiry_condition": "until_counter_evidence",
                    "affect_transition": {
                        "operation": "open",
                        "component_targets": [
                            {"dimension": "anxiety", "target_intensity_bp": 3_400}
                        ],
                    },
                }
            ],
        }

    runtime_no_settlement, _ = _private_impression_runtime_with_affect(
        ledger, issuer, _ReflectionAffectModel(_with_affect), wire_affect=False
    )
    res2 = await runtime_no_settlement.drain_one()
    assert res2.work_status == "accepted"
    assert len(ledger.project().affect_episodes) == 0


@pytest.mark.asyncio
async def test_private_impression_reflection_rejects_invalid_affect_and_reselects() -> None:
    ledger, issuer = _ledger_with_active_appraisal_and_issuer()
    await PrivateImpressionTriggerOpener(ledger=ledger, owner_id=PI_OWNER).open_once()

    def _bad_then_good(request: dict[str, object], call_index: int) -> dict[str, object]:
        anchor = request["capability_manifest"]["payload"]["anchor_short_tokens"][0]
        if call_index == 1:
            # Illegal: below lower bound (500bp)
            affect = {
                "operation": "open",
                "component_targets": [
                    {"dimension": "hurt", "target_intensity_bp": 100}
                ],
            }
        else:
            affect = {
                "operation": "open",
                "component_targets": [
                    {"dimension": "hurt", "target_intensity_bp": 3_600}
                ],
            }
        return {
            "status": "transition",
            "summary": "修正情绪强度到合法下限以上。",
            "attended_source_refs": request["inner_life_snapshot"]["source_refs"],
            "decision": None,
            "recall_query": None,
            "proposals": [
                {
                    "proposal_type": "private_impression_transition",
                    "decision": "retain",
                    "predecessor_refs": [],
                    "source_refs": [anchor],
                    "reflection_summary": "越想越觉得心里不太舒服。",
                    "confidence_bp": 7_000,
                    "expiry_condition": "until_counter_evidence",
                    "affect_transition": affect,
                }
            ],
        }

    model = _ReflectionAffectModel(_bad_then_good)
    runtime, _ = _private_impression_runtime_with_affect(ledger, issuer, model)
    result = await runtime.drain_one()
    assert result.work_status == "accepted"
    assert model.calls == 2  # Rejected once, corrected on constrained reselection
    active_eps = [ep for ep in ledger.project().affect_episodes if ep.status == "active"]
    assert len(active_eps) == 1
    assert active_eps[0].components[0].intensity_bp == 3_600


# ---------------------------------------------------------------------------
# Symmetric 5:1 Warm-Cluster Reflection Salience (M7 / B08)
# ---------------------------------------------------------------------------


def test_homeostatic_tension_symmetric_5_to_1_warm_cluster_reflection_salience() -> None:
    base_time = datetime(2026, 8, 10, 20, 0, tzinfo=UTC)
    last_reflection = base_time - timedelta(hours=10)
    last_user_obs = base_time - timedelta(hours=3)
    rel = SimpleNamespace(
        subject_ref="user:geoff",
        stage="acquaintance",
        variables=SimpleNamespace(closeness_bp=800),
    )

    # Cold low-prior baseline: 0 new warm interactions, no positive affect
    cold_projection = SimpleNamespace(
        logical_time=base_time,
        relationship_states=(rel,),
        affect_episodes=(),
        threads=(),
        committed_world_event_refs=(),
    )
    cold = project_homeostatic_tension(
        cold_projection,
        subject_ref="user:geoff",
        logical_time=base_time,
        last_user_observation_at=last_user_obs,
        last_reflection_at=last_reflection,
    )

    # 5:1 warm-cluster projection: 5 recent micro-interactions + warm affect, 0 negative tension
    warm_obs_refs = tuple(
        SimpleNamespace(
            event_type="ObservationRecorded",
            logical_time=last_reflection + timedelta(hours=i + 1),
        )
        for i in range(5)
    )
    warm_ep = SimpleNamespace(
        status="active",
        components=(
            SimpleNamespace(
                dimension="warmth",
                intensity_bp=3_000,
                decay_anchor_intensity_bp=3_000,
                decay_anchor_at=last_user_obs,
                decay_not_before=last_user_obs,
                decay_profile=SimpleNamespace(half_life_seconds=14_400),
            ),
        ),
    )
    warm_projection = SimpleNamespace(
        logical_time=base_time,
        relationship_states=(rel,),
        affect_episodes=(warm_ep,),
        threads=(),
        committed_world_event_refs=warm_obs_refs,
    )
    warm = project_homeostatic_tension(
        warm_projection,
        subject_ref="user:geoff",
        logical_time=base_time,
        last_user_observation_at=last_user_obs,
        last_reflection_at=last_reflection,
    )

    assert warm.new_observations_since_last_reflection == 5
    assert warm.unresolved_tension == 0.0
    assert warm.warm_recall_weight == 1.0
    assert warm.affinity_momentum >= 0.45
    assert warm.rumination_salience > cold.rumination_salience
    assert warm.effective_min_interval_seconds(14_400, daily_calls=1) < (
        cold.effective_min_interval_seconds(14_400, daily_calls=1)
    )


# ---------------------------------------------------------------------------
# N03: Delivered Self-Expression Aftermath (B32 / B36 / S10)
# ---------------------------------------------------------------------------


class _Identities:
    def resolve(self, *, platform: str, platform_user_id: str) -> tuple[str, str]:
        return f"user:{platform_user_id}", f"user:{platform_user_id}"


class _Router:
    async def route(self, _request: RouteRequest) -> ModelRoute:
        return ModelRoute(tier="flash", reason_code="test", router_version="test.1")


class _ConfigurableReplyModel:
    def __init__(self, *, text: str = "你爱怎么想就怎么想吧。", high_stake_proposal: bool = False) -> None:
        self.text = text
        self.high_stake_proposal = high_stake_proposal
        self._counter = 0

    async def propose(self, request: ModelInput) -> ModelOutput:
        self._counter += 1
        suffix = f"{self._counter}"
        text = self.text
        payload_hash = "sha256:" + sha256(text.encode("utf-8")).hexdigest()
        proposal = MinimalProposal(
            proposal_id=f"proposal:aftermath-fixture:reply:{suffix}",
            trigger_ref=request.trigger_ref,
            evaluated_world_revision=request.evaluated_world_revision,
            evidence_refs=(),
            private_turn_state=(
                PrivateTurnState(
                    inner_state_summary="刚回完心里还有点沉。",
                    keep_impression=True,
                    stuck_with_me="这句说出去还是觉得有点冲。",
                )
                if self.high_stake_proposal
                else None
            ),
            proposed_changes=(
                TypedChange(
                    change_id=f"change:aftermath-fixture:expression:{suffix}",
                    kind="expression_plan_transition",
                    target_id=f"plan:aftermath-fixture:reply:{suffix}",
                    transition="accept",
                    payload=CanonicalTypedPayload.from_value(
                        payload_schema="expression_plan_transition.v1",
                        value={
                            "plan_id": f"plan:aftermath-fixture:reply:{suffix}",
                            "overall_intent": "reply",
                            "ordering_policy": "dependencies",
                            "terminal_policy": "settle",
                            "beat_drafts": [
                                {
                                    "beat_id": f"beat:aftermath-fixture:reply:{suffix}",
                                    "inline_text": text,
                                    "materialized_payload_ref": f"payload:aftermath-fixture:{suffix}",
                                    "payload_hash": payload_hash,
                                    "content_type": "text/plain",
                                    "dependency_beat_ids": [],
                                    "delay_window": None,
                                    "cancel_policy": "cancel-before-dispatch",
                                    "reconsider_policy": "reconsider-on-new-observation",
                                    "merge_policy": "never",
                                }
                            ],
                        },
                    ),
                ),
            ),
            action_intents=(
                ProposalActionIntent(
                    intent_id=f"intent:aftermath-fixture:reply:{suffix}",
                    kind="reply",
                    layer="external_action",
                    target="user:user.1",
                    payload_ref=f"payload:aftermath-fixture:{suffix}",
                    payload_hash=payload_hash,
                    causal_change_id=f"change:aftermath-fixture:expression:{suffix}",
                    beat_ref=f"beat:aftermath-fixture:reply:{suffix}",
                ),
            ),
            confidence=7_000,
            brief_rationale="Reply from fixture.",
            source_model_result="model-result:aftermath-fixture",
            response_text=text,
            stance="acknowledge_briefly",
        )
        return ModelOutput(
            model_id="test-reply",
            model_version="test.1",
            raw_proposal=proposal.model_dump(mode="json"),
            input_tokens=1,
            output_tokens=1,
        )

    async def recover(self, request: ModelInput, _failure: str) -> ModelOutput:
        return await self.propose(request)


class _QQTransport:
    provider = "platform:qq"

    def __init__(self, *, ledger: WorldLedger, message_id_prefix: str = "998877") -> None:
        self.sent: list[PlatformDispatchRequest] = []
        self._ledger = ledger
        self._prefix = message_id_prefix

    async def send(self, request: PlatformDispatchRequest) -> PlatformDispatchReceipt:
        self.sent.append(request)
        msg_id = f"{self._prefix}{len(self.sent)}"
        now = self._ledger.project().logical_time or NOW
        return PlatformDispatchReceipt(
            provider_receipt_id=f"provider-receipt:{len(self.sent)}",
            provider_ref=f"platform:message_id:{msg_id}:verified",
            status="delivered",
            received_at=now,
            raw_payload_hash="sha256:" + "b" * 64,
            idempotency_key=request.idempotency_key,
            request_fingerprint=request.fingerprint,
        )

    async def lookup(self, **_kwargs):  # type: ignore[no-untyped-def]
        return None


def _seed_event(event_type: str, payload: dict[str, object], suffix: str) -> WorldEvent:
    return WorldEvent.from_payload(
        schema_version="world-v2.1",
        event_id=f"event:aftermath-fixture:{suffix}",
        world_id=AFTERMATH_WORLD_ID,
        event_type=event_type,
        logical_time=NOW,
        created_at=NOW,
        actor="system:test",
        source="test",
        trace_id="trace:aftermath-fixture",
        causation_id="test",
        correlation_id="test",
        idempotency_key=f"aftermath-fixture:{suffix}",
        payload=payload,
    )


def _aftermath_world(*, high_stake_proposal: bool = False):
    issuer = AcceptedLedgerBatchIssuer()
    ledger = WorldLedger.in_memory(world_id=AFTERMATH_WORLD_ID, accepted_batch_issuer=issuer)
    account = BudgetAccount(
        account_id="account:aftermath:chat", category="chat", window_id="test", limit=100
    )
    ledger.commit(
        (
            _seed_event("WorldStarted", {}, "started"),
            _seed_event(
                "BudgetAccountConfigured",
                {"account": account.model_dump(mode="json")},
                "budget",
            ),
        ),
        expected_world_revision=0,
        expected_deliberation_revision=0,
    )
    capsules = context_capsule_compiler_from_ledger(ledger=ledger)
    reply_model = _ConfigurableReplyModel(high_stake_proposal=high_stake_proposal)
    transport = _QQTransport(ledger=ledger)
    runtime = WorldRuntime(
        world_id=AFTERMATH_WORLD_ID,
        ledger=ledger,
        pinned_turn=PinnedTurnCompiler(
            ledger=ledger,
            capsule_compiler=capsules,
            deliberation=Deliberation(
                router=_Router(), main_model=reply_model, quick_recovery=reply_model
            ),
            companion_actor_ref="agent:companion",
        ),
        inbound_state_owner="worker:aftermath:inbound-state",
        reply_policy=ReplyBudgetPolicy(
            account_id=account.account_id,
            amount_limit=10,
            actor="agent:companion",
            target="user:user.1",
            recovery_policy="effect_once",
        ),
        reply_recorder=MinimalReplyAtomicRecorder(batch_issuer=issuer),
        action_executor=PlatformActionExecutor(
            payloads=LedgerAuthorizedPayloadReader(ledger=ledger), transport=transport
        ),
        action_pump_owner="pump:aftermath",
    )
    return runtime, ledger, issuer


async def _deliver_one_reply(
    runtime: WorldRuntime,
    ledger: WorldLedger,
    *,
    message_id: str,
    text: str = "你刚那句话什么意思？",
) -> str:
    turn = WorldTurnRuntime(runtime=runtime, identities=_Identities())
    current = ledger.project().logical_time or NOW
    outcome = await turn.respond(
        InboundTurn(
            platform="test",
            platform_user_id="user.1",
            platform_message_id=message_id,
            text=text,
            observed_at=current,
            trace_id=f"trace:{message_id}",
        )
    )
    assert outcome.status == "action_authorized"
    delivery = await turn.drain_actions_once()
    assert delivery is not None and delivery.status == "settled"
    receipt_refs = [
        ref
        for ref in ledger.project().committed_world_event_refs
        if ref.event_type == "ExecutionReceiptRecorded"
    ]
    return receipt_refs[-1].event_id


async def _advance_clock(
    runtime: WorldRuntime, ledger: WorldLedger, *, seconds: int, tick_id: str
) -> None:
    current = ledger.project().logical_time or NOW
    await runtime.advance(
        ClockObservation(
            schema_version="world-v2.1",
            tick_id=tick_id,
            world_id=AFTERMATH_WORLD_ID,
            logical_time=current + timedelta(seconds=seconds),
            created_at=current + timedelta(seconds=seconds),
            trace_id=f"trace:{tick_id}",
            causation_id=f"scheduler:{tick_id}",
            correlation_id=f"scheduler:{tick_id}",
            logical_time_from=current,
            logical_time_to=current + timedelta(seconds=seconds),
            reason="scheduled_tick",
        )
    )


def _with_high_affect_projection(projection, *, intensity_bp: int = 4_200, dimension: str = "hurt"):
    now = projection.logical_time
    fake_ep = SimpleNamespace(
        status="active",
        components=(
            SimpleNamespace(
                dimension=dimension,
                intensity_bp=intensity_bp,
                decay_anchor_intensity_bp=intensity_bp,
                decay_anchor_at=now,
                decay_not_before=now,
                decay_profile=SimpleNamespace(half_life_seconds=14_400),
            ),
        ),
    )
    return projection.model_copy(update={"affect_episodes": (fake_ep,)})


@pytest.mark.asyncio
async def test_self_expression_aftermath_window_recall_and_low_stake_gating() -> None:
    runtime, ledger, _issuer = _aftermath_world(high_stake_proposal=False)
    receipt_ref = await _deliver_one_reply(runtime, ledger, message_id="msg:1")

    # 1. Low-stake reply at T+45s MUST NOT open (even with harsh words — zero prose scanning!)
    await _advance_clock(runtime, ledger, seconds=45, tick_id="tick:45s")
    assert self_expression_aftermath_opportunity(ledger.project()) is None

    # 2. High-stake active affect at T+45s opens AND reports recall_window_open=True (<120s)
    high_proj = _with_high_affect_projection(ledger.project(), intensity_bp=4_200)
    opp = self_expression_aftermath_opportunity(high_proj, actor_ref="agent:companion")
    assert opp is not None
    assert opp.source_evidence_ref == receipt_ref
    assert opp.trigger_id == self_expression_aftermath_trigger_identity(
        AFTERMATH_WORLD_ID, receipt_ref
    )
    assert opp.elapsed_seconds == 45
    assert opp.recall_window_open is True
    assert opp.recallable_message_id == "9988771"
    assert "active_high_intensity_affect" in opp.high_stake_reasons

    obs = self_expression_aftermath_observation(
        high_proj, anchor_event_ref=receipt_ref, actor_ref="agent:companion"
    )
    assert obs["status"] == "available"
    assert obs["recall_window_open"] is True
    assert obs["recall_window_remaining_seconds"] == 75
    assert obs["recallable_message_id"] == "9988771"
    assert obs["sent_messages"] == ["你爱怎么想就怎么想吧。"]
    assert obs["counterpart_replied_since_delivery"] is False
    assert "no_change" in str(obs["instruction"])

    # 3. Too early (<25s) must return None
    assert (
        self_expression_aftermath_opportunity(
            high_proj, actor_ref="agent:companion", min_delay_seconds=60
        )
        is None
    )

    # 4. At T+180s (past 120s QQ recall window, still inside 600s): open with recall_window_open=False
    await _advance_clock(runtime, ledger, seconds=135, tick_id="tick:180s")
    high_proj_180 = _with_high_affect_projection(ledger.project(), intensity_bp=4_200)
    opp_180 = self_expression_aftermath_opportunity(high_proj_180, actor_ref="agent:companion")
    assert opp_180 is not None
    assert opp_180.elapsed_seconds == 180
    assert opp_180.recall_window_open is False
    assert opp_180.recallable_message_id is None

    # 5. At T+650s (> 600s max window): returns None
    await _advance_clock(runtime, ledger, seconds=470, tick_id="tick:650s")
    high_proj_650 = _with_high_affect_projection(ledger.project(), intensity_bp=4_200)
    assert self_expression_aftermath_opportunity(high_proj_650, actor_ref="agent:companion") is None


@pytest.mark.asyncio
async def test_self_expression_aftermath_eligible_via_conflict_thread_or_high_stake_audit() -> None:
    # (b) Active open conflict/repair/misunderstanding thread
    runtime, ledger, _issuer = _aftermath_world(high_stake_proposal=False)
    await _deliver_one_reply(runtime, ledger, message_id="msg:thread")
    await _advance_clock(runtime, ledger, seconds=40, tick_id="tick:thread:40s")
    conflict_thread = SimpleNamespace(
        values=SimpleNamespace(status="open", kind="conflict")
    )
    proj_with_thread = ledger.project().model_copy(update={"threads": (conflict_thread,)})
    opp_thread = self_expression_aftermath_opportunity(
        proj_with_thread, actor_ref="agent:companion"
    )
    assert opp_thread is not None
    assert "active_conflict_or_repair_thread" in opp_thread.high_stake_reasons

    # (c) Originating proposal audit carries high-stake marker (keep_impression=True)
    runtime2, ledger2, _issuer2 = _aftermath_world(high_stake_proposal=True)
    await _deliver_one_reply(runtime2, ledger2, message_id="msg:audit")
    await _advance_clock(runtime2, ledger2, seconds=40, tick_id="tick:audit:40s")
    opp_audit = self_expression_aftermath_opportunity(
        ledger2.project(), actor_ref="agent:companion"
    )
    assert opp_audit is not None
    assert "originating_proposal_high_stake" in opp_audit.high_stake_reasons


@pytest.mark.asyncio
async def test_self_expression_aftermath_cancels_when_counterpart_replies() -> None:
    runtime, ledger, issuer = _aftermath_world(high_stake_proposal=True)
    receipt_ref = await _deliver_one_reply(runtime, ledger, message_id="msg:1")
    await _advance_clock(runtime, ledger, seconds=40, tick_id="tick:40s")

    opener = SelfExpressionAftermathTriggerOpener(
        ledger=ledger,
        owner_id="worker:world-stimulus",
        actor_ref="agent:companion",
        target="user:user.1",
    )
    opened_id = await opener.open_once()
    assert opened_id == self_expression_aftermath_trigger_identity(
        AFTERMATH_WORLD_ID, receipt_ref
    )

    # Counterpart replies BEFORE world_stimulus drains the aftermath trigger
    await _advance_clock(runtime, ledger, seconds=10, tick_id="tick:50s")
    turn = WorldTurnRuntime(runtime=runtime, identities=_Identities())
    await turn.respond(
        InboundTurn(
            platform="test",
            platform_user_id="user.1",
            platform_message_id="msg:2",
            text="好吧，我刚才也有点冲。",
            observed_at=ledger.project().logical_time,
            trace_id="trace:msg:2",
        )
    )
    # New opportunity check immediately suppresses stale aftermath
    assert self_expression_aftermath_opportunity(ledger.project(), actor_ref="agent:companion") is None

    # Existing opened aftermath trigger expires cleanly without calling the model
    class _NeverCalledModel:
        model = "deepseek-v4-flash"
        calls = 0

        async def complete(self, *_args, **_kwargs):
            self.calls += 1
            raise AssertionError("stale aftermath must not invoke model after counterpart reply")

    ws_model = _NeverCalledModel()
    ws_runtime = _world_stimulus_runtime_for_aftermath(
        ledger=ledger, issuer=issuer, model=ws_model
    )
    res = await ws_runtime.drain_one()
    assert res.work_status == "expired"
    assert ws_model.calls == 0


@pytest.mark.asyncio
async def test_self_expression_aftermath_once_per_plan_cooldown_and_anti_self_loop() -> None:
    runtime, ledger, issuer = _aftermath_world(high_stake_proposal=True)
    receipt_1 = await _deliver_one_reply(runtime, ledger, message_id="msg:loop:1")
    await _advance_clock(runtime, ledger, seconds=40, tick_id="tick:loop:40s")

    opener = SelfExpressionAftermathTriggerOpener(
        ledger=ledger,
        owner_id="worker:world-stimulus",
        actor_ref="agent:companion",
        target="user:user.1",
    )
    first_id = await opener.open_once()
    assert first_id == self_expression_aftermath_trigger_identity(
        AFTERMATH_WORLD_ID, receipt_1
    )
    # 1. Strictly once per expression plan/receipt
    assert await opener.open_once() is None

    # Drain first aftermath so it becomes terminal (producing an appraisal)
    ws_model = _AftermathWorldStimulusModel(decision="activate")
    ws_runtime = _world_stimulus_runtime_for_aftermath(
        ledger=ledger, issuer=issuer, model=ws_model
    )
    drain1 = await ws_runtime.drain_one()
    assert drain1.work_status == "accepted"
    assert ws_model.calls == 1

    # 2. Per-target 30m cooldown blocks a second aftermath 10 minutes later
    await _advance_clock(runtime, ledger, seconds=600, tick_id="tick:loop:10m")
    await _deliver_one_reply(runtime, ledger, message_id="msg:loop:2")
    await _advance_clock(runtime, ledger, seconds=40, tick_id="tick:loop:10m40s")
    assert await opener.open_once() is None

    # 3. Past 30m cooldown (total > 1800s since first aftermath): eligible again
    await _advance_clock(runtime, ledger, seconds=1_300, tick_id="tick:loop:32m")
    receipt_3 = await _deliver_one_reply(runtime, ledger, message_id="msg:loop:3")
    await _advance_clock(runtime, ledger, seconds=40, tick_id="tick:loop:32m40s")

    # 4. Hard Anti-Self-Loop: if the action carries aftermath causation/correlation marker, BLOCKED!
    proj_loop_marker = ledger.project()
    loop_actions = tuple(
        action.model_copy(
            update={"causation_id": "event:self-expression-aftermath:followup"}
        )
        if action.action_id == proj_loop_marker.execution_receipts[-1].action_id
        else action
        for action in proj_loop_marker.actions
    )
    assert (
        self_expression_aftermath_opportunity(
            proj_loop_marker.model_copy(update={"actions": loop_actions}),
            actor_ref="agent:companion",
        )
        is None
    )

    # 5. Hard Anti-Self-Loop: if the action's causation traces to an appraisal accepted by prior aftermath, BLOCKED!
    aftermath_appraisal = next(
        a for a in proj_loop_marker.appraisals if a.evidence_refs[0].ref_id == receipt_1
    )
    lineage_actions = tuple(
        action.model_copy(
            update={"causation_id": aftermath_appraisal.origin.accepted_event_ref}
        )
        if action.action_id == proj_loop_marker.execution_receipts[-1].action_id
        else action
        for action in proj_loop_marker.actions
    )
    assert (
        self_expression_aftermath_opportunity(
            proj_loop_marker.model_copy(update={"actions": lineage_actions}),
            actor_ref="agent:companion",
        )
        is None
    )

    # Legitimate non-aftermath reply after 30m cooldown succeeds cleanly!
    second_id = await opener.open_once()
    assert second_id == self_expression_aftermath_trigger_identity(
        AFTERMATH_WORLD_ID, receipt_3
    )


class _AftermathWorldStimulusModel:
    model = "deepseek-v4-flash"
    supports_required_tool_choice = True

    def __init__(self, *, decision: str = "activate") -> None:
        self.decision = decision
        self.calls = 0
        self.seen_observations: list[dict[str, object]] = []

    async def complete_json(self, messages, *, temperature: float = 0.2, tools=None, tool_choice=None) -> str:  # type: ignore[no-untyped-def]
        del tools, tool_choice
        return await self.complete(messages, temperature=temperature)

    async def complete(self, messages, *, temperature: float = 0.2) -> str:  # type: ignore[no-untyped-def]
        del temperature
        self.calls += 1
        request = json.loads(messages[-1]["content"])
        manifest_payload = request["capability_manifest"]["payload"]
        if "self_expression_aftermath_observation" in manifest_payload:
            self.seen_observations.append(
                manifest_payload["self_expression_aftermath_observation"]
            )
        considered_at = datetime.fromisoformat(manifest_payload["considered_at"])
        source_refs = request["inner_life_snapshot"]["source_refs"]
        if self.decision == "no_change":
            proposal = {
                "proposal_type": "world_stimulus_appraisal_result",
                "decision": "no_change",
                "brief_rationale": "刚才那句没觉得有啥不妥。",
                "behavior_tendency": "照常等着。",
                "stance": "无波动",
                "display_strategy": "不额外动作",
                "confidence": 6_000,
                "meaning_candidates": None,
                "attribution": None,
                "severity": None,
                "expiry": None,
                "affect_transition": None,
                "relationship_signal": None,
                "aspiration_transition": None,
                "experience_transition": None,
            }
            status = "no_change"
        else:
            proposal = {
                "proposal_type": "world_stimulus_appraisal_result",
                "decision": "activate",
                "brief_rationale": "刚发出去就有点后悔，那句话说得太冲了。",
                "behavior_tendency": "有点想趁两分钟内撤回或者补一句软话",
                "stance": "嘴硬完又有点懊恼",
                "display_strategy": "心里犯嘀咕，视情况补台阶",
                "confidence": 7_800,
                "meaning_candidates": [
                    {"meaning": "刚才那句话说重了，对方看了可能会不舒服", "confidence": 7_800}
                ],
                "attribution": "companion",
                "severity": 4_500,
                "expiry": (considered_at + timedelta(hours=2)).isoformat(),
                "affect_transition": {
                    "operation": "open",
                    "component_targets": [
                        {"dimension": "anxiety", "target_intensity_bp": 4_100}
                    ],
                },
                "relationship_signal": None,
                "aspiration_transition": None,
                "experience_transition": None,
            }
            status = "transition"
        return json.dumps(
            {
                "status": status,
                "summary": "刚发完那句回过神来有点懊恼。",
                "attended_source_refs": source_refs,
                "decision": None,
                "recall_query": None,
                "proposals": [proposal],
            },
            ensure_ascii=False,
        )


def _world_stimulus_runtime_for_aftermath(
    *,
    ledger: WorldLedger,
    issuer: AcceptedLedgerBatchIssuer,
    model: object,
) -> CharacterInteriorWorldStimulusRuntime:
    class _WsProjectionPort:
        async def project(self, *, subject):  # type: ignore[no-untyped-def]
            return {
                "world_id": subject.world_id,
                "actor_ref": subject.actor_ref,
                "cursor": subject.cursor,
                "logical_time": subject.logical_time,
                "situation": {
                    "availability": "available",
                    "content": {"current_activity": "刚发完消息"},
                    "source_refs": subject.source_refs,
                },
                "continuity": {
                    "availability": "available",
                    "content": {"emotional_continuity": "心里还有点起伏"},
                    "source_refs": subject.source_refs,
                },
                "facets": {
                    name: {
                        "availability": "available",
                        "content": {"summary": name},
                        "source_refs": subject.source_refs,
                    }
                    for name in FACET_NAMES
                },
            }

    authority = _DeferredInteriorAuthority()
    interior = CharacterInterior(
        projection=_WsProjectionPort(),
        role=StructuredCharacterRoleFaculty(model=model, model_id=model.model),
        authority=authority,
    )
    authority.bind(
        (
            _WorldStimulusInteriorAuthorityHandler(
                ledger=ledger,
                owner_id="worker:world-stimulus",
            ),
        )
    )
    emotion_worker = ImmediateEmotionProposalWorker(
        appraisal_worker=AppraisalProposalWorker(
            compiler=AppraisalProposalCompiler(
                ledger=ledger,
                world_appraisal_subject_ref="agent:companion",
            ),
            acceptance=AppraisalAcceptanceRuntime(ledger=ledger, batch_issuer=issuer),
            actor="worker:world-stimulus",
        ),
        affect_compiler=AffectProposalCompiler(ledger=ledger),
        affect_acceptance=AffectAcceptanceRuntime(ledger=ledger, batch_issuer=issuer),
        actor="worker:world-stimulus",
    )
    relationship_settlement = _WorldStimulusRelationshipSignalSettlement(
        ledger=ledger,
        compiler=RelationshipProposalCompiler(ledger=ledger),
        acceptance=RelationshipAcceptanceRuntime(ledger=ledger, batch_issuer=issuer),
        owner_id="worker:world-stimulus",
    )
    return CharacterInteriorWorldStimulusRuntime(
        ledger=ledger,
        character_interior=interior,
        emotion_worker=emotion_worker,
        owner_id="worker:world-stimulus",
        companion_actor_ref="agent:companion",
        relationship_settlement=relationship_settlement,
    )


@pytest.mark.asyncio
async def test_self_expression_aftermath_end_to_end_world_stimulus_and_silence_coexistence() -> None:
    runtime, ledger, issuer = _aftermath_world(high_stake_proposal=True)
    receipt_ref = await _deliver_one_reply(runtime, ledger, message_id="msg:e2e:1")
    await _advance_clock(runtime, ledger, seconds=40, tick_id="tick:e2e:40s")

    # 1. Open and drain self_expression_aftermath inside 120s recall window
    aftermath_opener = SelfExpressionAftermathTriggerOpener(
        ledger=ledger,
        owner_id="worker:world-stimulus",
        actor_ref="agent:companion",
        target="user:user.1",
    )
    aftermath_trigger_id = await aftermath_opener.open_once()
    assert aftermath_trigger_id is not None

    ws_model = _AftermathWorldStimulusModel(decision="activate")
    ws_runtime = _world_stimulus_runtime_for_aftermath(
        ledger=ledger, issuer=issuer, model=ws_model
    )
    res_aftermath = await ws_runtime.drain_one()
    assert res_aftermath.work_status == "accepted"
    assert ws_model.calls == 1
    assert len(ws_model.seen_observations) == 1
    seen = ws_model.seen_observations[0]
    assert seen["recall_window_open"] is True
    assert seen["recallable_message_id"] == "9988771"
    assert seen["sent_messages"] == ["你爱怎么想就怎么想吧。"]

    proj_aftermath = ledger.project()
    assert any(
        a.evidence_refs[0].ref_id == receipt_ref
        and any("说重了" in h.meaning for h in a.hypotheses)
        for a in proj_aftermath.appraisals
    )
    assert any(
        ep.status == "active"
        and any(c.dimension == "anxiety" and c.intensity_bp == 4_100 for c in ep.components)
        for ep in proj_aftermath.affect_episodes
    )
    assert ledger.rebuild() == proj_aftermath

    # 2. Verify silence_appraisal STILL opens and drains independently 2h later on the SAME receipt!
    await _advance_clock(runtime, ledger, seconds=7_200, tick_id="tick:e2e:2h")
    silence_opener = SilenceAppraisalTriggerOpener(
        ledger=ledger,
        owner_id="worker:world-stimulus",
        idle_seconds_threshold=3_600,
        actor_ref="agent:companion",
        target="user:user.1",
    )
    silence_trigger_id = await silence_opener.open_once()
    assert silence_trigger_id is not None
    assert silence_trigger_id != aftermath_trigger_id

    res_silence = await ws_runtime.drain_one()
    assert res_silence.work_status == "accepted"
    assert ws_model.calls == 2
    assert ledger.rebuild() == ledger.project()


@pytest.mark.asyncio
async def test_private_impression_reflection_affect_sqlite_cold_replay(tmp_path) -> None:
    from companion_daemon.world_v2.sqlite_ledger import SQLiteWorldLedger

    db_path = tmp_path / "wave_a3_reflection_affect.sqlite"
    issuer = AcceptedLedgerBatchIssuer()
    ledger = SQLiteWorldLedger(path=db_path, world_id=PI_WORLD_ID, accepted_batch_issuer=issuer)
    try:
        commit(ledger, [event("world-start", "WorldStarted", {})])
        ledger, trigger, evidence = prepare_claimed_interaction(ledger)
        payload = appraisal_payload(ledger, trigger, evidence)
        record_appraisal_proposal(ledger, trigger, evidence, payload)
        commit(ledger, appraisal_authorized_batch(trigger, payload))
        await PrivateImpressionTriggerOpener(ledger=ledger, owner_id=PI_OWNER).open_once()

        def _open_anger(request: dict[str, object], _call: int) -> dict[str, object]:
            anchor = request["capability_manifest"]["payload"]["anchor_short_tokens"][0]
            return {
                "status": "transition",
                "summary": "在 SQLite 持久化路径里同步结算情绪。",
                "attended_source_refs": request["inner_life_snapshot"]["source_refs"],
                "decision": None,
                "recall_query": None,
                "proposals": [
                    {
                        "proposal_type": "private_impression_transition",
                        "decision": "retain",
                        "predecessor_refs": [],
                        "source_refs": [anchor],
                        "reflection_summary": "越想越觉得他刚才那句太敷衍。",
                        "confidence_bp": 7_600,
                        "expiry_condition": "until_counter_evidence",
                        "affect_transition": {
                            "operation": "open",
                            "component_targets": [
                                {"dimension": "anger", "target_intensity_bp": 4_400}
                            ],
                        },
                    }
                ],
            }

        runtime, _ = _private_impression_runtime_with_affect(
            ledger, issuer, _ReflectionAffectModel(_open_anger)
        )
        res = await runtime.drain_one()
        assert res.work_status == "accepted"
        expected = ledger.project()
        assert any(
            ep.status == "active"
            and any(c.dimension == "anger" and c.intensity_bp == 4_400 for c in ep.components)
            for ep in expected.affect_episodes
        )
    finally:
        ledger.close()

    reopened = SQLiteWorldLedger(path=db_path, world_id=PI_WORLD_ID)
    try:
        rebuilt = reopened.rebuild()
        assert rebuilt == reopened.project()
        assert any(
            ep.status == "active"
            and any(c.dimension == "anger" and c.intensity_bp == 4_400 for c in ep.components)
            for ep in rebuilt.affect_episodes
        )
    finally:
        reopened.close()


@pytest.mark.asyncio
async def test_self_expression_aftermath_character_may_freely_choose_no_change() -> None:
    runtime, ledger, issuer = _aftermath_world(high_stake_proposal=True)
    await _deliver_one_reply(runtime, ledger, message_id="msg:nochange:1")
    await _advance_clock(runtime, ledger, seconds=45, tick_id="tick:nochange:45s")

    opener = SelfExpressionAftermathTriggerOpener(
        ledger=ledger,
        owner_id="worker:world-stimulus",
        actor_ref="agent:companion",
        target="user:user.1",
    )
    assert await opener.open_once() is not None

    ws_model = _AftermathWorldStimulusModel(decision="no_change")
    ws_runtime = _world_stimulus_runtime_for_aftermath(
        ledger=ledger, issuer=issuer, model=ws_model
    )
    res = await ws_runtime.drain_one()
    assert res.work_status == "no_change"
    assert ws_model.calls == 1
    proj = ledger.project()
    assert len(proj.appraisals) == 0
    assert len(proj.affect_episodes) == 0
    assert ledger.rebuild() == proj

