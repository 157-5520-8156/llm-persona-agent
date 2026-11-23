from __future__ import annotations
from collections.abc import Mapping
from dataclasses import dataclass
from .associative_recall import _GENERIC_CONVERSATIONAL_NGRAMS, _recall_features
from .present_prompt import (
    _MATERIAL_ORDER,
    appraisal_material_rows,
    ordered_mapping,
    present_inner_life,
    recent_dialogue_material_entries,
)
BackgroundPurpose = str
_BACKGROUND_CAPSULE_SLICE_ORDER = (
    "character_core",
    "current_situation",
    "relationship_slice",
    "relevant_facts",
    "world_life",
    "recent_experiences",
    "affect_episodes",
    "open_threads",
    "private_impressions",
    "appraisals",
    "recent_dialogue",
    "active_memory_candidates",
    "advisories",
    "media_deliveries",
    "shareable_photos",
    "pending_outbound",
    "perception_results",
    "pinned_time",
)
@dataclass(frozen=True, slots=True)
class BackgroundContextProfile:
    profile_id: str
    purposes: frozenset[BackgroundPurpose]
    snapshot_material_keys: tuple[str, ...] = ()
    snapshot_material_limits: Mapping[str, int] = ()
    capsule_slices: tuple[str, ...] = ()
    capsule_slice_limits: Mapping[str, int] = ()
    capsule_item_exclusions: Mapping[str, frozenset[str]] = ()
    capsule_actor_facts_only: bool = False
    compact_source_inventory: bool = False
    preserve_inventory_scopes: bool = False
    omit_inventory_proofs: bool = False
def _dialogue_entry_speaker(item: object) -> str | None:
    if not isinstance(item, dict):
        return None
    speaker = item.get("speaker")
    if isinstance(speaker, str) and speaker:
        return speaker
    value = item.get("value")
    if isinstance(value, dict):
        nested = value.get("speaker")
        if isinstance(nested, str) and nested:
            return nested
    return None
def _limit_dialogue_tail(entries: list[object], limit: int) -> list[object]:
    if len(entries) <= limit or limit <= 0:
        return entries
    tail = entries[-limit:]
    if limit < 2:
        return tail
    if any(_dialogue_entry_speaker(item) == "counterpart" for item in tail):
        return tail
    last_counterpart = next(
        (
            item
            for item in reversed(entries[:-limit])
            if _dialogue_entry_speaker(item) == "counterpart"
        ),
        None,
    )
    if last_counterpart is None:
        return tail
    return [last_counterpart, *entries[-(limit - 1):]]
def _limit_material_items(value: object, limit: int, *, key: str) -> object:
    if limit <= 0 or not isinstance(limit, int):
        return value
    if key == "appraisals" and isinstance(value, dict) and "columns" in value:
        rows = appraisal_material_rows(value)
        columns = value.get("columns")
        since_idx = columns.index("since") if isinstance(columns, list) and "since" in columns else -1
        has_timestamps = since_idx >= 0 and any(
            isinstance(r, list) and len(r) > since_idx and r[since_idx] is not None
            for r in rows
        )
        sliced_rows = rows[-limit:] if has_timestamps else rows[:limit]
        return {
            **{k: v for k, v in value.items()
               if k not in {"rows", "stable_rows", "volatile_last_row"}},
            "rows": sliced_rows,
        }
    if key == "private_impressions" and isinstance(value, list):
        deduped: list[object] = []
        subject_counts: dict[str, int] = {}
        for item in value:
            if isinstance(item, dict):
                subj = str(item.get("subject_ref") or "")
                cap = 1 if subj == "agent:companion" else 2
                if subj:
                    if subject_counts.get(subj, 0) >= cap:
                        continue
                    subject_counts[subj] = subject_counts.get(subj, 0) + 1
            deduped.append(item)
        value = deduped
    if key == "recent_dialogue" and isinstance(value, dict) and "stable_turns" in value:
        return _limit_dialogue_tail(recent_dialogue_material_entries(value), limit)
    keep_tail = key in {"recent_dialogue", "folded_dialogue"}
    if isinstance(value, dict):
        items = value.get("items")
        if isinstance(items, list) and len(items) > limit:
            if key == "recent_dialogue":
                return {**value, "items": _limit_dialogue_tail(items, limit)}
            return {**value, "items": items[-limit:] if keep_tail else items[:limit]}
    if isinstance(value, list) and len(value) > limit:
        if key == "recent_dialogue":
            return _limit_dialogue_tail(value, limit)
        return value[-limit:] if keep_tail else value[:limit]
    return value
def _material_source_refs(materials: Mapping[str, object]) -> set[str]:
    refs: set[str] = set()
    def walk(value: object) -> None:
        if isinstance(value, dict):
            source_ref = value.get("source_ref")
            if isinstance(source_ref, str) and source_ref:
                refs.add(source_ref)
            columns = value.get("columns")
            if isinstance(columns, list) and "ref" in columns:
                index = columns.index("ref")
                for row in appraisal_material_rows(value):
                    if len(row) > index and isinstance(row[index], str):
                        refs.add(row[index])
            for item in value.values():
                walk(item)
        elif isinstance(value, list):
            for item in value:
                walk(item)
    for item in materials.values():
        walk(item)
    return refs
def _order_materials(materials: Mapping[str, object]) -> dict[str, object]:
    ordered: dict[str, object] = {}
    for key in _MATERIAL_ORDER:
        if key in materials:
            ordered[key] = materials[key]
    for key, value in materials.items():
        if key not in ordered:
            ordered[key] = value
    return ordered
def _filter_faculties(
    faculties: Mapping[str, object],
    kept_material_keys: set[str],
) -> dict[str, object]:
    filtered: dict[str, object] = {}
    for facet_name, facet_info in faculties.items():
        if not isinstance(facet_info, dict):
            continue
        raw_keys = facet_info.get("material_keys")
        keys = (
            [key for key in raw_keys if isinstance(key, str) and key in kept_material_keys]
            if isinstance(raw_keys, list)
            else []
        )
        filtered[facet_name] = {
            "availability": "available" if keys else "unavailable",
            "material_keys": keys,
        }
    return filtered
_LIFE_ECOLOGY_MATERIALS = (
    "stable_self",
    "biographical_context",
    "day_sheet",
    "routine_background",
    "world_planning",
    "week_diary",
    "situation",
    "relationship",
    "protagonist_npc_relationships",
    "npc_observable_attitudes",
    "affect",
    "change_phase",
    "unresolved",
    "relevant_facts",
    "recent_self_experiences",
)
_LIFE_ECOLOGY_CAPSULE_SLICES = (
    "character_core",
    "current_situation",
    "relationship_slice",
    "relevant_facts",
    "world_life",
    "recent_experiences",
    "affect_episodes",
    "open_threads",
)
_CHARACTER_CONTINUITY_MATERIALS = (
    "stable_self",
    "biographical_context",
    "day_sheet",
    "routine_background",
    "world_planning",
    "week_diary",
    "situation",
    "current_activities",
    "planned_activities",
    "historical_activity_intentions",
    "recently_ended_activities",
    "relationship",
    "protagonist_npc_relationships",
    "npc_observable_attitudes",
    "unresolved",
    "aspirations",
    "recent_self_experiences",
    "pending_world_occurrences",
    "remembered_material",
    "recalled_emotional_associations",
    "private_impressions",
    "memory_understandings",
    "relevant_facts",
    "appraisals",
    "affect",
    "change_phase",
    "interruption",
    "perception",
    "interaction_acts",
    "messages_waiting_to_send",
    "folded_dialogue",
    "recent_dialogue",
    "since_he_last_spoke",
    "logical_time",
)
_CHARACTER_CONTINUITY_LIMITS = {
    "world_planning": 4,
    "historical_activity_intentions": 3,
    "recent_dialogue": 12,
    "folded_dialogue": 2,
    "recent_self_experiences": 4,
    "pending_world_occurrences": 4,
    "remembered_material": 4,
    "appraisals": 4,
    "private_impressions": 8,
    "memory_understandings": 12,
    "relevant_facts": 8,
}
_PROFILES: tuple[BackgroundContextProfile, ...] = (
    BackgroundContextProfile(
        profile_id="world_consequence_author",
        capsule_actor_facts_only=True,
        purposes=frozenset({"world_consequence_draft"}),
        capsule_slices=("character_core", "current_situation", "relevant_facts", "world_life"),
        capsule_item_exclusions={"world_life": frozenset({"active_activity", "completed_activity", "planned_activity", "historical_activity_intention"})},
        capsule_slice_limits={"world_life": 6, "relevant_facts": 8},
    ),
    BackgroundContextProfile(
        profile_id="life_ecology_core",
        omit_inventory_proofs=True,
        purposes=frozenset(
            {
                "life_development_choice",
                "activity_lifecycle_choice",
                "outcome_selection",
            }
        ),
        snapshot_material_keys=_CHARACTER_CONTINUITY_MATERIALS,
        snapshot_material_limits=_CHARACTER_CONTINUITY_LIMITS,
    ),
    BackgroundContextProfile(
        profile_id="life_world_author",
        capsule_actor_facts_only=True,
        purposes=frozenset({"life_development_draft"}),
        snapshot_material_keys=_LIFE_ECOLOGY_MATERIALS,
        snapshot_material_limits={"world_planning": 4, "recent_self_experiences": 4, "relevant_facts": 8},
        capsule_slices=_LIFE_ECOLOGY_CAPSULE_SLICES,
        capsule_item_exclusions={"world_life": frozenset({"active_activity", "completed_activity", "planned_activity", "historical_activity_intention"})},
        capsule_slice_limits={
            "recent_experiences": 4,
            "world_life": 6,
            "relevant_facts": 8,
            "open_threads": 4,
        },
    ),
    BackgroundContextProfile(
        profile_id="stimulus_appraisal",
        purposes=frozenset({"world_stimulus_appraisal"}),
        compact_source_inventory=True,
        snapshot_material_keys=_CHARACTER_CONTINUITY_MATERIALS,
        snapshot_material_limits=_CHARACTER_CONTINUITY_LIMITS,
    ),
    BackgroundContextProfile(
        profile_id="private_impression",
        omit_inventory_proofs=True,
        purposes=frozenset({"private_impression_reflection"}),
        snapshot_material_keys=_CHARACTER_CONTINUITY_MATERIALS,
        snapshot_material_limits=_CHARACTER_CONTINUITY_LIMITS,
    ),
    BackgroundContextProfile(
        profile_id="proactive_contact",
        compact_source_inventory=True,
        omit_inventory_proofs=True,
        purposes=frozenset({"proactive_contact"}),
        snapshot_material_keys=(*_CHARACTER_CONTINUITY_MATERIALS, "photos_i_shared", "advisories"),
        snapshot_material_limits={**_CHARACTER_CONTINUITY_LIMITS, "advisories": 1},
    ),
    BackgroundContextProfile(
        profile_id="memory_consolidation",
        omit_inventory_proofs=True,
        purposes=frozenset({"memory_consolidation"}),
        snapshot_material_keys=("stable_self", "situation", "relationship", "appraisals", "affect"),
        snapshot_material_limits={"appraisals":4, "affect":4},
    ),
    BackgroundContextProfile(
        profile_id="memory_retention",
        omit_inventory_proofs=True,
        purposes=frozenset(
            {
                "fact_memory_retention",
                "prehistory_memory_batch",
                "experience_memory_retention",
                "memory_withdrawal_review",
            }
        ),
        snapshot_material_keys=(
            "stable_self",
            "situation",
            "current_activities",
            "recently_ended_activities",
            "relationship",
            "relevant_facts",
            "remembered_material",
            "memory_understandings",
            "recent_self_experiences",
        ),
        snapshot_material_limits={
            "relevant_facts": 12,
            "remembered_material": 4,
            "recent_self_experiences": 2,
        },
    ),
    BackgroundContextProfile(
        profile_id="interaction_background",
        omit_inventory_proofs=True,
        purposes=frozenset(
            {
                "media_selection",
                "qq_attachment_perception",
                "expression_reconsideration",
            }
        ),
        snapshot_material_keys=(
            "stable_self",
            "situation",
            "current_activities",
            "recently_ended_activities",
            "relationship",
            "affect",
            "relevant_facts",
            "recent_dialogue",
            "since_he_last_spoke",
            "private_impressions",
            "memory_understandings",
            "moments_i_can_share",
            "photos_i_shared",
            "interaction_acts",
            "perception",
        ),
        snapshot_material_limits={
            "recent_dialogue": 6,
            "relevant_facts": 8,
            "private_impressions": 4,
        },
    ),
    BackgroundContextProfile(
        profile_id="external_perception_attention",
        omit_inventory_proofs=True,
        purposes=frozenset({"external_perception_attention"}),
        snapshot_material_keys=(
            "stable_self",
            "situation",
            "current_activities",
            "recently_ended_activities",
            "affect",
            "relationship",
            "relevant_facts",
            "memory_understandings",
        ),
        snapshot_material_limits={
            "relevant_facts": 6,
            "memory_understandings": 6,
        },
    ),
    BackgroundContextProfile(
        profile_id="novel_origin_review",
        purposes=frozenset({"life_development_novel_origin_review"}),
        capsule_slices=(
            "character_core",
            "current_situation",
            "relationship_slice",
            "relevant_facts",
            "world_life",
            "recent_dialogue",
        ),
        capsule_slice_limits={
            "relationship_slice": 12,
            "relevant_facts": 12,
            "world_life": 8,
            "recent_dialogue": 12,
        },
    ),
)
_PURPOSE_TO_PROFILE: dict[BackgroundPurpose, BackgroundContextProfile] = {}
for profile in _PROFILES:
    for purpose in profile.purposes:
        if purpose in _PURPOSE_TO_PROFILE:
            raise ValueError(f"duplicate background context profile for purpose {purpose!r}")
        _PURPOSE_TO_PROFILE[purpose] = profile
BACKGROUND_CONTEXT_PROFILE_IDS: tuple[str, ...] = tuple(
    profile.profile_id for profile in _PROFILES
)
REGISTERED_BACKGROUND_PURPOSES: frozenset[BackgroundPurpose] = frozenset(
    _PURPOSE_TO_PROFILE
)
def background_context_profile_for_purpose(purpose: BackgroundPurpose) -> BackgroundContextProfile:
    try:
        return _PURPOSE_TO_PROFILE[purpose]
    except KeyError as exc:
        raise KeyError(f"no BackgroundContextProfile registered for purpose {purpose!r}") from exc
_PRESENTED_INVENTORY_COLUMNS = ("source_ref", "scope", "privacy_class", "expires_at")
_PRESENTED_INVENTORY_LIMIT = 96
def collapse_presented_source_inventory(items, *, limit=_PRESENTED_INVENTORY_LIMIT, preserve_scopes=False):
    collapsed: list[dict[str, object]] = []
    seen: set[object] = set()
    for item in items:
        if not isinstance(item, dict):
            continue
        ref = item.get("source_ref")
        key = (ref, item.get("scope")) if preserve_scopes else ref
        if ref is None or key in seen:
            continue
        seen.add(key)
        collapsed.append(
            {key: item[key] for key in _PRESENTED_INVENTORY_COLUMNS if key in item}
        )
        if len(collapsed) >= limit:
            break
    return collapsed
_DEDUP_EDGE_PARTICLES = frozenset("的了着过呢吧吗嘛啊呀啦哦噢喔哇唉哎诶嗯哈")
_DEDUP_METADATA_KEYS = frozenset(
    {
        "source_ref",
        "subject_ref",
        "actor_ref",
        "fact_id",
        "understanding_id",
        "facet",
        "status",
        "privacy_class",
        "occurred_at",
        "updated_at",
        "selected_at",
        "valid_from",
        "valid_to",
        "created_at",
        "authority",
        "epistemic_scope",
        "contract",
        "item_ref",
    }
)
def _extract_item_readable_text(item: object) -> str:
    parts: list[str] = []
    def walk(value: object) -> None:
        if isinstance(value, str):
            text = value.strip()
            if text:
                parts.append(text)
        elif isinstance(value, dict):
            for key, inner in value.items():
                if not isinstance(key, str):
                    continue
                if key in _DEDUP_METADATA_KEYS or key.endswith(
                    ("_ref", "_refs", "_id", "_at", "_hash")
                ):
                    continue
                walk(inner)
        elif isinstance(value, (list, tuple)):
            for inner in value:
                walk(inner)
    walk(item)
    return " ".join(parts)
def _content_ngram_buckets(text: str) -> tuple[frozenset[str], frozenset[str]]:
    if not text or not text.strip():
        return frozenset(), frozenset()
    bigrams: set[str] = set()
    trigrams: set[str] = set()
    for token in _recall_features((text,)):
        if token in _GENERIC_CONVERSATIONAL_NGRAMS:
            continue
        if token[0] in _DEDUP_EDGE_PARTICLES or token[-1] in _DEDUP_EDGE_PARTICLES:
            continue
        if len(token) == 2:
            bigrams.add(token)
        elif len(token) >= 3:
            trigrams.add(token)
    return frozenset(bigrams), frozenset(trigrams)
def _material_list_items(value: object) -> tuple[list[object] | None, bool]:
    if isinstance(value, list):
        return value, False
    if isinstance(value, dict) and isinstance(value.get("items"), list):
        return value["items"], True
    return None, False
def _deduplicate_memory_understandings_against_facts(
    memory_understandings: object,
    relevant_facts: object,
) -> object:
    fact_items, _ = _material_list_items(relevant_facts)
    mu_items, is_dict_wrapper = _material_list_items(memory_understandings)
    if not fact_items or not mu_items:
        return memory_understandings
    fact_buckets = [
        buckets
        for fact in fact_items
        if any(buckets := _content_ngram_buckets(_extract_item_readable_text(fact)))
    ]
    if not fact_buckets:
        return memory_understandings
    kept: list[object] = []
    for item in mu_items:
        mu_bigrams, mu_trigrams = _content_ngram_buckets(_extract_item_readable_text(item))
        if (mu_bigrams or mu_trigrams) and any(
            len(mu_bigrams & fact_bigrams) >= 3 or len(mu_trigrams & fact_trigrams) >= 2
            for fact_bigrams, fact_trigrams in fact_buckets
        ):
            continue
        kept.append(item)
    if is_dict_wrapper and isinstance(memory_understandings, dict):
        return {**memory_understandings, "items": kept}
    return kept
def slice_background_inner_life_snapshot(
    snapshot: Mapping[str, object],
    profile: BackgroundContextProfile,
    *,
    lean_source_inventory: bool = False,
) -> dict[str, object]:
    if not profile.snapshot_material_keys:
        return {
            **dict(snapshot),
            "background_context_profile": profile.profile_id,
        }
    materials = snapshot.get("materials")
    if not isinstance(materials, dict):
        return {
            **dict(snapshot),
            "background_context_profile": profile.profile_id,
        }
    filtered: dict[str, object] = {}
    for key in profile.snapshot_material_keys:
        if key not in materials:
            continue
        value = materials[key]
        if key == "advisories" and "proactive_contact" in profile.purposes:
            items = value.get("items", ()) if isinstance(value, dict) else value
            kept = [item for item in items if isinstance(item, dict)
                    and item.get("kind") == "proactive_self_history"] if isinstance(items, list) else []
            value = {**value, "items": kept} if isinstance(value, dict) else kept
        if (
            key == "memory_understandings"
            and profile.profile_id == "external_perception_attention"
            and "relevant_facts" in filtered
        ):
            value = _deduplicate_memory_understandings_against_facts(
                value,
                filtered["relevant_facts"],
            )
        limit = profile.snapshot_material_limits.get(key)
        if limit is not None:
            value = _limit_material_items(value, limit, key=key)
        filtered[key] = value
    visible_refs = _material_source_refs(filtered)
    selected_recall = filtered.get("selected_recall")
    if isinstance(selected_recall, dict):
        visible_refs.update(ref for ref in selected_recall.get("source_refs", ()) if isinstance(ref, str))
    result = dict(snapshot)
    result["materials"] = _order_materials(filtered)
    result["background_context_profile"] = profile.profile_id
    faculties = snapshot.get("faculties")
    if isinstance(faculties, dict):
        result["faculties"] = _filter_faculties(faculties, set(filtered.keys()))
    source_refs = snapshot.get("source_refs")
    if isinstance(source_refs, list):
        result["source_refs"] = [ref for ref in source_refs if ref in visible_refs]
    source_inventory = snapshot.get("source_inventory")
    if isinstance(source_inventory, list):
        kept = [
            item
            for item in source_inventory
            if isinstance(item, dict) and item.get("source_ref") in visible_refs
        ]
        if profile.compact_source_inventory:
            result["source_inventory"] = collapse_presented_source_inventory(kept,
                preserve_scopes=profile.preserve_inventory_scopes)
        elif profile.omit_inventory_proofs:
            result["source_inventory"] = [
                {key: value for key, value in item.items()
                 if key not in {"content_hash", "direct_source_refs", "authority_refs"}}
                for item in kept
            ]
        elif lean_source_inventory:
            result["source_inventory"] = [
                {key: item[key] for key in _PRESENTED_INVENTORY_COLUMNS if key in item}
                for item in kept
            ]
        else:
            result["source_inventory"] = kept
    return present_inner_life(result)
def slice_background_capsule_context(
    context: Mapping[str, object],
    profile: BackgroundContextProfile,
) -> dict[str, object]:
    if not profile.capsule_slices:
        return {
            **dict(context),
            "background_context_profile": profile.profile_id,
        }
    slices = context.get("slices")
    if not isinstance(slices, dict):
        return {
            **dict(context),
            "background_context_profile": profile.profile_id,
        }
    filtered_slices: dict[str, object] = {}
    for name in profile.capsule_slices:
        lane = slices.get(name)
        if not isinstance(lane, dict):
            continue
        excluded_kinds = dict(profile.capsule_item_exclusions).get(name, frozenset())
        items = lane.get("items")
        if name == "relevant_facts" and profile.capsule_actor_facts_only and isinstance(items, list):
            actor = context.get("actor_ref")
            selected = []
            for item in items:
                value = item.get("value") if isinstance(item, dict) else None
                if isinstance(value, dict):
                    values = value.get("values", value)
                    if isinstance(actor, str) and isinstance(values, dict) and values.get("subject_ref") == actor:
                        selected.append(item)
            lane = {**lane, "items": selected}
        if excluded_kinds and isinstance(items, list):
            lane = {
                **lane,
                "items": [
                    item
                    for item in items
                    if not (
                        isinstance(item, dict)
                        and isinstance(item.get("value"), dict)
                        and item["value"].get("context_kind") in excluded_kinds
                    )
                ],
            }
        limit = profile.capsule_slice_limits.get(name)
        if (
            limit is not None
            and lane.get("availability") == "available"
            and isinstance(lane.get("items"), list)
            and len(lane["items"]) > limit
        ):
            lane = {**lane, "items": lane["items"][:limit]}
        filtered_slices[name] = lane
    ordered_slices = ordered_mapping(
        filtered_slices,
        key_order=_BACKGROUND_CAPSULE_SLICE_ORDER,
    )
    result = dict(context)
    result["slices"] = ordered_slices
    result["background_context_profile"] = profile.profile_id
    return result
def profile_audit_record(profile: BackgroundContextProfile) -> dict[str, object]:
    return {
        "contract": "background-context-profile.3",
        "profile_id": profile.profile_id,
        "snapshot_material_keys": list(profile.snapshot_material_keys),
        "snapshot_material_limits": dict(profile.snapshot_material_limits),
        "capsule_slices": list(profile.capsule_slices),
        "capsule_slice_limits": dict(profile.capsule_slice_limits),
        "capsule_item_exclusions": {
            key: sorted(kinds) for key, kinds in dict(profile.capsule_item_exclusions).items()
        },
        **({"capsule_fact_scope": "actor_only"} if profile.capsule_actor_facts_only else {}),
        **({"inventory_presentation": "source-inventory-by-scope.1"}
           if profile.preserve_inventory_scopes else
           {"inventory_presentation": "source-inventory-without-host-proofs.1"}
           if profile.omit_inventory_proofs else {}),
    }
__all__ = [
    "BACKGROUND_CONTEXT_PROFILE_IDS",
    "BackgroundContextProfile",
    "BackgroundPurpose",
    "REGISTERED_BACKGROUND_PURPOSES",
    "background_context_profile_for_purpose",
    "profile_audit_record",
    "slice_background_capsule_context",
    "slice_background_inner_life_snapshot",
    ]
