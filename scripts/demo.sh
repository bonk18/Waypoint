#!/usr/bin/env bash
set -euo pipefail

WORKSPACE="${1:-demo_workspace}"
python -m pytest
python scripts/run_full_demo.py "$WORKSPACE"
