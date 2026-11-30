"""Notice-owned retained inline images. New images belong to Upload.

The original document and per-row revision are immutable import facts; neither
installation nor reads discover or migrate the former registry collection.
"""
import re
from html.parser import HTMLParser
from urllib.parse import urlsplit, parse_qs

from markdown_it import MarkdownIt
from .store import database

MARKDOWN = MarkdownIt('commonmark')
IMAGE_ID = re.compile(r'notice_image_[0-9a-f]{16}\.(?:png|jpg|jpeg|gif|webp)')
DDL = '''
CREATE TABLE IF NOT EXISTS {prefix}legacy_images (
 image_id TEXT PRIMARY KEY, revision BIGINT NOT NULL, document_json JSONB NOT NULL);
CREATE TABLE IF NOT EXISTS {prefix}legacy_image_revision (
 singleton INTEGER PRIMARY KEY CHECK(singleton=1), revision BIGINT NOT NULL);
'''


def get(image_id):
    with database().read() as c:
        row = c.execute('SELECT document_json FROM legacy_images WHERE image_id=%s', (image_id,)).fetchone()
        return row['document_json'] if row else None


def references(content):
    """Only rendered same-site image URLs, never strings in code or external URLs."""
    found = set()

    class URLs(HTMLParser):
        def handle_starttag(self, tag, attrs):
            field = {'img': 'src', 'a': 'href'}.get(tag)
            if not field:
                return
            try:
                url = urlsplit(dict(attrs).get(field) or '')
            except ValueError:
                return
            if url.scheme or url.netloc or url.path != '/api/notice-board/image':
                return
            values = parse_qs(url.query).get('image_id', [])
            if values and IMAGE_ID.fullmatch(values[0]):
                found.add(values[0])

    parser = URLs()
    parser.feed(MARKDOWN.render(str(content or '')))
    parser.close()
    return found


def selected_rows(source, selected_ids):
    """One snapshot, exact post/reply closure; no reader receipts or all-image dump."""
    posts = source.rows('portal_notice', 'posts', predicates={'post_id': selected_ids})
    ids = {row['post_id'] for row in posts}
    replies = source.rows('portal_notice', 'replies', predicates={'post_id': ids})
    images = set()
    for row in [*posts, *replies]:
        images.update(references(row.get('content')))
    records = source.rows('portal_notice', 'legacy_images', predicates={'image_id': images})
    if images != {row['image_id'] for row in records}:
        raise ValueError('Selected Notice content references an unavailable retained image')
    return {('portal_notice', 'posts'): posts, ('portal_notice', 'replies'): replies,
            ('portal_notice', 'legacy_images'): records,
            ('portal_notice', 'legacy_image_revision'): source.rows('portal_notice', 'legacy_image_revision') if records else []}


def restore(connection, resource_schema):
    """Move an old or dual-written offline backup in the install transaction."""
    from psycopg import sql

    kind = ('notice_board_image',)
    source = sql.Identifier(resource_schema).as_string(connection.raw)
    documents = f"{source}.registry_documents"
    collections = f"{source}.registry_collections"
    old_images = f"SELECT document_id AS image_id, revision, document_json FROM {documents} WHERE collection=%s"
    old_revision = f"SELECT revision FROM {collections} WHERE collection=%s"
    present = connection.execute(
        f"SELECT EXISTS({old_images}) OR EXISTS({old_revision})", kind + kind
    ).fetchone()[0]
    if not present:
        return

    notice = sql.Identifier(database().database.schema).as_string(connection.raw)
    connection.execute(f"CREATE SCHEMA IF NOT EXISTS {notice}")
    connection.executescript(DDL.format(prefix=notice + '.'))
    images = f"{notice}.legacy_images"
    revision = f"{notice}.legacy_image_revision"
    has_copy = connection.execute(
        f"SELECT EXISTS(SELECT 1 FROM {images}) OR EXISTS(SELECT 1 FROM {revision})"
    ).fetchone()[0]
    if has_copy:
        mismatch = connection.execute(f"""
            SELECT EXISTS(
              SELECT 1 FROM ({old_images}) a FULL JOIN {images} b USING(image_id)
              WHERE a.image_id IS NULL OR b.image_id IS NULL OR
                (a.revision, a.document_json) IS DISTINCT FROM (b.revision, b.document_json)
            ) OR ({old_revision}) IS DISTINCT FROM (SELECT revision FROM {revision})
        """, kind + kind).fetchone()[0]
        if mismatch:
            raise ValueError("Restored Notice image copies disagree")
    else:
        connection.execute(f"INSERT INTO {images}(image_id, revision, document_json) {old_images}", kind)
        connection.execute(f"INSERT INTO {revision}(singleton, revision) SELECT 1, revision FROM ({old_revision}) r", kind)
    connection.execute(f"DELETE FROM {documents} WHERE collection=%s", kind)
    connection.execute(f"DELETE FROM {collections} WHERE collection=%s", kind)
