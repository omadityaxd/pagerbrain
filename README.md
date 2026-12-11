# Pagerbrain

**An on-call AI agent for [Reelplane](https://github.com/omadityaxd/reelplane): it notices
trouble, investigates it with read-only tools, and writes an incident report where every claim
cites its evidence.**

> Work in progress, built in phases. Done so far: Phase 1 (setup and verification), Phase 2
> (Reelplane observability: structured logs with correlation ids, a Postgres log store, metric
> views and the read-only `oncall_reader` role) and Phase 3 (the six read-only tools). The
> scoreboard, architecture and eval results arrive with later phases, and only as measured
> numbers.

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

The tool tests marked `integration` build a throwaway database from Reelplane's migrations on
the local Postgres (`TEST_POSTGRES_ADMIN_URL`, default Reelplane's docker-compose one) and read
it as the real `oncall_reader` role. For the session they give that role LOGIN with a random
password, then put it back to NOLOGIN. Without Postgres they skip; in CI they must run.

## The tools

Six read-only tools ([src/pagerbrain/tools/](src/pagerbrain/tools/)): `sql`, `logs`,
`metrics`, `health`, `git` and `docs`. Every call goes through one toolbox that validates the
arguments, runs the tool and catches its failures. It then redacts keys, tokens, emails and IP
addresses, caps the size and records the result as numbered evidence (`E1`, `E2`, …) for the
report to cite.

SQL has two safety layers. First, the database role: `oncall_reader` can read only the
`oncall` views, in read-only transactions with a 5 s timeout. Second, a parser that accepts
exactly one SELECT, over `oncall` views only, without writes or dangerous functions. The tests
check both layers separately.

## Docs

- [docs/SERVICES.md](docs/SERVICES.md): versions, free tiers, the no-card check, and what
  changed from the original brief.

## License

MIT
