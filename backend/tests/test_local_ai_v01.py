from __future__ import annotations

import json
from pathlib import Path

from app.core.config import Settings
from app.core.workspace import Workspace
from app.models.schemas import (
    LocalAISettings,
    OllamaHealth,
    OllamaModelInfo,
    SummaryMode,
    ToolName,
)
from app.providers.base import ProviderPlanResult
from app.services.database import AuditDatabase
from app.services.documents import split_chunks
from app.services.local_ai_settings import (
    complete_setup,
    effective_settings,
    first_run_state,
    update_settings,
)
from app.tools.file_tools import build_registry


class LocalProvider:
    def __init__(self, responses: list[dict[str, object]] | None = None, available: bool = True) -> None:
        self.responses = list(responses or [])
        self.available = available
        self.calls = 0

    async def health_check(self):
        return OllamaHealth(
            available=self.available,
            base_url="http://127.0.0.1:11434",
            version="0.12.0" if self.available else None,
        )

    async def list_models(self):
        return [OllamaModelInfo(name="local:8b")] if self.available else []

    async def generate_plan(self, request):
        return await self._result(request)

    async def refine_plan(self, request):
        return await self._result(request)

    async def summarize(self, request):
        return await self._result(request)

    async def _result(self, request):
        self.calls += 1
        value = json.dumps(self.responses.pop(0))
        return ProviderPlanResult(
            model=request.model,
            response_text=value,
            duration_ms=1,
            response_character_count=len(value),
        )


def runtime(tmp_path: Path, **overrides: object) -> Settings:
    values = {
        "database_url": f"sqlite:///{tmp_path / 'history.db'}",
        "ollama_planner_model": "local:8b",
        "ollama_summarizer_model": "local:8b",
    }
    values.update(overrides)
    return Settings(**values)


def test_persisted_settings_override_environment_and_reset_safely(tmp_path: Path) -> None:
    base = runtime(tmp_path)
    database = AuditDatabase(base.database_url)
    database.save_local_ai_settings(LocalAISettings(
        ollama_enabled=False,
        base_url="http://127.0.0.1:11434",
        planner_model=None,
        summarizer_model=None,
        deterministic_fallback_enabled=True,
        request_timeout_seconds=60,
        keep_alive="5m",
        temperature=0,
    ).model_dump(mode="json"))
    effective = effective_settings(base)
    assert not effective.ollama_enabled
    assert effective.ollama_request_timeout_seconds == 60
    database.reset_local_ai_settings()
    assert effective_settings(base).ollama_enabled


def test_invalid_persisted_settings_do_not_prevent_startup(tmp_path: Path) -> None:
    base = runtime(tmp_path)
    AuditDatabase(base.database_url).save_local_ai_settings({
        "schema_version": 1,
        "ollama_enabled": True,
        "base_url": "https://remote.example",
        "deterministic_fallback_enabled": True,
        "request_timeout_seconds": 120,
        "keep_alive": "10m",
        "temperature": 0,
    })
    assert effective_settings(base).ollama_base_url == "http://127.0.0.1:11434"


def test_first_run_deterministic_choice_persists(tmp_path: Path) -> None:
    import asyncio

    base = runtime(tmp_path)
    complete_setup(base, True)
    state = asyncio.run(first_run_state(base, LocalProvider(available=False)))
    assert state.setup_complete
    assert state.deterministic_only
    assert not effective_settings(base).ollama_enabled


def test_settings_update_persists_separate_models(tmp_path: Path) -> None:
    import asyncio

    base = runtime(tmp_path, ollama_planner_model="", ollama_summarizer_model="")
    local = LocalAISettings(
        planner_model="local:8b",
        summarizer_model="local:8b",
    )
    response = asyncio.run(update_settings(base, local, LocalProvider()))
    assert response.settings.planner_model == "local:8b"
    assert response.settings.summarizer_model == "local:8b"
    assert not asyncio.run(first_run_state(base, LocalProvider())).deterministic_only


def test_short_ollama_summary_is_structured_local_and_atomic(tmp_path: Path) -> None:
    source = tmp_path / "notes.txt"
    source.write_text(
        "Project Overview\n\nThe team approved the local launch on 12 July. "
        "The key risk is limited memory on smaller computers. No cloud service is used. " * 4,
        encoding="utf-8",
    )
    provider = LocalProvider([{
        "title": "Project Overview",
        "executive_summary": "The team approved a local launch with memory constraints.",
        "key_points": ["The launch is local.", "Limited memory is a risk."],
        "methods": [],
        "findings": [],
        "limitations": ["Smaller computers may have limited memory."],
        "action_items": [],
        "open_questions": [],
    }])
    settings = runtime(tmp_path)
    result = build_registry(settings, provider).get(ToolName.SUMMARIZE_DOCUMENT).handler(
        Workspace.from_path(tmp_path),
        {"source": "notes.txt", "output": "summary.md"},
        False,
    )
    assert result.ok
    metadata = result.data["summary_metadata"]
    assert metadata["mode"] == SummaryMode.OLLAMA
    assert metadata["model"] == "local:8b"
    assert metadata["provider_request_count"] == 1
    assert metadata["source_sha256"]
    assert "Generated by: Local: local:8b" in (tmp_path / "summary.md").read_text()


def test_ollama_unavailable_summary_falls_back_honestly(tmp_path: Path) -> None:
    (tmp_path / "notes.txt").write_text(
        "Overview\n\nThis is a deterministic test sentence with enough meaningful text. " * 6,
        encoding="utf-8",
    )
    result = build_registry(runtime(tmp_path), LocalProvider(available=False)).get(
        ToolName.SUMMARIZE_DOCUMENT
    ).handler(
        Workspace.from_path(tmp_path),
        {"source": "notes.txt", "output": "summary.md"},
        False,
    )
    assert result.ok
    assert result.data["summary_metadata"]["mode"] == SummaryMode.DETERMINISTIC_FALLBACK
    assert "Deterministic fallback" in (tmp_path / "summary.md").read_text()


def test_long_ollama_summary_uses_bounded_chunks_and_combination(tmp_path: Path) -> None:
    (tmp_path / "long.txt").write_text(
        "\n\n".join(
            f"Section {index}. This synthetic section records measured value {index} with no author stated."
            for index in range(30)
        ),
        encoding="utf-8",
    )
    chunk = {
        "main_points": ["A bounded synthetic section was summarized."],
        "facts": ["No author was stated."],
        "methods": [], "findings": [], "limitations": [], "open_questions": [],
    }
    final = {
        "title": "Synthetic Sections",
        "executive_summary": "The source contains bounded synthetic measurements.",
        "key_points": ["No author was stated."],
        "methods": [], "findings": [], "limitations": [],
        "action_items": [], "open_questions": [],
    }
    settings = runtime(
        tmp_path,
        summary_chunk_characters=500,
        summary_max_chunks=10,
        summary_max_provider_requests=10,
    )
    expected_chunks = len(split_chunks(
        (tmp_path / "long.txt").read_text(), 500, 10,
    ))
    provider = LocalProvider([chunk for _ in range(expected_chunks)] + [final])
    result = build_registry(settings, provider).get(ToolName.SUMMARIZE_DOCUMENT).handler(
        Workspace.from_path(tmp_path),
        {"source": "long.txt", "output": "summary.md"},
        False,
    )
    metadata = result.data["summary_metadata"]
    assert result.ok
    assert metadata["chunk_count"] == expected_chunks
    assert metadata["provider_request_count"] == expected_chunks + 1
    assert metadata["provider_request_count"] <= settings.summary_max_provider_requests


def test_source_change_during_local_summary_blocks_publication(tmp_path: Path) -> None:
    from app.core.errors import AppError

    source = tmp_path / "notes.txt"
    source.write_text("A meaningful source sentence with stable approved content. " * 8)

    class MutatingProvider(LocalProvider):
        async def summarize(self, request):
            source.write_text("changed while the local model was working")
            return await self._result(request)

    provider = MutatingProvider([{
        "title": "Notes", "executive_summary": "A stable summary.",
        "key_points": [], "methods": [], "findings": [], "limitations": [],
        "action_items": [], "open_questions": [],
    }])
    try:
        build_registry(runtime(tmp_path), provider).get(ToolName.SUMMARIZE_DOCUMENT).handler(
            Workspace.from_path(tmp_path),
            {"source": "notes.txt", "output": "summary.md"},
            False,
        )
    except AppError as exc:
        assert exc.code.value == "SOURCE_STATE_CHANGED"
    else:
        raise AssertionError("Source mutation was not blocked")
    assert not (tmp_path / "summary.md").exists()
