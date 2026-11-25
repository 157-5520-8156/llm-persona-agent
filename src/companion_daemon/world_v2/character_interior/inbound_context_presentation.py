from collections.abc import Mapping
from copy import deepcopy
from datetime import datetime
import json
import re
from zoneinfo import ZoneInfo

_SHANGHAI_TZ = ZoneInfo("Asia/Shanghai")


_DAY_SHEET_LOCAL_CLOCK_RE = re.compile(r"[，,]\s*当地\d{1,2}:\d{2}")
_DAY_SHEET_BARE_CLOCK_RE = re.compile(r"\s*当地\d{1,2}:\d{2}")


def _stabilize_slim4_day_sheet(value: object) -> object:
    """Strip volatile minute-level local clock ('当地HH:MM') from slim4 day_sheet.

    Exact local HH:MM is already carried at the volatile tail in
    ``logical_time`` and ``current_trigger_message.current_inner_moment``, so
    keeping ``day_sheet`` date/weekday-only preserves multi-minute KV prefix
    cache sharing across consecutive turns.
    """
    if not isinstance(value, str):
        return value
    cleaned = _DAY_SHEET_LOCAL_CLOCK_RE.sub("", value)
    cleaned = _DAY_SHEET_BARE_CLOCK_RE.sub("", cleaned).strip()
    return cleaned or value


def _recorded_second(raw: object) -> datetime | None:
    if isinstance(raw, datetime):
        return raw if raw.tzinfo is not None else None
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None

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
            ),
        )
        snapshot["materials"] = _tail(
            ordered,
            (
                "world_planning",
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
                "biographical_context",
                "day_sheet",
                "remembered_material",
                "automatic_prefetch",
                "selected_recall",
                "perception",
                "situation",
                "affect",
                "我最近留下的",
                "lived_moment",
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
                        "memory_understandings",
                        "capability_evidence",
                        "recent_self_experiences",
                        "relevant_facts",
                        "private_impressions",
                        "appraisals",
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
                        "photos_i_shared",
                        "moments_i_can_share",
                        "pending_world_occurrences",
                        "recently_ended_activities",
                        "current_activities",
                        "planned_activities",
                        "biographical_context",
                        "day_sheet",
                        "remembered_material",
                        "automatic_prefetch",
                        "perception",
                        "situation",
                        "affect",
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
            "plan_management",
            "personal_action_evidence",
            "inner_life_snapshot",
        ),
    )
    return _tail(
        ordered_top,
        (
            "activity_source_rule",
            "context_reading",
            "context_window",
            "appraisal_affect_hard_boundaries",
            "expression_hard_boundaries",
            "dialogue_observation_timing",
            "reference_dictionary",
            "request",
            "current_trigger_message",
            "momentary_flash",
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
                "counterpart_rhythm_contrast",
                "qq_expressive_palette",
                "live_chat_window",
                "inbound_bubble_ids",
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
            "context_window",
            "appraisal_affect_hard_boundaries",
            "expression_hard_boundaries",
            "dialogue_observation_timing",
            "reference_dictionary",
            "request",
            "current_trigger_message",
            "momentary_flash",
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
        "confidence_bp",
        "context_source_refs",
        "predecessor_refs",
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


def _short_iso_stamp(raw: object) -> str:
    dt = _recorded_second(raw)
    if dt is not None:
        return dt.astimezone(_SHANGHAI_TZ).strftime("%m-%d %H:%M")
    txt = str(raw or "").strip()
    if len(txt) >= 16 and "T" in txt:
        return txt[5:16].replace("T", " ")
    if len(txt) >= 10:
        return txt[5:10]
    return ""


def _short_local_hhmm(raw: object) -> str:
    dt = _recorded_second(raw)
    if dt is not None:
        return dt.astimezone(_SHANGHAI_TZ).strftime("%H:%M")
    txt = str(raw or "").strip()
    if len(txt) >= 16 and "T" in txt:
        return txt[11:16]
    return ""


def _resolve_ref_tag(ref: object, ref_to_alias: Mapping[str, str]) -> str:
    raw = str(ref or "").strip()
    if not raw:
        return ""
    return ref_to_alias.get(raw, raw)


def _extract_experience_prose(item: Mapping[str, object]) -> str:
    parts: list[str] = []
    text = str(item.get("text") or "").strip()
    if text:
        parts.append(text)
    container = item.get("content") if isinstance(item.get("content"), Mapping) else item
    wc = container.get("world_consequence") if isinstance(container, Mapping) else None
    if isinstance(wc, Mapping):
        for sub_key in ("environment", "authorized_attempt_result"):
            sub = wc.get(sub_key)
            if isinstance(sub, Mapping):
                st = str(sub.get("text") or "").strip()
                if st and st not in parts:
                    parts.append(st)
    cr = container.get("character_response") if isinstance(container, Mapping) else None
    if isinstance(cr, Mapping):
        rt = str(cr.get("response_text") or cr.get("text") or "").strip()
        if rt and rt not in parts:
            parts.append(rt)
    return " / ".join(parts)


def _compact_expression_capabilities_for_slim4(caps: Mapping[str, object]) -> dict[str, object]:
    out: dict[str, object] = {}
    for k, v in caps.items():
        if k in {"profile_id", "private_turn_state_mode"}:
            continue
        if k in {"reaction_options", "sticker_options"} and isinstance(v, list):
            compact_map: dict[str, str] = {}
            for opt in v:
                if not isinstance(opt, Mapping):
                    continue
                oid = str(opt.get("option_id") or opt.get("id") or "").strip()
                if not oid:
                    continue
                label = str(opt.get("label") or "").strip()
                extra = str(opt.get("meaning") or opt.get("description") or opt.get("cue") or "").strip()
                # Strip multi-sentence visual-scene essays ("[画面:...]") to keep sticker menus light
                if "[画面:" in label:
                    label = label.split("[画面:", 1)[0].strip()
                if "[画面:" in extra:
                    extra = extra.split("[画面:", 1)[0].strip()
                if extra and label and extra != label and len(extra) <= 14:
                    compact_map[oid] = f"{label}·{extra}"
                else:
                    compact_map[oid] = label or extra or oid
            out[k] = compact_map if compact_map else v
        elif k in {"reaction_options", "sticker_options"} and isinstance(v, Mapping):
            compact_dict: dict[str, str] = {}
            for oid, desc in v.items():
                oid_s = str(oid or "").strip()
                if not oid_s:
                    continue
                d_s = str(desc or "").strip()
                if "[画面:" in d_s:
                    d_s = d_s.split("[画面:", 1)[0].strip()
                compact_dict[oid_s] = d_s or oid_s
            out[k] = compact_dict if compact_dict else v
        else:
            out[k] = v
    return out


def _project_slim4_materials_to_chinese(
    mats: dict[str, object],
    *,
    ref_to_alias: Mapping[str, str],
    logical_time: object = None,
) -> None:
    """Project verbose nested JSON material slices into clean Chinese notes with inline [Sxx] anchors.

    Preserves automatic_prefetch / selected_recall dict items (for visible_recall_sources),
    recent_dialogue stable_turns/volatile_last_turn dicts (for fuzzy_trace_hygiene),
    and dict-shaped week_diary/world_planning synthetic fixtures.
    """
    # 1. stable_self: strip raw English psychometric trait_axes/value_bp JSON while preserving identity_summary/text
    ss_val = mats.get("stable_self")
    if isinstance(ss_val, list):
        kept_ss: list[object] = []
        for item in ss_val:
            if not isinstance(item, dict):
                kept_ss.append(item)
                continue
            cleaned_ss = {
                k: v
                for k, v in item.items()
                if k not in {"slow_evolving", "privacy_class", "authority", "contract"}
            }
            if cleaned_ss and set(cleaned_ss) != {"source_ref"}:
                kept_ss.append(cleaned_ss)
        if kept_ss:
            mats["stable_self"] = kept_ss
        else:
            mats.pop("stable_self", None)

    # 2. routine_background: flatten daily_habits JSON -> single crisp Chinese line
    rb_val = mats.get("routine_background")
    if isinstance(rb_val, dict) and isinstance(rb_val.get("daily_habits"), list):
        habit_parts: list[str] = []
        for h in rb_val["daily_habits"]:
            if not isinstance(h, Mapping):
                continue
            title = str(h.get("title") or "").strip()
            if not title:
                continue
            sh = h.get("starts_hour")
            eh = h.get("ends_hour")
            loc = str(h.get("location") or "").strip()
            slot = f"{sh}-{eh}点 " if sh is not None and eh is not None else ""
            loc_str = f"({loc})" if loc else ""
            habit_parts.append(f"{slot}{title}{loc_str}")
        if habit_parts:
            mats["routine_background"] = "平时作息背景（非今日记录）：" + "；".join(habit_parts)

    # 3. protagonist_npc_relationships: compact to cache-stable Chinese lines (no volatile Sxx in prefix)
    npc_val = mats.get("protagonist_npc_relationships")
    if isinstance(npc_val, list) and npc_val and all(isinstance(x, Mapping) for x in npc_val):
        npc_lines: list[str] = []
        for x in npc_val:
            subj = str(x.get("subject_ref") or "").strip()
            stage = str(x.get("stage") or "").strip()
            note = str(x.get("summary") or x.get("note") or "").strip()
            body = f"{subj}({stage})" + (f"：{note}" if note else "")
            if subj or note:
                npc_lines.append(body)
        if npc_lines:
            mats["protagonist_npc_relationships"] = npc_lines

    # 4. recent_self_experiences: flatten nested world_consequence JSON -> cache-stable Chinese lines
    rse_val = mats.get("recent_self_experiences")
    rse_items = (
        rse_val.get("items")
        if isinstance(rse_val, dict) and isinstance(rse_val.get("items"), list)
        else rse_val
        if isinstance(rse_val, list)
        else None
    )
    if isinstance(rse_items, list) and rse_items:
        exp_lines: list[str] = []
        for it in rse_items:
            if not isinstance(it, Mapping):
                exp_lines.append(str(it))
                continue
            body = _extract_experience_prose(it)
            if not body or body == "（同近期日程记录）":
                continue
            stamp = _short_iso_stamp(it.get("settled_at") or it.get("occurred_at"))
            hdr = f"[{stamp}] " if stamp else ""
            unshared = "（未在聊天提过）" if it.get("shared_in_chat") is False else ""
            exp_lines.append(f"{hdr}{body}{unshared}")
        if exp_lines:
            mats["recent_self_experiences"] = exp_lines

    # 5. week_diary: flatten to cache-stable Chinese lines
    wd_val = mats.get("week_diary")
    if isinstance(wd_val, list) and wd_val and any(
        isinstance(d, Mapping) and ("readings" in d or "date" in d) for d in wd_val
    ):
        diary_lines: list[str] = []
        for day in wd_val:
            if not isinstance(day, Mapping):
                continue
            date_s = str(day.get("date") or "").strip()
            for ln in day.get("lines") or ():
                if isinstance(ln, str) and ln.strip():
                    diary_lines.append(f"[{date_s}] {ln.strip()}" if date_s else ln.strip())
            for r in day.get("readings") or ():
                if not isinstance(r, Mapping):
                    continue
                body = _extract_experience_prose(r)
                if not body or body == "（同近期日程记录）":
                    continue
                hdr = f"[{date_s}] " if date_s else ""
                unshared = "（未在聊天提过）" if r.get("shared_in_chat") is False else ""
                diary_lines.append(f"{hdr}{body}{unshared}")
        if diary_lines:
            mats["week_diary"] = diary_lines
        else:
            mats.pop("week_diary", None)

    # 6. relevant_facts: flatten verbose fact dicts -> cache-stable Chinese lines (fixed stamp avoids hourly KV bust)
    rf_val = mats.get("relevant_facts")
    if isinstance(rf_val, list) and rf_val and all(isinstance(f, Mapping) for f in rf_val):
        fact_lines: list[str] = []
        for f in rf_val:
            txt = str(f.get("source_excerpt") or f.get("value") or f.get("summary") or "").strip()
            if not txt:
                continue
            subj = str(f.get("subject_ref") or "")
            who = "对方" if subj.startswith("user:") else ("我" if subj == "agent:companion" else subj)
            stamp = _short_iso_stamp(f.get("occurred_at") or f.get("updated_at") or f.get("created_at"))
            if not stamp:
                stamp = str(f.get("occurred_age") or "").strip()
            meta = "·".join(b for b in (who, stamp) if b)
            fact_lines.append(f"[{meta}] {txt}" if meta else txt)
        if fact_lines:
            mats["relevant_facts"] = fact_lines

    # 7. private_impressions: flatten verbose impression dicts -> cache-stable Chinese lines (fixed stamp avoids hourly KV bust)
    pi_val = mats.get("private_impressions")
    pi_items = (
        pi_val.get("items")
        if isinstance(pi_val, dict) and isinstance(pi_val.get("items"), list)
        else pi_val
        if isinstance(pi_val, list)
        else None
    )
    if isinstance(pi_items, list) and pi_items and all(isinstance(p, Mapping) for p in pi_items):
        imp_lines: list[str] = []
        for p in pi_items:
            body = str(p.get("reflection_summary") or p.get("summary") or "").strip()
            if not body:
                continue
            stamp = _short_iso_stamp(
                p.get("recorded_at")
                or p.get("created_at")
                or p.get("last_supported")
                or p.get("first_seen")
            )
            imp_lines.append(f"[{stamp}] {body}" if stamp else body)
        if imp_lines:
            mats["private_impressions"] = imp_lines

    # 8. appraisals: flatten literal-row-table OR live list[dict] -> cache-stable Chinese lines
    ap_val = mats.get("appraisals")
    if isinstance(ap_val, Mapping) and isinstance(ap_val.get("stable_rows"), list):
        cols = ap_val.get("columns") if isinstance(ap_val.get("columns"), list) else []
        read_i = cols.index("readings") if "readings" in cols else -1
        ap_lines: list[str] = []
        ap_rows: list[object] = list(ap_val["stable_rows"])
        if isinstance(ap_val.get("volatile_last_row"), list):
            ap_rows.append(ap_val["volatile_last_row"])
        for row in ap_rows:
            if not isinstance(row, list):
                continue
            meanings: list[str] = []
            if 0 <= read_i < len(row) and isinstance(row[read_i], list):
                for rd in row[read_i]:
                    if isinstance(rd, list) and rd and isinstance(rd[0], str) and rd[0].strip():
                        meanings.append(rd[0].strip())
                    elif isinstance(rd, Mapping) and isinstance(rd.get("meaning"), str):
                        meanings.append(rd["meaning"].strip())
            if meanings:
                ap_lines.append("；".join(meanings))
        if ap_lines:
            mats["appraisals"] = ap_lines
    elif isinstance(ap_val, list) and ap_val and all(isinstance(a, Mapping) for a in ap_val):
        ap_lines = []
        seen_m: set[str] = set()
        for ap_item in ap_val:
            meanings = []
            for h in ap_item.get("hypotheses") or ():
                if isinstance(h, Mapping):
                    mtxt = str(h.get("meaning") or "").strip()
                    if mtxt and mtxt not in seen_m:
                        seen_m.add(mtxt)
                        meanings.append(mtxt)
            if not meanings and isinstance(ap_item.get("meaning"), str):
                mtxt = ap_item["meaning"].strip()
                if mtxt and mtxt not in seen_m:
                    seen_m.add(mtxt)
                    meanings.append(mtxt)
            if meanings:
                ap_lines.append("；".join(meanings))
        if ap_lines:
            mats["appraisals"] = ap_lines

    # 9. biographical_context: flatten tags & nested coordinate dicts -> clean Chinese summary
    bio_val = mats.get("biographical_context")
    if isinstance(bio_val, list) and bio_val and all(isinstance(b, Mapping) for b in bio_val):
        bio_lines: list[str] = []
        for b in bio_val:
            head_bits: list[str] = []
            if b.get("age") is not None:
                head_bits.append(f"{b['age']}岁")
            if b.get("academic_year") is not None:
                head_bits.append(f"大{b['academic_year']}")
            season_map = {"spring": "春季", "summer": "夏季", "autumn": "秋季", "winter": "冬季"}
            phase_map = {"term": "学期中", "break": "假期"}
            if b.get("season"):
                head_bits.append(season_map.get(str(b["season"]), str(b["season"])))
            if b.get("academic_phase"):
                head_bits.append(phase_map.get(str(b["academic_phase"]), str(b["academic_phase"])))
            now_bio_dt = _recorded_second(logical_time or b.get("logical_at"))
            coords_out: list[str] = []
            for c in b.get("settled_biographical_coordinates") or ():
                if isinstance(c, Mapping):
                    cs = str(c.get("summary") or "").strip()
                    if cs:
                        c_settled_dt = _recorded_second(c.get("settled_at"))
                        c_tags = [
                            str(t).lower()
                            for t in (c.get("context_tags") if isinstance(c.get("context_tags"), (list, tuple)) else ())
                            if isinstance(t, str)
                        ]
                        c_is_closed = any(
                            t.endswith(("_closed", "_confirmed", "_completed", "_settled", "_resolved"))
                            for t in c_tags
                        ) or any(m in cs for m in ("已关闭", "不再处于待确认"))
                        if (
                            c_is_closed
                            and c_settled_dt is not None
                            and now_bio_dt is not None
                            and (now_bio_dt - c_settled_dt).total_seconds() > 14 * 86400
                        ):
                            continue
                        unshared = "（未在聊天提过）" if c.get("shared_in_chat") is False else ""
                        coords_out.append(cs + unshared)
            line = "·".join(head_bits)
            if coords_out:
                coord_block = "既往已落定背景（内含相对时间词均为当时记录，非今天）：" + "；".join(coords_out)
                line = (line + "；" if line else "") + coord_block
            if line:
                bio_lines.append(line)
        if bio_lines:
            mats["biographical_context"] = bio_lines

    # 10. photos_i_shared: deduplicate about/line -> cache-stable Chinese line (no volatile Sxx)
    pis_val = mats.get("photos_i_shared")
    if isinstance(pis_val, list) and pis_val and all(isinstance(p, Mapping) for p in pis_val):
        photo_lines: list[str] = []
        for p in pis_val:
            body = str(p.get("line") or p.get("about") or "").strip()
            if body:
                photo_lines.append(body)
        if photo_lines:
            mats["photos_i_shared"] = photo_lines

    # 11. perception: keep minimal cache-stable dict {text} (no volatile Sxx alias in prefix)
    perc_val = mats.get("perception")
    if isinstance(perc_val, list):
        compact_perc: list[object] = []
        for p in perc_val:
            if not isinstance(p, Mapping):
                compact_perc.append(p)
                continue
            summary = str(p.get("licensed_summary") or p.get("summary") or p.get("headline") or "").strip()
            if not summary:
                summary = str(p.get("text") or "").strip()
            entry: dict[str, object] = {}
            if summary:
                entry["text"] = summary
            elif p.get("headline"):
                entry["headline"] = p["headline"]
            compact_perc.append(entry if entry else p)
        mats["perception"] = compact_perc

    # 12. moments_i_can_share: collapse empty items list; compact non-empty items losslessly
    moms_val = mats.get("moments_i_can_share")
    if isinstance(moms_val, dict) and isinstance(moms_val.get("items"), list):
        if not moms_val["items"]:
            mats["moments_i_can_share"] = {"available_count": int(moms_val.get("available_count") or 0)}
        else:
            compact_moms: list[object] = []
            for item in moms_val["items"]:
                if not isinstance(item, Mapping):
                    compact_moms.append(item)
                    continue
                entry_m: dict[str, object] = {}
                for keep_k in ("candidate_id", "source_ref", "photo_in_hand", "hold_reason"):
                    if keep_k in item and item[keep_k] is not None:
                        entry_m[keep_k] = item[keep_k]
                wh = str(item.get("what_happened") or "").strip()
                if wh:
                    entry_m["what_happened"] = (wh[:120].rstrip("，、 ") + "…") if len(wh) > 120 else wh
                compact_moms.append(entry_m if entry_m else item)
            mats["moments_i_can_share"] = {
                "items": compact_moms,
                **{k: v for k, v in moms_val.items() if k not in ("items", "now")},
                **({"now": moms_val["now"]} if "now" in moms_val else {}),
            }

    # 12b. affect: keep all episode_id / component_id / dimension / intensity_bp arteries, drop empty plumbing
    aff_val = mats.get("affect")
    if isinstance(aff_val, list) and aff_val and all(isinstance(a, Mapping) for a in aff_val):
        compact_aff: list[dict[str, object]] = []
        for a in aff_val:
            cleaned_a: dict[str, object] = {}
            for ak, av in a.items():
                if ak == "entity_revision":
                    continue
                if ak in {"expression_history_refs", "resolution_refs"} and av == []:
                    continue
                cleaned_a[ak] = av
            compact_aff.append(cleaned_a)
        mats["affect"] = compact_aff

    # 12c. capability_evidence: strip raw 64-char SHA-256 payload_hash hex strings (zero meaning to character)
    ce_val = mats.get("capability_evidence")
    if isinstance(ce_val, list) and ce_val and all(isinstance(c, Mapping) for c in ce_val):
        mats["capability_evidence"] = [
            {ck: cv for ck, cv in c.items() if ck != "payload_hash"}
            for c in ce_val
        ]

    # 13. automatic_prefetch: trim 130-char boilerplate header while keeping items dicts intact for visible_recall_sources
    apref = mats.get("automatic_prefetch")
    if isinstance(apref, dict) and "how_this_came_to_mind" in apref:
        mats["automatic_prefetch"] = {
            **apref,
            "how_this_came_to_mind": (
                "此刻被勾起的旧记忆（仅作大意底色，聊起时用自己大白话随口带过，勿照搬书面描写；标有 already_mentioned_just_now 的刚才已经提过，不必反复重讲）"
            ),
        }


def _compact_recent_dialogue_turn(item: object, ref_to_alias: Mapping[str, str]) -> object:
    del ref_to_alias
    if not isinstance(item, Mapping):
        return item
    out: dict[str, object] = {}
    if "speaker" in item:
        out["speaker"] = item["speaker"]
    if "text" in item:
        raw_txt = item["text"]
        if isinstance(raw_txt, str):
            stripped = raw_txt.strip()
            if (stripped.startswith("{") and stripped.endswith("}")) or stripped.startswith("[CQ:"):
                from .fuzzy_trace_hygiene import prettify_dialogue_history_text

                out["text"] = prettify_dialogue_history_text(raw_txt)
            else:
                out["text"] = raw_txt
        else:
            out["text"] = raw_txt
    at = _short_iso_stamp(item.get("occurred_at"))
    if at:
        out["at"] = at
    reply_mid = item.get("reply_message_id")
    if isinstance(reply_mid, str) and reply_mid.strip():
        out["msg_id"] = reply_mid.strip()
    if item.get("attachment_refs"):
        out["attachment_refs"] = item["attachment_refs"]
    if item.get("reply_to_message_id"):
        out["reply_to"] = item["reply_to_message_id"]
    return out if out else item


_LEADING_STAMP_RE = re.compile(r"^\[(\d{2,4}-\d{2}(?:-\d{2})?(?:\s+\d{2}:\d{2})?)\]")


def _item_recency_stamp(item: object) -> str:
    if isinstance(item, Mapping):
        for key in ("ended_at", "settled_at", "occurred_to", "occurred_at", "completed_at", "date"):
            val = item.get(key)
            if isinstance(val, str) and val.strip():
                return val.strip()
        return ""
    if isinstance(item, str):
        m = _LEADING_STAMP_RE.match(item.strip())
        if m:
            return m.group(1)
    return ""


def _keep_most_recent_items(
    items: list[object],
    limit: int,
    *,
    default_tail: bool,
) -> list[object]:
    if limit <= 0:
        return []
    if len(items) <= limit:
        return items
    stamps = [_item_recency_stamp(it) for it in items]
    if sum(1 for st in stamps if st) >= 2:
        ranked = sorted(
            range(len(items)),
            key=lambda idx: (stamps[idx], idx),
            reverse=True,
        )
        chosen = sorted(ranked[:limit])
        return [items[idx] for idx in chosen]
    return items[-limit:] if default_tail else items[:limit]


def _prune_high_arousal_neutral_clutter(mats: dict[str, object]) -> None:
    """Symmetrically prune low-salience background clutter during high live arousal (>= 5000bp).

    Driven strictly by peak_arousal_bp across all 14 emotions (positive & negative identically).
    Never removes or alters stable_self, relationship, relevant_facts, affect, day_sheet,
    recent_dialogue, conversation, memory_understandings, or current_activities.
    """
    from ..plugins.affect_relationship.walking_in import compute_peak_arousal_bp

    peak_arousal_bp = compute_peak_arousal_bp(mats.get("affect"))
    if peak_arousal_bp < 5_000:
        return

    if "week_diary" in mats:
        if peak_arousal_bp >= 5_500:
            mats.pop("week_diary", None)
        else:
            wd = mats["week_diary"]
            if isinstance(wd, list):
                mats["week_diary"] = _keep_most_recent_items(wd, 1, default_tail=True)
            elif isinstance(wd, dict) and isinstance(wd.get("items"), list):
                mats["week_diary"] = {
                    **wd,
                    "items": _keep_most_recent_items(wd["items"], 1, default_tail=True),
                }

    rse = mats.get("recent_self_experiences")
    if isinstance(rse, list):
        mats["recent_self_experiences"] = _keep_most_recent_items(rse, 3, default_tail=False)
    elif isinstance(rse, dict) and isinstance(rse.get("items"), list):
        mats["recent_self_experiences"] = {
            **rse,
            "items": _keep_most_recent_items(rse["items"], 3, default_tail=False),
        }

    rea = mats.get("recently_ended_activities")
    if isinstance(rea, list):
        mats["recently_ended_activities"] = _keep_most_recent_items(rea, 2, default_tail=True)
    elif isinstance(rea, dict) and isinstance(rea.get("items"), list):
        mats["recently_ended_activities"] = {
            **rea,
            "items": _keep_most_recent_items(rea["items"], 2, default_tail=True),
        }


def compact_slim4_inbound_wire(material: dict[str, object]) -> dict[str, object]:
    result = dict(material)
    # Build canonical_ref -> Sxx alias map once from expression_hard_boundaries
    ehb_raw = result.get("expression_hard_boundaries")
    ref_to_alias: dict[str, str] = {}
    if isinstance(ehb_raw, Mapping) and isinstance(ehb_raw.get("source_ref_aliases"), Mapping):
        for alias, canonical in ehb_raw["source_ref_aliases"].items():
            if isinstance(alias, str) and isinstance(canonical, str) and alias and canonical:
                ref_to_alias.setdefault(canonical, alias)

    # Drop top-level boilerplate wrappers already stated in system prompt
    result.pop("lived_evidence_scope", None)
    result.pop("context_reading", None)
    pae = result.get("personal_action_evidence")
    if isinstance(pae, Mapping):
        raw_results = pae.get("results")
        compact_results: list[dict[str, object]] = []
        if isinstance(raw_results, list):
            for entry in raw_results:
                if not isinstance(entry, Mapping):
                    continue
                rtxt = str(entry.get("result_text") or "").strip()
                if not rtxt:
                    continue
                sref = entry.get("source_ref")
                item: dict[str, object] = {"result_text": rtxt}
                if isinstance(sref, str) and sref:
                    item["source_ref"] = ref_to_alias.get(sref, sref)
                compact_results.append(item)
        if compact_results:
            result["personal_action_evidence"] = {"results": compact_results}
        else:
            result.pop("personal_action_evidence", None)

    pm = result.get("plan_management")
    has_active_plans = isinstance(pm, Mapping) and bool(pm.get("plans"))
    if not has_active_plans:
        result.pop("plan_management", None)
        result.pop("plan_response_usage", None)
    else:
        compact_plans: list[dict[str, object]] = []
        for p in pm.get("plans") or ():
            if not isinstance(p, Mapping):
                continue
            compact_p: dict[str, object] = {}
            for pk in ("plan_id", "status", "intention"):
                if p.get(pk) is not None:
                    compact_p[pk] = p[pk]
            win = p.get("scheduled_window")
            if isinstance(win, Mapping):
                oa = _short_local_hhmm(win.get("opens_at"))
                ca = _short_local_hhmm(win.get("closes_at"))
                if oa and ca:
                    compact_p["window"] = f"{oa}-{ca}"
            if compact_p:
                compact_plans.append(compact_p)
        if compact_plans:
            result["plan_management"] = {"plans": compact_plans}
        else:
            result.pop("plan_management", None)
        if isinstance(result.get("plan_response_usage"), str):
            result["plan_response_usage"] = (
                "plan_response 可选：{operation:continue|revise|end, plan_id:<已有ID>, replacement:<revise时填>}，不与 life_intent 同轮混用。"
            )

    aahb = result.get("appraisal_affect_hard_boundaries")
    if isinstance(aahb, Mapping):
        raw_heads = aahb.get("active_affect_heads")
        compact_heads: list[dict[str, object]] = []
        if isinstance(raw_heads, list):
            for head in raw_heads:
                if not isinstance(head, Mapping):
                    continue
                comps_out: list[dict[str, object]] = []
                for comp in head.get("components") or ():
                    if not isinstance(comp, Mapping):
                        continue
                    c_item: dict[str, object] = {}
                    for ck in ("component_id", "dimension", "current_intensity_bp", "minimum_target_intensity_bp"):
                        if comp.get(ck) is not None:
                            c_item[ck] = comp[ck]
                    if c_item:
                        comps_out.append(c_item)
                h_item: dict[str, object] = {}
                if head.get("episode_id") is not None:
                    h_item["episode_id"] = head["episode_id"]
                if comps_out:
                    h_item["components"] = comps_out
                if h_item:
                    compact_heads.append(h_item)
        if compact_heads:
            result["appraisal_affect_hard_boundaries"] = {"active_affect_heads": compact_heads}
        else:
            result.pop("appraisal_affect_hard_boundaries", None)

    req = result.get("request")
    if isinstance(req, dict):
        result["request"] = (
            {"trigger_ref": req["trigger_ref"]} if "trigger_ref" in req else {}
        )

    caps = result.get("expression_capabilities")
    if isinstance(caps, Mapping):
        result["expression_capabilities"] = _compact_expression_capabilities_for_slim4(caps)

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
        cleaned_dot: dict[str, object] = {}
        for k, v in dot.items():
            if k in {
                "contract",
                "comparison_precision",
                "relation_scope",
                "instruction",
                "since_my_last_message_human",
                "seconds_since_latest_companion_turn",
            }:
                continue
            if k == "unidentified_companion_records" and v == 0:
                continue
            if k == "comparisons" and v == []:
                continue
            cleaned_dot[k] = v
        result["dialogue_observation_timing"] = cleaned_dot

    # Compact context_window metadata and citable_memory_shortcuts
    cw = result.get("context_window")
    if isinstance(cw, Mapping):
        cw_copy = {
            k: v
            for k, v in cw.items()
            if k not in {"contract", "scope", "omitted", "instruction", "style_memory_note"}
        }
        shortcuts = cw_copy.get("citable_memory_shortcuts")
        shortcut_previews: list[str] = []
        if isinstance(shortcuts, list) and shortcuts and all(isinstance(s, Mapping) for s in shortcuts):
            import re as _re_filler

            _filler_shortcut_re = _re_filler.compile(
                r"^【对方说过】(?:嗯+|(?:嗯哼)+|知道啦?|好[吧的呀]?|哈+|哦+|行|ok|你在干啥呢|在干嘛)[？?！!。~～]*$",
                _re_filler.IGNORECASE,
            )
            compact_shortcuts: list[str] = []
            for s in shortcuts:
                alias = str(s.get("alias") or "").strip()
                scope_list = [str(sc) for sc in (s.get("scopes") or ()) if sc]
                if set(scope_list) >= {"current_world", "past_world", "shared_history"} and len(scope_list) == 3:
                    scopes = "all"
                else:
                    scopes = "/".join(scope_list)
                unshared = "·未提过" if s.get("shared_in_chat") is False else ""
                prev = str(s.get("preview") or "").strip().replace("\n", " ")
                prev = _strip_memory_boilerplate_prefix(prev, first_person_prehistory=False)
                if _filler_shortcut_re.match(prev):
                    continue
                if len(prev) > 48:
                    prev = prev[:48].rstrip("，、 ") + "…"
                if alias:
                    compact_shortcuts.append(f"[{alias} {scopes}{unshared}] {prev}")
                    if len(prev) >= 12:
                        shortcut_previews.append(prev[:16])
            if compact_shortcuts:
                cw_copy["citable_memory_shortcuts"] = compact_shortcuts
            else:
                cw_copy.pop("citable_memory_shortcuts", None)
        # Deduplicate memory_tree entries whose text is already verbatim-present in citable_memory_shortcuts
        mtree = cw_copy.get("memory_tree")
        if isinstance(mtree, Mapping) and shortcut_previews:
            dedup_tree: dict[str, object] = {}
            for tk, tv in mtree.items():
                if isinstance(tv, list):
                    kept = [
                        line for line in tv
                        if not (isinstance(line, str) and any(sp in line for sp in shortcut_previews))
                    ]
                    if kept:
                        dedup_tree[tk] = kept
                else:
                    dedup_tree[tk] = tv
            if dedup_tree:
                cw_copy["memory_tree"] = dedup_tree
            else:
                cw_copy.pop("memory_tree", None)
        result["context_window"] = cw_copy

    # Strip host-internal / redundant expression_hard_boundaries plumbing from slim4 LLM wire
    # (host keeps source_ref_aliases in memory & audit identity_extras; scopes live on [Sxx] shortcuts)
    if isinstance(ehb_raw, Mapping):
        ehb_copy: dict[str, object] = {}
        for k, v in ehb_raw.items():
            if k in {
                "contract",
                "authority",
                "companion_life_authority_availability",
                "source_ref_aliases",
                "world_claim_source_refs",
                "biographical_coordinate_authority",
            }:
                continue
            ehb_copy[k] = v
        if ehb_copy:
            result["expression_hard_boundaries"] = ehb_copy
        else:
            result.pop("expression_hard_boundaries", None)

    raw_recent_dialogue_for_gap: object = None
    snapshot = result.get("inner_life_snapshot")
    if isinstance(snapshot, dict):
        snap_copy = {
            k: v
            for k, v in snapshot.items()
            if k
            not in {
                "faculties",
                "source_refs",
                "source_inventory",
                "contract",
                "authority",
                "actor_ref",
                "world_id",
                "privacy_scope",
                "viewer_scope",
                "availability",
                "context_compiler",
                "snapshot_compiler",
                "truncation",
                "capability_scope",
                "snapshot_id",
            }
        }
        materials = snap_copy.get("materials")
        if isinstance(materials, dict) and materials.get("contract") != "shared-string-view.1":
            mats = dict(materials)
            if "recent_dialogue" in mats and "conversation" in mats:
                mats.pop("conversation", None)
            if has_full_inner_moment and "lived_moment" in mats:
                mats.pop("lived_moment", None)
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
            # Project verbose nested JSON slices into clean Chinese notes with inline [Sxx] anchors:
            snap_cursor = snapshot.get("cursor") if isinstance(snapshot.get("cursor"), Mapping) else {}
            _project_slim4_materials_to_chinese(
                mats,
                ref_to_alias=ref_to_alias,
                logical_time=(
                    snap_cursor.get("logical_time")
                    or snapshot.get("logical_time")
                    or mats.get("logical_time")
                ),
            )
            _prune_high_arousal_neutral_clutter(mats)
            if "day_sheet" in mats:
                mats["day_sheet"] = _stabilize_slim4_day_sheet(mats["day_sheet"])
            has_live_win = bool(
                isinstance(result.get("current_trigger_message"), dict)
                and result["current_trigger_message"].get("live_chat_window")
            )
            rd = mats.get("recent_dialogue")
            raw_recent_dialogue_for_gap = rd
            if isinstance(rd, dict):
                rd_copy: dict[str, object] = {}
                if isinstance(rd.get("stable_turns"), list):
                    st_turns = [
                        _compact_recent_dialogue_turn(_strip_wire_scaffolding_item(t), ref_to_alias)
                        for t in rd["stable_turns"]
                    ]
                    if has_live_win and len(st_turns) > 10:
                        st_turns = st_turns[-10:]
                    rd_copy["stable_turns"] = st_turns
                if isinstance(rd.get("volatile_last_turn"), dict):
                    rd_copy["volatile_last_turn"] = _compact_recent_dialogue_turn(
                        _strip_wire_scaffolding_item(rd["volatile_last_turn"]), ref_to_alias
                    )
                mats["recent_dialogue"] = rd_copy
            elif isinstance(rd, list):
                rd_list = [
                    _compact_recent_dialogue_turn(_strip_wire_scaffolding_item(t), ref_to_alias)
                    for t in rd
                ]
                if has_live_win and len(rd_list) > 10:
                    rd_list = rd_list[-10:]
                mats["recent_dialogue"] = rd_list
            # Annotate automatic_prefetch AND perception items already recounted in recent companion turns
            apref_post = mats.get("automatic_prefetch")
            perc_post = mats.get("perception")
            has_apref_items = isinstance(apref_post, dict) and isinstance(apref_post.get("items"), list)
            has_perc_items = isinstance(perc_post, list) and bool(perc_post)
            if has_apref_items or has_perc_items:
                import re as _re
                recent_self_chunks: list[str] = []
                cur_msg_box = result.get("current_trigger_message")
                if isinstance(cur_msg_box, Mapping):
                    lw = cur_msg_box.get("live_chat_window")
                    if isinstance(lw, list):
                        from .fuzzy_trace_hygiene import _COMPANION_PREFIX_RE, _strip_speaker_prefix

                        for line in lw[-14:]:
                            if isinstance(line, str) and _COMPANION_PREFIX_RE.match(line):
                                body_chunk = _strip_speaker_prefix(line)
                                if body_chunk:
                                    recent_self_chunks.append(body_chunk)
                if not recent_self_chunks:
                    rd_now = mats.get("recent_dialogue")
                    rd_entries = (
                        rd_now
                        if isinstance(rd_now, list)
                        else list(rd_now.get("stable_turns") or [])
                        if isinstance(rd_now, Mapping)
                        else []
                    )
                    for entry in rd_entries[-10:]:
                        if isinstance(entry, Mapping) and entry.get("speaker") == "companion":
                            txt = str(entry.get("text") or "").strip()
                            if txt:
                                recent_self_chunks.append(txt)
                if recent_self_chunks:
                    self_han = "".join(_re.findall(r"[\u4e00-\u9fff]+", "".join(recent_self_chunks)))
                    self_2grams = (
                        {self_han[i : i + 2] for i in range(max(0, len(self_han) - 1))}
                        if len(self_han) >= 2
                        else set()
                    )
                    self_3grams = (
                        {self_han[i : i + 3] for i in range(max(0, len(self_han) - 2))}
                        if len(self_han) >= 3
                        else set()
                    )
                    def _is_already_mentioned(raw_text: str) -> bool:
                        item_han = "".join(_re.findall(r"[\u4e00-\u9fff]+", raw_text))
                        if len(item_han) < 4:
                            return False
                        item_3grams = {item_han[i : i + 3] for i in range(max(0, len(item_han) - 2))}
                        item_2grams = {item_han[i : i + 2] for i in range(max(0, len(item_han) - 1))}
                        return len(item_3grams & self_3grams) >= 2 or len(item_2grams & self_2grams) >= 6

                    if has_apref_items:
                        annotated_items = []
                        for item in apref_post["items"]:
                            if isinstance(item, Mapping) and _is_already_mentioned(str(item.get("text") or "")):
                                annotated_items.append({**dict(item), "already_mentioned_just_now": True})
                            else:
                                annotated_items.append(item)
                        mats["automatic_prefetch"] = {**apref_post, "items": annotated_items}
                    if has_perc_items:
                        annotated_perc = []
                        for pitem in perc_post:
                            if isinstance(pitem, Mapping) and _is_already_mentioned(str(pitem.get("text") or pitem.get("headline") or "")):
                                annotated_perc.append({**dict(pitem), "already_mentioned_just_now": True})
                            else:
                                annotated_perc.append(pitem)
                        mats["perception"] = annotated_perc
            # Keep query-dependent retrieval (remembered_material, automatic_prefetch),
            # turn-mutable perception (already_mentioned_just_now), and decaying affect
            # strictly after static/semi-static slim4 slices & day_sheet to preserve KV prefix.
            mats = _tail(
                mats,
                (
                    "pending_world_occurrences",
                    "recently_ended_activities",
                    "current_activities",
                    "planned_activities",
                    "day_sheet",
                    "remembered_material",
                    "automatic_prefetch",
                    "perception",
                    "situation",
                    "affect",
                    "我最近留下的",
                    "since_he_last_spoke",
                    "logical_time",
                    "advisories",
                    "lived_moment",
                    "conversation",
                    "recent_dialogue",
                ),
            )
            snap_copy["materials"] = mats
        result["inner_life_snapshot"] = snap_copy
    from .fuzzy_trace_hygiene import enforce_single_place_slim4_hygiene

    # Wave 7/8: break consecutive sticker / goodbye-sleep loops & note delayed retries strictly in volatile tail
    cur_msg_tail = result.get("current_trigger_message")
    if isinstance(cur_msg_tail, dict):
        snap_tail = result.get("inner_life_snapshot")
        mats_tail = snap_tail.get("materials") if isinstance(snap_tail, Mapping) else None
        tail_updates: dict[str, object] = {}
        consec_stickers = _count_consecutive_companion_sticker_turns(
            cur_msg_tail, mats_tail if isinstance(mats_tail, Mapping) else None
        )
        if consec_stickers >= 2 and not _counterpart_turn_has_sticker_or_image(cur_msg_tail):
            tail_updates["sticker_rhythm_note"] = (
                "你刚才已经连续两轮发了表情包，这轮正常聊不用再带表情包，直接纯文字回更像真人（除非正在斗图）。"
            )
        consec_sleep_goodbyes = _count_consecutive_companion_sleep_goodbye_turns(
            cur_msg_tail, mats_tail if isinstance(mats_tail, Mapping) else None
        )
        if consec_sleep_goodbyes >= 2:
            tail_updates["sleep_loop_rhythm_note"] = (
                "你刚才已经连续两轮说过要睡或催睡了；真打算睡就干脆简短收尾或直接保持沉默（messages=[]），"
                "如果被他聊岔开了就自然顺着新话头接，别每轮反复念叨“真睡了/快去睡”。"
            )
        delayed_min = _delayed_trigger_elapsed_minutes(
            cur_msg_tail,
            snap_tail if isinstance(snap_tail, Mapping) else None,
            mats_tail if isinstance(mats_tail, Mapping) else None,
        )
        if delayed_min is not None and delayed_min >= 5:
            tail_updates["delayed_reply_note"] = (
                f"注意：对方这条消息是约 {delayed_min} 分钟前发的，并非刚收到；"
                "请按真实时间差自然承接（如刚看到/刚忙完/刚醒），不要假装秒回。"
            )
        unanswered_note = _counterpart_unanswered_gap_note(
            cur_msg_tail,
            snap_tail if isinstance(snap_tail, Mapping) else None,
            mats_tail if isinstance(mats_tail, Mapping) else None,
            raw_recent_dialogue=raw_recent_dialogue_for_gap if isinstance(snap_tail, Mapping) else None,
        )
        if unanswered_note:
            tail_updates["unanswered_gap_note"] = unanswered_note
        if tail_updates:
            result["current_trigger_message"] = {
                **cur_msg_tail,
                **tail_updates,
            }

    return enforce_single_place_slim4_hygiene(result)


_SLEEP_GOODBYE_TURN_RE = re.compile(
    r"(真睡了|先睡了|睡了睡了|赶紧睡|快睡吧|快去睡|晚安|去睡了|睡觉去|老实睡觉|闭眼睡|睡吧你|我去睡了)"
)


def _collapse_speaker_turns(
    cur_msg: Mapping[str, object],
    mats: Mapping[str, object] | None,
) -> list[tuple[str, str]]:
    bubbles: list[tuple[str, str]] = []
    lw = cur_msg.get("live_chat_window")
    if isinstance(lw, list) and lw:
        from .fuzzy_trace_hygiene import _COMPANION_PREFIX_RE, _strip_speaker_prefix

        for line in lw:
            if not isinstance(line, str) or not line.strip():
                continue
            if _COMPANION_PREFIX_RE.match(line):
                bubbles.append(("companion", _strip_speaker_prefix(line)))
            else:
                bubbles.append(("counterpart", line))
    elif isinstance(mats, Mapping):
        rd = mats.get("recent_dialogue")
        rd_entries: list[object] = []
        if isinstance(rd, list):
            rd_entries = rd
        elif isinstance(rd, Mapping):
            rd_entries = list(rd.get("stable_turns") or [])
            if isinstance(rd.get("volatile_last_turn"), Mapping):
                rd_entries.append(rd["volatile_last_turn"])
        for entry in rd_entries:
            if not isinstance(entry, Mapping):
                continue
            spk = str(entry.get("speaker") or "").strip().lower()
            txt = str(entry.get("text") or "").strip()
            if spk in {"companion", "assistant", "self", "agent"}:
                bubbles.append(("companion", txt))
            elif spk:
                bubbles.append(("counterpart", txt))
    if not bubbles:
        return []
    turns: list[tuple[str, str]] = []
    for spk, txt in bubbles:
        if turns and turns[-1][0] == spk:
            turns[-1] = (spk, turns[-1][1] + "\n" + txt)
        else:
            turns.append((spk, txt))
    return turns


def _count_consecutive_companion_sleep_goodbye_turns(
    cur_msg: Mapping[str, object],
    mats: Mapping[str, object] | None,
) -> int:
    turns = _collapse_speaker_turns(cur_msg, mats)
    consecutive = 0
    for spk, combined in reversed(turns):
        if spk != "companion":
            continue
        if _SLEEP_GOODBYE_TURN_RE.search(combined):
            consecutive += 1
        else:
            break
    return consecutive


def _delayed_trigger_elapsed_minutes(
    cur_msg: Mapping[str, object],
    snap: Mapping[str, object] | None,
    mats: Mapping[str, object] | None,
) -> int | None:
    obs_raw = cur_msg.get("observed_at")
    lt_raw = (
        (mats.get("logical_time") if isinstance(mats, Mapping) else None)
        or (snap.get("logical_time") if isinstance(snap, Mapping) else None)
    )
    if not isinstance(obs_raw, str) or not isinstance(lt_raw, str):
        return None
    try:
        obs_dt = datetime.fromisoformat(obs_raw.replace("Z", "+00:00"))
        lt_dt = datetime.fromisoformat(lt_raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if obs_dt.tzinfo is None or lt_dt.tzinfo is None:
        return None
    delta_s = (lt_dt - obs_dt).total_seconds()
    if delta_s < 300:
        return None
    return int(round(delta_s / 60.0))


_LIVE_WINDOW_COMPANION_AGE_RE = re.compile(
    r"^我（(\d+)\s*(小时|天)前）[：:]\s*(.*)$"
)
_LIVE_WINDOW_AGED_COUNTERPART_RE = re.compile(
    r"^(?:他|对方)（\d+\s*(?:分钟|小时|天)前）[：:]"
)


def _counterpart_unanswered_gap_note(
    cur_msg: Mapping[str, object],
    snap: Mapping[str, object] | None,
    mats: Mapping[str, object] | None,
    *,
    raw_recent_dialogue: object = None,
) -> str | None:
    """Detect when the counterpart left her previous message(s) unanswered for >=3h
    before suddenly reappearing, strictly in volatile tail (zero KV prefix drift)."""
    cur_raw = (
        cur_msg.get("observed_at")
        or (mats.get("logical_time") if isinstance(mats, Mapping) else None)
        or (snap.get("logical_time") if isinstance(snap, Mapping) else None)
    )
    cur_dt: datetime | None = None
    if isinstance(cur_raw, str) and cur_raw.strip():
        try:
            parsed = datetime.fromisoformat(cur_raw.replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                cur_dt = parsed
        except ValueError:
            cur_dt = None

    unanswered_texts: list[str] = []
    gap_hours: float | None = None

    # 1. Prefer structured recent_dialogue timestamps when available
    rd_source = (
        raw_recent_dialogue
        if raw_recent_dialogue is not None
        else (mats.get("recent_dialogue") if isinstance(mats, Mapping) else None)
    )
    if rd_source is not None and cur_dt is not None:
        rd = rd_source
        rd_entries: list[Mapping[str, object]] = []
        if isinstance(rd, list):
            rd_entries = [e for e in rd if isinstance(e, Mapping)]
        elif isinstance(rd, Mapping):
            rd_entries = [e for e in (rd.get("stable_turns") or []) if isinstance(e, Mapping)]
            if isinstance(rd.get("volatile_last_turn"), Mapping):
                rd_entries.append(rd["volatile_last_turn"])
        # Strip current incoming counterpart turn(s) at the tail
        prior: list[Mapping[str, object]] = list(rd_entries)
        while prior:
            last = prior[-1]
            spk = str(last.get("speaker") or "").strip().lower()
            reasons = last.get("continuity_reasons") or ()
            is_cur = isinstance(reasons, (list, tuple, set)) and "current_turn" in reasons
            if spk == "counterpart" and is_cur:
                prior.pop()
                continue
            if spk == "counterpart":
                occ_raw = last.get("occurred_at")
                if isinstance(occ_raw, str):
                    try:
                        occ_dt = datetime.fromisoformat(occ_raw.replace("Z", "+00:00"))
                        if occ_dt.tzinfo is not None and abs((cur_dt - occ_dt).total_seconds()) <= 15.0:
                            prior.pop()
                            continue
                    except ValueError:
                        pass
            break
        trailing_comp: list[tuple[datetime, str]] = []
        for entry in reversed(prior):
            spk = str(entry.get("speaker") or "").strip().lower()
            if spk in {"companion", "assistant", "self", "agent"}:
                occ_raw = entry.get("occurred_at")
                txt = str(entry.get("text") or "").strip()
                occ_dt = None
                if isinstance(occ_raw, str):
                    try:
                        parsed = datetime.fromisoformat(occ_raw.replace("Z", "+00:00"))
                        if parsed.tzinfo is not None:
                            occ_dt = parsed
                    except ValueError:
                        occ_dt = None
                if occ_dt is not None:
                    trailing_comp.append((occ_dt, txt))
            else:
                break
        if trailing_comp:
            trailing_comp.reverse()
            newest_comp_dt = trailing_comp[-1][0]
            delta_h = (cur_dt - newest_comp_dt).total_seconds() / 3600.0
            if delta_h >= 3.0:
                gap_hours = delta_h
                unanswered_texts = [t for _, t in trailing_comp if t]

    # 2. Fallback to live_chat_window age tags (`我（6小时前）：...`) when recent_dialogue was already dropped
    if gap_hours is None:
        lw = cur_msg.get("live_chat_window")
        if isinstance(lw, list) and lw:
            from .fuzzy_trace_hygiene import _COMPANION_PREFIX_RE

            idx = len(lw) - 1
            # Skip only current-burst trailing counterpart lines (no prior-age tag)
            while (
                idx >= 0
                and isinstance(lw[idx], str)
                and not _COMPANION_PREFIX_RE.match(lw[idx])
                and not _LIVE_WINDOW_AGED_COUNTERPART_RE.match(lw[idx])
            ):
                idx -= 1
            trailing_lines: list[tuple[float, str]] = []
            while idx >= 0 and isinstance(lw[idx], str) and _COMPANION_PREFIX_RE.match(lw[idx]):
                m = _LIVE_WINDOW_COMPANION_AGE_RE.match(lw[idx])
                if m:
                    num = float(m.group(1))
                    hrs = num * 24.0 if m.group(2) == "天" else num
                    trailing_lines.append((hrs, m.group(3).strip()))
                idx -= 1
            if trailing_lines:
                trailing_lines.reverse()
                newest_hrs = trailing_lines[-1][0]
                if newest_hrs >= 3.0:
                    gap_hours = newest_hrs
                    unanswered_texts = [t for _, t in trailing_lines if t]

    if gap_hours is None or gap_hours < 3.0 or not unanswered_texts:
        return None
    combined_unanswered = "\n".join(unanswered_texts)
    # Normal overnight sleep after she literally said goodnight (<12h) is not ghosting
    if gap_hours < 12.0 and _SLEEP_GOODBYE_TURN_RE.search(combined_unanswered):
        return None
    if gap_hours >= 24.0:
        days = int(round(gap_hours / 24.0))
        gap_label = f"约 {days} 天"
    else:
        gap_label = f"约 {int(round(gap_hours))} 小时"
    snippet = next(
        (t for t in unanswered_texts if t and not _line_has_sticker_marker(t)),
        unanswered_texts[0],
    )
    snippet = " ".join(snippet.split())[:36]
    return (
        f"客观对话间隔：你上一轮发出去的消息（{gap_label}前，共 {len(unanswered_texts)} 条，如“{snippet}”）"
        "对方一直没回，隔了这么久此刻才重新发来消息。请按此刻真实感受自然反应——"
        "如果真的无所谓就随口接；如果心里有点被晾着的不痛快、冷下来了、想调侃/戳破一句“舍得回来了”或懒得热络少回两句，"
        "完全允许真实流露并同步如实记录 affect 与 about_us/why_us/us_deltas，不必为了显得懂事大度而自动假装没发生。"
    )


def _line_has_sticker_marker(text: str) -> bool:
    return (
        "[发了个表情包" in text
        or '"sticker_id"' in text
        or "[贴纸" in text
        or "expression-sticker" in text
    )


def _counterpart_turn_has_sticker_or_image(cur_msg: Mapping[str, object]) -> bool:
    if cur_msg.get("attachment_refs") or cur_msg.get("attachments"):
        return True
    chunks: list[str] = []
    txt = cur_msg.get("text")
    if isinstance(txt, str):
        chunks.append(txt)
    bubbles = cur_msg.get("inbound_bubbles")
    if isinstance(bubbles, list):
        for b in bubbles:
            if isinstance(b, str):
                chunks.append(b)
            elif isinstance(b, Mapping):
                bt = b.get("text")
                if isinstance(bt, str):
                    chunks.append(bt)
                if b.get("attachment_refs") or b.get("attachments"):
                    return True
    joined = "\n".join(chunks)
    return (
        _line_has_sticker_marker(joined)
        or "[图片" in joined
        or "[CQ:image" in joined
        or "[表情" in joined
    )


def _count_consecutive_companion_sticker_turns(
    cur_msg: Mapping[str, object],
    mats: Mapping[str, object] | None,
) -> int:
    # Build ordered list of (speaker, text) bubbles from live_chat_window or recent_dialogue
    bubbles: list[tuple[str, str]] = []
    lw = cur_msg.get("live_chat_window")
    if isinstance(lw, list) and lw:
        from .fuzzy_trace_hygiene import _COMPANION_PREFIX_RE, _strip_speaker_prefix

        for line in lw:
            if not isinstance(line, str) or not line.strip():
                continue
            if _COMPANION_PREFIX_RE.match(line):
                bubbles.append(("companion", _strip_speaker_prefix(line)))
            else:
                bubbles.append(("counterpart", line))
    elif isinstance(mats, Mapping):
        rd = mats.get("recent_dialogue")
        rd_entries: list[object] = []
        if isinstance(rd, list):
            rd_entries = rd
        elif isinstance(rd, Mapping):
            rd_entries = list(rd.get("stable_turns") or [])
            if isinstance(rd.get("volatile_last_turn"), Mapping):
                rd_entries.append(rd["volatile_last_turn"])
        for entry in rd_entries:
            if not isinstance(entry, Mapping):
                continue
            spk = str(entry.get("speaker") or "").strip().lower()
            txt = str(entry.get("text") or "").strip()
            if spk in {"companion", "assistant", "self", "agent"}:
                bubbles.append(("companion", txt))
            elif spk:
                bubbles.append(("counterpart", txt))
    if not bubbles:
        return 0
    # Collapse adjacent bubbles by the same speaker into speaker turns
    turns: list[tuple[str, str]] = []
    for spk, txt in bubbles:
        if turns and turns[-1][0] == spk:
            turns[-1] = (spk, turns[-1][1] + "\n" + txt)
        else:
            turns.append((spk, txt))
    # Count trailing companion turns that included a sticker (skipping trailing counterpart turn)
    consecutive = 0
    for spk, combined in reversed(turns):
        if spk != "companion":
            continue
        if _line_has_sticker_marker(combined):
            consecutive += 1
        else:
            break
    return consecutive


def compact_inbound_media_rows(material: dict[str, object]) -> dict[str, object]:
    return _plugin_compact_inbound_media_rows(material, row_packer=pack_literal_rows)
