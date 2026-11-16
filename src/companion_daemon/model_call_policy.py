from __future__ import annotations
from dataclasses import dataclass
from typing import Literal
from companion_daemon.conversation_cadence import FrozenTurnContext
ModelCallPurpose = Literal[
    "reply",
    "interaction_appraisal",
    "reply_audit",
    "reply_fallback_audit",
    "proactive",
    "proactive_audit",
]
ModelComplexity = Literal[
    "routine",
    "high_pragmatic_ambiguity",
    "cross_turn_relation_repair",
    "complex_grounding_conflict",
]
GroundingAuditReason = Literal[
    "fact_free_candidate",
    "claims",
    "mentioned_events",
    "proposed_actions",
    "factual_language",
]
ModelCallDecisionReason = Literal[
    "hot_fact_free_reply",
    "fact_free_reply_within_budget",
    "grounded_reply_generation_within_budget",
    "grounding_audit_within_budget",
    "ambiguous_turn_appraisal_within_budget",
    "turn_model_call_budget_exhausted",
    "independent_audit_not_required",
    "provider_circuit_open_use_local_fallback",
    "provider_recovery_probe_required",
    "provider_recovery_probe",
    "monetary_budget_exhausted_use_local_fallback",
    "appraisal_not_required",
    "unsupported_model_call_purpose",
]
_TURN_MODEL_CALL_PURPOSES = frozenset(
    {
        "reply",
        "interaction_appraisal",
        "reply_audit",
        "reply_fallback_audit",
        "proactive",
        "proactive_audit",
    }
)
@dataclass(frozen=True)
class ProviderCircuitState:
    status: Literal["closed", "open", "half_open"]
    @classmethod
    def closed(cls) -> ProviderCircuitState:
        return cls("closed")
    @classmethod
    def open(cls) -> ProviderCircuitState:
        return cls("open")
    @classmethod
    def half_open(cls) -> ProviderCircuitState:
        return cls("half_open")
