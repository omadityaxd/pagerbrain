"""Command line entry point: `pagerbrain <command>`."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from pagerbrain import __version__
from pagerbrain.config import load_settings
from pagerbrain.doctor import Status, format_report, run_all


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="pagerbrain", description=__doc__)
    parser.add_argument("--version", action="version", version=__version__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("doctor", help="check configuration and local services")

    args = parser.parse_args(argv)
    if args.command == "doctor":
        checks = run_all(load_settings())
        print(format_report(checks))
        return 1 if any(c.status is Status.FAIL for c in checks) else 0
    parser.error(f"unknown command {args.command}")  # unreachable: argparse enforces choices
    return 2


if __name__ == "__main__":
    sys.exit(main())
