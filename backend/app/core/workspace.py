from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


class WorkspaceError(ValueError):
    """Raised when a path would escape the selected workspace."""


@dataclass(frozen=True)
class Workspace:
    root: Path
    trash_name: str = "Trash"

    @classmethod
    def from_path(cls, root: str | Path, trash_name: str = "Trash") -> "Workspace":
        resolved = Path(root).expanduser().resolve()
        if not resolved.exists():
            raise WorkspaceError(f"Workspace does not exist: {resolved}")
        if not resolved.is_dir():
            raise WorkspaceError(f"Workspace is not a directory: {resolved}")
        if not os.access(resolved, os.R_OK | os.X_OK):
            raise WorkspaceError("Workspace is not readable")
        if not os.access(resolved, os.W_OK):
            raise WorkspaceError("Workspace is not writable")
        return cls(root=resolved, trash_name=trash_name)

    @property
    def trash_dir(self) -> Path:
        return self.safe_path(self.trash_name)

    def safe_path(self, relative_path: str | Path) -> Path:
        candidate = Path(relative_path)
        if candidate.is_absolute():
            raise WorkspaceError("Absolute paths are not allowed inside workflow steps")
        if any(part == ".." for part in candidate.parts):
            raise WorkspaceError("Directory traversal is not allowed")
        resolved = (self.root / candidate).resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise WorkspaceError(f"Path escapes workspace: {relative_path}")
        return resolved

    def relative(self, path: str | Path) -> str:
        resolved = Path(path).resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise WorkspaceError(f"Path escapes workspace: {path}")
        return str(resolved.relative_to(self.root))
