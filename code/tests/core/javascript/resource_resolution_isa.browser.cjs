'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {staticPath}=require('../../support/frontend_fixture_paths.cjs');
const {chromium}=require(process.env.PORTAL_PLAYWRIGHT_MODULE || '../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
(async()=>{
 const browser=await chromium.launch({headless:true});const calls=[],errors=[];
 let status=200,kind='workspace',skill='Lab & QA 操作',hold=false,release;
 const page=await browser.newPage();page.on('pageerror',e=>errors.push(e.message));page.setDefaultTimeout(5000);
 try{
  await page.route('http://fixture/**',async route=>{
   const url=new URL(route.request().url());
   if(url.pathname==='/api/instructions/execute'){
    const call=route.request().postDataJSON();calls.push(call);assert.equal(call.instruction,'ResolveResource');assert.equal(call.idempotency_key,undefined);
    if(hold)await new Promise(r=>release=r);
    return route.fulfill({status,json:status===200?{status:'committed',result:{resource:kind==='workspace'?{title:'Workspace title',attributes:{path:'/fixture/workspace'}}:{name:'Device title',operation_skill:skill,network:{host:'fixture'},description:'Device description'},target:{resource_type:kind,exists:true,device_id:'device_000000000001',observation:{status:'online'}}}}:{status:'failed',error:{code:'instruction.forbidden',message:'denied',details:{source:'fixture'}}}});
   }
   if(url.pathname.endsWith('.mjs'))return route.fulfill({contentType:'text/javascript',body:fs.readFileSync(staticPath(path.basename(url.pathname)),'utf8')});
   if(url.pathname==='/resource/device')return route.fulfill({contentType:'text/html',body:fs.readFileSync(path.resolve(__dirname,'../../../management_portal/web/templates/resource_catalog.html'),'utf8').replace(/<script\b[^>]*>[\s\S]*?<\/script>/g,'').replace(/<link\b[^>]*>/g,'')});
   return route.fulfill({contentType:'text/html',body:'<div id="test">Fixture</div>'});
  });
  async function client(){
   await page.evaluate(()=>{const tag=(s,...v)=>s.reduce((a,x,i)=>a+x+(v[i]??''),'');window.PortalI18n={t:String,message:String,text:tag,html:tag,requestLanguage:()=> 'original'};window.PortalCompatibility={identifier:String};});
   for(const f of ['portal_ui_primitives.js','portal_api.js','portal_instruction_client.js'])await page.addScriptTag({path:staticPath(f)});
  }
  for(const mode of ['classic','module']){
   await page.goto('http://fixture/workspace');await client();
   if(mode==='classic')await page.addScriptTag({path:staticPath('lineage_workbench_preview_links.js')});
   else await page.evaluate(async()=>{window.PortalLineageWorkbenchPreviewLinks=(await import('/static/lineage_workbench_preview_links.mjs')).default;});
   await page.evaluate(()=>{
    const noop=()=>{};window.opened=[];window.current=true;
    const owner=PortalLineageWorkbenchPreviewLinks;
    const deps=Object.fromEntries(owner.dependencies.map(k=>[k,noop]));
    Object.assign(deps,{currentLineageWorkbench:()=>({focusPanel:noop}),showPersonalWorkspaces:()=>({openResource:async x=>opened.push(x)}),apiGet:()=>{throw Error('legacy transport used');}});
    window.links=owner.createPreviewLinks(deps);
    window.openWorkspace=()=>links.openWorkspaceResource('workspace_000000000001',{isCurrent:()=>current}).catch(e=>({message:e.message,status:e.status}));
   });
   assert.equal(await page.evaluate(()=>openWorkspace()),true);
   assert.deepEqual(await page.evaluate(()=>opened),[{workspaceId:'workspace_000000000001',title:'Workspace title',path:'/fixture/workspace'}]);
   status=403;assert.match((await page.evaluate(()=>openWorkspace())).message,/Workspace 已删除/);
   status=200;assert.equal(await page.evaluate(()=>openWorkspace()),true);
   hold=true;await page.evaluate(()=>{window.pending=openWorkspace();});
   while(!release)await new Promise(r=>setTimeout(r,5));
   await page.evaluate(()=>{current=false;});release();release=null;hold=false;
   assert.equal(await page.evaluate(()=>pending),false);assert.equal(await page.evaluate(()=>opened.length),2);
  }
  kind='device';await page.goto('http://fixture/resource/device');await client();
  await page.evaluate(()=>{
   const noop=()=>{};
   window.PortalSite={setTitle:noop};window.PortalUI={createDialogController:()=>({open:noop,close:noop}),toast:noop,formatDateTime:String};
   window.PortalFormControls={bindFilterDropdown:()=>({open:noop,close:noop})};
   window.PortalComponentRecovery={create:()=>({run:noop,guard:f=>f(),isUnavailable:()=>false})};
   window.PortalResourceDetail={createDetailHistory:()=>({acceptCurrent:noop,replace:noop,open:noop,close:noop}),createFrameHost:()=>({snapshot:()=>({}),close:noop}),createLocalHost:options=>{window.deviceOwner=options;return {snapshot:()=>({}),close:noop}}};
  });
  await page.addScriptTag({path:staticPath('resource_catalog.js')});
  await page.evaluate(async()=>{
   const payload={resourceId:'device_000000000001',payload:{resource_id:'device_000000000001',resource_type:'device',title:'Index title',attributes:{}}};
   window.deviceResult=await deviceOwner.load(payload,{signal:new AbortController().signal});
   deviceOwner.present(deviceResult);
   deviceOwner.modal.hidden=false;
   deviceOwner.initialFocus.hidden=false;
  });
  assert.equal(await page.evaluate(()=>deviceResult.resolution.record.name),'Device title');
  assert.equal(await page.evaluate(()=>deviceResult.resolution.observation.status),'online');
  assert.match(await page.locator('body').innerText(),/Device description/);
  if(process.env.G5_EVIDENCE)await page.screenshot({path:path.join(process.env.G5_EVIDENCE,'device-resolution.png')});
  const skillLink=page.locator('.deviceDetailHero a[href^="/resource/skill?"]');
  assert.equal(new URL(await skillLink.getAttribute('href'),page.url()).searchParams.get('q'),skill);
  skill=undefined;
  await page.evaluate(async()=>deviceOwner.present(await deviceOwner.load({resourceId:'device_000000000001',payload:{resource_id:'device_000000000001'}})));
  assert.equal(await skillLink.count(),0);
  status=403;await page.evaluate(async()=>{window.failedDevice=await deviceOwner.load({resourceId:'device_000000000001',payload:{resource_id:'device_000000000001'}});});
  assert.equal(await page.evaluate(()=>failedDevice.resolution),null);assert.equal(await page.evaluate(()=>failedDevice.warning),'denied');
  status=401;await page.evaluate(()=>{deviceOwner.load({resourceId:'device_000000000001',payload:{}});});await page.waitForURL('**/login');
  assert.deepEqual(errors,[]);
  if(process.env.G5_EVIDENCE)fs.writeFileSync(path.join(process.env.G5_EVIDENCE,'resource-resolution.json'),JSON.stringify({browser:browser.version(),calls,errors,coverage:['workspace classic/module opening, denial, retry, late selection','device local-host loader and real renderer, observation/record adaptation, denial warning, shared 401'],notCovered:['device refresh after SSH mutation','full workbench loading/bootstrap']},null,2));
  console.log('PASS Workspace classic/module + device local detail ISA resolution');
 }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
