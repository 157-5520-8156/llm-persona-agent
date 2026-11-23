from __future__ import annotations
import hashlib
import json
import re
from collections import OrderedDict
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import lru_cache
from types import MappingProxyType
from .appraisal_model_view import (
    compact_appraisals_for_model_view,
    sanitize_model_view_inner_materials,
)
from .life_source_origin import LifeSourceOrigin
from .affect_model_view import compact_affect_for_model_view
from .life_context_presentation import (
    ALIGNED_LEAN_TABLE_COMPILER_VERSIONS,
    SCOPED_DIARY_COMPILER_VERSIONS, SOURCE_KIND_DIARY_COMPILER_VERSIONS,
    regroup_scoped_week_diary,
)
from typing import Annotated, Any, Literal, Mapping
from zoneinfo import ZoneInfo
from pydantic import Field, field_validator, model_validator
from ..occasion import OccasionIdentity
from ..schema_core import FrozenModel, PrivacyClass, canonicalize_json_value
from ..schemas import ProjectionCursor
from ..recall_audit import PrefetchPresentationAudit
FACET_NAMES = (
    "private_self",
    "selective_memory",
    "appraisal_affect",
    "emotional_continuity",
    "subjective_relationship",
    "aspirations_conflicts",
    "autonomous_impulses",
    "expression_stance",
)
_AffectDimension = Literal[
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
]
class InteriorAffectNewComponentTarget(FrozenModel):
    dimension: _AffectDimension
    target_intensity_bp: int = Field(ge=1, le=10_000)
class InteriorAffectExistingComponentTarget(FrozenModel):
    component_id: str = Field(min_length=1, max_length=512)
    dimension: _AffectDimension
    target_intensity_bp: int = Field(ge=1, le=10_000)
class InteriorAffectOpenTransition(FrozenModel):
    operation: Literal["open"]
    component_targets: list[InteriorAffectNewComponentTarget] = Field(min_length=1, max_length=8)
    @model_validator(mode="after")
    def dimensions_are_unique(self) -> "InteriorAffectOpenTransition":
        dimensions = tuple(item.dimension for item in self.component_targets)
        if len(dimensions) != len(set(dimensions)):
            raise ValueError("new Affect component dimensions must be unique")
        return self
class InteriorAffectUpdateTransition(FrozenModel):
    operation: Literal["update"]
    episode_id: str = Field(min_length=1, max_length=512)
    component_targets: list[InteriorAffectExistingComponentTarget] = Field(
        min_length=1, max_length=8
    )
    @model_validator(mode="after")
    def component_ids_are_unique(self) -> "InteriorAffectUpdateTransition":
        component_ids = tuple(item.component_id for item in self.component_targets)
        if len(component_ids) != len(set(component_ids)):
            raise ValueError(
                "updated Affect component identities must be unique (each component_id may appear at most once in component_targets)"
            )
        return self
class InteriorAffectResolveTransition(FrozenModel):
    operation: Literal["resolve"]
    episode_id: str = Field(min_length=1, max_length=512)
    resolution_summary: str = Field(min_length=1, max_length=1_200)
class InteriorAffectSupersedeTransition(FrozenModel):
    operation: Literal["supersede"]
    episode_id: str = Field(min_length=1, max_length=512)
    component_targets: list[InteriorAffectNewComponentTarget] = Field(min_length=1, max_length=8)
    @model_validator(mode="after")
    def dimensions_are_unique(self) -> "InteriorAffectSupersedeTransition":
        dimensions = tuple(item.dimension for item in self.component_targets)
        if len(dimensions) != len(set(dimensions)):
            raise ValueError("successor Affect component dimensions must be unique")
        return self
InteriorAffectTransition = Annotated[
    InteriorAffectOpenTransition
    | InteriorAffectUpdateTransition
    | InteriorAffectResolveTransition
    | InteriorAffectSupersedeTransition,
    Field(discriminator="operation"),
]
def _canonical_json(value: object) -> str:
    def json_value(item: object) -> object:
        if isinstance(item, dict):
            return {key: json_value(child) for key, child in item.items()}
        if isinstance(item, (tuple, list)):
            return [json_value(child) for child in item]
        if isinstance(item, datetime):
            return canonicalize_json_value(item)
        return item
    try:
        return json.dumps(
            json_value(value),
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise ValueError("character interior material must be canonical JSON data") from exc
def _digest(value: object) -> str:
    return hashlib.sha256(_canonical_json(value).encode("utf-8")).hexdigest()
def _decoded_object(payload_json: str) -> Mapping[str, object]:
    decoded = json.loads(payload_json)
    if not isinstance(decoded, dict):
        raise ValueError("character interior view content must be an object")
    return MappingProxyType(decoded)
COMPILE_TIME_SOURCELESS_ALLOWLIST = frozenset({"logical_time"})
POST_REDACTION_ONLY_KEYS = frozenset(
    {
        "conversation",
        "day_sheet",
        "routine_background",
        "lived_moment",
        "since_he_last_spoke",
        "我最近留下的",
    }
)
_PROJECTION_STUB_MATERIAL_KEYS = frozenset(("situation", "continuity", *FACET_NAMES))
def compile_time_material_is_source_bound(key: str, value: object) -> bool:
    if key in POST_REDACTION_ONLY_KEYS:
        return False
    if key in COMPILE_TIME_SOURCELESS_ALLOWLIST:
        return True
    if isinstance(value, list):
        return all(
            isinstance(item, dict)
            and isinstance(item.get("source_ref"), str)
            and item["source_ref"]
            for item in value
        )
    if isinstance(value, dict):
        if value.get("availability") == "unavailable" and not isinstance(
            value.get("items"), list
        ):
            return True
        items = value.get("items")
        if isinstance(items, list):
            return all(
                isinstance(item, dict)
                and isinstance(item.get("source_ref"), str)
                and item["source_ref"]
                for item in items
            )
        if isinstance(value.get("source_ref"), str) and value["source_ref"]:
            return True
        refs = value.get("source_refs")
        return bool(
            isinstance(refs, (list, tuple))
            and refs
            and all(isinstance(ref, str) and ref for ref in refs)
        )
    return False
def assert_compile_time_materials_are_source_bound(
    materials: Mapping[str, object],
) -> None:
    for scope, value in materials.items():
        if not compile_time_material_is_source_bound(scope, value):
            raise ValueError(
                "character interior compile-time material must be source-bound"
                f" ({scope})"
            )
def _redact_materials(
    materials: dict[str, object], visible_source_refs: set[str]
) -> dict[str, object]:
    redacted: dict[str, object] = {}
    for key, value in materials.items():
        if isinstance(value, list):
            retained = [
                item
                for item in value
                if not isinstance(item, dict)
                or not isinstance(item.get("source_ref"), str)
                or item["source_ref"] in visible_source_refs
            ]
            if retained:
                redacted[key] = retained
            continue
        if isinstance(value, dict) and isinstance(value.get("items"), list):
            retained = [
                item
                for item in value["items"]
                if not isinstance(item, dict)
                or not isinstance(item.get("source_ref"), str)
                or item["source_ref"] in visible_source_refs
            ]
            if retained:
                redacted[key] = {**value, "items": retained}
            elif value.get("availability") == "unavailable":
                redacted[key] = value
            else:
                refs = value.get("source_refs")
                if (
                    isinstance(refs, (list, tuple))
                    and refs
                    and all(
                        isinstance(ref, str) and ref in visible_source_refs
                        for ref in refs
                    )
                ):
                    redacted[key] = {**value, "items": []}
            continue
        if isinstance(value, dict):
            refs = value.get("source_refs")
            if isinstance(refs, (list, tuple)) and refs:
                if all(
                    isinstance(ref, str) and ref in visible_source_refs for ref in refs
                ):
                    redacted[key] = value
                continue
            if isinstance(value.get("source_ref"), str):
                if value["source_ref"] in visible_source_refs:
                    redacted[key] = value
                continue
            if value.get("availability") == "unavailable":
                redacted[key] = value
                continue
        if key in COMPILE_TIME_SOURCELESS_ALLOWLIST:
            redacted[key] = value
    return redacted
_TRANSCRIPT_SPEAKERS = {"counterpart": "他", "companion": "我"}


def _filter_dialogue_companion_entries(
    entries: Sequence[object],
) -> tuple[list[object], set[str]]:
    kept: list[object] = []
    dropped_refs: set[str] = set()
    seen_companion_texts_since_cp: set[str] = set()
    for entry in entries:
        if not isinstance(entry, Mapping):
            kept.append(entry)
            continue
        speaker = entry.get("speaker")
        if speaker == "counterpart":
            seen_companion_texts_since_cp.clear()
            kept.append(entry)
            continue
        if speaker == "companion":
            is_unknown = entry.get("delivery_state") == "unknown"
            norm_txt = str(entry.get("text") or "").strip()
            is_dup = bool(norm_txt) and norm_txt in seen_companion_texts_since_cp
            if is_unknown or is_dup:
                for ref_key in (entry.get("dialogue_id"), entry.get("source_ref")):
                    if isinstance(ref_key, str) and ref_key:
                        dropped_refs.add(ref_key)
                continue
            if norm_txt:
                seen_companion_texts_since_cp.add(norm_txt)
        kept.append(entry)
    return kept, dropped_refs


def _rendered_conversation(
    materials: Mapping[str, object], logical_time: datetime | None = None
) -> list[str]:
    entries = materials.get("recent_dialogue")
    if not isinstance(entries, list):
        entries = []
    if logical_time is not None and (
        logical_time.tzinfo is None or logical_time.utcoffset() is None
    ):
        logical_time = None
    rows: list[tuple[int, str, str, str]] = []
    seen_photo: set[str] = set()
    oldest_dialogue_occurred: datetime | None = None
    filtered_entries, _ = _filter_dialogue_companion_entries(entries)
    for entry in filtered_entries:
        if not isinstance(entry, dict):
            continue
        text = entry.get("text")
        if not isinstance(text, str) or not text.strip():
            continue
        speaker = _TRANSCRIPT_SPEAKERS.get(str(entry.get("speaker")), "?")
        occurred = _instant(entry.get("occurred_at"))
        if occurred is not None and (
            oldest_dialogue_occurred is None or occurred < oldest_dialogue_occurred
        ):
            oldest_dialogue_occurred = occurred
        age = _conversation_age(occurred, logical_time)
        body = text.strip()
        line = f"{speaker}（{age}）：{body}" if age and age != "刚刚" else f"{speaker}：{body}"
        sequence = entry.get("sequence")
        seq = sequence if isinstance(sequence, int) and not isinstance(sequence, bool) else 0
        occurred_key = occurred.isoformat() if occurred is not None else ""
        rows.append((seq, occurred_key, line, body))
        if body.startswith("[") and body.endswith("]"):
            seen_photo.add(body[1:-1].strip())
    photos = materials.get("photos_i_shared")
    if isinstance(photos, list):
        for photo in photos:
            if not isinstance(photo, dict):
                continue
            about = photo.get("about")
            about_text = about.strip() if isinstance(about, str) and about.strip() else ""
            line_text = photo.get("line")
            body = (
                f"[{about_text}]"
                if about_text
                else (
                    line_text.strip()
                    if isinstance(line_text, str) and line_text.strip()
                    else ""
                )
            )
            if not body:
                continue
            marker = about_text or body.strip("[]")
            if marker in seen_photo:
                continue
            occurred = _instant(photo.get("shared_at"))
            if (
                rows
                and oldest_dialogue_occurred is not None
                and occurred is not None
                and occurred < oldest_dialogue_occurred
            ):
                continue
            when = photo.get("when")
            age = when if isinstance(when, str) and when.strip() else None
            line = (
                f"我（{age}）：{body}"
                if age and age != "刚刚"
                else f"我：{body}"
            )
            if (
                occurred is not None
                and logical_time is not None
                and occurred > logical_time
            ):
                occurred = logical_time
            occurred_key = occurred.isoformat() if occurred is not None else ""
            seq = max(
                (item[0] for item in rows if not occurred_key or item[1] <= occurred_key),
                default=max((item[0] for item in rows), default=0),
            )
            rows.append((seq, occurred_key, line, body))
            seen_photo.add(marker)
    rows.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[2] for item in rows]
LIVED_MOMENT_MATERIAL_KEY = "lived_moment"
from ..plugins.bus import (
    _LIVE_STATUSES,
    _elapsed_phrase,
    _instant,
    _is_live,
    _material_entries,
)
from ..plugins.affect_relationship.walking_in import (
    _AFFECT_CN_LABELS,
    _AFFECT_FELT_TEXTURE,
    _extract_authored_relationship_note,
    _felt_affect_experiential_gloss,
    _is_corrupted_sampling_text,
    _walking_in_impression,
    _walking_in_open_curiosity,
    _walking_in_personal_taste,
    _walking_in_relational_habit,
    _walking_in_relational_tension,
    _walking_in_residue,
    _walking_in_stage_posture,
)
from ..plugins.campus_life.walking_in import (
    _are_experiences_causally_linked,
    _find_chat_to_life_origin,
    _walking_in_activity,
    _walking_in_continuous_trajectory,
    _walking_in_life_weight,
    _walking_in_recent_self_stories,
    _walking_in_self_agenda,
)
from ..plugins.fate_world.walking_in import (
    _OBJECT_PRONOUN_RE,
    _OTHER_FEMALE_MARKERS,
    _RESIDENCE_TAG_LABELS,
    _SEASON_LABELS,
    _SELF_PRONOUN_RE,
    _sanitize_env_piece,
    _time_of_day_phrase,
    _to_first_person_self_reference,
    _walking_in_ambient_scene,
    _walking_in_environment,
)
from ..plugins.memory_atlas.disclosure_ledger import (
    ChatDisclosureLedger,
    _ACTIVE_CHAT_DISCLOSURE_LEDGER,
    _CJK_PARTICLES,
    _DISCLOSURE_LEDGER_BY_CURSOR,
    _GENERIC_CHAT_BIGRAMS,
    _GENERIC_CHAT_TRIGRAMS,
    _GENERIC_STANCE_PLACEHOLDERS,
    _STORY_STOP_CHARS,
    _clip_inner_stream_thought,
    _expand_disclosed_ref_keys,
    _extract_companion_chat_texts,
    _extract_concrete_story_anchors,
    _extract_proposal_inner_thought,
    _extract_proposal_world_claims,
    _extract_recent_inner_stream,
    _has_disclosure_ledger,
    _is_unshared_in_companion_dialogue,
    _lookup_disclosed_claim,
    chat_disclosure_ledger_scope,
    compile_chat_disclosure_ledger,
    lookup_chat_disclosure_ledger,
    register_chat_disclosure_ledger,
)
from ..plugins.memory_atlas.spontaneous_recall import (
    _BASELINE_COUNTERPART_FACT_PREDICATES,
    _DYNAMIC_COUNTERPART_FACT_PREDICATES,
    _walking_in_counterpart_recent_life,
    _walking_in_shared_dialogue_callback,
    _walking_in_spontaneous_memory_flash,
)
from ..plugins.perception_bilibili.walking_in import (
    _walking_in_recent_browsed_tidbit,
)

def _lived_moment(
    *,
    week_diary: list[dict[str, object]],
    logical_time: datetime | None,
    appraisals: object = None,
    impressions: object = None,
    current_activities: object = None,
    recently_ended_activities: object = None,
    situation: object = None,
    pending_world_occurrences: object = None,
    planned_activities: object = None,
    aspirations: object = None,
    recent_self_experiences: object = None,
    biographical_context: object = None,
    affect: object = None,
    relationship: object = None,
    protagonist_npc_relationships: object = None,
    world_planning: object = None,
    memory_understandings: object = None,
    automatic_prefetch: object = None,
    remembered_material: object = None,
    materials: Mapping[str, object] | None = None,
    actor_ref: str | None = None,
    companion_texts: Sequence[str] = (),
) -> str | None:
    parts: list[str] = []
    if logical_time is not None:
        today = logical_time.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        for item in week_diary:
            if item.get("date") != today:
                continue
            lines = item.get("lines")
            if not isinstance(lines, list):
                break
            clipped = [line.strip() for line in lines if isinstance(line, str) and line.strip()][:2]
            if clipped:
                parts.append("今天已经过的：" + "；".join(clipped))
            break
    activity_line = _walking_in_activity(
        current_activities=current_activities,
        recently_ended_activities=recently_ended_activities,
        situation=situation,
        pending_world_occurrences=pending_world_occurrences,
        logical_time=logical_time,
        actor_ref=actor_ref,
        companion_texts=companion_texts,
        recent_self_experiences=recent_self_experiences,
        world_planning=world_planning,
        biographical_context=biographical_context,
    )
    if activity_line:
        parts.append(activity_line)
    trajectory_line = _walking_in_continuous_trajectory(
        recently_ended_activities=recently_ended_activities,
        recent_self_experiences=recent_self_experiences,
        logical_time=logical_time,
    )
    if trajectory_line:
        parts.append(trajectory_line)
    recent_stories_line = _walking_in_recent_self_stories(
        recent_self_experiences=recent_self_experiences,
        logical_time=logical_time,
        companion_texts=companion_texts,
        materials=materials,
    )
    if recent_stories_line:
        parts.append(recent_stories_line)
    env_line = _walking_in_environment(recent_self_experiences, logical_time)
    if env_line:
        parts.append(env_line)
    ambient_line = _walking_in_ambient_scene(
        biographical_context,
        logical_time=logical_time,
    )
    if ambient_line:
        parts.append(ambient_line)
    stage_posture = _walking_in_stage_posture(
        memory_understandings,
        companion_texts=companion_texts,
        materials=materials,
        logical_time=logical_time,
    )
    if stage_posture:
        parts.append(stage_posture)
    parts.extend(
        _walking_in_self_agenda(
            planned_activities=planned_activities,
            aspirations=aspirations,
            logical_time=logical_time,
            companion_texts=companion_texts,
        )
    )
    parts.extend(
        _walking_in_life_weight(
            biographical_context=biographical_context,
            affect=affect,
            relationship=relationship,
            protagonist_npc_relationships=protagonist_npc_relationships,
            world_planning=world_planning,
            logical_time=logical_time,
            companion_texts=companion_texts,
            already_rendered_stories=recent_stories_line,
            recent_self_experiences=recent_self_experiences,
            recently_ended_activities=recently_ended_activities,
        )
    )
    spontaneous_flash = _walking_in_spontaneous_memory_flash(
        automatic_prefetch=automatic_prefetch,
        remembered_material=remembered_material,
        companion_texts=companion_texts,
        materials=materials,
        logical_time=logical_time,
    )
    if spontaneous_flash:
        parts.append(spontaneous_flash)
    if isinstance(materials, Mapping):
        counterpart_life = _walking_in_counterpart_recent_life(
            relevant_facts=materials.get("relevant_facts"),
            automatic_prefetch=automatic_prefetch,
            logical_time=logical_time,
            actor_ref=actor_ref,
            materials=materials,
        )
        if counterpart_life:
            parts.append(counterpart_life)
        browsed_tidbit = _walking_in_recent_browsed_tidbit(
            perception=materials.get("perception"),
            companion_texts=companion_texts,
            materials=materials,
        )
        if browsed_tidbit:
            parts.append(browsed_tidbit)
        shared_callback = _walking_in_shared_dialogue_callback(
            automatic_prefetch=automatic_prefetch,
            remembered_material=remembered_material,
            unresolved=materials.get("unresolved"),
            materials=materials,
            logical_time=logical_time,
        )
        if shared_callback:
            parts.append(shared_callback)
    relational_habit = _walking_in_relational_habit(
        memory_understandings,
        materials=materials,
        logical_time=logical_time,
    )
    if relational_habit:
        parts.append(relational_habit)
    personal_taste = _walking_in_personal_taste(memory_understandings)
    if personal_taste:
        parts.append(personal_taste)
    open_curiosity = _walking_in_open_curiosity(memory_understandings)
    if open_curiosity:
        parts.append(open_curiosity)
    inner_stream = _extract_recent_inner_stream(materials)
    if inner_stream:
        from ..plugins.memory_atlas.disclosure_ledger import _recent_novelty_ratio

        deduped_stream: list[str] = []
        for thought in inner_stream[-2:]:
            if deduped_stream and _recent_novelty_ratio(thought, deduped_stream) < 0.45:
                continue
            clipped = thought[:45].rstrip("，；、 ") + "…" if len(thought) > 45 else thought
            deduped_stream.append(clipped)
        if deduped_stream and not (
            len(inner_stream) >= 2
            and len(deduped_stream) == 1
            and _recent_novelty_ratio(inner_stream[-1], inner_stream[:-1]) < 0.45
        ):
            parts.append("刚刚延续的心绪：" + "；".join(deduped_stream))
    residue = _walking_in_residue(appraisals, logical_time)
    if residue:
        parts.append(residue)
    impression = _walking_in_impression(impressions, logical_time, materials=materials)
    if impression:
        parts.append(impression)
    if not parts:
        return None
    return "。".join(parts) + "。"
def _rendered_lived_moment(
    materials: Mapping[str, object],
    logical_time: datetime | None,
    *,
    actor_ref: str | None = None,
) -> str | None:
    if logical_time is not None and (
        logical_time.tzinfo is None or logical_time.utcoffset() is None
    ):
        logical_time = None
    raw_diary = materials.get("week_diary")
    week_diary = (
        [item for item in raw_diary if isinstance(item, dict)]
        if isinstance(raw_diary, list)
        else []
    )
    return _lived_moment(
        week_diary=week_diary,
        logical_time=logical_time,
        appraisals=materials.get("appraisals"),
        impressions=materials.get("private_impressions"),
        current_activities=materials.get("current_activities"),
        recently_ended_activities=materials.get("recently_ended_activities"),
        situation=materials.get("situation"),
        pending_world_occurrences=materials.get("pending_world_occurrences"),
        planned_activities=materials.get("planned_activities"),
        aspirations=materials.get("aspirations"),
        recent_self_experiences=materials.get("recent_self_experiences"),
        biographical_context=materials.get("biographical_context"),
        affect=materials.get("affect"),
        relationship=materials.get("relationship"),
        protagonist_npc_relationships=materials.get("protagonist_npc_relationships"),
        world_planning=materials.get("world_planning"),
        memory_understandings=materials.get("memory_understandings"),
        automatic_prefetch=materials.get("automatic_prefetch"),
        remembered_material=materials.get("remembered_material"),
        materials=materials,
        actor_ref=actor_ref,
        companion_texts=_extract_companion_chat_texts(materials),
    )
_DAY_SKELETON = None
class _RoutineWindow(FrozenModel):
    slot: str
    title: str
    starts_hour: int
    ends_hour: int
    location: str = ""
    kind: str = ""
class _RoutineTheme(FrozenModel):
    theme_id: str
    title: str
    weekdays: tuple[int, ...]
    starts_hour: int
    duration_hours: int
    location: str = ""
class _RoutineBackground(FrozenModel):
    contract: Literal["routine-background.1"] = "routine-background.1"
    authority: Literal["habit_background_not_a_plan_or_experience"] = "habit_background_not_a_plan_or_experience"
    source: Literal["configured_world_seed"] = "configured_world_seed"
    availability: Literal["available", "unavailable"]
    daily_habits: tuple[_RoutineWindow, ...] = ()
    weekly_habits: tuple[_RoutineTheme, ...] = ()
def _configured_day_skeleton():
    from ..day_skeleton import load_world_day_skeleton
    global _DAY_SKELETON
    if _DAY_SKELETON is None:
        try:
            _DAY_SKELETON = load_world_day_skeleton()
        except (OSError, TypeError, ValueError):
            return None
    return _DAY_SKELETON
def capture_routine_background() -> _RoutineBackground:
    skeleton = _configured_day_skeleton()
    if skeleton is None:
        return _RoutineBackground(availability="unavailable")
    return _RoutineBackground(
        availability="available",
        daily_habits=tuple(_RoutineWindow(**asdict(slot)) for slot in skeleton.slots),
        weekly_habits=tuple(_RoutineTheme(**asdict(theme)) for theme in skeleton.themes),
    )
def _rendered_day_sheet(
    materials: Mapping[str, object], logical_time: datetime | None,
    *, include_seed_routines: bool = True, include_weekday: bool = True,
) -> str | None:
    from ..day_skeleton import WorldDaySkeleton, compile_day_sheet
    biography = materials.get("biographical_context")
    head = biography[0] if isinstance(biography, list) and biography else None
    instant = logical_time
    if instant is not None and (instant.tzinfo is None or instant.utcoffset() is None):
        instant = None
    if instant is None and isinstance(head, dict):
        instant = _instant(head.get("logical_at"))
    if instant is None:
        instant = _instant(materials.get("logical_time"))
    if instant is None:
        return None
    skeleton = _configured_day_skeleton() if include_seed_routines else WorldDaySkeleton((), ())
    if skeleton is None:
        return None
    phase = head.get("academic_phase") if isinstance(head, dict) else None
    year = head.get("academic_year") if isinstance(head, dict) else None
    age = head.get("age") if isinstance(head, dict) else None
    season = head.get("season") if isinstance(head, dict) else None
    return compile_day_sheet(
        logical_at=instant,
        skeleton=skeleton,
        academic_phase=phase if isinstance(phase, str) else None,
        academic_year=year if isinstance(year, int) else None,
        age=age if isinstance(age, int) else None,
        season=season if isinstance(season, str) else None,
        include_weekday=include_weekday,
    )
def _regroup_week_diary(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list):
        return []
    grouped: dict[str, dict[str, str]] = {}
    for item in value:
        if not isinstance(item, dict):
            continue
        day = item.get("date")
        line = item.get("line")
        source_ref = item.get("source_ref")
        if (
            not isinstance(day, str) or not day
            or not isinstance(line, str) or not line.strip()
            or not isinstance(source_ref, str) or not source_ref
        ):
            continue
        grouped.setdefault(day, {}).setdefault(line.strip(), source_ref)
    return [
        {
            "date": day,
            "lines": list(lines),
            "line_sources": [
                {"line_index": index, "source_ref": source_ref}
                for index, source_ref in enumerate(lines.values())
            ],
        }
        for day, lines in grouped.items()
    ]
def _regroup_folded_dialogue(value: object) -> list[dict[str, object]]:
    if not isinstance(value, list) or not value:
        return []
    if isinstance(value[0], dict) and isinstance(value[0].get("dialogue_ids"), list):
        return [item for item in value if isinstance(item, dict)]
    grouped: dict[int, list[dict[str, object]]] = {}
    for item in value:
        if not isinstance(item, dict):
            continue
        ordinal = item.get("chunk_ordinal")
        key = ordinal if isinstance(ordinal, int) and not isinstance(ordinal, bool) else 0
        grouped.setdefault(key, []).append(item)
    chunks: list[dict[str, object]] = []
    for ordinal in sorted(grouped):
        entries = grouped[ordinal]
        ids = [
            dialogue_id
            for entry in entries
            if isinstance((dialogue_id := entry.get("dialogue_id")), str) and dialogue_id
        ]
        lines = [
            line
            for entry in entries
            if isinstance((line := entry.get("line")), str) and line
        ]
        occurred = [
            stamp
            for entry in entries
            if isinstance((stamp := entry.get("occurred_at")), str) and stamp
        ]
        if not ids and not lines:
            continue
        chunk: dict[str, object] = {"dialogue_ids": ids, "lines": lines}
        if occurred:
            chunk["from"] = occurred[0]
            chunk["to"] = occurred[-1]
        chunks.append(chunk)
    return chunks
def _visible_dialogue_texts(materials: Mapping[str, object]) -> set[str]:
    texts: set[str] = set()
    for entry in _material_entries(materials, "recent_dialogue"):
        text = entry.get("text")
        if isinstance(text, str) and text.strip():
            texts.add(text.strip())
    folded = materials.get("folded_dialogue")
    if not isinstance(folded, list):
        return texts
    for entry in folded:
        if not isinstance(entry, dict):
            continue
        line = entry.get("line")
        if isinstance(line, str) and ": " in line:
            body = line.split(": ", 1)[1].strip()
            if body:
                texts.add(body)
        text = entry.get("text")
        if isinstance(text, str) and text.strip():
            texts.add(text.strip())
    return texts
def _refresh_stimulus_excerpts(materials: dict[str, object]) -> dict[str, object]:
    appraisals = materials.get("appraisals")
    if not isinstance(appraisals, list):
        return materials
    visible = _visible_dialogue_texts(materials)
    refreshed: list[object] = []
    changed = False
    for entry in appraisals:
        if not isinstance(entry, dict):
            refreshed.append(entry)
            continue
        excerpts = entry.get("stimulus_excerpts")
        if not isinstance(excerpts, list):
            refreshed.append(entry)
            continue
        kept = [
            excerpt
            for excerpt in excerpts
            if isinstance(excerpt, str) and excerpt.strip() and excerpt.strip() in visible
        ]
        if kept == excerpts:
            refreshed.append(entry)
            continue
        item = dict(entry)
        if kept:
            item["stimulus_excerpts"] = kept
        else:
            item.pop("stimulus_excerpts", None)
        refreshed.append(item)
        changed = True
    return {**materials, "appraisals": refreshed} if changed else materials
def _rendered_since_he_last_spoke(
    materials: Mapping[str, object], logical_time: datetime | None
) -> dict[str, object] | None:
    if logical_time is None or logical_time.tzinfo is None or logical_time.utcoffset() is None:
        return None
    latest: datetime | None = None
    latest_is_current_turn = False
    counterpart_times: list[datetime] = []
    companion_times: list[datetime] = []
    for entry in _material_entries(materials, "recent_dialogue"):
        occurred = _instant(entry.get("occurred_at"))
        if occurred is None:
            continue
        speaker = entry.get("speaker")
        if speaker == "companion":
            companion_times.append(occurred)
            continue
        if speaker != "counterpart":
            continue
        counterpart_times.append(occurred)
        reasons = entry.get("continuity_reasons")
        is_current = isinstance(reasons, (list, tuple)) and "current_turn" in reasons
        if latest is None or occurred > latest or (occurred == latest and is_current):
            latest = occurred
            latest_is_current_turn = is_current
    for entry in _material_entries(materials, "folded_dialogue"):
        line = entry.get("line")
        if not isinstance(line, str):
            continue
        occurred = _instant(entry.get("occurred_at"))
        if occurred is None:
            continue
        if line.startswith("companion: "):
            companion_times.append(occurred)
            continue
        if not line.startswith("counterpart: "):
            continue
        counterpart_times.append(occurred)
        if latest is None or occurred > latest:
            latest = occurred
            latest_is_current_turn = False
    if latest is None:
        return None
    elapsed = int((logical_time - latest).total_seconds())
    if elapsed < 0:
        return None
    rendered: dict[str, object] = {"seconds": elapsed}
    if latest_is_current_turn:
        earlier_counterpart = [t for t in counterpart_times if t < latest]
        if earlier_counterpart:
            prev_counterpart = max(earlier_counterpart)
            prior_silence = int((latest - prev_counterpart).total_seconds())
            if prior_silence > 0:
                rendered["prior_silence_seconds"] = prior_silence
            unanswered_companion = [
                t for t in companion_times if prev_counterpart < t < latest
            ]
        else:
            unanswered_companion = [t for t in companion_times if t < latest]
        if unanswered_companion:
            wait_seconds = int((latest - min(unanswered_companion)).total_seconds())
            if wait_seconds > 0:
                rendered["unanswered_companion_wait_seconds"] = wait_seconds
    return rendered
INNER_RETENTION_MATERIAL_KEY = "我最近留下的"
_RETENTION_LINE_LIMIT = 8
def _conversation_age(
    occurred: datetime | None, logical_time: datetime | None
) -> str | None:
    if occurred is None or logical_time is None:
        return None
    if occurred > logical_time:
        return "刚刚"
    return _elapsed_phrase(occurred, logical_time)
def _live_affect_lines(
    materials: Mapping[str, object], logical_time: datetime | None
) -> list[str]:
    lines: list[str] = []
    for episode in _material_entries(materials, "affect"):
        if not _is_live(episode):
            continue
        components = episode.get("components")
        if not isinstance(components, list):
            continue
        for component in components:
            if not isinstance(component, dict):
                continue
            dimension = component.get("dimension")
            if not isinstance(dimension, str) or not dimension:
                continue
            intensity = component.get("intensity_bp")
            head = (
                f"{dimension} {intensity}"
                if isinstance(intensity, int) and not isinstance(intensity, bool)
                else dimension
            )
            opened = _instant(component.get("opened_at")) or _instant(episode.get("opened_at"))
            phrase = (
                _elapsed_phrase(opened, logical_time)
                if opened is not None and logical_time is not None
                else None
            )
            lines.append(f"{head}（{phrase}开的）" if phrase else head)
            if len(lines) >= _RETENTION_LINE_LIMIT:
                return lines
    return lines
def _retention_instants(materials: Mapping[str, object]) -> list[datetime]:
    instants: list[datetime] = []
    for episode in _material_entries(materials, "affect"):
        for key in ("opened_at", "updated_at"):
            moment = _instant(episode.get(key))
            if moment is not None:
                instants.append(moment)
        components = episode.get("components")
        if isinstance(components, list):
            for component in components:
                if isinstance(component, dict):
                    moment = _instant(component.get("opened_at"))
                    if moment is not None:
                        instants.append(moment)
    for impression in _material_entries(materials, "private_impressions"):
        moment = _instant(impression.get("first_seen"))
        if moment is not None:
            instants.append(moment)
    return instants
def _companion_turn_windows(
    materials: Mapping[str, object],
) -> list[tuple[datetime, datetime]]:
    ordered: list[tuple[datetime, bool]] = []
    for entry in _material_entries(materials, "recent_dialogue"):
        occurred = _instant(entry.get("occurred_at"))
        if occurred is not None:
            ordered.append((occurred, entry.get("speaker") == "companion"))
    ordered.sort()
    windows: list[tuple[datetime, datetime]] = []
    opened: datetime | None = None
    run_end: datetime | None = None
    for occurred, is_companion in ordered:
        if is_companion:
            run_end = occurred
            continue
        if run_end is not None and opened is not None:
            windows.append((opened, run_end))
        run_end = None
        opened = occurred
    if run_end is not None and opened is not None:
        windows.append((opened, run_end))
    return windows
def _rendered_inner_retention(
    materials: Mapping[str, object], logical_time: datetime | None
) -> dict[str, object] | None:
    if logical_time is not None and logical_time.utcoffset() is None:
        logical_time = None
    affect_lines = _live_affect_lines(materials, logical_time)
    impressions = sum(
        1 for entry in _material_entries(materials, "private_impressions") if _is_live(entry)
    )
    windows = _companion_turn_windows(materials)
    if not affect_lines and not impressions and not windows:
        return None
    weights = [
        weight
        for entry in _material_entries(materials, "appraisals")
        if isinstance((weight := entry.get("confidence_bp")), int)
        and not isinstance(weight, bool)
    ][:_RETENTION_LINE_LIMIT]
    retention: dict[str, object] = {
        "还活着的持续情绪": affect_lines,
        "还在的私人印象": impressions,
        "最近这些读法的分量": weights,
    }
    if windows:
        marks = _retention_instants(materials)
        retention["最近我说话的回合"] = len(windows)
        retention["其中没有新增持续情绪或私人印象的"] = sum(
            1
            for lower, upper in windows
            if not any(lower < mark <= upper for mark in marks)
        )
    return retention
class _InteriorContextView(FrozenModel):
    availability: Literal["available", "unavailable"]
    payload_json: str
    source_refs: tuple[str, ...] = ()
    content_hash: str = Field(min_length=64, max_length=64)
    @property
    def content(self) -> Mapping[str, object]:
        return _decoded_object(self.payload_json)
    @model_validator(mode="after")
    def source_and_payload_are_consistent(self) -> "_InteriorContextView":
        decoded = json.loads(self.payload_json)
        if not isinstance(decoded, dict) or self.payload_json != _canonical_json(decoded):
            raise ValueError("character interior view payload must be a canonical object")
        if self.content_hash != _digest(decoded):
            raise ValueError("character interior view content hash is invalid")
        if len(self.source_refs) != len(set(self.source_refs)):
            raise ValueError("character interior view source refs must be unique")
        if self.availability == "available" and not self.source_refs:
            raise ValueError("available character interior view must be source-bound")
        if self.availability == "unavailable" and (decoded or self.source_refs):
            raise ValueError("unavailable character interior view cannot claim material")
        return self
    @classmethod
    def from_material(
        cls,
        *,
        availability: str,
        content: Mapping[str, Any],
        source_refs: tuple[str, ...],
    ) -> "_InteriorContextView":
        payload_json = _canonical_json(dict(content))
        return cls(
            availability=availability,
            payload_json=payload_json,
            source_refs=source_refs,
            content_hash=_digest(dict(content)),
        )
class _InteriorFacet(_InteriorContextView):
    name: str
    @field_validator("name")
    @classmethod
    def name_is_one_of_the_contract_facets(cls, value: str) -> str:
        if value not in FACET_NAMES:
            raise ValueError("unknown character interior facet")
        return value
class _InteriorSourceInventoryItem(FrozenModel):
    source_ref: str = Field(min_length=1)
    scope: str = Field(min_length=1)
    content_hash: str = Field(min_length=64, max_length=64)
    privacy_class: str | None = Field(default=None, min_length=1, max_length=64)
    authority_scope: str | None = Field(default=None, min_length=1, max_length=128)
    authority_bindings: tuple["_InteriorSourceAuthorityBinding", ...] = ()
    direct_source_refs: tuple[str, ...] = ()
    entity_revision: int | None = Field(default=None, ge=1)
    valid_from: str | None = Field(default=None, min_length=1, max_length=64)
    valid_to: str | None = Field(default=None, min_length=1, max_length=64)
    expires_at: str | None = Field(default=None, min_length=1, max_length=64)
    predecessor_refs: tuple[str, ...] = ()
    conflict_refs: tuple[str, ...] = ()
    revision_refs: tuple[str, ...] = ()
    @model_validator(mode="after")
    def temporal_bounds_are_explicit_and_ordered(self) -> "_InteriorSourceInventoryItem":
        binding_identities = tuple(
            (
                item.source_kind,
                item.authority_type,
                item.ref,
                item.source_world_revision,
                item.immutable_hash,
            )
            for item in self.authority_bindings
        )
        if binding_identities != tuple(sorted(set(binding_identities))):
            raise ValueError("character interior authority bindings must be canonical")
        for label, refs in (
            ("direct source", self.direct_source_refs),
            ("predecessor", self.predecessor_refs),
            ("conflict", self.conflict_refs),
            ("revision", self.revision_refs),
        ):
            if refs != tuple(dict.fromkeys(refs)) or any(not ref for ref in refs):
                raise ValueError(f"character interior {label} refs must be unique and non-empty")
        authority_refs = {item.ref for item in self.authority_bindings}
        if authority_refs and not authority_refs.issubset(set(self.direct_source_refs)):
            raise ValueError("character interior direct refs omit an authority binding")
        parsed: dict[str, datetime] = {}
        for field_name in ("valid_from", "valid_to", "expires_at"):
            raw = getattr(self, field_name)
            if raw is None:
                continue
            try:
                value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(
                    f"character interior source {field_name} must be ISO datetime"
                ) from exc
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError(f"character interior source {field_name} must be timezone-aware")
            parsed[field_name] = value
        if (
            "valid_from" in parsed
            and "valid_to" in parsed
            and parsed["valid_to"] < parsed["valid_from"]
        ):
            raise ValueError("character interior source validity window is inverted")
        return self
    def model_view(self) -> dict[str, object]:
        value: dict[str, object] = {
            "source_ref": self.source_ref,
            "scope": self.scope,
            "content_hash": self.content_hash,
        }
        optional = {
            "privacy_class": self.privacy_class,
            "authority_scope": self.authority_scope,
            "entity_revision": self.entity_revision,
            "valid_from": self.valid_from,
            "valid_to": self.valid_to,
            "expires_at": self.expires_at,
        }
        value.update({key: item for key, item in optional.items() if item is not None})
        if self.authority_bindings:
            value["authority_refs"] = list(
                dict.fromkeys(item.ref for item in self.authority_bindings)
            )
        for key, refs in (
            ("direct_source_refs", self.direct_source_refs),
            ("predecessor_refs", self.predecessor_refs),
            ("conflict_refs", self.conflict_refs),
            ("revision_refs", self.revision_refs),
        ):
            if refs:
                value[key] = list(refs)
        return value
class _InteriorSourceAuthorityBinding(FrozenModel):
    source_kind: Literal[
        "committed_event",
        "execution_receipt",
        "projection_snapshot",
        "immutable_payload",
    ]
    authority_type: str = Field(min_length=1, max_length=128)
    ref: str = Field(min_length=1, max_length=1_024)
    source_world_revision: int = Field(ge=0)
    immutable_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
class _InteriorBinding(FrozenModel):
    availability: Literal["available", "unavailable"]
    payload_json: str = "null"
    content_hash: str | None = Field(default=None, min_length=64, max_length=64)
    reason: str | None = Field(default=None, min_length=1, max_length=128)
    @property
    def value(self) -> object:
        return json.loads(self.payload_json)
    @model_validator(mode="after")
    def availability_matches_payload(self) -> "_InteriorBinding":
        value = json.loads(self.payload_json)
        if self.payload_json != _canonical_json(value):
            raise ValueError("character interior binding payload must be canonical")
        if self.availability == "available":
            if self.reason is not None or self.content_hash != _digest(value):
                raise ValueError("available character interior binding is incomplete")
        elif value is not None or self.content_hash is not None or self.reason is None:
            raise ValueError("unavailable character interior binding is incomplete")
        return self
    @classmethod
    def available(cls, value: object) -> "_InteriorBinding":
        return cls(
            availability="available",
            payload_json=_canonical_json(value),
            content_hash=_digest(value),
        )
    @classmethod
    def unavailable(cls, reason: str) -> "_InteriorBinding":
        return cls(availability="unavailable", reason=reason)
    def model_view(self) -> dict[str, object]:
        if self.availability == "unavailable":
            return {"availability": "unavailable"}
        return {
            "availability": "available",
            "value": self.value,
        }
class _InteriorCapabilityManifest(FrozenModel):
    contract: Literal["character-interior-capability-manifest.1"] = (
        "character-interior-capability-manifest.1"
    )
    capability_ref: str = Field(min_length=1, max_length=512)
    capability_kind: str = Field(min_length=1, max_length=128)
    payload_json: str = Field(min_length=2, max_length=262_144)
    payload_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    source_refs: tuple[str, ...] = Field(min_length=1, max_length=256)
    @property
    def payload(self) -> Mapping[str, object]:
        return _decoded_object(self.payload_json)
    @model_validator(mode="after")
    def payload_and_sources_are_bound(self) -> "_InteriorCapabilityManifest":
        value = json.loads(self.payload_json)
        if not isinstance(value, dict) or self.payload_json != _canonical_json(value):
            raise ValueError("capability manifest payload must be a canonical object")
        expected_hash = "sha256:" + hashlib.sha256(self.payload_json.encode()).hexdigest()
        if self.payload_hash != expected_hash:
            raise ValueError("capability manifest payload hash is invalid")
        if len(self.source_refs) != len(set(self.source_refs)):
            raise ValueError("capability manifest source refs must be unique")
        if any(not item for item in self.source_refs):
            raise ValueError("capability manifest source refs cannot be empty")
        return self
    def binding_value(self) -> dict[str, object]:
        return {
            "contract": self.contract,
            "capability_ref": self.capability_ref,
            "capability_kind": self.capability_kind,
            "payload_hash": self.payload_hash,
            "source_refs": list(self.source_refs),
        }
class _InteriorSubject(FrozenModel):
    inner_turn_ref: str = Field(min_length=1, max_length=512)
    world_id: str = Field(min_length=1, max_length=256)
    actor_ref: str = Field(min_length=1, max_length=256)
    trigger_ref: str = Field(min_length=1, max_length=512)
    cursor: ProjectionCursor
    logical_time: datetime
    purpose: str = Field(min_length=1, max_length=128)
    source_refs: tuple[str, ...] = Field(min_length=1, max_length=64)
    viewer_scope: Literal["deliberation_internal"] = "deliberation_internal"
    privacy_ceiling: PrivacyClass = "private"
    budget_policy_ref: str = Field(
        default="context-capsule-budget:production",
        min_length=1,
        max_length=256,
    )
    capability_manifest: _InteriorCapabilityManifest | None = None
    context_note: str | None = Field(default=None, min_length=1, max_length=1_024)
    @field_validator("source_refs")
    @classmethod
    def subject_sources_are_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError("character interior subject source refs must be unique")
        if any(not item for item in value):
            raise ValueError("character interior subject source refs cannot be empty")
        return value
    @field_validator("context_note")
    @classmethod
    def optional_note_has_content(cls, value: str | None) -> str | None:
        if value is not None and not value.strip():
            raise ValueError("character interior context note must contain text")
        return value
class InteriorStimulus(_InteriorSubject):
    contract: Literal["character-interior-stimulus.1"] = "character-interior-stimulus.1"
    stimulus_ref: str = Field(min_length=1, max_length=512)
class InteriorOpportunity(_InteriorSubject):
    contract: Literal["character-interior-opportunity.1"] = "character-interior-opportunity.1"
    opportunity_ref: str = Field(min_length=1, max_length=512)
    occasion: OccasionIdentity | None = None
class _InteriorAuthorLineage(FrozenModel):
    contract: Literal["character-interior-author-lineage.1"] = "character-interior-author-lineage.1"
    model_id: str = Field(min_length=1, max_length=256)
    model_version: str = Field(min_length=1, max_length=256)
    model_call_id: str = Field(min_length=1, max_length=512)
    request_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    response_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
    attempt_ordinal: int = Field(ge=0, le=1)
    parent_model_call_id: str | None = Field(default=None, min_length=1, max_length=512)
    @model_validator(mode="after")
    def correction_parent_matches_attempt(self) -> "_InteriorAuthorLineage":
        if (self.attempt_ordinal == 1) != (self.parent_model_call_id is not None):
            raise ValueError("character author correction lineage is incomplete")
        return self
class InnerLifeSnapshot(FrozenModel):
    contract: Literal["inner-life-snapshot.1"] = "inner-life-snapshot.1"
    snapshot_id: str = Field(min_length=1, max_length=128)
    snapshot_hash: str = Field(min_length=64, max_length=64)
    availability: Literal["available", "unavailable"]
    world_id: str | None = Field(default=None, min_length=1, max_length=256)
    actor_ref: str | None = Field(default=None, min_length=1, max_length=256)
    cursor: ProjectionCursor | None = None
    logical_time: datetime | None = None
    situation: _InteriorContextView
    continuity: _InteriorContextView
    facet_views: tuple[_InteriorFacet, ...] = Field(min_length=8, max_length=8)
    materials_json: str
    materials_hash: str = Field(min_length=64, max_length=64)
    routine_background: _RoutineBackground | None = None
    life_source_origin: LifeSourceOrigin | None = Field(
        default=None, exclude_if=lambda value: value is None,
    )
    recall_trace_json: str | None = Field(default=None, exclude=True)
    prefetch_trace_json: str | None = Field(default=None, exclude=True)
    source_refs: tuple[str, ...] = ()
    source_inventory: tuple[_InteriorSourceInventoryItem, ...] = ()
    viewer_scope: _InteriorBinding
    privacy_scope: _InteriorBinding
    capability_scope: _InteriorBinding
    context_compiler: _InteriorBinding
    snapshot_compiler: _InteriorBinding
    truncation: _InteriorBinding
    @property
    def facets(self) -> Mapping[str, _InteriorFacet]:
        return MappingProxyType({item.name: item for item in self.facet_views})
    @property
    def materials(self) -> Mapping[str, object]:
        return _decoded_object(self.materials_json)
    def _identity_material(self) -> dict[str, object]:
        identity = {
            "contract": self.contract,
            "availability": self.availability,
            "world_id": self.world_id,
            "actor_ref": self.actor_ref,
            "cursor": self.cursor.model_dump(mode="json") if self.cursor else None,
            "logical_time": (
                canonicalize_json_value(self.logical_time)
                if self.logical_time is not None
                else None
            ),
            "situation": self.situation.model_dump(mode="json"),
            "continuity": self.continuity.model_dump(mode="json"),
            "facets": tuple(item.model_dump(mode="json") for item in self.facet_views),
            "materials_json": self.materials_json,
            "materials_hash": self.materials_hash,
            "recall_trace_json": self.recall_trace_json,
            "prefetch_trace_json": self.prefetch_trace_json,
            "source_refs": self.source_refs,
            "source_inventory": tuple(
                item.model_dump(mode="json") for item in self.source_inventory
            ),
            "viewer_scope": self.viewer_scope.model_dump(mode="json"),
            "privacy_scope": self.privacy_scope.model_dump(mode="json"),
            "capability_scope": self.capability_scope.model_dump(mode="json"),
            "context_compiler": self.context_compiler.model_dump(mode="json"),
            "snapshot_compiler": self.snapshot_compiler.model_dump(mode="json"),
            "truncation": self.truncation.model_dump(mode="json"),
        }
        if self.routine_background is not None:
            identity["routine_background"] = self.routine_background.model_dump(mode="json")
        if self.life_source_origin is not None:
            identity["life_source_origin_sha256"] = self.life_source_origin.capsule_sha256
        return identity
    @model_validator(mode="after")
    def identity_and_inventory_are_complete(self) -> "InnerLifeSnapshot":
        if self.life_source_origin is not None:
            self.life_source_origin.verify_snapshot(self)
        names = tuple(item.name for item in self.facet_views)
        if names != FACET_NAMES:
            raise ValueError("character interior snapshot must contain all eight ordered facets")
        decoded_materials = json.loads(self.materials_json)
        if (
            not isinstance(decoded_materials, dict)
            or self.materials_json != _canonical_json(decoded_materials)
            or self.materials_hash != _digest(decoded_materials)
        ):
            raise ValueError("character interior materials are not content-bound")
        if self.recall_trace_json is not None:
            try:
                trace_value = json.loads(self.recall_trace_json)
            except json.JSONDecodeError as exc:
                raise ValueError("character interior recall trace is not JSON") from exc
            if not isinstance(trace_value, dict) or self.recall_trace_json != _canonical_json(
                trace_value
            ):
                raise ValueError("character interior recall trace is not canonical")
        if self.prefetch_trace_json is not None:
            try:
                trace_value = json.loads(self.prefetch_trace_json)
            except json.JSONDecodeError as exc:
                raise ValueError("character interior prefetch trace is not JSON") from exc
            if not isinstance(trace_value, dict) or self.prefetch_trace_json != _canonical_json(
                trace_value
            ):
                raise ValueError("character interior prefetch trace is not canonical")
        if len(self.source_refs) != len(set(self.source_refs)):
            raise ValueError("character interior snapshot source refs must be unique")
        inventory_refs = tuple(dict.fromkeys(item.source_ref for item in self.source_inventory))
        if inventory_refs != self.source_refs:
            raise ValueError("character interior source inventory is incomplete or unordered")
        inventory_coordinates = tuple(
            (item.source_ref, item.scope) for item in self.source_inventory
        )
        if len(inventory_coordinates) != len(set(inventory_coordinates)):
            raise ValueError("character interior source inventory coordinates are duplicated")
        material_coordinates: set[tuple[str, str]] = set()
        for scope, value in decoded_materials.items():
            if (
                scope not in _PROJECTION_STUB_MATERIAL_KEYS
                and not compile_time_material_is_source_bound(scope, value)
            ):
                raise ValueError(
                    "character interior compile-time material must be source-bound"
                    f" ({scope})"
                )
            candidates = value.get("items") if isinstance(value, dict) else value
            if not isinstance(candidates, list):
                continue
            material_coordinates.update(
                (source_ref, scope)
                for item in candidates
                if isinstance(item, dict)
                and isinstance((source_ref := item.get("source_ref")), str)
            )
        if not material_coordinates.issubset(set(inventory_coordinates)):
            raise ValueError("character interior material has no source envelope")
        inventory_ref_set = set(self.source_refs)
        if any(
            not set(facet.source_refs).issubset(inventory_ref_set) for facet in self.facet_views
        ):
            raise ValueError("character interior facet escapes the source inventory")
        if self.availability == "available" and not self.source_refs:
            raise ValueError("available character interior snapshot needs sources")
        expected_hash = _digest(self._identity_material())
        if self.snapshot_hash != expected_hash:
            raise ValueError("character interior snapshot hash is invalid")
        if self.snapshot_id != f"inner-life-snapshot:sha256:{expected_hash}":
            raise ValueError("character interior snapshot identity is invalid")
        return self
    @classmethod
    def create(
        cls,
        *,
        availability: Literal["available", "unavailable"],
        world_id: str | None,
        actor_ref: str | None,
        cursor: ProjectionCursor | None,
        logical_time: datetime | None,
        situation: _InteriorContextView,
        continuity: _InteriorContextView,
        facet_views: tuple[_InteriorFacet, ...],
        materials: Mapping[str, object],
        source_refs: tuple[str, ...],
        source_inventory: tuple[_InteriorSourceInventoryItem, ...],
        viewer_scope: _InteriorBinding,
        privacy_scope: _InteriorBinding,
        capability_scope: _InteriorBinding,
        context_compiler: _InteriorBinding,
        snapshot_compiler: _InteriorBinding,
        truncation: _InteriorBinding,
        recall_trace_json: str | None = None,
        prefetch_trace_json: str | None = None,
        routine_background: _RoutineBackground | None = None,
        life_source_origin: LifeSourceOrigin | None = None,
    ) -> "InnerLifeSnapshot":
        materials_json = _canonical_json(dict(materials))
        common: dict[str, object] = {
            "contract": "inner-life-snapshot.1",
            "availability": availability,
            "world_id": world_id,
            "actor_ref": actor_ref,
            "cursor": cursor,
            "logical_time": logical_time,
            "situation": situation,
            "continuity": continuity,
            "facet_views": facet_views,
            "materials_json": materials_json,
            "materials_hash": _digest(dict(materials)),
            "routine_background": routine_background,
            "life_source_origin": life_source_origin,
            "recall_trace_json": recall_trace_json,
            "prefetch_trace_json": prefetch_trace_json,
            "source_refs": source_refs,
            "source_inventory": source_inventory,
            "viewer_scope": viewer_scope,
            "privacy_scope": privacy_scope,
            "capability_scope": capability_scope,
            "context_compiler": context_compiler,
            "snapshot_compiler": snapshot_compiler,
            "truncation": truncation,
        }
        provisional = cls.model_construct(
            snapshot_id="pending",
            snapshot_hash="0" * 64,
            **common,
        )
        snapshot_hash = _digest(provisional._identity_material())
        return cls(
            snapshot_id=f"inner-life-snapshot:sha256:{snapshot_hash}",
            snapshot_hash=snapshot_hash,
            **common,
        )
    def model_view(
        self,
        *,
        visible_source_refs: frozenset[str] | None = None,
        include_lifecycle_states: bool = False,
    ) -> dict[str, object]:
        visible = (
            set(self.source_refs)
            if visible_source_refs is None
            else set(self.source_refs) & set(visible_source_refs)
        )
        if not include_lifecycle_states:
            lifecycle_only_refs = {
                item.source_ref for item in self.source_inventory
                if item.scope == "activity_lifecycle_states"
            } - {item.source_ref for item in self.source_inventory
                 if item.scope != "activity_lifecycle_states"}
            visible -= lifecycle_only_refs
        materials = _redact_materials(dict(self.materials), visible)
        if not include_lifecycle_states:
            materials.pop("activity_lifecycle_states", None)
        materials = _refresh_stimulus_excerpts(materials)
        materials = sanitize_model_view_inner_materials(materials)
        day_sheet = _rendered_day_sheet(
            materials, self.logical_time,
            include_seed_routines=self.routine_background is None,
            include_weekday=self.snapshot_compiler.value in ALIGNED_LEAN_TABLE_COMPILER_VERSIONS,
        )
        if day_sheet:
            materials = {**materials, "day_sheet": day_sheet}
        if self.routine_background is not None:
            materials = {**materials, "routine_background": self.routine_background.model_dump(mode="json")}
        week_diary = (
            regroup_scoped_week_diary(
                materials.get("week_diary"),
                include_source_kind=self.snapshot_compiler.value in SOURCE_KIND_DIARY_COMPILER_VERSIONS,
            )
            if self.snapshot_compiler.value in SCOPED_DIARY_COMPILER_VERSIONS
            else _regroup_week_diary(materials.get("week_diary"))
        )
        if week_diary:
            materials = {**materials, "week_diary": week_diary}
        elif "week_diary" in materials:
            materials = {
                key: item for key, item in materials.items() if key != "week_diary"
            }
        elapsed = _rendered_since_he_last_spoke(materials, self.logical_time)
        if elapsed is not None:
            materials = {**materials, "since_he_last_spoke": elapsed}
        folded = _regroup_folded_dialogue(materials.get("folded_dialogue"))
        if folded:
            materials = {**materials, "folded_dialogue": folded}
        elif "folded_dialogue" in materials:
            materials = {
                key: item for key, item in materials.items() if key != "folded_dialogue"
            }
        retention = _rendered_inner_retention(materials, self.logical_time)
        if retention is not None:
            materials = {**materials, INNER_RETENTION_MATERIAL_KEY: retention}
        transcript = _rendered_conversation(materials, self.logical_time)
        if transcript:
            materials = {**materials, "conversation": transcript}
        with chat_disclosure_ledger_scope(
            lookup_chat_disclosure_ledger(world_id=self.world_id, cursor=self.cursor)
        ):
            lived = _rendered_lived_moment(
                materials, self.logical_time, actor_ref=self.actor_ref
            )
        if lived:
            materials = {**materials, LIVED_MOMENT_MATERIAL_KEY: lived}
        compact_appraisals = compact_appraisals_for_model_view(
            materials.get("appraisals"),
            logical_time=self.logical_time,
        )
        if compact_appraisals is not materials.get("appraisals"):
            materials = {**materials, "appraisals": compact_appraisals}
        compact_affect = compact_affect_for_model_view(materials.get("affect"))
        if compact_affect is not materials.get("affect"):
            materials = {**materials, "affect": compact_affect}
        faculties: dict[str, object] = {}
        for facet in self.facet_views:
            raw_keys = facet.content.get("material_keys")
            keys = (
                [key for key in raw_keys if isinstance(key, str) and key in materials]
                if isinstance(raw_keys, list)
                else []
            )
            faculties[facet.name] = {
                "availability": (
                    "available"
                    if facet.availability == "available" and bool(keys)
                    else "unavailable"
                ),
                "material_keys": keys,
            }
        cursor = self.cursor.model_dump(mode="json") if self.cursor else {}
        if self.logical_time is not None:
            cursor["logical_time"] = self.logical_time.isoformat()
        return {
            "contract": self.contract,
            "authority": "derived_from_verified_context",
            "availability": self.availability,
            "snapshot_id": self.snapshot_id,
            "snapshot_hash": self.snapshot_hash,
            "world_id": self.world_id,
            "actor_ref": self.actor_ref,
            "cursor": cursor,
            "materials": materials,
            "faculties": faculties,
            "source_refs": [ref for ref in self.source_refs if ref in visible],
            "source_inventory": [
                item.model_view() for item in self.source_inventory if item.source_ref in visible
                and (include_lifecycle_states or item.scope != "activity_lifecycle_states")
            ],
            "viewer_scope": self.viewer_scope.model_view(),
            "privacy_scope": self.privacy_scope.model_view(),
            "capability_scope": self.capability_scope.model_view(),
            "context_compiler": self.context_compiler.model_view(),
            "snapshot_compiler": self.snapshot_compiler.model_view(),
            "truncation": self.truncation.model_view(),
        }
class _InstantPrivateSelf(FrozenModel):
    contract: Literal["instant-private-self.1"] = "instant-private-self.1"
    summary: str = Field(min_length=1, max_length=1_024)
    attended_source_refs: tuple[str, ...] = Field(default=(), max_length=32)
    @field_validator("summary")
    @classmethod
    def summary_has_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("instant private self summary cannot be blank")
        return value
    @field_validator("attended_source_refs")
    @classmethod
    def attention_is_unique(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(value) != len(set(value)):
            raise ValueError("instant private self attention refs must be unique")
        return value
class _PrivateSelfLineage(FrozenModel):
    contract: Literal["private-self-lineage.1"] = "private-self-lineage.1"
    relation: Literal["single_pass", "selective_recall"]
    initial_private_self: _InstantPrivateSelf
    initial_snapshot_id: str = Field(min_length=1, max_length=128)
    initial_snapshot_hash: str = Field(min_length=64, max_length=64)
    initial_author_lineage: _InteriorAuthorLineage | None = None
    recall_query: str | None = Field(default=None, min_length=1, max_length=1_024)
    final_private_self: _InstantPrivateSelf
    final_snapshot_id: str = Field(min_length=1, max_length=128)
    final_snapshot_hash: str = Field(min_length=64, max_length=64)
    final_author_lineage: _InteriorAuthorLineage | None = None
    final_parent_model_call_id: str | None = Field(
        default=None,
        min_length=1,
        max_length=512,
    )
    @model_validator(mode="after")
    def states_and_parent_match_relation(self) -> "_PrivateSelfLineage":
        if self.relation == "single_pass":
            if any(
                (
                    self.recall_query is not None,
                    self.final_parent_model_call_id is not None,
                    self.initial_private_self != self.final_private_self,
                    self.initial_snapshot_id != self.final_snapshot_id,
                    self.initial_snapshot_hash != self.final_snapshot_hash,
                    self.initial_author_lineage != self.final_author_lineage,
                )
            ):
                raise ValueError("single-pass private self has an invalid lineage")
            return self
        if self.recall_query is None:
            raise ValueError("selective-Recall private self requires its query")
        initial_author = self.initial_author_lineage
        final_author = self.final_author_lineage
        expected_parent = initial_author.model_call_id if initial_author is not None else None
        if self.final_parent_model_call_id != expected_parent:
            raise ValueError("post-Recall private self has an invalid parent")
        if initial_author is not None and final_author is not None:
            if (
                initial_author.model_id != final_author.model_id
                or initial_author.model_version != final_author.model_version
                or initial_author.model_call_id == final_author.model_call_id
            ):
                raise ValueError("selective Recall changed or reused its character author")
        return self
class InnerTransition(FrozenModel):
    contract: Literal["character-inner-transition.1"] = "character-inner-transition.1"
    inner_turn_id: str = Field(min_length=1, max_length=128)
    stimulus_ref: str = Field(min_length=1, max_length=512)
    actor_ref: str = Field(min_length=1, max_length=256)
    cursor: ProjectionCursor
    snapshot_id: str | None = Field(default=None, min_length=1, max_length=128)
    snapshot_hash: str | None = Field(default=None, min_length=64, max_length=64)
    status: Literal["transitioned", "model_no_change", "technical_failure"]
    summary: str | None = Field(default=None, min_length=1, max_length=1_024)
    attended_source_refs: tuple[str, ...] = Field(default=(), max_length=32)
    instant_private_self: _InstantPrivateSelf | None = None
    private_self_lineage: _PrivateSelfLineage | None = None
    proposal_refs: tuple[str, ...] = Field(default=(), max_length=32)
    author_lineage: _InteriorAuthorLineage | None = None
    presented_prefetch_traces: tuple[PrefetchPresentationAudit, ...] = Field(
        default=(), max_length=4
    )
    failure_code: str | None = Field(default=None, min_length=1, max_length=128)
    @model_validator(mode="after")
    def terminal_shape_matches_status(self) -> "InnerTransition":
        if self.status == "technical_failure":
            if (
                self.failure_code is None
                or self.summary is not None
                or self.instant_private_self is not None
                or self.private_self_lineage is not None
                or self.proposal_refs
                or self.author_lineage is not None
                or self.presented_prefetch_traces
            ):
                raise ValueError("technical inner transition has an invalid terminal shape")
        elif any(
            (
                self.failure_code is not None,
                self.summary is None,
                self.snapshot_id is None,
                self.snapshot_hash is None,
                self.instant_private_self is None,
                self.private_self_lineage is None,
                self.author_lineage is None,
            )
        ):
            raise ValueError("model inner transition lacks its authored lineage")
        elif (
            self.instant_private_self.summary != self.summary
            or self.instant_private_self.attended_source_refs != self.attended_source_refs
        ):
            raise ValueError("instant private self is not bound to the transition")
        if self.private_self_lineage is not None and (
            self.instant_private_self != self.private_self_lineage.final_private_self
            or self.author_lineage != self.private_self_lineage.final_author_lineage
            or self.snapshot_id != self.private_self_lineage.final_snapshot_id
            or self.snapshot_hash != self.private_self_lineage.final_snapshot_hash
        ):
            raise ValueError("private-self lineage is not bound to the transition")
        if len(self.attended_source_refs) != len(set(self.attended_source_refs)):
            raise ValueError("inner transition attention refs must be unique")
        return self
class InnerDecision(FrozenModel):
    contract: Literal["character-inner-decision.1"] = "character-inner-decision.1"
    inner_turn_id: str = Field(min_length=1, max_length=128)
    opportunity_ref: str = Field(min_length=1, max_length=512)
    actor_ref: str = Field(min_length=1, max_length=256)
    cursor: ProjectionCursor
    snapshot_id: str | None = Field(default=None, min_length=1, max_length=128)
    snapshot_hash: str | None = Field(default=None, min_length=64, max_length=64)
    status: Literal["decided", "model_silent", "technical_failure"]
    summary: str | None = Field(default=None, min_length=1, max_length=1_024)
    attended_source_refs: tuple[str, ...] = Field(default=(), max_length=32)
    instant_private_self: _InstantPrivateSelf | None = None
    private_self_lineage: _PrivateSelfLineage | None = None
    decision: dict[str, Any] | None = None
    proposal_refs: tuple[str, ...] = Field(default=(), max_length=32)
    author_lineage: _InteriorAuthorLineage | None = None
    presented_prefetch_traces: tuple[PrefetchPresentationAudit, ...] = Field(
        default=(), max_length=4
    )
    failure_code: str | None = Field(default=None, min_length=1, max_length=128)
    @model_validator(mode="after")
    def terminal_shape_matches_status(self) -> "InnerDecision":
        if self.status == "technical_failure":
            if any(
                (
                    self.failure_code is None,
                    self.summary is not None,
                    self.instant_private_self is not None,
                    self.private_self_lineage is not None,
                    self.decision is not None,
                    bool(self.proposal_refs),
                    self.author_lineage is not None,
                    bool(self.presented_prefetch_traces),
                )
            ):
                raise ValueError("technical inner decision has an invalid terminal shape")
        elif self.status == "model_silent":
            if self.failure_code is not None or self.summary is None or self.decision is not None:
                raise ValueError("model silence has an invalid terminal shape")
        elif self.failure_code is not None or self.summary is None or self.decision is None:
            raise ValueError("character decision has an invalid terminal shape")
        if self.status != "technical_failure":
            if any(
                (
                    self.snapshot_id is None,
                    self.snapshot_hash is None,
                    self.instant_private_self is None,
                    self.private_self_lineage is None,
                    self.author_lineage is None,
                )
            ):
                raise ValueError("model inner decision lacks its authored lineage")
            if (
                self.instant_private_self.summary != self.summary
                or self.instant_private_self.attended_source_refs != self.attended_source_refs
            ):
                raise ValueError("instant private self is not bound to the decision")
        if self.private_self_lineage is not None and (
            self.instant_private_self != self.private_self_lineage.final_private_self
            or self.author_lineage != self.private_self_lineage.final_author_lineage
            or self.snapshot_id != self.private_self_lineage.final_snapshot_id
            or self.snapshot_hash != self.private_self_lineage.final_snapshot_hash
        ):
            raise ValueError("private-self lineage is not bound to the decision")
        if len(self.attended_source_refs) != len(set(self.attended_source_refs)):
            raise ValueError("inner decision attention refs must be unique")
        return self
__all__ = [
    "COMPILE_TIME_SOURCELESS_ALLOWLIST",
    "INNER_RETENTION_MATERIAL_KEY",
    "LIVED_MOMENT_MATERIAL_KEY",
    "POST_REDACTION_ONLY_KEYS",
    "compile_time_material_is_source_bound",
    "assert_compile_time_materials_are_source_bound",
    "InteriorAffectTransition",
    "InteriorAffectNewComponentTarget",
    "InteriorAffectExistingComponentTarget",
    "InteriorAffectOpenTransition",
    "InteriorAffectUpdateTransition",
    "InteriorAffectResolveTransition",
    "InteriorAffectSupersedeTransition",
    "InteriorStimulus",
    "InteriorOpportunity",
    "InnerLifeSnapshot",
    "InnerTransition",
    "InnerDecision",
]
