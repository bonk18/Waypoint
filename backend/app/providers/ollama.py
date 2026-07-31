from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any

import httpx

from app.core.config import Settings
from app.core.errors import SAFE_MESSAGES
from app.models.schemas import ErrorCode, OllamaHealth, OllamaModelInfo
from app.providers.base import (
    ProviderPlanRequest,
    ProviderPlanResult,
    ProviderRefinementRequest,
    ProviderRefinementResult,
    ProviderSummaryRequest,
    ProviderSummaryResult,
)


MAX_RESPONSE_BYTES = 2 * 1024 * 1024


class OllamaProviderError(RuntimeError):
    def __init__(
        self,
        code: ErrorCode,
        *,
        retryable: bool = False,
        status_code: int = 503,
        category: str = "ollama",
    ) -> None:
        self.code = code
        self.retryable = retryable
        self.status_code = status_code
        self.category = category
        super().__init__(SAFE_MESSAGES[code])


class OllamaProvider:
    """Bounded asynchronous client for Ollama's native local REST API."""

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self._client = client

    def _new_client(self) -> httpx.AsyncClient:
        timeout = httpx.Timeout(
            self.settings.ollama_request_timeout_seconds,
            connect=self.settings.ollama_connect_timeout_seconds,
        )
        return httpx.AsyncClient(
            base_url=self.settings.ollama_base_url,
            timeout=timeout,
            trust_env=False,
        )

    async def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        owned = self._client is None
        client = self._client or self._new_client()
        try:
            response = await client.request(method, path, **kwargs)
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise OllamaProviderError(ErrorCode.OLLAMA_INVALID_RESPONSE)
            if response.status_code >= 400:
                self._raise_http_error(response)
            try:
                payload = response.json()
            except (json.JSONDecodeError, ValueError) as exc:
                raise OllamaProviderError(ErrorCode.OLLAMA_INVALID_RESPONSE) from exc
            if not isinstance(payload, dict):
                raise OllamaProviderError(ErrorCode.OLLAMA_INVALID_RESPONSE)
            return payload
        except httpx.TimeoutException as exc:
            raise OllamaProviderError(ErrorCode.OLLAMA_TIMEOUT, retryable=True, status_code=504) from exc
        except (httpx.ConnectError, httpx.NetworkError, httpx.InvalidURL) as exc:
            raise OllamaProviderError(ErrorCode.OLLAMA_CONNECTION_FAILED, retryable=True) from exc
        finally:
            if owned:
                await client.aclose()

    @staticmethod
    def _raise_http_error(response: httpx.Response) -> None:
        message = response.text[:1000].lower()
        if response.status_code == 404 and "model" in message:
            code, status = ErrorCode.OLLAMA_MODEL_NOT_FOUND, 404
        elif "context" in message and ("length" in message or "window" in message):
            code, status = ErrorCode.OLLAMA_CONTEXT_LIMIT, 413
        elif any(term in message for term in ("out of memory", "resource exhausted", "not enough memory")):
            code, status = ErrorCode.OLLAMA_RESOURCE_EXHAUSTED, 503
        elif any(term in message for term in ("load model", "runner", "model loading")):
            code, status = ErrorCode.OLLAMA_MODEL_LOAD_FAILED, 503
        else:
            code, status = ErrorCode.OLLAMA_HTTP_ERROR, 502
        raise OllamaProviderError(code, retryable=status >= 500, status_code=status)

    async def health_check(self) -> OllamaHealth:
        if not self.settings.ollama_enabled:
            return OllamaHealth(
                available=False,
                base_url=self.settings.ollama_base_url,
                error_code=ErrorCode.OLLAMA_DISABLED,
                user_message=SAFE_MESSAGES[ErrorCode.OLLAMA_DISABLED],
            )
        try:
            payload = await self._request("GET", "/api/version")
            version = payload.get("version")
            if not isinstance(version, str) or not version.strip():
                raise OllamaProviderError(ErrorCode.OLLAMA_INVALID_RESPONSE)
            return OllamaHealth(
                available=True,
                base_url=self.settings.ollama_base_url,
                version=version,
            )
        except OllamaProviderError as exc:
            return OllamaHealth(
                available=False,
                base_url=self.settings.ollama_base_url,
                error_code=exc.code,
                user_message=SAFE_MESSAGES[exc.code],
            )

    async def list_models(self) -> list[OllamaModelInfo]:
        if not self.settings.ollama_enabled:
            raise OllamaProviderError(ErrorCode.OLLAMA_DISABLED, status_code=409)
        payload = await self._request("GET", "/api/tags")
        raw_models = payload.get("models")
        if not isinstance(raw_models, list):
            raise OllamaProviderError(ErrorCode.OLLAMA_INVALID_RESPONSE)
        models: list[OllamaModelInfo] = []
        for raw in raw_models:
            if not isinstance(raw, dict):
                raise OllamaProviderError(ErrorCode.OLLAMA_INVALID_RESPONSE)
            name = raw.get("name") or raw.get("model")
            if not isinstance(name, str) or not name:
                raise OllamaProviderError(ErrorCode.OLLAMA_INVALID_RESPONSE)
            details = raw.get("details") if isinstance(raw.get("details"), dict) else {}
            modified: datetime | None = None
            if isinstance(raw.get("modified_at"), str):
                try:
                    modified = datetime.fromisoformat(raw["modified_at"].replace("Z", "+00:00"))
                except ValueError:
                    modified = None
            models.append(OllamaModelInfo(
                name=name,
                size_bytes=raw.get("size") if isinstance(raw.get("size"), int) else None,
                parameter_size=details.get("parameter_size") if isinstance(details.get("parameter_size"), str) else None,
                quantization=details.get("quantization_level") if isinstance(details.get("quantization_level"), str) else None,
                family=details.get("family") if isinstance(details.get("family"), str) else None,
                modified_at=modified,
                supports_planning=None,
            ))
        return sorted(models, key=lambda item: item.name.casefold())

    async def _generate(self, request: ProviderPlanRequest) -> ProviderPlanResult:
        if not self.settings.ollama_enabled:
            raise OllamaProviderError(ErrorCode.OLLAMA_DISABLED, status_code=409)
        started = time.perf_counter()
        payload = await self._request("POST", "/api/generate", json={
            "model": request.model,
            "prompt": request.prompt,
            "format": request.json_schema,
            "stream": False,
            "keep_alive": request.keep_alive,
            "options": {"temperature": request.temperature},
        })
        response_text = payload.get("response")
        if not isinstance(response_text, str):
            raise OllamaProviderError(ErrorCode.OLLAMA_INVALID_RESPONSE)
        if not response_text.strip():
            raise OllamaProviderError(ErrorCode.OLLAMA_EMPTY_RESPONSE)
        returned_model = payload.get("model")
        return ProviderPlanResult(
            model=returned_model if isinstance(returned_model, str) else request.model,
            response_text=response_text,
            duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
            response_character_count=len(response_text),
            provider_metadata={
                "done_reason": payload.get("done_reason"),
                "prompt_eval_count": payload.get("prompt_eval_count"),
                "eval_count": payload.get("eval_count"),
            },
        )

    async def generate_plan(self, request: ProviderPlanRequest) -> ProviderPlanResult:
        return await self._generate(request)

    async def refine_plan(self, request: ProviderRefinementRequest) -> ProviderRefinementResult:
        result = await self._generate(request)
        return ProviderRefinementResult.model_validate(result.model_dump())

    async def summarize(self, request: ProviderSummaryRequest) -> ProviderSummaryResult:
        result = await self._generate(request)
        return ProviderSummaryResult.model_validate(result.model_dump())


def select_planning_model(configured: str, models: list[OllamaModelInfo]) -> str:
    names = {model.name: model for model in models}
    if configured:
        if configured not in names:
            raise OllamaProviderError(ErrorCode.OLLAMA_MODEL_NOT_FOUND, status_code=404)
        return configured
    if not models:
        raise OllamaProviderError(ErrorCode.OLLAMA_MODEL_NOT_CONFIGURED, status_code=409)
    preferred_terms = ("qwen", "llama", "mistral", "gemma", "phi")
    ranked = sorted(
        models,
        key=lambda model: (
            next((index for index, term in enumerate(preferred_terms) if term in model.name.casefold()), len(preferred_terms)),
            model.name.casefold(),
        ),
    )
    return ranked[0].name
