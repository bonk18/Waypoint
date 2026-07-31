from __future__ import annotations

from datetime import datetime, timezone
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.models.tool_arguments import (
    CreateFolderArguments,
    DuplicateArguments,
    FolderArguments,
    MoveArguments,
    PathArguments,
    RenameArguments,
    ReportArguments,
    SortArguments,
    SummarizeArguments,
    WriteTextArguments,
    ZipArguments,
)


class ToolName(StrEnum):
    LIST_FILES = "list_files"
    CREATE_FOLDER = "create_folder"
    MOVE_FILE = "move_file"
    COPY_FILE = "copy_file"
    RENAME_FILE = "rename_file"
    SORT_BY_EXTENSION = "sort_by_extension"
    SORT_BY_DATE = "sort_by_date"
    SORT_BY_SIZE = "sort_by_size"
    SORT_BY_CATEGORY = "sort_by_category"
    DETECT_DUPLICATES = "detect_duplicates"
    MOVE_DUPLICATES_TO_TRASH = "move_duplicates_to_trash"
    CREATE_ZIP = "create_zip"
    READ_TEXT_FILE = "read_text_file"
    WRITE_TEXT_FILE = "write_text_file"
    EXTRACT_PDF_TEXT = "extract_pdf_text"
    SUMMARIZE_DOCUMENT = "summarize_document"
    GENERATE_REPORT = "generate_report"


class RiskLevel(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class PlanningSource(StrEnum):
    OLLAMA = "ollama"
    OPENAI = "openai"
    MOCK = "mock"
    DETERMINISTIC_FALLBACK = "deterministic_fallback"


class ErrorCode(StrEnum):
    WORKSPACE_NOT_FOUND = "WORKSPACE_NOT_FOUND"
    WORKSPACE_ACCESS_DENIED = "WORKSPACE_ACCESS_DENIED"
    PATH_OUTSIDE_WORKSPACE = "PATH_OUTSIDE_WORKSPACE"
    PLAN_VALIDATION_FAILED = "PLAN_VALIDATION_FAILED"
    UNSUPPORTED_TOOL = "UNSUPPORTED_TOOL"
    FILE_NOT_FOUND = "FILE_NOT_FOUND"
    DESTINATION_EXISTS = "DESTINATION_EXISTS"
    FILE_LOCKED = "FILE_LOCKED"
    INSUFFICIENT_DISK_SPACE = "INSUFFICIENT_DISK_SPACE"
    PDF_EXTRACTION_FAILED = "PDF_EXTRACTION_FAILED"
    PDF_NO_EXTRACTABLE_TEXT = "PDF_NO_EXTRACTABLE_TEXT"
    PDF_EXTRACTION_LOW_QUALITY = "PDF_EXTRACTION_LOW_QUALITY"
    SUMMARY_INPUT_TOO_LARGE = "SUMMARY_INPUT_TOO_LARGE"
    SUMMARY_PROVIDER_FAILED = "SUMMARY_PROVIDER_FAILED"
    DATABASE_WRITE_FAILED = "DATABASE_WRITE_FAILED"
    WORKFLOW_INTERRUPTED = "WORKFLOW_INTERRUPTED"
    WORKFLOW_NOT_FOUND = "WORKFLOW_NOT_FOUND"
    DUPLICATE_EXECUTION = "DUPLICATE_EXECUTION"
    UNDO_CONFLICT = "UNDO_CONFLICT"
    REQUEST_VALIDATION_FAILED = "REQUEST_VALIDATION_FAILED"
    INTERNAL_ERROR = "INTERNAL_ERROR"
    SOURCE_STATE_CHANGED = "SOURCE_STATE_CHANGED"
    SOURCE_HASH_MISMATCH = "SOURCE_HASH_MISMATCH"
    SOURCE_SIZE_MISMATCH = "SOURCE_SIZE_MISMATCH"
    SOURCE_TYPE_CHANGED = "SOURCE_TYPE_CHANGED"
    SOURCE_MISSING = "SOURCE_MISSING"
    SOURCE_BECAME_SYMLINK = "SOURCE_BECAME_SYMLINK"
    DESTINATION_STATE_CHANGED = "DESTINATION_STATE_CHANGED"
    DESTINATION_NOW_EXISTS = "DESTINATION_NOW_EXISTS"
    DESTINATION_BECAME_SYMLINK = "DESTINATION_BECAME_SYMLINK"
    PRECONDITION_CAPTURE_FAILED = "PRECONDITION_CAPTURE_FAILED"
    PRECONDITION_VALIDATION_FAILED = "PRECONDITION_VALIDATION_FAILED"
    PLAN_APPROVAL_REQUIRED = "PLAN_APPROVAL_REQUIRED"
    PLAN_SNAPSHOT_MISSING = "PLAN_SNAPSHOT_MISSING"
    PLAN_WORKSPACE_MISMATCH = "PLAN_WORKSPACE_MISMATCH"
    PLAN_INTEGRITY_MISMATCH = "PLAN_INTEGRITY_MISMATCH"
    PLAN_REVISION_STALE = "PLAN_REVISION_STALE"
    OLLAMA_DISABLED = "OLLAMA_DISABLED"
    OLLAMA_UNAVAILABLE = "OLLAMA_UNAVAILABLE"
    OLLAMA_CONNECTION_FAILED = "OLLAMA_CONNECTION_FAILED"
    OLLAMA_TIMEOUT = "OLLAMA_TIMEOUT"
    OLLAMA_HTTP_ERROR = "OLLAMA_HTTP_ERROR"
    OLLAMA_INVALID_RESPONSE = "OLLAMA_INVALID_RESPONSE"
    OLLAMA_EMPTY_RESPONSE = "OLLAMA_EMPTY_RESPONSE"
    OLLAMA_MODEL_NOT_CONFIGURED = "OLLAMA_MODEL_NOT_CONFIGURED"
    OLLAMA_MODEL_NOT_FOUND = "OLLAMA_MODEL_NOT_FOUND"
    OLLAMA_MODEL_LOAD_FAILED = "OLLAMA_MODEL_LOAD_FAILED"
    OLLAMA_CONTEXT_LIMIT = "OLLAMA_CONTEXT_LIMIT"
    OLLAMA_RESOURCE_EXHAUSTED = "OLLAMA_RESOURCE_EXHAUSTED"
    OLLAMA_GENERATION_FAILED = "OLLAMA_GENERATION_FAILED"
    OLLAMA_PLAN_INVALID = "OLLAMA_PLAN_INVALID"
    OLLAMA_REPAIR_FAILED = "OLLAMA_REPAIR_FAILED"
    OLLAMA_TEST_FAILED = "OLLAMA_TEST_FAILED"
    OLLAMA_REFINEMENT_NOT_YET_ENABLED = "OLLAMA_REFINEMENT_NOT_YET_ENABLED"
    OLLAMA_REFINEMENT_UNAVAILABLE = "OLLAMA_REFINEMENT_UNAVAILABLE"
    OLLAMA_REFINEMENT_INVALID = "OLLAMA_REFINEMENT_INVALID"
    OLLAMA_REFINEMENT_REPAIR_FAILED = "OLLAMA_REFINEMENT_REPAIR_FAILED"
    OLLAMA_REFINEMENT_CONTEXT_LIMIT = "OLLAMA_REFINEMENT_CONTEXT_LIMIT"
    OLLAMA_REFINEMENT_MODEL_NOT_FOUND = "OLLAMA_REFINEMENT_MODEL_NOT_FOUND"
    REFINEMENT_UNSUPPORTED = "REFINEMENT_UNSUPPORTED"
    OLLAMA_SUMMARIZER_NOT_CONFIGURED = "OLLAMA_SUMMARIZER_NOT_CONFIGURED"
    OLLAMA_SUMMARIZER_MODEL_NOT_FOUND = "OLLAMA_SUMMARIZER_MODEL_NOT_FOUND"
    OLLAMA_SUMMARY_TIMEOUT = "OLLAMA_SUMMARY_TIMEOUT"
    OLLAMA_SUMMARY_CONTEXT_LIMIT = "OLLAMA_SUMMARY_CONTEXT_LIMIT"
    OLLAMA_SUMMARY_INVALID = "OLLAMA_SUMMARY_INVALID"
    OLLAMA_SUMMARY_REPAIR_FAILED = "OLLAMA_SUMMARY_REPAIR_FAILED"
    OLLAMA_SUMMARY_BUDGET_EXCEEDED = "OLLAMA_SUMMARY_BUDGET_EXCEEDED"
    SUMMARY_EXTRACTION_UNSAFE = "SUMMARY_EXTRACTION_UNSAFE"
    SUMMARY_OCR_REQUIRED = "SUMMARY_OCR_REQUIRED"
    SUMMARY_NOT_GENERATED = "SUMMARY_NOT_GENERATED"
    LOCAL_AI_SETTINGS_INVALID = "LOCAL_AI_SETTINGS_INVALID"
    LOCAL_AI_SETTINGS_SAVE_FAILED = "LOCAL_AI_SETTINGS_SAVE_FAILED"
    LOCAL_MODEL_VALIDATION_FAILED = "LOCAL_MODEL_VALIDATION_FAILED"
    FIRST_RUN_SETUP_INCOMPLETE = "FIRST_RUN_SETUP_INCOMPLETE"


class ErrorDetail(BaseModel):
    code: ErrorCode
    category: str
    message: str
    user_message: str
    recoverable: bool = False
    retryable: bool = False
    step_id: str | None = None
    workflow_id: str | None = None
    tool_name: str | None = None
    details: dict[str, Any] = Field(default_factory=dict)
    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    correlation_id: str


class ErrorResponse(BaseModel):
    error: ErrorDetail


class DocumentExtractionResult(BaseModel):
    source_path: str
    file_size: int
    page_count: int | None = None
    extraction_method: str
    text: str = ""
    extracted_character_count: int = 0
    estimated_word_count: int = 0
    empty_page_count: int = 0
    warnings: list[str] = Field(default_factory=list)
    quality_score: float = Field(ge=0, le=1)
    quality_classification: Literal["good", "low", "unusable"]
    ocr_required: bool = False
    summarization_safe: bool = False


class SummaryMode(StrEnum):
    OLLAMA = "ollama"
    GPT = "gpt-5.6"
    DETERMINISTIC_FALLBACK = "deterministic_fallback"
    NOT_GENERATED = "not_generated"


class SummaryMetadata(BaseModel):
    mode: SummaryMode
    model: str | None = None
    chunk_count: int = 0
    provider_request_count: int = 0
    input_character_count: int = 0
    output_character_count: int = 0
    duration_ms: int = 0
    extraction_quality: str
    warnings: list[str] = Field(default_factory=list)
    fallback_reason: str | None = None
    provider: str | None = None
    server_version: str | None = None
    source_path: str | None = None
    source_sha256: str | None = None
    source_page_count: int | None = None
    extracted_characters: int = 0
    estimated_words: int = 0
    extraction_method: str | None = None
    ocr_required: bool = False
    repair_count: int = 0
    prompt_character_count: int = 0
    response_character_count: int = 0
    generated_at: datetime | None = None


class PlannerMetadata(BaseModel):
    model: str | None = None
    planning_source: PlanningSource = PlanningSource.DETERMINISTIC_FALLBACK
    provider: str | None = None
    server_version: str | None = None
    request_duration_ms: int = 0
    prompt_character_count: int = 0
    response_character_count: int = 0
    validation_attempt_count: int = 1
    repair_attempted: bool = False
    normalization_applied: bool = False
    offered_tool_count: int = 0
    final_validation_result: Literal["valid", "invalid"] = "valid"
    fallback_reason: str | None = None
    error_category: str | None = None


class ExpectedPathState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    relative_path: str
    expected_exists: bool
    entry_type: Literal["file", "directory", "symlink", "missing"]
    sha256: str | None = None
    size_bytes: int | None = None
    modified_time_ns: int | None = None
    inode: int | None = None
    device: int | None = None
    symlink_target: str | None = None
    captured_at: datetime


class PathPrecondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    role: Literal["source", "destination", "input", "directory", "destination_directory", "placeholder"]
    state: ExpectedPathState
    verify_content: bool = False
    operation_id: str | None = None
    planned_state: bool = False


class WorkflowStep(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    tool: ToolName
    arguments: dict[str, Any] = Field(default_factory=dict)
    description: str
    risk_level: RiskLevel = RiskLevel.LOW
    requires_confirmation: bool = False
    destructive: bool = False
    dependencies: list[str] = Field(default_factory=list)
    preconditions: list[PathPrecondition] = Field(default_factory=list)


class WorkflowPlan(BaseModel):
    model_config = ConfigDict(extra="forbid")

    goal: str
    summary: str = ""
    steps: list[WorkflowStep] = Field(min_length=1)
    planning_source: PlanningSource = PlanningSource.DETERMINISTIC_FALLBACK
    warnings: list[str] = Field(default_factory=list)
    unsupported_portions: list[str] = Field(default_factory=list)
    planner_metadata: PlannerMetadata = Field(default_factory=PlannerMetadata)
    plan_id: str | None = None
    revision: int = 0
    integrity_hash: str | None = None
    workspace_identity: str | None = None
    precondition_schema_version: int = 1


class PlannerDraft(BaseModel):
    """Provider-facing structured output without trusted runtime metadata."""

    model_config = ConfigDict(extra="forbid")

    goal: str = Field(min_length=1, max_length=240)
    summary: str = Field(min_length=1, max_length=600)
    steps: list[WorkflowStep] = Field(min_length=1, max_length=40)
    warnings: list[str] = Field(default_factory=list, max_length=20)
    unsupported_portions: list[str] = Field(default_factory=list, max_length=20)


class ProviderStepBase(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1)
    description: str
    risk_level: RiskLevel
    requires_confirmation: bool
    destructive: bool
    dependencies: list[str]


class ProviderListFilesStep(ProviderStepBase):
    tool: Literal[ToolName.LIST_FILES]
    arguments: FolderArguments


class ProviderCreateFolderStep(ProviderStepBase):
    tool: Literal[ToolName.CREATE_FOLDER]
    arguments: CreateFolderArguments


class ProviderMoveStep(ProviderStepBase):
    tool: Literal[ToolName.MOVE_FILE]
    arguments: MoveArguments


class ProviderCopyStep(ProviderStepBase):
    tool: Literal[ToolName.COPY_FILE]
    arguments: MoveArguments


class ProviderRenameStep(ProviderStepBase):
    tool: Literal[ToolName.RENAME_FILE]
    arguments: RenameArguments


class ProviderSortExtensionStep(ProviderStepBase):
    tool: Literal[ToolName.SORT_BY_EXTENSION]
    arguments: SortArguments


class ProviderSortDateStep(ProviderStepBase):
    tool: Literal[ToolName.SORT_BY_DATE]
    arguments: SortArguments


class ProviderSortSizeStep(ProviderStepBase):
    tool: Literal[ToolName.SORT_BY_SIZE]
    arguments: SortArguments


class ProviderSortCategoryStep(ProviderStepBase):
    tool: Literal[ToolName.SORT_BY_CATEGORY]
    arguments: SortArguments


class ProviderDetectDuplicatesStep(ProviderStepBase):
    tool: Literal[ToolName.DETECT_DUPLICATES]
    arguments: DuplicateArguments


class ProviderTrashDuplicatesStep(ProviderStepBase):
    tool: Literal[ToolName.MOVE_DUPLICATES_TO_TRASH]
    arguments: DuplicateArguments


class ProviderZipStep(ProviderStepBase):
    tool: Literal[ToolName.CREATE_ZIP]
    arguments: ZipArguments


class ProviderReadTextStep(ProviderStepBase):
    tool: Literal[ToolName.READ_TEXT_FILE]
    arguments: PathArguments


class ProviderWriteTextStep(ProviderStepBase):
    tool: Literal[ToolName.WRITE_TEXT_FILE]
    arguments: WriteTextArguments


class ProviderExtractPdfStep(ProviderStepBase):
    tool: Literal[ToolName.EXTRACT_PDF_TEXT]
    arguments: PathArguments


class ProviderSummarizeStep(ProviderStepBase):
    tool: Literal[ToolName.SUMMARIZE_DOCUMENT]
    arguments: SummarizeArguments


class ProviderReportStep(ProviderStepBase):
    tool: Literal[ToolName.GENERATE_REPORT]
    arguments: ReportArguments


ProviderStep = (
    ProviderListFilesStep
    | ProviderCreateFolderStep
    | ProviderMoveStep
    | ProviderCopyStep
    | ProviderRenameStep
    | ProviderSortExtensionStep
    | ProviderSortDateStep
    | ProviderSortSizeStep
    | ProviderSortCategoryStep
    | ProviderDetectDuplicatesStep
    | ProviderTrashDuplicatesStep
    | ProviderZipStep
    | ProviderReadTextStep
    | ProviderWriteTextStep
    | ProviderExtractPdfStep
    | ProviderSummarizeStep
    | ProviderReportStep
)


class ProviderPlannerDraft(BaseModel):
    """Strict structured-output schema with tool-discriminated typed arguments."""

    model_config = ConfigDict(extra="forbid")

    goal: str = Field(min_length=1, max_length=240)
    summary: str = Field(min_length=1, max_length=600)
    steps: list[ProviderStep] = Field(min_length=1, max_length=40)
    warnings: list[str] = Field(max_length=20)
    unsupported_portions: list[str] = Field(max_length=20)


class PlanRequest(BaseModel):
    workspace: str
    instruction: str
    use_mock: bool | None = None
    template_id: str | None = None


class PlanGenerationRequest(BaseModel):
    workspace: str
    instruction: str = Field(min_length=1, max_length=8000)
    preferred_source: Literal["ollama", "deterministic", "mock"] = "ollama"
    template_id: str | None = None
    allow_fallback: bool | None = None


class PlanGenerationResponse(BaseModel):
    plan: WorkflowPlan
    planning_source: PlanningSource
    model: str | None = None
    warnings: list[str] = Field(default_factory=list)
    unsupported_portions: list[str] = Field(default_factory=list)
    approval_required: bool = True
    metadata: PlannerMetadata


class PlanChangeSummary(BaseModel):
    added_step_ids: list[str] = Field(default_factory=list)
    removed_step_ids: list[str] = Field(default_factory=list)
    modified_step_ids: list[str] = Field(default_factory=list)
    unchanged_step_ids: list[str] = Field(default_factory=list)
    summary: str = ""
    warnings: list[str] = Field(default_factory=list)
    unsupported_modifications: list[str] = Field(default_factory=list)
    dependency_changes: list[str] = Field(default_factory=list)
    path_changes: list[str] = Field(default_factory=list)
    output_changes: list[str] = Field(default_factory=list)
    warning_changes: list[str] = Field(default_factory=list)


class PlanRefinementRequest(BaseModel):
    workspace: str
    original_instruction: str = Field(min_length=1, max_length=8000)
    existing_plan: WorkflowPlan
    refinement_instruction: str = Field(min_length=1, max_length=4000)
    preferred_source: Literal["ollama", "deterministic", "mock"] = "ollama"
    allow_fallback: bool | None = None


class PlanRefinementResponse(BaseModel):
    plan: WorkflowPlan
    changes: PlanChangeSummary
    planning_source: PlanningSource
    model: str | None = None
    warnings: list[str] = Field(default_factory=list)
    approval_required: bool = True
    metadata: PlannerMetadata


class PlanApprovalRequest(BaseModel):
    workspace: str
    plan: WorkflowPlan


class PlanApprovalResponse(BaseModel):
    plan_id: str
    revision: int
    integrity_hash: str
    approval_token: str
    approved_at: datetime


class PlanRefreshRequest(BaseModel):
    workspace: str
    plan: WorkflowPlan


class PlanStateChange(BaseModel):
    relative_path: str
    change: str


class PlanRefreshResponse(BaseModel):
    plan: WorkflowPlan
    changed_paths: list[PlanStateChange] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    approval_required: bool = True


class OllamaHealth(BaseModel):
    available: bool
    base_url: str
    version: str | None = None
    error_code: ErrorCode | None = None
    user_message: str | None = None


class OllamaModelInfo(BaseModel):
    name: str
    size_bytes: int | None = None
    parameter_size: str | None = None
    quantization: str | None = None
    family: str | None = None
    modified_at: datetime | None = None
    supports_planning: bool | None = None


class AIStatusResponse(BaseModel):
    enabled: bool
    available: bool
    base_url: str
    server_version: str | None = None
    configured_model: str | None = None
    selected_model: str | None = None
    configured_model_installed: bool = False
    installed_model_count: int = 0
    deterministic_fallback_enabled: bool
    user_message: str
    selected_summarizer_model: str | None = None
    summarizer_model_installed: bool = False
    planner_model_auto_selected: bool = False
    summarizer_model_auto_selected: bool = False
    planner_selection_reason: str | None = None
    summarizer_selection_reason: str | None = None
    planner_validation_status: str | None = None
    summarizer_validation_status: str | None = None


class PlannerTestResponse(BaseModel):
    success: bool
    model: str | None = None
    duration_ms: int = 0
    validation_status: Literal["valid", "invalid"]
    error_code: ErrorCode | None = None
    user_message: str


class LocalAISettings(BaseModel):
    schema_version: int = 1
    ollama_enabled: bool = True
    base_url: str = "http://127.0.0.1:11434"
    planner_model: str | None = None
    summarizer_model: str | None = None
    deterministic_fallback_enabled: bool = True
    request_timeout_seconds: int = Field(default=120, ge=5, le=600)
    keep_alive: str = "10m"
    temperature: float = Field(default=0, ge=0, le=2)


class LocalAISettingsResponse(BaseModel):
    settings: LocalAISettings
    sources: dict[str, Literal["default", "environment", "persisted"]]
    status: AIStatusResponse


class ModelValidationRequest(BaseModel):
    model: str = Field(min_length=1, max_length=200)
    capability: Literal["planner", "summarizer", "both"] = "both"


class ModelValidationResult(BaseModel):
    model: str
    reachable: bool
    json_capability: bool
    planner_schema_capability: bool
    summary_capability: bool
    duration_ms: int
    warnings: list[str] = Field(default_factory=list)


class FirstRunState(BaseModel):
    setup_complete: bool
    ollama_reachable: bool
    installed_model_count: int
    planner_model_configured: bool
    summarizer_model_configured: bool
    planner_model_validated: bool
    summarizer_model_validated: bool
    deterministic_mode_available: bool
    deterministic_only: bool = False
    next_action: str


class SetupCompleteRequest(BaseModel):
    deterministic_only: bool = False


class ChunkSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    main_points: list[str] = Field(default_factory=list, max_length=12)
    facts: list[str] = Field(default_factory=list, max_length=12)
    methods: list[str] = Field(default_factory=list, max_length=10)
    findings: list[str] = Field(default_factory=list, max_length=12)
    limitations: list[str] = Field(default_factory=list, max_length=10)
    open_questions: list[str] = Field(default_factory=list, max_length=10)


class StructuredDocumentSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = ""
    executive_summary: str = ""
    key_points: list[str] = Field(default_factory=list, max_length=15)
    methods: list[str] = Field(default_factory=list, max_length=12)
    findings: list[str] = Field(default_factory=list, max_length=15)
    limitations: list[str] = Field(default_factory=list, max_length=12)
    action_items: list[str] = Field(default_factory=list, max_length=12)
    open_questions: list[str] = Field(default_factory=list, max_length=12)


class ExecuteRequest(BaseModel):
    workspace: str
    plan: WorkflowPlan
    instruction: str = ""
    template_id: str | None = None
    dry_run: bool = True
    confirmed_step_ids: list[str] = Field(default_factory=list)
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)
    approval_token: str | None = None


class ValidationIssue(BaseModel):
    step_id: str
    message: str


class ValidationResult(BaseModel):
    safe: bool
    issues: list[ValidationIssue] = Field(default_factory=list)


class ToolResult(BaseModel):
    ok: bool
    message: str
    data: dict[str, Any] = Field(default_factory=dict)
    skipped: bool = False
    error: str | None = None
    error_code: ErrorCode | None = None
    recoverable: bool = False
    retryable: bool = False
    attempt_count: int = 1


class StepExecution(BaseModel):
    step_id: str
    tool: ToolName
    status: Literal["completed", "skipped", "failed", "cancelled", "conflict"]
    started_at: datetime
    finished_at: datetime
    description: str
    result: ToolResult
    duration_ms: int = 0


class WorkflowMetrics(BaseModel):
    files_moved: int = 0
    files_renamed: int = 0
    files_created: int = 0
    duplicates_found: int = 0
    duplicates_moved: int = 0
    bytes_moved: int = 0
    bytes_archived: int = 0
    generated_outputs: list[str] = Field(default_factory=list)
    execution_duration_ms: int = 0
    summary_modes: list[SummaryMode] = Field(default_factory=list)
    extraction_warnings: list[str] = Field(default_factory=list)


class ExecutionReport(BaseModel):
    workflow_id: str
    goal: str
    dry_run: bool
    completed: int
    skipped: int
    failed: int
    conflicts: int = 0
    steps: list[StepExecution]
    markdown_report: str
    metrics: WorkflowMetrics = Field(default_factory=WorkflowMetrics)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    status: Literal["completed", "completed_with_warnings", "completed_with_errors", "partially_completed", "failed", "cancelled", "interrupted", "dry_run"] = "completed"


class WorkflowTemplateField(BaseModel):
    id: str
    label: str
    type: Literal["text", "boolean", "select"] = "text"
    required: bool = False
    default: str | bool | None = None
    options: list[str] = Field(default_factory=list)


class WorkflowTemplate(BaseModel):
    id: str
    name: str
    description: str
    category: str
    icon: str
    default_instruction: str
    supported_tools: list[ToolName]
    risk_level: Literal["low", "medium", "high"]
    requires_confirmation: bool
    input_fields: list[WorkflowTemplateField] = Field(default_factory=list)
    expected_outputs: list[str] = Field(default_factory=list)
    expected_actions: list[str] = Field(default_factory=list)
    version: int = 1


class WorkflowHistoryItem(BaseModel):
    workflow_id: str
    goal: str
    instruction: str
    workspace: str
    created_at: datetime
    finished_at: datetime | None = None
    status: str
    completed: int = 0
    failed: int = 0
    conflicts: int = 0
    skipped: int = 0
    duration_ms: int = 0
    dry_run: bool = False
    undo_status: Literal["available", "partially_undone", "fully_undone", "unavailable"] = "unavailable"


class WorkflowDetail(WorkflowHistoryItem):
    plan: WorkflowPlan
    report: ExecutionReport | None = None
    logs: list[dict[str, Any]] = Field(default_factory=list)
    terminal_error: dict[str, Any] | None = None


class UndoRecord(BaseModel):
    id: int
    workflow_id: str
    step_id: str
    action_type: Literal["restore_move", "trash_created_file", "remove_empty_folder"]
    original_path: str | None = None
    resulting_path: str
    file_hash_after: str | None = None
    created_at: datetime
    eligible: bool
    status: Literal["pending", "undone", "skipped", "failed"] = "pending"
    reason: str | None = None
    preview_status: Literal["available", "conflict", "unavailable", "already_undone"] = "available"
    preview_message: str = ""


class UndoPreview(BaseModel):
    workflow_id: str
    status: str
    actions: list[UndoRecord]
    available: int
    conflicts: int
    unavailable: int


class UndoRequest(BaseModel):
    confirm: bool = False
    idempotency_key: str | None = Field(default=None, min_length=8, max_length=128)


class UndoActionResult(BaseModel):
    record_id: int
    step_id: str
    action_type: str
    status: Literal["completed", "skipped", "failed"]
    message: str


class UndoResult(BaseModel):
    workflow_id: str
    status: Literal["partially_undone", "fully_undone", "unavailable"]
    completed: int
    skipped: int
    failed: int
    actions: list[UndoActionResult]
