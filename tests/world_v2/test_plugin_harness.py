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


def test_unified_inner_mind_continuity_and_proactive_disclosure_dedup() -> None:
    import json
    from companion_daemon.world_v2.character_interior.structured_role import (
        _build_proactive_attention_spotlight,
    )
    from companion_daemon.world_v2.plugins.memory_atlas import _build_core_life_atlas
    from companion_daemon.world_v2.plugins.memory_atlas.disclosure_ledger import (
        ChatDisclosureLedger,
        _expand_disclosed_ref_keys,
        _extract_proposal_attended_refs,
    )

    prop_json = json.dumps(
        {
            "evidence_refs": [
                {"ref_id": "event:external-perception:perception:abc123"}
            ],
            "proposed_changes": [],
        }
    )
    attended = _extract_proposal_attended_refs("proposal:proactive:test1", prop_json)
    assert "event:external-perception:perception:abc123" in attended
    expanded = _expand_disclosed_ref_keys("event:external-perception:perception:abc123")
    assert "life-influence:external-perception:abc123" in expanded

    ledger = ChatDisclosureLedger(
        disclosed_claims_by_ref={
            "life-influence:external-perception:abc123": {
                "claim_text": "灭霸穿校服跑早操的视频太逗了",
                "scope": "attended_disclosure",
                "proposal_id": "proposal:proactive:test1",
            }
        }
    )
    assert "life-influence:external-perception:abc123" in ledger.disclosed_source_refs

    materials = {
        "relationship": [{"stage": "close_friend", "variables": {"closeness_bp": 6000, "trust_bp": 6000, "mutuality_bp": 4500, "respect_bp": 6000}}],
        "since_he_last_spoke": {"seconds": 360000, "prior_silence_human": "4天"},
        "recent_dialogue": [
            {
                "speaker": "counterpart",
                "dialogue_id": "dlg:cp1",
                "text": "最近在赶开题报告，老师催得紧",
                "occurred_at": "2026-11-10T21:00:00+08:00",
            },
            {
                "speaker": "companion",
                "dialogue_id": "dlg:own1",
                "text": "早说呀，那你赶紧忙完早点睡",
                "occurred_at": "2026-11-10T21:05:00+08:00",
            },
            {
                "speaker": "companion",
                "dialogue_id": "dlg:own2",
                "text": "灭霸穿校服跑早操那个视频笑死我了",
                "occurred_at": "2026-11-13T10:00:00+08:00",
            },
        ],
        "private_impressions": [
            {"source_ref": "imp:1", "reflection_summary": "递过台阶够数了，不能再贴上去"},
        ],
        "perception": [
            {
                "source_ref": "life-influence:external-perception:abc123",
                "headline": "灭霸穿校服跑早操",
                "subjective_summary": "灭霸穿校服跑早操也太离谱了",
            }
        ],
    }
    shortcuts = [
        {
            "alias": "S01",
            "slice": "automatic_prefetch",
            "preview": "他：最近在赶开题报告，老师催得紧",
            "counterpart_utterance": True,
            "counterpart_excerpt": "最近在赶开题报告，老师催得紧",
            "when_local": "2天前",
            "scopes": ["counterpart_history"],
        }
    ]
    atlas = _build_core_life_atlas(
        materials,
        shortcuts,
        boundaries={"source_ref_aliases": {"S01": "dlg:cp1"}},
    )
    claims = atlas.get("counterpart_recent_claims_and_facts", [])
    assert any("➔ 我当时回：“早说呀，那你赶紧忙完早点睡”" in item for item in claims)
    milestones = atlas.get("shared_history_and_relationship_milestones", [])
    assert any(item.startswith("[近期互动脉络]") and "连续发了2条尚未见他回复" in item for item in milestones)

    # Check spotlight filters out already-disclosed perception and avoids pretext pairing when unanswered >= 2
    for idx in range(10):
        spot = _build_proactive_attention_spotlight(
            snapshot={"snapshot_id": f"snap:{idx}", "materials": materials},
            trigger_ref=f"trig:{idx}",
            citeable_sources={"items": []},
            disclosed_refs=ledger.disclosed_source_refs,
            disclosed_texts=("灭霸穿校服跑早操那个视频笑死我了",),
        )
        if spot is not None:
            assert spot["focus_kind"] == "private_impression"
            assert "peripheral_material" not in spot
            assert "旁敲侧击" not in str(spot.get("note", ""))


def test_structured_role_unifies_all_subjective_purposes_from_unsliced_inner_continuity() -> None:
    import json
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from companion_daemon.world_v2.character_interior.contracts import _InteriorCapabilityManifest
    from companion_daemon.world_v2.character_interior.living_frame import configured_living_frame
    from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
    from companion_daemon.world_v2.character_interior.structured_role import (
        StructuredCharacterRoleFaculty,
    )
    from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame

    class _DummyModel:
        model = "fixture-role-model"
        supports_required_tool_choice = True

        async def complete(self, *args: object, **kwargs: object) -> str:
            del args, kwargs
            return "{}"

        async def complete_json(self, *args: object, **kwargs: object) -> str:
            del args, kwargs
            return "{}"

    full_materials = {
        "relationship": [
            {
                "stage": "close_friend",
                "variables": {
                    "closeness_bp": 6200,
                    "trust_bp": 6400,
                    "mutuality_bp": 5500,
                    "respect_bp": 6400,
                },
            }
        ],
        "private_impressions": [
            {
                "source_ref": "imp:1",
                "reflection_summary": "昨晚聊完心里那股别扭已经散了，但还是惦记着今天的事",
            }
        ],
        "recent_dialogue": [
            {
                "speaker": "counterpart",
                "dialogue_id": "dlg:1",
                "text": "这周末去看展览吗",
                "occurred_at": "2026-11-16T20:00:00+08:00",
            },
            {
                "speaker": "companion",
                "dialogue_id": "dlg:2",
                "text": "好呀，我也想去",
                "occurred_at": "2026-11-16T20:05:00+08:00",
            },
        ],
        "lived_moment": "此刻正在：在宿舍书桌前整理笔记；此刻情绪余波：心里挺踏实的。",
        "source_refs": ["source:private_self"],
    }

    fake_snapshot = SimpleNamespace(
        snapshot_id="inner-life-snapshot:sha256:" + ("0" * 64),
        world_id="world:test",
        actor_ref="agent:companion",
        logical_time=datetime(2026, 11, 16, 12, 10, tzinfo=UTC),
        snapshot_compiler=SimpleNamespace(value="test-compiler.1"),
        life_source_origin=None,
        source_refs=("source:private_self",),
        materials=full_materials,
        model_view=lambda *, include_lifecycle_states=False: {
            "contract": "inner-life-snapshot.1",
            "availability": "available",
            "snapshot_id": "inner-life-snapshot:sha256:" + ("0" * 64),
            "world_id": "world:test",
            "actor_ref": "agent:companion",
            "materials": dict(full_materials),
            "source_refs": ["source:private_self"],
            "source_inventory": [],
        },
    )

    faculty = StructuredCharacterRoleFaculty(
        model=_DummyModel(),
        model_id="fixture-role-model",
        character_disposition=configured_living_frame(
            CompanionIdentityFrame(
                companion_name="沈知栀",
                counterpart_name="Geoff",
                personality_frame="有自己独立生活的女大学生",
            )
        ),
    )

    for purpose, cap_kind, payload_obj in (
        ("media_selection", "media_selection", {"offered_tokens": ["m0"]}),
        ("external_perception_attention", "external_perception_attention", {"candidates": []}),
        (
            "private_impression_reflection",
            "private_impression_reflection",
            {"short_tokens": ["s0"], "anchor_short_tokens": ["s0"]},
        ),
        (
            "experience_memory_retention",
            "experience_memory_retention",
            {
                "source_kind": "companion_lived_experience",
                "predicate_code": "preference.likes",
                "verified_experience_text": "今天去看了旧书摊",
            },
        ),
    ):
        cap_json = json.dumps(payload_obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        import hashlib
        cap = _InteriorCapabilityManifest(
            capability_ref=f"capability:{purpose}:1",
            capability_kind=cap_kind,
            payload_json=cap_json,
            payload_hash="sha256:" + hashlib.sha256(cap_json.encode()).hexdigest(),
            source_refs=("source:private_self",),
        )
        req = _InteriorRoleRequest.model_construct(
            inner_turn_id=f"turn:{purpose}",
            phase="consider",
            subject_ref=f"subj:{purpose}",
            trigger_ref="source:private_self",
            purpose=purpose,
            context_note="test unified continuity",
            subject_source_refs=("source:private_self",),
            capability_manifest=cap,
            snapshot=fake_snapshot,
            source_reference_contract=None,
            recall_completed=False,
            recall_parent_author_lineage=None,
            recall_parent_usage_json=None,
            correction_ordinal=0,
            correction_failure_code=None,
            correction_failure_detail=None,
            correction_rejected_expression=None,
            correction_rejected_role_result=None,
        )
        messages = faculty._base_messages(req, contract=faculty._resolve_contract(req))
        user_payload = json.loads(messages[1]["content"])
        assert "lived_moment" not in user_payload["inner_life_snapshot"]["materials"]
        assert "core_life_atlas" in user_payload
        narrative = user_payload.get("inner_continuity_narrative", "")
        assert "在宿舍书桌前整理笔记" in narrative
        assert "昨晚聊完心里那股别扭已经散了" in narrative


def test_counterpart_perception_time_anchors_and_temperature_contrast() -> None:
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    from companion_daemon.world_v2.plugins.affect_relationship import _build_inner_continuity_narrative
    from companion_daemon.world_v2.plugins.memory_atlas import _build_core_life_atlas

    sh = ZoneInfo("Asia/Shanghai")
    # Today is Tuesday 2026-11-17 15:00+08:00; counterpart spoke on Monday 2026-11-09 (8 days ago) saying "我下周二要去看牙"
    now = datetime(2026, 11, 17, 15, 0, tzinfo=sh).astimezone(timezone.utc)
    mats = {
        "relationship": [{"stage": "friend", "variables": {"closeness_bp": 3500, "trust_bp": 3200, "mutuality_bp": 3300, "respect_bp": 4000}}],
        "relevant_facts": [
            {
                "source_ref": "fact:dentist",
                "subject_ref": "user:geoff",
                "predicate_code": "custom.dental_appointment",
                "occurred_at": "2026-11-09T20:00:00+08:00",
                "text": "我下周二要去医院看牙拔智齿，想想就疼",
            }
        ],
        "recent_dialogue": [
            {"speaker": "companion", "dialogue_id": "d1", "text": "那你今天怎么样", "occurred_at": "2026-11-17T10:00:00+08:00"},
            {"speaker": "counterpart", "dialogue_id": "d2", "text": "这几天先把接口重构和压测收尾了，忙得飞起", "occurred_at": "2026-11-17T10:02:00+08:00"},
            {"speaker": "companion", "dialogue_id": "d3", "text": "听起来挺累的", "occurred_at": "2026-11-17T10:04:00+08:00"},
            {"speaker": "counterpart", "dialogue_id": "d4", "text": "嗯", "occurred_at": "2026-11-17T12:00:00+08:00"},
            {"speaker": "companion", "dialogue_id": "d5", "text": "吃饭了吗", "occurred_at": "2026-11-17T12:05:00+08:00"},
            {"speaker": "counterpart", "dialogue_id": "d6", "text": "吃过", "occurred_at": "2026-11-17T14:50:00+08:00"},
        ],
    }
    lm = _rendered_lived_moment(mats, now, actor_ref="agent:companion") or ""
    assert "今日到点｜他8天前曾提过今天" in lm
    assert "看牙拔智齿" in lm

    atlas_no_sc = _build_core_life_atlas({**mats, "lived_moment": lm}, [], logical_time=now.isoformat())
    claims = atlas_no_sc.get("counterpart_recent_claims_and_facts", [])
    assert claims and "[今日到点｜他8天前曾提过今天]" in claims[0]

    cont = _build_inner_continuity_narrative({**mats, "lived_moment": lm}, core_life_atlas=atlas_no_sc)
    assert "刚好到点的他的事：[今日到点｜他8天前曾提过今天]" in cont

    # Non-due counterpart facts remain only in atlas, not spoon-fed into inner_continuity_narrative
    mats_nondue = {
        **mats,
        "relevant_facts": [
            {
                "source_ref": "fact:coffee",
                "subject_ref": "user:geoff",
                "predicate_code": "custom.casual_note",
                "occurred_at": "2026-11-15T20:00:00+08:00",
                "text": "这几天晚上一直加班调代码",
            }
        ],
    }
    lm_nd = _rendered_lived_moment(mats_nondue, now, actor_ref="agent:companion") or ""
    atlas_nd = _build_core_life_atlas({**mats_nondue, "lived_moment": lm_nd}, [], logical_time=now.isoformat())
    assert any("加班调代码" in c for c in atlas_nd.get("counterpart_recent_claims_and_facts", []))
    cont_nd = _build_inner_continuity_narrative({**mats_nondue, "lived_moment": lm_nd}, core_life_atlas=atlas_nd)
    assert "刚好到点的他的事" not in cont_nd

    # Verify perfunctory contrast is surfaced when early messages were substantial (>14 chars) and latest 2 collapsed (<=4 chars)
    mats_cold = {
        **mats,
        "recent_dialogue": [
            {"speaker": "counterpart", "dialogue_id": "d0", "text": "我昨天刚把那堆旧书和电脑配件都收拾整理完了", "occurred_at": "2026-11-15T10:00:00+08:00"},
            {"speaker": "counterpart", "dialogue_id": "d2", "text": "这几天先把接口重构和压测收尾了，忙得飞起", "occurred_at": "2026-11-16T10:02:00+08:00"},
            {"speaker": "counterpart", "dialogue_id": "d4", "text": "嗯", "occurred_at": "2026-11-17T12:00:00+08:00"},
            {"speaker": "counterpart", "dialogue_id": "d6", "text": "行", "occurred_at": "2026-11-17T14:50:00+08:00"},
        ],
    }
    atlas_cold = _build_core_life_atlas(mats_cold, [], logical_time=now.isoformat())
    assert any("明显变简短冷淡" in m for m in atlas_cold.get("shared_history_and_relationship_milestones", []))

    # Verify attentive warm pattern
    mats_warm = {
        **mats,
        "recent_dialogue": [
            {"speaker": "companion", "dialogue_id": "w0", "text": "下午上课去了吗", "occurred_at": "2026-11-17T14:40:00+08:00"},
            {"speaker": "counterpart", "dialogue_id": "w1", "text": "刚忙完手头这一摊就来看手机，你今天英语课怎么样呀", "occurred_at": "2026-11-17T14:41:00+08:00"},
            {"speaker": "companion", "dialogue_id": "w2", "text": "刚下课准备走回宿舍", "occurred_at": "2026-11-17T14:42:00+08:00"},
            {"speaker": "counterpart", "dialogue_id": "w3", "text": "对了之前说过那个展览，这周末有空的话我陪你去", "occurred_at": "2026-11-17T14:43:00+08:00"},
        ],
    }
    atlas_warm = _build_core_life_atlas(mats_warm, [], logical_time=now.isoformat())
    assert any("上心热络" in m for m in atlas_warm.get("shared_history_and_relationship_milestones", []))


def test_calendar_anchors_activity_phase_and_proactive_prefix_cache() -> None:
    import hashlib
    import json
    import os
    from datetime import date, datetime, timezone
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo
    from companion_daemon.world_v2.character_interior.contracts import (
        _InteriorCapabilityManifest,
        _rendered_lived_moment,
    )
    from companion_daemon.world_v2.character_interior.living_frame import configured_living_frame
    from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
    from companion_daemon.world_v2.character_interior.structured_role import (
        StructuredCharacterRoleFaculty,
    )
    from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame
    from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
    from companion_daemon.world_v2.plugins.campus_life.walking_in import _walking_in_activity
    from companion_daemon.world_v2.plugins.fate_world.walking_in import _calendar_day_phrase
    from companion_daemon.world_v2.plugins.memory_atlas.spontaneous_recall import (
        _resolve_prospective_date_anchor,
    )

    sh = ZoneInfo("Asia/Shanghai")
    # 1) Calendar holiday & ISO date matching + weekend/calendar phrase
    due_rank_iso, due_tag_iso = _resolve_prospective_date_anchor(
        "我2026-11-17要去体检", date(2026, 11, 10), date(2026, 11, 17)
    )
    assert due_rank_iso == 0 and "今日到点" in due_tag_iso
    due_rank_hol, due_tag_hol = _resolve_prospective_date_anchor(
        "圣诞节晚上我请你吃饭", date(2026, 12, 10), date(2026, 12, 25)
    )
    assert due_rank_hol == 0 and "今日到点" in due_tag_hol
    cal_str = _calendar_day_phrase(
        datetime(2026, 12, 25, 19, 0, tzinfo=sh),
        {"calendar_context_tags": ["term:exam_week"]},
    )
    assert cal_str is not None and "圣诞节" in cal_str and "周五" in cal_str and "考试周" in cal_str

    # 2) Zero-cost activity phase evolution & between-event transition gap
    now_dt = datetime(2026, 11, 17, 15, 0, tzinfo=sh)
    act_line = _walking_in_activity(
        current_activities=[
            {
                "accepted_intention": "在图书馆二楼自习室整理英语阅读笔记",
                "active_since": "2026-11-17T14:15:00+08:00",
            }
        ],
        recently_ended_activities=[],
        situation=[],
        logical_time=now_dt,
    )
    assert act_line is not None and "正投入中段" in act_line

    gap_line = _walking_in_activity(
        current_activities=[],
        recently_ended_activities=[],
        situation=[],
        pending_world_occurrences=[],
        world_planning=[
            {
                "world_planning": {
                    "upcoming": [
                        {
                            "status": "scheduled",
                            "title": "大学英语读写课",
                            "starts_at": "2026-11-17T14:00:00+08:00",
                            "ends_at": "2026-11-17T14:50:00+08:00",
                        }
                    ]
                }
            }
        ],
        logical_time=now_dt,
    )
    assert gap_line is not None and "此刻间隙：" in gap_line and "大学英语读写课刚结束约10分钟" in gap_line

    # 3) Proactive contact prefix stability across consecutive turns
    class _DummyModel:
        model = "fixture-role-model"
        supports_required_tool_choice = True

        async def complete(self, *args: object, **kwargs: object) -> str:
            return "{}"

        async def complete_json(self, *args: object, **kwargs: object) -> str:
            return "{}"

    faculty = StructuredCharacterRoleFaculty(
        model=_DummyModel(),
        model_id="fixture-role-model",
        reference_wire=True,
        character_disposition=configured_living_frame(
            CompanionIdentityFrame(
                companion_name="沈知栀",
                counterpart_name="Geoff",
                personality_frame="有自己独立生活的女大学生",
            )
        ),
    )
    cap_json = json.dumps(
        {
            "contract": "character-interior-proactive-capability.1",
            "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
            "source_opportunity": {"source_kind": "spontaneous_contact"},
            "target_ref": "user:primary",
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    cap = _InteriorCapabilityManifest(
        capability_ref="capability:proactive:test",
        capability_kind="proactive_contact",
        payload_json=cap_json,
        payload_hash="sha256:" + hashlib.sha256(cap_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )

    wires: list[str] = []
    for idx, exp_text in enumerate(("刚在宿舍把书架理了一遍", "刚从图书馆出来走在回宿舍路上")):
        t_cur = datetime(2026, 11, 17, 15 + idx, 0, tzinfo=sh).astimezone(timezone.utc)
        mats = {
            "stable_self": [{"source_ref": "source:private_self", "text": "杭州在读女大学生"}],
            "relationship": [{"stage": "friend", "variables": {"closeness_bp": 3000}}],
            "recent_self_experiences": [{"source_ref": f"exp:{idx}", "what_happened": exp_text}],
            "lived_moment": _rendered_lived_moment(
                {
                    "recent_self_experiences": [{"source_ref": f"exp:{idx}", "what_happened": exp_text}],
                },
                t_cur,
                actor_ref="agent:companion",
            ),
        }
        snap = SimpleNamespace(
            snapshot_id=f"inner-life-snapshot:sha256:{idx:064d}",
            world_id="world:test",
            actor_ref="agent:companion",
            logical_time=t_cur,
            snapshot_compiler=SimpleNamespace(value="test-compiler.1"),
            life_source_origin=None,
            source_refs=("source:private_self",),
            materials=mats,
            model_view=lambda *, include_lifecycle_states=False, _m=mats, _i=idx: {
                "contract": "inner-life-snapshot.1",
                "availability": "available",
                "snapshot_id": f"inner-life-snapshot:sha256:{_i:064d}",
                "world_id": "world:test",
                "actor_ref": "agent:companion",
                "materials": dict(_m),
                "source_refs": ["source:private_self"],
                "source_inventory": [{"source_ref": "source:private_self", "scope": "stable_self"}],
            },
        )
        req = _InteriorRoleRequest.model_construct(
            inner_turn_id=f"turn:proactive:{idx}",
            phase="consider",
            subject_ref=f"subj:proactive:{idx}",
            trigger_ref=f"trig:proactive:{idx}",
            purpose="proactive_contact",
            context_note="prefix stability test",
            subject_source_refs=("source:private_self",),
            capability_manifest=cap,
            snapshot=snap,
            source_reference_contract=None,
            recall_completed=False,
            recall_parent_author_lineage=None,
            recall_parent_usage_json=None,
            correction_ordinal=0,
            correction_failure_code=None,
            correction_failure_detail=None,
            correction_rejected_expression=None,
            correction_rejected_role_result=None,
        )
        msgs = faculty._base_messages(req, contract=faculty._resolve_contract(req))
        wires.append(msgs[1]["content"])

    common = os.path.commonprefix(wires)
    assert "杭州在读女大学生" in common
    assert "刚在宿舍把书架理了一遍" not in common
    assert "turn:proactive:0" not in common


def test_disclosure_ledger_expiry_due_anchor_clause_and_silence_cleanup() -> None:
    import json
    from datetime import datetime, timezone
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo

    from companion_daemon.world_v2.memory_consolidation_contract import (
        HOST_SOURCE_BINDING,
        UNDERSTANDING_CONTRACT,
        expand_understanding_dispositions,
        tool_contract,
    )
    from companion_daemon.world_v2.plugins.affect_relationship import (
        _walking_in_impression,
        _walking_in_stage_posture,
        compact_affect_relationship_slices,
    )
    from companion_daemon.world_v2.plugins.memory_atlas.disclosure_ledger import (
        compile_chat_disclosure_ledger,
    )
    from companion_daemon.world_v2.plugins.memory_atlas.spontaneous_recall import (
        _walking_in_counterpart_recent_life,
    )

    sh = ZoneInfo("Asia/Shanghai")
    # 1. compile_chat_disclosure_ledger expires old proposals even if >512 events ahead and deduplicates parallel thoughts
    old_time = datetime(2026, 11, 17, 17, 25, tzinfo=sh).astimezone(timezone.utc)
    now_time = datetime(2026, 11, 27, 12, 30, tzinfo=sh).astimezone(timezone.utc)
    ev_refs = [
        SimpleNamespace(
            event_id=f"ev:{i}",
            world_revision=1000 + i,
            logical_time=old_time if i < 10 else now_time,
        )
        for i in range(600)
    ]
    stale_prop = json.dumps({"brief_rationale": "十天前的旧闪念不该留到今天", "proposed_changes": [{"kind": "noop"}]})
    fresh_prop_1 = json.dumps({"brief_rationale": "他刚落地虹桥就喊累，这趟航班折腾够呛", "proposed_changes": [{"kind": "noop"}]})
    fresh_prop_2 = json.dumps({"brief_rationale": "刚落地虹桥就说累死，这趟航班真是折腾够呛", "proposed_changes": [{"kind": "noop"}]})
    proj = SimpleNamespace(
        logical_time=now_time,
        execution_receipts=(),
        committed_world_event_refs=ev_refs,
        proposal_audits=[
            SimpleNamespace(
                proposal_id="proposal:character-interior-world-stimulus:old",
                proposal_json=stale_prop,
                event_ref="ev:missing",
                evaluated_world_revision=900,
                trigger_ref="trig:old",
            ),
            SimpleNamespace(
                proposal_id="proposal:character-interior-world-stimulus:f1",
                proposal_json=fresh_prop_1,
                event_ref="ev:598",
                evaluated_world_revision=1598,
                trigger_ref="trig:f1",
            ),
            SimpleNamespace(
                proposal_id="proposal:character-interior-world-stimulus:f2",
                proposal_json=fresh_prop_2,
                event_ref="ev:599",
                evaluated_world_revision=1599,
                trigger_ref="trig:f2",
            ),
        ],
    )
    ledger = compile_chat_disclosure_ledger(proj)
    assert all("十天前" not in item for item in ledger.recent_inner_stream)
    assert len(ledger.recent_inner_stream) == 1

    # 2. _walking_in_counterpart_recent_life strips unrelated leading chatter for due schedule anchors
    cp_life = _walking_in_counterpart_recent_life(
        relevant_facts=[
            {
                "subject_ref": "user:geoff",
                "predicate_code": "schedule.commitment",
                "occurred_at": "2026-11-17T17:28:00+08:00",
                "source_excerpt": "看你这几天也没理我，还在生我气啊？对了下周五11月27号我得去趟上海出差",
            }
        ],
        logical_time=now_time,
        materials={"recent_dialogue": []},
    )
    assert cp_life is not None
    assert "[今日到点｜他10天前曾提过今天]下周五11月27号我得去趟上海出差" in cp_life
    assert "还在生我气啊" not in cp_life

    # 3. Past impressions & understandings are NEVER silently censored by phrase blacklists;
    #    deduplication and objective recorded_before_recent_counterpart_replies timeline metadata remain intact.
    mats = {
        "logical_time": now_time.isoformat(),
        "recent_dialogue": [
            {"speaker": "counterpart", "text": "刚才拔完牙", "occurred_at": "2026-11-17T17:25:00+08:00"},
            {"speaker": "counterpart", "text": "刚落地虹桥，累死我了", "occurred_at": "2026-11-27T12:30:00+08:00"},
        ],
        "private_impressions": [
            {
                "source_ref": "imp:1",
                "reflection_summary": "八天没等来他一句主动，我递过的台阶够数了。",
                "first_seen": "2026-11-16T16:00:00Z",
                "last_supported": "2026-11-17T04:50:00Z",
                "expiry_condition": "until_relationship_stage_changes",
            },
            {
                "source_ref": "imp:2",
                "reflection_summary": "他今天真把出差提前记在心上了。",
                "first_seen": "2026-11-17T09:30:00Z",
                "last_supported": "2026-11-17T09:30:00Z",
                "expiry_condition": "until_counter_evidence",
            },
            {
                "source_ref": "imp:2dup",
                "reflection_summary": "他今天真把出差提前记在心上了。",
                "first_seen": "2026-11-17T09:29:00Z",
                "last_supported": "2026-11-17T09:29:00Z",
                "expiry_condition": "until_counter_evidence",
            },
        ],
    }
    imp_txt = _walking_in_impression(mats["private_impressions"], now_time, materials=mats)
    assert imp_txt is not None
    assert "八天没等来" in imp_txt
    assert "他今天真把出差提前记在心上了" in imp_txt

    compact_affect_relationship_slices(mats)
    kept_imps = mats["private_impressions"]
    # Exact duplicate (imp:2dup) is deduplicated, while both distinct recorded impressions remain uncensored
    assert len(kept_imps) == 2
    assert [row["source_ref"] for row in kept_imps] == ["imp:2", "imp:1"]
    assert all(row["recorded_before_recent_counterpart_replies"] is True for row in kept_imps)
    assert all(row["recorded_age"] for row in kept_imps)

    posture = _walking_in_stage_posture(
        [
            {
                "facet": "private_self",
                "selected_at": "2026-11-17T04:50:00Z",
                "summary": "家里生活费减半、勤工助学排班还没确认，我不能再把精力耗在等别人回消息上，跟Geoff这八天磨明白一件事：递过三回台阶就够了，日子得自己过稳",
            }
        ],
        materials=mats,
        logical_time=now_time,
    )
    assert posture is not None
    assert "家里生活费减半" in posture
    assert "勤工助学排班" in posture
    assert "日子得自己过稳" in posture
    assert "八天磨明白" in posture

    # 4. memory_consolidation contract strips null-padding stubs and preserves predecessor_tokens enum
    expanded = expand_understanding_dispositions(
        {
            "choices": [],
            "understandings": [
                {
                    "disposition": "retain",
                    "predecessor_tokens": [],
                    "facet": "counterpart_portrait",
                    "summary": "他忙起来顾不上看手机，但提前报备的事会记住。",
                    "confidence_bp": 8000,
                    "evidence_quotes": [{"source_token": "m0", "quote": "q"}],
                },
                {
                    "disposition": "retain",
                    "predecessor_tokens": ["u0"],
                    "facet": "private_self",
                    "summary": "",
                    "confidence_bp": 0,
                    "evidence_quotes": [],
                },
            ],
        }
    )
    assert len(expanded["understandings"]) == 1
    assert expanded["understandings"][0]["operation"] == "retain"
    contract = tool_contract(
        capability_payload={
            "world_id": "world:test",
            "offered_tokens": ["m0"],
            "understanding_tokens": ["u0", "u1"],
            "understanding_source_tokens": ["m0", "k0"],
            "understanding_contract": UNDERSTANDING_CONTRACT,
            "source_binding": HOST_SOURCE_BINDING,
        },
        source_refs=("mem:1",),
        recall_allowed=False,
        compact_synthesis_transport=True,
        named_choices=True,
        quote_handles=True,
    )
    props = contract.provider_tools[0]["function"]["parameters"]["anyOf"][0]["properties"]
    u_props = props["decision"]["properties"]["payload"]["properties"]["understandings"]["items"]["properties"]
    assert u_props["predecessor_tokens"]["items"]["enum"] == ["u0", "u1"]
    assert u_props["predecessor_tokens"]["maxItems"] == 4
    assert u_props["evidence_quotes"]["minItems"] == 1
    assert u_props["evidence_quotes"]["maxItems"] == 4


def test_low_cost_daily_living_and_background_dedup_guards(monkeypatch) -> None:
    import asyncio
    from datetime import UTC, datetime, timedelta
    import hashlib
    import json
    from types import SimpleNamespace
    from zoneinfo import ZoneInfo

    from companion_daemon.world_v2.character_interior.run_result import (
        CausalOpportunityPolicy,
    )
    from companion_daemon.world_v2.character_interior.world_stimulus import (
        CharacterInteriorWorldStimulusRuntime,
    )
    from companion_daemon.world_v2.plugins.campus_life.walking_in import (
        _routine_slot_baseline_clause,
        _walking_in_activity,
    )
    from companion_daemon.world_v2.plugins.fate_world.walking_in import (
        _walking_in_ambient_scene,
    )
    from companion_daemon.world_v2.social_initiative import (
        SocialInitiativeCompiler,
        SocialInitiativePolicy,
    )

    sh = ZoneInfo("Asia/Shanghai")

    # 1. Extended schedule afterglow (2h after class) & routine baseline fallback
    now_2h_after = datetime(2026, 11, 17, 17, 20, tzinfo=sh)
    afterglow_line = _walking_in_activity(
        current_activities=[],
        recently_ended_activities=[],
        situation=[],
        pending_world_occurrences=[],
        world_planning=[
            {
                "world_planning": {
                    "upcoming": [
                        {
                            "status": "scheduled",
                            "title": "周二大学英语",
                            "starts_at": "2026-11-17T14:00:00+08:00",
                            "ends_at": "2026-11-17T15:30:00+08:00",
                        }
                    ]
                }
            }
        ],
        logical_time=now_2h_after,
    )
    assert afterglow_line is not None
    assert "此刻间隙：周二大学英语已结束" in afterglow_line
    assert "课后日常空档" in afterglow_line

    dorm_bio = [
        {
            "season": "autumn",
            "current_residence_context_tags": ["residence:campus_dorm"],
            "settled_biographical_coordinates": [
                {
                    "coordinate_ref": "coord:dorm",
                    "category": "residence",
                    "summary": "住华东师范大学四人间宿舍",
                    "privacy_class": "personal",
                }
            ],
        }
    ]
    baseline_only = _walking_in_activity(
        current_activities=[],
        recently_ended_activities=[],
        situation=[],
        pending_world_occurrences=[],
        world_planning=[],
        biographical_context=dorm_bio,
        logical_time=now_2h_after,
    )
    assert baseline_only is not None
    assert "此刻所处日常时段：" in baseline_only
    assert "惯常作息底色" in baseline_only
    jiaxing_morning = _routine_slot_baseline_clause(
        datetime(2026, 8, 17, 8, 15, tzinfo=sh),
        biographical_context={"current_residence_context_tags": ["residence:family_home_jiaxing"]},
    )
    assert jiaxing_morning is not None and "家里" in jiaxing_morning

    # 2. Seasonal sky/atmosphere phrase & evening dorm roommate spatial background
    evening_dt = datetime(2026, 11, 17, 20, 15, tzinfo=sh)
    ambient_evening = _walking_in_ambient_scene(dorm_bio, logical_time=evening_dt)
    assert ambient_evening is not None
    assert "11月中旬·" in ambient_evening
    assert "晚间室友通常也在宿舍里各忙各的（仅作空间背景）" in ambient_evening

    # 3. _post_silent_consideration refuses post_silent -> post_silent and situation-independent chains
    class _GuardLedger:
        blocks_event_loop = False
        world_id = "world:test"

        def find_trigger_completion(self, trigger_id: str):
            raise AssertionError(f"should not resolve completion for non-chainable {trigger_id}")

    compiler = SocialInitiativeCompiler(
        ledger=_GuardLedger(),  # type: ignore[arg-type]
        actor_ref="agent:companion",
        policy=SocialInitiativePolicy(),
    )
    t0 = datetime(2026, 11, 17, 12, 0, tzinfo=UTC)
    clock_id = "event:clock:1"
    settled_id = "event:life-aftermath:settlement:occurrence:1"
    post_silent_proc = SimpleNamespace(
        process_kind="proactive_action_deliberation",
        state="terminal",
        runtime_outcome_ref="proactive:silent",
        source_evidence_ref=clock_id,
        trigger_id="trigger:proactive:prev-post-silent",
        trigger_ref="proactive-consideration:consideration:social-initiative:post-silent:abc:def",
    )
    sit_indep_proc = SimpleNamespace(
        process_kind="proactive_action_deliberation",
        state="terminal",
        runtime_outcome_ref="proactive:silent",
        source_evidence_ref=settled_id,
        trigger_id="trigger:proactive:prev-sit-indep",
        trigger_ref="proactive-consideration:consideration:social-initiative:situation-independent:123",
    )
    proj_for_post = SimpleNamespace(
        logical_time=t0 + timedelta(hours=4),
        message_observations=(),
        trigger_processes=(sit_indep_proc, post_silent_proc),
        committed_world_event_refs=(
            SimpleNamespace(event_id=clock_id, event_type="ClockAdvanced", world_revision=10, logical_time=t0),
            SimpleNamespace(event_id=settled_id, event_type="WorldOccurrenceSettled", world_revision=11, logical_time=t0),
        ),
        relationship_states=(),
        affect_episodes=(),
        plans=(),
    )
    assert asyncio.run(compiler._post_silent_consideration(proj_for_post, t0 + timedelta(hours=4))) is None
    assert not asyncio.run(compiler._post_silent_chain_active(proj_for_post))

    # 4. _opportunity_is_expired expires silence_appraisal once user replies after receipt
    monkeypatch.setenv("WORLD_V2_PRIVATE_IMPRESSION_MIN_INTERVAL_SECONDS", "60")
    sent_at = datetime(2026, 11, 17, 10, 0, tzinfo=UTC)
    opened_at = sent_at + timedelta(hours=1)
    world_id = "world:silence-expire-test"
    trigger_id = "silence-stage:act-1:1h"
    digest_hex = hashlib.sha256(
        json.dumps(
            {"world_id": world_id, "trigger_id": trigger_id},
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
    ).hexdigest()
    opened_event_id = f"event:silence-appraisal:opened:{digest_hex}"
    receipt_ev = SimpleNamespace(
        event_id="event:receipt:100",
        event_type="ExecutionReceiptRecorded",
        correlation_id="corr:100",
        logical_time=sent_at,
        world_revision=100,
    )
    opened_ev = SimpleNamespace(
        event_id=opened_event_id,
        event_type="TriggerProcessOpened",
        correlation_id="corr:101",
        logical_time=opened_at,
        world_revision=101,
    )
    obs_after = SimpleNamespace(
        event_id="event:obs:105",
        event_type="ObservationRecorded",
        correlation_id="corr:105",
        logical_time=opened_at + timedelta(minutes=5),
        world_revision=105,
    )
    silence_proc = SimpleNamespace(process_kind="silence_appraisal", trigger_id=trigger_id)
    rt = object.__new__(CharacterInteriorWorldStimulusRuntime)
    rt._world_id = world_id
    rt._opportunity_runtime = SimpleNamespace(is_expired=lambda *args, **kwargs: False)
    pol = CausalOpportunityPolicy(merge_window_seconds=60, expiry_seconds=86_400)
    proj_before_reply = SimpleNamespace(
        world_id=world_id,
        committed_world_event_refs=(receipt_ev, opened_ev),
        message_observations=(SimpleNamespace(world_revision=90),),
    )
    assert not rt._opportunity_is_expired(
        source_events=(receipt_ev,),
        at=opened_at + timedelta(minutes=10),
        policy=pol,
        processes=(silence_proc,),
        projection=proj_before_reply,
    )
    proj_after_reply = SimpleNamespace(
        world_id=world_id,
        committed_world_event_refs=(receipt_ev, opened_ev, obs_after),
        message_observations=(SimpleNamespace(world_revision=105),),
    )
    assert rt._opportunity_is_expired(
        source_events=(receipt_ev,),
        at=opened_at + timedelta(minutes=10),
        policy=pol,
        processes=(silence_proc,),
        projection=proj_after_reply,
    )

    # 5. End-to-end wire pass-through on production-shaped biographical_context (empty coordinates)
    from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
    from companion_daemon.world_v2.model_context_reading import present_context_evidence
    from companion_daemon.world_v2.plugins.affect_relationship import (
        _build_inner_continuity_narrative,
    )

    prod_bio = [
        {
            "season": "autumn",
            "current_residence_context_tags": ["residence:campus_dorm"],
            "settled_biographical_coordinates": [],
        }
    ]
    prod_mats = {
        "biographical_context": prod_bio,
        "recent_dialogue": {
            "stable_turns": [],
            "volatile_last_turn": {
                "dialogue_id": "d:now",
                "speaker": "counterpart",
                "text": "晚上在忙嘛",
                "occurred_at": evening_dt.isoformat(),
            },
        },
    }
    prod_lived = _rendered_lived_moment(prod_mats, evening_dt, actor_ref="agent:companion")
    assert prod_lived is not None
    assert "此刻所处日常时段：" in prod_lived
    assert "眼前环境余光：校内宿舍起居空间" in prod_lived
    assert "晚间室友通常也在宿舍里各忙各的" in prod_lived

    raw_wire_packet = {
        "inner_life_snapshot": {
            "contract": "inner-life-snapshot.1",
            "logical_time": evening_dt.isoformat(),
            "materials": {**prod_mats, "lived_moment": prod_lived},
        },
        "current_trigger_message": {"text": "晚上在忙嘛"},
    }
    bounded_wire = bounded_inbound_context(raw_wire_packet)
    cur_inner = bounded_wire["current_trigger_message"]["current_inner_moment"]
    assert "此刻所处日常时段：" in cur_inner
    assert "眼前环境余光：校内宿舍起居空间" in cur_inner
    assert "晚间室友通常也在宿舍里各忙各的" in cur_inner

    presented_wire = present_context_evidence(bounded_wire)
    pres_lived = presented_wire["inner_life_snapshot"]["materials"]["lived_moment"]["current_moment"]
    assert "此刻所处日常时段：" in pres_lived
    assert "眼前环境余光：校内宿舍起居空间" in pres_lived

    cont_text = _build_inner_continuity_narrative(
        {**prod_mats, "lived_moment": prod_lived},
        core_life_atlas={},
    )
    assert "此刻所处日常时段：" in cont_text

    # Verify schedule afterglow '此刻间隙：' also passes through bounded + presented wire
    gap_mats = {
        "world_planning": [
            {
                "world_planning": {
                    "upcoming": [
                        {
                            "status": "scheduled",
                            "title": "周二大学英语",
                            "starts_at": "2026-11-17T14:00:00+08:00",
                            "ends_at": "2026-11-17T15:30:00+08:00",
                        }
                    ]
                }
            }
        ],
    }
    gap_lived = _rendered_lived_moment(gap_mats, now_2h_after, actor_ref="agent:companion")
    assert gap_lived is not None and "此刻间隙：周二大学英语已结束" in gap_lived
    gap_bounded = bounded_inbound_context(
        {
            "inner_life_snapshot": {
                "contract": "inner-life-snapshot.1",
                "logical_time": now_2h_after.isoformat(),
                "materials": {**gap_mats, "lived_moment": gap_lived},
            },
            "current_trigger_message": {"text": "在干嘛"},
        }
    )
    assert "此刻间隙：周二大学英语已结束" in gap_bounded["current_trigger_message"]["current_inner_moment"]
    gap_presented = present_context_evidence(gap_bounded)
    assert "此刻间隙：周二大学英语已结束" in (
        gap_presented["inner_life_snapshot"]["materials"]["lived_moment"]["current_moment"]
    )


def test_proactive_contact_voice_dedup_telemetry_and_cache_order() -> None:
    import hashlib
    import json
    from datetime import UTC, datetime
    from types import SimpleNamespace
    from companion_daemon.world_v2.character_interior.contracts import _InteriorCapabilityManifest
    from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
        cache_ordered_background_material,
    )
    from companion_daemon.world_v2.character_interior.living_frame import configured_living_frame
    from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest
    from companion_daemon.world_v2.character_interior.structured_role import (
        StructuredCharacterRoleFaculty,
    )
    from companion_daemon.world_v2.companion_identity import CompanionIdentityFrame
    from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES
    from companion_daemon.world_v2.plugins.affect_relationship import _build_inner_continuity_narrative

    # 1. Deduplicate private_impression already surfaced via lived_moment and strip Bilibili telemetry
    dup_imp = "前十来天是我一个人在那儿等，今天聊开之后心里轻松了些，不用老端着"
    cont = _build_inner_continuity_narrative(
        {
            "lived_moment": f"此刻所处日常时段：晚间回寝。心里还搁着（2 天前记下的）：{dup_imp}。",
            "private_impressions": [
                {"source_ref": "imp:1", "reflection_summary": dup_imp},
                {"source_ref": "imp:2", "reflection_summary": "周三那次自习碰上停电，大家一起去操场散步还挺开心"},
            ],
        },
        core_life_atlas={
            "active_life_arcs_and_recent_clusters": [
                "B站热门视频《秋日散步记录》（BV号：BV11mss6CE6J）；UP主：某UP；分区：生活；数据：播放 58.2万 / 点赞 2.9万 / 弹幕 961",
            ]
        },
    )
    assert cont.count("前十来天是我一个人在那儿等") == 1
    assert "周三那次自习碰上停电" in cont
    assert "《秋日散步记录》" in cont
    assert "BV11mss6CE6J" not in cont
    assert "播放 58.2万" not in cont

    # 2. Proactive contact system prompt includes base_prompt & speech frame without self-priming clichés
    class _DummyModel:
        model = "fixture-role-model"
        supports_required_tool_choice = True

        async def complete(self, *args: object, **kwargs: object) -> str:
            return "{}"

        async def complete_json(self, *args: object, **kwargs: object) -> str:
            return "{}"

    frame = CompanionIdentityFrame(
        companion_name="沈知栀",
        counterpart_name="Geoff",
        base_prompt="你是沈知栀，在上海上学的女生，发的就是普通QQ私聊。",
        personality_frame="底色偏静、心思细腻",
        speech_frame="说话轻巧平实、短句半句话居多。",
    )
    faculty = StructuredCharacterRoleFaculty(
        model=_DummyModel(),
        model_id="fixture-role-model",
        character_disposition=configured_living_frame(frame),
        reference_wire=True,
    )
    cap_json = json.dumps(
        {
            "contract": "character-interior-proactive-capability.1",
            "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
            "source_opportunity": {"source_kind": "spontaneous_contact"},
            "target_ref": "user:primary",
        },
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    cap = _InteriorCapabilityManifest(
        capability_ref="capability:proactive:test",
        capability_kind="proactive_contact",
        payload_json=cap_json,
        payload_hash="sha256:" + hashlib.sha256(cap_json.encode()).hexdigest(),
        source_refs=("source:private_self",),
    )
    snap = SimpleNamespace(
        snapshot_id="inner-life-snapshot:sha256:" + ("1" * 64),
        world_id="world:test",
        actor_ref="agent:companion",
        logical_time=datetime(2026, 11, 19, 12, 49, tzinfo=UTC),
        snapshot_compiler=SimpleNamespace(value="test-compiler.1"),
        life_source_origin=None,
        source_refs=("source:private_self",),
        materials={
            "stable_self": [{"source_ref": "source:private_self", "text": "上海在读女生"}],
            "routine_background": {"daily_habits": []},
            "world_planning": [{"title": "周四文学理论"}],
            "perception": [{"headline": "B站热门视频《测试》（BV号：BV1test）；UP主：A；数据：播放 1万"}],
        },
        model_view=lambda *, include_lifecycle_states=False: {
            "contract": "inner-life-snapshot.1",
            "availability": "available",
            "snapshot_id": "inner-life-snapshot:sha256:" + ("1" * 64),
            "world_id": "world:test",
            "actor_ref": "agent:companion",
            "materials": {
                "stable_self": [{"source_ref": "source:private_self", "text": "上海在读女生"}],
                "routine_background": {"daily_habits": []},
                "world_planning": [{"title": "周四文学理论"}],
                "perception": [{"headline": "B站热门视频《测试》（BV号：BV1test）；UP主：A；数据：播放 1万"}],
            },
            "source_refs": ["source:private_self"],
            "source_inventory": [{"source_ref": "source:private_self", "scope": "stable_self"}],
        },
    )
    req = _InteriorRoleRequest.model_construct(
        inner_turn_id="turn:proactive:voice",
        phase="consider",
        subject_ref="subj:proactive:voice",
        trigger_ref="trig:proactive:voice",
        purpose="proactive_contact",
        context_note="voice test",
        subject_source_refs=("source:private_self",),
        capability_manifest=cap,
        snapshot=snap,
        source_reference_contract=None,
        recall_completed=False,
        recall_parent_author_lineage=None,
        recall_parent_usage_json=None,
        correction_ordinal=0,
        correction_failure_code=None,
        correction_failure_detail=None,
        correction_rejected_expression=None,
        correction_rejected_role_result=None,
    )
    msgs = faculty._base_messages(req, contract=faculty._resolve_contract(req))
    sys_msg = msgs[0]["content"]
    assert "你是沈知栀，在上海上学的女生" in sys_msg
    assert "说话轻巧平实、短句半句话居多" in sys_msg
    user_payload = json.loads(msgs[1]["content"])
    assert "base_prompt" not in user_payload["configured_character_disposition"]
    assert "speech" not in user_payload["configured_character_disposition"]
    assert "台阶递够了" not in user_payload["purpose_instruction"]
    assert "嘴硬找补" not in user_payload["purpose_instruction"]

    # 3. Prefix cache order: stable_self and routine_background precede volatile world_planning / perception
    ordered = cache_ordered_background_material(
        {
            "inner_life_snapshot": {
                "materials": {
                    "world_planning": [{"title": "x"}],
                    "perception": [{"headline": "y"}],
                    "routine_background": {"daily_habits": []},
                    "stable_self": [{"text": "z"}],
                }
            }
        }
    )
    mat_keys = list(ordered["inner_life_snapshot"]["materials"].keys())
    assert mat_keys.index("stable_self") < mat_keys.index("world_planning")
    assert mat_keys.index("routine_background") < mat_keys.index("perception")







