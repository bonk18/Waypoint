from __future__ import annotations

import logging
import sqlite3
from contextlib import asynccontextmanager
import json
from typing import Any, Awaitable, Callable
from uuid import uuid4

from fastapi import FastAPI
from fastapi import Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.api.routes import router
from app.core.config import get_settings
from app.core.errors import AppError, SAFE_MESSAGES
from app.core.workspace import WorkspaceError
from app.models.schemas import ErrorCode, ErrorDetail, ErrorResponse
from app.services.database import AuditDatabase
from app.services.executor import ExecutionError
from app.services.planner import PlannerError
from app.services.undo import UndoError
from app.version import __version__


logger = logging.getLogger("desktop_agent.api")

ASGIApp = Callable[
    [dict[str, Any], Callable[[], Awaitable[dict[str, Any]]], Callable[[dict[str, Any]], Awaitable[None]]],
    Awaitable[None],
]


class RequestSizeLimitMiddleware:
    """Reject oversized JSON request bodies before FastAPI parses them."""

    def __init__(self, app: ASGIApp, max_bytes: int) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def __call__(
        self,
        scope: dict[str, Any],
        receive: Callable[[], Awaitable[dict[str, Any]]],
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        if scope["type"] != "http" or scope.get("method") not in {"POST", "PUT", "PATCH"}:
            await self.app(scope, receive, send)
            return
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        raw_length = headers.get(b"content-length")
        try:
            declared_length = int(raw_length) if raw_length is not None else 0
        except ValueError:
            declared_length = 0
        if declared_length > self.max_bytes:
            await self._reject(send)
            return

        messages: list[dict[str, Any]] = []
        received_bytes = 0
        while True:
            message = await receive()
            messages.append(message)
            if message["type"] == "http.disconnect":
                break
            if message["type"] != "http.request":
                continue
            received_bytes += len(message.get("body", b""))
            if received_bytes > self.max_bytes:
                await self._reject(send)
                return
            if not message.get("more_body", False):
                break

        index = 0

        async def replay() -> dict[str, Any]:
            nonlocal index
            if index < len(messages):
                message = messages[index]
                index += 1
                return message
            return {"type": "http.request", "body": b"", "more_body": False}

        await self.app(scope, replay, send)

    @staticmethod
    async def _reject(
        send: Callable[[dict[str, Any]], Awaitable[None]],
    ) -> None:
        correlation_id = str(uuid4())
        detail = _safe_detail(
            ErrorCode.REQUEST_VALIDATION_FAILED,
            "request_size",
            correlation_id=correlation_id,
            recoverable=True,
        )
        detail.user_message = "The request is larger than the configured local API limit."
        payload = json.dumps(
            ErrorResponse(error=detail).model_dump(mode="json")
        ).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": 413,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(payload)).encode("ascii")),
            ],
        })
        await send({"type": "http.response.body", "body": payload})


def _response(detail: ErrorDetail, status_code: int) -> JSONResponse:
    return JSONResponse(status_code=status_code, content=ErrorResponse(error=detail).model_dump(mode="json"))


def _safe_detail(code: ErrorCode, category: str, *, correlation_id: str, retryable: bool = False, recoverable: bool = False) -> ErrorDetail:
    message = SAFE_MESSAGES[code]
    return ErrorDetail(
        code=code,
        category=category,
        message=message,
        user_message=message,
        retryable=retryable,
        recoverable=recoverable,
        correlation_id=correlation_id,
    )


@asynccontextmanager
async def lifespan(_: FastAPI):
    try:
        recovered = AuditDatabase(get_settings().database_url).mark_running_interrupted()
        if recovered:
            logger.warning("Marked %d unfinished workflows as interrupted during startup", recovered)
    except Exception:
        logger.exception("Startup workflow recovery failed")
    yield


app = FastAPI(
    title="Autonomous Desktop Workflow Agent",
    description="Safe local workflow planning and execution API.",
    version=__version__,
    lifespan=lifespan,
)

app.add_middleware(RequestSizeLimitMiddleware, max_bytes=get_settings().api_max_request_bytes)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(router, prefix="/api")


@app.exception_handler(AppError)
async def app_error_handler(_: Request, exc: AppError) -> JSONResponse:
    logger.warning("Application error %s [%s]: %s", exc.code, exc.correlation_id, exc.internal_message)
    return _response(exc.detail(), exc.status_code)


@app.exception_handler(RequestValidationError)
async def request_validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    correlation_id = str(uuid4())
    logger.info("Request validation failed [%s]: %s", correlation_id, exc.errors())
    detail = _safe_detail(ErrorCode.REQUEST_VALIDATION_FAILED, "validation", correlation_id=correlation_id, recoverable=True)
    detail.details = {"field_count": len(exc.errors())}
    return _response(detail, 422)


@app.exception_handler(WorkspaceError)
async def workspace_error_handler(_: Request, exc: WorkspaceError) -> JSONResponse:
    correlation_id = str(uuid4())
    lowered = str(exc).lower()
    if "does not exist" in lowered:
        code, status = ErrorCode.WORKSPACE_NOT_FOUND, 404
    elif "traversal" in lowered or "absolute" in lowered or "escapes" in lowered:
        code, status = ErrorCode.PATH_OUTSIDE_WORKSPACE, 400
    else:
        code, status = ErrorCode.WORKSPACE_ACCESS_DENIED, 403
    logger.info("Workspace error %s [%s]", code, correlation_id)
    return _response(_safe_detail(code, "workspace", correlation_id=correlation_id, recoverable=True), status)


@app.exception_handler(PlannerError)
async def planner_error_handler(_: Request, exc: PlannerError) -> JSONResponse:
    if exc.code is not None:
        correlation_id = str(uuid4())
        logger.warning("Local planner error %s [%s]", exc.code, correlation_id)
        detail = _safe_detail(
            exc.code,
            "planner",
            correlation_id=correlation_id,
            retryable=exc.retryable,
            recoverable=True,
        )
        return _response(detail, exc.status_code)
    mapping = {
        "unsupported_request": (ErrorCode.UNSUPPORTED_TOOL, 422, False),
        "safety_validation": (ErrorCode.PLAN_VALIDATION_FAILED, 422, False),
    }
    code, status, retryable = mapping.get(exc.category, (ErrorCode.OLLAMA_PLAN_INVALID, 422, False))
    correlation_id = str(uuid4())
    logger.warning("Planner error %s [%s]: %s", exc.category, correlation_id, str(exc))
    return _response(_safe_detail(code, "planner", correlation_id=correlation_id, retryable=retryable, recoverable=True), status)


@app.exception_handler(ExecutionError)
async def execution_error_handler(_: Request, exc: ExecutionError) -> JSONResponse:
    correlation_id = str(uuid4())
    logger.warning("Execution rejected [%s]: %s", correlation_id, str(exc))
    return _response(_safe_detail(ErrorCode.PLAN_VALIDATION_FAILED, "execution", correlation_id=correlation_id, recoverable=True), 422)


@app.exception_handler(UndoError)
async def undo_error_handler(_: Request, exc: UndoError) -> JSONResponse:
    correlation_id = str(uuid4())
    logger.warning("Undo error [%s]: %s", correlation_id, str(exc))
    return _response(_safe_detail(ErrorCode.UNDO_CONFLICT, "undo", correlation_id=correlation_id, recoverable=True), 409)


@app.exception_handler(sqlite3.Error)
async def database_error_handler(_: Request, exc: sqlite3.Error) -> JSONResponse:
    correlation_id = str(uuid4())
    logger.exception("Database error [%s]", correlation_id, exc_info=exc)
    return _response(_safe_detail(ErrorCode.DATABASE_WRITE_FAILED, "database", correlation_id=correlation_id, recoverable=True), 503)


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    correlation_id = str(uuid4())
    code = ErrorCode.WORKFLOW_NOT_FOUND if exc.status_code == 404 else ErrorCode.INTERNAL_ERROR
    message = str(exc.detail) if isinstance(exc.detail, str) and len(exc.detail) <= 160 else SAFE_MESSAGES[code]
    detail = _safe_detail(code, "http", correlation_id=correlation_id, recoverable=exc.status_code < 500)
    detail.message = message
    detail.user_message = message
    return _response(detail, exc.status_code)


@app.exception_handler(Exception)
async def unexpected_error_handler(_: Request, exc: Exception) -> JSONResponse:
    correlation_id = str(uuid4())
    logger.exception("Unexpected API error [%s]", correlation_id, exc_info=exc)
    return _response(_safe_detail(ErrorCode.INTERNAL_ERROR, "internal", correlation_id=correlation_id), 500)
