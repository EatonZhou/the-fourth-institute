"use strict";
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const { nativeScript } = require("../../support/native_fixture_modules.cjs");

const { test } = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const { execFileSync } = require("node:child_process");
const { JSDOM, VirtualConsole } = require("jsdom");
const { chatWorkspaceScripts } = require("./chat_workspace_modules.cjs");
const { portalWorkbenchScripts } = require("./portal_workbench_scripts.cjs");

const repo = path.resolve(__dirname, "../../..");
// A native entry runs as one classic bundle; it binds its default export to the
// name page scripts read unless the module registers itself.
const NATIVE_NAMES = { "portal_agent_inbox.mjs": "PortalAgentInbox" };
const source = name => nativeScript(fixtureStaticPath(name), NATIVE_NAMES[name]);
const routeScript = execFileSync("python3", ["-c", "from management_portal.resources.portal import portal_route_script; print(portal_route_script().decode())"], { cwd: repo, encoding: "utf8" });
const AMA = "resident_111111111111", FACADE = "resident_222222222222", LINEAGE = "lineage_aaaaaaaaaaaa";
const drain = () => new Promise(resolve => setImmediate(resolve));
const plain = value => JSON.parse(JSON.stringify(value));

// The browser retains pointer/focus, popup placement, touch and drag/avoidance.
// Here the real Panel, protocol, renderer and read observer run in a DOM without
// geometry. Only network responses, stream connectivity and frame timing are I/O.
function chat(t, handlers = {}, options = {}) {
  const errors = [], requests = [], observers = new Set(), frames = new Map();
  const log = new VirtualConsole();
  log.on("jsdomError", error => errors.push(error.message));
  log.on("error", (...args) => errors.push(args.map(String).join(" ")));
  const dom = new JSDOM('<!doctype html><html lang="zh-CN"><body><section id="fixture"></section></body></html>', {
    url: "https://personal-assistant.fixture.invalid/settings.html", pretendToBeVisual: true, runScripts: "outside-only", virtualConsole: log,
  });
  const w = dom.window;
  const NativeMutationObserver = w.MutationObserver;
  w.MutationObserver = class extends NativeMutationObserver { constructor(callback) { super(callback); observers.add(this); } };
  let frameId = 0;
  w.requestAnimationFrame = callback => { frames.set(++frameId, callback); return frameId; };
  w.cancelAnimationFrame = id => frames.delete(id);
  w.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
  w.CSS = { escape: value => String(value).replace(/[^a-zA-Z0-9_-]/g, char => `\\${char}`) };
  w.matchMedia = query => Object.assign(new w.EventTarget(), { media: query, matches: false });
  w.PortalIdentity = { username: () => "playwright" };
  w.PortalEvents = { isConnected: () => true, connect() {} };
  w.PortalAPI = { get: async url => {
    assert.match(url, /\/session-restart-options(?:\?|$)/);
    return { restart: null };
  } };
  w.PortalInstructionClient = { execute: async (instruction, args) => {
    requests.push({ instruction, args: plain(args) });
    if (instruction === "ListResidentInputHistory") return { items: [] };
    assert.ok(handlers[instruction], `Unexpected instruction ${instruction}`);
    return handlers[instruction](args);
  } };
  w.eval(routeScript);
  for (const name of ["portal_state.js", "portal_page_state.js", "portal_text.js", "portal_ui_primitives.js", "portal_ui.js",
    "portal_overlay.js", "portal_resource_chips.js", "portal_image_editor.js", "portal_editor_open_service.js",
    "portal_command_registry.js", "portal_workbench_context.js", ...portalWorkbenchScripts(), "portal_resident_service.mjs",
    "resident_protocol.js", ...chatWorkspaceScripts()]) w.eval(source(name) + `\n//# sourceURL=${name}`);
  const panel = w.PortalChatWorkspace.panelPackage.create({ root: w.document.getElementById("fixture"), id: "assistant",
    autoLoad: false, target: { resident_id: FACADE, lineage_id: LINEAGE }, onError: error => errors.push(String(error)), ...options });
  t.after(async () => {
    await drain(); panel.destroy();
    w.dispatchEvent(new w.Event("pagehide"));
    for (const observer of observers) observer.disconnect();
    await drain(); w.close();
    assert.deepEqual(errors, [], "no production or DOM errors");
  });
  return { w, panel, requests, root: panel.workspace.els.messages,
    async frame() { const batch = [...frames.values()]; frames.clear(); batch.forEach(callback => callback(0)); await drain(); },
    load: (composer = {}) => panel.setResident(panel.target(), { detail: { resident: { resident_id: FACADE, lineage_id: LINEAGE },
      chat_workspace: { schema: "portal.chat_workspace.v3", target: { kind: "resident", id: FACADE, lineage_id: LINEAGE },
        messages: [], composer: { can_send: true, ...composer } } } }),
  };
}

test("history pages retain source identity, add one boundary and quote the original message through the facade", async t => {
  const history = { resident_id: AMA, title: "我的 AMA", before_at: "2026-10-16T00:00:00Z" };
  const segment = { ...history, before_ordinal: 30 };
  const message = (id, historical = false, role = "agent") => ({ message_id: id, role, author_id: role === "user" ? "playwright" : AMA,
    created_at: historical ? "2026-10-15T23:00:00Z" : "2026-10-16T00:01:00Z",
    content_parts: [{ type: "text", text: id }], ...(historical ? { family_history: { ...history, message_id: id } } : {}) });
  const pages = {
    "facade-older-token": { messages: [message("facade-first")], next_cursor: "personal-history:20" },
    "personal-history:20": { messages: [message("ama-later", true)], next_cursor: "personal-history:10" },
    "personal-history:10": { messages: [message("ama-earlier", true, "user")] },
  };
  const app = chat(t, {
    GetConversation: () => ({ resident: { resident_id: FACADE }, messages: [message("facade-latest")], family_history: segment,
      next_cursor: "facade-older-token", cursor: 1, state: { work_state: "idle" }, controls: { can_send: true }, queue: { items: [] } }),
    ListMessages: args => ({ resident_id: args.resident_id, family_history: segment, ...pages[args.cursor] }),
    DeliverMessage: args => ({ accepted: true, resident_id: args.resident_id, message_id: args.message.message_id, input_state: { state: "queued" } }),
  });
  await app.load();
  await app.panel.loadOlder();
  assert.equal(app.root.querySelectorAll("[data-family-history-boundary]").length, 0);
  await app.panel.loadOlder();
  assert.equal(app.root.querySelector("[data-family-history]").textContent, "我的 AMA 的历史");
  assert.equal(app.root.querySelectorAll("[data-family-history-boundary]").length, 1);
  await app.panel.loadOlder();
  assert.deepEqual(app.requests.filter(item => item.instruction === "ListMessages").map(item => item.args.cursor), Object.keys(pages));
  assert.deepEqual([...app.root.querySelectorAll("article[data-message-key]")].map(row => row.dataset.messageKey),
    ["ama-earlier", "ama-later", "facade-first", "facade-latest"]);
  assert.equal(app.root.querySelectorAll("[data-family-history]").length, 2);
  assert.equal(app.root.querySelectorAll("[data-family-history-boundary]").length, 1);
  assert.match(app.root.querySelector("[data-family-history-boundary]").textContent, /个人助手从此处接续对话/);
  assert.equal(app.root.querySelector('[data-message-key="ama-earlier"]').classList.contains("human"), true);
  const original = app.panel.snapshot().messages[0];
  assert.deepEqual(plain({ role: original.role, author_id: original.author_id, message_id: original.message_id, family_history: original.family_history }),
    { role: "user", author_id: "playwright", message_id: "ama-earlier", family_history: { ...history, message_id: "ama-earlier" } });
  app.root.querySelector('[data-message-key="ama-earlier"] [data-portal-message-action="quote"]').click();
  await app.panel.send({ text: "继续旧话题", refs: [], attachments: [] });
  const sent = app.requests.find(item => item.instruction === "DeliverMessage").args;
  assert.equal(sent.resident_id, FACADE);
  assert.deepEqual(sent.message.quote, { message_id: "ama-earlier" });
});

test("the composer shows how to send once, in the input, and keeps a note that says something else", async t => {
  const app = chat(t, { GetConversation: () => ({ resident: { resident_id: FACADE }, messages: [], cursor: 1,
    state: { work_state: "idle" }, controls: { can_send: true }, queue: { items: [] } }) });
  const hint = "Ctrl/⌘ + Enter 发送；右键消息可引用、转发；/portal-help 查看指令";
  const note = () => app.panel.workspace.els.composer.querySelector("[data-workspace-composer-meta]").textContent.trim();
  await app.load({ placeholder: hint, meta: hint });
  assert.equal(app.panel.workspace.els.input.dataset.placeholder, hint);
  assert.equal(note(), "");
  await app.load({ placeholder: hint, meta: "等待服务恢复…" });
  assert.equal(note(), "等待服务恢复…");
});

test("read receipts require a presented chat and resume after a hidden completion without duplicate receipts", async t => {
  const app = chat(t);
  let unread = true, revision = 1;
  const receipts = [];
  app.w.PortalConversationStore = {
    entry: () => ({ unread, completion_signature: `reply-${revision}` }),
    observeResidentRead: async args => { receipts.push(plain(args)); unread = false; return { item: { completion_signature: `reply-${revision}` } }; },
  };
  // An authoritative snapshot is the observer's input; DOM rendering and receipt
  // policy remain the production Panel and ResidentReadObserver implementation.
  app.panel.setPresented(false);
  app.panel.readObserver.update({ cursor: revision, viewer_state: { unread } });
  await app.frame();
  assert.deepEqual(receipts, []);
  app.panel.setPresented(true);
  await app.frame();
  assert.deepEqual(receipts, [{ residentId: FACADE, actor: "playwright" }]);
  assert.equal(unread, false);
  app.panel.setPresented(true);
  await app.frame();
  assert.equal(receipts.length, 1);
  app.panel.setPresented(false);
  unread = true; revision += 1;
  app.panel.readObserver.update({ cursor: revision, viewer_state: { unread } });
  await app.frame();
  assert.equal(receipts.length, 1);
  assert.equal(unread, true);
  app.panel.setPresented(true);
  await app.frame();
  assert.equal(receipts.length, 2);
  assert.equal(unread, false);
});

// The production Inbox, conversation store and Todo panel run in a DOM without
// geometry; the assistant resolution is the I/O, answered one request at a time.
function inbox(t) {
  const errors = [], pending = [];
  let hasPage = false;
  const log = new VirtualConsole();
  log.on("jsdomError", error => errors.push(error.message));
  log.on("error", (...args) => errors.push(args.map(String).join(" ")));
  const dom = new JSDOM('<!doctype html><html lang="zh-CN"><body></body></html>', {
    url: "https://personal-assistant.fixture.invalid/settings.html", pretendToBeVisual: true, runScripts: "outside-only", virtualConsole: log,
  });
  const w = dom.window;
  let username = "playwright";
  w.ResizeObserver = class { observe() {} unobserve() {} disconnect() {} };
  w.PortalEvents = { isConnected: () => false, connect() {} };
  w.PortalIdentity = { username: () => username, load: async () => ({ username }), userId: async () => username };
  w.PortalNav = { personalAssistantTarget: () => new Promise(resolve => pending.push(resolve)) };
  w.PortalAPI = { get: async url => {
    assert.equal(url, "/api/agent-conversations");
    return { entries: [], content_signature: "empty", ready: true, unread_count: 0 };
  } };
  w.PortalInstructionClient = { execute: async instruction => {
    assert.equal(instruction, "SearchResources");
    return { items: [], next_cursor: "" };
  } };
  for (const name of ["portal_state.js", "portal_text.js", "portal_ui_primitives.js", "portal_refresh_coordinator.js",
    "resident_protocol.js", "portal_conversation_store.js", "portal_agent_inbox.mjs"]) {
    w.eval(source(name) + `\n//# sourceURL=${name}`);
  }
  t.after(async () => {
    w.PortalAgentInbox.destroy();
    await drain(); w.close();
    assert.deepEqual(errors, [], "no production or DOM errors");
  });
  return {
    w,
    // Each call is a new page: the previous Inbox is torn down and a fresh one mounts.
    page() {
      if (hasPage) w.PortalAgentInbox.destroy();
      hasPage = true;
      w.PortalAgentInbox.mount();
      return w.document.querySelector("[data-portal-agent-inbox]");
    },
    async answer(target) { pending.shift()(target); await drain(); },
    async fail(status) {
      pending.shift()(Promise.reject(Object.assign(new Error("lookup failed"), { status })));
      await drain();
    },
    takeAnswer() { return pending.shift(); },
    pendingCount() { return pending.length; },
    switchUser(name) { username = name; },
  };
}

test("welcome opens the live assistant only while its owner is still present", async t => {
  const app = inbox(t), w = app.w;
  w.PortalNav.loadChatWorkspace = async () => {};
  let creates = 0;
  w.PortalChatWorkspace = {panelPackage: {create({root}) {
    creates++;
    root.textContent = 'assistant chat';
    return {destroy() {}, setPresented() {}};
  }}};
  const root = app.page();
  let present = true;
  const open = () => w.PortalAgentInbox.openAssistant('playwright', () => present);
  const first = open();
  assert.equal(app.pendingCount(), 1);
  await app.answer(null);
  assert.equal(await first, false);
  const target = {resident_id:FACADE,lineage_id:LINEAGE,title:'assistant'};
  const stale = open();
  present = false;
  await app.answer(target);
  assert.equal(await stale, false);
  assert.equal(creates, 0);
  present = true;
  const failed = open();
  await app.fail(503);
  assert.equal(await failed, false, 'the cached trigger cannot confirm a failed lookup');
  const retry = open();
  await app.answer(target);
  assert.equal(await retry, true);
  assert.equal(creates, 1);
  assert.equal(root.querySelector('[data-personal-assistant-trigger]').getAttribute('aria-expanded'), 'true');
  assert.equal(w.document.querySelectorAll('[data-portal-agent-inbox]').length, 1);
});

test("assistant retries after panel presentation fails and disposes the failed panel", async t => {
  const app = inbox(t), w = app.w;
  w.PortalResponsive = { isMobile: () => true };
  w.PortalNav.loadChatWorkspace = async () => {};
  let creates = 0, destroys = 0;
  w.PortalChatWorkspace = { panelPackage: { create({root}) {
    const attempt = ++creates;
    root.textContent = 'assistant chat';
    return { destroy() { destroys++; }, setPresented() { if (attempt === 1) throw new Error('fixture presentation failure'); } };
  } } };
  const root = app.page();
  await app.answer({resident_id:FACADE,lineage_id:LINEAGE,title:'assistant'});
  root.querySelector('[data-personal-assistant-trigger]').click();
  await drain();
  const retry = root.querySelector('[data-personal-assistant-chat] button');
  assert.ok(retry);
  assert.equal(destroys,1,'failed panel releases its subscriptions');
  retry.click(); await drain();
  assert.equal(creates,2,'retry really creates a fresh panel');
  assert.equal(root.querySelector('[data-personal-assistant-chat]').textContent,'assistant chat');
});

for (const oldFirst of [true, false]) {
  test(`remounted assistant owns its target request when old reply arrives ${oldFirst ? 'first' : 'last'}`, async t => {
    const app = inbox(t);
    app.page();
    const oldReply = app.takeAnswer();
    const root = app.page();
    assert.equal(app.pendingCount(), 1, 'remount starts its own target query before the old one settles');
    const trigger = () => root.querySelector('[data-personal-assistant-trigger]');
    const old = { resident_id: AMA, lineage_id: LINEAGE, title: 'old target' };
    const current = { resident_id: FACADE, lineage_id: LINEAGE, title: 'current target' };
    if (oldFirst) {
      oldReply(old); await drain();
      assert.equal(trigger().hidden, true, 'stale reply must not render or seed the new mount');
      app.w.dispatchEvent(new app.w.Event('focus')); await drain();
      assert.equal(app.pendingCount(), 1, 'old finally must not clear the new in-flight target query');
    }
    await app.answer(current);
    if (!oldFirst) { oldReply(old); await drain(); }
    assert.equal(trigger().hidden, false);
    assert.match(trigger().dataset.portalTooltip, /^current target/);
    const next = app.page();
    assert.match(next.querySelector('[data-personal-assistant-trigger]').dataset.portalTooltip, /^current target/,
      'stale reply must not overwrite the next page cache');
    await app.answer(current);
  });
}

test('assistant waits for visibility and keeps changes during an active lookup', async t => {
  const app = inbox(t);
  const { w } = app;
  const hidden = value => {
    Object.defineProperty(w.document, 'visibilityState', { configurable: true, value: value ? 'hidden' : 'visible' });
    w.document.dispatchEvent(new w.Event('visibilitychange'));
  };
  const target = { resident_id: FACADE, lineage_id: LINEAGE, title: 'assistant' };
  const hint = extra => w.dispatchEvent(new w.CustomEvent('portal:change', {detail: {changed: {lineage: [LINEAGE]}, ...extra}}));
  hidden(true);
  app.page();
  w.dispatchEvent(new w.Event('online'));
  assert.equal(app.pendingCount(), 0);
  hidden(false);
  assert.equal(app.pendingCount(), 1);
  await app.answer(target);
  for (let i = 0; i < 20; i++) hint({runtime_only_lineages: [LINEAGE]});
  assert.equal(app.pendingCount(), 0, 'running tasks do not re-read the personal assistant binding');
  hint(); hint(); hint();
  assert.equal(app.pendingCount(), 1);
  await app.answer(target);
  assert.equal(app.pendingCount(), 1);
  await app.answer(target);
  assert.equal(app.pendingCount(), 0);
});

for (const retry of [false, true]) {
  test(`slow assistant assets mount just one current Chat (retry: ${retry})`, async t => {
    const app = inbox(t), w = app.w;
    w.PortalResponsive = { isMobile: () => true };
    const requests = [];
    w.PortalNav.loadChatWorkspace = options => new Promise(resolve => requests.push({ options, resolve }));
    let creates = 0;
    w.PortalChatWorkspace = { panelPackage: { create({ root }) {
      creates++;
      root.textContent = "ready";
      return { destroy() {}, setPresented() {} };
    } } };
    const root = app.page();
    await app.answer({ resident_id: FACADE, lineage_id: LINEAGE, title: "assistant" });
    const setTimeout = w.setTimeout.bind(w);
    let deadline;
    w.setTimeout = (fn, delay, ...args) => {
      if (delay === 5000) { deadline = fn; return 0; }
      return setTimeout(fn, delay, ...args);
    };
    assert.equal(requests.length, 0, "Chat assets stay lazy");
    root.querySelector("[data-personal-assistant-trigger]").click();
    const container = root.querySelector("[data-personal-assistant-chat]");
    assert.equal(requests[0].options.standalone, true);
    deadline();
    const button = container.querySelector("button");
    assert.match(button.textContent, /重试/);
    if (retry) {
      button.click();
      assert.equal(requests[1].options.retry, true);
      requests[1].resolve();
      await drain();
      assert.equal(container.textContent, "ready");
      container.textContent = "draft";
    }
    requests[0].resolve();
    await drain();
    assert.equal(creates, 1);
    assert.equal(container.textContent, retry ? "draft" : "ready");
  });
}

test("old assistant asset failure cannot replace a remounted Inbox", async t => {
  const app = inbox(t), w = app.w;
  w.PortalResponsive = { isMobile: () => true };
  let reject;
  w.PortalNav.loadChatWorkspace = () => new Promise((_, fail) => { reject = fail; });
  let root = app.page();
  await app.answer({resident_id:FACADE,lineage_id:LINEAGE,title:'old assistant'});
  root.querySelector('[data-personal-assistant-trigger]').click(); await drain();
  root = app.page();
  await app.answer({resident_id:FACADE,lineage_id:LINEAGE,title:'new assistant'});
  reject(new Error('old load failed')); await drain();
  assert.equal(root.querySelector('[data-personal-assistant-chat] button'),null);
});

test("mobile Mailbox toggles from a WebKit-style click without pointerType", async t => {
  const app = inbox(t);
  app.w.PortalResponsive = { isMobile: () => true };
  const root = app.page();
  const trigger = root.querySelector("[data-agent-conversation-trigger]");
  trigger.dispatchEvent(new app.w.MouseEvent("click", { bubbles: true }));
  assert.equal(root.dataset.expanded, "true");
  assert.equal(root.dataset.mobileOverlay, "true");
  assert.equal(trigger.getAttribute("aria-expanded"), "true");
  assert.equal(app.w.document.body.classList.contains("portalAgentInboxOverlayOpen"), true);
  const close = root.querySelector("[data-agent-inbox-mobile-close]");
  assert.equal(close.hidden, false);
  close.dispatchEvent(new app.w.MouseEvent("click", { bubbles: true }));
  assert.equal(root.dataset.expanded, "false");
  assert.equal(root.dataset.mobileOverlay, "false");
  assert.equal(trigger.getAttribute("aria-expanded"), "false");
  assert.equal(close.hidden, true);
  assert.equal(app.w.document.body.classList.contains("portalAgentInboxOverlayOpen"), false);
  await app.answer(null);
});

test("a new page draws the assistant next to Mailbox from the last confirmed target, then follows the server", async t => {
  const app = inbox(t);
  const target = { resident_id: FACADE, lineage_id: LINEAGE, family_id: "family_444444444444", title: "我的私人助手" };
  const trigger = root => root.querySelector("[data-personal-assistant-trigger]");
  let root = app.page();
  assert.equal(trigger(root).hidden, true, "nothing is drawn before the first confirmation");
  await app.answer(target);
  assert.equal(trigger(root).hidden, false);
  root = app.page();
  assert.equal(trigger(root).hidden, false, "drawn while the page's own request is still open");
  assert.equal(root.dataset.hasAssistant, "true");
  assert.equal(trigger(root).dataset.portalTooltip, "我的私人助手 · 按住拖动到左侧或右侧");
  await app.answer({ ...target, title: "改名后的个人空间" });
  assert.equal(trigger(root).dataset.portalTooltip, "改名后的个人空间 · 按住拖动到左侧或右侧");
  app.switchUser("someone-else");
  root = app.page();
  assert.equal(trigger(root).hidden, true, "another user of this browser never sees it");
  await app.answer(null);
  app.switchUser("playwright");
  root = app.page();
  assert.equal(trigger(root).hidden, false);
  await app.answer(null);
  assert.equal(trigger(root).hidden, true, "the server's answer replaces the remembered one");
  assert.equal(root.dataset.hasAssistant, "false");
  root = app.page();
  assert.equal(trigger(root).hidden, true);
  await app.answer(null);
});

test("a temporary assistant lookup failure preserves the current chat and the next page's shortcut", async t => {
  const app = inbox(t), w = app.w;
  w.PortalResponsive = { isMobile: () => true };
  w.PortalNav.loadChatWorkspace = async () => {};
  w.PortalChatWorkspace = { panelPackage: { create({ root }) {
    root.textContent = "draft";
    return { destroy() { root.replaceChildren(); }, setPresented() {} };
  } } };
  const root = app.page();
  await app.answer({ resident_id: FACADE, lineage_id: LINEAGE, title: "assistant" });
  const trigger = root.querySelector("[data-personal-assistant-trigger]");
  trigger.click();
  await drain();
  w.dispatchEvent(new w.Event("focus"));
  await app.fail(503);
  assert.equal(trigger.hidden, false);
  assert.equal(trigger.getAttribute("aria-expanded"), "true");
  assert.equal(root.querySelector("[data-personal-assistant-chat]").textContent, "draft");
  const next = app.page();
  assert.equal(next.dataset.hasAssistant, "true");
  await app.fail(403);
  assert.equal(next.dataset.hasAssistant, "false", "revoked access hides the entry");
  assert.equal(app.page().dataset.hasAssistant, "false", "revoked access clears the cached target");
});

test("a first failed lookup recovers without a focus change and a reconnect coalesces with the retry", async t => {
  const app = inbox(t), w = app.w;
  const root = app.page();
  const setTimeout = w.setTimeout.bind(w);
  let retry;
  w.setTimeout = (fn, delay, ...args) => {
    if (delay === 1000) { retry = fn; return 0; }
    return setTimeout(fn, delay, ...args);
  };
  await app.fail(503);
  assert.equal(root.dataset.hasAssistant, "false");
  assert.equal(typeof retry, "function");
  retry();
  assert.equal(app.pendingCount(), 1);
  w.dispatchEvent(new w.Event("online"));
  assert.equal(app.pendingCount(), 1);
  await app.answer({ resident_id: FACADE, lineage_id: LINEAGE, title: "assistant" });
  assert.equal(root.dataset.hasAssistant, "true");
});

test("when identity arrives late, the first missing association is checked again after provisioning", async t => {
  const app = inbox(t), w = app.w;
  app.switchUser("");
  const root = app.page();
  assert.equal(app.pendingCount(), 0);
  app.switchUser("new-user");
  w.dispatchEvent(new w.Event("portal:identity-changed"));
  let recheck;
  const setTimeout = w.setTimeout.bind(w);
  w.setTimeout = (fn, delay, ...args) => {
    if (delay === 4000) { recheck = fn; return 0; }
    return setTimeout(fn, delay, ...args);
  };
  await app.answer(null);
  assert.equal(root.dataset.hasAssistant, "false");
  recheck();
  await app.answer({ resident_id: FACADE, lineage_id: LINEAGE, title: "new assistant" });
  assert.equal(root.dataset.hasAssistant, "true");
});

test("changing users hides the old assistant immediately and ignores its in-flight refresh", async t => {
  const app = inbox(t), w = app.w;
  const root = app.page();
  const old = { resident_id: AMA, lineage_id: LINEAGE, title: "first" };
  await app.answer(old);
  w.dispatchEvent(new w.Event("focus"));
  const oldReply = app.takeAnswer();
  app.switchUser("second");
  w.dispatchEvent(new w.Event("portal:identity-changed"));
  assert.equal(root.dataset.hasAssistant, "false");
  await app.answer({ resident_id: FACADE, lineage_id: LINEAGE, title: "second" });
  oldReply(old);
  await drain();
  for (const page of [root, app.page()]) {
    assert.match(page.querySelector("[data-personal-assistant-trigger]").dataset.portalTooltip, /^second/);
  }
});

// The navigation lists' shortcuts run on the real lineage page in
// lineage_workbench_sidebar.cjs.

test("a pending host draft moves into the Resident and never returns after send", async t => {
  const app = chat(t, {
    GetConversation: () => ({ resident: { resident_id: FACADE, lineage_id: LINEAGE }, messages: [], cursor: 1,
      state: { work_state: "idle" }, controls: { can_send: true }, queue: { items: [] } }),
    ListResidentInputHistory: () => ({ items: [] }),
    DeliverMessage: args => ({ accepted: true, resident_id: args.resident_id, message_id: args.message.message_id, input_state: { state: "queued" } }),
  }, { target: {}, pendingHistoryScope: "wall:project:point", resolveBeforeSend: async () => ({ resident_id: FACADE, lineage_id: LINEAGE }) });
  app.w.PortalResidentProjection = { load: async () => ({ resident: { resident_id: FACADE, lineage_id: LINEAGE },
    chat_workspace: { schema: "portal.chat_workspace.v3", target: { kind: "resident", id: FACADE, lineage_id: LINEAGE },
      messages: [], composer: { can_send: true, can_edit: true } } }) };
  const state = { messages: [], composer: { can_send: true, can_edit: true } };
  const requestsBeforeDraft = app.requests.length;
  assert.equal(app.panel.showState({ ...state, schema: "archive.chat.v47" }).chat_workspace.composer.can_send, true);
  assert.throws(() => app.panel.showState([]), /must be an object/);
  assert.equal(app.panel.showState(state).chat_workspace.composer.can_send, true);
  assert.equal(app.requests.length, requestsBeforeDraft, "displaying a host draft does not fetch a Resident");
  app.panel.workspace.setDraftText("send once");
  app.panel.workspace.saveDraft({ immediate: true });
  const oldScope = app.panel.workspace.draftScope();
  assert.equal(oldScope, "wall:project:point");
  await app.panel.send();
  assert.equal(app.requests.filter(item => item.instruction === "DeliverMessage").length, 1);
  assert.equal(app.panel.workspace.draftText(), "");
  app.panel.workspace.restoreDraft(oldScope);
  assert.equal(app.panel.workspace.draftText(), "", "reopening the card cannot revive a sent draft");
  app.panel.workspace.setDraftText("new unsent input");
  app.panel.workspace.saveDraft({ immediate: true });
  assert.equal(app.panel.workspace.clearDraft(oldScope, { text: "send once" }), false);
  app.panel.workspace.restoreDraft(oldScope);
  assert.equal(app.panel.workspace.draftText(), "new unsent input", "late migration must preserve a newer draft");
});


test("Stop after sending targets the pending input, not a stale active snapshot", async t => {
  let accept;
  const app = chat(t, {
    GetConversation: () => ({ resident: { resident_id: FACADE, lineage_id: LINEAGE }, messages: [], cursor: 1,
      state: { work_state: "idle", active_message_id: "msg_previous" }, controls: { can_send: true, can_stop: true }, queue: { items: [] } }),
    DeliverMessage: args => new Promise(resolve => { accept = () => resolve({ accepted: true, resident_id: args.resident_id,
      message_id: args.message.message_id, input_state: { state: "queued" } }); }),
    CancelInput: args => ({ message_id: args.message_id, input_state: { state: "cancelled" } }),
  });
  await app.load();
  app.panel.workspace.setDraftText("new turn");
  const sending = app.panel.send();
  for (let i = 0; i < 10 && !accept; ++i) await drain();
  assert.ok(accept, "new input reached its owner");
  const newId = app.requests.find(r => r.instruction === "DeliverMessage").args.message.message_id;
  const stopping = app.panel.stop();
  assert.equal(app.requests.filter(r => r.instruction === "CancelInput").length, 0, "wait for the exact send acknowledgement");
  accept();
  await sending; await stopping;
  assert.equal(app.requests.find(r => r.instruction === "CancelInput").args.message_id, newId);
});

function inputEvent(app, cursor, type, payload) {
  if (type === 'resident.state.changed') payload = { ...payload,
    controls: { disabled_reason: '', send_hint: '', ...payload.controls } };
  app.w.dispatchEvent(new app.w.CustomEvent('portal:change', { detail: {
    resident_events: [{ resident_id: FACADE, cursor, event_type: type, payload }],
  } }));
}

test('Stop survives a delivery-only receipt until the exact input has a control projection', async t => {
  let cancel;
  const app = chat(t, {
    GetConversation: () => ({ resident: { resident_id: FACADE, lineage_id: LINEAGE }, messages: [], input_states: [], cursor: 1,
      state: { work_state: 'idle', active_message_id: '' }, controls: { can_send: true, can_stop: false }, queue: { items: [] } }),
    // DeliverMessage can accept before the execution owner creates input_state.
    DeliverMessage: args => ({ accepted: true, resident_id: args.resident_id, message_id: args.message.message_id, input_state: {} }),
    CancelInput: args => new Promise(resolve => { cancel = () => resolve({ resident_id: FACADE, cursor: 3,
      message_id: args.message_id, input_state: { message_id: args.message_id, state: 'cancelled' } }); }),
  });
  await app.load();
  await app.panel.send({ text: 'send then immediately stop', attachments: [], refs: [] });
  const id = app.requests.find(r => r.instruction === 'DeliverMessage').args.message.message_id;
  assert.equal(app.panel.workspace.state.composer.can_stop, true, 'delivery acknowledgement must not leave a Stop gap');
  assert.equal(app.panel.snapshot().state.work_state, 'idle', 'local action must not invent a server work state');
  const stopping = app.panel.stop();
  await drain();
  assert.equal(app.requests.find(r => r.instruction === 'CancelInput').args.message_id, id);
  const button = app.panel.workspace.els.stop;
  assert.equal(button.disabled, true);
  assert.match(button.getAttribute('aria-label'), /停止|Stopping/);
  assert.equal(button.getAttribute('aria-label'), button.title, 'accessible name exposes the current pending action');
  inputEvent(app, 2, 'resident.state.changed', { state: { work_state: 'idle', active_message_id: '' }, controls: { can_send: true, can_stop: false } });
  assert.equal(app.panel.workspace.state.composer.can_stop, true, 'an unrelated newer cursor cannot finish this cancellation');
  assert.equal(app.panel.workspace.els.stop, button, 'pending cancellation retains its disabled control');
  assert.equal(button.isConnected, true);
  assert.equal(button.disabled, true);
  cancel(); await stopping;
  assert.equal(app.panel.workspace.state.composer.can_stop, false);
  assert.equal(app.panel.pendingTurnSubmissions.size, 0);
});

for (const outcome of ['running', 'queued', 'completed']) {
  test(`local Stop hands over to the exact ${outcome} input projection`, async t => {
    const app = chat(t, {
      GetConversation: () => ({ resident: { resident_id: FACADE, lineage_id: LINEAGE }, messages: [], input_states: [], cursor: 1,
        state: { work_state: 'idle' }, controls: { can_send: true, can_stop: false }, queue: { items: [] } }),
      DeliverMessage: args => ({ accepted: true, resident_id: FACADE, message_id: args.message.message_id, input_state: {} }),
    });
    await app.load();
    await app.panel.send({ text: 'handover', attachments: [], refs: [] });
    const id = app.requests.find(r => r.instruction === 'DeliverMessage').args.message.message_id;
    if (outcome === 'running') inputEvent(app, 2, 'resident.state.changed', {
      state: { work_state: 'running', active_message_id: id }, controls: { can_send: true, can_stop: true } });
    else if (outcome === 'queued') inputEvent(app, 2, 'resident.queue.changed', { queue: { items: [{ message_id: id }] } });
    else inputEvent(app, 2, 'resident.input.state.changed', { input_state: { message_id: id, state: 'completed' } });
    assert.equal(app.panel.pendingTurnSubmissions.size, 0, 'authoritative controls/queue/terminal own the action now');
    assert.equal(app.panel.workspace.state.composer.can_stop, outcome === 'running');
  });
}

test('Stop control stays mounted while a delivery receipt awaits its exact input projection', async t => {
  const app = chat(t, {
    GetConversation: () => ({ resident: { resident_id: FACADE, lineage_id: LINEAGE }, messages: [], input_states: [], cursor: 1,
      state: { work_state: 'idle', active_message_id: '' }, controls: { can_send: true, can_stop: false }, queue: { items: [] } }),
    DeliverMessage: args => ({ accepted: true, resident_id: FACADE, message_id: args.message.message_id, input_state: {} }),
    CancelInput: args => ({ resident_id: FACADE, message_id: args.message_id,
      input_state: { message_id: args.message_id, state: 'cancelled' } }),
  });
  await app.load();
  await app.panel.send({ text: 'keep this stop target', attachments: [], refs: [] });
  const id = app.requests.find(r => r.instruction === 'DeliverMessage').args.message.message_id;
  const button = app.panel.workspace.els.stop;
  button.focus();
  for (let cursor = 2; cursor < 5; cursor++) {
    inputEvent(app, cursor, 'resident.state.changed', { state: { work_state: 'idle', active_message_id: '' },
      controls: { can_send: true, can_stop: false } });
    assert.equal(app.panel.workspace.els.stop, button, 'unrelated snapshot must not replace an actionable Stop');
    assert.equal(button.isConnected, true);
    assert.equal(app.w.document.activeElement, button);
    assert.equal(button.disabled, false);
  }
  app.panel.refreshView();
  assert.equal(app.panel.workspace.els.stop, button, 'refreshing the view keeps the accepted input control');
  assert.equal(app.w.document.activeElement, button);
  inputEvent(app, 5, 'resident.state.changed', { state: { work_state: 'running', active_message_id: id },
    controls: { can_send: true, can_stop: true } });
  assert.equal(app.panel.workspace.els.stop, button, 'authoritative handoff keeps the same control');
  button.click();
  await drain();
  assert.equal(app.requests.filter(r => r.instruction === 'CancelInput').length, 1);
  assert.equal(app.requests.find(r => r.instruction === 'CancelInput').args.message_id, id);
});

test('a rejected submission cannot leave a local Stop action', async t => {
  const app = chat(t, {
    GetConversation: () => ({ resident: { resident_id: FACADE, lineage_id: LINEAGE }, messages: [], cursor: 1,
      state: { work_state: 'idle' }, controls: { can_send: true, can_stop: false }, queue: { items: [] } }),
    DeliverMessage: () => { throw Object.assign(new Error('denied'), { status: 403 }); },
  });
  await app.load();
  await assert.rejects(app.panel.send({ text: 'denied input', attachments: [], refs: [] }), /denied/);
  assert.equal(app.panel.workspace.state.composer.can_stop, false);
  assert.equal(app.panel.pendingTurnSubmissions.size, 0);
});

test('failed cancellation can retry the same accepted input before the stream catches up', async t => {
  let attempts = 0;
  const app = chat(t, {
    GetConversation: args => ({ resident: { resident_id: args.resident_id, lineage_id: LINEAGE }, messages: [], input_states: [], cursor: 1,
      state: { work_state: 'idle' }, controls: { can_send: true, can_stop: false }, queue: { items: [] } }),
    DeliverMessage: args => ({ accepted: true, resident_id: FACADE, message_id: args.message.message_id, input_state: {} }),
    CancelInput: args => {
      if (++attempts === 1) throw new Error('transport unavailable');
      return { resident_id: FACADE, message_id: args.message_id, input_state: { message_id: args.message_id, state: 'cancelled' } };
    },
  });
  await app.load();
  await app.panel.send({ text: 'cancel once', attachments: [], refs: [] });
  const id = app.requests.find(r => r.instruction === 'DeliverMessage').args.message.message_id;
  await assert.rejects(app.panel.stop(), /transport unavailable/);
  assert.equal(app.panel.workspace.state.composer.can_stop, true);
  assert.equal(app.panel.workspace.els.stop.disabled, false);
  await app.panel.stop();
  assert.deepEqual(app.requests.filter(r => r.instruction === 'CancelInput').map(r => r.args.message_id), [id, id]);
  assert.equal(app.panel.pendingTurnSubmissions.size, 0);
  assert.equal(app.requests.filter(r => r.instruction === 'DeliverMessage').length, 1, 'retry cancellation never replays input');
});

test("a facade's Stop follows the requests this viewer sees, not the Family-wide state", async t => {
  const SOLO = "resident_333333333333";
  const request = (id, state) => ({ message_id: id, role: "user", author_id: "playwright", created_at: "2026-10-31T00:00:00Z",
    content_parts: [{ type: "text", text: id }], relay: { state, resident_id: SOLO, title: "Solo" } });
  // Under Solo the hidden member's running request is filtered out, but the
  // facade state and controls still describe it.
  const visible = request("msg_solo", "completed");
  const app = chat(t, {
    GetConversation: () => ({ resident: { resident_id: FACADE, lineage_id: LINEAGE }, messages: [visible], input_states: [], cursor: 1,
      state: { work_state: "running", active_message_id: "msg_hidden" }, controls: { can_send: true, can_stop: true }, queue: { items: [] },
      family_facade: { chat_preferences: { muted_member_ids: [], solo_member_id: SOLO } } }),
    CancelInput: args => ({ message_id: args.message_id, input_state: { message_id: args.message_id, state: "cancelled" } }),
  });
  await app.load();
  assert.equal(app.panel.workspace.state.composer.can_stop, false, "a hidden member's work shows no Stop");
  inputEvent(app, 2, "resident.state.changed", { state: { work_state: "running", active_message_id: "msg_hidden" }, controls: { can_send: true, can_stop: true } });
  await drain();
  assert.equal(app.panel.workspace.state.composer.can_stop, false);
  inputEvent(app, 3, "conversation.message.updated", { message_id: "msg_solo", message: request("msg_solo", "running") });
  await drain();
  assert.equal(app.panel.workspace.state.composer.can_stop, true, "a visible running request shows Stop");
  const button = app.panel.workspace.els.stop;
  assert.ok(button?.isConnected);
  // A Resident state read of the facade itself carries no member work.
  inputEvent(app, 4, "resident.state.changed", { state: { work_state: "idle", active_message_id: "" }, controls: { can_send: true, can_stop: false } });
  await drain();
  assert.equal(app.panel.workspace.state.composer.can_stop, true, "Stop stays while the visible request runs");
  assert.equal(app.panel.workspace.els.stop, button);
  let dialog;
  app.w.PortalUI.confirm = async options => { dialog = options; return true; };
  await app.panel.stopFamily();
  assert.match(dialog.message, /全部 1 条请求/);
  assert.match(dialog.description, /只想停止某位成员时.*状态栏里的“停止”/);
  assert.match(dialog.description, /Solo 视图以外的成员不受影响/);
  assert.deepEqual(app.requests.filter(r => r.instruction === "CancelInput").map(r => r.args.message_id), ["msg_solo"]);
});
