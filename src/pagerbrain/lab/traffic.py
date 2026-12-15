"""Traffic for the lab: uploads, feed reads and playback, as Reelplane's SDK would send them.

A scenario's symptoms only exist if someone is using the product: a dead worker shows as
uploads that never become ready, a private bucket as players failing to load playlists. The
generator uses only the public API (the same calls as the SDK), never the database.
"""

from __future__ import annotations

import contextlib
import logging
import threading
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("pagerbrain.lab")

HTTP_TIMEOUT_S = 60.0
PLAYS_PER_TICK = 2


class TrafficError(RuntimeError):
    pass


@dataclass
class TrafficStats:
    uploads_started: int = 0
    uploads_completed: int = 0
    upload_failures: int = 0
    feed_reads: int = 0
    feed_failures: int = 0
    plays: int = 0
    play_failures: int = 0
    errors: list[str] = field(default_factory=list)

    def note(self, error: str) -> None:
        if len(self.errors) < 50:
            self.errors.append(error)


class Traffic:
    def __init__(
        self,
        api_url: str,
        publishable_key: str,
        secret_key: str,
        client: httpx.Client | None = None,
    ) -> None:
        self._api = api_url.rstrip("/")
        self._publishable = publishable_key
        self._secret = secret_key
        self._http = client or httpx.Client(timeout=HTTP_TIMEOUT_S)
        self.stats = TrafficStats()
        self._flood_over = threading.Event()
        self._flood: threading.Thread | None = None

    def _api_call(self, method: str, path: str, token: str, body: object = None) -> dict[str, Any]:
        response = self._http.request(
            method,
            f"{self._api}{path}",
            headers={"authorization": f"Bearer {token}"},
            json=body,
        )
        payload = response.json() if response.content else {}
        if response.status_code >= 400 or "data" not in payload:
            message = (payload.get("error") or {}).get("message", response.text[:200])
            raise TrafficError(f"{method} {path}: HTTP {response.status_code}: {message}")
        data: dict[str, Any] = payload["data"]
        return data

    # --- uploads ----------------------------------------------------------------------------
    def upload(self, file: Path, *, title: str, content_type: str = "video/mp4") -> str:
        """A complete multipart upload, like the SDK's uploadVideo. Returns the video id."""
        self.stats.uploads_started += 1
        try:
            video_id = self._upload(file.read_bytes(), title=title, content_type=content_type)
        except (TrafficError, httpx.HTTPError) as error:
            self.stats.upload_failures += 1
            self.stats.note(f"upload: {error}")
            raise
        self.stats.uploads_completed += 1
        return video_id

    def _upload(self, data: bytes, *, title: str, content_type: str) -> str:
        session = self._api_call(
            "POST",
            "/v1/uploads",
            self._secret,
            {
                "contentType": content_type,
                "sizeBytes": len(data),
                "filename": f"{uuid.uuid4().hex[:8]}.mp4",
                "title": title,
            },
        )
        upload = session["upload"]
        video_id, token = upload["videoId"], upload["token"]
        signed = self._api_call("POST", f"/v1/uploads/{video_id}/parts", token, {})
        part_size = int(signed["partSize"])
        parts = []
        for entry in signed["urls"]:
            number = int(entry["partNumber"])
            chunk = data[(number - 1) * part_size : number * part_size]
            put = self._http.put(entry["url"], content=chunk)
            if put.status_code >= 300:
                raise TrafficError(f"PUT part {number}: storage answered HTTP {put.status_code}")
            parts.append({"partNumber": number, "etag": put.headers.get("etag", "")})
        self._api_call("POST", f"/v1/uploads/{video_id}/complete", token, {"parts": parts})
        return str(video_id)

    # --- viewing ----------------------------------------------------------------------------
    def feed(self) -> list[dict[str, Any]]:
        self.stats.feed_reads += 1
        try:
            page = self._api_call("GET", "/v1/feeds/latest?limit=10", self._publishable)
        except (TrafficError, httpx.HTTPError, ValueError) as error:
            self.stats.feed_failures += 1
            self.stats.note(f"feed: {error}")
            return []
        items = page.get("items", page) if isinstance(page, dict) else page
        return [item for item in items if isinstance(item, dict)]

    def play(self, video: dict[str, Any]) -> None:
        """Loads the playlist as a player would, then reports what happened."""
        url = video.get("hlsUrl") or (video.get("playback") or {}).get("hlsUrl")
        video_id = str(video.get("id", ""))
        session = uuid.uuid4().hex
        self.stats.plays += 1
        events: list[dict[str, Any]]
        try:
            status = self._http.get(url).status_code if url else 0
        except httpx.HTTPError as error:
            status = 0
            self.stats.note(f"play: {error}")
        if 200 <= status < 300:
            events = [
                {"videoId": video_id, "sessionId": session, "type": "ttff", "valueMs": 420},
                {"videoId": video_id, "sessionId": session, "type": "watch", "valueMs": 3500},
            ]
        else:
            self.stats.play_failures += 1
            reason = f"manifest load failed: HTTP {status}" if status else "manifest unreachable"
            events = [
                {
                    "videoId": video_id,
                    "sessionId": session,
                    "type": "error",
                    "data": {"message": reason},
                },
            ]
        with contextlib.suppress(TrafficError, httpx.HTTPError):
            self._api_call("POST", "/v1/playback-events", self._publishable, {"events": events})

    # --- a runaway client --------------------------------------------------------------------
    def start_flood(self, per_second: float) -> None:
        """Reads the feed at a steady rate, whatever the answer, and apart from the viewers'
        statistics. It ends with this process if `stop_flood` is never called."""
        self._flood_over.clear()

        def loop() -> None:
            while not self._flood_over.wait(1 / per_second):
                with contextlib.suppress(httpx.HTTPError):
                    self._http.get(
                        f"{self._api}/v1/feeds/latest?limit=10",
                        headers={"authorization": f"Bearer {self._publishable}"},
                    )

        self._flood = threading.Thread(target=loop, name="lab-flood", daemon=True)
        self._flood.start()

    def stop_flood(self) -> None:
        self._flood_over.set()
        if self._flood:
            self._flood.join(timeout=HTTP_TIMEOUT_S)
            self._flood = None

    def browse(self) -> None:
        """One viewer visit: read the feed, play the first few videos."""
        for video in self.feed()[:PLAYS_PER_TICK]:
            self.play(video)


class Background:
    """Keeps viewers browsing (and, optionally, uploading) until stopped."""

    def __init__(
        self,
        traffic: Traffic,
        clip: Path,
        *,
        browse_every_s: float = 4.0,
        upload_every_s: float | None = 45.0,
        title: str = "lab clip",
    ) -> None:
        self._traffic = traffic
        self._clip = clip
        self._browse_every = browse_every_s
        self._upload_every = upload_every_s
        self._title = title
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="lab-traffic", daemon=True)

    def __enter__(self) -> Background:
        self._thread.start()
        return self

    def __exit__(self, *exc: object) -> None:
        self._stop.set()
        self._thread.join(timeout=HTTP_TIMEOUT_S * 2)

    def _loop(self) -> None:
        since_upload = 0.0
        while not self._stop.is_set():
            with contextlib.suppress(Exception):
                self._traffic.browse()
            since_upload += self._browse_every
            if self._upload_every is not None and since_upload >= self._upload_every:
                since_upload = 0.0
                with contextlib.suppress(Exception):
                    self._traffic.upload(self._clip, title=self._title)
            self._stop.wait(self._browse_every)
