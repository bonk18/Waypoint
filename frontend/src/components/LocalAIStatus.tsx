import type { AIStatus } from "../lib/api";

type Props = {
  status: AIStatus | null;
  loading: boolean;
  onRefresh: () => void;
};

export function LocalAIStatus({ status, loading, onRefresh }: Props) {
  const ready = Boolean(status?.available && status.selected_model);
  const message = loading
    ? "Checking local Ollama availability..."
    : ready
      ? `Ollama ready · ${status?.selected_model}`
      : status?.user_message ?? "Local AI status is unavailable.";
  return (
    <div className="planner-choice" aria-live="polite">
      <div className="local-ai-heading">
        <label>Local planner</label>
        <button className="ghost" onClick={onRefresh} disabled={loading}>
          {loading ? "Checking..." : "Refresh status"}
        </button>
      </div>
      <p className={ready ? "local-ai-ready" : "local-ai-unavailable"}>{message}</p>
      {ready && <p>Summaries: {status?.selected_summarizer_model ?? "deterministic fallback"}{status?.summarizer_validation_status === "valid" ? " · validated" : ""}</p>}
      {status && !ready && status.deterministic_fallback_enabled && (
        <p>Deterministic fallback is enabled; no cloud request will be made.</p>
      )}
      {status?.available && status.installed_model_count === 0 && (
        <p>No local models are installed. Configure an installed planner model before using AI planning.</p>
      )}
    </div>
  );
}
