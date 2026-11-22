from __future__ import annotations
from datetime import datetime
from typing import Literal, Mapping
from .media_conversation_window import (
    active_declined_candidate_revisions,
    candidate_has_delivery,
    is_reask_eligible,
)
from .plugins.media_embodiment.evidence_grounding import (
    extract_grounded_visual_evidence,
)
from .plugins.media_embodiment.performance_language import (
    candidate_capture_modes_and_visibility,
    shot_perspective_for_candidate,
    shot_perspective_label_zh,
)
from .projection_lookup import lookup_last
from .schema_core import FrozenModel, PrivacyClass
ShareableHoldReason = Literal[
    "expired",
    "already_shared",
    "skipped",
    "unrenderable",
    "failed",
    "already_chosen",
    "not_available",
]
_PRIVACY = frozenset({"public", "shareable", "personal", "private"})
_STATUS_HOLD: dict[str, ShareableHoldReason] = {
    "skipped": "skipped",
    "unrenderable": "unrenderable",
    "failed": "failed",
    "expired": "expired",
    "shared": "already_shared",
}
class PhotographableMomentFact(FrozenModel):
    source_ref: str
    photo_in_hand: bool
    privacy_class: PrivacyClass
    settled_at: datetime | None = None
    expires_at: datetime | None = None
    location_ref: str | None = None
    what_happened: str | None = None
    hold_reason: ShareableHoldReason | None = None
    family: str | None = None
    candidate_id: str | None = None
    taxonomy: str | None = None
    capture_modes: tuple[str, ...] = ()
    shot_perspective: str | None = None
    visible_cues: tuple[str, ...] = ()
class PhotographableInventory(FrozenModel):
    available_count: int
    already_sent_count: int
    moments: tuple[PhotographableMomentFact, ...]
    source_refs: tuple[str, ...]
def _delivered_candidate_ids(projection: object) -> frozenset[str]:
    delivered_plan_ids = {
        getattr(item, "plan_id", None)
        for item in getattr(projection, "media_deliveries", ()) or ()
    }
    if not delivered_plan_ids:
        return frozenset()
    delivered_opp_ids = {
        getattr(item, "opportunity_id", None)
        for item in getattr(projection, "media_plans", ()) or ()
        if getattr(item, "plan_id", None) in delivered_plan_ids
    }
    if not delivered_opp_ids:
        return frozenset()
    return frozenset(
        cid
        for item in getattr(projection, "media_opportunities", ()) or ()
        if getattr(item, "opportunity_id", None) in delivered_opp_ids
        and isinstance((cid := getattr(item, "candidate_id", None)), str)
        and cid
    )
def _occurrences_by_settlement(projection: object) -> dict[str, object]:
    index: dict[str, object] = {}
    for occurrence in getattr(projection, "world_occurrences", ()) or ():
        settlement = getattr(occurrence, "settlement_event_ref", None)
        if isinstance(settlement, str) and settlement and settlement not in index:
            index[settlement] = occurrence
    return index
def _declared_evidence_by_ref(projection: object) -> dict[str, object]:
    index: dict[str, object] = {}
    for declared in getattr(projection, "declared_image_evidence", ()) or ():
        event_ref = getattr(declared, "declaration_event_ref", None)
        if isinstance(event_ref, str) and event_ref and event_ref not in index:
            index[event_ref] = declared
    return index
def available_photo_source_refs(
    projection: object, *, logical_time: datetime | None
) -> frozenset[str]:
    refs: set[str] = set()
    delivered_ids = _delivered_candidate_ids(projection)
    declined: set[tuple[str, int]] | None = None
    for item in getattr(projection, "photo_candidates", ()) or ():
        if declined is None:
            candidate_id = getattr(item, "candidate_id", None)
            expires_at = getattr(item, "expires_at", None)
            already_shared = isinstance(candidate_id, str) and candidate_id in delivered_ids
            expired = (
                isinstance(logical_time, datetime)
                and isinstance(expires_at, datetime)
                and expires_at <= logical_time
            )
            if not already_shared and not expired:
                declined = active_declined_candidate_revisions(
                    projection, logical_time=logical_time
                )
        if (
            _candidate_hold_reason(
                projection,
                item,
                logical_time,
                delivered_ids=delivered_ids,
                declined=declined,
            )
            is not None
        ):
            continue
        for ref in getattr(item, "source_event_refs", ()) or ():
            if isinstance(ref, str) and ref:
                refs.add(ref)
        for source in getattr(item, "source_events", ()) or ():
            event_ref = getattr(source, "event_ref", None)
            if isinstance(event_ref, str) and event_ref:
                refs.add(event_ref)
    return frozenset(refs)
def settlement_has_available_photo(
    projection: object, *, settlement_ref: str, logical_time: datetime | None
) -> bool:
    if not isinstance(settlement_ref, str) or not settlement_ref:
        return False
    return settlement_ref in available_photo_source_refs(
        projection, logical_time=logical_time
    )
def _candidate_source_ref(candidate: object) -> str | None:
    opened = getattr(candidate, "opened_event_ref", None)
    if isinstance(opened, str) and opened:
        return opened
    for ref in getattr(candidate, "source_event_refs", ()) or ():
        if isinstance(ref, str) and ref:
            return ref
    return None
def _bound_location_ref(
    projection: object,
    candidate: object,
    *,
    occurrences_by_settlement: Mapping[str, object] | None = None,
) -> str | None:
    bound = {
        ref
        for ref in getattr(candidate, "source_event_refs", ()) or ()
        if isinstance(ref, str) and ref
    }
    bound.update(
        getattr(source, "event_ref", None)
        for source in getattr(candidate, "source_events", ()) or ()
        if isinstance(getattr(source, "event_ref", None), str)
    )
    if occurrences_by_settlement is not None:
        for ref in bound:
            occurrence = occurrences_by_settlement.get(ref)
            if occurrence is None:
                continue
            location = getattr(occurrence, "location_ref", None)
            if isinstance(location, str) and location:
                return location
        return None
    for occurrence in getattr(projection, "world_occurrences", ()) or ():
        settlement = getattr(occurrence, "settlement_event_ref", None)
        if not isinstance(settlement, str) or settlement not in bound:
            continue
        location = getattr(occurrence, "location_ref", None)
        if isinstance(location, str) and location:
            return location
    return None
def _bound_grounded_evidence(
    projection: object,
    candidate: object,
    *,
    ledger: object | None = None,
    declared_by_ref: Mapping[str, object] | None = None,
):  # type: ignore[no-untyped-def]
    bound = {
        ref
        for ref in getattr(candidate, "source_event_refs", ()) or ()
        if isinstance(ref, str) and ref
    }
    bound.update(
        getattr(source, "event_ref", None)
        for source in getattr(candidate, "source_events", ()) or ()
        if isinstance(getattr(source, "event_ref", None), str)
    )
    declared_candidates = (
        tuple(
            declared
            for ref in bound
            if (declared := declared_by_ref.get(ref)) is not None
        )
        if declared_by_ref is not None
        else (
            declared
            for declared in getattr(projection, "declared_image_evidence", ()) or ()
            if isinstance(getattr(declared, "declaration_event_ref", None), str)
            and getattr(declared, "declaration_event_ref", None) in bound
        )
    )
    for declared in declared_candidates:
        evidence = getattr(declared, "image_evidence", None)
        if evidence is None:
            continue
        raw = (
            evidence.planner_payload()
            if hasattr(evidence, "planner_payload")
            else evidence.model_dump(mode="json", exclude_none=True)
            if hasattr(evidence, "model_dump")
            else evidence if isinstance(evidence, dict) else None
        )
        if isinstance(raw, dict):
            return extract_grounded_visual_evidence(
                raw, fallback_visibility=str(raw.get("visibility") or "shareable")
            )
    lookup = getattr(ledger, "lookup_event_commit", None) if ledger is not None else None
    if callable(lookup):
        for ref in sorted(bound):
            located = lookup(ref)
            if located is None:
                continue
            event, _commit = located
            if getattr(event, "event_type", None) not in {
                "ImageEvidenceDeclared",
                "RecipientScopedImageEvidenceDeclared",
            }:
                continue
            try:
                payload = event.payload()
            except Exception:
                continue
            evidence = payload.get("image_evidence") if isinstance(payload, dict) else None
            if isinstance(evidence, dict):
                return extract_grounded_visual_evidence(
                    evidence, fallback_visibility=str(evidence.get("visibility") or "shareable")
                )
    return None
def _bound_what_happened(
    projection: object,
    candidate: object,
    *,
    ledger: object | None = None,
    occurrences_by_settlement: Mapping[str, object] | None = None,
    declared_by_ref: Mapping[str, object] | None = None,
) -> str | None:
    from .media_selection_occasion import clip_fact_text
    bound = {
        ref
        for ref in getattr(candidate, "source_event_refs", ()) or ()
        if isinstance(ref, str) and ref
    }
    bound.update(
        getattr(source, "event_ref", None)
        for source in getattr(candidate, "source_events", ()) or ()
        if isinstance(getattr(source, "event_ref", None), str)
    )
    declared_candidates = (
        tuple(
            declared
            for ref in bound
            if (declared := declared_by_ref.get(ref)) is not None
        )
        if declared_by_ref is not None
        else (
            declared
            for declared in getattr(projection, "declared_image_evidence", ()) or ()
            if isinstance(getattr(declared, "declaration_event_ref", None), str)
            and getattr(declared, "declaration_event_ref", None) in bound
        )
    )
    for declared in declared_candidates:
        evidence = getattr(declared, "image_evidence", None)
        activity = getattr(evidence, "activity", None)
        act_desc = (
            activity.get("description")
            if isinstance(activity, dict)
            else getattr(activity, "description", None)
        )
        description = clip_fact_text(act_desc, limit=200)
        if description:
            return description
        summary = clip_fact_text(getattr(evidence, "summary", None), limit=200)
        if summary:
            return summary
    lookup = getattr(ledger, "lookup_event_commit", None) if ledger is not None else None
    if callable(lookup):
        for ref in sorted(bound):
            located = lookup(ref)
            if located is None:
                continue
            event, _commit = located
            if getattr(event, "event_type", None) not in {
                "ImageEvidenceDeclared",
                "RecipientScopedImageEvidenceDeclared",
            }:
                continue
            try:
                payload = event.payload()
            except Exception:
                continue
            evidence = payload.get("image_evidence") if isinstance(payload, dict) else None
            if not isinstance(evidence, dict):
                continue
            activity = evidence.get("activity")
            act_desc = activity.get("description") if isinstance(activity, dict) else None
            description = clip_fact_text(act_desc, limit=200)
            if description:
                return description
            summary = clip_fact_text(evidence.get("summary"), limit=200)
            if summary:
                return summary
    if occurrences_by_settlement is not None:
        for ref in bound:
            occurrence = occurrences_by_settlement.get(ref)
            if occurrence is None:
                continue
            summary = clip_fact_text(getattr(occurrence, "settled_summary", None), limit=200)
            if summary:
                return summary
        return None
    for occurrence in getattr(projection, "world_occurrences", ()) or ():
        settlement = getattr(occurrence, "settlement_event_ref", None)
        if not isinstance(settlement, str) or settlement not in bound:
            continue
        summary = clip_fact_text(getattr(occurrence, "settled_summary", None), limit=200)
        if summary:
            return summary
    return None
def _candidate_hold_reason(
    projection: object,
    candidate: object,
    logical_time: datetime | None,
    *,
    ledger: object | None = None,
    delivered_ids: frozenset[str] | None = None,
    declined: set[tuple[str, int]] | None = None,
) -> ShareableHoldReason | None:
    candidate_id = getattr(candidate, "candidate_id", None)
    if isinstance(candidate_id, str) and candidate_id and (
        candidate_id in delivered_ids
        if delivered_ids is not None
        else candidate_has_delivery(projection, candidate_id=candidate_id)
    ):
        return "already_shared"
    expires_at = getattr(candidate, "expires_at", None)
    if (
        isinstance(logical_time, datetime)
        and isinstance(expires_at, datetime)
        and expires_at <= logical_time
    ):
        return "expired"
    active_declined = (
        declined
        if declined is not None
        else active_declined_candidate_revisions(
            projection,
            logical_time=logical_time,
            ledger=ledger,
        )
    )
    if (
        isinstance(candidate_id, str)
        and candidate_id
        and (candidate_id, getattr(candidate, "entity_revision", None)) in active_declined
    ):
        return "skipped"
    status = getattr(candidate, "status", None)
    if status == "available":
        return None
    if isinstance(logical_time, datetime) and is_reask_eligible(
        projection, candidate=candidate, logical_time=logical_time
    ):
        return None
    mapped = _STATUS_HOLD.get(status) if isinstance(status, str) else None
    if mapped is not None:
        return mapped
    if status in {"selected", "planned", "generated"}:
        return "already_chosen"
    return "not_available"
MAX_HELD_PHOTO_MOMENTS = 2
def shareable_photo_facts(
    projection: object,
    *,
    logical_time: datetime | None,
    ledger: object | None = None,
) -> tuple[PhotographableMomentFact, ...]:
    delivered_ids = _delivered_candidate_ids(projection)
    declared_by_ref = _declared_evidence_by_ref(projection)
    occurrences_by_settlement = _occurrences_by_settlement(projection)
    declined: set[tuple[str, int]] | None = None
    # Pass 1: classify hold reasons first so evicted held candidates skip
    # expensive ledger lookups and occurrence scans (295 -> ~10 candidates).
    staged: list[tuple[object, str, PrivacyClass, ShareableHoldReason | None, object | None]] = []
    for item in getattr(projection, "photo_candidates", ()) or ():
        source_ref = _candidate_source_ref(item)
        privacy = getattr(item, "privacy_ceiling", None)
        if not isinstance(source_ref, str) or privacy not in _PRIVACY:
            continue
        if declined is None:
            candidate_id = getattr(item, "candidate_id", None)
            expires_at = getattr(item, "expires_at", None)
            already_shared = isinstance(candidate_id, str) and candidate_id in delivered_ids
            expired = (
                isinstance(logical_time, datetime)
                and isinstance(expires_at, datetime)
                and expires_at <= logical_time
            )
            if not already_shared and not expired:
                declined = active_declined_candidate_revisions(
                    projection, logical_time=logical_time, ledger=ledger
                )
        hold = _candidate_hold_reason(
            projection,
            item,
            logical_time,
            ledger=ledger,
            delivered_ids=delivered_ids,
            declined=declined,
        )
        grounded = None
        if hold is None:
            grounded = _bound_grounded_evidence(
                projection, item, ledger=ledger, declared_by_ref=declared_by_ref
            )
            if grounded is not None and not grounded.photographable:
                hold = "not_available"
        staged.append((item, source_ref, privacy, hold, grounded))
    held_indices = [idx for idx, entry in enumerate(staged) if entry[3] is not None]
    if len(held_indices) > MAX_HELD_PHOTO_MOMENTS:
        evict = set(held_indices[:-MAX_HELD_PHOTO_MOMENTS])
        staged = [entry for idx, entry in enumerate(staged) if idx not in evict]
    facts: list[PhotographableMomentFact] = []
    for item, source_ref, privacy, hold, grounded in staged:
        if hold is not None and grounded is None:
            grounded = _bound_grounded_evidence(
                projection, item, ledger=ledger, declared_by_ref=declared_by_ref
            )
        taxonomy = getattr(item, "ecology_category", None)
        family = getattr(item, "family", None)
        candidate_id = getattr(item, "candidate_id", None)
        expires_at = getattr(item, "expires_at", None)
        modes, _vis = candidate_capture_modes_and_visibility(item)
        perspective = shot_perspective_for_candidate(item)
        facts.append(
            PhotographableMomentFact(
                source_ref=source_ref,
                photo_in_hand=hold is None,
                privacy_class=privacy,
                expires_at=expires_at if isinstance(expires_at, datetime) else None,
                location_ref=_bound_location_ref(
                    projection, item, occurrences_by_settlement=occurrences_by_settlement
                ),
                what_happened=_bound_what_happened(
                    projection,
                    item,
                    ledger=ledger,
                    occurrences_by_settlement=occurrences_by_settlement,
                    declared_by_ref=declared_by_ref,
                ),
                hold_reason=hold,
                family=family if isinstance(family, str) else None,
                candidate_id=candidate_id if isinstance(candidate_id, str) else None,
                taxonomy=taxonomy if isinstance(taxonomy, str) else None,
                capture_modes=modes,
                shot_perspective=perspective,
                visible_cues=(grounded.visual_cues if grounded is not None else ()),
            )
        )
    return tuple(facts)
def _event_source_binding(projection: object, event_id: str) -> dict[str, object] | None:
    committed_refs = getattr(projection, "committed_world_event_refs", ()) or ()
    item = (
        lookup_last(committed_refs, "event_id", event_id)
        if isinstance(committed_refs, tuple)
        else next(
            (ref for ref in committed_refs if getattr(ref, "event_id", None) == event_id),
            None,
        )
    )
    if item is None:
        return None
    payload_hash = getattr(item, "payload_hash", None)
    revision = getattr(item, "world_revision", None)
    event_type = getattr(item, "event_type", None)
    if not isinstance(payload_hash, str) or not isinstance(revision, int):
        return None
    digest = payload_hash.removeprefix("sha256:")
    if len(digest) != 64:
        return None
    return {
        "ref": event_id,
        "source_kind": "committed_event",
        "authority_type": event_type if isinstance(event_type, str) else "PhotoCandidateOpened",
        "source_world_revision": revision,
        "immutable_hash": digest,
    }
def shareable_photo_slice_items(
    projection: object,
    *,
    logical_time: datetime | None,
    ledger: object | None = None,
) -> list[dict[str, object]]:
    items: list[dict[str, object]] = []
    for fact in shareable_photo_facts(projection, logical_time=logical_time, ledger=ledger):
        value: dict[str, object] = {
            "photo_in_hand": fact.photo_in_hand,
            "privacy_class": fact.privacy_class,
        }
        if fact.candidate_id:
            value["candidate_id"] = fact.candidate_id
        if fact.family:
            value["family"] = fact.family
        if fact.taxonomy:
            value["taxonomy"] = fact.taxonomy
        if fact.hold_reason:
            value["hold_reason"] = fact.hold_reason
        if fact.location_ref:
            value["location_ref"] = fact.location_ref
        if fact.what_happened:
            value["what_happened"] = fact.what_happened
        if fact.capture_modes:
            value["capture_modes"] = list(fact.capture_modes)
        if fact.shot_perspective:
            value["shot_perspective"] = fact.shot_perspective
            value["shot_perspective_zh"] = shot_perspective_label_zh(fact.shot_perspective)
        if fact.visible_cues:
            value["visible_cues"] = list(fact.visible_cues)
        if fact.expires_at is not None:
            value["expires_at"] = fact.expires_at.isoformat()
        row: dict[str, object] = {
            "item_ref": fact.candidate_id or fact.source_ref,
            "source_ref": fact.source_ref,
            "privacy_class": fact.privacy_class,
            "value": value,
        }
        binding = _event_source_binding(projection, fact.source_ref)
        if binding is not None:
            row["source_bindings"] = [binding]
            row["attention_source_refs"] = [binding["ref"]]
        items.append(row)
    return items
def install_shareable_photos_context(
    context: Mapping[str, object],
    projection: object,
    *,
    ledger: object | None = None,
) -> dict[str, object]:
    result = dict(context)
    slices = dict(context.get("slices") or {})
    logical_time = getattr(projection, "logical_time", None)
    items = shareable_photo_slice_items(
        projection, logical_time=logical_time, ledger=ledger
    )
    slices["shareable_photos"] = {
        "availability": "available",
        "source_refs": [item["source_ref"] for item in items],
        "items": items,
    }
    result["slices"] = slices
    return result
def compile_photographable_inventory(
    *,
    moments: tuple[PhotographableMomentFact, ...],
    already_sent_count: int,
    extra_source_refs: tuple[str, ...] = (),
) -> PhotographableInventory:
    if already_sent_count < 0:
        raise ValueError("already_sent_count cannot be negative")
    available = sum(1 for item in moments if item.photo_in_hand)
    source_refs = tuple(
        dict.fromkeys(
            (
                *(item.source_ref for item in moments),
                *(ref for ref in extra_source_refs if isinstance(ref, str) and ref),
            )
        )
    )
    return PhotographableInventory(
        available_count=available,
        already_sent_count=already_sent_count,
        moments=moments,
        source_refs=source_refs,
    )
def inventory_material(inventory: PhotographableInventory) -> dict[str, object]:
    items = [
        {
            "source_ref": item.source_ref,
            "photo_in_hand": item.photo_in_hand,
            "privacy_class": item.privacy_class,
            **(
                {"settled_at": item.settled_at.isoformat()}
                if item.settled_at is not None
                else {}
            ),
            **(
                {"expires_at": item.expires_at.isoformat()}
                if item.expires_at is not None
                else {}
            ),
            **({"location_ref": item.location_ref} if item.location_ref else {}),
            **({"what_happened": item.what_happened} if item.what_happened else {}),
            **({"hold_reason": item.hold_reason} if item.hold_reason else {}),
            **({"family": item.family} if item.family else {}),
            **({"candidate_id": item.candidate_id} if item.candidate_id else {}),
            **({"taxonomy": item.taxonomy} if item.taxonomy else {}),
            **({"capture_modes": list(item.capture_modes)} if item.capture_modes else {}),
            **(
                {
                    "shot_perspective": item.shot_perspective,
                    "shot_perspective_zh": shot_perspective_label_zh(item.shot_perspective),
                }
                if item.shot_perspective
                else {}
            ),
            **({"visible_cues": list(item.visible_cues)} if item.visible_cues else {}),
        }
        for item in inventory.moments
    ]
    payload: dict[str, object] = {
        "availability": "available",
        "available_count": inventory.available_count,
        "already_sent_count": inventory.already_sent_count,
        "items": items,
    }
    if inventory.source_refs:
        payload["source_refs"] = list(inventory.source_refs)
    return payload
def empty_inventory_material(*, source_refs: tuple[str, ...]) -> dict[str, object]:
    refs = tuple(dict.fromkeys(ref for ref in source_refs if isinstance(ref, str) and ref))
    if not refs:
        return {"availability": "unavailable"}
    return inventory_material(
        compile_photographable_inventory(
            moments=(),
            already_sent_count=0,
            extra_source_refs=refs,
        )
    )
__all__ = [
    "PhotographableInventory",
    "PhotographableMomentFact",
    "available_photo_source_refs",
    "compile_photographable_inventory",
    "empty_inventory_material",
    "install_shareable_photos_context",
    "inventory_material",
    "settlement_has_available_photo",
    "shareable_photo_facts",
    "shareable_photo_slice_items",
]
