# Contributing

Waypoint v0.1 is a Linux-first Python/React project. Before opening a pull request:

1. Create Python 3.11 or 3.12 environment and run `python -m pip install -e ".[dev]"`.
2. Run `python -m pip check`, `python -m compileall -q backend scripts`, and `python -m pytest`.
3. Run `npm ci`, `npm test`, and `npm run build` in `frontend/`.
4. Run `python scripts/run_full_demo.py --scenario all` and `python scripts/run_precondition_safety_demo.py`.
5. Do not add cloud providers, arbitrary shell tools, automatic model downloads, or filesystem operations outside `Workspace`.

Use synthetic fixtures only. Never commit user workspaces, private documents, databases, logs, `.env` files, model files, or credentials. Safety changes should include real temporary-filesystem tests and preserve approval/precondition/undo invariants.

The repository does not yet have an owner-selected open-source license. External contribution terms must be decided before accepting public contributions.
