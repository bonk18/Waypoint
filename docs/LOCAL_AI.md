# Local AI

## Provider Policy

Ollama is the only production AI provider in v0.1. Deterministic planning remains available without Ollama. The application has no cloud-key setting and does not call a cloud model. Historical workflow records may still contain the `openai` planning-source value so old SQLite data remains readable; that value is never selectable for a new plan.

## Data Boundary

Planning and refinement requests contain the user instruction, compact registered-tool schemas, and a bounded workspace snapshot or current semantic plan. They exclude file contents, absolute host paths, expected-state hashes, preconditions, workspace identity, plan integrity hashes, approval tokens, execution results, and undo records. Summarization sends bounded extracted text to Ollama, never binary PDF data.

`OLLAMA_BASE_URL` defaults to loopback. Credentials, query strings, URL fragments, and non-local hosts are rejected. A remote host is accepted only with `OLLAMA_ALLOW_REMOTE=true`; this is an advanced opt-in that changes the local privacy boundary.

## Validation

The model returns a strict provider draft. Safe normalization can remove Markdown fences, isolate one unambiguous object, decode one stringified JSON object, and normalize tool or risk casing. Duplicate keys, lists, unknown fields, unknown tools, invalid arguments, unsafe paths, model-supplied trusted metadata, and invalid dependencies are rejected.

One repair request is allowed for fixable planning or refinement output problems. Summarization has one repair allowance across the entire bounded operation, not one per chunk. Every complete replacement plan is independently compared, validated, re-enriched, and returned unapproved.

## Configuration

See `.env.example` for all options. `OLLAMA_PLANNER_MODEL` and `OLLAMA_SUMMARIZER_MODEL` use exact installed names. When the summarizer is empty, the installed planner model is preferred, then stable automatic selection is used. Settings are persisted in SQLite and override environment defaults after validation. Invalid persisted settings are ignored so startup remains available. No model is downloaded automatically.

## First Run and Deterministic Mode

First run never blocks backend startup. When Ollama is unreachable or has no model, the UI offers retry, Settings, or explicit deterministic-only mode. That choice is persisted and reversible. Deterministic planning and extractive summaries are always labeled distinctly from Ollama output.

## Documents

PDF and text extraction, quality scoring, OCR-required detection, size/page/character limits, chunking, and source-state verification remain outside the provider. Short inputs use one structured request. Long inputs use bounded chunk requests plus one combination request. The global request budget and output limits are enforced. Source changes or destination conflicts prevent publication; successful Markdown is created atomically and receives undo data only after publication.

## Troubleshooting

- `OLLAMA_CONNECTION_FAILED`: start Ollama, then refresh status.
- `OLLAMA_MODEL_NOT_FOUND`: set `OLLAMA_PLANNER_MODEL` to an exact name from `ollama list`.
- `OLLAMA_MODEL_NOT_CONFIGURED`: install a model manually or use deterministic mode.
- `OLLAMA_CONTEXT_LIMIT`: shorten the request or choose a model with sufficient context.
- `OLLAMA_RESOURCE_EXHAUSTED`: stop other local model workloads or choose a smaller installed model.
- `OLLAMA_REPAIR_FAILED`: simplify the instruction; no plan was approved and no files were modified.

Run `python scripts/test_ollama_planner.py demo_workspace --model <name>` for a harmless live validation. Run `python scripts/evaluate_ollama_models.py demo_workspace --model <name>` to compare installed models. Neither script approves or executes a plan.

Run `python scripts/test_ollama_v01.py --planner-model <name> --summarizer-model <name>` for a synthetic end-to-end planning, refinement, and summary check. It uses a temporary workspace and never approves or executes a workflow.
