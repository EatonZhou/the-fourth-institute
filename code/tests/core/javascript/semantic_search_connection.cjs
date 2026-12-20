const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');

const flush = () => new Promise(setImmediate);

function fixture() {
  const dom = new JSDOM('<input id="query"><button id="start"></button><div id="jobs"></div>', {
    runScripts: 'outside-only',
  });
  const {window} = dom;
  const timers = new Map(), notices = [], requests = [];
  let sequence = 0, searches = [], getError = null, postError = null;
  Object.defineProperty(window.document, 'hidden', {value: false});
  window.setTimeout = (callback, delay) => {
    const id = ++sequence;
    timers.set(id, {callback, delay});
    return id;
  };
  window.clearTimeout = id => timers.delete(id);
  window.EventSource = function () {};
  window.PortalEvents = {isConnected: () => true};
  const template = (parts, ...values) => parts.reduce((text, part, i) => text + part + (values[i] ?? ''), '');
  window.PortalI18n = {t: value => value, text: template, html: template};
  window.PortalUIPrimitives = {escapeHtml: value => String(value ?? '')};
  window.PortalUI = {
    toast: (message, level) => notices.push({message, level}),
    errorMessage: (label, error) => `${label}失败：${error.message}`,
  };
  const client = {
    get: async url => {
      requests.push(['GET', url]);
      if (getError) throw getError;
      return {searches};
    },
    post: async (url, body) => {
      requests.push(['POST', url, body]);
      if (postError) throw postError;
      return {search_id: 'search_test', query: body.query, status: 'queued'};
    },
  };
  for (const file of ['portal_refresh_coordinator.js', 'portal_semantic_search.js']) {
    window.eval(fixtureScript(fixtureStaticPath(file)));
  }
  return {
    window, timers, notices, requests,
    searches: value => { searches = value; },
    getError: value => { getError = value; },
    postError: value => { postError = value; },
    create: (options = {}) => window.PortalSemanticSearch.create({
      input: 'query', button: 'start', panel: 'jobs', client, projectionScope: 'repo',
      urls: {list: '/searches', start: '/start', refresh: '/refresh', delete: '/delete'},
      ...options,
    }),
    event: name => window.dispatchEvent(new window.Event(name)),
    async tick(delay) {
      const entry = [...timers].find(([, timer]) => timer.delay === delay);
      assert.ok(entry, `expected timer at ${delay}ms`);
      timers.delete(entry[0]); entry[1].callback();
      await flush();
    },
    close: () => dom.window.close(),
  };
}

test('catalog requests personal history on entry and refresh, plus only the linked search', async t => {
  const f = fixture();
  const calls = [];
  const operations = f.window.PortalSemanticSearch.catalogOperations('skill', async (name, args) => {
    calls.push([name, {...args}]);
    return {searches: args.include_search_id
      ? [{search_id: args.include_search_id, query: 'shared', status: 'done', result_count: 1}]
      : []};
  });
  const search = f.create({operations});
  t.after(() => { search.destroy(); f.close(); });
  await search.load();
  const personal = {resource_scope: 'skill', mine_only: true};
  assert.deepEqual(calls.shift(), ['ListCatalogSemanticSearches', personal]);
  assert.equal(f.window.document.querySelector('.portalSemanticItem'), null);
  search.destroy();
  const linked = f.create({operations, initialActiveId: 'search_0123456789ab'});
  t.after(() => linked.destroy());
  await linked.load();
  assert.deepEqual(calls.shift(), ['ListCatalogSemanticSearches',
    {...personal, include_search_id: 'search_0123456789ab'}]);
  assert.equal(linked.activeJob().query, 'shared');
  linked.clearActive();
  await linked.load({fresh: true});
  assert.deepEqual(calls.shift(), ['ListCatalogSemanticSearches', personal]);
  assert.equal(f.window.document.querySelector('.portalSemanticItem'), null);
});

test('starting a search only clears the submitted query after acceptance', async t => {
  const f = fixture();
  const input = f.window.document.querySelector('#query');
  const row = {search_id:'saved', status:'done', result_count:1};
  let submit = async () => { throw Error('rejected'); };
  const search = f.create({initialActiveId:'saved', onStart:() => { input.value = ''; }, operations:{
    list: async () => ({searches:[row]}),
    start: () => submit(),
  }});
  t.after(() => { search.destroy(); f.close(); });
  assert.deepEqual((await search.load()).searches, [row]);
  input.value = 'first';
  await assert.rejects(search.start(), /rejected/);
  assert.equal(search.activeId(), 'saved');
  assert.equal(input.value, 'first');
  let finish;
  submit = () => new Promise(resolve => { finish = resolve; });
  const pending = search.start();
  input.value = 'second';
  finish({search_id:'first', status:'queued'});
  await pending;
  assert.equal(input.value, 'second');
  assert.equal(search.activeId(), 'saved');
  submit = async () => ({search_id:'second', status:'queued'});
  await search.start();
  assert.equal(input.value, '');
  assert.equal(search.activeId(), '');
});

test('rejected refresh preserves selected results and repeated clicks issue one request', async t => {
  const f = fixture();
  const row = {search_id:'saved', status:'done', result_count:1, results:[{resource_id:'r'}]};
  let reject, requests = 0;
  const search = f.create({initialActiveId:'saved', operations:{
    list: async () => ({searches:[row]}),
    refresh: () => new Promise((_, fail) => { ++requests; reject = fail; }),
  }});
  t.after(() => { search.destroy(); f.close(); });
  await search.load();
  const click = () => f.window.document.querySelector('[data-semantic-refresh]').click();
  click(); click();
  reject(Error('rejected'));
  await flush();
  assert.equal(search.activeId(), 'saved');
  assert.equal(requests, 1);
  assert.equal(f.notices.length, 1);
  assert.equal(f.window.document.querySelector('[data-semantic-refresh]').disabled, false);
});

test('a list read begun before a committed change cannot revive a deletion or lose a new search', async t => {
  const f = fixture();
  const old = {search_id:'old', status:'done', result_count:1};
  let list = async () => ({searches:[old]});
  const search = f.create({operations:{
    list: () => list(),
    start: async () => ({search_id:'new', status:'queued'}),
    remove: async () => ({}),
  }});
  t.after(() => { search.destroy(); f.close(); });
  await search.load();
  let reply;
  list = () => new Promise(resolve => { reply = resolve; });
  const pending = search.load({fresh:true});
  await flush();
  f.window.document.querySelector('[data-semantic-delete]').click();
  await flush();
  f.window.document.querySelector('#query').value = 'new';
  await search.start();
  reply({searches:[old]});
  await pending;
  assert.deepEqual(Array.from(search.jobs(), job => job.search_id), ['new']);
});

test('a deleted search stays deleted even if an earlier refresh finishes later', async t => {
  const f = fixture();
  const row = {search_id:'old', status:'done', result_count:1};
  let finish;
  const search = f.create({operations:{
    list: async () => ({searches:[row]}),
    refresh: () => new Promise(resolve => { finish = resolve; }),
    remove: async () => ({}),
  }});
  t.after(() => { search.destroy(); f.close(); });
  await search.load();
  f.window.document.querySelector('[data-semantic-refresh]').click();
  f.window.document.querySelector('[data-semantic-delete]').click();
  await flush();
  assert.equal(search.jobs().length, 0);
  finish({...row, status:'queued'});
  await flush();
  assert.equal(search.jobs().length, 0);
});

test('destroy barrier prevents deletion after pending confirmation', async t => {
  const f = fixture();let confirm;
  const search = f.create({confirmRemove: () => new Promise(resolve => { confirm = resolve; })});
  t.after(() => { search.destroy(); f.close(); });
  f.searches([{search_id: 'search_test', query: 'fixture', status: 'done'}]);
  await search.load();
  f.window.document.querySelector('[data-semantic-delete]').click();
  assert.equal(typeof confirm, 'function');
  search.destroy();confirm(true);await flush();await flush();
  assert.equal(f.requests.filter(item => item[0] === 'POST').length, 0, 'destroyed component cannot dispatch a confirmed delete');
});

test('destroy barrier retains live approval, rejection and already-dispatched semantics', async t => {
  const f = fixture();let approved = false, confirm;
  const search = f.create({confirmRemove: () => approved ? true : new Promise(resolve => { confirm = resolve; })});
  t.after(() => { search.destroy(); f.close(); });
  f.searches([{search_id: 'search_test', query: 'fixture', status: 'done'}]);
  await search.load();
  f.window.document.querySelector('[data-semantic-delete]').click();
  confirm(false);await flush();
  assert.equal(f.requests.filter(item => item[0] === 'POST').length, 0);
  approved = true;
  f.window.document.querySelector('[data-semantic-delete]').click();await flush();
  assert.equal(f.requests.filter(item => item[0] === 'POST' && item[1] === '/delete').length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(f.requests.find(item => item[0] === 'POST')[2])), {search_id: 'search_test'});
  search.destroy();
  assert.equal(f.requests.filter(item => item[0] === 'POST').length, 1, 'destroy does not issue rollback or replay');
});

test('opening a catalog without searching survives event disconnects and keeps polling', async t => {
  const f = fixture();
  const search = f.create(); t.after(() => { search.destroy(); f.close(); });
  await search.load();
  for (let attempt = 0; attempt < 3; attempt++) {
    f.event('portal:events-error');
    await f.tick(0);
    await f.tick(5000);
  }
  assert.equal(f.notices.length, 0);
  assert.ok(f.requests.length >= 4, 'disconnected subscription still reads snapshots');
  assert.ok(f.requests.every(([method]) => method === 'GET'), 'opening a page never starts a search');
  search.destroy();
  assert.equal(f.timers.size, 0);
});

test('event recovery preserves saved results and resumes projection updates', async t => {
  const f = fixture();
  const job = {search_id: 'saved', query: 'test', status: 'done', result_count: 1,
    results: [{resource_id: 'repo_test'}]};
  f.searches([job]);
  const errors = [];
  const search = f.create({initialActiveId: 'saved', onError: error => errors.push(error)});
  t.after(() => { search.destroy(); f.close(); });
  await search.load();
  f.event('portal:events-error');
  await f.tick(0);
  assert.equal(search.activeId(), 'saved');
  assert.equal(search.resultFor('repo_test').rank, 1);
  assert.equal(errors.length, 0);
  await f.tick(5000);
  f.event('portal:events-ready');
  await f.tick(100);
  f.searches([{...job, query: 'updated'}]);
  f.window.dispatchEvent(new f.window.CustomEvent('portal:change', {
    detail: {projection_changes: {'semantic-search': {saved: ['scope:repo']}}},
  }));
  await f.tick(100);
  assert.equal(search.activeJob().query, 'updated');
  assert.equal(errors.length, 0);
});

test('real list and explicit search action failures remain visible', async t => {
  const f = fixture();
  f.searches([{search_id: 'saved', query: 'saved', status: 'done', result_count: 1}]);
  const search = f.create(); t.after(() => { search.destroy(); f.close(); });
  await search.load();
  // Even an identical error string from an HTTP request is a real read failure.
  f.getError(new Error('Portal event stream unavailable'));
  await assert.rejects(search.load({fresh: true}), /Portal event stream unavailable/);
  assert.equal(f.notices.length, 1);
  assert.equal(search.jobs().length, 1, 'failed read retains existing results');
  f.postError(new Error('operation rejected'));
  f.window.document.getElementById('query').value = 'test query';
  for (const selector of ['#start', '[data-semantic-refresh]', '[data-semantic-delete]']) {
    f.window.document.querySelector(selector).click();
    await flush();
  }
  assert.equal(f.notices.length, 4);
  assert.ok(f.notices.slice(1).every(item => item.message.includes('operation rejected')));
});

test('coordinator identifies subscription errors independently of refresh/apply errors', async t => {
  const f = fixture();
  const errors = [];
  let callbacks, failFetch = true, failSubscribe = false;
  const owner = f.window.PortalRefreshCoordinator.create({
    subscribe(value) {
      if (failSubscribe) throw new Error('subscribe failed');
      callbacks = value;
      value.onOpen();
      return () => {};
    },
    fetch: () => { if (failFetch) throw new Error('read failed'); return {}; },
    apply: () => { throw new Error('apply failed'); },
    onError: (error, context) => errors.push([error.message, context.source]),
  });
  t.after(() => { owner.destroy(); f.close(); });
  owner.start();
  await assert.rejects(owner.refresh(), /read failed/);
  failFetch = false;
  await assert.rejects(owner.refresh(), /apply failed/);
  callbacks.onUpdate({}); await flush();
  callbacks.onError(new Error('stream failed'));
  failSubscribe = true; owner.reconnect();
  assert.deepEqual(errors, [
    ['read failed', 'refresh'], ['apply failed', 'refresh'], ['apply failed', 'apply'],
    ['stream failed', 'subscription'], ['subscribe failed', 'subscription'],
  ]);
  owner.destroy();
  callbacks.onError(new Error('late stream error'));
  assert.equal(errors.length, 5, 'stale callback cannot report an error');
});

test('authorized task change rereads the saved search without dispatching it', async t => {
  const f = fixture();
  const job = {search_id: 'saved', query: 'original', status: 'done', result_count: 1};
  f.searches([job]);
  const search = f.create({initialActiveId: 'saved'});
  t.after(() => { search.destroy(); f.close(); });
  await search.load();
  f.searches([{...job, query: 'after commit'}]);
  f.window.dispatchEvent(new f.window.CustomEvent('portal:change', {
    detail: {domains: ['task'], task_changes: [{kind: 'semantic-search', task_id: 'generation', subject: 'saved'}]},
  }));
  await f.tick(100);
  assert.equal(search.jobs()[0].query, 'after commit');
  assert.ok(f.requests.every(([method]) => method === 'GET'));
});
