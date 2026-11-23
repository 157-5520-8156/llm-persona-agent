from __future__ import annotations
from datetime import datetime, timedelta
import hashlib
import json
from typing import Literal
from .event_identity import domain_idempotency_key
from .ledger import LedgerPort
from .relationship_events import RelationshipSlowVariableAdjustedPayload, relationship_mutation_hash
from .relationship_reducers import preview_relationship_slow_variable_adjustment
from .relationship_adjustment_trigger import relationship_adjustment_trigger_id
from .schema_core import FrozenModel
from .schemas import (
    CommitResult,
    ProjectionCursor,
    RelationshipProposalProjection,
    RelationshipProposedMutation,
    RelationshipVariableDeltas,
    WorldEvent,
)
_POLICY_REFS = ("policy:relationship-v1",)
_DELTA_CAP_BP = 500
_SILENCE_WINDOW_MAX_NEGATIVE_BP = 120
_SILENCE_GAP_BURST_MAX_NEGATIVE_BP = 80
_NEGATIVE_BURST_WINDOW = timedelta(hours=24)
_NEGATIVE_BURST_24H_MAX_BP = 150
_DIRECT_REACTION_WINDOW = timedelta(minutes=30)
_CONTRACT = "relationship-adjustment-compiler.1"
def _canonical(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
def _digest(value: object) -> str:
    return hashlib.sha256(_canonical(value).encode()).hexdigest()
def relationship_adjustment_mutation_event_id(
    *, world_id: str, proposal_id: str, transition_id: str
) -> str:
    return "event:relationship-adjustment-mutation:" + _digest(
        {
            "world_id": world_id,
            "proposal_id": proposal_id,
            "transition_id": transition_id,
            "event_type": "RelationshipSlowVariableAdjusted",
        }
    )
class RelationshipAdjustmentCompilerError(ValueError):
    def __init__(self, code: str) -> None:
        self.code = f"relationship_adjustment_compiler.{code}"
        super().__init__(self.code)
class RelationshipAdjustmentCompilation(FrozenModel):
    status: Literal["no_change", "candidate_recorded"]
    signal_id: str
    typed_proposal_id: str | None = None
    commit: CommitResult | None = None
class RelationshipAdjustmentCompiler:
    def __init__(self, *, ledger: LedgerPort) -> None:
        self._ledger = ledger
    @property
    def ledger(self) -> LedgerPort:
        return self._ledger
    def record(
        self, *, world_id: str, cursor: ProjectionCursor, signal_id: str
    ) -> RelationshipAdjustmentCompilation:
        if world_id != self._ledger.world_id:
            raise RelationshipAdjustmentCompilerError("world_mismatch")
        projection = self._ledger.project_at(cursor)
        signal = next((item for item in projection.relationship_signals if item.signal_id == signal_id), None)
        if signal is None:
            raise RelationshipAdjustmentCompilerError("signal_not_accepted")
        source_event = self._source_signal_event(signal=signal, projection=projection)
        self._require_claimed_trigger(
            projection=projection, signal_event=source_event, world_id=world_id
        )
        if self._is_consumed(signal_id=signal.signal_id, projection=projection):
            return RelationshipAdjustmentCompilation(status="no_change", signal_id=signal.signal_id)
        if projection.logical_time is None:
            raise RelationshipAdjustmentCompilerError("logical_time_missing")
        accepted = self._clip(signal.suggested_deltas)
        accepted = self._apply_unanswered_silence_cap(
            subject_ref=signal.subject_ref,
            deltas=accepted,
            projection=projection,
            logical_time=projection.logical_time,
        )
        accepted = self._apply_negative_burst_damping(
            subject_ref=signal.subject_ref,
            deltas=accepted,
            projection=projection,
            logical_time=projection.logical_time,
        )
        if not any(accepted.model_dump().values()):
            return RelationshipAdjustmentCompilation(status="no_change", signal_id=signal.signal_id)
        try:
            typed = self._compile(signal=signal, accepted_deltas=accepted, projection=projection)
        except ValueError as exc:
            if str(exc) == "relationship adjustment is a semantic no-op":
                return RelationshipAdjustmentCompilation(
                    status="no_change", signal_id=signal.signal_id
                )
            raise
        event = self._proposal_event(typed=typed, source_event=source_event, logical_time=projection.logical_time)
        commit = self._ledger.commit(
            [event],
            expected_world_revision=cursor.world_revision,
            expected_deliberation_revision=cursor.deliberation_revision,
            commit_id="commit:relationship-adjustment-compiler:"
            + _digest({"cursor": cursor.model_dump(mode="json"), "signal": signal.signal_id}),
        )
        return RelationshipAdjustmentCompilation(
            status="candidate_recorded", signal_id=signal.signal_id, typed_proposal_id=typed.proposal_id, commit=commit
        )
    @staticmethod
    def _clip(deltas: RelationshipVariableDeltas) -> RelationshipVariableDeltas:
        return RelationshipVariableDeltas(
            **{
                name: min(_DELTA_CAP_BP, max(-_DELTA_CAP_BP, getattr(deltas, name)))
                for name in type(deltas).model_fields
            }
        )
    def _latest_inbound_message_time(
        self, projection, *, subject_ref: str | None = None
    ) -> datetime | None:
        observations = getattr(projection, "message_observations", ()) or ()
        if not observations:
            return None
        if subject_ref is not None:
            matching = tuple(
                item
                for item in observations
                if getattr(item, "actor", None) in {None, subject_ref}
            )
            if matching:
                observations = matching
        latest_obs = max(observations, key=lambda item: item.world_revision)
        committed_refs = getattr(projection, "committed_world_event_refs", ()) or ()
        rev_idx = latest_obs.world_revision - 1
        if 0 <= rev_idx < len(committed_refs):
            ref = committed_refs[rev_idx]
            if (
                getattr(ref, "world_revision", None) == latest_obs.world_revision
                and getattr(ref, "payload_hash", None) == latest_obs.event_payload_hash
            ):
                ref_time = getattr(ref, "logical_time", None)
                if isinstance(ref_time, datetime):
                    return ref_time
        for ref in reversed(committed_refs):
            if (
                getattr(ref, "world_revision", None) == latest_obs.world_revision
                and getattr(ref, "payload_hash", None) == latest_obs.event_payload_hash
            ):
                ref_time = getattr(ref, "logical_time", None)
                if isinstance(ref_time, datetime):
                    return ref_time
        lookup = getattr(self._ledger, "lookup_event_commit", None)
        if not callable(lookup):
            return None
        located = lookup(latest_obs.source_event_id)
        if located is None:
            return None
        event, commit = located
        if commit.world_revision > projection.world_revision:
            return None
        return getattr(event, "logical_time", None)
    def _apply_unanswered_silence_cap(
        self,
        *,
        subject_ref: str,
        deltas: RelationshipVariableDeltas,
        projection,
        logical_time: datetime,
    ) -> RelationshipVariableDeltas:
        """Prevent independent background workers from double-charging one silence gap.

        When the counterpart (``user:*``) has not sent any new message for more
        than 30 minutes, overlapping background turns (appraisal / proactive /
        private reflection) share a single bounded cumulative negative budget
        (``-_SILENCE_WINDOW_MAX_NEGATIVE_BP`` per axis) until a new inbound
        message arrives. Direct reactions within 30 minutes of a user message,
        positive deltas, and synthetic ledgers with no message history remain
        completely uncapped.
        """
        if not subject_ref.startswith("user:"):
            return deltas
        raw_values = deltas.model_dump()
        if not any(value < 0 for value in raw_values.values()):
            return deltas
        last_inbound_at = self._latest_inbound_message_time(
            projection, subject_ref=subject_ref
        )
        if last_inbound_at is None:
            return deltas
        silence_start = last_inbound_at + _DIRECT_REACTION_WINDOW
        if logical_time <= silence_start:
            return deltas
        prior_negative_by_axis: dict[str, int] = {name: 0 for name in raw_values}
        for item in getattr(projection, "relationship_adjustments", ()) or ():
            if (
                item.operation != "adjust"
                or item.subject_ref != subject_ref
                or item.adjusted_at <= silence_start
            ):
                continue
            item_deltas = item.accepted_deltas.model_dump()
            for name, val in item_deltas.items():
                if val < 0:
                    prior_negative_by_axis[name] += abs(val)
        capped: dict[str, int] = {}
        for name, val in raw_values.items():
            if val < 0:
                remaining = max(0, _SILENCE_WINDOW_MAX_NEGATIVE_BP - prior_negative_by_axis[name])
                capped[name] = -min(abs(val), remaining)
            else:
                capped[name] = val
        return RelationshipVariableDeltas(**capped)
    def _apply_negative_burst_damping(
        self,
        *,
        subject_ref: str,
        deltas: RelationshipVariableDeltas,
        projection,
        logical_time: datetime,
    ) -> RelationshipVariableDeltas:
        """Apply symmetric rolling-window negative-burst damping across all subjects.

        Enforces two bounded negative budgets while leaving positive deltas
        (up to ``_DELTA_CAP_BP``) 100% untouched and strictly obeying
        ``relationship_reducers`` refinement (``abs(accepted) <= abs(proposed)``,
        never flipping sign or amplifying):

        1. Symmetric rolling 24h negative-burst cap (``-_NEGATIVE_BURST_24H_MAX_BP``
           per axis across both ``npc:*`` and ``user:*``): prevents a single
           negative hit or short burst from erasing weeks of ``+20..+50bp``
           gains, while genuine multi-day deterioration still moves the
           relationship down across separate 24h windows.
        2. Tightened unanswered-silence cap (``-_SILENCE_GAP_BURST_MAX_NEGATIVE_BP``
           per axis for ``user:*`` once more than 30 minutes have elapsed since
           the latest inbound user message): prevents one quiet day from
           tanking ``reliability_bp`` to zero, while repeated multi-day neglect
           still accumulates across separate silence gaps.
        """
        raw_values = deltas.model_dump()
        if not any(value < 0 for value in raw_values.values()):
            return deltas
        burst_window_start = logical_time - _NEGATIVE_BURST_WINDOW
        prior_24h_negative: dict[str, int] = {name: 0 for name in raw_values}
        silence_start: datetime | None = None
        if subject_ref.startswith("user:"):
            last_inbound_at = self._latest_inbound_message_time(
            projection, subject_ref=subject_ref
        )
            if last_inbound_at is not None:
                candidate_silence_start = last_inbound_at + _DIRECT_REACTION_WINDOW
                if logical_time > candidate_silence_start:
                    silence_start = candidate_silence_start
        prior_silence_negative: dict[str, int] = {name: 0 for name in raw_values}
        for item in getattr(projection, "relationship_adjustments", ()) or ():
            if item.operation != "adjust" or item.subject_ref != subject_ref:
                continue
            adjusted_at = getattr(item, "adjusted_at", None)
            if not isinstance(adjusted_at, datetime) or adjusted_at > logical_time:
                continue
            in_burst_window = adjusted_at > burst_window_start
            in_silence_gap = silence_start is not None and adjusted_at > silence_start
            if not in_burst_window and not in_silence_gap:
                continue
            item_deltas = item.accepted_deltas.model_dump()
            for name, val in item_deltas.items():
                if val < 0:
                    magnitude = abs(val)
                    if in_burst_window:
                        prior_24h_negative[name] += magnitude
                    if in_silence_gap:
                        prior_silence_negative[name] += magnitude
        capped: dict[str, int] = {}
        for name, val in raw_values.items():
            if val < 0:
                remaining = max(0, _NEGATIVE_BURST_24H_MAX_BP - prior_24h_negative[name])
                if silence_start is not None:
                    silence_remaining = max(
                        0, _SILENCE_GAP_BURST_MAX_NEGATIVE_BP - prior_silence_negative[name]
                    )
                    remaining = min(remaining, silence_remaining)
                capped[name] = -min(abs(val), remaining)
            else:
                capped[name] = val
        return RelationshipVariableDeltas(**capped)
    def _compile(self, *, signal, accepted_deltas, projection) -> RelationshipProposalProjection:
        identity = _digest(
            {
                "contract": _CONTRACT,
                "signal_id": signal.signal_id,
                "signal_event": signal.origin.accepted_event_ref,
            }
        )
        proposal_id = f"proposal:relationship-adjustment:{identity}"
        change_id = f"change:relationship-adjustment:{identity}"
        transition_id = f"transition:relationship-adjustment:{identity}"
        preview = preview_relationship_slow_variable_adjustment(
            states=projection.relationship_states,
            history=projection.relationship_adjustments,
            signals=projection.relationship_signals,
            subject_ref=signal.subject_ref,
            signal_refs=(signal.signal_id,),
            proposed_deltas=signal.suggested_deltas,
            accepted_deltas=accepted_deltas,
            logical_time=projection.logical_time,
        )
        mutation: dict[str, object] = {
            "change_id": change_id,
            "transition_id": transition_id,
            "expected_entity_revision": preview.expected_entity_revision,
            "evidence_refs": signal.evidence_refs,
            "policy_refs": _POLICY_REFS,
            "acceptance_id": f"acceptance:relationship-adjustment:{identity}",
            "proposal_id": proposal_id,
            "evaluated_world_revision": projection.world_revision,
            "accepted_change_hash": "0" * 64,
            "relationship_id": preview.relationship_id,
            "subject_ref": signal.subject_ref,
            "adjustment_id": f"adjustment:relationship:{identity}",
            "operation": "adjust",
            "signal_refs": (signal.signal_id,),
            "proposed_deltas": signal.suggested_deltas.model_dump(mode="json"),
            "accepted_deltas": accepted_deltas.model_dump(mode="json"),
            "variables_before": preview.variables_before.model_dump(mode="json"),
            "variables_after": preview.variables_after.model_dump(mode="json"),
            "stage_before": preview.stage_before,
            "stage_after": preview.stage_after,
            "hysteresis_before": preview.hysteresis_before.model_dump(mode="python"),
            "hysteresis_after": preview.hysteresis_after.model_dump(mode="python"),
            "commitment_refs": preview.commitment_refs,
            "confidence_bp": signal.confidence_bp,
            "persistence": signal.persistence,
            "contradiction_group_ref": signal.contradiction_group_ref,
            "rationale_code": signal.rationale_code,
            "policy_version": preview.policy_version,
            "policy_digest": preview.policy_digest,
            "adjusted_at": projection.logical_time,
            "compensates_adjustment_id": None,
        }
        mutation["accepted_change_hash"] = relationship_mutation_hash(mutation)
        mutation = RelationshipSlowVariableAdjustedPayload.model_validate(
            mutation
        ).model_dump(mode="json")
        return RelationshipProposalProjection(
            proposal_id=proposal_id,
            proposal_encoding="typed-authority-v1",
            authority_contract_ref="proposal-contract:relationship.1",
            transition_kind="adjust",
            change_id=change_id,
            transition_id=transition_id,
            evaluated_world_revision=projection.world_revision,
            expected_entity_revision=preview.expected_entity_revision,
            proposed_change_hash=str(mutation["accepted_change_hash"]),
            evidence_refs=signal.evidence_refs,
            policy_refs=_POLICY_REFS,
            proposed_mutation=RelationshipProposedMutation(
                event_type="RelationshipSlowVariableAdjusted", payload_json=_canonical(mutation)
            ),
        )
    def _source_signal_event(self, *, signal, projection) -> WorldEvent:
        located = self._ledger.lookup_event_commit(signal.origin.accepted_event_ref)
        if located is None or located[0].event_type != "RelationshipSignalAccepted":
            raise RelationshipAdjustmentCompilerError("signal_event_unavailable")
        event, commit = located
        if commit.world_revision > projection.world_revision:
            raise RelationshipAdjustmentCompilerError("signal_event_outside_cursor")
        return event
    @staticmethod
    def _require_claimed_trigger(*, projection, signal_event: WorldEvent, world_id: str) -> None:
        trigger_id = relationship_adjustment_trigger_id(
            world_id=world_id, signal_event_id=signal_event.event_id
        )
        process = next(
            (item for item in projection.trigger_processes if item.trigger_id == trigger_id),
            None,
        )
        if (
            process is None
            or process.process_kind != "relationship_adjustment"
            or process.state != "claimed"
            or process.source_evidence_ref != signal_event.event_id
        ):
            raise RelationshipAdjustmentCompilerError("adjustment_trigger_not_claimed")
    @staticmethod
    def _is_consumed(*, signal_id: str, projection) -> bool:
        return any(
            item.operation == "adjust" and signal_id in item.signal_refs
            for item in projection.relationship_adjustments
        )
    def _proposal_event(self, *, typed: RelationshipProposalProjection, source_event: WorldEvent, logical_time) -> WorldEvent:
        payload = typed.model_dump(mode="json")
        identity = domain_idempotency_key(event_type="ProposalRecorded", world_id=self._ledger.world_id, payload=payload)
        if identity is None:
            raise RelationshipAdjustmentCompilerError("event_identity_missing")
        return WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id="event:relationship-adjustment-proposal:" + _digest({"world": self._ledger.world_id, "proposal": typed.proposal_id}),
            world_id=self._ledger.world_id,
            event_type="ProposalRecorded",
            logical_time=logical_time,
            created_at=source_event.created_at,
            actor="world-v2:relationship-adjustment-compiler",
            source="world-v2:relationship-adjustment-compiler",
            trace_id=source_event.trace_id,
            causation_id=source_event.event_id,
            correlation_id=source_event.correlation_id,
            idempotency_key=identity,
            payload=payload,
        )
__all__ = [
    "RelationshipAdjustmentCompilation",
    "RelationshipAdjustmentCompiler",
    "RelationshipAdjustmentCompilerError",
    "relationship_adjustment_mutation_event_id",
]
