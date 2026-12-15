const {fixtureScript} = require('../../../support/native_fixture_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const { test } = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

function deferred() {
  let resolve;
  const promise = new Promise(done => { resolve = done; });
  return { promise, resolve };
}

function fixture() {
  const timers = new Map();
  let timerId = 0;
  const window = {
    PortalI18n: { t: text => text },
    PortalUI: { confirmAction: async () => true, toast() {} },
  };
  const context = {
    window,
    document: { hidden: false },
    FormData: class { append() {} },
    setTimeout: callback => { timers.set(++timerId, callback); return timerId; },
    clearTimeout: id => timers.delete(id),
  };
  for (const file of ['paper_record.js', 'paper_reviews.js']) {
    vm.runInNewContext(fixtureScript(fixtureStaticPath(file)), context);
  }
  const state = { selectedId: 'paper_a', detail: { paper: { id: 'paper_a' } }, mode: 'review' };
  const calls = { merged: [], sections: [], requests: [], modes: [] };
  const api = { request: async () => ({}), postForm: async () => ({}) };
  api.get = (...args) => api.request(...args);
  const deps = Object.fromEntries([...window.PortalPaperRecord.dependencies,
    ...window.PortalPaperReviews.dependencies].map(key => [key, () => {}]));
  Object.assign(deps, {
    state, paperApi: api, loadLibrary: async () => {},
    mergeDetailPayload: payload => { calls.merged.push(payload); state.detail = payload; },
    loadDeepReadStatus: async () => {},
    loadDetailSections: async (id, sections) => { calls.sections.push({ id, sections }); },
    setMode: mode => { state.mode = mode; calls.modes.push(mode); },
  });
  const switchPaper = () => {
    state.selectedId = 'paper_b';
    state.detail = { paper: { id: 'paper_b' } };
    state.deepReadStatus = { status: 'idle', paper_id: 'paper_b' };
    state.expStatus = { status: 'idle', paper_id: 'paper_b' };
    state.mode = 'reader';
  };
  return { state, api, calls, timers, switchPaper,
    record: window.PortalPaperRecord.createRecord(deps),
    reviews: window.PortalPaperReviews.createReviews(deps) };
}

test('PDF upload responses do not reopen a previously selected paper', async () => {
  for (const action of ['upload']) {
    const f = fixture();
    const response = deferred();
    const started = deferred();
    let requested;
    const send = (url, options) => {
      requested = { url, options };
      started.resolve();
      return response.promise;
    };
    f.api.postForm = send;
    f.api.request = send;
    const pending = f.record.uploadCurrentPaperPdf({ name: 'fixture.pdf' });
    await started.promise;
    assert.ok(requested.url.includes('upload-pdf'));
    f.switchPaper();
    response.resolve({ paper: { id: 'paper_a' } });
    await pending;
    assert.equal(f.state.selectedId, 'paper_b', action);
    assert.equal(f.state.detail.paper.id, 'paper_b', action);
    assert.equal(f.calls.merged.length, 0, action);
    assert.equal(f.state.pdfUploadInFlight, false);
  }
});

test('PDF upload still updates the same paper and release busy state on rejection', async () => {
  for (const action of ['upload']) {
    const f = fixture();
    const updated = { paper: { id: 'paper_a', title: 'Updated' } };
    f.api.postForm = f.api.request = async () => updated;
    const run = () => f.record.uploadCurrentPaperPdf({ name: 'fixture.pdf' });
    await run();
    assert.equal(f.state.detail, updated);
    f.api.postForm = f.api.request = async () => { throw new Error('Permission denied'); };
    await assert.rejects(run(), /Permission denied/);
    assert.equal(f.state.pdfUploadInFlight, false);
    assert.equal(f.state.detail, updated);
  }
});

test('late Deep Read and Exp starts cannot replace another paper status or mode', async () => {
  for (const action of ['startDeepRead', 'createExp']) {
    const f = fixture();
    const response = deferred();
    f.api.request = (url, options) => {
      assert.equal(JSON.parse(options.body).paper_id, 'paper_a');
      return response.promise;
    };
    f.api.tool = (name, args) => {
      assert.equal(name, 'StartPaperDeepRead');
      assert.equal(args.paper_id, 'paper_a');
      return response.promise;
    };
    const pending = f.reviews[action]();
    f.switchPaper();
    response.resolve({ paper_id: 'paper_a', status: 'queued' });
    await pending;
    assert.equal(f.state.deepReadStatus.paper_id, 'paper_b');
    assert.equal(f.state.expStatus.paper_id, 'paper_b');
    assert.equal(f.state.mode, 'reader');
  }
});

test('late completed status cannot refresh artifacts on another paper', async () => {
  for (const action of ['refreshDeepReadProjection', 'refreshExpProjection']) {
    const f = fixture();
    f.state.deepReadStatus = f.state.expStatus = { status: 'running' };
    const response = deferred();
    f.api.request = () => response.promise;
    f.api.tool = (name, args) => {
      assert.equal(name, 'GetPaperDeepReadStatus');
      assert.equal(args.paper_id, 'paper_a');
      return response.promise;
    };
    const pending = f.reviews[action]();
    f.switchPaper();
    response.resolve({ paper_id: 'paper_a', status: 'done' });
    await pending;
    assert.equal(f.calls.sections.length, 0);
  }
});

test('review permission and missing-resource errors stop polling without claiming task failure', async () => {
  for (const status of [401, 403, 404]) {
    const f = fixture();
    const job = { job_id: 'review_a', status: 'running' };
    f.state.reviewJob = job;
    f.state.reviewInFlight = true;
    f.state.reviewPollTimer = 7;
    f.timers.set(7, () => {});
    const error = Object.assign(new Error(`HTTP ${status}`), { status });
    f.api.request = async () => { throw error; };
    await assert.rejects(f.reviews.loadReviewStatus('paper_a'), error);
    assert.equal(f.timers.size, 0, `HTTP ${status}`);
    assert.equal(f.state.reviewPollTimer, 0);
    assert.equal(f.state.reviewPollError, error.message);
    assert.equal(f.state.reviewJob, job);
  }
});

test('transient review errors retry status only and recover to the returned job', async () => {
  const f = fixture();
  let count = 0;
  f.api.request = async url => {
    assert.ok(url.includes('/reviews/status?'));
    if (++count === 1) throw Object.assign(new Error('Temporarily unavailable'), { status: 503 });
    return { job: { job_id: 'review_a', status: 'error', error: 'Model failed' } };
  };
  await assert.rejects(f.reviews.loadReviewStatus('paper_a'), /Temporarily/);
  assert.equal(f.timers.size, 1);
  await [...f.timers.values()][0]();
  assert.equal(count, 2);
  assert.equal(f.timers.size, 0);
  assert.equal(f.state.reviewJob.error, 'Model failed');
  assert.equal(f.state.reviewInFlight, false);
});

test('all paper selection actions send the complete passage to Research Chat', async () => {
  const window = {PortalPaperArtifactPresentation: {}};
  vm.runInNewContext(fixtureScript(fixtureStaticPath('paper_reader.js')), {window});
  const {createReader, dependencies} = window.PortalPaperReader;
  const selectionText = '原'.repeat(7999) + '🧭最后一段\n公式   x + y';
  const messages = [];
  const reader = createReader({
    ...Object.fromEntries(dependencies.map(name => [name, () => {}])),
    state: {selectionText}, paperSelectionPopover: {close() {}},
    submitChatMessage: text => messages.push(text),
  });
  for (const action of ['translate', 'explain', 'find-ref', 'regist-ref']) await reader.runSelectionAction(action);
  assert.equal(messages.length, 4);
  for (const message of messages) assert.ok(message.endsWith(selectionText));
});

test('paper actions ignore cross-panel ranges and selections from an earlier paper', async () => {
  const inside = {}, outside = {}, state = {selectedId: 'first', principalId: 'me'};
  const range = {anchorNode: inside, focusNode: outside, rangeCount: 1, toString: () => ' selected passage ',
    getRangeAt: () => ({getBoundingClientRect: () => ({left: 1, width: 2, top: 10})})};
  const window = {PortalPaperArtifactPresentation: {}, getSelection: () => range};
  const messages = [], opened = [], timers = [];
  vm.runInNewContext(fixtureScript(fixtureStaticPath('paper_reader.js')), {
    window, document: window, setTimeout: callback => timers.push(callback),
  });
  const {createReader, dependencies} = window.PortalPaperReader;
  const reader = createReader({
    ...Object.fromEntries(dependencies.map(name => [name, () => {}])),
    state, $: () => ({contains: node => node === inside}),
    paperSelectionPopover: {open: point => opened.push(point), close() {}},
    submitChatMessage: text => messages.push(text),
  });
  reader.maybeShowSelectionMenu({});
  timers.shift()();
  assert.equal(opened.length, 0);
  range.focusNode = inside;
  reader.maybeShowSelectionMenu({});
  timers.shift()();
  assert.equal(opened.length, 1);
  reader.maybeShowSelectionMenu({});
  state.selectedId = 'second';
  timers.shift()();
  assert.equal(opened.length, 1);
  await reader.runSelectionAction('translate');
  assert.deepEqual(messages, []);
});
