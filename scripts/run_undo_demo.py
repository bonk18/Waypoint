from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.workspace import Workspace
from app.services.database import AuditDatabase
from app.services.executor import execute_workflow
from app.services.planner import mock_plan
from app.services.preconditions import enrich_plan
from app.services.undo import preview_undo, undo_workflow
from app.tools.file_tools import build_registry


def snapshot(root: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for path in root.rglob("*"):
        relative = path.relative_to(root)
        if path.is_file() and "Trash" not in relative.parts:
            result[str(relative)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return result


def main() -> None:
    workspace_path = Path(sys.argv[1] if len(sys.argv) > 1 else "sample_workspace").resolve()
    database_path = Path(sys.argv[2] if len(sys.argv) > 2 else "/tmp/desktop_agent_undo_demo.db").resolve()
    before = snapshot(workspace_path)
    workspace = Workspace.from_path(workspace_path)
    instruction = "Organize this folder by file type, move duplicate files into Trash, summarize the largest PDF into summary.md, and generate a report."
    plan = mock_plan(instruction, workspace)
    plan = enrich_plan(plan, workspace, build_registry())
    database = AuditDatabase(str(database_path))
    report = execute_workflow(
        plan, workspace, build_registry(), database, False,
        [step.id for step in plan.steps if step.requires_confirmation], instruction,
    )
    preview = preview_undo(database, report.workflow_id)
    result = undo_workflow(database, report.workflow_id, True)
    after = snapshot(workspace_path)
    print(f"Workflow: {report.workflow_id}")
    print(f"Undo preview: {preview.available} available, {preview.conflicts} conflicts")
    print(f"Undo result: {result.completed} completed, {result.skipped} skipped, {result.failed} failed")
    print(f"Original non-Trash files restored: {before == after}")


if __name__ == "__main__":
    main()
