"""Commit character-authored display intent through the existing declaration seam.

Mirrors ``RecipientScopedImageEvidenceDeclarationRuntime``: the caller names a
committed inbound observation; the runtime re-reads that event's actor as the
recipient so a model-authored ref cannot enter the ledger.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import datetime
from typing import Literal

from pydantic import Field, model_validator

from .declared_display_contract import (
    DECLARED_DISPLAY_HITCH_ADVISORY_KIND,
    DECLARED_DISPLAY_HITCH_CAS_ATTEMPTS,
    DECLARED_DISPLAY_HITCH_RETRYABLE_REASONS,
    DECLARED_DISPLAY_HITCH_TERMINAL_REASONS,
    DECLARED_DISPLAY_RECORDED,
    DECLARED_DISPLAY_SOURCE_EVENT_TYPE,
    DECLARED_DISPLAY_SOURCE_EVENT_TYPES,
    DECLARED_DISPLAY_WITHDRAWN,
    DeclaredDisplayRecordedPayload,
    DeclaredDisplayWithdrawnPayload,
)
from .errors import ConcurrencyConflict, IdempotencyConflict
from .event_identity import domain_idempotency_key
from .relationship_media_context import DeclaredMediaIntentV1
from .schema_core import FrozenModel
from .schemas import CommitResult, ProjectionCursor, WorldEvent

_LOG = logging.getLogger(__name__)


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")
        ).encode()
    ).hexdigest()


class DeclaredDisplayHitchResult(FrozenModel):
    """Visible outcome of one paid inbound display hitch. Never silent."""

    outcome: Literal[
        "omitted",
        "not_delivered",
        "landed",
        "retryable",
        "rejected",
        "failed",
    ]
    reason_code: str | None = Field(default=None, exclude_if=lambda value: value is None)
    event_id: str | None = Field(default=None, exclude_if=lambda value: value is None)
    attempts: int = Field(default=0, ge=0)


def classify_declared_display_hitch_failure(exc: BaseException) -> tuple[str, bool]:
    """Map a hitch exception to a reason code and whether another attempt is legal.

    Independent of the hitch loop: tests and a later reducer re-proof can call
    this without trusting the worker's own label. Exhausted retryable reasons
    stay retryable; they are not rewritten as terminals.
    """

    if isinstance(exc, ConcurrencyConflict):
        return "concurrency_conflict", True
    if isinstance(exc, IdempotencyConflict):
        return "idempotency_conflict", True
    message = str(exc)
    if "logical clock is unavailable" in message:
        return "logical_clock_unavailable", True
    if "must use the current logical clock" in message:
        return "logical_clock_mismatch", True
    if "source is unavailable" in message or "source event is unavailable" in message:
        return "source_unavailable", True
    if "source bytes are unavailable" in message:
        return "source_bytes_unavailable", True
    if "recipient must be bound" in message:
        return "recipient_not_user_bound", False
    return "host_failure", False


def validate_declared_display_hitch_terminal(
    *,
    reason_code: str,
    ledger: object,
    source_event_ref: str,
    observation_actor: str,
) -> None:
    """Re-prove a named hitch terminal from current ledger bytes.

    Mirrors the typed-change terminal: the allowlist is closed, and a retryable
    conflict cannot be recorded as rejected. The reducer is not extended here;
    hitch and tests call this before writing ``AdvisoryAcceptanceRejected``.
    """

    if reason_code in DECLARED_DISPLAY_HITCH_RETRYABLE_REASONS:
        raise ValueError("declared display hitch retryable reason is not a terminal")
    if reason_code not in DECLARED_DISPLAY_HITCH_TERMINAL_REASONS:
        raise ValueError("declared display hitch terminal reason is not installed")
    if reason_code == "recipient_not_user_bound":
        if observation_actor.startswith("user:"):
            raise ValueError("declared display hitch recipient is user-bound")
        return
    projection = ledger.project()  # type: ignore[union-attr]
    source_ref = next(
        (
            item
            for item in getattr(projection, "committed_world_event_refs", ())
            if getattr(item, "event_id", None) == source_event_ref
        ),
        None,
    )
    located = ledger.lookup_event_commit(source_event_ref)  # type: ignore[union-attr]
    if reason_code == "source_unavailable":
        if source_ref is not None and located is not None:
            raise ValueError("declared display hitch source is available")
        return
    if located is None or source_ref is None:
        raise ValueError("declared display hitch source is missing, not mismatched")
    event = located[0]
    if (
        event.event_type in DECLARED_DISPLAY_SOURCE_EVENT_TYPES
        and event.event_type == source_ref.event_type
        and event.payload_hash == source_ref.payload_hash
    ):
        raise ValueError("declared display hitch source bytes are available")


def declared_display_hitch_terminal_payload(
    *,
    proposal_id: str,
    source_event_ref: str,
    reason_code: str,
    failure_fingerprint: str,
) -> dict[str, str]:
    if reason_code not in DECLARED_DISPLAY_HITCH_TERMINAL_REASONS:
        raise ValueError("declared display hitch terminal reason is not installed")
    return {
        "proposal_id": proposal_id,
        "source_event_ref": source_event_ref,
        "advisory_kind": DECLARED_DISPLAY_HITCH_ADVISORY_KIND,
        "stage": "rejected",
        "reason_code": reason_code,
        "failure_fingerprint": failure_fingerprint,
    }


class DeclaredDisplayCommand(FrozenModel):
    """Request one declare or withdraw from an already committed observation."""

    command_id: str = Field(min_length=1, max_length=256)
    source_event_ref: str = Field(min_length=1, max_length=512)
    media_intent: DeclaredMediaIntentV1 | None = None
    withdraw: bool = False
    expires_at: datetime | None = None

    @model_validator(mode="after")
    def intent_and_withdraw_are_exclusive(self) -> "DeclaredDisplayCommand":
        if self.withdraw:
            if self.media_intent is not None or self.expires_at is not None:
                raise ValueError("withdraw cannot carry media_intent or expires_at")
            return self
        if self.media_intent is None:
            raise ValueError("declared display requires media_intent or withdraw")
        return self


class DeclaredDisplayRuntime:
    """Resolve recipient from the observation actor, then commit the declaration."""

    def __init__(self, *, ledger, source: str = "world-v2:declared-display") -> None:  # type: ignore[no-untyped-def]
        self._ledger, self._source = ledger, source

    def declare(
        self,
        command: DeclaredDisplayCommand,
        *,
        logical_time: datetime,
        created_at: datetime,
        actor: str,
        trace_id: str,
        correlation_id: str,
        prior_event_ref: str | None = None,
    ) -> CommitResult:
        projection = self._ledger.project()
        if projection.logical_time != logical_time:
            raise ValueError("declared display must use the current logical clock")
        source_ref = next(
            (
                item
                for item in projection.committed_world_event_refs
                if item.event_id == command.source_event_ref
            ),
            None,
        )
        if source_ref is None:
            raise ValueError("declared display source is unavailable")
        located = self._ledger.lookup_event_commit(command.source_event_ref)
        if located is None:
            raise ValueError("declared display source event is unavailable")
        source_event, _source_commit = located
        if (
            source_event.event_type not in DECLARED_DISPLAY_SOURCE_EVENT_TYPES
            or source_event.event_type != source_ref.event_type
            or source_event.payload_hash != source_ref.payload_hash
        ):
            raise ValueError("declared display source bytes are unavailable")
        recipient_ref = source_recipient_ref_from_event(source_event)
        if command.withdraw:
            event_type: Literal["DeclaredDisplayRecorded", "DeclaredDisplayWithdrawn"] = (
                DECLARED_DISPLAY_WITHDRAWN
            )
            payload = DeclaredDisplayWithdrawnPayload(
                source_event_ref=source_event.event_id,
                source_event_payload_hash=source_event.payload_hash,
                source_event_type=source_event.event_type,
                recipient_ref=recipient_ref,
                withdrawn_at=logical_time,
                prior_event_ref=prior_event_ref,
            ).model_dump(mode="json")
        else:
            if command.media_intent is None:
                raise ValueError("declared display requires media_intent or withdraw")
            event_type = DECLARED_DISPLAY_RECORDED
            payload = DeclaredDisplayRecordedPayload(
                source_event_ref=source_event.event_id,
                source_event_payload_hash=source_event.payload_hash,
                source_event_type=source_event.event_type,
                recipient_ref=recipient_ref,
                media_intent=command.media_intent,
                declared_at=logical_time,
                expires_at=command.expires_at,
            ).model_dump(mode="json")
        event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id="event:declared-display:" + _digest(
                {"world_id": self._ledger.world_id, "command_id": command.command_id, "payload": payload}
            ),
            event_type=event_type,
            world_id=self._ledger.world_id,
            logical_time=logical_time,
            created_at=created_at,
            actor=actor,
            source=self._source,
            trace_id=trace_id,
            causation_id=source_event.event_id,
            correlation_id=correlation_id,
            idempotency_key=domain_idempotency_key(
                event_type=event_type, world_id=self._ledger.world_id, payload=payload
            )
            or "declared-display:" + _digest(payload),
            payload=payload,
        )
        cursor = ProjectionCursor(
            world_revision=projection.world_revision,
            deliberation_revision=projection.deliberation_revision,
            ledger_sequence=projection.ledger_sequence,
        )
        return self._ledger.commit_at_cursor(
            (event,),
            expected_cursor=cursor,
            commit_id="commit:declared-display:" + _digest(
                {"cursor": cursor.model_dump(mode="json"), "event_id": event.event_id}
            ),
        )


def source_recipient_ref_from_event(source_event: WorldEvent) -> str:
    """Resolve the immutable user recipient ref from an authorized source event."""
    payload = source_event.payload()
    if source_event.event_type == "ObservationRecorded":
        actor = payload.get("actor") if isinstance(payload, dict) else None
        if not isinstance(actor, str) or not actor.startswith("user:"):
            raise ValueError("declared display recipient must be bound from the observation actor")
        return actor
    if source_event.event_type == "ActionAuthorized":
        action = payload.get("action") if isinstance(payload, dict) else None
        if not isinstance(action, dict):
            raise ValueError("declared display action source lacks an action payload")
        if action.get("kind") == "typing":
            raise ValueError("typing ActionAuthorized event cannot anchor declared display")
        target = action.get("target")
        if not isinstance(target, str) or not target.startswith("user:"):
            raise ValueError("declared display recipient must be bound from the action target")
        return target
    raise ValueError(f"unsupported declared display source event type: {source_event.event_type}")


def _reject_declared_display_hitch(
    *,
    ledger,
    world_id: str,
    source_event: WorldEvent,
    expected_recipient_ref: str,
    proposal_id: str | None,
    reason_code: str,
    attempts: int,
    channel_label: str,
    log: logging.Logger,
) -> DeclaredDisplayHitchResult:
    """Record a re-proved hitch terminal. Never used for CAS exhaustion."""

    validate_declared_display_hitch_terminal(
        reason_code=reason_code,
        ledger=ledger,
        source_event_ref=source_event.event_id,
        observation_actor=expected_recipient_ref,
    )
    derived_proposal_id = (
        proposal_id or "proposal:declared-display-hitch:" + source_event.event_id
    )
    failure_fingerprint = _digest(
        {
            "contract": "declared-display-hitch-terminal.1",
            "wake": source_event.event_id,
            "reason_code": reason_code,
        }
    )
    payload = declared_display_hitch_terminal_payload(
        proposal_id=derived_proposal_id,
        source_event_ref=source_event.event_id,
        reason_code=reason_code,
        failure_fingerprint=failure_fingerprint,
    )
    event_id = "event:advisory-acceptance-rejected:" + hashlib.sha256(
        json.dumps(
            [derived_proposal_id, "declared_display", failure_fingerprint],
            separators=(",", ":"),
        ).encode()
    ).hexdigest()
    last_exc: BaseException | None = None
    for attempt in range(DECLARED_DISPLAY_HITCH_CAS_ATTEMPTS):
        projection = ledger.project()
        at = projection.logical_time or source_event.logical_time
        identity = domain_idempotency_key(
            event_type="AdvisoryAcceptanceRejected",
            world_id=world_id,
            payload=payload,
        )
        if identity is None:
            raise RuntimeError("declared display hitch terminal has no identity")
        if ledger.lookup_event_commit(event_id) is not None:
            log.error(
                "%s declared display hitch rejected wake=%s reason=%s",
                channel_label,
                source_event.event_id,
                reason_code,
            )
            return DeclaredDisplayHitchResult(
                outcome="rejected",
                reason_code=reason_code,
                event_id=event_id,
                attempts=attempts,
            )
        event = WorldEvent.from_payload(
            schema_version="world-v2.1",
            event_id=event_id,
            world_id=world_id,
            event_type="AdvisoryAcceptanceRejected",
            logical_time=at,
            created_at=source_event.created_at,
            actor="worker:declared-display",
            source="world-runtime:declared-display-hitch",
            trace_id=source_event.trace_id,
            causation_id=source_event.event_id,
            correlation_id=source_event.correlation_id,
            idempotency_key=identity,
            payload=payload,
        )
        cursor = ProjectionCursor(
            world_revision=projection.world_revision,
            deliberation_revision=projection.deliberation_revision,
            ledger_sequence=projection.ledger_sequence,
        )
        try:
            ledger.commit_at_cursor(
                (event,),
                expected_cursor=cursor,
                commit_id="commit:declared-display-hitch-terminal:"
                + failure_fingerprint[:16]
                + f":{attempt}",
            )
        except (ConcurrencyConflict, IdempotencyConflict) as exc:
            last_exc = exc
            continue
        log.error(
            "%s declared display hitch rejected wake=%s reason=%s",
            channel_label,
            source_event.event_id,
            reason_code,
        )
        return DeclaredDisplayHitchResult(
            outcome="rejected",
            reason_code=reason_code,
            event_id=event_id,
            attempts=attempts,
        )
    log.error(
        "%s declared display hitch terminal record exhausted wake=%s reason=%s",
        channel_label,
        source_event.event_id,
        reason_code,
        exc_info=last_exc,
    )
    return DeclaredDisplayHitchResult(
        outcome="rejected",
        reason_code=reason_code,
        attempts=attempts,
    )


def hitch_declared_display(
    *,
    ledger,
    world_id: str,
    state,
    source_event: WorldEvent | None,
    expected_recipient_ref: str,
    proposal_id: str | None = None,
    external_effect_landed: bool = True,
    channel_label: str = "paid inbound",
    log: logging.Logger | None = None,
) -> DeclaredDisplayHitchResult:
    """Land her paid display intent from an authorized inbound/proactive source."""

    active_log = log or _LOG
    intent = getattr(state, "declared_display", None)
    if intent not in {"sexual_suggestive", "explicit_adult", "withdraw"}:
        return DeclaredDisplayHitchResult(outcome="omitted")
    if not external_effect_landed or source_event is None:
        active_log.info(
            "%s declared display not delivered wake=%s reason=%s",
            channel_label,
            source_event.event_id if source_event is not None else "none",
            "external_effect_not_landed",
        )
        return DeclaredDisplayHitchResult(
            outcome="not_delivered",
            reason_code="external_effect_not_landed",
        )
    last_exc: BaseException | None = None
    last_reason = "logical_clock_unavailable"
    for attempt in range(1, DECLARED_DISPLAY_HITCH_CAS_ATTEMPTS + 1):
        if not expected_recipient_ref.startswith("user:"):
            return _reject_declared_display_hitch(
                ledger=ledger,
                world_id=world_id,
                source_event=source_event,
                expected_recipient_ref=expected_recipient_ref,
                proposal_id=proposal_id,
                reason_code="recipient_not_user_bound",
                attempts=attempt,
                channel_label=channel_label,
                log=active_log,
            )
        try:
            projection = ledger.project()
            if projection.logical_time is None:
                last_reason = "logical_clock_unavailable"
                last_exc = RuntimeError(
                    "declared display logical clock is unavailable"
                )
                active_log.error(
                    "%s declared display hitch retryable wake=%s reason=%s attempt=%s",
                    channel_label,
                    source_event.event_id,
                    last_reason,
                    attempt,
                )
                continue
            commit = DeclaredDisplayRuntime(ledger=ledger).declare(
                DeclaredDisplayCommand(
                    command_id="declared-display:" + source_event.event_id,
                    source_event_ref=source_event.event_id,
                    media_intent=None if intent == "withdraw" else intent,
                    withdraw=intent == "withdraw",
                ),
                logical_time=projection.logical_time,
                created_at=source_event.created_at,
                actor="worker:declared-display",
                trace_id=source_event.trace_id,
                correlation_id=source_event.correlation_id,
            )
            event_id = commit.event_ids[0] if commit.event_ids else None
            active_log.info(
                "%s declared display landed wake=%s event=%s attempt=%s",
                channel_label,
                source_event.event_id,
                event_id,
                attempt,
            )
            return DeclaredDisplayHitchResult(
                outcome="landed",
                event_id=event_id,
                attempts=attempt,
            )
        except Exception as exc:
            last_exc = exc
            last_reason, retryable = classify_declared_display_hitch_failure(exc)
            if retryable:
                active_log.error(
                    "%s declared display hitch retryable wake=%s reason=%s attempt=%s",
                    channel_label,
                    source_event.event_id,
                    last_reason,
                    attempt,
                    exc_info=True,
                )
                continue
            if last_reason in DECLARED_DISPLAY_HITCH_TERMINAL_REASONS:
                return _reject_declared_display_hitch(
                    ledger=ledger,
                    world_id=world_id,
                    source_event=source_event,
                    expected_recipient_ref=expected_recipient_ref,
                    proposal_id=proposal_id,
                    reason_code=last_reason,
                    attempts=attempt,
                    channel_label=channel_label,
                    log=active_log,
                )
            active_log.error(
                "%s declared display hitch failed wake=%s reason=%s attempt=%s",
                channel_label,
                source_event.event_id,
                last_reason,
                attempt,
                exc_info=True,
            )
            return DeclaredDisplayHitchResult(
                outcome="failed",
                reason_code=last_reason,
                attempts=attempt,
            )
    if last_reason in DECLARED_DISPLAY_HITCH_TERMINAL_REASONS:
        try:
            validate_declared_display_hitch_terminal(
                reason_code=last_reason,
                ledger=ledger,
                source_event_ref=source_event.event_id,
                observation_actor=expected_recipient_ref,
            )
        except ValueError:
            active_log.error(
                "%s declared display hitch exhausted but terminal re-proof failed wake=%s reason=%s",
                channel_label,
                source_event.event_id,
                last_reason,
                exc_info=True,
            )
        else:
            return _reject_declared_display_hitch(
                ledger=ledger,
                world_id=world_id,
                source_event=source_event,
                expected_recipient_ref=expected_recipient_ref,
                proposal_id=proposal_id,
                reason_code=last_reason,
                attempts=DECLARED_DISPLAY_HITCH_CAS_ATTEMPTS,
                channel_label=channel_label,
                log=active_log,
            )
    active_log.error(
        "%s declared display hitch exhausted wake=%s reason=%s retryable=%s",
        channel_label,
        source_event.event_id,
        last_reason,
        last_reason in DECLARED_DISPLAY_HITCH_RETRYABLE_REASONS,
        exc_info=last_exc,
    )
    return DeclaredDisplayHitchResult(
        outcome="retryable",
        reason_code=last_reason,
        attempts=DECLARED_DISPLAY_HITCH_CAS_ATTEMPTS,
    )


__all__ = [
    "DeclaredDisplayCommand",
    "DeclaredDisplayHitchResult",
    "DeclaredDisplayRuntime",
    "classify_declared_display_hitch_failure",
    "declared_display_hitch_terminal_payload",
    "hitch_declared_display",
    "source_recipient_ref_from_event",
    "validate_declared_display_hitch_terminal",
]
