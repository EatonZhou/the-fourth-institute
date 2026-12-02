import time


def tier_sample(tier, *, source, observed_at=None):
    tier = {k: v for k, v in tier.items() if k in ('id', 'name') and isinstance(v, str) and v.strip()}
    return {'status': 'observed' if tier else 'unknown', 'tier': tier, 'source': source,
            'observed_at': time.time() if tier and observed_at is None else observed_at}
