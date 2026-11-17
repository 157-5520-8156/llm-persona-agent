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
    assert any("➔ 我当时回：「早说呀，那你赶紧忙完早点睡」" in item for item in claims)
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




