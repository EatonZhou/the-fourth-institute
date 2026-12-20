"""Lineage blackboard instructions (decision_ed2c1ed5c245).

The graph objects (the blackboard and its ``attach`` wires) are edited by ``ApplyLineageChanges``;
these handlers read and write the entries.  The permission system has already decided whether the
caller may read or write in the Lineage. Attach wires describe graph topology only.
"""
from __future__ import annotations

import time
from typing import Any, Iterator

from management_common.service.shutdown import wait_for_shutdown
from management_portal.hatg.contracts import invalid, not_found
from management_portal.hatg.kernel import Invocation

from .. import blackboard_storage; from ..lineage import blackboard_events as lineage_blackboard_events
from .common import store

from .. import watch_state

STREAM_HEARTBEAT_SECONDS = 15.0


def _wrap(error: Exception):
    """Domain errors of the storage layer, in the instruction vocabulary."""

    if isinstance(error, KeyError):
        return not_found(str(error).strip("'\""))
    if isinstance(error, ValueError):
        return invalid(str(error))
    return error


def create_board_entry(inv: Invocation) -> dict[str, Any]:
    lineage_id, board_id = inv.argument("lineage_id"), inv.argument("board_id")

    def write(connection: Any) -> dict[str, Any]:
        blackboard_storage.board_record(connection, board_id, lineage_id)
        return blackboard_storage.append_entry(
            connection, board_id=board_id, lineage_id=lineage_id, author_id=inv.caller,
            kind=inv.argument("kind") or "", text=inv.argument("text"), data=inv.argument("data"),
            refs=inv.argument("refs"), supersedes=inv.argument("supersedes"), expires_at=inv.argument("expires_at"))

    try:
        result = store().database.write(write)
    except (KeyError, ValueError) as error:
        raise _wrap(error) from None
    # An Event Source observing entries should see this one at once.
    with store().database.read() as connection:
        lineage_blackboard_events.notify_written(connection, lineage_id)
    return result


def list_board_entries(inv: Invocation) -> dict[str, Any]:
    lineage_id, board_id = inv.argument("lineage_id"), inv.argument("board_id")
    try:
        with store().database.read() as connection:
            blackboard_storage.board_record(connection, board_id, lineage_id)
            return blackboard_storage.list_entries(
                connection, board_id=board_id, lineage_id=lineage_id, reader_id=inv.caller,
                cursor=inv.argument("cursor"), limit=inv.argument("limit"),
                author_id=inv.argument("author_id") or "", kind=inv.argument("kind") or "")
    except (KeyError, ValueError) as error:
        raise _wrap(error) from None


def watch_board(inv: Invocation) -> Iterator[list[dict[str, Any]]]:
    lineage_id, board_id = inv.argument("lineage_id"), inv.argument("board_id")
    kind = inv.argument("kind") or ""
    cursor = int(inv.argument("after_cursor") or 0)
    last_yield = time.monotonic()
    while True:
        snapshot = watch_state.snapshot(("board", board_id), ("lineage", lineage_id))
        try:
            with store().database.read() as connection:
                blackboard_storage.board_record(connection, board_id, lineage_id)
                page = blackboard_storage.list_entries(
                    connection, board_id=board_id, lineage_id=lineage_id, reader_id=inv.caller,
                    cursor=str(cursor), limit=200, kind=kind)
        except (KeyError, ValueError) as error:
            raise _wrap(error) from None
        entries = page["entries"]
        if cursor > page["latest_seq"]:
            # A cursor ahead of the board (a stale or foreign one) would wait forever: restart from the end.
            cursor = page["latest_seq"]
            last_yield = time.monotonic()
            yield [{"cursor": cursor, "snapshot_required": True, "entries": [], "earliest_seq": page["earliest_seq"]}]
        elif entries:
            cursor = entries[-1]["seq"]
            last_yield = time.monotonic()
            yield [{"cursor": cursor, "entries": entries, "earliest_seq": page["earliest_seq"]}]
            if page["next_cursor"]:
                continue
        elif time.monotonic() - last_yield >= STREAM_HEARTBEAT_SECONDS:
            last_yield = time.monotonic()
            yield []
        if (yield from watch_state.wait(snapshot, last_yield, STREAM_HEARTBEAT_SECONDS, wait_for_shutdown)):
            return


def set_board_read_position(inv: Invocation) -> dict[str, Any]:
    lineage_id, board_id = inv.argument("lineage_id"), inv.argument("board_id")

    def write(connection: Any) -> dict[str, Any]:
        blackboard_storage.board_record(connection, board_id, lineage_id)
        return blackboard_storage.set_read_position(
            connection, board_id=board_id, lineage_id=lineage_id, reader_id=inv.caller, seq=inv.argument("seq"))

    try:
        return store().database.write(write)
    except (KeyError, ValueError) as error:
        raise _wrap(error) from None


def delete_board_entry(inv: Invocation) -> dict[str, Any]:
    lineage_id, board_id = inv.argument("lineage_id"), inv.argument("board_id")

    def write(connection: Any) -> dict[str, Any]:
        blackboard_storage.board_record(connection, board_id, lineage_id)
        return blackboard_storage.retract_entry(
            connection, board_id=board_id, lineage_id=lineage_id, entry_id=inv.argument("entry_id"))

    try:
        return store().database.write(write)
    except (KeyError, ValueError) as error:
        raise _wrap(error) from None


HANDLERS = {
    "CreateBoardEntry": create_board_entry,
    "ListBoardEntries": list_board_entries,
    "SetBoardReadPosition": set_board_read_position,
    "DeleteBoardEntry": delete_board_entry,
}
STREAMS = {"WatchBoard": watch_board}
