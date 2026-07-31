from __future__ import annotations

import argparse
from pathlib import Path

from demo_workspace import DEFAULT_WORKSPACE, generate_workspace


def main() -> None:
    parser = argparse.ArgumentParser(description="Create the deterministic synthetic demo workspace.")
    parser.add_argument("path", nargs="?", type=Path, default=DEFAULT_WORKSPACE)
    args = parser.parse_args()
    try:
        workspace = generate_workspace(args.path)
    except ValueError as exc:
        parser.error(str(exc))
    print(workspace)


if __name__ == "__main__":
    main()
