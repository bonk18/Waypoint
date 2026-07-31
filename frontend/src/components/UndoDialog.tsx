import type { UndoPreview } from "../lib/api";

type Props = { preview: UndoPreview; busy: boolean; onCancel: () => void; onConfirm: () => void };

export function UndoDialog({ preview, busy, onCancel, onConfirm }: Props) {
  return (
    <div className="dialog-backdrop" role="presentation">
      <section className="dialog" role="dialog" aria-modal="true" aria-labelledby="undo-title">
        <p className="overline">Safe reversal</p>
        <h2 id="undo-title">Undo this workflow?</h2>
        <p>{preview.available} actions can be reversed. {preview.conflicts} conflicts will be skipped, and no existing file will be overwritten.</p>
        <div className="undo-list">
          {preview.actions.map((action) => <div className={`undo-row ${action.preview_status}`} key={action.id}><span>{action.preview_status}</span><p>{action.preview_message}</p></div>)}
        </div>
        <div className="actions end">
          <button className="ghost" onClick={onCancel} disabled={busy}>Cancel</button>
          <button className="danger" onClick={onConfirm} disabled={busy || preview.available === 0}>{busy ? "Undoing..." : `Undo ${preview.available} actions`}</button>
        </div>
      </section>
    </div>
  );
}
