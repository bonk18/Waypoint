from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
from typing import Any
from uuid import uuid4

from app.core.errors import AppError
from app.core.workspace import Workspace, WorkspaceError
from app.models.schemas import (
    ErrorCode,
    ExpectedPathState,
    PathPrecondition,
    ToolName,
    WorkflowPlan,
    WorkflowStep,
)
from app.tools.file_tools import CATEGORY_EXTENSIONS
from app.tools.registry import ToolRegistry


HASH_CHUNK_SIZE = 1024 * 1024


def streaming_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(HASH_CHUNK_SIZE), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _syntactic_path(workspace: Workspace, relative_path: str) -> Path:
    candidate = Path(relative_path)
    if candidate.is_absolute() or any(part == ".." for part in candidate.parts):
        raise WorkspaceError("Expected-state paths must remain relative to the workspace")
    return workspace.root / candidate


def capture_path_state(workspace: Workspace, relative_path: str) -> ExpectedPathState:
    """Capture one entry without following a final-component symlink."""
    captured_at = datetime.now(timezone.utc)
    raw_path = _syntactic_path(workspace, relative_path)
    normalized = str(Path(relative_path)) or "."
    try:
        info = raw_path.lstat()
    except FileNotFoundError:
        # Resolve the missing destination through existing parents to reject a
        # parent symlink that escapes the workspace.
        workspace.safe_path(normalized)
        return ExpectedPathState(
            relative_path=normalized,
            expected_exists=False,
            entry_type="missing",
            captured_at=captured_at,
        )
    except OSError as exc:
        raise AppError(
            ErrorCode.PRECONDITION_CAPTURE_FAILED,
            category="precondition",
            details={"relative_path": normalized, "error_type": type(exc).__name__},
            recoverable=True,
        ) from exc

    if stat.S_ISLNK(info.st_mode):
        try:
            target = os.readlink(raw_path)
            workspace.safe_path(normalized)
        except (OSError, WorkspaceError) as exc:
            raise AppError(
                ErrorCode.PRECONDITION_CAPTURE_FAILED,
                category="precondition",
                details={"relative_path": normalized, "reason": "unsafe_symlink"},
                recoverable=True,
            ) from exc
        return ExpectedPathState(
            relative_path=normalized,
            expected_exists=True,
            entry_type="symlink",
            size_bytes=info.st_size,
            modified_time_ns=info.st_mtime_ns,
            inode=info.st_ino,
            device=info.st_dev,
            symlink_target=target,
            captured_at=captured_at,
        )

    safe_path = workspace.safe_path(normalized)
    if stat.S_ISREG(info.st_mode):
        try:
            digest = streaming_sha256(safe_path)
            final_info = raw_path.lstat()
        except OSError as exc:
            raise AppError(
                ErrorCode.PRECONDITION_CAPTURE_FAILED,
                category="precondition",
                details={"relative_path": normalized, "error_type": type(exc).__name__},
                recoverable=True,
            ) from exc
        if (
            not stat.S_ISREG(final_info.st_mode)
            or final_info.st_size != info.st_size
            or final_info.st_mtime_ns != info.st_mtime_ns
            or final_info.st_ino != info.st_ino
        ):
            raise AppError(
                ErrorCode.PRECONDITION_CAPTURE_FAILED,
                category="precondition",
                details={"relative_path": normalized, "reason": "changed_during_capture"},
                recoverable=True,
            )
        return ExpectedPathState(
            relative_path=normalized,
            expected_exists=True,
            entry_type="file",
            sha256=digest,
            size_bytes=info.st_size,
            modified_time_ns=info.st_mtime_ns,
            inode=info.st_ino,
            device=info.st_dev,
            captured_at=captured_at,
        )
    if stat.S_ISDIR(info.st_mode):
        return ExpectedPathState(
            relative_path=normalized,
            expected_exists=True,
            entry_type="directory",
            size_bytes=info.st_size,
            modified_time_ns=info.st_mtime_ns,
            inode=info.st_ino,
            device=info.st_dev,
            captured_at=captured_at,
        )
    raise AppError(
        ErrorCode.PRECONDITION_CAPTURE_FAILED,
        category="precondition",
        details={"relative_path": normalized, "reason": "unsupported_entry_type"},
        recoverable=True,
    )


def workspace_identity(workspace: Workspace) -> str:
    info = workspace.root.stat()
    value = f"{info.st_dev}:{info.st_ino}".encode("ascii")
    return hashlib.sha256(value).hexdigest()


def canonical_plan_hash(plan: WorkflowPlan) -> str:
    payload = plan.model_dump(mode="json", exclude={"integrity_hash"})
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def legacy_plan_hash(plan: WorkflowPlan) -> str:
    """Reproduce the exact hash used before local-planner metadata was added."""
    payload = plan.model_dump(mode="json", exclude={"integrity_hash"})
    metadata = payload.get("planner_metadata", {})
    for field in (
        "provider",
        "server_version",
        "prompt_character_count",
        "response_character_count",
        "normalization_applied",
        "offered_tool_count",
        "fallback_reason",
    ):
        metadata.pop(field, None)
    serialized = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def plan_hash_matches(plan: WorkflowPlan) -> bool:
    """Accept the current hash or the one exact prior persisted schema."""
    if not plan.integrity_hash:
        return False
    return plan.integrity_hash in {canonical_plan_hash(plan), legacy_plan_hash(plan)}


def _precondition(
    workspace: Workspace,
    relative_path: str,
    role: str,
    *,
    operation_id: str | None = None,
    verify_content: bool = False,
    virtual_states: dict[str, ExpectedPathState] | None = None,
) -> PathPrecondition:
    normalized = str(Path(relative_path)) or "."
    planned_state = (
        virtual_states is not None
        and normalized in virtual_states
        and role in {"source", "input", "directory", "destination_directory"}
    )
    state = (
        virtual_states[normalized].model_copy(update={"captured_at": datetime.now(timezone.utc)})
        if planned_state
        else capture_path_state(workspace, relative_path)
    )
    if role in {"source", "input", "directory", "destination_directory"} and not state.expected_exists:
        raise AppError(
            ErrorCode.PRECONDITION_CAPTURE_FAILED,
            category="precondition",
            details={"relative_path": state.relative_path, "reason": "required_source_missing"},
            recoverable=True,
        )
    if state.entry_type == "symlink":
        raise AppError(
            ErrorCode.PRECONDITION_CAPTURE_FAILED,
            category="precondition",
            details={"relative_path": state.relative_path, "reason": "symlinks_are_not_supported"},
            recoverable=True,
        )
    return PathPrecondition(
        id=f"pc_{uuid4().hex}",
        role=role,  # type: ignore[arg-type]
        state=state,
        verify_content=verify_content,
        operation_id=operation_id,
        planned_state=planned_state,
    )


def _available_destination(workspace: Workspace, requested: str, reserved: set[str]) -> str:
    path = workspace.safe_path(requested)
    for index in range(10_000):
        candidate = path if index == 0 else path.with_name(f"{path.stem}_{index}{path.suffix}")
        relative = workspace.relative(candidate)
        if relative not in reserved and not candidate.exists() and not candidate.is_symlink():
            reserved.add(relative)
            return relative
    raise AppError(ErrorCode.PRECONDITION_CAPTURE_FAILED, category="precondition", recoverable=True)


def _destination_preconditions(
    workspace: Workspace,
    relative_path: str,
    *,
    operation_id: str | None = None,
    virtual_states: dict[str, ExpectedPathState] | None = None,
) -> list[PathPrecondition]:
    destination = _precondition(
        workspace, relative_path, "destination", operation_id=operation_id,
    )
    parent = Path(relative_path).parent
    while True:
        parent_relative = str(parent) or "."
        if parent_relative in (virtual_states or {}):
            break
        parent_state = capture_path_state(workspace, parent_relative)
        if parent_state.expected_exists:
            break
        if parent == Path("."):
            break
        parent = parent.parent
    directory = _precondition(
        workspace,
        str(parent) or ".",
        "destination_directory",
        operation_id=operation_id,
        virtual_states=virtual_states,
    )
    return [destination, directory]


def _iter_files(folder: Path) -> list[Path]:
    return sorted((path for path in folder.rglob("*") if path.is_file()), key=lambda value: value.as_posix())


def _sort_destination(tool: ToolName, source: Path, folder: Path) -> Path:
    if tool == ToolName.SORT_BY_CATEGORY:
        category = "Other"
        for name, extensions in CATEGORY_EXTENSIONS.items():
            if source.suffix.lower() in extensions:
                category = name
                break
        return folder / category / source.name
    extension = source.suffix.lower().lstrip(".") or "no_extension"
    return folder / extension / source.name


def _enrich_step(
    step: WorkflowStep,
    workspace: Workspace,
    registry: ToolRegistry,
    unavailable_after_prior_steps: set[str],
    virtual_states: dict[str, ExpectedPathState],
) -> WorkflowStep:
    spec = registry.get(step.tool)
    args = spec.argument_model.model_validate(step.arguments).model_dump(exclude_none=True) if spec.argument_model else dict(step.arguments)
    kind = spec.precondition_kind
    preconditions: list[PathPrecondition] = []
    reserved: set[str] = set()

    if kind == "none":
        return step.model_copy(update={"preconditions": []})
    if kind == "directory_input":
        preconditions.append(_precondition(
            workspace, str(args.get("path", ".")), "directory", virtual_states=virtual_states,
        ))
    elif kind == "file_input":
        preconditions.append(_precondition(
            workspace, str(args["path"]), "input", verify_content=True, virtual_states=virtual_states,
        ))
    elif kind == "create_directory":
        preconditions.extend(_destination_preconditions(
            workspace, str(args["path"]), virtual_states=virtual_states,
        ))
    elif kind in {"move", "copy"}:
        operation_id = "operation_1"
        destination = _available_destination(workspace, str(args["destination"]), reserved)
        args["destination"] = destination
        role = "source" if kind == "move" else "input"
        if str(args["source"]) in unavailable_after_prior_steps:
            raise AppError(
                ErrorCode.PRECONDITION_CAPTURE_FAILED,
                category="precondition",
                details={"relative_path": str(args["source"]), "reason": "source_moved_by_prior_step"},
                recoverable=True,
            )
        preconditions.append(
            _precondition(
                workspace, str(args["source"]), role, operation_id=operation_id,
                verify_content=True, virtual_states=virtual_states,
            )
        )
        preconditions.extend(_destination_preconditions(
            workspace, destination, operation_id=operation_id, virtual_states=virtual_states,
        ))
    elif kind == "rename":
        source = workspace.safe_path(str(args["source"]))
        requested = workspace.relative(source.with_name(str(args["new_name"])))
        destination = _available_destination(workspace, requested, reserved)
        args["new_name"] = Path(destination).name
        preconditions.append(
            _precondition(
                workspace, str(args["source"]), "source", operation_id="operation_1",
                verify_content=True, virtual_states=virtual_states,
            )
        )
        preconditions.extend(_destination_preconditions(
            workspace, destination, operation_id="operation_1", virtual_states=virtual_states,
        ))
    elif kind == "sort":
        folder = workspace.safe_path(str(args.get("path", ".")))
        preconditions.append(_precondition(workspace, workspace.relative(folder), "directory"))
        extensions = set(args.get("extensions", []))
        for index, source in enumerate(sorted(folder.iterdir(), key=lambda path: path.name)):
            if not source.is_file() or source.is_symlink() or source.name.startswith("."):
                continue
            if workspace.relative(source) in unavailable_after_prior_steps:
                continue
            if extensions and source.suffix.lower() not in extensions:
                continue
            operation_id = f"operation_{index}"
            destination = _available_destination(
                workspace,
                workspace.relative(_sort_destination(step.tool, source, folder)),
                reserved,
            )
            preconditions.append(_precondition(
                workspace, workspace.relative(source), "source",
                operation_id=operation_id, verify_content=True,
            ))
            preconditions.extend(_destination_preconditions(
                workspace, destination, operation_id=operation_id, virtual_states=virtual_states,
            ))
    elif kind in {"duplicate_scan", "duplicate_move"}:
        folder = workspace.safe_path(str(args.get("path", ".")))
        extensions = set(args.get("extensions", []))
        files = [
            path for path in _iter_files(folder)
            if workspace.trash_name not in path.relative_to(workspace.root).parts
            and not path.is_symlink()
            and workspace.relative(path) not in unavailable_after_prior_steps
            and (not extensions or path.suffix.lower() in extensions)
        ]
        by_hash: dict[str, list[Path]] = defaultdict(list)
        for path in files:
            state = capture_path_state(workspace, workspace.relative(path))
            assert state.sha256 is not None
            by_hash[state.sha256].append(path)
        if kind == "duplicate_scan":
            for index, path in enumerate(files):
                preconditions.append(_precondition(
                    workspace, workspace.relative(path), "input",
                    operation_id=f"scan_{index}", verify_content=True,
                ))
        else:
            operation_index = 0
            for group in by_hash.values():
                ordered = sorted(group, key=lambda path: workspace.relative(path))
                if len(ordered) < 2:
                    continue
                keeper = ordered[0]
                for duplicate in ordered[1:]:
                    operation_id = f"operation_{operation_index}"
                    operation_index += 1
                    destination = _available_destination(
                        workspace,
                        workspace.relative(workspace.trash_dir / duplicate.name),
                        reserved,
                    )
                    preconditions.extend([
                        _precondition(workspace, workspace.relative(keeper), "input", operation_id=operation_id, verify_content=True),
                        _precondition(workspace, workspace.relative(duplicate), "source", operation_id=operation_id, verify_content=True),
                    ])
                    preconditions.extend(_destination_preconditions(
                        workspace, destination, operation_id=operation_id, virtual_states=virtual_states,
                    ))
    elif kind == "archive":
        excluded = set(args.get("exclude", []))
        approved_inputs: list[str] = []
        for source_value in args["sources"]:
            source = workspace.safe_path(str(source_value))
            if source.is_file() and not source.is_symlink():
                approved_inputs.append(workspace.relative(source))
            elif source.is_dir() and not source.is_symlink():
                preconditions.append(_precondition(workspace, workspace.relative(source), "directory"))
                for path in _iter_files(source):
                    relative = Path(workspace.relative(path))
                    if path.is_symlink() or str(relative) in unavailable_after_prior_steps or any(part in excluded for part in relative.parts):
                        continue
                    approved_inputs.append(str(relative))
        for index, relative in enumerate(dict.fromkeys(approved_inputs)):
            preconditions.append(_precondition(
                workspace, relative, "input", operation_id=f"archive_{index}", verify_content=True,
            ))
        output = _available_destination(workspace, str(args["output"]), reserved)
        args["output"] = output
        preconditions.extend(_destination_preconditions(
            workspace, output, operation_id="archive_output", virtual_states=virtual_states,
        ))
    elif kind == "summarize":
        preconditions.append(_precondition(
            workspace, str(args["source"]), "input", verify_content=True, virtual_states=virtual_states,
        ))
        output = _available_destination(workspace, str(args.get("output", "summary.md")), reserved)
        args["output"] = output
        preconditions.extend(_destination_preconditions(
            workspace, output, virtual_states=virtual_states,
        ))
    elif kind == "create_output":
        key = "path" if step.tool == ToolName.WRITE_TEXT_FILE else "output"
        output = _available_destination(workspace, str(args[key]), reserved)
        args[key] = output
        preconditions.extend(_destination_preconditions(
            workspace, output, virtual_states=virtual_states,
        ))
    else:
        raise AppError(
            ErrorCode.PRECONDITION_CAPTURE_FAILED,
            category="precondition",
            details={"tool": step.tool.value},
        )
    return step.model_copy(update={"arguments": args, "preconditions": preconditions})


def _register_virtual_outputs(
    step: WorkflowStep,
    kind: str,
    virtual_states: dict[str, ExpectedPathState],
) -> None:
    """Model outputs created by earlier approved steps for later preconditions."""
    if kind == "create_directory":
        destination = next(item for item in step.preconditions if item.role == "destination")
        virtual_states[destination.state.relative_path] = ExpectedPathState(
            relative_path=destination.state.relative_path,
            expected_exists=True,
            entry_type="directory",
            captured_at=datetime.now(timezone.utc),
        )
        return
    if kind not in {"move", "copy", "rename", "sort", "duplicate_move"}:
        return
    grouped: dict[str, dict[str, PathPrecondition]] = defaultdict(dict)
    for item in step.preconditions:
        if item.operation_id:
            grouped[item.operation_id][item.role] = item
    for operation in grouped.values():
        destination = operation.get("destination")
        source = operation.get("source") or operation.get("input")
        if destination is None or source is None or source.state.entry_type != "file":
            continue
        preserve_identity = kind != "copy"
        virtual_states[destination.state.relative_path] = source.state.model_copy(update={
            "relative_path": destination.state.relative_path,
            "inode": source.state.inode if preserve_identity else None,
            "device": source.state.device if preserve_identity else None,
            "modified_time_ns": source.state.modified_time_ns if preserve_identity else None,
            "captured_at": datetime.now(timezone.utc),
        })


def enrich_plan(
    plan: WorkflowPlan,
    workspace: Workspace,
    registry: ToolRegistry,
    *,
    plan_id: str | None = None,
    revision: int | None = None,
) -> WorkflowPlan:
    semantic = plan.model_copy(update={
        "plan_id": None,
        "revision": 0,
        "integrity_hash": None,
        "workspace_identity": None,
        "steps": [step.model_copy(update={"preconditions": []}) for step in plan.steps],
    })
    enriched_steps: list[WorkflowStep] = []
    unavailable_after_prior_steps: set[str] = set()
    virtual_states: dict[str, ExpectedPathState] = {}
    for step in semantic.steps:
        kind = registry.get(step.tool).precondition_kind
        enriched_step = _enrich_step(
            step, workspace, registry, unavailable_after_prior_steps, virtual_states,
        )
        enriched_steps.append(enriched_step)
        _register_virtual_outputs(enriched_step, kind, virtual_states)
        if registry.get(step.tool).destructive:
            unavailable_after_prior_steps.update(
                item.state.relative_path
                for item in enriched_step.preconditions
                if item.role == "source"
            )
    enriched = semantic.model_copy(update={
        "steps": enriched_steps,
        "plan_id": plan_id or plan.plan_id or str(uuid4()),
        "revision": revision if revision is not None else max(1, plan.revision or 1),
        "workspace_identity": workspace_identity(workspace),
    })
    return enriched.model_copy(update={"integrity_hash": canonical_plan_hash(enriched)})


def _state_summary(state: ExpectedPathState) -> dict[str, Any]:
    return {
        "relative_path": state.relative_path,
        "exists": state.expected_exists,
        "entry_type": state.entry_type,
        "size_bytes": state.size_bytes,
        "modified_time_ns": state.modified_time_ns,
        "sha256": state.sha256,
    }


def verify_precondition(workspace: Workspace, precondition: PathPrecondition) -> None:
    expected = precondition.state
    try:
        actual = capture_path_state(workspace, expected.relative_path)
    except AppError as exc:
        raw_path = _syntactic_path(workspace, expected.relative_path)
        if raw_path.is_symlink():
            code = (
                ErrorCode.DESTINATION_BECAME_SYMLINK
                if precondition.role in {"destination", "destination_directory", "placeholder"}
                else ErrorCode.SOURCE_BECAME_SYMLINK
            )
            raise AppError(
                code,
                category="precondition",
                details={
                    "relative_path": expected.relative_path,
                    "suggested_action": "Refresh Plan State and approve the new revision.",
                },
                recoverable=True,
            ) from exc
        raise AppError(
            ErrorCode.PRECONDITION_VALIDATION_FAILED,
            category="precondition",
            details={"relative_path": expected.relative_path, "capture_error": exc.code.value},
            recoverable=True,
        ) from exc
    destination = precondition.role in {"destination", "destination_directory", "placeholder"}
    details = {
        "relative_path": expected.relative_path,
        "expected": _state_summary(expected),
        "actual": _state_summary(actual),
        "suggested_action": "Refresh Plan State and approve the new revision.",
    }
    if expected.entry_type == "missing":
        if actual.entry_type == "symlink":
            code = ErrorCode.DESTINATION_BECAME_SYMLINK
        elif actual.expected_exists:
            code = ErrorCode.DESTINATION_NOW_EXISTS
        else:
            return
        raise AppError(code, category="precondition", details=details, recoverable=True)
    if not actual.expected_exists:
        code = ErrorCode.DESTINATION_STATE_CHANGED if destination else ErrorCode.SOURCE_MISSING
        raise AppError(code, category="precondition", details=details, recoverable=True)
    if actual.entry_type == "symlink" and expected.entry_type != "symlink":
        code = ErrorCode.DESTINATION_BECAME_SYMLINK if destination else ErrorCode.SOURCE_BECAME_SYMLINK
        raise AppError(code, category="precondition", details=details, recoverable=True)
    if actual.entry_type != expected.entry_type:
        code = ErrorCode.DESTINATION_STATE_CHANGED if destination else ErrorCode.SOURCE_TYPE_CHANGED
        raise AppError(code, category="precondition", details=details, recoverable=True)
    if expected.entry_type == "file":
        if actual.size_bytes != expected.size_bytes:
            raise AppError(ErrorCode.SOURCE_SIZE_MISMATCH, category="precondition", details=details, recoverable=True)
        if precondition.verify_content and actual.sha256 != expected.sha256:
            raise AppError(ErrorCode.SOURCE_HASH_MISMATCH, category="precondition", details=details, recoverable=True)
        if (
            (expected.inode is not None and actual.inode != expected.inode)
            or (expected.device is not None and actual.device != expected.device)
            or (
                expected.modified_time_ns is not None
                and actual.modified_time_ns != expected.modified_time_ns
            )
        ):
            raise AppError(ErrorCode.SOURCE_STATE_CHANGED, category="precondition", details=details, recoverable=True)
    elif expected.entry_type == "directory" and (
        (expected.inode is not None and actual.inode != expected.inode)
        or (expected.device is not None and actual.device != expected.device)
    ):
        raise AppError(ErrorCode.SOURCE_STATE_CHANGED, category="precondition", details=details, recoverable=True)


def verify_step_preconditions(workspace: Workspace, step: WorkflowStep, *, dry_run: bool = False) -> None:
    for precondition in step.preconditions:
        if dry_run and precondition.planned_state:
            continue
        verify_precondition(workspace, precondition)


def approved_operations(step: WorkflowStep) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, Any]] = defaultdict(dict)
    for item in step.preconditions:
        if item.operation_id:
            grouped[item.operation_id][item.role] = item.state.relative_path
            if item.state.sha256:
                grouped[item.operation_id][f"{item.role}_sha256"] = item.state.sha256
            if item.state.size_bytes is not None:
                grouped[item.operation_id][f"{item.role}_size_bytes"] = item.state.size_bytes
    return [grouped[key] for key in sorted(grouped)]


def changed_path_summary(before: WorkflowPlan, after: WorkflowPlan) -> list[dict[str, str]]:
    before_states = {
        item.state.relative_path: item.state
        for step in before.steps
        for item in step.preconditions
    }
    after_states = {
        item.state.relative_path: item.state
        for step in after.steps
        for item in step.preconditions
    }
    changes: list[dict[str, str]] = []

    def fingerprint(state: ExpectedPathState) -> tuple[Any, ...]:
        if state.entry_type == "file":
            return (state.expected_exists, state.entry_type, state.size_bytes, state.sha256)
        if state.entry_type == "directory":
            return (state.expected_exists, state.entry_type, state.inode, state.device)
        return (
            state.expected_exists,
            state.entry_type,
            state.symlink_target,
            state.inode,
            state.device,
        )

    for path in sorted(set(before_states) | set(after_states)):
        old = before_states.get(path)
        new = after_states.get(path)
        if old is None:
            changes.append({"relative_path": path, "change": "added"})
        elif new is None:
            changes.append({"relative_path": path, "change": "removed"})
        elif fingerprint(old) != fingerprint(new):
            changes.append({"relative_path": path, "change": "state_changed"})
    return changes
