// A page loads markdown.js by classic tag; Chat navigation later imports it as
// a module. Rendering math afterwards keeps one renderer and one math enhancer.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || '../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const staticRoot = path.resolve(__dirname, '../../../management_portal/static');
const html = `<!doctype html><html><head>
<script>window.PortalI18n = {t: text => text};</script>
<script src="/static/portal_ui_primitives.js"></script>
<script src="/static/markdown.js"></script>
</head><body><div id="out"></div></body></html>`;

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('http://portal.test/**', route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/') return route.fulfill({contentType: 'text/html', body: html});
      const file = path.join(staticRoot, url.pathname.replace(/^\/static\//, ''));
      if (url.pathname.startsWith('/static/') && fs.existsSync(file)) {
        const type = file.endsWith('.css') ? 'text/css' : 'text/javascript';
        return route.fulfill({contentType: type, body: fs.readFileSync(file)});
      }
      return route.abort();
    });
    await page.goto('http://portal.test/');
    const result = await page.evaluate(async () => {
      const before = window.MD;
      const out = document.getElementById('out');
      out.innerHTML = window.MD.render('Area $S=A_{bb}/A_{total}$');
      await window.MD.ensureKatex();
      await import('/static/markdown.js');
      out.innerHTML += window.MD.render('Again $x^2$');
      await window.MD.ensureKatex();
      await new Promise(resolve => setTimeout(resolve, 200));
      return {same: window.MD === before, katex: out.querySelectorAll('.katex').length};
    });
    assert.deepEqual(errors, []);
    assert.equal(result.same, true, 'the module import reuses the page renderer');
    assert.equal(result.katex, 2, 'both formulas render');
    console.log('PASS markdown.js classic tag plus module import renders math once per formula');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exit(1); });
