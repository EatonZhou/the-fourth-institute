'use strict';
const assert=require('node:assert/strict'),fs=require('node:fs'),path=require('node:path');
const {nativeScript}=require('../../support/native_fixture_modules.cjs');
const code=process.env.TAU_CODE_ROOT||path.resolve(__dirname,'../../..');
const draft=process.env.TAU_REMOTE_DELETE_DRAFT_ROOT||code;
const {chromium}=require(path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const rid='resident_111111111111',other='resident_222222222222';
async function run(browser,patched){
 const context=await browser.newContext(), A=await context.newPage(), B=await context.newPage();
 const reads=[],failures=[],errors=[]; let deleted=false,held=null,hold=false;
 await context.route('**/*',async route=>{
  const request=route.request(),u=new URL(request.url());
  if(request.method()==='GET' && u.pathname==='/lineage'){await route.fulfill({contentType:'text/html',body:'<!doctype html><title>Isolated remote deletion</title>'});return;}
  if(request.method()!=='POST' || u.pathname!=='/api/instructions/execute'){
   errors.push('unexpected fixture route '+u.pathname);return route.abort();
  }
  const {instruction:name,arguments:args}=request.postDataJSON(),id=args.resident_id;
  const commit=result=>route.fulfill({json:{status:'committed',result}});
  if(name==='ApplyLineageChanges'){
   assert.deepEqual(args.operations,[{op:'delete',kind:'resident',id:rid}]);deleted=true;
   return commit({affected_ids:[rid]});
  }
  reads.push({page:request.frame().page()===A?'A':'B',name,id,deleted,transport_id:request.headers()['x-portal-request-id']});
  if(hold && id===other && name==='GetResidentChatProjection'){held=route;return;}
  if(deleted&&id===rid){failures.push({name,id});return route.fulfill({status:404,json:{error:{code:'instruction.not_found'}}});}
  if(name==='GetConversation')return commit({resident:{resident_id:id},cursor:1,messages:[],input_states:[],state:{status:'idle'}});
  if(name==='GetResidentNavigationTarget')return commit({resident_id:id});
  if(name==='GetResidentChatProjection')return commit({resident_id:id,resident:{resident_id:id},allows:{RestartSession:false},chat_workspace:{actions:{runtime_settings:false}}});
  errors.push('unexpected instruction '+name);return route.abort();
 });
 for(const p of [A,B]){
  p.on('pageerror',e=>errors.push(e.message));await p.goto('http://localhost/lineage?resident='+rid);
  await p.evaluate(()=>{
   window.PortalI18n={t:x=>x,message:x=>x,requestLanguage:()=> 'en'};
   window.PortalUIPrimitives={randomUUID:()=>crypto.randomUUID()};
   window.PortalEvents={watchResident:()=>()=>{}};window.updates=[];
  });
  for(const file of ['portal_api.js','portal_instruction_client.js','portal_resident_service.mjs','resident_projection.js','resident_protocol.js','portal_resident_runtime_controller.js']){
   const source=path.join(patched&&file==='portal_resident_service.mjs'?draft:code,'management_portal/static',file);
   await p.addScriptTag(file.endsWith('.mjs')?{content:nativeScript(source)}:{path:source});
  }
 }
 try{
  await A.evaluate(async rid=>{
   window.conversation=PortalResidentProtocol.acquire(rid,x=>updates.push({consumer:'conversation',type:x.type,code:x.error?.code}),{load:false});
   window.runtime=PortalResidentRuntimeController.bind(rid,{onState:x=>updates.push({consumer:'runtime',error:x.error})});
   await Promise.all([conversation.load(),runtime.load(),PortalResidentProjection.load(rid)]);
   window.stopProjection=PortalResidentProjection.subscribe(rid,x=>updates.push({consumer:'projection',code:x.error?.code}));
  },rid);
  const initial=reads.length;
  assert(reads.some(r=>r.name==='GetConversation' && r.id===rid));
  assert(reads.some(r=>r.name==='GetResidentChatProjection' && r.id===rid));
  await B.evaluate(rid=>PortalResidentService.remove({resident_id:rid,lineage_id:'lineage_test'}),rid);
  await A.evaluate(({rid,patched})=>window.dispatchEvent(new CustomEvent('portal:change',{detail:{resident_changes:{[rid]:patched?['deleted','identity']:['identity']}}})),{rid,patched});
  await A.waitForFunction(()=>updates.some(x=>x.consumer==='conversation'&&x.type==='error')&&updates.some(x=>x.consumer==='projection'&&x.code)&&updates.some(x=>x.consumer==='runtime'&&x.error));
  if(patched){assert.equal(failures.length,0);assert.equal(reads.length,initial);}
  else{assert.deepEqual(failures.map(x=>x.name).sort(),['GetConversation','GetResidentChatProjection','GetResidentChatProjection']);}
  // A normal identity change must still refresh a live target.
  await A.evaluate(other=>PortalResidentProjection.load(other),other);
  const beforeOther=reads.length;
  await A.evaluate(other=>{window.stopOther=PortalResidentProjection.subscribe(other,()=>{});window.dispatchEvent(new CustomEvent('portal:change',{detail:{resident_changes:{[other]:['identity']}}}));},other);
  await A.waitForFunction(other=>!!PortalResidentProjection.peek(other),other);
  assert.equal(reads.length,beforeOther+1);
  if(patched){
   await A.evaluate(other=>Promise.all([PortalResidentService.navigationTarget(other),PortalResidentService.navigationTarget(other)]),other);
   const navigation=reads.filter(x=>x.name==='GetResidentNavigationTarget' && x.id===other);assert.equal(navigation.length,2);assert(navigation.every(x=>x.transport_id));assert.notEqual(navigation[0].transport_id,navigation[1].transport_id);
   // A response started before the tombstone must not repopulate a deleted target.
   hold=true;await A.evaluate(other=>{window.late=PortalResidentService.projection({residentId:other}).then(()=>({ok:true}),e=>({code:e.code}));},other);
   const deadline=Date.now()+5000;
   while(!held && Date.now()<deadline)await new Promise(r=>setTimeout(r,5));
   assert(held,'the projection read must still be in flight');
   await A.evaluate(other=>window.dispatchEvent(new CustomEvent('portal:change',{detail:{resident_changes:{[other]:['deleted','identity']}}})),other);
   await held.fulfill({json:{status:'committed',result:{resident_id:other}}});assert.equal((await A.evaluate(()=>late)).code,'resident.deleted');
  }
  assert.deepEqual(errors,[]);
  return {patched,original_consumers:['runtime','conversation','projection'],initial_reads:initial,post_delete_http_404s:failures.length,unrelated_identity_refresh:true,late_response_guard:patched,document_count:2,scope:'isolated browser; transport and notifications are fixtures, not AU evidence'};
 }finally{await context.close();}
}
(async()=>{const browser=await chromium.launch({headless:true,args:['--no-sandbox']});try{for(const patched of (process.env.TAU_COMPARE_BASELINE?[false,true]:[true]))console.log(JSON.stringify(await run(browser,patched)));}finally{await browser.close();}})().catch(e=>{console.error(e);process.exitCode=1;});
