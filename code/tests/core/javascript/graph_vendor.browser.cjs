const assert = require('node:assert/strict');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE ||
  '../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const fs = require('node:fs');
const { createHash } = require('node:crypto');
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');

const origin = process.env.VENDOR_ORIGIN;
const vendor = '/static/portal_graph_vendor.mjs';
const declaration = '/static/portal_graph_vendor.entry.json';
const { d3, graphGeometry } = JSON.parse(fs.readFileSync(staticPath(declaration))).bundles;

(async () => {
  const browser = await chromium.launch();
  try {
    for (const mode of ['rendered', 'standalone']) {
      const context = await browser.newContext();
      if (mode === 'rendered') {
        for (const url of [vendor, declaration]) {
          const response = await context.request.get(origin + url, { maxRedirects: 0 });
          assert.equal(response.status(), 302);
          assert.equal(response.headers().location, '/login');
        }
        for (const url of [d3, graphGeometry]) assert.equal((await context.request.get(origin + url)).status(), 200);
      }
      await context.addCookies([{ name: 'test_session', value: '1', url: origin }]);
      const page = await context.newPage();
      const counts = new Map();
      await page.route('**/static/**', async route => {
        const url = new URL(route.request().url());
        const path = url.pathname;
        if (![declaration, d3, graphGeometry].includes(path)) return route.continue();
        const count = (counts.get(path) || 0) + 1;
        counts.set(path, count);
        if (mode === 'rendered') {
          const hash = createHash('sha256').update(fs.readFileSync(staticPath(path))).digest('hex');
          assert.equal(url.searchParams.get('portal_v'), 'sha256-' + hash);
        } else if (path === declaration && count === 1) {
          return route.fulfill({ status: 403 });
        }
        if (path === d3 && count === 1) return route.fulfill({ status: 503 });
        return route.continue();
      });
      await page.goto(origin + '/' + mode);
      await page.evaluate(async vendor => {
        window.vendorModule = await import(vendor);
        const versions = JSON.parse(document.getElementById('portalStaticAssetVersions')?.textContent || '{}');
        window.runLoads = () => Promise.allSettled([1, 2].map(() =>
          window.vendorModule.loadGraphVendor(path => versions[path] ? path + '?portal_v=' + versions[path] : path)
        )).then(results => results.map(r => r.reason?.message || r.status));
      }, vendor);
      assert.equal(counts.size, 0, 'importing the module does not request bundles or declarations');
      if (mode === 'standalone') {
        assert.deepEqual(await page.evaluate(() => runLoads()), Array(2).fill('无法加载 ' + declaration + '（HTTP 403）'));
      }
      assert.deepEqual(await page.evaluate(() => runLoads()), Array(2).fill('无法加载 ' + d3 + '（HTTP 503）'));
      assert.deepEqual(await page.evaluate(() => runLoads()), ['fulfilled', 'fulfilled']);
      assert.deepEqual(await page.evaluate(() => runLoads()), ['fulfilled', 'fulfilled']);
      assert.equal(await page.evaluate(() => typeof vendorModule.d3.select === 'function' &&
        typeof vendorModule.graphGeometry.worldToScreen === 'function' && !window.d3), true);
      assert.equal(counts.get(declaration) || 0, mode === 'rendered' ? 0 : 2);
      assert.equal(counts.get(d3), 2);
      assert.equal(counts.get(graphGeometry), 1);
      console.log(JSON.stringify({ mode, requests: Object.fromEntries(counts) }));
      await context.close();
    }
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
