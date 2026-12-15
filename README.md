# Pagerbrain

**An on-call AI agent for [Reelplane](https://github.com/omadityaxd/reelplane): it notices
trouble, investigates it with read-only tools, and writes an incident report where every claim
cites its evidence.**

> Work in progress, built in phases. Done so far: Phase 1 (setup and verification), Phase 2
> (Reelplane observability: structured logs with correlation ids, a Postgres log store, metric
> views and the read-only `oncall_reader` role), Phase 3 (the read-only tools), Phase 4
> (the investigation graph) and Phase 5 (the chaos lab, 25 scenarios, 15 of them held out,
> the grader, the baseline and a resumable eval runner). The scoreboard, architecture and eval results arrive with later
> phases, and only as measured numbers.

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

## Investigating

```bash
uv run pagerbrain investigate "Videos stuck in processing" --details "since 14:05"
uv run pagerbrain resume <investigation id>     # after a crash (needs PAGERBRAIN_DATABASE_URL)
```

The investigation is a LangGraph graph ([src/pagerbrain/agent/graph.py](src/pagerbrain/agent/graph.py)):

1. **Triage:** an automatic health snapshot; the model classifies the symptom, what it
   affects and when it started.
2. **Hypothesize:** an automatic search of Reelplane's docs and the runbooks; 2 to 4 ranked
   causes, each with the cheapest test that could confirm or rule it out.
3. **Evidence loop:** each turn, the model notes what the newest evidence shows, re-ranks the
   hypotheses and picks the next tool call. Repeated calls are skipped (and still counted).
4. **Verify:** before concluding, one call aimed at disproving the leading hypothesis. If it
   does, back to the loop (bounded).
5. **Report:** a structured report where every claim carries evidence ids. The citation
   validator rejects uncited claims and invented ids; the model rewrites it (bounded), or the
   report becomes an honest abstain.

Every step is checkpointed to Postgres, so a killed process resumes from its last step (a test
kills one with `os._exit` mid-investigation). Budgets are hard: tool calls, tokens, active time
(enforced inside each model call as a deadline) and a daily token cap. Running out, a model
error or tools that keep failing end in a partial report of what is known, never a crash or a
hang. The model sees tool output and the alert only inside delimiters their content can't
close, and is told that anything inside them is data, never instructions.

## The tools

Seven read-only tools ([src/pagerbrain/tools/](src/pagerbrain/tools/)): `sql`, `logs`,
`metrics`, `health`, `config` (settings as observed from outside, never secrets), `git` and `docs`. Every call goes through one toolbox that validates the
arguments, runs the tool and catches its failures. It then redacts keys, tokens, emails and IP
addresses, caps the size and records the result as numbered evidence (`E1`, `E2`, …) for the
report to cite.

SQL has two safety layers. First, the database role: `oncall_reader` can read only the
`oncall` views, in read-only transactions with a 5 s timeout. Second, a parser that accepts
exactly one SELECT, over `oncall` views only, without writes or dangerous functions. The tests
check both layers separately.

Logs and metrics live in Reelplane's own database, so every log or metric result starts with a
telemetry line: how recent the newest entries are, and whether the database is under pressure.
An empty result is then not mistaken for good health.

## Docs

- [docs/SERVICES.md](docs/SERVICES.md): versions, free tiers, the no-card check, and what
  changed from the original brief.
- [docs/CHAOS_LAB.md](docs/CHAOS_LAB.md): the chaos lab, the scenarios, and how to run (and
  resume) an eval.
- [docs/EVALS.md](docs/EVALS.md): the results so far, agent against baseline, with the failures
  explained.

## License

MIT
