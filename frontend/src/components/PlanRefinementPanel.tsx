import { useState } from "react";

type Props = { busy: boolean; onSubmit: (instruction: string) => void };

export function PlanRefinementPanel({ busy, onSubmit }: Props) {
  const [instruction, setInstruction] = useState("");
  return (
    <section className="refinement-panel">
      <label htmlFor="plan-refinement">Refine this plan</label>
      <p>Describe a change. The revised plan will be validated and will require fresh approval.</p>
      <div>
        <input id="plan-refinement" value={instruction} onChange={(event) => setInstruction(event.target.value)} placeholder="Example: Keep duplicates and save the summary as paper_notes.md" />
        <button className="secondary" disabled={busy || !instruction.trim()} onClick={() => onSubmit(instruction.trim())}>{busy ? "Updating..." : "Update Plan"}</button>
      </div>
    </section>
  );
}
