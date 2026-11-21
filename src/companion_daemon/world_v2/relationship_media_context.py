from __future__ import annotations
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from typing import Literal
from pydantic import Field, model_validator
from .intimate_consent_contract import (
    DEFAULT_CONSENT_COOLING_OFF_SECONDS,
    IntimacyTier,
    MutualIntimateConsentContract,
    detect_unilateral_intimate_boundary_veto,
    evaluate_mutual_intimate_consent,
)
from .schema_core import FrozenModel, PrivacyClass, canonicalize_json_value
from .visible_physical_state import visible_physical_state_at
RelationshipStageV1 = Literal[
    "stranger", "acquaintance", "friend", "close_friend", "ambiguous", "lover"
]
PrivateExpressionBasisKindV1 = Literal["embodied_state", "private_transition"]
PrivateExpressionChargeV1 = Literal["subtle", "charged", "veiled"]
DeclaredMediaIntentV1 = Literal["sexual_suggestive", "explicit_adult"]
_EMBODIED_STATE_POINTER = "/character/visible_physical_state"
_PRIVATE_TRANSITION_POINTER = "/activity/private_transition"
def _canonical_digest(value: object) -> str:
    payload = json.dumps(
        canonicalize_json_value(value),
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
class AudienceContextV1(FrozenModel):
    schema_version: Literal["relationship-media-audience-v1"] = "relationship-media-audience-v1"
    relationship_id: str = Field(min_length=1, max_length=256)
    relationship_revision: int = Field(ge=1)
    recipient_ref: str = Field(min_length=1, max_length=256)
    character_ref: str = Field(min_length=1, max_length=256)
    relationship_stage: RelationshipStageV1
    relationship_policy_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    relationship_origin_event_ref: str | None = Field(default=None, min_length=1, max_length=512)
    @model_validator(mode="after")
    def recipient_is_not_the_character(self) -> "AudienceContextV1":
        if self.recipient_ref == self.character_ref:
            raise ValueError("relationship media recipient must not equal character subject")
        return self
class PrivateTransitionEvidenceV1(FrozenModel):
    declaration_event_ref: str = Field(min_length=1, max_length=512)
    declaration_event_payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    recipient_ref: str = Field(min_length=1, max_length=256)
    activity_id: str = Field(min_length=1, max_length=256)
    activity_kind: str = Field(min_length=1, max_length=128)
    valid_until: datetime
class PrivateExpressionBasisV1(FrozenModel):
    schema_version: Literal["private-expression-basis-v1"] = "private-expression-basis-v1"
    basis_id: str = Field(min_length=1, max_length=256)
    basis_revision: int = Field(ge=1)
    kind: PrivateExpressionBasisKindV1 = "embodied_state"
    required_charge: PrivateExpressionChargeV1 = "subtle"
    subject_ref: str = Field(min_length=1, max_length=256)
    recipient_ref: str = Field(min_length=1, max_length=256)
    evidence_ref: Literal["/character/visible_physical_state", "/activity/private_transition"]
    physical_state_id: str | None = Field(default=None, min_length=1, max_length=256)
    physical_state_revision: int | None = Field(default=None, ge=1)
    source_event_ref: str = Field(min_length=1, max_length=512)
    source_event_payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    source_visibility: PrivacyClass
    valid_until: datetime
    basis_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    @model_validator(mode="after")
    def basis_is_recipient_specific_and_hashed(self) -> "PrivateExpressionBasisV1":
        if self.subject_ref == self.recipient_ref:
            raise ValueError("private expression basis recipient must not equal subject")
        if self.kind == "embodied_state" and (
            self.evidence_ref != _EMBODIED_STATE_POINTER
            or self.physical_state_id is None
            or self.physical_state_revision is None
        ):
            raise ValueError("embodied basis requires a physical-state coordinate")
        if self.kind == "private_transition" and (
            self.evidence_ref != _PRIVATE_TRANSITION_POINTER
            or self.physical_state_id is not None
            or self.physical_state_revision is not None
        ):
            raise ValueError("private-transition basis cannot carry physical-state coordinates")
        expected = _canonical_digest(
            self.model_dump(mode="json", exclude={"basis_digest"}, exclude_none=True)
        )
        if self.basis_digest != expected:
            raise ValueError("private expression basis digest does not bind its contents")
        return self
class DeclaredDisplayV1(FrozenModel):
    schema_version: Literal["declared-display-v1"] = "declared-display-v1"
    event_id: str = Field(min_length=1, max_length=512)
    recipient_ref: str = Field(min_length=1, max_length=256)
    media_intent: DeclaredMediaIntentV1
    kind: Literal["recipient_directed"] = "recipient_directed"
class RelationshipMediaContextV1(FrozenModel):
    schema_version: Literal["relationship-media-context-v1"] = "relationship-media-context-v1"
    audience: AudienceContextV1
    private_expression_basis: PrivateExpressionBasisV1
    declared_display: DeclaredDisplayV1 | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    consent_contract: MutualIntimateConsentContract | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    resolved_at: datetime
    expires_at: datetime
    authority_digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    @model_validator(mode="after")
    def context_is_consistent_and_hashed(self) -> "RelationshipMediaContextV1":
        if self.audience.character_ref != self.private_expression_basis.subject_ref:
            raise ValueError("relationship context character subject does not match basis")
        if self.audience.recipient_ref != self.private_expression_basis.recipient_ref:
            raise ValueError("relationship context recipient does not match basis")
        if (
            self.declared_display is not None
            and self.declared_display.recipient_ref != self.audience.recipient_ref
        ):
            raise ValueError("declared display recipient does not match audience")
        if self.consent_contract is not None:
            if (
                self.consent_contract.recipient_ref != self.audience.recipient_ref
                or self.consent_contract.character_ref != self.audience.character_ref
            ):
                raise ValueError("consent contract parties do not match relationship context")
            if not self.consent_contract.authorized:
                raise ValueError("relationship media context cannot attach unauthorized consent contract")
        if self.expires_at != self.private_expression_basis.valid_until:
            raise ValueError("relationship context expiry must equal its basis validity")
        if self.expires_at <= self.resolved_at:
            raise ValueError("relationship context must expire after resolution")
        expected = _canonical_digest(
            self.model_dump(mode="json", exclude={"authority_digest"}, exclude_none=True)
        )
        if self.authority_digest != expected:
            raise ValueError("relationship media context digest does not bind its contents")
        return self
@dataclass(frozen=True)
class RelationshipMediaContextResolution:
    context: RelationshipMediaContextV1 | None
    reason_code: str | None = None
    consent_contract: MutualIntimateConsentContract | None = None
    @property
    def accepted(self) -> bool:
        return self.context is not None
def _intimacy_tier_for_declared_display(
    declared_display: DeclaredDisplayV1 | None,
) -> IntimacyTier:
    if declared_display is None:
        return "romantic_warmth"
    if declared_display.media_intent == "explicit_adult":
        return "explicit_adult"
    return "suggestive_intimate"
class RelationshipMediaContextResolver:
    def resolve(
        self,
        *,
        projection: object,
        character_ref: str,
        recipient_ref: str,
        at_logical_time: datetime,
        basis_kind: str = "embodied_state",
        required_charge: PrivateExpressionChargeV1 = "subtle",
        private_transition: PrivateTransitionEvidenceV1 | None = None,
        declared_display: DeclaredDisplayV1 | None = None,
        adult_media_enabled: bool | None = None,
        require_mutual_consent: bool = False,
        intimacy_tier: IntimacyTier | None = None,
        ledger: object | None = None,
        cooling_off_seconds: int = DEFAULT_CONSENT_COOLING_OFF_SECONDS,
    ) -> RelationshipMediaContextResolution:
        if basis_kind not in {"embodied_state", "private_transition"}:
            return RelationshipMediaContextResolution(None, "unsupported_private_expression_basis")
        if character_ref == recipient_ref:
            return RelationshipMediaContextResolution(None, "recipient_character_subject_mismatch")
        if at_logical_time.tzinfo is None or at_logical_time.utcoffset() is None:
            return RelationshipMediaContextResolution(None, "logical_time_not_timezone_aware")
        if declared_display is not None and declared_display.recipient_ref != recipient_ref:
            return RelationshipMediaContextResolution(None, "declared_display_recipient_mismatch")
        boundary_veto, _b_refs, _b_at = detect_unilateral_intimate_boundary_veto(
            projection,
            subject_ref=recipient_ref,
            at_logical_time=at_logical_time,
        )
        if boundary_veto and (declared_display is not None or require_mutual_consent):
            return RelationshipMediaContextResolution(None, "unilateral_boundary_veto_active")
        attached_contract: MutualIntimateConsentContract | None = None
        if require_mutual_consent or adult_media_enabled is not None or intimacy_tier is not None:
            resolved_tier = intimacy_tier or _intimacy_tier_for_declared_display(declared_display)
            contract = evaluate_mutual_intimate_consent(
                enabled=bool(adult_media_enabled),
                projection=projection,
                character_ref=character_ref,
                recipient_ref=recipient_ref,
                intimacy_tier=resolved_tier,
                at_logical_time=at_logical_time,
                declared_display=declared_display,
                ledger=ledger,
                cooling_off_seconds=cooling_off_seconds,
            )
            if not contract.authorized:
                return RelationshipMediaContextResolution(
                    None,
                    contract.reason_code,
                    consent_contract=contract,
                )
            attached_contract = contract
        states = tuple(getattr(projection, "relationship_states", ()))
        recipient_states = tuple(state for state in states if getattr(state, "subject_ref", None) == recipient_ref)
        if not recipient_states:
            reason = "relationship_recipient_mismatch" if states else "relationship_not_found"
            return RelationshipMediaContextResolution(None, reason, consent_contract=attached_contract)
        if len(recipient_states) != 1:
            return RelationshipMediaContextResolution(None, "relationship_ambiguous", consent_contract=attached_contract)
        relationship = recipient_states[0]
        audience = AudienceContextV1(
            relationship_id=relationship.relationship_id,
            relationship_revision=relationship.entity_revision,
            recipient_ref=recipient_ref,
            character_ref=character_ref,
            relationship_stage=relationship.stage,
            relationship_policy_digest=relationship.policy_digest,
            relationship_origin_event_ref=(
                relationship.origin.accepted_event_ref if relationship.origin is not None else None
            ),
        )
        if basis_kind == "private_transition":
            return self._resolve_private_transition(
                audience=audience, character_ref=character_ref, recipient_ref=recipient_ref,
                at_logical_time=at_logical_time, required_charge=required_charge,
                transition=private_transition, declared_display=declared_display,
                consent_contract=attached_contract,
            )
        physical_states = tuple(getattr(projection, "visible_physical_states", ()))
        active = visible_physical_state_at(
            physical_states, subject_ref=character_ref, at_logical_time=at_logical_time
        )
        if active is None:
            mismatched = bool(physical_states)
            return RelationshipMediaContextResolution(
                None,
                "visible_physical_subject_mismatch" if mismatched else "visible_physical_state_missing",
                consent_contract=attached_contract,
            )
        if not active.has_positive_cues:
            return RelationshipMediaContextResolution(
                None, "visible_physical_negative_only", consent_contract=attached_contract
            )
        if active.visibility == "withhold":
            return RelationshipMediaContextResolution(
                None, "visible_physical_visibility_withheld", consent_contract=attached_contract
            )
        basis_body = {
            "schema_version": "private-expression-basis-v1",
            "basis_id": f"basis:embodied:{active.physical_state_id}:{active.entity_revision}",
            "basis_revision": active.entity_revision,
            "kind": "embodied_state",
            "required_charge": required_charge,
            "subject_ref": character_ref,
            "recipient_ref": recipient_ref,
            "evidence_ref": _EMBODIED_STATE_POINTER,
            "physical_state_id": active.physical_state_id,
            "physical_state_revision": active.entity_revision,
            "source_event_ref": active.source_event_ref,
            "source_event_payload_hash": active.source_event_payload_hash,
            "source_visibility": active.visibility,
            "valid_until": active.valid_until,
        }
        basis = PrivateExpressionBasisV1(
            **basis_body,
            basis_digest=_canonical_digest(basis_body),
        )
        draft = RelationshipMediaContextV1.model_construct(
            schema_version="relationship-media-context-v1",
            audience=audience,
            private_expression_basis=basis,
            declared_display=declared_display,
            consent_contract=attached_contract,
            resolved_at=at_logical_time,
            expires_at=active.valid_until,
            authority_digest="0" * 64,
        )
        authority_digest = _canonical_digest(
            draft.model_dump(mode="json", exclude={"authority_digest"}, exclude_none=True)
        )
        return RelationshipMediaContextResolution(
            RelationshipMediaContextV1(
                audience=audience,
                private_expression_basis=basis,
                declared_display=declared_display,
                consent_contract=attached_contract,
                resolved_at=at_logical_time,
                expires_at=active.valid_until,
                authority_digest=authority_digest,
            ),
            consent_contract=attached_contract,
        )
    def resolve_with_mutual_consent(
        self,
        *,
        projection: object,
        character_ref: str,
        recipient_ref: str,
        at_logical_time: datetime,
        adult_media_enabled: bool,
        intimacy_tier: IntimacyTier,
        basis_kind: str = "embodied_state",
        required_charge: PrivateExpressionChargeV1 = "subtle",
        private_transition: PrivateTransitionEvidenceV1 | None = None,
        declared_display: DeclaredDisplayV1 | None = None,
        ledger: object | None = None,
        cooling_off_seconds: int = DEFAULT_CONSENT_COOLING_OFF_SECONDS,
    ) -> RelationshipMediaContextResolution:
        return self.resolve(
            projection=projection,
            character_ref=character_ref,
            recipient_ref=recipient_ref,
            at_logical_time=at_logical_time,
            basis_kind=basis_kind,
            required_charge=required_charge,
            private_transition=private_transition,
            declared_display=declared_display,
            adult_media_enabled=adult_media_enabled,
            require_mutual_consent=True,
            intimacy_tier=intimacy_tier,
            ledger=ledger,
            cooling_off_seconds=cooling_off_seconds,
        )
    @staticmethod
    def _resolve_private_transition(
        *, audience: AudienceContextV1, character_ref: str, recipient_ref: str,
        at_logical_time: datetime, required_charge: PrivateExpressionChargeV1,
        transition: PrivateTransitionEvidenceV1 | None,
        declared_display: DeclaredDisplayV1 | None = None,
        consent_contract: MutualIntimateConsentContract | None = None,
    ) -> RelationshipMediaContextResolution:
        if transition is None:
            return RelationshipMediaContextResolution(
                None, "private_transition_evidence_missing", consent_contract=consent_contract
            )
        if transition.recipient_ref != recipient_ref:
            return RelationshipMediaContextResolution(
                None, "private_transition_recipient_mismatch", consent_contract=consent_contract
            )
        if transition.valid_until <= at_logical_time:
            return RelationshipMediaContextResolution(
                None, "private_transition_expired", consent_contract=consent_contract
            )
        basis_body = {
            "schema_version": "private-expression-basis-v1",
            "basis_id": "basis:transition:" + transition.declaration_event_ref,
            "basis_revision": 1,
            "kind": "private_transition",
            "required_charge": required_charge,
            "subject_ref": character_ref,
            "recipient_ref": recipient_ref,
            "evidence_ref": _PRIVATE_TRANSITION_POINTER,
            "source_event_ref": transition.declaration_event_ref,
            "source_event_payload_hash": transition.declaration_event_payload_hash,
            "source_visibility": "private",
            "valid_until": transition.valid_until,
        }
        basis = PrivateExpressionBasisV1(
            **basis_body, basis_digest=_canonical_digest(basis_body)
        )
        draft = RelationshipMediaContextV1.model_construct(
            schema_version="relationship-media-context-v1",
            audience=audience,
            private_expression_basis=basis,
            declared_display=declared_display,
            consent_contract=consent_contract,
            resolved_at=at_logical_time,
            expires_at=transition.valid_until,
            authority_digest="0" * 64,
        )
        authority_digest = _canonical_digest(
            draft.model_dump(mode="json", exclude={"authority_digest"}, exclude_none=True)
        )
        return RelationshipMediaContextResolution(
            RelationshipMediaContextV1(
                audience=audience, private_expression_basis=basis,
                declared_display=declared_display,
                consent_contract=consent_contract,
                resolved_at=at_logical_time, expires_at=transition.valid_until,
                authority_digest=authority_digest,
            ),
            consent_contract=consent_contract,
        )
__all__ = [
    "AudienceContextV1",
    "DeclaredDisplayV1",
    "PrivateTransitionEvidenceV1",
    "PrivateExpressionBasisV1",
    "RelationshipMediaContextResolution",
    "RelationshipMediaContextResolver",
    "RelationshipMediaContextV1",
]
