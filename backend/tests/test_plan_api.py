import asyncio
from pathlib import Path

from app.api.routes import generate_workflow_plan, refine_workflow_plan
from app.models.schemas import PlanGenerationRequest, PlanRefinementRequest, PlanningSource


def test_generate_and_refine_api_contracts(tmp_path: Path) -> None:
    (tmp_path / "a.txt").write_text("same", encoding="utf-8")
    (tmp_path / "b.txt").write_text("same", encoding="utf-8")
    generated = asyncio.run(generate_workflow_plan(PlanGenerationRequest(
        workspace=str(tmp_path), instruction="Organize files and move duplicates to Trash.", preferred_source="mock",
    )))
    assert generated.planning_source == PlanningSource.MOCK
    assert generated.approval_required

    refined = asyncio.run(refine_workflow_plan(PlanRefinementRequest(
        workspace=str(tmp_path),
        original_instruction="Organize files and move duplicates to Trash.",
        existing_plan=generated.plan,
        refinement_instruction="Keep the duplicates.",
        preferred_source="mock",
    )))
    assert refined.approval_required
    assert refined.planning_source == PlanningSource.DETERMINISTIC_FALLBACK
    assert refined.changes.removed_step_ids
