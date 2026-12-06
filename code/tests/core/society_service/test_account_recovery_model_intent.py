"""Automatic callers freeze the current model/effort in their restart intent.

:module: platform.core
"""
from management_portal.society_service.resident import account_policy, record_domain as records
from tests.support.cross_owner_storage_test_support import owners  # noqa: F401
from tests.support.resident_quota_recovery_switch_test_support import _record, recover, rejected  # noqa: F401
from tests.support.team_workflow_test_support import team  # noqa: F401
from tests.support.account_selection_settings_test_support import LUNA, SOL, catalog


def configure(rid, accounts):
    record = _record(rid)
    record['execution_settings'].update(model=LUNA, reasoning_effort='max')
    records.save_resident_record(record, commit_configuration=True)
    for account in accounts:
        account['selection_catalog'] = catalog([SOL, LUNA], SOL, {LUNA: ['high', 'max'], SOL: ['high']})
    return _record(rid)


def test_quota_switch_freezes_luna_max(rejected):
    f = rejected
    record = configure(f.rid, f.accounts)
    assert recover(f) == 5
    (_, _, payload), _ = f.calls[0]
    assert (payload['model'], payload['reasoning_effort']) == (LUNA, 'max')
    assert payload['idempotency_key'] == 'switch:' + record['intake_transition_id']
    # The restart owner changes the binding; the request itself does not.
    assert _record(f.rid)['backend_route_id'] == 'one'


def test_quota_switch_cannot_overwrite_settings_changed_during_selection(rejected, monkeypatch):
    f = rejected
    configure(f.rid, f.accounts)
    choose = account_policy.migration_target_options

    def concurrent_update(*args, **kwargs):
        options = choose(*args, **kwargs)
        current = _record(f.rid)
        current['execution_settings']['model'] = SOL
        records.save_resident_record(current, commit_configuration=True)
        return options

    monkeypatch.setattr(account_policy, 'migration_target_options', concurrent_update)
    assert recover(f) == 60
    assert not f.calls
    assert _record(f.rid)['execution_settings']['model'] == SOL
