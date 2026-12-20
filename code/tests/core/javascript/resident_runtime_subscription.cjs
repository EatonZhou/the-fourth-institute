'use strict';
const fs=require('node:fs'),vm=require('node:vm'),assert=require('node:assert/strict'),test=require('node:test'),path=require('node:path');
const source=fs.readFileSync(path.resolve(__dirname,'../../../management_portal/static/portal_resident_runtime_controller.js'),'utf8');
function projectionFixture() {
  const requests = [], events = {};
  const document = new EventTarget();
  const window = {document, addEventListener(name, fn) { events[name] = fn; },
    PortalResidentService: {projection: ({residentId}) => new Promise(resolve => {
      requests.push({id: residentId, complete: (version, detail) => resolve({resident_id: residentId, version, ...detail})});
    })}};
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname,
    '../../../management_portal/static/resident_projection.js'), 'utf8'), {window, console, queueMicrotask, DOMException});
  return {cache: window.PortalResidentProjection, requests, events, document};
}
test('a facade watches its preference changes without probing a nonexistent Provider session', async () => {
  const {cache, requests, events} = projectionFixture();
  const facade = {family_facade: {family_id: 'family'}, provider_session: {id: ''}};
  const updates = [];
  const emit = resident_changes => events['portal:change']({detail: {resident_changes}});
  const stop = cache.subscribe('facade', update => updates.push(update.detail.version));
  const member = cache.subscribe('member', () => {});
  await new Promise(setImmediate);
  requests[0].complete(1, facade);
  requests[1].complete(1, {provider_session: {id: ''}});
  await new Promise(setImmediate);
  emit({member: ['runtime']});
  await new Promise(setImmediate);
  assert.equal(requests[2].id, 'member');
  requests[2].complete(2, {provider_session: {id: 'bound'}});
  await new Promise(setImmediate);
  for (let i = 0; i < 20; ++i) {
    emit({facade: ['runtime', 'conversation'], member: ['runtime']});
    await new Promise(setImmediate);
  }
  assert.equal(requests.length, 3);
  emit({facade: ['runtime', 'family_preferences']});
  await new Promise(setImmediate);
  assert.equal(requests.length, 4);
  requests[3].complete(2, facade);
  await new Promise(setImmediate);
  assert.deepEqual(updates, [1, 2]);
  stop(); member();
});
test('hidden projections coalesce invalidations and drop removed subscribers and detached results', async () => {
  const {cache, requests, events, document} = projectionFixture();
  const changes = [];
  const visible = value => {
    document.visibilityState = value ? 'visible' : 'hidden';
    document.dispatchEvent(new Event('visibilitychange'));
  };
  const release = cache.subscribe('member', update => changes.push(update.detail.version));
  await Promise.resolve();
  visible(false);
  events['portal:permissions-changed']();
  cache.invalidate('member');
  cache.subscribe('detached', () => assert.fail('removed'))();
  requests[0].complete(1);
  await new Promise(setImmediate);
  assert.equal(requests.length, 1);
  assert.equal(cache.peek('member'), null);
  visible(true);
  await Promise.resolve();
  assert.equal(requests.length, 2);
  assert.equal(requests[1].id, 'member');
  requests[1].complete(2);
  await new Promise(setImmediate);
  assert.deepEqual(changes, [2]);
  release();
});
test('projection joins active reads beyond the 32 completed entry budget', async () => {
  const {cache, requests} = projectionFixture();
  const ids = Array.from({length: 80}, (_, i) => 'resident_' + i);
  const pending = [...ids, ...ids].map(id => cache.load(id));
  assert.equal(requests.length, 80);
  requests.forEach(x => x.complete(1));
  const values = await Promise.all(pending);
  assert.equal(values.length, 160);
  assert.notEqual(values[0], values[80]);
  assert.equal(ids.filter(id => cache.peek(id)).length, 32);
});
test('late projection cannot overwrite or force another read of its successor', async () => {
  const {cache, requests} = projectionFixture();
  const old = cache.load('a');
  cache.invalidate('a');
  const fresh = cache.load('a');
  requests[1].complete(2);
  await fresh;
  requests[0].complete(1);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(requests.length, 2);
  assert.equal((await old).version, 2);
  assert.equal(cache.peek('a').version, 2);
});
test('an identity switch cannot return the new user projection to old readers', async () => {
  const {cache, requests, events} = projectionFixture();
  const old = cache.load('a');
  events['portal:identity-changed']();
  const fresh = cache.load('a');
  const rejected = assert.rejects(old, {name: 'AbortError'});
  requests[0].complete(1);
  requests[1].complete(2);
  await rejected;
  assert.equal((await fresh).version, 2);
});
test('detaching the last view stops the rest of its read chain and releases old details', async () => {
  const f = fixture();
  let finish;
  f.gates.a = new Promise(resolve => { finish = resolve; });
  const pending = f.ctrl.bind('a'), loading = pending.load();
  pending.destroy(); finish(); await loading;
  assert.deepEqual(f.calls, [['projection', 'a']]);
  const ready = f.ctrl.bind('a');
  await ready.load(); ready.destroy();
  const next = f.ctrl.bind('a');
  assert.equal(next.state().detail, undefined);
  next.destroy();
});
function fixture(){
 const calls=[],observers=new Map(),gates={};let fail=false;
 const window={addEventListener(){},PortalI18n:{t:s=>s},PortalUIPrimitives:{randomUUID:()=> 'key'}};
 vm.runInNewContext(source,{window,console});
 const service={projection:async({residentId})=>{calls.push(['projection',residentId]);if(gates[residentId])await gates[residentId];if(fail)throw new Error('offline');return {resident:{resident_id:residentId,backend:'codex'},allows:{RestartSession:true},chat_workspace:{actions:{runtime_settings:{}}}}},runtimeSettings:async id=>{calls.push(['settings',id]);return {settings:{model:'m'},runtime_settings_access:'available',runtime_settings_resident_id:id,runtime_settings_revision:'rev-1'}},runtimeCatalog:async()=>({models:['m']}),observeSessionRestart:(id,callback)=>{observers.set(id,callback);return()=>observers.delete(id)}};
 return {ctrl:window.PortalResidentRuntimeController.create({service}),calls,observers,gates,setFail:v=>fail=v};
}
test('Family overview with an explicit model only loads a catalog when the label needs it', async () => {
  const w = {addEventListener() {}};
  vm.runInNewContext(source, {window: w, console});
  const catalogs = [];
  const ctrl = w.PortalResidentRuntimeController.create({service: {
    projection: async ({residentId}) => ({resident: {resident_id:residentId, backend:'fixture'},
      backend_capabilities:{runtime_capabilities:{settings:residentId === 'speed' ? ['model','service_tier'] : ['model']}},
      chat_workspace:{actions:{runtime_settings:{}}}}),
    runtimeSettings: async id => ({runtime_settings_access:'available', runtime_settings_resident_id:id,
      runtime_settings_revision:'rev',settings:{model:id === 'implicit' ? '' : 'known'}}),
    runtimeCatalog: async ({residentId}) => { catalogs.push(residentId); return {default_model:'default'}; },
  }});
  const rows = ['explicit','implicit','speed'].map(id => ctrl.bind(id, {familySummary:true}));
  for (const row of rows) await row.load();
  assert.deepEqual(catalogs, ['implicit','speed']);
  const chat = ctrl.bind('explicit');
  assert.equal((await chat.load()).catalog.default_model, 'default');
  assert.deepEqual(catalogs, ['implicit','speed','explicit']);
  chat.destroy();
  rows.forEach(row => row.destroy());
});
test('new subscriber receives current state; cache-hit load replays only to its caller',async()=>{
 const f=fixture(),aStates=[],a=f.ctrl.bind('a',{onState:s=>aStates.push(s)});
 assert.equal(aStates.length,1,'subscribe delivers initial state without starting IO');assert.equal(f.calls.length,0);await a.load();
 const before=aStates.length,bStates=[],b=f.ctrl.bind('a',{onState:s=>bStates.push(s)});
 assert.equal(bStates.length,1);assert.equal(bStates[0].settings.model,'m');assert.equal(bStates[0].loading,false);
 const reads=f.calls.length;bStates.length=0;const value=await b.load();
 assert.equal(bStates.length,1,'explicit cached load repaints the calling view');assert.equal(bStates[0].settings.model,value.settings.model);assert.equal(aStates.length,before,'cache replay does not repaint unrelated subscribers');assert.equal(f.calls.length,reads);b.destroy();a.destroy();
});
test('inflight subscribers share loading and completion; destroyed targets stay isolated',async()=>{
 const f=fixture();let release;f.gates.a=new Promise(r=>release=r);const a=f.ctrl.bind('a'),one=a.load(),seen=[];
 const b=f.ctrl.bind('a',{onState:s=>seen.push(s)}),two=b.load();assert.equal(seen.at(-1).loading,true);
 let disposed=0;const stale=f.ctrl.bind('a',{onState:()=>disposed++});const old=stale.load();stale.destroy();const count=disposed;
 const other=[],c=f.ctrl.bind('b',{onState:s=>other.push(s)});await c.load();release();await Promise.all([one,two,old]);
 assert.equal(f.calls.filter(x=>x[0]==='settings'&&x[1]==='a').length,1);assert.equal(seen.at(-1).loading,false);assert.equal(seen.at(-1).settings.model,'m');assert.equal(disposed,count);assert(other.every(s=>s.residentId==='b'));
 const reads=f.calls.length;await stale.load();assert.equal(f.calls.length,reads,'disposed load must not initiate IO');a.destroy();b.destroy();c.destroy();assert.equal(f.observers.size,0);
});
test('failure is delivered to new subscribers and a retry recovers shared state',async()=>{
 const f=fixture(),a=f.ctrl.bind('a');f.setFail(true);await assert.rejects(a.load(),/offline/);
 const seen=[],b=f.ctrl.bind('a',{onState:s=>seen.push(s)});assert.equal(seen.at(-1).error,'offline');assert.equal(seen.at(-1).loading,false);
 f.setFail(false);await b.load();assert.equal(seen.at(-1).error,'');assert.equal(seen.at(-1).settings.model,'m');a.destroy();b.destroy();
});
