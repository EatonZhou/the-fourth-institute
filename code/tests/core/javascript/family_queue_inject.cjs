'use strict';
const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");


const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const { chatWorkspaceScripts } = require('./chat_workspace_modules.cjs');
const { portalWorkbenchScripts } = require('./portal_workbench_scripts.cjs');
const ROOT = path.resolve(__dirname, '../../..');
const FACADE = 'resident_111111111111';
const MEMBER = 'resident_222222222222';
const REQUEST = 'msg_facade_request';
const COPY = 'msg_member_copy';
const tick = () => new Promise(resolve => setTimeout(resolve, 20));

async function main() {
  const dom = new JSDOM('<!doctype html><body><main id="chat"></main></body>', {
    url: 'https://family-queue.fixture.invalid/', runScripts: 'outside-only', pretendToBeVisual: true,
  });
  const w = dom.window;
  const observers = [];
  const Observer = w.MutationObserver;
  w.MutationObserver = class extends Observer { constructor(callback) { super(callback); observers.push(this); } };
  const calls = [], errors = [], notices = [];
  let supported = true, workState = 'running', activeMessageId = 'msg_current', workPhase = '';
  let rejectInjection = false, holdState = null, injectionStatus = 'pending';
  const pendingActions = new Map();
  w.CSS = { escape: value => String(value).replace(/[^a-zA-Z0-9_-]/g, c => `\\${c}`) };
  w.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
  w.matchMedia = media => Object.assign(new w.EventTarget(), { media, matches: false });
  w.PortalIdentity = { username: () => 'fixture-user' };
  w.PortalAPI = { get: async url => {
    assert.match(url, /session-restart/, 'only session restart configuration is requested');
    return { config: {}, restart: null };
  } };
  const template = (strings, ...values) => strings.reduce((s, v, i) => s + v + (values[i] ?? ''), '');
  w.PortalI18n = { t: x => x, message: x => x, text: template, html: template, markup: x => x };
  w.eval(require('node:child_process').execFileSync('python3', ['-c',
    'from management_portal.resources.portal import portal_route_script; print(portal_route_script().decode())'],
  { cwd: ROOT, encoding: 'utf8' }));
  // Only the instruction transport is a fixture. Service, protocol, panel,
  // rendering, DOM click delegation and action locking use production code.
  w.PortalInstructionClient = { execute: async (instruction, args) => {
    calls.push({ instruction, args: JSON.parse(JSON.stringify(args)) });
    if (pendingActions.has(args.message_id)) return pendingActions.get(args.message_id);
    if (instruction === 'ReassignRequest') return { resident_id: args.resident_id };
    if (instruction === 'ListResidentInputHistory') return { entries: [] };
    if (instruction === 'ListResidentStates') {
      if (holdState) await holdState;
      return { states: [{ resident_id: MEMBER, controls: { active_turn_input: supported },
        state: { work_state: workState, active_message_id: activeMessageId, work_phase: workPhase } }] };
    }
    if (instruction === 'InjectMailboxItem') {
      if (rejectInjection) throw new Error('fixture: 当前请求已经离开队列');
      return { resident_id: args.resident_id, accepted: true, injected: injectionStatus === 'delivered', status: injectionStatus, delivery_status: injectionStatus };
    }
    if (instruction === 'CancelInput') return { cancelled: true };
    throw new Error(`Unexpected instruction: ${instruction}`);
  } };
  for (const name of ['portal_state.js', 'portal_page_state.js', 'portal_ui_primitives.js', 'portal_ui.js',
    'portal_overlay.js', 'portal_resource_chips.js', 'portal_image_editor.js', 'portal_editor_open_service.js',
    'portal_command_registry.js', 'portal_workbench_context.js', ...portalWorkbenchScripts(),
    'portal_resident_service.mjs', 'resident_protocol.js', ...chatWorkspaceScripts()]) {
    w.eval(fixtureScript(fixtureStaticPath(name)));
  }
  w.PortalUI.toast = (text, kind) => notices.push({ text, kind });
  const panel = w.PortalChatWorkspace.panelPackage.create({ root: w.document.getElementById('chat'),
    id: 'familyQueueFixture', autoLoad: false, target: { resident_id: FACADE }, onError: error => errors.push(error.message) });
  const message = { message_id: REQUEST, role: 'user', author_id: 'fixture-user', content_parts: [{ type: 'text', text: 'queued request' }],
    relay: { state: 'queued', resident_id: MEMBER, message_id: COPY, title: 'Actual member', ahead: 1,
      via: [{ resident_id: 'resident_333333333333', title: 'Nested facade' }] } };
  let refreshes = 0;
  let snapshot = { family_facade: { resident_id: FACADE }, messages: [message] };
  // The chat header shows role availability, not alert-contact configuration.
  const metadata = { chat_workspace: { header: { subtitle_parts: [{ identity: 'family', text: 'Family' }] }, composer: {} } };
  const healthSnapshot = { ...snapshot, family_facade: { ...snapshot.family_facade,
    alert_contact: { status: 'missing' }, nodes: [{ role: 'router', availability: { status: 'available' } }] } };
  const healthLabel = () => w.PortalChatWorkspace.projectResidentConversation(metadata, healthSnapshot)
    .chat_workspace.header.subtitle_parts.find(part => part.identity === 'family_availability')?.text || '';
  assert.equal(healthLabel(), '', 'missing alert contact does not add a header notice');
  healthSnapshot.family_facade.nodes.push({ role: 'steward', availability: { status: 'unavailable', reason: '额度已用尽' } });
  assert.equal(healthLabel(), 'Steward：额度已用尽');
  healthSnapshot.family_facade.alert_contact.status = 'configured';
  healthSnapshot.family_facade.nodes.pop();
  assert.equal(healthLabel(), '', 'healthy roles clear the notice');
  // An open facade keeps its projection metadata while roster snapshots change.
  const rosterMetadata = { chat_workspace: { header: { subtitle_parts: [
    { identity: 'family', text: 'Family 门面（2 位成员）' },
    { identity: 'resident', text: FACADE },
  ] }, composer: {} } };
  const rosterSnapshot = { ...snapshot, family_facade: { resident_id: FACADE,
    members: [{ resident_id: MEMBER }, { resident_id: 'resident_333333333333' },
      { resident_id: 'resident_444444444444' }] } };
  const roster = () => w.PortalChatWorkspace.projectResidentConversation(rosterMetadata, rosterSnapshot)
    .chat_workspace;
  assert.equal(roster().header.subtitle_parts[0].text, 'Family');
  assert.equal(roster().header.subtitle_parts[1].text, FACADE, 'unrelated identity text is retained');
  assert.match(roster().rendering.empty_text, /resident_444444444444/, 'new members appear without a page reload');
  rosterSnapshot.family_facade.members.pop();
  assert.doesNotMatch(roster().rendering.empty_text, /resident_444444444444/, 'removal updates the same facade');
  assert.match(roster().rendering.empty_text, /resident_333333333333/);
  rosterSnapshot.family_facade.members = [];
  assert.doesNotMatch(roster().rendering.empty_text, /成员：/, 'an empty roster shows no roster');
  delete rosterSnapshot.family_facade.members;
  assert.equal(roster().header.subtitle_parts[0].text, 'Family', 'partial snapshots keep the current facade label');
  assert.equal(roster().header.subtitle_parts[1].text, FACADE, 'partial snapshots preserve resident identity');
  assert.equal(rosterMetadata.chat_workspace.header.subtitle_parts[0].text, 'Family 门面（2 位成员）',
    'the cached metadata is not mutated');
  panel.protocol = { snapshot: () => snapshot, load: async () => { refreshes++; return snapshot; }, destroy() {} };
  function render() {
    const projected = w.PortalChatWorkspace.projectResidentConversation({}, snapshot);
    panel.detail = { messages: projected.messages, chat_workspace: { composer: {} } };
    panel.workspace.setMessages(projected.messages);
    panel.syncActions();
  }
  const button = () => panel.workspace.root.querySelector('[data-portal-message-action="family-request-inject"]');
  const injections = () => calls.filter(c => c.instruction === 'InjectMailboxItem');
  try {
    message.relay.held = true;
    render();
    assert.ok(button(), 'legacy flags do not block injection');
    assert.doesNotMatch(panel.workspace.root.textContent, /已暂存/);
    delete message.relay.held;
    render();
    assert.ok(button(), 'queued facade request has an immediate-injection button');
    assert.equal(button().textContent, '立即注入');
    let release;
    holdState = new Promise(resolve => { release = resolve; });
    button().click(); button().click();
    assert.equal(button().disabled, true, 'pending capability request disables duplicate clicks');
    release(); holdState = null; await tick();
    assert.deepEqual(injections(), [{ instruction: 'InjectMailboxItem', args: { resident_id: MEMBER, message_id: COPY } }],
      'nested facade injects the exact worker copy, never the facade request');
    assert.equal(refreshes, 1, 'facade refreshes after member acknowledgement');
    assert.ok(notices.some(n => /等待.*接收/.test(n.text)), 'pending is not reported as delivered');
    assert.equal(button().disabled, false);

    supported = false; button().click(); await tick();
    assert.equal(injections().length, 1);
    assert.match(errors.at(-1), /不支持|不能.*接收/);
    assert.equal(button().disabled, false, 'unsupported leaves the request actionable');
    supported = undefined; button().click(); await tick();
    assert.equal(injections().length, 1);
    assert.match(errors.at(-1), /无法确认/);
    supported = true; workState = 'idle'; injectionStatus = 'next_turn';
    const idleErrors = errors.length;
    button().click(); await tick();
    assert.equal(injections().length, 2, 'idle member state must not block the authoritative injection request');
    assert.equal(errors.length, idleErrors);
    assert.match(notices.at(-1).text, /下一轮/);
    injectionStatus = 'pending';
    workState = 'running'; rejectInjection = true; button().click(); await tick();
    assert.equal(injections().length, 3);
    assert.match(errors.at(-1), /已经离开队列/);
    assert.ok(button(), 'failed injection leaves request and retry control visible');
    rejectInjection = false; button().click(); await tick();
    assert.equal(injections().length, 4, 'retry after failure succeeds');

    holdState = new Promise(resolve => { release = resolve; });
    button().click();
    message.relay = { ...message.relay, message_id: 'msg_new_member_copy' }; render();
    release(); holdState = null; await tick();
    assert.equal(injections().length, 4, 'reroute during preflight never injects stale copy');
    message.relay.message_id = COPY;
    render(); holdState = new Promise(resolve => { release = resolve; });
    button().click(); panel.targetRevision++;
    release(); holdState = null; await tick();
    assert.equal(injections().length, 4, 'conversation change cancels pending preflight');
    for (const state of ['routing', 'delivering', 'running', 'completed']) {
      message.relay.state = state; render();
      assert.equal(button(), null, `${state} is not a queued injection action`);
    }
    message.relay.state = 'queued'; delete message.relay.message_id; render();
    assert.ok(!button() || button().disabled, 'missing member message identity cannot inject');
    message.relay.message_id = COPY; render();
    const readonly = w.PortalChatWorkspace.requestProgressHtml({ ...message.relay, request_message_id: REQUEST }, {}, { actions: false });
    assert.ok(!readonly.includes('family-request-inject'), 'read-only chatroom progress has no injection action');

    // A created turn can be queued while binding or awaiting execution capacity.
    // Admission and fallback are decided by the service, even without an active ID.
    workState = 'queued';
    for (const phase of ['starting_session', 'waiting_capacity', 'waiting_dispatch', 'waiting_quota']) {
      workPhase = phase;
      const before = injections().length;
      const errorCount = errors.length;
      button().click(); await tick();
      assert.equal(injections().length, before + 1, `${phase} keeps the member's active turn injectable`);
      assert.deepEqual(injections().at(-1).args, { resident_id: MEMBER, message_id: COPY });
      assert.equal(errors.length, errorCount, `${phase} is not reported as having no active work`);
      assert.equal(notices.at(-1).kind, 'success');
      assert.match(notices.at(-1).text, /等待.*接收/, 'acceptance remains pending, not delivered');
    }
    injectionStatus = 'next_turn';
    for (const [state, active] of [['queued', ''], ['idle', ''], ['stopping', 'msg_current'], ['running', '']]) {
      workState = state; activeMessageId = active;
      const before = injections().length;
      const errorCount = errors.length;
      button().click(); await tick();
      assert.equal(injections().length, before + 1, `${state}/${active} defers admission to the service`);
      assert.equal(errors.length, errorCount);
      assert.match(notices.at(-1).text, /下一轮/);
      assert.equal(notices.at(-1).kind, 'success');
    }

    snapshot = { messages: [], controls: { active_turn_input: true } };
    panel.workspace.setTarget({ resident_id: MEMBER });
    panel.workspace.applyContract({ schema: 'portal.chat_workspace.v3', target: { kind: 'resident', id: MEMBER },
      header: { title: 'Ordinary member' }, messages: [], composer: {
        queue: { items: [{ message_id: COPY, text: 'ordinary queued' }], active_turn_input_supported: true } } });
    panel.workspace.root.querySelector('[data-workspace-queue-inject]').click(); await tick();
    assert.deepEqual(injections().at(-1).args, { resident_id: MEMBER, message_id: COPY }, 'ordinary Resident queue still uses the same instruction');

    const errorCount = errors.length;
    panel.protocol.load = async () => { throw new Error('refresh unavailable'); };
    const accepted = await panel.queueAction('injectInput', COPY);
    assert.equal(accepted.accepted, true, 'retain the receipt when a subsequent refresh fails');
    assert.equal(errors.length, errorCount);
    assert.equal(notices.at(-1).kind, 'warning');
    assert.match(notices.at(-1).text, /刷新.*refresh unavailable/);

    // Switching the mounted panel must not carry over a busy button, a
    // confirmation, or feedback from the previous Resident.
    const select = async (resident_id, message_id) => {
      await panel.setResident(resident_id, {load:false});
      const composer = {queue:{resident_id, items:[{message_id}], active_turn_input_supported:true}};
      panel.detail = {chat_workspace:{composer}};
      panel.workspace.applyContract({schema:'portal.chat_workspace.v3', target:{kind:'resident',id:resident_id},
        header:{title:resident_id}, messages:[], composer});
      panel.syncActions();
    };
    const withdraw = () => panel.workspace.root.querySelector('[data-workspace-queue-delete]');
    const activeFamily = {messages:[{role:'user',message_id:REQUEST,relay:{state:'running',resident_id:MEMBER}}]};
    await select(FACADE, REQUEST);
    panel.protocol = {snapshot:() => activeFamily, destroy() {}};
    let confirm;
    w.PortalUI.confirm = () => new Promise(resolve => { confirm = resolve; });
    const stop = panel.stopFamily();
    await select(MEMBER, COPY);
    confirm(true);
    await stop;
    const cancellations = () => calls.filter(c => c.instruction === 'CancelInput').map(c => c.args);
    assert.deepEqual(cancellations(), [], 'the previous view cannot stop work after switching');
    await select(FACADE, REQUEST);
    panel.protocol = {snapshot:() => activeFamily, destroy() {}};
    w.PortalUI.confirm = async () => true;
    await panel.stopFamily();
    assert.deepEqual(cancellations(), [{resident_id:FACADE, message_id:REQUEST}]);
    const start = calls.length;
    let releaseOld, rejectCurrent;
    pendingActions.set(REQUEST, new Promise(resolve => { releaseOld = resolve; }));
    pendingActions.set(COPY, new Promise((_, reject) => { rejectCurrent = reject; }));
    const beforeNotices = notices.length, beforeErrors = errors.length;
    await select(FACADE, REQUEST);
    withdraw().click();
    await select(MEMBER, COPY);
    assert.equal(withdraw().disabled, false, 'another Resident can withdraw immediately');
    withdraw().click();
    await select(FACADE, REQUEST);
    assert.equal(withdraw().disabled, true, 'switching back keeps the original action locked');
    withdraw().click();
    await select(MEMBER, COPY);
    releaseOld({cancelled:true});
    await tick();
    assert.equal(withdraw().disabled, true, 'the previous receipt cannot unlock the member action');
    await select(FACADE, REQUEST);
    rejectCurrent(new Error('late member error'));
    pendingActions.clear();
    await tick();
    assert.deepEqual(calls.slice(start).filter(c => c.instruction === 'CancelInput').map(c => c.args), [
      {resident_id:FACADE, message_id:REQUEST}, {resident_id:MEMBER, message_id:COPY},
    ]);
    assert.equal(notices.length, beforeNotices, 'stale withdrawal success is silent');
    assert.equal(errors.length, beforeErrors, 'stale withdrawal failure is silent');

    const other = 'resident_333333333333';
    const item = {message_id:REQUEST, family_status:{request_message_id:REQUEST, resident_id:MEMBER}};
    const reassignments = () => calls.filter(c => c.instruction === 'ReassignRequest');
    const reloads = [];
    panel.reload = async () => reloads.push(panel.target().resident_id);
    for (const correct of [false, true]) {
      await select(FACADE, REQUEST);
      panel.familyStatusFamily = {members:[{resident_id:other}]};
      let answer;
      w.PortalUI.prompt = () => new Promise(resolve => { answer = resolve; });
      const action = correct ? panel.correctFamilyRoute(item) : panel.reassignFamilyRequest(item, other);
      await select(MEMBER, COPY);
      if (correct) await select(FACADE, REQUEST);
      answer(correct ? {choice:other, value:'reason'} : 'reason');
      await action;
    }
    assert.deepEqual(reassignments(), [], 'stale prompts cannot submit, even after switching back');
    assert.deepEqual(reloads, []);

    panel.familyStatusFamily = {members:[{resident_id:other}]};
    w.PortalUI.prompt = async () => ({choice:other, value:'reason'});
    pendingActions.set(REQUEST, new Promise(resolve => { releaseOld = resolve; }));
    const submitted = panel.correctFamilyRoute(item);
    await tick();
    assert.deepEqual(reassignments().at(-1).args,
      {resident_id:FACADE, message_id:REQUEST, member_id:other, reason:'reason'});
    await select(MEMBER, COPY);
    releaseOld({resident_id:FACADE});
    await submitted;
    pendingActions.clear();
    assert.deepEqual(reloads, [], 'old correction cannot reload the new chat');
    assert.equal(notices.length,beforeNotices);
    await select(FACADE, REQUEST);
    panel.familyStatusFamily = {members:[{resident_id:other}]};
    w.PortalUI.prompt = async () => 'reason';
    await panel.reassignFamilyRequest(item, other);
    assert.equal(reassignments().length,2);
    assert.deepEqual(reloads,[FACADE]);
    assert.equal(notices.at(-1).kind,'success');
    console.log(JSON.stringify({ status: 'passed', cases: ['queued-render', 'nested-member-copy', 'duplicate-click', 'pending-receipt',
      'unsupported', 'unknown-capability', 'idle', 'failure-retry', 'reroute-race', 'target-change', 'nonqueued', 'missing-id', 'readonly',
      'waiting-active-turn', 'held-queue', 'stopping', 'missing-active-id', 'ordinary-queue', 'refresh-after-acceptance',
      'stop-confirmation', 'per-resident-lock', 'stale-feedback', 'reassign-confirmation', 'reassign-receipt'], calls }));
  } finally { await tick(); panel.destroy(); for (const observer of observers) observer.disconnect(); await tick(); w.close(); }
}
main().catch(error => { console.error(error); process.exitCode = 1; });
