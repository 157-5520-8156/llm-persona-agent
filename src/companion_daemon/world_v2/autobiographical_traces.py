"""Dual-Resolution 1 autobiographical trace loader and Prompt Sandwich formatter."""

from __future__ import annotations

from functools import lru_cache
import json
from pathlib import Path
import re

DEFAULT_TRACES_PATH = (
    Path(__file__).resolve().parents[3]
    / "configs"
    / "prehistory"
    / "vivid-youth-20y"
    / "autobiographical_traces.json"
)

_HEADER = (
    "二十年自传体记忆长河（2005—2026，第一人称生活底色，全量常驻）：\n"
    "以下是你从嘉兴老街书店童年、初高中到上海华师大中文系这二十年亲历的真实日常印记。"
    "这卷长文是你脑海里的过往记忆底稿（为容纳二十年细节而浓缩记述），平时聊天时按当下心境与自己的日常说话习惯自然流露即可。"
    "仅在 my_stance 暗想而未说出口的往事切勿写入 world_claims；若要讲出未在本轮 citable_memory_shortcuts 出现的往事，先用 result_kind=\"recall\" 检索以获取 [Sxx] 引用："
)

_COMPACT_HEADER = (
    "二十年自传体记忆核心主脉络（2005—2026，第一人称生活底色，其余具体细节随话题自然联想浮现）：\n"
    "以下是你从嘉兴老街书店童年、初高中到上海华师大中文系这二十年最核心的九条人生脉络底稿，平时聊天时按当下心境与自己的日常说话习惯自然流露即可。"
)


@lru_cache(maxsize=4)
def _load_cached(resolved_path: Path) -> dict[str, object]:
    if not resolved_path.is_file():
        return {"sections": ()}
    return json.loads(resolved_path.read_text(encoding="utf-8"))


def load_autobiographical_trace_payload(path: Path | None = None) -> dict[str, object]:
    """Load the cached Resolution-1 autobiographical traces JSON payload."""
    resolved = (path or DEFAULT_TRACES_PATH).resolve()
    return _load_cached(resolved)


def flat_autobiographical_trace_facts(path: Path | None = None) -> tuple[str, ...]:
    """Return every Resolution-1 first-person trace string in chronological order."""
    payload = load_autobiographical_trace_payload(path)
    facts: list[str] = []
    for section in payload.get("sections", ()):
        if not isinstance(section, dict):
            continue
        for item in section.get("traces", ()):
            if not isinstance(item, dict):
                continue
            trace = str(item.get("trace", "")).strip()
            if trace:
                facts.append(trace)
    return tuple(facts)


_RESONANCE_DIMENSIONS: tuple[str, ...] = (
    "scene",
    "sensory_mood",
    "ccrt",
    "somatic_cost",
    "dilemma",
    "unresolved_compensation",
)

_AFFECT_STATE_RESONANCE_MAP: dict[str, tuple[tuple[str, str, str], ...]] = {
    "hurt": (
        ("story-episode:celia-arc-04", "ccrt", "affect:hurt"),
        ("story-episode:celia-arc-05", "ccrt", "affect:hurt"),
        ("story-episode:celia-arc-09", "sensory_mood", "affect:hurt"),
    ),
    "sadness": (
        ("story-episode:celia-arc-09", "sensory_mood", "affect:sadness"),
        ("story-episode:celia-arc-04", "sensory_mood", "affect:sadness"),
    ),
    "loneliness": (
        ("story-episode:celia-arc-09", "sensory_mood", "affect:loneliness"),
        ("story-episode:celia-arc-04", "sensory_mood", "affect:loneliness"),
    ),
    "anger": (
        ("story-episode:celia-arc-05", "ccrt", "affect:anger"),
        ("story-episode:celia-arc-02", "ccrt", "affect:anger"),
    ),
    "resentment": (
        ("story-episode:celia-arc-05", "dilemma", "affect:resentment"),
        ("story-episode:celia-arc-04", "dilemma", "affect:resentment"),
    ),
    "anxiety": (
        ("story-episode:celia-arc-08", "sensory_mood", "affect:anxiety"),
        ("story-episode:celia-arc-01", "dilemma", "affect:anxiety"),
        ("story-episode:celia-arc-09", "somatic_cost", "affect:anxiety"),
    ),
}

_AFFECT_DIM_TEXT_MARKERS: dict[str, tuple[str, ...]] = {
    "hurt": ("委屈", "吃亏", "闷亏", "难受", "伤", "冷落"),
    "sadness": ("难过", "低落", "心酸", "空落", "失落"),
    "loneliness": ("一个人", "孤单", "冷清", "空落", "没人"),
    "anger": ("窝火", "烦躁", "生气", "憋气", "翻脸"),
    "resentment": ("戒备", "不满", "怨气", "憋闷", "暗自较劲", "推卸"),
    "anxiety": ("焦灼", "发慌", "紧张", "紧绷", "悬着", "发紧", "担心", "手头紧"),
    "warmth": ("暖", "舒心", "踏实", "软和", "亲近"),
    "joy": ("开心", "高兴", "轻松", "松快"),
}


def causal_arc_resonance_profiles(path: Path | None = None) -> tuple[dict[str, object], ...]:
    """Return structured 6D resonance cues and <choice -> cost -> dilemma> profiles for all causal arcs."""
    payload = load_autobiographical_trace_payload(path)
    profiles: list[dict[str, object]] = []
    for arc in payload.get("causal_arcs", ()):
        if not isinstance(arc, dict):
            continue
        arc_id = str(arc.get("arc_id") or "").strip()
        title = str(arc.get("title") or "").strip()
        capstone = str(arc.get("capstone_record_id") or "").strip()
        members = tuple(
            str(r).strip()
            for r in (arc.get("member_record_ids") or ())
            if isinstance(r, str) and r.strip()
        )
        res = arc.get("resonance_profile")
        if not isinstance(res, dict):
            continue
        raw_cues = res.get("resonance_cues") if isinstance(res.get("resonance_cues"), dict) else {}
        cues_by_dim: dict[str, tuple[str, ...]] = {}
        for dim in _RESONANCE_DIMENSIONS:
            raw_list = raw_cues.get(dim)
            if dim == "sensory_mood" and not raw_list and raw_cues.get("mood"):
                raw_list = raw_cues.get("mood")
            cues_by_dim[dim] = tuple(
                str(c).strip()
                for c in (raw_list or ())
                if isinstance(c, str) and c.strip()
            )
        aftermath = str(res.get("choice_cost_aftermath") or "").strip()
        record_ids = frozenset(r for r in (capstone, *members) if r)
        if arc_id and title and aftermath:
            profiles.append(
                {
                    "arc_id": arc_id,
                    "title": title,
                    "capstone_record_id": capstone,
                    "member_record_ids": members,
                    "record_ids": record_ids,
                    "cues_by_dim": cues_by_dim,
                    "all_cues": tuple(dict.fromkeys(c for dim_cues in cues_by_dim.values() for c in dim_cues)),
                    "choice_cost_aftermath": aftermath,
                }
            )
    return tuple(profiles)


_ARC_STOP_BIGRAMS = frozenset(
    {
        "那个", "这个", "什么", "时候", "因为", "所以", "自己", "还是", "觉得", "开始",
        "后来", "一直", "现在", "当时", "已经", "如果", "虽然", "但是", "或者",
        "怎么", "没有", "不是", "就是", "为了", "之后", "之前", "其实", "真的", "有点",
        "有些", "可以", "应该", "今天", "刚才", "一次", "一个", "一样", "这么", "那么",
    }
)


def _extract_substantive_bigrams(text: str) -> set[str]:
    norm = (text or "").strip().casefold()
    runs = re.findall(r"[\u4e00-\u9fff]{2,}", norm)
    return {
        run[i : i + 2]
        for run in runs
        for i in range(max(0, len(run) - 1))
        if run[i : i + 2] not in _ARC_STOP_BIGRAMS
    }


def match_causal_arc_resonance(
    query_text: str,
    *,
    record_ids: tuple[str, ...] | frozenset[str] | set[str] = (),
    active_affect_dims: tuple[str, ...] | list[str] | set[str] = (),
    silence_gap_hours: float = 0.0,
    relational_asymmetry: bool = False,
    unresolved_texts: tuple[str, ...] | list[str] = (),
    path: Path | None = None,
) -> list[dict[str, object]]:
    """Score causal arcs by 6D structural + runtime-state resonance and record affinity."""
    norm_query = (query_text or "").strip().casefold()
    query_bigrams = _extract_substantive_bigrams(norm_query)
    norm_unresolved = "\n".join(str(u).strip() for u in unresolved_texts if isinstance(u, str) and u.strip()).casefold()
    unresolved_bigrams = _extract_substantive_bigrams(norm_unresolved)
    affect_set = {str(d).strip().casefold() for d in active_affect_dims if isinstance(d, str) and d.strip()}
    rec_set = set(record_ids)
    scored: list[dict[str, object]] = []
    for arc in causal_arc_resonance_profiles(path):
        arc_id = str(arc["arc_id"])
        cues_by_dim: dict[str, tuple[str, ...]] = arc["cues_by_dim"]  # type: ignore[assignment]
        dim_hits: dict[str, list[str]] = {}
        dim_score = 0
        text_active_dims = 0
        state_active_dims: set[str] = set()
        for dim in _RESONANCE_DIMENSIONS:
            hits: list[str] = []
            if norm_query:
                hits.extend(c for c in cues_by_dim.get(dim, ()) if c.casefold() in norm_query)
            if dim in {"unresolved_compensation", "dilemma", "scene"} and norm_unresolved:
                for c in cues_by_dim.get(dim, ()):
                    if c.casefold() in norm_unresolved and c not in hits:
                        hits.append(f"unr:{c}")
            if hits:
                text_active_dims += 1
                dim_hits[dim] = hits
                dim_score += min(2_400, sum(min(len(c.removeprefix("unr:")), 4) * 350 for c in hits))
        state_bonus = 0
        for aff_dim in affect_set:
            for target_arc_id, target_dim, label in _AFFECT_STATE_RESONANCE_MAP.get(aff_dim, ()):
                if target_arc_id == arc_id:
                    dim_hits.setdefault(target_dim, []).append(label)
                    state_active_dims.add(target_dim)
                    state_bonus += 550
        if silence_gap_hours >= 18.0 and arc_id in {"story-episode:celia-arc-04", "story-episode:celia-arc-07"}:
            dim_hits.setdefault("ccrt", []).append("state:silence_gap")
            dim_hits.setdefault("unresolved_compensation", []).append("state:silence_gap")
            state_active_dims.update(("ccrt", "unresolved_compensation"))
            state_bonus += 700 if arc_id == "story-episode:celia-arc-04" else 400
        if relational_asymmetry and arc_id in {
            "story-episode:celia-arc-04",
            "story-episode:celia-arc-05",
            "story-episode:celia-arc-07",
        }:
            dim_hits.setdefault("ccrt", []).append("state:relational_asymmetry")
            state_active_dims.add("ccrt")
            state_bonus += 600
        if unresolved_bigrams and dim_hits.get("unresolved_compensation") is None:
            arc_unr_text = (
                " ".join(cues_by_dim.get("unresolved_compensation", ()))
                + " "
                + str(arc.get("choice_cost_aftermath") or "")
            ).casefold()
            if sum(1 for bg in unresolved_bigrams if bg in arc_unr_text) >= 2:
                dim_hits.setdefault("unresolved_compensation", []).append("state:unresolved_overlap")
                state_active_dims.add("unresolved_compensation")
                state_bonus += 650

        state_bonus = min(1_350, state_bonus)
        if len(state_active_dims) >= 2 and text_active_dims == 0:
            state_bonus += 450

        if text_active_dims >= 2:
            dim_score += text_active_dims * 700
        elif text_active_dims == 1:
            dim_score += 350

        aftermath_text = str(arc.get("choice_cost_aftermath") or "").casefold()
        aftermath_overlap = [bg for bg in query_bigrams if bg in aftermath_text]
        aftermath_bonus = (
            min(1_200, len(aftermath_overlap) * 260)
            if (text_active_dims >= 1 or len(state_active_dims) >= 2 or len(aftermath_overlap) >= 3)
            else 0
        )
        record_match = bool(rec_set and (rec_set & arc["record_ids"]))  # type: ignore[operator]
        total_bp = dim_score + state_bonus + aftermath_bonus + (3_200 if record_match else 0)
        if total_bp > 0:
            scored.append(
                {
                    **arc,
                    "score_bp": min(10_000, total_bp),
                    "dim_score_bp": dim_score + state_bonus + aftermath_bonus,
                    "record_match": record_match,
                    "matched_dims": dim_hits,
                    "matched_aftermath_terms": aftermath_overlap[:4],
                }
            )
    scored.sort(key=lambda item: (-int(item["score_bp"]), -len(item["matched_dims"]), str(item["arc_id"])))
    return scored


def score_living_understandings_resonance(
    understandings: list[tuple[str, str]] | tuple[tuple[str, str], ...],
    query_text: str,
    *,
    active_affect_dims: tuple[str, ...] | list[str] | set[str] = (),
    silence_gap_hours: float = 0.0,
    relational_asymmetry: bool = False,
    unresolved_texts: tuple[str, ...] | list[str] = (),
) -> list[dict[str, object]]:
    """Rank consolidated runtime understandings across the 6 psychological resonance dimensions."""
    query_bigrams = _extract_substantive_bigrams(query_text)
    unr_bigrams = _extract_substantive_bigrams(
        "\n".join(str(u) for u in unresolved_texts if isinstance(u, str) and u.strip())
    )
    affect_set = {str(d).strip().casefold() for d in active_affect_dims if isinstance(d, str) and d.strip()}
    _mood_tokens = ("委屈", "烦躁", "冷淡", "热络", "空落", "紧绷", "心酸", "焦虑", "憋闷", "累", "熬夜", "手头紧")
    _ccrt_tokens = ("敷衍", "冷落", "戒备", "失信", "放鸽子", "拖延", "越界", "甩锅", "兜底", "分寸", "试探", "口头", "推")
    _cost_tokens = ("起初", "后来", "当时", "那次", "那回", "吃亏", "闷亏", "大吵", "冷战", "后悔", "肉疼", "翻车", "咬牙", "➔")
    _dilemma_tokens = ("既", "又", "怕", "纠结", "顾虑", "犹豫", "两难", "一面", "还是", "重蹈覆辙")
    _unr_tokens = ("还没", "悬着", "搁着", "下次", "以后", "万一", "惦记", "不敢")

    ranked: list[dict[str, object]] = []
    for idx, (facet, summary) in enumerate(understandings):
        if not summary:
            continue
        matched_dims: set[str] = set()
        score_bp = 0
        scene_hits = sum(1 for bg in query_bigrams if bg in summary)
        if scene_hits > 0:
            matched_dims.add("scene")
            score_bp += min(2_200, scene_hits * 550)
        affect_aligned = any(
            any(tok in summary for tok in _AFFECT_DIM_TEXT_MARKERS.get(aff_dim, ()))
            for aff_dim in affect_set
        )
        if affect_aligned or any(tok in summary for tok in _mood_tokens):
            matched_dims.add("sensory_mood")
            score_bp += 900 if affect_aligned else 350
        ccrt_hits = sum(1 for tok in _ccrt_tokens if tok in summary)
        if ccrt_hits > 0 or (relational_asymmetry and any(k in summary for k in ("对等", "戒备", "分寸", "态度"))):
            matched_dims.add("ccrt")
            score_bp += min(1_600, ccrt_hits * 450 + (450 if relational_asymmetry else 0))
        if silence_gap_hours >= 18.0 and any(k in summary for k in ("冷落", "晾", "回消息", "沉默", "断开", "失联")):
            matched_dims.add("ccrt")
            score_bp += 650
        cost_hits = sum(1 for tok in _cost_tokens if tok in summary)
        is_trajectory = cost_hits >= 2 or "➔" in summary or ("起初" in summary and ("后来" in summary or "如今" in summary or "现在" in summary))
        if cost_hits > 0:
            matched_dims.add("somatic_cost")
            score_bp += min(1_600, cost_hits * 400 + (700 if is_trajectory else 0))
        dilemma_hits = sum(1 for tok in _dilemma_tokens if tok in summary)
        if dilemma_hits >= 2:
            matched_dims.add("dilemma")
            score_bp += min(1_500, dilemma_hits * 400)
        unr_overlap = sum(1 for bg in unr_bigrams if bg in summary)
        if unr_overlap >= 2 or any(tok in summary for tok in _unr_tokens):
            matched_dims.add("unresolved_compensation")
            score_bp += 850 if unr_overlap >= 2 else 300
        if len(matched_dims) >= 3:
            score_bp += 900
        ranked.append(
            {
                "index": idx,
                "facet": facet,
                "summary": summary,
                "score_bp": score_bp,
                "matched_dims": sorted(matched_dims),
                "is_trajectory": is_trajectory,
            }
        )
    ranked.sort(key=lambda it: (-int(bool(it["is_trajectory"])), -int(it["score_bp"]), int(it["index"])))
    return ranked


def format_autobiographical_trace_block(
    path: Path | None = None,
    *,
    include_standalone: bool = True,
) -> str | None:
    """Format the 20-year first-person causal arcs (and optionally standalone sections) for static identity prefix."""
    payload = load_autobiographical_trace_payload(path)
    causal_arcs = payload.get("causal_arcs", ())
    standalone_sections = payload.get("standalone_sections", ())
    sections = payload.get("sections", ())

    header = _HEADER if include_standalone else _COMPACT_HEADER
    lines: list[str] = [header]
    if isinstance(causal_arcs, list) and causal_arcs:
        arc_heading = (
            "【一、贯穿二十年的九条长线因果脉络（含起承转合全细节，讲长故事或追溯前因后果时顺此展开）】"
            if include_standalone
            else "【贯穿二十年的九条核心人生脉络】"
        )
        lines.append(arc_heading)
        for arc in causal_arcs:
            if not isinstance(arc, dict):
                continue
            title = str(arc.get("title", "")).strip()
            narrative = str(arc.get("narrative_1p", "")).strip()
            if title and narrative:
                lines.append(f"- {title}：{narrative}")
        if include_standalone and isinstance(standalone_sections, list) and standalone_sections:
            lines.append("【二、二十年分期鲜活记忆全集（童年/初中/高中/大学其余百余件事全细节）】")
            for section in standalone_sections:
                if not isinstance(section, dict):
                    continue
                title = str(section.get("title", "")).strip()
                traces = section.get("traces", ())
                if not title or not isinstance(traces, list) or not traces:
                    continue
                lines.append(f"【{title}】")
                for item in traces:
                    if not isinstance(item, dict):
                        continue
                    trace = str(item.get("trace", "")).strip()
                    if trace:
                        lines.append(f"- {trace}")
        return "\n".join(lines) if len(lines) > 1 else None

    if not isinstance(sections, list) or not sections:
        return None
    for section in sections:
        if not isinstance(section, dict):
            continue
        title = str(section.get("title", "")).strip()
        traces = section.get("traces", ())
        if not title or not isinstance(traces, list) or not traces:
            continue
        lines.append(f"【{title}】")
        for item in traces:
            if not isinstance(item, dict):
                continue
            trace = str(item.get("trace", "")).strip()
            if trace:
                lines.append(f"- {trace}")
    return "\n".join(lines) if len(lines) > 1 else None
