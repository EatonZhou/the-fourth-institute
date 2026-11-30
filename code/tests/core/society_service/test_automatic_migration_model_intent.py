"""Automatic callers freeze the current model/effort in their restart intent.

:module: platform.core
"""
from management_portal.society_service.resident import record_domain as records
from management_portal.society_service.resident import work_recovery as recovery
from tests.support.resident_mailbox_requeue_test_support import _record
from tests.support.resident_quota_recovery_switch_test_support import exhausted, team, owners  # noqa: F401
from tests.support.account_migration_settings_test_support import LUNA, SOL, catalog


def configure(rid, accounts):
    record=_record(rid)
    record['execution_settings'].update(model=LUNA,reasoning_effort='max')
    records.save_resident_record(record,commit_configuration=True)
    for account in accounts:
        account['selection_catalog']=catalog([SOL,LUNA],SOL,{LUNA:['high','max'],SOL:['high']})
    return _record(rid)


def test_failed_input_recovery_freezes_luna_max(exhausted):
    f=exhausted
    record=configure(f.rid,f.accounts)
    assert recovery.reconcile_failed_work([record]) == 0
    payload, = f.calls
    assert (payload['model'], payload['reasoning_effort']) == (LUNA, 'max')
    assert payload['idempotency_key'] == f'work-recovery:{f.mid}:1'

    record = _record(f.rid)
    assert record['backend_route_id'] == 'one'
    assert recovery.recovery_entry(record, f.mid)['pending_restart'] == payload
    assert recovery.latest_failed_input(record)['message_id'] == f.mid

    # The restart adapter has only accepted the switch. The owner replays the
    # input and counts recovery when the matching completed receipt arrives.
    record['session_restart'] = {'request_id': payload['idempotency_key'], 'status': 'completed'}
    record['backend_route_id'] = payload['target_account']
    recovery.set_recovery_entry(record, f.mid, checked_at=0)
    records.save_resident_record(record, commit_configuration=True)

    assert recovery.reconcile_failed_work([_record(f.rid)]) == 1
    assert f.calls == [payload]
    assert recovery.recovery_entry(_record(f.rid), f.mid)['pending_restart'] is None


def test_recovery_cannot_overwrite_settings_changed_during_selection(exhausted,monkeypatch):
    f=exhausted
    record=configure(f.rid,f.accounts)
    choose=recovery.migration_target_options
    def concurrent_update(*args,**kwargs):
        options=choose(*args,**kwargs)
        current=_record(f.rid)
        current['execution_settings']['model']=SOL
        records.save_resident_record(current,commit_configuration=True)
        return options
    monkeypatch.setattr(recovery,'migration_target_options',concurrent_update)
    assert recovery.reconcile_failed_work([record])==0
    assert not f.calls
    assert _record(f.rid)['execution_settings']['model']==SOL
