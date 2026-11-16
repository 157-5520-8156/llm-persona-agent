from __future__ import annotations
import asyncio
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
from pathlib import Path
from typing import Literal
from companion_daemon.llm import FakeCompanionModel
from .activity_plan_runtime import ActivityPlanCommand
from .character_interior.production import compose_fixture_character_interior
from .deliberation import ModelRoute, RouteRequest
from .platform_action_executor import PlatformDispatchReceipt, PlatformDispatchRequest
from .present_prompt import affect_material_entries
from .shared_string_view import CONTRACT as SHARED_STRING_VIEW_CONTRACT, unpack_shared_strings
from .production_turn_application import (
    WorldV2TurnApplicationConfig,
    build_sqlite_world_v2_turn_application,
)
from .recall_runtime import install_trace_authority_key
from .occurrence_content_coordinator import (
    OccurrenceContentCommitRequest,
    OutcomeCandidateContent,
)
from .replay_evaluator import ReplayEvaluator
from .room_projection import RoomProjectionMaterializer
from .scenario_corpus import (
    SCENARIO_CORPUS_VERSION,
    TEST_ECONOMY_PROFILE_VERSION,
    ScenarioCase,
    ScenarioFault,
    verify_frozen_scenario_corpus,
)
from .simulator_adapters import SimulatorIdentityResolver
from .schemas import (
    DueWindow,
    EvidenceRef,
    LedgerProjection,
    OutcomeObservation,
    WorldOccurrenceProjection,
)
class ScenarioVerificationError(AssertionError):
    """A frozen scenario did not exercise its declared authority predicates."""
FROZEN_OFFLINE_SUITE_BASELINE_VERSION = "world-v2-offline-mechanism-baseline.120"
FROZEN_OFFLINE_SUITE_MANIFEST_HASH = "854a4f1bd3ee2e0e7936b6625b3a05e5ef9c27897db8719080b2db9e46d29719"
class _FixedScenarioRouter:
    async def route(self, _request: RouteRequest) -> ModelRoute:
        return ModelRoute(
            tier="flash",
            reason_code="phase8_fixed_fake_route",
            router_version="world-v2-scenario-runner.1",
        )
class _FixedScenarioTransport:
    provider = "scenario:fixed-provider"
    def __init__(self, *, received_at: datetime, fault: ScenarioFault) -> None:
        self._received_at = received_at
        self._fault = fault
        self._receipts: dict[str, PlatformDispatchReceipt] = {}
        self.bodies: list[str] = []
    async def send(self, request: PlatformDispatchRequest) -> PlatformDispatchReceipt:
        existing = self._receipts.get(request.idempotency_key)
        if existing is not None:
            return existing
        status: Literal["delivered", "failed", "unknown"] = (
            "failed"
            if self._fault == "provider_failed"
            else "unknown"
            if self._fault == "provider_unknown"
            else "delivered"
        )
        identity = hashlib.sha256(request.fingerprint.encode("utf-8")).hexdigest()
        receipt = PlatformDispatchReceipt(
            provider_receipt_id=f"receipt:scenario:{identity}",
            provider_ref=f"message:scenario:{identity}",
            status=status,
            error_class=(
                "simulated_provider_timeout"
                if status == "failed"
                else "simulated_provider_unknown"
                if status == "unknown"
                else None
            ),
            received_at=self._received_at,
            raw_payload_hash="sha256:" + hashlib.sha256(request.body.encode("utf-8")).hexdigest(),
            idempotency_key=request.idempotency_key,
            request_fingerprint=request.fingerprint,
        )
        self._receipts[request.idempotency_key] = receipt
        self.bodies.append(request.body)
        return receipt
    async def lookup(
        self, *, idempotency_key: str, request_fingerprint: str
    ) -> PlatformDispatchReceipt | None:
        receipt = self._receipts.get(idempotency_key)
        if receipt is not None and receipt.request_fingerprint != request_fingerprint:
            raise ScenarioVerificationError("provider lookup fingerprint mismatch")
        return receipt
class _FixedCharacterInteriorScenarioModel(FakeCompanionModel):
    model = "fixture-character-author"
    supports_required_tool_choice = True
    def __init__(self) -> None:
        super().__init__()
        self.outcome_selection_calls = 0
        self.world_stimulus_calls = 0
        self.world_stimulus_requests: list[list[dict[str, str]]] = []
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
    ) -> str:
        try:
            request = json.loads(messages[-1]["content"])
            inner_turn = request["inner_turn"]
        except (IndexError, KeyError, TypeError, json.JSONDecodeError):
            return await super().complete(messages, temperature=temperature)
        if not isinstance(inner_turn, dict):
            return await super().complete(messages, temperature=temperature)
        if inner_turn.get("purpose") == "outcome_selection":
            self.outcome_selection_calls += 1
            capability = request["capability_manifest"]
            source_ref = capability["source_refs"][0]
            selected = capability["payload"]["offered_tokens"][0]
            return json.dumps(
                {
                    "status": "decision",
                    "summary": "这个已经发生的结果现在成了我生活的一部分。",
                    "attended_source_refs": [source_ref],
                    "decision": {
                        "source_refs": [source_ref],
                        "payload": {
                            "selected_token": selected,
                            "adopt_proposed_life_direction": False,
                            "character_life_direction": None,
                        },
                    },
                    "recall_query": None,
                    "proposals": [],
                },
                ensure_ascii=False,
            )
        if inner_turn.get("purpose") != "world_stimulus_appraisal":
            return await super().complete(messages, temperature=temperature)
        self.world_stimulus_calls += 1
        self.world_stimulus_requests.append(messages)
        capability = request["capability_manifest"]
        source_ref = capability["source_refs"][0]
        bounds = capability["payload"]["affect_target_lower_bounds"]["bounds"]
        warmth = next(
            item
            for item in bounds
            if isinstance(item, dict) and item.get("dimension") == "warmth"
        )
        minimum = warmth["minimum_target_intensity_bp"]
        if isinstance(minimum, bool) or not isinstance(minimum, int):
            raise ScenarioVerificationError("fixture Affect bound is not an integer")
        target = max(minimum, 3_300)
        return json.dumps(
            {
                "status": "transition",
                "summary": "这件已经发生的事让我心里有了一点踏实和暖意。",
                "attended_source_refs": [source_ref],
                "decision": None,
                "recall_query": None,
                "proposals": [
                    {
                        "proposal_type": "world_stimulus_appraisal_result",
                        "decision": "activate",
                        "brief_rationale": (
                            "The settled private occurrence feels like bounded goal progress."
                        ),
                        "behavior_tendency": "quietly_take_it_in",
                        "stance": "privately_warm",
                        "display_strategy": "withhold",
                        "confidence": 7_100,
                        "meaning_candidates": [
                            {"meaning": "goal_progress", "confidence": 7_000},
                            {"meaning": "care", "confidence": 3_000},
                        ],
                        "attribution": "situation",
                        "severity": 4_300,
                        "expiry": None,
                        "affect_transition": {
                            "operation": "open",
                            "component_targets": [
                                {
                                    "dimension": "warmth",
                                    "target_intensity_bp": target,
                                }
                            ],
                        },
                        "relationship_signal": None,
                    }
                ],
            },
            ensure_ascii=False,
        )
    async def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        tools: object | None = None,
        tool_choice: object | None = None,
    ) -> str:
        if tools is not None:
            request = json.loads(messages[-1]["content"])
            purpose = request.get("inner_turn", {}).get("purpose")
            expected_tool = {
                "world_stimulus_appraisal": (
                    "character_role_world_stimulus_appraisal_v8"
                ),
                "outcome_selection": "character_role_outcome_selection_v1",
                "expression_reconsideration": (
                    "character_role_expression_reconsideration_v1"
                ),
            }.get(purpose)
            if tool_choice != {
                "type": "function",
                "function": {"name": expected_tool},
            }:
                raise ScenarioVerificationError(
                    "scenario fixture received an unexpected required-tool choice"
                )
        return await self.complete(messages, temperature=temperature)
class _FixedDelayedExpressionModel:
    supports_required_tool_choice = True
    def __init__(self, *, scenario_turn_id: str) -> None:
        self._scenario_turn_id = scenario_turn_id
        self.calls: list[list[dict[str, str]]] = []
        self._inbound_calls = 0
    async def complete(self, messages: list[dict[str, str]], *, temperature: float = 0.8) -> str:
        del temperature
        self.calls.append(messages)
        payload = json.loads(messages[-1]["content"])
        inner_turn = payload.get("inner_turn")
        if isinstance(inner_turn, dict):
            if inner_turn.get("purpose") != "expression_reconsideration":
                raise ScenarioVerificationError(
                    "delayed expression fixture received an unexpected Interior purpose"
                )
            source_refs = payload["capability_manifest"]["source_refs"]
            return json.dumps(
                {
                    "status": "decision",
                    "summary": "新消息来了，但刚才想说的两句仍然值得接着说完。",
                    "attended_source_refs": source_refs,
                    "decision": {
                        "source_refs": source_refs,
                        "payload": {"disposition": "continue"},
                    },
                    "recall_query": None,
                    "proposals": [],
                },
                ensure_ascii=False,
            )
        self._inbound_calls += 1
        delayed = self._inbound_calls == 1
        expression = {
            "private_turn_state": {
                "inner_state_summary": (
                    "这句话让我想认真接住，但我更想等手头这一点结束后再完整说。"
                    if delayed
                    else "对方回来了，我还记得前一轮，也想先回应这条新消息。"
                ),
                "attended_source_refs": [],
            },
            "timing_choice": "later" if delayed else "now",
            "beats": (
                [
                    {"modality": "text", "text": "我想了想这句话。"},
                    {
                        "modality": "text",
                        "text": "等我把手头这点收完，再认真回到刚刚的话。",
                    },
                ]
                if delayed
                else [
                    {
                        "modality": "text",
                        "text": "我记得。刚才没立刻接，是想等自己能认真说的时候。",
                    }
                ]
            ),
            "cadence": "conversational",
            "stance": "paced" if delayed else "acknowledge_briefly",
            "brief_rationale": (
                "I want to answer both parts after a short real delay."
                if delayed
                else "The new message deserves an immediate acknowledgement."
            ),
            "confidence": 7_800 if delayed else 6_100,
            "world_claims": [],
        }
        if delayed:
            expression.update({"delay_seconds": 120, "expires_after_seconds": 600})
        return json.dumps(
            {
                "appraisal_draft": {
                    "appraise": False,
                    "brief_rationale": "The fixture leaves this as an ordinary interaction.",
                    "behavior_tendency": "stay_present",
                    "stance": "paced",
                    "display_strategy": "natural",
                    "confidence": 3_000,
                },
                "expression_draft": expression,
            },
            ensure_ascii=False,
        )
    async def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.8,
        tools: object | None = None,
        tool_choice: object | None = None,
    ) -> str:
        if tools is not None:
            payload = json.loads(messages[-1]["content"])
            purpose = payload.get("inner_turn", {}).get("purpose")
            expected_tool = "character_role_expression_reconsideration_v1"
            if purpose != "expression_reconsideration" or tool_choice != {
                "type": "function",
                "function": {"name": expected_tool},
            }:
                raise ScenarioVerificationError(
                    "delayed expression fixture received an unexpected required-tool choice"
                )
        return await self.complete(messages, temperature=temperature)
@dataclass(frozen=True, slots=True)
class ScenarioRunResult:
    scenario_turn_id: str
    scenario_family: str
    emotional_gold: bool
    fault: ScenarioFault
    world_id: str
    output_hash: str | None
    event_types: tuple[str, ...]
    terminal_action_states: tuple[str, ...]
    replay_hash: str
    replay_passed: bool
    model_calls: int
    observation_count: int
    trigger_kinds: tuple[str, ...]
    room_view_hash: str
    restarted_after_seed: bool
    background_work_statuses: tuple[str, ...]
    background_model_calls: int
    verification_errors: tuple[str, ...]
    @property
    def passed(self) -> bool:
        return not self.verification_errors
    def manifest_row(self) -> dict[str, object]:
        return {
            "scenario_turn_id": self.scenario_turn_id,
            "scenario_family": self.scenario_family,
            "emotional_gold": self.emotional_gold,
            "fault": self.fault,
            "world_id": self.world_id,
            "output_hash": self.output_hash,
            "event_types": self.event_types,
            "terminal_action_states": self.terminal_action_states,
            "replay_hash": self.replay_hash,
            "replay_passed": self.replay_passed,
            "model_calls": self.model_calls,
            "observation_count": self.observation_count,
            "trigger_kinds": self.trigger_kinds,
            "room_view_hash": self.room_view_hash,
            "restarted_after_seed": self.restarted_after_seed,
            "background_work_statuses": self.background_work_statuses,
            "background_model_calls": self.background_model_calls,
            "verification_errors": self.verification_errors,
        }
@dataclass(frozen=True, slots=True)
class ScenarioSuiteResult:
    corpus_version: str
    economy_profile_version: str
    mechanism_baseline_version: str
    runs: tuple[ScenarioRunResult, ...]
    @property
    def passed(self) -> bool:
        return all(item.passed for item in self.runs)
    @property
    def manifest_hash(self) -> str:
        payload = {
            "corpus_version": self.corpus_version,
            "economy_profile_version": self.economy_profile_version,
            "mechanism_baseline_version": self.mechanism_baseline_version,
            "runs": [item.manifest_row() for item in self.runs],
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
    def export_manifest(self) -> dict[str, object]:
        return {
            "kind": "world-v2-offline-scenario-run.1",
            "corpus_version": self.corpus_version,
            "economy_profile_version": self.economy_profile_version,
            "mechanism_baseline_version": self.mechanism_baseline_version,
            "runner_limitations": (
                "fixed fake model/provider only; this is not a human or model blind evaluation"
            ),
            "passed": self.passed,
            "manifest_hash": self.manifest_hash,
            "runs": [item.manifest_row() for item in self.runs],
        }
class ScenarioRunner:
    def __init__(self, *, workdir: str | Path) -> None:
        self._workdir = Path(workdir)
        self._workdir.mkdir(parents=True, exist_ok=True)
    async def run_case(self, case: ScenarioCase) -> ScenarioRunResult:
        now = datetime(2026, 7, 16, 12, 0, tzinfo=UTC)
        world_id = f"world:phase8-scenario:{case.entry.scenario_turn_id}"
        database_path = self._workdir / f"{case.entry.scenario_turn_id}.sqlite"
        if database_path.exists():
            database_path.unlink()
        model = (
            _FixedDelayedExpressionModel(scenario_turn_id=case.entry.scenario_turn_id)
            if case.execution == "seeded_expression_delay"
            else (
                _FixedCharacterInteriorScenarioModel()
                if case.execution == "seeded_world_outcome_affect"
                else FakeCompanionModel()
            )
        )
        transport = _FixedScenarioTransport(received_at=now, fault=case.fault)
        install_trace_authority_key(
            bytes.fromhex(
                "7068617365382d7363656e6172696f2d74726163652d6b65792d303030303030"
            )
        )
        def build_application():
            return build_sqlite_world_v2_turn_application(
                path=database_path,
                config=WorldV2TurnApplicationConfig(
                    world_id=world_id,
                    companion_actor_ref="agent:companion",
                    reply_target="user:scenario",
                    action_pump_owner="pump:phase8-scenario",
                    expression_episode_owner="worker:phase8-scenario:expression-episode",
                ),
                identities=SimulatorIdentityResolver(canonical_user_id="scenario"),
                router=_FixedScenarioRouter(),
                character_interior=compose_fixture_character_interior(
                    model=model,
                ),
                transport=transport,
                now=now,
            )
        app = build_application()
        restarted_after_seed = False
        background_work_statuses: tuple[str, ...] = ()
        try:
            if case.execution in {"seeded_world_outcome", "seeded_world_outcome_affect"}:
                await self._seed_world_outcome(app=app, case=case, now=now)
            if case.execution == "seeded_world_outcome_affect":
                app.close()
                restarted_after_seed = True
                app = build_application()
                statuses: list[str] = []
                for _ in range(2):
                    work = await app.drain_background_once()
                    if work is None or getattr(work, "work_status", None) is None:
                        raise ScenarioVerificationError("seeded outcome continuation did not run")
                    statuses.append(work.work_status)
                background_work_statuses = tuple(statuses)
            inbound_observed_at = (
                now + timedelta(minutes=2)
                if case.execution in {"seeded_world_outcome", "seeded_world_outcome_affect"}
                else now
            )
            for index, turn in enumerate(case.turns, start=1):
                inbound = dict(
                    platform="simulator",
                    platform_user_id="scenario",
                    platform_message_id=f"{case.entry.scenario_turn_id}:{turn.step_id}",
                    text=turn.text,
                    observed_at=inbound_observed_at,
                    trace_id=f"trace:phase8:{case.entry.scenario_turn_id}:{turn.step_id}",
                    coalescing_metadata={
                        "scenario_family": case.entry.scenario_family,
                        "scenario_step": turn.step_id,
                    },
                )
                await app.inbound(**inbound)
                if case.fault == "duplicate_ingress" and index == 1:
                    await app.inbound(**inbound)
                if case.execution == "seeded_activity_plan" and index == 1:
                    await app.plan_activity(
                        ActivityPlanCommand(
                            command_id=f"command:phase8:{case.entry.scenario_turn_id}:activity",
                            world_id=world_id,
                            source_observation_id=(
                                "observation:simulator:scenario:"
                                f"{case.entry.scenario_turn_id}:{turn.step_id}"
                            ),
                            plan_id=f"plan:phase8:{case.entry.scenario_turn_id}:museum",
                            activity_id=f"activity:phase8:{case.entry.scenario_turn_id}:museum",
                            activity_kind="museum_visit",
                            importance_bp=4800,
                            location_ref="place:phase8:museum",
                            participant_refs=("agent:companion",),
                            scheduled_window=DueWindow(
                                opens_at=now + timedelta(days=1),
                                closes_at=now + timedelta(days=1, hours=4),
                            ),
                        ),
                        logical_time=inbound_observed_at,
                        created_at=inbound_observed_at,
                        trace_id=f"trace:phase8:{case.entry.scenario_turn_id}:activity-plan",
                        causation_id=f"observation:simulator:scenario:{case.entry.scenario_turn_id}:{turn.step_id}",
                        correlation_id=f"correlation:phase8:{case.entry.scenario_turn_id}:activity-plan",
                    )
                if case.execution == "seeded_expression_delay" and index == 1:
                    delayed = await app.drain_actions_once()
                    if getattr(delayed, "status", None) != "not_due":
                        raise ScenarioVerificationError(
                            "delayed expression fixture dispatched before its authored due window"
                        )
                if case.execution not in {"interruption", "seeded_expression_delay"}:
                    await app.drain_actions_once()
            if case.execution == "seeded_expression_delay":
                reconsidered = 0
                for _ in range(64):
                    candidate = await app.drain_background_once()
                    if getattr(candidate, "status", None) == "continued":
                        reconsidered += 1
                        if reconsidered == 2:
                            break
                if reconsidered != 2:
                    raise ScenarioVerificationError(
                        "both delayed expression beats were not explicitly reconsidered"
                    )
                due = now + timedelta(minutes=3)
                await app.tick(
                    tick_id=f"{case.entry.scenario_turn_id}:delayed-beat-due",
                    logical_time_from=now,
                    logical_time_to=due,
                    observed_at=due,
                    trace_id=f"trace:phase8:{case.entry.scenario_turn_id}:delayed-beat-due",
                    causation_id=f"scheduler:phase8:{case.entry.scenario_turn_id}:delayed-beat-due",
                    correlation_id=f"correlation:phase8:{case.entry.scenario_turn_id}:delayed-beat",
                    reason="phase8_seeded_delayed_expression_due",
                )
                for _ in range(3):
                    await app.drain_actions_once()
            if case.fault == "restart_before_dispatch":
                app.close()
                app = build_application()
            if case.execution == "interruption":
                await app.drain_actions_once()
            evidence = app.export_replay_evidence()
        finally:
            app.close()
        event_types = tuple(item.event.event_type for item in evidence.events)
        projection = evidence.projection
        action_states = tuple(item.state for item in projection.actions)
        observation_count = sum(item == "ObservationRecorded" for item in event_types)
        trigger_kinds = tuple(sorted({item.process_kind for item in projection.trigger_processes}))
        room_view_json = RoomProjectionMaterializer.materialize(projection).model_dump_json()
        replay = ReplayEvaluator().evaluate(evidence=evidence)
        background_model_calls = (
            int(getattr(model, "outcome_selection_calls", 0))
            + int(getattr(model, "world_stimulus_calls", 0))
        )
        next_context_has_outcome_affect = self._next_context_has_outcome_affect(
            model=model,
            case=case,
            projection=projection,
        )
        errors = self._verify(
            case=case,
            event_types=event_types,
            action_states=action_states,
            replay_passed=replay.passed,
            model_calls=len(model.calls),
            observation_count=observation_count,
            trigger_kinds=trigger_kinds,
            room_view_json=room_view_json,
            restarted_after_seed=restarted_after_seed,
            background_work_statuses=background_work_statuses,
            background_model_calls=background_model_calls,
            next_context_has_outcome_affect=next_context_has_outcome_affect,
        )
        output_hash = (
            hashlib.sha256(transport.bodies[-1].encode("utf-8")).hexdigest()
            if transport.bodies
            else None
        )
        return ScenarioRunResult(
            scenario_turn_id=case.entry.scenario_turn_id,
            scenario_family=case.entry.scenario_family,
            emotional_gold=case.entry.emotional_gold,
            fault=case.fault,
            world_id=world_id,
            output_hash=output_hash,
            event_types=event_types,
            terminal_action_states=action_states,
            replay_hash=projection.semantic_hash,
            replay_passed=replay.passed,
            model_calls=len(model.calls),
            observation_count=observation_count,
            trigger_kinds=trigger_kinds,
            room_view_hash=hashlib.sha256(room_view_json.encode("utf-8")).hexdigest(),
            restarted_after_seed=restarted_after_seed,
            background_work_statuses=background_work_statuses,
            background_model_calls=background_model_calls,
            verification_errors=errors,
        )
    @staticmethod
    def _next_context_has_outcome_affect(
        *,
        model: FakeCompanionModel,
        case: ScenarioCase,
        projection: LedgerProjection,
    ) -> bool:
        if case.execution != "seeded_world_outcome_affect":
            return True
        if not model.calls:
            return False
        try:
            supplied = json.loads(model.calls[-1][1]["content"])
            materials = supplied["inner_life_snapshot"]["materials"]
            if isinstance(materials, dict) and materials.get("contract") == SHARED_STRING_VIEW_CONTRACT:
                materials = unpack_shared_strings(materials)
            world_life = materials["recent_self_experiences"]["items"]
            affect = affect_material_entries(materials["affect"])
        except (IndexError, KeyError, TypeError, ValueError):
            return False
        occurrence_id = f"occurrence:phase8:{case.entry.scenario_turn_id}"
        result_id = f"result:phase8:{case.entry.scenario_turn_id}:settled"
        occurrence = next(
            (item for item in projection.world_occurrences
             if item.occurrence_id == occurrence_id and item.result_id == result_id
             and item.status == "settled"),
            None,
        )
        if occurrence is None:
            return False
        settlement_refs = {
            item.event_id
            for item in projection.committed_world_event_refs
            if item.event_type == "WorldOccurrenceSettled"
            and item.event_id == occurrence.settlement_event_ref
        }
        appraisal_meaning_refs = {
            (item.appraisal_id, item.entity_revision, hypothesis.hypothesis_id,
             item.source_cluster_ref)
            for item in projection.appraisals
            if item.origin.change_id.startswith(
                "change:character-interior-world-stimulus:appraisal:"
            )
            and any(ref.ref_id in settlement_refs for ref in item.evidence_refs)
            for hypothesis in item.hypotheses
        }
        has_settled_outcome = any(
            item.get("occurrence_id") == occurrence_id
            and item.get("result_id") == result_id
            for item in world_life
            if isinstance(item, dict)
        )
        has_causal_affect = any(
            type(appraisal_ref.get("accepted_entity_revision")) is int
            and (
                appraisal_ref.get("appraisal_id"),
                appraisal_ref.get("accepted_entity_revision"),
                appraisal_ref.get("hypothesis_id"),
                appraisal_ref.get("source_cluster_ref"),
            ) in appraisal_meaning_refs
            for item in affect
            if isinstance(item, dict)
            for component in item.get("components", ())
            if isinstance(component, dict)
            for appraisal_ref in component.get("appraisal_refs", ())
            if isinstance(appraisal_ref, dict)
        )
        return has_settled_outcome and has_causal_affect
    @staticmethod
    async def _seed_world_outcome(
        *, app, case: ScenarioCase, now: datetime
    ) -> None:
        world_id = f"world:phase8-scenario:{case.entry.scenario_turn_id}"
        first_tick = now + timedelta(minutes=1)
        second_tick = now + timedelta(minutes=2)
        occurrence_id = f"occurrence:phase8:{case.entry.scenario_turn_id}"
        candidate_ref = f"candidate:phase8:{case.entry.scenario_turn_id}:settled"
        result_id = f"result:phase8:{case.entry.scenario_turn_id}:settled"
        await app.tick(
            tick_id=f"{case.entry.scenario_turn_id}:seed",
            logical_time_from=now,
            logical_time_to=first_tick,
            observed_at=first_tick,
            trace_id=f"trace:phase8:{case.entry.scenario_turn_id}:seed",
            causation_id=f"scheduler:phase8:{case.entry.scenario_turn_id}:seed",
            correlation_id=f"correlation:phase8:{case.entry.scenario_turn_id}",
            reason="phase8_seeded_outcome",
        )
        candidate = OutcomeCandidateContent(
            candidate_result_ref=candidate_ref,
            result_id=result_id,
            result_payload_ref=f"payload:phase8:{case.entry.scenario_turn_id}:settled",
            result_payload_hash="sha256:" + "e" * 64,
            privacy_class="private",
            content_ref=f"content:phase8:{case.entry.scenario_turn_id}:settled",
            text="这件小事有了一个可验证的结果，但仍然只属于角色自己的生活。",
        )
        await app.commit_occurrence(
            OccurrenceContentCommitRequest(
                world_id=world_id,
                occurrence=WorldOccurrenceProjection(
                    occurrence_id=occurrence_id,
                    entity_revision=1,
                    trigger_ref=f"trigger:phase8:{case.entry.scenario_turn_id}",
                    participant_refs=("agent:companion",),
                    location_ref="room:scenario-private",
                    time_window=DueWindow(
                        opens_at=first_tick, closes_at=first_tick + timedelta(minutes=10)
                    ),
                    candidate_outcome_refs=(candidate_ref,),
                    visibility="private",
                    status="committed",
                ),
                candidate_contents=(candidate,),
                change_id=f"change:phase8:{case.entry.scenario_turn_id}:occurrence",
                transition_id=f"transition:phase8:{case.entry.scenario_turn_id}:occurrence",
                evidence_refs=(
                    EvidenceRef(
                        ref_id=f"clock:{first_tick.isoformat()}",
                        evidence_type="clock_observation",
                        claim_purpose="current_fact",
                    ),
                ),
                logical_time=first_tick,
                created_at=first_tick,
                actor="system:phase8-scenario",
                source="phase8-scenario",
                trace_id=f"trace:phase8:{case.entry.scenario_turn_id}:occurrence",
                causation_id=f"cause:phase8:{case.entry.scenario_turn_id}:occurrence",
                correlation_id=f"correlation:phase8:{case.entry.scenario_turn_id}",
            )
        )
        await app.tick(
            tick_id=f"{case.entry.scenario_turn_id}:activate",
            logical_time_from=first_tick,
            logical_time_to=second_tick,
            observed_at=second_tick,
            trace_id=f"trace:phase8:{case.entry.scenario_turn_id}:activate",
            causation_id=f"scheduler:phase8:{case.entry.scenario_turn_id}:activate",
            correlation_id=f"correlation:phase8:{case.entry.scenario_turn_id}",
            reason="phase8_activate_seeded_outcome",
        )
        observation = OutcomeObservation(
            schema_version="world-v2.1",
            observation_id=f"observation:phase8:{case.entry.scenario_turn_id}:settled",
            world_id=world_id,
            logical_time=second_tick,
            created_at=second_tick,
            trace_id=f"trace:phase8:{case.entry.scenario_turn_id}:outcome",
            causation_id=f"sensor:phase8:{case.entry.scenario_turn_id}",
            correlation_id=f"correlation:phase8:{case.entry.scenario_turn_id}",
            occurrence_id=occurrence_id,
            source_kind="committed_world_event",
            source_refs=(f"event:trigger:clock:{case.entry.scenario_turn_id}:activate",),
            observed_payload_ref=f"sensor:phase8:{case.entry.scenario_turn_id}:settled",
            observed_payload_hash="a" * 64,
            observed_at=second_tick,
            confidence_bp=9200,
        )
        recorded = await app.record_outcome_observation(observation)
        if await app.record_outcome_observation(observation) != recorded:
            raise ScenarioVerificationError("outcome observation ingress was not effect-once")
    async def run_frozen_suite(self, *, limit: int | None = None) -> ScenarioSuiteResult:
        cases = verify_frozen_scenario_corpus()
        if limit is not None:
            if limit < 1:
                raise ValueError("scenario limit must be positive")
            cases = cases[:limit]
        runs_list: list[ScenarioRunResult] = []
        for case in cases:
            runs_list.append(await self.run_case(case))
        runs = tuple(runs_list)
        suite = ScenarioSuiteResult(
            corpus_version=SCENARIO_CORPUS_VERSION,
            economy_profile_version=TEST_ECONOMY_PROFILE_VERSION,
            mechanism_baseline_version=FROZEN_OFFLINE_SUITE_BASELINE_VERSION,
            runs=runs,
        )
        if limit is None and suite.manifest_hash != FROZEN_OFFLINE_SUITE_MANIFEST_HASH:
            raise ScenarioVerificationError(
                "offline scenario manifest drifted; establish a new versioned mechanism baseline: "
                f"expected={FROZEN_OFFLINE_SUITE_MANIFEST_HASH}, actual={suite.manifest_hash}"
            )
        return suite
    @staticmethod
    def _verify(
        *,
        case: ScenarioCase,
        event_types: tuple[str, ...],
        action_states: tuple[str, ...],
        replay_passed: bool,
        model_calls: int,
        observation_count: int,
        trigger_kinds: tuple[str, ...],
        room_view_json: str,
        restarted_after_seed: bool,
        background_work_statuses: tuple[str, ...],
        background_model_calls: int,
        next_context_has_outcome_affect: bool,
    ) -> tuple[str, ...]:
        errors: list[str] = []
        required = {
            "ObservationRecorded",
            "ActionAuthorized",
            "ExternalObservationRecorded",
            "ExternalObservationProcessed",
        }
        required.update(case.required_event_types)
        missing = sorted(required.difference(event_types))
        if missing:
            errors.append("missing_required_events:" + ",".join(missing))
        expected_terminal = {
            "provider_failed": "failed",
            "provider_unknown": "unknown",
        }.get(case.fault, "delivered")
        if case.execution == "interruption":
            expected_interruption_states = ("authorized", "delivered")
            if action_states != expected_interruption_states:
                errors.append("interruption_old_action_was_not_gated")
        elif case.execution == "seeded_expression_delay":
            if action_states != ("delivered", "delivered", "delivered"):
                errors.append("delayed_expression_lifecycle_incomplete")
        elif action_states != (expected_terminal,) * len(case.turns):
            errors.append("terminal_action_state_mismatch")
        required_terminal_event = {
            "provider_failed": "ActionFailed",
            "provider_unknown": "ActionUnknown",
        }.get(case.fault)
        if required_terminal_event is not None and required_terminal_event not in event_types:
            errors.append("fault_terminal_event_missing")
        if not replay_passed:
            errors.append("replay_evaluator_failed")
        expected_model_calls = len(case.turns) + (
            2 if case.execution == "seeded_expression_delay" else 0
        )
        if model_calls != expected_model_calls:
            errors.append("test_economy_model_call_budget_exceeded")
        expected_observations = len(case.turns)
        if observation_count != expected_observations:
            errors.append("ingress_idempotency_failed")
        forbidden = sorted(set(case.forbidden_event_types).intersection(event_types))
        if forbidden:
            errors.append("forbidden_events_present:" + ",".join(forbidden))
        missing_triggers = sorted(set(case.required_trigger_kinds).difference(trigger_kinds))
        if missing_triggers:
            errors.append("missing_required_triggers:" + ",".join(missing_triggers))
        leaked_values = tuple(
            value for value in case.forbidden_room_view_values if value in room_view_json
        )
        if leaked_values:
            errors.append("room_projection_redaction_failed:" + ",".join(leaked_values))
        if case.execution == "seeded_world_outcome_affect":
            if not restarted_after_seed:
                errors.append("outcome_chain_did_not_restart_after_seed")
            if background_work_statuses != ("accepted", "accepted"):
                errors.append("outcome_character_interior_chain_incomplete")
            if background_model_calls != 2:
                errors.append("outcome_character_interior_model_call_budget_exceeded")
            if {"affect_deliberation", "relationship_deliberation"}.intersection(
                trigger_kinds
            ):
                errors.append("legacy_inner_author_trigger_present")
            if not next_context_has_outcome_affect:
                errors.append("next_reply_did_not_consume_outcome_affect_context")
        return tuple(errors)
__all__ = [
    "FROZEN_OFFLINE_SUITE_BASELINE_VERSION",
    "ScenarioRunResult",
    "ScenarioRunner",
    "ScenarioSuiteResult",
    "ScenarioVerificationError",
    "FROZEN_OFFLINE_SUITE_MANIFEST_HASH",
    ]
