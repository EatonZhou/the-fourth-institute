"""Whitelisted native subscription facts; never infer a price or plan multiplier."""
import json
import time


def tier_sample(tier, *, source, observed_at=None):
    tier = {k: v for k, v in tier.items() if k in ('id', 'name') and isinstance(v, str) and v.strip()}
    return {'status': 'observed' if tier else 'unknown', 'tier': tier, 'source': source,
            'observed_at': time.time() if tier and observed_at is None else observed_at}


def kimi_profile(payload):
    info = payload.get('userInfo') or {} if payload.get('kind') == 'ok' else {}
    level = info.get('userLevel')
    result = tier_sample({'id': str(level) if type(level) is int else '',
                          'name': info.get('userLevelName')}, source='kimi.oauth/userinfo')
    if info.get('region') in ('REGION_CN', 'REGION_OVERSEA'):
        result['region'] = info['region']
    return result


def reset_cards(payload, *, observed_at):
    value = payload.get('rateLimitResetCredits')
    count = value.get('availableCount') if isinstance(value, dict) else None
    if type(count) is not int or count < 0:
        return {'status': 'unknown', 'available_count': None, 'cards': None}
    rows = value.get('credits')
    keys = ('id', 'resetType', 'status', 'grantedAt', 'expiresAt', 'title', 'description')
    return {'status': 'observed', 'source': 'codex.account/rateLimits/read',
            'observed_at': observed_at, 'available_count': count,
            'cards': [{k: v for k, v in row.items() if k in keys and
                       (v is None or type(v) in (str, int, float))}
                      for row in rows if isinstance(row, dict)] if isinstance(rows, list) else None}


def read_profile(account, accounts):
    if account.provider == 'kimi':
        from management_portal.execution.providers.kimi_account_runtime import client_for_route
        # Startup may be collecting all accounts concurrently. Allow the
        # existing server's readiness probe the normal account-read budget.
        return kimi_profile(client_for_route(account.route_id, for_control=True, probe_timeout=15)._request('GET', 'oauth/userinfo'))
    if account.provider == 'codex':
        from management_portal.execution.providers.codex_app_server_client import client_for_socket
        route = accounts.adapters['codex'].registry.get(account.route_id)
        result = client_for_socket(route.socket_path).request('account/read', {'refreshToken': False}, timeout=15)
        plan = (result.get('account') or {}).get('planType')
        return tier_sample({'id': plan, 'name': plan}, source='codex.account/read')
    if account.provider == 'claude':
        from .accounts.login import login_command, login_environment
        from .accounts.observation import login_status
        result = login_status(login_command('claude', status=True),
                              env=login_environment('claude', account.account_id))
        data = json.loads(result.stdout)
        return tier_sample({'id': data.get('planTier'), 'name': data.get('planTier') or data.get('subscriptionType')},
                           source='claude.auth/status')
    if account.provider == 'antigravity':
        from management_portal.execution.providers.antigravity_accounts import read_subscription
        return read_subscription(account.route_id)
    return tier_sample({}, source=account.provider)


def collect_profiles(accounts, *, store=None):
    """The daily runner owns native tier reads; Home only reads persisted facts."""
    import time
    from .accounts.observation_store import AccountObservationStore
    from .accounts.observation import ObservationLifetime
    store = store if store is not None else AccountObservationStore()
    results = []
    for account in accounts.accounts():
        if account.kind != 'subscription_login':
            continue
        if not store.claim(account.provider, account.account_id, now=time.time(), interval=86400, profile=True):
            results.append({'account_id': account.account_id, 'status': 'cached'})
            continue
        try:
            with ObservationLifetime().scope():
                value = read_profile(account, accounts)
                day_start = ((time.time() + 28800) // 86400) * 86400 - 28800
                observed = value.get('observed_at')
                if (value.get('status') != 'observed' or type(observed) not in (int, float)
                        or observed < day_start):
                    raise ValueError('Subscription tier unavailable')
        except Exception as error:
            value = {**(store.state(account.provider, account.account_id).get('profile') or {}),
                     'stale': True, 'error_code': type(error).__name__}
        store.save_profile(account.provider, account.account_id, value)
        results.append({'account_id': account.account_id,
                        'status': 'failed' if value.get('stale') else 'observed',
                        'tier': value.get('tier'), 'error_code': value.get('error_code')})
    return results
