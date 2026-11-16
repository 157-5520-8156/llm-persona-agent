from __future__ import annotations
from datetime import datetime
from typing import Mapping
_APPRAISAL_COLUMNS = ("ref", "conf", "since", "until", "readings", "excerpts")
_READING_ATTR_KEYS = ("attribution", "controllability", "severity")
def sanitize_inner_thought_prose(text: str) -> str:
    return text.strip() if isinstance(text, str) else text
def sanitize_model_view_inner_materials(materials: dict[str, object]) -> dict[str, object]:
    return dict(materials)
def _instant(value: object) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None
def _elapsed_phrase(earlier: datetime, later: datetime) -> str | None:
    seconds = (later - earlier).total_seconds()
    if seconds < 0:
        return None
    if seconds < 60:
        return "刚刚"
    if seconds < 3_600:
        return f"{int(seconds // 60)}分钟前"
    if seconds < 86_400:
        return f"{int(seconds // 3_600)}小时前"
    return f"{int(seconds // 86_400)}天前"
def _reading_entry(hypothesis: Mapping[str, object]) -> list[object]:
    meaning = hypothesis.get("meaning")
    if not isinstance(meaning, str) or not meaning:
        return []
    meaning = sanitize_inner_thought_prose(meaning)
    weight = hypothesis.get("weight_bp")
    attrs = {
        key: hypothesis[key]
        for key in _READING_ATTR_KEYS
        if isinstance(hypothesis.get(key), str)
    }
    if len(attrs) == len(_READING_ATTR_KEYS):
        shared = [meaning, attrs["attribution"], attrs["controllability"], attrs["severity"]]
        if isinstance(weight, int) and weight != 10_000:
            shared.append(weight)
        return shared
    item: list[object] = [meaning]
    if isinstance(weight, int) and weight != 10_000:
        item.append(weight)
    if attrs:
        item.append(attrs)
    return item
def _compact_row(
    entry: Mapping[str, object],
    *,
    logical_time: datetime | None,
) -> list[object] | None:
    source_ref = entry.get("source_ref")
    if not isinstance(source_ref, str) or not source_ref:
        return None
    hypotheses = entry.get("hypotheses")
    if not isinstance(hypotheses, list) or not hypotheses:
        return None
    readings: list[list[object]] = []
    for raw in hypotheses:
        if not isinstance(raw, dict):
            continue
        reading = _reading_entry(raw)
        if reading:
            readings.append(reading)
    if not readings:
        return None
    confidence = entry.get("confidence_bp")
    since = entry.get("accepted_at")
    until = entry.get("expires_at")
    row: list[object] = [
        source_ref,
        confidence if isinstance(confidence, int) else None,
        since,
        until,
        readings,
    ]
    excerpts = entry.get("stimulus_excerpts")
    if isinstance(excerpts, list):
        kept = [item for item in excerpts if isinstance(item, str) and item.strip()]
        if kept:
            row.append(kept)
    return row
def compact_appraisals_for_model_view(
    appraisals: object,
    *,
    logical_time: datetime | None,
) -> object:
    if not isinstance(appraisals, list) or not appraisals:
        return appraisals
    subjects: set[str] = set()
    indexed_rows: list[tuple[tuple[int, float, int], list[object]]] = []
    has_excerpts = False
    for index, entry in enumerate(appraisals):
        if not isinstance(entry, dict):
            continue
        subject = entry.get("subject_ref")
        if isinstance(subject, str) and subject:
            subjects.add(subject)
        row = _compact_row(entry, logical_time=logical_time)
        if row is None:
            continue
        if len(row) > 5:
            has_excerpts = True
        accepted = _instant(entry.get("accepted_at"))
        sort_key = (
            (1, accepted.timestamp(), index)
            if accepted is not None
            else (0, 0.0, index)
        )
        indexed_rows.append((sort_key, row))
    if not indexed_rows:
        return appraisals
    rows = [row for _, row in sorted(indexed_rows, key=lambda item: item[0])]
    payload: dict[str, object] = {
        "columns": list(_APPRAISAL_COLUMNS[:5] + (("excerpts",) if has_excerpts else ())),
        "rows": rows,
    }
    if len(subjects) == 1:
        payload["subject"] = next(iter(subjects))
    return payload
__all__ = [
    "compact_appraisals_for_model_view",
    "sanitize_inner_thought_prose",
    "sanitize_model_view_inner_materials",
]
