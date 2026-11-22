"""Usage reporter: at-least-once delivery to the control plane.

journal-first design: record() appends to a local spool file; a background
flusher batches events and POSTs to /api/v1/usage/events; the ack offset
advances only after a successful POST. Crashes between POST and offset
write cause a resend, deduplicated server-side by event_id.

stdlib-only (urllib); send_fn is injectable for tests.
"""
from __future__ import annotations

import datetime as _dt
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("capability.reporter")

# Send function: takes a list of event dicts, returns True on 2xx. Injected in tests.
SendFn = Callable[[list[dict[str, Any]]], bool]


class PoisonBatchError(RuntimeError):
    """Semantic rejection by the server (4xx except 429): retries can never
    succeed; a dead-letter candidate. Transient failures (connection errors,
    timeouts, 5xx, 429) return False from send and are retried indefinitely.
    """

BATCH_MAX = 1000  # control-plane per-batch limit


def _utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds")


def _http_sender(endpoint: str, service_token: str) -> SendFn:
    """Default transport: urllib JSON POST with X-Service-Token."""

    def send(events: list[dict[str, Any]]) -> bool:
        body = json.dumps({"events": events}).encode()
        req = urllib.request.Request(
            endpoint,
            data=body,
            headers={"Content-Type": "application/json", "X-Service-Token": service_token},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=5) as resp:
                return 200 <= resp.status < 300
        except urllib.error.HTTPError as exc:  # subclass of URLError; catch first
            if 400 <= exc.code < 500 and exc.code != 429:
                raise PoisonBatchError(f"server rejected batch: HTTP {exc.code}") from exc
            return False  # 5xx / 429: transient, retry may succeed
        except (urllib.error.URLError, OSError, TimeoutError):
            return False  # network/timeout: transient, never dead-letter

    return send


class UsageReporter:
    """journal-first usage reporter; no-op when no endpoint is configured."""

    def __init__(
        self,
        endpoint: str = "",
        service_token: str = "",
        spool_dir: str = ".cap-usage-spool",
        batch_size: int = 100,
        flush_interval: float = 5.0,
        dead_letter_after: int = 5,
        send_fn: SendFn | None = None,
    ) -> None:
        self._endpoint = endpoint
        self._batch_size = max(1, min(batch_size, BATCH_MAX))
        self._flush_interval = flush_interval
        self._dead_letter_after = max(1, dead_letter_after)
        self._send: SendFn | None = send_fn or (
            _http_sender(endpoint, service_token) if endpoint else None
        )
        self._spool = Path(spool_dir)
        self._journal = self._spool / "journal.jsonl"
        self._pos_file = self._spool / "ack.pos"
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._fail_streak = 0
        self._poisoned_last_flush = False  # True when the last flush hit a poison batch

        self._spool.mkdir(parents=True, exist_ok=True)
        self._journal.touch(exist_ok=True)

    # ---- Lifecycle ----

    @classmethod
    def from_env(cls) -> "UsageReporter":
        """No-op when CAP_USAGE_ENDPOINT is empty."""
        return cls(
            endpoint=os.getenv("CAP_USAGE_ENDPOINT", ""),
            service_token=os.getenv("CAP_SERVICE_TOKEN", ""),
            spool_dir=os.getenv("CAP_SPOOL_DIR", ".cap-usage-spool"),
            batch_size=int(os.getenv("CAP_USAGE_BATCH_SIZE", "100")),
            flush_interval=float(os.getenv("CAP_USAGE_FLUSH_INTERVAL", "5")),
        )

    def start(self) -> "UsageReporter":
        if self._send is None:
            return self
        self._thread = threading.Thread(target=self._loop, name="usage-reporter", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 10.0) -> None:
        """Graceful stop: one synchronous flush, then join the thread."""
        self._stop.set()
        self.flush()
        if self._thread is not None:
            self._thread.join(timeout=timeout)
            self._thread = None

    def __enter__(self) -> "UsageReporter":
        return self.start()

    def __exit__(self, *exc: object) -> None:
        self.stop()

    # ---- Data path ----

    def record(
        self,
        *,
        tenant_id: int,
        workspace_id: int,
        capability_id: int,
        dimension: str,
        quantity: float,
        key_id: int | None = None,
        consumer_name: str = "",  # X-Consumer-Name injected by the gateway
        capability_version: str = "",
        latency_ms: int = 0,
        status_code: int = 200,
        trace_id: str = "",
    ) -> None:
        """Record one usage event (spool first, report later)."""
        if self._send is None:
            return
        event = {
            "event_id": uuid.uuid4().hex,
            "ts": _utc_now_iso(),
            "tenant_id": tenant_id,
            "workspace_id": workspace_id,
            "key_id": key_id,
            "consumer_name": consumer_name or None,
            "capability_id": capability_id,
            "capability_version": capability_version,
            "dimension": dimension,
            "quantity": quantity,
            "latency_ms": latency_ms,
            "status_code": status_code,
            "trace_id": trace_id,
        }
        with self._lock:
            with self._journal.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(event, ensure_ascii=False) + "\n")

    # ---- Synchronous flush (shared by loop, stop() and tests) ----

    def flush(self) -> int:
        """Push pending events; return the number acked this round."""
        if self._send is None:
            return 0
        sent_total = 0
        while True:
            events, end_offset = self._read_unacked(self._batch_size)
            if not events:
                return sent_total
            try:
                ok = self._send(events)
            except PoisonBatchError:
                # Poison batch: retries cannot succeed; consecutive-failure
                # counting in _loop decides when to dead-letter it.
                self._poisoned_last_flush = True
                return sent_total
            if ok:
                self._write_pos(end_offset)
                sent_total += len(events)
            else:
                return sent_total  # transient failure: keep journal, retry next round

    def _loop(self) -> None:
        last_flush = time.monotonic()
        while not self._stop.wait(0.2):
            has_pending = self._journal.stat().st_size > self._acked_offset()
            if has_pending and time.monotonic() - last_flush >= self._flush_interval:
                self._poisoned_last_flush = False
                sent = self.flush()
                poisoned = self._poisoned_last_flush
                last_flush = time.monotonic()
                if sent > 0:
                    self._fail_streak = 0
                elif poisoned:
                    # Head-of-line protection for poison batches only: after
                    # dead_letter_after consecutive 4xx rejections, skip the
                    # batch. Transient failures never count toward this.
                    self._fail_streak += 1
                    if self._fail_streak >= self._dead_letter_after:
                        self._dead_letter_pending_batch()
                        self._fail_streak = 0
                self._stop.wait(0.05)  # brief pause between rounds
            elif not has_pending:
                last_flush = time.monotonic()
                self._fail_streak = 0

    def _dead_letter_pending_batch(self) -> None:
        """Skip the first unacked batch: keep the journal, advance the ack
        offset. Roll back ack.pos to resend after manual triage."""
        events, end = self._read_unacked(self._batch_size)
        log.critical(
            "usage batch dead-lettered: %d events after %d failed flushes; "
            "ids=%s; reset ack.pos to retry manually",
            len(events),
            self._dead_letter_after,
            ", ".join(str(e.get("event_id", "?"))[:12] for e in events[:5]),
        )
        self._write_pos(end)

    # ---- Journal / offset management ----

    def _acked_offset(self) -> int:
        try:
            return int(self._pos_file.read_text().strip() or 0)
        except (FileNotFoundError, ValueError):
            return 0

    def _write_pos(self, offset: int) -> None:
        tmp = self._pos_file.with_suffix(".pos.tmp")
        tmp.write_text(str(offset))
        tmp.replace(self._pos_file)  # atomic rename; no torn offsets

    def _read_unacked(self, limit: int) -> tuple[list[dict[str, Any]], int]:
        """Read from the ack offset; return (up to limit events, end byte offset)."""
        offset = self._acked_offset()
        events: list[dict[str, Any]] = []
        with self._journal.open("rb") as fh:
            fh.seek(offset)
            for line in fh:
                if len(events) >= limit:
                    break
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    pass  # partial line from a crash: skip, offset unchanged
                offset += len(line)
            if not events:
                # no partial-line concept here: advance to EOF, drop the torn tail
                fh.seek(0, os.SEEK_END)
                tail = fh.tell()
                if tail != offset:
                    self._write_pos(tail)
        return events, offset
