from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from app.core.workspace import Workspace
from app.models.schemas import ErrorCode, ToolName, WorkflowPlan, WorkflowStep
from app.services.database import AuditDatabase
from app.services.executor import execute_workflow
from app.services.preconditions import enrich_plan
from app.services.undo import undo_workflow
from app.tools.file_tools import build_registry
from app.tools.registry import ToolRegistry, ToolSpec
from scripts.demo_workspace import reset_workspace


def _plan(step: WorkflowStep) -> WorkflowPlan:
    return WorkflowPlan(goal="Precondition safety demonstration", steps=[step])


def _step(tool: ToolName, arguments: dict[str, object], *, destructive: bool = False) -> WorkflowStep:
    return WorkflowStep(
        id="safety_step",
        tool=tool,
        arguments=arguments,
        description=f"Safely run {tool.value}",
        requires_confirmation=destructive,
        destructive=destructive,
    )


def _approve(plan: WorkflowPlan, workspace: Workspace, database: AuditDatabase) -> str:
    database.save_plan_snapshot(plan, str(workspace.root))
    token, _ = database.approve_plan_snapshot(plan, str(workspace.root))
    assert database.validate_plan_snapshot(plan, str(workspace.root), token, require_approval=True) is None
    return token


def _run(plan: WorkflowPlan, workspace: Workspace, database: AuditDatabase):
    return execute_workflow(
        plan,
        workspace,
        build_registry(),
        database,
        False,
        [step.id for step in plan.steps],
    )


def _modified_report_registry() -> ToolRegistry:
    original = build_registry()
    registry = ToolRegistry()
    for spec in original.specs():
        if spec.name != ToolName.GENERATE_REPORT:
            registry.register(spec)
            continue
        report_spec = spec

        def modify_placeholder(workspace: Workspace, args: dict[str, object], dry_run: bool):
            result = report_spec.handler(workspace, args, dry_run)
            if not dry_run:
                workspace.safe_path(str(result.data["output"])).write_text(
                    "synthetic user modification", encoding="utf-8",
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
    return registry


def main() -> int:
    checks: list[tuple[str, bool]] = []
    with tempfile.TemporaryDirectory(prefix="desktop-agent-preconditions-") as temporary:
        root = reset_workspace(Path(temporary) / "demo_workspace")
        workspace = Workspace.from_path(root)
        database = AuditDatabase(str(Path(temporary) / "safety.db"))
        registry = build_registry()

        changed_plan = enrich_plan(
            _plan(_step(
                ToolName.MOVE_FILE,
                {"source": "notes.txt", "destination": "moved_notes.txt"},
                destructive=True,
            )),
            workspace,
            registry,
        )
        old_token = _approve(changed_plan, workspace, database)
        (root / "notes.txt").write_text("synthetic user edit after approval\n", encoding="utf-8")
        conflict = _run(changed_plan, workspace, database)
        checks.append((
            "Changed source is blocked",
            conflict.conflicts == 1
            and conflict.steps[0].result.error_code in {ErrorCode.SOURCE_HASH_MISMATCH, ErrorCode.SOURCE_SIZE_MISMATCH}
            and (root / "notes.txt").exists()
            and not (root / "moved_notes.txt").exists(),
        ))

        refreshed = enrich_plan(
            changed_plan,
            workspace,
            registry,
            plan_id=changed_plan.plan_id,
            revision=changed_plan.revision + 1,
        )
        database.save_plan_snapshot(refreshed, str(workspace.root))
        checks.append((
            "Refresh resets approval",
            database.validate_plan_snapshot(refreshed, str(workspace.root), old_token, require_approval=True) == "approval",
        ))
        _approve(refreshed, workspace, database)
        completed = _run(refreshed, workspace, database)
        undo = undo_workflow(database, completed.workflow_id, True, "precondition-demo-undo")
        checks.append((
            "Refreshed plan executes and undo restores",
            completed.status == "completed"
            and undo.status == "fully_undone"
            and (root / "notes.txt").read_text(encoding="utf-8") == "synthetic user edit after approval\n",
        ))

        root = reset_workspace(root)
        workspace = Workspace.from_path(root)
        destination_plan = enrich_plan(
            _plan(_step(ToolName.COPY_FILE, {"source": "notes.txt", "destination": "new_copy.txt"})),
            workspace,
            registry,
        )
        (root / "new_copy.txt").write_text("synthetic user destination\n", encoding="utf-8")
        destination = _run(destination_plan, workspace, AuditDatabase(str(Path(temporary) / "destination.db")))
        checks.append((
            "Destination appearance is blocked",
            destination.steps[0].result.error_code == ErrorCode.DESTINATION_NOW_EXISTS
            and (root / "new_copy.txt").read_text(encoding="utf-8") == "synthetic user destination\n",
        ))

        root = reset_workspace(root)
        workspace = Workspace.from_path(root)
        symlink_plan = enrich_plan(
            _plan(_step(
                ToolName.MOVE_FILE,
                {"source": "notes.txt", "destination": "moved_notes.txt"},
                destructive=True,
            )),
            workspace,
            registry,
        )
        (root / "notes.txt").unlink()
        (root / "notes.txt").symlink_to(root / "untouched" / "keep_me.txt")
        symlink = _run(symlink_plan, workspace, AuditDatabase(str(Path(temporary) / "symlink.db")))
        checks.append((
            "Symlink substitution is blocked",
            symlink.steps[0].result.error_code == ErrorCode.SOURCE_BECAME_SYMLINK
            and (root / "notes.txt").is_symlink(),
        ))

        root = reset_workspace(root)
        workspace = Workspace.from_path(root)
        duplicate_plan = enrich_plan(
            _plan(_step(
                ToolName.MOVE_DUPLICATES_TO_TRASH,
                {"path": ".", "extensions": [".txt"]},
                destructive=True,
            )),
            workspace,
            registry,
        )
        (root / "notes_copy.txt").write_text("synthetic duplicate changed after detection\n", encoding="utf-8")
        duplicate = _run(duplicate_plan, workspace, AuditDatabase(str(Path(temporary) / "duplicate.db")))
        checks.append((
            "Changed duplicate is not moved",
            duplicate.conflicts == 1 and (root / "notes_copy.txt").exists(),
        ))

        root = reset_workspace(root)
        workspace = Workspace.from_path(root)
        report_registry = _modified_report_registry()
        report_plan = enrich_plan(
            _plan(_step(ToolName.GENERATE_REPORT, {"output": "report.md"})),
            workspace,
            report_registry,
        )
        report = execute_workflow(
            report_plan,
            workspace,
            report_registry,
            AuditDatabase(str(Path(temporary) / "report.db")),
            False,
            [],
        )
        checks.append((
            "Modified report placeholder is preserved",
            report.conflicts == 1
            and (root / "report.md").read_text(encoding="utf-8") == "synthetic user modification",
        ))

    for name, passed in checks:
        print(f"{'PASS' if passed else 'FAIL'}: {name}")
    print(f"Precondition safety demo: {'PASS' if all(value for _, value in checks) else 'FAIL'}")
    return 0 if all(value for _, value in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
