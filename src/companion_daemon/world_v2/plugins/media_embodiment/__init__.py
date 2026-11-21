"""Embodied Media & Visual Identity Domain Package (`plugins/media_embodiment`).

Owns:
- 9-Dimension Orthogonal Media Engine (`MediaPlanner`, `compile_media_prompt`)
- Grounded Visual Evidence Extraction & Anti-Hollow Enrichment (`evidence_grounding`)
- Mobile Photo 3-Layer Performance Language M6 (`performance_language`)
- Visual Identity & Smartphone ISP Realism (`SourcedLifeMediaRenderer`, `OpenAIImageGenerator`, `ArkSeedreamImageGenerator`)
- Shareable Photo Album Slice Compaction (`compact_media_embodiment_slices`, `compact_inbound_media_rows`)
"""

from __future__ import annotations

from typing import Callable, Mapping

from ..bus import BaseWorldPlugin, PluginDomainSpec
from .evidence_grounding import (
    GroundedVisualExtraction,
    effective_capture_capabilities,
    enrich_hollow_image_evidence,
    extract_grounded_visual_evidence,
    extract_prose_from_source_text,
    is_non_visual_source_text,
)
from .performance_language import (
    AESTHETIC_INTENT_OPTIONS,
    ALL_SOCIAL_DISPLAY_STRATEGIES,
    CAPTURE_IMPERFECTIONS,
    NON_FACE_AUTHORSHIPS,
    NON_FACE_DISPLAY_STRATEGIES,
    ORDINARY_AUTHORSHIPS,
    SCENE_ORDERLINESS_OPTIONS,
    STRATEGY_TO_M6_FACIAL_FAMILIES,
    candidate_capture_modes_and_visibility,
    grounded_imperfection_options,
    legal_performance_options_for_candidate,
    shot_perspective_for_candidate,
    shot_perspective_label_zh,
    validate_performance_language_for_candidate,
)


def compact_media_embodiment_slices(mats: dict[str, object]) -> None:
    """In-place slim4 compaction for `moments_i_can_share` album slice."""
    moms_val = mats.get("moments_i_can_share")
    if isinstance(moms_val, dict) and isinstance(moms_val.get("items"), list):
        kept_moms = []
        for mit in moms_val["items"]:
            if not isinstance(mit, dict):
                kept_moms.append(mit)
                continue
            if (
                mit.get("hold_reason") in {"expired", "skipped", "not_available"}
                and mit.get("photo_in_hand") is False
            ):
                continue
            # Keep slim4 payload crisp and Chinese-natural (no English enum noise when zh label exists)
            cleaned = dict(mit)
            if cleaned.get("shot_perspective_zh") and "shot_perspective" in cleaned:
                cleaned.pop("shot_perspective", None)
            kept_moms.append(cleaned)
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
        "src/companion_daemon/world_v2/plugins/media_embodiment/evidence_grounding.py",
        "src/companion_daemon/world_v2/plugins/media_embodiment/performance_language.py",
    ),
    material_slices=(
        "moments_i_can_share",
        "photos_i_shared",
    ),
    capabilities=(
        "nine_dimension_orthogonal_shot_planning",
        "grounded_visual_evidence_enrichment",
        "mobile_photo_three_layer_performance_language",
        "photo_delivery_reaction_aftermath",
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
        "管理生活现场随手拍（含后摄现场/物件/不露脸局部与自拍）、视觉证据去空心化绑定、"
        "手机影像三层表演语言（M6）、照片评价余波回流、手机 ISP 光学实拍质感及专属表情包金库。"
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
        rear_capable_count = 0
        if isinstance(album, Mapping) and isinstance(album.get("items"), list):
            for item in album["items"]:
                if not isinstance(item, Mapping):
                    continue
                modes = item.get("capture_modes")
                if isinstance(modes, (list, tuple)) and "character_rear_camera" in modes:
                    rear_capable_count += 1
        shared = materials.get("photos_i_shared")
        return {
            **base,
            "shareable_photo_count": avail_count,
            "rear_camera_capable_count": rear_capable_count,
            "previously_shared_photo_count": len(shared) if isinstance(shared, list) else 0,
        }


__all__ = [
    "AESTHETIC_INTENT_OPTIONS",
    "ALL_SOCIAL_DISPLAY_STRATEGIES",
    "CAPTURE_IMPERFECTIONS",
    "GroundedVisualExtraction",
    "MEDIA_EMBODIMENT_SPEC",
    "MediaEmbodimentPlugin",
    "NON_FACE_AUTHORSHIPS",
    "NON_FACE_DISPLAY_STRATEGIES",
    "ORDINARY_AUTHORSHIPS",
    "SCENE_ORDERLINESS_OPTIONS",
    "STRATEGY_TO_M6_FACIAL_FAMILIES",
    "candidate_capture_modes_and_visibility",
    "compact_inbound_media_rows",
    "compact_media_embodiment_slices",
    "effective_capture_capabilities",
    "enrich_hollow_image_evidence",
    "extract_grounded_visual_evidence",
    "extract_prose_from_source_text",
    "grounded_imperfection_options",
    "is_non_visual_source_text",
    "legal_performance_options_for_candidate",
    "shot_perspective_for_candidate",
    "shot_perspective_label_zh",
    "validate_performance_language_for_candidate",
]
