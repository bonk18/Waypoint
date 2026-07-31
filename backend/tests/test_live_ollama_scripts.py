from __future__ import annotations

import asyncio
import json
import warnings
from types import SimpleNamespace
from typing import Any

from app.models.schemas import (
    ErrorCode,
    OllamaHealth,
    OllamaModelInfo,
    SummaryMode,
    WorkflowPlan,
    WorkflowStep,
)
from app.providers.base import ProviderPlanResult
from app.services.database import AuditDatabase
from app.services.documents import DocumentError, split_chunks
from app.services.planner import PlannerError
from app.core.config import Settings
from app.core.workspace import Workspace
from scripts import test_ollama_v01


class CountingProvider:
    def __init__(self) -> None:
        self.health_awaits = 0
        self.models_awaits = 0
        self.summary_awaits = 0

    async def health_check(self) -> OllamaHealth:
        self.health_awaits += 1
        return OllamaHealth(
            available=True,
            base_url="http://127.0.0.1:11434",
            version="test",
        )

    async def list_models(self) -> list[OllamaModelInfo]:
        self.models_awaits += 1
        return [OllamaModelInfo(name="local:8b")]

    async def summarize(self, request: Any) -> ProviderPlanResult:
        self.summary_awaits += 1
        payload = {
            "title": "Synthetic Summary",
            "executive_summary": "Synthetic local summary.",
            "key_points": [],
            "methods": [],
            "findings": [],
            "limitations": [],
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


class SummaryProvider(CountingProvider):
    async def summarize(self, request: Any) -> ProviderPlanResult:
        self.summary_awaits += 1
        if "main_points" in request.json_schema.get("properties", {}):
            payload = {
                "main_points": ["Synthetic local values were summarized."],
                "facts": ["No customer name is stated."],
                "methods": [],
                "findings": [],
                "limitations": [],
                "open_questions": [],
            }
        else:
            payload = {
                "title": "Synthetic Summary",
                "executive_summary": "Synthetic local summary.",
                "key_points": ["No customer name is stated."],
                "methods": [],
                "findings": [],
                "limitations": [],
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


def _summary_result(
    *,
    mode: SummaryMode = SummaryMode.OLLAMA,
    chunk_count: int = 1,
    provider_request_count: int = 1,
) -> tuple[SimpleNamespace, dict[str, object], list[object]]:
    report = SimpleNamespace(
        status="completed",
        steps=[SimpleNamespace(result=SimpleNamespace(error_code=None))],
    )
    metadata = {
        "mode": mode,
        "provider": "ollama",
        "model": "local:8b",
        "chunk_count": chunk_count,
        "provider_request_count": provider_request_count,
        "source_sha256": None,
    }
    return report, metadata, [SimpleNamespace()]


def _plan() -> WorkflowPlan:
    return WorkflowPlan(
        goal="Organize files",
        steps=[
            WorkflowStep(
                id="inspect",
                tool="list_files",
                arguments={"path": "."},
                description="Inspect files.",
            )
        ],
    )


def _args() -> SimpleNamespace:
    return SimpleNamespace(
        base_url="http://127.0.0.1:11434",
        planner_model="local:8b",
        summarizer_model="local:8b",
    )


def _script_settings(tmp_path) -> Settings:
    return Settings(
        database_url=str(tmp_path / "audit.db"),
        ollama_planner_model="local:8b",
        ollama_summarizer_model="local:8b",
        deterministic_fallback_enabled=False,
        summary_deterministic_fallback=False,
        summary_chunk_characters=800,
        summary_max_chunks=8,
        summary_max_provider_requests=10,
    )


def test_v01_fixture_sizing_respects_effective_configuration(tmp_path) -> None:
    settings = _script_settings(tmp_path)
    short = test_ollama_v01._short_fixture_text(settings)
    long = test_ollama_v01._fixture_text_for_chunks(settings, 3)
    oversized = test_ollama_v01._oversized_fixture_text(settings)

    short_chunks = split_chunks(short, settings.summary_chunk_characters, settings.summary_max_chunks)
    long_chunks = split_chunks(long, settings.summary_chunk_characters, settings.summary_max_chunks)

    assert len(short) < settings.summary_chunk_characters
    assert len(short_chunks) == 1
    assert settings.summary_chunk_characters < len(long)
    assert len(long) <= test_ollama_v01._chunkable_character_limit(settings)
    assert len(long_chunks) >= 2
    assert len(long_chunks) + 1 <= settings.summary_max_provider_requests
    assert len(oversized) > test_ollama_v01._chunkable_character_limit(settings)
    try:
        split_chunks(oversized, settings.summary_chunk_characters, settings.summary_max_chunks)
    except DocumentError as exc:
        assert exc.code == ErrorCode.SUMMARY_INPUT_TOO_LARGE
    else:
        raise AssertionError("Oversized fixture was not rejected by chunking")


def test_v01_short_summary_uses_one_provider_request_and_creates_undo(tmp_path) -> None:
    settings = _script_settings(tmp_path)
    (tmp_path / "notes.txt").write_text(test_ollama_v01._short_fixture_text(settings), encoding="utf-8")
    provider = SummaryProvider()
    report, metadata, undo_records = test_ollama_v01._run_summary_workflow(
        Workspace.from_path(tmp_path),
        settings,
        provider,
        AuditDatabase(str(tmp_path / "audit.db")),
        "notes.txt",
        "summary.md",
    )

    assert report.status == "completed"
    assert metadata["mode"] == SummaryMode.OLLAMA
    assert metadata["chunk_count"] == 1
    assert metadata["provider_request_count"] == 1
    assert provider.summary_awaits == 1
    assert (tmp_path / "summary.md").is_file()
    assert undo_records


def test_v01_supported_long_summary_chunks_combines_and_creates_undo(tmp_path) -> None:
    settings = _script_settings(tmp_path)
    text = test_ollama_v01._fixture_text_for_chunks(settings, 3)
    chunks = split_chunks(text, settings.summary_chunk_characters, settings.summary_max_chunks)
    (tmp_path / "long_notes.txt").write_text(text, encoding="utf-8")
    provider = SummaryProvider()
    report, metadata, undo_records = test_ollama_v01._run_summary_workflow(
        Workspace.from_path(tmp_path),
        settings,
        provider,
        AuditDatabase(str(tmp_path / "audit.db")),
        "long_notes.txt",
        "long.md",
    )

    assert report.status == "completed"
    assert metadata["mode"] == SummaryMode.OLLAMA
    assert metadata["provider"] == "ollama"
    assert metadata["model"] == "local:8b"
    assert metadata["chunk_count"] == len(chunks) > 1
    assert metadata["provider_request_count"] == len(chunks) + 1
    assert provider.summary_awaits == len(chunks) + 1
    assert (tmp_path / "long.md").is_file()
    assert undo_records


def test_v01_oversized_summary_rejected_before_provider_call_without_output_or_undo(tmp_path) -> None:
    settings = _script_settings(tmp_path)
    (tmp_path / "oversized_notes.txt").write_text(test_ollama_v01._oversized_fixture_text(settings), encoding="utf-8")
    provider = SummaryProvider()
    report, metadata, undo_records = test_ollama_v01._run_summary_workflow(
        Workspace.from_path(tmp_path),
        settings,
        provider,
        AuditDatabase(str(tmp_path / "audit.db")),
        "oversized_notes.txt",
        "oversized.md",
    )

    assert report.status == "failed"
    assert report.steps[0].result.error_code == ErrorCode.SUMMARY_INPUT_TOO_LARGE
    assert metadata == {}
    assert provider.health_awaits == 0
    assert provider.models_awaits == 0
    assert provider.summary_awaits == 0
    assert not (tmp_path / "oversized.md").exists()
    assert not list(tmp_path.glob(".oversized.md.*.tmp"))
    assert not undo_records


def test_v01_script_awaits_provider_health_and_runs_sync_summary_off_loop(monkeypatch) -> None:
    provider = CountingProvider()

    async def ai_status(settings, active_provider=None):
        return SimpleNamespace(
            available=True,
            selected_model="local:8b",
            selected_summarizer_model="local:8b",
            server_version="test",
        )

    async def installed_models(settings, active_provider=None):
        return [OllamaModelInfo(name="local:8b")]

    async def generate_plan(*args, **kwargs):
        return SimpleNamespace(plan=_plan())

    async def refine_plan(*args, **kwargs):
        return SimpleNamespace(plan=_plan())

    def run_summary_workflow(workspace, settings, active_provider, database, source, output):
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            pass
        else:
            raise AssertionError("summary workflow ran inside the script event loop")
        health = asyncio.run(active_provider.health_check())
        models = asyncio.run(active_provider.list_models())
        result = asyncio.run(active_provider.summarize(SimpleNamespace(model=models[0].name)))
        assert health.available
        (workspace.root / output).write_text(result.response_text, encoding="utf-8")
        source_hash = test_ollama_v01._file_sha256(workspace.root / source)
        chunk_count = 1 if source == "notes.txt" else 3
        return _summary_result(
            chunk_count=chunk_count,
            provider_request_count=1 if source == "notes.txt" else 4,
        )[0], {
            "mode": SummaryMode.OLLAMA,
            "provider": "ollama",
            "model": "local:8b",
            "chunk_count": chunk_count,
            "provider_request_count": 1 if source == "notes.txt" else 4,
            "source_sha256": source_hash,
        }, [SimpleNamespace()]

    def oversized_summary_workflow(workspace, settings, active_provider, database, source, output):
        if source == "oversized_notes.txt":
            return (
                SimpleNamespace(
                    status="failed",
                    steps=[SimpleNamespace(result=SimpleNamespace(error_code=ErrorCode.SUMMARY_INPUT_TOO_LARGE))],
                ),
                {},
                [],
            )
        return run_summary_workflow(workspace, settings, active_provider, database, source, output)

    monkeypatch.setattr(test_ollama_v01, "ai_status", ai_status)
    monkeypatch.setattr(test_ollama_v01, "installed_models", installed_models)
    monkeypatch.setattr(test_ollama_v01, "provider_for", lambda settings: provider)
    monkeypatch.setattr(test_ollama_v01, "generate_plan", generate_plan)
    monkeypatch.setattr(test_ollama_v01, "refine_plan", refine_plan)
    monkeypatch.setattr(test_ollama_v01, "_run_summary_workflow", oversized_summary_workflow)

    with warnings.catch_warnings():
        warnings.simplefilter("error", RuntimeWarning)
        code = asyncio.run(test_ollama_v01.run(_args()))

    assert code == 0
    assert provider.health_awaits == 2
    assert provider.models_awaits == 2
    assert provider.summary_awaits == 2


def test_v01_script_returns_2_when_ollama_or_model_unavailable(monkeypatch) -> None:
    async def ai_status(settings, active_provider=None):
        return SimpleNamespace(
            available=False,
            selected_model=None,
            selected_summarizer_model=None,
            user_message="Ollama unavailable.",
        )

    monkeypatch.setattr(test_ollama_v01, "ai_status", ai_status)

    assert asyncio.run(test_ollama_v01.run(_args())) == 2


def test_v01_script_returns_nonzero_for_validation_failure(monkeypatch) -> None:
    async def ai_status(settings, active_provider=None):
        return SimpleNamespace(
            available=True,
            selected_model="local:8b",
            selected_summarizer_model="local:8b",
            server_version="test",
        )

    async def installed_models(settings, active_provider=None):
        return [OllamaModelInfo(name="local:8b")]

    async def generate_plan(*args, **kwargs):
        return SimpleNamespace(plan=_plan())

    async def refine_plan(*args, **kwargs):
        raise PlannerError(
            "Invalid refinement.",
            "ollama_refinement",
            code=ErrorCode.OLLAMA_REFINEMENT_REPAIR_FAILED,
        )

    monkeypatch.setattr(test_ollama_v01, "ai_status", ai_status)
    monkeypatch.setattr(test_ollama_v01, "installed_models", installed_models)
    monkeypatch.setattr(test_ollama_v01, "provider_for", lambda settings: CountingProvider())
    monkeypatch.setattr(test_ollama_v01, "generate_plan", generate_plan)
    monkeypatch.setattr(test_ollama_v01, "refine_plan", refine_plan)

    assert asyncio.run(test_ollama_v01.run(_args())) == 1


def test_v01_script_returns_nonzero_for_summary_failure(monkeypatch) -> None:
    provider = CountingProvider()

    async def ai_status(settings, active_provider=None):
        return SimpleNamespace(
            available=True,
            selected_model="local:8b",
            selected_summarizer_model="local:8b",
            server_version="test",
        )

    async def installed_models(settings, active_provider=None):
        return [OllamaModelInfo(name="local:8b")]

    async def generate_plan(*args, **kwargs):
        return SimpleNamespace(plan=_plan())

    async def refine_plan(*args, **kwargs):
        return SimpleNamespace(plan=_plan())

    def run_summary_workflow(*args, **kwargs):
        raise RuntimeError("synthetic summary failure")

    monkeypatch.setattr(test_ollama_v01, "ai_status", ai_status)
    monkeypatch.setattr(test_ollama_v01, "installed_models", installed_models)
    monkeypatch.setattr(test_ollama_v01, "provider_for", lambda settings: provider)
    monkeypatch.setattr(test_ollama_v01, "generate_plan", generate_plan)
    monkeypatch.setattr(test_ollama_v01, "refine_plan", refine_plan)
    monkeypatch.setattr(test_ollama_v01, "_run_summary_workflow", run_summary_workflow)

    assert asyncio.run(test_ollama_v01.run(_args())) == 1
