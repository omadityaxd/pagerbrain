from __future__ import annotations

from collections.abc import Callable

import pytest

from pagerbrain import cli
from pagerbrain.config import Settings


@pytest.fixture
def offline(monkeypatch: pytest.MonkeyPatch, make_settings: Callable[..., Settings]) -> None:
    settings = make_settings(llm_provider="fake")
    monkeypatch.setattr(cli, "load_settings", lambda: settings)


@pytest.mark.usefixtures("offline")
def test_investigate_prints_a_report_and_timeline(capsys: pytest.CaptureFixture[str]) -> None:
    assert (
        cli.main(["investigate", "Uploads failing", "--details", "since 14:05", "--id", "c-1"]) == 0
    )

    out = capsys.readouterr().out
    assert "checkpoints in memory" in out
    assert "# Incident report (abstain, confidence 0.00)" in out
    assert "- E1 health" in out
    assert "investigation id: c-1" in out


@pytest.mark.usefixtures("offline")
def test_resume_of_an_unknown_investigation_fails(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["resume", "missing"]) == 1

    assert "no investigation missing" in capsys.readouterr().err


def test_a_missing_key_is_an_error_not_a_crash(
    monkeypatch: pytest.MonkeyPatch,
    make_settings: Callable[..., Settings],
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = make_settings(llm_provider="groq")
    monkeypatch.setattr(cli, "load_settings", lambda: settings)

    assert cli.main(["investigate", "Uploads failing"]) == 1
    assert "GROQ_API_KEY" in capsys.readouterr().err


@pytest.mark.integration
def test_investigations_checkpoint_to_the_agent_database(
    monkeypatch: pytest.MonkeyPatch,
    make_settings: Callable[..., Settings],
    agent_db_url: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    settings = make_settings(llm_provider="fake", pagerbrain_database_url=agent_db_url)
    monkeypatch.setattr(cli, "load_settings", lambda: settings)

    assert cli.main(["investigate", "Uploads failing", "--id", "db-1"]) == 0
    assert cli.main(["resume", "db-1"]) == 0

    out = capsys.readouterr().out
    assert "checkpoints in memory" not in out
    assert out.count("investigation id: db-1") == 2
