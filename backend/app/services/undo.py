from __future__ import annotations

import shutil
from datetime import datetime, timezone
from pathlib import Path

from app.core.workspace import Workspace, WorkspaceError
from app.models.schemas import UndoActionResult, UndoPreview, UndoRecord, UndoResult
from app.services.database import AuditDatabase
from app.tools.file_tools import file_hash


class UndoError(RuntimeError):
    """Raised when a workflow cannot be safely inspected or undone."""


def _workspace_for(database: AuditDatabase, workflow_id: str) -> Workspace:
    row = database.get_workflow_row(workflow_id)
    if row is None:
        raise UndoError("Workflow not found")
    return Workspace.from_path(row["workspace"])


def _evaluate(record: UndoRecord, workspace: Workspace) -> UndoRecord:
    preview = record.model_copy(deep=True)
    if record.status == "undone":
        preview.preview_status = "already_undone"
        preview.preview_message = "This action has already been undone."
        return preview
    if not record.eligible or record.status in {"skipped", "failed"}:
        preview.preview_status = "unavailable"
        preview.preview_message = record.reason or "This action is not eligible for undo."
        return preview
    try:
        resulting = workspace.safe_path(record.resulting_path)
        original = workspace.safe_path(record.original_path) if record.original_path else None
    except WorkspaceError as exc:
        preview.preview_status = "conflict"
        preview.preview_message = str(exc)
        return preview

    if record.action_type == "remove_empty_folder":
        if not resulting.exists():
            preview.preview_status = "conflict"
            preview.preview_message = "The created folder no longer exists."
        elif not resulting.is_dir() or any(resulting.iterdir()):
            preview.preview_status = "conflict"
            preview.preview_message = "The created folder is no longer empty."
        else:
            preview.preview_message = f"Remove empty folder {record.resulting_path}."
        return preview

    if not resulting.is_file():
        preview.preview_status = "conflict"
        preview.preview_message = "The workflow output no longer exists."
        return preview
    if record.file_hash_after and file_hash(resulting) != record.file_hash_after:
        preview.preview_status = "conflict"
        preview.preview_message = "The file changed after the workflow and will not be touched."
        return preview
    if record.action_type == "restore_move" and original and original.exists():
        preview.preview_status = "conflict"
        preview.preview_message = f"Cannot restore because {record.original_path} already exists."
        return preview
    preview.preview_message = (
        f"Restore {record.resulting_path} to {record.original_path}."
        if record.action_type == "restore_move"
        else f"Move generated file {record.resulting_path} into Trash."
    )
    return preview


def preview_undo(database: AuditDatabase, workflow_id: str) -> UndoPreview:
    workspace = _workspace_for(database, workflow_id)
    actions = [_evaluate(record, workspace) for record in database.get_undo_records(workflow_id)]
    restored_paths: dict[str, str | None] = {}
    for action in actions:
        if (
            action.action_type == "restore_move"
            and action.preview_status == "conflict"
            and action.resulting_path in restored_paths
            and (not action.file_hash_after or restored_paths[action.resulting_path] == action.file_hash_after)
        ):
            original = workspace.safe_path(action.original_path) if action.original_path else None
            if original is not None and not original.exists():
                action.preview_status = "available"
                action.preview_message = f"Restore {action.resulting_path} to {action.original_path} after the earlier reverse action."
        if action.action_type == "restore_move" and action.preview_status == "available" and action.original_path:
            restored_paths[action.original_path] = action.file_hash_after
    removable_files = {
        action.resulting_path for action in actions
        if action.preview_status == "available" and action.action_type in {"restore_move", "trash_created_file"}
    }
    recorded_folders = {action.resulting_path for action in actions if action.action_type == "remove_empty_folder"}
    for action in actions:
        if action.action_type != "remove_empty_folder" or action.preview_status != "conflict":
            continue
        try:
            folder = workspace.safe_path(action.resulting_path)
            descendants = list(folder.rglob("*")) if folder.is_dir() else []
            files_safe = all(workspace.relative(path) in removable_files for path in descendants if path.is_file())
            folders_safe = all(workspace.relative(path) in recorded_folders for path in descendants if path.is_dir())
            if files_safe and folders_safe:
                action.preview_status = "available"
                action.preview_message = f"Remove workflow-created folder {action.resulting_path} after its files are restored."
        except WorkspaceError:
            pass
    available = sum(action.preview_status == "available" for action in actions)
    conflicts = sum(action.preview_status == "conflict" for action in actions)
    unavailable = len(actions) - available - conflicts
    return UndoPreview(
        workflow_id=workflow_id,
        status="available" if available else "unavailable",
        actions=actions,
        available=available,
        conflicts=conflicts,
        unavailable=unavailable,
    )


def _trash_destination(workspace: Workspace, workflow_id: str, relative: str) -> Path:
    safe_name = relative.replace("/", "__").replace("\\", "__")
    folder = workspace.safe_path(Path(workspace.trash_name) / "Undo" / workflow_id)
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / safe_name
    counter = 1
    while destination.exists():
        destination = folder / f"{Path(safe_name).stem}_{counter}{Path(safe_name).suffix}"
        counter += 1
    return destination


def undo_workflow(database: AuditDatabase, workflow_id: str, confirmed: bool, idempotency_key: str | None = None) -> UndoResult:
    if not confirmed:
        raise UndoError("Explicit confirmation is required before undoing a workflow")
    if idempotency_key:
        existing = database.get_undo_run_by_key(workflow_id, idempotency_key)
        if existing is not None:
            if existing.get("status") == "running":
                raise UndoError("This undo request is already running")
            return UndoResult.model_validate(existing)
        if not database.claim_undo_run(workflow_id, idempotency_key):
            raise UndoError("This undo request is already running")
    workspace = _workspace_for(database, workflow_id)
    records = database.get_undo_records(workflow_id)
    actions: list[UndoActionResult] = []
    for record in records:
        evaluated = _evaluate(record, workspace)
        started = datetime.now(timezone.utc)
        if evaluated.preview_status != "available":
            message = evaluated.preview_message
            status = "skipped"
        else:
            try:
                resulting = workspace.safe_path(record.resulting_path)
                if record.action_type == "restore_move":
                    assert record.original_path is not None
                    original = workspace.safe_path(record.original_path)
                    original.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(resulting), str(original))
                    message = f"Restored {record.original_path}."
                elif record.action_type == "trash_created_file":
                    destination = _trash_destination(workspace, workflow_id, record.resulting_path)
                    shutil.move(str(resulting), str(destination))
                    message = f"Moved generated file {record.resulting_path} to Trash."
                else:
                    resulting.rmdir()
                    message = f"Removed empty folder {record.resulting_path}."
                database.update_undo_record(record.id, "undone")
                status = "completed"
            except Exception as exc:
                message = "Undo failed safely. The affected path was left unchanged."
                database.update_undo_record(record.id, "failed", message)
                status = "failed"
        finished = datetime.now(timezone.utc)
        action = UndoActionResult(
            record_id=record.id,
            step_id=record.step_id,
            action_type=record.action_type,
            status=status,  # type: ignore[arg-type]
            message=message,
        )
        actions.append(action)
        database.log_step(
            workflow_id, f"undo_{record.id}", f"undo:{record.action_type}", status,
            record.model_dump(mode="json"), action.model_dump(), message, started, finished,
        )

    completed = sum(action.status == "completed" for action in actions)
    skipped = sum(action.status == "skipped" for action in actions)
    failed = sum(action.status == "failed" for action in actions)
    eligible = [record for record in records if record.eligible]
    refreshed = database.get_undo_records(workflow_id)
    fully_undone = bool(eligible) and all(record.status == "undone" for record in refreshed if record.eligible)
    status = "fully_undone" if fully_undone else ("partially_undone" if completed else "unavailable")
    result = UndoResult(
        workflow_id=workflow_id,
        status=status,
        completed=completed,
        skipped=skipped,
        failed=failed,
        actions=actions,
    )
    database.save_undo_run(workflow_id, status, result.model_dump(mode="json"), idempotency_key)
    return result
