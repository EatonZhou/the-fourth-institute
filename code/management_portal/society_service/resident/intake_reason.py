"""Reason recorded on a closed intake transition."""


def close_reason(transition_id):
    return 'quota_threshold' if str(transition_id or '').startswith('quota:') else 'manual'
