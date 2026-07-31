from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from scripts.demo_workspace import MANIFEST_NAME, load_manifest, sha256


VerificationMode = Literal["fresh", "post-execution", "post-undo"]


@dataclass
class VerificationResult:
    mode: VerificationMode
    success: bool
    restored_paths: list[str] = field(default_factory=list)
    missing_paths: list[str] = field(default_factory=list)
    unexpected_paths: list[str] = field(default_factory=list)
    changed_hashes: list[str] = field(default_factory=list)
    changed_sizes: list[str] = field(default_factory=list)
    trash_artifacts: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    non_trash_matches_original: bool = False
    undo_fully_restored: bool = False


def _current_paths(root: Path) -> set[str]:
    return {
        path.relative_to(root).as_posix()
        for path in root.rglob("*")
        if path.relative_to(root).as_posix() != MANIFEST_NAME
    }


def _compare_initial(root: Path) -> VerificationResult:
    manifest = load_manifest(root)
    expected = {entry["path"]: entry for entry in manifest["entries"]}
    current = _current_paths(root)
    expected_paths = set(expected)
    result = VerificationResult(mode="fresh", success=False)
    result.missing_paths = sorted(expected_paths - current)
    result.unexpected_paths = sorted(current - expected_paths)
    result.trash_artifacts = sorted(path for path in current if path == "Trash" or path.startswith("Trash/"))

    for relative in sorted(expected_paths & current):
        entry = expected[relative]
        path = root / relative
        expected_type = entry["entry_type"]
        if (expected_type == "file") != path.is_file() or (expected_type == "directory") != path.is_dir():
            result.errors.append(f"Entry type changed: {relative}")
            continue
        if path.is_file():
            if path.stat().st_size != entry["size"]:
                result.changed_sizes.append(relative)
            if sha256(path) != entry["sha256"]:
                result.changed_hashes.append(relative)
            if relative not in result.changed_hashes and relative not in result.changed_sizes:
                result.restored_paths.append(relative)

    non_trash_missing = [path for path in result.missing_paths if not path.startswith("Trash/") and path != "Trash"]
    non_trash_unexpected = [path for path in result.unexpected_paths if not path.startswith("Trash/") and path != "Trash"]
    non_trash_changed = [
        path for path in [*result.changed_hashes, *result.changed_sizes]
        if not path.startswith("Trash/")
    ]
    result.non_trash_matches_original = not (
        non_trash_missing or non_trash_unexpected or non_trash_changed or result.errors
    )
    result.success = not (
        result.missing_paths
        or result.unexpected_paths
        or result.changed_hashes
        or result.changed_sizes
        or result.errors
    )
    return result


def verify_workspace(
    root: Path,
    mode: VerificationMode = "fresh",
    scenario: str | None = None,
) -> VerificationResult:
    root = root.resolve()
    result = _compare_initial(root)
    result.mode = mode
    if mode == "fresh":
        return result

    if mode == "post-undo":
        # Undo moves generated outputs into Trash by design, so only original
        # non-Trash entries must match exactly.
        result.unexpected_paths = [
            path for path in result.unexpected_paths
            if path != "Trash/Undo" and not path.startswith("Trash/Undo/")
        ]
        result.undo_fully_restored = result.non_trash_matches_original
        original_trash_failures = [
            path for path in [*result.missing_paths, *result.changed_hashes, *result.changed_sizes]
            if path.startswith("Trash/")
        ]
        result.success = result.undo_fully_restored and not original_trash_failures and not result.errors
        return result

    result.errors = []
    if not scenario:
        result.errors.append("A scenario is required for post-execution verification.")
    elif scenario == "clean-downloads":
        if not (root / "report.md").is_file():
            result.errors.append("report.md was not generated.")
        moved_duplicates = [path for path in (root / "Trash").glob("*") if path.name != "preexisting_trash.txt"]
        if len(moved_duplicates) != 3:
            result.errors.append(f"Expected 3 duplicate files in Trash, found {len(moved_duplicates)}.")
        if any(path.is_file() for path in root.iterdir() if path.name != "report.md" and not path.name.startswith(".")):
            result.errors.append("Loose root files remain after extension sorting.")
    elif scenario == "research-paper-organizer":
        summary = root / "summary.md"
        report = root / "report.md"
        if not summary.is_file() or "paper_largest.pdf" not in summary.read_text(encoding="utf-8"):
            result.errors.append("summary.md does not summarize the deterministic largest PDF.")
        if not report.is_file():
            result.errors.append("report.md was not generated.")
        if not (root / "pdf" / "paper_largest.pdf").is_file():
            result.errors.append("The largest paper was not organized into the pdf folder.")
    elif scenario == "invoice-organizer":
        expected = {
            "Invoices/invoice_july.pdf",
            "Invoices/invoice_july_copy.pdf",
            "Invoices/invoice_august.txt",
        }
        missing = sorted(path for path in expected if not (root / path).is_file())
        if missing:
            result.errors.append(f"Expected invoice outputs are missing: {', '.join(missing)}")
        uncertain = root / "untouched" / "statement_maybe.txt"
        if not uncertain.is_file():
            result.errors.append("The uncertain invoice candidate was not left untouched.")
        report = root / "report.md"
        if not report.is_file() or "statement_maybe.txt" not in report.read_text(encoding="utf-8"):
            result.errors.append("The report does not list the uncertain invoice candidate.")
    else:
        result.errors.append(f"Unknown demo scenario: {scenario}")

    manifest = load_manifest(root)
    for entry in manifest["entries"]:
        if not entry["remain_untouched"] or entry["path"].startswith("Trash/"):
            continue
        path = root / entry["path"]
        if not path.is_file() or sha256(path) != entry.get("sha256"):
            result.errors.append(f"Untouched fixture changed: {entry['path']}")
    result.success = not result.errors
    return result


def format_verification(result: VerificationResult) -> str:
    lines = [
        f"Mode: {result.mode}",
        f"Result: {'PASS' if result.success else 'FAIL'}",
        f"Restored files: {len(result.restored_paths)}",
        f"Missing paths: {len(result.missing_paths)}",
        f"Unexpected paths: {len(result.unexpected_paths)}",
        f"Changed hashes: {len(result.changed_hashes)}",
        f"Changed sizes: {len(result.changed_sizes)}",
        f"Trash artifacts: {len(result.trash_artifacts)}",
        f"Non-Trash matches original: {result.non_trash_matches_original}",
        f"Undo fully restored: {result.undo_fully_restored}",
    ]
    details = (
        ("Restored", result.restored_paths),
        ("Missing", result.missing_paths),
        ("Unexpected", result.unexpected_paths),
        ("Hash changes", result.changed_hashes),
        ("Size changes", result.changed_sizes),
        ("Trash", result.trash_artifacts),
    )
    for label, paths in details:
        if paths:
            lines.append(f"{label}: {', '.join(paths)}")
    for error in result.errors:
        lines.append(f"ERROR: {error}")
    return "\n".join(lines)
