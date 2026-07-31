from __future__ import annotations

import asyncio
from datetime import datetime
from uuid import uuid4

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query

from app.core.config import get_settings
from app.core.errors import AppError
from app.core.workspace import Workspace
from app.models.schemas import (
    ExecuteRequest,
    AIStatusResponse,
    ErrorCode,
    ExecutionReport,
    PlanGenerationRequest,
    PlanGenerationResponse,
    PlanApprovalRequest,
    PlanApprovalResponse,
    PlanRefreshRequest,
    PlanRefreshResponse,
    PlanStateChange,
    PlannerTestResponse,
    PlanRequest,
    PlanRefinementRequest,
    PlanRefinementResponse,
    UndoPreview,
    UndoRequest,
    UndoResult,
    ValidationResult,
    WorkflowDetail,
    WorkflowHistoryItem,
    WorkflowPlan,
    WorkflowTemplate,
    OllamaModelInfo,
    FirstRunState,
    LocalAISettings,
    LocalAISettingsResponse,
    ModelValidationRequest,
    ModelValidationResult,
    SetupCompleteRequest,
)
from app.services.database import AuditDatabase
from app.services.executor import ExecutionError, execute_workflow
from app.services.planner import create_plan, generate_plan
from app.services.local_ai import ai_status, installed_models, test_planner
from app.services.local_ai_settings import (
    complete_setup,
    effective_settings,
    first_run_state,
    read_settings,
    reset_settings,
    update_settings,
    validate_model,
)
from app.services.preconditions import changed_path_summary, enrich_plan, plan_hash_matches, workspace_identity
from app.services.refinement import refine_plan
from app.services.templates import get_template, list_templates
from app.services.undo import preview_undo, undo_workflow
from app.services.validator import validate_plan
from app.tools.file_tools import build_registry
from app.version import __version__

router = APIRouter()
_refinement_lock = asyncio.Lock()


def _workspace(path: str) -> Workspace:
    settings = get_settings()
    return Workspace.from_path(path, trash_name=settings.workspace_trash_name)


def _runtime_settings():
    return effective_settings(get_settings())


def _execution_registry(settings):
    from app.providers.ollama import OllamaProvider

    provider = OllamaProvider(settings) if settings.ollama_enabled else None
    return build_registry(settings, provider)


def _enrich_and_store(
    plan: WorkflowPlan,
    workspace: Workspace,
    *,
    plan_id: str | None = None,
    revision: int | None = None,
) -> WorkflowPlan:
    settings = get_settings()
    enriched = enrich_plan(plan, workspace, build_registry(settings), plan_id=plan_id, revision=revision)
    AuditDatabase(settings.database_url).save_plan_snapshot(enriched, str(workspace.root))
    return enriched


def _snapshot_error(reason: str, workflow_id: str | None = None) -> AppError:
    mappings = {
        "approval": ErrorCode.PLAN_APPROVAL_REQUIRED,
        "missing": ErrorCode.PLAN_SNAPSHOT_MISSING,
        "stale": ErrorCode.PLAN_REVISION_STALE,
        "workspace": ErrorCode.PLAN_WORKSPACE_MISMATCH,
        "integrity": ErrorCode.PLAN_INTEGRITY_MISMATCH,
    }
    code = mappings.get(reason, ErrorCode.PLAN_INTEGRITY_MISMATCH)
    return AppError(
        code,
        category="approval",
        status_code=409,
        recoverable=True,
        workflow_id=workflow_id,
        details={"snapshot_reason": reason},
    )


def _validate_execution_snapshot(
    database: AuditDatabase,
    request: ExecuteRequest,
    workspace: Workspace,
) -> tuple[WorkflowPlan | None, str | None]:
    """Return the canonical backend snapshot for execution.

    The browser may submit a full plan for compatibility, but execution uses
    the immutable plan JSON stored by the backend at generation/refresh time.
    This removes client-side JSON drift from the execution trust boundary.
    """
    if not request.plan.plan_id:
        return None, "missing"
    row = database.get_plan_snapshot(request.plan.plan_id, request.plan.revision)
    if row is None:
        return None, "stale"
    stored = WorkflowPlan.model_validate_json(row["plan_json"])
    if row["workspace"] != str(workspace.root):
        return stored, "workspace"
    if row["integrity_hash"] != stored.integrity_hash:
        return stored, "integrity"
    if not plan_hash_matches(stored) or stored.workspace_identity != workspace_identity(workspace):
        return stored, "integrity"
    reason = database.validate_plan_snapshot(
        stored,
        str(workspace.root),
        request.approval_token,
        require_approval=not request.dry_run,
    )
    if reason:
        return stored, reason
    return stored, None


def _approve_stored_snapshot(
    database: AuditDatabase,
    request: PlanApprovalRequest,
    workspace: Workspace,
) -> tuple[WorkflowPlan, str, datetime]:
    if not request.plan.plan_id:
        raise _snapshot_error("missing")
    row = database.get_plan_snapshot(request.plan.plan_id, request.plan.revision)
    if row is None:
        raise _snapshot_error("stale")
    stored = WorkflowPlan.model_validate_json(row["plan_json"])
    if row["workspace"] != str(workspace.root):
        raise _snapshot_error("workspace")
    if row["integrity_hash"] != stored.integrity_hash:
        raise _snapshot_error("integrity")
    if not plan_hash_matches(stored) or stored.workspace_identity != workspace_identity(workspace):
        raise _snapshot_error("integrity")
    try:
        token, approved_at = database.approve_plan_snapshot(stored, str(workspace.root))
    except ValueError as exc:
        raise _snapshot_error("approval") from exc
    return stored, token, approved_at


@router.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": __version__}


@router.get("/ai/status", response_model=AIStatusResponse)
async def local_ai_status() -> AIStatusResponse:
    return await ai_status(_runtime_settings())


@router.get("/ai/models", response_model=list[OllamaModelInfo])
async def local_ai_models() -> list[OllamaModelInfo]:
    return await installed_models(_runtime_settings())


@router.post("/ai/test-planner", response_model=PlannerTestResponse)
async def local_ai_test_planner() -> PlannerTestResponse:
    return await test_planner(_runtime_settings())


@router.get("/ai/settings", response_model=LocalAISettingsResponse)
async def local_ai_settings() -> LocalAISettingsResponse:
    return await read_settings(get_settings())


@router.put("/ai/settings", response_model=LocalAISettingsResponse)
async def save_local_ai_settings(request: LocalAISettings) -> LocalAISettingsResponse:
    return await update_settings(get_settings(), request)


@router.post("/ai/settings/reset", response_model=LocalAISettingsResponse)
async def reset_local_ai_settings() -> LocalAISettingsResponse:
    return await reset_settings(get_settings())


@router.post("/ai/models/validate", response_model=ModelValidationResult)
async def validate_local_model(request: ModelValidationRequest) -> ModelValidationResult:
    return await validate_model(get_settings(), request)


@router.get("/setup/status", response_model=FirstRunState)
async def setup_status() -> FirstRunState:
    return await first_run_state(get_settings())


@router.post("/setup/complete", response_model=FirstRunState)
async def finish_setup(request: SetupCompleteRequest) -> FirstRunState:
    complete_setup(get_settings(), request.deterministic_only)
    return await first_run_state(get_settings())


@router.post("/setup/use-deterministic", response_model=FirstRunState)
async def use_deterministic_setup() -> FirstRunState:
    complete_setup(get_settings(), True)
    return await first_run_state(get_settings())


@router.post("/plan", response_model=WorkflowPlan)
async def plan_workflow(request: PlanRequest) -> WorkflowPlan:
    settings = _runtime_settings()
    workspace = _workspace(request.workspace)
    plan = await create_plan(request.instruction, workspace, settings, request.use_mock, request.template_id)
    return _enrich_and_store(plan, workspace)


@router.post("/plans/generate", response_model=PlanGenerationResponse)
async def generate_workflow_plan(request: PlanGenerationRequest) -> PlanGenerationResponse:
    workspace = _workspace(request.workspace)
    result = await generate_plan(
        request.instruction, _workspace(request.workspace), _runtime_settings(), request.preferred_source,
        request.template_id, request.allow_fallback,
    )
    enriched = _enrich_and_store(result.plan, workspace)
    return result.model_copy(update={"plan": enriched})


@router.post("/plans/refine", response_model=PlanRefinementResponse)
async def refine_workflow_plan(request: PlanRefinementRequest) -> PlanRefinementResponse:
    if _refinement_lock.locked():
        raise AppError(
            ErrorCode.OLLAMA_REFINEMENT_UNAVAILABLE,
            category="refinement",
            status_code=409,
            recoverable=True,
            retryable=True,
        )
    async with _refinement_lock:
        workspace = _workspace(request.workspace)
        result = await refine_plan(
            request.existing_plan, request.original_instruction, request.refinement_instruction,
            workspace, _runtime_settings(), request.preferred_source, request.allow_fallback,
        )
        enriched = _enrich_and_store(
            result.plan,
            workspace,
            plan_id=request.existing_plan.plan_id,
            revision=max(1, request.existing_plan.revision + 1),
        )
        return result.model_copy(update={"plan": enriched})


@router.post("/plans/refresh-state", response_model=PlanRefreshResponse)
def refresh_plan_state(request: PlanRefreshRequest) -> PlanRefreshResponse:
    workspace = _workspace(request.workspace)
    database = AuditDatabase(get_settings().database_url)
    reason = database.validate_plan_snapshot(
        request.plan, str(workspace.root), None, require_approval=False,
    )
    if reason:
        raise _snapshot_error(reason)
    refreshed = _enrich_and_store(
        request.plan,
        workspace,
        plan_id=request.plan.plan_id,
        revision=request.plan.revision + 1,
    )
    return PlanRefreshResponse(
        plan=refreshed,
        changed_paths=[PlanStateChange(**item) for item in changed_path_summary(request.plan, refreshed)],
        warnings=["Approval was reset because filesystem state was recaptured."],
    )


@router.post("/plans/approve", response_model=PlanApprovalResponse)
def approve_plan(request: PlanApprovalRequest) -> PlanApprovalResponse:
    workspace = _workspace(request.workspace)
    database = AuditDatabase(get_settings().database_url)
    stored_plan, token, approved_at = _approve_stored_snapshot(database, request, workspace)
    assert stored_plan.plan_id and stored_plan.integrity_hash
    return PlanApprovalResponse(
        plan_id=stored_plan.plan_id,
        revision=stored_plan.revision,
        integrity_hash=stored_plan.integrity_hash,
        approval_token=token,
        approved_at=approved_at,
    )


@router.post("/validate", response_model=ValidationResult)
def validate_workflow(request: ExecuteRequest) -> ValidationResult:
    return validate_plan(
        request.plan, _workspace(request.workspace), build_registry(get_settings()),
        require_preconditions=True,
    )


@router.post("/plans/validate", response_model=ValidationResult)
def validate_generated_plan(request: ExecuteRequest) -> ValidationResult:
    return validate_workflow(request)


@router.post("/execute", response_model=ExecutionReport)
def execute(request: ExecuteRequest) -> ExecutionReport:
    settings = _runtime_settings()
    database = AuditDatabase(settings.database_url)
    workspace = _workspace(request.workspace)
    execution_plan, snapshot_reason = _validate_execution_snapshot(database, request, workspace)
    if snapshot_reason:
        raise _snapshot_error(snapshot_reason)
    assert execution_plan is not None
    if request.idempotency_key:
        existing = database.workflow_for_idempotency(request.idempotency_key)
        if existing is not None:
            detail = database.get_detail(existing["id"])
            if detail and detail.report:
                return detail.report
            raise AppError(
                ErrorCode.DUPLICATE_EXECUTION, category="idempotency", status_code=409,
                recoverable=True, workflow_id=existing["id"],
            )
    return execute_workflow(
        execution_plan, workspace, _execution_registry(settings), database,
        request.dry_run, request.confirmed_step_ids, request.instruction, request.template_id,
        idempotency_key=request.idempotency_key,
    )


def _background_execution(request: ExecuteRequest, workflow_id: str) -> None:
    settings = _runtime_settings()
    database = AuditDatabase(settings.database_url)
    try:
        execute_workflow(
            request.plan, _workspace(request.workspace), _execution_registry(settings), database,
            request.dry_run, request.confirmed_step_ids, request.instruction, request.template_id,
            workflow_id, request.idempotency_key,
        )
    except Exception:
        try:
            database.mark_terminal(workflow_id, "interrupted", {"code": "WORKFLOW_INTERRUPTED"})
        except Exception:
            pass


@router.post("/workflows/start")
def start_execution(request: ExecuteRequest, background_tasks: BackgroundTasks) -> dict[str, str]:
    settings = _runtime_settings()
    workspace = _workspace(request.workspace)
    registry = _execution_registry(settings)
    database = AuditDatabase(settings.database_url)
    execution_plan, snapshot_reason = _validate_execution_snapshot(database, request, workspace)
    if snapshot_reason:
        raise _snapshot_error(snapshot_reason)
    assert execution_plan is not None
    validation = validate_plan(execution_plan, workspace, registry, require_preconditions=True)
    if not validation.safe:
        raise ExecutionError("; ".join(issue.message for issue in validation.issues))
    if request.idempotency_key:
        existing = database.workflow_for_idempotency(request.idempotency_key)
        if existing is not None:
            return {"workflow_id": existing["id"], "status": existing["status"]}
    workflow_id = str(uuid4())
    created = database.create_workflow(
        workflow_id, str(workspace.root), execution_plan, request.instruction,
        request.dry_run, request.template_id, request.idempotency_key,
    )
    if not created and request.idempotency_key:
        existing = database.workflow_for_idempotency(request.idempotency_key)
        if existing is not None:
            return {"workflow_id": existing["id"], "status": existing["status"]}
    background_tasks.add_task(_background_execution, request.model_copy(update={"plan": execution_plan}), workflow_id)
    return {"workflow_id": workflow_id, "status": "running"}


@router.get("/templates", response_model=list[WorkflowTemplate])
def templates() -> list[WorkflowTemplate]:
    return list_templates()


@router.get("/templates/{template_id}", response_model=WorkflowTemplate)
def template_detail(template_id: str) -> WorkflowTemplate:
    template = get_template(template_id)
    if template is None:
        raise HTTPException(status_code=404, detail="Template not found")
    return template


@router.get("/workflows", response_model=list[WorkflowHistoryItem])
def workflow_history(limit: int = Query(default=50, ge=1, le=200)) -> list[WorkflowHistoryItem]:
    return AuditDatabase(get_settings().database_url).list_history(limit)


@router.get("/workflows/{workflow_id}", response_model=WorkflowDetail)
def workflow_detail(workflow_id: str) -> WorkflowDetail:
    detail = AuditDatabase(get_settings().database_url).get_detail(workflow_id)
    if detail is None:
        raise HTTPException(status_code=404, detail="Workflow not found")
    return detail


@router.get("/workflows/{workflow_id}/state", response_model=WorkflowDetail)
def workflow_state(workflow_id: str) -> WorkflowDetail:
    return workflow_detail(workflow_id)


@router.get("/workflows/{workflow_id}/undo-preview", response_model=UndoPreview)
def undo_preview(workflow_id: str) -> UndoPreview:
    return preview_undo(AuditDatabase(get_settings().database_url), workflow_id)


@router.post("/workflows/{workflow_id}/undo", response_model=UndoResult)
def undo(workflow_id: str, request: UndoRequest) -> UndoResult:
    return undo_workflow(
        AuditDatabase(get_settings().database_url), workflow_id, request.confirm, request.idempotency_key,
    )


@router.get("/workflows/{workflow_id}/undo-status", response_model=UndoPreview)
def undo_status(workflow_id: str) -> UndoPreview:
    return undo_preview(workflow_id)
