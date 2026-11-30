'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {staticPath} = require('../../../support/frontend_fixture_paths.cjs');
const {chromium} = require(process.env.PORTAL_PLAYWRIGHT_MODULE || '../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
(async () => {
  const browser = await chromium.launch({headless:true});
  const calls=[],errors=[],archives=[{name:'',saved:false},{name:'研究 & Notes',saved:false}];
  const tree={folders:[],placements:{}};
  let pendingArchive=true, denied=false, expired=false, holdList=false, releaseList;
  const paper={id:'paper_000000000001',title:'Normal paper',year:2026,venue:'Example'};
  const page=await browser.newPage({viewport:{width:1000,height:800}});
  page.setDefaultTimeout(7000);page.on('pageerror',e=>errors.push(e.message));
  try {
    await page.route('http://fixture/**',async route=>{
      const url=new URL(route.request().url());
      if(url.pathname==='/paper')return route.fulfill({contentType:'text/html',body:'<meta charset="utf-8"><div class="leftBody"><div id="folderTree"></div></div><main id="workspaceMain"></main><button id="picker">Choose archive</button>'});
      if(url.pathname==='/login')return route.fulfill({contentType:'text/html',body:'Login'});
      if(url.pathname==='/api/instructions/execute'){
        const call=route.request().postDataJSON();calls.push(call);
        assert.equal(call.arguments.owner,undefined,'browser keeps authenticated self scope');
        let result={};
        const error=(status,code,message)=>route.fulfill({status,json:{status:'failed',error:{code,message,details:{scope:'personal'},retryable:code==='instruction.projection_pending',commit_state:code==='instruction.projection_pending'?'committed':'not_committed'}}});
        if(expired)return error(401,'instruction.unauthenticated','login expired');
        if(denied)return error(403,'instruction.forbidden','archive denied');
        if(call.instruction==='ListPaperArchives'){
          if(holdList)await new Promise(r=>releaseList=r);
          result={archives};
        }else if(call.instruction==='GetPaperArchiveTree')result=tree;
        else if(call.instruction==='CreatePaperArchive'){
          if(pendingArchive){pendingArchive=false;return error(503,'instruction.projection_pending','pending');}
          archives.push({name:call.arguments.archive,saved:false});result={name:call.arguments.archive};
        }else if(call.instruction==='CreatePaperArchiveFolder'){
          tree.folders.push({id:'folder1',name:call.arguments.name,parent_id:call.arguments.parent_id});result=tree.folders.at(-1);
        }else if(call.instruction==='SetPaperFavorite'){
          archives.find(a=>a.name===call.arguments.archive).saved=call.arguments.favorite;result={favorite:call.arguments.favorite,paper_id:paper.id};
        }else if(call.instruction==='PlacePaperInArchive'){
          tree.placements[paper.id]=call.arguments.folder_id;result={paper_id:paper.id,folder_id:call.arguments.folder_id};
        }else assert.fail(call.instruction);
        if(/^(Create|Set|Place)/.test(call.instruction))assert.ok(call.idempotency_key);
        else assert.equal(call.idempotency_key,undefined);
        return route.fulfill({json:{status:'committed',result}});
      }
      if(url.pathname==='/paper/api/recent-reading'||url.pathname==='/paper/api/library')return route.fulfill({json:{papers:[paper],next_cursor:''}});
      assert.fail('unexpected legacy business request '+url.pathname);
    });
    await page.goto('http://fixture/paper');
    await page.evaluate(()=>{
      const tag=(s,...v)=>s.reduce((a,x,i)=>a+x+(v[i]??''),'');
      window.PortalI18n={t:String,message:String,text:tag,html:tag,requestLanguage:()=> 'original',locale:()=> 'en'};
      window.PortalCompatibility={identifier:String};
    });
    for(const f of ['portal_ui_primitives.js','portal_ui.js','portal_overlay.js','portal_api.js','portal_instruction_client.js','paper_library_view.js','paper_personal.js'])await page.addScriptTag({path:staticPath(f)});
    await page.addStyleTag({path:staticPath('paper.css')});
    await page.evaluate(()=>{
      window.state={principalId:'alice',favoriteIds:new Set(),favoritePending:new Set(),favoriteRevision:0,mode:'library',paperNavigationRoute:{kind:'list'},paperTreeExpansion:{},paperTreeRenderLimit:200,libraryRenderLimit:200};
      const paperApi=window.PortalAPI;
      const deps=Object.fromEntries(PortalPaperLibraryView.dependencies.map(k=>[k,()=>{}]));
      Object.assign(deps,{$:id=>document.getElementById(id),state,paperApi,esc:PortalUIPrimitives.escapeHtml,paperTags:()=>[],disclosureIcon:e=>e?'-':'+',paperStateHtml:String,isCollectionMode:()=>false});
      const library=PortalPaperLibraryView.createLibraryView(deps);
      PortalPaperPersonal.mount({state,paperApi,renderTree:library.renderTree,renderLibraryMode:library.renderLibraryMode,syncFavoriteButtons:library.syncFavoriteButtons,loadDetail:async()=>{},setMode:()=>{}});
      document.getElementById('picker').onclick=e=>PortalPaperPersonal.openArchivePicker('paper_000000000001',e.target);
    });
    await page.waitForFunction(()=>state.paperPersonalLists?.recent?.length===1);
    await page.locator('[data-view=favorites]').click();
    await page.locator('[data-archive] option').nth(1).waitFor({state:'attached'});
    await page.locator('[data-archive]').selectOption('研究 & Notes');
    await page.locator('[data-directory-open=""]').waitFor();
    page.once('dialog',d=>d.accept('新库 & A'));await page.locator('[data-new-archive]').click();
    await page.waitForFunction(()=>document.querySelector('[data-archive]').value==='新库 & A');
    const creation=calls.filter(c=>c.instruction==='CreatePaperArchive');
    assert.equal(creation.length,2);assert.equal(creation[0].idempotency_key,creation[1].idempotency_key);assert.deepEqual(creation[0].arguments,{archive:'新库 & A'});
    await page.locator('[data-new-folder]').click();
    await page.locator('[data-portal-prompt-input]').fill('取消');
    await page.keyboard.press('Escape');
    assert.equal(calls.filter(c=>c.instruction==='CreatePaperArchiveFolder').length,0);
    await page.locator('[data-new-folder]').click();
    await page.locator('[data-portal-prompt-input]').fill('  目录 & 一  ');
    await page.locator('[data-portal-prompt-accept]').click();
    await page.locator('[data-directory-open=folder1]').waitFor();
    assert.deepEqual(calls.find(c=>c.instruction==='CreatePaperArchiveFolder').arguments,{archive:'新库 & A',parent_id:'',name:'目录 & 一'});
    await page.locator('#picker').click();
    const check=page.locator('.paperArchiveMenu label').filter({hasText:'新库 & A'}).locator('input');
    await check.check();await page.waitForFunction(()=>!document.querySelector('.paperArchiveMenu input:disabled'));
    assert.deepEqual(calls.find(c=>c.instruction==='SetPaperFavorite').arguments,{paper_id:paper.id,archive:'新库 & A',favorite:true});
    await page.locator('.paperArchiveMenu label').filter({hasText:'新库 & A'}).locator('xpath=following-sibling::button[1]').click();
    await page.locator('.paperArchiveMenu select').selectOption('folder1');
    await page.getByRole('button',{name:'移入此目录',exact:true}).click();
    await page.waitForFunction(()=>!document.querySelector('.paperArchiveMenu button:disabled'));
    assert.deepEqual(calls.find(c=>c.instruction==='PlacePaperInArchive').arguments,{archive:'新库 & A',paper_id:paper.id,folder_id:'folder1'});
    denied=true;await check.uncheck();
    await page.waitForFunction(()=>document.querySelector('.paperArchiveMenu').textContent.includes('archive denied'));
    assert.equal(await check.isChecked(),true,'failed write rolls checkbox back');
    denied=false;await page.keyboard.press('Escape');
    holdList=true;await page.locator('#picker').click();
    await page.waitForFunction(()=>document.querySelector('.paperArchiveMenu').textContent.includes('加载'));
    while(!releaseList)await new Promise(r=>setTimeout(r,5));
    await page.evaluate(()=>{state.principalId='bob';dispatchEvent(new Event('portal:paper-principal-changed'));});
    releaseList();holdList=false;
    await page.waitForFunction(()=>!document.querySelector('.paperArchiveMenu'));
    assert.equal(await page.locator('[data-archive] option').count(),0,'old actor response does not refill new actor selection');
    if(process.env.G5_EVIDENCE)await page.screenshot({path:path.join(process.env.G5_EVIDENCE,'paper-archives.png')});
    expired=true;await page.locator('#picker').click();await page.waitForURL('**/login');
    assert.deepEqual(errors,[]);
    if(process.env.G5_EVIDENCE)fs.writeFileSync(path.join(process.env.G5_EVIDENCE,'paper-archives.json'),JSON.stringify({browser:browser.version(),calls,errors,checks:['normal archive group','same-key retry','unicode parameters','write denial rollback','actor race','401']},null,2));
    console.log('PASS Paper complete archive ISA consumer: normal routes, parameters, same-key retry, denial rollback, account race, 401');
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
