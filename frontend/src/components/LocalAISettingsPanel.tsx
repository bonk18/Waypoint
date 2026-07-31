import { useEffect, useState } from "react";
import {
  getAIModels,
  getAISettings,
  resetAISettings,
  saveAISettings,
  validateAIModel,
  type LocalAISettings,
  type LocalAISettingsResponse,
  type OllamaModel,
} from "../lib/api";

type Props = { onChanged: () => void; onError: (error: unknown) => void };

export function LocalAISettingsPanel({ onChanged, onError }: Props) {
  const [response, setResponse] = useState<LocalAISettingsResponse | null>(null);
  const [models, setModels] = useState<OllamaModel[]>([]);
  const [draft, setDraft] = useState<LocalAISettings | null>(null);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState("");

  async function load() {
    setBusy(true);
    try {
      const settings = await getAISettings();
      setResponse(settings);
      setDraft(settings.settings);
      setModels(settings.status.available ? await getAIModels() : []);
    } catch (error) { onError(error); }
    finally { setBusy(false); }
  }

  useEffect(() => { void load(); }, []);
  if (!draft) return <div className="content-card loading-line">Loading local AI settings...</div>;

  async function save() {
    setBusy(true); setNotice("");
    try {
      const next = await saveAISettings(draft!);
      setResponse(next); setDraft(next.settings); setNotice("Local AI settings saved.");
      onChanged();
    } catch (error) { onError(error); }
    finally { setBusy(false); }
  }

  async function reset() {
    setBusy(true); setNotice("");
    try {
      const next = await resetAISettings();
      setResponse(next); setDraft(next.settings); setNotice("Environment defaults restored.");
      onChanged();
    } catch (error) { onError(error); }
    finally { setBusy(false); }
  }

  async function probe(capability: "planner" | "summarizer") {
    const model = capability === "planner" ? draft?.planner_model : draft?.summarizer_model;
    if (!model) return;
    setBusy(true); setNotice("");
    try {
      const result = await validateAIModel(model, capability);
      setNotice(`${capability === "planner" ? "Planner" : "Summarizer"} probe ${result.json_capability ? "passed" : "needs review"} in ${result.duration_ms} ms.`);
    } catch (error) { onError(error); }
    finally { setBusy(false); }
  }

  return <section className="content-card ai-settings" aria-label="Local AI settings">
    <div className="settings-title"><div><p className="overline">Local AI</p><h2>Ollama configuration</h2></div><span className={response?.status.available ? "status-pill ready" : "status-pill"}>{response?.status.available ? `Connected · ${response.status.server_version ?? "version unknown"}` : "Unavailable"}</span></div>
    <label className="toggle-row"><input type="checkbox" checked={draft.ollama_enabled} onChange={(event) => setDraft({ ...draft, ollama_enabled: event.target.checked })} /><span>Enable Ollama</span></label>
    <label>Ollama base URL<input value={draft.base_url} onChange={(event) => setDraft({ ...draft, base_url: event.target.value })} /></label>
    <div className="settings-models">
      <label>Planner model<select value={draft.planner_model ?? ""} onChange={(event) => setDraft({ ...draft, planner_model: event.target.value || null })}><option value="">Stable automatic selection</option>{models.map((model) => <option key={model.name} value={model.name}>{model.name}</option>)}</select><button className="ghost" disabled={busy || !draft.planner_model} onClick={() => void probe("planner")}>Test planner</button></label>
      <label>Summarizer model<select value={draft.summarizer_model ?? ""} onChange={(event) => setDraft({ ...draft, summarizer_model: event.target.value || null })}><option value="">Use planner / stable selection</option>{models.map((model) => <option key={model.name} value={model.name}>{model.name}</option>)}</select><button className="ghost" disabled={busy || !draft.summarizer_model} onClick={() => void probe("summarizer")}>Test summarizer</button></label>
    </div>
    <label className="toggle-row"><input type="checkbox" checked={draft.deterministic_fallback_enabled} onChange={(event) => setDraft({ ...draft, deterministic_fallback_enabled: event.target.checked })} /><span>Use deterministic fallback when local AI is unavailable</span></label>
    <p className="field-help">Models are never downloaded automatically. No API key or cloud provider is used.</p>
    {notice && <p className="settings-notice" role="status">{notice}</p>}
    <div className="actions"><button className="ghost" disabled={busy} onClick={() => void load()}>Refresh</button><button className="ghost" disabled={busy} onClick={() => void reset()}>Reset</button><button className="primary" disabled={busy} onClick={() => void save()}>{busy ? "Working..." : "Save settings"}</button></div>
  </section>;
}
