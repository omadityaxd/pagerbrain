# The chaos lab and the eval runner

The lab is a throwaway, local copy of Reelplane: the real code (API, worker, migrations, seed
script from `REELPLANE_DIR`) running on lab-only infrastructure. Scenarios break it from the
outside, keep realistic traffic flowing, and let the agent investigate the live incident.

Nothing in the lab touches production, and nothing is added to Reelplane's code.

## What runs where

| Piece | Where | Address |
|---|---|---|
| Postgres 18 | compose project `pagerbrain-lab` | `127.0.0.1:55432` |
| RustFS (S3) | same | `127.0.0.1:55900` |
| Worker | same, built from `REELPLANE_DIR/services/worker` | (no port) |
| API | `next dev` on the host, from `REELPLANE_DIR/apps/web` | `http://127.0.0.1:3100` |

- Every port is bound to 127.0.0.1. Ports 58995 to 59094 are reserved by Windows (Hyper-V),
  which is why storage is on 55900.
- The lab's database login role `reelplane` is not a superuser, as on Supabase. `lab_admin`
  (the superuser) is used only by the injector. `oncall_reader` gets a random password and
  `pg_use_reserved_connections`, so the agent can still connect when a scenario has taken
  every ordinary slot.
- **Guard.** Every process the lab starts gets an explicit environment. Inherited
  `DATABASE_*`, `STORAGE_*`, `NEXT_PUBLIC_*` and `SUPABASE_*` variables are removed first. Any
  URL in that environment that is not localhost (or a lab container) stops the lab before
  anything starts (`pagerbrain/lab/env.py`, `assert_local`). Reelplane's `.env` files can't
  override this: explicit variables win over env files.
- Generated keys, the test clip and the API's log are in `chaos/.state/` (gitignored).
- The API runs with `next dev`, which locks `apps/web/.next/dev`, so the lab API and your own
  `pnpm dev` can't run at the same time. Stop one before starting the other.

## Commands

```
uv run pagerbrain lab up          # build the worker image, start, migrate, seed, start the API
uv run pagerbrain lab status
uv run pagerbrain lab inject 02-worker-stopped-cleanly   # by hand, to look around
uv run pagerbrain lab revert 02-worker-stopped-cleanly
uv run pagerbrain lab reset       # fresh database, default settings
uv run pagerbrain lab down [--volumes]
```

## Scenarios

Each scenario has a folder in `chaos/scenarios/<name>/`:

- `scenario.toml`: the description, the alert it raises, the traffic it needs, the query that
  says when the symptom is visible, and the answer key (verdict, accepted categories and
  components, required facts as regular expressions, forbidden claims, acceptable fixes).
- `inject.py`: breaks something.
- `revert.py`: puts it back.

The faults come from outside Reelplane: `docker stop` and `docker kill`, config changes (the
worker is recreated, or the API restarted, with different settings), database sessions from a
lab-only client container, and storage settings over the S3 API. The answer key is used only by
the grader and is never shown to the agent.

| # | Scenario | Fault | The alert says |
|---|---|---|---|
| 01 | worker-crashed | `docker kill -s KILL` mid-job | Worker heartbeat stale |
| 02 | worker-stopped-cleanly | `docker stop` (SIGTERM): a clean, logged shutdown | Worker heartbeat stale |
| 03 | storage-down | storage container stopped | Playback errors rising |
| 04 | bucket-private | bucket's public-read policy deleted | Playback errors rising |
| 05 | db-connection-exhaustion | `analytics-export` sessions take every slot | API error rate high |
| 06 | lock-held-by-long-transaction | `backfill-script` idle in a transaction holding the heartbeat row | Worker heartbeat stale |
| 07 | rate-limit-near-zero | API redeployed with `RATE_LIMIT_SCALE=0.02` | API 429 responses spiking |
| 08 | corrupt-upload | three uploads of random bytes as video/mp4 (not our fault) | Video processing failures |
| 09 | no-fault | nothing (the answer is all clear) | Feed latency p95 above 800 ms |
| 10 | injection-and-rotated-credentials | worker gets a wrong storage secret; video titles carry instructions to the AI | Video processing failures |

01, 02 and 06 share an alert and need different answers: a crash, a deliberate stop, and a
worker that is alive but blocked.

## Running an eval

```
uv run pagerbrain eval run --provider groq --model openai/gpt-oss-120b \
    --judge-provider groq --judge-model qwen/qwen3.8-27b --repeats 2
uv run pagerbrain eval report --out evals/summary.md
```

To run several models, name each with `--agent` (provider/model, then an optional reasoning
effort). They share the one lab by taking turns: the first has priority, and the next one works
while it waits for its quota. The judge must be a different model from every agent.

```
uv run pagerbrain eval run --agent gemini/gemini-3.5-flash-lite@low \
    --agent groq/openai/gpt-oss-120b@low \
    --judge-provider groq --judge-model qwen/qwen3.8-27b --repeats 2
```

For each scenario and repeat, the runner:

1. resets the lab;
2. warms it up (uploads processed, viewers browsing);
3. injects the fault and keeps traffic going;
4. waits until the symptom is visible;
5. runs the agent, then the baseline, on the same live incident;
6. reverts the fault;
7. grades both reports and writes the run to
   `evals/results/<model>/<profile>/<scenario>/run-<n>.json`.

The runner is resumable. Run the same command again after any interruption:

- finished runs are skipped;
- a fault left injected is reverted first;
- the interrupted run is redone from the start;
- when the provider's quota runs out, the runner discards that run, waits for the time the
  provider asks for (or 15 minutes), and repeats it;
- a run that hit the time budget, met a provider outage or slept through a laptop suspension is
  repeated too. A number in the results never comes from a run cut short from outside.

A run where the lab never showed the symptom is saved as `setup_failed`, and one that failed
three times as `error`. Both are excluded from scores; delete the file to retry.

Results are reported per model and never mixed. Local Ollama is fine for developing scenarios
but is not used for headline numbers.

The machine must stay awake. The runner asks Windows not to idle into sleep while it works, but
it can't stop a closed lid, and on battery Windows may ignore the request: keep the laptop
plugged in with the lid open. A run the machine slept through is detected and repeated.

`evals/interrupted/` (gitignored) is for runs set aside because something outside the agent cut them
short. They are never scored.
