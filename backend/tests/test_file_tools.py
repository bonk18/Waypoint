from pathlib import Path

from app.core.workspace import Workspace
from app.tools.file_tools import build_registry
from app.models.schemas import ToolName
from app.models.schemas import WorkflowPlan, WorkflowStep
from app.services.executor import execute_workflow
from backend.tests.helpers import enriched_plan


def test_sort_by_extension_moves_files(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("alpha", encoding="utf-8")
    (tmp_path / "b.pdf").write_text("beta", encoding="utf-8")
    workspace = Workspace.from_path(tmp_path)
    registry = build_registry()

    plan = enriched_plan(WorkflowPlan(goal="Sort", steps=[
        WorkflowStep(id="sort", tool=ToolName.SORT_BY_EXTENSION, arguments={"path": "."}, description="Sort", requires_confirmation=True, destructive=True),
    ]), tmp_path, registry)
    result = execute_workflow(plan, workspace, registry, None, False, ["sort"]).steps[0].result

    assert result.ok
    assert (tmp_path / "txt" / "a.txt").exists()
    assert (tmp_path / "pdf" / "b.pdf").exists()


def test_duplicates_move_to_trash(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("same", encoding="utf-8")
    (tmp_path / "b.txt").write_text("same", encoding="utf-8")
    workspace = Workspace.from_path(tmp_path)
    registry = build_registry()

    plan = enriched_plan(WorkflowPlan(goal="Duplicates", steps=[
        WorkflowStep(id="duplicates", tool=ToolName.MOVE_DUPLICATES_TO_TRASH, arguments={"path": "."}, description="Move duplicates", requires_confirmation=True, destructive=True),
    ]), tmp_path, registry)
    result = execute_workflow(plan, workspace, registry, None, False, ["duplicates"]).steps[0].result

    assert result.ok
    assert len(list((tmp_path / "Trash").glob("*.txt"))) == 1
    assert len(list(tmp_path.glob("*.txt"))) == 1
