#!/usr/bin/env python3
"""Prefix Cache Anti-Rot CI Guard & Optional Read-Only Attribution Reporter.

Verifies byte-for-byte prompt prefix stability invariants across:
  1. inbound_turn Pass 1 <-> Pass 2 (Unified-Prefix Pre-Conscious Flash)
  2. inbound_turn consecutive Turn N <-> Turn N+1 (Slim-4 wire + reference_wire + health audit)
  3. StructuredCharacterRoleFaculty payload ordering contract (_INTERIOR_USER_PAYLOAD_ORDER)
  4. proactive_contact consecutive Call N <-> Call N+1 (system, stable sN aliases, user prefix)
  5. world_stimulus_appraisal consecutive Call N <-> Call N+1 (requires_life_source_review=True,
     recall_completed toggle, advancing logical_time, strict-tool $def/$defs reference aliasing)
  6. Negative self-test proving volatile timestamp/UUID/trigger injection trips the guard

Exit code:
  0 if every prefix stability invariant passes
  1 if any invariant fails
"""
from __future__ import annotations

import argparse
import asyncio
from copy import deepcopy
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
from pathlib import Path
import re
import sys
import time
from typing import Any, Mapping, Sequence

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SRC_DIR = _REPO_ROOT / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from companion_daemon.world_v2.character_interior.contracts import (  # noqa: E402
    FACET_NAMES,
    InnerLifeSnapshot,
    _InteriorBinding,
    _InteriorCapabilityManifest,
    _InteriorContextView,
    _InteriorFacet,
    _InteriorSourceInventoryItem,
    _canonical_json,
    _digest,
)
from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (  # noqa: E402
    audit_slim4_context_health,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (  # noqa: E402
    cache_ordered_inbound_material,
    compact_slim4_inbound_wire,
    dialogue_tail_inbound_material,
)
from companion_daemon.world_v2.character_interior.ports import _InteriorRoleRequest  # noqa: E402
from companion_daemon.world_v2.character_interior.structured_role import (  # noqa: E402
    StructuredCharacterRoleFaculty,
    _INTERIOR_USER_PAYLOAD_ORDER,
    _citeable_catalog_for_request,
)
from companion_daemon.world_v2.character_interior.unified_pre_impulse import (  # noqa: E402
    build_pass1_user_content,
    build_pass2_user_content,
    sample_unified_pre_impulse,
)
from companion_daemon.world_v2.expression_draft import QQ_NAPCAT_EXPRESSION_CAPABILITIES  # noqa: E402
from companion_daemon.world_v2.model_usage_budget import (  # noqa: E402
    read_cache_hit_attribution_board,
)
from companion_daemon.world_v2.reference_wire import (  # noqa: E402
    expand_reference_view,
    prepare_reference_view,
    reference_schema,
)
from companion_daemon.world_v2.schemas import ProjectionCursor  # noqa: E402

_ISO_TIMESTAMP_RE = re.compile(r"\b20\d{2}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}")
_UUID_RE = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_OPAQUE_HASH_RE = re.compile(r"[0-9a-f]{64}")

_STABLE_DISPOSITION = {
    "character_name": "枝枝",
    "persona_anchor": "普通有自己生活节奏和脾气的女生，不会用模板讨好别人。",
    "voice_notes": "自然口语短句，心里怎么想就怎么说话。",
}

_STABLE_SELF_TEXT = "枝枝住在杭州滨江，平时做平面设计，喜欢傍晚去江边散步和自己煮咖啡。"
_STABLE_FACT_TEXT = "对方在写一个长期个人软件项目，经常深夜熬夜调试代码。"
_STABLE_IMPRESSION_TEXT = "觉得他平时挺克制，但聊到认真在意的事时会突然话多起来。"
_STABLE_REL_TEXT = "两人熟悉度稳定，日常拌嘴自然，彼此留有边界感。"


@dataclass(frozen=True)
class CheckResult:
    name: str
    passed: bool
    detail: str
    metrics: dict[str, Any]


class _StaticToolModel:
    model = "deepseek-chat"
    supports_required_tool_choice = True
    supports_strict_tool_choice = True

    def __init__(self) -> None:
        self.recorded_calls: list[dict[str, Any]] = []

    async def complete(self, messages: list[dict[str, Any]], *, temperature: float = 0.8) -> str:
        self.recorded_calls.append({"messages": messages, "temperature": temperature})
        return "{}"

    async def complete_json_with_usage(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.8,
        tools: list[dict[str, Any]] | None = None,
        tool_choice: Any = None,
    ) -> tuple[str, dict[str, int]]:
        self.recorded_calls.append(
            {
                "messages": messages,
                "temperature": temperature,
                "tools": tools,
                "tool_choice": tool_choice,
            }
        )
        return (
            json.dumps(
                {
                    "flashes": [
                        {"thought": "先随口回一句再说", "p": 0.55, "shape": "极短"},
                        {"thought": "顺着刚才那句打个趣", "p": 0.45, "shape": "随口"},
                    ]
                },
                ensure_ascii=False,
            ),
            {"prompt_tokens": 1000, "completion_tokens": 40},
        )


class _DummyLifeSourceReviewer:
    """Minimal marker object activating requires_life_source_review=True (production WSA mode)."""

    name = "ci-guard-life-source-reviewer"


def _make_context_view(
    content: dict[str, Any], source_refs: tuple[str, ...]
) -> _InteriorContextView:
    payload_json = _canonical_json(content)
    return _InteriorContextView(
        availability="available",
        payload_json=payload_json,
        source_refs=source_refs,
        content_hash=_digest(content),
    )


def _make_facet(
    name: str, content: dict[str, Any], source_refs: tuple[str, ...]
) -> _InteriorFacet:
    payload_json = _canonical_json(content)
    return _InteriorFacet(
        name=name,
        availability="available",
        payload_json=payload_json,
        source_refs=source_refs,
        content_hash=_digest(content),
    )


def _build_rich_snapshot(
    *,
    cursor: ProjectionCursor,
    logical_time: datetime,
    volatile_event_ref: str,
    volatile_appraisal_ref: str,
    volatile_dialogue_text: str,
    volatile_advisory_text: str,
    extra_volatile_ref: str,
) -> InnerLifeSnapshot:
    core_ref = "core:companion"
    fact_ref = "fact:counterpart-project"
    imp_ref = "impression:counterpart-steady"
    mu_ref = "memory-understanding:shared-walk"
    rel_ref = "relationship:user:primary"

    materials: dict[str, Any] = {
        "stable_self": [
            {"text": _STABLE_SELF_TEXT, "source_ref": core_ref},
        ],
        "relevant_facts": [
            {"text": _STABLE_FACT_TEXT, "subject_ref": "user:primary", "source_ref": fact_ref},
        ],
        "private_impressions": [
            {
                "summary": _STABLE_IMPRESSION_TEXT,
                "source_ref": imp_ref,
                "privacy_class": "personal",
            }
        ],
        "memory_understandings": [
            {
                "facet": "shared_callback",
                "summary": "上次一起聊过杭州江边晚风很舒服，以后有空再去走走。",
                "status": "active",
                "source_ref": mu_ref,
            }
        ],
        "relationship": [
            {
                "subject_ref": "user:primary",
                "summary": _STABLE_REL_TEXT,
                "source_ref": rel_ref,
            }
        ],
        "affect": [
            {
                "emotion": "calm",
                "intensity": 0.4,
                "source_ref": volatile_appraisal_ref,
            }
        ],
        "recent_dialogue": [
            {
                "speaker": "counterpart",
                "text": volatile_dialogue_text,
                "source_ref": volatile_event_ref,
            }
        ],
        "advisories": [
            {
                "kind": "moment_note",
                "text": volatile_advisory_text,
                "source_ref": extra_volatile_ref,
            }
        ],
    }

    # Intentionally put volatile inventory items FIRST to verify _citeable_catalog_for_request
    # always buckets Tier-0 stable refs ahead of volatile refs!
    inventory_entries = [
        (volatile_event_ref, "recent_dialogue", materials["recent_dialogue"][0]),
        (volatile_appraisal_ref, "affect", materials["affect"][0]),
        (extra_volatile_ref, "advisories", materials["advisories"][0]),
        (core_ref, "stable_self", materials["stable_self"][0]),
        (fact_ref, "relevant_facts", materials["relevant_facts"][0]),
        (imp_ref, "private_impressions", materials["private_impressions"][0]),
        (mu_ref, "memory_understandings", materials["memory_understandings"][0]),
        (rel_ref, "relationship", materials["relationship"][0]),
    ]
    source_inventory = tuple(
        _InteriorSourceInventoryItem(
            source_ref=ref,
            scope=scope,
            content_hash=_digest(item),
        )
        for ref, scope, item in inventory_entries
    )
    source_refs = tuple(dict.fromkeys(item.source_ref for item in source_inventory))

    situation = _make_context_view(
        {"activity": "刚泡好一杯热美式准备看设计稿"},
        (core_ref,),
    )
    continuity = _make_context_view(
        {"open_thread": "上次提到的江边散步"},
        (fact_ref,),
    )
    facet_views = tuple(
        _make_facet(name, {"summary": f"stable {name}"}, (core_ref,))
        for name in FACET_NAMES
    )
    return InnerLifeSnapshot.create(
        availability="available",
        world_id="world:companion-v2:ci-guard",
        actor_ref="character:zhizhi",
        cursor=cursor,
        logical_time=logical_time,
        situation=situation,
        continuity=continuity,
        facet_views=facet_views,
        materials=materials,
        source_refs=source_refs,
        source_inventory=source_inventory,
        viewer_scope=_InteriorBinding.available("character_interior:character:zhizhi"),
        privacy_scope=_InteriorBinding.available("private"),
        capability_scope=_InteriorBinding.available("character_interior"),
        context_compiler=_InteriorBinding.available("ci-guard-context-compiler.1"),
        snapshot_compiler=_InteriorBinding.available("ci-guard-snapshot-compiler.1"),
        truncation=_InteriorBinding.available({"truncated": False}),
    )


def find_volatile_leaks_before_anchor(
    payload: Mapping[str, Any],
    *,
    anchor_key: str = "inner_life_snapshot",
    explicit_volatile_tokens: Sequence[str] = (),
) -> list[str]:
    """Inspect all top-level keys placed strictly BEFORE `anchor_key` for volatile tokens."""
    leaks: list[str] = []
    keys = list(payload.keys())
    if anchor_key not in keys:
        return [f"missing_anchor_key:{anchor_key}"]
    anchor_idx = keys.index(anchor_key)
    for key in keys[:anchor_idx]:
        serialized = json.dumps(payload[key], ensure_ascii=False, separators=(",", ":"))
        if _ISO_TIMESTAMP_RE.search(serialized):
            leaks.append(f"iso_timestamp_before_{anchor_key}:key={key}")
        if _UUID_RE.search(serialized):
            leaks.append(f"uuid_before_{anchor_key}:key={key}")
        for tok in explicit_volatile_tokens:
            if tok and tok in serialized:
                leaks.append(f"volatile_token_before_{anchor_key}:key={key}:token={tok[:40]}")
    return leaks


def check_inbound_pass1_pass2_prefix() -> CheckResult:
    base_payload = {
        "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
        "inner_life_snapshot": {
            "materials": {
                "stable_self": [{"text": _STABLE_SELF_TEXT, "source_ref": "core:companion"}],
                "facts": [{"text": _STABLE_FACT_TEXT, "source_ref": "fact:counterpart-project"}],
            }
        },
        "current_trigger_message": {"text": "刚下班好累啊"},
    }
    base_json = json.dumps(base_payload, ensure_ascii=False, separators=(",", ":"))
    pass1 = build_pass1_user_content(base_json)
    pass2 = build_pass2_user_content(base_json, "先笑他一句怎么又加班", shape="随口")

    parsed1 = json.loads(pass1)
    parsed2 = json.loads(pass2)
    expected_prefix = base_json[:-1]
    common = os.path.commonprefix([pass1, pass2])

    errors: list[str] = []
    if not pass1.startswith(expected_prefix):
        errors.append("pass1 does not start with exact base JSON prefix")
    if not pass2.startswith(expected_prefix):
        errors.append("pass2 does not start with exact base JSON prefix")
    if len(common) < len(expected_prefix):
        errors.append(f"pass1/pass2 common prefix {len(common)} < base {len(expected_prefix)}")
    if list(parsed1.keys())[-1] != "pre_utterance_flash_request":
        errors.append("pass1 trailing key is not pre_utterance_flash_request")
    if list(parsed2.keys())[-1] != "momentary_flash":
        errors.append("pass2 trailing key is not momentary_flash")

    model = _StaticToolModel()
    system_prompt = "你是枝枝，保持自然真实的聊天感。"
    tools = [{"type": "function", "function": {"name": "emit_reply", "parameters": {"type": "object"}}}]
    res = asyncio.run(
        sample_unified_pre_impulse(
            provider=model,
            system_content=system_prompt,
            base_user_content=base_json,
            temperature=1.2,
            tools=tools,
        )
    )
    if res is None or not model.recorded_calls:
        errors.append("sample_unified_pre_impulse returned None")
    else:
        call = model.recorded_calls[0]
        if call["messages"][0]["content"] != system_prompt:
            errors.append("sample_unified_pre_impulse altered system prompt")
        if call["tools"] != tools:
            errors.append("sample_unified_pre_impulse altered tools declaration")
        if not str(call["messages"][1]["content"]).startswith(expected_prefix):
            errors.append("sample_unified_pre_impulse altered Pass 1 user prefix")

    return CheckResult(
        name="inbound_pass1_pass2_prefix",
        passed=not errors,
        detail="ok" if not errors else "; ".join(errors),
        metrics={
            "base_bytes": len(base_json.encode("utf-8")),
            "shared_prefix_bytes": len(common.encode("utf-8")),
            "prefix_coverage_of_base": round(min(1.0, len(common) / max(1, len(expected_prefix))), 4),
        },
    )


def _build_inbound_turn_packet(turn_idx: int, user_text: str, ts_iso: str) -> dict[str, Any]:
    stable_self_ref = "event:character:" + ("a" * 64)
    stable_fact_ref = "event:fact:" + ("b" * 64)
    stable_media_ref = "photo:" + ("c" * 64)
    dlg_ref = f"event:dialogue:{turn_idx:064x}"
    call_id = f"call:{turn_idx:064x}"
    return {
        "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
        "request": {"call_id": call_id, "logical_time": ts_iso},
        "context_window": {
            "core_life_atlas": {
                "identity": "枝枝，杭州平面设计师",
                "daily_rhythm": "平时画设计稿、傍晚江边散步",
            }
        },
        "inner_life_snapshot": {
            "cursor": {"ledger_sequence": 100 + turn_idx},
            "materials": {
                "stable_self": [{"text": _STABLE_SELF_TEXT, "source_ref": stable_self_ref}],
                "facts": [{"text": _STABLE_FACT_TEXT, "source_ref": stable_fact_ref}],
                "routine_background": {"text": "晚饭后偶尔去江边吹风，不强迫自己打卡", "null": None},
                "moments_i_can_share": {
                    "items": [
                        {
                            "candidate_id": stable_media_ref,
                            "photo_in_hand": False,
                            "hold_reason": "expired",
                            "source_ref": stable_self_ref,
                        }
                    ]
                },
                "recent_dialogue": [
                    {"speaker": "counterpart", "text": "前一句稳定对话", "source_ref": stable_fact_ref},
                    {"speaker": "counterpart", "text": user_text, "source_ref": dlg_ref},
                ],
            },
            "source_refs": [stable_self_ref, stable_fact_ref, dlg_ref],
        },
        "expression_hard_boundaries": {"source_refs": [stable_self_ref, stable_fact_ref, dlg_ref]},
        "current_trigger_message": {
            "text": user_text,
            "current_inner_moment": "刚喝完水，顺手点开手机看看他发了什么。",
        },
        "recall_available": True,
    }


def check_inbound_consecutive_turns_prefix() -> CheckResult:
    p1 = _build_inbound_turn_packet(1, "今晚加班到九点终于出来了", "2026-11-21T13:01:00+00:00")
    p2 = _build_inbound_turn_packet(2, "刚买了一杯热奶茶准备回家", "2026-11-21T13:04:30+00:00")

    views: list[dict[str, Any]] = []
    wires: list[str] = []
    errors: list[str] = []

    for idx, packet in enumerate((p1, p2), start=1):
        ordered = cache_ordered_inbound_material(packet)
        compacted = compact_slim4_inbound_wire(ordered)
        expected_roundtrip = deepcopy(compacted)
        encoded, bindings = prepare_reference_view(compacted)
        view = dialogue_tail_inbound_material(encoded)
        if expand_reference_view(view, bindings) != expected_roundtrip:
            errors.append(f"turn{idx}: reference wire roundtrip mismatch")
        health = audit_slim4_context_health(view)
        if health.violations:
            errors.append(f"turn{idx}: audit_slim4_context_health violations={health.violations}")
        views.append(view)
        wires.append(json.dumps(view, ensure_ascii=False, separators=(",", ":")))

    if views[0]["inner_life_snapshot"]["materials"]["stable_self"] != views[1]["inner_life_snapshot"]["materials"]["stable_self"]:
        errors.append("stable_self changed or @r alias renumbered across consecutive inbound turns")
    if views[0]["inner_life_snapshot"]["materials"]["facts"] != views[1]["inner_life_snapshot"]["materials"]["facts"]:
        errors.append("stable facts changed or @r alias renumbered across consecutive inbound turns")

    common = os.path.commonprefix(wires)
    for marker in (_STABLE_SELF_TEXT, _STABLE_FACT_TEXT, "晚饭后偶尔去江边吹风"):
        if marker not in common:
            errors.append(f"stable marker missing from Turn N/N+1 shared prefix: {marker[:24]}")
    for volatile_txt in ("今晚加班到九点终于出来了", "刚买了一杯热奶茶准备回家", "2026-11-21T13:01:00"):
        if volatile_txt in common:
            errors.append(f"volatile token leaked into shared prefix: {volatile_txt}")

    for idx, view in enumerate(views, start=1):
        keys = list(view.keys())
        if "inner_life_snapshot" in keys and "current_trigger_message" in keys:
            if keys.index("current_trigger_message") < keys.index("inner_life_snapshot"):
                errors.append(f"turn{idx}: current_trigger_message placed before inner_life_snapshot")
        leaks = find_volatile_leaks_before_anchor(
            view,
            anchor_key="inner_life_snapshot",
            explicit_volatile_tokens=(
                f"call:{idx:064x}",
                "今晚加班到九点终于出来了",
                "刚买了一杯热奶茶准备回家",
            ),
        )
        errors.extend(f"turn{idx}:{leak}" for leak in leaks)

    return CheckResult(
        name="inbound_consecutive_turns_prefix",
        passed=not errors,
        detail="ok" if not errors else "; ".join(errors),
        metrics={
            "turn1_bytes": len(wires[0].encode("utf-8")),
            "turn2_bytes": len(wires[1].encode("utf-8")),
            "shared_prefix_bytes": len(common.encode("utf-8")),
            "shared_prefix_ratio": round(len(common) / max(1, min(len(wires[0]), len(wires[1]))), 4),
            "slim4_health_violations": 0 if not errors else len(errors),
        },
    )


def check_interior_payload_order_guard() -> CheckResult:
    order = _INTERIOR_USER_PAYLOAD_ORDER
    errors: list[str] = []
    if "inner_life_snapshot" not in order:
        return CheckResult(
            name="interior_payload_order_guard",
            passed=False,
            detail="inner_life_snapshot missing from _INTERIOR_USER_PAYLOAD_ORDER",
            metrics={},
        )
    snap_idx = order.index("inner_life_snapshot")
    must_be_after_snapshot = (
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
    )
    for key in must_be_after_snapshot:
        if key not in order:
            errors.append(f"missing volatile key in order tuple: {key}")
        elif order.index(key) < snap_idx:
            errors.append(f"volatile key '{key}' (idx={order.index(key)}) precedes inner_life_snapshot (idx={snap_idx})")

    must_be_before_snapshot = (
        "configured_character_disposition",
        "eight_facets",
        "purpose_contract",
        "background_context_profile",
        "purpose_instruction",
    )
    for key in must_be_before_snapshot:
        if key not in order:
            errors.append(f"missing stable key in order tuple: {key}")
        elif order.index(key) > snap_idx:
            errors.append(f"stable key '{key}' (idx={order.index(key)}) placed after inner_life_snapshot (idx={snap_idx})")

    return CheckResult(
        name="interior_payload_order_guard",
        passed=not errors,
        detail="ok" if not errors else "; ".join(errors),
        metrics={"snapshot_index": snap_idx, "total_keys": len(order)},
    )


async def _build_interior_request(
    *,
    purpose: str,
    phase: str,
    cursor_seq: int,
    logical_time: datetime,
    volatile_hex: str,
    dialogue_text: str,
    advisory_text: str,
    capability_manifest: _InteriorCapabilityManifest,
    recall_completed: bool = False,
) -> _InteriorRoleRequest:
    event_ref = f"event:life-aftermath:{volatile_hex}"
    appraisal_ref = f"appraisal:{volatile_hex}"
    extra_ref = f"prehistory-record:{volatile_hex}"
    trigger_ref = f"trigger:{purpose}:{volatile_hex}"
    snapshot = _build_rich_snapshot(
        cursor=ProjectionCursor(
            world_revision=10 + cursor_seq,
            deliberation_revision=5 + cursor_seq,
            ledger_sequence=1000 + cursor_seq,
        ),
        logical_time=logical_time,
        volatile_event_ref=event_ref,
        volatile_appraisal_ref=appraisal_ref,
        volatile_dialogue_text=dialogue_text,
        volatile_advisory_text=advisory_text,
        extra_volatile_ref=extra_ref,
    )
    return _InteriorRoleRequest(
        inner_turn_id=f"character-inner-turn:ci:{cursor_seq}:{volatile_hex[:16]}",
        phase=phase,
        subject_ref=f"subject:{purpose}:{cursor_seq}",
        trigger_ref=trigger_ref,
        purpose=purpose,
        context_note=f"ci-guard note {cursor_seq}",
        subject_source_refs=("core:companion",),
        capability_manifest=capability_manifest,
        snapshot=snapshot,
        recall_completed=recall_completed,
        source_reference_contract="pinned-role-sources.1",
    )


def _proactive_manifest_for_call(call_idx: int, volatile_hex: str) -> _InteriorCapabilityManifest:
    cap_only_ref = f"event:schedule-ping:{volatile_hex}"
    payload = {
        "contract": "character-interior-proactive-capability.1",
        "expression_capabilities": QQ_NAPCAT_EXPRESSION_CAPABILITIES.prompt_value(),
        "source_opportunity": {
            "source_kind": "spontaneous_contact",
            "opportunity_id": f"opp-{call_idx}-{volatile_hex[:12]}",
        },
        "target_ref": "user:primary",
        "recallable_own_messages": [
            {"message_id": f"msg-{call_idx}", "text": f"上一条发出的消息 {call_idx}"}
        ],
    }
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _InteriorCapabilityManifest(
        capability_ref=f"capability:proactive:{call_idx}:{volatile_hex[:12]}",
        capability_kind="proactive_contact",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
        source_refs=(cap_only_ref, "core:companion"),
    )


def _wsa_manifest_for_call(call_idx: int, volatile_hex: str) -> _InteriorCapabilityManifest:
    event_ref = f"event:world-occurrence:{volatile_hex}"
    payload = {
        "contract": "character-interior-world-stimulus-capability.1",
        "process_kind": "settled_world_appraisal",
        "stimulus_kind": "settled_world_occurrence",
        "source_event": {
            "event_id": event_ref,
            "event_type": "WorldOccurrenceSettled",
        },
        "result_choices": ["no_change", "activate"],
        "relationship_subject_refs": ["user:primary"],
        "active_affect_heads": [],
        "affect_target_lower_bounds": {"bounds": []},
    }
    payload_json = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return _InteriorCapabilityManifest(
        capability_ref=f"capability:wsa:{call_idx}:{volatile_hex[:12]}",
        capability_kind="world_stimulus_appraisal",
        payload_json=payload_json,
        payload_hash="sha256:" + hashlib.sha256(payload_json.encode("utf-8")).hexdigest(),
        source_refs=(event_ref, "core:companion"),
    )


def check_proactive_contact_consecutive_prefix() -> CheckResult:
    hex_a = "1" * 64
    hex_b = "2" * 64
    t0 = datetime(2026, 11, 20, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=23, minutes=17)

    faculty = StructuredCharacterRoleFaculty(
        model=_StaticToolModel(),
        model_id="deepseek-chat",
        reference_wire=True,
        character_disposition=_STABLE_DISPOSITION,
    )
    req_a = asyncio.run(
        _build_interior_request(
            purpose="proactive_contact",
            phase="consider",
            cursor_seq=1,
            logical_time=t0,
            volatile_hex=hex_a,
            dialogue_text="昨晚睡得怎么样",
            advisory_text="今天上午风有点大",
            capability_manifest=_proactive_manifest_for_call(1, hex_a),
        )
    )
    req_b = asyncio.run(
        _build_interior_request(
            purpose="proactive_contact",
            phase="consider",
            cursor_seq=2,
            logical_time=t1,
            volatile_hex=hex_b,
            dialogue_text="刚刚开完会出来喘口气",
            advisory_text="下午下了一阵小雨",
            capability_manifest=_proactive_manifest_for_call(2, hex_b),
        )
    )

    msgs_a, _tool_a, _bind_a = faculty._prepare_request(req_a, contract=faculty._resolve_contract(req_a))
    msgs_b, _tool_b, _bind_b = faculty._prepare_request(req_b, contract=faculty._resolve_contract(req_b))

    errors: list[str] = []
    if msgs_a[0]["content"] != msgs_b[0]["content"]:
        errors.append("proactive_contact system prompt drifted between consecutive calls")

    cat_a = _citeable_catalog_for_request(req_a)
    cat_b = _citeable_catalog_for_request(req_b)
    for stable_ref in (
        "core:companion",
        "fact:counterpart-project",
        "impression:counterpart-steady",
        "memory-understanding:shared-walk",
        "relationship:user:primary",
    ):
        tok_a = next((it.token for it in cat_a.items if it.source_ref == stable_ref), None)
        tok_b = next((it.token for it in cat_b.items if it.source_ref == stable_ref), None)
        if tok_a is None or tok_a != tok_b:
            errors.append(f"proactive stable ref {stable_ref} alias drifted: {tok_a} vs {tok_b}")

    user_a = msgs_a[1]["content"]
    user_b = msgs_b[1]["content"]
    payload_a = json.loads(user_a)
    payload_b = json.loads(user_b)

    for idx, (payload, hex_tok, ts_iso) in enumerate(
        ((payload_a, hex_a, t0.isoformat()), (payload_b, hex_b, t1.isoformat())), start=1
    ):
        leaks = find_volatile_leaks_before_anchor(
            payload,
            anchor_key="inner_life_snapshot",
            explicit_volatile_tokens=(hex_tok, hex_tok[:16], ts_iso),
        )
        errors.extend(f"call{idx}:{leak}" for leak in leaks)

    common = os.path.commonprefix([user_a, user_b])
    for marker in (
        "configured_character_disposition",
        "purpose_contract",
        _STABLE_SELF_TEXT,
        _STABLE_FACT_TEXT,
        _STABLE_IMPRESSION_TEXT,
        "上次一起聊过杭州江边晚风很舒服",
        _STABLE_REL_TEXT,
    ):
        if marker not in common:
            errors.append(f"proactive shared prefix missing stable marker: {marker[:28]}")

    return CheckResult(
        name="proactive_contact_consecutive_prefix",
        passed=not errors,
        detail="ok" if not errors else "; ".join(errors),
        metrics={
            "call_a_bytes": len(user_a.encode("utf-8")),
            "call_b_bytes": len(user_b.encode("utf-8")),
            "shared_prefix_bytes": len(common.encode("utf-8")),
            "shared_prefix_ratio": round(len(common) / max(1, min(len(user_a), len(user_b))), 4),
        },
    )


def check_world_stimulus_appraisal_prefix_and_defs() -> CheckResult:
    hex_a = "a" * 64
    hex_b = "b" * 64
    t0 = datetime(2026, 11, 21, 2, 40, 31, tzinfo=UTC)
    t1 = t0 + timedelta(minutes=21, seconds=46)

    faculty = StructuredCharacterRoleFaculty(
        model=_StaticToolModel(),
        model_id="deepseek-chat",
        reference_wire=True,
        life_source_reviewer=_DummyLifeSourceReviewer(),
        character_disposition=_STABLE_DISPOSITION,
    )
    req_a = asyncio.run(
        _build_interior_request(
            purpose="world_stimulus_appraisal",
            phase="experience",
            cursor_seq=10,
            logical_time=t0,
            volatile_hex=hex_a,
            dialogue_text="今天事情有点多",
            advisory_text="一条刚结束的生活片段",
            capability_manifest=_wsa_manifest_for_call(10, hex_a),
            recall_completed=False,
        )
    )
    req_b = asyncio.run(
        _build_interior_request(
            purpose="world_stimulus_appraisal",
            phase="experience",
            cursor_seq=11,
            logical_time=t1,
            volatile_hex=hex_b,
            dialogue_text="忙完一轮准备休息",
            advisory_text="另一条新生活片段",
            capability_manifest=_wsa_manifest_for_call(11, hex_b),
            recall_completed=True,
        )
    )

    msgs_a, tool_a, bind_a = faculty._prepare_request(req_a, contract=faculty._resolve_contract(req_a))
    msgs_b, tool_b, bind_b = faculty._prepare_request(req_b, contract=faculty._resolve_contract(req_b))

    errors: list[str] = []
    if msgs_a[0]["content"] != msgs_b[0]["content"]:
        errors.append("world_stimulus_appraisal system prompt drifted between consecutive calls")

    cat_a = _citeable_catalog_for_request(req_a)
    cat_b = _citeable_catalog_for_request(req_b)
    for stable_ref in (
        "core:companion",
        "fact:counterpart-project",
        "impression:counterpart-steady",
        "memory-understanding:shared-walk",
        "relationship:user:primary",
    ):
        tok_a = next((it.token for it in cat_a.items if it.source_ref == stable_ref), None)
        tok_b = next((it.token for it in cat_b.items if it.source_ref == stable_ref), None)
        if tok_a is None or tok_a != tok_b:
            errors.append(f"wsa stable ref {stable_ref} alias drifted: {tok_a} vs {tok_b}")

    user_a = msgs_a[1]["content"]
    user_b = msgs_b[1]["content"]
    payload_a = json.loads(user_a)
    payload_b = json.loads(user_b)

    for idx, (payload, hex_tok, ts_iso) in enumerate(
        ((payload_a, hex_a, t0.isoformat()), (payload_b, hex_b, t1.isoformat())), start=1
    ):
        leaks = find_volatile_leaks_before_anchor(
            payload,
            anchor_key="inner_life_snapshot",
            explicit_volatile_tokens=(hex_tok, hex_tok[:16], ts_iso),
        )
        errors.extend(f"call{idx}:{leak}" for leak in leaks)
        keys = list(payload.keys())
        snap_idx = keys.index("inner_life_snapshot")
        for vol_key in ("selective_recall", "wire_contract", "current_authorship_authority"):
            if vol_key in keys and keys.index(vol_key) < snap_idx:
                errors.append(f"call{idx}: {vol_key} placed before inner_life_snapshot")

    common = os.path.commonprefix([user_a, user_b])
    for marker in (
        "configured_character_disposition",
        "purpose_contract",
        _STABLE_SELF_TEXT,
        _STABLE_FACT_TEXT,
        _STABLE_IMPRESSION_TEXT,
        "上次一起聊过杭州江边晚风很舒服",
        _STABLE_REL_TEXT,
    ):
        if marker not in common:
            errors.append(f"wsa shared prefix missing stable marker: {marker[:28]}")

    # Verify strict tool schema $def/$defs reference aliasing leaks 0 raw 64-hex hashes
    leaked_hashes = 0
    for label, tool_obj, bindings in (("call1", tool_a, bind_a), ("call2", tool_b, bind_b)):
        if tool_obj is not None and bindings is not None:
            params_json = json.dumps(tool_obj.provider_tools[0]["function"]["parameters"], ensure_ascii=False)
            raw_matches = [m for m in _OPAQUE_HASH_RE.findall(params_json) if m in (hex_a, hex_b)]
            if raw_matches:
                leaked_hashes += len(raw_matches)
                errors.append(f"{label}: raw 64-hex event hash leaked in tool schema ($def/$defs not aliased)")

    # Direct unit verification on $def and $defs traversal in reference_schema
    raw_ref = f"event:life-aftermath:{hex_a}"
    fake_bindings = {
        "contract": "opaque-reference-bindings.2",
        "prefix": "@r:",
        "entries": {"@r:0": raw_ref},
    }
    schema_with_defs = {
        "type": "object",
        "$def": {"s1": {"type": "array", "items": {"type": "string", "enum": [raw_ref, "s0"]}}},
        "$defs": {"s2": {"type": "string", "const": raw_ref}},
    }
    aliased = reference_schema(schema_with_defs, fake_bindings)
    if aliased["$def"]["s1"]["items"]["enum"] != ["@r:0", "s0"]:
        errors.append("reference_schema failed to alias $def enum")
    if aliased["$defs"]["s2"]["const"] != "@r:0":
        errors.append("reference_schema failed to alias $defs const")

    return CheckResult(
        name="world_stimulus_appraisal_prefix_and_defs",
        passed=not errors,
        detail="ok" if not errors else "; ".join(errors),
        metrics={
            "call_a_bytes": len(user_a.encode("utf-8")),
            "call_b_bytes": len(user_b.encode("utf-8")),
            "shared_prefix_bytes": len(common.encode("utf-8")),
            "shared_prefix_ratio": round(len(common) / max(1, min(len(user_a), len(user_b))), 4),
            "leaked_hashes_in_tool_defs": leaked_hashes,
        },
    )


def check_anti_rot_detector_self_test() -> CheckResult:
    poisoned_ts = {
        "current_authorship_authority": {"logical_time": "2026-11-21T14:00:00+00:00"},
        "inner_life_snapshot": {"materials": {}},
    }
    poisoned_uuid = {
        "metadata_header": {"trace_id": "123e4567-e89b-12d3-a456-426614174000"},
        "inner_life_snapshot": {"materials": {}},
    }
    leaks_ts = find_volatile_leaks_before_anchor(poisoned_ts)
    leaks_uuid = find_volatile_leaks_before_anchor(poisoned_uuid)

    errors: list[str] = []
    if not any("iso_timestamp" in item for item in leaks_ts):
        errors.append("detector failed to catch ISO timestamp injected before inner_life_snapshot")
    if not any("uuid" in item for item in leaks_uuid):
        errors.append("detector failed to catch UUID injected before inner_life_snapshot")

    return CheckResult(
        name="anti_rot_detector_self_test",
        passed=not errors,
        detail="ok" if not errors else "; ".join(errors),
        metrics={"detected_ts_leaks": len(leaks_ts), "detected_uuid_leaks": len(leaks_uuid)},
    )


def run_all_checks() -> list[CheckResult]:
    return [
        check_inbound_pass1_pass2_prefix(),
        check_inbound_consecutive_turns_prefix(),
        check_interior_payload_order_guard(),
        check_proactive_contact_consecutive_prefix(),
        check_world_stimulus_appraisal_prefix_and_defs(),
        check_anti_rot_detector_self_test(),
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Prefix Cache Anti-Rot CI Guard (and optional read-only SQLite attribution)."
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="emit_json",
        help="Emit machine-readable JSON output.",
    )
    parser.add_argument(
        "--db",
        type=Path,
        default=None,
        help="Optional SQLite DB path opened read-only (?mode=ro) for 24h/7d/14d cache attribution.",
    )
    parser.add_argument(
        "--fail-on-db-warnings",
        action="store_true",
        help="Exit non-zero if the 24h DB attribution window has low_cache_warning targets.",
    )
    args = parser.parse_args(argv)

    started = time.perf_counter()
    results = run_all_checks()
    guard_ms = round((time.perf_counter() - started) * 1000.0, 2)
    all_passed = all(r.passed for r in results)

    db_report: dict[str, Any] | None = None
    db_ms: float | None = None
    if args.db is not None:
        t_db = time.perf_counter()
        db_report = read_cache_hit_attribution_board(args.db)
        db_ms = round((time.perf_counter() - t_db) * 1000.0, 2)
        if args.fail_on_db_warnings:
            w24 = db_report.get("24h") or {}
            if int(w24.get("low_cache_warning_count") or 0) > 0:
                all_passed = False

    if args.emit_json:
        payload: dict[str, Any] = {
            "passed": all_passed,
            "elapsed_ms": guard_ms,
            "checks": [asdict(r) for r in results],
        }
        if db_report is not None:
            payload["db_attribution_ms"] = db_ms
            payload["db_attribution"] = db_report
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        status_banner = "PASS" if all_passed else "FAIL"
        print(f"[prefix-cache-ci-guard] {status_banner} ({len(results)} checks in {guard_ms:.1f}ms)")
        for r in results:
            mark = "OK" if r.passed else "FAIL"
            print(f"  [{mark}] {r.name}: {r.detail} {r.metrics}")
        if db_report is not None:
            print(f"\n[cache-attribution read-only] {args.db} ({db_ms:.2f}ms)")
            for label in ("24h", "7d", "14d"):
                w = db_report.get(label)
                if not isinstance(w, Mapping):
                    continue
                rate = w.get("overall_cache_hit_rate")
                rate_str = f"{float(rate) * 100:.1f}%" if rate is not None else "n/a"
                print(
                    f"  {label:>3}: calls={w['total_calls']} pt={w['total_prompt_tokens']:,} "
                    f"hit={w['total_cache_hit_tokens']:,} ({rate_str}) "
                    f"cost=¥{w['total_cost_cny']:.4f} uncached=¥{w['total_estimated_uncached_cny']:.4f} "
                    f"saved=¥{w['total_estimated_savings_cny']:.4f} "
                    f"warnings={w['low_cache_warning_count']}"
                )

    return 0 if all_passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
