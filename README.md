# Waypoint

Waypoint is a local-first autonomous file-workflow agent. It converts an instruction into a typed plan, captures the expected filesystem state, requires explicit approval, executes only registered Python tools inside one workspace, records an audit trail, and supports hash-verified undo.

**Release status:** `0.1.0-alpha.1`, Linux-first source release candidate. No open-source license has been selected yet; public open-source publication is blocked until the owner adds one.

## Core Capabilities

- Local Ollama planning and pre-execution plan refinement.
- Deterministic planning and summarization without Ollama.
- File organization, safe move/copy/rename, duplicate handling, ZIP archives, text/CSV/JSON/Markdown I/O, PDF text extraction, summaries, and completion reports.
- Dry-run preview, readable plan cards, explicit approval, polling progress, history, metrics, partial results, and reverse-order undo.
- Separate local planner and summarizer model settings plus non-blocking first-run setup.

## Safety Model

Waypoint does not execute model-generated code. The model can only propose registered tools with typed arguments. The backend validates the semantic plan, captures trusted path type/size/SHA-256 state, assigns a revision and integrity hash, persists an unapproved snapshot, and requires approval of that exact revision.

Every affected source and destination is revalidated immediately before its operation. Changed, missing, substituted, newly occupied, traversing, absolute, or escaping-symlink paths become conflicts and are not mutated. Files are never permanently deleted in v0.1; cleanup moves files into workspace `Trash`. Undo verifies post-operation hashes and refuses to overwrite newer user data.

These controls reduce but cannot eliminate the small operating-system time-of-check/time-of-use interval. A malicious process with the same OS permissions is outside the v0.1 threat model.

## Local AI and Privacy

Ollama is the only AI provider. No API key, cloud SDK, telemetry, or cloud-provider path is included.

Planning and refinement send bounded instructions, workspace-relative entry metadata, semantic steps, and compact tool schemas to the configured Ollama endpoint. They exclude file contents, absolute host paths, precondition hashes, inode/device values, workspace identity, approval tokens, integrity hashes, execution results, and undo records.

Summarization sends bounded extracted text, not binary PDF data. `OLLAMA_BASE_URL` defaults to `http://127.0.0.1:11434`; non-local URLs require explicit `OLLAMA_ALLOW_REMOTE=true`, which changes the privacy boundary. Models are never downloaded or started automatically.

## v0.1 Limitations

- Linux is the primary tested platform.
- OCR is not included; image-only PDFs are reported as requiring OCR.
- Progress uses polling rather than server-sent events.
- Execution is in-process and unfinished workflows are marked interrupted after restart; automatic resume is not supported.
- No model auto-download, desktop packaging, browser automation, scheduling, plugins, or cloud providers.
- Local model quality, context capacity, latency, and memory use vary by model, quantization, and hardware.
- Live Ollama compatibility was not verified in the release environment because no server was reachable.

## Requirements

- Python `3.11` or `3.12`
- Node.js `20` or newer
- npm with the committed lock file
- Ollama only when local AI planning, non-deterministic refinement, or local model summaries are desired

## Quick Start

```bash
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[dev]"
python -m pip check
cp .env.example .env
```

Install frontend dependencies once:

```bash
cd frontend
npm ci
cd ..
```

Start the web application:

```bash
python launcher.py
```

The launcher checks prerequisites, starts the FastAPI backend, starts the Vite frontend, opens `http://localhost:5173`, and keeps both processes supervised. Press `Ctrl+C` in the launcher terminal to stop frontend and backend cleanly. API documentation is available while the backend is running at `http://127.0.0.1:8000/docs`.

For Conda:

```bash
conda env create -f environment.yml
conda activate desktop-workflow-agent
```

## Ollama Setup

Install and start Ollama using its official documentation. Waypoint does not run installation commands.

```bash
ollama list
```

Set exact installed model names in `.env` or select them in Settings:

```env
OLLAMA_PLANNER_MODEL=<installed-model-name>
OLLAMA_SUMMARIZER_MODEL=<installed-model-name>
```

The first-run panel can validate installed models or continue in deterministic-only mode. A summarizer model defaults to the installed planner model when possible. A harmless live check is available:

```bash
python scripts/test_ollama_planner.py demo_workspace --model <installed-model-name>
python scripts/test_ollama_v01.py --planner-model <name> --summarizer-model <name>
python scripts/evaluate_ollama_models.py demo_workspace --model <name>
```

These scripts do not approve plans, execute tools, pull models, or process private documents.

## Deterministic-Only Mode

Ollama is optional when deterministic behavior is sufficient. Choose **Continue deterministic-only** during first run or set:

```env
OLLAMA_ENABLED=false
DETERMINISTIC_FALLBACK_ENABLED=true
```

Supported deterministic instructions include organizing by extension, moving duplicates to Trash, summarizing the largest PDF with an extractive fallback, creating standard archives, and generating reports.

## Demo Workspace

Create the small synthetic workspace:

```bash
python scripts/create_demo_workspace.py
python scripts/verify_demo_workspace.py --mode fresh
```

It contains deterministic synthetic research PDFs, invoice-like files, images, text/Markdown/CSV/JSON data, exact duplicate groups, a ZIP archive, build/temp directories, nested files, untouched controls, and a machine-readable SHA-256 manifest.

Run all deterministic scenarios through dry-run, execution, undo, and restoration verification:

```bash
python scripts/run_full_demo.py --scenario all
python scripts/verify_demo_workspace.py --mode post-undo
```

Run the adversarial safety and failure demonstrations:

```bash
python scripts/run_precondition_safety_demo.py
python scripts/run_failure_scenarios.py
```

Reset is intentionally guarded:

```bash
python scripts/reset_demo_workspace.py
```

It only removes a generated directory named `demo_workspace` that contains the expected marker.

## Example Workflows

```text
Organize this folder by file type, move duplicate files into Trash, and generate a completion report.
```

```text
Organize PDF research papers, identify the largest PDF, summarize it into summary.md, and create a report.
```

```text
Find likely invoice documents, move confident matches into an Invoices folder, and report uncertain files.
```

## Testing

Backend:

```bash
python -m pip install -e ".[dev]"
python -m pip check
python -m compileall -q backend scripts
python -m pytest
```

Frontend:

```bash
cd frontend
npm ci
npm audit --audit-level=high
npm test
npm run build
```

CI runs Python 3.11 and 3.12 tests, API-boundary coverage, frontend tests/build, migrations, deterministic scenarios, undo, failure scenarios, and precondition safety without Ollama, a GPU, or API key.

## Advanced Manual Startup

The launcher is only a convenience wrapper for the existing web app. To run the services manually, start the backend on loopback:

```bash
PYTHONPATH=backend uvicorn app.main:app --host 127.0.0.1 --port 8000
```

In another terminal:

```bash
cd frontend
npm run dev -- --port 5173
```

Open `http://localhost:5173`.

## Docker

Docker is optional. The image is backend-only, uses Python 3.12, runs as a non-root user, stores SQLite data under `/data`, and starts in deterministic mode. Ollama remains an external service.

```bash
docker build -t waypoint:0.1.0-alpha.1 .
docker run --rm waypoint:0.1.0-alpha.1 python -c "from app.main import app; print(app.version)"
docker compose up --build backend
```

Compose uses named volumes for the generated demo workspace and SQLite data so the non-root container can write safely. It does not bundle or download a model.

## Architecture

```text
backend/app/api/        FastAPI routes and structured errors
backend/app/core/       configuration and workspace guard
backend/app/models/     typed workflow/provider/error schemas
backend/app/providers/  local provider protocol and Ollama transport
backend/app/services/   planning, refinement, preconditions, execution, DB, documents, undo
backend/app/tools/      deterministic typed tool registry
frontend/src/           React dashboard and API client
scripts/                synthetic demos, safety checks, and local model evaluation
docs/                   architecture, local AI, release, and security details
```

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) and [docs/LOCAL_AI.md](docs/LOCAL_AI.md).

## Troubleshooting

- **Backend unavailable:** confirm `uvicorn` is running on `127.0.0.1:8000` and `VITE_API_BASE` was not changed.
- **Ollama unavailable:** start Ollama, check `ollama list`, then refresh Local AI status. Deterministic mode remains usable.
- **Model not found:** use the exact installed model name. Waypoint never pulls it automatically.
- **Context or memory error:** simplify the instruction, lower document limits, or choose a smaller installed model.
- **PDF not summarized:** scanned/image-only PDFs require OCR, which v0.1 does not provide.
- **Plan conflict:** a source or destination changed after approval. Refresh plan state, review the new revision, and approve again.
- **Interrupted workflow:** inspect history and logs. Automatic replay is intentionally disabled; completed reversible actions may still be undone.

Configuration defaults and limits are documented inline in [.env.example](.env.example).

## Security

Read [SECURITY.md](SECURITY.md) before exposing the service beyond loopback. Do not commit `.env`, databases, logs, model files, private documents, or user workspaces.

## Development Status and Roadmap

`0.1.0-alpha.1` is feature-frozen pending owner license selection, hosted CI, and live Ollama validation. Future work may include measured model compatibility, Linux packaging, and OCR only after the current safety and migration contracts stabilize.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Public contributions should not be accepted until the owner selects a license and contribution terms.

## License

No license has been selected. All rights remain with the repository owner by default. Add an owner-approved license before describing this repository as open source or publishing a public v0.1 release.
