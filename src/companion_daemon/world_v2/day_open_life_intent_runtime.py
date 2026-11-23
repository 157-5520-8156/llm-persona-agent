"""Derive private Plans from the exact audited day-open role decision.
Neither the bridge nor the accepting runtime authors an intention. The bridge
is inert; acceptance and replay re-prove its complete original role/model,
capability, Clock and local-day bindings before permitting ActivityPlanned.
"""
from __future__ import annotations
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import lru_cache
import json
from zoneinfo import ZoneInfo
from .day_open_life_intent_contract import (
    DAY_OPEN_CHOICE_CONTRACT,
    AGENDA_CHOICE_CONTRACT,
    CONTINUITY_CHOICE_CONTRACT,
    DAY_OPEN_LIFE_AGENDA_REGISTRY_VERSION,
    DayOpenAgendaChoice,
    DayOpenLifeAgendaPayload,
    DAY_OPEN_LIFE_INTENT_POLICY_REF,
    DAY_OPEN_LIFE_INTENT_REGISTRY_VERSION,
    DayOpenActivityCapability,
    DayOpenLifeIntentOrigin,
    DayOpenLifeIntentPayload,
    canonical_json,
    day_open_opportunity_ref,
    digest,
)
from .chat_life_intent_contract import LifeIntentDraft
from .event_identity import domain_idempotency_key
from .life_events import ActivityPlannedPayload
from .projection_lookup import lookup_first
from .role_life_intent_reader import RoleLifeIntentActivityReader
from .schemas import DueWindow, EvidenceRef, PlanStateProjection, ProjectionCursor, WorldEvent
from .shanghai_weather import get_shanghai_weather_summary
SOURCE = "world-v2:day-open-life-intent"
PLAN_PREFIX = "plan:day-open-life-intent:"
EVENT_PREFIX = "event:day-open-life-intent:"
PURPOSE = "activity_lifecycle_choice"
class DayOpenLifeIntentError(ValueError):
    def __init__(self, code: str):
        self.code = "day_open_life_intent." + code
        super().__init__(self.code)
def day_open_life_plan_id(*, world_id: str, actor_ref: str, day_key: str, completion_source=None, reconsideration_ref=None) -> str:
    if reconsideration_ref is not None:
        return PLAN_PREFIX + digest([world_id, actor_ref, reconsideration_ref])
    if completion_source is not None:
        return PLAN_PREFIX + digest([world_id, actor_ref, "activity-completed", completion_source.event_ref])
    return PLAN_PREFIX + digest([world_id, actor_ref, day_key])
def _role_material(result, capability_payload, *, world_id):
    from .character_interior.contracts import InnerDecision
    result = InnerDecision.model_validate_json(result.model_dump_json())
    capability = DayOpenActivityCapability.model_validate_json(canonical_json(capability_payload))
    supplied = capability.self_directed_intent
    sources = tuple(sorted({supplied.first_clock_ref, supplied.selected_clock_ref} | (
        {supplied.completion_source.event_ref} if supplied.completion_source is not None else set()
    )))
    decision = result.decision
    if (
        result.status != "decided"
        or not isinstance(decision, dict)
        or decision.get("contract") != "character-interior-purpose-decision.1"
        or decision.get("purpose") != PURPOSE
        or not isinstance(decision.get("capability_ref"), str)
        or not decision["capability_ref"]
        or decision.get("capability_payload_hash") != "sha256:" + digest(capability_payload)
        or tuple(decision.get("source_refs", ())) != sources
        or supplied.opportunity_ref != day_open_opportunity_ref(
            world_id=world_id, actor_ref=result.actor_ref, day_key=supplied.day_key,
            first_clock_ref=supplied.first_clock_ref,
            completion_source=supplied.completion_source,
            reconsideration_ref=supplied.reconsideration_ref,
        )
    ):
        raise DayOpenLifeIntentError("role_capability_binding_invalid")
    payload = decision.get("payload")
    from .day_open_life_intent_contract import RECONSIDER_CHOICE_CONTRACT, DayOpenReconsiderChoice
    management = capability.contract.endswith(".9")
    continuity = capability.contract.endswith(".8")
    agenda = capability.contract.endswith((".6", ".7", ".8", ".9"))
    current = agenda or capability.contract.endswith(".5")
    if not isinstance(payload, dict) or payload.get("contract") != (
        "character-interior-activity-lifecycle-choice.6" if management else CONTINUITY_CHOICE_CONTRACT if continuity else AGENDA_CHOICE_CONTRACT if agenda else RECONSIDER_CHOICE_CONTRACT if current else DAY_OPEN_CHOICE_CONTRACT
    ):
        raise DayOpenLifeIntentError("role_contract_invalid")
    if management and payload.get("decision") == "continue_existing":
        from .day_open_life_intent_contract import validate_continuation_choice
        validate_continuation_choice({k:v for k,v in payload.items() if k!="contract"},capability.plan_management["plans"])
        return result,capability,None
    if management and payload.get("decision") == "manage_plan":
        from .day_open_life_intent_contract import DayOpenPlanChoice
        from .world_plan_management import validate_choice
        selected=DayOpenPlanChoice.model_validate_json(canonical_json({k:v for k,v in payload.items() if k != "contract"}))
        validate_choice(selected.plan_response,capability.plan_management)
        return result,capability,None
    if continuity and payload.get("decision") == "continue_existing":
        from .day_open_life_intent_contract import validate_continuation_choice
        validate_continuation_choice({k: v for k, v in payload.items() if k != "contract"},
                                     [p.model_dump(mode="json") for p in capability.existing_plans])
        return result, capability, None
    if current and payload.get("decision") == "reconsider":
        DayOpenReconsiderChoice.model_validate({k: v for k, v in payload.items() if k != "contract"})
        return result, capability, None
    if payload.get("decision") == "no_op" and (
        set(payload) <= {"contract", "decision", "life_intent"}
        and payload.get("life_intent") is None
    ):
        return result, capability, None
    if agenda:
        choice = DayOpenAgendaChoice.model_validate_json(canonical_json(
            {k: v for k, v in payload.items() if k != "contract"}
        ))
        return result, capability, choice.life_intents
    if set(payload) != {"contract", "decision", "life_intent"} or (
        payload.get("decision") != "self_directed_intent"
    ):
        raise DayOpenLifeIntentError("explicit_intent_missing")
    intent = LifeIntentDraft.model_validate_json(canonical_json(payload["life_intent"]))
    return result, capability, (intent,)
def materialize_day_open_proposal(result, capability_payload, *, world_id: str):
    from .proposal_envelope import (
        CanonicalTypedPayload, DecisionProposal, ProposalEvidenceRef, TypedChange,
    )
    result, capability, intents = _role_material(result, capability_payload, world_id=world_id)
    if intents is None:
        return None
    supplied = capability.self_directed_intent
    source_material = {
        supplied.first_clock_ref: (supplied.first_clock_world_revision, supplied.first_clock_payload_hash),
        supplied.selected_clock_ref: (
            supplied.selected_clock_world_revision, supplied.selected_clock_payload_hash
        ),
    }
    if supplied.completion_source is not None:
        source = supplied.completion_source
        source_material[source.event_ref] = (source.world_revision, source.payload_hash)
    evidence = tuple(
        ProposalEvidenceRef(
            ref_id=ref, evidence_kind="committed_world_event", source_world_revision=revision,
            immutable_hash="sha256:" + hash_,
        )
        for ref, (revision, hash_) in sorted(source_material.items())
    )
    identity = digest(result.model_dump(mode="json"))
    agenda = capability.contract.endswith((".6", ".7", ".8", ".9"))
    payload = (DayOpenLifeAgendaPayload if agenda else DayOpenLifeIntentPayload)(
        **({"life_intents": intents} if agenda else intents[0].model_dump(mode="json")),
        actor_ref=result.actor_ref,
        role_decision_json=canonical_json(result.model_dump(mode="json")),
        capability_payload_json=canonical_json(capability_payload),
    )
    return DecisionProposal(
        proposal_id="proposal:day-open-life-intent:" + identity,
        schema_registry_version=(DAY_OPEN_LIFE_AGENDA_REGISTRY_VERSION if agenda
                                 else DAY_OPEN_LIFE_INTENT_REGISTRY_VERSION),
        trigger_ref=supplied.selected_clock_ref,
        evaluated_world_revision=result.cursor.world_revision,
        evidence_refs=evidence,
        proposed_changes=(TypedChange(
            change_id="change:day-open-life-intent:" + identity,
            target_id=day_open_life_plan_id(
                world_id=world_id, actor_ref=result.actor_ref, day_key=supplied.day_key,
                completion_source=supplied.completion_source,
                reconsideration_ref=supplied.reconsideration_ref,
            ),
            kind="day_open_life_intent", transition="plan", expected_entity_revision=0,
            evidence_refs=tuple(item.ref_id for item in evidence),
            policy_refs=(DAY_OPEN_LIFE_INTENT_POLICY_REF,),
            payload=CanonicalTypedPayload.from_value(
                payload_schema="day_open_life_intent.v2" if agenda else "day_open_life_intent.v1",
                value=payload.model_dump(mode="json"),
            ),
        ),),
        confidence=10_000, brief_rationale=result.summary[:240],
        behavior_tendency="self_directed_intent", stance="role_authored",
        display_strategy="withhold", timing_choice="silent",
    )
@lru_cache(maxsize=1024)
def _parsed_day_open_proposal(world_id: str, owner_actor_ref: str, proposal_json: str, proposal_hash: str):
    from .character_interior.contracts import InnerDecision
    from .proposal_envelope import DecisionProposal, validate_proposal_envelope
    proposal = validate_proposal_envelope(json.loads(proposal_json))
    if not isinstance(proposal, DecisionProposal) or any((
        proposal.schema_registry_version not in {DAY_OPEN_LIFE_INTENT_REGISTRY_VERSION, DAY_OPEN_LIFE_AGENDA_REGISTRY_VERSION},
        proposal.proposal_hash != proposal_hash,
        len(proposal.proposed_changes) != 1,
        proposal.proposed_changes[0].kind != "day_open_life_intent",
    )):
        raise DayOpenLifeIntentError("proposal_binding_invalid")
    change = proposal.proposed_changes[0]
    agenda = change.payload.payload_schema == "day_open_life_intent.v2"
    payload = (DayOpenLifeAgendaPayload if agenda else DayOpenLifeIntentPayload).model_validate_json(change.payload.canonical_json)
    result = InnerDecision.model_validate_json(payload.role_decision_json)
    capability_payload = json.loads(payload.capability_payload_json)
    result, capability, intents = _role_material(result, capability_payload, world_id=world_id)
    if payload.actor_ref != owner_actor_ref or result.actor_ref != owner_actor_ref:
        raise DayOpenLifeIntentError("actor_mismatch")
    if proposal != materialize_day_open_proposal(result, capability_payload, world_id=world_id):
        raise DayOpenLifeIntentError("derived_proposal_mismatch")
    return proposal, change, agenda, payload, result, capability, intents
@lru_cache(maxsize=1024)
def _verified_day_open_audit_pair(
    world_id: str,
    owner_actor_ref: str,
    proposal_json: str,
    proposal_hash: str,
    audit_json: str,
    audit,
    model,
):
    from .character_interior.audit import recorded_character_interior_lineage
    from .character_interior.run_result import CausalOpportunityRuntime
    from .proposal_audit_schemas import RecordedModelResultAudit
    proposal, change, agenda, payload, result, capability, intents = _parsed_day_open_proposal(
        world_id, owner_actor_ref, proposal_json, proposal_hash
    )
    supplied = capability.self_directed_intent
    recorded = RecordedModelResultAudit.model_validate_json(audit_json)
    identity = CausalOpportunityRuntime(
        world_id=world_id, actor_ref=owner_actor_ref, purpose=PURPOSE,
    ).identity_for_refs(
        tuple(result.decision["source_refs"]),
        epoch=supplied.opportunity_ref + f":attempt:{supplied.attempt_ordinal}",
    )
    expected_lineage = recorded_character_interior_lineage(
        result, purpose=PURPOSE, subject_ref=result.opportunity_ref,
        capability_ref=result.decision["capability_ref"], causal_opportunity=identity,
    )
    context = recorded.decision_context
    if any((
        recorded.character_interior_lineage != expected_lineage,
        recorded.status != "proposal_validated",
        model.capsule_id != result.snapshot_hash,
        model.model_call_id != result.author_lineage.model_call_id,
        model.attempt_id != result.inner_turn_id,
        model.evaluated_world_revision != result.cursor.world_revision,
        context is None,
    )) or context.model_dump(mode="json") != {
        "context_contract": "model-decision-context.1",
        "decision_subject_hash": digest(result.model_dump(mode="json")),
        **result.cursor.model_dump(mode="json"),
    }:
        raise DayOpenLifeIntentError("original_role_audit_invalid")
    for item in (audit, model):
        if item.event_payload_hash != digest(
            item.model_dump(mode="json", exclude={"event_ref", "event_payload_hash"})
        ):
            raise DayOpenLifeIntentError("audit_event_hash_invalid")
    return proposal, change, agenda, payload, result, capability, intents
def _derive_day_open_life_plans(*, state, world_id: str, proposal_id: str, owner_actor_ref: str):
    audit = lookup_first(state.proposal_audits, "proposal_id", proposal_id)
    if audit is None:
        raise DayOpenLifeIntentError("proposal_missing")
    proposal, change, agenda, payload, result, capability, intents = _parsed_day_open_proposal(
        world_id, owner_actor_ref, audit.proposal_json, audit.proposal_hash
    )
    supplied = capability.self_directed_intent
    model = lookup_first(state.model_result_audits, "model_result_ref", audit.model_result_ref)
    if model is None or any(
        getattr(model, field) != getattr(audit, field)
        for field in (
            "proposal_hash", "model_call_id", "attempt_id", "capsule_id", "trigger_ref",
            "deliberation_result_id", "evaluated_world_revision",
        )
    ) or model.audit_contract != "model-result-audit.7" or (
        model.attempt_index != 0 or model.attempt_count != 1
    ):
        raise DayOpenLifeIntentError("model_binding_invalid")
    _verified_day_open_audit_pair(
        world_id,
        owner_actor_ref,
        audit.proposal_json,
        audit.proposal_hash,
        model.audit_json,
        audit,
        model,
    )
    completion = supplied.completion_source
    if completion is not None:
        from .activity_continuation_source import validate_completion_source
        validate_completion_source(
            state, completion, actor_ref=owner_actor_ref, cursor_revision=result.cursor.world_revision,
        )
    for declared in proposal.evidence_refs:
        source = lookup_first(state.committed_world_event_refs, "event_id", declared.ref_id)
        if completion is not None and declared.ref_id == completion.event_ref:
            if (declared.source_world_revision != completion.world_revision
                    or declared.immutable_hash != "sha256:" + completion.payload_hash):
                raise DayOpenLifeIntentError("completion_source_invalid")
            continue
        if source is None or any((
            source.event_type != "ClockAdvanced",
            source.world_revision != declared.source_world_revision,
            "sha256:" + source.payload_hash != declared.immutable_hash,
            source.world_revision > result.cursor.world_revision,
            source.logical_time.astimezone(ZoneInfo(supplied.timezone_name)).date().isoformat()
            != supplied.day_key,
        )):
            raise DayOpenLifeIntentError("clock_source_invalid")
    selected = lookup_first(state.committed_world_event_refs, "event_id", supplied.selected_clock_ref)
    if selected is None:
        raise DayOpenLifeIntentError("clock_source_invalid")
    if completion is not None:
        comp_event = lookup_first(state.committed_world_event_refs, "event_id", completion.event_ref)
        if comp_event is not None and comp_event.logical_time > selected.logical_time:
            raise DayOpenLifeIntentError("completion_source_is_in_future")
    selected_head = lookup_first(state.committed_world_event_refs, "world_revision", result.cursor.world_revision)
    if selected_head is None or selected_head.logical_time != selected.logical_time:
        raise DayOpenLifeIntentError("selection_clock_invalid")
    return _built_day_open_life_plans(
        world_id,
        owner_actor_ref,
        audit,
        model,
        selected,
    )
@lru_cache(maxsize=1024)
def _built_day_open_life_plans(world_id: str, owner_actor_ref: str, audit, model, selected):
    proposal, change, agenda, payload, result, capability, intents = _parsed_day_open_proposal(
        world_id, owner_actor_ref, audit.proposal_json, audit.proposal_hash
    )
    supplied = capability.self_directed_intent
    completion = supplied.completion_source
    origin = DayOpenLifeIntentOrigin(
        contract=("day-open-life-intent-origin.5" if capability.contract.endswith((".7", ".8", ".9")) else
                  "day-open-life-intent-origin.4" if agenda else
                  "day-open-life-intent-origin.3" if capability.contract.endswith(".5") else
                  "day-open-life-intent-origin.2" if completion else "day-open-life-intent-origin.1"),
        agenda_index=0 if agenda else None,
        reconsideration_ref=supplied.reconsideration_ref,
        completion_source=completion,
        world_id=world_id, actor_ref=owner_actor_ref, opportunity_ref=supplied.opportunity_ref,
        day_key=supplied.day_key, timezone_name=supplied.timezone_name,
        first_clock_ref=supplied.first_clock_ref,
        first_clock_world_revision=supplied.first_clock_world_revision,
        first_clock_payload_hash=supplied.first_clock_payload_hash,
        source_event_ref=selected.event_id, source_world_revision=selected.world_revision,
        source_payload_hash=selected.payload_hash, attempt_ordinal=supplied.attempt_ordinal,
        selected_at=selected.logical_time, evaluated_cursor=result.cursor.model_dump(),
        evaluated_world_revision=result.cursor.world_revision,
        capability_ref=result.decision["capability_ref"],
        capability_payload_hash=result.decision["capability_payload_hash"],
        proposal_id=audit.proposal_id, proposal_event_ref=audit.event_ref,
        proposal_payload_hash=audit.event_payload_hash, proposal_hash=audit.proposal_hash,
        change_id=change.change_id, model_result_ref=model.model_result_ref,
        model_result_payload_hash=model.event_payload_hash, model_call_id=model.model_call_id,
        inner_turn_id=result.inner_turn_id, role_opportunity_ref=result.opportunity_ref,
        snapshot_id=result.snapshot_id, snapshot_hash=result.snapshot_hash,
    )
    evidence = tuple(EvidenceRef(
        ref_id=item.ref_id, evidence_type="committed_world_event", claim_purpose="future_plan",
        source_world_revision=item.source_world_revision,
        immutable_hash=item.immutable_hash.removeprefix("sha256:"),
    ) for item in proposal.evidence_refs)
    plans = []
    for index, intent in enumerate(intents):
        plan_id = change.target_id if index == 0 else PLAN_PREFIX + digest([change.target_id, index])
        suffix = plan_id.removeprefix(PLAN_PREFIX)
        item_origin = origin.model_copy(update={"agenda_index": index}) if agenda else origin
        starts = origin.selected_at + timedelta(seconds=intent.start_after_seconds)
        plans.append((ActivityPlannedPayload(
            change_id=change.change_id, transition_id="transition:day-open-life-intent:" + suffix,
            expected_entity_revision=0, evidence_refs=evidence,
            policy_refs=(DAY_OPEN_LIFE_INTENT_POLICY_REF,), day_open_intent_origin=item_origin,
            plan=PlanStateProjection(
                plan_id=plan_id, activity_id="activity:day-open-life-intent:" + suffix,
                entity_revision=1, activity_kind="self_directed." + digest(intent.intention)[:24],
                evidence_refs=evidence, status="planned", importance_bp=intent.importance_bp,
                scheduled_window=DueWindow(
                    opens_at=starts, closes_at=starts + timedelta(seconds=intent.duration_seconds),
                ),
                participant_refs=(), location_ref=None, privacy_class="private",
                owner_actor_ref=owner_actor_ref,
            ),
        ), intent))
    return tuple(plans)
def derive_day_open_life_plan(*, state, world_id: str, proposal_id: str,
                             owner_actor_ref: str, plan_id: str | None = None):
    plans = _derive_day_open_life_plans(
        state=state, world_id=world_id, proposal_id=proposal_id, owner_actor_ref=owner_actor_ref,
    )
    if plan_id is None and len(plans) == 1:
        return plans[0]
    matches = [item for item in plans if item[0].plan.plan_id == plan_id]
    if len(matches) != 1:
        raise DayOpenLifeIntentError("agenda_item_missing")
    return matches[0]
def validate_day_open_life_plan_event(*, state, event: WorldEvent, payload: ActivityPlannedPayload):
    if not (
        event.source == SOURCE or event.event_id.startswith(EVENT_PREFIX)
        or payload.plan.plan_id.startswith(PLAN_PREFIX) or payload.day_open_intent_origin is not None
    ):
        return
    origin = payload.day_open_intent_origin
    if origin is None:
        raise DayOpenLifeIntentError("origin_missing")
    expected, _ = derive_day_open_life_plan(
        state=state, world_id=event.world_id, proposal_id=origin.proposal_id,
        owner_actor_ref=event.actor, plan_id=payload.plan.plan_id,
    )
    if any((
        payload != expected, event.source != SOURCE,
        event.event_id != EVENT_PREFIX + expected.plan.plan_id.removeprefix(PLAN_PREFIX),
        event.causation_id != origin.proposal_event_ref,
    )):
        raise DayOpenLifeIntentError("plan_authority_mismatch")
@dataclass(frozen=True)
class DayOpenLifePlanMaterial:
    character_intention: str
    origin: DayOpenLifeIntentOrigin
class DayOpenLifeIntentRuntime:
    def __init__(self, *, ledger, owner_actor_ref: str):
        if not owner_actor_ref:
            raise ValueError("day-open life intent needs an owner")
        self.ledger = ledger
        self._owner = owner_actor_ref
    def accept(self, *, world_id: str, audit_cursor: ProjectionCursor, proposal_id: str):
        if world_id != self.ledger.world_id:
            raise DayOpenLifeIntentError("world_mismatch")
        pinned = self.ledger.project_at(audit_cursor)
        plans = _derive_day_open_life_plans(
            state=pinned, world_id=world_id, proposal_id=proposal_id, owner_actor_ref=self._owner,
        )
        origin = plans[0][0].day_open_intent_origin
        self._validate_original_catalog(pinned, origin)
        for event_ref, hash_ in (
            (origin.proposal_event_ref, origin.proposal_payload_hash),
            (next(x.event_ref for x in pinned.model_result_audits
                  if x.model_result_ref == origin.model_result_ref), origin.model_result_payload_hash),
        ):
            located = self.ledger.lookup_event_commit(event_ref)
            if located is None or any((
                located[0].world_id != world_id, located[0].payload_hash != hash_,
                located[1].ledger_sequence > audit_cursor.ledger_sequence,
            )):
                raise DayOpenLifeIntentError("audit_commit_unavailable")
        projection = self.ledger.project()
        suffix = plans[0][0].plan.plan_id.removeprefix(PLAN_PREFIX)
        located = [self.ledger.lookup_event_commit(EVENT_PREFIX + p.plan.plan_id.removeprefix(PLAN_PREFIX))
                   for p, _ in plans]
        if any(item is not None for item in located):
            if not all(item is not None for item in located):
                raise DayOpenLifeIntentError("effect_identity_conflict")
            for (payload, _), existing in zip(plans, located, strict=True):
                original = ActivityPlannedPayload.model_validate_json(existing[0].payload_json)
                validate_day_open_life_plan_event(state=projection, event=existing[0], payload=original)
                if original != payload or existing[1] != located[0][1]:
                    raise DayOpenLifeIntentError("effect_identity_conflict")
            return located[0][1]
        if projection.logical_time is None:
            raise DayOpenLifeIntentError("clock_unavailable")
        source_event = self.ledger.lookup_event_commit(origin.proposal_event_ref)[0]
        events = []
        for payload, _ in plans:
            value = payload.model_dump(mode="json")
            event = WorldEvent.from_payload(
                schema_version="world-v2.1",
                event_id=EVENT_PREFIX + payload.plan.plan_id.removeprefix(PLAN_PREFIX), world_id=world_id,
                event_type="ActivityPlanned", logical_time=projection.logical_time,
                created_at=source_event.created_at, actor=self._owner, source=SOURCE,
                trace_id=source_event.trace_id, causation_id=origin.proposal_event_ref,
                correlation_id=source_event.correlation_id,
                idempotency_key=domain_idempotency_key(
                    event_type="ActivityPlanned", world_id=world_id, payload=value,
                ), payload=value,
            )
            validate_day_open_life_plan_event(state=projection, event=event, payload=payload)
            events.append(event)
        return self.ledger.commit_at_cursor(
            tuple(events), expected_cursor=ProjectionCursor(
                world_revision=projection.world_revision,
                deliberation_revision=projection.deliberation_revision,
                ledger_sequence=projection.ledger_sequence,
            ), commit_id="commit:day-open-life-intent:" + suffix,
        )
    def _validate_original_catalog(self, state, origin):
        from .life_ecology_activity import ActivityOpeningCatalog
        audit = next(x for x in state.proposal_audits if x.proposal_id == origin.proposal_id)
        change = json.loads(audit.proposal_json)["proposed_changes"][0]
        declared = json.loads(json.loads(change["payload"]["canonical_json"])["capability_payload_json"])
        original = self.ledger.project_at(ProjectionCursor(**origin.evaluated_cursor.model_dump()))
        catalog = ActivityOpeningCatalog(
            owner_actor_ref=self._owner, catalog_version=declared["catalog_version"],
        ).openings_for(projection=original, wake_event_ref=origin.source_event_ref)
        permitted = {"no_openings"}
        if origin.contract in {"day-open-life-intent-origin.3", "day-open-life-intent-origin.4"} and origin.reconsideration_ref is not None:
            permitted.add("openings_available")
        if origin.contract == "day-open-life-intent-origin.5":
            permitted.update({"openings_available", "blocked_by_missing_capability"})
        if catalog.status not in permitted or catalog.catalog_hash != declared["catalog_hash"]:
            raise DayOpenLifeIntentError("original_catalog_invalid")
    def read_for_plan(self, *, plan_id: str):
        if not plan_id.startswith(PLAN_PREFIX):
            return None
        located = self.ledger.lookup_event_commit(EVENT_PREFIX + plan_id.removeprefix(PLAN_PREFIX))
        if located is None:
            return None
        payload = ActivityPlannedPayload.model_validate_json(located[0].payload_json)
        state = self.ledger.project()
        validate_day_open_life_plan_event(state=state, event=located[0], payload=payload)
        if payload.plan.owner_actor_ref != self._owner:
            return None
        _, intent = derive_day_open_life_plan(
            state=state, world_id=self.ledger.world_id,
            proposal_id=payload.day_open_intent_origin.proposal_id, owner_actor_ref=self._owner, plan_id=plan_id,
        )
        return DayOpenLifePlanMaterial(intent.intention, payload.day_open_intent_origin)
class _DayOpenLifeIntentReader(RoleLifeIntentActivityReader):
    def __init__(self, *, ledger):
        super().__init__(
            ledger=ledger, plan_prefix=PLAN_PREFIX, event_prefix=EVENT_PREFIX,
            origin_field="day_open_intent_origin", derive=derive_day_open_life_plan,
            validate=validate_day_open_life_plan_event,
        )
class DayOpenLifeIntentPlannedReader(_DayOpenLifeIntentReader):
    def read_planned_plan(self, **kwargs):
        return self._read(**kwargs, status="planned")
class DayOpenLifeIntentActiveReader(_DayOpenLifeIntentReader):
    def read_active_plan(self, **kwargs):
        return self._read(**kwargs, status="active")
class DayOpenLifeIntentCompletedReader(_DayOpenLifeIntentReader):
    def read_completed_plan(self, **kwargs):
        return self._read(**kwargs, status="completed")


COUNTERPART_WORLD_LEAD_FACETS: frozenset[str] = frozenset(
    {
        "shared_wishlist",
        "counterpart_portrait",
        "open_curiosity",
        "personal_taste",
        "personal_longing",
        "shared_callback",
    }
)
_COUNTERPART_LEAD_FACET_PREFIXES: tuple[str, ...] = (
    "shared_wishlist",
    "counterpart",
    "open_curiosity",
    "personal_taste",
    "personal_longing",
    "shared_callback",
)
COUNTERPART_WORLD_LEAD_NOTE = (
    "对方聊起过的书/影/去处/建议与共同畅想——仅为她世界里已知的低干扰客观线索，"
    "不证明已发生或已采纳，也绝不预设她的态度或行动；她完全自主决定要不要去看、去逛、采纳、婉拒或忘了。"
)


def _lead_field(item: object, key: str, default: object = None) -> object:
    if isinstance(item, Mapping):
        return item.get(key, default)
    return getattr(item, key, default)


def _is_counterpart_lead_facet(facet: str) -> bool:
    normalized = facet.strip().casefold()
    if not normalized:
        return False
    return normalized in COUNTERPART_WORLD_LEAD_FACETS or normalized.startswith(
        _COUNTERPART_LEAD_FACET_PREFIXES
    )


def _iso_text(value: object) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def extract_counterpart_world_leads(
    *,
    projection: object = None,
    context: Mapping[str, object] | None = None,
    understandings: Sequence[object] | None = None,
    actor_ref: str = "agent:companion",
    limit: int = 10,
) -> tuple[dict[str, object], ...]:
    """Read-only, zero-keyword projection of counterpart leads into offline life/outlook context.

    Extracts recent counterpart recommendations, suggestions, shared wishes, and
    evolving taste/curiosity leads solely from committed ``relevant_facts``
    (counterpart-subjected or counterpart-observation-anchored) and committed
    ``memory_understandings`` (``shared_wishlist`` / ``counterpart_portrait`` /
    ``open_curiosity`` / ``personal_taste`` / ``personal_longing`` /
    ``shared_callback``). Never inspects prose keywords and never prescribes
    character action.
    """
    if limit <= 0:
        return ()

    understanding_leads: list[dict[str, object]] = []
    seen_keys: set[tuple[str, str]] = set()

    raw_understandings: list[object] = []
    if understandings is not None:
        raw_understandings.extend(understandings)
    if isinstance(context, Mapping):
        slices = context.get("slices")
        if isinstance(slices, Mapping):
            mu_lane = slices.get("memory_understandings")
            if isinstance(mu_lane, Mapping) and isinstance(mu_lane.get("items"), Sequence):
                for entry in mu_lane["items"]:
                    if isinstance(entry, Mapping):
                        value = entry.get("value")
                        raw_understandings.append(value if isinstance(value, Mapping) else entry)

    def _u_sort_key(entry: object) -> tuple[str, str]:
        ts = _iso_text(_lead_field(entry, "selected_at")) or ""
        ref = str(
            _lead_field(entry, "version_ref")
            or _lead_field(entry, "source_ref")
            or ""
        )
        return (ts, ref)

    for entry in sorted(raw_understandings, key=_u_sort_key, reverse=True):
        status = _lead_field(entry, "read_status") or _lead_field(entry, "status")
        if status not in {None, "active"}:
            continue
        privacy = str(_lead_field(entry, "privacy_class") or "").strip().casefold()
        if privacy == "withhold":
            continue
        facet = str(_lead_field(entry, "facet") or "").strip()
        summary = str(_lead_field(entry, "summary") or "").strip()
        if not facet or not summary or not _is_counterpart_lead_facet(facet):
            continue
        source_ref = str(
            _lead_field(entry, "version_ref")
            or _lead_field(entry, "source_ref")
            or ""
        ).strip()
        dedup_key = ("understanding", source_ref or summary)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        lead: dict[str, object] = {
            "lead_kind": "memory_understanding",
            "facet": facet,
            "summary": summary[:240],
        }
        if source_ref:
            lead["source_ref"] = source_ref
        selected_at = _iso_text(_lead_field(entry, "selected_at"))
        if selected_at:
            lead["observed_at"] = selected_at
        if facet.casefold().startswith(("shared_wishlist", "personal_longing")):
            lead["epistemic_status"] = "imagination_or_longing_not_committed_plan"
        understanding_leads.append(lead)

    fact_leads: list[dict[str, object]] = []
    raw_fact_dicts: list[dict[str, object]] = []
    if isinstance(context, Mapping):
        slices = context.get("slices")
        if isinstance(slices, Mapping):
            facts_lane = slices.get("relevant_facts")
            if isinstance(facts_lane, Mapping) and isinstance(facts_lane.get("items"), Sequence):
                for item in facts_lane["items"]:
                    if not isinstance(item, Mapping):
                        continue
                    val = item.get("value")
                    if isinstance(val, Mapping):
                        raw_fact_dicts.append(dict(val))
                    elif isinstance(item.get("payload_json"), str):
                        try:
                            parsed = json.loads(item["payload_json"])
                        except (TypeError, ValueError):
                            continue
                        if isinstance(parsed, dict):
                            raw_fact_dicts.append(parsed)

    if not raw_fact_dicts and projection is not None:
        obs_by_id = {
            str(getattr(obs, "observation_id", "")): obs
            for obs in getattr(projection, "message_observations", ())
            if getattr(obs, "observation_id", None)
        }
        for fact in getattr(projection, "facts", ()):
            values = getattr(fact, "values", None)
            if values is None or getattr(values, "status", None) != "active":
                continue
            privacy = str(getattr(values, "privacy_class", "") or "").casefold()
            if privacy == "withhold":
                continue
            subject_ref = str(getattr(values, "subject_ref", "") or "").strip()
            assertion = getattr(values, "assertion_binding", None)
            excerpt = ""
            obs_id = ""
            if assertion is not None:
                excerpt = str(
                    getattr(assertion, "source_excerpt", None)
                    or getattr(assertion, "normalized_text", None)
                    or ""
                ).strip()
                obs_id = str(getattr(assertion, "source_observation_id", "") or "").strip()
            if not obs_id:
                for ref in getattr(values, "source_evidence_refs", ()):
                    ref_str = str(ref)
                    if ref_str in obs_by_id:
                        obs_id = ref_str
                        break
            if not excerpt and obs_id and obs_id in obs_by_id:
                obs_obj = obs_by_id[obs_id]
                excerpt = str(
                    getattr(obs_obj, "text", None)
                    or getattr(obs_obj, "content_text", None)
                    or ""
                ).strip()
            if not excerpt:
                continue
            raw_fact_dicts.append(
                {
                    "fact_id": str(getattr(fact, "fact_id", "")),
                    "subject_ref": subject_ref,
                    "predicate_code": str(getattr(values, "predicate_code", "")),
                    "source_excerpt": excerpt,
                    "privacy_class": privacy,
                    "status": "active",
                    "source_observation_id": obs_id,
                    "updated_at": _iso_text(getattr(fact, "updated_at", None))
                    or _iso_text(getattr(fact, "committed_at", None)),
                }
            )

    def _f_sort_key(item: dict[str, object]) -> tuple[str, str]:
        ts = (
            _iso_text(item.get("occurred_at"))
            or _iso_text(item.get("updated_at"))
            or _iso_text(item.get("committed_at"))
            or ""
        )
        return (ts, str(item.get("fact_id") or ""))

    for fact_data in sorted(raw_fact_dicts, key=_f_sort_key, reverse=True):
        if str(fact_data.get("status") or "active") != "active":
            continue
        if str(fact_data.get("privacy_class") or "").casefold() == "withhold":
            continue
        subject_ref = str(fact_data.get("subject_ref") or "").strip()
        if not subject_ref or subject_ref.startswith("npc:"):
            continue
        is_counterpart_subject = subject_ref != actor_ref
        has_counterpart_observation = bool(
            str(fact_data.get("source_observation_id") or "").strip()
        )
        if not (is_counterpart_subject or has_counterpart_observation):
            continue
        excerpt = str(fact_data.get("source_excerpt") or "").strip()
        if not excerpt:
            continue
        fact_id = str(fact_data.get("fact_id") or "").strip()
        dedup_key = ("fact", fact_id or excerpt)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)
        lead = {
            "lead_kind": "counterpart_fact",
            "subject_ref": subject_ref,
            "predicate_code": str(fact_data.get("predicate_code") or ""),
            "summary": excerpt[:220],
        }
        if fact_id:
            lead["source_ref"] = fact_id
        observed_at = (
            _iso_text(fact_data.get("occurred_at"))
            or _iso_text(fact_data.get("updated_at"))
            or _iso_text(fact_data.get("committed_at"))
        )
        if observed_at:
            lead["observed_at"] = observed_at
        fact_leads.append(lead)

    # Balance understanding leads and counterpart fact leads so neither drowns the other.
    combined: list[dict[str, object]] = []
    u_idx = 0
    f_idx = 0
    while len(combined) < limit and (u_idx < len(understanding_leads) or f_idx < len(fact_leads)):
        if f_idx < len(fact_leads):
            combined.append(fact_leads[f_idx])
            f_idx += 1
        if len(combined) < limit and u_idx < len(understanding_leads):
            combined.append(understanding_leads[u_idx])
            u_idx += 1
    return tuple(combined)


def format_day_open_counterpart_leads_note(
    *,
    projection: object = None,
    context: Mapping[str, object] | None = None,
    understandings: Sequence[object] | None = None,
    actor_ref: str = "agent:companion",
    limit: int = 4,
) -> str:
    """Format bounded, low-pressure counterpart leads as an optional day-open context note."""
    leads = extract_counterpart_world_leads(
        projection=projection,
        context=context,
        understandings=understandings,
        actor_ref=actor_ref,
        limit=limit,
    )
    if not leads:
        return ""
    lines = [COUNTERPART_WORLD_LEAD_NOTE]
    for lead in leads:
        label = str(lead.get("facet") or lead.get("predicate_code") or lead.get("lead_kind"))
        summary = str(lead.get("summary") or "").replace("\n", " ").strip()
        if not summary:
            continue
        lines.append(f"- [{label}] {summary[:140]}")
    return "\n".join(lines) + "\n"


ACTIVE_ASPIRATIONS_NOTE = (
    "近期仍挂在心上的个人心愿/持续想做的事（只读参考，非必须立刻执行的任务）："
)
SHANGHAI_WEATHER_NOTE_PREFIX = "当前上海客观天气（仅物理环境参考，非行动指令）："


def extract_active_aspirations(
    *,
    projection: object,
    actor_ref: str,
    limit: int = 8,
) -> tuple[dict[str, object], ...]:
    """Read-only projection of active, non-withheld ``AspirationProjection`` records."""
    if projection is None or not actor_ref or limit <= 0:
        return ()
    rows: list[tuple[tuple[str, str], dict[str, object]]] = []
    for item in getattr(projection, "aspirations", ()) or ():
        if getattr(item, "owner_actor_ref", None) != actor_ref:
            continue
        if getattr(item, "status", None) != "active":
            continue
        privacy = str(getattr(item, "privacy_class", "") or "").strip().casefold()
        if privacy == "withhold":
            continue
        text = str(getattr(item, "text", "") or "").strip()
        if not text:
            continue
        row: dict[str, object] = {
            "aspiration_id": str(getattr(item, "aspiration_id", "")),
            "origin_kind": str(getattr(item, "origin_kind", "reviewed_seed")),
            "text": text[:240],
            "privacy_class": privacy or "personal",
            "reinforcement_count": int(getattr(item, "reinforcement_count", 0) or 0),
        }
        planted_at = _iso_text(getattr(item, "planted_at", None))
        if planted_at:
            row["planted_at"] = planted_at
        last_reinforced_at = _iso_text(getattr(item, "last_reinforced_at", None))
        if last_reinforced_at:
            row["last_reinforced_at"] = last_reinforced_at
        tension_summary = getattr(item, "tension_summary", None)
        if isinstance(tension_summary, str) and tension_summary.strip():
            row["tension_summary"] = tension_summary.strip()[:240]
        sort_ts = (
            _iso_text(getattr(item, "last_revised_at", None))
            or last_reinforced_at
            or planted_at
            or ""
        )
        rows.append(((sort_ts, row["aspiration_id"]), row))
    rows.sort(key=lambda pair: pair[0], reverse=True)
    return tuple(row for _, row in rows[:limit])


def format_day_open_aspirations_note(
    *,
    projection: object,
    actor_ref: str = "agent:companion",
    limit: int = 4,
) -> str:
    """Format active non-withheld aspirations as a concise read-only day-open note."""
    aspirations = extract_active_aspirations(
        projection=projection,
        actor_ref=actor_ref,
        limit=limit,
    )
    if not aspirations:
        return ""
    lines = [ACTIVE_ASPIRATIONS_NOTE]
    for item in aspirations:
        text = str(item.get("text") or "").replace("\n", " ").strip()
        if not text:
            continue
        lines.append(f"- {text[:120]}")
    if len(lines) == 1:
        return ""
    return "\n".join(lines) + "\n"


def format_day_open_weather_note(*, weather_summary: str | None = None) -> str:
    """Format the live Shanghai weather advisory as a single objective physical line."""
    summary = (
        weather_summary
        if weather_summary is not None
        else get_shanghai_weather_summary()
    )
    if not isinstance(summary, str) or not summary.strip():
        return ""
    clean = " ".join(summary.split())
    return f"{SHANGHAI_WEATHER_NOTE_PREFIX}{clean[:120]}\n"


def format_day_open_advisory_context_note(
    *,
    projection: object = None,
    context: Mapping[str, object] | None = None,
    understandings: Sequence[object] | None = None,
    actor_ref: str = "agent:companion",
    weather_summary: str | None = None,
    max_chars: int = 512,
) -> str:
    """Assemble bounded read-only day-open advisories (leads, weather, aspirations).

    Preserves any existing counterpart-lead note intact when it fits, then appends
    objective Shanghai weather and active non-withheld aspirations within
    ``max_chars`` so callers never exceed ``InteriorOpportunity.context_note``
    (1024 chars).
    """
    if max_chars <= 0:
        return ""
    parts: list[str] = []
    used = 0

    leads_note = ""
    for lead_limit in (4, 2, 1):
        candidate = format_day_open_counterpart_leads_note(
            projection=projection,
            context=context,
            understandings=understandings,
            actor_ref=actor_ref,
            limit=lead_limit,
        )
        if not candidate:
            break
        if len(candidate) <= max_chars:
            leads_note = candidate
            break
    if leads_note:
        parts.append(leads_note)
        used += len(leads_note)

    weather_note = format_day_open_weather_note(weather_summary=weather_summary)
    if weather_note and used + len(weather_note) <= max_chars:
        parts.append(weather_note)
        used += len(weather_note)

    aspirations = extract_active_aspirations(
        projection=projection,
        actor_ref=actor_ref,
        limit=4,
    )
    if aspirations:
        header = ACTIVE_ASPIRATIONS_NOTE + "\n"
        if used + len(header) < max_chars:
            asp_lines: list[str] = []
            running = used + len(header)
            for item in aspirations:
                text = str(item.get("text") or "").replace("\n", " ").strip()
                if not text:
                    continue
                line = f"- {text[:100]}\n"
                if running + len(line) > max_chars:
                    break
                asp_lines.append(line)
                running += len(line)
            if asp_lines:
                parts.append(header + "".join(asp_lines))
                used = running

    return "".join(parts)
