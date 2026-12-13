"""Dispatch frozen deletion steps to the service that owns their data."""
from management_common.tasks.kinds import cleanup_kind

import json

from management_common.runtime_configuration import configuration
from management_common.service_rpc import exchange
from management_common.tasks import store
from . import deletions

METHOD = "state.apply_deletion_cleanup"
SERVICE_ACTORS = {
    service: name + "-service" for service, name in deletions.SERVICES.items()
}


def dispatch(job, step, service):
    owner = job["owner_service"]
    actor = SERVICE_ACTORS[owner]
    params = dict(
        cause=job["task_id"], kind=job["kind"], attempt=job["attempts"], step=step
    )
    if owner == service:
        reply = receive(service, actor, **params)
    else:
        target = deletions.SERVICES[service]
        reply = exchange(
            target,
            (configuration().service_socket(target),),
            METHOD,
            params,
            actor=actor,
            timeout=360,
            restart_wait=0,
        )
    if reply != {"cause": job["task_id"], "step": step, "committed": True}:
        raise RuntimeError("Deletion cleanup requires the owner's committed receipt")


def receive(service, caller, *, cause, kind, attempt, step):
    from management_portal.state_cleanup_receipts import owner_receipt

    if configuration().service_mode(deletions.SERVICES[service]) != "local":
        raise PermissionError("Only the receiving service can apply its deletion step")

    if caller not in SERVICE_ACTORS.values():
        raise PermissionError(
            "Deletion cleanup requires its declared owner and authenticated service"
        )
    if type(attempt) is not int or attempt < 1:
        raise PermissionError("Invalid deletion cleanup generation")

    with owner_receipt(service, caller, cause, kind, step) as receipt:
        conn = receipt.connection
        job = store.read_task(conn, kind, cause)
        if (
            not job
            or job["task_id"] != cause
            or job["state"] != "running"
            or job["attempts"] != attempt
            or SERVICE_ACTORS.get(job["owner_service"]) != caller
            or kind != cleanup_kind(job["owner_service"])
            or step not in job["payload"]["steps"]
            or job["payload"]["routes"].get(step) != service
            or not store.owned_attempt(conn, job)
        ):
            raise PermissionError("Deletion cleanup requires its live task generation")
        pending = [
            name
            for name in job["payload"]["steps"]
            if name not in job["progress"].get("completed", ())
        ]
        if step not in job["progress"].get("completed", ()):
            if not pending or pending[0] != step:
                raise PermissionError("Deletion step is out of order")
            object_kind = step.rsplit(":", 1)[1]
            objects = [
                obj
                for obj in job["payload"]["objects"]
                if object_kind in ("*", obj["kind"])
            ]
            if not objects:
                raise PermissionError("Deletion step has no matching objects")
            # Resolve targets from the committed task. A caller cannot supply replacement IDs.
            identities = json.dumps(
                [
                    {"kind": obj["kind"], "resource_id": obj["resource_id"]}
                    for obj in objects
                ]
            )
            missing = conn.execute(
                f"""SELECT 1 FROM jsonb_to_recordset(%s::jsonb)
                AS o(kind text,resource_id text) WHERE NOT EXISTS (
                  SELECT 1 FROM {deletions.table()} d WHERE (d.kind,d.resource_id)=(o.kind,o.resource_id)
                  AND d.cause=%s) LIMIT 1""",
                (identities, cause),
            ).fetchone()
            if missing:
                raise PermissionError(
                    "Deletion marker does not match the frozen operation"
                )
            if not receipt.replay():
                route = deletions.cleanup_routes().get(step)
                if route is None or route.service != service:
                    raise RuntimeError(
                        "Frozen deletion step is not installed at its owner: " + step
                    )
                # Reservation may have waited for a previous receiver.
                if not store.owned_attempt(conn, job):
                    raise PermissionError(
                        "Deletion cleanup lease expired before the step"
                    )
                from management_common.tasks.attempts import attempt_scope

                with attempt_scope(job):
                    route.handler(objects, cause)
                if not store.owned_attempt(conn, job):
                    raise RuntimeError(
                        "Deletion cleanup lease expired during execution"
                    )
                receipt.commit()
    return {"cause": cause, "step": step, "committed": True}


def run_cleanup(cause, payload):
    job = store.current_attempt()
    if not job or job["task_id"] != cause or job["kind"] != cleanup_kind(job["owner_service"]):
        raise RuntimeError("Cleanup requires the owning leased attempt")
    for name in job["payload"]["steps"]:
        with store.database().transaction() as conn:
            current = store.owned_attempt(conn, job)
            if not current:
                raise RuntimeError("Lost deletion cleanup lease")
            if name in current["progress"].get("completed", ()):
                continue
        dispatch(job, name, current["payload"]["routes"][name])
        with store.database().transaction() as conn:
            current = store.owned_attempt(conn, job)
            if not current:
                raise RuntimeError("Lost deletion cleanup lease")
            progress = current["progress"]
            completed = progress.get("completed", [])
            if name not in completed and not store.update_progress(
                conn, job, {**progress, "completed": [*completed, name]}, force=True
            ):
                raise RuntimeError("Lost deletion cleanup lease")


def _expired_cleanup(key, payload, reason):
    """The scanner records the terminal deadline on the cleanup task."""
    return None


def register_handlers(service, register):

    register(
        cleanup_kind(service),
        run_cleanup,
        _expired_cleanup,
    )
