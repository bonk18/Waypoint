from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ToolArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class FolderArguments(ToolArguments):
    path: str = "."


class CreateFolderArguments(ToolArguments):
    path: str


class MoveArguments(ToolArguments):
    source: str
    destination: str


class RenameArguments(ToolArguments):
    source: str
    new_name: str

    @field_validator("new_name")
    @classmethod
    def filename_only(cls, value: str) -> str:
        from pathlib import Path

        if Path(value).name != value or Path(value).is_absolute():
            raise ValueError("new_name must be a filename only")
        return value


class SortArguments(ToolArguments):
    path: str = "."
    extensions: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("extensions")
    @classmethod
    def normalize_extensions(cls, values: list[str]) -> list[str]:
        return [value.lower() if value.startswith(".") else f".{value.lower()}" for value in values]


class DuplicateArguments(SortArguments):
    pass


class ZipArguments(ToolArguments):
    output: str
    sources: list[str] = Field(min_length=1, max_length=200)
    exclude: list[str] = Field(default_factory=list, max_length=200)


class PathArguments(ToolArguments):
    path: str


class WriteTextArguments(PathArguments):
    content: str = ""


class SummarizeArguments(ToolArguments):
    source: str
    output: str = "summary.md"


class ReportArguments(ToolArguments):
    output: str = "completion_report.md"
    content: str | None = None
