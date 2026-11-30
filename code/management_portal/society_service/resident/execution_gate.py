"""Project the recorded Resident intake and current account identity."""
from management_portal.execution.accounts.accounts import shared_account_configuration

from ..family import facade as family_facade; from . import backend as resident_backend, catalog as resident_catalog


HINTS = {
    'quota_threshold': '额度达到关闭阈值，接单已关闭，消息将排队等待开启。',
    'manual': 'Agent 已关闭接单，发送的消息将排队等待开启。',
    'account_unavailable': '暂时无法读取此 Resident 的状态。',
}


def project_state_sequence(resident_id, states, *, resident_record):
    """Resolve the route once per intake state, retaining each event's own close reason."""
    gates, projected = {}, []
    for state in states:
        closed = state.get('intake_state') == 'closed'
        if closed not in gates:
            gates[closed] = project_states(
                {resident_id: {'state': state}},
                resident_records={resident_id: resident_record},
            )[resident_id]['state']['execution_gate']
        gate = dict(gates[closed])
        if closed:
            recorded = state.get('intake_transition_id')
            gate['reason'] = (close_reason(recorded) if recorded
                              else (state.get('execution_gate') or {}).get('reason', ''))
        projected.append({**state, 'execution_gate': gate})
    return projected


def close_reason(transition_id):
    return 'quota_threshold' if str(transition_id or '').startswith('quota:') else 'manual'


def project_states(snapshots, *, resident_records=None):
    if not snapshots:
        return snapshots
    records = resident_records
    if records is None:
        records = {r['resident_id']: r for r in resident_catalog.get_catalog().get_many(list(snapshots))}
    gates, targets = {}, {}
    for rid, snapshot in snapshots.items():
        if snapshot['state'].get('intake_state') == 'closed':
            transition_id = (records.get(rid) or {}).get('intake_transition_id')
            gates[rid] = {'state': 'closed', 'reason': close_reason(transition_id)}
        if not records.get(rid):
            # The identity can disappear between the state and catalog reads.
            # Never substitute the installation's default account for it.
            gates.setdefault(rid, {'state': 'unknown', 'reason': 'account_unavailable'})
        elif family_facade.is_facade(records[rid]):
            # A facade never submits model execution. Its retained backend is
            # not an admission gate; Family role health is projected separately.
            gates.setdefault(rid, {'state': 'open', 'reason': ''})
        else:
            targets[rid] = records.get(rid, {})
    requests = {}
    if targets:
        routes = resident_backend.session_routes_for_bindings('resident:' + rid for rid in targets)
        with shared_account_configuration():
            for rid, record in targets.items():
                binding = 'resident:' + rid
                try:
                    account = resident_backend.account_id(record, binding=routes.get(binding, {}))
                except (ValueError, KeyError):
                    gates.setdefault(rid, {'state': 'open', 'reason': ''})
                    continue
                if rid in gates:
                    # Waiting for a session switch closes intake while the
                    # current binding still runs. Its account remains visible;
                    # the pending target is not the executing account.
                    gates[rid]['account_id'] = account
                    continue
                requests[binding] = account
        for binding, account in requests.items():
            gates[binding.removeprefix('resident:')] = {'state': 'open', 'reason': '', 'account_id': account}
    return {rid: {**snapshot, 'state': {**snapshot['state'], 'execution_gate': gates[rid]}}
            for rid, snapshot in snapshots.items()}
