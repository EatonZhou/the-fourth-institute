'use strict';
const assert = require('node:assert/strict');
const { createWorkbenchModule, loadWorkbenchModule } = require('./lineage_workbench_modules.cjs');

// Run the page's actual Which Resident part with I/O replaced; no browser or
// live recommendation request is needed for this state contract.
const RECOMMENDER = 'resident_recommender';

function whichResident({ discovery = {}, window = {}, whichResident = {} } = {}) {
  const io = { saved: null, watches: 0, stopped: 0 };
  const template = (parts, ...args) => parts.reduce((text, part, i) => text + part + (args[i] ?? ''), '');
  const page = {
    PortalI18n: {t: x => x, markup: x => x, html: template},
    clearTimeout() {}, setTimeout() {},
    PortalResidentProtocol: { watchInputState(resident, message, update) { io.update = update; io.watches += 1; return { destroy() { io.stopped += 1; } }; } },
    ...window,
  };
  const state = { whichResident, recommendationResident: { resident_id: RECOMMENDER } };
  const part = createWorkbenchModule(loadWorkbenchModule('lineage_workbench_which_resident.mjs', page),
    'createWhichResident', {
      state, residentDiscovery: discovery, renderAgentList() {}, esc: value => String(value).replaceAll('<', '&lt;'),
      selectResident: async () => true, appendChatWorkspaceDraft: text => { io.openDraft = text; },
      writeLineageUiState: patch => { io.saved = JSON.parse(JSON.stringify(patch.whichResident)); },
      writeLineageUiStateSoon() { throw new Error('request state is saved at once'); },
    });
  return { part, state, io };
}

// The recommendation conversation's composer sends through the part.
function send(part, text, io = {}) {
  const view = part.recommendationConversationView({ resident_id: RECOMMENDER }, { instanceId: () => 'panel-1' });
  const panel = { workspace: { state: { composer: { can_send: true } }, submit: (run, options) => { io.history = options.historyText; return run(); } } };
  return view.send({ text }, {}, panel);
}

function requestDetailsRecovery() {
  let saved;
  function session() {
    const page = whichResident();
    return { ...page, get saved() { return page.io.saved; } };
  }
  function details({ part }) {
    const listeners = {};
    const element = { open: false, isConnected: true, addEventListener: (name, fn) => { listeners[name] = fn; } };
    const card = { querySelector: selector => selector === '.whichResidentRequestDetails' ? element : null };
    const root = { querySelector: selector => selector === '.whichResidentPanel' ? card : null, querySelectorAll: () => [] };
    part.bindWhichResidentControls(root);
    return { element, toggle(open) { element.open = open; listeners.toggle(); } };
  }
  const first = session();
  first.state.whichResident = { requestId: 'request-original', residentId: 'resident-original', messageId: 'input-original', inputStatus: 'running', busy: true };
  const original = details(first);
  original.toggle(true);
  saved = first.saved;
  assert.equal(saved.details_open, true);
  const refreshed = session();
  refreshed.part.restoreWhichResidentState(saved);
  const restored = details(refreshed);
  assert.equal(restored.element.open, true, 'reload restores expansion for the same accepted request');
  restored.toggle(false);
  saved = refreshed.saved;
  const closedRefresh = session();
  closedRefresh.part.restoreWhichResidentState(saved);
  assert.equal(details(closedRefresh).element.open, false, 'explicit collapse also survives refresh');
  restored.toggle(true);
  assert.equal(refreshed.state.whichResident.detailsOpen, true, 'old request is expanded before switching requests');
  const oldRequestSaved = refreshed.saved;
  refreshed.state.whichResident.requestId = 'request-new';
  assert.equal(details(refreshed).element.open, false, 'a new request does not inherit the old expansion');
  restored.toggle(false);
  assert.equal(refreshed.state.whichResident.detailsOpen, true, 'late toggle from old request cannot change saved expansion');
  assert.deepEqual(refreshed.saved, oldRequestSaved, 'late toggle from old request cannot persist new state');
  const legacy = session();
  legacy.part.restoreWhichResidentState({ version: 8, request_id: 'request-old' });
  assert.equal(details(legacy).element.open, false, 'old saved state remains compatible');
  console.log('PASS request-scoped detail expansion, collapse, reload and stale toggle');
}

async function longRecommendation() {
  const query = '任务🧩"\\\n'.repeat(1200) + '查询结尾';
  const draft = '下一条内容'.repeat(1200) + '编辑中';
  const reason = '原因🧩'.repeat(800) + '理由结尾';
  const result = {
    query, summary: reason + '摘要',
    recommendations: [{ resident_id: 'visible', reason, title: reason, summary: {current_focus: reason} }],
    fork_advice: {recommended: true, source_resident_id: 'visible', reason: reason + '分支', suggested_title: reason + '标题'},
  };
  const latest = {status: 'completed', request_id: 'latest', query, result};
  const discovery = {
    recommend: async args => { assert.equal(args.query, query); return latest; },
    latestRecommendation: async () => latest,
  };
  const page = whichResident({discovery});
  assert.equal(await send(page.part, query, page.io), true);
  assert.equal(page.io.history, query);
  const saved = page.io.saved;
  assert.equal(saved.query, query);
  assert.equal(saved.submitted_query, query);
  assert.equal(saved.result.query, query);
  assert.equal(saved.result.summary, result.summary);
  assert.equal(saved.result.recommendations[0].reason, reason);
  assert.equal(saved.result.fork_advice.reason, reason + '分支');
  assert.equal(saved.result.fork_advice.suggested_title, reason + '标题');

  const reopened = whichResident({discovery});
  reopened.part.restoreWhichResidentState({...saved, query: draft});
  assert.equal(reopened.state.whichResident.query, draft);
  assert.equal(reopened.state.whichResident.submittedQuery, query);
  assert.deepEqual(JSON.parse(JSON.stringify(reopened.state.whichResident.result)), saved.result);
  await reopened.part.restoreLatestWhichResident();
  assert.equal(reopened.io.saved.query, draft);
  const view = reopened.part.recommendationConversationView({resident_id: RECOMMENDER}, {instanceId: () => 'view'});
  const projected = view.project({composer: {can_send: false}});
  assert.equal(projected.composer.can_send, false);
  assert.equal(projected.messages[0].content, query);
  const html = view.renderMessageBody(projected.messages[1]);
  for (const value of [query, result.summary, reason + '分支', reason + '标题']) assert.ok(html.includes(value));
  let open;
  view.onMessagesRendered({
    querySelector: () => ({querySelector: () => null}),
    querySelectorAll: selector => selector.includes('open-id')
      ? [{dataset: {whichResidentOpenId: 'visible'}, addEventListener: (_, fn) => { open = fn; }}] : [],
  });
  await open();
  assert.equal(reopened.io.openDraft, query, 'opening the result never leaks a newer draft');

  const observed = {status: 'accepted', request_id: 'one', resident_id: RECOMMENDER, message_id: 'msg', query};
  const pending = whichResident({discovery: {recommend: async () => observed}});
  await assert.rejects(send(pending.part, draft), /本次查询尚未提交/);
  assert.equal(pending.io.saved.query, draft);
  assert.equal(pending.io.saved.busy, false);
  assert.equal(pending.io.watches, 0);

  const legacyTimers = [];
  const legacy = whichResident({
    window: {setTimeout: callback => legacyTimers.push(callback)},
    discovery: {loadRecommendationResult: async () => latest, latestRecommendation: async () => observed},
  });
  legacy.part.restoreWhichResidentState({...saved, version: 9, resident_id: RECOMMENDER, message_id: 'msg',
    query: '旧预览', submitted_query: '旧预览', result: {summary: '旧摘要'}});
  await legacy.part.restoreLatestWhichResident();
  legacyTimers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(legacy.io.saved.result.summary, result.summary);
  assert.equal(legacy.io.saved.submitted_query, query);

  const timers = [], sent = [];
  const active = whichResident({
    window: {setTimeout: callback => timers.push(callback)},
    whichResident: {query: draft},
    discovery: {latestRecommendation: async () => observed,
      recommend: async args => { sent.push(args.query); return {...observed, request_id:'two', message_id:'retry'}; }},
  });
  await active.part.restoreLatestWhichResident();
  assert.equal(active.io.saved.query, draft);
  assert.equal(active.io.saved.submitted_query, query);
  active.io.update({input_state: {state: 'cancelled'}});
  assert.equal(timers.length, 1);
  timers.shift()();
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(sent, [query]);
  assert.equal(active.io.saved.query, draft);
  active.io.update({type: 'error', error: {status: 403, message: reason}});
  active.io.update({input_state: {state: 'cancelled'}});
  assert.equal(active.io.saved.busy, false);
  assert.ok(active.io.saved.error.endsWith(reason));
  assert.equal(timers.length, 0);
  const denied = whichResident();
  denied.part.restoreWhichResidentState(active.io.saved);
  assert.equal(denied.state.whichResident.error, active.io.saved.error);
  assert.equal(denied.state.whichResident.query, draft);
  assert.equal(denied.io.watches, 0);
}

async function main() {
  const failure = {
    status: 'failed', request_id: 'recommendation-too-large',
    query: '查询中文🧩职责'.repeat(3000), error: '推荐结构化参数过长：64001 字节，预算 56000 字节；请缩短查询后重新提交。',
    retryable: false,
  };
  let latest = failure;
  const discovery = { recommend: async () => failure, latestRecommendation: async () => latest };
  const { part, state, io } = whichResident({ discovery, whichResident: { requestSeq: 0, busy: false } });
  await assert.rejects(send(part, failure.query), { message: failure.error },
    'submission stays failed with the actual size failure, so the composer retains the query');
  assert.equal(io.saved.error, failure.error, 'show the actual size failure, not missing message identity');
  assert.equal(io.saved.request_id, failure.request_id);
  assert.equal(io.saved.busy, false);
  assert.equal(io.watches, 0, 'a request rejected before dispatch has no input to watch');

  // A request this page observes fails on the server; the page may still show an older result.
  const observed = { status: 'running', request_id: 'request-observed', resident_id: 'resident-observer', message_id: 'message-observed', query: 'old' };
  for (const previous of [{}, {
    requestSeq: 4, requestId: 'old-request', busy: true,
    residentId: 'old-resident', messageId: 'old-message', result: { recommendations: [] },
  }]) {
    latest = observed;
    state.whichResident = {};
    await part.restoreLatestWhichResident();
    const watches = io.watches, stopped = io.stopped;
    assert.equal(watches, stopped + 1, 'the observed request is watched');
    state.whichResident = { ...previous, requestSeq: state.whichResident.requestSeq };
    latest = failure;
    await part.restoreLatestWhichResident();
    assert.equal(io.saved.error, failure.error);
    assert.equal(io.saved.input_status, 'failed');
    assert.equal(io.saved.request_id, failure.request_id);
    assert.equal(io.saved.submitted_query, failure.query);
    assert.equal(io.saved.query, failure.query);
    assert.equal(io.saved.busy, false);
    assert.equal(io.saved.result, null, 'old results must not hide the latest failure');
    assert.equal(io.saved.message_id, '');
    assert.equal(state.whichResident.resultLoading, false);
    assert.equal(io.watches, watches, 'restoring a terminal failure never starts polling');
    assert.equal(io.stopped, stopped + 1, 'restoring a failure stops the old observation');
  }
  await longRecommendation();
  requestDetailsRecovery();
  console.log('PASS recommendation terminal failure and refresh recovery');
}
main().catch(error => { console.error(error); process.exitCode = 1; });
