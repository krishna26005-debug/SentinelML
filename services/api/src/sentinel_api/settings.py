from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

REPO_ROOT = Path(__file__).resolve().parents[4]
DEFAULT_SECRET = "change-me-local-only"


class Settings(BaseSettings):
    """Environment configuration. See .env.example for documented placeholders."""

    model_config = SettingsConfigDict(env_prefix="SENTINEL_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://sentinel:sentinel-local-only@127.0.0.1:55432/sentinel"
    # local: loopback demo, no login, every visitor acts as a local operator+approver.
    # private: login required, roles enforced server-side.
    # showcase: public read-only; every mutation (including job submission) is refused server-side.
    mode: Literal["local", "private", "showcase"] = "local"
    secret_key: str = DEFAULT_SECRET
    artifact_dir: Path = REPO_ROOT / "data" / "artifacts"
    results_dir: Path = REPO_ROOT / "results"
    configs_dir: Path = REPO_ROOT / "configs"
    allowed_origins: str = "http://127.0.0.1:3000,http://localhost:3000"
    max_batch_records: int = 5000
    max_body_bytes: int = 8 * 1024 * 1024
    session_cookie: str = "sentinel_session"
    session_max_age_s: int = 12 * 3600
    bootstrap_admin_email: str = ""
    bootstrap_admin_password: str = ""
    worker_lease_s: int = 30
    worker_concurrency: int = 2
    local_llm_url: str = ""  # optional Ollama-compatible endpoint; empty = disabled
    local_llm_model: str = "llama3.2:3b"
    audit_retention_days: int = 365

    @model_validator(mode="after")
    def _real_secret_outside_local(self) -> Settings:
        # private and showcase servers are reachable by others: the placeholder key would let anyone forge sessions
        if self.mode != "local" and (self.secret_key == DEFAULT_SECRET or len(self.secret_key) < 32):
            raise ValueError(
                f"SENTINEL_SECRET_KEY must be set to a random value of at least 32 characters in {self.mode} mode"
            )
        return self

    @property
    def origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
