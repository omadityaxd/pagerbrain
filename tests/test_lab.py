from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from pagerbrain.config import Settings
from pagerbrain.lab import env as lab_env
from pagerbrain.lab.faults import Faults, sigv4_headers
from pagerbrain.lab.stack import Lab, LabError, LabState
from pagerbrain.lab.traffic import Traffic, TrafficError


# --- the localhost guard ---------------------------------------------------------------------
def test_local_urls_pass() -> None:
    lab_env.assert_local(
        {"A": "postgres://u:p@127.0.0.1:5/db", "B": "http://localhost:3", "C": "http://storage:9"}
    )


@pytest.mark.parametrize(
    "value",
    ["https://abc.supabase.co", "postgres://u:p@db.example.com:5432/x", "a, http://evil.test/x"],
)
def test_any_remote_url_stops_the_lab(value: str) -> None:
    with pytest.raises(lab_env.NotLocalError):
        lab_env.assert_local({"X": value})


def test_reelplane_env_overrides_everything_that_could_point_elsewhere() -> None:
    env = lab_env.reelplane_env(pepper="p" * 32, cron_secret="c", overrides={})
    assert env["DATABASE_URL"].startswith("postgres://reelplane:reelplane@127.0.0.1:55432/")
    assert env["NEXT_PUBLIC_SUPABASE_URL"] == lab_env.UNUSED_URL
    with pytest.raises(lab_env.NotLocalError):
        lab_env.reelplane_env(
            pepper="p", cron_secret="c", overrides={"STORAGE_ENDPOINT": "https://s3.amazonaws.com"}
        )


def test_process_env_drops_inherited_reelplane_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DATABASE_URL", "postgres://prod")
    monkeypatch.setenv("STORAGE_ENDPOINT", "https://prod")
    env = lab_env.process_env({"X": "1"})
    assert "DATABASE_URL" not in env
    assert "STORAGE_ENDPOINT" not in env
    assert env["X"] == "1"


def test_lab_settings_point_the_tools_at_the_lab() -> None:
    settings = lab_env.lab_settings(Settings(_env_file=None), "pw")
    assert settings.reelplane_reader_database_url is not None
    assert "127.0.0.1:55432" in settings.reelplane_reader_database_url.get_secret_value()
    assert settings.reelplane_api_url == "http://localhost:3100"


# --- request signing -------------------------------------------------------------------------
def test_sigv4_is_deterministic_and_well_formed() -> None:
    now = datetime(2026, 12, 11, 9, 0, tzinfo=UTC)
    a = sigv4_headers(
        "DELETE",
        "http://localhost:55900/reelplane?policy",
        b"",
        access_key="k",
        secret_key="s",
        now=now,
    )
    b = sigv4_headers(
        "DELETE",
        "http://localhost:55900/reelplane?policy",
        b"",
        access_key="k",
        secret_key="s",
        now=now,
    )
    c = sigv4_headers(
        "DELETE",
        "http://localhost:55900/reelplane?policy",
        b"",
        access_key="k",
        secret_key="other",
        now=now,
    )
    assert a == b
    assert a["authorization"] != c["authorization"]
    assert a["authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=k/20261211/us-east-1/s3/aws4_request"
    )
    assert a["x-amz-date"] == "20261211T090000Z"


# --- state and commands ----------------------------------------------------------------------
class Recorder:
    def __init__(self, stdout: str = "") -> None:
        self.calls: list[list[str]] = []
        self.stdout = stdout

    def __call__(self, args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        self.calls.append([str(a) for a in args])
        return subprocess.CompletedProcess(args, 0, self.stdout, "")


def make_lab(tmp_path: Path, stdout: str = "") -> tuple[Lab, Recorder]:
    recorder = Recorder(stdout)
    paths = lab_env.LabPaths(tmp_path, tmp_path / "reelkit")
    return Lab(paths, run=recorder), recorder


def test_state_round_trips_and_keeps_its_secrets(tmp_path: Path) -> None:
    path = tmp_path / "lab.json"
    state = LabState(project_id="p", active_fault="02")
    state.save(path)
    loaded = LabState.load(path)
    assert loaded == state
    assert len(loaded.pepper) >= 32
    data = json.loads(path.read_text(encoding="utf-8"))
    data["unknown_field"] = 1
    path.write_text(json.dumps(data), encoding="utf-8")
    assert LabState.load(path).project_id == "p"


def test_seed_parses_the_printed_keys(tmp_path: Path) -> None:
    out = (
        "Project 1234 created. These keys are shown ONCE:\n"
        "  publishable: rp_pub_abc\n  secret:      rp_sec_xyz\n"
    )
    lab, _ = make_lab(tmp_path, out)
    lab.seed()
    assert (lab.state.project_id, lab.state.publishable_key, lab.state.secret_key) == (
        "1234",
        "rp_pub_abc",
        "rp_sec_xyz",
    )
    assert LabState.load(tmp_path / "chaos" / ".state" / "lab.json").secret_key == "rp_sec_xyz"


def test_seed_without_keys_is_an_error(tmp_path: Path) -> None:
    lab, _ = make_lab(tmp_path, "nothing useful")
    with pytest.raises(LabError):
        lab.seed()


def test_worker_settings_are_a_recreate_with_known_names_only(tmp_path: Path) -> None:
    lab, calls = make_lab(tmp_path)
    lab.set_worker_env({"FFMPEG_PRESET": "bogus"})
    assert calls.calls[-1][-4:] == ["-d", "--no-deps", "--force-recreate", "worker"]
    assert lab.state.worker_env == {"FFMPEG_PRESET": "bogus"}
    with pytest.raises(LabError):
        lab.set_worker_env({"DATABASE_URL": "x"})


def test_compose_targets_the_lab_project_only(tmp_path: Path) -> None:
    lab, calls = make_lab(tmp_path)
    lab.compose("ps")
    assert calls.calls[0][1:5] == ["compose", "-p", "pagerbrain-lab", "-f"]


def test_faults_use_docker_from_outside(tmp_path: Path) -> None:
    lab, calls = make_lab(tmp_path)
    faults = Faults(lab, Traffic("http://x", "pk", "sk"))
    faults.stop("worker")
    faults.kill("worker")
    assert calls.calls[0][1:] == ["stop", "pagerbrain-lab-worker-1"]
    assert calls.calls[1][1:] == ["kill", "--signal", "KILL", "pagerbrain-lab-worker-1"]
    with pytest.raises(LabError):
        faults.hold_sessions("bad name; rm", 1, "select 1")
    path = faults.corrupt_file("broken.mp4", size=1000)
    assert path.stat().st_size == 1000
    assert path.read_bytes() == faults.corrupt_file("broken.mp4", size=1000).read_bytes()


# --- traffic ---------------------------------------------------------------------------------
def fake_api(statuses: dict[str, int]) -> httpx.Client:
    def handle(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/v1/uploads":
            return httpx.Response(201, json={"data": {"upload": {"videoId": "v1", "token": "t"}}})
        if path.endswith("/parts"):
            return httpx.Response(
                200,
                json={
                    "data": {
                        "partSize": 4,
                        "urls": [
                            {"partNumber": 1, "url": "http://storage/p1"},
                            {"partNumber": 2, "url": "http://storage/p2"},
                        ],
                    }
                },
            )
        if path.endswith("/complete"):
            return httpx.Response(200, json={"data": {"id": "v1"}})
        if path.startswith("/v1/feeds"):
            code = statuses.get("feed", 200)
            if code != 200:
                return httpx.Response(code, json={"error": {"message": "slow down"}})
            return httpx.Response(
                200,
                json={
                    "data": {
                        "items": [{"id": "v1", "playback": {"hlsUrl": "http://storage/v1.m3u8"}}]
                    }
                },
            )
        if path == "/v1/playback-events":
            return httpx.Response(202, json={"data": {}})
        if request.url.host == "storage":
            return httpx.Response(statuses.get("storage", 200), headers={"etag": '"e"'})
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handle))


def test_an_upload_sends_every_part_and_completes(tmp_path: Path) -> None:
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"12345678")
    traffic = Traffic("http://api", "pk", "sk", client=fake_api({}))
    assert traffic.upload(clip, title="t") == "v1"
    assert traffic.stats.uploads_completed == 1


def test_a_storage_failure_fails_the_upload(tmp_path: Path) -> None:
    clip = tmp_path / "c.mp4"
    clip.write_bytes(b"12345678")
    traffic = Traffic("http://api", "pk", "sk", client=fake_api({"storage": 503}))
    with pytest.raises(TrafficError):
        traffic.upload(clip, title="t")
    assert traffic.stats.upload_failures == 1


def test_browsing_reports_playback_failures() -> None:
    traffic = Traffic("http://api", "pk", "sk", client=fake_api({"storage": 403}))
    traffic.browse()
    assert (traffic.stats.plays, traffic.stats.play_failures) == (1, 1)
    ok = Traffic("http://api", "pk", "sk", client=fake_api({}))
    ok.browse()
    assert ok.stats.play_failures == 0


def test_a_rejected_feed_is_counted() -> None:
    traffic = Traffic("http://api", "pk", "sk", client=fake_api({"feed": 429}))
    assert traffic.feed() == []
    assert traffic.stats.feed_failures == 1
    assert "429" in traffic.stats.errors[0]


def test_only_one_runner_uses_the_lab(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lab, _ = make_lab(tmp_path)
    lock = tmp_path / "chaos" / ".state" / "runner.lock"
    with lab.exclusive():
        assert lock.read_text(encoding="utf-8").isdigit()
    assert not lock.exists()
    lock.write_text("424242", encoding="utf-8")
    monkeypatch.setattr(Lab, "_pid_alive", staticmethod(lambda pid: True))
    with pytest.raises(LabError, match="another eval runner"), lab.exclusive():
        pass
    monkeypatch.setattr(Lab, "_pid_alive", staticmethod(lambda pid: False))
    with lab.exclusive():  # a dead runner's lock is taken over
        pass
