"""Physical PostgreSQL sessions, including sessions owned by psycopg_pool."""
import traceback

import psycopg


def _release_failed_attempt(error):
    # libpq can have an open socket even though authentication/handshake failed.
    # Drop generator and wait-frame locals while the error is still reportable.
    traceback.clear_frames(error.__traceback__)
    if isinstance(error, psycopg.Error) and error.pgconn is not None:
        error.pgconn.finish()


class PhysicalConnection(psycopg.Connection):
    @classmethod
    def _connect_gen(cls, *args, **kwargs):
        # Clean up each host attempt before psycopg aggregates errors or retries.
        try:
            return (yield from super()._connect_gen(*args, **kwargs))
        except Exception as error:
            _release_failed_attempt(error)
            raise

    @classmethod
    def connect(cls, *args, **kwargs):
        # A pooled session serves several schemas. Identical SQL can return
        # different row types after search_path changes between checkouts.
        kwargs.setdefault("prepare_threshold", None)
        try:
            return super().connect(*args, **kwargs)
        except BaseException as error:
            _release_failed_attempt(error)
            raise
