"""Shared test fixtures for provider usage resets."""



def row(hour, remaining, count=1, expiry='2026-11-20T00:00:00Z', reset='2026-11-10T00:00:00Z'):
    at = f'2026-11-01T{hour:02}:00:00Z'
    cards = [{'id': 'card', 'status': 'available', 'expiresAt': expiry}] if count else []
    return {'id': hour, 'provider': 'codex', 'account_id': 'a', 'finished_at': at, 'sample': {
        'status': 'ok', 'rate_limits': [{'id': 'primary', 'quota_group': 'codex',
        'observed_at': at, 'remaining_percent': remaining, 'resets_at': reset, 'window_duration_mins': 10080}],
        'refresh_cards': {'status': 'observed', 'observed_at': at, 'available_count': count, 'cards': cards}}}
