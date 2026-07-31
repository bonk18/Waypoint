// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ExecutionTimeline } from "./ExecutionTimeline";
import { LocalAIStatus } from "./LocalAIStatus";
import { LocalAISettingsPanel } from "./LocalAISettingsPanel";
import { FirstRunPanel } from "./FirstRunPanel";
import { PlanRefinementPanel } from "./PlanRefinementPanel";
import { PartialResults } from "./PartialResults";
import { PlanSafetyDetails } from "./PlanSafetyDetails";
import { PreconditionConflictPanel } from "./PreconditionConflictPanel";
import { PlannerErrorAlert } from "./PlannerErrorAlert";
import { PlannerSummary } from "./PlannerSummary";
import { TemplateGrid } from "./TemplateGrid";
import { UndoDialog } from "./UndoDialog";
import { ApiError, getTemplates, type StepExecution, type StructuredError, type WorkflowDetail, type WorkflowPlan, type WorkflowTemplate } from "../lib/api";
import { refinementPreviewState, refreshedPreviewState } from "../lib/planning";
import { pollingShouldStop, RequestGate } from "../lib/requestSafety";

const template: WorkflowTemplate = {
  id: "clean-downloads", name: "Clean Downloads", description: "Organize safely", category: "Organization", icon: "sparkles",
  default_instruction: "Organize this folder", supported_tools: ["sort_by_extension"], risk_level: "medium",
  requires_confirmation: true, input_fields: [], expected_outputs: ["report.md"], expected_actions: ["Sort files"], version: 1,
};

const plan: WorkflowPlan = { goal: "Organize", steps: [
  { id: "one", tool: "list_files", arguments: { path: "." }, description: "Inspect files", risk_level: "low", requires_confirmation: false, destructive: false, dependencies: [], preconditions: [] },
  { id: "two", tool: "generate_report", arguments: { output: "report.md" }, description: "Generate report", risk_level: "low", requires_confirmation: false, destructive: false, dependencies: [], preconditions: [] },
], summary: "Organize safely", planning_source: "mock", warnings: [], unsupported_portions: [], planner_metadata: { planning_source: "mock", request_duration_ms: 0, validation_attempt_count: 1, repair_attempted: false, final_validation_result: "valid" }, revision: 1, precondition_schema_version: 1 };

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("workflow product components", () => {
  it("renders templates and selects one", () => {
    const select = vi.fn();
    render(<TemplateGrid templates={[template]} onSelect={select} />);
    expect(screen.getByText("Clean Downloads")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Use template" }));
    expect(select).toHaveBeenCalledWith(template);
  });

  it("renders actual execution state and pending timeline steps", () => {
    const completed: StepExecution = {
      step_id: "one", tool: "list_files", status: "completed", description: "Inspect files",
      started_at: "2026-01-01T00:00:00Z", finished_at: "2026-01-01T00:00:00.010Z", duration_ms: 10,
      result: { ok: true, message: "Found 3 files", data: {} },
    };
    render(<ExecutionTimeline plan={plan} steps={[completed]} running={true} />);
    expect(screen.getByText("Found 3 files")).toBeInTheDocument();
    expect(screen.getByText("The tool is running now.")).toBeInTheDocument();
  });

  it("requires the explicit undo confirmation button", () => {
    const confirm = vi.fn();
    render(<UndoDialog busy={false} onCancel={() => undefined} onConfirm={confirm} preview={{
      workflow_id: "workflow", status: "available", available: 1, conflicts: 0, unavailable: 0,
      actions: [{ id: 1, step_id: "one", action_type: "restore_move", original_path: "a.txt", resulting_path: "Trash/a.txt", status: "pending", preview_status: "available", preview_message: "Restore Trash/a.txt to a.txt." }],
    }} />);
    expect(screen.getByText("Restore Trash/a.txt to a.txt.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Undo 1 actions" }));
    expect(confirm).toHaveBeenCalledOnce();
  });

  it("renders planning source, model, warnings, and change summary", () => {
    render(<PlannerSummary source="ollama" model="qwen-test:8b" metadata={{ ...plan.planner_metadata, planning_source: "ollama", provider: "ollama" }} warnings={["Review uncertain files"]} unsupported={["Spotify control"]} changes={{ added_step_ids: ["two"], removed_step_ids: [], modified_step_ids: ["one"], unchanged_step_ids: [], summary: "Added 1 step; Updated 1 step.", warnings: [], unsupported_modifications: [] }} />);
    expect(screen.getByText("Local: qwen-test:8b")).toBeInTheDocument();
    expect(screen.getByText("Plan updated")).toBeInTheDocument();
    expect(screen.getByText(/Unsupported: Spotify control/)).toBeInTheDocument();
  });

  it("renders local availability, fallback guidance, and refresh", () => {
    const refresh = vi.fn();
    const { rerender } = render(<LocalAIStatus loading={false} onRefresh={refresh} status={{
      enabled: true,
      available: false,
      base_url: "http://127.0.0.1:11434",
      configured_model: null,
      selected_model: null,
      configured_model_installed: false,
      installed_model_count: 0,
      deterministic_fallback_enabled: true,
      user_message: "Ollama is not running. Start Ollama and try again.",
    }} />);
    expect(screen.getByText(/Ollama is not running/)).toBeInTheDocument();
    expect(screen.getByText(/no cloud request/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh status" }));
    expect(refresh).toHaveBeenCalledOnce();
    rerender(<LocalAIStatus loading={false} onRefresh={refresh} status={{
      enabled: true,
      available: true,
      base_url: "http://127.0.0.1:11434",
      configured_model: null,
      selected_model: null,
      configured_model_installed: false,
      installed_model_count: 0,
      deterministic_fallback_enabled: true,
      user_message: "No model configured.",
    }} />);
    expect(screen.getByText(/No local models are installed/)).toBeInTheDocument();
    rerender(<LocalAIStatus loading={false} onRefresh={refresh} status={{
      enabled: true,
      available: true,
      base_url: "http://127.0.0.1:11434",
      configured_model: "missing:8b",
      selected_model: null,
      configured_model_installed: false,
      installed_model_count: 1,
      deterministic_fallback_enabled: true,
      user_message: "The selected local model is not installed.",
    }} />);
    expect(screen.getByText("The selected local model is not installed.")).toBeInTheDocument();
  });

  it("offers a deterministic first-run path without executing install commands", () => {
    const deterministic = vi.fn();
    render(<FirstRunPanel busy={false} state={{
      setup_complete: false, ollama_reachable: false, installed_model_count: 0,
      planner_model_configured: false, summarizer_model_configured: false,
      planner_model_validated: false, summarizer_model_validated: false,
      deterministic_mode_available: true, deterministic_only: false,
      next_action: "start_ollama_or_choose_deterministic",
    }} onRetry={() => undefined} onSettings={() => undefined} onDeterministic={deterministic} />);
    expect(screen.getByText(/Ollama is not currently reachable/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue deterministic-only" }));
    expect(deterministic).toHaveBeenCalledOnce();
    expect(screen.queryByRole("textbox", { name: /API key/i })).not.toBeInTheDocument();
  });

  it("loads and saves local settings with separate model selectors", async () => {
    const payload = {
      settings: {
        schema_version: 1, ollama_enabled: false, base_url: "http://127.0.0.1:11434",
        planner_model: null, summarizer_model: null, deterministic_fallback_enabled: true,
        request_timeout_seconds: 120, keep_alive: "10m", temperature: 0,
      },
      sources: {},
      status: {
        enabled: false, available: false, base_url: "http://127.0.0.1:11434",
        configured_model_installed: false, installed_model_count: 0,
        deterministic_fallback_enabled: true, user_message: "Deterministic mode.",
      },
    };
    const fetchMock = vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => payload })
      .mockResolvedValueOnce({ ok: true, json: async () => payload });
    vi.stubGlobal("fetch", fetchMock);
    render(<LocalAISettingsPanel onChanged={() => undefined} onError={() => undefined} />);
    await screen.findByLabelText("Ollama base URL");
    expect(screen.getByLabelText("Planner model")).toBeInTheDocument();
    expect(screen.getByLabelText("Summarizer model")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Save settings" }));
    await waitFor(() => expect(fetchMock).toHaveBeenCalledTimes(2));
    expect(fetchMock.mock.calls[1][1]?.method).toBe("PUT");
    expect(screen.queryByRole("textbox", { name: /API key/i })).not.toBeInTheDocument();
  });

  it("shows safe planner errors", () => {
    render(<PlannerErrorAlert message="The generated plan did not pass safety validation." />);
    expect(screen.getByRole("alert")).toHaveTextContent("did not pass safety validation");
  });

  it("renders structured retryable errors and correlation IDs", () => {
    const retry = vi.fn();
    const error: StructuredError = { code: "OLLAMA_TIMEOUT", category: "planner", message: "Timed out", user_message: "Local planning timed out. No files were modified.", recoverable: true, retryable: true, details: {}, timestamp: "2026-01-01T00:00:00Z", correlation_id: "corr-123" };
    render(<PlannerErrorAlert error={error} onRetry={retry} />);
    expect(screen.getByText(/corr-123/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Retry safely" }));
    expect(retry).toHaveBeenCalledOnce();
  });

  it("hides retry for non-retryable errors", () => {
    const error: StructuredError = { code: "PATH_OUTSIDE_WORKSPACE", category: "workspace", message: "Unsafe", user_message: "A path failed the workspace safety check.", recoverable: false, retryable: false, details: {}, timestamp: "2026-01-01T00:00:00Z", correlation_id: "corr-safe" };
    render(<PlannerErrorAlert error={error} onRetry={() => undefined} />);
    expect(screen.queryByRole("button", { name: "Retry safely" })).not.toBeInTheDocument();
  });

  it("renders summary mode and extraction quality warnings", () => {
    const summaryStep: StepExecution = {
      step_id: "one", tool: "summarize_document", status: "completed", description: "Summarize",
      started_at: "2026-01-01T00:00:00Z", finished_at: "2026-01-01T00:00:01Z", duration_ms: 1000,
      result: { ok: true, message: "Summary written", data: { summary: "# Local summary\n\nBounded preview.", summary_metadata: { mode: "deterministic_fallback" }, extraction: { quality_classification: "low" } } },
    };
    render(<ExecutionTimeline plan={{ ...plan, steps: [{ ...plan.steps[0], tool: "summarize_document", description: "Summarize" }] }} steps={[summaryStep]} running={false} />);
    expect(screen.getByText("Summary: deterministic_fallback")).toBeInTheDocument();
    expect(screen.getByText("Extraction quality: low")).toBeInTheDocument();
    expect(screen.getByText("Preview generated summary")).toBeInTheDocument();
  });

  it("does not expose a historical cloud model label", () => {
    const historical: StepExecution = {
      step_id: "one", tool: "summarize_document", status: "completed", description: "Summarize",
      started_at: "2026-01-01T00:00:00Z", finished_at: "2026-01-01T00:00:01Z", duration_ms: 1000,
      result: { ok: true, message: "Summary written", data: { summary_metadata: { mode: "gpt-5.6" } } },
    };
    render(<ExecutionTimeline plan={{ ...plan, steps: [{ ...plan.steps[0], tool: "summarize_document", description: "Summarize" }] }} steps={[historical]} running={false} />);
    expect(screen.getByText("Summary: Legacy summary")).toBeInTheDocument();
    expect(screen.queryByText(/gpt-5\.6/)).not.toBeInTheDocument();
  });

  it("shows partial results and undo after an interrupted workflow", () => {
    const detail = { workflow_id: "wf", goal: "Partial", instruction: "run", workspace: "/workspace", created_at: "2026-01-01T00:00:00Z", status: "interrupted", completed: 1, failed: 0, conflicts: 0, skipped: 1, duration_ms: 10, dry_run: false, undo_status: "available", plan, logs: [] } as WorkflowDetail;
    render(<PartialResults detail={detail} onUndo={() => undefined} />);
    expect(screen.getByText("Partial results preserved")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Undo completed actions" })).toBeInTheDocument();
  });

  it("stops polling missing workflows and blocks duplicate request entry", () => {
    const detail: StructuredError = { code: "WORKFLOW_NOT_FOUND", category: "http", message: "Missing", user_message: "Missing", recoverable: true, retryable: false, details: {}, timestamp: "2026-01-01T00:00:00Z", correlation_id: "none" };
    expect(pollingShouldStop(new ApiError(detail, 404), 1)).toBe(true);
    const gate = new RequestGate();
    expect(gate.enter()).toBe(true);
    expect(gate.enter()).toBe(false);
    gate.leave();
    expect(gate.enter()).toBe(true);
  });

  it("submits a refinement and resets approval in revised preview state", () => {
    const submit = vi.fn();
    render(<PlanRefinementPanel busy={false} onSubmit={submit} />);
    fireEvent.change(screen.getByLabelText("Refine this plan"), { target: { value: "Keep the duplicates" } });
    fireEvent.click(screen.getByRole("button", { name: "Update Plan" }));
    expect(submit).toHaveBeenCalledWith("Keep the duplicates");
    const state = refinementPreviewState({ plan: { ...plan, steps: [plan.steps[0]] }, planning_source: "deterministic_fallback", warnings: [], approval_required: true, metadata: { ...plan.planner_metadata, planning_source: "deterministic_fallback" }, changes: { added_step_ids: [], removed_step_ids: ["two"], modified_step_ids: [], unchanged_step_ids: ["one"], summary: "Removed 1 step.", warnings: [], unsupported_modifications: [] } });
    expect(state.approved).toBe(false);
    expect(state.plan.steps).toHaveLength(1);
  });

  it("maps backend network failures to a retryable safe error", async () => {
    vi.stubGlobal("fetch", vi.fn().mockRejectedValue(new TypeError("secret network details")));
    await expect(getTemplates()).rejects.toMatchObject({
      detail: {
        code: "BACKEND_UNAVAILABLE",
        category: "network",
        retryable: true,
      },
      status: 503,
    });
  });

  it("renders expandable file-state safety without exposing editable hashes", () => {
    render(<PlanSafetyDetails preconditions={[{
      id: "pc-1",
      role: "source",
      verify_content: true,
      state: {
        relative_path: "documents/report.pdf",
        expected_exists: true,
        entry_type: "file",
        size_bytes: 2048,
        sha256: "secret-full-hash",
        captured_at: "2026-01-01T00:00:00Z",
      },
    }]} />);
    expect(screen.getByText("1 safety checks")).toBeInTheDocument();
    expect(screen.getByText("documents/report.pdf")).toBeInTheDocument();
    expect(screen.getByText(/source · file · 2.0 KB/)).toBeInTheDocument();
    expect(screen.queryByDisplayValue(/secret-full-hash/)).not.toBeInTheDocument();
    expect(screen.queryByText("secret-full-hash")).not.toBeInTheDocument();
  });

  it("renders the conflicted path and submits refresh after no mutation", () => {
    const refresh = vi.fn();
    const conflict: StepExecution = {
      step_id: "move",
      tool: "move_file",
      status: "conflict",
      description: "Move report",
      started_at: "2026-01-01T00:00:00Z",
      finished_at: "2026-01-01T00:00:00Z",
      duration_ms: 1,
      result: {
        ok: false,
        message: "The file changed after approval.",
        error_code: "SOURCE_HASH_MISMATCH",
        data: { conflict: { relative_path: "documents/report.pdf", mutation_performed: false } },
      },
    };
    render(<PreconditionConflictPanel steps={[conflict]} busy={false} onRefresh={refresh} />);
    expect(screen.getByRole("alert")).toHaveTextContent("No mutation occurred");
    expect(screen.getByText("documents/report.pdf")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh Plan State" }));
    expect(refresh).toHaveBeenCalledOnce();
  });

  it("clears approval and token after refreshed state", () => {
    const refreshedPlan = { ...plan, revision: 2 };
    const state = refreshedPreviewState({
      plan: refreshedPlan,
      changed_paths: [{ relative_path: "notes.txt", change: "state_changed" }],
      warnings: ["Approval was reset."],
      approval_required: true,
    });
    expect(state.plan.revision).toBe(2);
    expect(state.approved).toBe(false);
    expect(state.approvalToken).toBeNull();
  });

  it("renders stale revision errors as safe non-retryable guidance", () => {
    const error: StructuredError = {
      code: "PLAN_REVISION_STALE",
      category: "approval",
      message: "Stale revision",
      user_message: "This plan revision is stale. Refresh Plan State and approve it again.",
      recoverable: true,
      retryable: false,
      details: {},
      timestamp: "2026-01-01T00:00:00Z",
      correlation_id: "state-1",
    };
    render(<PlannerErrorAlert error={error} onRetry={() => undefined} />);
    expect(screen.getByRole("alert")).toHaveTextContent("Refresh Plan State");
    expect(screen.queryByRole("button", { name: "Retry safely" })).not.toBeInTheDocument();
  });
});
