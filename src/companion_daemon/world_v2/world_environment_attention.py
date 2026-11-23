from copy import deepcopy
import hashlib
import json
from .shanghai_weather import get_shanghai_weather_summary
GUIDANCE = (
    "This ordinary world-generation opening supplies one sampled known setting in "
    "environment_attention.coordinate along with ambient_coordinates.spatial_horizon. "
    "When spatial_horizon is 'anchored_setting', author a candidate development originating "
    "in that setting (or choose no_op); when spatial_horizon is 'open_world_allowed', you may "
    "either use that setting OR omit both location fields (location_ref=null) to author an "
    "open-city, off-campus, social, personal-life or new-life-stage development beyond familiar "
    "routine spots—and introduce concrete provisional_places / provisional_npcs when a memorable "
    "new venue or person enters her evolving world. This never establishes the protagonist's "
    "presence, action, interest or response. Recent consequences constrain consistency; they "
    "are not a request to repeat the same narrow loop. An unrelated part of the world can change "
    "independently. Author concrete observable particulars rather than saying that particulars "
    "exist. Preserve all source, timing and privacy rules; no new permission is granted."
)
INDEPENDENT_SCENE_GUIDANCE = (
    "This is an independent ordinary opening. Choose whether to continue a sourced "
    "development (including a 2-3 episode everyday follow-up from recent_life_texture) "
    "or author an unrelated slice-of-life incident, and choose its scale, tone and lasting consequences. "
    "Prioritize developments driven by concrete social interactions, personal stakes, emerging venues/friends, "
    "everyday curiosity/enjoyment, shifting schedules or fresh circumstantial turns over stagnant ambient routines "
    "already repeated in recent_life_texture; when ambient_coordinates.spatial_horizon is 'open_world_allowed', "
    "feel free to step outside recurring campus/home cells (location_ref=null) and let new real-world venues "
    "(provisional_places) or acquaintances/peers/colleagues (provisional_npcs) grow organically with her life stage. "
    "Use environment_attention.ambient_coordinates only as physical atmosphere context, and unfold outcomes[] across a 3-tier latent spectrum: "
    "(1) ordinary expected flow (~50-60 weight), (2) concrete climate, sensory, spatial or timing "
    "shifts (~25-30 weight), and (3) rarer long-tail encounters, off-beat snags, serendipity or "
    "substantive social/material turns (~15-20 weight). "
    "The character's current feelings, plans and the user's personal reports "
    "do not select what independently happens in this setting. Nothing here "
    "chooses what she does, notices, likes, or says. Ordinary, positive and adverse events "
    "are all welcome; when proposing multiple outcomes, include genuinely distinct branches."
)
ORDINARY_SCENE_LANGUAGE = (
    "自然语言字段请用平实、直接、接地气的现代日常白话，围绕具体的人物往来、现实利害、新兴兴趣社交或日常里的真实波澜与转折来写，让文字贴近当代青年的生活实感。"
    "采样到的地点坐标与 `ambient_coordinates` 只是外部事件可选的空间与物理氛围坐标，绝不要求永远困在少数几个老地点或原地重复近几天反复出现过的旧题材；"
    "当 `spatial_horizon` 为 `open_world_allowed` 时，完全可以不绑定旧地点（省略 `location_ref`），让事件自然发生在更广阔的城市日常、私人独处或新生活圈里，并在真正值得留存时通过 `provisional_places` / `provisional_npcs` 让新去处与新熟人随人生阶段自然生长。"
    "请根据当前客观时间、气候时令、人生阶段、既有故事线与 `recent_life_texture`，既可以推演影响处境的外部机缘、人际互动与现实摩擦，"
    "也可以顺着 `recent_life_texture` 未完的日常脉络自然推进第 2～3 集并在合适处翻篇，或生成当代青年现实生活长尾分布里鲜活具体的偶发小事件。"
    "2～4 个候选分支（`outcomes[]`）须按常规基线层（约50～60）、具身/环境偏转层（约25～30）与长尾奇遇/波折层（约15～20）拉开真实具体的走向差异。"
    "只创造本次权限允许的外部事实；主角如何反应、向谁倾诉或如何选择，完全由角色自己决定。"
    "协议键、枚举和来源坐标保持原样。"
)
def independent_scene_context(context):
    if not isinstance(context, dict) or not isinstance(context.get("slices"), dict):
        return deepcopy(context)
    slices = context["slices"]
    continuity: dict[str, object] = {}
    recent_experiences = slices.get("recent_experiences")
    if isinstance(recent_experiences, dict) and recent_experiences.get("items"):
        continuity["recent_experience_continuity"] = deepcopy(recent_experiences)
    open_threads = slices.get("open_threads")
    if isinstance(open_threads, dict) and open_threads.get("items"):
        continuity["open_thread_continuity"] = deepcopy(open_threads)
    embodiment = context.get("character_embodiment_context")
    if isinstance(embodiment, dict) and embodiment:
        continuity["character_embodiment_context"] = deepcopy(embodiment)
    return {**deepcopy(context),
            "slices": {key: deepcopy(value) for key, value in slices.items() if key == "world_life"},
            **continuity,
            "audience": "independent-world-scene.1",
            "scope": "external_world_history_not_character_or_counterpart_agenda"}
def environment_attention(context: dict) -> dict | None:
    manifest = context.get("capability_manifest", {})
    if any(manifest.get(key) is not None for key in (
        "active_attempt_consequence", "completed_activity_consequence", "event_detail_capability",
    )):
        return None
    if context.get("occasion_mode") == "disturbance":
        return None
    timing = context.get("timing_coordinates", {})
    offered = {
        (row["location_ref"], row["capability_ref"])
        for row in manifest.get("location_capabilities", [])
    }
    candidates = [
        row for row in timing.get("location_capability_coordinates", [])
        if (row.get("location_ref"), row.get("capability_ref")) in offered
        and (row.get("maximum_now_duration_minutes") or 0) >= 5
    ]
    if not candidates:
        return None
    seed = json.dumps({
        "cursor": manifest.get("pinned_cursor"),
        "actor": manifest.get("owner_actor_ref"),
        "clock": timing.get("pinned_logical_time"),
        "anchors": sorted(manifest.get("anchor_refs", [])),
    }, sort_keys=True, separators=(",", ":"))
    selected = min(candidates, key=lambda row: hashlib.sha256(
        (seed + "\n" + row["capability_ref"]).encode()
    ).digest())
    seed_hex = hashlib.sha256(seed.encode()).hexdigest()
    atmosphere_shift_bp = int(seed_hex[16:24], 16) % 10000
    sensory_salience_axis = (
        "micro_climate_and_air",
        "material_and_object_contrast",
        "human_tempo_and_encounter",
        "light_sound_and_spatial_mood",
    )[int(seed_hex[24:26], 16) % 4]
    spatial_horizon = (
        "open_world_allowed"
        if (int(seed_hex[26:30], 16) % 100) < 65
        else "anchored_setting"
    )
    shanghai_weather = get_shanghai_weather_summary()
    ambient_coordinates: dict[str, object] = {
        "authority": "advisory_physical_atmosphere_only_not_presence_or_action",
        "atmosphere_shift_bp": atmosphere_shift_bp,
        "sensory_salience_axis": sensory_salience_axis,
        "spatial_horizon": spatial_horizon,
    }
    if shanghai_weather:
        ambient_coordinates["shanghai_weather"] = shanghai_weather
    return {
        "contract": "world-environment-attention.1",
        "scope": "candidate_environment_only_not_presence_or_execution",
        "selection": "deterministic_hash_sample_of_currently_available_capabilities",
        "seed_sha256": seed_hex,
        "coordinate": deepcopy(selected),
        "ambient_coordinates": ambient_coordinates,
    }
