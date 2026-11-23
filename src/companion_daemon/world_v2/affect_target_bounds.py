from __future__ import annotations
from typing import Literal, Mapping, Sequence
from pydantic import Field, model_validator
from .schema_core import FrozenModel
from .schemas import LedgerProjection
AffectDimension = Literal[
    "hurt",
    "anger",
    "sadness",
    "loneliness",
    "anxiety",
    "resentment",
    "guilt",
    "jealousy",
    "embarrassment",
    "boredom",
    "warmth",
    "joy",
    "relief",
    "curiosity",
]
AFFECT_DIMENSIONS: tuple[AffectDimension, ...] = (
    "anger",
    "anxiety",
    "boredom",
    "curiosity",
    "embarrassment",
    "guilt",
    "hurt",
    "jealousy",
    "joy",
    "loneliness",
    "relief",
    "resentment",
    "sadness",
    "warmth",
)
STANDARD_DECAY_OBJECT_REF = "policy:decay:standard"
STANDARD_DECAY_SCHEMA_VERSION = "affect-decay.1"
STANDARD_DECAY_HALF_LIFE_SECONDS = 3_600
STANDARD_DECAY_FLOOR_BP = 300
STANDARD_DECAY_DELAY_SECONDS = 120
SUSTAINED_DECAY_OBJECT_REF = "policy:decay:sustained"
SUSTAINED_DECAY_HALF_LIFE_SECONDS = 14_400
DEEP_DECAY_OBJECT_REF = "policy:decay:deep"
DEEP_DECAY_HALF_LIFE_SECONDS = 43_200
HEART_WORRY_AFFECT_DIMENSIONS: frozenset[AffectDimension] = frozenset(
    {"hurt", "resentment", "sadness", "loneliness", "guilt", "jealousy"}
)
ACUTE_RESET_AFFECT_DIMENSIONS: frozenset[AffectDimension] = frozenset(
    {"anger", "anxiety", "embarrassment", "boredom"}
)
POSITIVE_BUILDUP_AFFECT_DIMENSIONS: frozenset[AffectDimension] = frozenset(
    {"warmth", "joy", "relief", "curiosity"}
)
HEART_WORRY_SUSTAINED_THRESHOLD_BP = 5_500
HEART_WORRY_RUMINATION_FLOOR_BP = 4_200
DAY_SCALE_DECAY_MIN_HALF_LIFE_SECONDS = 86_400
DAY_SCALE_DECAY_DEFAULT_HALF_LIFE_SECONDS = 129_600
DAY_SCALE_DECAY_MAX_HALF_LIFE_SECONDS = 172_800
HYSTERESIS_GUARD_ENTER_BP = 4_500
HYSTERESIS_GUARD_EXIT_BP = 2_800
STANDARD_RESIDUE_OBJECT_REF = "policy:residue:standard"
STANDARD_RESIDUE_SCHEMA_VERSION = "affect-residue.1"
STANDARD_RESIDUE_BP = 500
def select_decay_object_ref(max_intensity_bp: int) -> str:
    if max_intensity_bp >= 4_200:
        return DEEP_DECAY_OBJECT_REF
    if max_intensity_bp >= 2_500:
        return SUSTAINED_DECAY_OBJECT_REF
    return STANDARD_DECAY_OBJECT_REF
def select_heart_worry_half_life_seconds(
    *,
    dimension: str,
    intensity_bp: int,
    unresolved_cause: bool = False,
    rumination_intensity: float = 0.0,
    base_half_life_seconds: int | None = None,
) -> int:
    """Select day-scale (24-48h) half-life for heavy sustained heart-worry affects (N10).

    Extends the existing 8-dim affect space (hurt/resentment/sadness/loneliness)
    without introducing any dual-track PAD state. Falls back to the standard
    1h/4h/12h ladder for ordinary or non-heart-worry states.
    """
    dim = str(dimension or "").strip().lower()
    if intensity_bp >= 4_200:
        ladder = DEEP_DECAY_HALF_LIFE_SECONDS
    elif intensity_bp >= 2_500:
        ladder = SUSTAINED_DECAY_HALF_LIFE_SECONDS
    else:
        ladder = STANDARD_DECAY_HALF_LIFE_SECONDS
    selected = ladder
    if dim in HEART_WORRY_AFFECT_DIMENSIONS:
        rum = max(0.0, float(rumination_intensity))
        if intensity_bp >= 7_200 or (
            intensity_bp >= HEART_WORRY_SUSTAINED_THRESHOLD_BP
            and unresolved_cause
            and rum >= 0.55
        ):
            selected = DAY_SCALE_DECAY_MAX_HALF_LIFE_SECONDS
        elif intensity_bp >= 6_200 or (
            intensity_bp >= HEART_WORRY_SUSTAINED_THRESHOLD_BP
            and (unresolved_cause or rum >= 0.45)
        ):
            selected = DAY_SCALE_DECAY_DEFAULT_HALF_LIFE_SECONDS
        elif intensity_bp >= HEART_WORRY_SUSTAINED_THRESHOLD_BP or (
            intensity_bp >= HEART_WORRY_RUMINATION_FLOOR_BP
            and (unresolved_cause or rum >= 0.45)
        ):
            selected = DAY_SCALE_DECAY_MIN_HALF_LIFE_SECONDS
    if base_half_life_seconds is not None and base_half_life_seconds > selected:
        return int(base_half_life_seconds)
    return selected
def select_decay_half_life(
    max_intensity_bp: int,
    *,
    dimension: str | None = None,
    unresolved_cause: bool = False,
    rumination_intensity: float = 0.0,
) -> int:
    if dimension is not None:
        return select_heart_worry_half_life_seconds(
            dimension=dimension,
            intensity_bp=max_intensity_bp,
            unresolved_cause=unresolved_cause,
            rumination_intensity=rumination_intensity,
        )
    if max_intensity_bp >= 4_200:
        return DEEP_DECAY_HALF_LIFE_SECONDS
    if max_intensity_bp >= 2_500:
        return SUSTAINED_DECAY_HALF_LIFE_SECONDS
    return STANDARD_DECAY_HALF_LIFE_SECONDS
class AffectTargetDimensionLowerBound(FrozenModel):
    dimension: AffectDimension
    baseline_bp: int = Field(ge=0, le=10_000)
    installed_decay_floor_bp: int = Field(ge=0, le=10_000)
    installed_residue_bp: int = Field(ge=0, le=10_000)
    minimum_target_intensity_bp: int = Field(ge=0, le=10_000)
    baseline_calibration_revision: int | None = Field(default=None, ge=0)
    baseline_policy_version: str | None = Field(default=None, min_length=1, max_length=128)
    baseline_basis_hash: str | None = Field(default=None, min_length=64, max_length=64)
    @model_validator(mode="after")
    def minimum_and_baseline_source_are_exact(self) -> "AffectTargetDimensionLowerBound":
        expected = max(
            self.baseline_bp,
            self.installed_decay_floor_bp,
            self.installed_residue_bp,
        )
        if self.minimum_target_intensity_bp != expected:
            raise ValueError("affect target minimum does not match its numeric bases")
        source = (
            self.baseline_calibration_revision,
            self.baseline_policy_version,
            self.baseline_basis_hash,
        )
        if any(value is None for value in source) and any(value is not None for value in source):
            raise ValueError("affect baseline source binding is partial")
        if self.baseline_bp and all(value is None for value in source):
            raise ValueError("a nonzero affect baseline requires its projection source binding")
        return self
class AffectTargetLowerBounds(FrozenModel):
    contract_version: Literal["affect-target-lower-bounds.1"] = (
        "affect-target-lower-bounds.1"
    )
    source_world_revision: int = Field(ge=0)
    source_deliberation_revision: int = Field(ge=0)
    source_ledger_sequence: int = Field(ge=0)
    bounds: tuple[AffectTargetDimensionLowerBound, ...] = Field(
        min_length=len(AFFECT_DIMENSIONS),
        max_length=len(AFFECT_DIMENSIONS),
    )
    @model_validator(mode="after")
    def covers_each_supported_dimension_once(self) -> "AffectTargetLowerBounds":
        dimensions = tuple(item.dimension for item in self.bounds)
        if len(dimensions) != len(set(dimensions)):
            raise ValueError("affect target lower bounds repeat a dimension")
        if set(dimensions) != set(AFFECT_DIMENSIONS):
            raise ValueError("affect target lower bounds must cover every supported dimension")
        return self
    def minimum_for(self, dimension: str) -> int:
        match = next((item for item in self.bounds if item.dimension == dimension), None)
        if match is None:
            raise ValueError(f"affect target bound is missing dimension={dimension}")
        return match.minimum_target_intensity_bp
class AffectTargetBelowMinimumError(ValueError):
    def __init__(self, *, dimension: str, selected: int, minimum: int) -> None:
        self.dimension = dimension
        self.selected = selected
        self.minimum = minimum
        super().__init__(
            "affect_target_below_pinned_minimum:"
            f"dimension={dimension}:selected={selected}:minimum={minimum}"
        )
def lower_bounds_from_projection(projection: LedgerProjection) -> AffectTargetLowerBounds:
    baselines = {item.dimension: item for item in projection.affect_baselines}
    bounds: list[AffectTargetDimensionLowerBound] = []
    for dimension in AFFECT_DIMENSIONS:
        baseline = baselines.get(dimension)
        baseline_bp = baseline.baseline_bp if baseline is not None else 0
        bounds.append(
            AffectTargetDimensionLowerBound(
                dimension=dimension,
                baseline_bp=baseline_bp,
                installed_decay_floor_bp=STANDARD_DECAY_FLOOR_BP,
                installed_residue_bp=STANDARD_RESIDUE_BP,
                minimum_target_intensity_bp=max(
                    baseline_bp,
                    STANDARD_DECAY_FLOOR_BP,
                    STANDARD_RESIDUE_BP,
                ),
                baseline_calibration_revision=(
                    baseline.calibration_revision if baseline is not None else None
                ),
                baseline_policy_version=(
                    baseline.policy_version if baseline is not None else None
                ),
                baseline_basis_hash=(
                    baseline.last_calibration_basis_hash if baseline is not None else None
                ),
            )
        )
    return AffectTargetLowerBounds(
        source_world_revision=projection.world_revision,
        source_deliberation_revision=projection.deliberation_revision,
        source_ledger_sequence=projection.ledger_sequence,
        bounds=tuple(bounds),
    )
def validate_model_authored_targets(
    components: Sequence[Mapping[str, object]],
    bounds: AffectTargetLowerBounds | None,
) -> None:
    if bounds is None:
        return
    for component in components:
        dimension = component.get("dimension")
        selected = component.get("target_intensity_bp")
        if not isinstance(dimension, str) or isinstance(selected, bool) or not isinstance(
            selected, int
        ):
            continue
        minimum = bounds.minimum_for(dimension)
        if selected < minimum:
            raise AffectTargetBelowMinimumError(
                dimension=dimension,
                selected=selected,
                minimum=minimum,
            )
__all__ = [
    "ACUTE_RESET_AFFECT_DIMENSIONS",
    "AFFECT_DIMENSIONS",
    "AffectDimension",
    "AffectTargetBelowMinimumError",
    "AffectTargetDimensionLowerBound",
    "AffectTargetLowerBounds",
    "DAY_SCALE_DECAY_DEFAULT_HALF_LIFE_SECONDS",
    "DAY_SCALE_DECAY_MAX_HALF_LIFE_SECONDS",
    "DAY_SCALE_DECAY_MIN_HALF_LIFE_SECONDS",
    "DEEP_DECAY_HALF_LIFE_SECONDS",
    "DEEP_DECAY_OBJECT_REF",
    "HEART_WORRY_AFFECT_DIMENSIONS",
    "HEART_WORRY_RUMINATION_FLOOR_BP",
    "HEART_WORRY_SUSTAINED_THRESHOLD_BP",
    "HYSTERESIS_GUARD_ENTER_BP",
    "HYSTERESIS_GUARD_EXIT_BP",
    "POSITIVE_BUILDUP_AFFECT_DIMENSIONS",
    "STANDARD_DECAY_DELAY_SECONDS",
    "STANDARD_DECAY_FLOOR_BP",
    "STANDARD_DECAY_HALF_LIFE_SECONDS",
    "STANDARD_DECAY_OBJECT_REF",
    "STANDARD_DECAY_SCHEMA_VERSION",
    "STANDARD_RESIDUE_BP",
    "STANDARD_RESIDUE_OBJECT_REF",
    "STANDARD_RESIDUE_SCHEMA_VERSION",
    "SUSTAINED_DECAY_HALF_LIFE_SECONDS",
    "SUSTAINED_DECAY_OBJECT_REF",
    "lower_bounds_from_projection",
    "select_decay_half_life",
    "select_decay_object_ref",
    "select_heart_worry_half_life_seconds",
    "validate_model_authored_targets",
]
