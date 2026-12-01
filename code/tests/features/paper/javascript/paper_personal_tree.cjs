const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");
const assert=require('node:assert/strict'), fs=require('node:fs'),path=require('node:path');
const {chromium,firefox}=require("../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const evidence=process.env.PAPER_TREE_EVIDENCE_DIR;
async function capture(page,name){
 if(evidence){
  fs.mkdirSync(evidence,{recursive:true});
  await page.screenshot({path:path.join(evidence,name+'.png')});
 }
}
(async()=>{for(const [name,type] of [['chromium',chromium],['firefox',firefox]]){
 const browser=await type.launch({headless:true});try{
 const page=await browser.newPage({viewport:{width:900,height:720}});
 await page.setContent('<meta charset="utf-8"><section class="leftBody" style="width:380px;height:650px;overflow:auto"><div id="folderTree">UNCHANGED GLOBAL TREE</div></section><button id="paperFavoriteBtn"></button><iframe id="reader"></iframe><div id="chat">UNCHANGED CHAT</div>');
 for(const file of ['paper_library_view.js','paper_personal.js'])await page.addScriptTag({path:fixtureStaticPath(file)});
 await page.evaluate(()=>{
 window.PortalI18n={t:x=>x,html:(s,...v)=>s.reduce((a,x,i)=>a+x+(v[i]??''),'')};window.calls=[];window.opens=[];window.reader=document.querySelector('#reader');
 window.PortalI18n.text=window.PortalI18n.html;
 window.state={principalId:'A',selectedId:'p0',favoriteIds:new Set(),favoritePending:new Set(),paperTreeExpansion:{},paperTreeRenderLimit:200};
 const papers=Array.from({length:51},(_,i)=>({id:'p'+i,title:'Synthetic recent '+i,venue:'CoRL',year:i%2?2025:2026,projects:['Robotics'],session:i<50?'General':'RoboLab',has_pdf:true}));
 const esc=x=>String(x).replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
 const archives=new Map([['',new Set(['p0','p1'])]]);
 const record=operation=>{
   calls.push(operation);
   if(state.principalId==='B')throw Error('synthetic denied');
 };
 let mutation=0;
 window.PortalUIPrimitives={randomUUID:()=>'paper-tree-'+(++mutation)};
 window.PortalInstructionClient={execute:async(operation,args={},options={})=>{
   record(operation);
   switch(operation){
     case 'ListPaperArchives':
       return {archives:[...archives].map(([name,ids])=>({name,saved:ids.has(args.paper_id)}))};
     case 'GetPaperArchiveTree':
       return {folders:[],placements:{}};
     case 'CreatePaperArchive':
       if(!options.idempotencyKey)throw Error('Missing create key');
       archives.set(args.archive,new Set());
       return {name:args.archive};
     case 'SetPaperFavorite':{
       if(!options.idempotencyKey)throw Error('Missing favorite key');
       const ids=archives.get(args.archive);
       if(args.favorite)ids.add(args.paper_id);else ids.delete(args.paper_id);
       return {favorite:args.favorite};
     }
     default:throw Error('Unexpected Paper instruction '+operation);
   }
 }};
 const api={request:async url=>{
   record(url);
   const params=new URL(url,'http://localhost').searchParams;
   if(url.includes('recent-reading'))return url.includes('cursor=next')?{papers:papers.slice(50),next_cursor:''}:{papers:papers.slice(0,50),next_cursor:'next'};
   return {papers:papers.filter(p=>archives.get(params.get('archive')||'').has(p.id))};
 }};
 const deps=Object.fromEntries(PortalPaperLibraryView.dependencies.map(k=>[k,()=>{}]));Object.assign(deps,{$:id=>document.getElementById(id),state,paperApi:api,esc,disclosureIcon:e=>e?'▾':'▸',paperStateHtml:x=>x,isCollectionMode:()=>false});
 const view=PortalPaperLibraryView.createLibraryView(deps);
 PortalPaperPersonal.mount({state,paperApi:api,renderTree:view.renderTree,syncFavoriteButtons:view.syncFavoriteButtons,loadDetail:async id=>opens.push(id),setMode:()=>{}});
 });
 await page.waitForFunction(()=>document.querySelectorAll('[data-row]').length===51);
 assert.equal(await page.locator('[data-export]').count(),0);
 assert.equal(await page.locator('.folderCount').first().textContent(),'51');
 assert.deepEqual(await page.locator('[data-row]').evaluateAll(es=>es.slice(0,3).map(e=>e.dataset.row)),['p0','p1','p2']);
 assert.deepEqual(await page.locator('[data-scope]').evaluateAll(es=>es.map(e=>e.textContent)),['全库','个人']);
 assert.equal(await page.locator('[data-scope=personal]').getAttribute('aria-pressed'),'true');
 const initialCalls=await page.evaluate(()=>calls.length);
 await page.locator('[data-personal-query]').fill('ＳＹＮＴＨＥＴＩＣ 50');
 assert.equal(await page.locator('[data-row]').count(),1,'keyword search includes second page and normalizes full width/case');
 assert.equal(await page.locator('[data-row]').getAttribute('data-row'),'p50');
 await page.locator('.paperYearFilter summary').click();
 await page.locator('[data-personal-query]').fill('');
 await page.locator('[data-personal-year] input[value="2026"]').check();
 assert.equal(await page.locator('[data-row]').count(),26);
 await page.locator('[data-personal-year] input[value="2025"]').check();
 assert.equal(await page.locator('[data-row]').count(),51);
 await page.locator('[data-personal-venue]').selectOption('CoRL');
 await page.locator('[data-personal-query]').fill('absent-keyword');
 assert.equal(await page.locator('[data-row]').count(),0);
 assert.equal(await page.locator('[data-status]').textContent(),'没有符合筛选条件的论文');
 assert.equal(await page.evaluate(()=>calls.length),initialCalls,'local filters do not issue requests');
 await page.locator('[data-view=favorites]').click();
 await page.waitForFunction(()=>document.querySelectorAll('[data-row]').length===2);
 assert.equal(await page.locator('[data-personal-query]').inputValue(),'');
 const afterFavorites=await page.evaluate(()=>calls.length);
 await page.locator('[data-view=recent]').click();
 assert.equal(await page.locator('[data-personal-query]').inputValue(),'absent-keyword');
 await page.locator('[data-personal-clear]').click();
 assert.equal(await page.locator('[data-row]').count(),51);
 assert.equal(await page.evaluate(()=>calls.length),afterFavorites,'restoring and clearing cached filters stays local');
 await page.locator('[data-paper-tree-toggle]').first().click();
 await page.locator('[data-view=favorites]').click();await page.waitForFunction(()=>document.querySelectorAll('[data-row]').length===2);
 assert.equal(await page.locator('.folderCount').first().textContent(),'2');
 await page.locator('[data-personal-query]').fill('recent 0');
 await page.locator('[data-rows] [data-paper-favorite]').first().click();
 await page.locator('.paperArchiveMenu input').first().uncheck();
 await page.waitForFunction(()=>document.querySelectorAll('[data-row]').length===0);
 await page.keyboard.press('Escape');
 assert.equal(await page.locator('[data-status]').textContent(),'没有符合筛选条件的论文');
 await page.locator('[data-personal-clear]').click();
 assert.equal(await page.locator('.folderCount').first().textContent(),'1');
 await page.locator('[data-view=recent]').click();await page.locator('[data-view=favorites]').click();assert.equal(await page.locator('[data-row]').count(),1,'cached favorites do not resurrect removed rows');await page.locator('[data-view=recent]').click();assert.equal(await page.locator('[data-paper-tree-toggle]').first().getAttribute('aria-expanded'),'false');
 await page.locator('[data-paper-tree-toggle]').first().click();
 await page.locator('[data-scope=repository]').click();assert.equal(await page.locator('#folderTree').textContent(),'UNCHANGED GLOBAL TREE');
 await page.locator('[data-scope=personal]').click();
 assert(await page.evaluate(()=>reader===document.querySelector('#reader')&&opens.length===0&&document.querySelector('#chat').textContent==='UNCHANGED CHAT'));
 assert.equal(await page.locator('[data-layout]').count(),0);
 assert.equal(await page.locator('[data-paper-tree-toggle] strong').first().textContent(),'Robotics');
 await page.locator('[data-view=favorites]').click();
 page.once('dialog',dialog=>dialog.accept('Robotics'));
 await page.locator('[data-new-archive]').click();
 await page.waitForFunction(()=>document.querySelector('[data-archive]').value==='Robotics');
 assert.equal(await page.locator('[data-row]').count(),0);
 await page.locator('[data-view=recent]').click();
 await page.locator('[data-row=p1] [data-paper-favorite]').click();
 await page.locator('.paperArchiveMenu input').nth(1).check();
 assert(await page.locator('.paperArchiveMenu input').first().isChecked());
 await page.keyboard.press('Escape');
 await page.locator('[data-view=favorites]').click();
 await page.waitForFunction(()=>document.querySelector('[data-row=p1]'));
 assert.equal(await page.locator('[data-row]').count(),1);
 await page.addStyleTag({path:path.resolve(__dirname,'../../../../management_portal/features/paper/static/paper.css')});
 assert.equal(await page.locator('[data-heading]').isVisible(),false);
 assert.equal(await page.locator('[data-personal-query]').evaluate(el=>el.closest('label').querySelector('span').textContent),'搜索');
 assert.equal(await page.locator('.paperPersonalFilters').evaluate(el=>getComputedStyle(el).borderBottomWidth),'0px');
 assert.equal(await page.locator('[data-row]').first().evaluate(el=>getComputedStyle(el).borderBottomWidth),'0px');
 await capture(page,name);
 if(name==='chromium'){
  await page.addScriptTag({path:path.resolve(__dirname,'../../../../management_portal/static/portal_translations.js')});
  await page.evaluate(()=>{const dict=window.__PORTAL_TRANSLATIONS__;window.PortalI18n.t=x=>dict[x]?.en||x;
   document.querySelectorAll('[data-portal-i18n-text]').forEach(el=>el.textContent=PortalI18n.t(el.dataset.portalI18nText));
   document.querySelectorAll('[data-portal-i18n-attrs]').forEach(el=>Object.entries(JSON.parse(el.dataset.portalI18nAttrs)).forEach(([k,v])=>el.setAttribute(k,PortalI18n.t(v))));
   dispatchEvent(new CustomEvent('portal:language-changed'));});
  assert.equal(await page.locator('[data-personal-query]').evaluate(el=>el.closest('label').querySelector('span').textContent),'Search');
  await capture(page,'en');
 }
 await page.evaluate(()=>{state.principalId='B';dispatchEvent(new CustomEvent('portal:paper-principal-changed'));});
 await page.waitForFunction(()=>document.querySelector('[data-status]').textContent==='synthetic denied');assert.equal(await page.locator('[data-row]').count(),0);
 assert.equal(await page.locator('[data-personal-query]').inputValue(),'');
 console.log(name+': PASS exact scoped multipage counts/order, scope expansion, favorites removal, unchanged Reader/Chat, account error, no Bib downloads');
 }finally{await browser.close();}}
})().catch(e=>{console.error(e);process.exit(1)});
