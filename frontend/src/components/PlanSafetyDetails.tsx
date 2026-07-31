import type { PathPrecondition } from "../lib/api";

function formatBytes(bytes: number | null | undefined) {
  if (bytes == null) return "not present";
  if (bytes === 0) return "0 B";
  const units = ["B", "KB", "MB", "GB"];
  const index = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
  return `${(bytes / 1024 ** index).toFixed(index ? 1 : 0)} ${units[index]}`;
}

export function PlanSafetyDetails({ preconditions }: { preconditions: PathPrecondition[] }) {
  if (!preconditions.length) return null;
  return (
    <details className="safety-details">
      <summary>{preconditions.length} safety checks</summary>
      {preconditions.map((item) => (
        <div key={item.id}>
          <code>{item.state.relative_path}</code>
          <span>
            {item.role} · {item.state.entry_type} · {formatBytes(item.state.size_bytes)} · captured{" "}
            {new Date(item.state.captured_at).toLocaleTimeString()}
          </span>
        </div>
      ))}
    </details>
  );
}
