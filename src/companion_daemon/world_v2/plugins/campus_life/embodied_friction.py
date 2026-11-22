"""General Embodied Attention & Physical Friction Projector (`plugins/campus_life/embodied_friction.py`).

Projects objective physical constraints from ALL active World V2 states (scheduled class,
library/quiet study, social company, commuting/chores, late-night sleep window, and live
shareable photo candidates) WITHOUT prescribing character speech or hardcoded scripts.
"""
from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
import re
from zoneinfo import ZoneInfo

from ..bus import _instant

_SHANGHAI = ZoneInfo("Asia/Shanghai")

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


__all__ = [
    "EmbodiedFrictionSnapshot",
    "extract_live_shareable_photo_hints",
    "project_embodied_friction",
]
