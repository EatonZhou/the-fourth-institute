"""Reclaim burst capacity without evicting the sessions needed by ongoing work."""
import time

from .connections import PortalConnectionPool


class DomainConnectionPool(PortalConnectionPool):
    def __init__(self, *args, warm_size=0, warm_idle=0.0, **kwargs):
        self._warm_size = warm_size
        self._warm_idle = warm_idle
        self._last_busy = time.monotonic()
        super().__init__(*args, **kwargs)

    def _shrink_pool(self):
        # psycopg schedules this on its maintenance workers. Both checkout
        # paths update the driver's minimum idle count under the same lock.
        # It measures spare capacity even if FIFO or schema affinity rotates
        # traffic through every session. Retire that surplus in one pass.
        with self._lock:
            if self.closed or self._waiting or self._pool_full_event is not None:
                return
            spare = min(self._nconns_min, len(self._pool))
            now = time.monotonic()
            if spare < self._nconns:
                self._last_busy = now
            floor = self.min_size
            if now - self._last_busy < self._warm_idle:
                floor = max(floor, self._warm_size)
            count = min(spare, max(0, self._nconns - floor))
            retired = [self._pool.popleft() for _ in range(count)]
            self._nconns -= count
            self._nconns_min = len(self._pool)

        # Keep the most recently returned sessions. Closing sockets must
        # not block a checkout or a return under the pool lock.
        for connection in retired:
            self._close_connection(connection)
