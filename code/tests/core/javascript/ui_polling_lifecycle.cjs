'use strict';
const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const STATIC = path.resolve(__dirname, '../../../management_portal/static');
const settle = async () => { for (let n = 0; n < 8; n++) await new Promise(resolve => setImmediate(resolve)); };
function fixture() {
  const dom = new JSDOM('<main></main>', {url: 'https://poll.fixture.invalid/', runScripts: 'outside-only', pretendToBeVisual: true});
  const w = dom.window, timers = new Map(), intervals = new Map();
  let hidden = false, id = 0;
  Object.defineProperty(w.document, 'hidden', {configurable: true, get: () => hidden});
  w.setTimeout = fn => { timers.set(++id, fn); return id; };
  w.clearTimeout = id => timers.delete(id);
  w.setInterval = fn => { intervals.set(++id, fn); return id; };
  w.clearInterval = id => intervals.delete(id);
  w.PortalI18n = {t: s => s, markup: s => s, html: (parts, ...values) => parts.reduce((s, p, i) => s + p + (values[i] ?? ''), '')};
  const load = name => {
    const source = fixtureScript(fixtureStaticPath(name));
    if (name.endsWith('.mjs')) return w.eval(source + '\nfixtureModule.default');
    w.eval(source.replace(/^export /gm, ''));
  };
  return {w, dom, timers, intervals, load, root: w.document.querySelector('main'),
    tick: async () => { const entry = timers.entries().next().value; if (entry) { timers.delete(entry[0]); entry[1](); await settle(); } },
    visible: async value => { hidden = !value; w.document.dispatchEvent(new w.Event('visibilitychange')); await settle(); }};
}
async function instances() {
  const h = fixture(); const {w} = h;
  let reads = 0, fail = 0, finish, observation = {status: 'loading'};
  w.PortalInstructionClient = {execute: async (name, args) => {
    assert.equal(name, 'ListPortalInstances');
    assert.deepEqual(Object.keys(args), []);
    reads++;
    if (finish === true) await new Promise(resolve => { finish = resolve; });
    if (fail) throw Object.assign(new Error('denied'), {status: fail});
    return {administration: {instances: [], ...observation}};
  }};
  h.load('portal_management_instances.js');
  const view = await w.mount(h.root);
  try {
    assert.equal(reads, 1);
    assert.match(h.root.textContent, /正在读取实例表/);
    assert.doesNotMatch(h.root.textContent, /尚无登记/);
    observation = {status: 'unavailable', error: '实例控制器暂不可用'};
    await h.visible(false); await h.tick();
    assert.equal(reads, 1, 'hidden instance page makes no automatic request');
    await h.visible(true); assert.equal(reads, 2, 'visible page resumes once');
    assert.match(h.root.textContent, /实例控制器暂不可用/);
    assert.doesNotMatch(h.root.textContent, /尚无登记/);
    observation = {};
    finish = true; const running = view.refresh(); await settle();
    await view.refresh(); assert.equal(reads, 3, 'concurrent instance refresh is deduplicated');
    finish(); await running; finish = null;
    assert.match(h.root.textContent, /本机尚无登记/);
    for (const status of [401, 403, 404]) {
      fail = status; await h.tick(); const denied = reads;
      await h.visible(false); await h.visible(true); await h.tick();
      assert.equal(reads, denied, `instance HTTP ${status} stops automatic reads`);
      fail = 0; h.root.querySelector('[data-instance-refresh]').click(); await settle();
      assert.equal(reads, denied + 1, 'explicit refresh can recover');
    }
    view.destroy(); await h.tick(); await h.visible(false); await h.visible(true);
    assert.equal(h.timers.size, 0);
  } finally { view.destroy(); h.dom.window.close(); }
}
async function todos() {
  const h = fixture(); const {w} = h;
  let reads = 0, fail = 0, resolveIdentity;
  w.PortalIdentity = {userId: async () => 'fixture_user'};
  w.PortalUIPrimitives = {randomUUID: () => 'uuid', mountIcons() {}};
  w.PortalInstructionClient = {execute: async name => {
    assert.equal(name, 'SearchResources'); reads++;
    if (fail) throw Object.assign(new Error('denied'), {status: fail});
    return {items: []};
  }};
  w.EventSource = class {};
  w.PortalEvents = {isConnected: () => true};
  h.load('portal_refresh_coordinator.js');
  w.PortalMailboxTodos = h.load('portal_mailbox_todos.mjs');
  let view = w.PortalMailboxTodos.create(h.root);
  const pulse = async () => {
    w.dispatchEvent(new w.CustomEvent('portal:change', {detail: {
      domains: ['projection'], projection_changes: {user_todos: {current: ['items']}},
    }}));
    const pending = [...h.timers.entries()].at(-1);
    if (pending) { h.timers.delete(pending[0]); pending[1](); }
    await settle();
  };
  try {
    view.setView({visible: true, active: true}); await settle();
    assert.equal(reads, 1);
    await h.visible(false); await pulse(); assert.equal(reads, 1, 'Todo interval is quiet when document hidden');
    await h.visible(true); assert.equal(reads, 2);
    for (const status of [401, 403, 404]) {
      fail = status; await pulse(); const denied = reads;
      await pulse(); w.dispatchEvent(new w.Event('focus')); await h.visible(false); await h.visible(true);
      assert.equal(reads, denied, `Todo HTTP ${status} stops timer/focus/visibility retries`);
      fail = 0; await view.refresh(); assert.equal(reads, denied + 1, 'explicit Todo refresh recovers');
    }
    view.setView({visible: false, active: false}); const closed = reads; await pulse(); assert.equal(reads, closed);
    view.destroy();
    w.PortalIdentity.userId = () => new Promise(resolve => { resolveIdentity = resolve; });
    view = w.PortalMailboxTodos.create(h.root);
    const late = view.refresh(); view.destroy(); resolveIdentity('fixture_user'); await late;
    assert.equal(reads, closed, 'destroy before identity resolution must not start a network read');
    assert.equal(h.intervals.size, 0);
  } finally { view.destroy(); h.dom.window.close(); }
}
async function activityDeadline() {
  const h = fixture();
  h.load('portal_refresh_coordinator.js');
  let reads = 0;
  const owner = h.w.PortalRefreshCoordinator.create({
    keepInvalidationDeadline: true,
    fetch: () => ({ready: ++reads > 1}),
    nextDelay: data => data.ready ? null : 150,
  });
  try {
    owner.start();
    await owner.refresh();
    const firstRetry = [...h.timers.keys()];
    assert.equal(firstRetry.length, 1);
    for (let event = 0; event < 10; event++) owner.invalidate({delay: 1500});
    assert.deepEqual([...h.timers.keys()], firstRetry, 'resident events preserve the cold read deadline');
    await h.tick();
    assert.equal(reads, 2);
  } finally { owner.destroy(); h.dom.window.close(); }
}
(async () => { await activityDeadline(); await instances(); await todos(); console.log('PASS instance/Todo network polling lifecycle'); })().catch(error => { console.error(error); process.exitCode = 1; });
