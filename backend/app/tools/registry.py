from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from pydantic import BaseModel

from app.core.workspace import Workspace
from app.models.schemas import ToolName, ToolResult

ToolCallable = Callable[[Workspace, dict[str, Any], bool], ToolResult]


@dataclass(frozen=True)
class ToolSpec:
    name: ToolName
    handler: ToolCallable
    destructive: bool = False
    description: str = ""
    argument_model: type[BaseModel] | None = None
    precondition_kind: str = "none"


class ToolRegistry:
    def __init__(self) -> None:
        self._tools: dict[ToolName, ToolSpec] = {}

    def register(self, spec: ToolSpec) -> None:
        if spec.name in self._tools:
            raise ValueError(f"Tool already registered: {spec.name}")
        self._tools[spec.name] = spec

    def get(self, name: ToolName) -> ToolSpec:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise KeyError(f"Unsupported tool: {name}") from exc

    def names(self) -> set[ToolName]:
        return set(self._tools)

    def specs(self) -> list[ToolSpec]:
        return list(self._tools.values())
