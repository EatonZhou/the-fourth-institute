// A lazy loader that asks for a script the page declares with `defer`, before
// that script has run, waits for it instead of executing a second copy; a
// declared copy that failed to arrive is still loaded again.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || '../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const primitives = fs.readFileSync(path.resolve(__dirname, '../../../management_portal/static/portal_ui_primitives.js'));
const probe = 'window.ProbeRuns = (window.ProbeRuns || 0) + 1; window.Probe = {};';
const html = `<!doctype html><html><head>
<script>window.PortalI18n = {t: text => text};</script>
<script src="/static/portal_ui_primitives.js"></script>
<script defer src="/static/probe.js"></script>
<script>window.lazy = PortalUIPrimitives.loadAsset('/static/probe.js', {ready: () => Boolean(window.Probe)});</script>
</head><body></body></html>`;

async function scenario(browser, failFirst) {
  const page = await browser.newPage();
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  let probeRequests = 0;
  await page.route('http://portal.test/**', async route => {
    const url = new URL(route.request().url());
    if (url.pathname === '/') return route.fulfill({contentType: 'text/html', body: html});
    if (url.pathname === '/static/portal_ui_primitives.js') return route.fulfill({contentType: 'text/javascript', body: primitives});
    if (url.pathname === '/static/probe.js') {
      probeRequests += 1;
      if (failFirst && probeRequests === 1) return route.abort();
      await new Promise(resolve => setTimeout(resolve, 300));
      return route.fulfill({contentType: 'text/javascript', body: probe});
    }
    return route.abort();
  });
  await page.goto('http://portal.test/');
  await page.evaluate(() => window.lazy);
  const runs = await page.evaluate(() => window.ProbeRuns);
  await page.close();
  assert.deepEqual(errors, []);
  return {runs, probeRequests};
}

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const waited = await scenario(browser, false);
    assert.equal(waited.runs, 1, 'the declared deferred script runs once');
    assert.equal(waited.probeRequests, 1, 'no second tag while the declared copy is pending');
    const repaired = await scenario(browser, true);
    assert.equal(repaired.runs, 1, 'a failed declared copy is loaded again once');
    assert.equal(repaired.probeRequests, 2);
    console.log('PASS deferred declared script awaited, failed copy repaired');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
