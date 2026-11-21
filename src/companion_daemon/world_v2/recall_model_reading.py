from __future__ import annotations
from datetime import datetime, timezone
import re
from typing import TYPE_CHECKING, Literal
from .fact_observation_value_lookup import resolve_observation_fact_value
if TYPE_CHECKING:
    from .recall_index import RecallDocument
RECALL_INDEX_POLICY_VERSION = "world-v2-recall-index.hybrid.13"
RecallGranularityTier = Literal["recent_verbatim", "medium_gist", "distant_hazy"]
RECENT_GRANULARITY_MAX_DAYS = 7.0
MEDIUM_GRANULARITY_MAX_DAYS = 30.0
MEDIUM_GIST_TAG = "[中期大概印象]"
DISTANT_HAZY_TAG = "[远期模糊印象·细节记不太清]"
_INLINE_TIMESTAMP_RE = re.compile(r"\[\d{2,4}[-/]\d{1,2}(?:[-/]\d{1,2})?(?:\s+\d{1,2}:\d{2})?\]\s*")
_LEADING_TAG_RE = re.compile(r"^(?:\[[^\]]{1,36}\]\s*)+")
_SPEAKER_TAG_RE = re.compile(r"^(?:他|我)\s*[:：]\s*")
_ATTRIBUTED_READING_POLICIES = frozenset({
    "world-v2-recall-index.hybrid.8", "world-v2-recall-index.hybrid.9",
    "world-v2-recall-index.hybrid.10", "world-v2-recall-index.hybrid.11",
    "world-v2-recall-index.hybrid.12", "world-v2-recall-index.hybrid.13",
    "world-v2-recall-index.hybrid.14", "world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20",
})
_FACT_READING_POLICIES = frozenset({
    "world-v2-recall-index.hybrid.9", "world-v2-recall-index.hybrid.10",
    "world-v2-recall-index.hybrid.11", "world-v2-recall-index.hybrid.12",
    "world-v2-recall-index.hybrid.13",
    "world-v2-recall-index.hybrid.14", "world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20",
})
def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)
def classify_autobiographical_granularity(
    occurred_from: datetime,
    occurred_to: datetime | None = None,
    *,
    as_of: datetime,
) -> tuple[RecallGranularityTier, float]:
    """Classify read-only autobiographical recall granularity purely by deterministic elapsed age."""
    anchor = _as_utc(occurred_to or occurred_from)
    now_utc = _as_utc(as_of)
    age_days = max(0.0, (now_utc - anchor).total_seconds() / 86_400.0)
    if age_days <= RECENT_GRANULARITY_MAX_DAYS:
        return "recent_verbatim", age_days
    if age_days <= MEDIUM_GRANULARITY_MAX_DAYS:
        return "medium_gist", age_days
    return "distant_hazy", age_days
def _normalize_surface_quotes(text: str) -> str:
    return text.replace("「", "“").replace("」", "”")
def _clip_clean_clause(text: str, max_chars: int) -> str:
    cleaned = re.sub(r"\s+", " ", text).strip()
    if len(cleaned) <= max_chars:
        return cleaned
    window = cleaned[:max_chars]
    for sep in ("。", "！", "？", "；", "，", "、", "/"):
        cut = window.rfind(sep)
        if cut >= max(16, max_chars // 2):
            return window[:cut].rstrip("，、。；; /") + "…"
    return window.rstrip("，、。；; /") + "…"
def _condense_dialogue_for_gist(raw_text: str, *, max_lines: int) -> str:
    body = raw_text.strip()
    if body.startswith("一段聊天："):
        body = body.removeprefix("一段聊天：").strip()
    lines: list[str] = []
    for raw_line in body.splitlines():
        line = _INLINE_TIMESTAMP_RE.sub("", raw_line).strip()
        if not line:
            continue
        line = line.rstrip("。；; ")
        if line:
            lines.append(line)
    if not lines:
        return ""
    if len(lines) <= max_lines:
        return " / ".join(lines)
    # Keep opening anchor and turning/closing line rather than verbatim turn-by-turn dump.
    if max_lines == 1:
        first_body = _SPEAKER_TAG_RE.sub("", lines[0]).strip()
        return first_body or lines[0]
    chosen = [lines[0], lines[-1]]
    return " / ".join(chosen)
def render_autobiographical_granularity_text(
    text: str,
    *,
    tier: RecallGranularityTier,
    age_days: float | None = None,
    emotional_tone: str | None = None,
    is_factual_anchor: bool = False,
) -> str:
    """Strictly read-only presentation transform for autobiographical granularity fading (N11).

    - recent_verbatim (<=7d): crisp verbatim phrasing preserved intact.
    - medium_gist (8..30d): concise gist + optional emotional tone, trimming verbatim clutter.
    - distant_hazy (>30d): hazy gist + emotional/impression residue tagged neutrally without 「」.
    """
    raw = _normalize_surface_quotes(str(text or "")).strip()
    if not raw:
        return ""
    if is_factual_anchor or tier == "recent_verbatim":
        return raw
    tone_clean = _normalize_surface_quotes(str(emotional_tone or "")).replace("\n", " ").strip()
    tone_clean = tone_clean.rstrip("。；; ")
    if len(tone_clean) > 36:
        tone_clean = _clip_clean_clause(tone_clean, 36)
    is_dialogue = raw.startswith("一段聊天：") or "\n他：" in raw or "\n我：" in raw
    if tier == "medium_gist":
        if is_dialogue:
            condensed = _condense_dialogue_for_gist(raw, max_lines=2)
        else:
            condensed = _INLINE_TIMESTAMP_RE.sub("", _LEADING_TAG_RE.sub("", raw))
            condensed = condensed.replace("\n", " ").strip()
        gist = _clip_clean_clause(condensed, 108)
        tone_part = f"（余韵：{tone_clean}）" if tone_clean and tone_clean not in gist else ""
        return f"{gist}{tone_part}"
    # distant_hazy (> 30d)
    if is_dialogue:
        condensed = _condense_dialogue_for_gist(raw, max_lines=1)
    else:
        condensed = _INLINE_TIMESTAMP_RE.sub("", _LEADING_TAG_RE.sub("", raw))
        condensed = condensed.replace("\n", " ").strip()
    # Strip already-present distant markers before re-tagging cleanly
    condensed = condensed.removeprefix(DISTANT_HAZY_TAG).removeprefix(MEDIUM_GIST_TAG).strip()
    condensed = re.sub(r"（久远模糊印象，需\s*recall\s*细想）$", "", condensed).strip()
    hazy = _clip_clean_clause(condensed, 52)
    tone_part = f"（留下的模糊感受：{tone_clean}）" if tone_clean and tone_clean not in hazy else ""
    return f"{DISTANT_HAZY_TAG} 大约记得和“{hazy}”有关{tone_part}"
def supports_life_reading(index_version: str) -> bool:
    return index_version.partition("+embedding:")[0] in {
        "world-v2-recall-index.hybrid.10", "world-v2-recall-index.hybrid.11",
        "world-v2-recall-index.hybrid.12", "world-v2-recall-index.hybrid.13",
        "world-v2-recall-index.hybrid.14", "world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20",
    }
def supports_fact_reading(index_version: str) -> bool:
    return index_version.partition("+embedding:")[0] in _FACT_READING_POLICIES
def _includes_attribution(index_version: str) -> bool:
    policy = index_version.partition("+embedding:")[0]
    return policy in _ATTRIBUTED_READING_POLICIES
def interior_recall_item(
    document: RecallDocument,
    *,
    index_version: str = RECALL_INDEX_POLICY_VERSION,
    as_of: datetime | None = None,
    apply_granularity_fading: bool = False,
    emotional_tone: str | None = None,
) -> dict[str, object]:
    attributed = _includes_attribution(index_version)
    fact = document.accepted_fact if supports_fact_reading(index_version) else None
    life = document.settled_life if supports_life_reading(index_version) else None
    accepted_value = None
    fact_metadata: dict[str, object] = {}
    if fact is not None:
        if fact.accepted_value_binding is None:
            raise ValueError("accepted Fact recall lacks its exact value binding")
        accepted_value = resolve_observation_fact_value(
            binding=fact.accepted_value_binding, source_excerpt=fact.source_excerpt,
        )
        fact_metadata = {
            "fact_ref": fact.fact_id,
            "accepted_event_ref": fact.accepted_fact_event_ref,
            "subject_ref": fact.subject_ref,
            "predicate_code": fact.predicate_code,
            "status": fact.status,
            "confidence_bp": fact.confidence_bp,
            "occurred_at": fact.occurred_at.isoformat(),
            "committed_at": fact.committed_at.isoformat(),
            "updated_at": fact.updated_at.isoformat(),
            "valid_from": document.valid_from.isoformat() if document.valid_from else None,
            "valid_to": document.valid_to.isoformat() if document.valid_to else None,
        }
    story_window = {}
    if index_version.partition("+embedding:")[0] in {"world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"} and document.prehistory is not None:
        story_window["episode_navigation"] = [{"episode_ref": member.episode_ref,
            "scope": "currently_readable_sources_only",
            "overview": {"episode_ref": member.episode_ref, "mode": "overview"},
            "detail": {"episode_ref": member.episode_ref, "mode": "detail"},
            "detail_after_this": {"episode_ref": member.episode_ref, "mode": "detail",
                "after_record_ref": document.source_item_ref.split(":window:")[0]}} for member in document.prehistory.episodes]
    if document.prehistory is not None and document.prehistory.story is not None:
        start = document.source_window_start or 0
        total = document.prehistory.story.record_characters
        story_window.update({"story_window": {
            "record_ref": document.source_item_ref.split(":window:")[0],
            "start": start, "end": start + len(document.text),
            "complete_record": start == 0 and len(document.text) == total,
            "next": {"record_ref": document.source_item_ref.split(":window:")[0], "start": start + 416}
                    if start + len(document.text) < total else None,
        }})
    result = {
        **story_window,
        "source_ref": (
            fact.accepted_fact_event_ref
            if fact is not None and fact.status == "historical"
            else life.occurrence_id if life is not None
            else document.source_item_ref
        ),
        "memory_kind": document.memory_kind,
        "source_slice": document.source_slice,
        "authority": document.authority,
        "epistemic_scope": document.effective_epistemic_scope,
        "text": accepted_value if accepted_value is not None else document.text,
        "occurred_from": document.occurred_from.isoformat(),
        "occurred_to": document.occurred_to.isoformat() if document.occurred_to else None,
        "privacy_class": document.privacy_class,
        **({"status": document.status,
            **({"interpretation_scope": document.interpretation_scope}
               if document.interpretation_scope is not None else {})}
           if document.authority == "defeasible_interpretation"
           and index_version.partition("+embedding:")[0] in {
               "world-v2-recall-index.hybrid.13", "world-v2-recall-index.hybrid.14", "world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"}
           else {}),
        **({"subject_refs": list(document.subject_refs)} if attributed else {}),
        **({"speaker_ref": document.speaker_ref}
           if attributed and document.speaker_ref is not None else {}),
        **({"prehistory": document.prehistory.model_dump(mode="json")}
           if document.prehistory is not None else {}),
        **({"accepted_fact": fact_metadata} if fact is not None else {}),
        **({"source_window_start": document.source_window_start}
           if document.source_window_start is not None and index_version.partition("+embedding:")[0] in {
               "world-v2-recall-index.hybrid.11", "world-v2-recall-index.hybrid.12",
               "world-v2-recall-index.hybrid.13",
               "world-v2-recall-index.hybrid.14", "world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20",
           } else {}),
        **({"settled_life": {
            "settled_at": life.settled_at.isoformat(),
            "world_consequence": life.content.world_consequence.model_dump(mode="json"),
        }}
           if life is not None else {}),
    }
    if document.prehistory is not None:
        result["prehistory"].pop("episodes", None)
    if (index_version.partition("+embedding:")[0] in {"world-v2-recall-index.hybrid.15", "world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"}
            and document.prehistory is not None and document.prehistory.story is not None):
        history = result["prehistory"]
        for key in ("archive_event_ref", "archive_world_revision", "archive_payload_hash",
                    "world_started_at", "occurred_from", "occurred_until", "time_precision",
                    "participant_refs"):
            history.pop(key, None)
        if history.get("location_ref") is None:
            history.pop("location_ref", None)
        for key in ("memory_kind", "source_slice", "authority", "subject_refs",
                    "occurred_from", "occurred_to"):
            result.pop(key, None)
        story = history["story"]
        for key in ("source_artifact_ref", "contract", "outer_interval_semantics", "record_characters"):
            story.pop(key, None)
        record_ref = document.source_item_ref.split(":window:")[0]
        edges = story.pop("relations")
        if any(record_ref not in {edge["left_record_id"], edge["right_record_id"]} for edge in edges):
            raise ValueError("story reading relation is unrelated to its source record")
        story["outgoing_relations"] = [
            {"to_record_ref": edge["right_record_id"], "relation_kind": edge["relation_kind"]}
            for edge in edges if edge["left_record_id"] == record_ref
        ]
        incoming = [{"from_record_ref": edge["left_record_id"], "relation_kind": edge["relation_kind"]}
                    for edge in edges if edge["right_record_id"] == record_ref]
        if incoming:
            story["incoming_relations"] = incoming
        if result["story_window"]["complete_record"]:
            result["story_window"] = {"complete_record": True}
    if index_version.partition("+embedding:")[0] in {"world-v2-recall-index.hybrid.16", "world-v2-recall-index.hybrid.17", "world-v2-recall-index.hybrid.18", "world-v2-recall-index.hybrid.19", "world-v2-recall-index.hybrid.20"} and document.prehistory is not None:
        result['reading_scope'] = 'selected_records_not_exhaustive_history'
        result['unreturned_followups'] = 'not_established'
    if apply_granularity_fading and as_of is not None:
        tier, age_days = classify_autobiographical_granularity(
            document.occurred_from,
            document.occurred_to,
            as_of=as_of,
        )
        result["memory_granularity"] = tier
        if tier != "recent_verbatim":
            result["approximate_age_days"] = int(age_days)
        is_factual_anchor = fact is not None or document.source_slice == "relevant_facts"
        if document.prehistory is None and not is_factual_anchor and isinstance(result.get("text"), str):
            result["text"] = render_autobiographical_granularity_text(
                str(result["text"]),
                tier=tier,
                age_days=age_days,
                emotional_tone=emotional_tone,
                is_factual_anchor=False,
            )
    return result
def render_faded_recall_reading(
    document: RecallDocument,
    *,
    as_of: datetime,
    index_version: str = RECALL_INDEX_POLICY_VERSION,
    emotional_tone: str | None = None,
) -> dict[str, object]:
    """Read-only autobiographical granularity view for a recall document at `as_of`."""
    return interior_recall_item(
        document,
        index_version=index_version,
        as_of=as_of,
        apply_granularity_fading=True,
        emotional_tone=emotional_tone,
    )
