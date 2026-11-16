"""Conversational QQ reply shaping & opt-in 2-stage decoupled replyer (MaiBot-inspired).

Zero typos / zero typo self-correction by design. Preserves all World source
claims, ``said_as`` relationship commitment lines, non-text beats, and
role-owned silence/deferral decisions.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping, Sequence
import json
import logging
import re
from typing import Any

logger = logging.getLogger(__name__)


def _parse_json_object_tolerant(raw: str) -> dict[str, Any] | None:
    text = str(raw or "").strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            text = "\n".join(lines[1:-1]).strip()
    try:
        parsed = json.loads(text)
    except (TypeError, ValueError):
        start = text.find("{")
        if start < 0:
            return None
        try:
            parsed, _ = json.JSONDecoder().raw_decode(text[start:])
        except ValueError:
            return None
    return parsed if isinstance(parsed, dict) else None

_STICKER_TOKEN_RE = re.compile(r"^\[sticker:[^\]]+\]$")
_URL_RE = re.compile(r"https?://\S+")
_TRAILING_URL_RE = re.compile(r"https?://\S+$")
_VISIBLE_CONTENT_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]")

_OPEN_TO_CLOSE = {
    "“": "”",
    "「": "」",
    "『": "』",
    "（": "）",
    "(": ")",
    "《": "》",
    "[": "]",
    "{": "}",
}
_TOGGLE_QUOTES = frozenset({'"', "'"})
_END_PUNCTUATION = frozenset({"。", "！", "？", "!", "?", "；", ";"})
_TRAILING_ATTACH = frozenset({"”", "」", "』", '"', "'", "）", ")", "》", "~", "～", "。", "！", "？", "!", "?", "…"})


def strip_casual_trailing_period(text: str) -> str:
    """Drop a lone formal Chinese full stop at the end of a casual QQ bubble."""

    stripped = str(text or "").strip()
    if not stripped or _STICKER_TOKEN_RE.match(stripped):
        return stripped
    if not stripped.endswith("。"):
        return stripped
    # Keep playful double periods (。。), ellipses, multi-sentence blocks, or trailing URLs intact.
    if stripped.endswith("。。") or len(stripped) > 90 or stripped.count("。") >= 2:
        return stripped
    if _TRAILING_URL_RE.search(stripped[:-1]):
        return stripped
    trimmed = stripped[:-1].rstrip()
    return trimmed if trimmed else stripped


def _protected_mask(text: str) -> list[bool]:
    """Mark indices inside quotes, parens, URLs, or decimals as unbreakable."""

    n = len(text)
    masked = [False] * n
    for match in _URL_RE.finditer(text):
        for idx in range(match.start(), match.end()):
            masked[idx] = True
    for match in re.finditer(r"\d+\.\d+", text):
        for idx in range(match.start(), match.end()):
            masked[idx] = True

    stack: list[str] = []
    active_toggle: set[str] = set()
    for idx, ch in enumerate(text):
        inside = bool(stack or active_toggle)
        if ch in _TOGGLE_QUOTES:
            if ch in active_toggle:
                masked[idx] = True
                active_toggle.remove(ch)
            else:
                active_toggle.add(ch)
                masked[idx] = True
            continue
        if ch in _OPEN_TO_CLOSE:
            stack.append(_OPEN_TO_CLOSE[ch])
            masked[idx] = True
            continue
        if stack and ch == stack[-1]:
            masked[idx] = True
            stack.pop()
            continue
        if inside:
            masked[idx] = True
    return masked


def _visible_char_count(text: str) -> int:
    return len(_VISIBLE_CONTENT_RE.findall(text))


def _split_one_message(text: str, *, min_split_chars: int = 14) -> list[str]:
    cleaned = str(text or "").strip()
    if not cleaned or _STICKER_TOKEN_RE.match(cleaned) or len(cleaned) < min_split_chars:
        return [cleaned] if cleaned else []

    if "\n" in cleaned:
        raw_lines = [line.strip() for line in cleaned.splitlines() if line.strip()]
        if len(raw_lines) >= 2:
            expanded: list[str] = []
            for line in raw_lines:
                expanded.extend(_split_one_message(line, min_split_chars=min_split_chars))
            return expanded

    masked = _protected_mask(cleaned)
    n = len(cleaned)
    segments: list[str] = []
    start = 0
    idx = 0
    while idx < n:
        ch = cleaned[idx]
        if not masked[idx] and ch in _END_PUNCTUATION:
            end = idx + 1
            while end < n and (cleaned[end] in _TRAILING_ATTACH or cleaned[end].isspace()):
                end += 1
            # Do not cut right before a closing quote/paren that belonged to an enclosing span.
            piece = cleaned[start:end].strip()
            rest = cleaned[end:].strip()
            if piece and rest:
                segments.append(piece)
                start = end
                idx = end
                continue
        idx += 1
    tail = cleaned[start:].strip()
    if tail:
        segments.append(tail)

    if len(segments) <= 1:
        return [cleaned]

    # Merge tiny (<4 visible chars) standalone fragments into an adjacent bubble.
    merged: list[str] = []
    idx = 0
    while idx < len(segments):
        seg = segments[idx]
        if _visible_char_count(seg) < 4:
            if idx == 0 and idx + 1 < len(segments):
                segments[idx + 1] = f"{seg} {segments[idx + 1]}".strip()
            elif merged:
                merged[-1] = f"{merged[-1]}{seg}" if not merged[-1].endswith(("？", "！", "?", "!")) else f"{merged[-1]} {seg}"
            else:
                merged.append(seg)
        else:
            merged.append(seg)
        idx += 1
    return [item for item in merged if item]


def split_conversational_messages(
    texts: Sequence[str],
    *,
    max_bubbles: int = 4,
    min_split_chars: int = 14,
) -> tuple[str, ...]:
    """Split dense multi-sentence bubbles into natural QQ-sized bubbles within ``max_bubbles``."""

    raw_items = [str(item).strip() for item in texts if isinstance(item, str) and str(item).strip()]
    if not raw_items:
        return ()
    limit = max(len(raw_items), max_bubbles)
    expanded: list[str] = []
    for item in raw_items:
        expanded.extend(_split_one_message(item, min_split_chars=min_split_chars))
    if len(expanded) > limit:
        head = expanded[: limit - 1]
        tail = " ".join(expanded[limit - 1 :]).strip()
        expanded = [*head, tail] if tail else head
    return tuple(expanded)


def _protected_said_as_texts(expression_draft: Mapping[str, Any]) -> frozenset[str]:
    protected: set[str] = set()
    top_said_as = expression_draft.get("said_as")
    if isinstance(top_said_as, str) and top_said_as.strip():
        protected.add(top_said_as.strip())
    private_state = expression_draft.get("private_turn_state")
    if isinstance(private_state, Mapping):
        inner_said_as = private_state.get("said_as")
        if isinstance(inner_said_as, str) and inner_said_as.strip():
            protected.add(inner_said_as.strip())
    return frozenset(protected)


def post_process_expression_draft(
    expression_draft: Mapping[str, Any],
    *,
    max_bubbles: int = 4,
    trim_trailing_period: bool = True,
    split_long_bubbles: bool = True,
) -> dict[str, Any]:
    """Shape casual QQ text bubbles while preserving non-text beats and ``said_as``."""

    result = dict(expression_draft)
    if result.get("timing_choice") == "silent":
        return result
    beats = result.get("beats")
    if not isinstance(beats, list) or not beats:
        return result

    protected = _protected_said_as_texts(result)
    non_text_count = sum(
        1
        for beat in beats
        if not (isinstance(beat, Mapping) and beat.get("modality") == "text" and isinstance(beat.get("text"), str))
    )
    available_text_slots = max(0, max_bubbles - non_text_count)
    remaining_text_beats = len(beats) - non_text_count

    next_beats: list[Any] = []
    emitted_text = 0
    for beat in beats:
        if not (isinstance(beat, Mapping) and beat.get("modality") == "text" and isinstance(beat.get("text"), str)):
            next_beats.append(beat)
            continue
        remaining_text_beats -= 1
        raw_text = beat["text"].strip()
        if not raw_text:
            continue
        if raw_text in protected or _STICKER_TOKEN_RE.match(raw_text):
            next_beats.append({**dict(beat), "text": raw_text})
            emitted_text += 1
            continue

        budget_for_this = max(1, available_text_slots - emitted_text - remaining_text_beats)
        if split_long_bubbles and budget_for_this > 1:
            parts = list(split_conversational_messages((raw_text,), max_bubbles=budget_for_this))
        else:
            parts = [raw_text]
        if trim_trailing_period:
            parts = [strip_casual_trailing_period(part) for part in parts if part.strip()]
        if not parts:
            parts = [raw_text]
        extra_keys = {k: v for k, v in beat.items() if k not in {"modality", "text"}}
        for idx, part in enumerate(parts):
            item = {"modality": "text", "text": part}
            if idx == 0 and extra_keys:
                item.update(extra_keys)
            next_beats.append(item)
            emitted_text += 1

    if not next_beats:
        return result
    result["beats"] = next_beats
    return result


def _extract_recent_dialogue_tail(model_content_json: str, *, limit: int = 4) -> list[dict[str, str]]:
    try:
        parsed = json.loads(model_content_json)
    except (TypeError, ValueError):
        return []
    if not isinstance(parsed, Mapping):
        return []
    materials = parsed
    inner = parsed.get("inner_life_snapshot")
    if isinstance(inner, Mapping) and isinstance(inner.get("materials"), Mapping):
        materials = inner["materials"]
    if materials.get("contract") == "shared-string-view.1":
        from .inbound_context_window import unpack_shared_strings

        materials = unpack_shared_strings(materials)
    dialogue = materials.get("recent_dialogue")
    rows = (
        dialogue
        if isinstance(dialogue, list)
        else dialogue.get("stable_turns", [])
        if isinstance(dialogue, Mapping) and isinstance(dialogue.get("stable_turns"), list)
        else []
    )
    tail: list[dict[str, str]] = []
    for row in rows[-limit:]:
        if not isinstance(row, Mapping):
            continue
        speaker = str(row.get("speaker") or "").strip()
        text = str(row.get("text") or "").strip()
        if speaker and text:
            tail.append({"speaker": speaker, "text": text})
    return tail


def _extract_style_cues(model_content_json: str) -> dict[str, Any]:
    try:
        parsed = json.loads(model_content_json)
    except (TypeError, ValueError):
        return {}
    if not isinstance(parsed, Mapping):
        return {}
    cw = parsed.get("context_window")
    sources: list[Mapping[str, Any]] = [parsed]
    if isinstance(cw, Mapping):
        sources.append(cw)
    cues: dict[str, Any] = {}
    for key in ("spoken_style_anchors", "recent_jargon"):
        for source in sources:
            val = source.get(key)
            if val:
                cues[key] = val
                break
    return cues


def build_decoupled_replyer_messages(
    *,
    draft_messages: Sequence[str],
    world_claims: Sequence[Mapping[str, Any]],
    recent_dialogue_tail: Sequence[Mapping[str, str]],
    style_cues: Mapping[str, Any],
    max_bubbles: int = 4,
) -> list[dict[str, str]]:
    """Build Stage-2 phrasing-polish prompt keeping facts and inner stance fixed."""

    system_prompt = (
        "你是沈知栀本人在 QQ 私聊里准备把心里那句话敲出来发给对方前的最后一道口语化顺气。"
        "上面已经定好了要表达的意思、语气和全部事实依据。"
        "只做真人手机大拇指打字的口语顺气与碎句精简，去掉书面完整腔和AI哄人甜腻腔："
        "1) 像真人打字一样大胆省掉主语（我/你）和过渡连词（不过/其实/反正/所以/因为），能删掉的客套补充或末尾暖心套话直接删掉，把完整长句改成随手敲的半句、省略句；日常闲聊往往 1～2 条短气泡就够（单条很自然时就保持 1 条，不必凑两条），不凑三段式；"
        "2) 去掉复述确认对方的话（如‘你说得对XX确实…’）、刚聊过又反复用的套话口头禅（如连续回合重复‘补补元气’‘吃顿好的’）、括号里的舞台动作描写（如（揉眼睛）/(握拳)）、过度使用的‘……’和 😂/😭 表情；"
        "避免‘不是…而是…’、‘不是说…只是…’、‘综上所述’、‘值得一提的是’这类书面解释腔；"
        "3) 严格保留 locked_world_claims 中的全部事实细节，禁止新增或编造 draft_messages 与 locked_world_claims 里没有的新经历、时间、数字、已做动作或承诺；"
        "4) 只返回 JSON 对象：{\"messages\": [\"...\"]}，不超过 "
        f"{max_bubbles} 条非空短句。"
    )
    user_payload: dict[str, Any] = {
        "draft_messages": list(draft_messages),
        "recent_dialogue_tail": list(recent_dialogue_tail),
    }
    if world_claims:
        user_payload["locked_world_claims"] = list(world_claims)
    if style_cues:
        user_payload["style_cues"] = dict(style_cues)
    return [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False, separators=(",", ":"))},
    ]


async def refine_expression_draft_with_decoupled_replyer(
    *,
    expression_draft: Mapping[str, Any],
    provider: Any,
    model_content_json: str,
    temperature: float,
    max_bubbles: int = 4,
    timeout_seconds: float | None = 8.0,
) -> dict[str, Any]:
    """Run opt-in Stage-2 conversational polish on text beats, failing open to Stage 1."""

    draft = dict(expression_draft)
    if draft.get("timing_choice", "now") != "now":
        return draft
    if _protected_said_as_texts(draft):
        # Preserve explicit relationship declaration phrasing untouched.
        return draft
    beats = draft.get("beats")
    if not isinstance(beats, list) or not beats:
        return draft

    text_indices: list[int] = []
    text_values: list[str] = []
    for idx, beat in enumerate(beats):
        if (
            isinstance(beat, Mapping)
            and beat.get("modality") == "text"
            and isinstance(beat.get("text"), str)
            and beat["text"].strip()
            and not _STICKER_TOKEN_RE.match(beat["text"].strip())
        ):
            text_indices.append(idx)
            text_values.append(beat["text"].strip())
    if not text_values:
        return draft
    non_text_count = len(beats) - len(text_indices)
    max_text_slots = max(1, max_bubbles - non_text_count)

    world_claims = draft.get("world_claims")
    claims_seq = [c for c in world_claims if isinstance(c, Mapping)] if isinstance(world_claims, list) else []
    messages = build_decoupled_replyer_messages(
        draft_messages=text_values,
        world_claims=claims_seq,
        recent_dialogue_tail=_extract_recent_dialogue_tail(model_content_json),
        style_cues=_extract_style_cues(model_content_json),
        max_bubbles=max_text_slots,
    )

    try:
        from companion_daemon.llm import model_call_scope

        complete_json = getattr(provider, "complete_json", None)
        async with asyncio.timeout(timeout_seconds):
            with model_call_scope("decoupled_replyer", actor="agent:companion"):
                if callable(complete_json):
                    raw = await complete_json(messages, temperature=temperature)
                else:
                    raw = await provider.complete(messages, temperature=temperature)
        parsed = _parse_json_object_tolerant(raw) if isinstance(raw, str) else None
    except Exception as exc:
        logger.warning("decoupled replyer stage-2 skipped (failing open): %s", type(exc).__name__)
        return draft

    if not isinstance(parsed, Mapping) or not isinstance(parsed.get("messages"), list):
        return draft
    refined_texts = [
        item.strip()
        for item in parsed["messages"]
        if isinstance(item, str) and item.strip() and not _STICKER_TOKEN_RE.match(item.strip())
    ]
    if not refined_texts or len(refined_texts) > max_text_slots:
        return draft

    first_text_pos = text_indices[0]
    preserved_non_text = [
        (idx, beat) for idx, beat in enumerate(beats) if idx not in set(text_indices)
    ]
    next_beats: list[Any] = []
    inserted = False
    for idx, beat in preserved_non_text:
        if not inserted and idx > first_text_pos:
            next_beats.extend({"modality": "text", "text": text} for text in refined_texts)
            inserted = True
        next_beats.append(beat)
    if not inserted:
        next_beats.extend({"modality": "text", "text": text} for text in refined_texts)
    draft["beats"] = next_beats
    return draft
