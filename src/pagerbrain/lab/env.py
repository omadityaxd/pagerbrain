"""The chaos lab's addresses and environments, and the guard that keeps it local.

Everything the lab starts gets an explicit environment built here. Reelplane's scripts and its
API also read `.env` files (the repo root's, apps/web/.env.local), and an explicit variable
always wins over those, so every setting that could point somewhere else is set explicitly,
and `assert_local` refuses to start anything if a URL in that environment is not local.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from pydantic import SecretStr

from pagerbrain.config import Settings

LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
# Hostnames inside the lab's compose network (the worker's view of Postgres and storage).
LAB_SERVICE_HOSTS = frozenset({"postgres", "storage"})

COMPOSE_PROJECT = "pagerbrain-lab"
POSTGRES_PORT = 55432
STORAGE_PORT = 55900
API_PORT = 3100
STORAGE_ACCESS_KEY = "reelplane"
STORAGE_SECRET_KEY = "reelplane-dev-secret"  # noqa: S105 - the lab's throwaway local storage
BUCKET = "reelplane"
# A dead local address for settings the lab must not use (Supabase auth): never a real host.
UNUSED_URL = "http://127.0.0.1:9"

_URL_IN_VALUE = re.compile(r"[a-z][a-z0-9+.-]*://[^\s,]+", re.IGNORECASE)


class NotLocalError(RuntimeError):
    """The lab was about to use an address that is not on this machine."""


def assert_local(env: dict[str, str]) -> None:
    """Raise unless every URL in `env` points at this machine (or a lab container)."""
    for name, value in env.items():
        for url in _URL_IN_VALUE.findall(value):
            host = (urlsplit(url).hostname or "").lower()
            if host not in LOCAL_HOSTS and host not in LAB_SERVICE_HOSTS:
                raise NotLocalError(
                    f"{name} points at {host or url!r}: the chaos lab only runs against "
                    "localhost. Nothing was started."
                )


@dataclass(frozen=True)
class LabPaths:
    root: Path  # the Pagerbrain repo
    reelplane_dir: Path

    @property
    def chaos(self) -> Path:
        return self.root / "chaos"

    @property
    def compose_file(self) -> Path:
        return self.chaos / "compose.yml"

    @property
    def scenarios(self) -> Path:
        return self.chaos / "scenarios"

    @property
    def state(self) -> Path:
        """Gitignored: lab keys, the test clip, the API's log, the current fault."""
        return self.chaos / ".state"


def admin_url() -> str:
    return f"postgres://lab_admin:lab-admin@127.0.0.1:{POSTGRES_PORT}/reelplane"


def app_url() -> str:
    return f"postgres://reelplane:reelplane@127.0.0.1:{POSTGRES_PORT}/reelplane"


def reader_url(password: str) -> str:
    return f"postgres://oncall_reader:{password}@127.0.0.1:{POSTGRES_PORT}/reelplane"


def api_url() -> str:
    return f"http://localhost:{API_PORT}"


def storage_url() -> str:
    return f"http://localhost:{STORAGE_PORT}"


def storage_public_url() -> str:
    return f"{storage_url()}/{BUCKET}"


def reelplane_env(*, pepper: str, cron_secret: str, overrides: dict[str, str]) -> dict[str, str]:
    """The environment for Reelplane's API and scripts in the lab, on top of the OS basics."""
    env = {
        "DATABASE_URL": app_url(),
        "API_KEY_PEPPER": pepper,
        "CRON_SECRET": cron_secret,
        "STORAGE_PROVIDER": "local",
        "STORAGE_ENDPOINT": storage_url(),
        "STORAGE_REGION": "us-east-1",
        "STORAGE_BUCKET": BUCKET,
        "STORAGE_ACCESS_KEY_ID": STORAGE_ACCESS_KEY,
        "STORAGE_SECRET_ACCESS_KEY": STORAGE_SECRET_KEY,
        "STORAGE_FORCE_PATH_STYLE": "true",
        "STORAGE_PUBLIC_BASE_URL": storage_public_url(),
        "ALLOWED_UPLOAD_ORIGINS": api_url(),
        "NEXT_PUBLIC_SITE_URL": api_url(),
        "NEXT_PUBLIC_SUPABASE_URL": UNUSED_URL,
        "NEXT_PUBLIC_SUPABASE_ANON_KEY": "unused-in-the-lab",
        "SUPABASE_SERVICE_ROLE_KEY": "unused-in-the-lab",
        "NEXT_PUBLIC_DEMO_PUBLISHABLE_KEY": "unused-in-the-lab",
        "NEXT_PUBLIC_BENCH_PUBLISHABLE_KEY": "unused-in-the-lab",
        "REELPLANE_WEBHOOK_SECRET": "unused-in-the-lab",
        "RATE_LIMIT_SCALE": "1",
        "DEMO_UPLOADS_PER_DAY": "5000",
        "DEMO_UPLOADS_PER_USER_PER_DAY": "5000",
        "DATABASE_POOL_MAX": "10",
        "NEXT_TELEMETRY_DISABLED": "1",
        **overrides,
    }
    assert_local(env)
    return env


def process_env(extra: dict[str, str]) -> dict[str, str]:
    """The OS environment minus anything Reelplane would read, plus `extra`."""
    reelplane_names = set(extra)
    base = {
        name: value
        for name, value in os.environ.items()
        if name not in reelplane_names
        and not name.startswith(("STORAGE_", "DATABASE_", "NEXT_PUBLIC_", "SUPABASE_"))
    }
    return {**base, **extra}


def lab_settings(base: Settings, reader_password: str, publishable_key: str = "") -> Settings:
    """`base` pointed at the lab: the agent's tools read the lab, never anything else."""
    settings = base.model_copy(
        update={
            "reelplane_reader_database_url": SecretStr(reader_url(reader_password)),
            "reelplane_local_database_url": SecretStr(app_url()),
            "reelplane_local_storage_url": storage_url(),
            "reelplane_api_url": api_url(),
            "reelplane_storage_public_url": storage_public_url(),
            "reelplane_publishable_key": SecretStr(publishable_key),
        }
    )
    assert_local(
        {
            "reader": reader_url(reader_password),
            "api": settings.reelplane_api_url,
            "storage": settings.reelplane_storage_public_url,
        }
    )
    return settings
