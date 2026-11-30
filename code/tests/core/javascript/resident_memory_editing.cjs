'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');

const dom = new JSDOM('<main class="portalPreviewPanelComponent"><h2 id="previewTitle"></h2><span id="previewPath"></span><input id="previewOpenInput"><div id="previewBox"></div><button id="editPreviewBtn"></button><button id="visualPreviewBtn"></button><button id="savePreviewBtn"></button><button id="undoPreviewBtn"></button><button id="redoPreviewBtn"></button><button id="wrapPreviewBtn"></button><button id="openPreviewExternalBtn"></button><button id="refreshPreviewBtn"></button></main>', {url:'https://portal.test/',runScripts:'outside-only'});
const w = dom.window;
const load = name => w.eval(fs.readFileSync(staticPath(name + '.js'), 'utf8'));
w.PortalI18n = {t:String};
w.PortalUIPrimitives = {escapeHtml:String,randomUUID:()=> 'memory-edit-test'};
w.PortalCompatibility = {schemaMatches:(value,expected)=>value===expected};
w.PortalResourceRoutes = {schema:'tfi.resource-portal-routes.v1',text_resource_types:[],navigation_resource_types:[],identity_parameters:[],routes:[]};
for (const name of ['portal_preview_contract','portal_agent_preview_source','portal_workspace_surface_session_editing','lineage_workbench_preview_rendering']) load(name);

(async()=>{
  let revision = 7;
  const duty = {prompt:'before'};
  const calls = [];
  w.PortalInstructionClient = {execute:async(name,args,options={})=>{
    calls.push({name,args,options});
    if (name === 'ApplyLineageChanges') {
      if (options.expectedVersion !== revision) throw new Error(`Lineage revision conflict: expected ${options.expectedVersion}, current ${revision}`);
      duty.prompt = args.duty_changes.prompt;
      return {revision:++revision};
    }
    if (name === 'GetPromptInjectionPreview') return {parts:[{id:'duty_memory',content:duty.prompt}]};
    throw new Error(`Unexpected instruction: ${name}`);
  }};
  const source = w.PortalAgentPreviewSource.create({apiGet:async()=>({}),apiPost:async()=>({}),residentService:{}});
  const doc = {source:'lineage-duty-memory',kind:'markdown',editable:true,lineage_id:'lineage_0123456789ab',
    function_block_id:'fbi_0123456789ab',revision:7,content:'before'};
  const makeSession = payload => {
    const state={destroyed:false,saveId:0,state:{status:'ready',payload,draft:'',editing:false,dirty:false,saving:false,error:''}};
    const snapshot=()=>({...state.state});
    const transition=(patch)=>{state.state={...state.state,...patch};return snapshot()};
    return w.PortalWorkspaceSurfaceSessionEditing.createSessionEditing({documentSessionState:state,options:{canEdit:()=>true},
      guardDiscard:()=>true,snapshot,transition});
  };
  const first=makeSession(doc);
  assert.equal(first.beginEdit(),true);
  first.updateDraft('edited duty prompt');
  const saveResult=await first.save({save:({payload,draft})=>source.save(payload,draft)});
  assert.equal(saveResult.accepted,true);
  assert.equal(duty.prompt,'edited duty prompt','saving the Preview duty source writes the duty record');
  assert.equal(calls[0].name,'ApplyLineageChanges');
  assert.equal(calls[0].args.duty_changes.prompt,duty.prompt);
  assert.equal(calls[0].options.expectedVersion,7);
  const injected=await w.PortalInstructionClient.execute('GetPromptInjectionPreview',{resident_id:'resident_0123456789ab',turn:'first'});
  assert.equal(injected.parts[0].content,'edited duty prompt','the next prompt injection preview reads the saved duty prompt');

  const stale=makeSession({...doc,revision:7,content:duty.prompt});
  stale.beginEdit();
  stale.updateDraft('draft kept after conflict');
  let conflictNotice='',conflictDraft='';
  const conflict=await stale.save({save:({payload,draft})=>source.save(payload,draft),onError:(error,snapshot)=>{conflictNotice=error.message;conflictDraft=snapshot.draft;}});
  const afterConflict=stale.actionState();
  assert.match(conflict.error.message,/revision conflict/i);
  assert.match(conflictNotice,/revision conflict/i);
  assert.equal(conflictDraft,'draft kept after conflict');
  assert.equal(afterConflict.dirty,true);
  assert.equal(afterConflict.editing,true);

  w.PortalPreviewRenderers={previewUrl:()=>'',openRenderedDocument(){}};
  const previewState={previewSelectionController:{hide(){}},previewTabsController:{render(){}},previewEditorTools:{applyWordWrap(){},wordWrap:()=>true},
    previewCodeEditor:null,agentPreviewPanelComponent:{setReadError(){},setSaveError(){},setDownload(){},setPath(){}},previewController:null};
  const rendering=w.PortalLineageWorkbenchPreviewRendering.createPreviewRendering({
    $id:id=>w.document.getElementById(id),activePreviewPayload:()=>null,activePreviewSnapshot:()=>({readError:null,editing:false,dirty:false,saving:false}),
    currentLineageWorkbench:()=>({getPanel:()=>({setDocument:async()=>{}})}),destroyPreviewCodeEditor(){},focusInitialPreviewLine(){},
    previewDownloadUrl:()=>'',previewIsEditable:()=>false,previewRefreshKey:()=>'',previewState,previewTitleForPayload:p=>p.title,
  });
  rendering.paintPreview({title:'Portal 核心规则',path:'core_rules',kind:'markdown',content:'rules',sourceNotice:'保存写入 Dev 工作区，随下一次发布生效'});
  assert.equal(w.document.getElementById('previewSourceNotice').textContent,'保存写入 Dev 工作区，随下一次发布生效');
  rendering.paintPreview({title:'projection',path:'projection',kind:'markdown',content:'generated'});
  assert.equal(w.document.getElementById('previewSourceNotice'),null,'source notice only appears for its marked source');
  console.log('Memory Preview duty save, revision conflict draft retention, prompt injection refresh and core rules source notice passed');
})().catch(error=>{console.error(error);process.exitCode=1;}).finally(()=>dom.window.close());
