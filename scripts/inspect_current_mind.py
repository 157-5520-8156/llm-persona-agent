#!/usr/bin/env python3
"""Read-only Mind Inspector for Girl-Agent (World V2).

Reads the latest `inbound_turn` from `data/companion.epoch2.sqlite` (read-only),
applies `present_context_evidence` -> `bounded_inbound_context` -> `compact_slim4_inbound_wire`,
and writes a human-readable Markdown report to `output/current_mind.md`.
"""

from __future__ import annotations

import json
import pathlib
import sqlite3
import sys

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from companion_daemon.world_v2.character_interior.contracts import _rendered_lived_moment
from companion_daemon.world_v2.character_interior.fuzzy_trace_hygiene import (
    audit_slim4_context_health,
)
from companion_daemon.world_v2.character_interior.inbound_context_presentation import (
    cache_ordered_inbound_material,
    compact_slim4_inbound_wire,
    dialogue_tail_inbound_material,
)
from companion_daemon.world_v2.character_interior.inbound_context_window import (
    bounded_inbound_context,
)
from companion_daemon.world_v2.model_context_reading import present_context_evidence
from companion_daemon.world_v2.plugins import default_plugin_registry
from companion_daemon.world_v2.reference_wire import prepare_reference_view


def inspect_latest_mind(
    db_path: pathlib.Path = REPO_ROOT / "data" / "companion.epoch2.sqlite",
    output_path: pathlib.Path = REPO_ROOT / "output" / "current_mind.md",
) -> dict[str, object]:
    uri = f"file:{db_path.resolve()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    try:
        row = conn.execute(
            """
            SELECT inner_turn_id, purpose, trigger_ref, updated_at, authored_state_json
            FROM world_v2_character_interior_turns
            WHERE purpose = 'inbound_turn'
              AND authored_state_json IS NOT NULL
            ORDER BY updated_at DESC
            LIMIT 1
            """
        ).fetchone()
    finally:
        conn.close()

    if row is None:
        raise RuntimeError(f"No inbound_turn found in {db_path}")

    turn_id, purpose, trigger_ref, updated_at, authored_state_json = row
    authored = json.loads(authored_state_json)
    snap_raw = authored.get("snapshot") or {}
    materials_raw = json.loads(snap_raw.get("materials_json") or "{}")
    result_raw = authored.get("result") or {}

    rd = materials_raw.get("recent_dialogue")
    last_counterpart_text = ""
    if isinstance(rd, list):
        for r in reversed(rd):
            if isinstance(r, dict) and r.get("speaker") == "counterpart":
                last_counterpart_text = str(r.get("text") or "")
                break
    elif isinstance(rd, dict):
        vt = rd.get("volatile_last_turn")
        if isinstance(vt, dict):
            last_counterpart_text = str(vt.get("text") or "")

    source_refs = snap_raw.get("source_refs") or []
    aliases = {f"S{i+1:02d}": ref for i, ref in enumerate(source_refs[:80]) if isinstance(ref, str)}
    if "lived_moment" not in materials_raw:
        from datetime import datetime

        lt_str = str(snap_raw.get("logical_time") or "")
        lt_dt = datetime.fromisoformat(lt_str) if lt_str else None
        rendered_lm = _rendered_lived_moment(
            materials_raw,
            lt_dt,
            actor_ref=str(snap_raw.get("actor_ref") or "agent:companion"),
        )
        if rendered_lm:
            materials_raw = {**materials_raw, "lived_moment": rendered_lm}
    packet = {
        "request": {
            "turn_id": turn_id,
            "trigger_ref": trigger_ref,
        },
        "current_trigger_message": {
            "event_id": trigger_ref,
            "text": last_counterpart_text,
        },
        "inner_life_snapshot": {
            "contract": snap_raw.get("contract", "inner-life-snapshot.1"),
            "snapshot_id": snap_raw.get("snapshot_id", ""),
            "world_id": snap_raw.get("world_id", ""),
            "logical_time": snap_raw.get("logical_time", ""),
            "cursor": snap_raw.get("cursor") or {},
            "source_refs": source_refs,
            "materials": materials_raw,
        },
        "expression_hard_boundaries": {
            "source_ref_aliases": aliases,
            "world_claim_source_refs": {
                "current_world": list(aliases.keys()),
                "past_world": list(aliases.keys()),
                "shared_history": list(aliases.keys()),
            },
        },
    }

    before_chars = len(json.dumps(packet, ensure_ascii=False, separators=(",", ":")))
    presented = present_context_evidence(packet)
    bounded = bounded_inbound_context(presented)
    compacted = compact_slim4_inbound_wire(cache_ordered_inbound_material(bounded))
    health_audit = audit_slim4_context_health(compacted)
    wire_view, _ = prepare_reference_view(compacted)
    final_wire = dialogue_tail_inbound_material(wire_view)
    after_chars = len(json.dumps(final_wire, ensure_ascii=False, separators=(",", ":")))

    cw = compacted.get("context_window") if isinstance(compacted.get("context_window"), dict) else {}
    cur_msg = (
        compacted.get("current_trigger_message")
        if isinstance(compacted.get("current_trigger_message"), dict)
        else {}
    )
    atlas = cw.get("core_life_atlas") if isinstance(cw.get("core_life_atlas"), dict) else {}
    spotlight = cw.get("attention_spotlight") if isinstance(cw.get("attention_spotlight"), dict) else {}
    narrative = cw.get("inner_continuity_narrative", "")

    lines = [
        "# 沈知栀 · 实时心智透视镜 (Mind Inspector)",
        "",
        f"- **Turn ID**: `{turn_id}`",
        f"- **Purpose**: `{purpose}`",
        f"- **Trigger Ref**: `{trigger_ref}`",
        f"- **Updated At**: `{updated_at}`",
        f"- **Raw Snapshot Context Size**: `{before_chars:,}` chars",
        f"- **Compacted Wire Payload Size**: `{after_chars:,}` chars (`{after_chars - before_chars:+,}` chars, `{(1 - after_chars / max(before_chars, 1)) * 100:.1f}%` reduction)",
        "",
        "## 1. 第一人称内在连续叙事 (`inner_continuity_narrative`)",
        "",
        f"> {narrative or '（当前轮次无额外合成叙事）'}",
        "",
        "## 2. 本轮内心独白与决策摘要 (`result.summary`)",
        "",
        f"> {result_raw.get('summary') or '（无）'}",
        "",
        "## 3. 触发消息与双向近期对话窗 (`current_trigger_message`)",
        "",
        f"- **对方当前发来**: `{cur_msg.get('text', '')}`",
        f"- **当下具身切片 (`current_inner_moment`)**:",
        f"  {cur_msg.get('current_inner_moment', '')}",
        "",
        "### 近期双向聊天窗口 (`live_chat_window`)",
    ]
    for chat_line in cur_msg.get("live_chat_window") or ():
        lines.append(f"- {chat_line}")

    lines.extend(
        [
            "",
            "## 4. 核心生命与关系图谱 (`core_life_atlas`)",
            "",
            "```json",
            json.dumps(atlas, ensure_ascii=False, indent=2),
            "```",
            "",
            "## 5. 注意力前景聚光灯 (`attention_spotlight`)",
            "",
            "```json",
            json.dumps(spotlight, ensure_ascii=False, indent=2),
            "```",
            "",
            "## 6. 八大器官插件状态 (`PluginRegistry`)",
            "",
            "```json",
            json.dumps(
                default_plugin_registry().inspect_all(
                    compacted.get("inner_life_snapshot", {}).get("materials", {}),
                    cw,
                ),
                ensure_ascii=False,
                indent=2,
            ),
            "```",
            "",
            "## 7. 上下文防滚雪球健康审计 (`audit_slim4_context_health`)",
            "",
            "```json",
            json.dumps(
                {
                    "violations": list(health_audit.violations),
                    "max_self_prose_regions": health_audit.max_self_prose_regions,
                    "current_inner_moment_chars": health_audit.current_inner_moment_chars,
                    "has_non_present_inner_moment_clauses": health_audit.has_non_present_inner_moment_clauses,
                    "inner_continuity_redundant": health_audit.inner_continuity_redundant,
                    "legacy_corner_bracket_count": health_audit.legacy_corner_bracket_count,
                    "near_dup_reflection_pairs": health_audit.near_dup_reflection_pairs,
                    "self_prose_ratio": health_audit.self_prose_ratio,
                },
                ensure_ascii=False,
                indent=2,
            ),
            "```",
            "",
        ]
    )

    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text("\n".join(lines), encoding="utf-8")
    return {
        "turn_id": turn_id,
        "before_chars": before_chars,
        "after_chars": after_chars,
        "reduction_pct": round((1 - after_chars / max(before_chars, 1)) * 100, 1),
        "context_health_violations": list(health_audit.violations),
        "max_self_prose_regions": health_audit.max_self_prose_regions,
        "current_inner_moment_chars": health_audit.current_inner_moment_chars,
        "legacy_corner_bracket_count": health_audit.legacy_corner_bracket_count,
        "self_prose_ratio": health_audit.self_prose_ratio,
        "output_path": str(output_path),
    }


if __name__ == "__main__":
    summary = inspect_latest_mind()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
