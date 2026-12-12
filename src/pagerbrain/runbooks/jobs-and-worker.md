# Runbook: transcode jobs failing, stuck or dead-lettering

## Symptoms

- Dead jobs (`jobs_dead_last_hour` in health, `jobs_dead` in the jobs metric).
- Jobs queued but not claimed: `oldest_runnable_job_age_s` grows, `jobs_running` is 0.
- Jobs retried again and again (`jobs_retried` rising, `job.queued` events carrying an error).

## Checks

1. Is any worker alive? `worker_seen_age_s` in health: each worker stamps it about every 20 s.
   Over a few minutes means no worker is running or it can't reach the database.
2. What do the failures say? `oncall.jobs.last_error` and the `job.dead` / `job.queued` events in
   `oncall.video_events` (their `data.error`), and worker logs at warn/error for those `job_id`s.
3. Are leases expiring (`expired_leases` in health, "abandoned job: lease lost" in worker logs)?
   A lease is renewed every heartbeat; a worker that stalls or is starved of CPU loses it.
4. Did something change? Recent commits and config near the time failures started.

## Reading the evidence

- One input fails permanently while others succeed: usually the upload itself (no video
  stream, too long, unreadable). That is the system working, not an outage.
- Every job fails the same way: a shared dependency (storage, FFmpeg settings, the database).
- Failures with timeouts and slow transcode speed: CPU starvation or resource limits.

## Worker gone quiet: stopped on purpose, or crashed?

`worker_seen_age_s` growing says no worker is running. It does not say why. Read the worker's
last log lines (`logs` with service `worker`, newest first) before naming a cause:

- Clean shutdown (someone ran `docker stop`, a deploy, a maintenance window): the worker logs
  "shutdown requested" (with the job it was running, if any), finishes or releases that job
  ("released job back to the queue for another worker"), then "worker stopped" with
  `clean=true`. Category `maintenance`: the fix is to start it again, after asking whoever
  stopped it whether the stop is still wanted.
- Crash, OOM kill, `docker kill`, host loss: the logs just end. No shutdown line, and a job it
  held keeps its lease until the lease expires (`expired_leases` in health). Category `worker`:
  restart it, then find out why it died (container exit code, memory limit, host events).
