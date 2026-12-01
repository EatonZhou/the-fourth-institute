'use strict';
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const catalog = require('../../../management_portal/static/portal_translations.json');
const template = JSON.parse(fs.readFileSync(0, 'utf8'));
(async () => {
  const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const { origin, pathname } = new URL(route.request().url());
      if (origin !== 'http://family.test') return route.abort();
      if (pathname === '/') return route.fulfill({ contentType: 'text/html',
        body: '<!doctype html><div id="shelf"></div><div id="canvas"></div>' });
      if (pathname.startsWith('/static/') && /\.(?:m?js|json)$/.test(pathname)) return route.fulfill({
        contentType: pathname.endsWith('.json') ? 'application/json' : 'text/javascript',
        path: fixtureStaticPath(pathname.slice('/static/'.length)),
      });
      return route.abort();
    });
    await page.goto('http://family.test/');
    await page.evaluate(translations => {
      window.PortalCompatibility = { identifier: key => 'fixture-' + key };
      window.__PORTAL_TRANSLATIONS__ = translations;
    }, catalog);
    for (const name of ['portal_text','portal_state','portal_i18n','portal_ui_primitives',
      'portal_overlay','portal_ui','portal_detail_surface']) {
      await page.addScriptTag({url: '/static/' + name + '.js'});
    }
    await page.evaluate(async template => {
      const { loadGraphVendor } = await import('/static/portal_graph_vendor.mjs');
      await loadGraphVendor(window.PortalUIPrimitives.staticAssetUrl);
      const { LineageTemplates } = await import('/static/lineage_templates.js');
      // Account groups have their own fixed sample. Exercise the production
      // parameter renderer/reader here with the actual ISA template schema.
      template.behavior.roles = [];
      window.applied = [];
      window.controller = LineageTemplates.mount({
        shelf:document.querySelector('#shelf'), canvas:document.querySelector('#canvas'),
        getContext:()=>({lineage_id:'lineage_fixture',residents:[]}), resolveTarget:()=>null,
        toast:()=>{}, request:async (name,args)=>{
          if (name==='GetTemplate') return {template};
          if (name==='ApplyTemplate') { applied.push(args); return {summary:'Done'}; }
          throw new Error('Unexpected instruction '+name);
        },
      });
      await controller.apply(template.template_id,{kind:'selection',resident_ids:['resident_fixture']});
    }, template);
    assert.equal(await page.locator('[data-apply-parameter="auto_migrate"]').count(), 0);
    await page.waitForFunction(()=>applied.length===1);
    assert.equal(await page.evaluate(()=>applied[0].parameters), undefined);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify(await page.evaluate(()=>applied[0].parameters || {})));
  } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
