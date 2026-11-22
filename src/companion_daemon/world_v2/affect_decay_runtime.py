from __future__ import annotations
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import json
import re
from typing import Literal
from .affect_events import AffectComponentDecay, AffectEpisodeDecayedPayload
from .affect_live import (
    component_lower_bound_bp,
    episode_at_residue_floor,
    live_component_intensity_bp,
)
from .affect_math import (
    MAX_LIVING_REGULATION_BOOST_BP,
    DecayAnchor,
    DecayProfile,
    StateDependentDecayModulation,
    compute_state_dependent_decay_modulation,
    evaluate_hysteresis_guard_active,
    modulated_decay_intensity_bp,
)
from .event_identity import domain_idempotency_key
from .schemas import (
    AffectBaselineProjection,
    AffectEpisodeProjection,
    ClockObservation,
    EvidenceRef,
    WorldEvent,
)

_SLEEP_ACTIVITY_KINDS: frozenset[str] = frozenset(
    {
        "sleep",
        "nap",
        "rest",
        "night_rest",
    }
)
_INCOMPLETE_SLEEP_STATUSES: frozenset[str] = frozenset(
    {
        "aborted",
        "cancelled",
        "failed",
        "interrupted",
        "incomplete",
    }
)
_SLEEP_NEGATION_MARKERS: tuple[str, ...] = (
    "失眠",
    "睡不着",
    "没睡",
    "熬夜",
    "通宵",
    "惊醒",
    "噩梦",
)
_STRUCTURED_CONFLICT_KINDS: frozenset[str] = frozenset(
    {
        "conflict",
        "dispute",
        "argument",
        "fight",
        "distress",
        "quarrel",
    }
)
_CONFLICT_DISTRESS_MARKERS: tuple[str, ...] = (
    "吵架",
    "拌嘴",
    "翻脸",
    "冷战",
    "大哭",
    "被骂",
    "委屈",
    "难受",
    "糟心",
    "崩溃",
    "气死了",
    "冲突",
)
_NPC_SOCIAL_BOOST_BP = 3_000


def _as_utc(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
        value = parsed
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _unwrap_life_content_prose(raw: str | None, *, _depth: int = 0) -> str:
    """Extract clean natural-language prose from a stored life-content carrier.

    `world_v2_life_content` stores canonical JSON carriers (`character_response`,
    `world-consequence.2/3`, etc.). Never leak raw JSON keys or envelopes into
    living-regulation summaries or marker checks.
    """
    if not isinstance(raw, str):
        return ""
    stripped = raw.strip()
    if not stripped:
        return ""
    if stripped.startswith("{") and _depth < 3:
        try:
            parsed = json.loads(stripped)
        except (TypeError, ValueError):
            return ""
        if not isinstance(parsed, dict):
            return ""
        fragments: list[str] = []
        char_resp = parsed.get("character_response")
        if isinstance(char_resp, dict):
            for key in ("response_text", "text", "summary"):
                val = char_resp.get(key)
                if isinstance(val, str) and val.strip():
                    unwrapped = _unwrap_life_content_prose(val, _depth=_depth + 1)
                    if unwrapped:
                        fragments.append(unwrapped)
                        break
        wc = parsed.get("world_consequence")
        if isinstance(wc, dict):
            env_txt = wc.get("environment_text")
            if isinstance(env_txt, str) and env_txt.strip():
                unwrapped = _unwrap_life_content_prose(env_txt, _depth=_depth + 1)
                if unwrapped:
                    fragments.append(unwrapped)
        for key in ("environment_text", "response_text", "utterance", "summary", "text", "what_happened"):
            val = parsed.get(key)
            if isinstance(val, str) and val.strip():
                unwrapped = _unwrap_life_content_prose(val, _depth=_depth + 1)
                if unwrapped:
                    fragments.append(unwrapped)
        for nested_key, sub_keys in (
            ("authorized_attempt_result", ("text",)),
            ("intention_outcome", ("outcome_text", "text")),
        ):
            nested = parsed.get(nested_key)
            if isinstance(nested, dict):
                for sk in sub_keys:
                    val = nested.get(sk)
                    if isinstance(val, str) and val.strip():
                        unwrapped = _unwrap_life_content_prose(val, _depth=_depth + 1)
                        if unwrapped:
                            fragments.append(unwrapped)
                            break
        deduped = list(dict.fromkeys(f for f in fragments if f))
        return " ".join(deduped).strip()
    if stripped.startswith("{") or stripped.startswith("["):
        return ""
    return stripped


def _clean_evidence_summary(text: str, *, max_chars: int = 80) -> str:
    prose = _unwrap_life_content_prose(text)
    cleaned = " ".join(prose.replace("「", "“").replace("」", "”").split()).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    return cleaned[: max_chars - 1].rstrip("，、。；; ") + "…"


def _contains_marker(text: str, markers: tuple[str, ...]) -> bool:
    low = text.lower()
    for marker in markers:
        if marker.isascii():
            if re.search(rf"(?<![a-z0-9_]){re.escape(marker)}(?![a-z0-9_])", low):
                return True
        elif marker in low:
            return True
    return False


def _structured_kind_tokens(raw: object) -> set[str]:
    if not isinstance(raw, str):
        return set()
    cleaned = raw.strip().lower()
    if not cleaned:
        return set()
    return {tok for tok in re.split(r"[.\-:/\s]+", cleaned) if tok}


def _is_sleep_completion_event(
    *,
    activity_kind: str = "",
    text: str = "",
    status: str = "",
) -> bool:
    """True strictly for structured sleep/rest completion without insomnia/incomplete negation."""
    if str(status or "").strip().lower() in _INCOMPLETE_SLEEP_STATUSES:
        return False
    if text and _contains_marker(text, _SLEEP_NEGATION_MARKERS):
        return False
    tokens = _structured_kind_tokens(activity_kind)
    return bool(
        (tokens & _SLEEP_ACTIVITY_KINDS)
        or any(tok.startswith(("sleep_", "night_rest_")) for tok in tokens)
    )


def _has_conflict_distress_text(text: str) -> bool:
    return bool(text and _contains_marker(text, _CONFLICT_DISTRESS_MARKERS))


def _is_conflict_distress_event(*, activity_kind: str = "", text: str = "") -> bool:
    if _structured_kind_tokens(activity_kind) & _STRUCTURED_CONFLICT_KINDS:
        return True
    return _has_conflict_distress_text(text)


def _extract_experience_text(
    exp: object,
    life_content_texts: Mapping[str, str] | None = None,
) -> str:
    texts: list[str] = []
    values = getattr(exp, "values", None)
    if values is not None:
        summary_ref = getattr(values, "summary_ref", None)
        if life_content_texts and isinstance(summary_ref, str) and summary_ref in life_content_texts:
            prose = _unwrap_life_content_prose(str(life_content_texts[summary_ref]))
            if prose:
                texts.append(prose)
        for binding in getattr(values, "source_bindings", ()) or ():
            resp = getattr(binding, "response", None)
            if resp is not None:
                rt = getattr(resp, "response_text", None)
                prose = _unwrap_life_content_prose(rt) if isinstance(rt, str) else ""
                if prose:
                    texts.append(prose)
            settlement = getattr(binding, "settlement", None)
            if settlement is not None and life_content_texts:
                rref = getattr(settlement, "result_payload_ref", None)
                if isinstance(rref, str) and rref in life_content_texts:
                    prose = _unwrap_life_content_prose(str(life_content_texts[rref]))
                    if prose:
                        texts.append(prose)
    for attr in ("response_text", "summary", "text", "what_happened"):
        val = getattr(exp, attr, None)
        prose = _unwrap_life_content_prose(val) if isinstance(val, str) else ""
        if prose:
            texts.append(prose)
    return " ".join(dict.fromkeys(texts)).strip()


@dataclass(frozen=True, slots=True)
class LivingRegulationEvidence:
    source_event_ref: str
    source_kind: Literal[
        "activity_completed",
        "experience_committed",
        "world_occurrence_settled",
    ]
    regulation_kind: Literal["sleep_reset", "npc_social_support"]
    occurred_at: datetime
    summary: str
    participant_refs: tuple[str, ...] = ()
    attenuation_boost_bp: int = 0


@dataclass(frozen=True, slots=True)
class LivingRegulationContext:
    evaluated_at: datetime
    window_start: datetime
    sleep_reset_completed: bool
    total_attenuation_boost_bp: int
    evidences: tuple[LivingRegulationEvidence, ...] = ()

    @property
    def source_event_refs(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(ev.source_event_ref for ev in self.evidences if ev.source_event_ref))


def extract_living_regulation_context(
    projection: object | None,
    *,
    actor_ref: str = "agent:companion",
    window_start: datetime | None = None,
    at: datetime | None = None,
    life_content_texts: Mapping[str, str] | None = None,
    local_timezone: str = "Asia/Shanghai",
) -> LivingRegulationContext:
    """Inspect committed ledger state for sleep-reset & living emotion regulation (§11.8).

    Strictly source-bound to committed `ActivityCompleted` (completed plans),
    `ExperienceCommitted`, and `WorldOccurrenceSettled` records with protagonist
    participation inside `(window_start, at]`. Zero fabricated feelings, zero I/O.
    """
    _ = local_timezone
    now_utc = _as_utc(at or (getattr(projection, "logical_time", None) if projection is not None else None))
    if now_utc is None:
        now_utc = datetime(1970, 1, 1, tzinfo=timezone.utc)
    start_utc = _as_utc(window_start) or (now_utc - timedelta(hours=18))
    if projection is None:
        return LivingRegulationContext(
            evaluated_at=now_utc,
            window_start=start_utc,
            sleep_reset_completed=False,
            total_attenuation_boost_bp=0,
            evidences=(),
        )
    content_map = life_content_texts if isinstance(life_content_texts, Mapping) else {}
    evidences: list[LivingRegulationEvidence] = []
    seen_refs: set[str] = set()

    def _in_window(ts: datetime | None) -> bool:
        return ts is not None and start_utc < ts <= now_utc

    def _classify_and_record(
        *,
        source_event_ref: str,
        source_kind: Literal["activity_completed", "experience_committed", "world_occurrence_settled"],
        occurred_at: datetime,
        text: str,
        participant_refs: tuple[str, ...],
        activity_kind: str = "",
        status: str = "",
    ) -> None:
        if not source_event_ref or source_event_ref in seen_refs:
            return
        npc_peers = tuple(
            sorted(
                {
                    ref
                    for ref in participant_refs
                    if isinstance(ref, str) and ref.startswith("npc:")
                }
            )
        )
        if _is_sleep_completion_event(activity_kind=activity_kind, text=text, status=status):
            seen_refs.add(source_event_ref)
            evidences.append(
                LivingRegulationEvidence(
                    source_event_ref=source_event_ref,
                    source_kind=source_kind,
                    regulation_kind="sleep_reset",
                    occurred_at=occurred_at,
                    summary=_clean_evidence_summary(text or "刚睡过一觉"),
                    participant_refs=participant_refs,
                    attenuation_boost_bp=0,
                )
            )
            return
        if npc_peers and not _is_conflict_distress_event(activity_kind=activity_kind, text=text):
            seen_refs.add(source_event_ref)
            summary = _clean_evidence_summary(text) if text else f"和身边人（{npc_peers[0]}）待了一会儿"
            evidences.append(
                LivingRegulationEvidence(
                    source_event_ref=source_event_ref,
                    source_kind=source_kind,
                    regulation_kind="npc_social_support",
                    occurred_at=occurred_at,
                    summary=summary,
                    participant_refs=participant_refs,
                    attenuation_boost_bp=_NPC_SOCIAL_BOOST_BP,
                )
            )

    # 1. Committed completed plans / ActivityCompleted
    for plan in getattr(projection, "plans", ()) or ():
        if getattr(plan, "status", None) != "completed":
            continue
        owner = getattr(plan, "owner_actor_ref", None)
        participants = tuple(getattr(plan, "participant_refs", ()) or ())
        if owner != actor_ref and actor_ref not in participants:
            continue
        origin = getattr(plan, "authority_origin", None)
        accepted_ref = getattr(origin, "accepted_event_ref", None) if origin is not None else None
        accepted_type = getattr(origin, "accepted_event_type", None) if origin is not None else None
        if accepted_type is not None and accepted_type != "ActivityCompleted":
            continue
        completed_at = _as_utc(
            getattr(plan, "last_transitioned_at", None)
            or (getattr(origin, "accepted_at", None) if origin is not None else None)
        )
        if not _in_window(completed_at):
            continue
        assert completed_at is not None
        source_ref = str(accepted_ref or getattr(plan, "plan_id", "") or getattr(plan, "activity_id", "")).strip()
        plan_id = str(getattr(plan, "plan_id", "") or "")
        act_id = str(getattr(plan, "activity_id", "") or "")
        kind_txt = str(getattr(plan, "activity_kind", "") or "")
        extra_txt = " ".join(
            prose
            for x in (
                getattr(plan, "summary", None),
                getattr(plan, "title", None),
                content_map.get(plan_id),
                content_map.get(act_id),
            )
            if (prose := _unwrap_life_content_prose(x if isinstance(x, str) else None))
        )
        all_parts = tuple(sorted({*(p for p in participants if isinstance(p, str)), actor_ref}))
        _classify_and_record(
            source_event_ref=source_ref,
            source_kind="activity_completed",
            occurred_at=completed_at,
            text=extra_txt,
            participant_refs=all_parts,
            activity_kind=kind_txt,
            status=str(getattr(plan, "status", "") or ""),
        )

    # 2. Committed experiences / ExperienceCommitted
    for exp in getattr(projection, "experiences", ()) or ():
        if getattr(exp, "status", None) != "committed":
            continue
        values = getattr(exp, "values", None)
        participants = tuple(
            (getattr(values, "participant_refs", ()) if values is not None else None)
            or getattr(exp, "participant_refs", ())
            or ()
        )
        if actor_ref not in participants:
            continue
        occ_at = _as_utc(
            (getattr(values, "occurred_to", None) if values is not None else None)
            or (getattr(values, "occurred_from", None) if values is not None else None)
            or getattr(exp, "occurred_at", None)
        )
        if not _in_window(occ_at):
            continue
        assert occ_at is not None
        origin = getattr(exp, "origin", None)
        source_ref = str(
            (getattr(origin, "accepted_event_ref", None) if origin is not None else None)
            or getattr(exp, "experience_id", "")
        ).strip()
        exp_text = _extract_experience_text(exp, content_map)
        exp_kind = str(
            getattr(exp, "activity_kind", None)
            or (getattr(values, "activity_kind", None) if values is not None else None)
            or (getattr(values, "kind", None) if values is not None else None)
            or ""
        )
        _classify_and_record(
            source_event_ref=source_ref,
            source_kind="experience_committed",
            occurred_at=occ_at,
            text=exp_text,
            participant_refs=tuple(sorted({p for p in participants if isinstance(p, str)})),
            activity_kind=exp_kind,
            status=str(getattr(exp, "status", "") or ""),
        )

    # 3. Settled world occurrences / WorldOccurrenceSettled
    for occ in getattr(projection, "world_occurrences", ()) or ():
        if getattr(occ, "status", None) != "settled":
            continue
        participants = tuple(getattr(occ, "participant_refs", ()) or ())
        if actor_ref not in participants:
            continue
        settled_at = _as_utc(getattr(occ, "settled_at", None))
        if not _in_window(settled_at):
            continue
        assert settled_at is not None
        source_ref = str(
            getattr(occ, "settlement_event_ref", None) or getattr(occ, "occurrence_id", "")
        ).strip()
        occ_id = str(getattr(occ, "occurrence_id", "") or "")
        payload_ref = str(getattr(occ, "result_payload_ref", "") or "")
        occ_text = " ".join(
            prose
            for x in (
                getattr(occ, "summary", None),
                content_map.get(payload_ref),
                content_map.get(occ_id),
            )
            if (prose := _unwrap_life_content_prose(x if isinstance(x, str) else None))
        )
        occ_kind = str(
            getattr(occ, "activity_kind", None)
            or getattr(occ, "occurrence_kind", None)
            or getattr(occ, "kind", None)
            or ""
        )
        _classify_and_record(
            source_event_ref=source_ref,
            source_kind="world_occurrence_settled",
            occurred_at=settled_at,
            text=occ_text,
            participant_refs=tuple(sorted({p for p in participants if isinstance(p, str)})),
            activity_kind=occ_kind,
            status=str(getattr(occ, "status", "") or ""),
        )

    evidences.sort(key=lambda item: (item.occurred_at, item.source_event_ref))
    sleep_done = any(ev.regulation_kind == "sleep_reset" for ev in evidences)
    total_boost = min(
        MAX_LIVING_REGULATION_BOOST_BP,
        sum(ev.attenuation_boost_bp for ev in evidences if ev.regulation_kind != "sleep_reset"),
    )
    return LivingRegulationContext(
        evaluated_at=now_utc,
        window_start=start_utc,
        sleep_reset_completed=sleep_done,
        total_attenuation_boost_bp=total_boost,
        evidences=tuple(evidences),
    )


@dataclass(frozen=True, slots=True)
class ComponentAffectDynamics:
    episode_id: str
    component_id: str
    dimension: str
    base_intensity_bp: int
    modulated_intensity_bp: int
    lower_bound_bp: int
    modulation: StateDependentDecayModulation
    guard_hysteresis_active: bool


@dataclass(frozen=True, slots=True)
class AffectDynamicsSnapshot:
    evaluated_at: datetime
    regulation_context: LivingRegulationContext
    components: tuple[ComponentAffectDynamics, ...]
    any_day_scale_heart_worry: bool
    any_late_night_rumination: bool
    any_sleep_reset_applied: bool

    def episode_at_modulated_floor(self, episode_id: str) -> bool:
        matched = [c for c in self.components if c.episode_id == episode_id]
        if not matched:
            return False
        return all(c.modulated_intensity_bp <= c.lower_bound_bp for c in matched)


def evaluate_live_affect_state(
    *,
    episodes: tuple[AffectEpisodeProjection, ...],
    baselines: tuple[AffectBaselineProjection, ...] = (),
    at: datetime,
    projection: object | None = None,
    actor_ref: str = "agent:companion",
    life_content_texts: Mapping[str, str] | None = None,
    local_timezone: str = "Asia/Shanghai",
    has_unresolved_conflict: bool = False,
    rumination_intensity: float = 0.0,
    has_genuine_repair: bool = False,
) -> AffectDynamicsSnapshot:
    """Deterministic multi-scale read-time evaluation of active Affect episodes (N10).

    Never mutates ledger history; applies day-scale heart-worry (24-48h), asymmetric
    hysteresis, sleep-reset vs. late-night rumination, and committed §11.8 living
    emotion regulation strictly on top of the existing 8-dim fixed-point engine.
    """
    baseline_by_dim = {item.dimension: item.baseline_bp for item in baselines}
    active_episodes = tuple(ep for ep in episodes if getattr(ep, "status", None) == "active")
    earliest_anchor = min(
        (
            comp.decay_anchor_at
            for ep in active_episodes
            for comp in ep.components
        ),
        default=None,
    )
    reg_ctx = extract_living_regulation_context(
        projection,
        actor_ref=actor_ref,
        window_start=earliest_anchor,
        at=at,
        life_content_texts=life_content_texts,
        local_timezone=local_timezone,
    )
    unresolved = has_unresolved_conflict or any(
        getattr(th, "status", None) == "open"
        and str(getattr(th, "kind", "") or "") in {"conflict", "repair", "misunderstanding", "expectation"}
        for th in (getattr(projection, "threads", ()) or () if projection is not None else ())
    )
    results: list[ComponentAffectDynamics] = []
    for ep in active_episodes:
        for comp in ep.components:
            baseline_bp = baseline_by_dim.get(comp.dimension, 0)
            lower_bp = component_lower_bound_bp(comp, baseline_bp=baseline_bp)
            base_bp = live_component_intensity_bp(comp, baseline_bp=baseline_bp, at=at)
            # Filter regulation context strictly to events occurring AFTER this component's anchor.
            anchor_utc = _as_utc(comp.decay_anchor_at) or comp.decay_anchor_at
            comp_evidences = tuple(
                ev for ev in reg_ctx.evidences if ev.occurred_at > anchor_utc
            )
            comp_sleep_reset = any(ev.regulation_kind == "sleep_reset" for ev in comp_evidences)
            comp_reg_boost = min(
                MAX_LIVING_REGULATION_BOOST_BP,
                sum(ev.attenuation_boost_bp for ev in comp_evidences if ev.regulation_kind != "sleep_reset"),
            )
            modulation = compute_state_dependent_decay_modulation(
                dimension=comp.dimension,
                intensity_bp=comp.decay_anchor_intensity_bp,
                base_half_life_seconds=comp.decay_profile.half_life_seconds,
                at=at,
                unresolved_cause=unresolved,
                rumination_intensity=rumination_intensity,
                sleep_reset_completed=comp_sleep_reset,
                living_regulation_boost_bp=comp_reg_boost,
                has_genuine_repair=has_genuine_repair,
                local_timezone=local_timezone,
            )
            try:
                mod_bp = modulated_decay_intensity_bp(
                    DecayAnchor(
                        intensity_bp=comp.decay_anchor_intensity_bp,
                        anchored_at=comp.decay_anchor_at,
                        baseline_bp=baseline_bp,
                        residue_bp=comp.residue_bp,
                        decay_not_before=comp.decay_not_before,
                    ),
                    DecayProfile(
                        half_life_seconds=comp.decay_profile.half_life_seconds,
                        floor_bp=comp.decay_profile.floor_bp,
                        delay_seconds=comp.decay_profile.delay_seconds,
                        config_version=comp.decay_profile.config_version,
                        kind=comp.decay_profile.kind,
                    ),
                    at,
                    modulation=modulation,
                )
            except (TypeError, ValueError):
                mod_bp = base_bp
            guard_active = evaluate_hysteresis_guard_active(
                intensity_bp=mod_bp,
                previously_active=(comp.decay_anchor_intensity_bp >= 4_500),
            )
            results.append(
                ComponentAffectDynamics(
                    episode_id=ep.episode_id,
                    component_id=comp.component_id,
                    dimension=comp.dimension,
                    base_intensity_bp=base_bp,
                    modulated_intensity_bp=mod_bp,
                    lower_bound_bp=lower_bp,
                    modulation=modulation,
                    guard_hysteresis_active=guard_active,
                )
            )
    return AffectDynamicsSnapshot(
        evaluated_at=at,
        regulation_context=reg_ctx,
        components=tuple(results),
        any_day_scale_heart_worry=any(c.modulation.day_scale_heart_worry_applied for c in results),
        any_late_night_rumination=any(c.modulation.late_night_rumination_applied for c in results),
        any_sleep_reset_applied=any(c.modulation.sleep_reset_applied for c in results),
    )


def build_due_affect_residue_close_events(
    *,
    world_id: str,
    episodes: tuple[AffectEpisodeProjection, ...],
    baselines: tuple[AffectBaselineProjection, ...],
    clock: ClockObservation,
    clock_event: WorldEvent,
    projection: object | None = None,
    actor_ref: str = "agent:companion",
    life_content_texts: Mapping[str, str] | None = None,
    local_timezone: str = "Asia/Shanghai",
) -> list[WorldEvent]:
    if clock.world_id != world_id:
        raise ValueError("affect residue close clock belongs to another world")
    dynamics_snapshot: AffectDynamicsSnapshot | None = None
    if projection is not None:
        dynamics_snapshot = evaluate_live_affect_state(
            episodes=episodes,
            baselines=baselines,
            at=clock.logical_time_to,
            projection=projection,
            actor_ref=actor_ref,
            life_content_texts=life_content_texts,
            local_timezone=local_timezone,
        )
    due = [
        item
        for item in episodes
        if episode_at_residue_floor(
            item,
            logical_time=clock.logical_time_to,
            baselines=baselines,
        )
        and (
            dynamics_snapshot is None
            or dynamics_snapshot.episode_at_modulated_floor(item.episode_id)
        )
    ]
    due.sort(key=lambda item: (item.opened_at, item.episode_id))
    return [
        build_affect_residue_close_event(
            world_id=world_id,
            episode=item,
            baselines=baselines,
            clock=clock,
            clock_event=clock_event,
        )
        for item in due
    ]
def build_affect_residue_close_event(
    *,
    world_id: str,
    episode: AffectEpisodeProjection,
    baselines: tuple[AffectBaselineProjection, ...],
    clock: ClockObservation,
    clock_event: WorldEvent,
) -> WorldEvent:
    if clock.world_id != world_id:
        raise ValueError("affect residue close clock belongs to another world")
    if clock_event.world_id != world_id or clock_event.event_type != "ClockAdvanced":
        raise ValueError("affect residue close requires its ClockAdvanced authority")
    if clock_event.logical_time != clock.logical_time_to:
        raise ValueError("affect residue close clock event does not match the observation")
    baseline_by_dimension = {item.dimension: item.baseline_bp for item in baselines}
    results = tuple(
        AffectComponentDecay(
            component_id=component.component_id,
            before_intensity_bp=component.decay_anchor_intensity_bp,
            after_intensity_bp=live_component_intensity_bp(
                component,
                baseline_bp=baseline_by_dimension.get(component.dimension, 0),
                at=clock.logical_time_to,
            ),
            config_version=component.decay_profile.config_version,
            table_digest=component.decay_profile.table_digest,
            config_digest=component.decay_profile.config_digest,
        )
        for component in episode.components
    )
    payload = AffectEpisodeDecayedPayload(
        change_id=f"change:affect-decay:{episode.episode_id}:{episode.entity_revision}",
        transition_id=(
            f"transition:affect-decay:{episode.episode_id}:"
            f"{episode.entity_revision}:{clock_event.event_id}"
        ),
        expected_entity_revision=episode.entity_revision,
        evidence_refs=(
            EvidenceRef(
                ref_id=f"clock:{clock.logical_time_to.isoformat()}",
                evidence_type="clock_observation",
                claim_purpose="current_fact",
            ),
        ),
        policy_refs=episode.origin.policy_refs,
        episode_id=episode.episode_id,
        from_logical_time=episode.updated_at,
        to_logical_time=clock.logical_time_to,
        component_results=results,
    ).model_dump(mode="json")
    event_type = "AffectEpisodeDecayed"
    return WorldEvent.from_payload(
        schema_version=clock.schema_version,
        event_id=(
            f"event:affect-decay:{episode.episode_id}:"
            f"{episode.entity_revision}:{clock_event.event_id}"
        ),
        world_id=world_id,
        event_type=event_type,
        logical_time=clock.logical_time_to,
        created_at=clock.created_at,
        actor="system:affect-clock",
        source="scheduler",
        trace_id=clock.trace_id,
        causation_id=clock_event.event_id,
        correlation_id=clock.correlation_id,
        idempotency_key=domain_idempotency_key(
            event_type=event_type, world_id=world_id, payload=payload
        )
        or f"affect-decay:{episode.episode_id}:{episode.entity_revision}:{clock.tick_id}",
        payload=payload,
    )
__all__ = [
    "AffectDynamicsSnapshot",
    "ComponentAffectDynamics",
    "LivingRegulationContext",
    "LivingRegulationEvidence",
    "build_affect_residue_close_event",
    "build_due_affect_residue_close_events",
    "evaluate_live_affect_state",
    "extract_living_regulation_context",
]
