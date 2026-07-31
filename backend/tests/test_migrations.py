from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

from app.core.config import Settings
from app.models.schemas import ToolName, WorkflowPlan, WorkflowStep
from app.services.database import CURRENT_SCHEMA_VERSION, AuditDatabase
from app.services.local_ai_settings import effective_settings


def _historical_plan() -> WorkflowPlan:
    return WorkflowPlan(
        goal="Historical local workflow",
        planning_source="openai",
        steps=[WorkflowStep(
            id="inspect",
            tool=ToolName.LIST_FILES,
            arguments={"path": "."},
            description="Inspect files.",
        )],
    )


def test_empty_database_records_current_schema_and_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "empty.db"
    first = AuditDatabase(str(path))
    assert first.schema_version() == CURRENT_SCHEMA_VERSION
    second = AuditDatabase(str(path))
    assert second.schema_version() == CURRENT_SCHEMA_VERSION


def test_precondition_era_database_preserves_history_approval_and_undo(
    tmp_path: Path,
) -> None:
    path = tmp_path / "post-first-pass.db"
    plan = _historical_plan()
    now = datetime.now(timezone.utc).isoformat()
    with sqlite3.connect(path) as connection:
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
            ("historical", str(tmp_path), plan.model_dump_json()),
        )
        connection.execute(
            """CREATE TABLE plan_snapshots (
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
            )"""
        )
        connection.execute(
            """INSERT INTO plan_snapshots
            (plan_id, revision, workspace, plan_json, integrity_hash, status, approval_token, created_at, approved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            ("approved-plan", 1, str(tmp_path), plan.model_dump_json(), "legacy-integrity", "approved", "legacy-token", now, now),
        )
        connection.execute(
            """CREATE TABLE undo_records (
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
                undone_at TEXT
            )"""
        )
        connection.execute(
            """INSERT INTO undo_records
            (workflow_id, step_id, step_order, action_order, action_type, original_path, resulting_path, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            ("historical", "inspect", 1, 1, "restore_move", "a.txt", "b.txt", now),
        )

    database = AuditDatabase(str(path))
    assert database.schema_version() == CURRENT_SCHEMA_VERSION
    detail = database.get_detail("historical")
    assert detail is not None
    assert detail.plan.planning_source.value == "openai"
    with database.connect() as connection:
        snapshot = connection.execute(
            "SELECT integrity_hash, approval_token, status FROM plan_snapshots WHERE plan_id = ?",
            ("approved-plan",),
        ).fetchone()
        undo = connection.execute(
            "SELECT original_path, resulting_path, status FROM undo_records WHERE workflow_id = ?",
            ("historical",),
        ).fetchone()
    assert tuple(snapshot) == ("legacy-integrity", "legacy-token", "approved")
    assert tuple(undo) == ("a.txt", "b.txt", "pending")


def test_invalid_third_pass_settings_survive_migration_without_breaking_startup(
    tmp_path: Path,
) -> None:
    path = tmp_path / "post-third-pass.db"
    with sqlite3.connect(path) as connection:
        connection.execute(
            """CREATE TABLE local_ai_settings (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                schema_version INTEGER NOT NULL,
                settings_json TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )"""
        )
        connection.execute(
            "INSERT INTO local_ai_settings VALUES (1, 1, ?, ?)",
            (
                json.dumps({
                    "schema_version": 1,
                    "ollama_enabled": True,
                    "base_url": "https://remote.invalid",
                    "deterministic_fallback_enabled": True,
                    "request_timeout_seconds": -1,
                    "keep_alive": "invalid",
                    "temperature": 0,
                }),
                datetime.now(timezone.utc).isoformat(),
            ),
        )

    database = AuditDatabase(str(path))
    settings = Settings(database_url=str(path))
    effective = effective_settings(settings)
    assert database.schema_version() == CURRENT_SCHEMA_VERSION
    assert effective.ollama_base_url == "http://127.0.0.1:11434"
    assert database.load_local_ai_settings() is not None
