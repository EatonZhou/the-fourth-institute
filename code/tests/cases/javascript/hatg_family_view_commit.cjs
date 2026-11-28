'use strict';
const assert = require('node:assert/strict');
const vm = require('node:vm');
const test = require('node:test');
const {readHatgModule, createHatgModule} = require('./hatg_modules.cjs');
function harness(resultField = 'facade_resident_id') {
  let release, fail, puts = 0, reveals = 0, requests = 0;
  const timers = new Map(); let timer = 0;
  const state = {lineage: {lineage_id: 'lineage_a'}};
  const toast = () => {};
  const context = vm.createContext({console: {warn() {}},
    window: {requestAnimationFrame: fn => fn(),
      setTimeout: fn => {timers.set(++timer, fn); return timer;}, clearTimeout: id => timers.delete(id),
      PortalI18n: {t: s => s}, PortalIdentity: {putUIAssociation: () => {
        puts++; return new Promise((resolve, reject) => {release = resolve; fail = reject;});
      }}},
  });
  // The personal view preference store and the edit that reveals a new Family
  // are the production layout and program edit modules'.
  vm.runInContext(readHatgModule('hatg_layout.js'), context);
  vm.runInContext(readHatgModule('hatg_program_edits.js'), context);
  const layout = createHatgModule(context.window.PortalHatgLayout, 'createLayout', {state, toast});
  context.scheduleHatgViewPreferenceSave = layout.scheduleHatgViewPreferenceSave;
  context.applyProgramMutation = createHatgModule(context.window.PortalHatgProgramEdits, 'createProgramEdits', {
    state, toast, separateGraphObject: () => Promise.resolve(null),
    renderProgramInspector() {}, renderLineageSurface() {},
    commitLineage(lineage) {state.lineage = lineage;},
    lineageEditQueue: {capture: id => id, isCurrent: id => id === state.lineage.lineage_id,
      enqueue: (_intent, operation) => operation()},
    programFeature: {beginMutation() {}, endMutation() {}},
    flushHatgViewPreferenceSave: layout.flushHatgViewPreferenceSave,
  }).applyProgramMutation;
  state.graphController = {ensureNodeVisible(id, options) {
    reveals++; assert.equal(id, 'resident_outer'); assert.equal(options.persist, true);
    context.scheduleHatgViewPreferenceSave('lineage_a', {viewport: {centerX: 5, centerY: 6, k: 1.45}});
  }};
  return {context, timers, release: () => release({}), fail: () => fail(Error('save unavailable')),
    counts: () => ({puts, reveals, requests}),
    apply: () => context.applyProgramMutation(async () => {
      requests++; return {lineage: {...state.lineage}, [resultField]: 'resident_outer'};
    })};
}
const tick = () => new Promise(resolve => setImmediate(resolve));
test('Family application resolves only after its revealed camera is saved', async () => {
  const h = harness(); let done = false;
  const pending = h.apply().then(result => {done = true; return result;});
  await tick();
  assert.deepEqual(h.counts(), {puts: 1, reveals: 1, requests: 1});
  assert.equal(h.timers.size, 0, 'structural completion flushes the debounce');
  assert.equal(done, false, 'the creation form stays busy through persistence');
  h.release(); assert.equal((await pending).facade_resident_id, 'resident_outer');
});
test('preference failure cannot turn a committed Family into a retryable creation', async () => {
  const h = harness(); const pending = h.apply(); await tick(); h.fail();
  assert.equal((await pending).facade_resident_id, 'resident_outer');
  assert.equal(h.counts().requests, 1);
});
test('Functionalize reveals the replacement block and persists its view before completion', async () => {
  const h = harness('function_block_id'); let done = false;
  const pending = h.apply().then(result => {done = true; return result;});
  await tick();
  assert.deepEqual(h.counts(), {puts: 1, reveals: 1, requests: 1});
  assert.equal(done, false);
  h.release();
  assert.equal((await pending).function_block_id, 'resident_outer');
});
test('a committed Function Block is not resubmitted when saving its view fails', async () => {
  const h = harness('function_block_id'); const pending = h.apply();
  await tick(); h.fail();
  assert.equal((await pending).function_block_id, 'resident_outer');
  assert.equal(h.counts().requests, 1);
});

test('HATG navigation shares preference reads and respects identity, refresh and local edits', async () => {
  let actor = 'alice', reads = 0, pending = null, fail = false;
  const identity = name => 'resident_' + ({alicea: '1', aliceb: '2', boba: '3', bobb: '4', local: '5'}[name] || '6').repeat(12);
  const ids = id => ({expanded_family_facade_ids: [identity(id)]});
  const payload = (value = actor) => ({items: ['a', 'b'].map(key => ({key, value: ids(value + key)}))});
  const window = {clearTimeout() {}, setTimeout: () => 1, PortalI18n: {t: x => x}, PortalIdentity: {
    username: () => actor,
    async listUIAssociations() {
      reads++;
      if (fail) { fail = false; throw Error('offline'); }
      return pending || payload();
    },
    async putUIAssociation() {},
  }};
  const context = vm.createContext({window, console});
  vm.runInContext(readHatgModule('hatg_layout.js'), context);
  const view = createHatgModule(window.PortalHatgLayout, 'createLayout', {});
  const names = async (id, options) => Array.from((await view.loadHatgViewPreference(id, options)).expanded_family_facade_ids);
  assert.deepEqual((await Promise.all([names('a'), names('b')])).flat(), [identity('alicea'), identity('aliceb')]);
  await names('a');
  await names('b');
  assert.equal(reads, 1, 'four same-account switches issue one namespace request');
  await names('b', {force: true});
  assert.equal(reads, 2, 'an explicit refresh obtains current preferences');

  let release;
  pending = new Promise(resolve => { release = resolve; });
  const stale = names('a', {force: true});
  await tick();
  actor = 'bob';
  pending = null;
  assert.deepEqual(await names('a'), [identity('boba')]);
  release(payload('alice'));
  assert.deepEqual(await stale, [], 'late responses from a previous account cannot reappear');
  fail = true;
  assert.deepEqual(await names('b', {force: true}), []);
  assert.deepEqual(await names('b'), [identity('bobb')], 'a failed read is retried');

  pending = new Promise(resolve => { release = resolve; });
  const beforeEdit = names('a', {force: true});
  await tick();
  view.scheduleHatgViewPreferenceSave('a', ids('local'));
  release(payload('stale'));
  assert.deepEqual(await beforeEdit, [identity('local')], 'a pending read cannot overwrite an adjustment');
  pending = null;
  await view.flushHatgViewPreferenceSave('a');
  const beforeSaveRead = reads;
  await names('b');
  assert.equal(reads, beforeSaveRead + 1, 'a write invalidates the namespace response');
});
