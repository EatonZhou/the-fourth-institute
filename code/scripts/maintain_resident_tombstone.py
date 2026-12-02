"""Inspect or quarantine one historical malformed replay memo as a local database operator.

Run with the Resource owner's database configuration. Inspect writes a new
private snapshot in a private directory. After reviewing it, apply requires that
exact snapshot, a new private archive path and a reason. Database privileges
authorize the operator; the receipt records the authenticated database role.
"""
import argparse
import json
from pathlib import Path

from management_common.file.permissions import assert_private_directory, create_private_file, read_private_bytes
from management_portal.resources.registry_store import get_registry_store
from management_portal.resources.tombstone_maintenance import inspect_resident_memo, quarantine_resident_memo


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="action", required=True)
    inspect = commands.add_parser("inspect")
    apply = commands.add_parser("apply")
    for command in (inspect, apply):
        command.add_argument("resident_id")
        command.add_argument("--snapshot", type=Path, required=True)
    apply.add_argument("--archive", type=Path, required=True)
    apply.add_argument("--reason", required=True)
    args = parser.parse_args(argv)
    store = get_registry_store()
    if args.action == "inspect":
        record = inspect_resident_memo(store, args.resident_id)
        with create_private_file(args.snapshot) as stream:
            stream.write(json.dumps(record, ensure_ascii=False).encode("utf-8"))
        return
    assert_private_directory(args.archive.parent)
    with store.database.snapshot() as connection:
        operator = connection.execute("SELECT current_user AS actor").fetchone()["actor"]
    receipt = quarantine_resident_memo(
        store, args.resident_id, expected=json.loads(read_private_bytes(args.snapshot)),
        archive_path=args.archive, actor=f"db:{operator}", reason=args.reason,
    )
    print(json.dumps(receipt, ensure_ascii=False))


if __name__ == "__main__":
    main()
