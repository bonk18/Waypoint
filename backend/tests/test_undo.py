from pathlib import Path

from app.core.workspace import Workspace
from app.models.schemas import ToolName, WorkflowPlan, WorkflowStep
from app.services.database import AuditDatabase
from app.services.executor import execute_workflow
from app.services.undo import preview_undo, undo_workflow
from app.tools.file_tools import build_registry
from backend.tests.helpers import enriched_plan


def run_plan(tmp_path: Path, steps: list[WorkflowStep]):
    workspace_path = tmp_path / "workspace"
    workspace_path.mkdir(exist_ok=True)
    database = AuditDatabase(str(tmp_path / "audit.db"))
    plan = WorkflowPlan(goal="Undo test", steps=steps)
    plan = enriched_plan(plan, workspace_path)
    report = execute_workflow(plan, Workspace.from_path(workspace_path), build_registry(), database, False, [step.id for step in steps], "Undo test")
    return workspace_path, database, report


def move_step(step_id: str, source: str, destination: str, tool: ToolName = ToolName.MOVE_FILE) -> WorkflowStep:
    arguments = {"source": source, "destination": destination}
    if tool == ToolName.RENAME_FILE:
        arguments = {"source": source, "new_name": destination}
    return WorkflowStep(id=step_id, tool=tool, arguments=arguments, description="Move a file", requires_confirmation=True, destructive=True)


def test_undo_record_creation_and_moved_file(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "a.txt").write_text("alpha", encoding="utf-8")
    workspace, database, report = run_plan(tmp_path, [move_step("move", "a.txt", "sorted/a.txt")])
    records = database.get_undo_records(report.workflow_id)
    assert any(record.original_path == "a.txt" for record in records)
    assert preview_undo(database, report.workflow_id).conflicts == 0

    result = undo_workflow(database, report.workflow_id, True)
    assert result.status == "fully_undone"
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "alpha"
    assert not (workspace / "sorted" / "a.txt").exists()


def test_undo_renamed_file(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "before.txt").write_text("same", encoding="utf-8")
    workspace, database, report = run_plan(tmp_path, [move_step("rename", "before.txt", "after.txt", ToolName.RENAME_FILE)])
    undo_workflow(database, report.workflow_id, True)
    assert (workspace / "before.txt").exists()
    assert not (workspace / "after.txt").exists()


def test_restore_duplicate_from_trash(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "a.txt").write_text("duplicate", encoding="utf-8")
    (workspace / "b.txt").write_text("duplicate", encoding="utf-8")
    step = WorkflowStep(id="duplicates", tool=ToolName.MOVE_DUPLICATES_TO_TRASH, arguments={"path": "."}, description="Move duplicates", requires_confirmation=True, destructive=True)
    workspace, database, report = run_plan(tmp_path, [step])
    assert (workspace / "Trash").exists()
    undo_workflow(database, report.workflow_id, True)
    assert (workspace / "a.txt").exists() and (workspace / "b.txt").exists()


def test_prevent_undo_when_file_changed(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "a.txt").write_text("alpha", encoding="utf-8")
    workspace, database, report = run_plan(tmp_path, [move_step("move", "a.txt", "moved/a.txt")])
    (workspace / "moved" / "a.txt").write_text("user edit", encoding="utf-8")
    preview = preview_undo(database, report.workflow_id)
    assert preview.actions[0].preview_status == "conflict"
    result = undo_workflow(database, report.workflow_id, True)
    assert result.skipped >= 1
    assert (workspace / "moved" / "a.txt").read_text(encoding="utf-8") == "user edit"


def test_prevent_overwrite_and_allow_partial_undo(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "a.txt").write_text("a", encoding="utf-8")
    (workspace / "b.txt").write_text("b", encoding="utf-8")
    steps = [move_step("first", "a.txt", "moved/a.txt"), move_step("second", "b.txt", "moved/b.txt")]
    workspace, database, report = run_plan(tmp_path, steps)
    (workspace / "a.txt").write_text("new user file", encoding="utf-8")
    result = undo_workflow(database, report.workflow_id, True)
    assert result.status == "partially_undone"
    assert result.completed >= 1 and result.skipped >= 1
    assert (workspace / "b.txt").exists()
    assert (workspace / "a.txt").read_text(encoding="utf-8") == "new user file"


def test_undo_order_is_reverse_execution_order_and_repeated_attempt_is_safe(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "a.txt").write_text("a", encoding="utf-8")
    (workspace / "b.txt").write_text("b", encoding="utf-8")
    workspace, database, report = run_plan(tmp_path, [move_step("first", "a.txt", "out/a.txt"), move_step("second", "b.txt", "out/b.txt")])
    preview = preview_undo(database, report.workflow_id)
    move_actions = [action.step_id for action in preview.actions if action.action_type == "restore_move"]
    assert move_actions == ["second", "first"]
    undo_workflow(database, report.workflow_id, True)
    repeated = undo_workflow(database, report.workflow_id, True)
    assert repeated.completed == 0
    assert repeated.status == "fully_undone"


def test_path_traversal_in_undo_record_is_blocked(tmp_path: Path) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    workspace, database, report = run_plan(tmp_path, [WorkflowStep(id="read", tool=ToolName.LIST_FILES, arguments={"path": "."}, description="Read")])
    database.add_undo_record(report.workflow_id, "bad", 0, 0, "trash_created_file", "../outside.txt", None, None)
    preview = preview_undo(database, report.workflow_id)
    assert preview.actions[0].preview_status == "conflict"
