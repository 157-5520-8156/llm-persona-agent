from __future__ import annotations
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
from typing import Iterable
from zoneinfo import ZoneInfo
from .affect_target_bounds import (
    ACUTE_RESET_AFFECT_DIMENSIONS,
    DAY_SCALE_DECAY_MIN_HALF_LIFE_SECONDS,
    HEART_WORRY_AFFECT_DIMENSIONS,
    HEART_WORRY_SUSTAINED_THRESHOLD_BP,
    HYSTERESIS_GUARD_ENTER_BP,
    HYSTERESIS_GUARD_EXIT_BP,
    POSITIVE_BUILDUP_AFFECT_DIMENSIONS,
    select_heart_worry_half_life_seconds,
)
BP_SCALE = 10_000
Q48_ONE = 1 << 48
_FRACTION_BITS = 32
_MICROSECONDS_PER_SECOND = 1_000_000
_MICROSECONDS_PER_DAY = 86_400 * _MICROSECONDS_PER_SECOND
LATE_NIGHT_RUMINATION_START_HOUR = 23
LATE_NIGHT_RUMINATION_END_HOUR = 4
MAX_LIVING_REGULATION_BOOST_BP = 6_000
_NEGATIVE_AFFECT_DIMENSIONS = HEART_WORRY_AFFECT_DIMENSIONS | ACUTE_RESET_AFFECT_DIMENSIONS
ALGORITHM_VERSION = "affect-decay-exp2-q48-binary-rhe-v1"
FACTOR_TABLE_DIGEST = "6a3abe39937394f738dcd1563189086020127b7e1e7189868c84ae3f890ee49f"
_EXP2_NEG_BINARY_FACTORS_Q48 = (
    199_032_864_766_430,
    236_691_298_899_613,
    258_113_691_704_612,
    269_541_361_132_679,
    275_443_548_385_834,
    278_442_931_975_303,
    279_954_849_561_488,
    280_713_884_160_287,
    281_094_172_843_150,
    281_284_510_335_224,
    281_379_727_407_067,
    281_427_348_029_212,
    281_451_161_362_436,
    281_463_068_784_661,
    281_469_022_684_686,
    281_471_999_681_928,
    281_473_488_192_356,
    281_474_232_450_522,
    281_474_604_580_343,
    281_474_790_645_438,
    281_474_883_678_032,
    281_474_930_194_340,
    281_474_953_452_497,
    281_474_965_081_576,
    281_474_970_896_116,
    281_474_973_803_386,
    281_474_975_257_021,
    281_474_975_983_839,
    281_474_976_347_247,
    281_474_976_528_952,
    281_474_976_619_804,
    281_474_976_665_230,
)
if (
    hashlib.sha256(
        json.dumps(_EXP2_NEG_BINARY_FACTORS_Q48, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    != FACTOR_TABLE_DIGEST
):
    raise RuntimeError("affect decay factor table digest mismatch")
def _require_plain_int(name: str, value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{name} must be an int")
    return value
def _require_bp(name: str, value: object) -> int:
    integer = _require_plain_int(name, value)
    if not 0 <= integer <= BP_SCALE:
        raise ValueError(f"{name} must be between 0 and {BP_SCALE}")
    return integer
def _require_aware(name: str, value: object) -> datetime:
    if not isinstance(value, datetime):
        raise TypeError(f"{name} must be a datetime")
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{name} must be timezone-aware")
    return value
@dataclass(frozen=True, slots=True)
class DecayProfile:
    half_life_seconds: int
    floor_bp: int = 0
    delay_seconds: int = 0
    config_version: str = ALGORITHM_VERSION
    kind: str = "exponential_half_life"
    def __post_init__(self) -> None:
        half_life = _require_plain_int("half_life_seconds", self.half_life_seconds)
        if half_life <= 0:
            raise ValueError("half_life_seconds must be positive")
        _require_bp("floor_bp", self.floor_bp)
        delay = _require_plain_int("delay_seconds", self.delay_seconds)
        if delay < 0:
            raise ValueError("delay_seconds must be non-negative")
        if not isinstance(self.config_version, str) or not self.config_version.strip():
            raise ValueError("config_version must be a non-empty string")
        if self.kind != "exponential_half_life":
            raise ValueError("unsupported decay kind")
@dataclass(frozen=True, slots=True)
class DecayAnchor:
    intensity_bp: int
    anchored_at: datetime
    baseline_bp: int = 0
    residue_bp: int = 0
    decay_not_before: datetime | None = None
    def __post_init__(self) -> None:
        _require_bp("intensity_bp", self.intensity_bp)
        _require_bp("baseline_bp", self.baseline_bp)
        _require_bp("residue_bp", self.residue_bp)
        _require_aware("anchored_at", self.anchored_at)
        if self.decay_not_before is not None:
            _require_aware("decay_not_before", self.decay_not_before)
def _round_half_even(numerator: int, denominator: int) -> int:
    if numerator < 0 or denominator <= 0:
        raise ValueError("rounding operands must be non-negative with a positive denominator")
    quotient, remainder = divmod(numerator, denominator)
    doubled_remainder = remainder << 1
    if doubled_remainder > denominator or (doubled_remainder == denominator and quotient & 1):
        return quotient + 1
    return quotient
def _elapsed_microseconds(start: datetime, end: datetime) -> int:
    start = _require_aware("start", start)
    end = _require_aware("end", end)
    delta = end.astimezone(UTC) - start.astimezone(UTC)
    elapsed = (
        delta.days * _MICROSECONDS_PER_DAY
        + delta.seconds * _MICROSECONDS_PER_SECOND
        + delta.microseconds
    )
    if elapsed < 0:
        raise ValueError("materialization time cannot precede the anchor")
    return elapsed
def _fractional_half_life_factor_q48(fraction_q32: int) -> int:
    factor = Q48_ONE
    mask = 1 << (_FRACTION_BITS - 1)
    for binary_factor in _EXP2_NEG_BINARY_FACTORS_Q48:
        if fraction_q32 & mask:
            factor = _round_half_even(factor * binary_factor, Q48_ONE)
        mask >>= 1
    return factor
def decay_intensity_bp(anchor: DecayAnchor, profile: DecayProfile, at: datetime) -> int:
    _elapsed_microseconds(anchor.anchored_at, at)
    decay_start = anchor.decay_not_before or (
        anchor.anchored_at + timedelta(seconds=profile.delay_seconds)
    )
    decay_start = max(anchor.anchored_at, decay_start)
    elapsed_us = _elapsed_microseconds(decay_start, at) if at >= decay_start else 0
    target_bp = max(anchor.baseline_bp, anchor.residue_bp, profile.floor_bp)
    if anchor.intensity_bp < target_bp:
        raise ValueError("anchor intensity cannot be below its effective decay target")
    if elapsed_us <= 0 or anchor.intensity_bp == target_bp:
        return anchor.intensity_bp
    half_life_us = profile.half_life_seconds * _MICROSECONDS_PER_SECOND
    whole_half_lives, remainder_us = divmod(elapsed_us, half_life_us)
    gap_bp = anchor.intensity_bp - target_bp
    if whole_half_lives >= 15:
        return target_bp
    fraction_q32 = (remainder_us << _FRACTION_BITS) // half_life_us
    fractional_factor_q48 = _fractional_half_life_factor_q48(fraction_q32)
    denominator = Q48_ONE << whole_half_lives
    decayed_gap_bp = _round_half_even(gap_bp * fractional_factor_q48, denominator)
    return target_bp + decayed_gap_bp
@dataclass(frozen=True, slots=True)
class StateDependentDecayModulation:
    dimension: str
    base_half_life_seconds: int
    effective_half_life_seconds: int
    rate_multiplier_bp: int
    day_scale_heart_worry_applied: bool
    sleep_reset_applied: bool
    late_night_rumination_applied: bool
    living_regulation_boost_bp: int
    hysteresis_sticky: bool
def is_late_night_rumination_hour(
    at: datetime,
    *,
    local_timezone: str = "Asia/Shanghai",
) -> bool:
    """Return True during local late-night hours [23:00, 04:00) for state-dependent rumination."""
    aware = _require_aware("at", at)
    local_hour = aware.astimezone(ZoneInfo(local_timezone)).hour
    return local_hour >= LATE_NIGHT_RUMINATION_START_HOUR or local_hour < LATE_NIGHT_RUMINATION_END_HOUR
def compute_state_dependent_decay_modulation(
    *,
    dimension: str,
    intensity_bp: int,
    base_half_life_seconds: int,
    at: datetime,
    unresolved_cause: bool = False,
    rumination_intensity: float = 0.0,
    sleep_reset_completed: bool = False,
    living_regulation_boost_bp: int = 0,
    has_genuine_repair: bool = False,
    local_timezone: str = "Asia/Shanghai",
) -> StateDependentDecayModulation:
    """Compute replay-deterministic multi-scale & state-dependent decay modulation (N10).

    Strictly integer basis-point math feeding into Q48 fixed-point `decay_intensity_bp`:
    1. Day-scale heart-worry half-life (24-48h) for heavy sustained hurt/resentment/sadness/loneliness.
    2. Asymmetric downward hysteresis when negative affect has no genuine repair/regulation.
    3. Sleep-reset (faster acute irritability/anxiety clearing) vs. late-night awake rumination
       (23:00-04:00 local slower decay while unresolved affect/tension persists).
    4. Living emotion regulation (§11.8 soothing/social experiences) bounded attenuation boost.
    """
    _require_bp("intensity_bp", intensity_bp)
    base_hl = _require_plain_int("base_half_life_seconds", base_half_life_seconds)
    if base_hl <= 0:
        raise ValueError("base_half_life_seconds must be positive")
    _require_aware("at", at)
    dim = str(dimension or "").strip().lower()
    is_negative = dim in _NEGATIVE_AFFECT_DIMENSIONS
    is_heart_worry_dim = dim in HEART_WORRY_AFFECT_DIMENSIONS
    is_acute_dim = dim in ACUTE_RESET_AFFECT_DIMENSIONS
    working_hl = select_heart_worry_half_life_seconds(
        dimension=dim,
        intensity_bp=intensity_bp,
        unresolved_cause=unresolved_cause,
        rumination_intensity=rumination_intensity,
        base_half_life_seconds=base_hl,
    )
    day_scale_applied = is_heart_worry_dim and working_hl >= DAY_SCALE_DECAY_MIN_HALF_LIFE_SECONDS
    reg_boost = max(0, min(MAX_LIVING_REGULATION_BOOST_BP, _require_plain_int("living_regulation_boost_bp", living_regulation_boost_bp)))
    rate_bp = BP_SCALE
    hysteresis_sticky = False
    sleep_applied = False
    late_night_applied = False
    if is_negative:
        # Asymmetric downward stickiness without genuine repair or active regulation/sleep reset.
        if (
            intensity_bp >= HYSTERESIS_GUARD_EXIT_BP
            and not has_genuine_repair
            and not sleep_reset_completed
            and reg_boost == 0
        ):
            if is_heart_worry_dim:
                rate_bp = _round_half_even(rate_bp * 8_000, BP_SCALE)
                hysteresis_sticky = True
            elif is_acute_dim and unresolved_cause:
                rate_bp = _round_half_even(rate_bp * 9_000, BP_SCALE)
                hysteresis_sticky = True
        if sleep_reset_completed:
            sleep_applied = True
            if is_acute_dim:
                # Natural "睡一觉好多了" acute irritability/anxiety reset.
                rate_bp += 9_500
            elif is_heart_worry_dim:
                # Deep heart-worry softens slightly after sleep without magically vanishing.
                rate_bp += 2_000 if intensity_bp >= HEART_WORRY_SUSTAINED_THRESHOLD_BP else 3_500
        elif is_late_night_rumination_hour(at, local_timezone=local_timezone) and (
            intensity_bp >= 2_000 or unresolved_cause or rumination_intensity >= 0.35
        ):
            # Natural "深夜越想越清醒" rumination slowdown while awake between 23:00-04:00.
            rate_bp = _round_half_even(rate_bp * 6_000, BP_SCALE)
            late_night_applied = True
        if reg_boost > 0:
            rate_bp += reg_boost
        if has_genuine_repair:
            rate_bp += 6_000
    rate_bp = max(3_500, min(28_000, rate_bp))
    effective_hl = max(60, _round_half_even(working_hl * BP_SCALE, rate_bp))
    return StateDependentDecayModulation(
        dimension=dim,
        base_half_life_seconds=base_hl,
        effective_half_life_seconds=effective_hl,
        rate_multiplier_bp=rate_bp,
        day_scale_heart_worry_applied=day_scale_applied,
        sleep_reset_applied=sleep_applied,
        late_night_rumination_applied=late_night_applied,
        living_regulation_boost_bp=reg_boost if is_negative else 0,
        hysteresis_sticky=hysteresis_sticky,
    )
def modulated_decay_intensity_bp(
    anchor: DecayAnchor,
    profile: DecayProfile,
    at: datetime,
    *,
    modulation: StateDependentDecayModulation,
) -> int:
    """Evaluate state-dependent decay strictly via the Q48 fixed-point binary engine."""
    modulated_profile = DecayProfile(
        half_life_seconds=modulation.effective_half_life_seconds,
        floor_bp=profile.floor_bp,
        delay_seconds=profile.delay_seconds,
        config_version=profile.config_version,
        kind=profile.kind,
    )
    return decay_intensity_bp(anchor, modulated_profile, at)
def evaluate_hysteresis_guard_active(
    *,
    intensity_bp: int,
    previously_active: bool,
) -> bool:
    """Asymmetric Schmitt-trigger entry (>=4500bp) vs exit (<=2800bp) for guarded/heart-worry regime."""
    val = _require_bp("intensity_bp", intensity_bp)
    if previously_active:
        return val > HYSTERESIS_GUARD_EXIT_BP
    return val >= HYSTERESIS_GUARD_ENTER_BP
def apply_asymmetric_hysteresis_step_bp(
    *,
    dimension: str,
    current_bp: int,
    proposed_target_bp: int,
    baseline_bp: int = 0,
    floor_bp: int = 300,
    residue_bp: int = 500,
    has_genuine_repair: bool = False,
    living_regulation_boost_bp: int = 0,
    positive_micro_interactions: int = 0,
    allow_full_positive_rise: bool = False,
) -> int:
    """Replay-deterministic asymmetric hysteresis transition step in basis points (N10).

    - Negative/hurt affects: upward ease (full escalation + mild sensitization carry when
      already elevated) vs. damped downward relaxation (55% unassisted, 75% with living
      regulation, 100% with genuine repair).
    - Positive/warm affects: when ``allow_full_positive_rise=True`` (new proposal path),
      permits full symmetric upward rises without halving deltas > +2500 while preserving
      compounding across repeated micro-interactions; default ``False`` retains exact legacy
      replay behavior.
    """
    curr = _require_bp("current_bp", current_bp)
    prop = _require_bp("proposed_target_bp", proposed_target_bp)
    lower = max(
        _require_bp("baseline_bp", baseline_bp),
        _require_bp("floor_bp", floor_bp),
        _require_bp("residue_bp", residue_bp),
    )
    reg_boost = max(0, _require_plain_int("living_regulation_boost_bp", living_regulation_boost_bp))
    micro_n = max(0, _require_plain_int("positive_micro_interactions", positive_micro_interactions))
    dim = str(dimension or "").strip().lower()
    if prop == curr:
        return max(lower, curr)
    if dim in _NEGATIVE_AFFECT_DIMENSIONS:
        if prop > curr:
            delta = prop - curr
            sensitization = _round_half_even(delta * 1_000, BP_SCALE) if curr >= 2_500 else 0
            return min(BP_SCALE, max(lower, curr + delta + sensitization))
        drop = curr - prop
        if has_genuine_repair:
            accepted_drop = drop
        elif reg_boost >= 2_500:
            accepted_drop = _round_half_even(drop * 7_500, BP_SCALE)
        else:
            accepted_drop = _round_half_even(drop * 5_500, BP_SCALE)
        return max(lower, curr - accepted_drop)
    if dim in POSITIVE_BUILDUP_AFFECT_DIMENSIONS:
        if prop > curr:
            delta = prop - curr
            if micro_n <= 1:
                if not allow_full_positive_rise and delta > 2_500:
                    delta = 2_500 + _round_half_even(delta - 2_500, 2)
                return min(BP_SCALE, max(lower, curr + delta))
            # Repeated warm micro-interactions build steadily (up to +40% compounding across 5 interactions).
            compound_steps = min(4, micro_n - 1)
            compound_bonus = min(600, _round_half_even(delta * (compound_steps * 1_000), BP_SCALE))
            return min(BP_SCALE, max(lower, curr + delta + compound_bonus))
        drop = curr - prop
        accepted_drop = _round_half_even(drop * 7_500, BP_SCALE)
        return max(lower, curr - accepted_drop)
    return max(lower, min(BP_SCALE, prop))
__all__ = [
    "ALGORITHM_VERSION",
    "BP_SCALE",
    "Q48_ONE",
    "DecayAnchor",
    "DecayProfile",
    "FACTOR_TABLE_DIGEST",
    "LATE_NIGHT_RUMINATION_END_HOUR",
    "LATE_NIGHT_RUMINATION_START_HOUR",
    "MAX_LIVING_REGULATION_BOOST_BP",
    "StateDependentDecayModulation",
    "apply_asymmetric_hysteresis_step_bp",
    "compute_state_dependent_decay_modulation",
    "decay_intensity_bp",
    "evaluate_hysteresis_guard_active",
    "is_late_night_rumination_hour",
    "modulated_decay_intensity_bp",
]
