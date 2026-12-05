"""Browser subscriptions use the existing Portal event stream and own no SQL objects."""


def migrate(conn):
    """No stored data needs conversion for the browser cutover."""


def verify(conn):
    """Database checks for event producers belong to their owning migrations."""
