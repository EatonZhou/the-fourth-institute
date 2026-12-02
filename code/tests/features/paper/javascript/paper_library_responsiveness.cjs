const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");
// Whole Paper page and shared UI, with isolated deterministic API responses.
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path'),http=require('node:http');
const engines=require("../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const root=path.resolve(__dirname,"../../../../management_portal");
const {execFileSync}=require('node:child_process');
const html=execFileSync(process.env.TFI_TEST_PYTHON || 'python3',['-c',[
  'import sys',
  'from pathlib import Path',
  'from management_portal.web.frontend_manifest import expand_feature_pages',
  "sys.stdout.buffer.write(expand_feature_pages(Path('management_portal/features/paper/templates/paper.html').read_bytes()))",
].join('\n')],{cwd:path.dirname(root),encoding:'utf8'});
const live=process.env.PAPER_LIBRARY_SNAPSHOT?JSON.parse(fs.readFileSync(process.env.PAPER_LIBRARY_SNAPSHOT)):null;
const detail=process.env.PAPER_DETAIL_SNAPSHOT?JSON.parse(fs.readFileSync(process.env.PAPER_DETAIL_SNAPSHOT)):null;
const papers=live?.papers||Array.from({length:4502},(_,i)=>({id:`paper_${i.toString(16).padStart(12,'0')}`,title:`Fixture paper ${i}`,year:String(2020+i%7),venue:`Fixture ${i%180}`,session:'General',authors:[],tags:['机器学习','具身智能','架构','计算','控制'],has_pdf:false}));
function foldersFor(rows){const venues=new Map();for(const p of rows){if(!venues.has(p.venue))venues.set(p.venue,new Map());const years=venues.get(p.venue);years.set(p.year,(years.get(p.year)||0)+1);}return [...venues].map(([name,years])=>({name,count:[...years.values()].reduce((a,b)=>a+b,0),children:[...years].map(([name,count])=>({name,count,children:[{name:'General',count}]}))}));}
const requests=[];
let favoriteCount=2;
let pdfDelay=0;
const server=http.createServer(async(req,res)=>{
  const url=new URL(req.url,'http://fixture');
  if(url.pathname==='/paper'){res.setHeader('Content-Type','text/html');res.end(html.replace('<head>','<head><script>window.PortalSite={apply(){}};window.__PORTAL_IDENTITY_BOOTSTRAP__={username:"fixture",principal:{kind:"user",id:"fixture"},access:{allows:{}}};</script>'));return;}
  if(url.pathname==='/fixture.pdf'||url.pathname==='/paper/api/reader/pdf'){res.setHeader('Content-Type','application/pdf');const bytes=fs.readFileSync(process.env.PAPER_PDF_FIXTURE||path.resolve(__dirname, "../../../fixtures/paper-synthetic-means.pdf"));setTimeout(()=>res.end(bytes),pdfDelay);return;}
  if(url.pathname.startsWith('/paper/reader-assets/')){
    const assets=path.join(root,'features/paper/reader_app/zotero_prototype/upstream');
    const file=path.resolve(assets,url.pathname.slice('/paper/reader-assets/'.length));
    if(!file.startsWith(assets+path.sep)||!fs.statSync(file,{throwIfNoEntry:false})?.isFile()){res.writeHead(404);return res.end();}
    const types={'.html':'text/html','.js':'text/javascript','.mjs':'text/javascript','.css':'text/css','.json':'application/json','.wasm':'application/wasm','.ftl':'text/plain','.svg':'image/svg+xml','.gif':'image/gif'};
    res.setHeader('Content-Type',types[path.extname(file)]||'application/octet-stream');return res.end(fs.readFileSync(file));
  }
  if(url.pathname==='/static/portal_resource_routes.js'){res.setHeader('Content-Type','text/javascript');res.end('window.PortalResourceRoutes={schema:"tfi.resource-portal-routes.v1",routes:[],text_resource_types:[],identity_parameters:[]};');return;}
  if(url.pathname.includes('/events')){res.writeHead(200,{'Content-Type':'text/event-stream'});res.write(': fixture\n\n');req.on('close',()=>res.end());return;}
  if(url.pathname.startsWith('/static/')){
    const file=fixtureStaticPath(url.pathname);if(!fs.existsSync(file)){res.statusCode=404;res.end();return;}
    res.setHeader('Content-Type',file.endsWith('.css')?'text/css':file.endsWith('.json')?'application/json':'text/javascript');res.end(fs.readFileSync(file));return;
  }
  let operation,args={},tool;
  if(url.pathname==='/api/tools/execute'||url.pathname==='/api/instructions/execute'){
    let body='';for await(const part of req)body+=part;
    const call=JSON.parse(body);
    operation=call.operation||call.instruction;
    args=call.arguments||{};tool=call.tool;
    requests.push(operation);
    const routes={ListPaperLibrary:'/paper/api/library',GetPaperDetail:'/paper/api/papers/detail',ListRecentPaperReading:'/paper/api/recent-reading',ListPaperResearchChats:'/paper/api/research/chats'};
    if(routes[operation]){
      url.pathname=routes[operation];
      for(const [key,value] of Object.entries(call.arguments?.input||{}))url.searchParams.set(key,value);
    }
  } else requests.push(url.pathname+url.search);
  let data={};
  if(url.pathname==='/paper/api/library'){
    const rows=url.searchParams.has('favorite')?papers.slice(0,favoriteCount):papers;
    data={papers:rows,favorite_ids:papers.slice(0,2).map(p=>p.id),filters:{years:['2026'],venues:['Fixture'],tags:[],projects:[]},summary:{paper_count:papers.length,visible_count:rows.length,analysis_count:0,review_count:0},folders:foldersFor(rows)};
    if(live){data.filters=live.filters;if(!url.searchParams.has('favorite'))data.folders=live.folders;}
  } else if(url.pathname==='/paper/api/papers/detail') data={...detail,paper:{...(detail?.paper||papers[0]),id:url.searchParams.get('id')||papers[0].id,has_pdf:true,pdf_url:'/fixture.pdf'},analysis:detail?.analysis||{body:'# Fixture analysis\n\nReading the **fixture** paper.'},summary:{content:'Fixture summary'},loaded_sections:['base','analysis','summary']};
  else if(url.pathname.endsWith('/me')) data={username:'fixture',principal:{kind:'user',id:'fixture'},user:{username:'fixture'},authenticated:true};
  else if(url.pathname.endsWith('/semantic-searches')) data={searches:Array.from({length:20},(_,i)=>({search_id:`search_${i.toString(16).padStart(12,'0')}`,query:'具身智能相关论文 '+i,query_interpretation:'查找相关论文 '+i,status:'done',result_count:i}))};
  else if(url.pathname.endsWith('/collector-jobs')) data={jobs:[]};
  else if(url.pathname.includes('/ccf')) data={venues:[],years:[],papers:[]};
  else if(url.pathname.includes('navigation')) data={modules:[]};
  if(operation==='ListPaperArchives')data={archives:[{name:'',saved:false}]};
  if(operation==='ListRecentPaperReading')data={papers:[],next_cursor:null};
  if(operation==='ListPaperResearchChats')data={principal:'fixture',slots:[],legacy:[]};
  if(operation==='SyncPaperLibrary'){
    assert.equal(tool,'builtin:paper');assert.equal(args.input.principal,'fixture');
    data={upserts:args.input.cursor?[]:papers,removed:[],reset:!args.input.cursor,more:false,cursor:{revision:1},favorite_ids:papers.slice(0,favoriteCount).map(p=>p.id)};
  }
  const nativeReader=['OpenPaperReader','ReadPaperAnnotations'].includes(operation);
  if(nativeReader){
    assert.equal(tool,'builtin:paper');assert.equal(args.expected_principal,'fixture');
    const document=args.document||{paper_id:args.paper_id,attachment_id:'fixture',attachment_version:'v1'};
    data=operation==='OpenPaperReader'?{principal:'fixture',document}:{document,revision:'0',annotations:[]};
  }
  res.setHeader('Content-Type','application/json');res.end(JSON.stringify(operation?{status:'committed',result:tool&&!nativeReader?{value:data}:data}:data));
});
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const browser=await engines[process.env.PAPER_TEST_BROWSER||'chromium'].launch({headless:true});
   const watchdog=setTimeout(()=>{console.error('Browser remained unresponsive',requests.slice(-12));browser.close();},90000);
  try{
    const page=await browser.newPage({viewport:{width:Number(process.env.PAPER_TEST_WIDTH||1440),height:960},locale:'zh-CN'});page.setDefaultTimeout(6000);
    const errors=[];
    page.on('response',response=>{if(response.status()>=400)console.error('Paper HTTP',response.status(),new URL(response.url()).pathname);});
    page.on('pageerror',e=>{errors.push(e.message);console.error('Paper page:',e.message);});
    page.on('console',m=>{if(m.type()==='error') errors.push(m.text().slice(0,250));});
    await page.addInitScript(()=>{
      // Observe responsiveness without replacing or disabling production observers.
      window.__heartbeat=0;
      setInterval(()=>window.__heartbeat++,50);
    });
    await page.goto(`http://127.0.0.1:${server.address().port}/paper?view=list&scope=library`,{waitUntil:'domcontentloaded'});
    const library=page.locator('[data-activity-view="library"]');
    const favorites=page.locator('[data-activity-view="favorites"]');
    const rows=page.locator('#workspaceMain .paperRow');
    const canvas=page.frameLocator('dialog.paperReadingDialog iframe').frameLocator('iframe').locator('.page canvas').first();
    const waitRows=n=>page.waitForFunction(n=>document.querySelectorAll('#workspaceMain .paperRow').length===n,n);
    await waitRows(100);
    assert.match(await page.locator('#libraryMeta').textContent(), /4502/);
    await favorites.click();await waitRows(2);
    await library.click();await waitRows(100);
    await rows.first().click();await canvas.waitFor();
    await page.locator('#paperPdfViewer[aria-busy="false"]').waitFor();
    const initialCanvas=await canvas.elementHandle();
    await page.evaluate(()=>{
      window.__readerBeforeFilter=document.querySelector('#paperPdfViewer');
      window.__analysisBeforeFilter=document.querySelector('#analysisReaderContent');
    });
    for(let round=0;round<3;round++){
      // Hover previews another library in the sidebar; explicitly selecting
      // a scope navigates back to its list and closes the Reader.
      await favorites.hover();
      await page.waitForFunction(()=>document.querySelectorAll('[data-rows] [data-row]').length===2);
      await library.hover();
      await page.waitForFunction(()=>!document.querySelector('#folderTree').hidden);
      assert.equal(await initialCanvas.evaluate(el=>el.isConnected),true,'preview must retain the painted PDF canvas');
      assert.equal(await page.evaluate(()=>window.__readerBeforeFilter===document.querySelector('#paperPdfViewer')
        &&window.__analysisBeforeFilter===document.querySelector('#analysisReaderContent')),true,'sidebar preview retains Reader and analysis');
    }
    await library.click();await waitRows(100);
    favoriteCount=0;
    // A new document loads the updated server-side archive instead of the
    // previously cached populated view.
    await page.reload({waitUntil:'domcontentloaded'});
    await waitRows(100);await favorites.click();
    await page.waitForFunction(()=>document.querySelector('[data-status]')?.textContent==='暂无记录');
    await waitRows(0);
    const heartbeat=await page.evaluate(()=>window.__heartbeat);
    await page.waitForFunction(previous=>window.__heartbeat>previous+2,heartbeat);
    assert.equal(await rows.count(),0);
    await library.click();await waitRows(100);
    await page.locator('[data-left-face="ccf"]').click();
    await page.waitForFunction(()=>document.querySelector('[data-left-face="ccf"]').classList.contains('active'));
    await library.click();await waitRows(100);

    // Leave Reader during its actual PDF request, then during rendering.
    pdfDelay=500;
    await page.goto(`http://127.0.0.1:${server.address().port}/paper?view=list&scope=library`,{waitUntil:'domcontentloaded'});
    const pdfStarted=page.waitForRequest(req=>new URL(req.url()).pathname==='/paper/api/reader/pdf');
    await rows.first().click();await pdfStarted;
    await library.click();await waitRows(100);
    await page.waitForTimeout(700);
    assert.equal(await page.locator('#paperPdfViewer').count(),0,'Late PDF load must not reopen Reader');
    pdfDelay=0;
    for(let round=0;round<3;round++){
      await rows.first().click();await canvas.waitFor();
      await canvas.evaluate(el=>el.ownerDocument.scrollingElement.scrollTop=el.ownerDocument.scrollingElement.scrollHeight);
      await library.hover();await page.waitForTimeout(150);
      await library.click();await waitRows(100);
    }
    assert.deepEqual(errors,[]);
    console.log('PASS Paper library/favorites/PDF lifecycle',process.env.PAPER_TEST_BROWSER||'chromium');
  }finally{clearTimeout(watchdog);await browser.close();server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;server.close();});
