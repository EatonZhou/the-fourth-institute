'use strict';
const { vmScript } = require('./hatg_module_vm.cjs');
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');
const { nativeScript } = require('../../support/native_fixture_modules.cjs');

const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const {babelParse, traverse} = require('./babel_parse.cjs');
const base = path.resolve(__dirname, '../../../management_portal/static');
const tick = () => new Promise(resolve => setImmediate(resolve));
const deferred = () => { let resolve, reject; const promise = new Promise((a,b) => {resolve=a;reject=b;}); return {promise,resolve,reject}; };
const traces = [];
function moduleOwner(file, name, values, globals = {}) {
  const w = {PortalI18n: {t: String, text: (parts,...args) => parts.reduce((s,p,i)=>s+p+(args[i]??''),'')}, ...globals}; w.window=w;
  // A native module is bound under the window name its page consumers read.
  vm.runInNewContext(file.endsWith('.mjs') ? nativeScript(staticPath(file), name) : vmScript(file),w);
  const owner=w[name];return owner[Object.keys(owner).find(k=>k.startsWith('create'))](Object.fromEntries(owner.dependencies.map(k=>[k, k in values?values[k]:(()=>{throw Error('unexpected port '+k);})])));
}
function service(execute, onResidentsDeleted) {
  const w={PortalI18n:{t:String},PortalUIPrimitives:{randomUUID:()=> 'isolated-key'}};w.window=w;
  vm.runInNewContext(fs.readFileSync(path.join(base,'portal_society_service.js'),'utf8'),w);
  return w.PortalSocietyService.createClient({execute,onResidentsDeleted,getRevision:()=>7});
}
async function deletion() {
  const events=[],read=deferred(),write=deferred(),node={id:'R',title:'Fixture'};
  const client=service(async (name,args,controls)=>{events.push({name,args,controls});return name==='GetLineage'?read.promise:write.promise;},
    ids=>events.push({name:'residents-deleted',ids}));
  const state={lineage:{lineage_id:'L',revision:7,nodes:[node],edges:[]},selectedNodeId:'R'};
  const ui=moduleOwner('hatg_resident_dialogs.js','PortalHatgResidentDialogs',{
    state,societyService:client,nodeById:()=>node,currentNode:()=>node,familyForFacade:()=>null,nodeResidentId:n=>n.id,
    clearNodeSelection:()=>events.push({name:'clear-selection'}),setSyncStatus:()=>{},toast:()=>{},
    commitLineage:()=>events.push({name:'render-lineage'}),loadResults:async()=>events.push({name:'read-results'}),
  });
  const removal = ui.removeSelectedNode({nodeId:'R',skipConfirm:true,onConfirmed:()=>events.push({name:'close-menu'})});
  await tick();
  assert.equal(events[0].name, 'close-menu', 'confirmed menu closes before the write settles');
  write.resolve({deleted_resident_ids:['R']});
  assert.equal(await removal,true);
  await tick();assert.equal(events.some(e=>e.name==='render-lineage'),false);
  assert.deepEqual(events.filter(e=>e.name==='residents-deleted').map(e=>e.ids), [['R']],
    'committed delete notifies the sidebar before graph read completes');
  assert.equal(events.filter(e=>e.name==='clear-selection').length,1);
  assert.equal(events.filter(e=>e.name==='ApplyLineageChanges').length,1);
  assert.equal(events.find(e=>e.controls).controls.expectedVersion,7);assert.equal(events.find(e=>e.controls).controls.idempotencyKey,'resident-delete:isolated-key');
  read.resolve({lineage:{lineage_id:'L',revision:8,nodes:[],edges:[]}});await tick();
  assert.equal(events.filter(e=>e.name==='GetLineage').length,1);
  assert.equal(events.filter(e=>e.name==='render-lineage').length,1);traces.push({scenario:'delete-real-dialog',events});
}
async function fork() {
  const events=[],read=deferred(),layout=deferred();
  const client=service(async(name,args,controls)=>{events.push({name,args,controls});return name==='GetLineage'?read.promise:{resident_id:'NEW'};});
  const ui=moduleOwner('lineage_workbench_resident_dialogs.mjs','PortalLineageWorkbenchResidentDialogs',{
    state:{},societyService:client,beginResidentSidebarMutation:()=>events.push({name:'busy-start'}),endResidentSidebarMutation:()=>events.push({name:'busy-end'}),
    currentLineageWorkbench:()=>({getPanel:()=>({applyLineageMutation:async()=>{events.push({name:'apply-layout'});await layout.promise;}})}),
    rememberResidentShortcutSession:()=>{},selectResident:async()=>{events.push({name:'open-chat'});return true;},
    renderAgentList:()=>{},renderFavoriteList:()=>{},
  },{PortalUI:{toast:message=>events.push({name:'error',message})}});
  const action=(async()=>{const response=await client.branchNode({source_resident_id:'R',lineage_id:'L',defer_refresh:true});return ui.completeResidentFork(response,'L');})();
  await action;
  assert.ok(events.some(e=>e.name==='open-chat'), 'confirmed Fork identity opens Chat while the graph is still pending');
  assert.equal(events.some(e=>e.name==='apply-layout'),false);
  read.resolve({lineage:{lineage_id:'L',revision:8,nodes:[{id:'NEW'}]}});
  await tick();
  assert.ok(events.findIndex(e=>e.name==='open-chat')<events.findIndex(e=>e.name==='apply-layout'));
  layout.resolve();
  await tick();
  assert.equal(events.filter(e=>e.name==='ForkResident').length,1);
  assert.equal(events.filter(e=>e.name==='GetLineage').length,1);
  traces.push({scenario:'fork-chat-before-refresh',events});
}
async function opening() {
  const events=[],detail=deferred(),graph=deferred();let ready=false;
  const state={chatTarget:null};const panel={instanceId:()=> 'chat',isReadyFor:()=>ready,target:()=>({lineage_id:'L'})};
  const c={state,residentSelectionRequest:0,window:{PortalState:{}},
    closeChatroomView(){},residentChatTarget:(id,lineage_id)=>({id,lineage_id,key:id}),
    currentAgentChatWorkspace:()=>null,
    currentAgentChatPanel:()=>panel,currentLineageWorkbench:()=>({getPanel:()=>panel,focusPanel(){}}),
    resolveResidentNavigationTarget:async target=>{events.push('resolve-known-route');return target;},
    activeChatTargetId:()=>state.chatTarget?.id,lineageHatgTargetMatches:()=>false,
    syncLineageHatgPanel:async()=>{events.push('graph-start');await graph.promise;events.push('graph-done');},
    syncChatTargetLocation(){},rememberChatWorkspaceBeforeSwitch:()=>false,commitChatTarget:t=>{state.chatTarget=t;},
    beginChatWorkspaceNavigation(){},resetChatRenderState(){},writeLastSelection(){},syncResidentNavigationSelection(){},syncSelectedResidentSurface(){},
    loadDetail:async()=>{events.push('detail-start');await detail.promise;ready=true;events.push('detail-done');},
    publishConversationSelection:()=>events.push('publish'),
  };
  const source=fs.readFileSync(path.join(base,'lineage_workbench_selection.mjs'),'utf8');
  let fn;
  traverse(babelParse(source,'selection.js'), {FunctionDeclaration(p) {
    if (p.node.id.name === 'selectResident') { fn = p.node; p.stop(); }
  }});
  vm.createContext(c);vm.runInContext(source.slice(fn.start,fn.end),c);
  const action=c.selectResident('R',{lineageId:'L',forceView:true,revealInGraph:true});await tick();
  assert.ok(events.includes('detail-start')&&events.includes('graph-start'),'Chat/detail and graph already start concurrently');
  assert.equal(state.favoriteNavigationAddress,'R','opening without a workspace uses the Resident address');
  detail.resolve();assert.equal(await action,true);assert.equal(events.includes('graph-done'),false,'open does not await slow graph');
  graph.resolve();await tick();traces.push({scenario:'open-real-selection-controller',events});
}
async function failures() {
  const events=[];let failRead=true;
  const c=service(async(name)=>{events.push(name);if(name==='GetLineage'&&failRead)throw Error('readback failed');return {resident_id:'NEW'};});
  await assert.rejects(c.branchNode({lineage_id:'L',source_resident_id:'R'}),e=>e.committedMutation?.instruction==='ForkResident');
  assert.equal(events.filter(n=>n==='ForkResident').length,1);
  await assert.rejects(c.deleteNode({lineage_id:'L',resident_id:'R'}),e=>e.code==='lineage.refresh_required'&&!e.committedMutation);
  assert.equal(events.includes('DeleteResident'),false,'failed reconciliation cannot submit another stale write');
  const denied=service(async name=>{events.push('denied:'+name);throw Object.assign(Error('denied'),{status:403});});
  await assert.rejects(denied.deleteNode({lineage_id:'L',resident_id:'R'}),e=>e.status===403&&!e.committedMutation);
  assert.equal(events.includes('denied:GetLineage'),false);traces.push({scenario:'readback-failure-and-acl',events});
}
(async()=>{await deletion();await fork();await opening();await failures();})().catch(e=>{console.error(e);process.exitCode=1;}).finally(()=>{
  if(process.env.RESIDENT_ACTION_TRACE)fs.writeFileSync(process.env.RESIDENT_ACTION_TRACE,JSON.stringify(traces,null,2));
  console.log(JSON.stringify(traces));
});
