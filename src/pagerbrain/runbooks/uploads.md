# Runbook: uploads failing

## Symptoms

- `uploads_rejected` rising or `upload_success_rate` dropping in the uploads metric.
- 4xx or 5xx on `/v1/uploads` routes in the requests metric and API logs.

## Checks

1. Which step fails? Creating the session (`POST /v1/uploads`), signing parts
   (`/v1/uploads/:id/parts`), or completing (`/v1/uploads/:id/complete`): see the requests
   metric by route and the API logs' `error_code`.
2. Rejected at completion? `video.failed` events from `uploading` carry the reason (size or
   file type checks).
3. Is storage reachable and accepting writes? Health's storage check; storage errors in logs.
4. Limits: 429s are rate limits; demo upload quotas are per user and per day by design
   (`oncall.demo_quota_today`).

## Reading the evidence

- 429s or quota refusals during a surge are limits doing their job, not a fault, unless the
  limit itself was changed.
- Browser uploads failing while server calls work: look at allowed origins (CORS) for the
  project in `oncall.projects`.
