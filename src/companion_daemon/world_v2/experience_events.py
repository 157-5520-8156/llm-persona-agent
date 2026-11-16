from __future__ import annotations
from collections.abc import Mapping
import hashlib
import json
from typing import Any
from pydantic import Field, model_validator
from pydantic_core import to_jsonable_python
from .schema_core import canonicalize_utc_json_value
from .life_events import DomainMutationPayload
from .schemas import (
    EvidenceRef,
    ExperienceExecutionReceiptBinding,
    ExperienceOccurrenceSettlementBinding,
    ExperienceProjection,
    LegacyExperienceEvidenceRef,
    LegacyExperienceProjection,
)
class ExperienceAuthorizedMutationPayload(DomainMutationPayload):
    acceptance_id: str = Field(min_length=1)
    proposal_id: str = Field(min_length=1)
    evaluated_world_revision: int = Field(ge=0)
    accepted_change_hash: str = Field(min_length=64, max_length=64)
class ExperienceCommittedPayload(ExperienceAuthorizedMutationPayload):
    experience: ExperienceProjection
    @model_validator(mode="after")
    def creates_exact_revision_one_authority(self) -> ExperienceCommittedPayload:
        if self.expected_entity_revision != 0 or self.experience.entity_revision != 1:
            raise ValueError("ExperienceCommitted must create entity revision one")
        if (
            self.experience.origin.change_id != self.change_id
            or self.experience.origin.transition_id != self.transition_id
            or self.experience.origin.policy_refs != self.policy_refs
        ):
            raise ValueError("experience origin does not match mutation authority")
        if self.accepted_change_hash != experience_mutation_hash(self):
            raise ValueError("accepted change hash does not match experience mutation")
        return self
class LegacyExperienceCommittedPayload(DomainMutationPayload):
    evidence_refs: tuple[LegacyExperienceEvidenceRef, ...] = Field(min_length=1)
    experience: LegacyExperienceProjection
EXPERIENCE_PAYLOAD_MODELS = {"ExperienceCommitted": ExperienceCommittedPayload}
def experience_mutation_hash(
    payload: ExperienceAuthorizedMutationPayload | Mapping[str, Any],
) -> str:
    material = (
        payload.model_dump(mode="json")
        if isinstance(payload, ExperienceAuthorizedMutationPayload)
        else to_jsonable_python(dict(payload))
    )
    for field in ("acceptance_id", "proposal_id", "accepted_change_hash"):
        material.pop(field, None)
    encoded = json.dumps(
        canonicalize_utc_json_value(material),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode()
    return hashlib.sha256(encoded).hexdigest()
