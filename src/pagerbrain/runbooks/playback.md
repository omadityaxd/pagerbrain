# Runbook: playback slow or failing

## Symptoms

- `ttff_p95_ms` (time to first frame) rising, `rebuffer_rate` rising, or `playback_errors`
  in the playback metric.
- Feed requests (`/v1/feeds/...`) slow or erroring in the requests metric.

## Checks

1. Is it the feed API or the media? Feed route latency and status in the requests metric
   versus player-side metrics. Slow feed responses point at the database or the API.
2. Can published media be fetched? Health's storage check fetches a real playlist; a 403 or
   404 there means viewers can't load video.
3. Did a deploy or query change land when it started? Recent commits touching feeds or the
   database.
4. Database pressure: connections by state, lock waits and old transactions in health.
