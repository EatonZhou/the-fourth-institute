"""Whitelisted native subscription facts; never infer a price or plan multiplier."""
import time


def tier_sample(tier, *, source, observed_at=None):
    tier = {k: v for k, v in tier.items() if k in ('id', 'name') and isinstance(v, str) and v.strip()}
    return {'status': 'observed' if tier else 'unknown', 'tier': tier, 'source': source,
            'observed_at': time.time() if tier and observed_at is None else observed_at}


def read_profile(account, accounts):
    from .providers.catalog import AGENT_PROVIDERS

    provider = AGENT_PROVIDERS.declaration(account.provider)
    reader = provider.subscription_profile_reader if provider else None
    if reader:
        return reader(account, accounts)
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
