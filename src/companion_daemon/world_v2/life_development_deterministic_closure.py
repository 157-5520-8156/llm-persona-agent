from __future__ import annotations
import json
from .life_development_draft import (
    LifeDevelopmentCapabilityManifest,
    LifeDevelopmentPossibilityDraft,
)
from .life_development_source_closure import (
    LifeDevelopmentNovelOriginReview,
    LifeDevelopmentSourceClosureReview,
    parse_life_development_novel_origin_review,
    parse_life_development_source_closure_review,
)
from .schemas import WorldEvent
def decode_historical_general_closure(
    *,
    raw: str,
    draft: LifeDevelopmentPossibilityDraft,
) -> LifeDevelopmentSourceClosureReview:
    return parse_life_development_source_closure_review(raw=raw, draft=draft)
def decode_historical_focused_origin(
    *,
    raw: str,
    draft: LifeDevelopmentPossibilityDraft,
) -> LifeDevelopmentNovelOriginReview:
    return parse_life_development_novel_origin_review(raw=raw, draft=draft)
