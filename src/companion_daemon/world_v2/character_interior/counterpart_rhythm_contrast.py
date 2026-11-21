"""Pure statistical, vocabulary-free counterpart rhythm & register-contrast observer.

Parallels `fuzzy_trace_hygiene.py`:
- Uses ZERO keyword lists, ZERO AI-detector heuristics, ZERO intent/emotion labels.
- Silent (`None`) on ~90%+ of ordinary turns (zero token overhead, zero paranoia).
- Surfaces a single purely objective perceptual contrast line ONLY when the current
  message exhibits a clear statistical shift relative to the counterpart's own recent
  turn cadence or personal historical messaging baseline.
- Leaves 100% of interpretation (disappointment, formality, asking a favor, joking,
  copy-pasted AI prose, or nothing at all) and behavioral choice to the character model.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
import re
import statistics

_URL_OR_CODE_RE = re.compile(r"https?://|```|\bBV1[0-9A-Za-z]{9}\b")
_CLAUSE_PUNCT_RE = re.compile(r"[。；！？，,;!?]")
_MEDIA_ONLY_RE = re.compile(r"^\[[^\]]{1,40}\]$")
_CASUAL_PARTICLE_RE = re.compile(
    r"[啊呀吧呢哦嘛啦哇呐哟嘞诶欸捏咧~～]|哈{2,}|hh+|😂|🤣|😭|🥺|🤤|👀|😅|😆|😊|👍"
)
_ELLIPSIS_RE = re.compile(r"…{1,}|\.{3,}")
_EXCLAIM_RE = re.compile(r"[！!]")
_LAUGH_RE = re.compile(r"哈{2,}|hh+|笑死|笑晕|乐死")

MIN_BASELINE_TURNS = 6
CADENCE_DROP_MAX_GAP_SECONDS = 45 * 60


@dataclass(frozen=True, slots=True)
class CounterpartRhythmContrast:
    cadence_drop_note: str | None = None
    register_shift_note: str | None = None
    micro_writeprint_note: str | None = None
    baseline_sample_size: int = 0
    baseline_median_chars: float = 0.0
    baseline_p90_chars: float = 0.0
    baseline_period_rate: float = 0.0
    baseline_particle_rate: float = 0.0

    def render(self) -> str | None:
        parts = [
            p
            for p in (
                self.cadence_drop_note,
                self.register_shift_note or self.micro_writeprint_note,
            )
            if p
        ]
        if not parts:
            return None
        return "；".join(parts)


def _parse_ts(raw: object) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else None


def _clean_text(raw: object) -> str:
    txt = str(raw or "").strip()
    if not txt or _MEDIA_ONLY_RE.match(txt):
        return ""
    return txt


def _bubble_list(cur_msg: Mapping[str, object]) -> list[str]:
    raw_bubbles = cur_msg.get("inbound_bubbles")
    if isinstance(raw_bubbles, (list, tuple)) and len(raw_bubbles) >= 2:
        cleaned = [_clean_text(b) for b in raw_bubbles]
        cleaned = [b for b in cleaned if b]
        if cleaned:
            return cleaned
    txt = _clean_text(cur_msg.get("text"))
    if not txt:
        return []
    lines = [ln.strip() for ln in txt.splitlines() if ln.strip() and not _MEDIA_ONLY_RE.match(ln.strip())]
    return lines or [txt]


def _extract_prior_dialogue_rows(
    dialogue_rows: Sequence[object],
    *,
    cur_text: str,
    cur_ref: str,
) -> list[dict[str, object]]:
    """Return chronological prior dialogue rows excluding the current trigger turn."""
    out: list[dict[str, object]] = []
    for row in dialogue_rows:
        if not isinstance(row, Mapping):
            continue
        reasons = row.get("continuity_reasons")
        if isinstance(reasons, (list, tuple)) and "current_turn" in reasons:
            continue
        row_ref = str(row.get("dialogue_id") or row.get("source_ref") or "").strip()
        if cur_ref and row_ref == cur_ref:
            continue
        out.append(dict(row))
    # Guard when current_turn marker isn't attached and final row duplicates current trigger
    if (
        out
        and out[-1].get("speaker") == "counterpart"
        and cur_text
        and _clean_text(out[-1].get("text")) == cur_text
    ):
        out.pop()
    return out


def measure_counterpart_rhythm_contrast(
    *,
    dialogue_rows: Sequence[object],
    current_trigger_message: Mapping[str, object] | None,
    logical_time: datetime | None = None,
    extra_counterpart_texts: Sequence[str] = (),
) -> CounterpartRhythmContrast:
    """Detect objective adjacent-turn cadence drop or personal writeprint shift."""
    if not isinstance(current_trigger_message, Mapping):
        return CounterpartRhythmContrast()
    cur_bubbles = _bubble_list(current_trigger_message)
    if not cur_bubbles:
        return CounterpartRhythmContrast()
    cur_joined = "\n".join(cur_bubbles)
    cur_chars = sum(len(b) for b in cur_bubbles)
    cur_ref = str(
        current_trigger_message.get("dialogue_id")
        or current_trigger_message.get("source_ref")
        or ""
    ).strip()

    prior_rows = _extract_prior_dialogue_rows(
        dialogue_rows, cur_text=cur_joined, cur_ref=cur_ref
    )
    if not prior_rows:
        return CounterpartRhythmContrast()

    # 1. Adjacent-turn energy / cadence drop:
    # Check if companion spoke right before this turn, and right before companion's reply
    # counterpart sent a notably energetic/multi-bubble burst, whereas now counterpart
    # dropped sharply to a single tiny reply (<= 4 chars).
    cadence_drop_note: str | None = None
    if (
        len(cur_bubbles) == 1
        and 1 <= cur_chars <= 4
        and not current_trigger_message.get("attachment_refs")
        and not current_trigger_message.get("sticker_refs")
        and not current_trigger_message.get("reaction_refs")
    ):
        idx = len(prior_rows) - 1
        saw_companion_between = False
        while idx >= 0 and prior_rows[idx].get("speaker") == "companion":
            saw_companion_between = True
            idx -= 1
        if saw_companion_between and idx >= 0 and prior_rows[idx].get("speaker") == "counterpart":
            prev_cp_rows: list[dict[str, object]] = []
            while idx >= 0 and prior_rows[idx].get("speaker") == "counterpart":
                prev_cp_rows.append(prior_rows[idx])
                idx -= 1
            prev_cp_rows.reverse()
            prev_ts = _parse_ts(prev_cp_rows[-1].get("occurred_at"))
            within_window = True
            if logical_time is not None and prev_ts is not None:
                gap_sec = (logical_time - prev_ts).total_seconds()
                within_window = -60 <= gap_sec <= CADENCE_DROP_MAX_GAP_SECONDS
            if within_window:
                prev_bubbles = 0
                prev_chars = 0
                for pr in prev_cp_rows:
                    pt = _clean_text(pr.get("text"))
                    if not pt:
                        continue
                    sub_lines = [ln.strip() for ln in pt.splitlines() if ln.strip()]
                    prev_bubbles += max(1, len(sub_lines))
                    prev_chars += sum(len(ln) for ln in sub_lines)
                if (prev_bubbles >= 2 and prev_chars >= 24) or prev_chars >= 36:
                    if prev_bubbles >= 2:
                        cadence_drop_note = (
                            f"对话节奏落差：上一轮对方连发了{prev_bubbles}条共{prev_chars}字，"
                            f"这回骤减为单条{cur_chars}字"
                        )
                    else:
                        cadence_drop_note = (
                            f"对话节奏落差：上一轮对方发了{prev_chars}字，"
                            f"这回骤减为单条{cur_chars}字"
                        )

    # 2. Personal messaging baseline writeprint contrast:
    # Compare current turn against counterpart's own prior text turns in context
    # (plus any extra historical counterpart turns supplied by caller).
    cp_history_texts: list[str] = []
    seen_hist: set[str] = set()

    def _add_hist_text(raw: object) -> None:
        raw_str = str(raw or "").strip()
        if not raw_str or _URL_OR_CODE_RE.search(raw_str):
            return
        for piece in raw_str.splitlines():
            pt = _clean_text(piece)
            if not pt or pt == cur_joined or _URL_OR_CODE_RE.search(pt) or pt in seen_hist:
                continue
            seen_hist.add(pt)
            cp_history_texts.append(pt)

    for raw_extra in extra_counterpart_texts:
        _add_hist_text(raw_extra)
    for row in prior_rows:
        if row.get("speaker") != "counterpart":
            continue
        _add_hist_text(row.get("text"))

    sample_n = len(cp_history_texts)
    if sample_n < MIN_BASELINE_TURNS:
        return CounterpartRhythmContrast(
            cadence_drop_note=cadence_drop_note,
            baseline_sample_size=sample_n,
        )

    hist_lens = sorted(len(t) for t in cp_history_texts)
    median_len = float(statistics.median(hist_lens))
    p90_len = float(hist_lens[min(sample_n - 1, int(sample_n * 0.9))])
    period_rate = sum(1 for t in cp_history_texts if "。" in t) / sample_n
    multi_clause_rate = (
        sum(1 for t in cp_history_texts if len(_CLAUSE_PUNCT_RE.findall(t)) >= 3) / sample_n
    )
    particle_rate = sum(1 for t in cp_history_texts if _CASUAL_PARTICLE_RE.search(t)) / sample_n
    ellipsis_rate = sum(1 for t in cp_history_texts if _ELLIPSIS_RE.search(t)) / sample_n
    exclaim_rate = sum(1 for t in cp_history_texts if _EXCLAIM_RE.search(t)) / sample_n

    register_shift_note: str | None = None
    micro_writeprint_note: str | None = None
    if not _URL_OR_CODE_RE.search(cur_joined):
        cur_periods = cur_joined.count("。")
        cur_clauses = len(_CLAUSE_PUNCT_RE.findall(cur_joined))
        has_casual_particle = bool(_CASUAL_PARTICLE_RE.search(cur_joined))
        len_threshold = max(36, int(round(p90_len * 1.9)))
        if cur_chars >= len_threshold and (
            (cur_periods >= 2 and period_rate <= 0.18)
            or (cur_periods >= 1 and cur_clauses >= 4 and multi_clause_rate <= 0.18)
        ):
            med_int = max(1, int(round(median_len)))
            if period_rate <= 0.12 and cur_periods >= 2:
                register_shift_note = (
                    f"表达习惯反差：对方平时多为短句（中位约{med_int}字、极少打句号），"
                    f"本条明显偏长（{cur_chars}字）且带多个句号、分句工整"
                )
            else:
                register_shift_note = (
                    f"表达习惯反差：对方平时多为随手短句（中位约{med_int}字），"
                    f"本条明显偏长（{cur_chars}字）且句式标点格外规整"
                )
        else:
            # 3. Subtle personal writeprint micro-shift (only when #2 didn't fire):
            # Catches fine-grained habit breaks (e.g. someone who almost never types "。"
            # suddenly ending a short/medium line with "。" and dropping casual particles).
            ends_with_period = cur_joined.rstrip().endswith("。")
            has_period = cur_periods >= 1
            if (
                has_period
                and 2 <= cur_chars <= 48
                and period_rate <= 0.12
                and (
                    (ends_with_period and not has_casual_particle and particle_rate >= 0.25)
                    or (ends_with_period and period_rate <= 0.08 and not _LAUGH_RE.search(cur_joined))
                    or (cur_periods >= 2 and period_rate <= 0.08)
                )
            ):
                pct = int(round(period_rate * 100))
                if not has_casual_particle and particle_rate >= 0.25:
                    micro_writeprint_note = (
                        f"语气细节反差：对方平时极少打句号（历史句号率约{pct}%）且常带口语语气词，"
                        "本条以句号收尾且未带语气词"
                    )
                else:
                    micro_writeprint_note = (
                        f"语气细节反差：对方平时几乎不打句号（历史句号率约{pct}%），"
                        "本条特意带了句号收尾"
                    )
            elif (
                sample_n >= 8
                and not _LAUGH_RE.search(cur_joined)
                and (
                    (_ELLIPSIS_RE.search(cur_joined) and ellipsis_rate <= 0.05)
                    or (len(_EXCLAIM_RE.findall(cur_joined)) >= 2 and exclaim_rate <= 0.05)
                )
            ):
                if _ELLIPSIS_RE.search(cur_joined) and ellipsis_rate <= 0.05:
                    micro_writeprint_note = (
                        "语气细节反差：对方平时几乎不用省略号，本条罕见地用了省略号收束"
                    )
                else:
                    micro_writeprint_note = (
                        "语气细节反差：对方平时极少用感叹号，本条连续用了多个感叹号"
                    )

    return CounterpartRhythmContrast(
        cadence_drop_note=cadence_drop_note,
        register_shift_note=register_shift_note,
        micro_writeprint_note=micro_writeprint_note,
        baseline_sample_size=sample_n,
        baseline_median_chars=round(median_len, 1),
        baseline_p90_chars=round(p90_len, 1),
        baseline_period_rate=round(period_rate, 3),
        baseline_particle_rate=round(particle_rate, 3),
    )


__all__ = [
    "CounterpartRhythmContrast",
    "measure_counterpart_rhythm_contrast",
]
