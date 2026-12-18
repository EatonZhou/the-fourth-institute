from __future__ import annotations

import logging
from typing import Any

from nats.aio.client import Client
from nats.errors import Error as NatsError

_LOG = logging.getLogger(__name__)


class NotificationNatsClient(Client):
    """Keep delayed PONG replies aligned after a timed-out flush."""

    async def close_transport(self) -> None:
        """Release the client before a worker exits or opens a replacement."""
        try:
            await self.close()
        except (NatsError, OSError) as exc:
            _LOG.warning("Notification transport close failed: %s", exc)

    async def _process_pong(self) -> None:
        if self._pongs and self._pongs[0].done():
            self._pongs.pop(0)
            self._pongs_received += 1
            self._pings_outstanding = 0
            return
        await super()._process_pong()


async def connect_notifications(**options: Any) -> NotificationNatsClient:
    client = NotificationNatsClient()
    try:
        await client.connect(**options)
    except BaseException:
        # Timeout cancellation may arrive after TCP connect but before INFO.
        await client.close_transport()
        raise
    return client
