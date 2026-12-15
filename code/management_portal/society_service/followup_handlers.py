"""Post-commit business actions shared by foreground and leased delivery."""
from management_common.tasks import runtime as task_runtime

from . import invariant_locks, publication_tasks as tasks
from .followup_tasks import KIND, _notice_task, settle_attachment
from .state_store import get_lineage_data_store


def _apply(key, operation, facts):
    from .lineage import aggregate
    from .resident import record_domain
    if operation == "branch_attachment":
        # The creator owns the same edge lease through graph attachment.
        lid, rid = facts["lineage_id"], facts["resident_id"]
        with invariant_locks.resident_lifecycle_lock(f"fork-attach:{lid}:{facts['edge_id']}") as owned:
            if not owned:
                return 5
            db = get_lineage_data_store().database
            with db.transaction() as c:
                if not c.execute(f"SELECT 1 FROM {tasks.table()} WHERE kind=%s AND task_id=%s "
                                 "AND NOT (result_ref ? 'settled') AND state='running' FOR UPDATE",
                                 (KIND, key)).fetchone():
                    return
                record_domain.lifecycle_operations().enqueue_cleanup(rid, [{
                    "kind": "discard_unattached_branch", "lineage_id": lid, "resident_id": rid, "actor": facts["actor"],
                    "edge_id": facts["edge_id"], "source": facts["source"],
                }])
                settle_attachment(c, rid)
    elif operation == "workflow":
        from . import system_workflow_switches
        system_workflow_switches.sync_lineage(facts["lineage_id"], known_keys=tuple(facts["known_keys"]))
    elif operation == "membership":
        lid = facts["lineage_id"]
        with aggregate.lineage_scope(lid):
            try:
                current = aggregate.read_lineage_state(lid)
            except KeyError:
                return
            added = set(facts["residents"])
            nodes = [node for node in current.get("nodes", []) if node["id"] in added]
            record_domain.sync_lineage_member_credentials({**current, "nodes": nodes})
    elif operation == "retitle":
        from .family.steward_notifications import announce_member_retitle
        announce_member_retitle(**facts, message_id="msg_" + key[:32])
    elif operation == "joined":
        from .family import facade, storage
        with get_lineage_data_store().database.read() as c:
            roles = storage.roles_of(c, facts["family_id"])
        if (facts["facade"] in roles["facade"] and facts["steward"] in roles["steward"]
                and set(facts["members"]).issubset(set().union(*roles.values()))):
            facade.tell_steward(facts["facade"], facts["steward"], facts["actor"], facts["content"],
                                task_trigger="organization", message_id="msg_" + key[:32])
    elif operation == "moved":
        from .templates.familize import member_moved_out
        from .family import storage
        with get_lineage_data_store().database.read() as c:
            roles = storage.roles_of(c, facts["block"]["id"])
        if all(facts["block"]["family"][role] in roles[role] for role in ("facade", "steward")):
            member_moved_out(**facts, message_id="msg_" + key[:32])
    elif operation == "facade":
        from .family import direct_delivery
        return direct_delivery.reconcile(**facts)
    elif operation == "relay":
        from .family.relay_protocol import _complete_relay
        from .resident.conversation_stream import get_repository
        repo = get_repository()
        member = (facts["member_id"], facts["member_message_id"])
        source = tuple(facts["source"])
        from .family.relay_marks import relay_mark
        if repo.message_business_ref(*member) == relay_mark(*source):
            _complete_relay(source, *member)
    else:
        raise ValueError("Unknown Society follow-up operation")


def run(task_id, payload):
    with invariant_locks.resident_lifecycle_lock("society-followup-" + task_id) as owned:
        if not owned:
            return 1
        op, facts = payload["operation"], payload["facts"]
        notice = op in {"retitle", "moved", "joined"} or (op == "facade" and facts.get("info"))
        token = _notice_task.set(task_id if notice else None)
        try:
            return _apply(task_id, op, facts)
        finally:
            _notice_task.reset(token)


def register():
    task_runtime.register(KIND, run, tasks.expired)
