"""Opt-in Weixin reminders; Mailbox alone owns unread and pending-question truth."""
from __future__ import annotations

import json
import hashlib
import time

from uuid import uuid4

from management_common.tasks import store as tasks
from management_common.state import reads
from . import notification_retry as retry
from management_common.backoff import delay_at
from .router_store import now_iso
from .weixin_store import WeixinStore, chat_key

# Mailbox categories that are watched and reminded about.
CATEGORIES = ('mention', 'question')
# How question reminders are pushed; 'each' is the original one-per-question behavior.
QUESTION_MODES = ('each', 'digest', 'off')
DIGEST_SECONDS = 1800
# Platform failure notices (business_ref lineage-failure:*) forwarded as proactive messages.
LINEAGE_FAILURE_PREFIX = 'lineage-failure:'
DDL = """
CREATE TABLE IF NOT EXISTS notification_preferences (
 portal_actor TEXT NOT NULL, category TEXT NOT NULL,
 enabled BOOLEAN NOT NULL DEFAULT FALSE, enabled_at TIMESTAMPTZ,
 baseline_ready BOOLEAN NOT NULL DEFAULT FALSE,
 mode TEXT NOT NULL DEFAULT '',
 PRIMARY KEY(portal_actor,category)
);
CREATE TABLE IF NOT EXISTS notification_deliveries (
 key TEXT PRIMARY KEY, portal_actor TEXT NOT NULL, category TEXT NOT NULL,
 source_resident_id TEXT NOT NULL DEFAULT '', source_message_id TEXT NOT NULL,
 chatroom_id TEXT NOT NULL DEFAULT '', status TEXT NOT NULL,
 discovered_at DOUBLE PRECISION NOT NULL, sent_at TIMESTAMPTZ,
 invalid_reason TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS notification_pending ON notification_deliveries(portal_actor,status,discovered_at);
"""


def candidates(actor, snapshot):
    """Missing fields are unsupported, never an empty, authoritative category."""
    if not isinstance(snapshot, dict) or any(snapshot.get(k) for k in ('next_cursor', 'next_page_token', 'has_more', 'truncated', 'incomplete')):
        raise ValueError('Incomplete Mailbox snapshot')
    result = {}
    if 'items' in snapshot:
        if not isinstance(snapshot['items'], list):
            raise ValueError('Invalid Mailbox items')
        mentions = {}
        for item in snapshot['items']:
            if item.get('kind') != 'chatroom':
                continue
            for mention in item.get('unread_mentions') or []:
                room, message = item.get('chatroom_id'), mention.get('message_id')
                if not room or not message:
                    raise ValueError('Invalid Mailbox mention identity')
                key = f'{actor}:mention:{room}:{message}'
                mentions[key] = dict(category='mention', chatroom_id=room, source_message_id=message,
                                     ordinal=mention.get('ordinal'), title=item.get('title') or '聊天室')
        result['mention'] = mentions
    if 'pending_requests' in snapshot:
        if not isinstance(snapshot['pending_requests'], list):
            raise ValueError('Invalid Mailbox pending requests')
        questions = {}
        for item in snapshot['pending_requests']:
            resident, message = item.get('source_resident_id'), item.get('source_message_id')
            if not resident or not message:
                raise ValueError('Invalid Mailbox question identity')
            questions[f'{actor}:question:{resident}:{message}'] = dict(
                category='question', source_resident_id=resident, source_message_id=message,
                resident_id=item.get('resident_id') or resident,
                message_id=item.get('message_id') or message, kind=item.get('kind'),
                title=item.get('title') or item.get('resident_title') or '', created_at=item.get('created_at'))
        result['question'] = questions
    return result


# Mailbox reads cut off by a SocietyService/Web restart come back as a 500 whose
# outcome is unknown. Reads have no side effects, so they share the quiet retry
# of an unavailable owner; a failure that persists is still reported.
_RESTART_READS = ('GetMailbox', 'WatchMailbox')


def transient_read_failure(exc):
    code = getattr(exc, 'code', '')
    if code == 'instruction.owner_unavailable':
        return True
    return (code == 'instruction.failed' and getattr(exc, 'commit_state', '') == 'unknown'
            and getattr(exc, 'telepus_instruction', '') in _RESTART_READS)


class Notifications:
    """All methods run under the existing per-user Weixin lock unless documented."""
    def __init__(self, router_store, portal=None, *, clock=time.time):
        self.router = router_store
        self.store = WeixinStore(router_store)
        self.portal = portal
        self.clock = clock
        # Only the discovery callback may reuse this short-lived, complete read.
        # Nothing here survives a process restart or goes into the bridge DB.
        self._snapshots = {}

    def _discard_transient(self, actor):
        """Retire local watch state even when another process changed settings."""
        self._snapshots.pop(actor, None)

    def _rows(self, actor):
        self.router.init_schema()
        with self.router.connect() as c:
            return {r['category']: dict(r) for r in c.execute(
                'SELECT category,enabled,mode FROM notification_preferences WHERE portal_actor=?', (actor,)).fetchall()}

    def preferences(self, actor):
        """Which Mailbox categories are watched (question is on for each and digest)."""
        rows = self._rows(actor)
        return {category: bool((rows.get(category) or {}).get('enabled')) for category in CATEGORIES}

    def settings_view(self, actor):
        """The user-facing settings: mention on/off, question each/digest/off, lineage_failure on/off."""
        rows = self._rows(actor)
        question = rows.get('question') or {}
        failure = rows.get('lineage_failure')
        return {'mention': bool((rows.get('mention') or {}).get('enabled')),
                'question': (question.get('mode') or 'each') if question.get('enabled') else 'off',
                'lineage_failure': True if failure is None else bool(failure['enabled'])}

    def question_mode(self, actor):
        return self.settings_view(actor)['question']

    def forwards_lineage_failure(self, actor):
        return self.settings_view(actor)['lineage_failure']

    def update(self, actor, **changes):
        """Apply mention (bool), question (each/digest/off; booleans mean each/off) and lineage_failure (bool)."""
        self._discard_transient(actor)
        if set(changes) - {'mention', 'question', 'lineage_failure'}:
            raise ValueError('提醒设置只有 mention、question、lineage_failure')
        question = changes.pop('question', None)
        failure = changes.pop('lineage_failure', None)
        if question is True or question is False:
            question = 'each' if question else 'off'
        if (question is not None and question not in QUESTION_MODES) or (failure is not None and type(failure) is not bool) \
                or any(type(v) is not bool for v in changes.values()):
            raise ValueError('mention、lineage_failure 为布尔值，question 为 each、digest 或 off')
        if question is not None:
            changes['question'] = question != 'off'
        account = self.store.account(actor)
        if any(changes.values()) and (not account or account['status'] != 'active'):
            raise ValueError('请先绑定微信，再开启提醒')
        old = self.preferences(actor)
        enabling = {category for category, enabled in changes.items() if enabled and not old[category]}
        # Capture the baseline before acknowledging the switch. A read failure must
        # leave every preference unchanged; unsupported categories remain deferred.
        current = self.snapshot(actor) if enabling else {}
        with self.router.transaction() as c:
            for category, enabled in changes.items():
                if old[category] == enabled:
                    continue
                c.execute('INSERT INTO notification_preferences(portal_actor,category,enabled,enabled_at,baseline_ready) '
                          'VALUES(?,?,?,?,FALSE) ON CONFLICT(portal_actor,category) DO UPDATE SET '
                          'enabled=excluded.enabled,enabled_at=excluded.enabled_at,baseline_ready=FALSE',
                          (actor, category, enabled, now_iso()))
                c.execute("DELETE FROM notification_deliveries WHERE portal_actor=? AND category=? AND status!='sent'",
                          (actor, category))
            self._reconcile(c, actor, {category: current[category] for category in enabling if category in current})
            if question is not None:
                c.execute("INSERT INTO notification_preferences(portal_actor,category,enabled,mode) VALUES(?,'question',?,?) "
                          "ON CONFLICT(portal_actor,category) DO UPDATE SET mode=excluded.mode",
                          (actor, question != 'off', '' if question == 'off' else question))
            if failure is not None:
                c.execute("INSERT INTO notification_preferences(portal_actor,category,enabled,enabled_at,baseline_ready) "
                          "VALUES(?,'lineage_failure',?,?,TRUE) ON CONFLICT(portal_actor,category) DO UPDATE SET "
                          "enabled=excluded.enabled,enabled_at=excluded.enabled_at", (actor, failure, now_iso()))
            retry.reset(c.raw, actor)
            reads.forget_conversation(c.raw, self.watch_key(actor))
            if any(self.preferences(actor).values()):
                reads.merge_data(c.raw, actor, self.watch_key(actor), {"generation": uuid4().hex})
        return self.settings_view(actor)

    def clear(self, actor):
        self._discard_transient(actor)
        with self.router.connect() as c:
            c.execute('DELETE FROM notification_preferences WHERE portal_actor=?', (actor,))
            c.execute('DELETE FROM meta WHERE key=?', ('notification-digest:' + actor,))
            c.execute('DELETE FROM notification_deliveries WHERE portal_actor=?', (actor,))
            retry.reset(c.raw, actor)
            reads.forget_conversation(c.raw, self.watch_key(actor))
            from . import outbound_tasks as outbound
            outbound.tasks.record(c.raw, outbound.WEIXIN, match=outbound.tasks.Match(actor=actor, states=outbound.tasks.OPEN_STATES, payload_contains={"item": {"notification_actor": actor}}), cancelled_at=outbound.tasks.NOW,
                                  values={"next_attempt_at": outbound.tasks.NOW}, touch=False)

    def card_sent(self, actor, source):
        resident, message = source.get('resident_id'), source.get('message_id')
        if not resident or not message:
            return
        with self.router.connect() as c:
            c.execute("INSERT INTO notification_deliveries(key,portal_actor,category,source_resident_id,source_message_id,"
                      "status,discovered_at,sent_at,invalid_reason) VALUES(?,?,'question',?,?,'sent',?,?,'card') "
                      "ON CONFLICT(key) DO UPDATE SET status='sent',sent_at=excluded.sent_at,invalid_reason='card'",
                      (f'{actor}:question:{resident}:{message}', actor, resident, message, self.clock(), now_iso()))

    def snapshot(self, actor):
        if self.portal is None:
            from .portal_client import PortalClient
            self.portal = PortalClient(channel='weixin')
        return candidates(actor, self.portal.call(actor, 'GetMailbox', {'user_id': actor}))

    def reconcile(self, actor, current):
        """Only successful, supported category snapshots may change durable state."""
        with self.router.connect() as c:
            self._reconcile(c, actor, current)

    def _reconcile(self, c, actor, current):
        """Also used by update so the switch and its baseline commit together."""
        prefs = c.execute('SELECT * FROM notification_preferences WHERE portal_actor=? AND enabled=TRUE', (actor,)).fetchall()
        for pref in prefs:
            category = pref['category']
            if category not in current:
                continue
            entries = current[category]
            known = {row['key'] for row in c.execute(
                'SELECT key FROM notification_deliveries WHERE portal_actor=? AND category=? AND key=ANY(?)',
                (actor, category, list(entries))).fetchall()} if entries else set()
            for key in entries.keys() - known:
                item = entries[key]
                c.execute('INSERT INTO notification_deliveries(key,portal_actor,category,source_resident_id,source_message_id,'
                          'chatroom_id,status,discovered_at) VALUES(?,?,?,?,?,?,?,?) ON CONFLICT DO NOTHING',
                          (key, actor, category, item.get('source_resident_id', ''), item['source_message_id'],
                           item.get('chatroom_id', ''), 'pending' if pref['baseline_ready'] else 'baseline', self.clock()))
            rows = c.execute("SELECT key FROM notification_deliveries WHERE portal_actor=? AND category=? AND status='pending'",
                             (actor, category)).fetchall()
            for row in rows:
                if row['key'] not in entries:
                    c.execute("UPDATE notification_deliveries SET status='invalid',invalid_reason='absent' WHERE key=?", (row['key'],))
            c.execute('UPDATE notification_preferences SET baseline_ready=TRUE WHERE portal_actor=? AND category=? AND baseline_ready=FALSE', (actor, category))

    def pending(self, actor):
        with self.router.connect() as c:
            return [dict(r) for r in c.execute("SELECT d.* FROM notification_deliveries d JOIN notification_preferences p "
                "ON p.portal_actor=d.portal_actor AND p.category=d.category WHERE d.portal_actor=? AND p.enabled=TRUE "
                "AND d.status='pending' ORDER BY d.discovered_at,d.key", (actor,)).fetchall()]

    @staticmethod
    def watch_key(actor):
        return "telepus:watch:" + reads.actor_key(actor)

    def scan(self, actor, *, on_pending=None, retry_id=None):
        """One long watch/read pass; return the retry delay, or None when disabled."""
        # Network wait is outside the send lock. Settings/binding are re-read inside it.
        if not any(self.preferences(actor).values()):
            self._discard_transient(actor)
            return
        key = self.watch_key(actor)
        with self.router.connect() as c:
            state = reads.read_data(c.raw, actor, key)
            pending_retry = retry.active(c.raw, actor)
        if retry_id and (not pending_retry or pending_retry["task_id"] != retry_id):
            return
        if pending_retry and not retry_id:
            # A retry worker owns recovery. A live subscription never bypasses its backoff.
            return max(1, min(300, pending_retry["next_attempt_at"].timestamp() - self.clock()))
        try:
            # Obtain a durable boundary before loading the snapshot. Changes during
            # the load remain visible after that cursor, including after restart.
            batch = self.portal.first_batch(actor, 'WatchMailbox', {
                'user_id': actor, 'after_cursor': state.get('cursor', ''), 'timeout_seconds': 1 if retry_id else 25})
            watch = batch[-1] if batch else {}
            current = None
            if not state.get('cursor') or watch.get('keys') or watch.get('snapshot_required'):
                current = self.snapshot(actor)
                digest = hashlib.sha256(json.dumps(current, sort_keys=True).encode()).hexdigest()
                snapshot_completed = self.clock()
            with self.store.lock(actor, blocking=False) as acquired:
                if not acquired:
                    return 1
                account = self.store.account(actor)
                if not account or account['status'] != 'active' or not any(self.preferences(actor).values()):
                    self._discard_transient(actor)
                    return
                # A concurrent settings reset or another watcher invalidates this read.
                with self.router.transaction() as c:
                    if reads.read_data(c.raw, actor, key) != state:
                        return 1
                    if retry_id and not self._owns_retry(c, retry_id):
                        return
                    boundary = dict(state)
                    if current is not None and digest != state.get("digest"):
                        self._reconcile(c, actor, current)
                        boundary["digest"] = digest
                    boundary["cursor"] = watch.get("cursor", state.get("cursor", ""))
                    reads.merge_data(c.raw, actor, key, boundary)
                    pending = bool(self.pending(actor))
                    if pending:
                        self.store.enqueue(chat_key(account['ilink_bot_id']), {'notification_actor': actor})
                        if on_pending is not None and current is not None:
                            self._snapshots[actor] = (snapshot_completed, current)
                    if retry_id:
                        tasks.record(c.raw, retry.KIND, retry_id, terminal="succeeded")
                state = boundary
            if pending and on_pending is not None:
                try:
                    on_pending(actor)
                finally:
                    self._snapshots.pop(actor, None)
            return None if retry_id else 0
        except Exception as exc:
            # No response, exception text, content, credentials or DSN in logs/audit.
            with self.store.lock(actor, blocking=False) as acquired:
                if not acquired:
                    return 1
                if any(self.preferences(actor).values()):
                    with self.router.transaction() as c:
                        if reads.read_data(c.raw, actor, key) != state:
                            return 1
                        if retry_id and not self._owns_retry(c, retry_id):
                            return
                        previous = retry.active(c.raw, actor)
                        if previous and not retry_id:
                            return 1
                        failures = min((previous["progress"].get("failures", 0) if previous else 0) + 1, 7)
                        delay = delay_at(1, 300, failures)
                        retry.defer(c.raw, actor, failures, self.clock() + delay, previous)
                    transient = transient_read_failure(exc)
                    if (not transient and failures == 1) or (transient and failures == 4):
                        self.diagnostic(actor, exc)
                    return delay
                self._discard_transient(actor)

    @staticmethod
    def _owns_retry(c, task_id):
        attempt = tasks.current_attempt()
        return (attempt is not None and (attempt["kind"], attempt["task_id"]) == (retry.KIND, task_id)
                and tasks.lock_attempt(c.raw, attempt, state="running", unexpired=True, uncancelled=True))

    @staticmethod
    def diagnostic(actor, error):
        import sys
        code = getattr(error, 'code', '')
        safe_code = code if isinstance(code, str) and code.startswith('instruction.') and code.replace('.', '').replace('_', '').isalnum() else ''
        instruction = getattr(error, 'telepus_instruction', '')
        instruction = instruction if isinstance(instruction, str) and instruction.isalnum() else ''
        # Structured fields only: error messages may echo upstream or user text.
        details = getattr(error, 'details', None)
        keys = ','.join(sorted(str(k) for k in details if str(k).replace('_', '').isalnum())[:8]) if isinstance(details, dict) else ''
        status = getattr(error, 'http_status', None)
        commit = getattr(error, 'commit_state', '')
        print(f'Telepus notification actor={actor} instruction={instruction} error_type={type(error).__name__} '
              f'code={safe_code} retryable={bool(getattr(error, "retryable", False))} '
              f'commit_state={commit if isinstance(commit, str) and commit.replace("_", "").isalnum() else ""} '
              f'http_status={status if isinstance(status, int) else ""} detail_keys={keys}', file=sys.stderr, flush=True)

    def has_ready(self, actor):
        """Revalidate pending reminders without reading their sources (pause notice)."""
        if not any(self.preferences(actor).values()):
            return False
        cached = self._snapshots.pop(actor, None)
        reused = cached is not None and 0 <= self.clock() - cached[0] < 2
        current = cached[1] if reused else self.snapshot(actor)
        self.reconcile(actor, current)
        ready = [r for r in self.pending(actor) if r['category'] in current and r['key'] in current[r['category']]]
        return bool(self._digest_split(actor, ready)[0] or self._digest_due(actor, ready))

    def _digest_split(self, actor, ready):
        """(reminders sent one by one or in a summary, questions waiting for the digest)."""
        if self.question_mode(actor) != 'digest':
            return ready, []
        return [r for r in ready if r['category'] != 'question'], [r for r in ready if r['category'] == 'question']

    def _digest_due(self, actor, ready):
        questions = self._digest_split(actor, ready)[1]
        last = self.router.get_meta('notification-digest:' + actor, '')
        due = not last or self.clock() - float(last) >= DIGEST_SECONDS
        return questions if questions and due else []

    def _digest(self, actor, current, rows):
        """One count-only summary of pending questions, by Resident; quoting it only points to Portal."""
        from .mention_reply import fingerprint
        counts = {}
        for row in rows:
            item = current['question'][row['key']]
            resident = item['resident_id']
            if resident not in counts:
                title = item.get('title') or ''
                if not title:
                    try:
                        title = self.portal.resident(actor, resident).get('title') or resident
                    except Exception as exc:
                        self.diagnostic(actor, exc)
                        title = resident
                counts[resident] = [' '.join(str(title).split()).replace('*', ''), 0]
            counts[resident][1] += 1
        text = (f'❓ {len(rows)} 个问题在等你：' + '、'.join(f'{title} {n}' for title, n in counts.values())
                + '（回 Portal 回答）')
        return {'keys': [r['key'] for r in rows], 'text': text, 'summary': True,
                'fingerprints': sorted({fingerprint(text)} - {''}), 'digest_actor': actor}

    def prepare(self, actor, available=1):
        """Revalidate immediately before sending; return None to retain the queue."""
        if not any(self.preferences(actor).values()):
            return []
        cached = self._snapshots.pop(actor, None)
        age = self.clock() - cached[0] if cached else None
        reused = cached is not None and 0 <= age < 2
        current = cached[1] if reused else self.snapshot(actor)
        self.reconcile(actor, current)
        rows = self.pending(actor)
        ready = [r for r in rows if r['category'] in current and r['key'] in current[r['category']]]
        digest_rows = self._digest_due(actor, ready)
        ready = self._digest_split(actor, ready)[0]
        digest = [self._digest(actor, current, digest_rows)] if digest_rows else []
        if not ready:
            # Questions held for the next digest keep the queue open.
            return digest or (None if rows else [])
        available = max(1, available - len(digest))
        from .weixin_format import notification_text, without_links
        from .mention_reply import enrich, fingerprint
        from .question_reminder import read_questions
        keys = [r['key'] for r in ready[:5]]
        items = [current[r['category']][r['key']] for r in ready[:5]]
        items = [enrich(self.portal, actor, item) if item['category'] == 'mention'
                 else read_questions(self.portal, actor, item) for item in items]
        titles = {}
        for item in items[:5]:
            if item['category'] == 'question' and not item['title']:
                resident = item['resident_id']
                if resident not in titles:
                    try:
                        titles[resident] = self.portal.resident(actor, resident).get('title') or resident
                    except Exception as exc:
                        self.diagnostic(actor, exc)
                        titles[resident] = resident
                item['title'] = titles[resident]
        individual = len(ready) <= 3 and available >= len(ready)
        groups = [([key], [item]) for key, item in zip(keys, items)] if individual else [(keys, items)]
        prepared = []
        for group_keys, group_items in groups:
            text = notification_text(group_items, total=1 if individual else len(ready), summary=not individual)
            hashes = {fingerprint(text)}
            if individual and group_items[0]['category'] == 'mention':
                hashes.add(fingerprint(without_links(group_items[0]['excerpt'])))
            blocked = not individual or any(item['category'] == 'question' and len(item['questions']) > 3 for item in group_items)
            prepared.append({'keys': group_keys, 'text': text, 'summary': blocked,
                             'fingerprints': sorted(hashes - {''})})
        return prepared + digest

    def sent(self, group, external_id):
        with self.router.connect() as c:
            for key in group['keys']:
                c.execute("UPDATE notification_deliveries SET status='sent',sent_at=?,external_message_id=?,"
                          "quote_fingerprints=?::jsonb,is_summary=? WHERE key=? AND status='pending'",
                          (now_iso(), str(external_id or ''), json.dumps(group['fingerprints']), group['summary'], key))
        if group.get('digest_actor'):
            self.router.set_meta('notification-digest:' + group['digest_actor'], str(self.clock()))

    def quoted(self, actor, quote):
        from .mention_reply import fingerprint
        from .weixin_quote import quote_excerpt, quote_id
        external, excerpt = quote_id(quote), quote_excerpt(quote)
        with self.router.connect() as c:
            base = "SELECT * FROM notification_deliveries WHERE portal_actor=? AND status='sent' "
            rows = c.execute(base + 'AND external_message_id=?', (actor, str(external))).fetchall() if external else []
            if not rows and fingerprint(excerpt):
                rows = c.execute(base + 'AND quote_fingerprints @> ?::jsonb',
                                 (actor, json.dumps([fingerprint(excerpt)]))).fetchall()
            if rows and all(row['is_summary'] for row in rows):
                return dict(rows[0])
            return dict(rows[0]) if len(rows) == 1 else None


def settings(caller, user_id='', changes=None):
    """Shared Web/Watchboard authorization boundary; unrelated readers cannot mutate."""
    from .weixin_binding import WeixinBinding
    binding = WeixinBinding()
    actor = binding.target(caller, user_id)
    notifications = Notifications(binding.store.router)
    with binding.store.lock(actor):
        return notifications.settings_view(actor) if changes is None else notifications.update(actor, **changes)
