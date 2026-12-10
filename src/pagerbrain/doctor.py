"""`pagerbrain doctor`: what is configured, what is reachable, and what is missing.

Each check is a small function returning a `Check`. None of them prints or returns a secret:
they report whether a value is set, never the value itself.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

import httpx
import psycopg

from pagerbrain.config import PROVIDER_KEY_ENV, LlmProvider, Settings

MIN_PYTHON = (3, 15)
NETWORK_TIMEOUT_S = 3
REELPLANE_REQUIRED_FILES = ("docker-compose.yml", "README.md", "docs/ARCHITECTURE.md")


class Status(StrEnum):
    OK = "ok"
    WARN = "warn"  # optional, or degraded but usable
    FAIL = "fail"  # something Phase 1 needs is missing


@dataclass(frozen=True, slots=True)
class Check:
    name: str
    status: Status
    detail: str


def check_python(version: tuple[int, int] | None = None) -> Check:
    major, minor = version or (sys.version_info.major, sys.version_info.minor)
    ok = (major, minor) >= MIN_PYTHON
    need = "" if ok else f" (need {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+)"
    return Check("python", Status.OK if ok else Status.FAIL, f"{major}.{minor}{need}")


def check_docker(run: Callable[[Sequence[str]], str] | None = None) -> Check:
    if run is None and shutil.which("docker") is None:
        return Check("docker", Status.FAIL, "docker CLI not found on PATH")
    runner = run or _run
    try:
        version = runner(["docker", "info", "--format", "{{.ServerVersion}}"]).strip()
    except (OSError, subprocess.SubprocessError) as exc:
        return Check("docker", Status.FAIL, f"daemon not reachable: {type(exc).__name__}")
    if not version:
        return Check("docker", Status.FAIL, "daemon not reachable (is Docker Desktop running?)")
    return Check("docker", Status.OK, f"engine {version}")


def check_reelplane_dir(settings: Settings) -> Check:
    root = settings.reelplane_dir
    if not root.is_dir():
        return Check("reelplane repo", Status.FAIL, f"{root} not found (set REELPLANE_DIR)")
    missing = [f for f in REELPLANE_REQUIRED_FILES if not (root / f).is_file()]
    if missing:
        return Check("reelplane repo", Status.FAIL, f"{root} is missing {', '.join(missing)}")
    return Check("reelplane repo", Status.OK, str(root))


def check_reelplane_db(settings: Settings) -> Check:
    url = settings.reelplane_local_database_url.get_secret_value()
    try:
        with psycopg.connect(url, connect_timeout=NETWORK_TIMEOUT_S) as conn:
            row = conn.execute(
                "select current_setting('server_version'),"
                " (select count(*) from reelplane.schema_migrations)"
            ).fetchone()
    except psycopg.errors.UndefinedTable:
        return Check("reelplane postgres", Status.WARN, "up, but not migrated (pnpm infra:init)")
    except psycopg.Error as exc:
        return Check("reelplane postgres", Status.FAIL, f"not reachable: {type(exc).__name__}")
    if row is None:
        return Check("reelplane postgres", Status.FAIL, "no answer to a health query")
    return Check("reelplane postgres", Status.OK, f"Postgres {row[0]}, {row[1]} migrations")


def check_reelplane_storage(settings: Settings, client: httpx.Client | None = None) -> Check:
    url = settings.reelplane_local_storage_url.rstrip("/") + "/health"
    http = client or httpx.Client(timeout=NETWORK_TIMEOUT_S)
    try:
        response = http.get(url)
    except httpx.HTTPError as exc:
        return Check("reelplane storage", Status.FAIL, f"not reachable: {type(exc).__name__}")
    finally:
        if client is None:
            http.close()
    if response.status_code != httpx.codes.OK:
        return Check("reelplane storage", Status.FAIL, f"health returned {response.status_code}")
    return Check("reelplane storage", Status.OK, url)


def check_llm(settings: Settings) -> list[Check]:
    """The active provider must be usable; the others are listed as optional."""
    checks: list[Check] = []
    for provider in LlmProvider:
        if provider is LlmProvider.FAKE:
            continue
        env = PROVIDER_KEY_ENV[provider]
        active = provider is settings.llm_provider
        label = f"llm {provider.value}" + (" (active)" if active else "")
        if env is None:
            detail = f"no key needed ({settings.ollama_base_url})"
            checks.append(Check(label, Status.OK if active else Status.WARN, detail))
        elif settings.api_key_for(provider) is not None:
            checks.append(Check(label, Status.OK, f"{env} is set"))
        else:
            status = Status.FAIL if active else Status.WARN
            checks.append(Check(label, status, f"{env} is not set"))
    return checks


def check_optional_secret(name: str, is_set: bool, purpose: str) -> Check:
    if is_set:
        return Check(name, Status.OK, "set")
    return Check(name, Status.WARN, f"not set (optional: {purpose})")


def run_all(settings: Settings) -> list[Check]:
    return [
        check_python(),
        check_docker(),
        check_reelplane_dir(settings),
        check_reelplane_db(settings),
        check_reelplane_storage(settings),
        *check_llm(settings),
        check_optional_secret("github token", settings.github_token is not None, "draft fix PRs"),
        check_optional_secret(
            "telegram",
            settings.telegram_bot_token is not None and bool(settings.telegram_chat_id),
            "notifications",
        ),
        check_optional_secret(
            "production reader",
            settings.reelplane_reader_database_url is not None,
            "read-only production mode",
        ),
    ]


def format_report(checks: Sequence[Check]) -> str:
    width = max(len(c.name) for c in checks)
    lines = [f"{c.status.value.upper():<4}  {c.name:<{width}}  {c.detail}" for c in checks]
    failed = sum(c.status is Status.FAIL for c in checks)
    lines.append("")
    lines.append("all required checks passed" if failed == 0 else f"{failed} check(s) failed")
    return "\n".join(lines)


def _run(cmd: Sequence[str]) -> str:
    result = subprocess.run(  # noqa: S603 - fixed argument list, no shell
        list(cmd), capture_output=True, text=True, timeout=15, check=False
    )
    return result.stdout if result.returncode == 0 else ""
