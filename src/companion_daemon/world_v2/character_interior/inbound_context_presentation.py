from collections.abc import Mapping
from copy import deepcopy
import json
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
    cur_msg = result.get("current_trigger_message")
    if isinstance(cur_msg, dict) and len(cur_msg) > 1:
        result["current_trigger_message"] = tail(
            cur_msg,
            ("current_inner_moment", "epistemic_prior_knowledge_mismatch", "live_chat_window", "inbound_bubbles", "text"),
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
    }
)
def _strip_wire_scaffolding_item(item: object) -> object:
    if not isinstance(item, dict):
        return item
    cleaned: dict[str, object] = {}
    for key, val in item.items():
        if key in _WIRE_SCAFFOLDING_DROP_KEYS:
            continue
        if key == "content" and isinstance(val, dict):
            cleaned[key] = _strip_wire_scaffolding_item(val)
        elif key == "source_excerpts" and isinstance(val, list):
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
                        if (
                            wc_copy.get("contract") == "world-consequence.3"
                            or env_txt.startswith(("华东师大校园学期日常安排", "嘉兴家里书店经营季安排"))
                        ):
                            env_lines = [ln.strip() for ln in env_txt.splitlines() if ln.strip()]
                            if len(env_lines) > 5:
                                sub_copy["text"] = "\n".join(env_lines[:2] + env_lines[4:7])
            wc_copy[sub_key] = sub_copy
    if isinstance(content, dict) and "world_consequence" in content:
        out["content"] = {**content, "world_consequence": wc_copy}
    else:
        out["world_consequence"] = wc_copy
    return out
def _is_redundant_schedule_placeholder(item: object) -> bool:
    if not isinstance(item, dict):
        return False
    wc = (
        item.get("content", {}).get("world_consequence")
        if isinstance(item.get("content"), dict)
        else item.get("world_consequence")
    )
    if not isinstance(wc, dict):
        return False
    env = wc.get("environment")
    return isinstance(env, dict) and env.get("text") == "（同近期日程记录）"
def _deduplicate_rolling_schedule_slices(mats: dict[str, object]) -> None:
    seen_env_texts: set[str] = set()
    for slice_key in ("recent_self_experiences", "week_diary", "world_planning"):
        raw_slice = mats.get(slice_key)
        if isinstance(raw_slice, list):
            compacted_list = [
                _compact_world_consequence_item(it, seen_env_texts=seen_env_texts)
                for it in raw_slice
            ]
            if slice_key == "week_diary":
                non_placeholder = [
                    it for it in compacted_list if not _is_redundant_schedule_placeholder(it)
                ]
                compacted_list = non_placeholder if non_placeholder else compacted_list[:1]
            mats[slice_key] = compacted_list
        elif isinstance(raw_slice, dict) and isinstance(raw_slice.get("items"), list):
            compacted_items = [
                _compact_world_consequence_item(it, seen_env_texts=seen_env_texts)
                for it in raw_slice["items"]
            ]
            if slice_key == "week_diary":
                non_placeholder_items = [
                    it for it in compacted_items if not _is_redundant_schedule_placeholder(it)
                ]
                compacted_items = (
                    non_placeholder_items if non_placeholder_items else compacted_items[:1]
                )
            mats[slice_key] = {
                **raw_slice,
                "items": compacted_items,
            }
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
            if k not in {"faculties", "source_refs"}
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
            affect_val = mats.get("affect")
            if isinstance(affect_val, list):
                mats["affect"] = [
                    {
                        **{
                            ak: av
                            for ak, av in aep.items()
                            if ak
                            not in {
                                "decay_profile",
                                "last_updated_at",
                                "opened_at",
                                "components",
                            }
                        },
                        **(
                            {
                                "components": [
                                    {
                                        ck: cv
                                        for ck, cv in comp.items()
                                        if ck
                                        not in {
                                            "appraisal_refs",
                                            "decay_anchor_at",
                                            "decay_anchor_intensity_bp",
                                            "decay_not_before",
                                            "decay_profile",
                                            "last_updated_at",
                                        }
                                    }
                                    if isinstance(comp, dict)
                                    else comp
                                    for comp in aep["components"]
                                ]
                            }
                            if isinstance(aep.get("components"), list)
                            else {}
                        ),
                    }
                    if isinstance(aep, dict)
                    else aep
                    for aep in affect_val
                ]
            sit_val = mats.get("situation")
            if isinstance(sit_val, list):
                mats["situation"] = [
                    {
                        sk: (
                            [
                                act
                                for act in sv
                                if not (isinstance(act, dict) and act.get("status") == "paused")
                            ]
                            if sk == "activity_slices" and isinstance(sv, list)
                            else sv
                        )
                        for sk, sv in sitem.items()
                        if not (isinstance(sv, dict) and sv.get("availability") == "unavailable")
                        and sv != []
                    }
                    if isinstance(sitem, dict)
                    else sitem
                    for sitem in sit_val
                ]
            moms_val = mats.get("moments_i_can_share")
            if isinstance(moms_val, dict) and isinstance(moms_val.get("items"), list):
                kept_moms = [
                    mit
                    for mit in moms_val["items"]
                    if not (
                        isinstance(mit, dict)
                        and mit.get("hold_reason") == "expired"
                        and mit.get("photo_in_hand") is False
                    )
                ]
                mats["moments_i_can_share"] = {
                    **{k: v for k, v in moms_val.items() if k != "source_refs"},
                    "items": kept_moms,
                }
            bio_val = mats.get("biographical_context")
            if isinstance(bio_val, list):
                mats["biographical_context"] = [
                    {
                        **{bk: bv for bk, bv in bitem.items() if bk != "reviewed_timeline_ref"},
                        **(
                            {
                                "settled_biographical_coordinates": [
                                    {
                                        ck: cv
                                        for ck, cv in coord.items()
                                        if ck
                                        not in {
                                            "authority_kind",
                                            "context_tags",
                                            "replaces_context_tag_prefixes",
                                            "settlement_event_ref",
                                        }
                                    }
                                    if isinstance(coord, dict)
                                    else coord
                                    for coord in bitem["settled_biographical_coordinates"]
                                ]
                            }
                            if isinstance(bitem.get("settled_biographical_coordinates"), list)
                            else {}
                        ),
                    }
                    if isinstance(bitem, dict)
                    else bitem
                    for bitem in bio_val
                ]
            has_live_win = bool(
                isinstance(result.get("current_trigger_message"), dict)
                and result["current_trigger_message"].get("live_chat_window")
            )
            rd = mats.get("recent_dialogue")
            if isinstance(rd, dict):
                rd_copy = dict(rd)
                if isinstance(rd_copy.get("stable_turns"), list):
                    st_turns = [
                        _strip_wire_scaffolding_item(t) for t in rd_copy["stable_turns"]
                    ]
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
