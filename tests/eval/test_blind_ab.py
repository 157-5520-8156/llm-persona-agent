"""Offline unit tests for blind pairing, unblinding, replay extractor, and eval helpers."""
from __future__ import annotations

import json
from pathlib import Path
import sqlite3

from scripts.eval._common import BudgetExceededError, BudgetTracker
from scripts.eval.extract_replay_corpus import (
    extract_replay_corpus,
    group_session_turns,
    segment_sessions,
)
from scripts.eval.longitudinal import _day_schedule
from scripts.eval.make_blind_pack import create_blind_pack
from scripts.eval.run_eval import discover_all_scenarios, select_scenarios
from scripts.eval.score_blind import parse_verdicts_file, score_blind_verdicts


def _build_synthetic_dlg(prefix: str, n_scenarios: int = 5) -> str:
    blocks = ["# 对话原稿", ""]
    for i in range(1, n_scenarios + 1):
        blocks.append(f"## 场景：sc_{i:02d}（测试场景{i}）")
        blocks.append("### 样本 1")
        blocks.append("**[11-26 20:00]**")
        blocks.append(f"- 对方：你好 {i}")
        blocks.append(f"- 她：{prefix} 回复 {i}")
        blocks.append("---")
    return "\n\n".join(blocks) + "\n"


def test_make_blind_pack_and_score_sign_test(tmp_path: Path) -> None:
    run_a = tmp_path / "baseline"
    run_b = tmp_path / "candidate"
    run_a.mkdir()
    run_b.mkdir()
    (run_a / "dialogue_only.md").write_text(_build_synthetic_dlg("BASE", 5), encoding="utf-8")
    (run_b / "dialogue_only.md").write_text(_build_synthetic_dlg("CAND", 5), encoding="utf-8")

    blind_out = tmp_path / "blind"
    info = create_blind_pack(run_a=run_a, run_b=run_b, out_dir=blind_out, seed=42)
    assert info["pair_count"] == 5

    pack_text = (blind_out / "blind_pack.md").read_text(encoding="utf-8")
    assert "baseline" not in pack_text.lower()
    assert "candidate" not in pack_text.lower()

    key_data = json.loads((blind_out / "key.json").read_text(encoding="utf-8"))
    # Construct 5:0 candidate wins using key_data, written as human verdict file
    verdict_lines = []
    for pair in key_data["pairs"]:
        choice = "A" if pair["A_arm"] == "run_b" else "B"
        verdict_lines.append(f"{pair['pair_id']}: {choice}")
    v_path = tmp_path / "verdicts.txt"
    v_path.write_text("\n".join(verdict_lines), encoding="utf-8")

    parsed_v = parse_verdicts_file(v_path)
    scored = score_blind_verdicts(key_data=key_data, verdicts=parsed_v, candidate_arm="run_b")
    assert scored["wins"] == 5
    assert scored["losses"] == 0
    assert scored["ties"] == 0
    assert scored["significant"] is True
    assert abs(scored["p_value"] - 0.03125) < 1e-4

    # 3:2 should NOT reach significance
    mixed = dict(parsed_v)
    p1 = key_data["pairs"][0]["pair_id"]
    p2 = key_data["pairs"][1]["pair_id"]
    mixed[p1] = "B" if mixed[p1] == "A" else "A"
    mixed[p2] = "B" if mixed[p2] == "A" else "A"
    scored_mix = score_blind_verdicts(key_data=key_data, verdicts=mixed, candidate_arm="run_b")
    assert scored_mix["wins"] == 3
    assert scored_mix["losses"] == 2
    assert scored_mix["significant"] is False
    assert "未检出差异" in scored_mix["verdict"]


def test_extract_replay_corpus_synthetic_ro(tmp_path: Path) -> None:
    db_path = tmp_path / "synthetic_epoch2.sqlite"
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE world_v2_events (ledger_sequence INTEGER PRIMARY KEY, event_json TEXT NOT NULL)")

    events = [
        (1, "2026-10-10T10:00:00+08:00", "在干嘛"),
        # >2h gap -> new session with burst
        (2, "2026-10-10T14:00:00+08:00", "刚才出门下雨了"),
        (3, "2026-10-10T14:00:05+08:00", "忘带伞淋惨了"),
        (4, "2026-10-10T14:04:00+08:00", "你那边下没下"),
        # empty text should be ignored
        (5, "2026-10-10T14:05:00+08:00", ""),
    ]
    for seq, ts, txt in events:
        ev = {
            "event_type": "ObservationRecorded",
            "payload_json": json.dumps(
                {
                    "actor": "user:private_should_strip",
                    "world_id": "world:secret",
                    "received_at": ts,
                    "text": txt,
                },
                ensure_ascii=False,
            ),
        }
        conn.execute("INSERT INTO world_v2_events VALUES (?, ?)", (seq, json.dumps(ev, ensure_ascii=False)))
    conn.commit()
    conn.close()

    out_dir = tmp_path / "replay_out"
    res = extract_replay_corpus(db_path=db_path, out_dir=out_dir, gap_hours=2.0, limit=12)
    assert res["total_observations"] == 4
    assert res["total_sessions"] == 2
    assert res["selected_count"] == 2
    assert (out_dir / "INDEX.md").is_file()

    js_files = sorted(out_dir.glob("*.json"))
    assert len(js_files) == 2
    seg2 = json.loads(js_files[1].read_text(encoding="utf-8"))
    raw_dump = json.dumps(seg2, ensure_ascii=False)
    assert "private_should_strip" not in raw_dump
    assert "world:secret" not in raw_dump
    assert seg2["turn_count"] == 2
    assert len(seg2["turns"][0]["messages"]) == 2
    assert seg2["turns"][1]["offset_seconds"] == 240

    # Verify helper functions directly
    assert len(segment_sessions([], gap_seconds=7200)) == 0
    assert group_session_turns([]) == []


def test_budget_tracker_and_scenario_selector(tmp_path: Path) -> None:
    bt = BudgetTracker(max_cny=1.0)
    bt.completed_cny = 1.05
    try:
        bt.check()
        raise AssertionError("Expected BudgetExceededError")
    except BudgetExceededError:
        assert bt.stopped_due_to_budget is True

    # Ensure replay discovery + selector work cleanly on synthetic replay dir
    rdir = tmp_path / "replays"
    rdir.mkdir()
    (rdir / "replay_01_demo.json").write_text(
        json.dumps(
            {
                "segment_id": "replay_01_demo",
                "category": "日常",
                "approx_time": "2026-11上旬 (约 12:00 CST)",
                "anchor_time_cst": "2026-11-05T12:00:00+08:00",
                "turn_count": 1,
                "turns": [{"turn_index": 1, "offset_seconds": 0, "messages": [{"offset_seconds": 0, "text": "在干嘛"}]}],
            }
        ),
        encoding="utf-8",
    )
    specs = discover_all_scenarios(rdir)
    assert any(s.scenario_id == "replay_01_demo" for s in specs)
    assert len(select_scenarios(specs, "deep")) == 5
    assert len(select_scenarios(specs, "regime")) == 5
    picked = select_scenarios(specs, "replay_01_demo,deep_b_worldview")
    assert [s.scenario_id for s in picked] == ["replay_01_demo", "deep_b_worldview"]

    # Ensure every day schedule stays strictly before 23:00 so evening reflection is always after last chat
    for day_n in range(1, 15):
        sched = _day_schedule(day_n)
        for beat in sched["beats"]:
            assert (beat.hour, beat.minute) <= (23, 0)
