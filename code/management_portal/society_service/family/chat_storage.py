"""Personal Family conversation and routing preferences.

``family_chat_preferences`` holds one viewer's Mute and Solo controls;
``family_chat_inputs`` stores non-default policies frozen at admission.
"""
from management_common.actor_identity import canonical_actor_id

COLUMNS = {
    'family_chat_preferences': ('facade_id', 'actor', 'muted_member_ids', 'solo_member_id'),
    'family_chat_inputs': ('facade_id', 'message_id', 'muted_member_ids', 'solo_member_id'),
}


def create_schema(c):
    c.execute("""CREATE TABLE family_chat_preferences (
        facade_id TEXT NOT NULL REFERENCES residents(resident_id) ON DELETE CASCADE,
        actor TEXT NOT NULL, muted_member_ids TEXT[] NOT NULL DEFAULT '{}',
        solo_member_id TEXT NOT NULL DEFAULT '', PRIMARY KEY(facade_id,actor))""")
    c.execute("""CREATE TABLE family_chat_inputs (
        facade_id TEXT NOT NULL REFERENCES residents(resident_id) ON DELETE CASCADE,
        message_id TEXT NOT NULL, muted_member_ids TEXT[] NOT NULL DEFAULT '{}',
        solo_member_id TEXT NOT NULL DEFAULT '', PRIMARY KEY(facade_id,message_id),
        CONSTRAINT family_chat_inputs_nondefault CHECK(cardinality(muted_member_ids)>0 OR solo_member_id<>''))""")


def migrate_mute_columns(connection):
    old = {row['table_name'] for row in connection.execute("""
        SELECT table_name FROM information_schema.columns WHERE table_schema=current_schema()
        AND table_name IN ('family_chat_inputs','family_chat_preferences')
        AND column_name='excluded_member_ids'
    """)}
    if 'family_chat_preferences' in old:
        connection.execute("""UPDATE family_chat_preferences SET muted_member_ids=ARRAY(
            SELECT DISTINCT member FROM unnest(muted_member_ids || excluded_member_ids) member
            ORDER BY member) WHERE cardinality(excluded_member_ids)>0""")
        connection.execute('ALTER TABLE family_chat_preferences DROP COLUMN excluded_member_ids')
    if 'family_chat_inputs' in old:
        connection.execute('ALTER TABLE family_chat_inputs RENAME COLUMN excluded_member_ids TO muted_member_ids')


def read_policy(c, facade_id, actor):
    row = c.execute('SELECT muted_member_ids,solo_member_id FROM family_chat_preferences WHERE facade_id=%s AND actor=%s',
                    (facade_id, canonical_actor_id(actor))).fetchone()
    return {'muted_member_ids': sorted(row['muted_member_ids']),
            'solo_member_id': row['solo_member_id']} if row else {'muted_member_ids': [], 'solo_member_id': ''}


def read_snapshot(c, facade_id, message_id):
    """Read an admitted routing policy without creating a snapshot."""
    row = c.execute('SELECT muted_member_ids,solo_member_id FROM family_chat_inputs WHERE facade_id=%s AND message_id=%s',
                    (facade_id, message_id)).fetchone()
    return {'muted_member_ids': list(row['muted_member_ids']), 'solo_member_id': row['solo_member_id']} if row else {'muted_member_ids': [], 'solo_member_id': ''}


def solo_hop(c, facade_id, target):
    """Walk live business membership upwards from the selected speaker."""
    from .relay_reference import MAX_RELAY_HOPS
    row = c.execute("""
        WITH RECURSIVE path(child, parent, depth) AS (
            SELECT %s::text, %s::text, 0
            UNION ALL
            SELECT path.parent, facade.resident_id, path.depth + 1 FROM path
            JOIN family_residents member ON member.resident_id=path.parent AND member.role='member'
            JOIN families f ON f.family_id=member.family_id
            JOIN family_residents facade ON facade.family_id=f.family_id AND facade.role='facade'
            WHERE path.depth < %s
        ) SELECT child FROM path WHERE parent=%s AND depth>0 ORDER BY depth LIMIT 1
    """, (target, target, MAX_RELAY_HOPS, facade_id)).fetchone()
    return row['child'] if row else ''


def capture(c, facade_id, author_id, message_id, *, relay_source=None, require_speaker=False):
    """The author's policy frozen for one request: written the first time, read after that."""
    value = read_policy(c, facade_id, author_id)
    if relay_source:
        upstream = read_snapshot(c, *relay_source)
        if upstream and upstream['solo_member_id'] and upstream['solo_member_id'] != facade_id:
            value = upstream
    if not value['muted_member_ids'] and not value['solo_member_id']:
        return read_snapshot(c, facade_id, message_id)
    if require_speaker and value['solo_member_id'] and c.execute(
            "SELECT 1 FROM family_residents WHERE role='facade' AND resident_id=%s",
            (value['solo_member_id'],)).fetchone():
        raise ValueError('以前的 Solo 选择指向团队门面。请选择一位回复成员，或退出 Solo 后发送。')
    c.execute('INSERT INTO family_chat_inputs(facade_id,message_id,muted_member_ids,solo_member_id) VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING',
              (facade_id, message_id, value['muted_member_ids'], value['solo_member_id']))
    return read_snapshot(c, facade_id, message_id)
