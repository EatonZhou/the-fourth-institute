const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const {JSDOM} = require('jsdom');
const STATIC = path.resolve(__dirname, '../../../management_portal/static');
const source = name => fs.readFileSync(fixtureStaticPath(name), 'utf8');
const json = value => JSON.parse(JSON.stringify(value));
const aliases = {theme:'archive.theme',language:'archive.language',page_state:'archive.state',
  interface_history:'archive.history',nav_user:'archive.user',live_tour_session:'archive.tour',
  refresh_channel:'ARCHIVE_REFRESH',refresh_lock_prefix:'ARCHIVE_LOCK:',demo_frame_scope:'archive.frame'};
function fixture(t, compatibility = {browser_identifiers:aliases,format_namespaces:['archive.']}) {
  const dom = new JSDOM('<!doctype html><html><head><title data-portal-site-title="[]"></title></head><body></body></html>',
    {url:'https://canonical.fixture.invalid/',runScripts:'outside-only'});
  t.after(()=>dom.window.close());
  const w=dom.window;
  w.__PORTAL_SITE__={site_name:'Current site',compatibility};
  w.matchMedia=()=>({matches:false,addEventListener(){},removeEventListener(){}});
  return w;
}
test('configured aliases never redirect native storage or migrate old content', t => {
  const w=fixture(t);
  const old={
    [aliases.page_state+'.operator.home']:JSON.stringify({text:'OLD BUSINESS BODY'}),
    [aliases.theme]:'dark',[aliases.language]:'en',[aliases.interface_history]:JSON.stringify({text:'OLD HISTORY'}),
  };
  for(const [key,value] of Object.entries(old)) w.localStorage.setItem(key,value);
  w.sessionStorage.setItem(aliases.nav_user,'old-actor');
  w.sessionStorage.setItem(aliases.live_tour_session,'OLD SESSION BODY');
  const reads=[];
  const get=w.Storage.prototype.getItem;
  w.Storage.prototype.getItem=function(key){reads.push(key);return get.call(this,key);};
  w.eval(source('portal_state.js'));
  assert.deepEqual(json(w.PortalState.read('home','operator',{})),{});
  w.PortalState.write('home','operator',{text:'CURRENT BODY'});
  w.eval(source('portal_identity.js'));
  assert.equal(w.PortalIdentity.username(),'');
  for(const name of ['portal_text.js','portal_translations.js','portal_i18n.js','portal_theme.js']) w.eval(source(name));
  assert.equal(w.PortalTheme.mode(),'auto');
  assert.equal(w.PortalLiveTourSessionStore.readRaw(),'');
  assert.equal(w.PortalCompatibility.identifier('language'),'tfi.portal.language');
  assert.equal(w.PortalCompatibility.identifier('demo_frame_scope'),'tfi.portal-demo-frame');
  assert.equal(reads.some(key=>key.startsWith('archive.')),false);
  for(const [key,value] of Object.entries(old)) assert.equal(get.call(w.localStorage,key),value);
  assert.equal(get.call(w.sessionStorage,aliases.live_tour_session),'OLD SESSION BODY');
  assert.deepEqual(JSON.parse(get.call(w.localStorage,'tfi.portal.pageState.v1.operator.home')),{text:'CURRENT BODY'});
});
test('browser identities survive malformed deployment mappings without a format helper', t => {
  for(const compatibility of [{browser_identifiers:aliases,format_namespaces:['archive.']},null,
    {browser_identifiers:[],format_namespaces:'archive.'}]) {
    const w=fixture(t,compatibility);
    // A prior compatibility helper must not survive a new canonical load.
    w.PortalCompatibility={identifier:()=> 'archive.state',schemaMatches:()=>true};
    w.eval(source('portal_state.js'));
    const api=w.PortalCompatibility;
    assert(Object.isFrozen(api));
    assert.equal(api.identifier('theme'),'tfi.portal.theme');
    assert.throws(()=>api.identifier('private_token'),/Unknown browser identifier/);
    assert.equal(api.schemaMatches, undefined);
  }
});
test('a replaced identity request cannot overwrite a newer account or re-open a cleared one', async t => {
  const w = fixture(t);
  const requests = [], events = [];
  w.PortalAPI = {get: () => new Promise((resolve, reject) => requests.push({resolve, reject}))};
  w.eval(source('portal_state.js'));
  w.eval(source('portal_identity.js'));
  const identity = w.PortalIdentity;
  w.addEventListener(identity.eventName, () => events.push(identity.username()));
  const old = identity.load();
  const failed = identity.load({force: true});
  const current = identity.load({force: true});
  requests[2].resolve({username: 'current'});
  await current;
  requests[1].reject(new Error('superseded'));
  await assert.rejects(failed, /superseded/);
  requests[0].resolve({username: 'old'});
  assert.equal((await old).username, 'current');
  assert.equal((await identity.load()).username, 'current');
  assert.equal(requests.length, 3);
  const last = identity.load({force: true});
  identity.clear();
  requests[3].resolve({username: 'current'});
  await assert.rejects(last, {name: 'AbortError'});
  assert.deepEqual(events, ['current', '']);
});

test('account changes cancel queued preferences and isolate late reads and writes', async t => {
  const w = fixture(t);
  const operations = [];
  let username = 'first';
  w.PortalAPI = {get: async () => ({username, preferences: {owner: username}})};
  w.PortalInstructionClient = {execute: name => new Promise(resolve => operations.push({name, resolve}))};
  w.PortalUIPrimitives = {randomUUID: () => 'preference-write'};
  w.eval(source('portal_state.js'));
  w.eval(source('portal_identity.js'));
  const identity = w.PortalIdentity;
  await identity.load();
  const read = identity.loadPreferences({force: true});
  await new Promise(setImmediate);
  const save = identity.savePreferences({theme: 'dark'}, {immediate: true});
  const queued = identity.savePreferences({theme: 'light'});
  const cancelled = Promise.all([read, save, queued].map(task => assert.rejects(task, {name: 'AbortError'})));
  username = 'second';
  await identity.load({force: true});
  for (const op of operations) op.resolve({preferences: {owner: 'first'}});
  await cancelled;
  assert.deepEqual(operations.map(op => op.name), ['GetPortalPreferences', 'UpdatePortalPreferences']);
  assert.deepEqual(json(identity.preferences()), {owner: 'second'});
  assert.equal((await identity.savePreferences({})).owner, 'second');
});

test('a late session snapshot cannot undo preferences saved while it was loading', async t => {
  const w = fixture(t);
  w.eval(source('portal_state.js'));
  w.eval(source('portal_identity.js'));
  const identity = w.PortalIdentity;
  w.PortalAPI = {get: async () => ({username: 'same', preferences: {appearance: {language: 'en'}}})};
  await identity.load();
  let finish;
  w.PortalAPI.get = () => new Promise(resolve => { finish = resolve; });
  const restore = identity.load({force:true});
  w.PortalUIPrimitives = {randomUUID: () => 'write'};
  w.PortalInstructionClient = {execute: async (_, patch) => patch};
  const saved = await identity.savePreferences({appearance:{language:'zh-CN'}}, {immediate:true});
  let event;
  w.addEventListener(identity.eventName, e => { event = e.detail.identity; });
  finish({username:'same', display_name:'updated', preferences:{appearance:{language:'en'}}});
  assert.equal((await restore).display_name, 'updated');
  assert.deepEqual(json(identity.preferences()), json(saved));
  assert.deepEqual(json(event.preferences), json(saved));
});

test('shared reads without locks respect freshAfter and permission changes', async t => {
  const w = fixture(t);
  w.PortalIdentity = {username: () => 'operator'};
  let now = 5;
  w.Date.now = () => now;
  w.eval(source('portal_refresh_coordinator.js'));
  const shared = w.PortalRefreshCoordinator.createSharedFetcher('views');
  let end;
  const stale = shared.fetch('index', () => new Promise(resolve => { end = resolve; }));
  await Promise.resolve();
  now++;
  const latest = shared.fetch('index', () => 'new', {freshAfter: now});
  end('old');
  await stale;
  assert.equal(await latest, 'new');
  assert.equal(await shared.fetch('index', () => 'unexpected', {maxAgeMs: 100}), 'new');
  const inflight = shared.fetch('private', () => new Promise(resolve => { end = resolve; }));
  await Promise.resolve();
  w.dispatchEvent(new w.Event('portal:permissions-changed'));
  end('previous');
  assert.equal(await inflight, undefined);
  assert.equal(await shared.fetch('index', () => 'revalidated', {maxAgeMs: 100}), 'revalidated');
});

test('refresh channels and locks use canonical identifiers even with external old mappings', async t => {
  const w=fixture(t);w.eval(source('portal_state.js'));
  const channels=[],locks=[];
  w.BroadcastChannel=class {constructor(name){channels.push(name)} addEventListener(){}removeEventListener(){}close(){}postMessage(){}};
  w.PortalIdentity={username:()=> 'operator'};
  w.navigator.locks={request:async(name,fn)=>{locks.push(name);return fn();}};
  w.eval(source('portal_refresh_coordinator.js'));
  assert.equal(await w.PortalRefreshCoordinator.createSharedFetcher().fetch('value',()=>23),23);
  assert.deepEqual(channels,['tfi-portal-refresh']);
  assert.deepEqual(locks,['tfi-refresh:["tfi-portal-refresh","operator","value"]']);
});
test('public site object filters private fields and omits compatibility fields', t => {
  const w=fixture(t),paths={projects:'/current/projects',lineages:'/current/lineages',test_results_root:'/current/results',private_path:'/private'};
  const input={site_name:'Current site',paths,compatibility:{browser_identifiers:aliases,format_namespaces:['archive.']},deployment:{secret:'PRIVATE'}};
  w.eval(source('portal_site.js')+'('+JSON.stringify(input)+');');
  const site=w.__PORTAL_SITE__;
  assert.deepEqual(json(site),{site_name:'Current site',paths:{projects:'/current/projects',lineages:'/current/lineages',test_results_root:'/current/results'}});
  for(const value of [site,site.paths,w.PortalSite]) assert(Object.isFrozen(value));
  assert.equal(w.PortalSite.name(),'Current site');
  assert.throws(()=>w.eval('"use strict";__PORTAL_SITE__.compatibility.browser_identifiers.theme="archive.theme";'));
});
