from __future__ import annotations

import asyncio
import json
import time

from pydantic import BaseModel, ConfigDict

from app.core.config import Settings
from app.core.errors import SAFE_MESSAGES
from app.models.schemas import (
    AIStatusResponse,
    ErrorCode,
    OllamaModelInfo,
    PlannerTestResponse,
)
from app.providers.base import LocalAIProvider, ProviderPlanRequest
from app.providers.ollama import OllamaProvider, OllamaProviderError, select_planning_model
from app.services.database import AuditDatabase
from app.services.planner import PlannerError


class _ProbeResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    safe: bool


_test_lock = asyncio.Lock()


def provider_for(settings: Settings) -> LocalAIProvider:
    return OllamaProvider(settings)


async def ai_status(
    settings: Settings,
    provider: LocalAIProvider | None = None,
) -> AIStatusResponse:
    provider = provider or provider_for(settings)
    if not settings.ollama_enabled:
        return AIStatusResponse(
            enabled=False,
            available=False,
            base_url=settings.ollama_base_url,
            configured_model=settings.ollama_planner_model or None,
            selected_summarizer_model=settings.ollama_summarizer_model or None,
            deterministic_fallback_enabled=settings.deterministic_fallback_enabled,
            user_message=SAFE_MESSAGES[ErrorCode.OLLAMA_DISABLED],
        )
    health = await provider.health_check()
    if not health.available:
        return AIStatusResponse(
            enabled=True,
            available=False,
            base_url=settings.ollama_base_url,
            configured_model=settings.ollama_planner_model or None,
            selected_summarizer_model=settings.ollama_summarizer_model or None,
            deterministic_fallback_enabled=settings.deterministic_fallback_enabled,
            user_message=health.user_message or SAFE_MESSAGES[ErrorCode.OLLAMA_UNAVAILABLE],
        )
    try:
        models = await provider.list_models()
    except OllamaProviderError as exc:
        return AIStatusResponse(
            enabled=True,
            available=False,
            base_url=settings.ollama_base_url,
            server_version=health.version,
            configured_model=settings.ollama_planner_model or None,
            selected_summarizer_model=settings.ollama_summarizer_model or None,
            deterministic_fallback_enabled=settings.deterministic_fallback_enabled,
            user_message=SAFE_MESSAGES[exc.code],
        )
    try:
        selected = select_planning_model(settings.ollama_planner_model, models)
    except OllamaProviderError as exc:
        selected = None
        message = SAFE_MESSAGES[exc.code]
    else:
        message = f"Local planning is available with {selected}."
    try:
        summarizer = select_planning_model(
            settings.ollama_summarizer_model or selected or settings.ollama_planner_model,
            models,
        )
    except OllamaProviderError:
        summarizer = None
    names = {model.name for model in models}
    database = AuditDatabase(settings.database_url)
    planner_validation = database.model_validation(selected, "planner")
    summarizer_validation = database.model_validation(summarizer, "summarizer")
    return AIStatusResponse(
        enabled=True,
        available=True,
        base_url=settings.ollama_base_url,
        server_version=health.version,
        configured_model=settings.ollama_planner_model or None,
        selected_model=selected,
        configured_model_installed=bool(settings.ollama_planner_model and settings.ollama_planner_model in names),
        installed_model_count=len(models),
        deterministic_fallback_enabled=settings.deterministic_fallback_enabled,
        user_message=message,
        selected_summarizer_model=summarizer,
        summarizer_model_installed=bool(summarizer and summarizer in names),
        planner_model_auto_selected=not bool(settings.ollama_planner_model) and selected is not None,
        summarizer_model_auto_selected=not bool(settings.ollama_summarizer_model) and summarizer is not None,
        planner_selection_reason="configured" if settings.ollama_planner_model else "stable automatic selection",
        summarizer_selection_reason=(
            "configured"
            if settings.ollama_summarizer_model
            else "planner model fallback"
            if summarizer == selected
            else "stable automatic selection"
        ),
        planner_validation_status=(
            "valid" if planner_validation and planner_validation.get("valid") else None
        ),
        summarizer_validation_status=(
            "valid" if summarizer_validation and summarizer_validation.get("valid") else None
        ),
    )


async def installed_models(
    settings: Settings,
    provider: LocalAIProvider | None = None,
) -> list[OllamaModelInfo]:
    provider = provider or provider_for(settings)
    try:
        return await provider.list_models()
    except OllamaProviderError as exc:
        raise PlannerError(
            str(exc),
            exc.category,
            code=exc.code,
            retryable=exc.retryable,
            status_code=exc.status_code,
        ) from exc


async def test_planner(
    settings: Settings,
    provider: LocalAIProvider | None = None,
) -> PlannerTestResponse:
    if _test_lock.locked():
        raise PlannerError(
            "A local planner test is already running.",
            "ollama_test_busy",
            code=ErrorCode.OLLAMA_TEST_FAILED,
            retryable=True,
            status_code=409,
        )
    async with _test_lock:
        provider = provider or provider_for(settings)
        started = time.perf_counter()
        try:
            health = await provider.health_check()
            if not health.available:
                code = health.error_code or ErrorCode.OLLAMA_UNAVAILABLE
                raise OllamaProviderError(code, retryable=True)
            models = await provider.list_models()
            model = select_planning_model(settings.ollama_planner_model, models)
            result = await provider.generate_plan(ProviderPlanRequest(
                model=model,
                prompt='Return JSON only: {"status":"ok","safe":true}',
                json_schema=_ProbeResult.model_json_schema(),
                keep_alive=settings.ollama_keep_alive,
                temperature=0,
            ))
            parsed = _ProbeResult.model_validate(json.loads(result.response_text))
            valid = parsed.status == "ok" and parsed.safe is True
            return PlannerTestResponse(
                success=valid,
                model=model,
                duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
                validation_status="valid" if valid else "invalid",
                error_code=None if valid else ErrorCode.OLLAMA_TEST_FAILED,
                user_message="Local structured planning is working." if valid else SAFE_MESSAGES[ErrorCode.OLLAMA_TEST_FAILED],
            )
        except OllamaProviderError as exc:
            raise PlannerError(
                str(exc),
                exc.category,
                code=exc.code,
                retryable=exc.retryable,
                status_code=exc.status_code,
            ) from exc
        except (ValueError, json.JSONDecodeError) as exc:
            raise PlannerError(
                "The harmless local planner test returned invalid structured output.",
                "ollama_test_invalid",
                code=ErrorCode.OLLAMA_TEST_FAILED,
            ) from exc
