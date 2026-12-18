'use strict';
const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");


const assert = require('node:assert/strict');
const path = require('node:path');
const { JSDOM } = require('jsdom');
const { chatWorkspaceScripts } = require('./chat_workspace_modules.cjs');
const { portalWorkbenchScripts } = require('./portal_workbench_scripts.cjs');
const ROOT = path.resolve(__dirname, '../../..');
const FACADE = 'resident_111111111111';
const MEMBER = 'resident_222222222222';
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
  let mergeError = null, holdMerge = null;
  const mailbox = {can_organize:true, pending:[]};
  const committed = result => ({response:{ok:true, status:200}, payload:{status:'committed', result}});
  const rejected = error => ({response:{ok:false, status:503}, payload:{status:'failed', error}});
  w.CSS = { escape: value => String(value).replace(/[^a-zA-Z0-9_-]/g, c => `\\${c}`) };
  w.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
  w.matchMedia = media => Object.assign(new w.EventTarget(), { media, matches: false });
  w.PortalIdentity = { username: () => 'fixture-user' };
  w.PortalAPI = { get: async url => {
    assert.match(url, /session-restart/, 'only session restart configuration is requested');
    return { config: {}, restart: null };
  } };
  const template = (strings, ...values) => strings.reduce((s, v, i) => s + v + (values[i] ?? ''), '');
  w.PortalI18n = { t: x => x, text: template, html: template, markup: x => x, message: x => x, locale: () => 'zh-CN' };
  w.eval(require('node:child_process').execFileSync('python3', ['-c',
    'from management_portal.resources.portal import portal_route_script; print(portal_route_script().decode())'],
  { cwd: ROOT, encoding: 'utf8' }));
  // Exercise the real retry policy as well as the UI, protocol and service.
  w.PortalAPI.requestResult = async (url, {body}) => {
    assert.equal(url, '/api/instructions/execute');
    const {instruction, arguments:args} = JSON.parse(JSON.stringify(body));
    calls.push({instruction, args});
    if (instruction === 'ListResidentInputHistory') return committed({entries:[]});
    if (instruction === 'GetMailbox') return committed(structuredClone(mailbox));
    if (instruction === 'MergeMailboxItems') {
      if (holdMerge) await holdMerge;
      if (mergeError) return rejected(mergeError);
      const waiting = mailbox.pending.filter(item => item.kind !== 'info');
      if (!args.message_ids.every(id => waiting.some(item => item.message_id === id))) {
        return rejected({code:'instruction.conflict', message:'item already started'});
      }
      const selected = args.all_waiting ? waiting : waiting.filter(item => args.message_ids.includes(item.message_id));
      if (selected.length < 2) return rejected({code:'instruction.conflict', message:'too few waiting'});
      const group = {message_id:'msg_merged', kind:'group', members:selected.flatMap(item => item.members || [item])};
      mailbox.pending = [group, ...mailbox.pending.filter(item => !selected.includes(item))];
      return committed({group_message_id:group.message_id, member_message_ids:group.members.map(item => item.message_id),
        items:structuredClone(mailbox.pending), revision:'after'});
    }
    throw new Error(`Unexpected instruction: ${instruction}`);
  };
  for (const name of ['portal_state.js', 'portal_page_state.js', 'portal_ui_primitives.js', 'portal_ui.js',
    'portal_overlay.js', 'portal_resource_chips.js', 'portal_image_editor.js', 'portal_editor_open_service.js',
    'portal_command_registry.js', 'portal_workbench_context.js', ...portalWorkbenchScripts(),
    'portal_instruction_client.js', 'portal_resident_service.mjs', 'resident_protocol.js', 'hatg_mailbox_panel.js',
    ...chatWorkspaceScripts()]) {
    w.eval(fixtureScript(fixtureStaticPath(name)));
  }
  w.PortalUI.toast = (text, kind) => notices.push({ text, kind });
  const panel = w.PortalChatWorkspace.panelPackage.create({ root: w.document.getElementById('chat'),
    id: 'familyQueueFixture', autoLoad: false, target: { resident_id: FACADE }, onError: error => errors.push(error.message) });
  let refreshes = 0;
  panel.protocol = { snapshot: () => ({}), load: async () => { refreshes++; }, destroy() {} };
  const items = [
    {message_id:'msg_a', kind:'request', message:'first'},
    {message_id:'msg_info', kind:'info'},
    {message_id:'msg_group', kind:'group', held:true, members:[{message_id:'child_a'}, {message_id:'child_b'}]},
    {message_id:'msg_b', kind:'request'},
  ];
  function render(queueItems=items, residentId=panel.target().resident_id) {
    const composer = {queue:{resident_id:residentId,items:queueItems,active_turn_input_supported:true}};
    panel.detail = {chat_workspace:{composer}};
    panel.workspace.applyContract({schema:'portal.chat_workspace.v3',target:{kind:'resident',id:panel.target().resident_id},header:{title:'Merge fixture'},messages:[],composer});
    panel.syncActions();
  }
  const button = () => panel.workspace.root.querySelector('[data-workspace-queue-merge-all]');
  const merges = () => calls.filter(c => c.instruction === 'MergeMailboxItems');
  const click = async () => { button().click(); await tick(); };
  try {
    const waitingMessage = {message_id:'msg_inject',role:'user',author_id:'fixture-user',content_parts:[{type:'text',text:'sent correction'}]};
    const receivingSnapshot = {messages:[waitingMessage], queue:{resident_id:FACADE,items:[],receiving:[{message_id:'msg_inject'}]}, input_states:[{message_id:'msg_inject',state:'queued'}]};
    const pending = w.PortalChatWorkspace.projectResidentConversation({chat_workspace:{composer:{}}},receivingSnapshot);
    panel.detail = pending;
    panel.workspace.applyContract({schema:'portal.chat_workspace.v3',target:{kind:'resident',id:FACADE},header:{title:'Receive fixture'},messages:pending.messages,composer:pending.chat_workspace.composer});
    assert.equal(panel.workspace.root.querySelectorAll('.workspaceQueueItem').length,0,'accepted injection is absent from queue');
    assert.match(panel.workspace.root.textContent,/正在注入，等待接收/,'waiting receipt is displayed inside sent message');
    assert.equal(pending.messages[0].input_delivery,'pending');
    receivingSnapshot.queue.receiving=[];
    receivingSnapshot.queue.items=[{message_id:'msg_inject', injection_failed:true}];
    const returned = w.PortalChatWorkspace.projectResidentConversation({},receivingSnapshot);
    assert.equal(returned.messages[0].input_delivery,'queued');
    assert.equal(returned.messages[0].injection_failed,true);
    receivingSnapshot.queue.items=[];
    receivingSnapshot.input_states=[{message_id:'msg_inject',state:'completed',work:{delivery:'delivered'}}];
    const received = w.PortalChatWorkspace.projectResidentConversation({},receivingSnapshot);
    assert.equal(received.messages[0].input_delivery,'delivered','provider receipt replaces pending');
    assert.equal(received.messages[0].injection_failed,undefined);
    assert.equal(waitingMessage.input_delivery,undefined,'projection never mutates stored message');
    render();
    assert.ok(button(), 'Resident Chat queued header exposes Merge all');
    assert.equal(button().textContent, '合并所有');
    const hidden = Array.from({length:60}, (_,i) => ({message_id:'msg_extra_'+i, kind:'request'}));
    mailbox.pending = [...items, ...hidden];
    let releaseMerge;
    holdMerge = new Promise(resolve => releaseMerge = resolve);
    button().click();
    button().click();
    assert.equal(button().disabled,true,'locked until merge and refresh finish');
    assert.deepEqual(merges().map(call => call.args), [{
      resident_id:FACADE, message_ids:['msg_a','msg_group','msg_b'], all_waiting:true,
    }], 'one immediate submission guards every visible request and whole group, excluding info');
    assert.equal(refreshes,0,'no optimistic queue replacement');
    assert.equal(panel.workspace.root.querySelectorAll('.workspaceQueueItem').length,items.length);
    mailbox.pending.push({message_id:'late_arrival', kind:'request'});
    const load = panel.protocol.load;
    let finishRefresh;
    panel.protocol.load = async options => {
      await load(options);
      assert.equal(options.force,true);
      await new Promise(resolve => finishRefresh = resolve);
      render(mailbox.pending);
    };
    releaseMerge(); holdMerge=null; await tick();
    assert.equal(refreshes,1,'refresh only after confirmed merge');
    button().click();
    assert.equal(merges().length,1,'second click during refresh is ignored');
    finishRefresh(); await tick();
    panel.protocol.load = load;
    assert.equal(button(),null);
    assert.equal(notices.at(-1).kind,'success');
    const refreshed = panel.workspace.state.composer.queue.items;
    assert.deepEqual(Array.from(refreshed, item => item.message_id), ['msg_merged','msg_info']);
    assert.deepEqual(Array.from(refreshed[0].members, item => item.message_id),
      ['msg_a','child_a','child_b','msg_b',...hidden.map(item => item.message_id),'late_arrival'],
      'refresh accepts server membership beyond the preview and arrivals during submission');

    render();
    mailbox.pending = [...items.slice(1), ...hidden];
    await click();
    assert.match(errors.at(-1),/item already started/,'stale preview rejected even with other waiting items');
    assert.equal(refreshes,1);
    assert.equal(button().disabled,false);
    assert.equal(panel.workspace.root.querySelectorAll('.workspaceQueueItem').length,items.length);
    mailbox.pending = [...items];
    const busy = {code:'instruction.owner_unavailable', details:{reason:'database.busy'}, retryable:true,
      commit_state:'not_committed', message:'owner unavailable'};
    for (const [failure, expected] of [
      [{code:'instruction.forbidden', message:'没有权限'}, /没有权限/],
      [{code:'instruction.conflict', message:'too few waiting'}, /too few waiting/],
      [busy, /数据库繁忙.*未提交.*重试/],
      [{...busy, commit_state:'unknown'}, /^owner unavailable$/],
      [{...busy, details:{reason:'lineage.busy'}}, /^owner unavailable$/],
    ]) {
      const before = merges().length, errorCount = errors.length;
      mergeError = failure;
      await click();
      assert.equal(errors.length,errorCount+1,'one failure without automatic re-dispatch');
      assert.match(errors.at(-1),expected);
      assert.equal(merges().length,before+1);
      assert.equal(button().disabled,false);
      assert.equal(refreshes,1);
    }
    mergeError = null;
    const previousErrors = errors.length, previousMerges = merges().length;
    panel.protocol.load = async () => { throw new Error('database.busy'); };
    await click();
    assert.equal(merges().length,previousMerges+1);
    assert.equal(errors.length,previousErrors,'refresh cannot turn a committed merge into an action failure');
    assert.equal(notices.at(-2).kind,'success');
    assert.equal(notices.at(-1).kind,'warning');
    assert.match(notices.at(-1).text,/刷新.*database.busy/);
    assert.equal(button().disabled,false);
    panel.protocol.load = load;

    render([items[1],items[2]]);
    assert.equal(button(),null,'info and one group are not two candidates');
    render([]);
    assert.equal(button(),null,'empty queue has no toolbar');
    render(items,MEMBER);
    await click();
    assert.equal(merges().length,previousMerges+1,'never send another Resident’s preview');
    for (const failure of [null, busy]) {
      render();
      mailbox.pending = [...items];
      mergeError = failure;
      holdMerge = new Promise(resolve => releaseMerge = resolve);
      const before = [refreshes,notices.length,errors.length], count = merges().length;
      button().click();
      assert.equal(merges().length,count+1);
      assert.equal(merges().at(-1).args.resident_id,FACADE);
      panel.targetRevision++;
      panel.workspace.setTarget({resident_id:MEMBER});
      if (failure) panel.workspace.setTarget({resident_id:FACADE});
      releaseMerge(); holdMerge=null; await tick();
      assert.deepEqual([refreshes,notices.length,errors.length],before,'stale replies ignored even after switching back');
      panel.workspace.setTarget({resident_id:FACADE});
    }
    assert.equal(calls.some(call => call.instruction === 'GetMailbox'),false,'Chat never pre-reads the Mailbox');

    mergeError = null;
    mailbox.pending = [...items];
    const container = w.document.body.appendChild(w.document.createElement('aside'));
    const tab = w.PortalMailboxPanel.mount({container,residentId:FACADE});
    try {
      await tick();
      for (const id of ['msg_a','msg_b']) container.querySelector(`[data-mailbox-item="${id}"] [data-mailbox-select]`).click();
      const count = merges().length;
      container.querySelector('[data-mailbox-action="merge"]').click();
      await tick();
      assert.equal(merges().length,count+1);
      assert.deepEqual(merges().at(-1).args,{resident_id:FACADE,message_ids:['msg_a','msg_b']},
        'ordinary Mailbox merges only selected IDs and omits all_waiting');
    } finally { tab.destroy(); }
    const other=w.PortalChatWorkspace.createWorkspace({root:w.document.body.appendChild(w.document.createElement('div')),id:'plainChat',refs:false});
    other.applyContract({schema:'portal.chat_workspace.v3',target:{kind:'chatroom',id:'chatroom_fixture'},header:{title:'Other'},messages:[],composer:{queue:{items}}});assert.equal(other.root.querySelector('[data-workspace-queue-merge-all]'),null,'non-Resident host has no merge capability');other.destroy();
    console.log(JSON.stringify({status:'passed',scope:'real Chat DOM/Panel/Service/Protocol; transport only fixture',mergeCalls:merges().length,refreshes}));
  } finally { await tick(); panel.destroy(); for(const observer of observers) observer.disconnect(); await tick(); w.close(); }
}
main().catch(error=>{console.error(error);process.exitCode=1;});
