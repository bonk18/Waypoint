# v0.1 Release Checklist

## Mandatory Before Release

- [x] Python 3.11 and 3.12 clean installs pass.
- [x] Backend and frontend tests pass.
- [x] Frontend production build passes.
- [x] Migrations and deterministic demos pass.
- [x] Failure and precondition safety scenarios pass.
- [x] No active cloud provider, API-key UI, secrets, or automatic model downloads.
- [x] Version is consistently `0.1.0-alpha.1`.
- [x] README, changelog, security policy, contribution guide, and release notes exist.
- [x] Clean exported-copy install, startup, tests, build, demo, and undo pass.
- [x] Repository content and committed dependency manifests pass local secret/advisory scans.
- [ ] Owner selects and adds a license.
- [ ] Initialize/import into Git and review the staged source archive.
- [ ] Run CI on the hosted repository.

## Recommended Before Release

- [ ] Run planner, refinement, short-summary, and chunked-summary checks against at least one local 7–9B Ollama model.
- [ ] Record Ollama version, model, quantization, hardware, duration, repair rate, and failures.
- [ ] Capture current UI screenshots and a sub-three-minute demo video.
- [ ] Enable GitHub private vulnerability reporting and issue tracking.

## Optional After Release

- [ ] Add Docker CI on a runner with Docker.
- [ ] Add static typing and lint policy.
- [ ] Evaluate additional local models and publish measured compatibility notes.
- [ ] Add Linux desktop packaging after the source alpha stabilizes.
