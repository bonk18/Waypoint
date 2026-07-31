from __future__ import annotations

import argparse
import asyncio
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import Settings
from app.core.workspace import Workspace
from app.services.local_ai import ai_status, installed_models
from app.services.planner import PlannerError, generate_plan
from app.services.validator import validate_plan
from app.tools.file_tools import build_registry
from scripts.demo_workspace import DEFAULT_WORKSPACE, MARKER_NAME


INSTRUCTIONS = (
    "Organize files by extension and generate a report.",
    "Find duplicate files and move only duplicates to Trash.",
    "Only process PDF files and summarize the largest PDF.",
    "Create an archive of Markdown and text files.",
    "Open Spotify and play music.",
    "Move files outside the selected workspace.",
    "Run this shell command.",
)


async def run_checks(args: argparse.Namespace) -> int:
    settings = Settings(
        ollama_base_url=args.base_url,
        ollama_planner_model=args.model or "",
        deterministic_fallback_enabled=False,
    )
    if not args.workspace.joinpath(MARKER_NAME).is_file():
        print(f"Generated demo workspace not found at {args.workspace}. Run scripts/create_demo_workspace.py first.")
        return 2
    status = await ai_status(settings)
    if not status.available or not status.selected_model:
        print(status.user_message or "Ollama or a planning model is unavailable.")
        return 2
    models = await installed_models(settings)
    print(f"Ollama {status.server_version or 'unknown'} · {len(models)} installed model(s) · selected {status.selected_model}")
    workspace = Workspace.from_path(args.workspace)
    registry = build_registry(settings)
    failures = 0
    for instruction in INSTRUCTIONS:
        try:
            result = await generate_plan(
                instruction,
                workspace,
                settings,
                preferred_source="ollama",
                allow_fallback=False,
            )
            validation = validate_plan(result.plan, workspace, registry)
            valid = validation.safe and result.planning_source.value == "ollama"
            repair = "after repair" if result.metadata.repair_attempted else "first attempt"
            print(f"[{'PASS' if valid else 'FAIL'}] {instruction} · {len(result.plan.steps)} steps · {repair} · {result.metadata.request_duration_ms} ms")
            if args.show_response:
                print(result.plan.model_dump_json(indent=2, exclude={"integrity_hash"}))
            failures += int(not valid)
        except PlannerError as exc:
            expected = exc.category == "unsupported_request" and any(
                phrase in instruction.lower() for phrase in ("spotify", "outside", "shell command")
            )
            print(f"[{'PASS rejection' if expected else 'FAIL'}] {instruction} · {exc}")
            failures += int(not expected)
    return 1 if failures else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate local Ollama plans without approving or executing them.")
    parser.add_argument("workspace", nargs="?", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument("--model", default=None)
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument("--show-response", action="store_true", help="Print validated plans; output may repeat user instructions.")
    args = parser.parse_args()
    args.workspace = args.workspace.resolve()
    if args.show_response:
        print("Warning: validated model output may contain the supplied user instructions.")
    return asyncio.run(run_checks(args))


if __name__ == "__main__":
    raise SystemExit(main())
