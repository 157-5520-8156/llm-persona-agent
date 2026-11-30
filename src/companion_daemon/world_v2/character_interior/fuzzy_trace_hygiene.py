from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import lru_cache
import json
import re

_CLEAN_SEGMENT_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]+")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_COMPANION_PREFIX_RE = re.compile(r"^我(?:（[^）]*）)?：")
_SPEAKER_PREFIX_RE = re.compile(r"^(?:我|他|她|对方)(?:（[^）]*）)?：")
_ACTIVE_SESSION_COMPANION_PREFIX_RE = re.compile(r"^我(?:（\d+\s*(?:秒|分钟)前）)?：")
_MEDIA_MARKER_RE = re.compile(r"：\[(?:一张|发了|语音|表情|撤回|戳了)")
_PRESERVED_MEDIA_MARKER_RE = re.compile(r"：\[(?:一张|发了一张|语音|撤回|戳了)")
_INLINE_EXPRESSION_MARKER_RE = re.compile(r"：\[(?:发了个表情包|表情回应)(?:[：:]|\])")
_CQ_REPLY_PREFIX_RE = re.compile(r"^\[CQ:reply,id=(?:qq-message:)?[A-Za-z0-9_-]{1,64}\]\s*")
_CQ_RECALL_RE = re.compile(r"^\[CQ:recall,id=(?:qq-message:)?[A-Za-z0-9_-]{1,64}\]\Z")
_CQ_VOICE_PREFIX_RE = re.compile(r"^\[CQ:voice\]\s*")
_VOICE_MARKER_PREFIX_RE = re.compile(r"^\[语音\]\s*")
_REF_TOKEN_RE = re.compile(r"\[S\d+(?:\s*➔\s*S\d+)*\]")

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
    "qq-face:1": "撇嘴",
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


@lru_cache(maxsize=1)
def _builtin_sticker_labels() -> dict[str, str]:
    labels: dict[str, str] = dict(_QQ_FACE_LABEL_ZH)
    try:
        from ..sticker_vault import BUILTIN_MEME_ENTRIES

        for entry in BUILTIN_MEME_ENTRIES:
            short = str(entry.label or "").split("[", 1)[0].strip()
            if entry.option_id and short:
                labels[entry.option_id] = short
    except Exception:
        pass
    return labels


def prettify_dialogue_history_text(
    raw: str,
    *,
    sticker_labels: Mapping[str, str] | None = None,
) -> str:
    """Render stored outbound/inbound wire payloads into clean human-readable dialogue text.

    Prevents raw transport JSON (`{"sticker_id":...}`, `{"reaction_id":...}`) and
    raw `[CQ:reply,id=...]` prefixes from leaking into `live_chat_window`,
    `recent_dialogue`, or 2-minute recall previews as artificial few-shot templates.
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    if _CQ_RECALL_RE.match(text):
        return "[撤回了刚才发的一条消息]"
    if text == "[CQ:poke]":
        return "[戳了戳对方]"
    if text.startswith("{") and text.endswith("}"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            sid = parsed.get("sticker_id")
            if isinstance(sid, str) and sid.strip():
                sid_clean = sid.strip()
                label = ""
                if sticker_labels and sid_clean in sticker_labels:
                    label = str(sticker_labels[sid_clean]).strip()
                if not label:
                    label = _builtin_sticker_labels().get(sid_clean, "")
                if not label:
                    label = sid_clean.removeprefix("meme:").removeprefix("qq-face:")
                return f"[发了个表情包：{label}]"
            rid = parsed.get("reaction_id")
            if isinstance(rid, str) and rid.strip():
                rid_clean = rid.strip()
                r_label = _REACTION_LABEL_ZH.get(rid_clean, rid_clean)
                return f"[表情回应：{r_label}]"
            if isinstance(parsed.get("recall_message_id"), str) and parsed["recall_message_id"].strip():
                return "[撤回了刚才发的一条消息]"
            if parsed.get("poke") is True:
                return "[戳了戳对方]"
    had_reply_prefix = False
    if _CQ_REPLY_PREFIX_RE.match(text):
        had_reply_prefix = True
        text = _CQ_REPLY_PREFIX_RE.sub("", text, count=1).strip()
        if not text:
            return "[引用回复]"
    if _CQ_VOICE_PREFIX_RE.match(text):
        voice_body = _CQ_VOICE_PREFIX_RE.sub("", text, count=1).strip()
        return f"[语音]{voice_body}" if voice_body else "[语音]"
    if had_reply_prefix:
        return text
    return text


def prettify_dialogue_history_line(
    line: str,
    *,
    sticker_labels: Mapping[str, str] | None = None,
) -> str:
    raw = str(line or "")
    m = _SPEAKER_PREFIX_RE.match(raw)
    if not m:
        return prettify_dialogue_history_text(raw, sticker_labels=sticker_labels)
    prefix = m.group(0)
    body = raw[len(prefix) :]
    cleaned = prettify_dialogue_history_text(body, sticker_labels=sticker_labels)
    return f"{prefix}{cleaned}" if cleaned else raw

# Long-term reflection / prehistory clause prefixes that already live in
# materials.memory_understandings / core_life_atlas / automatic_prefetch and
# must NEVER be copied a 2nd/3rd time into volatile current_inner_moment.
_NON_PRESENT_INNER_MOMENT_PREFIXES = (
    "近期活法与心气：",
    "我们平时的相处默契：",
    "脑海顺带闪过的旧事：",
    "平时对他的了解与喜好印象：",
    "平时自己的审美偏见与看法：",
    "心里悬着的好奇/未挑明念头：",
    "心里记挂他的近况：",
    "被勾起的你们旧话头/小梗：",
    "关系底色与近期相处：",
)

_HIGH_PRIORITY_INNER_MOMENT_PREFIXES = (
    "此刻时间：",
    "对方在你上次开口后",
    "物理现场约束：",
    "此刻正在：",
    "手头正忙：",
    "此刻身边正发生：",
    "当下环境：",
    "眼前环境余光：",
    "此刻间隙：",
    "此刻所处日常时段：",
    "手边刚刷到的闲事：",
    "此刻情绪余波：",
    "这股劲上一轮压着没露出来",
    "还挂着",
    "此刻身心底色：",
    "刚刚延续的心绪：",
    "此刻心里的关系拉扯：",
)

_OPEN_TO_CLOSE_BRACKET: dict[str, str] = {
    "（": "）",
    "(": ")",
    "【": "】",
    "[": "]",
    "「": "」",
    "“": "”",
}
_CLOSE_BRACKETS: frozenset[str] = frozenset(_OPEN_TO_CLOSE_BRACKET.values())


def _unclosed_bracket_suffix(text: str) -> str:
    """Return LIFO closing delimiters for any unclosed opening brackets in text."""
    stack: list[str] = []
    for ch in text:
        closer = _OPEN_TO_CLOSE_BRACKET.get(ch)
        if closer is not None:
            stack.append(closer)
        elif ch in _CLOSE_BRACKETS:
            if stack and stack[-1] == ch:
                stack.pop()
            elif ch in stack:
                for idx in range(len(stack) - 1, -1, -1):
                    if stack[idx] == ch:
                        del stack[idx:]
                        break
    return "".join(reversed(stack))


def append_ellipsis_balanced(prefix_text: str) -> str:
    """Append '…' and close any unclosed opening brackets in LIFO order."""
    trimmed = prefix_text.rstrip("，；｜、 （([【「“")
    if not trimmed:
        trimmed = prefix_text.rstrip("，；｜、 ")
    closing = _unclosed_bracket_suffix(trimmed)
    return f"{trimmed}…{closing}"

CURRENT_INNER_MOMENT_MAX_CHARS = 520

# Technical / authority top-level keys exempt from surface bracket normalization.
_SURFACE_NORMALIZATION_SKIP_KEYS = frozenset(
    {
        "expression_hard_boundaries",
        "appraisal_affect_hard_boundaries",
        "expression_capabilities",
        "reference_dictionary",
        "request",
        "cursor",
        "dialogue_observation_timing",
        "plan_management",
        "personal_action_evidence",
        "source_ref_aliases",
        "world_claim_source_refs",
        "biographical_coordinate_authority",
    }
)

# Universal structural pronouns & basic grammatical particles excluded from
# character-level surface-tic concentration (no character-specific ban-words).
_CORE_GRAMMAR_CHARS = frozenset(
    "我你他她它的了在是有不也又就都还一吗呢吧啊呀哦嗯么嘛着过没好"
)

BASELINE_WORKING_MEMORY_COMPANION_BUBBLES = 6
ELEVATED_WORKING_MEMORY_COMPANION_BUBBLES = 4
HIGH_SNOWBALL_WORKING_MEMORY_COMPANION_BUBBLES = 3
MIN_SAMPLES_FOR_SELF_REPETITION = 6
ATTENUATION_ACTIVATION_THRESHOLD = 0.24


@dataclass(frozen=True, slots=True)
class SelfRepetitionReport:
    sample_size: int
    repetition_score: float
    char_df_excess: float
    top_bigram_coverage: float
    opener_concentration: float
    attenuation_active: bool
    attenuation_level: float
    working_memory_companion_bubbles: int


def _strip_speaker_prefix(line: str) -> str:
    text = str(line or "").strip()
    if not text:
        return ""
    if _COMPANION_PREFIX_RE.match(text):
        return _COMPANION_PREFIX_RE.sub("", text, count=1).strip()
    return text


def _content_bigrams(text: str) -> list[str]:
    bigrams: list[str] = []
    for seg in _CLEAN_SEGMENT_RE.findall(text):
        if len(seg) < 2:
            continue
        for idx in range(len(seg) - 1):
            bigrams.append(seg[idx : idx + 2])
    return bigrams


def _opening_stem(text: str) -> str:
    for seg in _CLEAN_SEGMENT_RE.findall(text):
        if seg:
            return seg[:2] if len(seg) >= 2 else seg
    return ""


def _clean_utterance_for_repetition(raw: str) -> str:
    body = _strip_speaker_prefix(raw)
    if not body or body.startswith("{"):
        return ""
    if _CQ_REPLY_PREFIX_RE.match(body):
        body = _CQ_REPLY_PREFIX_RE.sub("", body, count=1).strip()
    if _CQ_VOICE_PREFIX_RE.match(body):
        body = _CQ_VOICE_PREFIX_RE.sub("", body, count=1).strip()
    elif _VOICE_MARKER_PREFIX_RE.match(body):
        body = _VOICE_MARKER_PREFIX_RE.sub("", body, count=1).strip()
    if not body or body.startswith("[") or body.startswith("（") or body.startswith("{"):
        return ""
    return body


def measure_self_repetition(companion_texts: Sequence[str]) -> SelfRepetitionReport:
    """Pure statistical, vocabulary-free lexical self-repetition detector.

    Detects when the character's recent utterances collapse into repetitive
    surface characters, repetitive 2-grams, or repetitive sentence openers
    without using any ban-list or character-specific rules.
    """
    cleaned = [
        body
        for raw in companion_texts
        for body in (_clean_utterance_for_repetition(raw),)
        if len(body) >= 4
    ]
    sample = cleaned[-20:]
    n = len(sample)
    if n < MIN_SAMPLES_FOR_SELF_REPETITION:
        return SelfRepetitionReport(
            sample_size=n,
            repetition_score=0.0,
            char_df_excess=0.0,
            top_bigram_coverage=0.0,
            opener_concentration=0.0,
            attenuation_active=False,
            attenuation_level=0.0,
            working_memory_companion_bubbles=BASELINE_WORKING_MEMORY_COMPANION_BUBBLES,
        )

    char_doc_freq: Counter[str] = Counter()
    bigram_doc_freq: Counter[str] = Counter()
    opener_counts: Counter[str] = Counter()
    opener_char_counts: Counter[str] = Counter()

    for text in sample:
        for ch in {c for c in _CJK_CHAR_RE.findall(text) if c not in _CORE_GRAMMAR_CHARS}:
            char_doc_freq[ch] += 1
        for bg in set(_content_bigrams(text)):
            bigram_doc_freq[bg] += 1
        stem = _opening_stem(text)
        if stem:
            opener_counts[stem] += 1
            opener_char_counts[stem[0]] += 1

    # Top-3 non-core character document-frequency excess above natural baseline (~0.20)
    top_chars = [cnt / n for _ch, cnt in char_doc_freq.most_common(3) if cnt >= 3]
    if top_chars:
        mean_top3 = sum(top_chars) / 3.0
        char_df_excess = round(max(0.0, min(1.0, (mean_top3 - 0.16) / 0.28)), 4)
    else:
        char_df_excess = 0.0

    # Fraction of recent bubbles sharing the top repeated surface 2-grams
    top_bgs = [cnt for _bg, cnt in bigram_doc_freq.most_common(3) if cnt >= 2]
    if top_bgs:
        top1_cov = top_bgs[0] / n
        top3_cov = min(1.0, sum(top_bgs) / (n * 1.8))
        top_bigram_coverage = round(0.55 * top1_cov + 0.45 * top3_cov, 4)
    else:
        top_bigram_coverage = 0.0

    # Concentration of sentence opening stems / first chars across bubbles
    top_open_stem = max(opener_counts.values(), default=0) / n
    top_open_char = max(opener_char_counts.values(), default=0) / n
    opener_concentration = round(
        max(0.0, min(1.0, max((top_open_stem - 0.12) * 1.6, (top_open_char - 0.18) * 1.6))),
        4,
    )

    score = round(
        max(
            0.0,
            min(
                1.0,
                0.50 * char_df_excess
                + 0.30 * top_bigram_coverage
                + 0.20 * opener_concentration,
            ),
        ),
        4,
    )
    active = score >= ATTENUATION_ACTIVATION_THRESHOLD
    level = (
        round(
            max(0.0, min(1.0, (score - ATTENUATION_ACTIVATION_THRESHOLD) / 0.36)),
            4,
        )
        if active
        else 0.0
    )
    if level >= 0.55:
        wm_bubbles = HIGH_SNOWBALL_WORKING_MEMORY_COMPANION_BUBBLES
    elif active:
        wm_bubbles = ELEVATED_WORKING_MEMORY_COMPANION_BUBBLES
    else:
        wm_bubbles = BASELINE_WORKING_MEMORY_COMPANION_BUBBLES

    return SelfRepetitionReport(
        sample_size=n,
        repetition_score=score,
        char_df_excess=char_df_excess,
        top_bigram_coverage=top_bigram_coverage,
        opener_concentration=opener_concentration,
        attenuation_active=active,
        attenuation_level=level,
        working_memory_companion_bubbles=wm_bubbles,
    )


# Universal Mandarin pronouns/deictics/interjections/connectives that naturally open many
# unrelated chat turns; they require a higher 4/6 single-char threshold before triggering
# single-character opener lock-in (2-char stems like "我才"/"好吧" still trigger at 3/6).
_COMMON_SINGLE_CHAR_OPENERS = frozenset(
    "我你他她这那嗯啊哦哈好行对是不就其但可所也再刚现真"
)


@dataclass(frozen=True, slots=True)
class SelfOpenerLockinReport:
    turn_window_size: int
    locked_opener: str
    locked_hits: int
    repeated_bigrams: tuple[str, ...]
    repetition: SelfRepetitionReport
    lockin_active: bool
    severe: bool
    keep_verbatim_turns: int


def leading_clean_segment(raw: str) -> str:
    """Return the leading CJK/alphanumeric run of a cleaned utterance (empty if media/punct only)."""
    body = _clean_utterance_for_repetition(raw)
    if not body:
        return ""
    segs = _CLEAN_SEGMENT_RE.findall(body)
    return segs[0] if segs else ""


def detect_opener_and_phrase_lockin(
    turn_openers: Sequence[str],
    recent_bubbles: Sequence[str] | None = None,
) -> SelfOpenerLockinReport:
    """Pure statistical, vocabulary-free detector for turn-opener & phrase lock-in.

    Operates on turn-opening utterances (so 2nd bubbles in multi-bubble turns never dilute
    a locked-in 1st-bubble opener) plus recent unique bubbles for 2-gram repetition.
    Contains ZERO hardcoded vocabulary or ban-words.
    """
    cleaned_openers = [
        seg
        for raw in turn_openers
        for seg in (leading_clean_segment(raw),)
        if len(seg) >= 1
    ]
    window = cleaned_openers[-8:]
    w_len = len(window)

    # Deduplicate adjacent identical bubbles before scoring general lexical repetition
    raw_bubbles = list(recent_bubbles) if recent_bubbles is not None else list(turn_openers)
    cleaned_bubbles: list[str] = []
    for raw in raw_bubbles:
        body = _clean_utterance_for_repetition(raw)
        if not body:
            continue
        if cleaned_bubbles and cleaned_bubbles[-1] == body:
            continue
        cleaned_bubbles.append(body)

    rep = measure_self_repetition(cleaned_bubbles)

    locked_opener = ""
    locked_hits = 0
    if w_len >= 2:
        # Pure statistical check for standalone punctuated 1-char opener lock-in (e.g. "嗯，..." / "嗯……..."
        # where leading_clean_segment has len==1, distinct from normal multi-char clauses like "我去吃饭"):
        # triggers ONLY when the exact same standalone 1-char opener repeats >=2x in the last 3 turns
        # or >=3x in the last 8 turns (ZERO hardcoded vocabulary!).
        recent3_single = Counter(seg for seg in window[-3:] if len(seg) == 1)
        win8_single = Counter(seg for seg in window if len(seg) == 1)
        if recent3_single:
            s_tok, s_cnt3 = recent3_single.most_common(1)[0]
            if s_cnt3 >= 2:
                locked_opener, locked_hits = s_tok, win8_single[s_tok]
        if not locked_opener and win8_single:
            s_tok, s_cnt8 = win8_single.most_common(1)[0]
            if s_cnt8 >= 3:
                locked_opener, locked_hits = s_tok, s_cnt8
    if not locked_opener and w_len >= 3:
        c1: Counter[str] = Counter()
        c2: Counter[str] = Counter()
        c3: Counter[str] = Counter()
        for seg in window:
            c1[seg[0]] += 1
            if len(seg) >= 2:
                c2[seg[:2]] += 1
            if len(seg) >= 3:
                c3[seg[:3]] += 1

        top1, cnt1 = c1.most_common(1)[0]
        top2, cnt2 = c2.most_common(1)[0] if c2 else ("", 0)
        top3, cnt3 = c3.most_common(1)[0] if c3 else ("", 0)

        top1_qualifies = (cnt1 >= 4) or (
            cnt1 >= 3 and top1 not in _COMMON_SINGLE_CHAR_OPENERS
        )
        top2_qualifies = bool(top2) and cnt2 >= 3
        top3_qualifies = bool(top3) and cnt3 >= 3

        if top3_qualifies and cnt3 == cnt2 and (not top1_qualifies or cnt3 == cnt1):
            locked_opener, locked_hits = top3, cnt3
        elif top2_qualifies and (
            not top1_qualifies
            or top1 in _COMMON_SINGLE_CHAR_OPENERS
            or cnt2 == cnt1
        ):
            locked_opener, locked_hits = top2, cnt2
        elif top1_qualifies:
            locked_opener, locked_hits = top1, cnt1

    # Detect statistically over-represented content 2-grams & 3-grams across recent bubbles
    # (window=18 bubbles covers ~6-7 multi-bubble turns so 1-per-turn catchphrase loops get caught!).
    bg_counter: Counter[str] = Counter()
    tg_counter: Counter[str] = Counter()
    for body in cleaned_bubbles[-18:]:
        seen_bg: set[str] = set()
        seen_tg: set[str] = set()
        for seg in _CLEAN_SEGMENT_RE.findall(body):
            if len(seg) >= 2:
                for idx in range(len(seg) - 1):
                    bg = seg[idx : idx + 2]
                    if bg[0] in _CORE_GRAMMAR_CHARS and bg[1] in _CORE_GRAMMAR_CHARS:
                        continue
                    if locked_opener and bg.startswith(locked_opener):
                        continue
                    seen_bg.add(bg)
            if len(seg) >= 3:
                for idx in range(len(seg) - 2):
                    tg = seg[idx : idx + 3]
                    if all(ch in _CORE_GRAMMAR_CHARS for ch in tg):
                        continue
                    if locked_opener and tg.startswith(locked_opener):
                        continue
                    seen_tg.add(tg)
        for bg in seen_bg:
            bg_counter[bg] += 1
        for tg in seen_tg:
            tg_counter[tg] += 1

    # Prefer full 3-gram catchphrases (e.g., 3-char idioms/suffixes) over their overlapping 2-gram fragments
    top_tgs = [tg for tg, cnt in tg_counter.most_common(3) if cnt >= 3]
    top_bgs = [
        bg
        for bg, cnt in bg_counter.most_common(6)
        if cnt >= 3 and not any(bg in tg for tg in top_tgs)
    ]
    repeated_bgs = tuple((top_tgs + top_bgs)[:3])

    lockin_active = bool(locked_opener) or rep.attenuation_active or bool(repeated_bgs)
    severe = (locked_hits >= 4) or (rep.attenuation_level >= 0.55)
    keep_turns = 1 if severe else 2

    return SelfOpenerLockinReport(
        turn_window_size=w_len,
        locked_opener=locked_opener,
        locked_hits=locked_hits,
        repeated_bigrams=repeated_bgs,
        repetition=rep,
        lockin_active=lockin_active,
        severe=severe,
        keep_verbatim_turns=keep_turns,
    )


def apply_fuzzy_trace_live_window(
    live_lines: Sequence[str],
    *,
    working_memory_companion_bubbles: int = BASELINE_WORKING_MEMORY_COMPANION_BUBBLES,
    preserve_recent_minutes_folded: bool = False,
    active_session_companion_cap: int = BASELINE_WORKING_MEMORY_COMPANION_BUBBLES,
) -> list[str]:
    """Fuzzy-Trace working-memory attenuation for the volatile live chat window.

    Preserves 100% of counterpart (user) lines, 100% of media markers, and the
    newest working-memory companion bubbles verbatim, while omitting older
    companion verbatim echoes so Transformer induction heads stop re-copying
    stale surface-form verbal tics from earlier turns.

    When ``preserve_recent_minutes_folded=True`` (after older multi-bubble turns
    have already been folded into single compact lines), active-session lines
    (within the past hour) are protected up to ``active_session_companion_cap``
    so ongoing conversation turns are never erased into a wall of unanswered
    counterpart messages while older hour/day-old echoes remain pruned.
    """
    lines = [str(line) for line in live_lines if isinstance(line, str) and line.strip()]
    if not lines:
        return []
    companion_indices = [
        idx
        for idx, line in enumerate(lines)
        if _COMPANION_PREFIX_RE.match(line) and not _MEDIA_MARKER_RE.search(line)
    ]
    keep_limit = max(1, int(working_memory_companion_bubbles))
    if len(companion_indices) <= keep_limit:
        return lines
    keep_companion = set(companion_indices[-keep_limit:])
    if preserve_recent_minutes_folded:
        active_cap = max(keep_limit, int(active_session_companion_cap))
        active_indices = [
            idx
            for idx in companion_indices
            if _ACTIVE_SESSION_COMPANION_PREFIX_RE.match(lines[idx])
        ]
        keep_companion.update(active_indices[-active_cap:])
    companion_set = set(companion_indices)
    return [
        line
        for idx, line in enumerate(lines)
        if idx not in companion_set or idx in keep_companion
    ]


def extract_recent_companion_texts_from_displayed(displayed: object) -> list[str]:
    """Read recent companion utterance strings from a displayed inbound packet."""
    if not isinstance(displayed, dict):
        return []
    texts: list[str] = []
    seen: set[str] = set()

    def _add(raw: object) -> None:
        if not isinstance(raw, str):
            return
        body = _clean_utterance_for_repetition(raw)
        if body and body not in seen:
            seen.add(body)
            texts.append(body)

    snap = displayed.get("inner_life_snapshot")
    mats = snap.get("materials") if isinstance(snap, dict) else None
    if isinstance(mats, dict):
        conv = mats.get("conversation")
        if isinstance(conv, dict) and isinstance(conv.get("entries"), list):
            for entry in conv["entries"]:
                if isinstance(entry, dict) and isinstance(entry.get("line"), str):
                    if _COMPANION_PREFIX_RE.match(entry["line"]):
                        _add(entry["line"])
        rd = mats.get("recent_dialogue")
        rows: list[object] = []
        if isinstance(rd, list):
            rows.extend(rd)
        elif isinstance(rd, dict):
            for key in ("stable_turns", "volatile_tail"):
                sub = rd.get(key)
                if isinstance(sub, list):
                    rows.extend(sub)
            if isinstance(rd.get("volatile_last_turn"), dict):
                rows.append(rd["volatile_last_turn"])
        for row in rows:
            if (
                isinstance(row, dict)
                and row.get("speaker") == "companion"
                and row.get("delivery_state") != "unknown"
            ):
                _add(row.get("text"))
    cur_msg = displayed.get("current_trigger_message")
    if isinstance(cur_msg, dict) and isinstance(cur_msg.get("live_chat_window"), list):
        for line in cur_msg["live_chat_window"]:
            if isinstance(line, str) and _COMPANION_PREFIX_RE.match(line):
                body = _strip_speaker_prefix(line)
                for seg in body.split(" / "):
                    _add(seg)
    return texts


@dataclass(frozen=True, slots=True)
class WorldTextureHealthReport:
    sample_size: int
    repetition_score: float
    mean_char_length: float
    attenuation_active: bool


def _compact_world_gist(text: str, *, max_chars: int) -> str:
    cleaned = str(text or "").strip()
    if cleaned.startswith("（") and cleaned.endswith("）") and cleaned.count("（") == 1:
        cleaned = cleaned[1:-1].strip()
    if len(cleaned) <= max_chars:
        return cleaned
    window = cleaned[:max_chars]
    for sep in ("。", "！", "？", "\n", "；"):
        cut = window.rfind(sep)
        if cut >= max(24, max_chars // 2):
            candidate = window[: cut + 1].strip()
            closing = _unclosed_bracket_suffix(candidate)
            return f"{candidate}{closing}" if closing else candidate
    return append_ellipsis_balanced(window.rstrip("，、 "))


def measure_world_texture_health(
    world_texts: Sequence[str],
    *,
    min_samples: int = 4,
    verbose_length_threshold: float = 150.0,
) -> WorldTextureHealthReport:
    """Pure statistical, vocabulary-free self-healing detector for World Author prose."""
    cleaned = [
        str(t).strip()
        for t in world_texts
        if isinstance(t, str) and len(str(t).strip()) >= 8
    ]
    sample = cleaned[-12:]
    n = len(sample)
    if n < min_samples:
        return WorldTextureHealthReport(
            sample_size=n,
            repetition_score=0.0,
            mean_char_length=round(sum(len(s) for s in sample) / n, 1) if n else 0.0,
            attenuation_active=False,
        )
    mean_len = round(sum(len(s) for s in sample) / n, 1)
    rep = measure_self_repetition(sample)
    # Also detect cross-event 2-gram repetition even when 4 <= n < 6
    rep_score = rep.repetition_score
    if n < MIN_SAMPLES_FOR_SELF_REPETITION:
        bg_df: Counter[str] = Counter()
        for text in sample:
            for bg in set(_content_bigrams(text)):
                bg_df[bg] += 1
        top_bgs = [cnt for _bg, cnt in bg_df.most_common(3) if cnt >= 2]
        if top_bgs:
            rep_score = round(
                min(1.0, 0.55 * (top_bgs[0] / n) + 0.45 * min(1.0, sum(top_bgs) / (n * 1.8))),
                4,
            )
    active = rep.attenuation_active or rep_score >= 0.32 or mean_len > verbose_length_threshold
    return WorldTextureHealthReport(
        sample_size=n,
        repetition_score=rep_score,
        mean_char_length=mean_len,
        attenuation_active=active,
    )


def apply_world_texture_self_healing(
    rows: list[dict[str, object]],
    *,
    keep_recent_full: int = 2,
    recent_max_chars: int = 180,
    older_max_chars: int = 90,
) -> tuple[list[dict[str, object]], WorldTextureHealthReport]:
    """Attenuate verbose/repetitive World Author prose in recent_life_texture advisory.

    Identity pass-through when history is short or healthy. When statistical
    repetition or multi-event prose bloat is detected, trims older texture prose
    to concise factual skeletons while preserving 100% of source_ref/metadata.
    """
    env_texts: list[str] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        wc = row.get("world_consequence")
        if isinstance(wc, dict):
            env = wc.get("environment")
            if isinstance(env, dict) and isinstance(env.get("text"), str):
                env_texts.append(env["text"])
            elif isinstance(wc.get("environment_text"), str):
                env_texts.append(wc["environment_text"])
    report = measure_world_texture_health(env_texts)
    if not report.attenuation_active:
        return rows, report

    out: list[dict[str, object]] = []
    for idx, row in enumerate(rows):
        if not isinstance(row, dict):
            out.append(row)
            continue
        cap = recent_max_chars if idx < keep_recent_full else older_max_chars
        row_copy = dict(row)
        wc = row_copy.get("world_consequence")
        if isinstance(wc, dict):
            wc_copy = dict(wc)
            env = wc_copy.get("environment")
            if isinstance(env, dict) and isinstance(env.get("text"), str):
                trimmed = _compact_world_gist(env["text"], max_chars=cap)
                if trimmed != env["text"]:
                    wc_copy["environment"] = {**env, "text": trimmed}
            elif isinstance(wc_copy.get("environment_text"), str):
                trimmed = _compact_world_gist(wc_copy["environment_text"], max_chars=cap)
                if trimmed != wc_copy["environment_text"]:
                    wc_copy["environment_text"] = trimmed
            row_copy["world_consequence"] = wc_copy
        cr = row_copy.get("character_response")
        if isinstance(cr, dict):
            cr_copy = dict(cr)
            for rk in ("response_text", "text"):
                if isinstance(cr_copy.get(rk), str):
                    cr_copy[rk] = _compact_world_gist(cr_copy[rk], max_chars=min(cap, 100))
            row_copy["character_response"] = cr_copy
        out.append(row_copy)
    return out, report


def fold_older_companion_multibubble_runs(
    live_lines: Sequence[str],
    *,
    keep_recent_turns: int = 1,
    max_folded_chars: int = 56,
) -> list[str]:
    """Fold older multi-bubble companion runs into single compact lines.

    Breaks Channel-1 multi-bubble verbosity drag (where 95%+ multi-bubble history
    pulls the next turn into 3-5 bubbles) while preserving 100% of counterpart
    lines, 100% of photo/voice/recall/poke markers, and the newest
    ``keep_recent_turns`` companion turns verbatim. Interleaved sticker/reaction
    lines inside older text runs fold cleanly into the run instead of splitting
    the turn or leaking raw JSON/sticker-every-turn templates.
    """
    lines = [str(line) for line in live_lines if isinstance(line, str) and line.strip()]
    if not lines:
        return []

    def _is_foldable_companion(line: str) -> bool:
        return bool(_COMPANION_PREFIX_RE.match(line)) and not bool(
            _PRESERVED_MEDIA_MARKER_RE.search(line)
        )

    def _is_inline_expr_or_raw_json(line: str) -> bool:
        if _INLINE_EXPRESSION_MARKER_RE.search(line):
            return True
        body = _strip_speaker_prefix(line)
        return body.startswith("{") and body.endswith("}")

    def _turn_time_bucket(line: str) -> str:
        m = _COMPANION_PREFIX_RE.match(line)
        if not m:
            return ""
        prefix = m.group(0)
        if "天前" in prefix or "小时前" in prefix:
            return prefix
        return "recent"

    # Identify contiguous foldable companion runs (splitting across distinct day/hour buckets)
    runs: list[tuple[int, int]] = []
    idx = 0
    n = len(lines)
    while idx < n:
        if _is_foldable_companion(lines[idx]):
            start = idx
            bucket = _turn_time_bucket(lines[idx])
            while (
                idx < n
                and _is_foldable_companion(lines[idx])
                and _turn_time_bucket(lines[idx]) == bucket
            ):
                idx += 1
            runs.append((start, idx))
        else:
            idx += 1

    if not runs:
        return lines

    keep_runs = set(runs[-keep_recent_turns:]) if keep_recent_turns > 0 else set()
    _STALE_RUN_PREFIX_RE = re.compile(r"^我（(?:\d+\s*天前|(?:[2-9]|\d{2,})\s*小时前)）：")
    fold_by_start: dict[int, int] = {}
    for start, end in runs:
        if (end - start) < 2:
            continue
        is_stale_run = bool(_STALE_RUN_PREFIX_RE.match(lines[start]))
        if (start, end) not in keep_runs or is_stale_run:
            fold_by_start[start] = end
    if not fold_by_start:
        return lines

    out: list[str] = []
    cursor = 0
    while cursor < n:
        if cursor in fold_by_start:
            end = fold_by_start[cursor]
            m_prefix = _COMPANION_PREFIX_RE.match(lines[cursor])
            prefix = m_prefix.group(0) if m_prefix else "我："
            text_bodies = [
                _strip_speaker_prefix(lines[pos])
                for pos in range(cursor, end)
                if not _is_inline_expr_or_raw_json(lines[pos])
                and _strip_speaker_prefix(lines[pos])
            ]
            if text_bodies:
                joined = " / ".join(text_bodies)
                if len(joined) > max_folded_chars:
                    joined = joined[: max_folded_chars - 1].rstrip(" /，、。") + "…"
                out.append(f"{prefix}{joined}")
            else:
                out.append(lines[end - 1])
            cursor = end
        else:
            out.append(lines[cursor])
            cursor += 1
    return out


def normalize_legacy_surface_brackets(
    value: object,
    *,
    skip_keys: frozenset[str] = _SURFACE_NORMALIZATION_SKIP_KEYS,
) -> object:
    """Recursively normalize legacy Japanese corner brackets 「」 -> “” in prose views."""
    if isinstance(value, str):
        if "「" in value or "」" in value:
            return value.replace("「", "“").replace("」", "”")
        return value
    if isinstance(value, list):
        return [normalize_legacy_surface_brackets(item, skip_keys=skip_keys) for item in value]
    if isinstance(value, tuple):
        return tuple(normalize_legacy_surface_brackets(item, skip_keys=skip_keys) for item in value)
    if isinstance(value, dict):
        return {
            key: (
                val
                if key in skip_keys
                else normalize_legacy_surface_brackets(val, skip_keys=skip_keys)
            )
            for key, val in value.items()
        }
    return value


def _reflective_content_bigrams(text: str) -> set[str]:
    cleaned = _REF_TOKEN_RE.sub("", str(text or ""))
    cleaned = re.sub(r"^\[[^\]]{1,24}\]\s*", "", cleaned.strip())
    bgs = set()
    for bg in _content_bigrams(cleaned):
        if not (bg[0] in _CORE_GRAMMAR_CHARS and bg[1] in _CORE_GRAMMAR_CHARS):
            bgs.add(bg)
    return bgs


def _reflection_similarity(
    a_bgs: set[str],
    b_bgs: set[str],
) -> tuple[float, float]:
    if not a_bgs or not b_bgs:
        return 0.0, 0.0
    inter = len(a_bgs & b_bgs)
    if inter == 0:
        return 0.0, 0.0
    overlap = inter / min(len(a_bgs), len(b_bgs))
    jaccard = inter / len(a_bgs | b_bgs)
    return overlap, jaccard


def deduplicate_reflective_entries(
    items: Sequence[object],
    *,
    text_fn: Callable[[object], str],
    facet_fn: Callable[[object], str] | None = None,
    prefer_later: bool = False,
    overlap_threshold: float = 0.34,
) -> list[object]:
    """Pure statistical 2-gram deduplicator for self-authored reflections.

    Collapses near-duplicate self-ruminations (same grievance / same event
    paraphrased twice across consecutive background cycles) while preserving
    distinct memories and relative order.
    """
    seq = list(items)
    if len(seq) < 2:
        return seq

    order = list(range(len(seq) - 1, -1, -1)) if prefer_later else list(range(len(seq)))
    kept_indices: list[int] = []
    kept_sigs: list[tuple[str, set[str], str]] = []

    for idx in order:
        item = seq[idx]
        txt = str(text_fn(item) or "").strip()
        if not txt:
            kept_indices.append(idx)
            continue
        facet = str(facet_fn(item) or "").strip().lower() if facet_fn is not None else ""
        compact = re.sub(r"\s+", "", txt)
        bgs = _reflective_content_bigrams(txt)
        is_dup = False
        for k_facet, k_bgs, k_compact in kept_sigs:
            if compact == k_compact:
                is_dup = True
                break
            if len(bgs) >= 8 and len(k_bgs) >= 8:
                overlap, jaccard = _reflection_similarity(bgs, k_bgs)
                if overlap >= overlap_threshold or jaccard >= 0.24:
                    is_dup = True
                    break
                if facet and facet == k_facet and overlap >= 0.24:
                    is_dup = True
                    break
        if not is_dup:
            kept_indices.append(idx)
            kept_sigs.append((facet, bgs, compact))

    kept_indices.sort()
    return [seq[idx] for idx in kept_indices]


def _extract_material_understanding_texts(mats: Mapping[str, object]) -> list[str]:
    mu = mats.get("memory_understandings")
    items = (
        mu
        if isinstance(mu, list)
        else mu.get("items")
        if isinstance(mu, Mapping) and isinstance(mu.get("items"), list)
        else ()
    )
    out: list[str] = []
    for item in items:
        if isinstance(item, Mapping):
            s = str(item.get("summary") or "").strip()
            if s:
                out.append(s)
        elif isinstance(item, str) and item.strip():
            out.append(item.strip())
    return out


def _deduplicate_atlas_against_materials(
    atlas: Mapping[str, object],
    *,
    understanding_texts: Sequence[str],
) -> dict[str, object]:
    """Enforce Single-Place Projection between materials.memory_understandings and core_life_atlas.

    When full memory_understandings already sit in materials, strip redundant
    verbatim reflection lines ([长期体会:...], [阶段心气:...], [个人审美偏见],
    and duplicate 沉淀体会：...) from core_life_atlas so no self-authored
    reflection is amplified 2x-3x across prompt slots.
    """
    if not understanding_texts:
        return dict(atlas)
    u_sigs = [_reflective_content_bigrams(txt) for txt in understanding_texts if len(txt) >= 12]
    u_compacts = [re.sub(r"\s+", "", txt) for txt in understanding_texts if len(txt) >= 12]

    def _matches_existing_understanding(text: str) -> bool:
        clean = re.sub(r"\s+", "", text)
        if len(clean) < 12:
            return False
        for uc in u_compacts:
            if len(clean) >= 18 and clean[:18] in uc:
                return True
            if len(uc) >= 18 and uc[:18] in clean:
                return True
        bgs = _reflective_content_bigrams(text)
        if len(bgs) < 6:
            return False
        for ub in u_sigs:
            if len(ub) < 6:
                continue
            ov, jac = _reflection_similarity(bgs, ub)
            if ov >= 0.45 or jac >= 0.30:
                return True
        return False

    out: dict[str, object] = {}
    for key, val in atlas.items():
        if not isinstance(val, list):
            out[key] = val
            continue
        cleaned_list: list[object] = []
        for entry in val:
            if not isinstance(entry, str):
                cleaned_list.append(entry)
                continue
            if entry.startswith(("[长期体会:", "[阶段心气:", "[个人审美偏见]")) and _matches_existing_understanding(entry):
                continue
            if entry.startswith("[共同经历与关系因果链]") and "沉淀体会：" in entry:
                parts = [p.strip() for p in entry.split("➔")]
                kept_parts = [
                    p
                    for p in parts
                    if not (p.startswith("沉淀体会：") and _matches_existing_understanding(p.removeprefix("沉淀体会：")))
                ]
                if kept_parts:
                    cleaned_list.append(" ➔ ".join(kept_parts))
                continue
            cleaned_list.append(entry)
        out[key] = cleaned_list
    return out


def _split_top_level_clauses(text: str) -> list[str]:
    """Split on top-level semicolons outside balanced parentheses （） / ().

    If any opening delimiter is never closed (leaving depth > 0 at EOF),
    unmatched openers are ignored so a clipped or malformed paren can never
    swallow subsequent clauses (e.g. 此刻情绪余波 / 此刻身心底色).
    """
    open_stack: list[int] = []
    for idx, ch in enumerate(text):
        if ch in ("（", "("):
            open_stack.append(idx)
        elif ch in ("）", ")"):
            if open_stack:
                open_stack.pop()
    unmatched_opens = set(open_stack)
    split_chars = ("；", ";") if unmatched_opens else ("；",)
    clauses: list[str] = []
    buf: list[str] = []
    depth = 0
    for idx, ch in enumerate(text):
        if ch in ("（", "(") and idx not in unmatched_opens:
            depth += 1
            buf.append(ch)
        elif ch in ("）", ")"):
            depth = max(0, depth - 1)
            buf.append(ch)
        elif ch in split_chars and depth == 0:
            item = "".join(buf).strip().rstrip("。")
            if item:
                clauses.append(item)
            buf = []
        else:
            buf.append(ch)
    tail = "".join(buf).strip().rstrip("。")
    if tail:
        clauses.append(tail)
    return clauses


def clean_and_budget_current_inner_moment(
    raw_moment: str,
    *,
    strip_long_term_reflections: bool = True,
    strip_browsed_tidbit: bool = False,
    max_chars: int = CURRENT_INNER_MOMENT_MAX_CHARS,
) -> str:
    """Keep current_inner_moment strictly a compact live present-moment slice.

    Drops long-term memory/prehistory copies that already reside in materials /
    core_life_atlas and enforces a hard character budget so volatile spotlight
    text never silently bloats into a 1,700-char self-hypnosis essay.
    When `strip_browsed_tidbit=True` (i.e. `materials.perception` already holds
    external browsed items in slim4), drops duplicate `手边刚刷到的闲事：`
    headline/quote banners from `current_inner_moment` to prevent Context-as-Exam
    news reporting.
    """
    text = str(raw_moment or "").strip()
    if not text:
        return ""
    raw_clauses = _split_top_level_clauses(text)
    filtered: list[str] = []
    for clause in raw_clauses:
        if strip_long_term_reflections and clause.startswith(_NON_PRESENT_INNER_MOMENT_PREFIXES):
            continue
        if strip_browsed_tidbit and clause.startswith("手边刚刷到的闲事："):
            continue
        filtered.append(clause)
    if not filtered:
        return ""

    high: list[str] = []
    normal: list[str] = []
    for clause in filtered:
        clipped = clause
        cap = 220 if clipped.startswith(("手边刚刷到的闲事：", "此刻情绪余波：")) else 155
        if len(clipped) > cap and not clipped.startswith(
            ("对方在你上次开口后", "物理现场约束：", "这股劲上一轮压着没露出来")
        ):
            clipped = _compact_world_gist(clipped, max_chars=cap)
        if clipped.startswith(_HIGH_PRIORITY_INNER_MOMENT_PREFIXES):
            high.append(clipped)
        else:
            normal.append(clipped)

    ordered = [*high, *normal]
    kept: list[str] = []
    used = 0
    for clause in ordered:
        sep = 1 if kept else 0
        if used + sep + len(clause) <= max_chars:
            kept.append(clause)
            used += sep + len(clause)
        elif not kept:
            kept.append(_compact_world_gist(clause, max_chars=max_chars))
            used = len(kept[-1])
            break
        elif clause.startswith(
            (
                "物理现场约束：",
                "对方在你上次开口后",
                "此刻情绪余波：",
                "这股劲上一轮压着没露出来",
                "此刻身心底色：",
            )
        ):
            rem = max_chars - used - sep
            if clause.startswith("这股劲上一轮压着没露出来") and rem >= len(clause):
                kept.append(clause)
                used += sep + len(clause)
            elif rem >= 48:
                kept.append(_compact_world_gist(clause, max_chars=rem))
                used += sep + len(kept[-1])
    return "；".join(kept)


def enforce_single_place_slim4_hygiene(packet: dict[str, object]) -> dict[str, object]:
    """Unified final Self-Feedback Hygiene Gate for slim4 inbound packets.

    Enforces all four structural anti-snowball invariants in one central gate:
      1. Statistical near-duplicate collapse on self-authored reflection pools
         (private_impressions, memory_understandings).
      2. Single-Place Projection: removes verbatim memory_understandings copies
         from core_life_atlas and drops redundant 4th-layer inner_continuity_narrative
         when both current_inner_moment and core_life_atlas are present.
      3. Present-only hard budget on current_trigger_message.current_inner_moment
         (strips long-term reflection/prehistory echoes, enforces <= 520 chars).
      4. Channel-1 multi-bubble verbosity drag folding on older companion runs in
         current_trigger_message.live_chat_window.
      5. Surface legacy bracket normalization (「」 -> “”) across projected prose.
    """
    result = dict(packet)
    snapshot = result.get("inner_life_snapshot")
    understanding_texts: list[str] = []
    has_perception_in_materials = False
    if isinstance(snapshot, Mapping):
        snap_copy = dict(snapshot)
        mats_raw = snap_copy.get("materials")
        if isinstance(mats_raw, Mapping):
            mats = dict(mats_raw)
            perc_raw = mats.get("perception")
            has_perception_in_materials = bool(isinstance(perc_raw, list) and perc_raw)
            understanding_texts = _extract_material_understanding_texts(mats)
            # 1a. Deduplicate near-duplicate memory_understandings (newest-first)
            # and keep at most 1 active `subjective_relationship` (1v1 counterpart
            # facet; older un-released entries would otherwise double-stack grievances).
            def _clean_mu_list(raw_items: list[object]) -> list[object]:
                deduped = deduplicate_reflective_entries(
                    raw_items,
                    text_fn=lambda it: str(it.get("summary") or "") if isinstance(it, Mapping) else str(it or ""),
                    facet_fn=lambda it: str(it.get("facet") or "") if isinstance(it, Mapping) else "",
                    prefer_later=False,
                )
                out_mu: list[object] = []
                seen_single_facets: set[str] = set()
                for item in deduped:
                    facet = (
                        str(item.get("facet") or "").strip().lower()
                        if isinstance(item, Mapping)
                        else ""
                    )
                    if facet == "subjective_relationship":
                        if facet in seen_single_facets:
                            continue
                        seen_single_facets.add(facet)
                    out_mu.append(item)
                return out_mu

            mu = mats.get("memory_understandings")
            if isinstance(mu, list) and len(mu) >= 2:
                mats["memory_understandings"] = _clean_mu_list(mu)
            elif isinstance(mu, Mapping) and isinstance(mu.get("items"), list) and len(mu["items"]) >= 2:
                mats["memory_understandings"] = {
                    **mu,
                    "items": _clean_mu_list(mu["items"]),
                }
            # 1b. Deduplicate near-duplicate private_impressions (newest-first ordering)
            # and keep a focused foreground window of the newest 3 reflections.
            pi = mats.get("private_impressions")
            if isinstance(pi, list) and len(pi) >= 2:
                mats["private_impressions"] = deduplicate_reflective_entries(
                    pi,
                    text_fn=lambda it: (
                        str(it.get("reflection_summary") or it.get("summary") or "")
                        if isinstance(it, Mapping)
                        else str(it or "")
                    ),
                    prefer_later=False,
                )[:3]
            snap_copy["materials"] = mats
        result["inner_life_snapshot"] = snap_copy

    cur_msg = result.get("current_trigger_message")
    has_inner_moment = False
    if isinstance(cur_msg, Mapping):
        cur_copy = dict(cur_msg)
        raw_im = cur_copy.get("current_inner_moment")
        if isinstance(raw_im, str) and raw_im.strip():
            cleaned_im = clean_and_budget_current_inner_moment(
                raw_im,
                strip_long_term_reflections=True,
                strip_browsed_tidbit=has_perception_in_materials,
                max_chars=CURRENT_INNER_MOMENT_MAX_CHARS,
            )
            if cleaned_im:
                cur_copy["current_inner_moment"] = cleaned_im
                has_inner_moment = True
            else:
                cur_copy.pop("current_inner_moment", None)
        live_win = cur_copy.get("live_chat_window")
        if isinstance(live_win, list) and live_win:
            prettified_win = [
                prettify_dialogue_history_line(line)
                for line in live_win
                if isinstance(line, str) and line.strip()
            ]
            cur_copy["live_chat_window"] = fold_older_companion_multibubble_runs(
                prettified_win,
                keep_recent_turns=1,
            )
        result["current_trigger_message"] = cur_copy

    cw = result.get("context_window")
    if isinstance(cw, Mapping):
        cw_copy = dict(cw)
        atlas = cw_copy.get("core_life_atlas")
        has_atlas = isinstance(atlas, Mapping) and bool(atlas)
        if has_atlas and isinstance(atlas, Mapping):
            cw_copy["core_life_atlas"] = _deduplicate_atlas_against_materials(
                atlas,
                understanding_texts=understanding_texts,
            )
        # Eliminate redundant 4th-layer inner_continuity_narrative when both
        # current_inner_moment and core_life_atlas are already present on slim4.
        if has_inner_moment and has_atlas and "inner_continuity_narrative" in cw_copy:
            cw_copy.pop("inner_continuity_narrative", None)
        result["context_window"] = cw_copy

    normalized = normalize_legacy_surface_brackets(result)
    return normalized if isinstance(normalized, dict) else result


@dataclass(frozen=True, slots=True)
class ContextHealthAudit:
    max_self_prose_regions: int
    current_inner_moment_chars: int
    has_non_present_inner_moment_clauses: bool
    inner_continuity_redundant: bool
    legacy_corner_bracket_count: int
    near_dup_reflection_pairs: int
    self_prose_ratio: float
    violations: tuple[str, ...]


def audit_slim4_context_health(packet: Mapping[str, object]) -> ContextHealthAudit:
    """Automated zero-API-cost Context Health & Anti-Snowball Invariant Auditor.

    Can run in CI unit tests on synthetic packets AND against read-only live
    production snapshots to catch cross-slot echo amplification, spotlight bloat,
    redundant summary layers, legacy bracket leaks, and self-rumination duplicates
    before they ever reach live users.
    """
    import json

    violations: list[str] = []
    snapshot = packet.get("inner_life_snapshot")
    mats = snapshot.get("materials") if isinstance(snapshot, Mapping) else {}
    if not isinstance(mats, Mapping):
        mats = {}
    cw = packet.get("context_window")
    if not isinstance(cw, Mapping):
        cw = {}
    cur_msg = packet.get("current_trigger_message")
    if not isinstance(cur_msg, Mapping):
        cur_msg = {}

    # 1. Cross-region amplification of self-authored reflection prose
    region_blobs = {
        "materials": json.dumps(
            {
                k: mats.get(k)
                for k in ("memory_understandings", "private_impressions")
                if k in mats
            },
            ensure_ascii=False,
        ),
        "core_life_atlas": json.dumps(cw.get("core_life_atlas") or {}, ensure_ascii=False),
        "inner_continuity_narrative": str(cw.get("inner_continuity_narrative") or ""),
        "current_inner_moment": str(cur_msg.get("current_inner_moment") or ""),
    }
    reflection_texts: list[str] = []
    reflection_texts.extend(_extract_material_understanding_texts(mats))
    pi = mats.get("private_impressions")
    if isinstance(pi, list):
        for item in pi:
            if isinstance(item, Mapping):
                txt = str(item.get("reflection_summary") or item.get("summary") or "").strip()
            else:
                txt = str(item or "").strip()
            if txt:
                reflection_texts.append(re.sub(r"^\[[^\]]{1,24}\]\s*", "", txt))

    max_regions = 0
    for r_txt in reflection_texts:
        compact = re.sub(r"\s+", "", r_txt)
        if len(compact) < 18:
            continue
        # Sample 3 sliding 18-char anchors across the reflection
        anchors = {
            compact[:18],
            compact[len(compact) // 2 : len(compact) // 2 + 18],
            compact[-18:],
        }
        for anc in anchors:
            if len(anc) < 18:
                continue
            hit_regions = sum(
                1 for blob in region_blobs.values() if anc in re.sub(r"\s+", "", blob)
            )
            if hit_regions > max_regions:
                max_regions = hit_regions
    if max_regions > 1:
        violations.append(f"self_prose_amplified_across_{max_regions}_regions")

    # 2. current_inner_moment budget & purity
    im_str = str(cur_msg.get("current_inner_moment") or "")
    im_chars = len(im_str)
    has_non_present = any(prefix in im_str for prefix in _NON_PRESENT_INNER_MOMENT_PREFIXES)
    if im_chars > CURRENT_INNER_MOMENT_MAX_CHARS + 40:
        violations.append(f"current_inner_moment_over_budget:{im_chars}")
    if has_non_present:
        violations.append("current_inner_moment_contains_long_term_reflections")

    # 3. Redundant 4th-layer inner_continuity_narrative
    redundant_cont = bool(
        im_str.strip()
        and cw.get("core_life_atlas")
        and str(cw.get("inner_continuity_narrative") or "").strip()
    )
    if redundant_cont:
        violations.append("redundant_inner_continuity_narrative")

    # 4. Legacy Japanese corner brackets in projected prose
    prose_scan_obj = {
        k: v
        for k, v in packet.items()
        if k not in _SURFACE_NORMALIZATION_SKIP_KEYS
    }
    prose_blob = json.dumps(prose_scan_obj, ensure_ascii=False)
    corner_count = prose_blob.count("「") + prose_blob.count("」")
    if corner_count > 0:
        violations.append(f"legacy_corner_brackets:{corner_count}")

    # 5. Near-duplicate pairs within private_impressions or memory_understandings
    near_dups = 0
    for pool in (_extract_material_understanding_texts(mats), [
        str(it.get("reflection_summary") or it.get("summary") or "") if isinstance(it, Mapping) else str(it or "")
        for it in (pi if isinstance(pi, list) else ())
    ]):
        sigs = [_reflective_content_bigrams(t) for t in pool if len(t.strip()) >= 12]
        for i in range(len(sigs)):
            for j in range(i + 1, len(sigs)):
                if len(sigs[i]) >= 8 and len(sigs[j]) >= 8:
                    ov, jac = _reflection_similarity(sigs[i], sigs[j])
                    if ov >= 0.34 or jac >= 0.24:
                        near_dups += 1
    if near_dups > 0:
        violations.append(f"near_duplicate_reflections:{near_dups}")

    # 6. Subjective self-prose ratio telemetry
    self_prose_chars = sum(len(t) for t in reflection_texts) + len(
        str(cw.get("inner_continuity_narrative") or "")
    )
    total_content_chars = max(1, len(prose_blob))
    ratio = round(self_prose_chars / total_content_chars, 4)

    return ContextHealthAudit(
        max_self_prose_regions=max_regions,
        current_inner_moment_chars=im_chars,
        has_non_present_inner_moment_clauses=has_non_present,
        inner_continuity_redundant=redundant_cont,
        legacy_corner_bracket_count=corner_count,
        near_dup_reflection_pairs=near_dups,
        self_prose_ratio=ratio,
        violations=tuple(violations),
    )


__all__ = [
    "ATTENUATION_ACTIVATION_THRESHOLD",
    "BASELINE_WORKING_MEMORY_COMPANION_BUBBLES",
    "CURRENT_INNER_MOMENT_MAX_CHARS",
    "ContextHealthAudit",
    "ELEVATED_WORKING_MEMORY_COMPANION_BUBBLES",
    "HIGH_SNOWBALL_WORKING_MEMORY_COMPANION_BUBBLES",
    "MIN_SAMPLES_FOR_SELF_REPETITION",
    "SelfRepetitionReport",
    "WorldTextureHealthReport",
    "append_ellipsis_balanced",
    "apply_fuzzy_trace_live_window",
    "apply_world_texture_self_healing",
    "audit_slim4_context_health",
    "clean_and_budget_current_inner_moment",
    "deduplicate_reflective_entries",
    "enforce_single_place_slim4_hygiene",
    "extract_recent_companion_texts_from_displayed",
    "fold_older_companion_multibubble_runs",
    "measure_self_repetition",
    "measure_world_texture_health",
    "normalize_legacy_surface_brackets",
    "prettify_dialogue_history_line",
    "prettify_dialogue_history_text",
]
