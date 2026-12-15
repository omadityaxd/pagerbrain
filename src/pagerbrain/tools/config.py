"""`config`: the settings Reelplane is really running with, never a secret.

Nothing here reads an environment or a secret store. Each value is observed from outside, the
way a client or a log reader sees it:

- API rate limit: the `ratelimit-limit` header on one ordinary read, next to the code's default;
- storage access: whether anonymous reads of published media are allowed (a viewer's view);
- worker: the settings it logs at startup (an allowlist), and when it last started;
- database: the connection limit.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import ClassVar

import httpx
from pydantic import BaseModel, SecretStr

from pagerbrain.tools.base import Tool, ToolError
from pagerbrain.tools.db import ReaderDatabase, cell

HTTP_TIMEOUT_S = 5.0
PUBLISHABLE_PREFIX = "rp_pk_"
RATE_LIMIT_SOURCE = Path("apps/web/lib/server/rate-limit.ts")
PROBES = 3
# What the worker logs at startup and may be shown. Anything else it ever logs is left out.
WORKER_SETTINGS = (
    "storage",
    "lease",
    "heartbeat",
    "preset",
    "ffmpeg_threads",
    "webhook_private_urls",
)
_FEED_DEFAULT = re.compile(r"\bfeed:\s*\{[^}]*\blimit:\s*(\d+)")

_WORKER_QUERY = """
select ts, attrs from oncall.logs
 where service = 'worker' and message = 'configuration' and ts > now() - interval '7 days'
 order by ts desc limit 2
"""
_MEDIA_QUERY = """
select playback_prefix from oncall.videos
 where status = 'ready' and playback_prefix is not null
 order by ready_at desc nulls last limit 3
"""
_LIMIT_QUERY = "select max(max_connections) from oncall.connections"


class ConfigArgs(BaseModel):
    pass


class ConfigTool(Tool[ConfigArgs]):
    name: ClassVar[str] = "config"
    description: ClassVar[str] = (
        "Effective non-secret settings, as observed now: the API's rate limit against the "
        "code's default, whether storage allows public reads of published media, the settings "
        "the worker logged at its last two starts, and the database connection limit. Secrets "
        "are never shown. Takes no arguments."
    )
    args_model = ConfigArgs

    def __init__(
        self,
        db: ReaderDatabase,
        api_url: str,
        storage_public_url: str,
        publishable_key: SecretStr | None,
        reelplane_dir: Path,
        http: httpx.Client | None = None,
    ) -> None:
        self._db = db
        self._api_url = api_url.rstrip("/")
        self._storage_url = storage_public_url.rstrip("/")
        self._key = publishable_key
        self._source = reelplane_dir / RATE_LIMIT_SOURCE
        self._http = http or httpx.Client(timeout=HTTP_TIMEOUT_S, follow_redirects=False)

    def run(self, args: ConfigArgs) -> str:
        sections: list[tuple[str, Callable[[], str]]] = [
            ("API rate limit (feed reads, per client per minute)", self._rate_limit),
            ("Storage: public reads of published media", self._storage_access),
            ("Worker settings (from its startup log)", self._worker),
            ("Database", self._database),
        ]
        out = []
        for title, check in sections:
            try:
                body = check()
            except ToolError as error:
                body = f"CHECK FAILED: {error}"
            except httpx.HTTPError as error:
                body = f"CHECK FAILED: {type(error).__name__}: {error}"
            out.append(f"## {title}\n{body}")
        return "\n\n".join(out)

    def _rate_limit(self) -> str:
        key = self._key.get_secret_value() if self._key else ""
        if not key.startswith(PUBLISHABLE_PREFIX):
            # Never send anything but the key that is public by design.
            raise ToolError("no publishable key configured (REELPLANE_PUBLISHABLE_KEY)")
        response = self._http.get(
            f"{self._api_url}/v1/feeds/latest",
            params={"limit": "1"},
            headers={"Authorization": f"Bearer {key}"},
        )
        default = self._code_default()
        limit = response.headers.get("ratelimit-limit", "")
        known = f"default in the code: {default if default is not None else 'unknown'}"
        if not limit.isdigit():
            return f"not reported (HTTP {response.status_code}); {known}"
        text = f"effective: {limit}; {known}"
        if default is None:
            return text
        if int(limit) == default:
            return f"{text} (unchanged)"
        return f"{text} (CHANGED: {int(limit) / default:.0%} of the default)"

    def _code_default(self) -> int | None:
        try:
            match = _FEED_DEFAULT.search(self._source.read_text(encoding="utf-8"))
        except OSError:
            return None
        return int(match.group(1)) if match else None

    def _storage_access(self) -> str:
        rows = self._db.query(_MEDIA_QUERY, max_rows=PROBES).rows
        if not rows:
            return "no published video to test with"
        codes = [
            self._http.head(f"{self._storage_url}/{prefix}/master.m3u8").status_code
            for (prefix,) in rows
        ]
        seen = f"anonymous requests for the {len(codes)} newest published playlists: {codes}"
        if all(code == 200 for code in codes):
            return f"ALLOWED; {seen}"
        if all(code in (401, 403) for code in codes):
            return f"DENIED for all (published media should be publicly readable); {seen}"
        return f"MIXED; {seen}"

    def _worker(self) -> str:
        rows = self._db.query(_WORKER_QUERY, max_rows=2).rows
        if not rows:
            return "no startup entry in the last 7 days"
        (started, latest), *earlier = rows
        shown = _settings(latest)
        text = f"last start {cell(started)}: " + ", ".join(f"{k}={v}" for k, v in shown.items())
        if not earlier:
            return f"{text}\n(no earlier start to compare with)"
        before_at, before = earlier[0]
        old = _settings(before)
        changed = [f"{k}: {old.get(k)} -> {v}" for k, v in shown.items() if old.get(k) != v]
        return (
            f"{text}\nprevious start {cell(before_at)}: "
            + (f"CHANGED {'; '.join(changed)}" if changed else "same logged settings")
            + "\n(a changed secret or address is not logged and would not show here)"
        )

    def _database(self) -> str:
        rows = self._db.query(_LIMIT_QUERY, max_rows=1).rows
        return f"max_connections: {rows[0][0] if rows else 'unknown'}"


def _settings(attrs: object) -> dict[str, str]:
    values = attrs if isinstance(attrs, dict) else {}
    return {name: str(values[name]) for name in WORKER_SETTINGS if name in values}
