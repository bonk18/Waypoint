from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.core.errors import AppError, SAFE_MESSAGES
from app.core.workspace import Workspace
from app.models.schemas import ErrorCode, ExecutionReport, StepExecution, SummaryMode, ToolResult, WorkflowMetrics, WorkflowPlan
from app.services.database import AuditDatabase
from app.services.documents import atomic_replace_text
from app.services.preconditions import (
    approved_operations,
    plan_hash_matches,
    verify_step_preconditions,
    workspace_identity,
)
from app.services.reporting import build_markdown_report
from app.services.validator import validate_plan
from app.tools.file_tools import file_hash
from app.tools.registry import ToolRegistry


class ExecutionError(RuntimeError):
    """Raised when a workflow cannot start safely."""


def _metrics(steps: list[StepExecution], duration_ms: int) -> WorkflowMetrics:
    metrics = WorkflowMetrics(execution_duration_ms=duration_ms)
    outputs: list[str] = []
    for step in steps:
        if step.status != "completed" and not (
            step.status == "conflict" and step.result.data.get("mutation_performed")
        ):
            continue
        data = step.result.data
        moves = data.get("moves", data.get("moved", []))
        if isinstance(moves, list):
            count = len(moves)
            metrics.files_moved += count
            metrics.bytes_moved += sum(int(item.get("bytes", 0)) for item in moves if isinstance(item, dict))
            if step.tool.value == "move_duplicates_to_trash":
                metrics.duplicates_moved += count
        metrics.files_renamed += int(data.get("renamed", 0))
        created = data.get("created_files", [])
        if isinstance(created, list):
            metrics.files_created += len(created)
            outputs.extend(str(item) for item in created)
        metrics.bytes_archived += int(data.get("bytes_archived", 0))
        duplicates = data.get("duplicates", [])
        if isinstance(duplicates, list):
            metrics.duplicates_found += sum(max(0, len(group) - 1) for group in duplicates if isinstance(group, list))
        summary_metadata = data.get("summary_metadata")
        if isinstance(summary_metadata, dict) and summary_metadata.get("mode"):
            try:
                metrics.summary_modes.append(SummaryMode(summary_metadata["mode"]))
            except ValueError:
                pass
        extraction = data.get("extraction")
        if isinstance(extraction, dict):
            metrics.extraction_warnings.extend(str(item) for item in extraction.get("warnings", []))
    metrics.generated_outputs = list(dict.fromkeys(outputs))
    return metrics


def _record_undo_action(
    database: AuditDatabase,
    workflow_id: str,
    workspace: Workspace,
    plan: WorkflowPlan,
    execution: StepExecution,
    step_order: int,
) -> None:
    step = plan.steps[step_order]
    if execution.status != "completed" and not (
        execution.status == "conflict" and execution.result.data.get("mutation_performed")
    ):
        return
    data = execution.result.data
    moves = data.get("moves", data.get("moved", []))
    if isinstance(moves, list):
        for action_order, move in enumerate(moves):
            if not isinstance(move, dict) or "source" not in move or "destination" not in move:
                continue
            destination = workspace.safe_path(str(move["destination"]))
            database.add_undo_record(
                workflow_id, step.id, step_order, action_order, "restore_move",
                str(move["destination"]), str(move["source"]),
                file_hash(destination) if destination.is_file() else None,
            )
    created_files = data.get("created_files", [])
    if isinstance(created_files, list):
        for action_order, relative in enumerate(created_files):
            path = workspace.safe_path(str(relative))
            if not path.is_file():
                continue
            database.add_undo_record(
                workflow_id, step.id, step_order, action_order, "trash_created_file",
                str(relative), None, file_hash(path),
            )
    created_folders = data.get("created_folders", [])
    if isinstance(created_folders, list):
        for folder_order, relative in enumerate(created_folders):
            database.add_undo_record(
                workflow_id, step.id, step_order, -1 - folder_order, "remove_empty_folder",
                str(relative), None, None,
            )


def _safe_tool_failure(exc: Exception) -> ToolResult:
    if isinstance(exc, AppError):
        return ToolResult(
            ok=False, message=exc.user_message, error_code=exc.code,
            recoverable=exc.recoverable, retryable=exc.retryable,
            data={"conflict": exc.details} if exc.category == "precondition" else {},
        )
    if isinstance(exc, FileNotFoundError):
        code = ErrorCode.FILE_NOT_FOUND
    elif isinstance(exc, PermissionError):
        code = ErrorCode.FILE_LOCKED
    elif isinstance(exc, FileExistsError):
        code = ErrorCode.DESTINATION_EXISTS
    elif isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        code = ErrorCode.INSUFFICIENT_DISK_SPACE
    else:
        code = ErrorCode.INTERNAL_ERROR
    return ToolResult(ok=False, message=SAFE_MESSAGES[code], error_code=code)


def execute_workflow(
    plan: WorkflowPlan,
    workspace: Workspace,
    registry: ToolRegistry,
    database: AuditDatabase | None,
    dry_run: bool,
    confirmed_step_ids: list[str],
    instruction: str = "",
    template_id: str | None = None,
    workflow_id: str | None = None,
    idempotency_key: str | None = None,
) -> ExecutionReport:
    validation = validate_plan(plan, workspace, registry, require_preconditions=True)
    if not validation.safe:
        raise ExecutionError("; ".join(issue.message for issue in validation.issues))
    if not plan_hash_matches(plan) or plan.workspace_identity != workspace_identity(workspace):
        raise ExecutionError("The plan integrity or workspace identity check failed. Refresh the plan before execution.")

    workflow_id = workflow_id or str(uuid4())
    workflow_started = datetime.now(timezone.utc)
    if database:
        database.create_workflow(workflow_id, str(workspace.root), plan, instruction, dry_run, template_id, idempotency_key)

    confirmed = set(confirmed_step_ids)
    executed: list[StepExecution] = []
    status_by_id: dict[str, str] = {}
    interrupted = False
    for step_order, step in enumerate(plan.steps):
        started = datetime.now(timezone.utc)
        try:
            failed_dependencies = [dependency for dependency in step.dependencies if status_by_id.get(dependency) != "completed"]
            if failed_dependencies:
                result = ToolResult(ok=True, message=f"Skipped because dependencies did not complete: {', '.join(failed_dependencies)}", skipped=True)
                status = "skipped"
            elif step.requires_confirmation and not dry_run and step.id not in confirmed:
                result = ToolResult(ok=True, message="Skipped because confirmation was not provided", skipped=True)
                status = "skipped"
            else:
                spec = registry.get(step.tool)
                normalized_arguments = spec.argument_model.model_validate(step.arguments).model_dump(exclude_none=True) if spec.argument_model else step.arguments
                verify_step_preconditions(workspace, step, dry_run=dry_run)
                operations = approved_operations(step)
                if operations:
                    normalized_arguments["_approved_operations"] = operations
                approved_inputs = [
                    item.state.relative_path for item in step.preconditions
                    if item.role == "input" and item.state.entry_type == "file"
                ]
                if approved_inputs:
                    normalized_arguments["_approved_inputs"] = approved_inputs
                    normalized_arguments["_approved_input_states"] = [
                        {
                            "path": item.state.relative_path,
                            "sha256": item.state.sha256,
                            "size_bytes": item.state.size_bytes,
                        }
                        for item in step.preconditions
                        if item.role == "input" and item.state.entry_type == "file"
                    ]
                destination_state = next(
                    (item.state for item in step.preconditions if item.role == "destination"),
                    None,
                )
                if destination_state is not None:
                    normalized_arguments["_destination_expected_exists"] = destination_state.expected_exists
                source_state = next(
                    (item.state for item in step.preconditions if item.role in {"source", "input"} and item.verify_content),
                    None,
                )
                if source_state and source_state.sha256:
                    normalized_arguments["_expected_source_sha256"] = source_state.sha256
                result = spec.handler(workspace, normalized_arguments, dry_run)
                status = "completed" if result.ok and not result.skipped else "skipped"
                if not result.ok:
                    status = "conflict" if result.error_code in {
                        ErrorCode.SOURCE_STATE_CHANGED,
                        ErrorCode.SOURCE_HASH_MISMATCH,
                        ErrorCode.SOURCE_SIZE_MISMATCH,
                        ErrorCode.SOURCE_TYPE_CHANGED,
                        ErrorCode.SOURCE_MISSING,
                        ErrorCode.SOURCE_BECAME_SYMLINK,
                        ErrorCode.DESTINATION_STATE_CHANGED,
                        ErrorCode.DESTINATION_NOW_EXISTS,
                        ErrorCode.DESTINATION_BECAME_SYMLINK,
                        ErrorCode.PRECONDITION_VALIDATION_FAILED,
                    } else "failed"
                    if status == "conflict":
                        conflict = result.data.setdefault("conflict", {})
                        conflict.update({
                            "workflow_id": workflow_id,
                            "step_id": step.id,
                            "tool_name": step.tool.value,
                            "mutation_performed": bool(result.data.get("mutation_performed")),
                        })
        except Exception as exc:
            result = _safe_tool_failure(exc)
            status = "conflict" if result.error_code in {
                ErrorCode.SOURCE_STATE_CHANGED,
                ErrorCode.SOURCE_HASH_MISMATCH,
                ErrorCode.SOURCE_SIZE_MISMATCH,
                ErrorCode.SOURCE_TYPE_CHANGED,
                ErrorCode.SOURCE_MISSING,
                ErrorCode.SOURCE_BECAME_SYMLINK,
                ErrorCode.DESTINATION_STATE_CHANGED,
                ErrorCode.DESTINATION_NOW_EXISTS,
                ErrorCode.DESTINATION_BECAME_SYMLINK,
                ErrorCode.PRECONDITION_VALIDATION_FAILED,
            } else "failed"
            if status == "conflict":
                conflict = result.data.setdefault("conflict", {})
                conflict.update({
                    "workflow_id": workflow_id,
                    "step_id": step.id,
                    "tool_name": step.tool.value,
                    "mutation_performed": False,
                })
        finished = datetime.now(timezone.utc)
        step_execution = StepExecution(
            step_id=step.id,
            tool=step.tool,
            status=status,  # type: ignore[arg-type]
            started_at=started,
            finished_at=finished,
            duration_ms=max(0, int((finished - started).total_seconds() * 1000)),
            description=step.description,
            result=result,
        )
        executed.append(step_execution)
        status_by_id[step.id] = status
        if database:
            try:
                if not dry_run and step.tool.value != "generate_report":
                    _record_undo_action(database, workflow_id, workspace, plan, step_execution, step_order)
                database.log_step(
                    workflow_id, step.id, step.tool.value, status, step.arguments, result.model_dump(mode="json"),
                    step.description, started, finished, result.attempt_count,
                )
            except Exception:
                interrupted = True
                break

    if interrupted and len(executed) < len(plan.steps):
        for step in plan.steps[len(executed):]:
            now = datetime.now(timezone.utc)
            executed.append(StepExecution(
                step_id=step.id, tool=step.tool, status="cancelled", started_at=now, finished_at=now,
                description=step.description,
                result=ToolResult(ok=False, message="Cancelled after an audit database failure.", error_code=ErrorCode.DATABASE_WRITE_FAILED),
            ))

    if database and not dry_run:
        for step_order, execution in enumerate(executed):
            if execution.tool.value != "generate_report":
                try:
                    _record_undo_action(database, workflow_id, workspace, plan, execution, step_order)
                except Exception:
                    interrupted = True

    workflow_finished = datetime.now(timezone.utc)
    duration_ms = max(0, int((workflow_finished - workflow_started).total_seconds() * 1000))
    metrics = _metrics(executed, duration_ms)
    markdown = build_markdown_report(plan, executed, dry_run, metrics)
    if not dry_run:
        for step, execution in zip(plan.steps, executed, strict=True):
            if step.tool.value == "generate_report" and execution.status == "completed":
                output = workspace.safe_path(execution.result.data.get("output", step.arguments.get("output", "completion_report.md")))
                try:
                    placeholder_hash = execution.result.data.get("placeholder_sha256")
                    if output.is_symlink() or not output.is_file() or not placeholder_hash or file_hash(output) != placeholder_hash:
                        raise AppError(
                            ErrorCode.DESTINATION_STATE_CHANGED,
                            category="precondition",
                            details={"relative_path": workspace.relative(output), "reason": "report_placeholder_changed"},
                            recoverable=True,
                        )
                    atomic_replace_text(output, markdown)
                    execution.result.data["created_files"] = [workspace.relative(output)]
                    if database:
                        _record_undo_action(database, workflow_id, workspace, plan, execution, plan.steps.index(step))
                except Exception as exc:
                    execution.status = "conflict" if isinstance(exc, AppError) else "failed"
                    execution.result = _safe_tool_failure(exc)
                    if execution.status == "conflict":
                        conflict = execution.result.data.setdefault("conflict", {})
                        conflict.update({
                            "workflow_id": workflow_id,
                            "step_id": step.id,
                            "tool_name": step.tool.value,
                            "mutation_performed": False,
                        })

    workflow_finished = datetime.now(timezone.utc)
    duration_ms = max(0, int((workflow_finished - workflow_started).total_seconds() * 1000))
    # Report finalization can change a previously successful report step into a
    # failure. Recompute all aggregates so the API never returns stale counts.
    metrics = _metrics(executed, duration_ms)
    markdown = build_markdown_report(plan, executed, dry_run, metrics)
    failed_count = sum(step.status == "failed" for step in executed)
    conflict_count = sum(step.status == "conflict" for step in executed)
    completed_count = sum(step.status == "completed" for step in executed)
    partial_mutation = any(
        step.status == "conflict" and step.result.data.get("mutation_performed")
        for step in executed
    )
    skipped_count = sum(step.status in {"skipped", "cancelled"} for step in executed)
    if dry_run:
        status = "dry_run"
    elif interrupted:
        status = "interrupted"
    elif (failed_count or conflict_count) and (completed_count or partial_mutation):
        status = "partially_completed"
    elif failed_count or conflict_count:
        status = "failed"
    elif skipped_count:
        status = "completed_with_warnings"
    else:
        status = "completed"
    report = ExecutionReport(
        workflow_id=workflow_id,
        goal=plan.goal,
        dry_run=dry_run,
        completed=completed_count,
        skipped=skipped_count,
        failed=failed_count,
        conflicts=conflict_count,
        steps=executed,
        markdown_report=markdown,
        metrics=metrics,
        started_at=workflow_started,
        finished_at=workflow_finished,
        status=status,
    )
    if database:
        try:
            database.save_report(report)
        except Exception:
            database.mark_terminal(workflow_id, "interrupted", {"code": ErrorCode.DATABASE_WRITE_FAILED.value})
            raise
    return report
