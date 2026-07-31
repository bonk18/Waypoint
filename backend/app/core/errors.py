from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from app.models.schemas import ErrorCode, ErrorDetail


SAFE_MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.WORKSPACE_NOT_FOUND: "The selected workspace no longer exists. No files were modified.",
    ErrorCode.WORKSPACE_ACCESS_DENIED: "The selected workspace cannot be accessed with the current permissions.",
    ErrorCode.PATH_OUTSIDE_WORKSPACE: "A path failed the workspace safety check. No unsafe action was performed.",
    ErrorCode.PLAN_VALIDATION_FAILED: "The workflow plan did not pass safety validation.",
    ErrorCode.UNSUPPORTED_TOOL: "This request contains an action the current tool registry does not support.",
    ErrorCode.FILE_NOT_FOUND: "A required file no longer exists, so the step was not performed.",
    ErrorCode.DESTINATION_EXISTS: "A destination already exists, so the action was skipped to avoid overwriting data.",
    ErrorCode.FILE_LOCKED: "A file is inaccessible or locked. Close other applications and retry if safe.",
    ErrorCode.INSUFFICIENT_DISK_SPACE: "There is not enough disk space to complete this action safely.",
    ErrorCode.PDF_EXTRACTION_FAILED: "Text could not be extracted from this PDF.",
    ErrorCode.PDF_NO_EXTRACTABLE_TEXT: "This PDF contains no extractable text. It may require OCR.",
    ErrorCode.PDF_EXTRACTION_LOW_QUALITY: "The extracted PDF text is too low quality for a reliable summary.",
    ErrorCode.SUMMARY_INPUT_TOO_LARGE: "The document exceeds the configured safe summarization limits.",
    ErrorCode.SUMMARY_PROVIDER_FAILED: "The summary provider is unavailable. A safe fallback was attempted.",
    ErrorCode.DATABASE_WRITE_FAILED: "The workflow stopped after an audit database error. Completed actions may remain available for undo.",
    ErrorCode.WORKFLOW_INTERRUPTED: "The workflow was interrupted. Automatic resume is not supported.",
    ErrorCode.WORKFLOW_NOT_FOUND: "The requested workflow could not be found.",
    ErrorCode.DUPLICATE_EXECUTION: "This request has already been accepted; the existing workflow was returned.",
    ErrorCode.UNDO_CONFLICT: "Undo could not safely reverse one or more actions without risking user data.",
    ErrorCode.REQUEST_VALIDATION_FAILED: "The request contains invalid or missing fields.",
    ErrorCode.INTERNAL_ERROR: "An unexpected error occurred. No automatic retry was attempted.",
    ErrorCode.SOURCE_STATE_CHANGED: "The source changed after this plan was approved, so it was not modified.",
    ErrorCode.SOURCE_HASH_MISMATCH: "The file content changed after this plan was approved, so it was not modified.",
    ErrorCode.SOURCE_SIZE_MISMATCH: "The file size changed after this plan was approved, so it was not modified.",
    ErrorCode.SOURCE_TYPE_CHANGED: "The source entry type changed after this plan was approved, so execution was blocked.",
    ErrorCode.SOURCE_MISSING: "The source file no longer exists. Refresh the plan before continuing.",
    ErrorCode.SOURCE_BECAME_SYMLINK: "The source path was replaced by a symbolic link, so execution was blocked.",
    ErrorCode.DESTINATION_STATE_CHANGED: "The destination changed after this plan was approved, so execution was blocked.",
    ErrorCode.DESTINATION_NOW_EXISTS: "The destination now exists. The step was stopped to avoid overwriting it.",
    ErrorCode.DESTINATION_BECAME_SYMLINK: "The destination was replaced by a symbolic link, so execution was blocked.",
    ErrorCode.PRECONDITION_CAPTURE_FAILED: "The current file state could not be captured safely.",
    ErrorCode.PRECONDITION_VALIDATION_FAILED: "A file-state safety check failed. Refresh the plan before continuing.",
    ErrorCode.PLAN_APPROVAL_REQUIRED: "This exact plan revision must be approved before files can be changed.",
    ErrorCode.PLAN_SNAPSHOT_MISSING: "The submitted plan is missing backend snapshot identity. Regenerate the plan before continuing.",
    ErrorCode.PLAN_WORKSPACE_MISMATCH: "The submitted plan was generated for a different workspace. Regenerate the plan for the selected folder.",
    ErrorCode.PLAN_INTEGRITY_MISMATCH: "The submitted plan does not match the backend-approved snapshot.",
    ErrorCode.PLAN_REVISION_STALE: "This plan revision is stale. Refresh and approve the latest plan.",
    ErrorCode.OLLAMA_DISABLED: "Local AI planning is disabled. Deterministic workflows remain available.",
    ErrorCode.OLLAMA_UNAVAILABLE: "Ollama is not running. Start Ollama and try again.",
    ErrorCode.OLLAMA_CONNECTION_FAILED: "The local Ollama server could not be reached.",
    ErrorCode.OLLAMA_TIMEOUT: "Local planning timed out. No files were modified.",
    ErrorCode.OLLAMA_HTTP_ERROR: "The local Ollama server returned an error.",
    ErrorCode.OLLAMA_INVALID_RESPONSE: "Ollama returned an invalid response.",
    ErrorCode.OLLAMA_EMPTY_RESPONSE: "The local model returned an empty response.",
    ErrorCode.OLLAMA_MODEL_NOT_CONFIGURED: "No compatible local model is configured. Select an installed model or use deterministic mode.",
    ErrorCode.OLLAMA_MODEL_NOT_FOUND: "The selected local model is not installed.",
    ErrorCode.OLLAMA_MODEL_LOAD_FAILED: "Ollama could not load the selected local model.",
    ErrorCode.OLLAMA_CONTEXT_LIMIT: "The request exceeded the selected model's context capacity.",
    ErrorCode.OLLAMA_RESOURCE_EXHAUSTED: "The local model could not run with the available system resources.",
    ErrorCode.OLLAMA_GENERATION_FAILED: "Local plan generation failed safely. No files were modified.",
    ErrorCode.OLLAMA_PLAN_INVALID: "The local model returned a plan that could not pass safety validation.",
    ErrorCode.OLLAMA_REPAIR_FAILED: "The local model could not repair its invalid plan safely.",
    ErrorCode.OLLAMA_TEST_FAILED: "The harmless local planner test did not produce valid structured output.",
    ErrorCode.OLLAMA_REFINEMENT_NOT_YET_ENABLED: "This refinement requires local model judgment, which is not enabled in this v0.1 pass.",
    ErrorCode.OLLAMA_REFINEMENT_UNAVAILABLE: "Local plan refinement is unavailable. The existing plan was not changed.",
    ErrorCode.OLLAMA_REFINEMENT_INVALID: "The local model returned an invalid refined plan.",
    ErrorCode.OLLAMA_REFINEMENT_REPAIR_FAILED: "The refined plan remained invalid after one repair attempt.",
    ErrorCode.OLLAMA_REFINEMENT_CONTEXT_LIMIT: "The plan is too large for the selected refinement model.",
    ErrorCode.OLLAMA_REFINEMENT_MODEL_NOT_FOUND: "The selected refinement model is not installed.",
    ErrorCode.REFINEMENT_UNSUPPORTED: "This plan change is not supported in the current local workflow.",
    ErrorCode.OLLAMA_SUMMARIZER_NOT_CONFIGURED: "No local summarizer model is configured.",
    ErrorCode.OLLAMA_SUMMARIZER_MODEL_NOT_FOUND: "The selected local summarizer model is not installed.",
    ErrorCode.OLLAMA_SUMMARY_TIMEOUT: "Local summarization timed out.",
    ErrorCode.OLLAMA_SUMMARY_CONTEXT_LIMIT: "The document chunk exceeded the local model context limit.",
    ErrorCode.OLLAMA_SUMMARY_INVALID: "The local model returned an invalid document summary.",
    ErrorCode.OLLAMA_SUMMARY_REPAIR_FAILED: "The local summary remained invalid after one repair attempt.",
    ErrorCode.OLLAMA_SUMMARY_BUDGET_EXCEEDED: "The local summary request budget was exhausted.",
    ErrorCode.SUMMARY_EXTRACTION_UNSAFE: "The extracted text is not reliable enough to summarize.",
    ErrorCode.SUMMARY_OCR_REQUIRED: "This document requires OCR, which is not included in v0.1.",
    ErrorCode.SUMMARY_NOT_GENERATED: "A reliable summary could not be generated.",
    ErrorCode.LOCAL_AI_SETTINGS_INVALID: "The local AI settings did not pass validation.",
    ErrorCode.LOCAL_AI_SETTINGS_SAVE_FAILED: "The local AI settings could not be saved.",
    ErrorCode.LOCAL_MODEL_VALIDATION_FAILED: "The selected local model did not pass validation.",
    ErrorCode.FIRST_RUN_SETUP_INCOMPLETE: "Choose local models or deterministic-only mode to complete setup.",
}


class AppError(RuntimeError):
    def __init__(
        self,
        code: ErrorCode,
        *,
        category: str,
        message: str | None = None,
        user_message: str | None = None,
        status_code: int = 400,
        recoverable: bool = False,
        retryable: bool = False,
        step_id: str | None = None,
        workflow_id: str | None = None,
        tool_name: str | None = None,
        details: dict[str, Any] | None = None,
        correlation_id: str | None = None,
    ) -> None:
        self.code = code
        self.category = category
        self.internal_message = message or code.value
        self.user_message = user_message or SAFE_MESSAGES[code]
        self.status_code = status_code
        self.recoverable = recoverable
        self.retryable = retryable
        self.step_id = step_id
        self.workflow_id = workflow_id
        self.tool_name = tool_name
        self.details = details or {}
        self.correlation_id = correlation_id or str(uuid4())
        super().__init__(self.user_message)

    def detail(self) -> ErrorDetail:
        return ErrorDetail(
            code=self.code,
            category=self.category,
            message=self.user_message,
            user_message=self.user_message,
            recoverable=self.recoverable,
            retryable=self.retryable,
            step_id=self.step_id,
            workflow_id=self.workflow_id,
            tool_name=self.tool_name,
            details=self.details,
            timestamp=datetime.now(timezone.utc),
            correlation_id=self.correlation_id,
        )
