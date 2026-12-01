// Give native ES modules their normal /static/ import space in an isolated page.
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');

async function openNativeModulePage(page, html) {
  const origin = 'http://native-module.fixture.invalid';
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin === origin) {
      if (url.pathname === '/') return route.fulfill({ contentType: 'text/html; charset=utf-8', body: html });
      if (url.pathname.startsWith('/static/')) return route.fulfill({ path: staticPath(url.pathname) });
    }
    return route.abort();
  });
  await page.goto(origin);
}

async function loadNativeGraph(page) {
  await page.evaluate(async () => {
    const { loadGraphVendor } = await import('/static/portal_graph_vendor.mjs');
    await loadGraphVendor(path => path);
    window.graphModule = await import('/static/lineage_graph.js');
  });
}

module.exports = { openNativeModulePage, loadNativeGraph };
