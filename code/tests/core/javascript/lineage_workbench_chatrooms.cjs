'use strict';
// The Chatrooms side view on the real lineage page: the list orders pinned
// Chatrooms first and the rest by latest activity, and pinning from a card's
// menu saves the pin and reorders the list.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { startWorkbenchPage } = require('./lineage_workbench_modules.cjs');

const NAMESPACE = 'lineage-workbench.chatrooms';
const room = (digit, extra = {}) => ({
  chatroom_id: `chatroom_${digit.repeat(12)}`, title: `Room ${digit}`, members: ['fixture', 'alice'],
  permissions: {}, ...extra,
});
const said = (preview, at) => ({ last_message: { preview, author_id: 'alice', created_at: at } });
const ROOMS = [room('1', said('hi', '2026-10-20T00:00:00Z')), room('2'), room('3', said('later', '2026-10-21T00:00:00Z'))];

test('Chatroom list and message links reopen a live Chat after closing the active extra tab', async t => {
  const target = ROOMS[0];
  const message = { message_id: 'msg_fixture', ordinal: 1, author_id: 'alice', role: 'user',
    content_parts: [{ type: 'text', text: 'Chatroom message remains accessible' }] };
  const page = await startWorkbenchPage({
    answers: {
      '/api/me': { username: 'fixture' }, '/api/users': [],
    },
    instructions: {
      ListChatrooms: () => ({ chatrooms: ROOMS }),
      GetChatroom: () => ({ chatroom: target }),
      ListChatroomMessages: () => ({ messages: [message] }),
    },
  });
  t.after(page.close);
  page.window.performance.getEntriesByType = () => [];
  await page.until(() => page.parts.PortalLineageWorkbenchChatrooms?.dependencies.currentAgentChatPanel());
  const { dependencies, exports: rooms } = page.parts.PortalLineageWorkbenchChatrooms;
  const workbench = dependencies.currentLineageWorkbench();
  const closeExtraChat = async () => {
    await workbench.openResource({ type: 'chat', mode: 'new-tab', resource: { kind: 'chat', title: 'Extra Chat' } });
    const extra = dependencies.currentAgentChatPanel();
    assert.notEqual(extra.instanceId(), 'chat');
    // Move the room onto the soon-to-be-closed tab, exercising its cached host too.
    await rooms.selectChatroom(target.chatroom_id);
    await workbench.closePanel(extra.instanceId());
    assert.equal(workbench.getPanel(extra.instanceId()), null);
  };
  await closeExtraChat();
  await rooms.loadChatrooms();
  page.document.querySelector(`[data-chatroom-select="${target.chatroom_id}"]`).click();
  await page.until(() => page.document.querySelector('.lineageChatroomHost .messageList [data-message-key="msg_fixture"]'));
  assert.equal(workbench.getPanel(dependencies.currentAgentChatPanel().instanceId()), dependencies.currentAgentChatPanel());
  assert.match(page.document.querySelector('.lineageChatroomHost').textContent, /Chatroom message remains accessible/);
  assert.equal(workbench.getPanelsByType('chat').length, 1, 'reuse the surviving Chat');
  await closeExtraChat();
  const detail = { entry: { surface: 'lineage', url: `/lineage?chatroom=${target.chatroom_id}&message=msg_fixture` } };
  page.window.dispatchEvent(new page.window.CustomEvent('portal:agent-conversation-open', { detail }));
  await page.until(() => page.document.querySelector('.lineageChatroomHost .messageQuoteTarget'));
  assert.equal(detail.handled, true);
  assert.equal(page.document.querySelector('.messageQuoteTarget').dataset.messageKey, 'msg_fixture');
  assert.equal(new URL(page.window.location.href).searchParams.get('message'), 'msg_fixture');
  assert.deepEqual(page.errors, []);
});

test('Chatroom cold links and in-page Mailbox navigation preserve the exact message target', async t => {
  const calls = [];
  const id = ROOMS[0].chatroom_id;
  const page = await startWorkbenchPage({
    chatroomModule: {mount: () => ({
      setChatroom: async (id, options) => { calls.push({ id, ...options }); return ROOMS.find(r => r.chatroom_id === id); },
      destroy() {},
    })},
    url: `https://portal.fixture.invalid/lineage?chatroom=${id}&message=msg_new`,
    answers: {
      '/api/me': { username: 'fixture' },
      '/api/users': [],
    },
    instructions: { ListChatrooms: () => ({ chatrooms: ROOMS }) },
  });
  t.after(page.close);
  page.window.performance.getEntriesByType = () => [];
  await page.until(() => calls.length > 0);
  assert.deepEqual(calls[0], { id, messageId: 'msg_new' });
  const detail = { entry: { surface: 'lineage', url: `/lineage?chatroom=${id}&message=msg_next` } };
  page.window.dispatchEvent(new page.window.CustomEvent('portal:agent-conversation-open', { detail }));
  await page.until(() => calls.length === 2);
  assert.equal(detail.handled, true);
  assert.deepEqual(calls[1], { id, messageId: 'msg_next' });
  assert.equal(new URL(page.window.location.href).searchParams.get('message'), 'msg_next');
  await page.parts.PortalLineageWorkbenchChatrooms.exports.selectChatroom(id);
  assert.deepEqual(calls[2], { id, messageId: '' });
  assert.equal(new URL(page.window.location.href).searchParams.has('message'), false, 'room-only navigation clears a stale message target');
});

test('image and file messages have quote actions, attachment excerpts and original-message links', async t => {
  const page = await startWorkbenchPage({ answers: { '/api/me': { username: 'fixture' } } });
  t.after(page.close);
  page.window.performance.getEntriesByType = () => [];
  await page.until(() => page.parts.PortalLineageWorkbenchEditors);
  await page.parts.PortalLineageWorkbenchEditors.dependencies.waitForInitialLineageReady();
  const root = page.document.createElement('div');
  page.document.body.append(root);
  const view = (await page.importFeatureModule('/static/portal_chatroom_view.js')).namespace.mount({ root, me: 'fixture' });
  t.after(() => view.destroy());
  view.room = room('1', { permissions: { can_post: true } });
  view.chatroomId = view.room.chatroom_id;
  const workspace = page.window.PortalChatWorkspace;
  for (const [index, kind, text, name] of [[1, 'image', '', '图.png'], [2, 'file', '', '方案.pdf'],
    [3, 'image', '看图', '<img onerror=alert(1)>.png'], [4, 'file', '😀'.repeat(1001), 'plan.pdf']]) {
    const source = { message_id: `msg_media_${index}`, ordinal: index, author_id: 'alice', role: 'user',
      content_parts: [{ type: 'text', text }, { type: kind, upload_id: 'upload_aa', name }] };
    view.mergeMessages([source]); view.apply();
    assert.ok(root.querySelector(`[data-portal-message-key="${source.message_id}"] [data-portal-message-action="quote"]`), 'the rendered media message offers quoting');
    await view.messageAction('quote', source);
    const excerpt = view.controller.quote().text;
    const label = `[${kind === 'image' ? '图片' : '文件'}] ${name}`;
    assert.ok(excerpt.endsWith(label));
    assert.ok(Array.from(excerpt).length <= 1000);
    if (text) assert.ok(excerpt.startsWith(Array.from(text).slice(0, 5).join('')));
    assert.equal(root.querySelector('.composerQuoteText').textContent, excerpt);
    assert.equal(root.querySelector('.composerQuoteText img'), null, 'attachment names are plain text');
    assert.equal(view.controller.draftText(), '@alice ', 'quoting still mentions the author once');
    const reply = { message_id: `msg_reply_${index}`, ordinal: 10 + index, author_id: 'fixture', role: 'user',
      content_parts: [{ type: 'text', text: '收到' }], quote: view.controller.quote() };
    view.mergeMessages([reply]); view.apply();
    const jump = root.querySelector(`[data-message-quote="${source.message_id}"]`);
    assert.ok(jump);
    jump.click();
    // The source is already rendered; clicking marks its row synchronously.
    // An earlier quote may still have its own transient highlight.
    assert.ok(root.querySelector(`[data-message-key="${source.message_id}"].messageQuoteTarget`),
      'clicking the quote highlights its exact original message');
    assert.ok(!view.messageMenuHtml({ ...source, retracted_at: 'now' }).includes('action="quote"'));
    assert.ok(!view.messageMenuHtml({ ...source, pending: true }).includes('action="quote"'));
  }
  assert.equal(workspace.messageQuotable({ message_id: 'msg_tool', content_parts: [{ type: 'tool_call' }] }), false);
  assert.deepEqual(page.errors, []);
});

test('quoting authors adds named mentions to the real composer without duplicate or self pings', async t => {
  const page = await startWorkbenchPage({ answers: { '/api/me': { username: 'fixture' } } });
  const root = page.document.createElement('div');
  page.document.body.append(root);
  const resident = 'resident_0123456789ab';
  const view = (await page.importFeatureModule('/static/portal_chatroom_view.js')).namespace.mount({ root, me: 'fixture',
    authorName: id => ({ alice: 'Alice Example', [resident]: 'Assistant' }[id] || id) });
  t.after(async () => { view.destroy(); await page.close(); });
  view.room = room('1', { permissions: { can_post: true } });
  view.chatroomId = view.room.chatroom_id;
  view.apply();
  const composer = view.controller;
  const quote = author => view.messageAction('quote', { message_id: 'msg_original', author_id: author,
    role: author === resident ? 'agent' : 'user', content_parts: [{ type: 'text', text: '方案' }] });
  for (const [draft, expected] of [
    ['我的回复', '@alice 我的回复'],
    ['@ALICE 我的回复', '@ALICE 我的回复'],
    ['@alice2', '@alice @alice2'],
    ['contact@alice.com', '@alice contact@alice.com'],
    ['`@alice`', '@alice `@alice`'],
    ['> @alice', '@alice > @alice'],
    ['[@alice](https://example.test)', '@alice [@alice](https://example.test)'],
  ]) {
    composer.setDraftText(draft);
    await quote('alice');
    assert.equal(composer.draftText(), expected);
  }
  composer.setDraftText('我的回复');
  await quote('alice');
  assert.equal(root.querySelector('.composerRichInput [data-mention-value]')?.textContent, '@Alice Example');
  await quote('alice');
  assert.equal(composer.draftText(), '@alice 我的回复', 'quoting again does not duplicate a named chip');
  for (const author of ['FIXTURE', 'former-member', 'portal']) {
    composer.setDraftText('保留草稿');
    await quote(author);
    assert.equal(composer.draftText(), '保留草稿');
  }
  composer.setDraftText('继续');
  await quote(resident);
  await quote(resident);
  assert.equal(composer.draftText(), `@${resident} 继续`, 'Resident quote behavior remains, with named-chip deduplication');
});

test('Chatrooms list pinned rooms first and pin from the card menu', async t => {
  const pins = new Map([[ROOMS[1].chatroom_id, '2026-10-01T00:00:00Z']]);
  const page = await startWorkbenchPage({
    answers: {
      '/api/me': { username: 'fixture' },
    },
    instructions: {
      ListUIAssociations: ({ namespace }) => ({ items: namespace !== NAMESPACE ? []
        : [...pins].map(([key, pinnedAt]) => ({ key, value: { chatroom_id: key, pinned_at: pinnedAt } })) }),
      PutUIAssociation: body => {
        assert.equal(body.namespace, NAMESPACE);
        assert.equal(body.value.chatroom_id, body.key);
        pins.set(body.key, body.value.pinned_at);
        return { ok: true };
      },
      ListChatrooms: () => ({ chatrooms: ROOMS }),
      ListUsers: () => ({ users: [{ username: 'alice', display_name: 'Alice' }] }),
    },
  });
  t.after(page.close);
  const cards = () => [...page.document.querySelectorAll('#chatroomList .chatroomCardWrap')];
  const titles = () => cards().map(card => card.querySelector('.agentTitle').textContent);
  await page.until(() => page.document.querySelector('[data-activity-view="chatrooms"]'));
  page.document.querySelector('[data-activity-view="chatrooms"]').click();
  await page.until(() => cards().length === 3);
  assert.deepEqual(titles(), ['Room 2', 'Room 3', 'Room 1'], 'pinned first, then the latest activity');
  assert.match(cards()[1].textContent, /Alice：later/, 'a card shows who said the latest message');
  assert.match(cards()[0].textContent, /2 (位成员|members)/, 'a quiet room shows its members, in the page language');
  assert.equal(page.document.querySelectorAll('#chatroomList .portalNavSectionBody').length, 1, 'one list, no pinned section');
  assert.equal(page.document.querySelector('#chatroomList .portalNavSectionHead'), null, 'the list has no section names');
  assert.deepEqual(cards().map(card => !!card.querySelector('.chatroomCard.pinned .chatroomPinnedMark')), [true, false, false],
    'like the Mailbox, a pinned room carries a pin mark');
  assert.ok(cards()[0].querySelector('.chatroomCard.portalNavRow'), 'a room is a shared navigation row');
  assert.ok(cards()[1].querySelector('.chatroomAvatars [data-avatar-kind="user"][data-avatar-id="alice"]'),
    'a room shows its other members, not the viewer');

  const search = page.document.getElementById('chatroomSearchInput');
  search.value = 'alice';
  search.dispatchEvent(new page.window.Event('input'));
  assert.equal(cards().length, 3, 'the search matches members');
  search.value = 'later';
  search.dispatchEvent(new page.window.Event('input'));
  assert.deepEqual(titles(), ['Room 3'], 'the search matches the latest message');
  search.value = 'nothing-like-this';
  search.dispatchEvent(new page.window.Event('input'));
  assert.equal(cards().length, 0);
  assert.match(page.document.getElementById('chatroomList').textContent, /nothing-like-this/);
  search.value = '';
  search.dispatchEvent(new page.window.Event('input'));
  await page.until(() => cards().length === 3);

  cards()[1].querySelector('[data-chatroom-menu]').click();
  const pin = page.document.querySelector(`.chatroomCardMenu [data-chatroom-action="pin"][data-chatroom-id="${ROOMS[2].chatroom_id}"]`);
  assert.ok(pin, 'the menu offers to pin an unpinned room');
  pin.click();
  await page.until(() => titles()[0] === 'Room 3');
  assert.ok(pins.has(ROOMS[2].chatroom_id), 'the pin is saved as a UI association');
  assert.deepEqual(titles(), ['Room 3', 'Room 2', 'Room 1'], 'pinned rooms order by activity among themselves');
  assert.deepEqual(page.errors, []);
});

test('the member picker reaches all matches and keeps earlier choices across pages and searches', async t => {
  let interrupt = false, retries = 0;
  const users = Array.from({length: 405}, (_, i) => ({username: 'user' + i, display_name: 'Team ' + i}));
  const page = await startWorkbenchPage({
    answers: { '/api/me': { username: 'fixture' }, '/api/users': users },
    instructions: { ListUsers: () => {
      if (interrupt && retries++ === 0) throw Object.assign(new Error('restarting'), {code:'instruction.owner_unavailable'});
      return {users};
    } },
  });
  t.after(page.close);
  await page.until(() => page.parts.PortalLineageWorkbenchChatrooms?.exports.openCreateChatroomPicker);
  interrupt = true;
  await page.parts.PortalLineageWorkbenchChatrooms.exports.openCreateChatroomPicker();
  assert.equal(retries, 2);
  const get = name => page.document.querySelector('[data-chatroom-picker-' + name + ']');
  const item = i => page.document.querySelector('[data-chatroom-picker-item="user' + i + '"]');
  item(0).click();
  get('list').dispatchEvent(new page.window.Event('scroll'));
  assert.ok(item(201));
  get('more').click();
  item(404).click();
  assert.equal(get('more').hidden, true);
  for (const query of ['user404', '']) {
    get('search').value = query;
    get('search').dispatchEvent(new page.window.Event('input'));
    assert.equal(item(query ? 404 : 0).getAttribute('aria-selected'), 'true');
  }
  assert.equal(get('more').hidden, false);
  get('close').click();
});

test('the member picker retries incomplete directories but stops at an explicit conflict', async t => {
  const page = await startWorkbenchPage({
    answers: {'/api/me': {username:'fixture'}, '/api/users': []},
    instructions: { ListUsers: () => ({users: []}) },
  });
  t.after(page.close);
  await page.until(() => page.parts.PortalLineageWorkbenchChatrooms?.exports.openCreateChatroomPicker);
  const fetch = page.window.fetch;
  let calls = 0;
  page.window.fetch = async (input, init) => {
    if (!init?.body?.includes('ListUsers')) return fetch(input, init);
    if (++calls === 1) return Response.json({status:'committed', result:{}});
    return Response.json({status:'failed', error:{code:'instruction.conflict', retryable:true}}, {status:409});
  };
  await assert.rejects(page.parts.PortalLineageWorkbenchChatrooms.exports.openCreateChatroomPicker(),
    error => error.status === 409);
  assert.equal(calls, 2);
  assert.equal(page.document.querySelector('[data-chatroom-picker-list]'), null);
});

test('the member picker cannot create a second room while the first creation is pending', async t => {
  const users = [{username:'alice'}, {username:'bob'}];
  const page = await startWorkbenchPage({
    answers: {'/api/me': {username:'fixture'}, '/api/users': users},
    instructions: {ListUsers: () => ({users}), CreateChatroom: () => { throw new Error('creation failed'); }},
  });
  t.after(page.close);
  await page.until(() => page.parts.PortalLineageWorkbenchChatrooms?.exports.openCreateChatroomPicker);
  await page.parts.PortalLineageWorkbenchChatrooms.exports.openCreateChatroomPicker();
  let release;
  const pending = new Promise(resolve => { release = resolve; });
  const fetch = page.window.fetch;
  const sent = [];
  page.window.fetch = async (input, init) => {
    if (typeof init?.body === 'string' && init.body.includes('CreateChatroom')) {
      sent.push(JSON.parse(init.body).arguments);
      await pending;
    }
    return fetch(input, init);
  };
  const get = name => page.document.querySelector('[data-chatroom-picker-' + name + ']');
  const bob = page.document.querySelector('[data-chatroom-picker-item="bob"]');
  get('title').value = 'New room';
  get('item').click();
  get('confirm').click();
  await page.until(() => sent.length);
  bob.click();
  get('confirm').click();
  assert.equal(get('confirm').disabled, true);
  assert.equal(bob.getAttribute('aria-selected'), 'false');
  assert.equal(get('title').disabled, true);
  release();
  await page.until(() => !get('confirm').disabled);
  assert.deepEqual(sent, [{members:['alice'], title:'New room'}]);
  assert.equal(get('title').disabled, false);
  bob.click();
  assert.equal(bob.getAttribute('aria-selected'), 'true');
});

test('recovering a lost room receipt reuses the write and a failed opening cannot resubmit it', async t => {
  let opens = 0;
  const page = await startWorkbenchPage({
    answers: {'/api/me': {username:'fixture'}, '/api/users': []},
    instructions: {
      ListUsers: () => ({users: []}), CreateChatroom: () => ({chatroom: ROOMS[0]}),
      ListChatrooms: () => ({chatrooms: ROOMS}),
    },
    chatroomModule: {mount: () => ({
      setChatroom: async () => { opens++; throw new Error('open failed'); },
      destroy() {},
    })},
  });
  t.after(page.close);
  await page.until(() => page.parts.PortalLineageWorkbenchChatrooms?.exports.openCreateChatroomPicker);
  await page.parts.PortalLineageWorkbenchChatrooms.exports.openCreateChatroomPicker();
  const fetch = page.window.fetch, keys = [];
  page.window.fetch = async (input, init) => {
    const response = await fetch(input, init);
    if (typeof init?.body === 'string' && init.body.includes('CreateChatroom')) {
      keys.push(JSON.parse(init.body).idempotency_key);
      if (keys.length === 1) throw new TypeError('receipt lost');
    }
    return response;
  };
  const submit = page.document.querySelector('[data-chatroom-picker-confirm]');
  submit.click();
  await page.until(() => keys.length === 1 && !submit.disabled);
  submit.click();
  await page.until(() => opens === 1);
  assert.ok(keys[0]);
  assert.deepEqual(keys, [keys[0], keys[0]]);
  assert.equal(submit.isConnected, false);
});

test('external group has its own identity, inert source and body, and no bridge mention', async t => {
  const page = await startWorkbenchPage({ answers: { '/api/me': { username: 'fixture' } } });
  t.after(page.close);
  page.window.performance.getEntriesByType = () => [];
  await page.until(() => page.parts.PortalLineageWorkbenchEditors);
  await page.parts.PortalLineageWorkbenchEditors.dependencies.waitForInitialLineageReady();
  const root = page.document.createElement('div');
  page.document.body.append(root);
  const view = (await page.importFeatureModule('/static/portal_chatroom_view.js')).namespace.mount({ root, me: 'fixture' });
  t.after(() => view.destroy());
  view.room = room('1', { permissions: { can_post: true } });
  const source = { id: 'telegram:-111', name: 'Telegram 群聊', topic: '0', sender: '甲<img>', body: '@alice\n<b>hi</b>' };
  const message = { message_id: 'msg_external', ordinal: 1, author_id: 'resident_111111111111', role: 'user',
    created_at: '2026-12-15T08:29:51Z',
    external_source: source, content_parts: [{ type: 'text', text: 'fenced source' }] };
  view.mergeMessages([message]); view.apply();
  assert.equal(root.querySelector('.chatroomSource strong').textContent, source.sender);
  assert.match(root.querySelector('.chatroomSource em').textContent, /Telegram/);
  assert.equal(root.querySelector('.chatroomSourceBody').textContent, source.body);
  assert.equal(root.querySelector('.chatroomSource img, .chatroomSourceBody b, .chatroomSourceBody [data-mention-value]'), null);
  const item = view.workspaceMessage(message);
  assert.equal(item.author, source.name);
  await view.messageAction('quote', item);
  assert.equal(view.controller.draftText(), '');
  assert.equal(view.controller.quote().author_id, source.name);

  const resident = { kind: 'resident', id: 'resident_222222222222', name: 'Telepus · 开源群聊值守',
    topic: '0', sender: '', body: '公开答复 <b>test</b>' };
  const reply = { ...message, message_id: 'msg_duty', ordinal: 2, external_source: resident,
    created_at: '2026-12-15T08:30:49Z' };
  view.mergeMessages([reply]); view.apply();
  const row = root.querySelector('article[data-message-key="msg_duty"]');
  assert.equal(row.querySelector('.chatroomSourceBody').textContent, resident.body);
  assert.equal(row.querySelector('.chatroomSource, .chatroomSourceBody b'), null);
  assert.equal(row.querySelector('[data-resource-label]')?.dataset.resourceLabel, resident.id);
  assert.ok(row.querySelector('[data-message-avatar-principal="' + resident.id + '"]'));
  const duty = view.workspaceMessage(reply);
  assert.equal(duty.author_id, resident.id);
  assert.equal(duty.author, resident.name);
  assert.equal(duty.content, resident.body);
  await view.messageAction('quote', duty);
  assert.equal(view.controller.draftText(), '');
  assert.equal(view.controller.quote().author_id, resident.name);
  assert.equal(view.controller.quote().text, resident.body);
});
