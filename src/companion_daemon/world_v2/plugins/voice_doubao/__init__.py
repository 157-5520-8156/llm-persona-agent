"""Expressive Voice & Speech Plugin (`plugins/voice_doubao`).

Encapsulates Doubao Seed-ICL 2.0 `<cot>` Expressive TTS synthesis (`voice.py`)
and Inbound Audio/Voice ASR & Paralinguistic Transcription (`qq_attachment_perception.py`).
"""

from __future__ import annotations

from typing import Mapping

from ..bus import BaseWorldPlugin, PluginDomainSpec


VOICE_DOUBAO_SPEC = PluginDomainSpec(
    plugin_id="voice_doubao",
    title_zh="豆包 Seed-ICL 2.0 表现力语音与听觉引擎",
    phases=("occasion", "present", "consider", "consequence"),
    owned_modules=(
        "src/companion_daemon/world_v2/qq_voice.py",
        "src/companion_daemon/world_v2/character_interior/qq_attachment_perception.py",
        "src/companion_daemon/world_v2/qq_attachment_archive.py",
    ),
    material_slices=("recent_dialogue",),
    capabilities=(
        "seed_icl_2_cot_expressive_tts",
        "paralinguistic_breath_and_laugh_tags",
        "inbound_voice_asr_and_tone_perception",
    ),
    hard_boundaries=(
        "voice_modality_requires_explicit_capability_authorization",
        "tts_failure_records_technical_receipt_never_silent_drop",
    ),
    summary=(
        "提供豆包 Seed-ICL 2.0 专属音色（S_jvguO05k2）的 `<cot>` 情绪内省语音合成"
        "与对方入站语音消息的转写及语气感知。"
    ),
)


class VoiceDoubaoPlugin(BaseWorldPlugin):
    """Plugin adapter for the Expressive Voice & Speech subsystem."""

    def __init__(self) -> None:
        super().__init__(VOICE_DOUBAO_SPEC)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        base = super().inspect_turn_slice(materials, context_window)
        return {
            **base,
            "voice_id": "S_jvguO05k2",
            "tts_model": "seed-icl-2.0",
        }


__all__ = [
    "VOICE_DOUBAO_SPEC",
    "VoiceDoubaoPlugin",
]
