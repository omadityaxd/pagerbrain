# Runbook: API errors (5xx, 429)

## Symptoms

- `status_5xx` or `status_429` rising in the requests metric; error entries in API logs.

## Checks

1. Which routes, since when? The requests metric by route, then API logs at error level for
   those routes and the same window. Each entry has a `request_id`.
2. 5xx with "unhandled error": the log entry carries the error. Database errors (timeouts,
   too many connections, missing columns or relations) point at the database or a mismatch
   between code and schema.
3. 429 on every route at once: rate limits are counted per client address and per key;
   check whether the limits or the traffic changed.
4. The cleanup cron logs a warning when it is refused (`cleanup cron refused`); a wrong
   secret makes the daily cleanup silently stop otherwise.
5. Recent commits near the start time.
