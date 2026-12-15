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
  const server = http.createServer((req, res) => {
    if (req.url === '/') return res.writeHead(200, {'Content-Type': 'text/html'}).end('<div id="previewBox"></div>');
    if (!req.url.startsWith('/image.svg?')) return res.writeHead(404).end();
    res.writeHead(200, {'Content-Type': 'image/svg+xml', 'Cache-Control': 'private, max-age=31536000, immutable'});
    res.end(`<svg xmlns="http://www.w3.org/2000/svg" width="${width}" height="30"><rect width="100%" height="100%"/></svg>`);
  });
  const browser = await chromium.launch();
  try {
    await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
    const page = await browser.newPage();
    await page.goto('http://127.0.0.1:' + server.address().port);
    for (const file of ['portal_text', 'portal_ui_primitives', 'portal_preview_contract', 'portal_preview_runtime',
      'portal_pdf_preview', 'portal_preview_renderers', 'portal_refresh_coordinator', 'portal_agent_preview_source']) {
      await page.addScriptTag({path: staticPath(file + '.js')});
    }
    for (const name of ['refresh', 'rendering']) {
      await page.addScriptTag({content: nativeScript(staticPath('lineage_workbench_preview_' + name + '.mjs'), 'case_' + name)});
    }
    await page.evaluate(async () => {
      const noop = () => {};
      const deps = mod => Object.fromEntries(mod.dependencies.map(key => [key, noop]));
      const file = async () => ({path: 'image.svg', kind: 'image', raw_url: '/image.svg?address=original',
        download_url: '/image.svg?download=1', entry: {mtime_ns: '123'}});
      const source = PortalAgentPreviewSource.create({apiGet: noop, apiPost: noop, residentService: {file}});
      let current;
      const session = {present(doc) {
        current = doc;
        PortalPreview.render({root: document.getElementById('previewBox'), document: doc});
      }};
      const shared = {activePreviewSnapshot: () => ({payload: current}), activePreviewPayload: () => current,
        previewState: {agentPreviewSource: source, previewController: session}};
      const view = case_rendering.createPreviewRendering({...deps(case_rendering), ...shared,
        $id: id => document.getElementById(id), previewTitleForPayload: doc => doc.path});
      const refresh = case_refresh.createPreviewRefresh({...deps(case_refresh), ...shared, renderPreview: view.renderPreview});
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
  } finally {
    await browser.close();
    server.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
