"""Environment-driven settings for the API."""

from __future__ import annotations

import os
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_AWS_REGION = "us-east-2"


class Settings(BaseSettings):
    """Process settings loaded from env vars and `.env`."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    addr: str = ""
    port: int = 8080
    cors_allowed_origin: str = "http://localhost:3000"
    log_level: str = "info"
    log_format: str = "text"
    chat_provider: str = ""
    openai_api_key: str = ""
    openai_model: str = "gpt-4.1-mini"
    openai_max_output_tokens: int = Field(default=700, ge=64, le=4096)
    ask_ben_log_path: str = "data/ask-ben.jsonl"
    ask_ben_webhook_url: str = ""
    chat_question_log_path: str = "data/chat-questions.jsonl"
    content_s3_bucket: str = ""
    content_dir: str = ""
    # How often a running API checks the S3 manifest for a new content revision.
    content_poll_seconds: int = Field(default=60, ge=10, le=3600)
    aws_region: str = DEFAULT_AWS_REGION
    rate_limit_table: str = ""

    @field_validator("cors_allowed_origin")
    @classmethod
    def reject_wildcard(cls, value: str) -> str:
        """Require explicit CORS origins, comma-separated (never `*`)."""
        raw = value.strip() or "http://localhost:3000"
        origins: list[str] = []
        seen: set[str] = set()
        for part in raw.split(","):
            origin = part.strip()
            if origin == "" or "*" in origin:
                raise ValueError("CORS_ALLOWED_ORIGIN must be explicit origins")
            if origin not in seen:
                seen.add(origin)
                origins.append(origin)
        return ",".join(origins)

    def allowed_origins(self) -> frozenset[str]:
        """Return the exact browser origins allowed to call this API."""
        return frozenset(self.cors_allowed_origin.split(","))

    def resolved_provider(self) -> str:
        """Return the effective chat provider (`openai` or `stub`), validating config."""
        provider = self.chat_provider.strip().lower()
        if not provider:
            return "openai" if self.openai_api_key.strip() else "stub"
        if provider not in {"openai", "stub"}:
            raise ValueError('CHAT_PROVIDER must be "openai" or "stub"')
        if provider == "openai" and not self.openai_api_key.strip():
            raise ValueError("OPENAI_API_KEY is required when CHAT_PROVIDER=openai")
        return provider

    def listen_host_port(self) -> tuple[str, int]:
        """Resolve the bind host and port from `ADDR`, `PORT`, or defaults."""
        addr = self.addr.strip()
        if addr:
            if addr.startswith(":"):
                return "0.0.0.0", int(addr[1:] or self.port)
            if ":" in addr:
                host, _, port = addr.rpartition(":")
                return host or "0.0.0.0", int(port)
            return addr, self.port
        port_env = os.getenv("PORT")
        if port_env:
            return "0.0.0.0", int(port_env)
        return "0.0.0.0", self.port


@lru_cache
def get_settings() -> Settings:
    """Return cached settings, failing fast on bad provider config."""
    settings = Settings()
    _ = settings.resolved_provider()
    return settings
