from __future__ import annotations

import os
from collections.abc import Callable
from typing import Any

import pytest

from pagerbrain.config import Settings

ENV_PREFIXES = (
    "REELPLANE_",
    "PAGERBRAIN_",
    "LLM_",
    "JUDGE_",
    "GEMINI_",
    "GROQ_",
    "ANTHROPIC_",
    "OLLAMA_",
    "GITHUB_",
    "TELEGRAM_",
)


@pytest.fixture
def make_settings(monkeypatch: pytest.MonkeyPatch) -> Callable[..., Settings]:
    """Settings built only from the given values: no `.env`, no inherited environment."""
    for name in list(os.environ):
        if name.upper().startswith(ENV_PREFIXES):
            monkeypatch.delenv(name)

    def build(**values: Any) -> Settings:
        return Settings(_env_file=None, **values)

    return build
