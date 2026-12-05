"""One transaction after installing the shared reading schema and quiescing notice writers."""
import re

from management_common.portal.database import _database_schema

RETIRED = ("read_receipts", "readers", "read_baselines", "read_initialization",
           "featured_posts", "legacy_images", "legacy_image_revision")
# The three literal Markdown references confirmed in the source posts. Preserve
# other Markdown, including code samples and new uploaded image URLs.
MISSING = {
    "notice_048cfe2efddcbb3c": "notice_image_2af339439497196c.png",
    "notice_96d9f1a4f13ee08d": "notice_image_28b53e68263a40cb.png",
    "notice_e072f6d41c78bb04": "notice_image_dacdb7aa91e3645b.png",
}


def migrate(conn):
    notice = _database_schema("portal_notice")
    ui = _database_schema("portal_ui")
    registry = _database_schema("resource_registry")
    remaining = [table for table in RETIRED if conn.execute(
        "SELECT 1 WHERE to_regclass(%s) IS NOT NULL", (f"{notice}.{table}",)
    ).fetchone()]
    if not remaining:
        verify(conn)
        return
    if len(remaining) != len(RETIRED):
        raise ValueError("Incomplete notice migration baseline")
    conn.execute(f"""ALTER TABLE {notice}.replies ADD CONSTRAINT replies_post_id_fkey
                     FOREIGN KEY (post_id) REFERENCES {notice}.posts(post_id) ON DELETE CASCADE""")
    conn.execute(f"""ALTER TABLE {notice}.posts
                     ADD COLUMN featured boolean NOT NULL DEFAULT false,
                     ADD COLUMN featured_at timestamptz, ADD COLUMN featured_by text,
                     ADD COLUMN read_baseline bigint NOT NULL DEFAULT 0""")
    conn.execute(f"""UPDATE {notice}.posts p SET featured=true,
                     featured_at=f.featured_at, featured_by=f.featured_by
                     FROM {notice}.featured_posts f WHERE f.post_id=p.post_id""")
    conn.execute(f"""UPDATE {notice}.posts p SET read_baseline=COALESCE(notification_revision,1)
                     WHERE NOT EXISTS (SELECT FROM {notice}.read_initialization)""")
    conn.execute(f"""UPDATE {notice}.posts p SET read_baseline=b.revision
                     FROM {notice}.read_baselines b WHERE b.post_id=p.post_id""")

    # Old Mailbox positions were global sequence values, unrelated to post
    # revisions. A reply's ordinal is recoverable only for an intact thread.
    conn.execute(f"""DELETE FROM {ui}.conversation_states s WHERE starts_with(conversation_key,'notice-board:')
                     AND NOT EXISTS (SELECT FROM {notice}.posts p WHERE conversation_key='notice-board:'||p.post_id)""")
    states = f"{ui}.conversation_states"
    seq = f"{ui}.conversation_state_revisions"
    unresolved = conn.execute(f"""SELECT s.actor,s.conversation_key FROM {states} s
        JOIN {notice}.posts p ON s.conversation_key='notice-board:'||p.post_id
        WHERE s.alert_position>0 AND NOT (
          s.alert_ref='post:'||COALESCE(p.mentions->s.actor->>'mentioned_at','') AND p.notification_revision=1
          OR EXISTS (SELECT 1 FROM {notice}.replies r WHERE r.post_id=p.post_id
                       AND s.alert_ref='reply:'||r.reply_id AND p.notification_revision=
                         (SELECT COUNT(*)+1 FROM {notice}.replies WHERE post_id=p.post_id))) LIMIT 1""").fetchone()
    if unresolved:
        raise ValueError("An existing notice mention cannot be mapped to an exact post revision")
    conn.execute(f"""UPDATE {states} s SET alert_position=COALESCE((
                         SELECT r.position+2 FROM {notice}.replies r
                         WHERE r.post_id=p.post_id AND s.alert_ref='reply:'||r.reply_id),1),
                     read_position=CASE WHEN s.read_position>=s.alert_position THEN p.notification_revision
                                        ELSE p.read_baseline END,revision=nextval('{seq}')
                     FROM {notice}.posts p WHERE s.conversation_key='notice-board:'||p.post_id AND s.alert_position>0""")
    conn.execute(f"""INSERT INTO {states}(actor,conversation_key,read_position,revision)
                     SELECT lower(r.actor_key),'notice-board:'||p.post_id,max(r.revision),nextval('{seq}')
                     FROM {notice}.read_receipts r JOIN {notice}.posts p USING(post_id)
                     WHERE NOT EXISTS (SELECT FROM {registry}.deleted_identities d
                                       WHERE d.kind='resident' AND d.resource_id=lower(r.actor_key))
                     GROUP BY lower(r.actor_key),p.post_id
                     ON CONFLICT(actor,conversation_key) DO UPDATE SET
                       read_position=excluded.read_position,revision=excluded.revision""")
    for post, image in MISSING.items():
        row = conn.execute(f"SELECT content FROM {notice}.posts WHERE post_id=%s", (post,)).fetchone()
        if row is None:
            continue
        original = row["content"] if isinstance(row, dict) else row[0]
        pattern = r"!\[[^\]\n]*\]\(/api/notice-board/image\?image_id=" + re.escape(image) + r"\)"
        changed = re.sub(pattern, "原图已丢失", original or "")
        if changed != original:
            conn.execute(f"UPDATE {notice}.posts SET content=%s WHERE post_id=%s", (changed, post))
    for table in ("posts", "replies"):
        if conn.execute(f"SELECT 1 FROM {notice}.{table} WHERE content LIKE %s LIMIT 1",
                        ("%/api/notice-board/image?%",)).fetchone():
            raise ValueError(f"Review remaining legacy image reference in {table}")
    if conn.execute(f"""SELECT 1 FROM {notice}.read_receipts r JOIN {notice}.posts p USING(post_id)
                        LEFT JOIN {states} s ON s.actor=lower(r.actor_key)
                            AND s.conversation_key='notice-board:'||r.post_id
                        WHERE s.read_position IS DISTINCT FROM r.revision AND NOT EXISTS (
                            SELECT FROM {registry}.deleted_identities d
                            WHERE d.kind='resident' AND d.resource_id=lower(r.actor_key)) LIMIT 1""").fetchone():
        raise ValueError("A notice receipt does not match its converted reading position")
    if conn.execute(f"""SELECT 1 FROM {notice}.featured_posts f JOIN {notice}.posts p USING(post_id)
                        WHERE NOT p.featured OR (p.featured_at,p.featured_by)
                            IS DISTINCT FROM (f.featured_at,f.featured_by) LIMIT 1""").fetchone():
        raise ValueError("Featured notice metadata was not transferred")
    for table in RETIRED:
        conn.execute(f"DROP TABLE {notice}.{table}")
    from management_portal.features.notice_board.store import install_mailbox_triggers
    install_mailbox_triggers(conn)


def verify(conn):
    notice = _database_schema("portal_notice")
    for table in RETIRED:
        if conn.execute("SELECT 1 WHERE to_regclass(%s) IS NOT NULL", (f"{notice}.{table}",)).fetchone():
            raise ValueError(f"Obsolete notice table remains: {table}")
    if conn.execute(f"SELECT 1 FROM {notice}.posts WHERE read_baseline IS NULL OR featured IS NULL LIMIT 1").fetchone():
        raise ValueError("Notice posts have incomplete moderation or reading state")
    for table in ("posts", "replies"):
        if not conn.execute("""SELECT 1 FROM pg_trigger WHERE tgrelid=to_regclass(%s)
                               AND tgname='notice_mailbox_changed' AND tgdeferrable AND tginitdeferred""",
                            (f"{notice}.{table}",)).fetchone():
            raise ValueError(f"Missing deferred notice mailbox trigger on {table}")
    if not conn.execute("""SELECT 1 FROM pg_constraint WHERE conrelid=to_regclass(%s)
                           AND confrelid=to_regclass(%s) AND contype='f' AND confdeltype='c'""",
                        (f"{notice}.replies", f"{notice}.posts")).fetchone():
        raise ValueError("Missing cascading replies-to-post foreign key")
