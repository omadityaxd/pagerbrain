"""Settings, read from the environment (and `.env` when present).

Every setting is optional: with no `.env` at all, Pagerbrain targets the local Reelplane stack
and the offline chaos lab. Secrets are `SecretStr`, so they never appear in a repr, a log line
or a doctor report.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_REELPLANE_DIR = Path("C:/reelkit")
# Reelplane's docker-compose defaults (docker-compose.yml in the Reelplane repo).
DEFAULT_REELPLANE_LOCAL_DB = "postgres://reelplane:reelplane@localhost:54320/reelplane"
DEFAULT_REELPLANE_LOCAL_STORAGE = "http://localhost:9000"
DEFAULT_REELPLANE_API = "http://localhost:3000"
# Where published media is publicly readable (local RustFS: path-style, bucket `reelplane`).
DEFAULT_REELPLANE_STORAGE_PUBLIC = "http://localhost:9000/reelplane"


class LlmProvider(StrEnum):
    GEMINI = "gemini"
    GROQ = "groq"
    ANTHROPIC = "anthropic"
    OLLAMA = "ollama"
    # Deterministic, offline: used by tests and CI. Never makes a network call.
    FAKE = "fake"


# The environment variable that must hold a key for each provider (None: no key needed).
PROVIDER_KEY_ENV: dict[LlmProvider, str | None] = {
    LlmProvider.GEMINI: "GEMINI_API_KEY",
    LlmProvider.GROQ: "GROQ_API_KEY",
    LlmProvider.ANTHROPIC: "ANTHROPIC_API_KEY",
    LlmProvider.OLLAMA: None,
    LlmProvider.FAKE: None,
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        # `.env.example` copied as-is has every name with an empty value: treat those as unset.
        env_ignore_empty=True,
        frozen=True,
    )

    # --- Reelplane ---------------------------------------------------------------------------
    reelplane_dir: Path = DEFAULT_REELPLANE_DIR
    reelplane_local_database_url: SecretStr = SecretStr(DEFAULT_REELPLANE_LOCAL_DB)
    reelplane_local_storage_url: str = DEFAULT_REELPLANE_LOCAL_STORAGE
    # The agent's tools read Reelplane through the `oncall_reader` role: the chaos lab's local
    # database, or production over verified TLS. Empty: the database tools say so.
    reelplane_reader_database_url: SecretStr | None = None
    reelplane_api_url: str = DEFAULT_REELPLANE_API
    reelplane_storage_public_url: str = DEFAULT_REELPLANE_STORAGE_PUBLIC
    # A publishable key (rp_pk_..., public by design): one feed read shows the limit in force.
    reelplane_publishable_key: SecretStr | None = None

    # --- The agent's own database (incidents, investigations, checkpoints, eval runs) ---------
    pagerbrain_database_url: SecretStr | None = None

    # --- LLMs ---------------------------------------------------------------------------------
    llm_provider: LlmProvider = LlmProvider.GEMINI
    llm_model: str | None = None
    # low|medium|high for reasoning models (Groq gpt-oss, Gemini); empty: the provider default.
    llm_reasoning_effort: Literal["low", "medium", "high"] | None = None
    judge_provider: LlmProvider | None = None
    judge_model: str | None = None
    gemini_api_key: SecretStr | None = None
    groq_api_key: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    ollama_base_url: str = "http://localhost:11434"

    # --- Budgets: hard limits per investigation, and a daily token cap ------------------------
    agent_max_tool_calls: int = Field(default=12, ge=3, le=50)
    agent_max_tokens: int = Field(default=90_000, ge=5_000)
    agent_max_seconds: float = Field(default=900.0, ge=30)
    agent_daily_tokens: int = Field(default=600_000, ge=10_000)

    # --- GitHub (draft fix PRs only, after approval) -----------------------------------------
    github_token: SecretStr | None = None
    github_repo: str = Field(default="omadityaxd/reelplane", pattern=r"^[\w.-]+/[\w.-]+$")

    # --- Notifications (optional) -------------------------------------------------------------
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    def api_key_for(self, provider: LlmProvider) -> SecretStr | None:
        """The configured key for `provider`, or None when it needs none or none is set."""
        keys: dict[LlmProvider, SecretStr | None] = {
            LlmProvider.GEMINI: self.gemini_api_key,
            LlmProvider.GROQ: self.groq_api_key,
            LlmProvider.ANTHROPIC: self.anthropic_api_key,
        }
        key = keys.get(provider)
        if key is None or not key.get_secret_value().strip():
            return None
        return key


def load_settings() -> Settings:
    return Settings()
