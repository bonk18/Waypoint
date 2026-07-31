# Waypoint 0.1.0-alpha.1

This alpha is a Linux-first, source-based release of a local autonomous file-workflow agent. It combines deterministic tools with optional Ollama planning, refinement, and document summarization. Every model plan remains unapproved until backend validation, filesystem-state capture, and explicit user approval.

## Highlights

- Local-only AI through Ollama; deterministic mode works without Ollama.
- Safe organization, duplicate handling, archives, text/PDF processing, reports, history, and undo.
- Backend-trusted SHA-256 preconditions block stale or substituted files.
- Separate planner and summarizer model settings with harmless capability probes.
- Reproducible demo, failure, migration, and adversarial safety scenarios.

## Upgrade Notes

SQLite migrations are additive and automatically record schema version `4`. Historical cloud-provider labels remain readable, but no active cloud runtime exists. Legacy mutating plans without trusted preconditions require state refresh and reapproval.

## Release Status

Live Ollama compatibility was not verified in the release environment. No public open-source license has been selected; public publication remains blocked until the owner adds one.
