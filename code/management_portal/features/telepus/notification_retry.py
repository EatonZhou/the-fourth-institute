"""A failed Mailbox watch resumes through the Web task scanner."""
from .notification_state import KIND as KIND, active as active, defer as defer, reset as reset


def run(task_id, payload):
    from .router_store import RouterStore
    from .notifications import Notifications
    from .portal_client import PortalClient

    notifications = Notifications(RouterStore(), PortalClient(channel="weixin"))
    return notifications.scan(payload["actor"], retry_id=task_id)


def expire(task_id, payload, reason):
    # The subscription resumes at its saved boundary after the scanner closes this retry.
    pass
