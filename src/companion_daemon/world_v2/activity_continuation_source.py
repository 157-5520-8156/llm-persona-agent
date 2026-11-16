"""A terminal owned activity can offer thought, never dictate the next act."""

from typing import Literal

from pydantic import Field

from .schema_core import FrozenModel


class ActivityCompletionSource(FrozenModel):
    terminal_kind: Literal["completed", "abandoned"] = Field(
        default="completed", exclude_if=lambda value: value == "completed",
    )
    event_ref: str = Field(min_length=1)
    world_revision: int = Field(ge=1)
    payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    plan_id: str = Field(min_length=1)
    plan_revision: int = Field(ge=1)


def validate_completion_source(state, source, *, actor_ref, cursor_revision):
    """Validate the same exact terminal authority at acceptance and replay."""
    from .projection_lookup import lookup_first
    from .schemas import validate_plan_authority_state

    event = lookup_first(
        state.committed_world_event_refs,
        "event_id",
        source.event_ref,
        build_immediately=True,
    )
    plan = lookup_first(
        state.plans,
        "plan_id",
        source.plan_id,
        build_immediately=True,
    )
    if event is None or plan is None or any((
        event.event_type != {"completed": "ActivityCompleted", "abandoned": "ActivityAbandoned"}[source.terminal_kind],
        event.world_revision != source.world_revision,
        event.payload_hash != source.payload_hash,
        event.world_revision > cursor_revision,
        plan.owner_actor_ref != actor_ref,
        plan.entity_revision != source.plan_revision,
        plan.status != source.terminal_kind,
        plan.authority_origin is None,
    )):
        raise ValueError("activity_continuation.completion_authority_invalid")
    if plan.authority_origin.accepted_event_ref != event.event_id:
        raise ValueError("activity_continuation.completion_plan_mismatch")
    validate_plan_authority_state(
        (plan,), state.committed_world_event_refs, logical_time=state.logical_time,
    )
    return event


def latest_completion_source(state, *, actor_ref, include_abandoned=False, allow_existing_plans=False):
    """Offer the latest terminal activity; legacy callers keep completion-only semantics."""
    from .projection_lookup import lookup_all

    terminal_statuses = {"completed", "abandoned"} if include_abandoned else {"completed"}
    intention_receipts = {
        r.event_id
        for r in lookup_all(
            state.committed_world_event_refs,
            "event_type",
            "WorldPlanResponseRecorded",
        )
    }
    replaced_predecessors = {p.supersedes_plan_id for p in state.plans if p.supersedes_plan_id is not None}
    candidates = [
        plan for plan in state.plans
        if plan.owner_actor_ref == actor_ref and plan.status in terminal_statuses
        and plan.authority_origin is not None
        # A revision already supplies its successor; do not ask for another
        # agenda because its old version was retired. End-only choices still
        # retain the ordinary completion follow-up opportunity.
        and not (plan.status == "abandoned" and plan.plan_id in replaced_predecessors
                 and plan.terminal_reason_ref in intention_receipts)
    ]
    if not candidates:
        return None
    plan = max(candidates, key=lambda x: x.authority_origin.accepted_world_revision)
    origin = plan.authority_origin
    # Legacy empty-life callers keep their original eligibility. Current
    # plan-only opportunities may coexist with execution/lifecycle work;
    # they grant no start, pause, cancellation or other actor's participation.
    if not allow_existing_plans and any(
        x.owner_actor_ref == actor_ref and x.status in {"planned", "active", "paused"}
        for x in state.plans
    ):
        return None
    source = ActivityCompletionSource(
        terminal_kind=plan.status,
        event_ref=origin.accepted_event_ref,
        world_revision=origin.accepted_world_revision,
        payload_hash=origin.accepted_payload_hash,
        plan_id=plan.plan_id,
        plan_revision=plan.entity_revision,
    )
    validate_completion_source(state, source, actor_ref=actor_ref, cursor_revision=state.world_revision)
    return source
