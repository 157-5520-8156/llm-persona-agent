from __future__ import annotations
from datetime import UTC, datetime, timedelta
import json
from .weighted_table import inject_nothing_mass, pick_weighted_token
NPC_DECISION_OPPORTUNITY_REF = "npc-ecology:decision-opportunity"
NPC_DECISION_NOTHING_REF = "nothing:npc-ecology-decision"
NPC_DECISION_OPPORTUNITY_MASS_BP = 2_800
NPC_WEEKLY_ACTOR_DECISION_CAP = 21
NPC_DECISION_WINDOW_DAYS = 7


def _to_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def _extract_npc_actor_attempt_key(
    *,
    event_id: str,
    payload: object,
) -> str | None:
    if not isinstance(payload, dict):
        return None
    audit_json = payload.get("audit_json")
    if not isinstance(audit_json, str) or "npc_ecology_actor" not in audit_json:
        return None
    try:
        audit = json.loads(audit_json)
    except json.JSONDecodeError:
        attempt_id = payload.get("attempt_id")
        if isinstance(attempt_id, str) and attempt_id:
            return attempt_id
        return None
    route = audit.get("route") if isinstance(audit, dict) else None
    if not isinstance(route, dict) or route.get("reason_code") != "npc_ecology_actor":
        return None
    attempt_id = payload.get("attempt_id")
    if isinstance(attempt_id, str) and attempt_id:
        return attempt_id
    return str(payload.get("model_call_id") or event_id)


def draw_npc_decision_occasion(
    *,
    wake_event_ref: str,
    opportunity_mass_bp: int = NPC_DECISION_OPPORTUNITY_MASS_BP,
) -> bool:
    if opportunity_mass_bp <= 0:
        return False
    weights = inject_nothing_mass(
        {NPC_DECISION_OPPORTUNITY_REF: int(opportunity_mass_bp)},
        nothing_ref=NPC_DECISION_NOTHING_REF,
    )
    token = pick_weighted_token(
        weights,
        {
            "lane": "npc_ecology_decision_occasion",
            "wake_event_ref": wake_event_ref,
            "opportunity_mass_bp": int(opportunity_mass_bp),
        },
    )
    return token == NPC_DECISION_OPPORTUNITY_REF


def count_npc_actor_model_calls(
    *,
    projection: object,
    ledger: object,
    logical_time: datetime,
    window_days: int = NPC_DECISION_WINDOW_DAYS,
) -> int:
    end_utc = _to_utc(logical_time)
    window_start = end_utc - timedelta(days=window_days)
    seen_attempt_ids: set[str] = set()

    # ModelResultRecorded belongs to RevisionClass.DELIBERATION, so production
    # SQLiteWorldLedger does NOT include it in committed_world_event_refs.
    # Query ledger.recent_events_by_type first (matching npc_ecology_health.py),
    # then also scan committed_world_event_refs for lightweight mock ledgers.
    recent_reader = getattr(ledger, "recent_events_by_type", None)
    if callable(recent_reader):
        try:
            recent_events = recent_reader(
                event_types=frozenset({"ModelResultRecorded"}),
                since=window_start,
                limit=16_384,
            )
        except TypeError:
            recent_events = ()
        for event in recent_events:
            ev_time = getattr(event, "logical_time", None)
            if not isinstance(ev_time, datetime):
                continue
            ev_utc = _to_utc(ev_time)
            if ev_utc < window_start or ev_utc > end_utc:
                continue
            payload_reader = getattr(event, "payload", None)
            if not callable(payload_reader):
                continue
            key = _extract_npc_actor_attempt_key(
                event_id=str(getattr(event, "event_id", "")),
                payload=payload_reader(),
            )
            if key:
                seen_attempt_ids.add(key)

    lookup = getattr(ledger, "lookup_event_commit", None)
    if callable(lookup):
        for ref in getattr(projection, "committed_world_event_refs", ()):
            ref_time = getattr(ref, "logical_time", None)
            if not isinstance(ref_time, datetime):
                continue
            ref_utc = _to_utc(ref_time)
            if ref_utc < window_start or ref_utc > end_utc:
                continue
            if getattr(ref, "event_type", None) != "ModelResultRecorded":
                continue
            located = lookup(ref.event_id)
            if located is None:
                continue
            key = _extract_npc_actor_attempt_key(
                event_id=ref.event_id,
                payload=located[0].payload(),
            )
            if key:
                seen_attempt_ids.add(key)

    return len(seen_attempt_ids)


def npc_weekly_actor_cap_exceeded(
    *,
    projection: object,
    ledger: object,
    logical_time: datetime,
    weekly_cap: int = NPC_WEEKLY_ACTOR_DECISION_CAP,
) -> bool:
    if weekly_cap <= 0:
        return True
    return (
        count_npc_actor_model_calls(
            projection=projection,
            ledger=ledger,
            logical_time=logical_time,
        )
        >= weekly_cap
    )
__all__ = [
    "NPC_DECISION_NOTHING_REF",
    "NPC_DECISION_OPPORTUNITY_MASS_BP",
    "NPC_DECISION_OPPORTUNITY_REF",
    "NPC_DECISION_WINDOW_DAYS",
    "NPC_WEEKLY_ACTOR_DECISION_CAP",
    "count_npc_actor_model_calls",
    "draw_npc_decision_occasion",
    "npc_weekly_actor_cap_exceeded",
]
