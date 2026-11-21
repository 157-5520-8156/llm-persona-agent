from __future__ import annotations
from typing import Literal
import hashlib
import json
from pydantic import Field, model_validator
from .media_v2 import MobilePhotoPerformanceLanguageV1
from .schema_core import FrozenModel
class MediaSelection(FrozenModel):
    candidate_id: str = Field(min_length=1, max_length=256)
    family: Literal["life_share", "character_media"]
    delivery_mode: Literal["preview", "automatic"] = "preview"
    media_privacy_ceiling: Literal["ordinary", "personal", "intimate"] = "ordinary"
    expression_charge_ceiling: Literal["none", "subtle", "charged", "veiled"] = "none"
    recipient_ref: str | None = Field(default=None, min_length=1, max_length=512)
    private_expression_basis_ref: str | None = Field(default=None, min_length=1, max_length=512)
    performance_language: MobilePhotoPerformanceLanguageV1 | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    @model_validator(mode="after")
    def p1_public_preview_shape_is_closed(self) -> "MediaSelection":
        if self.delivery_mode == "automatic":
            raise ValueError("media selection automatic delivery requires a later acceptance lane")
        if self.family == "life_share" and (
            self.recipient_ref is not None
            or self.private_expression_basis_ref is not None
            or self.media_privacy_ceiling != "ordinary"
            or self.expression_charge_ceiling != "none"
        ):
            raise ValueError("life_share selection may not carry private or expressive authority")
        if (
            self.family == "life_share"
            and self.performance_language is not None
            and self.performance_language.performance_authorship == "private_recipient_performance"
        ):
            raise ValueError("life_share selection may not carry private recipient performance authorship")
        if (self.recipient_ref is None) != (self.private_expression_basis_ref is None):
            raise ValueError("private media selection recipient and basis must bind together")
        return self
def media_selection_hash(selection: MediaSelection) -> str:
    return hashlib.sha256(json.dumps(selection.model_dump(mode="json"), sort_keys=True, separators=(",", ":")).encode()).hexdigest()
__all__ = ["MediaSelection", "media_selection_hash"]
