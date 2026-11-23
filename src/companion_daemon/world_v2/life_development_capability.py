from __future__ import annotations
from collections.abc import Mapping, Sequence
import json
from datetime import UTC, datetime, timedelta
from .life_review_identity import SOURCE_BOUND_LIFE_REVIEW_MANIFEST_VERSION, CURRENT_EXECUTION_INTENTION_SOURCES_VERSION
from .life_author_seed import ReviewedLifeSeedCatalog
from .life_content_store import ImmutableLifeContentStore
from .life_development_source_closure import pinned_context_grounding_refs
from .life_development_draft import (
    LifeDevelopmentBiographicalCoordinateCapability,
    LifeDevelopmentCapabilityManifest,
    LifeDevelopmentLocationCapability,
    LifeDevelopmentNpcCapability,
    LifeDevelopmentNpcPrivacyFloor,
)
from .npc_identity_view import npc_identity_views
from .npc_relationship_view import npc_relationship_readings
from .schemas import ProjectionCursor, WorldEvent
_CAPSULE_SLICE_NAMES = (
    "character_core",
    "current_situation",
    "recent_dialogue",
    "relationship_slice",
    "appraisals",
    "affect_episodes",
    "open_threads",
    "relevant_facts",
    "recent_experiences",
    "world_life",
    "perception_results",
    "private_impressions",
)
_CURRENT_PRESENCE_AUTHORITY_HORIZON = timedelta(minutes=5)
RECURRING_OPEN_LIFE_NPC_THRESHOLD = 3


def _projection_occurrences(projection: object) -> tuple[object, ...]:
    world_occs = tuple(getattr(projection, "world_occurrences", ()) or ())
    legacy_occs = tuple(getattr(projection, "occurrences", ()) or ())
    if not legacy_occs:
        return world_occs
    if not world_occs:
        return legacy_occs
    seen: set[object] = set()
    combined: list[object] = []
    for occ in (*world_occs, *legacy_occs):
        key = getattr(occ, "occurrence_id", None) or id(occ)
        if key in seen:
            continue
        seen.add(key)
        combined.append(occ)
    return tuple(combined)


def npc_recurrence_stats(
    projection: object,
    *,
    relationships: Sequence[object] | None = None,
) -> dict[str, tuple[int, bool]]:
    """Return ``{npc_ref: (recurrence_count, is_recurring)}`` for projection NPCs.

    Counts settled occurrences per NPC (matching both ``npc:<id>`` and any
    promoted ``provisional_entity_ref`` or origin ``source_event_ref``).
    Canonical (non-``open-life-npc:``) NPCs are always ``is_recurring=True``.
    An ``open-life-npc:*`` is promoted to ``is_recurring=True`` when it has
    ``>= 3`` settled occurrences, an active committed relationship record
    (``relationship_states`` / ``relationship_adjustments``), or an active
    ``NpcStateChanged`` (``subjective_state is not None``) with at least
    ``2`` settled occurrences.
    """
    occurrences = _projection_occurrences(projection)
    settled_occurrences = tuple(
        occ for occ in occurrences if getattr(occ, "status", None) == "settled"
    )
    committed_rel_subjects: set[str] = set()
    for st in getattr(projection, "relationship_states", ()) or ():
        subj = getattr(st, "subject_ref", None)
        if isinstance(subj, str) and subj.startswith("npc:"):
            committed_rel_subjects.add(subj)
    for adj in getattr(projection, "relationship_adjustments", ()) or ():
        subj = getattr(adj, "subject_ref", None)
        if isinstance(subj, str) and subj.startswith("npc:"):
            committed_rel_subjects.add(subj)
    reading_shared_by_ref: dict[str, int] = {}
    if relationships is not None:
        for reading in relationships:
            ref = getattr(reading, "npc_ref", None) or getattr(
                reading, "counterparty_actor_ref", None
            )
            if not isinstance(ref, str) or not ref.startswith("npc:"):
                continue
            shared = getattr(reading, "settled_shared_count", None)
            if isinstance(shared, int):
                reading_shared_by_ref[ref] = max(reading_shared_by_ref.get(ref, 0), shared)

    stats: dict[str, tuple[int, bool]] = {}
    for npc in getattr(projection, "npcs", ()) or ():
        npc_id = getattr(npc, "npc_id", None)
        if not isinstance(npc_id, str) or not npc_id:
            continue
        npc_ref = f"npc:{npc_id}"
        aliases = {npc_ref}
        edge = getattr(npc, "promotion_edge", None)
        provisional = getattr(edge, "provisional_entity_ref", None)
        if isinstance(provisional, str) and provisional:
            aliases.add(provisional)
        source_event_ref = getattr(npc, "source_event_ref", None)
        occ_count = 0
        for occ in settled_occurrences:
            participants = getattr(occ, "participant_refs", ()) or ()
            if aliases.intersection(participants) or (
                isinstance(source_event_ref, str)
                and source_event_ref
                and getattr(occ, "settlement_event_ref", None) == source_event_ref
            ):
                occ_count += 1
        occ_count = max(occ_count, reading_shared_by_ref.get(npc_ref, 0))
        if not npc_id.startswith("open-life-npc:"):
            stats[npc_ref] = (occ_count, True)
            continue
        has_state_change = getattr(npc, "subjective_state", None) is not None
        has_active_relationship = npc_ref in committed_rel_subjects
        is_recurring = (
            occ_count >= RECURRING_OPEN_LIFE_NPC_THRESHOLD
            or has_active_relationship
            or (has_state_change and occ_count >= 2)
        )
        stats[npc_ref] = (occ_count, is_recurring)
    return stats


def active_capability_npc_refs(
    projection: object,
    *,
    owner_actor_ref: str,
    relationships: Sequence[object] | None = None,
) -> set[str]:
    if relationships is None:
        relationships = npc_relationship_readings(
            projection,
            protagonist_actor_ref=owner_actor_ref,
        )
    recurrence_by_ref = npc_recurrence_stats(projection, relationships=relationships)
    occurrences = _projection_occurrences(projection)
    mandatory_ephemeral_npc_refs: set[str] = {
        ref
        for ref, (_count, is_recurring) in recurrence_by_ref.items()
        if ref.startswith("npc:open-life-npc:") and is_recurring
    }
    for plan in getattr(projection, "plans", ()):
        if getattr(plan, "status", None) in {"planned", "active", "paused"}:
            for ref in getattr(plan, "participant_refs", ()):
                if isinstance(ref, str) and ref.startswith("npc:open-life-npc:"):
                    mandatory_ephemeral_npc_refs.add(ref)
    for occ in occurrences:
        if getattr(occ, "status", None) not in {
            "settled",
            "completed",
            "abandoned",
            "failed",
            "cancelled",
            "expired",
        }:
            for ref in getattr(occ, "participant_refs", ()):
                if isinstance(ref, str) and ref.startswith("npc:open-life-npc:"):
                    mandatory_ephemeral_npc_refs.add(ref)
    optional_ephemeral_npc_refs: set[str] = set()
    for reading in relationships:
        ref = getattr(reading, "npc_ref", None) or getattr(
            reading, "counterparty_actor_ref", None
        )
        if not isinstance(ref, str) or not ref.startswith("npc:open-life-npc:"):
            continue
        shared = getattr(reading, "settled_shared_count", None)
        if shared is None or shared > 0:
            optional_ephemeral_npc_refs.add(ref)
    for occ in occurrences[-12:]:
        for ref in getattr(occ, "participant_refs", ()):
            if isinstance(ref, str) and ref.startswith("npc:open-life-npc:"):
                optional_ephemeral_npc_refs.add(ref)
    for exp in getattr(projection, "experiences", ())[-12:]:
        for ref in getattr(exp, "participant_refs", ()):
            if isinstance(ref, str) and ref.startswith("npc:open-life-npc:"):
                optional_ephemeral_npc_refs.add(ref)
    active_ephemeral_npc_refs = [
        f"npc:{item.npc_id}"
        for item in getattr(projection, "npcs", ())
        if getattr(item, "status", None) == "active"
        and isinstance(getattr(item, "npc_id", None), str)
        and item.npc_id.startswith("open-life-npc:")
    ]
    kept_optional_ephemeral = set(
        [
            ref
            for ref in active_ephemeral_npc_refs
            if ref in optional_ephemeral_npc_refs and ref not in mandatory_ephemeral_npc_refs
        ][-8:]
    )
    if len(kept_optional_ephemeral) < 8:
        for ref in reversed(active_ephemeral_npc_refs):
            if len(kept_optional_ephemeral) >= 8:
                break
            if ref not in mandatory_ephemeral_npc_refs:
                kept_optional_ephemeral.add(ref)
    kept_ephemeral_npc_refs = mandatory_ephemeral_npc_refs | kept_optional_ephemeral
    return {
        f"npc:{item.npc_id}"
        for item in getattr(projection, "npcs", ())
        if getattr(item, "status", None) == "active"
        and isinstance(getattr(item, "npc_id", None), str)
        and (
            not item.npc_id.startswith("open-life-npc:")
            or f"npc:{item.npc_id}" in kept_ephemeral_npc_refs
        )
    }
class ProjectionLifeCapabilityManifestCompiler:
    def __init__(
        self,
        *,
        owner_actor_ref: str,
        catalog: ReviewedLifeSeedCatalog,
        max_future_days: int = 30,
        max_window_minutes: int = 12 * 60,
        content_store: ImmutableLifeContentStore | None = None,
    ) -> None:
        if not owner_actor_ref:
            raise ValueError("life capability compiler requires an owner")
        self._owner = owner_actor_ref
        self._catalog = catalog
        self._max_future_days = max_future_days
        self._max_window_minutes = max_window_minutes
        self._content_store = content_store
    @property
    def catalog(self) -> ReviewedLifeSeedCatalog:
        return self._catalog
    def compile(
        self,
        *,
        projection: object,
        wake: object,
        capsule: object,
    ) -> LifeDevelopmentCapabilityManifest:
        if not isinstance(wake, WorldEvent):
            raise ValueError("life capability manifest requires an exact wake")
        model_content = getattr(capsule, "model_content_json", None)
        if not isinstance(model_content, str):
            raise ValueError("life capability manifest requires a pinned Context Capsule")
        committed_refs = tuple(
            item
            for item in getattr(projection, "committed_world_event_refs", ())
            if isinstance(getattr(item, "event_id", None), str)
        )
        committed_ids = {item.event_id for item in committed_refs}
        committed_rev_by_id = {
            item.event_id: int(getattr(item, "world_revision", 0) or 0)
            for item in committed_refs
        }
        epoch_roots = {item.event_id for item in committed_refs if item.event_type == "WorldStarted"}
        def npc_authority_refs(view):
            refs = set(view.source_refs) & committed_ids
            if view.promotion_event_ref not in committed_ids:
                refs.update(epoch_roots)
            if len(refs) > 64:
                pinned = {
                    ref
                    for ref in (
                        getattr(view, "promotion_event_ref", None),
                        getattr(view, "descriptor_content_ref", None),
                        getattr(view, "first_occurrence_ref", None),
                        *epoch_roots,
                    )
                    if isinstance(ref, str) and ref in refs
                }
                remaining = sorted(
                    refs - pinned,
                    key=lambda rid: (committed_rev_by_id.get(rid, 0), rid),
                    reverse=True,
                )
                refs = set(sorted(pinned)[:64])
                if len(refs) < 64:
                    refs.update(remaining[: 64 - len(refs)])
            return tuple(sorted(refs))
        available_slices = tuple(
            value
            for name in _CAPSULE_SLICE_NAMES
            if (value := getattr(capsule, name, None)) is not None
            and getattr(value, "availability", None) == "available"
        )
        visible_refs = {
            ref
            for slice_ in available_slices
            for ref in getattr(slice_, "source_refs", ())
            if isinstance(ref, str) and ref in committed_ids
        }
        visible_refs.add(wake.event_id)
        if wake.event_id not in visible_refs:
            raise ValueError("life capability manifest wake is outside the pinned prefix")
        location_capabilities: list[LifeDevelopmentLocationCapability] = [
            LifeDevelopmentLocationCapability(
                location_ref=item.values.location_ref,
                privacy_class=item.values.privacy_class,
                availability_kind="current_presence",
                timezone_name=self._catalog.timezone_name,
                available_from=item.values.since,
                available_to=(
                    wake.logical_time + _CURRENT_PRESENCE_AUTHORITY_HORIZON
                ),
                authority_refs=tuple(
                    sorted(
                        {
                            item.origin.accepted_event_ref,
                            wake.event_id,
                        }
                    )
                ),
            )
            for item in getattr(projection, "locations", ())
            if getattr(item, "actor_ref", None) == self._owner
            and isinstance(
                getattr(getattr(item, "values", None), "location_ref", None),
                str,
            )
        ]
        for item in getattr(projection, "world_places", ()):
            if (
                getattr(item, "access_assurance", None) != "attempt_only"
                or item.source_event_ref not in committed_ids
            ):
                continue
            stored = (
                self._content_store.read_exact(content_ref=item.stable_identity_ref)
                if self._content_store is not None
                else None
            )
            identity_is_exact = (
                stored is not None
                and stored.content_kind == "provisional_place_introduction"
                and stored.content_payload_hash == item.summary_payload_hash
            )
            if not identity_is_exact:
                continue
            assert stored is not None
            location_capabilities.append(LifeDevelopmentLocationCapability(
                location_ref=item.location_ref,
                privacy_class=item.privacy_class,
                availability_kind="settled_place",
                timezone_name=item.timezone_name,
                available_from=item.accepted_at,
                now_allowed=True,
                authority_refs=(item.source_event_ref,),
                identity_content_ref=item.stable_identity_ref,
                identity_summary=stored.text,
                identity_payload_hash=stored.content_payload_hash,
                narrative_tags=item.narrative_tags,
            ))
        biography = self._catalog.biographical_context_at(
            instant=wake.logical_time,
            life_arcs=tuple(getattr(projection, "life_arcs", ())),
            biographical_coordinates=tuple(
                getattr(projection, "biographical_coordinates", ())
            ),
        )
        location_capabilities.extend(
            LifeDevelopmentLocationCapability(
                location_ref=item.location_ref,
                privacy_class=item.privacy,
                availability_kind="reviewed_schedule",
                timezone_name=self._catalog.timezone_name,
                local_windows=item.local_windows,
                weekdays=item.weekdays,
                now_allowed=item.eligible_in_context(biography),
                authority_refs=(
                    "policy:life-author-catalog:"
                    + self._catalog.version
                    + ":"
                    + self._catalog.catalog_hash,
                ),
            )
            for item in self._catalog.reviewed_locations
            if item.eligible_in_context(biography)
        )
        location_capabilities.extend(
            LifeDevelopmentLocationCapability(
                location_ref=location_ref,
                privacy_class=plan.privacy_class,
                availability_kind="accepted_plan",
                timezone_name=self._catalog.timezone_name,
                available_from=plan.scheduled_window.opens_at,
                available_to=plan.scheduled_window.closes_at,
                now_allowed=False,
                authority_refs=(
                    (
                        plan.authority_origin.accepted_event_ref
                        if plan.authority_origin is not None
                        else plan.plan_id
                    ),
                ),
            )
            for plan in getattr(projection, "plans", ())
            if getattr(plan, "owner_actor_ref", None) == self._owner
            and getattr(plan, "status", None) in {"planned", "active", "paused"}
            and getattr(plan, "scheduled_window", None) is not None
            and isinstance((location_ref := getattr(plan, "location_ref", None)), str)
            and location_ref
        )
        unique_location_capabilities = {
            item.model_dump_json(): item for item in location_capabilities
        }
        relationships = npc_relationship_readings(
            projection,
            protagonist_actor_ref=self._owner,
        )
        recurrence_by_ref = npc_recurrence_stats(
            projection,
            relationships=relationships,
        )
        entity_refs = active_capability_npc_refs(
            projection,
            owner_actor_ref=self._owner,
            relationships=relationships,
        )
        identity_views = (
            tuple(
                view
                for view in npc_identity_views(
                    projection,
                    content_store=self._content_store,
                    relationships=relationships,
                    reviewed_identity_summaries={
                        item.stable_identity_ref: item.identity_summary
                        for item in self._catalog.reviewed_npcs
                        if item.identity_summary is not None
                    },
                )
                if view.npc_ref in entity_refs
            )
            if self._content_store is not None
            else ()
        )
        context_document = json.loads(model_content)
        if not isinstance(context_document, dict):
            raise ValueError("life capability manifest requires a Context object")
        grounding_refs_set = {
            *visible_refs, *pinned_context_grounding_refs(context_document)
        }
        for capability in unique_location_capabilities.values():
            grounding_refs_set.update(
                ref for ref in capability.authority_refs if isinstance(ref, str) and ref
            )
        for npc in getattr(projection, "npcs", ()):
            if getattr(npc, "status", None) != "active":
                continue
            if f"npc:{getattr(npc, 'npc_id', '')}" not in entity_refs:
                continue
            registration_ref = getattr(npc, "registration_event_ref", None)
            if isinstance(registration_ref, str) and registration_ref:
                if registration_ref in committed_ids:
                    grounding_refs_set.add(registration_ref)
                else:
                    grounding_refs_set.discard(registration_ref)
                    grounding_refs_set.update(epoch_roots)
        for coordinate in getattr(projection, "biographical_coordinates", ()):
            settlement_ref = getattr(coordinate, "settlement_event_ref", None)
            if isinstance(settlement_ref, str) and settlement_ref:
                grounding_refs_set.add(settlement_ref)
        for committed in committed_refs:
            if getattr(committed, "event_type", None) == "BiographicalTimelineConfigured":
                grounding_refs_set.add(committed.event_id)
        grounding_refs = tuple(sorted(grounding_refs_set))
        current_situation_refs = {
            ref
            for slice_ in available_slices
            if slice_ is getattr(capsule, "current_situation", None)
            for ref in getattr(slice_, "source_refs", ())
            if ref in committed_ids
        }
        active_plan_refs = {
            evidence.ref_id
            for plan in getattr(projection, "plans", ())
            if getattr(plan, "owner_actor_ref", None) == self._owner
            and getattr(plan, "status", None) in {"planned", "active", "paused"}
            for evidence in getattr(plan, "evidence_refs", ())
            if getattr(evidence, "ref_id", None) in committed_ids
        }
        prioritized_anchor_refs = [
            wake.event_id,
            *sorted(current_situation_refs - {wake.event_id}),
            *sorted(active_plan_refs - current_situation_refs - {wake.event_id}),
        ][:16]
        anchor_refs = tuple(sorted(prioritized_anchor_refs))
        return LifeDevelopmentCapabilityManifest(
            version=SOURCE_BOUND_LIFE_REVIEW_MANIFEST_VERSION,
            outcome_contract="world-consequence.2",
            execution_intention_sources_version=CURRENT_EXECUTION_INTENTION_SOURCES_VERSION,
            pinned_source_materials_version="3",
            semantic_source_review_version="2",
            world_author_output_contract="2",
            owner_actor_ref=self._owner,
            pinned_cursor=ProjectionCursor(
                world_revision=getattr(projection, "world_revision"),
                deliberation_revision=getattr(projection, "deliberation_revision"),
                ledger_sequence=getattr(projection, "ledger_sequence"),
            ),
            anchor_refs=anchor_refs,
            grounding_refs=grounding_refs,
            location_capabilities=tuple(
                sorted(
                    unique_location_capabilities.values(),
                    key=lambda item: (
                        item.location_ref,
                        item.availability_kind,
                        item.model_dump_json(),
                    ),
                )
            ),
            entity_refs=tuple(sorted(entity_refs)),
            npc_privacy_floors=tuple(
                LifeDevelopmentNpcPrivacyFloor(
                    npc_ref=f"npc:{item.npc_id}",
                    privacy_class=item.privacy_class,
                )
                for item in sorted(getattr(projection, "npcs", ()), key=lambda npc: npc.npc_id)
                if f"npc:{item.npc_id}" in entity_refs
            ),
            npc_capabilities=tuple(
                LifeDevelopmentNpcCapability(
                    npc_ref=item.npc_ref,
                    lifecycle_state=item.lifecycle_state,
                    identity_content_ref=item.descriptor_content_ref,
                    identity_summary=item.descriptor,
                    identity_payload_hash=item.descriptor_payload_hash,
                    authority_refs=npc_authority_refs(item),
                    first_occurrence_ref=item.first_occurrence_ref,
                    shared_experience_refs=item.shared_experience_refs,
                    active_plan_refs=item.active_plan_refs,
                    current_location_ref=item.current_location_ref,
                    protagonist_closeness_bp=(
                        item.protagonist_relationship.closeness_bp
                        if item.protagonist_relationship is not None
                        else None
                    ),
                    contact_mode=self._catalog.npc_contact_mode(
                        npc_id=item.npc_ref.removeprefix("npc:"),
                        context=biography,
                    ),
                    recurrence_count=recurrence_by_ref.get(item.npc_ref, (0, True))[0],
                    tier=(
                        "recurring"
                        if recurrence_by_ref.get(item.npc_ref, (0, True))[1]
                        else "ephemeral"
                    ),
                )
                for item in identity_views
                if item.npc_ref in entity_refs
            ),
            biographical_context_tags=biography.context_tags,
            biographical_coordinates=tuple(
                LifeDevelopmentBiographicalCoordinateCapability(
                    coordinate_ref=item.coordinate_ref,
                    context_tags=item.context_tags,
                    replaces_context_tag_prefixes=(
                        item.replaces_context_tag_prefixes
                    ),
                    privacy_class=item.privacy_class,
                    entity_revision=item.entity_revision,
                    settlement_event_ref=item.settlement_event_ref,
                )
                for item in sorted(
                    getattr(projection, "biographical_coordinates", ()),
                    key=lambda value: value.coordinate_ref,
                )
            ),
            active_aspiration_source_refs=tuple(
                sorted(
                    item.planted_event_ref
                    for item in getattr(projection, "aspirations", ())
                    if item.status == "active"
                )
            ),
            max_future_days=self._max_future_days,
            max_window_minutes=self._max_window_minutes,
        )
_NEGATIVE_AFFECT_DIMENSIONS: frozenset[str] = frozenset(
    {
        "hurt",
        "anger",
        "sadness",
        "loneliness",
        "anxiety",
        "resentment",
        "guilt",
        "jealousy",
        "embarrassment",
    }
)
_POSITIVE_AFFECT_DIMENSIONS: frozenset[str] = frozenset(
    {"warmth", "joy", "relief", "curiosity"}
)
_NEUTRAL_AFFECT_DIMENSIONS: frozenset[str] = frozenset({"boredom"})
_REMOTE_FAMILY_TRAITS: frozenset[str] = frozenset(
    {"trait:parent", "trait:hometown_friend"}
)


def _as_utc(value: object) -> datetime | None:
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC)
    return None


def _ratios_from_counts(counts: dict[str, int]) -> dict[str, float]:
    total = sum(counts.values())
    if total <= 0:
        return {key: 0.0 for key in counts}
    return {key: round(value / total, 3) for key, value in counts.items()}


def compute_recent_7d_distribution(
    *,
    projection: object,
    actor_ref: str | None = None,
    manifest: object | None = None,
    outlook_view: Mapping[str, object] | None = None,
    story_history: Sequence[Mapping[str, object]] | None = None,
    logical_time: datetime | None = None,
    window_days: int = 7,
) -> dict[str, object]:
    """Deterministically compute pure structural 7-day life-domain saturation stats.

    Zero topic keywords, zero concrete examples, zero banned lists: relies solely
    on structural location ref prefixes, NPC contact modes / identities,
    structured affect dimensions / appraisals, and active outlook thread ages /
    hit counts.
    """
    now_utc = _as_utc(logical_time) or _as_utc(getattr(projection, "logical_time", None))
    window_delta = timedelta(days=max(1, int(window_days)))
    window_start = (now_utc - window_delta) if now_utc is not None else None

    def _in_window(ts: datetime | None) -> bool:
        if now_utc is None:
            return True
        if ts is None:
            return False
        assert window_start is not None
        return window_start <= ts <= now_utc

    biographical_tags: set[str] = set()
    npc_contact_modes: dict[str, str] = {}
    if manifest is not None:
        biographical_tags.update(
            str(tag)
            for tag in (getattr(manifest, "biographical_context_tags", ()) or ())
            if isinstance(tag, str)
        )
        for cap in getattr(manifest, "npc_capabilities", ()) or ():
            cap_ref = getattr(cap, "npc_ref", None)
            cap_mode = getattr(cap, "contact_mode", None)
            if isinstance(cap_ref, str) and isinstance(cap_mode, str):
                npc_contact_modes[cap_ref] = cap_mode

    alias_to_npc_ref: dict[str, str] = {}
    npc_traits_by_ref: dict[str, tuple[str, ...]] = {}
    for npc in getattr(projection, "npcs", ()) or ():
        npc_id = getattr(npc, "npc_id", None)
        if not isinstance(npc_id, str) or not npc_id:
            continue
        npc_ref = f"npc:{npc_id}"
        alias_to_npc_ref[npc_ref] = npc_ref
        edge = getattr(npc, "promotion_edge", None)
        provisional = getattr(edge, "provisional_entity_ref", None)
        if isinstance(provisional, str) and provisional:
            alias_to_npc_ref[provisional] = npc_ref
        npc_traits_by_ref[npc_ref] = tuple(
            str(t) for t in (getattr(npc, "known_trait_refs", ()) or ()) if isinstance(t, str)
        )

    def _is_remote_npc(ref: str) -> bool:
        explicit = npc_contact_modes.get(ref)
        if explicit == "remote_only":
            return True
        if explicit == "in_person":
            return False
        if (
            biographical_tags
            and "residence:family_home_jiaxing" not in biographical_tags
            and _REMOTE_FAMILY_TRAITS.intersection(npc_traits_by_ref.get(ref, ()))
        ):
            return True
        return False

    location_counts: dict[str, int] = {
        "campus": 0,
        "off_campus": 0,
        "remote": 0,
        "unlocated": 0,
    }
    social_counts: dict[str, int] = {
        "solo": 0,
        "fixed_npc": 0,
        "recurring_peer": 0,
        "family_remote": 0,
    }

    settled_7d: list[tuple[datetime, str, object]] = []
    for occ in _projection_occurrences(projection):
        if getattr(occ, "status", None) != "settled":
            continue
        ts = _as_utc(getattr(occ, "settled_at", None))
        if not _in_window(ts):
            continue
        occ_id = str(getattr(occ, "occurrence_id", "") or "")
        settled_7d.append((ts or datetime.min.replace(tzinfo=UTC), occ_id, occ))
    settled_7d.sort(key=lambda item: (item[0], item[1]))

    for _ts, _occ_id, occ in settled_7d:
        raw_participants = getattr(occ, "participant_refs", ()) or ()
        npc_participants: list[str] = []
        for p in raw_participants:
            if not isinstance(p, str) or p == actor_ref:
                continue
            if p in alias_to_npc_ref:
                npc_participants.append(alias_to_npc_ref[p])
            elif p.startswith("npc:"):
                npc_participants.append(p)
        has_remote_npc = any(_is_remote_npc(ref) for ref in npc_participants)

        loc = getattr(occ, "location_ref", None)
        if not isinstance(loc, str) or not loc.strip():
            location_counts["remote" if has_remote_npc else "unlocated"] += 1
        elif loc.startswith("location:ecnu-"):
            location_counts["campus"] += 1
        elif loc.startswith("location:jiaxing-") and (
            has_remote_npc
            or (
                biographical_tags
                and "residence:family_home_jiaxing" not in biographical_tags
            )
        ):
            location_counts["remote"] += 1
        else:
            location_counts["off_campus"] += 1

        if not npc_participants:
            social_counts["solo"] += 1
        elif has_remote_npc:
            social_counts["family_remote"] += 1
        elif any(not ref.startswith("npc:open-life-npc:") for ref in npc_participants):
            social_counts["fixed_npc"] += 1
        else:
            social_counts["recurring_peer"] += 1

    valence_counts: dict[str, int] = {
        "negative": 0,
        "positive": 0,
        "neutral": 0,
    }
    referenced_appraisal_ids: set[str] = set()
    affect_episode_count_7d = 0
    for ep in getattr(projection, "affect_episodes", ()) or ():
        ep_ts = _as_utc(getattr(ep, "updated_at", None)) or _as_utc(
            getattr(ep, "opened_at", None)
        )
        if not _in_window(ep_ts):
            continue
        affect_episode_count_7d += 1
        for comp in getattr(ep, "components", ()) or ():
            for ref in getattr(comp, "appraisal_refs", ()) or ():
                app_id = getattr(ref, "appraisal_id", None)
                if isinstance(app_id, str) and app_id:
                    referenced_appraisal_ids.add(app_id)
            dim = str(getattr(comp, "dimension", "") or "").strip().casefold()
            if dim in _NEGATIVE_AFFECT_DIMENSIONS:
                valence_counts["negative"] += 1
            elif dim in _POSITIVE_AFFECT_DIMENSIONS:
                valence_counts["positive"] += 1
            else:
                valence_counts["neutral"] += 1

    appraisal_count_7d = 0
    for app in getattr(projection, "appraisals", ()) or ():
        app_ts = _as_utc(getattr(app, "accepted_at", None))
        if not _in_window(app_ts):
            continue
        appraisal_count_7d += 1
        app_id = getattr(app, "appraisal_id", None)
        if isinstance(app_id, str) and app_id in referenced_appraisal_ids:
            continue
        explicit_valence = str(getattr(app, "valence", "") or "").strip().casefold()
        if explicit_valence in valence_counts:
            valence_counts[explicit_valence] += 1
        else:
            valence_counts["neutral"] += 1

    thread_staleness: list[dict[str, object]] = []
    if isinstance(outlook_view, Mapping):
        raw_threads = outlook_view.get("threads")
        raw_opps = outlook_view.get("opportunities")
        raw_expired_opps = outlook_view.get("expired_opportunities")
        threads_list = list(raw_threads) if isinstance(raw_threads, Sequence) else []
        opps_list = [dict(opp) for opp in raw_opps if isinstance(opp, Mapping)] if isinstance(raw_opps, Sequence) else []
        seen_opp_ids = {
            str(opp.get("opportunity_id") or "")
            for opp in opps_list
            if opp.get("opportunity_id")
        }
        if isinstance(raw_expired_opps, Sequence):
            for opp in raw_expired_opps:
                if not isinstance(opp, Mapping):
                    continue
                oid = str(opp.get("opportunity_id") or "")
                if oid and oid in seen_opp_ids:
                    continue
                if oid:
                    seen_opp_ids.add(oid)
                entry = dict(opp)
                entry.setdefault("state", "expired")
                opps_list.append(entry)

        event_ts_by_id: dict[str, datetime] = {}
        for ev in getattr(projection, "committed_world_event_refs", ()) or ():
            ev_id = getattr(ev, "event_id", None)
            ev_ts = _as_utc(getattr(ev, "logical_time", None))
            if isinstance(ev_id, str) and ev_id and ev_ts is not None:
                event_ts_by_id[ev_id] = ev_ts

        ref_ts: dict[str, datetime] = dict(event_ts_by_id)
        for occ in _projection_occurrences(projection):
            occ_id = getattr(occ, "occurrence_id", None)
            if not isinstance(occ_id, str) or not occ_id:
                continue
            tw = getattr(occ, "time_window", None)
            settlement_ev = getattr(occ, "settlement_event_ref", None)
            occ_ts = (
                _as_utc(getattr(occ, "settled_at", None))
                or _as_utc(getattr(occ, "occurred_at", None))
                or _as_utc(getattr(occ, "activated_at", None))
                or _as_utc(getattr(occ, "started_at", None))
                or _as_utc(getattr(tw, "opens_at", None))
                or _as_utc(getattr(tw, "closes_at", None))
                or (
                    event_ts_by_id.get(settlement_ev)
                    if isinstance(settlement_ev, str) and settlement_ev
                    else None
                )
            )
            if occ_ts is not None:
                ref_ts[occ_id] = occ_ts
                if isinstance(settlement_ev, str) and settlement_ev and settlement_ev not in ref_ts:
                    ref_ts[settlement_ev] = occ_ts
        for plan in getattr(projection, "plans", ()) or ():
            plan_id = getattr(plan, "plan_id", None)
            if not isinstance(plan_id, str) or not plan_id or plan_id in ref_ts:
                continue
            sw = getattr(plan, "scheduled_window", None)
            origin = getattr(plan, "authority_origin", None)
            origin_ev = getattr(origin, "accepted_event_ref", None)
            plan_ts = (
                _as_utc(getattr(plan, "last_transitioned_at", None))
                or _as_utc(getattr(sw, "opens_at", None))
                or _as_utc(getattr(sw, "closes_at", None))
                or (
                    event_ts_by_id.get(origin_ev)
                    if isinstance(origin_ev, str) and origin_ev
                    else None
                )
            )
            if plan_ts is not None:
                ref_ts[plan_id] = plan_ts
        for pre in getattr(projection, "prehistory_records", ()) or ():
            rec = getattr(pre, "record", None)
            rec_id = getattr(rec, "record_id", None)
            acc_ev = getattr(pre, "accepted_event_ref", None)
            if (
                isinstance(rec_id, str)
                and rec_id
                and rec_id not in ref_ts
                and isinstance(acc_ev, str)
                and acc_ev in event_ts_by_id
            ):
                ref_ts[rec_id] = event_ts_by_id[acc_ev]

        def _resolve_item_ts(
            item: object,
            direct_fields: tuple[str, ...],
        ) -> datetime | None:
            if isinstance(item, str):
                return ref_ts.get(item)
            if not isinstance(item, Mapping):
                return None
            for field in direct_fields:
                ts_val = _as_utc(item.get(field))
                if ts_val is not None:
                    return ts_val
            for ref_field in ("source_ref", "authority_ref", "occurrence_id"):
                ref_val = item.get(ref_field)
                if isinstance(ref_val, str) and ref_val in ref_ts:
                    return ref_ts[ref_val]
            return None

        story_by_thread: dict[str, Mapping[str, object]] = {}
        if story_history is not None:
            for row in story_history:
                if not isinstance(row, Mapping):
                    continue
                t_obj = row.get("thread")
                if isinstance(t_obj, Mapping):
                    tid = t_obj.get("thread_id") or t_obj.get("retain_thread_id")
                    if isinstance(tid, str) and tid:
                        story_by_thread[tid] = row

        # Build a chronological event-hit log across all active threads for consecutive-hit stats.
        hit_events: list[tuple[datetime, str, set[str]]] = []
        realized_tids_by_ref: dict[str, tuple[datetime, set[str]]] = {}
        for tid, row in story_by_thread.items():
            for src in row.get("realized_sources") or ():
                if not isinstance(src, Mapping):
                    continue
                src_ref = str(
                    src.get("source_ref")
                    or src.get("authority_ref")
                    or src.get("occurrence_id")
                    or ""
                )
                ts = (
                    _resolve_item_ts(src, ("occurred_at", "settled_at", "logical_time", "started_at"))
                    or datetime.min.replace(tzinfo=UTC)
                )
                if src_ref:
                    prev = realized_tids_by_ref.get(src_ref)
                    if prev is None:
                        realized_tids_by_ref[src_ref] = (ts, {tid})
                    else:
                        prev[1].add(tid)
                        realized_tids_by_ref[src_ref] = (max(prev[0], ts), prev[1])
                else:
                    hit_events.append((ts, f":{tid}", {tid}))
        for src_ref, (ts, tids) in realized_tids_by_ref.items():
            hit_events.append((ts, src_ref, tids))

        for opp in opps_list:
            state = str(opp.get("state") or "")
            if state not in {"considered", "expired", "invalidated"}:
                continue
            opp_tids = {
                str(tid)
                for tid in (opp.get("thread_refs") or ())
                if isinstance(tid, str) and tid
            }
            if not opp_tids:
                continue
            opp_bound_ref = str(
                opp.get("source_ref")
                or opp.get("occurrence_id")
                or opp.get("authority_ref")
                or ""
            )
            if opp_bound_ref and opp_bound_ref in realized_tids_by_ref:
                continue
            ts = _resolve_item_ts(opp, ("occurred_at", "settled_at", "logical_time"))
            if ts is None:
                closes_ts = _as_utc(opp.get("closes_at"))
                opens_ts = _as_utc(opp.get("opens_at"))
                if closes_ts is not None and (now_utc is None or closes_ts <= now_utc):
                    ts = closes_ts
                elif opens_ts is not None and (now_utc is None or opens_ts <= now_utc):
                    ts = opens_ts
                else:
                    ts = closes_ts or opens_ts or datetime.min.replace(tzinfo=UTC)
            hit_events.append((ts, str(opp.get("opportunity_id") or opp_bound_ref), opp_tids))
        hit_events.sort(key=lambda item: (item[0], item[1]))

        for thread in threads_list:
            if not isinstance(thread, Mapping):
                continue
            tid = str(thread.get("thread_id") or "")
            if not tid:
                continue
            status = str(thread.get("status") or "open")
            if status == "closed":
                continue
            linked_opps = [
                opp
                for opp in opps_list
                if tid in (opp.get("thread_refs") or ())
            ]
            timestamps: list[datetime] = []
            for anchor in thread.get("history_anchors") or ():
                ts = _resolve_item_ts(
                    anchor,
                    ("occurred_at", "logical_time", "settled_at", "created_at", "started_at"),
                )
                if ts is not None and (now_utc is None or ts <= now_utc):
                    timestamps.append(ts)
            for opp in linked_opps:
                resolved_opp_ts = _resolve_item_ts(
                    opp,
                    ("occurred_at", "settled_at", "logical_time"),
                )
                if resolved_opp_ts is not None and (now_utc is None or resolved_opp_ts <= now_utc):
                    timestamps.append(resolved_opp_ts)
                for field in ("opens_at", "closes_at"):
                    ts = _as_utc(opp.get(field))
                    if ts is not None and (now_utc is None or ts <= now_utc):
                        timestamps.append(ts)
            story_row = story_by_thread.get(tid)
            realized_sources = (
                list(story_row.get("realized_sources") or ())
                if isinstance(story_row, Mapping)
                else []
            )
            for src in realized_sources:
                ts = _resolve_item_ts(
                    src,
                    ("occurred_at", "settled_at", "logical_time", "started_at"),
                )
                if ts is not None and (now_utc is None or ts <= now_utc):
                    timestamps.append(ts)
            age_days: float | None = None
            if now_utc is not None and timestamps:
                earliest = min(timestamps)
                age_days = max(0.0, round((now_utc - earliest).total_seconds() / 86400.0, 1))
            opp_hits = sum(
                1
                for opp in linked_opps
                if str(opp.get("state") or "") in {"considered", "expired", "invalidated"}
            )
            consecutive_hits = 0
            for _ts, _key, event_tids in reversed(hit_events):
                if tid in event_tids:
                    consecutive_hits += 1
                else:
                    break
            thread_staleness.append(
                {
                    "thread_id": tid,
                    "status": status,
                    "age_days": age_days,
                    "opportunity_count": len(linked_opps),
                    "realized_or_expired_hits": opp_hits + len(realized_sources),
                    "consecutive_hits": consecutive_hits,
                }
            )
        thread_staleness.sort(
            key=lambda item: (
                -int(item["consecutive_hits"]),
                -(float(item["age_days"]) if item["age_days"] is not None else -1.0),
                str(item["thread_id"]),
            )
        )

    return {
        "contract": "recent-7d-distribution.1",
        "authority": "advisory_structural_statistics_only",
        "window_days": max(1, int(window_days)),
        "settled_occurrences_7d": len(settled_7d),
        "location_scope_ratios": {
            "total": len(settled_7d),
            "counts": location_counts,
            "ratios": _ratios_from_counts(location_counts),
        },
        "social_shape_ratios": {
            "total": len(settled_7d),
            "counts": social_counts,
            "ratios": _ratios_from_counts(social_counts),
        },
        "affect_valence_7d": {
            "total": sum(valence_counts.values()),
            "counts": valence_counts,
            "ratios": _ratios_from_counts(valence_counts),
            "affect_episode_count": affect_episode_count_7d,
            "appraisal_count": appraisal_count_7d,
        },
        "thread_staleness": thread_staleness,
    }


__all__ = [
    "ProjectionLifeCapabilityManifestCompiler",
    "RECURRING_OPEN_LIFE_NPC_THRESHOLD",
    "active_capability_npc_refs",
    "compute_recent_7d_distribution",
    "npc_recurrence_stats",
]
