from __future__ import annotations

import hashlib
import sqlite3
from pathlib import Path

import pytest

from app.api.routes import approve_plan, execute, refresh_plan_state, _approve_stored_snapshot, _snapshot_error, _validate_execution_snapshot
from app.core.config import get_settings
from app.core.errors import AppError
from app.core.workspace import Workspace, WorkspaceError
from app.models.schemas import (
    ErrorCode,
    ExecuteRequest,
    PlannerMetadata,
    PlanningSource,
    PlanApprovalRequest,
    PlanRefreshRequest,
    RiskLevel,
    ToolName,
    WorkflowPlan,
    WorkflowStep,
)
from app.services.database import AuditDatabase
from app.services.executor import ExecutionError, execute_workflow
from app.services.preconditions import (
    HASH_CHUNK_SIZE,
    capture_path_state,
    canonical_plan_hash,
    enrich_plan,
    legacy_plan_hash,
)
from app.services.undo import undo_workflow
from app.tools.file_tools import build_registry
from app.tools import file_tools
from app.tools.registry import ToolRegistry, ToolSpec


def _step(
    step_id: str,
    tool: ToolName,
    arguments: dict[str, object],
    *,
    dependencies: list[str] | None = None,
) -> WorkflowStep:
    return WorkflowStep(
        id=step_id,
        tool=tool,
        arguments=arguments,
        description=f"Run {tool.value}",
        risk_level=RiskLevel.MEDIUM,
        requires_confirmation=True,
        destructive=tool in {
            ToolName.MOVE_FILE,
            ToolName.RENAME_FILE,
            ToolName.SORT_BY_EXTENSION,
            ToolName.SORT_BY_DATE,
            ToolName.SORT_BY_SIZE,
            ToolName.SORT_BY_CATEGORY,
            ToolName.MOVE_DUPLICATES_TO_TRASH,
        },
        dependencies=dependencies or [],
    )


def _plan(*steps: WorkflowStep) -> WorkflowPlan:
    return WorkflowPlan(goal="Expected-state test", summary="Verify approved file state.", steps=list(steps))


def _execute(
    plan: WorkflowPlan,
    root: Path,
    *,
    database: AuditDatabase | None = None,
    registry: ToolRegistry | None = None,
):
    return execute_workflow(
        plan,
        Workspace.from_path(root),
        registry or build_registry(),
        database,
        False,
        [step.id for step in plan.steps],
    )


def test_capture_file_state_is_stable_streaming_and_handles_empty(tmp_path: Path) -> None:
    content = b"state" * (HASH_CHUNK_SIZE // 5 + 3)
    (tmp_path / "large.bin").write_bytes(content)
    (tmp_path / "empty.txt").write_bytes(b"")
    workspace = Workspace.from_path(tmp_path)

    first = capture_path_state(workspace, "large.bin")
    second = capture_path_state(workspace, "large.bin")
    empty = capture_path_state(workspace, "empty.txt")

    assert first.relative_path == "large.bin"
    assert first.entry_type == "file"
    assert first.size_bytes == len(content)
    assert first.sha256 == second.sha256 == hashlib.sha256(content).hexdigest()
    assert empty.sha256 == hashlib.sha256(b"").hexdigest()
    assert empty.size_bytes == 0


def test_capture_rejects_traversal_missing_source_and_symlink_escape(tmp_path: Path) -> None:
    workspace = Workspace.from_path(tmp_path)
    outside = tmp_path.parent / f"{tmp_path.name}_outside.txt"
    outside.write_text("outside", encoding="utf-8")
    (tmp_path / "escape").symlink_to(outside)
    try:
        with pytest.raises(WorkspaceError):
            capture_path_state(workspace, "../outside.txt")
        with pytest.raises(AppError) as missing:
            enrich_plan(
                _plan(_step("move", ToolName.MOVE_FILE, {"source": "missing.txt", "destination": "x.txt"})),
                workspace,
                build_registry(),
            )
        assert missing.value.code == ErrorCode.PRECONDITION_CAPTURE_FAILED
        with pytest.raises(AppError) as symlink:
            enrich_plan(
                _plan(_step("move", ToolName.MOVE_FILE, {"source": "escape", "destination": "x.txt"})),
                workspace,
                build_registry(),
            )
        assert symlink.value.code == ErrorCode.PRECONDITION_CAPTURE_FAILED
    finally:
        outside.unlink(missing_ok=True)


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("same_size", ErrorCode.SOURCE_HASH_MISMATCH),
        ("larger", ErrorCode.SOURCE_SIZE_MISMATCH),
        ("missing", ErrorCode.SOURCE_MISSING),
        ("directory", ErrorCode.SOURCE_TYPE_CHANGED),
        ("symlink", ErrorCode.SOURCE_BECAME_SYMLINK),
    ],
)
def test_source_changes_after_approval_are_blocked(
    tmp_path: Path,
    mutation: str,
    expected_code: ErrorCode,
) -> None:
    source = tmp_path / "source.txt"
    source.write_text("approved", encoding="utf-8")
    plan = enrich_plan(
        _plan(_step("move", ToolName.MOVE_FILE, {"source": "source.txt", "destination": "moved.txt"})),
        Workspace.from_path(tmp_path),
        build_registry(),
    )

    if mutation == "same_size":
        source.write_text("replaced", encoding="utf-8")
    elif mutation == "larger":
        source.write_text("approved but now larger", encoding="utf-8")
    elif mutation == "missing":
        source.unlink()
    elif mutation == "directory":
        source.unlink()
        source.mkdir()
    else:
        source.unlink()
        source.symlink_to(tmp_path.parent)

    report = _execute(plan, tmp_path)

    assert report.status == "failed"
    assert report.conflicts == 1
    assert report.steps[0].status == "conflict"
    assert report.steps[0].result.error_code == expected_code
    assert not (tmp_path / "moved.txt").exists()


@pytest.mark.parametrize(
    ("as_symlink", "expected_code"),
    [
        (False, ErrorCode.DESTINATION_NOW_EXISTS),
        (True, ErrorCode.DESTINATION_BECAME_SYMLINK),
    ],
)
def test_destination_changes_after_approval_are_blocked(
    tmp_path: Path,
    as_symlink: bool,
    expected_code: ErrorCode,
) -> None:
    (tmp_path / "source.txt").write_text("approved", encoding="utf-8")
    plan = enrich_plan(
        _plan(_step("copy", ToolName.COPY_FILE, {"source": "source.txt", "destination": "copy.txt"})),
        Workspace.from_path(tmp_path),
        build_registry(),
    )
    destination = tmp_path / "copy.txt"
    if as_symlink:
        destination.symlink_to(tmp_path.parent)
    else:
        destination.write_text("user data", encoding="utf-8")

    report = _execute(plan, tmp_path)

    assert report.steps[0].status == "conflict"
    assert report.steps[0].result.error_code == expected_code
    assert (destination.is_symlink() if as_symlink else destination.read_text(encoding="utf-8") == "user data")
    assert (tmp_path / "source.txt").read_text(encoding="utf-8") == "approved"


def test_exclusive_copy_race_never_removes_user_destination(tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    destination = tmp_path / "destination.txt"
    source.write_text("workflow source", encoding="utf-8")
    destination.write_text("user winner", encoding="utf-8")

    with pytest.raises(AppError) as conflict:
        file_tools._exclusive_copy(source, destination, hashlib.sha256(b"workflow source").hexdigest())

    assert conflict.value.code == ErrorCode.DESTINATION_NOW_EXISTS
    assert destination.read_text(encoding="utf-8") == "user winner"
    assert source.read_text(encoding="utf-8") == "workflow source"


def test_destination_parent_replaced_by_symlink_is_blocked(tmp_path: Path) -> None:
    (tmp_path / "source.txt").write_text("approved", encoding="utf-8")
    (tmp_path / "target").mkdir()
    (tmp_path / "other").mkdir()
    plan = enrich_plan(
        _plan(_step(
            "copy",
            ToolName.COPY_FILE,
            {"source": "source.txt", "destination": "target/copy.txt"},
        )),
        Workspace.from_path(tmp_path),
        build_registry(),
    )
    (tmp_path / "target").rename(tmp_path / "original_target")
    (tmp_path / "target").symlink_to(tmp_path / "other")

    report = _execute(plan, tmp_path)

    assert report.steps[0].status == "conflict"
    assert report.steps[0].result.error_code == ErrorCode.DESTINATION_BECAME_SYMLINK
    assert not (tmp_path / "other" / "copy.txt").exists()
    assert (tmp_path / "source.txt").exists()


def test_directory_replaced_by_file_blocks_sort(tmp_path: Path) -> None:
    folder = tmp_path / "incoming"
    folder.mkdir()
    (folder / "note.txt").write_text("note", encoding="utf-8")
    plan = enrich_plan(
        _plan(_step("sort", ToolName.SORT_BY_EXTENSION, {"path": "incoming"})),
        Workspace.from_path(tmp_path),
        build_registry(),
    )
    (folder / "note.txt").unlink()
    folder.rmdir()
    folder.write_text("not a directory", encoding="utf-8")

    report = _execute(plan, tmp_path)

    assert report.steps[0].status == "conflict"
    assert report.steps[0].result.error_code == ErrorCode.SOURCE_TYPE_CHANGED
    assert folder.is_file()


def test_duplicate_change_blocks_trash_move_and_creates_no_undo(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("duplicate", encoding="utf-8")
    (tmp_path / "b.txt").write_text("duplicate", encoding="utf-8")
    plan = enrich_plan(
        _plan(_step("duplicates", ToolName.MOVE_DUPLICATES_TO_TRASH, {"path": "."})),
        Workspace.from_path(tmp_path),
        build_registry(),
    )
    (tmp_path / "b.txt").write_text("changed duplicate", encoding="utf-8")
    database = AuditDatabase(f"sqlite:///{tmp_path / 'audit.db'}")

    report = _execute(plan, tmp_path, database=database)

    assert report.steps[0].status == "conflict"
    assert (tmp_path / "a.txt").exists() and (tmp_path / "b.txt").exists()
    assert database.get_undo_records(report.workflow_id) == []


def test_archive_input_change_blocks_atomic_output(tmp_path: Path) -> None:
    (tmp_path / "input.txt").write_text("approved", encoding="utf-8")
    plan = enrich_plan(
        _plan(_step("archive", ToolName.CREATE_ZIP, {"sources": ["input.txt"], "output": "bundle.zip"})),
        Workspace.from_path(tmp_path),
        build_registry(),
    )
    (tmp_path / "input.txt").write_text("changed", encoding="utf-8")

    report = _execute(plan, tmp_path)

    assert report.steps[0].status == "conflict"
    assert not (tmp_path / "bundle.zip").exists()
    assert not list(tmp_path.glob("*.tmp"))


def test_user_modified_report_placeholder_is_not_finalized_or_undoable(tmp_path: Path) -> None:
    base_registry = build_registry()
    registry = ToolRegistry()
    for spec in base_registry.specs():
        if spec.name != ToolName.GENERATE_REPORT:
            registry.register(spec)
            continue

        def modify_placeholder(workspace: Workspace, args: dict[str, object], dry_run: bool):
            result = spec.handler(workspace, args, dry_run)
            if not dry_run:
                workspace.safe_path(str(result.data["output"])).write_text(
                    "user modified placeholder", encoding="utf-8",
                )
            return result

        registry.register(ToolSpec(
            name=spec.name,
            handler=modify_placeholder,
            destructive=spec.destructive,
            description=spec.description,
            argument_model=spec.argument_model,
            precondition_kind=spec.precondition_kind,
        ))
    plan = enrich_plan(
        _plan(_step("report", ToolName.GENERATE_REPORT, {"output": "report.md"})),
        Workspace.from_path(tmp_path),
        registry,
    )
    database = AuditDatabase(f"sqlite:///{tmp_path / 'audit.db'}")

    report = _execute(plan, tmp_path, database=database, registry=registry)

    assert report.steps[0].status == "conflict"
    assert report.steps[0].result.error_code == ErrorCode.DESTINATION_STATE_CHANGED
    assert report.steps[0].result.data["conflict"]["workflow_id"] == report.workflow_id
    assert report.steps[0].result.data["conflict"]["step_id"] == "report"
    assert report.steps[0].result.data["conflict"]["tool_name"] == "generate_report"
    assert (tmp_path / "report.md").read_text(encoding="utf-8") == "user modified placeholder"
    assert database.get_undo_records(report.workflow_id) == []


def test_unchanged_move_copy_rename_archive_and_undo(tmp_path: Path) -> None:
    (tmp_path / "move.txt").write_text("move", encoding="utf-8")
    (tmp_path / "copy.txt").write_text("copy", encoding="utf-8")
    (tmp_path / "rename.txt").write_text("rename", encoding="utf-8")
    steps = [
        _step("move", ToolName.MOVE_FILE, {"source": "move.txt", "destination": "moved.txt"}),
        _step("copy", ToolName.COPY_FILE, {"source": "copy.txt", "destination": "copied.txt"}),
        _step("rename", ToolName.RENAME_FILE, {"source": "rename.txt", "new_name": "renamed.txt"}),
        _step("archive", ToolName.CREATE_ZIP, {"sources": ["copy.txt"], "output": "bundle.zip"}),
    ]
    plan = enrich_plan(_plan(*steps), Workspace.from_path(tmp_path), build_registry())
    database = AuditDatabase(f"sqlite:///{tmp_path / 'audit.db'}")

    report = _execute(plan, tmp_path, database=database)
    undo = undo_workflow(database, report.workflow_id, True, "undo-normal")

    assert report.status == "completed"
    assert report.completed == 4
    assert undo.failed == 0
    assert (tmp_path / "move.txt").read_text(encoding="utf-8") == "move"
    assert (tmp_path / "rename.txt").read_text(encoding="utf-8") == "rename"
    assert (tmp_path / "copy.txt").read_text(encoding="utf-8") == "copy"
    assert not (tmp_path / "moved.txt").exists()
    assert not (tmp_path / "renamed.txt").exists()


def test_partial_conflict_preserves_first_step_undo(tmp_path: Path) -> None:
    (tmp_path / "first.txt").write_text("first", encoding="utf-8")
    (tmp_path / "second.txt").write_text("second", encoding="utf-8")
    plan = enrich_plan(
        _plan(
            _step("first", ToolName.MOVE_FILE, {"source": "first.txt", "destination": "first_moved.txt"}),
            _step("second", ToolName.MOVE_FILE, {"source": "second.txt", "destination": "second_moved.txt"}),
        ),
        Workspace.from_path(tmp_path),
        build_registry(),
    )
    (tmp_path / "second.txt").write_text("user changed second", encoding="utf-8")
    database = AuditDatabase(f"sqlite:///{tmp_path / 'audit.db'}")

    report = _execute(plan, tmp_path, database=database)
    undo = undo_workflow(database, report.workflow_id, True, "undo-partial")

    assert report.status == "partially_completed"
    assert [step.status for step in report.steps] == ["completed", "conflict"]
    assert len(database.get_undo_records(report.workflow_id)) == 1
    assert undo.status == "fully_undone"
    assert (tmp_path / "first.txt").read_text(encoding="utf-8") == "first"
    assert (tmp_path / "second.txt").read_text(encoding="utf-8") == "user changed second"
    assert not (tmp_path / "second_moved.txt").exists()


def test_batch_race_preserves_partial_metrics_and_undo(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "a.txt").write_text("first", encoding="utf-8")
    (tmp_path / "b.txt").write_text("second", encoding="utf-8")
    plan = enrich_plan(
        _plan(_step("sort", ToolName.SORT_BY_EXTENSION, {"path": "."})),
        Workspace.from_path(tmp_path),
        build_registry(),
    )
    original_move = file_tools._move_no_overwrite
    attempts = 0

    def fail_second(source: Path, destination: Path, expected_hash: str | None) -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 2:
            raise AppError(
                ErrorCode.SOURCE_STATE_CHANGED,
                category="precondition",
                details={"relative_path": "b.txt"},
                recoverable=True,
            )
        original_move(source, destination, expected_hash)

    monkeypatch.setattr(file_tools, "_move_no_overwrite", fail_second)
    database = AuditDatabase(f"sqlite:///{tmp_path / 'audit.db'}")

    report = _execute(plan, tmp_path, database=database)
    records = database.get_undo_records(report.workflow_id)
    undo = undo_workflow(database, report.workflow_id, True, "batch-race-undo")

    assert report.status == "partially_completed"
    assert report.steps[0].status == "conflict"
    assert report.steps[0].result.data["conflict"]["mutation_performed"] is True
    assert report.metrics.files_moved == 1
    assert sum(record.action_type == "restore_move" for record in records) == 1
    assert sum(record.action_type == "remove_empty_folder" for record in records) == 1
    assert undo.status == "fully_undone"
    assert (tmp_path / "a.txt").exists()
    assert (tmp_path / "b.txt").exists()


def test_plan_snapshot_rejects_hash_tampering_removal_and_stale_revision(tmp_path: Path) -> None:
    (tmp_path / "source.txt").write_text("approved", encoding="utf-8")
    workspace = Workspace.from_path(tmp_path)
    registry = build_registry()
    plan = enrich_plan(
        _plan(_step("move", ToolName.MOVE_FILE, {"source": "source.txt", "destination": "moved.txt"})),
        workspace,
        registry,
    )
    database = AuditDatabase(f"sqlite:///{tmp_path / 'audit.db'}")
    database.save_plan_snapshot(plan, str(workspace.root))
    token, _ = database.approve_plan_snapshot(plan, str(workspace.root))
    source_precondition = plan.steps[0].preconditions[0]
    altered_state = source_precondition.state.model_copy(update={"sha256": "0" * 64})
    altered_step = plan.steps[0].model_copy(update={
        "preconditions": [source_precondition.model_copy(update={"state": altered_state}), *plan.steps[0].preconditions[1:]],
    })
    tampered = plan.model_copy(update={"steps": [altered_step]})
    removed = plan.model_copy(update={"steps": [plan.steps[0].model_copy(update={"preconditions": []})]})

    assert database.validate_plan_snapshot(tampered, str(workspace.root), token, require_approval=True) == "integrity"
    assert database.validate_plan_snapshot(removed, str(workspace.root), token, require_approval=True) == "integrity"
    reopened = AuditDatabase(f"sqlite:///{tmp_path / 'audit.db'}")
    assert reopened.validate_plan_snapshot(plan, str(workspace.root), token, require_approval=True) is None

    refreshed = enrich_plan(plan, workspace, registry, plan_id=plan.plan_id, revision=plan.revision + 1)
    database.save_plan_snapshot(refreshed, str(workspace.root))
    assert database.validate_plan_snapshot(plan, str(workspace.root), token, require_approval=True) == "approval"
    assert database.validate_plan_snapshot(refreshed, str(workspace.root), None, require_approval=True) == "approval"


def test_snapshot_error_reasons_have_distinct_safe_codes() -> None:
    expected = {
        "approval": ErrorCode.PLAN_APPROVAL_REQUIRED,
        "missing": ErrorCode.PLAN_SNAPSHOT_MISSING,
        "stale": ErrorCode.PLAN_REVISION_STALE,
        "workspace": ErrorCode.PLAN_WORKSPACE_MISMATCH,
        "integrity": ErrorCode.PLAN_INTEGRITY_MISMATCH,
    }

    for reason, code in expected.items():
        error = _snapshot_error(reason)
        assert error.code == code
        assert error.status_code == 409
        assert error.details == {"snapshot_reason": reason}
        assert error.user_message


def test_execution_snapshot_uses_backend_stored_plan_not_browser_payload(tmp_path: Path) -> None:
    workspace = Workspace.from_path(tmp_path)
    plan = enrich_plan(
        _plan(_step("write", ToolName.WRITE_TEXT_FILE, {"path": "note.txt", "content": "i like pizza"})),
        workspace,
        build_registry(),
    )
    database = AuditDatabase(f"sqlite:///{tmp_path / 'audit.db'}")
    database.save_plan_snapshot(plan, str(workspace.root))

    tampered_step = plan.steps[0].model_copy(update={
        "arguments": {"path": "note.txt", "content": "changed by client"},
    })
    tampered = plan.model_copy(update={"steps": [tampered_step]})
    tampered_request = ExecuteRequest(workspace=str(workspace.root), plan=tampered, dry_run=True)
    stored_plan, reason = _validate_execution_snapshot(database, tampered_request, workspace)

    assert reason is None
    assert stored_plan is not None
    assert stored_plan.steps[0].arguments["content"] == "i like pizza"

    database._write(lambda conn: conn.execute("DELETE FROM plan_snapshots WHERE plan_id = ?", (plan.plan_id,)))
    missing_plan, missing_reason = _validate_execution_snapshot(database, tampered_request, workspace)

    assert missing_plan is None
    assert missing_reason == "stale"


def test_plan_approval_uses_backend_stored_plan_not_browser_payload(tmp_path: Path) -> None:
    workspace = Workspace.from_path(tmp_path)
    plan = enrich_plan(
        _plan(_step("write", ToolName.WRITE_TEXT_FILE, {"path": "note.txt", "content": "i like pizza"})),
        workspace,
        build_registry(),
    )
    database = AuditDatabase(f"sqlite:///{tmp_path / 'audit.db'}")
    database.save_plan_snapshot(plan, str(workspace.root))
    tampered_step = plan.steps[0].model_copy(update={
        "arguments": {"path": "note.txt", "content": "changed by browser"},
    })
    tampered = plan.model_copy(update={"steps": [tampered_step]})

    stored_plan, token, approved_at = _approve_stored_snapshot(
        database,
        PlanApprovalRequest(workspace=str(workspace.root), plan=tampered),
        workspace,
    )

    assert token
    assert approved_at
    assert stored_plan.steps[0].arguments["content"] == "i like pizza"
    assert database.validate_plan_snapshot(stored_plan, str(workspace.root), token, require_approval=True) is None
    assert database.validate_plan_snapshot(tampered, str(workspace.root), token, require_approval=True) == "integrity"


def test_additive_migration_preserves_legacy_workflow_and_adds_snapshots(tmp_path: Path) -> None:
    database_path = tmp_path / "legacy.db"
    with sqlite3.connect(database_path) as connection:
        connection.execute(
            """CREATE TABLE workflows (
                id TEXT PRIMARY KEY,
                workspace TEXT NOT NULL,
                plan_json TEXT NOT NULL,
                report_json TEXT,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )"""
        )
        connection.execute(
            "INSERT INTO workflows (id, workspace, plan_json) VALUES (?, ?, ?)",
            ("legacy", str(tmp_path), _plan(_step(
                "read", ToolName.LIST_FILES, {"path": "."},
            )).model_dump_json()),
        )

    database = AuditDatabase(f"sqlite:///{database_path}")

    assert database.get_workflow_row("legacy") is not None
    with database.connect() as connection:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'",
            )
        }
    assert "plan_snapshots" in tables


def test_post_precondition_snapshot_hash_remains_compatible(tmp_path: Path) -> None:
    (tmp_path / "source.txt").write_text("approved", encoding="utf-8")
    workspace = Workspace.from_path(tmp_path)
    plan = enrich_plan(
        _plan(_step("move", ToolName.MOVE_FILE, {"source": "source.txt", "destination": "moved.txt"})),
        workspace,
        build_registry(),
    )
    historical = plan.model_copy(update={
        "planning_source": PlanningSource.OPENAI,
        "planner_metadata": PlannerMetadata(
            planning_source=PlanningSource.OPENAI,
            model="historical-model",
        ),
        "integrity_hash": None,
    })
    historical = historical.model_copy(update={"integrity_hash": legacy_plan_hash(historical)})
    database_url = f"sqlite:///{tmp_path / 'post-first-pass.db'}"
    database = AuditDatabase(database_url)
    database.save_plan_snapshot(historical, str(workspace.root))
    token, _ = database.approve_plan_snapshot(historical, str(workspace.root))

    reopened = AuditDatabase(database_url)
    assert reopened.validate_plan_snapshot(
        historical,
        str(workspace.root),
        token,
        require_approval=True,
    ) is None
    report = _execute(historical, tmp_path, database=reopened)
    assert report.status == "completed"
    assert (tmp_path / "moved.txt").read_text(encoding="utf-8") == "approved"


def test_integrity_hash_and_legacy_plan_cannot_execute(tmp_path: Path) -> None:
    (tmp_path / "source.txt").write_text("approved", encoding="utf-8")
    legacy = _plan(_step("move", ToolName.MOVE_FILE, {"source": "source.txt", "destination": "moved.txt"}))
    with pytest.raises(ExecutionError):
        _execute(legacy, tmp_path)

    enriched = enrich_plan(legacy, Workspace.from_path(tmp_path), build_registry())
    tampered = enriched.model_copy(update={"integrity_hash": "bad"})
    with pytest.raises(ExecutionError):
        _execute(tampered, tmp_path)
    assert (tmp_path / "source.txt").exists()


def test_sequential_output_uses_prior_approved_hash(tmp_path: Path) -> None:
    (tmp_path / "source.txt").write_text("approved chain", encoding="utf-8")
    plan = enrich_plan(
        _plan(
            _step("move", ToolName.MOVE_FILE, {"source": "source.txt", "destination": "moved.txt"}),
            _step("copy", ToolName.COPY_FILE, {"source": "moved.txt", "destination": "copied.txt"}, dependencies=["move"]),
        ),
        Workspace.from_path(tmp_path),
        build_registry(),
    )
    source_hash = plan.steps[0].preconditions[0].state.sha256
    chained_hash = next(
        item.state.sha256 for item in plan.steps[1].preconditions if item.role == "input"
    )

    report = _execute(plan, tmp_path)

    assert source_hash == chained_hash
    assert report.status == "completed"
    assert (tmp_path / "copied.txt").read_text(encoding="utf-8") == "approved chain"


def test_dry_run_simulates_prior_outputs_without_weakening_real_execution(tmp_path: Path) -> None:
    (tmp_path / "source.txt").write_text("approved chain", encoding="utf-8")
    plan = enrich_plan(
        _plan(
            _step("folder", ToolName.CREATE_FOLDER, {"path": "Documents"}),
            _step(
                "move",
                ToolName.MOVE_FILE,
                {"source": "source.txt", "destination": "Documents/source.txt"},
                dependencies=["folder"],
            ),
        ),
        Workspace.from_path(tmp_path),
        build_registry(),
    )

    report = execute_workflow(
        plan,
        Workspace.from_path(tmp_path),
        build_registry(),
        None,
        True,
        [],
    )

    assert report.completed == 2
    assert report.conflicts == 0
    assert not (tmp_path / "Documents").exists()
    assert (tmp_path / "source.txt").exists()


def test_refresh_endpoint_recaptures_state_and_invalidates_approval(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database_path = tmp_path / "api.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database_path}")
    get_settings.cache_clear()
    try:
        (tmp_path / "source.txt").write_text("approved", encoding="utf-8")
        workspace = Workspace.from_path(tmp_path)
        plan = enrich_plan(
            _plan(_step("move", ToolName.MOVE_FILE, {"source": "source.txt", "destination": "moved.txt"})),
            workspace,
            build_registry(),
        )
        database = AuditDatabase(f"sqlite:///{database_path}")
        database.save_plan_snapshot(plan, str(workspace.root))
        approval = approve_plan(PlanApprovalRequest(workspace=str(tmp_path), plan=plan))
        old_token = approval.approval_token
        (tmp_path / "source.txt").write_text("changed state", encoding="utf-8")

        response = refresh_plan_state(PlanRefreshRequest(workspace=str(tmp_path), plan=plan))
        assert response.plan.revision == plan.revision + 1
        assert response.approval_required is True
        assert response.changed_paths[0].relative_path == "source.txt"

        with pytest.raises(AppError) as rejected:
            execute(ExecuteRequest(
                workspace=str(tmp_path),
                plan=response.plan,
                dry_run=False,
                confirmed_step_ids=["move"],
                approval_token=old_token,
            ))
        assert rejected.value.code == ErrorCode.PLAN_APPROVAL_REQUIRED
        assert (tmp_path / "source.txt").exists()
        assert not (tmp_path / "moved.txt").exists()
    finally:
        get_settings.cache_clear()
