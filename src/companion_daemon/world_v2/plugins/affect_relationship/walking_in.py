from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta
import re

from ..bus import _elapsed_phrase, _instant, _material_entries
from ..memory_atlas.disclosure_ledger import _is_unshared_in_companion_dialogue
from ...affect_decay_runtime import (
    LivingRegulationContext,
    LivingRegulationEvidence,
    _clean_evidence_summary,
    _is_conflict_distress_event,
    _is_sleep_completion_event,
)
from ...affect_math import is_late_night_rumination_hour
from ...mood_view import MOOD_LABELS

_ALL_AFFECT_DIMS: frozenset[str] = frozenset(
    {
        "hurt",
        "anger",
        "sadness",
        "loneliness",
        "anxiety",
        "resentment",
        "guilt",
        "jealousy",
        "embarrassment",
        "boredom",
        "warmth",
        "joy",
        "relief",
        "curiosity",
    }
)
_ACUTE_STAGE1_WINDOW_SECONDS = 2 * 3600
_ACUTE_STAGE1_AROUSAL_THRESHOLD_BP = 4_500
_CONTAINMENT_AROUSAL_THRESHOLD_BP = 5_000
_CONTAINMENT_WINDOW_SECONDS = 30 * 60
CONTAINMENT_TENSION_CARRYOVER_CLAUSE = (
    "这股劲上一轮压着没露出来，此刻还在心里持续憋涌着，按住不露正在耗费心力"
)
_ANCHOR_CORE_GRAMMAR_CHARS = frozenset(
    "我你他她它的了在是有不也又就都还一吗呢吧啊呀哦嗯么嘛着过没好"
)
_ANCHOR_GENERIC_BIGRAMS = frozenset(
    {
        "一个",
        "这个",
        "那个",
        "什么",
        "怎么",
        "一下",
        "就是",
        "还是",
        "可以",
        "没有",
        "不是",
        "真的",
        "觉得",
        "有点",
        "时候",
        "刚才",
        "今天",
        "明天",
        "昨天",
        "今晚",
        "昨晚",
        "明晚",
        "现在",
        "其实",
        "已经",
        "因为",
        "所以",
        "但是",
        "不过",
        "一样",
    }
)
_SEVERITY_RANK: dict[str, int] = {
    "severe": 3,
    "high": 2,
    "moderate": 1,
    "low": 0,
}


def _iter_active_affect_episodes(affect: object) -> list[Mapping[str, object]]:
    raw_entries: list[object] = []
    if isinstance(affect, Mapping):
        if isinstance(affect.get("stable_entries"), list):
            raw_entries.extend(affect["stable_entries"])
        if isinstance(affect.get("volatile_last_entry"), Mapping):
            raw_entries.append(affect["volatile_last_entry"])
        if isinstance(affect.get("items"), list):
            raw_entries.extend(affect["items"])
        if not raw_entries and (
            "components" in affect or ("dimension" in affect and "intensity_bp" in affect)
        ):
            raw_entries.append(affect)
    elif isinstance(affect, Sequence) and not isinstance(affect, (str, bytes)):
        raw_entries.extend(affect)

    active: list[Mapping[str, object]] = []
    for entry in raw_entries:
        if not isinstance(entry, Mapping):
            continue
        if entry.get("privacy_class") == "withhold":
            continue
        status = entry.get("status")
        if status not in {None, "", "active"}:
            continue
        if entry.get("closed_at"):
            continue
        active.append(entry)
    return active


def _episode_peak_arousal_bp(episode: Mapping[str, object]) -> int:
    peak = 0
    comps = episode.get("components")
    if isinstance(comps, list):
        for comp in comps:
            if not isinstance(comp, Mapping):
                continue
            dim = str(comp.get("dimension") or "").strip()
            val = comp.get("intensity_bp")
            if (
                dim in _ALL_AFFECT_DIMS
                and isinstance(val, int)
                and not isinstance(val, bool)
                and val > peak
            ):
                peak = val
    else:
        dim = str(episode.get("dimension") or "").strip()
        val = episode.get("intensity_bp")
        if (
            dim in _ALL_AFFECT_DIMS
            and isinstance(val, int)
            and not isinstance(val, bool)
            and val > peak
        ):
            peak = val
    return peak


def compute_peak_arousal_bp(affect: object) -> int:
    """Compute max active affect intensity_bp symmetrically across all 14 emotions."""
    peak = 0
    for ep in _iter_active_affect_episodes(affect):
        ep_peak = _episode_peak_arousal_bp(ep)
        if ep_peak > peak:
            peak = ep_peak
    return peak


def _normalize_appraisal_entries(appraisals: object) -> list[dict[str, object]]:
    """Normalize raw list[dict] OR compact literal-row-table appraisals into uniform dicts."""
    if isinstance(appraisals, list):
        return [dict(entry) for entry in appraisals if isinstance(entry, Mapping)]
    if isinstance(appraisals, Mapping) and isinstance(appraisals.get("columns"), list):
        cols = appraisals["columns"]
        rows: list[object] = []
        if isinstance(appraisals.get("stable_rows"), list):
            rows.extend(appraisals["stable_rows"])
        elif isinstance(appraisals.get("rows"), list):
            rows.extend(appraisals["rows"])
        if isinstance(appraisals.get("volatile_last_row"), list):
            rows.append(appraisals["volatile_last_row"])
        ref_i = cols.index("ref") if "ref" in cols else -1
        since_i = cols.index("since") if "since" in cols else -1
        read_i = cols.index("readings") if "readings" in cols else -1
        exc_i = cols.index("excerpts") if "excerpts" in cols else -1
        out: list[dict[str, object]] = []
        for row in rows:
            if not isinstance(row, list):
                continue
            hypos: list[dict[str, object]] = []
            if 0 <= read_i < len(row) and isinstance(row[read_i], list):
                for rd in row[read_i]:
                    if isinstance(rd, list) and rd and isinstance(rd[0], str) and rd[0].strip():
                        hypo: dict[str, object] = {"meaning": rd[0].strip()}
                        if len(rd) >= 4 and isinstance(rd[3], str):
                            hypo["severity"] = rd[3]
                        if len(rd) >= 3 and isinstance(rd[2], str):
                            hypo["controllability"] = rd[2]
                        if len(rd) >= 5 and isinstance(rd[4], int) and not isinstance(rd[4], bool):
                            hypo["weight_bp"] = rd[4]
                        elif len(rd) >= 2 and isinstance(rd[1], int) and not isinstance(rd[1], bool):
                            hypo["weight_bp"] = rd[1]
                        hypos.append(hypo)
                    elif isinstance(rd, Mapping) and isinstance(rd.get("meaning"), str) and rd["meaning"].strip():
                        hypos.append(dict(rd))
            excerpts: list[str] = []
            if 0 <= exc_i < len(row) and isinstance(row[exc_i], list):
                excerpts = [str(x).strip() for x in row[exc_i] if isinstance(x, str) and x.strip()]
            elif len(row) > 5 and isinstance(row[5], list):
                excerpts = [str(x).strip() for x in row[5] if isinstance(x, str) and x.strip()]
            item: dict[str, object] = {
                "hypotheses": hypos,
            }
            if 0 <= ref_i < len(row) and isinstance(row[ref_i], str):
                item["source_ref"] = row[ref_i]
            if 0 <= since_i < len(row) and isinstance(row[since_i], str):
                item["accepted_at"] = row[since_i]
            if excerpts:
                item["stimulus_excerpts"] = excerpts
            out.append(item)
        return out
    return []


def _select_primary_hypothesis_meaning(
    hypotheses: object,
    *,
    acute: bool,
) -> str | None:
    if not isinstance(hypotheses, list):
        return None
    valid: list[tuple[int, Mapping[str, object], str]] = []
    for idx, hypo in enumerate(hypotheses):
        if isinstance(hypo, Mapping):
            raw = hypo.get("meaning")
            if isinstance(raw, str) and raw.strip():
                valid.append((idx, hypo, raw.strip()))
    if not valid:
        return None
    if not acute:
        return valid[0][2][:80]

    def _acute_rank(item: tuple[int, Mapping[str, object], str]) -> tuple[int, int, int]:
        idx, hypo, _ = item
        w = hypo.get("weight_bp")
        weight = w if isinstance(w, int) and not isinstance(w, bool) else 5_000
        sev = _SEVERITY_RANK.get(str(hypo.get("severity") or "").strip().lower(), 1)
        return (-weight, -sev, idx)

    valid.sort(key=_acute_rank)
    raw_primary = valid[0][2]
    first_clause = re.split(r"[。；;]", raw_primary)[0].strip()
    if not first_clause:
        first_clause = raw_primary
    if len(first_clause) > 32 and "，" in first_clause:
        opening = first_clause.split("，", 1)[0].strip()
        if len(opening) >= 8:
            first_clause = opening
    return first_clause[:48]


def _walking_in_residue(
    appraisals: object,
    logical_time: datetime | None = None,
    *,
    affect: object = None,
    peak_arousal_bp: int | None = None,
    acute_only: bool = False,
) -> str | None:
    dict_entries = _normalize_appraisal_entries(appraisals)
    if not dict_entries:
        return None
    epoch = _instant("1970-01-01T00:00:00Z")
    ordered_entries = sorted(
        dict_entries,
        key=lambda e: _instant(e.get("accepted_at")) or epoch,  # type: ignore[arg-type, return-value]
        reverse=True,
    )
    arousal_bp = (
        int(peak_arousal_bp)
        if peak_arousal_bp is not None
        else compute_peak_arousal_bp(affect)
    )
    for entry in ordered_entries:
        accepted = _instant(entry.get("accepted_at"))
        age_seconds = (
            (logical_time - accepted).total_seconds()
            if accepted is not None and logical_time is not None
            else None
        )
        if age_seconds is not None and age_seconds > 6 * 3600:
            continue
        in_acute_stage1 = (
            arousal_bp >= _ACUTE_STAGE1_AROUSAL_THRESHOLD_BP
            and age_seconds is not None
            and 0 <= age_seconds <= _ACUTE_STAGE1_WINDOW_SECONDS
        )
        if acute_only and not in_acute_stage1:
            continue
        excerpt = None
        excerpts = entry.get("stimulus_excerpts")
        if isinstance(excerpts, list):
            for item in excerpts:
                if isinstance(item, str) and item.strip():
                    excerpt = item.strip()[:80]
                    break
        meaning = _select_primary_hypothesis_meaning(
            entry.get("hypotheses"),
            acute=in_acute_stage1,
        )
        age = (
            _elapsed_phrase(accepted, logical_time)
            if accepted is not None and logical_time is not None
            else None
        )
        age_prefix = f"（{age}）" if age and age != "刚刚" else ""
        # Acute Stage-1 raw impact (<= 2h, high arousal >= 4500bp, positive OR negative):
        # prioritize the raw stimulus excerpt directly without rationalized reappraisal caveats.
        if in_acute_stage1:
            if excerpt:
                return f"还挂着{age_prefix}：{excerpt}"
            if meaning:
                return f"还挂着{age_prefix}：{meaning}"
            continue
        if meaning and excerpt:
            return f"还挂着{age_prefix}：{excerpt} → {meaning}"
        if meaning:
            return f"还挂着{age_prefix}：{meaning}"
        if excerpt:
            return f"还挂着{age_prefix}：{excerpt}"
    return None


def _extract_content_anchors(texts: Sequence[str]) -> tuple[set[str], set[str], set[str]]:
    bigrams: set[str] = set()
    trigrams: set[str] = set()
    ascii_tokens: set[str] = set()
    for raw in texts:
        text = str(raw or "").strip()
        if not text:
            continue
        for run in re.findall(r"[\u4e00-\u9fff]{2,}", text):
            for idx in range(len(run) - 1):
                bg = run[idx : idx + 2]
                if bg in _ANCHOR_GENERIC_BIGRAMS:
                    continue
                if bg[0] in _ANCHOR_CORE_GRAMMAR_CHARS and bg[1] in _ANCHOR_CORE_GRAMMAR_CHARS:
                    continue
                bigrams.add(bg)
            for idx in range(len(run) - 2):
                tg = run[idx : idx + 3]
                non_core = sum(1 for ch in tg if ch not in _ANCHOR_CORE_GRAMMAR_CHARS)
                if non_core >= 2:
                    trigrams.add(tg)
        for tok in re.findall(r"[A-Za-z0-9]{3,}", text):
            ascii_tokens.add(tok.lower())
    return bigrams, trigrams, ascii_tokens


def project_containment_tension_carryover(
    *,
    affect: object,
    appraisals: object = None,
    recent_dialogue: object = None,
    recent_self_experiences: object = None,
    logical_time: datetime | None = None,
    window_minutes: float = 30.0,
    arousal_threshold_bp: int = _CONTAINMENT_AROUSAL_THRESHOLD_BP,
) -> str | None:
    """Read-only, valence-neutral physiological tension carryover when high affect remained un-vented.

    Triggers symmetrically across all 14 emotions (positive OR negative) when:
      1. Peak active affect intensity_bp >= arousal_threshold_bp (default 5000bp),
      2. Companion sent a recent reply within <= window_minutes (default 30 min) before
         logical_time (and not before the high-arousal episode opened),
      3. That recent reply window matched < 2 content 2-gram/3-gram anchors from the
         active affect/appraisal stimulus cause (emotion stayed held in / un-discharged).
    """
    if logical_time is None:
        return None
    active_episodes = _iter_active_affect_episodes(affect)
    high_episodes = [
        ep for ep in active_episodes if _episode_peak_arousal_bp(ep) >= arousal_threshold_bp
    ]
    if not high_episodes:
        return None

    episode_onset_dts: list[datetime] = []
    high_appraisal_refs: set[str] = set()
    high_cluster_refs: set[str] = set()
    stimulus_texts: list[str] = []
    for ep in high_episodes:
        opened_dt = _instant(ep.get("opened_at"))
        if opened_dt is not None:
            episode_onset_dts.append(opened_dt)
        for key in ("stimulus_excerpt", "cause_summary", "trigger_summary", "summary"):
            val = ep.get(key)
            if isinstance(val, str) and val.strip():
                stimulus_texts.append(val.strip())
        raw_excs = ep.get("stimulus_excerpts")
        if isinstance(raw_excs, list):
            for ex in raw_excs:
                if isinstance(ex, str) and ex.strip():
                    stimulus_texts.append(ex.strip())
        for comp in ep.get("components") or ():
            if not isinstance(comp, Mapping):
                continue
            cval = comp.get("intensity_bp")
            cdim = str(comp.get("dimension") or "").strip()
            if not (
                cdim in _ALL_AFFECT_DIMS
                and isinstance(cval, int)
                and not isinstance(cval, bool)
                and cval >= arousal_threshold_bp
            ):
                continue
            cref = comp.get("source_cluster_ref")
            if isinstance(cref, str) and cref.strip():
                high_cluster_refs.add(cref.strip())
            arefs = comp.get("appraisal_refs")
            if isinstance(arefs, list):
                for ref in arefs:
                    if isinstance(ref, str) and ref.strip():
                        high_appraisal_refs.add(ref.strip())

    episode_onset_dt = min(episode_onset_dts) if episode_onset_dts else None

    # Extract recent companion replies within <= window_minutes of logical_time
    dialogue_rows: list[object] = []
    if isinstance(recent_dialogue, Mapping):
        dialogue_rows = _extract_recent_dialogue_rows({"recent_dialogue": recent_dialogue})
    elif isinstance(recent_dialogue, Sequence) and not isinstance(recent_dialogue, (str, bytes)):
        dialogue_rows = list(recent_dialogue)

    window_seconds = max(60.0, float(window_minutes) * 60.0)
    from ...character_interior.fuzzy_trace_hygiene import prettify_dialogue_history_text

    recent_companion_replies: list[tuple[datetime, str]] = []
    for row in dialogue_rows:
        if not isinstance(row, Mapping):
            continue
        if row.get("speaker") != "companion":
            continue
        if row.get("delivery_state") == "unknown":
            continue
        raw_text = str(row.get("text") or "").strip()
        if not raw_text:
            continue
        row_dt = _instant(row.get("occurred_at"))
        if row_dt is None:
            continue
        delta_sec = (logical_time - row_dt).total_seconds()
        if delta_sec < 0 or delta_sec > window_seconds:
            continue
        if episode_onset_dt is not None and row_dt < episode_onset_dt:
            continue
        pretty = prettify_dialogue_history_text(raw_text)
        recent_companion_replies.append((row_dt, pretty or raw_text))

    if not recent_companion_replies:
        return None

    # Gather stimulus cause texts from linked or recent active appraisals
    appraisal_entries = _normalize_appraisal_entries(appraisals)
    matched_appraisals: list[dict[str, object]] = []
    recent_appraisals: list[dict[str, object]] = []
    for entry in appraisal_entries:
        sref = str(entry.get("source_ref") or "").strip()
        acc_dt = _instant(entry.get("accepted_at"))
        if acc_dt is not None:
            age_sec = (logical_time - acc_dt).total_seconds()
            if age_sec < 0 or age_sec > 6 * 3600:
                continue
        if high_appraisal_refs and sref and sref in high_appraisal_refs:
            matched_appraisals.append(entry)
        else:
            recent_appraisals.append(entry)

    source_appraisals = matched_appraisals if matched_appraisals else recent_appraisals
    for entry in source_appraisals:
        excerpts = entry.get("stimulus_excerpts")
        added_excerpt = False
        if isinstance(excerpts, list):
            for ex in excerpts:
                if isinstance(ex, str) and ex.strip():
                    stimulus_texts.append(ex.strip())
                    added_excerpt = True
        if not added_excerpt:
            meaning = _select_primary_hypothesis_meaning(entry.get("hypotheses"), acute=False)
            if meaning:
                stimulus_texts.append(meaning)

    # Fallback: linked or recent self experience when episode/appraisals lacked prose excerpts
    if not stimulus_texts and recent_self_experiences is not None:
        exp_rows = (
            _material_entries({"experiences": recent_self_experiences}, "experiences")
            if isinstance(recent_self_experiences, Mapping)
            else (
                list(recent_self_experiences)
                if isinstance(recent_self_experiences, Sequence)
                and not isinstance(recent_self_experiences, (str, bytes))
                else []
            )
        )
        for row in exp_rows:
            if not isinstance(row, Mapping):
                continue
            ref = str(row.get("source_ref") or row.get("experience_id") or "").strip()
            occ_dt = _instant(
                row.get("settled_at") or row.get("occurred_to") or row.get("occurred_at")
            )
            if high_cluster_refs and ref and ref in high_cluster_refs:
                pass
            elif occ_dt is not None and 0 <= (logical_time - occ_dt).total_seconds() <= 2 * 3600:
                pass
            else:
                continue
            txt = str(
                row.get("text") or row.get("what_happened") or row.get("summary") or ""
            ).strip()
            if not txt and isinstance(row.get("content"), Mapping):
                wc = row["content"].get("world_consequence")
                if isinstance(wc, Mapping) and isinstance(wc.get("environment"), Mapping):
                    txt = str(wc["environment"].get("text") or "").strip()
            if txt:
                stimulus_texts.append(txt)

    stim_2g, stim_3g, stim_ascii = _extract_content_anchors(stimulus_texts)
    if not (stim_2g or stim_3g or stim_ascii):
        return None

    reply_texts = [txt for _dt, txt in recent_companion_replies]
    rep_2g, rep_3g, rep_ascii = _extract_content_anchors(reply_texts)
    matched_anchors = (stim_2g & rep_2g) | (stim_3g & rep_3g) | (stim_ascii & rep_ascii)
    if len(matched_anchors) < 2:
        return CONTAINMENT_TENSION_CARRYOVER_CLAUSE
    return None
_CORRUPTED_SAMPLING_SUBSTRINGS: tuple[str, ...] = (
    "被摸的鼻子",
    "第三第二轮",
    "闷在筐里烂下去",
    "不回我也不硬下",
    "想不认识也没有时",
    "我到这心定了这个手位",
    "让狗血",
)


def _is_corrupted_sampling_text(text: str) -> bool:
    """Detect technical UTF-8 or high-temperature token-sampling garble only (never semantic censorship)."""
    if not text:
        return False
    if "\ufffd" in text:
        return True
    return len(re.findall(r"[\u4e00-\u9fff][,:;][\u4e00-\u9fff]", text)) >= 2 or any(
        tok in text for tok in _CORRUPTED_SAMPLING_SUBSTRINGS
    )


def _extract_recent_dialogue_rows(
    materials: Mapping[str, object] | None,
) -> list[object]:
    if not isinstance(materials, Mapping):
        return []
    rd = materials.get("recent_dialogue")
    rd_rows: list[object] = []
    if isinstance(rd, Mapping):
        for key in ("stable_turns", "volatile_tail"):
            rows = rd.get(key)
            if isinstance(rows, list):
                rd_rows.extend(rows)
        if isinstance(rd.get("volatile_last_turn"), Mapping):
            rd_rows.append(rd["volatile_last_turn"])
    elif isinstance(rd, list):
        rd_rows.extend(rd)
    return rd_rows


def _counterpart_reply_timeline(
    materials: Mapping[str, object] | None,
) -> tuple[datetime | None, tuple[datetime, ...], int]:
    rd_rows = _extract_recent_dialogue_rows(materials)
    if not rd_rows:
        return None, (), 0
    cp_dts: list[datetime] = []
    cp_cjk_recent = 0
    for r in rd_rows:
        if not isinstance(r, Mapping) or r.get("speaker") != "counterpart":
            continue
        if not str(r.get("text") or "").strip():
            continue
        dt = _instant(r.get("occurred_at"))
        if dt is not None:
            cp_dts.append(dt)
    for r in rd_rows[-6:]:
        if (
            isinstance(r, Mapping)
            and r.get("speaker") == "counterpart"
            and any("\u4e00" <= ch <= "\u9fff" for ch in str(r.get("text") or ""))
        ):
            cp_cjk_recent += 1
    latest = max(cp_dts) if cp_dts else None
    return latest, tuple(cp_dts), cp_cjk_recent


def _has_ghost_olive_branch_phrase(text: str) -> bool:
    """Legacy compatibility shim — hardcoded phrase censorship has been removed."""
    _ = text
    return False


def _contains_silence_wait_phrase(text: str) -> bool:
    """Legacy compatibility shim — hardcoded phrase censorship has been removed."""
    _ = text
    return False


def _silence_wait_superseded(
    text: str,
    entry_ts: datetime | None,
    *,
    materials: Mapping[str, object] | None,
    logical_time: datetime | None = None,
) -> bool:
    """Legacy compatibility shim — recorded impressions are never silently censored by phrase blacklists."""
    _ = (text, entry_ts, materials, logical_time)
    return False


def _strip_silence_clauses_from_text(text: str) -> str:
    """Legacy compatibility pass-through — character-authored text is never stripped by semantic blacklists."""
    return text if isinstance(text, str) else ""


def _strip_superseded_silence_wait_clauses(
    text: str,
    entry_ts: datetime | None,
    *,
    materials: Mapping[str, object] | None,
    logical_time: datetime | None = None,
) -> str:
    """Legacy compatibility pass-through — character-authored text is never stripped by semantic blacklists."""
    _ = (entry_ts, materials, logical_time)
    return text if isinstance(text, str) else ""


_PRIVATE_IMPRESSION_FOREGROUND_MAX_AGE_DAYS = 14.0
_PRIVATE_IMPRESSION_STAGE_CHANGE_MAX_AGE_DAYS = 21.0


def _is_private_impression_stale(
    entry: Mapping[str, object],
    logical_time: datetime | None,
) -> bool:
    """Read-only foreground working-memory recency fade for unrefreshed private impressions."""
    if logical_time is None:
        return False
    imp_ts = _instant(
        entry.get("last_supported") or entry.get("updated_at") or entry.get("first_seen")
    )
    if imp_ts is None:
        return False
    max_days = (
        _PRIVATE_IMPRESSION_STAGE_CHANGE_MAX_AGE_DAYS
        if entry.get("expiry_condition") == "until_relationship_stage_changes"
        else _PRIVATE_IMPRESSION_FOREGROUND_MAX_AGE_DAYS
    )
    return (logical_time - imp_ts).total_seconds() > max_days * 86_400.0


def _walking_in_impression(
    impressions: object,
    logical_time: datetime | None = None,
    *,
    materials: Mapping[str, object] | None = None,
) -> str | None:
    _ = materials
    if not isinstance(impressions, list):
        return None
    parts: list[str] = []
    seen_sums: set[str] = set()
    for entry in impressions:
        if not isinstance(entry, dict):
            continue
        status = entry.get("status")
        if status not in {None, "active"}:
            continue
        if _is_private_impression_stale(entry, logical_time):
            continue
        summary = entry.get("reflection_summary")
        if not (isinstance(summary, str) and summary.strip()):
            continue
        if _is_corrupted_sampling_text(summary):
            continue
        clean_sum = summary.strip().replace("「", "").replace("」", "")
        if clean_sum in seen_sums:
            continue
        seen_sums.add(clean_sum)
        first = _instant(entry.get("first_seen"))
        age = (
            _elapsed_phrase(first, logical_time)
            if first is not None and logical_time is not None
            else None
        )
        if age and age != "刚刚":
            parts.append(f"心里还搁着（{age}记下的）：{clean_sum[:80]}")
        else:
            parts.append(f"心里还搁着：{clean_sum[:80]}")
        if len(parts) >= 3:
            break
    if not parts:
        return None
    return "；".join(parts)

_AFFECT_CN_LABELS: dict[str, str] = {
    "hurt": "委屈/受伤",
    "anger": "恼火/生气",
    "sadness": "低落/难过",
    "loneliness": "孤单/想念",
    "anxiety": "悬心/不安",
    "resentment": "郁结/闷气",
    "guilt": "愧疚/过意不去",
    "jealousy": "吃味/介意",
    "embarrassment": "窘迫/不好意思",
    "boredom": "无聊/提不起劲",
    "warmth": "温暖/熨帖",
    "joy": "雀跃/愉快",
    "relief": "释然/松口气",
    "curiosity": "好奇/挂念",
}
_AFFECT_FELT_TEXTURE_3TIER: dict[str, tuple[str, str, str]] = {
    "hurt": (
        "心里微微发酸，有点委屈",
        "胸口发闷发酸，委屈很明显",
        "心里酸胀得厉害，委屈快压不住",
    ),
    "anger": (
        "心头有点冒火，不太痛快",
        "火气顶在心口，明显恼火",
        "气得心口发紧发烫，火气很冲",
    ),
    "sadness": (
        "心里有点发沉，兴致偏低",
        "胸口沉甸甸的，明显低落难受",
        "整个人沉得发空，难过压在心头散不开",
    ),
    "loneliness": (
        "心里有点空落落的，想找人说说话",
        "空落感挺明显，孤单挂在心头",
        "心里空得发紧，孤单和想念都很重",
    ),
    "anxiety": (
        "心里微微悬着，不太踏实",
        "心口揪着发紧，明显焦灼不安",
        "心里绷得很紧，焦躁不安难以落定",
    ),
    "resentment": (
        "心里闷着点气，不太顺心",
        "胸口憋着一股闷气，明显郁结",
        "心里堵得发沉，积着很重的闷气放不下",
    ),
    "guilt": (
        "心里有点过意不去，微感愧疚",
        "心里挂着愧疚，明显觉得亏欠",
        "心里沉甸甸地发紧，愧疚感很重",
    ),
    "jealousy": (
        "心里微微有点不是滋味，隐约介意",
        "心头酸溜溜地发紧，明显吃味介意",
        "心里酸涩得压不住，吃味和在意都很重",
    ),
    "embarrassment": (
        "脸颊微微发热，有点不好意思",
        "耳根发烫，明显窘迫放不下",
        "浑身都不自在得发烫，窘迫感很强",
    ),
    "boredom": (
        "手头提不起什么劲，略感无聊",
        "人懒洋洋地发蔫，明显无聊倦怠",
        "整个人彻底蔫着提不起劲，无聊得发慌",
    ),
    "warmth": (
        "心里微微发暖，觉得挺熨帖",
        "胸口暖融融的，暖意很明显",
        "心里满溢着踏实的暖意，整个人都松软下来",
    ),
    "joy": (
        "嘴角微微想翘，心里轻快",
        "心里亮堂雀跃，开心很明显",
        "高兴得心里直冒亮光，轻快雀跃几乎藏不住",
    ),
    "relief": (
        "肩膀微微松了点，轻舒一口气",
        "心里石头落了地，明显松快释然",
        "整个人彻底松弛下来，踏实释然感很强",
    ),
    "curiosity": (
        "心里微微勾起了点兴致，想多看看",
        "注意力被明显勾住，好奇挂在心头",
        "满心都是按捺不住的兴致与好奇，特别想弄明白",
    ),
}
# 2-tuple compatibility projection (subtle, vivid) while _felt_affect_experiential_gloss uses all 3 tiers.
_AFFECT_FELT_TEXTURE: dict[str, tuple[str, str]] = {
    dim: (tiers[0], tiers[1]) for dim, tiers in _AFFECT_FELT_TEXTURE_3TIER.items()
}
_POSITIVE_AFFECT_DIMS: frozenset[str] = frozenset(
    {"warmth", "joy", "relief", "curiosity"}
)
_NEGATIVE_REGULATION_DIMS: frozenset[str] = frozenset(
    {
        "hurt",
        "anger",
        "sadness",
        "loneliness",
        "anxiety",
        "resentment",
        "guilt",
        "jealousy",
        "embarrassment",
        "boredom",
    }
)


def _classify_understanding_subject(entry: Mapping[str, object]) -> str:
    """Classify understanding subject generically via structured subject_ref / subject_refs.

    Returns 'counterpart', 'npc', or 'unknown'. Never hardcodes single-persona proper names.
    """
    refs: list[str] = []
    sref = entry.get("subject_ref")
    if isinstance(sref, str) and sref.strip():
        refs.append(sref.strip())
    for key in ("subject_refs", "participant_refs"):
        raw_refs = entry.get(key)
        if isinstance(raw_refs, (list, tuple, set, frozenset)):
            for item in raw_refs:
                if isinstance(item, str) and item.strip():
                    refs.append(item.strip())
    if any(r.startswith(("user:", "counterpart")) for r in refs):
        return "counterpart"
    if any(r.startswith("npc:") for r in refs):
        return "npc"
    subject_kind = str(entry.get("subject_kind") or "").strip().lower()
    if subject_kind in {"user", "counterpart"}:
        return "counterpart"
    if subject_kind == "npc":
        return "npc"
    return "unknown"


def _extract_committed_material_regulation_evidences(
    *,
    recent_self_experiences: object = None,
    recently_ended_activities: object = None,
    logical_time: datetime | None = None,
    actor_ref: str = "agent:companion",
    window_hours: float = 12.0,
) -> tuple[LivingRegulationEvidence, ...]:
    """Extract strictly source-bound objective regulation evidences from committed material slices."""
    evidences: list[LivingRegulationEvidence] = []
    seen_refs: set[str] = set()
    cutoff = (
        logical_time - timedelta(hours=window_hours)
        if logical_time is not None
        else None
    )

    def _collect(rows: Sequence[object], source_kind: str) -> None:
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            if row.get("privacy_class") == "withhold":
                continue
            src_ref = str(
                row.get("source_ref")
                or row.get("accepted_event_ref")
                or row.get("settlement_event_ref")
                or row.get("experience_id")
                or row.get("occurrence_id")
                or row.get("activity_id")
                or ""
            ).strip()
            if not src_ref or src_ref in seen_refs:
                continue
            occ_dt = _instant(
                row.get("occurred_to")
                or row.get("occurred_from")
                or row.get("settled_at")
                or row.get("ended_at")
                or row.get("completed_at")
                or row.get("occurred_at")
            )
            if cutoff is not None and occ_dt is not None and occ_dt < cutoff:
                continue
            if logical_time is not None and occ_dt is not None and occ_dt > logical_time:
                continue
            raw_parts = row.get("participant_refs")
            parts = tuple(
                str(p).strip()
                for p in (raw_parts if isinstance(raw_parts, (list, tuple)) else ())
                if isinstance(p, str) and p.strip()
            )
            if parts and actor_ref not in parts:
                continue
            act_kind = str(
                row.get("activity_kind")
                or row.get("occurrence_kind")
                or row.get("kind")
                or ""
            ).strip()
            row_status = str(row.get("status") or "").strip()
            text = str(
                row.get("response_text")
                or row.get("what_happened")
                or row.get("summary")
                or row.get("text")
                or row.get("title")
                or ""
            ).strip()
            if not text and isinstance(row.get("content"), Mapping):
                text = str(row["content"].get("text") or "").strip()
            if text and _is_corrupted_sampling_text(text):
                continue
            npc_peers = tuple(p for p in parts if p.startswith("npc:"))
            ev_dt = occ_dt or logical_time or _instant("1970-01-01T00:00:00Z")
            assert ev_dt is not None
            if _is_sleep_completion_event(activity_kind=act_kind, text=text, status=row_status):
                seen_refs.add(src_ref)
                evidences.append(
                    LivingRegulationEvidence(
                        source_event_ref=src_ref,
                        source_kind=source_kind,  # type: ignore[arg-type]
                        regulation_kind="sleep_reset",
                        occurred_at=ev_dt,
                        summary=_clean_evidence_summary(text or "刚睡过一觉", max_chars=36),
                        participant_refs=parts or (actor_ref,),
                        attenuation_boost_bp=0,
                    )
                )
            elif npc_peers and not _is_conflict_distress_event(activity_kind=act_kind, text=text):
                seen_refs.add(src_ref)
                evidences.append(
                    LivingRegulationEvidence(
                        source_event_ref=src_ref,
                        source_kind=source_kind,  # type: ignore[arg-type]
                        regulation_kind="npc_social_support",
                        occurred_at=ev_dt,
                        summary=_clean_evidence_summary(text, max_chars=36) if text else "",
                        participant_refs=parts,
                        attenuation_boost_bp=3_000,
                    )
                )

    if recently_ended_activities is not None:
        _collect(
            _material_entries({"activities": recently_ended_activities}, "activities")
            if isinstance(recently_ended_activities, Mapping)
            else (recently_ended_activities if isinstance(recently_ended_activities, Sequence) and not isinstance(recently_ended_activities, (str, bytes)) else ()),
            "activity_completed",
        )
    if recent_self_experiences is not None:
        _collect(
            _material_entries({"experiences": recent_self_experiences}, "experiences")
            if isinstance(recent_self_experiences, Mapping)
            else (recent_self_experiences if isinstance(recent_self_experiences, Sequence) and not isinstance(recent_self_experiences, (str, bytes)) else ()),
            "experience_committed",
        )
    evidences.sort(key=lambda ev: (ev.occurred_at, ev.source_event_ref), reverse=True)
    return tuple(evidences)


def _extract_recent_non_conflict_solo_experience_summary(
    *,
    recent_self_experiences: object = None,
    recently_ended_activities: object = None,
    logical_time: datetime | None = None,
    actor_ref: str = "agent:companion",
    window_hours: float = 6.0,
) -> str | None:
    """Return one concise factual summary of a recent committed non-conflict experience."""
    cutoff = (
        logical_time - timedelta(hours=window_hours)
        if logical_time is not None
        else None
    )
    candidates: list[tuple[datetime, str]] = []

    def _scan(rows: Sequence[object]) -> None:
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            if row.get("privacy_class") == "withhold":
                continue
            if row.get("epistemic_status") == "intended_not_completed":
                continue
            occ_dt = _instant(
                row.get("occurred_to")
                or row.get("settled_at")
                or row.get("ended_at")
                or row.get("completed_at")
                or row.get("occurred_at")
                or row.get("occurred_from")
            )
            if cutoff is not None and occ_dt is not None and occ_dt < cutoff:
                continue
            if logical_time is not None and occ_dt is not None and occ_dt > logical_time:
                continue
            raw_parts = row.get("participant_refs")
            parts = tuple(
                str(p).strip()
                for p in (raw_parts if isinstance(raw_parts, (list, tuple)) else ())
                if isinstance(p, str) and p.strip()
            )
            if parts and actor_ref not in parts:
                continue
            act_kind = str(
                row.get("activity_kind")
                or row.get("occurrence_kind")
                or row.get("kind")
                or ""
            ).strip()
            row_status = str(row.get("status") or "").strip()
            text = str(
                row.get("response_text")
                or row.get("what_happened")
                or row.get("summary")
                or row.get("text")
                or row.get("title")
                or ""
            ).strip()
            if not text and isinstance(row.get("content"), Mapping):
                text = str(row["content"].get("text") or "").strip()
            if not text or _is_corrupted_sampling_text(text):
                continue
            if _is_sleep_completion_event(activity_kind=act_kind, text=text, status=row_status):
                continue
            if _is_conflict_distress_event(activity_kind=act_kind, text=text):
                continue
            clip = _clean_evidence_summary(text, max_chars=28).rstrip("，、。；;… ")
            if not clip:
                continue
            ev_dt = occ_dt or logical_time or _instant("1970-01-01T00:00:00Z")
            assert ev_dt is not None
            candidates.append((ev_dt, clip))

    if recent_self_experiences is not None:
        _scan(
            _material_entries({"experiences": recent_self_experiences}, "experiences")
            if isinstance(recent_self_experiences, Mapping)
            else (
                recent_self_experiences
                if isinstance(recent_self_experiences, Sequence)
                and not isinstance(recent_self_experiences, (str, bytes))
                else ()
            )
        )
    if recently_ended_activities is not None:
        _scan(
            _material_entries({"activities": recently_ended_activities}, "activities")
            if isinstance(recently_ended_activities, Mapping)
            else (
                recently_ended_activities
                if isinstance(recently_ended_activities, Sequence)
                and not isinstance(recently_ended_activities, (str, bytes))
                else ()
            )
        )
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def project_living_emotion_regulation_cue(
    *,
    dim_peak: Mapping[str, int] | None = None,
    regulation_context: LivingRegulationContext | None = None,
    recent_self_experiences: object = None,
    recently_ended_activities: object = None,
    logical_time: datetime | None = None,
    actor_ref: str = "agent:companion",
    local_timezone: str = "Asia/Shanghai",
) -> str | None:
    """Strictly objective recent somatic/circadian context for affect evaluation (N10).

    Grounded ONLY in committed sleep completion, committed NPC social company, committed
    recent experience during warm/positive momentum, or local late-night clock time.
    Never asserts emotional outcomes, never emits Japanese corner brackets, and never scripts feelings.
    """
    neg_peak = max(
        (
            val
            for dim, val in (dim_peak or {}).items()
            if str(dim) in _NEGATIVE_REGULATION_DIMS
            and isinstance(val, int)
            and not isinstance(val, bool)
        ),
        default=0,
    )
    pos_peak = max(
        (
            val
            for dim, val in (dim_peak or {}).items()
            if str(dim) in _POSITIVE_AFFECT_DIMS
            and isinstance(val, int)
            and not isinstance(val, bool)
        ),
        default=0,
    )
    overall_peak = max(neg_peak, pos_peak)
    if dim_peak is not None and overall_peak < 1_500:
        return None
    evidences: tuple[LivingRegulationEvidence, ...] = ()
    if regulation_context is not None and regulation_context.evidences:
        evidences = tuple(
            sorted(
                regulation_context.evidences,
                key=lambda ev: (ev.occurred_at, ev.source_event_ref),
                reverse=True,
            )
        )
    else:
        evidences = _extract_committed_material_regulation_evidences(
            recent_self_experiences=recent_self_experiences,
            recently_ended_activities=recently_ended_activities,
            logical_time=logical_time,
            actor_ref=actor_ref,
        )
    sleep_ev = next((ev for ev in evidences if ev.regulation_kind == "sleep_reset"), None)
    social_ev = next((ev for ev in evidences if ev.regulation_kind == "npc_social_support"), None)
    if sleep_ev is not None:
        return "刚睡过一觉"
    if social_ev is not None:
        fact_clip = _clean_evidence_summary(social_ev.summary, max_chars=28).rstrip("，、。；;… ")
        if fact_clip:
            return f"刚才跟身边人待过一阵（{fact_clip}）"
        return "刚才跟身边人待过一阵"
    if pos_peak >= 3_500 and neg_peak < 1_500:
        recent_clip = _extract_recent_non_conflict_solo_experience_summary(
            recent_self_experiences=recent_self_experiences,
            recently_ended_activities=recently_ended_activities,
            logical_time=logical_time,
            actor_ref=actor_ref,
        )
        if recent_clip:
            return f"刚才刚经历过（{recent_clip}）"
    if (
        logical_time is not None
        and overall_peak >= 2_500
        and is_late_night_rumination_hour(logical_time, local_timezone=local_timezone)
    ):
        return "眼下夜深还没睡"
    return None


def _felt_affect_experiential_gloss(
    dim_peak: Mapping[str, int],
    *,
    regulation_context: LivingRegulationContext | None = None,
    recent_self_experiences: object = None,
    recently_ended_activities: object = None,
    logical_time: datetime | None = None,
    actor_ref: str = "agent:companion",
    local_timezone: str = "Asia/Shanghai",
) -> str:
    if not dim_peak:
        return ""
    ranked = sorted(
        (
            (str(dim), val)
            for dim, val in dim_peak.items()
            if isinstance(val, int) and not isinstance(val, bool) and val >= 1500
        ),
        key=lambda kv: (-kv[1], kv[0]),
    )
    if not ranked:
        return ""
    notes: list[str] = []
    for dim, val in ranked[:2]:
        tiers = _AFFECT_FELT_TEXTURE_3TIER.get(dim)
        if tiers is None:
            continue
        tier_idx = 2 if val >= 6500 else 1 if val >= 4200 else 0
        notes.append(tiers[tier_idx])
    if not notes:
        return ""
    reg_cue: str | None = None
    if (
        regulation_context is not None
        or recent_self_experiences is not None
        or recently_ended_activities is not None
        or logical_time is not None
    ):
        reg_cue = project_living_emotion_regulation_cue(
            dim_peak=dim_peak,
            regulation_context=regulation_context,
            recent_self_experiences=recent_self_experiences,
            recently_ended_activities=recently_ended_activities,
            logical_time=logical_time,
            actor_ref=actor_ref,
            local_timezone=local_timezone,
        )
    if reg_cue:
        return f"（{'、'.join(notes)}；{reg_cue}）"
    return f"（{'、'.join(notes)}）"
def _extract_authored_relationship_note(
    entry: Mapping[str, object], *, is_npc: bool = False
) -> str | None:
    raw_signals = entry.get("recent_authored_signals")
    if not isinstance(raw_signals, (list, tuple)):
        return None
    for item in raw_signals:
        if not isinstance(item, Mapping):
            continue
        sig = str(item.get("signal_code") or "").strip()
        if not sig or not any("\u4e00" <= ch <= "\u9fff" for ch in sig):
            continue
        rat = str(item.get("rationale_code") or "").strip()
        if _is_corrupted_sampling_text(sig) or _is_corrupted_sampling_text(rat):
            continue
        sig_clean = sig.rstrip("。；，").replace("。", "，").replace("；", "，")[:72]
        rat_clean = (
            rat.rstrip("。；，").replace("。", "，").replace("；", "，")[:72]
            if any("\u4e00" <= ch <= "\u9fff" for ch in rat)
            else ""
        )
        note = (
            f"{sig_clean}（{rat_clean}）"
            if rat_clean and rat_clean not in sig_clean
            else sig_clean
        )
        if is_npc:
            subj = str(entry.get("subject_ref") or "").strip()
            return (
                f"我最近对身边人（{subj}）的感受：{note}"
                if subj
                else f"我最近对身边人的感受：{note}"
            )
        return f"我最近对我们关系的定性与感受：{note}"
    return None
def _walking_in_relational_tension(
    relationship: object,
    protagonist_npc_relationships: object = None,
    *,
    companion_texts: Sequence[str] = (),
    already_rendered_stories: str | None = None,
) -> str | None:
    _rel_stage_labels = {
        "acquaintance": "初识(acquaintance)",
        "friend": "普通朋友(friend)",
        "close_friend": "熟稔好友(close_friend)",
        "ambiguous": "心照不宣的暧昧(ambiguous)",
        "lover": "恋人(lover)",
    }
    if isinstance(relationship, Mapping) and "items" not in relationship:
        entries: list[object] = [relationship]
    else:
        entries = _material_entries({"relationship": relationship}, "relationship") if relationship is not None else []
    all_pieces: list[str] = []
    for entry in entries:
        if not isinstance(entry, Mapping) or entry.get("privacy_class") == "withhold":
            continue
        raw_stage = str(entry.get("stage") or "").strip()
        stage_prefix = (
            f"当前公开阶段={_rel_stage_labels.get(raw_stage, raw_stage)}；"
            if raw_stage
            else ""
        )
        authored_note = _extract_authored_relationship_note(entry, is_npc=False)
        vars_map = entry.get("variables") if isinstance(entry.get("variables"), Mapping) else entry
        closeness = vars_map.get("closeness_bp")
        trust = vars_map.get("trust_bp")
        reliability = vars_map.get("reliability_bp")
        repair_conf = vars_map.get("repair_confidence_bp")
        mutuality = vars_map.get("mutuality_bp")
        respect = vars_map.get("respect_bp")
        has_closeness = isinstance(closeness, int) and not isinstance(closeness, bool)
        has_rel = isinstance(reliability, int) and not isinstance(reliability, bool)
        has_rep = isinstance(repair_conf, int) and not isinstance(repair_conf, bool)
        rel_val = reliability if has_rel else 1000
        rep_val = repair_conf if has_rep else 1000
        trust_val = trust if isinstance(trust, int) and not isinstance(trust, bool) else closeness
        extra_axes: list[str] = []
        if isinstance(mutuality, int) and not isinstance(mutuality, bool):
            extra_axes.append(f"双向对等{mutuality}bp")
        if isinstance(respect, int) and not isinstance(respect, bool):
            extra_axes.append(f"尊重{respect}bp")
        extra_suffix = ("、" + "、".join(extra_axes)) if extra_axes else ""
        if authored_note:
            if has_closeness and (extra_axes or has_rel or has_rep):
                authored_note = (
                    f"{authored_note}（{stage_prefix}客观关系坐标：亲近{closeness}bp、信任{trust_val}bp、"
                    f"靠谱度{rel_val}bp、修复信心{rep_val}bp{extra_suffix}）"
                )
            all_pieces.append(authored_note)
            break
        if has_closeness:
            all_pieces.append(
                f"当前关系状态坐标：亲近{closeness}bp、信任{trust_val}bp、"
                f"靠谱度{rel_val}bp、修复信心{rep_val}bp{extra_suffix}"
            )
            break
    npc_entries = (
        _material_entries(
            {"protagonist_npc_relationships": protagonist_npc_relationships},
            "protagonist_npc_relationships",
        )
        if protagonist_npc_relationships is not None
        else []
    )
    _ = already_rendered_stories
    for npc_entry in npc_entries:
        if not isinstance(npc_entry, Mapping) or npc_entry.get("privacy_class") == "withhold":
            continue
        npc_note = _extract_authored_relationship_note(npc_entry, is_npc=True)
        if npc_note:
            if companion_texts and _is_unshared_in_companion_dialogue(npc_note, companion_texts):
                npc_note += "（所涉私下处境未在聊天提过）"
            all_pieces.append(npc_note)
            break
    if all_pieces:
        return "关系底色与近期相处：" + "｜".join(all_pieces)
    return None

def _walking_in_stage_posture(
    memory_understandings: object,
    *,
    companion_texts: Sequence[str] = (),
    materials: Mapping[str, object] | None = None,
    logical_time: datetime | None = None,
) -> str | None:
    _ = (materials, logical_time)
    if not isinstance(memory_understandings, list):
        return None
    facet_priority = {
        "private_self": 0,
        "aspirations_conflicts": 1,
        "personal_taste": 2,
        "expression_stance": 3,
        "emotional_continuity": 4,
        "subjective_relationship": 5,
    }
    candidates: list[tuple[int, int, str, str]] = []
    for idx, entry in enumerate(memory_understandings):
        if not isinstance(entry, dict):
            continue
        status = entry.get("status")
        if isinstance(status, str) and status != "active":
            continue
        raw_summary = entry.get("summary")
        if not isinstance(raw_summary, str) or not raw_summary.strip():
            continue
        if _is_corrupted_sampling_text(raw_summary):
            continue
        summary = raw_summary.strip()
        facet = entry.get("facet")
        facet_str = facet if isinstance(facet, str) else ""
        if facet_str in {
            "counterpart_portrait",
            "shared_callback",
            "relational_habit",
            "open_curiosity",
        } or facet_str.startswith(("counterpart", "shared", "relational", "curiosity")):
            continue
        subject_kind = _classify_understanding_subject(entry)
        if facet_str == "subjective_relationship" and subject_kind == "npc":
            continue
        prio = facet_priority.get(facet_str, 6)
        clean = (
            summary
            .rstrip("。；; ")
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
        )
        if len(clean) > 200:
            clean = clean[:199].rstrip("，、 ") + "…"
        if subject_kind == "counterpart":
            is_counterpart_rel = facet_str == "subjective_relationship"
        elif subject_kind == "npc":
            is_counterpart_rel = False
        else:
            is_counterpart_rel = facet_str == "subjective_relationship" and any(
                k in summary for k in ("他回我", "回我消息", "回消息", "我们", "聊天", "对方")
            )
        if not is_counterpart_rel and companion_texts:
            if _is_unshared_in_companion_dialogue(summary, companion_texts):
                clean += "（所涉私下处境未在聊天提过）"
            else:
                sub_sentences = [
                    s.strip()
                    for s in re.split(r"[。；;！？\n]+", summary)
                    if len(s.strip()) >= 8
                ]
                if len(sub_sentences) >= 2 and any(
                    _is_unshared_in_companion_dialogue(s, companion_texts)
                    for s in sub_sentences
                ):
                    clean += "（其中新近私下处境未在聊天提过）"
        candidates.append((prio, idx, facet_str, clean))
    if not candidates:
        return None
    candidates.sort(key=lambda item: (item[0], item[1]))
    deduped: list[str] = []
    seen_facets: set[str] = set()
    for _prio, _idx, facet_str, text in candidates:
        if facet_str not in seen_facets and text not in deduped:
            seen_facets.add(facet_str)
            deduped.append(text)
        if len(deduped) >= 3:
            break
    if len(deduped) < 3:
        for _prio, _idx, _facet_str, text in candidates:
            if text not in deduped:
                deduped.append(text)
            if len(deduped) >= 3:
                break
    if not deduped:
        return None
    return "近期活法与心气：" + "｜".join(deduped)
def _walking_in_relational_habit(
    memory_understandings: object,
    *,
    materials: Mapping[str, object] | None = None,
    logical_time: datetime | None = None,
) -> str | None:
    _ = (materials, logical_time)
    if not isinstance(memory_understandings, list):
        return None
    habits: list[str] = []
    for entry in memory_understandings:
        if not isinstance(entry, dict) or entry.get("privacy_class") == "withhold":
            continue
        status = entry.get("status")
        if isinstance(status, str) and status != "active":
            continue
        facet = str(entry.get("facet") or "").strip()
        if facet != "relational_habit" and not facet.startswith("relational"):
            continue
        if _classify_understanding_subject(entry) == "npc":
            continue
        raw_summary = entry.get("summary")
        if not isinstance(raw_summary, str) or not raw_summary.strip():
            continue
        if _is_corrupted_sampling_text(raw_summary):
            continue
        summary = raw_summary.strip()
        clean = (
            summary
            .rstrip("。；; ")
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
        )
        if len(clean) > 120:
            clean = clean[:119].rstrip("，、 ") + "…"
        if clean and clean not in habits:
            habits.append(clean)
        if len(habits) >= 2:
            break
    if not habits:
        return None
    return "我们平时的相处默契：" + "｜".join(habits)
def _walking_in_personal_taste(memory_understandings: object) -> str | None:
    if not isinstance(memory_understandings, list):
        return None
    tastes: list[str] = []
    for entry in memory_understandings:
        if not isinstance(entry, dict) or entry.get("privacy_class") == "withhold":
            continue
        status = entry.get("status")
        if isinstance(status, str) and status != "active":
            continue
        facet = str(entry.get("facet") or "").strip()
        if facet != "personal_taste" and not facet.startswith(("personal_taste", "aesthetic", "taste")):
            continue
        summary = entry.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            continue
        clean = (
            summary.strip()
            .rstrip("。；; ")
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
        )
        if len(clean) > 120:
            clean = clean[:119].rstrip("，、 ") + "…"
        if clean and clean not in tastes:
            tastes.append(clean)
        if len(tastes) >= 2:
            break
    if not tastes:
        return None
    return "平时自己的审美偏见与看法：" + "｜".join(tastes)
def _walking_in_open_curiosity(memory_understandings: object) -> str | None:
    if not isinstance(memory_understandings, list):
        return None
    curiosities: list[str] = []
    for entry in memory_understandings:
        if not isinstance(entry, dict) or entry.get("privacy_class") == "withhold":
            continue
        status = entry.get("status")
        if isinstance(status, str) and status != "active":
            continue
        facet = str(entry.get("facet") or "").strip()
        if facet != "open_curiosity" and not facet.startswith("curiosity"):
            continue
        summary = entry.get("summary")
        if not isinstance(summary, str) or not summary.strip():
            continue
        clean = (
            summary.strip()
            .rstrip("。；; ")
            .replace("。", "，")
            .replace("；", "，")
            .replace(";", "，")
        )
        if len(clean) > 120:
            clean = clean[:119].rstrip("，、 ") + "…"
        if clean and clean not in curiosities:
            curiosities.append(clean)
        if len(curiosities) >= 2:
            break
    if not curiosities:
        return None
    return "心里悬着的好奇/未挑明念头：" + "｜".join(curiosities)
