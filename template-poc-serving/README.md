# Capability Factory Template (POC -> Production)

A template that turns a POC inference kernel into a production service.
The kernel implements `predict()` (accuracy); the shell provides concurrency,
dynamic batching, backpressure, structured logging, trace propagation, usage
reporting, and request recording (reliability).

```
kernel/        inference kernel + schemas.py  (you write this)
service.py     BentoML serving shell          (provided)
framework/     governance components          (provided)
```

## Quick start

```bash
make venv            # shared monorepo venv
make serve           # serve on :3000 with the example kernel
make test            # unit tests incl. architecture guard
make eval            # eval regression gate vs baseline
make bento           # build a Bento package
make build-image     # build the OCI image
```

## Replacing the example kernel

1. Implement a `BaseKernel` subclass in `kernel/` (load / preprocess /
   inference / postprocess).
2. Define the contract in `schemas.py`.
3. Point the env vars at your kernel and models:
   `KERNEL`, `CAP_REQUEST_MODEL`, `CAP_RESPONSE_MODEL`.
4. Fill in `capability.yaml` (contract / metering / SLA / runtime).
5. Bring an eval dataset + baseline (see [HANDOFF.md](HANDOFF.md)).

## Quality gates

1. **Eval regression**: metrics >= POC baseline (see `evals/run_eval.py`)
2. **Load test**: `make loadtest` smoke; k6/locust for acceptance
3. **Record & replay**: sampled request recording with redaction; replay to
   detect drift (`tools/replay.py`)

## Docs

- [HANDOFF.md](HANDOFF.md) - the five handoff items and self-check
- [BATCHING.md](BATCHING.md) - enabling dynamic batching for your kernel
