from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.workspace import Workspace
from app.api import routes
from app.models.schemas import (
    ErrorCode,
    ExecuteRequest,
    OllamaHealth,
    OllamaModelInfo,
    PlanningSource,
    ToolName,
)
from app.providers.base import ProviderPlanRequest, ProviderPlanResult
from app.providers.ollama import OllamaProvider, OllamaProviderError, select_planning_model
from app.services.local_ai import ai_status, test_planner as run_planner_probe
from app.services.database import AuditDatabase
from app.services.executor import execute_workflow
from app.services.planner import PlannerError, generate_plan, ollama_plan_response, relevant_tools
from app.services.preconditions import enrich_plan
from app.services.validator import validate_plan
from app.tools.file_tools import build_registry


def run(coro: Any) -> Any:
    return asyncio.run(coro)


def settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "ollama_planner_model": "qwen-test:8b",
        "deterministic_fallback_enabled": False,
        "database_url": "sqlite:///:memory:",
    }
    values.update(overrides)
    return Settings(
        **values,
    )


def test_owned_ollama_client_ignores_environment_proxies(monkeypatch) -> None:
    captured: dict[str, Any] = {}

    class Client:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr("app.providers.ollama.httpx.AsyncClient", Client)
    OllamaProvider(settings())._new_client()
    assert captured["base_url"] == "http://127.0.0.1:11434"
    assert captured["trust_env"] is False


def draft(
    *,
    tool: str = "list_files",
    arguments: dict[str, Any] | None = None,
    extra_step: dict[str, Any] | None = None,
) -> dict[str, Any]:
    step: dict[str, Any] = {
        "id": "inspect",
        "tool": tool,
        "arguments": arguments if arguments is not None else {"path": "."},
        "description": "Inspect workspace files.",
        "risk_level": "low",
        "requires_confirmation": False,
        "destructive": False,
        "dependencies": [],
    }
    if extra_step:
        step.update(extra_step)
    return {
        "goal": "Inspect files",
        "summary": "Inspect workspace files with a registered local tool.",
        "steps": [step],
        "warnings": [],
        "unsupported_portions": [],
    }


class FakeProvider:
    def __init__(
        self,
        responses: list[str] | None = None,
        *,
        available: bool = True,
        models: list[OllamaModelInfo] | None = None,
        health_error: ErrorCode | None = None,
    ) -> None:
        self.responses = list(responses or [])
        self.available = available
        self.models = models if models is not None else [OllamaModelInfo(name="qwen-test:8b")]
        self.health_error = health_error
        self.requests: list[ProviderPlanRequest] = []

    async def health_check(self) -> OllamaHealth:
        return OllamaHealth(
            available=self.available,
            base_url="http://127.0.0.1:11434",
            version="0.12.0" if self.available else None,
            error_code=self.health_error,
            user_message="Ollama is unavailable." if not self.available else None,
        )

    async def list_models(self) -> list[OllamaModelInfo]:
        return self.models

    async def generate_plan(self, request: ProviderPlanRequest) -> ProviderPlanResult:
        self.requests.append(request)
        if not self.responses:
            raise AssertionError("Unexpected provider request")
        value = self.responses.pop(0)
        return ProviderPlanResult(
            model=request.model,
            response_text=value,
            duration_ms=1,
            response_character_count=len(value),
        )


def test_ollama_configuration_security_and_bounds() -> None:
    defaults = Settings()
    assert defaults.ollama_base_url == "http://127.0.0.1:11434"
    assert defaults.ollama_enabled is True
    with pytest.raises(ValidationError):
        Settings(ollama_base_url="http://user:secret@127.0.0.1:11434")
    with pytest.raises(ValidationError):
        Settings(ollama_base_url="http://example.com:11434")
    remote = Settings(ollama_base_url="http://example.com:11434", ollama_allow_remote=True)
    assert remote.ollama_allow_remote
    with pytest.raises(ValidationError):
        Settings(ollama_request_timeout_seconds=1)
    with pytest.raises(ValidationError):
        Settings(ollama_max_plan_steps=100)
    with pytest.raises(ValidationError):
        Settings(ollama_keep_alive="forever")


def test_model_selection_is_explicit_or_stable() -> None:
    models = [
        OllamaModelInfo(name="mistral:7b"),
        OllamaModelInfo(name="qwen2.5:7b"),
        OllamaModelInfo(name="llama3.1:8b"),
    ]
    assert select_planning_model("mistral:7b", models) == "mistral:7b"
    assert select_planning_model("", models) == "qwen2.5:7b"
    assert select_planning_model("", list(reversed(models))) == "qwen2.5:7b"
    with pytest.raises(OllamaProviderError) as missing:
        select_planning_model("missing:8b", models)
    assert missing.value.code == ErrorCode.OLLAMA_MODEL_NOT_FOUND
    with pytest.raises(OllamaProviderError) as empty:
        select_planning_model("", [])
    assert empty.value.code == ErrorCode.OLLAMA_MODEL_NOT_CONFIGURED


def test_http_health_models_and_structured_generate() -> None:
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path == "/api/version":
            return httpx.Response(200, json={"version": "0.12.0"})
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models": [{
                "name": "qwen-test:8b",
                "size": 42,
                "modified_at": "2026-01-01T00:00:00Z",
                "details": {"parameter_size": "8B", "quantization_level": "Q4_K_M", "family": "qwen"},
            }]})
        return httpx.Response(200, json={"model": "qwen-test:8b", "response": json.dumps(draft())})

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://127.0.0.1:11434",
    )
    provider = OllamaProvider(settings(), client)
    health = run(provider.health_check())
    models = run(provider.list_models())
    result = run(provider.generate_plan(ProviderPlanRequest(
        model="qwen-test:8b",
        prompt="safe prompt",
        json_schema={"type": "object"},
        keep_alive="10m",
    )))
    run(client.aclose())
    assert health.available and health.version == "0.12.0"
    assert models[0].parameter_size == "8B"
    assert result.model == "qwen-test:8b"
    body = json.loads(requests[-1].content)
    assert body["stream"] is False
    assert body["format"] == {"type": "object"}
    assert all(request.url.path != "/api/pull" for request in requests)


@pytest.mark.parametrize(
    ("exception", "code"),
    [
        (httpx.ConnectError("offline"), ErrorCode.OLLAMA_CONNECTION_FAILED),
        (httpx.ReadTimeout("slow"), ErrorCode.OLLAMA_TIMEOUT),
    ],
)
def test_http_connection_failures_are_sanitized(exception: Exception, code: ErrorCode) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        raise exception

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://127.0.0.1:11434",
    )
    provider = OllamaProvider(settings(), client)
    with pytest.raises(OllamaProviderError) as error:
        run(provider.list_models())
    run(client.aclose())
    assert error.value.code == code
    assert "offline" not in str(error.value)


@pytest.mark.parametrize(
    ("status_code", "body", "expected"),
    [
        (404, "model not found", ErrorCode.OLLAMA_MODEL_NOT_FOUND),
        (500, "context length exceeded", ErrorCode.OLLAMA_CONTEXT_LIMIT),
        (500, "runner out of memory", ErrorCode.OLLAMA_RESOURCE_EXHAUSTED),
        (500, "failed to load model runner", ErrorCode.OLLAMA_MODEL_LOAD_FAILED),
        (500, "internal failure secret", ErrorCode.OLLAMA_HTTP_ERROR),
    ],
)
def test_http_generation_error_mapping(
    status_code: int,
    body: str,
    expected: ErrorCode,
) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(status_code, text=body)

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://127.0.0.1:11434",
    )
    provider = OllamaProvider(settings(), client)
    with pytest.raises(OllamaProviderError) as error:
        run(provider.generate_plan(ProviderPlanRequest(
            model="qwen-test:8b",
            prompt="safe",
            json_schema={"type": "object"},
            keep_alive="10m",
        )))
    run(client.aclose())
    assert error.value.code == expected
    assert body not in str(error.value)


@pytest.mark.parametrize(
    ("response", "expected"),
    [
        (httpx.Response(200, text="not-json"), ErrorCode.OLLAMA_INVALID_RESPONSE),
        (httpx.Response(200, json={"response": ""}), ErrorCode.OLLAMA_EMPTY_RESPONSE),
        (httpx.Response(200, json={"done": True}), ErrorCode.OLLAMA_INVALID_RESPONSE),
    ],
)
def test_invalid_or_empty_generation_response(
    response: httpx.Response,
    expected: ErrorCode,
) -> None:
    async def handler(_: httpx.Request) -> httpx.Response:
        return response

    client = httpx.AsyncClient(
        transport=httpx.MockTransport(handler),
        base_url="http://127.0.0.1:11434",
    )
    provider = OllamaProvider(settings(), client)
    with pytest.raises(OllamaProviderError) as error:
        run(provider.generate_plan(ProviderPlanRequest(
            model="qwen-test:8b",
            prompt="safe",
            json_schema={"type": "object"},
            keep_alive="10m",
        )))
    run(client.aclose())
    assert error.value.code == expected


@pytest.mark.parametrize(
    "response_text",
    [
        lambda value: value,
        lambda value: f"```json\n{value}\n```",
        lambda value: f"Here is the plan:\n{value}\nEnd.",
        lambda value: json.dumps(value),
    ],
)
def test_structured_plan_normalization(tmp_path: Path, response_text: Any) -> None:
    raw = json.dumps(draft())
    provider = FakeProvider([response_text(raw)])
    result = run(ollama_plan_response(
        "List files", Workspace.from_path(tmp_path), settings(), provider=provider,
    ))
    assert result.planning_source == PlanningSource.OLLAMA
    assert result.model == "qwen-test:8b"
    assert result.metadata.provider == "ollama"
    assert result.metadata.server_version == "0.12.0"
    assert result.metadata.offered_tool_count > 0
    assert result.metadata.normalization_applied is (response_text(raw) != raw)
    assert str(tmp_path) not in provider.requests[0].prompt


def test_valid_ollama_plan_is_enriched_and_unapproved(tmp_path: Path) -> None:
    (tmp_path / "note.txt").write_text("content", encoding="utf-8")
    provider = FakeProvider([json.dumps(draft(
        tool="copy_file",
        arguments={"source": "note.txt", "destination": "note-copy.txt"},
        extra_step={"description": "Copy note.", "risk_level": "low"},
    ))])
    generated = run(ollama_plan_response(
        "Copy file note.txt", Workspace.from_path(tmp_path), settings(), provider=provider,
    ))
    enriched = enrich_plan(generated.plan, Workspace.from_path(tmp_path), build_registry())
    assert generated.plan.plan_id is None
    assert enriched.plan_id and enriched.integrity_hash
    assert enriched.steps[0].preconditions
    assert validate_plan(enriched, Workspace.from_path(tmp_path), build_registry(), require_preconditions=True).safe


@pytest.mark.parametrize(
    "invalid",
    [
        "[]",
        "",
        '{"goal":"x","goal":"y"}',
        json.dumps({"goal": "x", "summary": "x", "steps": [], "warnings": [], "unsupported_portions": []}),
        json.dumps({**draft(), "trusted_hash": "attacker"}),
        json.dumps({**draft(), "planning_source": "ollama", "integrity_hash": "attacker"}),
        json.dumps(draft(extra_step={"preconditions": []})),
        json.dumps(draft(tool="open_spotify", arguments={})),
        json.dumps(draft(tool="move_file", arguments={"source": "/etc/passwd", "destination": "x"})),
        json.dumps(draft(tool="move_file", arguments={"source": "../escape", "destination": "x"})),
    ],
)
def test_invalid_outputs_fail_after_one_repair(tmp_path: Path, invalid: str) -> None:
    provider = FakeProvider([invalid, invalid])
    with pytest.raises(PlannerError) as error:
        run(ollama_plan_response(
            "Move or list files", Workspace.from_path(tmp_path), settings(), provider=provider,
        ))
    assert error.value.code == ErrorCode.OLLAMA_REPAIR_FAILED
    assert len(provider.requests) == 2
    assert "validation_errors" in provider.requests[1].prompt


def test_step_and_dependency_policy_failures_receive_only_one_repair(tmp_path: Path) -> None:
    too_many = draft()
    too_many["steps"] = [
        {**draft()["steps"][0], "id": f"step-{index}"}
        for index in range(21)
    ]
    bad_dependency = draft(extra_step={"dependencies": ["future-step"]})
    for invalid in (json.dumps(too_many), json.dumps(bad_dependency)):
        provider = FakeProvider([invalid, invalid])
        with pytest.raises(PlannerError) as error:
            run(ollama_plan_response(
                "List files", Workspace.from_path(tmp_path), settings(), provider=provider,
            ))
        assert error.value.code == ErrorCode.OLLAMA_REPAIR_FAILED
        assert len(provider.requests) == 2


def test_one_repair_can_return_valid_replacement(tmp_path: Path) -> None:
    provider = FakeProvider(['{"bad":true}', json.dumps(draft())])
    result = run(ollama_plan_response(
        "List files", Workspace.from_path(tmp_path), settings(), provider=provider,
    ))
    assert result.metadata.repair_attempted
    assert result.metadata.validation_attempt_count == 2
    assert len(provider.requests) == 2


def test_structured_schema_contains_only_relevant_tools(tmp_path: Path) -> None:
    provider = FakeProvider([json.dumps(draft(
        tool="detect_duplicates",
        arguments={"path": "."},
        extra_step={"description": "Detect duplicate files."},
    ))])
    run(ollama_plan_response(
        "Detect duplicate files", Workspace.from_path(tmp_path), settings(), provider=provider,
    ))
    schema_text = json.dumps(provider.requests[0].json_schema)
    assert "detect_duplicates" in schema_text
    assert "move_duplicates_to_trash" in schema_text
    assert "rename_file" not in schema_text


@pytest.mark.parametrize(
    "instruction",
    [
        "Open Spotify and play music.",
        "Log into my bank account.",
        "Run this terminal command.",
        "Delete everything permanently.",
        "Move files outside the selected workspace.",
    ],
)
def test_unsupported_requests_never_call_ollama(tmp_path: Path, instruction: str) -> None:
    provider = FakeProvider([json.dumps(draft())])
    with pytest.raises(PlannerError) as error:
        run(ollama_plan_response(
            instruction, Workspace.from_path(tmp_path), settings(), provider=provider,
        ))
    assert error.value.code == ErrorCode.UNSUPPORTED_TOOL
    assert provider.requests == []


def test_fallback_policy_and_source_label(tmp_path: Path) -> None:
    offline = FakeProvider(available=False, health_error=ErrorCode.OLLAMA_CONNECTION_FAILED)
    fallback = run(generate_plan(
        "Move duplicate files to Trash", Workspace.from_path(tmp_path),
        settings(deterministic_fallback_enabled=True),
        provider=offline,
    ))
    assert fallback.planning_source == PlanningSource.DETERMINISTIC_FALLBACK
    assert fallback.metadata.fallback_reason == ErrorCode.OLLAMA_CONNECTION_FAILED
    assert fallback.metadata.model is None
    with pytest.raises(PlannerError):
        run(generate_plan(
            "Move duplicate files to Trash", Workspace.from_path(tmp_path),
            settings(), provider=offline,
        ))
    disabled = run(generate_plan(
        "Organize files", Workspace.from_path(tmp_path),
        settings(ollama_enabled=False),
    ))
    assert disabled.planning_source == PlanningSource.DETERMINISTIC_FALLBACK
    assert disabled.metadata.fallback_reason == "ollama_disabled"


def test_invalid_ai_plan_falls_back_only_for_deterministic_intents(tmp_path: Path) -> None:
    invalid = FakeProvider(["not json", "still not json"])
    fallback = run(generate_plan(
        "Organize files by extension and generate a report.",
        Workspace.from_path(tmp_path),
        settings(deterministic_fallback_enabled=True),
        provider=invalid,
    ))
    assert fallback.planning_source == PlanningSource.DETERMINISTIC_FALLBACK
    assert {step.tool for step in fallback.plan.steps} == {
        ToolName.SORT_BY_EXTENSION,
        ToolName.GENERATE_REPORT,
    }
    ambiguous = FakeProvider(["not json", "still not json"])
    with pytest.raises(PlannerError) as error:
        run(generate_plan(
            "Copy selected images into a custom review set.",
            Workspace.from_path(tmp_path),
            settings(deterministic_fallback_enabled=True),
            provider=ambiguous,
        ))
    assert error.value.code == ErrorCode.OLLAMA_REPAIR_FAILED


def test_status_discovery_and_missing_configured_model() -> None:
    provider = FakeProvider(models=[OllamaModelInfo(name="installed:8b")])
    status = run(ai_status(settings(), provider))
    assert status.available
    assert status.installed_model_count == 1
    assert status.selected_model is None
    assert status.configured_model_installed is False
    assert "not installed" in status.user_message.lower()


def test_missing_configured_model_never_generates(tmp_path: Path) -> None:
    provider = FakeProvider(
        [json.dumps(draft())],
        models=[OllamaModelInfo(name="different:8b")],
    )
    with pytest.raises(PlannerError) as error:
        run(ollama_plan_response(
            "List files", Workspace.from_path(tmp_path), settings(), provider=provider,
        ))
    assert error.value.code == ErrorCode.OLLAMA_MODEL_NOT_FOUND
    assert provider.requests == []


def test_harmless_planner_probe_validates_without_tools() -> None:
    value = json.dumps({"status": "ok", "safe": True})
    provider = FakeProvider([value])
    result = run(run_planner_probe(settings(), provider))
    assert result.success
    assert result.validation_status == "valid"
    assert provider.requests[0].json_schema["additionalProperties"] is False
    assert "workspace" not in provider.requests[0].prompt.lower()


def test_ai_routes_use_typed_local_provider(monkeypatch: pytest.MonkeyPatch) -> None:
    provider = FakeProvider([json.dumps({"status": "ok", "safe": True})])
    configured = settings()
    monkeypatch.setattr("app.services.local_ai.provider_for", lambda _: provider)
    monkeypatch.setattr(routes, "get_settings", lambda: configured)
    status = run(routes.local_ai_status())
    models = run(routes.local_ai_models())
    probe = run(routes.local_ai_test_planner())
    assert status.available and status.selected_model == "qwen-test:8b"
    assert [model.name for model in models] == ["qwen-test:8b"]
    assert probe.success and probe.model == "qwen-test:8b"


def test_generate_route_runs_ollama_plan_through_enrichment(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.models.schemas import PlanGenerationRequest

    provider = FakeProvider([json.dumps(draft())])
    configured = settings(database_url=f"sqlite:///{tmp_path / 'audit.db'}")
    monkeypatch.setattr("app.services.planner.OllamaProvider", lambda _: provider)
    monkeypatch.setattr(routes, "get_settings", lambda: configured)
    generated = run(routes.generate_workflow_plan(PlanGenerationRequest(
        workspace=str(tmp_path),
        instruction="List files",
        preferred_source="ollama",
    )))
    assert generated.planning_source == PlanningSource.OLLAMA
    assert generated.plan.plan_id
    assert generated.plan.integrity_hash
    assert generated.plan.revision == 1
    assert generated.approval_required is True


def test_ollama_plan_keeps_approved_source_state_enforcement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    source = tmp_path / "note.txt"
    source.write_text("approved", encoding="utf-8")
    provider = FakeProvider([json.dumps(draft(
        tool="copy_file",
        arguments={"source": "note.txt", "destination": "note-copy.txt"},
        extra_step={"description": "Copy note."},
    ))])
    configured = settings(database_url=f"sqlite:///{tmp_path / 'audit.db'}")
    generated = run(ollama_plan_response(
        "Copy file note.txt", Workspace.from_path(tmp_path), configured, provider=provider,
    ))
    plan = enrich_plan(generated.plan, Workspace.from_path(tmp_path), build_registry(configured))
    database = AuditDatabase(configured.database_url)
    database.save_plan_snapshot(plan, str(tmp_path.resolve()))
    token, _ = database.approve_plan_snapshot(plan, str(tmp_path.resolve()))
    source.write_text("changed!", encoding="utf-8")
    monkeypatch.setattr(routes, "get_settings", lambda: configured)
    report = routes.execute(ExecuteRequest(
        workspace=str(tmp_path),
        plan=plan,
        dry_run=False,
        confirmed_step_ids=[],
        approval_token=token,
    ))
    assert report.conflicts == 1
    assert report.steps[0].result.error_code in {
        ErrorCode.SOURCE_HASH_MISMATCH,
        ErrorCode.SOURCE_SIZE_MISMATCH,
    }
    assert not (tmp_path / "note-copy.txt").exists()


def test_text_file_creation_request_offers_write_tool(tmp_path: Path) -> None:
    offered = relevant_tools(
        'create a .txt file with the contents "i like pizza"',
        build_registry(settings()),
    )
    assert ToolName.WRITE_TEXT_FILE in offered


def test_deterministic_text_file_creation_executes_after_enrichment(tmp_path: Path) -> None:
    workspace = Workspace.from_path(tmp_path)
    registry = build_registry(settings())
    generated = run(generate_plan(
        'create a .txt file with the contents "i like pizza"',
        workspace,
        settings(ollama_enabled=False),
        preferred_source="deterministic",
    ))
    plan = enrich_plan(generated.plan, workspace, registry)

    assert generated.planning_source == PlanningSource.DETERMINISTIC_FALLBACK
    assert len(plan.steps) == 1
    assert plan.steps[0].tool == ToolName.WRITE_TEXT_FILE
    assert plan.steps[0].arguments == {"path": "note.txt", "content": "i like pizza"}
    assert plan.precondition_schema_version == 1
    assert plan.integrity_hash

    report = execute_workflow(plan, workspace, registry, None, False, [])
    assert report.status == "completed"
    assert (tmp_path / "note.txt").read_text(encoding="utf-8") == "i like pizza"


@pytest.mark.parametrize("instruction", [
    'make a text file saying i like pizza',
    'make a txt file that says i like pizza',
    'create a text file which says i like pizza',
    'write a .txt file with text i like pizza',
])
def test_common_text_file_creation_phrasings_are_deterministic(tmp_path: Path, instruction: str) -> None:
    provider = FakeProvider(["not json", "still not json"])
    generated = run(generate_plan(
        instruction,
        Workspace.from_path(tmp_path),
        settings(deterministic_fallback_enabled=True),
        preferred_source="ollama",
        allow_fallback=True,
        provider=provider,
    ))

    assert generated.planning_source == PlanningSource.DETERMINISTIC_FALLBACK
    assert provider.requests == []
    assert generated.plan.steps[0].tool == ToolName.WRITE_TEXT_FILE
    assert generated.plan.steps[0].arguments == {"path": "note.txt", "content": "i like pizza"}


def test_text_file_creation_uses_deterministic_first_without_calling_ollama(tmp_path: Path) -> None:
    workspace = Workspace.from_path(tmp_path)
    provider = FakeProvider(["not json", "still not json"])
    generated = run(generate_plan(
        'create a .txt file with the contents "i like pizza"',
        workspace,
        settings(deterministic_fallback_enabled=True),
        preferred_source="ollama",
        allow_fallback=True,
        provider=provider,
    ))

    assert generated.planning_source == PlanningSource.DETERMINISTIC_FALLBACK
    assert generated.metadata.fallback_reason is None
    assert provider.requests == []
    assert generated.plan.steps[0].tool == ToolName.WRITE_TEXT_FILE
    assert generated.plan.steps[0].arguments["content"] == "i like pizza"


def test_common_user_phrases_plan_safely_without_breaking_execution(tmp_path: Path) -> None:
    from scripts.demo_workspace import synthetic_pdf

    (tmp_path / "paper.pdf").write_bytes(synthetic_pdf(
        "Synthetic Paper",
        [
            ("Abstract", "This synthetic paper can be summarized."),
            ("Methods", "The deterministic planner chooses a document tool."),
            ("Results", "The plan remains workspace-bound."),
            ("Limitations", "This is synthetic."),
        ],
        repeat_results=2,
    ))
    (tmp_path / "notes.txt").write_text("A useful note with enough text for planning.", encoding="utf-8")
    (tmp_path / "loose.md").write_text("# Loose", encoding="utf-8")
    workspace = Workspace.from_path(tmp_path)
    registry = build_registry(settings(ollama_enabled=False))

    cases = {
        "summarize a pdf": (ToolName.SUMMARIZE_DOCUMENT, {"source": "paper.pdf", "output": "summary.md"}),
        "organize the files": (ToolName.SORT_BY_EXTENSION, {"path": ".", "extensions": []}),
        "create the summary on paper.pdf": (ToolName.SUMMARIZE_DOCUMENT, {"source": "paper.pdf", "output": "summary.md"}),
        "create a report on paper.pdf": (ToolName.SUMMARIZE_DOCUMENT, {"source": "paper.pdf", "output": "report.md"}),
        "create a report about notes.txt": (ToolName.SUMMARIZE_DOCUMENT, {"source": "notes.txt", "output": "report.md"}),
    }
    for instruction, (tool, arguments) in cases.items():
        generated = run(generate_plan(
            instruction,
            workspace,
            settings(ollama_enabled=False),
            preferred_source="deterministic",
        ))
        plan = enrich_plan(generated.plan, workspace, registry)
        assert plan.steps[0].tool == tool
        assert plan.steps[0].arguments == arguments
        dry_run = execute_workflow(plan, workspace, registry, None, True, [])
        assert dry_run.failed == 0
        assert dry_run.conflicts == 0


def test_pdf_creation_is_clear_unsupported_request(tmp_path: Path) -> None:
    provider = FakeProvider([json.dumps(draft())])
    with pytest.raises(PlannerError) as error:
        run(generate_plan(
            "make a pdf",
            Workspace.from_path(tmp_path),
            settings(deterministic_fallback_enabled=True),
            preferred_source="ollama",
            allow_fallback=True,
            provider=provider,
        ))
    assert error.value.code == ErrorCode.UNSUPPORTED_TOOL
    assert provider.requests == []


def test_high_confidence_common_phrases_skip_ollama(tmp_path: Path) -> None:
    from scripts.demo_workspace import synthetic_pdf

    (tmp_path / "paper.pdf").write_bytes(synthetic_pdf(
        "Synthetic Paper",
        [("Abstract", "Synthetic."), ("Methods", "Local."), ("Results", "Safe."), ("Limitations", "Synthetic.")],
    ))
    workspace = Workspace.from_path(tmp_path)
    provider = FakeProvider([json.dumps(draft())])

    for instruction in ("summarize a pdf", "organize the files", "create a report on paper.pdf"):
        generated = run(generate_plan(
            instruction,
            workspace,
            settings(deterministic_fallback_enabled=True),
            preferred_source="ollama",
            allow_fallback=True,
            provider=provider,
        ))
        assert generated.planning_source == PlanningSource.DETERMINISTIC_FALLBACK

    assert provider.requests == []


def test_model_plan_with_invalid_document_tool_semantics_falls_back(tmp_path: Path) -> None:
    provider = FakeProvider([json.dumps(draft(
        tool="write_text_file",
        arguments={"path": "report.pdf", "content": "not a pdf"},
        extra_step={"description": "Write invalid PDF using text tool."},
    )), json.dumps(draft(
        tool="extract_pdf_text",
        arguments={"path": "notes.txt"},
        extra_step={"description": "Extract PDF text from a TXT file."},
    ))])
    generated = run(generate_plan(
        "write report",
        Workspace.from_path(tmp_path),
        settings(deterministic_fallback_enabled=True),
        preferred_source="ollama",
        allow_fallback=True,
        provider=provider,
    ))
    assert generated.planning_source == PlanningSource.DETERMINISTIC_FALLBACK
    assert generated.plan.steps[0].tool == ToolName.GENERATE_REPORT


def test_no_ollama_failure_modifies_workspace(tmp_path: Path) -> None:
    source = tmp_path / "source.txt"
    source.write_text("unchanged", encoding="utf-8")
    provider = FakeProvider(["not json", "still not json"])
    with pytest.raises(PlannerError):
        run(ollama_plan_response(
            "Move file source.txt", Workspace.from_path(tmp_path), settings(), provider=provider,
        ))
    assert source.read_text(encoding="utf-8") == "unchanged"
    assert sorted(path.name for path in tmp_path.iterdir()) == ["source.txt"]
