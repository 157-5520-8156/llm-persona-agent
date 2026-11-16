from __future__ import annotations
import hashlib
import json
from typing import Literal
from pydantic import Field, model_validator
from .proposal_audit_schemas import ModelResultRecordedPayload
from .schema_core import FrozenModel
def _sha256(value: str) -> str:
    return "sha256:" + hashlib.sha256(value.encode("utf-8")).hexdigest()
def _parse_json_object(raw: str) -> dict[str, object]:
    def reject_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
        value: dict[str, object] = {}
        for key, item in pairs:
            if key in value:
                raise ValueError("ActivityLifecycleDraft model output has duplicate keys")
            value[key] = item
        return value
    try:
        value = json.loads(raw, object_pairs_hook=reject_duplicate_keys)
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError("ActivityLifecycleDraft model did not return one valid JSON object") from exc
    if not isinstance(value, dict):
        raise ValueError("ActivityLifecycleDraft model did not return one valid JSON object")
    return value
class ActivityLifecycleModelDraft(FrozenModel):
    decision: Literal["no_op", "opening_token"]
    opening_token: str | None = Field(default=None, min_length=1, max_length=512)
    model: str | None = Field(default=None, min_length=1, max_length=256)
    raw_output: str | None = None
    raw_output_hash: str | None = None
    normalized_json: str | None = None
    normalized_output_hash: str | None = None
    character_interior_model_result: ModelResultRecordedPayload | None = None
    character_decision_json: str | None = Field(default=None, exclude_if=lambda value: value is None)
    @model_validator(mode="after")
    def choice_and_audit_shape_are_closed(self) -> "ActivityLifecycleModelDraft":
        has_audit = self.raw_output is not None
        if self.decision == "no_op" and self.opening_token is not None:
            raise ValueError("ActivityLifecycleDraft no_op cannot contain an opening token")
        if self.decision == "opening_token" and self.opening_token is None:
            raise ValueError("ActivityLifecycleDraft opening_token requires a token")
        audit_fields = (
            self.model,
            self.raw_output_hash,
            self.normalized_json,
            self.normalized_output_hash,
        )
        if has_audit != all(value is not None for value in audit_fields):
            raise ValueError("ActivityLifecycleDraft audit fields must be all present or absent")
        if not has_audit and any(value is not None for value in audit_fields):
            raise ValueError("ActivityLifecycleDraft empty-catalog no_op has no model audit")
        return self
__all__ = [
    "ActivityLifecycleModelDraft",
    ]
