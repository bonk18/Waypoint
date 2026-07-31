from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest
from pypdf import PdfReader

from app.core.workspace import Workspace
from app.services.planner import template_plan
from app.services.executor import execute_workflow
from app.tools.file_tools import build_registry
from scripts.demo_scenarios import run_scenario
from scripts.demo_verification import verify_workspace
from scripts.demo_workspace import (
    DUPLICATE_GROUPS,
    MANIFEST_NAME,
    generate_workspace,
    load_manifest,
    reset_workspace,
    sha256,
)
from backend.tests.helpers import enriched_plan


def demo_path(tmp_path: Path) -> Path:
    return tmp_path / "demo_workspace"


def file_hashes(root: Path) -> dict[str, str]:
    return {
        entry["path"]: entry["sha256"]
        for entry in load_manifest(root)["entries"]
        if entry["entry_type"] == "file"
    }


def test_generation_is_deterministic_and_pdfs_are_extractable(tmp_path: Path) -> None:
    first = generate_workspace(tmp_path / "first")
    second = generate_workspace(tmp_path / "second")
    assert file_hashes(first) == file_hashes(second)
    assert (first / MANIFEST_NAME).read_bytes() == (second / MANIFEST_NAME).read_bytes()

    text = "".join(page.extract_text() or "" for page in PdfReader(first / "paper_largest.pdf").pages)
    assert {"Abstract", "Methods", "Results", "Limitations"} <= set(text.split())


def test_duplicate_groups_have_stable_matching_hashes(tmp_path: Path) -> None:
    root = generate_workspace(tmp_path / "fixtures")
    for paths in DUPLICATE_GROUPS.values():
        hashes = {sha256(root / relative) for relative in paths}
        assert len(hashes) == 1


def test_manifest_uses_only_relative_paths(tmp_path: Path) -> None:
    root = generate_workspace(tmp_path / "fixtures")
    manifest = load_manifest(root)
    for entry in manifest["entries"]:
        assert not Path(entry["path"]).is_absolute()
        assert ".." not in Path(entry["path"]).parts


def test_reset_is_guarded_and_idempotent(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="must be named"):
        reset_workspace(tmp_path / "user-files")
    unsafe = demo_path(tmp_path)
    unsafe.mkdir()
    (unsafe / "personal.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="marker"):
        reset_workspace(unsafe)
    assert (unsafe / "personal.txt").read_text(encoding="utf-8") == "keep"


def test_generator_refuses_nonempty_unmarked_directory(tmp_path: Path) -> None:
    target = tmp_path / "existing"
    target.mkdir()
    (target / "personal.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(ValueError, match="unmarked"):
        generate_workspace(target)
    assert (target / "personal.txt").read_text(encoding="utf-8") == "keep"


def test_reset_recreates_identical_workspace(tmp_path: Path) -> None:
    root = demo_path(tmp_path)
    generate_workspace(root)
    expected = json.dumps(load_manifest(root), sort_keys=True)
    (root / "notes.txt").write_text("changed", encoding="utf-8")
    reset_workspace(root)
    assert json.dumps(load_manifest(root), sort_keys=True) == expected
    reset_workspace(root)
    assert json.dumps(load_manifest(root), sort_keys=True) == expected
    assert verify_workspace(root).success


def test_verifier_detects_changed_content(tmp_path: Path) -> None:
    root = generate_workspace(demo_path(tmp_path))
    (root / "notes.txt").write_text("changed", encoding="utf-8")
    result = verify_workspace(root)
    assert not result.success
    assert "notes.txt" in result.changed_hashes
    assert "notes.txt" in result.changed_sizes


@pytest.mark.parametrize(
    "scenario",
    ["clean-downloads", "research-paper-organizer", "invoice-organizer"],
)
def test_scenario_executes_and_fully_restores(tmp_path: Path, scenario: str) -> None:
    result = run_scenario(scenario, demo_path(tmp_path))  # type: ignore[arg-type]
    assert result.post_execution.success
    assert result.undo.status == "fully_undone"
    assert result.post_undo.undo_fully_restored
    assert not result.post_undo.unexpected_paths
    assert result.success


def test_research_plan_selects_largest_pdf(tmp_path: Path) -> None:
    root = generate_workspace(demo_path(tmp_path))
    plan = template_plan("research-paper-organizer", "organize papers", Workspace.from_path(root))
    summary = next(step for step in plan.steps if step.id == "step_summary")
    assert summary.arguments["source"] == "paper_largest.pdf"
    assert (root / "paper_largest.pdf").stat().st_size > (root / "paper_alpha.pdf").stat().st_size


def test_invoice_plan_reports_uncertain_candidate_without_moving_it(tmp_path: Path) -> None:
    root = generate_workspace(demo_path(tmp_path))
    plan = template_plan("invoice-organizer", "organize invoices", Workspace.from_path(root))
    moved_sources = {
        step.arguments["source"] for step in plan.steps if step.tool.value == "move_file"
    }
    assert "untouched/statement_maybe.txt" not in moved_sources
    assert any("untouched/statement_maybe.txt" in warning for warning in plan.warnings)


def test_scenario_never_changes_paths_outside_workspace(tmp_path: Path) -> None:
    sentinel = tmp_path / "sentinel.txt"
    sentinel.write_text("outside", encoding="utf-8")
    result = run_scenario("clean-downloads", demo_path(tmp_path))
    assert result.success
    assert sentinel.read_text(encoding="utf-8") == "outside"


def test_archive_scenario_excludes_temporary_build_and_trash_paths(tmp_path: Path) -> None:
    root = generate_workspace(demo_path(tmp_path))
    workspace = Workspace.from_path(root)
    plan = template_plan("archive-project", "archive this project", workspace)
    plan = enriched_plan(plan, root)
    report = execute_workflow(plan, workspace, build_registry(), None, False, [])
    assert report.failed == 0
    with zipfile.ZipFile(root / "project_archive.zip") as archive:
        names = archive.namelist()
    excluded = {"Trash", "temp", "build", "dist", "__pycache__"}
    assert all(not excluded.intersection(Path(name).parts) for name in names)
