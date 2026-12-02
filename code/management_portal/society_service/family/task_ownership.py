"""Resolve a generated task to its Family role and duty."""


def task_owner(key):
    if key in {'facade_inbox', 'watch_facade', 'route_relay', 'relay'}:
        return 'router', 'route'
    if key in {'member_done', 'summary_check', 'check_summary'} or key.startswith('watch_member_done:'):
        return 'organization', 'summary_registration'
    if key == 'recovery_timer':
        return 'steward', 'recovery'
    from ..family.roles import owner
    return owner(key)
