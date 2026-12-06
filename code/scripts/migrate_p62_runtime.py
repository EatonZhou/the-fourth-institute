"""Migrate runtime ownership while Society and its business-task workers are stopped.

Run with the integrated code and the instance's normal database environment.
Default mode inventories candidates. --apply commits one complete phase.
"""
import argparse
from collections import Counter
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from management_common.state.registry import Notification, install_notifications, trigger_names
from management_portal.execution import transaction_facts as facts
from management_portal.society_service import background_tasks as tasks, followup_tasks
from management_portal.society_service.family import maintenance_store as duties
from management_portal.society_service.lineage import snapshot_cache
from management_portal.society_service.resident import execution_storage, execution_work, input_recovery, recovery_tasks
from management_portal.society_service.state_store import get_lineage_data_store

def require(condition, description):
    if not condition:
        raise ValueError(description)


def column(c, table, name):
    return c.execute("""SELECT 1 FROM information_schema.columns
        WHERE table_schema=current_schema() AND table_name=%s AND column_name=%s""",
                     (table, name)).fetchone() is not None


def prior_delivery(c, notice_id):
    """The original notice ID was also the HATG idempotency key."""
    if c.execute("SELECT 1 FROM conversation_input_states WHERE message_id=%s LIMIT 1",
                 (notice_id,)).fetchone():
        return "committed"
    rows = c.execute("""SELECT status,error_json FROM instruction_executions
        WHERE instruction='DeliverMessage' AND request_key=%s""", (notice_id,)).fetchall()
    if any(row["status"] == "committed" for row in rows):
        return "committed"
    if any(row["status"] != "failed" or (row["error_json"] or {}).get("commit_state") != "not_committed"
           for row in rows):
        return "unknown"
    return "not_committed" if rows else "unattempted"


def schema(c, apply, report):
    db = get_lineage_data_store().database
    if column(c, "resident_sessions", "work_recovery_json"):
        for row in c.execute("""SELECT resident_id,work_recovery_json AS entries
                FROM resident_sessions WHERE work_recovery_json IS NOT NULL""" + (' FOR UPDATE' if apply else "")).fetchall():
            for mid, entry in row["entries"].items():
                require(isinstance(entry, dict), "Invalid original recovery entry " + mid)
                report["recovery_entries"] += 1
                if apply:
                    task_id = recovery_tasks.ensure(c, row["resident_id"], mid)
                    before = tasks.store.read_task(c, tasks.RECOVERY, task_id)["progress"]
                    require(all(k not in before or before[k] == v for k, v in entry.items()),
                            "Conflicting recovery progress " + mid)
                    tasks.store.record(c, tasks.RECOVERY, task_id, merge={"progress": entry})
                    after = tasks.store.read_task(c, tasks.RECOVERY, task_id)["progress"]
                    require(all(after.get(k) == v for k, v in entry.items()), "Recovery copy failed " + mid)
        if apply:
            for trigger in trigger_names(Notification("society.resident_sessions", "resident", "resident_id")):
                c.execute(f'DROP TRIGGER IF EXISTS "{trigger}" ON resident_sessions')
            c.execute("ALTER TABLE resident_sessions DROP COLUMN work_recovery_json")
    if column(c, "family_low_quota_notices", "delivered"):
        for row in c.execute("""SELECT n.*,m.role,r.intake_open,r.execution_settings_json AS settings
            FROM family_low_quota_notices n JOIN family_residents m USING(family_id,resident_id)
            JOIN residents r USING(resident_id) WHERE NOT n.delivered""" + (' FOR UPDATE OF n' if apply else "")).fetchall():
            report["pending_notices"] += 1
            observed = prior_delivery(c, row["notice_id"])
            report["notice_" + observed] += 1
            if observed == "committed":
                continue
            if apply:
                require(observed != "unknown", "Resolve original DeliverMessage receipt (Plan I.17) " + row["notice_id"])
            steward_closed = row["role"] == "steward" and row["intake_open"] is False
            if apply and not (steward_closed and (row["settings"] or {}).get("auto_switch_on_quota")):
                payload = {key: row[key] for key in ("family_id", "resident_id", "account_id", "brief")}
                tasks.store.enqueue(c, kind=tasks.LOW_QUOTA, task_id=row["notice_id"], subject=row["resident_id"],
                                    payload={**payload, "contact": steward_closed,
                                             **({"delivery_key": row["notice_id"] + ":p62"} if observed == "not_committed" else {})})
                require(tasks.store.read_task(c, tasks.LOW_QUOTA, row["notice_id"]), "Missing notice task")
        if apply:
            c.execute("ALTER TABLE family_low_quota_notices DROP COLUMN delivered")
    if apply:
        from management_portal.society_service.watch_state import SOCIETY_STATE
        snapshot_cache.install(c, db.schema)
        install_notifications(c, (SOCIETY_STATE,))
        require(not column(c, "resident_sessions", "work_recovery_json")
                and not column(c, "family_low_quota_notices", "delivered"), "Old columns remain")


def preparations(c, apply, report):
    store = get_lineage_data_store()
    rows = c.execute(f"""SELECT w.resident_id,w.execution_id,w.input_message_id
        FROM resident_execution_work w JOIN residents r USING(resident_id)
        JOIN {facts.execution_facts()} e ON e.execution_id=w.execution_id AND e.agent_id=w.resident_id
        JOIN conversation_input_states s ON (s.resident_id,s.message_id)=(w.resident_id,w.input_message_id)
        WHERE e.status='preparing' AND s.state='queued'
        AND (r.intake_open IS FALSE OR w.progress_json->>'mailbox_held'='true')
        AND NOT w.progress_json ?| ARRAY['intake_admitted_at','submitted_at','stop_requested_at','outcome']
        AND NOT EXISTS(SELECT FROM {facts.resident_request_table()} q WHERE q.execution_id=w.execution_id)
       """ + (' FOR UPDATE OF r,w,s' if apply else "")).fetchall()
    for row in rows:
        rid, mid = row["resident_id"], row["input_message_id"]
        work = store.resident_execution_record_with_revision(rid)["state"]
        item = execution_storage.queue_input(work)
        require(item.get("actor") and item.get("input_message", {}).get("message_id") == mid,
                "Missing held preparation envelope " + mid)
        report["held_preparations"] += 1
        if apply:
            item["retry_of_execution_id"] = row["execution_id"]
            store.put_resident_execution_record(rid, {"queue": [item, *work.get("queue", [])]})
            require(store.mailbox_entry(rid, mid)["place"] == "queue", "Lost held input " + mid)
            require(c.execute(f"SELECT status FROM {facts.execution_facts()} e WHERE execution_id=%s",
                              (row["execution_id"],)).fetchone()["status"] == "cancelled", "Reservation still active")


def maintenance_repository():
    # The offline operator already owns the database transaction. Read Agent
    # facts through their local storage owner without installing any RPC port.
    from management_portal.execution.agent_data.data_store import get_agent_data_store
    from management_portal.society_service.resident.conversation_stream import ResidentConversationRepository
    return ResidentConversationRepository(get_lineage_data_store(), get_agent_data_store())


def originals(c, apply, report, incident_residents):
    from management_portal.society_service.family import facade
    from management_portal.society_service.resident import record_domain, conversation_stream
    store = get_lineage_data_store()
    rows = c.execute(f"""SELECT s.resident_id,s.message_id,m.author_id,r.resident_id AS live
        FROM conversation_input_states s LEFT JOIN residents r USING(resident_id)
        LEFT JOIN resident_mailbox m USING(resident_id,message_id)
        WHERE s.resident_id=ANY(%s) AND s.updated_at <= '2026-12-05 15:57:09+00' AND s.state='queued' AND s.group_id IS NULL
          AND (m.place='pending' AND m.group_id='' OR r.resident_id IS NULL)
          AND NOT EXISTS (SELECT FROM {facts.input_facts()} i JOIN {facts.execution_facts()} e USING(execution_id)
                          WHERE i.message_id=s.message_id AND e.agent_id=s.resident_id)
          AND NOT EXISTS (SELECT FROM resident_execution_work w WHERE w.resident_id=s.resident_id
                          AND w.input_message_id=s.message_id)
        ORDER BY s.updated_at,s.message_id""" + (' FOR UPDATE OF s' if apply else ""), (list(incident_residents),)).fetchall()
    for row in rows:
        rid, mid = row["resident_id"], row["message_id"]
        if not row["live"]:
            report["removed_resident_inputs"] += 1
            if apply:
                maintenance_repository().set_input_state(rid, mid, "cancelled", error={"code": "resident_deleted"})
            continue
        record = record_domain.find_resident(rid)
        if facade.is_facade(record):
            key = followup_tasks.task_key("facade", [rid, mid])
            prior = tasks.store.read_task(c, followup_tasks.KIND, key)
            if prior or store.family_relays.links_for({rid: [mid]}):
                continue
            report["facade_arrivals"] += 1
            if apply:
                require(row["author_id"], "Missing original facade actor " + mid)
                followup_tasks.stage(c, "facade", [rid, mid], resident_id=rid, message_id=mid,
                                     actor=row["author_id"], family_id=record["family"]["family_id"])
                require(tasks.store.read_task(c, followup_tasks.KIND, key), "Original facade task missing")
        else:
            report["orphan_inputs"] += 1
            entry = input_recovery._accepted_checkpoint(record, mid)
            work = execution_work.read(record)
            input_recovery._validate_recovery_item(record, entry["item"], work, repository=maintenance_repository())
            if apply:
                queue = [*execution_work.normalized_queue(work), entry["item"]]
                store.put_resident_execution_record(rid, {**work, "queue": queue})
                require(store.mailbox_entry(rid, mid)["place"] == "queue", "Original queue item missing " + mid)
                if record.get("intake_open") is not False and not execution_work.is_active(work):
                    tasks.store.enqueue(c, kind=tasks.RESUME, task_id="restore:" + rid + ":" + mid,
                                        subject=rid, payload={"resident_id": rid})


def recover(c, apply, report):
    slot = tasks.current(c, tasks.NOTICE, ["fbi_2b2d1ecce231"], writing=apply)
    if slot and slot["task_id"].startswith("cutover:"):
        payload = slot["payload"]
        key = [slot["subject"], payload["resident_id"], payload["message_id"], "recovery"]
        if not tasks.current(c, tasks.DUTY, key):
            report["abandoned_slot"] += 1
            if apply:
                duties.release_slot(c, key)
                require(not tasks.current(c, tasks.NOTICE, key[:1]), "Slot still occupied")
    rows = c.execute(f"""SELECT DISTINCT t.payload->'key' AS key FROM {tasks.table()} t
        JOIN conversation_input_states s ON (s.resident_id,s.message_id)=(t.payload->'key'->>1,t.payload->'key'->>2)
        JOIN family_residents m ON m.family_id=t.subject AND m.resident_id=s.resident_id
        WHERE t.kind=%s AND t.task_id LIKE 'cutover:%%' AND t.state='cancelled'
        AND t.payload->'key'->>3='recovery' AND s.state IN ('queued','failed')
        AND NOT EXISTS (SELECT FROM {tasks.table()} newer WHERE newer.kind=t.kind
                        AND newer.payload->'key'=t.payload->'key' AND newer.created_at>t.created_at)""",
                     (tasks.DUTY,)).fetchall()
    for row in rows:
        key = row["key"]
        if not tasks.current(c, tasks.DUTY, key):
            report["cutover_recovery_duties"] += 1
            if apply:
                duties.enqueue(c, *key)
                require(tasks.current(c, tasks.DUTY, key), "Missing recovery duty " + str(key))


def lineage_checkpoint(c, repo, rid, mid):
    """Recover a pruned, plain Lineage input only from the exact accepted call."""
    from management_portal.hatg.contracts import InstructionCall
    from management_portal.hatg.store import fingerprint
    from management_portal.society_service.resident.conversation_records import message_from_storage

    receipts = c.execute("""SELECT caller,fingerprint FROM instruction_executions
        WHERE instruction='DeliverMessage' AND entry='lineage'
        AND scope_kind='caller' AND scope_id=caller AND request_key=%s
        AND ((status='committed' AND references_json->>'resident_id'=%s AND references_json->>'message_id'=%s
        AND references_json->'accepted'='true'::jsonb AND references_json->>'sender_id'=caller)
             OR (status='failed' AND error_json->>'commit_state'='committed'
                 AND error_json#>>'{details,reason}'='lineage.receipt_pending'
                 AND error_json#>'{details,domain_committed}'='true'::jsonb
                 AND error_json#>>'{details,message_id}'=%s))""",
        ("lineage-delivery:" + mid, rid, mid, mid)).fetchall()
    require(len(receipts) == 1, "Original Lineage delivery receipt required " + mid)
    receipt = receipts[0]
    stored = repo.agent_data.chat_message(rid, mid)
    require(stored, "Original Lineage message required " + mid)
    message = message_from_storage(stored)
    parts = message["content_parts"]
    require(message["role"] == "user" and message.get("author_id") == receipt["caller"]
            and len(parts) == 1 and set(parts[0]) == {"type", "text"} and parts[0]["type"] == "text",
            "Original text-only Lineage input required " + mid)
    args = {"resident_id": rid, "activation_policy": "enqueue_and_trigger",
            "message": {k: message[k] for k in ("message_id", "role", "content_parts")}}
    require(fingerprint(InstructionCall("DeliverMessage", args)) == receipt["fingerprint"],
            "Lineage delivery fingerprint mismatch " + mid)
    latest = repo.agent_data.latest_input_execution(rid, mid) or {}
    original = repo.agent_data.execution(latest["execution_id"]) if latest else None
    require(original and original["agent_id"] == rid and original["actor_ref"] == receipt["caller"]
            and original["status"] == "failed" and len(original["inputs"]) == 1
            and original["inputs"][0]["message_id"] == mid and original["inputs"][0]["role"] == "primary",
            "Original failed Lineage execution required " + mid)
    message.pop("activated_at", None)
    text = parts[0]["text"]
    item = execution_work.new_item(message, text, text, message["created_at"])
    item.update(actor=receipt["caller"], activation_policy="enqueue_and_trigger", allow_subagents=False)
    return {"execution_id": latest["execution_id"], "message_id": mid, "item": item, "infos": []}


def legacy_quota(c, apply, report):
    """Restore the original primary inputs in the Plan's incident window."""
    from management_portal.society_service.resident import backend, input_checkpoints, record_domain, held_infos
    from management_portal.society_service.family import facade
    from management_portal.execution.providers.failures import is_usage_limit_failure
    store = get_lineage_data_store()
    rows = c.execute("""SELECT resident_id,message_id,updated_at,error_json FROM conversation_input_states
        WHERE state='failed' AND group_id IS NULL AND updated_at >= '2026-12-05 00:00:00+08'
          AND updated_at <= '2026-12-05 15:57:09+00' ORDER BY updated_at DESC,resident_id,message_id""" + (' FOR UPDATE' if apply else "")).fetchall()
    for row in rows:
        if not is_usage_limit_failure(row["error_json"] or {}):
            continue
        rid, mid = row["resident_id"], row["message_id"]
        record = record_domain.find_resident(rid)
        require(record, "Failure has no registered Resident " + rid)
        checkpoint = next((x for x in input_checkpoints.checkpoints(record) if x["message_id"] == mid), None)
        prior = recovery_tasks.entries(record, mid).get(mid, {})
        if prior.get("disabled"):
            report["manually_disabled_quota_inputs"] += 1
            continue
        require(not prior.get("pending_restart"), "Resolve existing restart receipt before recovery " + mid)
        repo = maintenance_repository()
        if checkpoint is None:
            try:
                checkpoint = lineage_checkpoint(c, repo, rid, mid)
            except ValueError:
                # Neither a checkpoint nor the exact accepted call proves the original
                # input. It stays failed and is listed for manual review.
                report["unproven_quota_inputs"] += 1
                continue
            report["pruned_checkpoint_from_committed_lineage_call"] += 1
        require(checkpoint.get("execution_id") and checkpoint.get("item"), "Incomplete checkpoint " + mid)
        work = execution_work.read(record)
        item = input_checkpoints.queue_item(checkpoint["item"])
        require(item.get("user_message_id") == mid and not facade.is_facade(record),
                "Quota checkpoint has wrong owner " + mid)
        require(not execution_work.input_location(rid, mid, work), "Quota input already located " + mid)
        input_recovery._validate_recovery_item(record, item, work, repository=repo)
        infos = input_recovery._validate_recovery_infos(record, checkpoint, work, repository=repo)
        predecessor = input_recovery._failed_predecessor(repo, rid, mid, checkpoint["execution_id"])
        require(predecessor, "Quota checkpoint has no matching terminal primary " + mid)
        binding = repo.agent_data.provider_binding(backend.execution_binding_id(record)) or {}
        report["quota_originals"] += 1
        if apply:
            old_transition = str(record.get("intake_transition_id") or "")
            if record.get("intake_open") is not False or (old_transition.startswith("quota:")
                    and not old_transition.startswith("quota:rejected:")):
                import secrets
                transition = "quota:rejected:" + secrets.token_hex(16)
                c.execute("UPDATE residents SET intake_open=false,intake_transition_id=%s,updated_at=now() "
                          "WHERE resident_id=%s", (transition, rid))
                record["intake_transition_id"] = transition
                repo.set_state(rid, {**repo.published_state(rid), "intake_state": "closed"})
            item.pop("execution_id", None)
            item["retry_of_execution_id"] = predecessor
            require(all(not part.get("original_source") or Path(str(part.get("source") or "")).is_file()
                        for part in item.get("input_media") or []), "Stage original media before the window: " + mid)
            item["input_media"] = list(item.get("input_media") or [])
            if binding.get("backend_session_id"):
                item.pop("bootstrap_session", None)
            for value in execution_work.input_items(item):
                repo.accept_user_message(rid, value["input_message"])
                repo.reopen_input(rid, value["user_message_id"])
            for info in infos:
                repo.reopen_input(rid, info["message_id"])
            held_infos.restore(record, infos, repository=repo)
            input_checkpoints.forget(record, mid)
            store.put_resident_execution_record(rid, {**work, "queue": [item, *execution_work.normalized_queue(work)]})
            require(store.mailbox_entry(rid, mid)["place"] == "queue", "Original quota input missing " + mid)
            # This task only owns this close. Manual gate changes always win.
            if str(record.get("intake_transition_id")).startswith("quota:rejected:"):
                tasks.store.enqueue(c, kind=tasks.QUOTA_REJECTION, task_id=checkpoint["execution_id"], subject=rid,
                                    payload={"resident_id": rid, "message_id": mid,
                                             "transition": record["intake_transition_id"],
                                             "provider": backend.execution_provider(record),
                                             "route": backend.execution_account_route(record, binding),
                                             "rejected_at": row["updated_at"].isoformat()})


def pending_work(c, apply, report):
    """Seed durable tasks whose original write preceded task admission."""
    rows = c.execute("""SELECT resident_id,session_restart_json->'deferred'->>'request_id' AS request_id
        FROM resident_sessions WHERE session_restart_json ? 'deferred'""").fetchall()
    for row in rows:
        rid, request_id = row["resident_id"], row["request_id"]
        require(request_id, "Missing deferred request ID " + rid)
        task_id = request_id + ":" + rid
        if not tasks.store.read_task(c, tasks.DEFERRED_RESTART, task_id):
            report["deferred_restarts"] += 1
            if apply:
                tasks.store.enqueue(c, kind=tasks.DEFERRED_RESTART, task_id=task_id, subject=rid,
                                    payload={"resident_id": rid, "request_id": request_id})
    rows = c.execute("""SELECT s.resident_id,s.message_id FROM conversation_input_states s
        JOIN resident_mailbox_progress p USING(resident_id)
        WHERE s.state='failed' AND EXISTS (
            SELECT FROM jsonb_array_elements(p.progress_json->'checkpoints') cp
            WHERE cp->>'message_id'=s.message_id)""").fetchall()
    for row in rows:
        key = [row["resident_id"], row["message_id"]]
        if not c.execute(f"SELECT 1 FROM {tasks.table()} WHERE kind=%s AND subject=%s AND payload->'key'->>1=%s",
                         (tasks.RECOVERY, *key)).fetchone():
            report["failed_tasks"] += 1
            if apply:
                recovery_tasks.ensure(c, *key)


PHASES = {"schema": schema, "preparations": preparations, "originals": originals, "duties": recover,
          "legacy-quota": legacy_quota, "pending-work": pending_work}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=PHASES)
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--resident", action="append", help="Resident ID from the reviewed incident inventory; repeat for each target")
    args = parser.parse_args()
    if (args.phase == "originals") != bool(args.resident):
        parser.error("--resident is required for originals and valid only in that phase")
    report = Counter()
    with get_lineage_data_store().database.transaction() as connection:
        if args.phase == "originals":
            originals(connection, args.apply, report, args.resident)
        else:
            PHASES[args.phase](connection, args.apply, report)
    print(json.dumps({"phase": args.phase, "committed": args.apply, "counts": report}, sort_keys=True))


if __name__ == "__main__":
    main()
