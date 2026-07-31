from pathlib import Path

from app.core.workspace import Workspace
from app.models.schemas import StepExecution, ToolName, ToolResult, WorkflowPlan, WorkflowStep
from app.services.database import AuditDatabase
from app.services.executor import execute_workflow
from app.tools.file_tools import build_registry
from backend.tests.helpers import enriched_plan


def test_workflow_history_and_step_status_serialization(tmp_path: Path) -> None:
    workspace_path = tmp_path / "workspace"
    workspace_path.mkdir()
    database = AuditDatabase(str(tmp_path / "history.db"))
    plan = WorkflowPlan(goal="Create a note", steps=[WorkflowStep(id="write", tool=ToolName.WRITE_TEXT_FILE, arguments={"path": "note.md", "content": "hello"}, description="Create a note")])
    plan = enriched_plan(plan, workspace_path)
    report = execute_workflow(plan, Workspace.from_path(workspace_path), build_registry(), database, False, [], "Create a note")

    history = database.list_history()
    detail = database.get_detail(report.workflow_id)
    assert len(history) == 1
    assert history[0].instruction == "Create a note"
    assert history[0].completed == 1
    assert detail is not None
    serialized = detail.report.steps[0].model_dump(mode="json")  # type: ignore[union-attr]
    assert serialized["status"] == "completed"
    assert "duration_ms" in serialized
