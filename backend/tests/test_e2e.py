from pathlib import Path

from app.core.workspace import Workspace
from app.services.executor import execute_workflow
from app.services.planner import mock_plan
from app.tools.file_tools import build_registry
from scripts.demo_workspace import synthetic_pdf
from backend.tests.helpers import enriched_plan


def test_mock_plan_end_to_end(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text("notes", encoding="utf-8")
    (tmp_path / "copy_a.txt").write_text("duplicate", encoding="utf-8")
    (tmp_path / "copy_b.txt").write_text("duplicate", encoding="utf-8")
    (tmp_path / "manual.pdf").write_bytes(synthetic_pdf(
        "Quarterly Invoice Review",
        [("Overview", "This synthetic document discusses quarterly invoices and receipts for testing." )],
    ))
    workspace = Workspace.from_path(tmp_path)
    plan = mock_plan("Organize this folder by file type, move duplicate files into Trash, summarize the largest PDF into summary.md, and generate a report.", workspace)
    plan = enriched_plan(plan, tmp_path)

    report = execute_workflow(
        plan=plan,
        workspace=workspace,
        registry=build_registry(),
        database=None,
        dry_run=False,
        confirmed_step_ids=[step.id for step in plan.steps if step.requires_confirmation],
    )

    assert report.failed == 0
    assert (tmp_path / "summary.md").exists()
    assert (tmp_path / "completion_report.md").exists()
    assert (tmp_path / "Trash").exists()
