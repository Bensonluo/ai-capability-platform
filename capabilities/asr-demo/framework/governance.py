"""Structured logging (JSON with trace ids), request recording with
redaction sampling, and metering field output."""
from __future__ import annotations

import datetime as _dt
import json
import logging
import random
import threading
import uuid
from pathlib import Path
from typing import Any

from pydantic import BaseModel


def new_trace_id() -> str:
    return uuid.uuid4().hex[:16]


def utc_now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds")


class JsonFormatter(logging.Formatter):
    """Serialize a log record as a single JSON line."""

    def __init__(self, capability: str) -> None:
        super().__init__()
        self.capability = capability

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": utc_now_iso(),
            "level": record.levelname,
            "capability": self.capability,
        }
        payload.update(getattr(record, "extra_fields", {}))
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False, default=str)


def field_log(logger: logging.Logger, level: int, event: str, **fields: Any) -> None:
    """Log with structured fields, e.g. field_log(log, INFO, "request", ...)."""
    logger.log(level, event, extra={"extra_fields": {"event": event, **fields}})


class Recorder:
    """Request recorder: samples request/response pairs to a daily jsonl file.

    Modes:
      redacted (default): persists kernel.redact()-processed pairs; replay of a
        redacted input reports DRIFT as expected.
      faithful: persists raw payloads for exact replay; use only for
        non-sensitive capabilities or with encrypted storage.
    """

    def __init__(self, sample_rate: float = 0.1, directory: str = "recordings", mode: str = "redacted") -> None:
        if mode not in ("redacted", "faithful"):
            raise ValueError(f"unknown record mode: {mode}")
        self._mode = mode
        self._rate = max(0.0, min(1.0, sample_rate))
        self._dir = Path(directory)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()

    def maybe_record(
        self,
        redact_fn,
        trace_id: str,
        req: BaseModel,
        resp: BaseModel,
    ) -> None:
        if self._rate <= 0 or random.random() >= self._rate:
            return
        safe_req, safe_resp = (req, resp) if self._mode == "faithful" else redact_fn(req, resp)
        payload = {
            "ts": utc_now_iso(),
            "trace_id": trace_id,
            "request": safe_req.model_dump(),
            "response": safe_resp.model_dump(),
        }
        path = self._dir / f"records-{_dt.date.today().isoformat()}.jsonl"
        line = json.dumps(payload, ensure_ascii=False, default=str)
        with self._lock:
            with path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
