"""Campus Life, Biographical Ecology & Counterpart Parcel Domain Package (`plugins/campus_life`).

Owns:
- Rolling Schedule & World Consequence Deduplication (`_deduplicate_rolling_schedule_slices`)
- Situation & Biographical Coordinate Compaction (`compact_campus_life_slices`)
- ECNU Campus Life Ecology & Counterpart Parcel Inspection
"""

from __future__ import annotations

import re
from typing import Mapping

from ..bus import BaseWorldPlugin, PluginDomainSpec

_LEGACY_STANCE_PAREN_RE = re.compile(r"（分寸：([^）]+)）")


def _compact_prose_register_for_inbound(text: str, *, max_chars: int) -> str:
    """Keep factual core intact while stripping parenthetical drama wrappers and bloated prose."""
    cleaned = _LEGACY_STANCE_PAREN_RE.sub(r"；分寸：\1", text).strip()
    if "教员" in cleaned:
        cleaned = cleaned.replace("教员", "老师")
    if cleaned.startswith("（") and cleaned.endswith("）") and cleaned.count("（") == 1:
        cleaned = cleaned[1:-1].strip()
    if len(cleaned) <= max_chars:
        return cleaned
    window = cleaned[:max_chars]
    for sep in ("。", "！", "？", "\n", "；"):
        cut = window.rfind(sep)
        if cut >= max_chars // 2:
            return window[: cut + 1].strip()
    return window.rstrip("，、 ") + "…"


def _clean_wc_and_cr_container(
    container: dict[str, object],
    *,
    seen_env_texts: set[str],
    strip_silence_fn: object,
) -> dict[str, object]:
    out = dict(container)
    wc = out.get("world_consequence")
    has_objective_world_event = False
    if isinstance(wc, dict):
        wc_copy = dict(wc)
        for sub_key in ("environment", "authorized_attempt_result"):
            sub = wc_copy.get(sub_key)
            if isinstance(sub, dict):
                sub_copy = {k: v for k, v in sub.items() if k != "proof_refs"}
                if isinstance(sub_copy.get("text"), str) and " merely " in sub_copy["text"]:
                    sub_copy["text"] = sub_copy["text"].replace(" merely ", "只是")
                if isinstance(sub_copy.get("text"), str) and sub_copy["text"].strip():
                    has_objective_world_event = True
                if sub_key == "environment" and isinstance(sub_copy.get("text"), str):
                    env_txt = sub_copy["text"].strip()
                    if len(env_txt) >= 60:
                        if env_txt in seen_env_texts:
                            sub_copy["text"] = "（同近期日程记录）"
                        else:
                            seen_env_texts.add(env_txt)
                            if wc_copy.get("contract") == "world-consequence.3" or env_txt.startswith(
                                ("华东师大校园学期日常安排", "嘉兴家里书店经营季安排")
                            ):
                                env_lines = [ln.strip() for ln in env_txt.splitlines() if ln.strip()]
                                if len(env_lines) > 5:
                                    sub_copy["text"] = "\n".join(env_lines[:2] + env_lines[4:7])
                            else:
                                sub_copy["text"] = _compact_prose_register_for_inbound(
                                    env_txt, max_chars=200
                                )
                wc_copy[sub_key] = sub_copy
        out["world_consequence"] = wc_copy
    cr = out.get("character_response")
    if isinstance(cr, dict):
        if has_objective_world_event:
            # Foreground QQ chat should react fresh from objective world facts rather than
            # verbatim-copying a background model's pre-authored first-person monologue.
            out.pop("character_response", None)
        else:
            resp_txt = str(cr.get("response_text") or "")
            cleaned_resp = _compact_prose_register_for_inbound(
                strip_silence_fn(resp_txt).strip(),
                max_chars=140,
            )
            if cleaned_resp:
                if cleaned_resp != resp_txt:
                    out["character_response"] = {**cr, "response_text": cleaned_resp}
            else:
                out.pop("character_response", None)
    return out


def _compact_world_consequence_item(
    item: object,
    *,
    seen_env_texts: set[str],
) -> object:
    if not isinstance(item, dict):
        return item
    from ..affect_relationship.walking_in import _strip_silence_clauses_from_text

    out = dict(item)
    if isinstance(out.get("readings"), list):
        out["readings"] = [
            _compact_world_consequence_item(r, seen_env_texts=seen_env_texts)
            for r in out["readings"]
        ]
    content = out.get("content")
    if isinstance(content, dict):
        out["content"] = _clean_wc_and_cr_container(
            content, seen_env_texts=seen_env_texts, strip_silence_fn=_strip_silence_clauses_from_text
        )
    if isinstance(out.get("world_consequence"), dict) or isinstance(out.get("character_response"), dict):
        out = _clean_wc_and_cr_container(
            out, seen_env_texts=seen_env_texts, strip_silence_fn=_strip_silence_clauses_from_text
        )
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


def compact_campus_life_slices(mats: dict[str, object]) -> None:
    """In-place slim4 compaction for `situation`, `biographical_context`, and schedule slices."""
    _deduplicate_rolling_schedule_slices(mats)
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


from .walking_in import (
    _are_experiences_causally_linked,
    _find_chat_to_life_origin,
    _walking_in_activity,
    _walking_in_continuous_trajectory,
    _walking_in_life_weight,
    _walking_in_recent_self_stories,
    _walking_in_self_agenda,
)


CAMPUS_LIFE_SPEC = PluginDomainSpec(
    plugin_id="campus_life",
    title_zh="华师大校园生活与快递包裹生态",
    phases=("occasion", "present", "consider", "consequence"),
    owned_modules=(
        "src/companion_daemon/world_v2/life_ecology_runtime.py",
        "src/companion_daemon/world_v2/life_ecology_activity.py",
        "src/companion_daemon/world_v2/life_development_runtime.py",
        "src/companion_daemon/world_v2/life_aftermath_runtime.py",
        "src/companion_daemon/world_v2/activity_plan_runtime.py",
        "src/companion_daemon/world_v2/activity_lifecycle_runtime.py",
        "src/companion_daemon/world_v2/biographical_lifecycle_runtime.py",
        "src/companion_daemon/world_v2/npc_ecology.py",
        "src/companion_daemon/world_v2/npc_relationship_view.py",
        "src/companion_daemon/world_v2/chat_life_intent_runtime.py",
    ),
    material_slices=(
        "situation",
        "recent_self_experiences",
        "week_diary",
        "world_planning",
        "counterpart_gifts",
    ),
    capabilities=(
        "ecnu_campus_and_jiaxing_bookstore_schedule",
        "npc_social_circle_ecology",
        "counterpart_gift_parcel_lifecycle",
        "self_directed_life_intent_execution",
        "rolling_schedule_deduplication",
    ),
    hard_boundaries=(
        "objective_environment_never_fabricated_as_personal_experience",
        "counterpart_gift_must_follow_shipped_arrived_received_opened_state_machine",
    ),
    summary=(
        "驱动华师大中文系课程/泡馆/截稿/兼职与嘉兴旧书店双城日常、"
        "NPC 社交圈（林晚/周雨微/苏阿姨）及对方寄送快递包裹（counterpart_gifts）的完整生命周期。"
    ),
)


class CampusLifePlugin(BaseWorldPlugin):
    """Plugin adapter for the Campus Life, NPC & Parcel Ecology subsystem."""

    def __init__(self) -> None:
        super().__init__(CAMPUS_LIFE_SPEC)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        base = super().inspect_turn_slice(materials, context_window)
        gifts = materials.get("counterpart_gifts")
        gift_items = (
            gifts.get("items")
            if isinstance(gifts, Mapping) and isinstance(gifts.get("items"), list)
            else gifts
            if isinstance(gifts, list)
            else []
        )
        rse = materials.get("recent_self_experiences")
        rse_items = (
            rse.get("items")
            if isinstance(rse, Mapping) and isinstance(rse.get("items"), list)
            else rse
            if isinstance(rse, list)
            else []
        )
        npcs = materials.get("protagonist_npc_relationships")
        return {
            **base,
            "active_npc_count": len(npcs) if isinstance(npcs, list) else 0,
            "recent_experience_count": len(rse_items),
            "counterpart_gift_count": len(gift_items),
        }


__all__ = [
    "CAMPUS_LIFE_SPEC",
    "CampusLifePlugin",
    "_are_experiences_causally_linked",
    "_compact_world_consequence_item",
    "_deduplicate_rolling_schedule_slices",
    "_find_chat_to_life_origin",
    "_is_redundant_schedule_placeholder",
    "_walking_in_activity",
    "_walking_in_continuous_trajectory",
    "_walking_in_life_weight",
    "_walking_in_recent_self_stories",
    "_walking_in_self_agenda",
    "compact_campus_life_slices",
]
