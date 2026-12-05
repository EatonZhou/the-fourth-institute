"""UTC clock and the timestamp formats used by Portal records."""
from __future__ import annotations

from datetime import datetime, timezone
from functools import partial


def utc_now(*, clock=None) -> datetime:
    return (datetime if clock is None else clock).now(timezone.utc)


def utc_now_iso(*, timespec: str = "seconds", zulu: bool = True, clock=None) -> str:
    """Render now with the precision and UTC suffix required by the record."""
    instant = utc_now() if clock is None else utc_now(clock=clock)
    value = instant.isoformat(timespec=timespec)
    return value.removesuffix("+00:00") + "Z" if zulu else value


utc_now_iso_millis = partial(utc_now_iso, timespec="milliseconds")
utc_now_iso_micros = partial(utc_now_iso, timespec="microseconds")
utc_now_iso_auto = partial(utc_now_iso, timespec="auto")
utc_now_offset_seconds = partial(utc_now_iso, zulu=False)
utc_now_offset_micros = partial(utc_now_iso, timespec="microseconds", zulu=False)
utc_now_offset_auto = partial(utc_now_iso, timespec="auto", zulu=False)
