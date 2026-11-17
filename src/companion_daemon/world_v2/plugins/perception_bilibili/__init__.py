"""External World Perception & Bilibili Surfing Plugin (`plugins/perception_bilibili`).

Encapsulates Autonomous Bilibili Surfing (`dsh-bili-scroll` / RSSHub), Multimodal
Video Watching (`Qwen-Omni` / `Qwen3-VL-Plus` in `bilibili_vision_enrichment.py`),
Attention Filtering (`external_perception.py`), and All-Modality QQ Inbound
Enrichment (`qq_inbound_enrichment.py` for links, cards, forwards, images, files).
"""

from __future__ import annotations

from typing import Mapping

from ..bus import BaseWorldPlugin, PluginDomainSpec
from .walking_in import _walking_in_recent_browsed_tidbit


PERCEPTION_BILIBILI_SPEC = PluginDomainSpec(
    plugin_id="perception_bilibili",
    title_zh="B站冲浪多模态感知与全模态入站富化器",
    phases=("occasion", "present", "consider", "consequence"),
    owned_modules=(
        "src/companion_daemon/world_v2/external_world_perception/bilibili.py",
        "src/companion_daemon/world_v2/character_interior/external_perception.py",
        "src/companion_daemon/world_v2/perception_executor.py",
        "src/companion_daemon/world_v2/qq_inbound_enrichment.py",
        "src/companion_daemon/world_v2/qq_ingress_policy.py",
    ),
    material_slices=("perception",),
    capabilities=(
        "bilibili_autonomous_feed_surfing",
        "qwen_omni_video_audio_visual_watching",
        "character_subjective_video_reaction",
        "qq_multimodal_inbound_card_and_forward_enrichment",
    ),
    hard_boundaries=(
        "external_feed_items_never_override_world_facts",
        "stale_unattended_perceptions_expire_from_working_window",
    ),
    summary=(
        "驱动角色自主刷 B 站动态、用多模态模型看视频听原声并写下主观弹幕式吐槽，"
        "同时解析对方发来的 B 站小程序/链接/合并转发/图片表情。"
    ),
)


class PerceptionBilibiliPlugin(BaseWorldPlugin):
    """Plugin adapter for External Perception & Multimodal Inbound Enrichment."""

    def __init__(self) -> None:
        super().__init__(PERCEPTION_BILIBILI_SPEC)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        base = super().inspect_turn_slice(materials, context_window)
        perc = materials.get("perception")
        headlines = [
            str(it.get("headline") or it.get("title") or "")[:40]
            for it in (perc if isinstance(perc, list) else ())
            if isinstance(it, Mapping) and (it.get("headline") or it.get("title"))
        ]
        return {
            **base,
            "browsed_item_count": len(perc) if isinstance(perc, list) else 0,
            "headlines": headlines[:4],
        }


__all__ = [
    "PERCEPTION_BILIBILI_SPEC",
    "PerceptionBilibiliPlugin",
    "_walking_in_recent_browsed_tidbit",
]
