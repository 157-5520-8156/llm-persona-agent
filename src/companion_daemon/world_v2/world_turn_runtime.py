from __future__ import annotations
from dataclasses import dataclass, field
from datetime import datetime
import hashlib
import json
from typing import Protocol
from .runtime import WorldRuntime
from .interactive_turn_budget import InteractiveTurnBudgetPolicy
from .production_latency_trace import ProductionLatencyRecorder
from .action_pump import (
    ActionPumpResult,
    ProviderAcceptedReconciliationGate,
)
from .bounded_decision_vertical import AnchoredRunResult
from .interaction_fact_trigger_runtime import FactTriggerRunResult
from .interaction_act_worker import InteractionActWorkResult
from .character_interior.run_result import CharacterInteriorRunResult
from .outcome_trigger_runtime import OutcomeTriggerRunResult
from .expression_reconsideration_runtime import ExpressionReconsiderationRunResult
from .social_action_worker import SocialActionRunResult
from .relationship_commitment_worker import RelationshipCommitmentWorkResult
from .schemas import (
    ClockObservation,
    ExternalObservation,
    Observation,
    OutcomeObservation,
    ProjectionRequest,
    RuntimeOutcome,
    WorldProjection,
)
class InboundIdentityResolver(Protocol):
    def resolve(self, *, platform: str, platform_user_id: str) -> tuple[str, str]: ...
@dataclass(frozen=True, slots=True)
class InboundTurn:
    platform: str
    platform_user_id: str
    platform_message_id: str
    text: str | None
    observed_at: datetime
    trace_id: str
    attachment_refs: tuple[str, ...] = ()
    coalescing_metadata: dict[str, object] = field(default_factory=dict)
class WorldTurnRuntime:
    def __init__(
        self,
        *,
        runtime: WorldRuntime,
        identities: InboundIdentityResolver,
        interactive_turn_budget_policy: InteractiveTurnBudgetPolicy | None = None,
        latency_recorder: ProductionLatencyRecorder | None = None,
    ) -> None:
        self._runtime = runtime
        self._identities = identities
        self._interactive_turn_budget_policy = interactive_turn_budget_policy
        self._latency_recorder = latency_recorder
    def expression_episode_diagnostics(self) -> dict[str, object]:
        return self._runtime.expression_episode_diagnostics()
    def set_fact_background_commit_gate(self, gate) -> None:
        self._runtime.set_fact_background_commit_gate(gate)
    async def cancel_superseded_expression_streams(
        self, current_trigger_ref: str
    ) -> None:
        await self._runtime.cancel_superseded_expression_streams(
            current_trigger_ref
        )
    def interrupt_inflight_expression_generation(
        self,
        *,
        reason_ref: str | None = None,
        exclude_trigger_ref: str | None = None,
    ) -> int:
        return self._runtime.interrupt_inflight_expression_generation(
            reason_ref=reason_ref,
            exclude_trigger_ref=exclude_trigger_ref,
        )
    async def reconcile_response_expectation_assessment(self) -> bool:
        return await self._runtime.reconcile_response_expectation_assessment()
    async def respond(self, turn: InboundTurn) -> RuntimeOutcome:
        actor, target = self._identities.resolve(
            platform=turn.platform, platform_user_id=turn.platform_user_id
        )
        source_event_id = f"{turn.platform}:{turn.platform_user_id}:{turn.platform_message_id}"
        payload_hash = _inbound_payload_hash(turn)
        reaction_target = turn.coalescing_metadata.get("reaction_target_message_id")
        platform_message_id = (
            reaction_target
            if isinstance(reaction_target, str) and reaction_target
            else turn.platform_message_id
        )
        logical_time = await self._runtime.current_logical_time()
        processing_started_at = _processing_started_at(turn.coalescing_metadata)
        trace = (
            self._latency_recorder.get(turn.trace_id)
            if self._latency_recorder is not None
            else None
        )
        budget = (
            self._interactive_turn_budget_policy.start(
                processing_started_at=processing_started_at,
                ingress_started_at=_ingress_started_at(
                    turn.coalescing_metadata
                ),
                marker=(
                    lambda event: trace.record_duration(event, duration_ms=0.0)  # type: ignore[arg-type]
                    if trace is not None
                    else None
                ),
            )
            if self._interactive_turn_budget_policy is not None
            else None
        )
        try:
            return await self._runtime.ingest(
                Observation(
                    schema_version="world-v2.1",
                    observation_id=f"observation:{source_event_id}",
                    world_id=self._runtime.world_id,
                    logical_time=logical_time or turn.observed_at,
                    created_at=turn.observed_at,
                    trace_id=turn.trace_id,
                    causation_id=source_event_id,
                    correlation_id=source_event_id,
                    source=f"platform:{turn.platform}",
                    source_event_id=source_event_id,
                    actor=actor,
                    channel=turn.platform,
                    payload_ref=f"ingress:{source_event_id}",
                    payload_hash=payload_hash,
                    text=turn.text,
                    received_at=turn.observed_at,
                    reply_context={
                        "target": target,
                        "platform_message_id": platform_message_id,
                    },
                    attachment_refs=turn.attachment_refs,
                    coalescing_metadata=turn.coalescing_metadata,
                ),
                turn_budget=budget,
            )
        finally:
            if self._latency_recorder is not None:
                self._latency_recorder.finish_cognition(turn.trace_id)
    async def settle(self, result: ExternalObservation) -> RuntimeOutcome:
        return await self._runtime.settle(result)
    async def advance(self, clock: ClockObservation) -> RuntimeOutcome:
        return await self._runtime.advance(clock)
    async def record_outcome_observation(
        self, observation: OutcomeObservation
    ) -> RuntimeOutcome:
        return await self._runtime.record_outcome_observation(observation)
    def project(self, viewer: ProjectionRequest) -> WorldProjection:
        return self._runtime.project(viewer)
    async def drain_actions_once(
        self,
        *,
        provider_accepted_reconciliation_gate: (
            ProviderAcceptedReconciliationGate | None
        ) = None,
    ) -> ActionPumpResult | None:
        return await self._runtime.drain_actions_once(
            provider_accepted_reconciliation_gate=(
                provider_accepted_reconciliation_gate
            )
        )
    async def drain_action(self, action_id: str) -> ActionPumpResult | None:
        return await self._runtime.drain_action(action_id)
    async def memory_consolidation_next_due(self):
        return await self._runtime.memory_consolidation_next_due()
    async def drain_background_once(
        self,
    ) -> (
        CharacterInteriorRunResult
        | OutcomeTriggerRunResult
        | RelationshipCommitmentWorkResult
        | InteractionActWorkResult
        | FactTriggerRunResult
        | ExpressionReconsiderationRunResult
        | AnchoredRunResult
        | SocialActionRunResult
        | None
    ):
        return await self._runtime.drain_background_once()
def _inbound_payload_hash(turn: InboundTurn) -> str:
    if turn.text is not None and not turn.attachment_refs and not turn.coalescing_metadata:
        return hashlib.sha256(turn.text.encode("utf-8")).hexdigest()
    payload = {
        "text": turn.text,
        "attachment_refs": turn.attachment_refs,
        "coalescing_metadata": turn.coalescing_metadata,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
def _processing_started_at(metadata: dict[str, object]) -> datetime | None:
    raw = metadata.get("processing_started_at")
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return value if value.tzinfo is not None and value.utcoffset() is not None else None
def _ingress_started_at(metadata: dict[str, object]) -> datetime | None:
    raw = metadata.get("window_opened_at")
    if not isinstance(raw, str):
        return None
    try:
        value = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return value if value.tzinfo is not None and value.utcoffset() is not None else None
__all__ = ["InboundIdentityResolver", "InboundTurn", "WorldTurnRuntime"]
