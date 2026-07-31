from __future__ import annotations

import asyncio
import json
from pathlib import Path
import pytest

from app.core.config import Settings
from app.core.workspace import Workspace
from app.models.schemas import OllamaHealth, OllamaModelInfo, PlanningSource, RiskLevel, ToolName, WorkflowPlan, WorkflowStep
from app.providers.base import ProviderPlanResult
from app.services.planner import PlannerError
from app.services.refinement import deterministic_refine, refine_plan
from app.services.validator import validate_plan
from app.tools.file_tools import build_registry


def base_plan() -> WorkflowPlan:
    return WorkflowPlan(goal="Organize", summary="Organize and report.", steps=[
        WorkflowStep(id="inspect", tool=ToolName.LIST_FILES, arguments={"path": "."}, description="Inspect files."),
        WorkflowStep(id="duplicates", tool=ToolName.MOVE_DUPLICATES_TO_TRASH, arguments={"path": "."}, description="Move duplicates.", risk_level=RiskLevel.MEDIUM, requires_confirmation=True, destructive=True),
        WorkflowStep(id="summary", tool=ToolName.SUMMARIZE_DOCUMENT, arguments={"source": "paper.pdf", "output": "summary.md"}, description="Write summary.md.", dependencies=["inspect"]),
    ])


def test_deterministic_step_and_duplicate_removal() -> None:
    refined = deterministic_refine(base_plan(), "Skip duplicate detection")
    assert refined is not None
    assert all(step.tool not in {ToolName.DETECT_DUPLICATES, ToolName.MOVE_DUPLICATES_TO_TRASH} for step in refined.steps)
    removed_by_id = deterministic_refine(base_plan(), "Remove step inspect")
    assert removed_by_id is not None
    assert "inspect" not in {step.id for step in removed_by_id.steps}
    assert removed_by_id.steps[-1].dependencies == []


def test_deterministic_output_change_and_pdf_filter(tmp_path: Path) -> None:
    renamed = deterministic_refine(base_plan(), "Save the summary as paper_notes.md")
    assert renamed is not None
    assert renamed.steps[-1].arguments["output"] == "paper_notes.md"
    filter_plan = WorkflowPlan(goal="Sort", steps=[WorkflowStep(id="sort", tool=ToolName.SORT_BY_EXTENSION, arguments={"path": "."}, description="Sort files.", risk_level=RiskLevel.MEDIUM, requires_confirmation=True, destructive=True)])
    filtered = deterministic_refine(filter_plan, "Only process PDFs")
    assert filtered is not None
    assert filtered.steps[0].arguments["extensions"] == [".pdf"]
    assert validate_plan(filtered, Workspace.from_path(tmp_path), build_registry()).safe


def test_non_deterministic_refinement_uses_ollama_and_replaces_plan(tmp_path: Path) -> None:
    class Provider:
        async def health_check(self):
            return OllamaHealth(available=True, base_url="http://127.0.0.1:11434", version="0.12")

        async def list_models(self):
            return [OllamaModelInfo(name="local:8b")]

        async def refine_plan(self, request):
            payload = {
                "goal": "Organize",
                "summary": "Organize and create a final report.",
                "steps": [
                    {
                        "id": "inspect", "tool": "list_files", "arguments": {"path": "."},
                        "description": "Inspect files.", "risk_level": "low",
                        "requires_confirmation": False, "destructive": False, "dependencies": [],
                    },
                    {
                        "id": "report", "tool": "generate_report",
                        "arguments": {"output": "completion_report.md"},
                        "description": "Create the requested report.", "risk_level": "low",
                        "requires_confirmation": False, "destructive": False, "dependencies": ["inspect"],
                    },
                ],
                "warnings": [], "unsupported_portions": [],
            }
            value = json.dumps(payload)
            return ProviderPlanResult(model=request.model, response_text=value, duration_ms=1, response_character_count=len(value))

    result = asyncio.run(refine_plan(
        base_plan(),
        "Organize files",
        "Create a final report with a custom overview",
        Workspace.from_path(tmp_path),
        Settings(ollama_planner_model="local:8b"),
        provider=Provider(),
    ))
    assert result.planning_source == PlanningSource.OLLAMA
    assert result.approval_required
    assert result.plan.plan_id is None
    assert all(not step.preconditions for step in result.plan.steps)
    assert result.changes.added_step_ids == ["report"]
    assert result.changes.removed_step_ids == ["duplicates", "summary"]


def test_refinement_rejects_unsupported_action_without_provider(tmp_path: Path) -> None:
    with pytest.raises(PlannerError, match="does not support"):
        asyncio.run(refine_plan(base_plan(), "Organize files", "Also open Spotify", Workspace.from_path(tmp_path), Settings()))


def test_refined_plan_always_requires_new_approval(tmp_path: Path) -> None:
    result = asyncio.run(refine_plan(
        base_plan(), "Organize files", "Keep the duplicates", Workspace.from_path(tmp_path), Settings(), preferred_source="mock",
    ))
    assert result.approval_required is True
    assert result.planning_source == PlanningSource.DETERMINISTIC_FALLBACK
