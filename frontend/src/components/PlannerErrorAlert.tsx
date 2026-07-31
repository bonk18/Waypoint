import type { StructuredError } from "../lib/api";

type Props = {
  message?: string;
  error?: StructuredError;
  onDismiss?: () => void;
  onRetry?: () => void;
};

export function PlannerErrorAlert({ message, error, onDismiss, onRetry }: Props) {
  const title = error?.category === "planner" ? "Planning could not be completed" : "The workflow needs attention";
  const display = error?.user_message ?? message ?? "The request could not be completed.";
  return <div className="alert error structured-error" role="alert">
    <div><b>{title}</b><span>{display}</span>
      {error && <small>{error.recoverable ? "Your completed work is preserved. Review the details before retrying." : "This action cannot be retried automatically."}</small>}
      {error?.correlation_id && error.correlation_id !== "unavailable" && <small>Reference: {error.correlation_id}</small>}
    </div>
    <div className="error-actions">{error?.retryable && onRetry && <button onClick={onRetry}>Retry safely</button>}{onDismiss && <button onClick={onDismiss} aria-label="Dismiss error">Close</button>}</div>
  </div>;
}
