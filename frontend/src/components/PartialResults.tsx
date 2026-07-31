import type { WorkflowDetail } from "../lib/api";

export function PartialResults({ detail, onUndo }: { detail: WorkflowDetail; onUndo: () => void }) {
  return <div className="partial-results" role="status">
    <b>Partial results preserved</b>
    <p>The workflow ended as {detail.status.replace(/_/g, " ")}. Completed steps and sanitized logs remain available for inspection.</p>
    {detail.undo_status === "available" && <button className="danger-outline" onClick={onUndo}>Undo completed actions</button>}
  </div>;
}
