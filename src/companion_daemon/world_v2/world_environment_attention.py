"""Sample an offered environment to attend to, never a character act or fact.

This advisory request material is pinned with the ordinary author request.
Reconstruction uses only offered coordinates and the original cursor, with no
mutable RNG, topic classifier, invented event, or additional model call.
"""

from copy import deepcopy
import hashlib
import json


GUIDANCE = (
    "This ordinary world-generation opening samples the external setting in "
    "environment_attention.coordinate. Author a candidate development originating "
    "in that setting, or choose no_op. This selects a part of the world to simulate, "
    "never the protagonist's location, action, interest or response. It is not "
    "evidence that anyone is present or has perceived anything there. Recent "
    "consequences constrain consistency; they are not a request to continue the "
    "last incident or connect this setting to it. An unrelated part of the world "
    "can change independently. Author concrete observable particulars rather "
    "than saying that particulars exist. Preserve all source, timing and privacy "
    "rules; no new permission is granted by this attention coordinate."
)

INDEPENDENT_SCENE_GUIDANCE = (
    "This is an independent ordinary opening. Choose whether to continue a sourced "
    "development (including a 2-3 episode everyday follow-up from recent_life_texture) "
    "or author an unrelated slice-of-life incident, and choose its scale, tone and lasting consequences. "
    "Prioritize developments driven by concrete social interactions, personal stakes, shifting schedules or fresh circumstantial turns over stagnant ambient routines already seen in recent_life_texture; use environment_attention.ambient_coordinates "
    "only as physical atmosphere context, and unfold outcomes[] across a 3-tier latent spectrum: "
    "(1) ordinary expected flow (~50-60 weight), (2) concrete climate, sensory, spatial or timing "
    "shifts (~25-30 weight), and (3) rarer long-tail encounters, off-beat snags, serendipity or "
    "substantive social/material turns (~15-20 weight). "
    "The character's current feelings, plans and the user's personal reports "
    "do not select what independently happens in this setting. Nothing here "
    "chooses what she does, notices, likes, or says. Ordinary, positive and adverse events "
    "are all welcome; when proposing multiple outcomes, include genuinely distinct branches."
)

ORDINARY_SCENE_LANGUAGE = (
    "自然语言字段请用平实、直接、接地气的现代日常白话，围绕具体的人物往来、现实利害或日常里的真实波澜与转折来写，让文字贴近当代青年的生活实感。"
    "采样到的地点坐标与 `ambient_coordinates` 只是外部事件借以发生的空间与物理氛围坐标，而非要求描写房间静物；"
    "请根据当前客观时间、气候时令、人生阶段、既有故事线与 `recent_life_texture`，既可以推演影响处境的外部机缘、人际互动与现实摩擦，"
    "也可以顺着 `recent_life_texture` 未完的日常脉络自然推进第 2～3 集并在合适处翻篇，或生成当代青年现实生活长尾分布里鲜活具体的偶发小事件。"
    "2～4 个候选分支（`outcomes[]`）须按常规基线层（约50～60）、具身/环境偏转层（约25～30）与长尾奇遇/波折层（约15～20）拉开真实具体的走向差异。"
    "只创造本次权限允许的外部事实；主角如何反应、向谁倾诉或如何选择，完全由角色自己决定。"
    "协议键、枚举和来源坐标保持原样。"
)


def independent_scene_context(context):
    """External generator audience: retain World records, not a chat agenda.

    The original capsule, role's memory and all ledger facts remain intact.
    Attempt-result authors still receive their exact execution context through
    the original path. This narrower view cannot grant an absent source.
    """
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
    # Exact attempt-result requests must stay on that original causal scope.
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
    return {
        "contract": "world-environment-attention.1",
        "scope": "candidate_environment_only_not_presence_or_execution",
        "selection": "deterministic_hash_sample_of_currently_available_capabilities",
        "seed_sha256": seed_hex,
        "coordinate": deepcopy(selected),
        "ambient_coordinates": {
            "authority": "advisory_physical_atmosphere_only_not_presence_or_action",
            "atmosphere_shift_bp": atmosphere_shift_bp,
            "sensory_salience_axis": sensory_salience_axis,
        },
    }
