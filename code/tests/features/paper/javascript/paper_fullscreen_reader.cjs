// Drive the shipped native Reader. Only document storage and its test principal are simulated.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const {staticPath} = require('../../../support/frontend_fixture_paths.cjs');

const paperId = 'paper_0123456789ab';
const selector = {paper_id:paperId,attachment_id:'fixture',attachment_version:'v1'};
const principal = 'reader-test';
const origin = 'http://localhost:18798';
const upstream = path.resolve(__dirname,'../../../../management_portal/features/paper/reader_app/zotero_prototype/upstream');
const pdf = path.resolve(__dirname,'../../../fixtures/paper-synthetic-means.pdf');

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport:{width:1440,height:960}});
    const versions = new Map([['v1',new Map()],['v2',new Map()]]), legacy = new Map(), batches = [], errors = [];
    const records = versions.get('v1');
    let revision = 0, denySave = false, denyLoad = false;
    page.setDefaultTimeout(10000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.addInitScript({path:path.resolve(__dirname,'../../../../management_portal/static/portal_api.js')});
    await page.addInitScript({path:path.resolve(__dirname,'../../../../management_portal/static/portal_instruction_client.js')});
    await page.route(origin+'/**', async route => {
      const request = route.request(), url = new URL(request.url()), p = url.pathname;
      if (p === '/') return route.fulfill({contentType:'text/html',body:`<!doctype html><meta charset="utf-8">
        <link rel="stylesheet" href="/static/paper.css"><div id="host" style="width:780px;height:560px"></div><button id="open">全屏阅读</button>
        <script>window.PortalI18n={t:s=>s,message:s=>s,requestLanguage:()=>'zh-CN'};</script><script type="module">
        import {openReader} from '/static/paper_fullscreen_reader.js';
        document.querySelector('#open').onclick=()=>{window.reader=openReader({
          paper:{id:'${paperId}',title:'Synthetic fixture',pdf_url:'/fixture.pdf'},
          principal:'${principal}',chat:{width:()=>320},container:window.fromHost?()=>document.querySelector('#host'):undefined,
          onReady:signal=>window.ready=signal.fingerprint});if(window.fromHost)reader.setFullscreen(true);};
        </script>`});
      if (p.startsWith('/static/')) return route.fulfill({path:staticPath(p)});
      if (p.startsWith('/paper/reader-assets/')) {
        const file = path.resolve(upstream,p.slice('/paper/reader-assets/'.length));
        assert.ok(file.startsWith(upstream+path.sep));
        return fs.existsSync(file) ? route.fulfill({path:file}) : route.fulfill({status:404});
      }
      if (p === '/paper/api/highlights') {
        assert.equal(request.method(),'GET','versioned Reader must leave the legacy store unchanged');
        return route.fulfill({json:{highlights:[...legacy.values()]}});
      }
      if (p === '/paper/api/reader/pdf') {
        assert.equal(request.headers()['x-reader-principal'],principal);
        assert.deepEqual(Object.fromEntries(url.searchParams),selector);
        return route.fulfill({path:pdf,contentType:'application/pdf'});
      }
      assert.equal(p,'/api/tools/execute');
      const {operation,arguments:args}=request.postDataJSON();
      assert.equal(args.expected_principal,principal);
      const reply=result=>route.fulfill({json:{status:'committed',result}});
      if (operation === 'OpenPaperReader') {
        assert.equal(args.paper_id,paperId);
        return reply({principal,document:selector});
      }
      const packet={document:selector,revision:String(revision)};
      if (operation==='ReadPaperAnnotations') {
        assert.deepEqual(args.document,selector);
        if (denyLoad) return route.fulfill({status:403,json:{error:{message:'annotation read denied'}}});
        return reply({...packet,annotations:[...versions.get(selector.attachment_version).values()]});
      }
      assert.equal(operation,'CommitPaperAnnotations');
      const batch=args.batch;
      assert.equal(batch.format,'zotero-reader-v1');
      for (const [key,value] of Object.entries(selector)) assert.equal(batch[key],value);
      assert.equal(batch.expected_revision,String(revision));
      batches.push(batch);
      if (denySave) return route.fulfill({status:403,json:{error:'annotation write denied'}});
      for (const item of batch.upserts) records.set(item.id,item);
      for (const id of batch.deletes) records.delete(id);
      return reply({...packet,revision:String(++revision),acknowledged_operation_id:batch.operation_id});
    });
    await page.goto(origin);
    async function start(fromHost=false) {
      await page.evaluate(fromHost=>{window.ready=null;window.fromHost=fromHost;},fromHost);
      await page.locator('#open').click();
      return page.frameLocator('.paperReadingViewer');
    }
    async function open(fromHost=false) {
      const outer=await start(fromHost);
      await page.waitForFunction(()=>window.ready==='v1');
      return outer;
    }
    async function mark(outer) {
      await outer.locator('button.highlight').click();
      const line=outer.frameLocator('iframe').first().locator('.textLayer span').filter({hasText:/\S{5}/}).first();
      const rect=await line.boundingBox();
      await page.mouse.move(rect.x+1,rect.y+rect.height/2);
      await page.mouse.down();await page.mouse.move(rect.x+rect.width-2,rect.y+rect.height/2,{steps:10});await page.mouse.up();
      await outer.locator('[data-sidebar-annotation-id]').first().waitFor();
    }
    const exit=()=>page.getByRole('button',{name:'退出全屏',exact:true}).click();
    const detached=()=>page.locator('dialog').waitFor({state:'detached'});
    const retry=()=>page.getByRole('button',{name:'重试保存'}).click();
    async function until(condition,label) {
      for(let i=0;i<150;i++){if(condition())return;await page.waitForTimeout(50);}
      assert.fail(label);
    }
    let outer=await open(true);
    assert.deepEqual(await page.locator('dialog').boundingBox(),{x:0,y:0,width:1440,height:960});
    await mark(outer);
    await until(()=>records.size===1,'native highlight write');
    const first=structuredClone([...records.values()][0]);
    assert.equal(first.type,'highlight');assert.ok(first.text.trim());
    assert.ok(first.position.rects.length&&first.position.rects.every(r=>r.length===4&&r.every(Number.isFinite)&&r[2]>r[0]&&r[3]>r[1]));
    const frame=page.frames().find(f=>f.url().includes('/pdf/'));
    await frame.evaluate(()=>{PDFViewerApplication.pdfViewer.currentScale=1.5;});
    await page.setViewportSize({width:1200,height:800});
    await frame.waitForFunction(()=>PDFViewerApplication.pdfViewer.currentScale===1.5);
    assert.deepEqual(records.get(first.id),first,'zoom and resize preserve stored PDF coordinates');
    const viewportPoint=()=>frame.evaluate(()=>{const viewer=PDFViewerApplication.pdfViewer,pageIndex=viewer.currentPageNumber;
      const view=viewer.getPageView(pageIndex-1), rect=view.div.getBoundingClientRect(), area=viewer.container.getBoundingClientRect();
      return {pageIndex,point:view.viewport.convertToPdfPoint(area.left+viewer.container.clientLeft-rect.left,area.top+viewer.container.clientTop-rect.top)};
    });
    const beforeLayout=await viewportPoint();
    assert.ok(await page.evaluate(()=>{window.firstPdfFrame=reader.sourceWindow;
      return firstPdfFrame && firstPdfFrame===document.querySelector('.paperReadingViewer').contentWindow;
    }));
    await exit();
    await page.waitForFunction(()=>document.querySelector('dialog').classList.contains('is-embedded'));
    await page.evaluate(()=>reader.setFullscreen(true));
    await page.waitForFunction(()=>!document.querySelector('dialog').classList.contains('is-embedded'));
    await frame.evaluate(()=>new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>requestAnimationFrame(resolve)))));
    assert.ok(await page.evaluate(()=>reader.sourceWindow===window.firstPdfFrame),'layout transition keeps the live Reader');
    const afterLayout=await viewportPoint();assert.equal(afterLayout.pageIndex,beforeLayout.pageIndex);
    assert.ok(afterLayout.point.every((v,i)=>Number.isFinite(v)&&Math.abs(v-beforeLayout.point[i])<3),JSON.stringify({beforeLayout,afterLayout}));
    assert.ok(await page.evaluate(()=>reader.close()));await detached();
    outer=await open();
    let item=outer.locator('[data-sidebar-annotation-id="'+first.id+'"]');
    await item.waitFor();denySave=true;
    await item.focus();await page.keyboard.press('Delete'); await exit();
    await page.getByRole('button',{name:'重试保存'}).waitFor();
    assert.equal(records.size,1);assert.equal(await page.locator('dialog').count(),1);
    const failedDelete=batches.at(-1);assert.deepEqual(failedDelete.deletes,[first.id]);
    denySave=false;await retry();await until(()=>!records.size,'retry deletes');
    assert.deepEqual(batches.at(-1),failedDelete,'retry replays exactly the same delete');
    await page.frames().find(f=>f.url().endsWith('reader.html')).evaluate(()=>window._reader.undo());
    await until(()=>records.size===1,'native undo restored highlight');
    const restored=structuredClone([...records.values()][0]);
    assert.equal(restored.type,first.type);assert.equal(restored.text,first.text);
    assert.deepEqual(restored.position,first.position);
    assert.notEqual(restored.id,first.id,'native undo remaps a deleted annotation');assert.equal(records.has(first.id),false);
    await exit();await detached();outer=await open();
    assert.equal(await outer.locator('[data-sidebar-annotation-id]').count(),1);
    await outer.locator('[data-sidebar-annotation-id="'+restored.id+'"]').waitFor();await exit();await detached();
    // Keep older unsigned records separate from the version-bound annotation store.
    records.clear();legacy.set(first.id,{id:first.id,text:first.text,rects:first.position.rects});
    const legacyBytes=JSON.stringify([...legacy]);versions.get('v2').set(restored.id,restored);
    const otherVersionBytes=JSON.stringify([...versions.get('v2')]);
    const before=batches.length;
    outer=await open();await page.waitForTimeout(700);
    assert.equal(batches.length,before,'opening does not migrate by writing');
    assert.equal(await outer.locator('[data-sidebar-annotation-id]').count(),0,'no unversioned or cross-version annotation in v1');
    denySave=true;await mark(outer);await exit();await page.getByRole('button',{name:'重试保存'}).waitFor();
    assert.equal(records.size,0);const failedAdd=batches.at(-1);
    denySave=false;await retry();await until(()=>records.size===1,'retry adds');
    assert.deepEqual(batches.at(-1),failedAdd);await exit();await detached();
    denyLoad=true;outer=await start();await page.getByRole('status').filter({hasText:'annotation read denied'}).waitFor();
    await page.evaluate(()=>{window.failedDialog=document.querySelector('dialog');});
    assert.equal(await outer.locator('[data-sidebar-annotation-id]').count(),0);
    assert.equal(await outer.frameLocator('iframe').locator('.textLayer').count(),0,'denied snapshot cannot start an editable document');
    assert.equal(await page.getByRole('button',{name:'重试保存'}).count(),0,'load denial is not a write failure');
    assert.equal(await page.locator('.paperReadingViewer').evaluate(el=>el.inert),true,'denied Reader stays inert');
    denyLoad=false;
    await page.getByRole('button',{name:'重新加载',exact:true}).click();
    await page.waitForFunction(()=>window.ready==='v1');
    assert.ok(await page.evaluate(()=>document.querySelector('dialog')===window.failedDialog),'same open session after read retry');
    await outer.locator('[data-sidebar-annotation-id]').first().waitFor();
    const savedId=[...records.keys()][0];
    const annotation=outer.locator('[data-sidebar-annotation-id="'+savedId+'"]');await annotation.locator('header').click();
    await annotation.locator('[contenteditable=true]').last().fill('Edited after authorised reload');
    await exit();await detached();assert.equal(records.get(savedId).comment,'Edited after authorised reload');
    assert.equal(JSON.stringify([...legacy]),legacyBytes);assert.equal(JSON.stringify([...versions.get('v2')]),otherVersionBytes);
    assert.deepEqual(errors,[]);
    console.log('PASS real PDF geometry, render/zoom, native create/delete/undo content, exact retry, revision/principal, no write-on-read, read-denied and in-place read retry');
    console.log('PASS live viewport anchor, remapped native undo identity, untouched legacy and other-version records');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
