'use strict';
const fs = require('node:fs'), path = require('node:path'), http = require('node:http');
const {execFileSync} = require('node:child_process');
const assert = require('node:assert/strict');
const {chromium} = require(process.env.PORTAL_PLAYWRIGHT_MODULE);
const root = path.resolve(__dirname, '../../..');
const evidence = process.env.G7_EVIDENCE;
const loads = new Map();
const repo = '/opt/tfi/the-fourth-institute-dev';
const baseline = '7e4124b0c';
const pageHtml = `<!doctype html><meta charset="utf-8"><style>body{margin:20px;font:16px sans-serif}.canvas{position:relative;width:700px;height:400px}.hatgWorld{position:absolute;width:1280px;height:900px}.templatePlacementPreview{position:absolute;width:700px;height:400px}pre{white-space:pre-wrap}</style><h1>G7 shared tools</h1><div id="graph"></div><pre id="result"></pre><script>window.PortalCompatibility={identifier:x=>x};</script><script src="/static/portal_text.js"></script><script src="/static/portal_ui_primitives.js"></script><script src="/static/portal_overlay.js"></script><script src="/static/portal_ui.js"></script>`;
const server = http.createServer((req,res) => {
  const pathname = new URL(req.url,'http://localhost').pathname;
  if(pathname==='/'){res.setHeader('Content-Type','text/html');return res.end(pageHtml);}
  if(pathname==='/retry.js') {server.attempts=(server.attempts||0)+1;if(server.attempts===1){res.writeHead(503);return res.end('retry');}res.setHeader('Content-Type','text/javascript');return res.end('window.retryLoaded=(window.retryLoaded||0)+1;');}
  if(!pathname.startsWith('/static/') || pathname.includes('..')){res.writeHead(404);return res.end();}
  const relative='management_portal'+pathname;
  try {
    const local=path.join(root,relative);
    // Vendor bytes are installed assets, not tracked source; pin what is read.
    const vendor=/^\/static\/(vendor|projection_libraries)\//.test(pathname);
    const data=fs.existsSync(local)?fs.readFileSync(local):vendor?fs.readFileSync(path.join(repo,'code',relative)):execFileSync('git',['show',baseline+':code/'+relative],{cwd:repo,maxBuffer:20e6});
    loads.set(relative,require('node:crypto').createHash('sha256').update(data).digest('hex'));
    res.setHeader('Content-Type',/\.json$/.test(pathname)?'application/json':/\.css$/.test(pathname)?'text/css':'text/javascript');res.end(data);
  }catch(e){res.writeHead(404);res.end(String(e));}
});
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r));
  const browser=await chromium.launch({headless:true});
  try {
    const page=await browser.newPage({viewport:{width:1100,height:850}}), errors=[];
    page.on('pageerror',e=>errors.push(e.message));
    await page.goto(`http://127.0.0.1:${server.address().port}`);
    const result=await page.evaluate(async()=>{
      const {default:J}=await import('/static/portal_json.mjs');
      const model={date:new Date('2020-01-01Z'),nan:NaN,missing:undefined,rows:[{name:'a'}]};
      const copy=J.clone(model);copy.rows[0].name='b';
      const cycle={};cycle.self=cycle;
      const rejects=value=>{try{J.clone(value);return false;}catch{return true;}};
      const cloning={original:model.rows[0].name,date:copy.date,nan:copy.nan,missing:'missing'in copy,optional:J.cloneOptional(undefined)===undefined,strict:rejects(undefined),cycle:rejects(cycle),bigint:rejects(1n)};
      const {default:W}=await import('/static/portal_workbench.mjs');
      const store=W.storage.createMemoryStore({layout:{ids:['a']}});const saved=store.read();saved.layout.ids.push('b');
      const workbench={isolated:store.read().layout.ids.length===1};
      const {loadGraphVendor}=await import('/static/portal_graph_vendor.mjs');await loadGraphVendor(x=>x);
      const {LineageTemplateGraph:G}=await import('/static/lineage_template_graph.js');
      const {LineageTemplateWorkshopDraft:D}=await import('/static/lineage_template_workshop_draft.js');
      const history=D.history();history.reset({title:'a'});history.record({title:'b'});const undo=history.undo();undo.title='changed';const redo=history.redo();
      const source={roles:[],components:[],wires:[],match:[]};const viewState={};
      const mount=G.mount({root:document.querySelector('#graph'),body:()=>source,readOnly:true,viewState});
      const view=mount.placementView();view.controller.setTransform({x:11,y:12,k:.8},{duration:0});view.controller.setTransform({x:21,y:22,k:.9},{duration:0});
      await new Promise(r=>setTimeout(r,30));const camera={...viewState.camera};
      let calls=0;const preview=G.placementPreview(view,source,()=>calls++);
      preview.move({clientX:50,clientY:60});view.controller.setTransform({x:31,y:32,k:1},{duration:0});view.controller.setTransform({x:41,y:42,k:1.1},{duration:0});
      await new Promise(r=>setTimeout(r,30));const coalesced=calls;
      view.controller.setTransform({x:51,y:52,k:1.2},{duration:0});preview.destroy();mount.destroy();
      await new Promise(r=>setTimeout(r,30));const teardown={calls,coalesced,empty:!document.querySelector('#graph').children.length};
      await import('/static/lineage_invocation_inspector.mjs');await import('/static/lineage_primitive_inspector.mjs');
      await import('/static/lineage_templates.js');await import('/static/lineage_template_workshop.js');await import('/static/lineage_duty_workshop_model.js');await import('/static/hatg_panel.js');
      const first=PortalUIPrimitives.loadAsset('/retry.js');const second=PortalUIPrimitives.loadAsset('/retry.js');const same=first===second;
      let failed=false;try{await first;}catch{failed=true;}await PortalUIPrimitives.loadAsset('/retry.js');await PortalUIPrimitives.loadAsset('/retry.js');
      const loader={same,failed,loaded:window.retryLoaded};
      const formatting={empty:PortalUI.formatBytes(null,{emptyFallback:''}),kb:PortalUI.formatBytes(1024,{precision:'compact'}),date:PortalUI.formatDateTime('2020-01-01T00:00:00Z',{style:'calendar-date'})};
      const result={cloning,workbench,history:{redo:redo.title},camera,teardown,loader,formatting};document.querySelector('#result').textContent=JSON.stringify(result,null,2);return result;
    });
    assert.deepEqual(result.cloning,{original:'a',date:'2020-01-01T00:00:00.000Z',nan:null,missing:false,optional:true,strict:true,cycle:true,bigint:true});
    assert.equal(result.workbench.isolated,true);assert.equal(result.history.redo,'b');assert.equal(result.camera.x,21);assert.equal(result.camera.k,.9);
    assert.deepEqual(result.teardown,{calls:1,coalesced:1,empty:true});assert.deepEqual(result.loader,{same:true,failed:true,loaded:1});assert.equal(result.formatting.kb,'1.0 KB');assert.equal(result.formatting.empty,'');
    // The existing shared dialog owner remains the real keyboard/focus boundary.
    await page.evaluate(()=>{window.confirmed=undefined;PortalUI.confirm({title:'G7 confirm',message:'Keep shared dialog',confirmLabel:'Continue'}).then(value=>confirmed=value);});
    await page.keyboard.press('Escape');await page.waitForFunction(()=>confirmed===false);
    await page.screenshot({path:path.join(evidence,'shared-tools.png')});assert.deepEqual(errors,[]);
    fs.writeFileSync(path.join(evidence,'browser.json'),JSON.stringify({status:'passed',browser:browser.version(),result,dialog:'Escape cancels',loads:[...loads],errors},null,2));
    console.log(JSON.stringify({status:'passed',browser:browser.version(),result}));
  }finally{await browser.close();await new Promise(r=>server.close(r));}
})().catch(e=>{console.error(e);server.close();process.exitCode=1;});
