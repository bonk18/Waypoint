import type { StepExecution, WorkflowPlan } from "../lib/api";
import { summaryModeLabel } from "../lib/api";

type Props = { plan: WorkflowPlan; steps: StepExecution[]; running: boolean };

export function ExecutionTimeline({ plan, steps, running }: Props) {
  const byId = new Map(steps.map((step) => [step.step_id, step]));
  const completedCount = steps.length;
  return (
    <div className="timeline" aria-label="Execution timeline">
      {plan.steps.map((planned, index) => {
        const actual = byId.get(planned.id);
        const status = actual?.status ?? (running && index === completedCount ? "running" : "pending");
        return (
          <article className={`timeline-item ${status}`} key={planned.id}>
            <span className="timeline-dot" aria-label={status}>{status === "completed" ? "OK" : status === "failed" || status === "conflict" ? "!" : status === "skipped" ? "--" : index + 1}</span>
            <div>
              <div className="timeline-heading"><strong>{planned.description}</strong><span className="status-label">{status}</span></div>
              {actual ? <p>{actual.result.message}</p> : <p>{status === "running" ? "The tool is running now." : "Waiting for earlier steps."}</p>}
              {actual && <small>{new Date(actual.started_at).toLocaleTimeString()} · {actual.duration_ms} ms</small>}
              {actual?.result.error && <details><summary>Error details</summary><p>{actual.result.error}</p></details>}
              {actual?.result.error_code && <small className="error-code">{actual.result.error_code}</small>}
              {status === "conflict" && typeof actual?.result.data?.conflict === "object" && <span className="quality-warning">No mutation occurred. Refresh Plan State before retrying.</span>}
              {typeof actual?.result.data?.summary_metadata === "object" && actual.result.data.summary_metadata !== null && <span className="summary-badge">Summary: {summaryModeLabel((actual.result.data.summary_metadata as Record<string, unknown>).mode)}{(actual.result.data.summary_metadata as Record<string, unknown>).model ? ` · ${(actual.result.data.summary_metadata as Record<string, unknown>).model}` : ""}{Number((actual.result.data.summary_metadata as Record<string, unknown>).chunk_count) > 1 ? ` · ${(actual.result.data.summary_metadata as Record<string, unknown>).chunk_count} chunks` : ""}</span>}
              {typeof actual?.result.data?.summary === "string" && <details className="summary-preview"><summary>Preview generated summary</summary><pre>{actual.result.data.summary.slice(0, 4000)}</pre></details>}
              {typeof actual?.result.data?.extraction === "object" && actual.result.data.extraction !== null && (actual.result.data.extraction as Record<string, unknown>).quality_classification !== "good" && <span className="quality-warning">Extraction quality: {String((actual.result.data.extraction as Record<string, unknown>).quality_classification)}</span>}
            </div>
          </article>
        );
      })}
    </div>
  );
}
