# Development Log

Sections describing OpenAI are retained as historical development records only. v0.1 has no active cloud-provider runtime path or cloud SDK dependency.

- Created a backend-first architecture so safety, validation, and deterministic execution work before model planning.
- Used Pydantic workflow schemas as the contract between mock planner, OpenAI planner, validator, executor, and frontend.
- Restricted all file operations through a `Workspace` guard instead of passing raw filesystem paths into tools.
- Kept the first demo workflow narrow: sort by extension, move duplicates to `Trash`, summarize the largest PDF, and generate a report.
- Codex accelerated the work by generating the project scaffold, tests, API surface, and documentation in one pass while preserving the safety constraints.

## Templates, History, and Undo Iteration

- Reworked the frontend into a responsive desktop dashboard with navigation, accessible creation, template cards, plan risk cards, persisted timelines, metrics, history detail, and explicit undo preview.
- Added five static versioned templates with deterministic workspace-specific plans. Templates still use the normal validation and approval flow.
- Extended SQLite through additive startup migrations; existing workflow tables are not dropped.
- Made mutating tools return paths, byte counts, outputs, and workflow-created folders. Generated output names are collision-safe.
- Implemented reverse-order, hash-verified undo from recorded tool outcomes. Modified files, occupied restore destinations, traversal, non-empty folders, and repeated actions fail closed.
- Codex accelerated the cross-layer work by keeping Pydantic, SQLite, executor, API, React, and test contracts aligned while exercising deterministic and conflict paths.

## Structured Planner and Refinement Iteration

- Audited the installed OpenAI Python SDK (`2.46.0`) and current official Structured Outputs guidance before changing the provider interface.
- Replaced unstructured `responses.create` text parsing with `AsyncOpenAI.responses.parse(..., text_format=ProviderPlannerDraft)` and explicit refusal/empty-output handling.
- Added a strict provider schema with 17 typed tool variants. A local SDK schema check confirmed nested `anyOf`, strict mode, and zero `additionalProperties: true` objects.
- Added one bounded repair attempt for schema and safety errors plus sanitized missing-key, authentication, rate-limit, timeout, network, refusal, and SDK incompatibility categories.
- Added explicit unsupported-request gating and opt-in-only deterministic fallback. Provider failures never produce executable partial plans.
- Added a dedicated refinement service with deterministic shortcuts, GPT replacement-plan refinement, semantic change summaries, and mandatory approval reset.
- Updated the dashboard with planner selection, source/model badges, warnings, unsupported notices, refinement controls, change summaries, and separate approval/execution actions.
- Historical cloud-planner validation used a manual integration script; that script and runtime path were retired by the v0.1 local-planning pass.

## Reproducible Demo and Runtime Compatibility

- Added a deterministic synthetic judge workspace with extractable research PDFs, invoice fixtures, stable duplicate groups, images, archives, temporary/build paths, untouched controls, and a hash manifest.
- Added guarded reset and three-mode verification. Existing directories without the exact generated-workspace marker are never removed, and post-undo verification distinguishes expected `Trash/Undo` artifacts from incomplete restoration.
- Added Clean Downloads, Research Paper Organizer, and Invoice Organizer scenario assertions to a full dry-run, execute, undo, and hash-restoration runner.
- Changed root extension sorting to preserve hidden metadata files, matching normal desktop organizer behavior and keeping verification state available.
- Corrected the declared runtime range to Python 3.11–3.12, added a Python 3.12 Conda definition, aligned Docker with 3.12, and added a GitHub Actions 3.11/3.12 matrix.
- Codex accelerated this pass by generating deterministic binary fixtures without a new dependency and wiring one verification contract through CLI demos, pytest, Docker, and CI.

Validation recorded on 2026-07-21:

- Python 3.11.15 isolated venv, installed with `pip install -e ".[dev]"`: 54 backend tests passed; workspace generation, all deterministic scenarios, undo restoration, and backend startup import passed.
- Python 3.12.13 isolated Conda prefix, installed with `pip install -e ".[dev]"`: 54 backend tests passed; workspace generation, all deterministic scenarios, undo restoration, and Uvicorn startup passed.
- Frontend: 6 Vitest tests passed and the Vite production build completed.
- Determinism: two generated manifests compared byte-for-byte equal.
- Docker: configuration inspected and corrected, but no build was run because the host has no Docker CLI.

## Failure Handling and Document Summarization

- Added one structured error contract across request validation, workspace safety, planning, execution, persistence, undo, and unexpected API failures. Correlation IDs connect generic client messages to internal traceback logs.
- Replaced workflow `INSERT OR REPLACE` behavior with additive execution idempotency keys and atomic undo claims. SQLite lock retries are bounded and restricted to database writes.
- Added startup recovery that marks stale running workflows interrupted without replay, while preserving completed logs and undo records.
- Made execution dependency-aware and terminal-state safe. Reversible actions are recorded after each completed step, partial metrics/reports survive normal tool failures, and persistence interruption cancels unstarted work.
- Replaced permissive PDF byte decoding with bounded `pypdf` extraction, encrypted/corrupt/image-only handling, quality scoring, OCR-required signaling, normalization, and configurable size/page/chunk limits.
- Added GPT-5.6 structured chunk summarization through `OpenAI.responses.parse`, bounded timeout/connection retries, a grounded combine pass, explicit metadata, and an honest deterministic fallback.
- Added atomic, no-overwrite publication for summaries and archives and exclusive creation for copies. Failed writes leave no undo record.
- Expanded failure and document tests with provider mocks; automated tests do not consume API credits.

Validation recorded for this pass:

- Python 3.11.15 and Python 3.12.13: 71 backend tests passed on each interpreter.
- Frontend: 11 Vitest tests passed and the production Vite build completed.
- Failure scenarios: missing key, corrupt PDF, provider timeout fallback, partial failure with undo, and restart recovery all passed.
- Deterministic Clean Downloads, Research Paper Organizer, and Invoice Organizer workflows passed; reverse-order undo restored every original non-Trash path and SHA-256 hash.
- Historical note: live cloud summarization was not run during that earlier development pass.

## Expected-State Execution Safety

- Added backend-only plan enrichment with typed source, destination, directory, input, and placeholder states captured via `lstat` and streaming SHA-256.
- Added centralized registry precondition kinds for all filesystem tools, including batch sort, duplicate cleanup, archive inputs, summaries, and generated outputs.
- Bound approvals to persisted, canonical plan snapshots containing workspace identity, revision, arguments, and expected state. Refinement and refresh supersede older revisions and clear approval.
- Added immediate per-step verification with stable conflict codes, dependency-safe partial completion, conflict metrics/reporting, and no undo records for blocked mutations.
- Replaced overwrite-capable move/rename/sort paths with exclusive no-clobber primitives, verified copies after streaming, rechecked archive inputs before publication, and protected report placeholder finalization by hash.
- Added minimal frontend safety details, affected-path conflict reporting, and explicit state refresh that clears approval and its token.
- Added real-filesystem adversarial tests and a generated-workspace safety demo covering changed files, type and symlink substitution, destination races, duplicate drift, placeholder ownership, refresh/reapproval, and partial undo.

Validation recorded on 2026-07-23:

- Python 3.11.15 and Python 3.12.13: 97 backend tests passed on each interpreter.
- Frontend: 16 Vitest tests passed and the Vite production build completed.
- Deterministic workflow: 4 completed, 0 skipped, 0 failed, 0 conflicts.
- Undo demo: 18 completed, 0 skipped, 0 failed; original non-Trash files restored.
- Full Clean Downloads, Research Paper Organizer, and Invoice Organizer demo: all dry runs, executions, post-execution assertions, undo actions, and restoration checks passed.
- Precondition safety demo: changed source, stale approval, destination conflict, symlink substitution, duplicate drift, and report-placeholder ownership checks passed.
- Failure scenarios: missing API key, corrupt PDF, provider timeout fallback, partial failure with undo, and restart interruption recovery passed.
- Uvicorn reached application startup complete. The managed command environment isolated a separate `curl` process, so a cross-command health request was not available.
# v0.1 Local Planning Pass

- Replaced active cloud planning with a minimal `LocalAIProvider` contract and direct asynchronous Ollama HTTP client.
- Added loopback-by-default URL validation, health/model discovery, stable model selection, relevant-tool filtering, strict provider drafts, bounded JSON normalization, and one repair attempt.
- Kept semantic validation, expected-state enrichment, approved snapshots, execution preconditions, and undo authoritative outside the model provider.
- Added typed status, model-list, and harmless planner-test endpoints plus a minimal local status panel.
- Removed the OpenAI SDK runtime dependency and cloud-key configuration. The historical `openai` source enum remains solely for old workflow deserialization.
- Kept full workflow demos deterministic so model-generated plans are never automatically approved by scripts.
- Added planning-only live Ollama and model evaluation scripts; neither pulls a model or executes tools.
- Validation: 125 backend tests passed in the existing Python 3.11 environment and clean isolated Python 3.11/3.12 environments; 18 frontend tests and the production build passed. Deterministic workflow, undo, full-demo, failure, and precondition-safety scripts passed. Live Ollama validation was unavailable because no local server was running.

## v0.1 Local AI Product Pass

- Extended the single Ollama provider with structured refinement and summarization while keeping validation, trusted filesystem state, extraction, and publication policy outside the transport.
- Added deterministic-first refinement followed by one bounded Ollama repair path. Replacement plans exclude trusted metadata, receive backend-computed change summaries, are re-enriched, and require fresh approval.
- Added local structured short and chunked summaries with one global repair allowance, hard request/output budgets, source rechecks, atomic publication, detailed metadata, and honest deterministic fallback.
- Added additive SQLite settings, model-validation, and first-run state tables. Persisted validated settings override environment defaults without mutating `.env`.
- Replaced the static Settings page with model selection/probes and added a non-blocking first-run deterministic-only path.
- Extended manual model evaluation across planning, refinement, summarization, unsupported requests, and simple hallucination checks. No harness pulls models or executes workflows.
- Validation on 2026-07-24: 133 backend tests passed under isolated Python 3.11 and 3.12 environments; 20 frontend tests and the production build passed. Deterministic workflow, reverse-order undo, all full-demo scenarios, failure scenarios, and precondition safety passed. Uvicorn started with Ollama disabled. All three live Ollama scripts exited `2` because no local Ollama server was reachable, so live model compatibility was not claimed.

## v0.1 Release Audit

- Added real ASGI boundary tests covering health, structured 404 responses, deterministic planning, backend plan enrichment, approval, execution, history, undo, tamper rejection, and request-size limits.
- Added mounted React application tests for deterministic first-run setup and the complete plan, approval, polling, report, and undo flow.
- Removed the dormant cloud-style document adapter; only `OllamaProvider` can provide model summaries. Historical provider enum values remain deserializable.
- Added explicit additive SQLite schema versioning and migration fixtures preserving historical workflows, approvals, undo records, and invalid-settings recovery.
- Bounded Python dependency ranges and upgraded Vite/Vitest to audited fixed versions. `npm audit` reports zero known vulnerabilities.
- Set release version `0.1.0-alpha.1`, hardened Docker to a non-root backend-only image, expanded CI parity, and added release/security/contributor documentation.
