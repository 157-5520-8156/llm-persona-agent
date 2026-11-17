"""Fate & World Evolution Plugin (`plugins/fate_world`).

Encapsulates the Fate Engine, Long-Range World Outlook, 3-Tier Verbalized Latent
Spectrum (`outcomes[]`), Dual-Author Settlement (`World Author` + `Character Interior`),
and Source/Novel-Origin Critics along the `Occasion -> Present -> Consider -> Consequence` spine.
"""

from __future__ import annotations

from typing import Mapping

from ..bus import BaseWorldPlugin, PluginDomainSpec
from .walking_in import (
    _sanitize_env_piece,
    _time_of_day_phrase,
    _to_first_person_self_reference,
    _walking_in_ambient_scene,
    _walking_in_environment,
)


FATE_WORLD_SPEC = PluginDomainSpec(
    plugin_id="fate_world",
    title_zh="命运机与世界演化引擎",
    phases=("occasion", "present", "consequence"),
    owned_modules=(
        "src/companion_daemon/world_v2/world_outlook.py",
        "src/companion_daemon/world_v2/world_outlook_runtime.py",
        "src/companion_daemon/world_v2/world_outlook_store.py",
        "src/companion_daemon/world_v2/life_development_runtime.py",
        "src/companion_daemon/world_v2/life_development_draft.py",
        "src/companion_daemon/world_v2/world_consequence_prompt.py",
        "src/companion_daemon/world_v2/world_consequence_contract.py",
        "src/companion_daemon/world_v2/world_consequence_authoring_context.py",
        "src/companion_daemon/world_v2/world_environment_attention.py",
    ),
    material_slices=(
        "world_planning",
        "week_diary",
        "pending_world_occurrences",
        "recent_self_experiences",
    ),
    capabilities=(
        "world_outlook_long_range_arc",
        "three_tier_latent_spectrum_sampling",
        "dual_author_world_settlement",
        "novel_origin_and_source_critic",
    ),
    hard_boundaries=(
        "world_author_cannot_write_character_emotions_or_desires",
        "timetable_never_proves_attendance",
        "provisional_npc_and_place_grant_no_retroactive_history",
    ),
    summary=(
        "管理宏观世界展望（World Outlook）、三层潜空间候选分支随机采样、"
        "世界作者客观后果生成与双重校验门禁。"
    ),
)


class FateWorldPlugin(BaseWorldPlugin):
    """Plugin adapter for the Fate & World Evolution subsystem."""

    def __init__(self) -> None:
        super().__init__(FATE_WORLD_SPEC)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        base = super().inspect_turn_slice(materials, context_window)
        rse = materials.get("recent_self_experiences")
        rse_items = (
            rse.get("items")
            if isinstance(rse, Mapping) and isinstance(rse.get("items"), list)
            else rse
            if isinstance(rse, list)
            else []
        )
        pending_occ = materials.get("pending_world_occurrences")
        return {
            **base,
            "recent_experience_count": len(rse_items),
            "pending_occurrence_count": len(pending_occ) if isinstance(pending_occ, list) else 0,
        }


__all__ = [
    "FATE_WORLD_SPEC",
    "FateWorldPlugin",
    "_sanitize_env_piece",
    "_time_of_day_phrase",
    "_to_first_person_self_reference",
    "_walking_in_ambient_scene",
    "_walking_in_environment",
]
