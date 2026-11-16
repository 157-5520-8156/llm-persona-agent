from __future__ import annotations
from typing import Literal, Protocol
from .model_authority_identity import provider_lane_sets_are_independent
class LifeDevelopmentCompletionModel(Protocol):
    model: str
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> str: ...
class RoleBoundLifeDevelopmentModelAdapter:
    def __init__(
        self,
        *,
        model: LifeDevelopmentCompletionModel,
        role: Literal[
            "world_author",
            "world_author_source_reviewer",
        ],
    ) -> None:
        if role not in {"world_author", "world_author_source_reviewer"}:
            raise ValueError("life development adapter accepts only a world-author role")
        model_id = str(getattr(model, "model", "")).strip() or type(model).__name__
        self.model = f"{model_id}/life-development/{role}"
        self._model = model
        self._role = role
    @property
    def authority_origin(self) -> LifeDevelopmentCompletionModel:
        return self._model
    @property
    def role(self) -> str:
        return self._role
    @property
    def supports_strict_tool_choice(self) -> bool:
        return getattr(self._model, "supports_strict_tool_choice", False) is True
    async def complete_json(
        self, messages: list[dict[str, str]], *, temperature: float = 0.2,
        tools: list[dict[str, object]] | None = None, tool_choice: object | None = None,
    ) -> str:
        if tools is None:
            return await self.complete(messages, temperature=temperature)
        operation = getattr(self._model, "complete_json", None)
        if not callable(operation):
            raise TypeError("required life-review tool completion is unavailable")
        return await operation(
            messages, temperature=temperature, tools=tools, tool_choice=tool_choice,
        )
    async def complete(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.2,
    ) -> str:
        complete_json = getattr(self._model, "complete_json", None)
        if callable(complete_json):
            return await complete_json(messages, temperature=temperature)
        return await self._model.complete(messages, temperature=temperature)
    def wire_reselection_route(self) -> "RoleBoundLifeDevelopmentModelAdapter":
        route = getattr(self._model, "wire_reselection_route", None)
        if not callable(route):
            raise AttributeError("wrapped model has no wire reselection route")
        return RoleBoundLifeDevelopmentModelAdapter(
            model=route(),
            role=self._role,
        )
def life_development_reviewer_is_independent(
    *,
    author: object,
    reviewer: object | None,
) -> bool:
    return provider_lane_sets_are_independent(author, reviewer)
__all__ = [
    "LifeDevelopmentCompletionModel",
    "RoleBoundLifeDevelopmentModelAdapter",
    "life_development_reviewer_is_independent",
]
