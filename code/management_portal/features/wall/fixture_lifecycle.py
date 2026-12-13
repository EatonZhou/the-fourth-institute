"""WALL owns both the test registration and the durable proof of its removal."""
from pathlib import Path

from management_common.instance.locations import located_path
from management_common.state import deletions

from management_common.resource.lifecycle import LifecycleStore
from . import backend, store
from .registration import enlist as enlist, record_removal as record_removal


def _audit_id(cause):
    identifier = cause.partition(":")[2]
    return int(identifier) if identifier.isdecimal() else identifier


def release(scope_id, actor, pending, *, content, include_released=False, timeout=30):
    lifecycle = LifecycleStore()
    scope = lifecycle.scope(scope_id)
    if (not scope or scope["actor"] != actor or scope["state"] not in {"closing", "complete"}
            or (pending and scope["state"] == "complete")):
        raise ValueError("WALL fixture release requires the original closing scope and actor")

    receipts = []
    keys = set(pending)
    if include_released:
        # Case cleanup may follow Run cleanup. Read the same generation's
        # owner proof, including children registered below the fixture root.
        with lifecycle.db.read() as conn:
            keys.update(row[0] for row in conn.execute(
                f"""SELECT a.resource_id FROM allocations a JOIN {deletions.table()} d
                ON d.kind='wall' AND (d.resource_id,d.owner_id)=(a.resource_id,a.scope_id)
                WHERE a.scope_id=%s AND a.released""", (scope_id,)))
    for key in sorted(keys):
        if not lifecycle.owns(scope_id, key):
            raise ValueError(f"{key}: original allocation is required")
        def live():
            with store.database().read() as conn:
                return conn.execute("SELECT project_id,root FROM wall_projects WHERE id=%s", (key,)).fetchone()
        row = live()
        with store.database().read() as conn:
            deletion = deletions.get(conn, "wall", key)
        if key not in pending and row:
            raise ValueError(f"{key}: released WALL registration was replaced")
        if not row and not deletion and key != "project-" + backend.digest(str(content)):
            continue
        parent = None
        if row:
            parent = row["project_id"]
            path = Path(located_path(row["root"]))
            if path.resolve() != path or not path.is_relative_to(content) or key != "project-" + backend.digest(str(path)):
                raise ValueError(f"{key}: original WALL allocation and directory are required")
        if row:
            if not backend._parent_registered(parent):
                raise ValueError(f"{key}: await UnregisterWallProject with orphaned_project_id={parent}")
            def still_owned():
                current = live()
                if current and (key not in lifecycle.pending(scope_id) or dict(current) != dict(row)):
                    raise ValueError(f"{key}: WALL registration was replaced")
                return bool(current)
            backend.release_test_project(key, actor, timeout=timeout, verify=still_owned)
            with store.database().read() as conn:
                deletion = deletions.get(conn, "wall", key)
        if (not deletion or deletion["owner_id"] != scope_id or parent and deletion["project_id"] != parent
                or not backend.test_project_absent(key, actor)):
            raise ValueError(f"{key}: WALL unregister audit and authenticated absence are required")
        receipts.append({"wall_id": key, "scope_id": scope_id, "project_id": deletion["project_id"],
                         "actor": deletion["deleted_by"], "authority": deletion["cause"].split(":", 1)[0],
                         "audit_id": _audit_id(deletion["cause"]), "registered": False})
    return receipts
