const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || '../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const { moduleClosure } = require('./hatg_module_fixture.cjs');
const entries = ['/static/hatg_panel.js', '/static/template_workshop_entry.js'];
const closure = new Set(entries.flatMap(moduleClosure));
const html = fs.readFileSync(process.env.WORKSHOP_FIXTURE_HTML, 'utf8');

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage({ locale: "en-US" });
    page.setDefaultTimeout(5000);
    const errors = [], requests = [];
    let denied = true, deniedRequests = 0;
    page.on('pageerror', error => errors.push(error.stack));
    await page.route('**/*', route => {
      const request = route.request();
      const url = new URL(request.url());
      requests.push(url.pathname);
      if (url.pathname === entries[0]) return route.abort('failed');
      if (url.pathname === '/') return route.fulfill({ contentType: 'text/html', body: html });
      if (url.pathname === '/api/me') return route.fulfill({ json: { username: 'workshop-fixture', access: { allows: {} } } });
      if (url.pathname === '/static/portal_resource_routes.js') return route.fulfill({
        contentType: 'text/javascript',
        body: 'window.PortalResourceRoutes={schema:"tfi.resource-portal-routes.v1",routes:[],text_resource_types:[],identity_parameters:[]};',
      });
      if (url.pathname.startsWith('/static/')) {
        assert.ok(!closure.has(url.pathname) || url.searchParams.has('portal_v'), url.pathname);
        if (url.pathname === entries[1] && denied) {
          deniedRequests++;
          return route.fulfill({ status: 403, body: 'Forbidden' });
        }
        const file = fixtureStaticPath(url.pathname);
        if (fs.existsSync(file) && fs.statSync(file).isFile()) {
          return route.fulfill({ path: file, headers: { 'Cache-Control': 'public, max-age=31536000, immutable' } });
        }
      }
      return route.fulfill({ json: {} });
    });
    await page.goto('http://workshop.fixture.invalid');
    assert.equal(requests.some(file => entries.includes(file)), false, 'loading the shell does not load an editor');
    assert.equal(requests.includes('/static/lineage_function_blocks.css'), false);
    assert.equal(requests.includes('/static/template_workshop_panel.html'), false);
    const catalog = await page.evaluate(entry => {
      const manifest = window.__PORTAL_TRANSLATION_MANIFEST__;
      // A fixture-owned scope on this entry exercises on-demand catalogs even
      // when the installed workshop strings all belong to core.
      manifest.assets[entry] = 'article';
      return manifest.catalogs.article.en;
    }, entries[1]);
    assert.ok(!requests.includes(catalog), 'workshop catalog is cold');
    const deniedMessage = await page.evaluate(async () => (await import('/static/portal_template_workshop_loader.mjs')).default.load().then(
      () => null, error => error.message,
    ));
    assert.match(deniedMessage, /无法加载 \/static\/template_workshop_entry\.js/);
    assert.equal(deniedRequests, 2);
    assert.ok(requests.indexOf(catalog) >= 0 && requests.indexOf(catalog) < requests.indexOf(entries[1]),
      'catalog available before the first workshop module fetch');
    assert.ok(requests.includes('/static/lineage_function_blocks.css'));
    assert.equal(requests.some(file => file.endsWith('.entry.json')), false, 'rendered declaration is inline');
    assert.equal(await page.locator('.templateWorkshop').count(), 0);
    assert.equal(requests.includes('/static/template_workshop_panel.html'), false);
    denied = false;
    const result = await page.evaluate(async () => {
      const {default: PortalTemplateWorkshopLoader} = await import('/static/portal_template_workshop_loader.mjs');
      const executed = [];
      const execute = async name => {
        executed.push(name);
        if (name === 'ListTemplates') return { templates: [] };
        throw new Error('Unexpected instruction: ' + name);
      };
      const root = document.querySelector('#workshopPage');
      const panel = PortalTemplateWorkshopLoader.create({
        root, panelId: 'workshop-module-test', execute, listLineages: async () => [],
      });
      await panel.show();
      const control = root.querySelector('[data-workshop-id=templateWorkshop]');
      const apis = await PortalTemplateWorkshopLoader.load();
      return {
        mounted: Boolean(control || root.querySelector('.templateWorkshop')),
        privateModules: !window.LineageTemplateWorkshop && !window.PortalHatgPanel,
        namespace: apis === await import('/static/template_workshop_entry.js'),
        executed,
      };
    });
    assert.equal(result.mounted && result.privateModules && result.namespace, true);
    assert.ok(!requests.includes(entries[0]), 'opening Workshop is independent of the HATG editor entry');
    assert.deepEqual(errors, []);
    assert.equal(requests.filter(url => url === '/static/template_workshop_panel.html').length, 1);
    assert.equal(requests.filter(file => file === catalog).length, 1);
    console.log(JSON.stringify({ ...result, errors, deniedRequests, catalog, catalogRequests: requests.filter(file => file === catalog).length }));
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
