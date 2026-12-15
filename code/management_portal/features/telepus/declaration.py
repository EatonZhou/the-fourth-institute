"""Private external channel bindings, progress and message receipts."""
from datetime import timedelta
from management_common.tasks.kinds import TaskKind
from management_common.state.registry import Notification, Reading, StateDeclaration, Table
from .outbound_tasks import ROOM, TELEGRAM, TELEGRAM_SUPPORT, WEIXIN

from .derived_rows import RULES

STATE = StateDeclaration(
    references=RULES,
    owner="telepus",
    tables=tuple(Table("telepus." + name, purpose, "omit") for name, purpose in (
        ("telegram_contacts","business"), ("weixin_accounts","business"),
        ("chat_state","runtime"), ("weixin_bindings","runtime"), ("meta","runtime"),
        ("inputs","runtime"), ("message_links","business"), ("platform_message_ids","business"),
        ("question_sessions","runtime"), ("processed_updates","runtime"),
        ("attachment_deliveries","runtime"), ("notification_preferences","business"),
        ("notification_deliveries","runtime"))),
    notifications=(
        Notification("telepus.weixin_accounts","telepus",maintained_by="wake_accounts"),
        Notification("telepus.notification_preferences","telepus",maintained_by="wake_preferences"),
        Notification("telepus.chat_state","telepus",maintained_by="wake_routes"),
        Notification("telepus.inputs","telepus",maintained_by="wake_routes"),
    ),
    reads=(Reading("telepus:watch:", "WatchMailbox cursor and snapshot digest"),),
    tasks={
        ROOM: TaskKind("Web", timedelta(hours=1), order_by=("lane",)),
        TELEGRAM: TaskKind("Web", timedelta(days=1), order_by=("chat_id",)),
        TELEGRAM_SUPPORT: TaskKind("Web", timedelta(minutes=15), order_by=("conversation",)),
        WEIXIN: TaskKind("Web", timedelta(days=7), order_by=("chat_id",)),
        "telepus.notification_retry": TaskKind("Web", timedelta(days=1)),
    },
)
