from functools import lru_cache
import ipaddress
import re
from urllib.parse import urlsplit

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables."""

    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_planner_model: str = ""
    ollama_summarizer_model: str = ""
    ollama_request_timeout_seconds: float = Field(default=120.0, ge=5, le=600)
    ollama_connect_timeout_seconds: float = Field(default=5.0, ge=0.25, le=30)
    ollama_keep_alive: str = "10m"
    ollama_temperature: float = Field(default=0, ge=0, le=2)
    ollama_max_plan_steps: int = Field(default=20, ge=1, le=40)
    ollama_enabled: bool = True
    ollama_allow_remote: bool = False
    deterministic_fallback_enabled: bool = True
    database_url: str = "sqlite:///./workflow_history.db"
    api_max_request_bytes: int = Field(default=2 * 1024 * 1024, ge=64 * 1024, le=16 * 1024 * 1024)
    workspace_trash_name: str = "Trash"
    use_mock_planner: bool = False
    document_max_pdf_bytes: int = Field(default=25 * 1024 * 1024, ge=1024)
    document_max_pages: int = Field(default=100, ge=1, le=2000)
    document_max_extracted_characters: int = Field(default=120_000, ge=1000)
    summary_chunk_characters: int = Field(default=12_000, ge=500)
    summary_max_estimated_tokens: int = Field(default=30_000, ge=250)
    summary_max_chunks: int = Field(default=8, ge=1, le=50)
    summary_max_provider_requests: int = Field(default=9, ge=1, le=60)
    summary_max_combination_characters: int = Field(default=40_000, ge=1000)
    summary_max_output_characters: int = Field(default=20_000, ge=1000)
    summary_deterministic_fallback: bool = True

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    @field_validator("ollama_planner_model", "ollama_summarizer_model")
    @classmethod
    def validate_model_name(cls, value: str) -> str:
        value = value.strip()
        if len(value) > 200 or any(ord(character) < 32 for character in value):
            raise ValueError("OLLAMA_PLANNER_MODEL must be a short printable model name")
        return value

    @field_validator("ollama_keep_alive")
    @classmethod
    def validate_keep_alive(cls, value: str) -> str:
        value = value.strip()
        if not re.fullmatch(r"(?:-1|0|\d+(?:ms|s|m|h))", value):
            raise ValueError("OLLAMA_KEEP_ALIVE must be 0, -1, or a bounded duration such as 10m")
        return value

    @field_validator("ollama_base_url")
    @classmethod
    def validate_ollama_url(cls, value: str) -> str:
        parsed = urlsplit(value.rstrip("/"))
        if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.path not in {"", "/"}:
            raise ValueError("OLLAMA_BASE_URL must be an HTTP(S) origin without a path")
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("OLLAMA_BASE_URL cannot contain credentials, query values, or fragments")
        return value.rstrip("/")

    @model_validator(mode="after")
    def require_local_ollama_by_default(self) -> "Settings":
        host = urlsplit(self.ollama_base_url).hostname or ""
        local = host == "localhost"
        if not local:
            try:
                local = ipaddress.ip_address(host).is_loopback
            except ValueError:
                local = False
        if not local and not self.ollama_allow_remote:
            raise ValueError("Remote Ollama URLs require OLLAMA_ALLOW_REMOTE=true")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
