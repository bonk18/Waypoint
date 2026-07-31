from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest
from starlette.exceptions import HTTPException as StarletteHTTPException
from pypdf import PdfWriter

from app.core.config import Settings
from app.core.errors import AppError
from app.core.workspace import Workspace, WorkspaceError
from app.main import http_error_handler, unexpected_error_handler
from app.models.schemas import ErrorCode, OllamaHealth, OllamaModelInfo, ToolName, WorkflowPlan, WorkflowStep
from app.providers.base import ProviderPlanResult
from app.providers.ollama import OllamaProviderError
from app.services.database import AuditDatabase
from app.services.database import _db_path
from app.services.documents import (
    DocumentError,
    atomic_write_text,
    extract_pdf,
    split_chunks,
)
from app.services.executor import execute_workflow
from app.services.undo import undo_workflow
from app.tools.file_tools import build_registry
from app.tools.registry import ToolRegistry, ToolSpec
from scripts.demo_workspace import synthetic_pdf
from backend.tests.helpers import enriched_plan


def valid_pdf(path: Path, repeat: int = 1) -> None:
    path.write_bytes(synthetic_pdf(
        "Synthetic Reliability Study",
        [
            ("Abstract", "This synthetic document evaluates safe failure handling."),
            ("Methods", "Typed errors and atomic writes were tested repeatedly."),
            ("Results", "Completed actions remained auditable and reversible." * repeat),
            ("Limitations", "The document contains only synthetic evidence."),
        ],
        repeat_results=repeat,
    ))


class FakeSummaryProvider:
    def __init__(self, invalid_responses: int = 0, timeout: bool = False) -> None:
        self.calls = 0
        self.invalid_responses = invalid_responses
        self.timeout = timeout

    async def health_check(self) -> OllamaHealth:
        return OllamaHealth(
            available=True,
            base_url="http://127.0.0.1:11434",
            version="test",
        )

    async def list_models(self) -> list[OllamaModelInfo]:
        return [OllamaModelInfo(name="local-test:8b")]

    async def summarize(self, request) -> ProviderPlanResult:
        self.calls += 1
        if self.timeout:
            raise OllamaProviderError(ErrorCode.OLLAMA_TIMEOUT, retryable=True)
        if self.calls <= self.invalid_responses:
            payload = {"unknown": "invalid"}
        elif "main_points" in request.json_schema.get("properties", {}):
            payload = {
                "main_points": ["Typed failures are recorded."],
                "facts": ["The source is synthetic."],
                "methods": [],
                "findings": [],
                "limitations": ["Synthetic evidence only."],
                "open_questions": [],
            }
        else:
            payload = {
                "title": "Synthetic Reliability Study",
                "executive_summary": "A grounded synthetic summary.",
                "key_points": ["Typed failures are recorded."],
                "methods": [],
                "findings": [],
                "limitations": ["The source is synthetic."],
                "action_items": [],
                "open_questions": [],
            }
        text = json.dumps(payload)
        return ProviderPlanResult(
            model=request.model,
            response_text=text,
            duration_ms=1,
            response_character_count=len(text),
        )


def test_structured_error_serialization_and_unexpected_sanitization() -> None:
    error = AppError(ErrorCode.FILE_NOT_FOUND, category="filesystem", details={"relative": "missing.txt"})
    payload = error.detail().model_dump(mode="json")
    assert payload["code"] == "FILE_NOT_FOUND"
    assert payload["correlation_id"]
    response = asyncio.run(unexpected_error_handler(None, RuntimeError("secret traceback payload")))  # type: ignore[arg-type]
    body = json.loads(response.body)
    assert body["error"]["code"] == "INTERNAL_ERROR"
    assert body["error"]["correlation_id"]
    assert "secret" not in json.dumps(body)


def test_api_errors_use_consistent_contract_without_tracebacks() -> None:
    missing = asyncio.run(http_error_handler(None, StarletteHTTPException(404, "Workflow not found")))  # type: ignore[arg-type]
    unexpected = asyncio.run(unexpected_error_handler(None, RuntimeError("secret provider payload and traceback")))  # type: ignore[arg-type]
    assert missing.status_code == 404
    assert json.loads(missing.body)["error"]["code"] == "WORKFLOW_NOT_FOUND"
    assert unexpected.status_code == 500
    body = json.loads(unexpected.body)
    assert body["error"]["code"] == "INTERNAL_ERROR"
    assert body["error"]["correlation_id"]
    assert "secret" not in unexpected.body.decode()


def test_missing_and_invalid_workspace(tmp_path: Path) -> None:
    with pytest.raises(WorkspaceError, match="does not exist"):
        Workspace.from_path(tmp_path / "missing")
    file_path = tmp_path / "file.txt"
    file_path.write_text("not a directory", encoding="utf-8")
    with pytest.raises(WorkspaceError, match="not a directory"):
        Workspace.from_path(file_path)


def test_corrupt_encrypted_and_image_only_pdf_fail_safely(tmp_path: Path) -> None:
    workspace = Workspace.from_path(tmp_path)
    (tmp_path / "corrupt.pdf").write_bytes(b"not a pdf")
    with pytest.raises(DocumentError) as corrupt:
        extract_pdf(workspace, "corrupt.pdf", Settings())
    assert corrupt.value.code == ErrorCode.PDF_EXTRACTION_FAILED

    writer = PdfWriter()
    writer.add_blank_page(width=100, height=100)
    writer.encrypt("secret")
    with (tmp_path / "encrypted.pdf").open("wb") as handle:
        writer.write(handle)
    with pytest.raises(DocumentError) as encrypted:
        extract_pdf(workspace, "encrypted.pdf", Settings())
    assert encrypted.value.code == ErrorCode.PDF_EXTRACTION_FAILED

    blank = PdfWriter()
    blank.add_blank_page(width=100, height=100)
    with (tmp_path / "image_only.pdf").open("wb") as handle:
        blank.write(handle)
    extraction = extract_pdf(workspace, "image_only.pdf", Settings())
    assert extraction.quality_classification == "unusable"
    assert extraction.ocr_required
    assert not extraction.summarization_safe


def test_low_quality_and_oversized_pdf_classification(tmp_path: Path) -> None:
    valid_pdf(tmp_path / "short.pdf", repeat=4)
    workspace = Workspace.from_path(tmp_path)
    extraction = extract_pdf(workspace, "short.pdf", Settings())
    assert extraction.quality_classification in {"good", "low"}
    with pytest.raises(DocumentError) as oversized:
        extract_pdf(workspace, "short.pdf", Settings(document_max_pdf_bytes=1024))
    assert oversized.value.code == ErrorCode.SUMMARY_INPUT_TOO_LARGE


def test_chunk_boundaries_and_limit() -> None:
    chunks = split_chunks("Paragraph one. " * 100, 200, 20)
    assert all(0 < len(chunk) <= 200 for chunk in chunks)
    assert "".join(chunks).replace(" ", "")
    with pytest.raises(DocumentError) as error:
        split_chunks("x" * 2000, 100, 2)
    assert error.value.code == ErrorCode.SUMMARY_INPUT_TOO_LARGE


def test_ollama_multi_chunk_summary_and_repair_metadata(tmp_path: Path) -> None:
    valid_pdf(tmp_path / "paper.pdf", repeat=10)
    client = FakeSummaryProvider(invalid_responses=1)
    settings = Settings(
        ollama_summarizer_model="local-test:8b", summary_chunk_characters=500, summary_max_chunks=20,
        summary_max_provider_requests=30,
    )
    result = build_registry(settings, client).get(ToolName.SUMMARIZE_DOCUMENT).handler(
        Workspace.from_path(tmp_path), {"source": "paper.pdf", "output": "summary.md"}, False,
    )
    metadata = result.data["summary_metadata"]
    assert result.ok
    assert metadata["mode"] == "ollama"
    assert metadata["chunk_count"] > 1
    assert metadata["repair_count"] == 1
    assert metadata["provider_request_count"] == client.calls
    assert "Generated by: Local: local-test:8b" in (tmp_path / "summary.md").read_text(encoding="utf-8")


def test_provider_failure_uses_labeled_fallback_without_duplicate_output(tmp_path: Path) -> None:
    valid_pdf(tmp_path / "paper.pdf")
    client = FakeSummaryProvider(timeout=True)
    settings = Settings(ollama_summarizer_model="local-test:8b")
    result = build_registry(settings, client).get(ToolName.SUMMARIZE_DOCUMENT).handler(
        Workspace.from_path(tmp_path), {"source": "paper.pdf", "output": "summary.md"}, False,
    )
    assert result.ok
    assert result.data["summary_metadata"]["mode"] == "deterministic_fallback"
    assert result.data["summary_metadata"]["fallback_reason"]
    assert result.data["summary_metadata"]["provider_request_count"] == client.calls == 1
    assert list(tmp_path.glob("summary*.md")) == [tmp_path / "summary.md"]


def test_deterministic_fallback_metadata_and_output_conflict(tmp_path: Path) -> None:
    valid_pdf(tmp_path / "paper.pdf")
    (tmp_path / "summary.md").write_text("user data", encoding="utf-8")
    registry = build_registry(Settings())
    plan = enriched_plan(WorkflowPlan(goal="Summarize", steps=[
        WorkflowStep(id="summary", tool=ToolName.SUMMARIZE_DOCUMENT, arguments={"source": "paper.pdf", "output": "summary.md"}, description="Summarize"),
    ]), tmp_path, registry)
    report = execute_workflow(plan, Workspace.from_path(tmp_path), registry, None, False, [])
    result = report.steps[0].result
    assert result.ok
    assert result.data["summary_metadata"]["mode"] == "deterministic_fallback"
    assert (tmp_path / "summary.md").read_text(encoding="utf-8") == "user data"
    assert (tmp_path / "summary_1.md").is_file()


def test_atomic_write_cleans_temporary_file_on_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.documents as documents

    def fail_link(_: Path, __: Path) -> None:
        raise OSError("simulated interrupted write")

    monkeypatch.setattr(documents.os, "link", fail_link)
    with pytest.raises(OSError):
        atomic_write_text(tmp_path / "summary.md", "content")
    assert not (tmp_path / "summary.md").exists()
    assert not list(tmp_path.glob(".summary.md.*.tmp"))


def test_partial_failure_preserves_metrics_undo_and_dependency_skip(tmp_path: Path) -> None:
    (tmp_path / "source.txt").write_text("content", encoding="utf-8")
    (tmp_path / "missing.txt").write_text("will disappear", encoding="utf-8")
    workspace = Workspace.from_path(tmp_path)
    plan = WorkflowPlan(goal="Partial", steps=[
        WorkflowStep(id="move", tool=ToolName.MOVE_FILE, arguments={"source": "source.txt", "destination": "moved.txt"}, description="Move source", requires_confirmation=True, destructive=True),
        WorkflowStep(id="missing", tool=ToolName.MOVE_FILE, arguments={"source": "missing.txt", "destination": "never.txt"}, description="Missing source", requires_confirmation=True, destructive=True),
        WorkflowStep(id="dependent", tool=ToolName.COPY_FILE, arguments={"source": "moved.txt", "destination": "copy.txt"}, description="Dependent copy", dependencies=["missing"]),
    ])
    plan = enriched_plan(plan, tmp_path)
    (tmp_path / "missing.txt").unlink()
    database = AuditDatabase(str(tmp_path / "audit.db"))
    report = execute_workflow(plan, workspace, build_registry(), database, False, ["move", "missing"])
    assert report.status == "partially_completed"
    assert report.metrics.files_moved == 1
    assert report.steps[1].result.error_code == ErrorCode.SOURCE_MISSING
    assert report.steps[2].status == "skipped"
    assert database.get_undo_records(report.workflow_id)


def test_startup_recovery_marks_running_without_reexecution(tmp_path: Path) -> None:
    database = AuditDatabase(str(tmp_path / "audit.db"))
    plan = WorkflowPlan(goal="Recovery", steps=[WorkflowStep(id="one", tool=ToolName.LIST_FILES, arguments={"path": "."}, description="Inspect")])
    database.create_workflow("workflow", str(tmp_path), plan)
    database.log_step("workflow", "one", "list_files", "completed", {}, {"ok": True, "message": "done"})
    assert database.mark_running_interrupted() == 1
    detail = database.get_detail("workflow")
    assert detail is not None
    assert detail.status == "interrupted"
    assert detail.completed == 1
    assert detail.logs[0]["status"] == "completed"


def test_execution_and_undo_idempotency(tmp_path: Path) -> None:
    (tmp_path / "source.txt").write_text("content", encoding="utf-8")
    database = AuditDatabase(str(tmp_path / "audit.db"))
    plan = WorkflowPlan(goal="Idempotent", steps=[WorkflowStep(id="move", tool=ToolName.MOVE_FILE, arguments={"source": "source.txt", "destination": "moved.txt"}, description="Move", requires_confirmation=True, destructive=True)])
    plan = enriched_plan(plan, tmp_path)
    assert database.create_workflow("first", str(tmp_path), plan, idempotency_key="execution-key")
    assert not database.create_workflow("second", str(tmp_path), plan, idempotency_key="execution-key")
    assert database.workflow_for_idempotency("execution-key")["id"] == "first"  # type: ignore[index]

    report = execute_workflow(plan, Workspace.from_path(tmp_path), build_registry(), database, False, ["move"], workflow_id="first")
    first = undo_workflow(database, report.workflow_id, True, "undo-key-1")
    repeated = undo_workflow(database, report.workflow_id, True, "undo-key-1")
    assert repeated == first


def test_no_undo_record_after_failed_atomic_summary(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import app.services.documents as documents

    valid_pdf(tmp_path / "paper.pdf")
    monkeypatch.setattr(documents, "atomic_write_text", lambda *_: (_ for _ in ()).throw(OSError("write failed")))
    database = AuditDatabase(str(tmp_path / "audit.db"))
    plan = WorkflowPlan(goal="Summary", steps=[WorkflowStep(id="summary", tool=ToolName.SUMMARIZE_DOCUMENT, arguments={"source": "paper.pdf", "output": "summary.md"}, description="Summarize")])
    plan = enriched_plan(plan, tmp_path, build_registry(Settings()))
    report = execute_workflow(plan, Workspace.from_path(tmp_path), build_registry(Settings()), database, False, [])
    assert report.status == "failed"
    assert not database.get_undo_records(report.workflow_id)


def test_unexpected_tool_exception_is_sanitized(tmp_path: Path) -> None:
    registry = ToolRegistry()
    registry.register(ToolSpec(
        name=ToolName.LIST_FILES,
        handler=lambda *_: (_ for _ in ()).throw(RuntimeError("absolute /secret/path traceback")),
    ))
    plan = WorkflowPlan(goal="Fail safely", steps=[WorkflowStep(id="one", tool=ToolName.LIST_FILES, arguments={}, description="Inspect")])
    plan = enriched_plan(plan, tmp_path, registry)
    report = execute_workflow(plan, Workspace.from_path(tmp_path), registry, None, False, [])
    assert report.status == "failed"
    assert report.steps[0].result.error_code == ErrorCode.INTERNAL_ERROR
    assert "secret" not in report.steps[0].result.message


def test_database_write_failure_interrupts_after_preserving_completed_action(tmp_path: Path) -> None:
    class FailingLogDatabase(AuditDatabase):
        def log_step(self, *args: object, **kwargs: object) -> None:
            raise OSError("database connection string and secret path")

    (tmp_path / "source.txt").write_text("content", encoding="utf-8")
    database = FailingLogDatabase(str(tmp_path / "audit.db"))
    plan = WorkflowPlan(goal="Database failure", steps=[
        WorkflowStep(id="move", tool=ToolName.MOVE_FILE, arguments={"source": "source.txt", "destination": "moved.txt"}, description="Move", requires_confirmation=True, destructive=True),
        WorkflowStep(id="inspect", tool=ToolName.LIST_FILES, arguments={"path": "."}, description="Inspect"),
    ])
    plan = enriched_plan(plan, tmp_path)
    report = execute_workflow(plan, Workspace.from_path(tmp_path), build_registry(), database, False, ["move"])
    assert report.status == "interrupted"
    assert report.completed == 1
    assert report.steps[1].status == "cancelled"
    assert database.get_undo_records(report.workflow_id)


def test_duplicate_start_request_returns_existing_workflow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from fastapi import BackgroundTasks
    from app.api import routes

    settings = Settings(database_url=str(tmp_path / "audit.db"))
    monkeypatch.setattr(routes, "get_settings", lambda: settings)
    plan = enriched_plan(WorkflowPlan(goal="Inspect", steps=[WorkflowStep(id="one", tool=ToolName.LIST_FILES, arguments={"path": "."}, description="Inspect")]), tmp_path)
    AuditDatabase(settings.database_url).save_plan_snapshot(plan, str(tmp_path.resolve()))
    from app.models.schemas import ExecuteRequest
    request = ExecuteRequest(workspace=str(tmp_path), plan=plan, dry_run=True, idempotency_key="request-key-123")
    first_tasks = BackgroundTasks()
    first = routes.start_execution(request, first_tasks)
    second_tasks = BackgroundTasks()
    second = routes.start_execution(request, second_tasks)
    assert first["workflow_id"] == second["workflow_id"]
    assert len(first_tasks.tasks) == 1
    assert len(second_tasks.tasks) == 0


def test_default_sqlite_url_remains_relative() -> None:
    assert _db_path("sqlite:///./workflow_history.db") == Path("workflow_history.db")
    assert _db_path("sqlite:////tmp/workflow_history.db") == Path("/tmp/workflow_history.db")


def test_report_finalization_failure_recomputes_status_and_metrics(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.executor as executor

    monkeypatch.setattr(
        executor,
        "atomic_replace_text",
        lambda *_: (_ for _ in ()).throw(OSError("simulated finalization failure")),
    )
    plan = WorkflowPlan(goal="Report", steps=[
        WorkflowStep(
            id="report",
            tool=ToolName.GENERATE_REPORT,
            arguments={"output": "report.md"},
            description="Generate report",
        ),
    ])
    plan = enriched_plan(plan, tmp_path)
    result = execute_workflow(
        plan,
        Workspace.from_path(tmp_path),
        build_registry(),
        None,
        False,
        [],
    )
    assert result.status == "failed"
    assert result.failed == 1
    assert result.metrics.files_created == 0
    assert "- Failed: 1" in result.markdown_report
