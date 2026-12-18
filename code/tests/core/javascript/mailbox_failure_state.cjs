const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const {JSDOM, VirtualConsole} = require('jsdom');
const clone = value => JSON.parse(JSON.stringify(value));
const drain = () => new Promise(resolve => setImmediate(resolve));

function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}

function mailbox(t) {
  const reads = [], saves = [], toasts = [], errors = [], invalidated = [];
  const queuedReads = [], queuedSaves = [], timers = new Map();
  let timerId = 0;
  let now = Date.parse('2026-10-15T00:00:01Z');
  class ClockDate extends Date { static now() { return now; } }
  const schedule = callback => { timers.set(++timerId, callback); return timerId; };
  const clear = id => timers.delete(id);
  const virtualConsole = new VirtualConsole();
  virtualConsole.on('jsdomError', error => errors.push(error.message));
  const dom = new JSDOM('<!doctype html><body></body>', {
    url:'https://mailbox.fixture.invalid/', runScripts:'outside-only', pretendToBeVisual:true, virtualConsole,
  });
  const {window} = dom;
  const {document} = window;
  t.after(() => { window.PortalAgentInbox?.destroy(); window.close(); });
  window.ResizeObserver = class { observe() {} disconnect() {} };
  // Literal protocol snapshot is a separate authority, deliberately stale after
  // save. This fixture never derives a response from setReadState arguments.
  const residentSnapshot = Object.freeze({ ready: true, cursor: 1,
    viewer_state: Object.freeze({ unread: true }),
    state: Object.freeze({ status: 'idle', intake_state: 'open', queued_count: 0 }),
  });
  Object.assign(window, {
    __PORTAL_LANGUAGE__: 'zh-CN', Date: ClockDate,
    PortalEvents: { isConnected: () => true, connect() {} },
    PortalNav: { personalAssistantTarget: async () => null },
    setTimeout: schedule, clearTimeout: clear, requestAnimationFrame: schedule,
    PortalIdentity: { username: () => 'playwright', userId: async () => 'user_fixture', load: async () => ({username: 'playwright'}) },
    PortalInstructionClient: { execute(instruction, args, options) {
      if (instruction === 'SearchResources' && args.resource_type === 'mailbox_todo') return Promise.resolve({items: []});
      if (instruction === 'GetConversationIndexPage') {
        assert.ok(Object.keys(args).every(key => key === 'page_token'));
        reads.push(clone(args));
        assert.ok(queuedReads.length, 'Unexpected Mailbox request');
        return queuedReads.shift().promise;
      }
      saves.push(clone({ instruction, args, options }));
      assert.ok(queuedSaves.length, 'Unexpected save request');
      return queuedSaves.shift().promise;
    } },
    PortalUI: { toast: (...args) => toasts.push(args), formatDateTime: () => '10/15' },
  });
  for (const file of ['portal_state','portal_text','portal_translations','portal_i18n','portal_ui_primitives','portal_overlay',
    'resident_protocol','portal_refresh_coordinator','portal_conversation_store']) {
    window.eval(fixtureScript(fixtureStaticPath(file+'.js')));
  }
  window.PortalMailboxTodos = window.eval(fixtureScript(fixtureStaticPath('portal_mailbox_todos.mjs')) + '\nfixtureModule.default');
  window.PortalAgentInbox = window.eval(fixtureScript(fixtureStaticPath('portal_agent_inbox.mjs')) + '\nfixtureModule.default');
  window.PortalResidentProtocol = { ...window.PortalResidentProtocol,
      stateSnapshot: () => residentSnapshot,
      acquireStates: () => ({ load: async () => {}, destroy() {} }),
      invalidateViewerState: residentId => invalidated.push(residentId),
  };
  window.PortalAgentInbox.mount();
  const surface = document.querySelector('[data-portal-agent-inbox]');
  t.after(() => {
    assert.deepEqual(errors, []);
  });
  const get = name => {
    const slot = surface.querySelector(`[data-agent-conversation-${name}]`);
    assert.ok(slot, `Production ${name} surface must exist`);
    return slot;
  };
  return {
    store: window.PortalConversationStore, inbox: window.PortalAgentInbox, surface, reads, saves, toasts, invalidated,
    banner: () => get('error'), list: () => get('list'),
    request() { const next = deferred(); queuedReads.push(next); now += 1000; return next; },
    save() { const next = deferred(); queuedSaves.push(next); return next; },
    refresh() { get('refresh').click(); },
    readAction() {
      const card = get('list').querySelector('[data-agent-conversation-key]');
      card.dispatchEvent(new window.MouseEvent('contextmenu', {bubbles:true, cancelable:true}));
      return document.querySelector('[role="menu"] [data-agent-toggle-read]');
    },
  };
}

const key = 'resident:resident_777777777777';
const unreadEntry = { key, resident_id: 'resident_777777777777', title: '未读对话', kind: 'resident-main',
  section: 'conversation', unread: true, updated_at: '2026-10-15T00:00:00Z', read_revision: 5 };

// test_5e7d4d705fad: leaking raw errors, leaving a stale banner, or losing the
// refresh handler must fail. No layout/scroll/viewport assertion is migrated.
test('initial Mailbox failure is actionable and retry renders the recovered entries', async t => {
  const app = mailbox(t);
  const failed = app.request();
  const initial = app.inbox.refresh();
  const rejected = assert.rejects(initial, /Portal request failed/);
  await drain();
  assert.equal(app.store.snapshot().loading, true);
  failed.reject(Object.assign(new Error('Portal request failed'), { status: 500, code: 'operation.failed' }));
  await rejected;
  assert.equal(app.banner().hidden, false);
  assert.equal(app.banner().textContent, 'Mailbox 暂时无法加载，请点击右上角刷新重试。');
  assert.equal(app.list().innerHTML, '', 'No duplicate error in the list');
  assert.deepEqual(app.toasts, [], 'Initial failure must not add a raw-error toast');
  assert.doesNotMatch(app.surface.innerHTML, /Portal request failed/);
  assert.equal(app.store.snapshot().error, 'Portal request failed', 'Store retains the cause, view translates it');
  const recovered = app.request();
  app.refresh();
  await drain();
  assert.equal(app.reads.length, 2, 'Refresh binding starts a new read');
  recovered.resolve({ ready: true, content_signature: 'loaded', unread_count: 0, next_page_token: 'next',
    entries: Array.from({ length: 18 }, (_, index) => ({
      key: `resident:fixture_${index}`, title: `Conversation ${index}`, kind: 'resident-main',
      section: 'conversation', unread: false, pinned: false, updated_at: '2026-10-15T00:00:00Z', read_revision: 0,
    })),
  });
  await drain();
  assert.equal(app.store.snapshot().loading, false);
  assert.equal(app.store.snapshot().refreshing, false);
  assert.equal(app.store.snapshot().error, '');
  assert.equal(app.banner().hidden, true);
  assert.equal(app.banner().textContent, '');
  assert.equal(app.list().children.length, 18);
  assert.deepEqual(Array.from(app.list().children, row => row.dataset.agentInboxRow).sort(),
    Array.from({ length: 18 }, (_, index) => `resident:fixture_${index}`).sort());
});

// test_5a563a8c221f: omitting optimistic rendering, rollback, the user-facing
// failure, or retry must fail. Physical button activation and cross-authority reload
// wiring remain covered by the adjacent browser success case.
test('failed Mailbox read rolls back optimistic state and can be retried', async t => {
  const app = mailbox(t);
  const initial = app.request();
  const loading = app.inbox.refresh();
  await drain();
  initial.resolve({ ready: true, unread_count: 1, content_signature: '1:true', entries: [unreadEntry] });
  await loading;
  const assertUnread = unread => {
    assert.equal(app.store.entry(key).unread, unread);
    assert.equal(app.store.snapshot().unreadCount, unread ? 1 : 0);
    assert.equal(/class="portalAgentInboxUnreadDot"/.test(app.list().innerHTML), unread);
    assert.equal(/class="portalAgentInboxItem unread"/.test(app.list().innerHTML), unread);
  };
  assertUnread(true);
  const failed = app.save();
  app.readAction().click();
  assertUnread(false); // Promise still pending: optimism must precede the API result.
  assert.deepEqual(app.toasts, []);
  assert.deepEqual(app.saves[0].args, { key, unread: false });
  assert.equal(app.saves[0].instruction, 'UpdateMailboxItem');
  // The revision shown travels with the change: a newer alert refuses it.
  assert.deepEqual(app.saves[0].options.expectedVersion, { [key]: '5' });
  failed.reject(Object.assign(new Error('fixture save failed'), { code: 'instruction.failed' }));
  await drain();
  assertUnread(true);
  assert.deepEqual(app.toasts, [['未读状态保存失败，请重试。', 'error']]);
  const retry = app.save();
  app.readAction().click();
  assert.equal(app.saves.length, 2);
  assert.deepEqual(app.saves[1].args, { key, unread: false });
  assertUnread(false);
  retry.resolve({ item: { key, unread: false, read_revision: 6 } });
  await drain();
  assertUnread(false);
  // A snapshot read before the change lands afterwards: its older revision is ignored.
  const stale = app.request();
  app.refresh();
  await drain();
  assert.equal(app.reads.length, 2);
  stale.resolve({ ready: true, unread_count: 1, content_signature: '1:stale', entries: [unreadEntry] });
  await drain();
  assertUnread(false);
  assert.equal(app.store.snapshot().refreshing, false);
  // A newer alert is accepted from any source.
  const alerted = app.request();
  app.refresh();
  await drain();
  alerted.resolve({ ready: true, unread_count: 1, content_signature: '1:alerted',
    entries: [{ ...unreadEntry, read_revision: 7 }] });
  await drain();
  assertUnread(true);
  assert.deepEqual(app.toasts, [['未读状态保存失败，请重试。', 'error']], 'Successful retry emits no further failure');
});

// Page one carries every notification. One older than the oldest Resident
// loaded waits for its page instead of showing above the Residents still to load.
test('Mailbox shows entries only as far as the loaded Resident pages reach', async t => {
  const app = mailbox(t);
  const resident = (id, at) => ({ key: `resident:resident_${id}`, resident_id: `resident_${id}`, title: id,
    kind: 'resident-main', section: 'conversation', unread: false, updated_at: at, read_revision: 0 });
  const notice = (id, at) => ({ key: `lineage-notification:lineage_aaaaaaaaaaaa:${id}`, title: id,
    kind: 'lineage-notification', section: 'notification', unread: false, updated_at: at, read_revision: 0 });
  const keys = () => Array.from(app.list().children, row => row.dataset.agentInboxRow);
  const first = app.request();
  const loading = app.inbox.refresh();
  await drain();
  first.resolve({ ready: true, paged: true, unread_count: 0, content_signature: 'p1', next_page_token: 'p2', entries: [
    resident('aaaaaaaaaaaa', '2026-10-10T00:00:00Z'), notice('n1', '2026-10-09T00:00:00Z'),
    resident('bbbbbbbbbbbb', '2026-10-08T00:00:00Z'), notice('n2', '2026-10-03T00:00:00Z')] });
  await loading;
  assert.deepEqual(keys(), ['resident:resident_aaaaaaaaaaaa', 'lineage-notification:lineage_aaaaaaaaaaaa:n1',
    'resident:resident_bbbbbbbbbbbb']);
  const second = app.request();
  const more = app.store.loadMore();
  await drain();
  assert.deepEqual(app.reads.at(-1), {page_token: 'p2'});
  second.resolve({ ready: true, paged: true, unread_count: 0, content_signature: 'p2', next_page_token: '',
    entries: [resident('cccccccccccc', '2026-10-05T00:00:00Z')] });
  await more;
  await drain();
  assert.deepEqual(keys(), ['resident:resident_aaaaaaaaaaaa', 'lineage-notification:lineage_aaaaaaaaaaaa:n1',
    'resident:resident_bbbbbbbbbbbb', 'resident:resident_cccccccccccc', 'lineage-notification:lineage_aaaaaaaaaaaa:n2']);
  const notification = app.list().querySelector('[data-entry-type="notification"]');
  const view = notification.ownerDocument.defaultView;
  notification.dispatchEvent(new view.KeyboardEvent('keydown', {bubbles: true, shiftKey: true, key: 'F10'}));
  const actions = view.document.querySelectorAll('[role="menu"] [role="menuitem"]');
  assert.deepEqual([...actions].map(item => item.textContent.trim()), ['标为未读']);
  const save = app.save();
  actions[0].click();
  assert.deepEqual(app.saves[0].args, { key: keys()[1], unread: true });
  save.resolve({ item: { key: keys()[1], unread: true, read_revision: 1 } });
  await drain();

  // A new head can replace the continuation before the previous page settles.
  const replaceHead = async token => {
    const head = app.request();
    const refreshing = app.inbox.refresh();
    await drain();
    head.resolve({ ready: true, paged: true, content_signature: token, next_page_token: token,
      entries: [resident('aaaaaaaaaaaa', '2026-10-10T00:00:00Z')] });
    await refreshing;
  };
  await replaceHead('older');
  const obsolete = app.request();
  const stale = app.store.loadMore();
  await replaceHead('fresh');
  const ready = !app.store.snapshot().loadingMore;
  const page = app.request();
  const current = app.store.loadMore();
  obsolete.reject(new Error('obsolete timeout'));
  await Promise.allSettled([stale]);
  assert.deepEqual([ready, app.reads.at(-1), app.store.snapshot().error, app.store.snapshot().loadingMore],
    [true, {page_token: 'fresh'}, '', true], 'obsolete page must neither block nor settle its replacement');
  page.reject(new Error('current timeout'));
  await assert.rejects(current, /current timeout/);
  assert.equal(app.store.snapshot().error, 'current timeout');
  const retryPage = app.request();
  const retry = app.store.loadMore();
  retryPage.resolve({ ready: true, paged: true, entries: [resident('dddddddddddd', '2026-10-01T00:00:00Z')] });
  await retry;
  assert.equal(app.store.snapshot().error, '');
  assert.ok(keys().includes('resident:resident_dddddddddddd'));

  // A complete head removed the older rows. Their former boundary can
  // legitimately reappear when more conversations become visible again.
  await replaceHead('');
  assert.ok(!keys().includes('resident:resident_dddddddddddd'));
  await replaceHead('fresh');
  assert.equal(app.store.snapshot().nextPageToken, 'fresh', 'removed pages must be reachable again');
  const detached = app.request();
  const pending = app.store.loadMore();
  await replaceHead('intermediate');
  await replaceHead('fresh');
  detached.resolve({ ready: true, paged: true, entries: [resident('eeeeeeeeeeee', '2026-09-30T00:00:00Z')] });
  await pending;
  assert.equal(app.store.snapshot().nextPageToken, 'fresh');
  assert.ok(!keys().includes('resident:resident_eeeeeeeeeeee'), 'same token cannot revive a detached request');
});

test('an alert arriving while the menu is open cannot be marked read by the stale gesture', async t => {
  const app = mailbox(t);
  const initial = app.request();
  const first = app.inbox.refresh();
  initial.resolve({ ready: true, unread_count: 1, content_signature: 'shown', entries: [unreadEntry] });
  await first;
  const mark = app.readAction();
  assert.equal(mark.textContent.trim(), '标为已读');
  const next = app.request();
  const refresh = app.inbox.refresh();
  next.resolve({ready:true, unread_count:1, content_signature:'updated',
    entries:[{...unreadEntry, read_revision: 6}]});
  await refresh;
  assert.equal(app.store.entry(key).read_revision, 6);
  app.save();
  mark.click();
  assert.equal(app.saves.length, 0);
  assert.equal(app.store.entry(key).unread, true);
});

test('adding a todo submits the clicked draft once and preserves later typing', async t => {
  const app = mailbox(t);
  const web = app.surface.ownerDocument.defaultView;
  const form = app.surface.querySelector('[data-mailbox-todo-form]');
  const text = form.querySelector('textarea');
  const identity = deferred();
  web.PortalIdentity.load = () => identity.promise;
  const draft = '本周工作'.repeat(40);
  text.value = draft;
  const save = app.save();
  form.requestSubmit();
  form.requestSubmit();
  text.value = '接下来一项';
  text.dispatchEvent(new web.Event('input'));
  await drain();
  identity.resolve({username: 'playwright'});
  await drain();
  assert.equal(app.saves.length, 1);
  assert.equal(app.saves[0].args.fields.text, draft);
  save.resolve({});
  await drain();
  assert.equal(text.value, '接下来一项');
});

test('changing accounts while resolving a todo owner cancels the old submission', async t => {
  const app = mailbox(t);
  const web = app.surface.ownerDocument.defaultView;
  const form = app.surface.querySelector('[data-mailbox-todo-form]');
  const identity = deferred();
  web.PortalIdentity.userId = () => identity.promise;
  form.querySelector('textarea').value = 'previous account';
  app.save();
  form.requestSubmit();
  await drain();
  web.dispatchEvent(new web.Event('portal:identity-changed'));
  identity.resolve('user_second');
  await drain();
  assert.equal(app.saves.length, 0);
});
