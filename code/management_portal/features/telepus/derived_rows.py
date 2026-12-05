"""Remove obsolete Resident routes without losing the chat's account binding."""
from management_common.state.derived import Reference, cleanup

RULES = (
    *(Reference('telepus.' + table, 'user', 't.portal_actor=d.resource_id')
      for table in ('chat_state', 'attachment_deliveries', 'notification_deliveries',
                    'notification_preferences', 'telegram_contacts', 'weixin_accounts', 'weixin_bindings')),
    Reference('telepus.meta', 'user', "t.key IN ('notification-watch:' || d.resource_id,"
              "'notification-digest:' || d.resource_id)"),
    *(Reference('telepus.' + table, 'resident', 't.resident_id=d.resource_id')
      for table in ('inputs', 'message_links', 'question_sessions')),
    Reference('telepus.notification_deliveries', 'resident', 't.source_resident_id=d.resource_id'),
    Reference('telepus.chat_state', 'resident', 't.exact_resident_id=d.resource_id',
              "mode='assistant', exact_resident_id='', updated_at=now()"),
    Reference('telepus.chat_state', 'resident', 't.watch_resident_id=d.resource_id',
              "watch_resident_id='', watch_cursor=0, waiting_notice='{}', updated_at=now()"),
)


def cleanup_objects(objects, cause):
    cleanup(RULES, objects)
