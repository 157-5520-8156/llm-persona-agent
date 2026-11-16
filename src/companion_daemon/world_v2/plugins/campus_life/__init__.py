"""Campus Life, Biographical Ecology & Counterpart Parcel Plugin (`plugins/campus_life`).

Encapsulates Biographical Lifecycle & Vacation/Semester Habitat Switching,
Daily Skeleton & `day_open` Autonomous Planning, Wardrobe/Health/Saving Threads,
34-NPC Social Ecology (`protagonist_npc_relationships`), and Cross-City Counterpart
Parcel/Gift Interaction (`counterpart_interactions`).
"""

from __future__ import annotations

from typing import Mapping

from ..bus import BaseWorldPlugin, PluginDomainSpec


CAMPUS_LIFE_SPEC = PluginDomainSpec(
    plugin_id="campus_life",
    title_zh="校园与书店双栖生活生态及跨城交互引擎",
    phases=("occasion", "present", "consider", "consequence"),
    owned_modules=(
        "src/companion_daemon/world_v2/character_interior/living_frame.py",
        "src/companion_daemon/world_v2/character_interior/contracts.py",
        "src/companion_daemon/world_v2/character_interior/snapshot_compiler.py",
        "src/companion_daemon/world_v2/pinned_turn.py",
    ),
    material_slices=(
        "biographical_context",
        "current_activities",
        "planned_activities",
        "recently_ended_activities",
        "aspirations",
        "protagonist_npc_relationships",
        "lived_moment",
    ),
    capabilities=(
        "semester_and_vacation_habitat_switching",
        "autonomous_day_open_and_activity_lifecycle",
        "thirty_four_npc_social_ecology",
        "wardrobe_health_and_allowance_continuity",
        "cross_city_parcel_and_gift_settlement",
    ),
    hard_boundaries=(
        "intended_activity_is_never_completed_fact",
        "background_timetable_excluded_from_personal_lived_story_arcs",
    ),
    summary=(
        "管理华东师大闵行校区与嘉兴家里书店的双栖日常、每日自主日程（day_open）、"
        "室友与社团 34 位 NPC 关系网、生活费/穿搭/身体状态及跨城寄送包裹结算。"
    ),
)


class CampusLifePlugin(BaseWorldPlugin):
    """Plugin adapter for the Campus & Bookstore Life Ecology subsystem."""

    def __init__(self) -> None:
        super().__init__(CAMPUS_LIFE_SPEC)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        base = super().inspect_turn_slice(materials, context_window)
        npc_rels = materials.get("protagonist_npc_relationships")
        planned = materials.get("planned_activities")
        return {
            **base,
            "active_npc_count": len(npc_rels) if isinstance(npc_rels, list) else 0,
            "planned_activity_count": len(planned) if isinstance(planned, list) else 0,
        }


__all__ = [
    "CAMPUS_LIFE_SPEC",
    "CampusLifePlugin",
]
