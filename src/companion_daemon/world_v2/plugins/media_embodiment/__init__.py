"""Embodied Media & Visual Identity Plugin (`plugins/media_embodiment`).

Encapsulates the 9-Dimension Orthogonal Media Engine (`media_occurrence_planning`),
Visual Identity & LoRA/PuLID Anchoring (`media_visual_identity`), Dual-Track
SFW/NSFW Provider Routing (`Seedream 5.0` / `Civitai Lustify SDXL` + `Qwen3-VL-Plus`
Visual Gate), and the 48-Sticker Vault (`sticker_catalog`).
"""

from __future__ import annotations

from typing import Mapping

from ..bus import BaseWorldPlugin, PluginDomainSpec


MEDIA_EMBODIMENT_SPEC = PluginDomainSpec(
    plugin_id="media_embodiment",
    title_zh="九维具身媒体机与视觉身份引擎",
    phases=("occasion", "present", "consider", "consequence"),
    owned_modules=(
        "src/companion_daemon/media_embodiment.py",
        "src/companion_daemon/media_camera.py",
        "src/companion_daemon/media_facial.py",
        "src/companion_daemon/world_v2/media_planning_runtime.py",
        "src/companion_daemon/world_v2/media_execution_runtime.py",
        "src/companion_daemon/world_v2/media_selection.py",
        "src/companion_daemon/world_v2/media_provider_transport.py",
        "src/companion_daemon/world_v2/adult_media_authority.py",
        "src/companion_daemon/world_v2/sticker_vault.py",
    ),
    material_slices=(
        "moments_i_can_share",
        "photos_i_shared",
    ),
    capabilities=(
        "nine_dimension_orthogonal_shot_planning",
        "visual_identity_lora_pulid_anchoring",
        "dual_track_sfw_nsfw_provider_routing",
        "qwen_vl_visual_inspection_gate",
        "curated_sticker_vault",
    ),
    hard_boundaries=(
        "media_candidates_require_committed_visual_evidence",
        "nsfw_route_requires_intimacy_and_consent_gate",
        "expired_or_uninspected_media_cannot_be_dispatched",
    ),
    summary=(
        "管理生活现场随手拍与自拍生成、九维正交镜头调度、五官身材一致性锚定、"
        "Seedream/Civitai 双轨路由、VL 质检门禁及 48 枚专属表情包金库。"
    ),
)


class MediaEmbodimentPlugin(BaseWorldPlugin):
    """Plugin adapter for the Embodied Media & Sticker Vault subsystem."""

    def __init__(self) -> None:
        super().__init__(MEDIA_EMBODIMENT_SPEC)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        base = super().inspect_turn_slice(materials, context_window)
        album = materials.get("moments_i_can_share")
        avail_count = (
            album.get("available_count", 0)
            if isinstance(album, Mapping)
            else 0
        )
        shared = materials.get("photos_i_shared")
        return {
            **base,
            "shareable_photo_count": avail_count,
            "previously_shared_photo_count": len(shared) if isinstance(shared, list) else 0,
        }


__all__ = [
    "MEDIA_EMBODIMENT_SPEC",
    "MediaEmbodimentPlugin",
]
