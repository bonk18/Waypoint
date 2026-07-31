from __future__ import annotations

import json
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.models.schemas import (
    ExecutionReport,
    UndoRecord,
    WorkflowDetail,
    WorkflowHistoryItem,
    WorkflowPlan,
)

CURRENT_SCHEMA_VERSION = 4


def _db_path(database_url: str) -> Path:
    if database_url.startswith("sqlite:///"):
        value = database_url.removeprefix("sqlite:///")
        # Three slashes denote a relative SQLite path; four denote an absolute
        # path. urlparse() turns both forms into an absolute-looking path.
        return Path(value)
    return Path(database_url)


class AuditDatabase:
    """SQLite audit store with additive startup migrations for existing MVP data."""

    def __init__(self, database_url: str) -> None:
        self.path = _db_path(database_url)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._init()

    def connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=2.0)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        connection.execute("PRAGMA busy_timeout = 2000")
        return connection

    def _write(self, operation: Any, attempts: int = 3) -> Any:
        for attempt in range(1, attempts + 1):
            try:
                with self.connect() as conn:
                    return operation(conn)
            except sqlite3.OperationalError as exc:
                if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
                    raise
                if attempt == attempts:
                    raise
                time.sleep(0.04 * attempt)

    @staticmethod
    def _add_columns(conn: sqlite3.Connection, table: str, columns: dict[str, str]) -> None:
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, declaration in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")

    def _init(self) -> None:
        with self.connect() as conn:
            conn.execute(
                """CREATE TABLE IF NOT EXISTS schema_metadata (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    version INTEGER NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS workflows (
                    id TEXT PRIMARY KEY,
                    workspace TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    report_json TEXT,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            self._add_columns(
                conn,
                "workflows",
                {
                    "instruction": "TEXT NOT NULL DEFAULT ''",
                    "template_id": "TEXT",
                    "status": "TEXT NOT NULL DEFAULT 'running'",
                    "dry_run": "INTEGER NOT NULL DEFAULT 0",
                    "started_at": "TEXT",
                    "finished_at": "TEXT",
                    "duration_ms": "INTEGER NOT NULL DEFAULT 0",
                    "metrics_json": "TEXT NOT NULL DEFAULT '{}'",
                    "undo_status": "TEXT NOT NULL DEFAULT 'unavailable'",
                    "idempotency_key": "TEXT",
                    "error_json": "TEXT",
                },
            )
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_workflows_idempotency ON workflows(idempotency_key) WHERE idempotency_key IS NOT NULL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS action_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    status TEXT NOT NULL,
                    input_json TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            self._add_columns(
                conn,
                "action_logs",
                {
                    "description": "TEXT NOT NULL DEFAULT ''",
                    "started_at": "TEXT",
                    "finished_at": "TEXT",
                    "duration_ms": "INTEGER NOT NULL DEFAULT 0",
                    "attempt_count": "INTEGER NOT NULL DEFAULT 1",
                },
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS undo_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL,
                    step_id TEXT NOT NULL,
                    step_order INTEGER NOT NULL,
                    action_order INTEGER NOT NULL,
                    action_type TEXT NOT NULL,
                    original_path TEXT,
                    resulting_path TEXT NOT NULL,
                    file_hash_after TEXT,
                    eligible INTEGER NOT NULL DEFAULT 1,
                    status TEXT NOT NULL DEFAULT 'pending',
                    reason TEXT,
                    created_at TEXT NOT NULL,
                    undone_at TEXT,
                    FOREIGN KEY(workflow_id) REFERENCES workflows(id)
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS undo_runs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    workflow_id TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    idempotency_key TEXT,
                    FOREIGN KEY(workflow_id) REFERENCES workflows(id)
                )
                """
            )
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_undo_action_unique ON undo_records(workflow_id, step_id, action_type, resulting_path, action_order)")
            self._add_columns(conn, "undo_runs", {"idempotency_key": "TEXT"})
            conn.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_undo_idempotency ON undo_runs(workflow_id, idempotency_key) WHERE idempotency_key IS NOT NULL")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS plan_snapshots (
                    plan_id TEXT NOT NULL,
                    revision INTEGER NOT NULL,
                    workspace TEXT NOT NULL,
                    plan_json TEXT NOT NULL,
                    integrity_hash TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending_approval',
                    approval_token TEXT,
                    created_at TEXT NOT NULL,
                    approved_at TEXT,
                    PRIMARY KEY(plan_id, revision)
                )
                """
            )
            conn.execute(
                "CREATE UNIQUE INDEX IF NOT EXISTS idx_plan_approval_token ON plan_snapshots(approval_token) WHERE approval_token IS NOT NULL"
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS local_ai_settings (
                    id INTEGER PRIMARY KEY CHECK (id = 1),
                    schema_version INTEGER NOT NULL,
                    settings_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS local_model_validations (
                    model TEXT NOT NULL,
                    capability TEXT NOT NULL,
                    result_json TEXT NOT NULL,
                    validated_at TEXT NOT NULL,
                    PRIMARY KEY(model, capability)
                )"""
            )
            conn.execute(
                """CREATE TABLE IF NOT EXISTS app_state (
                    key TEXT PRIMARY KEY,
                    value_json TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )"""
            )
            conn.execute(
                """INSERT INTO schema_metadata (id, version, updated_at)
                VALUES (1, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    version=excluded.version,
                    updated_at=excluded.updated_at""",
                (CURRENT_SCHEMA_VERSION, datetime.now(timezone.utc).isoformat()),
            )

    def schema_version(self) -> int:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT version FROM schema_metadata WHERE id = 1"
            ).fetchone()
        return int(row["version"]) if row is not None else 0

    def load_local_ai_settings(self) -> dict[str, Any] | None:
        try:
            with self.connect() as conn:
                row = conn.execute("SELECT settings_json FROM local_ai_settings WHERE id = 1").fetchone()
        except sqlite3.OperationalError:
            return None
        if row is None:
            return None
        try:
            value = json.loads(row["settings_json"])
            return value if isinstance(value, dict) else None
        except (json.JSONDecodeError, TypeError):
            return None

    def save_local_ai_settings(self, settings: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._write(lambda conn: conn.execute(
            """INSERT INTO local_ai_settings (id, schema_version, settings_json, updated_at)
            VALUES (1, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET schema_version=excluded.schema_version,
            settings_json=excluded.settings_json, updated_at=excluded.updated_at""",
            (int(settings.get("schema_version", 1)), json.dumps(settings), now),
        ))

    def reset_local_ai_settings(self) -> None:
        self._write(lambda conn: conn.execute("DELETE FROM local_ai_settings WHERE id = 1"))

    def save_model_validation(self, model: str, capability: str, result: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._write(lambda conn: conn.execute(
            """INSERT INTO local_model_validations (model, capability, result_json, validated_at)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(model, capability) DO UPDATE SET
            result_json=excluded.result_json, validated_at=excluded.validated_at""",
            (model, capability, json.dumps(result), now),
        ))

    def model_validation(self, model: str | None, capability: str) -> dict[str, Any] | None:
        if not model:
            return None
        try:
            with self.connect() as conn:
                row = conn.execute(
                    "SELECT result_json FROM local_model_validations WHERE model = ? AND capability = ?",
                    (model, capability),
                ).fetchone()
        except sqlite3.OperationalError:
            return None
        return json.loads(row["result_json"]) if row else None

    def set_app_state(self, key: str, value: dict[str, Any]) -> None:
        now = datetime.now(timezone.utc).isoformat()
        self._write(lambda conn: conn.execute(
            """INSERT INTO app_state (key, value_json, updated_at) VALUES (?, ?, ?)
            ON CONFLICT(key) DO UPDATE SET value_json=excluded.value_json, updated_at=excluded.updated_at""",
            (key, json.dumps(value), now),
        ))

    def get_app_state(self, key: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_state WHERE key = ?", (key,)).fetchone()
        return json.loads(row["value_json"]) if row else None

    def save_plan_snapshot(self, plan: WorkflowPlan, workspace: str) -> None:
        if not plan.plan_id or not plan.integrity_hash or plan.revision < 1:
            raise ValueError("Enriched plan identity is required")
        now = datetime.now(timezone.utc).isoformat()

        def operation(conn: sqlite3.Connection) -> None:
            conn.execute(
                """INSERT INTO plan_snapshots
                (plan_id, revision, workspace, plan_json, integrity_hash, status, created_at)
                VALUES (?, ?, ?, ?, ?, 'pending_approval', ?)
                ON CONFLICT(plan_id, revision) DO UPDATE SET
                    workspace = excluded.workspace,
                    plan_json = excluded.plan_json,
                    integrity_hash = excluded.integrity_hash,
                    status = 'pending_approval',
                    approval_token = NULL,
                    approved_at = NULL""",
                (
                    plan.plan_id,
                    plan.revision,
                    workspace,
                    plan.model_dump_json(),
                    plan.integrity_hash,
                    now,
                ),
            )
            conn.execute(
                """UPDATE plan_snapshots SET status = 'superseded', approval_token = NULL
                WHERE plan_id = ? AND revision < ?""",
                (plan.plan_id, plan.revision),
            )

        self._write(operation)

    def get_plan_snapshot(self, plan_id: str, revision: int) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute(
                "SELECT * FROM plan_snapshots WHERE plan_id = ? AND revision = ?",
                (plan_id, revision),
            ).fetchone()

    def approve_plan_snapshot(self, plan: WorkflowPlan, workspace: str) -> tuple[str, datetime]:
        if not plan.plan_id:
            raise ValueError("Plan identity is missing")
        row = self.get_plan_snapshot(plan.plan_id, plan.revision)
        if row is None:
            raise ValueError("Plan revision was not found")
        if row["workspace"] != workspace or row["integrity_hash"] != plan.integrity_hash:
            raise ValueError("Plan snapshot does not match")
        stored = WorkflowPlan.model_validate_json(row["plan_json"])
        if stored.model_dump(mode="json") != plan.model_dump(mode="json"):
            raise ValueError("Plan snapshot was modified")
        if row["status"] == "approved" and row["approval_token"] and row["approved_at"]:
            return str(row["approval_token"]), datetime.fromisoformat(row["approved_at"])
        if row["status"] != "pending_approval":
            raise ValueError("Plan revision is no longer current")
        token = secrets.token_urlsafe(32)
        approved_at = datetime.now(timezone.utc)

        def operation(conn: sqlite3.Connection) -> None:
            conn.execute(
                """UPDATE plan_snapshots SET status = 'approved', approval_token = ?, approved_at = ?
                WHERE plan_id = ? AND revision = ? AND status = 'pending_approval'""",
                (token, approved_at.isoformat(), plan.plan_id, plan.revision),
            )

        self._write(operation)
        return token, approved_at

    def validate_plan_snapshot(
        self,
        plan: WorkflowPlan,
        workspace: str,
        approval_token: str | None,
        *,
        require_approval: bool,
    ) -> str | None:
        if not plan.plan_id:
            return "missing"
        row = self.get_plan_snapshot(plan.plan_id, plan.revision)
        if row is None:
            return "stale"
        if row["workspace"] != workspace:
            return "workspace"
        if row["integrity_hash"] != plan.integrity_hash:
            return "integrity"
        stored = WorkflowPlan.model_validate_json(row["plan_json"])
        if stored.model_dump(mode="json") != plan.model_dump(mode="json"):
            return "integrity"
        if require_approval and (
            row["status"] != "approved"
            or not approval_token
            or not secrets.compare_digest(str(row["approval_token"] or ""), approval_token)
        ):
            return "approval"
        return None

    def create_workflow(
        self,
        workflow_id: str,
        workspace: str,
        plan: WorkflowPlan,
        instruction: str = "",
        dry_run: bool = False,
        template_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        def operation(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute(
                """INSERT OR IGNORE INTO workflows
                (id, workspace, plan_json, instruction, template_id, status, dry_run, started_at, created_at, idempotency_key)
                VALUES (?, ?, ?, ?, ?, 'running', ?, ?, ?, ?)""",
                (workflow_id, workspace, plan.model_dump_json(), instruction, template_id, int(dry_run), now, now, idempotency_key),
            )
            return cursor.rowcount == 1
        return bool(self._write(operation))

    def workflow_for_idempotency(self, key: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM workflows WHERE idempotency_key = ?", (key,)).fetchone()

    def log_step(
        self,
        workflow_id: str,
        step_id: str,
        tool: str,
        status: str,
        input_data: dict[str, Any],
        result_data: dict[str, Any],
        description: str = "",
        started_at: datetime | None = None,
        finished_at: datetime | None = None,
        attempt_count: int = 1,
    ) -> None:
        duration_ms = 0
        if started_at and finished_at:
            duration_ms = max(0, int((finished_at - started_at).total_seconds() * 1000))
        def operation(conn: sqlite3.Connection) -> None:
            conn.execute(
                """INSERT INTO action_logs
                (workflow_id, step_id, tool, status, input_json, result_json, description, started_at, finished_at, duration_ms, attempt_count)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    workflow_id,
                    step_id,
                    tool,
                    status,
                    json.dumps(input_data),
                    json.dumps(result_data, default=str),
                    description,
                    started_at.isoformat() if started_at else None,
                    finished_at.isoformat() if finished_at else None,
                    duration_ms,
                    attempt_count,
                ),
            )
        self._write(operation)

    def save_report(self, report: ExecutionReport) -> None:
        def operation(conn: sqlite3.Connection) -> None:
            undo_count = conn.execute(
                "SELECT COUNT(*) FROM undo_records WHERE workflow_id = ? AND eligible = 1 AND status = 'pending'",
                (report.workflow_id,),
            ).fetchone()[0]
            undo_status = "available" if not report.dry_run and undo_count else "unavailable"
            conn.execute(
                """UPDATE workflows SET report_json = ?, status = ?, finished_at = ?, duration_ms = ?,
                metrics_json = ?, undo_status = ? WHERE id = ?""",
                (
                    report.model_dump_json(),
                    report.status,
                    report.finished_at.isoformat() if report.finished_at else None,
                    report.metrics.execution_duration_ms,
                    report.metrics.model_dump_json(),
                    undo_status,
                    report.workflow_id,
                ),
            )
        self._write(operation)

    def mark_terminal(self, workflow_id: str, status: str, error: dict[str, Any] | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        def operation(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE workflows SET status = ?, finished_at = ?, error_json = ? WHERE id = ?",
                (status, now, json.dumps(error) if error else None, workflow_id),
            )
        self._write(operation)

    def mark_running_interrupted(self) -> int:
        now = datetime.now(timezone.utc).isoformat()
        reason = json.dumps({
            "code": "WORKFLOW_INTERRUPTED",
            "message": "Backend restarted before the workflow reached a terminal state. Automatic resume is not supported.",
        })
        def operation(conn: sqlite3.Connection) -> int:
            cursor = conn.execute(
                "UPDATE workflows SET status = 'interrupted', finished_at = ?, error_json = ? WHERE status = 'running'",
                (now, reason),
            )
            stale_undos = conn.execute("SELECT id, workflow_id FROM undo_runs WHERE status = 'running'").fetchall()
            for undo in stale_undos:
                result = {
                    "workflow_id": undo["workflow_id"], "status": "unavailable",
                    "completed": 0, "skipped": 0, "failed": 0, "actions": [],
                }
                conn.execute(
                    "UPDATE undo_runs SET status = 'interrupted', result_json = ? WHERE id = ?",
                    (json.dumps(result), undo["id"]),
                )
            return cursor.rowcount
        return int(self._write(operation))

    def add_undo_record(
        self,
        workflow_id: str,
        step_id: str,
        step_order: int,
        action_order: int,
        action_type: str,
        resulting_path: str,
        original_path: str | None,
        file_hash_after: str | None,
        eligible: bool = True,
        reason: str | None = None,
    ) -> None:
        def operation(conn: sqlite3.Connection) -> None:
            conn.execute(
                """INSERT OR IGNORE INTO undo_records
                (workflow_id, step_id, step_order, action_order, action_type, original_path, resulting_path,
                 file_hash_after, eligible, reason, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    workflow_id,
                    step_id,
                    step_order,
                    action_order,
                    action_type,
                    original_path,
                    resulting_path,
                    file_hash_after,
                    int(eligible),
                    reason,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
        self._write(operation)

    def get_workflow_row(self, workflow_id: str) -> sqlite3.Row | None:
        with self.connect() as conn:
            return conn.execute("SELECT * FROM workflows WHERE id = ?", (workflow_id,)).fetchone()

    def list_history(self, limit: int = 50) -> list[WorkflowHistoryItem]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM workflows ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [self._history_item(row) for row in rows]

    def _history_item(self, row: sqlite3.Row) -> WorkflowHistoryItem:
        report = json.loads(row["report_json"]) if row["report_json"] else {}
        plan = json.loads(row["plan_json"])
        if not report:
            with self.connect() as conn:
                counts = conn.execute(
                    """SELECT
                    SUM(CASE WHEN status = 'completed' THEN 1 ELSE 0 END) completed,
                    SUM(CASE WHEN status = 'failed' THEN 1 ELSE 0 END) failed,
                    SUM(CASE WHEN status = 'conflict' THEN 1 ELSE 0 END) conflicts,
                    SUM(CASE WHEN status IN ('skipped', 'cancelled') THEN 1 ELSE 0 END) skipped
                    FROM action_logs WHERE workflow_id = ? AND tool NOT LIKE 'undo:%'""",
                    (row["id"],),
                ).fetchone()
            report = {
                "completed": counts["completed"] or 0,
                "failed": counts["failed"] or 0,
                "conflicts": counts["conflicts"] or 0,
                "skipped": counts["skipped"] or 0,
            }
        return WorkflowHistoryItem(
            workflow_id=row["id"],
            goal=report.get("goal") or plan.get("goal", "Workflow"),
            instruction=row["instruction"] or plan.get("goal", ""),
            workspace=row["workspace"],
            created_at=row["created_at"],
            finished_at=row["finished_at"],
            status=row["status"],
            completed=report.get("completed", 0),
            failed=report.get("failed", 0),
            conflicts=report.get("conflicts", 0),
            skipped=report.get("skipped", 0),
            duration_ms=row["duration_ms"] or 0,
            dry_run=bool(row["dry_run"]),
            undo_status=row["undo_status"],
        )

    def get_detail(self, workflow_id: str) -> WorkflowDetail | None:
        row = self.get_workflow_row(workflow_id)
        if row is None:
            return None
        with self.connect() as conn:
            logs = conn.execute("SELECT * FROM action_logs WHERE workflow_id = ? ORDER BY id", (workflow_id,)).fetchall()
        item = self._history_item(row)
        return WorkflowDetail(
            **item.model_dump(),
            plan=WorkflowPlan.model_validate_json(row["plan_json"]),
            report=ExecutionReport.model_validate_json(row["report_json"]) if row["report_json"] else None,
            logs=[
                {
                    "id": log["id"],
                    "step_id": log["step_id"],
                    "tool": log["tool"],
                    "status": log["status"],
                    "description": log["description"],
                    "input": json.loads(log["input_json"]),
                    "result": self._sanitized_log_result(log["result_json"]),
                    "started_at": log["started_at"] or log["created_at"],
                    "finished_at": log["finished_at"],
                    "duration_ms": log["duration_ms"],
                    "attempt_count": log["attempt_count"],
                }
                for log in logs
            ],
            terminal_error=json.loads(row["error_json"]) if row["error_json"] else None,
        )

    @staticmethod
    def _sanitized_log_result(serialized: str) -> dict[str, Any]:
        result = json.loads(serialized)
        if result.get("error"):
            result["error"] = "Additional internal diagnostics are available in server logs."
        return result

    def get_undo_records(self, workflow_id: str) -> list[UndoRecord]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM undo_records WHERE workflow_id = ? ORDER BY step_order DESC, action_order DESC, id DESC",
                (workflow_id,),
            ).fetchall()
        return [
            UndoRecord(
                id=row["id"], workflow_id=row["workflow_id"], step_id=row["step_id"],
                action_type=row["action_type"], original_path=row["original_path"], resulting_path=row["resulting_path"],
                file_hash_after=row["file_hash_after"], created_at=row["created_at"], eligible=bool(row["eligible"]),
                status=row["status"], reason=row["reason"],
            )
            for row in rows
        ]

    def update_undo_record(self, record_id: int, status: str, reason: str | None = None) -> None:
        undone_at = datetime.now(timezone.utc).isoformat() if status == "undone" else None
        def operation(conn: sqlite3.Connection) -> None:
            conn.execute(
                "UPDATE undo_records SET status = ?, reason = COALESCE(?, reason), undone_at = COALESCE(?, undone_at) WHERE id = ?",
                (status, reason, undone_at, record_id),
            )
        self._write(operation)

    def get_undo_run_by_key(self, workflow_id: str, idempotency_key: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT result_json FROM undo_runs WHERE workflow_id = ? AND idempotency_key = ?",
                (workflow_id, idempotency_key),
            ).fetchone()
        return json.loads(row["result_json"]) if row else None

    def claim_undo_run(self, workflow_id: str, idempotency_key: str) -> bool:
        now = datetime.now(timezone.utc).isoformat()
        def operation(conn: sqlite3.Connection) -> bool:
            cursor = conn.execute(
                "INSERT OR IGNORE INTO undo_runs (workflow_id, status, result_json, created_at, idempotency_key) VALUES (?, 'running', ?, ?, ?)",
                (workflow_id, json.dumps({"status": "running"}), now, idempotency_key),
            )
            return cursor.rowcount == 1
        return bool(self._write(operation))

    def save_undo_run(self, workflow_id: str, status: str, result: dict[str, Any], idempotency_key: str | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        def operation(conn: sqlite3.Connection) -> None:
            updated = 0
            if idempotency_key:
                updated = conn.execute(
                    "UPDATE undo_runs SET status = ?, result_json = ? WHERE workflow_id = ? AND idempotency_key = ?",
                    (status, json.dumps(result), workflow_id, idempotency_key),
                ).rowcount
            if not updated:
                conn.execute(
                    "INSERT INTO undo_runs (workflow_id, status, result_json, created_at, idempotency_key) VALUES (?, ?, ?, ?, ?)",
                    (workflow_id, status, json.dumps(result), now, idempotency_key),
                )
            conn.execute("UPDATE workflows SET undo_status = ? WHERE id = ?", (status, workflow_id))
        self._write(operation)
