"""`git`: what changed in Reelplane's code, and when.

Runs a fixed set of read-only git commands on the Reelplane checkout. No shell; arguments are
validated (a commit is a hex id or a plain branch name, a path is relative and has no `..`)
and always placed after `--` where git would otherwise read them as options. Diffs are capped
and, like every tool output, redacted.
"""

from __future__ import annotations

import re
import subprocess
from datetime import datetime
from pathlib import Path
from typing import ClassVar, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from pagerbrain.tools.base import Tool, ToolError

GIT_TIMEOUT_S = 15
MAX_DIFF_CHARS = 5000
_REF = re.compile(r"^(?:[0-9a-f]{7,40}|[A-Za-z0-9][A-Za-z0-9._/-]{0,99})$")
_FIELD = "\x1f"


class GitArgs(BaseModel):
    action: Literal["recent_commits", "show_commit"] = Field(
        description="recent_commits: commits in a time window, with files changed. "
        "show_commit: one commit's message, stats and diff."
    )
    since: datetime | None = Field(default=None, description="recent_commits: window start.")
    until: datetime | None = Field(default=None, description="recent_commits: window end.")
    commit: str | None = Field(default=None, description="show_commit: the commit id.")
    path: str | None = Field(
        default=None, max_length=200, description="Only this file or directory (repo-relative)."
    )
    branch: str = Field(default="HEAD", description="recent_commits: the branch to read.")
    max_commits: int = Field(default=15, ge=1, le=50)

    @field_validator("commit", "branch")
    @classmethod
    def _ref(cls, value: str | None) -> str | None:
        if value is not None and value != "HEAD" and (not _REF.match(value) or ".." in value):
            raise ValueError("must be a commit id or a plain branch name")
        return value

    @field_validator("path")
    @classmethod
    def _relative_path(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.replace("\\", "/").strip()
        if (
            not normalized
            or normalized.startswith(("/", "-", ":"))
            or ".." in normalized.split("/")
            or re.match(r"^[A-Za-z]:", normalized)
        ):
            raise ValueError("must be a relative path inside the repository")
        return normalized

    @model_validator(mode="after")
    def _needs_commit(self) -> GitArgs:
        if self.action == "show_commit" and not self.commit:
            raise ValueError("show_commit needs `commit`")
        return self


class GitTool(Tool[GitArgs]):
    name: ClassVar[str] = "git"
    live: ClassVar[bool] = False
    description: ClassVar[str] = (
        "Read Reelplane's git history: recent commits in a time window (author time, subject, "
        "files changed), or one commit's diff. Use it to check whether a deploy or config "
        "change lines up with when a problem started."
    )
    args_model = GitArgs

    def __init__(self, repo: Path) -> None:
        self._repo = repo

    def run(self, args: GitArgs) -> str:
        if args.action == "recent_commits":
            return self._recent(args)
        return self._show(args)

    def _git(self, *argv: str) -> str:
        if not (self._repo / ".git").exists():
            raise ToolError(f"no git repository at {self._repo}")
        try:
            done = subprocess.run(  # noqa: S603 - fixed program, validated arguments, no shell
                ["git", "-C", str(self._repo), "--no-pager", *argv],  # noqa: S607
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=GIT_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise ToolError(f"git took longer than {GIT_TIMEOUT_S} s") from None
        if done.returncode != 0:
            raise ToolError(f"git failed: {done.stderr.strip()[:300]}")
        return done.stdout

    def _recent(self, args: GitArgs) -> str:
        argv = [
            "log",
            f"--max-count={args.max_commits}",
            f"--format=%x1e%h{_FIELD}%aI{_FIELD}%an{_FIELD}%s",
            "--name-status",
            "--no-renames",
        ]
        if args.since:
            argv.append(f"--since={args.since.isoformat()}")
        if args.until:
            argv.append(f"--until={args.until.isoformat()}")
        argv += [args.branch, "--"]
        if args.path:
            argv.append(args.path)
        out = self._git(*argv)
        commits = [chunk.strip() for chunk in out.split("\x1e") if chunk.strip()]
        if not commits:
            return "No commits match."
        lines = []
        for chunk in commits:
            header, *files = chunk.splitlines()
            sha, when, author, subject = header.split(_FIELD, 3)
            changed = [f.replace("\t", " ") for f in files if f.strip()]
            shown = ", ".join(changed[:12]) + (
                f", … {len(changed) - 12} more" if len(changed) > 12 else ""
            )
            lines.append(f"{sha} {when} {author}: {subject}\n  files: {shown or '(none)'}")
        return "\n".join(lines)

    def _show(self, args: GitArgs) -> str:
        assert args.commit is not None  # noqa: S101 - enforced by GitArgs
        argv = ["show", "--stat", "--patch", "--format=%H%n%aI %an%n%n%B", args.commit, "--"]
        if args.path:
            argv.append(args.path)
        out = self._git(*argv)
        if len(out) > MAX_DIFF_CHARS:
            out = f"{out[:MAX_DIFF_CHARS]}\n[diff truncated; pass `path` to see one file]"
        return out
