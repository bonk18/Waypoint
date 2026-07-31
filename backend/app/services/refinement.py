from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.core.config import Settings
from app.core.workspace import Workspace
from app.models.schemas import (
    ErrorCode,
    PlannerMetadata,
    PlanningSource,
    PlanChangeSummary,
    PlanRefinementResponse,
    RiskLevel,
    ToolName,
    WorkflowPlan,
    WorkflowStep,
)
from app.providers.base import LocalAIProvider, ProviderRefinementRequest
from app.providers.ollama import OllamaProviderError, select_planning_model
from app.services.local_ai import provider_for
from app.services.planner import (
    PlannerError,
    _draft_from_payload,
    _draft_to_plan,
    _extract_json_object,
    _metadata,
    _normalize_draft_payload,
    _provider_schema,
    _repair_prompt,
    _validation_errors,
    relevant_tools,
    unsupported_portions,
)
from app.services.validator import validate_plan
from app.tools.file_tools import build_registry


REMOVABLE_DUPLICATE_TOOLS = {ToolName.DETECT_DUPLICATES, ToolName.MOVE_DUPLICATES_TO_TRASH}
FILTERABLE_TOOLS = {
    ToolName.SORT_BY_EXTENSION,
    ToolName.SORT_BY_CATEGORY,
    ToolName.SORT_BY_DATE,
    ToolName.SORT_BY_SIZE,
    ToolName.DETECT_DUPLICATES,
    ToolName.MOVE_DUPLICATES_TO_TRASH,
}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}


def summarize_changes(before: WorkflowPlan, after: WorkflowPlan, warnings: list[str] | None = None, unsupported: list[str] | None = None) -> PlanChangeSummary:
    before_by_id = {step.id: step for step in before.steps}
    after_by_id = {step.id: step for step in after.steps}
    added = [step.id for step in after.steps if step.id not in before_by_id]
    removed = [step.id for step in before.steps if step.id not in after_by_id]
    registry = build_registry()

    def signature(step: WorkflowStep) -> dict[str, Any]:
        value = step.model_dump(exclude={"preconditions"})
        spec = registry.get(step.tool)
        if spec.argument_model:
            value["arguments"] = spec.argument_model.model_validate(step.arguments).model_dump()
        return value

    modified = [
        step.id for step in after.steps
        if step.id in before_by_id and signature(step) != signature(before_by_id[step.id])
    ]
    unchanged = [step.id for step in after.steps if step.id in before_by_id and step.id not in modified]
    dependency_changes = [
        step.id for step in after.steps
        if step.id in before_by_id and step.dependencies != before_by_id[step.id].dependencies
    ]
    path_keys = {"path", "source", "destination", "output", "sources", "new_name"}
    path_changes: list[str] = []
    output_changes: list[str] = []
    for step in after.steps:
        prior = before_by_id.get(step.id)
        if prior is None:
            continue
        changed_keys = {
            key for key in set(step.arguments) | set(prior.arguments)
            if step.arguments.get(key) != prior.arguments.get(key)
        }
        if changed_keys & path_keys:
            path_changes.append(step.id)
        if changed_keys & {"output", "destination", "new_name"}:
            output_changes.append(step.id)
    warning_changes = [] if before.warnings == after.warnings else ["Plan warnings changed."]
    parts: list[str] = []
    if added:
        parts.append(f"Added {len(added)} step{'s' if len(added) != 1 else ''}")
    if removed:
        parts.append(f"Removed {len(removed)} step{'s' if len(removed) != 1 else ''}")
    if modified:
        parts.append(f"Updated {len(modified)} step{'s' if len(modified) != 1 else ''}")
    if not parts:
        parts.append("No executable steps changed")
    return PlanChangeSummary(
        added_step_ids=added,
        removed_step_ids=removed,
        modified_step_ids=modified,
        unchanged_step_ids=unchanged,
        summary="; ".join(parts) + ".",
        warnings=warnings or [],
        unsupported_modifications=unsupported or [],
        dependency_changes=dependency_changes,
        path_changes=path_changes,
        output_changes=output_changes,
        warning_changes=warning_changes,
    )


def _clean_dependencies(steps: list[WorkflowStep]) -> list[WorkflowStep]:
    retained = {step.id for step in steps}
    return [step.model_copy(update={"dependencies": [dependency for dependency in step.dependencies if dependency in retained]}) for step in steps]


def deterministic_refine(plan: WorkflowPlan, instruction: str) -> WorkflowPlan | None:
    """Apply only narrowly recognized edits; return None when model judgment is required."""
    lowered = instruction.lower().strip()
    steps = [step.model_copy(deep=True) for step in plan.steps]
    changed = False

    step_match = re.search(r"(?:remove|skip)\s+step\s+([a-zA-Z0-9_-]+)", instruction, re.IGNORECASE)
    if step_match:
        step_id = step_match.group(1)
        updated = [step for step in steps if step.id != step_id]
        if len(updated) == len(steps):
            raise PlannerError(f"The plan does not contain step {step_id}.", "invalid_refinement")
        steps, changed = updated, True

    tool_match = re.search(r"(?:remove|skip)\s+(?:all\s+)?steps?\s+using\s+([a-z_]+)", lowered)
    if tool_match:
        tool_name = tool_match.group(1)
        updated = [step for step in steps if step.tool.value != tool_name]
        if len(updated) == len(steps):
            raise PlannerError(f"The plan does not use tool {tool_name}.", "invalid_refinement")
        steps, changed = updated, True

    if any(phrase in lowered for phrase in ("skip duplicate detection", "keep the duplicates", "do not handle duplicates", "remove duplicate handling")):
        updated = [step for step in steps if step.tool not in REMOVABLE_DUPLICATE_TOOLS]
        changed = changed or len(updated) != len(steps)
        steps = updated

    if any(phrase in lowered for phrase in ("do not create the zip", "do not create a zip", "remove archive creation", "skip the archive")):
        updated = [step for step in steps if step.tool != ToolName.CREATE_ZIP]
        changed = changed or len(updated) != len(steps)
        steps = updated

    output_match = re.search(r"save\s+(?:the\s+)?summary\s+as\s+([^\s]+)", instruction, re.IGNORECASE)
    if output_match:
        output = output_match.group(1).strip(".,'\"")
        if Path(output).name != output or not output.lower().endswith((".md", ".txt")):
            raise PlannerError("Summary output must be a Markdown or text filename inside the workspace.", "unsafe_refinement")
        found = False
        updated_steps: list[WorkflowStep] = []
        for step in steps:
            if step.tool == ToolName.SUMMARIZE_DOCUMENT or (step.tool == ToolName.WRITE_TEXT_FILE and "summary" in step.description.lower()):
                arguments = dict(step.arguments)
                arguments["output" if step.tool == ToolName.SUMMARIZE_DOCUMENT else "path"] = output
                step = step.model_copy(update={"arguments": arguments, "description": re.sub(r"summary(?:\.md|\.txt)?", output, step.description, flags=re.IGNORECASE)})
                found = True
            updated_steps.append(step)
        if not found:
            raise PlannerError("The current plan does not contain a summary output to rename.", "invalid_refinement")
        steps, changed = updated_steps, True

    if "only process pdf" in lowered or "only process .pdf" in lowered:
        updated_steps = []
        for step in steps:
            if step.tool in FILTERABLE_TOOLS:
                arguments = dict(step.arguments)
                arguments["extensions"] = [".pdf"]
                step = step.model_copy(update={"arguments": arguments, "description": f"{step.description.rstrip('.')} Only PDF files are included."})
                changed = True
            updated_steps.append(step)
        steps = updated_steps

    if "copy images instead of moving" in lowered:
        updated_steps = []
        converted = False
        for step in steps:
            source = str(step.arguments.get("source", ""))
            if step.tool == ToolName.MOVE_FILE and (Path(source).suffix.lower() in IMAGE_EXTENSIONS or "image" in step.description.lower()):
                step = step.model_copy(update={
                    "tool": ToolName.COPY_FILE,
                    "description": step.description.replace("Move", "Copy").replace("move", "copy"),
                    "risk_level": RiskLevel.LOW,
                    "requires_confirmation": False,
                    "destructive": False,
                })
                converted = True
            updated_steps.append(step)
        if not converted:
            raise PlannerError("The current plan has no image move steps to convert.", "invalid_refinement")
        steps, changed = updated_steps, True

    if "also generate a completion report" in lowered or "add a completion report" in lowered:
        if not any(step.tool == ToolName.GENERATE_REPORT for step in steps):
            existing_ids = {step.id for step in steps}
            step_id = "step_report"
            index = 2
            while step_id in existing_ids:
                step_id = f"step_report_{index}"
                index += 1
            steps.append(WorkflowStep(
                id=step_id,
                tool=ToolName.GENERATE_REPORT,
                arguments={"output": "completion_report.md"},
                description="Generate a Markdown completion report.",
                risk_level=RiskLevel.LOW,
            ))
            changed = True

    if not changed:
        return None
    if not steps:
        raise PlannerError("The refinement would remove every executable step.", "invalid_refinement")
    metadata = PlannerMetadata(planning_source=PlanningSource.DETERMINISTIC_FALLBACK)
    return plan.model_copy(update={
        "steps": _clean_dependencies(steps),
        "planning_source": PlanningSource.DETERMINISTIC_FALLBACK,
        "planner_metadata": metadata,
    })


def _validated_response(before: WorkflowPlan, after: WorkflowPlan, workspace: Workspace, source: PlanningSource, model: str | None = None) -> PlanRefinementResponse:
    validation = validate_plan(after, workspace, build_registry())
    if not validation.safe:
        raise PlannerError("The refined plan did not pass safety validation.", "safety_validation")
    changes = summarize_changes(before, after)
    return PlanRefinementResponse(
        plan=after,
        changes=changes,
        planning_source=source,
        model=model,
        warnings=after.warnings,
        approval_required=True,
        metadata=after.planner_metadata,
    )


async def refine_plan(
    existing_plan: WorkflowPlan,
    original_instruction: str,
    refinement_instruction: str,
    workspace: Workspace,
    settings: Settings,
    preferred_source: str = "ollama",
    allow_fallback: bool | None = None,
    client: Any | None = None,
    provider: LocalAIProvider | None = None,
) -> PlanRefinementResponse:
    unsupported = unsupported_portions(refinement_instruction)
    if unsupported:
        raise PlannerError("This refinement requests actions the current tool registry does not support.", "unsupported_request")
    deterministic = deterministic_refine(existing_plan, refinement_instruction)
    if deterministic is not None:
        return _validated_response(existing_plan, deterministic, workspace, PlanningSource.DETERMINISTIC_FALLBACK)
    if preferred_source == "deterministic" or not settings.ollama_enabled:
        raise PlannerError(
            "This change needs local model interpretation. Enable Ollama or use a deterministic refinement.",
            "refinement_unsupported",
            code=ErrorCode.REFINEMENT_UNSUPPORTED,
            status_code=422,
        )

    started = time.perf_counter()
    active_provider = provider or client or provider_for(settings)
    registry = build_registry()
    offered = relevant_tools(
        f"{original_instruction}\n{refinement_instruction}",
        registry,
    )
    schema = _provider_schema(registry, offered, settings.ollama_max_plan_steps)
    semantic_plan = existing_plan.model_dump(
        mode="json",
        exclude={
            "plan_id",
            "revision",
            "integrity_hash",
            "workspace_identity",
            "precondition_schema_version",
        },
    )
    for step in semantic_plan["steps"]:
        step.pop("preconditions", None)
    prompt = (
        "Return one complete replacement workflow JSON object only. Preserve unaffected steps and apply "
        "the requested change. Use only allowed tools and exact schemas. Paths must be workspace-relative. "
        "Never include hashes, preconditions, plan identity, approval, integrity, execution data, shell "
        "commands, or reasoning.\n"
        + json.dumps({
            "original_instruction": original_instruction,
            "current_plan": semantic_plan,
            "refinement": refinement_instruction,
            "allowed_tools": [tool.value for tool in offered],
            "required_schema": schema,
        }, separators=(",", ":"), ensure_ascii=True)
    )
    try:
        health = await active_provider.health_check()
        if not health.available:
            raise PlannerError(
                "Ollama is unavailable for this refinement.",
                "ollama_refinement_unavailable",
                code=ErrorCode.OLLAMA_REFINEMENT_UNAVAILABLE,
                retryable=True,
                status_code=503,
            )
        models = await active_provider.list_models()
        model = select_planning_model(settings.ollama_planner_model, models)
    except OllamaProviderError as exc:
        code = (
            ErrorCode.OLLAMA_REFINEMENT_MODEL_NOT_FOUND
            if exc.code in {ErrorCode.OLLAMA_MODEL_NOT_FOUND, ErrorCode.OLLAMA_MODEL_NOT_CONFIGURED}
            else ErrorCode.OLLAMA_REFINEMENT_UNAVAILABLE
        )
        raise PlannerError(
            str(exc), "ollama_refinement", code=code,
            retryable=exc.retryable, status_code=exc.status_code,
        ) from exc

    attempts = 0
    repair = False
    normalized = False
    response_chars = 0
    invalid_response = ""
    errors: list[str] = []
    while attempts < 2:
        attempts += 1
        request_prompt = (
            prompt
            if attempts == 1
            else _repair_prompt(refinement_instruction, invalid_response, errors, offered, schema)
        )
        try:
            result = await active_provider.refine_plan(ProviderRefinementRequest(
                model=model,
                prompt=request_prompt,
                json_schema=schema,
                keep_alive=settings.ollama_keep_alive,
                temperature=settings.ollama_temperature,
            ))
            invalid_response = result.response_text
            response_chars += result.response_character_count
            payload, extracted = _extract_json_object(result.response_text)
            normalized = normalized or extracted or _normalize_draft_payload(payload)
            draft = _draft_from_payload(payload)
            metadata = _metadata(
                PlanningSource.OLLAMA, result.model, started, attempts, repair, True,
                prompt_chars=len(prompt), response_chars=response_chars,
                normalized=normalized, offered_tools=len(offered),
                server_version=health.version,
            )
            plan = _draft_to_plan(draft, metadata, [])
            errors = _validation_errors(
                plan, workspace, registry, offered, settings.ollama_max_plan_steps,
            )
            if errors:
                raise ValueError("; ".join(errors))
            # Trusted state is always recaptured after this service returns.
            plan = plan.model_copy(update={
                "steps": [step.model_copy(update={"preconditions": []}) for step in plan.steps],
                "plan_id": None,
                "revision": 0,
                "integrity_hash": None,
                "workspace_identity": None,
            })
            return _validated_response(
                existing_plan, plan, workspace, PlanningSource.OLLAMA, result.model,
            )
        except OllamaProviderError as exc:
            code = (
                ErrorCode.OLLAMA_REFINEMENT_CONTEXT_LIMIT
                if exc.code == ErrorCode.OLLAMA_CONTEXT_LIMIT
                else ErrorCode.OLLAMA_REFINEMENT_UNAVAILABLE
            )
            raise PlannerError(
                str(exc), "ollama_refinement", code=code,
                retryable=exc.retryable, status_code=exc.status_code,
            ) from exc
        except (ValidationError, ValueError, json.JSONDecodeError) as exc:
            errors = errors or [str(exc)[:600]]
            if attempts == 1:
                repair = True
                continue
            raise PlannerError(
                "The local model could not produce a safe replacement plan after one repair attempt.",
                "ollama_refinement_invalid",
                code=ErrorCode.OLLAMA_REFINEMENT_REPAIR_FAILED,
                status_code=422,
            ) from exc
    raise PlannerError(
        "The local refinement could not be validated.",
        "ollama_refinement_invalid",
        code=ErrorCode.OLLAMA_REFINEMENT_INVALID,
        status_code=422,
    )
