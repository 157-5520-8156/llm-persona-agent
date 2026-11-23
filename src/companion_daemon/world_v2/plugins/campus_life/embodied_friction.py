"""General Embodied Attention & Physical Friction Projector (`plugins/campus_life/embodied_friction.py`).

Projects objective physical constraints from ALL active World V2 states (scheduled class,
library/quiet study, social company, commuting/chores, late-night sleep window, and live
shareable photo candidates) WITHOUT prescribing character speech or hardcoded scripts.
"""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
import re
from zoneinfo import ZoneInfo

from ...affect_decay_runtime import (
    _INCOMPLETE_SLEEP_STATUSES,
    _SLEEP_ACTIVITY_KINDS,
    _SLEEP_NEGATION_MARKERS,
    _is_conflict_distress_event,
    _unwrap_life_content_prose,
)
from ..bus import _instant, _is_live, _material_entries

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_NEGATIVE_SOMATIC_AFFECT_DIMS: frozenset[str] = frozenset(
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
_POSITIVE_SOMATIC_AFFECT_DIMS: frozenset[str] = frozenset(
    {"warmth", "joy", "relief", "curiosity"}
)

_STRUCTURED_CLASS_TOKENS: frozenset[str] = frozenset(
    {"class", "course", "lecture", "classroom", "seminar", "lesson"}
)
_STRUCTURED_QUIET_STUDY_TOKENS: frozenset[str] = frozenset(
    {"library", "study", "exam", "reading_room", "meeting", "quiet_study"}
)
_STRUCTURED_BUSY_HANDS_TOKENS: frozenset[str] = frozenset(
    {"commute", "transit", "shower", "bath", "laundry", "errand", "chore", "chores", "shopping", "queue"}
)
_QUIET_STUDY_MARKERS = ("图书馆", "自习", "考试", "考场", "阅览室", "研讨", "听讲座", "讲座", "开会", "例会")
_CLASS_MARKERS = ("上课", "听课", "教室", "概论", "写作课", "必修", "选修", "专业课", "思政", "英语课", "文学史")
_TRANSIT_BUSY_MARKERS = ("洗澡", "洗漱", "赶路", "骑车", "坐地铁", "排队", "打饭", "取快递", "买菜", "洗衣服")


def _structured_tokens(raw: str) -> set[str]:
    cleaned = raw.strip().lower()
    if not cleaned:
        return set()
    return {tok for tok in re.split(r"[.\-:/\s]+", cleaned) if tok}


@dataclass(frozen=True, slots=True)
class EmbodiedFrictionSnapshot:
    mode: str = "free"  # in_class | quiet_study | with_company | busy_hands | late_night | free
    voice_inconvenient: bool = False
    voice_friction_note: str | None = None
    occupied_clause: str | None = None
    remaining_minutes: int | None = None
    ends_hhmm: str | None = None
    shareable_photo_hints: tuple[str, ...] = ()


def extract_live_shareable_photo_hints(
    moments_i_can_share: object,
    *,
    max_items: int = 2,
) -> tuple[str, ...]:
    """Extract concise summaries of genuinely available live photo candidates."""
    if not isinstance(moments_i_can_share, Mapping):
        return ()
    raw_items = moments_i_can_share.get("items")
    if not isinstance(raw_items, list) or not raw_items:
        return ()
    hints: list[str] = []
    for item in raw_items:
        if not isinstance(item, Mapping):
            continue
        hold = str(item.get("hold_reason") or "").strip().lower()
        if hold in {"expired", "skipped", "already_shared", "withheld"}:
            continue
        if item.get("photo_in_hand") is False and hold:
            continue
        desc = str(
            item.get("caption")
            or item.get("what_happened")
            or item.get("scene_summary")
            or item.get("summary")
            or ""
        ).strip()
        if not desc:
            continue
        desc = desc.replace("\n", " ").rstrip("。；; ")[:32]
        ref = str(item.get("source_ref") or item.get("candidate_id") or "").strip()
        if desc and desc not in hints:
            hints.append(f"{desc}" if not ref else f"{desc}[{ref[:24]}]" if len(ref) <= 24 else desc)
        if len(hints) >= max_items:
            break
    return tuple(hints)


def project_embodied_friction(
    *,
    logical_time: datetime | None,
    world_planning: object = None,
    current_activities: object = None,
    situation: object = None,
    moments_i_can_share: object = None,
    inner_moment_text: str = "",
) -> EmbodiedFrictionSnapshot:
    """Derive objective physical friction from live schedule, active activities, time, and media."""
    photo_hints = extract_live_shareable_photo_hints(moments_i_can_share)

    # 1. Check active scheduled class/course slot in world_planning
    if logical_time is not None and isinstance(world_planning, list):
        local_now = logical_time.astimezone(_SHANGHAI)
        today = local_now.date()
        for entry in world_planning:
            if not isinstance(entry, Mapping):
                continue
            wp = entry.get("world_planning") if isinstance(entry.get("world_planning"), Mapping) else entry
            upcoming = wp.get("upcoming") if isinstance(wp, Mapping) else None
            if not isinstance(upcoming, list):
                continue
            for inst in upcoming:
                if not isinstance(inst, Mapping) or inst.get("status") != "scheduled":
                    continue
                starts_at = _instant(inst.get("starts_at"))
                ends_at = _instant(inst.get("ends_at"))
                title = str(inst.get("title") or "").strip()
                if starts_at is None or ends_at is None or not title:
                    continue
                if starts_at.astimezone(_SHANGHAI).date() != today and ends_at.astimezone(_SHANGHAI).date() != today:
                    continue
                if starts_at <= logical_time <= ends_at:
                    rem_min = max(1, int(round((ends_at - logical_time).total_seconds() / 60.0)))
                    ends_hhmm = ends_at.astimezone(_SHANGHAI).strftime("%H:%M")
                    return EmbodiedFrictionSnapshot(
                        mode="in_class",
                        voice_inconvenient=True,
                        voice_friction_note=f"此刻正上课暂不便发长语音（距{ends_hhmm}下课还剩约{rem_min}分钟）",
                        occupied_clause=(
                            f"物理现场约束：正在教室上《{title[:24]}》（距{ends_hhmm}下课还剩约{rem_min}分钟），"
                            "现场不便开麦语音或长时间看手机"
                        ),
                        remaining_minutes=rem_min,
                        ends_hhmm=ends_hhmm,
                        shareable_photo_hints=photo_hints,
                    )

    # 2. Fallback detection if lived_moment already carries active class tag (e.g. unit fixtures)
    if (
        "正在进行，此刻在教室听课" in inner_moment_text
        or "正在教室上《" in inner_moment_text
        or "正在进行，此刻在现场不方便长时间连打或发长语音" in inner_moment_text
    ):
        return EmbodiedFrictionSnapshot(
            mode="in_class",
            voice_inconvenient=True,
            voice_friction_note="此刻正上课暂不便发长语音",
            occupied_clause=None,
            shareable_photo_hints=photo_hints,
        )

    # 3. Inspect live current_activities (prefer structured activity_kind / location_ref / participant_refs first)
    if isinstance(current_activities, list):
        for entry in current_activities:
            if not isinstance(entry, Mapping):
                continue
            act_kind = str(entry.get("activity_kind") or "").lower()
            loc_ref = str(entry.get("location_ref") or "").lower()
            participants = [
                str(p).strip()
                for p in (entry.get("participant_refs") or ())
                if isinstance(p, str)
                and p.strip()
                and not p.strip().startswith(("agent:", "companion:"))
            ]
            struct_tokens = _structured_tokens(act_kind) | _structured_tokens(loc_ref)
            if struct_tokens & _STRUCTURED_CLASS_TOKENS:
                return EmbodiedFrictionSnapshot(
                    mode="in_class",
                    voice_inconvenient=True,
                    voice_friction_note="正在上课现场，不便开麦语音",
                    occupied_clause="物理现场约束：正在上课现场，现场不便开麦语音或长时间看手机",
                    shareable_photo_hints=photo_hints,
                )
            if struct_tokens & _STRUCTURED_QUIET_STUDY_TOKENS:
                return EmbodiedFrictionSnapshot(
                    mode="quiet_study",
                    voice_inconvenient=True,
                    voice_friction_note="身处安静场域（自习/图书馆/会议），不便开麦语音",
                    occupied_clause="物理现场约束：身处安静场域，现场不便开麦语音",
                    shareable_photo_hints=photo_hints,
                )
            if participants:
                return EmbodiedFrictionSnapshot(
                    mode="with_company",
                    voice_inconvenient=True,
                    voice_friction_note="身边正和同行的人在一起，现场不便开麦语音",
                    occupied_clause="物理现场约束：正和身边人同行相处，现场不便开麦语音或长时间低头看手机",
                    shareable_photo_hints=photo_hints,
                )
            if struct_tokens & _STRUCTURED_BUSY_HANDS_TOKENS:
                return EmbodiedFrictionSnapshot(
                    mode="busy_hands",
                    voice_inconvenient=False,
                    occupied_clause="物理现场约束：手头正在走动或处理杂务，看手机的空隙较碎",
                    shareable_photo_hints=photo_hints,
                )
            intent = entry.get("accepted_intention")
            if isinstance(intent, Mapping):
                intent = intent.get("text") or intent.get("summary")
            act_label = str(intent or "").strip()
            if not act_label:
                continue
            if any(m in act_label for m in _CLASS_MARKERS):
                return EmbodiedFrictionSnapshot(
                    mode="in_class",
                    voice_inconvenient=True,
                    voice_friction_note="正在上课现场，不便开麦语音",
                    occupied_clause="物理现场约束：正在上课现场，现场不便开麦语音或长时间看手机",
                    shareable_photo_hints=photo_hints,
                )
            if any(m in act_label for m in _QUIET_STUDY_MARKERS):
                return EmbodiedFrictionSnapshot(
                    mode="quiet_study",
                    voice_inconvenient=True,
                    voice_friction_note="身处安静场域（自习/图书馆/会议），不便开麦语音",
                    occupied_clause="物理现场约束：身处安静场域，现场不便开麦语音",
                    shareable_photo_hints=photo_hints,
                )
            if any(m in act_label for m in _TRANSIT_BUSY_MARKERS):
                return EmbodiedFrictionSnapshot(
                    mode="busy_hands",
                    voice_inconvenient=False,
                    occupied_clause="物理现场约束：手头正在走动或处理杂务，看手机的空隙较碎",
                    shareable_photo_hints=photo_hints,
                )

    # 4. Late-night dorm quiet / low-energy check (23:30 - 06:30 Shanghai time)
    if logical_time is not None:
        local_now = logical_time.astimezone(_SHANGHAI)
        hm = local_now.hour * 60 + local_now.minute
        if hm >= 23 * 60 + 30 or hm < 6 * 60 + 30:
            return EmbodiedFrictionSnapshot(
                mode="late_night",
                voice_inconvenient=True,
                voice_friction_note="深夜休息时段，现场不便大声发语音",
                occupied_clause=None,
                shareable_photo_hints=photo_hints,
            )

    return EmbodiedFrictionSnapshot(
        mode="free",
        voice_inconvenient=False,
        shareable_photo_hints=photo_hints,
    )


@dataclass(frozen=True, slots=True)
class SomaticRhythmSnapshot:
    sleep_note: str | None = None
    cumulative_load_note: str | None = None
    circadian_week_note: str | None = None
    rendered_clause: str | None = None


def _extract_row_prose(row: Mapping[str, object]) -> str:
    raw = str(
        row.get("response_text")
        or row.get("what_happened")
        or row.get("outcome_summary")
        or row.get("summary")
        or row.get("text")
        or row.get("title")
        or ""
    ).strip()
    if not raw and isinstance(row.get("content"), Mapping):
        content = row["content"]
        wc = content.get("world_consequence")
        if isinstance(wc, Mapping):
            env = wc.get("environment")
            if isinstance(env, Mapping) and isinstance(env.get("text"), str):
                raw = env["text"].strip()
            elif isinstance(wc.get("environment_text"), str):
                raw = wc["environment_text"].strip()
        if not raw:
            raw = str(content.get("text") or "").strip()
    return _unwrap_life_content_prose(raw) if raw else ""


def _sequence_rows(raw: object, slice_name: str) -> list[object]:
    if raw is None:
        return []
    if isinstance(raw, Mapping):
        return _material_entries({slice_name: raw}, slice_name)
    if isinstance(raw, Sequence) and not isinstance(raw, (str, bytes)):
        return list(raw)
    return []


def project_somatic_rhythm_texture(
    *,
    logical_time: datetime | None,
    recently_ended_activities: object = None,
    recent_self_experiences: object = None,
    affect: object = None,
    local_timezone: str = "Asia/Shanghai",
) -> SomaticRhythmSnapshot:
    """Pure read-only bidirectional 48-72h somatic/energy/rhythm projector.

    Zero new ledger state and zero dual-track PAD. Projects deterministically from
    existing committed activities, experiences, active affect, and local Shanghai
    clock time. Designed strictly for the volatile `current_inner_moment` tail so
    ordinary daytime turns emit nothing and the static KV prefix stays untouched.
    """
    if logical_time is None:
        return SomaticRhythmSnapshot()

    latest_good_sleep_end: datetime | None = None
    disturbed_sleep_recent = False
    distress_count_72h = 0
    settled_calm_count_72h = 0

    def _inspect_rows(rows: Sequence[object]) -> None:
        nonlocal latest_good_sleep_end, disturbed_sleep_recent, distress_count_72h, settled_calm_count_72h
        for row in rows:
            if not isinstance(row, Mapping):
                continue
            if row.get("privacy_class") == "withhold":
                continue
            if row.get("epistemic_status") == "intended_not_completed":
                continue
            occ_at = _instant(
                row.get("ended_at")
                or row.get("settled_at")
                or row.get("occurred_to")
                or row.get("completed_at")
                or row.get("occurred_at")
                or row.get("occurred_from")
            )
            if occ_at is None or occ_at > logical_time:
                continue
            age_hours = (logical_time - occ_at).total_seconds() / 3600.0
            if age_hours > 72.0:
                continue
            act_kind = str(
                row.get("activity_kind")
                or row.get("occurrence_kind")
                or row.get("kind")
                or ""
            ).strip()
            kind_tokens = _structured_tokens(act_kind)
            status_low = str(row.get("status") or "").strip().lower()
            prose = _extract_row_prose(row)
            has_sleep_negation = bool(
                prose and any(marker in prose for marker in _SLEEP_NEGATION_MARKERS)
            )
            is_sleep_kind = bool(kind_tokens & _SLEEP_ACTIVITY_KINDS) or act_kind.lower().startswith("sleep")
            if age_hours <= 36.0 and (
                has_sleep_negation
                or (is_sleep_kind and status_low in _INCOMPLETE_SLEEP_STATUSES)
            ):
                disturbed_sleep_recent = True
            if (
                age_hours <= 48.0
                and is_sleep_kind
                and status_low not in _INCOMPLETE_SLEEP_STATUSES
                and not has_sleep_negation
            ):
                if latest_good_sleep_end is None or occ_at > latest_good_sleep_end:
                    latest_good_sleep_end = occ_at
                continue
            if _is_conflict_distress_event(activity_kind=act_kind, text=prose):
                distress_count_72h += 1
            elif not has_sleep_negation and (prose or act_kind):
                settled_calm_count_72h += 1

    _inspect_rows(_sequence_rows(recently_ended_activities, "activities"))
    _inspect_rows(_sequence_rows(recent_self_experiences, "experiences"))

    sleep_note: str | None = None
    if disturbed_sleep_recent:
        sleep_note = "近两日睡眠欠佳或熬夜，精力偏薄"
    elif latest_good_sleep_end is not None:
        awake_hours = int((logical_time - latest_good_sleep_end).total_seconds() // 3600)
        if awake_hours >= 16:
            sleep_note = f"已连续清醒约{awake_hours}小时，身体略显疲倦"

    neg_peak = 0
    neg_elevated_dims: set[str] = set()
    neg_max_age_hours = 0.0
    pos_peak = 0
    pos_elevated_dims: set[str] = set()
    for episode in _sequence_rows(affect, "affect"):
        if not isinstance(episode, Mapping) or not _is_live(episode):
            continue
        ep_opened = _instant(episode.get("opened_at"))
        components = episode.get("components")
        if not isinstance(components, list):
            continue
        for comp in components:
            if not isinstance(comp, Mapping):
                continue
            dim = str(comp.get("dimension") or "").strip().lower()
            val = comp.get("intensity_bp")
            if not isinstance(val, int) or isinstance(val, bool):
                continue
            comp_opened = _instant(comp.get("opened_at")) or ep_opened
            comp_age_h = (
                max(0.0, (logical_time - comp_opened).total_seconds() / 3600.0)
                if comp_opened is not None
                else 0.0
            )
            if dim in _NEGATIVE_SOMATIC_AFFECT_DIMS:
                neg_peak = max(neg_peak, val)
                if val >= 2_500:
                    neg_elevated_dims.add(dim)
                    neg_max_age_hours = max(neg_max_age_hours, comp_age_h)
            elif dim in _POSITIVE_SOMATIC_AFFECT_DIMS:
                pos_peak = max(pos_peak, val)
                if val >= 2_500:
                    pos_elevated_dims.add(dim)

    cumulative_load_note: str | None = None
    if (
        distress_count_72h >= 2
        or (distress_count_72h >= 1 and neg_peak >= 3_500)
        or (neg_peak >= 4_200 and (neg_max_age_hours >= 18.0 or len(neg_elevated_dims) >= 2))
    ):
        if neg_peak >= 6_000 or distress_count_72h >= 3:
            cumulative_load_note = "连着两三天消耗和压力都没散透，整个人底色偏累"
        else:
            cumulative_load_note = "近两三天积着几桩烦心消耗，心神底色略沉"
    elif (
        distress_count_72h == 0
        and neg_peak < 2_500
        and not disturbed_sleep_recent
        and (
            (pos_peak >= 3_500 and (len(pos_elevated_dims) >= 2 or settled_calm_count_72h >= 2))
            or pos_peak >= 4_500
            or (settled_calm_count_72h >= 3 and latest_good_sleep_end is not None)
        )
    ):
        if pos_peak >= 5_000:
            cumulative_load_note = "这两天过得顺手歇得也够，整个人精力充沛松快"
        else:
            cumulative_load_note = "这两天节奏挺顺，眼下状态松弛有余力"

    zone = ZoneInfo(local_timezone) if local_timezone else _SHANGHAI
    local_now = logical_time.astimezone(zone)
    wd = local_now.weekday()
    hour = local_now.hour
    minute = local_now.minute
    circadian_week_note: str | None = None
    if hour >= 23 or hour < 4:
        circadian_week_note = "深夜时段，思绪容易放大、防备心比白天轻些"
    elif hour < 8 or (hour == 8 and minute < 30):
        circadian_week_note = "清晨刚醒不久，人还有点迷糊慢热"
    elif wd == 4 and 17 <= hour < 23:
        circadian_week_note = "周五傍晚到晚间，一周紧绷感松下来些"
    elif wd == 6 and 20 <= hour < 23:
        circadian_week_note = "周日晚间，隐约带点明天又要开工上课的收心感"

    notes = [
        note
        for note in (sleep_note, cumulative_load_note, circadian_week_note)
        if note
    ][:2]
    rendered = ("此刻身心底色：" + "；".join(notes)) if notes else None
    return SomaticRhythmSnapshot(
        sleep_note=sleep_note,
        cumulative_load_note=cumulative_load_note,
        circadian_week_note=circadian_week_note,
        rendered_clause=rendered,
    )


__all__ = [
    "EmbodiedFrictionSnapshot",
    "SomaticRhythmSnapshot",
    "extract_live_shareable_photo_hints",
    "project_embodied_friction",
    "project_somatic_rhythm_texture",
]
