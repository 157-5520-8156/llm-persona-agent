"""Mechanical evidence for the World-v2 production chat hot path.
This reader joins two existing authorities without becoming one: immutable
``ModelResultRecorded`` audits from replay evidence and process-local monotonic
latency samples.  SQLite projection counters prove access shape directly; a
fast test is not allowed to stand in for "no historical replay".
"""
from __future__ import annotations
from dataclasses import dataclass
import math
from typing import Iterable
from .production_latency_trace import ProductionLatencySample, ProductionLatencyRecorder
from .sqlite_ledger import SQLiteProjectionPerformanceCounters, SQLiteWorldLedger
from .test_economy import ModelCallTrace, model_traces_from_projection
@dataclass(frozen=True, slots=True)
class ProductionPerformanceEvidence:
    model_calls: tuple[ModelCallTrace, ...]
    latency_samples: tuple[ProductionLatencySample, ...]
    projection_counters: SQLiteProjectionPerformanceCounters
class ProductionPerformanceEvidenceReader:
    def __init__(
        self, *, ledger: SQLiteWorldLedger, latency_recorder: ProductionLatencyRecorder
    ) -> None:
        self._ledger = ledger
        self._latency = latency_recorder
    def capture(self) -> ProductionPerformanceEvidence:
        projection = self._ledger.project()
        return ProductionPerformanceEvidence(
            model_calls=model_traces_from_projection(projection=projection),
            latency_samples=self._latency.samples(),
            projection_counters=self._ledger.performance_counters(),
        )
def _nearest_rank(values: tuple[float, ...], percentile: float) -> float:
    ordered = sorted(values)
    return ordered[math.ceil(percentile * len(ordered)) - 1]
__all__ = [
    "ProductionPerformanceEvidence",
    "ProductionPerformanceEvidenceReader",
    ]
