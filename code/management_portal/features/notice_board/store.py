"""Notice posts and replies, with viewer positions in the shared reading store."""
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration
from functools import lru_cache
from management_common.state.registry import ObjectKind, Reading, StateDeclaration, StreamSource, Table
from management_common.domain_database import DomainDatabase
from psycopg.types.json import Jsonb
from management_common.database.time import encode_times, decode_times


STATE = StateDeclaration(
    owner="notice_board",
    tables=(Table("portal_notice.posts", "business", "keep"),
            Table("portal_notice.replies", "business", "keep")),
    objects=(ObjectKind("notice", "portal_notice.posts",
                        cascade=("portal_notice.replies",), explicit_delete=("portal_ui.conversation_states",)),),
    stream_sources=tuple(StreamSource("mailbox", "portal_notice." + table, "notice_mailbox_changed")
                         for table in ("posts", "replies")),
    reads=(Reading("notice-board:", "notification_revision"),),
)


TIME_FIELDS = {
    'posts': ('created_at', 'updated_at', 'edited_at', 'pinned_at', 'featured_at'),
    'replies': ('created_at',),
}


DDL = """
CREATE TABLE IF NOT EXISTS posts (post_id TEXT PRIMARY KEY,title TEXT,content TEXT,category TEXT,author TEXT,
 created_at TIMESTAMPTZ,updated_at TIMESTAMPTZ,edited_at TIMESTAMPTZ,notification_revision BIGINT,mentions JSONB,pinned BOOLEAN,pinned_at TIMESTAMPTZ,pinned_by TEXT, featured BOOLEAN NOT NULL DEFAULT FALSE, featured_at TIMESTAMPTZ, featured_by TEXT, read_baseline BIGINT NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS replies (reply_id TEXT PRIMARY KEY,post_id TEXT NOT NULL REFERENCES posts(post_id) ON DELETE CASCADE,position INTEGER NOT NULL,author TEXT,content TEXT,created_at TIMESTAMPTZ);
CREATE INDEX IF NOT EXISTS reply_post_idx ON replies(post_id,position);
"""


@lru_cache(maxsize=8)
def _database(dsn,namespace):
    return DomainDatabase('portal_notice', 'notice', DDL)


def database():
    return _database(portal_database_url(),configuration().database_namespace)


def install():
    """Install current owner tables explicitly before serving requests."""
    database().install()
    from management_common.state import changes
    with database().transaction() as conn:
        changes.install(conn)
        install_mailbox_triggers(conn)


class NoticeState:
    def transaction(self):
        return database().transaction('notice')

    def read(self, read_only=False):
        """Permission facts need only the author, even during a full rebuild."""
        db = database().database
        with (db.readonly_snapshot() if read_only else db.snapshot()) as conn:
            return {"posts": [dict(row) for row in conn.execute("SELECT post_id,author FROM posts")]}


# A historical post can lack a revision. Count its replies only in that case.
_REVISION = """GREATEST(1, COALESCE(NULLIF(p.notification_revision, 0),
                (SELECT count(*) + 1 FROM replies r WHERE r.post_id=p.post_id)))"""
_POSITION = "COALESCE(s.read_position,p.read_baseline)"


def _viewer_join():
    from management_common.portal.database import _database_schema

    return f"""FROM posts p LEFT JOIN {_database_schema('portal_ui')}.conversation_states s
               ON s.actor=%s AND s.conversation_key='notice-board:' || p.post_id"""


def summaries(conn, actor):
    from management_common.state.reads import actor_key

    rows = conn.execute(f"""
        SELECT p.post_id, p.title, p.category, p.author, p.created_at, p.updated_at, p.edited_at,
               p.notification_revision, p.pinned, p.pinned_at, p.pinned_by,
               p.featured, p.featured_at, p.featured_by, {_POSITION} AS read_position,
               (SELECT count(*) FROM replies r WHERE r.post_id=p.post_id) AS reply_count
        {_viewer_join()}""", (actor_key(actor),))
    return [decode_times(row, TIME_FIELDS["posts"]) for row in rows]


def unread_count(conn, actor):
    from management_common.state.reads import actor_key

    return conn.execute(f"SELECT count(*) AS n {_viewer_join()} WHERE {_POSITION} < {_REVISION}",
                        (actor_key(actor),)).fetchone()["n"]


def post_revision(conn, post_id):
    row = conn.execute(f"""SELECT post_id, {_REVISION} AS notification_revision, read_baseline
                           FROM posts p WHERE p.post_id=%s""", (post_id,)).fetchone()
    if row is None:
        raise KeyError("notice board post not found")
    return row


def get_post(conn, post_id):
    row = conn.execute("""SELECT post_id,title,category,author,created_at,updated_at,edited_at,
                          notification_revision,pinned,pinned_at,pinned_by,featured,featured_at,
                          featured_by,content,mentions FROM posts WHERE post_id=%s""", (post_id,)).fetchone()
    if row is None:
        raise KeyError("notice board post not found")
    post = decode_times(row, TIME_FIELDS["posts"])
    replies = conn.execute("""SELECT reply_id,author,content,created_at FROM replies
                              WHERE post_id=%s ORDER BY position""", (post_id,))
    post["replies"] = [decode_times(reply, TIME_FIELDS["replies"]) for reply in replies]
    return post


def mention_posts(conn, actor_key):
    """Project candidate events, never the bodies, in the caller's snapshot.

    Stored maps preserve the time of the first mention across edits. For
    older posts and replies use the mailbox trigger's token parser. The
    literal check is only a prefilter, not the mention boundary rule.
    """
    needle = "@" + actor_key
    rows = conn.execute("""
        SELECT post_id,title,author,created_at,edited_at,mentions
        FROM posts WHERE CASE WHEN jsonb_typeof(mentions)='object' THEN
            EXISTS (SELECT FROM jsonb_object_keys(mentions) AS k
                    WHERE lower(k COLLATE "C")=%s OR octet_length(k)<>length(k))
        ELSE strpos(lower(content COLLATE "C"), %s)>0
             AND %s IN (SELECT notice_mentions(content, '')) END
        """, (actor_key, needle, actor_key))
    posts = {r["post_id"]: dict(decode_times(r, TIME_FIELDS["posts"]), replies=[]) for r in rows}
    # Mention tokens are ASCII. Python casefold can also map a non-ASCII
    # author to such a token. Keep those authors separate until the final
    # self-mention check so they cannot hide an earlier reply from someone else.
    rows = conn.execute("""
        WITH candidates AS (
            SELECT post_id,reply_id,author,created_at,position,
                   CASE WHEN octet_length(author)<>length(author) THEN author END AS unicode_author
            FROM replies
            WHERE strpos(content, '@')>0 AND strpos(lower(content COLLATE "C"), %s)>0
              AND %s IN (SELECT notice_mentions(content, ''))
              AND lower(coalesce(nullif(author,''),'anonymous') COLLATE "C")<>%s
        ), latest AS (
            SELECT DISTINCT ON (post_id,unicode_author) * FROM candidates
            ORDER BY post_id,unicode_author,created_at DESC NULLS LAST,position
        )
        SELECT r.post_id,p.title,r.reply_id,r.author,r.created_at
        FROM latest r JOIN posts p USING(post_id) ORDER BY r.post_id,r.position
        """, (needle, actor_key, actor_key))
    for reply in rows:
        post = posts.setdefault(reply["post_id"], {"post_id": reply["post_id"], "title": reply["title"],
                                                    "mentions": {}, "replies": []})
        post["replies"].append(decode_times(reply, TIME_FIELDS["replies"]))
    return list(posts.values())


def reply_target(conn, post_id):
    row = conn.execute("""SELECT post_id,notification_revision,
                                 (SELECT count(*) FROM replies r WHERE r.post_id=p.post_id) AS reply_count
                          FROM posts p WHERE post_id=%s""", (post_id,)).fetchone()
    if row is None:
        raise KeyError("notice board post not found")
    return dict(row)


def insert_post(conn, post, limit):
    if conn.execute("SELECT count(*) AS n FROM posts").fetchone()["n"] >= limit:
        raise ValueError("notice board has reached its post limit")
    conn.execute("""INSERT INTO posts(post_id,title,content,category,author,created_at,updated_at,
                    notification_revision,mentions,pinned,pinned_by,featured_by)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,FALSE,'','')""",
                 (post["post_id"], post["title"], post["content"], post["category"], post["author"],
                  post["created_at"], post["updated_at"], post["notification_revision"], Jsonb(post["mentions"])))


def update_post(conn, post):
    conn.execute("""UPDATE posts SET title=%s,content=%s,category=%s,edited_at=%s,updated_at=%s,
                    notification_revision=%s,mentions=%s WHERE post_id=%s""",
                 (post["title"], post["content"], post["category"], post["edited_at"], post["updated_at"],
                  post["notification_revision"], Jsonb(post["mentions"]), post["post_id"]))


def update_marks(conn, post):
    row = encode_times(post, ("pinned_at", "featured_at"))
    conn.execute("""UPDATE posts SET pinned=%s,pinned_at=%s,pinned_by=%s,featured=%s,featured_at=%s,
                    featured_by=%s WHERE post_id=%s""",
                 (row["pinned"], row["pinned_at"], row["pinned_by"], row["featured"],
                  row["featured_at"], row["featured_by"], row["post_id"]))


def insert_reply(conn, post_id, reply):
    # Position orders the surviving rows. Visible floor numbers are assigned on read.
    conn.execute("""INSERT INTO replies(post_id,position,reply_id,author,content,created_at)
                    SELECT %s,COALESCE(max(position),-1)+1,%s,%s,%s,%s FROM replies WHERE post_id=%s""",
                 (post_id, reply["reply_id"], reply["author"], reply["content"], reply["created_at"], post_id))


def update_activity(conn, post):
    conn.execute("UPDATE posts SET updated_at=%s,notification_revision=%s WHERE post_id=%s",
                 (post["updated_at"] or None, post["notification_revision"], post["post_id"]))


def selected_rows(source, selected_ids):
    posts = source.rows("portal_notice", "posts", predicates={"post_id": selected_ids})
    ids = {row["post_id"] for row in posts}
    return {("portal_notice", "posts"): posts,
            ("portal_notice", "replies"): source.rows("portal_notice", "replies", predicates={"post_id": ids})}


def install_mailbox_triggers(conn):
    """Invalidate each affected reader at commit, including mentions removed by an edit."""
    from management_common.portal.database import _database_schema
    from management_common.state import changes

    schema = _database_schema("portal_notice")
    conn.execute(f"""
        CREATE OR REPLACE FUNCTION {schema}.notice_mentions(body text, author_name text)
        RETURNS SETOF text LANGUAGE sql IMMUTABLE AS $$
            SELECT DISTINCT lower(m[1]) FROM regexp_matches(coalesce(body, ''),
                '(?<![a-zA-Z0-9_@])@([a-zA-Z0-9_+-]+(?:[.][a-zA-Z0-9_+-]+)*)','g') m
            WHERE lower(m[1]) <> lower(coalesce(author_name,''))
        $$;
        CREATE OR REPLACE FUNCTION {schema}.notice_mailbox_changed()
        RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE post_key text := coalesce(NEW.post_id,OLD.post_id); affected record;
        BEGIN
            FOR affected IN
                WITH current_readers AS MATERIALIZED (
                    SELECT {schema}.notice_mentions(content,author) AS actor
                    FROM {schema}.posts WHERE post_id=post_key
                    UNION
                    SELECT {schema}.notice_mentions(content,author)
                    FROM {schema}.replies WHERE post_id=post_key
                ), readers AS (
                    SELECT actor FROM current_readers
                    UNION SELECT {schema}.notice_mentions(OLD.content,OLD.author)
                    UNION SELECT {schema}.notice_mentions(NEW.content,NEW.author)
                )
                SELECT actor, EXISTS(SELECT FROM current_readers c WHERE c.actor=r.actor) AS present
                FROM readers r ORDER BY actor
            LOOP
                PERFORM {changes.schema()}.record('mailbox',affected.actor,'notice-board:'||post_key,affected.present);
            END LOOP;
            RETURN NULL;
        END $$;
    """)
    changes.install_sources(conn, STATE, "portal_notice")
