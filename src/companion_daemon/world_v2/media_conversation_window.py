from __future__ import annotations
from collections import OrderedDict
from datetime import datetime, timedelta
from threading import RLock
from typing import Sequence
from .media_delivery_interaction import (
    PhotoDeliveryReactionAftermath,
    compile_photo_delivery_reaction_aftermath,
    format_photo_reaction_aftermath_line,
)
from .projection_lookup import lookup_all, lookup_first
_PAYLOAD_CACHE_LOCK = RLock()
_DISPLAY_PAYLOAD_CACHE: OrderedDict[tuple[str, str], object] = OrderedDict()
_ATTEMPT_PAYLOAD_CACHE: OrderedDict[tuple[str, str], object] = OrderedDict()
_MAX_PAYLOAD_CACHE = 512
CONVERSATION_SELECTION_TTL = timedelta(minutes=30)
MEDIA_DECLINE_COOLDOWN = timedelta(hours=4)
REASK_STATUSES = frozenset({"selected", "planned", "generated"})
def latest_selection_decided_at(
    projection: object, *, candidate_id: str
) -> datetime | None:
    """Latest ``MediaSelectionProposalRecorded`` time for this candidate.
    The revision carries ``decided_at`` because the proposal event is
    DELIBERATION-class and is therefore absent from
    ``committed_world_event_refs``.  Revisions written before that field
    existed still resolve through the world-ref lookup when their proposal
    happens to be mirrored there.
    """
    if not isinstance(candidate_id, str) or not candidate_id:
        return None
    committed_refs = getattr(projection, "committed_world_event_refs", ()) or ()
    times: list[datetime] = []
    for rev in getattr(projection, "proposal_revisions", ()) or ():
        if getattr(rev, "candidate_id", None) != candidate_id:
            continue
        at = getattr(rev, "decided_at", None)
        if not isinstance(at, datetime):
            proposal_ref = getattr(rev, "proposal_event_ref", None)
            committed = (
                lookup_first(committed_refs, "event_id", proposal_ref)
                if isinstance(proposal_ref, str)
                else None
            )
            at = getattr(committed, "logical_time", None) if committed is not None else None
        if isinstance(at, datetime):
            times.append(at)
    return max(times) if times else None
def candidate_has_delivery(projection: object, *, candidate_id: str) -> bool:
    opportunity_ids = {
        getattr(item, "opportunity_id", None)
        for item in getattr(projection, "media_opportunities", ()) or ()
        if getattr(item, "candidate_id", None) == candidate_id
    }
    plan_ids = {
        getattr(item, "plan_id", None)
        for item in getattr(projection, "media_plans", ()) or ()
        if getattr(item, "opportunity_id", None) in opportunity_ids
    }
    return any(
        getattr(item, "plan_id", None) in plan_ids
        for item in getattr(projection, "media_deliveries", ()) or ()
    )
def selection_decision_at(
    projection: object,
    *,
    candidate_id: str | None = None,
    plan: object | None = None,
) -> datetime | None:
    resolved_candidate = candidate_id
    if resolved_candidate is None and plan is not None:
        opportunity_id = getattr(plan, "opportunity_id", None)
        for item in getattr(projection, "media_opportunities", ()) or ():
            if getattr(item, "opportunity_id", None) == opportunity_id:
                resolved = getattr(item, "candidate_id", None)
                if isinstance(resolved, str) and resolved:
                    resolved_candidate = resolved
                break
    if isinstance(resolved_candidate, str) and resolved_candidate:
        decided = latest_selection_decided_at(
            projection, candidate_id=resolved_candidate
        )
        if decided is not None:
            return decided
    frozen = getattr(plan, "frozen_at", None) if plan is not None else None
    return frozen if isinstance(frozen, datetime) else None
def conversation_window_expires_at(
    decided_at: datetime, *, ttl: timedelta = CONVERSATION_SELECTION_TTL
) -> datetime:
    return decided_at + ttl
def conversation_send_allowed(
    projection: object,
    *,
    logical_time: datetime,
    candidate_id: str | None = None,
    plan: object | None = None,
    ttl: timedelta = CONVERSATION_SELECTION_TTL,
) -> bool:
    decided = selection_decision_at(
        projection, candidate_id=candidate_id, plan=plan
    )
    if decided is None:
        return False
    return logical_time < conversation_window_expires_at(decided, ttl=ttl)
def is_reask_eligible(
    projection: object,
    *,
    candidate: object,
    logical_time: datetime,
    ttl: timedelta = CONVERSATION_SELECTION_TTL,
) -> bool:
    candidate_id = getattr(candidate, "candidate_id", None)
    status = getattr(candidate, "status", None)
    if not isinstance(candidate_id, str) or status not in REASK_STATUSES:
        return False
    expires_at = getattr(candidate, "expires_at", None)
    if (
        not isinstance(expires_at, datetime)
        or expires_at <= logical_time
        or getattr(candidate, "opened_at", None) is None
        or not getattr(candidate, "source_events", ())
    ):
        return False
    if candidate_has_delivery(projection, candidate_id=candidate_id):
        return False
    plan = _plan_for_candidate(projection, candidate_id=candidate_id)
    decided = selection_decision_at(
        projection, candidate_id=candidate_id, plan=plan
    )
    if decided is None:
        return False
    return logical_time >= conversation_window_expires_at(decided, ttl=ttl)
def _plan_for_candidate(projection: object, *, candidate_id: str) -> object | None:
    opportunity_ids = {
        getattr(item, "opportunity_id", None)
        for item in getattr(projection, "media_opportunities", ()) or ()
        if getattr(item, "candidate_id", None) == candidate_id
    }
    for item in getattr(projection, "media_plans", ()) or ():
        if getattr(item, "opportunity_id", None) in opportunity_ids:
            return item
    return None
_CROSS_LANE_CLAUSE_MAX = 220
def _delivery_count(projection: object) -> int:
    deliveries = getattr(projection, "media_deliveries", ()) or ()
    actions = getattr(projection, "actions", ()) or ()
    action_deliveries = sum(
        1
        for item in actions
        if getattr(item, "kind", None) == "media_delivery"
        and getattr(item, "state", None) in {"provider_accepted", "delivered"}
    )
    return max(len(deliveries), action_deliveries)
def media_cross_lane_timing_clause(
    projection: object,
    *,
    logical_time: datetime | None = None,
    max_chars: int = _CROSS_LANE_CLAUSE_MAX,
) -> str:
    at = logical_time or getattr(projection, "logical_time", None)
    if at is None:
        return ""
    clauses: list[str] = []
    delivered = _delivery_count(projection)
    if delivered:
        noun = "photo" if delivered == 1 else "photos"
        clauses.append(
            f"{delivered} {noun} already reached him on the ledger (MediaDeliveryShared)."
        )
    for candidate in getattr(projection, "photo_candidates", ()) or ():
        candidate_id = getattr(candidate, "candidate_id", None)
        if not isinstance(candidate_id, str) or not candidate_id:
            continue
        if candidate_has_delivery(projection, candidate_id=candidate_id):
            continue
        expires_at = getattr(candidate, "expires_at", None)
        if isinstance(expires_at, datetime) and expires_at <= at:
            clauses.append(
                "A photo candidate she opened has expired and is no longer choosable."
            )
            continue
        decided = selection_decision_at(
            projection, candidate_id=candidate_id, plan=_plan_for_candidate(
                projection, candidate_id=candidate_id
            ),
        )
        if decided is None:
            continue
        if conversation_send_allowed(
            projection, logical_time=at, candidate_id=candidate_id
        ):
            minutes = max(0, int((at - decided).total_seconds()) // 60)
            clauses.append(
                "A photo send decision is still inside the same-sitting auto-send window"
                + (f" (about {minutes} minutes since she chose it)." if minutes else ".")
            )
        elif is_reask_eligible(projection, candidate=candidate, logical_time=at):
            minutes = max(0, int((at - decided).total_seconds()) // 60)
            clauses.append(
                "A photo send decision is no longer auto-sending"
                + (
                    f" (about {minutes} minutes since she chose it); "
                    "the candidate may still be choosable."
                    if minutes
                    else "; the candidate may still be choosable."
                )
            )
    if not clauses:
        return ""
    body = " ".join(dict.fromkeys(clauses))
    suffix = " Timing evidence only; she still decides."
    room = max(0, max_chars - len(suffix))
    return (body[:room].rstrip() + suffix) if room else suffix[:max_chars]
_HER_MEDIA_REQUEST_WINDOW = timedelta(hours=2)
def _has_active_media_request_or_display(
    projection: object,
    *,
    logical_time: datetime | None,
    ledger: object | None,
) -> tuple[bool, bool]:
    for process in getattr(projection, "trigger_processes", ()) or ():
        if (
            getattr(process, "process_kind", None) == "media_request"
            and getattr(process, "state", None) != "terminal"
        ):
            return True, False
    committed_refs = getattr(projection, "committed_world_event_refs", ()) or ()
    if isinstance(logical_time, datetime):
        for manifest in getattr(projection, "expression_plan_manifests", ()) or ():
            if getattr(manifest, "media_request", "none") != "consider_available_candidate":
                continue
            acc_ref = getattr(manifest, "acceptance_event_ref", None)
            accepted = (
                lookup_first(committed_refs, "event_id", acc_ref)
                if isinstance(acc_ref, str)
                else None
            )
            accepted_at = getattr(accepted, "logical_time", None) if accepted is not None else None
            if (
                isinstance(accepted_at, datetime)
                and logical_time - accepted_at <= _HER_MEDIA_REQUEST_WINDOW
            ):
                return True, False
    live_displays = False
    lookup = getattr(ledger, "lookup_event_commit", None)
    if callable(lookup):
        from .declared_display_contract import (
            DECLARED_DISPLAY_EVENT_TYPES,
            DECLARED_DISPLAY_RECORDED,
            DECLARED_DISPLAY_WITHDRAWN,
            DeclaredDisplayRecordedPayload,
            DeclaredDisplayWithdrawnPayload,
        )
        recorded_refs = lookup_all(committed_refs, "event_type", DECLARED_DISPLAY_RECORDED)
        withdrawn_refs = lookup_all(committed_refs, "event_type", DECLARED_DISPLAY_WITHDRAWN)
        if not recorded_refs and not withdrawn_refs:
            return False, False
        display_refs = (
            recorded_refs
            if not withdrawn_refs
            else (
                withdrawn_refs
                if not recorded_refs
                else tuple(
                    ref
                    for ref in committed_refs
                    if getattr(ref, "event_type", None) in DECLARED_DISPLAY_EVENT_TYPES
                )
            )
        )
        active_by_recipient: dict[str, bool] = {}
        for ref in display_refs:
            event_id = getattr(ref, "event_id", None)
            payload_hash = getattr(ref, "payload_hash", None)
            if not isinstance(event_id, str) or not isinstance(payload_hash, str):
                continue
            cache_key = (event_id, payload_hash)
            with _PAYLOAD_CACHE_LOCK:
                parsed = _DISPLAY_PAYLOAD_CACHE.get(cache_key)
                if parsed is not None:
                    _DISPLAY_PAYLOAD_CACHE.move_to_end(cache_key)
            if parsed is None:
                located = lookup(event_id)
                if located is None or located[0].payload_hash != payload_hash:
                    continue
                event = located[0]
                if event.event_type == DECLARED_DISPLAY_WITHDRAWN:
                    try:
                        parsed = ("withdrawn", DeclaredDisplayWithdrawnPayload.model_validate_json(event.payload_json))
                    except ValueError:
                        continue
                else:
                    try:
                        parsed = ("recorded", DeclaredDisplayRecordedPayload.model_validate_json(event.payload_json))
                    except ValueError:
                        continue
                with _PAYLOAD_CACHE_LOCK:
                    _DISPLAY_PAYLOAD_CACHE[cache_key] = parsed
                    while len(_DISPLAY_PAYLOAD_CACHE) > _MAX_PAYLOAD_CACHE:
                        _DISPLAY_PAYLOAD_CACHE.popitem(last=False)
            kind, payload_obj = parsed
            if kind == "withdrawn":
                active_by_recipient[payload_obj.recipient_ref] = False
                continue
            if (
                payload_obj.expires_at is not None
                and isinstance(logical_time, datetime)
                and logical_time >= payload_obj.expires_at
            ):
                active_by_recipient[payload_obj.recipient_ref] = False
                continue
            active_by_recipient[payload_obj.recipient_ref] = True
        live_displays = any(active_by_recipient.values())
    else:
        recorded_refs = lookup_all(committed_refs, "event_type", "DeclaredDisplayRecorded")
        withdrawn_refs = lookup_all(committed_refs, "event_type", "DeclaredDisplayWithdrawn")
        if recorded_refs and not withdrawn_refs:
            live_displays = True
        elif recorded_refs and withdrawn_refs:
            for ref in committed_refs:
                event_type = getattr(ref, "event_type", None)
                if event_type == "DeclaredDisplayRecorded":
                    live_displays = True
                elif event_type == "DeclaredDisplayWithdrawn":
                    live_displays = False
    return False, live_displays
_DECLINE_TIMEZONE_BUFFER = timedelta(days=2)
_RECENT_ATTEMPT_QUERY_LIMIT = 512
_DRAW_FALLBACK_SCAN_LIMIT = 64
def _parse_media_selection_attempt_payload(
    event: object,
) -> tuple[object, datetime] | None:
    ev_time = getattr(event, "logical_time", None)
    if not isinstance(ev_time, datetime):
        return None
    event_id = getattr(event, "event_id", None)
    payload_hash = getattr(event, "payload_hash", None)
    cache_key = (
        (event_id, payload_hash)
        if isinstance(event_id, str) and isinstance(payload_hash, str)
        else None
    )
    if cache_key is not None:
        with _PAYLOAD_CACHE_LOCK:
            cached = _ATTEMPT_PAYLOAD_CACHE.get(cache_key)
            if cached is not None:
                _ATTEMPT_PAYLOAD_CACHE.move_to_end(cache_key)
                return cached
    payload_json = getattr(event, "payload_json", None)
    if not isinstance(payload_json, str):
        return None
    from .media_selection_attempt import MediaSelectionAttemptRecordedPayload
    try:
        payload = MediaSelectionAttemptRecordedPayload.model_validate_json(payload_json)
    except ValueError:
        return None
    parsed = (payload, ev_time)
    if cache_key is not None:
        with _PAYLOAD_CACHE_LOCK:
            _ATTEMPT_PAYLOAD_CACHE[cache_key] = parsed
            while len(_ATTEMPT_PAYLOAD_CACHE) > _MAX_PAYLOAD_CACHE:
                _ATTEMPT_PAYLOAD_CACHE.popitem(last=False)
    return parsed
def active_declined_candidate_revisions(
    projection: object,
    *,
    logical_time: datetime | None = None,
    ledger: object | None = None,
    cooldown: timedelta = MEDIA_DECLINE_COOLDOWN,
) -> set[tuple[str, int]]:
    """Return declined ``(candidate_id, entity_revision)`` pairs still under cooldown.
    Replaces permanent blacklisting with a bounded cooldown from the recorded
    ``MediaSelectionAttemptRecorded`` timestamp, bypassed when she asks to
    consider sharing media (``her_media_request``) or opens a live recipient
    display intent (``DeclaredDisplayRecorded``) for private/personal photos.

    ``MediaSelectionAttemptRecorded`` is DELIBERATION-class and is therefore
    absent from ``projection.committed_world_event_refs`` on real ledgers.
    Timestamps are resolved directly from deliberation events via
    ``ledger.recent_events_by_type`` (with a timezone-safe lookback buffer),
    falling back to ``committed_world_event_refs`` (synthetic tests and
    ``RandomDrawRecorded`` causation refs) when ``recent_events_by_type`` is
    unavailable.
    """
    raw_declined: list[tuple[str, int]] = []
    for item in getattr(projection, "media_declined_candidate_revisions", ()) or ():
        cid = getattr(item, "candidate_id", None)
        rev = getattr(item, "entity_revision", None)
        if isinstance(cid, str) and cid and isinstance(rev, int):
            raw_declined.append((cid, rev))
    if not raw_declined:
        return set()
    at = logical_time if isinstance(logical_time, datetime) else getattr(projection, "logical_time", None)
    her_media_request, live_display = _has_active_media_request_or_display(
        projection, logical_time=at, ledger=ledger
    )
    if her_media_request:
        return set()
    candidate_privacy = {
        getattr(item, "candidate_id", None): getattr(item, "privacy_ceiling", None)
        for item in getattr(projection, "photo_candidates", ()) or ()
    }
    declined_at_map: dict[tuple[str, int], datetime] = {}
    latest_attempt_ref_at: datetime | None = None
    recent_query_complete = False
    recent_by_type = getattr(ledger, "recent_events_by_type", None)
    if callable(recent_by_type) and isinstance(at, datetime):
        query_since = at - max(cooldown, timedelta(0)) - _DECLINE_TIMEZONE_BUFFER
        recent_attempts = recent_by_type(
            event_types=frozenset({"MediaSelectionAttemptRecorded"}),
            since=query_since,
            limit=_RECENT_ATTEMPT_QUERY_LIMIT,
        )
        recent_query_complete = len(recent_attempts) < _RECENT_ATTEMPT_QUERY_LIMIT
        for ev in recent_attempts:
            parsed = _parse_media_selection_attempt_payload(ev)
            if parsed is None:
                continue
            payload, ev_time = parsed
            if ev_time > at or getattr(payload, "outcome", None) != "declined":
                continue
            for cand in getattr(payload, "candidates", ()) or ():
                key = (cand.candidate_id, cand.entity_revision)
                prev = declined_at_map.get(key)
                if prev is None or ev_time > prev:
                    declined_at_map[key] = ev_time
    lookup = getattr(ledger, "lookup_event_commit", None)
    committed_refs = getattr(projection, "committed_world_event_refs", ()) or ()
    if not recent_query_complete:
        attempt_refs = lookup_all(
            committed_refs, "event_type", "MediaSelectionAttemptRecorded"
        )
        for ref in attempt_refs:
            ref_time = getattr(ref, "logical_time", None)
            if isinstance(ref_time, datetime) and (at is None or ref_time <= at):
                if latest_attempt_ref_at is None or ref_time > latest_attempt_ref_at:
                    latest_attempt_ref_at = ref_time
            if not callable(lookup):
                continue
            event_id = getattr(ref, "event_id", None)
            payload_hash = getattr(ref, "payload_hash", None)
            if not isinstance(event_id, str) or not isinstance(payload_hash, str):
                continue
            located = lookup(event_id)
            if located is None or located[0].payload_hash != payload_hash:
                continue
            parsed = _parse_media_selection_attempt_payload(located[0])
            if parsed is None:
                continue
            payload, ev_time = parsed
            if (at is not None and ev_time > at) or getattr(payload, "outcome", None) != "declined":
                continue
            for cand in getattr(payload, "candidates", ()) or ():
                key = (cand.candidate_id, cand.entity_revision)
                prev = declined_at_map.get(key)
                if prev is None or ev_time > prev:
                    declined_at_map[key] = ev_time
        if not attempt_refs and isinstance(at, datetime):
            draw_refs = lookup_all(committed_refs, "event_type", "RandomDrawRecorded")
            if callable(lookup) and draw_refs:
                oldest_scanned_draw_at: datetime | None = None
                for ref in reversed(draw_refs[-_DRAW_FALLBACK_SCAN_LIMIT:]):
                    ref_time = getattr(ref, "logical_time", None)
                    if isinstance(ref_time, datetime):
                        if ref_time > at:
                            continue
                        if oldest_scanned_draw_at is None or ref_time < oldest_scanned_draw_at:
                            oldest_scanned_draw_at = ref_time
                    ref_event_id = getattr(ref, "event_id", None)
                    if not isinstance(ref_event_id, str):
                        continue
                    located_draw = lookup(ref_event_id)
                    if located_draw is None:
                        continue
                    try:
                        draw_payload = located_draw[0].payload()
                    except Exception:
                        continue
                    attempt_id = (
                        draw_payload.get("attempt_id")
                        if isinstance(draw_payload, dict)
                        else None
                    )
                    if not isinstance(attempt_id, str) or not attempt_id.startswith("media-selection:"):
                        continue
                    located_attempt = lookup("event:media-selection-attempt:" + attempt_id)
                    if located_attempt is None:
                        continue
                    parsed = _parse_media_selection_attempt_payload(located_attempt[0])
                    if parsed is None:
                        continue
                    payload, ev_time = parsed
                    if ev_time > at or getattr(payload, "outcome", None) != "declined":
                        continue
                    for cand in getattr(payload, "candidates", ()) or ():
                        key = (cand.candidate_id, cand.entity_revision)
                        prev = declined_at_map.get(key)
                        if prev is None or ev_time > prev:
                            declined_at_map[key] = ev_time
                if (
                    isinstance(oldest_scanned_draw_at, datetime)
                    and (at - oldest_scanned_draw_at) >= cooldown
                ):
                    latest_attempt_ref_at = oldest_scanned_draw_at
            elif not callable(lookup) and draw_refs:
                for ref in draw_refs:
                    ref_time = getattr(ref, "logical_time", None)
                    if isinstance(ref_time, datetime) and ref_time <= at:
                        if latest_attempt_ref_at is None or ref_time > latest_attempt_ref_at:
                            latest_attempt_ref_at = ref_time
    active: set[tuple[str, int]] = set()
    for cid, rev in raw_declined:
        if live_display and candidate_privacy.get(cid) in {"personal", "private"}:
            continue
        declined_at = declined_at_map.get((cid, rev))
        if declined_at is None:
            if recent_query_complete and isinstance(at, datetime):
                continue
            declined_at = latest_attempt_ref_at
        if isinstance(declined_at, datetime) and isinstance(at, datetime) and (at - declined_at) >= cooldown:
            continue
        active.add((cid, rev))
    return active
def photo_delivery_aftermath_facts(
    projection: object,
    *,
    logical_time: datetime | None = None,
    ledger: object | None = None,
    character_actor_ref: str = "agent:companion",
    recent_dialogue: Sequence[object] = (),
    limit: int = 2,
) -> tuple[dict[str, object], ...]:
    """Compile source-bound photo reaction / silence aftermath facts (B46/S9)."""
    aftermaths = compile_photo_delivery_reaction_aftermath(
        projection,
        logical_time=logical_time,
        ledger=ledger,
        character_actor_ref=character_actor_ref,
        recent_dialogue=recent_dialogue,
        limit=limit,
    )
    facts: list[dict[str, object]] = []
    for item in aftermaths:
        fact: dict[str, object] = {
            "kind": "photo_reaction_aftermath",
            "source_ref": item.delivery_event_ref,
            "privacy": "personal",
            "delivery_id": item.delivery_id,
            "shared_at": item.shared_at.isoformat(),
            "photo_family": item.photo_family,
            "photo_kind": item.photo_kind,
            "photo_about": item.photo_about,
            "reaction_status": item.reaction_status,
            "line": format_photo_reaction_aftermath_line(item),
        }
        if item.reaction_event_refs:
            fact["reaction_event_refs"] = list(item.reaction_event_refs)
        if item.reaction_excerpts:
            fact["reaction_excerpts"] = list(item.reaction_excerpts)
        if item.reaction_latency_seconds is not None:
            fact["reaction_latency_seconds"] = item.reaction_latency_seconds
        if item.silence_seconds is not None:
            fact["silence_seconds"] = item.silence_seconds
        facts.append(fact)
    return tuple(facts)


__all__ = [
    "CONVERSATION_SELECTION_TTL",
    "MEDIA_DECLINE_COOLDOWN",
    "PhotoDeliveryReactionAftermath",
    "REASK_STATUSES",
    "active_declined_candidate_revisions",
    "candidate_has_delivery",
    "conversation_send_allowed",
    "conversation_window_expires_at",
    "is_reask_eligible",
    "latest_selection_decided_at",
    "media_cross_lane_timing_clause",
    "photo_delivery_aftermath_facts",
    "selection_decision_at",
]
