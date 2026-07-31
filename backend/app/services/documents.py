from __future__ import annotations

import asyncio
import json
import os
import hashlib
import re
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.core.errors import AppError
from app.core.workspace import Workspace
from app.models.schemas import (
    DocumentExtractionResult,
    ChunkSummary,
    ErrorCode,
    StructuredDocumentSummary,
    SummaryMetadata,
    SummaryMode,
    ToolResult,
)
from app.providers.base import LocalAIProvider, ProviderSummaryRequest
from app.providers.ollama import OllamaProviderError, select_planning_model


class SummaryDraft(BaseModel):
    model_config = ConfigDict(extra="forbid")

    executive_summary: str = ""
    key_points: list[str] = Field(default_factory=list, max_length=12)
    methods_or_approach: str = ""
    findings_or_results: str = ""
    limitations: str = ""
    important_terms: list[str] = Field(default_factory=list, max_length=12)


class DocumentError(AppError):
    pass


class SummaryStageError(RuntimeError):
    """Preserve bounded provider metrics when a summary stage fails."""

    def __init__(
        self,
        cause: Exception,
        *,
        requests: int,
        repairs: int,
        prompt_chars: int,
        response_chars: int,
    ) -> None:
        self.cause = cause
        self.requests = requests
        self.repairs = repairs
        self.prompt_chars = prompt_chars
        self.response_chars = response_chars
        super().__init__("local summary stage failed")


def _streaming_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def atomic_write_text(path: Path, content: str) -> None:
    """Write a new file atomically without replacing an existing destination."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise FileExistsError(path.name)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        # Atomic create-without-overwrite: link fails if another writer won.
        os.link(temporary, path)
        temporary.unlink()
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def atomic_replace_text(path: Path, content: str) -> None:
    """Atomically replace a file that the current workflow already created."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, prefix=f".{path.name}.", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        temporary = None
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def normalize_text(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    previous = ""
    for raw in text.splitlines():
        line = re.sub(r"[ \t]+", " ", raw).strip()
        if not line:
            if lines and lines[-1] != "":
                lines.append("")
            continue
        if line == previous:
            continue
        lines.append(line)
        previous = line
    return "\n".join(lines).strip()


def _quality(text: str, page_count: int, empty_pages: int) -> tuple[float, str, list[str], bool]:
    warnings: list[str] = []
    if not text.strip():
        return 0.0, "unusable", ["No extractable text was found."], True
    length = len(text)
    alphanumeric = sum(character.isalnum() for character in text)
    replacement_ratio = text.count("\ufffd") / max(length, 1)
    alphanumeric_ratio = alphanumeric / max(length, 1)
    chars_per_page = length / max(page_count, 1)
    score = 1.0
    if chars_per_page < 40:
        score -= 0.55
        warnings.append("Very little text was extracted per page.")
    elif chars_per_page < 120:
        score -= 0.25
        warnings.append("Extracted text is sparse for the page count.")
    if replacement_ratio > 0.02:
        score -= 0.35
        warnings.append("The extraction contains many replacement characters.")
    if alphanumeric_ratio < 0.45:
        score -= 0.35
        warnings.append("The extraction contains an unusually high proportion of non-text characters.")
    if empty_pages / max(page_count, 1) > 0.6:
        score -= 0.35
        warnings.append("Most PDF pages contain no extractable text.")
    score = max(0.0, min(1.0, score))
    classification = "good" if score >= 0.65 else "low" if score >= 0.25 else "unusable"
    return score, classification, warnings, classification == "unusable" or empty_pages == page_count


def extract_pdf(workspace: Workspace, relative_path: str, settings: Settings) -> DocumentExtractionResult:
    path = workspace.safe_path(relative_path)
    if not path.is_file():
        raise DocumentError(ErrorCode.FILE_NOT_FOUND, category="document", status_code=404)
    size = path.stat().st_size
    if size > settings.document_max_pdf_bytes:
        raise DocumentError(
            ErrorCode.SUMMARY_INPUT_TOO_LARGE,
            category="document",
            status_code=413,
            details={"limit_bytes": settings.document_max_pdf_bytes, "file_size": size},
        )
    try:
        from pypdf import PdfReader

        reader = PdfReader(str(path), strict=False)
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentError(ErrorCode.PDF_EXTRACTION_FAILED, category="document", details={"encrypted": True})
        page_count = len(reader.pages)
        if page_count > settings.document_max_pages:
            raise DocumentError(
                ErrorCode.SUMMARY_INPUT_TOO_LARGE,
                category="document",
                status_code=413,
                details={"page_count": page_count, "page_limit": settings.document_max_pages},
            )
        page_text: list[str] = []
        empty_pages = 0
        character_count = 0
        truncated = False
        for page in reader.pages:
            extracted = page.extract_text() or ""
            if not extracted.strip():
                empty_pages += 1
            remaining = settings.document_max_extracted_characters - character_count
            if remaining <= 0:
                truncated = True
                break
            page_text.append(extracted[:remaining])
            character_count += min(len(extracted), remaining)
            if len(extracted) > remaining:
                truncated = True
                break
    except DocumentError:
        raise
    except Exception as exc:
        raise DocumentError(
            ErrorCode.PDF_EXTRACTION_FAILED,
            category="document",
            message=type(exc).__name__,
            details={"format": "pdf"},
        ) from exc

    text = normalize_text("\n\n".join(page_text))
    score, classification, warnings, ocr_required = _quality(text, page_count, empty_pages)
    if truncated:
        warnings.append("Extracted text was truncated at the configured character limit.")
    return DocumentExtractionResult(
        source_path=workspace.relative(path),
        file_size=size,
        page_count=page_count,
        extraction_method="pypdf",
        text=text,
        extracted_character_count=len(text),
        estimated_word_count=len(text.split()),
        empty_page_count=empty_pages,
        warnings=warnings,
        quality_score=score,
        quality_classification=classification,
        ocr_required=ocr_required,
        summarization_safe=classification in {"good", "low"} and bool(text.strip()),
    )


def extract_text_document(workspace: Workspace, relative_path: str, settings: Settings) -> DocumentExtractionResult:
    path = workspace.safe_path(relative_path)
    if not path.is_file():
        raise DocumentError(ErrorCode.FILE_NOT_FOUND, category="document", status_code=404)
    size = path.stat().st_size
    if size > settings.document_max_pdf_bytes:
        raise DocumentError(ErrorCode.SUMMARY_INPUT_TOO_LARGE, category="document", status_code=413)
    with path.open("r", encoding="utf-8", errors="replace") as handle:
        text = normalize_text(handle.read(settings.document_max_extracted_characters + 1))
    warnings: list[str] = []
    if len(text) > settings.document_max_extracted_characters:
        text = text[:settings.document_max_extracted_characters]
        warnings.append("Input text was truncated at the configured character limit.")
    score, classification, quality_warnings, _ = _quality(text, 1, 0)
    warnings.extend(quality_warnings)
    return DocumentExtractionResult(
        source_path=workspace.relative(path), file_size=size, page_count=None,
        extraction_method="utf-8-text", text=text,
        extracted_character_count=len(text), estimated_word_count=len(text.split()),
        empty_page_count=0, warnings=warnings, quality_score=score,
        quality_classification=classification, ocr_required=False,
        summarization_safe=classification in {"good", "low"} and bool(text.strip()),
    )


def split_chunks(text: str, chunk_characters: int, max_chunks: int) -> list[str]:
    if not text.strip():
        return []
    chunks: list[str] = []
    remaining = text.strip()
    while remaining and len(chunks) < max_chunks:
        if len(remaining) <= chunk_characters:
            chunks.append(remaining)
            break
        boundary = remaining.rfind("\n\n", 0, chunk_characters)
        if boundary < chunk_characters // 2:
            boundary = remaining.rfind(". ", 0, chunk_characters)
            boundary = boundary + 1 if boundary >= chunk_characters // 2 else chunk_characters
        chunks.append(remaining[:boundary].strip())
        remaining = remaining[boundary:].strip()
    if remaining and len(chunks) == max_chunks:
        raise DocumentError(
            ErrorCode.SUMMARY_INPUT_TOO_LARGE,
            category="summary",
            status_code=413,
            details={"max_chunks": max_chunks, "chunk_characters": chunk_characters},
        )
    return chunks


def _draft_markdown(draft: SummaryDraft) -> str:
    sections: list[str] = []
    if draft.executive_summary:
        sections.extend(["## Executive Summary", "", draft.executive_summary, ""])
    if draft.key_points:
        sections.extend(["## Key Points", "", *[f"- {point}" for point in draft.key_points], ""])
    for title, value in (
        ("Methods or Approach", draft.methods_or_approach),
        ("Findings or Results", draft.findings_or_results),
        ("Limitations", draft.limitations),
    ):
        if value:
            sections.extend([f"## {title}", "", value, ""])
    if draft.important_terms:
        sections.extend(["## Important Terms", "", *[f"- {term}" for term in draft.important_terms], ""])
    return "\n".join(sections).strip()


def deterministic_summary(text: str) -> SummaryDraft:
    headings = [line for line in text.splitlines() if 2 <= len(line) <= 80 and (line.istitle() or line.rstrip(":").isupper())][:6]
    sentences = [item.strip() for item in re.split(r"(?<=[.!?])\s+", text) if len(item.strip()) >= 30]
    return SummaryDraft(
        executive_summary=" ".join(sentences[:3])[:1200] or text[:800],
        key_points=[sentence[:300] for sentence in sentences[3:8]],
        important_terms=headings,
    )


def _run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def _summary_prompt(
    text: str,
    source_label: str,
    *,
    chunk: bool,
    repair_errors: list[str] | None = None,
) -> str:
    task = (
        "Summarize this document chunk"
        if chunk
        else "Create the final structured document summary"
    )
    repair = (
        f" Correct the previous schema errors: {repair_errors[:6]}."
        if repair_errors
        else ""
    )
    return (
        f"{task} using only supplied text. Preserve names, dates, quantities, uncertainty, and limitations. "
        "Do not invent facts or citations. Use empty lists or 'Not stated' when absent. Return JSON only; "
        f"do not include reasoning.{repair}\n"
        f"Source label: {source_label}\n"
        f"Text:\n{text}"
    )


def _ollama_structured(
    provider: LocalAIProvider,
    settings: Settings,
    model: str,
    text: str,
    source_label: str,
    output_model: type[BaseModel],
    *,
    chunk: bool,
    allow_repair: bool,
) -> tuple[BaseModel, int, int, int, int]:
    requests = 0
    prompt_chars = 0
    response_chars = 0
    repairs = 0
    errors: list[str] = []
    for attempt in range(2 if allow_repair else 1):
        prompt = _summary_prompt(
            text,
            source_label,
            chunk=chunk,
            repair_errors=errors if attempt else None,
        )
        prompt_chars += len(prompt)
        requests += 1
        try:
            result = _run(provider.summarize(ProviderSummaryRequest(
                model=model,
                prompt=prompt,
                json_schema=output_model.model_json_schema(),
                keep_alive=settings.ollama_keep_alive,
                temperature=settings.ollama_temperature,
            )))
        except Exception as exc:
            raise SummaryStageError(
                exc,
                requests=requests,
                repairs=repairs,
                prompt_chars=prompt_chars,
                response_chars=response_chars,
            ) from exc
        response_chars += result.response_character_count
        try:
            from app.services.planner import _extract_json_object

            payload, _ = _extract_json_object(result.response_text)
            return (
                output_model.model_validate(payload),
                requests,
                repairs,
                prompt_chars,
                response_chars,
            )
        except Exception as exc:
            errors = [str(exc)[:600]]
            if attempt == 0 and allow_repair:
                repairs = 1
                continue
            raise SummaryStageError(
                exc,
                requests=requests,
                repairs=repairs,
                prompt_chars=prompt_chars,
                response_chars=response_chars,
            ) from exc
    raise ValueError("summary validation exhausted")


def _chunk_to_text(summary: ChunkSummary) -> str:
    return json.dumps(summary.model_dump(mode="json"), separators=(",", ":"), ensure_ascii=True)


def _structured_markdown(summary: StructuredDocumentSummary, research_style: bool) -> str:
    sections: list[str] = []
    if summary.executive_summary:
        sections.extend([
            "## Executive Summary" if research_style else "## Overview",
            "",
            summary.executive_summary,
            "",
        ])
    for title, values in (
        ("Key Points" if research_style else "Key Details", summary.key_points),
        ("Methods", summary.methods),
        ("Findings", summary.findings),
        ("Limitations" if research_style else "Risks or Limitations", summary.limitations),
        ("Decisions or Actions", summary.action_items),
        ("Open Questions", summary.open_questions),
    ):
        if values:
            sections.extend([f"## {title}", "", *[f"- {value}" for value in values], ""])
    return "\n".join(sections).strip()


def summarize_to_markdown(
    workspace: Workspace,
    args: dict[str, Any],
    settings: Settings,
    dry_run: bool,
    client: Any | None = None,
) -> ToolResult:
    started = time.perf_counter()
    source_relative = str(args["source"])
    source = workspace.safe_path(source_relative)
    source_hash_before = _streaming_hash(source)
    extraction = (
        extract_pdf(workspace, source_relative, settings)
        if source.suffix.lower() == ".pdf"
        else extract_text_document(workspace, source_relative, settings)
    )
    if not extraction.summarization_safe:
        code = ErrorCode.PDF_NO_EXTRACTABLE_TEXT if extraction.ocr_required else ErrorCode.PDF_EXTRACTION_LOW_QUALITY
        return ToolResult(
            ok=False,
            message=SAFE_DOCUMENT_MESSAGES[code],
            error_code=code,
            recoverable=False,
            data={"extraction": extraction.model_dump(exclude={"text"}), "summary_metadata": SummaryMetadata(
                mode=SummaryMode.NOT_GENERATED, extraction_quality=extraction.quality_classification,
                input_character_count=len(extraction.text), warnings=extraction.warnings,
                fallback_reason=SAFE_DOCUMENT_MESSAGES[code],
            ).model_dump(mode="json")},
        )
    estimated_tokens = (len(extraction.text) + 3) // 4
    if estimated_tokens > settings.summary_max_estimated_tokens:
        raise DocumentError(
            ErrorCode.SUMMARY_INPUT_TOO_LARGE, category="summary", status_code=413,
            details={"estimated_tokens": estimated_tokens, "token_limit": settings.summary_max_estimated_tokens},
        )
    chunks = split_chunks(extraction.text, settings.summary_chunk_characters, settings.summary_max_chunks)
    mode = SummaryMode.DETERMINISTIC_FALLBACK
    model: str | None = None
    requests = 0
    repairs = 0
    prompt_chars = 0
    response_chars = 0
    server_version: str | None = None
    fallback_reason: str | None = None
    summary_title = f"Summary: {source.name}"
    try:
        if client is None:
            raise DocumentError(ErrorCode.SUMMARY_PROVIDER_FAILED, category="summary")
        provider = client
        health = _run(provider.health_check())
        if not health.available:
            raise DocumentError(ErrorCode.OLLAMA_UNAVAILABLE, category="summary")
        server_version = health.version
        models = _run(provider.list_models())
        model = select_planning_model(
            settings.ollama_summarizer_model or settings.ollama_planner_model,
            models,
        )
        remaining_repairs = 1
        if len(chunks) == 1:
            if requests >= settings.summary_max_provider_requests:
                raise DocumentError(ErrorCode.OLLAMA_SUMMARY_BUDGET_EXCEEDED, category="summary")
            final, used, repaired, prompts, responses = _ollama_structured(
                provider, settings, model, chunks[0], workspace.relative(source),
                StructuredDocumentSummary, chunk=False,
                allow_repair=remaining_repairs > 0 and requests + 1 < settings.summary_max_provider_requests,
            )
            requests += used
            repairs += repaired
            remaining_repairs -= repaired
            prompt_chars += prompts
            response_chars += responses
            structured = StructuredDocumentSummary.model_validate(final)
        else:
            chunk_summaries: list[ChunkSummary] = []
            for index, chunk_text in enumerate(chunks, start=1):
                if requests >= settings.summary_max_provider_requests:
                    raise DocumentError(ErrorCode.OLLAMA_SUMMARY_BUDGET_EXCEEDED, category="summary")
                result, used, repaired, prompts, responses = _ollama_structured(
                    provider, settings, model, chunk_text,
                    f"{workspace.relative(source)} chunk {index}/{len(chunks)}",
                    ChunkSummary, chunk=True,
                    allow_repair=remaining_repairs > 0 and requests + 1 < settings.summary_max_provider_requests,
                )
                requests += used
                repairs += repaired
                remaining_repairs -= repaired
                prompt_chars += prompts
                response_chars += responses
                chunk_summaries.append(ChunkSummary.model_validate(result))
            combined = "\n".join(_chunk_to_text(item) for item in chunk_summaries)
            if len(combined) > settings.summary_max_combination_characters:
                combined = combined[:settings.summary_max_combination_characters]
                extraction.warnings.append("Chunk summaries were bounded before final combination.")
            if requests >= settings.summary_max_provider_requests:
                raise DocumentError(ErrorCode.OLLAMA_SUMMARY_BUDGET_EXCEEDED, category="summary")
            final, used, repaired, prompts, responses = _ollama_structured(
                provider, settings, model, combined, workspace.relative(source),
                StructuredDocumentSummary, chunk=False,
                allow_repair=remaining_repairs > 0 and requests + 1 < settings.summary_max_provider_requests,
            )
            requests += used
            repairs += repaired
            prompt_chars += prompts
            response_chars += responses
            structured = StructuredDocumentSummary.model_validate(final)
        summary_title = structured.title or source.name
        body = _structured_markdown(
            structured,
            source.suffix.lower() == ".pdf"
            and any(term in extraction.text.casefold() for term in ("abstract", "methods", "results")),
        )
        mode = SummaryMode.OLLAMA
    except Exception as exc:
        cause = exc
        if isinstance(exc, SummaryStageError):
            requests += exc.requests
            repairs += exc.repairs
            prompt_chars += exc.prompt_chars
            response_chars += exc.response_chars
            cause = exc.cause
        if not settings.summary_deterministic_fallback:
            return ToolResult(
                ok=False, message="A summary could not be generated safely.",
                error_code=ErrorCode.SUMMARY_PROVIDER_FAILED,
                recoverable=True, retryable=True,
                data={"extraction": extraction.model_dump(exclude={"text"}), "summary_metadata": SummaryMetadata(
                    mode=SummaryMode.NOT_GENERATED, model=model,
                    chunk_count=len(chunks), provider_request_count=requests,
                    input_character_count=len(extraction.text), extraction_quality=extraction.quality_classification,
                    warnings=extraction.warnings, fallback_reason="Provider unavailable and fallback disabled.",
                ).model_dump(mode="json")},
            )
        if isinstance(cause, OllamaProviderError):
            fallback_reason = f"Local model unavailable: {cause.code.value}."
        elif isinstance(cause, DocumentError):
            fallback_reason = "Local summarization was unavailable or exceeded its safe request budget."
        else:
            fallback_reason = "Local summary output did not pass validation."
        draft = deterministic_summary(extraction.text)
        body = _draft_markdown(draft)
    if not body.strip():
        return ToolResult(ok=False, message="The source did not contain enough meaningful text for a summary.", error_code=ErrorCode.PDF_NO_EXTRACTABLE_TEXT)
    generated_at = datetime.now(timezone.utc).isoformat()
    generated_by = (
        f"Local: {model}"
        if mode == SummaryMode.OLLAMA
        else "Deterministic fallback"
    )
    markdown = "\n".join([
        f"# {summary_title}", "",
        f"> Generated by: {generated_by}",
        f"> Source: {workspace.relative(source)}",
        f"> Generated at: {generated_at}",
        f"> Extraction quality: {extraction.quality_classification}", "",
        body, "", "## Source Information", "",
        f"- Pages: {extraction.page_count if extraction.page_count is not None else 'Not applicable'}",
        f"- Extracted words: {extraction.estimated_word_count}",
        f"- Summarization mode: {mode.value}",
        f"- Model: {model or 'Not applicable'}",
        f"- Warnings: {'; '.join(extraction.warnings) if extraction.warnings else 'None'}", "",
    ])
    if len(markdown) > settings.summary_max_output_characters:
        markdown = markdown[:settings.summary_max_output_characters].rstrip() + "\n\n> Output truncated at the configured safe limit.\n"
        extraction.warnings.append("Summary output was truncated at the configured character limit.")
    metadata = SummaryMetadata(
        mode=mode, model=model, provider="ollama" if mode == SummaryMode.OLLAMA else "deterministic",
        server_version=server_version, source_path=workspace.relative(source),
        source_sha256=source_hash_before, source_page_count=extraction.page_count,
        extracted_characters=extraction.extracted_character_count,
        estimated_words=extraction.estimated_word_count,
        extraction_method=extraction.extraction_method,
        ocr_required=extraction.ocr_required,
        chunk_count=len(chunks), provider_request_count=requests, repair_count=repairs,
        prompt_character_count=prompt_chars, response_character_count=response_chars,
        input_character_count=len(extraction.text), output_character_count=len(markdown),
        duration_ms=max(0, int((time.perf_counter() - started) * 1000)),
        extraction_quality=extraction.quality_classification, warnings=extraction.warnings,
        fallback_reason=fallback_reason,
        generated_at=datetime.fromisoformat(generated_at),
    )
    output = workspace.safe_path(str(args.get("output", "summary.md")))
    created_folders: list[str] = []
    current = output.parent
    while current != workspace.root and workspace.root in current.parents and not current.exists():
        created_folders.append(workspace.relative(current))
        current = current.parent
    data = {
        "summary": markdown,
        "output": workspace.relative(output),
        "extraction": extraction.model_dump(exclude={"text"}),
        "summary_metadata": metadata.model_dump(mode="json"),
    }
    if dry_run:
        return ToolResult(ok=True, message=f"Would write {mode.value} summary to {workspace.relative(output)}", data=data)
    expected_source_hash = args.get("_expected_source_sha256") or source_hash_before
    if (
        expected_source_hash
        and (source.is_symlink() or not source.is_file() or _streaming_hash(source) != expected_source_hash)
    ):
        raise AppError(
            ErrorCode.SOURCE_STATE_CHANGED,
            category="precondition",
            details={
                "relative_path": workspace.relative(source),
                "reason": "source_changed_during_document_processing",
            },
            recoverable=True,
        )
    atomic_write_text(output, markdown)
    data["created_files"] = [workspace.relative(output)]
    data["created_folders"] = created_folders
    return ToolResult(ok=True, message=f"Wrote {mode.value} summary to {workspace.relative(output)}", data=data)


def _unique_output(path: Path) -> Path:
    if not path.exists():
        return path
    for index in range(1, 10_000):
        candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
        if not candidate.exists():
            return candidate
    raise FileExistsError(path.name)


SAFE_DOCUMENT_MESSAGES = {
    ErrorCode.PDF_NO_EXTRACTABLE_TEXT: "This PDF contains no extractable text. It may be scanned or image-only and require OCR.",
    ErrorCode.PDF_EXTRACTION_LOW_QUALITY: "The extracted text is too low quality for a reliable summary.",
}
