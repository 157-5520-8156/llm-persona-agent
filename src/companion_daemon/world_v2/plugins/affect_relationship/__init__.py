"""Affect, Lazarus Appraisal & Sociometer Relationship Plugin (`plugins/affect_relationship`).

Encapsulates Lazarus Primary/Secondary Cognitive Appraisal (`appraisal_model_view.py`),
Dual-Layer Multi-Head Affect Dynamics (`affect_projection.py`), `original_wound` /
`unsettled_feeling` Escalation & Silence Appraisal (`world_stimulus.py`),
6-Axis Sociometer Relationship Coordinates (`relationship_projection.py`),
Cross-Turn `InteractionAct` & Relationship Commitments, and 2-Step `my_state` -> `my_stance`.
"""

from __future__ import annotations

from typing import Mapping

from ..bus import BaseWorldPlugin, PluginDomainSpec


AFFECT_RELATIONSHIP_SPEC = PluginDomainSpec(
    plugin_id="affect_relationship",
    title_zh="Lazarus双层情绪与Sociometer六维关系引擎",
    phases=("occasion", "present", "consider", "consequence"),
    owned_modules=(
        "src/companion_daemon/world_v2/character_interior/appraisal_model_view.py",
        "src/companion_daemon/world_v2/character_interior/world_stimulus.py",
        "src/companion_daemon/world_v2/private_impression_producer.py",
        "src/companion_daemon/world_v2/present_prompt.py",
        "src/companion_daemon/world_v2/expression_draft.py",
    ),
    material_slices=(
        "appraisals",
        "affect",
        "relationship",
        "private_impressions",
        "unresolved",
        "since_he_last_spoke",
    ),
    capabilities=(
        "lazarus_primary_and_secondary_appraisal",
        "multi_head_exponential_affect_decay",
        "unsettled_feeling_and_silence_escalation",
        "sociometer_six_axis_relationship_coordinates",
        "two_step_impulse_to_display_stance",
        "two_minute_own_message_recall_window",
    ),
    hard_boundaries=(
        "raw_bp_telemetry_scrubbed_to_first_person_felt_sense",
        "corrupted_bpe_private_impressions_quarantined",
        "npc_understandings_never_pollute_counterpart_relationship_line",
    ),
    summary=(
        "管理角色对消息与沉默的认知评估、多维情绪余波衰减、越想越气的未平复心结、"
        "六维关系体感底色以及内心冲动（my_state）到表面分寸（my_stance）的二阶段张力。"
    ),
)


class AffectRelationshipPlugin(BaseWorldPlugin):
    """Plugin adapter for the Affect, Appraisal & Sociometer Relationship subsystem."""

    def __init__(self) -> None:
        super().__init__(AFFECT_RELATIONSHIP_SPEC)

    def inspect_turn_slice(
        self,
        materials: Mapping[str, object],
        context_window: Mapping[str, object],
    ) -> dict[str, object]:
        base = super().inspect_turn_slice(materials, context_window)
        rel = materials.get("relationship")
        rel_item = (
            rel[0]
            if isinstance(rel, list) and rel and isinstance(rel[0], Mapping)
            else rel
            if isinstance(rel, Mapping)
            else {}
        )
        impressions = materials.get("private_impressions")
        return {
            **base,
            "relationship_stage": str(rel_item.get("stage") or "unknown"),
            "active_impression_count": len(impressions) if isinstance(impressions, list) else 0,
        }


__all__ = [
    "AFFECT_RELATIONSHIP_SPEC",
    "AffectRelationshipPlugin",
]
