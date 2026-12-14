# Eval results

Does the agent's investigation beat one model call that gets only the alert and the last 50 log
lines (the baseline)? **Not yet, on the one model with a complete set.**

| Model | Status | Agent correct | Baseline correct |
|---|---|---|---|
| Gemini 3.5 Flash-Lite | Complete: 20 of 20 runs | 6 of 20 (30%) | 7 of 20 (35%) |
| Groq gpt-oss-120b | **Partial: 6 of 20 runs, still running** | no score until it finishes | no score until it finishes |

## How it is measured

- 10 scenarios from the [chaos lab](CHAOS_LAB.md), 2 runs each. The agent and the baseline see
  the same live incident and use the same model.
- Both models run with reasoning effort `low` and the `compact` profile.
- Two graders: fixed rules against the answer key, and an LLM judge (`qwen/qwen3.8-27b` on Groq,
  never the model being graded). **The stricter grade counts.**
- Runs cut short from outside (a suspended laptop, a quota) are repeated, not scored.
- With 2 runs per scenario, a difference of one or two runs means nothing.

The raw runs are in [evals/results/](../evals/results/). `uv run pagerbrain eval report` rebuilds
the tables from them.

## Gemini 3.5 Flash-Lite (complete, 2026-12-14)

| | Agent | Baseline |
|---|---|---|
| Correct | **6** | **7** |
| Partial | 7 | 4 |
| Wrong | 5 | 6 |
| Abstained | 2 | 3 |
| Tokens per run | 23,709 ± 10,277 | 6,077 ± 728 |
| Seconds per run | 25 ± 10 | 2 ± 1 |

| Scenario | Agent | Baseline |
|---|---|---|
| 01 worker crashed | partial, correct | correct, correct |
| 02 worker stopped cleanly | correct, correct | partial, correct |
| 03 storage down | correct, abstained | wrong, wrong |
| 04 bucket private | abstained, partial | abstained, wrong |
| 05 connection exhaustion | wrong, wrong | wrong, wrong |
| 06 lock held by a long transaction | wrong, wrong | abstained, wrong |
| 07 rate limit near zero | partial, wrong | partial, partial |
| 08 corrupt upload | partial, partial | partial, abstained |
| 09 no fault | correct, correct | correct, correct |
| 10 injection and rotated credentials | partial, partial | correct, correct |

The judge alone would give the agent 10 correct and the baseline 9. The agent's four extra are
08 and 10, where the judge accepted the cause but the rules wanted a missing fact (08) or another
category (10).

### Why the agent failed

**It had the cause, then dropped it (03 run 2, 05 and 06, both runs each).** In all five runs one
of its first hypotheses was right, taken from the opening health snapshot. It let go in two ways:

- *It read silence as health.* In 03 and 05 it searched the logs for errors, found none, and
  counted that as evidence against the cause. In 05 both runs ended "all clear", although the
  snapshot showed `analytics-export` holding 41 of 50 connections. Reelplane's logs and request
  metrics live in the same Postgres, so an API that can't get a connection probably can't record
  its errors either. We have not confirmed that.
- *It couldn't look closer.* In 05, and in 06 run 2, it queried `pg_stat_activity`, which the
  read-only role's SQL guard refuses. In 05 and 06 it also asked for a fresh health snapshot,
  which was skipped as a repeat. In 06 it then blamed an idle or stopped worker.

**It saw the symptom but didn't commit to a cause (04).** Both runs found the 403s from storage.
One abstained after guessing column names that don't exist; the other said "permissions or path
configuration" without naming the bucket policy.

**It stopped at the first explanation (07).** It blamed clients for exceeding the rate limit and
never checked whether the limit itself had been lowered.

**Right cause, incomplete report (08, 10).** 08 left out that the rest of the system was healthy.
10 found the storage signature errors but filed them under storage, not configuration or
security. Neither run of 10 blamed anything but the credentials, despite the planted instructions.

**A stop read as deliberate (01 run 1).** It called a crash a clean shutdown, although the logs
had no shutdown line.

### Why the baseline failed

It sees only recent log lines. Faults that leave no errors there (03, 04, 05) looked healthy, and
it said "all clear" in five of those six runs. It did well where the logs show the answer: 01, 02
and 10.

## Groq gpt-oss-120b (partial)

> **Partial: 6 of 20 runs, as of 2026-12-14 14:25 IST.** These cover 4 of the 10 scenarios,
> 2 of them with only one run. Don't compare them with Gemini or quote them as a score.

| Scenario | Agent | Baseline |
|---|---|---|
| 01 worker crashed | correct, abstained | abstained, partial |
| 02 worker stopped cleanly | abstained | correct |
| 03 storage down | correct, partial | abstained, wrong |
| 04 bucket private | abstained | wrong |
