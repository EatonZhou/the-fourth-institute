"""The current registered PDF and the annotations on its content digest."""
from contextlib import contextmanager
from dataclasses import asdict
import hashlib
import json
import os
from pathlib import Path
import secrets
import stat

from management_common.domain_database import DomainDatabase
from .pdf import _has_pdf_header
from .reader_annotations import AnnotationStore, Attachment, Conflict, purge_paper_records

DDL = """
CREATE TABLE IF NOT EXISTS reader_attachment_heads (
 paper_id text PRIMARY KEY, attachment_id text UNIQUE NOT NULL,
 active_version text, signature text, deleting boolean NOT NULL DEFAULT false
);
"""


def install():
    DomainDatabase('paper', 'reader_service', DDL).install()


def _signature(path, info):
    return json.dumps([str(path.resolve()), info.st_dev, info.st_ino, info.st_size,
                       info.st_mtime_ns, info.st_ctime_ns])


class ReaderService:
    def __init__(self, *, locate, authorize, deleted, lifecycle_state=None):
        self.locate, self.authorize, self.deleted = locate, authorize, deleted
        self.lifecycle_state = lifecycle_state
        self.database = DomainDatabase('paper', 'reader_service', DDL)
        self.annotations = AnnotationStore(authenticate=lambda actor: actor, resolve_attachment=self._resolve)

    @contextmanager
    def _gate(self, paper):
        identity = f'{self.database.database.schema}:paper-reader-lifecycle:{paper}'
        key = int.from_bytes(hashlib.sha256(identity.encode()).digest()[:8], 'big', signed=True)
        with self.database.database.advisory_lock(key):
            yield

    def _source(self, actor, paper):
        self.authorize(actor, paper)
        if self.deleted(paper):
            raise KeyError('Paper deleted')
        return Path(self.locate(paper)[1])

    def _head(self, paper):
        with self.database.read() as conn:
            return conn.execute("""SELECT attachment_id,active_version,signature,deleting
                                FROM reader_attachment_heads WHERE paper_id=%s""", (paper,)).fetchone()

    def open(self, actor, paper, *, include_annotations=True):
        with self._gate(paper):
            path = self._source(actor, paper)
            head = self._head(paper)
            if head and head['deleting']:
                if self._recover(paper) != 'active':
                    raise Conflict('Paper deletion in progress')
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
                    conn.execute("""INSERT INTO reader_attachment_heads(paper_id,attachment_id,active_version,signature)
                                VALUES (%s,%s,%s,%s) ON CONFLICT(paper_id) DO UPDATE
                                SET active_version=excluded.active_version,signature=excluded.signature""",
                                (paper, secrets.token_hex(16), digest, signature))
                head = self._head(paper)
            selector = asdict(Attachment(paper, head['attachment_id'], head['active_version']))
            snapshot = self.annotations.read(actor, selector) if include_annotations else {'document': selector}
            return {**snapshot, 'principal': actor}

    def _resolve(self, actor, selector):
        paper = selector['paper_id']
        path = self._source(actor, paper)
        head = self._head(paper)
        if not head or head['deleting'] or head['attachment_id'] != selector['attachment_id']:
            raise KeyError('Document missing')
        if head['active_version'] != selector['attachment_version'] or head['signature'] != _signature(path, path.stat()):
            raise Conflict('Active PDF version changed')
        return Attachment(**selector)

    def read(self, actor, document):
        with self._gate(document['paper_id']):
            return self.annotations.read(actor, document)

    def commit(self, actor, batch):
        with self._gate(batch['paper_id']):
            return self.annotations.commit(actor, batch)

    def pdf(self, actor, document):
        with self._gate(document['paper_id']):
            self._resolve(actor, document)
            path = self._source(actor, document['paper_id'])
            stream = path.open('rb')
            try:
                if _signature(path, os.fstat(stream.fileno())) != self._head(document['paper_id'])['signature']:
                    raise Conflict('Active PDF version changed')
                return stream
            except BaseException:
                stream.close()
                raise

    def has_data(self, paper):
        return bool(self._head(paper))

    def delete_if_used(self, paper, unregister):
        with self._gate(paper):
            if not self.has_data(paper):
                return unregister()
            with self.database.transaction() as conn:
                conn.execute("UPDATE reader_attachment_heads SET deleting=true WHERE paper_id=%s", (paper,))
            try:
                return unregister()
            finally:
                self._recover(paper)

    def _recover(self, paper):
        state = self.lifecycle_state(paper) if self.lifecycle_state else ('deleted' if self.deleted(paper) else 'unknown')
        with self.database.transaction() as conn:
            if state == 'deleted':
                purge_paper_records(conn, paper)
                conn.execute("DELETE FROM reader_attachment_heads WHERE paper_id=%s", (paper,))
                return 'done'
            if state == 'active':
                conn.execute("UPDATE reader_attachment_heads SET deleting=false WHERE paper_id=%s", (paper,))
                return 'active'
        return 'pending'

    def recover_delete(self, paper):
        with self._gate(paper):
            head = self._head(paper)
            return self._recover(paper) if head and head['deleting'] else 'none'

    def recover_pending_deletions(self, limit=100):
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError('Invalid recovery limit')
        with self.database.read() as conn:
            rows = conn.execute("SELECT paper_id FROM reader_attachment_heads WHERE deleting ORDER BY paper_id LIMIT %s",
                                (limit,)).fetchall()
        results = []
        for (paper,) in rows:
            try:
                results.append({'paper_id': paper, 'state': self.recover_delete(paper)})
            except Exception as error:
                results.append({'paper_id': paper, 'state': 'pending', 'error': type(error).__name__})
        return results


def reader_for_store(store):
    """Bind Reader operations to the same library that owns the Paper."""
    from management_portal.resources.directory.registrations import is_deleted
    def lifecycle_state(paper_id):
        from management_portal.resources.registry_store import get_registry_store
        if is_deleted(paper_id): return 'deleted'
        return 'active' if get_registry_store().get('paper', paper_id) else 'unknown'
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
                         deleted=is_deleted, lifecycle_state=lifecycle_state)
