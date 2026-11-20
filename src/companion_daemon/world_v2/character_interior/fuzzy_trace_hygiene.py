from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
import re

_CLEAN_SEGMENT_RE = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]+")
_CJK_CHAR_RE = re.compile(r"[\u4e00-\u9fff]")
_COMPANION_PREFIX_RE = re.compile(r"^我(?:（[^）]*）)?：")
_MEDIA_MARKER_RE = re.compile(r"：\[(?:一张|发了|语音|表情)")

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


def measure_self_repetition(companion_texts: Sequence[str]) -> SelfRepetitionReport:
    """Pure statistical, vocabulary-free lexical self-repetition detector.

    Detects when the character's recent utterances collapse into repetitive
    surface characters, repetitive 2-grams, or repetitive sentence openers
    without using any ban-list or character-specific rules.
    """
    cleaned = [
        body
        for raw in companion_texts
        for body in (_strip_speaker_prefix(raw),)
        if len(body) >= 4
        and not body.startswith("[")
        and not body.startswith("（")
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


def apply_fuzzy_trace_live_window(
    live_lines: Sequence[str],
    *,
    working_memory_companion_bubbles: int = BASELINE_WORKING_MEMORY_COMPANION_BUBBLES,
) -> list[str]:
    """Fuzzy-Trace working-memory attenuation for the volatile live chat window.

    Preserves 100% of counterpart (user) lines, 100% of media markers, and the
    newest working-memory companion bubbles verbatim, while omitting older
    companion verbatim echoes so Transformer induction heads stop re-copying
    stale surface-form verbal tics from earlier turns.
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
        body = _strip_speaker_prefix(raw)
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
            if isinstance(row, dict) and row.get("speaker") == "companion":
                _add(row.get("text"))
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
            return window[: cut + 1].strip()
    return window.rstrip("，、 ") + "…"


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


__all__ = [
    "ATTENUATION_ACTIVATION_THRESHOLD",
    "BASELINE_WORKING_MEMORY_COMPANION_BUBBLES",
    "ELEVATED_WORKING_MEMORY_COMPANION_BUBBLES",
    "HIGH_SNOWBALL_WORKING_MEMORY_COMPANION_BUBBLES",
    "MIN_SAMPLES_FOR_SELF_REPETITION",
    "SelfRepetitionReport",
    "WorldTextureHealthReport",
    "apply_fuzzy_trace_live_window",
    "apply_world_texture_self_healing",
    "extract_recent_companion_texts_from_displayed",
    "measure_self_repetition",
    "measure_world_texture_health",
]
