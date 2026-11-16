"""Open, source-bound drafts for model-authored life development.

The schema describes authority, evidence and executable shape.  It deliberately
contains no plot opening, event-kind catalogue, motive taxonomy or fixed
outcome prose.
"""

from __future__ import annotations

from .event_detail_contract import EventDetailCapability, EventDetailStep, validate_event_details

from datetime import date, datetime, time, timedelta
import hashlib
import json
import re
from typing import Literal, Protocol, cast
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, ValidationError, computed_field, field_validator, model_validator

from .appearance_state import VisibleAppearanceAttribute
from .chat_life_intent_contract import PlanResponseDraft
from .schema_core import FrozenModel, PrivacyClass
from .visible_physical_state import VisiblePhysicalCue
from .world_consequence_contract import WorldConsequenceV2
from .completed_activity_consequence import CompletedActivityConsequence
from .active_attempt_consequence import ActiveAttemptConsequence
from .schemas import (
    BiographicalCoordinateReplacement,
    DueWindow,
    DynamicLifeArcContextDescriptor,
    ProjectionCursor,
)


_NARRATIVE_TAG = re.compile(r"^narrative:[a-z0-9][a-z0-9._-]{0,63}$")
_LOCAL_NPC_REF_PATTERN = r"^local:npc:[a-z0-9][a-z0-9._-]{0,63}$"
_LOCAL_NPC_REF = re.compile(_LOCAL_NPC_REF_PATTERN)
_LOCAL_PLACE_REF_PATTERN = r"^local:place:[a-z0-9][a-z0-9._-]{0,63}$"
_LOCAL_PLACE_REF = re.compile(_LOCAL_PLACE_REF_PATTERN)
_LOCAL_WINDOW = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]):([0-5]\d)$")
LIFE_DEVELOPMENT_PRIVACY_ORDER = (
    "public",
    "shareable",
    "personal",
    "private",
    "withhold",
)
ORDINARY_LIFE_PHOTO_PRIVACY = ("public", "shareable", "personal", "private")
_PRIVACY_RANK = {
    value: rank for rank, value in enumerate(LIFE_DEVELOPMENT_PRIVACY_ORDER)
}


def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(
            value,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()


def _canonicalize_string_set(value: object) -> object:
    """Canonicalize model-authored reference sets without changing authority."""

    if isinstance(value, (list, tuple)) and all(isinstance(item, str) for item in value):
        return tuple(sorted(set(value)))
    return value


class LifeDevelopmentLocationCapability(FrozenModel):
    """One source-bound way in which a reviewed location may be used.

    Availability is executable authority, not a suggestion about whether the
    character should go there.  Multiple capabilities may name the same place
    (for example its reviewed public hours and one already accepted plan).
    """

    location_ref: str = Field(min_length=1, max_length=512)
    privacy_class: PrivacyClass
    availability_kind: Literal[
        "reviewed_schedule",
        "current_presence",
        "accepted_plan",
        "settled_place",
    ]
    timezone_name: str = Field(min_length=1, max_length=128)
    local_windows: tuple[str, ...] = ()
    weekdays: tuple[int, ...] = ()
    available_from: datetime | None = None
    available_to: datetime | None = None
    now_allowed: bool = True
    authority_refs: tuple[str, ...] = Field(min_length=1, max_length=8)
    identity_content_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=512,
        exclude_if=lambda value: value is None,
    )
    identity_summary: str | None = Field(
        default=None,
        min_length=1,
        max_length=1_000,
        exclude_if=lambda value: value is None,
    )
    identity_payload_hash: str | None = Field(
        default=None,
        pattern=r"^[0-9a-f]{64}$",
        exclude_if=lambda value: value is None,
    )
    narrative_tags: tuple[str, ...] = Field(
        default=(), max_length=16, exclude_if=lambda value: not value
    )

    @model_validator(mode="after")
    def availability_shape_is_closed(self) -> "LifeDevelopmentLocationCapability":
        try:
            ZoneInfo(self.timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("location capability timezone is unknown") from exc
        if self.availability_kind == "reviewed_schedule":
            if not self.local_windows or not self.weekdays:
                raise ValueError("reviewed location capability requires a local schedule")
            if self.available_from is not None or self.available_to is not None:
                raise ValueError("reviewed schedule cannot also declare an absolute interval")
            if self.weekdays != tuple(sorted(set(self.weekdays))) or any(
                value < 0 or value > 6 for value in self.weekdays
            ):
                raise ValueError("location weekdays must be unique Monday=0 values")
            for value in self.local_windows:
                if _LOCAL_WINDOW.fullmatch(value) is None:
                    raise ValueError("location local window must use HH:MM-HH:MM")
        elif self.availability_kind == "current_presence":
            if (
                self.local_windows
                or self.weekdays
                or self.available_from is None
                or self.available_to is None
                or self.available_to <= self.available_from
            ):
                raise ValueError("current presence requires one ordered, finite authority interval")
            if not self.now_allowed:
                raise ValueError("current presence must authorize the present")
        elif self.availability_kind == "accepted_plan":
            if (
                self.local_windows
                or self.weekdays
                or self.available_from is None
                or self.available_to is None
                or self.available_to <= self.available_from
            ):
                raise ValueError("accepted plan requires one ordered absolute interval")
            if self.now_allowed:
                raise ValueError("accepted plan authority is limited to its bound interval")
        else:
            if (
                self.local_windows
                or self.weekdays
                or self.available_from is None
                or self.available_to is not None
                or not self.now_allowed
            ):
                raise ValueError(
                    "settled place requires one open-ended attempt authority"
                )
        identity_values = (
            self.identity_content_ref,
            self.identity_summary,
            self.identity_payload_hash,
        )
        if any(item is None for item in identity_values) and any(
            item is not None for item in identity_values
        ):
            raise ValueError("location identity content binding must be complete")
        if self.identity_summary is not None and self.availability_kind != "settled_place":
            raise ValueError("only a settled place may expose model-visible identity content")
        if self.narrative_tags != tuple(sorted(set(self.narrative_tags))):
            raise ValueError("location narrative tags must be sorted and unique")
        if self.authority_refs != tuple(sorted(set(self.authority_refs))):
            raise ValueError("location capability authority refs must be sorted and unique")
        for value in (self.available_from, self.available_to):
            if value is not None and (value.tzinfo is None or value.utcoffset() is None):
                raise ValueError("location absolute interval must be timezone-aware")
        return self

    @computed_field
    @property
    def capability_ref(self) -> str:
        material: dict[str, object] = {
            "availability_kind": self.availability_kind,
            "available_from": (
                self.available_from.isoformat() if self.available_from is not None else None
            ),
            "available_to": (
                self.available_to.isoformat() if self.available_to is not None else None
            ),
            "authority_refs": self.authority_refs,
            "local_windows": self.local_windows,
            "location_ref": self.location_ref,
            "now_allowed": self.now_allowed,
            "privacy_class": self.privacy_class,
            "timezone_name": self.timezone_name,
            "weekdays": self.weekdays,
        }
        if self.identity_content_ref is not None:
            material["identity_content_ref"] = self.identity_content_ref
            material["identity_summary"] = self.identity_summary
            material["identity_payload_hash"] = self.identity_payload_hash
        if self.narrative_tags:
            material["narrative_tags"] = self.narrative_tags
        return "location-capability:" + _digest(material)

    def authorizes(self, *, timing_mode: str, window: DueWindow) -> bool:
        if self.availability_kind == "current_presence":
            return (
                timing_mode == "now"
                and self.available_from is not None
                and self.available_to is not None
                and window.opens_at >= self.available_from
                and window.closes_at <= self.available_to
            )
        if self.availability_kind == "accepted_plan":
            return (
                self.available_from is not None
                and self.available_to is not None
                and window.opens_at >= self.available_from
                and window.closes_at <= self.available_to
            )
        if self.availability_kind == "settled_place":
            return (
                self.available_from is not None
                and window.opens_at >= self.available_from
            )
        if timing_mode == "now" and not self.now_allowed:
            return False
        return _window_fits_local_schedule(
            window=window,
            timezone_name=self.timezone_name,
            local_windows=self.local_windows,
            weekdays=self.weekdays,
        )


class LifeDevelopmentBiographicalCoordinateCapability(FrozenModel):
    """One current coordinate identity exposed for conflict-safe replacement.

    It is not a menu of life directions.  It only lets an open model-authored
    consequence reuse the stable identity of state that already owns a tag
    namespace, so a later settlement can rebase instead of inventing a rival
    coordinate.
    """

    coordinate_ref: str = Field(pattern=r"^biography:[a-z][a-z0-9._-]{0,63}$")
    context_tags: tuple[str, ...] = Field(min_length=1, max_length=16)
    replaces_context_tag_prefixes: tuple[str, ...] = Field(default=(), max_length=8)
    privacy_class: PrivacyClass
    entity_revision: int = Field(ge=1)
    settlement_event_ref: str = Field(min_length=1)


class LifeDevelopmentNpcCapability(FrozenModel):
    """One stable, source-bound person available to the World Author.

    This carries identity facts, not a list of permitted plots or motives.
    """

    npc_ref: str = Field(pattern=r"^npc:")
    lifecycle_state: str = Field(min_length=1, max_length=64)
    identity_content_ref: str = Field(min_length=1, max_length=512)
    identity_summary: str = Field(min_length=1, max_length=4_000)
    identity_payload_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    authority_refs: tuple[str, ...] = Field(min_length=1, max_length=64)
    first_occurrence_ref: str | None = None
    shared_experience_refs: tuple[str, ...] = ()
    active_plan_refs: tuple[str, ...] = ()
    current_location_ref: str | None = None
    protagonist_closeness_bp: int | None = Field(default=None, ge=0, le=10_000)

    @model_validator(mode="after")
    def refs_are_canonical(self) -> "LifeDevelopmentNpcCapability":
        for values in (
            self.authority_refs,
            self.shared_experience_refs,
            self.active_plan_refs,
        ):
            if values != tuple(sorted(set(values))):
                raise ValueError("NPC capability refs must be sorted and unique")
        return self


class LifeDevelopmentNpcPrivacyFloor(FrozenModel):
    """Pinned NPC privacy, available even without an identity descriptor."""

    npc_ref: str = Field(pattern=r"^npc:")
    privacy_class: PrivacyClass


class LifeDevelopmentCapabilityManifest(FrozenModel):
    """Pinned-input capability facts, never a menu of story choices."""

    version: str = Field(min_length=1, max_length=128)
    owner_actor_ref: str = Field(
        default="legacy:unknown-owner",
        min_length=1,
        max_length=512,
    )
    pinned_cursor: ProjectionCursor
    anchor_refs: tuple[str, ...] = ()
    grounding_refs: tuple[str, ...] = ()
    location_capabilities: tuple[LifeDevelopmentLocationCapability, ...] = ()
    entity_refs: tuple[str, ...] = ()
    npc_capabilities: tuple[LifeDevelopmentNpcCapability, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    # None preserves the exact identity of historical manifests that did not
    # carry this authority. New compilers supply every offered NPC's floor.
    npc_privacy_floors: tuple[LifeDevelopmentNpcPrivacyFloor, ...] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    biographical_context_tags: tuple[str, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    biographical_coordinates: tuple[
        LifeDevelopmentBiographicalCoordinateCapability, ...
    ] = Field(default=(), exclude_if=lambda value: not value)
    active_aspiration_source_refs: tuple[str, ...] = Field(
        default=(), exclude_if=lambda value: not value
    )
    allow_external_observation_outcomes: bool = False
    # A missing marker is historical permission, never an implicit upgrade.
    outcome_contract: Literal["world-consequence.2"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # An absent marker retains the original execution reader set on replay.
    # Version 2 additionally reads an already-started day-opening intention.
    # Version 3 additionally follows the original role audit of a revised Plan.
    # Version 4 offers execution only to a selected attempt/detail task, not an
    # independent World opening; omitted/2/3 keep their original paid scope.
    execution_intention_sources_version: Literal["2", "3", "4"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # New requests use structural, source-bound material lookup. Absence is
    # retained only for the exact historical request compiler on recovery.
    # Version 3 also supplies readable pinned material for committed event refs.
    pinned_source_materials_version: Literal["2", "3"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # Absence retains historical identity; new proposals require model semantics,
    # never the old deterministic reference-existence verdict. Version 2 also
    # binds prose to its premise/settlement/detail-step publication time.
    semantic_source_review_version: Literal["1", "2"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # Omission preserves already-paid World Author requests. Fresh requests
    # pin the tighter now-timing wire and substantive course guidance.
    world_author_output_contract: Literal["2"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    # A separate request for the aftermath of one accepted attempt. Absence
    # retains historical manifest/request bytes and ordinary opportunity scope.
    completed_activity_consequence: CompletedActivityConsequence | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    active_attempt_consequence: ActiveAttemptConsequence | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    event_detail_capability: EventDetailCapability | None = Field(default=None, exclude_if=lambda value: value is None)
    max_future_days: int = Field(ge=1, le=366)
    max_window_minutes: int = Field(ge=5, le=7 * 24 * 60)

    @model_validator(mode="after")
    def refs_are_canonical(self) -> "LifeDevelopmentCapabilityManifest":
        completion = self.completed_activity_consequence
        active = self.active_attempt_consequence
        detail = self.event_detail_capability
        if detail is not None:
            if self.outcome_contract != "world-consequence.2" or completion is not None or detail.source_event_ref not in self.anchor_refs:
                raise ValueError("event details require a current source-bound World capability")
            if detail.source_kind == "activity_execution" and (active is None or any((
                detail.source_event_ref != active.execution_binding.source_event_ref,
                detail.source_payload_hash != active.execution_binding.source_payload_hash,
                detail.source_world_revision != active.execution_binding.source_world_revision,
                detail.entity_ref != active.execution_binding.plan_id,
                detail.entity_revision != active.active_plan_revision,
                detail.starts_at != active.execution_started_at,
                detail.privacy_class != active.execution_binding.privacy_class,
            ))):
                raise ValueError("prepared details changed the original active attempt")
            if detail.source_kind == "world_occurrence" and active is not None:
                raise ValueError("one event detail capability cannot combine unrelated sources")
        if active is not None and (
            completion is not None
            or self.outcome_contract != "world-consequence.2"
            or self.execution_intention_sources_version not in {"2", "3", "4"}
            or active.execution_binding.actor_ref != self.owner_actor_ref
            or not {active.clock_event_ref, active.execution_binding.source_event_ref}
            <= set(self.anchor_refs)
        ):
            raise ValueError("active attempt consequence requires exclusive exact attempt anchors")
        if completion is not None and (
            self.outcome_contract != "world-consequence.2"
            or self.execution_intention_sources_version not in {"2", "3", "4"}
            or completion.execution_binding.actor_ref != self.owner_actor_ref
            or not {completion.completion.event_ref, completion.execution_binding.source_event_ref}
            <= set(self.anchor_refs)
        ):
            raise ValueError("completed activity consequence requires its exact attempt anchors")
        if (
            self.execution_intention_sources_version is not None
            and self.outcome_contract != "world-consequence.2"
        ):
            raise ValueError("execution intention sources require world-consequence.2")
        for refs in (
            self.anchor_refs,
            self.grounding_refs,
            self.entity_refs,
            self.biographical_context_tags,
            self.active_aspiration_source_refs,
        ):
            if refs != tuple(sorted(set(refs))):
                raise ValueError("life development capability refs must be sorted and unique")
        if self.location_capabilities != tuple(
            sorted(
                set(self.location_capabilities),
                key=lambda item: (
                    item.location_ref,
                    item.availability_kind,
                    item.model_dump_json(),
                ),
            )
        ):
            raise ValueError("life development location capabilities must be sorted and unique")
        if self.biographical_coordinates != tuple(
            sorted(
                self.biographical_coordinates,
                key=lambda item: item.coordinate_ref,
            )
        ):
            raise ValueError("biographical coordinate capabilities must be sorted")
        refs = tuple(item.coordinate_ref for item in self.biographical_coordinates)
        if len(refs) != len(set(refs)):
            raise ValueError("biographical coordinate capability refs must be unique")
        if self.npc_capabilities != tuple(
            sorted(self.npc_capabilities, key=lambda item: item.npc_ref)
        ):
            raise ValueError("NPC capabilities must be sorted")
        npc_refs = tuple(item.npc_ref for item in self.npc_capabilities)
        if len(npc_refs) != len(set(npc_refs)):
            raise ValueError("NPC capability refs must be unique")
        if any(ref not in self.entity_refs for ref in npc_refs):
            raise ValueError("NPC capability must remain inside entity authority")
        if self.npc_privacy_floors is not None:
            floor_refs = tuple(item.npc_ref for item in self.npc_privacy_floors)
            offered_npcs = tuple(ref for ref in self.entity_refs if ref.startswith("npc:"))
            if floor_refs != offered_npcs:
                raise ValueError("NPC privacy floors must exactly cover the offered NPC refs")
        return self

    @property
    def location_refs(self) -> tuple[str, ...]:
        return tuple(sorted({item.location_ref for item in self.location_capabilities}))

    @property
    def manifest_hash(self) -> str:
        material = self.model_dump(mode="json")
        if self.owner_actor_ref == "legacy:unknown-owner":
            # `.1` manifests were committed before subject authority became
            # explicit.  The decoded sentinel is not part of those immutable
            # bytes and therefore must not alter their historical identity.
            material.pop("owner_actor_ref", None)
        return _digest(material)


class LifeDevelopmentCapabilityManifestCompiler(Protocol):
    def compile(
        self,
        *,
        projection: object,
        wake: object,
        capsule: object,
    ) -> LifeDevelopmentCapabilityManifest: ...


class LifeDevelopmentClaimDeclaration(FrozenModel):
    claim_id: str = Field(pattern=r"^local:claim:[a-z0-9][a-z0-9._-]{0,63}$")
    summary: str = Field(min_length=1, max_length=2_000)
    scope: Literal["existing_world", "novel_world_generation"]
    subject_scope: Literal[
        "world_environment",
        "existing_entity",
        "provisional_entity",
        "user_or_shared_history",
        "character_completed_experience",
        "authorized_attempt_result",
    ]
    source_refs: tuple[str, ...] = Field(default=(), max_length=16)

    @field_validator("source_refs", mode="before")
    @classmethod
    def canonicalize_source_refs(cls, value: object) -> object:
        return _canonicalize_string_set(value)

    @model_validator(mode="after")
    def source_shape_matches_scope(self) -> "LifeDevelopmentClaimDeclaration":
        if self.source_refs != tuple(sorted(set(self.source_refs))):
            raise ValueError("claim source refs must be sorted and unique")
        if self.scope == "existing_world" and not self.source_refs:
            raise ValueError("existing-world claim requires pinned source refs")
        if self.scope == "novel_world_generation":
            if self.source_refs:
                raise ValueError("novel-world claim cannot borrow existing source refs")
            if self.subject_scope not in {
                "world_environment",
                "provisional_entity",
                "authorized_attempt_result",
            }:
                raise ValueError(
                    "novel-world claim cannot assert user/shared history or completed experience"
                )
        return self


class ProvisionalNpcDraft(FrozenModel):
    local_ref: str = Field(
        min_length=1,
        max_length=80,
        pattern=_LOCAL_NPC_REF_PATTERN,
    )
    summary: str = Field(min_length=1, max_length=1_000)
    narrative_tags: tuple[str, ...] = Field(default=(), max_length=16)
    privacy_class: PrivacyClass

    @field_validator("narrative_tags", mode="before")
    @classmethod
    def canonicalize_narrative_tags(cls, value: object) -> object:
        return _canonicalize_string_set(value)

    @model_validator(mode="after")
    def is_local_and_open_ended(self) -> "ProvisionalNpcDraft":
        if _LOCAL_NPC_REF.fullmatch(self.local_ref) is None:
            raise ValueError("provisional NPC ref must use local:npc:<token>")
        if self.narrative_tags != tuple(sorted(set(self.narrative_tags))) or any(
            _NARRATIVE_TAG.fullmatch(item) is None for item in self.narrative_tags
        ):
            raise ValueError("provisional NPC tags must be canonical narrative:* refs")
        return self


class ProvisionalPlaceDraft(FrozenModel):
    """A model-authored place identity that becomes reusable only if settled.

    This is not a destination catalogue or proof that the character visited.
    The surrounding outcome supplies that meaning; settlement merely gives the
    described place a stable identity and attempt-only future capability.
    """

    local_ref: str = Field(
        min_length=1,
        max_length=88,
        pattern=_LOCAL_PLACE_REF_PATTERN,
    )
    summary: str = Field(min_length=1, max_length=1_000)
    narrative_tags: tuple[str, ...] = Field(default=(), max_length=16)
    timezone_name: str = Field(min_length=1, max_length=128)
    privacy_class: PrivacyClass

    @field_validator("narrative_tags", mode="before")
    @classmethod
    def canonicalize_narrative_tags(cls, value: object) -> object:
        return _canonicalize_string_set(value)

    @model_validator(mode="after")
    def is_local_and_open_ended(self) -> "ProvisionalPlaceDraft":
        if _LOCAL_PLACE_REF.fullmatch(self.local_ref) is None:
            raise ValueError("provisional place ref must use local:place:<token>")
        if self.narrative_tags != tuple(sorted(set(self.narrative_tags))) or any(
            _NARRATIVE_TAG.fullmatch(item) is None for item in self.narrative_tags
        ):
            raise ValueError("provisional place tags must be canonical narrative:* refs")
        try:
            ZoneInfo(self.timezone_name)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("provisional place timezone is unknown") from exc
        return self



class LifeDevelopmentVisualLocationDraft(FrozenModel):
    """Claim-bound visible coordinates, not a request to create a picture."""

    location_ref: str = Field(min_length=1, max_length=512)
    kind: str | None = Field(default=None, min_length=1, max_length=128)
    country: str | None = Field(default=None, min_length=1, max_length=128)
    region: str | None = Field(default=None, min_length=1, max_length=128)
    city: str | None = Field(default=None, min_length=1, max_length=128)
    publicness: str | None = Field(default=None, min_length=1, max_length=64)
    mirror_available: bool | None = None


class LifeDevelopmentVisualEnvironmentDraft(FrozenModel):
    light: str | None = Field(default=None, min_length=1, max_length=480)
    weather: str | None = Field(default=None, min_length=1, max_length=480)
    structure: str | None = Field(default=None, min_length=1, max_length=480)
    region: str | None = Field(default=None, min_length=1, max_length=128)

    @model_validator(mode="after")
    def has_visible_environment(self) -> "LifeDevelopmentVisualEnvironmentDraft":
        if not any((self.light, self.weather, self.structure, self.region)):
            raise ValueError("life-development visual environment cannot be empty")
        return self


class LifeDevelopmentVisualObjectDraft(FrozenModel):
    local_ref: str = Field(pattern=r"^local:object:[a-z0-9][a-z0-9._-]{0,63}$")
    kind: str = Field(min_length=1, max_length=128)
    description: str = Field(min_length=1, max_length=1_000)
    visibility: PrivacyClass | None = Field(
        default=None, exclude_if=lambda value: value is None
    )


class LifeDevelopmentVisualEvidenceDraft(FrozenModel):
    """Optional visual facts authored with one outcome in the same model call.

    ``claim_refs`` binds every field to claims already used by that outcome.
    Absence means the World Author supplied no safe visual interpretation;
    downstream code must not infer one from prose.
    """

    claim_refs: tuple[str, ...] = Field(min_length=1, max_length=16)
    activity_description: str | None = Field(default=None, min_length=1, max_length=1_000)
    location: LifeDevelopmentVisualLocationDraft | None = None
    environment: LifeDevelopmentVisualEnvironmentDraft | None = None
    objects: tuple[LifeDevelopmentVisualObjectDraft, ...] = Field(default=(), max_length=16)
    appearance_attributes: tuple[VisibleAppearanceAttribute, ...] = Field(
        default=(), max_length=12, exclude_if=lambda value: not value
    )
    visible_physical_cues: tuple[VisiblePhysicalCue, ...] = Field(
        default=(), max_length=8, exclude_if=lambda value: not value
    )

    @field_validator("claim_refs", mode="before")
    @classmethod
    def canonicalize_claim_refs(cls, value: object) -> object:
        return _canonicalize_string_set(value)

    @model_validator(mode="after")
    def is_claim_closed_and_concrete(self) -> "LifeDevelopmentVisualEvidenceDraft":
        if self.claim_refs != tuple(sorted(set(self.claim_refs))):
            raise ValueError("life-development visual claim refs must be sorted and unique")
        if not any(
            (
                self.activity_description,
                self.location,
                self.environment,
                self.objects,
                self.appearance_attributes,
                self.visible_physical_cues,
            )
        ):
            raise ValueError("life-development visual evidence cannot be empty")
        refs = tuple(item.local_ref for item in self.objects)
        if len(refs) != len(set(refs)):
            raise ValueError("life-development visual object refs must be unique")
        cue_ids = tuple(item.cue_id for item in self.visible_physical_cues)
        if len(cue_ids) != len(set(cue_ids)):
            raise ValueError("life-development visible physical cue ids must be unique")
        return self


class ObjectiveBiographicalTransitionDraft(FrozenModel):
    """An objective coordinate consequence belonging to one candidate result.

    The fields are open-ended. World Author may describe only a state made true
    by that exact candidate branch; it cannot use this slot for a motive, plan,
    or desired future.
    """

    coordinate_ref: str = Field(pattern=r"^biography:[a-z][a-z0-9._-]{0,63}$")
    summary: str = Field(min_length=1, max_length=12_000)
    context_tags: tuple[str, ...] = Field(min_length=1, max_length=16)
    replaces_context_tag_prefixes: tuple[str, ...] = Field(default=(), max_length=8)
    privacy_class: PrivacyClass = "personal"

    @field_validator(
        "context_tags", "replaces_context_tag_prefixes", mode="before"
    )
    @classmethod
    def canonicalize_coordinates(cls, value: object) -> object:
        return _canonicalize_string_set(value)

    @model_validator(mode="after")
    def objective_coordinate_is_structurally_closed(
        self,
    ) -> "ObjectiveBiographicalTransitionDraft":
        if (
            self.coordinate_ref.startswith("biography:direction.")
            or any(item.startswith("direction.") for item in self.context_tags)
            or any(
                item.startswith("direction.")
                for item in self.replaces_context_tag_prefixes
            )
        ):
            raise ValueError(
                "objective transition cannot author the character direction namespace"
            )
        BiographicalCoordinateReplacement.create(
            coordinate_ref=self.coordinate_ref,
            summary=self.summary,
            context_tags=self.context_tags,
            replaces_context_tag_prefixes=self.replaces_context_tag_prefixes,
            privacy_class=self.privacy_class,
        )
        return self


class DynamicLifeDirectionDraft(FrozenModel):
    summary: str = Field(min_length=1, max_length=12_000)
    context_tags: tuple[str, ...] = Field(min_length=1, max_length=16)
    supersedes_context_tag_prefixes: tuple[str, ...] = Field(default=(), max_length=8)
    narrative_tags: tuple[str, ...] = Field(default=(), max_length=16)
    duration_days: int | None = Field(default=None, ge=1, le=730)
    privacy_class: PrivacyClass = "personal"

    @field_validator(
        "context_tags",
        "supersedes_context_tag_prefixes",
        "narrative_tags",
        mode="before",
    )
    @classmethod
    def canonicalize_coordinates(cls, value: object) -> object:
        return _canonicalize_string_set(value)

    @model_validator(mode="after")
    def event_impact_is_structurally_closed(self) -> "DynamicLifeDirectionDraft":
        if (
            any(item.startswith("direction.") for item in self.context_tags)
            or any(
                item.startswith("direction.")
                for item in self.supersedes_context_tag_prefixes
            )
        ):
            raise ValueError(
                "dynamic life direction cannot author the character direction namespace"
            )
        DynamicLifeArcContextDescriptor.create(
            summary_content_ref="content:validate:dynamic-life-direction",
            summary_payload_hash="0" * 64,
            narrative_tags=self.narrative_tags,
            duration_days=self.duration_days,
            privacy_class=self.privacy_class,
            context_tags=self.context_tags,
            supersedes_context_tag_prefixes=self.supersedes_context_tag_prefixes,
        )
        return self


class LifeDevelopmentOutcomeDraft(FrozenModel):
    """An environmental consequence, with a separate frozen historical shape.

    New candidates use ``world_consequence``. Its objective execution result
    needs execution evidence already in the author's pinned request; it cannot
    supply a new character action or response. ``text`` is retained solely to
    decode old audits, whose missing protocol never grants the new authority.
    """

    experienced_by_ref: str = Field(min_length=1, max_length=512)
    text: str | None = Field(
        default=None, min_length=1, max_length=12_000, exclude_if=lambda value: value is None
    )
    world_consequence: WorldConsequenceV2 | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    user_channel_completion: Literal["none"] = "none"
    privacy_class: PrivacyClass
    relative_plausibility_weight: int = Field(ge=1, le=1_000_000)
    claim_refs: tuple[str, ...] = Field(min_length=1, max_length=16)
    provisional_npcs: tuple[ProvisionalNpcDraft, ...] = Field(default=(), max_length=4)
    provisional_places: tuple[ProvisionalPlaceDraft, ...] = Field(default=(), max_length=4)
    objective_biographical_transition: "ObjectiveBiographicalTransitionDraft | None" = None
    dynamic_life_direction: DynamicLifeDirectionDraft | None = None
    visual_evidence: LifeDevelopmentVisualEvidenceDraft | None = None

    @field_validator("claim_refs", mode="before")
    @classmethod
    def canonicalize_claim_refs(cls, value: object) -> object:
        return _canonicalize_string_set(value)

    @model_validator(mode="after")
    def local_refs_are_unique(self) -> "LifeDevelopmentOutcomeDraft":
        if (self.text is None) == (self.world_consequence is None):
            raise ValueError("outcome must use exactly one historical text or world consequence")
        if self.claim_refs != tuple(sorted(set(self.claim_refs))):
            raise ValueError("outcome claim refs must be sorted and unique")
        refs = tuple(item.local_ref for item in self.provisional_npcs)
        if len(refs) != len(set(refs)):
            raise ValueError("outcome provisional NPC refs must be unique")
        place_refs = tuple(item.local_ref for item in self.provisional_places)
        if len(place_refs) != len(set(place_refs)):
            raise ValueError("outcome provisional place refs must be unique")
        if any(
            _PRIVACY_RANK[item.privacy_class] < _PRIVACY_RANK[self.privacy_class]
            for item in (*self.provisional_npcs, *self.provisional_places)
        ) or (
            self.objective_biographical_transition is not None
            and _PRIVACY_RANK[
                self.objective_biographical_transition.privacy_class
            ]
            < _PRIVACY_RANK[self.privacy_class]
        ) or (
            self.dynamic_life_direction is not None
            and _PRIVACY_RANK[self.dynamic_life_direction.privacy_class]
            < _PRIVACY_RANK[self.privacy_class]
        ):
            raise ValueError("outcome effect cannot weaken outcome privacy")
        if self.visual_evidence is not None:
            if not set(self.visual_evidence.claim_refs) <= set(self.claim_refs):
                raise ValueError("outcome visual evidence must close over outcome claim refs")
            if self.privacy_class not in ORDINARY_LIFE_PHOTO_PRIVACY:
                raise ValueError(
                    "recipient-unbound life-development visual evidence must be ordinary life privacy, not withhold"
                )
        return self

    @property
    def prose_fields(self) -> dict[str, str]:
        """Exact paths for the existing source review; no synthesized narrative."""
        if self.world_consequence is None:
            assert self.text is not None
            return {"text": self.text}
        result = {"world_consequence.environment_text": self.world_consequence.environment_text}
        attempt = self.world_consequence.authorized_attempt_result
        if attempt is not None:
            result["world_consequence.authorized_attempt_result.text"] = attempt.text
        return result

    @property
    def content_text(self) -> str:
        """Store new material structurally so readers cannot merge its authors."""
        if self.world_consequence is None:
            assert self.text is not None
            return self.text
        return json.dumps(
            self.world_consequence.model_dump(mode="json"),
            ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        )


class LifeDevelopmentTimingDraft(FrozenModel):
    mode: Literal["now", "later"]
    duration_minutes: int | None = Field(default=None, ge=5)
    opens_at: datetime | None = None
    closes_at: datetime | None = None

    @model_validator(mode="after")
    def timing_shape_is_closed(self) -> "LifeDevelopmentTimingDraft":
        if self.mode == "now":
            if self.duration_minutes is None or any(
                value is not None for value in (self.opens_at, self.closes_at)
            ):
                raise ValueError("now timing requires only duration_minutes")
        elif (
            self.duration_minutes is not None
            or self.opens_at is None
            or self.closes_at is None
            or self.closes_at <= self.opens_at
        ):
            raise ValueError("later timing requires a valid opens_at/closes_at window")
        return self

    def resolve(
        self,
        *,
        logical_time: datetime,
        manifest: LifeDevelopmentCapabilityManifest,
    ) -> DueWindow:
        if self.mode == "now":
            assert self.duration_minutes is not None
            if self.duration_minutes > manifest.max_window_minutes:
                raise LifeDevelopmentDraftError(
                    "window_too_long",
                    "duration_minutes exceeds capability max_window_minutes",
                )
            return DueWindow(
                opens_at=logical_time,
                closes_at=logical_time + timedelta(minutes=self.duration_minutes),
            )
        assert self.opens_at is not None and self.closes_at is not None
        if self.opens_at < logical_time:
            raise LifeDevelopmentDraftError(
                "window_in_past",
                "later opens_at precedes pinned Logical Time",
                violations=(
                    {
                        "path": "timing.opens_at",
                        "message": (
                            "later opens_at must be at or after pinned logical time"
                        ),
                        "type": "window_in_past",
                    },
                ),
                failure_context={
                    "pinned_logical_time": logical_time.isoformat(),
                    "selected_opens_at": self.opens_at.isoformat(),
                    "selected_closes_at": self.closes_at.isoformat(),
                },
            )
        if self.closes_at - self.opens_at > timedelta(minutes=manifest.max_window_minutes):
            raise LifeDevelopmentDraftError(
                "window_too_long",
                "later window exceeds capability max_window_minutes",
            )
        if self.opens_at > logical_time + timedelta(days=manifest.max_future_days):
            raise LifeDevelopmentDraftError(
                "window_too_far", "later opens_at exceeds capability future horizon"
            )
        return DueWindow(opens_at=self.opens_at, closes_at=self.closes_at)


class LifeDevelopmentPossibilityDraft(FrozenModel):
    decision: Literal["propose"]
    authored_subject_ref: str = Field(min_length=1, max_length=512)
    causal_authority: Literal["world_contingency", "character_choice"]
    outcome_resolution_authority: Literal[
        "character_choice",
        "world_contingency",
        "external_observation",
    ]
    premise_scope: Literal["external_opportunity"]
    premise: str = Field(min_length=1, max_length=12_000)
    premise_claim_refs: tuple[str, ...] = Field(min_length=1, max_length=16)
    claim_declarations: tuple[LifeDevelopmentClaimDeclaration, ...] = Field(
        min_length=1,
        max_length=24,
    )
    timing: LifeDevelopmentTimingDraft
    anchor_refs: tuple[str, ...] = Field(min_length=1, max_length=16)
    location_ref: str | None = Field(default=None, min_length=1, max_length=512)
    location_capability_ref: str | None = Field(
        default=None,
        pattern=r"^location-capability:[0-9a-f]{64}$",
    )
    entity_refs: tuple[str, ...] = Field(default=(), max_length=8)
    privacy_class: PrivacyClass
    outcomes: tuple[LifeDevelopmentOutcomeDraft, ...] = Field(min_length=2, max_length=4)
    event_details: tuple[EventDetailStep, ...] = Field(default=(), max_length=12, exclude_if=lambda value: not value)

    @field_validator(
        "anchor_refs",
        "entity_refs",
        "premise_claim_refs",
        mode="before",
    )
    @classmethod
    def canonicalize_reference_sets(cls, value: object) -> object:
        return _canonicalize_string_set(value)

    @model_validator(mode="after")
    def refs_are_canonical(self) -> "LifeDevelopmentPossibilityDraft":
        if any(
            outcome.experienced_by_ref != self.authored_subject_ref for outcome in self.outcomes
        ):
            raise ValueError("every life-development outcome must bind the authored subject")
        for refs in (
            self.anchor_refs,
            self.entity_refs,
            self.premise_claim_refs,
        ):
            if refs != tuple(sorted(set(refs))):
                raise ValueError("life development proposal refs must be sorted and unique")
        declaration_refs = tuple(item.claim_id for item in self.claim_declarations)
        if len(declaration_refs) != len(set(declaration_refs)):
            raise ValueError("claim declaration ids must be unique")
        used = {
            *self.premise_claim_refs,
            *(ref for outcome in self.outcomes for ref in outcome.claim_refs),
            *(ref for step in self.event_details for ref in step.claim_refs),
        }
        if used != set(declaration_refs):
            raise ValueError("premise and outcomes must exactly close over claim declarations")
        attempt_claims = {c.claim_id for c in self.claim_declarations if c.subject_scope == "authorized_attempt_result"}
        if attempt_claims:
            if (self.causal_authority != "world_contingency" or self.timing.mode != "now"
                    or attempt_claims.intersection(self.premise_claim_refs)):
                raise ValueError("attempt-result claims belong only to current bounded result branches")
            for claim in self.claim_declarations:
                if claim.claim_id in attempt_claims and claim.scope != "novel_world_generation":
                    raise ValueError("attempt-result declaration is creation authority, not prior proof")
            for outcome in self.outcomes:
                if attempt_claims.intersection(outcome.claim_refs) and (
                    outcome.world_consequence is None or outcome.world_consequence.authorized_attempt_result is None
                ):
                    raise ValueError("attempt-result claim requires its exact execution binding")
        if (self.location_ref is None) != (self.location_capability_ref is None):
            raise ValueError("location_ref and location_capability_ref must be supplied together")
        for outcome in self.outcomes:
            visual = outcome.visual_evidence
            if (
                self.location_ref is not None
                and outcome.privacy_class in ORDINARY_LIFE_PHOTO_PRIVACY
                and visual is None
            ):
                raise ValueError(
                    "location-bound ordinary-privacy outcomes must carry visual_evidence"
                )
            if (
                visual is not None
                and visual.location is not None
                and visual.location.location_ref != self.location_ref
            ):
                raise ValueError(
                    "outcome visual location must equal the authorized proposal location"
                )
        if any(
            _PRIVACY_RANK[item.privacy_class] < _PRIVACY_RANK[self.privacy_class]
            for item in self.outcomes
        ):
            raise ValueError("outcome privacy cannot weaken occurrence privacy")
        if (
            self.causal_authority == "world_contingency"
            and self.outcome_resolution_authority == "character_choice"
        ):
            raise ValueError("external contingency outcomes cannot be selected by the character")
        return self


class LifeDevelopmentNoOpDraft(FrozenModel):
    decision: Literal["no_op"]


LifeDevelopmentWorldDraft = LifeDevelopmentNoOpDraft | LifeDevelopmentPossibilityDraft


class CharacterChoiceNoOpDraft(FrozenModel):
    decision: Literal["no_op"]
    plan_response: PlanResponseDraft | None = Field(default=None,exclude_if=lambda v:v is None)


CHARACTER_CHOICE_CONTRACT = "character-interior-life-development-choice.2"
LEGACY_CHARACTER_CHOICE_CONTRACT = "character-interior-life-development-choice.1"
CHARACTER_CHOICE_AUTHORITY_CONTRACT = "life-development-character-choice-authority.2"


class LegacyCharacterChoiceAcceptDraft(FrozenModel):
    """Frozen v1 completion, readable only for an already-audited decision."""

    decision: Literal["accept"]
    intention_summary: str = Field(min_length=1, max_length=4_000)
    importance_bp: int = Field(ge=0, le=10_000)
    opens_at: datetime | None = None
    closes_at: datetime | None = None
    participant_refs: tuple[str, ...] = Field(default=(), max_length=8)
    crystallized_aspiration_source_ref: str | None = Field(
        default=None,
        min_length=1,
        max_length=512,
        description=(
            "Exact planted_event_ref of an active pinned aspiration when this "
            "accepted Plan concretizes it; null when it does not."
        ),
    )

    @model_validator(mode="after")
    def optional_window_is_complete(self) -> "LegacyCharacterChoiceAcceptDraft":
        if (self.opens_at is None) != (self.closes_at is None):
            raise ValueError("Character choice timing override must be complete")
        if (
            self.opens_at is not None
            and self.closes_at is not None
            and self.closes_at <= self.opens_at
        ):
            raise ValueError("Character choice timing override must be ordered")
        if self.participant_refs != tuple(sorted(set(self.participant_refs))):
            raise ValueError("Character choice participants must be sorted and unique")
        return self


class CharacterChoiceAcceptDraft(LegacyCharacterChoiceAcceptDraft):
    """Current role-owned schedule; an opportunity window is only availability."""

    opens_at: datetime = Field(
        description="Your own planned start within the offered availability window; required."
    )
    closes_at: datetime = Field(
        description=(
            "Your own planned end, strictly after your start and within availability. "
            "Choose how long you intend to spend; availability is not your duration."
        )
    )


CharacterChoiceDraft = CharacterChoiceNoOpDraft | CharacterChoiceAcceptDraft


class LifeDevelopmentDraftError(ValueError):
    def __init__(
        self,
        code: str,
        detail: str,
        *,
        violations: tuple[dict[str, str], ...] = (),
        failure_context: dict[str, object] | None = None,
    ) -> None:
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail
        self.violations = violations
        self.failure_context = dict(failure_context or {})


def _normalized_claim_id(value: object) -> str:
    if not isinstance(value, str) or not value:
        value = "anonymous"
    if value.startswith("local:claim:"):
        suffix = value[len("local:claim:"):]
        if suffix and suffix[0] in "abcdefghijklmnopqrstuvwxyz0123456789" and all(
            character in "abcdefghijklmnopqrstuvwxyz0123456789._-" for character in suffix
        ):
            return value
    suffix = value[len("claim:"):] if value.startswith("claim:") else value
    cleaned = "".join(
        character
        if character in "abcdefghijklmnopqrstuvwxyz0123456789._-"
        else "-"
        for character in suffix.lower()
    ).strip("-")
    if not cleaned:
        cleaned = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
    if cleaned[0] not in "abcdefghijklmnopqrstuvwxyz0123456789":
        cleaned = "claim" + cleaned
    return "local:claim:" + cleaned[:64]


def _normalized_object_ref(value: object) -> str:
    if not isinstance(value, str) or not value:
        value = "anonymous"
    if value.startswith("local:object:"):
        suffix = value[len("local:object:"):]
        if suffix and suffix[0] in "abcdefghijklmnopqrstuvwxyz0123456789" and all(
            character in "abcdefghijklmnopqrstuvwxyz0123456789._-" for character in suffix
        ):
            return value[:len("local:object:") + 64]
    for prefix in ("local:object:", "object:", "local:"):
        if value.startswith(prefix):
            suffix = value[len(prefix):]
            break
    else:
        suffix = value
    cleaned = "".join(
        character
        if character in "abcdefghijklmnopqrstuvwxyz0123456789._-"
        else "-"
        for character in suffix.lower()
    ).strip("-")
    if not cleaned:
        cleaned = hashlib.sha256(value.encode("utf-8")).hexdigest()[:16]
    if cleaned[0] not in "abcdefghijklmnopqrstuvwxyz0123456789":
        cleaned = "obj" + cleaned
    return "local:object:" + cleaned[:64]


def _normalize_visual_object_identifiers(decoded: dict[str, object]) -> dict[str, object]:
    outcomes = decoded.get("outcomes")
    if not isinstance(outcomes, list) or not outcomes:
        return decoded
    changed = False
    rebuilt: list[object] = []
    for outcome in outcomes:
        if not isinstance(outcome, dict):
            rebuilt.append(outcome)
            continue
        visual = outcome.get("visual_evidence")
        if not isinstance(visual, dict):
            rebuilt.append(outcome)
            continue
        objects = visual.get("objects")
        if not isinstance(objects, list) or not objects:
            rebuilt.append(outcome)
            continue
        used: set[str] = set()
        new_objects: list[object] = []
        objects_changed = False
        for obj in objects:
            if not isinstance(obj, dict) or not isinstance(obj.get("local_ref"), str):
                new_objects.append(obj)
                continue
            original = obj["local_ref"]
            candidate = _normalized_object_ref(original)
            if candidate in used and candidate != original:
                suffix = 1
                base = candidate[:len("local:object:") + 58]
                while candidate in used:
                    candidate = f"{base}-{suffix}"
                    suffix += 1
            used.add(candidate)
            if candidate != original:
                objects_changed = True
                new_objects.append({**obj, "local_ref": candidate})
            else:
                new_objects.append(obj)
        if objects_changed:
            changed = True
            rebuilt.append({**outcome, "visual_evidence": {**visual, "objects": new_objects}})
        else:
            rebuilt.append(outcome)
    if not changed:
        return decoded
    return {**decoded, "outcomes": rebuilt}


def _normalize_claim_identifiers(decoded: dict[str, object]) -> dict[str, object]:
    declarations = decoded.get("claim_declarations")
    if not isinstance(declarations, list) or not declarations:
        return decoded
    mapping: dict[str, str] = {}
    used: set[str] = set()
    normalized_declarations: list[object] = []
    for declaration in declarations:
        if not isinstance(declaration, dict) or not isinstance(declaration.get("claim_id"), str):
            return decoded
        original = declaration["claim_id"]
        candidate = _normalized_claim_id(original)
        if candidate in used and candidate != original:
            suffix = 1
            base = candidate
            while candidate in used:
                candidate = f"{base}-{suffix}"
                suffix += 1
        used.add(candidate)
        mapping[original] = candidate
        normalized_declarations.append({**declaration, "claim_id": candidate})
    if not any(old != new for old, new in mapping.items()):
        return decoded

    def rewrite(refs: object) -> object:
        if not isinstance(refs, list):
            return refs
        return [mapping.get(item, item) if isinstance(item, str) else item for item in refs]

    normalized: dict[str, object] = {
        **decoded,
        "claim_declarations": normalized_declarations,
        "premise_claim_refs": rewrite(decoded.get("premise_claim_refs")),
    }
    outcomes = decoded.get("outcomes")
    if isinstance(outcomes, list):
        rebuilt: list[object] = []
        for outcome in outcomes:
            if not isinstance(outcome, dict):
                rebuilt.append(outcome)
                continue
            item = {**outcome, "claim_refs": rewrite(outcome.get("claim_refs"))}
            visual = outcome.get("visual_evidence")
            if isinstance(visual, dict):
                item["visual_evidence"] = {
                    **visual,
                    "claim_refs": rewrite(visual.get("claim_refs")),
                }
            rebuilt.append(item)
        normalized["outcomes"] = rebuilt
    details = decoded.get("event_details")
    if isinstance(details, list):
        normalized["event_details"] = [
            {**step, "claim_refs": rewrite(step.get("claim_refs"))} if isinstance(step, dict) else step
            for step in details
        ]
    return normalized


def parse_world_author_draft(
    *,
    raw: str,
    manifest: LifeDevelopmentCapabilityManifest,
    logical_time: datetime,
) -> LifeDevelopmentWorldDraft:
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > 64_000:
        raise LifeDevelopmentDraftError(
            "invalid_model_output", "World Author output must be bounded JSON text"
        )
    json_text = raw.strip()
    if json_text.startswith("```") and json_text.endswith("```"):
        first_newline = json_text.find("\n")
        opening = json_text[:first_newline].strip().casefold()
        if first_newline > 0 and opening in {"```", "```json"}:
            # Tolerate only a single pure transport envelope.  Nothing inside
            # is repaired or trusted: the extracted JSON still passes the
            # complete strict schema and authority validation below.
            json_text = json_text[first_newline + 1 : -3].strip()
    try:
        decoded = json.loads(json_text)
    except json.JSONDecodeError as exc:
        raise LifeDevelopmentDraftError(
            "invalid_json", "World Author output is not valid JSON"
        ) from exc
    if not isinstance(decoded, dict):
        raise LifeDevelopmentDraftError(
            "invalid_shape", "World Author output must be one JSON object"
        )
    if (
        isinstance(decoded.get("replacement"), dict)
        and "replacement" in decoded
        and isinstance(decoded["replacement"].get("decision"), str)
        and (
            set(decoded) <= {"replacement", "contract_version", "contract", "decision", "$def", "$defs", "$schema"}
            or all(
                key in {"replacement", "contract_version", "contract", "$def", "$defs", "$schema"}
                or decoded["replacement"].get(key) == value
                for key, value in decoded.items()
            )
        )
        and (
            "decision" not in decoded
            or decoded["decision"] == decoded["replacement"].get("decision")
        )
    ):
        # Strict OpenAI-compatible schemas cannot place the no_op/propose
        # union at the root.  The structured transport therefore moves that
        # exact union below one `replacement` property.  Remove only this
        # exact provider envelope (plus harmless echoed transport metadata)
        # and run the ordinary complete semantic and authority validation
        # below; the caller still retains `raw` unchanged for the immutable
        # external-result audit.
        replacement = decoded.get("replacement")
        if not isinstance(replacement, dict):
            raise LifeDevelopmentDraftError(
                "invalid_shape",
                "World Author replacement transport must contain one JSON object",
            )
        decoded = replacement
        json_text = json.dumps(
            decoded,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    if (
        decoded.get("decision") == "no_op"
        and set(decoded) == {"decision", "authored_subject_ref"}
        and decoded.get("authored_subject_ref") == manifest.owner_actor_ref
    ):
        # ``authored_subject_ref`` is required on the other branch of the
        # World Author union and models sometimes echo it onto an explicit
        # no-op.  The matching owner ref cannot authorize an effect or add a
        # fact, so discard only this exact harmless echo before constructing
        # the canonical no-op.  Every other extra field remains forbidden.
        decoded = {"decision": "no_op"}
        json_text = '{"decision":"no_op"}'
    if decoded.get("decision") != "no_op" and manifest.owner_actor_ref == "legacy:unknown-owner":
        # Historical immutable audits predate explicit subject authority.
        # Decode them only under an equally explicit legacy manifest identity;
        # every newly compiled production manifest names the real owner and
        # therefore cannot enter this compatibility path.
        decoded = dict(decoded)
        decoded.setdefault("authored_subject_ref", manifest.owner_actor_ref)
        outcomes = decoded.get("outcomes")
        if isinstance(outcomes, list):
            decoded["outcomes"] = [
                (
                    {
                        **outcome,
                        "experienced_by_ref": outcome.get(
                            "experienced_by_ref",
                            manifest.owner_actor_ref,
                        ),
                    }
                    if isinstance(outcome, dict)
                    else outcome
                )
                for outcome in outcomes
            ]
        json_text = json.dumps(
            decoded,
            ensure_ascii=False,
            separators=(",", ":"),
        )
    # Transport repair: a provider may declare claims it never references.
    # Unused declarations cannot change the premise or any outcome, so drop
    # only those exact unused declarations before strict closure validation.
    if isinstance(decoded, dict) and decoded.get("decision") != "no_op":
        declarations = decoded.get("claim_declarations")
        if (
            isinstance(declarations, list)
            and declarations
            and all(
                isinstance(item, dict) and isinstance(item.get("claim_id"), str)
                for item in declarations
            )
        ):
            declared_ids = {item["claim_id"] for item in declarations}
            attempt_ids = {
                item["claim_id"]
                for item in declarations
                if item.get("subject_scope") == "authorized_attempt_result"
            }
            env_ids = {
                item["claim_id"]
                for item in declarations
                if item.get("subject_scope") == "world_environment"
            }
            premise_refs = decoded.get("premise_claim_refs")
            outcomes = decoded.get("outcomes")
            outcome_used_refs: set[str] = set()
            if isinstance(outcomes, list):
                for outcome in outcomes:
                    claim_refs = outcome.get("claim_refs") if isinstance(outcome, dict) else None
                    if isinstance(claim_refs, list):
                        outcome_used_refs.update(item for item in claim_refs if isinstance(item, str))
            if (
                attempt_ids
                and attempt_ids <= outcome_used_refs
                and decoded.get("causal_authority") == "world_contingency"
                and isinstance(decoded.get("timing"), dict)
                and decoded["timing"].get("mode") == "now"
            ):
                if isinstance(premise_refs, list) and set(premise_refs) & attempt_ids:
                    non_attempt_premise_refs = [
                        item for item in premise_refs if item not in attempt_ids
                    ]
                    if non_attempt_premise_refs:
                        decoded = {**decoded, "premise_claim_refs": non_attempt_premise_refs}
                        premise_refs = non_attempt_premise_refs
                json_text = json.dumps(
                    decoded,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            raw_steps = decoded.get("event_details")
            if isinstance(raw_steps, list) and env_ids and any(
                isinstance(step, dict)
                and isinstance(step.get("claim_refs"), list)
                and any(item not in env_ids for item in step["claim_refs"])
                and [item for item in step["claim_refs"] if item in env_ids]
                for step in raw_steps
            ):
                new_steps = []
                for step in raw_steps:
                    if isinstance(step, dict) and isinstance(step.get("claim_refs"), list):
                        env_step_refs = [
                            item for item in step["claim_refs"] if item in env_ids
                        ]
                        if env_step_refs and len(env_step_refs) != len(step["claim_refs"]):
                            step = {**step, "claim_refs": env_step_refs}
                    new_steps.append(step)
                decoded = {**decoded, "event_details": new_steps}
                json_text = json.dumps(
                    decoded,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            used_refs: set[str] = set()
            if isinstance(premise_refs, list):
                used_refs.update(item for item in premise_refs if isinstance(item, str))
            if isinstance(outcomes, list):
                for outcome in outcomes:
                    claim_refs = outcome.get("claim_refs") if isinstance(outcome, dict) else None
                    if isinstance(claim_refs, list):
                        used_refs.update(item for item in claim_refs if isinstance(item, str))
            for step in decoded.get("event_details", ()):
                refs = step.get("claim_refs") if isinstance(step, dict) else None
                if isinstance(refs, list):
                    used_refs.update(item for item in refs if isinstance(item, str))
            # Drop only when every referenced declaration is actually declared.
            # If the draft references an undeclared id, filtering here would
            # silently erase every declaration and turn a repairable closure
            # violation into a misleading "too few declarations" schema error.
            if used_refs and used_refs <= declared_ids:
                filtered = [item for item in declarations if item["claim_id"] in used_refs]
                if len(filtered) != len(declarations):
                    decoded = {**decoded, "claim_declarations": filtered}
                    json_text = json.dumps(
                        decoded,
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
    # Transport repair: a provider may copy a grounded identity or timeline
    # ref into anchor_refs.  Only exact manifest anchor members carry anchor
    # authority; dropping other refs preserves every authored premise,
    # outcome and anchor that was actually offered.  If no offered anchor
    # remains, strict validation still fails closed.
    if isinstance(decoded, dict) and decoded.get("decision") != "no_op":
        anchors = decoded.get("anchor_refs")
        if isinstance(anchors, list) and anchors:
            allowed_anchors = set(manifest.anchor_refs)
            filtered_anchors = list(dict.fromkeys(
                anchor
                for anchor in anchors
                if isinstance(anchor, str) and anchor in allowed_anchors
            ))[:16]
            if filtered_anchors and filtered_anchors != anchors:
                decoded = {**decoded, "anchor_refs": filtered_anchors}
                json_text = json.dumps(
                    decoded,
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
    if isinstance(decoded, dict) and decoded.get("decision") != "no_op":
        if manifest.event_detail_capability is not None:
            min_priv = manifest.event_detail_capability.privacy_class
            if min_priv in _PRIVACY_RANK:
                min_rank = _PRIVACY_RANK[min_priv]
                cur_priv = decoded.get("privacy_class")
                if isinstance(cur_priv, str) and cur_priv in _PRIVACY_RANK and _PRIVACY_RANK[cur_priv] < min_rank:
                    decoded = {**decoded, "privacy_class": min_priv}
                    cur_priv = min_priv
                target_rank = max(min_rank, _PRIVACY_RANK.get(cur_priv, min_rank))
                target_priv = next((k for k, v in _PRIVACY_RANK.items() if v == target_rank), min_priv)
                raw_outcomes = decoded.get("outcomes")
                if isinstance(raw_outcomes, list):
                    clamped_outcomes = []
                    changed_outcomes = False
                    for out in raw_outcomes:
                        if isinstance(out, dict):
                            op = out.get("privacy_class")
                            if isinstance(op, str) and op in _PRIVACY_RANK and _PRIVACY_RANK[op] < target_rank:
                                out = {**out, "privacy_class": target_priv}
                                changed_outcomes = True
                        clamped_outcomes.append(out)
                    if changed_outcomes:
                        decoded = {**decoded, "outcomes": clamped_outcomes}
                json_text = json.dumps(decoded, ensure_ascii=False, separators=(",", ":"))
        raw_outcomes = decoded.get("outcomes")
        if isinstance(raw_outcomes, list):
            deduped_outcomes = []
            changed_tags = False
            for out in raw_outcomes:
                if isinstance(out, dict):
                    for field_name, prefix_key in (
                        ("objective_biographical_transition", "replaces_context_tag_prefixes"),
                        ("dynamic_life_direction", "supersedes_context_tag_prefixes"),
                    ):
                        block = out.get(field_name)
                        if isinstance(block, dict):
                            tags = block.get("context_tags")
                            prefixes = block.get(prefix_key)
                            if (
                                isinstance(tags, list)
                                and isinstance(prefixes, list)
                                and tags
                                and prefixes
                                and all(isinstance(t, str) for t in tags)
                                and all(isinstance(p, str) for p in prefixes)
                            ):
                                new_tags = list(tags)
                                for pref in prefixes:
                                    matching = [t for t in new_tags if t.startswith(pref)]
                                    if len(matching) > 1:
                                        kept = matching[0]
                                        new_tags = [t for t in new_tags if not t.startswith(pref) or t == kept]
                                if new_tags != tags:
                                    out = {**out, field_name: {**block, "context_tags": new_tags}}
                                    changed_tags = True
                deduped_outcomes.append(out)
            if changed_tags:
                decoded = {**decoded, "outcomes": deduped_outcomes}
                json_text = json.dumps(decoded, ensure_ascii=False, separators=(",", ":"))
        normalized_decoded = _normalize_visual_object_identifiers(
            _normalize_claim_identifiers(decoded)
        )
        if normalized_decoded is not decoded:
            decoded = normalized_decoded
            json_text = json.dumps(decoded, ensure_ascii=False, separators=(",", ":"))
    try:
        if decoded.get("decision") == "no_op":
            draft: LifeDevelopmentWorldDraft = LifeDevelopmentNoOpDraft.model_validate_json(
                json_text
            )
        else:
            draft = LifeDevelopmentPossibilityDraft.model_validate_json(json_text)
    except ValueError as exc:
        detail = "World Author output violates the possibility schema"
        structured_violations: tuple[dict[str, str], ...] = ()
        if isinstance(exc, ValidationError):
            violations = []
            machine_violations = []
            for error in exc.errors(include_url=False, include_input=False):
                location = ".".join(str(part) for part in error["loc"]) or "<root>"
                violations.append(f"{location}: {error['msg']} [{error['type']}]")
                machine_violations.append(
                    {
                        "path": location,
                        "message": str(error["msg"]),
                        "type": str(error["type"]),
                    }
                )
            for violation in _visual_location_pairing_violations(decoded):
                if violation not in machine_violations:
                    machine_violations.append(violation)
                    violations.append(
                        f"{violation['path']}: {violation['message']} "
                        f"[{violation['type']}]"
                    )
            if violations:
                detail = f"{detail}: {'; '.join(violations)}"
                structured_violations = tuple(machine_violations)
        raise LifeDevelopmentDraftError(
            "invalid_shape",
            detail[:8_000],
            violations=structured_violations,
        ) from exc
    if isinstance(draft, LifeDevelopmentNoOpDraft):
        if manifest.event_detail_capability is not None and manifest.event_detail_capability.required_program:
            raise LifeDevelopmentDraftError("required_event_detail_missing",
                "An active external event requires its complete timed detail programme; no_op cannot complete it.")
        return draft
    active = manifest.active_attempt_consequence
    if active is not None:
        if draft.causal_authority != "world_contingency" or draft.timing.mode != "now":
            raise LifeDevelopmentDraftError(
                "active_attempt_consequence_scope",
                "This request concerns only the bound active attempt at the pinned current time.",
                violations=({"path": "causal_authority", "type": "active_attempt_scope",
                             "message": "use world_contingency with timing now, or no_op"},),
            )
        for index, outcome in enumerate(draft.outcomes):
            attempt = (outcome.world_consequence.authorized_attempt_result
                       if outcome.world_consequence is not None else None)
            if attempt is None or attempt.execution_binding != active.execution_binding:
                raise LifeDevelopmentDraftError(
                    "active_attempt_result_binding",
                    "Every candidate must concern only the exact offered active attempt.",
                    violations=({
                        "path": f"outcomes.{index}.world_consequence.authorized_attempt_result",
                        "type": "active_attempt_binding",
                        "message": "provide an objective candidate result with the exact binding, or no_op",
                    },),
                )
    try:
        validate_event_details(draft, manifest.event_detail_capability, logical_time=logical_time)
    except ValueError as exc:
        env_claim_ids = sorted(
            c.claim_id for c in draft.claim_declarations if c.subject_scope == "world_environment"
        )
        raise LifeDevelopmentDraftError(
            "event_details_invalid",
            str(exc),
            violations=(
                {"path": "event_details", "type": "event_detail_scope", "message": str(exc)},
            ),
            failure_context={
                "world_environment_claim_ids": env_claim_ids,
                "invalid_event_detail_claim_refs": sorted(
                    {
                        ref
                        for step in draft.event_details
                        for ref in step.claim_refs
                        if ref not in env_claim_ids
                    }
                ),
            },
        ) from exc
    completion = manifest.completed_activity_consequence
    if completion is not None:
        if draft.causal_authority != "world_contingency" or draft.timing.mode != "now":
            raise LifeDevelopmentDraftError(
                "completed_attempt_consequence_scope",
                "This request concerns the aftermath of the bound completed attempt, not a new Plan.",
                violations=({"path": "causal_authority", "type": "completed_attempt_scope",
                             "message": "use world_contingency with timing now, or no_op"},),
            )
        for index, outcome in enumerate(draft.outcomes):
            attempt = (
                outcome.world_consequence.authorized_attempt_result
                if outcome.world_consequence is not None else None
            )
            if attempt is None or attempt.execution_binding != completion.execution_binding:
                raise LifeDevelopmentDraftError(
                    "completed_attempt_result_binding",
                    "Every candidate must concern only the exact offered completed attempt.",
                    violations=({
                        "path": f"outcomes.{index}.world_consequence.authorized_attempt_result",
                        "type": "completed_attempt_binding",
                        "message": "provide an objective candidate result with the exact binding, or no_op",
                    },),
                )
    for index, outcome in enumerate(draft.outcomes):
        is_current = outcome.world_consequence is not None
        if is_current != (manifest.outcome_contract == "world-consequence.2"):
            raise LifeDevelopmentDraftError(
                "outcome_contract_mismatch",
                "outcome authority must match the explicitly pinned World consequence contract",
                violations=(
                    {
                        "path": f"outcomes.{index}.world_consequence",
                        "message": (
                            "supply world_consequence.2 and omit legacy text"
                            if manifest.outcome_contract is not None
                            else "a historical manifest cannot authorize a new consequence"
                        ),
                        "type": "outcome_contract_mismatch",
                    },
                ),
            )
        if (is_current and draft.causal_authority == "character_choice"
                and outcome.world_consequence.authorized_attempt_result is not None):
            raise LifeDevelopmentDraftError(
                "future_plan_execution_result",
                "A new future Plan has not executed; an existing attempt result belongs to its original activity.",
                violations=({
                    "path": f"outcomes.{index}.world_consequence.authorized_attempt_result",
                    "message": "future_plan_has_no_execution_source; keep existing attempt consequences in world_contingency",
                    "type": "future_plan_execution_result",
                },),
            )
    if draft.authored_subject_ref != manifest.owner_actor_ref:
        raise LifeDevelopmentDraftError(
            "unauthorized_authored_subject",
            "authored_subject_ref must equal the pinned life owner_actor_ref",
        )
    if not set(draft.anchor_refs) <= set(manifest.anchor_refs):
        raise LifeDevelopmentDraftError(
            "unsupported_anchor_ref",
            "anchor_refs contains a ref absent from the pinned capability manifest",
        )
    resolved_window = draft.timing.resolve(
        logical_time=logical_time,
        manifest=manifest,
    )
    if draft.location_ref is not None:
        matching_location_capabilities = tuple(
            item
            for item in manifest.location_capabilities
            if item.location_ref == draft.location_ref
            and item.capability_ref == draft.location_capability_ref
        )
        location_capabilities = tuple(
            item
            for item in matching_location_capabilities
            if item.authorizes(
                timing_mode=draft.timing.mode,
                window=resolved_window,
            )
        )
        if not location_capabilities:
            if matching_location_capabilities:
                violations = (
                    {
                        "path": "timing",
                        "message": (
                            "the selected location capability does not authorize "
                            "the resolved proposal window"
                        ),
                        "type": "capability_window_unavailable",
                    },
                )
                detail = (
                    "the selected location capability exists but does not authorize "
                    "the proposed window"
                )
            else:
                violations = (
                    {
                        "path": "location_ref",
                        "message": (
                            "the selected location_ref and location_capability_ref "
                            "pair is absent from the pinned capability manifest"
                        ),
                        "type": "capability_not_available",
                    },
                    {
                        "path": "location_capability_ref",
                        "message": (
                            "the selected location_ref and location_capability_ref "
                            "pair is absent from the pinned capability manifest"
                        ),
                        "type": "capability_not_available",
                    },
                )
                detail = (
                    "the selected location_ref and location_capability_ref pair is "
                    "absent from the pinned capability manifest"
                )
            raise LifeDevelopmentDraftError(
                "unsupported_location_window",
                detail,
                violations=violations,
                failure_context={
                    "available_location_capability_count": len(
                        manifest.location_capabilities
                    ),
                    "matching_location_capability_count": len(
                        matching_location_capabilities
                    ),
                    "resolved_window": {
                        "opens_at": resolved_window.opens_at.isoformat(),
                        "closes_at": resolved_window.closes_at.isoformat(),
                    },
                    "selected_location_capability_ref": (
                        draft.location_capability_ref
                    ),
                    "selected_location_ref": draft.location_ref,
                    "timing_mode": draft.timing.mode,
                },
            )
        required_privacy = max(
            (_PRIVACY_RANK[item.privacy_class] for item in location_capabilities),
            default=0,
        )
        if _PRIVACY_RANK[draft.privacy_class] < required_privacy:
            raise LifeDevelopmentDraftError(
                "location_privacy_weakened",
                "proposal privacy is weaker than the applicable location capability",
            )
    if not set(draft.entity_refs) <= set(manifest.entity_refs):
        raise LifeDevelopmentDraftError(
            "unsupported_entity_ref",
            "entity_refs contains a ref absent from the pinned capability manifest",
        )
    weaker_npc_floors = tuple(
        item
        for item in manifest.npc_privacy_floors or ()
        if item.npc_ref in draft.entity_refs
        and _PRIVACY_RANK[draft.privacy_class] < _PRIVACY_RANK[item.privacy_class]
    )
    if weaker_npc_floors:
        raise LifeDevelopmentDraftError(
            "npc_privacy_weakened",
            "proposal privacy is weaker than a referenced NPC's pinned privacy floor",
            violations=(
                {
                    "path": "privacy_class",
                    "message": "proposal privacy must preserve every referenced NPC's privacy",
                    "type": "npc_privacy_weakened",
                },
            ),
            failure_context={
                "proposal_privacy_class": draft.privacy_class,
                "npc_privacy_floors": [
                    item.model_dump(mode="json") for item in weaker_npc_floors
                ],
            },
        )
    if (
        draft.outcome_resolution_authority == "external_observation"
        and not manifest.allow_external_observation_outcomes
    ):
        raise LifeDevelopmentDraftError(
            "external_observation_not_authorized",
            "external observation outcome resolution is absent from the manifest",
        )
    for claim in draft.claim_declarations:
        if claim.scope == "existing_world" and not set(claim.source_refs) <= set(
            manifest.grounding_refs
        ):
            raise LifeDevelopmentDraftError(
                "unsupported_claim_source",
                "existing-world claim cites a ref absent from pinned grounding refs",
            )
    visible_prefixes = {
        item.split(":", 1)[0] + ":"
        for item in manifest.biographical_context_tags
        if ":" in item
    }
    for outcome in draft.outcomes:
        for direction in (
            outcome.dynamic_life_direction,
            outcome.objective_biographical_transition,
        ):
            if direction is None:
                continue
            introduced_prefixes = {
                item.split(":", 1)[0] + ":" for item in direction.context_tags
            }
            if not set(direction.replaces_context_tag_prefixes if isinstance(
                direction, ObjectiveBiographicalTransitionDraft
            ) else direction.supersedes_context_tag_prefixes) <= (
                visible_prefixes | introduced_prefixes
            ):
                raise LifeDevelopmentDraftError(
                    "unsupported_biographical_coordinate",
                    "a replaced coordinate must be currently visible or established by the same outcome",
                )
        transition = outcome.objective_biographical_transition
        if transition is None:
            continue
        existing = next(
            (
                item
                for item in manifest.biographical_coordinates
                if item.coordinate_ref == transition.coordinate_ref
            ),
            None,
        )
        if existing is not None and (
            bool(existing.replaces_context_tag_prefixes)
            != bool(transition.replaces_context_tag_prefixes)
            or (
                existing.replaces_context_tag_prefixes
                and not (
                    set(existing.replaces_context_tag_prefixes)
                    & set(transition.replaces_context_tag_prefixes)
                )
            )
        ):
            raise LifeDevelopmentDraftError(
                "stale_biographical_coordinate_identity",
                f"coordinate_ref {existing.coordinate_ref!r} must keep its existing "
                f"replacement namespace {existing.replaces_context_tag_prefixes!r}",
                failure_context={
                    "attempted_coordinate_ref": transition.coordinate_ref,
                    "existing_replaces_context_tag_prefixes": list(
                        existing.replaces_context_tag_prefixes
                    ),
                },
            )
        overlapping = tuple(
            item
            for item in manifest.biographical_coordinates
            if set(item.replaces_context_tag_prefixes)
            & set(transition.replaces_context_tag_prefixes)
        )
        if any(item.coordinate_ref != transition.coordinate_ref for item in overlapping):
            expected = tuple(sorted(item.coordinate_ref for item in overlapping))
            raise LifeDevelopmentDraftError(
                "stale_biographical_coordinate_identity",
                "an objective transition overlaps current state and must reuse "
                f"one of these coordinate_ref values: {expected}",
                failure_context={
                    "attempted_coordinate_ref": transition.coordinate_ref,
                    "expected_coordinate_refs": list(expected),
                    "overlapping_coordinates": [
                        {
                            "coordinate_ref": item.coordinate_ref,
                            "replaces_context_tag_prefixes": list(
                                item.replaces_context_tag_prefixes
                            ),
                            "context_tags": list(item.context_tags),
                        }
                        for item in overlapping
                    ],
                },
            )
    return draft


def _visual_location_pairing_violations(
    decoded: dict[str, object],
) -> tuple[dict[str, str], ...]:
    """Make cross-field visual-location failures addressable by a model."""

    proposal_location = decoded.get("location_ref")
    outcomes = decoded.get("outcomes")
    if not isinstance(outcomes, list):
        return ()
    violations: list[dict[str, str]] = []
    proposal_coordinate_reported = False
    for index, outcome in enumerate(outcomes):
        if not isinstance(outcome, dict):
            continue
        visual = outcome.get("visual_evidence")
        if not isinstance(visual, dict):
            continue
        location = visual.get("location")
        if not isinstance(location, dict):
            continue
        visual_location = location.get("location_ref")
        if not isinstance(visual_location, str) or visual_location == proposal_location:
            continue
        if not proposal_coordinate_reported:
            violations.append(
                {
                    "path": "location_ref",
                    "message": (
                        "proposal location_ref must be present and equal every "
                        "visual location_ref, or every visual location must be null"
                    ),
                    "type": "visual_location_pairing",
                }
            )
            proposal_coordinate_reported = True
        violations.append(
            {
                "path": (
                    f"outcomes.{index}.visual_evidence.location.location_ref"
                ),
                "message": (
                    "visual location_ref must equal the proposal location_ref; "
                    "a background or origin place is not an execution coordinate"
                ),
                "type": "visual_location_pairing",
            }
        )
    return tuple(violations)


def _window_fits_local_schedule(
    *,
    window: DueWindow,
    timezone_name: str,
    local_windows: tuple[str, ...],
    weekdays: tuple[int, ...],
) -> bool:
    zone = ZoneInfo(timezone_name)
    local_open = window.opens_at.astimezone(zone)
    local_close = window.closes_at.astimezone(zone)
    for candidate_date in (
        local_open.date() - timedelta(days=1),
        local_open.date(),
        local_close.date(),
    ):
        if candidate_date.weekday() not in weekdays:
            continue
        for encoded in local_windows:
            start, end = _local_interval(
                candidate_date=candidate_date,
                encoded=encoded,
                zone=zone,
            )
            if local_open >= start and local_close <= end:
                return True
    return False


def _local_interval(
    *,
    candidate_date: date,
    encoded: str,
    zone: ZoneInfo,
) -> tuple[datetime, datetime]:
    match = _LOCAL_WINDOW.fullmatch(encoded)
    if match is None:
        raise ValueError("invalid local availability window")
    start_minute = int(match.group(1)) * 60 + int(match.group(2))
    end_minute = int(match.group(3)) * 60 + int(match.group(4))
    start = datetime.combine(
        candidate_date,
        time(hour=start_minute // 60, minute=start_minute % 60),
        tzinfo=zone,
    )
    end_date = candidate_date + timedelta(days=1) if end_minute <= start_minute else candidate_date
    end = datetime.combine(
        end_date,
        time(hour=end_minute // 60, minute=end_minute % 60),
        tzinfo=zone,
    )
    return start, end


def parse_character_choice(
    *,
    raw: str,
    offered: LifeDevelopmentPossibilityDraft,
    offered_window: DueWindow,
    active_aspiration_source_refs: tuple[str, ...] = (),
) -> CharacterChoiceDraft:
    return cast(
        CharacterChoiceDraft,
        _parse_character_choice(
            raw=raw,
            offered=offered,
            offered_window=offered_window,
            active_aspiration_source_refs=active_aspiration_source_refs,
            accept_model=CharacterChoiceAcceptDraft,
        ),
    )


def parse_legacy_character_choice(
    *,
    raw: str,
    offered: LifeDevelopmentPossibilityDraft,
    offered_window: DueWindow,
    active_aspiration_source_refs: tuple[str, ...] = (),
) -> LegacyCharacterChoiceAcceptDraft | CharacterChoiceNoOpDraft:
    """Decode v1 after its durable ModelResult/Proposal lineage was verified."""
    if json.loads(raw).get("plan_response") is not None:
        raise LifeDevelopmentDraftError("invalid_character_output","Legacy life choice cannot acquire Plan operations")
    return _parse_character_choice(
        raw=raw,
        offered=offered,
        offered_window=offered_window,
        active_aspiration_source_refs=active_aspiration_source_refs,
        accept_model=LegacyCharacterChoiceAcceptDraft,
    )


def _parse_character_choice(
    *,
    raw: str,
    offered: LifeDevelopmentPossibilityDraft,
    offered_window: DueWindow,
    active_aspiration_source_refs: tuple[str, ...],
    accept_model: type[LegacyCharacterChoiceAcceptDraft],
) -> LegacyCharacterChoiceAcceptDraft | CharacterChoiceNoOpDraft:
    if not isinstance(raw, str) or len(raw.encode("utf-8")) > 8_192:
        raise LifeDevelopmentDraftError(
            "invalid_character_output", "Character Model output must be bounded JSON"
        )
    try:
        decoded = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise LifeDevelopmentDraftError(
            "invalid_character_output",
            "Character Model output is not valid JSON",
        ) from exc
    if not isinstance(decoded, dict):
        raise LifeDevelopmentDraftError(
            "invalid_character_output",
            "Character Model output must be one JSON object",
        )
    try:
        if decoded.get("decision") == "no_op":
            draft = CharacterChoiceNoOpDraft.model_validate_json(raw)
        else:
            draft = accept_model.model_validate_json(raw)
    except ValidationError as exc:
        violations = tuple(
            {
                "path": ".".join(str(part) for part in error["loc"]) or "<root>",
                "message": str(error["msg"]),
                "type": str(error["type"]),
            }
            for error in exc.errors(include_url=False, include_input=False)
        )
        detail = "; ".join(
            f"{item['path']}: {item['message']} [{item['type']}]"
            for item in violations
        )
        raise LifeDevelopmentDraftError(
            "invalid_character_output",
            ("Character Model output violates the choice schema: " + detail)[:8_000],
            violations=violations,
        ) from exc
    if isinstance(draft, CharacterChoiceNoOpDraft):
        return draft
    if not set(draft.participant_refs) <= set(offered.entity_refs):
        raise LifeDevelopmentDraftError(
            "unsupported_character_participant",
            "Character Model selected a participant outside the offered envelope",
        )
    if draft.opens_at is not None and (
        draft.opens_at < offered_window.opens_at
        or draft.closes_at is None
        or draft.closes_at > offered_window.closes_at
    ):
        raise LifeDevelopmentDraftError(
            "character_timing_outside_envelope",
            "Character Model timing must stay within the offered window",
        )
    if (
        draft.crystallized_aspiration_source_ref is not None
        and draft.crystallized_aspiration_source_ref
        not in active_aspiration_source_refs
    ):
        raise LifeDevelopmentDraftError(
            "unsupported_aspiration_source_ref",
            "Character Model may crystallize only an active aspiration source "
            "offered in the pinned capability manifest",
        )
    return draft


__all__ = [
    "CHARACTER_CHOICE_CONTRACT",
    "CHARACTER_CHOICE_AUTHORITY_CONTRACT",
    "LEGACY_CHARACTER_CHOICE_CONTRACT",
    "LegacyCharacterChoiceAcceptDraft",
    "parse_legacy_character_choice",
    "CharacterChoiceAcceptDraft",
    "CharacterChoiceDraft",
    "CharacterChoiceNoOpDraft",
    "LifeDevelopmentCapabilityManifest",
    "LifeDevelopmentBiographicalCoordinateCapability",
    "LifeDevelopmentCapabilityManifestCompiler",
    "LifeDevelopmentLocationCapability",
    "LifeDevelopmentClaimDeclaration",
    "LifeDevelopmentDraftError",
    "LifeDevelopmentNoOpDraft",
    "DynamicLifeDirectionDraft",
    "ObjectiveBiographicalTransitionDraft",
    "LifeDevelopmentOutcomeDraft",
    "ProvisionalPlaceDraft",
    "LifeDevelopmentVisualEnvironmentDraft",
    "LifeDevelopmentVisualEvidenceDraft",
    "LifeDevelopmentVisualLocationDraft",
    "LifeDevelopmentVisualObjectDraft",
    "LifeDevelopmentPossibilityDraft",
    "LIFE_DEVELOPMENT_PRIVACY_ORDER",
    "ORDINARY_LIFE_PHOTO_PRIVACY",
    "LifeDevelopmentTimingDraft",
    "LifeDevelopmentWorldDraft",
    "ProvisionalNpcDraft",
    "parse_character_choice",
    "parse_world_author_draft",
]
