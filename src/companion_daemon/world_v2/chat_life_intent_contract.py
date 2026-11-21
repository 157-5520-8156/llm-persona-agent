from __future__ import annotations
from functools import lru_cache
from pathlib import Path
from typing import Literal
from datetime import datetime
from pydantic import Field, field_validator, model_validator
from ..safe_yaml import load_yaml_text
from .schema_core import FrozenModel
_DEFAULT_WORLD_SEED_PATH = Path(__file__).resolve().parents[3] / "configs" / "world_seed.yaml"
@lru_cache(maxsize=1)
def known_seed_location_refs() -> frozenset[str]:
    if not _DEFAULT_WORLD_SEED_PATH.exists():
        return frozenset()
    loaded = load_yaml_text(_DEFAULT_WORLD_SEED_PATH.read_text(encoding="utf-8"))
    catalog = loaded.get("life_author_catalog") if isinstance(loaded, dict) else None
    locations = catalog.get("locations") if isinstance(catalog, dict) else None
    if not isinstance(locations, list):
        return frozenset()
    return frozenset(
        str(item["location_ref"])
        for item in locations
        if isinstance(item, dict)
        and isinstance(item.get("location_ref"), str)
        and item["location_ref"]
    )
class LifeIntentDraft(FrozenModel):
    execution_scope: Literal["self_directed"] = "self_directed"
    intention: str = Field(min_length=1, max_length=480)
    start_after_seconds: int = Field(ge=0, le=86400)
    duration_seconds: int = Field(ge=60, le=21600)
    importance_bp: int = Field(ge=0, le=10000)
    location_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=256,
        pattern=r"^[a-z0-9][a-z0-9:._-]{0,255}$",
        exclude_if=lambda value: value is None,
    )
    @field_validator("intention", mode="before")
    @classmethod
    def _strip_intention_outer_whitespace(cls, value: object) -> object:
        if isinstance(value, str):
            return value.strip()
        return value
    @field_validator("location_ref", mode="before")
    @classmethod
    def _normalize_blank_location_ref(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value
    @model_validator(mode="after")
    def intention_is_not_empty(self) -> "LifeIntentDraft":
        if not self.intention.strip() or self.intention != self.intention.strip():
            raise ValueError("life_intent intention must be nonempty and trimmed")
        if self.location_ref is not None:
            known = known_seed_location_refs()
            if self.location_ref not in known:
                allowed = ", ".join(sorted(known))
                raise ValueError(
                    "life_intent location_ref must be omitted (null) or a known seed location"
                    + (f" ({allowed})" if allowed else "")
                )
        return self
class LifeIntentPayload(LifeIntentDraft):
    actor_ref: str = Field(min_length=1, max_length=512)
    source_observation_ref: str = Field(min_length=1, max_length=512)
class PlanResponseDraft(FrozenModel):
    operation: Literal["continue", "revise", "end"]
    plan_id: str = Field(min_length=1, max_length=512)
    replacement: LifeIntentDraft | None = Field(default=None, exclude_if=lambda value: value is None)
    @model_validator(mode="after")
    def replacement_only_for_revision(self):
        if (self.operation == "revise") != (self.replacement is not None):
            raise ValueError("revise requires a replacement; continue/end cannot create one")
        return self
class PlanResponseInput(FrozenModel):
    actor_ref: str
    world_revision: int
    deliberation_revision: int
    ledger_sequence: int
    capability_json: str
    target_jsons: tuple[str, ...] = Field(max_length=8)
class ChatLifeIntentOrigin(FrozenModel):
    contract: Literal["chat-life-intent-origin.1"] = "chat-life-intent-origin.1"
    proposal_id: str = Field(min_length=1)
    proposal_event_ref: str = Field(min_length=1)
    proposal_payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    proposal_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    change_id: str = Field(min_length=1)
    evaluated_world_revision: int = Field(ge=1)
    selected_at: datetime
    model_result_ref: str = Field(min_length=1)
    model_result_payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    model_call_id: str = Field(min_length=1)
    inner_turn_id: str = Field(min_length=1)
    snapshot_id: str = Field(min_length=1)
    snapshot_hash: str = Field(min_length=1)
class RolePlanResponseOrigin(ChatLifeIntentOrigin):
    contract: Literal["role-plan-response-origin.1"] = "role-plan-response-origin.1"
class ChatLifeIntentFailure(FrozenModel):
    failure_event_ref: str = Field(min_length=1)
    proposal_id: str = Field(min_length=1)
    proposal_event_ref: str = Field(min_length=1)
    proposal_payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    change_id: str = Field(min_length=1)
    change_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    plan_id: str = Field(min_length=1)
    actor_ref: str = Field(min_length=1)
    evaluated_world_revision: int = Field(ge=1)
    retry_ordinal: int = Field(ge=1, le=3)
    failure_code: Literal["cursor_conflict", "authority_invalid"]
    reason_code: Literal[
        "cursor_conflict",
        "proposal_missing",
        "proposal_binding_invalid",
        "explicit_intent_missing",
        "actor_mismatch",
        "model_binding_invalid",
        "inner_turn_authority_missing",
        "source_observation_invalid",
        "source_binding_invalid",
        "selection_clock_unavailable",
        "clock_unavailable",
        "origin_missing",
        "accepted_effect_mismatch",
        "effect_identity_conflict",
        "validation_failure",
        "proposal_authority_invalid",
    ]
    failed_at: datetime
    next_retry_at: datetime | None
    terminal: bool
