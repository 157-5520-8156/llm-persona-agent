from __future__ import annotations
import asyncio
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import hashlib
import json
import logging
import time
from typing import Any, Literal, Protocol
from .action_pump import ActionExecutor, ActionPump
from .model_completion import ChatCompletionModel
from .deliberation import (
    DeliberationResult,
    ModelResultAudit,
    ModelRoute,
    _digest as _deliberation_digest,
    _model_result_ref,
)
from .errors import ConcurrencyConflict, IdempotencyConflict
from .event_identity import domain_idempotency_key
from .expression_plan_acceptance import (
    ExpressionPlanAcceptanceError,
    ExpressionPlanBudgetPolicy,
    derive_expression_plan_material,
)
from .expression_plan_atomic_recorder import ExpressionPlanAtomicRecorder
from .ledger import LedgerPort
from .production_proposal_grammar import (
    ProductionProposalGrammarError,
    production_proposal_grammar,
)
from .proposal_audit import ProposalAuditContext, ProposalAuditRecorder
from .proposal_envelope import DecisionProposal
from .random_authority import RandomAuthority, RandomDrawRecordedPayload
from .schema_core import FrozenModel
from .structured_completion import complete_json_object
from .schemas import (
    ClaimLease,
    LedgerProjection,
    Observation,
    ProjectionCursor,
    TriggerProcess,
    WorldEvent,
)
from .settlement import SettlementPlanner
_LOG = logging.getLogger(__name__)
def canonical_json(value: object) -> str:
    return json.dumps(
        value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
    )
def digest(value: object) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()
@dataclass(frozen=True, slots=True)
class AnchoredIdentityTemplates:
    namespace: str
    def opened_event_id(self, payload: dict[str, object]) -> str:
        return f"event:{self.namespace}:opened:" + digest(payload)
    def opened_commit_id(self, payload: dict[str, object]) -> str:
        return f"commit:{self.namespace}:opened:" + digest(payload)
    def claim_event_id(self, payload: dict[str, object]) -> str:
        return f"event:{self.namespace}:claim:" + digest(payload)
    def claim_commit_id(self, payload: dict[str, object]) -> str:
        return f"commit:{self.namespace}:claim:" + digest(payload)
    def claim_idempotency_fallback(self, payload: dict[str, object]) -> str:
        return f"world-v2:{self.namespace}-claim:" + digest(payload)
    def completed_event_id(self, payload: dict[str, object]) -> str:
        return f"event:{self.namespace}:completed:" + digest(payload)
    def completed_commit_id(self, payload: dict[str, object]) -> str:
        return f"commit:{self.namespace}:completed:" + digest(payload)
    def completed_idempotency(self, world_id: str, payload: dict[str, object]) -> str:
        return f"world-v2:{self.namespace}-completed:" + digest(
            {"world": world_id, "payload": payload}
        )
    def worker_attempt_id(self, trigger_id: str, attempt_number: int) -> str:
        return f"attempt:{self.namespace}-worker:" + digest(
            {"trigger": trigger_id, "attempt": attempt_number}
        )
    def outcome_ref(self, outcome: str) -> str:
        return f"{self.namespace}:{outcome}"
    def acceptance_id(self, proposal_id: str) -> str:
        return f"acceptance:{self.namespace}:" + digest(proposal_id)
@dataclass(frozen=True, slots=True)
class InlineIdentityTemplates:
    namespace: str
    def acceptance_id(self, proposal_id: str) -> str:
        return f"acceptance:{self.namespace}:{proposal_id}"
    def pump_source(self) -> str:
        return f"world-v2:{self.namespace}-pump"
@dataclass(frozen=True, slots=True)
class DrawPlan:
    attempt_id: str
    candidate_refs: tuple[str, ...]
    candidate_weights: Mapping[str, int]
@dataclass(frozen=True, slots=True)
class DrawContext:
    opportunity: object
    projection: LedgerProjection
    logical_time: datetime
    previous: Mapping[str, RandomDrawRecordedPayload]
@dataclass(frozen=True, slots=True)
class DrawStep:
    step_id: str
    plan: Callable[[DrawContext], DrawPlan]
    catalog_version: str
    weight_policy_version: str
    halt_unless: str | None = None
    halt_outcome: str | None = None
    halt_reason: str | None = None
    interpret: Callable[[str], object] | None = None
ModelFailurePolicy = Literal["decline_quietly", "raise_retryable", "correction_retry_once"]
@dataclass(frozen=True, slots=True)
class ModelStepContext:
    opportunity: object
    projection: LedgerProjection
    draws: Mapping[str, RandomDrawRecordedPayload]
    interpretations: Mapping[str, object]
@dataclass(frozen=True, slots=True)
class SingleCallAuditTemplate:
    call_namespace: str
    route: ModelRoute
    model_version: str
    fallback_model_id: str
@dataclass(frozen=True, slots=True)
class BoundedModelStep:
    messages: Callable[
        [ModelStepContext], list[dict[str, str]] | Awaitable[list[dict[str, str]]]
    ]
    parse: Callable[[str, ModelStepContext], object | None]
    timeout_seconds: float
    audit: SingleCallAuditTemplate
    prompt_material: Callable[[ModelStepContext, DecisionProposal], dict[str, object]]
    temperature: float = 0.0
    failure_policy: ModelFailurePolicy = "decline_quietly"
@dataclass(frozen=True, slots=True)
class AnchoredTriggerLifecycle:
    process_kind: str
    identity: AnchoredIdentityTemplates
    trigger_id: Callable[[str, Any], str]
    trigger_ref: Callable[[Any], str]
    lease_seconds: int = 120
@dataclass(frozen=True, slots=True)
class DailyCheckLifecycle:
    namespace: str
    proposal_kind: str
    wake_reason_prefix: str
@dataclass(frozen=True, slots=True)
class InlineOnceLifecycle:
    identity: InlineIdentityTemplates
    proposal_prefix: str
    abandon_when: Callable[[LedgerProjection, tuple[Any, ...]], bool]
    abandon_status: str
    abandon_reason: str
    failure_contract: Literal["silent"] = "silent"
@dataclass(frozen=True, slots=True)
class ExpressionAcceptanceBinding:
    policy: ExpressionPlanBudgetPolicy
    dispatch: Literal["inline_pump_with_private_settlement", "generic_action_pump"]
    batch_actor: Literal["worker_actor", "policy_actor"] = "worker_actor"
    include_source_observation: bool = False
@dataclass(frozen=True, slots=True)
class AuditContextTimes:
    logical_time: datetime
    created_at: datetime
@dataclass(frozen=True, slots=True)
class VerticalSpec:
    lane_id: str
    lifecycle: AnchoredTriggerLifecycle | DailyCheckLifecycle | InlineOnceLifecycle
    grammar_lane: str
    opportunity: Callable[..., object | None]
    draws: tuple[DrawStep, ...]
    model: BoundedModelStep | None
    compile: Callable[..., DecisionProposal]
    acceptance: ExpressionAcceptanceBinding
    audit_times: Callable[[Any, LedgerProjection], AuditContextTimes]
    random_source: str
    draw_actor: str
    worker_source: str
    downstream: Callable[..., Awaitable[None]] | None = None
    notes: tuple[str, ...] = field(default=())
    def __post_init__(self) -> None:
        if not self.lane_id or not self.grammar_lane:
            raise ValueError("vertical spec requires lane and grammar identities")
        if not self.random_source or not self.draw_actor or not self.worker_source:
            raise ValueError("vertical spec requires frozen actor/source strings")
        seen: set[str] = set()
        for step in self.draws:
            if step.step_id in seen:
                raise ValueError("vertical draw step ids must be unique")
            seen.add(step.step_id)
class AnchoredRunResult(FrozenModel):
    status: Literal[
        "idle",
        "opened",
        "owned_elsewhere",
        "retry_wait",
        "held",
        "declined",
        "authorized",
        "budget_exhausted",
        "stale",
        "completed_existing",
    ]
    trigger_id: str | None = None
    proposal_id: str | None = None
    action_id: str | None = None
    reason_code: str | None = None
    interpretation: str | None = None
__all__ = [
    "AnchoredIdentityTemplates",
    "AnchoredRunResult",
    "AnchoredTriggerLifecycle",
    "AuditContextTimes",
    "BoundedModelStep",
    "DailyCheckLifecycle",
    "DrawContext",
    "DrawPlan",
    "DrawStep",
    "ExpressionAcceptanceBinding",
    "InlineIdentityTemplates",
    "InlineOnceLifecycle",
    "ModelStepContext",
    "SingleCallAuditTemplate",
    "VerticalSpec",
    "canonical_json",
    "digest",
    ]
