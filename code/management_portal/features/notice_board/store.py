"""Notice posts and replies, with viewer positions in the shared reading store."""
from management_common.portal.database import portal_database_url
from management_common.runtime_configuration import configuration
from functools import lru_cache
from management_common.state.registry import ObjectKind, Reading, StateDeclaration, Stream, Table
from management_common.domain_database import DomainDatabase
from management_common.relational_rows import read_rows as sql_rows, sync_rows as sql_sync
from management_common.database.time import encode_times, decode_times

STATE = StateDeclaration(
    owner="notice_board",
    tables=(Table("portal_notice.posts", "business", "keep"),
            Table("portal_notice.replies", "business", "keep")),
    objects=(ObjectKind("notice", "portal_notice.posts",
                        cascade=("portal_notice.replies",), explicit_delete=("portal_ui.conversation_states",)),),
    streams=(Stream("mailbox", ("portal_notice.posts", "portal_notice.replies"), "mentioned reader", "notice-board:<post_id>"),),
    reads=(Reading("notice-board:", "notification_revision"),),
)


TIME_FIELDS = {
    'posts': ('created_at', 'updated_at', 'edited_at', 'pinned_at', 'featured_at'),
    'replies': ('created_at',),
}


def read_rows(c, table):
    return [decode_times(row, TIME_FIELDS.get(table, ())) for row in sql_rows(c, table)]


def sync_rows(c, table, keys, fields, rows, **kwargs):
    return sql_sync(c, table, keys, fields,
                    [encode_times(row, TIME_FIELDS.get(table, ())) for row in rows], **kwargs)

POST_FIELDS = ('title','content','category','author','created_at','updated_at','edited_at','notification_revision','mentions','pinned','pinned_at','pinned_by','featured','featured_at','featured_by','read_baseline')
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


def permission_posts_readonly():
    """Current post authors, without initializing storage or reading content."""
    with database().database.readonly_snapshot() as c:
        return [dict(row) for row in c.execute('SELECT post_id,author FROM posts')]


def write(c,kind,value):
    if kind=='posts':
        posts = value['posts']
        rows = []
        for post in posts:
            row = dict(post)
            row.pop("replies", None)
            row["featured"] = bool(post.get("featured"))
            row["read_baseline"] = int(post.get("read_baseline") or 0)
            rows.append(row)
        sync_rows(c, "posts", ("post_id",), POST_FIELDS, rows, json_columns=("mentions",))
        sync_rows(c,'replies',('reply_id',),('post_id','position','author','content','created_at'),
                  [{**r,'post_id':p['post_id'],'position':i} for p in posts for i,r in enumerate(p.get('replies',[]))])
    else:
        raise ValueError('Unknown notice store')


class NoticeState:
    def __init__(self,kind):
        self.kind=kind

    def transaction(self):
        return database().transaction('notice')

    def read(self,default=None):
        from .backend import NOTICE_BOARD_SCHEMA
        with database().read() as c:
            if self.kind=='posts':
                posts = {r['post_id']: {**r,'replies':[]} for r in read_rows(c,'posts')}
                for r in sorted(read_rows(c,'replies'),key=lambda r:r['position']):
                    posts[r['post_id']]['replies'].append({k:v for k,v in r.items() if k not in {'post_id','position'}})
                return {'schema':NOTICE_BOARD_SCHEMA,'posts':list(posts.values())}
            raise ValueError('Unknown notice store')

    def replace(self,value):
        with self.transaction() as c:
            write(c,self.kind,value)

def post_revision(conn, post_id):
    row = conn.execute("SELECT post_id,notification_revision,read_baseline FROM posts WHERE post_id=%s",
                       (post_id,)).fetchone()
    if row is None:
        raise KeyError("notice board post not found")
    return row


def read_positions(conn, actor):
    from management_common.portal.database import _database_schema
    from management_common.state.reads import actor_key

    schema = _database_schema("portal_ui")
    rows = conn.execute(f"""SELECT p.post_id, COALESCE(s.read_position,p.read_baseline) AS position
                            FROM posts p LEFT JOIN {schema}.conversation_states s
                            ON s.actor=%s AND s.conversation_key='notice-board:' || p.post_id""",
                        (actor_key(actor),))
    return {row["post_id"]: row["position"] for row in rows}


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
    for table in ("posts", "replies"):
        conn.execute(f"DROP TRIGGER IF EXISTS notice_mailbox_changed ON {schema}.{table}")
        conn.execute(f"""CREATE CONSTRAINT TRIGGER notice_mailbox_changed
                         AFTER INSERT OR UPDATE OR DELETE ON {schema}.{table}
                         DEFERRABLE INITIALLY DEFERRED FOR EACH ROW
                         EXECUTE FUNCTION {schema}.notice_mailbox_changed()""")
