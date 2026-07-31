import type { StepExecution } from "../lib/api";

export function PreconditionConflictPanel({
  steps,
  busy,
  onRefresh,
}: {
  steps: StepExecution[];
  busy: boolean;
  onRefresh: () => void;
}) {
  const paths = Array.from(new Set(steps.flatMap((step) => {
    if (step.status !== "conflict") return [];
    const conflict = step.result.data.conflict;
    if (!conflict || typeof conflict !== "object") return [];
    const relativePath = (conflict as Record<string, unknown>).relative_path;
    return typeof relativePath === "string" ? [relativePath] : [];
  })));
  if (!steps.some((step) => step.status === "conflict")) return null;
  return (
    <div className="conflict-panel" role="alert">
      <b>Changed files were blocked</b>
      <p>No mutation occurred for conflicted paths. Refreshing file state creates a new revision and invalidates approval.</p>
      {paths.length > 0 && <div className="conflict-paths">{paths.map((path) => <code key={path}>{path}</code>)}</div>}
      <button className="secondary" onClick={onRefresh} disabled={busy}>Refresh Plan State</button>
    </div>
  );
}
