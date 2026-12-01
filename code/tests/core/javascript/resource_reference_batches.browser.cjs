'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const {chromium} = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const calls = [];
    const errors = [];
    let owner = 'first', hold = true, release;
    const pending = new Promise(resolve => { release = resolve; });
    const ids = Array.from({length: 205}, (_, i) => 'resident_' + i.toString(16).padStart(12, '0'));
    page.on('pageerror', error => errors.push(error.message));
    await page.route('http://fixture.test/**', async route => {
      if (new URL(route.request().url()).pathname === '/') return route.fulfill({contentType:'text/html', body:'<aside></aside>'});
      const {instruction, arguments: args} = route.request().postDataJSON();
      assert.equal(instruction, 'GetResourceReference');
      calls.push(args);
      const actor = owner;
      if (hold && args.addresses?.[0] === ids[0]) await pending;
      if (args.address === ids[101]) return route.fulfill({status:403, json:{error:{message:'Denied'}}});
      let items = (args.addresses || [args.address]).map(address => address === ids[101] ? null : {address, title:actor + address});
      if (actor === 'bad-size') items.pop();
      return route.fulfill({json:{status:'committed',result: args.addresses ? {items} : items[0]}});
    });
    await page.goto('http://fixture.test/');
    for (const file of ['portal_state.js','portal_text.js','portal_ui_primitives.js','portal_api.js','portal_instruction_client.js']) {
      await page.addScriptTag({path:staticPath(file)});
    }
    await page.addScriptTag({content:fs.readFileSync(0, 'utf8')});
    await page.addScriptTag({path:staticPath('portal_resource_chips.js')});
    await page.evaluate(ids => {
      const root = document.querySelector('aside');
      root.innerHTML = [...ids, ids[0]].map(id => PortalResourceChips.resourceLabelHtml(id)).join('');
      PortalResourceChips.bind(root);
    }, ids);
    const labels = page.locator('[data-resource-label]');
    const expectText = (n, value) => page.waitForFunction(([i,v]) => document.querySelectorAll('[data-resource-label]')[i]?.textContent === v, [n,value]);
    await expectText(204, 'first' + ids[204]);
    assert.deepEqual(calls.flatMap(c => c.addresses || []).sort(), [...ids].sort());
    assert.deepEqual(calls.map(c => c.addresses.length).sort((a,b)=>a-b), [5,100,100]);
    assert.equal(await labels.nth(101).textContent(), ids[101]);
    assert.equal(await labels.first().textContent(), ids[0]);
    // Passive lookup can hide the reason for a null slot. Explicit lookup
    // still obtains the single-address authorization error.
    const status = await page.evaluate(id => PortalResourceChips.loadReference(id).catch(error => error.status), ids[101]);
    assert.equal(status, 403);
    await labels.first().evaluate((el, id) => el.dataset.resourceLabel = id, ids[204]);
    await expectText(0, 'first' + ids[204]);
    owner = 'second';
    hold = false;
    await page.evaluate(() => dispatchEvent(new CustomEvent('portal:identity-changed', {detail:{identity:{username:'second'}}})));
    await expectText(205, 'second' + ids[0]);
    release();
    await page.waitForLoadState('networkidle');
    assert.equal(await labels.first().textContent(), 'second' + ids[204]);
    assert.equal(await labels.last().textContent(), 'second' + ids[0]);
    assert.equal(await page.evaluate(id => PortalResourceChips.loadReference(id).then(x=>x.title), ids[0]), 'second'+ids[0]);

    owner = 'bad-size';
    await page.evaluate(() => {
      const root = document.querySelector('aside');
      root.replaceChildren();
      window.failures = [];
      root.innerHTML = ['project_111111111111','project_222222222222'].map(id => PortalResourceChips.resourceLabelHtml(id)).join('');
      PortalResourceChips.bind(root, {onResourceLabelError:({error})=>failures.push(error.message)});
    });
    await page.waitForFunction(() => failures.length === 2);
    assert.deepEqual(await labels.allTextContents(), ['project_111111111111','project_222222222222']);
    owner = 'third';
    const start = calls.length;
    await page.evaluate(() => {
      const root = document.querySelector('aside');
      PortalResourceChips.bind(root);
      dispatchEvent(new CustomEvent('portal:identity-changed', {detail:{identity:{username:'third'}}}));
    });
    await expectText(0, 'thirdproject_111111111111');
    await expectText(1, 'thirdproject_222222222222');
    assert.equal(calls.length - start, 1, 'the queued old-identity read never reaches transport');
    assert.deepEqual(errors, []);
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
