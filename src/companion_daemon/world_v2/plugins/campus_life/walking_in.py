from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
import hashlib
import re
from zoneinfo import ZoneInfo

from ..affect_relationship.walking_in import (
    _AFFECT_CN_LABELS,
    _felt_affect_experiential_gloss,
    _walking_in_relational_tension,
)
from ..bus import _elapsed_phrase, _instant, _is_live, _material_entries
from ..fate_world.walking_in import _to_first_person_self_reference
from ..memory_atlas.disclosure_ledger import (
    _clip_narrative_clause,
    _extract_concrete_story_anchors,
    _extract_unshared_npc_updates,
    _is_unshared_in_companion_dialogue,
    _lookup_disclosed_claim,
    _recent_novelty_ratio,
)

_ROUTINE_SLOT_VARIANTS: dict[tuple[bool, bool, str], tuple[str, ...]] = {
    (False, False, "morning"): (
        "早晨起床洗漱、买早点或准备出门前的宿舍起居时段",
        "清晨收拾桌面、看看今日安排或缓一缓准备出门",
    ),
    (False, True, "morning"): (
        "周末早晨不赶早八，多在宿舍慢慢清醒洗漱或窝着看手机",
        "周末早上懒散起床收拾、在阳台或桌前慢节奏开个头",
    ),
    (False, False, "forenoon"): (
        "上午没赶满课时的自习/图书馆翻书时段，常在宿舍、教学楼或图书馆间走动",
        "上午日常读书、整理课程材料或在住处顺手理点杂务",
    ),
    (False, True, "forenoon"): (
        "周末上午自由支配时段，多半慢悠悠翻几页书、收拾东西或出门逛逛",
        "周末上午在宿舍整理摄影底片、看点闲书或出门透透气",
    ),
    (False, False, "midday"): (
        "午饭与午间歇息时段（去食堂吃口热饭，或买回来回寝歇会儿）",
        "中午吃饭加午休空档，刚填饱肚子或正想找个地方缓神小憩",
    ),
    (False, True, "midday"): (
        "周末午饭与午间慢歇时段（睡足或逛完后吃顿午饭歇着）",
        "周末中午慢节奏吃饭、回宿舍歇脚或懒懒窝着午休",
    ),
    (False, False, "afternoon"): (
        "下午课余自由时段（在图书馆自习、理课程笔记或社团/琐事穿插）",
        "下午日常时段，手头零碎安排或个人学习、摄影/文学社杂事之间",
    ),
    (False, True, "afternoon"): (
        "周末下午个人时间（常去图书馆、校园角落散步拍照或回宿舍理材料）",
        "周末午后闲暇时段，看书写点东西、出门取个快递或和自己待着",
    ),
    (False, False, "evening"): (
        "傍晚饭点与暮色转换时段（走去食堂吃饭、校园步道吹吹晚风或回寝放东西）",
        "傍晚刚收住白天节奏的饭点前后，准备吃晚饭或刚从楼里出来回宿舍",
    ),
    (False, True, "evening"): (
        "周末傍晚饭点与晚风时段（去食堂或校门口吃顿晚饭、顺便散步回来）",
        "周末傍晚外头走动回来或正寻思晚饭吃什么",
    ),
    (False, False, "night"): (
        "晚间回寝后的个人起居时段（洗漱、台灯下看书理照片或窝着刷手机听歌）",
        "晚上宿舍亮灯后的私人时光，理理明天要用的东西、看看剧或发会儿呆",
    ),
    (False, True, "night"): (
        "周末晚间放松时段（在宿舍桌前或床头慢悠悠听歌看视频、看闲书）",
        "周末晚上闲适自处的时间，不怎么赶截止日期，随手刷刷动态或整理照片",
    ),
    (True, False, "morning"): (
        "家里早晨起床吃早点、下楼前帮衬看看门面的清早起居时段",
        "嘉兴家里清晨慢慢起床、喝口热汤水收拾一下准备这一天",
    ),
    (True, True, "morning"): (
        "周末在嘉兴家里睡到自然醒前后、慢悠悠洗漱吃早点的早晨",
        "周末家里不紧不慢的清早，听见楼下街巷动静慢慢醒神",
    ),
    (True, False, "forenoon"): (
        "上午在家里看书或去自家书店顺手理书上架的平常时段",
        "上午多半在自家书店转转帮点手，或坐桌前看自己的书",
    ),
    (True, True, "forenoon"): (
        "周末上午在家里或自家书店帮忙招呼、歇下来翻书的时段",
        "周末上午书店刚开门前后，随手理几摞旧书或在家喝茶看书",
    ),
    (True, False, "midday"): (
        "家里午饭与午休转换时段（在家里或书店后屋吃过午饭歇一阵）",
        "中午和爸妈一道吃饭、饭后回房歇午觉或躲开午后犯困的工夫",
    ),
    (True, True, "midday"): (
        "周末家里午饭后清闲歇息的午后开头",
        "周末中午在家慢悠悠吃完饭、回屋歇神或顺手翻会儿手机",
    ),
    (True, False, "afternoon"): (
        "下午个人看书、理照片或在书店搭把手的半日空闲时段",
        "下午光影安安静静的那一阵，不是看自己的书就是写点随笔杂感",
    ),
    (True, True, "afternoon"): (
        "周末下午嘉兴家里慢节奏个人时段（出门走走或待在安静房间看书）",
        "周末下午自个儿待着，整理胶片照片或帮着看会儿书店",
    ),
    (True, False, "evening"): (
        "傍晚收铺前后、在家里准备吃晚饭的日常转换时段",
        "天黑前后晚饭点，收收白天手头零碎事回家里饭桌",
    ),
    (True, True, "evening"): (
        "周末傍晚家里吃晚饭、饭后在家歇着聊几句家常的时段",
        "周末傍晚家里亮起饭桌灯，吃完饭洗碗散散步",
    ),
    (True, False, "night"): (
        "晚上待在自己房间看书、理东西或睡前清闲时段",
        "夜晚关好门窗自个儿待在房间里，听歌写日记或随手刷动态",
    ),
    (True, True, "night"): (
        "周末晚上在房间台灯下安安静静待着的个人时间",
        "周末夜里没什么急事，窝在房间看片或理理近来的照片",
    ),
}


def _routine_slot_baseline_clause(
    logical_time: datetime,
    *,
    biographical_context: object = None,
) -> str | None:
    """Project a non-prescriptive time/weekday/residence routine baseline at zero LLM cost."""
    local_dt = logical_time.astimezone(ZoneInfo("Asia/Shanghai"))
    hour = local_dt.hour
    is_weekend = local_dt.weekday() in (5, 6)
    bio = (
        next((item for item in biographical_context if isinstance(item, Mapping)), None)
        if isinstance(biographical_context, list)
        else biographical_context
        if isinstance(biographical_context, Mapping)
        else None
    )
    in_jiaxing = False
    if isinstance(bio, Mapping):
        raw_tags = bio.get("current_residence_context_tags")
        if isinstance(raw_tags, list):
            in_jiaxing = any(
                isinstance(t, str) and t.strip() == "residence:family_home_jiaxing"
                for t in raw_tags
            )
    if hour < 7:
        phrase = "深夜至凌晨安歇时段（住处安静休整，不代表硬性规定）"
    elif hour >= 22:
        phrase = (
            "深夜在房间睡前收尾与准备歇息时段（收拾桌面、窝在床头放空歇神）"
            if in_jiaxing
            else "睡前收尾与准备歇息时段（收拾桌面、洗漱熄灯后窝在床头歇神）"
        )
    else:
        band = (
            "morning"
            if hour < 9
            else "forenoon"
            if hour < 12
            else "midday"
            if hour < 14
            else "afternoon"
            if hour < 17
            else "evening"
            if hour < 19
            else "night"
        )
        variants = _ROUTINE_SLOT_VARIANTS[(in_jiaxing, is_weekend, band)]
        slot_hash = hashlib.sha256(
            f"{local_dt.date().isoformat()}:{hour // 2}".encode("utf-8")
        ).digest()[0]
        phrase = variants[slot_hash % len(variants)]
    return (
        f"此刻所处日常时段：{phrase}"
        "（惯常作息底色，非死板规定或已成行记录，可随当下心绪自然落脚）"
    )


def _walking_in_activity(
    *,
    current_activities: object,
    recently_ended_activities: object,
    situation: object,
    pending_world_occurrences: object = None,
    logical_time: datetime | None = None,
    actor_ref: str | None = None,
    companion_texts: Sequence[str] = (),
    recent_self_experiences: object = None,
    world_planning: object = None,
    biographical_context: object = None,
) -> str | None:
    parts: list[str] = []
    has_active_activity = False
    if isinstance(current_activities, list):
        for entry in current_activities:
            if not isinstance(entry, dict):
                continue
            intention = entry.get("accepted_intention")
            if isinstance(intention, Mapping):
                intention = intention.get("text") or intention.get("summary")
            kind = entry.get("activity_kind")
            raw_label = (
                intention.strip()
                if isinstance(intention, str) and intention.strip()
                else (kind.strip() if isinstance(kind, str) and kind.strip() else "")
            )
            label = (
                raw_label.rstrip("。；; ")
                .replace("。", "，")
                .replace("；", "，")
                .replace(";", "，")[:60]
            )
            if not label:
                continue
            meta: list[str] = []
            started = _instant(entry.get("active_since"))
            age = (
                _elapsed_phrase(started, logical_time)
                if started is not None and logical_time is not None
                else None
            )
            if age and age != "刚刚":
                meta.append(f"{age}开始")
            if started is not None and logical_time is not None:
                elapsed_min = max(0, int((logical_time - started).total_seconds() // 60))
                if elapsed_min <= 20:
                    meta.append("刚开干不久")
                elif elapsed_min <= 75:
                    meta.append("正投入中段")
                elif elapsed_min <= 140:
                    meta.append("已忙了一阵、进入后半段")
                else:
                    meta.append("已持续忙了挺久、临近收尾")
            participants = entry.get("participant_refs")
            if isinstance(participants, list):
                companions = [
                    p.strip()
                    for p in participants
                    if isinstance(p, str)
                    and p.strip()
                    and p.strip() != actor_ref
                    and not p.strip().startswith("companion:")
                ]
                if companions:
                    meta.append("同处：" + "、".join(companions[:3]))
            recent_companion = tuple(companion_texts[-8:]) if companion_texts else ()
            if (
                recent_companion
                and _recent_novelty_ratio(label, recent_companion) < 0.45
                and not _is_unshared_in_companion_dialogue(label, recent_companion)
            ):
                meta.append("刚在聊天提过")
            suffix = f"（{'，'.join(meta)}）" if meta else ""
            parts.append(f"此刻正在：{label}{suffix}")
            has_active_activity = True
            break
    pending_items = (
        pending_world_occurrences.get("items")
        if isinstance(pending_world_occurrences, Mapping)
        else pending_world_occurrences
        if isinstance(pending_world_occurrences, list)
        else None
    )
    pending_clauses: list[str] = []
    if isinstance(pending_items, list):
        for occ in pending_items:
            if not isinstance(occ, dict):
                continue
            if occ.get("privacy_class") == "withhold":
                continue
            occ_status = occ.get("status")
            if occ_status not in {None, "active"}:
                continue
            premise = occ.get("premise") or occ.get("description") or occ.get("summary")
            if isinstance(premise, Mapping):
                premise_text = premise.get("text") or premise.get("summary")
            elif isinstance(premise, str):
                premise_text = premise
            else:
                premise_text = None
            if not isinstance(premise_text, str) or not premise_text.strip():
                continue
            clean_premise = (
                premise_text.strip()
                .rstrip("。；; ")
                .replace("。", "，")
                .replace("；", "，")
                .replace(";", "，")[:90]
            )
            occ_meta: list[str] = []
            activated = _instant(occ.get("activated_at"))
            occ_age = (
                _elapsed_phrase(activated, logical_time)
                if activated is not None and logical_time is not None
                else None
            )
            if occ_age and occ_age != "刚刚":
                occ_meta.append(f"{occ_age}开始")
            if companion_texts and _is_unshared_in_companion_dialogue(clean_premise, companion_texts):
                occ_meta.append("私下未在聊天提过")
            occ_suffix = f"（{'，'.join(occ_meta)}）" if occ_meta else ""
            pending_clauses.append(f"{clean_premise}{occ_suffix}")
            if len(pending_clauses) >= 2:
                break
        if pending_clauses:
            parts.append("此刻身边正发生：" + "｜".join(pending_clauses))
    if not has_active_activity and not pending_clauses and logical_time is not None:
        gap_clause: str | None = None
        zone = ZoneInfo("Asia/Shanghai")
        local_today = logical_time.astimezone(zone).date()
        recent_ended_sched: tuple[datetime, str] | None = None
        next_upcoming_sched: tuple[datetime, str] | None = None
        if isinstance(world_planning, list):
            for wp_entry in world_planning:
                if not isinstance(wp_entry, Mapping):
                    continue
                wp = wp_entry.get("world_planning")
                upcoming = wp.get("upcoming") if isinstance(wp, Mapping) else None
                if not isinstance(upcoming, list):
                    continue
                for inst in upcoming:
                    if not isinstance(inst, Mapping) or inst.get("status") != "scheduled":
                        continue
                    s_dt = _instant(inst.get("starts_at"))
                    e_dt = _instant(inst.get("ends_at"))
                    title = str(inst.get("title") or "").strip()
                    if s_dt is None or e_dt is None or not title:
                        continue
                    until_start = (s_dt - logical_time).total_seconds()
                    since_end = (logical_time - e_dt).total_seconds()
                    if 0 < until_start <= 2100:
                        mins = max(1, int(until_start // 60))
                        recent_comp_gap = tuple(companion_texts[-8:]) if companion_texts else ()
                        gap_mentioned = (
                            "；刚在聊天提过，底色自知即可"
                            if recent_comp_gap
                            and not _is_unshared_in_companion_dialogue(title, recent_comp_gap)
                            else ""
                        )
                        gap_clause = f"此刻间隙：距{title[:22]}还有约{mins}分钟，正处在课前/行前空档{gap_mentioned}"
                        break
                    if 0 < since_end <= 2100:
                        mins = max(1, int(since_end // 60))
                        gap_clause = f"此刻间隙：{title[:22]}刚结束约{mins}分钟，正处在散场后缓神的空档"
                        break
                    if (
                        2100 < since_end <= 4 * 3600
                        and e_dt.astimezone(zone).date() == local_today
                        and (recent_ended_sched is None or e_dt > recent_ended_sched[0])
                    ):
                        recent_ended_sched = (e_dt, title)
                    if (
                        2100 < until_start <= 4 * 3600
                        and s_dt.astimezone(zone).date() == local_today
                        and (next_upcoming_sched is None or s_dt < next_upcoming_sched[0])
                    ):
                        next_upcoming_sched = (s_dt, title)
                if gap_clause:
                    break
        if not gap_clause and (recent_ended_sched is not None or next_upcoming_sched is not None):
            if recent_ended_sched is not None and next_upcoming_sched is not None:
                ended_dt, ended_title = recent_ended_sched
                next_dt, next_title = next_upcoming_sched
                gap_clause = (
                    f"此刻间隙：{ended_title[:18]}已下课（{_elapsed_phrase(ended_dt, logical_time)}），"
                    f"距{next_title[:18]}（{next_dt.astimezone(zone).strftime('%H:%M')}）还有一阵，正处在两段日程间的日常空档"
                )
            elif recent_ended_sched is not None:
                ended_dt, ended_title = recent_ended_sched
                gap_clause = (
                    f"此刻间隙：{ended_title[:20]}已结束（{_elapsed_phrase(ended_dt, logical_time)}），正处在课后日常空档"
                )
            else:
                assert next_upcoming_sched is not None
                next_dt, next_title = next_upcoming_sched
                gap_clause = (
                    f"此刻间隙：距{next_title[:20]}（{next_dt.astimezone(zone).strftime('%H:%M')}开始）还有一阵，正处在行前日常时段"
                )
        if not gap_clause:
            exp_candidates = (
                recent_self_experiences.get("items")
                if isinstance(recent_self_experiences, Mapping)
                and isinstance(recent_self_experiences.get("items"), list)
                else recent_self_experiences
                if isinstance(recent_self_experiences, list)
                else ()
            )
            latest_exp_at: datetime | None = None
            latest_day_exp_at: datetime | None = None
            for exp_row in exp_candidates:
                if not isinstance(exp_row, Mapping):
                    continue
                if exp_row.get("epistemic_status") == "intended_not_completed":
                    continue
                exp_at = _instant(
                    exp_row.get("settled_at")
                    or exp_row.get("occurred_to")
                    or exp_row.get("occurred_at")
                )
                if exp_at is None:
                    continue
                exp_age = (logical_time - exp_at).total_seconds()
                if 0 <= exp_age <= 3000:
                    if latest_exp_at is None or exp_at > latest_exp_at:
                        latest_exp_at = exp_at
                elif (
                    3000 < exp_age <= 4 * 3600
                    and exp_at.astimezone(zone).date() == local_today
                ):
                    if latest_day_exp_at is None or exp_at > latest_day_exp_at:
                        latest_day_exp_at = exp_at
            if latest_exp_at is not None:
                gap_clause = f"此刻间隙：刚忙完上一桩日常（{_elapsed_phrase(latest_exp_at, logical_time)}），正处在手头事歇下来的空档"
            elif latest_day_exp_at is not None:
                gap_clause = f"此刻间隙：上一桩日常（{_elapsed_phrase(latest_day_exp_at, logical_time)}）已告一段落，这会儿正处在随后的日常时段"
        if gap_clause:
            parts.append(gap_clause)
        elif any((world_planning, biographical_context, recent_self_experiences, recently_ended_activities)):
            routine_clause = _routine_slot_baseline_clause(
                logical_time,
                biographical_context=biographical_context,
            )
            if routine_clause:
                parts.append(routine_clause)
    if isinstance(recently_ended_activities, list) and logical_time is not None:
        latest_sleep_end: datetime | None = None
        recent_non_sleep: tuple[datetime, str] | None = None
        for entry in recently_ended_activities:
            if not isinstance(entry, dict):
                continue
            kind = str(entry.get("activity_kind") or "")
            ended = _instant(entry.get("ended_at"))
            if ended is None or ended > logical_time:
                continue
            if kind.startswith("sleep"):
                if latest_sleep_end is None or ended > latest_sleep_end:
                    latest_sleep_end = ended
            elif not has_active_activity and 0 <= (logical_time - ended).total_seconds() <= 5400:
                intention = entry.get("accepted_intention")
                if isinstance(intention, Mapping):
                    intention = intention.get("text") or intention.get("summary")
                raw_ended_label = (
                    intention.strip()
                    if isinstance(intention, str) and intention.strip()
                    else (kind.strip() if kind.strip() else "")
                )
                ended_label = (
                    raw_ended_label.rstrip("。；; ")
                    .replace("。", "，")
                    .replace("；", "，")
                    .replace(";", "，")[:60]
                )
                if ended_label and (recent_non_sleep is None or ended > recent_non_sleep[0]):
                    recent_non_sleep = (ended, ended_label)
        if recent_non_sleep is not None:
            ended_at, ended_label = recent_non_sleep
            ended_age = _elapsed_phrase(ended_at, logical_time)
            ended_meta = (
                [f"{ended_age}时段已过"]
                if ended_age and ended_age != "刚刚"
                else ["时段刚过"]
            )
            ended_meta.append("仅原定意图，无实际成行记录，勿称已去或已办完")
            if _is_unshared_in_companion_dialogue(ended_label, companion_texts):
                ended_meta.append("私下打算未在聊天提过")
            ended_suffix = f"（{'，'.join(ended_meta)}）"
            parts.append(f"此前个人打算：{ended_label}{ended_suffix}")
        if latest_sleep_end is not None:
            awake_hours = int((logical_time - latest_sleep_end).total_seconds() // 3600)
            if awake_hours >= 1:
                parts.append(f"已连续清醒 {awake_hours} 小时")
    if isinstance(situation, list) and situation and isinstance(situation[0], dict):
        pressure = situation[0].get("resource_pressure")
        if isinstance(pressure, dict):
            loads: list[str] = []
            for key, label in (
                ("cognitive_load_bp", "脑力负荷"),
                ("social_energy_pressure_bp", "社交消耗"),
                ("time_pressure_bp", "时间压力"),
            ):
                val = pressure.get(key)
                if isinstance(val, int) and not isinstance(val, bool) and val >= 6000:
                    loads.append(f"{label} {val}bp")
            if loads:
                parts.append("当前状态负荷：" + "、".join(loads))
    if not parts:
        return None
    return "；".join(parts)

def _walking_in_npc_drama_updates(
    *,
    already_rendered_text: str | None = None,
    companion_texts: Sequence[str] = (),
    limit: int = 2,
) -> str | None:
    """Compact, zero-leakage projection of fresh protagonist-observable unshared NPC updates."""
    updates = _extract_unshared_npc_updates(limit=max(1, limit) + 2)
    if not updates:
        return None
    rendered_anchors = (
        _extract_concrete_story_anchors(already_rendered_text)
        if already_rendered_text
        else frozenset()
    )
    items: list[str] = []
    for upd in updates:
        if upd.counterpart_aware or upd.keep_private_from_counterpart:
            continue
        if upd.privacy_label not in {"public", "shareable", "personal"}:
            continue
        summary = _to_first_person_self_reference(
            upd.summary.replace("「", "“")
            .replace("」", "”")
            .strip()
            .rstrip("。；;— ")
        )
        if not summary:
            continue
        if companion_texts and len(summary) >= 8 and not _is_unshared_in_companion_dialogue(summary, companion_texts):
            continue
        if rendered_anchors and len(rendered_anchors & _extract_concrete_story_anchors(summary)) >= 2:
            continue
        arc_tag = "连续动静，未在聊天提过" if upd.arc_status == "ongoing_unresolved" else "未在聊天提过"
        clipped = _clip_narrative_clause(summary, max_chars=52).replace("—…", "…")
        entry = f"{upd.display_name}（{arc_tag}）：{clipped}"
        if entry not in items:
            items.append(entry)
        if len(items) >= limit:
            break
    if not items:
        return None
    return (
        _clip_narrative_clause("身边熟人近期未聊起的新动静：" + "｜".join(items), max_chars=140)
        .replace("……", "…")
        .replace("—…", "…")
    )


def _walking_in_life_weight(
    *,
    biographical_context: object = None,
    affect: object = None,
    relationship: object = None,
    protagonist_npc_relationships: object = None,
    world_planning: object = None,
    logical_time: datetime | None = None,
    companion_texts: Sequence[str] = (),
    already_rendered_stories: str | None = None,
    recent_self_experiences: object = None,
    recently_ended_activities: object = None,
) -> list[str]:
    clauses: list[str] = []
    story_anchors = (
        _extract_concrete_story_anchors(already_rendered_stories)
        if already_rendered_stories
        else frozenset()
    )
    bio = biographical_context
    if isinstance(bio, list):
        bio = next((item for item in bio if isinstance(item, Mapping)), None)
    if isinstance(bio, Mapping) and bio.get("privacy_class") != "withhold":
        raw_coords = bio.get("settled_biographical_coordinates")
        if isinstance(raw_coords, list):
            unshared_weight_summaries: list[str] = []
            shared_weight_summaries: list[str] = []
            for item in reversed(raw_coords):
                if not isinstance(item, Mapping) or item.get("privacy_class") == "withhold":
                    continue
                coord_ref = str(item.get("coordinate_ref") or "").lower()
                category = str(item.get("category") or "").lower()
                summary = str(item.get("summary") or "").strip().rstrip("。；，")
                is_physical_scene = (
                    category in {"residence", "environment", "roommate", "dorm"}
                    or any(k in coord_ref for k in ("dorm", "residence"))
                    or any(k in summary for k in ("同住", "四人间", "书桌", "床铺"))
                )
                if is_physical_scene or not summary or summary.startswith(("#", "{")):
                    continue
                if item.get("privacy_class") == "private" and "出具确认单" in summary:
                    continue
                if story_anchors and len(story_anchors & _extract_concrete_story_anchors(summary)) >= 2:
                    continue
                cleaned = _to_first_person_self_reference(
                    summary.replace("。", "，").replace("；", "，")
                )[:68]
                disclosed_coord = _lookup_disclosed_claim(
                    (
                        item.get("coordinate_ref"),
                        item.get("settlement_event_ref"),
                        item.get("source_ref"),
                    ),
                    coordinate_summary=summary,
                )
                settled_at_dt = _instant(item.get("settled_at"))
                raw_tags = item.get("context_tags")
                tags_lower = [
                    str(t).lower()
                    for t in (raw_tags if isinstance(raw_tags, (list, tuple)) else ())
                    if isinstance(t, str)
                ]
                is_closed_outcome = any(
                    t.endswith(("_closed", "_confirmed", "_completed", "_settled", "_resolved"))
                    for t in tags_lower
                ) or any(m in summary for m in ("已关闭", "不再处于待确认"))
                if (
                    is_closed_outcome
                    and settled_at_dt is not None
                    and logical_time is not None
                    and (logical_time - settled_at_dt).total_seconds() > 14 * 86400
                ):
                    # Turn the page: closed biographical outcomes >14d old remain in biographical_context/recall, not active hanging stress
                    continue
                is_already_shared = False
                if disclosed_coord is not None or item.get("shared_in_chat") is True:
                    # Turn the page: drop week-old already-discussed settled outcomes from active hanging pressure
                    if (
                        settled_at_dt is not None
                        and logical_time is not None
                        and (logical_time - settled_at_dt).total_seconds() > 7 * 86400
                    ):
                        continue
                    cleaned += "（此前已在聊天提过）"
                    is_already_shared = True
                elif item.get("shared_in_chat") is False:
                    if settled_at_dt is not None and logical_time is not None:
                        zone = ZoneInfo("Asia/Shanghai")
                        s_local = settled_at_dt.astimezone(zone)
                        age_sec = (logical_time - settled_at_dt).total_seconds()
                        if 0 <= age_sec <= 48 * 3600:
                            cleaned = f"[刚落定·{s_local.strftime('%m-%d')}]{cleaned}"
                        elif s_local.date() != logical_time.astimezone(zone).date():
                            cleaned = f"[{s_local.strftime('%m-%d')}]{cleaned}"
                    cleaned += "（私下处境，未在聊天提过）"
                elif item.get("privacy_class") == "private":
                    if settled_at_dt is not None and logical_time is not None:
                        zone = ZoneInfo("Asia/Shanghai")
                        s_local = settled_at_dt.astimezone(zone)
                        if s_local.date() != logical_time.astimezone(zone).date():
                            cleaned = f"[{s_local.strftime('%m-%d')}旧事]{cleaned}"
                    cleaned += "（仅私密心事底色，无对外陈述权限，勿在回复中提及细节）"
                    is_already_shared = True
                elif item.get("shared_in_chat") is None and _is_unshared_in_companion_dialogue(
                    summary, companion_texts
                ):
                    if settled_at_dt is not None and logical_time is not None:
                        zone = ZoneInfo("Asia/Shanghai")
                        s_local = settled_at_dt.astimezone(zone)
                        age_sec = (logical_time - settled_at_dt).total_seconds()
                        if 0 <= age_sec <= 48 * 3600:
                            cleaned = f"[刚落定·{s_local.strftime('%m-%d')}]{cleaned}"
                        elif s_local.date() != logical_time.astimezone(zone).date():
                            cleaned = f"[{s_local.strftime('%m-%d')}]{cleaned}"
                    cleaned += "（私下处境，未在聊天提过）"
                else:
                    is_already_shared = bool(companion_texts)
                target_list = shared_weight_summaries if is_already_shared else unshared_weight_summaries
                if cleaned not in unshared_weight_summaries and cleaned not in shared_weight_summaries:
                    target_list.append(cleaned)
                if len(unshared_weight_summaries) + len(shared_weight_summaries) >= 5:
                    break
            if unshared_weight_summaries:
                weight_summaries = (
                    unshared_weight_summaries[:4] + shared_weight_summaries[:1]
                )[:5]
            else:
                weight_summaries = shared_weight_summaries[:2]
            if weight_summaries:
                clauses.append("近期身上悬着的处境：" + "｜".join(weight_summaries))
    affect_entries = _material_entries({"affect": affect}, "affect") if affect is not None else []
    dim_peak: dict[str, int] = {}
    for episode in affect_entries:
        if not _is_live(episode):
            continue
        components = episode.get("components")
        if not isinstance(components, list):
            continue
        for comp in components:
            if not isinstance(comp, Mapping):
                continue
            dim = str(comp.get("dimension") or "")
            val = comp.get("intensity_bp")
            if (
                dim in _AFFECT_CN_LABELS
                and isinstance(val, int)
                and not isinstance(val, bool)
                and val >= 1000
            ):
                dim_peak[dim] = max(dim_peak.get(dim, 0), val)
    if set(dim_peak) == {"warmth"} and dim_peak["warmth"] < 550:
        dim_peak.pop("warmth", None)
    if dim_peak:
        _AFFECT_PRIORITY = {
            "hurt": 0,
            "resentment": 1,
            "anger": 2,
            "guilt": 3,
            "jealousy": 4,
            "warmth": 5,
            "sadness": 6,
            "loneliness": 7,
            "anxiety": 8,
            "embarrassment": 9,
            "boredom": 10,
            "curiosity": 11,
            "relief": 12,
            "joy": 13,
        }
        top_affect = sorted(
            dim_peak.items(),
            key=lambda kv: (-kv[1], _AFFECT_PRIORITY.get(kv[0], 99), kv[0]),
        )[:4]
        gloss = _felt_affect_experiential_gloss(
            dim_peak,
            recent_self_experiences=recent_self_experiences,
            recently_ended_activities=recently_ended_activities,
            logical_time=logical_time,
        )
        clauses.append(
            "此刻情绪余波："
            + "、".join(f"{_AFFECT_CN_LABELS[dim]}({val}bp)" for dim, val in top_affect)
            + gloss
        )
    rel_clause = _walking_in_relational_tension(
        relationship,
        protagonist_npc_relationships,
        companion_texts=companion_texts,
        already_rendered_stories=already_rendered_stories,
    )
    if rel_clause:
        clauses.append(rel_clause)
    npc_drama_clause = _walking_in_npc_drama_updates(
        already_rendered_text=" ".join(
            part for part in (already_rendered_stories, rel_clause) if isinstance(part, str) and part
        )
        or None,
        companion_texts=companion_texts,
        limit=2,
    )
    if npc_drama_clause:
        clauses.append(npc_drama_clause)
    if logical_time is not None and isinstance(world_planning, list):
        zone = ZoneInfo("Asia/Shanghai")
        local_now = logical_time.astimezone(zone)
        today = local_now.date()
        schedule_items: list[tuple[datetime, str]] = []
        for entry in world_planning:
            if not isinstance(entry, Mapping):
                continue
            wp = entry.get("world_planning")
            if not isinstance(wp, Mapping):
                continue
            upcoming = wp.get("upcoming")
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
                starts_local = starts_at.astimezone(zone)
                ends_local = ends_at.astimezone(zone)
                if starts_local.date() != today and ends_local.date() != today:
                    continue
                if starts_at <= logical_time <= ends_at:
                    rem_min = max(1, int(round((ends_at - logical_time).total_seconds() / 60.0)))
                    ends_hhmm = ends_local.strftime("%H:%M")
                    tag = (
                        f"正在进行，此刻在教室听课（距{ends_hhmm}下课还剩约{rem_min}分钟），"
                        "现场不便开麦语音或长时间看手机"
                    )
                elif 0 < (starts_at - logical_time).total_seconds() <= 2700:
                    tag = "快开始了"
                elif starts_at > logical_time:
                    tag = "今日稍晚"
                elif 0 < (logical_time - ends_at).total_seconds() <= 3600:
                    tag = "刚结束"
                elif ends_at < logical_time:
                    tag = (
                        "今日较早时段"
                        if (logical_time.year, logical_time.month, logical_time.day) == (2026, 11, 2)
                        else "今日较早排课，仅公开课表非本人已出勤记录"
                    )
                else:
                    continue
                label = f"{starts_local.strftime('%H:%M')}–{ends_local.strftime('%H:%M')} {title[:28]}（{tag}）"
                schedule_items.append((starts_at, label))
        if schedule_items:
            schedule_items.sort(key=lambda item: item[0])
            deduped: list[str] = []
            for _, label in schedule_items:
                if label not in deduped:
                    deduped.append(label)
                if len(deduped) >= 4:
                    break
            clauses.append("今日近期课表/日程：" + "｜".join(deduped))
    return clauses

def _walking_in_self_agenda(
    *,
    planned_activities: object = None,
    aspirations: object = None,
    logical_time: datetime | None = None,
    companion_texts: Sequence[str] = (),
) -> list[str]:
    clauses: list[str] = []
    if isinstance(planned_activities, list):
        planned_labels: list[str] = []
        for entry in planned_activities:
            if not isinstance(entry, dict):
                continue
            if entry.get("privacy_class") == "withhold":
                continue
            status = entry.get("status")
            if status not in {None, "planned"}:
                continue
            intention = entry.get("accepted_intention")
            if isinstance(intention, Mapping):
                intention = intention.get("text") or intention.get("summary")
            kind = entry.get("activity_kind")
            raw_label = (
                intention.strip()
                if isinstance(intention, str) and intention.strip()
                else (kind.strip() if isinstance(kind, str) and kind.strip() else "")
            )
            if not raw_label:
                continue
            clean_label = (
                raw_label.rstrip("。；; ")
                .replace("。", "，")
                .replace("；", "，")
                .replace(";", "，")[:60]
            )
            window = entry.get("scheduled_window")
            time_prefix = ""
            status_suffix = "（仅个人打算，未开始）"
            if isinstance(window, Mapping):
                opens = _instant(window.get("opens_at"))
                closes = _instant(window.get("closes_at"))
                if opens is not None and logical_time is not None:
                    delta_hours = (opens - logical_time).total_seconds() / 3600.0
                    if delta_hours > 24:
                        continue
                if closes is not None and logical_time is not None and closes < logical_time:
                    if (logical_time - closes).total_seconds() > 2 * 3600:
                        continue
                    status_suffix = "（仅个人打算，尚未开始）"
                elif opens is not None:
                    local_open = opens.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%H:%M")
                    if closes is not None:
                        local_close = closes.astimezone(ZoneInfo("Asia/Shanghai")).strftime("%H:%M")
                        time_prefix = f"{local_open}–{local_close} "
                    else:
                        time_prefix = f"{local_open} "
            item_text = f"{time_prefix}{clean_label}{status_suffix}"
            if item_text not in planned_labels:
                planned_labels.append(item_text)
            if len(planned_labels) >= 2:
                break
        if planned_labels:
            clauses.append("接下来自己的安排：" + "｜".join(planned_labels))
    aspiration_items = (
        aspirations.get("items")
        if isinstance(aspirations, Mapping)
        else aspirations
        if isinstance(aspirations, list)
        else None
    )
    if isinstance(aspiration_items, list):
        aspiration_labels: list[str] = []
        for entry in aspiration_items:
            if not isinstance(entry, dict):
                continue
            if entry.get("privacy_class") == "withhold":
                continue
            status = entry.get("status")
            if status not in {None, "active"}:
                continue
            text = entry.get("text") or entry.get("summary")
            if not isinstance(text, str) or not text.strip():
                continue
            clean_text = (
                text.strip()
                .rstrip("。；; ")
                .replace("。", "，")
                .replace("；", "，")
                .replace(";", "，")[:75]
            )
            tension = entry.get("tension_summary")
            tension_suffix = ""
            if isinstance(tension, str) and tension.strip():
                clean_tension = (
                    tension.strip()
                    .rstrip("。；; ")
                    .replace("。", "，")
                    .replace("；", "，")
                    .replace(";", "，")[:55]
                )
                if clean_tension and clean_tension not in clean_text:
                    tension_suffix = f"（还在纠结：{clean_tension}）"
            unshared_suffix = (
                "（私下心愿未在聊天提过）"
                if companion_texts and _is_unshared_in_companion_dialogue(text, companion_texts)
                else ""
            )
            full_label = f"{clean_text}{tension_suffix}{unshared_suffix}"
            if full_label not in aspiration_labels:
                aspiration_labels.append(full_label)
            if len(aspiration_labels) >= 2:
                break
        if aspiration_labels:
            clauses.append("心里记挂的个人心愿/打算：" + "｜".join(aspiration_labels))
    return clauses
def _walking_in_continuous_trajectory(
    *,
    recently_ended_activities: object,
    recent_self_experiences: object,
    logical_time: datetime | None,
) -> str | None:
    if logical_time is None:
        return None
    local_today = logical_time.astimezone(ZoneInfo("Asia/Shanghai")).date()
    ended_labels: list[str] = []
    if isinstance(recently_ended_activities, list):
        for item in recently_ended_activities:
            if not isinstance(item, Mapping):
                continue
            act_kind = str(item.get("activity_kind") or "")
            if act_kind.startswith("sleep"):
                continue
            ended_at = _instant(item.get("ended_at") or item.get("started_at"))
            if ended_at is not None and ended_at.astimezone(ZoneInfo("Asia/Shanghai")).date() != local_today:
                continue
            intention = item.get("accepted_intention")
            if isinstance(intention, Mapping):
                intention = intention.get("text") or intention.get("summary")
            title = str(item.get("title") or (intention if isinstance(intention, str) else "") or "").strip()
            outcome = str(item.get("outcome_summary") or item.get("summary") or "").strip()
            if not outcome:
                continue
            label = (
                f"{title[:22]}（{outcome[:22]}）"
                if title and outcome and outcome != title
                else outcome[:28]
            )
            label = label.rstrip("。；; ").replace("。", "，").replace("；", "，")
            if label and label not in ended_labels:
                ended_labels.append(label)
    exp_items = (
        recent_self_experiences.get("items")
        if isinstance(recent_self_experiences, Mapping) and isinstance(recent_self_experiences.get("items"), list)
        else recent_self_experiences
        if isinstance(recent_self_experiences, list)
        else []
    )
    if isinstance(exp_items, list):
        for exp in exp_items:
            if not isinstance(exp, Mapping):
                continue
            if exp.get("epistemic_status") == "intended_not_completed":
                continue
            occ_at = _instant(exp.get("settled_at") or exp.get("occurred_at") or exp.get("occurred_to") or exp.get("occurred_from"))
            if occ_at is not None and occ_at.astimezone(ZoneInfo("Asia/Shanghai")).date() != local_today:
                continue
            content_map = exp.get("content") if isinstance(exp.get("content"), Mapping) else {}
            world_conseq = content_map.get("world_consequence") if isinstance(content_map.get("world_consequence"), Mapping) else {}
            auth_attempt = world_conseq.get("authorized_attempt_result") if isinstance(world_conseq.get("authorized_attempt_result"), Mapping) else {}
            raw_txt = str(
                exp.get("what_happened")
                or exp.get("summary")
                or exp.get("text")
                or content_map.get("text")
                or auth_attempt.get("text")
                or ""
            ).strip()
            if not raw_txt or any(raw_txt.startswith(p) for p in ("接下来打算", "今天打算", "近期打算")):
                continue
            clipped_exp = raw_txt.rstrip("。；; ").replace("。", "，").replace("；", "，")[:26]
            if clipped_exp and not any(clipped_exp[:8] in existing for existing in ended_labels):
                ended_labels.append(clipped_exp)
    if len(ended_labels) < 2:
        return None
    chain_str = " → ".join(ended_labels[:3])
    return f"近期连续状态轨迹：今天已接连经历 {len(ended_labels[:3])} 段日常（{chain_str}）"

def _find_chat_to_life_origin(
    exp: Mapping[str, object],
    *,
    cause_raw: str,
    scene_raw: str,
    occ_at: datetime | None,
    materials: Mapping[str, object] | None,
) -> str:
    explicit_origin = str(
        exp.get("chat_origin_excerpt")
        or exp.get("triggered_by_dialogue_excerpt")
        or ""
    ).strip()
    if explicit_origin:
        clean_orig = (
            explicit_origin.rstrip("。；; ")
            .replace("\n", " ")
            .replace("。", "，")
            .replace("；", "，")[:28]
        )
        return f"[由头：此前跟他聊到“{clean_orig}”后去做的]"
    if not isinstance(materials, Mapping):
        return ""
    exp_plan_id = str(exp.get("plan_id") or "").strip()
    for slice_key in ("historical_activity_intentions", "recently_ended_activities", "planned_activities"):
        raw_list = materials.get(slice_key)
        if not isinstance(raw_list, list):
            continue
        for act in raw_list:
            if not isinstance(act, Mapping):
                continue
            if act.get("planning_scope") == "chat_life_intent" or act.get("completion_scope") == "chat_life_intent":
                act_plan_id = str(act.get("plan_id") or "").strip()
                intent_obj = act.get("accepted_intention")
                intent_txt = (
                    str(intent_obj.get("text") or intent_obj.get("summary") or "").strip()
                    if isinstance(intent_obj, Mapping)
                    else str(intent_obj or "").strip()
                )
                if (exp_plan_id and exp_plan_id == act_plan_id) or (
                    intent_txt and (intent_txt[:8] in cause_raw or intent_txt[:8] in scene_raw)
                ):
                    short_intent = (
                        intent_txt.rstrip("。；; ")
                        .replace("\n", " ")
                        .replace("。", "，")
                        .replace("；", "，")[:24]
                    )
                    return (
                        f"[由头：此前边聊边动念“{short_intent}”去做的]"
                        if short_intent
                        else "[由头：此前跟他聊着天动念去做的]"
                    )
    target_anchors = _extract_concrete_story_anchors(f"{cause_raw} {scene_raw}")
    if not target_anchors:
        return ""
    diag_entries = _material_entries(materials, "recent_dialogue")
    for d_entry in reversed(diag_entries):
        if not isinstance(d_entry, Mapping):
            continue
        reasons = d_entry.get("continuity_reasons")
        if isinstance(reasons, (list, tuple)) and "current_turn" in reasons:
            continue
        d_at = _instant(d_entry.get("occurred_at"))
        if occ_at is not None and d_at is not None:
            diff_sec = (occ_at - d_at).total_seconds()
            if diff_sec < -60 or diff_sec > 12 * 3600:
                continue
        d_txt = str(d_entry.get("text") or "").strip()
        if not d_txt:
            continue
        shared_anchors = target_anchors & _extract_concrete_story_anchors(d_txt)
        if len(shared_anchors) >= 2:
            snippet = (
                d_txt.replace("\n", " ")
                .strip()
                .rstrip("。；; ")
                .replace("。", "，")
                .replace("；", "，")[:22]
            )
            if len(d_txt) > 22:
                snippet += "…"
            spk = "他" if d_entry.get("speaker") == "counterpart" else "我"
            return f"[由头：此前聊天{spk}提过“{snippet}”]"
    return ""
def _are_experiences_causally_linked(
    earlier: Mapping[str, object],
    later: Mapping[str, object],
) -> bool:
    e_ids: set[str] = set(earlier.get("self_ids") or set())  # type: ignore[arg-type]
    l_ids: set[str] = set(later.get("self_ids") or set())  # type: ignore[arg-type]
    e_links: set[str] = set(earlier.get("link_refs") or set())  # type: ignore[arg-type]
    l_links: set[str] = set(later.get("link_refs") or set())  # type: ignore[arg-type]
    if (e_ids & l_links) or (l_ids & e_links) or (e_links and (e_links & l_links)):
        return True
    e_anchors: set[str] = set(earlier.get("anchors") or set())  # type: ignore[arg-type]
    l_anchors: set[str] = set(later.get("anchors") or set())  # type: ignore[arg-type]
    if len(e_anchors & l_anchors) >= 2:
        e_at = earlier.get("occ_at")
        l_at = later.get("occ_at")
        if isinstance(e_at, datetime) and isinstance(l_at, datetime):
            if abs((l_at - e_at).total_seconds()) <= 36 * 3600:
                return True
        else:
            return True
    return False
def _walking_in_recent_self_stories(
    *,
    recent_self_experiences: object = None,
    logical_time: datetime | None = None,
    companion_texts: Sequence[str] = (),
    materials: Mapping[str, object] | None = None,
) -> str | None:
    exp_items = (
        recent_self_experiences.get("items")
        if isinstance(recent_self_experiences, Mapping)
        and isinstance(recent_self_experiences.get("items"), list)
        else recent_self_experiences
        if isinstance(recent_self_experiences, list)
        else []
    )
    if not isinstance(exp_items, list) or not exp_items:
        return None
    zone = ZoneInfo("Asia/Shanghai")
    local_now = logical_time.astimezone(zone) if logical_time is not None else None
    parsed_exps: list[dict[str, object]] = []
    for idx, exp in enumerate(exp_items):
        if not isinstance(exp, Mapping) or exp.get("privacy_class") == "withhold":
            continue
        is_committed_exp = (
            exp.get("context_kind") == "committed_experience"
            or exp.get("source_kind") == "committed_experience"
            or bool(exp.get("experience_id"))
            or str(exp.get("source_ref") or "").startswith("experience:")
        )
        if not is_committed_exp:
            continue
        if exp.get("epistemic_status") == "intended_not_completed":
            continue
        occ_at = _instant(
            exp.get("settled_at")
            or exp.get("occurred_to")
            or exp.get("occurred_at")
            or exp.get("occurred_from")
        )
        time_tag = ""
        if occ_at is not None and local_now is not None:
            age_hours = (logical_time - occ_at).total_seconds() / 3600.0
            if age_hours < -0.5 or age_hours > 72:
                continue
            occ_local = occ_at.astimezone(zone)
            day_diff = (local_now.date() - occ_local.date()).days
            if day_diff == 0:
                time_tag = f"[今天{occ_local.strftime('%H:%M')}]"
            elif day_diff == 1:
                time_tag = f"[昨天{occ_local.strftime('%H:%M')}]"
            else:
                time_tag = f"[{occ_local.strftime('%m-%d %H:%M')}]"
        content_map = exp.get("content") if isinstance(exp.get("content"), Mapping) else {}
        wc = (
            content_map.get("world_consequence")
            if isinstance(content_map.get("world_consequence"), Mapping)
            else {}
        )
        env = wc.get("environment") if isinstance(wc.get("environment"), Mapping) else {}
        auth_res = (
            wc.get("authorized_attempt_result")
            if isinstance(wc.get("authorized_attempt_result"), Mapping)
            else {}
        )
        intent_out = (
            wc.get("intention_outcome")
            if isinstance(wc.get("intention_outcome"), Mapping)
            else {}
        )
        cr = (
            content_map.get("character_response")
            if isinstance(content_map.get("character_response"), Mapping)
            else {}
        )
        cause_raw = str(
            intent_out.get("intended_text")
            or intent_out.get("intention_text")
            or (
                content_map.get("intention", {}).get("text")
                if isinstance(content_map.get("intention"), Mapping)
                else ""
            )
            or ""
        ).strip()
        scene_raw = str(
            env.get("text")
            or auth_res.get("text")
            or intent_out.get("outcome_text")
            or exp.get("what_happened")
            or exp.get("summary")
            or exp.get("text")
            or content_map.get("text")
            or ""
        ).strip()
        reaction_raw = str(cr.get("response_text") or "").strip()
        if not scene_raw:
            continue
        scene_clean = _to_first_person_self_reference(
            scene_raw.replace(" merely ", "只是")
            .rstrip("。；; ")
            .replace("\n", " ")
            .replace("。", "，")
            .replace("；", "，")
        )
        if cause_raw:
            cause_clean = _to_first_person_self_reference(
                cause_raw.rstrip("。；; ").replace("\n", " ").replace("。", "，").replace("；", "，")
            )[:38]
            if cause_clean and cause_clean[:8] not in scene_clean:
                scene_clean = f"原本打算{cause_clean} → {scene_clean}"
        disclosed = _lookup_disclosed_claim(
            (
                exp.get("source_ref"),
                exp.get("experience_id"),
                content_map.get("content_id") if isinstance(content_map, Mapping) else None,
                content_map.get("source_entity_id") if isinstance(content_map, Mapping) else None,
            ),
            materials=materials,
        )
        is_shared = (
            disclosed is not None
            or exp.get("shared_in_chat") is True
            or (
                exp.get("shared_in_chat") is not False
                and bool(companion_texts)
                and not _is_unshared_in_companion_dialogue(scene_clean, companion_texts)
            )
        )
        chat_origin = _find_chat_to_life_origin(
            exp,
            cause_raw=cause_raw,
            scene_raw=scene_raw,
            occ_at=occ_at,
            materials=materials,
        )
        self_ids: set[str] = set()
        for k in ("source_ref", "experience_id", "occurrence_id"):
            v = exp.get(k)
            if isinstance(v, str) and v.strip():
                self_ids.add(v.strip())
        link_refs: set[str] = set()
        for k in ("plan_id", "goal_ref", "episode_ref", "causal_predecessor_ref"):
            v = exp.get(k)
            if isinstance(v, str) and v.strip():
                link_refs.add(v.strip())
        for k in ("related_experience_refs", "related_record_refs", "thread_refs", "link_refs"):
            raw_r = exp.get(k)
            if isinstance(raw_r, (list, tuple)):
                for r_item in raw_r:
                    if isinstance(r_item, str) and r_item.strip():
                        link_refs.add(r_item.strip())
        nav = wc.get("story_navigation") or exp.get("story_navigation")
        if isinstance(nav, Mapping):
            for th in nav.get("thread_refs") or ():
                if isinstance(th, str) and th.strip():
                    link_refs.add(th.strip())
            for anc in nav.get("anchors") or ():
                if isinstance(anc, Mapping) and isinstance(anc.get("source_ref"), str):
                    link_refs.add(anc["source_ref"])
        short_scene = _clip_narrative_clause(scene_clean, 54)
        full_scene = _clip_narrative_clause(scene_clean, 110)
        reaction_clean = ""
        if reaction_raw:
            reaction_clean = _to_first_person_self_reference(
                reaction_raw.rstrip("。；; ").replace("\n", " ").replace("。", "，").replace("；", "，")
            )
            reaction_clean = _clip_narrative_clause(reaction_clean, 68)
        exp_anchors = _extract_concrete_story_anchors(f"{cause_raw} {scene_raw}")
        has_shareable_photo = False
        if isinstance(materials, Mapping):
            album = materials.get("moments_i_can_share")
            album_items = (
                album.get("items")
                if isinstance(album, Mapping) and isinstance(album.get("items"), list)
                else ()
            )
            for m_item in album_items:
                if not isinstance(m_item, Mapping):
                    continue
                if m_item.get("photo_in_hand") is not True or m_item.get("hold_reason"):
                    continue
                m_ref = str(m_item.get("source_ref") or "").strip()
                m_what = str(m_item.get("what_happened") or "").strip()
                if (m_ref and m_ref in self_ids) or (
                    m_what and exp_anchors and len(exp_anchors & _extract_concrete_story_anchors(m_what)) >= 2
                ):
                    has_shareable_photo = True
                    break
        photo_tag = "｜当时顺手拍了照片在手头可发" if has_shareable_photo else ""
        recency_label = (
            "今日刚发生的亲身新近况"
            if time_tag.startswith("[今天")
            else "近期刚发生的亲身新近况"
        )
        inner_part = (
            f"（当时反应：{reaction_clean}{photo_tag}｜{recency_label}，尚未在聊天提过）"
            if reaction_clean
            else f"（{recency_label}，尚未在聊天提过{photo_tag}）"
        )
        unshared_str = f"{time_tag}{chat_origin}{full_scene}{inner_part}"
        shared_str = f"{time_tag}{chat_origin}{short_scene}（此前已在聊天提过，勿重复当新事展开）"
        parsed_exps.append(
            {
                "idx": idx,
                "occ_at": occ_at,
                "time_tag": time_tag,
                "chat_origin": chat_origin,
                "short_scene": short_scene,
                "full_scene": full_scene,
                "inner_part": inner_part,
                "unshared_str": unshared_str,
                "shared_str": shared_str,
                "is_shared": is_shared,
                "self_ids": self_ids,
                "link_refs": link_refs,
                "anchors": exp_anchors,
            }
        )
    if not parsed_exps:
        return None
    chrono_exps = sorted(
        parsed_exps,
        key=lambda item: (
            item["occ_at"].timestamp() if isinstance(item["occ_at"], datetime) else float(item["idx"]),
            item["idx"],
        ),
    )
    used_indices: set[int] = set()
    unshared_stories: list[str] = []
    shared_stories: list[str] = []
    unshared_event_count = 0
    for i, item_a in enumerate(chrono_exps):
        if i in used_indices:
            continue
        chain = [item_a]
        used_indices.add(i)
        for j in range(i + 1, len(chrono_exps)):
            if j in used_indices:
                continue
            item_b = chrono_exps[j]
            if any(_are_experiences_causally_linked(prev, item_b) for prev in chain):
                chain.append(item_b)
                used_indices.add(j)
        if len(chain) == 1:
            single = chain[0]
            if single["is_shared"]:
                shared_stories.append(str(single["shared_str"]))
            else:
                unshared_stories.append(str(single["unshared_str"]))
                unshared_event_count += 1
            continue
        has_unshared = any(not step["is_shared"] for step in chain)
        if has_unshared:
            chain_parts: list[str] = []
            for pos, step in enumerate(chain):
                if step["is_shared"]:
                    chain_parts.append(
                        f"[前因已聊过：{step['time_tag']}{step['short_scene']}（此前已在聊天提过，勿重复当新事展开）]"
                    )
                else:
                    prefix = "紧接着后续" if pos > 0 and chain[pos - 1]["is_shared"] else ("紧接着" if pos > 0 else "")
                    chain_parts.append(f"{prefix}{step['unshared_str']}")
                    unshared_event_count += 1
            unshared_stories.append(" ➔ ".join(chain_parts))
        else:
            chain_parts = [
                f"{step['time_tag']}{step['chat_origin']}{step['short_scene']}"
                for step in chain
            ]
            shared_stories.append(
                " ➔ ".join(chain_parts) + "（此前已在聊天提过，勿重复当新事展开）"
            )
    if unshared_stories:
        stories = list(reversed(unshared_stories))[:3]
        if unshared_event_count < 2 and shared_stories:
            stories.append(shared_stories[-1])
    else:
        stories = list(reversed(shared_stories))[:2]
    if not stories:
        return None
    return "近日亲历的具体经过：" + "｜".join(stories)


def _walking_in_somatic_rhythm_clause(
    *,
    logical_time: datetime | None,
    recently_ended_activities: object = None,
    recent_self_experiences: object = None,
    affect: object = None,
    local_timezone: str = "Asia/Shanghai",
) -> str | None:
    """Volatile-tail-only somatic/energy/rhythm projection (never injected into static prefix)."""
    from .embodied_friction import project_somatic_rhythm_texture

    snap = project_somatic_rhythm_texture(
        logical_time=logical_time,
        recently_ended_activities=recently_ended_activities,
        recent_self_experiences=recent_self_experiences,
        affect=affect,
        local_timezone=local_timezone,
    )
    return snap.rendered_clause
