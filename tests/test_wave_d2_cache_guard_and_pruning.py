"""Wave D2 Verification Suite: B11 Cache Attribution Board, CI CLI, & O01/O02/O04 Pruning Safety."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest

from companion_daemon.mechanism_catalog import verify_mechanism_catalog
from companion_daemon.world_v2.character_interior.structured_role import (
    StructuredCharacterRoleFaculty,
)
from companion_daemon.world_v2.dashboard_home_snapshot import (
    DashboardHomeSnapshotModule,
    DashboardRuntimeObservation,
    read_dashboard_cache_attribution,
)
from companion_daemon.world_v2.ledger import WorldLedger
from companion_daemon.usage_metrics import estimate_model_cost
from companion_daemon.world_v2.model_usage_budget import (
    CACHE_LOW_HIT_MIN_CALLS,
    CACHE_LOW_HIT_MIN_PROMPT_TOKENS,
    CACHE_LOW_HIT_RATE_THRESHOLD,
    VISIBLE_INBOUND_PURPOSES,
    WorldV2UsageStore,
    read_cache_hit_attribution,
    read_cache_hit_attribution_board,
)
from companion_daemon.world_v2.plugins import default_plugin_registry
from companion_daemon.world_v2.schemas import LedgerProjection

_REPO_ROOT = Path(__file__).resolve().parents[1]
_CI_SCRIPT = _REPO_ROOT / "scripts" / "ci" / "check_prefix_cache_stability.py"
_ANCHOR_NOW = datetime(2026, 11, 21, 12, 0, 0, tzinfo=UTC)


def _insert_usage(
    conn: sqlite3.Connection,
    *,
    recorded_at: datetime,
    purpose: str,
    model: str,
    prompt_tokens: int,
    cache_hit_tokens: int,
    completion_tokens: int,
    status: str = "succeeded",
) -> float:
    cache_miss_tokens = max(0, prompt_tokens - cache_hit_tokens)
    priced = estimate_model_cost(
        model=model,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        cache_hit_tokens=cache_hit_tokens,
        cache_miss_tokens=cache_miss_tokens,
        at=recorded_at,
    )
    cost_cny = priced.cny if priced is not None else 0.0
    conn.execute(
        """
        INSERT INTO world_v2_model_usage (
            recorded_at, purpose, actor, model, status, attempt,
            prompt_tokens, completion_tokens, cache_hit_tokens, cache_miss_tokens,
            cost_cny, reasoning_tokens
        ) VALUES (?, ?, 'agent:companion', ?, ?, 1, ?, ?, ?, ?, ?, 0)
        """,
        (
            recorded_at.isoformat(),
            purpose,
            model,
            status,
            prompt_tokens,
            completion_tokens,
            cache_hit_tokens,
            cache_miss_tokens,
            cost_cny,
        ),
    )
    return cost_cny


def _seed_usage_db(db_path: Path) -> WorldV2UsageStore:
    store = WorldV2UsageStore(path=str(db_path))
    conn = sqlite3.connect(db_path)
    try:
        # 1) Within 24h: inbound_turn healthy high cache hit (80%)
        for i in range(6):
            _insert_usage(
                conn,
                recorded_at=_ANCHOR_NOW - timedelta(hours=2 + i),
                purpose="inbound_turn",
                model="deepseek-chat",
                prompt_tokens=20_000,
                cache_hit_tokens=16_000,
                completion_tokens=400,
            )
        # 2) Within 24h: world_stimulus_appraisal low cache hit (10%, 6 calls, 120k pt -> WARNING!)
        for i in range(6):
            _insert_usage(
                conn,
                recorded_at=_ANCHOR_NOW - timedelta(hours=1 + i),
                purpose="world_stimulus_appraisal",
                model="deepseek-chat",
                prompt_tokens=20_000,
                cache_hit_tokens=2_000,
                completion_tokens=600,
            )
        # 2b) Plus 1 failed zero-token transport error (must count in failed_calls, NOT dilute calls)
        _insert_usage(
            conn,
            recorded_at=_ANCHOR_NOW - timedelta(minutes=30),
            purpose="world_stimulus_appraisal",
            model="deepseek-chat",
            prompt_tokens=0,
            cache_hit_tokens=0,
            completion_tokens=0,
            status="failed",
        )
        # 3) Within 24h: proactive_contact below min_calls (3 calls, low hit 5% -> NO warning)
        for i in range(3):
            _insert_usage(
                conn,
                recorded_at=_ANCHOR_NOW - timedelta(hours=3 + i),
                purpose="proactive_contact",
                model="deepseek-chat",
                prompt_tokens=20_000,
                cache_hit_tokens=1_000,
                completion_tokens=300,
            )
        # 4) Within 24h: excluded rows (budget_denied and image_generation must be ignored!)
        _insert_usage(
            conn,
            recorded_at=_ANCHOR_NOW - timedelta(hours=1),
            purpose="world_stimulus_appraisal",
            model="deepseek-chat",
            prompt_tokens=99_000,
            cache_hit_tokens=0,
            completion_tokens=0,
            status="budget_denied",
        )
        _insert_usage(
            conn,
            recorded_at=_ANCHOR_NOW - timedelta(hours=1),
            purpose="image_generation",
            model="wan2.6-image",
            prompt_tokens=50_000,
            cache_hit_tokens=0,
            completion_tokens=0,
        )
        # 5) Within 7d (4 days ago): memory_consolidation on glm-5.3-flash (zero-priced or low-cost)
        for i in range(5):
            _insert_usage(
                conn,
                recorded_at=_ANCHOR_NOW - timedelta(days=4, hours=i),
                purpose="memory_consolidation",
                model="qwen3.5-plus",
                prompt_tokens=12_000,
                cache_hit_tokens=3_000,
                completion_tokens=500,
            )
        # 6) Within 14d (10 days ago): deepseek offpeak (UTC 18:00)
        for i in range(5):
            _insert_usage(
                conn,
                recorded_at=_ANCHOR_NOW - timedelta(days=10) + timedelta(hours=6),
                purpose="proactive_contact",
                model="deepseek-chat",
                prompt_tokens=15_000,
                cache_hit_tokens=1_500,
                completion_tokens=200,
            )
        # 7) Older than 14d (20 days ago): must be excluded from 14d window
        _insert_usage(
            conn,
            recorded_at=_ANCHOR_NOW - timedelta(days=20),
            purpose="inbound_turn",
            model="deepseek-chat",
            prompt_tokens=100_000,
            cache_hit_tokens=0,
            completion_tokens=1000,
        )
        conn.commit()
    finally:
        conn.close()
    return store


def test_cache_hit_attribution_windows_pricing_and_warning_boundaries(tmp_path: Path) -> None:
    db_path = tmp_path / "usage.sqlite"
    store = _seed_usage_db(db_path)

    w24 = store.cache_hit_attribution(window_hours=24, now=_ANCHOR_NOW)
    assert w24["window_hours"] == 24
    assert w24["window_label"] == "24h"
    assert w24["total_calls"] == 15  # 6 inbound + 6 wsa + 3 proactive (excludes budget_denied & image_gen)
    assert w24["total_failed_calls"] == 1
    assert w24["total_prompt_tokens"] == 300_000
    assert w24["total_cache_hit_tokens"] == (6 * 16_000 + 6 * 2_000 + 3 * 1_000)
    assert w24["total_estimated_uncached_cny"] > w24["total_cost_cny"]
    assert w24["total_estimated_savings_cny"] == pytest.approx(
        w24["total_estimated_uncached_cny"] - w24["total_cost_cny"], abs=1e-4
    )

    rows_24 = {(r["purpose"], r["model"]): r for r in w24["by_purpose_model"]}
    inbound_row = rows_24[("inbound_turn", "deepseek-chat")]
    assert inbound_row["calls"] == 6
    assert inbound_row["cache_hit_rate"] == pytest.approx(0.8, abs=1e-4)
    assert inbound_row["low_cache_warning"] is False
    assert inbound_row["estimated_savings_cny"] > 0.0

    wsa_row = rows_24[("world_stimulus_appraisal", "deepseek-chat")]
    assert wsa_row["calls"] == 6
    assert wsa_row["failed_calls"] == 1
    assert wsa_row["cache_hit_rate"] == pytest.approx(0.1, abs=1e-4)
    assert wsa_row["low_cache_warning"] is True

    # proactive_contact has only 3 calls (< CACHE_LOW_HIT_MIN_CALLS=5) in 24h -> must NOT warn
    proactive_24 = rows_24[("proactive_contact", "deepseek-chat")]
    assert proactive_24["calls"] == 3
    assert proactive_24["low_cache_warning"] is False
    assert w24["low_cache_warning_targets"] == ["world_stimulus_appraisal:deepseek-chat"]

    # 7d picks up memory_consolidation (qwen3.5-plus, 5 calls, 60k pt, 25% hit -> warns)
    board = store.cache_hit_attribution_board(now=_ANCHOR_NOW)
    assert set(board.keys()) == {"24h", "7d", "14d"}
    assert board["7d"]["total_calls"] == 20
    assert "memory_consolidation:qwen3.5-plus" in board["7d"]["low_cache_warning_targets"]

    # 14d picks up older proactive_contact (3 + 5 = 8 calls, 135k pt, ~7.8% hit -> now warns!),
    # while still excluding the 20-day-old row
    assert board["14d"]["total_calls"] == 25
    assert "proactive_contact:deepseek-chat" in board["14d"]["low_cache_warning_targets"]

    # Standalone strictly read-only (?mode=ro) reader matches store output identically
    ro_board = read_cache_hit_attribution_board(db_path, now=_ANCHOR_NOW)
    assert ro_board == board
    ro_24 = read_cache_hit_attribution(db_path, window_hours=24, now=_ANCHOR_NOW)
    assert ro_24 == w24

    # Invalid window_hours fails closed
    with pytest.raises(ValueError):
        store.cache_hit_attribution(window_hours=0)
    with pytest.raises(ValueError):
        read_cache_hit_attribution(db_path, window_hours=-1)


def test_read_only_attribution_handles_missing_db_and_empty_table_without_creating_files(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "does_not_exist.sqlite"
    board = read_cache_hit_attribution_board(missing, now=_ANCHOR_NOW)
    assert not missing.exists()
    assert board["24h"]["total_calls"] == 0
    assert board["24h"]["overall_cache_hit_rate"] is None
    assert board["24h"]["by_purpose_model"] == []

    # DB exists but lacks world_v2_model_usage table
    empty_db = tmp_path / "empty.sqlite"
    sqlite3.connect(empty_db).close()
    res = read_cache_hit_attribution(empty_db, window_hours=24, now=_ANCHOR_NOW)
    assert res["total_calls"] == 0
    assert res["low_cache_warning_count"] == 0


def test_budget_state_and_visible_inbound_purposes_surface_cache_attribution(tmp_path: Path) -> None:
    db_path = tmp_path / "budget.sqlite"
    store = _seed_usage_db(db_path)

    assert "inbound_unified_impulse" in VISIBLE_INBOUND_PURPOSES
    assert "decoupled_replyer" not in VISIBLE_INBOUND_PURPOSES

    state = store.budget_state()
    assert "cache_hit_attribution" in state
    attr = state["cache_hit_attribution"]
    assert isinstance(attr, dict)
    assert set(attr.keys()) == {"24h", "7d", "14d"}
    for label in ("24h", "7d", "14d"):
        assert "by_purpose_model" in attr[label]
        assert "overall_cache_hit_rate" in attr[label]
        assert "total_estimated_savings_cny" in attr[label]


@pytest.mark.asyncio
async def test_dashboard_home_snapshot_surfaces_cache_attribution_and_preserves_backward_compat(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "dash_usage.sqlite"
    _seed_usage_db(db_path)
    ledger = WorldLedger(world_id="world:d2-dashboard-test")
    captured_at = _ANCHOR_NOW

    # 1) Without cache_attribution_reader: field is omitted cleanly for backward compatibility
    mod_plain = DashboardHomeSnapshotModule(
        ledger=ledger,
        deployment_id="dep:test",
        boot_id="boot:test",
        clock=lambda: captured_at,
    )
    snap_plain = await mod_plain.capture()
    ops_plain = snap_plain.to_payload()["sections"]["runtime_operations"]["data"]
    assert "cache_hit_attribution" not in ops_plain

    # 2) With cache_attribution_reader + runtime_observation: board is embedded & validated
    obs = DashboardRuntimeObservation(
        observed_at=captured_at,
        scheduler_state="ready",
        character_interior_state="ready",
        local_provider_capacity_state="ready",
        text_endpoint_state="ready",
        proactive_source_authority_state="ready",
        life_source_authority_state="ready",
        external_perception_upstream_state="ready",
        model_usage_budget_state="ready",
        process_latency_state="ready",
        storage_state="ready",
        expression_episode_state="disabled",
        expression_episode_mode="off",
        semantic_recall_state="ready",
        semantic_embedding_enabled=True,
    )
    mod_with_cache = DashboardHomeSnapshotModule(
        ledger=ledger,
        deployment_id="dep:test",
        boot_id="boot:test",
        clock=lambda: captured_at,
        cache_attribution_reader=lambda: read_dashboard_cache_attribution(db_path, now=captured_at),
    )
    snap_with_cache = await mod_with_cache.capture(runtime_observation=obs)
    ops_data = snap_with_cache.to_payload()["sections"]["runtime_operations"]["data"]
    assert "cache_hit_attribution" in ops_data
    board = ops_data["cache_hit_attribution"]
    assert board["window_24h"]["total_calls"] == 15
    assert board["window_24h"]["low_cache_warning_count"] == 1
    assert board["window_7d"]["total_calls"] == 20
    assert board["window_14d"]["total_calls"] == 25
    assert board["window_14d"]["total_estimated_savings_cny"] > 0.0


def test_ci_cli_script_executes_cleanly_with_json_and_db_flags(tmp_path: Path) -> None:
    db_path = tmp_path / "cli_usage.sqlite"
    _seed_usage_db(db_path)

    env = {"PYTHONPATH": str(_REPO_ROOT / "src")}
    proc = subprocess.run(
        [sys.executable, str(_CI_SCRIPT), "--json", "--db", str(db_path)],
        cwd=str(_REPO_ROOT),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stderr={proc.stderr}\nstdout={proc.stdout}"
    data = json.loads(proc.stdout)
    assert data["passed"] is True
    assert len(data["checks"]) == 6
    assert all(item["passed"] for item in data["checks"])
    assert "db_attribution" in data
    assert set(data["db_attribution"].keys()) == {"24h", "7d", "14d"}


def test_pruned_legacy_shells_removed_while_ledger_replay_and_ownership_stay_intact() -> None:
    # 1) Verified-dead O02/orphan files must remain deleted
    pruned_paths = (
        "src/companion_daemon/world_v2/character_interior/reply_post_process.py",
        "tests/world_v2/test_reply_post_process.py",
        "src/companion_daemon/world_v2/prehistory_life_materials.py",
        "scripts/run_text_endpoint.sh",
        "scripts/text_endpoint_watchdog.sh",
        "launchd/com.girl-agent.text-endpoint.plist",
        "launchd/com.girl-agent.text-endpoint-watchdog.plist",
    )
    for rel in pruned_paths:
        assert not (_REPO_ROOT / rel).exists(), f"pruned legacy shell unexpectedly present: {rel}"

    # 2) inbound_author.py no longer references retired reply_post_process
    inbound_author_src = (
        _REPO_ROOT / "src/companion_daemon/world_v2/character_interior/inbound_author.py"
    ).read_text(encoding="utf-8")
    assert "reply_post_process" not in inbound_author_src

    # 3) Plugin ownership & mechanism catalog closure remain 100% error-free
    ownership_errors = default_plugin_registry().verify_module_ownership(_REPO_ROOT)
    assert ownership_errors == [], f"module ownership errors: {ownership_errors}"

    catalog_report = verify_mechanism_catalog(
        _REPO_ROOT / "configs" / "mechanism_closure.yaml",
        repo_root=_REPO_ROOT,
    )
    assert catalog_report.errors == (), f"mechanism catalog errors: {catalog_report.errors}"

    # 4) Replay-critical LedgerProjection fields (.16 + aspirations) preserved for epoch2 state_hash parity
    for replay_field in ("goals", "resources", "attentions", "locations", "aspirations"):
        assert replay_field in LedgerProjection.model_fields

    # 5) Hot-Leaf / Cold-Writer temperature baseline invariant preserved
    class _StubModel:
        async def complete(self, messages, *, temperature=0.8):
            return "{}"

    role = StructuredCharacterRoleFaculty(
        model=_StubModel(),
        model_id="deepseek-chat",
        temperature=1.2,
    )
    assert role._temperature == 1.2
    assert role._state_writer_temperature == 0.75
    assert CACHE_LOW_HIT_MIN_CALLS == 5
    assert CACHE_LOW_HIT_MIN_PROMPT_TOKENS == 50_000
    assert CACHE_LOW_HIT_RATE_THRESHOLD == 0.40
