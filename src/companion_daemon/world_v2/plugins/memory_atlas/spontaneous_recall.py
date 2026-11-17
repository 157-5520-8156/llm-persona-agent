from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import re
from zoneinfo import ZoneInfo

from ..affect_relationship.walking_in import _is_corrupted_sampling_text
from ..bus import _instant, _material_entries
from ..fate_world.walking_in import _to_first_person_self_reference
from .disclosure_ledger import (
    _extract_concrete_story_anchors,
    _has_disclosure_ledger,
    _is_unshared_in_companion_dialogue,
    _lookup_disclosed_claim,
)

def _walking_in_spontaneous_memory_flash(
    *,
    automatic_prefetch: object = None,
    remembered_material: object = None,
    companion_texts: Sequence[str] = (),
    materials: Mapping[str, object] | None = None,
    logical_time: datetime | None = None,
) -> str | None:
    candidates: list[Mapping[str, object]] = []
    if isinstance(automatic_prefetch, Mapping) and isinstance(automatic_prefetch.get("items"), list):
        for it in automatic_prefetch["items"]:
            if isinstance(it, Mapping):
                candidates.append(it)
    elif isinstance(automatic_prefetch, list):
        for it in automatic_prefetch:
            if isinstance(it, Mapping):
                candidates.append(it)
    if isinstance(remembered_material, list):
        for it in remembered_material:
            if isinstance(it, Mapping):
                candidates.append(it)
    zone = ZoneInfo("Asia/Shanghai")
    today_local = logical_time.astimezone(zone).date() if logical_time is not None else None
    parsed_prehistory: list[dict[str, object]] = []
    seen_clean_texts: set[str] = set()
    for item in candidates:
        if item.get("privacy_class") == "withhold" or item.get("privacy_ceiling") == "withhold":
            continue
        src_ref = str(item.get("source_ref") or item.get("candidate_id") or "").strip()
        src_slice = str(item.get("source_slice") or "").strip()
        prehistory_meta = item.get("prehistory")
        excerpts = item.get("source_excerpts")
        is_prehistory = (
            isinstance(prehistory_meta, Mapping)
            or src_ref.startswith("prehistory-record:")
            or (
                isinstance(excerpts, list)
                and any(
                    isinstance(ex, Mapping)
                    and (
                        ex.get("source_kind") == "prehistory"
                        or str(ex.get("source_id") or "").startswith("prehistory-record:")
                    )
                    for ex in excerpts
                )
            )
        )
        is_lived_experience = not is_prehistory and (
            src_slice in {"recent_experiences", "world_life"}
            or src_ref.startswith(("experience:", "occurrence:"))
            or (
                isinstance(excerpts, list)
                and any(
                    isinstance(ex, Mapping)
                    and (
                        ex.get("source_kind") == "experience"
                        or str(ex.get("source_id") or "").startswith("experience:")
                    )
                    for ex in excerpts
                )
            )
        )
        if not is_prehistory and not is_lived_experience:
            continue
        if is_lived_experience and today_local is not None:
            occ_dt = _instant(
                item.get("occurred_to")
                or item.get("occurred_from")
                or item.get("occurred_at")
                or item.get("settled_at")
            )
            if occ_dt is not None and (today_local - occ_dt.astimezone(zone).date()).days < 1:
                continue
        raw_text = ""
        ref_candidates: list[object] = [src_ref]
        record_ids: set[str] = set()
        related_ids: set[str] = set()
        episode_refs: set[str] = set()
        if src_ref.startswith("prehistory-record:"):
            record_ids.add(src_ref.split(":window:", 1)[0])
        if isinstance(prehistory_meta, Mapping):
            for r_id in prehistory_meta.get("related_record_refs") or ():
                if isinstance(r_id, str) and r_id:
                    related_ids.add(r_id)
            for ep in prehistory_meta.get("episodes") or ():
                if isinstance(ep, Mapping) and isinstance(ep.get("episode_ref"), str):
                    episode_refs.add(ep["episode_ref"])
            story_meta = prehistory_meta.get("story")
            if isinstance(story_meta, Mapping):
                rec_ref = story_meta.get("record_ref")
                if isinstance(rec_ref, str) and rec_ref:
                    ref_candidates.append(rec_ref)
                    record_ids.add(rec_ref)
                for rel in story_meta.get("relations") or ():
                    if isinstance(rel, Mapping):
                        for k in ("left_record_id", "right_record_id", "other_record_ref"):
                            v = rel.get(k)
                            if isinstance(v, str) and v:
                                related_ids.add(v)
        if isinstance(item.get("text"), str) and item["text"].strip():
            raw_text = item["text"].strip()
        elif isinstance(item.get("source_excerpt"), str) and item["source_excerpt"].strip():
            raw_text = item["source_excerpt"].strip()
        if isinstance(excerpts, list):
            for ex in excerpts:
                if isinstance(ex, str) and ex.strip():
                    if not raw_text:
                        raw_text = ex.strip()
                elif isinstance(ex, Mapping):
                    ref_candidates.extend(
                        (ex.get("source_id"), ex.get("authority_event_ref"), ex.get("source_ref"))
                    )
                    sid = ex.get("source_id")
                    if isinstance(sid, str) and sid.startswith("prehistory-record:"):
                        record_ids.add(sid.split(":window:", 1)[0])
                    ex_pre = ex.get("prehistory")
                    if isinstance(ex_pre, Mapping):
                        for r_id in ex_pre.get("related_record_refs") or ():
                            if isinstance(r_id, str) and r_id:
                                related_ids.add(r_id)
                        for ep in ex_pre.get("episodes") or ():
                            if isinstance(ep, Mapping) and isinstance(ep.get("episode_ref"), str):
                                episode_refs.add(ep["episode_ref"])
                        ex_story = ex_pre.get("story")
                        if isinstance(ex_story, Mapping):
                            for rel in ex_story.get("relations") or ():
                                if isinstance(rel, Mapping):
                                    for k in ("left_record_id", "right_record_id", "other_record_ref"):
                                        v = rel.get(k)
                                        if isinstance(v, str) and v:
                                            related_ids.add(v)
                    if not raw_text and isinstance(ex.get("text"), str) and ex["text"].strip():
                        raw_text = ex["text"].strip()
        if not raw_text:
            continue
        clean_text = _to_first_person_self_reference(
            re.sub(r"^(?:\[[^\]]+\]\s*)+", "", raw_text)
            .strip()
            .rstrip("。；; ")
            .replace("\n", " ")
            .replace("。", "，")
            .replace("；", "，")
        )
        if not clean_text or clean_text in seen_clean_texts:
            continue
        seen_clean_texts.add(clean_text)
        if len(clean_text) > 165:
            clean_text = clean_text[:164].rstrip("，、 ") + "…"
        disclosed = _lookup_disclosed_claim(ref_candidates, materials=materials)
        is_shared = False
        if disclosed is not None:
            is_shared = True
            claim_preview = disclosed["claim_text"].replace("\n", " ").strip()
            if len(claim_preview) > 26:
                claim_preview = claim_preview[:25] + "…"
            status_tag = f"此前已在聊天提过：“{claim_preview}”"
        elif (
            item.get("shared_in_chat") is True
            or item.get("already_shared_in_chat") is True
            or (
                not _has_disclosure_ledger(materials)
                and item.get("shared_in_chat") is not False
                and companion_texts
                and not _is_unshared_in_companion_dialogue(clean_text, companion_texts)
            )
        ):
            is_shared = True
            status_tag = "此前已在聊天提过"
        else:
            status_tag = "过往经历，从未在聊天提过"
        parsed_prehistory.append(
            {
                "clean_text": clean_text,
                "is_shared": is_shared,
                "status_tag": status_tag,
                "record_ids": record_ids,
                "related_ids": related_ids,
                "episode_refs": episode_refs,
            }
        )
    if not parsed_prehistory:
        return None
    primary = next((p for p in parsed_prehistory if not p["is_shared"]), parsed_prehistory[0])
    primary_text = str(primary["clean_text"])
    status_tag = str(primary["status_tag"])
    primary_rec_ids: set[str] = set(primary["record_ids"])  # type: ignore[arg-type]
    primary_rel_ids: set[str] = set(primary["related_ids"])  # type: ignore[arg-type]
    primary_ep_refs: set[str] = set(primary["episode_refs"])  # type: ignore[arg-type]
    neighbor_text = ""
    for candidate in parsed_prehistory:
        if candidate is primary:
            continue
        cand_rec_ids: set[str] = set(candidate["record_ids"])  # type: ignore[arg-type]
        cand_rel_ids: set[str] = set(candidate["related_ids"])  # type: ignore[arg-type]
        cand_ep_refs: set[str] = set(candidate["episode_refs"])  # type: ignore[arg-type]
        is_causal_neighbor = bool(
            (cand_rec_ids & primary_rel_ids)
            or (primary_rec_ids & cand_rel_ids)
            or (cand_ep_refs and (cand_ep_refs & primary_ep_refs))
        )
        if is_causal_neighbor:
            neighbor_text = str(candidate["clean_text"])[:92]
            if len(str(candidate["clean_text"])) > 92:
                neighbor_text = neighbor_text.rstrip("，、 ") + "…"
            break
    body_text = (
        f"{primary_text}｜关联前因/后续：{neighbor_text}"
        if neighbor_text
        else primary_text
    )
    return (
        f"脑海顺带闪过的旧事：{body_text}"
        f"（{status_tag}，仅心头自然闪回，是否顺势提起完全由你决定）"
    )
_DYNAMIC_COUNTERPART_FACT_PREDICATES: frozenset[str] = frozenset(
    {
        "situation.recent",
        "schedule.commitment",
        "activity.current",
        "location.current",
        "health.condition",
    }
)
_BASELINE_COUNTERPART_FACT_PREDICATES: frozenset[str] = frozenset(
    {
        "preference.likes",
        "preference.dislikes",
        "routine.habit",
        "interest.activity",
        "possession.item",
        "relationship.person",
    }
)
def _walking_in_counterpart_recent_life(
    *,
    relevant_facts: object = None,
    automatic_prefetch: object = None,
    logical_time: datetime | None = None,
    actor_ref: str | None = None,
    materials: Mapping[str, object] | None = None,
) -> str | None:
    candidates: list[Mapping[str, object]] = []
    if isinstance(relevant_facts, list):
        for item in relevant_facts:
            if isinstance(item, Mapping):
                candidates.append(item)
    if isinstance(automatic_prefetch, Mapping) and isinstance(automatic_prefetch.get("items"), list):
        for item in automatic_prefetch["items"]:
            if isinstance(item, Mapping) and (
                item.get("source_slice") == "relevant_facts"
                or item.get("authority") == "fact"
            ):
                candidates.append(item)
    portrait_notes: list[str] = []
    prospective_notes: list[str] = []
    if isinstance(materials, Mapping):
        for mu in _material_entries(materials, "memory_understandings"):
            if not isinstance(mu, Mapping) or mu.get("privacy_class") == "withhold":
                continue
            if mu.get("status") not in {None, "active"}:
                continue
            facet = str(mu.get("facet") or "").strip()
            mu_sum = (
                str(mu.get("summary") or "")
                .replace("\n", " ")
                .strip()
                .rstrip("。；; ")
                .replace("。", "，")
                .replace("；", "，")
            )
            if not mu_sum:
                continue
            if facet == "counterpart_portrait" or facet.startswith("counterpart"):
                if len(portrait_notes) < 2:
                    portrait_notes.append(mu_sum[:78] + ("…" if len(mu_sum) > 78 else ""))
            elif facet == "prospective_concern" or facet.startswith("prospective"):
                if len(prospective_notes) < 2:
                    prospective_notes.append(mu_sum[:78] + ("…" if len(mu_sum) > 78 else ""))
    if not candidates and not portrait_notes and not prospective_notes:
        return None
    visible_cp_tail: list[str] = []
    if isinstance(materials, Mapping):
        rd = materials.get("recent_dialogue")
        rd_rows = (
            rd
            if isinstance(rd, list)
            else (
                [*(rd.get("stable_turns") or ()), *([rd["volatile_last_turn"]] if isinstance(rd.get("volatile_last_turn"), Mapping) else [])]
                if isinstance(rd, Mapping)
                else []
            )
        )
        for row in rd_rows[-14:]:
            if isinstance(row, Mapping) and str(row.get("speaker") or "") == "counterpart":
                t = str(row.get("text") or "").strip().replace("\n", " ")
                if t:
                    visible_cp_tail.append(t)
    zone = ZoneInfo("Asia/Shanghai")
    now_local_date = logical_time.astimezone(zone).date() if logical_time is not None else None
    primary_snippets: list[str] = []
    baseline_snippets: list[str] = []
    tail_dup_snippets: list[str] = []
    seen_texts: set[str] = set()
    for item in candidates:
        if item.get("privacy_class") == "withhold" or item.get("privacy_ceiling") == "withhold":
            continue
        subj = item.get("subject_ref")
        subj_refs = item.get("subject_refs")
        if isinstance(subj, str) and subj:
            if subj == actor_ref or subj.startswith(("agent:", "npc:")):
                continue
        elif isinstance(subj_refs, list) and subj_refs:
            if not any(
                isinstance(r, str) and r != actor_ref and not r.startswith(("agent:", "npc:"))
                for r in subj_refs
            ):
                continue
        pred = str(item.get("predicate_code") or "").strip()
        is_dynamic = not pred or pred in _DYNAMIC_COUNTERPART_FACT_PREDICATES
        is_baseline = bool(pred and pred in _BASELINE_COUNTERPART_FACT_PREDICATES)
        if not is_dynamic and not is_baseline:
            continue
        raw_ts = (
            item.get("occurred_at")
            or item.get("occurred_to")
            or item.get("occurred_from")
            or item.get("updated_at")
        )
        occ_dt = _instant(raw_ts)
        age_prefix = ""
        if is_dynamic:
            if occ_dt is not None and now_local_date is not None:
                day_diff = (now_local_date - occ_dt.astimezone(zone).date()).days
                if day_diff > 10:
                    continue
                if day_diff <= 0:
                    age_prefix = "[今天]"
                elif day_diff == 1:
                    age_prefix = "[昨天]"
                else:
                    age_prefix = f"[{day_diff}天前]"
            elif not pred:
                continue
        val = item.get("value")
        raw_text = str(
            item.get("source_excerpt")
            or (val.get("text") if isinstance(val, Mapping) else "")
            or item.get("text")
            or ""
        ).strip()
        if not raw_text:
            continue
        clean = (
            re.sub(r"^(?:\[[^\]]+\]\s*)+", "", raw_text)
            .strip()
            .rstrip("。；; ")
            .replace("\n", " ")
            .replace("。", "，")
            .replace("；", "，")
        )
        if not clean or clean in seen_texts:
            continue
        seen_texts.add(clean)
        is_tail_dup = any(clean[:12] in tail_txt for tail_txt in visible_cp_tail)
        if len(clean) > 46:
            clean = clean[:45].rstrip("，、 ") + "…"
        formatted = f"{age_prefix}{clean}" if age_prefix else clean
        if is_baseline:
            if not is_tail_dup and len(baseline_snippets) < 2:
                baseline_snippets.append(formatted)
        elif is_tail_dup:
            tail_dup_snippets.append(formatted)
        else:
            primary_snippets.append(formatted)
    snippets = (prospective_notes[:1] + primary_snippets)[:2]
    clauses: list[str] = []
    if snippets:
        clauses.append(
            "心里记挂他的近况："
            + "｜".join(snippets)
            + "（仅你记得他提过的近况，是否顺口关心或问起由你决定）"
        )
    know_bits = [*portrait_notes[:1], *baseline_snippets[: (1 if portrait_notes else 2)]]
    if know_bits:
        clauses.append("平时对他的了解与喜好印象：" + "｜".join(know_bits))
    if not clauses:
        return None
    return "。".join(clauses)

def _walking_in_shared_dialogue_callback(
    *,
    automatic_prefetch: object = None,
    remembered_material: object = None,
    unresolved: object = None,
    materials: Mapping[str, object] | None = None,
) -> str | None:
    candidates: list[Mapping[str, object]] = []
    if isinstance(automatic_prefetch, Mapping) and isinstance(automatic_prefetch.get("items"), list):
        for it in automatic_prefetch["items"]:
            if isinstance(it, Mapping):
                candidates.append(it)
    elif isinstance(automatic_prefetch, list):
        for it in automatic_prefetch:
            if isinstance(it, Mapping):
                candidates.append(it)
    if isinstance(remembered_material, list):
        for it in remembered_material:
            if isinstance(it, Mapping):
                candidates.append(it)
    visible_diag_tail: list[str] = []
    if isinstance(materials, Mapping):
        rd = materials.get("recent_dialogue")
        rd_rows = (
            rd.get("stable_turns")
            if isinstance(rd, Mapping) and isinstance(rd.get("stable_turns"), list)
            else rd
            if isinstance(rd, list)
            else []
        )
        for row in rd_rows[-14:]:
            if isinstance(row, Mapping):
                t = str(row.get("text") or "").strip().replace("\n", " ")
                if t:
                    visible_diag_tail.append(t)
        if isinstance(rd, Mapping) and isinstance(rd.get("volatile_last_turn"), Mapping):
            vt = str(rd["volatile_last_turn"].get("text") or "").strip().replace("\n", " ")
            if vt:
                visible_diag_tail.append(vt)
    two_way_Dialogues: list[str] = []
    one_way_Dialogues: list[str] = []
    for item in candidates:
        if item.get("privacy_class") == "withhold" or item.get("privacy_ceiling") == "withhold":
            continue
        src_ref = str(item.get("source_ref") or item.get("candidate_id") or "").strip()
        src_slice = str(item.get("source_slice") or "").strip()
        authority = str(item.get("authority") or "").strip()
        raw_text = str(item.get("text") or item.get("source_excerpt") or "").strip()
        is_shared_dialogue = (
            src_slice == "recent_dialogue"
            or authority == "dialogue_record"
            or src_ref.startswith(("dialogue-episode:", "dialogue:"))
            or raw_text.startswith("一段聊天：")
        )
        if not is_shared_dialogue or not raw_text:
            continue
        lines: list[str] = []
        for raw_line in raw_text.splitlines():
            line_s = raw_line.strip()
            if not line_s or line_s == "一段聊天：":
                continue
            line_s = re.sub(r"^(?:\[[^\]]+\]\s*)+", "", line_s).strip()
            if line_s:
                lines.append(
                    line_s.rstrip("。；; ")
                    .replace("。", "，")
                    .replace("；", "，")
                    .replace(";", "，")
                )
        if not lines:
            continue
        if visible_diag_tail and any(
            any(
                len(re.sub(r"^(?:他|我)\s*[:：]\s*", "", l).strip()) >= 6
                and re.sub(r"^(?:他|我)\s*[:：]\s*", "", l).strip()[:12] in tail_txt
                for tail_txt in visible_diag_tail
            )
            for l in lines
        ):
            continue
        has_counterpart = any(l.startswith("他") for l in lines)
        has_self = any(l.startswith("我") for l in lines)
        snippet = " / ".join(lines[:2])
        if len(snippet) > 74:
            snippet = snippet[:73].rstrip("，、 ") + "…"
        if has_counterpart and has_self:
            two_way_Dialogues.append(snippet)
        else:
            one_way_Dialogues.append(snippet)
    chosen_dialogue = (
        two_way_Dialogues[0]
        if two_way_Dialogues
        else (one_way_Dialogues[0] if one_way_Dialogues else None)
    )
    if chosen_dialogue:
        linked_reflection = ""
        if isinstance(materials, Mapping):
            d_anchors = _extract_concrete_story_anchors(chosen_dialogue)
            for mu in _material_entries(materials, "memory_understandings"):
                if not isinstance(mu, Mapping) or mu.get("privacy_class") == "withhold":
                    continue
                if mu.get("status") not in {None, "active"}:
                    continue
                mu_facet = str(mu.get("facet") or "").strip()
                is_shared_cb = mu_facet == "shared_callback" or mu_facet.startswith("shared")
                if mu_facet == "subjective_relationship" or is_shared_cb:
                    mu_sum = str(mu.get("summary") or "").replace("\n", " ").strip()
                    if any(npc in mu_sum for npc in ("林晚", "周叙", "周雨微", "范予安")) and not any(
                        tok in mu_sum for tok in ("他", "Geoff", "我们", "聊天")
                    ):
                        continue
                    anchor_hit = bool(d_anchors and (d_anchors & _extract_concrete_story_anchors(mu_sum)))
                    if mu_sum and (anchor_hit or (not is_shared_cb and (not d_anchors or not linked_reflection))):
                        linked_reflection = (
                            mu_sum.rstrip("。；; ")
                            .replace("。", "，")
                            .replace("；", "，")
                            .replace(";", "，")[:52]
                        )
                        if anchor_hit:
                            break
            if not linked_reflection:
                for imp in _material_entries(materials, "private_impressions"):
                    if not isinstance(imp, Mapping) or imp.get("privacy_class") == "withhold":
                        continue
                    imp_sum = str(
                        imp.get("reflection_summary")
                        or imp.get("summary")
                        or imp.get("text")
                        or ""
                    ).replace("\n", " ").strip()
                    if (
                        imp_sum
                        and not _is_corrupted_sampling_text(imp_sum)
                        and (not d_anchors or bool(d_anchors & _extract_concrete_story_anchors(imp_sum)))
                    ):
                        linked_reflection = (
                            imp_sum.rstrip("。；; ")
                            .replace("。", "，")
                            .replace("；", "，")
                            .replace(";", "，")[:52]
                        )
                        break
            if not linked_reflection:
                for rel in _material_entries(materials, "relationship")[:1]:
                    if not isinstance(rel, Mapping) or rel.get("privacy_class") == "withhold":
                        continue
                    sigs = rel.get("recent_authored_signals")
                    if isinstance(sigs, (list, tuple)):
                        for sig in sigs[:1]:
                            if isinstance(sig, Mapping) and isinstance(sig.get("signal_code"), str):
                                linked_reflection = (
                                    sig["signal_code"]
                                    .strip()
                                    .rstrip("。；; ")
                                    .replace("。", "，")
                                    .replace("；", "，")
                                    .replace(";", "，")[:52]
                                )
                                break
        chain_tail = f" ➔ 由此留下的体会/心意：{linked_reflection}" if linked_reflection else ""
        return (
            f"被勾起的你们旧话头/小梗：{chosen_dialogue}{chain_tail}"
            "（你们之前聊过的旧话头，仅心头闪回，是否拿来打趣、接梗或翻旧账由你决定）"
        )
    if isinstance(unresolved, list):
        for th in unresolved:
            if not isinstance(th, Mapping) or th.get("privacy_class") == "withhold":
                continue
            if th.get("status") not in {None, "open", "active"}:
                continue
            th_text = str(
                th.get("summary")
                or th.get("topic")
                or th.get("text")
                or th.get("anchor_excerpt")
                or ""
            ).strip()
            if not th_text:
                continue
            clean_th = th_text.rstrip("。；; ").replace("\n", " ").replace("。", "，")
            if len(clean_th) > 68:
                clean_th = clean_th[:67].rstrip("，、 ") + "…"
            return (
                f"被勾起的你们旧话头/小梗：{clean_th}"
                "（此前留下的未完话头，是否顺手提起由你决定）"
            )
    if isinstance(materials, Mapping):
        for mu in _material_entries(materials, "memory_understandings"):
            if not isinstance(mu, Mapping) or mu.get("privacy_class") == "withhold":
                continue
            if mu.get("status") not in {None, "active"}:
                continue
            mu_facet = str(mu.get("facet") or "").strip()
            if mu_facet == "shared_callback" or mu_facet.startswith("shared"):
                mu_sum = str(mu.get("summary") or "").strip()
                if not mu_sum:
                    continue
                clean_cb = mu_sum.rstrip("。；; ").replace("\n", " ").replace("。", "，")
                if len(clean_cb) > 68:
                    clean_cb = clean_cb[:67].rstrip("，、 ") + "…"
                return (
                    f"被勾起的你们旧话头/小梗：{clean_cb}"
                    "（你们之间留下的老梗或随口约定，是否顺手提起由你决定）"
                )
    return None
