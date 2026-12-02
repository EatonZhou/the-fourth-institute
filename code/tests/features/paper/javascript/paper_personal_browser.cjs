const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const {chromium, firefox} = require("../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const root = path.resolve(__dirname, "../../../..");
const html = `<!doctype html><meta charset="utf-8"><div id="folderTree">repository</div><div id="workspaceMain"></div>
<script src="/static/portal_state.js"></script><script src="/static/portal_text.js"></script><script src="/static/portal_i18n.js"></script><script src="/static/portal_ui_primitives.js"></script><script src="/static/paper_library_view.js"></script><script src="/static/paper_artifact_presentation.js"></script><script src="/static/paper_personal.js"></script><script src="/static/paper_reader.js"></script>
<script>
window.state={username:'alice',principalId:'alice',favoriteIds:new Set(),favoritePending:new Set(),favoriteRevision:0,selectedId:'paper_000000000001',mode:'reader',paperTreeExpansion:{},libraryRenderLimit:200};
window.calls=[];window.renders=[];
window.PortalWorkbench={layout:{bindSplitter:()=>()=>{}}};
window.PortalPreview={mountZoom:()=>({dispose(){},setEnabled(){}})};
const ids=['paper_000000000001','paper_000000000002'];
const saved=new Set();
window.PortalInstructionClient={execute:async(name,args={})=>{
 if(name==='ListPaperArchives')return {archives:[{name:'',saved:saved.has(args.paper_id)}]};
 if(name==='SetPaperFavorite'){
   if(args.favorite)saved.add(args.paper_id);else saved.delete(args.paper_id);
   calls.push({name,args});return {};
 }
 throw Error(name);
}};
const api={request:async(url,options)=>{calls.push({url,options});
if(url.includes('recent-reading/open'))return {};
if(url.includes('recent-reading'))return url.includes('cursor=next')?{papers:[{id:ids[1],title:'Second',favorite:false}],next_cursor:''}:{papers:[{id:ids[0],title:'First',favorite:false}],next_cursor:'next'};
if(url.includes('favorite=1'))return {papers:[...saved].map(id=>({id,title:'First'}))};
throw Error(url);}};
window.openPaper=async id=>{await reader.cancelPdfRendering();state.selectedId=id;state.mode='reader';state.detail={paper:{id,title:'Fixture',pdf_url:'/fixture.pdf'}};reader.renderReaderMode();};
const deps=Object.fromEntries(PortalPaperReader.dependencies.map(k=>[k,()=> '']));
Object.assign(deps,{$:id=>document.getElementById(id),state,esc:String,md:String,detailSectionsLoaded:()=>true,alertError:()=>{}});
window.reader=PortalPaperReader.createReader(deps);
const viewDeps=Object.fromEntries(PortalPaperLibraryView.dependencies.map(k=>[k,()=>{}]));
Object.assign(viewDeps,{$:deps.$,state,paperApi:api,esc:PortalUIPrimitives.escapeHtml,
 paperTags:()=>[],disclosureIcon:e=>e?'-':'+',paperStateHtml:String,isCollectionMode:()=>false});
const library=PortalPaperLibraryView.createLibraryView(viewDeps);
PortalPaperPersonal.mount({state,paperApi:api,renderTree:library.renderTree,syncFavoriteButtons:library.syncFavoriteButtons,
 loadDetail:async id=>{state.selectedId=id;},setMode:mode=>{state.mode=mode;}});
</script>`;
const server=http.createServer((req,res)=>{
  res.setHeader('Content-Type',req.url==='/'?'text/html':'text/javascript');
  if(req.url==='/')return res.end(html);
  if(req.url==='/static/paper_fullscreen_reader.js')return res.end(`export function openReader(config){
    const frame=document.createElement('iframe');config.container().append(frame);
    const instanceId=crypto.randomUUID(), sourceWindow=frame.contentWindow;
    renders.push({ready:()=>config.onReady({instanceId,source:sourceWindow,paperId:config.paper.id,fingerprint:'fixture'})});
    return {instanceId,sourceWindow,paperId:config.paper.id,principal:config.principal,pdfUrl:config.paper.pdf_url,
      close:async()=>{frame.remove();return true;}};
  }`);
  const allowed=['/static/portal_state.js','/static/portal_text.js','/static/portal_i18n.js','/static/portal_ui_primitives.js','/static/paper_library_view.js','/static/paper_artifact_presentation.js','/static/paper_personal.js','/static/paper_reader.js'];
  if(!allowed.includes(req.url)){res.statusCode=404;return res.end();}
  res.end(fs.readFileSync(fixtureStaticPath(req.url)));
});
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));
 try { for(const [name,type] of [['chromium',chromium],['firefox',firefox]]) {
  const browser=await type.launch({headless:true});
  try {
   const page=await browser.newPage({acceptDownloads:true});
   page.setDefaultTimeout(6000);
   page.on('pageerror',e=>console.error(name,e.message));
   await page.goto('http://127.0.0.1:'+server.address().port);
   await page.locator('[data-view=recent]').click();
   await page.locator('[data-row]').first().waitFor();
   const openWrites=()=>page.evaluate(()=>calls.filter(c=>c.url?.endsWith('/open')).map(c=>c.options.body));
   assert.deepEqual(await openWrites(),[]);
   await page.evaluate(()=>window.rowBefore=document.querySelector('[data-row]'));
   async function favorite(enabled){
    await page.locator('[data-rows] [data-paper-favorite]').first().click();
    const box=page.getByRole('checkbox',{name:/默认收藏/});
    await box.setChecked(enabled);
    await page.waitForFunction(value=>state.favoriteIds.has('paper_000000000001')===value,enabled);
    await page.keyboard.press('Escape');
   }
   await favorite(true);
   await favorite(false);
   assert.equal(await page.evaluate(()=>rowBefore===document.querySelector('[data-row]')),true);
   assert.equal(await page.evaluate(()=>state.favoriteRevision),2);
   assert.deepEqual(await page.evaluate(()=>calls.filter(c=>c.name==='SetPaperFavorite').map(c=>c.args)),
     [true,false].map(favorite=>({paper_id:'paper_000000000001',archive:'',favorite})));
   assert.equal(await page.evaluate(()=>state.favoritePending.size),0);
   await page.waitForFunction(()=>document.querySelectorAll('[data-row]').length===2);
   assert.deepEqual(await page.evaluate(()=>calls.filter(c=>c.url?.startsWith('/paper/api/recent-reading?')).map(c=>new URL(c.url,location.href).searchParams.get('cursor'))),['','next']);
   assert.equal(await page.locator('[data-more]').isVisible(),false);
   async function open(id){
    const before=await page.evaluate(()=>renders.length);
    await page.evaluate(id=>openPaper(id),id);
    await page.waitForFunction(n=>renders.length===n+1,before);
   }
   const paper='paper_000000000001', write={paper_id:paper,expected_principal:'alice'};
   await open(paper); await page.evaluate(()=>{renders.at(-1).ready();renders.at(-1).ready();});
   assert.deepEqual(await openWrites(),[write]);
   await open(paper); await page.evaluate(()=>renders.at(-1).ready());
   assert.deepEqual(await openWrites(),[write,write]);
   await open(paper); await page.evaluate(()=>window.late=renders.at(-1));
   await open('paper_000000000002'); await page.evaluate(()=>late.ready());
   assert.deepEqual(await openWrites(),[write,write]);
   // Current render never signals success: load failure must not record.
   await page.evaluate(async()=>{await reader.cancelPdfRendering();renders.at(-1).ready();});
   assert.deepEqual(await openWrites(),[write,write]);
   assert.equal(await page.locator('[data-export]').count(),0,'Personal archive no longer offers BibTeX export');
   await favorite(true);
   await page.locator('[data-view=favorites]').click();
   await page.waitForFunction(()=>document.querySelector('[data-heading]').textContent==='个人档案'&&document.querySelectorAll('[data-row]').length===1);
   await favorite(false);
   await page.waitForFunction(()=>document.querySelectorAll('[data-row]').length===0);
   console.log(name+': personal paging, archive membership, scoped ready generations and retired export controls passed');
  } finally {await browser.close();}
 }} finally {server.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
