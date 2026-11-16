"""Memory & Autobiographical Atlas Plugin (`plugins/memory_atlas`).

Encapsulates the 20-year Prehistory Archive, 3-Layer Nested Memory Tree,
Core Life & Relationship Causal Atlas, Deterministic Salience Spotlight,
Dual-Channel Recall (`bge-m3` dense + lexical BM25), Faded Memory Grain (>14d),
and Incremental Style Memory Sidecar.
"""

from __future__ import annotations

from typing import Mapping

from ...character_interior.inbound_context_window import (
    _build_attention_spotlight,
    _build_core_life_atlas,
    _build_inner_continuity_narrative,
    _build_memory_tree_index,
    _citable_memory_shortcuts,
)
from ...recall_index import InMemoryRecallIndex
from ...recall_runtime import RecallCoordinator
from ..bus import BaseWorldPlugin, PluginDomainSpec


MEMORY_ATLAS_SPEC = PluginDomainSpec(
    plugin_id="memory_atlas",
    title_zh="二十年前史与三层自传体记忆图谱",
    phases=("present", "consider", "consequence"),
    owned_modules=(
        "src/companion_daemon/world_v2/character_prehistory.py",
        "src/companion_daemon/world_v2/prehistory_memory_source.py",
        "src/companion_daemon/world_v2/recall_index.py",
        "src/companion_daemon/world_v2/recall_runtime.py",
        "src/companion_daemon/world_v2/recall_audit.py",
        "src/companion_daemon/world_v2/memory_consolidation_runtime.py",
        "src/companion_daemon/world_v2/memory_consolidation_contract.py",
        "src/companion_daemon/world_v2/character_interior/inbound_context_window.py",
        "src/companion_daemon/world_v2/character_interior/style_memory.py",
    ),
    material_slices=(
        "automatic_prefetch",
        "selected_recall",
        "remembered_material",
        "memory_understandings",
        "relevant_facts",
    ),
    capabilities=(
        "twenty_year_prehistory_archive",
        "three_layer_memory_tree",
        "core_life_causal_atlas",
        "stochastic_salience_spotlight",
        "dual_channel_bge_m3_recall",
        "faded_memory_grain_blurring",
        "incremental_style_memory_sidecar",
    ),
    hard_boundaries=(
        "unshared_private_memories_require_explicit_disclosure_tracking",
        "source_ref_aliases_map_solely_to_pinned_world_sources",
        "spotlight_randomness_never_fabricates_facts_or_forces_topics",
    ),
    summary=(
        "负责 20 年前史召回、三层记忆树索引、跨机制因果图谱（Core Life Atlas）、"
        "第一人称连续内心叙事、14 天远期记忆印象化退化及增量语感侧车。"
    ),
)


class MemoryAtlasPlugin(BaseWorldPlugin):
    """Plugin adapter for the Autobiographical Memory & Atlas subsystem."""

    def __init__(self) -> None:
        super().__init__(MEMORY_ATLAS_SPEC)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        base = super().inspect_turn_slice(materials, context_window)
        shortcuts = context_window.get("citable_memory_shortcuts")
        atlas = context_window.get("core_life_atlas")
        spotlight = context_window.get("attention_spotlight")
        return {
            **base,
            "citable_shortcut_count": len(shortcuts) if isinstance(shortcuts, list) else 0,
            "atlas_slots": list(atlas.keys()) if isinstance(atlas, Mapping) else [],
            "inner_continuity_narrative_present": bool(
                context_window.get("inner_continuity_narrative")
            ),
            "spotlight_active": isinstance(spotlight, Mapping) and bool(spotlight),
        }


__all__ = [
    "InMemoryRecallIndex",
    "MEMORY_ATLAS_SPEC",
    "MemoryAtlasPlugin",
    "RecallCoordinator",
    "_build_attention_spotlight",
    "_build_core_life_atlas",
    "_build_inner_continuity_narrative",
    "_build_memory_tree_index",
    "_citable_memory_shortcuts",
]
