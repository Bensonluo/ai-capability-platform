# Capability Onboarding Guide: From POC to Production

> Audience: algorithm engineers with a working POC.
> The platform provides the engineering shell (concurrency, batching,
> backpressure, auth, rate limiting, metering, monitoring, versioned rollout).
> You deliver only the kernel. Division of responsibility: **the algorithm
> team owns accuracy; the platform owns reliability.** Submit the five handoff
> items (below); missing any item means the handoff is returned — not out of
> pedantry, but because a missing baseline makes acceptance impossible.

---

## Step 0: Pick an interaction mode (determines your skeleton)

| Your POC shape | Mode | Notes |
|---|---|---|
| Send image/text, wait seconds, get result | `sync` | Most CV/OCR/RAG cases |
| Generate while emitting (chat/subtitles) | `stream` | SSE streaming, metered per frame |
| Single run takes minutes (bulk cleaning) | `async-job` | Goes through the platform jobs channel, long timeout |

When unsure, pick `sync`; it can be upgraded later.

## Step 1: Generate the skeleton (30 seconds)

```bash
python tools/cap.py init my-capability \
  --display-name "Human readable name" \
  --category cv|ocr|asr|llm|rag|data \
  --mode sync            # or stream / async-job
```

The generated package = factory standard parts (framework shell, tests,
tooling) + **five paste-in points**. The mock kernel runs end-to-end out of
the box, so you can verify the pipeline first and swap in the real kernel
whenever ready.

## Step 2: Fill in the kernel (paste your POC here)

Open `kernel/<module>.py`; five places:

1. `load()` → load weights (torch/onnx/paddle...)
2. `preprocess()` → b64 decode / resize / normalize
3. `_infer_raw()` / `stream_predict()` → model call
4. `postprocess()` → field parsing / NMS / coordinate conversion
5. `match_expectation()` + `redact()` → eval pass criteria / recording
   redaction (**mandatory for customer data**)

The contract is `schemas.py` — fields, types, constraints, examples;
**this is the public API.** The platform generates docs/validation/mocks
from it.

## Step 3: Golden dataset (handoff items 3 & 5 — the most common return reason)

Put samples under `eval/samples/`: **5–8 images per type plus `labels.json`
ground truth**; **must include low-quality/bad cases** explicitly annotated:

```json
[{"image": "good_00.png", "quality": "normal", "fields": {"invoice_no": "..."}},
 {"image": "bad_00.png",  "quality": "low",    "fields": {...}}]
```

- Baseline: run `kernel.evaluate()` on the golden set and write the result to
  `eval/baseline.json` — without a baseline, "accuracy did not regress after
  engineering" cannot be accepted
- Bad cases are regression assets: gates rely on them to catch future drift

## Step 4: Self-check scorecard (no need to talk to anyone)

```bash
python tools/cap.py check my-capability
```

Prints the five-item handoff scorecard (1 kernel 2 contract 3 eval+baseline
4 resource profile 5 bad cases) plus a pytest smoke run.
**5/5 means ready to hand off; missing items are listed on the card.**

## Step 5: Register and ship (platform takes over)

```bash
python tools/cap.py gen-contract my-capability
python tools/cap.py register my-capability \
  --display-name "Human readable name" --category cv \
  --mode sync --implementation real \
  --pricing image_count=0.05        # metering dimension = unit price
```

Release flow (gated at each step): `dev → staging → canary → ga`
- canary/ga require **eval evidence** (baseline or a passing eval run)
- ga additionally requires **load-test evidence** (`POST /versions/{id}/loadtest`,
  rps/p99/error-rate)
- Rollback is one command; everything is audited

## Step 6 (alternative): Zero-code onboarding for a bare API or a cloud GPU

For an existing FastAPI/bare endpoint you don't want to wrap in the platform
shell, or a rented cloud GPU exposing plain HTTP:

1. Register the capability with the external endpoint as upstream:
   `upstream_service: "http://<host>:<port>"` — the platform records it as an
   `http_endpoint` backend (zone `cloud`) and routes gateway traffic through
   a per-capability adapter Service (`cap-adapter-<slug>` — one adapter
   instance fronts exactly one external backend).
2. Deploy one adapter instance per external backend
   (`deploy/57-adapter.yaml`, set `ADAPTER_UPSTREAM_URL` + metering dims).
   The adapter forwards requests verbatim and pushes usage events — the
   algorithm side changes nothing.
3. Add more execution points any time via the backends API
   (`POST /api/v1/capabilities/{slug}/backends`): one row per local GPU card
   (`k8s_service`, `max_concurrency=1`) or per cloud instance
   (`http_endpoint`). Async tasks call each backend at its `call_path`
   (default `/predict`; set it if your API lives elsewhere). Local cards and cloud GPUs share one routing pool:
   weight + health + per-backend concurrency — no distinction.
4. External endpoints are probed by the control plane every 30s; a failing
   endpoint drops out of the pool automatically and recovers on the next
   successful probe.

---

# Pitfall List (all hit in practice — do not repeat)

**Python / kernel side:**
- `from __future__ import annotations` + BentoML decorators = annotations become
  strings → `AsyncGenerator` resolution fails. **On Python 3.12, delete the import**
- Streaming kernels: never call `asyncio.run()` inside `warmup()` (BentoML
  startup already runs inside an event loop); a weightless mock can no-op
- `@bentoml.api` with `**fields` requires `input_spec=Model`, otherwise the
  body gets wrapped as `{"kwargs": ...}` → 400
- ONNX Runtime sessions default to all-core threads: combining with a thread
  pool in the kernel causes thrashing (measured 4x slowdown). Set
  `CAP_ORT_INTRA_OP=2` in containers; leave parallelism to the shell
- pydantic v2: import schemas via `sys.path + import`, not importlib file
  loading (`__future__.annotations` half-defined trap)

**Container / deployment side (handled by the platform, good to know):**
- `rapidocr/opencv` transitive deps need GUI system libs (libxcb) — already
  baked into the factory Dockerfile; add them if you build your own image
- k3d does not refresh node image cache on same-tag re-import: **bump the tag
  on every image change**
- Batching onboarding spec: see `BATCHING.md` in the template — `batch_predict`
  must match per-item results exactly (consistency test included); a fake
  batch (for loop) does not count as enabled

**Platform rules (three iron rules):**
1. Every capability has an owner: registered owner and escalation path
2. All traffic goes through the gateway: no private bypass wiring
3. Accuracy belongs to the algorithm team, engineering to the platform — the
  eval baseline is the handoff contract

---

# Command Reference

```bash
cap.py init <slug> --mode sync|stream|async-job   # generate skeleton
cap.py check <slug>                                # five-item scorecard + pytest
cap.py gen-contract <slug>                         # schemas → OpenAPI
cap.py register <slug> --pricing dim=price         # register with the platform
make -C capabilities/<slug> serve                  # run locally for debugging
make -C capabilities/<slug> test                   # pytest part of check
```

Questions: start with `template-poc-serving/HANDOFF.md` (handoff standard) and
`BATCHING.md` (batching spec); otherwise contact the platform team — you bring
the five items, we handle the rest.
