"""A small time-based cache for data fetched from the internet.

Shared by every scan: release data, ct scripts, registry digests and tokens.
Two things on top of a dict:

- `once()` runs at most one fetch per key at a time. A full scan looks at
  several guests on each node at once, and those often run the same app, so
  without it a cache miss would send the same request to GitHub several times.
- Old entries are swept out, so the cache doesn't grow for as long as
  lxcwatch runs.
"""

import asyncio
import contextvars
import time
from collections.abc import Awaitable, Callable

# Set while a manual scan runs: cache entries older than this count as
# missing, so each repo/script is fetched fresh once per scan (and shared by
# every guest in it). Scheduled scans leave it unset and use the cache.
FRESH_SINCE: contextvars.ContextVar[float | None] = contextvars.ContextVar("fresh_since", default=None)

MAX_AGE = 7 * 86400  # nothing is kept longer than this
SWEEP_EVERY = 256  # puts between sweeps


class TTLCache:
    def __init__(self, max_age: float = MAX_AGE):
        self.max_age = max_age
        self._data: dict[tuple, tuple[float, object]] = {}
        self._inflight: dict[tuple, tuple[float, asyncio.Future]] = {}
        self._puts = 0

    def __len__(self) -> int:
        return len(self._data)

    def get(self, key: tuple, ttl: float, fresh: bool = True) -> tuple[bool, object]:
        """(hit, value). With `fresh`, entries older than FRESH_SINCE miss."""
        hit = self._data.get(key)
        since = FRESH_SINCE.get() if fresh else None
        if hit and time.time() - hit[0] < ttl and (since is None or hit[0] >= since):
            return True, hit[1]
        return False, None

    def peek(self, key: tuple) -> tuple[float, object] | None:
        """(stored at, value) whatever its age: the last good copy to fall back on."""
        return self._data.get(key)

    def put(self, key: tuple, value):
        self._data[key] = (time.time(), value)
        self._puts += 1
        if self._puts % SWEEP_EVERY == 0:
            self.sweep()
        return value

    def sweep(self) -> None:
        cutoff = time.time() - self.max_age
        for key in [k for k, (at, _) in self._data.items() if at < cutoff]:
            del self._data[key]

    async def once(self, key: tuple, fetch: Callable[[], Awaitable[object]]):
        """Run `fetch`, unless the same key is already being fetched: then wait
        for that one. The fetch decides what to cache (failures often aren't)."""
        since = FRESH_SINCE.get()
        running = self._inflight.get(key)
        # A fetch that began before this manual scan doesn't count as fresh.
        if running and (since is None or running[0] >= since):
            return await asyncio.shield(running[1])
        fut: asyncio.Future = asyncio.get_running_loop().create_future()
        self._inflight[key] = (time.time(), fut)
        try:
            value = await fetch()
        except asyncio.CancelledError:
            fut.cancel()
            raise
        except BaseException as e:
            fut.set_exception(e)
            fut.exception()  # mark it retrieved: nobody may be waiting
            raise
        else:
            fut.set_result(value)
            return value
        finally:
            if self._inflight.get(key, (0, None))[1] is fut:
                del self._inflight[key]
