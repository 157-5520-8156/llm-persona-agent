from __future__ import annotations
import json
STRUCTURAL_LIFE_REVIEW_MODEL_ID = "structural/life-review.1"
STRUCTURAL_LIFE_REVIEW_REASON = (
    "structural-life-review.1: no semantic review. Cited existing-world refs were "
    "resolved to exact ledger/pinned material and opaque refs were validated by the "
    "draft compiler before this point; invented detail within the draft is the "
    "World Author's authority."
)
_SUPPORTED = json.dumps(
    {"decision": "supported", "reason": STRUCTURAL_LIFE_REVIEW_REASON},
    ensure_ascii=False,
    separators=(",", ":"),
)
class StructuralLifeReviewModel:
    model = STRUCTURAL_LIFE_REVIEW_MODEL_ID
    supports_strict_tool_choice = False
    semantic_authority_id = STRUCTURAL_LIFE_REVIEW_MODEL_ID
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> str:
        del messages, temperature
        return _SUPPORTED
    async def complete_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
        tools: list[dict[str, object]] | None = None,
        tool_choice: object | None = None,
    ) -> str:
        del tools, tool_choice
        return await self.complete(messages, temperature=temperature)
    def health_snapshot(self) -> dict[str, object]:
        return {"mode": "structural", "model": STRUCTURAL_LIFE_REVIEW_MODEL_ID}
def is_structural_life_review(model: object | None) -> bool:
    seen: set[int] = set()
    current = model
    while current is not None and id(current) not in seen:
        if isinstance(current, StructuralLifeReviewModel):
            return True
        seen.add(id(current))
        current = getattr(current, "authority_origin", None) or getattr(current, "_model", None)
    return False
__all__ = [
    "STRUCTURAL_LIFE_REVIEW_MODEL_ID",
    "STRUCTURAL_LIFE_REVIEW_REASON",
    "StructuralLifeReviewModel",
    "is_structural_life_review",
]
