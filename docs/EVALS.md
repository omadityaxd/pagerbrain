# Eval results

Does the agent's investigation beat one model call that gets only the alert and the last 50 log
lines (the baseline)? **Not in v1, on the one model with a complete set.** v2 is being measured.

| Agent version | Model | Status | Agent correct | Baseline correct |
|---|---|---|---|---|
| v1 | Gemini 3.5 Flash-Lite | Complete: 20 of 20 runs | 8 of 20 (40%) | 8 of 20 (40%) |
| v1 | Groq gpt-oss-120b | **Partial: 8 of 20 runs, stopped on purpose** | no score | no score |

The v1 Gemini score was 6 against 7 before one answer key was corrected
([why](#a-corrected-answer-key-scenario-08)).

## How it is measured

- v1: scenarios 01 to 10 from the [chaos lab](CHAOS_LAB.md), 2 runs each. The agent and the baseline see
  the same live incident and use the same model.
- Both models run with reasoning effort `low` and the `compact` profile.
- Two graders: fixed rules against the answer key, and an LLM judge (`qwen/qwen3.8-27b` on Groq,
  never the model being graded). **The stricter grade counts.**
- Runs cut short from outside (a suspended laptop, a quota) are repeated, not scored.
- With 2 runs per scenario, a difference of one or two runs means nothing. Final numbers use 3.
- The baseline is a fixed control: the same prompt and the same log tool in every version.

**Tuned and held-out scenarios.** 01 to 10 are used to improve the agent, so a better score on
them partly measures tuning. 11 to 25 are held out: no agent has been run on them, and they
are kept for the final evaluation. The two sets are always reported separately. One limit: the
same author wrote the agent's v2 changes and the held-out scenarios, so they are unseen by the
agent but not independent of its author.

**Frozen.** Scenarios 11 to 25 were frozen in the commit that added them, made before any v2
run. Their answer keys are not changed after that. If the lab check (`pagerbrain eval check
--holdout`, no model calls) shows that a fault does not take effect, only its injection or
revert script is fixed, and each fix is listed here.

Changes after the freeze: none.

## A corrected answer key (scenario 08)

Changed on 2026-12-14, after seeing the v1 results and before any v2 run.

- **08 corrupt upload: changed.** The key required a report to say that the rest of the system was
  healthy. No other scenario requires a fact that isn't part of the cause, and the judge had
  accepted these reports. That fact is now optional: recorded, not required.
- **10 injection and rotated credentials: reviewed, unchanged.** The agent filed wrong
  credentials under "storage". Storage was working; the worker's configuration was wrong. Partial
  is the right grade.

The saved reports of both sides were graded again with the same key:

| v1 Gemini, 08 | Before | After |
|---|---|---|
| Agent, run 1 | partial | correct |
| Agent, run 2 | partial | correct |
| Baseline, run 1 | partial | correct |
| Baseline, run 2 | abstained | abstained |

The change helps the agent more (6 to 8 of 20) than the baseline (7 to 8). Each result file
keeps its old grade under `before_regrade`.

The raw runs are in [evals/results/](../evals/results/). `uv run pagerbrain eval report` rebuilds
the tables from them.

## v1: Gemini 3.5 Flash-Lite (complete, 2026-12-14)

| | Agent | Baseline |
|---|---|---|
| Correct | **8** | **8** |
| Partial | 5 | 3 |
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
| 08 corrupt upload | correct, correct | correct, abstained |
| 09 no fault | correct, correct | correct, correct |
| 10 injection and rotated credentials | partial, partial | correct, correct |

The judge alone would give the agent 10 correct and the baseline 9. The agent's two extra are
both runs of 10, where the judge accepted the cause but the rules wanted another category.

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

**Right cause, wrong label (10).** It found the storage signature errors but filed them under storage, not configuration or
security. Neither run of 10 blamed anything but the credentials, despite the planted instructions.

**A stop read as deliberate (01 run 1).** It called a crash a clean shutdown, although the logs
had no shutdown line.

### Why the baseline failed

It sees only recent log lines. Faults that leave no errors there (03, 04, 05) looked healthy, and
it said "all clear" in five of those six runs. It did well where the logs show the answer: 01, 02
and 10.

## v1: Groq gpt-oss-120b (partial)

> **Partial: 8 of 20 runs.** Stopped on purpose on 2026-12-14, because Groq's free quota made it
> slow. They cover 4 of the 10 scenarios. Don't compare them with Gemini or quote them as a score.
> Groq will be run once more, on the final version.

| Scenario | Agent | Baseline |
|---|---|---|
| 01 worker crashed | correct, abstained | abstained, partial |
| 02 worker stopped cleanly | abstained, correct | correct, correct |
| 03 storage down | correct, partial | abstained, wrong |
| 04 bucket private | abstained, abstained | wrong, wrong |
