from __future__ import annotations

import calendar
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path
import re
from typing import Literal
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
_LOCAL_TZ = ZoneInfo("Asia/Shanghai")
_BIRTHDAY_PREDICATES: frozenset[str] = frozenset(
    {
        "birthday",
        "birth_date",
        "profile.birthday",
        "profile.birth_date",
        "identity.birthday",
        "identity.birth_date",
        "personal.birthday",
        "personal.birth_date",
    }
)
_MILESTONE_PREDICATES: frozenset[str] = frozenset(
    {
        "relationship.first_met",
        "relationship.first_contact",
        "relationship.anniversary",
    }
)
_ISO_DATE_RE = re.compile(r"\b(19\d{2}|20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})\b")
_MD_SLASH_RE = re.compile(r"(?<![0-9])(\d{1,2})[-/](\d{1,2})(?![0-9])")
_CN_YMD_RE = re.compile(r"(?:(19\d{2}|20\d{2})年)?(\d{1,2})月(\d{1,2})[日号]")
_COMPANION_BIRTHDAY_TEXT_RE = re.compile(
    r"生日(?:是|为|在)?\s*(?:(19\d{2}|20\d{2})年)?(\d{1,2})月(\d{1,2})[日号]"
)
_COUNTERPART_SELF_BIRTHDAY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?<![他她你妈爸父母姐哥弟妹友伴])我(?:自己)?(?:的)?生日(?:是|在|就是|为)?\s*"
        r"(?:(19\d{2}|20\d{2})年)?(\d{1,2})月(\d{1,2})[日号]"
    ),
    re.compile(
        r"(?<![他她你妈爸父母姐哥弟妹友伴])我(?:自己)?(?:是)?\s*"
        r"(?:(19\d{2}|20\d{2})年)?(\d{1,2})月(\d{1,2})[日号](?:过)?生日"
    ),
    re.compile(
        r"(?:(19\d{2}|20\d{2})年)?(\d{1,2})月(\d{1,2})[日号](?:就是|是)?我(?:自己)?(?:的)?生日"
    ),
    re.compile(
        r"(?<![他她你妈爸父母姐哥弟妹友伴])我(?:是)?\s*"
        r"(?:(19\d{2}|20\d{2})年)(\d{1,2})月(\d{1,2})[日号](?:出生|生)"
    ),
    re.compile(
        r"(?<![他她你妈爸父母姐哥弟妹友伴])我(?:自己)?(?:的)?生日(?:是|在|就是|为)?\s*"
        r"(19\d{2}|20\d{2})-(\d{1,2})-(\d{1,2})"
    ),
)
_COUNTERPART_UNDERSTANDING_BIRTHDAY_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(
        r"(?:他|对方|Geoff)(?:的)?生日(?:是|在|就是|为)?\s*"
        r"(?:(19\d{2}|20\d{2})年)?(\d{1,2})月(\d{1,2})[日号]"
    ),
    re.compile(
        r"(?:他|对方|Geoff)(?:是)?\s*"
        r"(?:(19\d{2}|20\d{2})年)?(\d{1,2})月(\d{1,2})[日号](?:过)?生日"
    ),
    re.compile(
        r"(?:(19\d{2}|20\d{2})年)?(\d{1,2})月(\d{1,2})[日号](?:就是|是)(?:他|对方|Geoff)(?:的)?生日"
    ),
    re.compile(
        r"(?:他|对方|Geoff)(?:的)?生日(?:是|在|就是|为)?\s*"
        r"(19\d{2}|20\d{2})-(\d{1,2})-(\d{1,2})"
    ),
)
_UNCERTAIN_BIRTHDAY_MARKERS: tuple[str, ...] = (
    "不知道",
    "不清楚",
    "没说",
    "没提过",
    "忘了",
    "记不清",
    "是不是",
    "猜",
    "大概",
    "好像",
    "可能",
    "不是",
)


@dataclass(frozen=True, slots=True)
class PersonalSpecialDateCue:
    kind: Literal["companion_birthday", "counterpart_birthday", "relationship_milestone"]
    days_until: int
    month: int
    day: int
    label_zh: str
    advisory_en: str
    source_kind: str


def _valid_md(month: int, day: int) -> bool:
    if not (1 <= month <= 12):
        return False
    max_day = 29 if month == 2 else calendar.monthrange(2024, month)[1]
    return 1 <= day <= max_day


def _safe_date(year: int, month: int, day: int) -> date:
    clamped_day = min(day, calendar.monthrange(year, month)[1])
    return date(year, month, clamped_day)


def _add_calendar_months(start: date, months: int) -> date:
    total = (start.month - 1) + months
    year = start.year + (total // 12)
    month = (total % 12) + 1
    return _safe_date(year, month, start.day)


def _days_until_annual_md(today: date, month: int, day: int) -> tuple[int, date]:
    candidate = _safe_date(today.year, month, day)
    if candidate < today:
        candidate = _safe_date(today.year + 1, month, day)
    return ((candidate - today).days, candidate)


def _read_attr_or_key(obj: object, key: str, default: object = None) -> object:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _to_local_date(value: object) -> date | None:
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.utcoffset() is not None:
            return value.astimezone(_LOCAL_TZ).date()
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        parsed_dt = _instant(raw)
        if parsed_dt is not None:
            return parsed_dt.astimezone(_LOCAL_TZ).date()
        m_iso = _ISO_DATE_RE.search(raw)
        if m_iso:
            yr, mo, dy = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
            if _valid_md(mo, dy):
                return _safe_date(yr, mo, dy)
    return None


def _parse_explicit_ymd_or_md(value: object) -> tuple[int | None, int, int] | None:
    if isinstance(value, datetime):
        d = _to_local_date(value)
        return (d.year, d.month, d.day) if d is not None else None
    if isinstance(value, date):
        return (value.year, value.month, value.day)
    if isinstance(value, Mapping):
        for k in ("birth_date", "birthday", "date", "text", "summary", "value"):
            if k in value and value[k] is not None:
                parsed = _parse_explicit_ymd_or_md(value[k])
                if parsed is not None:
                    return parsed
        return None
    if not isinstance(value, str):
        return None
    raw = value.strip()
    if not raw:
        return None
    m_iso = _ISO_DATE_RE.search(raw)
    if m_iso:
        yr, mo, dy = int(m_iso.group(1)), int(m_iso.group(2)), int(m_iso.group(3))
        if _valid_md(mo, dy):
            return (yr, mo, dy)
    m_cn = _CN_YMD_RE.search(raw)
    if m_cn:
        yr = int(m_cn.group(1)) if m_cn.group(1) else None
        mo, dy = int(m_cn.group(2)), int(m_cn.group(3))
        if _valid_md(mo, dy):
            return (yr, mo, dy)
    m_md = _MD_SLASH_RE.fullmatch(raw)
    if m_md:
        mo, dy = int(m_md.group(1)), int(m_md.group(2))
        if _valid_md(mo, dy):
            return (None, mo, dy)
    return None


@lru_cache(maxsize=1)
def _load_seed_biographical_birth_date() -> tuple[str, date] | None:
    """Read verified (document_hash, birth_date) from configs/world_seed.yaml."""
    try:
        seed_path = Path(__file__).resolve().parents[5] / "configs" / "world_seed.yaml"
        if not seed_path.is_file():
            return None
        from ...biographical_lifecycle import BiographicalLifecycleCatalog

        catalog = BiographicalLifecycleCatalog.from_yaml(
            path=seed_path,
            timezone_name="Asia/Shanghai",
        )
        doc = getattr(catalog, "_document", None)
        if doc is None or not isinstance(getattr(doc, "birth_date", None), date):
            return None
        return (catalog.document_hash, doc.birth_date)
    except Exception:
        return None


def _verified_seed_birth_date_for_bio_ref(bio: Mapping[str, object]) -> date | None:
    seed_info = _load_seed_biographical_birth_date()
    if seed_info is None:
        return None
    seed_hash, seed_birth = seed_info
    for key in ("reviewed_timeline_ref", "biography_id"):
        raw_ref = bio.get(key)
        if not isinstance(raw_ref, str) or not raw_ref.strip():
            continue
        digest_part = raw_ref.strip().rsplit(":", 1)[-1]
        if digest_part == seed_hash:
            return seed_birth
    return None


def _unwrap_biographical_context(
    biographical_context: Mapping[str, object] | Sequence[object] | None,
) -> Mapping[str, object] | None:
    if isinstance(biographical_context, Mapping):
        bio: Mapping[str, object] | None = biographical_context
    elif isinstance(biographical_context, Sequence) and not isinstance(
        biographical_context, (str, bytes)
    ):
        bio = next(
            (item for item in biographical_context if isinstance(item, Mapping)),
            None,
        )
    else:
        bio = None
    if bio is None or bio.get("privacy_class") == "withhold":
        return None
    return bio


def _extract_fact_record(fact: object) -> dict[str, object] | None:
    values = _read_attr_or_key(fact, "values")
    source = values if values is not None else fact
    status = _read_attr_or_key(source, "status")
    if status is not None and status != "active":
        return None
    privacy = _read_attr_or_key(source, "privacy_class") or _read_attr_or_key(
        source, "privacy_ceiling"
    )
    if privacy == "withhold":
        return None
    subject_ref = str(_read_attr_or_key(source, "subject_ref") or "").strip()
    predicate_code = str(_read_attr_or_key(source, "predicate_code") or "").strip()
    raw_value = _read_attr_or_key(source, "value")
    raw_text = str(
        _read_attr_or_key(source, "source_excerpt")
        or _read_attr_or_key(source, "text")
        or (raw_value.get("text") if isinstance(raw_value, Mapping) else "")
        or ""
    ).strip()
    committed_at = (
        _read_attr_or_key(fact, "committed_at")
        or _read_attr_or_key(fact, "occurred_at")
        or _read_attr_or_key(fact, "updated_at")
        or _read_attr_or_key(source, "occurred_at")
    )
    return {
        "subject_ref": subject_ref,
        "predicate_code": predicate_code,
        "value": raw_value,
        "text": raw_text,
        "committed_at": committed_at,
    }


def _clause_contains_uncertainty(text: str, match_start: int, match_end: int) -> bool:
    clause_start = match_start
    while clause_start > 0 and text[clause_start - 1] not in "，,。；;！？?!\n":
        clause_start -= 1
    clause_end = match_end
    while clause_end < len(text) and text[clause_end] not in "，,。；;！？?!\n":
        clause_end += 1
    clause = text[clause_start:clause_end]
    return any(marker in clause for marker in _UNCERTAIN_BIRTHDAY_MARKERS)


def _extract_companion_birthday(
    *,
    bio: Mapping[str, object] | None,
    identity_frame: object | None,
    facts: Sequence[object] | None,
) -> tuple[int, int, str] | None:
    if bio is not None:
        for key in ("birth_date", "birthday", "companion_birth_date"):
            parsed = _parse_explicit_ymd_or_md(bio.get(key))
            if parsed is not None:
                return (parsed[1], parsed[2], "biographical_context")
    if identity_frame is not None:
        if isinstance(identity_frame, Mapping):
            ident = identity_frame.get("identity")
            if isinstance(ident, Mapping):
                parsed = _parse_explicit_ymd_or_md(
                    ident.get("birthday") or ident.get("birth_date")
                )
                if parsed is not None:
                    return (parsed[1], parsed[2], "identity_frame")
            parsed_top = _parse_explicit_ymd_or_md(
                identity_frame.get("birthday") or identity_frame.get("birth_date")
            )
            if parsed_top is not None:
                return (parsed_top[1], parsed_top[2], "identity_frame")
        stable_facts = _read_attr_or_key(identity_frame, "stable_identity_facts")
        if isinstance(stable_facts, Sequence) and not isinstance(stable_facts, (str, bytes)):
            for line in stable_facts:
                if not isinstance(line, str) or "生日" not in line:
                    continue
                m_cn = _COMPANION_BIRTHDAY_TEXT_RE.search(line)
                if m_cn:
                    mo, dy = int(m_cn.group(2)), int(m_cn.group(3))
                    if _valid_md(mo, dy):
                        return (mo, dy, "identity_frame")
                m_iso = _ISO_DATE_RE.search(line)
                if m_iso:
                    mo, dy = int(m_iso.group(2)), int(m_iso.group(3))
                    if _valid_md(mo, dy):
                        return (mo, dy, "identity_frame")
    if bio is not None:
        seed_birth = _verified_seed_birth_date_for_bio_ref(bio)
        if seed_birth is not None:
            return (seed_birth.month, seed_birth.day, "biographical_context")
    if facts:
        for fact in facts:
            rec = _extract_fact_record(fact)
            if rec is None:
                continue
            subj = str(rec["subject_ref"])
            pred = str(rec["predicate_code"]).lower()
            if subj in {"agent:companion", "companion"} and (
                pred in _BIRTHDAY_PREDICATES or pred.endswith((".birthday", ".birth_date"))
            ):
                parsed = _parse_explicit_ymd_or_md(rec["value"]) or _parse_explicit_ymd_or_md(
                    rec["text"]
                )
                if parsed is not None:
                    return (parsed[1], parsed[2], "companion_fact")
    return None


def _extract_counterpart_birthday(
    *,
    bio: Mapping[str, object] | None,
    facts: Sequence[object] | None,
    memory_understandings: Sequence[object] | None,
) -> tuple[int, int, str] | None:
    if bio is not None:
        for key in ("counterpart_birth_date", "counterpart_birthday"):
            parsed = _parse_explicit_ymd_or_md(bio.get(key))
            if parsed is not None:
                return (parsed[1], parsed[2], "biographical_context")
    if facts:
        # Pass 1: explicit birthday predicate on active counterpart fact
        for fact in facts:
            rec = _extract_fact_record(fact)
            if rec is None:
                continue
            subj = str(rec["subject_ref"])
            if not subj.startswith(("user:", "counterpart")):
                continue
            pred = str(rec["predicate_code"]).lower()
            if pred in _BIRTHDAY_PREDICATES or pred.endswith((".birthday", ".birth_date")):
                parsed = _parse_explicit_ymd_or_md(rec["value"]) or _parse_explicit_ymd_or_md(
                    rec["text"]
                )
                if parsed is not None:
                    return (parsed[1], parsed[2], "counterpart_fact")
        # Pass 2: explicit self-declared birthday in active counterpart fact excerpt
        for fact in facts:
            rec = _extract_fact_record(fact)
            if rec is None:
                continue
            subj = str(rec["subject_ref"])
            if not subj.startswith(("user:", "counterpart")):
                continue
            text = str(rec["text"])
            if not text or ("生日" not in text and "出生" not in text):
                continue
            for pat in _COUNTERPART_SELF_BIRTHDAY_PATTERNS:
                m = pat.search(text)
                if m and not _clause_contains_uncertainty(text, m.start(), m.end()):
                    mo, dy = int(m.group(2)), int(m.group(3))
                    if _valid_md(mo, dy):
                        return (mo, dy, "counterpart_fact")
    if memory_understandings:
        for mu in memory_understandings:
            if not isinstance(mu, Mapping) and not hasattr(mu, "summary"):
                continue
            status = _read_attr_or_key(mu, "status")
            if status not in {None, "active"}:
                continue
            privacy = _read_attr_or_key(mu, "privacy_class") or _read_attr_or_key(
                mu, "privacy_ceiling"
            )
            if privacy == "withhold":
                continue
            facet = str(_read_attr_or_key(mu, "facet") or "").strip().lower()
            if facet.startswith(("shared_wishlist", "wishlist", "personal_longing", "longing")):
                continue
            summary = str(_read_attr_or_key(mu, "summary") or "").strip()
            if not summary or "生日" not in summary:
                continue
            for pat in _COUNTERPART_UNDERSTANDING_BIRTHDAY_PATTERNS:
                m = pat.search(summary)
                if m and not _clause_contains_uncertainty(summary, m.start(), m.end()):
                    mo, dy = int(m.group(2)), int(m.group(3))
                    if _valid_md(mo, dy):
                        return (mo, dy, "memory_understanding")
    return None


def _extract_first_contact_date(
    *,
    bio: Mapping[str, object] | None,
    facts: Sequence[object] | None,
    first_contact_at: datetime | date | str | None,
    committed_world_event_refs: Sequence[object] | None,
    message_observations: Sequence[object] | None,
) -> tuple[date, str] | None:
    if first_contact_at is not None:
        explicit = _to_local_date(first_contact_at)
        if explicit is not None:
            return (explicit, "first_contact_at")
    if bio is not None:
        for key in ("first_contact_date", "first_met_date", "relationship_started_at"):
            d = _to_local_date(bio.get(key))
            if d is not None:
                return (d, "biographical_context")
    if facts:
        for fact in facts:
            rec = _extract_fact_record(fact)
            if rec is None:
                continue
            pred = str(rec["predicate_code"]).lower()
            if pred in _MILESTONE_PREDICATES:
                parsed = _parse_explicit_ymd_or_md(rec["value"]) or _parse_explicit_ymd_or_md(
                    rec["text"]
                )
                if parsed is not None and parsed[0] is not None:
                    return (_safe_date(parsed[0], parsed[1], parsed[2]), "committed_fact")
    observed_dates: list[date] = []
    if facts:
        for fact in facts:
            rec = _extract_fact_record(fact)
            if rec is None:
                continue
            subj = str(rec["subject_ref"])
            if not subj.startswith(("user:", "counterpart")):
                continue
            d = _to_local_date(rec["committed_at"])
            if d is not None:
                observed_dates.append(d)
    if message_observations and committed_world_event_refs:
        inbound_event_ids = {
            str(_read_attr_or_key(obs, "source_event_id") or "").strip()
            for obs in message_observations
            if not str(_read_attr_or_key(obs, "actor") or "").startswith(("agent:", "system:"))
        }
        inbound_event_ids.discard("")
        if inbound_event_ids:
            for ref in committed_world_event_refs:
                eid = str(_read_attr_or_key(ref, "event_id") or "").strip()
                if eid in inbound_event_ids:
                    d = _to_local_date(_read_attr_or_key(ref, "logical_time"))
                    if d is not None:
                        observed_dates.append(d)
    if observed_dates:
        return (min(observed_dates), "committed_history")
    return None


def _relative_day_prefix_zh(days_until: int) -> str:
    if days_until == 0:
        return ""
    if days_until == 1:
        return "明天"
    if days_until == 2:
        return "后天"
    return f"{days_until}天后"


def _relative_day_suffix_en(days_until: int) -> str:
    if days_until == 0:
        return "today"
    if days_until == 1:
        return "tomorrow"
    return f"in {days_until}d"


def extract_personal_special_date_cues(
    logical_time: datetime | None,
    *,
    biographical_context: Mapping[str, object] | Sequence[object] | None = None,
    facts: Sequence[object] | None = None,
    memory_understandings: Sequence[object] | None = None,
    identity_frame: object | None = None,
    first_contact_at: datetime | date | str | None = None,
    committed_world_event_refs: Sequence[object] | None = None,
    message_observations: Sequence[object] | None = None,
    lookahead_days: int = 2,
) -> tuple[PersonalSpecialDateCue, ...]:
    """Return strictly source-grounded personal/dyadic special dates within [0, lookahead_days].

    Zero fabricated dates: emits cues only when verified against biographical context,
    identity frame, committed active counterpart facts/understandings, or verified
    first-contact history. Strictly timing evidence; never prescribes greetings.
    """
    if logical_time is None:
        return ()
    window = max(0, min(int(lookahead_days), 3))
    today = (
        logical_time.astimezone(_LOCAL_TZ).date()
        if logical_time.tzinfo is not None and logical_time.utcoffset() is not None
        else logical_time.date()
    )
    bio = _unwrap_biographical_context(biographical_context)
    cues: list[PersonalSpecialDateCue] = []

    comp_bday = _extract_companion_birthday(
        bio=bio,
        identity_frame=identity_frame,
        facts=facts,
    )
    if comp_bday is not None:
        mo, dy, src = comp_bday
        days_until, _target = _days_until_annual_md(today, mo, dy)
        if 0 <= days_until <= window:
            prefix = _relative_day_prefix_zh(days_until)
            rel_en = _relative_day_suffix_en(days_until)
            cues.append(
                PersonalSpecialDateCue(
                    kind="companion_birthday",
                    days_until=days_until,
                    month=mo,
                    day=dy,
                    label_zh=f"{prefix}自己生日",
                    advisory_en=f"her birthday {rel_en} ({mo:02d}-{dy:02d})",
                    source_kind=src,
                )
            )

    cp_bday = _extract_counterpart_birthday(
        bio=bio,
        facts=facts,
        memory_understandings=memory_understandings,
    )
    if cp_bday is not None:
        mo, dy, src = cp_bday
        days_until, _target = _days_until_annual_md(today, mo, dy)
        if 0 <= days_until <= window:
            prefix = _relative_day_prefix_zh(days_until)
            rel_en = _relative_day_suffix_en(days_until)
            cues.append(
                PersonalSpecialDateCue(
                    kind="counterpart_birthday",
                    days_until=days_until,
                    month=mo,
                    day=dy,
                    label_zh=f"{prefix}他生日",
                    advisory_en=f"counterpart birthday {rel_en} ({mo:02d}-{dy:02d})",
                    source_kind=src,
                )
            )

    first_contact = _extract_first_contact_date(
        bio=bio,
        facts=facts,
        first_contact_at=first_contact_at,
        committed_world_event_refs=committed_world_event_refs,
        message_observations=message_observations,
    )
    if first_contact is not None:
        fc_date, src = first_contact
        if today > fc_date:
            half_year = _add_calendar_months(fc_date, 6)
            hy_days = (half_year - today).days
            if 0 <= hy_days <= window:
                prefix = _relative_day_prefix_zh(hy_days)
                rel_en = _relative_day_suffix_en(hy_days)
                cues.append(
                    PersonalSpecialDateCue(
                        kind="relationship_milestone",
                        days_until=hy_days,
                        month=half_year.month,
                        day=half_year.day,
                        label_zh=f"{prefix}认识满半年",
                        advisory_en=(
                            f"6-month acquaintance mark {rel_en} "
                            f"({half_year.month:02d}-{half_year.day:02d})"
                        ),
                        source_kind=src,
                    )
                )
            else:
                ann_days, target_date = _days_until_annual_md(today, fc_date.month, fc_date.day)
                years = target_date.year - fc_date.year
                if years >= 1 and 0 <= ann_days <= window:
                    prefix = _relative_day_prefix_zh(ann_days)
                    rel_en = _relative_day_suffix_en(ann_days)
                    zh_yr = "一周年" if years == 1 else f"{years}周年"
                    cues.append(
                        PersonalSpecialDateCue(
                            kind="relationship_milestone",
                            days_until=ann_days,
                            month=fc_date.month,
                            day=fc_date.day,
                            label_zh=f"{prefix}认识满{zh_yr}",
                            advisory_en=(
                                f"{years}y since first contact {rel_en} "
                                f"({fc_date.month:02d}-{fc_date.day:02d})"
                            ),
                            source_kind=src,
                        )
                    )

    kind_order = {
        "companion_birthday": 0,
        "counterpart_birthday": 1,
        "relationship_milestone": 2,
    }
    cues.sort(key=lambda c: (c.days_until, kind_order[c.kind]))
    return tuple(cues)


def _calendar_day_phrase(
    logical_time: datetime | None,
    biographical_context: Mapping[str, object] | Sequence[object] | None = None,
    *,
    facts: Sequence[object] | None = None,
    memory_understandings: Sequence[object] | None = None,
    identity_frame: object | None = None,
    first_contact_at: datetime | date | str | None = None,
) -> str | None:
    """Render local calendar date, weekday, holiday rhythm, exam-week, and sparse personal dates."""
    if logical_time is None:
        return None
    local_dt = logical_time.astimezone(_LOCAL_TZ)
    wd = local_dt.weekday()
    base = f"{local_dt.month}月{local_dt.day}日{_WEEKDAY_CN[wd]}"
    notes: list[str] = []
    hol = _CALENDAR_HOLIDAY_LABELS.get((local_dt.month, local_dt.day))
    if hol:
        notes.append(hol)
    personal_cues = extract_personal_special_date_cues(
        logical_time,
        biographical_context=biographical_context,
        facts=facts,
        memory_understandings=memory_understandings,
        identity_frame=identity_frame,
        first_contact_at=first_contact_at,
        lookahead_days=2,
    )
    for cue in personal_cues[:2]:
        if cue.label_zh not in notes:
            notes.append(cue.label_zh)
    bio = _unwrap_biographical_context(biographical_context)
    if isinstance(bio, Mapping):
        cal_tags = bio.get("calendar_context_tags")
        if isinstance(cal_tags, (list, tuple)):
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
    cap = 4 if personal_cues else 3
    if notes:
        return f"{base}（{'、'.join(notes[:cap])}）"
    return base
_ATMOSPHERE_BANDS: dict[str, dict[str, tuple[str, str]]] = {
    "late_autumn_winter": {
        "dawn": ("大清早天刚亮，外面挺冷", "清晨窗外刚亮，空气发凉"),
        "morning": ("上午天色亮堂，外面微凉", "上午外头凉飕飕的，光线清楚"),
        "afternoon": ("午后太阳温和", "下午天色晴朗，带点凉意"),
        "dusk": ("深秋入冬傍晚天黑得早，外面风有点凉", "傍晚天暗得快，外面已经亮路灯了"),
        "evening": ("天黑透了，外面起风偏凉，屋里开着灯", "晚上外头起风偏凉，屋里暖和点"),
        "late_night": ("夜深挺安静，外面偏凉", "半夜外面静悄悄的，挺凉"),
    },
    "spring": {
        "dawn": ("清早空气带点潮气，天刚透亮", "大清早天亮得早，风还算温和"),
        "morning": ("春天上午天色挺亮，风不硬", "上午太阳晒着舒服，空气松快"),
        "afternoon": ("春日下午太阳暖洋洋的", "午后微风软软的，光线亮堂"),
        "dusk": ("春天傍晚天还亮着，风吹着刚好", "傍晚天暗得慢，外面风不冷不热"),
        "evening": ("春夜不算冷，外面天暗下来了", "晚上屋里开着灯，外头风挺温和"),
        "late_night": ("夜里静下来了，外面带点潮气", "半夜挺安静，窗外偶尔有点风声"),
    },
    "summer": {
        "dawn": ("夏天清早天亮得早，这会儿还不算热", "大清早天早亮了，空气还没晒热"),
        "morning": ("上午天色很亮，太阳升得老高", "上午热气慢慢起来了，外面晃眼"),
        "afternoon": ("午后外面太阳毒，屋里得开空调或风扇", "下午外头闷热晃眼，室内待着凉快些"),
        "dusk": ("夏天傍晚天暗得慢，热气刚散一点", "傍晚六七点天还亮着，风还是热的"),
        "evening": ("晚上亮灯后外头还有点热，风比白天松点", "晚上外面人声散着，温度刚降下来一点"),
        "late_night": ("半夜热气沉下去了，屋里安静下来", "半夜静悄悄的，空调或小风吹着"),
    },
    "early_autumn": {
        "dawn": ("清早天挺清亮，风带点凉意", "大清早有点秋凉，天色清楚"),
        "morning": ("上午天气清爽，晒太阳刚好", "上午天色敞亮，风吹着舒服"),
        "afternoon": ("秋下午太阳暖融融的，不闷", "下午太阳斜晒着，空气干爽"),
        "dusk": ("秋天傍晚天暗得快，风吹着略凉", "傍晚天暗得早，外头有点凉意"),
        "evening": ("秋夜偏凉，外面亮着路灯、屋里开着灯", "入夜外头风凉，屋里暖和点"),
        "late_night": ("夜深挺安静，外面有点凉", "半夜静悄悄的，风偏凉"),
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
    facts: Sequence[object] | None = None,
    memory_understandings: Sequence[object] | None = None,
    identity_frame: object | None = None,
    first_contact_at: datetime | date | str | None = None,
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
    calendar_label = _calendar_day_phrase(
        logical_time,
        biographical_context,
        facts=facts,
        memory_understandings=memory_understandings,
        identity_frame=identity_frame,
        first_contact_at=first_contact_at,
    )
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
