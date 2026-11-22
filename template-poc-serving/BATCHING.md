# Dynamic Batching: Factory Capability and Kernel Requirements

> Division of responsibility: the serving shell ships dynamic batching; the
> kernel implements `batch_predict` per the rules below. The factory does not
> write kernel code — assistance is available on request and is charged to
> that capability's cost account.

---

## 1. What it is (one paragraph)

The shell groups requests that arrive within a small window into one batch
and hands them to the kernel in a single call: a configurable delay is traded
for throughput.

```
Requests A/B/C arrive within a 50ms window
  -> shell collects them (up to maxBatch)
  -> one call to kernel.batch_predict([A,B,C])
  -> results returned in the original order
```

Multi-tenant by construction: requests from all consumers of the same
capability batch together in the same pod (tenant isolation is enforced by
gateway metering, not by request separation).

---

## 2. Factory side (built into the shell; no kernel code required)

DynamicBatcher parameters (configured in capability.yaml `spec.runtime.batching`):

| Param | Meaning | How to choose |
|------|------|---------|
| `maxBatch` | Max items per batch | maxBatch x per-sample memory must fit the pod limit; the model's batch sweet spot (commonly 8-32) |
| `maxDelayMs` | Max collection delay (added latency) | 20-50ms for latency-sensitive capabilities; 500ms+ for offline; **counts against the P99 budget** |
| `maxQueue` | Queue depth | When full, the shell fails fast with 429 (backpressure) |
| `enabled` | Toggle | Set true only after every item in the section-4 checklist passes |

---

## 3. Kernel requirements (all mandatory to enable batching)

1. Implement `batch_predict(reqs) -> list[Response]`: output order must match
   input order exactly (no reordering, no dropped or cross-contaminated results).
2. Batch/sequential consistency: `batch_predict([a,b,c])` results must equal
   individual `predict(a/b/c)` results exactly (deterministic, no
   cross-item leakage). The factory runs a consistency test; mismatch fails.
3. Real batching preferred: when the underlying model supports batched
   forward passes, implement them. Otherwise declare a parallel strategy
   (thread/process pool) with measured throughput numbers — a fake batch
   (for-loop) does not count as enabled.
4. Resource profile update: `runtime.batching.maxBatch` in capability.yaml
   must be backed by measured curves (batch size vs latency/memory), archived
   in eval/.
5. Determinism: identical inputs produce identical outputs, batched or not —
   a prerequisite for eval and replay.
6. Failure semantics: a single failed item must not corrupt the rest of the
   batch — either the whole batch succeeds, or each item carries its error.

---

## 4. Enablement checklist

- [ ] `batch_predict` implemented; consistency test passes (batch == sequential)
- [ ] Real batching or a declared parallel strategy, with throughput data archived
- [ ] maxBatch curve (latency/throughput/memory) archived in eval/
- [ ] capability.yaml `batching.enabled: true` with measured parameters
- [ ] SLA review: maxDelayMs still fits the P99 budget
- [ ] Load test at target concurrency meets the throughput goal (factory-verified)
- [ ] `supports_batch = true` (the shell enables batching automatically)

Any unmet item -> keep batching off; the shell falls back to sequential
execution with zero risk.

---

## 5. Boundaries and upgrade path

- Kernel implementers can request factory assistance; the hours are charged
  to that capability's cost account.
- Models that cannot batch (streaming generation, stateful inference) keep
  `supports_batch=false` — a valid state, not a defect. Batching is an
  optional optimization track, never mandatory.
- Parameter tuning (maxBatch/maxDelayMs sweet spots) is a factory
  responsibility, based on load-test data.
- Accuracy responsibility stays with the kernel team; the consistency test
  guards the boundary.
