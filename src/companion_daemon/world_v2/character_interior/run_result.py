from __future__ import annotations
import hashlib
import json
from datetime import datetime, timedelta
from typing import Literal
from pydantic import Field, model_validator
from ..schema_core import FrozenModel
CAUSAL_OPPORTUNITY_CONTRACT_VERSION = "causal-opportunity.1"
CAUSAL_OPPORTUNITY_POLICY_VERSION = "causal-opportunity-policy.1"
def canonical_source_refs(source_refs: tuple[str, ...] | list[str]) -> tuple[str, ...]:
    canonical = tuple(sorted(set(source_refs)))
    if not canonical or any(not isinstance(ref, str) or not ref for ref in canonical):
        raise ValueError("causal opportunity source refs must be non-empty strings")
    return canonical
class CausalOpportunityPolicy(FrozenModel):
    policy_version: Literal["causal-opportunity-policy.1"] = CAUSAL_OPPORTUNITY_POLICY_VERSION
    merge_window_seconds: int = Field(ge=0)
    expiry_seconds: int = Field(gt=0)
    @property
    def policy_ref(self) -> str:
        return (
            f"{self.policy_version}:merge={self.merge_window_seconds}"
            f":expiry={self.expiry_seconds}"
        )
    @classmethod
    def from_ref(cls, policy_ref: str) -> "CausalOpportunityPolicy":
        parts = policy_ref.split(":")
        if len(parts) != 3 or not parts[1].startswith("merge=") or not parts[2].startswith(
            "expiry="
        ):
            raise ValueError("causal opportunity policy ref is not canonical")
        try:
            merge_window_seconds = int(parts[1].removeprefix("merge="))
            expiry_seconds = int(parts[2].removeprefix("expiry="))
            policy = cls(
                policy_version=parts[0],
                merge_window_seconds=merge_window_seconds,
                expiry_seconds=expiry_seconds,
            )
        except (TypeError, ValueError) as exc:
            raise ValueError("causal opportunity policy ref is invalid") from exc
        if policy.policy_ref != policy_ref:
            raise ValueError("causal opportunity policy ref is not canonical")
        return policy
DEFAULT_CAUSAL_OPPORTUNITY_POLICY = CausalOpportunityPolicy(
    merge_window_seconds=300,
    expiry_seconds=7 * 24 * 60 * 60,
)
class CausalOpportunitySource(FrozenModel):
    source_ref: str = Field(min_length=1)
    process_ref: str = Field(min_length=1)
    process_kind: str = Field(min_length=1)
    causal_key: str = Field(min_length=1)
    logical_time: datetime
    policy: CausalOpportunityPolicy
class CausalOpportunityRuntime:
    def __init__(
        self,
        *,
        world_id: str,
        actor_ref: str,
        purpose: str,
        contract_version: str = CAUSAL_OPPORTUNITY_CONTRACT_VERSION,
    ) -> None:
        if not world_id or not actor_ref or not purpose:
            raise ValueError("causal opportunity runtime coordinates are required")
        self._world_id = world_id
        self._actor_ref = actor_ref
        self._purpose = purpose
        self._contract_version = contract_version
    def group_sources(
        self,
        sources: tuple[CausalOpportunitySource, ...] | list[CausalOpportunitySource],
    ) -> tuple[tuple[CausalOpportunitySource, ...], ...]:
        remaining = sorted(
            sources,
            key=lambda item: (item.logical_time, item.source_ref, item.process_ref),
        )
        groups: list[tuple[CausalOpportunitySource, ...]] = []
        while remaining:
            anchor = remaining.pop(0)
            group = [anchor]
            retained: list[CausalOpportunitySource] = []
            for candidate in remaining:
                if (
                    candidate.process_kind == anchor.process_kind
                    and candidate.causal_key == anchor.causal_key
                    and candidate.policy.policy_ref == anchor.policy.policy_ref
                    and abs(
                        (candidate.logical_time - anchor.logical_time).total_seconds()
                    )
                    <= anchor.policy.merge_window_seconds
                ):
                    group.append(candidate)
                else:
                    retained.append(candidate)
            remaining = retained
            groups.append(tuple(group))
        return tuple(groups)
    def identity_for(
        self,
        sources: tuple[CausalOpportunitySource, ...] | list[CausalOpportunitySource],
        *,
        epoch: str | None = None,
    ) -> "CausalOpportunityIdentity":
        if not sources:
            raise ValueError("causal opportunity identity needs at least one source")
        policies = {source.policy.policy_ref for source in sources}
        if len(policies) != 1:
            raise ValueError("causal opportunity sources must use one policy")
        ordered = tuple(
            sorted(sources, key=lambda item: (item.logical_time, item.source_ref, item.process_ref))
        )
        return self.identity_for_refs(
            tuple(source.source_ref for source in ordered),
            epoch=epoch or ordered[0].source_ref,
            policy=ordered[0].policy,
        )
    def identity_for_refs(
        self,
        source_refs: tuple[str, ...] | list[str],
        *,
        epoch: str,
        policy: CausalOpportunityPolicy | None = None,
    ) -> "CausalOpportunityIdentity":
        if not source_refs:
            raise ValueError("causal opportunity identity needs at least one source")
        selected_policy = policy or DEFAULT_CAUSAL_OPPORTUNITY_POLICY
        return CausalOpportunityIdentity.from_source_refs(
            world_id=self._world_id,
            actor_ref=self._actor_ref,
            purpose=self._purpose,
            source_refs=source_refs,
            epoch=epoch,
            contract_version=self._contract_version,
            policy=selected_policy,
        )
    def is_expired(
        self,
        sources: tuple[CausalOpportunitySource, ...] | list[CausalOpportunitySource],
        *,
        at: datetime,
    ) -> bool:
        if not sources:
            raise ValueError("causal opportunity expiry needs at least one source")
        policies = {source.policy.policy_ref for source in sources}
        if len(policies) != 1:
            raise ValueError("causal opportunity sources must use one policy")
        anchor = min(source.logical_time for source in sources)
        return CausalOpportunityWindow(
            expires_at=anchor + timedelta(seconds=sources[0].policy.expiry_seconds),
        ).is_expired(at)
def causal_opportunity_policy_from_attempt_id(
    attempt_id: str,
) -> CausalOpportunityPolicy | None:
    marker = ":policy="
    if marker not in attempt_id:
        return None
    return CausalOpportunityPolicy.from_ref(attempt_id.rsplit(marker, 1)[1])
class CausalOpportunityIdentity(FrozenModel):
    world_id: str = Field(min_length=1)
    actor_ref: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    source_refs: tuple[str, ...] = Field(min_length=1)
    epoch: str = Field(min_length=1)
    contract_version: str = CAUSAL_OPPORTUNITY_CONTRACT_VERSION
    policy_version: str = CAUSAL_OPPORTUNITY_POLICY_VERSION
    policy_ref: str = DEFAULT_CAUSAL_OPPORTUNITY_POLICY.policy_ref
    @model_validator(mode="after")
    def source_set_is_canonical(self) -> "CausalOpportunityIdentity":
        if len(self.source_refs) != len(set(self.source_refs)):
            raise ValueError("causal opportunity source refs must be unique")
        if tuple(sorted(self.source_refs)) != self.source_refs:
            raise ValueError("causal opportunity source refs must be canonicalized")
        if self.contract_version != CAUSAL_OPPORTUNITY_CONTRACT_VERSION:
            raise ValueError("unsupported causal opportunity contract version")
        try:
            policy = CausalOpportunityPolicy.from_ref(self.policy_ref)
        except ValueError as exc:
            raise ValueError("invalid causal opportunity policy") from exc
        if policy.policy_version != self.policy_version:
            raise ValueError("causal opportunity policy version is inconsistent")
        return self
    @classmethod
    def from_source_refs(
        cls,
        *,
        world_id: str,
        actor_ref: str,
        purpose: str,
        source_refs: tuple[str, ...] | list[str],
        epoch: str,
        contract_version: str = CAUSAL_OPPORTUNITY_CONTRACT_VERSION,
        policy: CausalOpportunityPolicy | None = None,
    ) -> "CausalOpportunityIdentity":
        selected_policy = policy or DEFAULT_CAUSAL_OPPORTUNITY_POLICY
        return cls(
            world_id=world_id,
            actor_ref=actor_ref,
            purpose=purpose,
            source_refs=canonical_source_refs(source_refs),
            epoch=epoch,
            contract_version=contract_version,
            policy_version=selected_policy.policy_version,
            policy_ref=selected_policy.policy_ref,
        )
    @property
    def opportunity_policy(self) -> CausalOpportunityPolicy:
        return CausalOpportunityPolicy.from_ref(self.policy_ref)
    def merge(self, other: "CausalOpportunityIdentity") -> "CausalOpportunityIdentity":
        if not isinstance(other, CausalOpportunityIdentity):
            raise TypeError("causal opportunity merge needs another identity")
        if self.world_id != other.world_id:
            raise ValueError("causal opportunities must belong to the same world")
        if self.actor_ref != other.actor_ref:
            raise ValueError("causal opportunities must use the same actor")
        if self.purpose != other.purpose:
            raise ValueError("causal opportunities must use the same purpose")
        if self.epoch != other.epoch:
            raise ValueError("causal opportunities must use the same epoch")
        if self.contract_version != other.contract_version:
            raise ValueError("causal opportunities must use the same contract version")
        if self.policy_version != other.policy_version or self.policy_ref != other.policy_ref:
            raise ValueError("causal opportunities must use the same policy")
        return self.model_copy(
            update={
                "source_refs": canonical_source_refs(
                    (*self.source_refs, *other.source_refs)
                )
            }
        )
    @property
    def opportunity_ref(self) -> str:
        material = {
            "world_id": self.world_id,
            "actor_ref": self.actor_ref,
            "purpose": self.purpose,
            "source_refs": self.source_refs,
            "epoch": self.epoch,
            "contract_version": self.contract_version,
        }
        digest = hashlib.sha256(
            json.dumps(material, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        ).hexdigest()
        return f"opportunity:causal:{digest}"
class CausalOpportunityWindow(FrozenModel):
    due_at: datetime | None = None
    expires_at: datetime | None = None
    @model_validator(mode="after")
    def expiry_follows_due_time(self) -> "CausalOpportunityWindow":
        if (
            self.due_at is not None
            and self.expires_at is not None
            and self.expires_at < self.due_at
        ):
            raise ValueError("causal opportunity expiry cannot precede due time")
        return self
    def is_expired(self, at: datetime) -> bool:
        if self.expires_at is None:
            return False
        return at >= self.expires_at
class CausalOpportunityHealth(FrozenModel):
    contract: Literal["causal-opportunity-health.1"] = "causal-opportunity-health.1"
    world_id: str = Field(min_length=1)
    actor_ref: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    open_count: int = Field(ge=0)
    claimed_count: int = Field(ge=0)
    terminal_count: int = Field(ge=0)
    deferred_count: int = Field(ge=0)
    opportunity_count: int = Field(ge=0)
    last_source_ref: str | None = None
    last_opportunity_ref: str | None = None
    no_change_count: int = Field(default=0, ge=0)
    ignored_count: int = Field(default=0, ge=0)
    expired_count: int = Field(default=0, ge=0)
    accepted_count: int = Field(default=0, ge=0)
    technical_failure_count: int = Field(default=0, ge=0)
class CharacterInteriorRunResult(FrozenModel):
    trigger_id: str
    status: Literal["idle", "owned_elsewhere", "completed_existing", "processed"]
    work_status: Literal[
        "no_proposal",
        "no_change",
        "ignored",
        "expired",
        "accepted",
        "advisory_validation_rejected",
        "technical_failure",
    ] | None = None
    opportunity_ref: str | None = None
    source_refs: tuple[str, ...] = ()
    epoch: str | None = None
    contract_version: str | None = None
__all__ = [
    "CAUSAL_OPPORTUNITY_CONTRACT_VERSION",
    "CAUSAL_OPPORTUNITY_POLICY_VERSION",
    "CausalOpportunityWindow",
    "CausalOpportunityHealth",
    "CausalOpportunityIdentity",
    "CausalOpportunityPolicy",
    "CausalOpportunityRuntime",
    "CausalOpportunitySource",
    "CharacterInteriorRunResult",
    "DEFAULT_CAUSAL_OPPORTUNITY_POLICY",
    "canonical_source_refs",
    "causal_opportunity_policy_from_attempt_id",
    ]
