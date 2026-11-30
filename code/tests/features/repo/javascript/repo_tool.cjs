const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');
const {staticPath} = require('../../../support/frontend_fixture_paths.cjs');

function client(requestResult) {
  let id = 0;
  const window = {PortalI18n: {message: text => text}, PortalAPI: {requestResult},
    PortalUIPrimitives: {randomUUID: () => String(++id)}, dispatchEvent() {}};
  const context = {window, PortalUIPrimitives: window.PortalUIPrimitives, CustomEvent: class {},
    setTimeout, clearTimeout, DOMException, crypto};
  for (const file of ['portal_instruction_client.js', 'repo_tool.js']) {
    vm.runInNewContext(fs.readFileSync(staticPath(file), 'utf8'), context);
  }
  return window.PortalRepoTool;
}

test('one user action retains its key through pending and explicit replay', async () => {
  const calls = [];
  const api = client(async (url, {body}) => {
    assert.equal(url, '/api/tools/execute');
    calls.push(body);
    const pending = calls.length === 1;
    return {response: {ok: !pending, status: pending ? 409 : 200}, payload: pending
      ? {status:'failed',error:{code:'instruction.in_progress',message:'pending'}}
      : {status:'committed',result:{receipt:{hash:'saved'}}}};
  });
  const save = api.mutation('WriteRepoFile', {repo_id:'repo_123456789abc',path:'file',content:''});
  assert.equal((await save()).hash, 'saved');
  await save();
  assert.equal(calls.length, 3);
  assert.ok(calls.every(call => call.tool === 'builtin:repo' && call.operation === 'WriteRepoFile'
    && call.idempotency_key === calls[0].idempotency_key));
});

test('aborting a Repo catalog read reaches the active request', async () => {
  const controller = new AbortController();
  const api = client((_url, {body,signal}) => new Promise((_resolve,reject) => {
    assert.equal(body.operation, 'GetRepoAutomationStatus');
    assert.equal(body.idempotency_key, undefined);
    assert.equal(signal, controller.signal);
    signal.addEventListener('abort', () => reject(signal.reason), {once:true});
  }));
  const pending = api.read('GetRepoAutomationStatus', {repo_ids:['repo_123456789abc']}, {signal:controller.signal});
  controller.abort();
  await assert.rejects(pending, {name:'AbortError'});
});

test('sync replay refreshes the authorized view with a separate read and no mutation key', async () => {
  const calls = [];
  const api = client(async (_url, {body}) => {
    calls.push(body);
    const result = body.operation === 'SyncRepo'
      ? {receipt:{operation:'fetch',id:'repo_123456789abc'}}
      : {data:{current_branch:'current'}};
    return {response:{ok:true,status:200},payload:{status:'committed',replayed:true,result}};
  });
  const args = {repo_id:'repo_123456789abc',operation:'fetch'};
  const view = await api.mutation('SyncRepo', args, {idempotencyKey:'original'})();
  assert.equal(view.workspace.current_branch, 'current');
  assert.deepEqual(calls.map(c => c.operation), ['SyncRepo','GetRepoWorkspace']);
  assert.equal(calls[0].idempotency_key, 'original');
  assert.equal(calls[1].idempotency_key, undefined);
});
