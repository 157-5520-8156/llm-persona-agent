from __future__ import annotations
import hashlib
import json
from datetime import datetime, timedelta
from typing import Literal
from pydantic import Field
from .image_evidence_contract import ImageEvidenceDeclaredPayload
from .media_v2 import PhotoCandidate
from .mood_view import active_mood_intensities
from .plugins.media_embodiment.evidence_grounding import (
    extract_grounded_visual_evidence,
)
from .schema_core import FrozenModel
ADVISORY_VERSION = "media-candidate-advisory.3"
def _digest(value: object) -> str:
    return hashlib.sha256(
        json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
class MediaCandidateAdvisory(FrozenModel):
    advisory_version: Literal["media-candidate-advisory.3"] = ADVISORY_VERSION
    candidate_id: str = Field(min_length=1, max_length=256)
    ecology_category: str = Field(min_length=1, max_length=128)
    freshness_bp: int = Field(ge=0, le=10_000)
    novelty_bp: int = Field(ge=0, le=10_000)
    visual_evidence_bp: int = Field(ge=0, le=10_000)
    budget_state: Literal["available", "constrained", "unconfigured"]
    advisory_score_bp: int = Field(ge=0, le=10_000)
    missing_signals: tuple[Literal["existing_media", "user_preference"], ...] = ()
    mood_context: tuple[tuple[str, int], ...] = ()
    digest: str = Field(pattern=r"^[0-9a-f]{64}$")
    def model_material(self) -> dict[str, object]:
        material: dict[str, object] = {
            "category": self.ecology_category,
            "freshness_bp": self.freshness_bp,
            "novelty_bp": self.novelty_bp,
            "visual_evidence_bp": self.visual_evidence_bp,
            "budget_state": self.budget_state,
            "advisory_score_bp": self.advisory_score_bp,
            "missing_signals": self.missing_signals,
            "mood_context": [
                {"dimension": item[0], "intensity_bp": item[1]}
                for item in self.mood_context
            ],
        }
        return material
class MediaCandidateAdvisoryCompiler:
    def compile(
        self,
        *,
        projection,
        candidate: PhotoCandidate,
        ledger: object | None = None,
    ) -> MediaCandidateAdvisory:  # type: ignore[no-untyped-def]
        if (
            projection.logical_time is None
            or candidate.opened_at is None
            or candidate.expires_at is None
            or candidate.ecology_category is None
        ):
            raise ValueError("media candidate advisory requires a P1 candidate and logical time")
        freshness = self._freshness(candidate=candidate, now=projection.logical_time)
        novelty = self._novelty(projection=projection, candidate=candidate, now=projection.logical_time)
        visual_evidence = self._visual_evidence_bp(candidate=candidate, ledger=ledger)
        budget_state, budget_score = self._budget(projection=projection)
        missing = ("existing_media", "user_preference")
        mood_context = tuple(
            tuple(item)
            for item in sorted(
                active_mood_intensities(
                    tuple(getattr(projection, "affect_episodes", ()) or ())
                ).items(),
                key=lambda item: (-item[1], item[0]),
            )[:3]
        )
        score = (freshness + novelty + visual_evidence + budget_score) // 4
        material = {
            "advisory_version": ADVISORY_VERSION,
            "candidate_id": candidate.candidate_id,
            "ecology_category": candidate.ecology_category,
            "freshness_bp": freshness,
            "novelty_bp": novelty,
            "visual_evidence_bp": visual_evidence,
            "budget_state": budget_state,
            "advisory_score_bp": score,
            "missing_signals": missing,
            "mood_context": mood_context,
        }
        return MediaCandidateAdvisory(**material, digest=_digest(material))
    @staticmethod
    def _visual_evidence_bp(*, candidate: PhotoCandidate, ledger: object | None) -> int:
        lookup = getattr(ledger, "lookup_event_commit", None) if ledger is not None else None
        if callable(lookup):
            for source in candidate.source_events:
                located = lookup(source.event_ref)
                if located is None or located[0].payload_hash != source.payload_hash:
                    continue
                event = located[0]
                if getattr(event, "event_type", None) != "ImageEvidenceDeclared":
                    continue
                try:
                    parsed = ImageEvidenceDeclaredPayload.model_validate_json(event.payload_json)
                except ValueError:
                    continue
                grounded = extract_grounded_visual_evidence(
                    parsed.image_evidence.planner_payload(),
                    fallback_visibility=parsed.image_evidence.visibility,
                )
                return grounded.richness_bp if grounded.photographable else 0
        return 10_000 if len(candidate.source_events) >= 2 else 0
    @staticmethod
    def _freshness(*, candidate: PhotoCandidate, now: datetime) -> int:
        assert candidate.opened_at is not None and candidate.expires_at is not None
        total = max(1.0, (candidate.expires_at - candidate.opened_at).total_seconds())
        remaining = max(0.0, (candidate.expires_at - now).total_seconds())
        return int(min(10_000, remaining * 10_000 / total))
    @staticmethod
    def _novelty(*, projection, candidate: PhotoCandidate, now: datetime) -> int:  # type: ignore[no-untyped-def]
        repeats = sum(
            1
            for item in getattr(projection, "media_opportunities", ())
            if item.ecology_category == candidate.ecology_category
            and item.ecology_observed_at is not None
            and now - timedelta(days=7) <= item.ecology_observed_at <= now
        )
        return 10_000 // (1 + repeats)
    @staticmethod
    def _budget(*, projection) -> tuple[Literal["available", "constrained", "unconfigured"], int]:  # type: ignore[no-untyped-def]
        accounts = tuple(item for item in getattr(projection, "budget_accounts", ()) if item.category == "image")
        if not accounts:
            return "unconfigured", 5_000
        available = sum(max(0, item.limit - item.spent - item.reserved) for item in accounts)
        return ("available", 10_000) if available > 0 else ("constrained", 0)
__all__ = ["ADVISORY_VERSION", "MediaCandidateAdvisory", "MediaCandidateAdvisoryCompiler"]
