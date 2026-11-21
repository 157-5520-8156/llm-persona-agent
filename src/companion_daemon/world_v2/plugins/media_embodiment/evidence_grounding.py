"""Deterministic, source-bound visual evidence grounding for living photos.

Extracts grounded location, environment, visible objects, and partial-frame cues
strictly from already-committed world consequence / activity prose and
situational context inside an ``ImageEvidenceDeclared`` envelope — NEVER
fabricating weather, lighting, objects, or locations absent from the source text.

Also detects non-visual administrative schedules and raw JSON chat transcripts
(such as annual store planning notices or ``npc_statement`` group-chat blobs)
so they are never misclassified as photographable lived scenes.
"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import re
from typing import Mapping, Sequence


_NON_VISUAL_SCHEDULE_MARKERS: tuple[str, ...] = (
    "这是客观安排，不证明角色参加、完成或同意了其中的活动",
    "规划期间：",
    "以下阶段替代对应日期的普通周安排",
    "无列出课程的阶段不安排周期课程",
    "本版为滚动续发",
    "经营季安排",
    "具体时段已细化至",
)

_NON_VISUAL_JSON_KINDS: frozenset[str] = frozenset(
    {
        "npc_statement",
        "chat_statement",
        "group_message",
        "schedule_notice",
        "calendar_plan",
    }
)

# Concrete physical place descriptors -> (slug, kind, publicness, mirror_available_hint)
_LOCATION_PATTERNS: tuple[tuple[tuple[str, ...], str, str, str, bool | None], ...] = (
    (("宿舍", "寝室", "床铺", "床边"), "dorm-room", "dorm_room", "private", False),
    (("水房", "开水房"), "water-room", "dorm_water_room", "semi_public", False),
    (("教室", "课堂", "讲台", "教学楼", "机房", "黑板", "全班", "讲师", "教员", "授课人"), "classroom", "classroom", "semi_public", False),
    (("图书馆", "阅览室", "自习室"), "library", "library", "public", False),
    (("走廊", "楼道", "门厅", "楼梯间", "公告栏", "门檐"), "campus-hallway", "campus_hallway", "semi_public", False),
    (("食堂", "餐厅", "餐馆", "小馆", "包子铺", "面馆"), "dining", "dining_hall", "public", False),
    (("咖啡馆", "咖啡店", "奶茶店", "茶馆"), "cafe", "cafe", "public", False),
    (("书店", "旧书市场", "书市", "书摊"), "bookstore", "bookstore", "public", False),
    (("操场", "体育场", "河边", "市集", "公园", "林荫道", "小路", "街道", "街头", "路边", "校门"), "outdoor-walk", "outdoor_campus_or_street", "public", False),
    (("家里", "客厅", "卧室", "阳台", "书房", "厨房"), "home", "home", "private", None),
    (("地铁", "公交", "火车", "站台", "车厢"), "transit", "transit", "public", False),
    (("洗手间", "卫生间", "试衣间", "镜子"), "mirror-room", "mirror_space", "private", True),
)

# Weather cues: ONLY matched when explicitly present in source prose
_WEATHER_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("雷雨", "暴雨", "大雨"), "雷雨天气"),
    (("雨幕", "雨仍在下", "雨没有变大", "下雨", "小雨", "细雨", "淋雨", "等雨", "雨天", "雨后"), "阴雨天，带雨水痕迹"),
    (("下雪", "雪花", "积雪"), "雪天"),
    (("烈日", "艳阳", "大太阳"), "晴朗强日光"),
    (("阳光", "晴天", "晴朗", "放晴", "日照"), "晴朗自然光"),
    (("阴天", "多云", "乌云", "天阴"), "阴天柔和漫射光"),
    (("凉下来的风", "风吹", "起风", "秋风", "晚风", "微风"), "有风的天气"),
)

# Lighting cues: ONLY matched when explicitly present in source prose
_LIGHT_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("台灯", "夜灯", "床头灯"), "室内暖色台灯光线"),
    (("窗光", "靠窗", "窗边", "窗外"), "靠窗自然侧光"),
    (("亮着灯", "教室里灯", "灯光", "日光灯", "白炽灯"), "室内顶灯照明"),
    (("夕阳", "晚霞", "黄昏", "傍晚", "日落"), "傍晚低角度暖光"),
    (("深夜", "夜里", "晚间", "晚上", "夜晚", "熄灭后的暗"), "夜间室内外弱光"),
    (("清晨", "早上", "早晨", "上午"), "上午自然日光"),
    (("中午", "午后", "下午"), "午后自然光线"),
)

# Concrete photographable physical objects: (tokens, slug, kind, handheld_body_region)
_OBJECT_RULES: tuple[tuple[tuple[str, ...], str, str, str | None], ...] = (
    (("黑板", "板书", "粉笔"), "blackboard", "blackboard", None),
    (("照片册", "相册", "图册"), "photo-album", "book_or_album", "hand"),
    (("讲义", "对照材料", "资料", "试卷", "习题"), "handout", "paper_handout", "hand"),
    (("投影仪", "投影", "幕布", "数据线"), "projector", "classroom_projector", None),
    (("磁带", "录音机", "录音"), "tape-recorder", "audio_equipment", None),
    (("值日表", "分组表", "公告栏", "通知单", "登记本"), "notice-or-roster", "paper_notice", "hand"),
    (("笔记本电脑", "电脑", "屏幕"), "laptop", "laptop", None),
    (("笔记本", "本子", "笔记", "稿纸", "草稿"), "notebook", "notebook", "hand"),
    (("书包", "帆布包", "背包", "手提袋"), "bag", "bag", "shoulder"),
    (("伞", "雨伞"), "umbrella", "umbrella", "hand"),
    (("梧桐落叶", "落叶", "银杏", "树叶"), "fallen-leaves", "natural_ground_detail", None),
    (("暖瓶", "热水壶", "水壶", "保温杯", "水杯", "杯子"), "flask-or-cup", "drinkware", "hand"),
    (("咖啡", "拿铁", "美式", "奶茶", "热茶", "茶杯", "汽水"), "drink", "drink", "hand"),
    (("面", "饭", "包子", "面包", "点心", "蛋糕", "水果", "橘子", "餐盘", "饭盒"), "food", "food", "hand"),
    (("台灯", "夜灯"), "desk-lamp", "lamp", None),
    (("推车", "清运车"), "cart", "utility_cart", None),
    (("书", "旧书", "散文集", "诗集", "随笔", "课本", "教材"), "book", "book", "hand"),
    (("花", "向日葵", "花束", "盆栽"), "flowers", "plant_or_flowers", "hand"),
    (("猫", "小猫", "小狗", "狗"), "animal", "animal", None),
    (("耳机", "手机"), "personal-device", "personal_device", "hand"),
    (("外套", "围巾", "毛衣", "秋衣", "晾衣杆"), "garment", "clothing", "shoulder"),
    (("课桌", "书桌", "桌子", "讲台"), "desk", "desk", None),
)

_RESIDENCE_REGION_MAP: dict[str, str] = {
    "residence:shanghai": "上海",
    "residence:jiaxing": "嘉兴",
    "residence:beijing": "北京",
    "residence:hangzhou": "杭州",
}

_CLAUSE_SPLIT_RE = re.compile(r"[。！？!?；;\n]+")


@dataclass(frozen=True, slots=True)
class GroundedVisualExtraction:
    photographable: bool
    rejection_reason: str | None
    location: dict[str, object] | None
    environment: dict[str, object] | None
    objects: tuple[dict[str, object], ...]
    body_detail: dict[str, str] | None
    richness_bp: int
    visual_cues: tuple[str, ...]
    suggested_ecology_category: str | None


def extract_prose_from_source_text(text: object) -> str:
    """Return normalized human-readable prose from raw or world-consequence text."""
    if not isinstance(text, str):
        return ""
    stripped = text.strip()
    if not stripped:
        return ""
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            if parsed.get("contract") in {"world-consequence.2", "world-consequence.3"}:
                attempt = parsed.get("authorized_attempt_result")
                attempt_text = (
                    attempt.get("text", "").strip()
                    if isinstance(attempt, dict) and isinstance(attempt.get("text"), str)
                    else ""
                )
                env_text = (
                    parsed.get("environment_text", "").strip()
                    if isinstance(parsed.get("environment_text"), str)
                    else ""
                )
                stripped = attempt_text or env_text or ""
            elif parsed.get("kind") in _NON_VISUAL_JSON_KINDS:
                return ""
    return " ".join(stripped.split()).strip()


def is_non_visual_source_text(text: object) -> tuple[bool, str | None]:
    """Identify administrative schedules or chat-JSON blobs that are not visual scenes."""
    if not isinstance(text, str):
        return False, None
    stripped = text.strip()
    if not stripped:
        return True, "empty_source_text"
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, dict):
            kind = parsed.get("kind")
            if isinstance(kind, str) and kind in _NON_VISUAL_JSON_KINDS:
                return True, f"non_visual_json:{kind}"
            if parsed.get("claim_authority") == "speaker_report_only":
                return True, "speaker_report_only_chat"
            if parsed.get("contract") in {"world-consequence.2", "world-consequence.3"}:
                prose = extract_prose_from_source_text(stripped)
                return is_non_visual_source_text(prose)
    marker_hits = sum(1 for marker in _NON_VISUAL_SCHEDULE_MARKERS if marker in stripped)
    if marker_hits >= 2:
        return True, "abstract_schedule_notice"
    if "这是客观安排，不证明角色参加、完成或同意了其中的活动" in stripped:
        return True, "abstract_schedule_notice"
    return False, None


def _source_text_from_evidence(evidence: Mapping[str, object]) -> tuple[str, str]:
    """Return (raw_primary_text, normalized_prose) from an image_evidence mapping."""
    parts: list[str] = []
    raw_first = ""
    activity = evidence.get("activity")
    if isinstance(activity, Mapping):
        desc = activity.get("description")
        if isinstance(desc, str) and desc.strip():
            raw_first = raw_first or desc.strip()
            prose = extract_prose_from_source_text(desc)
            if prose:
                parts.append(prose)
    for field in ("summary", "outcome"):
        val = evidence.get(field)
        if isinstance(val, str) and val.strip():
            raw_first = raw_first or val.strip()
            prose = extract_prose_from_source_text(val)
            if prose and prose not in parts:
                parts.append(prose)
    return raw_first, " ".join(parts).strip()


def _best_clause(prose: str, tokens: Sequence[str], *, limit: int = 72) -> str:
    clauses = [item.strip() for item in _CLAUSE_SPLIT_RE.split(prose) if item.strip()]
    for clause in clauses:
        if any(token in clause for token in tokens):
            # Strip trailing boilerplate disclaimers if attached
            cleaned = re.sub(
                r"这是(?:教室外部环境的客观进程|课后外部的另一种客观走向).*$",
                "",
                clause,
            ).strip(" ，,、:：'\"‘’“”")
            if cleaned:
                return cleaned[:limit]
    return prose[:limit]


def _extract_region(prose: str, situational_context: Mapping[str, object] | None) -> str | None:
    for city in ("上海", "嘉兴", "杭州", "南京", "北京", "苏州", "广州", "深圳"):
        if city in prose:
            return city
    if isinstance(situational_context, Mapping):
        tags = situational_context.get("current_residence_context_tags")
        if isinstance(tags, (list, tuple)):
            for tag in tags:
                if isinstance(tag, str) and tag in _RESIDENCE_REGION_MAP:
                    return _RESIDENCE_REGION_MAP[tag]
    return None


def _extract_location(
    prose: str, *, region: str | None
) -> dict[str, object] | None:
    if not prose:
        return None
    for tokens, slug, kind, publicness, mirror_hint in _LOCATION_PATTERNS:
        if any(token in prose for token in tokens):
            loc: dict[str, object] = {
                "id": f"local:location:{slug}",
                "kind": kind,
                "publicness": publicness,
            }
            if region:
                loc["city"] = region
                loc["country"] = "中国"
            if mirror_hint is not None:
                loc["mirror_available"] = mirror_hint
            return loc
    return None


def _extract_environment(
    prose: str,
    *,
    location: Mapping[str, object] | None,
    region: str | None,
) -> dict[str, object] | None:
    if not prose:
        return None
    env: dict[str, object] = {}
    for tokens, label in _WEATHER_RULES:
        if any(token in prose for token in tokens):
            env["weather"] = label
            break
    for tokens, label in _LIGHT_RULES:
        if any(token in prose for token in tokens):
            env["light"] = label
            break
    # Grounded physical structure taken directly from the matching scene clause
    structure_tokens: list[str] = []
    for tokens, _slug, _kind, _pub, _mirror in _LOCATION_PATTERNS:
        if any(token in prose for token in tokens):
            structure_tokens.extend(tokens)
            break
    if structure_tokens:
        clause = _best_clause(prose, structure_tokens, limit=80)
        if clause:
            env["structure"] = clause
    elif isinstance(location, Mapping) and isinstance(location.get("kind"), str):
        env["structure"] = str(location["kind"])
    if region and env:
        env["region"] = region
    return env or None


def _object_visibility(base_visibility: str) -> str:
    if base_visibility in {"public", "shareable"}:
        return "shareable"
    if base_visibility == "personal":
        return "personal"
    return "private"


def _extract_objects(
    prose: str,
    *,
    base_visibility: str,
    max_objects: int = 4,
) -> tuple[tuple[dict[str, object], ...], dict[str, str] | None]:
    if not prose:
        return (), None
    obj_vis = _object_visibility(base_visibility)
    objects: list[dict[str, object]] = []
    seen_slugs: set[str] = set()
    body_detail: dict[str, str] | None = None
    for tokens, slug, kind, body_region in _OBJECT_RULES:
        if slug in seen_slugs:
            continue
        matched = next((tok for tok in tokens if tok in prose), None)
        if matched is None:
            continue
        # Guard false-positive on shop names or idioms rather than physical food/drink objects
        if matched == "咖啡" and ("咖啡馆" in prose or "咖啡店" in prose) and not any(
            kw in prose for kw in ("一杯咖啡", "喝咖啡", "热咖啡", "冰咖啡", "端着咖啡", "手冲咖啡")
        ):
            continue
        if matched == "奶茶" and "奶茶店" in prose and not any(
            kw in prose for kw in ("一杯奶茶", "喝奶茶", "买奶茶", "热奶茶", "冰奶茶")
        ):
            continue
        if matched == "包子" and "包子铺" in prose and not any(
            kw in prose for kw in ("吃包子", "买包子", "热包子", "一笼包子")
        ):
            continue
        if matched == "面" and not any(
            kw in prose for kw in ("吃面", "一碗面", "汤面", "拌面", "拉面", "面条", "面馆")
        ):
            continue
        if matched == "书" and any(
            compound in prose for compound in ("书包", "书桌", "书店", "板书", "图书馆")
        ) and not any(
            kw in prose for kw in ("看书", "借书", "买书", "翻书", "一本书", "旧书", "课本", "教材", "散文集", "诗集", "随笔")
        ):
            continue
        if matched == "花" and not any(
            kw in prose for kw in ("鲜花", "花束", "买花", "一束花", "小花", "盆花", "向日葵", "花店")
        ):
            continue
        if matched == "伞" and "没带伞" in prose and "抖着伞" not in prose and "撑伞" not in prose and "打伞" not in prose:
            # Don't claim character holds an umbrella if text says students didn't bring one,
            # though still skip fabricating an umbrella object.
            continue
        seen_slugs.add(slug)
        clause = _best_clause(prose, (matched,), limit=72)
        obj_id = (
            f"local:object:{slug}:"
            + hashlib.sha256(f"{slug}:{clause}".encode("utf-8")).hexdigest()[:8]
        )
        objects.append(
            {
                "id": obj_id,
                "kind": kind,
                "description": clause,
                "visibility": obj_vis,
            }
        )
        if body_detail is None and body_region is not None:
            body_detail = {
                "body_region": body_region,
                "object_ref": obj_id,
            }
        if len(objects) >= max_objects:
            break
    return tuple(objects), body_detail


def extract_grounded_visual_evidence(
    evidence: Mapping[str, object],
    *,
    fallback_visibility: str = "shareable",
) -> GroundedVisualExtraction:
    """Inspect an ``image_evidence`` dict and derive grounded missing visual fields.

    Explicitly declared ``location``, ``environment``, and ``objects`` are always
    respected and preserved as primary; this function only fills gaps strictly
    from the committed prose inside the same ``ImageEvidenceDeclared`` envelope.
    """
    raw_primary, prose = _source_text_from_evidence(evidence)
    has_explicit_location = isinstance(evidence.get("location"), Mapping) and bool(
        evidence.get("location")
    )
    has_explicit_environment = isinstance(evidence.get("environment"), Mapping) and bool(
        evidence.get("environment")
    )
    raw_objects = evidence.get("objects")
    has_explicit_objects = isinstance(raw_objects, (list, tuple)) and len(raw_objects) > 0
    has_explicit_media = isinstance(evidence.get("existing_media"), (list, tuple)) and len(
        evidence.get("existing_media")  # type: ignore[arg-type]
    ) > 0

    # Reject non-visual administrative schedules / JSON chat transcripts unless explicit
    # concrete visual structures were already authored.
    if not (has_explicit_location or has_explicit_environment or has_explicit_objects or has_explicit_media):
        non_visual, reason = is_non_visual_source_text(raw_primary or prose)
        if non_visual:
            return GroundedVisualExtraction(
                photographable=False,
                rejection_reason=reason,
                location=None,
                environment=None,
                objects=(),
                body_detail=None,
                richness_bp=0,
                visual_cues=(),
                suggested_ecology_category=None,
            )

    visibility = str(evidence.get("visibility") or fallback_visibility)
    situational = evidence.get("situational_context")
    situational_map = situational if isinstance(situational, Mapping) else None
    region = _extract_region(prose, situational_map)

    location = (
        dict(evidence["location"])  # type: ignore[arg-type]
        if has_explicit_location
        else _extract_location(prose, region=region)
    )
    environment = (
        dict(evidence["environment"])  # type: ignore[arg-type]
        if has_explicit_environment
        else _extract_environment(prose, location=location, region=region)
    )
    if has_explicit_objects:
        objects = tuple(
            dict(item) for item in raw_objects if isinstance(item, Mapping)  # type: ignore[union-attr]
        )
        body_detail = None
    else:
        objects, body_detail = _extract_objects(prose, base_visibility=visibility)

    # Check explicit body_detail on character_media
    char_media = evidence.get("character_media")
    if isinstance(char_media, Mapping) and isinstance(char_media.get("body_detail"), Mapping):
        bd = char_media["body_detail"]
        if isinstance(bd.get("body_region"), str) and isinstance(bd.get("object_ref"), str):
            body_detail = {
                "body_region": str(bd["body_region"]),
                "object_ref": str(bd["object_ref"]),
            }

    # Build concise human-readable visual cues (purely grounded, no telemetry)
    cues: list[str] = []
    if isinstance(environment, Mapping):
        for k in ("weather", "light", "structure"):
            v = environment.get(k)
            if isinstance(v, str) and v.strip():
                cues.append(v.strip()[:48])
                if len(cues) >= 2:
                    break
    for obj in objects[:3]:
        desc = obj.get("description")
        if isinstance(desc, str) and desc.strip():
            cues.append(desc.strip()[:48])
    if not cues and isinstance(location, Mapping):
        kind = location.get("kind")
        if isinstance(kind, str) and kind.strip():
            cues.append(kind.strip())

    # Compute honest visual richness in basis points (0..10_000)
    richness = 0
    if prose:
        richness += 2_000
    if location:
        richness += 2_500
    if environment:
        env_slots = sum(
            1 for k in ("light", "weather", "structure", "region") if environment.get(k)
        )
        richness += min(3_000, 1_500 + env_slots * 500)
    if objects:
        richness += min(2_500, 1_500 + len(objects) * 500)
    richness = min(10_000, richness)

    # Natural ecology category hint for rich rear-camera opportunities
    suggested_cat: str | None = None
    if objects and any(
        obj.get("kind") in {"food", "drink", "book_or_album", "flowers", "notebook", "book"}
        for obj in objects
    ):
        suggested_cat = "object_or_food"
    elif environment and (environment.get("weather") or environment.get("light")):
        suggested_cat = "place_environment"
    elif objects:
        suggested_cat = "object_or_food"

    return GroundedVisualExtraction(
        photographable=bool(prose or location or environment or objects or has_explicit_media),
        rejection_reason=None,
        location=location,
        environment=environment,
        objects=objects,
        body_detail=body_detail,
        richness_bp=richness,
        visual_cues=tuple(dict.fromkeys(cues))[:4],
        suggested_ecology_category=suggested_cat,
    )


def enrich_hollow_image_evidence(
    raw: Mapping[str, object],
    *,
    fallback_visibility: str = "shareable",
) -> dict[str, object]:
    """Return a copy of planner ``image_evidence`` dict with grounded missing fields filled.

    Never overwrites existing explicit ``location``, ``environment``, or ``objects``.
    Only operates when at least one of those concrete visual fields is missing and
    source prose inside ``raw`` yields grounded non-fabricated scene facts.
    """
    enriched = dict(raw)
    has_loc = isinstance(enriched.get("location"), Mapping) and bool(enriched.get("location"))
    has_env = isinstance(enriched.get("environment"), Mapping) and bool(enriched.get("environment"))
    raw_objs = enriched.get("objects")
    has_objs = isinstance(raw_objs, (list, tuple)) and len(raw_objs) > 0
    if has_loc and has_env and has_objs:
        return enriched
    extracted = extract_grounded_visual_evidence(
        enriched, fallback_visibility=fallback_visibility
    )
    if not extracted.photographable:
        return enriched
    if not has_loc and extracted.location is not None:
        enriched["location"] = dict(extracted.location)
    if not has_env and extracted.environment is not None:
        enriched["environment"] = dict(extracted.environment)
    if not has_objs and extracted.objects:
        enriched["objects"] = [dict(item) for item in extracted.objects]
    return enriched


def effective_capture_capabilities(
    declared_capabilities: Sequence[str],
) -> tuple[str, ...]:
    """Return physically available capture modes from declared capabilities.

    A smartphone with an authorized front camera physically also has a rear
    camera; unlocking ``character_rear_camera`` alongside ``character_front_camera``
    allows non-face scene/POV/partial-frame captures without requiring the
    character to show her face.
    """
    modes = {item for item in declared_capabilities if isinstance(item, str) and item}
    if "character_front_camera" in modes:
        modes.add("character_rear_camera")
    return tuple(sorted(modes))


__all__ = [
    "GroundedVisualExtraction",
    "effective_capture_capabilities",
    "enrich_hollow_image_evidence",
    "extract_grounded_visual_evidence",
    "extract_prose_from_source_text",
    "is_non_visual_source_text",
]
