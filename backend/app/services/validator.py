from __future__ import annotations

from pathlib import Path

from app.core.workspace import Workspace, WorkspaceError
from app.models.schemas import PlanningSource, ToolName, ValidationIssue, ValidationResult, WorkflowPlan
from app.tools.registry import ToolRegistry
from pydantic import ValidationError


PATH_KEYS = {"path", "source", "destination", "output"}
TEXT_OUTPUT_SUFFIXES = {".txt", ".md", ".markdown", ".csv", ".json"}
SUMMARY_SOURCE_SUFFIXES = {".pdf", ".txt", ".md", ".markdown", ".csv", ".json"}


def _validate_path(
    workspace: Workspace,
    value: str,
    *,
    syntax_only: bool,
) -> None:
    path = Path(value)
    if path.is_absolute() or any(part == ".." for part in path.parts):
        raise WorkspaceError("Path must remain relative to the workspace")
    if not syntax_only:
        workspace.safe_path(value)


def validate_plan(
    plan: WorkflowPlan,
    workspace: Workspace,
    registry: ToolRegistry,
    *,
    require_preconditions: bool = False,
) -> ValidationResult:
    issues: list[ValidationIssue] = []
    seen_ids: set[str] = set()
    for step in plan.steps:
        if step.id in seen_ids:
            issues.append(ValidationIssue(step_id=step.id, message="Duplicate step id"))
        seen_ids.add(step.id)
        if step.tool not in registry.names():
            issues.append(ValidationIssue(step_id=step.id, message=f"Unsupported tool: {step.tool}"))
            continue
        spec = registry.get(step.tool)
        if require_preconditions and spec.precondition_kind != "none" and not step.preconditions:
            issues.append(ValidationIssue(
                step_id=step.id,
                message="This legacy or modified step has no trusted expected-state data. Refresh the plan before execution.",
            ))
        if spec.argument_model:
            try:
                spec.argument_model.model_validate(step.arguments)
            except ValidationError as exc:
                for error in exc.errors(include_url=False):
                    location = ".".join(str(part) for part in error["loc"])
                    issues.append(ValidationIssue(step_id=step.id, message=f"Invalid argument {location}: {error['msg']}"))
        if spec.destructive and not step.requires_confirmation:
            issues.append(ValidationIssue(step_id=step.id, message="Mutating tool must require confirmation"))
        if spec.destructive and not step.destructive:
            issues.append(ValidationIssue(step_id=step.id, message="Mutating tool must be marked destructive"))
        if spec.destructive and step.risk_level == "low" and plan.planning_source in {
            PlanningSource.OLLAMA,
            PlanningSource.OPENAI,
        }:
            issues.append(ValidationIssue(step_id=step.id, message="Mutating tool cannot use low risk level"))
        for dependency in step.dependencies:
            if dependency == step.id or dependency not in seen_ids:
                issues.append(ValidationIssue(step_id=step.id, message=f"Dependency must reference an earlier step: {dependency}"))
        for key, value in step.arguments.items():
            if key in PATH_KEYS and isinstance(value, str):
                try:
                    _validate_path(workspace, value, syntax_only=require_preconditions)
                except WorkspaceError as exc:
                    issues.append(ValidationIssue(step_id=step.id, message=str(exc)))
            if key == "sources" and isinstance(value, list):
                for item in value:
                    if isinstance(item, str):
                        try:
                            _validate_path(workspace, item, syntax_only=require_preconditions)
                        except WorkspaceError as exc:
                            issues.append(ValidationIssue(step_id=step.id, message=str(exc)))
        if step.tool == ToolName.WRITE_TEXT_FILE:
            suffix = Path(str(step.arguments.get("path", ""))).suffix.casefold()
            if suffix not in TEXT_OUTPUT_SUFFIXES:
                issues.append(ValidationIssue(step_id=step.id, message="write_text_file output must be TXT, Markdown, CSV, or JSON"))
        if step.tool == ToolName.EXTRACT_PDF_TEXT:
            suffix = Path(str(step.arguments.get("path", ""))).suffix.casefold()
            if suffix != ".pdf":
                issues.append(ValidationIssue(step_id=step.id, message="extract_pdf_text source must be a PDF file"))
        if step.tool == ToolName.SUMMARIZE_DOCUMENT:
            source_suffix = Path(str(step.arguments.get("source", ""))).suffix.casefold()
            output_suffix = Path(str(step.arguments.get("output", ""))).suffix.casefold()
            if source_suffix not in SUMMARY_SOURCE_SUFFIXES:
                issues.append(ValidationIssue(step_id=step.id, message="summarize_document source must be PDF, TXT, Markdown, CSV, or JSON"))
            if output_suffix not in {".md", ".markdown", ".txt"}:
                issues.append(ValidationIssue(step_id=step.id, message="summarize_document output must be Markdown or TXT"))
        for precondition in step.preconditions:
            try:
                _validate_path(
                    workspace,
                    precondition.state.relative_path,
                    syntax_only=require_preconditions,
                )
            except WorkspaceError as exc:
                issues.append(ValidationIssue(step_id=step.id, message=f"Invalid precondition path: {exc}"))
    if require_preconditions:
        if not plan.plan_id or plan.revision < 1 or not plan.integrity_hash or not plan.workspace_identity:
            issues.append(ValidationIssue(step_id="plan", message="Plan approval metadata is missing. Refresh the plan before execution."))
    return ValidationResult(safe=not issues, issues=issues)
