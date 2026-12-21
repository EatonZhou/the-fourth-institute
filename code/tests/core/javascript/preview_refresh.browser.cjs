'use strict';

const assert = require('node:assert/strict');
const http = require('node:http');
const { chromium } = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');
const { nativeScript } = require('../../support/native_fixture_modules.cjs');

(async () => {
  // Route interception disables Chromium's HTTP cache. Serve a real, cacheable
  // file and replace its bytes without changing the supplied modification time.
  let width = 100;
  let markdown = 'Before', allowed = true;
  const address = 'lineage_0123456789ab/file/shared/example.md';
  const figure = 'lineage_0123456789ab/file/shared/plot.svg';
  const server = http.createServer((req, res) => {
    if (req.url === '/') return res.writeHead(200, {'Content-Type': 'text/html'}).end('<div id="previewBox"></div>');
    const url = new URL(req.url, 'http://fixture');
    if (url.pathname === '/api/resources/content' && url.searchParams.get('address') === address) {
      if (!allowed) return res.writeHead(403).end();
      return res.writeHead(200, {'Content-Type': 'text/markdown', 'Cache-Control': 'private, max-age=3600'})
        .end(`# ${markdown}\n\n![plot](/api/resources/content?address=${encodeURIComponent(figure)})`);
    }
    if (!req.url.startsWith('/image.svg?') && url.searchParams.get('address') !== figure) return res.writeHead(404).end();
    res.writeHead(200, {'Content-Type': 'image/svg+xml', 'Cache-Control': 'private, max-age=31536000, immutable'});
    res.end(`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="30"><rect width="100%" height="100%"/></svg>`);
  });
  const browser = await chromium.launch();
  try {
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    const page = await browser.newPage();
    page.context().setDefaultTimeout(5000);
    const errors = [];
    page.context().on('weberror', error => errors.push(error.error().message));
    await page.goto('http://127.0.0.1:' + server.address().port);
    for (const file of ['portal_text', 'portal_ui_primitives', 'portal_preview_contract', 'portal_preview_runtime',
      'portal_pdf_preview', 'portal_preview_renderers', 'portal_refresh_coordinator', 'portal_agent_preview_source']) {
      await page.addScriptTag({path: staticPath(file + '.js')});
    }
    await page.evaluate(() => {
      window.PortalResourceRoutes = {routes: [], identity_parameters: [], text_resource_types: []};
      window.PortalInstructionClient = {execute: async (op, {address}) => {
        if (op !== 'GetResourceReference') throw new Error(op);
        return {address, filename: 'example.md', media_type: 'text/markdown', content_kind: 'markdown'};
      }};
      window.PortalAPI = {raw: (url, options) => fetch(url, options)};
    });
    for (const file of ['portal_resource_chips', 'portal_file_links', 'markdown']) {
      await page.addScriptTag({path: staticPath(file + '.js')});
    }
    for (const name of ['refresh', 'rendering']) {
      await page.addScriptTag({content: nativeScript(staticPath('lineage_workbench_preview_' + name + '.mjs'), 'case_' + name)});
    }
    await page.evaluate(async () => {
      const noop = () => {};
      const deps = mod => Object.fromEntries(mod.dependencies.map(key => [key, noop]));
      window.metadataReads = 0;
      const file = async options => {
        if (window.missing) throw Object.assign(new Error('指令对象不存在：workspace_0123456789ab/file/image.svg'),
          {code:'instruction.not_found', status:404});
        if (options?.metadata) window.metadataReads++;
        return {path: 'image.svg', kind: 'image', raw_url: '/image.svg?address=original',
          download_url: '/image.svg?download=1', entry: {mtime_ns: '123'}};
      };
      const source = PortalAgentPreviewSource.create({apiGet: noop, apiPost: noop, residentService: {file}});
      let current;
      window.PortalUI = {toast: message => {window.notice = message;}};
      const session = {setReadError: message => {window.readError = message;}, present(doc) {
        current = doc;
        PortalPreview.render({root: document.getElementById('previewBox'), document: doc});
      }};
      window.openResource = async address => session.present(PortalPreview.normalizeDocument(await PortalResourceChips.loadPreview(address)));
      const shared = {activePreviewSnapshot: () => ({payload: current, dirty: window.draft != null, draft: window.draft}), activePreviewPayload: () => current,
        previewState: {agentPreviewSource: source, previewController: session}};
      const view = case_rendering.createPreviewRendering({...deps(case_rendering), ...shared,
        $id: id => document.getElementById(id), previewTitleForPayload: doc => doc.path});
      const refresh = case_refresh.createPreviewRefresh({...deps(case_refresh), ...shared, renderPreview: view.renderPreview});
      window.notifyFile = () => refresh.schedulePreviewRefresh();
      window.previewMatches = refresh.previewChangeMatches;
      window.reloadDoc = async () => {
        await refresh.refreshPreviewIfChanged({force: true});
        return [current.version, current.downloadUrl];
      };
      window.large = view.openPreviewInNewTab;
      session.present(source.normalize(await file(), {source: 'resident', residentId: 'r', directoryId: 'd', relPath: 'image.svg'}));
    });
    const image = page.locator('#previewBox img');
    const readWidth = () => image.evaluate(async img => { await img.decode(); return img.naturalWidth; });
    assert.equal(await readWidth(), 100);
    assert.deepEqual(await page.evaluate(async () => {
      window.missing = true;
      await window.reloadDoc();
      window.missing = false;
      return [window.readError, window.notice];
    }), ['文件不存在', '文件不存在']);
    assert.equal(await readWidth(), 100, 'a failed refresh keeps the visible file');
    const now = Date.now();
    await page.clock.install({time: now});
    await page.clock.pauseAt(now + 1000);
    assert.deepEqual(await page.evaluate(() => {
      const changed = {resident: ['r']};
      const live = {resident_id: 'r', event_type: 'resident.activity.changed', live: true};
      const done = {resident_id: 'r', event_type: 'resident.input.state.changed'};
      const match = (scopes, events) => previewMatches({changed, resident_changes: {r: scopes}, resident_events: events});
      for (let i = 0; i < 20; i++) if (match(['conversation'], [live])) notifyFile();
      return [match(['family_preferences', 'runtime_settings'], []), match(['conversation'], [live, done]),
        match(['workspace', 'conversation'], [live]), previewMatches({changed}), previewMatches({snapshot_required: true})];
    }), [false, true, true, true, true]);
    await page.clock.runFor(200);
    assert.equal(await page.evaluate(() => metadataReads), 0, 'live progress does not probe the preview file');
    await page.evaluate(() => notifyFile());
    for (let i = 0; i < 3; i++) {
      await page.clock.runFor(40);
      await page.evaluate(() => notifyFile());
    }
    assert.equal(await page.evaluate(() => metadataReads), 1, 'ongoing changes cannot defer the first metadata check');
    await page.clock.runFor(150);
    assert.equal(await page.evaluate(() => metadataReads), 2, 'the next burst is coalesced');
    await page.clock.resume();
    for (width of [140, 170]) {
      assert.deepEqual(await page.evaluate(() => reloadDoc()), ['123', '/image.svg?download=1']);
      assert.equal(await readWidth(), width);
      const [popup] = await Promise.all([page.waitForEvent('popup'), page.evaluate(() => large())]);
      await popup.waitForLoadState();
      assert.equal(popup.url(), await image.evaluate(img => img.src));
      assert.equal(new URL(popup.url()).searchParams.get('address'), 'original');
      assert.equal(await popup.evaluate(() => document.documentElement.width.baseVal.value), width);
      await popup.close();
    }
    await page.evaluate(address => openResource(address), address);
    assert.equal(await page.locator('#previewBox h1').innerText(), 'Before');
    assert.equal(await readWidth(), 170);
    markdown = 'After';
    width = 200;
    const openLarge = async () => (await Promise.all([page.waitForEvent('popup'), page.evaluate(() => large())]))[0];
    const large = await openLarge();
    const heading = large.locator('main h1');
    const plot = large.locator('main img');
    const plotWidth = () => plot.evaluate(async img => {
      await img.decode();
      if (img.dataset.portalPreviewImage !== img.getAttribute('src')) throw new Error('Stale zoom target');
      return img.naturalWidth;
    });
    assert.equal(await heading.innerText(), 'After');
    assert.equal(await plotWidth(), 200);
    assert.equal(await large.evaluate(() => window.opener), null);
    // A figure is replaced while the Markdown itself stays the same.
    width = 260;
    const oldUrl = await plot.getAttribute('src');
    await large.getByRole('button', {name: '刷新'}).click();
    await large.waitForFunction(old => {
      const img = document.querySelector('main img');
      return img && img.getAttribute('src') !== old;
    }, oldUrl);
    assert.equal(await plotWidth(), 260);
    await page.evaluate(() => reloadDoc());
    assert.equal(await readWidth(), 260);
    assert.equal(await page.locator('#previewBox h1').innerText(), 'After');

    allowed = false;
    const denied = await openLarge();
    await denied.getByText(/预览失败/).waitFor();
    assert.equal(await denied.locator('h1,img').count(), 0);
    await page.evaluate(() => { window.draft = '# Unsaved'; });
    const draft = await openLarge();
    assert.equal(await draft.locator('main h1').innerText(), 'Unsaved');
    assert.equal(await page.evaluate(() => window.draft), '# Unsaved');
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
    server.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
