"""UsageReporter tests: journal durability, batching, retries, at-least-once.

Run with the control-plane venv:
  cd template-poc-serving && ../services/control-plane/.venv/bin/pytest framework/test_reporter.py -q
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from framework.reporter import PoisonBatchError, UsageReporter  # noqa: E402


def _mk_reporter(tmp_path, send_fn, **kw):
    return UsageReporter(
        endpoint="http://test",
        spool_dir=str(tmp_path / "spool"),
        send_fn=send_fn,
        **kw,
    )


def _evt(i: int) -> dict:
    return {
        "tenant_id": 1,
        "workspace_id": 1,
        "capability_id": 1,
        "dimension": "image_count",
        "quantity": 1.0,
        "trace_id": f"t{i}",
    }


def test_noop_when_endpoint_missing(tmp_path):
    r = UsageReporter(spool_dir=str(tmp_path / "s"))  # no endpoint -> no-op
    r.record(**_evt(0))
    r.start()
    r.stop()
    assert (tmp_path / "s" / "journal.jsonl").stat().st_size == 0


def test_journal_survives_crash_and_flushes_once(tmp_path):
    sent: list[dict] = []

    def send(events):
        sent.extend(events)
        return True

    # First lifetime: record only, no flush (simulated crash before offset write)
    r1 = _mk_reporter(tmp_path, send)
    for i in range(3):
        r1.record(**_evt(i))

    # Second lifetime: new reporter on the same spool dir resumes the journal
    r2 = _mk_reporter(tmp_path, send).start()
    r2.stop(timeout=5)
    assert len(sent) == 3  # delivered exactly once (never acked before crash)
    assert r2._acked_offset() == (tmp_path / "spool" / "journal.jsonl").stat().st_size


def test_retry_after_failure(tmp_path):
    sent: list[dict] = []
    calls = {"n": 0}

    def flaky(events):
        calls["n"] += 1
        if calls["n"] == 1:
            return False  # first attempt fails; journal kept
        sent.extend(events)
        return True

    r = _mk_reporter(tmp_path, flaky)
    r.record(**_evt(0))
    assert r.flush() == 0  # failed round: nothing acked
    assert r.flush() == 1  # retry succeeds
    assert len(sent) == 1


def test_at_least_once_resend_on_ack_loss(tmp_path):
    """Crash after POST but before offset write -> resend (server dedupes by event_id)."""
    received: list[dict] = []

    def send(events):
        received.extend(events)
        return True

    r1 = _mk_reporter(tmp_path, send)
    r1.record(**_evt(0))
    # Send manually without persisting the offset (crash before ack write)
    events, _ = r1._read_unacked(10)
    assert send(events)

    r2 = _mk_reporter(tmp_path, send).start()
    r2.stop(timeout=5)
    assert len(received) == 2  # duplicate delivery: the "at least" half of the semantics
    assert received[0]["event_id"] == received[1]["event_id"]


def test_batch_size_splits_requests(tmp_path):
    batches: list[int] = []

    def send(events):
        batches.append(len(events))
        return True

    r = _mk_reporter(tmp_path, send, batch_size=2)
    for i in range(5):
        r.record(**_evt(i))
    r.flush()
    assert batches == [2, 2, 1]  # per-batch cap applies; tail is the remainder


def test_event_shape_matches_control_plane_contract(tmp_path):
    seen: list[dict] = []

    def send(events):
        seen.extend(events)
        return True

    r = _mk_reporter(tmp_path, send)
    r.record(**_evt(0), latency_ms=42, status_code=201, key_id=7)
    r.record(**_evt(1), consumer_name="cap-platform_cap-anla")
    r.flush()
    assert len(seen) == 2
    e = seen[0]
    # UsageEventIn contract: event_id 8-64 chars / quantity>0 / ts ISO8601
    assert 8 <= len(e["event_id"]) <= 64
    assert e["quantity"] > 0 and "+" in e["ts"]
    assert e["latency_ms"] == 42 and e["status_code"] == 201 and e["key_id"] == 7
    assert set(e) == {
        "event_id", "ts", "tenant_id", "workspace_id", "key_id", "capability_id",
        "capability_version", "dimension", "quantity", "latency_ms", "status_code", "trace_id",
        "consumer_name",
    }
    # Attribution: consumer_name passed through when present, else None
    assert seen[1]["consumer_name"] == "cap-platform_cap-anla"
    assert e["consumer_name"] is None


def test_dead_letter_after_repeated_failures(tmp_path):
    """Head-of-line protection: poison batch (4xx) dead-letters after N consecutive rejections."""
    import time as _t

    calls = {"n": 0}
    def always_reject(events):
        calls["n"] += 1
        raise PoisonBatchError("server rejected batch: HTTP 422")

    r = _mk_reporter(tmp_path, always_reject, flush_interval=0.05, dead_letter_after=2)
    r.record(**_evt(0))
    r.record(**_evt(1))
    r.start()
    _t.sleep(1.2)  # >=2 poison rounds -> one dead-lettered batch
    r.stop()
    assert (tmp_path / "spool" / "ack.pos").read_text().strip() == str(
        (tmp_path / "spool" / "journal.jsonl").stat().st_size
    ), "ack should advance to EOF after dead-lettering"
    assert calls["n"] >= 2
    # New events after dead-letter: the skipped batch is never resent
    r.record(**_evt(2))
    _t.sleep(0.8)
    assert calls["n"] < 20, "dead-lettered batch must not be retried forever"


def test_transient_outage_never_dead_letters(tmp_path):
    """Outage never dead-letters: transient failures do not count; full delivery after recovery."""
    import time as _t

    state = {"down": True}
    sent: list[dict] = []

    def send(events):
        if state["down"]:
            return False  # connection failure (e.g. control plane scaled to 0); transient
        sent.extend(events)
        return True

    r = _mk_reporter(tmp_path, send, flush_interval=0.05, dead_letter_after=2)
    for i in range(3):
        r.record(**_evt(i))
    r.start()
    _t.sleep(1.0)  # ~20 failed rounds, far beyond dead_letter_after=2, all transient
    journal_size = (tmp_path / "spool" / "journal.jsonl").stat().st_size
    pos = tmp_path / "spool" / "ack.pos"
    assert not pos.exists() or pos.read_text().strip() != str(journal_size), (
        "no dead-letter advance during an outage (ack not at EOF)"
    )
    state["down"] = False  # control plane back up
    _t.sleep(1.0)
    r.stop()
    assert len(sent) == 3, "journal fully replayed after recovery"
