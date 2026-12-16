"use strict";
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

// Real shared launcher, styles, state and input events in an isolated browser.
// Only external identity/data and the assistant's child chat are fixture inputs.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");
const { chromium } = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const code = path.resolve(__dirname, "../../..");
const scripts = ["portal_state", "portal_text", "portal_translations", "portal_i18n", "portal_ui_primitives", "portal_refresh_coordinator",
  "resident_protocol", "portal_conversation_store"];
// The launcher is a native module (with its Mailbox Todo and discovery imports),
// mounted the way portal_nav.js imports it.
const launcher = `<script type="module">import inbox from "/static/portal_agent_inbox.mjs";
window.PortalAgentInbox = inbox; inbox.mount();</script>`;
const styles = ["portal_components", "portal_components_agent_inbox", "wall"];
if (["glass-hover", "drag-performance"].includes(process.env.DOCKING_CASE)) styles.push("portal_themes");
const sources = new Map([...scripts.map(n => n + ".js"), ...styles.map(n => n + ".css")]
  .map(name => ["/static/" + name, fs.readFileSync(fixtureStaticPath(name))]));
const html = `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
${styles.map(n => `<link rel="stylesheet" href="/static/${n}.css">`).join("")}
<style>:root{--text:#172030;--muted:#64748b;--panel:#fff;--border:#cbd5e1;--bg:#f5f7f9;--accent:#0b7972}
*{box-sizing:border-box}body{margin:0;background:var(--bg);font:14px sans-serif}header.portalSiteHeader{height:56px;padding:18px;border-bottom:1px solid var(--border)}
.wallWorkspaceView{height:calc(100vh - 56px)}h1{margin:28px 60px;font-size:20px}.composer{position:fixed;bottom:0;left:0;width:220px;height:80px}</style></head>
<body><header class="portalSiteHeader">TFI Portal · 共享入口隔离验证</header><main class="wallWorkspaceView"><h1>Mailbox / To Do / My Lineage</h1></main>
<script>
window.fixtureTarget={resident_id:'resident_111111111111',lineage_id:'lineage_222222222222',title:'个人助手'};
window.PortalIdentity={username:()=> 'docking-fixture',load:async()=>({username:'docking-fixture'}),userId:async()=> 'docking-fixture'};
window.PortalEvents={isConnected:()=>false,connect(){}};
window.PortalResponsive={isMobile:()=>innerWidth<=640};
window.PortalNav={personalAssistantTarget:async()=>window.fixtureTarget,loadChatWorkspace:async()=>{}};
window.PortalChatWorkspace={panelPackage:{create({root}){root.textContent='个人助手 · 隔离测试会话';return {presented:false,setPresented(value){this.presented=value},destroy(){}}}}};
window.__PORTAL_LANGUAGE__='zh-CN';
window.fixtureCalls=[];
window.fixtureTodos=[
  {todo_id:'todo_fixture',text:'整理本周工作计划',date:'2026-11-12',completed:false,position:0,indent:0},
  {todo_id:'todo_done',text:'已核对本周资料',date:'2026-11-12',completed:true,position:1,indent:0},
  {todo_id:'todo_yesterday',text:'昨日任务已完成',date:'2026-11-11',completed:true,position:0,indent:0},
];
const todoResource = item => ({resource_id:item.todo_id, attributes:{...item,version:item.version || 1}});
window.PortalInstructionClient={execute:async(name,args,options)=>{
  if(name==='GetConversationIndexPage')return {entries:[],ready:true,content_signature:'empty',unread_count:0};
  window.fixtureCalls.push({name,args,options:{expectedVersion:options?.expectedVersion}});
  if(name==='SearchResources'){
    if(window.fixtureTodoFailure)throw Error('隔离测试：待办读取失败');
    if(args.resource_type!=='mailbox_todo' || args.user_id!=='docking-fixture')throw Error('Invalid todo search scope');
    const [first,...remaining]=window.fixtureTodos;
    return args.cursor ? {items:remaining.map(todoResource)}
      : {items:first ? [todoResource(first)] : [], next_cursor:remaining.length ? '1' : null};
  }
  if(name==='RegisterResource'){
    const item={...args.fields,todo_id:'todo_created',completed:false,position:1,indent:0,version:1};
    window.fixtureTodos.push(item);return {resource:todoResource(item)};
  }
  if(name==='UnregisterResource'){
    window.fixtureTodos=window.fixtureTodos.filter(item=>item.todo_id!==args.resource_id);return {};
  }
  if(name==='UpdateResource'){
    if(window.fixtureCompletionFailure && Object.hasOwn(args.changes,'completed'))throw Error('隔离测试：完成状态保存失败');
    const item=window.fixtureTodos.find(item=>item.todo_id===args.resource_id);
    if(options.expectedVersion!==(item.version || 1))throw Error('Stale todo version');
    const order=args.changes.order;
    if(order){
      const reference=window.fixtureTodos.find(value=>value.todo_id===(order.before_id||order.after_id));
      item.date=reference.date;
      const siblings=window.fixtureTodos.filter(value=>value.date===item.date&&value!==item).sort((a,b)=>a.position-b.position);
      siblings.splice(siblings.indexOf(reference)+(order.after_id?1:0),0,item);
      siblings.forEach((value,index)=>{value.position=index;value.version=(value.version || 1)+1});
    } else {
      Object.assign(item,args.changes);
      item.version=(item.version || 1)+1;
    }
    return {resource:todoResource(item)};
  }
  throw Error('Unexpected ISA '+name);
}};
</script>${scripts.map(n => `<script src="/static/${n}.js"></script>`).join("")}${launcher}</body></html>`;
const server = http.createServer((req, res) => {
  const source = sources.get(req.url)
    ?? (/^\/static\/[\w-]+\.mjs$/.test(req.url) ? fs.readFileSync(fixtureStaticPath(req.url.slice(8))) : undefined);
  if (source) { res.writeHead(200, { "Content-Type": req.url.endsWith(".css") ? "text/css; charset=utf-8" : "text/javascript; charset=utf-8" }); res.end(source); }
  else { res.writeHead(200, { "Content-Type": "text/html" }); res.end(html); }
});
const rootSelector = "[data-portal-agent-inbox]";
const mailbox = "[data-agent-conversation-trigger]";
const todo = "[data-agent-todo-trigger]";
const assistant = "[data-personal-assistant-trigger]";
const preference = page => page.evaluate(() => PortalState.read("agent-inbox", "device", {}));
const box = (page, selector = rootSelector) => page.locator(selector).boundingBox();
const saved = [], errors = [];
let browser;
async function settled(page, side) {
  await page.waitForFunction(({ rootSelector, side }) => {
    const root = document.querySelector(rootSelector);
    return root?.dataset.dockSide === side && root.dataset.dragging !== "true";
  }, { rootSelector, side });
  const b = await box(page);
  assert.ok(Math.abs(b.x - (side === "left" ? 0 : page.viewportSize().width - b.width)) < 1, JSON.stringify(b));
  assert.ok(b.y >= 64 && b.y + b.height <= page.viewportSize().height - 7, JSON.stringify(b));
}
async function drag(page, selector, x, y) {
  // Leave first so a previous hover does not hide the touch trigger.
  await page.mouse.move(page.viewportSize().width / 2, 20);
  const b = await box(page, selector);
  await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
  await page.mouse.down();
  await page.mouse.move(x, y, { steps: 12 });
  await page.mouse.up();
  assert.equal(await page.locator(rootSelector).getAttribute("data-expanded"), "false", "drag does not open either panel");
}
async function screenshot(page, name) {
  if (!process.env.DOCKING_ARTIFACT_DIR) return;
  fs.mkdirSync(process.env.DOCKING_ARTIFACT_DIR, { recursive: true });
  const target = path.join(process.env.DOCKING_ARTIFACT_DIR, name + ".png");
  await page.screenshot({ path: target }); saved.push(target);
}
async function visiblePanel(page, selector) {
  await page.waitForFunction(selector => {
    const panel = document.querySelector(selector);
    return panel && !panel.inert && getComputedStyle(panel).visibility === "visible";
  }, selector);
  await page.waitForTimeout(180);
  const b = await box(page, selector), v = page.viewportSize();
  assert.ok(b.x >= 0 && b.x + b.width <= v.width && b.y >= 0 && b.y + b.height <= v.height, JSON.stringify(b));
}
async function touch(page, cdp, selector, destination) {
  if (!destination) { await page.locator(selector).tap(); return; }
  const b = await box(page, selector);
  const start = { x: b.x + b.width / 2, y: b.y + b.height / 2 };
  await cdp.send("Input.dispatchTouchEvent", { type: "touchStart", touchPoints: [start] });
  // Deliver a continuous gesture over frames, not an instantaneous viewport jump.
  for (let step = 1; step <= 12; step++) {
    await page.waitForTimeout(20);
    await cdp.send("Input.dispatchTouchEvent", { type: "touchMove", touchPoints: [{
      x: start.x + (destination.x - start.x) * step / 12, y: start.y + (destination.y - start.y) * step / 12,
    }] });
  }
  await page.waitForTimeout(80);
  await cdp.send("Input.dispatchTouchEvent", { type: "touchEnd", touchPoints: [] });
}
async function dragPerformance(page, context) {
  await page.evaluate(() => {
    document.documentElement.dataset.portalTheme = "liquid-glass";
    for (let i = 0; i < 40; i++) {
      const el = document.createElement("div");
      el.dataset.portalInboxAvoid = "";
      el.style.cssText = `position:fixed;left:${i * 12}px;top:100px;width:8px;height:80px`;
      document.body.append(el);
    }
  });
  await page.waitForTimeout(100);
  const measures = [];
  for (const trigger of [mailbox, todo, assistant]) {
    await page.mouse.move(500, 20);
    const b = await box(page, trigger);
    await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
    await page.mouse.down();
    const before = await preference(page);
    const stats = await page.evaluate(async ({trigger, x, y}) => {
      const el = document.querySelector(trigger), dock = el.closest('[data-portal-agent-inbox]');
      let reads = 0, clearanceWrites = 0, styleChanges = 0;
      const measure = Element.prototype.getBoundingClientRect;
      const set = CSSStyleDeclaration.prototype.setProperty;
      Element.prototype.getBoundingClientRect = function(...args) { reads++; return measure.apply(this, args); };
      CSSStyleDeclaration.prototype.setProperty = function(name, ...args) {
        if (this === document.documentElement.style && name.startsWith('--portal-floating-')) clearanceWrites++;
        return set.call(this, name, ...args);
      };
      const observer = new MutationObserver(records => styleChanges += records.length);
      observer.observe(dock, { attributes: true, attributeFilter: ['style'] });
      try {
        for (let i = 1; i <= 200; i++) el.dispatchEvent(new PointerEvent('pointermove', {
          bubbles: true, cancelable: true, pointerId: 1, pointerType: 'mouse',
          clientX: x - i * 2, clientY: y - i / 2,
        }));
        await new Promise(requestAnimationFrame);
        await Promise.resolve();
        return { reads, clearanceWrites, styleChanges,
          transform: dock.style.transform,
          backdrop: getComputedStyle(dock, '::before').backdropFilter };
      } finally {
        observer.disconnect(); Element.prototype.getBoundingClientRect = measure;
        CSSStyleDeclaration.prototype.setProperty = set;
      }
    }, {trigger, x: b.x + b.width / 2, y: b.y + b.height / 2});
    measures.push(stats);
    assert.equal(stats.reads, 0, 'pointer burst must not force layout measurements');
    assert.equal(stats.clearanceWrites, 0, 'drag must not invalidate page clearance');
    assert.equal(stats.styleChanges, 1, '200 input events coalesce into one visual update');
    assert.match(stats.transform, /^translate3d/);
    assert.equal(stats.backdrop, 'none', 'moving glass does not resample the page');
    await page.locator(trigger).dispatchEvent('pointercancel', {pointerId: 1, pointerType: 'mouse'});
    await page.mouse.up();
    assert.deepEqual(await preference(page), before, 'cancellation preserves saved placement');
    assert.equal(await page.locator(rootSelector).evaluate(el => el.style.transform), '');
    await page.waitForTimeout(420);
  }
  // Release before RAF: final pointer position, not the last painted frame, wins.
  await page.mouse.move(500, 20);
  let b = await box(page, mailbox);
  await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
  await page.mouse.down();
  await page.evaluate(selector => {
    const el = document.querySelector(selector);
    for (const type of ['pointermove', 'pointerup']) el.dispatchEvent(new PointerEvent(type, {
      bubbles: true, cancelable: true, pointerId: 1, pointerType: 'mouse', clientX: 20, clientY: 270,
    }));
  }, mailbox);
  await page.mouse.up();
  assert.equal((await preference(page)).dockSide, 'left');
  assert.equal(await page.locator(rootSelector).getAttribute('data-expanded'), 'false');
  await page.waitForTimeout(420);
  await drag(page, assistant, 1080, 330);
  assert.equal((await preference(page)).dockSide, 'right');
  await screenshot(page, 'glass-drag-restored');
  // A viewport change and remount must cancel any pending motion.
  await page.mouse.move(500, 20);
  b = await box(page, todo);
  await page.mouse.move(b.x + b.width / 2, b.y + b.height / 2);
  await page.mouse.down();
  await page.mouse.move(600, 200);
  await page.setViewportSize({width: 625, height: 780});
  await page.mouse.up();
  assert.equal(await page.locator(rootSelector).getAttribute('data-dragging'), null);
  assert.equal(await page.locator(rootSelector).evaluate(el => el.style.transform), '');
  await page.evaluate(() => { PortalAgentInbox.destroy(); PortalAgentInbox.mount(); });
  await page.waitForSelector(assistant);
  await page.waitForTimeout(50);
  assert.equal(await page.locator(rootSelector).evaluate(el => el.style.transform), '');
  const mobile = await context.browser().newContext({viewport: {width: 390, height: 844}, hasTouch: true, isMobile: true});
  try {
    const touchPage = await mobile.newPage();
    touchPage.on('pageerror', e => errors.push(e.message));
    await touchPage.goto(page.url());
    await touchPage.waitForSelector(assistant);
    await touchPage.evaluate(() => document.documentElement.dataset.portalTheme = 'liquid-glass');
    await touch(touchPage, await mobile.newCDPSession(touchPage), mailbox, {x: 14, y: 300});
    assert.equal((await preference(touchPage)).dockSide, 'left');
    assert.equal(await touchPage.locator(rootSelector).getAttribute('data-expanded'), 'false');
  } finally { await mobile.close(); }
  assert.deepEqual(errors, []);
  console.log(JSON.stringify({case: 'drag-performance', measures, checks: ['cancel', 'latest release', 'both edges', 'resize', 'remount', 'touch']}));
}

async function glassHover(page) {
  await page.evaluate(() => { document.documentElement.dataset.portalTheme = "liquid-glass"; });
  for (const width of [1100, 720]) {
    await page.setViewportSize({ width, height: 900 });
    for (const side of ["right", "left"]) {
      for (const verticalRatio of [0, 1]) {
        await page.mouse.move(width / 2, 20);
        await page.evaluate(({side, verticalRatio}) => {
          PortalAgentInbox.destroy();
          PortalState.replace("agent-inbox", "device", {dockSide: side, verticalRatio});
          PortalAgentInbox.mount();
        }, {side, verticalRatio});
        await page.waitForSelector(assistant);
        await page.waitForFunction(side => document.querySelector('[data-portal-agent-inbox]').dataset.dockSide === side, side);
        for (const trigger of [mailbox, todo, assistant]) {
          const name = await page.locator(trigger).getAttribute("data-inbox-trigger");
          const panel = `[data-inbox-panel="${name}"]`;
          await page.locator(trigger).hover();
          await visiblePanel(page, panel);
          const dock = await box(page), flyout = await box(page, panel), button = await box(page, trigger);
          const left = side === "right" ? flyout.x + flyout.width : dock.x + dock.width;
          const right = side === "right" ? dock.x : flyout.x;
          assert.ok(right - left >= 9, "the visible glass spacing is preserved");
          const x = (left + right) / 2, y = button.y + button.height / 2;
          await page.mouse.move(x, y, {steps: 6});
          await page.waitForTimeout(250);
          assert.equal(await page.locator(rootSelector).getAttribute("data-expanded"), "true",
            `${width}px ${side} ${verticalRatio} ${name}: pausing in gap keeps panel open`);
          assert.ok(await page.evaluate(({x,y}) => document.querySelector('[data-portal-agent-inbox]')
            .contains(document.elementFromPoint(x,y)), {x,y}), "gap belongs to dock hit area");
          await page.mouse.move(side === "right" ? flyout.x + flyout.width - 24 : flyout.x + 24, y, {steps: 6});
          assert.equal(await page.locator(trigger).getAttribute("aria-expanded"), "true");
          await page.mouse.move(x, y, {steps: 6});
          await page.waitForTimeout(250);
          assert.equal(await page.locator(trigger).getAttribute("aria-expanded"), "true", "return across gap stays open");
          if (width === 1100 && verticalRatio === 1 && name === "mailbox") await screenshot(page, `glass-${side}-gap`);
          await page.mouse.move(button.x + button.width / 2, y, {steps: 6});
          await page.mouse.move(width / 2, 20);
          await page.waitForFunction(() => document.querySelector('[data-portal-agent-inbox]').dataset.expanded === "false");
          assert.equal(await page.evaluate(({x,y}) => document.querySelector('[data-portal-agent-inbox]')
            .contains(document.elementFromPoint(x,y)), {x,y}), false, "closed bridge does not capture page input");
        }
      }
    }
  }
  assert.deepEqual(errors, [], "no browser errors");
  console.log(JSON.stringify({status:"passed",checks:["glass gap pause and crossing in both directions", "all three panels", "both dock sides and vertical placements", "wide and narrow desktop", "outside closes and collapsed gap releases hit area"],screenshots:saved}));
}
(async () => {
  try {
    await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
    browser = await chromium.launch({ headless: true });
    const context = await browser.newContext({ viewport: { width: 1100, height: 760 }, deviceScaleFactor: 2 });
    context.on("page", page => page.on("pageerror", error => { errors.push(error.message); console.error(error.message); }));
    let page = await context.newPage();
    page.setDefaultTimeout(8000);
    const origin = `http://127.0.0.1:${server.address().port}`;
    await page.goto(origin);
    await page.waitForSelector(assistant);
    if (process.env.DOCKING_CASE === "drag-performance") { await dragPerformance(page, context); return; }
    if (process.env.DOCKING_CASE === "glass-hover") { await glassHover(page); return; }
    // A legacy record contains no side, and unrelated fields must survive.
    await page.evaluate(() => {
      PortalAgentInbox.destroy();
      PortalState.replace("agent-inbox", "device", { verticalRatio: 0.4, section: "todo", retained: "legacy" });
      PortalAgentInbox.mount();
    });
    await settled(page, "right");
    assert.equal((await box(page)).height, 132, "three desktop entries share the dock");
    assert.equal(await page.locator('[data-inbox-trigger]:visible').count(), 3);
    const colors = await page.evaluate(() => Object.fromEntries(['mailbox','todo','assistant'].map(name =>
      [name, getComputedStyle(document.querySelector('[data-inbox-trigger="'+name+'"]')).backgroundColor])));
    assert.notEqual(colors.todo, colors.mailbox, 'middle entry has a distinct background');
    assert.notEqual(colors.todo, colors.assistant, 'middle entry remains distinguishable from assistant');
    await drag(page, mailbox, 16, 300);
    await settled(page, "left");
    assert.equal((await preference(page)).retained, "legacy");
    assert.equal((await preference(page)).section, "todo");
    await screenshot(page, "left-docked");
    await page.waitForTimeout(420);
    await page.locator(mailbox).hover();
    await visiblePanel(page, '[data-inbox-panel="mailbox"]');
    assert.equal(await page.locator('[data-inbox-panel="mailbox"] [data-mailbox-todos]').count(), 0);
    assert.equal(await page.locator('[data-agent-inbox-filter]').count(), 0);
    await screenshot(page, "left-mailbox-open");
    await page.locator(todo).hover();
    await visiblePanel(page, '[data-inbox-panel="todo"]');
    assert.equal(await page.locator(mailbox).getAttribute("aria-expanded"), "false");
    await page.waitForSelector('[data-mailbox-todo-id="todo_fixture"]');
    const mailboxCount = await page.locator(`${mailbox} [data-agent-conversation-count]`).textContent();
    const todoCount = `${todo} [data-agent-todo-count]`;
    assert.equal(await page.locator(todoCount).textContent(), "1");
    const completedGroup = page.locator('[data-mailbox-todo-completed="2026-11-12"]');
    const day = page.locator('[data-mailbox-todo-day="2026-11-12"]');
    const yesterday = page.locator('[data-mailbox-todo-day="2026-11-11"]');
    assert.equal(await yesterday.locator(':scope > summary small').textContent(), '1/1');
    assert.equal(await yesterday.evaluate(group => group.open), false, 'the date itself folds when all tasks are complete');
    assert.equal(await day.locator(':scope > summary small').textContent(), '1/2');
    assert.equal(await day.evaluate(group => group.open), true);
    assert.equal(await completedGroup.getAttribute('open'), null, 'completed starts collapsed');
    assert.equal(await page.locator('[data-mailbox-todo-id="todo_done"]').isVisible(), false);
    assert.equal(await page.locator('[data-mailbox-todo-id="todo_yesterday"]').isVisible(), false, 'all-completed day is also folded');
    assert.equal(await page.locator('[data-mailbox-todo-pending] [data-mailbox-todo-id="todo_fixture"]').isVisible(), true);
    const badgeColors = await page.evaluate(() => ['[data-agent-todo-count]', '[data-agent-conversation-count]']
      .map(selector => getComputedStyle(document.querySelector(selector)).backgroundColor));
    assert.notEqual(badgeColors[0], badgeColors[1], 'pending badge does not use Mailbox red');
    const beforeFold = await page.evaluate(() => fixtureCalls.length);
    await completedGroup.locator('summary').click();
    await page.waitForSelector('[data-mailbox-todo-id="todo_done"]');
    await completedGroup.locator('summary').click();
    await page.waitForSelector('[data-mailbox-todo-id="todo_done"]', { state: 'hidden' });
    assert.equal(await page.evaluate(() => fixtureCalls.length), beforeFold, 'folding is local UI state, not a data mutation');
    await page.locator('[data-agent-todo-refresh]').click();
    assert.notEqual(await day.getAttribute('open'), null, 'nested toggle does not close the date group');
    await page.evaluate(() => { fixtureCompletionFailure = true; });
    await page.locator('[data-mailbox-todo-id="todo_fixture"] [data-mailbox-todo-check]').click();
    await page.waitForSelector('[data-mailbox-todo-error]:visible');
    assert.equal(await page.locator('[data-mailbox-todo-id="todo_fixture"] [data-mailbox-todo-check]').isChecked(), false);
    assert.equal(await page.locator('[data-mailbox-todo-id="todo_fixture"]').isVisible(), true, 'failed completion stays outside the fold');
    await page.evaluate(() => { fixtureCompletionFailure = false; });
    const lastPending = page.locator('[data-mailbox-todo-id="todo_fixture"] [data-mailbox-todo-check]');
    await lastPending.click();
    await day.locator(':scope > summary small', {hasText: '2/2'}).waitFor();
    assert.equal(await day.evaluate(group => group.open), false, 'completing the last task folds the date');
    await day.locator(':scope > summary').click();
    await page.locator('[data-agent-todo-refresh]').click();
    await completedGroup.locator('summary').click();
    await lastPending.click();
    await page.waitForSelector('[data-mailbox-todo-pending] [data-mailbox-todo-id="todo_fixture"]');
    assert.equal(await day.locator(':scope > summary small').textContent(), '1/2');
    await completedGroup.locator('summary').click();
    await page.locator('[data-mailbox-todo-text]').fill('验证独立 To Do 入口'.repeat(12));
    await page.locator('[data-mailbox-todo-date]').fill('2026-11-12');
    await page.locator('[data-mailbox-todo-save]').click();
    const created = page.locator('[data-mailbox-todo-id="todo_created"]');
    await created.waitFor();
    assert.equal(await day.locator(':scope > summary small').textContent(), '1/3');
    assert.equal(await created.locator('[data-mailbox-todo-content]').innerText(), '验证独立 To Do 入口'.repeat(12));
    await created.locator('[data-mailbox-todo-content]').click();
    await created.locator('[data-mailbox-todo-editor]').fill('独立入口已验证'.repeat(21));
    // Switching entries saves the edit through the original shared component.
    await page.locator(mailbox).hover();
    await page.waitForFunction(() => fixtureTodos.find(item => item.todo_id === 'todo_created')?.text === '独立入口已验证'.repeat(21));
    await page.locator(todo).hover();
    await visiblePanel(page, '[data-inbox-panel="todo"]');
    await created.locator('[data-mailbox-todo-check]').check();
    await page.waitForFunction(() => fixtureTodos.find(item => item.todo_id === 'todo_created')?.completed);
    await created.waitFor({ state: 'hidden' });
    assert.equal(await page.locator(todoCount).textContent(), "1");
    assert.equal(await page.locator(`${mailbox} [data-agent-conversation-count]`).textContent(), mailboxCount, "todo does not change Mailbox unread count");
    await screenshot(page, "left-todo-open");
    await completedGroup.locator('summary').click();
    await created.waitFor();
    await page.locator('[data-agent-todo-refresh]').click();
    assert.notEqual(await completedGroup.getAttribute('open'), null, 'refresh retains expanded completed section');
    await screenshot(page, 'completed-expanded');
    await created.locator('[data-mailbox-todo-check]').uncheck();
    await page.waitForFunction(() => document.querySelector('[data-mailbox-todo-pending] [data-mailbox-todo-id="todo_created"]'));
    assert.equal(await created.isVisible(), true, 'reopened task returns to pending list');
    const moveRow = async target => {
      const grip = await created.locator('[data-mailbox-todo-grip]').boundingBox();
      await page.mouse.move(grip.x + grip.width / 2, grip.y + grip.height / 2);
      await page.mouse.down();
      await page.mouse.move(target.x, target.y, { steps: 10 });
      await page.mouse.up();
    };
    const firstRow = await page.locator('[data-mailbox-todo-id="todo_fixture"]').boundingBox();
    await moveRow({ x: firstRow.x + 40, y: firstRow.y + 2 });
    await page.waitForFunction(() => document.querySelector('[data-mailbox-todo-pending]').firstElementChild?.dataset.mailboxTodoId === 'todo_created');
    await completedGroup.locator('summary').click();
    const folded = await completedGroup.locator('summary').boundingBox();
    await moveRow({ x: folded.x + 40, y: folded.y + folded.height / 2 });
    await page.waitForFunction(() => fixtureCalls.filter(call => call.name === 'UpdateResource' && call.args.changes.order).length === 2);
    assert.equal(await page.evaluate(() => fixtureCalls.filter(call => call.name === 'UpdateResource' && call.args.changes.order).at(-1).args.changes.order.after_id), 'todo_fixture', 'drop near a folded section uses visible pending row');
    await created.locator('[data-mailbox-todo-action="delete"]').click();
    await created.waitFor({ state: 'detached' });
    await page.evaluate(() => { fixtureTodoFailure = true; });
    await page.locator('[data-agent-todo-refresh]').click();
    await page.waitForSelector('[data-mailbox-todo-error]:visible');
    await page.locator(mailbox).hover();
    await visiblePanel(page, '[data-inbox-panel="mailbox"]');
    assert.equal(await page.locator('[data-mailbox-todo-error]').isVisible(), false);
    await page.evaluate(() => { fixtureTodoFailure = false; });
    await page.locator(todo).hover();
    await visiblePanel(page, '[data-inbox-panel="todo"]');
    await page.locator('[data-agent-todo-refresh]').click();
    await page.waitForSelector('[data-mailbox-todo-error]', { state: 'hidden' });
    const requests = await page.evaluate(() => fixtureCalls);
    assert.ok(requests.some(call => call.name === 'SearchResources' && call.args.cursor === '1'));
    assert.ok(requests.filter(call => call.name === 'RegisterResource').every(call => call.args.fields.user_id === 'docking-fixture'));
    assert.ok(requests.filter(call => call.name === 'UpdateResource').every(call => Number.isInteger(call.options.expectedVersion)));
    const padding = await page.locator(".wallWorkspaceView").evaluate(el => [getComputedStyle(el).paddingLeft, getComputedStyle(el).paddingRight]);
    assert.deepEqual(padding, ["50px", "0px"]);
    await page.locator(assistant).hover();
    await visiblePanel(page, ".portalPersonalAssistantPanel");
    assert.equal(await page.locator(mailbox).getAttribute("aria-expanded"), "false");
    await drag(page, assistant, 1095, 320);
    await settled(page, "right");
    await screenshot(page, "right-docked");
    const beforeCancel = await preference(page);
    const b = await box(page, mailbox);
    await page.mouse.move(b.x + 15, b.y + 15); await page.mouse.down();
    await page.mouse.move(200, 500);
    await page.locator(mailbox).dispatchEvent("pointercancel", { pointerId: 1, pointerType: "mouse" });
    await page.mouse.up();
    await settled(page, "right");
    assert.deepEqual(await preference(page), beforeCancel, "cancelled drag does not persist partial coordinates");
    await drag(page, todo, 10, 300);
    const leftPreference = await preference(page);
    await page.reload(); await settled(page, "left");
    assert.deepEqual(await preference(page), leftPreference, "same storage contract restores after reload");
    await page.setViewportSize({ width: 780, height: 400 }); await settled(page, "left");
    await drag(page, mailbox, -80, 900);
    await settled(page, "left");
    await page.evaluate(() => { const obstacle = document.createElement("div"); obstacle.className = "composer"; document.body.append(obstacle); });
    await page.waitForFunction(() => document.querySelector('[data-portal-agent-inbox]').getBoundingClientRect().bottom <= document.querySelector('.composer').getBoundingClientRect().top - 7);
    await page.locator(".composer").evaluate(el => el.remove());
    const phone = await browser.newContext({ viewport: { width: 320, height: 568 }, isMobile: true, hasTouch: true,
      storageState: await context.storageState() });
    phone.on("page", page => page.on("pageerror", error => errors.push(error.message)));
    page = await phone.newPage(); page.setDefaultTimeout(8000);
    await page.goto(origin); await settled(page, "left");
    await page.waitForTimeout(420);
    const cdp = await phone.newCDPSession(page);
    await touch(page, cdp, mailbox);
    await visiblePanel(page, '[data-inbox-panel="mailbox"]');
    await screenshot(page, "narrow-mailbox-open");
    await touch(page, cdp, "[data-agent-inbox-mobile-close]");
    assert.equal(await page.locator(rootSelector).getAttribute("data-expanded"), "false");
    assert.equal((await box(page)).height, 120, "three narrow-screen entries");
    await touch(page, cdp, todo);
    await visiblePanel(page, '[data-inbox-panel="todo"]');
    await page.locator('[data-mailbox-todo-text]').fill('触屏待办');
    await page.locator('[data-mailbox-todo-save]').tap();
    await page.waitForSelector('[data-mailbox-todo-id="todo_created"]');
    const phoneCompleted = page.locator('[data-mailbox-todo-completed="2026-11-12"]');
    await phoneCompleted.locator('summary').tap();
    await page.waitForSelector('[data-mailbox-todo-id="todo_done"]');
    await phoneCompleted.locator('summary').tap();
    await page.waitForSelector('[data-mailbox-todo-id="todo_done"]', { state: 'hidden' });
    await screenshot(page, "narrow-todo-open");
    await touch(page, cdp, '[data-agent-inbox-mobile-close]');
    assert.equal(await page.locator(rootSelector).getAttribute('data-expanded'), 'false');
    await touch(page, cdp, assistant, { x: 310, y: 240 });
    await settled(page, "right");
    assert.equal(await page.locator(rootSelector).getAttribute("data-expanded"), "false");
    await page.waitForTimeout(420);
    await touch(page, cdp, assistant);
    await visiblePanel(page, ".portalPersonalAssistantPanel");
    await touch(page, cdp, "[data-agent-inbox-mobile-close]");
    await page.evaluate(() => { window.fixtureTarget = null; dispatchEvent(new Event("focus")); });
    await page.waitForFunction(() => document.querySelector('[data-portal-agent-inbox]').dataset.hasAssistant === "false");
    assert.equal((await box(page)).height, 80, "Mailbox and To Do remain without an assistant");
    await touch(page, cdp, todo, { x: 0, y: 200 }); await settled(page, "left");
    await page.evaluate(() => { PortalAgentInbox.destroy(); PortalAgentInbox.mount(); });
    await settled(page, "left");
    assert.equal(await page.locator(rootSelector).count(), 1);
    assert.deepEqual(errors, [], "no browser errors");
    console.log(JSON.stringify({ status: "passed", browser: "Chromium", isolated: true, formal_tau: false,
      checks: ["three triggers drag as a group to either edge", "legacy preferences and reload", "cancel rollback", "drag/click separation", "inward mutually exclusive panels", "independent To Do create/edit/complete/delete and unread isolation", "per-day completed folding and reopening", "row sorting ignores folded rows", "completion failure rollback", "distinct middle entry and subdued badge", "Todo failure and recovery", "responsive clamp and obstacle avoidance", "touch todo creation/folding and mobile close", "optional assistant and remount", "Wall clearance", "2x pixel density"], screenshots: saved }));
  } finally {
    await browser?.close();
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
