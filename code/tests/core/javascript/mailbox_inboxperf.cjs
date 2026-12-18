'use strict';
const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const {join} = require('node:path');
const {JSDOM} = require('jsdom');
const tick = () => new Promise(resolve => setImmediate(resolve));

async function check() {
  const dom = new JSDOM('<main></main>', {runScripts: 'outside-only', pretendToBeVisual: true});
  const w = dom.window;
  const tag = (strings, ...values) => String.raw({raw: strings}, ...values);
  w.PortalI18n = {t: text => text, html: tag, text: tag, locale: () => 'en'};
  w.PortalUIPrimitives = {escapeHtml: value => String(value ?? '')};
  w.CSS = {escape: x => x};
  w.PortalUI = {createDialogController: options => ({open() {}, close: options.onClose, destroy() {}})};
  const timers = new Map();
  let serial = 0;
  w.setTimeout = callback => { timers.set(++serial, callback); return serial; };
  w.clearTimeout = key => timers.delete(key);
  async function fireTimers() {
    for (const [key, callback] of [...timers]) {
      timers.delete(key);
      callback();
    }
    await tick();
  }
  const request = message_id => ({message_id, kind: 'request'});
  let pending = ['a', 'b', 'c'].map(request);
  let reads = 0, messages = 0, cardBinds = 0, wait;
  w.PortalResourceChips = {bind(root) { if (root.matches('.mailboxCardOverlay')) ++cardBinds; }};
  w.PortalResidentProtocol = {
    async loadMailbox() {
      ++reads;
      const result = {pending, can_organize: true};
      if (wait) await wait;
      return result;
    },
    async loadMessage(_, id) {
      ++messages;
      return {message_id: id, content_parts: [{type: 'text', text: 'full text'}]};
    },
  };
  w.eval(readFileSync(join(__dirname, '../../../management_portal/static/hatg_mailbox_panel.js'), 'utf8'));
  const api = w.PortalMailboxPanel.mount({container: w.document.querySelector('main'), residentId: 'r'});
  const change = () => w.dispatchEvent(new w.CustomEvent('portal:change', {
    detail: {resident_events: [{resident_id: 'r', event_type: 'resident.queue.changed'}]},
  }));
  const click = name => w.document.querySelector('[data-mailbox-action="' + name + '"]').click();
  await tick();
  click('select-all');
  change();
  pending = [request('a'), {message_id: 'b', kind: 'info'}, request('d')];
  click('refresh');
  await tick();
  await fireTimers();
  const manualReads = reads - 1;
  assert.deepEqual([...w.document.querySelectorAll('[data-mailbox-select]')].map(x => x.checked), [true, false]);

  // An event arriving after a read starts must still get a later snapshot.
  let release;
  wait = new Promise(resolve => { release = resolve; });
  const before = reads;
  const loading = api.reload();
  pending = ['a', 'b', 'c'].map(request);
  change();
  await fireTimers();
  wait = null;
  release();
  await loading;
  await fireTimers();
  assert.equal(reads - before, 2);
  assert.deepEqual([...w.document.querySelectorAll('[data-mailbox-select]')].map(x => x.checked), [true, false, false]);

  click('open');
  await tick();
  assert.equal(w.document.querySelector('.mailboxDetailText').textContent, 'full text');
  const firstBinds = cardBinds;
  w.document.querySelector('[data-portal-detail-close]').click();
  click('open');
  await tick();
  const cachedBinds = cardBinds - firstBinds;
  assert.equal(messages, 1);
  api.destroy();
  w.close();
  const result = {manualReads, firstBinds, cachedBinds};
  console.log(JSON.stringify(result));
  assert.deepEqual(result, {manualReads: 1, firstBinds: 2, cachedBinds: 1});
}

async function checkNotification() {
  const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
  const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
  const dom = new JSDOM('<body></body>', {
    url: 'https://mailbox.fixture.invalid/', runScripts: 'outside-only', pretendToBeVisual: true,
  });
  const w = dom.window;
  const id = 'resident_123456789abc';
  const entry = {key: 'lineage-notification:lineage_aaaaaaaaaaaa:item', kind: 'lineage-notification',
    section: 'notification', title: 'Ready', unread: true, read_revision: 4,
    notification: {created_by: id, message: 'See details'}};
  const calls = [], opened = [];
  const residents = ['resident_001122334455', 'resident_aabbccddeeff'].map(resident_id => ({
    resident_id, key: 'resident:' + resident_id, kind: 'resident', section: 'conversation',
    surface: 'lineage', title: resident_id, url: '/lineage?resident=' + resident_id,
  }));
  Object.assign(w, {
    __PORTAL_LANGUAGE__: 'zh-CN',
    ResizeObserver: class { observe() {} disconnect() {} },
    PortalIdentity: {username: () => 'alice', userId: async () => 'alice', load: async () => ({username: 'alice'})},
    PortalEvents: {isConnected: () => true, connect() {}},
    PortalNav: {personalAssistantTarget: async () => null},
    PortalUI: {
      toast() {}, formatDateTime: () => '',
      createDialogController: options => ({
        open() { options.modal.hidden = false; return true; },
        close() { options.modal.hidden = true; options.onClose(); }, destroy() {},
      }),
    },
    PortalResidentDiscoveryService: {createClient: () => ({
      async resolveNavigationTarget(target) { calls.push(['verify', target]); },
    })},
    PortalInstructionClient: {async execute(name, args, options) {
      calls.push([name, args.key, args.unread, options?.expectedVersion?.[entry.key]]);
      if (name === 'GetConversationIndexPage') return {
        entries: [entry, ...residents], ready: true, content_signature: 'loaded', unread_count: 1,
      };
      if (name === 'UpdateMailboxItem') return {unread: false, read_revision: 5};
      if (name === 'SearchResources' && args.resource_type === 'mailbox_todo') return {items: []};
      throw new Error(name);
    }},
  });
  for (const name of ['portal_state', 'portal_text', 'portal_translations', 'portal_i18n', 'portal_ui_primitives',
    'portal_overlay', 'resident_protocol', 'portal_refresh_coordinator', 'portal_conversation_store']) {
    w.eval(fixtureScript(staticPath(name + '.js')));
  }
  const inbox = w.eval(fixtureScript(staticPath('portal_agent_inbox.mjs')) + '\nfixtureModule.default');
  w.addEventListener('portal:agent-conversation-open', event => {
    event.detail.handled = true;
    opened.push(event.detail.entry.url);
  });
  try {
    inbox.mount();
    const store = w.PortalConversationStore;
    await Promise.all([store.refresh(), store.refresh()]);
    assert.equal(store.snapshot().unreadCount, 1);
    const click = name => w.document.querySelector('[data-agent-' + name + ']').click();
    for (const row of residents) {
      const button = w.document.querySelector('[data-agent-conversation-key="' + row.key + '"]');
      button.click();
      assert.equal(opened.at(-1), row.url, 'keyboard activation hands off immediately in order');
    }
    const notification = w.document.querySelector('[data-agent-conversation-key="' + entry.key + '"]');
    notification.click();
    await tick();
    assert.equal(w.document.querySelector('[data-agent-notification-message]').textContent, 'See details');
    assert.equal(store.snapshot().unreadCount, 0);
    click('notification-source');
    await tick();
    assert.deepEqual(opened, [...residents.map(row => row.url), '/lineage?resident=' + id + '&open_chat=1']);
    assert.deepEqual(calls, [
      ['GetConversationIndexPage', undefined, undefined, undefined],
      ['UpdateMailboxItem', entry.key, false, '4'],
    ]);

    // Native navigation mounts the default export without publishing an
    // Inbox global. The live tour observes the same store and actual cards.
    assert.equal(w.PortalAgentInbox, undefined);
    w.PortalNav.secondaryNav = {openModule: () => '', close() {}};
    w.PortalCommandPalette = {isOpen: () => false, close() {}};
    w.CSS = {escape: value => value};
    w.HTMLElement.prototype.scrollIntoView = () => {};
    w.scrollTo = () => {};
    w.PointerEvent ??= w.MouseEvent;
    w.PortalResidentProtocol = {...w.PortalResidentProtocol,
      acquireStates: () => ({load: async () => {}, destroy() {}}),
      stateSnapshot: resident => ({ ready: true, state: {status: 'idle',
        intake_state: resident === residents[0].resident_id ? 'closed' : 'open'} }),
    };
    await inbox.refresh();
    w.eval(fixtureScript(staticPath('portal_design_live_shell.js')));
    const adapter = w.PortalDesignLiveAdapters['design-shell'];
    const snapshot = adapter.capture();
    const step = {capability: 'shell.inbox-closed'};
    const prepared = await adapter.prepare(step);
    const {target} = await adapter.commit(step, prepared);
    assert.equal(target.dataset.agentConversationKey, residents[0].key);
    assert.equal(target.disabled, false);
    await adapter.restore(snapshot);
    await tick();
  } finally {
    inbox.destroy();
    w.close();
  }
}

check().then(checkNotification).catch(error => { console.error(error); process.exitCode = 1; });
