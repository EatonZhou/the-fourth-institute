const assert = require('node:assert/strict');
const {chromium} = require('../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const {staticPath} = require('../../../support/frontend_fixture_paths.cjs');

// Capture the native Reader's ready callbacks. The session token, generation,
// principal checks and recent-reading POST are owned by the real Paper modules.
const readerAdapter = `
  export function openReader(options) {
    const {paper, principal} = options;
    const frame = document.createElement('iframe');
    const instanceId = crypto.randomUUID();
    document.body.append(frame);
    const sourceWindow = frame.contentWindow;
    const ready = () => options.onReady({paperId:paper.id, instanceId,
      source:sourceWindow, fingerprint:'fixture-version'});
    captures.push(ready);
    return {paperId:paper.id, pdfUrl:paper.pdf_url, principal, instanceId, sourceWindow,
      close(){frame.remove();return true;}, setFullscreen(){}};
  }`;

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    let conflict = false;
    const posts = [];
    await page.route('http://localhost:10425/**', async route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/') return route.fulfill({contentType:'text/html',body:'<div id="folderTree"></div><main id="workspaceMain"></main>'});
      if (url.pathname === '/static/paper_fullscreen_reader.js') return route.fulfill({contentType:'text/javascript',body:readerAdapter});
      if (url.pathname === '/paper/api/recent-reading/open') {
        assert.equal(route.request().method(), 'POST');
        posts.push(route.request().postDataJSON());
        return route.fulfill({status:conflict ? 409 : 200,json:conflict ? {error:'session_changed'} : {}});
      }
      throw Error('Unexpected request: ' + url.pathname);
    });
    await page.goto('http://localhost:10425/');
    for (const file of ['portal_text.js','portal_i18n.js','portal_ui_primitives.js','paper_library_view.js',
      'paper_artifact_presentation.js','paper_reader.js','paper_personal.js']) await page.addScriptTag({path:staticPath(file)});
    await page.evaluate(() => {
      window.captures = [];
      window.PortalWorkbench = {layout:{bindSplitter:()=>()=>{}}};
      window.state = {principalId:'alice',username:'Alice display',mode:'reader',selectedId:'paper_000000000001',
        favoriteIds:new Set(),favoritePending:new Set()};
      const api = {async request(url,options) {
        if (url.startsWith('/paper/api/recent-reading?')) return {papers:[]};
        const result = await fetch(url,{method:options.method,headers:{'content-type':'application/json'},body:JSON.stringify(options.body)});
        if (!result.ok) throw Object.assign(Error((await result.json()).error),{status:result.status});
        return result.json();
      }};
      const deps = Object.fromEntries(PortalPaperReader.dependencies.map(key=>[key,()=> '']));
      Object.assign(deps,{state,$:id=>document.getElementById(id),esc:String,md:String,detailSectionsLoaded:()=>true});
      window.reader = PortalPaperReader.createReader(deps);
      PortalPaperPersonal.mount({state,paperApi:api,renderTree(){},setMode(){},loadDetail(){}});
    });
    async function open() {
      const index = await page.evaluate(async () => {
        await reader.cancelPdfRendering();
        const index = captures.length;
        state.detail = {paper:{id:state.selectedId,title:'Fixture',pdf_url:'/fixture.pdf'}};
        reader.renderReaderMode();
        return index;
      });
      await page.waitForFunction(i=>captures.length===i+1,index);
      return index;
    }
    async function signal(index) { await page.evaluate(i=>captures[i](),index); }
    let current = await open();
    const saved = page.waitForResponse(r=>r.url().endsWith('/open') && r.status()===200);
    await signal(current); await signal(current); await saved;
    assert.deepEqual(posts,[{paper_id:'paper_000000000001',expected_principal:'alice'}]);
    current = await open();
    await page.evaluate(()=>{state.principalId='bob';}); await signal(current);
    assert.equal(posts.length,1,'changed principal rejects late ready');
    await page.evaluate(()=>{state.principalId='alice';});
    const stale = await open(); current = await open(); await signal(stale);
    assert.equal(posts.length,1,'old generation cannot reacquire identity');
    conflict = true; await signal(current);
    await page.waitForFunction(()=>document.querySelector('[data-status]').textContent.includes('账号已变化'));
    await signal(current); assert.equal(posts.length,2,'409 is not replayed');
    assert.equal(posts[1].expected_principal,'alice'); assert.equal(posts[1].actor,undefined);
    conflict = false; await page.evaluate(()=>{state.username='Renamed display';});
    current = await open(); const final = page.waitForResponse(r=>r.url().endsWith('/open') && r.status()===200);
    await signal(current); await final;
    assert.equal(posts.at(-1).expected_principal,'alice','display name is not authority');
    await page.evaluate(()=>{state.principalId='';}); current = await open();
    await page.evaluate(()=>{state.principalId='alice';}); await signal(current);
    assert.equal(posts.length,3,'a read started before authentication cannot be rebound');
    console.log('PASS principal, generation, actual POST, 409 no replay, no actor authority');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
