const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const {chromium,firefox}=require("../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const root=path.resolve(__dirname,"../../../..");
const html=`<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/paper.css"><div id="folderTree"></div><div id="workspaceMain"></div>
<script src="/static/portal_state.js"></script><script src="/static/portal_text.js"></script><script src="/static/portal_i18n.js"></script><script src="/static/portal_ui_primitives.js"></script><script src="/static/paper_library_view.js"></script><script src="/static/paper_artifact_presentation.js"></script><script src="/static/paper_personal.js"></script><script src="/static/paper_reader.js"></script>
<script>
window.state={principalId:'alice',username:'alice',selectedId:'paper_000000000001',mode:'reader',favoriteIds:new Set()};window.writes=[];
window.PortalToolClient={async execute(tool,operation,args){
 if(tool!=='builtin:paper'||args.expected_principal!=='alice')throw Error('Unexpected reader principal');
 const document={paper_id:state.selectedId,attachment_id:'fixture',attachment_version:'v1'};
 if(operation==='OpenPaperReader')return {principal:'alice',document};
 if(operation==='ReadPaperAnnotations')return {document,revision:'0',annotations:[]};
 throw Error(operation);
}};

window.PortalWorkbench={layout:{bindSplitter:()=>()=>{}}};

const deps=Object.fromEntries(PortalPaperReader.dependencies.map(k=>[k,()=> '']));
Object.assign(deps,{$:id=>document.getElementById(id),state,esc:String,md:String,detailSectionsLoaded:()=>true,readerChat:{width:()=>320},alertError:error=>console.error(error)});
window.reader=PortalPaperReader.createReader(deps);
window.prepare=async (url='/fixture.pdf')=>{await reader.cancelPdfRendering();state.detail={paper:{id:state.selectedId,title:'Synthetic',pdf_url:url}};reader.renderReaderMode();};
PortalPaperPersonal.mount({state,paperApi:{request:async(url,options)=>{if(url.endsWith('/open'))writes.push({actor:state.username,...options.body});return {papers:[],warnings:[]}}},loadDetail:async()=>{},setMode:()=>{},renderTree(){}});

</script>`;
const types={'.html':'text/html','.js':'text/javascript','.mjs':'text/javascript','.css':'text/css','.pdf':'application/pdf','.ftl':'text/plain','.wasm':'application/wasm'};
let held=[], nextPdf='/fixture.pdf';
const server=http.createServer((req,res)=>{
 const url=new URL(req.url,'http://local');
 if(url.pathname==='/'){res.setHeader('Content-Type','text/html');return res.end(html);}
 if(url.pathname==='/paper/api/reader/pdf')url.pathname=nextPdf;
 if(url.pathname==='/slow.pdf'){held.push(res);server.emit('held');return;}
 if(url.pathname==='/bad.pdf'){res.statusCode=404;return res.end();}
 const file=url.pathname.startsWith('/paper/reader-assets/')?path.join(root,'management_portal/features/paper/reader_app/zotero_prototype/upstream',url.pathname.slice('/paper/reader-assets/'.length)):url.pathname==='/fixture.pdf'?path.resolve(__dirname, "../../../fixtures/paper-synthetic-means.pdf"):fixtureStaticPath(url.pathname);
 if(!file.startsWith(root)||!fs.existsSync(file)||!fs.statSync(file).isFile()){res.statusCode=404;return res.end();}
 res.setHeader('Content-Type',types[path.extname(file)]||'application/octet-stream');res.end(fs.readFileSync(file));
});
(async()=>{
 await new Promise(r=>server.listen(0,'127.0.0.1',r));
 try{for(const [name,type] of [['chromium',chromium],['firefox',firefox]]){
  const browser=await type.launch({headless:true});
  try{
   const page=await browser.newPage();page.setDefaultTimeout(20000);
   const errors=[];page.on('pageerror',error=>errors.push(error.message));
   await page.goto('http://127.0.0.1:'+server.address().port);
   const full = page.locator('#paperFullscreenBtn');
   const dialog = page.locator('dialog');
   const actualPdf = dialog.frameLocator('iframe').frameLocator('iframe');
   async function openPdf(url) {
     nextPdf=url;
     await page.evaluate(address=>prepare(address),url);
   }
   async function rendered() {
     await actualPdf.locator('.page canvas').first().waitFor();
     await actualPdf.locator('.textLayer span').first().waitFor();
   }
   async function releasePdf() {
     for(const response of held.splice(0)){response.setHeader('Content-Type','application/pdf');response.end(fs.readFileSync(path.resolve(__dirname,'../../../fixtures/paper-synthetic-means.pdf')));}
   }
   // Fullscreen opened before the embedded view receives any PDF bytes.
   let request=new Promise(resolve=>server.once('held',resolve));
   await openPdf('/slow.pdf');await request;await full.click();await releasePdf();await rendered();
   await page.waitForFunction(()=>writes.length===1);
   assert.equal(await page.evaluate(()=>writes[0].paper_id),'paper_000000000001');
   await page.getByRole('button',{name:'退出全屏',exact:true}).click();
   await full.click();await rendered();
   assert.equal(await page.evaluate(()=>writes.length),1,'same Reader across layout transitions');
   await openPdf('/fixture.pdf');await rendered();await page.waitForFunction(()=>writes.length===2);
   await full.click();await rendered();assert.equal(await page.evaluate(()=>writes.length),2);
   // A separate reopened document records again, exactly once.
   await openPdf('/fixture.pdf');await full.click();await rendered();await page.waitForFunction(()=>writes.length===3);
   await openPdf('/bad.pdf');await full.click();await page.locator('dialog [role=status]').getByRole('button',{name:'重新加载',exact:true}).waitFor();
   assert.equal(await page.evaluate(()=>writes.length),3,'failed PDF has no ready');
   // Close while the read is pending. The save barrier completes after the fetch.
   request=new Promise(resolve=>server.once('held',resolve));await openPdf('/slow.pdf');await request;
   await page.evaluate(()=>{window.closing=reader.cancelPdfRendering();});
   await releasePdf();await page.evaluate(()=>closing);await dialog.waitFor({state:'detached'});
   assert.equal(await page.evaluate(()=>writes.length),3,'late ready after closing');
   request=new Promise(resolve=>server.once('held',resolve));await openPdf('/slow.pdf');await request;await full.click();
   const transferred=page.waitForResponse(response=>new URL(response.url()).pathname==='/paper/api/reader/pdf');
   await page.evaluate(()=>{state.username='bob';state.principalId='bob';});await releasePdf();
   assert.equal(await (await transferred).finished(),null);
   await dialog.waitFor({state:'hidden'});
   await page.evaluate(()=>reader.cancelPdfRendering());await dialog.waitFor({state:'detached'});
   assert.equal(await page.evaluate(()=>writes.length),3,'old account render cannot write');
   assert.deepEqual(errors,[]);
   console.log(name+': real PDF fullscreen ready, dedup, reopen, failed/closed/account guards passed');
  }finally{await browser.close();}
 }}finally{for(const response of held.splice(0))response.destroy();server.close();}
})().catch(error=>{console.error(error);process.exitCode=1;server.close();});
