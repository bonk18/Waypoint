// @vitest-environment jsdom
import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "./main";

const status = {
  enabled: false,
  available: false,
  base_url: "http://127.0.0.1:11434",
  configured_model_installed: false,
  installed_model_count: 0,
  deterministic_fallback_enabled: true,
  user_message: "Deterministic mode is available.",
};

const setupIncomplete = {
  setup_complete: false,
  ollama_reachable: false,
  installed_model_count: 0,
  planner_model_configured: false,
  summarizer_model_configured: false,
  planner_model_validated: false,
  summarizer_model_validated: false,
  deterministic_mode_available: true,
  deterministic_only: false,
  next_action: "start_ollama_or_choose_deterministic",
};

const plan = {
  goal: "Organize safely",
  summary: "Move one approved file into its extension folder.",
  planning_source: "deterministic_fallback",
  warnings: ["Ollama was unavailable."],
  unsupported_portions: [],
  planner_metadata: {
    planning_source: "deterministic_fallback",
    provider: "deterministic",
    model: null,
    request_duration_ms: 1,
    validation_attempt_count: 1,
    repair_attempted: false,
    final_validation_result: "valid",
  },
  plan_id: "plan-1",
  revision: 1,
  integrity_hash: "backend-integrity",
  workspace_identity: "workspace-identity",
  precondition_schema_version: 1,
  steps: [{
    id: "step_sort",
    tool: "sort_by_extension",
    arguments: { path: "." },
    description: "Organize files by extension.",
    risk_level: "medium",
    requires_confirmation: true,
    destructive: true,
    dependencies: [],
    preconditions: [{
      id: "source:notes.txt",
      role: "source",
      verify_content: true,
      state: {
        relative_path: "notes.txt",
        expected_exists: true,
        entry_type: "file",
        sha256: "not-rendered",
        size_bytes: 12,
        captured_at: "2026-07-24T00:00:00Z",
      },
    }],
  }],
};

function response(body: unknown, statusCode = 200) {
  return Promise.resolve({
    ok: statusCode >= 200 && statusCode < 300,
    status: statusCode,
    json: async () => body,
  } as Response);
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("mounted local-first application", () => {
  it("completes first run in deterministic-only mode and exposes settings", async () => {
    let setup = setupIncomplete;
    vi.stubGlobal("fetch", vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      const path = String(input);
      if (path.endsWith("/templates")) return response([]);
      if (path.endsWith("/ai/status")) return response(status);
      if (path.endsWith("/setup/status")) return response(setup);
      if (path.endsWith("/setup/use-deterministic") && options?.method === "POST") {
        setup = { ...setupIncomplete, setup_complete: true, deterministic_only: true, next_action: "ready" };
        return response(setup);
      }
      if (path.endsWith("/ai/settings")) {
        return response({
          settings: {
            schema_version: 1,
            ollama_enabled: false,
            base_url: "http://127.0.0.1:11434",
            planner_model: null,
            summarizer_model: null,
            deterministic_fallback_enabled: true,
            request_timeout_seconds: 120,
            keep_alive: "10m",
            temperature: 0,
          },
          sources: {},
          status,
        });
      }
      throw new Error(`Unexpected request: ${options?.method ?? "GET"} ${path}`);
    }));

    render(<App />);
    expect(await screen.findByText("Ollama is not currently reachable. Start it locally, then retry.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Continue deterministic-only" }));
    expect(await screen.findByText("What should the agent handle?")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: /Settings/ }));
    expect(await screen.findByRole("region", { name: "Local AI settings" })).toBeInTheDocument();
    expect(screen.getByLabelText("Planner model")).toBeInTheDocument();
    expect(screen.getByLabelText("Summarizer model")).toBeInTheDocument();
    expect(screen.queryByLabelText(/API key/i)).not.toBeInTheDocument();
  });

  it("runs the mounted approval, execution, polling, report, and undo flow", async () => {
    const setup = { ...setupIncomplete, setup_complete: true, deterministic_only: true, next_action: "ready" };
    const report = {
      workflow_id: "workflow-1",
      goal: plan.goal,
      dry_run: false,
      status: "completed",
      completed: 1,
      skipped: 0,
      failed: 0,
      conflicts: 0,
      started_at: "2026-07-24T00:00:00Z",
      finished_at: "2026-07-24T00:00:01Z",
      steps: [{
        step_id: "step_sort",
        tool: "sort_by_extension",
        status: "completed",
        description: "Organize files by extension.",
        started_at: "2026-07-24T00:00:00Z",
        finished_at: "2026-07-24T00:00:01Z",
        duration_ms: 1000,
        result: { ok: true, message: "Moved notes.txt to txt/notes.txt.", data: {} },
      }],
      metrics: {
        files_moved: 1,
        files_renamed: 0,
        files_created: 0,
        duplicates_found: 0,
        duplicates_moved: 0,
        bytes_moved: 12,
        bytes_archived: 0,
        generated_outputs: [],
        execution_duration_ms: 1000,
        summary_modes: [],
        extraction_warnings: [],
      },
      markdown_report: "# Completion report",
    };
    let undone = false;
    const fetchMock = vi.fn((input: RequestInfo | URL, options?: RequestInit) => {
      const path = String(input);
      if (path.endsWith("/templates")) return response([]);
      if (path.endsWith("/ai/status")) return response(status);
      if (path.endsWith("/setup/status")) return response(setup);
      if (path.endsWith("/plans/generate")) {
        return response({
          plan,
          planning_source: "deterministic_fallback",
          model: null,
          warnings: plan.warnings,
          unsupported_portions: [],
          approval_required: true,
          metadata: plan.planner_metadata,
        });
      }
      if (path.endsWith("/plans/approve")) {
        return response({
          plan_id: plan.plan_id,
          revision: 1,
          integrity_hash: plan.integrity_hash,
          approval_token: "approval-token",
          approved_at: "2026-07-24T00:00:00Z",
        });
      }
      if (path.endsWith("/workflows/start")) return response({ workflow_id: "workflow-1", status: "running" });
      if (path.endsWith("/workflows/workflow-1/undo-preview")) {
        return response({
          workflow_id: "workflow-1",
          status: "available",
          available: 1,
          conflicts: 0,
          unavailable: 0,
          actions: [{
            id: 1,
            step_id: "step_sort",
            action_type: "restore_move",
            original_path: "notes.txt",
            resulting_path: "txt/notes.txt",
            status: "pending",
            preview_status: "available",
            preview_message: "Restore txt/notes.txt to notes.txt.",
          }],
        });
      }
      if (path.endsWith("/workflows/workflow-1/undo") && options?.method === "POST") {
        undone = true;
        return response({
          workflow_id: "workflow-1",
          status: "fully_undone",
          completed: 1,
          skipped: 0,
          failed: 0,
          actions: [],
        });
      }
      if (path.endsWith("/workflows/workflow-1")) {
        return response({
          workflow_id: "workflow-1",
          goal: plan.goal,
          instruction: "Organize files by extension.",
          workspace: "/tmp/demo",
          created_at: "2026-07-24T00:00:00Z",
          finished_at: "2026-07-24T00:00:01Z",
          status: "completed",
          completed: 1,
          failed: 0,
          conflicts: 0,
          skipped: 0,
          duration_ms: 1000,
          dry_run: false,
          undo_status: undone ? "fully_undone" : "available",
          plan,
          report,
          logs: [],
        });
      }
      if (path.endsWith("/workflows")) return response([]);
      throw new Error(`Unexpected request: ${options?.method ?? "GET"} ${path}`);
    });
    vi.stubGlobal("fetch", fetchMock);

    render(<App />);
    await screen.findByText("What should the agent handle?");
    fireEvent.change(screen.getByLabelText("Workspace directory"), { target: { value: "/tmp/demo" } });
    fireEvent.change(screen.getByLabelText("Workflow instruction"), { target: { value: "Organize files by extension." } });
    fireEvent.click(screen.getByLabelText("Dry run first"));
    fireEvent.click(screen.getByRole("button", { name: "Generate plan" }));

    expect(await screen.findByText("Move one approved file into its extension folder.")).toBeInTheDocument();
    expect(screen.getByText("File-state safety attached")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Approve plan" }));
    expect(await screen.findByText(/Plan revision 1 approved/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Execute approved plan" }));

    expect(await screen.findByText("Moved notes.txt to txt/notes.txt.")).toBeInTheDocument();
    expect(screen.getByText("Workflow report")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Undo workflow" }));
    expect(await screen.findByText("Restore txt/notes.txt to notes.txt.")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Undo 1 actions" }));
    await waitFor(() => expect(undone).toBe(true));
    expect(await screen.findByText(/Undo finished: 1 restored/)).toBeInTheDocument();
  });
});
