export type StepStatus = "pending" | "running" | "completed" | "skipped" | "failed" | "conflict" | "undone";

export type StructuredError = {
  code: string;
  category: string;
  message: string;
  user_message: string;
  recoverable: boolean;
  retryable: boolean;
  step_id?: string | null;
  workflow_id?: string | null;
  tool_name?: string | null;
  details: Record<string, unknown>;
  timestamp: string;
  correlation_id: string;
};

export class ApiError extends Error {
  detail: StructuredError;
  status: number;

  constructor(detail: StructuredError, status: number) {
    super(detail.user_message);
    this.name = "ApiError";
    this.detail = detail;
    this.status = status;
  }
}

export type WorkflowStep = {
  id: string;
  tool: string;
  arguments: Record<string, unknown>;
  description: string;
  risk_level: "low" | "medium" | "high";
  requires_confirmation: boolean;
  destructive: boolean;
  dependencies: string[];
  preconditions: PathPrecondition[];
};
export type ExpectedPathState = {
  relative_path: string;
  expected_exists: boolean;
  entry_type: "file" | "directory" | "symlink" | "missing";
  sha256?: string | null;
  size_bytes?: number | null;
  modified_time_ns?: number | null;
  inode?: number | null;
  device?: number | null;
  symlink_target?: string | null;
  captured_at: string;
};
export type PathPrecondition = {
  id: string;
  role: "source" | "destination" | "input" | "directory" | "destination_directory" | "placeholder";
  state: ExpectedPathState;
  verify_content: boolean;
  operation_id?: string | null;
  planned_state?: boolean;
};

export type PlanningSource = "ollama" | "openai" | "mock" | "deterministic_fallback";

export function summaryModeLabel(mode: unknown): string {
  const value = String(mode);
  return value.startsWith("gpt-") ? "Legacy summary" : value;
}
export type PlannerMetadata = {
  model?: string | null;
  planning_source: PlanningSource;
  provider?: string | null;
  server_version?: string | null;
  request_duration_ms: number;
  prompt_character_count?: number;
  response_character_count?: number;
  validation_attempt_count: number;
  repair_attempted: boolean;
  normalization_applied?: boolean;
  offered_tool_count?: number;
  final_validation_result: "valid" | "invalid";
  fallback_reason?: string | null;
  error_category?: string | null;
};
export type WorkflowPlan = {
  goal: string;
  summary: string;
  steps: WorkflowStep[];
  planning_source: PlanningSource;
  warnings: string[];
  unsupported_portions: string[];
  planner_metadata: PlannerMetadata;
  plan_id?: string | null;
  revision: number;
  integrity_hash?: string | null;
  workspace_identity?: string | null;
  precondition_schema_version: number;
};
export type PlanGenerationResponse = {
  plan: WorkflowPlan;
  planning_source: PlanningSource;
  model?: string | null;
  warnings: string[];
  unsupported_portions: string[];
  approval_required: boolean;
  metadata: PlannerMetadata;
};
export type PlanChangeSummary = {
  added_step_ids: string[];
  removed_step_ids: string[];
  modified_step_ids: string[];
  unchanged_step_ids: string[];
  summary: string;
  warnings: string[];
  unsupported_modifications: string[];
  dependency_changes?: string[];
  path_changes?: string[];
  output_changes?: string[];
  warning_changes?: string[];
};
export type PlanRefinementResponse = {
  plan: WorkflowPlan;
  changes: PlanChangeSummary;
  planning_source: PlanningSource;
  model?: string | null;
  warnings: string[];
  approval_required: boolean;
  metadata: PlannerMetadata;
};
export type PlanRefreshResponse = {
  plan: WorkflowPlan;
  changed_paths: Array<{ relative_path: string; change: string }>;
  warnings: string[];
  approval_required: boolean;
};

export type WorkflowMetrics = {
  files_moved: number;
  files_renamed: number;
  files_created: number;
  duplicates_found: number;
  duplicates_moved: number;
  bytes_moved: number;
  bytes_archived: number;
  generated_outputs: string[];
  execution_duration_ms: number;
  summary_modes: string[];
  extraction_warnings: string[];
};

export type StepExecution = {
  step_id: string;
  tool: string;
  status: "completed" | "skipped" | "failed" | "cancelled" | "conflict";
  description: string;
  started_at: string;
  finished_at: string;
  duration_ms: number;
  result: { ok: boolean; message: string; error?: string | null; error_code?: string | null; recoverable?: boolean; retryable?: boolean; attempt_count?: number; data: Record<string, unknown> };
};

export type ExecutionReport = {
  workflow_id: string;
  goal: string;
  dry_run: boolean;
  status: string;
  completed: number;
  skipped: number;
  failed: number;
  conflicts: number;
  started_at: string;
  finished_at: string;
  steps: StepExecution[];
  metrics: WorkflowMetrics;
  markdown_report: string;
};

export type WorkflowTemplate = {
  id: string;
  name: string;
  description: string;
  category: string;
  icon: string;
  default_instruction: string;
  supported_tools: string[];
  risk_level: "low" | "medium" | "high";
  requires_confirmation: boolean;
  input_fields: Array<{ id: string; label: string; type: string; required: boolean; default?: string | boolean }>;
  expected_outputs: string[];
  expected_actions: string[];
  version: number;
};

export type WorkflowHistoryItem = {
  workflow_id: string;
  goal: string;
  instruction: string;
  workspace: string;
  created_at: string;
  finished_at?: string | null;
  status: string;
  completed: number;
  failed: number;
  conflicts: number;
  skipped: number;
  duration_ms: number;
  dry_run: boolean;
  undo_status: "available" | "partially_undone" | "fully_undone" | "unavailable";
};

export type WorkflowDetail = WorkflowHistoryItem & {
  plan: WorkflowPlan;
  report?: ExecutionReport | null;
  logs: Array<{
    id: number;
    step_id: string;
    tool: string;
    status: string;
    description: string;
    result: { message?: string; error?: string | null; error_code?: string | null; retryable?: boolean; recoverable?: boolean; data?: Record<string, unknown> };
    started_at: string;
    finished_at?: string | null;
    duration_ms: number;
  }>;
  terminal_error?: Record<string, unknown> | null;
};

export type UndoAction = {
  id: number;
  step_id: string;
  action_type: string;
  original_path?: string | null;
  resulting_path: string;
  status: string;
  preview_status: "available" | "conflict" | "unavailable" | "already_undone";
  preview_message: string;
};

export type UndoPreview = {
  workflow_id: string;
  status: string;
  actions: UndoAction[];
  available: number;
  conflicts: number;
  unavailable: number;
};

export type UndoResult = {
  workflow_id: string;
  status: string;
  completed: number;
  skipped: number;
  failed: number;
  actions: Array<{ record_id: number; step_id: string; action_type: string; status: string; message: string }>;
};
export type AIStatus = {
  enabled: boolean;
  available: boolean;
  base_url: string;
  server_version?: string | null;
  configured_model?: string | null;
  selected_model?: string | null;
  configured_model_installed: boolean;
  installed_model_count: number;
  deterministic_fallback_enabled: boolean;
  user_message: string;
  selected_summarizer_model?: string | null;
  summarizer_model_installed?: boolean;
  planner_model_auto_selected?: boolean;
  summarizer_model_auto_selected?: boolean;
  planner_validation_status?: string | null;
  summarizer_validation_status?: string | null;
};
export type OllamaModel = {
  name: string;
  size_bytes?: number | null;
  parameter_size?: string | null;
  quantization?: string | null;
  family?: string | null;
  modified_at?: string | null;
};
export type LocalAISettings = {
  schema_version: number;
  ollama_enabled: boolean;
  base_url: string;
  planner_model?: string | null;
  summarizer_model?: string | null;
  deterministic_fallback_enabled: boolean;
  request_timeout_seconds: number;
  keep_alive: string;
  temperature: number;
};
export type LocalAISettingsResponse = {
  settings: LocalAISettings;
  sources: Record<string, "default" | "environment" | "persisted">;
  status: AIStatus;
};
export type ModelValidationResult = {
  model: string;
  reachable: boolean;
  json_capability: boolean;
  planner_schema_capability: boolean;
  summary_capability: boolean;
  duration_ms: number;
  warnings: string[];
};
export type FirstRunState = {
  setup_complete: boolean;
  ollama_reachable: boolean;
  installed_model_count: number;
  planner_model_configured: boolean;
  summarizer_model_configured: boolean;
  planner_model_validated: boolean;
  summarizer_model_validated: boolean;
  deterministic_mode_available: boolean;
  deterministic_only: boolean;
  next_action: string;
};

const API_BASE = import.meta.env.VITE_API_BASE ?? "http://localhost:8000/api";

async function api<T>(path: string, options?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${path}`, options);
  } catch {
    throw new ApiError({
      code: "BACKEND_UNAVAILABLE",
      category: "network",
      message: "The backend could not be reached.",
      user_message: "The local workflow service is unavailable. Start the backend, then retry safely.",
      recoverable: true,
      retryable: true,
      details: {},
      timestamp: new Date().toISOString(),
      correlation_id: "unavailable",
    }, 503);
  }
  if (!response.ok) {
    const payload = await response.json().catch(() => ({}));
    if (payload.error && typeof payload.error.user_message === "string") {
      throw new ApiError(payload.error as StructuredError, response.status);
    }
    const message = typeof payload.detail === "string" ? payload.detail : "The request could not be completed.";
    throw new ApiError({
      code: response.status === 404 ? "WORKFLOW_NOT_FOUND" : "INTERNAL_ERROR",
      category: "http", message, user_message: message, recoverable: response.status < 500,
      retryable: response.status >= 500, details: {}, timestamp: new Date().toISOString(), correlation_id: "unavailable",
    }, response.status);
  }
  return response.json() as Promise<T>;
}

function post<T>(path: string, body: unknown): Promise<T> {
  return api<T>(path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
}

export function createPlan(workspace: string, instruction: string, preferredSource: "ollama" | "deterministic" = "ollama", templateId?: string) {
  return post<PlanGenerationResponse>("/plans/generate", { workspace, instruction, template_id: templateId, preferred_source: preferredSource });
}

export function refinePlan(workspace: string, originalInstruction: string, existingPlan: WorkflowPlan, refinementInstruction: string) {
  return post<PlanRefinementResponse>("/plans/refine", {
    workspace, original_instruction: originalInstruction, existing_plan: existingPlan,
    refinement_instruction: refinementInstruction, preferred_source: "ollama",
  });
}

export function approvePlan(workspace: string, plan: WorkflowPlan) {
  return post<{ plan_id: string; revision: number; integrity_hash: string; approval_token: string; approved_at: string }>(
    "/plans/approve",
    { workspace, plan },
  );
}

export function refreshPlanState(workspace: string, plan: WorkflowPlan) {
  return post<PlanRefreshResponse>(
    "/plans/refresh-state",
    { workspace, plan },
  );
}

export function startWorkflow(workspace: string, instruction: string, plan: WorkflowPlan, dryRun: boolean, confirmedStepIds: string[], templateId?: string, idempotencyKey?: string, approvalToken?: string) {
  return post<{ workflow_id: string; status: string }>("/workflows/start", {
    workspace, instruction, plan, template_id: templateId, dry_run: dryRun, confirmed_step_ids: confirmedStepIds, idempotency_key: idempotencyKey, approval_token: approvalToken,
  });
}

export const getTemplates = () => api<WorkflowTemplate[]>("/templates");
export const getAIStatus = () => api<AIStatus>("/ai/status");
export const getAIModels = () => api<OllamaModel[]>("/ai/models");
export const getAISettings = () => api<LocalAISettingsResponse>("/ai/settings");
export const saveAISettings = (settings: LocalAISettings) => api<LocalAISettingsResponse>("/ai/settings", {
  method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(settings),
});
export const resetAISettings = () => post<LocalAISettingsResponse>("/ai/settings/reset", {});
export const validateAIModel = (model: string, capability: "planner" | "summarizer" | "both") =>
  post<ModelValidationResult>("/ai/models/validate", { model, capability });
export const getSetupStatus = () => api<FirstRunState>("/setup/status");
export const completeSetup = (deterministicOnly = false) =>
  post<FirstRunState>("/setup/complete", { deterministic_only: deterministicOnly });
export const useDeterministicSetup = () => post<FirstRunState>("/setup/use-deterministic", {});
export const getHistory = () => api<WorkflowHistoryItem[]>("/workflows");
export const getWorkflow = (id: string) => api<WorkflowDetail>(`/workflows/${id}`);
export const getUndoPreview = (id: string) => api<UndoPreview>(`/workflows/${id}/undo-preview`);
export const runUndo = (id: string, idempotencyKey?: string) => post<UndoResult>(`/workflows/${id}/undo`, { confirm: true, idempotency_key: idempotencyKey });
