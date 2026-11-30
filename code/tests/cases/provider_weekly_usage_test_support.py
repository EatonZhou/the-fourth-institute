"""Shared test fixtures for provider weekly usage."""

import json


START = '2026-11-01T00:00:00Z'


END = '2026-11-08T00:00:00Z'


AT = '2026-11-02T00:00:00Z'


MS = 1793577600000


def source(tmp_path, fmt, records, name='records', session='session'):
    path = tmp_path / name
    path.write_text(''.join(json.dumps(r) + '\n' for r in records))
    return {'format': fmt, 'path': str(path), 'session_id': session}


def codex_records(fork=False):
    return [{'timestamp': START, 'type': 'session_meta', 'payload': {'id': 's', **({'forked_from_id': 'parent'} if fork else {})}},
            {'timestamp': START, 'type': 'turn_context', 'payload': {'model': 'gpt'}},
            {'timestamp': AT, 'type': 'event_msg', 'payload': {'type': 'token_count',
             'info': {'last_token_usage': {'input_tokens': 10, 'output_tokens': 5}, 'total_token_usage': {'total_tokens': 15}},
             'rate_limits': {'primary': {'window_minutes': 10080, 'resets_at': 1794096000}}}}]
