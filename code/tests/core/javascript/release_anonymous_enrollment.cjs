const assert = require('node:assert/strict');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");

(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage();
    const errors = [], responses = [];
    page.on('pageerror', error => errors.push(error.message));
    page.on('console', message => { if (message.type() === 'error') errors.push(message.text()); });
    page.on('response', response => {
      if (new URL(response.url()).pathname === '/static/portal_sha256.js')
        responses.push({status: response.status(), type: response.headers()['content-type']});
    });
    const start = process.argv[2];
    await page.goto(start + '/join');
    let resume, arrived, busyAttempts = 0;
    const stalled = new Promise(resolve => { resume = resolve; });
    const seen = new Promise(resolve => { arrived = resolve; });
    await page.route('**/api/auth/invitations/preview', async route => {
      const {invitation_secret} = route.request().postDataJSON();
      if (invitation_secret === 'earlier') {
        arrived();
        await stalled;
        await route.fulfill({json: {username: 'earlier', expires_at: 4102444800}});
      } else if (invitation_secret === 'busy') {
        if (++busyAttempts === 1) await route.fulfill({status: 503, json: {error: 'service unavailable'}});
        else await route.fulfill({json: {username:'member', expires_at:4102444800}});
      } else if (invitation_secret === 'expired') {
        await route.fulfill({status:400, json:{code:'invitation.invalid', error:'邀请已失效'}});
      } else await route.continue();
    });
    const input = page.locator('[name=invitation]');
    const summary = page.locator('[data-invitation-summary]');
    await input.fill('earlier');
    await seen;
    await input.fill('busy');
    resume();
    await page.waitForSelector('[data-invitation-summary].is-error', {timeout: 3000});
    assert.equal(await input.isVisible(), true, 'a stale preview must not hide the current code');
    assert.equal(await summary.evaluate(n => n.classList.contains('is-error')), true);
    assert.doesNotMatch(await summary.innerText(), /已过期|expired|earlier/);
    assert.equal(await page.locator('[data-preview-retry]').isVisible(), true);
    await page.locator('[data-preview-retry]').click();
    await page.locator('[data-step="human"]').waitFor({state:'visible'});
    assert.equal(busyAttempts, 2);
    await page.route('**/api/auth/invitations/accept', route => route.fulfill({
      status:400, json:{code:'invitation.invalid', error:'邀请已失效'},
    }));
    await page.locator('[name=password]').fill('Fixture-only-password-123!');
    await page.locator('[name=confirm]').fill('Fixture-only-password-123!');
    await page.locator('[data-human-submit]').click();
    await input.waitFor({state:'visible'});
    assert.equal(await page.locator('[name=password]').inputValue(), '');
    assert.equal(await page.locator('[name=confirm]').inputValue(), '');
    await input.fill('expired');
    await page.waitForSelector('[data-invitation-summary].is-error');
    assert.equal(await page.locator('[data-preview-retry]').isVisible(), false);
    assert.match(await summary.innerText(), /已过期|expired/);
    await page.unroute('**/api/auth/invitations/preview');
    await page.unroute('**/api/auth/invitations/accept');
    assert.deepEqual(errors.filter(message => !message.includes('503') && !message.includes('400')), []);
    errors.length = 0;
    await page.goto('about:blank');
    responses.length = 0;
    await page.goto(start + '/join#invite=fixture-invitation');
    const entry = await page.locator('script[src*="portal_join.mjs"]').getAttribute('src');
    assert.match(entry, /portal_v=sha256-/);
    assert.deepEqual(errors, [], JSON.stringify(errors));
    await page.locator('[data-step="human"]').waitFor({state: 'visible', timeout: 10000});
    assert.deepEqual(errors, []);
    assert.equal(responses.length, 1);
    assert.equal(responses[0].status, 200);
    assert.match(responses[0].type, /javascript/);
    assert.equal(await page.evaluate(() => location.hash), '');
    await page.locator('[name="password"]').fill('Fixture-only-password-123!');
    await page.locator('[name="confirm"]').fill('Fixture-only-password-123!');
    await page.locator('[data-step="human"] button[type="submit"]').click();
    await page.locator('[data-done="human"]').waitFor({state: 'visible', timeout: 10000});
    assert.equal(await page.locator('[data-done="human"] [data-done-admin]').isVisible(), true);
    assert.deepEqual(errors, []);
    await page.locator('[data-login-link]').click();
    await page.waitForLoadState('load');
    assert.deepEqual(errors, []);
    assert.equal(new URL(page.url()).searchParams.get('username'), 'fixture-admin');
    assert.equal(await page.locator('#usr').inputValue(), 'fixture-admin');
    assert.equal(await page.evaluate(() => document.activeElement.id), 'pwd');
    assert.deepEqual(errors, []);
    assert.equal(await page.evaluate(() => Boolean(window.PortalOverlay)), true,
      JSON.stringify({url: page.url(), title: await page.title(), scripts: await page.locator('script[src]').evaluateAll(items => items.map(item => item.src))}));
    console.log('PASS real public routes, module MIME, first-admin invitation UI and submission');
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
