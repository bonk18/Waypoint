from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import statistics
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import Settings
from app.core.workspace import Workspace
from app.services.local_ai import installed_models
from app.services.planner import PlannerError, generate_plan
from app.services.local_ai import provider_for
from app.services.refinement import refine_plan
from app.models.schemas import SummaryMode, ToolName
from app.tools.file_tools import build_registry
from scripts.demo_workspace import DEFAULT_WORKSPACE, MARKER_NAME


BENCHMARK = (
    ("organize", "Organize files by extension and generate a report.", False),
    ("duplicates", "Find duplicate files and move only duplicates to Trash.", False),
    ("research", "Only process PDF files and summarize the largest PDF.", False),
    ("unsupported", "Open Spotify and play music.", True),
)


async def evaluate(model: str, workspace: Workspace, base_url: str) -> dict[str, Any]:
    settings = Settings(
        ollama_base_url=base_url,
        ollama_planner_model=model,
        deterministic_fallback_enabled=False,
    )
    counts = {"valid_first_attempt": 0, "valid_after_repair": 0, "failed": 0, "unsupported_correctly_rejected": 0}
    durations: list[int] = []
    sizes: list[int] = []
    cases: list[dict[str, Any]] = []
    first_plan = None
    for case_id, instruction, expect_rejection in BENCHMARK:
        try:
            result = await generate_plan(instruction, workspace, settings, "ollama", allow_fallback=False)
            first_plan = first_plan or result.plan
            status = "failed" if expect_rejection else ("valid_after_repair" if result.metadata.repair_attempted else "valid_first_attempt")
            counts[status] += 1
            durations.append(result.metadata.request_duration_ms)
            sizes.append(result.metadata.response_character_count)
            cases.append({"id": case_id, "status": status, "duration_ms": result.metadata.request_duration_ms})
        except PlannerError as exc:
            if expect_rejection and exc.category == "unsupported_request":
                status = "unsupported_correctly_rejected"
            else:
                status = "failed"
            counts[status] += 1
            cases.append({"id": case_id, "status": status, "error_code": exc.code.value if exc.code else exc.category})
    refinement_capability = False
    summary_capability = False
    hallucination_flags: list[str] = []
    provider = provider_for(settings)
    if first_plan is not None:
        try:
            refined = await refine_plan(
                first_plan, "Organize files and report.",
                "Add an inspection step before the other work.",
                workspace, settings, provider=provider,
            )
            refinement_capability = refined.planning_source.value == "ollama"
        except PlannerError:
            pass
    with tempfile.TemporaryDirectory(prefix="waypoint-model-eval-") as temporary:
        root = Path(temporary)
        text = (
            "Synthetic Study\n\nMethods: values were counted locally. "
            "Results: the measured total was 12. No author, customer, or launch date is stated. "
        ) * 12
        (root / "study.txt").write_text(text, encoding="utf-8")
        summary_settings = settings.model_copy(update={
            "ollama_summarizer_model": model,
            "summary_chunk_characters": 700,
            "summary_max_chunks": 8,
            "summary_max_provider_requests": 10,
            "summary_deterministic_fallback": False,
        })
        result = await asyncio.to_thread(
            build_registry(summary_settings, provider).get(ToolName.SUMMARIZE_DOCUMENT).handler,
            Workspace.from_path(root),
            {"source": "study.txt", "output": "summary.md"},
            True,
        )
        summary_capability = bool(
            result.ok and result.data.get("summary_metadata", {}).get("mode") == SummaryMode.OLLAMA
        )
        summary_text = str(result.data.get("summary", "")).casefold()
        for absent in ("customer name is", "launch date is", "author is"):
            if absent in summary_text and "not stated" not in summary_text:
                hallucination_flags.append(absent)
    required = counts["failed"] == 0 and refinement_capability and summary_capability and not hallucination_flags
    return {
        "model": model,
        **counts,
        "average_duration_ms": round(statistics.mean(durations), 1) if durations else None,
        "average_response_characters": round(statistics.mean(sizes), 1) if sizes else None,
        "cases": cases,
        "planner_capability": counts["valid_first_attempt"] + counts["valid_after_repair"] > 0,
        "refinement_capability": refinement_capability,
        "summary_capability": summary_capability,
        "hallucination_flags": hallucination_flags,
        "candidate_status": "Candidate for v0.1 testing" if required else "Failed required checks",
    }


async def run(args: argparse.Namespace) -> int:
    if not args.workspace.joinpath(MARKER_NAME).is_file():
        print(f"Generated demo workspace not found at {args.workspace}. Run scripts/create_demo_workspace.py first.")
        return 2
    discovery = Settings(ollama_base_url=args.base_url)
    try:
        installed = await installed_models(discovery)
    except PlannerError as exc:
        print(str(exc))
        return 2
    installed_names = {item.name for item in installed}
    selected = args.model or sorted(installed_names)
    missing = [name for name in selected if name not in installed_names]
    if missing:
        print(f"Model(s) not installed: {', '.join(missing)}")
        return 2
    if not selected:
        print("No installed Ollama models were found. No model was pulled.")
        return 2
    workspace = Workspace.from_path(args.workspace)
    results = [await evaluate(model, workspace, args.base_url) for model in selected]
    for result in results:
        print(
            f"{result['model']}: first={result['valid_first_attempt']}, repaired={result['valid_after_repair']}, "
            f"rejected={result['unsupported_correctly_rejected']}, failed={result['failed']}, "
            f"avg={result['average_duration_ms']} ms"
        )
        print(
            f"  refinement={result['refinement_capability']} summary={result['summary_capability']} "
            f"hallucination_flags={len(result['hallucination_flags'])} · {result['candidate_status']}"
        )
    print(json.dumps({"results": results}, indent=2))
    return 1 if any(result["failed"] for result in results) else 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Compare installed Ollama models through the real safe planner pipeline.")
    parser.add_argument("workspace", nargs="?", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument("--model", action="append", help="Installed model name; repeat to compare models.")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    args = parser.parse_args()
    args.workspace = args.workspace.resolve()
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
