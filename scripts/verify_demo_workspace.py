from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from scripts.demo_verification import format_verification, verify_workspace
from scripts.demo_workspace import DEFAULT_WORKSPACE


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify the deterministic demo workspace.")
    parser.add_argument("workspace", nargs="?", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument("--mode", choices=("fresh", "post-execution", "post-undo"), default="fresh")
    parser.add_argument(
        "--scenario",
        choices=("clean-downloads", "research-paper-organizer", "invoice-organizer"),
    )
    args = parser.parse_args()
    result = verify_workspace(args.workspace, args.mode, args.scenario)
    print(format_verification(result))
    return 0 if result.success else 1


if __name__ == "__main__":
    raise SystemExit(main())
