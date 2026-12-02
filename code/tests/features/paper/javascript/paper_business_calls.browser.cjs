'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { staticPath } = require('../../../support/frontend_fixture_paths.cjs');
const portal = path.resolve(__dirname, '../../../../management_portal');
const { chromium } = require(path.join(portal, 'features/test_framework/tau_runtime/node_modules/playwright'));
const pageHtml = fs.readFileSync(path.join(portal,'features/paper/templates/paper.html'), 'utf8')
  .replace('<head>', '<head><script src="/static/portal_site.js"></script>')
  .replace('data-portal-feature-page="paper"', 'src="/static/paper_page.mjs" data-portal-feature-page="paper"');
const who = {username: 'alice', principal: {id: 'alice',kind: 'user'}, access: {allows: {}}};
(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  const wires = [], legacy = [], errors = [], missing = [];
  page.setDefaultTimeout(8000);
  page.on('pageerror', e => errors.push(e.stack));
  try {
    await page.addInitScript(bootstrap => { window.__PORTAL_IDENTITY_BOOTSTRAP__ = bootstrap; }, who);
    await page.route('**/*', async route => {
      const p = new URL(route.request().url()).pathname;
      if (p === '/paper') return route.fulfill({contentType: 'text/html', body: pageHtml});
      if (p === '/static/portal_site.js') {
        const script = fs.readFileSync(staticPath(p),'utf8');
        return route.fulfill({contentType:'text/javascript',body:script+'({site_name:"Portal",storage_namespace:"fixture",paths:{},compatibility:{browser_identifiers:{},format_namespaces:[]}});'});
      }
      if (p.startsWith('/static/')) {
        const file = staticPath(p);
        if (fs.existsSync(file)) return route.fulfill({path: file,contentType:
          p.endsWith('.css')?'text/css':p.endsWith('.json')?'application/json':'text/javascript'});
        if (p === '/static/portal_resource_routes.js') return route.fulfill({contentType:'text/javascript',
          body:'window.PortalResourceRoutes={schema:"tfi.resource-portal-routes.v1",routes:[],text_resource_types:[],identity_parameters:[]};'});
        missing.push(p);
        return route.fulfill({status:404});
      }
      if (p.startsWith('/paper/api/') || p.startsWith('/chat-workspace/api/')) legacy.push(p);
      if (p === '/api/tools/execute') {
        const body = route.request().postDataJSON();
        assert.equal(body.tool,'builtin:paper');
        assert.equal(route.request().method(),'POST');
        wires.push(body);
        if (body.operation === 'RegisterPaperFromPage') return route.fulfill({status:503,json:{
          status:'failed',error:{code:'instruction.owner_unavailable',message:'Retry submission'}}});
        const paper = {id:'paper_0123456789ab',title:'Catalog sample',year:2026};
        const data = {
          ListRecentPaperReading:{papers:[paper],next_cursor:''},
          ListPaperLibrary:{papers:[paper],total:1,offset:0,limit:100},
          SyncPaperLibrary:{papers:[paper],total:1},
          ListPaperResearchChats:{slots:[],legacy:[]},
          ListPaperCollectionJobs:{jobs:[]},
          GetPaperApiDocs:{endpoints:[{method:'GET',path:'/paper',purpose:'Paper contract'}]},
        };
        return route.fulfill({json:{status:'committed', result:{value:data[body.operation] || {}}}});
      }
      if (p === '/api/instructions/execute' && route.request().postDataJSON().instruction === 'ListCatalogSemanticSearches') {
        assert.equal(route.request().postDataJSON().arguments.resource_scope, 'paper');
        return route.fulfill({json:{status:'committed', result:{searches:[]}}});
      }
      if(p==='/api/me') return route.fulfill({json:who});
      if(p.includes('/events')) return route.fulfill({contentType:'text/event-stream',body:''});
      return route.fulfill({json:{status:'committed',result:{},...who}});
    });
    await page.goto('http://localhost/paper');
    await page.waitForFunction(() => !!document.querySelector('[data-personal-tabs]'));
    await page.locator('#paperLibraryTrigger [data-activity-view="recent"]').click();
    await page.waitForFunction(()=>document.querySelector('.paperPersonal [data-rows]')?.textContent.includes('Catalog sample'));
    assert.ok(wires.some(w=>w.operation==='ListRecentPaperReading'));
    assert.ok(wires.some(w=>w.operation==='ListPaperLibrary' || w.operation==='SyncPaperLibrary'));
    await page.locator('#newPaperBtn').click();
    await page.locator('#paperForm input[name=title]').fill('Retry sample');
    for (let attempt = 0; attempt < 2; attempt++) {
      const response = page.waitForResponse(r => r.url().endsWith('/api/tools/execute') &&
        r.request().postDataJSON().operation === 'RegisterPaperFromPage');
      await page.locator('#submitPaperBtn').click();
      assert.equal((await response).status(),503);
    }
    const submissions = wires.filter(w=>w.operation==='RegisterPaperFromPage');
    assert.equal(submissions.length,2);
    assert.match(submissions[0].arguments.input.registration_key,/^paper-register:/);
    assert.deepEqual(submissions[0],submissions[1]);
    assert.deepEqual(legacy,[]);
    assert.deepEqual(errors,[]);
    console.log(JSON.stringify({browser:browser.version(),operations:wires.map(w=>w.operation),legacy}));
  } catch(e) {
    console.error(JSON.stringify({wires:wires.map(w=>w.operation),legacy,errors,missing}));
    throw e;
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
