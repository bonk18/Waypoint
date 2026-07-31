# Architecture

This MVP is a safe local workflow agent. The model is only allowed to produce structured workflow JSON; execution is performed by deterministic Python tools in a fixed registry.

## Components

- Planner: converts instructions into a `WorkflowPlan` from local `ollama`, test-only `mock`, or `deterministic_fallback` sources. Direct asynchronous HTTP calls use Ollama's version, tags, and non-streaming generate APIs with a strict JSON schema.
- Planner repair: provider output is converted into the application plan, checked against the registry and workspace, and repaired at most once for schema or safety errors. Provider/authentication/rate/timeout/refusal errors are sanitized and are not retried as schema repairs.
- Refinement service: applies narrowly recognized deterministic edits first; ambiguous refinements request a complete Ollama replacement plan with the original instruction and existing semantic plan. Trusted state is excluded, every result passes normal validation and enrichment, and renewed approval is required.
- Plan enrichment: inspects trusted local paths after semantic validation, streams SHA-256 hashes, and attaches typed source, input, directory, destination, and placeholder preconditions. The model and browser client never supply trusted expected-state values.
- Validator: validates Pydantic schemas, exact per-tool argument models, supported tools, confirmation/risk metadata, dependencies, relative paths, workspace confinement, and required expected-state metadata before execution.
- Executor: verifies every approved precondition immediately before its tool call, records conflicts without mutation, then runs approved steps sequentially. Background execution exposes persisted polling state without simulated progress.
- Tool registry: maps typed tool names to local Python functions and a centralized precondition kind. Arbitrary shell commands are not supported.
- Workspace guard: resolves every path under the selected workspace and rejects absolute paths, traversal, and escaping symlinks.
- Template catalog: stores five static, versioned workflow recipes. The deterministic planner specializes each recipe from the workspace before normal validation and approval.
- Audit database: uses additive startup migrations, records schema version `4`, and stores workflow metadata, step logs, metrics, undo records, undo execution history, local AI preferences, model validation results, and first-run state in SQLite.
- Undo service: records reverse actions from deterministic tool results at execution time, then previews and executes them in reverse order after safety checks.
- Reporting layer: produces a Markdown completion report with completed, skipped, and failed actions.
- Frontend: responsive React/Vite dashboard for workspace selection, templates, readable plan approval, polling-based timelines, metrics, history inspection, final reports, and explicit undo confirmation.

## Safety Model

All tools receive a `Workspace` object and relative path arguments. The agent never permanently deletes files; duplicate cleanup moves extra copies into a workspace `Trash` folder. Destructive operations require explicit confirmation unless running in dry-run mode.

After planning or refinement, the backend enriches every filesystem-aware step with `lstat`-based expected state. Existing files require type, size, and streaming SHA-256 equality; directories must remain directories and cannot become symlinks; destinations retain their approved existence condition. Batch sorting, duplicate cleanup, and archive creation capture the complete approved operation/input set. Sequential steps can consume prior planned outputs through plan-local virtual states while still verifying the real output before the later step.

The enriched plan, workspace device/inode identity, schema version, and revision are covered by a canonical SHA-256 integrity hash and persisted in `plan_snapshots`. Approval returns an opaque token for that exact snapshot. Execution rejects modified preconditions, missing state, stale revisions, workspace changes, or missing approval. Refinement and state refresh create a new revision and invalidate all previous approval tokens.

Move and rename handlers publish through exclusive hard-link/unlink behavior, with an exclusive-copy fallback across filesystems. Copies use exclusive creation and verify approved content before publication. Archives recheck all input hashes before publishing the temporary ZIP. Reports only replace a workflow-owned placeholder whose hash is unchanged. These controls substantially reduce races but cannot eliminate every operating-system time-of-check/time-of-use interval; a hostile process with concurrent access is outside the MVP threat model.

The model never invokes tools. It can only propose one of 17 strict provider step variants. Those variants use nested `anyOf` schemas with `additionalProperties: false`, then convert into normal workflow steps for an independent registry/path validation pass. Unsupported capabilities are either reported on an otherwise useful supported subset or reject the request entirely.

## Planner Metadata

Plans persist source, model, duration, validation attempt count, repair status, final validation state, sanitized error category, warnings, and unsupported portions. API keys, request headers, raw tracebacks, and complete provider responses are never stored.

Generated files and copies are undone by moving them into `Trash/Undo/<workflow-id>`. Moves and renames are restored only when the output hash is unchanged and the original path is free. Workflow-created folders are removed only when empty. Conflicts are skipped and audited; user data is never overwritten.

## SQLite Startup Migrations

Startup creates missing tables and adds missing columns with `ALTER TABLE`; it does not drop existing workflow rows. `schema_metadata` records the current additive schema generation. Tables added over the MVP lifecycle include `undo_records`, `undo_runs`, `plan_snapshots`, `local_ai_settings`, `local_model_validations`, and `app_state`. Existing `workflows` and `action_logs` receive status, timing, metrics, instruction, template, and undo metadata columns. Legacy history, approvals, undo records, and historical provider labels remain readable, but a legacy mutating plan without trusted preconditions cannot execute until state is refreshed.

## End-to-End Demo

The first deterministic workflow sorts root files by extension, moves duplicates into `Trash`, summarizes the largest PDF into `summary.md`, and writes `completion_report.md`.

## Reproducible Demo Workspace

`scripts/demo_workspace.py` generates a small, synthetic workspace with deterministic PDF bytes, ZIP metadata, duplicate hashes, and a relative-path manifest. Hidden generator metadata remains outside normal sorting. Reset requires both the exact `demo_workspace` directory name and a marker file before removing an existing directory.

`scripts/demo_verification.py` compares files against the initial manifest in fresh and post-undo modes. Post-undo accepts newly generated artifacts only under `Trash/Undo`, while requiring all original non-Trash files and original Trash entries to retain their paths, sizes, and SHA-256 hashes. Scenario verification adds deterministic assertions for duplicate movement, largest-paper summarization, and conservative invoice classification.

The full demo runner uses the same planner, registry, executor, SQLite undo service, and workspace guard as the application. It does not emulate file changes or undo behavior. Python 3.11 and 3.12 are the tested runtime range; `StrEnum` establishes Python 3.11 as the minimum.

`scripts/run_precondition_safety_demo.py` performs real changed-source, destination-appearance, symlink-substitution, duplicate-drift, report-placeholder, refresh/reapproval, successful execution, and undo checks entirely within a generated temporary demo workspace.

## Failure Boundaries

All API failures use a typed error envelope with a stable code, safe user message, retry/recovery flags, timestamp, and correlation ID. Unexpected exceptions and provider diagnostics are logged server-side with correlation IDs; API responses and persisted step results do not expose tracebacks, absolute internal paths, credentials, provider payloads, or connection strings.

Execution request IDs are unique in SQLite. Repeated `/workflows/start` requests return the original workflow instead of scheduling another background task. Undo requests atomically claim a workflow/key pair before changing files and return the recorded result on repetition. Mutating tools and undo actions are never automatically retried. SQLite busy/locked writes use three short bounded attempts; summary provider timeout/connection failures use the configured bounded retry count.

Each successful reversible step records undo information immediately. Tool failures are contained at step level, failed dependencies are skipped, independent steps continue, and partial metrics/reports are retained. Database persistence failures stop subsequent actions and mark remaining steps cancelled where persistence remains available. Startup recovery converts stale `running` rows to `interrupted` without replaying filesystem operations; history, completed logs, and existing undo records remain inspectable.

## Document Pipeline

`services/documents.py` performs bounded PDF extraction with `pypdf`, encrypted/corrupt handling, page and byte limits, empty-page counts, text normalization, and simple extraction-quality heuristics. Image-only or unusable PDFs are labeled as requiring OCR; OCR is intentionally not included.

Safe text is divided into bounded paragraph/sentence chunks. Short documents use one Ollama structured-output request; long documents use bounded chunk summaries and one bounded combination request. One repair allowance and one global request budget apply to the whole summary. Provider failure uses an honestly labeled deterministic fallback when enabled. Source hashes are rechecked after processing and Markdown publication remains atomic and no-overwrite.

## Local Planner Boundary

`LocalAIProvider` isolates health, model discovery, and structured planning, refinement, and summarization transport. `OllamaProvider` is the only implementation. Higher-level services retain prompts, bounded normalization, repairs, strict parsing, safety validation, extraction, chunking, fallback, enrichment, and approval policy.

Provider drafts cannot contain preconditions, hashes, approval state, workspace identity, or integrity fields. After semantic validation, the existing enrichment service captures trusted filesystem state, assigns a revision and integrity hash, persists the unapproved snapshot, and requires explicit approval. Historical `openai` enum values remain deserializable only for old records.

Summaries, reports, copies, and archives avoid user-file overwrite. Summary and archive publication uses atomic create-without-overwrite behavior; report finalization atomically replaces only the placeholder created by that workflow. Temporary output is removed after failures, and undo records are created only after successful publication.
