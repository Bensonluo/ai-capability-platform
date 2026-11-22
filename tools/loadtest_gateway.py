#!/usr/bin/env python3
"""网关级压测(三道门禁之二·平台工具):真实材料 + apikey 走完整生产路径。

与模板 tools/loadtest.py 的差异:本工具面向【网关+真实能力】压测 ——
带 apikey、真实材料文件、可切计量头;用于流转批吞吐对比/SLA 验证。
零第三方依赖。

用法:
  python tools/loadtest_gateway.py --url http://localhost:9080/api/doc-extractor/predict \
    --apikey cap_xxx --image capabilities/doc-extractor/eval/samples/invoice_00.png \
    --doc-type invoice --concurrency 10 --duration 20
"""
from __future__ import annotations

import argparse
import base64
import json
import statistics
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor


def percentile(xs: list[float], p: float) -> float:
    if not xs:
        return 0.0
    xs = sorted(xs)
    k = (len(xs) - 1) * p
    lo, hi = int(k), min(int(k) + 1, len(xs) - 1)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--apikey", required=True)
    ap.add_argument("--image", required=True, help="材料图片路径(真实/合成)")
    ap.add_argument("--doc-type", default="invoice")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--duration", type=float, default=20.0)
    ap.add_argument("--extra-header", action="append", default=[], help="附加头 key:value(可多次)")
    args = ap.parse_args()

    image_b64 = base64.b64encode(open(args.image, "rb").read()).decode()
    payload = json.dumps({"image_b64": image_b64, "doc_type": args.doc_type, "locale": "zh-CN"}).encode()
    headers = {
        "Content-Type": "application/json",
        "apikey": args.apikey,
        **dict(h.split(":", 1) for h in args.extra_header),
    }

    latencies: list[float] = []
    errors = 0
    stop = time.time() + args.duration
    lock = threading.Lock()
    counter = iter(range(10**9))

    def worker() -> None:
        nonlocal errors
        while time.time() < stop:
            i = next(counter)
            req = urllib.request.Request(
                args.url, data=payload, headers={**headers, "x-trace-id": f"load-{i:08d}"}, method="POST"
            )
            t0 = time.perf_counter()
            ok = False
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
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
        for _ in range(args.concurrency):
            pool.submit(worker)

    n = len(latencies)
    if n == 0:
        print("no requests completed")
        return 1
    error_rate = errors / n
    print(
        f"\nrequests={n}  errors={errors} ({error_rate:.2%})  rps={n / args.duration:.1f}\n"
        f"p50={percentile(latencies, 0.50):.0f}ms  p95={percentile(latencies, 0.95):.0f}ms  "
        f"p99={percentile(latencies, 0.99):.0f}ms  mean={statistics.fmean(latencies):.0f}ms  "
        f"(c={args.concurrency}, {args.duration:.0f}s)"
    )
    return 0 if error_rate < 0.001 else 1


if __name__ == "__main__":
    import sys

    sys.exit(main())
