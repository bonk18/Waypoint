from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from scripts.demo_scenarios import ScenarioName, run_scenario
from scripts.demo_workspace import DEFAULT_WORKSPACE


SCENARIOS: tuple[ScenarioName, ...] = (
    "clean-downloads",
    "research-paper-organizer",
    "invoice-organizer",
)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run deterministic workflow and undo demonstrations.")
    parser.add_argument("workspace", nargs="?", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument("--scenario", choices=(*SCENARIOS, "all"), default="all")
    args = parser.parse_args()
    scenarios = SCENARIOS if args.scenario == "all" else (args.scenario,)
    all_success = True
    for scenario in scenarios:
        result = run_scenario(scenario, args.workspace)
        metrics = result.execution.metrics
        print(f"\n[{scenario}]")
        print(f"Dry run: {result.dry_run.completed} completed, {result.dry_run.failed} failed")
        print(
            f"Execution: {result.execution.completed} completed, "
            f"{result.execution.skipped} skipped, {result.execution.failed} failed"
        )
        print(
            f"Metrics: moved={metrics.files_moved}, duplicates={metrics.duplicates_moved}, "
            f"created={metrics.files_created}, bytes_moved={metrics.bytes_moved}"
        )
        print(f"Post-execution verification: {'PASS' if result.post_execution.success else 'FAIL'}")
        print(
            f"Undo: {result.undo.completed} completed, "
            f"{result.undo.skipped} skipped, {result.undo.failed} failed"
        )
        print(f"Restoration verification: {'PASS' if result.post_undo.success else 'FAIL'}")
        all_success = all_success and result.success
    print(f"\nFull demo: {'PASS' if all_success else 'FAIL'}")
    return 0 if all_success else 1


if __name__ == "__main__":
    raise SystemExit(main())
