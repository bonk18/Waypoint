from __future__ import annotations

import asyncio
from pathlib import Path

import httpx

from app.api import routes
from app.core.config import Settings
from app.main import app


def _request(method: str, path: str, **kwargs: object) -> httpx.Response:
    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, path, **kwargs)

    return asyncio.run(send())


def test_health_and_structured_missing_resource() -> None:
    health = _request("GET", "/api/health")
    assert health.status_code == 200
    assert health.json() == {"status": "ok", "version": "0.1.0-alpha.1"}

    missing = _request("GET", "/api/workflows/not-present")
    assert missing.status_code == 404
    error = missing.json()["error"]
    assert error["code"] == "WORKFLOW_NOT_FOUND"
    assert error["correlation_id"]
    assert "traceback" not in missing.text.casefold()


def test_deterministic_plan_approval_execution_history_and_undo(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    original = workspace / "notes.txt"
    original.write_text("release boundary test\n", encoding="utf-8")
    settings = Settings(
        ollama_enabled=False,
        database_url=str(tmp_path / "audit.db"),
    )
    monkeypatch.setattr(routes, "get_settings", lambda: settings)

    generated = _request(
        "POST",
        "/api/plans/generate",
        json={
            "workspace": str(workspace),
            "instruction": "Organize files by extension and generate a report.",
            "preferred_source": "deterministic",
        },
    )
    assert generated.status_code == 200, generated.text
    generated_body = generated.json()
    plan = generated_body["plan"]
    assert generated_body["planning_source"] == "deterministic_fallback"
    assert generated_body["approval_required"] is True
    assert plan["integrity_hash"]
    assert any(step["preconditions"] for step in plan["steps"])

    approved = _request(
        "POST",
        "/api/plans/approve",
        json={"workspace": str(workspace), "plan": plan},
    )
    assert approved.status_code == 200, approved.text
    approval = approved.json()

    executed = _request(
        "POST",
        "/api/execute",
        json={
            "workspace": str(workspace),
            "plan": plan,
            "instruction": "Organize files by extension and generate a report.",
            "dry_run": False,
            "confirmed_step_ids": [step["id"] for step in plan["steps"]],
            "approval_token": approval["approval_token"],
            "idempotency_key": "api-boundary-execution-1",
        },
    )
    assert executed.status_code == 200, executed.text
    report = executed.json()
    assert report["failed"] == 0
    assert report["status"] in {"completed", "completed_with_warnings"}
    assert (workspace / "txt" / "notes.txt").is_file()
    assert not original.exists()

    history = _request("GET", "/api/workflows")
    assert history.status_code == 200
    assert any(item["workflow_id"] == report["workflow_id"] for item in history.json())

    detail = _request("GET", f"/api/workflows/{report['workflow_id']}")
    assert detail.status_code == 200
    assert detail.json()["report"]["workflow_id"] == report["workflow_id"]

    preview = _request("GET", f"/api/workflows/{report['workflow_id']}/undo-preview")
    assert preview.status_code == 200, preview.text
    assert preview.json()["available"] >= 1

    undone = _request(
        "POST",
        f"/api/workflows/{report['workflow_id']}/undo",
        json={"confirm": True, "idempotency_key": "api-boundary-undo-1"},
    )
    assert undone.status_code == 200, undone.text
    assert undone.json()["completed"] >= 1
    assert original.read_text(encoding="utf-8") == "release boundary test\n"


def test_plan_tampering_and_oversized_request_are_rejected(
    tmp_path: Path,
    monkeypatch,
) -> None:
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "notes.txt").write_text("trusted", encoding="utf-8")
    settings = Settings(ollama_enabled=False, database_url=str(tmp_path / "audit.db"))
    monkeypatch.setattr(routes, "get_settings", lambda: settings)

    generated = _request(
        "POST",
        "/api/plans/generate",
        json={
            "workspace": str(workspace),
            "instruction": "Organize files by extension.",
            "preferred_source": "deterministic",
        },
    ).json()
    plan = generated["plan"]
    plan["steps"][0]["arguments"]["path"] = "../outside"

    response = _request(
        "POST",
        "/api/plans/approve",
        json={"workspace": str(workspace), "plan": plan},
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "PLAN_INTEGRITY_MISMATCH"

    oversized = _request(
        "POST",
        "/api/plans/generate",
        content=b"x" * (2 * 1024 * 1024 + 1),
        headers={"content-type": "application/json"},
    )
    assert oversized.status_code == 413
    assert oversized.json()["error"]["code"] == "REQUEST_VALIDATION_FAILED"


def test_chunked_oversized_request_is_rejected_without_content_length() -> None:
    async def send() -> httpx.Response:
        async def chunks():
            yield b"x" * (1024 * 1024)
            yield b"x" * (1024 * 1024 + 1)

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.post(
                "/api/plans/generate",
                content=chunks(),
                headers={"content-type": "application/json"},
            )

    response = asyncio.run(send())
    assert response.status_code == 413
    assert response.json()["error"]["code"] == "REQUEST_VALIDATION_FAILED"


def test_local_settings_setup_templates_and_validation_cross_api_boundary(
    tmp_path: Path,
    monkeypatch,
) -> None:
    settings = Settings(
        ollama_enabled=False,
        database_url=str(tmp_path / "settings.db"),
    )
    monkeypatch.setattr(routes, "get_settings", lambda: settings)

    status = _request("GET", "/api/ai/status")
    assert status.status_code == 200
    assert status.json()["enabled"] is False
    assert status.json()["deterministic_fallback_enabled"] is True

    local_settings = _request("GET", "/api/ai/settings")
    assert local_settings.status_code == 200
    assert local_settings.json()["settings"]["base_url"] == "http://127.0.0.1:11434"

    setup = _request("POST", "/api/setup/use-deterministic", json={})
    assert setup.status_code == 200
    assert setup.json()["setup_complete"] is True
    assert setup.json()["deterministic_only"] is True
    assert _request("GET", "/api/setup/status").json()["setup_complete"] is True

    templates = _request("GET", "/api/templates")
    assert templates.status_code == 200
    assert len(templates.json()) >= 5

    invalid = _request("POST", "/api/plans/generate", json={})
    assert invalid.status_code == 422
    error = invalid.json()["error"]
    assert error["code"] == "REQUEST_VALIDATION_FAILED"
    assert error["correlation_id"]
