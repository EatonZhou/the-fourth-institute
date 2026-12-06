'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const { fixtureScript } = require('../../support/native_fixture_modules.cjs');

// One Chromium instance, sequential pages; complete production host/SDK/Workbench.
// All HTTP is a loopback fixture. No live API, chat, model, or business operations.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const crypto = require('node:crypto');
const { chromium } = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const repo = path.resolve(__dirname, '../../..');
const staticRoot = path.join(repo, 'management_portal/static');
const { portalWorkbenchScripts } = require('./portal_workbench_scripts.cjs');
const { PORTAL_COMPONENTS_STYLES } = require('./portal_components_styles.cjs');
const modules = ['portal_text.js', 'portal_state.js', 'portal_i18n.js', 'portal_api.js', 'portal_instruction_client.js', 'portal_ui.js', 'portal_ui_primitives.js',
  'portal_command_registry.js', 'portal_editor_open_service.js', 'portal_workbench_context.js', ...portalWorkbenchScripts(staticRoot),
  'portal_projections.mjs', 'projection_host.mjs'];
const styles = ['portal_design_system.css', ...PORTAL_COMPONENTS_STYLES.map(name => `${name}.css`), 'portal_workbench.css', 'workbench_studio.css', 'projection_host.css'];
const hash = bytes => crypto.createHash('sha256').update(bytes).digest('hex');
const hostPath = process.env.PROJECTION_HOST_SOURCE || path.join(staticRoot, 'projection_host.mjs');
const hostText = fs.readFileSync(hostPath, 'utf8');
// A native module is served as one classic bundle in the page's script order.
const hostSource = require('esbuild').buildSync({ stdin: { contents: hostText,
  resolveDir: staticRoot, sourcefile: 'projection_host.mjs' }, bundle: true, format: 'iife', write: false,
  external: ['/static/*'] }).outputFiles[0].text;
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
const measureOnly = process.argv.includes('--measure');
let scenario, origin;
const reports = [];
function fixture(options = {}) {
  const files = {};
  for (const region of ['architecture', 'progress', 'evolution']) {
    const count = options.many && region === 'architecture' ? 8 : 1;
    files[region + '.html'] = '<!doctype html><html><head>' +
      `<link rel="stylesheet" href="./${region}.css"><style>body{--cascade:final}</style></head><body>` +
      '<input id="draft" value="preserved">' + Array.from({ length: count }, (_, i) =>
        `<script ${i === count - 1 ? 'type="module"' : ''} src="./${region}-${i}.js"></script>`).join('') + '</body></html>';
    files[region + '.css'] = 'body{--cascade:first}';
    for (let i = 0; i < count; i++) files[`${region}-${i}.js`] =
      `window.order=(window.order||[]);window.order.push(${i});` + (i === count - 1 ?
        `Projection.context().then(context=>parent.parent.postMessage({fixture:'loaded',region:${JSON.stringify(region)},order:window.order,visible:context.visible},'*'));` : '');
  }
  const build = { status: 'ready', artifact_hash: hash(JSON.stringify(files)), entries: {}, files: {} };
  for (const region of ['architecture', 'progress', 'evolution']) build.entries[region] = region + '.html';
  for (const [name, content] of Object.entries(files)) build.files[name] = { sha256: hash(content), size: Buffer.byteLength(content) };
  return { options, files, calls: [], pending: 0, peak: 0,
    app: { workbench_id: 'workbench_111111111111', revision: 56, published_revision: 56, title: 'Loading fixture', bindings: {},
      application_build: build, manifest: { schema: 'tfi.projection', sidebar:
        ['architecture', 'progress', 'evolution'].map(id => ({ id, title: id, source: 'package:' + id })), context: [] } } };
}
const server = http.createServer(async (req, res) => {
  const s = scenario, url = new URL(req.url, 'http://fixture');
  const started = performance.now();
  const call = { path: url.pathname, query: url.search, method: req.method, started };
  s.calls.push(call);
  let body, type = 'text/plain', status = 200, delay = 0;
  if (url.pathname === '/') {
    type = 'text/html'; body = '<!doctype html><html><head><meta charset="utf-8">' +
      (s.options.embedded || s.options.pages ? styles.map(name => `<link rel="stylesheet" href="/static/${name}">`).join('') : '') + '</head><body><main id="root"></main>' +
      modules.map(name => `<script src="/static/${name}"></script>`).join('') + '</body></html>';
  } else if (url.pathname.startsWith('/static/')) {
    const name = url.pathname.slice(8);
    if (![...modules, 'projection_sdk.js', ...styles].includes(name)) { status = 404; body = 'unknown static'; }
    else { body = name === 'projection_host.mjs' ? hostSource : name.endsWith('.mjs') ? fixtureScript(fixtureStaticPath(name)) : fs.readFileSync(fixtureStaticPath(name)); type = name.endsWith('.css') ? 'text/css' : 'text/javascript'; }
    if (name === 'projection_sdk.js' || name.endsWith('.css')) delay = s.options.delays ? 120 : 0;
  } else if (url.pathname === '/api/instructions/execute') {
    let input = ''; for await (const chunk of req) input += chunk;
    const {instruction, arguments: args} = JSON.parse(input);
    call.instruction = instruction;
    let result;
    if (instruction === 'GetWorkbenchDefinition') {
      result = s.app;
      if (s.options.delays) delay = 120;
    }
    else if (instruction === 'GetWorkbenchFacade' && s.target) result = s.target;
    else if (instruction === 'ResolveWorkbenchObject') result = args.object;
    else if (instruction === 'ObserveWorkbenchReferences') {
      result = {references: args.refs.map(ref => ({ref, version: 1})), observed_at: '2026-10-26T00:00:00Z'};
    } else {
      status = 404;
    }
    type = 'application/json';
    body = JSON.stringify(status === 200 ? {status: 'committed', result}
      : {error: {code: instruction === 'GetWorkbenchFacade' ? 'projection.resident_unbound' : 'instruction.unknown', message: instruction}});
  }
  else if (url.pathname === '/api/workbenches/resource') {
    body = JSON.stringify({ readable: true, title: 'Fixture resource', resource_type: 'decision', portal_url: '/r/decision_111111111111' }); type = 'application/json';
  }
  else if (url.pathname.startsWith('/api/workbenches/assets/')) {
    const prefix = `/api/workbenches/assets/${s.app.workbench_id}/${s.app.revision}/${s.app.application_build.artifact_hash}/`;
    assert.ok(url.pathname.startsWith(prefix), 'exact revision/hash URL');
    const name = url.pathname.slice(prefix.length);
    body = s.files[name]; assert.notEqual(body, undefined, 'only indexed assets requested');
    type = name.endsWith('.html') ? 'text/html' : name.endsWith('.css') ? 'text/css' : 'text/javascript';
    delay = s.options.delays ? (name.endsWith('.html') ? 40 : 160) : 10;
    if (name.startsWith(s.options.slow || 'NO-SLOW')) delay = 550;
    if (name === s.options.deny) { status = 403; body = 'Denied fixture asset'; }
    s.pending++; s.peak = Math.max(s.peak, s.pending);
    call.asset = true;
  } else { body = 'Unexpected request'; status = 404; call.unexpected = true; }
  await sleep(delay);
  call.finished = performance.now(); call.status = status; call.bytes = Buffer.byteLength(body || '');
  if (call.asset) s.pending--;
  res.writeHead(status, { 'Content-Type': type, 'Cache-Control': 'no-store' }); res.end(body);
});
async function pageFor(browser, options = {}, name) {
  scenario = fixture(options);
  const context = await browser.newContext();
  const page = await context.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route('**/*', route => route.request().url().startsWith(origin + '/') ? route.continue() : route.abort());
  // This fixture's accessible-name assertions exercise the Chinese interface.
  await page.addInitScript(() => { window.__PORTAL_LANGUAGE__ = 'zh-CN'; });
  await page.goto(origin);
  await page.evaluate(() => {
    window.PortalIdentity = { username: () => 'host-loading-fixture' };
    window.loaded = []; window.panelReady = {}; window.createdFrames = 0;
    addEventListener('message', event => { if (event.data?.fixture === 'loaded') loaded.push({ ...event.data, at: performance.now() }); });
    new MutationObserver(records => { for (const r of records) for (const node of r.addedNodes) if (node.nodeName === 'IFRAME') createdFrames++; }).observe(document.getElementById('root'), { childList: true, subtree: true });
    window.start = (options = {}) => {
      window.started = performance.now(); window.settled = false;
      window.abort = new AbortController();
      window.openPromise = PortalProjectionHost.open(document.getElementById('root'), 'workbench_111111111111', {
        signal: abort.signal, ...options, onMounted: controller => { window.controller = controller; window.mountedAt = performance.now(); for (const id of ['architecture', 'progress', 'evolution']) (controller.getPanel?.(id) || controller.workbench.getPanel(id))?.ready.then(() => { panelReady[id] = performance.now(); }, () => {}); },
      }).then(result => { window.openResult = result; window.openedAt = performance.now(); window.settled = true; }, error => {
        window.openError = { code: error.code, message: error.message }; window.settled = true;
      });
    };
  });
  const s = scenario;
  return { page, s, async close() {
    await page.evaluate(() => { window.abort?.abort(); window.controller?.destroy(); window.embedded?.destroy(); });
    await page.waitForTimeout(30);
    assert.deepEqual(errors, [], 'no unhandled errors');
    reports.push({ name, options, peakAssetRequests: s.peak, calls: s.calls });
    await context.close();
    // Complete old server requests before the next sequential case.
    while (s.pending) await sleep(10);
  } };
}
async function typography(browser) {
  const mode = process.env.PROJECTION_TYPOGRAPHY_MODE || 'package';
  const h = await pageFor(browser, { embedded: true }, `typography-${mode}`);
  const markup = '<p id="regular">统一中文 English</p><strong id="bold">统一加粗 Bold</strong>' +
    '<header class="paneHead"><h2 id="heading">标题 Title</h2><button class="portalButton" id="button">保存 Save</button></header>' +
    '<header class="paneHead"><div class="paneTitle" id="title">标题 Title</div></header>' +
    '<pre id="code" style="font-family:ui-monospace,monospace">const x = 1</pre>' +
    '<section class="arch-app" id="arch">架构 Architecture</section><section class="progressRegion" id="progress">进展 Progress</section><section class="evolutionApp" id="evolution">演化 Evolution</section>';
  const appRoot = path.resolve(__dirname, "../../../management_portal/workbench/development_app");
  const css = ['src/architecture/ui.css', 'src/progress/styles.css', 'src/evolution/style.css'].map(p => fs.readFileSync(path.join(appRoot, p), 'utf8')).join('\n');
  try {
    if (mode === 'package') {
      h.s.files['architecture.html'] = '<!doctype html><html><head><link rel="stylesheet" href="./architecture.css"></head><body>' + markup + '</body></html>';
      h.s.files['architecture.css'] = css;
    } else {
      delete h.s.app.manifest; delete h.s.app.application_build;
      h.s.app.html = '<style>' + css + '</style>' + markup;
    }
    await h.page.evaluate(() => {
      start();
      window.firstShell = document.querySelector('.projectionWorkbenchShell');
      if (!firstShell?.querySelector('.projectionWorkbenchRoot[aria-busy=true] .paneTitle'))
        throw Error('Missing destination frame before the definition read');
    });
    await h.page.waitForFunction(() => settled);
    assert.equal(await h.page.evaluate(() => document.querySelector('.projectionWorkbenchShell') === firstShell), true);
    assert.equal(await h.page.evaluate(() => window.openError), undefined);
    let frame;
    for (const candidate of h.page.frames()) if (await candidate.locator('#regular').count()) { frame = candidate; break; }
    assert.ok(frame, 'host mounted a real sandbox');
    const inspect = () => frame.evaluate(async () => {
      await document.fonts.ready;
      const styles = Object.fromEntries(['regular','bold','heading','title','button','code','arch','progress','evolution'].map(id => {
        const s = getComputedStyle(document.getElementById(id));
        return [id, {family:s.fontFamily, weight:s.fontWeight, size:s.fontSize, line:s.lineHeight}];
      }));
      return {styles, policy:document.querySelector('meta[http-equiv="Content-Security-Policy"]').content,
        faces: Array.from(document.fonts, f => ({family:f.family, weight:f.weight, status:f.status}))};
    });
    const initial = await inspect(); reports.push({ name:'typography', mode, ...initial });
    const expected = await h.page.evaluate(() => getComputedStyle(document.body).fontFamily);
    for (const id of ['regular','bold','heading','title','button','arch','progress','evolution']) assert.equal(initial.styles[id].family, expected, `${mode}/${id} must consume shared font`);
    for (const id of ['heading','title']) assert.deepEqual(initial.styles[id], {family:expected, weight:'800', size:'13px', line:'18px'}, 'pane heading metrics');
    assert.match(initial.styles.code.family, /monospace/);
    assert.ok(initial.faces.some(f => f.family === 'Portal Simplified Chinese' && f.weight === '600 900' && f.status === 'loaded'), 'local CJK bold face loads inside sandbox without network permissions');
    assert.match(initial.policy, /connect-src 'none'/); assert.doesNotMatch(initial.policy, /font-src/);
    await h.page.evaluate(() => document.documentElement.style.setProperty('--portal-font', 'serif'));
    await frame.waitForFunction(() => getComputedStyle(document.getElementById('regular')).fontFamily === 'serif');
    const updated = await inspect();
    for (const id of ['regular','heading','button','arch','progress','evolution']) assert.equal(updated.styles[id].family, 'serif', `${id} follows host token update`);
    assert.match(updated.styles.code.family, /monospace/);
  } finally { await h.close(); }
}
async function timing(browser) {
  const h = await pageFor(browser, { delays: true, slow: 'evolution' }, 'cold-open');
  try {
    await h.page.evaluate(() => start());
    await h.page.waitForFunction(() => settled);
    assert.equal(await h.page.evaluate(() => window.openError), undefined);
    await h.page.waitForFunction(() => loaded.length === 3);
    const marks = await h.page.evaluate(() => ({ openedMs: openedAt - started, shellMs: mountedAt - started, readyMs: Object.fromEntries(Object.entries(panelReady).map(([k,v])=>[k,v-started])), loaded: loaded.map(x => ({ ...x, at: x.at - started })) }));
    h.s.marks = marks;
    reports.push({ name: 'timings', ...marks });
    const calls = h.s.calls;
    const a = suffix => calls.find(x => x.path.endsWith(suffix));
    const comparison = { scriptCssOverlap: a('architecture.css').started < a('architecture-0.js').finished,
      entrySharedOverlap: a('architecture.html').started < a('projection_sdk.js').finished,
      opensBeforeHiddenReady: marks.openedMs < marks.readyMs.evolution };
    reports.push({ name: 'overlap', ...comparison });
    if (!measureOnly) assert.deepEqual(comparison, { scriptCssOverlap: true, entrySharedOverlap: true, opensBeforeHiddenReady: true });
  } finally { await h.close(); }
}
async function contracts(browser) {
  let h;
  if (!process.argv.includes('--lifecycle-only')) {
  h = await pageFor(browser, { many: true }, 'order-csp-visibility');
  try {
    await h.page.evaluate(() => start());
    await h.page.waitForFunction(() => loaded.length === 3 && settled, null, { timeout: 5000 });
    const result = await h.page.evaluate(async () => {
      const runtime = controller.workbench.getPanel('architecture');
      const outer = runtime.root.querySelector('iframe'); const inner = outer.contentDocument.querySelector('iframe');
      const before = inner.contentWindow;
      controller.workbench.focusPanel('progress'); controller.workbench.focusPanel('architecture');
      controller.setVisible(false); controller.setVisible(true);
      return { order: loaded.find(x => x.region === 'architecture').order,
        otherVisible: loaded.filter(x => x.region !== 'architecture').map(x => x.visible),
        sandbox: inner.getAttribute('sandbox'), srcdoc: inner.srcdoc,
        preserved: before === outer.contentDocument.querySelector('iframe').contentWindow };
    });
    assert.deepEqual(result.order, [0,1,2,3,4,5,6,7]);
    assert.deepEqual(result.otherVisible, [false, false]);
    assert.equal(result.sandbox, 'allow-scripts allow-forms'); assert.equal(result.preserved, true);
    assert.match(result.srcdoc, /connect-src 'none'/); assert.match(result.srcdoc, /worker-src blob:/);
    const arch = h.s.calls.filter(x => x.asset && /architecture-(\d+)\.js|architecture\.css/.test(x.path));
    for (const c of arch) assert.ok(arch.filter(x => x.started <= c.started && x.finished > c.started).length <= 4, 'four document asset reads maximum');
    const frame = h.page.frames().find(f => f.parentFrame()?.parentFrame());
    assert.ok(frame, 'opaque sandbox child');
    const isolation = await frame.evaluate(async () => {
      const ctx = await Projection.context();
      let blocked = false; try { await fetch('https://forbidden.invalid/'); } catch { blocked = true; }
      return { blocked, context: ctx.workbench_id, cascade: getComputedStyle(document.body).getPropertyValue('--cascade').trim() };
    });
    assert.deepEqual(isolation, { blocked: true, context: 'workbench_111111111111', cascade: 'final' });
    h.s.options.slow = 'architecture';
    await h.page.evaluate(() => { controller.workbench.focusPanel('progress'); controller.destroy(); start(); });
    await h.page.waitForFunction(() => settled);
    assert.equal(await h.page.evaluate(() => controller.workbench.getPanel('progress').isVisible()), true, 'saved active tab restored');
    assert.equal(await h.page.evaluate(() => controller.workbench.getPanel('architecture').root.querySelector('iframe')), null, 'restored selection does not wait for default background tab');
  } finally { await h.close(); }
  }
  for (const selected of (process.argv.includes('--lifecycle-only') ? [true] : [false, true])) {
    h = await pageFor(browser, { deny: (selected ? 'architecture' : 'evolution') + '-0.js', slow: 'progress' }, selected ? 'selected-denied' : 'background-denied');
    try {
      await h.page.evaluate(() => start()); await h.page.waitForFunction(() => settled);
      if (selected) {
        assert.equal(await h.page.evaluate(() => openError.code), 'projection.asset');
        await h.page.waitForTimeout(1700);
        assert.equal(await h.page.locator('#root iframe').count(), 0, 'late assets cannot mount after destruction');
      } else {
        await h.page.waitForFunction(() => controller.workbench.getPanel('evolution').root.querySelector('[role=alert]'));
        assert.equal(await h.page.evaluate(() => window.openError), undefined);
        assert.ok(await h.page.locator('#root iframe').count());
      }
    } finally { await h.close(); }
  }
  h = await pageFor(browser, { delays: true }, 'abort-loading');
  try {
    await h.page.evaluate(() => start()); await h.page.waitForFunction(() => window.controller);
    await h.page.evaluate(() => abort.abort()); await h.page.waitForTimeout(800);
    assert.equal(await h.page.evaluate(() => createdFrames), 0, 'no late injection after abort');
    assert.equal(await h.page.locator('#root iframe').count(), 0);
  } finally { await h.close(); }
  h = await pageFor(browser, {}, 'legacy-v1');
  h.s.app = { workbench_id: 'workbench_111111111111', revision: 1, title: 'v1 fixture', bindings: {},
    html: '<main>legacy</main><script>Projection.context().then(c=>parent.postMessage({fixture:"loaded",region:"legacy",visible:c.visible},"*"))</script>' };
  try {
    await h.page.evaluate(() => start());
    await h.page.waitForFunction(() => settled && loaded.length === 1);
    assert.equal(await h.page.evaluate(() => window.openError), undefined);
    assert.equal(await h.page.evaluate(() => loaded[0].visible), true);
    assert.equal(await h.page.locator('#root iframe').getAttribute('sandbox'), 'allow-scripts allow-forms');
    assert.equal(h.s.calls.some(call => call.asset), false, 'v1 does not require package assets');
  } finally { await h.close(); }
}
async function narrowLineageReload(browser) {
  const h = await pageFor(browser, { embedded: true }, 'lineage-projection-narrow-reload');
  h.s.app = { workbench_id: 'workbench_111111111111', revision: 1, title: 'Projection fixture',
    bindings: {}, html: '<main>Restored component text</main>' };
  const type = 'projection:workbench_111111111111';
  const id = type + '-test-editor';
  const mount = async () => h.page.evaluate(({ type, id }) => {
    const root = document.querySelector('#root');
    root.style.cssText = 'height:700px;width:100%';
    window.PortalIdentity = { username: () => 'reload-fixture' };
    PortalWorkbench.registerPanelPackage({ type: 'base-chat', version: 1,
      presentation: { title: 'Chat', icon: 'chat' }, sizing: { minWidth: 100, minHeight: 100 },
      instances: 'single', capabilities: [], behavior: {}, context: { channels: [] },
      persistence: { schemaVersion: 1 }, create: () => document.createElement('textarea') });
    const options = { id: 'lineage', root, initialEditors: [{ id: 'chat', type: 'base-chat' }],
      defaultLayout: PortalWorkbench.model.stack(['chat']), mobilePrimaryPanelId: 'chat',
      restorePanel: spec => PortalProjections.descriptor({ instanceId: spec.id, type: spec.type, resource: spec.binding }),
      onChange: detail => {
        if (['focus-panel', 'responsive-mode', 'create-editor'].includes(detail.reason))
          sessionStorage.setItem('mobile', detail.mobileActivePanelId || '');
      } };
    window.wb = PortalWorkbench.create(options);
    if (!wb.descriptors.has(id)) {
      wb.addPanel({ ...PortalProjections.descriptor({ instanceId: id, type, resource: { title: 'Projection fixture' } }),
        restoreOnReload: true }, {stackId: wb.getLayout().id});
      wb.focusPanel(id);
    }
    return PortalProjections.restoreLineageProjection(wb, {}, sessionStorage.getItem('mobile'));
  }, { type, id });
  try {
    await h.page.setViewportSize({ width: 1440, height: 900 });
    assert.equal(await mount(), false);
    const body = h.page.frameLocator('iframe').getByText('Restored component text');
    await body.waitFor();
    await h.page.setViewportSize({ width: 390, height: 844 });
    const panel = key => h.page.locator('[data-portal-workbench-mobile-panel="' + key + '"]');
    await panel('chat').click();
    await panel(id).click();
    await body.waitFor();
    await h.page.reload();
    assert.equal(await mount(), true);
    await body.waitFor();
    assert.equal(await panel(id).getAttribute('aria-pressed'), 'true');
    assert.equal(await h.page.locator('[data-portal-workbench-tab="' + id + '"]').count(), 1);
    await panel('chat').click();
    await h.page.reload();
    assert.equal(await mount(), false, 'a later Chat selection wins');
    assert.equal(await h.page.evaluate(id => PortalProjections.restoreLineageProjection(wb, {openChat: true}, id), id), false);
    assert.equal(await panel('chat').getAttribute('aria-pressed'), 'true');
  } finally { await h.close(); }
}

async function embeddedLayout(browser) {
  const h = await pageFor(browser, { embedded: true }, 'embedded-panel-layout');
  h.s.target = { lineage_id: 'lineage_fixture', resident_id: 'resident_fixture' };
  h.s.app.manifest.chat = { binding: 'team' };
  h.s.app.bindings.team = { lineage_id: h.s.target.lineage_id, residents: { facade: h.s.target.resident_id } };
  try {
    await h.page.setViewportSize({ width: 1440, height: 900 });
    await h.page.evaluate(async () => {
      // The Chat package is isolated from live messaging; host layout and
      // application frames use their production implementations.
      PortalWorkbench.registerPanelPackage({ type: 'chat', version: 1, component: 'FixtureChat',
        presentation: { title: 'Chat', icon: 'chat' }, sizing: { minWidth: 220, minHeight: 180 },
        instances: 'single', capabilities: [], behavior: {}, context: { channels: [] }, persistence: { schemaVersion: 1 },
        create({ root }) { root.innerHTML = '<textarea aria-label="Chat draft"></textarea>'; return { root, show() {}, hide() {}, destroy() {} }; } });
      const root = document.getElementById('root'); root.style.cssText = 'width:330px;height:500px';
      window.embedded = PortalProjectionHost.createPanel({ root, projectionId: 'workbench_111111111111' });
      embedded.show(); await embedded.ready;
    });
    await h.page.waitForFunction(() => loaded.length === 3);
    const frame = h.page.frames().find(f => f.parentFrame()?.parentFrame() && f.url() === 'about:srcdoc');
    assert.ok(frame);
    await frame.locator('#draft').fill('retain independent draft');
    const geometry = await h.page.evaluate(() => {
      const root = document.getElementById('root'), shell = root.querySelector('.projectionWorkbenchShell');
      const content = root.querySelector('.projectionFrame');
      return { railHidden: shell.querySelector('.portalActivityRail').hidden,
        width: content.getBoundingClientRect().width, height: content.getBoundingClientRect().height,
        bottom: shell.getBoundingClientRect().bottom, hostBottom: root.getBoundingClientRect().bottom,
        tabs: [...root.querySelectorAll('[role=tab]')].map(tab => tab.textContent) };
    });
    assert.equal(geometry.railHidden, true);
    assert.ok(geometry.width >= 300, JSON.stringify(geometry));
    assert.ok(geometry.height >= 300 && geometry.bottom <= geometry.hostBottom + 1, JSON.stringify(geometry));
    assert.equal(geometry.tabs.length, 4, 'all regions and Chat remain accessible');
    // Workbench's tab strip is revealed by hover/focus, rather than always open.
    await h.page.getByRole('tab', { name: 'progress', exact: true }).focus();
    await h.page.getByRole('tab', { name: 'progress', exact: true }).click();
    await h.page.getByRole('tab', { name: '开发团队对话', exact: true }).click();
    await h.page.getByLabel('Chat draft').fill('retain chat draft');
    await h.page.getByRole('tab', { name: 'architecture', exact: true }).click();
    assert.equal(await frame.locator('#draft').inputValue(), 'retain independent draft');
    await h.page.getByRole('tab', { name: '开发团队对话', exact: true }).click();
    assert.equal(await h.page.getByLabel('Chat draft').inputValue(), 'retain chat draft');
  } finally { await h.close(); }
}
async function facadeIdentity(browser) {
  const h = await pageFor(browser, {}, 'facade identity at prewarm, page and panel');
  const expected = { resident_id: 'resident_fixture', lineage_id: 'lineage_fixture' };
  try {
    h.s.app.manifest.chat = { binding: 'team' };
    h.s.app.manifest.sidebar[0].chat = { binding: 'team' };
    await h.page.evaluate(() => {
      window.prewarmed = [];
      window.PortalResidentProtocol = { acquire(id) { prewarmed.push(id); return { destroy() {} }; } };
      window.PortalChatWorkspace = { async loadResidentConversation() {} };
      PortalWorkbench.registerPanelPackage({type:'chat', version:1, component:'FixtureChat',
        presentation:{title:'Chat', icon:'chat'}, sizing:{minWidth:220,minHeight:180},
        instances:'multiple', capabilities:[], behavior:{}, context:{channels:[]},
        persistence:{schemaVersion:1}, create:({root, submissionContext}) => ({root, submissionContext})});
    });
    for (const [target, binding, valid] of [
      [expected, expected, true],
      [{...expected, resident_id:'other'}, expected, false],
      [{...expected, lineage_id:'other'}, expected, false],
      [expected, null, false],
      [{}, {}, false],
      [{resident_id:'resident_fixture'}, {resident_id:'resident_fixture'}, false],
    ]) {
      h.s.target = target;
      h.s.app.bindings = binding ? {team:{lineage_id:binding.lineage_id, residents:{facade:binding.resident_id}}} : {};
      const result = await h.page.evaluate(async id => {
        prewarmed.length = 0;
        const host = await PortalProjectionHost.open(document.getElementById('root'), id);
        window.identityHost = host;
        return {prewarmed, page:!!host.getPanel('facade'), region:!!host.getPanel('chat-architecture'),
          errors:[...document.querySelectorAll('.projectionWorkbenchShell > [role="alert"]')].map(el => el.textContent)};
      }, h.s.app.workbench_id);
      assert.deepEqual(result.prewarmed, valid ? [target.resident_id] : []);
      assert.equal(result.page, valid);
      assert.equal(result.region, valid);
      if (valid) {
        h.s.target = {...expected, lineage_id:'new_lineage'};
        const start = h.s.calls.length;
        const codes = await h.page.evaluate(async submitted => {
          const results = [];
          for (const id of ['facade', 'chat-architecture']) {
            try { await identityHost.getPanel(id).submissionContext(submitted); results.push('accepted'); }
            catch (error) { results.push(error.code); }
          }
          return results;
        }, expected);
        assert.deepEqual(codes, ['projection.resident_unbound', 'projection.resident_unbound']);
        assert.equal(h.s.calls.slice(start).filter(call => call.instruction === 'GetWorkbenchFacade').length, 2);
      } else {
        assert.ok(result.errors.some(message => message.includes('projection.conflict')));
        assert.ok(result.errors.some(message => message.includes('分栏门面绑定已变化')));
      }
      await h.page.evaluate(() => identityHost.destroy());
    }
  } finally { await h.close(); }
}
async function pagesNavigation(browser) {
  const h = await pageFor(browser, { pages: true }, 'pages-navigation-old-split-and-chat');
  h.s.target = { lineage_id: 'lineage_fixture', resident_id: 'resident_fixture' };
  h.s.app.bindings.team = { lineage_id: h.s.target.lineage_id, residents: { facade: h.s.target.resident_id } };
  h.s.app.manifest.chat = { binding: 'team', role: 'facade' };
  try {
    await h.page.setViewportSize({ width: 1440, height: 900 });
    await h.page.evaluate(async app => {
      document.getElementById('root').style.cssText = 'height:850px;width:1400px;position:relative';
      document.getElementById('root').className = 'projectionPage is-view';
      window.chatCreated = 0;
      // The shell's registered-page transport is a fixture; the host's local
      // target validation and navigation run through the production SDK.
      window.PortalNav = { async openPage(url, { handleCurrent }) {
        return { opened: await handleCurrent(new URL(url, location.origin)), mode: 'local', url };
      } };
      window.PortalResidentProtocol = { acquire() { throw Error('Undeclared Chat prefetch'); } };
      window.PortalChatWorkspace = { loadResidentConversation() { throw Error('Undeclared Chat load'); } };
      PortalWorkbench.registerPanelPackage({ type: 'chat', version: 1, component: 'FixtureChat',
        presentation: { title: 'Chat', icon: 'chat' }, sizing: { minWidth: 220, minHeight: 180 },
        instances: 'single', capabilities: [], behavior: {}, context: { channels: [] }, persistence: { schemaVersion: 1 },
        create({ root }) { chatCreated++; root.innerHTML = '<textarea aria-label="Chat draft"></textarea>'; return { root, show() {}, hide() {}, destroy() {} }; } });
      const legacy = await PortalProjectionHost.mount(document.getElementById('root'), app);
      legacy.workbench.applyWorkspace({ name: 'old split', layout: PortalWorkbench.model.split('horizontal',
        ['architecture', 'progress', 'evolution', 'facade'].map(id => PortalWorkbench.model.stack([id], id))) });
      window.legacyId = legacy.workbench.id;
      legacy.destroy(); window.chatCreated = 0; window.loaded = [];
      window.legacyStorage = Object.fromEntries(Object.entries(localStorage));
      history.replaceState(null, '', '/?region=progress');
    }, h.s.app);
    h.s.app.manifest.navigation = { mode: 'pages' };
    delete h.s.app.manifest.chat;
    h.s.app.manifest.context = [{ channel: 'focus', publishers: ['architecture'], subscribers: ['progress'] }];
    const firstCall = h.s.calls.length;
    await h.page.evaluate(() => start());
    await h.page.waitForFunction(() => settled);
    assert.equal(await h.page.evaluate(() => window.openError), undefined);
    await h.page.waitForFunction(() => loaded.length === 3);
    const state = await h.page.evaluate(() => ({ chatCreated,
      ids: [...controller.workspaces.values()].map(w => w.id),
      visible: ['architecture', 'progress', 'evolution'].filter(id => controller.getPanel(id).isVisible()),
      oldUntouched: Object.entries(legacyStorage).every(([key, value]) => localStorage.getItem(key) === value),
      panels: [...controller.workspaces.values()].map(w => [...w.descriptors.keys()]),
      draggable: [...document.querySelectorAll('[data-portal-workbench-tab]')].some(el => el.draggable),
    }));
    assert.deepEqual(state.visible, ['progress'], 'explicit region selects one whole page');
    assert.deepEqual(state.panels, [['architecture'], ['progress'], ['evolution']]);
    assert.equal(state.chatCreated, 0); assert.equal(state.oldUntouched, true); assert.equal(state.draggable, false);
    assert.equal(new Set(state.ids).size, 3);
    assert.equal(h.s.calls.slice(firstCall).some(c => c.instruction === 'GetWorkbenchFacade'), false, 'undeclared Chat never requests facade');
    const frames = {};
    for (const f of h.page.frames().filter(f => f.parentFrame()?.parentFrame())) {
      await f.waitForURL('about:srcdoc');
      await f.waitForFunction(() => typeof Projection !== 'undefined');
      frames[await f.evaluate(async () => (await Projection.context()).panel_id)] = f;
    }
    // Use the production SDK rather than reaching into the application parent.
    const progress = frames.progress, architecture = frames.architecture;
    assert.ok(progress && architecture);
    await progress.locator('#draft').fill('page draft stays alive');
    await progress.evaluate(() => { window.focusSeen = []; Projection.onFocus(v => focusSeen.push(v)); });
    await progress.evaluate(async () => {
      window.changes = []; window.stopWatching = await Projection.watch(['decision_111111111111'], value => changes.push(value));
    });
    assert.equal(await progress.evaluate(async () => (await Projection.resource('resolve', { ref: 'decision_111111111111' })).readable), true);
    await progress.evaluate(() => Projection.openPanel('architecture'));
    await h.page.waitForFunction(() => controller.getPanel('architecture').isVisible());
    const focused = { ref: 'decision_111111111111', kind: 'design', status: 'proposed', source: '', observed_at: '2026-10-26T00:00:00Z' };
    await architecture.evaluate(obj => Projection.focus(obj), focused);
    await progress.waitForFunction(ref => focusSeen.at(-1)?.ref === ref, focused.ref);
    assert.equal(await progress.evaluate(async () => (await Projection.context()).visible), false);
    await h.page.locator('[data-activity-view="progress"]').click();
    await progress.waitForFunction(() => changes.length > 0);
    assert.equal(await progress.locator('#draft').inputValue(), 'page draft stays alive');
    assert.equal(await progress.evaluate(async () => (await Projection.context()).visible), true);
    assert.equal(await h.page.evaluate(() => new URL(location.href).searchParams.get('region')), 'progress');
    assert.equal(await progress.evaluate(async () => (await Projection.openPage('/workbenches/view?id=workbench_111111111111&region=evolution')).opened), true);
    assert.equal(await h.page.evaluate(() => openResult.workbench === controller.workspaces.get('evolution')), true, 'open returns the live current workspace');
    assert.equal(await progress.evaluate(async () => { try { await Projection.openPage('/workbenches/view?id=workbench_111111111111'); } catch (error) { return error.code; } }), 'projection.page_target');
    await h.page.locator('[data-activity-view="progress"]').click();
    const dimensions = await h.page.evaluate(() => {
      const r = controller.workbench.root.getBoundingClientRect();
      const f = controller.workbench.root.querySelector('.projectionFrame').getBoundingClientRect();
      return { width: f.width, height: f.height, available: r.width };
    });
    assert.ok(dimensions.width > dimensions.available - 10 && dimensions.height > 700, JSON.stringify(dimensions));
    await h.page.evaluate(() => controller.setVisible(false));
    assert.equal(await progress.evaluate(async () => (await Projection.context()).visible), false);
    await h.page.evaluate(() => controller.setVisible(true));
    assert.equal(await progress.evaluate(async () => (await Projection.context()).visible), true);
    assert.equal(await architecture.evaluate(async () => (await Projection.context()).visible), false);
    await progress.evaluate(() => stopWatching());
    if (process.env.PROJECTION_PAGES_SCREENSHOT) await h.page.screenshot({ path: process.env.PROJECTION_PAGES_SCREENSHOT });
    await h.page.evaluate(() => { controller.destroy(); controller.destroy(); });
    assert.equal(await h.page.locator('#root iframe').count(), 0);
    // Reopening retains distinct page stores; the legacy multi-split is untouched.
    await h.page.evaluate(() => start());
    await h.page.waitForFunction(() => settled);
    assert.equal(await h.page.evaluate(() => window.openError), undefined);
    assert.deepEqual(await h.page.evaluate(() => ['architecture', 'progress', 'evolution'].filter(id => controller.getPanel(id).isVisible())), ['progress']);
    await h.page.evaluate(() => { controller.destroy(); window.loaded = []; });
    h.s.app.manifest.chat = { binding: 'team', role: 'facade' };
    h.s.app.manifest.sidebar[1].chat = { binding: 'team', role: 'facade' };
    await h.page.evaluate(async app => {
      window.controller = await PortalProjectionHost.mount(document.getElementById('root'), app, { preview: true, embedded: true });
      await Promise.all(['architecture', 'progress', 'evolution'].map(id => controller.getPanel(id).ready));
    }, h.s.app);
    const chatFrames = {};
    for (const f of h.page.frames().filter(f => f.parentFrame()?.parentFrame())) {
      // Panel mounting installs srcdoc; wait for that document before using its SDK.
      await f.waitForURL('about:srcdoc');
      await f.waitForFunction(() => typeof Projection !== 'undefined');
      chatFrames[await f.evaluate(async () => (await Projection.context()).panel_id)] = f;
    }
    assert.equal(await h.page.locator('.portalActivityRail').evaluate(el => el.hidden), false, 'page navigation remains reachable in embedded previews');
    await h.page.locator('[data-activity-view="architecture"]').click();
    await chatFrames.architecture.evaluate(() => Projection.openChat());
    assert.deepEqual(await h.page.evaluate(() => [...controller.workspaces].filter(([, w]) => !w.root.hidden).map(([id]) => id)), ['facade']);
    await h.page.locator('.projectionPageWorkspace:not([hidden]) textarea').fill('global draft');
    await h.page.locator('[data-activity-view="progress"]').click();
    await chatFrames.progress.evaluate(() => Projection.openChat());
    assert.deepEqual(await h.page.evaluate(() => [...controller.workspaces].filter(([, w]) => !w.root.hidden).map(([id]) => id)), ['progress']);
    assert.deepEqual(await h.page.evaluate(() => [...controller.workbench.descriptors.keys()]), ['progress', 'chat-progress']);
    await h.page.locator('[data-activity-item="facade"]').click();
    assert.equal(await h.page.locator('.projectionPageWorkspace:not([hidden]) textarea').inputValue(), 'global draft');
  } finally { await h.close(); }
  const failed = await pageFor(browser, { pages: true, deny: 'architecture-0.js' }, 'pages-selected-failure-destroys-all');
  failed.s.app.manifest.navigation = { mode: 'pages' };
  try {
    await failed.page.evaluate(() => start());
    await failed.page.waitForFunction(() => settled);
    assert.ok(await failed.page.evaluate(() => openError));
    await failed.page.waitForTimeout(50);
    assert.equal(await failed.page.locator('#root iframe').count(), 0);
  } finally { await failed.close(); }
}
(async () => {
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  origin = 'http://127.0.0.1:' + server.address().port;
  let browser;
  let passed = false;
  try { browser = await chromium.launch({ headless: true });
    if (process.argv.includes('--lineage-reload-only')) await narrowLineageReload(browser);
    else if (process.argv.includes('--typography-only')) await typography(browser);
    else if (process.argv.includes('--pages-only')) await pagesNavigation(browser);
    else { if (!measureOnly) await facadeIdentity(browser); if (!process.argv.includes('--contracts-only') && !process.argv.includes('--lifecycle-only') && !process.argv.includes('--embedded-only')) await timing(browser); if (!measureOnly) { if (!process.argv.includes('--embedded-only')) await contracts(browser); await embeddedLayout(browser); await narrowLineageReload(browser); await pagesNavigation(browser); } }
    passed = true;
  }
  finally {
    if (browser) await browser.close();
    server.closeAllConnections();
    await new Promise(resolve => server.close(resolve));
    const report = { passed, hostSource: hostPath, hostSha256: hash(hostText), singleWorker: true, boundary: 'loopback fixture; production host/SDK/Workbench; no live application execution', reports };
    if (process.env.PROJECTION_LOADING_REPORT) fs.writeFileSync(process.env.PROJECTION_LOADING_REPORT, JSON.stringify(report, null, 2) + '\n');
    console.log(JSON.stringify(report.reports.filter(x => x.name === 'timings' || x.name === 'overlap')));
  }
})().catch(error => { console.error(error.stack); process.exitCode = 1; });
