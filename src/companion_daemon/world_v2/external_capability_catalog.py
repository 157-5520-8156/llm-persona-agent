from __future__ import annotations
from typing import Literal
from .expression_action_capabilities import (
    EXPRESSION_ACTION_CAPABILITIES,
    production_expression_action_kinds,
)
from .schema_core import FrozenModel
EXTERNAL_CAPABILITY_CATALOG_VERSION = "world-v2-external-capability-catalog.2"
ExternalCapabilityAvailability = Literal["production", "adapter_only", "planned", "prohibited"]
ExternalCapabilityFamily = Literal[
    "expression", "perception", "read_only_tool", "creative_media"
]
class ExternalCapability(FrozenModel):
    capability_id: str
    action_kind: str
    family: ExternalCapabilityFamily
    availability: ExternalCapabilityAvailability
    installed_closure: tuple[str, ...] = ()
    missing_closure: tuple[str, ...] = ()
    def __post_init__(self) -> None:
        return None
EXTERNAL_CAPABILITIES: tuple[ExternalCapability, ...] = (
    ExternalCapability(
        capability_id="expression.reply",
        action_kind="reply",
        family="expression",
        availability="production",
        installed_closure=(
            "immutable_payload",
            "specialized_acceptance",
            "concrete_transport",
            "receipt_recovery",
        ),
    ),
    ExternalCapability(
        capability_id="expression.followup",
        action_kind="followup",
        family="expression",
        availability="production",
        installed_closure=(
            "immutable_payload",
            "specialized_acceptance",
            "concrete_transport",
            "receipt_recovery",
        ),
    ),
    ExternalCapability(
        capability_id="expression.proactive_message",
        action_kind="proactive_message",
        family="expression",
        availability="production",
        installed_closure=(
            "immutable_payload",
            "specialized_acceptance",
            "concrete_transport",
            "receipt_recovery",
        ),
    ),
    ExternalCapability(
        capability_id="expression.reaction",
        action_kind="reaction",
        family="expression",
        availability="production",
        installed_closure=(
            "immutable_payload", "specialized_acceptance", "concrete_transport", "receipt_recovery"
        ),
    ),
    ExternalCapability(
        capability_id="expression.typing",
        action_kind="typing",
        family="expression",
        availability="production",
        installed_closure=(
            "immutable_payload", "specialized_acceptance", "concrete_transport", "receipt_recovery"
        ),
    ),
    ExternalCapability(
        capability_id="expression.sticker",
        action_kind="sticker",
        family="expression",
        availability="production",
        installed_closure=(
            "immutable_payload", "specialized_acceptance", "concrete_transport", "receipt_recovery"
        ),
    ),
    ExternalCapability(
        capability_id="perception.vision",
        action_kind="vision",
        family="perception",
        availability="adapter_only",
        installed_closure=(
            "source_bound_request", "acceptance_budget", "enforcement_authorization",
            "injected_provider_adapter", "vision_result_projection",
            "deterministic_result_trigger", "receipt_recovery",
        ),
        missing_closure=("default_provider_composition", "production_request_deliberation", "result_response_lane"),
    ),
    ExternalCapability(
        capability_id="perception.transcription",
        action_kind="transcription",
        family="perception",
        availability="adapter_only",
        installed_closure=(
            "source_bound_request", "acceptance_budget", "enforcement_authorization",
            "injected_provider_adapter", "transcription_result_projection",
            "deterministic_result_trigger", "receipt_recovery",
        ),
        missing_closure=("default_provider_composition", "production_request_deliberation", "result_response_lane"),
    ),
    ExternalCapability(
        capability_id="tool.read_only",
        action_kind="read_only_tool",
        family="read_only_tool",
        availability="adapter_only",
        installed_closure=(
            "source_bound_request",
            "acceptance_budget",
            "enforcement_authorization",
            "provider_adapter",
            "tool_result_projection",
            "deterministic_result_trigger",
            "receipt_recovery",
        ),
        missing_closure=(
            "production_request_deliberation",
            "deployment_provider_composition",
            "result_response_lane",
        ),
    ),
    ExternalCapability(
        capability_id="creative_media.user_request",
        action_kind="creative_media_request",
        family="creative_media",
        availability="planned",
        missing_closure=(
            "creative_request_projection",
            "source_bound_request",
            "acceptance_budget",
            "provider_adapter",
            "delivery_receipt_recovery",
        ),
    ),
)
def production_expression_capabilities() -> frozenset[str]:
    return frozenset(
        capability.action_kind
        for capability in EXTERNAL_CAPABILITIES
        if capability.family == "expression" and capability.availability == "production"
    )
def assert_external_capability_catalog_coverage() -> None:
    ids = tuple(capability.capability_id for capability in EXTERNAL_CAPABILITIES)
    kinds = tuple(capability.action_kind for capability in EXTERNAL_CAPABILITIES)
    if len(ids) != len(set(ids)) or len(kinds) != len(set(kinds)):
        raise RuntimeError("external capability catalogue contains duplicate identity")
    for capability in EXTERNAL_CAPABILITIES:
        if capability.availability == "production":
            if capability.missing_closure or not capability.installed_closure:
                raise RuntimeError("production external capability has incomplete closure")
        elif not capability.missing_closure:
            raise RuntimeError("non-production external capability lacks a fail-closed reason")
        if capability.family != "expression" and capability.availability == "production":
            raise RuntimeError("unclosed non-expression vertical was marked production")
    expression_by_kind = {
        capability.action_kind: capability for capability in EXTERNAL_CAPABILITIES
        if capability.family == "expression"
    }
    legacy_expression_by_kind = {
        capability.action_kind: capability for capability in EXPRESSION_ACTION_CAPABILITIES
    }
    if set(expression_by_kind) != set(legacy_expression_by_kind):
        raise RuntimeError("expression capability catalogues drifted")
    for action_kind, expression in legacy_expression_by_kind.items():
        if expression_by_kind[action_kind].availability != expression.availability:
            raise RuntimeError("expression capability availability drifted")
    if production_expression_capabilities() != production_expression_action_kinds():
        raise RuntimeError("production expression grammar capability drifted")
__all__ = [
    "EXTERNAL_CAPABILITIES",
    "EXTERNAL_CAPABILITY_CATALOG_VERSION",
    "ExternalCapability",
    "ExternalCapabilityAvailability",
    "ExternalCapabilityFamily",
    "assert_external_capability_catalog_coverage",
    "production_expression_capabilities",
]
