# Changelog

All notable changes are documented here. This project follows semantic versioning.

## [0.1.0-alpha.1] - 2026-07-24

### Added

- Ollama-only local planning, bounded structured-output repair, deterministic fallback, model discovery, and model probes.
- Deterministic-first and Ollama plan refinement with backend-computed change summaries and mandatory reapproval.
- Local text/PDF summarization with extraction-quality checks, bounded chunking, honest deterministic fallback, and atomic output publication.
- Persistent planner/summarizer settings and a non-blocking deterministic-only first-run path.
- Backend-trusted filesystem preconditions, plan revisions, integrity hashes, approval snapshots, conflict reporting, and refresh/reapprove flow.
- SQLite workflow history, metrics, structured errors, startup interruption recovery, and hash-verified reverse-order undo.
- Synthetic demo workspace, three deterministic scenarios, failure demonstrations, safety demonstrations, and live Ollama evaluation scripts.

### Security

- Workspace containment, traversal and symlink rejection, no-clobber destination behavior, streaming SHA-256 verification, request-size limits, and bounded provider responses.
- No cloud SDK, API-key interface, shell-command tool, automatic model pull, telemetry, or automatic plan approval.

### Known Limitations

- Linux-first source release; no desktop package.
- No OCR, durable worker, automatic resume, or model auto-download.
- Polling is used for progress.
- Local model quality and performance depend on model, quantization, context, and hardware.
- A small operating-system time-of-check/time-of-use interval remains.
- Live Ollama compatibility was not verified in the release environment because no server was reachable.
