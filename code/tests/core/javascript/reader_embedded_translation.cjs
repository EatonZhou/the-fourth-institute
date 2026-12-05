const fs=require('node:fs'),path=require('node:path'),http=require('node:http'),assert=require('node:assert/strict');
const {chromium,firefox}=require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const app=path.resolve(__dirname,"../../../management_portal/features/paper/reader_app"),esbuild=require(path.resolve(__dirname, "../../../management_portal/features/paper/reader_app/node_modules/esbuild"));
// Actual Zotero renderer and native text selection. Replace PDF storage/API only, using synthetic local PDF.
(async()=>{
const bundle=await esbuild.build({entryPoints:[path.resolve(__dirname, "../../../management_portal/features/paper/reader_app/reader.jsx")],bundle:true,write:false,format:'esm',plugins:[{name:'isolated-pdf-owner',setup(build){
 build.onLoad({filter:/zotero_prototype\/http_transport.js$/},()=>({contents:`export async function openHttpDocument(){return {document:{paper_id:'fixture',attachment_id:'pdf',attachment_version:'v1'},options:{load:async()=>({pdf:new Uint8Array(await (await fetch('/fixture.pdf')).arrayBuffer()),annotations:[],position:{},author:'Fixture'}),save:async()=>{},remove:async()=>{},savePosition:async()=>{}},persistence:{snapshot:()=>({})}}}` }));
}}]});
let posts=0;
const server=http.createServer((req,res)=>{
 const url=new URL(req.url,'http://fixture');
 if(url.pathname==='/'){res.setHeader('content-type','text/html');return res.end(`<meta charset="utf-8"><link rel="stylesheet" href="/paper.css"><div id="host" style="width:800px;height:500px"></div><script>window.PortalI18n={t:x=>x,message:x=>x,requestLanguage:()=>'zh-CN'};window.PortalWorkbench={layout:{bindSplitter:()=>()=>{}}};window.copied=[];Object.defineProperty(navigator,'clipboard',{value:{writeText:async text=>copied.push(text)}});</script><script src="/portal_api.js"></script><script src="/sdk.js"></script><script type="module">import {openReader} from '/reader.js';window.reader=openReader({paper:{id:'fixture',title:'Fixture',pdf_url:'/pdf'},principal:'fixture',container:()=>document.querySelector('#host'),chat:{width:()=>320,mount:()=>()=>{},answers:()=>[]}});</script>`);}
 if(url.pathname==='/reader.js'){res.setHeader('content-type','text/javascript');return res.end(bundle.outputFiles[0].text);}
 if(url.pathname==='/paper.css'){res.setHeader('content-type','text/css');return res.end(fs.readFileSync(path.resolve(__dirname, "../../../management_portal/features/paper/static/paper.css")));}
 if(url.pathname.startsWith('/paper/reader-assets/')){const f=path.join(app,'zotero_prototype/upstream',url.pathname.slice('/paper/reader-assets/'.length));if(fs.existsSync(f)&&fs.statSync(f).isFile()){res.setHeader('content-type',({'.js':'text/javascript','.mjs':'text/javascript','.html':'text/html','.css':'text/css','.wasm':'application/wasm'})[path.extname(f)]||'application/octet-stream');return res.end(fs.readFileSync(f));}res.statusCode=404;return res.end();}
 if(url.pathname==='/fixture.pdf'){res.setHeader('content-type','application/pdf');return res.end(fs.readFileSync(path.resolve(__dirname, "../../fixtures/paper-synthetic-means.pdf")));}
 res.setHeader('content-type','application/json');
 if(url.pathname==='/paper/api/research/chats')return res.end(JSON.stringify({principal:'fixture',selected:{slot_id:'s',state:'bound'}}));
 if(url.pathname==='/portal_api.js'){res.setHeader('content-type','application/javascript');return res.end(fs.readFileSync(path.resolve(app,'../../../static/portal_api.js')));}
 if(url.pathname==='/sdk.js'){res.setHeader('content-type','application/javascript');return res.end(fs.readFileSync(path.resolve(app,'../../../static/portal_instruction_client.js')));}
 if(url.pathname==='/api/tools/execute'){posts++;return res.end(JSON.stringify({status:'committed',result:{task_id:'t'+posts,status:'succeeded',text:'Long translated passage. '.repeat(300),provider:'kimi',cache:'miss'}}));}
 res.end('{}');
});
await new Promise(r=>server.listen(0,'127.0.0.1',r));
try{for(const engine of [chromium,firefox]){const browser=await engine.launch({headless:true});try{
 const page=await browser.newPage({viewport:{width:1100,height:720}});
 page.setDefaultTimeout(15000);
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.goto('http://127.0.0.1:'+server.address().port);
 await page.waitForFunction(()=>document.querySelector('iframe')?.contentDocument?.querySelector('iframe')?.contentDocument?.querySelector('.textLayer span'));
 assert(await page.locator('.paperReadingDialog').evaluate(e=>e.classList.contains('is-embedded')));
 const frame=page.frames()[1];
 await frame.frameLocator('iframe').first().locator('.textLayer span').first().dblclick();
 const button=frame.getByRole('button',{name:'翻译选区',exact:true});
 assert(await button.isVisible(),'embedded selection exposes translation');
 const before=posts;await button.click();
 await page.locator('.paperReaderSidePanel .paperTranslationText').waitFor();
 assert.equal(posts,before+1);
 assert.equal(await page.locator('.paperReadingDialog').evaluate(e=>e.classList.contains('is-embedded')),false);
 await page.getByRole('button',{name:'复制',exact:true}).click();assert.equal(await page.evaluate(()=>copied.length),1);
 await page.getByRole('button',{name:'收起翻译',exact:true}).click();
 await page.getByRole('button',{name:'翻译',exact:true}).click();
 await page.locator('.paperReaderSidePanel:not([hidden]) .paperTranslationText').waitFor();
 assert.equal(posts,before+1,'expansion reuses result');
 assert.deepEqual(errors,[]);
 console.log(engine.name()+': embedded selection -> visible button -> fullscreen translated result -> copy/expand, one request');
 }finally{await browser.close();}}}finally{server.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
