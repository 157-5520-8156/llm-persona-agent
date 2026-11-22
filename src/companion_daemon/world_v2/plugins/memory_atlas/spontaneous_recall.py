from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
import hashlib
import re
from typing import NamedTuple
from zoneinfo import ZoneInfo

from ..affect_relationship.walking_in import (
    _classify_understanding_subject,
    _is_corrupted_sampling_text,
)
from ..bus import _instant, _material_entries
from ..fate_world.walking_in import _to_first_person_self_reference
from ...recall_model_reading import (
    DISTANT_HAZY_TAG,
    MEDIUM_GIST_TAG,
    classify_autobiographical_granularity,
    render_autobiographical_granularity_text,
)
from .disclosure_ledger import (
    _clip_narrative_clause,
    _extract_companion_chat_texts,
    _extract_concrete_story_anchors,
    _has_disclosure_ledger,
    _is_unshared_in_companion_dialogue,
    _lookup_disclosed_claim,
    _recent_novelty_ratio,
)

WAVE_A1_EPISTEMIC_TAGS: dict[str, str] = {
    "shared_wishlist": "[共同白日梦/未定畅想，非已定日程]",
    "personal_longing": "[心里萌芽的小念头，非已定计划]",
    "cherished_object": "[常伴物件/礼物]",
    "relational_norms": "[相处分寸默契]",
    "self_narrative": "[动态自我认识，可随新经历修正]",
}
_GENERIC_SOCIAL_ROLE_HINTS: tuple[str, ...] = (
    "室友",
    "同学",
    "舍友",
    "学姐",
    "学长",
    "学妹",
    "学弟",
    "社团",
    "辅导员",
    "导员",
)
_GENERIC_DYADIC_PRONOUNS: tuple[str, ...] = ("他", "我们", "咱", "聊天", "对方")


def _classify_wave_a1_facet(facet: str) -> str | None:
    norm = str(facet or "").strip()
    if not norm:
        return None
    if norm == "shared_wishlist" or norm.startswith(("shared_wishlist", "wishlist")):
        return "shared_wishlist"
    if norm == "personal_longing" or norm.startswith(("personal_longing", "longing")):
        return "personal_longing"
    if norm == "cherished_object" or norm.startswith(("cherished_object", "cherished")):
        return "cherished_object"
    if norm == "relational_norms" or norm.startswith("relational_norm"):
        return "relational_norms"
    if norm == "self_narrative" or norm.startswith("self_narrative"):
        return "self_narrative"
    return None


def _wave_a1_epistemic_tag(facet: str) -> str:
    kind = _classify_wave_a1_facet(facet)
    return WAVE_A1_EPISTEMIC_TAGS.get(kind or "", "")


def _format_natural_first_person_summary(summary: str, *, max_chars: int = 115) -> str:
    """Normalize an understanding summary into clean, first-person natural Chinese."""
    cleaned = (
        _to_first_person_self_reference(str(summary or ""))
        .replace("\n", " ")
        .replace("「", "“")
        .replace("」", "”")
        .strip()
        .rstrip("。；; ")
        .replace("。", "，")
        .replace("；", "，")
        .replace(";", "，")
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return ""
    if len(cleaned) <= max_chars:
        return cleaned
    return _clip_narrative_clause(cleaned, max_chars)


def _is_npc_only_understanding(entry: Mapping[str, object]) -> bool:
    """Route NPC-only understandings via structured subject_ref, with generic proper-name-free fallback."""
    subject_kind = _classify_understanding_subject(entry)
    if subject_kind == "counterpart":
        return False
    if subject_kind == "npc":
        return True
    facet = str(entry.get("facet") or "").strip().lower()
    if "npc" in facet:
        return True
    summary = str(entry.get("summary") or "").strip()
    if not summary:
        return False
    return any(role in summary for role in _GENERIC_SOCIAL_ROLE_HINTS) and not any(
        tok in summary for tok in _GENERIC_DYADIC_PRONOUNS
    )


class WaveA1SpotlightUnderstandings(NamedTuple):
    inner: list[dict[str, str]]
    pretext: list[dict[str, str]]


def extract_wave_a1_spotlight_understandings(
    materials: Mapping[str, object] | None,
    ref_to_id: Mapping[str, str] | None = None,
) -> WaveA1SpotlightUnderstandings:
    """Extract Wave A1 + self_narrative facets with explicit epistemic tags for spotlight pools."""
    inner: list[dict[str, str]] = []
    pretext: list[dict[str, str]] = []
    if not isinstance(materials, Mapping):
        return WaveA1SpotlightUnderstandings(inner=inner, pretext=pretext)
    cite_map = ref_to_id if isinstance(ref_to_id, Mapping) else {}
    best_by_kind: dict[str, tuple[float | None, int, str, dict[str, str]]] = {}
    kind_order: list[str] = []
    for idx, mu in enumerate(_material_entries(materials, "memory_understandings")):
        if (
            not isinstance(mu, Mapping)
            or mu.get("status") not in {None, "active"}
            or mu.get("privacy_class") == "withhold"
        ):
            continue
        facet = str(mu.get("facet") or "").strip()
        kind = _classify_wave_a1_facet(facet)
        if kind is None:
            continue
        raw_summary = str(mu.get("summary") or "").replace("\n", " ").strip()
        if not raw_summary or _is_corrupted_sampling_text(raw_summary):
            continue
        if kind == "relational_norms" and _is_npc_only_understanding(mu):
            continue
        clean_summary = _format_natural_first_person_summary(raw_summary, max_chars=115)
        if not clean_summary:
            continue
        mu_dt = _instant(mu.get("updated_at") or mu.get("selected_at") or mu.get("occurred_at"))
        ts_val = mu_dt.timestamp() if mu_dt is not None else None
        sref = str(mu.get("source_ref") or "").strip()
        cite_kw = {"citeable_id": cite_map[sref]} if sref and sref in cite_map else {}
        if kind not in best_by_kind:
            kind_order.append(kind)
            best_by_kind[kind] = (ts_val, idx, clean_summary, cite_kw)
        else:
            prev_ts, _prev_idx, _prev_sum, _prev_cite = best_by_kind[kind]
            if ts_val is not None and (prev_ts is None or ts_val > prev_ts):
                best_by_kind[kind] = (ts_val, idx, clean_summary, cite_kw)

    for kind in kind_order:
        _ts, _idx, clean_summary, cite_kw = best_by_kind[kind]
        tag = WAVE_A1_EPISTEMIC_TAGS[kind]
        if kind == "shared_wishlist":
            pretext.append(
                {
                    "focus_kind": "shared_wishlist",
                    "text": f"{tag} 之前一起随口聊过的轻畅想：{clean_summary}",
                    **cite_kw,
                }
            )
        elif kind == "personal_longing":
            inner.append(
                {
                    "focus_kind": "personal_longing",
                    "text": f"{tag} 最近心里悄悄萌芽的小念头：{clean_summary}",
                    **cite_kw,
                }
            )
        elif kind == "cherished_object":
            pretext.append(
                {
                    "focus_kind": "cherished_object",
                    "text": f"{tag} 常伴身边的旧物、礼物或小家伙：{clean_summary}",
                    **cite_kw,
                }
            )
        elif kind == "relational_norms":
            inner.append(
                {
                    "focus_kind": "relational_norms",
                    "text": f"{tag} 两人自然处出来的相处分寸与小默契：{clean_summary}",
                    **cite_kw,
                }
            )
        elif kind == "self_narrative":
            inner.append(
                {
                    "focus_kind": "self_narrative",
                    "text": f"{tag} 最近从亲历小事里重新看清自己的地方：{clean_summary}",
                    **cite_kw,
                }
            )
    return WaveA1SpotlightUnderstandings(inner=inner, pretext=pretext)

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
        occ_dt = _instant(
            item.get("occurred_to")
            or item.get("occurred_from")
            or item.get("occurred_at")
            or item.get("settled_at")
        )
        if is_lived_experience and today_local is not None:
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
        granularity_tier = "recent_verbatim"
        if is_lived_experience and occ_dt is not None and logical_time is not None:
            granularity_tier, age_days = classify_autobiographical_granularity(
                occ_dt,
                as_of=logical_time,
            )
            if granularity_tier in {"medium_gist", "distant_hazy"}:
                tone_hint = str(
                    item.get("emotional_tone")
                    or item.get("feeling_residue")
                    or item.get("impression_residue")
                    or ""
                ).strip() or None
                clean_text = render_autobiographical_granularity_text(
                    clean_text,
                    tier=granularity_tier,
                    age_days=age_days,
                    emotional_tone=tone_hint,
                    is_factual_anchor=False,
                )
        if granularity_tier == "recent_verbatim" and len(clean_text) > 165:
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
                "granularity_tier": granularity_tier,
            }
        )
    prehistory_flash: str | None = None
    if parsed_prehistory:
        primary = next((p for p in parsed_prehistory if not p["is_shared"]), parsed_prehistory[0])
        primary_text = str(primary["clean_text"])
        status_tag = str(primary["status_tag"])
        primary_tier = str(primary.get("granularity_tier") or "recent_verbatim")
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
        if primary_tier == "distant_hazy":
            prehistory_flash = (
                f"脑海顺带闪过的旧事：{body_text}"
                f"（{status_tag}，细节已有些模糊，如记不太准也可诚实说记不清或顺口问回来，是否提起完全由你决定）"
            )
        else:
            prehistory_flash = (
                f"脑海顺带闪过的旧事：{body_text}"
                f"（{status_tag}，仅心头自然闪回，是否顺势提起完全由你决定）"
            )
    self_flash_lines: list[str] = []
    if isinstance(materials, Mapping):
        recent_tail: list[str] = [t for t in companion_texts[-8:] if isinstance(t, str) and t.strip()]
        if not recent_tail:
            recent_tail = [
                str(row.get("text") or "").strip()
                for row in _material_entries(materials, "recent_dialogue")[-8:]
                if isinstance(row, Mapping) and str(row.get("text") or "").strip()
            ]
        seen_self_flashes: set[str] = set()
        for mu in _material_entries(materials, "memory_understandings"):
            if (
                not isinstance(mu, Mapping)
                or mu.get("privacy_class") == "withhold"
                or mu.get("status") not in {None, "active"}
            ):
                continue
            kind = _classify_wave_a1_facet(str(mu.get("facet") or ""))
            if kind not in {"personal_longing", "cherished_object", "self_narrative"}:
                continue
            mu_sum = str(mu.get("summary") or "").strip()
            if not mu_sum or _is_corrupted_sampling_text(mu_sum):
                continue
            clean_mu = _format_natural_first_person_summary(mu_sum, max_chars=68)
            if not clean_mu or clean_mu in seen_self_flashes:
                continue
            if recent_tail and _recent_novelty_ratio(clean_mu, recent_tail) < 0.45:
                continue
            seen_self_flashes.add(clean_mu)
            tag = WAVE_A1_EPISTEMIC_TAGS[kind]
            if kind == "personal_longing":
                self_flash_lines.append(
                    f"脑海顺带闪过的旧事：{tag} {clean_mu}"
                    "（只是最近动过心的小愿望，不是已定计划或承诺，是否提起或悄悄放着由你决定）"
                )
            elif kind == "cherished_object":
                self_flash_lines.append(
                    f"脑海顺带闪过的旧事：{tag} {clean_mu}"
                    "（常伴身边的旧物、礼物或小家伙，仅心头自然闪回，是否顺势提起完全由你决定）"
                )
            else:
                self_flash_lines.append(
                    f"脑海顺带闪过的旧事：{tag} {clean_mu}"
                    "（从亲历小事里悟出的动态自我认识，非固定标签、可随新经历修正，是否提起由你决定）"
                )
    if not prehistory_flash and not self_flash_lines:
        return None
    if prehistory_flash and not self_flash_lines:
        return prehistory_flash
    flash_pool = ([prehistory_flash] if prehistory_flash else []) + self_flash_lines
    rot_time = (
        logical_time.isoformat()
        if logical_time is not None
        else str(materials.get("logical_time") or "")
        if isinstance(materials, Mapping)
        else ""
    )[:13]
    rot_key = f"{rot_time}:{len(seen_clean_texts)}:{len(companion_texts)}"
    rot_idx = int.from_bytes(hashlib.sha256(rot_key.encode("utf-8")).digest()[:2], "big")
    return flash_pool[rot_idx % len(flash_pool)]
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
_CN_WEEKDAY_MAP: dict[str, int] = {
    "一": 0,
    "二": 1,
    "三": 2,
    "四": 3,
    "五": 4,
    "六": 5,
    "日": 6,
    "天": 6,
    "末": 5,
}
_CN_SMALL_INT_MAP: dict[str, int] = {
    "一": 1,
    "两": 2,
    "二": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}


def _parse_cn_or_ascii_int(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    if token in _CN_SMALL_INT_MAP:
        return _CN_SMALL_INT_MAP[token]
    if token.startswith("十") and len(token) == 2 and token[1] in _CN_SMALL_INT_MAP:
        return 10 + _CN_SMALL_INT_MAP[token[1]]
    if token.endswith("十") and len(token) == 2 and token[0] in _CN_SMALL_INT_MAP:
        return _CN_SMALL_INT_MAP[token[0]] * 10
    if len(token) == 3 and token[1] == "十" and token[0] in _CN_SMALL_INT_MAP and token[2] in _CN_SMALL_INT_MAP:
        return _CN_SMALL_INT_MAP[token[0]] * 10 + _CN_SMALL_INT_MAP[token[2]]
    return None


def _resolve_prospective_date_anchor(
    text: str, spoken_date: date | None, now_date: date | None
) -> tuple[int | None, str]:
    """Match prospective time expressions spoken on `spoken_date` against `now_date`."""
    if not text or spoken_date is None or now_date is None or spoken_date > now_date:
        return (None, "")
    days_ago = (now_date - spoken_date).days
    candidates: list[date] = []
    for kw, offset in (
        ("大后天", 3),
        ("后天", 2),
        ("明天", 1),
        ("明早", 1),
        ("明晚", 1),
        ("明日", 1),
        ("一周后", 7),
        ("下周今天", 7),
    ):
        if kw in text:
            candidates.append(spoken_date + timedelta(days=offset))
    for m_days in re.finditer(r"(\d+|[一二三四五六七八九十两]{1,3})天后", text):
        n_days = _parse_cn_or_ascii_int(m_days.group(1))
        if n_days is not None and 1 <= n_days <= 30:
            candidates.append(spoken_date + timedelta(days=n_days))
    spoken_monday = spoken_date - timedelta(days=spoken_date.weekday())
    for m_wd in re.finditer(r"(下下周|下周|下礼拜|下星期|这周|本周|周|礼拜|星期)([一二三四五六日天末])", text):
        prefix, wd_ch = m_wd.group(1), m_wd.group(2)
        wd = _CN_WEEKDAY_MAP.get(wd_ch)
        if wd is None:
            continue
        if prefix == "下下周":
            candidates.append(spoken_monday + timedelta(days=14 + wd))
        elif prefix in {"下周", "下礼拜", "下星期"}:
            candidates.append(spoken_monday + timedelta(days=7 + wd))
        elif prefix in {"这周", "本周"}:
            candidates.append(spoken_monday + timedelta(days=wd))
        else:
            cand = spoken_monday + timedelta(days=wd)
            if cand < spoken_date:
                cand += timedelta(days=7)
            candidates.append(cand)
    for m_md in re.finditer(r"(?<![第几0-9])(?:(\d{1,2})月)?(\d{1,2})[号日](?![楼门线桌码口室厅])", text):
        m_str, d_str = m_md.group(1), m_md.group(2)
        day_num = int(d_str)
        if not 1 <= day_num <= 31:
            continue
        try:
            if m_str:
                mon = int(m_str)
                if 1 <= mon <= 12:
                    cand = date(spoken_date.year, mon, day_num)
                    if cand < spoken_date and (spoken_date - cand).days > 180:
                        cand = date(spoken_date.year + 1, mon, day_num)
                    candidates.append(cand)
            else:
                try:
                    cand = date(spoken_date.year, spoken_date.month, day_num)
                except ValueError:
                    cand = spoken_date
                if cand < spoken_date:
                    next_m = spoken_date.month + 1
                    next_y = spoken_date.year + (1 if next_m > 12 else 0)
                    next_m = 1 if next_m > 12 else next_m
                    cand = date(next_y, next_m, day_num)
                candidates.append(cand)
        except ValueError:
            continue
    for m_iso in re.finditer(r"(20\d{2})[-/年](\d{1,2})[-/月](\d{1,2})[号日]?", text):
        try:
            candidates.append(date(int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))))
        except ValueError:
            continue
    _HOLIDAY_MD: tuple[tuple[str, int, int], ...] = (
        ("元旦", 1, 1),
        ("情人节", 2, 14),
        ("妇女节", 3, 8),
        ("劳动节", 5, 1),
        ("五一", 5, 1),
        ("儿童节", 6, 1),
        ("六一", 6, 1),
        ("国庆", 10, 1),
        ("双十一", 11, 11),
        ("平安夜", 12, 24),
        ("圣诞", 12, 25),
        ("跨年", 12, 31),
    )
    for h_name, h_m, h_d in _HOLIDAY_MD:
        if h_name in text:
            try:
                cand = date(spoken_date.year, h_m, h_d)
                if cand < spoken_date:
                    cand = date(spoken_date.year + 1, h_m, h_d)
                candidates.append(cand)
            except ValueError:
                continue
    yesterday = now_date - timedelta(days=1)
    tomorrow = now_date + timedelta(days=1)
    if any(c == now_date for c in candidates) and spoken_date < now_date:
        return (0, f"[今日到点｜他{days_ago}天前曾提过今天]")
    if any(c == yesterday for c in candidates) and spoken_date < yesterday:
        return (1, f"[昨日刚过｜他{days_ago}天前曾提过昨天]")
    if any(c == tomorrow for c in candidates) and spoken_date <= now_date:
        return (2, f"[明日将至｜他{days_ago}天前曾提过明天]")
    return (None, "")


def _extract_prospective_anchor_clause(
    text: str, spoken_date: date | None, now_date: date | None
) -> str:
    """Narrow multi-sentence counterpart remarks to the prospective schedule clause when due."""
    if not text or spoken_date is None or now_date is None:
        return text
    segments = [
        seg.strip()
        for seg in re.split(r"[？?！!。；;\n]+", text)
        if seg.strip()
    ]
    if len(segments) <= 1:
        segments = [
            seg.strip()
            for seg in re.split(r"[，,]+", text)
            if seg.strip()
        ]
    if len(segments) <= 1:
        cleaned = re.sub(
            r"^(?:对了|话说|顺便说一句|顺便说下|顺便一提|另外|那个|还有|嗯)[，,、\s]*",
            "",
            text,
        ).strip()
        return cleaned or text
    for idx, seg in enumerate(segments):
        due_rank, _ = _resolve_prospective_date_anchor(seg, spoken_date, now_date)
        if due_rank is not None:
            joined = "，".join(segments[idx:]).strip()
            cleaned = re.sub(
                r"^(?:对了|话说|顺便说一句|顺便说下|顺便一提|另外|那个|还有|嗯)[，,、\s]*",
                "",
                joined,
            ).strip()
            return cleaned or joined
    return text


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
                or item.get("counterpart_utterance") is True
                or str(item.get("subject_ref") or "").startswith(("user:", "counterpart"))
            ):
                candidates.append(item)
    if isinstance(materials, Mapping):
        rem = materials.get("remembered_material")
        if isinstance(rem, list):
            for item in rem:
                if not isinstance(item, Mapping):
                    continue
                subj_r = str(item.get("subject_ref") or "")
                txt_r = str(item.get("source_excerpt") or item.get("text") or "")
                if (
                    item.get("source_slice") == "relevant_facts"
                    or subj_r.startswith(("user:", "counterpart"))
                    or txt_r.startswith("他：")
                ):
                    candidates.append(item)
                elif isinstance(item.get("source_excerpts"), list):
                    for ex in item["source_excerpts"]:
                        if not isinstance(ex, Mapping):
                            continue
                        ex_subj = str(ex.get("subject_ref") or "")
                        ex_spk = str(ex.get("speaker_ref") or "")
                        ex_txt = str(ex.get("text") or "").strip()
                        if (
                            ex_subj.startswith(("user:", "counterpart"))
                            or ex_spk.startswith(("user:", "counterpart"))
                            or ex_txt.startswith("他：")
                        ) and ex_txt:
                            candidates.append(
                                {
                                    "subject_ref": ex_subj or ex_spk or "counterpart",
                                    "predicate_code": str(item.get("cue_kind") or "memory.recalled"),
                                    "occurred_at": item.get("updated_at") or item.get("reviewed_at"),
                                    "text": ex_txt,
                                    "privacy_ceiling": item.get("privacy_ceiling"),
                                }
                            )
    visible_cp_tail: list[str] = []
    past_dialogue_candidates: list[Mapping[str, object]] = []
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
        for row in rd_rows:
            if isinstance(row, Mapping) and str(row.get("speaker") or "") == "counterpart":
                t = str(row.get("text") or "").strip().replace("\n", " ")
                if len(t) >= 4 and not t.startswith("[CQ:"):
                    past_dialogue_candidates.append(
                        {
                            "subject_ref": "counterpart",
                            "predicate_code": "dialogue.utterance",
                            "occurred_at": row.get("occurred_at"),
                            "text": t,
                            "_from_dialogue": True,
                        }
                    )
    candidates.extend(past_dialogue_candidates)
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
                    portrait_notes.append(_clip_narrative_clause(mu_sum, 78))
            elif facet == "prospective_concern" or facet.startswith("prospective"):
                if len(prospective_notes) < 2:
                    prospective_notes.append(_clip_narrative_clause(mu_sum, 78))
    if not candidates and not portrait_notes and not prospective_notes:
        return None
    companion_texts = (
        _extract_companion_chat_texts(materials) if isinstance(materials, Mapping) else ()
    )
    zone = ZoneInfo("Asia/Shanghai")
    now_local_date = logical_time.astimezone(zone).date() if logical_time is not None else None
    due_snippets: list[tuple[int, int, str]] = []
    primary_snippets: list[str] = []
    followed_snippets: list[str] = []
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
            .removeprefix("他：")
            .strip()
            .rstrip("。；; ")
            .replace("\n", " ")
            .replace("。", "，")
            .replace("；", "，")
        )
        if not clean or clean in seen_texts:
            continue
        pred = str(item.get("predicate_code") or "").strip()
        is_baseline = bool(
            pred
            and (
                pred in _BASELINE_COUNTERPART_FACT_PREDICATES
                or pred.startswith(("preference.", "routine.", "identity."))
            )
        )
        is_dynamic = not is_baseline
        raw_ts = (
            item.get("occurred_at")
            or item.get("occurred_to")
            or item.get("occurred_from")
            or item.get("updated_at")
        )
        occ_dt = _instant(raw_ts)
        spoken_local_date = occ_dt.astimezone(zone).date() if occ_dt is not None else None
        due_rank, due_tag = _resolve_prospective_date_anchor(
            clean, spoken_local_date, now_local_date
        )
        day_diff = (
            (now_local_date - spoken_local_date).days
            if spoken_local_date is not None and now_local_date is not None
            else 999
        )
        if item.get("_from_dialogue") and day_diff < 1 and due_rank is None:
            continue
        age_prefix = ""
        if is_dynamic:
            max_days = 35 if due_rank is not None else 21
            if spoken_local_date is not None and now_local_date is not None:
                if day_diff > max_days:
                    continue
                if due_tag:
                    age_prefix = due_tag
                elif day_diff <= 0:
                    age_prefix = "[今天]"
                elif day_diff == 1:
                    age_prefix = "[昨天]"
                else:
                    age_prefix = f"[{day_diff}天前]"
            elif not pred:
                continue
        seen_texts.add(clean)
        is_tail_dup = any(clean[:12] in tail_txt for tail_txt in visible_cp_tail)
        already_followed = bool(
            companion_texts and not _is_unshared_in_companion_dialogue(clean, companion_texts)
        )
        clipped = _clip_narrative_clause(
            _extract_prospective_anchor_clause(clean, spoken_local_date, now_local_date)
            if due_rank is not None
            else clean,
            56,
        )
        formatted = f"{age_prefix}{clipped}" if age_prefix else clipped
        if due_rank is not None:
            due_snippets.append((due_rank if not already_followed else due_rank + 10, day_diff, formatted))
        elif is_baseline:
            if not is_tail_dup and len(baseline_snippets) < 3:
                baseline_snippets.append(formatted)
        elif already_followed:
            followed_snippets.append(formatted)
        elif is_tail_dup:
            tail_dup_snippets.append(formatted)
        else:
            primary_snippets.append(formatted)
    due_sorted = [s for _, _, s in sorted(due_snippets, key=lambda x: (x[0], x[1]))]
    if len(primary_snippets) > 2:
        rot_seed = hashlib.sha256(
            f"{str(logical_time)[:13]}:{len(visible_cp_tail)}".encode("utf-8")
        ).digest()
        offset = int.from_bytes(rot_seed[:2], "big") % len(primary_snippets)
        primary_snippets = primary_snippets[offset:] + primary_snippets[:offset]
    merged_dynamic = due_sorted + primary_snippets + prospective_notes
    snippets = merged_dynamic[:2]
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
    logical_time: datetime | None = None,
) -> str | None:
    now_dt = logical_time or (
        _instant(materials.get("logical_time")) if isinstance(materials, Mapping) else None
    )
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
    two_way_Dialogues: list[tuple[str, str, str, float | None]] = []
    one_way_Dialogues: list[tuple[str, str, str, float | None]] = []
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
        item_occ_dt = _instant(
            item.get("occurred_to")
            or item.get("occurred_from")
            or item.get("occurred_at")
        )
        tier = "recent_verbatim"
        age_days: float | None = None
        if item_occ_dt is not None and now_dt is not None:
            tier, age_days = classify_autobiographical_granularity(item_occ_dt, as_of=now_dt)
        elif item.get("faded_grain") is True:
            tier = "distant_hazy"
        entry_tuple = (snippet, raw_text, tier, age_days)
        if has_counterpart and has_self:
            two_way_Dialogues.append(entry_tuple)
        else:
            one_way_Dialogues.append(entry_tuple)
    chosen_entry = (
        two_way_Dialogues[0]
        if two_way_Dialogues
        else (one_way_Dialogues[0] if one_way_Dialogues else None)
    )
    if chosen_entry is not None:
        chosen_dialogue, chosen_raw_text, chosen_tier, chosen_age_days = chosen_entry
        linked_reflection = ""
        if isinstance(materials, Mapping):
            d_anchors = _extract_concrete_story_anchors(chosen_dialogue)
            for mu in _material_entries(materials, "memory_understandings"):
                if not isinstance(mu, Mapping) or mu.get("privacy_class") == "withhold":
                    continue
                if mu.get("status") not in {None, "active"}:
                    continue
                mu_facet = str(mu.get("facet") or "").strip()
                wave_a1_kind = _classify_wave_a1_facet(mu_facet)
                is_shared_wishlist = wave_a1_kind == "shared_wishlist"
                is_relational_norms = wave_a1_kind == "relational_norms"
                is_shared_cb = not is_shared_wishlist and (
                    mu_facet == "shared_callback" or mu_facet.startswith("shared")
                )
                if (
                    mu_facet == "subjective_relationship"
                    or is_shared_cb
                    or is_shared_wishlist
                    or is_relational_norms
                ):
                    mu_sum = str(mu.get("summary") or "").replace("\n", " ").strip()
                    if _is_npc_only_understanding(mu):
                        continue
                    anchor_hit = bool(d_anchors and (d_anchors & _extract_concrete_story_anchors(mu_sum)))
                    is_anchor_scoped = is_shared_cb or is_shared_wishlist
                    if mu_sum and (anchor_hit or (not is_anchor_scoped and (not d_anchors or not linked_reflection))):
                        clipped_refl = _format_natural_first_person_summary(mu_sum, max_chars=52)
                        ep_tag = WAVE_A1_EPISTEMIC_TAGS.get(wave_a1_kind or "", "")
                        linked_reflection = f"{ep_tag}{clipped_refl}" if ep_tag else clipped_refl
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
        if chosen_tier == "distant_hazy":
            faded_body = render_autobiographical_granularity_text(
                chosen_raw_text,
                tier="distant_hazy",
                age_days=chosen_age_days,
                emotional_tone=linked_reflection or None,
                is_factual_anchor=False,
            )
            return (
                f"被勾起的你们旧话头/小梗：{faded_body}"
                "（很久以前聊过的模糊印象，具体细节记不太清，可以凭大概感觉顺口问回去或由你决定是否提起）"
            )
        if chosen_tier == "medium_gist":
            medium_body = render_autobiographical_granularity_text(
                chosen_raw_text,
                tier="medium_gist",
                age_days=chosen_age_days,
                emotional_tone=linked_reflection or None,
                is_factual_anchor=False,
            )
            return (
                f"被勾起的你们旧话头/小梗：{medium_body}"
                "（前一阵聊过的大致印象，仅心头闪回，是否拿来打趣、接梗或翻旧账由你决定）"
            )
        chain_tail = f" ➔ 由此留下的体会/心意：{linked_reflection}" if linked_reflection else ""
        return (
            f"被勾起的你们旧话头/小梗：{chosen_dialogue}{chain_tail}"
            "（你们之前聊过的旧话头，仅心头闪回，是否拿来打趣、接梗或翻旧账由你决定）"
        )
    # Prioritize shared_callback / shared_wishlist / relational_norms ahead of
    # generic unresolved threads, with epistemic isolation tags, anti-repetition
    # novelty filtering, and deterministic time-bucket rotation.
    if isinstance(materials, Mapping):
        recent_comp_tail = [
            t for t in visible_diag_tail[-8:] if isinstance(t, str) and t.strip()
        ]
        dyadic_recall_pool: list[tuple[str, str]] = []
        seen_dyadic_texts: set[str] = set()
        for mu in _material_entries(materials, "memory_understandings"):
            if not isinstance(mu, Mapping) or mu.get("privacy_class") == "withhold":
                continue
            if mu.get("status") not in {None, "active"}:
                continue
            mu_facet = str(mu.get("facet") or "").strip()
            wave_a1_kind = _classify_wave_a1_facet(mu_facet)
            if wave_a1_kind == "shared_wishlist":
                recall_kind = "shared_wishlist"
            elif wave_a1_kind == "relational_norms":
                recall_kind = "relational_norms"
            elif mu_facet == "shared_callback" or mu_facet.startswith("shared"):
                recall_kind = "shared_callback"
            else:
                continue
            mu_sum = str(mu.get("summary") or "").strip()
            if not mu_sum or _is_corrupted_sampling_text(mu_sum):
                continue
            if recall_kind == "relational_norms" and _is_npc_only_understanding(mu):
                continue
            clean_cb = _format_natural_first_person_summary(mu_sum, max_chars=68)
            if not clean_cb:
                continue
            if recent_comp_tail and _recent_novelty_ratio(clean_cb, recent_comp_tail) < 0.45:
                continue
            if clean_cb not in seen_dyadic_texts:
                seen_dyadic_texts.add(clean_cb)
                dyadic_recall_pool.append((recall_kind, clean_cb))
        if dyadic_recall_pool:
            rot_key = f"{str(materials.get('logical_time') or '')[:13]}:{len(visible_diag_tail)}"
            rot_idx = int.from_bytes(hashlib.sha256(rot_key.encode("utf-8")).digest()[:2], "big")
            picked_kind, picked_cb = dyadic_recall_pool[rot_idx % len(dyadic_recall_pool)]
            if picked_kind == "shared_wishlist":
                tag = WAVE_A1_EPISTEMIC_TAGS["shared_wishlist"]
                return (
                    f"被勾起的你们旧话头/小梗：{tag} {picked_cb}"
                    "（只是两人聊过的未定畅想与轻心愿，不是已定日程或硬承诺，是否顺手提起由你决定）"
                )
            if picked_kind == "relational_norms":
                tag = WAVE_A1_EPISTEMIC_TAGS["relational_norms"]
                return (
                    f"被勾起的你们旧话头/小梗：{tag} {picked_cb}"
                    "（两人自然长出的相处分寸与小仪式，是否顺手提起或照此把握由你决定）"
                )
            return (
                f"被勾起的你们旧话头/小梗：{picked_cb}"
                "（你们之间留下的老梗或随口约定，是否顺手提起由你决定）"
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
    return None
