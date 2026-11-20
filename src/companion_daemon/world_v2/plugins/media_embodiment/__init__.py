"""Embodied Media & Visual Identity Domain Package (`plugins/media_embodiment`).

Owns:
- 9-Dimension Orthogonal Media Engine (`MediaPlanner`, `compile_media_prompt`)
- Visual Identity & Smartphone ISP Realism (`SourcedLifeMediaRenderer`, `OpenAIImageGenerator`, `ArkSeedreamImageGenerator`)
- Shareable Photo Album Slice Compaction (`compact_media_embodiment_slices`, `compact_inbound_media_rows`)
"""

from __future__ import annotations

from typing import Callable, Mapping

from ..bus import BaseWorldPlugin, PluginDomainSpec


def compact_media_embodiment_slices(mats: dict[str, object]) -> None:
    """In-place slim4 compaction for `moments_i_can_share` album slice."""
    moms_val = mats.get("moments_i_can_share")
    if isinstance(moms_val, dict) and isinstance(moms_val.get("items"), list):
        kept_moms = [
            mit
            for mit in moms_val["items"]
            if not (
                isinstance(mit, dict)
                and mit.get("hold_reason") in {"expired", "skipped"}
                and mit.get("photo_in_hand") is False
            )
        ]
        mats["moments_i_can_share"] = {
            **{k: v for k, v in moms_val.items() if k != "source_refs"},
            "items": kept_moms,
        }


def compact_inbound_media_rows(
    material: dict[str, object],
    *,
    row_packer: Callable[[list[dict[str, object]]], dict[str, object] | list[dict[str, object]]],
) -> dict[str, object]:
    """Pack `moments_i_can_share.items` literal rows when tabular packing saves tokens."""
    snapshot = material.get("inner_life_snapshot")
    if not isinstance(snapshot, dict):
        return material
    materials = snapshot.get("materials")
    album = materials.get("moments_i_can_share") if isinstance(materials, dict) else None
    items = album.get("items") if isinstance(album, dict) else None
    if not isinstance(items, list):
        return material
    packed = row_packer(items)
    if isinstance(packed, list):
        return material
    return {
        **material,
        "inner_life_snapshot": {
            **snapshot,
            "materials": {
                **materials,
                "moments_i_can_share": {**album, "items": packed},
            },
        },
    }


MEDIA_EMBODIMENT_SPEC = PluginDomainSpec(
    plugin_id="media_embodiment",
    title_zh="九维具身媒体机与视觉身份引擎",
    phases=("occasion", "present", "consider", "consequence"),
    owned_modules=(
        "src/companion_daemon/media_embodiment.py",
        "src/companion_daemon/media_camera.py",
        "src/companion_daemon/media_facial.py",
        "src/companion_daemon/event_media.py",
        "src/companion_daemon/image_generation.py",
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
        "smartphone_isp_optical_realism",
        "dual_track_sfw_nsfw_provider_routing",
        "curated_sticker_vault",
    ),
    hard_boundaries=(
        "media_candidates_require_committed_visual_evidence",
        "nsfw_route_requires_intimacy_and_consent_gate",
        "expired_or_uninspected_media_cannot_be_dispatched",
    ),
    summary=(
        "管理生活现场随手拍与自拍生成、九维正交镜头调度、手机 ISP 光学实拍质感、"
        "五官身材一致性锚定、GPT-Image-2/Seedream/Civitai 路由及 48 枚专属表情包金库。"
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
        avail_count = album.get("available_count", 0) if isinstance(album, Mapping) else 0
        shared = materials.get("photos_i_shared")
        return {
            **base,
            "shareable_photo_count": avail_count,
            "previously_shared_photo_count": len(shared) if isinstance(shared, list) else 0,
        }


__all__ = [
    "MEDIA_EMBODIMENT_SPEC",
    "MediaEmbodimentPlugin",
    "compact_inbound_media_rows",
    "compact_media_embodiment_slices",
]
