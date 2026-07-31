from __future__ import annotations

import asyncio
import logging
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import Settings
from app.core.workspace import Workspace
from app.models.schemas import ErrorCode, OllamaHealth, OllamaModelInfo, ToolName, WorkflowPlan, WorkflowStep
from app.providers.base import ProviderPlanRequest, ProviderPlanResult
from app.providers.ollama import OllamaProviderError
from app.services.database import AuditDatabase
from app.services.executor import execute_workflow
from app.services.planner import PlannerError, generate_plan, mock_plan
from app.services.preconditions import enrich_plan
from app.services.undo import preview_undo
from app.tools.file_tools import build_registry
from scripts.demo_workspace import synthetic_pdf


class TimeoutSummaryProvider:
    async def health_check(self) -> OllamaHealth:
        return OllamaHealth(
            available=True,
            base_url="http://127.0.0.1:11434",
            version="synthetic",
        )

    async def list_models(self) -> list[OllamaModelInfo]:
        return [OllamaModelInfo(name="synthetic:8b")]

    async def summarize(self, request: object) -> ProviderPlanResult:
        raise OllamaProviderError(ErrorCode.OLLAMA_TIMEOUT, retryable=True)


class OfflineOllama:
    async def health_check(self) -> OllamaHealth:
        return OllamaHealth(
            available=False,
            base_url="http://127.0.0.1:11434",
            error_code=ErrorCode.OLLAMA_CONNECTION_FAILED,
            user_message="Ollama is not running.",
        )

    async def list_models(self) -> list[OllamaModelInfo]:
        return []

    async def generate_plan(self, request: ProviderPlanRequest) -> ProviderPlanResult:
        raise AssertionError(f"Generation must not be called while offline: {request.model}")


def main() -> int:
    logging.getLogger("pypdf").setLevel(logging.CRITICAL)
    checks: list[tuple[str, bool]] = []
    with tempfile.TemporaryDirectory(prefix="desktop-agent-failures-") as temporary:
        root = Path(temporary)
        workspace = Workspace.from_path(root)

        (root / "keep.txt").write_text("unchanged", encoding="utf-8")
        before = (root / "keep.txt").read_bytes()
        try:
            asyncio.run(generate_plan(
                "Organize files and zip them",
                workspace,
                Settings(deterministic_fallback_enabled=False),
                "ollama",
                provider=OfflineOllama(),
            ))
            unavailable_safe = False
        except PlannerError as exc:
            unavailable_safe = exc.code == ErrorCode.OLLAMA_CONNECTION_FAILED and (root / "keep.txt").read_bytes() == before
        checks.append(("Unavailable Ollama leaves files unchanged", unavailable_safe))
        checks.append(("Deterministic planning remains available", bool(mock_plan("Organize files", workspace).steps)))

        (root / "corrupt.pdf").write_bytes(b"synthetic corrupt pdf")
        corrupt_plan = WorkflowPlan(goal="Corrupt PDF", steps=[
            WorkflowStep(id="summary", tool=ToolName.SUMMARIZE_DOCUMENT, arguments={"source": "corrupt.pdf", "output": "summary.md"}, description="Summarize corrupt PDF"),
            WorkflowStep(id="inspect", tool=ToolName.LIST_FILES, arguments={"path": "."}, description="Inspect remaining files"),
        ])
        corrupt_plan = enrich_plan(corrupt_plan, workspace, build_registry())
        corrupt = execute_workflow(corrupt_plan, workspace, build_registry(), None, False, [])
        checks.append(("Corrupt PDF fails while independent step completes", corrupt.status == "partially_completed" and corrupt.steps[1].status == "completed"))

        (root / "paper.pdf").write_bytes(synthetic_pdf("Synthetic Paper", [("Overview", "A reliable synthetic source sentence. " * 20)]))
        timeout_client = TimeoutSummaryProvider()
        timeout_result = build_registry(
            Settings(ollama_summarizer_model="synthetic:8b"),
            timeout_client,
        ).get(ToolName.SUMMARIZE_DOCUMENT).handler(
            workspace, {"source": "paper.pdf", "output": "timeout_summary.md"}, False,
        )
        metadata = timeout_result.data.get("summary_metadata", {})
        checks.append(("Provider timeout uses one labeled fallback output", metadata.get("mode") == "deterministic_fallback" and len(list(root.glob("timeout_summary*.md"))) == 1))

        (root / "move_me.txt").write_text("move safely", encoding="utf-8")
        (root / "missing.txt").write_text("will disappear", encoding="utf-8")
        database = AuditDatabase(str(root / "partial.db"))
        partial_plan = WorkflowPlan(goal="Partial failure", steps=[
            WorkflowStep(id="move", tool=ToolName.MOVE_FILE, arguments={"source": "move_me.txt", "destination": "moved.txt"}, description="Move file", requires_confirmation=True, destructive=True),
            WorkflowStep(id="missing", tool=ToolName.MOVE_FILE, arguments={"source": "missing.txt", "destination": "never.txt"}, description="Missing file", requires_confirmation=True, destructive=True),
        ])
        partial_plan = enrich_plan(partial_plan, workspace, build_registry())
        (root / "missing.txt").unlink()
        partial = execute_workflow(partial_plan, workspace, build_registry(), database, False, ["move", "missing"])
        checks.append(("Partial failure preserves undo", partial.status == "partially_completed" and preview_undo(database, partial.workflow_id).available > 0))

        recovery_db = AuditDatabase(str(root / "recovery.db"))
        recovery_db.create_workflow("interrupted-demo", str(root), partial_plan)
        recovery_db.log_step("interrupted-demo", "move", "move_file", "completed", {}, {"ok": True, "message": "Previously completed"})
        recovered = recovery_db.mark_running_interrupted()
        detail = recovery_db.get_detail("interrupted-demo")
        checks.append(("Restart marks running workflow interrupted without replay", recovered == 1 and detail is not None and detail.status == "interrupted" and detail.completed == 1))

    for name, passed in checks:
        print(f"{'PASS' if passed else 'FAIL'}: {name}")
    return 0 if all(passed for _, passed in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
