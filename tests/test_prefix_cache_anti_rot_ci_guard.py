"""Permanent CI Guard: Prefix Cache Anti-Rot Invariants (Wave D2 / B11).

Enforces byte-for-byte prompt prefix stability across:
  - inbound_turn Pass 1 <-> Pass 2 (Unified-Prefix Pre-Conscious Flash)
  - inbound_turn Turn N <-> Turn N+1 (Slim-4 wire + reference_wire + 0 health violations)
  - _INTERIOR_USER_PAYLOAD_ORDER static-before-snapshot / volatile-after-snapshot contract
  - proactive_contact Call N <-> Call N+1 (system, stable sN aliases, user prefix)
  - world_stimulus_appraisal Call N <-> Call N+1 (requires_life_source_review=True,
    recall_completed toggle, advancing logical_time, strict-tool $def/$defs reference aliasing)
  - Negative anti-rot self-tests proving injected ISO timestamps / UUIDs / trigger IDs fail fast.
"""
from __future__ import annotations

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
import importlib.util
import json
import os
from pathlib import Path
import sys

import pytest

from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    cache_ordered_inbound_material,
    compact_slim4_inbound_wire,
    dialogue_tail_inbound_material,
)
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
    _INTERIOR_USER_PAYLOAD_ORDER,
    _citeable_catalog_for_request,
)
from companion_daemon.world_v2.character_interior.unified_pre_impulse import (
    build_pass1_user_content,
    build_pass2_user_content,
    sample_unified_pre_impulse,
)
from companion_daemon.world_v2.reference_wire import (
    expand_reference_view,
    prepare_reference_view,
    reference_schema,
)

_REPO_ROOT = Path(__file__).resolve().parents[1]
_GUARD_SCRIPT = _REPO_ROOT / "scripts" / "ci" / "check_prefix_cache_stability.py"


def _load_guard_module():
    spec = importlib.util.spec_from_file_location("check_prefix_cache_stability", _GUARD_SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["check_prefix_cache_stability"] = module
    spec.loader.exec_module(module)
    return module


def test_inbound_pass1_and_pass2_share_exact_byte_prefix() -> None:
    guard = _load_guard_module()
    result = guard.check_inbound_pass1_pass2_prefix()
    assert result.passed, result.detail
    assert result.metrics["prefix_coverage_of_base"] == 1.0


def test_inbound_pass1_pass2_suffix_keys_preserve_strict_json_and_zero_prefix_drift() -> None:
    base_obj = {
        "expression_capabilities": {"supports_sticker": True, "supports_quote": True},
        "inner_life_snapshot": {
            "materials": {
                "stable_self": [{"text": "杭州平面设计师，平时爱煮咖啡和傍晚江边散步", "source_ref": "core:companion"}],
                "relevant_facts": [{"text": "对方晚上偶尔会写代码到很晚", "source_ref": "fact:work"}],
            }
        },
        "current_trigger_message": {"text": "刚到家"},
    }
    base = json.dumps(base_obj, ensure_ascii=False, separators=(",", ":"))
    p1 = build_pass1_user_content(base)
    p2_a = build_pass2_user_content(base, "先随口回一句辛苦了", shape="极短")
    p2_b = build_pass2_user_content(base, "打趣他今天总算早点收工", shape="随口")

    assert json.loads(p1)["current_trigger_message"] == {"text": "刚到家"}
    assert json.loads(p2_a)["current_trigger_message"] == {"text": "刚到家"}
    assert list(json.loads(p1).keys())[-1] == "pre_utterance_flash_request"
    assert list(json.loads(p2_a).keys())[-1] == "momentary_flash"

    # Exact byte-for-byte prefix through every byte prior to the closing brace
    expected_prefix = base[:-1]
    assert p1.startswith(expected_prefix)
    assert p2_a.startswith(expected_prefix)
    assert p2_b.startswith(expected_prefix)
    assert os.path.commonprefix([p1, p2_a, p2_b]).startswith(expected_prefix)


@pytest.mark.asyncio
async def test_sample_unified_pre_impulse_preserves_system_tools_and_prefix() -> None:
    guard = _load_guard_module()
    model = guard._StaticToolModel()
    system_prompt = "你是枝枝，保持自然随口聊天的节奏。"
    base = json.dumps(
        {"stable_block": "fixed-identity-and-facts", "current_trigger_message": {"text": "在干嘛"}},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    tools = [
        {
            "type": "function",
            "function": {
                "name": "emit_inbound_expression",
                "parameters": {"type": "object", "properties": {"beats": {"type": "array"}}},
            },
        }
    ]
    res = await sample_unified_pre_impulse(
        provider=model,
        system_content=system_prompt,
        base_user_content=base,
        temperature=1.2,
        tools=tools,
    )
    assert res is not None
    assert res.used_prefix_tools is True
    assert len(model.recorded_calls) == 1
    recorded = model.recorded_calls[0]
    assert recorded["messages"][0] == {"role": "system", "content": system_prompt}
    assert recorded["tools"] == tools
    assert recorded["tool_choice"] == "auto"
    assert str(recorded["messages"][1]["content"]).startswith(base[:-1])


def test_inbound_consecutive_turns_prefix_stability_and_slim4_health_zero_violations() -> None:
    guard = _load_guard_module()
    result = guard.check_inbound_consecutive_turns_prefix()
    assert result.passed, result.detail
    assert result.metrics["slim4_health_violations"] == 0
    assert result.metrics["shared_prefix_ratio"] >= 0.65


def test_inbound_consecutive_turns_no_stable_alias_renumbering_under_new_dialogue() -> None:
    guard = _load_guard_module()
    p1 = guard._build_inbound_turn_packet(10, "第一轮问候", "2026-11-21T10:00:00+00:00")
    p2 = guard._build_inbound_turn_packet(11, "第二轮完全不同的话题和更长的文字内容", "2026-11-21T10:09:15+00:00")

    rendered = []
    for pkt in (p1, p2):
        compacted = compact_slim4_inbound_wire(cache_ordered_inbound_material(pkt))
        expected = deepcopy(compacted)
        encoded, bindings = prepare_reference_view(compacted)
        view = dialogue_tail_inbound_material(encoded)
        assert expand_reference_view(view, bindings) == expected
        audit = audit_slim4_context_health(view)
        assert audit.violations == (), f"unexpected slim4 violations: {audit.violations}"
        rendered.append((view, json.dumps(view, ensure_ascii=False, separators=(",", ":"))))

    # Stable blocks must keep identical @r: aliases and identical byte representation
    assert (
        rendered[0][0]["inner_life_snapshot"]["materials"]["stable_self"]
        == rendered[1][0]["inner_life_snapshot"]["materials"]["stable_self"]
    )
    assert (
        rendered[0][0]["inner_life_snapshot"]["materials"]["facts"]
        == rendered[1][0]["inner_life_snapshot"]["materials"]["facts"]
    )
    prefix = os.path.commonprefix([rendered[0][1], rendered[1][1]])
    assert guard._STABLE_SELF_TEXT in prefix
    assert guard._STABLE_FACT_TEXT in prefix
    assert "第一轮问候" not in prefix
    assert "第二轮完全不同的话题" not in prefix


def test_interior_user_payload_order_keeps_all_volatile_keys_after_snapshot() -> None:
    guard = _load_guard_module()
    result = guard.check_interior_payload_order_guard()
    assert result.passed, result.detail
    snap_idx = _INTERIOR_USER_PAYLOAD_ORDER.index("inner_life_snapshot")
    for volatile_key in (
        "selective_recall",
        "wire_contract",
        "current_authorship_authority",
        "citeable_sources",
        "capability_manifest",
        "inner_turn",
        "attention_spotlight",
        "living_moment_coordinates",
        "recallable_own_messages",
        "correction",
        "reference_dictionary",
    ):
        assert _INTERIOR_USER_PAYLOAD_ORDER.index(volatile_key) > snap_idx, (
            f"{volatile_key} must stay strictly after inner_life_snapshot to prevent KV cache rot"
        )


def test_proactive_contact_consecutive_calls_preserve_system_aliases_and_stable_prefix() -> None:
    guard = _load_guard_module()
    result = guard.check_proactive_contact_consecutive_prefix()
    assert result.passed, result.detail
    assert result.metrics["shared_prefix_ratio"] >= 0.55


def test_world_stimulus_appraisal_consecutive_calls_preserve_prefix_and_alias_tool_defs() -> None:
    guard = _load_guard_module()
    result = guard.check_world_stimulus_appraisal_prefix_and_defs()
    assert result.passed, result.detail
    assert result.metrics["leaked_hashes_in_tool_defs"] == 0
    assert result.metrics["shared_prefix_ratio"] >= 0.55


def test_citeable_catalog_pins_tier0_stable_refs_ahead_of_volatile_and_capability_refs() -> None:
    guard = _load_guard_module()
    t0 = datetime(2026, 11, 21, 8, 0, 0, tzinfo=UTC)
    req_a = asyncio.run(
        guard._build_interior_request(
            purpose="world_stimulus_appraisal",
            phase="experience",
            cursor_seq=1,
            logical_time=t0,
            volatile_hex="c" * 64,
            dialogue_text="turn A",
            advisory_text="adv A",
            capability_manifest=guard._wsa_manifest_for_call(1, "c" * 64),
        )
    )
    req_b = asyncio.run(
        guard._build_interior_request(
            purpose="world_stimulus_appraisal",
            phase="experience",
            cursor_seq=2,
            logical_time=t0 + timedelta(minutes=30),
            volatile_hex="d" * 64,
            dialogue_text="turn B",
            advisory_text="adv B",
            capability_manifest=guard._wsa_manifest_for_call(2, "d" * 64),
        )
    )

    cat_a = _citeable_catalog_for_request(req_a)
    cat_b = _citeable_catalog_for_request(req_b)

    # First 5 entries in both calls MUST be the exact same Tier-0 stable refs in identical order!
    stable_prefix_a = [(it.token, it.source_ref) for it in cat_a.items[:5]]
    stable_prefix_b = [(it.token, it.source_ref) for it in cat_b.items[:5]]
    assert stable_prefix_a == stable_prefix_b
    assert [ref for _, ref in stable_prefix_a] == [
        "core:companion",
        "fact:counterpart-project",
        "impression:counterpart-steady",
        "memory-understanding:shared-walk",
        "relationship:user:primary",
    ]
    # All volatile event/appraisal/prehistory refs must come strictly AFTER stable refs
    trailing_refs_a = [it.source_ref for it in cat_a.items[5:]]
    assert any(ref.startswith("event:") for ref in trailing_refs_a)
    assert any(ref.startswith("appraisal:") for ref in trailing_refs_a)


def test_reference_schema_aliases_both_dollar_def_and_dollar_defs_cleanly() -> None:
    raw_event_ref = "event:life-aftermath:" + ("e" * 64)
    raw_trigger_ref = "trigger:world-stimulus:" + ("f" * 64)
    bindings = {
        "contract": "opaque-reference-bindings.2",
        "prefix": "@r:",
        "entries": {
            "@r:0": raw_event_ref,
            "@r:1": raw_trigger_ref,
        },
    }
    schema = {
        "type": "object",
        "$def": {
            "s1": {
                "type": "array",
                "items": {"type": "string", "enum": [raw_event_ref, raw_trigger_ref, "s0"]},
            }
        },
        "$defs": {
            "s2": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string", "const": raw_event_ref},
                    "choices": {"type": "string", "enum": [raw_trigger_ref, "s1"]},
                },
            }
        },
    }
    aliased = reference_schema(schema, bindings)
    dumped = json.dumps(aliased, ensure_ascii=False)
    assert raw_event_ref not in dumped
    assert raw_trigger_ref not in dumped
    assert aliased["$def"]["s1"]["items"]["enum"] == ["@r:0", "@r:1", "s0"]
    assert aliased["$defs"]["s2"]["properties"]["ref"]["const"] == "@r:0"
    assert aliased["$defs"]["s2"]["properties"]["choices"]["enum"] == ["@r:1", "s1"]


def test_volatile_prefix_detector_fails_immediately_when_timestamp_uuid_or_trigger_injected() -> None:
    guard = _load_guard_module()
    self_test = guard.check_anti_rot_detector_self_test()
    assert self_test.passed, self_test.detail

    # Injecting a trigger_ref or ISO timestamp or UUID before inner_life_snapshot must trip guard
    poisoned_trigger = {
        "purpose_header": {"trigger_ref": "trigger:proactive:9999"},
        "inner_life_snapshot": {"materials": {}},
    }
    leaks = guard.find_volatile_leaks_before_anchor(
        poisoned_trigger,
        anchor_key="inner_life_snapshot",
        explicit_volatile_tokens=("trigger:proactive:9999",),
    )
    assert leaks, "Guard must fail when a volatile trigger_ref is injected before inner_life_snapshot"

    # Clean payload with volatile fields ONLY AFTER inner_life_snapshot passes cleanly
    clean = {
        "configured_character_disposition": {"name": "枝枝"},
        "inner_life_snapshot": {"materials": {}},
        "current_authorship_authority": {"logical_time": "2026-11-21T14:30:00+00:00"},
        "inner_turn": {
            "trigger_ref": "trigger:proactive:9999",
            "inner_turn_id": "123e4567-e89b-12d3-a456-426614174000",
        },
    }
    assert (
        guard.find_volatile_leaks_before_anchor(
            clean,
            anchor_key="inner_life_snapshot",
            explicit_volatile_tokens=("trigger:proactive:9999",),
        )
        == []
    )
