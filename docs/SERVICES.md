# Services: versions, free tiers and the no-card check

Checked on **2026-12-10**. Free tiers change often; re-check anything marked _verify_ before
relying on it. Library versions come from the PyPI and GitHub release APIs on that day.

## Name

"Responder" is a weak name on GitHub and PyPI: `SpiderLabs/Responder` / `lgandx/Responder` is a
well-known network-poisoning pentest tool (~4.9k stars, 4,751 repos match the name), and
`responder` on PyPI is an existing web framework. Candidates checked the same day:

| Name                    | PyPI | GitHub repos with the name | github.com/&lt;name&gt; |
| ----------------------- | ---- | -------------------------- | ----------------------- |
| **Pagerbrain** (chosen) | free | 0                          | free                    |
| Reelmedic               | free | 0                          | not checked             |
| IncidentScope           | free | 2 (tiny)                   | not checked             |

**Pagerbrain**: the pager goes off, and it thinks before it answers. It is generic enough to
point at systems other than Reelplane later. The Python package and CLI are `pagerbrain`.

## Toolchain

| Tool                            | Version                | Notes                                                                    |
| ------------------------------- | ---------------------- | ------------------------------------------------------------------------ |
| Python                          | 3.15                   | 3.15.3 is current; uv ships 3.15.2 today. EOL 2031-10                    |
| uv (packaging, venv, lockfile)  | 0.13.13                | `uv_build` backend                                                       |
| LangGraph                       | 1.3.2                  | Phase 4. `StateGraph` + Postgres checkpointer for durable runs           |
| langgraph-checkpoint-postgres   | 3.3.0                  | Phase 4                                                                  |
| psycopg (3) + psycopg-pool      | 3.3.10 / 3.3.4         |                                                                          |
| Pydantic / pydantic-settings    | 2.14.4 / 2.16.4        |                                                                          |
| FastAPI / Uvicorn               | 0.166.0 / 0.56.0       | Phase 7                                                                  |
| httpx                           | 0.29.0                 |                                                                          |
| (no LLM SDKs)                   | n/a                    | Changed in Phase 4: plain HTTPS through httpx, see note 7               |
| sqlglot                         | 30.40.0                | Phase 3: parse SQL, allow `SELECT` only (second layer after the DB role) |
| Ruff (lint + format)            | 0.17.6                 |                                                                          |
| mypy (strict)                   | 2.4.1                  | Chosen over `ty` 1.3 for its mature Pydantic plugin                      |
| pytest / pytest-cov             | 9.2.0 / 7.x            |                                                                          |
| Toxiproxy (network faults)      | 2.13.0                 | Still maintained (release 2026-10-14). Phase 5                           |
| RustFS (local S3)               | 1.0.4 (1.0.7 latest)   | **Replaces MinIO**, see below                                            |
| Docker Engine (Desktop)         | 29.1.3                 | Installed                                                                |
| Postgres (lab)                  | 18.6                   | Same image as Reelplane                                                  |

## Services

| Service                    | Role                                   | Free tier (as reported)                                                                                                                                                                                                                 | Card?                     | Verdict                                                    |
| -------------------------- | -------------------------------------- | --------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------- | ---------------------------------------------------------- |
| **Gemini API** (AI Studio) | Default LLM                            | Per-model limits are no longer published; AI Studio shows them per project. Reports conflict: Flash at 5 RPM / **20 requests a day** and Flash-Lite 15 RPM / 500 a day (an Oct 2026 reading) vs ~1,500 a day elsewhere. _verify_ | No (don't enable billing) | OK for development; **likely too small for the eval runs** |
| Groq                       | Alternative LLM; likely eval workhorse | Per-model, per-org limits, e.g. ~30 RPM / 1,000 a day on gpt-oss-120b. Over the limit: a 429, never a charge. One unconfirmed report of lower caps from 2026-12-14. _verify_                                                         | No                        | OK, optional                                               |
| Ollama (local)             | Offline LLM fallback                   | Free, runs on the laptop (RTX 4060, 8 GB: ~7–8B models)                                                                                                                                                                                | n/a                       | Added: unlimited, offline option for repeated eval runs    |
| Anthropic (Claude)         | Optional LLM / judge                   | **No free API tier**: prepaid credits                                                                                                                                                                                                   | Yes                       | Optional only; never the default                           |
| Supabase                   | Agent tables in prod (separate schema) | 2 active projects, 500 MB DB, 5 GB egress; pauses after 7 days idle. Reelplane already uses one project                                                                                                                                | No                        | OK: reuse Reelplane's project, schema `pagerbrain`         |
| Vercel (Hobby)             | Public read-only scoreboard            | Free, non-commercial; ~100 GB/month transfer; paused (never billed) over the limits                                                                                                                                                    | No                        | OK: a static page that works with the laptop off           |
| GitHub                     | Repo, CI, CodeQL, Dependabot, token    | Free for public repos                                                                                                                                                                                                                   | No                        | OK                                                         |
| Telegram Bot API           | Notifications                          | Free; our volume is one message per investigation (the free broadcast limit is 30 msg/s)                                                                                                                                               | No                        | OK, optional                                               |
| Toxiproxy                  | Chaos lab network faults               | Open source (MIT), local Docker                                                                                                                                                                                                         | n/a                       | OK                                                         |
| MinIO                      | (named in the brief)                   | No longer distributed as free images (Oct 2025); repo archived                                                                                                                                                                         | n/a                       | **Replaced by RustFS**, as Reelplane already did           |

## What changed from the brief, and why

1. **"Responder" → "Pagerbrain"** (see Name).
2. **MinIO → RustFS** in the chaos lab: Reelplane already runs RustFS locally, for the same
   reason. Fault injection works the same way (stop the container, rotate credentials, change a
   bucket policy, fill a volume).
3. **Gemini stays the default, but evals likely can't run on its free quota alone.** A full eval
   round is about 25 scenarios × 2+ runs × 10–20 model calls, plus judge calls and the baseline:
   roughly 1,000–2,000 requests. That fits Groq's free daily limits, or Ollama (unlimited,
   offline), but not 20–500 Gemini requests a day. The provider is a config change, so the plan
   is: develop on Gemini, run evals on whatever has the quota, and record which model produced
   every number. **This is the main open decision, for Phase 4/5.**
4. **Ollama added** as a no-card, offline provider (not in the brief).
5. **Claude is optional and paid**: the Anthropic API has no free tier, so it's never the default.
6. **Repo layout:** the Python code is one package, `src/pagerbrain/` (subpackages `agent`,
   `tools`, `watcher`, `evals`, `api`), so it installs and type-checks as one unit.
   `chaos/`, `evals/results/`, `web/` and `docs/` stay top-level as the brief laid out.
7. **No LLM SDKs (Phase 4).** Groq, Gemini and Ollama all serve the OpenAI-compatible chat
   API, and Anthropic's Messages API is one small POST, so `pagerbrain.llm` calls them with
   httpx: two clients, one retry policy that waits out rate limits as the provider asks
   (`retry-after`, `x-ratelimit-reset-*`), no three SDKs to keep in step.
8. **Groq free tier, measured (2026-12-11):** this account serves `openai/gpt-oss-120b` and
   `openai/gpt-oss-20b` (not `llama-3.3-70b-versatile`) at **8,000 tokens a minute** and 1,000
   requests a day per model. One investigation is about 10–15 model calls of 1.5–5k tokens, so
   the token-per-minute limit, not the daily one, sets the pace: a few minutes per
   investigation. Prompts are kept small for this reason (older evidence appears as one-line
   notes).
9. **Gemini free tier, measured (2026-12-14):** `gemini-2.5-flash-lite` answers 404, "no longer
   available to new users"; Google names `gemini-3.5-flash-lite` as its replacement. That one
   serves this account at **15 requests a minute** on the free tier. The daily limit is not
   published; the first daily 429 will show it. Gemini sends no rate-limit headers: the wait is
   in the 429's body.

## Reelplane local stack (verified)

`uv run pagerbrain doctor` on 2026-12-10, with Reelplane at `C:\reelkit`:

- Postgres 18.6 up, all 11 migrations applied.
- RustFS storage healthy (`/health`).
- The worker container starts, logs its configuration and runs the cleanup pass, then stops
  cleanly. It **already emits structured JSON logs** (Go `slog`) with job and video ids, so
  Phase 2 mostly needs the API side and a log store.

## Sources

- Gemini: [rate limits (official)](https://ai.google.dev/gemini-api/docs/rate-limits),
  [free tier report](https://imisofts.com/blog/gemini-api-free-tier-limits/),
  [tracker](https://freeinference.dev/providers/google-ai-studio--gemini-api/)
- Groq: [community: free tier](https://community.groq.com/t/is-there-a-free-tier-and-what-are-its-limits/790),
  [community: charges](https://community.groq.com/t/do-i-get-charged-for-anything-on-the-groq-free-plan/832),
  [limits summary](https://neuraplus-ai.github.io/blog/groq-api-free-limits.html)
- Supabase: [pricing](https://supabase.com/docs/pricing),
  [free tier limits 2026](https://automationatlas.io/answers/supabase-free-tier-limits-2026/)
- Vercel: [Hobby plan](https://vercel.com/docs/plans/hobby)
- Telegram: [Bot FAQ (limits)](https://core.telegram.org/bots/faq),
  [Bot API changelog](https://core.telegram.org/bots/api-changelog)
- LangGraph: [durable execution](https://docs.langchain.com/oss/python/langgraph/durable-execution),
  [persistence](https://docs.langchain.com/oss/python/langgraph/persistence)
- MinIO → RustFS: see Reelplane's `docs/SERVICES.md`
