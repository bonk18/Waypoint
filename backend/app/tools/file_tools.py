from __future__ import annotations

import csv
import hashlib
import json
import os
import shutil
import tempfile
import zipfile
import errno
from collections import defaultdict
from pathlib import Path
from typing import Any

from app.core.workspace import Workspace
from app.core.config import Settings
from app.core.errors import AppError
from app.models.schemas import ErrorCode, ToolName, ToolResult
from app.services.documents import atomic_write_text, extract_pdf, summarize_to_markdown
from app.models.tool_arguments import (
    CreateFolderArguments,
    DuplicateArguments,
    FolderArguments,
    MoveArguments,
    PathArguments,
    RenameArguments,
    ReportArguments,
    SortArguments,
    SummarizeArguments,
    WriteTextArguments,
    ZipArguments,
)
from app.tools.registry import ToolRegistry, ToolSpec


CATEGORY_EXTENSIONS = {
    "Documents": {".txt", ".md", ".pdf", ".doc", ".docx", ".csv", ".json"},
    "Images": {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"},
    "Archives": {".zip", ".tar", ".gz", ".7z"},
    "Spreadsheets": {".xls", ".xlsx", ".csv"},
}


def _unique_destination(path: Path) -> Path:
    if not path.exists():
        return path
    stem, suffix = path.stem, path.suffix
    counter = 1
    while True:
        candidate = path.with_name(f"{stem}_{counter}{suffix}")
        if not candidate.exists():
            return candidate
        counter += 1


def _iter_files(root: Path) -> list[Path]:
    return [path for path in root.rglob("*") if path.is_file()]


def _missing_directories(folder: Path, root: Path) -> list[str]:
    missing: list[Path] = []
    current = folder
    while current != root and root in current.parents and not current.exists():
        missing.append(current)
        current = current.parent
    return [str(path.relative_to(root)) for path in missing]


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _exclusive_copy(source: Path, destination: Path, expected_hash: str | None) -> None:
    source_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(source, source_flags)
    created_destination = False
    try:
        try:
            destination_handle = destination.open("xb")
            created_destination = True
        except FileExistsError as exc:
            raise AppError(
                ErrorCode.DESTINATION_NOW_EXISTS,
                category="precondition",
                details={"reason": "destination_appeared_during_copy"},
                recoverable=True,
            ) from exc
        with os.fdopen(descriptor, "rb", closefd=False) as source_handle, destination_handle:
            shutil.copyfileobj(source_handle, destination_handle)
            destination_handle.flush()
            os.fsync(destination_handle.fileno())
    except Exception:
        if created_destination:
            destination.unlink(missing_ok=True)
        raise
    finally:
        os.close(descriptor)
    if expected_hash and file_hash(destination) != expected_hash:
        destination.unlink(missing_ok=True)
        raise AppError(
            ErrorCode.SOURCE_STATE_CHANGED,
            category="precondition",
            details={"reason": "source_changed_during_copy"},
            recoverable=True,
        )


def _move_no_overwrite(source: Path, destination: Path, expected_hash: str | None) -> None:
    """Move a regular file without an overwrite-capable rename."""
    linked = False
    try:
        os.link(source, destination, follow_symlinks=False)
        linked = True
        if destination.is_symlink() or not destination.is_file():
            raise AppError(ErrorCode.SOURCE_BECAME_SYMLINK, category="precondition", recoverable=True)
        if expected_hash and file_hash(destination) != expected_hash:
            raise AppError(ErrorCode.SOURCE_STATE_CHANGED, category="precondition", recoverable=True)
        source.unlink()
    except OSError as exc:
        if linked:
            destination.unlink(missing_ok=True)
        if exc.errno == errno.EEXIST:
            raise AppError(
                ErrorCode.DESTINATION_NOW_EXISTS,
                category="precondition",
                details={"reason": "destination_appeared_during_move"},
                recoverable=True,
            ) from exc
        if exc.errno != errno.EXDEV:
            raise
        _exclusive_copy(source, destination, expected_hash)
        try:
            source.unlink()
        except Exception:
            destination.unlink(missing_ok=True)
            raise
    except Exception:
        if linked:
            destination.unlink(missing_ok=True)
        raise


def list_files(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    folder = workspace.safe_path(args.get("path", "."))
    if not folder.exists() or not folder.is_dir():
        return ToolResult(ok=False, message="The requested folder no longer exists.", error_code=ErrorCode.FILE_NOT_FOUND)
    entries = sorted(
        ({
            "path": workspace.relative(path),
            "type": "folder" if path.is_dir() else "file",
            "size": path.stat().st_size if path.is_file() else 0,
        }
        for path in folder.iterdir()
        ),
        key=lambda item: item["path"],
    )
    return ToolResult(ok=True, message=f"Found {len(entries)} entries", data={"entries": entries})


def create_folder(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    path = workspace.safe_path(args["path"])
    existed_before = path.exists()
    created_folders = _missing_directories(path, workspace.root)
    if dry_run:
        return ToolResult(ok=True, message=f"Would create folder {workspace.relative(path)}")
    path.mkdir(parents=True, exist_ok=bool(args.get("_destination_expected_exists")))
    return ToolResult(ok=True, message=f"Created folder {workspace.relative(path)}", data={"path": workspace.relative(path), "created": not existed_before, "created_folders": created_folders})


def move_file(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    source = workspace.safe_path(args["source"])
    destination = workspace.safe_path(args["destination"])
    if not source.exists() or not source.is_file():
        return ToolResult(ok=False, message="The source file no longer exists.", error_code=ErrorCode.FILE_NOT_FOUND)
    final_destination = destination
    created_folders = _missing_directories(final_destination.parent, workspace.root)
    if dry_run:
        return ToolResult(ok=True, message=f"Would move {args['source']} to {workspace.relative(final_destination)}", data={"moves": [{"source": args["source"], "destination": workspace.relative(final_destination), "bytes": source.stat().st_size}], "created_folders": created_folders})
    size = source.stat().st_size
    final_destination.parent.mkdir(parents=True, exist_ok=True)
    expected_hash = next(
        (operation.get("source_sha256") for operation in args.get("_approved_operations", []) if operation.get("source") == args["source"]),
        None,
    )
    _move_no_overwrite(source, final_destination, expected_hash)
    return ToolResult(ok=True, message=f"Moved {args['source']} to {workspace.relative(final_destination)}", data={"moves": [{"source": args["source"], "destination": workspace.relative(final_destination), "bytes": size}], "created_folders": created_folders})


def copy_file(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    source = workspace.safe_path(args["source"])
    destination = workspace.safe_path(args["destination"])
    if not source.exists() or not source.is_file():
        return ToolResult(ok=False, message="The source file no longer exists.", error_code=ErrorCode.FILE_NOT_FOUND)
    final_destination = destination
    created_folders = _missing_directories(final_destination.parent, workspace.root)
    if dry_run:
        return ToolResult(ok=True, message=f"Would copy {args['source']} to {workspace.relative(final_destination)}", data={"created_files": [workspace.relative(final_destination)], "created_folders": created_folders, "bytes": source.stat().st_size})
    final_destination.parent.mkdir(parents=True, exist_ok=True)
    expected_hash = next(
        (operation.get("input_sha256") for operation in args.get("_approved_operations", []) if operation.get("input") == args["source"]),
        args.get("_expected_source_sha256"),
    )
    _exclusive_copy(source, final_destination, expected_hash)
    shutil.copystat(source, final_destination)
    return ToolResult(ok=True, message=f"Copied {args['source']} to {workspace.relative(final_destination)}", data={"created_files": [workspace.relative(final_destination)], "created_folders": created_folders, "bytes": final_destination.stat().st_size})


def rename_file(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    source = workspace.safe_path(args["source"])
    new_name = Path(args["new_name"])
    if new_name.name != str(new_name) or new_name.is_absolute():
        return ToolResult(ok=False, message="New name must be a filename only", error=args["new_name"])
    destination = source.with_name(new_name.name)
    if not source.exists() or not source.is_file():
        return ToolResult(ok=False, message="The source file no longer exists.", error_code=ErrorCode.FILE_NOT_FOUND)
    if dry_run:
        return ToolResult(ok=True, message=f"Would rename {args['source']} to {workspace.relative(destination)}", data={"moves": [{"source": args["source"], "destination": workspace.relative(destination), "bytes": source.stat().st_size}], "renamed": 1})
    size = source.stat().st_size
    expected_hash = next(
        (operation.get("source_sha256") for operation in args.get("_approved_operations", [])),
        None,
    )
    _move_no_overwrite(source, destination, expected_hash)
    return ToolResult(ok=True, message=f"Renamed {args['source']} to {workspace.relative(destination)}", data={"moves": [{"source": args["source"], "destination": workspace.relative(destination), "bytes": size}], "renamed": 1})


def sort_by_extension(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    folder = workspace.safe_path(args.get("path", "."))
    moves: list[dict[str, Any]] = []
    created_folders: set[str] = set()
    operations = args.get("_approved_operations", [])
    for operation in operations:
        source = workspace.safe_path(operation["source"])
        destination = workspace.safe_path(operation["destination"])
        created_folders.update(_missing_directories(destination.parent, workspace.root))
        move = {"source": workspace.relative(source), "destination": workspace.relative(destination), "bytes": source.stat().st_size}
        try:
            if not dry_run:
                destination.parent.mkdir(parents=True, exist_ok=True)
                _move_no_overwrite(source, destination, operation.get("source_sha256"))
            moves.append(move)
        except AppError as exc:
            return ToolResult(
                ok=False,
                message=exc.user_message,
                error_code=exc.code,
                recoverable=exc.recoverable,
                data={"moves": moves, "created_folders": sorted(created_folders), "conflict": exc.details, "mutation_performed": bool(moves)},
            )
    return ToolResult(ok=True, message=f"{'Would sort' if dry_run else 'Sorted'} {len(moves)} files by extension", data={"moves": moves, "created_folders": sorted(created_folders, key=lambda value: value.count("/"), reverse=True)})


def sort_by_category(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    moves: list[dict[str, Any]] = []
    created_folders: set[str] = set()
    operations = args.get("_approved_operations", [])
    for operation in operations:
        source = workspace.safe_path(operation["source"])
        destination = workspace.safe_path(operation["destination"])
        created_folders.update(_missing_directories(destination.parent, workspace.root))
        move = {"source": workspace.relative(source), "destination": workspace.relative(destination), "bytes": source.stat().st_size}
        try:
            if not dry_run:
                destination.parent.mkdir(parents=True, exist_ok=True)
                _move_no_overwrite(source, destination, operation.get("source_sha256"))
            moves.append(move)
        except AppError as exc:
            return ToolResult(
                ok=False,
                message=exc.user_message,
                error_code=exc.code,
                recoverable=exc.recoverable,
                data={"moves": moves, "created_folders": sorted(created_folders), "conflict": exc.details, "mutation_performed": bool(moves)},
            )
    return ToolResult(ok=True, message=f"{'Would sort' if dry_run else 'Sorted'} {len(moves)} files by category", data={"moves": moves, "created_folders": sorted(created_folders, key=lambda value: value.count("/"), reverse=True)})


def detect_duplicates(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    by_hash: dict[str, list[str]] = defaultdict(list)
    approved_inputs = args.get("_approved_inputs", [])
    for relative in approved_inputs:
        path = workspace.safe_path(relative)
        by_hash[file_hash(path)].append(workspace.relative(path))
    duplicates = [paths for paths in by_hash.values() if len(paths) > 1]
    return ToolResult(ok=True, message=f"Found {sum(len(group) - 1 for group in duplicates)} duplicate files", data={"duplicates": duplicates})


def move_duplicates_to_trash(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    moved: list[dict[str, Any]] = []
    for operation in args.get("_approved_operations", []):
        if "source" not in operation or "destination" not in operation:
            continue
        duplicate = workspace.safe_path(operation["source"])
        destination = workspace.safe_path(operation["destination"])
        if operation.get("input_sha256") != operation.get("source_sha256"):
            raise AppError(
                ErrorCode.SOURCE_HASH_MISMATCH,
                category="precondition",
                details={"relative_path": workspace.relative(duplicate), "reason": "duplicate_relationship_changed"},
                recoverable=True,
            )
        move = {"source": workspace.relative(duplicate), "destination": workspace.relative(destination), "bytes": duplicate.stat().st_size}
        try:
            if not dry_run:
                destination.parent.mkdir(parents=True, exist_ok=True)
                _move_no_overwrite(duplicate, destination, operation.get("source_sha256"))
            moved.append(move)
        except AppError as exc:
            return ToolResult(
                ok=False,
                message=exc.user_message,
                error_code=exc.code,
                recoverable=exc.recoverable,
                data={"moved": moved, "conflict": exc.details, "mutation_performed": bool(moved)},
            )
    return ToolResult(ok=True, message=f"{'Would move' if dry_run else 'Moved'} {len(moved)} duplicates to Trash", data={"moved": moved})


def create_zip(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    output = workspace.safe_path(args["output"])
    created_folders = _missing_directories(output.parent, workspace.root)
    approved_inputs = [workspace.safe_path(path) for path in args.get("_approved_inputs", [])]
    if dry_run:
        return ToolResult(ok=True, message=f"Would create archive {workspace.relative(output)}", data={"created_files": [workspace.relative(output)], "created_folders": created_folders, "output": workspace.relative(output)})
    output.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary_name = tempfile.mkstemp(dir=output.parent, prefix=f".{output.name}.", suffix=".tmp")
    os.close(descriptor)
    temporary = Path(temporary_name)
    try:
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            for source in approved_inputs:
                archive.write(source, workspace.relative(source))
        for state in args.get("_approved_input_states", []):
            source = workspace.safe_path(state["path"])
            if source.is_symlink() or not source.is_file() or (
                state.get("sha256") and file_hash(source) != state["sha256"]
            ):
                raise AppError(
                    ErrorCode.SOURCE_STATE_CHANGED,
                    category="precondition",
                    details={"relative_path": state["path"], "reason": "archive_input_changed_during_read"},
                    recoverable=True,
                )
        os.link(temporary, output)
        temporary.unlink()
    finally:
        temporary.unlink(missing_ok=True)
    return ToolResult(ok=True, message=f"Created archive {workspace.relative(output)}", data={"created_files": [workspace.relative(output)], "created_folders": created_folders, "output": workspace.relative(output), "overwrote_existing": False, "bytes_archived": output.stat().st_size})


def read_text_file(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    path = workspace.safe_path(args["path"])
    text = path.read_text(encoding="utf-8")
    return ToolResult(ok=True, message=f"Read {workspace.relative(path)}", data={"text": text})


def write_text_file(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    path = workspace.safe_path(args["path"])
    created_folders = _missing_directories(path.parent, workspace.root)
    content = str(args.get("content", ""))
    metadata = {"mode": "not_generated", "extraction_quality": "unavailable", "warnings": ["No source document was available."]} if "Summarization mode: not_generated" in content else None
    if dry_run:
        data: dict[str, Any] = {"content_preview": content[:500], "created_files": [workspace.relative(path)], "created_folders": created_folders, "output": workspace.relative(path)}
        if metadata:
            data["summary_metadata"] = metadata
        return ToolResult(ok=True, message=f"Would write {workspace.relative(path)}", data=data)
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix.lower() == ".json":
        json.loads(content)
    elif path.suffix.lower() == ".csv":
        list(csv.reader(content.splitlines()))
    atomic_write_text(path, content)
    data = {"created_files": [workspace.relative(path)], "created_folders": created_folders, "output": workspace.relative(path), "overwrote_existing": False}
    if metadata:
        data["summary_metadata"] = metadata
    return ToolResult(ok=True, message=f"Wrote {workspace.relative(path)}", data=data)


def extract_pdf_text(workspace: Workspace, args: dict[str, Any], dry_run: bool, settings: Settings | None = None) -> ToolResult:
    extraction = extract_pdf(workspace, str(args["path"]), settings or Settings())
    if not extraction.summarization_safe:
        code = ErrorCode.PDF_NO_EXTRACTABLE_TEXT if extraction.ocr_required else ErrorCode.PDF_EXTRACTION_LOW_QUALITY
        return ToolResult(
            ok=False,
            message="This PDF does not contain enough reliable extractable text.",
            error_code=code,
            data={"extraction": extraction.model_dump(exclude={"text"})},
        )
    return ToolResult(
        ok=True,
        message=f"Extracted {extraction.extracted_character_count} characters from {extraction.source_path}",
        data={"text": extraction.text, "extraction": extraction.model_dump(exclude={"text"})},
    )


def summarize_document(workspace: Workspace, args: dict[str, Any], dry_run: bool, settings: Settings | None = None, client: Any | None = None) -> ToolResult:
    return summarize_to_markdown(workspace, args, settings or Settings(), dry_run, client)


def generate_report(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    output = workspace.safe_path(args.get("output", "completion_report.md"))
    created_folders = _missing_directories(output.parent, workspace.root)
    content = str(args.get("content", "# Completion Report\n\nReport will be finalized after execution.\n"))
    if dry_run:
        return ToolResult(ok=True, message=f"Would write report {workspace.relative(output)}", data={"created_files": [workspace.relative(output)], "output": workspace.relative(output)})
    output.parent.mkdir(parents=True, exist_ok=True)
    atomic_write_text(output, content)
    return ToolResult(ok=True, message=f"Wrote report {workspace.relative(output)}", data={
        "created_files": [workspace.relative(output)],
        "created_folders": created_folders,
        "output": workspace.relative(output),
        "overwrote_existing": False,
        "placeholder_sha256": file_hash(output),
    })


def sort_by_date(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    return sort_by_extension(workspace, args, dry_run)


def sort_by_size(workspace: Workspace, args: dict[str, Any], dry_run: bool) -> ToolResult:
    return sort_by_extension(workspace, args, dry_run)


def build_registry(settings: Settings | None = None, summary_client: Any | None = None) -> ToolRegistry:
    # Direct/tests/demo registry construction is deliberately offline. API
    # routes explicitly inject the configured local Ollama provider.
    runtime_settings = settings or Settings()
    registry = ToolRegistry()
    handlers = {
        ToolName.LIST_FILES: list_files,
        ToolName.CREATE_FOLDER: create_folder,
        ToolName.MOVE_FILE: move_file,
        ToolName.COPY_FILE: copy_file,
        ToolName.RENAME_FILE: rename_file,
        ToolName.SORT_BY_EXTENSION: sort_by_extension,
        ToolName.SORT_BY_DATE: sort_by_date,
        ToolName.SORT_BY_SIZE: sort_by_size,
        ToolName.SORT_BY_CATEGORY: sort_by_category,
        ToolName.DETECT_DUPLICATES: detect_duplicates,
        ToolName.MOVE_DUPLICATES_TO_TRASH: move_duplicates_to_trash,
        ToolName.CREATE_ZIP: create_zip,
        ToolName.READ_TEXT_FILE: read_text_file,
        ToolName.WRITE_TEXT_FILE: write_text_file,
        ToolName.EXTRACT_PDF_TEXT: lambda workspace, args, dry_run: extract_pdf_text(workspace, args, dry_run, runtime_settings),
        ToolName.SUMMARIZE_DOCUMENT: lambda workspace, args, dry_run: summarize_document(workspace, args, dry_run, runtime_settings, summary_client),
        ToolName.GENERATE_REPORT: generate_report,
    }
    destructive = {
        ToolName.MOVE_FILE,
        ToolName.RENAME_FILE,
        ToolName.SORT_BY_EXTENSION,
        ToolName.SORT_BY_DATE,
        ToolName.SORT_BY_SIZE,
        ToolName.SORT_BY_CATEGORY,
        ToolName.MOVE_DUPLICATES_TO_TRASH,
    }
    argument_models = {
        ToolName.LIST_FILES: FolderArguments,
        ToolName.CREATE_FOLDER: CreateFolderArguments,
        ToolName.MOVE_FILE: MoveArguments,
        ToolName.COPY_FILE: MoveArguments,
        ToolName.RENAME_FILE: RenameArguments,
        ToolName.SORT_BY_EXTENSION: SortArguments,
        ToolName.SORT_BY_DATE: SortArguments,
        ToolName.SORT_BY_SIZE: SortArguments,
        ToolName.SORT_BY_CATEGORY: SortArguments,
        ToolName.DETECT_DUPLICATES: DuplicateArguments,
        ToolName.MOVE_DUPLICATES_TO_TRASH: DuplicateArguments,
        ToolName.CREATE_ZIP: ZipArguments,
        ToolName.READ_TEXT_FILE: PathArguments,
        ToolName.WRITE_TEXT_FILE: WriteTextArguments,
        ToolName.EXTRACT_PDF_TEXT: PathArguments,
        ToolName.SUMMARIZE_DOCUMENT: SummarizeArguments,
        ToolName.GENERATE_REPORT: ReportArguments,
    }
    precondition_kinds = {
        ToolName.LIST_FILES: "directory_input",
        ToolName.CREATE_FOLDER: "create_directory",
        ToolName.MOVE_FILE: "move",
        ToolName.COPY_FILE: "copy",
        ToolName.RENAME_FILE: "rename",
        ToolName.SORT_BY_EXTENSION: "sort",
        ToolName.SORT_BY_DATE: "sort",
        ToolName.SORT_BY_SIZE: "sort",
        ToolName.SORT_BY_CATEGORY: "sort",
        ToolName.DETECT_DUPLICATES: "duplicate_scan",
        ToolName.MOVE_DUPLICATES_TO_TRASH: "duplicate_move",
        ToolName.CREATE_ZIP: "archive",
        ToolName.READ_TEXT_FILE: "file_input",
        ToolName.WRITE_TEXT_FILE: "create_output",
        ToolName.EXTRACT_PDF_TEXT: "file_input",
        ToolName.SUMMARIZE_DOCUMENT: "summarize",
        ToolName.GENERATE_REPORT: "create_output",
    }
    for name, handler in handlers.items():
        registry.register(ToolSpec(
            name=name,
            handler=handler,
            destructive=name in destructive,
            argument_model=argument_models[name],
            precondition_kind=precondition_kinds[name],
        ))
    return registry
