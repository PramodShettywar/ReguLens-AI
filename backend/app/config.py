"""Application configuration, read exclusively from environment variables / .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[2]

LLMProvider = Literal["demo", "openai", "anthropic", "google", "ollama"]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(REPO_ROOT / ".env", ".env"), env_prefix="REGULENS_", extra="ignore"
    )

    environment: Literal["development", "production", "test"] = "development"
    data_dir: Path = REPO_ROOT / "data"
    database_url: str = ""  # empty -> SQLite file inside data_dir
    cors_origins: str = "http://localhost:5173,http://localhost:8080"

    # Access control: "name:key:role" entries, comma separated. Empty = single local admin.
    api_keys: SecretStr = SecretStr("")
    rate_limit_per_minute: int = 120
    expensive_rate_limit_per_minute: int = 20

    # Uploads
    max_upload_mb: int = 10
    max_pdf_pages: int = 600
    max_question_chars: int = 2000

    # Ingestion
    fetch_delay_seconds: float = 45.0
    refetch_after_hours: float = 20.0  # sources checked more recently are not requested again
    fetch_timeout_seconds: float = 60.0
    fetch_max_mb: int = 40
    user_agent: str = "ReguLensAI-research/1.0 (educational regulatory research tool)"
    # rbidocs.rbi.org.in (the PDF host) is left out on purpose: it answers automated
    # requests with a human-verification page, so its PDFs are linked, never fetched.
    allowed_source_hosts: str = "www.rbi.org.in,rbi.org.in,website.rbi.org.in"

    # Retrieval
    embedding_backend: Literal["minilm", "hashing"] = "minilm"
    reranker_backend: Literal["cross-encoder", "feature", "none"] = "cross-encoder"

    # LLM (keys use the providers' conventional variable names)
    llm_provider: LLMProvider = "demo"
    llm_model: str = ""
    llm_timeout_seconds: float = 120.0
    ollama_base_url: str = "http://localhost:11434"
    openai_api_key: SecretStr | None = Field(default=None, validation_alias="OPENAI_API_KEY")
    openai_base_url: str | None = Field(default=None, validation_alias="OPENAI_BASE_URL")
    anthropic_api_key: SecretStr | None = Field(default=None, validation_alias="ANTHROPIC_API_KEY")
    google_api_key: SecretStr | None = Field(default=None, validation_alias="GOOGLE_API_KEY")

    @property
    def sqlalchemy_url(self) -> str:
        if self.database_url:
            # Accept the common "postgresql://" form and route it to psycopg 3.
            return self.database_url.replace("postgresql://", "postgresql+psycopg://", 1)
        return f"sqlite:///{self.data_dir / 'regulens.db'}"

    @property
    def source_hosts(self) -> set[str]:
        return {h.strip().lower() for h in self.allowed_source_hosts.split(",") if h.strip()}

    def subdir(self, name: str) -> Path:
        path = self.data_dir / name
        path.mkdir(parents=True, exist_ok=True)
        return path


@lru_cache
def get_settings() -> Settings:
    return Settings()
