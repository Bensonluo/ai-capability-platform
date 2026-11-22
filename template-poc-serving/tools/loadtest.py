#!/usr/bin/env python
"""Lightweight load-test smoke (acceptance DoD item 2); stdlib only.

  python tools/loadtest.py --url http://127.0.0.1:3000/predict --concurrency 8 --duration 10

For formal acceptance use k6/locust with recorded traffic, not synthetic data.
"""
from __future__ import annotations

import argparse
import base64
import json
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, ".")

VOLATILE = {"latency_ms"}


def percentile(xs: list[float], p: float) -> float:
    xs = sorted(xs)
    if not xs:
        return 0.0
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:3000/predict")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--duration", type=float, default=10.0)
    args = ap.parse_args()

    latencies: list[float] = []
    errors = 0
    stop = time.time() + args.duration
    lock = threading.Lock()
    counter = iter(range(10**9))

    def worker() -> None:
        while time.time() < stop:
            i = next(counter)
            body = json.dumps({
                "image_b64": base64.b64encode(f"loadtest-frame-{i:08d}".encode()).decode(),
                "threshold": 0.5,
            }).encode()
            req = urllib.request.Request(args.url, data=body, headers={"Content-Type": "application/json", "x-trace-id": f"load-{i:08d}"})
            t0 = time.perf_counter()
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    resp.read()
                    ok = 200 <= resp.status < 300
            except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError, OSError):
                ok = False
            ms = (time.perf_counter() - t0) * 1000
            with lock:
                latencies.append(ms)
                if not ok:
                    errors += 1

    with ThreadPoolExecutor(max_workers=args.concurrency) as pool:
        futures = [pool.submit(worker) for _ in range(args.concurrency)]
        for f in futures:
            f.result()

    n = len(latencies)
    duration = args.duration
    print(f"\nrequests={n}  errors={errors}  rps={n / duration:.1f}  (c={args.concurrency}, {duration:.0f}s)")
    print(f"p50={percentile(latencies, 0.50):8.1f}ms  p95={percentile(latencies, 0.95):8.1f}ms  p99={percentile(latencies, 0.99):8.1f}ms")
    if n:
        print(f"error_rate={errors / n:.2%}  (gate reference: P99 within budget, error_rate < 0.1%)")
    return 0 if errors / max(n, 1) < 0.001 else 1


if __name__ == "__main__":
    raise SystemExit(main())
