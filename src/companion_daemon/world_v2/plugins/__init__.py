"""In-Place Plugin Harness for Girl-Agent World V2.

Exposes the 8 crown-jewel domain plugins on a unified `PluginRegistry` along the
`Occasion -> Present -> Consider -> Consequence` spine:
1. `fate_world`: Fate Engine, Long-Range World Outlook, 3-Tier Latent Spectrum, Dual-Author Settlement
2. `memory_atlas`: 20-Year Prehistory, 3-Layer Memory Tree, Core Life Atlas, Salience Spotlight, Dual Recall, Style Memory
3. `media_embodiment`: 9-Dimension Embodied Media Engine, Visual Identity, SFW/NSFW Routing, Sticker Vault
4. `voice_doubao`: Doubao Seed-ICL 2.0 `<cot>` Expressive Voice & Inbound Audio ASR
5. `perception_bilibili`: Bilibili Surfing (`dsh-bili-scroll` + `Qwen-Omni`) & All-Modality QQ Inbound Enrichment
6. `affect_relationship`: Lazarus Appraisal, Multi-Head Affect, `unsettled_feeling`, 6-Axis Sociometer, 2-Step Stance
7. `campus_life`: Dual-Habitat Biographical Ecology, `day_open` Schedule, 34 NPCs, Counterpart Parcel Interaction
8. `dashboard`: 6-Domain Bento Panorama Read-Only Dashboard & Real-Time Mind Inspector
"""

from __future__ import annotations

from functools import lru_cache

from .affect_relationship import AFFECT_RELATIONSHIP_SPEC, AffectRelationshipPlugin
from .bus import BaseWorldPlugin, PluginDomainSpec, PluginRegistry, WorldPlugin
from .campus_life import CAMPUS_LIFE_SPEC, CampusLifePlugin
from .dashboard import DASHBOARD_SPEC, DashboardPlugin
from .fate_world import FATE_WORLD_SPEC, FateWorldPlugin
from .media_embodiment import MEDIA_EMBODIMENT_SPEC, MediaEmbodimentPlugin
from .memory_atlas import MEMORY_ATLAS_SPEC, MemoryAtlasPlugin
from .perception_bilibili import PERCEPTION_BILIBILI_SPEC, PerceptionBilibiliPlugin
from .voice_doubao import VOICE_DOUBAO_SPEC, VoiceDoubaoPlugin


CORE_PLUGIN_IDS: tuple[str, ...] = (
    "fate_world",
    "memory_atlas",
    "media_embodiment",
    "voice_doubao",
    "perception_bilibili",
    "affect_relationship",
    "campus_life",
    "dashboard",
)


def build_default_plugin_registry() -> PluginRegistry:
    """Create a fresh PluginRegistry populated with all 8 core World V2 plugins."""
    registry = PluginRegistry()
    registry.register(FateWorldPlugin())
    registry.register(MemoryAtlasPlugin())
    registry.register(MediaEmbodimentPlugin())
    registry.register(VoiceDoubaoPlugin())
    registry.register(PerceptionBilibiliPlugin())
    registry.register(AffectRelationshipPlugin())
    registry.register(CampusLifePlugin())
    registry.register(DashboardPlugin())
    return registry


@lru_cache(maxsize=1)
def default_plugin_registry() -> PluginRegistry:
    """Return the singleton default PluginRegistry for production runtime hooks."""
    return build_default_plugin_registry()


__all__ = [
    "AFFECT_RELATIONSHIP_SPEC",
    " AffectRelationshipPlugin" if False else "AffectRelationshipPlugin",
    "BaseWorldPlugin",
    "CAMPUS_LIFE_SPEC",
    "CORE_PLUGIN_IDS",
    "CampusLifePlugin",
    "DASHBOARD_SPEC",
    "DashboardPlugin",
    "FATE_WORLD_SPEC",
    "FateWorldPlugin",
    "MEDIA_EMBODIMENT_SPEC",
    "MEMORY_ATLAS_SPEC",
    "MediaEmbodimentPlugin",
    "MemoryAtlasPlugin",
    "PERCEPTION_BILIBILI_SPEC",
    "PerceptionBilibiliPlugin",
    "PluginDomainSpec",
    "PluginRegistry",
    "VOICE_DOUBAO_SPEC",
    "VoiceDoubaoPlugin",
    "WorldPlugin",
    "build_default_plugin_registry",
    "default_plugin_registry",
]
