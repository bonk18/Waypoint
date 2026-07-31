import type { PlanChangeSummary, PlannerMetadata, PlanningSource } from "../lib/api";

type Props = {
  source: PlanningSource;
  model?: string | null;
  metadata?: PlannerMetadata | null;
  warnings?: string[];
  unsupported?: string[];
  changes?: PlanChangeSummary | null;
};

export function PlannerSummary({ source, model, metadata, warnings = [], unsupported = [], changes }: Props) {
  const sourceLabel = source === "ollama"
    ? `Local${model ? `: ${model}` : ""}`
    : source === "deterministic_fallback" || source === "mock"
      ? "Deterministic"
      : "Legacy plan";
  return (
    <section className="planner-summary" aria-label="Planning details">
      <div className="planner-badges">
        <span className={`source-badge ${source}`}>{sourceLabel}</span>
        {metadata && <span className="attempt-badge">{metadata.validation_attempt_count} validation attempt{metadata.validation_attempt_count === 1 ? "" : "s"}</span>}
      </div>
      {warnings.map((warning) => <p className="planner-notice warning" key={warning}>{warning}</p>)}
      {unsupported.map((notice) => <p className="planner-notice unsupported" key={notice}>Unsupported: {notice}</p>)}
      {changes && <div className="change-summary" role="status"><b>Plan updated</b><p>{changes.summary}</p><div>{changes.added_step_ids.length > 0 && <span>Added: {changes.added_step_ids.join(", ")}</span>}{changes.removed_step_ids.length > 0 && <span>Removed: {changes.removed_step_ids.join(", ")}</span>}{changes.modified_step_ids.length > 0 && <span>Modified: {changes.modified_step_ids.join(", ")}</span>}</div></div>}
    </section>
  );
}
