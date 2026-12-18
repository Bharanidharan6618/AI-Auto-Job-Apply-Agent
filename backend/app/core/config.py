from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ENV_FILE = Path(__file__).resolve().parents[2] / ".env"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        extra="ignore",
        hide_input_in_errors=True,  # keeps secrets out of error messages
    )

    app_name: str = "AI Auto Job Apply Agent"
    app_version: str = "0.1.0"
    environment: Literal["development", "testing", "production"] = "development"

    # No defaults: these must be provided
    database_url: SecretStr
    gemini_api_key: SecretStr = Field(min_length=1)
    gemini_model: str = Field(min_length=1)
    jwt_secret_key: SecretStr = Field(min_length=32)

    adzuna_app_id: SecretStr | None = None
    adzuna_app_key: SecretStr | None = None
    adzuna_country: str = Field(default="in", pattern=r"^[a-z]{2}$")
    job_fetch_timeout_seconds: int = Field(default=10, gt=0, le=60)

    jwt_expire_minutes: int = Field(default=30, gt=0)
    max_resume_size_mb: int = Field(default=5, gt=0, le=10)
    upload_dir: Path = ENV_FILE.parent / "storage" / "resumes"
    rate_limit_per_minute: int = Field(default=60, gt=0)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    cors_origins: list[str] = ["http://localhost:5173", "http://localhost:3000"]

    embedding_backend: Literal["sentence-transformers", "lexical"] = "sentence-transformers"
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    model_cache_dir: Path = ENV_FILE.parent / "storage" / "models"
    use_faiss: bool = False

    gemini_backend: Literal["gemini", "mock"] = "gemini"
    gemini_tier: Literal["free", "paid"] = "free"
    gemini_timeout_seconds: int = Field(default=60, gt=0, le=180)
    gemini_max_retries: int = Field(default=2, ge=0, le=5)
    gemini_structured_output: bool = True
    gemini_max_output_tokens: int = Field(default=8192, ge=512, le=65536)

    browser_driver: Literal["dry_run", "playwright"] = "dry_run"
    automation_allowed_hosts: list[str] = []
    automation_allow_local_mock: bool = True
    browser_page_timeout_seconds: int = Field(default=20, gt=0, le=60)
    browser_run_timeout_seconds: int = Field(default=120, gt=0, le=300)
    browsers_path: Path = ENV_FILE.parent / "storage" / "browsers"
    previews_dir: Path = ENV_FILE.parent / "storage" / "previews"

    @field_validator("database_url")
    @classmethod
    def check_database_url(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("mysql+pymysql://"):
            raise ValueError("must start with mysql+pymysql://")
        return value


settings = Settings()