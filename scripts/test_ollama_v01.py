from __future__ import annotations

import argparse
import asyncio
import hashlib
from pathlib import Path
import sys
import tempfile
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "backend"))

from app.core.config import Settings
from app.core.workspace import Workspace
from app.models.schemas import ErrorCode, SummaryMode, ToolName, WorkflowPlan, WorkflowStep
from app.providers.base import LocalAIProvider
from app.services.database import AuditDatabase
from app.services.documents import DocumentError, split_chunks
from app.services.executor import execute_workflow
from app.services.local_ai import ai_status, installed_models, provider_for
from app.services.planner import PlannerError, generate_plan
from app.services.preconditions import enrich_plan
from app.services.refinement import refine_plan
from app.tools.file_tools import build_registry


class CountingProvider:
    """Count local model calls while preserving the real provider behavior."""

    def __init__(self, inner: LocalAIProvider) -> None:
        self.inner = inner
        self.health_calls = 0
        self.model_calls = 0
        self.plan_calls = 0
        self.refinement_calls = 0
        self.summary_calls = 0

    async def health_check(self):
        self.health_calls += 1
        return await self.inner.health_check()

    async def list_models(self):
        self.model_calls += 1
        return await self.inner.list_models()

    async def generate_plan(self, request):
        self.plan_calls += 1
        return await self.inner.generate_plan(request)

    async def refine_plan(self, request):
        self.refinement_calls += 1
        return await self.inner.refine_plan(request)

    async def summarize(self, request):
        self.summary_calls += 1
        return await self.inner.summarize(request)


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _chunkable_character_limit(settings: Settings) -> int:
    return min(
        settings.document_max_extracted_characters,
        settings.summary_max_estimated_tokens * 4,
        settings.summary_chunk_characters * settings.summary_max_chunks,
    )


def _fixture_text_for_chunks(settings: Settings, desired_chunks: int) -> str:
    if desired_chunks < 2:
        raise ValueError("chunked fixture must request at least two chunks")
    max_chunked = _chunkable_character_limit(settings)
    if settings.summary_chunk_characters >= max_chunked:
        raise ValueError(
            "Configuration has no valid chunking range: "
            f"chunk={settings.summary_chunk_characters}, total={max_chunked}"
        )
    if desired_chunks + 1 > settings.summary_max_provider_requests:
        raise ValueError(
            "Provider request budget cannot cover chunk summaries plus final combination: "
            f"desired_chunks={desired_chunks}, budget={settings.summary_max_provider_requests}"
        )
    target = min(
        max_chunked - max(64, settings.summary_chunk_characters // 4),
        settings.summary_chunk_characters * desired_chunks + settings.summary_chunk_characters // 2,
    )
    target = max(target, settings.summary_chunk_characters + max(80, settings.summary_chunk_characters // 4))
    sentence = (
        "Synthetic section states measured local values and notes that no customer name, "
        "launch date, or author is stated. "
    )
    text = ""
    while len(text) < target:
        text += sentence
    for _ in range(200):
        chunks = split_chunks(text, settings.summary_chunk_characters, settings.summary_max_chunks)
        if len(chunks) >= desired_chunks and len(chunks) + 1 <= settings.summary_max_provider_requests:
            return text
        text += sentence
    raise ValueError("Could not derive a valid chunked fixture from the effective configuration")


def _short_fixture_text(settings: Settings) -> str:
    target = max(250, settings.summary_chunk_characters // 2)
    sentence = (
        "Local Project. The project runs locally and no cloud service is used. "
        "The only stated limitation is memory use. "
    )
    text = ""
    while len(text) < target:
        text += sentence
    while len(text) >= settings.summary_chunk_characters:
        text = text[: max(1, len(text) - len(sentence))]
    return text.strip()


def _oversized_fixture_text(settings: Settings) -> str:
    limit = _chunkable_character_limit(settings)
    if limit <= settings.summary_chunk_characters:
        raise ValueError(
            "Configuration has no valid oversized fixture range: "
            f"chunk={settings.summary_chunk_characters}, total={limit}"
        )
    return "Oversized synthetic sentence for safe rejection. " * ((limit // 48) + 4)


def _diagnostics(path: Path, settings: Settings, error: Exception | None = None) -> str:
    text = path.read_text(encoding="utf-8")
    try:
        chunks = split_chunks(text, settings.summary_chunk_characters, settings.summary_max_chunks)
        chunk_count: int | str = len(chunks)
    except DocumentError as exc:
        chunk_count = f"rejected:{exc.code.value}"
    error_code = getattr(error, "code", None)
    return (
        f"chars={len(text)}, bytes={len(text.encode('utf-8'))}, "
        f"single_request_limit={settings.summary_chunk_characters}, "
        f"chunk_size={settings.summary_chunk_characters}, "
        f"total_document_limit={_chunkable_character_limit(settings)}, "
        f"calculated_chunk_count={chunk_count}, "
        f"provider_call_budget={settings.summary_max_provider_requests}, "
        f"error_code={getattr(error_code, 'value', error_code) if error else 'none'}"
    )


def _summary_plan(source: str, output: str) -> WorkflowPlan:
    return WorkflowPlan(
        goal=f"Summarize {source}",
        steps=[
            WorkflowStep(
                id="summary",
                tool=ToolName.SUMMARIZE_DOCUMENT,
                arguments={"source": source, "output": output},
                description=f"Summarize {source}.",
            )
        ],
    )


def _run_summary_workflow(
    workspace: Workspace,
    settings: Settings,
    provider: LocalAIProvider,
    database: AuditDatabase,
    source: str,
    output: str,
) -> tuple[Any, dict[str, Any], list[Any]]:
    registry = build_registry(settings, provider)
    plan = enrich_plan(_summary_plan(source, output), workspace, registry)
    report = execute_workflow(plan, workspace, registry, database, False, [])
    step = report.steps[0]
    metadata = step.result.data.get("summary_metadata", {})
    return report, metadata, database.get_undo_records(report.workflow_id)


async def run(args: argparse.Namespace) -> int:
    settings = Settings(
        ollama_base_url=args.base_url,
        ollama_planner_model=args.planner_model or "",
        ollama_summarizer_model=args.summarizer_model or args.planner_model or "",
        deterministic_fallback_enabled=False,
        summary_deterministic_fallback=False,
        summary_chunk_characters=800,
        summary_max_chunks=8,
        summary_max_provider_requests=10,
    )
    provider = CountingProvider(provider_for(settings))
    status = await ai_status(settings, provider)
    if not status.available or not status.selected_model or not status.selected_summarizer_model:
        print(status.user_message or "Ollama or a required local model is unavailable.")
        return 2
    models = await installed_models(settings, provider)
    print(
        f"Ollama {status.server_version or 'unknown'} · {len(models)} model(s) · "
        f"planner={status.selected_model} · summarizer={status.selected_summarizer_model}"
    )
    with tempfile.TemporaryDirectory(prefix="waypoint-ollama-v01-") as temporary:
        root = Path(temporary)
        (root / "notes.txt").write_text(_short_fixture_text(settings), encoding="utf-8")
        (root / "long_notes.txt").write_text(_fixture_text_for_chunks(settings, 3), encoding="utf-8")
        (root / "oversized_notes.txt").write_text(_oversized_fixture_text(settings), encoding="utf-8")
        workspace = Workspace.from_path(root)
        try:
            plan_result = await generate_plan(
                "Organize text files by extension and generate a report.",
                workspace,
                settings,
                "ollama",
                allow_fallback=False,
                provider=provider,
            )
            refinement = await refine_plan(
                plan_result.plan,
                "Organize text files by extension and generate a report.",
                "Add a separate inspection step before organization.",
                workspace,
                settings,
                provider=provider,
            )
        except PlannerError as exc:
            print(f"Planning/refinement failed safely: {exc.code.value if exc.code else exc.category}")
            return 1
        if refinement.plan.plan_id or refinement.plan.integrity_hash:
            print("FAIL: provider refinement returned trusted plan identity.")
            return 1
        database = AuditDatabase(str(root / "audit.db"))
        summary_checks = (
            ("short", "notes.txt", "short.md", 1),
            ("chunked", "long_notes.txt", "long.md", 2),
        )
        summaries: list[dict[str, Any]] = []
        summary_calls_before = provider.summary_calls
        for label, source, output, minimum_chunks in summary_checks:
            source_path = root / source
            source_hash = _file_sha256(source_path)
            try:
                report, metadata, undo_records = await asyncio.to_thread(
                    _run_summary_workflow,
                    workspace,
                    settings,
                    provider,
                    database,
                    source,
                    output,
                )
            except Exception as exc:
                print(f"FAIL: {label} local summarization raised unexpectedly. {_diagnostics(source_path, settings, exc)}")
                return 1
            summaries.append(metadata)
            output_path = root / output
            if report.status != "completed" or metadata.get("mode") != SummaryMode.OLLAMA:
                print(f"FAIL: {label} local summarization was not a validated Ollama result. {_diagnostics(source_path, settings)} summary_mode={metadata.get('mode')} fallback_reason={metadata.get('fallback_reason')}")
                return 1
            if metadata.get("provider") != "ollama" or metadata.get("model") != settings.ollama_summarizer_model:
                print(f"FAIL: {label} local summarization used unexpected provider/model. provider={metadata.get('provider')} model={metadata.get('model')}")
                return 1
            if int(metadata.get("chunk_count", 0)) < minimum_chunks:
                print(f"FAIL: {label} fixture did not exercise the expected chunk count. {_diagnostics(source_path, settings)} summary_mode={metadata.get('mode')}")
                return 1
            if int(metadata.get("provider_request_count", 0)) < minimum_chunks:
                print(f"FAIL: {label} fixture did not call Ollama enough times. provider_calls={metadata.get('provider_request_count')}")
                return 1
            if label == "short" and (
                int(metadata.get("chunk_count", 0)) != 1
                or int(metadata.get("provider_request_count", 0)) != 1
            ):
                print(f"FAIL: short fixture did not stay on the single-request path. {_diagnostics(source_path, settings)} provider_calls={metadata.get('provider_request_count')}")
                return 1
            if label == "chunked" and int(metadata.get("provider_request_count", 0)) <= int(metadata.get("chunk_count", 0)):
                print(f"FAIL: chunked fixture did not perform a final combination request. chunks={metadata.get('chunk_count')} provider_calls={metadata.get('provider_request_count')}")
                return 1
            if not output_path.is_file() or list(root.glob(f".{output_path.name}.*.tmp")):
                print(f"FAIL: {label} output was not atomically published or left temporary files.")
                return 1
            if metadata.get("source_sha256") != source_hash or _file_sha256(source_path) != source_hash:
                print(f"FAIL: {label} source hash changed during summarization.")
                return 1
            if not undo_records:
                print(f"FAIL: {label} successful summary publication did not create an undo record.")
                return 1
            print(
                f"PASS: {label} local summarization validated "
                f"(chars={len(source_path.read_text(encoding='utf-8'))}, bytes={source_path.stat().st_size}, chunks={metadata['chunk_count']}, "
                f"provider_calls={metadata['provider_request_count']}, model={metadata['model']})"
            )
        oversized_calls_before = provider.summary_calls
        oversized_path = root / "oversized_notes.txt"
        try:
            oversized_report, oversized_metadata, oversized_undo = await asyncio.to_thread(
                _run_summary_workflow,
                workspace,
                settings,
                provider,
                database,
                "oversized_notes.txt",
                "oversized.md",
            )
        except Exception as exc:
            print(f"FAIL: oversized document raised unexpectedly instead of producing a safe failed step. {_diagnostics(oversized_path, settings, exc)}")
            return 1
        oversized_step = oversized_report.steps[0]
        oversized_output = root / "oversized.md"
        if (
            oversized_report.status != "failed"
            or oversized_step.result.error_code != ErrorCode.SUMMARY_INPUT_TOO_LARGE
            or provider.summary_calls != oversized_calls_before
            or oversized_output.exists()
            or oversized_undo
            or list(root.glob(".oversized.md.*.tmp"))
        ):
            print(
                "FAIL: oversized document was not rejected safely. "
                f"{_diagnostics(oversized_path, settings)} "
                f"status={oversized_report.status}, error_code={oversized_step.result.error_code}, "
                f"summary_mode={oversized_metadata.get('mode')}, "
                f"fallback_reason={oversized_metadata.get('fallback_reason')}, "
                f"summary_calls_before={oversized_calls_before}, summary_calls_after={provider.summary_calls}"
            )
            return 1
        print(f"PASS: oversized document rejected safely ({_diagnostics(oversized_path, settings)})")
        print(
            f"PASS plan={len(plan_result.plan.steps)} steps · refinement={len(refinement.plan.steps)} steps · "
            f"short_calls={summaries[0]['provider_request_count']} · "
            f"chunked_calls={summaries[1]['provider_request_count']} · "
            f"total_summary_calls={provider.summary_calls - summary_calls_before}"
        )
        print("All workflow writes were limited to a synthetic temporary workspace.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Live Ollama v0.1 validation using synthetic temporary content.")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434")
    parser.add_argument("--planner-model")
    parser.add_argument("--summarizer-model")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
