"""Resume Mailbox invalidations across Web workers and process restarts."""
import time
from functools import lru_cache

from management_common.portal.database import portal_database, portal_database_url
from management_common.state import changes
from management_common.state.notifications import generations

PREFIX = "mailbox-watch-v2:"


@lru_cache(maxsize=8)
def _store(dsn, schema):
    return portal_database(schema="portal_changes")


def watch(actor, cursor, timeout):
    store = _store(portal_database_url(), changes.schema())
    clock = generations(store.dsn)
    after = None
    if cursor.startswith(PREFIX):
        value = cursor[len(PREFIX):]
        if value.isascii() and value.isdecimal() and len(value) <= 19 and int(value) <= 2**63-1:
            after = int(value)
    deadline = time.monotonic() + timeout
    while True:
        token = clock.snapshot(changes.schema() + ":stream:mailbox")
        with store.read() as connection:
            page = changes.page(connection, "mailbox", actor.lower(), after=after, include_broadcast=True)
        remaining = deadline - time.monotonic()
        if page.items or page.reset or remaining <= 0:
            # A global change never discloses the identity of its source to readers.
            reset = page.reset or any(key == "*" for key, _, _ in page.items)
            yield [{"cursor": PREFIX + str(page.cursor), "snapshot_required": reset,
                    "keys": [] if reset else [key for key, _, _ in page.items]}]
            after = page.cursor
            if remaining <= 0:
                return
            continue
        if token is None:
            time.sleep(min(5, remaining))
        else:
            clock.wait(token, timeout=min(60, remaining))
