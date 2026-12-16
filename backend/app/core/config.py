"""Central configuration. All settings come from environment variables (prefix-free) or backend/.env.

Secrets (API keys, JWT secret) are read from the environment only and are never stored in the database.
"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
REPO_DIR = BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=str(BACKEND_DIR / ".env"), extra="ignore")

    app_name: str = "Meridian Execution Platform"
    environment: str = Field(default="development", description="development | test | production")

    # Persistence. SQLite is the local-development fallback; PostgreSQL is the primary target.
    database_url: str = f"sqlite:///{(BACKEND_DIR / 'data' / 'platform.db').as_posix()}"
    object_storage_dir: str = str(BACKEND_DIR / "data" / "objects")
    # Optional S3/MinIO (when set, files go to S3-compatible storage instead of the local directory).
    s3_endpoint_url: str | None = None
    s3_bucket: str | None = None
    s3_access_key_id: str | None = None
    s3_secret_access_key: str | None = None

    # Vector retrieval: "sql" (built-in, stores vectors next to chunks) or "qdrant".
    vector_backend: str = "sql"
    qdrant_url: str | None = None
    # Optional Redis (used only for health reporting / future rate limiting; the run queue is DB-backed).
    redis_url: str | None = None

    # Security
    jwt_secret: str = Field(default="dev-only-insecure-secret-change-me", min_length=16)
    jwt_ttl_minutes: int = 12 * 60
    seed_password: str = "ChangeMe!123"
    max_upload_bytes: int = 15 * 1024 * 1024
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # Models. Keys are read from env only. Missing keys disable the profile with a clear error.
    anthropic_api_key: str | None = None
    openai_compat_base_url: str | None = None  # e.g. a vLLM server: http://localhost:8001/v1
    openai_compat_api_key: str | None = None
    openai_compat_model: str | None = None
    # Hosted OpenAI-compatible API (e.g. Groq). A third-party service: approved up to CONFIDENTIAL only.
    hosted_llm_base_url: str = "https://api.groq.com/openai/v1"
    hosted_llm_api_key: str | None = None
    hosted_llm_model: str = "openai/gpt-oss-120b"
    allow_deterministic_provider: bool = True

    # Runtime
    run_worker_in_api: bool = True  # start the background run worker inside the API process
    worker_poll_seconds: float = 0.5
    worker_threads: int = 4
    seed_on_startup: bool = True  # idempotent: creates demo org/users/collections/sandbox catalog if missing
    log_level: str = "INFO"

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def cors_origin_list(self) -> list[str]:
        return [o.strip() for o in self.cors_origins.split(",") if o.strip()]

    @model_validator(mode="after")
    def _production_guards(self) -> "Settings":
        if self.environment == "production":
            if self.jwt_secret.startswith("dev-only"):
                raise ValueError("JWT_SECRET must be set in production")
            if self.seed_password == "ChangeMe!123":
                raise ValueError("SEED_PASSWORD must be changed (or seeding disabled) in production")
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
