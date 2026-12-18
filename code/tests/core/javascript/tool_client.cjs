const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const calls = [];
let responses = [];
const window = {
  PortalI18n: {message: value => value, requestLanguage: () => 'zh'},
  PortalAPI: {get: async endpoint => { assert.equal(endpoint, '/api/tools'); return {tools: []}; }, requestResult: async (endpoint, options) => {
    calls.push({endpoint, options});
    const next = responses.shift();
    if (next instanceof Error) throw next;
    return next;
  }},
  dispatchEvent() {}, location: {assign() {}},
};
const context = vm.createContext({window, console, AbortController,
  crypto: require('node:crypto').webcrypto, CustomEvent: class {},
  setTimeout: callback => setTimeout(callback, 0), clearTimeout});
vm.runInContext(fs.readFileSync(path.join(__dirname,
  '../../../management_portal/static/portal_instruction_client.js'), 'utf8'), context);
const ok = result => ({response: {ok: true, status: 200}, payload: {status: 'committed', result}});

(async () => {
  assert.deepEqual(await window.PortalToolClient.list(), {tools: []});
  responses = [ok({users: []})];
  await window.PortalInstructionClient.execute('ListUsers');
  assert.equal(calls[0].endpoint, '/api/instructions/execute');
  assert.equal(calls[0].options.body.instruction, 'ListUsers');
  responses = [{response: {ok: false, status: 503}, payload: {
    status: 'failed', error: {code: 'instruction.projection_pending'}}}, ok({pulse: {}})];
  await window.PortalToolClient.execute('builtin:pulse', 'PublishPulseItem',
    {source_period: 'daily', source_key: 'day', item_id: 'item'},
    {idempotencyKey: 'one-publish', expectedVersion: 7});
  assert.equal(calls.length, 3);
  for (const call of calls.slice(1)) {
    assert.equal(call.endpoint, '/api/tools/execute');
    assert(!('schema' in call.options.body));
    assert.equal(call.options.body.tool, 'builtin:pulse');
    assert.equal(call.options.body.operation, 'PublishPulseItem');
    assert.equal(call.options.body.idempotency_key, 'one-publish');
    assert.equal(call.options.body.expected_version, 7);
    assert(!('instruction' in call.options.body));
  }
  responses = [{response: {ok: false, status: 403}, payload: {status: 'failed',
    call_id: 'operation-denied', error: {code: 'instruction.forbidden', message: 'revoked'}}}];
  await assert.rejects(window.PortalToolClient.execute('builtin:pulse', 'GetPulse',
    {user_id: 'alice'}), error => error.code === 'instruction.forbidden'
      && error.instructionId === 'operation-denied');
  assert.equal(calls.length, 4);
  const busy = {response: {ok: false, status: 503}, payload: {status: 'failed', error: {
    code: 'instruction.owner_unavailable', details: {reason: 'database.busy'},
    retryable: true, commit_state: 'not_committed',
  }}};
  const mailbox = () => window.PortalInstructionClient.execute('GetMailbox', {resident_id: 'resident_a'});
  responses = [busy, ok({pending: ['a', 'b']})];
  assert.deepEqual(await mailbox(), {pending: ['a', 'b']});
  responses = [busy, busy, busy];
  await assert.rejects(mailbox(), error => error.details.reason === 'database.busy');
  assert.equal(responses.length, 0);
  for (const overrides of [{commit_state: 'unknown'}, {retryable: false}, {details: {reason: 'lineage.busy'}}]) {
    responses = [{...busy, payload: {error: {...busy.payload.error, ...overrides}}}, ok({})];
    await assert.rejects(mailbox(), error => error.code === 'instruction.owner_unavailable');
    assert.equal(responses.length, 1);
  }
  responses = [busy, ok({})];
  await assert.rejects(window.PortalInstructionClient.execute('MergeMailboxItems', {
    resident_id: 'resident_a', message_ids: ['a', 'b'],
  }), error => error.details.reason === 'database.busy');
  assert.equal(responses.length, 1);
  const {failureKind} = window.PortalInstructionClient;
  for (const error of [{status:408}, {http_status:429}, {status:502}, {status:599},
    {retryable:true}, {code:'instruction.owner_unavailable'}, {name:'NetworkError'},
    {name:'TimeoutError'}, new TypeError('network')]) {
    assert.equal(failureKind(error), 'transient');
  }
  for (const error of [{status:401}, {status:403, retryable:true}, {http_status:409, retryable:true},
    {status:422, code:'instruction.owner_unavailable'}, {status:429, code:'instruction.forbidden'},
    {status:503, code:'instruction.not_found'}, {code:'instruction.invalid_arguments', retryable:true}]) {
    assert.equal(failureKind(error), 'rejected');
  }
  for (const error of [new Error('temporarily unavailable'), {name:'AbortError'}, {status:600}]) {
    assert.equal(failureKind(error), 'other');
  }
  console.log('tool page transport: passed');
})().catch(error => {console.error(error); process.exitCode = 1;});
