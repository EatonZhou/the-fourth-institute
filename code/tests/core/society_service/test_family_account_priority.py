"""Family account kinds, priority and quota eligibility.

:module: lineage.hatg
"""
import pytest
from management_portal.society_service.resident.account_policy import fallback_account
from management_portal.society_service.templates.familize import _values


def account(provider, route, kind='subscription_login', remaining=80, api=''):
    return dict(provider=provider, backend_route_id=route, account_id=route, kind=kind,
                selection_catalog=dict(fresh=True, default_model="default", models=["default"]),
                billing_account_id=api, login_state="logged_in", enabled=True, quota_reserve=dict(status='available', fresh=True,
                    remaining=remaining, windows=[dict(window='five_hour', remaining_percent=remaining)]))


def test_cc_subscription_does_not_prefer_cc_api_over_codex():
    source=account('claude','claude_one',remaining=0)
    api=account('claude','deepseek','api_profile',api='deepseek_primary')
    codex=account('codex','codex_one')
    assert fallback_account([source,api,codex], 'claude','claude_one',[])=={}
    assert fallback_account([source,api,codex], 'claude','claude_one',[], priority=[{"kind": "codex:subscription_login", "model": "default"}])==dict(codex, migration_model="default")


def test_priority_same_kind_and_unavailable_accounts():
    source=account('claude','claude_one',remaining=0)
    same=account('claude','claude_two')
    codex=account('codex','codex_one')
    kimi=account('kimi','kimi_one','service')
    order=['kimi:service','codex:subscription_login']
    choices=[source,same,codex,kimi]
    def pick(tried):
        return fallback_account(choices,'claude','claude_one',tried,priority=[{"kind": k, "model": "default"} for k in order])
    assert pick([])==same
    assert pick(['claude_two'])==dict(kimi, migration_model="default")
    kimi['quota_reserve']['windows'][0]['remaining_percent']=0
    assert pick(['claude_two'])==dict(codex, migration_model="default")
    assert pick(['claude_two', 'kimi_one'])==dict(codex, migration_model="default")


def test_family_custom_order_appends_subscriptions_without_new_billing_kinds():
    source = account('codex', 'source', remaining=0)
    claude = account('claude', 'preferred', remaining=0)
    kimi = account('kimi', 'subscription')
    paid = account('claude', 'paid', 'api_profile', api='paid_api')
    service = account('kimi', 'service', 'service')
    accounts = [source, claude, paid, service, kimi]
    priority = ['missing:subscription_login', 'claude:subscription_login']
    def pick():
        return fallback_account(accounts, 'codex', 'source', [], priority=[{"kind": k, "model": "default"} for k in priority])
    assert pick() == {}
    claude['quota_reserve']['remaining'] = claude['quota_reserve']['windows'][0]['remaining_percent'] = 16
    assert pick() == dict(claude, migration_model="default")
    claude['enabled'] = False
    assert priority == ['missing:subscription_login', 'claude:subscription_login']
    kimi['enabled'] = False
    assert pick() == {}  # No implicit API or service authorization.
    priority.append('kimi:service')
    assert pick() == dict(service, migration_model="default")


def test_api_types_share_identity_only_with_the_same_api():
    from management_portal.execution.accounts.migration_types import migration_type
    first = account('claude', 'route_one', 'api_profile', api='deepseek_primary')
    second = account('claude', 'route_two', 'api_profile', api='deepseek_primary')
    other = account('claude', 'route_three', 'api_profile', api='openrouter_primary')
    assert migration_type(first)['id'] == migration_type(second)['id']
    assert migration_type(first)['id'] != migration_type(other)['id']
    assert 'deepseek_primary' in migration_type(first)['label']


def test_different_api_on_same_harness_uses_its_own_model(monkeypatch):
    from types import SimpleNamespace
    from management_portal.society_service.resident import account_policy as policy
    monkeypatch.setitem(policy.AGENT_PROVIDERS, 'claude', SimpleNamespace(catalog=lambda route: {'models':['deepseek-chat'], 'default_model':'deepseek-chat'}))
    source = account('claude', 'subscription')
    target = account('claude', 'deepseek', 'api_profile', api='deepseek_primary')
    target['selection_catalog'] = {'fresh':True, 'models':['deepseek-chat'], 'default_model':'deepseek-chat'}
    assert policy.migration_target_options(target, 'claude', source_settings={'model':'claude-haiku-4-5'})['model'] == 'deepseek-chat'


from tests.support.family_familize_test_support import lineage, charters, resident, graph, ok, future_creation_store


def test_family_updates_expose_no_account_switch_policy(lineage, charters):
    from management_portal.society_service.family.role_intake import auto_migration_priority
    from management_portal.society_service.resident.record_domain import find_resident
    member = resident(lineage, 'Member')
    result = ok('Familize', {'lineage_id': lineage, 'resident_ids': [member]})
    family_id = result['family_id']
    ok('UpdateFamily', {'lineage_id': lineage, 'family_id': family_id, 'goal': 'New goal'})
    family = next(b['family'] for b in graph(lineage)['function_blocks'] if b['id'] == result['function_block_id'])
    assert 'auto_migrate_priority' not in family and 'auto_migrate' not in family
    assert auto_migration_priority(find_resident(member)) == []



def test_configured_adapter_preserves_registration_kind(monkeypatch):
    from types import SimpleNamespace
    from dataclasses import asdict
    from management_portal.execution.accounts.adapters import ConfiguredAccounts
    from management_portal.execution.accounts import registrations as account_registrations
    from management_portal.execution.accounts.migration_types import migration_type
    rows = [dict(account_id='free', route_id='free', kind='service', max_concurrency=1, config={}),
            dict(account_id='paid', route_id='paid', kind='api_profile', max_concurrency=1, config={'api_id': 'openrouter_primary'})]
    monkeypatch.setattr(account_registrations, 'registrations', lambda provider: rows)
    accounts = ConfiguredAccounts(SimpleNamespace(provider='opencode')).accounts()
    assert [a.kind for a in accounts] == ['service', 'api_profile']
    assert [migration_type(asdict(a))['id'] for a in accounts] == ['opencode:service','opencode:api_profile:openrouter_primary']
