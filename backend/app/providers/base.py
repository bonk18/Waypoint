from __future__ import annotations

from typing import Any, Protocol

from pydantic import BaseModel, Field

from app.models.schemas import OllamaHealth, OllamaModelInfo


class ProviderPlanRequest(BaseModel):
    model: str
    prompt: str
    json_schema: dict[str, Any]
    keep_alive: str
    temperature: float = 0


class ProviderPlanResult(BaseModel):
    model: str
    response_text: str
    duration_ms: int
    response_character_count: int
    provider_metadata: dict[str, Any] = Field(default_factory=dict)


class ProviderRefinementRequest(ProviderPlanRequest):
    pass


class ProviderRefinementResult(ProviderPlanResult):
    pass


class ProviderSummaryRequest(ProviderPlanRequest):
    pass


class ProviderSummaryResult(ProviderPlanResult):
    pass


class LocalAIProvider(Protocol):
    async def health_check(self) -> OllamaHealth: ...

    async def list_models(self) -> list[OllamaModelInfo]: ...

    async def generate_plan(self, request: ProviderPlanRequest) -> ProviderPlanResult: ...

    async def refine_plan(self, request: ProviderRefinementRequest) -> ProviderRefinementResult: ...

    async def summarize(self, request: ProviderSummaryRequest) -> ProviderSummaryResult: ...
