from __future__ import annotations
from dataclasses import dataclass
from typing import Protocol
from .schemas import CommitResult, LedgerProjection, ProjectionCursor, WorldEvent
@dataclass(frozen=True, slots=True)
class ReplayEventEvidence:
    event: WorldEvent
    commit_id: str
    cursor: ProjectionCursor
    event_envelope_hash: str
@dataclass(frozen=True, slots=True)
class ReplayCommitEvidence:
    commit_id: str
    request_hash: str
    result: CommitResult
@dataclass(frozen=True, slots=True)
class ReplayEvidence:
    world_id: str
    cursor: ProjectionCursor
    reducer_bundle_version: str
    projection: LedgerProjection
    replay: LedgerProjection
    events: tuple[ReplayEventEvidence, ...]
    commits: tuple[ReplayCommitEvidence, ...]
__all__ = [
    "ReplayCommitEvidence",
    "ReplayEvidence",
    "ReplayEventEvidence",
]
