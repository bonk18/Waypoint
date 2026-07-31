from __future__ import annotations

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from app.core.workspace import Workspace
from app.models.schemas import ExecutionReport, UndoResult, WorkflowPlan
from app.services.database import AuditDatabase
from app.services.executor import execute_workflow
from app.services.planner import template_plan
from app.services.preconditions import enrich_plan
from app.services.undo import preview_undo, undo_workflow
from app.tools.file_tools import build_registry
from scripts.demo_verification import VerificationResult, verify_workspace
from scripts.demo_workspace import reset_workspace


ScenarioName = Literal["clean-downloads", "research-paper-organizer", "invoice-organizer"]

SCENARIO_INSTRUCTIONS: dict[ScenarioName, str] = {
    "clean-downloads": "Organize this folder by file type, move duplicate files into Trash, and generate a completion report.",
    "research-paper-organizer": "Organize PDF research papers, identify the largest PDF, summarize it into summary.md, and create a report.",
    "invoice-organizer": "Find likely invoice documents, move them into an Invoices folder, and generate a report.",
}


@dataclass
class ScenarioResult:
    scenario: ScenarioName
    dry_run: ExecutionReport
    execution: ExecutionReport
    post_execution: VerificationResult
    undo: UndoResult
    post_undo: VerificationResult

    @property
    def success(self) -> bool:
        return (
            self.dry_run.failed == 0
            and self.execution.failed == 0
            and self.post_execution.success
            and self.undo.failed == 0
            and self.post_undo.success
        )


def _build_plan(scenario: ScenarioName, workspace: Workspace) -> WorkflowPlan:
    instruction = SCENARIO_INSTRUCTIONS[scenario]
    return template_plan(scenario, instruction, workspace)


def run_scenario(
    scenario: ScenarioName,
    workspace_path: Path,
    database_path: Path | None = None,
) -> ScenarioResult:
    reset_workspace(workspace_path)
    workspace = Workspace.from_path(workspace_path)
    plan = _build_plan(scenario, workspace)
    registry = build_registry()
    plan = enrich_plan(plan, workspace, registry)
    confirmations = [step.id for step in plan.steps if step.requires_confirmation]
    instruction = SCENARIO_INSTRUCTIONS[scenario]

    dry_run = execute_workflow(
        plan, workspace, registry, None, True, confirmations, instruction, scenario,
    )
    if dry_run.failed:
        raise RuntimeError(f"Dry run failed for {scenario}")

    temporary: tempfile.TemporaryDirectory[str] | None = None
    if database_path is None:
        temporary = tempfile.TemporaryDirectory(prefix="desktop-agent-demo-")
        database_path = Path(temporary.name) / "workflow.db"
    try:
        database = AuditDatabase(str(database_path))
        execution = execute_workflow(
            plan, workspace, registry, database, False, confirmations, instruction, scenario,
        )
        post_execution = verify_workspace(workspace_path, "post-execution", scenario)
        preview = preview_undo(database, execution.workflow_id)
        if not preview.available:
            raise RuntimeError(f"No undo actions were available for {scenario}")
        undo = undo_workflow(database, execution.workflow_id, True)
        post_undo = verify_workspace(workspace_path, "post-undo", scenario)
        return ScenarioResult(scenario, dry_run, execution, post_execution, undo, post_undo)
    finally:
        if temporary is not None:
            temporary.cleanup()
