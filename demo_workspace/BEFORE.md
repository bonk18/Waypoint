# Demo Workspace Before State

This workspace contains only deterministic synthetic data.

## Initial Structure

- `.desktop_agent_demo_workspace`
- `README_draft.md`
- `Trash/`
- `Trash/preexisting_trash.txt`
- `__pycache__/`
- `__pycache__/cache.pyc`
- `archives/`
- `archives/old_export.zip`
- `build/`
- `build/app.bundle.js`
- `dist/`
- `dist/index.html`
- `duplicates/`
- `duplicates/invoice_july_copy.pdf`
- `images/`
- `images/chart.png`
- `images/diagram.svg`
- `images/photo.gif`
- `invoice_july.pdf`
- `invoices/`
- `invoices/invoice_august.txt`
- `malformed_synthetic.pdf`
- `metrics.csv`
- `nested/`
- `nested/images/`
- `nested/images/chart_copy.png`
- `nested/reference/`
- `nested/reference/reference.json`
- `notes.txt`
- `notes_copy.txt`
- `paper_alpha.pdf`
- `paper_largest.pdf`
- `project_data.json`
- `temp/`
- `temp/session.tmp`
- `untouched/`
- `untouched/keep_me.txt`
- `untouched/statement_maybe.txt`

## Known Duplicates

- **notes**: `notes.txt`, `notes_copy.txt`
- **invoice-july**: `invoice_july.pdf`, `duplicates/invoice_july_copy.pdf`
- **chart-image**: `images/chart.png`, `nested/images/chart_copy.png`

## Expected Invoices

- `invoice_july.pdf`
- `duplicates/invoice_july_copy.pdf`
- `invoices/invoice_august.txt`
- `untouched/statement_maybe.txt` is intentionally uncertain and must remain untouched.

## Expected Research PDFs

- `paper_alpha.pdf`
- `paper_largest.pdf` is deterministically the largest valid PDF.
- `malformed_synthetic.pdf` is intentionally unreadable.

## Untouched Content

Build artifacts, temporary files, nested reference data, pre-existing Trash, and files under `untouched/` should remain unchanged unless a scenario explicitly says otherwise.

## Suggested Instructions

1. Organize this folder by file type, move duplicate files into Trash, and generate a completion report.
2. Organize PDF research papers, identify the largest PDF, summarize it into summary.md, and create a report.
3. Find likely invoice documents, move them into an Invoices folder, and generate a report.
4. Create a ZIP archive while excluding temporary files, build artifacts, and Trash.
