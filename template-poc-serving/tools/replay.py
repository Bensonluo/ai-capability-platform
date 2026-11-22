#!/usr/bin/env python
"""Replay recorded requests against a service and diff the responses.

  python tools/replay.py --records recordings/records-20261117.jsonl --url http://127.0.0.1:3000/predict

Volatile fields (latency_ms etc.) are ignored. Append drifting inputs to
evals/dataset.jsonl with an expect field to turn them into regression cases.
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

VOLATILE = {"latency_ms"}


def strip_volatile(d: dict) -> dict:
    return {k: v for k, v in d.items() if k not in VOLATILE}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--records", required=True, help="records-*.jsonl file or directory")
    ap.add_argument("--url", default="http://127.0.0.1:3000/predict")
    args = ap.parse_args()

    path = Path(args.records)
    files = sorted(path.glob("records-*.jsonl")) if path.is_dir() else [path]
    rows = []
    for f in files:
        rows.extend(json.loads(line) for line in f.read_text(encoding="utf-8").splitlines() if line.strip())
    if not rows:
        print("no records found")
        return 0

    mismatch = 0
    for row in rows:
        body = json.dumps(row["request"]).encode()
        req = urllib.request.Request(args.url, data=body, headers={"Content-Type": "application/json", "x-trace-id": f"replay-{row['trace_id']}"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                actual = json.loads(resp.read())
        except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError) as e:
            actual = {"error": str(e)}
        expected = strip_volatile(row["response"])
        actual_stripped = strip_volatile(actual)
        same = actual_stripped == expected
        if not same:
            mismatch += 1
        mark = "MATCH" if same else "DRIFT"
        print(f"[{mark}] trace_id={row['trace_id']} ts={row['ts']}")
        if not same:
            print(f"    expected: {json.dumps(expected, ensure_ascii=False)[:300]}")
            print(f"    actual  : {json.dumps(actual_stripped, ensure_ascii=False)[:300]}")

    print(f"\nreplayed={len(rows)}  drift={mismatch}")
    if mismatch:
        print("Tip: append DRIFT inputs to evals/dataset.jsonl with an expect field.")
    return 1 if mismatch else 0


if __name__ == "__main__":
    raise SystemExit(main())
