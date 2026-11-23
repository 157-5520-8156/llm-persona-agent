"""Affect, Lazarus Appraisal & Sociometer Relationship Domain Package (`plugins/affect_relationship`).

Owns:
- Inner Continuity Narrative (`_build_inner_continuity_narrative`)
- Stochastic Attention Salience Spotlight (`_build_attention_spotlight`)
- Affect BP Detelemetrization (`_bp_intensity_label`, `_detelemetrize_inner_moment_bp`)
- Affect & Relationship Slice Compaction (`compact_affect_relationship_slices`)
"""

from __future__ import annotations

from collections.abc import Mapping
import hashlib
import re

from ..bus import BaseWorldPlugin, PluginDomainSpec, _elapsed_phrase, _instant
from ..memory_atlas import _strip_memory_boilerplate_prefix
from ..memory_atlas.disclosure_ledger import (
    _clip_narrative_clause,
    _extract_companion_chat_texts,
    _is_unshared_in_companion_dialogue,
    _recent_novelty_ratio,
)


def _bp_intensity_label(raw_digits: str) -> str:
    value = int(raw_digits)
    if value <= 800:
        return "极微"
    if value <= 2000:
        return "略微"
    if value < 4200:
        return "有些明显"
    if value < 6500:
        return "较明显"
    if value <= 8000:
        return "偏高"
    return "很强"


def _detelemetrize_inner_moment_bp(raw: str) -> str:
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


def compact_affect_relationship_slices(mats: dict[str, object]) -> None:
    """In-place slim4 compaction for `relationship`, `memory_understandings`, and `affect` slices."""
    from .walking_in import (
        _contains_silence_wait_phrase,
        _counterpart_reply_timeline,
        _silence_wait_superseded,
        _strip_superseded_silence_wait_clauses,
    )

    def _clean_rel_item(ritem: object) -> object:
        if not isinstance(ritem, dict):
            return ritem
        cleaned = {rk: rv for rk, rv in ritem.items() if rk != "variables"}
        raw_sigs = cleaned.get("recent_authored_signals")
        if isinstance(raw_sigs, list):
            cleaned["recent_authored_signals"] = [
                sig
                for sig in raw_sigs
                if isinstance(sig, dict)
                and not _is_corrupted_sampling_text(str(sig.get("signal_code") or ""))
                and not _is_corrupted_sampling_text(str(sig.get("rationale_code") or ""))
                and not _contains_silence_wait_phrase(str(sig.get("signal_code") or ""))
                and not _contains_silence_wait_phrase(str(sig.get("rationale_code") or ""))
            ]
        return cleaned

    rel_val = mats.get("relationship")
    if isinstance(rel_val, list):
        mats["relationship"] = [_clean_rel_item(ritem) for ritem in rel_val]
    elif isinstance(rel_val, dict):
        if isinstance(rel_val.get("items"), list):
            mats["relationship"] = {
                **rel_val,
                "items": [_clean_rel_item(ritem) for ritem in rel_val["items"]],
            }
        else:
            mats["relationship"] = _clean_rel_item(rel_val)

    now_mu_dt = _instant(mats.get("logical_time"))
    mu_val = mats.get("memory_understandings")
    raw_mu_items = (
        mu_val.get("items")
        if isinstance(mu_val, dict) and isinstance(mu_val.get("items"), list)
        else mu_val
        if isinstance(mu_val, list)
        else None
    )
    if isinstance(raw_mu_items, list):
        cleaned_mus: list[object] = []
        for mu in raw_mu_items:
            if not isinstance(mu, dict):
                cleaned_mus.append(mu)
                continue
            raw_sum = str(mu.get("summary") or "").strip()
            if not raw_sum:
                cleaned_mus.append(mu)
                continue
            mu_ts = _instant(mu.get("selected_at") or mu.get("updated_at") or mu.get("first_seen"))
            clean_sum = _strip_superseded_silence_wait_clauses(
                raw_sum, mu_ts, materials=mats, logical_time=now_mu_dt
            ).strip()
            if not clean_sum:
                continue
            cleaned_mus.append({**mu, "summary": clean_sum} if clean_sum != raw_sum else mu)
        if isinstance(mu_val, dict):
            mats["memory_understandings"] = {**mu_val, "items": cleaned_mus}
        else:
            mats["memory_understandings"] = cleaned_mus

    imp_val = mats.get("private_impressions")
    raw_imp_items = (
        imp_val.get("items")
        if isinstance(imp_val, dict) and isinstance(imp_val.get("items"), list)
        else imp_val
        if isinstance(imp_val, list)
        else None
    )
    if isinstance(raw_imp_items, list):
        now_imp_dt = _instant(mats.get("logical_time"))
        latest_cp_dt, _cp_dts, _ = _counterpart_reply_timeline(mats)
        deduped_imps: list[object] = []
        seen_imp_summaries: set[str] = set()
        ordered_imp_rows = sorted(
            enumerate(raw_imp_items),
            key=lambda pair: (
                (
                    _instant(pair[1].get("last_supported") or pair[1].get("first_seen")).timestamp()
                    if isinstance(pair[1], dict)
                    and _instant(pair[1].get("last_supported") or pair[1].get("first_seen"))
                    is not None
                    else 0.0
                ),
                -pair[0],
            ),
            reverse=True,
        )
        for _orig_idx, raw_imp in ordered_imp_rows:
            if not isinstance(raw_imp, dict):
                deduped_imps.append(raw_imp)
                continue
            if _is_private_impression_stale(raw_imp, now_imp_dt):
                continue
            refl = str(raw_imp.get("reflection_summary") or raw_imp.get("summary") or "").strip()
            if _is_corrupted_sampling_text(refl):
                continue
            imp_ts = _instant(raw_imp.get("last_supported") or raw_imp.get("first_seen"))
            if _silence_wait_superseded(
                refl, imp_ts, materials=mats, logical_time=now_imp_dt
            ):
                continue
            norm_refl = re.sub(r"\s+", " ", refl)
            if norm_refl and norm_refl in seen_imp_summaries:
                continue
            if norm_refl:
                seen_imp_summaries.add(norm_refl)
            annotated = dict(raw_imp)
            if imp_ts is not None and now_imp_dt is not None and "recorded_age" not in annotated:
                age_txt = _elapsed_phrase(imp_ts, now_imp_dt)
                if age_txt:
                    annotated["recorded_age"] = age_txt
            if (
                imp_ts is not None
                and latest_cp_dt is not None
                and latest_cp_dt > imp_ts
                and "recorded_before_recent_counterpart_replies" not in annotated
            ):
                annotated["recorded_before_recent_counterpart_replies"] = True
            deduped_imps.append(annotated)
        if isinstance(imp_val, dict):
            mats["private_impressions"] = {**imp_val, "items": deduped_imps}
        else:
            mats["private_impressions"] = deduped_imps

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


def _strip_external_perception_telemetry(text: str) -> str:
    cleaned = re.sub(r"[（(]BV号：[^）)]*[）)]", "", text)
    cleaned = re.sub(
        r"[；;]\s*(?:UP主|分区|数据|播放|点赞|弹幕|时间轴弹幕|简介)：[^｜；;。]*",
        "",
        cleaned,
    )
    return re.sub(r"\s{2,}", " ", cleaned).strip("；; ")


def _build_inner_continuity_narrative(
    materials: Mapping[str, object],
    *,
    core_life_atlas: Mapping[str, list[str]],
) -> str:
    from ...character_interior.contracts import _extract_recent_inner_stream, _material_entries
    from ...model_context_reading import split_lived_moment_clauses

    segments: list[str] = []
    raw_lm = materials.get("lived_moment")
    lm_str = (
        raw_lm
        if isinstance(raw_lm, str)
        else str(raw_lm.get("current_moment") or "")
        if isinstance(raw_lm, Mapping)
        else ""
    )
    if lm_str:
        activity_env_prefixes = (
            "此刻正在：",
            "手头正忙：",
            "此刻身边正发生：",
            "此刻间隙：",
            "此刻所处日常时段：",
            "当下环境：",
            "眼前环境余光：",
            "今日近期课表/日程：",
            "接下来自己的安排：",
            "刚经历：",
            "近期连续状态轨迹：",
            "今天已经过的：",
        )
        affect_residue_prefixes = (
            "此刻情绪余波：",
            "此刻心里的关系拉扯：",
            "刚刚延续的心绪：",
            "还挂着",
            "心里还搁着",
        )
        all_clauses = split_lived_moment_clauses(lm_str)
        present_clauses: list[str] = []
        has_act_env = False
        for prefixes in (activity_env_prefixes, affect_residue_prefixes):
            for clause in all_clauses:
                if clause.startswith(prefixes):
                    c_clean = _clip_narrative_clause(
                        _detelemetrize_inner_moment_bp(clause.strip()), 125
                    )
                    if c_clean and c_clean not in present_clauses:
                        present_clauses.append(c_clean)
                        if prefixes is activity_env_prefixes:
                            has_act_env = True
                    if len(present_clauses) >= 4:
                        break
            if len(present_clauses) >= 4:
                break
        if not has_act_env and not (core_life_atlas.get("active_life_arcs_and_recent_clusters") or ()):
            for clause in all_clauses:
                if clause.startswith("近日亲历的具体经过："):
                    first_story = clause.split("｜", 1)[0].strip()
                    c_clean = _clip_narrative_clause(
                        _detelemetrize_inner_moment_bp(first_story), 125
                    )
                    if c_clean and c_clean not in present_clauses:
                        present_clauses.insert(0, c_clean)
                    break
        if present_clauses:
            segments.append("当下在场状态与心绪：" + " ｜ ".join(present_clauses[:4]))
    milestones = core_life_atlas.get("shared_history_and_relationship_milestones") or ()
    if milestones:
        rel_parts: list[str] = []
        rel_head = (
            re.sub(r"\[S\d+(?:\s*➔\s*S\d+)*\]", "", str(milestones[0]))
            .removeprefix("[关系底色]")
            .strip()
        )
        if rel_head:
            rel_parts.append(rel_head[:95])
        if len(milestones) >= 2 and str(milestones[1]).startswith("[近期互动脉络]"):
            rhythm_part = str(milestones[1]).removeprefix("[近期互动脉络]").strip()
            if rhythm_part:
                rel_parts.append(rhythm_part[:85])
        if rel_parts:
            segments.append(f"我和他眼下的相处感受：{'；'.join(rel_parts)}")
    logical_dt = _instant(materials.get("logical_time")) if isinstance(materials, Mapping) else None
    already_surfaced_compact = re.sub(r"\s+", "", "".join(segments))
    imp_memories: list[str] = []
    seen_imp_heads: set[str] = set()
    for imp in _material_entries(materials, "private_impressions"):
        if not isinstance(imp, Mapping) or imp.get("privacy_class") == "withhold":
            continue
        if _is_private_impression_stale(imp, logical_dt):
            continue
        refl = str(imp.get("reflection_summary") or imp.get("summary") or "").strip()
        if not refl or _is_corrupted_sampling_text(refl):
            continue
        imp_ts = _instant(imp.get("last_supported") or imp.get("first_seen"))
        if _silence_wait_superseded(refl, imp_ts, materials=materials, logical_time=logical_dt):
            continue
        refl_compact = re.sub(r"\s+", "", refl)
        refl_head = refl_compact[:24]
        if refl_head and refl_head in already_surfaced_compact:
            continue
        near_dup_key = refl_compact[:8]
        if near_dup_key and near_dup_key in seen_imp_heads:
            continue
        if near_dup_key:
            seen_imp_heads.add(near_dup_key)
        imp_memories.append(refl[:72])
        if len(imp_memories) >= 1:
            break
    if imp_memories:
        segments.append("心里记着我们之间的事：" + "｜".join(imp_memories))
    _due_markers = ("[今日到点", "[昨日刚过", "[明日将至")
    due_counterpart_item = next(
        (
            str(item)
            for item in (core_life_atlas.get("counterpart_recent_claims_and_facts") or ())
            if any(marker in str(item) for marker in _due_markers)
        ),
        "",
    )
    if not due_counterpart_item and lm_str and "心里记挂他的近况：" in lm_str:
        cp_clause = lm_str.split("心里记挂他的近况：", 1)[1].split("（", 1)[0].split("。", 1)[0]
        if any(marker in cp_clause for marker in _due_markers):
            due_counterpart_item = cp_clause.split("｜", 1)[0].strip()
    if due_counterpart_item:
        due_clean = re.sub(r"\[S\d+(?:\s*➔\s*S\d+)*\]", "", due_counterpart_item).strip()
        due_core = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", due_clean).removeprefix("他：").strip()
        companion_texts = _extract_companion_chat_texts(materials)
        already_followed = bool(
            companion_texts
            and due_core
            and not _is_unshared_in_companion_dialogue(due_core, companion_texts)
        )
        if due_clean and not already_followed:
            segments.append("刚好到点的他的事：" + _clip_narrative_clause(due_clean, 95))
    arcs = core_life_atlas.get("active_life_arcs_and_recent_clusters") or ()
    recent_comp_for_arcs = _extract_companion_chat_texts(materials)[-6:]
    fresh_arc_bits: list[str] = []
    mentioned_arc_bits: list[str] = []
    for arc_item in arcs[:5]:
        arc_clean = re.sub(r"\[[^\]]+\]", "", str(arc_item)).strip()
        arc_clean = _strip_superseded_silence_wait_clauses(
            arc_clean, None, materials=materials, logical_time=logical_dt
        )
        arc_clean = _strip_external_perception_telemetry(arc_clean)
        if not arc_clean or arc_clean.startswith("临近12点一场短促阵雨"):
            continue
        clipped_arc = _clip_narrative_clause(arc_clean, 120)
        if (
            recent_comp_for_arcs
            and _recent_novelty_ratio(clipped_arc, recent_comp_for_arcs) < 0.45
            and not _is_unshared_in_companion_dialogue(clipped_arc, recent_comp_for_arcs)
        ):
            mentioned_arc_bits.append(clipped_arc)
            continue
        fresh_arc_bits.append(clipped_arc)
    own_arc_bits: list[str] = (
        [*fresh_arc_bits[:3], *mentioned_arc_bits[:1]]
        if fresh_arc_bits
        else mentioned_arc_bits[:2]
    )
    raw_lm = materials.get("lived_moment")
    lm_str = (
        raw_lm
        if isinstance(raw_lm, str)
        else str(raw_lm.get("current_moment") or "")
        if isinstance(raw_lm, Mapping)
        else ""
    )
    if "我最近对身边人" in lm_str:
        npc_sub = lm_str.split("我最近对身边人", 1)[1].split("；", 1)[0].split("。", 1)[0].strip()
        if npc_sub:
            own_arc_bits.append("对身边人动机的揣摩：我最近对身边人" + npc_sub[:95])
    if "近期身上悬着的处境：" in lm_str:
        w_sub = lm_str.split("近期身上悬着的处境：", 1)[1].split("；", 1)[0].split("。", 1)[0].strip()
        if w_sub:
            own_arc_bits.append("身上悬着的处境：" + w_sub[:110])
    if own_arc_bits:
        segments.append("我自己手头正经历的事：" + " ｜ ".join(own_arc_bits[:4]))
    if not segments:
        return ""
    return "；".join(segments) + "。"


def _build_attention_spotlight(
    *,
    snapshot: Mapping[str, object] | None,
    result: Mapping[str, object],
    materials: Mapping[str, object],
    shortcuts: list[dict[str, object]],
    core_life_atlas: Mapping[str, list[str]],
) -> dict[str, object] | None:
    snap_cursor = snapshot.get("cursor") if isinstance(snapshot, Mapping) else None
    cursor_token = (
        f"{snap_cursor.get('sequence') or ''}:{snap_cursor.get('logical_time') or ''}".strip(":")
        if isinstance(snap_cursor, Mapping)
        else ""
    )
    snap_id = (
        str(
            snapshot.get("snapshot_id")
            or cursor_token
            or snapshot.get("logical_time")
            or snapshot.get("world_id")
            or ""
        ).strip()
        if isinstance(snapshot, Mapping)
        else ""
    )
    req = result.get("request")
    cur_msg = result.get("current_trigger_message")
    trig_ref = (
        str(
            req.get("trigger_ref")
            or req.get("call_id")
            or req.get("pinned_turn_id")
            or req.get("turn_id")
            or ""
        ).strip()
        if isinstance(req, Mapping)
        else ""
    )
    if not trig_ref and isinstance(cur_msg, Mapping):
        trig_ref = str(
            cur_msg.get("event_id") or cur_msg.get("message_id") or cur_msg.get("text") or ""
        ).strip()
    if not snap_id or not trig_ref:
        return None
    from ...character_interior.contracts import _material_entries

    candidates: list[dict[str, str]] = []
    for sc in shortcuts:
        if (
            isinstance(sc, Mapping)
            and sc.get("slice") in {"recent_self_experiences", "biographical_context"}
            and sc.get("shared_in_chat") is False
        ):
            preview = str(sc.get("preview") or "").strip()
            alias = str(sc.get("alias") or "").strip()
            if preview:
                candidates.append(
                    {
                        "focus_kind": "unshared_own_life",
                        "text": f"你自己刚经历/身上正悬着且还没跟对方提过的事：{preview[:110]}",
                        **({"alias": alias} if alias else {}),
                    }
                )
                break
    if not any(c["focus_kind"] == "unshared_own_life" for c in candidates):
        for arc in core_life_atlas.get("active_life_arcs_and_recent_clusters", ()):
            if "未提过" in arc or "未在聊天提过" in arc:
                candidates.append(
                    {
                        "focus_kind": "unshared_own_life",
                        "text": f"你自己近期还没跟对方提过的处境/经历：{arc[:115]}",
                    }
                )
                break
    aliases_map_spot = (
        result.get("expression_hard_boundaries", {}).get("source_ref_aliases")
        if isinstance(result.get("expression_hard_boundaries"), Mapping)
        else None
    )
    alias_to_canon_spot = (
        {
            alias: canonical
            for alias, canonical in aliases_map_spot.items()
            if isinstance(alias, str) and isinstance(canonical, str)
        }
        if isinstance(aliases_map_spot, Mapping)
        else {}
    )
    recalled_own_past_item: dict[str, str] | None = None
    prehistory_clusters_spot = core_life_atlas.get("prehistory_story_clusters") or ()
    top_prehistory_line = (
        str(prehistory_clusters_spot[0]).strip() if prehistory_clusters_spot else ""
    )
    for sc in shortcuts:
        if not isinstance(sc, Mapping):
            continue
        sc_alias = str(sc.get("alias") or "").strip()
        sc_canon = alias_to_canon_spot.get(sc_alias, sc_alias)
        sc_scopes = sc.get("scopes") if isinstance(sc.get("scopes"), list) else []
        if (
            sc.get("slice") in {"automatic_prefetch", "selected_recall"}
            and sc.get("shared_in_chat") is not True
            and (
                sc.get("slice") == "selected_recall"
                or (sc_alias and top_prehistory_line.startswith(f"[{sc_alias}]"))
            )
            and (
                "prehistory-record:" in sc_canon
                or (
                    "past_world" in sc_scopes
                    and "shared_history" not in sc_scopes
                    and not sc_canon.startswith(("experience:", "life-influence:", "dialogue"))
                )
            )
        ):
            preview = _strip_memory_boilerplate_prefix(
                str(sc.get("preview") or "").strip(),
                first_person_prehistory=True,
            )
            if preview:
                recalled_own_past_item = {
                    "focus_kind": "recalled_own_past",
                    "text": f"对方这话让你脑海里顺手闪过自己以前类似的经历：[{sc_alias}] {preview[:115]}",
                    **({"alias": sc_alias} if sc_alias else {}),
                }
                candidates.append(recalled_own_past_item)
                break
    for sc in shortcuts:
        if (
            isinstance(sc, Mapping)
            and sc.get("slice") == "perception"
            and sc.get("shared_in_chat") is not True
        ):
            preview = str(sc.get("preview") or "").strip()
            alias = str(sc.get("alias") or "").strip()
            if preview:
                candidates.append(
                    {
                        "focus_kind": "browsed_tidbit",
                        "text": f"手边刚刷到还没聊起过的闲事：{preview[:110]}",
                        **({"alias": alias} if alias else {}),
                    }
                )
                break
    seen_focus_kinds: set[str] = {c["focus_kind"] for c in candidates}
    for mu in _material_entries(materials, "memory_understandings"):
        if (
            not isinstance(mu, Mapping)
            or mu.get("status") not in {None, "active"}
            or mu.get("privacy_class") == "withhold"
        ):
            continue
        facet = str(mu.get("facet") or "").strip()
        summary = str(mu.get("summary") or "").strip()
        if not summary:
            continue
        if (
            facet == "open_curiosity" or facet.startswith("curiosity")
        ) and "open_curiosity" not in seen_focus_kinds:
            candidates.append(
                {
                    "focus_kind": "open_curiosity",
                    "text": f"心里对对方悬着的好奇/没摸准的事：{summary[:110]}",
                }
            )
            seen_focus_kinds.add("open_curiosity")
        elif (
            facet == "prospective_concern" or facet.startswith("prospective")
        ) and "prospective_concern" not in seen_focus_kinds:
            candidates.append(
                {
                    "focus_kind": "prospective_concern",
                    "text": f"心里记挂着对方之前提过的安排/近况：{summary[:110]}",
                }
            )
            seen_focus_kinds.add("prospective_concern")
        elif (
            facet == "shared_callback" or facet.startswith("shared")
        ) and "shared_callback" not in seen_focus_kinds:
            candidates.append(
                {
                    "focus_kind": "shared_callback",
                    "text": f"脑海里顺手闪过的你们旧梗/旧话头：{summary[:110]}",
                }
            )
            seen_focus_kinds.add("shared_callback")
        elif (
            facet == "personal_taste"
            or facet.startswith(("personal_taste", "aesthetic", "taste"))
        ) and "personal_taste" not in seen_focus_kinds:
            candidates.append(
                {
                    "focus_kind": "personal_taste",
                    "text": f"平时自己的审美喜好与个人看法：{summary[:110]}",
                }
            )
            seen_focus_kinds.add("personal_taste")
    imp_bits: list[str] = []
    seen_spot_imps: set[str] = set()
    spot_now = _instant(materials.get("logical_time")) if isinstance(materials, Mapping) else None
    for imp in _material_entries(materials, "private_impressions"):
        if not isinstance(imp, Mapping) or imp.get("privacy_class") == "withhold":
            continue
        if _is_private_impression_stale(imp, spot_now):
            continue
        refl = str(imp.get("reflection_summary") or imp.get("summary") or "").strip()
        if not refl or _is_corrupted_sampling_text(refl):
            continue
        imp_ts = _instant(imp.get("last_supported") or imp.get("first_seen"))
        if _silence_wait_superseded(refl, imp_ts, materials=materials, logical_time=spot_now):
            continue
        if refl in seen_spot_imps:
            continue
        seen_spot_imps.add(refl)
        imp_bits.append(refl[:95])
        if len(imp_bits) >= 2:
            break
    if imp_bits:
        candidates.append(
            {
                "focus_kind": "private_impression",
                "text": "心里还留着的一点私下心意或念头：" + "｜".join(imp_bits),
            }
        )
    for unr in _material_entries(materials, "unresolved"):
        if isinstance(unr, Mapping) and unr.get("privacy_class") != "withhold":
            u_txt = str(unr.get("text") or unr.get("summary") or unr.get("topic") or "").strip()
            if u_txt:
                candidates.append(
                    {
                        "focus_kind": "unresolved_thread",
                        "text": f"心里悬着还没落地的事：{u_txt[:110]}",
                    }
                )
                break
    affect = materials.get("affect")
    affect_entries: list[object] = []
    if isinstance(affect, Mapping):
        if isinstance(affect.get("stable_entries"), list):
            affect_entries.extend(affect["stable_entries"])
        if isinstance(affect.get("volatile_last_entry"), Mapping):
            affect_entries.append(affect["volatile_last_entry"])
    elif isinstance(affect, list):
        affect_entries.extend(affect)
    _pain_labels = {
        "hurt": "委屈受挫",
        "anger": "窝火烦躁",
        "sadness": "低落难受",
        "resentment": "闷气郁结",
        "anxiety": "悬心焦灼",
        "loneliness": "孤单空落",
        "guilt": "心里愧疚",
        "jealousy": "有点吃味介意",
        "embarrassment": "有点窘迫放不下",
        "boredom": "百无聊赖",
    }
    max_affect_bp = 0
    sore_affect_bits: list[str] = []
    sore_reason = ""
    for ae in affect_entries:
        if not isinstance(ae, Mapping) or ae.get("privacy_class") == "withhold":
            continue
        ep_sum = str(
            ae.get("summary") or ae.get("trigger_summary") or ae.get("cause_summary") or ""
        ).strip()
        for comp in ae.get("components") or ():
            if not isinstance(comp, Mapping):
                continue
            ibp = comp.get("intensity_bp")
            dim = str(comp.get("dimension") or "").strip()
            if isinstance(ibp, int) and not isinstance(ibp, bool):
                max_affect_bp = max(max_affect_bp, ibp)
                if dim in _pain_labels and ibp >= 2000:
                    deg = "很重" if ibp >= 6000 else "明显" if ibp >= 3800 else "隐隐"
                    lbl = f"{deg}的{_pain_labels[dim]}"
                    if lbl not in sore_affect_bits:
                        sore_affect_bits.append(lbl)
                    if ep_sum and not sore_reason:
                        sore_reason = ep_sum[:85]
    raw_lm_spot = materials.get("lived_moment")
    lm_spot_str = (
        raw_lm_spot
        if isinstance(raw_lm_spot, str)
        else str(raw_lm_spot.get("current_moment") or "")
        if isinstance(raw_lm_spot, Mapping)
        else ""
    )
    if not sore_reason and "近期身上悬着的处境：" in lm_spot_str:
        sore_reason = (
            lm_spot_str.split("近期身上悬着的处境：", 1)[1]
            .split("。", 1)[0]
            .split("；", 1)[0]
            .strip()[:95]
        )
    if sore_affect_bits or sore_reason:
        sore_desc = (
            f"{'、'.join(sore_affect_bits[:2])}（{sore_reason}）"
            if sore_affect_bits and sore_reason
            else "、".join(sore_affect_bits[:2])
            if sore_affect_bits
            else sore_reason
        )
        if sore_desc:
            candidates.append(
                {
                    "focus_kind": "own_sore_spot",
                    "text": f"你自己身上正带着的一点情绪与处境：{sore_desc[:115]}",
                }
            )
    prior_claims = core_life_atlas.get("counterpart_recent_claims_and_facts") or ()
    if prior_claims and not any(c["focus_kind"] == "unshared_own_life" for c in candidates):
        first_claim = str(prior_claims[0]).strip()
        if first_claim:
            candidates.append(
                {
                    "focus_kind": "counterpart_prior_claim",
                    "text": f"对方此前在聊天或近况里亲口提过的说法/处境：{first_claim[:125]}",
                }
            )
    raw_rel = materials.get("relationship")
    rel_list = (
        [raw_rel]
        if isinstance(raw_rel, Mapping) and "items" not in raw_rel
        else _material_entries(materials, "relationship")
    )
    _spot_stage_labels = {
        "acquaintance": "初识",
        "friend": "普通朋友",
        "close_friend": "熟稔好友",
        "ambiguous": "心照不宣的暧昧",
        "lover": "恋人",
    }
    for rel in rel_list[:1]:
        if not isinstance(rel, Mapping) or rel.get("privacy_class") == "withhold":
            continue
        raw_st = str(rel.get("stage") or "").strip()
        st_clause = f"当前公开阶段为{_spot_stage_labels.get(raw_st, raw_st)}，" if raw_st else ""
        rv = rel.get("variables") if isinstance(rel.get("variables"), Mapping) else {}
        c_bp = rv.get("closeness_bp")
        m_bp = rv.get("mutuality_bp")
        t_bp = rv.get("trust_bp")
        if (
            isinstance(c_bp, int)
            and not isinstance(c_bp, bool)
            and isinstance(m_bp, int)
            and not isinstance(m_bp, bool)
            and (
                (m_bp < 2500 and c_bp - m_bp >= 400)
                or (isinstance(t_bp, int) and t_bp < 1500 and c_bp >= 1500)
            )
        ):
            candidates.append(
                {
                    "focus_kind": "relational_asymmetry",
                    "text": f"{st_clause}心里隐约觉得两人目前的投入与交底还不算对等，多少留着一点分寸",
                }
            )
    if not candidates:
        return None
    threshold_bp = 4800
    if max_affect_bp >= 2500:
        threshold_bp += 1200
    if len(candidates) >= 3:
        threshold_bp += 600
    threshold_bp = min(threshold_bp, 6800)
    if any(c["focus_kind"] == "unshared_own_life" for c in candidates):
        threshold_bp = max(threshold_bp, 6200)
    if recalled_own_past_item is not None:
        threshold_bp = max(threshold_bp, 6400)
    digest = hashlib.sha256(f"{snap_id}:{trig_ref}".encode("utf-8")).digest()
    roll_bp = int.from_bytes(digest[:4], "big") % 10000
    if roll_bp >= threshold_bp:
        return None
    chosen = candidates[int.from_bytes(digest[4:8], "big") % len(candidates)]
    life_kinds = {
        "unshared_own_life",
        "recalled_own_past",
        "browsed_tidbit",
        "personal_taste",
        "shared_callback",
    }
    complementary_pool = [
        c
        for c in candidates
        if (c["focus_kind"] in life_kinds) != (chosen["focus_kind"] in life_kinds)
    ]
    side_item: dict[str, str] | None = None
    if recalled_own_past_item is not None and chosen["focus_kind"] != "recalled_own_past":
        side_item = recalled_own_past_item
    elif complementary_pool and (int.from_bytes(digest[8:12], "big") % 10000) < 7200:
        side_item = complementary_pool[
            int.from_bytes(digest[12:16], "big") % len(complementary_pool)
        ]
    spotlight_payload: dict[str, object] = {
        "contract": "stochastic-salience-spotlight.1",
        "focus_kind": chosen["focus_kind"],
        "mind_foreground": chosen["text"],
        **({"citable_alias": chosen["alias"]} if chosen.get("alias") else {}),
    }
    if side_item is not None:
        spotlight_payload["peripheral_material"] = side_item["text"]
        if side_item.get("alias"):
            spotlight_payload["peripheral_citable_alias"] = side_item["alias"]
    spotlight_payload["note"] = (
        "点开手机这一秒，这缕念头或手边闲事正巧在你脑海余光里掠过（仅注意力背景；"
        "是否顺手带出或只留在心里，全由你决定；"
        "S编号仅用于 claims.source_refs，切勿写进聊天 messages）。"
    )
    return spotlight_payload


from .walking_in import (
    _AFFECT_CN_LABELS,
    _AFFECT_FELT_TEXTURE,
    _AFFECT_FELT_TEXTURE_3TIER,
    _counterpart_reply_timeline,
    _extract_authored_relationship_note,
    _felt_affect_experiential_gloss,
    _is_corrupted_sampling_text,
    _is_private_impression_stale,
    _silence_wait_superseded,
    _strip_superseded_silence_wait_clauses,
    _walking_in_impression,
    _walking_in_open_curiosity,
    _walking_in_personal_taste,
    _walking_in_relational_habit,
    _walking_in_relational_tension,
    _walking_in_residue,
    _walking_in_stage_posture,
)


AFFECT_RELATIONSHIP_SPEC = PluginDomainSpec(
    plugin_id="affect_relationship",
    title_zh="情绪评估与关系动力学引擎",
    phases=("occasion", "present", "consider", "consequence"),
    owned_modules=(
        "src/companion_daemon/world_v2/affect_proposal_compiler.py",
        "src/companion_daemon/world_v2/affect_acceptance_runtime.py",
        "src/companion_daemon/world_v2/appraisal_proposal_compiler.py",
        "src/companion_daemon/world_v2/appraisal_proposal_worker.py",
        "src/companion_daemon/world_v2/appraisal_acceptance_runtime.py",
        "src/companion_daemon/world_v2/relationship_proposal_compiler.py",
        "src/companion_daemon/world_v2/relationship_acceptance_runtime.py",
        "src/companion_daemon/world_v2/relationship_adjustment_compiler.py",
        "src/companion_daemon/world_v2/relationship_adjustment_worker.py",
        "src/companion_daemon/world_v2/private_impression_producer.py",
        "src/companion_daemon/world_v2/mood_view.py",
    ),
    material_slices=(
        "affect",
        "appraisals",
        "relationship",
        "private_impressions",
        "unresolved",
    ),
    capabilities=(
        "eight_dimension_affect_decay",
        "lazarus_cognitive_appraisal",
        "four_axis_sociometer_relationship",
        "five_stage_relationship_progression",
        "private_impression_consolidation",
        "inner_continuity_and_attention_spotlight",
    ),
    hard_boundaries=(
        "emotion_and_relationship_describe_inner_experience_not_behavior_script",
        "relationship_stage_transitions_require_evidence_and_hysteresis",
    ),
    summary=(
        "维护八维情绪（半衰期衰减与残余情绪）、Lazarus 认知评估、"
        "四轴关系计量器（亲密度/信任度/双向性/尊重度）、五阶段演进与内心连续叙事。"
    ),
)


class AffectRelationshipPlugin(BaseWorldPlugin):
    """Concrete domain plugin for Affect, Appraisal & Relationship Dynamics."""

    def __init__(self) -> None:
        super().__init__(AFFECT_RELATIONSHIP_SPEC)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        base = super().inspect_turn_slice(materials, context_window)
        rel = materials.get("relationship")
        rel_entry = (
            rel[0]
            if isinstance(rel, list) and rel and isinstance(rel[0], Mapping)
            else rel
            if isinstance(rel, Mapping)
            else {}
        )
        impressions = materials.get("private_impressions")
        imp_items = (
            impressions.get("items")
            if isinstance(impressions, Mapping) and isinstance(impressions.get("items"), list)
            else impressions
            if isinstance(impressions, list)
            else []
        )
        return {
            **base,
            "relationship_stage": rel_entry.get("stage"),
            "relationship_variables": rel_entry.get("variables"),
            "private_impression_count": len(imp_items),
        }


__all__ = [
    "AFFECT_RELATIONSHIP_SPEC",
    "AffectRelationshipPlugin",
    "_AFFECT_CN_LABELS",
    "_AFFECT_FELT_TEXTURE",
    "_AFFECT_FELT_TEXTURE_3TIER",
    "_bp_intensity_label",
    "_build_attention_spotlight",
    "_build_inner_continuity_narrative",
    "_detelemetrize_inner_moment_bp",
    "_extract_authored_relationship_note",
    "_felt_affect_experiential_gloss",
    "_is_corrupted_sampling_text",
    "_walking_in_impression",
    "_walking_in_open_curiosity",
    "_walking_in_personal_taste",
    "_walking_in_relational_habit",
    "_walking_in_relational_tension",
    "_walking_in_residue",
    "_walking_in_stage_posture",
    "compact_affect_relationship_slices",
]
