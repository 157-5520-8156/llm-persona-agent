"""Wave 9 unit tests: eliminating 64MB embedding & lexical Belady cache thrashing,
pre-warming clean prehistory vectors at startup, handling stale-head races in
life_development_runtime cleanly, and preserving diagnostic exception types in
latent_impulse_sampling fallback logs.
"""
from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from companion_daemon.world_v2 import associative_recall, recall_embedding
from companion_daemon.world_v2.character_interior import latent_impulse_sampling
from companion_daemon.world_v2.life_development_runtime import (
    LifeDevelopmentResult,
    LifeDevelopmentRuntime,
)
from companion_daemon.world_v2.recall_index import InMemoryRecallIndex
from companion_daemon.world_v2.recall_runtime import RecallCoordinator


class _FakeEmbedding:
    def __init__(self, *, dims: int = 8) -> None:
        self.version = f"fake:dims={dims}"
        self.dimensions = dims
        self.dense_match_threshold_bp = 4200
        self.calls: list[tuple[str, ...]] = []

    def embed(self, texts: tuple[str, ...]) -> tuple[tuple[float, ...], ...]:
        self.calls.append(tuple(texts))
        out: list[tuple[float, ...]] = []
        for idx, txt in enumerate(texts):
            seed = float((sum(ord(c) for c in txt) % 97) + idx + 1)
            vec = tuple(round((seed + j) / 100.0, 6) for j in range(self.dimensions))
            out.append(vec)
        return tuple(out)


def test_wave9_embedding_cache_bounds_and_exact_eviction(tmp_path: Path, monkeypatch):
    # Production defaults must comfortably hold >10k 1024-dim vectors without Belady thrash
    assert recall_embedding._MAX_CACHED_VECTORS_TOTAL >= 32_768
    assert recall_embedding._MAX_CACHED_VECTOR_BYTES_TOTAL >= 512 * 1024 * 1024

    db_path = tmp_path / "embed_cache.sqlite"
    delegate = _FakeEmbedding(dims=8)
    cached = recall_embedding.SQLiteCachedRecallEmbedding(
        path=db_path,
        world_id="world:test",
        delegate=delegate,
    )
    try:
        # Normal writes hit SQLite cache on re-read without re-invoking delegate
        v1 = cached.embed(("hello", "world"))
        assert len(delegate.calls) == 1
        v2 = cached.embed(("hello", "world"))
        assert len(delegate.calls) == 1
        assert v1 == v2

        # Under a tight monkeypatched row cap, eviction still triggers deterministically
        monkeypatch.setattr(recall_embedding, "_MAX_CACHED_VECTORS_TOTAL", 3)
        cached.embed(("a", "b", "c", "d"))
        row_count = cached._connection.execute(
            "SELECT COUNT(*) FROM world_recall_embedding_cache"
        ).fetchone()[0]
        assert row_count <= 3
    finally:
        cached.close()


def test_wave9_lexical_feature_cache_headroom_prevents_corpus_thrash():
    info = associative_recall._text_recall_features.cache_info()
    assert info.max_bytes >= 256 * 1024 * 1024
    assert info.maxsize >= 16_384
    assert associative_recall._cached_lexical_relevance_bp.cache_info().maxsize >= 16_384


def test_wave9_prepare_semantic_prewarms_clean_prehistory_vectors():
    delegate = _FakeEmbedding(dims=8)
    index = InMemoryRecallIndex(embedding=delegate)
    runtime = RecallCoordinator(index=index, semantic_embedding=delegate)
    doc = SimpleNamespace(
        document_id="doc:prehistory:1",
        text="[该经历或信息源自角色过往记忆] 高中晚自习下大雨在书店躲雨喝热可可",
        context_only=False,
        privacy_class="private",
        prehistory=SimpleNamespace(stage_code="high_school"),
    )
    snapshot = SimpleNamespace(documents=(doc,))
    warmed = runtime._warm_clean_prehistory_vectors(snapshot)  # type: ignore[arg-type]
    assert warmed == 1
    assert (
        delegate.version,
        "高中晚自习下大雨在书店躲雨喝热可可",
    ) in runtime._clean_prehistory_vectors
    # Second call is a 100% cache hit with zero extra embedding calls
    calls_before = len(delegate.calls)
    assert runtime._warm_clean_prehistory_vectors(snapshot) == 0  # type: ignore[arg-type]
    assert len(delegate.calls) == calls_before


@pytest.mark.asyncio
async def test_wave9_life_development_stale_head_value_error_becomes_stale_prefix_and_retries():
    rt = object.__new__(LifeDevelopmentRuntime)
    rt._owner = "agent:companion"
    rt._ledger = SimpleNamespace(
        project=lambda: SimpleNamespace(ledger_sequence=101, logical_time=datetime(2026, 11, 24, 12, 0, tzinfo=UTC))
    )
    rt._capsule_compiler = SimpleNamespace(
        compile_for_deliberation=lambda _q: (_ for _ in ()).throw(
            ValueError("historical Context resolution requires an indexed projection reader")
        )
    )
    stale_projection = SimpleNamespace(
        world_id="world:test",
        world_revision=10,
        deliberation_revision=1,
        ledger_sequence=100,
        logical_time=datetime(2026, 11, 24, 12, 0, tzinfo=UTC),
        semantic_hash="a" * 64,
    )
    wake = SimpleNamespace(event_id="ev:clock:1", logical_time=datetime(2026, 11, 24, 12, 0, tzinfo=UTC))

    res = rt._compile_pinned(projection=stale_projection, wake=wake)
    assert isinstance(res, LifeDevelopmentResult)
    assert res.status == "stale_prefix"
    assert res.reason_code == "life_development.context_prefix_stale"

    # prepare_outlook_once retries once on stale_prefix instead of failing immediately
    compile_attempts = 0

    def fake_compile_pinned(*, projection, wake):
        nonlocal compile_attempts
        compile_attempts += 1
        if compile_attempts == 1:
            return LifeDevelopmentResult(
                status="stale_prefix",
                reason_code="life_development.context_prefix_stale",
            )
        return (
            SimpleNamespace(trigger_ref="ev:clock:1"),
            None,
            {"recent_dialogue": []},
            SimpleNamespace(outcome_contract="world-consequence.2"),
        )

    rt._compile_pinned = fake_compile_pinned  # type: ignore[method-assign]
    rt._ledger = SimpleNamespace(
        project=lambda: SimpleNamespace(
            ledger_sequence=100 + compile_attempts,
            logical_time=datetime(2026, 11, 24, 12, 0, tzinfo=UTC),
        ),
        lookup_event_commit=lambda _ref: (SimpleNamespace(event_type="ClockAdvanced", event_id="ev:clock:1"), None),
    )
    refresh_mock = AsyncMock(return_value={"status": "refreshed"})
    rt._world_outlook = SimpleNamespace(
        view=lambda projection: {"needs_revision": True},
        next_preparation_due=lambda projection, view: None,
        refresh=refresh_mock,
    )
    out = await rt.prepare_outlook_once(wake_event_ref="ev:clock:1")
    assert compile_attempts == 2
    assert out == {"status": "refreshed"}
    refresh_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_wave9_latent_impulse_logs_exception_class_on_empty_timeout_error(caplog):
    class _TimeoutModel:
        async def complete_json(self, *_args, **_kwargs):
            raise TimeoutError()

    fake_snapshot = SimpleNamespace(
        world_id="w",
        snapshot_id="s",
        model_view=lambda: {"materials": {"recent_dialogue": []}},
    )
    fake_request = SimpleNamespace(
        trigger_ref="t",
        purpose="proactive_contact",
        snapshot=fake_snapshot,
    )
    with caplog.at_level(logging.WARNING, logger=latent_impulse_sampling.__name__):
        res = await latent_impulse_sampling.sample_latent_impulse_spotlight(
            model=_TimeoutModel(),
            living_frame_json="{}",
            request=fake_request,
            temperature=0.8,
        )
    assert res is None
    assert any("TimeoutError" in rec.message for rec in caplog.records)
