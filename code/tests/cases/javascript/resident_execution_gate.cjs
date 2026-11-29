'use strict';
const { JSDOM } = require('jsdom');
const fs = require('fs');
const assert = require('node:assert/strict');
const root = process.env.SOURCE_ROOT || require('path').resolve(__dirname, '../../..');

(async () => {
  const dom = new JSDOM('', { url: 'https://quota.fixture.invalid', runScripts: 'outside-only' });
  const w = dom.window;
  const controls = canSend => ({ can_send: canSend, can_stop: false, disabled_reason: canSend ? '' : 'denied', send_hint: '' });
  let cursor = 5;
  let state = { intake_state: 'closed', execution_gate: { state: 'closed', reason: 'quota_threshold' } };
  let canSend = true;
  const snapshot = () => ({ resident: { resident_id: 'member' }, state, controls: controls(canSend), cursor, messages: [], input_states: [] });
  w.PortalI18n = { t: s => s };
  w.PortalIdentity = { load: async () => {}, username: () => 'fixture' };
  w.PortalEvents = { watchResident: () => () => {} };
  w.PortalResidentService = {
    snapshot: async () => snapshot(),
    loadStates: async () => ({ states: [{ resident_id: 'member', ...snapshot(), viewer_state: { unread: false } }] }),
    loadEvents: async () => ({ events: [] }),
  };
  w.eval(fs.readFileSync(root + '/management_portal/static/resident_protocol.js', 'utf8'));
  const p = w.PortalResidentProtocol;
  const sub = p.acquire('member', () => {}, { load: false });
  const states = p.acquireStates(['member'], () => {}, { load: false });
  function check(intake, send) {
    assert.equal(sub.snapshot().state.execution_gate.state, intake);
    assert.equal(p.stateSnapshot('member').state.execution_gate.state, intake);
    assert.equal(sub.snapshot().controls.can_send, send);
  }

  try {
    assert.equal(p.stateSnapshot('absent').state, null);
    assert.equal(p.stateView({}).intake_state, 'unknown');
    assert.equal(p.executionGateView({ intake_state: 'closed' }).reason, 'intake_closed');
    for (const reason of ['manual', 'quota_reserved', 'quota_used_up', '', 'unexpected']) {
      const view = p.executionGateView({ intake_state: 'closed', execution_gate: { state: 'closed', reason } });
      assert.equal(view.reasonText, '已关闭接单');
    }
    assert.equal(p.executionGateView(state).reason, 'quota_threshold');
    assert.match(p.executionGateView(state).reasonText, /额度.*关闭阈值/);
    await sub.load();
    await states.load();
    check('closed', true);

    const stale = snapshot();
    cursor++;
    state = { intake_state: 'open', work_state: 'running' };
    canSend = false;
    w.dispatchEvent(new w.CustomEvent('portal:change', { detail: { resident_events: [{
      resident_id: 'member', event_type: 'resident.state.changed', cursor, payload: { state, controls: controls(false) },
    }] } }));
    check('open', false);

    // Both state and full history reads can complete after the intake event.
    w.PortalResidentService.loadStates = async () => ({ states: [{ resident_id: 'member', ...stale, viewer_state: { unread: false } }] });
    await states.load({ force: true });
    check('open', false);
    w.PortalResidentService.snapshot = async () => stale;
    await sub.load({ force: true });
    check('open', false);
    assert.equal(p.stateSnapshot('member').cursor, cursor);
    assert.equal(sub.snapshot().cursor, cursor);

    w.PortalResidentService.cancelInput = async () => ({ resident_id: 'member', ...stale });
    await p.cancelInput({ resident_id: 'member' });
    check('open', false);
    w.PortalResidentService.cancelInput = async () => ({ resident_id: 'member', cursor: ++cursor, state: { intake_state: 'closed' }, controls: controls(false) });
    await p.cancelInput({ resident_id: 'member' });
    check('closed', false);
    w.PortalResidentService.cancelInput = async () => ({ resident_id: 'member', cursor: ++cursor, state: { intake_state: 'open' }, controls: controls(false) });
    await p.cancelInput({ resident_id: 'member' });
    check('open', false);
    assert.equal(p.executionGateView({ intake_state: 'open', execution_gate: stale.state.execution_gate }).text, '');

    w.PortalResidentService.loadStates = async () => ({ states: [] });
    await states.load({ force: true });
    assert.equal(p.stateSnapshot('member').state, null);
    console.log(JSON.stringify({ ok: true }));
  } finally {
    states.destroy();
    sub.destroy();
    dom.window.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
