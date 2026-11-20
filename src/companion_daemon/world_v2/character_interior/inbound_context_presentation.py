from collections.abc import Mapping
from copy import deepcopy
import json

from ..plugins.affect_relationship import (
    _bp_intensity_label,
    _detelemetrize_inner_moment_bp,
    compact_affect_relationship_slices,
)
from ..plugins.campus_life import (
    _compact_world_consequence_item,
    _deduplicate_rolling_schedule_slices,
    _is_redundant_schedule_placeholder,
    compact_campus_life_slices,
)
from ..plugins.media_embodiment import (
    compact_inbound_media_rows as _plugin_compact_inbound_media_rows,
    compact_media_embodiment_slices,
)
from ..plugins.memory_atlas import _strip_memory_boilerplate_prefix


def _wire(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def pack_literal_rows(items: list[dict[str, object]]) -> dict[str, object] | list[dict[str, object]]:
    if len(items) < 2 or any(not isinstance(item, dict) for item in items):
        return items
    columns = sorted({key for item in items for key in item})
    if not columns:
        return items
    absent = "__absent_cell__"
    raw = _wire(items)
    while absent in raw:
        absent = "_" + absent
    packet = {
        "contract": "literal-row-table.1",
        "columns": columns,
        "stable_rows": [[item.get(key, absent) for key in columns] for item in items],
        "absent_cell": absent,
    }
    if len(_wire(packet)) >= len(raw):
        return items
    if unpack_literal_rows(packet) != items:
        raise ValueError("literal row presentation changed its original value")
    return packet


def unpack_literal_rows(packet: dict[str, object]) -> list[dict[str, object]]:
    if (
        set(packet) != {"contract", "columns", "stable_rows", "absent_cell"}
        or packet["contract"] != "literal-row-table.1"
    ):
        raise ValueError("invalid literal row table")
    columns, rows, absent = packet["columns"], packet["stable_rows"], packet["absent_cell"]
    if (
        not isinstance(columns, list)
        or not columns
        or any(not isinstance(key, str) for key in columns)
        or len(set(columns)) != len(columns)
        or not isinstance(rows, list)
        or not isinstance(absent, str)
        or not absent
        or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)
    ):
        raise ValueError("invalid literal row columns or cells")
    return [
        {key: deepcopy(cell) for key, cell in zip(columns, row, strict=True) if cell != absent}
        for row in rows
    ]


def _flat_record(record: dict[str, object]) -> dict[str, object]:
    flat: dict[str, object] = {}

    def collect(node, path):
        if isinstance(node, dict) and node:
            for key, value in node.items():
                if not isinstance(key, str):
                    raise ValueError("flat record keys must be strings")
                collect(value, (*path, key))
        else:
            pointer = "/" + "/".join(key.replace("~", "~0").replace("/", "~1") for key in path)
            flat[pointer] = deepcopy(node)

    for key, value in record.items():
        collect(value, (key,))
    return flat


def pack_flat_literal_rows(
    items: list[dict[str, object]],
) -> dict[str, object] | list[dict[str, object]]:
    if len(items) < 2 or any(not isinstance(item, dict) for item in items):
        return items
    packet = pack_literal_rows([_flat_record(item) for item in items])
    if isinstance(packet, list):
        return items
    packet["contract"] = "literal-flat-row-table.1"
    if len(_wire(packet)) >= len(_wire(items)):
        return items
    if unpack_flat_literal_rows(packet) != items:
        raise ValueError("flat row presentation changed its original value")
    return packet


def unpack_flat_literal_rows(packet: dict[str, object]) -> list[dict[str, object]]:
    if packet.get("contract") != "literal-flat-row-table.1":
        raise ValueError("invalid flat row table")
    rows = unpack_literal_rows({**packet, "contract": "literal-row-table.1"})
    result = []
    for row in rows:
        record: dict[str, object] = {}
        for pointer, value in row.items():
            if not pointer.startswith("/"):
                raise ValueError("flat row path must be a JSON pointer")
            path = [key.replace("~1", "/").replace("~0", "~") for key in pointer[1:].split("/")]
            node = record
            for key in path[:-1]:
                node = node.setdefault(key, {})
                if not isinstance(node, dict):
                    raise ValueError("flat row paths collide")
            node[path[-1]] = value
        if _flat_record(record) != row:
            raise ValueError("flat row paths are not canonical")
        result.append(record)
    return result


def _ordered(value: Mapping[str, object], first: tuple[str, ...]) -> dict[str, object]:
    return {
        **{key: value[key] for key in first if key in value},
        **{key: child for key, child in value.items() if key not in first},
    }


def _tail(value: dict[str, object], keys: tuple[str, ...]) -> dict[str, object]:
    return {
        **{key: item for key, item in value.items() if key not in keys},
        **{key: value[key] for key in keys if key in value},
    }


def cache_ordered_background_material(material: dict[str, object]) -> dict[str, object]:
    snapshot = material.get("inner_life_snapshot")
    if not isinstance(snapshot, dict):
        return material
    snapshot = dict(snapshot)
    materials = snapshot.get("materials")
    if isinstance(materials, dict) and materials.get("contract") != "shared-string-view.1":
        materials = dict(materials)
        album = materials.get("moments_i_can_share")
        if isinstance(album, dict):
            materials["moments_i_can_share"] = _ordered(album, ("items", "source_refs"))
        bio = materials.get("biographical_context")
        if isinstance(bio, list):
            materials["biographical_context"] = [
                _tail(dict(item), ("logical_at",)) if isinstance(item, dict) else item
                for item in bio
            ]
        sit = materials.get("situation")
        if isinstance(sit, dict):
            materials["situation"] = _tail(dict(sit), ("logical_time",))
        rel = materials.get("relationship")
        if isinstance(rel, dict):
            materials["relationship"] = _tail(dict(rel), ("recent_authored_signals",))
        ordered = _ordered(
            materials,
            (
                "stable_self",
                "routine_background",
                "protagonist_npc_relationships",
                "relevant_facts",
                "private_impressions",
                "memory_understandings",
                "relationship",
                "unresolved",
                "world_planning",
                "remembered_material",
                "perception",
            ),
        )
        snapshot["materials"] = _tail(
            ordered,
            (
                "recent_self_experiences",
                "week_diary",
                "moments_i_can_share",
                "photos_i_shared",
                "historical_activity_intentions",
                "recently_ended_activities",
                "current_activities",
                "planned_activities",
                "pending_world_occurrences",
                "appraisals",
                "affect",
                "biographical_context",
                "automatic_prefetch",
                "selected_recall",
                "我最近留下的",
                "lived_moment",
                "day_sheet",
                "situation",
                "advisories",
                "since_he_last_spoke",
                "logical_time",
                "conversation",
                "recent_dialogue",
            ),
        )
    ordered_snap = _ordered(
        snapshot,
        (
            "contract",
            "authority",
            "actor_ref",
            "world_id",
            "privacy_scope",
            "viewer_scope",
            "availability",
            "context_compiler",
            "snapshot_compiler",
            "materials",
        ),
    )
    ordered_snap = _tail(
        ordered_snap,
        (
            "faculties",
            "background_context_profile",
            "cursor",
            "logical_time",
            "snapshot_id",
            "snapshot_hash",
            "source_inventory",
            "capability_scope",
            "source_refs",
        ),
    )
    return {**material, "inner_life_snapshot": ordered_snap}


def cache_ordered_inbound_material(material: dict[str, object]) -> dict[str, object]:
    result = dict(material)
    snapshot = material.get("inner_life_snapshot")
    if isinstance(snapshot, dict):
        snapshot = dict(snapshot)
        materials = snapshot.get("materials")
        if isinstance(materials, dict):
            if materials.get("contract") != "shared-string-view.1":
                materials = dict(materials)
                album = materials.get("moments_i_can_share")
                if isinstance(album, dict):
                    materials["moments_i_can_share"] = _ordered(album, ("items", "source_refs"))
                ordered_mats = _ordered(
                    materials,
                    (
                        "stable_self",
                        "routine_background",
                        "protagonist_npc_relationships",
                        "week_diary",
                        "world_planning",
                        "unresolved",
                        "relationship",
                        "private_impressions",
                        "memory_understandings",
                        "photos_i_shared",
                        "perception",
                        "capability_evidence",
                        "recent_self_experiences",
                        "moments_i_can_share",
                        "relevant_facts",
                    ),
                )
                bio = ordered_mats.get("biographical_context")
                if isinstance(bio, list):
                    ordered_mats["biographical_context"] = [
                        _tail(dict(item), ("logical_at",)) if isinstance(item, dict) else item
                        for item in bio
                    ]
                sit = ordered_mats.get("situation")
                if isinstance(sit, dict):
                    ordered_mats["situation"] = _tail(dict(sit), ("logical_time",))
                snapshot["materials"] = _tail(
                    ordered_mats,
                    (
                        "appraisals",
                        "affect",
                        "pending_world_occurrences",
                        "recently_ended_activities",
                        "current_activities",
                        "planned_activities",
                        "biographical_context",
                        "remembered_material",
                        "automatic_prefetch",
                        "situation",
                        "day_sheet",
                        "我最近留下的",
                        "since_he_last_spoke",
                        "logical_time",
                        "advisories",
                        "lived_moment",
                        "conversation",
                        "recent_dialogue",
                    ),
                )
        ordered_snap = _ordered(
            snapshot,
            (
                "contract",
                "authority",
                "actor_ref",
                "world_id",
                "privacy_scope",
                "viewer_scope",
                "availability",
                "context_compiler",
                "snapshot_compiler",
                "materials",
            ),
        )
        result["inner_life_snapshot"] = _tail(
            ordered_snap,
            (
                "faculties",
                "capability_scope",
                "cursor",
                "logical_time",
                "snapshot_id",
                "snapshot_hash",
                "source_refs",
            ),
        )
    ordered_top = _ordered(
        result,
        (
            "lived_evidence_scope",
            "expression_capabilities",
            "inner_life_snapshot",
        ),
    )
    return _tail(
        ordered_top,
        (
            "activity_source_rule",
            "context_reading",
            "plan_management",
            "personal_action_evidence",
            "context_window",
            "appraisal_affect_hard_boundaries",
            "expression_hard_boundaries",
            "dialogue_observation_timing",
            "reference_dictionary",
            "request",
            "current_trigger_message",
            "role_result_correction",
        ),
    )


def dialogue_tail_inbound_material(material: dict[str, object]) -> dict[str, object]:
    result = dict(material)
    snapshot = result.get("inner_life_snapshot")
    if isinstance(snapshot, dict):
        snapshot = dict(snapshot)
        materials = snapshot.get("materials")
        if isinstance(materials, dict) and materials.get("contract") != "shared-string-view.1":
            materials = dict(materials)
            dialogue = materials.get("recent_dialogue")
            if isinstance(dialogue, dict) and isinstance(dialogue.get("stable_turns"), list):
                materials["recent_dialogue"] = _tail(
                    dialogue, ("stable_turns", "volatile_last_turn")
                )
            snapshot["materials"] = _tail(
                materials, ("advisories", "lived_moment", "conversation", "recent_dialogue")
            )
        result["inner_life_snapshot"] = _tail(
            snapshot,
            (
                "materials",
                "faculties",
                "capability_scope",
                "cursor",
                "logical_time",
                "snapshot_id",
                "snapshot_hash",
                "source_refs",
            ),
        )
    cur_msg = result.get("current_trigger_message")
    if isinstance(cur_msg, dict) and len(cur_msg) > 1:
        result["current_trigger_message"] = _tail(
            cur_msg,
            (
                "current_inner_moment",
                "epistemic_prior_knowledge_mismatch",
                "qq_expressive_palette",
                "live_chat_window",
                "inbound_bubbles",
                "text",
            ),
        )
    return _tail(
        result,
        (
            "inner_life_snapshot",
            "activity_source_rule",
            "context_reading",
            "plan_management",
            "personal_action_evidence",
            "context_window",
            "appraisal_affect_hard_boundaries",
            "expression_hard_boundaries",
            "dialogue_observation_timing",
            "reference_dictionary",
            "request",
            "current_trigger_message",
            "role_result_correction",
        ),
    )


_WIRE_SCAFFOLDING_DROP_KEYS: frozenset[str] = frozenset(
    {
        "occurrence_entity_revision",
        "source_entity_revision",
        "authority_world_revision",
        "descriptor_world_revision",
        "settled_world_revision",
        "authority_event_ref",
        "descriptor_event_ref",
        "content_id",
        "content_kind",
        "content_ref",
        "source_entity_id",
        "epistemic_scope",
        "delivery_state",
        "sequence",
        "speaker_ref",
        "world_planning",
        "reading_scope",
        "episode_navigation",
        "unreturned_followups",
        "truncated",
        "continuity_reasons",
        "acknowledges_observation_event_refs",
        "channel",
        "attended_context_refs",
        "correction_lineage_refs",
        "behavior_suggestion",
        "proposal_ref",
        "change_id",
        "prehistory",
        "authority",
        "memory_kind",
        "source_slice",
        "subject_refs",
        "recall_count",
        "freshness",
    }
)


def _strip_wire_scaffolding_item(item: object) -> object:
    if not isinstance(item, dict):
        return item
    is_prehistory_item = (
        item.get("epistemic_scope") == "character_prehistory"
        or isinstance(item.get("prehistory"), dict)
        or str(item.get("source_ref") or "").startswith("prehistory-record:")
    )
    cleaned: dict[str, object] = {}
    for key, val in item.items():
        if key in _WIRE_SCAFFOLDING_DROP_KEYS:
            continue
        if (
            key == "scope"
            and val == "role_authored_revisable_understanding_not_world_fact_or_current_emotion"
        ):
            continue
        if (
            key == "text"
            and isinstance(val, str)
            and (
                "[记录时段 " in val
                or "[事件发生时间 " in val
                or "[该经历或信息在World启动前" in val
                or (is_prehistory_item and "知栀" in val)
            )
        ):
            cleaned[key] = _strip_memory_boilerplate_prefix(val, first_person_prehistory=True)
            continue
        if key == "content" and isinstance(val, dict):
            cleaned[key] = _strip_wire_scaffolding_item(val)
        elif key == "source_excerpts" and isinstance(val, list):
            cleaned[key] = [
                {ek: ev for ek, ev in ex.items() if ek not in _WIRE_SCAFFOLDING_DROP_KEYS}
                if isinstance(ex, dict)
                else ex
                for ex in val
            ]
        else:
            cleaned[key] = val
    return cleaned


def _strip_wire_scaffolding_slice(slice_val: object) -> object:
    if isinstance(slice_val, list):
        return [_strip_wire_scaffolding_item(it) for it in slice_val]
    if isinstance(slice_val, dict):
        if isinstance(slice_val.get("items"), list):
            return {
                **{k: v for k, v in slice_val.items() if k not in _WIRE_SCAFFOLDING_DROP_KEYS},
                "items": [_strip_wire_scaffolding_item(it) for it in slice_val["items"]],
            }
        if isinstance(slice_val.get("content"), dict) and isinstance(
            slice_val["content"].get("items"), list
        ):
            return {
                **{k: v for k, v in slice_val.items() if k not in _WIRE_SCAFFOLDING_DROP_KEYS},
                "content": _strip_wire_scaffolding_slice(slice_val["content"]),
            }
    return slice_val


def _deduplicate_memory_understandings(slice_val: object) -> object:
    items = (
        slice_val
        if isinstance(slice_val, list)
        else slice_val.get("items")
        if isinstance(slice_val, dict) and isinstance(slice_val.get("items"), list)
        else None
    )
    if items is None or len(items) < 2:
        return slice_val
    chosen_by_summary: dict[str, tuple[str, int, object]] = {}
    passthrough: list[tuple[int, object]] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            passthrough.append((idx, item))
            continue
        summary = "".join(str(item.get("summary") or "").split())
        if not summary:
            passthrough.append((idx, item))
            continue
        selected_at = str(item.get("selected_at") or "")
        prev = chosen_by_summary.get(summary)
        if prev is None or selected_at > prev[0]:
            pos = prev[1] if prev is not None else idx
            chosen_by_summary[summary] = (selected_at, pos, item)
    deduped_indexed = [*passthrough, *((pos, obj) for _, pos, obj in chosen_by_summary.values())]
    deduped_indexed.sort(key=lambda pair: pair[0])
    deduped = [obj for _, obj in deduped_indexed]
    if isinstance(slice_val, dict):
        return {**slice_val, "items": deduped}
    return deduped


def strip_wire_scaffolding_from_materials(
    mats: dict[str, object],
    slice_keys: tuple[str, ...],
) -> None:
    """Strip internal wire scaffolding keys and near-duplicate understandings across material slices."""
    for slice_key in slice_keys:
        if slice_key in mats:
            mats[slice_key] = _strip_wire_scaffolding_slice(mats[slice_key])
    if "memory_understandings" in mats and "memory_understandings" in slice_keys:
        mats["memory_understandings"] = _deduplicate_memory_understandings(
            mats["memory_understandings"]
        )


def compact_slim4_inbound_wire(material: dict[str, object]) -> dict[str, object]:
    result = dict(material)
    req = result.get("request")
    if isinstance(req, dict):
        result["request"] = {
            k: v
            for k, v in req.items()
            if k not in {"plan_response_input", "model_content_json", "trigger_evidence"}
        }
    cur_msg = result.get("current_trigger_message")
    has_full_inner_moment = (
        isinstance(cur_msg, dict)
        and isinstance(cur_msg.get("current_inner_moment"), str)
        and bool(cur_msg["current_inner_moment"].strip())
    )
    if has_full_inner_moment and isinstance(cur_msg, dict):
        result["current_trigger_message"] = {
            **cur_msg,
            "current_inner_moment": _detelemetrize_inner_moment_bp(
                str(cur_msg["current_inner_moment"])
            ),
        }
    dot = result.get("dialogue_observation_timing")
    if isinstance(dot, dict):
        result["dialogue_observation_timing"] = {
            k: v
            for k, v in dot.items()
            if k not in {"since_my_last_message_human", "seconds_since_latest_companion_turn"}
        }
    snapshot = result.get("inner_life_snapshot")
    if isinstance(snapshot, dict):
        snap_copy = {
            k: v
            for k, v in snapshot.items()
            if k not in {"faculties", "source_refs", "source_inventory"}
        }
        materials = snap_copy.get("materials")
        if isinstance(materials, dict) and materials.get("contract") != "shared-string-view.1":
            mats = dict(materials)
            if "recent_dialogue" in mats and "conversation" in mats:
                mats.pop("conversation", None)
            if has_full_inner_moment and "lived_moment" in mats:
                lm = mats["lived_moment"]
                if isinstance(lm, dict):
                    mats["lived_moment"] = {
                        **{k: v for k, v in lm.items() if k != "current_moment"},
                        "current_moment": "（见末尾 current_trigger_message.current_inner_moment）",
                    }
                elif isinstance(lm, str):
                    mats["lived_moment"] = "（见末尾 current_trigger_message.current_inner_moment）"
            shls = mats.get("since_he_last_spoke")
            if isinstance(shls, dict):
                mats["since_he_last_spoke"] = {
                    sk: sv
                    for sk, sv in shls.items()
                    if sk
                    not in {
                        "prior_silence_human",
                        "silence_before_return_human",
                        "since_my_last_message_human",
                        "seconds_since_latest_companion_turn",
                        "prior_silence_seconds",
                        "silence_before_return_seconds",
                    }
                }
            strip_wire_scaffolding_from_materials(
                mats,
                (
                    "recent_self_experiences",
                    "automatic_prefetch",
                    "remembered_material",
                    "selected_recall",
                    "perception",
                    "week_diary",
                    "world_planning",
                    "memory_understandings",
                    "private_impressions",
                ),
            )
            # Delegate domain-specific slim4 slice compaction to each domain package:
            compact_campus_life_slices(mats)
            compact_affect_relationship_slices(mats)
            compact_media_embodiment_slices(mats)
            has_live_win = bool(
                isinstance(result.get("current_trigger_message"), dict)
                and result["current_trigger_message"].get("live_chat_window")
            )
            rd = mats.get("recent_dialogue")
            if isinstance(rd, dict):
                rd_copy = dict(rd)
                if isinstance(rd_copy.get("stable_turns"), list):
                    st_turns = [_strip_wire_scaffolding_item(t) for t in rd_copy["stable_turns"]]
                    if has_live_win and len(st_turns) > 10:
                        st_turns = st_turns[-10:]
                    rd_copy["stable_turns"] = st_turns
                if isinstance(rd_copy.get("volatile_last_turn"), dict):
                    rd_copy["volatile_last_turn"] = _strip_wire_scaffolding_item(
                        rd_copy["volatile_last_turn"]
                    )
                mats["recent_dialogue"] = rd_copy
            elif isinstance(rd, list):
                rd_list = [_strip_wire_scaffolding_item(t) for t in rd]
                if has_live_win and len(rd_list) > 10:
                    rd_list = rd_list[-10:]
                mats["recent_dialogue"] = rd_list
            snap_copy["materials"] = mats
        result["inner_life_snapshot"] = snap_copy
    return result


def compact_inbound_media_rows(material: dict[str, object]) -> dict[str, object]:
    return _plugin_compact_inbound_media_rows(material, row_packer=pack_literal_rows)
