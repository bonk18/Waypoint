from __future__ import annotations

import base64
import hashlib
import json
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEMO_DIRECTORY_NAME = "demo_workspace"
DEFAULT_WORKSPACE = PROJECT_ROOT / DEMO_DIRECTORY_NAME
MARKER_NAME = ".desktop_agent_demo_workspace"
MANIFEST_NAME = ".demo_workspace_manifest.json"
BEFORE_NAME = "BEFORE.md"
GENERATOR_VERSION = 1


DUPLICATE_GROUPS = {
    "notes": ["notes.txt", "notes_copy.txt"],
    "invoice-july": ["invoice_july.pdf", "duplicates/invoice_july_copy.pdf"],
    "chart-image": ["images/chart.png", "nested/images/chart_copy.png"],
}


@dataclass(frozen=True)
class FileMetadata:
    category: str
    touched_by: tuple[str, ...] = ()
    remain_untouched: bool = False
    duplicate_group: str | None = None


FILE_METADATA: dict[str, FileMetadata] = {
    "notes.txt": FileMetadata("text", ("clean-downloads",), duplicate_group="notes"),
    "notes_copy.txt": FileMetadata("text", ("clean-downloads",), duplicate_group="notes"),
    "README_draft.md": FileMetadata("markdown", ("clean-downloads",)),
    "project_data.json": FileMetadata("data", ("clean-downloads",)),
    "metrics.csv": FileMetadata("data", ("clean-downloads",)),
    "paper_alpha.pdf": FileMetadata("research-pdf", ("clean-downloads", "research-paper-organizer")),
    "paper_largest.pdf": FileMetadata("research-pdf", ("clean-downloads", "research-paper-organizer")),
    "malformed_synthetic.pdf": FileMetadata("malformed-pdf", ("clean-downloads", "research-paper-organizer")),
    "invoice_july.pdf": FileMetadata("invoice", ("clean-downloads", "invoice-organizer"), duplicate_group="invoice-july"),
    "duplicates/invoice_july_copy.pdf": FileMetadata("invoice-duplicate", ("clean-downloads", "invoice-organizer"), duplicate_group="invoice-july"),
    "invoices/invoice_august.txt": FileMetadata("invoice", ("invoice-organizer",)),
    "images/chart.png": FileMetadata("image", ("clean-downloads",), duplicate_group="chart-image"),
    "nested/images/chart_copy.png": FileMetadata("image-duplicate", ("clean-downloads",), duplicate_group="chart-image"),
    "images/photo.gif": FileMetadata("image", ("clean-downloads",)),
    "images/diagram.svg": FileMetadata("image", ("clean-downloads",)),
    "archives/old_export.zip": FileMetadata("archive", ("archive-project",)),
    "temp/session.tmp": FileMetadata("temporary", (), True),
    "build/app.bundle.js": FileMetadata("build-artifact", (), True),
    "dist/index.html": FileMetadata("build-artifact", (), True),
    "__pycache__/cache.pyc": FileMetadata("build-artifact", (), True),
    "untouched/keep_me.txt": FileMetadata("untouched", (), True),
    "untouched/statement_maybe.txt": FileMetadata("uncertain-invoice", (), True),
    "nested/reference/reference.json": FileMetadata("nested-data", (), True),
    "Trash/preexisting_trash.txt": FileMetadata("trash", (), True),
    MARKER_NAME: FileMetadata("metadata", (), True),
    BEFORE_NAME: FileMetadata("metadata"),
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _pdf_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def synthetic_pdf(title: str, sections: list[tuple[str, str]], repeat_results: int = 1) -> bytes:
    """Build a deterministic, extractable PDF using only core PDF text objects."""
    lines = [title, ""]
    for heading, body in sections:
        lines.extend([heading, *body.splitlines(), ""])
        if heading == "Results" and repeat_results > 1:
            for index in range(1, repeat_results):
                lines.append(f"Replication note {index}: {body}")
    pages = [lines[index:index + 42] for index in range(0, len(lines), 42)]
    page_object_ids = [4 + index * 2 for index in range(len(pages))]
    objects: list[bytes] = []
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{object_id} 0 R" for object_id in page_object_ids)
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode("ascii"))
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for page, page_id in zip(pages, page_object_ids, strict=True):
        content_id = page_id + 1
        page_object = f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        content_lines = ["BT", "/F1 11 Tf", "72 750 Td", "14 TL"]
        content_lines.extend(f"({_pdf_escape(line[:105])}) Tj T*" for line in page)
        content_lines.append("ET")
        content = "\n".join(content_lines).encode("ascii")
        objects.append(page_object.encode("ascii"))
        objects.append(f"<< /Length {len(content)} >>\nstream\n".encode("ascii") + content + b"\nendstream")
    output = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets = [0]
    for index, obj in enumerate(objects, start=1):
        offsets.append(len(output))
        output.extend(f"{index} 0 obj\n".encode("ascii"))
        output.extend(obj)
        output.extend(b"\nendobj\n")
    xref = len(output)
    output.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    output.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        output.extend(f"{offset:010d} 00000 n \n".encode("ascii"))
    output.extend(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode("ascii"))
    return bytes(output)


def _deterministic_zip() -> bytes:
    from io import BytesIO

    buffer = BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        info = zipfile.ZipInfo("archived_note.txt", date_time=(2024, 1, 1, 0, 0, 0))
        info.compress_type = zipfile.ZIP_DEFLATED
        archive.writestr(info, "Synthetic archived content for the desktop agent demo.\n")
    return buffer.getvalue()


def _write(root: Path, relative: str, content: str | bytes) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")


def _payloads() -> dict[str, str | bytes]:
    research_sections = [
        ("Abstract", "This synthetic study evaluates deterministic file organization for safe local workflow agents."),
        ("Methods", "We generated fixed documents, computed SHA-256 hashes, and measured restoration after reverse-order undo."),
        ("Results", "All tracked non-Trash paths were restored without overwriting user-created data."),
        ("Limitations", "The fixture is synthetic, small, and does not represent real scientific evidence."),
    ]
    large_sections = [
        ("Abstract", "This larger synthetic paper studies reproducible desktop workflow demonstrations using typed local tools."),
        ("Methods", "The method creates stable PDFs, invoices, images, duplicate groups, manifests, and controlled build artifacts."),
        ("Results", "Repeated trials produce identical relevant hashes and deterministic largest-PDF selection."),
        ("Limitations", "The benchmark favors clarity and safety over filesystem scale or semantic document complexity."),
    ]
    invoice_pdf = synthetic_pdf("Synthetic Invoice July", [
        ("Invoice", "Invoice number: DEMO-2024-07\nAmount: 125.00 demo credits\nStatus: Paid\nThis is not a real invoice."),
    ])
    chart_png = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
    return {
        MARKER_NAME: "Generated by scripts/create_demo_workspace.py. Safe reset target.\n",
        "notes.txt": "Synthetic meeting notes\n- review duplicate handling\n- verify undo hashes\n",
        "notes_copy.txt": "Synthetic meeting notes\n- review duplicate handling\n- verify undo hashes\n",
        "README_draft.md": "# Draft Project Notes\n\nSynthetic markdown content for category sorting.\n",
        "project_data.json": json.dumps({"project": "demo", "safe": True, "records": 3}, sort_keys=True, indent=2) + "\n",
        "metrics.csv": "metric,value\nfiles,24\nduplicate_groups,3\n",
        "paper_alpha.pdf": synthetic_pdf("Synthetic Research Paper Alpha", research_sections),
        "paper_largest.pdf": synthetic_pdf("Synthetic Research Paper: Reproducible Workflow Evaluation", large_sections, repeat_results=24),
        "malformed_synthetic.pdf": b"%PDF synthetic malformed fixture - intentionally unreadable\n",
        "invoice_july.pdf": invoice_pdf,
        "duplicates/invoice_july_copy.pdf": invoice_pdf,
        "invoices/invoice_august.txt": "SYNTHETIC INVOICE\nInvoice: DEMO-2024-08\nAmount: 80 demo credits\nNot a real invoice.\n",
        "images/chart.png": chart_png,
        "nested/images/chart_copy.png": chart_png,
        "images/photo.gif": base64.b64decode("R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=="),
        "images/diagram.svg": "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"120\" height=\"60\"><rect width=\"120\" height=\"60\" fill=\"#1e5b44\"/><text x=\"12\" y=\"35\" fill=\"white\">Synthetic</text></svg>\n",
        "archives/old_export.zip": _deterministic_zip(),
        "temp/session.tmp": "temporary synthetic session data\n",
        "build/app.bundle.js": "// synthetic build output\nconsole.log('demo');\n",
        "dist/index.html": "<!doctype html><title>Synthetic build artifact</title>\n",
        "__pycache__/cache.pyc": b"SYNTHETIC-PYC-NOT-EXECUTABLE\n",
        "untouched/keep_me.txt": "This synthetic file must remain untouched by all demo scenarios.\n",
        "untouched/statement_maybe.txt": "Uncertain finance-like note. It is not confidently classified as an invoice.\n",
        "nested/reference/reference.json": "{\"kind\": \"synthetic-reference\", \"touch\": false}\n",
        "Trash/preexisting_trash.txt": "Pre-existing Trash artifact; archive workflows must exclude it.\n",
    }


def _tree_lines(root: Path) -> list[str]:
    lines: list[str] = []
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        relative = path.relative_to(root).as_posix()
        if relative == MANIFEST_NAME:
            continue
        lines.append(f"- `{relative}{'/' if path.is_dir() else ''}`")
    return lines


def _before_markdown(root: Path) -> str:
    return "\n".join([
        "# Demo Workspace Before State",
        "",
        "This workspace contains only deterministic synthetic data.",
        "",
        "## Initial Structure",
        "",
        *_tree_lines(root),
        "",
        "## Known Duplicates",
        "",
        *[f"- **{group}**: " + ", ".join(f"`{path}`" for path in paths) for group, paths in DUPLICATE_GROUPS.items()],
        "",
        "## Expected Invoices",
        "",
        "- `invoice_july.pdf`",
        "- `duplicates/invoice_july_copy.pdf`",
        "- `invoices/invoice_august.txt`",
        "- `untouched/statement_maybe.txt` is intentionally uncertain and must remain untouched.",
        "",
        "## Expected Research PDFs",
        "",
        "- `paper_alpha.pdf`",
        "- `paper_largest.pdf` is deterministically the largest valid PDF.",
        "- `malformed_synthetic.pdf` is intentionally unreadable.",
        "",
        "## Untouched Content",
        "",
        "Build artifacts, temporary files, nested reference data, pre-existing Trash, and files under `untouched/` should remain unchanged unless a scenario explicitly says otherwise.",
        "",
        "## Suggested Instructions",
        "",
        "1. Organize this folder by file type, move duplicate files into Trash, and generate a completion report.",
        "2. Organize PDF research papers, identify the largest PDF, summarize it into summary.md, and create a report.",
        "3. Find likely invoice documents, move them into an Invoices folder, and generate a report.",
        "4. Create a ZIP archive while excluding temporary files, build artifacts, and Trash.",
        "",
    ])


def build_manifest(root: Path) -> dict[str, Any]:
    duplicate_by_path = {path: group for group, paths in DUPLICATE_GROUPS.items() for path in paths}
    entries: list[dict[str, Any]] = []
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        relative = path.relative_to(root).as_posix()
        if relative == MANIFEST_NAME:
            continue
        metadata = FILE_METADATA.get(relative, FileMetadata("directory" if path.is_dir() else "other"))
        entry: dict[str, Any] = {
            "path": relative,
            "entry_type": "directory" if path.is_dir() else "file",
            "expected_category": metadata.category,
            "touched_by": list(metadata.touched_by),
            "remain_untouched": metadata.remain_untouched,
            "duplicate_group": duplicate_by_path.get(relative, metadata.duplicate_group),
        }
        if path.is_file():
            entry.update({"size": path.stat().st_size, "sha256": sha256(path)})
        entries.append(entry)
    return {
        "generator_version": GENERATOR_VERSION,
        "workspace_name": DEMO_DIRECTORY_NAME,
        "manifest_excludes": [MANIFEST_NAME],
        "duplicate_groups": DUPLICATE_GROUPS,
        "entries": entries,
    }


def generate_workspace(root: Path = DEFAULT_WORKSPACE) -> Path:
    root = root.resolve()
    if root.exists() and any(root.iterdir()):
        if not (root / MARKER_NAME).is_file():
            raise ValueError(f"Refusing generation into non-empty unmarked directory: {root}")
        shutil.rmtree(root)
    root.mkdir(parents=True, exist_ok=True)
    for relative, content in _payloads().items():
        _write(root, relative, content)
    _write(root, BEFORE_NAME, _before_markdown(root))
    manifest = build_manifest(root)
    _write(root, MANIFEST_NAME, json.dumps(manifest, sort_keys=True, indent=2) + "\n")
    return root


def validate_reset_target(root: Path) -> Path:
    resolved = root.resolve()
    if resolved.name != DEMO_DIRECTORY_NAME:
        raise ValueError(f"Refusing reset: target directory must be named {DEMO_DIRECTORY_NAME}")
    if resolved == Path(resolved.anchor) or resolved == Path.home().resolve():
        raise ValueError("Refusing reset of a broad or home directory")
    if resolved.exists() and not (resolved / MARKER_NAME).is_file():
        raise ValueError(f"Refusing reset: marker {MARKER_NAME} is missing")
    return resolved


def reset_workspace(root: Path = DEFAULT_WORKSPACE) -> Path:
    resolved = validate_reset_target(root)
    if resolved.exists():
        shutil.rmtree(resolved)
    return generate_workspace(resolved)


def load_manifest(root: Path) -> dict[str, Any]:
    return json.loads((root / MANIFEST_NAME).read_text(encoding="utf-8"))
