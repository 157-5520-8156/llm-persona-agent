"""Restart-safe, ledger-backed short-window post-send micro-followup capability (N08).

Provides deterministic timing bounds, hash-bound cross-turn cancellation tokens,
and ledger-projection wake recovery for short-window secondary follow-ups
(10..45s micro-afterthoughts up to 5 minutes) built strictly on existing World V2
ledger primitives (`Action(kind="followup", not_before=...)`, `ExpressionBeat`,
`ExpressionPlan`, and `expression_reconsideration`).

Hard invariants (ADR-0010):
- NEVER decides for the character whether to send a follow-up, stay silent, or
  what to say. Those remain 100% Character Decisions.
- NEVER relies on in-memory sleep timers that lose state across daemon restarts;
  all scheduling, wake discovery, and cancellation verdicts are pure functions
  of the committed World V2 Ledger projection.
- Cross-turn cancellation token invariant: if the counterpart sends ANY new
  message (`ObservationRecorded`) after the anchor message before the scheduled
  secondary follow-up fires (including within the exact same logical second),
  the pending follow-up is deterministically cancelled/superseded.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
import json
from typing import Literal

from pydantic import Field, model_validator

from .declared_due import DeclaredDueTarget, clock_wake_reason
from .schema_core import FrozenModel

POST_SEND_MICRO_FOLLOWUP_VERSION = "post-send-micro-followup.1"
MICRO_FOLLOWUP_CANCEL_POLICY = "cancel-on-counterpart-interjection"
DEFAULT_MICRO_FOLLOWUP_MIN_DELAY_SECONDS = 10
DEFAULT_MICRO_FOLLOWUP_SHORT_WINDOW_MAX_SECONDS = 45
DEFAULT_MICRO_FOLLOWUP_MAX_DELAY_SECONDS = 300
DEFAULT_MICRO_FOLLOWUP_EXPIRY_SLACK_SECONDS = 120

_LIVE_FOLLOWUP_STATES = frozenset(
    {"authorized", "scheduled", "claimed", "dispatch_started"}
)
_VISIBLE_SPEECH_STATES = frozenset({"provider_accepted", "delivered"})
_VISIBLE_SPEECH_KINDS = frozenset({"reply", "proactive_message", "followup"})
_TERMINAL_ACTION_STATES = frozenset(
    {"delivered", "provider_accepted", "cancelled", "expired", "failed"}
)

MicroFollowupStatus = Literal["pending", "due", "cancelled", "expired", "terminal"]


def _canonical_json(value: object) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        sort_keys=True,
        separators=(",", ":"),
    )


def _digest(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()


def _require_aware(value: datetime, *, label: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must be a timezone-aware datetime")
    return value


def _as_utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


class PostSendMicroFollowupWindow(FrozenModel):
    sent_at: datetime
    not_before: datetime
    expires_at: datetime
    delay_seconds: int = Field(ge=1)
    expiry_slack_seconds: int = Field(ge=1)
    is_short_afterthought_band: bool

    @model_validator(mode="after")
    def window_is_ordered(self) -> "PostSendMicroFollowupWindow":
        _require_aware(self.sent_at, label="sent_at")
        _require_aware(self.not_before, label="not_before")
        _require_aware(self.expires_at, label="expires_at")
        if self.not_before <= self.sent_at:
            raise ValueError("micro-followup not_before must follow sent_at")
        if self.expires_at <= self.not_before:
            raise ValueError("micro-followup expires_at must follow not_before")
        return self


class PostSendCancellationToken(FrozenModel):
    schema_version: Literal["post-send-cancellation-token.1"] = (
        "post-send-cancellation-token.1"
    )
    token_id: str = Field(min_length=1, max_length=256)
    world_id: str = Field(min_length=1, max_length=256)
    anchor_plan_id: str = Field(min_length=1, max_length=256)
    anchor_beat_id: str = Field(min_length=1, max_length=256)
    anchor_action_id: str = Field(min_length=1, max_length=256)
    anchor_world_revision: int = Field(ge=0)
    anchor_logical_time: datetime
    target_ref: str = Field(min_length=1, max_length=256)
    latest_counterpart_observation_revision: int = Field(default=0, ge=0)
    latest_counterpart_observation_id: str | None = Field(
        default=None, min_length=1, max_length=256
    )
    token_digest: str = Field(pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def token_is_consistent_and_hashed(self) -> "PostSendCancellationToken":
        _require_aware(self.anchor_logical_time, label="anchor_logical_time")
        expected = _digest(
            self.model_dump(mode="json", exclude={"token_digest"}, exclude_none=True)
        )
        if self.token_digest != expected:
            raise ValueError("post-send cancellation token digest does not bind its contents")
        return self


class MicroFollowupCancellationVerdict(FrozenModel):
    status: MicroFollowupStatus
    reason: str = Field(min_length=1, max_length=128)
    token_id: str = Field(min_length=1, max_length=256)
    superseding_event_ref: str | None = None
    superseding_world_revision: int | None = Field(default=None, ge=0)
    remaining_seconds: int = Field(default=0, ge=0)
    evaluated_at: datetime


class PendingMicroFollowupView(FrozenModel):
    action_id: str = Field(min_length=1)
    plan_id: str = Field(min_length=1)
    beat_id: str = Field(min_length=1)
    not_before: datetime
    expires_at: datetime
    delay_seconds: int = Field(ge=0)
    cancel_policy: str = Field(min_length=1)
    text: str | None = None
    token: PostSendCancellationToken
    verdict: MicroFollowupCancellationVerdict


def validate_micro_followup_window(
    *,
    sent_at: datetime,
    delay_seconds: int,
    expiry_slack_seconds: int = DEFAULT_MICRO_FOLLOWUP_EXPIRY_SLACK_SECONDS,
    min_delay_seconds: int = DEFAULT_MICRO_FOLLOWUP_MIN_DELAY_SECONDS,
    max_delay_seconds: int = DEFAULT_MICRO_FOLLOWUP_MAX_DELAY_SECONDS,
) -> PostSendMicroFollowupWindow:
    _require_aware(sent_at, label="sent_at")
    if min_delay_seconds < 1 or max_delay_seconds < min_delay_seconds:
        raise ValueError("invalid micro-followup delay bounds")
    if expiry_slack_seconds < 1:
        raise ValueError("micro-followup expiry slack must be positive")
    if not isinstance(delay_seconds, int) or isinstance(delay_seconds, bool):
        raise ValueError("micro-followup delay_seconds must be an integer")
    if delay_seconds < min_delay_seconds or delay_seconds > max_delay_seconds:
        raise ValueError(
            f"micro-followup delay_seconds={delay_seconds} outside "
            f"[{min_delay_seconds}, {max_delay_seconds}]"
        )
    not_before = sent_at + timedelta(seconds=delay_seconds)
    expires_at = not_before + timedelta(seconds=expiry_slack_seconds)
    return PostSendMicroFollowupWindow(
        sent_at=sent_at,
        not_before=not_before,
        expires_at=expires_at,
        delay_seconds=delay_seconds,
        expiry_slack_seconds=expiry_slack_seconds,
        is_short_afterthought_band=(
            min_delay_seconds
            <= delay_seconds
            <= DEFAULT_MICRO_FOLLOWUP_SHORT_WINDOW_MAX_SECONDS
        ),
    )


def _latest_counterpart_observation(
    projection: object,
    *,
    up_to_world_revision: int | None = None,
    up_to_logical_time: datetime | None = None,
) -> tuple[int, str | None, str | None]:
    """Return (world_revision, observation_id, event_id) for the latest counterpart observation."""
    best_rev = 0
    best_obs_id: str | None = None
    best_event_id: str | None = None

    for obs in getattr(projection, "message_observations", ()) or ():
        rev = int(getattr(obs, "world_revision", 0) or 0)
        obs_id = getattr(obs, "observation_id", None)
        if up_to_world_revision is not None and rev > up_to_world_revision:
            continue
        if rev >= best_rev and rev > 0:
            best_rev = rev
            best_obs_id = obs_id if isinstance(obs_id, str) and obs_id else best_obs_id

    for ref in getattr(projection, "committed_world_event_refs", ()) or ():
        if getattr(ref, "event_type", None) != "ObservationRecorded":
            continue
        rev = int(getattr(ref, "world_revision", 0) or 0)
        at = getattr(ref, "logical_time", None)
        if up_to_world_revision is not None and rev > up_to_world_revision:
            continue
        if (
            up_to_logical_time is not None
            and isinstance(at, datetime)
            and _as_utc(at) > _as_utc(up_to_logical_time)
            and up_to_world_revision is None
        ):
            continue
        if rev >= best_rev and rev > 0:
            best_rev = rev
            ev_id = getattr(ref, "event_id", None)
            if isinstance(ev_id, str) and ev_id:
                best_event_id = ev_id

    return best_rev, best_obs_id, best_event_id


def _beat_for_action(projection: object, action: object) -> object | None:
    beat_id = getattr(action, "expression_beat_id", None)
    if not isinstance(beat_id, str) or not beat_id:
        return None
    for beat in getattr(projection, "expression_beats", ()) or ():
        if getattr(beat, "beat_id", None) == beat_id:
            return beat
    return None


def _beat_authority_revision(projection: object, beat: object | None) -> int:
    if beat is None:
        return 0
    event_ref = getattr(beat, "event_ref", None)
    if not isinstance(event_ref, str) or not event_ref:
        return 0
    for ref in getattr(projection, "committed_world_event_refs", ()) or ():
        if getattr(ref, "event_id", None) == event_ref:
            rev = getattr(ref, "world_revision", None)
            if isinstance(rev, int) and rev >= 0:
                return rev
    return 0


def _action_authority_revision(projection: object, action: object) -> int:
    beat = _beat_for_action(projection, action)
    beat_rev = _beat_authority_revision(projection, beat)
    if beat_rev > 0:
        return beat_rev
    action_id = getattr(action, "action_id", None)
    if isinstance(action_id, str) and action_id:
        for ref in getattr(projection, "committed_world_event_refs", ()) or ():
            if (
                getattr(ref, "event_type", None) == "ActionAuthorized"
                and action_id in str(getattr(ref, "event_id", ""))
            ):
                rev = getattr(ref, "world_revision", None)
                if isinstance(rev, int) and rev >= 0:
                    return rev
    return int(getattr(action, "world_revision", 0) or 0)


def _stored_payload_text(projection: object, payload_ref: str | None) -> str | None:
    if not isinstance(payload_ref, str) or not payload_ref:
        return None
    for item in getattr(projection, "stored_message_payloads", ()) or ():
        if getattr(item, "payload_ref", None) == payload_ref:
            text = getattr(item, "text", None)
            if isinstance(text, str) and text.strip():
                return text
    return None


def is_micro_followup_beat_or_action(
    action: object,
    beat: object | None = None,
    *,
    min_delay_seconds: int = DEFAULT_MICRO_FOLLOWUP_MIN_DELAY_SECONDS,
    max_delay_seconds: int = DEFAULT_MICRO_FOLLOWUP_MAX_DELAY_SECONDS,
) -> bool:
    if getattr(action, "kind", None) != "followup":
        return False
    plan_id = getattr(action, "expression_plan_id", None)
    beat_id = getattr(action, "expression_beat_id", None)
    written_at = getattr(action, "logical_time", None)
    not_before = getattr(action, "not_before", None)
    if (
        not isinstance(plan_id, str)
        or not plan_id
        or not isinstance(beat_id, str)
        or not beat_id
        or not isinstance(written_at, datetime)
        or not isinstance(not_before, datetime)
    ):
        return False
    cancel_policy = getattr(beat, "cancel_policy", None) if beat is not None else None
    if cancel_policy == MICRO_FOLLOWUP_CANCEL_POLICY:
        return True
    delay_seconds = (_as_utc(not_before) - _as_utc(written_at)).total_seconds()
    return min_delay_seconds <= delay_seconds <= max_delay_seconds


def build_post_send_cancellation_token(
    *,
    world_id: str,
    anchor_plan_id: str,
    anchor_beat_id: str,
    anchor_action_id: str,
    anchor_world_revision: int,
    anchor_logical_time: datetime,
    target_ref: str,
    projection: object | None = None,
    latest_counterpart_observation_revision: int | None = None,
    latest_counterpart_observation_id: str | None = None,
) -> PostSendCancellationToken:
    _require_aware(anchor_logical_time, label="anchor_logical_time")
    if projection is not None and latest_counterpart_observation_revision is None:
        obs_rev, obs_id, _obs_ev = _latest_counterpart_observation(
            projection,
            up_to_world_revision=(
                anchor_world_revision if anchor_world_revision > 0 else None
            ),
            up_to_logical_time=anchor_logical_time,
        )
        latest_counterpart_observation_revision = obs_rev
        if latest_counterpart_observation_id is None:
            latest_counterpart_observation_id = obs_id
    obs_revision = int(latest_counterpart_observation_revision or 0)
    token_id = "cancel-token:post-send-micro-followup:" + _digest(
        {
            "contract": POST_SEND_MICRO_FOLLOWUP_VERSION,
            "world_id": world_id,
            "anchor_plan_id": anchor_plan_id,
            "anchor_beat_id": anchor_beat_id,
            "anchor_action_id": anchor_action_id,
            "anchor_world_revision": anchor_world_revision,
            "target_ref": target_ref,
        }
    )
    fields: dict[str, object] = {
        "schema_version": "post-send-cancellation-token.1",
        "token_id": token_id,
        "world_id": world_id,
        "anchor_plan_id": anchor_plan_id,
        "anchor_beat_id": anchor_beat_id,
        "anchor_action_id": anchor_action_id,
        "anchor_world_revision": anchor_world_revision,
        "anchor_logical_time": anchor_logical_time,
        "target_ref": target_ref,
        "latest_counterpart_observation_revision": obs_revision,
        "latest_counterpart_observation_id": latest_counterpart_observation_id,
    }
    draft = PostSendCancellationToken.model_construct(
        **fields,  # type: ignore[arg-type]
        token_digest="0" * 64,
    )
    digest = _digest(
        draft.model_dump(mode="json", exclude={"token_digest"}, exclude_none=True)
    )
    return PostSendCancellationToken(
        **fields,  # type: ignore[arg-type]
        token_digest=digest,
    )


def derive_cancellation_token_for_action(
    projection: object, action: object
) -> PostSendCancellationToken | None:
    """Reconstruct the exact deterministic cancellation token from ledger state alone."""
    world_id = getattr(action, "world_id", None) or getattr(projection, "world_id", None)
    plan_id = getattr(action, "expression_plan_id", None)
    beat_id = getattr(action, "expression_beat_id", None)
    action_id = getattr(action, "action_id", None)
    logical_time = getattr(action, "logical_time", None)
    target = getattr(action, "target", None)
    if (
        not isinstance(world_id, str)
        or not world_id
        or not isinstance(plan_id, str)
        or not plan_id
        or not isinstance(beat_id, str)
        or not beat_id
        or not isinstance(action_id, str)
        or not action_id
        or not isinstance(logical_time, datetime)
        or not isinstance(target, str)
        or not target
    ):
        return None
    anchor_rev = _action_authority_revision(projection, action)
    return build_post_send_cancellation_token(
        world_id=world_id,
        anchor_plan_id=plan_id,
        anchor_beat_id=beat_id,
        anchor_action_id=action_id,
        anchor_world_revision=anchor_rev,
        anchor_logical_time=logical_time,
        target_ref=target,
        projection=projection,
    )


def _find_superseding_counterpart_observation(
    projection: object,
    *,
    token: PostSendCancellationToken,
) -> tuple[str | None, int | None]:
    """Detect any counterpart message recorded after the token's anchor revision or time."""
    anchor_utc = _as_utc(token.anchor_logical_time)
    cutoff_rev = max(token.anchor_world_revision, token.latest_counterpart_observation_revision)

    for ref in getattr(projection, "committed_world_event_refs", ()) or ():
        if getattr(ref, "event_type", None) != "ObservationRecorded":
            continue
        rev = int(getattr(ref, "world_revision", 0) or 0)
        at = getattr(ref, "logical_time", None)
        ev_id = getattr(ref, "event_id", None)
        if cutoff_rev > 0 and rev > cutoff_rev:
            return (ev_id if isinstance(ev_id, str) else None), rev
        if isinstance(at, datetime) and _as_utc(at) > anchor_utc:
            return (ev_id if isinstance(ev_id, str) else None), rev

    for obs in getattr(projection, "message_observations", ()) or ():
        rev = int(getattr(obs, "world_revision", 0) or 0)
        obs_id = getattr(obs, "observation_id", None)
        if cutoff_rev > 0 and rev > cutoff_rev:
            return (
                f"observation:{obs_id}" if isinstance(obs_id, str) and obs_id else None,
                rev,
            )
        if (
            token.latest_counterpart_observation_id is not None
            and isinstance(obs_id, str)
            and obs_id != token.latest_counterpart_observation_id
            and rev > token.latest_counterpart_observation_revision
        ):
            return f"observation:{obs_id}", rev

    return None, None


def _companion_spoke_in_other_plan(
    projection: object,
    *,
    token: PostSendCancellationToken,
    followup_plan_id: str | None,
) -> tuple[str | None, int | None]:
    anchor_utc = _as_utc(token.anchor_logical_time)
    own_plan_id = followup_plan_id or token.anchor_plan_id
    for action in getattr(projection, "actions", ()) or ():
        if getattr(action, "kind", None) not in _VISIBLE_SPEECH_KINDS:
            continue
        if getattr(action, "state", None) not in _VISIBLE_SPEECH_STATES:
            continue
        other_plan = getattr(action, "expression_plan_id", None)
        if other_plan == own_plan_id:
            continue
        other_rev = _action_authority_revision(projection, action)
        at = getattr(action, "logical_time", None)
        if (
            (token.anchor_world_revision > 0 and other_rev > token.anchor_world_revision)
            or (isinstance(at, datetime) and _as_utc(at) > anchor_utc)
        ):
            return str(getattr(action, "action_id", "") or "") or None, other_rev
    return None, None


def evaluate_micro_followup_cancellation(
    *,
    projection: object,
    token: PostSendCancellationToken,
    at_logical_time: datetime,
    not_before: datetime,
    expires_at: datetime,
    followup_action_id: str | None = None,
    followup_plan_id: str | None = None,
    followup_beat_id: str | None = None,
) -> MicroFollowupCancellationVerdict:
    _require_aware(at_logical_time, label="at_logical_time")
    _require_aware(not_before, label="not_before")
    _require_aware(expires_at, label="expires_at")

    target_action_id = followup_action_id or token.anchor_action_id
    target_plan_id = followup_plan_id or token.anchor_plan_id
    target_beat_id = followup_beat_id or token.anchor_beat_id

    action = next(
        (
            item
            for item in (getattr(projection, "actions", ()) or ())
            if getattr(item, "action_id", None) == target_action_id
        ),
        None,
    )
    if action is not None and getattr(action, "state", None) in _TERMINAL_ACTION_STATES:
        state = str(getattr(action, "state", "terminal"))
        return MicroFollowupCancellationVerdict(
            status="terminal",
            reason=f"action_{state}",
            token_id=token.token_id,
            evaluated_at=at_logical_time,
        )

    sup_ev, sup_rev = _find_superseding_counterpart_observation(projection, token=token)
    if sup_ev is not None or sup_rev is not None:
        return MicroFollowupCancellationVerdict(
            status="cancelled",
            reason="counterpart_interjected",
            token_id=token.token_id,
            superseding_event_ref=sup_ev,
            superseding_world_revision=sup_rev,
            evaluated_at=at_logical_time,
        )

    other_action_ref, other_rev = _companion_spoke_in_other_plan(
        projection,
        token=token,
        followup_plan_id=target_plan_id,
    )
    if other_action_ref is not None:
        return MicroFollowupCancellationVerdict(
            status="cancelled",
            reason="companion_spoke_elsewhere",
            token_id=token.token_id,
            superseding_event_ref=other_action_ref,
            superseding_world_revision=other_rev,
            evaluated_at=at_logical_time,
        )

    from .expression_reconsideration import expression_beat_is_gated

    if (
        isinstance(target_plan_id, str)
        and isinstance(target_beat_id, str)
        and expression_beat_is_gated(
            projection=projection,
            plan_id=target_plan_id,
            beat_id=target_beat_id,
        )
    ):
        return MicroFollowupCancellationVerdict(
            status="cancelled",
            reason="gated_for_reconsideration",
            token_id=token.token_id,
            evaluated_at=at_logical_time,
        )

    now_utc = _as_utc(at_logical_time)
    not_before_utc = _as_utc(not_before)
    expires_utc = _as_utc(expires_at)

    if now_utc >= expires_utc:
        return MicroFollowupCancellationVerdict(
            status="expired",
            reason="window_expired",
            token_id=token.token_id,
            evaluated_at=at_logical_time,
        )
    if now_utc < not_before_utc:
        remaining = max(1, int((not_before_utc - now_utc).total_seconds()))
        return MicroFollowupCancellationVerdict(
            status="pending",
            reason="awaiting_not_before",
            token_id=token.token_id,
            remaining_seconds=remaining,
            evaluated_at=at_logical_time,
        )
    return MicroFollowupCancellationVerdict(
        status="due",
        reason="due_and_uncancelled",
        token_id=token.token_id,
        evaluated_at=at_logical_time,
    )


def iter_pending_micro_followups(
    projection: object,
    *,
    at_logical_time: datetime | None = None,
    min_delay_seconds: int = DEFAULT_MICRO_FOLLOWUP_MIN_DELAY_SECONDS,
    max_delay_seconds: int = DEFAULT_MICRO_FOLLOWUP_MAX_DELAY_SECONDS,
) -> tuple[PendingMicroFollowupView, ...]:
    logical_time = at_logical_time or getattr(projection, "logical_time", None)
    if not isinstance(logical_time, datetime):
        return ()
    views: list[PendingMicroFollowupView] = []
    for action in getattr(projection, "actions", ()) or ():
        if getattr(action, "state", None) not in _LIVE_FOLLOWUP_STATES:
            continue
        beat = _beat_for_action(projection, action)
        if not is_micro_followup_beat_or_action(
            action,
            beat,
            min_delay_seconds=min_delay_seconds,
            max_delay_seconds=max_delay_seconds,
        ):
            continue
        not_before = getattr(action, "not_before", None)
        written_at = getattr(action, "logical_time", None)
        if not isinstance(not_before, datetime) or not isinstance(written_at, datetime):
            continue
        expires_at = getattr(action, "expires_at", None)
        if not isinstance(expires_at, datetime):
            expires_at = not_before + timedelta(
                seconds=DEFAULT_MICRO_FOLLOWUP_EXPIRY_SLACK_SECONDS
            )
        token = derive_cancellation_token_for_action(projection, action)
        if token is None:
            continue
        verdict = evaluate_micro_followup_cancellation(
            projection=projection,
            token=token,
            at_logical_time=logical_time,
            not_before=not_before,
            expires_at=expires_at,
            followup_action_id=action.action_id,
            followup_plan_id=action.expression_plan_id,
            followup_beat_id=action.expression_beat_id,
        )
        delay_seconds = max(0, int((_as_utc(not_before) - _as_utc(written_at)).total_seconds()))
        cancel_policy = (
            str(getattr(beat, "cancel_policy", ""))
            if beat is not None and getattr(beat, "cancel_policy", None)
            else "cancel-before-dispatch"
        )
        views.append(
            PendingMicroFollowupView(
                action_id=action.action_id,
                plan_id=action.expression_plan_id,
                beat_id=action.expression_beat_id,
                not_before=not_before,
                expires_at=expires_at,
                delay_seconds=delay_seconds,
                cancel_policy=cancel_policy,
                text=_stored_payload_text(
                    projection,
                    getattr(action, "payload_ref", None)
                    or (getattr(beat, "payload_ref", None) if beat is not None else None),
                ),
                token=token,
                verdict=verdict,
            )
        )
    views.sort(key=lambda item: (item.not_before, item.action_id))
    return tuple(views)


def collect_micro_followup_wake_dues(
    projection: object,
    *,
    at_logical_time: datetime | None = None,
) -> tuple[DeclaredDueTarget, ...]:
    """Return restart-safe clock wake targets for uncancelled pending micro-followups."""
    targets: list[DeclaredDueTarget] = []
    for item in iter_pending_micro_followups(projection, at_logical_time=at_logical_time):
        if item.verdict.status not in {"pending", "due"}:
            continue
        targets.append(
            DeclaredDueTarget(
                kind="action.authorized_due",
                due_at=item.not_before,
                reason=clock_wake_reason("action.authorized_due"),
                field="Action.not_before",
            )
        )
    return tuple(targets)


def micro_followup_reconsideration_rationale(
    token: PostSendCancellationToken,
    *,
    superseding_event_ref: str,
) -> str:
    return (
        f"micro-followup-counterpart-interjected:{token.token_id}:{superseding_event_ref}"
    )


__all__ = [
    "DEFAULT_MICRO_FOLLOWUP_EXPIRY_SLACK_SECONDS",
    "DEFAULT_MICRO_FOLLOWUP_MAX_DELAY_SECONDS",
    "DEFAULT_MICRO_FOLLOWUP_MIN_DELAY_SECONDS",
    "DEFAULT_MICRO_FOLLOWUP_SHORT_WINDOW_MAX_SECONDS",
    "MICRO_FOLLOWUP_CANCEL_POLICY",
    "MicroFollowupCancellationVerdict",
    "MicroFollowupStatus",
    "POST_SEND_MICRO_FOLLOWUP_VERSION",
    "PendingMicroFollowupView",
    "PostSendCancellationToken",
    "PostSendMicroFollowupWindow",
    "build_post_send_cancellation_token",
    "collect_micro_followup_wake_dues",
    "derive_cancellation_token_for_action",
    "evaluate_micro_followup_cancellation",
    "is_micro_followup_beat_or_action",
    "iter_pending_micro_followups",
    "micro_followup_reconsideration_rationale",
    "validate_micro_followup_window",
]
