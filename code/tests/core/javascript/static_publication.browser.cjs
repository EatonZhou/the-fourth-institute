'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const { url } = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    for (const scenario of ['ready', 'limit']) {
      const context = await browser.newContext();
      const page = await context.newPage();
      page.setDefaultTimeout(12000);
      // Loopback stays reachable inside the isolated network. Exercise the
      // browser's offline/online signals independently of the HTTP server.
      await page.addInitScript(startOffline => {
        if (location.protocol !== 'http:') return;
        window.testOnline = !startOffline || sessionStorage.getItem('test-reconnected') === 'yes';
        Object.defineProperty(navigator, 'onLine', {get: () => window.testOnline});
      }, scenario === 'ready');
      const address = new URL('/workspace?case=' + scenario + '#selected', url).href;
      const mismatches = [];
      const errors = [];
      page.on('pageerror', error => errors.push(error.message));
      page.on('response', response => {
        console.log(scenario, response.status(), response.url());
        if (response.status() === 409) mismatches.push(response);
      });
      await page.goto(address);
      if (scenario === 'ready') {
        await page.waitForFunction(() => window.PortalPageBoot?.status === 'waiting-online');
        assert.equal(await page.evaluate(() => sessionStorage.getItem('portal.page-boot.retry.v1:' + location.href)), null);
        await page.evaluate(() => {
          sessionStorage.setItem('test-reconnected', 'yes');
          window.testOnline = true;
          window.dispatchEvent(new Event('online'));
        });
      }
      const expected = scenario === 'ready' ? 'ready' : 'error';
      try {
        await page.waitForFunction(s => window.PortalPageBoot?.status === s, expected);
      } catch (error) {
        console.error(await page.evaluate(() => ({boot: window.PortalPageBoot?.status, text:document.body.innerText, url:location.href})));
        throw error;
      }
      assert.equal(page.url(), address);
      const budget = () => sessionStorage.getItem('portal.page-boot.retry.v1:' + location.href);
      if (scenario === 'ready') {
        assert.equal(await page.locator('#workspace').innerText(), 'ready version 2');
        assert.equal(await page.evaluate(budget), null);
        await page.goto('about:blank');
        await page.goto(address);
        await page.waitForFunction(() => window.PortalPageBoot?.status === 'ready');
        assert.equal(await page.locator('#workspace').innerText(), 'ready version 2');
      } else {
        assert.equal(await page.evaluate(budget), '2');
        assert.equal(await page.locator('#portalPageBootStatus button').isVisible(), true);
      }
      assert.equal(mismatches.length, scenario === 'ready' ? 1 : 3);
      for (const response of mismatches) {
        assert.equal(await response.headerValue('cache-control'), 'no-store');
      }
      assert.deepEqual(errors, []);
      await context.close();
    }
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
