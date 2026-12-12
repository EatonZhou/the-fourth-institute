'use strict';
const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

// The Family status view: each member's work state, execution account and
// weekly quota, a session move in progress, the member's runtime settings,
// opening and closing work intake, the expanded details, the summary line,
// and the view opened as a popover from the Chat or mounted in a container.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const { chatWorkspaceScript } = require('./chat_workspace_bundle.cjs');
const { portalWorkbenchScripts } = require('./portal_workbench_scripts.cjs');
const input = JSON.parse(fs.readFileSync(0, 'utf8'));
const dom = new JSDOM('<section id="fixture"></section>', {
  url: 'https://chat.fixture.invalid/lineage', pretendToBeVisual: true, runScripts: 'outside-only',
});
const w = dom.window;
const observers = new Set();
const NativeMutationObserver = w.MutationObserver;
w.MutationObserver = class extends NativeMutationObserver {
  constructor(callback) { super(callback); observers.add(this); }
};
w.CSS = { escape: value => String(value).replace(/[^a-zA-Z0-9_-]/g, char => `\\${char}`) };
w.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
w.matchMedia = query => Object.assign(new w.EventTarget(), { media: query, matches: false });
w.PortalIdentity = { username: () => 'sample_admin' };
w.eval(input.routeScript);
for (const name of ['portal_refresh_coordinator.js', 'portal_state.js', 'portal_page_state.js', 'portal_text.js', 'portal_ui_primitives.js', 'portal_ui.js',
  'portal_overlay.js', 'portal_resource_chips.js', 'portal_image_editor.js', 'portal_editor_open_service.js',
  'portal_command_registry.js', 'portal_workbench_context.js', ...portalWorkbenchScripts(), 'resident_protocol.js']) {
  w.eval(fixtureScript(fixtureStaticPath(name)));
}
w.eval(chatWorkspaceScript());
const settle = async () => { for (let turn = 0; turn < 12; turn += 1) await new Promise(resolve => setTimeout(resolve, 0)); };
const text = node => (node?.textContent || '').replace(/\s+/g, ' ').trim();
const toasts = [];
w.PortalUI.toast = (message, tone) => toasts.push([String(message), tone]);

const now = Math.floor(Date.now() / 1000);
const fresh = windows => ({ fresh: true, valid_until: now + 600, windows });
const accounts = [
  { account_id: 'acct_lead', provider: 'codex', label: 'Lead account', quota_reserve: fresh([{ window: 'seven_day', remaining_percent: 5 }]) },
  { account_id: 'acct_a', provider: 'codex', label: 'Account A', quota_reserve: fresh([
    { window: 'seven_day', remaining_percent: 42, resets_at: '2026-11-01T00:00:00Z' }, { window_duration_mins: 10080, remaining_percent: 35 },
    { window: 'five_hour', remaining_percent: 1 }]) },
  { account_id: 'acct_route', provider: 'claude', backend_route_id: 'route_x', label: 'Routed account',
    quota_reserve: { fresh: false, valid_until: now + 600, windows: [{ window: 'seven_day', remaining_percent: 50 }] } },
  { account_id: 'acct_low', label: 'Low account', quota_reserve: fresh([{ window: 'seven_day', remaining_percent: 4 }]) },
  { account_id: 'acct_usd', label: 'Balance account', quota_reserve: { fresh: true, currency: 'USD', remaining_balance: 12.5 } },
  { account_id: 'acct_expired', label: 'Expired account', quota_reserve: { fresh: true, valid_until: now - 5, windows: [{ window: 'seven_day', remaining_percent: 70 }] } },
];
const member = (resident_id, title, accountId, extra = {}) => ({ resident_id, title, role: 'member', accountId, ...extra });
const nodes = [
  member('res_lead', 'Lead', 'acct_lead', { role: 'steward' }),
  member('res_run', 'Runner', 'acct_a'),
  member('res_queue', 'Queued', ''),
  member('res_stop', 'Stopping', 'acct_low'),
  member('res_idle', 'Idle', 'acct_usd'),
  member('res_fail', 'Failed', 'acct_expired'),
  member('res_move', 'Moving', 'acct_a'),
  member('res_wait', 'Waiting', 'acct_a'),
];
const state = extra => ({ intake_state: 'open', execution_gate: { state: 'open' }, ...extra });
const snapshots = {
  res_lead: { state: state({ work_state: 'idle' }), messages: [] },
  res_run: {
    state: state({ work_state: 'running', queued_count: 2, active_message_id: 'msg_run' }),
    runtime_settings: { model: 'model-x', reasoning_effort: 'high' },
    messages: [{ message_id: 'msg_run', role: 'user', content_parts: [{ type: 'text', text: 'Write the tests' }], activated_at: '2026-10-26T01:00:00Z' }],
  },
  res_queue: { state: state({ work_state: 'queued', queued_count: 1, active_message_id: 'msg_far' }), messages: [] },
  res_stop: { state: state({ work_state: 'stopping', execution_gate: { state: 'closed', reason: 'quota_used_up' } }), messages: [] },
  res_idle: { state: state({ work_state: 'idle', intake_state: 'closed' }), messages: [] },
  res_fail: { state: state({ work_state: 'idle' }), input_states: [{ state: 'failed', error: { message: 'model refused' } }], messages: [] },
  res_move: { state: state({ work_state: 'idle' }), messages: [] },
  res_wait: { state: state({ work_state: 'idle' }), messages: [] },
};

const calls = [];
const runtimes = new Map();
const menuOpens = [];
w.PortalNav = { openResidentMenu: async options => menuOpens.push({...options}) };
let quotaFailure = null;
let family = { title: 'Build Family', lineage_id: 'lineage_sample', nodes };
w.PortalResidentService = {
  projection: async ({ residentId }) => { calls.push(['projection', residentId]); return { family_facade: family }; },
  setIntake: async payload => { calls.push(['setIntake', { ...payload }]); },
};
w.PortalResidentRuntimeController = {
  bind(residentId, handlers) {
    const node = nodes.find(row => row.resident_id === residentId);
    const runtime = {
      handlers, opened: [], closed: 0, destroyed: 0,
      canEdit: residentId !== 'res_idle',
      state: () => ({ canEdit: runtime.canEdit, canRestart: false }),
      load: async () => ({
        detail: {
          resident: { backend: 'codex', description: `${node.title} duties` },
          // The real detail endpoint returns an empty presentation for every
          // ordinary member, including Router and Steward.
          family_facade: {},
          execution_account: node.accountId ? { account_id: node.accountId } : {},
          ...(residentId === 'res_queue' ? { provider_session: { provider: 'claude', account_id: 'route_x' } } : {}),
          allows: { SetIntakeOpen: true },
        },
        settings: residentId === 'res_run' ? { model: 'model-x', reasoning_effort: 'high' }
          : residentId === 'res_stop' ? { model: 'detail-model', reasoning_effort: 'medium' } : {},
      }),
      close: () => { runtime.closed += 1; },
      destroy: () => { runtime.destroyed += 1; },
    };
    runtimes.set(residentId, runtime);
    return runtime;
  },
};
const released = [];
const memberListeners = new Map();
const stateView = w.PortalResidentProtocol.stateView;
let stateViews = 0;
w.PortalResidentProtocol = {
  ...w.PortalResidentProtocol,
  stateView(value) { stateViews++; return stateView(value); },
  stateSnapshot: id => ({latest_input_status: snapshots[id]?.input_states?.at(-1)?.state}),
  acquireStates(ids, listener, options) {
    assert.equal(options.includeViewerState, false);
    assert.equal(options.consumer, 'family_member');
    const notify = (id, snapshot) => listener({replace: false, changedResidentIds: [id], states: {[id]: snapshot.state}});
    for (const id of ids) memberListeners.set(id, ({snapshot}) => notify(id, snapshot));
    return {
      async load({residentIds = ids}) {
        calls.push(['states', [...residentIds]]);
        for (const id of residentIds) notify(id, snapshots[id]);
      },
      destroy() { for (const id of ids) { memberListeners.delete(id); released.push(id); } },
    };
  },
  acquire: (residentId, listener, options) => {
    calls.push(['acquire', residentId, options.consumer]);
    return { load: async () => JSON.parse(JSON.stringify(snapshots[residentId])), destroy: () => calls.push(['releaseDetail', residentId]) };
  },
};
let chatPreference = {muted_member_ids: [], solo_member_id: ''};
w.PortalInstructionClient = {
  execute: async (instruction, args) => {
    calls.push([instruction, { ...args }]);
    if (instruction === 'GetAgentStatusSummary') {
      if (quotaFailure) throw quotaFailure;
      return { accounts };
    }
    if (instruction === 'GetFamilyChatPreferences') return {...chatPreference};
    if (instruction === 'UpdateFamilyChatPreferences') {
      if (args.control === 'mute') chatPreference.muted_member_ids = args.enabled ? [args.member_id] : [];
      else chatPreference.solo_member_id = args.enabled ? args.member_id : '';
      return {...chatPreference};
    }

    return { message: { message_id: args.message_id, role: 'user', content_parts: [{ type: 'text', text: 'Fetched task' }] } };
  },
};

const escapeHtml = value => String(value ?? '').replace(/[&<>"']/g, char => `&#${char.charCodeAt(0)};`);
const familyStatus = w.PortalChatWorkspaceFamilyStatus.createFamilyStatus({
  escapeHtml, footerTime: value => (value ? `at ${value}` : ''),
  sessionRestartActive: w.PortalChatWorkspaceRuntimeSettings.sessionRestartActive,
});
const row = (root, id) => root.querySelector(`[data-family-status-row="${id}"]`);
const cells = (root, id) => [...row(root, id).children];
const work = (root, id) => text(row(root, id).querySelector('.familyStatusWork'));

async function membersQuotaAndSummary() {
  const summaries = [];
  const anchor = w.document.createElement('button');
  w.document.body.append(anchor);
  const view = familyStatus.createFamilyStatusView('res_facade', anchor, line => summaries.push(line));
  const root = () => w.document.querySelector('.familyStatusPanel');
  try {
    view.open();
    assert.equal(view.isOpen(), true);
    assert.equal(root().getAttribute('role'), 'dialog', 'opened from the Chat it is a popover');
    await settle();
    assert.equal(root().getAttribute('aria-label'), 'Build Family · 成员状态');
    assert.deepEqual(calls.filter(call => call[0] === 'GetAgentStatusSummary'), [['GetAgentStatusSummary', {}]], 'the quota comes from the Home summary');
    assert.deepEqual(calls.filter(call => call[0] === 'states'), [['states', nodes.map(node => node.resident_id)]]);
    assert.deepEqual(calls.filter(call => ['acquire', 'GetMessage'].includes(call[0])), []);

    runtimes.get('res_move').handlers.onState({ restart: { status: 'accepted', phase: 'creating_session', restart_id: 'r1' } });
    runtimes.get('res_wait').handlers.onState({ restart: { status: 'accepted', phase: 'waiting_current_execution', restart_id: 'r2' } });
    assert.deepEqual(nodes.map(node => work(root(), node.resident_id)),
      ['空闲', '工作中', '等待执行', '停止中', '空闲', '失败', '迁移中', '等待本轮后迁移']);
    assert.deepEqual([...root().querySelectorAll('th')].map(text), ['节点', 'backend', '周剩余', '工作状态', '静音 / 对话']);
    assert.equal(summaries.at(-1), '运行 2 · 排队 3 · 需关注 3', 'the summary counts work, queue and members that need attention');
    assert.equal(text(row(root(), 'res_run').querySelector('.familyStatusQueue')), '排队 2');
    assert.equal(row(root(), 'res_run').querySelector('.familyStatusWork').dataset.working, 'true');
    assert.equal(row(root(), 'res_idle').querySelector('.familyStatusWork').dataset.working, 'false');
    // A nested Family can be working while its facade is idle and intake is
    // closed. The visible row follows the same projection as the Chat badge.
    const renders = summaries.length;
    stateViews = 0;
    for (const {resident_id} of nodes) memberListeners.get(resident_id)({snapshot: snapshots[resident_id]});
    memberListeners.get('res_idle')({snapshot: {state: state({work_state: 'idle', intake_state: 'closed',
      family_activity: {work_state: 'running'}}), messages: []}});
    await Promise.resolve();
    assert.equal(summaries.length - renders, 1, 'one render for a burst of state changes');
    assert.equal(stateViews, nodes.length, 'summary and row share each member state view');
    assert.equal(work(root(), 'res_idle'), '工作中');
    assert.equal(row(root(), 'res_idle').querySelector('[data-family-status-intake]').getAttribute('aria-checked'), 'false');
    assert.equal(summaries.at(-1), '运行 3 · 排队 3 · 需关注 3');
    memberListeners.get('res_idle')({snapshot: snapshots.res_idle});
    await Promise.resolve();
    assert.equal(work(root(), 'res_idle'), '空闲', 'live completion changes the visible status without opening details');

    const quota = id => cells(root(), id)[2];
    assert.equal(text(quota('res_run').querySelector('.familyStatusQuotaValue')), '35%', 'the lowest weekly window counts');
    assert.equal(quota('res_run').getAttribute('title'), '周额度重置：at 2026-11-01T00:00:00Z');
    assert.equal(quota('res_run').querySelector('.familyStatusQuotaTrack span').getAttribute('style'), 'width:35%');
    assert.equal(text(quota('res_queue')), '未知', 'a stale reading shows no number');
    assert.equal(quota('res_queue').getAttribute('title'), '观测过期，待刷新');
    assert.equal(text(cells(root(), 'res_queue')[1].querySelector('span span')), 'claude · Routed account', 'a routed member finds its account by route');
    assert.equal(text(quota('res_fail')), '未知', 'an expired reading shows no number');
    assert.equal(quota('res_fail').getAttribute('title'), '无有效周额度观测');
    assert.equal(text(quota('res_idle')), '12.5 USD', 'a balance account shows its balance');
    assert.equal(quota('res_stop').className, '');
    assert.doesNotMatch(quota('res_stop').getAttribute('title'), /评估/);
    assert.equal(text(quota('res_stop')), '4%');
    assert.equal(text(quota('res_lead')), '5%');
    assert.equal(quota('res_run').className, '');

    const mix = (id, mode) => row(root(), id).querySelector(`[data-family-mix="${mode}"]`);
    assert.equal(mix('res_lead', 'mute'), null, 'roles have no personal routing controls');
    assert.ok(mix('res_run', 'mute'), 'members offer M');
    mix('res_run', 'mute').click(); await settle();
    assert.equal(mix('res_run', 'mute').getAttribute('aria-pressed'), 'true');
    mix('res_run', 'solo').click(); await settle();
    assert.equal(mix('res_run', 'solo').getAttribute('aria-pressed'), 'true');
    assert.equal(mix('res_run', 'mute').getAttribute('aria-pressed'), 'true', 'Solo preserves independent Mute');
    mix('res_run', 'solo').click(); await settle();
    assert.equal(mix('res_run', 'mute').getAttribute('aria-pressed'), 'true', 'exit Solo restores M');
    const intake = id => cells(root(), id)[3].querySelector('button');
    assert.equal(text(intake('res_run')), 'open');
    assert.equal(intake('res_run').getAttribute('aria-checked'), 'true');
    assert.equal(text(intake('res_idle')), 'closed');
    assert.equal(text(intake('res_move')), 'open', 'migration leaves the recorded intake visible');
    assert.equal(intake('res_move').disabled, true);
    const settings = id => cells(root(), id)[1].querySelector('[data-family-status-settings]');
    assert.equal(settings('res_move').disabled, true, 'nor settings while it moves');
    assert.equal(settings('res_idle').disabled, true, 'a member whose runtime cannot be changed has no settings');
    assert.match(text(settings('res_run').querySelector('.familyStatusRuntime')), /model-x/, 'the member model is visible without expanding details');
    assert.match(text(settings('res_run').querySelector('.familyStatusRuntime')), /high/);
    assert.match(text(settings('res_stop').querySelector('.familyStatusRuntime')), /detail-model/, 'a lightweight snapshot without settings retains the loaded runtime model');
    assert.match(text(settings('res_lead').querySelector('.familyStatusRuntime')), /Provider default/, 'unresolved provider defaults must be explicit');
    root().querySelector('.familyStatusBody').scrollLeft = 80;
    runtimes.get('res_lead').handlers.onState({
      detail: { resident: { backend: 'codex' } }, settings: {},
      catalog: { default_model: 'catalog-model', runtime_capabilities: { settings: ['model', 'service_tier'] },
        service_tiers_by_model: { 'catalog-model': ['priority'] } },
    });
    assert.match(text(settings('res_lead').querySelector('.familyStatusRuntime')), /catalog-model/, 'the catalog resolves an inherited default model');
    assert.equal(root().querySelector('.familyStatusBody').scrollLeft, 80, 'a live member refresh preserves the horizontal reading position');
    assert.match(text(settings('res_lead').querySelector('.familyStatusRuntime')), /Fast 关/);
    runtimes.get('res_lead').handlers.onState({
      detail: { resident: { backend: 'claude' } }, settings: { model: 'claude-model', reasoning_effort: 'high' }, catalog: {},
    });
    assert.match(text(settings('res_lead').querySelector('.familyStatusRuntime')), /claude-model/, 'a changed backend/model replaces the prior catalog model');
    assert.doesNotMatch(text(settings('res_lead').querySelector('.familyStatusRuntime')), /catalog-model/);

    row(root(), 'res_run').querySelector('[data-family-status-detail]').click();
    await settle();
    assert.deepEqual(calls.filter(call => call[0] === 'acquire'), [['acquire', 'res_run', 'family_member']]);
    const details = row(root(), 'res_run').nextElementSibling.querySelector('dl');
    const pairs = Object.fromEntries([...details.querySelectorAll('dt')].map(dt => [text(dt), text(dt.nextElementSibling)]));
    assert.deepEqual({ ...pairs }, {
      工作状态: '工作中 · 排队 2', 职责: 'Runner duties', 模型: 'model-x · high', 当前任务: 'Write the tests', 开始处理: 'at 2026-10-26T01:00:00Z',
      最近活动: '—', 周额度重置: 'at 2026-11-01T00:00:00Z',
    }, 'the details show the member’s work');
    assert.equal(row(root(), 'res_run').querySelector('[data-family-status-detail]').getAttribute('aria-expanded'), 'true');
    row(root(), 'res_fail').querySelector('[data-family-status-detail]').click();
    await settle();
    const failure = row(root(), 'res_fail').nextElementSibling;
    assert.match(text(failure), /错误model refused/);
    memberListeners.get('res_fail')({snapshot: {...snapshots.res_fail, state: state({work_state: 'finalization_failed', error: 'commit <failed>'})}});
    await Promise.resolve();
    assert.equal(work(root(), 'res_fail'), '收尾失败');
    assert.match(text(row(root(), 'res_fail').nextElementSibling), /错误commit <failed>/);
    memberListeners.get('res_fail')({snapshot: snapshots.res_fail});
    assert.equal(work(root(), 'res_queue'), '等待执行');
    row(root(), 'res_queue').querySelector('[data-family-status-detail]').click();
    await settle();
    assert.deepEqual(calls.filter(call => call[0] === 'GetMessage'), [['GetMessage', { resident_id: 'res_queue', message_id: 'msg_far' }]]);
    assert.match(text(row(root(), 'res_queue').nextElementSibling), /当前任务Fetched task/, 'the fetched active message is the task');
    row(root(), 'res_run').querySelector('[data-family-status-detail]').click();
    assert.equal(row(root(), 'res_run').nextElementSibling.dataset.familyStatusRow, 'res_queue', 'a second click folds the details');

    const projections = calls.filter(call => call[0] === 'projection').length;
    intake('res_idle').click();
    await settle();
    assert.deepEqual(calls.find(call => call[0] === 'setIntake'), ['setIntake', { resident_id: 'res_idle', open: true }],
      'a closed intake is opened');
    assert.equal(calls.filter(call => call[0] === 'projection').length, projections);
    assert.deepEqual(calls.filter(call => call[0] === 'states').at(-1), ['states', ['res_idle']]);
    assert.deepEqual(calls.filter(call => call[0] === 'releaseDetail'), [['releaseDetail', 'res_run']]);

    view.close();
    assert.equal(view.isOpen(), false);

  } finally {
    view.destroy();
  }
  assert.equal(w.document.querySelector('.familyStatusPanel'), null, 'destroy removes the view');
  assert.deepEqual([...released].sort(), nodes.map(node => node.resident_id).sort(), 'and releases every member subscription');
  assert.ok([...runtimes.values()].every(runtime => runtime.destroyed === 1));
  anchor.remove();
}

async function openedAndMounted() {
  const chat = w.PortalChatWorkspace;
  released.length = 0;
  family = { title: 'Small Family', lineage_id: 'lineage_sample', nodes: [nodes[1]] };
  const anchor = w.document.createElement('button');
  w.document.body.append(anchor);
  const popover = await chat.openFamilyStatus('res_facade', { anchor });
  try {
    assert.equal(popover.isOpen(), true, 'the Chat opens the view at once');
    await settle();
    const root = w.document.querySelector('.familyStatusPanel');
    assert.equal(root.parentElement, w.document.body);
    assert.deepEqual([...root.querySelectorAll('[data-family-status-row]')].map(node => node.dataset.familyStatusRow), ['res_run']);
    assert.equal(text(row(root, 'res_run').querySelector('.familyStatusName')), 'Runner');
    assert.equal(row(root, 'res_run').querySelector('.familyStatusName').getAttribute('href'),
      '/lineage?resident=res_run&lineage=lineage_sample&open_chat=1');
    assert.equal(text(root.querySelector('.familyStatusIntakeNote')), '关闭接单只暂停后续任务，当前工作继续');
    root.querySelector('[data-family-status-settings="res_run"]').click();
    await settle();
    assert.deepEqual(menuOpens, [{residentId: 'res_run', tab: 'display'}]);
    assert.equal(popover.isOpen(), false, 'the popover gives way to the member Menu');
  } finally {
    popover.destroy();
  }
  assert.equal(w.document.querySelector('.familyStatusPanel'), null);
  assert.deepEqual([...new Set(released)], ['res_run'], 'destroying an open popover releases its member');
  released.length = 0;

  const container = w.document.createElement('div');
  w.document.body.append(container);
  quotaFailure = new Error('quota offline');
  const inline = chat.mountFamilyStatus('res_facade', container);
  try {
    const root = container.querySelector('.familyStatusPanel');
    assert.ok(root, 'mounting puts the view in the container');
    assert.equal(root.getAttribute('role'), 'region');
    assert.ok(root.classList.contains('is-inline'));
    assert.equal(root.hidden, false);
    assert.equal(inline.isOpen(), true);
    assert.equal(root.getAttribute('aria-busy'), 'true', 'the view signals loading before the Family arrives');
    await settle();
    assert.equal(text(root.querySelector('.paneNote')), '额度暂不可用：quota offline');
    const before = calls.filter(call => call[0] === 'projection').length;
    inline.refresh();
    inline.refresh();
    inline.refresh();
    await settle();
    assert.equal(calls.filter(call => call[0] === 'projection').length, before + 2,
      'refreshes that arrive during a load are folded into one more load');
    inline.close();
    assert.equal(root.hidden, true, 'closing hides a mounted view');
    assert.equal(inline.isOpen(), false);
    inline.refresh();
    await settle();
    assert.equal(calls.filter(call => call[0] === 'projection').length, before + 2, 'a closed view is not refreshed');
  } finally {
    inline.destroy();
    quotaFailure = null;
  }
  assert.equal(container.childElementCount, 0);
  assert.deepEqual(released, ['res_run'], 'a mounted view releases its member once destroyed');

  family = { title: 'Empty Family', nodes: [], members: [] };
  const empty = chat.mountFamilyStatus('res_facade', container);
  try {
    await settle();
    assert.equal(text(container.querySelector('.familyStatusBody > p')), '暂无成员状态');
  } finally {
    empty.destroy();
    container.remove();
    anchor.remove();
  }
}

async function pendingMemberSettings() {
  const container = w.document.createElement('div');
  w.document.body.append(container);
  family = { title: 'Pending Family', nodes };
  const originalBind = w.PortalResidentRuntimeController.bind;
  let finishRead, started = 0;
  const pending = new Promise(resolve => { finishRead = resolve; });
  w.PortalResidentRuntimeController.bind = (id, handlers) => {
    const runtime = originalBind(id, handlers);
    const load = runtime.load;
    runtime.load = async () => { started++; await pending; return load(); };
    return runtime;
  };
  const view = w.PortalChatWorkspace.mountFamilyStatus('res_pending', container);
  try {
    await settle();
    const root = container.querySelector('.familyStatusPanel');
    assert.ok(row(root, 'res_run'), 'member identity arrives before its runtime');
    assert.equal(root.getAttribute('aria-busy'), 'true', 'a visible roster is still loading member settings');
    assert.ok(started > 1 && started <= 4, 'member settings use a bounded parallel queue');
    finishRead(); await settle();
    assert.equal(started, nodes.length);
    assert.equal(root.getAttribute('aria-busy'), 'false');
    assert.match(text(cells(root, 'res_run')[1]), /model-x/);
    assert.match(text(cells(root, 'res_run')[2]), /35%/);
    const handlers = runtimes.get('res_run').handlers;
    handlers.onState({ loading: true });
    assert.equal(root.getAttribute('aria-busy'), 'true', 'a later runtime read also marks the region busy');
    handlers.onState({ loading: false });
    assert.equal(root.getAttribute('aria-busy'), 'false');
    const project = w.PortalResidentService.projection;
    try {
      w.PortalResidentService.projection = async () => { throw new Error('family unavailable'); };
      view.refresh(); await settle();
      assert.equal(root.getAttribute('aria-busy'), 'false', 'failed read has settled');
      assert.match(text(root.querySelector('[role="alert"]')), /family unavailable/);
    } finally { w.PortalResidentService.projection = project; }
  } finally {
    finishRead(); view.destroy(); container.remove();
    w.PortalResidentRuntimeController.bind = originalBind;
  }
}

async function nestedFacadeHasNoExecutionAccount(projectionOnly = false) {
  const previousFamily = family, originalBind = w.PortalResidentRuntimeController.bind;
  family = {title: 'Outer Family', lineage_id: 'lineage_sample', nodes: [nodes.find(n => n.resident_id === 'res_idle')]};
  const container = w.document.createElement('section'); w.document.body.append(container);
  const summaries = [];
  w.PortalResidentRuntimeController.bind = (id, handlers) => {
    const runtime = originalBind(id, handlers), load = runtime.load;
    runtime.load = async () => {
      const view = await load();
      return {...view, detail: {...view.detail,
        resident: {...view.detail.resident, ...(projectionOnly ? {} : {family: {role: 'facade'}})},
        family_facade: projectionOnly ? {family_id: 'family_inner', title: 'Inner Family'} : {},
        execution_account: {account_id: 'acct_low'}},
        settings: {model: 'unused-default-model'}};
    };
    return runtime;
  };
  const view = familyStatus.createFamilyStatusView('res_facade', null, value => summaries.push(value), null, container);
  try {
    view.open(); await settle();
    const root = container.querySelector('.familyStatusPanel');
    assert.equal(text(cells(root, 'res_idle')[1]), 'Family 门面');
    assert.equal(row(root, 'res_idle').querySelector('[data-family-status-settings]'), null);
    assert.equal(text(cells(root, 'res_idle')[2]), '—');
    assert.equal(cells(root, 'res_idle')[2].title, '门面无独立模型 Session');
    assert.equal(summaries.at(-1), '运行 0 · 排队 0 · 需关注 0');
    row(root, 'res_idle').querySelector('[data-family-status-detail]').click();
    assert.ok(text(root.querySelector('.familyStatusDetails')).includes('门面无独立模型 Session'));
    assert.ok(!text(root).includes('unused-default-model'));
    assert.ok(row(root, 'res_idle').querySelector('[data-family-mix]'), 'nested facade still participates as an outer Family member');
  } finally {
    view.destroy(); container.remove(); family = previousFamily;
    w.PortalResidentRuntimeController.bind = originalBind;
  }
}

async function absentAccountIdentityDoesNotBorrowQuota() {
  const previousFamily = family, originalBind = w.PortalResidentRuntimeController.bind;
  family = {title: 'Identity check', lineage_id: 'lineage_sample', nodes: [nodes.find(n => n.resident_id === 'res_idle')]};
  try {
    for (const knownId of ['', 'not-in-summary']) {
      w.PortalResidentRuntimeController.bind = (id, handlers) => {
        const runtime = originalBind(id, handlers), load = runtime.load;
        runtime.load = async () => {
          const view = await load();
          return {...view, detail: {...view.detail, execution_account: {account_id: knownId},
            // Even a matching fallback route must not replace an explicit ID.
            ...(knownId ? {provider_session: {provider: 'claude', account_id: 'route_x'}} : {})}};
        };
        return runtime;
      };
      const container = w.document.createElement('section'); w.document.body.append(container);
      const summaries = [];
      const view = familyStatus.createFamilyStatusView('res_facade', null, value => summaries.push(value), null, container);
      try {
        view.open(); await settle();
        const root = container.querySelector('.familyStatusPanel');
        assert.equal(text(cells(root, 'res_idle')[2]), '未知');
        assert.ok(!text(cells(root, 'res_idle')[1]).includes('Lead account'));
        assert.ok(!text(cells(root, 'res_idle')[1]).includes('Routed account'));
        assert.equal(summaries.at(-1), '运行 0 · 排队 0 · 需关注 0');
      } finally { view.destroy(); container.remove(); }
    }
  } finally { family = previousFamily; w.PortalResidentRuntimeController.bind = originalBind; }
}

async function quotaPollingLifecycle() {
  let hidden = false;
  Object.defineProperty(w.document, 'hidden', {configurable: true, get: () => hidden});
  w.EventSource = class {};
  w.PortalEvents = {isConnected: () => true};
  const reads = () => calls.filter(call => call[0] === 'GetAgentStatusSummary').length;
  const pulse = async () => {
    w.dispatchEvent(new w.CustomEvent('portal:change', {detail: {
      domains: ['projection'], projection_changes: {account_quota: {current: ['usage']}},
    }}));
    await new Promise(resolve => setTimeout(resolve, 130));
  };
  const visibility = async value => { hidden = !value; w.document.dispatchEvent(new w.Event('visibilitychange')); await settle(); };
  const container = w.document.createElement('section'); w.document.body.append(container);
  const view = w.PortalChatWorkspace.mountFamilyStatus('res_facade', container);
  try {
    await settle();
    await visibility(false); const before = reads(); await pulse(); assert.equal(reads(), before, 'hidden Family status does not sample quota');
    await visibility(true); assert.equal(reads(), before + 1, 'visible Family status resumes one read');
    for (const status of [401, 403, 404]) {
      quotaFailure = Object.assign(new Error('quota denied'), {status});
      await pulse(); const denied = reads(); await pulse(); await visibility(false); await visibility(true);
      assert.equal(reads(), denied, `Family HTTP ${status} stops automatic reads`);
      quotaFailure = null; view.refresh(); await settle(); assert.equal(reads(), denied + 1, 'explicit Family refresh recovers');
    }
    view.close(); const closed = reads(); await pulse(); assert.equal(reads(), closed, 'closed Family view is quiet');
    view.destroy();
    await visibility(false); await visibility(true); assert.equal(reads(), closed, 'destroyed Family view stays quiet');
  } finally { quotaFailure = null; view.destroy(); container.remove(); }
}

const watchdog = setTimeout(() => { console.error('Family status test did not complete'); process.exit(1); }, 15000);
(async () => {
  try {
    if (w.document.readyState === 'loading') await new Promise(resolve => w.document.addEventListener('DOMContentLoaded', resolve, { once: true }));
    await membersQuotaAndSummary();
    await openedAndMounted();
    await pendingMemberSettings();
    await nestedFacadeHasNoExecutionAccount();
    await nestedFacadeHasNoExecutionAccount(true);
    await absentAccountIdentityDoesNotBorrowQuota();
    await quotaPollingLifecycle();
    console.log('PASS: Family status, quota, intake, details and lifecycle');
  } finally {
    observers.forEach(observer => observer.disconnect());
    await settle();
    w.close();
    clearTimeout(watchdog);
  }
})().catch(error => {
  console.error(error);
  process.exitCode = 1;
});
