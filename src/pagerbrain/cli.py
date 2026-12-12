"""Command line entry point: `pagerbrain <command>`."""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver

from pagerbrain import __version__
from pagerbrain.agent.budget import Budget, DailyUsage, MemoryDailyUsage
from pagerbrain.agent.graph import Deps
from pagerbrain.agent.render import render_report, render_timeline, timeline_line
from pagerbrain.agent.run import Investigator, Outcome
from pagerbrain.agent.schemas import Alert
from pagerbrain.agent.store import open_agent_database
from pagerbrain.config import Settings, load_settings
from pagerbrain.doctor import Status, format_report, run_all
from pagerbrain.lab.cli import add_commands, run_eval, run_lab
from pagerbrain.llm import LlmError, build_chat_model
from pagerbrain.tools import build_tools


def budget_from(settings: Settings) -> Budget:
    return Budget(
        max_tool_calls=settings.agent_max_tool_calls,
        max_tokens=settings.agent_max_tokens,
        max_seconds=settings.agent_max_seconds,
        daily_tokens=settings.agent_daily_tokens,
    )


@contextmanager
def investigator(settings: Settings) -> Iterator[Investigator]:
    """An investigator with durable checkpoints in the agent's database when one is set."""
    checkpointer: BaseCheckpointSaver[Any] | None = None
    daily: DailyUsage = MemoryDailyUsage()
    url = settings.pagerbrain_database_url
    with _agent_db(url.get_secret_value() if url else None) as db:
        if db is not None:
            checkpointer, daily = db.checkpointer, db.daily
        else:
            print("(PAGERBRAIN_DATABASE_URL not set: checkpoints in memory, no resume)")
        deps = Deps(
            model=build_chat_model(settings),
            tools=build_tools(settings),
            budget=budget_from(settings),
            daily=daily,
        )
        yield Investigator(deps, checkpointer)


@contextmanager
def _agent_db(url: str | None) -> Iterator[Any]:
    if not url:
        yield None
        return
    with open_agent_database(url) as db:
        yield db


def _progress(entry: dict[str, Any]) -> None:
    print(f"  {entry['at'][11:19]} {timeline_line(entry)}", flush=True)


def _print(outcome: Outcome) -> None:
    print()
    print(render_report(outcome))
    print()
    print(render_timeline(outcome))
    print(f"\ninvestigation id: {outcome.thread_id}")


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pagerbrain", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="check configuration and local services")
    start = commands.add_parser("investigate", help="investigate an alert now")
    start.add_argument("title", help="what is wrong, e.g. 'uploads failing since 14:05'")
    start.add_argument("--details", default="", help="more alert text")
    start.add_argument("--id", dest="thread_id", help="investigation id (default: new)")
    again = commands.add_parser("resume", help="resume an interrupted investigation")
    again.add_argument("thread_id")
    add_commands(commands)

    args = parser.parse_args(argv)
    # Retries and rate-limit waits go to stderr, so a slow investigation shows why.
    logging.basicConfig(level=logging.WARNING, format="  %(message)s", stream=sys.stderr)
    settings = load_settings()
    if args.command == "doctor":
        checks = run_all(settings)
        print(format_report(checks))
        return 1 if any(c.status is Status.FAIL for c in checks) else 0
    if args.command == "lab":
        return run_lab(args, settings)
    if args.command == "eval":
        return run_eval(args, settings)
    try:
        with investigator(settings) as agent:
            if args.command == "investigate":
                alert = Alert(title=args.title, details=args.details)
                _print(agent.start(alert, args.thread_id, on_step=_progress))
            else:
                _print(agent.resume(args.thread_id, on_step=_progress))
    except (LlmError, LookupError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
