'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");


const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM, VirtualConsole } = require('jsdom');
const { PORTAL_COMPONENTS_STYLES } = require('./portal_components_styles.cjs');
const { nativeScript } = require('../../support/native_fixture_modules.cjs');
const staticRoot = path.join(process.env.SOURCE_ROOT || path.resolve(__dirname, '../../..'), 'management_portal/static');
const drain = () => new Promise(resolve => setImmediate(resolve));

// The old browser network fixture, expressed as literal protocol input. The
// harness never calculates Mailbox entries, unread state, banner or retry policy.
const payload = { entries: Array.from({ length: 18 }, (_, index) => ({
  key: `resident:fixture_${index}`, title: `Conversation ${index}`, kind: 'resident-main',
  section: 'conversation', unread: false, pinned: false, updated_at: '2026-10-15T00:00:00Z', read_revision: 0,
})), content_signature: 'loaded', ready: true, unread_count: 0, next_page_token: 'next' };

function mailbox({ connected = false, targetRead, cachedSnapshot, clearResult, execute, transform = (_name, source) => source } = {}) {
  const errors = [], reads = [], responses = [], readAttempts = [], receipts = [];
  const virtualConsole = new VirtualConsole();
  virtualConsole.on('jsdomError', error => errors.push(error.message));
  virtualConsole.on('error', (...args) => errors.push(args.map(String).join(' ')));
  const dom = new JSDOM('<!doctype html><html lang="zh-CN"><body></body></html>', {
    url: 'https://message-state.fixture.invalid/settings.html', runScripts: 'outside-only',
    pretendToBeVisual: true, virtualConsole,
  });
  const { window } = dom;
  window.__PORTAL_LANGUAGE__ = 'zh-CN';
  const observers = new Set();
  const NativeMutationObserver = window.MutationObserver;
  window.MutationObserver = class extends NativeMutationObserver {
    constructor(callback) { super(callback); observers.add(this); }
  };
  let now = Date.parse('2026-10-15T00:00:01Z'), sequence = 0;
  const timers = new Map();
  const NativeDate = window.Date;
  window.Date = class extends NativeDate { static now() { return now; } };
  const schedule = (callback, delay = 0, interval = 0) => {
    const id = ++sequence;
    timers.set(id, { callback, at: now + Number(delay), interval });
    return id;
  };
  window.setTimeout = (callback, delay) => schedule(callback, delay);
  window.clearTimeout = id => timers.delete(id);
  window.setInterval = (callback, delay) => schedule(callback, delay, delay);
  window.clearInterval = id => timers.delete(id);
  window.requestAnimationFrame = callback => schedule(() => callback(now), 16);
  window.cancelAnimationFrame = id => timers.delete(id);
  window.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
  // The stream's connectivity is an external input. The real coordinator owns
  // subscription listeners, disconnect classification, invalidation and timing.
  window.EventSource = class { constructor() { throw new Error('Unexpected network stream'); } };
  window.PortalEvents = { isConnected: () => connected, connect() {} };
  window.PortalIdentity = { username: () => 'playwright', load: async () => ({ username: 'playwright' }), userId: async () => 'playwright' };
  // Pages load portal_nav.js before the Inbox; this viewer has no personal assistant.
  window.PortalNav = { personalAssistantTarget: async () => null };
  window.addEventListener('portal:conversation-read', event => receipts.push(JSON.parse(JSON.stringify(event.detail))));
  window.PortalAPI = { async requestResult(url, options) {
    assert.equal(url, '/api/instructions/execute');
    const {instruction, arguments: args} = options.body;
    let result;
    if (instruction === 'GetConversationIndexPage') {
      readAttempts.push({url, options});
      if (args.resident_id && targetRead) {
        result = await targetRead(args.resident_id);
      } else {
        assert.ok(Object.keys(args).every(key => key === 'page_token'));
        reads.push(args);
        assert.ok(responses.length, 'Unexpected snapshot request');
        result = responses.shift();
        if (result instanceof Error) throw result;
      }
    } else if (instruction === 'UpdateMailboxItem' && execute) {
      result = await execute(instruction, args);
    } else if (instruction === 'ClearMailbox' && clearResult) {
      assert.deepEqual({ ...args }, {user_id: 'playwright', mode: 'unread'});
      result = clearResult;
    } else {
      assert.equal(instruction, 'SearchResources');
      assert.deepEqual({ ...args }, {resource_type: 'mailbox_todo', user_id: 'playwright', limit: 500});
      result = {items: [], pending_count: 0};
    }
    return {response: {ok: true, status: 200}, payload: {status: 'committed', result}};
  } };
  if (cachedSnapshot) window.localStorage.setItem('tfi.portal.conversations.v7:playwright', JSON.stringify(cachedSnapshot));
  try {
    for (const name of ['portal_state.js', 'portal_text.js', 'portal_translations.js', 'portal_i18n.js',
      'portal_ui_primitives.js', 'portal_instruction_client.js',
      'portal_overlay.js', 'portal_refresh_coordinator.js', 'resident_protocol.js', 'portal_conversation_store.js',
      'portal_agent_inbox.mjs']) {
      // The Inbox entry bundles its Mailbox To-do and Resident service modules.
      const source = nativeScript(fixtureStaticPath(name), name === 'portal_agent_inbox.mjs' ? 'PortalAgentInbox' : '');
      window.eval(transform(name, source) + `\n//# sourceURL=${name}`);
    }
    const style = window.document.createElement('style');
    style.textContent = PORTAL_COMPONENTS_STYLES.map(name => transform(`${name}.css`, fs.readFileSync(fixtureStaticPath(`${name}.css`), 'utf8'))).join('\n');
    window.document.head.append(style);
    window.PortalAgentInbox.mount();
    const root = window.document.querySelector('[data-portal-agent-inbox]');
    assert.ok(root, 'production mount creates the actual Inbox');
    const banner = root.querySelector('[data-agent-conversation-error]');
    return { window, root, reads, banner, readAttempts, receipts,
      queue: value => responses.push(value instanceof Error ? value : JSON.parse(JSON.stringify(value))),
      rows: () => [...root.querySelectorAll('[data-agent-conversation-key]')],
      store: window.PortalConversationStore,
      refresh: () => window.PortalAgentInbox.refresh(),
      async advance(milliseconds) {
        const end = now + milliseconds;
        for (let limit = 0; limit < 100; limit += 1) {
          await drain();
          const next = [...timers].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at)[0];
          if (!next) { now = end; await drain(); return; }
          const [id, timer] = next;
          timers.delete(id);
          now = timer.at;
          if (timer.interval) timers.set(id, { ...timer, at: now + timer.interval });
          timer.callback();
        }
        assert.fail('Fixture clock encountered runaway production timers');
      },
      assertRecovered(expectedReads) {
        assert.equal(reads.length, expectedReads, 'the real coordinator made the snapshot verification');
        assert.equal(banner.hidden, true);
        assert.equal(window.getComputedStyle(banner).display, 'none', 'production CSS honors the banner hidden state');
        assert.equal(banner.textContent, '');
        assert.equal(this.rows().length, 18);
        assert.deepEqual(this.rows().map(row => row.dataset.agentConversationKey).sort(),
          payload.entries.map(entry => entry.key).sort());
        assert.equal(this.store.snapshot().refreshing, false);
        assert.equal(this.store.snapshot().error, '');
      },
      async close() {
        window.PortalAgentInbox.destroy();
        window.dispatchEvent(new window.Event('pagehide'));
        for (const observer of observers) observer.disconnect();
        await drain();
        window.close();
        assert.deepEqual(errors, [], 'no production/jsdom errors');
      },
    };
  } catch (error) { window.close(); throw error; }
}

const checks = {
  async 'mailbox-delta-budget'() {
    const a = 'resident_111111111111', b = 'resident_222222222222';
    const row = id => ({...payload.entries[0], key: 'resident:' + id, resident_id: id, unread: true});
    const app = mailbox({connected: true, targetRead: async id =>
      ({target_state: 'present', entries: [{...row(id), pinned: true}]})});
    const batches = [];
    app.window.PortalResidentService = {loadStates: async ids => {
      batches.push([...ids]);
      return {states: ids.map(resident_id => ({resident_id, state: {work_state:'idle'},
        viewer_state: {unread:true}, cursor:1}))};
    }};
    const value = {...payload, entries: [row(a)], next_page_token: 'next', mailbox_summary: {entries: [
      row(a), row(b), {key: 'notice:1', section: 'notification', unread: true},
      {key: 'chat:1', kind: 'chatroom', unread: true, muted: true, unread_mention_count: 1},
      {key: 'chat:2', kind: 'chatroom', unread: true, muted: true, unread_mention_count: 0},
    ]}};
    try {
      app.queue(value); await app.advance(300);
      const snapshot = app.store.snapshot();
      assert.equal(snapshot.unreadCount, 4);
      assert.equal(snapshot.sections.conversation.unreadCount, 3);
      assert.equal(snapshot.sections.notification.unreadCount, 1);
      assert.equal(snapshot.sections.conversation.count, 1);
      app.queue(value); app.root.dispatchEvent(new app.window.Event('pointerenter')); await app.advance(400);
      await app.store.loadPin(b); await app.advance(300);
      assert.deepEqual(batches, [[a], [b]], 'adding one entry only reads that Resident');
      const updated = {...value, entries: [row(a), row(b)]};
      app.queue(updated);
      await app.store.refresh({force:true, foreground:true});
      assert.deepEqual(batches.at(-1).slice().sort(), [a, b], 'manual refresh still calibrates all loaded rows');
    } finally { await app.close(); }
  },
  async 'pin-read-budget'() {
    const id = 'resident_123456789abc', key = 'resident:' + id;
    let reads = 0, pinned = false;
    const app = mailbox({connected: true, targetRead: async () => {
      reads++;
      return {target_state: 'present', entries: [{key, resident_id: id, kind: 'resident-main',
        title: 'fixture', pinned, read_revision: pinned ? 2 : 1, unread: false}]};
    }});
    try {
      app.queue(payload);
      await app.refresh();
      const results = await Promise.all(Array.from({length: 8}, () => app.store.loadPin(id)));
      assert.equal(reads, 1, 'simultaneous views share a single pin lookup');
      assert.ok(results.every(x => x.pinned === false));
      let notifications = 0;
      const stop = app.store.subscribe(() => { notifications++; });
      const before = notifications;
      assert.equal((await app.store.loadPin(id)).pinned, false);
      assert.equal(notifications, before, 'unchanged pin reads must not repaint the entire Mailbox');
      pinned = true;
      assert.equal((await app.store.loadPin(id)).pinned, true);
      assert.equal(reads, 3, 'later views check fresh permissions and revisions');
      assert.equal(notifications, before + 1);
      stop();
    } finally { await app.close(); }
  },
  async 'page-lifecycle'() {
    const app = mailbox({ connected: true });
    try {
      app.queue(payload);
      await app.refresh();
      app.assertRecovered(1);
      app.window.dispatchEvent(new app.window.PageTransitionEvent('pageshow', { persisted: false }));
      await app.advance(500);
      app.assertRecovered(1);
      for (const persisted of [true, false]) {
        app.window.dispatchEvent(new app.window.PageTransitionEvent('pagehide', { persisted }));
        app.window.dispatchEvent(new app.window.CustomEvent('portal:change', { detail: { snapshot_required: true } }));
        const before = app.reads.length;
        await app.advance(500);
        assert.equal(app.reads.length, before, 'pagehide stops background reads');
        app.queue(payload);
        app.window.dispatchEvent(new app.window.PageTransitionEvent('pageshow', { persisted }));
        await app.advance(500);
        app.assertRecovered(before + 1);
      }
    } finally { await app.close(); }
  },
  async 'state-demand-recovery'() {
    const id = 'resident_111111111111';
    const app = mailbox({connected:true});
    const protocol = app.window.PortalResidentProtocol;
    let workState = 'running', stateReads = 0, releaseRead;
    app.window.PortalResidentService = {loadStates: async ids => {
      stateReads++;
      const result = {states:ids.map(resident_id=>({resident_id,
        state:{work_state:workState}, viewer_state:{unread:true}, cursor:stateReads}))};
      if (releaseRead) await new Promise(resolve => {releaseRead = resolve;});
      return result;
    }};
    const value = {...payload, entries:[{...payload.entries[0],key:`resident:${id}`,resident_id:id,unread:true}],
      mailbox_summary:{entries:[{...payload.entries[0],key:`resident:${id}`,resident_id:id,unread:true}]},next_page_token:null};
    // Retain an actual Chat consumer, so releasing Inbox cannot clear the
    // shared cached snapshot. No fake protocol/store implementation is used.
    const chat = protocol.acquire(id,()=>{}, {load:false,consumer:'chat'});
    try {
      app.queue(value);await app.advance(300);
      app.queue(value);app.root.dispatchEvent(new app.window.Event('pointerenter'));await app.advance(400);
      assert.equal(stateReads,1);
      assert.equal(app.store.snapshot().entries[0].status,'running');
      app.root.dispatchEvent(new app.window.Event('pointerleave'));await drain();
      assert.equal(protocol.subscriptionSnapshot(id).state_consumers,0);
      workState='completed';
      app.queue(value);app.root.dispatchEvent(new app.window.Event('pointerenter'));await app.advance(400);
      assert.equal(stateReads,2,'reopening forces exactly one calibration despite retained Chat cache');
      assert.equal(app.store.snapshot().entries[0].status,'idle','completed work is normalized to idle controls');
      assert.equal(app.store.snapshot().entries[0].resident_state_cursor,stateReads);
      for (const retainChat of [true,false]) {
        if (!retainChat) chat.destroy();
        workState='running';app.queue(value);await app.store.refresh({force:true,foreground:true});
        await app.advance(40);
        Object.defineProperty(app.window.document,'hidden',{value:true,configurable:true});
        app.window.document.dispatchEvent(new app.window.Event('visibilitychange'));await drain();
        assert.equal(protocol.subscriptionSnapshot(id).state_consumers,0);
        workState='completed';
        const before=stateReads;
        // Chat reconciliation is already in flight when Inbox rejoins. Its
        // request must be shared, regardless of visibility listener order.
        if (retainChat) releaseRead = true;
        app.queue(value);
        Object.defineProperty(app.window.document,'hidden',{value:false,configurable:true});
        app.window.document.dispatchEvent(new app.window.Event('visibilitychange'));await drain();await drain();
        if (retainChat) {assert.equal(typeof releaseRead,'function');releaseRead();releaseRead=null;}
        await app.advance(400);
        assert.equal(stateReads,before+1,'visibility recovery calibrates once, with or without shared Chat');
        assert.equal(app.store.snapshot().entries[0].status,'idle');
        assert.equal(app.store.snapshot().entries[0].resident_state_cursor,stateReads);
        assert.equal(protocol.subscriptionSnapshot(id).state_consumers,1);
        assert.equal(app.store.snapshot().unreadCount,1);
      }
      app.root.dispatchEvent(new app.window.Event('pointerleave'));await drain();
      workState='running';releaseRead=true;
      app.queue(value);app.root.dispatchEvent(new app.window.Event('pointerenter'));await app.advance(10);
      assert.equal(typeof releaseRead,'function');
      app.window.PortalIdentity.username=()=> 'other-viewer';
      app.queue({...payload,entries:[],mailbox_summary:{entries:[]},next_page_token:null});
      app.window.dispatchEvent(new app.window.Event('portal:identity-changed'));
      releaseRead();releaseRead=null;await app.advance(400);
      assert.equal(app.store.snapshot().entries.length,0,'old-actor calibration cannot restore rows');
      assert.equal(protocol.stateSnapshot(id).ready,false,'old-actor calibration cannot restore state');
      assert.equal(protocol.subscriptionSnapshot(id).state_consumers,0);
    } finally {chat.destroy();await app.close();}
  },
  async 'closed-state-demand'() {
    const id = 'resident_111111111111';
    const app = mailbox({connected:true});
    let stateReads = 0;
    app.window.PortalResidentService = {loadStates: async ids => {
      stateReads++;
      return {states:ids.map(resident_id=>({resident_id,state:{work_state:'idle'},cursor:1}))};
    }};
    try {
      const value = {...payload, entries:[{...payload.entries[0], key:`resident:${id}`,resident_id:id,unread:true}],
        mailbox_summary:{entries:[{...payload.entries[0],key:`resident:${id}`,resident_id:id,unread:true}]},next_page_token:null};
      app.queue(value);await app.advance(300);
      assert.equal(stateReads,0,'closed index does not request full controls');
      assert.equal(app.window.PortalResidentProtocol.subscriptionSnapshot(id).state_consumers,0);
      const before=app.store.snapshot().unreadCount;
      app.queue(value);app.root.dispatchEvent(new app.window.Event('pointerenter'));await app.advance(400);
      assert.equal(app.window.PortalResidentProtocol.subscriptionSnapshot(id).state_consumers,1);
      assert.ok(stateReads>0);
      app.root.dispatchEvent(new app.window.Event('pointerleave'));await drain();
      assert.equal(app.window.PortalResidentProtocol.subscriptionSnapshot(id).state_consumers,0);
      assert.equal(app.store.snapshot().unreadCount,before,'badge remains index-owned');
      const readAtClose=stateReads;
      app.window.dispatchEvent(new app.window.Event('focus'));
      app.queue(value);await app.advance(400);
      assert.equal(stateReads,readAtClose,'closed focus refresh does not reattach states');
    } finally {await app.close();}
  },
  async 'conversation-mute'() {
    const original = { ...payload.entries[0], unread: true, muted: false, attention_unread: true, read_revision: 10 };
    const calls = [], warnings = [];
    let result = { ...original, muted: true, attention_unread: false, read_revision: 11 };
    const app = mailbox({ connected: true, execute: async (name, args) => {
      calls.push({ name, ...args });
      if (result instanceof Error) throw result;
      return { item: result };
    } });
    try {
      app.window.PortalUI = { toast: message => warnings.push(message) };
      app.queue({ ...payload, entries: [original], next_page_token: '', mailbox_summary: { entries: [original] } });
      await app.advance(300);
      assert.equal(app.store.snapshot().unreadCount, 1);
      const openMenu = () => app.rows()[0].dispatchEvent(new app.window.MouseEvent('contextmenu', { bubbles: true }));
      openMenu();
      const toggle = () => app.window.document.querySelector('[data-agent-inbox-mute]');
      assert.equal(toggle().textContent.trim(), '消息免打扰');
      toggle().click(); await app.advance(20);
      assert.deepEqual(calls, [{ name: 'UpdateMailboxItem', key: original.key, muted: true }]);
      assert.equal(app.store.snapshot().unreadCount, 0);
      assert.equal(app.store.entry(original.key).unread, true);
      assert.ok(app.rows()[0].querySelector('[aria-label="消息免打扰"]'));
      assert.ok(app.rows()[0].querySelector('.portalAgentInboxUnreadDot.is-muted'));
      assert.equal(app.rows()[0].classList.contains('unread'), false);
      // Older in-flight snapshots cannot undo a committed mute.
      app.queue({ ...payload, content_signature: 'older-mute-snapshot', entries: [original], next_page_token: '' });
      await app.refresh();
      assert.equal(app.store.snapshot().unreadCount, 0);
      assert.equal(app.store.snapshot().entries[0].muted, true);
      openMenu();
      assert.equal(toggle().textContent.trim(), '关闭消息免打扰');
      result = new Error('mute service unavailable');
      toggle().click(); await app.advance(20);
      assert.deepEqual(warnings, ['mute service unavailable']);
      assert.equal(app.store.snapshot().entries[0].muted, true);
      result = { ...original, muted: false, attention_unread: true, read_revision: 12 };
      openMenu(); toggle().click(); await app.advance(20);
      assert.equal(app.store.snapshot().unreadCount, 1, 'unmute immediately restores existing unread attention');
      assert.equal(app.store.entry(original.key).unread, true);
      assert.equal(app.rows()[0].querySelector('[aria-label="消息免打扰"]'), null);
      // A replayed ISA receipt contains only retained flags; fetch current state.
      result = { muted: true, unread: true, attention_unread: false };
      app.queue({ ...payload, content_signature: 'mute-replay-read', entries: [
        { ...original, muted: true, attention_unread: false, read_revision: 13 },
      ], next_page_token: '' });
      openMenu(); toggle().click(); await app.advance(20);
      assert.equal(app.store.snapshot().unreadCount, 0);
      assert.equal(app.store.snapshot().entries[0].muted, true);
    } finally { await app.close(); }
    // A fresh browser receives persisted mute from the server, with no local storage.
    const fresh = mailbox({ connected: true });
    try {
      const muted = { ...original, muted: true, attention_unread: false, read_revision: 13 };
      fresh.queue({ ...payload, entries: [muted], next_page_token: '', mailbox_summary: { entries: [] } });
      await fresh.advance(300);
      assert.equal(fresh.store.snapshot().unreadCount, 0);
      assert.ok(fresh.rows()[0].querySelector('[aria-label="消息免打扰"]'));
      const room = { key: 'chatroom:room', kind: 'chatroom', unread: true, muted: true,
        unread_count: 2, unread_mention_count: 1, attention_unread: true, read_revision: 14 };
      fresh.queue({ ...payload, entries: [muted, room], next_page_token: '' });
      await fresh.refresh();
      assert.equal(fresh.store.snapshot().unreadCount, 1, 'a muted Chatroom mention still needs attention');
    } finally { await fresh.close(); }
  },
  async 'complete-head-removes-stale-resident-unread'() {
    const entries = Array.from({length: 9}, (_, i) => {
      const resident_id = 'resident_' + String(i).padStart(12, '0');
      return {...payload.entries[i], resident_id, key: 'resident:' + resident_id, unread: true, cursor: 2};
    });
    const app = mailbox({connected: true, cachedSnapshot: {schema_version: 7, entries, paged: true}});
    const empty = {...payload, entries: [], paged: true, next_page_token: '', mailbox_summary: {entries: []}};
    try {
      assert.equal(app.store.snapshot().unreadCount, 9);
      app.queue(empty);
      await app.advance(300);
      app.queue(empty);
      app.root.dispatchEvent(new app.window.Event('pointerenter'));
      await app.advance(400);
      app.root.dispatchEvent(new app.window.Event('pointerleave'));
      await app.advance(400);
      assert.equal(app.rows().length, 0);
      assert.equal(app.store.snapshot().unreadCount, 0);
      assert.equal(app.root.querySelector('[data-agent-conversation-count]').hidden, true);
    } finally { await app.close(); }
  },
  async 'clear-reconciles-obsolete-sources'() {
    const notice = { key: 'lineage-notification:lineage_aaaaaaaaaaaa:old', kind: 'lineage-notification',
      title: 'Old notice', section: 'notification', unread: true, read_revision: 10,
      updated_at: '2026-10-15T00:00:00Z' };
    const app = mailbox({ connected: true, clearResult: { cleared: 0, items: [] } });
    try {
      app.queue({ ...payload, paged: true, entries: [notice], next_page_token: '', read_revision: 10 });
      await app.advance(300);
      assert.equal(app.store.snapshot().unreadCount, 1);
      app.queue({ ...payload, paged: true, entries: [], next_page_token: '', read_revision: 11,
        mailbox_summary: { entries: [], unread_count: 0 } });
      await app.store.clear('unread');
      await app.advance(300);
      assert.equal(app.store.snapshot().unreadCount, 0, 'zero-change clear reconciles stale client membership');
      assert.equal(app.rows().length, 0);
      assert.equal(app.reads.length, 2, 'one reconciliation read after the clear');
    } finally { await app.close(); }
  },
  async 'refresh-removes-obsolete-sources'() {
    const notice = { key: 'lineage-notification:lineage_aaaaaaaaaaaa:old', kind: 'lineage-notification',
      title: 'Old notice', section: 'notification', unread: true, read_revision: 10,
      updated_at: '2026-10-15T00:00:00Z' };
    const room = { ...notice, key: 'chatroom:chatroom_aaaaaaaaaaaa', kind: 'chatroom',
      title: 'Old room', section: 'conversation', unread_count: 1, attention_unread: true };
    const currentNotice = { ...notice, key: 'lineage-notification:lineage_aaaaaaaaaaaa:current',
      title: 'Current notice', unread: false, read_revision: 11 };
    const app = mailbox({ connected: true, cachedSnapshot: { schema_version: 7, paged: true,
      entries: [notice, room], revision: 10 } });
    try {
      assert.equal(app.store.snapshot().unreadCount, 2, 'cached unread is visible while awaiting the server');
      app.queue({ ...payload, paged: true, entries: [...payload.entries, currentNotice],
        read_revision: 11, mailbox_summary: { entries: [], unread_count: 0 }, next_page_token: 'older' });
      await app.advance(300);
      assert.equal(app.store.snapshot().unreadCount, 0, 'fresh complete source list deletes obsolete unread');
      assert.ok(!app.rows().some(row => [notice.key, room.key].includes(row.dataset.agentConversationKey)),
        'obsolete notification and Chatroom disappear from the actual Mailbox');
      const saved = JSON.parse(app.window.localStorage.getItem('tfi.portal.conversations.v7:playwright'));
      assert.ok(!saved.entries.some(entry => [notice.key, room.key].includes(entry.key)),
        'a subsequent browser reload cannot resurrect the obsolete entries');
      app.queue({ ...payload, paged: true, entries: [{ ...payload.entries[0], key: 'resident:older' }],
        next_page_token: '', content_signature: 'older-page' });
      await app.store.loadMore();
      await app.advance(40);
      assert.ok(app.rows().some(row => row.dataset.agentConversationKey === currentNotice.key),
        'older Resident pages retain the current non-paged source list');
      assert.equal(app.store.snapshot().entries.length, 20, 'pagination preserves previously loaded Residents');
      app.queue(new Error('Temporary source failure'));
      await assert.rejects(app.refresh(), /Temporary source failure/);
      assert.ok(app.store.snapshot().entries.some(entry => entry.key === currentNotice.key),
        'a failed snapshot does not masquerade as source removal');
      await app.advance(1000);
      app.queue({ ...payload, paged: true, entries: [], read_revision: 10,
        content_signature: 'older-head', next_page_token: '' });
      await app.refresh();
      assert.ok(app.store.snapshot().entries.some(entry => entry.key === currentNotice.key),
        'a late older head preserves a source observed after its read watermark');
      await app.advance(1000);
      app.queue({ ...payload, paged: true, entries: [], read_revision: 12,
        content_signature: 'current-head', next_page_token: '' });
      await app.refresh();
      assert.ok(!app.store.snapshot().entries.some(entry => entry.key === currentNotice.key),
        'the next current head settles removal of that source');
    } finally { await app.close(); }
  },
  async 'resident-context'() {
    const app = mailbox({ connected: true });
    const entries = [
      {...payload.entries[0], subtitle: '科研 <实验>', surface_label: '社群', pinned: true},
      {...payload.entries[1], subtitle: 'Portal 团队', surface_label: '社群'},
      {...payload.entries[2], kind: 'resident', subtitle: '科研 <实验>', surface_label: '社群'},
      {...payload.entries[3], kind: 'chatroom', subtitle: 'alice: hello', surface_label: 'Chatroom'},
    ];
    const labels = key => [...app.rows().find(row => row.dataset.agentConversationKey === key)
      .querySelectorAll('.portalAgentInboxItemBody small > span')].map(span => span.textContent);
    try {
      app.queue({...payload, entries, next_page_token: null});
      await app.advance(300);
      assert.equal(app.rows().length, 4);
      assert.deepEqual(labels(entries[0].key), ['科研 <实验>']);
      assert.deepEqual(labels(entries[1].key), ['Portal 团队']);
      assert.deepEqual(labels(entries[2].key), ['科研 <实验>']);
      assert.deepEqual(labels(entries[3].key), ['alice: hello', 'Chatroom']);
      assert.equal(app.root.querySelectorAll('[data-agent-inbox-pinned]').length, 1);
      assert.equal(app.root.querySelectorAll('[data-agent-conversation-time]').length, 4);
      assert.equal(app.root.querySelector('实验'), null, 'context is rendered as text');
      app.queue({...payload, content_signature: 'renamed', next_page_token: null,
        entries: entries.map(entry => entry.subtitle === '科研 <实验>' ? {...entry, subtitle: '科研新名称'} : entry)});
      await app.refresh();
      await app.advance(40);
      assert.deepEqual(labels(entries[0].key), ['科研新名称']);
      assert.deepEqual(labels(entries[2].key), ['科研新名称']);
      assert.equal(app.root.querySelectorAll('[data-agent-inbox-pinned]').length, 1);
    } finally { await app.close(); }
  },
  async 'state-omission'() {
    const ids = ['resident_111111111111', 'resident_222222222222'];
    const app = mailbox({ connected: true, transform: (name, source) =>
      name === 'resident_protocol.js' && process.env.STATE_PROTOCOL_SOURCE
        ? fs.readFileSync(process.env.STATE_PROTOCOL_SOURCE, 'utf8') : source });
    let missing = false, requests = 0;
    app.window.PortalResidentService = {loadStates: async selected => {
      requests += 1;
      assert.ok(requests <= 3, 'valid omission must not automatically re-read');
      return {states: selected.filter(id => !missing || id !== ids[0]).map(resident_id => ({
        resident_id, state: {work_state: 'running'}, viewer_state: {unread: false}, cursor: 1,
      }))};
    }};
    let sub;
    try {
      app.queue({...payload, entries: ids.map((resident_id, i) => ({
        ...payload.entries[i], key: `resident:${resident_id}`, resident_id,
      })), next_page_token: null});
      await app.advance(300); // Let the native mount finish its scheduled initial read.
      assert.equal(app.reads.length, 1);
      assert.equal(app.banner.hidden, true);
      assert.equal(app.rows().length, 2);
      app.queue({...payload, entries: ids.map((resident_id, i) => ({
        ...payload.entries[i], key: `resident:${resident_id}`, resident_id,
      })), next_page_token: null});
      // Running state only needs repaint while the list is displayed.
      app.root.dispatchEvent(new app.window.Event('pointerenter'));
      await app.advance(300);
      sub = app.window.PortalResidentProtocol.acquireStates(ids, () => {}, {load: false});
      missing = true;
      await sub.load({force: true}); await app.advance(40);
      const entries = app.store.snapshot().entries;
      const absent = entries.find(e => e.resident_id === ids[0]);
      const present = entries.find(e => e.resident_id === ids[1]);
      assert.equal(absent.status, 'unknown');
      assert.equal(absent.resident_state_ready, false);
      assert.equal(absent.resident_state, null);
      assert.equal(present.status, 'running');
      assert.equal(app.store.snapshot().error, '');
      assert.equal(app.banner.hidden, true);
      assert.equal(app.rows().length, 2, 'omission is not deletion');
      const row = id => app.rows().find(r => r.dataset.agentConversationKey === `resident:${id}`);
      assert.equal(row(ids[0]).querySelector('.portalAgentInboxStatus.running'), null);
      assert.ok(row(ids[1]).querySelector('.portalAgentInboxStatus.running'));
      missing = false;
      await sub.load(); await app.advance(40);
      assert.ok(row(ids[0]).querySelector('.portalAgentInboxStatus.running'));
      assert.equal(requests, 3);
    } finally { sub?.destroy(); await app.close(); }
  },
  async 'read-provenance'() {
    const pending = [];
    const resident = 'resident_123456789abc';
    const app = mailbox({ connected: true, targetRead: () => new Promise((resolve, reject) => pending.push({ resolve, reject })) });
    const change = cursor => app.window.dispatchEvent(new app.window.CustomEvent('portal:change', { detail: {
      resident_events: [{ resident_id: resident, cursor, event_type: 'message.created' }],
      projection_changes: { 'resident-view-state': { [resident]: cursor } },
    } }));
    const target = cursor => ({ target_state: 'present', target_present: true, resident_cursor: cursor, projection_cursor: cursor,
      entries: [{ key: `resident:${resident}`, resident_id: resident, title: 'private-conversation-body',
        cursor, kind: 'resident-main', section: 'conversation', unread: false }] });
    try {
      app.queue(payload);
      await Promise.all([app.refresh(), app.refresh()]);
      assert.equal(app.readAttempts.length, 1, 'a joined index refresh makes no extra HTTP attempt');
      assert.equal(app.receipts.length, 1, 'cache/in-flight joins do not fabricate reader receipts');
      change(1);
      await app.advance(80);
      assert.equal(pending.length, 1, 'two causal event types coalesce into the existing single read');
      change(2);
      pending[0].resolve(target(1));
      await drain();
      await app.advance(160);
      assert.equal(pending.length, 2, 'the newer event retains the original follow-up schedule');
      pending[1].resolve(target(2));
      await drain();
      const reads = app.receipts.filter(item => item.reader === 'resident');
      assert.deepEqual(reads[0].reasons.sort(), ['resident_event', 'viewer_state']);
      assert.deepEqual(reads[1].reasons.sort(), ['cursor_reconciliation', 'resident_event', 'viewer_state']);
      assert.equal(app.store.entry(`resident:${resident}`).cursor, 2);
      const failure = Object.assign(new Error('private-error-content'), { status: 503, code: 'private-error-code' });
      const pin = app.store.loadPin(resident);
      await drain();
      pending[2].reject(failure);
      await assert.rejects(pin, error => error === failure, 'diagnostics preserve the original failure object');
      assert.equal(app.receipts.at(-1).reader, 'pin');
      assert.equal(app.receipts.at(-1).outcome, 'failed');
      assert.equal(app.receipts.at(-1).error_status, 503);
      assert.equal(app.receipts.length, app.readAttempts.length);
      assert.equal(new Set(app.receipts.map(item => item.transport_id)).size, app.receipts.length);
      for (const [index, attempt] of app.readAttempts.entries()) {
        assert.equal(app.receipts[index].transport_id, attempt.options.headers['X-Portal-Request-ID']);
      }
      assert.doesNotMatch(JSON.stringify(app.receipts), /private-|123456789abc|page_token|entries/);
      await app.advance(1000);
      assert.equal(app.readAttempts.length, 4, 'observation schedules no new read after settled work');
    } finally { await app.close(); }
  },
  async 'invalidation-lifetime'() {
    const id = 'resident_0123456789ab', key = 'resident:' + id;
    const pending = [], paints = [];
    let writes = 0;
    const app = mailbox({connected: true, targetRead: () => new Promise(resolve => pending.push(resolve)),
      execute(_instruction, args) {
        writes++;
        assert.equal(args.key,key);
        assert.equal(args.unread,false);
        return {item:item(4, 5, false)};
      }});
    const item = (cursor, read_revision, unread) => ({...payload.entries[0], resident_id:id,
      key, cursor, read_revision, unread});
    const change = detail => app.window.dispatchEvent(new app.window.CustomEvent('portal:change', {detail}));
    const message = cursor => change({resident_events:[{resident_id:id, cursor, event_type:'conversation.message.appended'}]});
    const viewer = () => change({projection_changes:{'resident-view-state':{[id]:['unread']}},
      projection_details:{'agent-conversation-index':{current:{keys:[key]}}}});
    const finish = (cursor, rev, unread) => pending.shift()({
      target_state:'present', target_present:true, resident_cursor:cursor, projection_cursor:cursor,
      entries:[item(cursor, rev, unread)],
    });
    let hidden = false;
    Object.defineProperty(app.window.document, 'hidden', {get:() => hidden});
    const visibility = value => {
      hidden = value;
      app.window.document.dispatchEvent(new app.window.Event('visibilitychange'));
    };
    try {
      app.queue({...payload, entries:[item(1, 1, false)]});
      await app.refresh();
      const off = app.store.subscribe((_, reason) => paints.push(reason), {immediate:false});
      message(2);
      await app.advance(80);
      assert.equal(pending.length, 1);
      // The next notification concerns a different authority. The Chat
      // cursor alone cannot acknowledge a change to this user's read row.
      for (let i=0; i<12; ++i) viewer();
      await app.advance(160);
      assert.equal(pending.length, 1, 'one in-flight target');
      finish(2, 2, true);
      await app.advance(250);
      assert.equal(pending.length, 1, 'one follow-up for all read changes during the first request');
      finish(2, 3, false);
      await app.advance(250);
      assert.equal(app.store.entry(key).unread, false);
      assert.equal(app.store.entry(key).read_revision, 3);
      paints.length = 0;
      viewer(); await app.advance(80);
      finish(2, 3, false); await app.advance(250);
      assert.deepEqual(paints, [], 'unchanged target does not repaint Mailbox');
      message(3); visibility(true);
      await app.advance(2000);
      assert.equal(pending.length, 0, 'pending debounce cannot start behind a hidden page');
      message(4);
      app.queue({...payload, entries:[item(4, 4, true)], content_signature:'new'});
      visibility(false);
      await app.advance(500);
      assert.equal(app.store.entry(key).cursor, 4);
      assert.equal(pending.length, 0, 'restored head already covered the queued cursor');
      assert.deepEqual(paints, ['syncing','index'], 'settled head and rows share one publication');
      const ack = app.store.observeResidentRead({residentId:id,actor:'playwright'});
      await drain();
      assert.equal(writes, 1);
      assert.equal(pending.length, 0, 'the acknowledgement enters the same debounce as its notifications');
      viewer(); viewer(); await app.advance(90);
      assert.equal(pending.length, 1);
      finish(4, 5, false);
      await ack; await app.advance(300);
      assert.equal(pending.length, 0, 'read and echoed notifications share one target');
      assert.equal(app.store.entry(key).read_revision, 5);
      assert.equal(writes, 1, 'reconciliation never sends another write');
      off();
    } finally { await app.close(); }
  },
  async 'background-index-budget'() {
    const requests = [], active = new Set();
    let peak = 0;
    const app = mailbox({ connected: true, targetRead(resident) {
      let resolve;
      const promise = new Promise(yes => { resolve = yes; });
      const request = { resident, finish(cursor) {
        active.delete(request);
        resolve({ target_state: 'present', target_present: true, resident_cursor: cursor, projection_cursor: cursor,
          entries: [{ key: `resident:${resident}`, resident_id: resident, title: resident,
            cursor, kind: 'resident-main', section: 'conversation', unread: false }] });
      } };
      active.add(request);
      requests.push(request);
      peak = Math.max(peak, active.size);
      return promise;
    } });
    const residents = Array.from({ length: 16 }, (_, i) => `resident_${i.toString(16).padStart(12, '0')}`);
    const change = (ids, cursor) => app.window.dispatchEvent(new app.window.CustomEvent('portal:change', {
      detail: { resident_events: ids.map(resident_id => ({ resident_id, cursor, event_type: 'message.created' })) },
    }));
    try {
      app.queue(payload);
      await app.refresh();
      change(residents, 1);
      await app.advance(80);
      assert.equal(active.size, 2, 'background reads leave browser connections for foreground controls');
      // Coalesce newer events for both an active target and a still queued one.
      change([residents[0], residents[15]], 3);
      requests[0].finish(1);
      await drain();
      assert.equal(active.size, 2, 'free capacity drains the next waiting Resident');
      for (let step = 0; active.size && step < 20; step += 1) {
        for (const request of [...active]) request.finish(request.resident === residents[15] ? 3 : 1);
        await drain();
      }
      await app.advance(160);
      assert.deepEqual([...active].map(item => item.resident).sort(), [residents[0], residents[15]],
        'newer active and queued cursors survive their refresh timers');
      for (const request of [...active]) request.finish(3);
      await drain();
      assert.equal(active.size, 0);
      assert.equal(peak, 2);
      assert.deepEqual([...new Set(requests.map(item => item.resident))].sort(), residents.sort(), 'no queued target is lost');
      assert.equal(requests.filter(item => item.resident === residents[15]).length, 1, 'queued changes coalesce');
      for (const resident of residents) assert.ok(app.store.entry(`resident:${resident}`), 'each target reaches the store');
      assert.equal(app.store.entry(`resident:${residents[0]}`).cursor, 3);
      assert.equal(app.store.entry(`resident:${residents[15]}`).cursor, 3);
    } finally { await app.close(); }
  },
  async 'realtime-disconnect'(options = {}) {
    const app = mailbox({ ...options, connected: true });
    try {
      app.queue(payload);
      await app.refresh();
      app.assertRecovered(1);
      app.queue(payload);
      app.window.dispatchEvent(new app.window.CustomEvent('portal:events-error'));
      assert.equal(app.banner.hidden, true, 'disconnect must not create a false snapshot error');
      await app.advance(500);
      app.assertRecovered(2);
    } finally { await app.close(); }
  },
  async 'transient-retry'(options = {}) {
    const app = mailbox(options);
    try {
      app.queue(payload);
      await app.refresh();
      app.assertRecovered(1);
      await app.advance(1); // A later user click must not reuse a same-millisecond cache entry.
      app.queue(Object.assign(new Error('Portal request failed'), { status: 500, code: 'operation.failed' }));
      app.root.querySelector('[data-agent-conversation-refresh]').click();
      await drain();
      assert.equal(app.reads.length, 2, 'production click binding requests refresh');
      assert.equal(app.banner.hidden, false);
      assert.notEqual(app.window.getComputedStyle(app.banner).display, 'none');
      assert.match(app.banner.textContent, /Mailbox 刷新失败，当前显示上次加载的内容/);
      assert.equal(app.rows().length, 18, 'failed read preserves cached rows');
      app.queue(payload);
      await app.advance(2000);
      app.assertRecovered(3);
    } finally { await app.close(); }
  },
};

module.exports = { checks };
if (require.main === module) {
  const name = process.argv[2];
  assert.ok(Object.hasOwn(checks, name), `Unknown independent contract: ${name}`);
  checks[name]().then(() => process.stdout.write(`PASS ${name}\n`));
}
