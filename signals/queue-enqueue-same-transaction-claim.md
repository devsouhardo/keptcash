---
kind: signal
category: bug
frequency: 1
sources:
  - backend/tests/test_qbo_sync.py::test_qbo_429_uses_worker_queue_retry_backoff
  - backend/tests/test_qbo_sync.py::test_qbo_sync_records_fetch_error_in_sync_health_without_killing_worker
domain: [foundation-chain, l2-case-engine]
status: actioned
---

`queue.enqueue()` defaulted `run_at` to Python's `datetime.now(UTC)`, which is a few microseconds
later than the transaction's `now()` that `claim_one` compares against (`run_at <= now()`). Any
test — or handler — that enqueues and claims inside one transaction therefore never sees its own
job. Two `test_qbo_sync` tests did exactly that and were deterministically red on Linux (Docker
Postgres shares the host clock); they passed on the M1 machine only by clock luck.

Fix: let the column default (`now()`) apply when `run_at` is None. One line, `coalesce(%s, now())`.

## Timeline
2026-09-02 | seen on every local `pytest` run during M2 (#16-#21), root-caused, fixed in its own PR
