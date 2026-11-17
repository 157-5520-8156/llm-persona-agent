"""Memory & Autobiographical Atlas Domain Package (`plugins/memory_atlas`).

Owns:
- 3-Layer Autobiographical Memory Tree (`_build_memory_tree_index`)
- Core Life & Relationship Causal Atlas (`_build_core_life_atlas`)
- Citable Memory Shortcuts (`_citable_memory_shortcuts`)
- 14-Day Faded Memory Grain (`_apply_faded_grain_to_prefetch_materials`)
- Unshared Experience & Prior-Knowledge Mismatch Annotation (`_annotate_unshared_materials_and_trigger`)
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
import re
from zoneinfo import ZoneInfo

from ..bus import BaseWorldPlugin, PluginDomainSpec, _format_duration_human
from .disclosure_ledger import _clip_narrative_clause

_DEFAULT_LOCAL_TZ = ZoneInfo("Asia/Shanghai")

_PREHISTORY_GENESIS_HEADER_RE = re.compile(
    r"^\s*\[该经历或信息在World启动前已为该角色所知[^\]]*\]\s*"
)
_PREHISTORY_RECORD_SPAN_RE = re.compile(
    r"^\s*\[记录时段\s+(\d{4})-(\d{2})-\d{2}[^\]]*?至\s+(\d{4})-(\d{2})-\d{2}[^\]]*\]\s*"
)
_PREHISTORY_EVENT_SPAN_RE = re.compile(
    r"\[事件发生时间\s+(\d{4})(?:-(\d{2}))?[^\]]*\]\s*"
)
_BUREAUCRATIC_JARGON_REPLACEMENTS: tuple[tuple[str, str], ...] = (
    ("共用提交权限注销，不再处于待确认状态", "合写权限已经关了，不用再等确认"),
    ("不再处于待确认状态", "已经定下来了"),
    ("出具确认单", "给个准信"),
)


def _recorded_second(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc).replace(microsecond=0)


def _strip_memory_boilerplate_prefix(
    text: str,
    *,
    first_person_prehistory: bool = False,
) -> str:
    _ = first_person_prehistory
    cleaned = _PREHISTORY_GENESIS_HEADER_RE.sub("", text).strip()
    rec_tag = ""
    m_rec = _PREHISTORY_RECORD_SPAN_RE.match(cleaned)
    if m_rec:
        y1, m1, y2, m2 = m_rec.groups()
        rec_tag = y1 if (y1 == y2 and m1 == "01" and m2 == "12") else f"{y1}-{m1}"
        cleaned = cleaned[m_rec.end() :].strip()
    evt_tags: list[str] = []

    def _replace_evt(match: re.Match[str]) -> str:
        yr, mo = match.group(1), match.group(2)
        tag = f"{yr}-{mo}" if mo else yr
        evt_tags.append(tag)
        return f"[{tag}] "

    cleaned = _PREHISTORY_EVENT_SPAN_RE.sub(_replace_evt, cleaned).strip()
    if cleaned:
        cleaned = cleaned.replace("沈知栀", "我").replace("知栀", "我")
        for old_jargon, new_phrasing in _BUREAUCRATIC_JARGON_REPLACEMENTS:
            if old_jargon in cleaned:
                cleaned = cleaned.replace(old_jargon, new_phrasing)
    if rec_tag and not evt_tags and cleaned and not cleaned.startswith("["):
        cleaned = f"[{rec_tag}] {cleaned}"
    return cleaned


def _extract_dialogue_counterpart_excerpt(text: str, *, max_chars: int = 190) -> str:
    if "他：" not in text:
        return ""
    raw_lines = [ln.strip() for ln in text.splitlines() if ln.strip().startswith("他：")]
    if not raw_lines:
        return ""
    substantive = [ln for ln in raw_lines if len(ln.removeprefix("他：").strip()) >= 6]
    chosen = substantive or raw_lines
    return " / ".join(dict.fromkeys(chosen))[:max_chars]


def _faded_memory_label(day_diff: int) -> str:
    if day_diff <= 30:
        return "半个多月前的大概印象"
    if day_diff <= 60:
        return "个把月前的模糊印象"
    return "好久以前的模糊印象"


def _blur_faded_memory_text(raw: str) -> str:
    clean = raw.replace("\n", " ").strip()
    if clean.startswith("一段聊天："):
        clean = clean.removeprefix("一段聊天：").strip()
    clean = re.sub(r"\[\d{2}-\d{2}\s+\d{2}:\d{2}\]\s*", "", clean)
    if len(clean) > 26:
        return f"{clean[:26].rstrip('，、。；; ')}…（久远模糊印象，需 recall 细想）"
    return f"{clean}（久远模糊印象，需 recall 细想）"


def _is_faded_ordinary_memory(
    item: Mapping[str, object],
    *,
    day_diff: int | None,
    slice_name: str,
    is_landmark: bool,
    is_prehistory_item: bool,
    boost_refs: set[str],
    canonical_ref: str = "",
) -> bool:
    if day_diff is None or day_diff <= 14:
        return False
    if slice_name in {"selected_recall", "relevant_facts", "biographical_context"}:
        return False
    if is_landmark or is_prehistory_item:
        return False
    rc = item.get("recall_count")
    if isinstance(rc, int) and not isinstance(rc, bool) and rc > 0:
        return False
    src_ref = str(item.get("source_ref") or item.get("influence_id") or "")
    if (src_ref and src_ref in boost_refs) or (canonical_ref and canonical_ref in boost_refs):
        return False
    return True


def _collect_recalled_boost_refs(materials: Mapping[str, object]) -> set[str]:
    boost_refs: set[str] = set()
    sel = materials.get("selected_recall")
    sel_items = (
        sel.get("items")
        if isinstance(sel, Mapping) and isinstance(sel.get("items"), list)
        else ()
    )
    for item in sel_items:
        if isinstance(item, Mapping):
            ref = item.get("source_ref") or item.get("document_id")
            if isinstance(ref, str) and ref:
                boost_refs.add(ref)
    for slice_key in ("automatic_prefetch", "remembered_material", "recent_self_experiences"):
        raw_slice = materials.get(slice_key)
        items = (
            raw_slice.get("items")
            if isinstance(raw_slice, Mapping) and isinstance(raw_slice.get("items"), list)
            else raw_slice
            if isinstance(raw_slice, list)
            else ()
        )
        for item in items:
            if isinstance(item, Mapping):
                rc = item.get("recall_count")
                ref = item.get("source_ref") or item.get("influence_id")
                if isinstance(rc, int) and rc > 0 and isinstance(ref, str) and ref:
                    boost_refs.add(ref)
    cur_app = materials.get("appraisals")
    if isinstance(cur_app, list):
        for app in cur_app[-3:]:
            if isinstance(app, Mapping) and isinstance(app.get("evidence_refs"), list):
                for ev in app["evidence_refs"]:
                    if isinstance(ev, str) and ev:
                        boost_refs.add(ev)
    return boost_refs


def _apply_faded_grain_to_prefetch_materials(
    materials: dict[str, object],
    *,
    logical_time: object = None,
) -> None:
    now_dt = _recorded_second(logical_time)
    if now_dt is None:
        return
    now_local_date = now_dt.astimezone(_DEFAULT_LOCAL_TZ).date()
    boost_refs = _collect_recalled_boost_refs(materials)
    for slice_name, container in (
        (
            "automatic_prefetch",
            (materials.get("automatic_prefetch") or {}).get("items")
            if isinstance(materials.get("automatic_prefetch"), dict)
            else None,
        ),
        (
            "remembered_material",
            materials.get("remembered_material")
            if isinstance(materials.get("remembered_material"), list)
            else None,
        ),
    ):
        if not isinstance(container, list):
            continue
        for item in container:
            if not isinstance(item, dict):
                continue
            raw_ts = (
                item.get("occurred_to")
                or item.get("occurred_from")
                or item.get("occurred_at")
                or item.get("settled_at")
            )
            item_dt = _recorded_second(raw_ts)
            if item_dt is None:
                continue
            day_diff = (now_local_date - item_dt.astimezone(_DEFAULT_LOCAL_TZ).date()).days
            ref_str = str(item.get("source_ref") or item.get("influence_id") or "")
            is_prehistory_item = (
                "prehistory-record:" in ref_str
                or "prehistory-story:" in ref_str
                or isinstance(item.get("prehistory"), dict)
            )
            is_landmark = (
                isinstance(item.get("importance_bp"), int)
                and not isinstance(item.get("importance_bp"), bool)
                and item["importance_bp"] >= 7000
            ) or (
                isinstance(item.get("salience_bp"), int)
                and not isinstance(item.get("salience_bp"), bool)
                and item["salience_bp"] >= 7000
            )
            if _is_faded_ordinary_memory(
                item,
                day_diff=day_diff,
                slice_name=slice_name,
                is_landmark=is_landmark,
                is_prehistory_item=is_prehistory_item,
                boost_refs=boost_refs,
            ):
                item["faded_grain"] = True
                item["approximate_when"] = _faded_memory_label(day_diff)
                item.pop("occurred_from", None)
                item.pop("occurred_to", None)
                item.pop("occurred_at", None)
                if isinstance(item.get("text"), str) and item["text"].strip():
                    item["text"] = _blur_faded_memory_text(item["text"])
                if isinstance(item.get("source_excerpt"), str) and item["source_excerpt"].strip():
                    item["source_excerpt"] = _blur_faded_memory_text(item["source_excerpt"])


def _annotate_unshared_materials_and_trigger(result: dict, materials: dict) -> None:
    from ...character_interior.contracts import (
        _CJK_PARTICLES,
        _GENERIC_CHAT_BIGRAMS,
        _STORY_STOP_CHARS,
        _extract_companion_chat_texts,
        _has_disclosure_ledger,
        _is_unshared_in_companion_dialogue,
        _lookup_disclosed_claim,
    )

    companion_texts = _extract_companion_chat_texts(materials)
    has_inline_ledger = bool(materials.get("chat_disclosure_ledger"))
    if not companion_texts and not has_inline_ledger:
        return
    unshared_texts: list[str] = []
    bio = materials.get("biographical_context")
    bio_dict = (
        next((item for item in bio if isinstance(item, dict)), None)
        if isinstance(bio, list)
        else bio
        if isinstance(bio, dict)
        else None
    )
    if isinstance(bio_dict, dict):
        coords = bio_dict.get("settled_biographical_coordinates")
        if isinstance(coords, list):
            for coord in coords:
                if not isinstance(coord, dict):
                    continue
                summary = str(coord.get("summary") or "").strip()
                if not summary:
                    continue
                disclosed = _lookup_disclosed_claim(
                    (
                        coord.get("coordinate_ref"),
                        coord.get("settlement_event_ref"),
                        coord.get("source_ref"),
                    ),
                    materials=materials,
                    coordinate_summary=summary,
                )
                if disclosed is not None:
                    coord["shared_in_chat"] = True
                    coord["previously_shared_claim"] = disclosed["claim_text"][:72]
                    coord.pop("counterpart_prior_knowledge", None)
                    disclosed_corpus = [*companion_texts, disclosed["claim_text"]]
                    for sub_clause in re.split(r"[，。；！？—]+", summary):
                        sub_c = sub_clause.strip()
                        if len(sub_c) >= 4 and _is_unshared_in_companion_dialogue(
                            sub_c, disclosed_corpus
                        ):
                            unshared_texts.append(sub_c)
                elif coord.get("shared_in_chat") is False or (
                    coord.get("shared_in_chat") is None
                    and _is_unshared_in_companion_dialogue(summary, companion_texts)
                ):
                    coord["shared_in_chat"] = False
                    coord["counterpart_prior_knowledge"] = "never_mentioned_in_any_prior_chat"
                    unshared_texts.append(summary)
                elif coord.get("shared_in_chat") is None and companion_texts:
                    for sub_clause in re.split(r"[，。；！？—]+", summary):
                        sub_c = sub_clause.strip()
                        if len(sub_c) >= 4 and _is_unshared_in_companion_dialogue(
                            sub_c, companion_texts
                        ):
                            unshared_texts.append(sub_c)
    rse = materials.get("recent_self_experiences")
    rse_items = (
        rse.get("items")
        if isinstance(rse, dict) and isinstance(rse.get("items"), list)
        else rse
        if isinstance(rse, list)
        else []
    )
    for exp in rse_items:
        if not isinstance(exp, dict):
            continue
        exp_text = str(
            exp.get("text") or exp.get("what_happened") or exp.get("summary") or ""
        ).strip()
        if not exp_text and isinstance(exp.get("content"), dict):
            wc_obj = exp["content"].get("world_consequence")
            if isinstance(wc_obj, dict) and wc_obj.get("contract") != "world-consequence.3":
                env_obj = wc_obj.get("environment")
                att_obj = wc_obj.get("authorized_attempt_result")
                out_obj = wc_obj.get("intention_outcome")
                exp_text = str(
                    (env_obj.get("text") if isinstance(env_obj, dict) else "")
                    or (att_obj.get("text") if isinstance(att_obj, dict) else "")
                    or (out_obj.get("outcome_text") if isinstance(out_obj, dict) else "")
                    or ""
                ).strip()
        if not exp_text or exp_text.startswith(
            ("华东师大校园学期日常安排", "嘉兴家里书店经营季安排")
        ):
            continue
        disclosed = _lookup_disclosed_claim(
            (exp.get("source_ref"), exp.get("experience_id"), exp.get("occurrence_id")),
            materials=materials,
        )
        if disclosed is not None:
            exp["shared_in_chat"] = True
            exp["previously_shared_claim"] = disclosed["claim_text"][:72]
            exp.pop("counterpart_prior_knowledge", None)
            disclosed_corpus = [*companion_texts, disclosed["claim_text"]]
            for sub_clause in re.split(r"[，。；！？—]+", exp_text):
                sub_c = sub_clause.strip()
                if len(sub_c) >= 4 and _is_unshared_in_companion_dialogue(sub_c, disclosed_corpus):
                    unshared_texts.append(sub_c)
        elif exp.get("shared_in_chat") is False or (
            exp.get("shared_in_chat") is None
            and _is_unshared_in_companion_dialogue(exp_text, companion_texts)
        ):
            exp["shared_in_chat"] = False
            exp["counterpart_prior_knowledge"] = "never_mentioned_in_any_prior_chat"
            unshared_texts.append(exp_text)
        elif exp.get("shared_in_chat") is None and companion_texts:
            unshared_sub_clauses = [
                sub_c
                for sub_clause in re.split(r"[，。；！？—]+", exp_text)
                if len(sub_c := sub_clause.strip()) >= 4
                and _is_unshared_in_companion_dialogue(sub_c, companion_texts)
            ]
            if unshared_sub_clauses:
                unshared_texts.extend(unshared_sub_clauses)
    for recall_slice in (
        (materials.get("automatic_prefetch") or {}).get("items")
        if isinstance(materials.get("automatic_prefetch"), dict)
        else None,
        materials.get("remembered_material")
        if isinstance(materials.get("remembered_material"), list)
        else None,
    ):
        if not isinstance(recall_slice, list):
            continue
        for rec_item in recall_slice:
            if not isinstance(rec_item, dict):
                continue
            ref_candidates: list[object] = [
                rec_item.get("source_ref"),
                rec_item.get("candidate_id"),
            ]
            pre_meta = rec_item.get("prehistory")
            if isinstance(pre_meta, dict) and isinstance(pre_meta.get("story"), dict):
                ref_candidates.append(pre_meta["story"].get("record_ref"))
            excerpts = rec_item.get("source_excerpts")
            if isinstance(excerpts, list):
                for ex in excerpts:
                    if isinstance(ex, dict):
                        ref_candidates.extend(
                            (
                                ex.get("source_id"),
                                ex.get("authority_event_ref"),
                                ex.get("source_ref"),
                            )
                        )
            rec_text = str(
                rec_item.get("text")
                or rec_item.get("source_excerpt")
                or (
                    excerpts[0].get("text")
                    if isinstance(excerpts, list) and excerpts and isinstance(excerpts[0], dict)
                    else excerpts[0]
                    if isinstance(excerpts, list) and excerpts and isinstance(excerpts[0], str)
                    else ""
                )
                or ""
            ).strip()
            is_prehistory_rec = (
                "prehistory-record:" in str(rec_item.get("source_ref") or "")
                or isinstance(pre_meta, dict)
            )
            disclosed = _lookup_disclosed_claim(ref_candidates, materials=materials)
            if disclosed is not None:
                rec_item["shared_in_chat"] = True
                rec_item["previously_shared_claim"] = disclosed["claim_text"][:72]
                rec_item.pop("counterpart_prior_knowledge", None)
            elif rec_text and (
                rec_item.get("shared_in_chat") is False
                or (
                    rec_item.get("shared_in_chat") is None
                    and (
                        (is_prehistory_rec and _has_disclosure_ledger(materials))
                        or _is_unshared_in_companion_dialogue(rec_text, companion_texts)
                    )
                )
            ):
                rec_item["shared_in_chat"] = False
                rec_item["counterpart_prior_knowledge"] = "never_mentioned_in_any_prior_chat"
    understandings = materials.get("memory_understandings")
    if isinstance(understandings, list):
        for mu in understandings:
            if not isinstance(mu, dict):
                continue
            mu_sum = str(mu.get("summary") or "").strip()
            if not mu_sum:
                continue
            if mu.get("facet") == "subjective_relationship" and any(
                k in mu_sum for k in ("Geoff", "他回我", "回我消息", "守着别人消息")
            ):
                continue
            if _is_unshared_in_companion_dialogue(mu_sum, companion_texts):
                unshared_texts.append(mu_sum)
            else:
                for sub_s in re.split(r"[。；;！？\n]+", mu_sum):
                    if len(sub_s.strip()) >= 8 and _is_unshared_in_companion_dialogue(
                        sub_s.strip(), companion_texts
                    ):
                        unshared_texts.append(sub_s.strip())
    cur_msg = result.get("current_trigger_message")
    if not isinstance(cur_msg, dict) or not unshared_texts:
        return
    trigger_text = str(cur_msg.get("text") or "").strip()
    if not trigger_text:
        return
    companion_corpus = "\n".join(companion_texts)
    unshared_corpus = "\n".join(unshared_texts)
    matched_terms: list[str] = []
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", trigger_text):
        i = 0
        while i < len(run) - 1:
            if i + 4 <= len(run):
                fg = run[i : i + 4]
                if (
                    fg in unshared_corpus
                    and fg not in companion_corpus
                    and fg[:2] not in _GENERIC_CHAT_BIGRAMS
                    and sum(1 for ch in fg if ch not in _STORY_STOP_CHARS) >= 2
                ):
                    if fg not in matched_terms:
                        matched_terms.append(fg)
                    i += 4
                    continue
            if i + 3 <= len(run):
                tg = run[i : i + 3]
                if (
                    tg in unshared_corpus
                    and tg not in companion_corpus
                    and tg[:2] not in _GENERIC_CHAT_BIGRAMS
                    and tg[1:] not in _GENERIC_CHAT_BIGRAMS
                    and sum(1 for ch in tg if ch not in _STORY_STOP_CHARS) >= 2
                ):
                    if tg not in matched_terms:
                        matched_terms.append(tg)
                    i += 3
                    continue
            bg = run[i : i + 2]
            if (
                bg not in _GENERIC_CHAT_BIGRAMS
                and not any(ch in _CJK_PARTICLES for ch in bg)
                and not any(ch in _STORY_STOP_CHARS for ch in bg)
                and bg in unshared_corpus
                and bg not in companion_corpus
            ):
                if bg not in matched_terms:
                    matched_terms.append(bg)
                i += 2
                continue
            i += 1
    if not matched_terms:
        return
    terms_str = "、".join(matched_terms[:4])
    notice = (
        f"信息差提醒：对方这句直接问起的「{terms_str}」属于你私下经历、"
        "从未在过往聊天里跟他说过的事（shared_in_chat=false），他按理原本无从知晓"
    )
    cur_msg["epistemic_prior_knowledge_mismatch"] = notice
    cur_inner = cur_msg.get("current_inner_moment")
    if isinstance(cur_inner, str) and cur_inner:
        cur_msg["current_inner_moment"] = f"{notice}；{cur_inner}"
    else:
        cur_msg["current_inner_moment"] = notice


def _citable_memory_shortcuts(
    materials: dict,
    boundaries: object,
    *,
    logical_time: object = None,
) -> list[dict[str, object]]:
    if not isinstance(boundaries, dict):
        return []
    aliases = boundaries.get("source_ref_aliases")
    claim_refs = boundaries.get("world_claim_source_refs")
    if (
        not isinstance(aliases, dict)
        or not isinstance(claim_refs, dict)
        or not aliases
        or not claim_refs
    ):
        return []
    now_dt = _recorded_second(logical_time)
    now_local_date = now_dt.astimezone(_DEFAULT_LOCAL_TZ).date() if now_dt is not None else None
    ref_to_alias = {
        canonical: alias
        for alias, canonical in aliases.items()
        if isinstance(alias, str) and isinstance(canonical, str)
    }
    alias_to_scopes: dict[str, list[str]] = {}
    for scope, refs in claim_refs.items():
        if isinstance(scope, str) and isinstance(refs, list):
            for ref in refs:
                if isinstance(ref, str):
                    alias_to_scopes.setdefault(ref, []).append(scope)
    shortcuts: list[dict[str, object]] = []
    seen_aliases: set[str] = set()
    from ...character_interior.contracts import (
        _extract_companion_chat_texts,
        _has_disclosure_ledger,
        _is_unshared_in_companion_dialogue,
        _lookup_disclosed_claim,
    )

    companion_texts = _extract_companion_chat_texts(materials)
    recalled_boost_refs_preload = _collect_recalled_boost_refs(materials)
    alias_to_canonical = {
        alias: canonical
        for alias, canonical in aliases.items()
        if isinstance(alias, str) and isinstance(canonical, str)
    }
    rd_mat = materials.get("recent_dialogue")
    stable_rd_list = (
        list(rd_mat.get("stable_turns") or [])
        if isinstance(rd_mat, dict) and isinstance(rd_mat.get("stable_turns"), list)
        else []
    )
    live_tail_set = {
        id(r)
        for r in stable_rd_list[-2:]
        if isinstance(r, dict)
        and not r.get("recall_injected")
        and isinstance(r.get("occurred_at"), str)
        and now_local_date is not None
        and _recorded_second(r["occurred_at"]) is not None
        and (
            now_local_date
            - _recorded_second(r["occurred_at"]).astimezone(_DEFAULT_LOCAL_TZ).date()
        ).days
        == 0
    }
    older_counterpart_turns = (
        [
            {
                **row,
                "source_ref": row.get("dialogue_id") or row.get("source_ref"),
            }
            for row in stable_rd_list
            if isinstance(row, dict)
            and id(row) not in live_tail_set
            and row.get("speaker") == "counterpart"
            and isinstance(row.get("occurred_at"), str)
            and now_local_date is not None
            and (_recorded_second(row["occurred_at"]) is not None)
            and (
                row.get("recall_injected") is True
                or (
                    now_local_date
                    - _recorded_second(row["occurred_at"]).astimezone(_DEFAULT_LOCAL_TZ).date()
                ).days
                >= 1
            )
        ]
        if stable_rd_list
        else None
    )
    slices = (
        (
            "automatic_prefetch",
            (materials.get("automatic_prefetch") or {}).get("items")
            if isinstance(materials.get("automatic_prefetch"), dict)
            else None,
        ),
        (
            "selected_recall",
            (materials.get("selected_recall") or {}).get("items")
            if isinstance(materials.get("selected_recall"), dict)
            else None,
        ),
        (
            "remembered_material",
            materials.get("remembered_material")
            if isinstance(materials.get("remembered_material"), list)
            else None,
        ),
        (
            "recent_self_experiences",
            (materials.get("recent_self_experiences") or {}).get("items")
            if isinstance(materials.get("recent_self_experiences"), dict)
            else None,
        ),
        (
            "perception",
            materials.get("perception")
            if isinstance(materials.get("perception"), list)
            else None,
        ),
        (
            "relevant_facts",
            materials.get("relevant_facts")
            if isinstance(materials.get("relevant_facts"), list)
            else None,
        ),
        ("recent_dialogue", older_counterpart_turns),
    )
    for slice_name, items in slices:
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            raw_candidates: list[object] = [item.get("source_ref"), item.get("influence_id")]
            if isinstance(item.get("prehistory"), dict) and isinstance(
                item["prehistory"].get("story"), dict
            ):
                raw_candidates.append(item["prehistory"]["story"].get("record_ref"))
            if isinstance(item.get("source_refs"), list):
                raw_candidates.extend(item["source_refs"])
            if isinstance(item.get("source_excerpts"), list):
                for ex in item["source_excerpts"]:
                    if isinstance(ex, dict):
                        raw_candidates.extend(
                            (
                                ex.get("source_id"),
                                ex.get("authority_event_ref"),
                                ex.get("source_ref"),
                            )
                        )
            src_ref = None
            alias = None
            for cand_ref in raw_candidates:
                if not isinstance(cand_ref, str) or not cand_ref:
                    continue
                cand_alias = (
                    cand_ref if cand_ref in alias_to_scopes else ref_to_alias.get(cand_ref)
                )
                if cand_alias and alias_to_scopes.get(cand_alias):
                    src_ref = cand_ref
                    alias = cand_alias
                    break
            scopes = alias_to_scopes.get(alias or "", []) if alias else []
            if not alias or not scopes or alias in seen_aliases:
                continue
            p_title = item.get("title") or item.get("headline")
            p_sum = (
                item.get("what_happened")
                or item.get("subjective_summary")
                or item.get("licensed_summary")
                or item.get("summary")
                or item.get("content_summary")
            )
            content_dict = item.get("content") if isinstance(item.get("content"), dict) else {}
            wc_dict = (
                content_dict.get("world_consequence")
                if isinstance(content_dict.get("world_consequence"), dict)
                else {}
            )
            wc_text = (
                (wc_dict.get("authorized_attempt_result") or {}).get("text")
                if isinstance(wc_dict.get("authorized_attempt_result"), dict)
                else None
            ) or (
                (wc_dict.get("environment") or {}).get("text")
                if isinstance(wc_dict.get("environment"), dict)
                else None
            )
            cr_text = (
                (content_dict.get("character_response") or {}).get("response_text")
                if isinstance(content_dict.get("character_response"), dict)
                else None
            )
            wc_and_cr = (
                f"{wc_text.strip().rstrip('。； ')}（当时反应：{cr_text.strip()}）"
                if isinstance(wc_text, str)
                and wc_text.strip()
                and isinstance(cr_text, str)
                and cr_text.strip()
                else wc_text
                if isinstance(wc_text, str) and wc_text.strip()
                else cr_text
                if isinstance(cr_text, str) and cr_text.strip()
                else None
            )
            preview = (
                item.get("text")
                or item.get("source_excerpt")
                or (
                    item.get("value", {}).get("text")
                    if isinstance(item.get("value"), dict)
                    else None
                )
                or (
                    item["source_excerpts"][0]
                    if isinstance(item.get("source_excerpts"), list)
                    and item["source_excerpts"]
                    and isinstance(item["source_excerpts"][0], str)
                    else None
                )
                or (
                    f"{p_title} — {p_sum}"
                    if isinstance(p_title, str) and p_title and isinstance(p_sum, str) and p_sum
                    else None
                )
                or p_sum
                or p_title
                or wc_and_cr
            )
            if not isinstance(preview, str) or not preview.strip():
                continue
            when_local = None
            day_diff: int | None = None
            raw_ts = (
                item.get("occurred_to")
                or item.get("occurred_from")
                or item.get("occurred_at")
                or item.get("settled_at")
            )
            item_dt = _recorded_second(raw_ts)
            if item_dt is not None and now_local_date is not None:
                local_dt = item_dt.astimezone(_DEFAULT_LOCAL_TZ)
                day_diff = (now_local_date - local_dt.date()).days
                if day_diff == 1:
                    when_local = f"昨天({local_dt.strftime('%m-%d %H:%M')})记录，内含『今晚/明早』指当时而非此刻"
                elif day_diff > 1:
                    when_local = f"{day_diff}天前({local_dt.strftime('%Y-%m-%d')})记录，内含『今晚/明早』指当时"
                elif day_diff == 0:
                    when_local = f"今天({local_dt.strftime('%H:%M')})记录"
            canonical_ref = alias_to_canonical.get(alias, src_ref)
            item_ref_candidates: list[object] = [src_ref, canonical_ref]
            if isinstance(item.get("prehistory"), dict) and isinstance(
                item["prehistory"].get("story"), dict
            ):
                item_ref_candidates.append(item["prehistory"]["story"].get("record_ref"))
            if isinstance(item.get("source_excerpts"), list):
                for ex in item["source_excerpts"]:
                    if isinstance(ex, dict):
                        item_ref_candidates.extend(
                            (
                                ex.get("source_id"),
                                ex.get("authority_event_ref"),
                                ex.get("source_ref"),
                            )
                        )
            disclosed_claim = _lookup_disclosed_claim(item_ref_candidates, materials=materials)
            explicit_unshared = disclosed_claim is None and (
                item.get("already_shared_in_chat") is False or item.get("shared_in_chat") is False
            )
            explicit_shared = (
                disclosed_claim is not None
                or item.get("already_shared_in_chat") is True
                or item.get("shared_in_chat") is True
            )
            ref_check_str = str(canonical_ref or src_ref or "")
            is_prehistory_item = (
                "prehistory-record:" in ref_check_str
                or "prehistory-story:" in ref_check_str
                or isinstance(item.get("prehistory"), dict)
            )
            inferred_unshared = (
                not explicit_shared
                and slice_name
                in {
                    "recent_self_experiences",
                    "remembered_material",
                    "automatic_prefetch",
                    "perception",
                }
                and (
                    (is_prehistory_item and _has_disclosure_ledger(materials))
                    or _is_unshared_in_companion_dialogue(preview, companion_texts)
                )
            )
            unshared_flag = bool(
                (
                    "shared_history" not in scopes
                    or slice_name
                    in {"perception", "recent_self_experiences", "biographical_context"}
                )
                and not preview.startswith(
                    ("华东师大校园学期日常安排", "嘉兴家里书店经营季安排")
                )
                and (explicit_unshared or inferred_unshared)
            )
            is_landmark = (
                isinstance(item.get("importance_bp"), int)
                and not isinstance(item.get("importance_bp"), bool)
                and item["importance_bp"] >= 7000
            ) or (
                isinstance(item.get("salience_bp"), int)
                and not isinstance(item.get("salience_bp"), bool)
                and item["salience_bp"] >= 7000
            )
            is_faded = _is_faded_ordinary_memory(
                item,
                day_diff=day_diff,
                slice_name=slice_name,
                is_landmark=is_landmark,
                is_prehistory_item=is_prehistory_item,
                boost_refs=recalled_boost_refs_preload,
                canonical_ref=str(canonical_ref or ""),
            )
            is_counterpart_utterance = (
                item.get("epistemic_scope") == "counterpart_report_only"
                or item.get("speaker") == "counterpart"
                or (
                    "他：" in preview
                    and slice_name
                    in {
                        "selected_recall",
                        "remembered_material",
                        "automatic_prefetch",
                        "recent_dialogue",
                    }
                )
            )
            clean_preview = _strip_memory_boilerplate_prefix(
                preview,
                first_person_prehistory=is_prehistory_item,
            )
            if (
                is_prehistory_item
                and clean_preview
                and not clean_preview.startswith("[")
                and item_dt is not None
            ):
                clean_preview = f"[{item_dt.astimezone(_DEFAULT_LOCAL_TZ).strftime('%Y-%m')}] {clean_preview}"
            counterpart_excerpt = (
                _extract_dialogue_counterpart_excerpt(clean_preview)
                if ("一段聊天：" in clean_preview or is_counterpart_utterance)
                else ""
            )
            if is_faded and day_diff is not None:
                when_local = _faded_memory_label(day_diff)
                rendered_preview = _blur_faded_memory_text(clean_preview)
            else:
                flat_preview = clean_preview.replace("\n", " ").strip()
                if (
                    "一段聊天：" in clean_preview
                    and len(flat_preview) > 176
                    and counterpart_excerpt
                ):
                    rendered_preview = f"一段聊天（对方原话）：{counterpart_excerpt}"[:196]
                else:
                    rendered_preview = flat_preview[
                        : (
                            186
                            if "一段聊天：" in clean_preview or is_counterpart_utterance
                            else 165
                            if is_prehistory_item
                            else 136
                            if slice_name == "recent_self_experiences"
                            else 120
                            if slice_name
                            in {
                                "selected_recall",
                                "remembered_material",
                                "automatic_prefetch",
                                "perception",
                            }
                            else 48
                        )
                    ]
            seen_aliases.add(alias)
            shortcuts.append(
                {
                    "alias": alias,
                    "scopes": scopes,
                    "slice": slice_name,
                    **({"when_local": when_local} if when_local else {}),
                    **({"landmark": True} if is_landmark else {}),
                    **({"faded_grain": True} if is_faded else {}),
                    **({"counterpart_utterance": True} if is_counterpart_utterance else {}),
                    **({"counterpart_excerpt": counterpart_excerpt} if counterpart_excerpt else {}),
                    **({"recall_injected": True} if item.get("recall_injected") is True else {}),
                    **({"day_diff": day_diff} if isinstance(day_diff, int) else {}),
                    **(
                        {
                            "shared_in_chat": True,
                            "previously_shared_claim": disclosed_claim["claim_text"][:60],
                        }
                        if disclosed_claim is not None
                        else {
                            "shared_in_chat": False,
                            "counterpart_prior_knowledge": "never_mentioned_in_any_prior_chat",
                        }
                        if unshared_flag
                        else {}
                    ),
                    "preview": rendered_preview,
                }
            )
    bio_coords = boundaries.get("biographical_coordinate_authority")
    if isinstance(bio_coords, list):
        for coord in bio_coords:
            if not isinstance(coord, dict):
                continue
            raw_ref = coord.get("source_ref")
            alias = (
                raw_ref
                if isinstance(raw_ref, str) and raw_ref in alias_to_scopes
                else (ref_to_alias.get(raw_ref) if isinstance(raw_ref, str) else None)
            )
            scopes = alias_to_scopes.get(alias or "", []) if alias else []
            val = coord.get("value")
            if not alias or not scopes or alias in seen_aliases or not isinstance(val, dict):
                continue
            bio_preview = val.get("context_summary") or val.get("summary")
            if not isinstance(bio_preview, str) or not bio_preview.strip():
                continue
            canonical_bio_ref = alias_to_canonical.get(alias, raw_ref)
            disclosed_bio = _lookup_disclosed_claim(
                (
                    raw_ref,
                    canonical_bio_ref,
                    val.get("coordinate_ref"),
                    val.get("settlement_event_ref"),
                ),
                materials=materials,
                coordinate_summary=bio_preview,
            )
            bio_unshared = disclosed_bio is None and (
                val.get("shared_in_chat") is False
                or (
                    val.get("shared_in_chat") is None
                    and _is_unshared_in_companion_dialogue(bio_preview, companion_texts)
                )
            )
            seen_aliases.add(alias)
            shortcuts.append(
                {
                    "alias": alias,
                    "scopes": scopes,
                    "slice": "biographical_context",
                    **(
                        {
                            "shared_in_chat": True,
                            "previously_shared_claim": disclosed_bio["claim_text"][:60],
                        }
                        if disclosed_bio is not None
                        else {
                            "shared_in_chat": False,
                            "counterpart_prior_knowledge": "never_mentioned_in_any_prior_chat",
                        }
                        if bio_unshared
                        else {}
                    ),
                    "preview": bio_preview.replace("\n", " ").strip()[:72],
                }
            )
    recalled_boost_refs = _collect_recalled_boost_refs(materials)
    if recalled_boost_refs:
        boosted_aliases = {
            ref_to_alias.get(r, r) for r in recalled_boost_refs if isinstance(r, str)
        }
        front_shortcuts = [
            s
            for s in shortcuts
            if s.get("alias") in boosted_aliases or s.get("slice") == "selected_recall"
        ]
        other_shortcuts = [s for s in shortcuts if s not in front_shortcuts]
        shortcuts = front_shortcuts + other_shortcuts
    return shortcuts


def _build_memory_tree_index(
    materials: Mapping[str, object],
    shortcuts: Sequence[Mapping[str, object]],
    *,
    boundaries: object = None,
    logical_time: object = None,
) -> dict[str, list[str]]:
    _ = logical_time
    entries: list[Mapping[str, object]] = list(shortcuts)
    if not entries:
        for slice_name, raw_slice in (
            ("selected_recall", materials.get("selected_recall")),
            ("recent_self_experiences", materials.get("recent_self_experiences")),
            ("automatic_prefetch", materials.get("automatic_prefetch")),
        ):
            items = (
                raw_slice.get("items")
                if isinstance(raw_slice, Mapping) and isinstance(raw_slice.get("items"), list)
                else raw_slice
                if isinstance(raw_slice, list)
                else ()
            )
            for idx, item in enumerate(items):
                if not isinstance(item, Mapping):
                    continue
                alias = str(
                    item.get("source_ref") or item.get("influence_id") or f"{slice_name}:{idx}"
                ).strip()
                preview = (
                    str(item.get("text") or item.get("what_happened") or item.get("summary") or "")
                    .replace("\n", " ")
                    .strip()
                )
                if alias and preview:
                    entries.append({"alias": alias, "slice": slice_name, "preview": preview})
    if not entries:
        return {}
    recalled_boost_refs = _collect_recalled_boost_refs(materials)
    aliases_map = boundaries.get("source_ref_aliases") if isinstance(boundaries, Mapping) else None
    ref_to_alias = (
        {
            canonical: alias
            for alias, canonical in aliases_map.items()
            if isinstance(alias, str) and isinstance(canonical, str)
        }
        if isinstance(aliases_map, Mapping)
        else {}
    )
    boosted_aliases = {ref_to_alias.get(r, r) for r in recalled_boost_refs} | recalled_boost_refs
    layer_1_front: list[str] = []
    layer_2_recent: list[str] = []
    layer_3_deep: list[str] = []
    for entry in entries:
        if not isinstance(entry, Mapping):
            continue
        alias = str(entry.get("alias") or "").strip()
        preview = str(entry.get("preview") or "").strip()
        if not alias or not preview:
            continue
        title = preview[:28] + ("…" if len(preview) > 28 else "")
        when_local = str(entry.get("when_local") or "")
        is_faded_entry = bool(entry.get("faded_grain"))
        time_tag = ""
        if is_faded_entry:
            time_tag = "模糊印象"
        elif when_local.startswith("今天"):
            time_tag = "今天"
        elif when_local.startswith("昨天"):
            time_tag = "昨天"
        elif "天前" in when_local:
            time_tag = when_local.split("(", 1)[0]
        node_label = f"[{alias}] {f'({time_tag}) ' if time_tag else ''}{title}"
        slice_name = str(entry.get("slice") or "")
        is_landmark = bool(entry.get("landmark"))
        if is_faded_entry:
            if len(layer_3_deep) < 6:
                layer_3_deep.append(node_label)
        elif (
            slice_name == "selected_recall"
            or is_landmark
            or alias in boosted_aliases
            or time_tag == "今天"
            or slice_name in {"perception", "recent_self_experiences"}
        ):
            if len(layer_1_front) < 6:
                layer_1_front.append(node_label)
        elif time_tag == "昨天" or (
            time_tag.endswith("天前")
            and time_tag.removesuffix("天前").isdigit()
            and int(time_tag.removesuffix("天前")) <= 7
        ):
            if len(layer_2_recent) < 6:
                layer_2_recent.append(node_label)
        else:
            if len(layer_3_deep) < 6:
                layer_3_deep.append(node_label)
    tree: dict[str, list[str]] = {}
    if layer_1_front:
        tree["layer_1_front"] = layer_1_front
    if layer_2_recent:
        tree["layer_2_recent"] = layer_2_recent
    if layer_3_deep:
        tree["layer_3_deep"] = layer_3_deep
    return tree


def _build_core_life_atlas(
    materials: Mapping[str, object],
    shortcuts: Sequence[Mapping[str, object]],
    *,
    boundaries: object = None,
    logical_time: object = None,
    preserved_rel_authored_signals: Sequence[object] = (),
) -> dict[str, list[str]]:
    from ...character_interior.contracts import (
        _extract_concrete_story_anchors,
        _find_chat_to_life_origin,
        _instant,
        _material_entries,
    )
    from .spontaneous_recall import (
        _extract_prospective_anchor_clause,
        _resolve_prospective_date_anchor,
    )
    from ..affect_relationship.walking_in import _strip_superseded_silence_wait_clauses

    now_dt = (
        _instant(logical_time)
        if logical_time is not None
        else _instant(materials.get("logical_time"))
    )
    now_local_date = (
        now_dt.astimezone(_DEFAULT_LOCAL_TZ).date() if now_dt is not None else None
    )

    aliases_map = boundaries.get("source_ref_aliases") if isinstance(boundaries, Mapping) else None
    alias_to_canonical = (
        {
            alias: canonical
            for alias, canonical in aliases_map.items()
            if isinstance(alias, str) and isinstance(canonical, str)
        }
        if isinstance(aliases_map, Mapping)
        else {}
    )
    exp_by_ref: dict[str, Mapping[str, object]] = {}
    for slice_k in ("recent_self_experiences", "perception"):
        for exp in _material_entries(materials, slice_k):
            if isinstance(exp, Mapping):
                for k in ("source_ref", "experience_id", "influence_id"):
                    eref = str(exp.get(k) or "").strip()
                    if eref:
                        exp_by_ref[eref] = exp
    shareable_photo_refs: set[str] = set()
    shareable_photo_anchors: list[set[str]] = []
    album = materials.get("moments_i_can_share")
    album_items = (
        album.get("items")
        if isinstance(album, Mapping) and isinstance(album.get("items"), list)
        else ()
    )
    for m_item in album_items:
        if not isinstance(m_item, Mapping):
            continue
        if m_item.get("photo_in_hand") is not True or m_item.get("hold_reason"):
            continue
        m_ref = str(m_item.get("source_ref") or "").strip()
        if m_ref:
            shareable_photo_refs.add(m_ref)
        m_what = str(m_item.get("what_happened") or "").strip()
        if m_what:
            m_anc = _extract_concrete_story_anchors(m_what)
            if m_anc:
                shareable_photo_anchors.append(m_anc)
    fact_by_ref: dict[str, Mapping[str, object]] = {}
    for fact in _material_entries(materials, "relevant_facts"):
        if isinstance(fact, Mapping) and fact.get("privacy_class") != "withhold":
            for fk in ("source_ref", "fact_id"):
                fref = str(fact.get(fk) or "").strip()
                if fref:
                    fact_by_ref[fref] = fact
    dialogue_rows = _material_entries(materials, "recent_dialogue")
    reply_after_by_ref: dict[str, str] = {}
    reply_after_by_text: dict[str, str] = {}
    cp_hours: list[int] = []
    cp_msg_lengths: list[int] = []
    cp_reply_latencies: list[float] = []
    last_own_dt: datetime | None = None
    last_cp_dt: datetime | None = None
    for d_idx, d_row in enumerate(dialogue_rows):
        sp_row = d_row.get("speaker")
        dt_row = _instant(d_row.get("occurred_at"))
        txt_row = str(d_row.get("text") or "").replace("\n", " ").strip()
        if sp_row == "companion":
            if dt_row is not None and txt_row and not txt_row.startswith("[CQ:"):
                last_own_dt = dt_row
            continue
        if sp_row != "counterpart":
            continue
        if dt_row is not None:
            cp_hours.append(dt_row.astimezone(_DEFAULT_LOCAL_TZ).hour)
            last_cp_dt = dt_row
            if last_own_dt is not None:
                lat_sec = (dt_row - last_own_dt).total_seconds()
                if 0 <= lat_sec <= 48 * 3600:
                    cp_reply_latencies.append(lat_sec)
                last_own_dt = None
        if txt_row and not txt_row.startswith("[CQ:"):
            cp_msg_lengths.append(len(re.sub(r"\s+", "", txt_row)))
        next_own = next(
            (
                str(later.get("text") or "").replace("\n", " ").strip()
                for later in dialogue_rows[d_idx + 1 : d_idx + 5]
                if later.get("speaker") == "companion"
                and str(later.get("text") or "").strip()
                and not str(later.get("text") or "").strip().startswith("[CQ:")
            ),
            "",
        )
        if next_own:
            for rk in ("dialogue_id", "source_ref"):
                rval = str(d_row.get(rk) or "").strip()
                if rval:
                    reply_after_by_ref[rval] = next_own
            cp_txt_key = re.sub(r"\s+", "", str(d_row.get("text") or ""))[:24]
            if cp_txt_key:
                reply_after_by_text[cp_txt_key] = next_own
    trailing_own_count = 0
    trailing_cp_count = 0
    for d_row in reversed(dialogue_rows):
        sp = d_row.get("speaker")
        if sp == "companion":
            if trailing_cp_count > 0:
                break
            trailing_own_count += 1
        elif sp == "counterpart":
            if trailing_own_count > 0:
                break
            trailing_cp_count += 1
    prehistory_records: list[dict[str, object]] = []
    active_exp_records: list[dict[str, object]] = []
    shared_interaction_records: list[dict[str, object]] = []
    counterpart_prior_claims_ranked: list[tuple[int, int, int, str]] = []
    shared_milestones: list[str] = []
    for sc in shortcuts:
        if not isinstance(sc, Mapping):
            continue
        alias = str(sc.get("alias") or "").strip()
        preview = _strip_memory_boilerplate_prefix(str(sc.get("preview") or "").strip())
        slice_name = str(sc.get("slice") or "")
        scopes = sc.get("scopes") if isinstance(sc.get("scopes"), list) else []
        if not alias or not preview:
            continue
        canonical = alias_to_canonical.get(alias, "")
        shared_flag = sc.get("shared_in_chat")
        share_tag = (
            "[未聊过]"
            if shared_flag is False
            else "[已聊过]"
            if shared_flag is True
            else ""
        )
        is_prehistory = (
            "prehistory-record:" in canonical
            or "prehistory-record:" in alias
            or (
                slice_name in {"automatic_prefetch", "remembered_material", "selected_recall"}
                and "past_world" in scopes
                and "shared_history" not in scopes
                and not canonical.startswith(("experience:", "life-influence:", "dialogue"))
            )
        )
        if is_prehistory:
            pre_preview = _strip_memory_boilerplate_prefix(
                preview,
                first_person_prehistory=True,
            )
            if pre_preview and not pre_preview.startswith("["):
                m_ym = re.search(r"(\d{4}-\d{2})", str(sc.get("when_local") or ""))
                if m_ym:
                    pre_preview = f"[{m_ym.group(1)}] {pre_preview}"
            prehistory_records.append(
                {
                    "alias": alias,
                    "canonical": canonical,
                    "share_tag": share_tag,
                    "shared_flag": shared_flag,
                    "preview": pre_preview[:160],
                    "anchors": _extract_concrete_story_anchors(pre_preview),
                }
            )
        elif slice_name in {"recent_self_experiences", "biographical_context", "perception"}:
            raw_exp = exp_by_ref.get(canonical, {})
            extra_txt = ""
            is_env_schedule_only = preview.startswith(
                ("嘉兴家里书店经营季安排", "华东师大校园学期日常安排")
            )
            if isinstance(raw_exp, Mapping):
                content_map = (
                    raw_exp.get("content") if isinstance(raw_exp.get("content"), Mapping) else {}
                )
                wc_map = (
                    content_map.get("world_consequence")
                    if isinstance(content_map.get("world_consequence"), Mapping)
                    else {}
                )
                if (
                    wc_map.get("objective_schedule_scope") == "world_environment_only"
                    and not wc_map.get("authorized_attempt_result")
                    and not content_map.get("character_response")
                ):
                    is_env_schedule_only = True
                io_map = (
                    wc_map.get("intention_outcome")
                    if isinstance(wc_map.get("intention_outcome"), Mapping)
                    else {}
                )
                cr_map = (
                    content_map.get("character_response")
                    if isinstance(content_map.get("character_response"), Mapping)
                    else {}
                )
                extra_txt = " ".join(
                    str(v)
                    for v in (
                        raw_exp.get("intention_summary"),
                        raw_exp.get("trigger_summary"),
                        raw_exp.get("headline"),
                        raw_exp.get("subjective_summary"),
                        io_map.get("intended_text"),
                        cr_map.get("response_text"),
                    )
                    if isinstance(v, str) and v
                )
            if is_env_schedule_only:
                continue
            dedup_exp_key = re.sub(r"\s+", "", preview)[:36]
            if any(
                re.sub(r"\s+", "", str(existing["preview"]))[:36] == dedup_exp_key
                for existing in active_exp_records
            ):
                continue
            exp_anc = _extract_concrete_story_anchors(f"{preview} {extra_txt}")
            has_photo = bool(canonical and canonical in shareable_photo_refs) or any(
                len(exp_anc & p_anc) >= 2 for p_anc in shareable_photo_anchors
            )
            photo_badge = "[手头有照可发]" if has_photo else ""
            browsed_badge = "[冲浪动态]" if slice_name == "perception" else ""
            active_exp_records.append(
                {
                    "alias": alias,
                    "canonical": canonical,
                    "share_tag": f"{share_tag}{browsed_badge}{photo_badge}",
                    "shared_flag": shared_flag,
                    "preview": preview[:140],
                    "anchors": exp_anc,
                    "raw_exp": raw_exp,
                }
            )
        elif (
            slice_name == "relevant_facts"
            or "shared_history" in scopes
            or canonical.startswith("dialogue")
            or sc.get("counterpart_utterance") is True
        ):
            paired_reply = reply_after_by_ref.get(canonical, "")
            inter_preview = preview[:95]
            if paired_reply and paired_reply[:16] not in inter_preview:
                inter_preview = f"{inter_preview} ➔ 我当时回：「{paired_reply[:36]}」"
            shared_interaction_records.append(
                {
                    "alias": alias,
                    "canonical": canonical,
                    "preview": inter_preview[:145],
                    "anchors": _extract_concrete_story_anchors(preview),
                }
            )
            raw_fact = fact_by_ref.get(canonical, {})
            subj_ref = str(raw_fact.get("subject_ref") or "").strip()
            is_counterpart_claim = (
                sc.get("counterpart_utterance") is True
                or (
                    slice_name == "relevant_facts"
                    and (subj_ref.startswith("user:") or subj_ref == "counterpart")
                )
                or (
                    "他：" in preview
                    and (
                        canonical.startswith(("dialogue", "event:observation:", "event:dialogue:"))
                        or slice_name
                        in {"automatic_prefetch", "remembered_material", "selected_recall"}
                    )
                )
            )
            if is_counterpart_claim:
                raw_when = str(sc.get("when_local") or "").strip()
                when_tag = ""
                if raw_when:
                    short_when = raw_when.split("记录", 1)[0].split("，", 1)[0].strip()
                    if short_when:
                        when_tag = f"[{short_when}]"
                claim_body = str(
                    sc.get("counterpart_excerpt")
                    or _extract_dialogue_counterpart_excerpt(preview)
                    or preview
                ).strip()
                my_reply = (
                    reply_after_by_ref.get(canonical, "")
                    or reply_after_by_text.get(re.sub(r"\s+", "", claim_body)[:24], "")
                )
                if my_reply and my_reply[:16] not in claim_body:
                    claim_line = f"[{alias}]{when_tag} {claim_body[:120]} ➔ 我当时回：「{my_reply[:40]}」"
                else:
                    claim_line = f"[{alias}]{when_tag} {claim_body[:165]}"
                is_active_turn_recall = (
                    slice_name in {"automatic_prefetch", "selected_recall"}
                    or sc.get("recall_injected") is True
                )
                sc_days = sc.get("day_diff") if isinstance(sc.get("day_diff"), int) else 999
                spoken_date = None
                if isinstance(sc.get("day_diff"), int) and now_local_date is not None:
                    spoken_date = now_local_date - timedelta(days=int(sc["day_diff"]))
                else:
                    sc_dt = _instant(
                        sc.get("occurred_at")
                        or raw_fact.get("occurred_at")
                        or raw_fact.get("updated_at")
                    )
                    if sc_dt is not None:
                        spoken_date = sc_dt.astimezone(_DEFAULT_LOCAL_TZ).date()
                due_rank, due_tag = _resolve_prospective_date_anchor(
                    claim_body, spoken_date, now_local_date
                )
                if due_rank is not None:
                    narrowed_body = _extract_prospective_anchor_clause(
                        claim_body, spoken_date, now_local_date
                    )
                    if my_reply and my_reply[:16] not in narrowed_body:
                        claim_line = f"[{alias}]{when_tag} {narrowed_body[:120]} ➔ 我当时回：「{my_reply[:40]}」"
                    else:
                        claim_line = f"[{alias}]{when_tag} {narrowed_body[:165]}"
                if due_tag:
                    claim_line = f"{due_tag}{claim_line}"
                claim_tier = (
                    -1
                    if due_rank is not None
                    else 0
                    if is_active_turn_recall and ("天前" in when_tag or "昨天" in when_tag)
                    else 1
                    if is_active_turn_recall
                    else 2
                )
                counterpart_prior_claims_ranked.append(
                    (claim_tier, sc_days, len(counterpart_prior_claims_ranked), claim_line)
                )
    if not shortcuts:
        for exp_idx, raw_exp in enumerate(_material_entries(materials, "recent_self_experiences")[:4]):
            if not isinstance(raw_exp, Mapping) or raw_exp.get("privacy_class") == "withhold":
                continue
            content_map = raw_exp.get("content") if isinstance(raw_exp.get("content"), Mapping) else {}
            wc_map = content_map.get("world_consequence") if isinstance(content_map.get("world_consequence"), Mapping) else {}
            if (
                wc_map.get("objective_schedule_scope") == "world_environment_only"
                and not wc_map.get("authorized_attempt_result")
                and not content_map.get("character_response")
            ):
                continue
            env_map = wc_map.get("environment") if isinstance(wc_map.get("environment"), Mapping) else {}
            auth_map = wc_map.get("authorized_attempt_result") if isinstance(wc_map.get("authorized_attempt_result"), Mapping) else {}
            cr_map = content_map.get("character_response") if isinstance(content_map.get("character_response"), Mapping) else {}
            scene_txt = str(
                raw_exp.get("what_happened")
                or raw_exp.get("summary")
                or env_map.get("text")
                or auth_map.get("text")
                or ""
            ).replace("\n", " ").strip()
            react_txt = str(cr_map.get("response_text") or "").replace("\n", " ").strip()
            if not scene_txt and not react_txt:
                continue
            if scene_txt.startswith(("嘉兴家里书店经营季安排", "华东师大校园学期日常安排")):
                continue
            scene_clip = _clip_narrative_clause(scene_txt, 62)
            react_clip = _clip_narrative_clause(react_txt, 46)
            preview_txt = (
                f"{scene_clip}（当时心想：{react_clip}）"
                if scene_clip and react_clip
                else _clip_narrative_clause(scene_txt or react_txt, 115)
            )
            canonical_ref = str(raw_exp.get("source_ref") or raw_exp.get("experience_id") or f"exp:{exp_idx}")
            active_exp_records.append(
                {
                    "alias": f"E{exp_idx + 1}",
                    "canonical": canonical_ref,
                    "share_tag": "[未聊过]" if raw_exp.get("shared_in_chat") is False else "",
                    "shared_flag": raw_exp.get("shared_in_chat"),
                    "preview": preview_txt,
                    "anchors": _extract_concrete_story_anchors(f"{scene_txt} {react_txt}"),
                    "raw_exp": raw_exp,
                }
            )
        for p_idx, raw_p in enumerate(_material_entries(materials, "perception")[:2]):
            if not isinstance(raw_p, Mapping) or raw_p.get("already_shared_in_chat") is True:
                continue
            p_sum = str(raw_p.get("licensed_summary") or raw_p.get("summary") or raw_p.get("headline") or "").replace("\n", " ").strip()
            if not p_sum:
                continue
            active_exp_records.append(
                {
                    "alias": f"P{p_idx + 1}",
                    "canonical": str(raw_p.get("source_ref") or f"perc:{p_idx}"),
                    "share_tag": "[未聊过][冲浪动态]",
                    "shared_flag": False,
                    "preview": p_sum[:130],
                    "anchors": _extract_concrete_story_anchors(p_sum),
                    "raw_exp": raw_p,
                }
            )
        cp_rows = [r for r in dialogue_rows if isinstance(r, Mapping) and r.get("speaker") == "counterpart"]
        for c_idx, d_row in enumerate(cp_rows[-5:]):
            c_txt = str(d_row.get("text") or "").replace("\n", " ").strip()
            if not c_txt:
                continue
            c_ref = str(d_row.get("dialogue_id") or d_row.get("source_ref") or f"D{c_idx + 1}")
            my_rep = (
                reply_after_by_ref.get(c_ref, "")
                or reply_after_by_text.get(re.sub(r"\s+", "", c_txt)[:24], "")
            )
            dt_d = _instant(d_row.get("occurred_at"))
            spoken_d = dt_d.astimezone(_DEFAULT_LOCAL_TZ).date() if dt_d is not None else None
            due_rank, due_tag = _resolve_prospective_date_anchor(c_txt, spoken_d, now_local_date)
            shown_c = (
                _extract_prospective_anchor_clause(c_txt, spoken_d, now_local_date)
                if due_rank is not None
                else c_txt
            )
            d_days = (now_local_date - spoken_d).days if (now_local_date is not None and spoken_d is not None) else 0
            c_line = (
                f"{due_tag}[近期对话] 他：{shown_c[:95]} ➔ 我当时回：「{my_rep[:36]}」"
                if my_rep and my_rep[:16] not in shown_c
                else f"{due_tag}[近期对话] 他：{shown_c[:130]}"
            )
            counterpart_prior_claims_ranked.append(
                (-1 if due_rank is not None else 1, d_days, len(counterpart_prior_claims_ranked), c_line)
            )
        for fact in _material_entries(materials, "relevant_facts"):
            if not isinstance(fact, Mapping) or fact.get("privacy_class") == "withhold":
                continue
            subj = str(fact.get("subject_ref") or "").strip()
            subj_refs = fact.get("subject_refs") if isinstance(fact.get("subject_refs"), list) else []
            is_cp_fact = subj.startswith(("user:", "counterpart")) or any(
                isinstance(r, str) and r.startswith(("user:", "counterpart")) for r in subj_refs
            )
            if not is_cp_fact:
                continue
            val = fact.get("value")
            fact_txt = str(
                fact.get("source_excerpt")
                or (val.get("text") if isinstance(val, Mapping) else "")
                or fact.get("text")
                or ""
            ).replace("\n", " ").strip()
            if not fact_txt:
                continue
            fact_dt = _instant(fact.get("occurred_at") or fact.get("updated_at"))
            spoken_f = fact_dt.astimezone(_DEFAULT_LOCAL_TZ).date() if fact_dt is not None else None
            due_rank, due_tag = _resolve_prospective_date_anchor(fact_txt, spoken_f, now_local_date)
            shown_fact = (
                _extract_prospective_anchor_clause(fact_txt, spoken_f, now_local_date)
                if due_rank is not None
                else fact_txt
            )
            f_days = (now_local_date - spoken_f).days if (now_local_date is not None and spoken_f is not None) else 999
            age_tag = due_tag or (f"[{f_days}天前]" if spoken_f is not None and now_local_date is not None else "[他提过]")
            counterpart_prior_claims_ranked.append(
                (-1 if due_rank is not None else 2, f_days, len(counterpart_prior_claims_ranked), f"{age_tag} {shown_fact[:120]}")
            )
    prehistory_unshared: list[str] = []
    prehistory_shared: list[str] = []
    used_pre_idx: set[int] = set()
    for i, rec in enumerate(prehistory_records):
        if i in used_pre_idx:
            continue
        chain = [rec]
        used_pre_idx.add(i)
        for j in range(i + 1, len(prehistory_records)):
            if j in used_pre_idx:
                continue
            cand = prehistory_records[j]
            last_anchors = chain[-1]["anchors"]
            cand_anchors = cand["anchors"]
            if (
                isinstance(last_anchors, set)
                and isinstance(cand_anchors, set)
                and len(last_anchors & cand_anchors) >= 2
            ):
                chain.append(cand)
                used_pre_idx.add(j)
                if len(chain) >= 2:
                    break
        if len(chain) >= 2:
            chain_aliases = " ➔ ".join(str(c["alias"]) for c in chain)
            chain_body = " ➔ 后续".join(
                f"[{c['alias']}]{c['share_tag']} {str(c['preview'])[:115]}" for c in chain
            )
            line = f"[{chain_aliases}][前史因果链] {chain_body}"
            if any(c["shared_flag"] is not True for c in chain):
                prehistory_unshared.append(line)
            else:
                prehistory_shared.append(line)
        else:
            line = f"[{rec['alias']}]{rec['share_tag']} {rec['preview']}"
            if rec["shared_flag"] is True:
                if line not in prehistory_shared:
                    prehistory_shared.append(line)
            else:
                if line not in prehistory_unshared:
                    prehistory_unshared.append(line)
    raw_rel_mat = materials.get("relationship")
    rel_entries = (
        [raw_rel_mat]
        if isinstance(raw_rel_mat, Mapping) and "items" not in raw_rel_mat
        else _material_entries(materials, "relationship")
    )
    rel_sig_str = ""
    rel_rationale_str = ""
    _stage_labels = {
        "acquaintance": "初识",
        "friend": "普通朋友",
        "close_friend": "熟稔好友",
        "ambiguous": "心照不宣的暧昧",
        "lover": "恋人",
    }
    for rel in rel_entries[:1]:
        if not isinstance(rel, Mapping) or rel.get("privacy_class") == "withhold":
            continue
        stage = str(rel.get("stage") or "").strip()
        raw_sigs = rel.get("recent_authored_signals") or preserved_rel_authored_signals
        if isinstance(raw_sigs, (list, tuple)):
            for sig in raw_sigs[:1]:
                if isinstance(sig, Mapping):
                    if isinstance(sig.get("signal_code"), str):
                        rel_sig_str = sig["signal_code"].strip()[:80]
                    if isinstance(sig.get("rationale_code"), str):
                        rel_rationale_str = sig["rationale_code"].strip()[:65]
        raw_lm = materials.get("lived_moment")
        lm_str = (
            raw_lm
            if isinstance(raw_lm, str)
            else str(raw_lm.get("current_moment") or "")
            if isinstance(raw_lm, Mapping)
            else ""
        )
        if not rel_sig_str and lm_str:
            marker = "我最近对我们关系的定性与感受："
            if marker in lm_str:
                rel_sig_str = (
                    lm_str.split(marker, 1)[1]
                    .split("｜", 1)[0]
                    .split("。", 1)[0]
                    .split("；", 1)[0]
                    .strip()[:80]
                )
        rel_tail = (
            f"{rel_rationale_str} ➔ {rel_sig_str}"
            if rel_rationale_str and rel_sig_str and rel_rationale_str != rel_sig_str
            else rel_sig_str
        )
        rel_vars = rel.get("variables") if isinstance(rel.get("variables"), Mapping) else {}
        c_bp = rel_vars.get("closeness_bp")
        t_bp = rel_vars.get("trust_bp")
        m_bp = rel_vars.get("mutuality_bp")
        r_bp = rel_vars.get("respect_bp")
        stage_label = _stage_labels.get(stage, stage) if stage else ""
        coord_tag = ""
        if (
            isinstance(c_bp, int)
            and not isinstance(c_bp, bool)
            and isinstance(m_bp, int)
            and not isinstance(m_bp, bool)
        ):
            t_disp = t_bp if isinstance(t_bp, int) and not isinstance(t_bp, bool) else c_bp
            c_word = (
                "颇为熟稔"
                if c_bp >= 5500
                else "日渐熟络"
                if c_bp >= 2500
                else "平时自然相处"
                if c_bp >= 1200
                else "初识客气"
            )
            t_word = (
                "交底信任深"
                if t_disp >= 5500
                else "基本信任"
                if t_disp >= 2500
                else "还在慢慢加深了解"
                if t_disp >= 1000
                else "信任尚浅"
            )
            m_word = (
                "双向投入对等"
                if m_bp >= 4500 and c_bp - m_bp < 1000
                else "双向投入基本均衡"
                if m_bp >= 2500 and c_bp - m_bp < 800
                else "双向对等偏低、热络与交底尚不对等"
            )
            r_word = (
                "、彼此尊重稳固"
                if isinstance(r_bp, int) and not isinstance(r_bp, bool) and r_bp >= 4500
                else "、分寸尊重尚可"
                if isinstance(r_bp, int) and not isinstance(r_bp, bool) and r_bp >= 1500
                else "、边界尊重偏弱"
                if isinstance(r_bp, int) and not isinstance(r_bp, bool)
                else ""
            )
            st_disp = f"公开阶段={stage_label}，" if stage_label else ""
            coord_tag = f"（{st_disp}体感底色：{c_word}、{t_word}、{m_word}{r_word}）"
        rel_line = rel_tail or stage_label
        if rel_line or coord_tag:
            shared_milestones.insert(0, f"[关系底色] {rel_line}{coord_tag}".strip())
    since_mat = materials.get("since_he_last_spoke")
    gap_prefix = ""
    gap_seconds: int | None = None
    if isinstance(since_mat, Mapping):
        if isinstance(since_mat.get("seconds"), int) and not isinstance(since_mat.get("seconds"), bool):
            gap_seconds = int(since_mat["seconds"])
        sec_val = since_mat.get("silence_before_return_human") or since_mat.get("prior_silence_human")
        if not sec_val and gap_seconds is not None and gap_seconds >= 60:
            sec_val = _format_duration_human(gap_seconds)
        if isinstance(sec_val, str) and sec_val:
            gap_prefix = f"距他上次开口已过{sec_val}，"
    elif now_dt is not None and last_cp_dt is not None:
        gap_seconds = max(0, int((now_dt - last_cp_dt).total_seconds()))
        if gap_seconds >= 60:
            gap_prefix = f"距他上次开口已过{_format_duration_human(gap_seconds)}，"
    hours_clause = ""
    if cp_hours:
        unique_hours = sorted(set(cp_hours))
        if len(unique_hours) == 1:
            hours_clause = f"；此前观察到他在{unique_hours[0]}点左右来过消息"
        else:
            hours_clause = f"；此前他常见活跃时段在{unique_hours[0]}点～{unique_hours[-1]}点"
    is_unanswered_cold = trailing_own_count >= 2
    is_sudden_silence_cold = (
        gap_seconds is not None
        and gap_seconds >= 24 * 3600
        and len(cp_msg_lengths) >= 2
        and trailing_cp_count == 0
    )
    is_perfunctory_cold = (
        len(cp_msg_lengths) >= 4
        and (sum(cp_msg_lengths[:-2]) / len(cp_msg_lengths[:-2])) >= 14
        and all(length <= 4 for length in cp_msg_lengths[-2:])
    )
    recent_3_cp = cp_msg_lengths[-3:]
    recent_median_lat = (
        sorted(cp_reply_latencies[-3:])[len(cp_reply_latencies[-3:]) // 2]
        if cp_reply_latencies
        else None
    )
    is_attentive_warm = (
        not is_unanswered_cold
        and not is_sudden_silence_cold
        and not is_perfunctory_cold
        and len(cp_msg_lengths) >= 2
        and (gap_seconds is None or gap_seconds < 4 * 3600)
        and (
            trailing_cp_count >= 2
            or (sum(recent_3_cp) / len(recent_3_cp)) >= 18
            or (recent_median_lat is not None and recent_median_lat <= 300)
        )
    )
    temp_note = ""
    if is_perfunctory_cold:
        temp_note = "；相比此前有来有回，他最近几句回应明显变简短冷淡"
    elif is_sudden_silence_cold and not is_unanswered_cold:
        temp_note = "；相比之前还能接上话头，他最近忽然沉寂冷了下来"
    elif is_attentive_warm:
        temp_note = "；近期他互动明显上心热络（回应及时、话头充实）"
    rhythm_line = ""
    if is_unanswered_cold:
        rhythm_line = (
            f"[近期互动脉络] {gap_prefix}我这边已连续发了{trailing_own_count}条尚未见他回复"
            f"{temp_note}{hours_clause}（纯客观事实，当下是冷着不理、忙自己的还是开口全凭本心）"
        )
    elif temp_note or gap_prefix or hours_clause:
        core_rhythm = f"{gap_prefix.rstrip('，')}".strip() or "近期双方有来有回"
        rhythm_line = f"[近期互动脉络] {core_rhythm}{temp_note}{hours_clause}"
    if rhythm_line:
        insert_pos = 1 if shared_milestones and shared_milestones[0].startswith("[关系底色]") else 0
        shared_milestones.insert(insert_pos, rhythm_line)
    understandings = _material_entries(materials, "memory_understandings")
    rel_understandings: list[tuple[str, str]] = []
    self_understandings: list[tuple[str, str]] = []
    _rel_facets = {
        "subjective_relationship",
        "emotional_continuity",
        "expression_stance",
        "relational_habit",
        "open_curiosity",
        "counterpart_portrait",
        "prospective_concern",
        "shared_callback",
    }
    for mu in understandings:
        if not isinstance(mu, Mapping) or mu.get("status") not in {None, "active"}:
            continue
        facet = str(mu.get("facet") or "").strip()
        raw_summary = str(mu.get("summary") or "").replace("\n", " ").strip()
        if not raw_summary:
            continue
        mu_ts = _instant(mu.get("selected_at") or mu.get("updated_at"))
        summary = _strip_superseded_silence_wait_clauses(
            raw_summary, mu_ts, materials=materials, logical_time=now_dt
        )
        if not summary:
            continue
        if facet in {"counterpart_portrait", "prospective_concern"} or facet.startswith(
            ("counterpart", "prospective")
        ):
            tag_lbl = "记挂他近况" if ("prospective" in facet) else "平时对他的了解"
            c_line = f"[{tag_lbl}] {summary[:120]}"
            counterpart_prior_claims_ranked.append(
                (3, 999, len(counterpart_prior_claims_ranked), c_line)
            )
        is_npc_only_topic = any(
            npc in summary for npc in ("林晚", "周叙", "周雨微", "范予安")
        ) and not any(tok in summary for tok in ("他", "Geoff", "我们", "聊天"))
        if not is_npc_only_topic and (
            facet in _rel_facets
            or facet.startswith(
                (
                    "counterpart",
                    "prospective",
                    "shared",
                    "relationship",
                    "relational",
                    "curiosity",
                )
            )
        ):
            rel_understandings.append((facet, summary))
        else:
            self_understandings.append((facet, summary))
    shared_photos = _material_entries(materials, "photos_i_shared")
    shared_photo_note = ""
    for ph in shared_photos[:1]:
        if isinstance(ph, Mapping) and ph.get("privacy_class") != "withhold":
            ph_sum = str(
                ph.get("about")
                or ph.get("caption")
                or ph.get("summary")
                or ph.get("scene_note")
                or ph.get("line")
                or ""
            ).strip()
            if ph_sum:
                spoke_tag = (
                    "，他已回"
                    if ph.get("he_spoke_after") is True
                    else "，他尚未回这张"
                    if ph.get("he_spoke_after") is False
                    else ""
                )
                shared_photo_note = f"曾发过照片「{ph_sum[:32]}」{spoke_tag}"
    if shared_interaction_records and (rel_understandings or rel_sig_str):
        first_inter = shared_interaction_records[0]
        inter_seg = f"[{first_inter['alias']}] {str(first_inter['preview'])[:72]}"
        if shared_photo_note:
            inter_seg = f"{inter_seg}（{shared_photo_note}）"
        reflection_seg = (
            f"沉淀体会：{rel_understandings[0][1][:65]}"
            if rel_understandings
            else f"关系心意：{rel_sig_str[:65]}"
        )
        status_seg = f"当下定位：{rel_sig_str[:50]}" if rel_understandings and rel_sig_str else ""
        chain_segs = [inter_seg, reflection_seg]
        if status_seg:
            chain_segs.append(status_seg)
        shared_milestones.append("[共同经历与关系因果链] " + " ➔ ".join(chain_segs))
        remaining_interactions = shared_interaction_records[1:]
        remaining_rel_understandings = rel_understandings[1:] if rel_understandings else []
    else:
        remaining_interactions = shared_interaction_records
        remaining_rel_understandings = rel_understandings
    for rec in remaining_interactions:
        line = f"[{rec['alias']}] {rec['preview']}"
        if line not in shared_milestones and len(shared_milestones) < 6:
            shared_milestones.append(line)
    for facet, summary in remaining_rel_understandings:
        if len(shared_milestones) < 6:
            shared_milestones.append(f"[长期体会:{facet}] {summary[:115]}")
    active_arcs_unshared: list[str] = []
    active_arcs_shared: list[str] = []
    used_exp_idx: set[int] = set()
    for i, rec in enumerate(active_exp_records):
        if i in used_exp_idx:
            continue
        chain = [rec]
        used_exp_idx.add(i)
        raw_i = rec.get("raw_exp") if isinstance(rec.get("raw_exp"), Mapping) else {}
        for j in range(i + 1, len(active_exp_records)):
            if j in used_exp_idx:
                continue
            cand = active_exp_records[j]
            raw_j = cand.get("raw_exp") if isinstance(cand.get("raw_exp"), Mapping) else {}
            linked = False
            if raw_i and raw_j:
                p_i = str(raw_i.get("plan_id") or "").strip()
                p_j = str(raw_j.get("plan_id") or "").strip()
                if p_i and p_i == p_j:
                    linked = True
                nav_i = (
                    raw_i.get("story_navigation")
                    if isinstance(raw_i.get("story_navigation"), Mapping)
                    else {}
                )
                nav_j = (
                    raw_j.get("story_navigation")
                    if isinstance(raw_j.get("story_navigation"), Mapping)
                    else {}
                )
                refs_i = {
                    str(v).strip()
                    for k in ("experience_id", "source_ref", "plan_id")
                    if (v := raw_i.get(k))
                }
                refs_j = {
                    str(v).strip()
                    for k in ("experience_id", "source_ref", "plan_id")
                    if (v := raw_j.get(k))
                }
                nav_refs_i = {
                    str(v).strip()
                    for k in (
                        "OriginRef",
                        "FollowUpRef",
                        "ThreadClusterRef",
                        "origin_ref",
                        "follow_up_ref",
                        "thread_cluster_ref",
                    )
                    if (v := nav_i.get(k))
                }
                nav_refs_j = {
                    str(v).strip()
                    for k in (
                        "OriginRef",
                        "FollowUpRef",
                        "ThreadClusterRef",
                        "origin_ref",
                        "follow_up_ref",
                        "thread_cluster_ref",
                    )
                    if (v := nav_j.get(k))
                }
                if (
                    (refs_i & nav_refs_j)
                    or (refs_j & nav_refs_i)
                    or (nav_refs_i and (nav_refs_i & nav_refs_j))
                ):
                    linked = True
            if not linked:
                a_i = rec.get("anchors")
                a_j = cand.get("anchors")
                if isinstance(a_i, set) and isinstance(a_j, set) and len(a_i & a_j) >= 2:
                    linked = True
            if linked:
                chain.append(cand)
                used_exp_idx.add(j)
                raw_i = raw_j
                if len(chain) >= 3:
                    break
        if len(chain) >= 2:
            chain.sort(
                key=lambda c: (
                    _instant(
                        c["raw_exp"].get("occurred_at") or c["raw_exp"].get("settled_at")
                    ).timestamp()
                    if isinstance(c.get("raw_exp"), Mapping)
                    and _instant(
                        c["raw_exp"].get("occurred_at") or c["raw_exp"].get("settled_at")
                    )
                    is not None
                    else 0.0
                )
            )
            first_raw = (
                chain[0].get("raw_exp") if isinstance(chain[0].get("raw_exp"), Mapping) else {}
            )
            origin_tag = (
                _find_chat_to_life_origin(
                    first_raw,
                    cause_raw=str(
                        first_raw.get("intention_summary")
                        or first_raw.get("trigger_summary")
                        or ""
                    ),
                    scene_raw=str(
                        first_raw.get("what_happened")
                        or first_raw.get("summary")
                        or chain[0].get("preview")
                        or ""
                    ),
                    occ_at=_instant(
                        first_raw.get("occurred_at") or first_raw.get("settled_at")
                    ),
                    materials=materials,
                )
                if first_raw
                else ""
            )
            origin_prefix = f"{origin_tag} " if origin_tag else ""
            chain_aliases = " ➔ ".join(str(c["alias"]) for c in chain)
            chain_body = " ➔ 紧接着后续".join(
                f"[{c['alias']}]{c['share_tag']} {_clip_narrative_clause(str(c['preview']), 115)}"
                for c in chain
            )
            union_anchors: set[str] = set()
            for c in chain:
                if isinstance(c.get("anchors"), set):
                    union_anchors |= c["anchors"]
            pre_echo = [
                str(pr["alias"])
                for pr in prehistory_records
                if isinstance(pr.get("anchors"), set) and len(union_anchors & pr["anchors"]) >= 2
            ]
            echo_suffix = f"｜勾起前史：[{', '.join(pre_echo[:2])}]" if pre_echo else ""
            line = f"[{chain_aliases}][近期经历因果链] {origin_prefix}{chain_body}{echo_suffix}"
            if any(c["shared_flag"] is not True for c in chain):
                active_arcs_unshared.append(line)
            else:
                active_arcs_shared.append(line)
        else:
            raw_single = rec.get("raw_exp") if isinstance(rec.get("raw_exp"), Mapping) else {}
            origin_tag = (
                _find_chat_to_life_origin(
                    raw_single,
                    cause_raw=str(
                        raw_single.get("intention_summary")
                        or raw_single.get("trigger_summary")
                        or ""
                    ),
                    scene_raw=str(
                        raw_single.get("what_happened")
                        or raw_single.get("summary")
                        or rec.get("preview")
                        or ""
                    ),
                    occ_at=_instant(
                        raw_single.get("occurred_at") or raw_single.get("settled_at")
                    ),
                    materials=materials,
                )
                if raw_single
                else ""
            )
            origin_prefix = f"{origin_tag} " if origin_tag else ""
            rec_anchors = rec.get("anchors") if isinstance(rec.get("anchors"), set) else set()
            pre_echo = [
                str(pr["alias"])
                for pr in prehistory_records
                if isinstance(pr.get("anchors"), set) and len(rec_anchors & pr["anchors"]) >= 2
            ]
            echo_suffix = f"｜勾起前史：[{', '.join(pre_echo[:2])}]" if pre_echo else ""
            line = f"[{rec['alias']}]{rec['share_tag']} {origin_prefix}{rec['preview']}{echo_suffix}"
            if rec["shared_flag"] is True:
                if line not in active_arcs_shared:
                    active_arcs_shared.append(line)
            else:
                if line not in active_arcs_unshared:
                    active_arcs_unshared.append(line)
    raw_bio = materials.get("biographical_context")
    bio_entry = (
        raw_bio[0]
        if isinstance(raw_bio, list) and raw_bio and isinstance(raw_bio[0], Mapping)
        else raw_bio
        if isinstance(raw_bio, Mapping)
        else None
    )
    if isinstance(bio_entry, Mapping) and bio_entry.get("privacy_class") != "withhold":
        for barc in bio_entry.get("active_life_arcs") or ():
            if not isinstance(barc, Mapping) or barc.get("privacy_class") == "withhold":
                continue
            bsum = (
                str(barc.get("context_summary") or barc.get("summary") or "")
                .replace("\n", " ")
                .strip()
            )
            if bsum and len(active_arcs_unshared) < 4:
                sh_tag = "[私下未提过]" if barc.get("shared_in_chat") is False else ""
                bline = f"[身上悬着的处境]{sh_tag} {bsum[:120]}"
                if bline not in active_arcs_unshared:
                    active_arcs_unshared.append(bline)
    for unr in _material_entries(materials, "unresolved"):
        if isinstance(unr, Mapping) and unr.get("privacy_class") != "withhold":
            utxt = (
                str(unr.get("text") or unr.get("summary") or unr.get("topic") or "")
                .replace("\n", " ")
                .strip()
            )
            if utxt and len(active_arcs_unshared) + len(active_arcs_shared) < 6:
                uline = f"[未了心头事] {utxt[:115]}"
                if uline not in active_arcs_unshared and uline not in active_arcs_shared:
                    active_arcs_unshared.append(uline)
    for facet, summary in self_understandings:
        if len(active_arcs_unshared) + len(active_arcs_shared) < 6:
            lbl = (
                "个人审美偏见"
                if (
                    facet == "personal_taste"
                    or facet.startswith(("personal_taste", "aesthetic", "taste"))
                )
                else f"阶段心气:{facet}"
            )
            active_arcs_unshared.append(f"[{lbl}] {summary[:115]}")
    atlas: dict[str, list[str]] = {}
    prehistory_slot = (prehistory_unshared + prehistory_shared)[:4]
    if prehistory_slot:
        atlas["prehistory_story_clusters"] = prehistory_slot
    if shared_milestones:
        atlas["shared_history_and_relationship_milestones"] = shared_milestones[:6]
    arcs_slot = (active_arcs_unshared + active_arcs_shared)[:6]
    if arcs_slot:
        atlas["active_life_arcs_and_recent_clusters"] = arcs_slot
    counterpart_prior_claims: list[str] = []
    seen_claim_prefixes: dict[str, int] = {}
    for _, _, _, c_line in sorted(
        counterpart_prior_claims_ranked, key=lambda item: (item[0], item[1], item[2])
    ):
        body_part = c_line.split("] ", 1)[1].strip() if "] " in c_line else c_line
        dedup_key = re.sub(r"\s+", "", body_part)[:22]
        if dedup_key and dedup_key in seen_claim_prefixes:
            prev_idx = seen_claim_prefixes[dedup_key]
            if len(c_line) > len(counterpart_prior_claims[prev_idx]):
                counterpart_prior_claims[prev_idx] = c_line
            continue
        if c_line not in counterpart_prior_claims:
            if dedup_key:
                seen_claim_prefixes[dedup_key] = len(counterpart_prior_claims)
            counterpart_prior_claims.append(c_line)
            if len(counterpart_prior_claims) >= 5:
                break
    if counterpart_prior_claims:
        atlas["counterpart_recent_claims_and_facts"] = counterpart_prior_claims[:5]
    return atlas


from .disclosure_ledger import (
    ChatDisclosureLedger,
    chat_disclosure_ledger_scope,
    compile_chat_disclosure_ledger,
    lookup_chat_disclosure_ledger,
    register_chat_disclosure_ledger,
)
from .spontaneous_recall import (
    _walking_in_counterpart_recent_life,
    _walking_in_shared_dialogue_callback,
    _walking_in_spontaneous_memory_flash,
)


MEMORY_ATLAS_SPEC = PluginDomainSpec(
    plugin_id="memory_atlas",
    title_zh="记忆与自传体图谱引擎",
    phases=("occasion", "present", "consider", "consequence"),
    owned_modules=(
        "src/companion_daemon/world_v2/recall_runtime.py",
        "src/companion_daemon/world_v2/recall_index.py",
        "src/companion_daemon/world_v2/recall_embedding.py",
        "src/companion_daemon/world_v2/character_prehistory.py",
        "src/companion_daemon/world_v2/memory_consolidation_runtime.py",
        "src/companion_daemon/world_v2/experience_memory_candidate_lifecycle.py",
        "src/companion_daemon/world_v2/fact_memory_candidate_lifecycle.py",
        "src/companion_daemon/world_v2/character_interior/style_memory.py",
    ),
    material_slices=(
        "automatic_prefetch",
        "selected_recall",
        "remembered_material",
        "relevant_facts",
        "memory_understandings",
        "biographical_context",
        "chat_disclosure_ledger",
    ),
    capabilities=(
        "hybrid_fts5_rrf_recall",
        "three_layer_memory_tree",
        "core_life_atlas_causal_chains",
        "fourteen_day_faded_memory_grain",
        "chat_disclosure_ledger_verification",
        "style_memory_jargon_and_habits",
    ),
    hard_boundaries=(
        "prehistory_and_recall_claims_require_source_refs",
        "shared_in_chat_false_forbids_you_remember_presupposition",
        "faded_grain_forbids_fabricating_exact_forgotten_details",
    ),
    summary=(
        "管理前史档案、FTS5+语义混合召回、三层记忆树（layer_1_front/layer_2_recent/layer_3_deep）、"
        "14天自然褪色颗粒度、聊天披露台账及个人语感习惯。"
    ),
)


class MemoryAtlasPlugin(BaseWorldPlugin):
    """Concrete domain plugin for Memory & Autobiographical Atlas."""

    def __init__(self) -> None:
        super().__init__(MEMORY_ATLAS_SPEC)

    def enrich_inbound_present(
        self,
        packet: dict[str, object],
        materials: dict[str, object],
    ) -> None:
        _ = (packet, materials)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        base = super().inspect_turn_slice(materials, context_window)
        tree = context_window.get("memory_tree")
        atlas = context_window.get("core_life_atlas")
        shortcuts = context_window.get("citable_memory_shortcuts")
        return {
            **base,
            "citable_shortcut_count": len(shortcuts) if isinstance(shortcuts, list) else 0,
            "memory_tree_layers": list(tree.keys()) if isinstance(tree, Mapping) else [],
            "atlas_sections": list(atlas.keys()) if isinstance(atlas, Mapping) else [],
        }


__all__ = [
    "ChatDisclosureLedger",
    "MEMORY_ATLAS_SPEC",
    "MemoryAtlasPlugin",
    "_annotate_unshared_materials_and_trigger",
    "_apply_faded_grain_to_prefetch_materials",
    "_blur_faded_memory_text",
    "_build_core_life_atlas",
    "_build_memory_tree_index",
    "_citable_memory_shortcuts",
    "_collect_recalled_boost_refs",
    "_extract_dialogue_counterpart_excerpt",
    "_faded_memory_label",
    "_is_faded_ordinary_memory",
    "_strip_memory_boilerplate_prefix",
    "_walking_in_counterpart_recent_life",
    "_walking_in_shared_dialogue_callback",
    "_walking_in_spontaneous_memory_flash",
    "chat_disclosure_ledger_scope",
    "compile_chat_disclosure_ledger",
    "lookup_chat_disclosure_ledger",
    "register_chat_disclosure_ledger",
]
