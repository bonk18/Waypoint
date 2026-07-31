from pathlib import Path

from app.core.workspace import Workspace
from app.models.schemas import WorkflowPlan
from app.services.preconditions import enrich_plan
from app.tools.file_tools import build_registry
from app.tools.registry import ToolRegistry


def enriched_plan(
    plan: WorkflowPlan,
    workspace_path: Path,
    registry: ToolRegistry | None = None,
) -> WorkflowPlan:
    active_registry = registry or build_registry()
    return enrich_plan(plan, Workspace.from_path(workspace_path), active_registry)
