from app.api.routes import template_detail, templates
from app.services.templates import get_template, list_templates


def test_template_listing_contains_required_templates() -> None:
    templates = list_templates()
    assert len(templates) >= 5
    assert {template.id for template in templates} >= {
        "clean-downloads", "research-paper-organizer", "archive-project", "organize-images", "invoice-organizer"
    }


def test_template_api_and_selection() -> None:
    assert len(templates()) >= 5
    selected = template_detail("clean-downloads")
    assert selected.default_instruction == get_template("clean-downloads").default_instruction  # type: ignore[union-attr]
