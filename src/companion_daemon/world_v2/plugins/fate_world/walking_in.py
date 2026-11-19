from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
import re
from zoneinfo import ZoneInfo

from ..bus import _instant

def _sanitize_env_piece(text: str, limit: int = 90) -> str:
    cleaned = " ".join(text.replace(" merely ", "只是").strip().rstrip("。；; ").split())[:limit].strip().rstrip("。；; ")
    return cleaned.replace("。", "，").replace("；", "，").replace(";", "，")
_OTHER_FEMALE_MARKERS = (
    "沈岚", "母亲", "妈妈", "周祺", "许桥", "林夏", "叶楠", "苏汀", "乔宁", "林晚",
    "室友", "学姐", "学妹", "老师", "朋友", "同学", "女生", "外婆", "阿姨", "姑姑", "同桌", "老板娘",
)
_CAREGIVER_AND_ADULT_MARKERS = (
    "沈岚", "母亲", "妈妈", "外婆", "阿姨", "姑姑", "老师", "主任", "老陈",
    "老板娘", "老板", "师傅", "吴伯伯", "父亲", "爸爸", "家长",
)
_PEER_FEMALE_MARKERS = (
    "周祺", "许桥", "林夏", "叶楠", "苏汀", "乔宁", "林晚", "同桌", "室友", "朋友", "女生", "玩伴", "学姐", "学妹",
)
_SELF_PRONOUN_RE = re.compile(r"(?<![说问回看听替给跟对找叫劝让帮陪等])她(?!俩|们)")
_OBJECT_PRONOUN_RE = re.compile(
    r"([见问给让叫看听替跟对找劝帮陪等抱拍吓唬瞅盯瞥护摸唠拎绕颁盼笑教])她(?!俩|们)"
)
_CAREGIVER_OBJ_RE = re.compile(
    r"(吓唬|抱起|拍开|拎着|唠叨|摸准|护在|绕进|颁给|看着|盯着|[见问给让叫看听替跟对找劝帮陪等抱拍吓瞅盯瞥护摸唠拎绕颁盼笑教])她(?!俩|们)"
)


def _to_first_person_self_reference(text: str) -> str:
    if "我" in text and "沈知栀" not in text and "知栀" not in text:
        return text
    has_third_person_self = ("沈知栀" in text or "知栀" in text)
    out = (
        text.replace("小沈知栀", "小时候的我")
        .replace("小知栀", "小时候的我")
        .replace("沈知栀", "我")
        .replace("知栀", "我")
        .replace("她们", "我们")
    )
    sentences = re.split(r"([。！？]+)", out)
    rendered: list[str] = []
    prev_sentence_had_peer = False
    for sent in sentences:
        if re.fullmatch(r"[。！？]+", sent):
            rendered.append(sent)
            continue
        parts = re.split(r"([，；—]+)", sent)
        has_peer_in_sent = any(m in sent for m in _PEER_FEMALE_MARKERS)
        if "我" in sent:
            last_subject = "self"
        elif prev_sentence_had_peer or has_peer_in_sent:
            last_subject = "peer"
        elif has_third_person_self:
            last_subject = "self"
        else:
            last_subject = "other"
        prev_sentence_had_peer = has_peer_in_sent
        for p_idx, part in enumerate(parts):
            if re.fullmatch(r"[，；—]+", part):
                rendered.append(part)
                continue
            has_peer = any(m in part for m in _PEER_FEMALE_MARKERS)
            has_caregiver = any(m in part for m in _CAREGIVER_AND_ADULT_MARKERS)
            has_other_female = any(m in part for m in _OTHER_FEMALE_MARKERS)
            has_self = "我" in part
            first_other_idx = min(
                (part.find(m) for m in _OTHER_FEMALE_MARKERS if m in part),
                default=-1,
            )
            she_idx = part.find("她")
            she_before_other = she_idx >= 0 and first_other_idx > she_idx and not has_peer
            if has_peer and not has_self:
                last_subject = "peer"
                part = _OBJECT_PRONOUN_RE.sub(r"\1我", part)
            elif has_caregiver and not has_self:
                if she_before_other and has_third_person_self:
                    part = re.sub(r"她(?!俩|们)", "我", part)
                    last_subject = "self"
                else:
                    last_subject = "caregiver"
                    part = _CAREGIVER_OBJ_RE.sub(r"\1我", part)
            elif has_other_female and not has_self:
                last_subject = "other"
                part = _OBJECT_PRONOUN_RE.sub(r"\1我", part)
            elif has_self and not has_other_female:
                last_subject = "self"
                part = _SELF_PRONOUN_RE.sub("我", part)
            elif last_subject == "self" and not has_other_female:
                part = re.sub(r"她(?!俩|们)", "我", part)
            elif last_subject == "caregiver" and not has_other_female:
                if has_third_person_self and not has_peer_in_sent:
                    if p_idx > 0 and re.match(r"^\s*她(?:的|手|脚|右|左|怕|趁|拿|越|倒|一|眼|端|临|躲|哭|笑|乖|老|直|忙)", part):
                        part = re.sub(r"她(?!俩|们)", "我", part)
                        last_subject = "self"
                    else:
                        part = _CAREGIVER_OBJ_RE.sub(r"\1我", part)
                else:
                    part = _CAREGIVER_OBJ_RE.sub(r"\1我", part)
            elif last_subject in {"other", "peer"} and not has_other_female:
                part = _OBJECT_PRONOUN_RE.sub(r"\1我", part)
                if "我" in part or any(m in part for m in ("父亲", "爸爸", "舅舅")):
                    last_subject = "self"
            rendered.append(part)
    return "".join(rendered)
def _walking_in_environment(
    recent_experiences: object, logical_time: datetime | None = None
) -> str | None:
    items = (
        recent_experiences.get("items")
        if isinstance(recent_experiences, dict)
        else recent_experiences
        if isinstance(recent_experiences, list)
        else None
    )
    if not isinstance(items, list):
        return None
    today = (
        logical_time.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
        if logical_time is not None
        else None
    )
    epoch = _instant("1970-01-01T00:00:00Z")
    ordered_items = sorted(
        (entry for entry in items if isinstance(entry, dict)),
        key=lambda e: (
            _instant(e.get("settled_at") or e.get("occurred_to") or e.get("occurred_from"))
            or epoch
        ),
        reverse=True,
    )
    immediate_attempt: str | None = None
    immediate_env: str | None = None
    today_attempts: list[str] = []
    today_envs: list[str] = []
    committed_env_prefixes: set[str] = set()
    if logical_time is not None:
        for entry in ordered_items:
            if entry.get("context_kind") != "committed_experience":
                continue
            c_map = entry.get("content")
            c_wc = c_map.get("world_consequence") if isinstance(c_map, dict) else None
            c_env = c_wc.get("environment") if isinstance(c_wc, dict) else None
            c_txt = (
                c_env.strip()
                if isinstance(c_env, str)
                else str(c_env.get("text") or c_env.get("summary") or "").strip()
                if isinstance(c_env, dict)
                else ""
            )
            if c_txt:
                committed_env_prefixes.add(c_txt[:24])
    for entry in ordered_items:
        if isinstance(entry.get("world_planning"), dict) and entry.get("world_planning"):
            continue
        if logical_time is not None and entry.get("context_kind") == "committed_experience":
            continue
        stamp = _instant(
            entry.get("settled_at")
            or entry.get("occurred_to")
            or entry.get("occurred_from")
            or entry.get("occurred_at")
            or entry.get("committed_at")
        )
        elapsed_sec: float | None = None
        if logical_time is not None and stamp is not None:
            elapsed_sec = (logical_time - stamp).total_seconds()
            if elapsed_sec < 0 or elapsed_sec > 6 * 3600 or (
                elapsed_sec > 2 * 3600
                and stamp.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() != today
            ):
                continue
        content = entry.get("content")
        if not isinstance(content, dict):
            continue
        consequence = content.get("world_consequence")
        if not isinstance(consequence, dict):
            continue
        is_immediate = (
            logical_time is None
            or stamp is None
            or (elapsed_sec is not None and 0 <= elapsed_sec <= 5400)
        )
        is_today_recent = (
            not is_immediate
            and elapsed_sec is not None
            and 0 <= elapsed_sec <= 6 * 3600
            and stamp is not None
            and stamp.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat() == today
        )
        attempt = consequence.get("authorized_attempt_result")
        attempt_text = (
            attempt.get("text").strip()
            if isinstance(attempt, dict)
            and isinstance(attempt.get("text"), str)
            and attempt.get("text").strip()
            else None
        )
        char_resp = content.get("character_response")
        char_resp_text = (
            char_resp.get("response_text").strip()
            if isinstance(char_resp, dict)
            and isinstance(char_resp.get("response_text"), str)
            and char_resp.get("response_text").strip()
            else None
        )
        env = consequence.get("environment")
        env_raw: str | None = None
        if (
            isinstance(env, str)
            and env.strip()
            and not env.strip().startswith(("#", "{"))
        ):
            env_raw = env.strip()
        elif isinstance(env, dict):
            pieces = [
                str(env[k]).strip()
                for k in ("setting", "weather", "lighting", "ambient", "sensory", "summary", "text")
                if isinstance(env.get(k), str)
                and str(env.get(k)).strip()
                and not str(env.get(k)).strip().startswith(("#", "{"))
            ]
            if pieces:
                env_raw = "，".join(pieces)
        if env_raw and (
            env_raw.startswith(("华东师大校园学期日常安排", "嘉兴家里书店经营季安排"))
            or env_raw[:24] in committed_env_prefixes
            or (
                logical_time is not None
                and elapsed_sec is not None
                and elapsed_sec > 3600
                and logical_time.astimezone(ZoneInfo("Asia/Shanghai")).hour >= 18
                and any(m in env_raw[:16] for m in ("临近12点", "中午12点", "今天中午", "今早", "上午"))
            )
        ):
            env_raw = None
        if is_immediate:
            if immediate_attempt is None:
                if attempt_text:
                    immediate_attempt = _sanitize_env_piece(attempt_text, 80)
                elif logical_time is None and char_resp_text:
                    immediate_attempt = _sanitize_env_piece(char_resp_text, 80)
            if immediate_env is None and env_raw:
                immediate_env = _sanitize_env_piece(env_raw, 80)
            if immediate_attempt is not None and immediate_env is not None:
                break
        elif is_today_recent:
            if attempt_text and len(today_attempts) < 2:
                piece = _sanitize_env_piece(attempt_text, 80)
                if piece and piece not in today_attempts:
                    today_attempts.append(piece)
            if env_raw and len(today_envs) < 2:
                env_piece = _sanitize_env_piece(env_raw, 80)
                if env_piece and env_piece not in today_envs:
                    today_envs.append(env_piece)
    attempt_part: str | None = None
    if immediate_attempt:
        attempt_part = f"刚经历：{immediate_attempt}"
    elif today_attempts:
        attempt_part = "刚经历：" + "｜".join(today_attempts)
    env_candidates = [p for p in ([immediate_env] if immediate_env else []) + today_envs if p]
    dedup_envs: list[str] = []
    for p in env_candidates:
        if p not in dedup_envs and len(dedup_envs) < 2:
            dedup_envs.append(p)
    env_part = f"当下环境：{'｜'.join(dedup_envs)}" if dedup_envs else None
    if env_part and logical_time is not None and attempt_part is None:
        env_part += "（客观环境动态，未记本人亲身出勤，勿声称本人已去上课或亲历）"
    combined = [part for part in (attempt_part, env_part) if part]
    if combined:
        return "；".join(combined)
    return None
_RESIDENCE_TAG_LABELS: dict[str, str] = {
    "residence:campus_dorm": "校内宿舍起居空间",
    "residence:off_campus": "校外住处起居空间",
    "residence:family_home": "家中起居空间",
    "residence:family_home_jiaxing": "嘉兴家中与书店起居空间",
    "residence:shanghai_home": "上海住处起居空间",
}
_SEASON_LABELS: dict[str, str] = {
    "spring": "春季",
    "summer": "夏季",
    "autumn": "秋季",
    "winter": "冬季",
}
def _time_of_day_phrase(logical_time: datetime | None) -> str | None:
    if logical_time is None:
        return None
    hour = logical_time.astimezone(ZoneInfo("Asia/Shanghai")).hour
    if 5 <= hour < 8:
        return "清晨时段"
    if 8 <= hour < 12:
        return "上午时段"
    if 12 <= hour < 14:
        return "午间时段"
    if 14 <= hour < 18:
        return "下午时段"
    if 18 <= hour < 22:
        return "晚间时段"
    return "深夜时段"
_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
_CALENDAR_HOLIDAY_LABELS: dict[tuple[int, int], str] = {
    (1, 1): "元旦假期",
    (2, 14): "情人节",
    (5, 1): "五一假期",
    (10, 1): "国庆假期",
    (11, 11): "双十一当日",
    (12, 24): "平安夜",
    (12, 25): "圣诞节",
    (12, 31): "跨年夜",
}
def _calendar_day_phrase(
    logical_time: datetime | None,
    biographical_context: Mapping[str, object] | None = None,
) -> str | None:
    """Render local calendar date, weekday, weekend/holiday rhythm, and exam-week tags."""
    if logical_time is None:
        return None
    local_dt = logical_time.astimezone(ZoneInfo("Asia/Shanghai"))
    wd = local_dt.weekday()
    base = f"{local_dt.month}月{local_dt.day}日{_WEEKDAY_CN[wd]}"
    notes: list[str] = []
    hol = _CALENDAR_HOLIDAY_LABELS.get((local_dt.month, local_dt.day))
    if hol:
        notes.append(hol)
    if isinstance(biographical_context, Mapping):
        cal_tags = biographical_context.get("calendar_context_tags")
        if isinstance(cal_tags, list):
            for t in cal_tags:
                if isinstance(t, str) and "exam" in t.lower() and "考试周" not in notes:
                    notes.append("考试周")
    if wd in (5, 6):
        notes.append("周末时段")
    elif wd == 4 and local_dt.hour >= 16:
        notes.append("周末将至")
    elif wd == 0 and local_dt.hour < 12:
        notes.append("新一周刚开头")
    if local_dt.day <= 2:
        notes.append("月初")
    elif local_dt.day >= 28:
        notes.append("月底")
    if notes:
        return f"{base}（{'、'.join(notes[:3])}）"
    return base
_ATMOSPHERE_BANDS: dict[str, dict[str, tuple[str, str]]] = {
    "late_autumn_winter": {
        "dawn": ("清晨天刚蒙蒙亮、晨风清冷", "清晨窗外还带点清寒、天色刚亮"),
        "morning": ("上午天光清亮、空气微凉", "上午外头微凉、日光清透"),
        "afternoon": ("午后日头温和", "下午天色清朗、微有凉意"),
        "dusk": ("深秋入冬傍晚天黑得早、外头晚风渐凉", "傍晚暮色落得快、路灯渐次亮起"),
        "evening": ("夜色已深、窗外晚风偏凉、屋里亮着灯", "入夜后外头起风偏凉、屋里暖和些"),
        "late_night": ("夜深安静、窗外微凉", "深夜窗外万籁俱静、夜气微凉"),
    },
    "spring": {
        "dawn": ("春晨微润、天光刚透开", "清晨风还带点润意、天边亮得早"),
        "morning": ("春季上午天色清亮、风不算硬", "上午阳光和缓、空气松快"),
        "afternoon": ("春日下午日头暖洋洋的", "午后微风软软的、天光亮堂"),
        "dusk": ("春日傍晚天色还亮着、晚风刚好", "黄昏日落慢、傍晚吹着不冷不热的微风"),
        "evening": ("春夜不算冷、窗外淡淡夜色", "晚上屋里开着灯、外头夜风温和"),
        "late_night": ("春夜安静、窗外透着点润气", "深夜里安静下来、窗外偶尔有风声"),
    },
    "summer": {
        "dawn": ("夏晨亮得早、这会儿还带点清凉", "清早天光早就透进来、空气还没热起来"),
        "morning": ("上午天光亮堂、太阳已经升得老高", "上午暑气渐起、外头晃眼亮堂"),
        "afternoon": ("午后外面日头足、屋里空调/风扇歇不下来", "下午外头闷热耀眼、室内待着更凉快"),
        "dusk": ("夏夜前傍晚天暗得慢、暑气刚消一点", "傍晚六七点天边还泛着晚霞光、风热乎乎的"),
        "evening": ("夏夜亮灯后外头还有些余温、风比白天松些", "晚上外头虫声与人声散着、刚降下点热度"),
        "late_night": ("深夜暑气沉下去、屋里安静下来", "半夜里静悄悄的、空调声或夜风轻飘飘的"),
    },
    "early_autumn": {
        "dawn": ("秋晨天高气爽、晨风偏凉一点", "清早带点秋凉、天色清亮"),
        "morning": ("秋日清晨过后天色通透、晒着刚好", "上午天高云淡、风吹着爽利"),
        "afternoon": ("秋午后日头暖融融、一点不闷", "下午阳光斜照、空气干爽明亮"),
        "dusk": ("秋日傍晚天色落得快、晚风吹起略凉", "黄昏暮色起得早、天边清冷淡雅"),
        "evening": ("秋夜渐凉、路灯和屋里灯光照得暖融", "入夜外头秋风清冷、屋里亮着暖灯"),
        "late_night": ("秋深夜静、窗外微寒", "深夜万籁俱寂、夜风微凉"),
    },
}


def _seasonal_sky_and_atmosphere_phrase(
    logical_time: datetime | None,
    biographical_context: Mapping[str, object],
) -> str | None:
    """Return an objective sky-light and temperature atmosphere phrase for the local season and hour."""
    if logical_time is None:
        return None
    del biographical_context
    local_dt = logical_time.astimezone(ZoneInfo("Asia/Shanghai"))
    month = local_dt.month
    day = local_dt.day
    hour = local_dt.hour
    decade_label = "上旬" if day <= 10 else "中旬" if day <= 20 else "下旬"
    climate_key = (
        "late_autumn_winter"
        if month in (11, 12, 1, 2)
        else "spring"
        if month in (3, 4, 5)
        else "summer"
        if month in (6, 7, 8)
        else "early_autumn"
    )
    hour_band = (
        "dawn"
        if 5 <= hour < 8
        else "morning"
        if 8 <= hour < 12
        else "afternoon"
        if 12 <= hour < 16
        else "dusk"
        if 16 <= hour < 19
        else "evening"
        if 19 <= hour < 23
        else "late_night"
    )
    h_idx = (day + hour) % 2
    phrase = _ATMOSPHERE_BANDS[climate_key][hour_band][h_idx]
    return f"{month}月{decade_label}·{phrase}"


def _co_present_spatial_companion_phrase(
    logical_time: datetime | None,
    biographical_context: Mapping[str, object],
    coord_summaries: list[str],
) -> str | None:
    """Return a non-conversational co-presence ambient hint matching dorm/home schedules."""
    if logical_time is None:
        return None
    local_dt = logical_time.astimezone(ZoneInfo("Asia/Shanghai"))
    hour_float = local_dt.hour + local_dt.minute / 60.0
    raw_tags = biographical_context.get("current_residence_context_tags")
    tags = {t.strip() for t in raw_tags if isinstance(t, str) and t.strip()} if isinstance(raw_tags, list) else set()
    if "residence:family_home_jiaxing" in tags and 9.0 <= hour_float <= 20.0:
        return "白天爸妈通常在自家书店忙活（仅作空间背景）"
    if (
        "residence:campus_dorm" in tags
        or any("宿舍" in s or "四人间" in s for s in coord_summaries)
    ) and 18.5 <= hour_float <= 23.5:
        return "晚间室友通常也在宿舍里各忙各的（仅作空间背景）"
    return None


def _walking_in_ambient_scene(
    biographical_context: object,
    *,
    logical_time: datetime | None = None,
) -> str | None:
    if isinstance(biographical_context, list):
        biographical_context = next(
            (item for item in biographical_context if isinstance(item, Mapping)),
            None,
        )
    if not isinstance(biographical_context, Mapping):
        return None
    if biographical_context.get("privacy_class") == "withhold":
        return None
    raw_coords = biographical_context.get("settled_biographical_coordinates")
    coord_summaries: list[str] = []
    if isinstance(raw_coords, list):
        ordered_coords = sorted(
            (item for item in raw_coords if isinstance(item, Mapping)),
            key=lambda item: (
                0
                if "roommate" in str(item.get("coordinate_ref") or "")
                or "室友" in str(item.get("summary") or "")
                or "宿舍" in str(item.get("summary") or "")
                else 1
            ),
        )
        for item in ordered_coords:
            if item.get("privacy_class") == "withhold" or item.get("shared_in_chat") is False:
                continue
            coord_ref = str(item.get("coordinate_ref") or "").lower()
            category = str(item.get("category") or "").lower()
            summary = str(item.get("summary") or "").strip().rstrip("。；，")
            is_physical_scene = (
                category in {"residence", "environment", "roommate", "dorm"}
                or any(k in coord_ref for k in ("dorm", "residence"))
                or any(k in summary for k in ("同住", "四人间", "书桌", "床铺"))
            )
            if not is_physical_scene:
                continue
            if summary and not summary.startswith(("#", "{")):
                cleaned = summary.replace("。", "，").replace("；", "，")[:72]
                if cleaned not in coord_summaries:
                    coord_summaries.append(cleaned)
            if len(coord_summaries) >= 3:
                break
    raw_arcs = biographical_context.get("active_life_arcs")
    arc_summaries: list[str] = []
    if isinstance(raw_arcs, list):
        for item in raw_arcs:
            if (
                not isinstance(item, Mapping)
                or item.get("privacy_class") == "withhold"
                or item.get("shared_in_chat") is False
            ):
                continue
            summary = str(item.get("context_summary") or "").strip().rstrip("。；，")
            if not any(k in summary for k in ("桌", "宿舍", "房间", "窗", "床")):
                continue
            if summary and not summary.startswith(("#", "{")):
                cleaned = summary.replace("。", "，").replace("；", "，")[:72]
                if cleaned not in arc_summaries:
                    arc_summaries.append(cleaned)
            if len(arc_summaries) >= 1:
                break
    raw_tags = biographical_context.get("current_residence_context_tags")
    has_residence_and_season = (
        logical_time is not None
        and isinstance(biographical_context.get("season"), str)
        and bool(str(biographical_context.get("season")).strip())
        and isinstance(raw_tags, list)
        and any(isinstance(t, str) and t.strip() in _RESIDENCE_TAG_LABELS for t in raw_tags)
    )
    if not coord_summaries and not arc_summaries and not has_residence_and_season:
        return None
    scene_pieces: list[str] = []
    if isinstance(raw_tags, list):
        for tag in raw_tags:
            if isinstance(tag, str) and tag.strip():
                label = _RESIDENCE_TAG_LABELS.get(tag.strip())
                if label and label not in scene_pieces:
                    scene_pieces.append(label)
    season = biographical_context.get("season")
    season_label = _SEASON_LABELS.get(str(season).strip()) if isinstance(season, str) else None
    calendar_label = _calendar_day_phrase(logical_time, biographical_context)
    if calendar_label:
        scene_pieces.append(calendar_label)
    atmosphere_label = _seasonal_sky_and_atmosphere_phrase(logical_time, biographical_context)
    time_label = _time_of_day_phrase(logical_time)
    if atmosphere_label:
        if season_label and time_label:
            scene_pieces.append(f"{season_label}{time_label}（{atmosphere_label}）")
        else:
            scene_pieces.append(atmosphere_label)
    elif season_label and time_label:
        scene_pieces.append(f"{season_label}{time_label}")
    elif time_label:
        scene_pieces.append(time_label)
    elif season_label:
        scene_pieces.append(season_label)
    scene_pieces.extend(coord_summaries)
    co_present = _co_present_spatial_companion_phrase(
        logical_time,
        biographical_context,
        coord_summaries,
    )
    if co_present and co_present not in scene_pieces:
        scene_pieces.append(co_present)
    for arc in arc_summaries:
        if arc not in scene_pieces:
            scene_pieces.append(f"近期脉络：{arc}")
    if not scene_pieces:
        return None
    return "眼前环境余光：" + "，".join(scene_pieces)
