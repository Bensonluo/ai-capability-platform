# Async Task Protocol (business integration guide)

> Audience: business / SA / outsourced dev teams calling platform
> capabilities for long-running work (video analysis, bulk documents).
> Migration cost: replace the Base URL, keep your API key, add one poll loop
> (or one callback URL).

## Why async

Long CV/video tasks over synchronous HTTP die on gateway timeouts and give
the caller no state. The task protocol returns a `task_id` immediately; the
platform queues the work, enforces per-GPU concurrency (your task waits
instead of OOMing the card), retries transient failures, and exposes status
polling plus an optional signed webhook.

## Submit

```bash
curl -X POST https://<gateway>/api/v1/tasks \
  -H "X-API-Key: cap_xxxxxxxxxxxx" \
  -H "Content-Type: application/json" \
  -d '{
    "capability_slug": "video-compliance",
    "request": { "video_url": "s3://bucket/meeting.mp4", "rules": ["alcohol"] },
    "callback_url": "https://your.app/hooks/cap",   # optional
    "max_attempts": 3,                               # optional, default 3
    "timeout_s": 3600                                # optional whole-job budget
  }'
```

Response `201`:

```json
{ "task_id": 42, "status": "pending", "queue_position": 1,
  "capability": "video-compliance", "progress": 0.0 }
```

Errors: `404` unknown capability · `409` deprecated · `422` no backend
registered · `401` missing/invalid key.

## Poll

```bash
curl https://<gateway>/api/v1/tasks/42 -H "X-API-Key: cap_xxxxxxxxxxxx"
```

- `status`: `pending` → `running` → `completed` | `failed`
- `queue_position` (1-based) while pending
- `result` holds the capability response when `completed`
- `error` explains the last failure; a task that exhausted `max_attempts`
  stays `failed` (dead-letter state — contact the platform admin to re-drive)

Tasks are visible only to the API key that submitted them (403 otherwise).

## Idempotent submit (recommended for every client)

Send an `Idempotency-Key` header (any unique string per logical task, e.g.
`meeting-2026-12-01-room3`). Resubmitting with the same key + API key
returns the original task instead of creating a duplicate — network retries
never double-execute a GPU job:

```bash
curl -X POST https://<gateway>/api/v1/tasks \
  -H "X-API-Key: cap_xxxxxxxxxxxx" \
  -H "Idempotency-Key: meeting-2026-12-01-room3" \
  -d '{...}'
```

## Monthly budget gate

If your tenant has a monthly budget configured, submitting tasks while the
real-time metered usage is at/over budget returns `429` until the budget is
raised. In-flight and queued tasks are unaffected; only NEW submissions are
blocked.

## Large files: presigned direct upload

Meeting videos should not transit the platform. Request a presigned PUT URL
and upload straight to object storage (S3-compatible: Aliyun OSS / Tencent
COS / MinIO):

```bash
# 1. get a presigned upload URL (returns 503 if storage is not configured)
curl -X POST https://<gateway>/api/v1/uploads \
  -H "X-API-Key: cap_xxxxxxxxxxxx" \
  -d '{"filename": "meeting-room-3.mp4"}'
# -> { "storage_uri": "s3://bucket/cap-uploads/k1/.../meeting-room-3.mp4",
#      "upload_url": "https://bucket.<endpoint>/...?X-Amz-Signature=...", ... }

# 2. PUT the file bytes directly to upload_url (expires in 1h)

# 3. reference storage_uri in the task request
curl -X POST https://<gateway>/api/v1/tasks ... \
  -d '{"capability_slug": "video-compliance",
       "request": {"video_url": "s3://bucket/cap-uploads/k1/.../meeting-room-3.mp4"}}'
```

## Callback (optional webhook)

On terminal state the platform POSTs to `callback_url`:

```json
{ "task_id": 42, "status": "completed", "progress": 1.0,
  "result": { "...": "capability output" }, "error": null }
```

Header `X-CAP-Signature: sha256=<hex>` = HMAC-SHA256 over the raw body with
the platform callback secret — verify it before trusting the payload. The
callback is best-effort (no retry); polling remains the fallback.

`callback_url` must be an absolute http(s) URL on public infrastructure —
private, loopback and link-local addresses (including cloud metadata IPs)
are rejected at submit time.

## Sync calls still work

`POST https://<gateway>/api/<capability-slug>/...` with the same API key —
use it for short tasks; switch to `/api/v1/tasks` when calls run minutes.

## Rules of the road

- Don't embed backend URLs in requests — the platform resolves them from its
  registry (caller-supplied URLs are ignored).
- Long tasks: set `timeout_s` generously (frame extraction + inference is
  minutes per video); the default is 3600s.
- The queue is the fairness mechanism: bursts queue instead of stacking on
  one GPU. Watch `queue_position` rather than hammering resubmits.
