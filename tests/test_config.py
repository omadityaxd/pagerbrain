from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest
from pydantic import ValidationError

from pagerbrain.config import DEFAULT_REELPLANE_DIR, LlmProvider, Settings


def test_runs_with_no_configuration_at_all(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings()

    assert settings.reelplane_dir == DEFAULT_REELPLANE_DIR
    assert settings.llm_provider is LlmProvider.GEMINI
    assert settings.github_token is None
    assert settings.reelplane_reader_database_url is None


def test_reads_values_from_the_environment(
    make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("REELPLANE_DIR", str(tmp_path))
    monkeypatch.setenv("LLM_PROVIDER", "groq")
    monkeypatch.setenv("GROQ_API_KEY", "gsk_fake_value")

    settings = make_settings()

    assert settings.reelplane_dir == tmp_path
    assert settings.llm_provider is LlmProvider.GROQ
    key = settings.api_key_for(LlmProvider.GROQ)
    assert key is not None
    assert key.get_secret_value() == "gsk_fake_value"


def test_env_example_copied_as_is_loads_with_defaults(
    make_settings: Callable[..., Settings], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    example = Path(__file__).parent.parent / ".env.example"
    env_file = tmp_path / ".env"
    env_file.write_text(example.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    settings = Settings()

    assert settings.reelplane_dir == DEFAULT_REELPLANE_DIR
    assert settings.llm_provider is LlmProvider.GEMINI
    assert settings.api_key_for(LlmProvider.GEMINI) is None
    assert settings.github_repo == "omadityaxd/reelplane"


def test_secrets_never_appear_in_repr(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings(gemini_api_key="AIza-very-secret", github_token="github_pat_secret")

    text = repr(settings) + str(settings)

    assert "very-secret" not in text
    assert "github_pat_secret" not in text


def test_blank_key_counts_as_missing(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings(gemini_api_key="   ")

    assert settings.api_key_for(LlmProvider.GEMINI) is None


def test_keyless_providers_report_no_key(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings()

    assert settings.api_key_for(LlmProvider.OLLAMA) is None
    assert settings.api_key_for(LlmProvider.FAKE) is None


def test_rejects_an_unknown_provider(make_settings: Callable[..., Settings]) -> None:
    with pytest.raises(ValidationError):
        make_settings(llm_provider="not-a-provider")


def test_rejects_a_malformed_github_repo(make_settings: Callable[..., Settings]) -> None:
    with pytest.raises(ValidationError):
        make_settings(github_repo="no-slash")


def test_settings_are_immutable(make_settings: Callable[..., Settings]) -> None:
    settings = make_settings()

    with pytest.raises(ValidationError):
        settings.llm_model = "other"  # type: ignore[misc]
