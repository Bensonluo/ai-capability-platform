# POC Handoff Checklist (algorithm engineer -> capability factory)

> Division of responsibility: the kernel owns accuracy; the factory owns
> reliability. Submit all five items below; a missing baseline means the
> handoff is returned, because accuracy acceptance is impossible without it.

## Handoff items

| # | Item | Location in this template | Notes |
|---|------|--------------------------|-------|
| 1 | Weights + inference code (with pinned deps) | `kernel/xxx_kernel.py` + `requirements.txt` | Fill in `BaseKernel`: load/preprocess/inference/postprocess; ONNX/TensorRT preferred |
| 2 | Input/output contract | `schemas.py` | Fields, types, constraints, examples; this becomes the public API |
| 3 | Eval dataset + POC baseline | `evals/dataset.jsonl` + `baseline.json` | Must cover typical inputs, boundaries, and known bad cases |
| 4 | Resource profile | `spec.runtime` in `capability.yaml` | Latency at concurrency 1, memory footprint, model size, suggested concurrency |
| 5 | Known bad cases | rows in dataset.jsonl with `quality: low` | Key test cases for engineering and regression protection |

## Pre-handoff self-check

- [ ] `make test` passes (determinism / contract / batch consistency / redaction)
- [ ] Batching: `batch_predict` implemented and consistent with per-item results
      (see [BATCHING.md](BATCHING.md); leaving it off with `supports_batch=false` is also fine)
- [ ] `make serve` works locally; `/predict` and `/status` respond
- [ ] All five blocks of `capability.yaml` filled in truthfully
- [ ] For customer data: `redact()` implemented and covered by a unit test

## After the factory takes over (for reference)

Batching/concurrency/timeouts/circuit-breaking/graceful-shutdown/metrics/logs/
trace are provided by `service.py` + `framework/`. Load testing (k6 with real
distributions) -> chaos drills (kill / rolling update) -> gateway registration
(rate limiting / metering / subscription) -> release.
