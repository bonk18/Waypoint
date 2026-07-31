from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.core.workspace import Workspace
from app.services.executor import execute_workflow
from app.services.planner import mock_plan
from app.services.preconditions import enrich_plan
from app.tools.file_tools import build_registry


def main() -> None:
    workspace_path = Path(sys.argv[1] if len(sys.argv) > 1 else "sample_workspace").resolve()
    workspace = Workspace.from_path(workspace_path)
    instruction = "Organize this folder by file type, move duplicate files into Trash, summarize the largest PDF into summary.md, and generate a report."
    plan = mock_plan(instruction, workspace)
    plan = enrich_plan(plan, workspace, build_registry())
    report = execute_workflow(
        plan,
        workspace,
        build_registry(),
        database=None,
        dry_run=False,
        confirmed_step_ids=[step.id for step in plan.steps if step.requires_confirmation],
    )
    print(report.markdown_report)


if __name__ == "__main__":
    main()
