'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs/promises');
const path = require('node:path');
const {chromium} = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');

test('duty canvas reads its block; external reference choices are requested on demand at the same revision', async () => {
  const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    const assets = path.resolve(__dirname,'../../../management_portal/static');
    const fixture = {
      lineage_id:'lineage_a', revision:17,
      nodes:[{id:'holder', title:'Duty holder'}],
      function_blocks:[{id:'block_a',title:'Selected duty',elements:[{id:'loop_a',kind:'component'},{id:'wire_a',kind:'wire'}],
        duty:{holder_id:'holder',category:'custom',memory:{level:'session',prompt:'Read carefully'}}}],
      program:{components:[{id:'loop_a',kind:'loop',title:'Owned loop',config:{max_rounds:2}}],
        wires:[{id:'wire_a',kind:'target',source:'loop_a',target:'holder',source_port:'end',target_port:'invoke'}]},
    };
    const reads = [];
    let revision = fixture.revision;
    await page.route('http://localhost/**', async route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/rpc') {
        const {instruction,args} = route.request().postDataJSON();
        if (instruction === 'ListTemplates') return route.fulfill({json:{templates:[]}});
        assert.equal(instruction,'GetLineage');
        assert.equal(args.lineage_id,fixture.lineage_id);
        reads.push(args);
        const lineage = structuredClone(fixture);
        if (!args.function_block_id) {
          lineage.revision = revision;
          lineage.nodes.push({id:'other',title:'Unrelated resident'});
        } else assert.equal(args.function_block_id,'block_a');
        return route.fulfill({json:{lineage}});
      }
      if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:await fs.readFile(path.join(assets,'template_workshop_panel.html'))});
      if (!url.pathname.startsWith('/static/')) return route.fulfill({status:404});
      const file = path.join(assets,url.pathname.slice('/static/'.length));
      const type = file.endsWith('.css') ? 'text/css' : 'application/javascript';
      try { return await route.fulfill({contentType:type,body:await fs.readFile(file)}); }
      catch (err) { if (err.code === 'ENOENT') return route.fulfill({status:404}); throw err; }
    });
    await page.goto('http://localhost/');
    await page.evaluate(async () => {
      await import('/static/portal_state.js');
      await import('/static/portal_text.js');
      await import('/static/portal_i18n.js');
      await import('/static/portal_ui_primitives.js');
      const {loadGraphVendor} = await import('/static/portal_graph_vendor.mjs');
      await loadGraphVendor(path => path);
      const {LineageDutyWorkshop} = await import('/static/lineage_duty_workshop.js');
      const execute = async (instruction,args) => (await fetch('/rpc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({instruction,args})})).json();
      window.workshop = LineageDutyWorkshop.mount({root:document.querySelector('.templateWorkshop'),lineageId:'lineage_a',functionBlockId:'block_a',execute});
      await workshop.load();
    });
    assert.equal(await page.locator('[data-duty-version]').textContent(),'v17');
    assert.ok(await page.locator('.hatgNode[data-node-id="loop_a"]').count());
    assert.ok(await page.locator('.hatgNode[data-node-id="holder"]').count());
    assert.deepEqual(reads,[{lineage_id:'lineage_a',function_block_id:'block_a'}]);
    const chooser = page.getByText('引用已有对象',{exact:true});
    revision++;
    await chooser.click();
    await page.locator('#workshopError').getByText('Lineage 已变化，请重新载入职责').waitFor();
    assert.equal(await page.locator('[data-duty-reference] option[value="other"]').count(),0);
    revision--;
    await chooser.click();
    const select = page.locator('[data-duty-reference]');
    await select.selectOption('other');
    assert.ok(await page.locator('.hatgNode[data-node-id="other"]').count());
    await chooser.click();
    await chooser.click();
    assert.equal(reads.length,3);
  } finally { await browser.close(); }
});
