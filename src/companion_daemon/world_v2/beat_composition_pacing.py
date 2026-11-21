"""Provider-local composition pacing between consecutive Expression Beats.
A person who decides to send several bubbles still has to *type* each one
after the previous one goes out.  Dispatching an already-authored follow-up
beat ~0.5s after its predecessor (the raw provider round-trip) produces four
bubbles in under two seconds, which no human thumb can do.
This module only sizes the physical typing gap before a follow-up beat that
the role model already authored.  It does not choose content, bubble count,
order, now/later/silent, or whether a beat is sent: those remain Character
Decisions.  The pause is provider-local like the ingress listening hold — it
never writes ledger state, changes Action identity, or affects replay — and
an interjection that lands during the pause is caught by the existing durable
pending-ingress check at ``ActionDispatchStarted`` so the role can reconsider.
Timing reference: casual smartphone pinyin entry is commonly reported around
50-80 characters/minute, with predictive IMEs reaching ~2-3 characters/second
for short colloquial phrases; the 2026-10-26 QQ volley showed this user at
roughly 2 characters/second between continuing bubbles.  The model below is a
bounded approximation, not a claim about any individual's typing speed.
"""
from __future__ import annotations
from collections.abc import Sequence
import hashlib
COMPOSITION_PACING_VERSION = "beat-composition-pacing.1"
_BASE_SECONDS = 0.45
_CHARACTERS_PER_SECOND = 3.2
_MIN_SECONDS = 0.65
_MAX_SECONDS = 3.8
_JITTER_FRACTION = 0.15
_NON_TEXT_SECONDS = 1.1
DEFAULT_BURST_COMPRESSION_THRESHOLD = 5
DEFAULT_BURST_BEAT_MIN_SECONDS = 0.45
DEFAULT_BURST_BEAT_CAP_SECONDS = 1.9
DEFAULT_BURST_MAX_TOTAL_SECONDS = 12.0
def _jitter_unit(jitter_key: str) -> float:
    digest = hashlib.sha256(f"{COMPOSITION_PACING_VERSION}:{jitter_key}".encode()).digest()
    return int.from_bytes(digest[:4], "big") / 0xFFFFFFFF  # 0..1
def composition_seconds(
    *,
    character_count: int | None,
    jitter_key: str,
    burst_size: int | None = None,
    beat_index: int | None = None,
) -> float:
    if not jitter_key:
        raise ValueError("composition pacing requires a stable jitter key")
    if character_count is None:
        base = _NON_TEXT_SECONDS
    else:
        if character_count < 0:
            raise ValueError("character count cannot be negative")
        base = _BASE_SECONDS + character_count / _CHARACTERS_PER_SECOND
    if burst_size is not None and burst_size < 1:
        raise ValueError("burst_size must be positive when provided")
    if beat_index is not None and beat_index < 0:
        raise ValueError("beat_index cannot be negative")
    unit = _jitter_unit(jitter_key)
    jittered = base * (1.0 + _JITTER_FRACTION * (2.0 * unit - 1.0))
    if burst_size is not None and burst_size >= DEFAULT_BURST_COMPRESSION_THRESHOLD:
        # High-emotion 5-8 bubble volleys naturally accelerate into brisk bursts so
        # legitimate multi-bubble expression lands without exceeding interactive
        # turn budgets or stalling into stale cancellation.
        followups = max(1, burst_size - 1)
        per_beat_budget = DEFAULT_BURST_MAX_TOTAL_SECONDS / followups
        cap = min(DEFAULT_BURST_BEAT_CAP_SECONDS, max(DEFAULT_BURST_BEAT_MIN_SECONDS, per_beat_budget))
        momentum = 0.72 if (beat_index is None or beat_index >= 2) else 0.85
        compressed = jittered * momentum
        return min(cap, max(DEFAULT_BURST_BEAT_MIN_SECONDS, compressed))
    return min(_MAX_SECONDS, max(_MIN_SECONDS, jittered))
def burst_composition_schedule(
    character_counts: Sequence[int | None],
    *,
    jitter_keys: Sequence[str] | None = None,
    plan_id: str | None = None,
    max_total_seconds: float = DEFAULT_BURST_MAX_TOTAL_SECONDS,
) -> tuple[float, ...]:
    """Compute deterministic per-beat inter-bubble pauses for an authored multi-beat plan.

    Beat 0 has 0.0s pre-beat gap; beats 1..N-1 receive bounded typing gaps. For
    5-8 bubble bursts, cumulative pacing is deterministically scaled if needed
    so the burst never exceeds ``max_total_seconds`` while preserving human-like
    non-zero inter-bubble rhythm and never truncating authored bubbles.
    """
    total_beats = len(character_counts)
    if total_beats == 0:
        return ()
    if max_total_seconds <= 0.0:
        raise ValueError("max_total_seconds must be positive")
    if jitter_keys is not None:
        if len(jitter_keys) != total_beats:
            raise ValueError("jitter_keys length must match character_counts")
        keys = tuple(jitter_keys)
    elif plan_id:
        keys = tuple(f"{plan_id}:beat:{idx}" for idx in range(total_beats))
    else:
        raise ValueError("burst_composition_schedule requires jitter_keys or plan_id")
    if total_beats == 1:
        return (0.0,)
    gaps = [0.0]
    for idx in range(1, total_beats):
        gaps.append(
            composition_seconds(
                character_count=character_counts[idx],
                jitter_key=keys[idx],
                burst_size=total_beats,
                beat_index=idx,
            )
        )
    followup_total = sum(gaps[1:])
    if total_beats >= DEFAULT_BURST_COMPRESSION_THRESHOLD and followup_total > max_total_seconds:
        scale = max_total_seconds / followup_total
        gaps = [0.0, *(gap * scale for gap in gaps[1:])]
    return tuple(gaps)
__all__ = [
    "COMPOSITION_PACING_VERSION",
    "DEFAULT_BURST_BEAT_CAP_SECONDS",
    "DEFAULT_BURST_BEAT_MIN_SECONDS",
    "DEFAULT_BURST_COMPRESSION_THRESHOLD",
    "DEFAULT_BURST_MAX_TOTAL_SECONDS",
    "burst_composition_schedule",
    "composition_seconds",
]
