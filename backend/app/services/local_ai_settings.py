from __future__ import annotations

import json
import os
import time
import asyncio

from pydantic import ValidationError

from app.core.config import Settings
from app.core.errors import AppError
from app.models.schemas import (
    ErrorCode,
    FirstRunState,
    LocalAISettings,
    LocalAISettingsResponse,
    ModelValidationRequest,
    ModelValidationResult,
)
from app.providers.base import LocalAIProvider, ProviderPlanRequest, ProviderSummaryRequest
from app.providers.ollama import OllamaProviderError
from app.services.database import AuditDatabase
from app.services.local_ai import ai_status, provider_for


SETTING_FIELDS = {
    "ollama_enabled": "ollama_enabled",
    "base_url": "ollama_base_url",
    "planner_model": "ollama_planner_model",
    "summarizer_model": "ollama_summarizer_model",
    "deterministic_fallback_enabled": "deterministic_fallback_enabled",
    "request_timeout_seconds": "ollama_request_timeout_seconds",
    "keep_alive": "ollama_keep_alive",
    "temperature": "ollama_temperature",
}
_model_validation_lock = asyncio.Lock()


def defaults_from_environment(base: Settings) -> LocalAISettings:
    return LocalAISettings(
        ollama_enabled=base.ollama_enabled,
        base_url=base.ollama_base_url,
        planner_model=base.ollama_planner_model or None,
        summarizer_model=base.ollama_summarizer_model or None,
        deterministic_fallback_enabled=base.deterministic_fallback_enabled,
        request_timeout_seconds=int(base.ollama_request_timeout_seconds),
        keep_alive=base.ollama_keep_alive,
        temperature=base.ollama_temperature,
    )


def _validated_runtime(base: Settings, local: LocalAISettings) -> Settings:
    updates = {
        runtime_name: getattr(local, public_name)
        for public_name, runtime_name in SETTING_FIELDS.items()
    }
    updates["ollama_planner_model"] = local.planner_model or ""
    updates["ollama_summarizer_model"] = local.summarizer_model or ""
    try:
        # Revalidate the complete model; model_copy intentionally skips validators.
        return Settings.model_validate({**base.model_dump(), **updates})
    except ValidationError as exc:
        raise AppError(
            ErrorCode.LOCAL_AI_SETTINGS_INVALID,
            category="settings",
            status_code=422,
            details={
                "fields": sorted({
                    str(item["loc"][0]) if item["loc"] else "settings"
                    for item in exc.errors()
                })
            },
        ) from exc


def effective_settings(base: Settings) -> Settings:
    """Merge a validated persisted row over environment-derived defaults."""
    persisted = AuditDatabase(base.database_url).load_local_ai_settings()
    if persisted is None:
        return base
    try:
        return _validated_runtime(base, LocalAISettings.model_validate(persisted))
    except (ValidationError, AppError):
        # A corrupt preference row must not prevent startup.
        return base


def setting_sources(base: Settings, persisted: bool) -> dict[str, str]:
    sources: dict[str, str] = {}
    for public_name, runtime_name in SETTING_FIELDS.items():
        sources[public_name] = (
            "persisted"
            if persisted
            else "environment"
            if runtime_name.upper() in os.environ
            else "default"
        )
    return sources


async def read_settings(
    base: Settings,
    provider: LocalAIProvider | None = None,
) -> LocalAISettingsResponse:
    persisted = AuditDatabase(base.database_url).load_local_ai_settings()
    effective = effective_settings(base)
    return LocalAISettingsResponse(
        settings=defaults_from_environment(effective),
        sources=setting_sources(base, persisted is not None),
        status=await ai_status(effective, provider),
    )


async def update_settings(
    base: Settings,
    local: LocalAISettings,
    provider: LocalAIProvider | None = None,
) -> LocalAISettingsResponse:
    runtime = _validated_runtime(base, local)
    if runtime.ollama_enabled and (local.planner_model or local.summarizer_model):
        active_provider = provider or provider_for(runtime)
        try:
            models = await active_provider.list_models()
        except OllamaProviderError:
            models = []
        if models:
            names = {model.name for model in models}
            missing = [
                model
                for model in (local.planner_model, local.summarizer_model)
                if model and model not in names
            ]
            if missing:
                raise AppError(
                    ErrorCode.OLLAMA_MODEL_NOT_FOUND,
                    category="settings",
                    status_code=422,
                    details={"models": missing},
                )
    try:
        database = AuditDatabase(base.database_url)
        database.save_local_ai_settings(local.model_dump(mode="json"))
        if local.ollama_enabled:
            prior = database.get_app_state("first_run") or {}
            database.set_app_state(
                "first_run",
                {
                    "schema_version": 1,
                    "setup_complete": bool(prior.get("setup_complete")),
                    "deterministic_only": False,
                },
            )
    except Exception as exc:
        raise AppError(
            ErrorCode.LOCAL_AI_SETTINGS_SAVE_FAILED,
            category="database",
            status_code=500,
        ) from exc
    return await read_settings(base, provider)


async def reset_settings(
    base: Settings,
    provider: LocalAIProvider | None = None,
) -> LocalAISettingsResponse:
    database = AuditDatabase(base.database_url)
    database.reset_local_ai_settings()
    database.set_app_state(
        "first_run",
        {"schema_version": 1, "setup_complete": False, "deterministic_only": False},
    )
    return await read_settings(base, provider)


async def validate_model(
    base: Settings,
    request: ModelValidationRequest,
    provider: LocalAIProvider | None = None,
) -> ModelValidationResult:
    if _model_validation_lock.locked():
        raise AppError(
            ErrorCode.LOCAL_MODEL_VALIDATION_FAILED,
            category="settings",
            status_code=409,
            recoverable=True,
            retryable=True,
        )
    async with _model_validation_lock:
        return await _validate_model_unlocked(base, request, provider)


async def _validate_model_unlocked(
    base: Settings,
    request: ModelValidationRequest,
    provider: LocalAIProvider | None,
) -> ModelValidationResult:
    runtime = effective_settings(base)
    active_provider = provider or provider_for(runtime)
    started = time.perf_counter()
    planner_ok = False
    summary_ok = False
    try:
        models = await active_provider.list_models()
        if request.model not in {model.name for model in models}:
            raise AppError(
                ErrorCode.OLLAMA_MODEL_NOT_FOUND,
                category="settings",
                status_code=404,
            )
        if request.capability in {"planner", "both"}:
            result = await active_provider.generate_plan(ProviderPlanRequest(
                model=request.model,
                prompt='Return JSON only: {"goal":"probe","steps":[]}',
                json_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["goal", "steps"],
                    "properties": {
                        "goal": {"type": "string"},
                        "steps": {"type": "array", "maxItems": 0},
                    },
                },
                keep_alive=runtime.ollama_keep_alive,
                temperature=0,
            ))
            planner_ok = json.loads(result.response_text) == {"goal": "probe", "steps": []}
        if request.capability in {"summarizer", "both"}:
            result = await active_provider.summarize(ProviderSummaryRequest(
                model=request.model,
                prompt='Use only this text: "The sky is blue." Return JSON only: {"summary":"The sky is blue."}',
                json_schema={
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["summary"],
                    "properties": {"summary": {"type": "string"}},
                },
                keep_alive=runtime.ollama_keep_alive,
                temperature=0,
            ))
            summary_ok = json.loads(result.response_text) == {"summary": "The sky is blue."}
    except AppError:
        raise
    except Exception as exc:
        raise AppError(
            ErrorCode.LOCAL_MODEL_VALIDATION_FAILED,
            category="settings",
            status_code=422,
            recoverable=True,
        ) from exc
    requested_ok = (
        planner_ok
        if request.capability == "planner"
        else summary_ok
        if request.capability == "summarizer"
        else planner_ok and summary_ok
    )
    warnings = [] if requested_ok else ["The model did not satisfy every requested structured-output probe."]
    response = ModelValidationResult(
        model=request.model,
        reachable=True,
        json_capability=requested_ok,
        planner_schema_capability=planner_ok,
        summary_capability=summary_ok,
        duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
        warnings=warnings,
    )
    database = AuditDatabase(base.database_url)
    for capability, valid in (("planner", planner_ok), ("summarizer", summary_ok)):
        if request.capability in {capability, "both"}:
            database.save_model_validation(
                request.model,
                capability,
                {"valid": valid, "result": response.model_dump(mode="json")},
            )
    return response


async def first_run_state(
    base: Settings,
    provider: LocalAIProvider | None = None,
) -> FirstRunState:
    database = AuditDatabase(base.database_url)
    saved = database.get_app_state("first_run") or {}
    runtime = effective_settings(base)
    status = await ai_status(runtime, provider)
    planner_validation = database.model_validation(status.selected_model, "planner")
    summary_validation = database.model_validation(status.selected_summarizer_model, "summarizer")
    deterministic_only = bool(saved.get("deterministic_only"))
    configured = bool(status.selected_model and status.selected_summarizer_model)
    complete = deterministic_only or bool(saved.get("setup_complete") and configured)
    if complete:
        next_action = "ready"
    elif not status.available:
        next_action = "start_ollama_or_choose_deterministic"
    elif status.installed_model_count == 0:
        next_action = "install_a_model_or_choose_deterministic"
    elif not configured:
        next_action = "select_models"
    else:
        next_action = "validate_and_complete"
    return FirstRunState(
        setup_complete=complete,
        ollama_reachable=status.available,
        installed_model_count=status.installed_model_count,
        planner_model_configured=bool(status.selected_model),
        summarizer_model_configured=bool(status.selected_summarizer_model),
        planner_model_validated=bool(planner_validation and planner_validation.get("valid")),
        summarizer_model_validated=bool(summary_validation and summary_validation.get("valid")),
        deterministic_mode_available=runtime.deterministic_fallback_enabled,
        deterministic_only=deterministic_only,
        next_action=next_action,
    )


def complete_setup(base: Settings, deterministic_only: bool) -> None:
    database = AuditDatabase(base.database_url)
    database.set_app_state(
        "first_run",
        {"schema_version": 1, "setup_complete": True, "deterministic_only": deterministic_only},
    )
    if deterministic_only:
        local = defaults_from_environment(effective_settings(base)).model_copy(
            update={"ollama_enabled": False, "deterministic_fallback_enabled": True}
        )
        database.save_local_ai_settings(local.model_dump(mode="json"))
