"""The fault primitives scenario scripts use: all from outside Reelplane.

Docker (stop, kill, start), configuration changes (recreate the worker or restart the API with
different settings), database sessions opened by a lab-only client, and storage settings over
the S3 API. Nothing here changes Reelplane's code.
"""

from __future__ import annotations

import hashlib
import hmac
import shlex
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlsplit

import httpx

from pagerbrain.lab import env as lab_env
from pagerbrain.lab.stack import Lab, LabError
from pagerbrain.lab.traffic import Traffic

REGION = "us-east-1"
# The same image as the lab database: psql, nothing else needed.
CLIENT_IMAGE = "postgres:18.6-alpine"
# An ISO-BMFF ftyp box (brand isom): what every MP4 starts with.
MP4_HEADER = b"\x00\x00\x00\x20ftypisom\x00\x00\x02\x00isomiso2avc1mp41"


def _sign(key: bytes, message: str) -> bytes:
    return hmac.new(key, message.encode(), hashlib.sha256).digest()


def sigv4_headers(
    method: str, url: str, body: bytes, *, access_key: str, secret_key: str, now: datetime
) -> dict[str, str]:
    """AWS Signature Version 4 headers for one S3 request (path-style, no query values)."""
    parts = urlsplit(url)
    host = parts.netloc
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    day = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    query = "&".join(
        f"{k}=" if "=" not in k else k for k in sorted(filter(None, parts.query.split("&")))
    )
    canonical = "\n".join(
        [
            method,
            parts.path or "/",
            query,
            f"host:{host}\nx-amz-content-sha256:{payload_hash}\nx-amz-date:{amz_date}\n",
            "host;x-amz-content-sha256;x-amz-date",
            payload_hash,
        ]
    )
    scope = f"{day}/{REGION}/s3/aws4_request"
    to_sign = "\n".join(
        ["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()]
    )
    key = _sign(
        _sign(_sign(_sign(f"AWS4{secret_key}".encode(), day), REGION), "s3"), "aws4_request"
    )
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return {
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
        "authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders=host;x-amz-content-sha256;x-amz-date, Signature={signature}"
        ),
    }


class Faults:
    """What a scenario's inject.py and revert.py get: `def run(faults: Faults) -> None`."""

    def __init__(self, lab: Lab, traffic: Traffic) -> None:
        self.lab = lab
        self.traffic = traffic

    # --- containers -------------------------------------------------------------------------
    def stop(self, service: str) -> None:
        """`docker stop`: SIGTERM, then the grace period. A deliberate, clean stop."""
        self.lab.docker("stop", self.lab.container(service))

    def kill(self, service: str) -> None:
        """`docker kill` with SIGKILL: what a crash or an OOM kill looks like from outside."""
        self.lab.docker("kill", "--signal", "KILL", self.lab.container(service))

    def pause(self, service: str) -> None:
        """`docker pause`: the process is frozen. It doesn't exit; its connections stay open."""
        self.lab.docker("pause", self.lab.container(service))

    def unpause(self, service: str) -> None:
        self.lab.docker("unpause", self.lab.container(service), check=False)

    def start(self, service: str) -> None:
        self.lab.compose("up", "-d", "--no-deps", service)

    # --- configuration ----------------------------------------------------------------------
    def worker_env(self, **overrides: str) -> None:
        self.lab.set_worker_env(overrides)

    def api_env(self, **overrides: str) -> None:
        self.lab.set_api_env(overrides)

    # --- database ---------------------------------------------------------------------------
    def sql(self, statement: str) -> None:
        """One statement as lab_admin (the lab's superuser, never Reelplane's roles)."""
        self.lab.admin(statement)

    def _client(self, app_name: str, program: str) -> None:
        """Runs `program` (sh) in its own container on the lab network, with psql and
        Reelplane's login role ready to use. Its own container, not the database's: there, an
        orphaned process is adopted by the postmaster, which restarts the whole server when
        one is killed."""
        if not app_name.replace("-", "").isalnum():
            raise LabError("app_name: letters, digits and dashes only")
        self.lab.docker(
            "run",
            "-d",
            "--rm",
            "--name",
            self._client_name(app_name),
            "--network",
            f"{lab_env.COMPOSE_PROJECT}_default",
            "-e",
            "PGHOST=postgres",
            "-e",
            "PGUSER=reelplane",
            "-e",
            "PGPASSWORD=reelplane",
            "-e",
            "PGDATABASE=reelplane",
            "-e",
            f"PGAPPNAME={app_name}",
            CLIENT_IMAGE,
            "sh",
            "-c",
            program,
        )

    @staticmethod
    def _client_name(app_name: str) -> str:
        return f"{lab_env.COMPOSE_PROJECT}-client-{app_name}"

    def hold_sessions(self, app_name: str, count: int, script: str) -> None:
        """`count` client sessions named `app_name`, each running psql `script`. A session that
        can't connect retries every second, so they also take slots other clients release."""
        loop = f"while true; do psql -q -c {shlex.quote(script)} >/dev/null 2>&1; sleep 1; done"
        self._client(app_name, f"for i in $(seq {count}); do ( {loop} ) & done; wait")

    def hold_transaction(self, app_name: str, statements: str) -> None:
        """One session that runs `statements` inside a transaction and then sits idle in it,
        holding whatever locks they took, until `end_sessions`."""
        feed = f"(echo {shlex.quote('begin; ' + statements)}; sleep 86400)"
        self._client(app_name, f"{feed} | psql -q >/dev/null")

    def end_sessions(self, app_name: str) -> None:
        """Removes the client container for `app_name`, then ends any session it left."""
        self.lab.docker("rm", "-f", self._client_name(app_name), check=False)
        self.lab.admin(
            "select pg_terminate_backend(pid) from pg_stat_activity where application_name = %s",
            (app_name,),
        )

    # --- storage ----------------------------------------------------------------------------
    def _s3(self, method: str, query: str, body: bytes = b"") -> httpx.Response:
        url = f"{lab_env.storage_url()}/{lab_env.BUCKET}?{query}"
        headers = sigv4_headers(
            method,
            url,
            body,
            access_key=lab_env.STORAGE_ACCESS_KEY,
            secret_key=lab_env.STORAGE_SECRET_KEY,
            now=datetime.now(UTC),
        )
        return httpx.request(method, url, headers=headers, content=body, timeout=15)

    def delete_bucket_policy(self) -> None:
        """The bucket stops being publicly readable: players get 403 on every playlist."""
        response = self._s3("DELETE", "policy")
        if response.status_code >= 300:
            raise LabError(f"DeleteBucketPolicy: HTTP {response.status_code} {response.text[:200]}")

    def restore_storage(self) -> None:
        """Reelplane's own init script: the bucket, its CORS rules and public-read policy."""
        self.lab.script("init-storage.ts")

    # --- traffic ----------------------------------------------------------------------------
    def flood_feed(self, per_second: float) -> None:
        """A runaway client: reads the feed at this rate until `stop_flood`."""
        self.traffic.start_flood(per_second)

    def stop_flood(self) -> None:
        self.traffic.stop_flood()

    # --- uploads ----------------------------------------------------------------------------
    def upload(
        self, *, title: str, file: Path | None = None, content_type: str = "video/mp4"
    ) -> str:
        return self.traffic.upload(
            file or self.lab.clip_path, title=title, content_type=content_type
        )

    def corrupt_file(self, name: str, size: int = 300_000) -> Path:
        """A broken MP4: a valid `ftyp` header (so the API's file-type check accepts it, as it
        would a truncated or damaged export), then bytes no decoder can read."""
        path = self.lab.paths.state / name
        path.parent.mkdir(parents=True, exist_ok=True)
        seed = hashlib.sha256(name.encode()).digest()
        body = bytearray(MP4_HEADER)
        while len(body) < size:
            seed = hashlib.sha256(seed).digest()
            body += seed
        path.write_bytes(bytes(body[:size]))
        return path
