from __future__ import annotations
from datetime import timedelta
import hashlib
import json
from .context_capsule import InnerAdvisoryCandidate, InnerAdvisoryProjection
from .schemas import AspirationProjection, LedgerProjection
ASPIRATION_ADVISORY_VERSION = "aspiration-view.2"
_MAX_VISIBLE_ASPIRATIONS = 3
def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
def _aspiration_summary(aspiration: AspirationProjection, *, held_days: int) -> str:
    if aspiration.last_revised_at is not None:
        return f"{aspiration.last_revised_at.date().isoformat()} 修订：{aspiration.text}"
    if held_days <= 0:
        held = "最近才冒出来的念头"
    elif held_days < 30:
        held = f"心里存了大约 {held_days} 天"
    else:
        held = f"心里存了大约 {held_days // 30} 个月"
    return f"她心里一直存着的念头：{aspiration.text}（{held}）"[:256]
def active_aspiration_advisories(
    projection: LedgerProjection,
) -> tuple[InnerAdvisoryProjection, ...]:
    logical_time = projection.logical_time
    if logical_time is None:
        return ()
    active = sorted(
        (item for item in projection.aspirations if item.status == "active"),
        key=lambda item: (
            max(
                item.planted_at,
                item.last_revised_at or item.planted_at,
                item.last_reinforced_at or item.planted_at,
            ),
            item.aspiration_id,
        ),
        reverse=True,
    )[:_MAX_VISIBLE_ASPIRATIONS]
    if not active:
        return ()
    candidates = tuple(
        InnerAdvisoryCandidate(
            candidate_ref="aspiration:" + _digest(
                item.revision_event_ref or item.planted_event_ref
            ),
            value=_aspiration_summary(
                item,
                held_days=max(0, int((logical_time - item.planted_at).total_seconds() // 86_400)),
            ),
            weight_bp=10_000,
            confidence_bp=10_000,
        )
        for item in active
    )
    return (
        InnerAdvisoryProjection(
            advisory_id="advisory:aspirations:" + _digest(
                tuple(item.revision_event_ref or item.planted_event_ref for item in active)
            ),
            kind="active_aspirations",
            source_refs=tuple(
                item.revision_event_ref or item.planted_event_ref for item in active
            ),
            candidate_refs=tuple(item.candidate_ref for item in candidates),
            candidates=candidates,
            confidence_bp=10_000,
            expiry=logical_time + timedelta(days=1),
            producer_version=ASPIRATION_ADVISORY_VERSION,
        ),
    )
__all__ = [
    "ASPIRATION_ADVISORY_VERSION",
    "active_aspiration_advisories",
]
