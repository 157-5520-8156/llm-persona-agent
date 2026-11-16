from __future__ import annotations
from datetime import datetime, timedelta
from .schemas import PlanStateProjection
MIN_ACTIVITY_COMPLETION_SECONDS = 60
def activity_minimum_completion_delta(plan: PlanStateProjection) -> timedelta:
    window = plan.scheduled_window
    if window is None:
        return timedelta(0)
    del window
    return timedelta(seconds=MIN_ACTIVITY_COMPLETION_SECONDS)
def activity_completion_allowed(
    plan: PlanStateProjection, *, logical_time: datetime
) -> bool:
    if plan.status != "active":
        return False
    if plan.last_transitioned_at is None:
        return False
    if logical_time < plan.last_transitioned_at:
        return False
    return logical_time - plan.last_transitioned_at >= activity_minimum_completion_delta(plan)
def activity_window_completion_allowed(
    plan: PlanStateProjection, *, logical_time: datetime
) -> bool:
    if plan.status != "active":
        return False
    if plan.last_transitioned_at is None:
        return False
    if logical_time < plan.last_transitioned_at:
        return False
    elapsed = logical_time - plan.last_transitioned_at
    if elapsed < activity_minimum_completion_delta(plan):
        return False
    window = plan.scheduled_window
    if window is None:
        return True
    if logical_time >= window.closes_at:
        return True
    duration = window.closes_at - window.opens_at
    return elapsed * 5 >= duration * 4
MIN_ACTIVITY_TRANSITION_DWELL_SECONDS = 300
def activity_transition_dwell_elapsed(
    plan: PlanStateProjection, *, logical_time: datetime
) -> bool:
    if plan.last_transitioned_at is None:
        return False
    if logical_time < plan.last_transitioned_at:
        return False
    return (
        logical_time - plan.last_transitioned_at
    ).total_seconds() >= MIN_ACTIVITY_TRANSITION_DWELL_SECONDS
__all__ = [
    "MIN_ACTIVITY_COMPLETION_SECONDS",
    "MIN_ACTIVITY_TRANSITION_DWELL_SECONDS",
    "activity_completion_allowed",
    "activity_minimum_completion_delta",
    "activity_transition_dwell_elapsed",
    "activity_window_completion_allowed",
]
