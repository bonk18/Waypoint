import React, { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { ExecutionTimeline } from "./components/ExecutionTimeline";
import { LocalAIStatus } from "./components/LocalAIStatus";
import { LocalAISettingsPanel } from "./components/LocalAISettingsPanel";
import { FirstRunPanel } from "./components/FirstRunPanel";
import { PlanSafetyDetails } from "./components/PlanSafetyDetails";
import { PlanRefinementPanel } from "./components/PlanRefinementPanel";
import { PartialResults } from "./components/PartialResults";
import { PreconditionConflictPanel } from "./components/PreconditionConflictPanel";
import { PlannerErrorAlert } from "./components/PlannerErrorAlert";
import { PlannerSummary } from "./components/PlannerSummary";
import { TemplateGrid } from "./components/TemplateGrid";
import { UndoDialog } from "./components/UndoDialog";
import {
  ApiError, approvePlan, completeSetup, createPlan, getAIStatus, getHistory, getSetupStatus, getTemplates, getUndoPreview, getWorkflow, refinePlan, refreshPlanState, runUndo, startWorkflow, useDeterministicSetup,
  type ExecutionReport, type UndoPreview, type WorkflowDetail, type WorkflowHistoryItem,
  summaryModeLabel, type AIStatus, type FirstRunState, type PlanChangeSummary, type PlannerMetadata, type PlanningSource, type StructuredError, type WorkflowPlan, type WorkflowTemplate,
} from "./lib/api";
import "./styles.css";
import { refinementPreviewState, refreshedPreviewState } from "./lib/planning";
import { pollingShouldStop } from "./lib/requestSafety";

type Page = "new" | "templates" | "history" | "settings";
const samples = [
  "Organize this folder by file type.",
  "Move duplicate files into Trash and generate a report.",
  "Summarize the largest PDF and save the summary as Markdown.",
  "Organize research papers, summarize them, and create an archive.",
];
const removableTools = new Set(["list_files", "detect_duplicates"]);

function friendlyError(error: unknown): StructuredError {
  if (error instanceof ApiError) return error.detail;
  return {
    code: "INTERNAL_ERROR", category: "client", message: "The request could not be completed.",
    user_message: "The request could not be completed. Review the workspace and try again.",
    recoverable: true, retryable: false, details: {}, timestamp: new Date().toISOString(), correlation_id: "unavailable",
  };
}

function formatBytes(bytes: number) {
  if (!bytes) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index ? 1 : 0)} ${units[index]}`;
}

function riskFor(tool: string, destructive: boolean) {
  if (tool === "move_duplicates_to_trash") return "medium";
  return destructive ? "medium" : "low";
}

export function App() {
  const [page, setPage] = useState<Page>("new");
  const [workspace, setWorkspace] = useState("");
  const [instruction, setInstruction] = useState(samples[1]);
  const [templates, setTemplates] = useState<WorkflowTemplate[]>([]);
  const [templatesLoading, setTemplatesLoading] = useState(true);
  const [selectedTemplate, setSelectedTemplate] = useState<WorkflowTemplate | null>(null);
  const [plan, setPlan] = useState<WorkflowPlan | null>(null);
  const [aiStatus, setAIStatus] = useState<AIStatus | null>(null);
  const [aiStatusLoading, setAIStatusLoading] = useState(true);
  const [setupState, setSetupState] = useState<FirstRunState | null>(null);
  const [setupBusy, setSetupBusy] = useState(false);
  const [plannerModel, setPlannerModel] = useState<string | null>(null);
  const [plannerMetadata, setPlannerMetadata] = useState<PlannerMetadata | null>(null);
  const [changes, setChanges] = useState<PlanChangeSummary | null>(null);
  const [approved, setApproved] = useState(false);
  const [approvalToken, setApprovalToken] = useState<string | null>(null);
  const [dryRun, setDryRun] = useState(true);
  const [detail, setDetail] = useState<WorkflowDetail | null>(null);
  const [history, setHistory] = useState<WorkflowHistoryItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [refining, setRefining] = useState(false);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState<StructuredError | null>(null);
  const [retryAction, setRetryAction] = useState<(() => void) | null>(null);
  const [undoPreview, setUndoPreview] = useState<UndoPreview | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const executionLock = useRef(false);
  const executionKey = useRef<string | null>(null);
  const undoLock = useRef(false);
  const undoKey = useRef<string | null>(null);

  function captureError(value: unknown, retry?: () => void) {
    const detail = friendlyError(value);
    setError(detail);
    setRetryAction(detail.retryable && retry ? () => retry : null);
  }

  useEffect(() => {
    getTemplates().then(setTemplates).catch((err) => captureError(err)).finally(() => setTemplatesLoading(false));
    void refreshAIStatus();
    void refreshSetup();
  }, []);

  async function refreshAIStatus() {
    setAIStatusLoading(true);
    try { setAIStatus(await getAIStatus()); }
    catch (err) { captureError(err, () => void refreshAIStatus()); }
    finally { setAIStatusLoading(false); }
  }

  async function refreshSetup() {
    try { setSetupState(await getSetupStatus()); }
    catch { setSetupState(null); }
  }

  async function chooseDeterministic() {
    setSetupBusy(true);
    try {
      setSetupState(await useDeterministicSetup());
      await refreshAIStatus();
    } catch (err) { captureError(err, () => void chooseDeterministic()); }
    finally { setSetupBusy(false); }
  }

  async function finishLocalSetup() {
    setSetupBusy(true);
    try {
      setSetupState(await completeSetup(false));
      setNotice("Local AI setup saved.");
    } catch (err) { captureError(err, () => void finishLocalSetup()); }
    finally { setSetupBusy(false); }
  }

  async function refreshHistory() {
    try { setHistory(await getHistory()); } catch (err) { captureError(err, () => void refreshHistory()); }
  }

  useEffect(() => { if (page === "history") void refreshHistory(); }, [page]);

  function useTemplate(template: WorkflowTemplate) {
    setSelectedTemplate(template);
    setInstruction(template.default_instruction);
    setPlan(null);
    setDetail(null);
    setPage("new");
  }

  async function handlePlan() {
    setBusy(true); setError(null); setNotice(null); setDetail(null);
    try {
      const result = await createPlan(workspace, instruction, "ollama", selectedTemplate?.id);
      setPlan(result.plan);
      setPlannerModel(result.model ?? null);
      setPlannerMetadata(result.metadata);
      setChanges(null);
      setApproved(false);
      setApprovalToken(null);
    }
    catch (err) { captureError(err, () => void handlePlan()); }
    finally { setBusy(false); }
  }

  async function pollWorkflow(workflowId: string) {
    let transientFailures = 0;
    for (let attempt = 0; attempt < 800; attempt += 1) {
      await new Promise((resolve) => window.setTimeout(resolve, 450));
      try {
        const next = await getWorkflow(workflowId);
        setDetail(next);
        if (next.report || next.status !== "running") return next;
      } catch (error) {
        transientFailures += 1;
        if (pollingShouldStop(error, transientFailures)) throw error;
      }
    }
    throw new ApiError({ code: "WORKFLOW_INTERRUPTED", category: "polling", message: "Workflow polling timed out.", user_message: "Workflow status could not be confirmed. Open Workflow History before retrying.", recoverable: true, retryable: true, details: {}, timestamp: new Date().toISOString(), correlation_id: "unavailable" }, 504);
  }

  async function handleExecute() {
    if (!plan) return;
    if (executionLock.current) return;
    if (!dryRun && !approved) {
      setError({ code: "PLAN_VALIDATION_FAILED", category: "approval", message: "Approval required.", user_message: "Review and approve the current plan before execution.", recoverable: true, retryable: false, details: {}, timestamp: new Date().toISOString(), correlation_id: "unavailable" });
      return;
    }
    executionLock.current = true;
    executionKey.current ??= crypto.randomUUID();
    setBusy(true); setRunning(true); setError(null); setNotice(null); setDetail(null);
    try {
      const confirmed = dryRun ? [] : plan.steps.filter((step) => step.requires_confirmation).map((step) => step.id);
      const started = await startWorkflow(workspace, instruction, plan, dryRun, confirmed, selectedTemplate?.id, executionKey.current, approvalToken ?? undefined);
      const completed = await pollWorkflow(started.workflow_id);
      setNotice(dryRun ? "Dry run complete. No files were changed." : "Workflow completed and the audit log is ready.");
      setDetail(completed);
      executionKey.current = null;
    } catch (err) { captureError(err, () => void handleExecute()); }
    finally { setBusy(false); setRunning(false); executionLock.current = false; }
  }

  async function openHistory(item: WorkflowHistoryItem) {
    setBusy(true); setError(null);
    try { const value = await getWorkflow(item.workflow_id); setDetail(value); setPlan(value.plan); setPlannerModel(value.plan.planner_metadata.model ?? null); setPlannerMetadata(value.plan.planner_metadata); setApproved(false); setApprovalToken(null); setChanges(null); setWorkspace(value.workspace); setInstruction(value.instruction); setPage("new"); }
    catch (err) { captureError(err); }
    finally { setBusy(false); }
  }

  async function openUndo(workflowId: string) {
    setBusy(true); setError(null);
    try { setUndoPreview(await getUndoPreview(workflowId)); }
    catch (err) { captureError(err, () => void openUndo(workflowId)); }
    finally { setBusy(false); }
  }

  async function confirmUndo() {
    if (!undoPreview) return;
    if (undoLock.current) return;
    undoLock.current = true;
    undoKey.current ??= crypto.randomUUID();
    setBusy(true); setError(null);
    try {
      const result = await runUndo(undoPreview.workflow_id, undoKey.current);
      setNotice(`Undo finished: ${result.completed} restored, ${result.skipped} skipped, ${result.failed} failed.`);
      setUndoPreview(null);
      setDetail(await getWorkflow(result.workflow_id));
      await refreshHistory();
      undoKey.current = null;
    } catch (err) { captureError(err, () => void confirmUndo()); }
    finally { setBusy(false); undoLock.current = false; }
  }

  function resetWorkflow() {
    setPlan(null); setDetail(null); setSelectedTemplate(null); setNotice(null); setError(null); setRetryAction(null); setDryRun(true); setApproved(false); setApprovalToken(null); setChanges(null); setPlannerMetadata(null); setPlannerModel(null); executionKey.current = null; undoKey.current = null;
  }

  async function handleRefine(refinementInstruction: string) {
    if (!plan) return;
    setRefining(true); setError(null); setNotice(null);
    try {
      const result = await refinePlan(workspace, instruction, plan, refinementInstruction);
      const revised = refinementPreviewState(result);
      setPlan(revised.plan);
      setPlannerModel(revised.model);
      setPlannerMetadata(revised.metadata);
      setChanges(revised.changes);
      setApproved(revised.approved);
      setApprovalToken(null);
      setDetail(null);
      setNotice("The revised plan passed safety validation. Review and approve it again before execution.");
    } catch (err) { captureError(err, () => void handleRefine(refinementInstruction)); }
    finally { setRefining(false); }
  }

  async function handleApprove() {
    if (!plan) return;
    setBusy(true); setError(null);
    try {
      const approval = await approvePlan(workspace, plan);
      setApprovalToken(approval.approval_token);
      setApproved(true);
      setNotice(`Plan revision ${approval.revision} approved with file-state safety checks.`);
    } catch (err) { captureError(err, () => void handleApprove()); }
    finally { setBusy(false); }
  }

  async function handleRefreshState() {
    if (!plan) return;
    setBusy(true); setError(null); setNotice(null);
    try {
      const refreshed = await refreshPlanState(workspace, plan);
      const state = refreshedPreviewState(refreshed);
      setPlan(state.plan);
      setApproved(state.approved);
      setApprovalToken(state.approvalToken);
      setDetail(null);
      executionKey.current = null;
      const changed = refreshed.changed_paths.length;
      setNotice(`File state refreshed for plan revision ${refreshed.plan.revision}. ${changed} path${changed === 1 ? "" : "s"} changed; approval is required again.`);
    } catch (err) { captureError(err, () => void handleRefreshState()); }
    finally { setBusy(false); }
  }

  const report: ExecutionReport | null = detail?.report ?? null;
  const timelineSteps = report?.steps ?? detail?.logs.filter((log) => !log.tool.startsWith("undo:")).map((log) => ({
    step_id: log.step_id, tool: log.tool, status: log.status as "completed" | "skipped" | "failed" | "cancelled" | "conflict",
    description: log.description, started_at: log.started_at, finished_at: log.finished_at ?? log.started_at,
    duration_ms: log.duration_ms, result: { ok: log.status === "completed", message: log.result.message ?? log.description, error: log.result.error, error_code: log.result.error_code, retryable: log.result.retryable, recoverable: log.result.recoverable, data: log.result.data ?? {} },
  })) ?? [];

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <button className="brand" onClick={() => setPage("new")}><span>WA</span><b>Waypoint</b></button>
        <nav aria-label="Primary navigation">
          {([['new', 'New Workflow', 'NW'], ['templates', 'Templates', 'TM'], ['history', 'Workflow History', 'HI'], ['settings', 'Settings', 'ST']] as const).map(([id, label, icon]) => (
            <button key={id} className={page === id ? "nav-item active" : "nav-item"} onClick={() => setPage(id)}><span>{icon}</span>{label}</button>
          ))}
        </nav>
        <div className="safety-note"><span className="pulse" /><b>Local safety active</b><p>Workspace-only tools. No permanent delete.</p><small>v0.1.0-alpha.1</small></div>
      </aside>

      <main className="main-area">
        <header className="topbar"><div><p className="overline">Autonomous desktop agent</p><h1>{page === "new" ? "Build a workflow" : page === "history" ? "Workflow history" : page === "templates" ? "Workflow templates" : "Settings"}</h1></div><span className="api-status">Local agent</span></header>
        {error && <PlannerErrorAlert error={error} onRetry={retryAction ?? undefined} onDismiss={() => { setError(null); setRetryAction(null); }} />}
        {notice && <div className="alert success" role="status"><b>Ready</b><span>{notice}</span><button onClick={() => setNotice(null)} aria-label="Dismiss message">Close</button></div>}
        {setupState && !setupState.setup_complete && page !== "settings" && <FirstRunPanel state={setupState} busy={setupBusy} onRetry={() => { void refreshSetup(); void refreshAIStatus(); }} onSettings={() => setPage("settings")} onDeterministic={() => void chooseDeterministic()} />}

        {page === "templates" && <section><div className="section-intro"><p>Start with a reliable, editable recipe. Every template still requires plan review before execution.</p></div><TemplateGrid templates={templates} loading={templatesLoading} onSelect={useTemplate} /></section>}

        {page === "history" && <section className="history-list">
          {!history.length && !busy && <div className="empty-state"><b>No workflow history yet</b><p>Completed and dry-run workflows will appear here with their audit logs.</p><button onClick={() => setPage("new")}>Create a workflow</button></div>}
          {busy && <div className="loading-line">Loading workflow history...</div>}
          {history.map((item) => <button className="history-card" key={item.workflow_id} onClick={() => void openHistory(item)}>
            <span className={`history-mark ${item.status}`} /><div><p className="overline">{new Date(item.created_at).toLocaleString()}</p><h3>{item.goal}</h3><p>{item.workspace}</p></div>
            <div className="history-counts"><b>{item.completed}<small>done</small></b><b>{item.failed}<small>failed</small></b><b>{(item.duration_ms / 1000).toFixed(1)}s<small>duration</small></b></div>
            <span className={`undo-badge ${item.undo_status}`}>{item.undo_status.replace(/_/g, " ")}</span>
          </button>)}
        </section>}

        {page === "settings" && <section className="settings-grid">
          <LocalAISettingsPanel onChanged={() => { void refreshAIStatus(); void refreshSetup(); }} onError={(value) => captureError(value)} />
          <div className="content-card"><p className="overline">Safety policy</p><h2>Local by construction</h2><p>Planning and document text go only to the configured Ollama endpoint. Absolute step paths, traversal, arbitrary commands, permanent deletion, and automatic conflict overwrites are blocked.</p>{setupState && !setupState.setup_complete && <button className="secondary" disabled={setupBusy || !setupState.planner_model_configured || !setupState.summarizer_model_configured} onClick={() => void finishLocalSetup()}>Save and finish setup</button>}</div>
        </section>}

        {page === "new" && <>
          {!plan && <section className="composer content-card">
            <div className="composer-heading"><div><p className="overline">Describe the outcome</p><h2>What should the agent handle?</h2></div>{selectedTemplate && <button className="template-chip" onClick={() => setPage("templates")}>{selectedTemplate.name} · change</button>}</div>
            <label htmlFor="workspace">Workspace directory</label><div className="input-shell"><span aria-hidden="true">/</span><input id="workspace" value={workspace} onChange={(event) => setWorkspace(event.target.value)} placeholder="/absolute/path/to/workspace" /></div><p className="field-help">Every planned path must stay inside this folder.</p>
            <label htmlFor="instruction">Workflow instruction</label><textarea id="instruction" value={instruction} onChange={(event) => setInstruction(event.target.value)} rows={6} />
            <div className="sample-prompts" aria-label="Sample prompts">{samples.map((sample) => <button key={sample} onClick={() => setInstruction(sample)}>{sample}</button>)}</div>
            <LocalAIStatus status={aiStatus} loading={aiStatusLoading} onRefresh={() => void refreshAIStatus()} />
            <div className="execution-choice"><label className="toggle"><input type="checkbox" checked={dryRun} onChange={(event) => setDryRun(event.target.checked)} /><span /><b>Dry run first</b></label><p>{dryRun ? "Preview only. The workflow will not modify files." : "Execution mode. Confirmed steps can move or create files."}</p></div>
            <button className="primary large" disabled={busy || !workspace.trim() || !instruction.trim()} onClick={() => void handlePlan()}>{busy ? "Building safe plan..." : "Generate plan"}</button>
          </section>}

          {plan && <div className="workflow-layout"><section className="content-card plan-panel">
            <div className="plan-header"><div><p className="overline">Validated plan · revision {plan.revision} · {plan.steps.length} steps</p><h2>{plan.goal}</h2><p>{plan.summary || "This workflow uses registered local tools only. No files are permanently deleted."}</p></div><button className="ghost" onClick={() => { setPlan(null); setDetail(null); setApproved(false); setApprovalToken(null); }}>Edit instruction</button></div>
            <div className="state-safety-note"><b>File-state safety attached</b><span>Sources and destinations will be checked again immediately before each operation. Changed files are blocked.</span><button className="ghost" onClick={() => void handleRefreshState()} disabled={busy || running}>Refresh Plan State</button></div>
            <PlannerSummary source={plan.planning_source as PlanningSource} model={plannerModel} metadata={plannerMetadata} warnings={plan.warnings} unsupported={plan.unsupported_portions} changes={changes} />
            <div className="plan-steps">{plan.steps.map((step, index) => <article className={`plan-step ${timelineSteps.find((item) => item.step_id === step.id)?.status ?? "pending"}`} key={step.id}>
              <span className="step-number">{String(index + 1).padStart(2, "0")}</span><div className="step-copy"><div><h3>{step.description}</h3><span className={`risk ${step.risk_level ?? riskFor(step.tool, step.destructive)}`}>{step.risk_level ?? riskFor(step.tool, step.destructive)} risk</span></div><code>{step.tool}</code><dl>{Object.entries(step.arguments).slice(0, 3).map(([key, value]) => <React.Fragment key={key}><dt>{key}</dt><dd>{Array.isArray(value) ? value.join(", ") : String(value)}</dd></React.Fragment>)}</dl>{step.dependencies?.length > 0 && <p className="dependency-note">After: {step.dependencies.join(", ")}</p>}{step.requires_confirmation && <p className="confirmation-note">Confirmation required before this step changes files.</p>}</div>
              <PlanSafetyDetails preconditions={step.preconditions ?? []} />
              {!running && !report && removableTools.has(step.tool) && <button className="remove-step" aria-label={`Remove ${step.description}`} onClick={() => void handleRefine(`Remove step ${step.id}`)}>Remove</button>}
            </article>)}</div>
            {!detail && <PlanRefinementPanel busy={refining} onSubmit={(value) => void handleRefine(value)} />}
            {!detail && <div className="approval-bar"><div><b>{dryRun ? "Preview changes safely" : approved ? "Plan approved" : changes ? "Revised plan needs approval" : "Ready for approval"}</b><p>{dryRun ? "No filesystem changes will be made." : approved ? "The backend-approved plan revision can now execute." : `${plan.steps.filter((step) => step.requires_confirmation).length} steps require confirmation. Any refinement or state refresh resets approval.`}</p></div><div className="actions"><button className="ghost" onClick={resetWorkflow}>Cancel</button>{!dryRun && !approved && <button className="secondary" disabled={busy || refining} onClick={() => void handleApprove()}>{changes ? "Approve revised plan" : "Approve plan"}</button>}<button className="primary" disabled={busy || refining || (!dryRun && !approved)} onClick={() => void handleExecute()}>{busy ? "Executing..." : dryRun ? "Run dry preview" : "Execute approved plan"}</button></div></div>}
          </section>

          {(running || detail) && <aside className="content-card details-panel"><div className="details-heading"><div><p className="overline">{running ? "Live execution" : "Execution complete"}</p><h2>{running ? "Agent at work" : report?.dry_run ? "Dry run report" : "Workflow report"}</h2></div><span className={running ? "spinner" : report?.failed ? "result-icon warning" : "result-icon success"}>{running ? "" : report?.failed ? "!" : "OK"}</span></div>
            <ExecutionTimeline plan={plan} steps={timelineSteps} running={running} />
            {report && <><div className="report-metrics"><b>{report.completed}<small>completed</small></b><b>{report.failed}<small>failed</small></b><b>{report.conflicts}<small>conflicts</small></b><b>{report.skipped}<small>skipped</small></b><b>{report.metrics.files_moved}<small>files moved</small></b><b>{report.metrics.duplicates_moved}<small>duplicates</small></b><b>{formatBytes(report.metrics.bytes_moved + report.metrics.bytes_archived)}<small>processed</small></b></div>
              {report.conflicts > 0 && <PreconditionConflictPanel steps={report.steps} busy={busy} onRefresh={() => void handleRefreshState()} />}
              {report.metrics.generated_outputs.length > 0 && <div className="outputs"><p className="overline">Generated outputs</p>{report.metrics.generated_outputs.map((output) => <code key={output}>{output}</code>)}</div>}
              {report.metrics.summary_modes?.length > 0 && <div className="outputs"><p className="overline">Document generation</p>{report.metrics.summary_modes.map((mode) => <code key={mode}>Summary: {summaryModeLabel(mode)}</code>)}{report.metrics.extraction_warnings?.map((warning) => <span className="quality-warning" key={warning}>{warning}</span>)}</div>}
              <details className="report-details"><summary>View detailed logs and report</summary><pre>{report.markdown_report}</pre></details>
              <div className="report-actions">{!report.dry_run && detail?.undo_status !== "fully_undone" && <button className="danger-outline" disabled={busy || detail?.undo_status === "unavailable"} onClick={() => void openUndo(report.workflow_id)}>Undo workflow</button>}<button className="secondary" onClick={resetWorkflow}>Run another workflow</button></div>
            </>}
            {!report && detail && detail.status !== "running" && <PartialResults detail={detail} onUndo={() => void openUndo(detail.workflow_id)} />}
          </aside>}
          </div>}
        </>}
      </main>
      {undoPreview && <UndoDialog preview={undoPreview} busy={busy} onCancel={() => setUndoPreview(null)} onConfirm={() => void confirmUndo()} />}
    </div>
  );
}

const rootElement = document.getElementById("root");
if (rootElement) createRoot(rootElement).render(<App />);
