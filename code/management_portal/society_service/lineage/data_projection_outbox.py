"""Transactional admission and read models for Resident resource publications."""

from .. import publication_tasks as tasks
from . import data_residents

_FIELDS = (
    "resident_id",
    "lineage_id",
    "source_resident_id",
    "owned_workspace_id",
    "title",
    "description",
    "project_id",
    "principal_hierarchy",
    "personal_owner_id",
    "backend",
    "created_by",
    "created_at",
    "updated_at",
)


def snapshot(value):
    result = {key: value[key] for key in _FIELDS if key in value}
    result["workspace_bindings"] = [
        {"workspace_id": item["workspace_id"]}
        for item in value.get("workspace_bindings", ())
        if item.get("workspace_id")
    ]
    return result


def current(connection, resident_id, *, active=False):
    where = f" AND state IN {tasks.ACTIVE}" if active else ""
    order = "ASC" if active else "DESC"
    return connection.execute(
        f"SELECT task_id,state,payload,last_error,cancel_requested_at FROM {tasks.table()} WHERE kind=%s AND subject=%s {where} "
        f"ORDER BY created_at {order},task_id {order} LIMIT 1",
        (tasks.PROJECTION, resident_id),
    ).fetchone()


class ResidentProjectionOutbox:
    current = staticmethod(current)

    def __init__(self, database):
        self.database = database

    @staticmethod
    def enqueue(connection, resident_id, value):
        # Revision allocation and queue admission follow the identity writer's
        # lock order even when this call originates in a retry or relocation.
        if connection.execute("SELECT 1 FROM residents WHERE resident_id=%s FOR UPDATE", (resident_id,)).fetchone() is None:
            raise KeyError(resident_id)
        revision = connection.execute("SELECT nextval('resident_execution_revision') AS rev").fetchone()[
            "rev"
        ]
        tasks.stage(
            connection,
            tasks.PROJECTION,
            f"{resident_id}:{revision}",
            {
                "resident_id": resident_id,
                "revision": revision,
                "stream": "projection:" + resident_id,
                "record": snapshot(value),
                **({"agent_data_fork": value["agent_data_fork"]} if value.get("agent_data_fork") else {}),
            },
            resident_id,
            str(value.get("updated_by") or value.get("created_by") or ""),
        )
        return revision

    @staticmethod
    def cancel_for_deletion(connection, resident_id):
        # The caller already holds the identity lock. The leased worker settles
        # cancellation; an older publication cannot be admitted after deletion.
        for row in connection.execute(
            f"SELECT task_id FROM {tasks.table()} WHERE kind=%s AND subject=%s "
            f"AND state IN {tasks.ACTIVE} ORDER BY task_id FOR UPDATE",
            (tasks.PROJECTION, resident_id),
        ).fetchall():
            tasks.store.request_cancel(connection, tasks.PROJECTION, row["task_id"])

    def enqueue_resident_resource_projection(self, resident_id, value):
        return self.database.write(lambda c: self.enqueue(c, resident_id, value))

    def resident_resource_projection_pending(self, resident_id):
        with self.database.read() as connection:
            row = current(connection, resident_id)
            return bool(row and not row["cancel_requested_at"] and row["state"] not in {"succeeded", "cancelled"})

    def ensure_resident_registration_projection(self, resident_id):
        def repair(connection):
            connection.execute(
                "SELECT resident_id FROM residents WHERE resident_id=%s FOR UPDATE", (resident_id,)
            )
            row = connection.execute(
                data_residents.resident_select("WHERE r.resident_id=%s"), (resident_id,)
            ).fetchone()
            if row is None:
                raise KeyError(resident_id)
            record = data_residents.residents_from_rows(connection, [row])[0]
            if record.get("registration_state") == "resource_pending" and not current(
                connection, resident_id, active=True
            ):
                self.enqueue(connection, resident_id, record)

        self.database.write(repair)

    def resident_resource_projection_health(self):
        with self.database.read() as connection:
            row = connection.execute(
                f"SELECT count(*) AS pending_count,coalesce(max(attempts),0) AS max_attempt_count, "
                f"coalesce(max(last_error),'') AS last_error FROM {tasks.table()} "
                f"WHERE kind=%s AND state IN {tasks.ACTIVE}",
                (tasks.PROJECTION,),
            ).fetchone()
            scanner = connection.execute(
                f"SELECT 1 FROM {tasks.store.schema()}.scanner "
                "WHERE owner_service='SocietyService' AND lease_until>now()"
            ).fetchone()
        return {**dict(row), "running": bool(scanner)}
