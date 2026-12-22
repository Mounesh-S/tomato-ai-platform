import asyncio
import contextlib
import logging
from collections.abc import Callable

import asyncpg

logger = logging.getLogger("config_watcher")


class ConfigVersionWatcher:
    # Polls the one-row config_version table and calls on_change when teams, keys, routes or prompt labels change.
    def __init__(self, postgres_pool: asyncpg.Pool, poll_interval_s: float, on_change: Callable[[], None]) -> None:
        self._postgres_pool = postgres_pool
        self._poll_interval_s = poll_interval_s
        self._on_change = on_change
        self._last_seen_version: int | None = None
        self._polling_task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self._last_seen_version = await self._read_version()
        self._polling_task = asyncio.create_task(self._poll_forever())

    async def stop(self) -> None:
        if self._polling_task is not None:
            self._polling_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._polling_task

    async def _read_version(self) -> int:
        version: int = await self._postgres_pool.fetchval("SELECT version FROM config_version")
        return version

    async def _poll_forever(self) -> None:
        while True:
            await asyncio.sleep(self._poll_interval_s)
            try:
                current_version = await self._read_version()
            except (OSError, TimeoutError, asyncpg.PostgresError) as error:
                logger.warning("could not read config version: %r", error)
                continue
            if current_version != self._last_seen_version:
                self._last_seen_version = current_version
                self._on_change()
