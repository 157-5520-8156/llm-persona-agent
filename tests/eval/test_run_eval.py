"""Offline unit tests for scripts/eval/run_eval.py incremental flushing (zero LLM/API calls)."""
from __future__ import annotations

import asyncio
from contextlib import nullcontext
import json
from pathlib import Path
from typing import Any

import pytest

from scripts.eval import run_eval
from scripts.eval._common import BudgetExceededError, BudgetTracker
from scripts.eval.run_eval import ScenarioSpec
from scripts.eval.tripwires import compute_tripwires


def _make_fake_sample(spec: ScenarioSpec, sample_idx: int) -> dict[str, Any]:
    return {
        "scenario_id": spec.scenario_id,
        "group": spec.group,
        "title": spec.title,
        "sample_idx": sample_idx,
        "aborted_budget": False,
        "wall_sec": 0.12,
        "static_prefix_chars": 1200,
        "provider": "tokenhub",
        "model": "hy4",
        "dialogue_blocks": [
            f"**[11-26 20:00]**\n- 对方：测试消息 {spec.scenario_id}\n- 她：收到 {sample_idx}"
        ],
        "trace_blocks": [
            f"#### Turn 1 (2026-11-26 20:00)\n"
            f"- **User**: [\"测试消息 {spec.scenario_id}\"]\n"
            f"- **Celia `<想>`**: \"随便想想\"\n"
            f"- **Celia `<说>`**: [\"收到 {sample_idx}\"]\n"
            f"- **Extras**: []\n"
            f"- **Wire**: []"
        ],
        "turns": [
            {
                "label": "Turn 1",
                "at": "2026-11-26T20:00:00+08:00",
                "user_chars": 6,
                "bubble_count": 1,
                "bubble_lens": [4],
                "total_reply_chars": 4,
                "thought_chars": 4,
                "thought_sim_vs_prev": 0.0,
                "explicit_silence": False,
                "not_a_but_b_hits": 0,
                "xray": {"total_volatile_chars": 500},
            }
        ],
        "usage": [
            {
                "provider": "tokenhub",
                "model": "hy4",
                "purpose": "mind_v3_inbound_qq",
                "prompt_tokens": 1000,
                "cache_hit_tokens": 800 if sample_idx > 1 else 0,
                "completion_tokens": 20,
                "cost_cny": 0.01,
                "latency_ms": 150,
                "error": "",
            }
        ],
    }


def test_run_evaluation_flushes_incrementally_per_scenario(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def _noop_runner(_ctx: Any) -> None:
        return None

    specs = [
        ScenarioSpec("sc_one", "replay", "sc_one（第一场景）", "对方", _noop_runner),
        ScenarioSpec("sc_two", "deep", "sc_two（第二场景）", "对方", _noop_runner),
        ScenarioSpec("sc_three", "regime", "sc_three（第三场景）", "对方", _noop_runner),
    ]
    out_dir = tmp_path / "run_out"
    seen_flushes: list[tuple[str, int, int, int]] = []

    monkeypatch.setattr(run_eval, "load_dotenv_readonly", lambda: None)
    monkeypatch.setattr(run_eval, "discover_all_scenarios", lambda _d: list(specs))
    monkeypatch.setattr(run_eval, "load_seed_file", lambda _p: {})
    monkeypatch.setattr(run_eval, "fast_channel_sleep", nullcontext)

    async def _fake_run_one_sample(
        spec: ScenarioSpec,
        sample_idx: int,
        *,
        budget: BudgetTracker,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        # Before sc_two starts, sc_one must already be flushed to all 4 output files on disk.
        if spec.scenario_id == "sc_two" and sample_idx == 1:
            assert (out_dir / "dialogue_only.md").is_file()
            assert (out_dir / "full_trace.md").is_file()
            m1 = json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))
            c1 = json.loads((out_dir / "cost.json").read_text(encoding="utf-8"))
            seen_flushes.append(
                (spec.scenario_id, m1["scenarios_completed"], m1["samples_completed"], c1["total_calls"])
            )
            assert m1["scenarios_completed"] == 1
            assert m1["samples_completed"] == 2
            assert c1["total_calls"] == 2
        if spec.scenario_id == "sc_three" and sample_idx == 1:
            m2 = json.loads((out_dir / "metrics.json").read_text(encoding="utf-8"))
            c2 = json.loads((out_dir / "cost.json").read_text(encoding="utf-8"))
            seen_flushes.append(
                (spec.scenario_id, m2["scenarios_completed"], m2["samples_completed"], c2["total_calls"])
            )
            assert m2["scenarios_completed"] == 2
            assert m2["samples_completed"] == 4
            assert c2["total_calls"] == 4

        budget.completed_cny += 0.01
        return _make_fake_sample(spec, sample_idx)

    monkeypatch.setattr(run_eval, "_run_one_sample", _fake_run_one_sample)

    summary = asyncio.run(
        run_eval.run_evaluation(
            label="inc_test",
            k=2,
            scenarios="all",
            max_cny=5.0,
            out_dir=out_dir,
        )
    )
    assert len(seen_flushes) == 2
    assert summary["metrics"]["scenarios_completed"] == 3
    assert summary["metrics"]["samples_completed"] == 6
    assert summary["cost"]["total_calls"] == 6
    assert summary["cost"]["total_cost_cny"] == pytest.approx(0.06)

    dlg_text = (out_dir / "dialogue_only.md").read_text(encoding="utf-8")
    assert "sc_one" in dlg_text and "sc_two" in dlg_text and "sc_three" in dlg_text

    trip = compute_tripwires(out_dir)
    assert trip["sample_count"] == 6
    assert trip["turn_count"] == 6

    err_log = capsys.readouterr().err
    assert "[1/3] flushed sc_one" in err_log
    assert "[2/3] flushed sc_two" in err_log
    assert "[3/3] flushed sc_three" in err_log


def test_run_evaluation_preserves_partial_progress_on_interrupt_or_budget(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def _noop_runner(_ctx: Any) -> None:
        return None

    specs = [
        ScenarioSpec("sc_a", "replay", "sc_a（场景A）", "对方", _noop_runner),
        ScenarioSpec("sc_b", "deep", "sc_b（场景B）", "对方", _noop_runner),
    ]
    monkeypatch.setattr(run_eval, "load_dotenv_readonly", lambda: None)
    monkeypatch.setattr(run_eval, "discover_all_scenarios", lambda _d: list(specs))
    monkeypatch.setattr(run_eval, "load_seed_file", lambda _p: {})
    monkeypatch.setattr(run_eval, "fast_channel_sleep", nullcontext)

    # Case 1: unexpected failure inside sc_b sample 2 preserves sc_a + sc_b#k1 via finally flush.
    out_err = tmp_path / "run_interrupt"

    async def _failing_sample(
        spec: ScenarioSpec,
        sample_idx: int,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        if spec.scenario_id == "sc_b" and sample_idx == 2:
            raise RuntimeError("simulated network drop")
        return _make_fake_sample(spec, sample_idx)

    monkeypatch.setattr(run_eval, "_run_one_sample", _failing_sample)
    with pytest.raises(RuntimeError, match="simulated network drop"):
        asyncio.run(
            run_eval.run_evaluation(
                label="interrupt_test",
                k=2,
                scenarios="all",
                max_cny=5.0,
                out_dir=out_err,
            )
        )
    m_int = json.loads((out_err / "metrics.json").read_text(encoding="utf-8"))
    assert m_int["scenarios_completed"] == 2
    assert m_int["samples_completed"] == 3

    # Case 2: budget exceeded on sc_b stops cleanly and flushes sc_a + stopped_due_to_budget=True.
    out_budget = tmp_path / "run_budget"

    async def _budget_sample(
        spec: ScenarioSpec,
        sample_idx: int,
        *,
        budget: BudgetTracker,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        if spec.scenario_id == "sc_b":
            budget.stopped_due_to_budget = True
            raise BudgetExceededError("cap reached")
        return _make_fake_sample(spec, sample_idx)

    monkeypatch.setattr(run_eval, "_run_one_sample", _budget_sample)
    res_budget = asyncio.run(
        run_eval.run_evaluation(
            label="budget_test",
            k=2,
            scenarios="all",
            max_cny=1.0,
            out_dir=out_budget,
        )
    )
    assert res_budget["metrics"]["stopped_due_to_budget"] is True
    assert res_budget["metrics"]["scenarios_completed"] == 1
    assert res_budget["metrics"]["samples_completed"] == 2
    c_bud = json.loads((out_budget / "cost.json").read_text(encoding="utf-8"))
    assert c_bud["stopped_due_to_budget"] is True
