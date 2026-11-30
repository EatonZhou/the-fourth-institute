const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || '../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const { lazyModuleMarkup } = require("./hatg_module_fixture.cjs");
const root = path.resolve(__dirname, '../../../management_portal/static');
const entry = '/static/hatg_panel.js';
const seed = '/static/hatg_seeds.js';

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    for (const permanent of [false, true]) {
      const page = await browser.newPage();
      const requests = [];
      let recovered = false, failed = 0;
      await page.route('**/*', async route => {
        const request = route.request();
        const {pathname: name, searchParams} = new URL(request.url());
        if (name.startsWith('/static/')) {
          requests.push({ name, kind: request.resourceType() });
          if (name === seed) {
            assert.match(searchParams.get('portal_v') || '', /^sha256-[a-f0-9]{64}$/);
            if (!recovered && (permanent || !failed)) {
              assert.equal(request.resourceType(), 'fetch', 'check connectivity before importing');
              failed++;
              return route.abort('failed');
            }
          }
          return route.fulfill({
            body: fs.readFileSync(fixtureStaticPath(name.slice(8))),
            contentType: name.endsWith('.css') ? 'text/css; charset=utf-8' : 'text/javascript; charset=utf-8',
          });
        }
        return route.fulfill({ contentType: 'text/html; charset=utf-8',
          body: '<!doctype html><html><head>' + lazyModuleMarkup([entry]) + '</head><body></body></html>' });
      });
      await page.goto('http://hatg-load.fixture.invalid');
      for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives', 'portal_hatg_loader']) {
        await page.addScriptTag({ url: `/static/${name}.js` });
      }
      assert.equal(requests.some(request => request.name === entry), false, 'entry is lazy');
      const first = await page.evaluate(async () => {
        const a = PortalHatgLoader.load(), b = PortalHatgLoader.load();
        const shared = a === b;
        try { const panel = await a; return { shared, ready: typeof panel.mountHatgPanel === 'function' }; }
        catch (error) { return { shared, error: error.message }; }
      });
      assert.equal(first.shared, true);
      assert.equal(failed, permanent ? 2 : 1);
      if (permanent) {
        assert.match(first.error, /无法加载 \/static\/hatg_seeds\.js/);
        assert.equal(requests.some(request => request.kind === 'script' && request.name === entry), false);
        recovered = true;
      } else {
        assert.equal(first.ready, true);
      }
      const ready = await page.evaluate(async () => {
        const panel = await PortalHatgLoader.load();
        const { PortalHatgPanel } = await import('/static/hatg_panel.js');
        return panel === PortalHatgPanel && typeof panel.mountHatgPanel === 'function'
          && !Object.hasOwn(window, 'PortalHatgSeeds') && !Object.hasOwn(window, 'PortalHatgPanel');
      });
      assert.equal(ready, true, 'native import gives both callers the same private module');
      assert.equal(requests.filter(request => request.kind === 'script' && request.name === entry).length, 1);
      console.log(JSON.stringify({ permanent, shared: first.shared, failed, recovered: ready }));
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
