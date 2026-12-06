// Request contracts through the complete production observer and its JSONL writer.
// This fixture supplies transport events, not a browser, DOM or timing observer.
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const vm = require('node:vm');
const { randomUUID, webcrypto } = require('node:crypto');
const { observeBrowser } = require("../../../management_portal/features/test_framework/tau_browser_observer");
const { fixtureScript } = require('../../support/native_fixture_modules.cjs');

const origin = 'http://observer.invalid';

async function capture(inputs, inspect, observe = observeBrowser, injected = false) {
  const evidenceDir = fs.mkdtempSync(path.join(os.tmpdir(), 'tau-request-contract-'));
  const context = new EventEmitter();
  const page = new EventEmitter();
  const bindings = new Map();
  const scripts = [];
  // The document snapshot boundary returns no browser observations. Real
  // PerformanceObserver, frame disposal and transport wiring remain UI tests.
  const frame = {
    page: () => page, parentFrame: () => null, url: () => origin,
    evaluate: async () => undefined,
  };
  page.frames = () => [frame];
  page.mainFrame = () => frame;
  context.pages = () => [page];
  context.exposeBinding = async (name, callback) => bindings.set(name, callback);
  context.addInitScript = async script => scripts.push(script);
  let observer;
  let bodyReads = 0;
  try {
    observer = await observe(context, { evidenceDir });
    for (const name of ['request', 'response', 'requestfinished']) {
      assert.equal(context.listenerCount(name), 1, `production listener registered: ${name}`);
    }
    assert.equal(scripts.length, 1, 'production document probe registered');
    assert.equal(typeof scripts[0].content, 'string');
    const receive = bindings.get('__portalTauObservationRecord');
    assert.equal(typeof receive, 'function', 'production binding registered');
    // This is an input at the browser binding boundary, not a manufactured
    // request/document association. The production observer creates that ID.
    let probe;
    if (injected) {
      probe = documentProbe(scripts[0].content, data => receive({ frame }, data));
    } else {
      await receive({ frame }, {
        kind: 'document_started', token: randomUUID(), at: 1, time_origin: 1000,
      });
    }
    const requests = inputs.map(input => ({
      url: () => new URL(input.url, origin).href,
      method: () => input.method || 'GET',
      postDataJSON: () => input.body,
      headers: () => ({ authorization: 'Bearer private-header', ...input.headers }),
      resourceType: () => input.resourceType || 'fetch',
      frame: () => frame,
      redirectedFrom: () => null,
      isNavigationRequest: () => false,
      failure: () => null,
      timing: () => ({ startTime: 1000, requestStart: 1, responseStart: 2, responseEnd: 3 }),
    }));
    for (const request of requests) context.emit('request', request);
    if (probe) await probe.exercise();
    // Responses deliberately arrive in a different order. Status and payload
    // are fixed fixture inputs; no scope, digest or expected join is computed.
    for (const request of [...requests].reverse()) {
      context.emit('response', {
        request: () => request,
        status: () => 404,
        text: async () => { bodyReads += 1; return 'private-response-body'; },
        body: async () => { bodyReads += 1; return Buffer.from('private-response-body'); },
      });
      context.emit('requestfinished', request);
    }
    await observer.flush();
    observer.stop();
    const output = fs.readFileSync(observer.file, 'utf8');
    const rows = output.trim().split('\n').map(line => JSON.parse(line));
    const starts = rows.filter(row => row.kind === 'request_started');
    assert.equal(starts.length, inputs.length, 'every request recorded once');
    assert.equal(new Set(starts.map(row => row.request_id)).size, inputs.length, 'request identities remain distinct');
    const document = rows.find(row => row.kind === 'document_started');
    assert.ok(document?.document_id, 'production document identity exists');
    for (let index = 0; index < starts.length; index += 1) {
      const start = starts[index];
      assert.equal(start.request_id, observer.requestId(requests[index]), 'public request identity matches output');
      assert.equal(start.document_id, document.document_id, 'request belongs to confirmed document');
      assert.equal(start.document_confirmed, true);
      assert.equal(start.document_association, 'frame_at_request_event');
      const responses = rows.filter(row => row.kind === 'response_received' && row.request_id === start.request_id);
      assert.equal(responses.length, 1, 'one response joined to each request');
      assert.equal(responses[0].response_status, 404, 'fixed failed response status preserved');
      const finished = rows.filter(row => row.kind === 'request_finished' && row.request_id === start.request_id);
      assert.equal(finished.length, 1, 'one completion joined to each request');
      assert.equal(finished[0].response_status, 404);
    }
    assert.equal(bodyReads, 0, 'observer must not read response content');
    assert.equal(rows.at(-1).kind, 'capture_ended');
    assert.equal(rows.at(-1).pending_request_count, 0);
    for (const name of context.eventNames()) assert.equal(context.listenerCount(name), 0, 'transport listener released');
    for (const name of page.eventNames()) assert.equal(page.listenerCount(name), 0, 'page listener released');
    inspect({ starts, rows, output });
  } finally {
    observer?.stop();
    fs.rmSync(evidenceDir, { recursive: true, force: true });
  }
}

// Execute the exact production init script in a separate realm, as a browser
// does. The fixture supplies DOM/Performance events, not sanitized paths or
// manufactured transport associations. Real browser delivery remains UI TAU.
function documentProbe(content, receive) {
  const listeners = new Map(), pending = [];
  const documentListeners = new Map();
  const document = {
    hidden: false,
    addEventListener: (name, listener) => documentListeners.set(name, listener),
  };
  let performanceCallback;
  const window = {
    __portalTauObservationRecord: data => {
      const promise = Promise.resolve(receive(data)); pending.push(promise); return promise;
    },
    addEventListener: (name, listener) => listeners.set(name, listener),
  };
  vm.runInNewContext(content, {
    window, document, URL, crypto: webcrypto, queueMicrotask,
    performance: { timeOrigin: 1000, addEventListener() {} },
    PerformanceObserver: class {
      constructor(callback) { performanceCallback = callback; }
      observe() {}
      takeRecords() { return []; }
    },
  });
  const dispatch = (name, detail) => listeners.get(name)({ detail });
  return { async exercise() {
    listeners.get('error')({ error: { name: 'TypeError', message: 'private-error-content',
      stack: 'TypeError: private-error-content\n at privateFunction (http://private-host/static/portal_nav.js?token=query-secret:81:12)\n at privateFunction (http://private-host/private-name.js:3:4)' },
      filename: 'http://private-host/static/portal_nav.js?token=query-secret', lineno: 81, colno: 12,
      constructor: { name: 'ErrorEvent' } });
    listeners.get('unhandledrejection')({ reason: 'private-rejection', constructor: { name: 'PromiseRejectionEvent' } });
    for (const message of ['ResizeObserver loop completed with undelivered notifications.',
      'ResizeObserver loop limit exceeded', 'Script error.',
      'ResizeObserver loop completed with undelivered notifications. private-error-content']) {
      listeners.get('error')({ message, error: null, isTrusted: true, constructor: { name: 'ErrorEvent' } });
    }
    listeners.get('error')({ get message() { throw new Error('private-error-content'); },
      error: null, isTrusted: false, constructor: { name: 'ErrorEvent' } });
    dispatch('focus', { private: 'focus-private-content' });
    dispatch('blur', { private: 'focus-private-content' });
    document.hidden = true;
    documentListeners.get('visibilitychange')({ detail: 'focus-private-content' });
    for (const stream_id of ['unique-stream', 'reconnected-stream', 'unknown-stream']) {
      const detail = { url: `${origin}/api/events?portal_stream_id=${stream_id}&token=query-secret`, stream_id,
        at: '2026-10-23T00:00:00Z', reason: 'page_closed' };
      dispatch('portal:connection-ready', detail);
      dispatch('portal:connection-closed', detail);
    }
    dispatch('portal:connection-closed', { url: `${origin}/api/instructions/execute?token=query-secret`,
      transport_id: 'unique-request', at: '2026-10-23T00:00:00Z', reason: 'caller_aborted' });
    for (const transport_id of ['state-request', 'ambiguous-state', 'unknown-state', 'unique-request']) {
      dispatch('portal:state-read', { transport_id, consumer: 'inbox', reader_id: 'state-1',
        reasons: ['focus', 'private-read-reason'], private: 'private-read-content' });
    }
    dispatch('portal:state-read', { transport_id: 'state-request', consumer: 'private-consumer',
      reader_id: 'private-reader', reasons: null });
    for (const transport_id of ['todo-request', 'state-request']) {
      dispatch('portal:state-read', {instruction: 'SearchResources', transport_id,
        consumer: 'mailbox_todos', reader_id: 'mailbox-todos-1', reasons: ['refresh_timer']});
    }
    for (const [transport_id, reader] of [
      ['conversation-request', 'resident'], ['ambiguous-conversation', 'resident'],
      ['missing-conversation', 'resident'], ['state-request', 'resident'],
      ['conversation-request', 'index'], ['conversation-request', 'private-reader'],
    ]) {
      dispatch('portal:conversation-read', { transport_id, reader,
        reasons: ['resident_event', 'private-conversation-reason'], outcome: 'failed', error_status: 503,
        at: '2026-10-24T00:00:00Z', error: 'private-conversation-error', payload: 'private-conversation-body' });
    }
    performanceCallback({ getEntries: () => [
      { name: `${origin}/api/agent-workbench/residents/projection?id=private-resident&token=query-secret`, initiatorType: 'fetch' },
      { name: `${origin}/api/private-name?token=query-secret`, initiatorType: 'fetch' },
    ] });
    await Promise.all(pending);
  } };
}

async function injectedContract(observe) {
  await capture([
    { url: '/api/events?portal_stream_id=unique-stream', resourceType: 'eventsource' },
    { url: '/api/events?portal_stream_id=reconnected-stream', resourceType: 'eventsource' },
    { url: '/api/events?portal_stream_id=reconnected-stream', resourceType: 'eventsource' },
    { url: '/api/instructions/execute', method: 'POST', headers: { 'x-portal-request-id': 'unique-request' } },
    ...['state-request', 'ambiguous-state', 'ambiguous-state'].map(transportId => ({
      url: '/api/instructions/execute', method: 'POST', headers: { 'x-portal-request-id': transportId },
      body: { instruction: 'ListResidentStates', arguments: { resident_ids: ['private-resident'] } },
    })),
    {url: '/api/instructions/execute', method: 'POST', headers: {'x-portal-request-id': 'todo-request'},
      body: {instruction: 'SearchResources', arguments: {resource_type: 'mailbox_todo', user_id: 'private-todo-user'}}},
    ...['conversation-request', 'ambiguous-conversation', 'ambiguous-conversation'].map(transportId => ({
      url: '/api/agent-conversations?resident=private-conversation-target', headers: {'x-portal-request-id': transportId},
    })),
  ], ({ rows, starts, output }) => {
    const ready = rows.filter(row => row.kind === 'portal_stream_ready');
    const closed = rows.filter(row => row.kind === 'portal_connection_closed');
    assert.equal(ready.length, 3); assert.equal(closed.length, 4);
    assert.equal(ready[0].path, '/api/events');
    assert.equal(ready[0].request_id, starts[0].request_id);
    assert.equal(closed[0].request_id, starts[0].request_id);
    assert.equal(closed[3].path, '/api/instructions/execute');
    assert.equal(closed[3].request_id, starts[3].request_id);
    for (const row of [...ready.slice(1), ...closed.slice(1, 3)]) {
      assert.equal(row.request_id, null, 'duplicate and missing identities remain unknown');
      assert.equal(row.request_association, 'unavailable_no_unique_transport_identity');
    }
    assert.deepEqual(rows.filter(row => row.kind === 'resource_timing').map(row => row.path),
      ['/api/agent-workbench/residents/projection', '/api/[segment]']);
    const lifecycle = rows.filter(row => ['focus', 'blur', 'visibilitychange'].includes(row.kind));
    assert.deepEqual(lifecycle.map(row => [row.kind, row.hidden]),
      [['focus', false], ['blur', false], ['visibilitychange', true]]);
    const document = rows.find(row => row.kind === 'document_started');
    const errors = rows.filter(row => row.kind === 'document_error');
    assert.equal(errors.length, 7);
    assert.equal(errors[0].document_id, document.document_id);
    assert.deepEqual(errors[0].source_location, { source: '/static/portal_nav.js', line: 81, column: 12 });
    assert.deepEqual(errors[0].stack_frames, [
      { source: '/static/portal_nav.js', line: 81, column: 12 }, { source: '[source]', line: 3, column: 4 }]);
    assert.equal(errors[0].event_class, 'ErrorEvent');
    assert.equal(errors[1].error_value_kind, 'string');
    assert.equal(errors[1].source_location, null);
    assert.equal(errors[0].page_error_association, 'unavailable_no_shared_event_identity');
    assert.deepEqual(errors.map(row => row.message_code), ['unclassified', 'unclassified',
      'resize_observer_undelivered', 'resize_observer_limit', 'opaque_script_error', 'unclassified', 'unclassified']);
    assert.deepEqual(errors.map(row => row.is_trusted), [null, null, true, true, true, true, false]);
    for (const error of errors.slice(2)) {
      assert.equal(error.document_id, document.document_id);
      assert.equal(error.page_error_association, 'unavailable_no_shared_event_identity');
      assert.equal(error.message, undefined, 'classification must not export raw messages');
    }
    for (const event of lifecycle) {
      assert.equal(event.document_id, document.document_id);
      assert.equal(event.document_confirmed, true);
      assert.equal(typeof event.browser_observed_at_ms, 'number');
      assert.equal(event.request_id, undefined, 'a lifecycle event alone does not prove request causation');
    }
    const reads = rows.filter(row => row.kind === 'portal_state_read');
    assert.equal(reads.length, 7);
    assert.equal(reads[0].request_id, starts[4].request_id);
    assert.equal(reads[0].request_association, 'portal_request_identity');
    assert.equal(reads[0].consumer, 'inbox');
    assert.equal(reads[0].reader_id, 'state-1');
    assert.deepEqual(reads[0].reasons, ['focus', 'unknown']);
    for (const row of reads.slice(1, 4)) {
      assert.equal(row.request_id, null, 'missing, ambiguous or different instruction identities are not causal evidence');
      assert.equal(row.request_association, 'unavailable_no_unique_transport_identity');
    }
    assert.equal(reads[4].consumer, 'unknown');
    assert.equal(reads[4].reader_id, null);
    assert.deepEqual(reads[4].reasons, ['unknown']);
    assert.equal(reads[5].request_id, starts[7].request_id);
    assert.equal(reads[5].instruction, 'SearchResources');
    assert.equal(reads[5].consumer, 'mailbox_todos');
    assert.equal(reads[5].reader_id, 'mailbox-todos-1');
    assert.deepEqual(reads[5].reasons, ['refresh_timer']);
    assert.equal(reads[6].request_id, null, 'a Todo receipt cannot claim a Resident state request');
    const conversations = rows.filter(row => row.kind === 'portal_conversation_read');
    assert.equal(conversations.length, 6);
    assert.equal(conversations[0].request_id, starts[8].request_id);
    assert.equal(conversations[0].request_association, 'portal_request_identity');
    assert.equal(conversations[0].reader, 'resident');
    assert.equal(conversations[0].error_status, 503);
    assert.deepEqual(conversations[0].reasons, ['resident_event', 'unknown']);
    for (const row of conversations.slice(1)) {
      assert.equal(row.request_id, null, 'missing, ambiguous, wrong endpoint/scope/reader stays unknown');
      assert.equal(row.request_association, 'unavailable_no_unique_transport_identity');
    }
    excludes(output, ['query-secret', 'private-name', 'private-resident', 'private-header', 'focus-private-content',
      'private-read-reason', 'private-read-content', 'private-consumer', 'private-reader', 'private-todo-user',
      'private-conversation-reason', 'private-conversation-error', 'private-conversation-body', 'private-conversation-target',
      'private-error-content', 'private-host', 'privateFunction', 'private-rejection']);
  }, observe, true);
}

function excludes(output, secrets) {
  for (const secret of secrets) assert.ok(!output.includes(secret), `must redact ${secret}`);
}

async function resourceContract(observe) {
  const urls = [
    '/api/agent-workbench/link-file?path=%2Fprivate-name.md&meta=1&token=query-secret',
    '/api/agent-workbench/link-file?path=%2Fprivate-name.md&token=other-secret',
    '/api/agent-workbench/link-file-raw?path=%2Fprivate-name.md',
    '/api/resources/resolve?address=resident_111111111111',
    '/api/resources/resolve?address=resident_222222222222',
    '/api/resources/reference?address=resident_111111111111',
    '/api/resources/content?address=resident_111111111111',
    '/api/private-name?path=%2Fprivate-name.md&meta=1',
    '/test/api/preview?token=query-secret',
    '/test/api/catalog/case?case_id=private-case-id',
    '/private-name/preview?token=other-secret',
  ];
  await capture(urls.map(url => ({ url })), ({ starts, output }) => {
    assert.deepEqual(starts.slice(0, 8).map(row => row.resource_scope?.mode || null),
      ['probe', 'read', 'read', 'resolve', 'resolve', 'reference', 'content', null], 'resource modes');
    assert.deepEqual(starts.slice(0, 7).map(row => row.resource_scope.kind),
      ['file', 'file', 'file', 'resource', 'resource', 'resource', 'resource']);
    const digests = starts.slice(0, 7).map(row => row.resource_scope.target_sha256);
    assert.equal(new Set(digests.slice(0, 3)).size, 1, 'same file retains probe/read identity');
    assert.equal(new Set(digests).size, 3, 'different resource targets stay distinct');
    for (const digest of digests) assert.match(digest, /^[0-9a-f]{64}$/, 'target identity is a SHA256 digest');
    assert.equal(starts[7].resource_scope, undefined, 'unknown endpoint has no resource scope');
    assert.deepEqual(starts.slice(8).map(row => row.path),
      ['/test/api/preview', '/test/api/catalog/case', '/[segment]/[segment]'],
      'public test routes remain distinguishable without exposing arbitrary path words');
    excludes(output, ['private-name', 'query-secret', 'other-secret', 'private-response-body',
      'resident_111111111111', 'resident_222222222222', 'private-header', 'private-case-id']);
  }, observe);
}

async function residentContract(observe) {
  const resident_id = 'resident_111111111111';
  const actualReads = [];
  // Let the page's real instruction client serialize each request and mint
  // its transport ID. The HTTP peer supplies the same controlled 404 for all.
  const window = {
    addEventListener() {},
    PortalI18n: {message: value => value},
    PortalAPI: {requestResult: async (url, {method, headers, body}) => {
      actualReads.push({url, method, headers: {'x-portal-request-id': headers['X-Portal-Request-ID']}, body});
      return {response: {ok: false, status: 404}, payload: {error: {message: 'private-response-body'}}};
    }},
  };
  const context = vm.createContext({window, URLSearchParams});
  for (const name of ['portal_instruction_client.js', 'portal_resident_service.mjs']) {
    vm.runInContext(fixtureScript(path.join(__dirname, '../../../management_portal/static', name)), context);
  }
  const client = window.PortalResidentService;
  for (const read of [
    () => client.projection({residentId: resident_id}), () => client.navigationTarget(resident_id),
    () => client.sessionRestartOptions(resident_id), () => client.watchboard(resident_id),
    () => client.forwardTargets({residentId: resident_id}), () => client.runtimeCatalog({residentId: resident_id}),
  ]) await assert.rejects(read, error => error.status === 404);
  const operations = ['GetConversation', 'GetInputState', 'GetMailbox',
    'GetResidentInitialization', 'ListMessages', 'GetResidentRequest'];
  const inputs = [
    ...actualReads,
    ...operations.map(instruction => ({
      url: '/api/instructions/execute', method: 'POST',
      body: { instruction, arguments: { resident_id, message: 'private-message', token: 'private-token' } },
    })),
    { url: '/api/instructions/execute', method: 'POST',
      body: { instruction: 'private-instruction', arguments: { resident_id } } },
    ...['resident_222222222222', 'private-invalid-id'].map(target => ({
      url: '/api/instructions/execute', method: 'POST',
      body: { instruction: 'GetResident', arguments: { resident_id: target } },
    })),
    { url: '/api/instructions/execute', method: 'POST',
      body: { instruction: 'GetResidentChatProjection', arguments: { resident_id: 'private-invalid-id' } } },
    { url: `/api/agent-workbench/residents/${resident_id}` },
    { url: '/api/agent-workbench/residents/projection?id=private-invalid-id&token=query-secret' },
    { url: `/api/agent-workbench/residents/projection?id=${resident_id}&id=resident_222222222222` },
    { url: `/api/agent-workbench/residents/projection?resident_id=${resident_id}` },
  ];
  await capture(inputs, ({ starts, output }) => {
    const scopes = starts.map(row => row.resource_scope);
    const known = actualReads.length + operations.length;
    assert.deepEqual(scopes.slice(0, known).map(scope => scope.mode),
      ['projection', 'navigation_target', 'restart_options', 'watchboard', 'forward_targets', 'runtime_catalog',
        ...operations], 'Resident lifecycle modes');
    const reads = starts.slice(0, actualReads.length);
    assert.deepEqual(reads.map(row => row.instruction), ['GetResidentChatProjection', 'GetResidentNavigationTarget',
      'GetResidentRestartOptions', 'GetResidentWatchboard', 'ListResidentForwardTargets', 'GetResidentRuntimeCatalog']);
    assert(reads.every(row => row.path === '/api/instructions/execute' && row.method === 'POST'));
    assert.deepEqual(reads.map(row => row.transport_id), actualReads.map(input => input.headers['x-portal-request-id']));
    assert(reads.every(row => row.transport_id));
    assert.equal(new Set(reads.map(row => row.transport_id)).size, reads.length);
    assert.equal(new Set(scopes.slice(0, known).map(scope => scope.target_sha256)).size, 1,
      'read and lifecycle operations share target identity');
    assert.equal(scopes[0].kind, 'resident');
    assert.match(scopes[0].target_sha256, /^[0-9a-f]{64}$/, 'resident identity is a SHA256 digest');
    assert.notEqual(scopes[known + 1].target_sha256, scopes[0].target_sha256, 'different Resident identity');
    assert.equal(scopes[known], undefined, 'private instruction has no resource scope');
    assert.equal(starts[known].instruction, null, 'private instruction name is excluded');
    for (const scope of scopes.slice(known + 2)) assert.equal(scope, undefined,
      'invalid, ambiguous, obsolete or missing targets have no inferred resource scope');
    excludes(output, ['resident_111111111111', 'resident_222222222222', 'query-secret',
      'private-response-body', 'private-message', 'private-token', 'private-instruction',
      'private-invalid-id', 'private-header']);
  }, observe);
}

async function resourceInstructionContract(observe) {
  const inputs=[];
  const window={addEventListener(){}};
  vm.runInNewContext(fixtureScript(path.join(__dirname,
    '../../../management_portal/static/portal_resident_service.mjs')),{window,URLSearchParams});
  const client=window.PortalResidentService.createClient({execute:async(instruction,args)=>{
    inputs.push({url:'/api/instructions/execute',method:'POST',body:{instruction,arguments:args}});
    throw Object.assign(new Error('private-response-body'),{status:404});
  }});
  for (const metadata of [true,false]) {
    await assert.rejects(client.file({directoryId:'workspace_111111111111',path:'private-name.md',metadata}),/private-response-body/);
  }
  const address=inputs[0].body.arguments.address;
  inputs.push({url:'/api/resources/reference?'+new URLSearchParams({address})});
  const post=(instruction,args)=>({url:'/api/instructions/execute',method:'POST',body:{instruction,arguments:args}});
  inputs.push(post('ResolveResource',{address}),post('ReadResource',{address:address+'-other'}),
    post('ReadResource',{address:{workspace_id:'workspace_111111111111',relative_path:'private-name.md',ignored:'private-token'}}),
    post('ReadResource',{address:{relative_path:'private-name.md',workspace_id:'workspace_111111111111'}}),
    post('ReadResource',{address:{workspace_id:'workspace_111111111111',repo_id:'repo_222222222222',relative_path:'private-name.md'}}));
  const lineage='lineage_333333333333',family='fbi_444444444444',resident='resident_555555555555';
  inputs.push(post('GetLineage',{lineage_id:lineage}),post('DeleteLineage',{lineage_id:lineage}),
    {url:'/lineage/api/node-message-counts?id='+lineage},
    post('UpdateFamily',{lineage_id:lineage,family_id:family,goal:'private-goal'}),
    post('Unfamilize',{lineage_id:lineage,family_id:family}),
    post('GetFamilyChatPreferences',{resident_id:resident}),post('GetConversation',{resident_id:resident}));
  await capture(inputs,({starts,output})=>{
    const scope=starts.map(row=>row.resource_scope);
    assert.equal(starts[0].instruction,'ReadResource','actual native file request must retain its instruction');
    assert.deepEqual(scope.slice(0,2).map(s=>s.read_mode),['metadata','preview']);
    assert.equal(new Set(scope.slice(0,4).map(s=>s.target_sha256)).size,1,'string addresses correlate across native reads and HTTP reference');
    assert.notEqual(scope[4].target_sha256,scope[0].target_sha256);
    assert.equal(scope[5].target_sha256,scope[6].target_sha256,'reference field order and unrelated fields are excluded');
    assert.equal(scope[5].address_representation,'file_reference');
    assert.notEqual(scope[5].target_sha256,scope[0].target_sha256,'different representations are not falsely claimed equivalent');
    assert.equal(scope[7],undefined,'ambiguous resource references are not inferred');
    assert.deepEqual(scope.slice(8,11).map(s=>s.kind),['lineage','lineage','lineage']);
    assert.equal(new Set(scope.slice(8,11).map(s=>s.target_sha256)).size,1);
    assert.equal(starts[10].path,'/lineage/api/node-message-counts');
    assert.equal(scope[11].target_sha256,scope[12].target_sha256);
    assert.equal(scope[11].kind,'family');
    assert.equal(scope[13].target_sha256,scope[14].target_sha256);
    assert.equal(starts[13].instruction,'GetFamilyChatPreferences');
    excludes(output,['private-name','private-token','private-goal','private-response-body',
      'workspace_111111111111',lineage,family,resident]);
  },observe);
}

module.exports = { resourceContract, residentContract, injectedContract, resourceInstructionContract };
if (require.main === module) {
  const contracts = { resource: resourceContract, resident: residentContract, injected: injectedContract,
    resource_instructions: resourceInstructionContract };
  const name = process.argv[2];
  assert.ok(Object.hasOwn(contracts, name), 'choose an explicit contract');
  contracts[name]().then(() => console.log(`contract passed: ${name}`)).catch(error => {
    console.error(error);
    process.exitCode = 1;
  });
}
