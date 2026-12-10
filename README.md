# Pagerbrain

**An on-call AI agent for [Reelplane](https://github.com/omadityaxd/reelplane): it notices
trouble, investigates it with read-only tools, and writes an incident report where every claim
cites its evidence.**

> Work in progress, built in phases. Phase 1 (setup and verification) and Phase 2 (Reelplane
> observability: structured logs with correlation ids, a Postgres log store, metric views and
> the read-only `oncall_reader` role, on Reelplane's `observability` branch) are done. The scoreboard,
> architecture and eval results arrive with later phases, and only as measured numbers.

## What it will do

1. **Notice:** detection rules over Reelplane's data (dead letters, failing uploads, a slow
   feed, a silent worker).
2. **Investigate:** hypothesize, gather evidence with read-only tools (SQL, logs, git, health,
   metrics, docs), rule causes out, and change course when the evidence disagrees.
3. **Conclude:** a structured report with a root cause, a confidence, and an evidence ID behind
   every claim, or an honest "not sure".
4. **Propose a fix:** a draft pull request, opened only after a human approves it.

It is measured against a **chaos lab**: a local Reelplane broken in 25+ known ways.

## Quick start (Phase 1)

Needs Docker Desktop, [uv](https://docs.astral.sh/uv/) and a Reelplane checkout
(`REELPLANE_DIR`, default `C:\reelkit`) with its local stack up (`pnpm infra:up`).

```bash
uv sync                      # Python 3.15 + dependencies
cp .env.example .env         # then add an LLM key (see the file for step-by-step instructions)
uv run pagerbrain doctor     # what is configured and reachable (never prints secret values)
```

Development:

```bash
uv run ruff format . && uv run ruff check .
uv run mypy
uv run pytest --cov=pagerbrain
```

## Docs

- [docs/SERVICES.md](docs/SERVICES.md): versions, free tiers, the no-card check, and what
  changed from the original brief.

## License

MIT
