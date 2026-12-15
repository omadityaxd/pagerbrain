"""Bring the chaos lab up, reset it between runs, and take it down.

The lab is Reelplane's own code (from REELPLANE_DIR) on lab-only infrastructure:
Postgres, RustFS and the worker in the `pagerbrain-lab` compose project, and the Next.js API
(`next dev` on port 3100) on the host. Its secrets are generated locally and kept in
chaos/.state (gitignored); they protect nothing but this machine's throwaway lab.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import time
from collections.abc import Callable, Iterator, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx
import psycopg
from psycopg import sql

from pagerbrain.lab import env as lab_env
from pagerbrain.lab.env import LabPaths

API_READY_TIMEOUT_S = 420.0
DB_READY_TIMEOUT_S = 60.0
CLIP_SECONDS = 4
_KEY_LINE = re.compile(r"^\s*(publishable|secret):\s*(\S+)\s*$", re.MULTILINE)
_PROJECT_LINE = re.compile(r"Project (\S+) created")
_WORKER_ENV = {
    "STORAGE_SECRET_ACCESS_KEY": "LAB_WORKER_STORAGE_SECRET",
    "FFMPEG_PRESET": "LAB_WORKER_FFMPEG_PRESET",
    "STORAGE_BUCKET": "LAB_WORKER_STORAGE_BUCKET",
    "WORKER_TEMP_DIR": "LAB_WORKER_TEMP_DIR",
    "WORKER_JOB_TIMEOUT": "LAB_WORKER_JOB_TIMEOUT",
    "MAX_VIDEO_DURATION": "LAB_WORKER_MAX_VIDEO_DURATION",
}


class LabError(RuntimeError):
    pass


@dataclass
class LabState:
    """What `lab up` generated, kept between commands in chaos/.state/lab.json."""

    pepper: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    cron_secret: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    reader_password: str = field(default_factory=lambda: secrets.token_urlsafe(24))
    project_id: str = ""
    publishable_key: str = ""
    secret_key: str = ""
    api_pid: int = 0
    api_env_hash: str = ""
    api_overrides: dict[str, str] = field(default_factory=dict)
    worker_env: dict[str, str] = field(default_factory=dict)
    # The scenario whose fault is injected and not yet reverted (resume reverts it first).
    active_fault: str = ""

    @classmethod
    def load(cls, path: Path) -> LabState:
        if not path.exists():
            return cls()
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        known = {name: data[name] for name in cls.__dataclass_fields__ if name in data}
        return cls(**known)

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(asdict(self), indent=2), encoding="utf-8")


Runner = Callable[..., subprocess.CompletedProcess[str]]


def _run(
    args: Sequence[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    check: bool = True,
    timeout: float = 900,
) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(  # noqa: S603 - fixed tool names, arguments built here
        [_tool(args[0]), *args[1:]],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        check=False,
    )
    if check and result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()[-1500:]
        raise LabError(f"{' '.join(args[:4])} … failed ({result.returncode}): {detail}")
    return result


def _tool(name: str) -> str:
    """The full path of a program on PATH (Windows needs it for pnpm.cmd)."""
    path = shutil.which(name)
    if path is None:
        raise LabError(f"{name} is not on PATH")
    return path


class Lab:
    """One handle on the lab: compose services, the database, the API and the lab's keys."""

    def __init__(self, paths: LabPaths, run: Runner = _run) -> None:
        self.paths = paths
        self._run = run
        self.state = LabState.load(self._state_file)

    # --- state ------------------------------------------------------------------------------
    @property
    def _state_file(self) -> Path:
        return self.paths.state / "lab.json"

    def save(self) -> None:
        self.state.save(self._state_file)

    @property
    def clip_path(self) -> Path:
        return self.paths.state / "clip.mp4"

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """One eval runner at a time: two would reset and break the same lab under each
        other. A lock left by a runner that has since died is taken over."""
        lock = self.paths.state / "runner.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        if lock.exists():
            text = lock.read_text(encoding="utf-8").strip()
            pid = int(text) if text.isdigit() else 0
            if pid and pid != os.getpid() and self._pid_alive(pid):
                raise LabError(f"another eval runner (pid {pid}) is using the lab")
        lock.write_text(str(os.getpid()), encoding="utf-8")
        try:
            yield
        finally:
            lock.unlink(missing_ok=True)

    # --- docker -----------------------------------------------------------------------------
    def compose(
        self, *args: str, check: bool = True, extra_env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        env = {
            **os.environ,
            "REELPLANE_DIR": str(self.paths.reelplane_dir),
            **{_WORKER_ENV[k]: v for k, v in self.state.worker_env.items()},
            **(extra_env or {}),
        }
        return self._run(
            [
                "docker",
                "compose",
                "-p",
                lab_env.COMPOSE_PROJECT,
                "-f",
                str(self.paths.compose_file),
                *args,
            ],
            env=env,
            check=check,
        )

    def container(self, service: str) -> str:
        return f"{lab_env.COMPOSE_PROJECT}-{service}-1"

    def docker(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        return self._run(["docker", *args], check=check)

    def service_running(self, service: str) -> bool:
        result = self.docker(
            "inspect", "-f", "{{.State.Running}}", self.container(service), check=False
        )
        return result.returncode == 0 and result.stdout.strip() == "true"

    # --- database ---------------------------------------------------------------------------
    def admin(
        self,
        statement: str | sql.Composable,
        params: Sequence[Any] = (),
        *,
        database: str = "reelplane",
    ) -> list[tuple[Any, ...]]:
        url = lab_env.admin_url().rsplit("/", 1)[0] + f"/{database}"
        with (
            psycopg.connect(
                url, autocommit=True, application_name="pagerbrain-lab", connect_timeout=5
            ) as conn,
            conn.cursor() as cur,
        ):
            cur.execute(statement, params)  # type: ignore[arg-type]
            return cur.fetchall() if cur.description else []

    def _wait_for_db(self) -> None:
        deadline = time.monotonic() + DB_READY_TIMEOUT_S
        while True:
            try:
                self.admin("select 1", database="postgres")
                return
            except psycopg.OperationalError:
                if time.monotonic() > deadline:
                    raise
                time.sleep(1)

    def recreate_database(self) -> None:
        self.admin("drop database if exists reelplane with (force)", database="postgres")
        self.admin("create database reelplane owner reelplane", database="postgres")

    def grant_reader(self) -> None:
        """oncall_reader can log in (lab only) and may use the reserved connection slots."""
        self.admin(
            sql.SQL("alter role oncall_reader login password {}").format(
                sql.Literal(self.state.reader_password)
            )
        )
        self.admin("grant pg_use_reserved_connections to oncall_reader")

    # --- Reelplane scripts ------------------------------------------------------------------
    def _reelplane_env(self) -> dict[str, str]:
        return lab_env.reelplane_env(
            pepper=self.state.pepper,
            cron_secret=self.state.cron_secret,
            overrides=self.state.api_overrides,
        )

    def script(self, name: str) -> str:
        result = self._run(
            ["pnpm", "exec", "tsx", f"scripts/{name}"],
            cwd=self.paths.reelplane_dir,
            env=lab_env.process_env(self._reelplane_env()),
        )
        return result.stdout

    def seed(self) -> None:
        out = self.script("seed.ts")
        keys = dict(_KEY_LINE.findall(out))
        project = _PROJECT_LINE.search(out)
        if "publishable" not in keys or "secret" not in keys or project is None:
            raise LabError("seed.ts did not print a project and its keys")
        self.state.project_id = project.group(1)
        self.state.publishable_key = keys["publishable"]
        self.state.secret_key = keys["secret"]
        self.save()

    # --- the API ----------------------------------------------------------------------------
    def _env_hash(self) -> str:
        return hashlib.sha256(
            json.dumps(self._reelplane_env(), sort_keys=True).encode()
        ).hexdigest()

    def start_api(self, *, force: bool = False) -> None:
        """Starts `next dev` on the lab port unless it already runs with the same environment."""
        if (
            not force
            and self.state.api_pid
            and self.state.api_env_hash == self._env_hash()
            and self._pid_alive(self.state.api_pid)
        ):
            return
        self.stop_api()
        log = (self.paths.state / "api.log").open("a", encoding="utf-8")
        flags: int = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        process = subprocess.Popen(  # noqa: S603 - pnpm, fixed arguments
            [
                _tool("pnpm"),
                "--filter",
                "@reelplane/web",
                "exec",
                "next",
                "dev",
                "-p",
                str(lab_env.API_PORT),
                "-H",
                "127.0.0.1",
            ],
            cwd=self.paths.reelplane_dir,
            env=lab_env.process_env(self._reelplane_env()),
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=flags,
        )
        self.state.api_pid = process.pid
        self.state.api_env_hash = self._env_hash()
        self.save()
        self._wait_for_api()

    def _wait_for_api(self) -> None:
        deadline = time.monotonic() + API_READY_TIMEOUT_S
        while time.monotonic() < deadline:
            with contextlib.suppress(httpx.HTTPError):
                # The first request compiles the route; give it time.
                if httpx.get(f"{lab_env.api_url()}/v1/health", timeout=60).status_code < 500:
                    return
            time.sleep(2)
        raise LabError(
            f"the lab API did not answer within {API_READY_TIMEOUT_S:.0f}s "
            f"(see {self.paths.state / 'api.log'})"
        )

    def stop_api(self) -> None:
        pid = self.state.api_pid
        if pid and self._pid_alive(pid):
            if os.name == "nt":
                self._run(["taskkill", "/PID", str(pid), "/T", "/F"], check=False)
            else:
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, signal.SIGTERM)
        self.state.api_pid = 0
        self.save()

    @staticmethod
    def _pid_alive(pid: int) -> bool:
        if os.name == "nt":
            out = _run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], check=False).stdout
            return str(pid) in out
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    def set_api_env(self, overrides: dict[str, str]) -> None:
        """Restarts the API with these settings (a config deploy). {} restores the defaults."""
        self.state.api_overrides = dict(overrides)
        self.save()
        self.start_api()

    # --- the worker -------------------------------------------------------------------------
    def set_worker_env(self, overrides: dict[str, str]) -> None:
        """Recreates the worker with these settings (a config deploy). {} restores defaults."""
        unknown = set(overrides) - set(_WORKER_ENV)
        if unknown:
            raise LabError(f"the lab cannot set {sorted(unknown)} on the worker")
        self.state.worker_env = dict(overrides)
        self.save()
        self.compose("up", "-d", "--no-deps", "--force-recreate", "worker")

    def start_worker(self) -> None:
        self.compose("up", "-d", "--no-deps", "worker")

    # --- the test clip ----------------------------------------------------------------------
    def ensure_clip(self) -> Path:
        if self.clip_path.exists():
            return self.clip_path
        script = (
            f"ffmpeg -loglevel error -f lavfi "
            f"-i testsrc=duration={CLIP_SECONDS}:size=640x360:rate=24 "
            f"-f lavfi -i sine=frequency=440:duration={CLIP_SECONDS} -shortest "
            "-c:v libx264 -pix_fmt yuv420p -c:a aac -movflags +faststart /tmp/clip.mp4 "
            "&& base64 /tmp/clip.mp4"
        )
        out = self.docker(
            "run", "--rm", "--entrypoint", "sh", "pagerbrain-lab-worker", "-c", script
        ).stdout
        import base64

        self.clip_path.parent.mkdir(parents=True, exist_ok=True)
        self.clip_path.write_bytes(base64.b64decode(out))
        return self.clip_path

    # --- whole-lab operations ---------------------------------------------------------------
    def up(self, *, build: bool = True) -> None:
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.save()
        self.compose("up", "-d", "--wait", "postgres", "storage")
        if build:
            self.compose("build", "worker")
        self.reset()

    def reset(self) -> None:
        """A clean Reelplane: fresh database, default settings, worker and API running."""
        self.compose("stop", "worker", check=False)
        self._wait_for_db()
        self.state.worker_env = {}
        self.state.api_overrides = {}
        self.state.active_fault = ""
        self.save()
        self.recreate_database()
        self.script("migrate.ts")
        self.script("init-storage.ts")
        self.grant_reader()
        self.seed()
        self.compose("up", "-d", "--no-deps", "--force-recreate", "worker")
        self.start_api(force=True)
        self.ensure_clip()

    def down(self, *, volumes: bool = False) -> None:
        self.stop_api()
        self.compose("down", *(["--volumes"] if volumes else []), check=False)
