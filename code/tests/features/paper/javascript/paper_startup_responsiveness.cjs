const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");
// Real Paper page with deliberately pending catalog/analysis reads. A direct
// paper link must start its Reader without waiting for unrelated responses.
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), http = require('node:http');
const engines = require("../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const root = path.resolve(__dirname, "../../../../management_portal");
const html = fs.readFileSync(process.env.PAPER_TEST_DOCUMENT, 'utf8');
const { paperOperations } = require('./paper_operation_fixture.cjs');
const paper = {id:'paper_0123456789ab', title:'Independent Reader', has_pdf:true, pdf_url:'/fixture.pdf', tags:[], authors:[]};
const server = http.createServer((req, res) => {
  const url = new URL(req.url, 'http://fixture');
  if (url.pathname === '/paper') {res.setHeader('Content-Type','text/html');return res.end(html);}
  if (url.pathname === '/paper/reader-assets/reader.html') {
    res.setHeader('Content-Type','text/html');return res.end('<!doctype html><p>Document transport isolated</p>');
  }
  if (url.pathname.startsWith('/static/')) {
    if(url.pathname==='/static/portal_resource_routes.js') {
      res.setHeader('Content-Type','text/javascript');return res.end(fs.readFileSync(process.env.PORTAL_TEST_RESOURCE_ROUTES));
    }
    const file = fixtureStaticPath('.' + url.pathname);
    if (file.startsWith(root + path.sep) && fs.existsSync(file) && fs.statSync(file).isFile()) {
      res.setHeader('Content-Type', file.endsWith('.css') ? 'text/css' : /\.m?js$/.test(file) ? 'text/javascript' : 'application/octet-stream');
      return res.end(fs.readFileSync(file));
    }
    res.statusCode=404;return res.end();
  }
  let data = {};
  if (url.pathname.endsWith('/me')) data={username:'fixture',user:{username:'fixture'},authenticated:true,principal:{kind:'user',id:'fixture'}};
  if (url.pathname.endsWith('/papers/detail')) data={paper,loaded_sections:['base']};
  if (url.pathname.endsWith('/semantic-searches')) data={searches:[]};
  if (url.pathname.endsWith('/collector-jobs')) data={jobs:[]};
  if (url.pathname.includes('navigation')) data={modules:[]};
  res.setHeader('Content-Type','application/json');res.end(JSON.stringify(data));
});
(async () => {
  await new Promise(resolve=>server.listen(0,'127.0.0.1',resolve));
  const browser=await engines[process.env.PAPER_TEST_BROWSER || "chromium"].launch({headless:true});
  try {
    for (const catalogFails of [false,true]) {
      const page=await browser.newPage();page.setDefaultTimeout(5000);
      const errors=[];page.on('pageerror',error=>errors.push(error.message));
      page.on('dialog',async dialog=>{errors.push(dialog.message());await dialog.dismiss();});
      const requests=[];page.on('request',request=>{if(!request.url().includes('/static/'))requests.push(new URL(request.url()).pathname+new URL(request.url()).search);});
      let releaseCatalog, releaseAnalysis, catalogRequested=false, analysisRequested=false;
      const catalogGate=new Promise(resolve=>releaseCatalog=resolve), analysisGate=new Promise(resolve=>releaseAnalysis=resolve);
      await paperOperations(page, {
        async SyncPaperLibrary() {
          catalogRequested=true;
          await catalogGate;
          return catalogFails ? {error:'Catalog temporarily unavailable'}
            : {upserts:[paper],removed:[],favorite_ids:[],cursor:{page:1},reset:true,more:false};
        },
        async GetPaperDetail({sections}) {
          if (sections === 'base') return {paper,loaded_sections:['base']};
          analysisRequested=true;
          await analysisGate;
          return {paper,analysis:{body:'Analysis arrived'},summary:{content:''},loaded_sections:['analysis','summary']};
        },
      });
      try {
        await page.goto(`http://127.0.0.1:${server.address().port}/paper?paper=${paper.id}`,{waitUntil:'domcontentloaded'});
        await page.waitForSelector('.paperReadingDialog iframe');
        assert(catalogRequested && analysisRequested,'background requests start while Reader becomes usable');
        await page.evaluate(()=>window.originalReader=document.querySelector('.paperReadingDialog iframe'));
        releaseAnalysis();
        await page.waitForFunction(()=>document.querySelector('#analysisReaderContent')?.textContent.includes('Analysis arrived'));
        await page.evaluate(()=>window.originalPanels=document.querySelector('.readerGrid'));
        await page.evaluate(()=>{window.reportedErrors=[];const original=PortalUI.alertError;PortalUI.alertError=(error,...args)=>{reportedErrors.push(error.stack||String(error));return original(error,...args);};});
        releaseCatalog();
        await page.waitForFunction(failed=>failed
          ? document.querySelector('#libraryMeta')?.textContent.includes('Catalog temporarily unavailable')
          : document.querySelector('#libraryMeta')?.textContent.includes('1'),catalogFails);
        await page.waitForTimeout(150);
        assert(await page.evaluate(()=>originalReader===document.querySelector('.paperReadingDialog iframe')), 'late data must retain the Reader document');
        assert(await page.evaluate(()=>originalPanels===document.querySelector('.readerGrid')), 'catalog settlement must not rebuild the open paper');
        assert.deepEqual(errors,[]);
        console.log(`PASS direct Reader starts before catalog/analysis; catalog ${catalogFails?'failure':'success'} retains document and panels`);
      } catch(error) {
        console.error(JSON.stringify({errors,reported:await page.evaluate(()=>window.reportedErrors),requests,header:await page.locator('#libraryMeta').innerText(),workspace:await page.locator('#workspaceMain').innerText(),dialogs:await page.locator('.paperReadingDialog').count()}));
        throw error;
      } finally {releaseCatalog();releaseAnalysis();await page.close();}
    }
    const searchPage = await browser.newPage();
    searchPage.setDefaultTimeout(5000);
    try {
      const searches = Array.from({length:80}, (_, i) => ({
        search_id: "search_" + i, query:"Saved query " + i, status:"done", result_count:1,
      }));
      await paperOperations(searchPage, {

        SyncPaperLibrary: () => ({cursor:{page:1}, reset:true, more:false, upserts:[], removed:[], favorite_ids:[]}),
        ListPaperLibrary: ({semantic}) => ({papers:[], folders:[], filters:{}, favorite_ids:[],
          summary:{semantic_search:semantic ? searches[0] : null}}),
      });
      await searchPage.route('**/api/instructions/execute', async route => {
        const body = route.request().postDataJSON();
        if (body.instruction !== 'ListCatalogSemanticSearches') return route.fallback();
        assert.equal(body.arguments.resource_scope, 'paper');
        return route.fulfill({json:{status:'committed',result:{searches}}});
      });
      await searchPage.goto(`http://127.0.0.1:${server.address().port}/paper?scope=library`);
      await searchPage.locator('[data-semantic-select="search_79"]').waitFor({state:"attached"});
      await searchPage.locator('#paperLibraryTrigger [data-activity-view="library"]').hover();
      const work = await searchPage.evaluate(async () => {
        const panel = document.getElementById("semanticSearchList");
        const input = document.getElementById("searchInput");
        const originalHistoryRow = panel.querySelector("[data-semantic-select]");
        let historyReplacements = 0, documentScans = 0;
        const historyObserver = new MutationObserver(records => { historyReplacements += records.length; });
        historyObserver.observe(panel, {childList:true});
        const queryAll = document.querySelectorAll;
        document.querySelectorAll = function (selector) {
          if (selector === "button,a.portalButton,[data-portal-tooltip]") documentScans++;
          return queryAll.call(this, selector);
        };
        try {
          for (const query of ["p", "pa", "pap", "pape", "paper"]) {
            input.value = query;
            input.dispatchEvent(new Event("input", {bubbles:true}));
          }
          // Cross the observer delivery and one rendering frame without a time threshold.
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          return {historyReplacements, documentScans,
            keptHistoryRow: originalHistoryRow === panel.querySelector("[data-semantic-select]")};
        } finally {
          historyObserver.disconnect();
          document.querySelectorAll = queryAll;
        }
      });
      console.log("Paper search render work:", JSON.stringify(work));
      assert.deepEqual(work, {historyReplacements:0, documentScans:0, keptHistoryRow:true});
      const optedOut = await searchPage.evaluate(async () => {
        const inserted = document.createElement("section");
        inserted.innerHTML = '<button title="Paper control">Paper control</button><div class="message"><button>Message control</button></div>';
        document.getElementById("paperPageFrame").append(inserted);
        const outside = document.createElement("button");
        document.body.append(outside);
        try {
          await new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)));
          return [...inserted.querySelectorAll("button"), outside].map(button => button.dataset.portalTooltipOptOut === "1");
        } finally {
          inserted.remove();
          outside.remove();
        }
      });
      assert.deepEqual(optedOut, [true, false, false]);
      await searchPage.locator("details:has(#semanticSearchList) > summary").click();
      await searchPage.locator('[data-semantic-select="search_0"]').click();
      assert.equal(await searchPage.locator(".portalSemanticItem.active").count(), 1);
      await searchPage.locator("#searchInput").fill("another query");
      assert.equal(await searchPage.locator(".portalSemanticItem.active").count(), 0);
      assert.equal(await searchPage.locator("[data-semantic-select]").count(), 80);
    } finally { await searchPage.close(); }

    const page = await browser.newPage();
    let actor = "alice", revision = 1, gate = Promise.resolve(), unlock = () => {};
    const cursors = [];
    await page.route("**/api/me", r => r.fulfill({json:{username:actor, principal:{id:actor}}}));
    const handlers = {
      ListPaperLibrary() { throw new Error("unexpected full catalog request"); },
      async SyncPaperLibrary(request) {
      assert.equal(request.principal, actor);
      cursors.push(request.cursor);
      await gate;
      const row = {...paper, title: actor + "-" + revision, has_pdf: false, review_count: 1};
      const reset = !request.cursor;
      return {cursor:{revision}, reset, more:false, removed:[],
        upserts:request.cursor?.revision === revision ? [] : [row], ...(reset ? {favorite_ids:[]} : {})};
      },
    };
    await paperOperations(page, handlers);
    await page.addInitScript(() => {
      window.catalogRowWrites = 0;
      const put = IDBObjectStore.prototype.put;
      IDBObjectStore.prototype.put = function (...args) {
        if (this.name === "rows") window.catalogRowWrites++;
        return put.apply(this, args);
      };
    });
    try {
      await page.goto(`http://127.0.0.1:${server.address().port}/paper?scope=library`);
      await page.getByText("alice-1", {exact:true}).first().waitFor();
      revision++;
      gate = new Promise(resolve => {unlock = resolve;});
      await page.reload({waitUntil:"domcontentloaded"});
      await page.getByText("alice-1", {exact:true}).first().waitFor();
      assert.equal(await page.evaluate(() => catalogRowWrites), 0);
      unlock();
      await page.getByText("alice-2", {exact:true}).first().waitFor();
      assert.equal(await page.evaluate(() => catalogRowWrites), 1);
      actor = "bob";
      await page.reload();
      await page.getByText("bob-2", {exact:true}).first().waitFor();
      assert.deepEqual(cursors, [null,{revision:1},null]);
      console.log("PASS cached startup, one-row background patch, account isolation");
      // Search against a warm catalog while the authoritative full-text search is pending.
      const many = Array.from({length:4877}, (_, i) => ({...paper, id:"paper_"+i.toString(16).padStart(12,"0"),
        tags:["tag-"+i%2353], title:i===0?"CLIP fixture":"Fixture "+i, venue:"Venue "+i%24, year:2020+i%5, has_pdf:false}));
      handlers.SyncPaperLibrary = () => ({
        cursor:{revision:3},reset:true,more:false,upserts:many,removed:[],favorite_ids:[]});
      let releaseQuery;
      let pending = new Promise(resolve => {releaseQuery = resolve;});
      handlers.ListPaperLibrary = async ({q}) => {
        if (!q) throw Error("unexpected full catalog read");
        await pending;
        return {papers:[{...many[0],title:"authoritative match"}],folders:[],filters:{},
          favorite_ids:[],summary:{visible_count:1,paper_count:4877}};
      };
      try {
        await page.reload();
        await page.waitForFunction(()=>document.querySelector('#libraryMeta').textContent.includes("4877"));
        await page.locator('#paperLibraryTrigger [data-activity-view="library"]').hover();
        const search = page.locator("#searchInput");
        await page.evaluate(()=>{window.initialTag=document.querySelector("#tagFilter").options[1];});
        await search.pressSequentially("clip", {delay:40});
        await page.locator(".paperRow").filter({hasText:"CLIP fixture"}).first().waitFor();
        assert.equal(await page.locator(".paperRow").count(),1);
        await search.press("Enter");
        await search.click({timeout:2000});
        releaseQuery();
        await page.locator(".paperRow").filter({hasText:"authoritative match"}).first().waitFor();
        assert(await page.evaluate(()=>window.initialTag === document.querySelector("#tagFilter").options[1]));
        const history = page.locator("details:has(#semanticSearchList) > summary");
        await history.click({timeout:2000});
        assert(await history.evaluate(button=>button.parentElement.open));
        await search.fill("");
        await page.waitForFunction(()=>document.querySelectorAll(".paperRow").length===100);
        pending = new Promise(resolve => {releaseQuery = resolve;});
        await search.fill("clip");
        await search.press("Enter");
        const candidate = page.locator(".paperRow").filter({hasText:"CLIP fixture"}).first();
        await candidate.waitFor();
        await page.locator("#toggleLibraryPaneBtn").click();
        const box = await candidate.boundingBox();
        await page.mouse.move(box.x + 20, box.y + 20);
        await page.mouse.down();
        const formal = page.waitForResponse(response => {
          if (new URL(response.url()).pathname !== "/api/tools/execute") return false;
          const call = response.request().postDataJSON();
          return call.operation === "ListPaperLibrary" && call.arguments.input.q === "clip";
        });
        releaseQuery();
        await formal;
        await page.waitForTimeout(150);
        assert(await candidate.isVisible(), "preserve the pressed candidate until pointer release");
        const detail = page.waitForRequest(request => new URL(request.url()).pathname === "/api/tools/execute"
          && request.postDataJSON().operation === "GetPaperDetail");
        await page.mouse.up();
        assert.equal((await detail).postDataJSON().arguments.input.id, many[0].id);
        console.log("PASS 4877 cached papers: responsive keyword preview, authoritative results and local clear");
      } finally {releaseQuery();}
    } finally {unlock();await page.close();}
  } finally {await browser.close();server.closeAllConnections();server.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
