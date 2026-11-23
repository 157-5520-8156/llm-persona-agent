from __future__ import annotations
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
import hashlib
import json
import re
from typing import Literal
from pydantic import Field
from .schema_core import FrozenModel, PrivacyClass

NPC_RELATIONSHIP_VIEW_VERSION = "npc-relationship-view.2"
_RECENT_WINDOW = timedelta(days=7)
RESTING_CLOSENESS_BP = 3_000
_RECENT_SHARED_BP = 450
_OLDER_SHARED_BP = 150
_FAMILIARITY_PER_SHARED_BP = 900

_PRIVACY_RANK: dict[str, int] = {
    "public": 0,
    "shareable": 1,
    "personal": 2,
    "private": 3,
    "withhold": 4,
}
_SHAREABLE_PRIVACY_CLASSES: frozenset[str] = frozenset({"public", "shareable", "personal"})
_KNOWN_NPC_DISPLAY_NAMES: dict[str, str] = {
    "reviewed-person:lin-wan": "林晚",
    "roommate-lin": "林晚",
    "npc:roommate-lin": "林晚",
    "reviewed-person:qiao-ning": "乔宁",
    "roommate-qiao": "乔宁",
    "npc:roommate-qiao": "乔宁",
    "reviewed-person:fan-yuan": "范予安",
    "literature-fan": "范予安",
    "npc:literature-fan": "范予安",
    "reviewed-person:zhou-xu": "周栩",
    "photography-zhou": "周栩",
    "npc:photography-zhou": "周栩",
    "reviewed-person:mother-shen": "沈岚",
    "mother-shen": "沈岚",
    "npc:mother-shen": "沈岚",
    "reviewed-person:father-shen": "陈远",
    "father-shen": "陈远",
    "npc:father-shen": "陈远",
    "reviewed-person:hometown-xu": "徐青禾",
    "hometown-xu": "徐青禾",
    "npc:hometown-xu": "徐青禾",
}


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _clean_prose(raw: str, *, max_chars: int = 120) -> str:
    text = raw.replace("「", "“").replace("」", "”")
    text = re.sub(r"\s+", " ", text.replace("\n", " ")).strip().rstrip("。；; ")
    text = text.replace("。", "，").replace("；", "，").replace(";", "，")
    if len(text) <= max_chars:
        return text
    window = text[: max(1, max_chars - 1)]
    for sep in ("，", "！", "？", "—", "…", "、"):
        cut = window.rfind(sep)
        if cut >= max_chars // 2:
            return window[:cut].rstrip("，、— ") + "…"
    return window.rstrip("，、— ") + "…"


def _max_privacy(first: str | None, second: str | None) -> str:
    f = first if first in _PRIVACY_RANK else "personal"
    s = second if second in _PRIVACY_RANK else f
    return f if _PRIVACY_RANK[f] >= _PRIVACY_RANK[s] else s


def _extract_stored_outcome_prose(raw_text: str, *, _depth: int = 0) -> str:
    stripped = raw_text.strip()
    if not stripped:
        return ""
    if stripped.startswith("{") and _depth < 3:
        try:
            parsed = json.loads(stripped)
        except (TypeError, ValueError):
            parsed = None
        if isinstance(parsed, dict):
            if parsed.get("kind") == "npc_statement":
                utterance = parsed.get("utterance") or parsed.get("text")
                if isinstance(utterance, str) and utterance.strip():
                    return _extract_stored_outcome_prose(utterance, _depth=_depth + 1)
            for key in ("environment_text", "utterance", "text", "summary"):
                val = parsed.get(key)
                if isinstance(val, str) and val.strip():
                    return _extract_stored_outcome_prose(val, _depth=_depth + 1)
            intent_out = parsed.get("intention_outcome")
            if isinstance(intent_out, dict):
                out_txt = intent_out.get("outcome_text") or intent_out.get("text")
                if isinstance(out_txt, str) and out_txt.strip():
                    return _extract_stored_outcome_prose(out_txt, _depth=_depth + 1)
            return ""
    return _clean_prose(stripped, max_chars=110)


def _read_content_text(content_store: object | None, content_ref: str | None) -> str | None:
    if content_store is None or not isinstance(content_ref, str) or not content_ref:
        return None
    reader = getattr(content_store, "read_exact", None)
    if callable(reader):
        try:
            stored = reader(content_ref=content_ref)
        except Exception:
            stored = None
        if stored is not None and isinstance(getattr(stored, "text", None), str):
            return stored.text
    getter = getattr(content_store, "get", None)
    if callable(getter):
        try:
            stored = getter(content_ref)
        except Exception:
            stored = None
        if stored is not None and isinstance(getattr(stored, "text", None), str):
            return stored.text
    return None


def npc_display_name(npc: object, *, content_store: object | None = None) -> str:
    npc_id = str(getattr(npc, "npc_id", "") or "").strip()
    npc_ref = f"npc:{npc_id}" if npc_id else ""
    stable_ref = str(getattr(npc, "stable_identity_ref", "") or "").strip()
    for candidate in (stable_ref, npc_ref, npc_id):
        if candidate and candidate in _KNOWN_NPC_DISPLAY_NAMES:
            return _KNOWN_NPC_DISPLAY_NAMES[candidate]
    raw_desc = _read_content_text(content_store, stable_ref)
    if isinstance(raw_desc, str) and raw_desc.strip():
        lead = re.split(r"[，,。；;（(]", raw_desc.strip(), maxsplit=1)[0].strip()
        if 1 <= len(lead) <= 12 and not lead.startswith(("一名", "两名", "一位", "几位")):
            return _clean_prose(lead, max_chars=16)
        if 2 <= len(raw_desc.strip()) <= 20:
            return _clean_prose(raw_desc.strip(), max_chars=16)
    if stable_ref and not stable_ref.startswith("content:"):
        tail = stable_ref.rsplit(":", 1)[-1].strip()
        if tail and len(tail) <= 24:
            return tail
    return npc_id or npc_ref or "熟人"


class NpcRelationshipReading(FrozenModel):
    npc_ref: str
    closeness_bp: int
    familiarity_bp: int
    settled_shared_count: int
    last_shared_at: datetime | None = None
    source_event_refs: tuple[str, ...] = ()


class SharedHistoryEvidence(FrozenModel):
    npc_ref: str
    settled_shared_count: int
    last_shared_at: datetime | None = None
    source_event_refs: tuple[str, ...] = ()


class NpcSlowRelationshipTrajectory(FrozenModel):
    npc_ref: str
    display_name: str
    stage: str | None = None
    closeness_bp: int
    familiarity_bp: int
    trust_bp: int | None = None
    warmth_bp: int | None = None
    tension_bp: int | None = None
    mutuality_bp: int | None = None
    reliability_bp: int | None = None
    respect_bp: int | None = None
    repair_confidence_bp: int | None = None
    trend: Literal["warming", "cooling", "mixed_unresolved", "steady"] = "steady"
    recent_adjustment_count: int = 0
    recent_deltas: dict[str, int] = Field(default_factory=dict)
    latest_rationale: str | None = None
    last_adjusted_at: datetime | None = None
    settled_shared_count: int = 0
    last_shared_at: datetime | None = None
    source_event_refs: tuple[str, ...] = ()


class NpcObservableDramaHook(FrozenModel):
    npc_ref: str
    display_name: str
    arc_status: Literal["ongoing_unresolved", "active_shared_plan", "recent_shift"]
    beat_count: int
    latest_beat_at: datetime | None = None
    latest_beat_summary: str
    privacy_class: PrivacyClass
    shareable_with_counterpart: bool
    relationship_trajectory: NpcSlowRelationshipTrajectory | None = None
    observable_event_refs: tuple[str, ...] = ()
    hook_line: str


def _npc_participant_aliases(npc: object) -> frozenset[str]:
    npc_ref = f"npc:{npc.npc_id}"
    aliases = {npc_ref}
    edge = getattr(npc, "promotion_edge", None)
    provisional = getattr(edge, "provisional_entity_ref", None)
    if isinstance(provisional, str) and provisional:
        aliases.add(provisional)
    return frozenset(aliases)


def npc_shared_history_evidence(
    projection,
    *,
    protagonist_actor_ref: str,
    npc_refs: tuple[str, ...] | None = None,
) -> tuple[SharedHistoryEvidence, ...]:
    if not protagonist_actor_ref:
        raise ValueError("NPC shared-history evidence requires the protagonist actor ref")
    requested_refs = None if npc_refs is None else frozenset(npc_refs)
    npcs = tuple(
        item
        for item in getattr(projection, "npcs", ())
        if requested_refs is None or f"npc:{item.npc_id}" in requested_refs
    )
    occurrences = tuple(getattr(projection, "world_occurrences", ()))
    evidence: list[SharedHistoryEvidence] = []
    for npc in npcs:
        npc_ref = f"npc:{npc.npc_id}"
        participant_refs = _npc_participant_aliases(npc)
        source_refs: list[str] = []
        last_shared_at: datetime | None = None
        for occurrence in occurrences:
            if (
                occurrence.status != "settled"
                or occurrence.settled_at is None
                or occurrence.settlement_event_ref is None
                or not participant_refs.intersection(occurrence.participant_refs)
                or protagonist_actor_ref not in occurrence.participant_refs
            ):
                continue
            source_refs.append(occurrence.settlement_event_ref)
            if last_shared_at is None or _to_utc(occurrence.settled_at) > _to_utc(last_shared_at):
                last_shared_at = occurrence.settled_at
        evidence.append(
            SharedHistoryEvidence(
                npc_ref=npc_ref,
                settled_shared_count=len(source_refs),
                last_shared_at=last_shared_at,
                source_event_refs=tuple(dict.fromkeys(source_refs)),
            )
        )
    evidence.sort(key=lambda item: item.npc_ref)
    return tuple(evidence)


def npc_relationship_readings(
    projection,
    *,
    protagonist_actor_ref: str,
    npc_refs: tuple[str, ...] | None = None,
) -> tuple[NpcRelationshipReading, ...]:
    if not protagonist_actor_ref:
        raise ValueError("NPC relationship view requires the protagonist actor ref")
    logical_time = getattr(projection, "logical_time", None)
    requested_refs = None if npc_refs is None else frozenset(npc_refs)
    npcs = tuple(
        item
        for item in getattr(projection, "npcs", ())
        if requested_refs is None or f"npc:{item.npc_id}" in requested_refs
    )
    if logical_time is None or not npcs:
        return ()
    now_utc = _to_utc(logical_time)
    occurrences = tuple(getattr(projection, "world_occurrences", ()))
    shared_history = npc_shared_history_evidence(
        projection,
        protagonist_actor_ref=protagonist_actor_ref,
        npc_refs=npc_refs,
    )
    shared_by_ref = {item.npc_ref: item for item in shared_history}
    settled_at_by_ref = {
        occurrence.settlement_event_ref: occurrence.settled_at
        for occurrence in occurrences
        if occurrence.settlement_event_ref is not None and occurrence.settled_at is not None
    }
    readings: list[NpcRelationshipReading] = []
    for npc in npcs:
        npc_ref = f"npc:{npc.npc_id}"
        evidence = shared_by_ref[npc_ref]
        recent = sum(
            now_utc - _to_utc(settled_at_by_ref[ref]) <= _RECENT_WINDOW
            for ref in evidence.source_event_refs
            if ref in settled_at_by_ref
        )
        shared_count = evidence.settled_shared_count
        older = max(shared_count - recent, 0)
        closeness = (
            RESTING_CLOSENESS_BP
            + recent * _RECENT_SHARED_BP
            + older * _OLDER_SHARED_BP
        )
        readings.append(
            NpcRelationshipReading(
                npc_ref=npc_ref,
                closeness_bp=max(0, min(10_000, closeness)),
                familiarity_bp=max(0, min(10_000, shared_count * _FAMILIARITY_PER_SHARED_BP)),
                settled_shared_count=shared_count,
                last_shared_at=evidence.last_shared_at,
                source_event_refs=evidence.source_event_refs,
            )
        )
    readings.sort(key=lambda item: item.npc_ref)
    return tuple(readings)


def npc_relationship_by_ref(
    readings: tuple[NpcRelationshipReading, ...],
) -> dict[str, NpcRelationshipReading]:
    return {item.npc_ref: item for item in readings}


def protagonist_npc_slow_trajectories(
    projection,
    *,
    protagonist_actor_ref: str,
    npc_refs: tuple[str, ...] | None = None,
    content_store: object | None = None,
    window_days: int = 14,
) -> tuple[NpcSlowRelationshipTrajectory, ...]:
    """Compute replay-deterministic protagonist->NPC slow relationship trajectories.

    Combines committed RelationshipStateProjection, RelationshipSlowVariableAdjusted
    adjustments, and protagonist-participated shared history. Never exposes private
    off-screen NPC internal state or withheld records.
    """
    if not protagonist_actor_ref:
        raise ValueError("NPC slow trajectory view requires the protagonist actor ref")
    logical_time = getattr(projection, "logical_time", None)
    now_utc = _to_utc(logical_time) if isinstance(logical_time, datetime) else None
    requested_refs = None if npc_refs is None else frozenset(npc_refs)
    npcs = tuple(
        item
        for item in getattr(projection, "npcs", ())
        if (requested_refs is None or f"npc:{item.npc_id}" in requested_refs)
        and getattr(item, "privacy_class", None) != "withhold"
    )
    if not npcs:
        return ()

    readings_by_ref = (
        npc_relationship_by_ref(
            npc_relationship_readings(
                projection,
                protagonist_actor_ref=protagonist_actor_ref,
                npc_refs=npc_refs,
            )
        )
        if isinstance(logical_time, datetime)
        else {}
    )
    state_by_subject: dict[str, object] = {}
    for st in getattr(projection, "relationship_states", ()) or ():
        subj = getattr(st, "subject_ref", None)
        if isinstance(subj, str) and subj.startswith("npc:"):
            prev = state_by_subject.get(subj)
            if prev is None or getattr(st, "entity_revision", 0) >= getattr(prev, "entity_revision", 0):
                state_by_subject[subj] = st

    adjustments_by_subject: dict[str, list[object]] = {}
    for adj in getattr(projection, "relationship_adjustments", ()) or ():
        subj = getattr(adj, "subject_ref", None)
        if not isinstance(subj, str) or not subj.startswith("npc:"):
            continue
        if getattr(adj, "compensates_adjustment_id", None) is not None:
            continue
        adjustments_by_subject.setdefault(subj, []).append(adj)

    window_delta = timedelta(days=max(1, int(window_days)))
    trajectories: list[NpcSlowRelationshipTrajectory] = []
    for npc in sorted(npcs, key=lambda item: f"npc:{item.npc_id}"):
        npc_ref = f"npc:{npc.npc_id}"
        reading = readings_by_ref.get(npc_ref)
        state = state_by_subject.get(npc_ref)
        raw_adjs = adjustments_by_subject.get(npc_ref, [])
        if reading is None and state is None and not raw_adjs:
            continue
        if (
            state is None
            and not raw_adjs
            and (reading is None or reading.settled_shared_count == 0)
        ):
            continue

        sorted_adjs = sorted(
            raw_adjs,
            key=lambda item: (
                _to_utc(item.adjusted_at) if isinstance(getattr(item, "adjusted_at", None), datetime) else datetime.min.replace(tzinfo=UTC),
                str(getattr(item, "adjustment_id", "")),
            ),
        )
        recent_adjs = [
            adj
            for adj in sorted_adjs
            if now_utc is None
            or not isinstance(getattr(adj, "adjusted_at", None), datetime)
            or (now_utc - _to_utc(adj.adjusted_at)) <= window_delta
        ]

        net_deltas: dict[str, int] = {}
        has_pos_shift = False
        has_neg_shift = False
        neg_magnitude_bp = 0
        for adj in recent_adjs:
            deltas = getattr(adj, "accepted_deltas", None)
            if deltas is None:
                continue
            delta_map = (
                deltas.model_dump(mode="json")
                if hasattr(deltas, "model_dump")
                else dict(deltas)
                if isinstance(deltas, dict)
                else {}
            )
            step_core = 0
            for axis in (
                "closeness_bp",
                "trust_bp",
                "mutuality_bp",
                "reliability_bp",
                "respect_bp",
                "repair_confidence_bp",
            ):
                val = delta_map.get(axis)
                if isinstance(val, int) and not isinstance(val, bool) and val != 0:
                    net_deltas[axis] = net_deltas.get(axis, 0) + val
                    if axis in {"closeness_bp", "trust_bp", "respect_bp", "mutuality_bp"}:
                        step_core += val
                        if val < 0:
                            neg_magnitude_bp += abs(val)
            if step_core > 0:
                has_pos_shift = True
            elif step_core < 0:
                has_neg_shift = True

        net_core = sum(
            net_deltas.get(axis, 0)
            for axis in ("closeness_bp", "trust_bp", "respect_bp", "mutuality_bp")
        )
        if has_pos_shift and has_neg_shift:
            trend: Literal["warming", "cooling", "mixed_unresolved", "steady"] = "mixed_unresolved"
        elif net_core < 0:
            trend = "cooling"
        elif net_core > 0:
            trend = "warming"
        else:
            trend = "steady"

        vars_obj = getattr(state, "variables", None) if state is not None else None
        closeness_bp = (
            int(vars_obj.closeness_bp)
            if vars_obj is not None
            else (reading.closeness_bp if reading is not None else RESTING_CLOSENESS_BP)
        )
        trust_bp = int(vars_obj.trust_bp) if vars_obj is not None else None
        mutuality_bp = int(vars_obj.mutuality_bp) if vars_obj is not None else None
        reliability_bp = int(vars_obj.reliability_bp) if vars_obj is not None else None
        respect_bp = int(vars_obj.respect_bp) if vars_obj is not None else None
        repair_conf_bp = int(vars_obj.repair_confidence_bp) if vars_obj is not None else None
        warmth_bp = (
            max(0, min(10_000, (closeness_bp + mutuality_bp + respect_bp) // 3))
            if mutuality_bp is not None and respect_bp is not None
            else None
        )
        tension_bp: int | None = None
        if neg_magnitude_bp > 0 or state is not None:
            tension_bp = max(0, min(10_000, neg_magnitude_bp))

        latest_adj = sorted_adjs[-1] if sorted_adjs else None
        raw_rationale = getattr(latest_adj, "rationale_code", None) if latest_adj is not None else None
        latest_rationale = (
            _clean_prose(raw_rationale, max_chars=96)
            if isinstance(raw_rationale, str) and raw_rationale.strip()
            else None
        )
        last_adjusted_at = (
            getattr(latest_adj, "adjusted_at", None)
            if latest_adj is not None
            else getattr(state, "last_adjusted_at", None)
            if state is not None
            else None
        )

        source_refs: list[str] = []
        if reading is not None:
            source_refs.extend(reading.source_event_refs)
        state_origin = getattr(state, "origin", None) if state is not None else None
        state_ev = getattr(state_origin, "accepted_event_ref", None)
        if isinstance(state_ev, str) and state_ev:
            source_refs.append(state_ev)

        trajectories.append(
            NpcSlowRelationshipTrajectory(
                npc_ref=npc_ref,
                display_name=npc_display_name(npc, content_store=content_store),
                stage=getattr(state, "stage", None) if state is not None else None,
                closeness_bp=max(0, min(10_000, closeness_bp)),
                familiarity_bp=reading.familiarity_bp if reading is not None else 0,
                trust_bp=trust_bp,
                warmth_bp=warmth_bp,
                tension_bp=tension_bp,
                mutuality_bp=mutuality_bp,
                reliability_bp=reliability_bp,
                respect_bp=respect_bp,
                repair_confidence_bp=repair_conf_bp,
                trend=trend,
                recent_adjustment_count=len(recent_adjs),
                recent_deltas=dict(sorted(net_deltas.items())),
                latest_rationale=latest_rationale,
                last_adjusted_at=last_adjusted_at,
                settled_shared_count=reading.settled_shared_count if reading is not None else 0,
                last_shared_at=reading.last_shared_at if reading is not None else None,
                source_event_refs=tuple(dict.fromkeys(source_refs)),
            )
        )
    trajectories.sort(key=lambda item: item.npc_ref)
    return tuple(trajectories)


def _format_trajectory_tag(traj: NpcSlowRelationshipTrajectory | None) -> str:
    if traj is None:
        return ""
    bits: list[str] = []
    if traj.trust_bp is not None:
        dt = traj.recent_deltas.get("trust_bp", 0)
        arrow = f"↑+{dt}" if dt > 0 else (f"↓{dt}" if dt < 0 else "")
        bits.append(f"信任{traj.trust_bp}bp{arrow}")
    if traj.warmth_bp is not None:
        dc = traj.recent_deltas.get("closeness_bp", 0)
        arrow = f"↑+{dc}" if dc > 0 else (f"↓{dc}" if dc < 0 else "")
        bits.append(f"热络{traj.warmth_bp}bp{arrow}")
    if traj.tension_bp is not None and traj.tension_bp > 0:
        bits.append(f"拉扯{traj.tension_bp}bp")
    if traj.trend == "mixed_unresolved":
        bits.append("冷暖反复未翻篇")
    elif traj.trend == "cooling":
        bits.append("近期转冷")
    elif traj.trend == "warming" and not bits:
        bits.append("近期回暖")
    return "、".join(bits[:3])


def extract_observable_npc_drama_hooks(
    projection,
    *,
    protagonist_actor_ref: str,
    content_store: object | None = None,
    window_days: int = 14,
    limit: int = 4,
) -> tuple[NpcObservableDramaHook, ...]:
    """Extract replay-deterministic, protagonist-observable NPC drama & continuity hooks.

    Strict ADR-0010 observability & privacy invariants:
    - Never exposes `withhold` occurrences, outcomes, plans, or perceptions.
    - Never exposes off-screen NPC-only occurrences or private NPC inner monologue.
    - Preserves exact privacy floor (`private` beats are NEVER marked shareable).
    """
    if not protagonist_actor_ref:
        raise ValueError("Observable NPC drama hooks require the protagonist actor ref")
    if limit <= 0:
        return ()

    logical_time = getattr(projection, "logical_time", None)
    now_utc = _to_utc(logical_time) if isinstance(logical_time, datetime) else None
    window_delta = timedelta(days=max(1, int(window_days)))

    npcs = tuple(
        item
        for item in getattr(projection, "npcs", ())
        if getattr(item, "privacy_class", None) != "withhold"
    )
    if not npcs:
        return ()

    trajectories = {
        item.npc_ref: item
        for item in protagonist_npc_slow_trajectories(
            projection,
            protagonist_actor_ref=protagonist_actor_ref,
            content_store=content_store,
            window_days=window_days,
        )
    }

    occurrences = tuple(getattr(projection, "world_occurrences", ()) or ())
    plans = tuple(getattr(projection, "plans", ()) or ())
    perceptions = tuple(getattr(projection, "external_perceptions", ()) or ())

    hooks: list[NpcObservableDramaHook] = []
    for npc in npcs:
        npc_ref = f"npc:{npc.npc_id}"
        aliases = _npc_participant_aliases(npc)
        display_name = npc_display_name(npc, content_store=content_store)
        npc_floor = str(getattr(npc, "privacy_class", "personal") or "personal")
        traj = trajectories.get(npc_ref)

        # Collect protagonist-observable beats: (occurred_at, summary, privacy_class, event_ref, is_open_plan)
        beats: list[tuple[datetime | None, str, str, str, bool]] = []
        observed_event_ids: set[str] = set()

        for occ in occurrences:
            if occ.status != "settled" or occ.settlement_event_ref is None:
                continue
            parts = set(getattr(occ, "participant_refs", ()) or ())
            if protagonist_actor_ref not in parts or not aliases.intersection(parts):
                continue
            occ_vis = str(getattr(occ, "visibility", "personal") or "personal")
            if occ_vis == "withhold":
                continue
            result_id = getattr(occ, "result_id", None)
            selected_out = next(
                (
                    co
                    for co in (getattr(occ, "candidate_outcomes", ()) or ())
                    if getattr(co, "result_id", None) == result_id
                ),
                None,
            )
            out_priv = str(getattr(selected_out, "privacy_class", occ_vis) or occ_vis) if selected_out is not None else occ_vis
            if out_priv == "withhold":
                continue
            eff_priv = _max_privacy(npc_floor, _max_privacy(occ_vis, out_priv))
            if eff_priv == "withhold":
                continue
            settled_at = getattr(occ, "settled_at", None)
            if (
                now_utc is not None
                and isinstance(settled_at, datetime)
                and (now_utc - _to_utc(settled_at)) > window_delta
            ):
                continue
            observed_event_ids.add(occ.settlement_event_ref)
            summary = ""
            if selected_out is not None:
                raw_txt = _read_content_text(
                    content_store,
                    getattr(selected_out, "content_ref", None) or getattr(selected_out, "result_payload_ref", None),
                )
                if raw_txt:
                    summary = _extract_stored_outcome_prose(raw_txt)
            if not summary:
                loc = str(getattr(occ, "location_ref", "") or "").rsplit(":", 1)[-1]
                summary = (
                    f"和{display_name}在{loc}碰过一次面"
                    if loc
                    else f"和{display_name}有过一次正面照面"
                )
            beats.append((settled_at, summary, eff_priv, occ.settlement_event_ref, False))

        has_open_shared_plan = False
        for plan in plans:
            if plan.status not in {"planned", "active"}:
                continue
            plan_priv = str(getattr(plan, "privacy_class", "personal") or "personal")
            if plan_priv == "withhold":
                continue
            parts = set(getattr(plan, "participant_refs", ()) or ())
            owner = getattr(plan, "owner_actor_ref", None)
            if protagonist_actor_ref not in parts:
                continue
            if owner not in aliases and not aliases.intersection(parts):
                continue
            eff_priv = _max_privacy(npc_floor, plan_priv)
            if eff_priv == "withhold":
                continue
            origin = getattr(plan, "authority_origin", None)
            ev_ref = getattr(origin, "accepted_event_ref", None) or plan.plan_id
            plan_at = (
                getattr(plan, "last_transitioned_at", None)
                or (getattr(plan.scheduled_window, "opens_at", None) if getattr(plan, "scheduled_window", None) is not None else None)
            )
            act_kind = _clean_prose(str(getattr(plan, "activity_kind", "") or "共同安排"), max_chars=48)
            has_open_shared_plan = True
            beats.append((plan_at, f"和{display_name}有未完安排：{act_kind}", eff_priv, ev_ref, True))

        for perc in perceptions:
            if getattr(perc, "actor_ref", None) != protagonist_actor_ref:
                continue
            perc_priv = str(getattr(perc, "privacy_class", "shareable") or "shareable")
            if perc_priv == "withhold":
                continue
            attended = set(getattr(perc, "attended_context_refs", ()) or ())
            if not aliases.intersection(attended):
                continue
            ev_ref = getattr(perc, "accepted_event_ref", None)
            if not isinstance(ev_ref, str) or not ev_ref:
                continue
            perc_at = (
                getattr(perc, "encountered_world_time", None)
                or getattr(perc, "observed_wall_time", None)
                or getattr(perc, "perceived_at", None)
                or getattr(perc, "observed_at", None)
            )
            if (
                now_utc is not None
                and isinstance(perc_at, datetime)
                and (now_utc - _to_utc(perc_at)) > window_delta
            ):
                continue
            perc_txt = _clean_prose(
                str(getattr(perc, "subjective_summary", None) or getattr(perc, "headline", None) or ""),
                max_chars=100,
            )
            if perc_txt:
                eff_priv = _max_privacy(npc_floor, perc_priv)
                if eff_priv != "withhold":
                    observed_event_ids.add(ev_ref)
                    beats.append((perc_at, perc_txt, eff_priv, ev_ref, False))

        # Observable NpcStateChanged continuity marker ONLY if tied to protagonist-observed events
        # (NEVER reads private inner_state_content_ref or pending_impulse_summary).
        subjective = getattr(npc, "subjective_state", None)
        observable_state_shift = False
        if subjective is not None and observed_event_ids:
            subj_refs = set(getattr(subjective, "source_event_refs", ()) or ())
            if subj_refs.intersection(observed_event_ids):
                observable_state_shift = True

        # Protagonist's own recent slow relationship adjustment rationale (always private to protagonist)
        has_recent_rel_shift = bool(
            traj is not None and (traj.recent_adjustment_count > 0 or traj.latest_rationale)
        )
        if has_recent_rel_shift and traj is not None and traj.latest_rationale:
            rel_ev = next(
                (ref for ref in reversed(traj.source_event_refs) if ref.startswith("event:")),
                f"relationship:{npc_ref}",
            )
            beats.append((traj.last_adjusted_at, traj.latest_rationale, "private", rel_ev, False))

        if not beats:
            continue

        beats.sort(
            key=lambda item: (
                _to_utc(item[0]) if isinstance(item[0], datetime) else datetime.min.replace(tzinfo=UTC),
                item[3],
            )
        )
        latest_at, latest_summary, latest_priv, _latest_ref, _latest_is_plan = beats[-1]

        # If we have a recent shareable/personal campus beat in addition to a private internal
        # relationship note, keep the hook's privacy strictly matched to the beat whose text is surfaced.
        beat_count = len({b[3] for b in beats})
        is_unresolved = (
            has_open_shared_plan
            or (traj is not None and traj.trend in {"mixed_unresolved", "cooling"})
            or beat_count >= 2
            or observable_state_shift
        )
        if has_open_shared_plan:
            arc_status: Literal["ongoing_unresolved", "active_shared_plan", "recent_shift"] = "active_shared_plan"
        elif is_unresolved:
            arc_status = "ongoing_unresolved"
        else:
            arc_status = "recent_shift"

        traj_tag = _format_trajectory_tag(traj)
        meta_parts: list[str] = []
        if beat_count >= 2:
            meta_parts.append(f"近期{beat_count}次连续动静")
        elif has_open_shared_plan:
            meta_parts.append("有待续安排")
        if traj_tag:
            meta_parts.append(traj_tag)
        meta_str = f"（{'；'.join(meta_parts)}）" if meta_parts else ""
        hook_line = _clean_prose(f"{display_name}{meta_str}：{latest_summary}", max_chars=140)

        ev_refs = tuple(sorted({b[3] for b in beats if isinstance(b[3], str) and b[3]}))
        final_priv: PrivacyClass = latest_priv if latest_priv in _PRIVACY_RANK and latest_priv != "withhold" else "personal"  # type: ignore[assignment]
        hooks.append(
            NpcObservableDramaHook(
                npc_ref=npc_ref,
                display_name=display_name,
                arc_status=arc_status,
                beat_count=beat_count,
                latest_beat_at=latest_at,
                latest_beat_summary=latest_summary,
                privacy_class=final_priv,
                shareable_with_counterpart=final_priv in _SHAREABLE_PRIVACY_CLASSES,
                relationship_trajectory=traj,
                observable_event_refs=ev_refs,
                hook_line=hook_line,
            )
        )

    hooks.sort(
        key=lambda item: (
            0 if item.arc_status == "ongoing_unresolved" else (1 if item.arc_status == "active_shared_plan" else 2),
            -(_to_utc(item.latest_beat_at).timestamp()) if isinstance(item.latest_beat_at, datetime) else 0.0,
            -item.beat_count,
            item.npc_ref,
        )
    )
    return tuple(hooks[:limit])


def build_observable_npc_updates_view(
    projection,
    *,
    protagonist_actor_ref: str,
    content_store: object | None = None,
    window_days: int = 14,
    limit: int = 4,
) -> dict[str, object]:
    """Build a bounded, compact read-only view of npc_updates & social_drama_hooks."""
    hooks = extract_observable_npc_drama_hooks(
        projection,
        protagonist_actor_ref=protagonist_actor_ref,
        content_store=content_store,
        window_days=window_days,
        limit=limit,
    )
    npc_updates = [
        {
            "npc_ref": h.npc_ref,
            "display_name": h.display_name,
            "arc_status": h.arc_status,
            "beat_count": h.beat_count,
            "latest_beat_at": h.latest_beat_at.isoformat() if h.latest_beat_at else None,
            "summary": h.latest_beat_summary,
            "privacy_class": h.privacy_class,
            "shareable_with_counterpart": h.shareable_with_counterpart,
            "observable_event_refs": list(h.observable_event_refs),
        }
        for h in hooks
    ]
    social_drama_hooks = [h.hook_line for h in hooks]
    return {
        "npc_updates": npc_updates,
        "social_drama_hooks": social_drama_hooks,
    }


def _shared_history_fact(reading: NpcRelationshipReading) -> str:
    if reading.last_shared_at is None:
        return f"已结算共同经历 {reading.settled_shared_count} 次"
    return (
        f"已结算共同经历 {reading.settled_shared_count} 次；"
        f"最近一次发生于 {reading.last_shared_at.isoformat()}"
    )


def _cap_advisory_source_refs(
    ref_groups: Sequence[Sequence[str]],
    *,
    limit: int = 32,
) -> tuple[str, ...]:
    """Select up to `limit` unique refs, taking newest refs round-robin across groups
    so every represented NPC/hook retains provenance without exceeding ResolvedItemMetadata's 32-ref cap."""
    if limit < 1:
        return ()
    reversed_groups = [
        list(dict.fromkeys(reversed(tuple(group)))) for group in ref_groups if group
    ]
    selected: list[str] = []
    seen: set[str] = set()
    depth = 0
    while len(selected) < limit:
        added_any = False
        for group in reversed_groups:
            if depth < len(group):
                added_any = True
                ref = group[depth]
                if ref not in seen:
                    seen.add(ref)
                    selected.append(ref)
                    if len(selected) >= limit:
                        break
        if not added_any:
            break
        depth += 1
    selected.reverse()
    return tuple(selected)


def npc_relationship_advisories(
    projection,
    *,
    protagonist_actor_ref: str,
    content_store: object | None = None,
) -> tuple:
    from .context_capsule import InnerAdvisoryCandidate, InnerAdvisoryProjection

    logical_time = getattr(projection, "logical_time", None)
    if not isinstance(logical_time, datetime):
        return ()

    committed_ids = {
        item.event_id
        for item in getattr(projection, "committed_world_event_refs", ()) or ()
        if isinstance(getattr(item, "event_id", None), str)
    }
    trajectories = {
        item.npc_ref: item
        for item in protagonist_npc_slow_trajectories(
            projection,
            protagonist_actor_ref=protagonist_actor_ref,
            content_store=content_store,
        )
    }
    readings = tuple(
        sorted(
            (
                item
                for item in npc_relationship_readings(
                    projection,
                    protagonist_actor_ref=protagonist_actor_ref,
                )
                if item.source_event_refs
            ),
            key=lambda item: (
                -(_to_utc(item.last_shared_at).timestamp()) if isinstance(item.last_shared_at, datetime) else 0.0,
                -item.settled_shared_count,
                item.npc_ref,
            ),
        )[:3]
    )
    npc_names = {
        f"npc:{npc.npc_id}": npc_display_name(npc, content_store=content_store)
        for npc in getattr(projection, "npcs", ())
    }
    advisories: list[InnerAdvisoryProjection] = []
    if readings:
        candidates = []
        for reading in readings:
            traj = trajectories.get(reading.npc_ref)
            traj_tag = _format_trajectory_tag(traj)
            base_fact = _shared_history_fact(reading)
            if traj_tag:
                base_fact = f"{base_fact}；{traj_tag}"
            candidates.append(
                InnerAdvisoryCandidate(
                    candidate_ref="npc-relationship:" + _digest(reading.npc_ref),
                    value=(
                        f"和{npc_names.get(reading.npc_ref, reading.npc_ref)}："
                        + base_fact
                    )[:256],
                    weight_bp=10_000,
                    confidence_bp=10_000,
                )
            )
        source_refs = _cap_advisory_source_refs(
            tuple(reading.source_event_refs for reading in readings),
            limit=32,
        )
        advisories.append(
            InnerAdvisoryProjection(
                advisory_id="advisory:npc-relationships:" + _digest(source_refs),
                kind="npc_relationships",
                source_refs=source_refs,
                candidate_refs=tuple(item.candidate_ref for item in candidates),
                candidates=tuple(candidates),
                confidence_bp=6_000,
                expiry=logical_time + timedelta(days=1),
                producer_version=NPC_RELATIONSHIP_VIEW_VERSION,
            )
        )

    drama_hooks = extract_observable_npc_drama_hooks(
        projection,
        protagonist_actor_ref=protagonist_actor_ref,
        content_store=content_store,
        limit=3,
    )
    if drama_hooks:
        drama_source_refs = _cap_advisory_source_refs(
            tuple(
                tuple(
                    ref
                    for ref in hook.observable_event_refs
                    if not committed_ids or ref in committed_ids
                )
                for hook in drama_hooks
            ),
            limit=32,
        )
        if drama_source_refs:
            drama_candidates = tuple(
                InnerAdvisoryCandidate(
                    candidate_ref="npc-drama-hook:" + _digest([hook.npc_ref, hook.arc_status]),
                    value=hook.hook_line[:220],
                    weight_bp=9_000 if hook.arc_status != "recent_shift" else 7_000,
                    confidence_bp=9_000,
                )
                for hook in drama_hooks
            )
            advisories.append(
                InnerAdvisoryProjection(
                    advisory_id="advisory:npc-drama-hooks:" + _digest(drama_source_refs),
                    kind="npc_drama_hooks",
                    source_refs=drama_source_refs,
                    candidate_refs=tuple(item.candidate_ref for item in drama_candidates),
                    candidates=drama_candidates,
                    confidence_bp=6_500,
                    expiry=logical_time + timedelta(days=1),
                    producer_version=NPC_RELATIONSHIP_VIEW_VERSION,
                )
            )

    return tuple(advisories)


__all__ = [
    "NPC_RELATIONSHIP_VIEW_VERSION",
    "RESTING_CLOSENESS_BP",
    "NpcObservableDramaHook",
    "NpcRelationshipReading",
    "NpcSlowRelationshipTrajectory",
    "SharedHistoryEvidence",
    "build_observable_npc_updates_view",
    "extract_observable_npc_drama_hooks",
    "npc_display_name",
    "npc_relationship_advisories",
    "npc_relationship_by_ref",
    "npc_relationship_readings",
    "npc_shared_history_evidence",
    "protagonist_npc_slow_trajectories",
]
