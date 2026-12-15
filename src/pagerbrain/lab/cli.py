"""`pagerbrain lab ...` and `pagerbrain eval ...`: the chaos lab and the eval runner."""

from __future__ import annotations

import argparse
from pathlib import Path

from pagerbrain.config import LlmProvider, Settings
from pagerbrain.evals.regrade import regrade_results
from pagerbrain.evals.report import write_report
from pagerbrain.evals.runner import EvalRunner, RunSpec, run_agents
from pagerbrain.evals.scenarios import load_scenario, load_scenarios
from pagerbrain.lab.env import LabPaths
from pagerbrain.lab.faults import Faults
from pagerbrain.lab.stack import Lab
from pagerbrain.lab.traffic import Traffic

REPO = Path(__file__).resolve().parents[3]
RESULTS = REPO / "evals" / "results"


def add_commands(commands: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    lab = commands.add_parser("lab", help="the chaos lab: a throwaway local Reelplane")
    lab_cmds = lab.add_subparsers(dest="lab_command", required=True)
    up = lab_cmds.add_parser("up", help="build and start the lab, migrate, seed, start the API")
    up.add_argument("--no-build", action="store_true", help="reuse the built worker image")
    lab_cmds.add_parser("reset", help="a fresh database and default settings")
    down = lab_cmds.add_parser("down", help="stop the lab")
    down.add_argument("--volumes", action="store_true", help="also delete its data")
    lab_cmds.add_parser("status", help="what is running, and any fault left injected")
    for name in ("inject", "revert"):
        cmd = lab_cmds.add_parser(name, help=f"{name} one scenario's fault by hand")
        cmd.add_argument("scenario")

    ev = commands.add_parser("eval", help="run scenarios against a model and grade them")
    ev_cmds = ev.add_subparsers(dest="eval_command", required=True)
    run = ev_cmds.add_parser("run", help="run (or resume) an eval; finished runs are kept")
    which = run.add_mutually_exclusive_group(required=True)
    which.add_argument("--provider", type=LlmProvider)
    which.add_argument(
        "--agent",
        type=parse_agent,
        action="append",
        metavar="PROVIDER/MODEL[@EFFORT]",
        help="repeat it to have several models take turns on the lab, the first with priority",
    )
    run.add_argument("--model")
    run.add_argument("--reasoning-effort", choices=["low", "medium", "high"])
    run.add_argument("--profile", choices=["compact", "phase4"], default="compact")
    run.add_argument("--judge-provider", type=LlmProvider)
    run.add_argument("--judge-model")
    run.add_argument("--scenarios", help="comma-separated names (default: all)")
    run.add_argument(
        "--holdout",
        action="store_true",
        help="the held-out scenarios instead: final evaluation only, never while tuning",
    )
    run.add_argument("--repeats", type=int, default=2)
    run.add_argument("--no-baseline", action="store_true")
    run.add_argument("--results", type=Path, default=RESULTS)
    check = ev_cmds.add_parser("check", help="do the faults show their symptoms? No model calls")
    check.add_argument("--scenarios", help="comma-separated names (default: all)")
    check.add_argument("--holdout", action="store_true", help="the held-out scenarios instead")
    regrade = ev_cmds.add_parser("regrade", help="grade saved runs again with the current keys")
    regrade.add_argument("--results", type=Path, default=RESULTS)
    report = ev_cmds.add_parser("report", help="summarise saved results, per model")
    report.add_argument("--results", type=Path, default=RESULTS)
    report.add_argument("--out", type=Path, help="also write the Markdown here")


def parse_agent(text: str) -> tuple[LlmProvider, str, str | None]:
    """`groq/openai/gpt-oss-120b@low` -> (groq, openai/gpt-oss-120b, low)."""
    name, _, effort = text.partition("@")
    provider, _, model = name.partition("/")
    if not model or effort not in {"", "low", "medium", "high"}:
        raise argparse.ArgumentTypeError(f"{text!r} is not PROVIDER/MODEL[@low|medium|high]")
    try:
        return LlmProvider(provider), model, effort or None
    except ValueError:
        raise argparse.ArgumentTypeError(f"unknown provider {provider!r}") from None


def _lab(settings: Settings) -> Lab:
    return Lab(LabPaths(REPO, settings.reelplane_dir))


def run_lab(args: argparse.Namespace, settings: Settings) -> int:
    lab = _lab(settings)
    command = args.lab_command
    if command == "up":
        lab.up(build=not args.no_build)
        print("lab up: API http://127.0.0.1:3100, Postgres 127.0.0.1:55432, storage :55900")
    elif command == "reset":
        lab.reset()
        print("lab reset")
    elif command == "down":
        lab.down(volumes=args.volumes)
        print("lab down")
    elif command == "status":
        for service in ("postgres", "storage", "worker"):
            print(f"{service}: {'running' if lab.service_running(service) else 'stopped'}")
        print(f"api pid: {lab.state.api_pid or '-'}")
        print(f"fault injected: {lab.state.active_fault or 'none'}")
    else:
        scenario = load_scenario(lab.paths.scenarios / args.scenario)
        traffic = Traffic("http://127.0.0.1:3100", lab.state.publishable_key, lab.state.secret_key)
        scenario.script(command)(Faults(lab, traffic))
        lab.state.active_fault = scenario.name if command == "inject" else ""
        lab.save()
        print(f"{command}ed {scenario.name}")
    return 0


def run_eval(args: argparse.Namespace, settings: Settings) -> int:
    if args.eval_command == "report":
        text = write_report(args.results, args.out)
        print(text)
        return 0
    lab = _lab(settings)
    if args.eval_command == "regrade":
        print("\n".join(regrade_results(args.results, lab.paths.scenarios)) or "No grade changed.")
        return 0
    names = [n.strip() for n in args.scenarios.split(",")] if args.scenarios else None
    scenarios = load_scenarios(lab.paths.scenarios, names, holdout=args.holdout)
    if args.eval_command == "check":
        checker = EvalRunner(lab, settings, RunSpec(provider=LlmProvider.FAKE), RESULTS)
        with lab.exclusive():
            failed = 0
            for scenario in scenarios:
                outcome = checker.check(scenario)
                failed += not outcome.startswith("ok")
                print(f"{scenario.name}: {outcome}", flush=True)
        return 1 if failed else 0
    agents = args.agent or [(args.provider, args.model, args.reasoning_effort)]
    runners = [
        EvalRunner(
            lab,
            settings,
            RunSpec(
                provider=provider,
                model=model,
                reasoning_effort=effort,
                profile=args.profile,
                judge_provider=args.judge_provider,
                judge_model=args.judge_model,
                repeats=args.repeats,
                baseline=not args.no_baseline,
            ),
            args.results,
            say=lambda s: print(s, flush=True),
        )
        for provider, model, effort in agents
    ]
    run_agents(runners, scenarios)
    return 0
