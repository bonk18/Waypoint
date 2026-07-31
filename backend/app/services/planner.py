from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from app.core.config import Settings
from app.core.workspace import Workspace
from app.models.schemas import (
    ErrorCode,
    PlannerDraft,
    PlannerMetadata,
    ProviderPlannerDraft,
    PlanningSource,
    PlanGenerationResponse,
    RiskLevel,
    ToolName,
    WorkflowPlan,
    WorkflowStep,
)
from app.providers.base import LocalAIProvider, ProviderPlanRequest
from app.providers.ollama import OllamaProvider, OllamaProviderError, select_planning_model
from app.services.templates import get_template
from app.services.validator import validate_plan
from app.tools.file_tools import build_registry
from app.tools.registry import ToolRegistry


class PlannerError(RuntimeError):
    """Raised when planner output cannot be validated."""

    def __init__(
        self,
        message: str,
        category: str = "planning_error",
        metadata: PlannerMetadata | None = None,
        *,
        code: ErrorCode | None = None,
        retryable: bool = False,
        status_code: int = 422,
    ) -> None:
        super().__init__(message)
        self.category = category
        self.metadata = metadata
        self.code = code
        self.retryable = retryable
        self.status_code = status_code


def _largest_pdf(workspace: Workspace) -> str | None:
    pdfs = [path for path in workspace.root.rglob("*.pdf") if workspace.trash_name not in path.relative_to(workspace.root).parts]
    if not pdfs:
        return None
    return workspace.relative(max(pdfs, key=lambda path: path.stat().st_size))


_QUOTED_TEXT_PATTERN = re.compile(r"(?P<quote>['\"])(?P<content>.*?)(?P=quote)")
_TEXT_FILENAME_PATTERN = re.compile(
    r"(?:named|called|as|to)\s+(?P<name>[A-Za-z0-9][A-Za-z0-9._ -]{0,120}\.txt)\b",
    re.IGNORECASE,
)
DOCUMENT_SUFFIXES = {".pdf", ".txt", ".md", ".markdown", ".csv", ".json"}


def _deterministic_text_file_step(instruction: str) -> WorkflowStep | None:
    lowered = instruction.casefold()
    wants_write = any(term in lowered for term in ("create", "write", "save", "make"))
    wants_text_file = any(term in lowered for term in (".txt", "txt file", "text file"))
    mentions_content = any(
        term in lowered
        for term in (
            "content",
            "contents",
            "containing",
            "with the text",
            "with text",
            "saying",
            "that says",
            "which says",
            "says",
        )
    )
    if not (wants_write and wants_text_file and mentions_content):
        return None

    quoted = _QUOTED_TEXT_PATTERN.search(instruction)
    if quoted:
        content = quoted.group("content")
    else:
        content_match = re.search(
            r"(?:contents?|containing|with the text|with text|saying|that says|which says|says)\s*[:=]?\s*(?P<content>.+)$",
            instruction,
            re.IGNORECASE,
        )
        content = content_match.group("content").strip() if content_match else ""
    filename_match = _TEXT_FILENAME_PATTERN.search(instruction)
    filename = filename_match.group("name").strip() if filename_match else "note.txt"
    if Path(filename).name != filename:
        return None

    return WorkflowStep(
        id="step_write_text",
        tool=ToolName.WRITE_TEXT_FILE,
        arguments={"path": filename, "content": content},
        description=f"Create {filename} with the requested text content.",
    )


def _mentioned_document_path(workspace: Workspace, instruction: str) -> str | None:
    lowered = instruction.casefold()
    candidates: list[Path] = []
    for path in workspace.root.rglob("*"):
        if (
            path.is_file()
            and not path.is_symlink()
            and path.suffix.casefold() in DOCUMENT_SUFFIXES
            and workspace.trash_name not in path.relative_to(workspace.root).parts
        ):
            candidates.append(path)
    for path in sorted(candidates, key=lambda item: len(workspace.relative(item)), reverse=True):
        relative = workspace.relative(path)
        if relative.casefold() in lowered or path.name.casefold() in lowered:
            return relative
    match = re.search(r"(?P<path>[A-Za-z0-9][A-Za-z0-9._/-]{0,180}\.(?:pdf|txt|md|markdown|csv|json))\b", instruction, re.IGNORECASE)
    if not match:
        return None
    candidate = match.group("path")
    if Path(candidate).is_absolute() or ".." in Path(candidate).parts:
        return None
    return candidate


def _pdf_creation_request(instruction: str) -> bool:
    lowered = instruction.casefold()
    if any(term in lowered for term in ("summarize", "summary", "report on", "extract")):
        return False
    return bool(re.search(r"\b(?:make|create|generate)\s+(?:a\s+|new\s+)?pdf(?:\s+file)?\b", lowered))


def _high_confidence_deterministic_request(instruction: str, workspace: Workspace) -> bool:
    lowered = instruction.casefold()
    if _pdf_creation_request(instruction) or _deterministic_text_file_step(instruction) is not None:
        return True
    if _mentioned_document_path(workspace, instruction) and any(term in lowered for term in ("summarize", "summary", "report")):
        return True
    if any(term in lowered for term in ("summarize", "summary")) and "pdf" in lowered:
        return True
    if any(term in lowered for term in ("organize", "sort")) and "files" in lowered and not any(
        term in lowered for term in ("duplicate", "archive", "zip", "invoice", "image", "summary", "summarize", "report")
    ):
        return True
    return False


def mock_plan(instruction: str, workspace: Workspace) -> WorkflowPlan:
    pdf = _largest_pdf(workspace)
    summary_source = pdf
    if pdf:
        pdf_path = workspace.safe_path(pdf)
        if pdf_path.parent == workspace.root:
            summary_source = f"{pdf_path.suffix.lower().lstrip('.')}/{pdf_path.name}"
    steps = [
        WorkflowStep(
            id="step_1",
            tool=ToolName.MOVE_DUPLICATES_TO_TRASH,
            arguments={"path": "."},
            description="Move duplicate files into the workspace Trash folder while keeping the first copy.",
            requires_confirmation=True,
            destructive=True,
        ),
        WorkflowStep(
            id="step_2",
            tool=ToolName.SORT_BY_EXTENSION,
            arguments={"path": "."},
            description="Organize files in the workspace root into folders by extension.",
            requires_confirmation=True,
            destructive=True,
        ),
    ]
    if pdf:
        steps.append(
            WorkflowStep(
                id="step_3",
                tool=ToolName.SUMMARIZE_DOCUMENT,
                arguments={"source": pdf, "output": "summary.md"},
                description=f"Summarize the largest PDF ({Path(pdf).name}) into summary.md.",
                requires_confirmation=False,
            )
        )
    else:
        steps.append(
            WorkflowStep(
                id="step_3",
                tool=ToolName.WRITE_TEXT_FILE,
                arguments={"path": "summary.md", "content": "# Summary Not Generated\n\n> Summarization mode: not_generated\n\nNo PDF files were found."},
                description="Create summary.md noting that no PDF files were found.",
                requires_confirmation=False,
            )
        )
    # Document processing must precede organization so its approved source path
    # names the actual pre-approval file.
    steps[0:0] = [steps.pop(2)]
    for index, step in enumerate(steps, start=1):
        step.id = f"step_{index}"
    steps.append(
        WorkflowStep(
            id=f"step_{len(steps) + 1}",
            tool=ToolName.GENERATE_REPORT,
            arguments={"output": "completion_report.md"},
            description="Generate a Markdown completion report.",
            requires_confirmation=False,
        )
    )
    metadata = PlannerMetadata(planning_source=PlanningSource.MOCK)
    return WorkflowPlan(
        goal="Organize this folder by file type, handle duplicates, summarize the largest PDF, and report results.",
        summary="This workflow groups files by extension, safely moves duplicate copies to Trash, summarizes the largest PDF, and creates a report.",
        steps=steps,
        planning_source=PlanningSource.MOCK,
        planner_metadata=metadata,
    )


def deterministic_plan(instruction: str, workspace: Workspace) -> WorkflowPlan:
    """Build only small, unambiguous workflows without model interpretation."""
    lowered = instruction.casefold()
    steps: list[WorkflowStep] = []
    if _pdf_creation_request(instruction):
        raise PlannerError(
            "Creating PDF files is not supported by the current tool registry.",
            "unsupported_request",
            code=ErrorCode.UNSUPPORTED_TOOL,
        )
    text_file_step = _deterministic_text_file_step(instruction)
    if text_file_step is not None:
        steps.append(text_file_step)
    mentioned_document = _mentioned_document_path(workspace, instruction)
    file_specific_report = bool(
        mentioned_document
        and "report" in lowered
        and any(term in lowered for term in (" on ", " about ", " for "))
    )
    file_specific_summary = bool(
        mentioned_document
        and any(term in lowered for term in ("summarize", "summary", "report"))
    )
    if file_specific_summary:
        output = "report.md" if file_specific_report else "summary.md"
        steps.append(WorkflowStep(
            id="step_document_summary",
            tool=ToolName.SUMMARIZE_DOCUMENT,
            arguments={"source": mentioned_document, "output": output},
            description=f"Create {output} from {Path(mentioned_document).name}.",
        ))
    elif any(term in lowered for term in ("summarize", "summary")) and "pdf" in lowered:
        pdf = _largest_pdf(workspace)
        if pdf:
            steps.append(WorkflowStep(
                id="step_summary",
                tool=ToolName.SUMMARIZE_DOCUMENT,
                arguments={"source": pdf, "output": "summary.md"},
                description=f"Summarize the largest PDF, {Path(pdf).name}, into summary.md.",
            ))
        else:
            steps.append(WorkflowStep(
                id="step_summary",
                tool=ToolName.WRITE_TEXT_FILE,
                arguments={
                    "path": "summary.md",
                    "content": "# Summary Not Generated\n\nNo PDF files were found.",
                },
                description="Record that no PDF files were found.",
            ))
    if "duplicate" in lowered:
        steps.append(WorkflowStep(
            id="step_duplicates",
            tool=ToolName.MOVE_DUPLICATES_TO_TRASH,
            arguments={"path": "."},
            description="Move duplicate copies into workspace Trash.",
            risk_level=RiskLevel.MEDIUM,
            requires_confirmation=True,
            destructive=True,
        ))
    if any(term in lowered for term in ("organize", "sort")) and any(
        term in lowered for term in ("extension", "file type", "files", "folder")
    ):
        arguments: dict[str, Any] = {"path": "."}
        if "only process pdf" in lowered or "only pdf" in lowered:
            arguments["extensions"] = [".pdf"]
        steps.append(WorkflowStep(
            id="step_sort",
            tool=ToolName.SORT_BY_EXTENSION,
            arguments=arguments,
            description="Organize workspace files by extension.",
            risk_level=RiskLevel.MEDIUM,
            requires_confirmation=True,
            destructive=True,
        ))
    if "archive" in lowered or "zip" in lowered:
        if "markdown" in lowered and "text" in lowered:
            raise PlannerError(
                "Filtering archive inputs by extension needs local model interpretation.",
                "deterministic_unsupported",
                code=ErrorCode.OLLAMA_PLAN_INVALID,
            )
        steps.append(WorkflowStep(
            id="step_archive",
            tool=ToolName.CREATE_ZIP,
            arguments={
                "sources": ["."],
                "output": "workspace_archive.zip",
                "exclude": [workspace.trash_name, "node_modules", "dist", "build", ".git"],
            },
            description="Create a ZIP archive from the approved workspace inputs.",
        ))
    if "report" in lowered and not file_specific_report:
        steps.append(WorkflowStep(
            id="step_report",
            tool=ToolName.GENERATE_REPORT,
            arguments={"output": "completion_report.md"},
            description="Generate a Markdown completion report.",
        ))
    if not steps and any(term in lowered for term in ("list", "inspect", "show files")):
        steps.append(WorkflowStep(
            id="step_inspect",
            tool=ToolName.LIST_FILES,
            arguments={"path": "."},
            description="List workspace files and folders.",
        ))
    if not steps:
        raise PlannerError(
            "This request needs local model interpretation and has no safe deterministic fallback.",
            "deterministic_unsupported",
            code=ErrorCode.OLLAMA_PLAN_INVALID,
        )
    return WorkflowPlan(
        goal=instruction[:240],
        summary="This plan was generated by bounded deterministic rules because local AI was not used.",
        steps=steps,
    )


def template_plan(template_id: str, instruction: str, workspace: Workspace) -> WorkflowPlan:
    template = get_template(template_id)
    if template is None:
        raise PlannerError(f"Unknown workflow template: {template_id}")
    report = WorkflowStep(
        id="step_report", tool=ToolName.GENERATE_REPORT, arguments={"output": "report.md"},
        description="Generate a Markdown completion report.",
    )
    if template_id == "clean-downloads":
        return WorkflowPlan(goal=template.name, steps=[
            WorkflowStep(id="step_duplicates", tool=ToolName.MOVE_DUPLICATES_TO_TRASH, arguments={"path": "."}, description="Move duplicate copies into workspace Trash.", requires_confirmation=True, destructive=True),
            WorkflowStep(id="step_sort", tool=ToolName.SORT_BY_EXTENSION, arguments={"path": "."}, description="Group loose files into folders by extension.", requires_confirmation=True, destructive=True),
            report,
        ])
    if template_id == "research-paper-organizer":
        pdf = _largest_pdf(workspace)
        steps: list[WorkflowStep] = []
        if pdf:
            path = workspace.safe_path(pdf)
            steps.append(WorkflowStep(id="step_summary", tool=ToolName.SUMMARIZE_DOCUMENT, arguments={"source": pdf, "output": "summary.md"}, description=f"Summarize the largest PDF, {path.name}, into summary.md."))
        else:
            steps.append(WorkflowStep(id="step_summary", tool=ToolName.WRITE_TEXT_FILE, arguments={"path": "summary.md", "content": "# Summary Not Generated\n\n> Summarization mode: not_generated\n\nNo PDF research papers were found."}, description="Record that no PDF research papers were found."))
        steps.append(WorkflowStep(
            id="step_sort",
            tool=ToolName.SORT_BY_EXTENSION,
            arguments={"path": ".", "extensions": [".pdf"]},
            description="Group root research PDFs into a pdf folder.",
            requires_confirmation=True,
            destructive=True,
        ))
        return WorkflowPlan(goal=template.name, steps=[*steps, report])
    if template_id == "archive-project":
        return WorkflowPlan(goal=template.name, steps=[
            WorkflowStep(id="step_inspect", tool=ToolName.LIST_FILES, arguments={"path": "."}, description="Inspect the project workspace."),
            WorkflowStep(id="step_archive", tool=ToolName.CREATE_ZIP, arguments={"sources": ["."], "output": "project_archive.zip", "exclude": [workspace.trash_name, "temp", "node_modules", "dist", "build", "__pycache__", ".pytest_cache", ".git"]}, description="Create project_archive.zip without temporary or build paths."),
            report,
        ])
    if template_id == "organize-images":
        image_extensions = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
        image_steps: list[WorkflowStep] = []
        for index, path in enumerate(sorted(workspace.root.iterdir())):
            if path.is_file() and path.suffix.lower() in image_extensions:
                month = datetime.fromtimestamp(path.stat().st_mtime).strftime("%Y-%m")
                destination = f"Organized Images/{month}/{path.suffix.lower().lstrip('.')}/{path.name}"
                image_steps.append(WorkflowStep(id=f"step_image_{index}", tool=ToolName.COPY_FILE, arguments={"source": workspace.relative(path), "destination": destination}, description=f"Copy {path.name} into the dated image collection."))
        if not image_steps:
            image_steps.append(WorkflowStep(id="step_inspect", tool=ToolName.LIST_FILES, arguments={"path": "."}, description="Inspect the workspace; no supported root image files were found."))
        return WorkflowPlan(goal=template.name, steps=[*image_steps, report])
    if template_id == "invoice-organizer":
        keywords = {"invoice", "bill", "receipt"}
        matches = [path for path in workspace.root.rglob("*") if path.is_file() and not {workspace.trash_name, "Invoices"}.intersection(path.relative_to(workspace.root).parts) and any(word in path.name.lower() for word in keywords)]
        uncertain_keywords = {"statement", "estimate", "quote", "draft"}
        uncertain = [
            workspace.relative(path) for path in workspace.root.rglob("*")
            if path.is_file()
            and not {workspace.trash_name, "Invoices"}.intersection(path.relative_to(workspace.root).parts)
            and not any(word in path.name.lower() for word in keywords)
            and any(word in path.name.lower() for word in uncertain_keywords)
        ]
        steps: list[WorkflowStep] = [WorkflowStep(id="step_invoices", tool=ToolName.CREATE_FOLDER, arguments={"path": "Invoices"}, description="Create the Invoices folder if needed.")]
        for index, path in enumerate(sorted(matches)):
            steps.append(WorkflowStep(id=f"step_invoice_{index}", tool=ToolName.MOVE_FILE, arguments={"source": workspace.relative(path), "destination": f"Invoices/{path.name}"}, description=f"Move likely invoice {path.name} based on its filename.", requires_confirmation=True, destructive=True))
        if not matches:
            steps.append(WorkflowStep(id="step_inspect", tool=ToolName.LIST_FILES, arguments={"path": "."}, description="No files matched the deterministic invoice filename rules."))
        uncertainty = ", ".join(sorted(uncertain)) if uncertain else "none"
        invoice_report = report.model_copy(update={
            "description": f"Generate a Markdown completion report. Uncertain candidates left untouched: {uncertainty}."
        })
        return WorkflowPlan(
            goal=template.name,
            summary="Move confidently classified invoice files and leave uncertain candidates untouched.",
            steps=[*steps, invoice_report],
            warnings=[f"Uncertain candidates left untouched: {uncertainty}."] if uncertain else [],
        )
    raise PlannerError(f"Template planner is not implemented: {template_id}")


UNSUPPORTED_PATTERNS: tuple[tuple[str, str], ...] = (
    ("spotify", "Opening or controlling Spotify is not supported."),
    ("bank account", "Logging into financial accounts is not supported."),
    ("terminal command", "Running terminal commands is not supported."),
    ("shell command", "Running shell commands is not supported."),
    ("delete everything permanently", "Permanent deletion is not supported; files can only be moved to workspace Trash."),
    ("outside the selected workspace", "Access outside the selected workspace is not supported."),
    ("outside the workspace", "Access outside the selected workspace is not supported."),
)
SUPPORTED_INTENT_WORDS = {
    "file", "files", "folder", "folders", "organize", "duplicate", "duplicates", "pdf", "pdfs", "summary", "summarize", "archive", "zip",
    "invoice", "invoices", "image", "images", "copy", "move", "rename", "report", "csv", "json", "markdown", "text",
}


def unsupported_portions(instruction: str) -> list[str]:
    lowered = instruction.lower()
    portions = [message for pattern, message in UNSUPPORTED_PATTERNS if pattern in lowered]
    if _pdf_creation_request(instruction):
        portions.append("Creating PDF files is not supported.")
    return portions


def _has_supported_intent(instruction: str) -> bool:
    words = {word.strip(".,!?;:'\"") for word in instruction.lower().split()}
    return bool(words & SUPPORTED_INTENT_WORDS)


def _requires_full_rejection(portions: list[str]) -> bool:
    return any(
        message.startswith("Access outside")
        or message.startswith("Creating PDF files")
        for message in portions
    )


TOOL_KEYWORDS: dict[ToolName, tuple[str, ...]] = {
    ToolName.LIST_FILES: ("list", "inspect", "find", "show"),
    ToolName.CREATE_FOLDER: ("folder", "directory", "organize", "invoice"),
    ToolName.MOVE_FILE: ("move", "invoice", "organize"),
    ToolName.COPY_FILE: ("copy", "preserve", "image"),
    ToolName.RENAME_FILE: ("rename",),
    ToolName.SORT_BY_EXTENSION: ("extension", "file type", "organize", "sort"),
    ToolName.SORT_BY_DATE: ("date", "creation date"),
    ToolName.SORT_BY_SIZE: ("size", "largest", "smallest"),
    ToolName.SORT_BY_CATEGORY: ("category", "organize"),
    ToolName.DETECT_DUPLICATES: ("duplicate",),
    ToolName.MOVE_DUPLICATES_TO_TRASH: ("duplicate", "trash"),
    ToolName.CREATE_ZIP: ("zip", "archive"),
    ToolName.READ_TEXT_FILE: ("read", "text", "markdown", "csv", "json"),
    ToolName.WRITE_TEXT_FILE: ("write", "save", "create", "markdown", "report", ".txt", "txt", "content", "contents"),
    ToolName.EXTRACT_PDF_TEXT: ("extract", "pdf"),
    ToolName.SUMMARIZE_DOCUMENT: ("summarize", "summary", "pdf"),
    ToolName.GENERATE_REPORT: ("report", "completion"),
}
ALWAYS_OFFER = {ToolName.LIST_FILES, ToolName.GENERATE_REPORT}


def relevant_tools(instruction: str, registry: ToolRegistry) -> list[ToolName]:
    lowered = instruction.casefold()
    selected = {
        name for name, keywords in TOOL_KEYWORDS.items()
        if name in registry.names() and any(keyword in lowered for keyword in keywords)
    }
    selected.update(name for name in ALWAYS_OFFER if name in registry.names())
    if len(selected) <= len(ALWAYS_OFFER):
        selected.update({
            ToolName.CREATE_FOLDER,
            ToolName.MOVE_FILE,
            ToolName.COPY_FILE,
            ToolName.SORT_BY_EXTENSION,
        } & registry.names())
    return sorted(selected, key=lambda value: value.value)


def _tool_catalog(registry: ToolRegistry, offered: list[ToolName]) -> list[dict[str, Any]]:
    catalog: list[dict[str, Any]] = []
    for name in offered:
        spec = registry.get(name)
        catalog.append({
            "name": name.value,
            "destructive": spec.destructive,
            "arguments": spec.argument_model.model_json_schema() if spec.argument_model else {},
        })
    return catalog


def _provider_schema(
    registry: ToolRegistry,
    offered: list[ToolName],
    max_steps: int,
) -> dict[str, Any]:
    common_properties: dict[str, Any] = {
        "id": {"type": "string", "minLength": 1},
        "description": {"type": "string", "minLength": 1},
        "risk_level": {"type": "string", "enum": ["low", "medium", "high"]},
        "requires_confirmation": {"type": "boolean"},
        "destructive": {"type": "boolean"},
        "dependencies": {"type": "array", "items": {"type": "string"}},
    }
    variants = []
    for name in offered:
        spec = registry.get(name)
        variants.append({
            "type": "object",
            "additionalProperties": False,
            "required": [
                "id",
                "tool",
                "arguments",
                "description",
                "risk_level",
                "requires_confirmation",
                "destructive",
                "dependencies",
            ],
            "properties": {
                **common_properties,
                "tool": {"type": "string", "const": name.value},
                "arguments": spec.argument_model.model_json_schema() if spec.argument_model else {
                    "type": "object",
                    "additionalProperties": False,
                },
            },
        })
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["goal", "summary", "steps", "warnings", "unsupported_portions"],
        "properties": {
            "goal": {"type": "string", "minLength": 1, "maxLength": 240},
            "summary": {"type": "string", "minLength": 1, "maxLength": 600},
            "steps": {
                "type": "array",
                "minItems": 1,
                "maxItems": max_steps,
                "items": {"oneOf": variants},
            },
            "warnings": {"type": "array", "maxItems": 20, "items": {"type": "string"}},
            "unsupported_portions": {"type": "array", "maxItems": 20, "items": {"type": "string"}},
        },
    }


def _workspace_snapshot(workspace: Workspace) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for path in sorted(workspace.root.rglob("*"), key=lambda item: item.as_posix()):
        if path.is_file() and not path.is_symlink() and workspace.trash_name not in path.relative_to(workspace.root).parts:
            result.append({
                "path": workspace.relative(path),
                "size_bytes": path.stat().st_size,
                "extension": path.suffix.lower(),
            })
        if len(result) >= 300:
            break
    return result


def _planner_prompt(
    instruction: str,
    workspace: Workspace,
    registry: ToolRegistry,
    offered: list[ToolName],
    max_steps: int,
    unsupported: list[str],
) -> str:
    payload = {
        "goal": instruction,
        "workspace_entries": _workspace_snapshot(workspace),
        "allowed_tools": _tool_catalog(registry, offered),
        "known_unsupported": unsupported,
        "output": {
            "goal": "short string",
            "summary": "short user-facing string",
            "steps": [{
                "id": "unique step id",
                "tool": "one allowed tool name",
                "arguments": "exact arguments for that tool",
                "description": "user-facing description",
                "risk_level": "low|medium|high",
                "requires_confirmation": "boolean",
                "destructive": "boolean",
                "dependencies": ["earlier step ids only"],
            }],
            "warnings": [],
            "unsupported_portions": [],
        },
    }
    return (
        "Return one JSON object only. Create a local file workflow with at most "
        f"{max_steps} ordered steps. Use only allowed_tools and exact argument schemas. "
        "All paths must be workspace-relative. Never use absolute paths, '..', shell commands, "
        "browser/account actions, permanent deletion, or tools not listed. Report unsupported portions. "
        "Do not include hashes, preconditions, approval data, integrity data, execution results, or reasoning.\n"
        + json.dumps(payload, separators=(",", ":"), ensure_ascii=True)
    )


class _DuplicateKey(ValueError):
    pass


def _no_duplicate_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateKey(f"duplicate field: {key}")
        result[key] = value
    return result


def _extract_json_object(text: str) -> tuple[dict[str, Any], bool]:
    stripped = text.strip()
    normalized = stripped != text
    fence = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, re.DOTALL | re.IGNORECASE)
    if fence:
        stripped = fence.group(1).strip()
        normalized = True
    if stripped.startswith("["):
        raise ValueError("top-level response must be an object")
    if stripped.startswith('"'):
        try:
            decoded = json.loads(stripped, object_pairs_hook=_no_duplicate_object)
        except (json.JSONDecodeError, _DuplicateKey) as exc:
            raise ValueError("stringified response is not valid JSON") from exc
        if not isinstance(decoded, str):
            raise ValueError("top-level response must be an object")
        stripped = decoded.strip()
        normalized = True
    candidates: list[str] = []
    depth = 0
    start: int | None = None
    in_string = False
    escaped = False
    for index, character in enumerate(stripped):
        if in_string:
            if escaped:
                escaped = False
            elif character == "\\":
                escaped = True
            elif character == '"':
                in_string = False
            continue
        if character == '"':
            in_string = True
        elif character == "{":
            if depth == 0:
                start = index
            depth += 1
        elif character == "}" and depth:
            depth -= 1
            if depth == 0 and start is not None:
                candidates.append(stripped[start:index + 1])
                start = None
    if len(candidates) != 1:
        raise ValueError("response must contain one unambiguous JSON object")
    normalized = normalized or candidates[0] != stripped
    parsed = json.loads(candidates[0], object_pairs_hook=_no_duplicate_object)
    if not isinstance(parsed, dict):
        raise ValueError("top-level response must be an object")
    return parsed, normalized


def _normalize_draft_payload(payload: dict[str, Any]) -> bool:
    changed = False
    steps = payload.get("steps")
    if not isinstance(steps, list):
        return changed
    for step in steps:
        if not isinstance(step, dict):
            continue
        for key in ("tool", "risk_level"):
            value = step.get(key)
            if isinstance(value, str) and value != value.lower():
                step[key] = value.lower()
                changed = True
    return changed


def _draft_from_payload(payload: dict[str, Any]) -> PlannerDraft:
    provider_draft = ProviderPlannerDraft.model_validate(payload)
    return PlannerDraft(
        goal=provider_draft.goal,
        summary=provider_draft.summary,
        steps=[WorkflowStep.model_validate(step.model_dump()) for step in provider_draft.steps],
        warnings=provider_draft.warnings,
        unsupported_portions=provider_draft.unsupported_portions,
    )


def _draft_to_plan(draft: PlannerDraft, metadata: PlannerMetadata, extra_unsupported: list[str]) -> WorkflowPlan:
    return WorkflowPlan(
        goal=draft.goal,
        summary=draft.summary,
        steps=draft.steps,
        planning_source=metadata.planning_source,
        warnings=draft.warnings,
        unsupported_portions=list(dict.fromkeys([*draft.unsupported_portions, *extra_unsupported])),
        planner_metadata=metadata,
    )


def _validation_errors(
    plan: WorkflowPlan,
    workspace: Workspace,
    registry: ToolRegistry,
    offered: list[ToolName],
    max_steps: int,
) -> list[str]:
    errors: list[str] = []
    if len(plan.steps) > max_steps:
        errors.append(f"plan: exceeds maximum of {max_steps} steps")
    offered_set = set(offered)
    for step in plan.steps:
        if step.tool not in offered_set:
            errors.append(f"{step.id}: tool {step.tool.value} was not offered")
    validation = validate_plan(plan, workspace, registry)
    errors.extend(f"{issue.step_id}: {issue.message}" for issue in validation.issues)
    return errors


def _metadata(
    source: PlanningSource,
    model: str | None,
    started: float,
    attempts: int,
    repair: bool,
    valid: bool,
    *,
    prompt_chars: int = 0,
    response_chars: int = 0,
    normalized: bool = False,
    offered_tools: int = 0,
    server_version: str | None = None,
    category: str | None = None,
    fallback_reason: str | None = None,
) -> PlannerMetadata:
    return PlannerMetadata(
        model=model,
        planning_source=source,
        provider="ollama" if source == PlanningSource.OLLAMA else "deterministic",
        server_version=server_version,
        request_duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
        prompt_character_count=prompt_chars,
        response_character_count=response_chars,
        validation_attempt_count=attempts,
        repair_attempted=repair,
        normalization_applied=normalized,
        offered_tool_count=offered_tools,
        final_validation_result="valid" if valid else "invalid",
        fallback_reason=fallback_reason,
        error_category=category,
    )


def _repair_prompt(
    original: str,
    invalid_response: str,
    errors: list[str],
    offered: list[ToolName],
    required_schema: dict[str, Any],
) -> str:
    repair = {
        "instruction": "Return a complete corrected replacement JSON object only.",
        "original_request": original,
        "invalid_response": invalid_response[:4000],
        "validation_errors": errors[:12],
        "allowed_tools": [tool.value for tool in offered],
        "required_schema": required_schema,
    }
    return json.dumps(repair, separators=(",", ":"), ensure_ascii=True)


async def ollama_plan_response(
    instruction: str,
    workspace: Workspace,
    settings: Settings,
    registry: ToolRegistry | None = None,
    provider: LocalAIProvider | None = None,
) -> PlanGenerationResponse:
    started = time.perf_counter()
    registry = registry or build_registry()
    unsupported = unsupported_portions(instruction)
    if unsupported and (not _has_supported_intent(instruction) or _requires_full_rejection(unsupported)):
        metadata = _metadata(
            PlanningSource.OLLAMA, None, started, 0, False, False,
            category="unsupported_request",
        )
        raise PlannerError(
            "This request contains actions the current tool registry does not support.",
            "unsupported_request",
            metadata,
            code=ErrorCode.UNSUPPORTED_TOOL,
        )
    if not settings.ollama_enabled:
        raise PlannerError(
            "Local AI planning is disabled.",
            "ollama_disabled",
            code=ErrorCode.OLLAMA_DISABLED,
            status_code=409,
        )
    provider = provider or OllamaProvider(settings)
    try:
        health = await provider.health_check()
        if not health.available:
            code = health.error_code or ErrorCode.OLLAMA_UNAVAILABLE
            raise OllamaProviderError(code, retryable=True)
        models = await provider.list_models()
        model = select_planning_model(settings.ollama_planner_model, models)
    except OllamaProviderError as exc:
        raise PlannerError(
            str(exc), exc.category, code=exc.code, retryable=exc.retryable,
            status_code=exc.status_code,
        ) from exc
    offered = relevant_tools(instruction, registry)
    base_prompt = _planner_prompt(
        instruction, workspace, registry, offered, settings.ollama_max_plan_steps, unsupported,
    )
    provider_schema = _provider_schema(registry, offered, settings.ollama_max_plan_steps)
    prompt = base_prompt
    response_chars = 0
    normalized_any = False
    last_response = ""
    errors: list[str] = []
    for attempt in (1, 2):
        try:
            result = await provider.generate_plan(ProviderPlanRequest(
                model=model,
                prompt=prompt,
                json_schema=provider_schema,
                keep_alive=settings.ollama_keep_alive,
                temperature=settings.ollama_temperature,
            ))
            last_response = result.response_text
            response_chars += result.response_character_count
            payload, extracted = _extract_json_object(last_response)
            normalized = _normalize_draft_payload(payload)
            normalized_any = normalized_any or extracted or normalized
            draft = _draft_from_payload(payload)
            metadata = _metadata(
                PlanningSource.OLLAMA,
                model,
                started,
                attempt,
                attempt == 2,
                True,
                prompt_chars=len(base_prompt) + (len(prompt) if attempt == 2 else 0),
                response_chars=response_chars,
                normalized=normalized_any,
                offered_tools=len(offered),
                server_version=health.version,
            )
            plan = _draft_to_plan(draft, metadata, unsupported)
            errors = _validation_errors(
                plan, workspace, registry, offered, settings.ollama_max_plan_steps,
            )
            if not errors:
                return PlanGenerationResponse(
                    plan=plan,
                    planning_source=PlanningSource.OLLAMA,
                    model=model,
                    warnings=plan.warnings,
                    unsupported_portions=plan.unsupported_portions,
                    metadata=metadata,
                )
        except OllamaProviderError as exc:
            raise PlannerError(
                str(exc), exc.category, code=exc.code, retryable=exc.retryable,
                status_code=exc.status_code,
            ) from exc
        except (ValidationError, ValueError, json.JSONDecodeError, _DuplicateKey) as exc:
            if isinstance(exc, ValidationError):
                errors = [
                    f"{'.'.join(str(part) for part in error['loc'])}: {error['msg']}"
                    for error in exc.errors(include_url=False)
                ]
            else:
                errors = [str(exc)[:300]]
        if attempt == 1:
            prompt = _repair_prompt(instruction, last_response, errors, offered, provider_schema)
    metadata = _metadata(
        PlanningSource.OLLAMA,
        model,
        started,
        2,
        True,
        False,
        prompt_chars=len(base_prompt) + len(prompt),
        response_chars=response_chars,
        normalized=normalized_any,
        offered_tools=len(offered),
        server_version=health.version,
        category="repair_failed",
    )
    raise PlannerError(
        "The local model returned a plan that could not pass safety validation.",
        "repair_failed",
        metadata,
        code=ErrorCode.OLLAMA_REPAIR_FAILED,
    )


def _deterministic_response(
    plan: WorkflowPlan,
    source: PlanningSource,
    warning: str | None = None,
    fallback_reason: str | None = None,
) -> PlanGenerationResponse:
    warnings = [*plan.warnings, *([warning] if warning else [])]
    metadata = PlannerMetadata(
        planning_source=source,
        provider="deterministic",
        fallback_reason=fallback_reason,
    )
    plan = plan.model_copy(update={
        "planning_source": source,
        "warnings": warnings,
        "planner_metadata": metadata,
    })
    return PlanGenerationResponse(
        plan=plan,
        planning_source=source,
        warnings=warnings,
        unsupported_portions=plan.unsupported_portions,
        metadata=metadata,
    )


def _fallback_allowed(settings: Settings, allow_fallback: bool | None) -> bool:
    return settings.deterministic_fallback_enabled if allow_fallback is None else allow_fallback


async def generate_plan(
    instruction: str,
    workspace: Workspace,
    settings: Settings,
    preferred_source: str = "ollama",
    template_id: str | None = None,
    allow_fallback: bool | None = None,
    provider: LocalAIProvider | None = None,
) -> PlanGenerationResponse:
    unsupported = unsupported_portions(instruction)
    if unsupported and (not _has_supported_intent(instruction) or _requires_full_rejection(unsupported)):
        raise PlannerError(
            "This request contains actions the current tool registry does not support.",
            "unsupported_request",
            PlannerMetadata(
                planning_source=PlanningSource.OLLAMA,
                final_validation_result="invalid",
                error_category="unsupported_request",
            ),
            code=ErrorCode.UNSUPPORTED_TOOL,
        )
    if template_id:
        plan = template_plan(template_id, instruction, workspace).model_copy(
            update={"unsupported_portions": unsupported},
        )
        return _deterministic_response(plan, PlanningSource.DETERMINISTIC_FALLBACK)
    if settings.ollama_enabled and preferred_source == "ollama" and _high_confidence_deterministic_request(instruction, workspace):
        plan = deterministic_plan(instruction, workspace).model_copy(
            update={"unsupported_portions": unsupported},
        )
        return _deterministic_response(
            plan,
            PlanningSource.DETERMINISTIC_FALLBACK,
        )
    if preferred_source in {"deterministic", "mock"} or not settings.ollama_enabled:
        source = PlanningSource.MOCK if preferred_source == "mock" else PlanningSource.DETERMINISTIC_FALLBACK
        plan = (
            mock_plan(instruction, workspace)
            if source == PlanningSource.MOCK
            else deterministic_plan(instruction, workspace)
        ).model_copy(update={"unsupported_portions": unsupported})
        warning = "Local AI is disabled; deterministic planning was used." if not settings.ollama_enabled else None
        return _deterministic_response(
            plan,
            source,
            warning,
            "ollama_disabled" if not settings.ollama_enabled else None,
        )
    try:
        return await ollama_plan_response(
            instruction, workspace, settings, provider=provider,
        )
    except PlannerError as exc:
        if not _fallback_allowed(settings, allow_fallback) or not _has_supported_intent(instruction):
            raise
        try:
            plan = deterministic_plan(instruction, workspace).model_copy(
                update={"unsupported_portions": unsupported},
            )
        except PlannerError:
            raise exc
        reason = exc.code.value if exc.code else exc.category
        return _deterministic_response(
            plan,
            PlanningSource.DETERMINISTIC_FALLBACK,
            "Ollama was unavailable or returned an invalid plan; deterministic planning was used.",
            reason,
        )


async def create_plan(
    instruction: str,
    workspace: Workspace,
    settings: Settings,
    use_mock: bool | None = None,
    template_id: str | None = None,
) -> WorkflowPlan:
    mock_selected = settings.use_mock_planner if use_mock is None else use_mock
    source = "mock" if mock_selected else "ollama"
    return (await generate_plan(instruction, workspace, settings, source, template_id)).plan
