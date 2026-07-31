import type { FirstRunState } from "../lib/api";

type Props = {
  state: FirstRunState;
  busy: boolean;
  onRetry: () => void;
  onSettings: () => void;
  onDeterministic: () => void;
};

export function FirstRunPanel({ state, busy, onRetry, onSettings, onDeterministic }: Props) {
  const noModels = state.ollama_reachable && state.installed_model_count === 0;
  return <div className="setup-panel content-card" role="dialog" aria-labelledby="setup-title">
    <p className="overline">First run</p>
    <h2 id="setup-title">{!state.ollama_reachable ? "Connect local AI or continue offline" : noModels ? "Choose a local model" : "Finish local AI setup"}</h2>
    <p>{!state.ollama_reachable ? "Ollama is not currently reachable. Start it locally, then retry." : noModels ? "Ollama is reachable, but no installed models were detected." : "Select and validate planner and summarizer models in Local AI settings."}</p>
    {noModels && <code>ollama pull &lt;model-name&gt;</code>}
    <p className="field-help">This application never runs installation commands or downloads models automatically.</p>
    <div className="actions"><button className="ghost" disabled={busy} onClick={onRetry}>Retry</button><button className="secondary" disabled={busy} onClick={onSettings}>Open settings</button><button className="primary" disabled={busy} onClick={onDeterministic}>Continue deterministic-only</button></div>
  </div>;
}
