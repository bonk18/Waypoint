from __future__ import annotations

from app.models.schemas import ToolName, WorkflowTemplate


TEMPLATES: tuple[WorkflowTemplate, ...] = (
    WorkflowTemplate(
        id="clean-downloads",
        name="Clean Downloads",
        description="Group loose files, quarantine duplicate copies, and leave a clear report.",
        category="Organization",
        icon="sparkles",
        default_instruction="Organize this folder by file type, move duplicate files into Trash, and generate a completion report.",
        supported_tools=[ToolName.SORT_BY_EXTENSION, ToolName.DETECT_DUPLICATES, ToolName.MOVE_DUPLICATES_TO_TRASH, ToolName.GENERATE_REPORT],
        risk_level="medium",
        requires_confirmation=True,
        expected_outputs=["report.md"],
        expected_actions=["Sort files by extension", "Move duplicate copies to Trash", "Generate a completion report"],
    ),
    WorkflowTemplate(
        id="research-paper-organizer",
        name="Research Paper Organizer",
        description="Group research PDFs and summarize the largest paper for quick review.",
        category="Research",
        icon="book-open",
        default_instruction="Organize PDF research papers, identify the largest PDF, summarize it into summary.md, and create a report.",
        supported_tools=[ToolName.SORT_BY_EXTENSION, ToolName.EXTRACT_PDF_TEXT, ToolName.SUMMARIZE_DOCUMENT, ToolName.GENERATE_REPORT],
        risk_level="medium",
        requires_confirmation=True,
        expected_outputs=["summary.md", "report.md"],
        expected_actions=["Group files by extension", "Summarize the largest PDF", "Generate a completion report"],
    ),
    WorkflowTemplate(
        id="archive-project",
        name="Archive Project",
        description="Create a portable ZIP snapshot while excluding disposable workspace content.",
        category="Backup",
        icon="archive",
        default_instruction="Create a ZIP archive of this project while excluding temporary files, build artifacts, and the workspace Trash folder.",
        supported_tools=[ToolName.LIST_FILES, ToolName.CREATE_ZIP, ToolName.GENERATE_REPORT],
        risk_level="low",
        requires_confirmation=False,
        expected_outputs=["project_archive.zip", "report.md"],
        expected_actions=["Inspect project files", "Create a ZIP archive", "Generate a completion report"],
    ),
    WorkflowTemplate(
        id="organize-images",
        name="Organize Images",
        description="Preserve originals by copying image files into an organized collection.",
        category="Media",
        icon="image",
        default_instruction="Organize images by file type and creation date, preserve the original files, and generate a report.",
        supported_tools=[ToolName.LIST_FILES, ToolName.COPY_FILE, ToolName.CREATE_FOLDER, ToolName.GENERATE_REPORT],
        risk_level="low",
        requires_confirmation=False,
        expected_outputs=["Organized Images/", "report.md"],
        expected_actions=["Inspect image files", "Copy images without changing originals", "Generate a completion report"],
    ),
    WorkflowTemplate(
        id="invoice-organizer",
        name="Invoice Organizer",
        description="Collect likely invoices using predictable filename and extension rules.",
        category="Finance",
        icon="receipt",
        default_instruction="Find likely invoice documents, move them into an Invoices folder, and generate a report.",
        supported_tools=[ToolName.LIST_FILES, ToolName.CREATE_FOLDER, ToolName.MOVE_FILE, ToolName.GENERATE_REPORT],
        risk_level="medium",
        requires_confirmation=True,
        expected_outputs=["Invoices/", "report.md"],
        expected_actions=["Find filenames containing invoice, bill, or receipt", "Move likely matches to Invoices", "Report uncertain classifications"],
    ),
)


def list_templates() -> list[WorkflowTemplate]:
    return list(TEMPLATES)


def get_template(template_id: str) -> WorkflowTemplate | None:
    return next((template for template in TEMPLATES if template.id == template_id), None)
