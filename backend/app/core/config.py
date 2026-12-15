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

    jwt_expire_minutes: int = Field(default=30, gt=0)
    max_resume_size_mb: int = Field(default=5, gt=0, le=10)
    upload_dir: Path = ENV_FILE.parent / "storage" / "resumes"
    rate_limit_per_minute: int = Field(default=60, gt=0)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    cors_origins: list[str] = ["http://localhost:5173", "http://localhost:3000"]

    @field_validator("database_url")
    @classmethod
    def check_database_url(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith("mysql+pymysql://"):
            raise ValueError("must start with mysql+pymysql://")
        return value


settings = Settings()