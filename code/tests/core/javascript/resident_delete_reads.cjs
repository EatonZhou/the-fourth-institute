const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {randomUUID} = require('node:crypto');
const {JSDOM} = require('jsdom');
const root = path.resolve(__dirname, '../../../management_portal/static');
const flush = () => new Promise(resolve => setImmediate(resolve));
const deferred = () => {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return {promise, resolve, reject};
};
function fixture() {
  const calls = [], listeners = new Map();
  const f = {calls, projection: null, execute: null};
  const dom = new JSDOM('');
  const context = {
    URLSearchParams, queueMicrotask, setTimeout, clearTimeout, console,
    CustomEvent: dom.window.CustomEvent,
    dispatchEvent: event => { listeners.get(event.type)?.(event); return true; },
    PortalUIPrimitives: {randomUUID}, PortalI18n: {t: String},
    addEventListener: (name, listener) => listeners.set(name, listener),
    PortalInstructionClient: {execute: (name, args) => {
      calls.push({name, args});
      if (name === 'GetResidentChatProjection') {
        return f.projection ? f.projection(args.resident_id) : Promise.resolve({resident_id: args.resident_id});
      }
      if (f.execute) return f.execute(name, args);
      return Promise.resolve(name === 'GetLineage' ? {lineage: {lineage_id: 'lineage_test', revision: 1}} : {});
    }},
  };
  context.window = context;
  dom.window.close();
  vm.createContext(context);
  for (const file of ['portal_resident_service.mjs', 'portal_society_service.js', 'resident_projection.js']) {
    vm.runInContext(fixtureScript(fixtureStaticPath(file)), context);
  }
  f.context = context;
  f.service = context.PortalResidentService;
  f.change = id => listeners.get('portal:change')({detail: {resident_changes: {[id]: ['identity']}}});
  return f;
}

test('mount skips its applied projection but never loses an invalidation during snapshot load', async () => {
  const f = fixture(), projection = f.context.PortalResidentProjection;
  let version = 0;
  f.projection = async resident_id => ({resident_id, version: ++version});
  const applied = await projection.load('resident_one');
  const updates = [];
  const stop = projection.subscribe('resident_one', update => updates.push(update.detail.version), {applied});
  await flush();
  assert.deepEqual(updates, []);
  f.change('resident_one');
  await flush();
  assert.deepEqual(updates, [2]);
  stop();
  const stopStale = projection.subscribe('resident_one', update => updates.push(update.detail.version), {applied});
  await flush();
  assert.deepEqual(updates, [2, 2]);
  stopStale();
  const pending = deferred();
  f.projection = () => pending.promise;
  const current = projection.peek('resident_one');
  const refreshing = projection.load('resident_one', {force:true});
  const stopPending = projection.subscribe('resident_one', update => updates.push(update.detail.version), {applied:current});
  pending.resolve({resident_id:'resident_one', version:3});
  await refreshing;
  await flush();
  assert.deepEqual(updates, [2, 2, 3]);
  stopPending();
});

test('delete gates new reads without waiting for an unbounded existing projection read', async () => {
  const f = fixture(), read = deferred(), write = deferred();
  f.projection = id => id === 'resident_one' ? read.promise : Promise.resolve({resident_id: 'resident_two'});
  f.execute = () => write.promise;
  const first = f.service.projection({residentId: 'resident_one'});
  const deletion = f.service.remove({resident_id: 'resident_one', lineage_id: 'lineage_test'});
  const otherClient = f.service.createClient({api: f.context.PortalAPI});
  const queued = otherClient.projection({residentId: 'resident_one'}).catch(error => error);
  const history = f.service.inputHistory('resident_one').catch(error => error);
  await otherClient.projection({residentId: 'resident_two'});
  assert.equal(f.calls.filter(c => c.name === 'ApplyLineageChanges').length, 1,
    'deletion can commit while an earlier network request is still outstanding');
  read.resolve({resident_id: 'resident_one'});
  await first; await flush();
  assert.equal(f.calls.filter(c => c.name === 'ApplyLineageChanges').length, 1);
  assert.equal(f.calls.filter(c => c.name === 'ListResidentInputHistory').length, 0);
  write.resolve({resident_id: 'resident_one'});
  await deletion;
  for (const error of await Promise.all([queued, history])) {
    assert.equal(error.code, 'resident.deleted');
    assert.equal(error.status, undefined, 'local lifecycle result must not pretend to be an HTTP response');
  }
  await assert.rejects(f.service.projection({residentId: 'resident_one'}), {code: 'resident.deleted'});
  assert.equal(f.calls.filter(c => c.name === 'GetResidentChatProjection' && c.args.resident_id === 'resident_one').length, 1);
});

test('a rejected deletion restores waiting reads and preserves the write error', async () => {
  const f = fixture(), write = deferred();
  f.execute = (name) => name === 'ApplyLineageChanges' ? write.promise : Promise.resolve({items: []});
  const failure = Object.assign(new Error('write forbidden'), {code: 'instruction.forbidden'});
  const deletion = f.service.remove({resident_id: 'resident_one', lineage_id: 'lineage_test'}).catch(error => error);
  const read = f.service.projection({residentId: 'resident_one'});
  const history = f.service.inputHistory('resident_one');
  await flush();
  assert.deepEqual(f.calls.map(c => c.name), ['ApplyLineageChanges']);
  write.reject(failure);
  assert.equal(await deletion, failure);
  await Promise.all([read, history]);
  assert.equal(f.calls.filter(c => c.name === 'GetResidentChatProjection').length, 1);
  assert.equal(f.calls.filter(c => c.name === 'ListResidentInputHistory').length, 1);
});

test('graph deletion gates projection invalidation before the committed callback or refresh', async () => {
  const f = fixture(), write = deferred();
  const updates = [];
  const stop = f.context.PortalResidentProjection.subscribe('resident_one', value => updates.push(value));
  await flush();
  assert.equal(f.calls.filter(c => c.name === 'GetResidentChatProjection').length, 1);
  f.execute = (name) => name === 'ApplyLineageChanges' ? write.promise : Promise.reject(new Error('refresh failed'));
  let deleted = false;
  const graph = f.context.PortalSocietyService.createClient({onResidentsDeleted: () => { deleted = true; stop(); }});
  const deletion = graph.deleteNode({lineage_id: 'lineage_test', resident_id: 'resident_one'}).catch(error => error);
  f.change('resident_one');
  await flush();
  assert.equal(deleted, false);
  assert.equal(f.calls.filter(c => c.name === 'GetResidentChatProjection').length, 1, 'invalidation must not race the write');
  write.resolve({resident_id: 'resident_one'});
  const error = await deletion;
  assert.equal(error.committedMutation.instruction, 'ApplyLineageChanges');
  assert.equal(deleted, true);
  await assert.rejects(f.service.inputHistory('resident_one'), {code: 'resident.deleted'});
  assert.equal(f.calls.filter(c => c.name === 'GetResidentChatProjection').length, 1);
});

test('HATG deletion distinguishes committed, uncommitted and unknown write outcomes', async () => {
  for (const commitState of ['committed', 'not_committed', 'unknown', undefined]) {
    const f = fixture(), notices = [];
    f.context.PortalI18n.text = (parts, ...values) => parts.reduce((s, p, i) => s + p + (values[i] ?? ''), '');
    f.context.PortalUI = {confirm: async () => true};
    const dialogs = fs.readFileSync(path.join(root, 'hatg_resident_dialogs.js'), 'utf8');
    const owner = vm.runInContext(dialogs.replace(/^export const /, 'const ') + '\nPortalHatgResidentDialogs', f.context);
    const node = {id:'resident_one', title:'Temporary resident'};
    const state = {lineage:{lineage_id:'lineage_test', edges:[]}, residents:[node]};
    let writes = 0;
    const dependencies = Object.fromEntries(owner.dependencies.map(name => [name, () => {}]));
    Object.assign(dependencies, {state, currentNode:() => node, nodeResidentId:n => n.id,
      societyService:{deleteNode:async () => {
        writes++;
        throw Object.assign(new Error('owner result'), {body:{error:{commit_state:commitState}}});
      }}, toast:(message,tone) => notices.push({message,tone})});
    const result = await owner.createResidentDialogs(dependencies).removeSelectedNode();
    assert.equal(writes, 1, 'the dialog must not resubmit an uncertain deletion');
    assert.equal(result, commitState === 'committed');
    assert.equal(notices.length, 1);
    assert.equal(notices[0].tone, commitState === 'not_committed' ? 'error' : 'warning');
    if (commitState !== 'not_committed') assert.ok(!notices[0].message.includes('HATG 未改变'));
    if (commitState === 'unknown' || commitState === undefined) {
      assert.ok(notices[0].message.includes('待确认'));
      assert.ok(notices[0].message.includes('勿重复提交'));
    }
    assert.equal(state.residents.length, 1, 'unknown projections are not optimistically rewritten');
  }
});

test('question decisions, answers and cancellations send separate validated payloads', async () => {
  const f = fixture();
  const target = { resident_id: 'resident_111111111111', message_id: 'msg_fixture' };
  await f.service.respondUserInput({...target, action: 'accept', content: {decision: 'allow'}});
  await f.service.respondUserInput({...target, action: 'decline'});
  await f.service.respondUserInput({...target, action: 'answer', answers: {'1': ['yes']}});
  await f.service.respondUserInput({...target, action: 'cancel'});
  assert.deepEqual(JSON.parse(JSON.stringify(f.calls)), [
    {name: 'AnswerResidentRequest', args: {...target, decision: 'accept', content: {decision: 'allow'}}},
    {name: 'AnswerResidentRequest', args: {...target, decision: 'decline'}},
    {name: 'AnswerResidentRequest', args: {...target, answers: {'1': ['yes']}}},
    {name: 'CancelResidentRequest', args: target},
  ]);
});
