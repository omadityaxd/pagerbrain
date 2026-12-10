from __future__ import annotations

import subprocess
from collections.abc import Callable, Sequence
from pathlib import Path

import httpx
import pytest

from pagerbrain.cli import main
from pagerbrain.config import LlmProvider, Settings
from pagerbrain.doctor import (
    Check,
    Status,
    check_docker,
    check_llm,
    check_optional_secret,
    check_python,
    check_reelplane_db,
    check_reelplane_dir,
    check_reelplane_storage,
    format_report,
    run_all,
)

UNREACHABLE_DB = "postgres://nobody:nothing@127.0.0.1:1/none"


def _fake_reelplane(root: Path) -> Path:
    (root / "docs").mkdir()
    for name in ("docker-compose.yml", "README.md", "docs/ARCHITECTURE.md"):
        (root / name).write_text("x", encoding="utf-8")
    return root


def _storage_client(status: int) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status)))


def test_python_version_gate() -> None:
    assert check_python((3, 15)).status is Status.OK
    assert check_python((3, 13)).status is Status.FAIL


def test_docker_ok_when_daemon_answers() -> None:
    check = check_docker(run=lambda _cmd: "29.1.3\n")

    assert check == Check("docker", Status.OK, "engine 29.1.3")


def test_docker_fails_when_daemon_is_down() -> None:
    assert check_docker(run=lambda _cmd: "").status is Status.FAIL


def test_docker_fails_on_timeout() -> None:
    def hang(cmd: Sequence[str]) -> str:
        raise subprocess.TimeoutExpired(list(cmd), 15)

    assert check_docker(run=hang).status is Status.FAIL


def test_reelplane_dir_found(make_settings: Callable[..., Settings], tmp_path: Path) -> None:
    check = check_reelplane_dir(make_settings(reelplane_dir=_fake_reelplane(tmp_path)))

    assert check.status is Status.OK


def test_reelplane_dir_missing(make_settings: Callable[..., Settings], tmp_path: Path) -> None:
    check = check_reelplane_dir(make_settings(reelplane_dir=tmp_path / "nope"))

    assert check.status is Status.FAIL
    assert "REELPLANE_DIR" in check.detail


def test_reelplane_dir_incomplete(make_settings: Callable[..., Settings], tmp_path: Path) -> None:
    check = check_reelplane_dir(make_settings(reelplane_dir=tmp_path))

    assert check.status is Status.FAIL
    assert "docker-compose.yml" in check.detail


def test_db_unreachable_is_a_failure_without_leaking_the_url(
    make_settings: Callable[..., Settings],
) -> None:
    check = check_reelplane_db(make_settings(reelplane_local_database_url=UNREACHABLE_DB))

    assert check.status is Status.FAIL
    assert "nothing" not in check.detail


@pytest.mark.parametrize(("code", "expected"), [(200, Status.OK), (503, Status.FAIL)])
def test_storage_health(
    make_settings: Callable[..., Settings], code: int, expected: Status
) -> None:
    check = check_reelplane_storage(make_settings(), client=_storage_client(code))

    assert check.status is expected


def test_storage_connection_error(make_settings: Callable[..., Settings]) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client = httpx.Client(transport=httpx.MockTransport(refuse))

    assert check_reelplane_storage(make_settings(), client=client).status is Status.FAIL


def test_active_provider_without_key_fails(make_settings: Callable[..., Settings]) -> None:
    checks = check_llm(make_settings(llm_provider=LlmProvider.GEMINI))

    active = [c for c in checks if "(active)" in c.name]
    assert [c.status for c in active] == [Status.FAIL]
    assert all(c.status is Status.WARN for c in checks if c not in active)


def test_active_provider_with_key_passes_and_hides_it(
    make_settings: Callable[..., Settings],
) -> None:
    checks = check_llm(make_settings(llm_provider="groq", groq_api_key="gsk_hidden"))

    active = next(c for c in checks if "(active)" in c.name)
    assert active.status is Status.OK
    assert all("gsk_hidden" not in c.detail for c in checks)


def test_ollama_needs_no_key(make_settings: Callable[..., Settings]) -> None:
    checks = check_llm(make_settings(llm_provider="ollama"))

    assert next(c for c in checks if "(active)" in c.name).status is Status.OK


def test_optional_secret_is_only_a_warning() -> None:
    assert check_optional_secret("x", False, "y").status is Status.WARN
    assert check_optional_secret("x", True, "y").status is Status.OK


def test_report_counts_failures() -> None:
    report = format_report([Check("a", Status.OK, "fine"), Check("bb", Status.FAIL, "broken")])

    assert "FAIL  bb  broken" in report
    assert report.endswith("1 check(s) failed")


def test_report_all_clear() -> None:
    assert format_report([Check("a", Status.WARN, "meh")]).endswith("all required checks passed")


def test_full_run_never_prints_a_secret(
    make_settings: Callable[..., Settings], tmp_path: Path
) -> None:
    settings = make_settings(
        reelplane_dir=tmp_path,
        reelplane_local_database_url=UNREACHABLE_DB,
        reelplane_local_storage_url="http://127.0.0.1:1",
        gemini_api_key="AIza-secret-1",
        github_token="github_pat_secret-2",
        telegram_bot_token="123:secret-3",
        telegram_chat_id="42",
    )

    report = format_report(run_all(settings))

    for secret in ("secret-1", "secret-2", "secret-3", "nothing"):
        assert secret not in report


def test_cli_doctor_exit_code(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("pagerbrain.cli.run_all", lambda _s: [Check("a", Status.FAIL, "broken")])

    assert main(["doctor"]) == 1
    assert "broken" in capsys.readouterr().out
