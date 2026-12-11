from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from pagerbrain.tools import ToolError
from pagerbrain.tools.git import MAX_DIFF_CHARS, GitArgs, GitTool


def _git(repo: Path, *argv: str, when: str = "2026-12-01T10:00:00+00:00") -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Dev",
        "GIT_AUTHOR_EMAIL": "dev@example.com",
        "GIT_COMMITTER_NAME": "Dev",
        "GIT_COMMITTER_EMAIL": "dev@example.com",
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_DATE": when,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }
    done = subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *argv],  # noqa: S607
        capture_output=True,
        text=True,
        env=env,
        check=True,
    )
    return done.stdout.strip()


@pytest.fixture(scope="module")
def repo(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("reelplane")
    _git(root, "init", "-q", "-b", "main")
    (root / "worker").mkdir()
    (root / "worker" / "queue.go").write_text("package queue\n", encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "feat: queue", when="2026-12-01T10:00:00+00:00")
    (root / "worker" / "queue.go").write_text("package queue\n// lease 30s\n", encoding="utf-8")
    (root / "README.md").write_text("Contact ops@example.com\n" + "x\n" * 4000, encoding="utf-8")
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "fix: shorter lease", when="2026-12-05T10:00:00+00:00")
    return root


def run(repo: Path, **args: object) -> str:
    return GitTool(repo).run(GitArgs.model_validate(args))


def test_recent_commits_lists_files_newest_first(repo: Path) -> None:
    out = run(repo, action="recent_commits")

    first, second = out.split("\n  files: ")[0], out.splitlines()[2]
    assert "2026-12-05T10:00:00" in first and "Dev: fix: shorter lease" in first
    assert "M README.md" not in first
    assert "A README.md, M worker/queue.go" in out
    assert "feat: queue" in second


def test_recent_commits_filters_by_window_and_path(repo: Path) -> None:
    window = run(repo, action="recent_commits", since="2026-12-04T00:00:00Z")
    path = run(repo, action="recent_commits", path="README.md")
    nothing = run(repo, action="recent_commits", until="2026-11-01T00:00:00Z")

    assert "shorter lease" in window and "feat: queue" not in window
    assert path.count("\n  files:") == 1
    assert nothing == "No commits match."


def test_show_commit_caps_the_diff(repo: Path) -> None:
    head = _git(repo, "rev-parse", "--short", "HEAD")

    out = run(repo, action="show_commit", commit=head)
    one_file = run(repo, action="show_commit", commit=head, path="worker/queue.go")

    assert "fix: shorter lease" in out
    assert out.endswith("[diff truncated; pass `path` to see one file]")
    assert len(out) < MAX_DIFF_CHARS + 100
    assert "+// lease 30s" in one_file and "README" not in one_file


@pytest.mark.parametrize(
    "args",
    [
        {"action": "show_commit"},
        {"action": "show_commit", "commit": "--output=/tmp/x"},
        {"action": "show_commit", "commit": "HEAD~1..HEAD"},
        {"action": "recent_commits", "branch": "-all"},
        {"action": "recent_commits", "path": "../secrets"},
        {"action": "recent_commits", "path": "/etc/passwd"},
        {"action": "recent_commits", "path": "C:/Windows"},
        {"action": "recent_commits", "path": "--output=x"},
        {"action": "recent_commits", "max_commits": 500},
        {"action": "push"},
    ],
)
def test_unsafe_arguments_are_refused(args: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        GitArgs.model_validate(args)


def test_unknown_commits_fail_cleanly(repo: Path) -> None:
    with pytest.raises(ToolError, match="git failed"):
        run(repo, action="show_commit", commit="deadbeefdeadbeef")


def test_a_missing_repository_fails_cleanly(tmp_path: Path) -> None:
    with pytest.raises(ToolError, match="no git repository"):
        run(tmp_path, action="recent_commits")
