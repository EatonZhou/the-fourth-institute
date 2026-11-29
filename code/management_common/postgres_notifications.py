"""Dedicated PostgreSQL change subscriptions and bounded notification reads."""
from contextlib import closing, contextmanager


@contextmanager
def listen(dsn, channel, **options):
    """Yield a selectable connection after LISTEN has committed."""
    import psycopg
    from psycopg import sql

    with psycopg.connect(dsn, autocommit=True, **options) as connection:
        connection.execute(sql.SQL("LISTEN {}").format(sql.Identifier(channel)))
        yield connection


def run_subscription(dsn, channel, consume, *, stopped, retry_errors, on_error, **options):
    """Re-subscribe before restarting the consumer after a recoverable error."""
    while not stopped():
        try:
            with listen(dsn, channel, **options) as connection:
                return consume(connection)
        except retry_errors as exc:
            on_error(exc)


def notifications(connection, *, timeout, stop_after=None):
    """Release the driver's read generator even when the consumer breaks early."""
    return closing(connection.notifies(timeout=timeout, stop_after=stop_after))


def schema_payloads(connection, schema, *, timeout, burst_seconds=None):
    """Read one wakeup, optionally draining a burst after a matching payload."""
    def read(wait, stop_after):
        with notifications(connection, timeout=wait, stop_after=stop_after) as changes:
            for change in changes:
                source, separator, payload = str(change.payload or "").partition(":")
                if separator and source == schema and payload:
                    yield payload

    matched = False
    for payload in read(timeout, 1):
        matched = True
        yield payload
    if matched and burst_seconds is not None:
        yield from read(burst_seconds, None)
