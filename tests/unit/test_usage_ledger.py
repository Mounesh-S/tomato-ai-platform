import uuid

import asyncpg

from gateway.limits.usage_ledger import MAX_FLUSH_ATTEMPTS, LedgerRow, UsageLedger


class FlakyPool:
    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.saved_request_ids: list[str] = []

    async def executemany(self, query: str, rows: list[tuple[object, ...]]) -> None:
        if self.failures:
            self.failures -= 1
            raise asyncpg.InterfaceError("connection was closed")
        self.saved_request_ids.extend(str(row[2]) for row in rows)


def ledger_row(request_id: str) -> LedgerRow:
    return LedgerRow(uuid.uuid4(), uuid.uuid4(), request_id, "alpha", "alpha-small", 10, 5, 100, False)


async def test_rows_that_failed_to_save_are_saved_on_a_later_flush() -> None:
    pool = FlakyPool(failures=2)
    ledger = UsageLedger(pool)  # type: ignore[arg-type]
    for request_id in ("r1", "r2", "r3"):
        ledger.record(ledger_row(request_id))

    assert await ledger._flush_batch() == 0
    assert await ledger._flush_batch() == 0
    assert await ledger._flush_batch() == 3
    assert pool.saved_request_ids == ["r1", "r2", "r3"]


async def test_a_batch_that_never_saves_is_dropped_so_later_rows_still_get_through() -> None:
    pool = FlakyPool(failures=MAX_FLUSH_ATTEMPTS)
    ledger = UsageLedger(pool)  # type: ignore[arg-type]
    ledger.record(ledger_row("bad"))
    for _ in range(MAX_FLUSH_ATTEMPTS):
        await ledger._flush_batch()
    ledger.record(ledger_row("good"))

    assert await ledger._flush_batch() == 1
    assert pool.saved_request_ids == ["good"]
