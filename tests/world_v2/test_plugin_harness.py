"""Tests for the In-Place World V2 Plugin Harness (`world_v2/plugins/`)."""

from __future__ import annotations

from pathlib import Path

from companion_daemon.mechanism_catalog import verify_mechanism_catalog
from companion_daemon.world_v2.character_interior.inbound_context_window import (
    bounded_inbound_context,
)
from companion_daemon.world_v2.plugins import (
    CORE_PLUGIN_IDS,
    BaseWorldPlugin,
    PluginDomainSpec,
    PluginRegistry,
    build_default_plugin_registry,
    default_plugin_registry,
)


def test_default_plugin_registry_registers_all_eight_core_organs_and_verifies_ownership() -> None:
    reg = default_plugin_registry()
    registered_ids = tuple(p.plugin_id for p in reg.plugins())
    assert registered_ids == CORE_PLUGIN_IDS
    assert len(registered_ids) == 8

    errors = reg.verify_module_ownership(Path.cwd())
    assert errors == []

    for plugin in reg.plugins():
        assert plugin.spec.title_zh
        assert plugin.spec.phases
        assert plugin.spec.capabilities
        assert plugin.spec.hard_boundaries
        assert plugin.spec.summary


def test_plugin_registry_enable_disable_and_present_hooks() -> None:
    reg = build_default_plugin_registry()
    assert reg.is_enabled("perception_bilibili")
    reg.disable("perception_bilibili")
    assert not reg.is_enabled("perception_bilibili")
    assert "perception_bilibili" not in [p.plugin_id for p in reg.plugins()]
    assert "perception_bilibili" in [p.plugin_id for p in reg.plugins(include_disabled=True)]

    reg.enable("perception_bilibili")
    assert reg.is_enabled("perception_bilibili")

    called: list[str] = []

    class _CustomHookPlugin(BaseWorldPlugin):
        def __init__(self) -> None:
            super().__init__(
                PluginDomainSpec(
                    plugin_id="custom_probe",
                    title_zh="测试探针插件",
                    phases=("present",),
                    owned_modules=("src/companion_daemon/world_v2/plugins/bus.py",),
                    material_slices=("perception",),
                    capabilities=("test_hook",),
                    hard_boundaries=("read_only_annotation",),
                    summary="测试插件钩子",
                )
            )

        def enrich_inbound_present(
            self,
            packet: dict[str, object],
            materials: dict[str, object],
        ) -> None:
            _ = (packet, materials)
            called.append(self.plugin_id)

    reg.register(_CustomHookPlugin())
    executed = reg.run_present_hooks({}, {})
    assert "custom_probe" in executed
    assert called == ["custom_probe"]


def test_bounded_inbound_context_and_inspect_all_across_eight_plugins() -> None:
    packet = {
        "current_trigger_message": {"text": "今天过得怎么样？"},
        "inner_life_snapshot": {
            "cursor": {"logical_time": "2026-11-12T20:00:00+08:00"},
            "materials": {
                "relationship": [
                    {
                        "stage": "close_friend",
                        "variables": {"closeness_bp": 6200, "trust_bp": 6500, "mutuality_bp": 5800},
                    }
                ],
                "perception": [
                    {
                        "influence_id": "perc:bili:1",
                        "accepted_at": "2026-11-12T19:00:00+08:00",
                        "headline": "小猫踩奶合集",
                    }
                ],
                "moments_i_can_share": {
                    "available_count": 2,
                    "items": [],
                },
                "protagonist_npc_relationships": [
                    {"npc_ref": "npc:roommate-lin", "summary": "室友"}
                ],
            },
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": {"S01": "perc:bili:1"},
            "world_claim_source_refs": {"current_world": ["S01"]},
        },
    }
    bounded = bounded_inbound_context(packet)
    mats = bounded["inner_life_snapshot"]["materials"]
    cw = bounded["context_window"]
    inspected = default_plugin_registry().inspect_all(mats, cw)

    assert set(inspected.keys()) == set(CORE_PLUGIN_IDS)
    assert inspected["perception_bilibili"]["browsed_item_count"] == 1
    assert inspected["media_embodiment"]["shareable_photo_count"] == 2
    assert inspected["affect_relationship"]["relationship_stage"] == "close_friend"
    assert inspected["campus_life"]["active_npc_count"] == 1
    assert inspected["memory_atlas"]["citable_shortcut_count"] == 1

    # Verify mechanism catalog remains 100% green after archiving dead code and adding plugins
    report = verify_mechanism_catalog(
        Path("configs/mechanism_closure.yaml"),
        repo_root=Path.cwd(),
    )
    assert report.errors == ()
