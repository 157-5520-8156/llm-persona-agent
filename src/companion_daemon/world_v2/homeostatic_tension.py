from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
import math


_STAGE_AFFINITY_FLOOR: dict[str, float] = {
    "stranger": 0.05,
    "acquaintance": 0.12,
    "friend": 0.22,
    "close_friend": 0.58,
    "ambiguous": 0.78,
    "lover": 0.92,
}

_NEGATIVE_AFFECT_DIMS = frozenset({"hurt", "anger", "sadness", "loneliness", "anxiety", "resentment"})
_POSITIVE_AFFECT_DIMS = frozenset({"warmth", "joy"})


@dataclass(frozen=True, slots=True)
class HomeostaticTension:
    """Zero-migration projected homeostatic tension derived strictly from ledger state.

    Subject-generic across both primary user subjects and interactive NPCs (zero LLM cost
    for event-driven shell NPCs). Used ONLY for non-semantic scheduling cadence and
    episodic recall weighting — never injected into prompts as psychological labels or
    behavior directives.
    """

    stage: str
    closeness_bp: int
    hours_since_user_observation: float
    affinity_momentum: float
    unresolved_tension: float
    rumination_salience: float
    warm_recall_weight: float
    subject_ref: str = ""
    new_observations_since_last_reflection: int = 0

    def effective_min_interval_seconds(
        self,
        base_min_interval_seconds: int,
        *,
        daily_calls: int = 0,
        max_interval_seconds: int = 259_200,
    ) -> int:
        if base_min_interval_seconds <= 0:
            return base_min_interval_seconds
        # Preserve fast test policies (<1h) untouched.
        if base_min_interval_seconds < 3_600:
            return base_min_interval_seconds
        calls_today = max(0, int(daily_calls))
        refractory_mult = 2.2 ** calls_today
        if self.hours_since_user_observation < 12.0:
            if calls_today == 0:
                return base_min_interval_seconds
            # During active-chat days, subsequent reflections self-regulate via salience + refractory scaling.
            salience_base = base_min_interval_seconds / max(0.35, self.rumination_salience ** 0.9)
            bounded = min(
                float(max_interval_seconds),
                max(float(base_min_interval_seconds), salience_base * refractory_mult),
            )
            return int(round(bounded))
        scaled = (base_min_interval_seconds / max(0.06, self.rumination_salience ** 1.35)) * refractory_mult
        bounded = min(float(max_interval_seconds), max(float(base_min_interval_seconds), scaled))
        return int(round(bounded))


def _as_utc(value: datetime | None) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _decayed_component_intensity_bp(component: object, now_utc: datetime | None) -> int:
    raw = getattr(component, "decay_anchor_intensity_bp", None)
    if not isinstance(raw, int):
        raw = getattr(component, "intensity_bp", 0)
    if not isinstance(raw, int) or raw <= 0:
        return 0
    if now_utc is None:
        return raw
    anchor_at = _as_utc(getattr(component, "decay_anchor_at", None))
    not_before = _as_utc(getattr(component, "decay_not_before", None))
    profile = getattr(component, "decay_profile", None)
    half_life = getattr(profile, "half_life_seconds", None) if profile is not None else None
    if anchor_at is None or not isinstance(half_life, (int, float)) or half_life <= 0:
        return raw
    effective_start = max(anchor_at, not_before) if not_before is not None else anchor_at
    elapsed = (now_utc - effective_start).total_seconds()
    if elapsed <= 0:
        return raw
    decayed = raw * (0.5 ** (elapsed / float(half_life)))
    return max(0, int(round(decayed)))


def _count_new_observations_since(
    projection: object,
    *,
    last_reflection_utc: datetime | None,
) -> int:
    count = 0
    for ref in getattr(projection, "committed_world_event_refs", ()) or ():
        if getattr(ref, "event_type", None) != "ObservationRecorded":
            continue
        if last_reflection_utc is None:
            count += 1
            continue
        moment = _as_utc(getattr(ref, "logical_time", None))
        if moment is not None and moment > last_reflection_utc:
            count += 1
    return count


def project_homeostatic_tension(
    projection: object,
    *,
    subject_ref: str | None = None,
    logical_time: datetime | None = None,
    last_user_observation_at: datetime | None = None,
    last_reflection_at: datetime | None = None,
) -> HomeostaticTension:
    now_utc = _as_utc(logical_time or getattr(projection, "logical_time", None))
    user_utc = _as_utc(last_user_observation_at)
    last_refl_utc = _as_utc(last_reflection_at)
    hours_since_user = (
        max(0.0, (now_utc - user_utc).total_seconds() / 3600.0)
        if now_utc is not None and user_utc is not None
        else 0.0
    )

    stage = "friend"
    closeness_bp = 0
    resolved_subject = str(subject_ref or "").strip()
    rel_states = getattr(projection, "relationship_states", ()) or ()
    target_rel = None
    if resolved_subject:
        target_rel = next(
            (r for r in rel_states if str(getattr(r, "subject_ref", "")) == resolved_subject),
            None,
        )
    if target_rel is None:
        target_rel = next(
            (r for r in rel_states if str(getattr(r, "subject_ref", "")).startswith("user:")),
            rel_states[0] if rel_states else None,
        )
    if target_rel is not None:
        if not resolved_subject:
            resolved_subject = str(getattr(target_rel, "subject_ref", "") or "")
        raw_stage = getattr(target_rel, "stage", None)
        if isinstance(raw_stage, str) and raw_stage:
            stage = raw_stage
        variables = getattr(target_rel, "variables", None)
        raw_close = getattr(variables, "closeness_bp", 0) if variables is not None else 0
        if isinstance(raw_close, int):
            closeness_bp = max(0, min(10_000, raw_close))

    neg_bp = 0
    pos_bp = 0
    for ep in getattr(projection, "affect_episodes", ()) or ():
        if getattr(ep, "status", None) != "active":
            continue
        for comp in getattr(ep, "components", ()) or ():
            dim = str(getattr(comp, "dimension", "") or "").strip().lower()
            inten = _decayed_component_intensity_bp(comp, now_utc)
            if dim in _NEGATIVE_AFFECT_DIMS:
                neg_bp = max(neg_bp, inten)
            elif dim in _POSITIVE_AFFECT_DIMS:
                pos_bp = max(pos_bp, inten)

    has_open_conflict_thread = any(
        getattr(th, "status", None) == "open"
        and str(getattr(th, "kind", "") or "") in {"conflict", "repair", "misunderstanding", "expectation"}
        and (
            not resolved_subject
            or not getattr(th, "subject_ref", None)
            or str(getattr(th, "subject_ref", "")) == resolved_subject
        )
        for th in (getattr(projection, "threads", ()) or ())
    )

    new_obs = _count_new_observations_since(projection, last_reflection_utc=last_refl_utc)

    stage_floor = _STAGE_AFFINITY_FLOOR.get(stage, 0.20)
    closeness_term = min(1.0, closeness_bp / 7_000.0)
    warmth_boost = min(0.35, (pos_bp / 10_000.0) * 0.60)
    # Symmetric positive-cluster consolidation salience: when new warm micro-interactions
    # accumulate since the last reflection (even on low-closeness/low-reliability priors),
    # allow an offline solitude reflection opportunity without hardcoding positive deltas.
    warm_cluster_boost = (
        min(0.45, 0.25 + 0.05 * min(4, new_obs))
        if (new_obs >= 2 and pos_bp >= 1_500 and hours_since_user <= 36.0)
        else 0.0
    )
    decay_tau_hours = 72.0 if stage in {"stranger", "acquaintance", "friend"} else 360.0
    silence_decay = math.exp(-max(0.0, hours_since_user - 12.0) / decay_tau_hours)
    affinity_momentum = min(
        1.0,
        max(
            stage_floor * silence_decay,
            closeness_term * 0.75 * silence_decay + warmth_boost,
            warm_cluster_boost,
        ),
    )

    neg_term = min(1.0, neg_bp / 6_000.0)
    conflict_term = (
        0.65 * math.exp(-hours_since_user / 144.0) if has_open_conflict_thread else 0.0
    )
    unresolved_tension = min(1.0, max(neg_term, conflict_term))
    rumination_salience = min(1.0, max(affinity_momentum, unresolved_tension))
    warm_recall_weight = max(0.0, min(1.0, 1.0 - 0.65 * unresolved_tension))

    return HomeostaticTension(
        stage=stage,
        closeness_bp=closeness_bp,
        hours_since_user_observation=round(hours_since_user, 2),
        affinity_momentum=round(affinity_momentum, 4),
        unresolved_tension=round(unresolved_tension, 4),
        rumination_salience=round(rumination_salience, 4),
        warm_recall_weight=round(warm_recall_weight, 4),
        subject_ref=resolved_subject,
        new_observations_since_last_reflection=new_obs,
    )
