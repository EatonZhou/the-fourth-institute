const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || '../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const { lazyModuleMarkup } = require("./hatg_module_fixture.cjs");
const mimeTypes = { '.css': 'text/css', '.json': 'application/json', '.js': 'text/javascript', '.mjs': 'text/javascript' };
const entry = '/static/hatg_panel.js';
const seed = '/static/hatg_seeds.js';

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    for (const permanent of [false, true]) {
      const page = await browser.newPage();
      const requests = [];
      let recovered = false, failed = 0, importFailed = false;
      await page.route('**/*', async route => {
        const request = route.request();
        const {pathname: name, searchParams} = new URL(request.url());
        if (name.startsWith('/static/')) {
          requests.push({ name, kind: request.resourceType() });
          if (name === '/static/portal_resident_menu.css') return route.abort('failed');
          if (!permanent && name === entry && request.resourceType() === 'script') {
            assert.match(searchParams.get('portal_v') || '', /^sha256-[a-f0-9]{64}$/);
            if (!importFailed) { importFailed = true; return route.abort('failed'); }
            assert.equal(searchParams.get('portal_retry'), '1');
          }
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
            contentType: mimeTypes[path.extname(name)],
          });
        }
        return route.fulfill({ contentType: 'text/html; charset=utf-8',
          body: '<!doctype html><html><head>' + lazyModuleMarkup([entry]) + '</head><body></body></html>' });
      });
      await page.goto('http://hatg-load.fixture.invalid');
      for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives']) {
        await page.addScriptTag({ url: `/static/${name}.js` });
      }
      await page.evaluate(async () => { window.PortalHatgLoader = (await import('/static/portal_hatg_loader.mjs')).default; });
      assert.equal(requests.some(request => request.name === entry), false, 'entry is lazy');
      const first = await page.evaluate(async () => {
        const a = PortalHatgLoader.load(), b = PortalHatgLoader.load();
        const shared = a === b;
        const root = document.createElement('div');
        const controller = PortalHatgLoader.panelPackage.create({root});
        controller.show();
        controller.destroy();
        try { const panel = await a; return { shared, children: root.childElementCount, ready: typeof panel.mountHatgPanel === 'function' }; }
        catch (error) { return { shared, children: root.childElementCount, error: error.message }; }
      });
      assert.equal(first.shared, true);
      assert.equal(first.children, 0);
      assert.equal(failed, permanent ? 2 : 1);
      if (permanent) {
        assert.match(first.error, /无法加载 \/static\/hatg_seeds\.js/);
        assert.equal(requests.some(request => request.kind === 'script' && request.name === entry), false);
        recovered = true;
      } else {
        assert.equal(first.ready, true, first.error);
      }
      const ready = await page.evaluate(async permanent => {
        const panel = await PortalHatgLoader.load();
        const { PortalHatgPanel } = permanent ? await import('/static/hatg_panel.js') : await PortalHatgLoader.loadModule('/static/hatg_panel.js');
        return panel === PortalHatgPanel && typeof panel.mountHatgPanel === 'function'
          && !Object.hasOwn(window, 'PortalHatgSeeds') && !Object.hasOwn(window, 'PortalHatgPanel');
      }, permanent);
      assert.ok(!requests.some(request => request.name === '/static/portal_resident_menu.css'),
        'opening the graph must not depend on the Resident menu stylesheet');
      assert.equal(ready, true, 'native import gives both callers the same private module');
      assert.equal(requests.filter(request => request.kind === 'script' && request.name === entry).length, permanent ? 1 : 2);
      console.log(JSON.stringify({ permanent, shared: first.shared, failed, recovered: ready }));
      if (!permanent) {
        const reads = [];
        await page.route('**/fixture-*.mjs*', route => {
          if (route.request().resourceType() === 'fetch') reads.push(new URL(route.request().url()).search);
          return route.fulfill({contentType: 'text/javascript', body: 'export default true'});
        });
        const translations = await page.evaluate(async () => {
          const a = '/static/fixture-feature.mjs', b = '/static/fixture-workshop.mjs';
          const dependency = '/static/fixture-common.mjs?portal_v=one';
          const graphs = document.querySelector('#portalLazyModuleGraphs');
          graphs.textContent = JSON.stringify({[a]: [dependency], [b]: [dependency]});
          const order = [];
          window.PortalTranslationLoader = {async ensureSources(files) {order.push(files.join(','));}};
          const {loadVersionedModule} = await import('/static/portal_feature_modules.js');
          await Promise.all([loadVersionedModule(a), PortalHatgLoader.loadModule(b)]);
          graphs.textContent = JSON.stringify({[b]: [dependency.replace('one', 'two')]});
          await PortalHatgLoader.loadModule(b);
          graphs.remove();
          await loadVersionedModule('/static/fixture-no-manifest.mjs');
          return order;
        });
        assert.deepEqual(reads, ['?portal_v=one', '?portal_v=two']);
        assert.deepEqual(translations, ['/static/fixture-common.mjs?portal_v=one',
          '/static/fixture-common.mjs?portal_v=one', '/static/fixture-common.mjs?portal_v=two',
          '/static/fixture-no-manifest.mjs']);
      }
      await page.close();
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
