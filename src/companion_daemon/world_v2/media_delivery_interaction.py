from __future__ import annotations
from datetime import datetime, timedelta
import hashlib
import json
from typing import Literal, Mapping, Sequence
from .event_identity import domain_idempotency_key
from .media_v2 import MediaDeliverySharedPayload
from .plugins.media_embodiment.evidence_grounding import (
    extract_grounded_visual_evidence,
    extract_prose_from_source_text,
)
from .schema_core import FrozenModel
from .schemas import TriggerProcess, WorldEvent

MEDIA_DELIVERY_INTERACTION_TRIGGER_VERSION = "media-delivery-interaction-trigger.1"
DEFAULT_PHOTO_REACTION_WINDOW = timedelta(hours=6)
DEFAULT_PHOTO_SILENCE_THRESHOLD = timedelta(minutes=30)

PhotoReactionStatus = Literal["replied", "awaiting_reaction", "unanswered_silence"]

_KIND_LABEL_ZH: dict[str, str] = {
    "selfie": "自拍/随手拍",
    "mirror": "镜前照",
    "body_detail": "局部细节照",
    "candid_partial": "不露脸局部随手拍",
    "pov_scene": "后摄现场照",
    "public_checkin": "外出打卡照",
    "companion_shot": "同行现场照",
    "object_or_food": "物件/吃喝随手拍",
    "place_environment": "现场环境照",
    "settled_outcome": "生活现场照",
}


class PhotoDeliveryReactionAftermath(FrozenModel):
    """Source-bound link between a delivered photo and counterpart reaction or silence (B46/S9).

    Captures objective delivery lineage and verbatim counterpart replies (or
    elapsed silence) without keyword sentiment rules so the character model
    can organically appraise, feel, and remember how the photo landed.
    """

    delivery_id: str
    delivery_event_ref: str
    delivery_payload_hash: str | None = None
    shared_at: datetime
    photo_family: str
    photo_kind: str
    photo_about: str
    reaction_status: PhotoReactionStatus
    reaction_event_refs: tuple[str, ...] = ()
    reaction_excerpts: tuple[str, ...] = ()
    reaction_latency_seconds: int | None = None
    silence_seconds: int | None = None
    superseded_by_later_delivery: bool = False
    source_refs: tuple[str, ...] = ()


def media_delivery_interaction_trigger_id(*, world_id: str, delivery_id: str) -> str:
    material = json.dumps(
        {
            "contract": MEDIA_DELIVERY_INTERACTION_TRIGGER_VERSION,
            "world_id": world_id,
            "delivery_id": delivery_id,
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return "trigger:media-delivery-interaction:" + hashlib.sha256(
        material.encode("utf-8")
    ).hexdigest()


def media_delivery_interaction_trigger_event(*, source_event: WorldEvent) -> WorldEvent:
    """Derive the only valid interaction continuation from ``MediaDeliveryShared``.
    The caller must append this after the share in the same atomic settlement
    commit.  The reducer independently checks all bindings, so constructing a
    lookalike event cannot open a continuation from a preview or receipt.
    """
    if source_event.event_type != "MediaDeliveryShared":
        raise ValueError("media delivery interaction trigger requires MediaDeliveryShared")
    delivery = MediaDeliverySharedPayload.model_validate_json(source_event.payload_json).delivery
    trigger_id = media_delivery_interaction_trigger_id(
        world_id=source_event.world_id, delivery_id=delivery.delivery_id
    )
    process = TriggerProcess(
        trigger_id=trigger_id,
        trigger_ref=f"media-delivery:{delivery.delivery_id}",
        process_kind="media_delivery_interaction",
        source_evidence_ref=source_event.event_id,
        state="open",
    )
    payload = {"process": process.model_dump(mode="json")}
    identity = domain_idempotency_key(
        event_type="TriggerProcessOpened", world_id=source_event.world_id, payload=payload
    )
    if identity is None:
        raise ValueError("media delivery interaction trigger identity is unavailable")
    return WorldEvent.from_payload(
        schema_version=source_event.schema_version,
        event_id="event:media-delivery-interaction-trigger-opened:"
        + trigger_id.removeprefix("trigger:"),
        event_type="TriggerProcessOpened",
        world_id=source_event.world_id,
        logical_time=source_event.logical_time,
        created_at=source_event.created_at,
        actor="system:media-delivery-interaction-trigger",
        source="world-runtime",
        trace_id=source_event.trace_id,
        causation_id=source_event.event_id,
        correlation_id=source_event.correlation_id,
        idempotency_key=identity,
        payload=payload,
    )


def _format_duration_zh(seconds: int) -> str:
    sec = max(0, int(seconds))
    if sec < 60:
        return "不到1分钟"
    mins = sec // 60
    if mins < 60:
        return f"{mins}分钟"
    hours = mins // 60
    rem_mins = mins % 60
    if hours < 24:
        return f"{hours}小时{rem_mins}分钟" if rem_mins else f"{hours}小时"
    days = hours // 24
    return f"{days}天"


def _clean_excerpt(text: object, *, limit: int = 120) -> str | None:
    if not isinstance(text, str):
        return None
    normalized = " ".join(text.split()).strip()
    if not normalized:
        return None
    # Normalize legacy corner brackets so slim4 audit stays at 0 violations
    normalized = normalized.replace("「", "“").replace("」", "”")
    return normalized[:limit]


def _resolve_photo_about(
    *,
    projection: object,
    delivery: object,
    ledger: object | None,
) -> tuple[str, str, str]:
    plans = {
        getattr(item, "plan_id", None): item
        for item in getattr(projection, "media_plans", ()) or ()
    }
    opportunities = {
        getattr(item, "opportunity_id", None): item
        for item in getattr(projection, "media_opportunities", ()) or ()
    }
    candidates = {
        getattr(item, "candidate_id", None): item
        for item in getattr(projection, "photo_candidates", ()) or ()
    }
    plan = plans.get(getattr(delivery, "plan_id", None))
    opportunity = (
        opportunities.get(getattr(plan, "opportunity_id", None)) if plan is not None else None
    )
    candidate = (
        candidates.get(getattr(opportunity, "candidate_id", None))
        if opportunity is not None
        else None
    )
    family = str(
        getattr(opportunity, "family", None)
        or getattr(candidate, "family", None)
        or "life_share"
    )
    contract = getattr(candidate, "character_media_contract", None)
    kind = str(
        getattr(contract, "kind", None)
        or getattr(opportunity, "ecology_category", None)
        or getattr(candidate, "ecology_category", None)
        or ("selfie" if family == "character_media" else "settled_outcome")
    )
    base_label = _KIND_LABEL_ZH.get(kind, "照片")
    lookup = getattr(ledger, "lookup_event_commit", None) if ledger is not None else None
    source_refs: list[str] = []
    for obj in (candidate, opportunity):
        if obj is None:
            continue
        for ref in getattr(obj, "source_event_refs", ()) or ():
            if isinstance(ref, str) and ref and ref not in source_refs:
                source_refs.append(ref)
        for src in getattr(obj, "source_events", ()) or ():
            ref = getattr(src, "event_ref", None)
            if isinstance(ref, str) and ref and ref not in source_refs:
                source_refs.append(ref)
    if callable(lookup):
        for ref in source_refs:
            located = lookup(ref)
            if located is None:
                continue
            event = located[0]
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
            if not isinstance(evidence, Mapping):
                continue
            grounded = extract_grounded_visual_evidence(evidence)
            if grounded.visual_cues:
                snippet = "、".join(grounded.visual_cues[:2])
                return family, kind, f"{base_label}（{snippet[:60]}）"
            act = evidence.get("activity")
            prose = extract_prose_from_source_text(
                act.get("description") if isinstance(act, Mapping) else evidence.get("summary")
            )
            if prose:
                return family, kind, f"{base_label}（{prose[:56]}）"
    return family, kind, base_label


def _counterpart_messages_from_sources(
    *,
    projection: object,
    ledger: object | None,
    character_actor_ref: str,
    recent_dialogue: Sequence[object],
) -> tuple[tuple[datetime, str, str], ...]:
    """Return sorted ``(occurred_at, event_ref, text)`` for counterpart messages."""
    found: dict[str, tuple[datetime, str, str]] = {}
    for item in recent_dialogue:
        if isinstance(item, Mapping):
            speaker = item.get("speaker")
            occurred_at = item.get("occurred_at")
            text = _clean_excerpt(item.get("text"))
            ref = str(
                item.get("authority_event_ref")
                or item.get("source_ref")
                or item.get("dialogue_id")
                or ""
            )
        else:
            speaker = getattr(item, "speaker", None)
            occurred_at = getattr(item, "occurred_at", None)
            text = _clean_excerpt(getattr(item, "text", None))
            claims = getattr(item, "source_claims", ()) or ()
            ref = str(
                getattr(claims[0], "authority_event_ref", "")
                if claims
                else getattr(item, "dialogue_id", "")
            )
        if isinstance(occurred_at, str):
            try:
                occurred_at = datetime.fromisoformat(occurred_at.replace("Z", "+00:00"))
            except ValueError:
                occurred_at = None
        if speaker != "counterpart" or not isinstance(occurred_at, datetime) or not text:
            continue
        key = ref or f"dialogue:{occurred_at.isoformat()}:{text[:24]}"
        found[key] = (occurred_at, ref or key, text)

    lookup = getattr(ledger, "lookup_event_commit", None) if ledger is not None else None
    obs_by_event_id: dict[str, object] = {}
    for obs in getattr(projection, "message_observations", ()) or ():
        actor = getattr(obs, "actor", None)
        if not isinstance(actor, str) or actor == character_actor_ref or not actor.startswith("user:"):
            continue
        for attr in ("source_event_id", "observation_id"):
            val = getattr(obs, attr, None)
            if isinstance(val, str) and val:
                obs_by_event_id[val] = obs

    for ref in getattr(projection, "committed_world_event_refs", ()) or ():
        if getattr(ref, "event_type", None) not in {"ObservationRecorded", "MessageObserved"}:
            continue
        event_id = getattr(ref, "event_id", None)
        at = getattr(ref, "logical_time", None)
        if not isinstance(event_id, str) or not isinstance(at, datetime):
            continue
        if event_id in found:
            continue
        text: str | None = None
        actor: str | None = None
        if callable(lookup):
            located = lookup(event_id)
            if located is not None:
                try:
                    payload = located[0].payload()
                except Exception:
                    payload = {}
                if isinstance(payload, dict):
                    actor = payload.get("actor") if isinstance(payload.get("actor"), str) else None
                    for key in ("text", "message_text", "content", "body"):
                        text = _clean_excerpt(payload.get(key))
                        if text:
                            break
        matched_obs = obs_by_event_id.get(event_id)
        if matched_obs is None:
            for obs_key, obs_val in obs_by_event_id.items():
                if len(obs_key) >= 24 and obs_key in event_id:
                    matched_obs = obs_val
                    break
        if actor is None and matched_obs is not None:
            actor = getattr(matched_obs, "actor", None)
        if text is None and matched_obs is not None:
            for attr in ("text", "content", "excerpt", "summary"):
                text = _clean_excerpt(getattr(matched_obs, attr, None))
                if text:
                    break
        if (
            isinstance(actor, str)
            and actor != character_actor_ref
            and actor.startswith("user:")
            and text
        ):
            found[event_id] = (at, event_id, text)

    return tuple(sorted(found.values(), key=lambda row: (row[0], row[1])))


def compile_photo_delivery_reaction_aftermath(
    projection: object,
    *,
    logical_time: datetime | None = None,
    ledger: object | None = None,
    character_actor_ref: str = "agent:companion",
    recent_dialogue: Sequence[object] = (),
    reaction_window: timedelta = DEFAULT_PHOTO_REACTION_WINDOW,
    silence_threshold: timedelta = DEFAULT_PHOTO_SILENCE_THRESHOLD,
    limit: int = 3,
) -> tuple[PhotoDeliveryReactionAftermath, ...]:
    """Bind recent ``MediaDeliveryShared`` events to counterpart reactions or silence (B46/S9)."""
    deliveries = list(getattr(projection, "media_deliveries", ()) or ())
    if not deliveries:
        return ()
    now = logical_time if isinstance(logical_time, datetime) else getattr(projection, "logical_time", None)

    delivery_event_by_id: dict[str, tuple[str, str | None, datetime | None]] = {}
    lookup = getattr(ledger, "lookup_event_commit", None) if ledger is not None else None
    for ref in getattr(projection, "committed_world_event_refs", ()) or ():
        if getattr(ref, "event_type", None) != "MediaDeliveryShared":
            continue
        event_id = getattr(ref, "event_id", None)
        payload_hash = getattr(ref, "payload_hash", None)
        ref_time = getattr(ref, "logical_time", None)
        if not isinstance(event_id, str):
            continue
        if callable(lookup):
            located = lookup(event_id)
            if located is not None:
                try:
                    parsed = MediaDeliverySharedPayload.model_validate_json(located[0].payload_json)
                    delivery_event_by_id[parsed.delivery.delivery_id] = (
                        event_id,
                        payload_hash if isinstance(payload_hash, str) else None,
                        ref_time if isinstance(ref_time, datetime) else None,
                    )
                    continue
                except ValueError:
                    pass
        # Fallback match if event_id embeds delivery_id
        for d in deliveries:
            did = getattr(d, "delivery_id", None)
            if isinstance(did, str) and did and did in event_id:
                delivery_event_by_id[did] = (
                    event_id,
                    payload_hash if isinstance(payload_hash, str) else None,
                    ref_time if isinstance(ref_time, datetime) else None,
                )

    def _shared_at(item: object) -> datetime | None:
        dt = getattr(item, "shared_at", None) or getattr(item, "received_at", None)
        if isinstance(dt, datetime):
            return dt
        meta = delivery_event_by_id.get(getattr(item, "delivery_id", ""))
        return meta[2] if meta is not None else None

    dated_deliveries = [
        (dt, item)
        for item in deliveries
        if (dt := _shared_at(item)) is not None
    ]
    if not dated_deliveries:
        return ()
    dated_deliveries.sort(key=lambda row: (row[0], getattr(row[1], "delivery_id", "")))

    counterpart_msgs = _counterpart_messages_from_sources(
        projection=projection,
        ledger=ledger,
        character_actor_ref=character_actor_ref,
        recent_dialogue=recent_dialogue,
    )

    records: list[PhotoDeliveryReactionAftermath] = []
    for idx, (shared_at, delivery) in enumerate(dated_deliveries):
        delivery_id = str(getattr(delivery, "delivery_id", ""))
        if not delivery_id:
            continue
        next_shared_at = (
            dated_deliveries[idx + 1][0] if idx + 1 < len(dated_deliveries) else None
        )
        window_end = shared_at + reaction_window
        if next_shared_at is not None and next_shared_at < window_end:
            window_end = next_shared_at
        if isinstance(now, datetime) and now < window_end:
            window_end = now

        meta = delivery_event_by_id.get(delivery_id)
        delivery_event_ref = (
            meta[0] if meta is not None else f"event:media-delivery:MediaDeliveryShared:{delivery_id}"
        )
        delivery_payload_hash = meta[1] if meta is not None else None

        family, kind, about = _resolve_photo_about(
            projection=projection,
            delivery=delivery,
            ledger=ledger,
        )

        reactions = [
            row
            for row in counterpart_msgs
            if row[0] > shared_at and row[0] <= window_end
        ]
        if reactions:
            first_at = reactions[0][0]
            latency = max(0, int((first_at - shared_at).total_seconds()))
            reaction_refs = tuple(dict.fromkeys(row[1] for row in reactions[:3]))
            reaction_excerpts = tuple(row[2] for row in reactions[:2])
            source_refs = tuple(dict.fromkeys((delivery_event_ref, *reaction_refs)))
            records.append(
                PhotoDeliveryReactionAftermath(
                    delivery_id=delivery_id,
                    delivery_event_ref=delivery_event_ref,
                    delivery_payload_hash=delivery_payload_hash,
                    shared_at=shared_at,
                    photo_family=family,
                    photo_kind=kind,
                    photo_about=about,
                    reaction_status="replied",
                    reaction_event_refs=reaction_refs,
                    reaction_excerpts=reaction_excerpts,
                    reaction_latency_seconds=latency,
                    silence_seconds=None,
                    source_refs=source_refs,
                )
            )
        else:
            silence_end = (
                next_shared_at
                if next_shared_at is not None and (not isinstance(now, datetime) or next_shared_at <= now)
                else now
            )
            elapsed = (
                max(0, int((silence_end - shared_at).total_seconds()))
                if isinstance(silence_end, datetime)
                else 0
            )
            status: PhotoReactionStatus = (
                "unanswered_silence"
                if elapsed >= int(silence_threshold.total_seconds())
                else "awaiting_reaction"
            )
            records.append(
                PhotoDeliveryReactionAftermath(
                    delivery_id=delivery_id,
                    delivery_event_ref=delivery_event_ref,
                    delivery_payload_hash=delivery_payload_hash,
                    shared_at=shared_at,
                    photo_family=family,
                    photo_kind=kind,
                    photo_about=about,
                    reaction_status=status,
                    reaction_event_refs=(),
                    reaction_excerpts=(),
                    reaction_latency_seconds=None,
                    silence_seconds=elapsed,
                    superseded_by_later_delivery=next_shared_at is not None,
                    source_refs=(delivery_event_ref,),
                )
            )

    records.sort(key=lambda item: (item.shared_at, item.delivery_id), reverse=True)
    return tuple(records[: max(1, limit)])


def format_photo_reaction_aftermath_line(item: PhotoDeliveryReactionAftermath) -> str:
    """Render one cache-stable, slim4-clean Chinese factual line for photo aftermath."""
    if item.reaction_status == "replied" and item.reaction_excerpts:
        delay = (
            f"隔了{_format_duration_zh(item.reaction_latency_seconds)}"
            if item.reaction_latency_seconds is not None
            else "随后"
        )
        reply_text = " / ".join(f"“{txt}”" for txt in item.reaction_excerpts[:2])
        return f"发完那张{item.photo_about}后，他{delay}回了我：{reply_text}"
    if item.reaction_status == "unanswered_silence":
        dur = _format_duration_zh(item.silence_seconds or 0)
        if item.superseded_by_later_delivery:
            return f"发完那张{item.photo_about}后（{dur}内直到下一次发图前），他没对这张照片搭话。"
        return f"发完那张{item.photo_about}已经过去{dur}，他一直没对这张照片搭话。"
    dur = _format_duration_zh(item.silence_seconds or 0)
    return f"刚发完那张{item.photo_about}（{dur}前），他还没回这张。"


__all__ = [
    "DEFAULT_PHOTO_REACTION_WINDOW",
    "DEFAULT_PHOTO_SILENCE_THRESHOLD",
    "MEDIA_DELIVERY_INTERACTION_TRIGGER_VERSION",
    "PhotoDeliveryReactionAftermath",
    "PhotoReactionStatus",
    "compile_photo_delivery_reaction_aftermath",
    "format_photo_reaction_aftermath_line",
    "media_delivery_interaction_trigger_event",
    "media_delivery_interaction_trigger_id",
]
