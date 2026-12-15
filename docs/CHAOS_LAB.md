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

The faults come from outside Reelplane: `docker stop`, `docker kill` and `docker pause`, config changes (the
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

### Held-out scenarios (11 to 25)

These are never used while changing the agent. They exist to show whether changes made for 01 to
10 also help with faults nobody tuned for. `holdout = true` in `scenario.toml` marks them, and
`eval run` refuses them unless `--holdout` is given. That flag is for the final evaluation only.

| # | Scenario | Fault | The alert says |
|---|---|---|---|
| 11 | webhook-receiver-gone | a customer's webhook host doesn't resolve (not our fault) | Webhook deliveries failing |
| 12 | worker-frozen | `docker pause` on the worker | Worker heartbeat stale |
| 13 | worker-temp-dir-missing | worker's temporary directory doesn't exist | Video processing failures |
| 14 | job-timeout-too-short | worker's job timeout set to 500 ms | Video processing failures |
| 15 | worker-wrong-bucket | worker pointed at a bucket that doesn't exist | Video processing failures |
| 16 | publishable-key-revoked | the players' key is revoked | API 401 responses spiking |
| 17 | table-locked-by-migration | `schema-migration` idle with an exclusive lock on videos | API requests hanging |
| 18 | api-storage-credentials | API (not the worker) gets a wrong storage secret | Uploads failing |
| 19 | upload-size-limit-tiny | API's upload limit set to 20 kB | Uploads rejected |
| 20 | storage-hanging | `docker pause` on storage | Playback errors rising |
| 21 | duration-limit-too-low | worker's maximum video length set to 2 s | Video processing failures |
| 22 | backlog-already-drained | nothing (the answer is all clear) | Processing queue backlog |
| 23 | slow-encoder-preset | FFmpeg preset changed to veryslow | Transcode speed low |
| 24 | request-flood | a runaway client reads the feed 5 times a second | API 429 responses spiking |
| 25 | all-videos-hidden | a script hides every video | Playback dropped to zero |

21 and 24 are twins of 08 and 07: the same alert, a different answer. An agent that learned
"429 means someone lowered the limit" fails 24.

`uv run pagerbrain eval check --holdout` proves that each fault shows its symptom and can be
reverted. It calls no model and prints nothing an investigation would find.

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
   `evals/results/<model>/<profile>/<scenario>/run-<n>.json`. The profile ends with the
   agent's version (`compact-low-v2`); v1 runs have no suffix.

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

If an answer key turns out to be wrong, fix it and run `uv run pagerbrain eval regrade`. It grades
the saved reports again, agent and baseline alike, keeps the judge's verdicts, and records the old
grade next to the new one. Explain every such change in [EVALS.md](EVALS.md).

The machine must stay awake. The runner asks Windows not to idle into sleep while it works, but
it can't stop a closed lid, and on battery Windows may ignore the request: keep the laptop
plugged in with the lid open. A run the machine slept through is detected and repeated.

`evals/interrupted/` (gitignored) is for runs set aside because something outside the agent cut them
short. They are never scored.
