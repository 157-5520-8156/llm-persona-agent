from __future__ import annotations
from typing import Literal, Protocol
from pydantic import Field
from .schema_core import FrozenModel
from .schemas import Action
class PerceptionInputDescriptor(FrozenModel):
    attachment_ref: str = Field(min_length=1, max_length=512)
    analysis_kind: Literal["vision", "transcription"]
    content_hash: str = Field(pattern=r"^sha256:[0-9a-f]{64}$")
class PerceptionInputSource(Protocol):
    def describe(
        self, *, attachment_ref: str, analysis_kind: Literal["vision", "transcription"]
    ) -> PerceptionInputDescriptor: ...
    async def resolve(self, action: Action) -> tuple[str, str, str]: ...
__all__ = ["PerceptionInputDescriptor", "PerceptionInputSource"]
