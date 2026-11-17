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
    report = verify_mechanism_catalog(
        Path("configs/mechanism_closure.yaml"),
        repo_root=Path.cwd(),
    )
    assert report.errors == ()


def test_domain_plugin_packages_expose_substantive_implementations() -> None:
    from companion_daemon.world_v2.plugins.affect_relationship import (
        _bp_intensity_label,
        _detelemetrize_inner_moment_bp,
        _walking_in_stage_posture,
        compact_affect_relationship_slices,
    )
    from companion_daemon.world_v2.plugins.campus_life import (
        _deduplicate_rolling_schedule_slices,
        _walking_in_activity,
        compact_campus_life_slices,
    )
    from companion_daemon.world_v2.plugins.dashboard import (
        DashboardHomeSnapshot,
        DashboardPublicProjectionAdapter,
    )
    from companion_daemon.world_v2.plugins.fate_world import (
        _to_first_person_self_reference,
        _walking_in_environment,
    )
    from companion_daemon.world_v2.plugins.media_embodiment import (
        compact_inbound_media_rows,
        compact_media_embodiment_slices,
    )
    from companion_daemon.world_v2.plugins.memory_atlas import (
        ChatDisclosureLedger,
        _strip_memory_boilerplate_prefix,
        _walking_in_spontaneous_memory_flash,
    )
    from companion_daemon.world_v2.plugins.perception_bilibili import (
        _walking_in_recent_browsed_tidbit,
    )
    from companion_daemon.world_v2.plugins.voice_doubao import (
        clean_spoken_text_for_tts,
        extract_voice_tag_and_clean_text,
    )

    assert _bp_intensity_label(7200) == "偏高"
    assert "3000" not in _detelemetrize_inner_moment_bp("curiosity=3000bp")
    assert _to_first_person_self_reference("沈知栀坐在窗边") == "我坐在窗边"
    assert (
        _strip_memory_boilerplate_prefix("[该经历或信息在World启动前已为该角色所知]今天在图书馆")
        == "今天在图书馆"
    )
    has_voice_tag, clean_text = extract_voice_tag_and_clean_text("[语音] 晚安呀")
    assert has_voice_tag is True
    assert clean_text == "晚安呀"
    assert clean_spoken_text_for_tts("哈哈（笑）真的吗") == "哈哈真的吗"
    assert callable(compact_affect_relationship_slices)
    assert callable(compact_campus_life_slices)
    assert callable(_deduplicate_rolling_schedule_slices)
    assert callable(_walking_in_activity)
    assert callable(_walking_in_stage_posture)
    assert callable(_walking_in_environment)
    assert callable(_walking_in_spontaneous_memory_flash)
    assert callable(_walking_in_recent_browsed_tidbit)
    assert callable(compact_inbound_media_rows)
    assert callable(compact_media_embodiment_slices)
    assert ChatDisclosureLedger is not None
    assert DashboardHomeSnapshot is not None
    assert DashboardPublicProjectionAdapter is not None

