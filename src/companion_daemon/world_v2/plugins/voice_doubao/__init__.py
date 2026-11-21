"""Expressive Voice & Speech Domain Package (`plugins/voice_doubao`).

Owns:
- Doubao Seed-ICL 2.0 (`S_jvguO05k2`) `<cot>` & Context Expressive TTS Synthesis (`synthesize_companion_voice_note`)
- Inbound Audio/Voice ASR & Paralinguistic Tone Perception (`transcribe_and_understand_voice_bytes`, `enrich_qq_fragment_with_voice_message`)
- Voice Tag Extraction & Stage-Direction Cleaning (`extract_voice_tag_and_clean_text`, `clean_spoken_text_for_tts`)
"""

from __future__ import annotations

from typing import Mapping

from ..bus import BaseWorldPlugin, PluginDomainSpec
from ...qq_voice import (
    SynthesizedVoiceNote,
    clean_spoken_text_for_tts,
    enrich_qq_fragment_with_voice_message,
    extract_voice_tag_and_clean_text,
    normalize_spoken_pauses_for_doubao,
    prepare_doubao_spoken_payload,
    recent_delivered_voice_notes,
    resolve_delivered_voice_audio_path,
    synthesize_companion_voice_note,
    transcribe_and_understand_voice_bytes,
)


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
        "natural_spoken_pause_normalization",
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
    "SynthesizedVoiceNote",
    "VOICE_DOUBAO_SPEC",
    "VoiceDoubaoPlugin",
    "clean_spoken_text_for_tts",
    "enrich_qq_fragment_with_voice_message",
    "extract_voice_tag_and_clean_text",
    "normalize_spoken_pauses_for_doubao",
    "prepare_doubao_spoken_payload",
    "recent_delivered_voice_notes",
    "resolve_delivered_voice_audio_path",
    "synthesize_companion_voice_note",
    "transcribe_and_understand_voice_bytes",
]
