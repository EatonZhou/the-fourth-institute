'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { mount } = require('./message_state_family.cjs');
const { staticImports } = require('./chat_workspace_bundle.cjs');
const { fixtureScript } = require('../../support/native_fixture_modules.cjs');
const drain = () => new Promise(resolve => setImmediate(resolve));
const plain = value => JSON.parse(JSON.stringify(value));

// Actual forward dialog, native DOM events, PortalResidentService serialization,
// and production CSS. Only the external instruction responses/latency are inputs.
async function check(routeScript, options = {}) {
  const app = mount(routeScript, [], options);
  const { window } = app;
  staticImports(window);
  const calls = [];
  let mode = 'rooms', finishForward, finishResidentLoad, residentOnlyBody;
  window.PortalIdentity = { username: () => 'CASE-A', load: async () => ({ username: 'CASE-A' }), userId: async () => 'CASE-A' };
  window.PortalInstructionClient = { execute: async (name, args, controls) => {
    if (name === 'ListResidentForwardTargets') return {scopes:[]};
    if (name === 'ListResidentInputHistory') return {entries:[]};
    if (name === 'ListChatrooms') {
      assert.deepEqual(plain(args), { user_id: 'CASE-A' });
      if (mode === 'error') throw new Error('聊天室暂不可用');
      return { chatrooms: mode === 'empty' ? [] : [
        { chatroom_id: 'chatroom_111111111111', title: '讨论组', permissions: { can_post: true } },
        { chatroom_id: 'chatroom_222222222222', title: '另一组', permissions: { can_post: true } },
        { chatroom_id: 'chatroom_333333333333', title: '不可发送', permissions: { can_post: false } },
      ] };
    }
    assert.equal(name, args.target_chatroom_id ? 'ForwardMessagesToChatroom' : 'ForwardMessagesToResident');
    calls.push(plain({ name, args, controls }));
    return new Promise(resolve => { finishForward = () => resolve({ message_id: 'forwarded' }); });
  } };
  const serviceFile = 'portal_resident_service.mjs';
  const serviceSource = fixtureScript(path.resolve(__dirname, '../../../management_portal/static', serviceFile));
  window.eval((options.transform ? options.transform(serviceFile, serviceSource) : serviceSource) + `\n//# sourceURL=${serviceFile}`);
  const items = [
    { resident_id: 'resident_111111111111', message_id: 'one', content: '第一条' },
    { resident_id: 'resident_222222222222', message_id: 'two', content: '第二条' },
  ];
  const open = (slow = false) => window.PortalChatWorkspace.openResidentForwardDialog(items, {
    loadTargets: () => slow ? new Promise(resolve => { finishResidentLoad = resolve; }) : Promise.resolve({ scopes: [] }),
    loadChatrooms: () => window.PortalResidentService.forwardChatrooms(),
    submit: body => window.PortalResidentService.forward(body),
  });
  const change = (node, value) => {
    node.value = value;
    node.dispatchEvent(new window.Event('change', { bubbles: true }));
  };
  try {
    const opening = open(true);
    await drain();
    const overlay = window.document.querySelector('.residentForwardOverlay');
    const dialog = overlay.querySelector('[role="dialog"]');
    const get = selector => {
      const nodes = dialog.querySelectorAll(selector);
      assert.equal(nodes.length, 1, `one ${selector}`);
      return nodes[0];
    };
    const destination = get('[data-forward-destination]');
    const rooms = get('[data-forward-chatroom]');
    const submit = get('[data-resident-forward-submit]');
    change(destination, 'chatroom');
    await drain();
    assert.deepEqual([...rooms.options].map(option => option.textContent), ['讨论组', '另一组']);
    change(rooms, 'chatroom_222222222222');
    get('[data-resident-forward-message]').value = '供大家讨论';
    submit.click();
    finishResidentLoad({ scopes: [] });
    await opening;
    assert.equal(submit.textContent, '发送中…');
    assert.equal(submit.disabled, true, 'slow Resident result must not re-enable an active Chatroom send');
    assert.equal(typeof finishForward, 'function');
    finishForward();
    await drain();
    app.display(overlay, 'none');
    assert.equal(calls.length, 1);
    assert.deepEqual(calls[0].args, { target_chatroom_id: 'chatroom_222222222222', note: '供大家讨论', messages: [
      { resident_id: 'resident_111111111111', message_id: 'one' },
      { resident_id: 'resident_222222222222', message_id: 'two' },
    ] });
    assert.ok(calls[0].controls.idempotencyKey);

    mode = 'empty';
    const reopening = open();
    finishResidentLoad({ scopes: [] });
    await reopening;
    change(destination, 'chatroom');
    await drain();
    assert.equal(rooms.disabled, true);
    assert.match(rooms.textContent, /暂无可发送的聊天室/);
    assert.equal(submit.disabled, true);
    change(destination, 'resident');
    mode = 'error';
    change(destination, 'chatroom');
    await drain();
    assert.equal(get('[data-forward-chatroom-hint]').textContent, '聊天室暂不可用');
    assert.equal(submit.disabled, true);
    get('[data-resident-forward-cancel]').click();

    await window.PortalChatWorkspace.openResidentForwardDialog(items, {
      selectTargetOnly: true,
      loadTargets: async query => query.residentId
        ? { target: { resident_id: query.residentId, title: '助手', lineage_id: 'lineage_111111111111' } } : { scopes: [] },
      submit: async body => { residentOnlyBody = body; },
    });
    app.display(destination.closest('.residentForwardField'), 'none');
    app.display(get('[data-resident-forward-message]').closest('.residentForwardField'), 'none');
    get('[data-resident-forward-direct-id]').value = 'resident_111111111111';
    get('[data-resident-forward-direct-locate]').click();
    await drain();
    submit.click();
    await drain();
    assert.equal(residentOnlyBody.target_resident_id, 'resident_111111111111');
    assert.equal(residentOnlyBody.target_chatroom_id, undefined);

    // A slow lookup must not replace a newer destination in the same dialog.
    let releaseLineage, releaseDirect, releaseSend, rejectScope;
    const scope = get('[data-resident-forward-scope]');
    const lineage = get('[data-resident-forward-lineage]');
    const target = get('[data-resident-forward-target]');
    const direct = get('[data-resident-forward-direct-id]');
    const locate = get('[data-resident-forward-direct-locate]');
    const sent = [];
    const reopen = () => window.PortalChatWorkspace.openResidentForwardDialog(items, {
      loadTargets: async query => {
        if (query.residentId) return new Promise(resolve => { releaseDirect = resolve; });
        if (query.scopeId === 'outdated') return new Promise((_, reject) => { rejectScope = reject; });
        if (query.scopeId) return {lineages:[{id:'first'}, {id:'slow'}, {id:'latest'}]};
        if (query.lineageId === 'slow') return new Promise(resolve => { releaseLineage = resolve; });
        if (query.lineageId) return {targets:[{resident_id:query.lineageId + '_resident'}]};
        return {scopes:[{id:'scope'}, {id:'outdated'}]};
      },
      submit: body => {
        sent.push([body.target_lineage_id, body.target_resident_id]);
        return new Promise(resolve => { releaseSend = resolve; });
      },
    });
    await reopen();
    change(scope, 'outdated');
    change(scope, 'scope');
    await drain();
    rejectScope(new Error('outdated scope'));
    await drain();
    assert.equal(target.value, 'first_resident', 'stale scope failure cannot clear the latest contacts');
    change(lineage, 'slow');
    change(lineage, 'latest');
    await drain();
    releaseLineage({targets:[{resident_id:'slow_resident'}]});
    await drain();
    const selected = target.value;
    direct.value = 'resident_111111111111';
    locate.click();
    direct.value = 'resident_222222222222';
    direct.dispatchEvent(new window.Event('input', {bubbles:true}));
    releaseDirect({target:{resident_id:'resident_111111111111', lineage_id:'first'}});
    await drain();
    submit.click();
    get('[data-resident-forward-cancel]').click();
    await reopen();
    const note = get('[data-resident-forward-message]');
    note.value = 'new draft';
    releaseSend({});
    await drain();
    assert.deepEqual({selected, sent, busy:submit.hasAttribute('aria-busy'), closed:overlay.hidden},
      {selected:'latest_resident', sent:[['latest','latest_resident']], busy:false, closed:false});
    app.display(overlay, 'shown');
    assert.equal(note.value, 'new draft');
    get('[data-resident-forward-cancel]').click();

    // Closing during submission lets the user select messages in another chat.
    const panel = window.PortalChatWorkspace.panelPackage.create({
      root:window.document.body.appendChild(window.document.createElement('div')),
      id:'forwardSource', autoLoad:false, target:{resident_id:items[0].resident_id},
    });
    try {
      mode = 'rooms';
      const selectMessage = item => {
        panel.workspace.setMessages([{...item, id:item.message_id, role:'user'}]);
        panel.workspace.toggleForwardSelection(item.message_id, true);
        return panel.workspace.selectedForwardMessages();
      };
      await panel.workspace.options.onForward(selectMessage(items[0]));
      change(destination, 'chatroom');
      await drain();
      submit.click();
      await drain();
      assert.equal(calls.length, 2);
      get('[data-resident-forward-cancel]').click();
      await panel.setResident(items[1].resident_id, {load:false});
      assert.equal(selectMessage(items[1]).length, 1);
      finishForward();
      await drain();
      assert.deepEqual(calls.at(-1).args.messages, [{resident_id:items[0].resident_id,message_id:'one'}]);
      assert.equal(panel.workspace.selectedForwardMessages().length, 1, 'late success must preserve the new selection');
    } finally { panel.destroy(); }
  } finally { await app.close(); }
}

module.exports = { check };
if (require.main === module) {
  check(fs.readFileSync(0, 'utf8')).then(() => process.stdout.write('PASS forward-chatroom\n'));
}
