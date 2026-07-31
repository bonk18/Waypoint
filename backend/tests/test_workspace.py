from pathlib import Path

import pytest

from app.core.workspace import Workspace, WorkspaceError


def test_workspace_rejects_directory_traversal(tmp_path: Path) -> None:
    workspace = Workspace.from_path(tmp_path)
    with pytest.raises(WorkspaceError):
        workspace.safe_path("../outside.txt")


def test_workspace_rejects_absolute_paths(tmp_path: Path) -> None:
    workspace = Workspace.from_path(tmp_path)
    with pytest.raises(WorkspaceError):
        workspace.safe_path("/etc/passwd")


def test_workspace_allows_relative_paths(tmp_path: Path) -> None:
    workspace = Workspace.from_path(tmp_path)
    assert workspace.safe_path("docs/report.md") == tmp_path / "docs" / "report.md"

