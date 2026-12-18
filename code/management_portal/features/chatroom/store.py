"""Chatroom identity, membership, viewer state and pending deliveries."""
from management_common.tasks import store as task_store
from management_common.portal.database import portal_database_url
from management_common.state import changes
from management_common.runtime_configuration import configuration
from contextlib import nullcontext
from datetime import datetime, timedelta
from functools import lru_cache
from management_common.domain_database import DomainDatabase
from management_common.state import reads as conversation_receipt_store
from psycopg.types.json import Jsonb
from management_common.database.time import instant, iso_time

SCHEMA = "tfi.chatroom"
INBOX_KEY_PREFIX = "chatroom:"
OPEN_DELIVERY_STATES = frozenset({"queued", "delivered"})

FIELDS=('title','created_by','created_at','updated_at','last_ordinal','last_message','called_residents')
DDL="""
CREATE TABLE IF NOT EXISTS rooms (chatroom_id TEXT PRIMARY KEY,title TEXT,created_by TEXT,created_at TIMESTAMPTZ,updated_at TIMESTAMPTZ,last_ordinal BIGINT,last_message JSONB,called_residents TEXT[] NOT NULL DEFAULT '{}');
CREATE TABLE IF NOT EXISTS members (chatroom_id TEXT NOT NULL REFERENCES rooms(chatroom_id) ON DELETE CASCADE,actor TEXT NOT NULL,PRIMARY KEY(chatroom_id,actor));
CREATE INDEX IF NOT EXISTS room_member_identity_idx ON members(lower(actor),chatroom_id);
CREATE TABLE IF NOT EXISTS deliveries (chatroom_id TEXT NOT NULL REFERENCES rooms(chatroom_id) ON DELETE CASCADE,id TEXT NOT NULL,delivery_json JSONB NOT NULL,PRIMARY KEY(chatroom_id,id));
CREATE TABLE IF NOT EXISTS message_reactions (chatroom_id TEXT NOT NULL REFERENCES rooms(chatroom_id) ON DELETE CASCADE,message_id TEXT NOT NULL,emoji TEXT NOT NULL,actor TEXT NOT NULL,PRIMARY KEY(chatroom_id,message_id,emoji,actor));
"""


@lru_cache(maxsize=8)
def _database(dsn,namespace):
    return DomainDatabase('chatrooms','rooms',DDL)


def database():
    return _database(portal_database_url(),configuration().database_namespace)


def install():
    """Install current owner tables explicitly before serving requests."""
    store = database()
    with store.database.install_schema() as connection:
        connection.executescript(DDL)
        changes.install(connection)
        from .declaration import STATE
        changes.install_sources(connection, STATE, "chatrooms", store.database.schema)


def permission_rooms(*, read_only):
    """Current room authors/members; no messages, receipt reads or bootstrap."""
    db = database().database
    with (db.readonly_snapshot() if read_only else db.snapshot()) as c:
        rooms = {row['chatroom_id']: {**dict(row), 'members': []}
                 for row in c.execute('SELECT chatroom_id,created_by FROM rooms ORDER BY chatroom_id')}
        for row in c.execute('SELECT chatroom_id,actor FROM members ORDER BY chatroom_id,actor'):
            rooms[row['chatroom_id']]['members'].append(row['actor'])
    return list(rooms.values())


def reactions(chatroom_id, message_ids):
    if not message_ids:
        return {}
    result = {}
    with database().read() as c:
        rows = c.execute("SELECT message_id,emoji,actor FROM message_reactions WHERE chatroom_id=%s AND message_id=ANY(%s) ORDER BY emoji,actor", (chatroom_id, list(message_ids))).fetchall()
    for row in rows:
        result.setdefault(row['message_id'], {}).setdefault(row['emoji'], []).append(row['actor'])
    return result


def set_reaction(chatroom_id, message_id, emoji, actor, active):
    with database().transaction('room:' + chatroom_id) as c:
        if active:
            row = c.execute("INSERT INTO message_reactions VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING actor", (chatroom_id, message_id, emoji, actor)).fetchone()
        else:
            row = c.execute("DELETE FROM message_reactions WHERE chatroom_id=%s AND message_id=%s AND emoji=%s AND actor=%s RETURNING actor", (chatroom_id, message_id, emoji, actor)).fetchone()
        return row is not None


def clear_reactions(chatroom_id, message_id):
    with database().transaction('room:' + chatroom_id) as c:
        c.execute("DELETE FROM message_reactions WHERE chatroom_id=%s AND message_id=%s", (chatroom_id, message_id))


def message_changes(chatroom_id, after=None):
    with database().read() as c:
        page = changes.page(c, "chatroom", chatroom_id, after=int(after) if after is not None else None)
    return [key for key, _, _ in page.items], str(page.cursor), after is not None and page.reset


def _save_relations(connection, chatroom_id, previous, room):
    before, after = set(previous.get("members", [])), set(room.get("members", []))
    if removed := before - after:
        connection.execute("DELETE FROM members WHERE chatroom_id=%s AND actor=ANY(%s)", (chatroom_id, sorted(removed)))
    if added := after - before:
        connection.execute("INSERT INTO members(chatroom_id,actor) SELECT %s,unnest(%s::text[]) ON CONFLICT DO NOTHING",
                           (chatroom_id, sorted(added)))

    before = {item['id']: item for item in previous.get('deliveries', [])}
    after = {item['id']: item for item in room.get('deliveries', [])}
    if removed := before.keys() - after.keys():
        connection.execute('DELETE FROM deliveries WHERE chatroom_id=%s AND id=ANY(%s)',
                           (chatroom_id, sorted(removed)))
    changed = [item for identity, item in after.items() if before.get(identity) != item]
    if changed:
        connection.execute(
            "INSERT INTO deliveries(chatroom_id,id,delivery_json) "
            "SELECT %s, item->>'id', item - 'id' FROM jsonb_array_elements(%s) AS records(item) "
            "ON CONFLICT(chatroom_id,id) DO UPDATE SET delivery_json=excluded.delivery_json",
            (chatroom_id, Jsonb(changed)),
        )

        for delivery_id in after.keys() - before.keys():
            delivery = after[delivery_id]
            if delivery.get('status') in OPEN_DELIVERY_STATES:
                enqueue_delivery(connection, chatroom_id, delivery_id, delivery['created_at'],
                                 actor=delivery.get('delivered_by') or '')


DELIVERY_TASK = 'chatroom.delivery'


def enqueue_delivery(connection, chatroom_id, delivery_id, created_at, *, actor=""):
    task_store.enqueue(connection, kind=DELIVERY_TASK, task_id=delivery_id,
                           subject=chatroom_id, actor=actor, payload={'chatroom_id': chatroom_id},
                           deadline_at=datetime.fromisoformat(created_at) + timedelta(days=7))


def pin_trigger(chatroom_id, message_id, segment_id):
    """Pin only legacy intents for this message, inside its edit transaction."""
    with database().transaction() as c:
        c.execute("""UPDATE deliveries SET delivery_json=delivery_json || %s
                     WHERE chatroom_id=%s AND delivery_json->>'trigger_message_id'=%s
                       AND NOT (delivery_json ? 'trigger_segment_id')""",
                  (Jsonb({"trigger_segment_id": segment_id}), chatroom_id, message_id))


def reserve_deliveries(chatroom_id, candidates, history_limit):
    """Under the room lock, deduplicate retries and make space for new open calls.

    Only a post can add intents. Read the ordered identities and states, not
    prior trigger versions or delivery payloads. Never evict an open call.
    """
    with database().transaction() as c:
        rows = c.execute("""SELECT id,delivery_json->>'status' AS status FROM deliveries
                            WHERE chatroom_id=%s ORDER BY delivery_json->>'created_at',id""",
                         (chatroom_id,))
        existing = {row["id"]: row["status"] for row in rows}
        fresh = {key: resident for key, resident in candidates.items() if key not in existing}
        overflow = len(existing) + len(fresh) - history_limit
        if overflow > 0:
            closed = [key for key, status in existing.items() if status not in OPEN_DELIVERY_STATES]
            if closed:
                c.execute("DELETE FROM deliveries WHERE chatroom_id=%s AND id=ANY(%s)",
                          (chatroom_id, closed[:overflow]))
        return fresh


def _viewer_states(room):
    """Each member's (read position, muted, unread mentions) as the room holds them."""
    reads, muted, mentions = (room.get(k, {}) for k in ('read_through', 'muted_by', 'user_mentions'))
    return {member.casefold(): (int(reads.get(member.casefold()) or 0), bool(muted.get(member.casefold())),
                                list(mentions.get(member.casefold()) or []))
            for member in room.get('members', [])}


def _inbox_key(chatroom_id):
    return INBOX_KEY_PREFIX + chatroom_id


def _hydrate(c, rows, *, viewer=None, delivery_ids=None, open_only=False):
    rooms = {}
    for row in rows:
        record = dict(row)
        for key in ('created_at', 'updated_at'):
            record[key] = iso_time(record[key])
        rooms[record['chatroom_id']] = {
            **record, 'schema': SCHEMA, 'members': [],
            'deliveries': [], 'read_through': {}, 'muted_by': {}, 'user_mentions': {}, 'read_revisions': {},
        }
    if not rooms:
        return rooms
    ids = list(rooms)
    for row in c.execute("SELECT chatroom_id,actor FROM members WHERE chatroom_id=ANY(%s) ORDER BY actor", (ids,)):
        rooms[row['chatroom_id']]['members'].append(row['actor'])
    # Members' read state lives in their Mailbox rows.
    keys = {_inbox_key(chatroom_id): chatroom_id for chatroom_id in ids}
    for row in conversation_receipt_store.viewer_positions(c, list(keys), viewer):
        room = rooms[keys[row['conversation_key']]]
        room['read_revisions'][row['actor']] = int(row['revision'])
        room['read_through'][row['actor']] = int(row['read_position'])
        room['muted_by'][row['actor']] = bool(row['muted'])
        room['user_mentions'][row['actor']] = list(row['mentions'] or [])
    if open_only:
        delivery_where = " AND delivery_json->>'status'=ANY(%s)"
        delivery_params = (ids, sorted(OPEN_DELIVERY_STATES))
    elif delivery_ids is None:
        delivery_where, delivery_params = "", (ids,)
    elif delivery_ids:
        delivery_where, delivery_params = " AND id=ANY(%s)", (ids, list(delivery_ids))
    else:
        return rooms
    for row in c.execute("SELECT * FROM deliveries WHERE chatroom_id=ANY(%s)" + delivery_where
                         + " ORDER BY delivery_json->>'created_at',id", delivery_params):
        rooms[row['chatroom_id']]['deliveries'].append({'id': row['id'], **row['delivery_json']})
    return rooms


class ChatroomState:
    def transaction(self, chatroom_id):
        return database().transaction('room:' + chatroom_id)

    def metadata(self, chatroom_id):
        """Room identity and audience without message previews, receipts or intents."""
        with database().read() as c:
            row = c.execute("""SELECT chatroom_id,title,created_by,created_at,updated_at,
                               ARRAY(SELECT actor FROM members m WHERE m.chatroom_id=r.chatroom_id
                                     ORDER BY actor) AS members
                               FROM rooms r WHERE chatroom_id=%s""", (chatroom_id,)).fetchone()
        if row is None:
            return None
        return {**row, "created_at": iso_time(row["created_at"]), "updated_at": iso_time(row["updated_at"])}

    def delivery(self, chatroom_id, delivery_id):
        with database().read() as c:
            row = c.execute("SELECT delivery_json FROM deliveries WHERE chatroom_id=%s AND id=%s",
                            (chatroom_id, delivery_id)).fetchone()
        return {"id": delivery_id, **row["delivery_json"]} if row else None

    def delivery_for_input(self, chatroom_id, resident_id, message_id):
        with database().read() as c:
            return c.execute("""SELECT id,delivery_json->>'status' AS status FROM deliveries
                                WHERE chatroom_id=%s AND delivery_json->>'resident_id'=%s
                                  AND delivery_json->>'input_message_id'=%s
                                ORDER BY delivery_json->>'created_at',id LIMIT 1""",
                             (chatroom_id, resident_id, message_id)).fetchone()

    def get(self, chatroom_id, *, viewer=None, delivery_ids=None, open_only=False):
        # Within a writer this reuses the room transaction, otherwise all
        # relations must correspond to the same room generation.
        with database().database.snapshot() as c:
            return _hydrate(c, c.execute('SELECT * FROM rooms WHERE chatroom_id=%s', (chatroom_id,)),
                            viewer=viewer, delivery_ids=delivery_ids, open_only=open_only).get(chatroom_id)

    def list(self, *, actor):
        with database().database.snapshot() as c:
            rows = c.execute(
                'SELECT r.* FROM rooms r JOIN members m USING(chatroom_id) '
                'WHERE lower(m.actor)=%s ORDER BY r.chatroom_id', (actor.casefold(),))
            return list(_hydrate(c, rows, viewer=actor, delivery_ids=()).values())

    def save(self, chatroom_id, room, previous, *, connection=None):
        """Write only changed rows of the locked room; no collection replacement."""
        with (nullcontext(connection) if connection is not None else self.transaction(chatroom_id)) as c:
            if room is None:
                c.execute('DELETE FROM rooms WHERE chatroom_id=%s', (chatroom_id,))
                conversation_receipt_store.forget_conversation(c, _inbox_key(chatroom_id))
                return
            allowed = {'schema', 'chatroom_id', *FIELDS, 'members', 'called_residents',
                       'deliveries', 'read_through', 'muted_by', 'user_mentions', 'read_revisions'}
            if set(room) - allowed or room['chatroom_id'] != chatroom_id:
                raise ValueError('Invalid chatroom storage fields or identity')
            if previous is None or any(previous.get(key) != room.get(key) for key in FIELDS):
                values = [Jsonb(room.get(key)) if key == 'last_message' else
                          instant(room.get(key)) if key in ('created_at', 'updated_at') else (room.get(key) or []) if key == "called_residents" else room.get(key)
                          for key in FIELDS]
                c.execute(
                    f"INSERT INTO rooms(chatroom_id,{','.join(FIELDS)}) VALUES ({','.join(['%s'] * (len(FIELDS)+1))}) "
                    "ON CONFLICT(chatroom_id) DO UPDATE SET " + ','.join(f'{key}=excluded.{key}' for key in FIELDS),
                    (chatroom_id, *values))
            # The newest message raises every member's alert; a member's own
            # message also moves their read position past it.
            viewers_before, viewers_after = _viewer_states(previous or {}), _viewer_states(room)
            newest_changed = int((previous or {}).get('last_ordinal') or 0) != int(room.get('last_ordinal') or 0)
            changed = {actor: state for actor, state in viewers_after.items()
                       if newest_changed or viewers_before.get(actor) != state}
            leaving = viewers_before.keys() - viewers_after.keys()
            if changed or leaving:
                key = _inbox_key(chatroom_id)
                revisions = room.setdefault('read_revisions', {})
                newest = int(room.get('last_ordinal') or 0)
                for actor, (read, muted, mentions) in changed.items():
                    revision = conversation_receipt_store.save_viewer_position(c, actor, key, newest, read, muted, mentions)
                    if revision is not None:
                        revisions[actor] = revision
                conversation_receipt_store.forget_viewers(c, key, leaving)
            _save_relations(c, chatroom_id, previous or {}, room)
