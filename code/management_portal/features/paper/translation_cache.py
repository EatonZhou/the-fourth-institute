"""Translation cache and fenced task state; execution belongs to the service."""
from management_common.tasks import store as task_store

import hashlib
import json
import secrets

from psycopg.types.json import Jsonb
from management_common.domain_database import DomainDatabase
from management_common.tasks.attempts import current_attempt
from . import job_records
from .task_admission import enqueue
from management_portal.features.paper.reader_annotations import _canonical, Conflict

DDL = '''
CREATE TABLE IF NOT EXISTS reader_translation_tasks (
 task_id TEXT PRIMARY KEY, cache_key TEXT NOT NULL, result TEXT, outcome JSONB);
CREATE INDEX IF NOT EXISTS translation_cache_key ON reader_translation_tasks(cache_key);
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
        with self.database.transaction(key='cache:' + key) as db:
            row = db.execute(f"""SELECT t.task_id,t.ended_at IS NULL AS active
                        FROM reader_translation_tasks r JOIN {job_records.tasks()} t
                        ON t.kind='paper-translation' AND t.task_id=r.task_id
                        WHERE r.cache_key=%s AND (t.ended_at IS NULL OR
                            (NOT %s AND t.state='succeeded' AND r.result IS NOT NULL))
                        ORDER BY t.ended_at DESC NULLS LAST,t.task_id LIMIT 1""", (key, refresh)).fetchone()
            if row:
                task_id, cache = row[0], 'inflight' if row[1] else 'hit'
            else:
                task_id, cache = secrets.token_hex(16), 'miss'
                facts = {"actor": actor, "descriptor": payload, "cache_key": key}
                if lineage_id:
                    facts["lineage_id"] = lineage_id
                document = payload["context"].get("document") or {}
                enqueue("translation", task_id, facts, connection=db,
                        subject=document.get("paper_id") or document.get("article_id", ""), actor=actor)
                task_store.record(db, "paper-translation", task_id, values={"merge_key": key}, touch=False)
                db.execute("INSERT INTO reader_translation_tasks(task_id,cache_key) VALUES (%s,%s)", (task_id,key))
        return {**self.get(context, task_id), 'cache': cache}

    def _read(self, context, task_id, *, execution_owner=False):
        """Check the descriptor and requester against the same task snapshot."""
        actor = self._actor(context)
        with self.database.read() as db:
            row = db.execute(f"""SELECT t.payload->'descriptor',
                CASE WHEN t.state='queued' AND t.progress->'submitted' = 'true'::jsonb
                     THEN 'running' ELSE t.state END AS status,r.result,t.last_error,r.outcome,
                     t.actor,t.cancel_requested_at IS NOT NULL AS cancelling
                FROM reader_translation_tasks r JOIN {job_records.tasks()} t
                ON t.kind='paper-translation' AND t.task_id=r.task_id WHERE r.task_id=%s""", (task_id,)).fetchone()
        if not row: raise KeyError('translation task missing')
        self._authorize(context, actor, row[0])
        if execution_owner and actor != row[5]:
            raise PermissionError('task execution must use its original authenticated requester')
        value = dict(task_id=task_id, status=('running' if row[1] == 'expiring' else row[1]), text=row[2], error=row[3] or None)
        if row[4] is not None: value['outcome'] = row[4]
        return value, row[0], row[6]

    def get(self, context, task_id):
        return self._read(context, task_id)[0]

    def stopped(self, context, task_id):
        value, _, cancelling = self._read(context, task_id, execution_owner=True)
        return cancelling or value['status'] in {'succeeded', 'failed', 'cancelled'}

    def descriptor(self, context, task_id):
        return self._read(context, task_id)[1]

    def claim(self, context, task_id, *, lease_seconds=60):
        _, descriptor, _ = self._read(context, task_id, execution_owner=True)
        if type(lease_seconds) is not int or not 1 <= lease_seconds <= 3600: raise ValueError('invalid lease')
        attempt = current_attempt()
        with self.database.transaction() as db:
            if attempt is None:
                attempt = job_records.claim_now(db, "paper-translation", task_id, lease_seconds)
            elif (attempt["kind"], attempt["task_id"]) != ("paper-translation", task_id):
                raise Conflict("Wrong translation attempt")
            if attempt:
                job_records.lock_attempt(db, attempt)
                return attempt, descriptor
        return None

    def finish(self, context, task_id, token, *, result=None, error=None, outcome=None):
        self._read(context, task_id, execution_owner=True)
        if error is None and (not isinstance(result, str) or not result or len(result.encode()) > 256 * 1024):
            raise ValueError('bounded successful translation required')
        with self.database.transaction() as db:
            try:
                job_records.lock_attempt(db, token)
            except job_records.OwnershipLost as exc:
                raise Conflict('expired or superseded lease') from exc
            if token["kind"] != "paper-translation" or token["task_id"] != task_id:
                raise Conflict("wrong translation lease")
            cancelled = ((outcome or {}).get("error") or {}).get("code") == "cancelled"
            job_records.change(db, "translation", task_id, {
                "status": "cancelled" if cancelled else "error" if error is not None else "done",
                "error": (outcome or {}).get("error", {}).get("message", "translation execution failed") if error else ""})
            task_store.record(db, "paper-translation", task_id, values={"result_ref": {"translation_id": task_id}}, touch=False)
            db.execute("UPDATE reader_translation_tasks SET result=%s,outcome=%s WHERE task_id=%s",
                       (None if error is not None else result, Jsonb(outcome) if outcome is not None else None, task_id))
        return self.get(context, task_id)

    def require_execution_owner(self, context, task_id):
        return self._read(context, task_id, execution_owner=True)[0]
