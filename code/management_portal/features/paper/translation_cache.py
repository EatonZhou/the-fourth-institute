"""Translation cache and fenced task state; execution belongs to the service."""
import hashlib
import json
import secrets

from psycopg.types.json import Jsonb
from management_common.domain_database import DomainDatabase
from management_common.tasks.attempts import current_attempt
from . import job_records
from .task_queue import enqueue
from management_portal.features.paper.reader_annotations import _canonical, Conflict

DDL = '''
CREATE TABLE IF NOT EXISTS reader_translation_keys (
 cache_key TEXT PRIMARY KEY, successful_task TEXT, active_task TEXT);
CREATE TABLE IF NOT EXISTS reader_translation_tasks (
 task_id TEXT PRIMARY KEY, cache_key TEXT NOT NULL, result TEXT,
 publication_mode TEXT NOT NULL DEFAULT 'legacy', outcome JSONB);
CREATE TABLE IF NOT EXISTS reader_translation_operations (
 actor TEXT NOT NULL, operation_id TEXT NOT NULL, digest TEXT NOT NULL,
 task_id TEXT NOT NULL, PRIMARY KEY(actor,operation_id));
'''
FIELDS = {'text', 'source_language', 'target_language', 'model', 'prompt', 'terminology', 'context', 'access'}


def install():
    """Install this owner before any Reader request or recovery work."""
    DomainDatabase('paper', 'reader_translation', DDL).install()


class TranslationCache:
    def __init__(self, *, authenticate, prepare, authorize_access):
        self.authenticate, self.prepare = authenticate, prepare
        self.authorize_access = authorize_access
        self.database = DomainDatabase('paper', 'reader_translation', DDL)

    def _actor(self, context):
        actor = self.authenticate(context)
        if not isinstance(actor, str) or not actor or len(actor) > 512:
            raise PermissionError('authenticated principal required')
        return actor

    def _authorize(self, context, actor, payload):
        access = payload['access']
        if access['kind'] == 'private' and access['actor'] != actor:
            raise PermissionError('private translation')
        self.authorize_access(context, payload)

    def request_verified(self, context, *, operation_id, request, refresh=False):
        raise ValueError('Verified subscription translation experiment is permanently cancelled')

    def request(self, context, *, operation_id, request, refresh=False, lineage_id=""):
        actor = self._actor(context)
        if not isinstance(operation_id, str) or not 1 <= len(operation_id) <= 128 or type(refresh) is not bool:
            raise ValueError('invalid operation or refresh')
        # prepare resolves actual model/settings, exact sent prompt/context and server-approved access.
        payload = json.loads(_canonical(self.prepare(context, request)))
        if set(payload) != FIELDS or not isinstance(payload['text'], str) or not payload['text']:
            raise ValueError('complete translation descriptor required')
        for name in ('source_language', 'target_language'):
            if not isinstance(payload[name], str) or not payload[name]: raise ValueError('language required')
        if any(not isinstance(payload[name], dict) for name in ('model', 'prompt', 'terminology', 'context', 'access')):
            raise ValueError('resolved settings required')
        if not {'service', 'model', 'settings', 'revision'} <= set(payload['model']) or not {'version', 'system'} <= set(payload['prompt']) or not {'version', 'terms'} <= set(payload['terminology']):
            raise ValueError('actual model configuration and versioned prompt/terms required')
        access = payload['access']
        if access.get('kind') == 'private':
            payload['access'] = {'kind': 'private', 'actor': actor}
        elif access.get('kind') != 'shared' or not isinstance(access.get('scope'), str) or not access['scope']:
            raise ValueError('server-approved access scope required')
        self._authorize(context, actor, payload)
        raw = _canonical(payload)
        key = hashlib.sha256(raw.encode()).hexdigest()
        digest = hashlib.sha256((raw + json.dumps(refresh)).encode()).hexdigest()
        with self.database.transaction(key='operation:' + actor + ':' + operation_id) as db:
            old = db.execute('SELECT digest,task_id FROM reader_translation_operations WHERE actor=%s AND operation_id=%s', (actor, operation_id)).fetchone()
            if old:
                if old[0] != digest: raise Conflict('operation reused with changed request')
                task_id, cache = old[1], 'operation'
            else:
                db.execute('INSERT INTO reader_translation_keys(cache_key) VALUES (%s) ON CONFLICT DO NOTHING', (key,))
                success, active = db.execute('SELECT successful_task,active_task FROM reader_translation_keys WHERE cache_key=%s FOR UPDATE', (key,)).fetchone()
                if active:
                    active_row = db.execute(f"SELECT state FROM {job_records.tasks()} WHERE kind='paper-translation' AND task_id=%s",
                                            (active,)).fetchone()
                    if not active_row:
                        raise RuntimeError("Translation cache points to a missing task")
                    if active_row[0] in {"failed", "cancelled", "succeeded"}:
                        db.execute("UPDATE reader_translation_keys SET active_task=NULL WHERE cache_key=%s", (key,))
                        active = None
                if success and not refresh:
                    task_id, cache = success, 'hit'
                elif active:
                    task_id, cache = active, 'inflight'
                else:
                    task_id, cache = secrets.token_hex(16), 'miss'
                    facts = {"actor": actor, "descriptor": payload}
                    if lineage_id:
                        facts["lineage_id"] = lineage_id
                    document = payload["context"].get("document") or {}
                    enqueue("translation", task_id, facts, connection=db,
                            subject=document.get("paper_id", ""), actor=actor)
                    db.execute("INSERT INTO reader_translation_tasks(task_id,cache_key,publication_mode) VALUES (%s,%s,'legacy')",
                               (task_id, key))
                    db.execute('UPDATE reader_translation_keys SET active_task=%s WHERE cache_key=%s', (task_id, key))
                db.execute('INSERT INTO reader_translation_operations VALUES (%s,%s,%s,%s)', (actor, operation_id, digest, task_id))
        return {**self.get(context, task_id), 'cache': cache}

    def get(self, context, task_id):
        actor = self._actor(context)
        with self.database.read() as db:
            row = db.execute(f"""SELECT t.payload->'descriptor',
                CASE WHEN t.state='queued' AND coalesce(t.progress->>'phase','new') <> 'new'
                     THEN 'running' ELSE t.state END AS status,r.result,t.last_error,r.outcome
                FROM reader_translation_tasks r JOIN {job_records.tasks()} t
                ON t.kind='paper-translation' AND t.task_id=r.task_id WHERE r.task_id=%s""", (task_id,)).fetchone()
        if not row: raise KeyError('translation task missing')
        self._authorize(context, actor, row[0])
        value = dict(task_id=task_id, status=('running' if row[1] == 'expiring' else row[1]), text=row[2], error=row[3] or None)
        if row[4] is not None: value['outcome'] = row[4]
        return value

    def descriptor(self, context, task_id):
        self.get(context, task_id)
        with self.database.read() as db:
            return db.execute(f"SELECT payload->'descriptor' FROM {job_records.tasks()} WHERE kind='paper-translation' AND task_id=%s", (task_id,)).fetchone()[0]

    def claim(self, context, task_id, *, lease_seconds=60):
        self._execution_owner(context, task_id)
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600: raise ValueError('invalid lease')
        attempt = current_attempt()
        with self.database.transaction() as db:
            if attempt is None:
                attempt = job_records.claim_now(db, "paper-translation", task_id, lease_seconds)
            elif (attempt["kind"], attempt["task_id"]) != ("paper-translation", task_id):
                raise Conflict("Wrong translation attempt")
            if attempt:
                job_records.lock_attempt(db, attempt)
                descriptor = self.descriptor(context, task_id)
                return attempt, descriptor
        return None

    def finish(self, context, task_id, token, *, result=None, error=None, outcome=None):
        self._execution_owner(context, task_id)
        if error is None and (not isinstance(result, str) or not result or len(result.encode()) > 256 * 1024):
            raise ValueError('bounded successful translation required')
        with self.database.transaction() as db:
            key, mode = db.execute('SELECT cache_key,publication_mode FROM reader_translation_tasks WHERE task_id=%s', (task_id,)).fetchone()
            if mode == 'verified' and error is None:
                raise ValueError('Verified subscription translation experiment is permanently cancelled')
            # Use the same lock order as request: key before task.
            db.execute('SELECT cache_key FROM reader_translation_keys WHERE cache_key=%s FOR UPDATE', (key,))
            from .job_ownership import OwnershipLost
            try:
                job_records.lock_attempt(db, token)
            except OwnershipLost as exc:
                raise Conflict('expired or superseded lease') from exc
            if token["kind"] != "paper-translation" or token["task_id"] != task_id:
                raise Conflict("wrong translation lease")
            cancelled = ((outcome or {}).get("error") or {}).get("code") == "cancelled"
            job_records.change(db, "translation", task_id, {
                "status": "cancelled" if cancelled else "error" if error is not None else "done",
                "error": (outcome or {}).get("error", {}).get("message", "translation execution failed") if error else ""})
            db.execute(f"UPDATE {job_records.tasks()} SET result_ref=%s WHERE kind='paper-translation' AND task_id=%s",
                       (Jsonb({"translation_id":task_id}), task_id))
            db.execute("UPDATE reader_translation_tasks SET result=%s,outcome=%s WHERE task_id=%s",
                       (None if error is not None else result, Jsonb(outcome) if outcome is not None else None, task_id))
            db.execute('UPDATE reader_translation_keys SET active_task=NULL WHERE cache_key=%s AND active_task=%s', (key, task_id))
            if error is None:
                db.execute('UPDATE reader_translation_keys SET successful_task=%s WHERE cache_key=%s', (task_id, key))
        return self.get(context, task_id)

    def _execution_owner(self, context, task_id):
        self.get(context, task_id)
        with self.database.read() as db:
            actor = db.execute(f"SELECT actor FROM {job_records.tasks()} WHERE kind='paper-translation' AND task_id=%s", (task_id,)).fetchone()[0]
        if actor != self._actor(context):
            raise PermissionError('task execution must use its original authenticated requester')
