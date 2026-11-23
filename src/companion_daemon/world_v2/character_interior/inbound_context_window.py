from collections.abc import Mapping, Sequence
from copy import deepcopy
from datetime import datetime, timedelta
import hashlib
from pathlib import Path
import re
from zoneinfo import ZoneInfo
from ..shared_string_view import unpack_shared_strings
from ..plugins.bus import _format_duration_human
from ..plugins.affect_relationship import (
    _build_attention_spotlight,
    _build_inner_continuity_narrative,
)
from ..plugins.memory_atlas import (
    _annotate_unshared_materials_and_trigger,
    _apply_faded_grain_to_prefetch_materials,
    _blur_faded_memory_text,
    _build_core_life_atlas,
    _build_memory_tree_index,
    _citable_memory_shortcuts,
    _collect_recalled_boost_refs,
    _extract_dialogue_counterpart_excerpt,
    _faded_memory_label,
    _is_faded_ordinary_memory,
    _strip_memory_boilerplate_prefix,
)
CONTRACT = "inbound-narrative-window.1"
MAX_COMPANION_UTTERANCES = 2
MAX_OVERLAP_COMPANION_UTTERANCES = 8
_DEFAULT_LOCAL_TZ = ZoneInfo("Asia/Shanghai")
_TRANSIENT_FACT_PREDICATES = frozenset(
    {
        "situation.recent",
        "activity.current",
        "location.current",
        "schedule.commitment",
        "health.condition",
    }
)
_APPRAISAL_ENUM_SUFFIX_RE = re.compile(
    r"\s*/\s*(?:user|companion|npc|situation|third_party|unknown|world|self)"
    r"\s*/\s*(?:controllable|partly_controllable|uncontrollable|unknown)"
    r"\s*/\s*(?:low|moderate|high|severe|unknown)"
)
def _has_substantive_word_chars(text: str) -> bool:
    return any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in text)
def _clean_prefetch_appraisal_text(text: str) -> str:
    cleaned = text.removeprefix("Remembered private interpretation — ").strip()
    cleaned = _APPRAISAL_ENUM_SUFFIX_RE.sub("", cleaned).strip()
    return cleaned or text
def _episode_line_bodies(text: str) -> list[str]:
    if not text.startswith("一段聊天："):
        return []
    bodies: list[str] = []
    for raw_line in text.splitlines()[1:]:
        line = raw_line.strip()
        if not line:
            continue
        if "]: " in line:
            bodies.append(line.split("]: ", 1)[1].strip())
        else:
            bodies.append(line)
    return bodies
def _enrich_relevant_facts_temporal_scope(facts: object, logical_time: object) -> None:
    if not isinstance(facts, list):
        return
    now_dt = _recorded_second(logical_time)
    if now_dt is None:
        return
    now_local_date = now_dt.astimezone(_DEFAULT_LOCAL_TZ).date()
    for f_item in facts:
        if not isinstance(f_item, dict):
            continue
        pred = f_item.get("predicate_code")
        occ_raw = f_item.get("occurred_at")
        if not isinstance(pred, str) or not pred or not isinstance(occ_raw, str):
            continue
        occ_dt = _recorded_second(occ_raw)
        if occ_dt is None:
            continue
        day_diff = (now_local_date - occ_dt.astimezone(_DEFAULT_LOCAL_TZ).date()).days
        if day_diff <= 0:
            occurred_age = "今天"
        elif day_diff == 1:
            occurred_age = "昨天"
        elif day_diff < 30:
            occurred_age = f"{day_diff}天前"
        else:
            occurred_age = f"{day_diff // 30}个月前（{day_diff}天前）"
        f_item["occurred_age"] = occurred_age
        if pred in _TRANSIENT_FACT_PREDICATES:
            f_item["temporal_scope"] = "point_in_time_situation"
            if day_diff >= 1:
                f_item["temporal_note"] = f"{occurred_age}当时的动态/处境，非今日现状"
        else:
            f_item["temporal_scope"] = "durable_trait_or_identity"
def _recorded_second(value):
    if not isinstance(value, str):
        return None
    try:
        instant = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if instant.utcoffset() is None:
        return None
    return instant.replace(microsecond=0)
def _local_hour(instant: datetime) -> int:
    if instant.utcoffset() == timedelta(0):
        return instant.astimezone(_DEFAULT_LOCAL_TZ).hour
    return instant.hour


_NON_REACTABLE_NOTICE_PREFIXES: tuple[str, ...] = (
    "qq-friend-recall:",
    "notice:",
    "qq-input-status:",
)
_SYNTHETIC_MESSAGE_ID_PREFIXES: tuple[str, ...] = (
    *_NON_REACTABLE_NOTICE_PREFIXES,
    "qq-coalesced:",
)
_REACTION_LABEL_ZH: dict[str, str] = {
    "heart": "比心",
    "haha": "笑哭",
    "wow": "惊讶",
    "sad": "难过",
    "fire": "火",
    "like": "点赞",
    "star": "星星眼",
    "bolt": "闪电",
    "ok": "OK",
    "clap": "鼓掌",
    "hug": "抱抱",
    "tear": "泪目",
    "doge": "狗头",
}
_QQ_FACE_LABEL_ZH: dict[str, str] = {
    "qq-face:5": "撇嘴",
    "qq-face:6": "害羞",
    "qq-face:13": "偷笑",
    "qq-face:14": "微笑",
    "qq-face:21": "可爱",
    "qq-face:32": "疑问",
    "qq-face:66": "爱心",
    "qq-face:76": "赞",
    "qq-face:179": "狗头",
}
_COPRESENCE_URL_RE = re.compile(r"https?://[^\s\]）】>\"']+")
_COPRESENCE_BV_RE = re.compile(r"\b(BV1[0-9A-Za-z]{9})\b")
_COPRESENCE_SHARE_CARD_RE = re.compile(
    r"\[(?:QQ)?(链接分享|音乐分享|小程序分享|卡片分享|分享|XML卡片|视频分享)[：:]([^\]]{1,260})\]"
)
_COPRESENCE_OUTBOUND_PHOTO_RE = re.compile(
    r"\[(?:一张照片|发了一张照片|照片|图片)[：:]([^\]]{1,120})\]"
)
_COPRESENCE_DEICTIC_CUES: tuple[str, ...] = (
    "这张",
    "那张",
    "这图",
    "那图",
    "截图",
    "照片",
    "表情包",
    "动图",
    "视频",
    "链接",
    "弹幕",
    "评论区",
    "画风",
    "封面",
    "配乐",
    "bgm",
    "up主",
    "刚才发",
    "里头",
    "画面",
    "那只",
    "这只",
)
_COPRESENCE_GENERIC_BIGRAMS: frozenset[str] = frozenset(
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
        "哈哈",
        "应该",
        "时候",
        "今天",
        "刚才",
        "觉得",
        "有点",
        "一样",
    }
)
_COPRESENCE_GENERIC_ASCII: frozenset[str] = frozenset(
    {"http", "https", "www", "com", "cn", "net", "org", "html", "htm", "video", "share", "item"}
)


def _is_real_qq_message_id(raw: object) -> bool:
    if not isinstance(raw, str):
        return False
    val = raw.strip()
    if not val:
        return False
    return not val.startswith(_SYNTHETIC_MESSAGE_ID_PREFIXES)


def _clip_working_memory_gist(clause: str, *, max_body: int = 46) -> str:
    """Keep immediate working-memory spotlight at human gist granularity; full details stay in materials/recall.

    Whenever clipping appends '…', balances/closes any unclosed opening brackets
    (（, (, 【, [, 「, “) in LIFO order so downstream clause splitters never
    swallow subsequent clauses.
    """
    if "：" not in clause:
        return clause
    prefix, body = clause.split("：", 1)
    if len(body) <= max_body:
        return clause
    from .fuzzy_trace_hygiene import append_ellipsis_balanced

    window = body[:max_body]
    for sep in ("。", "；", "｜", "，", "！", "？"):
        cut = window.rfind(sep)
        if cut >= max_body // 2:
            return f"{prefix}：{append_ellipsis_balanced(window[:cut])}"
    return f"{prefix}：{append_ellipsis_balanced(window)}"


def _sanitize_tail_prose(value: object, *, max_len: int = 160) -> str:
    text = " ".join(str(value or "").replace("「", "“").replace("」", "”").split()).strip()
    if len(text) <= max_len:
        return text
    return text[:max_len].rstrip()


def _sticker_label_map_from_capabilities(caps_obj: object) -> dict[str, str]:
    labels: dict[str, str] = {}
    if not isinstance(caps_obj, Mapping):
        return labels
    raw_stickers = caps_obj.get("sticker_options")
    if isinstance(raw_stickers, (list, tuple)):
        for opt in raw_stickers:
            if not isinstance(opt, Mapping):
                continue
            oid = str(opt.get("option_id") or opt.get("id") or "").strip()
            if not oid:
                continue
            raw_lbl = str(opt.get("label") or "").strip()
            short = raw_lbl.split("[", 1)[0].strip() if raw_lbl else ""
            if short:
                labels[oid] = short[:16]
    elif isinstance(raw_stickers, Mapping):
        for oid, raw_lbl in raw_stickers.items():
            if isinstance(oid, str) and oid.strip() and isinstance(raw_lbl, str):
                short = raw_lbl.split("[", 1)[0].strip()
                if short:
                    labels[oid.strip()] = short[:16]
    return labels


def _format_recallable_palette_clause(
    recallable_msgs: object,
    *,
    sticker_labels: Mapping[str, str] | None = None,
) -> str | None:
    if not isinstance(recallable_msgs, (list, tuple)) or not recallable_msgs:
        return None
    from .fuzzy_trace_hygiene import prettify_dialogue_history_text

    parts: list[str] = []
    for item in recallable_msgs[:3]:
        if not isinstance(item, Mapping):
            continue
        mid = str(item.get("message_id") or "").strip().removeprefix("qq-message:")
        if not mid:
            continue
        pretty_txt = prettify_dialogue_history_text(
            str(item.get("text") or ""),
            sticker_labels=sticker_labels,
        )
        snippet = _sanitize_tail_prose(pretty_txt, max_len=16)
        ago = item.get("sent_ago_seconds")
        ago_str = (
            f"({ago}秒前)"
            if isinstance(ago, int) and not isinstance(ago, bool) and ago >= 0
            else ""
        )
        if snippet:
            parts.append(f"{mid}“{snippet}”{ago_str}")
        else:
            parts.append(f"{mid}{ago_str}")
    if not parts:
        return None
    return (
        '撤回刚发消息：{"recall_message_id":"<ID>"}（2分钟内：'
        + " / ".join(parts)
        + "）"
    )


def _copresence_continuity_tokens(text: str) -> set[str]:
    tokens: set[str] = set()
    cleaned = text.strip()
    if not cleaned:
        return tokens
    for run in re.findall(r"[\u4e00-\u9fff]{2,}", cleaned):
        for i in range(len(run) - 1):
            bg = run[i : i + 2]
            if bg not in _COPRESENCE_GENERIC_BIGRAMS:
                tokens.add(bg)
    for word in re.findall(r"[A-Za-z0-9]{3,}", cleaned):
        low = word.lower()
        if low not in _COPRESENCE_GENERIC_ASCII:
            tokens.add(low)
    return tokens


def _match_link_perception_summary(
    *,
    url: str,
    bv_id: str,
    perception_items: Sequence[object] | None,
) -> tuple[str, str]:
    if not isinstance(perception_items, Sequence) or isinstance(perception_items, (str, bytes)):
        return "", ""
    for item in perception_items:
        if not isinstance(item, Mapping):
            continue
        item_url = str(item.get("canonical_url") or item.get("url") or "").strip()
        haystack = " ".join(
            str(item.get(k) or "")
            for k in ("canonical_url", "url", "headline", "title", "source_id", "text", "licensed_summary")
        )
        matched = bool(
            (bv_id and bv_id in haystack)
            or (url and (url in haystack or (item_url and item_url in url)))
        )
        if not matched:
            continue
        title = _sanitize_tail_prose(item.get("headline") or item.get("title") or "", max_len=60)
        summary = _sanitize_tail_prose(
            item.get("subjective_summary")
            or item.get("summary")
            or item.get("licensed_summary")
            or item.get("text")
            or "",
            max_len=120,
        )
        return title, summary
    return "", ""


def extract_shared_copresence_anchor(
    *,
    dialogue_rows: Sequence[Mapping[str, object]],
    perception_items: Sequence[object] | None = None,
    photos_i_shared: Sequence[object] | None = None,
    current_trigger_message: Mapping[str, object] | None = None,
    logical_time: datetime | None = None,
    max_turn_age: int = 6,
    max_age_seconds: int = 3600,
) -> dict[str, object] | None:
    """Strictly read-only, deterministic Shared Co-Presence Focus Anchor (Direction 7 / N15).

    Detects when counterpart & companion are actively co-viewing an inbound/outbound image,
    Bilibili/article/music link, or shared photo in the recent window, keeping a compact
    focus anchor alive for 3-6 turns until conversation naturally shifts or ages out.
    """
    from .qq_attachment_perception import match_vision_perception_summary

    timeline: list[dict[str, object]] = [
        dict(row) for row in dialogue_rows if isinstance(row, Mapping)
    ]
    if isinstance(current_trigger_message, Mapping):
        trig_text = str(current_trigger_message.get("text") or "").strip()
        trig_refs = tuple(
            str(r).strip()
            for r in (current_trigger_message.get("attachment_refs") or ())
            if isinstance(r, str) and r.strip()
        )
        trig_ts = (
            str(
                current_trigger_message.get("recorded_at")
                or current_trigger_message.get("observed_at")
                or ""
            ).strip()
            or (logical_time.isoformat() if isinstance(logical_time, datetime) else "")
        )
        trig_mid = str(
            current_trigger_message.get("reaction_target_message_id")
            or current_trigger_message.get("platform_message_id")
            or ""
        ).strip()
        already_last = False
        if timeline:
            last_row = timeline[-1]
            last_sp = str(last_row.get("speaker") or "").strip().lower()
            last_txt = str(last_row.get("text") or "").strip()
            last_refs = tuple(
                str(r).strip()
                for r in (last_row.get("attachment_refs") or ())
                if isinstance(r, str) and r.strip()
            )
            last_mid = str(
                last_row.get("reply_message_id") or last_row.get("msg_id") or ""
            ).strip()
            if last_sp in {"counterpart", "user", ""} and (
                (trig_text and last_txt == trig_text)
                or (trig_refs and bool(set(trig_refs) & set(last_refs)))
                or (trig_mid and last_mid and trig_mid == last_mid)
            ):
                already_last = True
                if trig_refs and not last_refs:
                    timeline[-1] = {**last_row, "attachment_refs": list(trig_refs)}
        if not already_last and (trig_text or trig_refs):
            timeline.append(
                {
                    "speaker": "counterpart",
                    "text": trig_text,
                    "attachment_refs": list(trig_refs),
                    "occurred_at": trig_ts,
                }
            )

    if not timeline:
        return None

    total = len(timeline)
    scan_start = max(0, total - 1 - max(0, max_turn_age))
    for idx in range(total - 1, scan_start - 1, -1):
        row = timeline[idx]
        turn_age = total - 1 - idx
        row_ts_raw = row.get("occurred_at") or row.get("recorded_at") or row.get("created_at")
        row_dt = _recorded_second(row_ts_raw) if isinstance(row_ts_raw, str) else None
        if (
            isinstance(logical_time, datetime)
            and row_dt is not None
            and (logical_time - row_dt).total_seconds() > max_age_seconds
        ):
            break

        speaker_raw = str(row.get("speaker") or "").strip().lower()
        shared_by = "companion" if speaker_raw in {"companion", "self", "assistant", "我"} else "counterpart"
        row_text = str(row.get("text") or "").strip()
        row_refs = [
            str(r).strip()
            for r in (row.get("attachment_refs") or ())
            if isinstance(r, str) and r.strip()
        ]
        image_refs = [r for r in row_refs if r.startswith("qq-attachment:image:")]

        candidate: dict[str, object] | None = None
        continuity_corpus = ""

        # 1. Inbound image / meme attachment
        if image_refs and shared_by == "counterpart":
            primary_ref = image_refs[-1]
            visual_summary = match_vision_perception_summary(
                attachment_ref=primary_ref,
                perception_items=perception_items,
                recorded_at=str(row_ts_raw) if isinstance(row_ts_raw, str) else None,
                allow_single_unscoped_fallback=(turn_age <= 1),
                max_len=140,
            )
            caption = _sanitize_tail_prose(row_text, max_len=60)
            if visual_summary and caption and caption not in visual_summary:
                focus_text = _sanitize_tail_prose(f"{visual_summary}（配文：“{caption}”）", max_len=160)
            elif visual_summary:
                focus_text = visual_summary
            elif caption:
                focus_text = _sanitize_tail_prose(f"对方发来一张图（配文：“{caption}”）", max_len=160)
            else:
                focus_text = "对方发来一张图（画面细节以已收到的视觉描述为准）"
            candidate = {
                "kind": "inbound_image",
                "shared_by": "counterpart",
                "turn_age": turn_age,
                "attachment_ref": primary_ref,
                "focus": focus_text,
            }
            if len(image_refs) > 1:
                candidate["image_count"] = len(image_refs)
            continuity_corpus = f"{visual_summary} {caption}"

        # 2. Shared video / Bilibili / QQ share card / article URL
        if candidate is None and row_text:
            bv_match = _COPRESENCE_BV_RE.search(row_text)
            url_match = _COPRESENCE_URL_RE.search(row_text)
            card_match = _COPRESENCE_SHARE_CARD_RE.search(row_text)
            if bv_match or url_match or card_match:
                bv_id = bv_match.group(1) if bv_match else ""
                url = url_match.group(0).rstrip(".,;!?，。！？；") if url_match else ""
                card_kind = card_match.group(1) if card_match else ""
                card_body = _sanitize_tail_prose(card_match.group(2), max_len=120) if card_match else ""
                low_url = url.lower()
                is_bilibili = bool(bv_id) or ("bilibili.com" in low_url) or ("b23.tv" in low_url)
                is_video = is_bilibili or any(
                    dom in low_url for dom in ("douyin.com", "youtube.com", "youtu.be", "xiaohongshu.com/discovery")
                ) or card_kind == "视频分享"
                kind = (
                    "shared_video"
                    if is_video
                    else "shared_music"
                    if card_kind == "音乐分享"
                    else "shared_link"
                )
                perc_title, perc_summary = _match_link_perception_summary(
                    url=url, bv_id=bv_id, perception_items=perception_items
                )
                plain_caption = _sanitize_tail_prose(
                    _COPRESENCE_SHARE_CARD_RE.sub("", _COPRESENCE_URL_RE.sub("", row_text)),
                    max_len=80,
                )
                title = perc_title or (card_body.split("|", 1)[0].strip()[:60] if card_body else "")
                focus_parts: list[str] = []
                if is_bilibili and not title:
                    focus_parts.append(f"B站视频({bv_id})" if bv_id else "B站视频链接")
                elif title:
                    focus_parts.append(title)
                elif card_body:
                    focus_parts.append(card_body)
                if perc_summary and perc_summary != title:
                    focus_parts.append(perc_summary[:90])
                elif plain_caption and plain_caption not in (title, card_body):
                    focus_parts.append(plain_caption)
                if not focus_parts and url:
                    focus_parts.append(url[:80])
                candidate = {
                    "kind": kind,
                    "shared_by": shared_by,
                    "turn_age": turn_age,
                    "focus": _sanitize_tail_prose(" — ".join(focus_parts), max_len=160),
                }
                if title:
                    candidate["title"] = title
                if url:
                    candidate["url"] = url[:160]
                elif bv_id:
                    candidate["url"] = f"https://www.bilibili.com/video/{bv_id}"
                continuity_corpus = " ".join(p for p in (title, perc_summary, card_body, plain_caption, bv_id) if p)

        # 3. Outbound photo shared by companion
        if candidate is None and shared_by == "companion":
            photo_match = _COPRESENCE_OUTBOUND_PHOTO_RE.search(row_text)
            photo_about = ""
            if photo_match:
                photo_about = _sanitize_tail_prose(photo_match.group(1), max_len=120)
            elif row.get("photo_ref") or row.get("media_ref") or row.get("image_ref"):
                photo_about = _sanitize_tail_prose(row_text or "刚才分享的照片", max_len=120)
            elif (
                isinstance(photos_i_shared, Sequence)
                and not isinstance(photos_i_shared, (str, bytes))
                and row_dt is not None
            ):
                for p_item in photos_i_shared:
                    if not isinstance(p_item, Mapping):
                        continue
                    p_dt = _recorded_second(p_item.get("recorded_at") or p_item.get("occurred_at"))
                    if p_dt is not None and abs((row_dt - p_dt).total_seconds()) <= 90:
                        photo_about = _sanitize_tail_prose(
                            p_item.get("about") or p_item.get("line") or p_item.get("caption") or "",
                            max_len=120,
                        )
                        break
            if photo_about:
                candidate = {
                    "kind": "outbound_photo",
                    "shared_by": "companion",
                    "turn_age": turn_age,
                    "focus": photo_about,
                }
                continuity_corpus = f"{photo_about} {row_text}"

        if candidate is None:
            continue

        # Turns 0..3 stay alive automatically (prevents 1-turn visual/link amnesia);
        # turns 4..max_turn_age stay alive only while follow-up dialogue retains continuity.
        if turn_age <= 3:
            return candidate
        recent_followups = timeline[idx + 1 :][-2:]
        recent_text = " ".join(
            str(item.get("text") or "").strip() for item in recent_followups if isinstance(item, Mapping)
        )
        recent_lower = recent_text.lower()
        anchor_tokens = _copresence_continuity_tokens(continuity_corpus)
        has_token_overlap = any(tok in recent_lower for tok in anchor_tokens)
        has_deictic = any(cue in recent_lower for cue in _COPRESENCE_DEICTIC_CUES)
        if has_token_overlap or has_deictic:
            return candidate
        # Conversation moved on cleanly after turn 3; stop surfacing stale focus.
        return None

    return None


def resolve_inbound_friend_recall_context(
    *,
    current_trigger_message: Mapping[str, object] | None,
    dialogue_rows: Sequence[Mapping[str, object]],
) -> dict[str, object] | None:
    """Resolve an inbound QQ friend_recall notice with strict epistemic honesty.

    Distinguishes:
    - unread_before_recall: recalled before seen; never fabricates content.
    - seen_before_recall: matched against exact observed text in recent dialogue.
    - original_not_in_window: recall ID known, original turn outside window; never guesses.
    """
    if not isinstance(current_trigger_message, Mapping):
        return None
    trig_text = str(current_trigger_message.get("text") or "").strip()
    platform_mid = str(current_trigger_message.get("platform_message_id") or "").strip()
    reaction_mid = str(current_trigger_message.get("reaction_target_message_id") or "").strip()
    raw_bubble_ids = current_trigger_message.get("inbound_bubble_ids")
    bubble_ids = (
        [str(b).strip() for b in raw_bubble_ids if isinstance(b, str) and b.strip()]
        if isinstance(raw_bubble_ids, (list, tuple))
        else []
    )
    is_recall_trigger = (
        "[对方撤回" in trig_text
        or platform_mid.startswith("qq-friend-recall:")
        or reaction_mid.startswith("qq-friend-recall:")
        or any(bid.startswith("qq-friend-recall:") for bid in bubble_ids)
    )
    if not is_recall_trigger:
        return None

    if "撤回前未读" in trig_text:
        return {
            "status": "unread_before_recall",
            "epistemic_note": "对方撤回了一条你还没看到内容的消息；你不知道原话写了什么，不要编造或假装看过原文。",
        }

    recalled_id = ""
    raw_reply_refs = current_trigger_message.get("reply_refs")
    if isinstance(raw_reply_refs, (list, tuple)):
        for ref in reversed(raw_reply_refs):
            if isinstance(ref, str) and ref.startswith("qq-message:"):
                recalled_id = ref.removeprefix("qq-message:").strip()
                if recalled_id:
                    break
    if not recalled_id:
        for cand in (platform_mid, reaction_mid, *reversed(bubble_ids)):
            if cand.startswith("qq-friend-recall:"):
                recalled_id = cand.removeprefix("qq-friend-recall:").strip()
                if recalled_id:
                    break

    if recalled_id:
        for row in reversed(dialogue_rows):
            if not isinstance(row, Mapping):
                continue
            sp = str(row.get("speaker") or "").strip().lower()
            if sp and sp not in {"counterpart", "user", "对方", "他"}:
                continue
            row_ids = {
                str(row.get(k) or "").strip().removeprefix("qq-message:")
                for k in ("reply_message_id", "msg_id", "platform_message_id", "message_id")
                if row.get(k)
            }
            if recalled_id not in row_ids:
                continue
            row_txt = str(row.get("text") or "").strip()
            if "[对方撤回" in row_txt:
                continue
            observed = _sanitize_tail_prose(row_txt, max_len=160)
            payload: dict[str, object] = {
                "status": "seen_before_recall",
                "recalled_message_id": recalled_id,
                "epistemic_note": "对方撤回了刚才那条你已经看到过的消息。",
            }
            if observed:
                payload["observed_text"] = observed
            if row.get("attachment_refs"):
                payload["had_attachment"] = True
            return payload

    return {
        "status": "original_not_in_window",
        **({"recalled_message_id": recalled_id} if recalled_id else {}),
        "epistemic_note": "对方撤回了一条消息，但当前对话窗口里看不到原话内容，不要编造或臆测原文。",
    }


def _unanswered_prior_counterpart_texts(raw_rows: object, cur_msg: object) -> list[str]:
    if not isinstance(raw_rows, list) or not raw_rows or not isinstance(cur_msg, Mapping):
        return []
    cur_text = str(cur_msg.get("text") or "").strip()
    cur_ref = str(cur_msg.get("dialogue_id") or cur_msg.get("source_ref") or "").strip()
    tail_cp: list[Mapping[str, object]] = []
    for row in reversed(raw_rows):
        if not isinstance(row, Mapping):
            continue
        sp = row.get("speaker")
        if sp == "companion":
            break
        if sp == "counterpart":
            tail_cp.append(row)
    if not tail_cp:
        return []
    tail_cp.reverse()
    # Ignore trailing current_turn entry (and any earlier entry with identical text to current trigger)
    prior_texts: list[str] = []
    for row in tail_cp:
        reasons = row.get("continuity_reasons")
        if isinstance(reasons, (list, tuple)) and "current_turn" in reasons:
            continue
        row_ref = str(row.get("dialogue_id") or row.get("source_ref") or "").strip()
        if cur_ref and row_ref == cur_ref:
            continue
        txt = str(row.get("text") or "").replace("\n", " ").strip()
        if not txt:
            continue
        if cur_text and (txt == cur_text or txt in cur_text):
            continue
        if txt not in prior_texts:
            prior_texts.append(txt)
    # Also if no current_turn marker existed, exclude the final entry if it equals cur_text
    if len(tail_cp) == 1 and not cur_text:
        return []
    return prior_texts
def _dialogue_observation_timing(dialogue):
    if isinstance(dialogue, list):
        turns = [item for item in dialogue if isinstance(item, dict)]
        attention = {}
    elif isinstance(dialogue, dict):
        stable = dialogue.get("stable_turns")
        turns = [item for item in stable if isinstance(item, dict)] if isinstance(stable, list) else []
        volatile = dialogue.get("volatile_last_turn")
        if isinstance(volatile, dict):
            turns.append(volatile)
        attention = dialogue.get("per_turn_attention")
    else:
        turns, attention = [], {}
    attention = attention if isinstance(attention, dict) else {}
    def current_marker(item):
        ref = item.get("dialogue_id")
        reasons = item.get("continuity_reasons", ())
        mapped = attention.get(ref, ()) if isinstance(ref, str) else ()
        return ((isinstance(reasons, (list, tuple)) and "current_turn" in reasons)
                or (isinstance(mapped, (list, tuple)) and "current_turn" in mapped))
    candidates = [item for item in turns if item.get("speaker") == "counterpart" and current_marker(item)]
    current = candidates[0] if len(candidates) == 1 else None
    current_ref = current.get("dialogue_id") if current else None
    if not isinstance(current_ref, str) or not current_ref:
        current_ref = None
        current = None
    observed_at = current.get("occurred_at") if current else None
    current_second = _recorded_second(observed_at)
    comparisons = []
    unidentified_count = 0
    previous_counterpart_seconds: list[datetime] = []
    earlier_companion_seconds: list[datetime] = []
    counterpart_local_hours: set[int] = set()
    for item in turns:
        if item.get("speaker") == "counterpart":
            peer_second = _recorded_second(item.get("occurred_at"))
            if peer_second is not None:
                counterpart_local_hours.add(_local_hour(peer_second))
                if item is not current and current_second is not None and peer_second <= current_second:
                    previous_counterpart_seconds.append(peer_second)
            continue
        if item.get("speaker") != "companion":
            continue
        ref = item.get("dialogue_id")
        if not isinstance(ref, str) or not ref:
            unidentified_count += 1
            continue
        state = item.get("delivery_state")
        receipt_second = (_recorded_second(item.get("occurred_at"))
                          if isinstance(state, str) and state in {"provider_accepted", "delivered"}
                          else None)
        if receipt_second is not None and current_second is not None and receipt_second < current_second:
            earlier_companion_seconds.append(receipt_second)
        if current_second is None or receipt_second is None:
            relation = "timestamp_unknown"
        elif receipt_second == current_second:
            relation = "same_second_uncertain"
        elif receipt_second >= current_second + timedelta(seconds=1):
            relation = "role_receipt_recorded_after_observation_second"
        else:
            continue
        comparisons.append({"dialogue_ref": ref, "relation": relation})
    seconds_since_previous_counterpart_turn = (
        int((current_second - max(previous_counterpart_seconds)).total_seconds())
        if current_second is not None and previous_counterpart_seconds
        else None
    )
    seconds_since_latest_companion_turn = (
        int((current_second - max(earlier_companion_seconds)).total_seconds())
        if current_second is not None and earlier_companion_seconds
        else None
    )
    timing_view = {
        "contract": "dialogue-observation-timing.1",
        "current_ref": current_ref,
        "observation_recorded_at": observed_at if current_second is not None else None,
        "comparison_precision": "one_second_conservative" if current_second is not None else "unknown",
        "relation_scope": "observation_and_provider_receipt_only",
        "comparisons": comparisons,
        "unidentified_companion_records": unidentified_count,
        "instruction": (
            "这里比较的是消息观察时间与角色消息的平台回执时间，统一按秒保守比较；"
            "展示顺序或回执不能证明对方在写当前消息时已经看到、读到或回应过这些话。"
            "同秒、时钟差异和缺失时间均可能使先后不确定；角色话语及其记录的投递状态均保留。"
        ),
    }
    if current_second is not None:
        timing_view["counterpart_turn_local_hour"] = _local_hour(current_second)
        if seconds_since_previous_counterpart_turn is not None:
            timing_view["seconds_since_previous_counterpart_turn"] = (
                seconds_since_previous_counterpart_turn
            )
            timing_view["since_his_previous_message_human"] = _format_duration_human(
                seconds_since_previous_counterpart_turn
            )
        if seconds_since_latest_companion_turn is not None:
            timing_view["seconds_since_latest_companion_turn"] = (
                seconds_since_latest_companion_turn
            )
            timing_view["since_my_last_message_human"] = _format_duration_human(
                seconds_since_latest_companion_turn
            )
        if previous_counterpart_seconds:
            cp_sorted = sorted(set(previous_counterpart_seconds))
            if (current_second - cp_sorted[-1]).total_seconds() <= 300:
                burst_idx = len(cp_sorted) - 1
                while (
                    burst_idx > 0
                    and (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds() <= 300
                ):
                    burst_idx -= 1
                burst_start = cp_sorted[burst_idx]
                if (
                    burst_idx > 0
                    and (burst_start - cp_sorted[burst_idx - 1]).total_seconds() >= 1800
                ):
                    pre_burst_cp = cp_sorted[burst_idx - 1]
                    pre_silence_sec = int((burst_start - pre_burst_cp).total_seconds())
                    timing_view["silence_before_return_human"] = _format_duration_human(
                        pre_silence_sec
                    )
        if len(counterpart_local_hours) >= 2:
            timing_view["observed_counterpart_local_hours"] = sorted(
                counterpart_local_hours
            )
        all_turn_seconds = [*previous_counterpart_seconds, *earlier_companion_seconds, current_second]
        recent_30m = sum(
            1 for ts in all_turn_seconds if 0 <= int((current_second - ts).total_seconds()) <= 1800
        )
        if recent_30m >= 4:
            timing_view["recent_30m_turn_count"] = recent_30m
    return timing_view
def present_dialogue_observation_timing(packet):
    result = dict(packet)
    snapshot = packet.get("inner_life_snapshot")
    materials = snapshot.get("materials") if isinstance(snapshot, dict) else None
    if isinstance(materials, dict) and materials.get("contract") == "shared-string-view.1":
        materials = unpack_shared_strings(materials)
    dialogue = materials.get("recent_dialogue") if isinstance(materials, dict) else None
    correction = result.pop("role_result_correction", None)
    had_correction = "role_result_correction" in packet
    result["dialogue_observation_timing"] = _dialogue_observation_timing(dialogue)
    if had_correction:
        result["role_result_correction"] = correction
    return result
def bounded_inbound_context(
    packet,
    *,
    include_delivery_overlap=False,
    spoken_style_anchors=None,
    recent_jargon=None,
):
    result = deepcopy(packet)
    snapshot = result.get("inner_life_snapshot")
    if not isinstance(snapshot, dict):
        return result
    materials = snapshot.get("materials")
    if isinstance(materials, dict) and materials.get("contract") == "shared-string-view.1":
        materials = unpack_shared_strings(materials)
        snapshot["materials"] = materials
    if not isinstance(materials, dict):
        return result
    omitted = {}
    from .contracts import _filter_dialogue_companion_entries

    dialogue = materials.get("recent_dialogue")
    undelivered_companion_refs: set[str] = set()
    if isinstance(dialogue, list):
        kept_dialogue, undelivered_companion_refs = _filter_dialogue_companion_entries(dialogue)
        if undelivered_companion_refs or len(kept_dialogue) != len(dialogue):
            dialogue = kept_dialogue
            materials["recent_dialogue"] = dialogue
    elif isinstance(dialogue, dict) and isinstance(dialogue.get("stable_turns"), list):
        kept_stable, undelivered_companion_refs = _filter_dialogue_companion_entries(
            dialogue["stable_turns"]
        )
        if undelivered_companion_refs or len(kept_stable) != len(dialogue["stable_turns"]):
            dialogue["stable_turns"] = kept_stable
    if undelivered_companion_refs:
        conv_obj = materials.get("conversation")
        if isinstance(conv_obj, dict) and isinstance(conv_obj.get("entries"), list):
            conv_obj["entries"] = [
                e
                for e in conv_obj["entries"]
                if not (isinstance(e, dict) and e.get("source_ref") in undelivered_companion_refs)
            ]
    dialogue_seconds: list[datetime] = []
    settled_counterpart_seconds: list[datetime] = []
    companion_seconds: list[datetime] = []
    seq_companion_after_cp: dict[datetime, int] = {}
    all_texts_by_id: dict[str, str] = {}
    if isinstance(dialogue, list):
        all_texts_by_id = {
            ref_id: row["text"].strip()
            for row in dialogue
            if isinstance(row, dict)
            for ref_id in (row.get("dialogue_id") or row.get("source_ref"),)
            if isinstance(ref_id, str)
            and isinstance(row.get("text"), str)
            and row["text"].strip()
        }
        dialogue_seconds = [
            ts
            for r in dialogue
            if isinstance(r, dict)
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        settled_counterpart_seconds = [
            ts
            for r in dialogue
            if isinstance(r, dict)
            and r.get("speaker") == "counterpart"
            and "current_turn" not in (r.get("continuity_reasons") or ())
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        companion_seconds = [
            ts
            for r in dialogue
            if isinstance(r, dict) and r.get("speaker") == "companion"
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        for idx_r, r in enumerate(dialogue):
            if (
                isinstance(r, dict)
                and r.get("speaker") == "counterpart"
                and "current_turn" not in (r.get("continuity_reasons") or ())
            ):
                ts = _recorded_second(r.get("occurred_at"))
                if ts is not None:
                    seq_companion_after_cp[ts] = sum(
                        1
                        for later_r in dialogue[idx_r + 1 :]
                        if isinstance(later_r, dict) and later_r.get("speaker") == "companion"
                    )
    if isinstance(dialogue, dict) and isinstance(dialogue.get("stable_turns"), list):
        rows = dialogue["stable_turns"]
        own = [i for i, row in enumerate(rows) if isinstance(row, dict) and row.get("speaker") == "companion"]
        max_own = (
            MAX_OVERLAP_COMPANION_UTTERANCES
            if include_delivery_overlap
            else MAX_COMPANION_UTTERANCES
        )
        keep = set(own[-max_own:])
        own_indices = set(own)
        volatile_turn = dialogue.get("volatile_last_turn")
        all_dialogue_rows = [*rows, volatile_turn] if isinstance(volatile_turn, dict) else list(rows)
        all_texts_by_id = {
            ref_id: row["text"].strip()
            for row in all_dialogue_rows
            if isinstance(row, dict)
            for ref_id in (row.get("dialogue_id") or row.get("source_ref"),)
            if isinstance(ref_id, str)
            and isinstance(row.get("text"), str)
            and row["text"].strip()
        }
        dropped_texts_by_id = {
            row["dialogue_id"]: row["text"].strip()
            for i, row in enumerate(rows)
            if i in own_indices
            and i not in keep
            and isinstance(row.get("dialogue_id"), str)
            and isinstance(row.get("text"), str)
            and row["text"].strip()
        }
        dialogue["stable_turns"] = [row for i, row in enumerate(rows) if i not in own_indices or i in keep]
        omitted["older_companion_utterances"] = len(own) - len(keep)
        sticker_labels = _sticker_label_map_from_capabilities(
            result.get("expression_capabilities")
        )
        if all_texts_by_id:
            conversation = materials.get("conversation")
            if isinstance(conversation, dict) and isinstance(conversation.get("entries"), list):
                from .fuzzy_trace_hygiene import (
                    apply_fuzzy_trace_live_window,
                    fold_older_companion_multibubble_runs,
                    measure_self_repetition,
                    prettify_dialogue_history_line,
                    prettify_dialogue_history_text,
                )

                restored_entries = []
                for entry in conversation["entries"]:
                    if (
                        isinstance(entry, dict)
                        and entry.get("source_ref") in all_texts_by_id
                        and isinstance(entry.get("display_prefix"), str)
                    ):
                        ref_id = entry["source_ref"]
                        prefix = entry["display_prefix"]
                        text_val = prettify_dialogue_history_text(
                            all_texts_by_id[ref_id],
                            sticker_labels=sticker_labels,
                        )
                        line_text = prefix + text_val
                        if ref_id in dropped_texts_by_id:
                            m_days = re.search(r"(\d+)\s*天前", prefix)
                            if (
                                m_days
                                and int(m_days.group(1)) > 14
                                and not (
                                    text_val.startswith("[一张") or text_val.startswith("[发了")
                                )
                            ):
                                continue
                            restored_entries.append({"line": line_text})
                        else:
                            restored_entries.append({"source_ref": ref_id, "line": line_text})
                    elif (
                        isinstance(entry, dict)
                        and "source_ref" not in entry
                        and isinstance(entry.get("line"), str)
                        and entry["line"].startswith("我（")
                        and "天前）：" in entry["line"]
                        and (m_line_days := re.search(r"我（(\d+)\s*天前）：", entry["line"])) is not None
                        and int(m_line_days.group(1)) > 14
                        and not ("）：[一张" in entry["line"] or "）：[发了" in entry["line"])
                    ):
                        continue
                    else:
                        if isinstance(entry, dict) and isinstance(entry.get("line"), str):
                            cleaned_line = prettify_dialogue_history_line(
                                entry["line"],
                                sticker_labels=sticker_labels,
                            )
                            if cleaned_line != entry["line"]:
                                entry = {**entry, "line": cleaned_line}
                        restored_entries.append(entry)
                conversation["entries"] = restored_entries
                live_lines = [
                    e["line"]
                    for e in restored_entries
                    if isinstance(e, dict) and isinstance(e.get("line"), str)
                ][-36:]
                companion_lines_for_ft = [
                    e["line"]
                    for e in restored_entries
                    if isinstance(e, dict)
                    and isinstance(e.get("line"), str)
                    and e["line"].startswith("我")
                ]
                rep_report = measure_self_repetition(companion_lines_for_ft)
                folded_max_chars = 38 if rep_report.attenuation_level >= 0.55 else 56
                live_lines = fold_older_companion_multibubble_runs(
                    live_lines,
                    keep_recent_turns=1,
                    max_folded_chars=folded_max_chars,
                )
                live_lines = apply_fuzzy_trace_live_window(
                    live_lines,
                    working_memory_companion_bubbles=rep_report.working_memory_companion_bubbles,
                    preserve_recent_minutes_folded=True,
                )[-24:]
                cur_msg = result.get("current_trigger_message")
                if isinstance(cur_msg, dict) and live_lines:
                    result["current_trigger_message"] = {
                        "live_chat_window": live_lines,
                        **cur_msg,
                    }
        volatile_turn = dialogue.get("volatile_last_turn")
        all_dialogue_rows = [*rows, volatile_turn] if isinstance(volatile_turn, dict) else list(rows)
        dialogue_seconds = [
            ts
            for r in all_dialogue_rows
            if isinstance(r, dict)
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        settled_counterpart_seconds = [
            ts
            for r in rows
            if isinstance(r, dict)
            and r.get("speaker") == "counterpart"
            and "current_turn" not in (r.get("continuity_reasons") or ())
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        companion_seconds = [
            ts
            for r in all_dialogue_rows
            if isinstance(r, dict) and r.get("speaker") == "companion"
            for ts in (_recorded_second(r.get("occurred_at")),)
            if ts is not None
        ]
        for idx_r, r in enumerate(all_dialogue_rows):
            if (
                isinstance(r, dict)
                and r.get("speaker") == "counterpart"
                and "current_turn" not in (r.get("continuity_reasons") or ())
            ):
                ts = _recorded_second(r.get("occurred_at"))
                if ts is not None:
                    seq_companion_after_cp[ts] = sum(
                        1
                        for later_r in all_dialogue_rows[idx_r + 1 :]
                        if isinstance(later_r, dict) and later_r.get("speaker") == "companion"
                    )
    raw_diag_rows_for_tail = (
        all_dialogue_rows
        if isinstance(dialogue, dict) and isinstance(dialogue.get("stable_turns"), list)
        else dialogue
        if isinstance(dialogue, list)
        else []
    )
    prior_unanswered_texts = _unanswered_prior_counterpart_texts(
        raw_diag_rows_for_tail, result.get("current_trigger_message")
    )
    cur_msg_check = result.get("current_trigger_message")
    if isinstance(cur_msg_check, dict) and "live_chat_window" not in cur_msg_check:
        if raw_diag_rows_for_tail:
            from .contracts import _instant as _contract_instant, _rendered_conversation
            from .fuzzy_trace_hygiene import (
                apply_fuzzy_trace_live_window,
                fold_older_companion_multibubble_runs,
                measure_self_repetition,
                prettify_dialogue_history_line,
            )

            sticker_labels_fb = _sticker_label_map_from_capabilities(
                result.get("expression_capabilities")
            )
            raw_lt_val = (
                (snapshot.get("cursor") or {}).get("logical_time")
                if isinstance(snapshot.get("cursor"), dict)
                else snapshot.get("logical_time")
            )
            fallback_lines = [
                prettify_dialogue_history_line(ln, sticker_labels=sticker_labels_fb)
                for ln in _rendered_conversation(
                    {"recent_dialogue": raw_diag_rows_for_tail[-36:]},
                    _contract_instant(raw_lt_val),
                )
            ]
            if fallback_lines:
                comp_fb = [ln for ln in fallback_lines if ln.startswith("我")]
                rep_fb = measure_self_repetition(comp_fb)
                fallback_lines = fold_older_companion_multibubble_runs(
                    fallback_lines,
                    keep_recent_turns=1,
                    max_folded_chars=(38 if rep_fb.attenuation_level >= 0.55 else 56),
                )
                fallback_lines = apply_fuzzy_trace_live_window(
                    fallback_lines,
                    working_memory_companion_bubbles=rep_fb.working_memory_companion_bubbles,
                    preserve_recent_minutes_folded=True,
                )[-24:]
                result["current_trigger_message"] = {
                    "live_chat_window": fallback_lines,
                    **cur_msg_check,
                }
    def _companion_turns_after(cp_ts: datetime) -> int:
        ts_count = sum(1 for c_ts in companion_seconds if c_ts > cp_ts)
        seq_count = seq_companion_after_cp.get(cp_ts, 0)
        return max(ts_count, seq_count)
    impressions = materials.get("private_impressions")
    if isinstance(impressions, list):
        from ..plugins.affect_relationship.walking_in import _is_private_impression_stale

        _imp_now_raw = (
            (
                (snapshot.get("cursor") or {}).get("logical_time")
                if isinstance(snapshot.get("cursor"), dict)
                else None
            )
            or (snapshot.get("logical_time") if isinstance(snapshot, dict) else None)
            or materials.get("logical_time")
        )
        _imp_now_dt = _recorded_second(_imp_now_raw) or (
            max(dialogue_seconds)
            if dialogue_seconds
            else (max(settled_counterpart_seconds) if settled_counterpart_seconds else None)
        )
        uncorrupted_impressions = [
            imp
            for imp in impressions
            if not (
                isinstance(imp, dict)
                and (
                    _is_private_impression_stale(imp, _imp_now_dt)
                    or len(
                        re.findall(
                            r"[\u4e00-\u9fff][,:;][\u4e00-\u9fff]",
                            str(imp.get("reflection_summary") or ""),
                        )
                    )
                    >= 2
                )
            )
        ]
        if len(uncorrupted_impressions) < len(impressions):
            omitted["superseded_private_impressions"] = omitted.get(
                "superseded_private_impressions", 0
            ) + (len(impressions) - len(uncorrupted_impressions))
            impressions = uncorrupted_impressions
            materials["private_impressions"] = impressions
    if settled_counterpart_seconds and isinstance(impressions, list):
        from ..plugins.affect_relationship.walking_in import _silence_wait_superseded

        latest_settled_counterpart_at = max(settled_counterpart_seconds)
        latest_dialogue_at = (
            max(dialogue_seconds) if dialogue_seconds else latest_settled_counterpart_at
        )
        earliest_dialogue_at = min(dialogue_seconds) if dialogue_seconds else None
        kept_impressions = []
        seen_imp_summaries: set[str] = set()
        for imp in impressions:
            if not isinstance(imp, dict):
                kept_impressions.append(imp)
                continue
            expiry = imp.get("expiry_condition")
            imp_time = _recorded_second(imp.get("last_supported") or imp.get("first_seen"))
            subject_ref = imp.get("subject_ref")
            conf_bp = imp.get("confidence_bp") if isinstance(imp.get("confidence_bp"), int) else 0
            matters_bp = (
                imp.get("matters_bp")
                if isinstance(imp.get("matters_bp"), int)
                else (imp.get("salience_bp") if isinstance(imp.get("salience_bp"), int) else 0)
            )
            is_high_salience = conf_bp >= 7500 or matters_bp >= 6500
            refl_text = str(imp.get("reflection_summary") or "")
            if len(re.findall(r"[\u4e00-\u9fff][,:;][\u4e00-\u9fff]", refl_text)) >= 2:
                continue
            cur_trig_txt = str(
                (result.get("current_trigger_message") or {}).get("text") or ""
                if isinstance(result.get("current_trigger_message"), dict)
                else ""
            )
            has_substantive_trigger = (
                sum(1 for ch in cur_trig_txt if "\u4e00" <= ch <= "\u9fff") >= 4
            )
            if (
                expiry in {"until_counter_evidence", "until_relationship_stage_changes"}
                and _silence_wait_superseded(
                    refl_text,
                    imp_time,
                    materials=materials,
                    logical_time=latest_dialogue_at,
                )
            ):
                continue
            if (
                expiry == "until_counter_evidence"
                and imp_time is not None
                and (
                    imp_time < latest_settled_counterpart_at
                    or imp_time < latest_dialogue_at
                    or has_substantive_trigger
                )
                and any(k in refl_text for k in ("没下文", "没人接", "没他消息", "没回消息"))
            ):
                continue
            if (
                expiry == "until_appraisal_contradicted"
                and not is_high_salience
                and imp_time is not None
                and imp_time < latest_settled_counterpart_at
                and (latest_settled_counterpart_at - imp_time).total_seconds() >= 180
                and (
                    (isinstance(subject_ref, str) and subject_ref != "agent:companion")
                    or (earliest_dialogue_at is not None and imp_time >= earliest_dialogue_at)
                )
            ):
                continue
            if (
                len(impressions) > 1
                and expiry == "until_appraisal_contradicted"
                and not is_high_salience
                and imp_time is not None
                and (latest_dialogue_at - imp_time).total_seconds() >= 12 * 3600
            ):
                continue
            norm_refl = re.sub(r"\s+", " ", refl_text.strip())
            if norm_refl and norm_refl in seen_imp_summaries:
                continue
            if norm_refl:
                seen_imp_summaries.add(norm_refl)
            kept_impressions.append(imp)
        if len(kept_impressions) > 2:
            by_subject_counter_ev: dict[str, list[tuple[datetime, int]]] = {}
            for idx_imp, imp_entry in enumerate(kept_impressions):
                if (
                    isinstance(imp_entry, dict)
                    and imp_entry.get("expiry_condition") in {
                        "until_counter_evidence",
                        "until_appraisal_contradicted",
                    }
                    and isinstance(imp_entry.get("subject_ref"), str)
                ):
                    t_imp = _recorded_second(
                        imp_entry.get("last_supported") or imp_entry.get("first_seen")
                    ) or datetime.min.replace(tzinfo=_DEFAULT_LOCAL_TZ)
                    by_subject_counter_ev.setdefault(imp_entry["subject_ref"], []).append(
                        (t_imp, idx_imp)
                    )
            drop_counter_ev_indices: set[int] = set()
            for subj_items in by_subject_counter_ev.values():
                if len(subj_items) > 1:
                    ordered_subj = sorted(subj_items, key=lambda pair: (pair[0], pair[1]))
                    for _, drop_idx in ordered_subj[:-1]:
                        drop_counter_ev_indices.add(drop_idx)
            if drop_counter_ev_indices:
                kept_impressions = [
                    imp_entry
                    for idx_imp, imp_entry in enumerate(kept_impressions)
                    if idx_imp not in drop_counter_ev_indices
                ]
        if len(kept_impressions) < len(impressions):
            materials["private_impressions"] = kept_impressions
            omitted["superseded_private_impressions"] = omitted.get(
                "superseded_private_impressions", 0
            ) + (len(impressions) - len(kept_impressions))
    from ..plugins.affect_relationship.walking_in import (
        _walking_in_residue,
        compute_peak_arousal_bp,
        project_containment_tension_carryover,
    )

    peak_arousal_for_window = compute_peak_arousal_bp(materials.get("affect"))
    pre_prune_appraisals = (
        deepcopy(materials.get("appraisals"))
        if peak_arousal_for_window >= 4_500 and materials.get("appraisals") is not None
        else None
    )
    pre_strip_affect = (
        deepcopy(materials.get("affect"))
        if peak_arousal_for_window >= 4_500 and materials.get("affect") is not None
        else None
    )
    appraisals = materials.get("appraisals")
    rows_key = (
        "stable_rows"
        if isinstance(appraisals, dict) and isinstance(appraisals.get("stable_rows"), list)
        else "rows"
        if isinstance(appraisals, dict) and isinstance(appraisals.get("rows"), list)
        else None
    )
    if isinstance(appraisals, dict) and rows_key is not None:
        from ..plugins.affect_relationship.walking_in import _has_ghost_olive_branch_phrase

        columns = appraisals.get("columns", [])
        rows = list(appraisals[rows_key])
        volatile_last = appraisals.get("volatile_last_row")
        has_volatile = isinstance(volatile_last, list)
        if "since" in columns:
            index = columns.index("since")
            readings_idx = columns.index("readings") if "readings" in columns else None
            excerpts_idx = columns.index("excerpts") if "excerpts" in columns else None
            chat_cutoff = (
                max(dialogue_seconds)
                if dialogue_seconds
                else (max(settled_counterpart_seconds) if settled_counterpart_seconds else None)
            )
            settled_counterpart_cutoff = (
                max(settled_counterpart_seconds) if settled_counterpart_seconds else chat_cutoff
            )
            silence_appraisal_cutoff = settled_counterpart_cutoff
            if chat_cutoff is not None and settled_counterpart_seconds:
                cp_sorted = sorted(set(settled_counterpart_seconds))
                if (chat_cutoff - cp_sorted[-1]).total_seconds() <= 300:
                    burst_idx = len(cp_sorted) - 1
                    while (
                        burst_idx > 0
                        and (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds()
                        <= 300
                        and _companion_turns_after(cp_sorted[burst_idx - 1]) <= 1
                    ):
                        burst_idx -= 1
                    if (
                        burst_idx > 0
                        and (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds()
                        >= 1800
                        and _companion_turns_after(cp_sorted[burst_idx]) <= 1
                    ):
                        silence_appraisal_cutoff = cp_sorted[burst_idx - 1]
            def _is_superseded_chat_appraisal(row_item: object) -> bool:
                if chat_cutoff is None or not isinstance(row_item, list) or len(row_item) <= index:
                    return False
                since_sec = _recorded_second(row_item[index])
                if since_sec is None or since_sec >= chat_cutoff:
                    return False
                if (
                    readings_idx is not None
                    and len(row_item) > readings_idx
                    and isinstance(row_item[readings_idx], list)
                    and any(
                        isinstance(r, list)
                        and len(r) > 0
                        and isinstance(r[0], str)
                        and _has_ghost_olive_branch_phrase(r[0])
                        for r in row_item[readings_idx]
                    )
                ):
                    return True
                if (
                    excerpts_idx is not None
                    and len(row_item) > excerpts_idx
                    and isinstance(row_item[excerpts_idx], list)
                    and len(row_item[excerpts_idx]) > 0
                ):
                    return True
                if (
                    readings_idx is not None
                    and len(row_item) > readings_idx
                    and isinstance(row_item[readings_idx], list)
                    and row_item[readings_idx]
                ):
                    attributions = [
                        r[1]
                        for r in row_item[readings_idx]
                        if isinstance(r, list) and len(r) > 1 and isinstance(r[1], str)
                    ]
                    if (
                        attributions
                        and all(a in {"user", "unknown"} for a in attributions)
                        and silence_appraisal_cutoff is not None
                        and since_sec <= silence_appraisal_cutoff
                    ):
                        return True
                return False
            def _is_offline_only_appraisal(row_item: object) -> bool:
                if (
                    not isinstance(row_item, list)
                    or readings_idx is None
                    or len(row_item) <= readings_idx
                    or not isinstance(row_item[readings_idx], list)
                    or not row_item[readings_idx]
                ):
                    return False
                attributions = [
                    r[1]
                    for r in row_item[readings_idx]
                    if isinstance(r, list) and len(r) > 1 and isinstance(r[1], str)
                ]
                return bool(attributions) and all(a in {"npc", "world", "self"} for a in attributions)
            combined = rows + ([volatile_last] if has_volatile else [])
            try:
                ordered = sorted(
                    range(len(combined)),
                    key=lambda i: datetime.fromisoformat(str(combined[i][index])),
                )
            except (TypeError, ValueError, IndexError):
                ordered = list(range(len(combined)))
            kept_ordered = [
                i for i in ordered if not _is_superseded_chat_appraisal(combined[i])
            ]
            offline_indices = [i for i in kept_ordered if _is_offline_only_appraisal(combined[i])]
            user_indices = [i for i in kept_ordered if not _is_offline_only_appraisal(combined[i])]
            if user_indices and len(offline_indices) > 2:
                drop_offline = set(offline_indices[:-2])
                kept_ordered = [i for i in kept_ordered if i not in drop_offline]
            if has_volatile:
                if kept_ordered:
                    newest_idx = kept_ordered[-1]
                    appraisals["volatile_last_row"] = combined[newest_idx]
                    keep = set(kept_ordered[:-1][-4:])
                    appraisals[rows_key] = [
                        combined[i] for i in range(len(combined)) if i != newest_idx and i in keep
                    ]
                else:
                    appraisals.pop("volatile_last_row", None)
                    appraisals[rows_key] = []
                omitted["older_appraisal_narratives"] = max(
                    0, len(combined) - (1 if "volatile_last_row" in appraisals else 0) - len(appraisals[rows_key])
                )
            else:
                keep = set(kept_ordered[-4:])
                appraisals[rows_key] = [row for i, row in enumerate(rows) if i in keep]
                omitted["older_appraisal_narratives"] = len(rows) - len(keep)
    elif isinstance(appraisals, list) and len(appraisals) > 2:
        from ..plugins.affect_relationship.walking_in import _has_ghost_olive_branch_phrase

        chat_cutoff_list = (
            max(dialogue_seconds)
            if dialogue_seconds
            else (max(settled_counterpart_seconds) if settled_counterpart_seconds else None)
        )
        filtered_appraisals = []
        for app_item in appraisals:
            if not isinstance(app_item, dict):
                filtered_appraisals.append(app_item)
                continue
            acc_sec = _recorded_second(app_item.get("accepted_at"))
            hyps = app_item.get("hypotheses") if isinstance(app_item.get("hypotheses"), list) else []
            attrs = [
                h.get("attribution")
                for h in hyps
                if isinstance(h, dict) and isinstance(h.get("attribution"), str)
            ]
            if (
                chat_cutoff_list is not None
                and acc_sec is not None
                and acc_sec < chat_cutoff_list
                and (
                    bool(app_item.get("stimulus_excerpts"))
                    or (attrs and all(a in {"user", "unknown"} for a in attrs))
                    or any(
                        isinstance(h, dict)
                        and _has_ghost_olive_branch_phrase(str(h.get("meaning") or ""))
                        for h in hyps
                    )
                )
            ):
                continue
            filtered_appraisals.append(app_item)
        filtered_appraisals.sort(
            key=lambda a: _recorded_second(a.get("accepted_at"))
            if isinstance(a, dict) and _recorded_second(a.get("accepted_at")) is not None
            else datetime.min.replace(tzinfo=_DEFAULT_LOCAL_TZ)
        )
        materials["appraisals"] = filtered_appraisals[-2:]
    stable_self = materials.get("stable_self")
    if isinstance(stable_self, list):
        for item in stable_self:
            if isinstance(item, dict):
                slow = item.get("slow_evolving")
                if isinstance(slow, dict) and (
                    "coordinate_catalog_digest" in slow or "coordinate_catalog_version" in slow
                ):
                    item["slow_evolving"] = {
                        k: v
                        for k, v in slow.items()
                        if k not in {"coordinate_catalog_digest", "coordinate_catalog_version"}
                    }
    affect = materials.get("affect")
    if isinstance(affect, dict):
        entries = list(affect.get("stable_entries", []))
        if isinstance(affect.get("volatile_last_entry"), dict):
            entries.append(affect["volatile_last_entry"])
        for entry in entries:
            if isinstance(entry, dict):
                for component in entry.get("components", []):
                    if isinstance(component, dict):
                        component.pop("appraisal_refs", None)
    preserved_rel_authored_signals: list[object] = []
    relationships = materials.get("relationship")
    if isinstance(relationships, list):
        for rel in relationships:
            if isinstance(rel, dict):
                popped_sigs = rel.pop("recent_authored_signals", None)
                if not preserved_rel_authored_signals and isinstance(popped_sigs, list):
                    preserved_rel_authored_signals = list(popped_sigs)
                rel.pop("hysteresis", None)
    npc_relationships = materials.get("protagonist_npc_relationships")
    if isinstance(npc_relationships, list):
        for npc_rel in npc_relationships:
            if isinstance(npc_rel, dict):
                npc_rel.pop("recent_authored_signals", None)
                npc_rel.pop("variables", None)
                npc_rel.pop("temperature", None)
                npc_rel.pop("hysteresis", None)
    since_spoke = materials.get("since_he_last_spoke")
    if isinstance(since_spoke, dict):
        prior_sec = since_spoke.get("prior_silence_seconds")
        if isinstance(prior_sec, int) and not isinstance(prior_sec, bool) and prior_sec >= 60:
            since_spoke["prior_silence_human"] = _format_duration_human(prior_sec)
        if (
            isinstance(prior_sec, int)
            and not isinstance(prior_sec, bool)
            and prior_sec <= 300
            and len(settled_counterpart_seconds) >= 2
        ):
            cp_sorted = sorted(set(settled_counterpart_seconds))
            burst_idx = len(cp_sorted) - 1
            while (
                burst_idx > 0
                and (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds() <= 300
                and _companion_turns_after(cp_sorted[burst_idx - 1]) <= 1
            ):
                burst_idx -= 1
            if (
                burst_idx > 0
                and (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds() >= 1800
                and _companion_turns_after(cp_sorted[burst_idx]) <= 1
            ):
                pre_silence_sec = int(
                    (cp_sorted[burst_idx] - cp_sorted[burst_idx - 1]).total_seconds()
                )
                since_spoke["silence_before_return_human"] = _format_duration_human(
                    pre_silence_sec
                )
    from ..model_context_reading import split_lived_moment_clauses
    lived_moment = materials.get("lived_moment")
    _INNER_MOMENT_PREFIXES = (
        "今天已经过的：",
        "此刻身边正发生：",
        "此刻间隙：",
        "此刻所处日常时段：",
        "此前个人打算：",
        "刚经历：",
        "近期连续状态轨迹：",
        "近日亲历的具体经过：",
        "当下环境：",
        "眼前环境余光：",
        "近期活法与心气：",
        "我们平时的相处默契：",
        "心里悬着的好奇/未挑明念头：",
        "接下来自己的安排：",
        "心里记挂的个人心愿/打算：",
        "近期身上悬着的处境：",
        "脑海顺带闪过的旧事：",
        "心里记挂他的近况：",
        "平时对他的了解与喜好印象：",
        "平时自己的审美偏见与看法：",
        "手边刚刷到的闲事：",
        "被勾起的你们旧话头/小梗：",
        "今日近期课表/日程：",
        "刚刚延续的心绪：",
        "此刻情绪余波：",
        "此刻心里的关系拉扯：",
        "关系底色与近期相处：",
        "当前状态负荷：",
        "已连续清醒",
    )
    raw_logical_time = (
        (snapshot.get("cursor") or {}).get("logical_time")
        if isinstance(snapshot.get("cursor"), dict)
        else snapshot.get("logical_time")
    )
    now_dt_anchor = _recorded_second(raw_logical_time)
    local_clock_clause = None
    if now_dt_anchor is not None:
        local_dt_anchor = now_dt_anchor.astimezone(_DEFAULT_LOCAL_TZ)
        lh = local_dt_anchor.hour
        period_label = (
            "凌晨"
            if lh < 5
            else "早上"
            if lh < 9
            else "上午"
            if lh < 11
            else "中午"
            if lh < 13
            else "下午"
            if lh < 18
            else "晚上"
        )
        local_clock_clause = f"此刻时间：{local_dt_anchor.strftime('%H:%M')}（{period_label}）"
    has_backed_current_activity = bool(materials.get("current_activities"))
    has_counterpart_replies = bool(settled_counterpart_seconds) or bool(dialogue_seconds)

    def _clean_lived_moment_clauses(raw_items: list[str]) -> list[str]:
        cleaned_items: list[str] = []
        for raw_clause in raw_items:
            clause = raw_clause
            if has_counterpart_replies:
                if clause.startswith("被勾起的你们旧话头/小梗：") and any(
                    tok in clause for tok in ("磨明白", "这时候硬凑只会", "递过")
                ):
                    continue
                if clause.startswith("近期活法与心气："):
                    clause = (
                        clause.replace("｜现实压力又堆上来（所涉私下处境未在聊天提过）", "")
                        .replace("｜现实压力又堆上来", "")
                        .replace("现实压力又堆上来（所涉私下处境未在聊天提过）｜", "")
                        .replace("现实压力又堆上来｜", "")
                        .strip()
                    )
                    if clause in {
                        "近期活法与心气：",
                        "近期活法与心气：现实压力又堆上来",
                        "近期活法与心气：现实压力又堆上来（所涉私下处境未在聊天提过）",
                    }:
                        continue
            if (
                has_backed_current_activity
                and clause.startswith("此刻正在：")
                and clause.removeprefix("此刻正在：").strip()
            ):
                clause = f"接下来自己的安排：{clause.removeprefix('此刻正在：').strip()}（当前时段个人打算，仅意图未作既成事实）"
            cleaned_items.append(clause)
        return cleaned_items

    def _prioritize_current_environment(parts: list[str]) -> list[str]:
        env_parts = [p for p in parts if p.startswith(("眼前环境余光：", "当下环境："))]
        rest_parts = [p for p in parts if not p.startswith(("眼前环境余光：", "当下环境："))]
        return [*env_parts, *rest_parts]

    _REPEATABLE_ONGOING_PREFIXES = (
        "此刻正在：",
        "手头正忙：",
        "此刻间隙：",
        "接下来自己的安排：",
        "近期身上悬着的处境：",
        "今日近期课表/日程：",
        "刚经历：",
        "心里记挂的个人心愿/打算：",
        "近日亲历的具体经过：",
    )
    from .fuzzy_trace_hygiene import prettify_dialogue_history_text as _pretty_decay_text

    recent_companion_for_decay: list[str] = [
        cleaned_txt
        for r in raw_diag_rows_for_tail
        if isinstance(r, dict)
        and r.get("speaker") == "companion"
        and isinstance(r.get("text"), str)
        and r.get("text", "").strip()
        for cleaned_txt in (_pretty_decay_text(r["text"]),)
        if cleaned_txt and not cleaned_txt.startswith("[")
    ][-6:]
    if not recent_companion_for_decay:
        cur_live = (
            result.get("current_trigger_message", {}).get("live_chat_window")
            if isinstance(result.get("current_trigger_message"), dict)
            else None
        )
        if isinstance(cur_live, list):
            recent_companion_for_decay = [
                str(line).split("：", 1)[-1].strip()
                for line in cur_live
                if isinstance(line, str) and line.startswith("我")
            ][-6:]
    trigger_text_for_decay = (
        str(result.get("current_trigger_message", {}).get("text") or "").strip()
        if isinstance(result.get("current_trigger_message"), dict)
        else ""
    )

    _GIST_DETAIL_PREFIXES = (
        "近日亲历的具体经过：",
        "刚经历：",
        "近期连续状态轨迹：",
        "近期身上悬着的处境：",
    )
    _SCHEDULE_QUERY_HINTS = ("课", "安排", "日程", "计划", "下午", "晚上", "忙", "有空", "几点", "课表")
    _DETAIL_QUERY_HINTS = ("具体", "怎么改", "要求", "哪条", "几页", "什么时候", "细节", "经过", "原话", "评语", "多少")

    def _demote_recently_mentioned_ongoing_clauses(parts: list[str]) -> list[str]:
        """Salience-decay stale repeated clauses (with Novelty-Ratio guard) and trim reading-comp dumps."""
        from ..plugins.memory_atlas.disclosure_ledger import (
            _extract_concrete_story_anchors,
            _is_unshared_in_companion_dialogue,
            _recent_novelty_ratio,
        )

        trigger_anchors = (
            _extract_concrete_story_anchors(trigger_text_for_decay)
            if trigger_text_for_decay
            else set()
        )
        asks_schedule = any(tok in trigger_text_for_decay for tok in _SCHEDULE_QUERY_HINTS)
        asks_details = any(tok in trigger_text_for_decay for tok in _DETAIL_QUERY_HINTS)
        recent_corpus = "\n".join(recent_companion_for_decay) if recent_companion_for_decay else ""
        foreground: list[str] = []
        background_tail: list[str] = []
        for raw_clause in parts:
            clause = raw_clause
            # Distant future timetable (neither in-progress nor starting within 45 min) stays in
            # materials/world_planning instead of flashing in current_inner_moment unless asked.
            if (
                clause.startswith("今日近期课表/日程：")
                and not asks_schedule
                and "正在进行" not in clause
                and "快开始了" not in clause
            ):
                continue
            # Working-memory gist gradient: avoid pushing fine-grained multi-clause requirement
            # dumps right above the user prompt unless user asks for details (full records stay
            # intact in materials & citable_memory_shortcuts for world_claims and follow-ups).
            if clause.startswith(_GIST_DETAIL_PREFIXES) and not asks_details:
                clause = _clip_working_memory_gist(clause, max_body=46)
            if not recent_companion_for_decay or not clause.startswith(_REPEATABLE_ONGOING_PREFIXES):
                foreground.append(clause)
                continue
            body = clause.split("：", 1)[1] if "：" in clause else clause
            body_for_novelty = re.sub(r"（[^）]*）", "", body).strip() or body
            clause_bigrams = {
                a for a in _extract_concrete_story_anchors(body_for_novelty) if len(a) == 2
            }
            queried_now = bool(trigger_anchors and (trigger_anchors & clause_bigrams))
            shared_count = sum(1 for bg in clause_bigrams if bg in recent_corpus)
            novelty_ratio = _recent_novelty_ratio(body_for_novelty, recent_companion_for_decay)
            # Novelty-Ratio guard: never demote evolving developments with >= 45% fresh 2-grams!
            just_mentioned = (
                bool(clause_bigrams)
                and novelty_ratio < 0.45
                and (
                    shared_count >= 2
                    or not _is_unshared_in_companion_dialogue(
                        body_for_novelty, recent_companion_for_decay
                    )
                )
            )
            if just_mentioned and not queried_now:
                if "刚在聊天提过" not in clause and "暂作心底底色" not in clause:
                    clause = f"{clause}（刚在聊天提过，暂作心底底色即可）"
                background_tail.append(clause)
            else:
                foreground.append(clause)
        return [*foreground, *background_tail]

    def _strip_bg_script_reaction(clauses: list[str]) -> list[str]:
        """Strip background-authored first-person `当时反应：...` monologue from foreground lived_moment."""
        cleaned_out: list[str] = []
        for c in clauses:
            if "当时反应：" in c:
                c = re.sub(r"当时反应：[^｜）]*｜?", "", c)
                c = c.replace("（｜", "（").replace("（）", "")
            if "教员" in c:
                c = c.replace("教员", "老师")
            cleaned_out.append(c)
        return cleaned_out

    if isinstance(lived_moment, str):
        all_clauses = _strip_bg_script_reaction(
            _clean_lived_moment_clauses(split_lived_moment_clauses(lived_moment))
        )
        moment_parts = [
            clause
            for clause in all_clauses
            if clause.startswith(_INNER_MOMENT_PREFIXES)
        ]
        if moment_parts:
            materials["lived_moment"] = "。".join(moment_parts) + "。"
            inner_parts = _demote_recently_mentioned_ongoing_clauses(
                _prioritize_current_environment(
                    [p for p in all_clauses if p.startswith(_INNER_MOMENT_PREFIXES)]
                )
            )
            if local_clock_clause:
                inner_parts = [local_clock_clause, *inner_parts]
            cur_msg = result.get("current_trigger_message")
            if isinstance(cur_msg, dict) and inner_parts:
                result["current_trigger_message"] = {
                    **cur_msg,
                    "current_inner_moment": "；".join(inner_parts),
                }
        else:
            materials.pop("lived_moment", None)
    elif isinstance(lived_moment, dict):
        cur_mom = lived_moment.get("current_moment")
        if isinstance(cur_mom, str):
            all_clauses = _strip_bg_script_reaction(
                _clean_lived_moment_clauses(split_lived_moment_clauses(cur_mom))
            )
            embodied_clauses = [
                clause
                for clause in all_clauses
                if not clause.startswith(("此刻正在：", "手头正忙：", "心里还搁着"))
            ]
            if embodied_clauses:
                joined_moment = "；".join(embodied_clauses)
                lived_moment["current_moment"] = joined_moment
                inner_parts = _demote_recently_mentioned_ongoing_clauses(
                    _prioritize_current_environment(
                        [p for p in all_clauses if p.startswith(_INNER_MOMENT_PREFIXES)]
                    )
                )
                if local_clock_clause:
                    inner_parts = [local_clock_clause, *inner_parts]
                cur_msg = result.get("current_trigger_message")
                if isinstance(cur_msg, dict) and inner_parts:
                    result["current_trigger_message"] = {
                        **cur_msg,
                        "current_inner_moment": "；".join(inner_parts),
                    }
            else:
                lived_moment.pop("current_moment", None)
        else:
            lived_moment.pop("current_moment", None)
    def _build_compact_qq_expressive_palette(
        caps_obj: object,
        *,
        friction_snap: object,
        recallable_msgs: object,
        cur_msg_obj: Mapping[str, object] | None = None,
        dialogue_rows: Sequence[Mapping[str, object]] = (),
        copresence_anchor: Mapping[str, object] | None = None,
        recalled_ctx: Mapping[str, object] | None = None,
        rotation_seed: str = "",
    ) -> str | None:
        if not isinstance(caps_obj, dict):
            return None
        mods = caps_obj.get("modalities")
        if not isinstance(mods, (list, tuple)):
            return None
        mod_set = {str(m) for m in mods}
        if not (mod_set & {"sticker", "reaction"}):
            return None
        from ..sticker_vault import (
            StickerVaultEntry,
            format_sticker_palette_entry,
            read_sticker_vault_entries,
            select_bounded_sticker_palette,
        )

        segments: list[str] = []
        raw_stickers = caps_obj.get("sticker_options")
        if isinstance(raw_stickers, (list, tuple)) and raw_stickers:
            vault_by_id: dict[str, StickerVaultEntry] = {}
            default_catalog = Path("data/sticker_vault/catalog.json")
            if default_catalog.is_file():
                try:
                    vault_by_id = {
                        entry.option_id: entry for entry in read_sticker_vault_entries()
                    }
                except Exception:
                    vault_by_id = {}
            meme_entries: list[StickerVaultEntry] = []
            face_items: list[str] = []
            for opt in raw_stickers:
                if not isinstance(opt, dict):
                    continue
                oid = str(opt.get("option_id") or "").strip()
                lbl = _sanitize_tail_prose(opt.get("label") or "", max_len=120)
                if not oid:
                    continue
                if oid.startswith("meme:"):
                    vmeta = vault_by_id.get(oid)
                    opt_note = _sanitize_tail_prose(opt.get("sticker_note") or "", max_len=64)
                    opt_mood = _sanitize_tail_prose(opt.get("mood_tag") or "", max_len=24)
                    allow_vault_note = bool(
                        vmeta is not None
                        and not opt_note
                        and (not lbl or lbl == vmeta.label or lbl.startswith("自存["))
                    )
                    opt_use = opt.get("use_count")
                    use_count = (
                        opt_use
                        if isinstance(opt_use, int) and not isinstance(opt_use, bool) and opt_use >= 0
                        else (vmeta.use_count if vmeta is not None else 0)
                    )
                    source = str(
                        opt.get("source")
                        or (vmeta.source if vmeta is not None else "")
                        or (
                            "collected_by_character"
                            if (opt_note or lbl.startswith("自存["))
                            else "harvested_inbound"
                            if oid.startswith("meme:user_")
                            else "builtin"
                        )
                    ).strip()
                    meme_entries.append(
                        StickerVaultEntry(
                            option_id=oid,
                            label=lbl or (vmeta.label if vmeta is not None else oid),
                            filename="",
                            source=source,
                            sticker_note=(
                                opt_note
                                if opt_note
                                else (vmeta.sticker_note if allow_vault_note and vmeta is not None else "")
                            ),
                            mood_tag=(
                                opt_mood
                                if opt_mood
                                else (vmeta.mood_tag if allow_vault_note and vmeta is not None else "")
                            ),
                            collected_at=str(
                                opt.get("collected_at")
                                or (vmeta.collected_at if vmeta is not None else "")
                            ),
                            use_count=use_count,
                            last_used_at=str(
                                opt.get("last_used_at")
                                or (vmeta.last_used_at if vmeta is not None else "")
                            ),
                        )
                    )
                else:
                    zh_face = _QQ_FACE_LABEL_ZH.get(oid)
                    if zh_face:
                        face_items.append(f"{oid}({zh_face})")
                    else:
                        head = lbl.split("[", 1)[0].strip()
                        face_items.append(f"{oid}({head[:10]})" if head else oid)
            recent_used_sticker_ids: list[str] = []
            seen_recent_sticker_ids: set[str] = set()
            for row in dialogue_rows[-10:]:
                if not isinstance(row, Mapping):
                    continue
                sp = str(row.get("speaker") or "").strip().lower()
                if sp and sp not in {"companion", "self", "assistant", "我"}:
                    continue
                candidates: list[str] = []
                raw_sid = row.get("sticker_id")
                if isinstance(raw_sid, str) and raw_sid.strip():
                    candidates.append(raw_sid.strip())
                raw_srefs = row.get("sticker_refs")
                if isinstance(raw_srefs, (list, tuple)):
                    candidates.extend(
                        str(r).strip() for r in raw_srefs if isinstance(r, str) and str(r).strip()
                    )
                raw_txt = row.get("text")
                if isinstance(raw_txt, str) and "meme:" in raw_txt:
                    candidates.extend(re.findall(r"\bmeme:[a-z0-9_-]{1,64}\b", raw_txt))
                for sid in candidates:
                    if sid.startswith("meme:") and sid not in seen_recent_sticker_ids:
                        seen_recent_sticker_ids.add(sid)
                        recent_used_sticker_ids.append(sid)
            selected_memes = select_bounded_sticker_palette(
                meme_entries,
                rotation_seed=rotation_seed,
                recent_used_ids=recent_used_sticker_ids,
                max_total=8,
                max_collected_recent=2,
                max_frequent=2,
                max_exploration=4,
            )
            meme_rendered = [format_sticker_palette_entry(entry) for entry in selected_memes]
            face_budget = max(4, 12 - len(meme_rendered))
            if len(face_items) > face_budget:
                rotated_faces = sorted(
                    face_items,
                    key=lambda item: hashlib.sha256(
                        f"{rotation_seed}|face|{item}".encode("utf-8")
                    ).hexdigest(),
                )
                shown_faces = rotated_faces[:face_budget]
            else:
                shown_faces = face_items[:face_budget]
            shown = [*meme_rendered, *shown_faces]
            if shown:
                segments.append('表情包{"sticker_id":"ID"}：' + " / ".join(shown))

        is_pure_synthetic_notice = False
        if isinstance(cur_msg_obj, Mapping):
            raw_b_ids_chk = cur_msg_obj.get("inbound_bubble_ids")
            has_real_bubble = isinstance(raw_b_ids_chk, (list, tuple)) and any(
                _is_real_qq_message_id(bid) for bid in raw_b_ids_chk
            )
            r_target_str = str(cur_msg_obj.get("reaction_target_message_id") or "").strip()
            p_mid_str = str(cur_msg_obj.get("platform_message_id") or "").strip()
            t_str = str(cur_msg_obj.get("text") or "").strip()
            if not has_real_bubble and (
                bool(cur_msg_obj.get("reaction_target_is_synthetic"))
                or r_target_str.startswith(_NON_REACTABLE_NOTICE_PREFIXES)
                or p_mid_str.startswith(_NON_REACTABLE_NOTICE_PREFIXES)
                or (
                    recalled_ctx is not None
                    and not _is_real_qq_message_id(r_target_str)
                )
                or (
                    t_str.startswith("[对方在QQ戳了戳你]")
                    and "\n" not in t_str
                    and not _is_real_qq_message_id(r_target_str)
                )
            ):
                is_pure_synthetic_notice = True

        raw_reactions = caps_obj.get("reaction_options")
        if (
            not is_pure_synthetic_notice
            and isinstance(raw_reactions, (list, tuple))
            and raw_reactions
        ):
            r_rendered: list[str] = []
            for opt in raw_reactions:
                if not isinstance(opt, dict):
                    continue
                rid = str(opt.get("option_id") or "").strip()
                if not rid:
                    continue
                zh = _REACTION_LABEL_ZH.get(rid)
                r_rendered.append(f"{rid}({zh})" if zh else rid)
            if r_rendered:
                segments.append('贴表情{"reaction_id":"ID"}：' + "/".join(r_rendered[:10]))

        voice_note = getattr(friction_snap, "voice_friction_note", None)
        if getattr(friction_snap, "voice_inconvenient", False) and voice_note:
            segments.append(
                f'语音：{{"voice":"（平实语气）口语台词"}}（此刻环境：{voice_note}）'
            )
        else:
            segments.append('语音：{"voice":"（平实语气）口语台词"}')
        segments.append('戳一戳：{"poke":true}')

        if isinstance(cur_msg_obj, Mapping):
            raw_b_ids = cur_msg_obj.get("inbound_bubble_ids")
            raw_b_txts = cur_msg_obj.get("inbound_bubbles")
            if (
                isinstance(raw_b_ids, (list, tuple))
                and isinstance(raw_b_txts, (list, tuple))
                and len(raw_b_ids) == len(raw_b_txts)
                and len(raw_b_ids) >= 2
            ):
                pairs = [
                    f"{str(bid).strip()}:{_sanitize_tail_prose(bt, max_len=10)}"
                    for bid, bt in zip(raw_b_ids[:6], raw_b_txts[:6], strict=True)
                    if _is_real_qq_message_id(str(bid).strip())
                ]
                if pairs:
                    segments.append(
                        "引用单条：[CQ:reply,id=<ID>] 内容（本轮：" + " / ".join(pairs) + "）"
                    )
            else:
                quotable_pairs: list[str] = []
                seen_q_ids: set[str] = set()
                recalled_mid = (
                    str(recalled_ctx.get("recalled_message_id") or "").strip()
                    if isinstance(recalled_ctx, Mapping)
                    else ""
                )
                if recalled_mid:
                    seen_q_ids.add(recalled_mid)
                cur_mid_cand = str(
                    cur_msg_obj.get("reaction_target_message_id")
                    or cur_msg_obj.get("platform_message_id")
                    or ""
                ).strip()
                cur_txt_cand = _sanitize_tail_prose(cur_msg_obj.get("text") or "", max_len=10)
                if (
                    _is_real_qq_message_id(cur_mid_cand)
                    and cur_mid_cand not in seen_q_ids
                    and cur_txt_cand
                    and not cur_txt_cand.startswith("[对方撤回")
                ):
                    seen_q_ids.add(cur_mid_cand)
                    quotable_pairs.append(f"{cur_mid_cand}:{cur_txt_cand}")
                for row in reversed(dialogue_rows):
                    if len(quotable_pairs) >= 3:
                        break
                    if not isinstance(row, Mapping):
                        continue
                    sp = str(row.get("speaker") or "").strip().lower()
                    if sp and sp not in {"counterpart", "user", "对方", "他"}:
                        continue
                    mid_val = str(
                        row.get("reply_message_id")
                        or row.get("msg_id")
                        or row.get("platform_message_id")
                        or ""
                    ).strip().removeprefix("qq-message:")
                    if not _is_real_qq_message_id(mid_val) or mid_val in seen_q_ids:
                        continue
                    r_snip = _sanitize_tail_prose(row.get("text") or "", max_len=10)
                    if not r_snip or r_snip.startswith("[对方撤回"):
                        continue
                    seen_q_ids.add(mid_val)
                    quotable_pairs.append(f"{mid_val}:{r_snip}")
                if quotable_pairs:
                    segments.append(
                        "引用单条：[CQ:reply,id=<ID>] 内容（近期：" + " / ".join(quotable_pairs) + "）"
                    )

        collectable_img_ref: str | None = None
        if (
            isinstance(copresence_anchor, Mapping)
            and copresence_anchor.get("kind") == "inbound_image"
            and isinstance(copresence_anchor.get("attachment_ref"), str)
            and copresence_anchor["attachment_ref"].strip()
        ):
            collectable_img_ref = copresence_anchor["attachment_ref"].strip()
        elif isinstance(cur_msg_obj, Mapping):
            for r in cur_msg_obj.get("attachment_refs") or ():
                if isinstance(r, str) and r.strip().startswith("qq-attachment:image:"):
                    collectable_img_ref = r.strip()
                    break
        if collectable_img_ref:
            segments.append(
                f'收藏对方表情：可选collect_sticker{{"attachment_ref":"{collectable_img_ref}","sticker_note":"自用备注","mood_tag":"情绪词"}}'
            )

        photo_hints = getattr(friction_snap, "shareable_photo_hints", ()) or ()
        if photo_hints and caps_obj.get("media_request_mode") == "candidate_only":
            segments.append("手头可分享画面（设photo:true可附发）：" + " / ".join(photo_hints))
        recall_clause = _format_recallable_palette_clause(
            recallable_msgs,
            sticker_labels=_sticker_label_map_from_capabilities(caps_obj),
        )
        if recall_clause:
            segments.append(recall_clause)
        if not segments:
            return None
        return "手边可用的QQ表达（文字、语音、表情包、贴表情、引用单条或戳一戳按当下心情自然取用）：" + "；".join(segments)

    cur_msg_palette = result.get("current_trigger_message")
    if isinstance(cur_msg_palette, dict):
        from ..plugins.campus_life.embodied_friction import project_embodied_friction
        from ..plugins.campus_life.walking_in import _walking_in_somatic_rhythm_clause
        from .counterpart_rhythm_contrast import measure_counterpart_rhythm_contrast
        from .fuzzy_trace_hygiene import (
            CURRENT_INNER_MOMENT_MAX_CHARS,
            _NON_PRESENT_INNER_MOMENT_PREFIXES,
            _split_top_level_clauses,
            append_ellipsis_balanced,
        )

        inner_now_str = str(cur_msg_palette.get("current_inner_moment") or "")
        logical_dt_for_friction = _recorded_second(
            raw_logical_time
            or (snapshot.get("logical_time") if isinstance(snapshot, dict) else None)
            or materials.get("logical_time")
        )
        friction_snap = project_embodied_friction(
            logical_time=logical_dt_for_friction,
            world_planning=materials.get("world_planning"),
            current_activities=materials.get("current_activities"),
            situation=materials.get("situation"),
            moments_i_can_share=materials.get("moments_i_can_share"),
            inner_moment_text=inner_now_str,
        )
        updated_cur_msg = dict(cur_msg_palette)
        if (
            friction_snap.occupied_clause
            and friction_snap.occupied_clause not in inner_now_str
            and "物理现场约束：" not in inner_now_str
            and "正在进行，此刻在教室听课" not in inner_now_str
        ):
            inner_now_str = (
                f"{inner_now_str}；{friction_snap.occupied_clause}"
                if inner_now_str
                else friction_snap.occupied_clause
            )
            updated_cur_msg["current_inner_moment"] = inner_now_str
        somatic_clause = _walking_in_somatic_rhythm_clause(
            logical_time=logical_dt_for_friction,
            recently_ended_activities=materials.get("recently_ended_activities"),
            recent_self_experiences=materials.get("recent_self_experiences"),
            affect=materials.get("affect"),
        )
        if somatic_clause and "此刻身心底色：" not in inner_now_str:
            if not inner_now_str:
                inner_now_str = somatic_clause[:CURRENT_INNER_MOMENT_MAX_CHARS]
                updated_cur_msg["current_inner_moment"] = inner_now_str
            elif (
                len(inner_now_str) + 1 + len(somatic_clause) <= CURRENT_INNER_MOMENT_MAX_CHARS
                or any(p in inner_now_str for p in _NON_PRESENT_INNER_MOMENT_PREFIXES)
            ):
                inner_now_str = f"{inner_now_str}；{somatic_clause}"
                updated_cur_msg["current_inner_moment"] = inner_now_str
            else:
                rem_budget = CURRENT_INNER_MOMENT_MAX_CHARS - len(inner_now_str) - 1
                if rem_budget >= 28:
                    clipped_somatic = append_ellipsis_balanced(
                        somatic_clause[: rem_budget - 1]
                    )
                    inner_now_str = f"{inner_now_str}；{clipped_somatic}"
                    updated_cur_msg["current_inner_moment"] = inner_now_str

        # Symmetric full-spectrum high-arousal affect physics (pure read-time, zero scripts):
        # 1) Acute Stage-1 (<= 2h, peak_arousal_bp >= 4500): prioritize raw stimulus excerpt
        #    + direct felt affect texture (此刻情绪余波) ahead of rationalized hypotheses.
        # 2) Containment tension carryover (>= 5000bp, un-discharged in recent <= 30m reply):
        #    inject concise valence-neutral physiological line without clipping 此刻情绪余波.
        if peak_arousal_for_window >= 4_500:
            affect_for_physics = pre_strip_affect if pre_strip_affect is not None else materials.get("affect")
            acute_residue = _walking_in_residue(
                materials.get("appraisals"),
                logical_dt_for_friction,
                peak_arousal_bp=peak_arousal_for_window,
                acute_only=True,
            )
            containment_clause = project_containment_tension_carryover(
                affect=affect_for_physics,
                appraisals=(
                    pre_prune_appraisals
                    if pre_prune_appraisals is not None
                    else materials.get("appraisals")
                ),
                recent_dialogue=raw_diag_rows_for_tail,
                recent_self_experiences=materials.get("recent_self_experiences"),
                logical_time=logical_dt_for_friction,
            )
            clauses_now = _split_top_level_clauses(inner_now_str) if inner_now_str.strip() else []
            if acute_residue:
                replaced_residue = False
                new_clauses: list[str] = []
                for cl in clauses_now:
                    if cl.startswith("还挂着"):
                        if not replaced_residue:
                            new_clauses.append(acute_residue)
                            replaced_residue = True
                    else:
                        new_clauses.append(cl)
                if not replaced_residue:
                    new_clauses.append(acute_residue)
                clauses_now = new_clauses
            lead_prefixes = ("此刻时间：", "对方在你上次开口后", "物理现场约束：")
            lead_clauses = [c for c in clauses_now if c.startswith(lead_prefixes)]
            affect_clauses = [
                c
                for c in clauses_now
                if not c.startswith(lead_prefixes) and c.startswith(("此刻情绪余波：", "还挂着"))
            ]
            other_clauses = [
                c
                for c in clauses_now
                if not c.startswith(lead_prefixes) and not c.startswith(("此刻情绪余波：", "还挂着"))
            ]
            # Put 此刻情绪余波 before 还挂着 so direct felt texture leads raw stimulus impact
            affect_clauses.sort(key=lambda c: 0 if c.startswith("此刻情绪余波：") else 1)
            if containment_clause and all(containment_clause not in c for c in clauses_now):
                insert_at = next(
                    (i + 1 for i, c in enumerate(affect_clauses) if c.startswith("此刻情绪余波：")),
                    len(affect_clauses),
                )
                affect_clauses.insert(insert_at, containment_clause)
            reordered = [*lead_clauses, *affect_clauses, *other_clauses]
            if reordered:
                has_non_present = any(
                    c.startswith(_NON_PRESENT_INNER_MOMENT_PREFIXES) for c in reordered
                )
                if not has_non_present:
                    protected_count = len(lead_clauses) + len(affect_clauses)
                    while (
                        len(reordered) > protected_count
                        and len("；".join(reordered)) > CURRENT_INNER_MOMENT_MAX_CHARS
                    ):
                        reordered.pop()
                inner_now_str = "；".join(reordered)
                updated_cur_msg["current_inner_moment"] = inner_now_str
        copresence_anchor = extract_shared_copresence_anchor(
            dialogue_rows=raw_diag_rows_for_tail,
            perception_items=materials.get("perception")
            if isinstance(materials.get("perception"), Sequence)
            and not isinstance(materials.get("perception"), (str, bytes))
            else None,
            photos_i_shared=materials.get("photos_i_shared")
            if isinstance(materials.get("photos_i_shared"), Sequence)
            and not isinstance(materials.get("photos_i_shared"), (str, bytes))
            else None,
            current_trigger_message=updated_cur_msg,
            logical_time=logical_dt_for_friction,
        )
        if copresence_anchor is not None:
            updated_cur_msg["shared_copresence_focus"] = copresence_anchor
        recalled_ctx = resolve_inbound_friend_recall_context(
            current_trigger_message=updated_cur_msg,
            dialogue_rows=raw_diag_rows_for_tail,
        )
        if recalled_ctx is not None:
            updated_cur_msg["recalled_counterpart_message"] = recalled_ctx
        cw_obj = result.get("context_window")
        recallable_now = (
            cw_obj.get("recallable_own_messages")
            if isinstance(cw_obj, dict)
            else None
        )
        if not recallable_now and isinstance(materials.get("recallable_own_messages"), list):
            recallable_now = materials["recallable_own_messages"]
        raw_turn_seed = str(
            updated_cur_msg.get("event_ref")
            or updated_cur_msg.get("observation_ref")
            or updated_cur_msg.get("platform_message_id")
            or updated_cur_msg.get("text")
            or ""
        )
        turn_seed_digest = (
            hashlib.sha256(raw_turn_seed.encode("utf-8")).hexdigest()[:24]
            if raw_turn_seed
            else ""
        )
        rotation_seed = "|".join(
            part
            for part in (
                str(raw_logical_time or "")[:10],
                turn_seed_digest,
            )
            if part
        )
        palette_str = _build_compact_qq_expressive_palette(
            result.get("expression_capabilities"),
            friction_snap=friction_snap,
            recallable_msgs=recallable_now,
            cur_msg_obj=updated_cur_msg,
            dialogue_rows=raw_diag_rows_for_tail,
            copresence_anchor=copresence_anchor,
            recalled_ctx=recalled_ctx,
            rotation_seed=rotation_seed,
        )
        if palette_str:
            updated_cur_msg["qq_expressive_palette"] = palette_str
        extra_cp_texts: list[str] = []
        conv_for_wp = materials.get("conversation")
        if isinstance(conv_for_wp, dict) and isinstance(conv_for_wp.get("entries"), list):
            for entry in conv_for_wp["entries"]:
                if isinstance(entry, dict) and isinstance(entry.get("line"), str):
                    ln = entry["line"].strip()
                    if ln.startswith("他") and "：" in ln:
                        body = ln.split("：", 1)[1].strip()
                        if body:
                            extra_cp_texts.append(body)
        facts_for_wp = materials.get("relevant_facts")
        fact_rows_wp = (
            facts_for_wp.get("items")
            if isinstance(facts_for_wp, dict) and isinstance(facts_for_wp.get("items"), list)
            else facts_for_wp
            if isinstance(facts_for_wp, list)
            else ()
        )
        for fact in fact_rows_wp:
            if not isinstance(fact, Mapping) or fact.get("privacy_class") == "withhold":
                continue
            subj = str(fact.get("subject_ref") or "").strip()
            excerpt = str(fact.get("source_excerpt") or "").strip()
            if not excerpt:
                continue
            if excerpt.startswith("【对方本人自述】") or subj.startswith(("user:", "counterpart")):
                clean_ex = excerpt.removeprefix("【对方本人自述】").strip()
                if clean_ex:
                    extra_cp_texts.append(clean_ex)
        rhythm_contrast = measure_counterpart_rhythm_contrast(
            dialogue_rows=raw_diag_rows_for_tail,
            current_trigger_message=updated_cur_msg,
            logical_time=logical_dt_for_friction,
            extra_counterpart_texts=extra_cp_texts,
        )
        rhythm_note = rhythm_contrast.render()
        if rhythm_note:
            updated_cur_msg["counterpart_rhythm_contrast"] = rhythm_note
        result["current_trigger_message"] = updated_cur_msg

    if prior_unanswered_texts and isinstance(result.get("current_trigger_message"), dict):
        cur_msg_u = dict(result["current_trigger_message"])
        cur_msg_u["unanswered_prior_counterpart_messages"] = prior_unanswered_texts[-6:]
        unanswered_note = (
            "对方在你上次开口后、发来本条消息前，还发过这些你尚未回复的话：“"
            + " / ".join(txt[:60] for txt in prior_unanswered_texts[-4:])
            + "”"
        )
        existing_inner = cur_msg_u.get("current_inner_moment")
        cur_msg_u["current_inner_moment"] = (
            f"{unanswered_note}；{existing_inner}"
            if isinstance(existing_inner, str) and existing_inner
            else unanswered_note
        )
        result["current_trigger_message"] = cur_msg_u
    photos_shared = materials.get("photos_i_shared")
    if isinstance(photos_shared, list):
        deictic_fixed_photos = []
        for p_item in photos_shared:
            if (
                isinstance(p_item, dict)
                and isinstance(p_item.get("when"), str)
                and p_item["when"].endswith("天前")
            ):
                p_copy = dict(p_item)
                for p_field in ("about", "line"):
                    p_val = p_copy.get(p_field)
                    if isinstance(p_val, str) and "昨天" in p_val:
                        p_copy[p_field] = p_val.replace("昨天", f"{p_item['when']}之前的")
                deictic_fixed_photos.append(p_copy)
            else:
                deictic_fixed_photos.append(p_item)
        materials["photos_i_shared"] = deictic_fixed_photos
    perception_items = materials.get("perception")
    if isinstance(perception_items, list):
        latest_chat_sec = max(dialogue_seconds) if dialogue_seconds else None
        kept_perception = []
        fallback_external_perception = []
        for p_item in perception_items:
            if not isinstance(p_item, dict):
                kept_perception.append(p_item)
                continue
            acc_sec = _recorded_second(p_item.get("accepted_at"))
            if (
                latest_chat_sec is not None
                and acc_sec is not None
                and (latest_chat_sec - acc_sec).total_seconds() > 6 * 3600
            ):
                if (
                    len(fallback_external_perception) < 2
                    and (latest_chat_sec - acc_sec).total_seconds() <= 48 * 3600
                    and (
                        p_item.get("headline")
                        or p_item.get("subjective_summary")
                        or p_item.get("licensed_summary")
                    )
                ):
                    fallback_external_perception.append(p_item)
                continue
            kept_perception.append(p_item)
        if not kept_perception and fallback_external_perception:
            kept_perception = fallback_external_perception
        if kept_perception:
            materials["perception"] = kept_perception
        else:
            materials.pop("perception", None)
    _enrich_relevant_facts_temporal_scope(materials.get("relevant_facts"), raw_logical_time)
    auto_pre = materials.get("automatic_prefetch")
    if isinstance(auto_pre, dict) and isinstance(auto_pre.get("items"), list):
        latest_settled_cp = max(settled_counterpart_seconds) if settled_counterpart_seconds else None
        visible_dialogue_refs = set(all_texts_by_id.keys())
        visible_dialogue_texts = set(all_texts_by_id.values())
        live_tail_rows = (
            [*(dialogue.get("stable_turns") or [])[-6:], *([dialogue["volatile_last_turn"]] if isinstance(dialogue.get("volatile_last_turn"), dict) else [])]
            if isinstance(dialogue, dict)
            else []
        )
        live_tail_dialogue_refs = {
            ref_id
            for row in live_tail_rows
            if isinstance(row, dict)
            for ref_id in (row.get("dialogue_id") or row.get("source_ref"),)
            if isinstance(ref_id, str) and ref_id
        }
        live_tail_dialogue_texts = {
            row["text"].strip()
            for row in live_tail_rows
            if isinstance(row, dict) and isinstance(row.get("text"), str) and row["text"].strip()
        }
        visible_fact_refs = {
            ref
            for f in (materials.get("relevant_facts") or ())
            if isinstance(f, dict)
            for ref in (f.get("source_ref") or f.get("fact_id"),)
            if isinstance(ref, str) and ref
        }
        visible_appraisal_refs: set[str] = set()
        cur_appraisals = materials.get("appraisals")
        if isinstance(cur_appraisals, dict) and isinstance(cur_appraisals.get("columns"), list):
            app_cols = cur_appraisals["columns"]
            if "ref" in app_cols:
                r_idx = app_cols.index("ref")
                app_rows = list(cur_appraisals.get("stable_rows") or [])
                if isinstance(cur_appraisals.get("volatile_last_row"), list):
                    app_rows.append(cur_appraisals["volatile_last_row"])
                visible_appraisal_refs = {
                    row[r_idx]
                    for row in app_rows
                    if isinstance(row, list) and len(row) > r_idx and isinstance(row[r_idx], str)
                }
        elif isinstance(cur_appraisals, list):
            visible_appraisal_refs = {
                a["source_ref"]
                for a in cur_appraisals
                if isinstance(a, dict) and isinstance(a.get("source_ref"), str)
            }
        visible_impression_refs = {
            imp["source_ref"]
            for imp in (materials.get("private_impressions") or ())
            if isinstance(imp, dict) and isinstance(imp.get("source_ref"), str)
        }
        visible_understanding_refs = {
            u["source_ref"]
            for u in (materials.get("memory_understandings") or ())
            if isinstance(u, dict) and isinstance(u.get("source_ref"), str)
        }
        recalled_boost_refs = _collect_recalled_boost_refs(materials)
        kept_auto_items = []
        non_dup_auto_items = []
        for item in auto_pre["items"]:
            if not isinstance(item, dict):
                kept_auto_items.append(item)
                non_dup_auto_items.append(item)
                continue
            src_ref = item.get("source_ref")
            is_read_boosted = (
                (isinstance(src_ref, str) and src_ref in recalled_boost_refs)
                or (isinstance(item.get("recall_count"), int) and item["recall_count"] > 0)
            )
            occ_to = _recorded_second(item.get("occurred_to") or item.get("occurred_from"))
            if item.get("source_slice") == "private_impressions" and latest_settled_cp is not None:
                imp_bp = item.get("importance_bp") if isinstance(item.get("importance_bp"), int) else 0
                raw_txt = str(item.get("text") or "")
                if (
                    occ_to is not None
                    and occ_to < latest_settled_cp
                    and any(c_ts > occ_to for c_ts in companion_seconds)
                    and any(
                        kw in raw_txt
                        for kw in ("没下文", "没人接", "还没回", "晾了一整天", "回了个眼睛表情")
                    )
                ):
                    continue
                if (
                    not is_read_boosted
                    and occ_to is not None
                    and occ_to < latest_settled_cp
                    and (latest_settled_cp - occ_to).total_seconds() >= 180
                    and imp_bp < 6500
                ):
                    continue
            text_val = item.get("text")
            src_slice = item.get("source_slice")
            if (
                not is_read_boosted
                and src_slice == "recalled_emotional_associations"
                and latest_settled_cp is not None
                and occ_to is not None
                and occ_to <= latest_settled_cp
                and (latest_settled_cp - occ_to).total_seconds() <= 6 * 3600
                and isinstance(src_ref, str)
                and src_ref not in visible_appraisal_refs
            ):
                continue
            if isinstance(text_val, str) and (
                src_slice == "recalled_emotional_associations"
                or text_val.startswith("Remembered private interpretation — ")
            ):
                text_val = _clean_prefetch_appraisal_text(text_val)
                item["text"] = text_val
            if isinstance(text_val, str) and (
                (isinstance(src_ref, str) and src_ref.startswith("dialogue-episode:"))
                or text_val.startswith("一段聊天：")
            ):
                ep_bodies = _episode_line_bodies(text_val)
                if ep_bodies and not any(_has_substantive_word_chars(b) for b in ep_bodies):
                    continue
            else:
                ep_bodies = []
            is_working_mem_dup = False
            if isinstance(src_ref, str) and (
                src_ref in visible_fact_refs
                or src_ref in visible_appraisal_refs
                or src_ref in visible_dialogue_refs
                or src_ref in visible_impression_refs
                or src_ref in visible_understanding_refs
                or (
                    src_ref.startswith("dialogue-episode:")
                    and src_ref.removeprefix("dialogue-episode:") in live_tail_dialogue_refs
                )
            ):
                is_working_mem_dup = True
            elif (
                src_slice == "recent_dialogue"
                and isinstance(text_val, str)
                and (
                    text_val.strip() in live_tail_dialogue_texts
                    or (ep_bodies and all(b in live_tail_dialogue_texts for b in ep_bodies))
                )
            ):
                is_working_mem_dup = True
            kept_auto_items.append(item)
            if not is_working_mem_dup:
                non_dup_auto_items.append(item)
        final_auto_items = non_dup_auto_items if non_dup_auto_items else kept_auto_items[:1]
        if recalled_boost_refs:
            boosted_front = [
                it
                for it in final_auto_items
                if isinstance(it, dict)
                and (
                    (isinstance(it.get("source_ref"), str) and it["source_ref"] in recalled_boost_refs)
                    or (isinstance(it.get("recall_count"), int) and it["recall_count"] > 0)
                )
            ]
            rest_auto = [it for it in final_auto_items if it not in boosted_front]
            final_auto_items = boosted_front + rest_auto
        auto_pre["items"] = final_auto_items
    from .contracts import chat_disclosure_ledger_scope, lookup_chat_disclosure_ledger
    recallable_own_messages: list[dict[str, object]] = []
    with chat_disclosure_ledger_scope(
        lookup_chat_disclosure_ledger(
            world_id=snapshot.get("world_id") if isinstance(snapshot, dict) else None,
            cursor=snapshot.get("cursor") if isinstance(snapshot, dict) else None,
        )
    ) as active_disclosure_ledger:
        if active_disclosure_ledger is not None and active_disclosure_ledger.recallable_own_messages:
            recallable_own_messages = [
                dict(item) for item in active_disclosure_ledger.recallable_own_messages
            ]
        elif isinstance(materials.get("recallable_own_messages"), list):
            recallable_own_messages = [
                dict(item)
                for item in materials["recallable_own_messages"]
                if isinstance(item, dict) and item.get("message_id")
            ]
        if recallable_own_messages and isinstance(result.get("current_trigger_message"), dict):
            cur_for_rec = result["current_trigger_message"]
            existing_pal = cur_for_rec.get("qq_expressive_palette")
            rec_clause = _format_recallable_palette_clause(
                recallable_own_messages,
                sticker_labels=_sticker_label_map_from_capabilities(
                    result.get("expression_capabilities")
                ),
            )
            if isinstance(existing_pal, str) and existing_pal and rec_clause and "recall_message_id" not in existing_pal:
                result["current_trigger_message"] = {
                    **cur_for_rec,
                    "qq_expressive_palette": f"{existing_pal}；{rec_clause}",
                }
        shortcuts = _citable_memory_shortcuts(
            materials,
            result.get("expression_hard_boundaries"),
            logical_time=(
                (snapshot.get("cursor") or {}).get("logical_time")
                if isinstance(snapshot.get("cursor"), dict)
                and (snapshot.get("cursor") or {}).get("logical_time")
                else snapshot.get("logical_time") or materials.get("logical_time")
            ),
        )
        cur_trig_msg = result.get("current_trigger_message")
        trig_text_for_atlas = (
            str(cur_trig_msg.get("text") or "").strip()
            if isinstance(cur_trig_msg, Mapping)
            else ""
        )
        core_life_atlas = _build_core_life_atlas(
            materials,
            shortcuts,
            boundaries=result.get("expression_hard_boundaries"),
            logical_time=raw_logical_time,
            preserved_rel_authored_signals=preserved_rel_authored_signals,
            trigger_text=trig_text_for_atlas,
        )
        inner_continuity_narrative = _build_inner_continuity_narrative(
            materials,
            core_life_atlas=core_life_atlas,
        )
        _annotate_unshared_materials_and_trigger(
            result,
            materials,
            shortcuts=shortcuts,
            core_life_atlas=core_life_atlas,
        )
        memory_tree = _build_memory_tree_index(
            materials,
            shortcuts,
            boundaries=result.get("expression_hard_boundaries"),
            logical_time=raw_logical_time,
        )
        attention_spotlight = _build_attention_spotlight(
            snapshot=snapshot if isinstance(snapshot, Mapping) else None,
            result=result,
            materials=materials,
            shortcuts=shortcuts,
            core_life_atlas=core_life_atlas,
        )
        from .contracts import INNER_RETENTION_MATERIAL_KEY, _instant, _rendered_inner_retention
        if INNER_RETENTION_MATERIAL_KEY in materials:
            refreshed_retention = _rendered_inner_retention(
                materials, _instant(raw_logical_time)
            )
            if refreshed_retention is not None:
                materials[INNER_RETENTION_MATERIAL_KEY] = refreshed_retention
            else:
                materials.pop(INNER_RETENTION_MATERIAL_KEY, None)
    _apply_faded_grain_to_prefetch_materials(materials, logical_time=raw_logical_time)
    from ..plugins import default_plugin_registry
    default_plugin_registry().run_present_hooks(result, materials)
    conv_obj = materials.get("conversation") if isinstance(materials, dict) else None
    if isinstance(conv_obj, dict) and isinstance(conv_obj.get("entries"), list):
        from .fuzzy_trace_hygiene import prettify_dialogue_history_line

        post_sticker_labels = _sticker_label_map_from_capabilities(
            result.get("expression_capabilities")
        )
        conv_obj["entries"] = [
            {
                **entry,
                "line": prettify_dialogue_history_line(
                    entry["line"],
                    sticker_labels=post_sticker_labels,
                ),
            }
            if isinstance(entry, dict) and isinstance(entry.get("line"), str)
            else entry
            for entry in conv_obj["entries"]
        ]
    has_correction = "role_result_correction" in result
    correction = result.pop("role_result_correction", None)
    if include_delivery_overlap:
        timing = _dialogue_observation_timing(materials.get("recent_dialogue"))
        result["dialogue_observation_timing"] = timing
    result["context_window"] = {
        "contract": "inbound-narrative-window.2" if include_delivery_overlap else CONTRACT,
        "scope": "model_presentation_only_not_deletion_or_complete_history",
        "omitted": omitted,
        **({"citable_memory_shortcuts": shortcuts} if shortcuts else {}),
        **({"memory_tree": memory_tree} if memory_tree else {}),
        **({"core_life_atlas": core_life_atlas} if core_life_atlas else {}),
        **({"inner_continuity_narrative": inner_continuity_narrative} if inner_continuity_narrative else {}),
        **({"attention_spotlight": attention_spotlight} if attention_spotlight else {}),
        **(
            {"recallable_own_messages": recallable_own_messages}
            if recallable_own_messages
            else {}
        ),
        "instruction": (
            "这是本轮展示窗口，只呈现近期片段；更早的发言和旧解释仍可检索，未在本窗口出现也不代表没发生。"
            "当前情绪、关系、事实和未完成事项仍保留，如何回应由你决定。"
        ),
    }
    if has_correction:
        result["role_result_correction"] = correction
    anchors_list = [dict(item) for item in (spoken_style_anchors or ()) if item]
    jargon_list = [dict(item) for item in (recent_jargon or ()) if item]
    if anchors_list:
        result["context_window"]["spoken_style_anchors"] = anchors_list
    if jargon_list:
        result["context_window"]["recent_jargon"] = jargon_list
    if anchors_list or jargon_list:
        result["context_window"]["style_memory_note"] = (
            "仅作平时的语感痕迹参考，不必复述原句或硬往当下塞词。"
        )
    return result
