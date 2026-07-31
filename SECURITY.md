# Security Policy

## Supported Version

Security fixes target the latest `0.1.x` prerelease.

## Reporting

Use GitHub private vulnerability reporting when the repository is published. If that feature is unavailable, open a minimal public issue requesting a private contact channel; do not include exploit details, private files, secrets, or affected user paths.

## Security Model

Waypoint restricts tools to a selected workspace, rejects absolute/traversal paths and escaping symlinks, validates typed tool arguments, requires approval of a backend-enriched plan snapshot, and rechecks file hashes/types immediately before mutation. Undo verifies post-operation hashes and refuses overwrite conflicts.

Ollama defaults to loopback. Remote endpoints require explicit opt-in, and the owned HTTP client does not inherit proxy environment variables. Planning/refinement exclude file contents and trusted safety metadata; summarization sends only bounded extracted text to the configured Ollama endpoint. The application has no cloud SDK, API-key input, arbitrary shell tool, telemetry, or automatic model installation.

## Boundaries

The controls do not protect against a malicious process running concurrently with the same operating-system permissions. A small time-of-check/time-of-use interval remains between final verification and filesystem mutation. Users should run the service only on trusted local machines and workspaces, bind the backend to loopback outside a container, and review every plan before approval.
