"""Quota controls for the actual owners of a facade's unfinished requests.

Only durable relays, admission reviews and accepted role tasks identify owners.
Reading never chooses a member, captures routing preferences or starts work.
"""
from . import facade as family_facade, role_intake, task_receipts as family_task_receipts; from ..resident import access as resident_access, conversation_stream as resident_conversation_stream, execution_gate as resident_execution_gate, mailbox as resident_mailbox, record_domain as resident_record_domain, catalog as resident_catalog


def _unfinished(state):
    if state.get("state") in {"queued", "running"}:
        return True
    if state.get("state") == "failed":
        from management_portal.execution.providers.failures import is_usage_limit_failure
        return is_usage_limit_failure(state.get("error") or {})
    return False


def quota_switch(record, actor):
    repository = resident_conversation_stream.get_repository()
    records = {record["resident_id"]: record}
    identities = dict(records)
    facades = {record["resident_id"]}
    candidates = {}
    seen = set()

    def get_record(rid):
        if rid not in records:
            records[rid] = resident_record_domain.find_resident(rid) or {}
        return records[rid]

    def candidate(rid, roots):
        target = get_record(rid)
        if not target or target.get("deleted_at"):
            return
        if rid not in identities:
            identities[rid] = target
            if family_facade.is_facade(target):
                facades.add(rid)
        if rid not in facades:
            candidates.setdefault(rid, set()).update(roots)

    def walk(facade, requests, source_states, depth, links=None):
        if depth >= family_facade.MAX_RELAY_HOPS:
            return
        fid = facade["resident_id"]
        requests = {mid: {root for root in roots if (fid, mid, root) not in seen} for mid, roots in requests.items()}
        requests = {mid: roots for mid, roots in requests.items() if roots}
        seen.update((fid, mid, root) for mid, roots in requests.items() for root in roots)
        if not requests:
            return
        if links is None:
            links = family_facade.relay_links(facade)
        linked, unlinked = {}, {}
        for mid, roots in requests.items():
            source = source_states.get((fid, mid), {})
            if source.get("state") == "cancelled":
                continue
            link = links.get(mid) or {}
            if link.get("resident_id") and link.get("message_id"):
                linked.setdefault((link["resident_id"], link["message_id"]), set()).update(roots)
            elif source.get("state") in {"queued", "failed"}:
                unlinked[mid] = roots
        # Completed independent inputs cannot follow a Mailbox group. Their
        # delivery outcomes suffice; only unfinished candidates need the
        # richer grouping/work/reply projection. Nested facades are still
        # followed below even when their routing receipt is completed.
        outcomes = repository.input_statuses_by_id(list(linked)) if linked else {}
        missing = {rid for rid, _ in linked if rid not in identities}
        if missing:
            found = {item['resident_id']: item for item in
                     resident_catalog.get_catalog().get_identity_records(missing)}
            facades.update(family_facade.facade_ids(found))
            identities.update({rid: found.get(rid, {}) for rid in missing})
        pending = [key for key, state in outcomes.items() if key[0] not in facades and _unfinished(state)]
        work = resident_mailbox.InputProjection(pending, repository).states() if pending else {}
        nested = {}
        for (rid, mid), roots in linked.items():
            if rid in facades:
                nested.setdefault(rid, {}).setdefault(mid, set()).update(roots)
            elif _unfinished(work.get((rid, mid), {})):
                candidate(rid, roots)
        # A role is relevant only through its accepted task for this request.
        tasks = family_task_receipts.task_targets(facade["lineage_id"], fid, list(unlinked))
        task_states = resident_mailbox.InputProjection(
            [(task['target'], task['message_id']) for task in tasks], repository).states() if tasks else {}
        for task in tasks:
            if _unfinished(task_states.get((task['target'], task['message_id']), {})):
                candidate(task['target'], unlinked[task['facts']['message_id']])
        for rid, messages in nested.items():
            walk(identities[rid], messages, outcomes, depth + 1)

    fid = record['resident_id']
    links = family_facade.relay_links(record)
    # A linked source only vetoes routing if cancelled. Read those exceptions
    # with the existing state index instead of probing every historical relay.
    wanted = ("queued", "failed", "cancelled") if links else ("queued", "failed")
    inputs = repository.input_statuses(fid, states=wanted)
    sources = {(fid, item['message_id']): item for item in inputs}
    ids = set(links) | {item['message_id'] for item in inputs if item['state'] != 'cancelled'}
    walk(record, {mid: {mid} for mid in ids}, sources, 0, links)
    visible = {rid: records[rid] for rid in candidates
               if resident_access.resident_visible_to_actor(records[rid], actor)}
    snapshots = resident_execution_gate.project_states({
        rid: {"state": {"intake_state": resident_record_domain.resident_intake_state(target)}}
        for rid, target in visible.items()
    }, resident_records=visible)
    targets = []
    for rid, target in visible.items():
        gate = snapshots[rid]['state']['execution_gate']
        value = role_intake.quota_switch_state(target, execution_gate=gate)
        if (gate.get('reason') not in role_intake.QUOTA_REASONS or gate.get('state') != 'closed') and value['state'] not in {
                'manual_required', 'switching', 'retry_pending'}:
            continue
        role = (target.get('family') or {}).get('role') or 'member'
        targets.append({**value, "target_resident_id": rid,
                        "target_title": target.get('title') or rid, "target_role": role,
                        "target_role_label": {"router": "Router", "steward": "Steward", "member": "成员"}.get(role, role),
                        "can_manage": resident_access.resident_allows(target, actor, actions=('RestartSession',)).get('RestartSession') is True,
                        "request_message_ids": sorted(candidates[rid])})
    return {"targets": sorted(targets, key=lambda item: item['target_resident_id'])}
