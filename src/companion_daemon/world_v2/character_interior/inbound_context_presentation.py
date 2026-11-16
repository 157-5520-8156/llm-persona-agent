"""Lossless request ordering for provider prefix caching.

This is a presentation operation before the actual request is hashed, not a
Context compiler or an authority cache. Every value and array order is retained.
Old request/receipt bytes are never reconstructed through this module.
"""

from collections.abc import Mapping
from copy import deepcopy
import json


def _wire(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def pack_literal_rows(items: list[dict[str, object]]) -> dict[str, object] | list[dict[str, object]]:
    """Share field names, keeping every cell (especially selectable refs) literal."""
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
    if set(packet) != {"contract", "columns", "stable_rows", "absent_cell"} or packet["contract"] != "literal-row-table.1":
        raise ValueError("invalid literal row table")
    columns, rows, absent = packet["columns"], packet["stable_rows"], packet["absent_cell"]
    if (not isinstance(columns, list) or not columns
        or any(not isinstance(key, str) for key in columns) or len(set(columns)) != len(columns)
        or not isinstance(rows, list) or not isinstance(absent, str) or not absent
        or any(not isinstance(row, list) or len(row) != len(columns) for row in rows)):
        raise ValueError("invalid literal row columns or cells")
    return [{key: deepcopy(cell) for key, cell in zip(columns, row, strict=True) if cell != absent}
            for row in rows]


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


def pack_flat_literal_rows(items: list[dict[str, object]]) -> dict[str, object] | list[dict[str, object]]:
    """Share nested field names; arrays, text and selectable refs stay literal."""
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


def cache_ordered_background_material(material: dict[str, object]) -> dict[str, object]:
    """Keep ticking situation/time after stable background evidence, losslessly.

    The full situation remains visible. This is byte ordering, not a relevance
    ranking, a remembered response, or permission to reuse an old World view.
    """
    def tail(value: dict[str, object], keys: tuple[str, ...]) -> dict[str, object]:
        return {
            **{key: item for key, item in value.items() if key not in keys},
            **{key: value[key] for key in keys if key in value},
        }

    snapshot = material.get("inner_life_snapshot")
    if not isinstance(snapshot, dict):
        return material
    snapshot = dict(snapshot)
    materials = snapshot.get("materials")
    if isinstance(materials, dict) and materials.get("contract") != "shared-string-view.1":
        materials = dict(materials)
        album = materials.get("moments_i_can_share")
        if isinstance(album, dict):
            materials["moments_i_can_share"] = _ordered(
                album, ("items", "source_refs")
            )
        bio = materials.get("biographical_context")
        if isinstance(bio, list):
            materials["biographical_context"] = [
                tail(dict(item), ("logical_at",)) if isinstance(item, dict) else item
                for item in bio
            ]
        sit = materials.get("situation")
        if isinstance(sit, dict):
            materials["situation"] = tail(dict(sit), ("logical_time",))
        rel = materials.get("relationship")
        if isinstance(rel, dict):
            materials["relationship"] = tail(dict(rel), ("recent_authored_signals",))
        ordered = _ordered(materials, (
            "world_planning", "stable_self", "perception", "routine_background",
            "protagonist_npc_relationships", "relevant_facts", "unresolved",
            "private_impressions", "remembered_material", "memory_understandings",
            "relationship", "recent_self_experiences",
        ))
        snapshot["materials"] = tail(ordered, (
            "week_diary", "moments_i_can_share", "photos_i_shared",
            "historical_activity_intentions", "recently_ended_activities",
            "current_activities", "planned_activities", "pending_world_occurrences",
            "appraisals", "affect", "biographical_context", "automatic_prefetch",
            "selected_recall", "我最近留下的", "lived_moment", "day_sheet",
            "situation", "advisories", "since_he_last_spoke", "logical_time",
            "conversation", "recent_dialogue",
        ))
    ordered_snap = _ordered(snapshot, (
        "contract", "authority", "actor_ref", "world_id", "privacy_scope", "viewer_scope",
        "availability", "context_compiler", "snapshot_compiler", "materials",
    ))
    ordered_snap = tail(ordered_snap, (
        "faculties", "background_context_profile", "cursor", "logical_time",
        "snapshot_id", "snapshot_hash", "source_inventory", "capability_scope", "source_refs",
    ))
    return {**material, "inner_life_snapshot": ordered_snap}


def cache_ordered_inbound_material(material: dict[str, object]) -> dict[str, object]:
    """Put reusable evidence before cursor, inbound text and changing dialogue.

    These priorities describe expected byte stability, never relevance or what
    the character should attend to. A life/state change still changes its value
    and naturally invalidates the corresponding provider prefix.
    """
    def tail(value: dict[str, object], keys: tuple[str, ...]) -> dict[str, object]:
        return {
            **{key: item for key, item in value.items() if key not in keys},
            **{key: value[key] for key in keys if key in value},
        }

    result = dict(material)
    snapshot = material.get("inner_life_snapshot")
    if isinstance(snapshot, dict):
        snapshot = dict(snapshot)
        materials = snapshot.get("materials")
        if isinstance(materials, dict):
            # An existing shared-string packet is opaque here: reordering its
            # dictionary/value independently could destabilize reference names.
            if materials.get("contract") != "shared-string-view.1":
                materials = dict(materials)
                album = materials.get("moments_i_can_share")
                if isinstance(album, dict):
                    materials["moments_i_can_share"] = _ordered(
                        album, ("items", "source_refs")
                    )
                ordered_mats = _ordered(materials, (
                    "stable_self", "routine_background", "protagonist_npc_relationships",
                    "week_diary", "world_planning", "unresolved",
                    "moments_i_can_share", "recent_self_experiences",
                    "recently_ended_activities", "current_activities",
                    "perception", "memory_understandings",
                ))
                bio = ordered_mats.get("biographical_context")
                if isinstance(bio, list):
                    ordered_mats["biographical_context"] = [
                        tail(dict(item), ("logical_at",)) if isinstance(item, dict) else item
                        for item in bio
                    ]
                sit = ordered_mats.get("situation")
                if isinstance(sit, dict):
                    ordered_mats["situation"] = tail(dict(sit), ("logical_time",))
                snapshot["materials"] = tail(ordered_mats, (
                    "recent_self_experiences", "recently_ended_activities",
                    "current_activities", "perception", "memory_understandings",
                    "photos_i_shared",
                    "since_he_last_spoke",
                    "day_sheet", "relationship", "private_impressions", "relevant_facts",
                    "appraisals", "affect", "我最近留下的", "biographical_context",
                    "situation", "logical_time", "capability_evidence",
                    "automatic_prefetch", "remembered_material", "advisories",
                    "lived_moment", "conversation", "recent_dialogue",
                ))
        ordered_snap = _ordered(snapshot, (
            "contract", "authority", "actor_ref", "world_id", "privacy_scope", "viewer_scope",
            "availability", "context_compiler", "snapshot_compiler", "materials",
        ))
        result["inner_life_snapshot"] = tail(
            ordered_snap,
            ("faculties", "capability_scope", "cursor", "logical_time", "snapshot_id", "source_refs"),
        )
    ordered_top = _ordered(result, (
        "lived_evidence_scope", "expression_capabilities",
        "inner_life_snapshot",
    ))
    return tail(ordered_top, (
        "activity_source_rule", "context_reading",
        "plan_management", "personal_action_evidence", "context_window",
        "appraisal_affect_hard_boundaries", "expression_hard_boundaries",
        "dialogue_observation_timing", "reference_dictionary", "request",
        "current_trigger_message", "role_result_correction",
    ))


def dialogue_tail_inbound_material(material: dict[str, object]) -> dict[str, object]:
    """Keep the live conversation and volatile turn envelope at the end of an author request.

    Apply after reference encoding: aliases, source permissions, text and array
    order are unchanged. This only orders object members before request hashing;
    persisted requests and receipts never pass through this presentation step.
    """
    def tail(value: dict[str, object], keys: tuple[str, ...]) -> dict[str, object]:
        return {
            **{key: item for key, item in value.items() if key not in keys},
            **{key: value[key] for key in keys if key in value},
        }

    result = dict(material)
    snapshot = result.get("inner_life_snapshot")
    if isinstance(snapshot, dict):
        snapshot = dict(snapshot)
        materials = snapshot.get("materials")
        if isinstance(materials, dict) and materials.get("contract") != "shared-string-view.1":
            materials = dict(materials)
            dialogue = materials.get("recent_dialogue")
            if isinstance(dialogue, dict) and isinstance(dialogue.get("stable_turns"), list):
                materials["recent_dialogue"] = tail(dialogue, ("stable_turns", "volatile_last_turn"))
            snapshot["materials"] = tail(
                materials, ("advisories", "lived_moment", "conversation", "recent_dialogue")
            )
        result["inner_life_snapshot"] = tail(
            snapshot,
            ("materials", "faculties", "capability_scope", "cursor", "logical_time", "snapshot_id", "source_refs"),
        )
    return tail(result, (
        "inner_life_snapshot", "activity_source_rule", "context_reading",
        "plan_management", "personal_action_evidence", "context_window",
        "appraisal_affect_hard_boundaries", "expression_hard_boundaries",
        "dialogue_observation_timing", "reference_dictionary",
        "request", "current_trigger_message", "role_result_correction",
    ))


_WIRE_SCAFFOLDING_DROP_KEYS: frozenset[str] = frozenset(
    {
        "occurrence_entity_revision",
        "source_entity_revision",
        "authority_world_revision",
        "descriptor_world_revision",
        "settled_world_revision",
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
    }
)


def _strip_wire_scaffolding_item(item: object) -> object:
    if not isinstance(item, dict):
        return item
    cleaned: dict[str, object] = {}
    for key, val in item.items():
        if key in _WIRE_SCAFFOLDING_DROP_KEYS:
            continue
        if key == "source_excerpts" and isinstance(val, list):
            cleaned[key] = [
                {
                    ek: ev
                    for ek, ev in ex.items()
                    if ek not in _WIRE_SCAFFOLDING_DROP_KEYS
                }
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
    if isinstance(slice_val, dict) and isinstance(slice_val.get("items"), list):
        return {
            **{k: v for k, v in slice_val.items() if k not in _WIRE_SCAFFOLDING_DROP_KEYS},
            "items": [_strip_wire_scaffolding_item(it) for it in slice_val["items"]],
        }
    return slice_val


def _bp_intensity_label(raw_digits: str) -> str:
    value = int(raw_digits)
    if value <= 800:
        return "极微"
    if value <= 2000:
        return "略微"
    if value <= 4000:
        return "有些明显"
    if value <= 6000:
        return "较明显"
    if value <= 8000:
        return "偏高"
    return "很强"


def _detelemetrize_inner_moment_bp(raw: str) -> str:
    """Scrub raw xxxxbp coordinate spreadsheets from outbound current_inner_moment."""
    import re

    out = re.sub(
        r"（(?:当前公开阶段=[^；）]+；)?客观关系坐标：亲近\d+bp[^）]*）",
        "",
        raw,
    )
    out = re.sub(
        r"(?:当前公开阶段=[^；。]+；)?当前关系状态坐标：亲近\d+bp[^。；]*",
        "关系体感见 context_window.core_life_atlas",
        out,
    )
    out = re.sub(
        r"(\s*)\((\d+)bp\)|(\s*)(\d+)bp",
        lambda m: (
            f"{m.group(1)}({_bp_intensity_label(m.group(2))})"
            if m.group(2) is not None
            else f"{m.group(3)}{_bp_intensity_label(m.group(4))}"
        ),
        out,
    )
    return out


def _compact_world_consequence_item(
    item: object,
    *,
    seen_env_texts: set[str],
) -> object:
    if not isinstance(item, dict):
        return item
    out = dict(item)
    content = out.get("content")
    wc = (
        content.get("world_consequence")
        if isinstance(content, dict) and isinstance(content.get("world_consequence"), dict)
        else out.get("world_consequence")
        if isinstance(out.get("world_consequence"), dict)
        else None
    )
    if not isinstance(wc, dict):
        return out
    wc_copy = dict(wc)
    for sub_key in ("environment", "authorized_attempt_result"):
        sub = wc_copy.get(sub_key)
        if isinstance(sub, dict):
            sub_copy = {k: v for k, v in sub.items() if k != "proof_refs"}
            if sub_key == "environment" and isinstance(sub_copy.get("text"), str):
                env_txt = sub_copy["text"].strip()
                if len(env_txt) >= 60:
                    if env_txt in seen_env_texts:
                        sub_copy["text"] = "（同近期日程记录）"
                    else:
                        seen_env_texts.add(env_txt)
            wc_copy[sub_key] = sub_copy
    if isinstance(content, dict) and "world_consequence" in content:
        out["content"] = {**content, "world_consequence": wc_copy}
    else:
        out["world_consequence"] = wc_copy
    return out


def _deduplicate_rolling_schedule_slices(mats: dict[str, object]) -> None:
    seen_env_texts: set[str] = set()
    for slice_key in ("recent_self_experiences", "week_diary", "world_planning"):
        raw_slice = mats.get(slice_key)
        if isinstance(raw_slice, list):
            mats[slice_key] = [
                _compact_world_consequence_item(it, seen_env_texts=seen_env_texts)
                for it in raw_slice
            ]
        elif isinstance(raw_slice, dict) and isinstance(raw_slice.get("items"), list):
            mats[slice_key] = {
                **raw_slice,
                "items": [
                    _compact_world_consequence_item(it, seen_env_texts=seen_env_texts)
                    for it in raw_slice["items"]
                ],
            }


def compact_slim4_inbound_wire(material: dict[str, object]) -> dict[str, object]:
    """Zero-amnesia wire deduplication & de-telemetry for slim4/v25 outbound payloads.

    Eliminates duplicate host echoes (request.plan_response_input, faculties,
    snapshot.source_refs, duplicate conversation/lived_moment mirrors), raw
    xxxxbp telemetry, and internal plumbing keys while preserving 100% of
    autobiographical memories, experiences, dialogue turns, source handles,
    and explicit KV-cache split anchors (`since_he_last_spoke`).
    """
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
            if k not in {"faculties", "source_refs"}
        }
        materials = snap_copy.get("materials")
        if isinstance(materials, dict) and materials.get("contract") != "shared-string-view.1":
            mats = dict(materials)
            # Deduplicate verbatim conversation mirror when recent_dialogue is already present
            if "recent_dialogue" in mats and "conversation" in mats:
                mats.pop("conversation", None)
            # Deduplicate 2.2KB lived_moment mirror when current_trigger_message.current_inner_moment carries it
            if has_full_inner_moment and "lived_moment" in mats:
                lm = mats["lived_moment"]
                if isinstance(lm, dict):
                    mats["lived_moment"] = {
                        **{k: v for k, v in lm.items() if k != "current_moment"},
                        "current_moment": "（见末尾 current_trigger_message.current_inner_moment）",
                    }
                elif isinstance(lm, str):
                    mats["lived_moment"] = "（见末尾 current_trigger_message.current_inner_moment）"
            # Strip raw *_bp spreadsheet variables from relationship items (felt sense is in core_life_atlas)
            rel_val = mats.get("relationship")
            if isinstance(rel_val, list):
                mats["relationship"] = [
                    {rk: rv for rk, rv in ritem.items() if rk != "variables"}
                    if isinstance(ritem, dict)
                    else ritem
                    for ritem in rel_val
                ]
            elif isinstance(rel_val, dict):
                if isinstance(rel_val.get("items"), list):
                    mats["relationship"] = {
                        **rel_val,
                        "items": [
                            {rk: rv for rk, rv in ritem.items() if rk != "variables"}
                            if isinstance(ritem, dict)
                            else ritem
                            for ritem in rel_val["items"]
                        ],
                    }
                else:
                    mats["relationship"] = {
                        rk: rv for rk, rv in rel_val.items() if rk != "variables"
                    }
            # Keep `since_he_last_spoke` key for Qwen explicit KV-cache breakpoint, strip nagging human counters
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
            for slice_key in (
                "recent_self_experiences",
                "automatic_prefetch",
                "remembered_material",
                "selected_recall",
                "perception",
                "week_diary",
                "world_planning",
            ):
                if slice_key in mats:
                    mats[slice_key] = _strip_wire_scaffolding_slice(mats[slice_key])
            _deduplicate_rolling_schedule_slices(mats)
            rd = mats.get("recent_dialogue")
            if isinstance(rd, dict):
                rd_copy = dict(rd)
                if isinstance(rd_copy.get("stable_turns"), list):
                    rd_copy["stable_turns"] = [
                        _strip_wire_scaffolding_item(t) for t in rd_copy["stable_turns"]
                    ]
                if isinstance(rd_copy.get("volatile_last_turn"), dict):
                    rd_copy["volatile_last_turn"] = _strip_wire_scaffolding_item(
                        rd_copy["volatile_last_turn"]
                    )
                mats["recent_dialogue"] = rd_copy
            snap_copy["materials"] = mats
        result["inner_life_snapshot"] = snap_copy
    return result


def compact_inbound_media_rows(material: dict[str, object]) -> dict[str, object]:
    """Lossless transport of the album, including all unavailable/expired entries."""
    snapshot = material.get("inner_life_snapshot")
    if not isinstance(snapshot, dict):
        return material
    materials = snapshot.get("materials")
    album = materials.get("moments_i_can_share") if isinstance(materials, dict) else None
    items = album.get("items") if isinstance(album, dict) else None
    if not isinstance(items, list):
        return material
    packed = pack_literal_rows(items)
    if isinstance(packed, list):
        return material
    return {**material, "inner_life_snapshot": {**snapshot, "materials": {
        **materials, "moments_i_can_share": {**album, "items": packed},
    }}}
