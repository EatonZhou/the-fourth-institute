"""The current registered PDF and the annotations on its content digest."""
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat

from management_common.domain_database import DomainDatabase
from management_common.portal.database import portal_database
from management_common.state import deletions
from .pdf import _has_pdf_header
from .reader_annotations import AnnotationStore, Attachment, Conflict, purge_paper_records, validate_selector

DDL = """
CREATE TABLE IF NOT EXISTS reader_attachment_heads (
 paper_id text PRIMARY KEY, attachment_id text UNIQUE NOT NULL,
 active_version text, signature text
);
"""


def install():
    DomainDatabase('paper', 'reader_service', DDL).install()


def _signature(path, info):
    return json.dumps([str(path.resolve()), info.st_dev, info.st_ino, info.st_size,
                       info.st_mtime_ns, info.st_ctime_ns])


def reader_gate(paper, database=None):
    """Serialize Reader work, unregister and deferred cleanup for the same Paper."""
    if database is None:
        database = portal_database(schema='paper')
    identity = f'{database.schema}:paper-reader-lifecycle:{paper}'
    key = int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8], 'big', signed=True)
    return database.advisory_lock(key)


def cleanup_reader(objects, cause):
    """Remove only the Reader rows owned by this committed Paper deletion."""
    database = DomainDatabase('paper', 'reader_service', DDL)
    for obj in objects:
        paper = obj['resource_id']
        with reader_gate(paper, database.database), database.transaction() as conn:
            marker = deletions.get(conn, 'paper', paper)
            if obj['kind'] != 'paper' or not marker or marker['cause'] != cause:
                raise ValueError('Reader cleanup requires the matching Paper deletion')
            purge_paper_records(conn, paper)
            conn.execute('DELETE FROM reader_attachment_heads WHERE paper_id=%s', (paper,))


class ReaderService:
    def __init__(self, *, locate, authorize, deleted):
        self.locate, self.authorize, self.deleted = locate, authorize, deleted
        self.database = DomainDatabase('paper', 'reader_service', DDL)
        self.annotations = AnnotationStore(authenticate=lambda actor: actor, resolve_attachment=self._resolve)

    def _source(self, actor, paper):
        self.authorize(actor, paper)
        if self.deleted(paper):
            raise KeyError('Paper deleted')
        return Path(self.locate(paper)[1])

    def _head(self, paper):
        with self.database.read() as conn:
            return conn.execute("""SELECT attachment_id,active_version,signature
                                FROM reader_attachment_heads WHERE paper_id=%s""", (paper,)).fetchone()

    def open(self, actor, paper, *, include_annotations=True):
        with reader_gate(paper, self.database.database):
            path = self._source(actor, paper)
            head = self._head(paper)
            signature = _signature(path, path.stat())
            if not head or head['signature'] != signature:
                with path.open('rb') as stream:
                    info = os.fstat(stream.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_size > 512 * 1024 * 1024:
                        raise ValueError('Regular PDF up to 512 MiB required')
                    if not _has_pdf_header(stream.read(4)):
                        raise ValueError('PDF signature required')
                    stream.seek(0)
                    digest = hashlib.file_digest(stream, 'sha256').hexdigest()
                    if (_signature(path, info) != _signature(path, os.fstat(stream.fileno())) or
                            signature != _signature(path, path.stat()) or signature != _signature(path, info)):
                        raise Conflict('PDF changed while opening')
                with self.database.transaction() as conn:
                    head = conn.execute("""INSERT INTO reader_attachment_heads(paper_id,attachment_id,active_version,signature)
                                VALUES (%s,%s,%s,%s) ON CONFLICT(paper_id) DO UPDATE
                                SET active_version=excluded.active_version,signature=excluded.signature
                                RETURNING attachment_id,active_version,signature""",
                                (paper, secrets.token_hex(16), digest, signature)).fetchone()
            selector = asdict(Attachment(paper, head['attachment_id'], head['active_version']))
            snapshot = self.annotations.read(actor, selector) if include_annotations else {'document': selector}
            return {**snapshot, 'principal': actor}

    def _checked_source(self, actor, selector):
        paper = selector['paper_id']
        path = self._source(actor, paper)
        head = self._head(paper)
        if not head or head['attachment_id'] != selector['attachment_id']:
            raise KeyError('Document missing')
        if head['active_version'] != selector['attachment_version'] or head['signature'] != _signature(path, path.stat()):
            raise Conflict('Active PDF version changed')
        return path, head['signature']

    def _resolve(self, actor, selector):
        self._checked_source(actor, selector)
        return Attachment(**selector)

    def resolve_attachment(self, actor, document):
        validate_selector(document)
        with reader_gate(document['paper_id'], self.database.database):
            return self._resolve(actor, document)

    def read(self, actor, document):
        validate_selector(document)
        with reader_gate(document['paper_id'], self.database.database):
            return self.annotations.read(actor, document)

    def commit(self, actor, batch):
        with reader_gate(batch['paper_id'], self.database.database):
            return self.annotations.commit(actor, batch)

    def pdf(self, actor, document):
        validate_selector(document)
        with reader_gate(document['paper_id'], self.database.database):
            path, signature = self._checked_source(actor, document)
            stream = path.open('rb')
            try:
                if _signature(path, os.fstat(stream.fileno())) != signature:
                    raise Conflict('Active PDF version changed')
                return stream
            except BaseException:
                stream.close()
                raise


def reader_for_store(store):
    """Bind Reader operations to the same library that owns the Paper."""
    from management_portal.resources.directory.registrations import is_deleted
    def registered_paper(paper_id):
        found = store.manifest_for_paper_id(paper_id, allow_scan=False, registered_only=True)
        if not found: raise KeyError(paper_id)
        path, manifest = found
        return store.manifest_to_paper(manifest, path)
    def bundle_path(paper):
        bundle = Path(str(paper.get('_store_root') or paper.get('folder') or '')).resolve()
        if not str(paper.get('_store_root') or paper.get('folder') or ''):
            raise ValueError('authoritative Paper bundle missing')
        return bundle
    def locate(paper_id):
        paper = registered_paper(paper_id)
        # Resolve the registered manifest's PDF directly; resolve_asset would look up
        # the Paper again through the legacy scan-enabled helper.
        source = store.paper_file(paper, 'pdf')
        if not source or not source.is_file(): raise FileNotFoundError('pdf')
        return bundle_path(paper), source
    def authorize(actor, paper):
        from management_portal.web import web_resources
        return web_resources._require_resource(paper, actor)

    return ReaderService(locate=locate, authorize=authorize,
                         deleted=is_deleted)
