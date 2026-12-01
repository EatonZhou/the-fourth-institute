// Load the published module graph in Chromium, including both pinned vendor bundles.
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');

async function loadHatgModules(page, entries, overrides = {}) {
  // setContent-only fixtures have an opaque origin.
  const origin = new URL(page.url()).origin;
  const base = origin === 'null' ? 'http://hatg.fixture.invalid' : origin;
  await page.route(base + '/static/**', route => route.fulfill({
    path: overrides[new URL(route.request().url()).pathname.slice(8)] || staticPath(new URL(route.request().url()).pathname),
    headers: { 'Access-Control-Allow-Origin': '*' },
  }));
  await page.evaluate(async ({base, entries}) => {
    const url = file => new URL(file, base).href;
    if (entries.includes('lineage_graph')) {
      const { loadGraphVendor } = await import(url('/static/portal_graph_vendor.mjs'));
      await loadGraphVendor(url);
    }
    for (const entry of entries) {
      Object.assign(window, await import(url('/static/' + entry + '.js')));
    }
  }, {base, entries});
}

module.exports = { loadHatgModules };
