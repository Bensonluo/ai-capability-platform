#!/usr/bin/env python
"""Eval regression gate: metrics must not fall below the POC baseline.

Usage:
  make eval                              # gate; exit 1 on regression (CI)
  python evals/run_eval.py --generate 32 # generate a sample dataset (first run)
  python evals/run_eval.py --update-baseline  # after an intentional improvement

The baseline is frozen at handoff (HANDOFF.md item 3); any kernel/dependency
change must pass this gate before merge/release.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def load_kernel(entry: str):
    module_path, _, cls_name = entry.partition(":")
    cls = getattr(__import__(module_path, fromlist=[cls_name]), cls_name)
    kernel = cls()
    kernel.load()
    return kernel


def demo_input(i: int) -> dict:
    return {
        "image_b64": base64.b64encode(f"factory-demo-frame-{i:04d}".encode()).decode(),
        "threshold": 0.5,
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dataset", default=str(ROOT / "evals/dataset.jsonl"))
    ap.add_argument("--baseline", default=str(ROOT / "evals/baseline.json"))
    ap.add_argument("--kernel", default=os.getenv("KERNEL", "kernel.example_detector:ExampleDetector"))
    ap.add_argument("--generate", type=int, metavar="N", help="generate N sample records from the current kernel")
    ap.add_argument("--update-baseline", action="store_true", help="overwrite the baseline with current metrics")
    ap.add_argument("--accuracy-tol", type=float, default=0.0, help="allowed accuracy drop")
    ap.add_argument("--latency-tol", type=float, default=0.3, help="allowed relative P99 latency increase")
    ap.add_argument("--latency-abs-ms", type=float, default=50.0, help="absolute P99 slack in ms (tail-noise floor)")
    args = ap.parse_args()

    kernel = load_kernel(args.kernel)

    if args.generate:
        rows = []
        for i in range(args.generate):
            req = kernel.RequestModel.model_validate(demo_input(i))
            resp = kernel.predict(req)
            expect = {"top_label": resp.detections[0].label} if resp.detections else {"top_label": None}
            rows.append({"request": demo_input(i), "expect": expect, "note": f"generated demo frame {i}"})
        Path(args.dataset).write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n", encoding="utf-8")
        print(f"generated {len(rows)} rows -> {args.dataset}")

    rows = [json.loads(line) for line in Path(args.dataset).read_text(encoding="utf-8").splitlines() if line.strip()]
    metrics = kernel.evaluate(rows)

    print(f"\nkernel={kernel.name} version={kernel.version}  n={int(metrics['n'])}")
    print(f"{'metric':<18}{'value':>12}")
    for k, v in metrics.items():
        print(f"{k:<18}{v:>12.3f}")

    if args.update_baseline or not Path(args.baseline).exists():
        base = {"kernel": kernel.name, "version": kernel.version, "frozen_at": datetime.now(timezone.utc).isoformat(), **metrics}
        Path(args.baseline).write_text(json.dumps(base, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"\nbaseline written -> {args.baseline}")
        return 0

    base = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    checks = [
        (
            "accuracy",
            metrics["accuracy"] >= base["accuracy"] - args.accuracy_tol,
            f"{metrics['accuracy']:.4f} >= {base['accuracy'] - args.accuracy_tol:.4f}",
        ),
        (
            "latency_p99_ms",
            metrics["latency_p99_ms"] <= base["latency_p99_ms"] * (1 + args.latency_tol) + args.latency_abs_ms,
            f"{metrics['latency_p99_ms']:.3f} <= {base['latency_p99_ms'] * (1 + args.latency_tol) + args.latency_abs_ms:.3f} "
            f"(base {base['latency_p99_ms']:.3f} × (1+{args.latency_tol}) + {args.latency_abs_ms}ms)",
        ),
    ]
    report = {"kernel": kernel.name, "version": kernel.version, "baseline_version": base.get("version"), "metrics": metrics, "checks": {}}
    passed = True
    print()
    for name, ok, detail in checks:
        print(f"[{'PASS' if ok else 'FAIL'}] {name}: {detail}")
        report["checks"][name] = {"pass": ok, "detail": detail}
        passed = passed and ok
    (ROOT / "evals/report.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    print(f"\nEVAL GATE: {'PASS' if passed else 'FAIL - metric regression, do not merge'}")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
