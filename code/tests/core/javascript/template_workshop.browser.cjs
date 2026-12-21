'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const repo = path.resolve(__dirname, '../../..');
const {chromium} = require(path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
(async () => {
  const browser = await chromium.launch({headless:true});
  const page = await browser.newPage({viewport:{width:1440,height:1000}});
  page.setDefaultTimeout(10000);
  const errors=[];
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.goto(process.env.WORKSHOP_TEST_ORIGIN);await page.evaluate(() => window.workshopFixtureReady);
    assert.deepEqual(errors,[], 'page scripts must load before mounting');
    await page.evaluate(async lineageId => {
      window.sourceLineageId=lineageId;
      PortalI18n.apply('zh-CN');
      window.PortalIdentity={username:()=>'sample_admin',userId:async()=>'sample_admin',listUIAssociations:async()=>({items:[]})};
      window.PortalAPI={get:path=>fetch(path).then(response=>response.json())};
      window.opened=[]; window.PortalNav={openPage:url=>{opened.push(url);return Promise.resolve();},personalAssistantTarget:async()=>null,loadChatWorkspace:async()=>{}};
      window.calls=[];
      window.execute=async(instruction,args={},options={})=>{
        calls.push({instruction,args,options});
        if (instruction==='GetResidentChatProjection') return fetch('/api/agent-workbench/residents/projection?id='+encodeURIComponent(args.resident_id)).then(response=>response.json());
        if (instruction==='GetConversationIndexPage') return fetch('/api/agent-conversations?resident='+encodeURIComponent(args.resident_id || '')).then(response=>response.json());
        if (instruction==='GetLineageDirectory') return fetch('/lineage/api/lineages').then(response=>response.json());
        if(instruction==='GetTemplate' && args.template_id===window.deferTemplateId) await new Promise(resolve=>window.releaseTemplate=resolve);
        if(instruction==='GetTemplateCreatePreview' && window.holdCopyPreview && args.template?.title==='Workshop updated') {
          await new Promise(resolve=>window.releaseCopyPreview=resolve);
        }
        const data=await (await fetch('/rpc',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({instruction,arguments:args,options})})).json();
        if(data.error)throw Object.assign(new Error(data.error.message),data.error);
        if(instruction==='GetTemplate') window.lastCompletedGet=args.template_id;
        return data.result;
      };
      await PortalHatgLoader.load();
      window.parameterRecipe=(await execute('CreateTemplate',{template:{kind:'structure',title:'Parameterized timer',parameters:[{name:'rounds',type:'integer',default:4}],body:{roles:[],components:[{key:'rounds_loop',kind:'event_source',title:'Round {{param.rounds}}',config:{event_type:'manual.triggered'}}],wires:[]}}})).template.template_id;
      const createPanel=PortalWorkbench.createPanel;
      window.PortalWorkbench=Object.freeze({...PortalWorkbench,createPanel(type,options){window.chatOptions=options;return createPanel(type,options);}});
      window.workshop=LineageTemplateWorkshop.mount({root:document.querySelector('#templateWorkshop'),lineageId,execute});
      await workshop.load();
      window.chat=LineageTemplateWorkshopChat.mount({root:document.querySelector('#templateWorkshop'),workshop,execute,listLineages:()=>fetch('/lineage/api/lineages').then(r=>r.json())});
      await chat.load();
    }, process.env.WORKSHOP_TEST_LINEAGE);
    assert.equal(await page.locator('#workshopError').isVisible(),false);
    assert.equal(await page.locator('.workshopInfoOverlay').isVisible(),false);
    assert.equal(await page.locator('[data-graph-inspector]').isVisible(),false);
    const layout=await page.evaluate(()=>({canvas:document.querySelector('.workshopEditorContent').getBoundingClientRect().width,
      chat:document.querySelector('.workshopChatColumn').getBoundingClientRect().width,
      height:document.querySelector('.templateGraphCanvas').getBoundingClientRect().height,
      tools:document.querySelector('#workshopTools').getBoundingClientRect().height,
      root:getComputedStyle(document.querySelector('#templateWorkshop')).height,
      parent:getComputedStyle(document.querySelector('#templateWorkshop').parentElement).height,
      rows:getComputedStyle(document.querySelector('#templateWorkshop')).gridTemplateRows}));
    await page.screenshot({path:'/tmp/workshop-toolbox-initial.png'});
    assert.ok(layout.canvas>900 && layout.chat===0 && layout.height>600 && layout.tools<65,JSON.stringify(layout));
    const library = page.locator('[data-workshop-library]');
    assert.equal(await library.isVisible(),true);
    const expectedLibrary = await page.evaluate(() => execute('ListTemplates').then(result => LineageTemplatesShelf.visibleTemplates(result.templates,'sample_admin').filter(t=>t.builtin_key!=='flow_loop').map(t=>t.template_id).sort()));
    assert.deepEqual((await library.locator('[data-template-id]').evaluateAll(nodes=>nodes.map(n=>n.dataset.templateId))).sort(),expectedLibrary);
    assert.equal(await page.evaluate(()=>workshop.template().body.roles.length),0);
    assert.equal(await page.locator('.hatgNode').count(),0);
    assert.equal(await page.evaluate(()=>workshop.dirty()),false);
    assert.equal(await page.locator('.templateGraphPalette').isVisible(),false);
    await require('./template_workshop_dirty.browser.cjs')(page);
    await require('./template_workshop_experience.browser.cjs')(page);
    await page.locator('[data-insert-resident]').click();await page.locator(`[data-resident-menu] [data-choice="${'target'}"]`).click();
    await page.locator('.hatgNode[data-node-id="target"]').click();
    assert.equal(await page.locator('[data-graph-inspector]').isVisible(),true);
    await require('./template_workshop_toolbox.browser.cjs')(page);
    assert.equal(await page.locator('[data-workshop-toolbox]').count(),0);
    assert.ok(await library.locator('[data-toolbox-group="errands"] .templateTile').count()>0);
    assert.ok(await library.locator('[data-toolbox-group="organizations"] .templateTile').count()>0);
    assert.equal(await page.locator('[data-template-id]').filter({hasText:'工坊助手'}).count(),0);
    await page.locator('[data-template-id="workshop_blackboard"]').click();
    assert.equal(await page.evaluate(()=>workshop.template().body.components.filter(row=>row.kind==='blackboard').length),1);
    await page.keyboard.press('Escape');
    await page.locator('.templateGraphCanvas').click({position:{x:40,y:80}});
    await page.locator('[data-template-id="workshop_seed"]').dragTo(page.locator('.templateGraphCanvas'),{targetPosition:{x:700,y:600}});
    assert.equal(await page.evaluate(()=>workshop.template().body.components.some(row=>row.kind==='seed')),true);
    await page.locator('.templateGraphCanvas').click({position:{x:40,y:80}});
    await library.locator('[data-template-id="'+await page.evaluate(()=>parameterRecipe)+'"]').dragTo(page.locator('.templateGraphCanvas'),{targetPosition:{x:250,y:200}});
    assert.equal(await page.evaluate(()=>workshop.template().parameters.find(parameter=>parameter.name==='rounds').default),4);
    // Save / Save / Save As call the real stores and keep personal toolbox ownership.
    const saveStart=await page.evaluate(()=>calls.length);
    await page.locator('[data-meta="title"]').fill('Workshop saved');
    await page.locator('[data-workshop-save]').click();
    await page.waitForFunction(()=>workshop.template().template_id);
    const first=await page.evaluate(()=>workshop.template().template_id);
    await page.locator('[data-meta="title"]').fill('Workshop updated');
    await page.locator('[data-workshop-save]').click();
    await page.waitForFunction(()=>!workshop.dirty());
    assert.equal(await page.evaluate(()=>workshop.template().template_id),first);
    // The re-opened editor also validates in the background. Let that preview
    // complete while the distinct Save As preview is blocked before the RPC.
    await page.evaluate(()=>{window.holdCopyPreview=true;});
    await page.locator('[data-action="copy"]').click();
    await page.waitForFunction(()=>Boolean(window.releaseCopyPreview));
    await page.locator('#templateWorkshop [data-preview-status][data-state="valid"]').waitFor({state:'attached'});
    assert.equal(await page.evaluate(start=>calls.slice(start).filter(call=>call.instruction==='CreateTemplate').length,saveStart),1,'Save As waits for its preview');
    await page.evaluate(()=>{window.holdCopyPreview=false;releaseCopyPreview();});
    await page.waitForFunction(old=>workshop.template().template_id!==old,first);
    assert.equal(await page.evaluate(()=>workshop.template().created_by),'sample_admin');
    const saves=await page.evaluate(start=>calls.slice(start),saveStart);
    const writeNames=['CreateTemplate','UpdateTemplate','CreateTemplate'];
    assert.deepEqual(saves.filter(call=>writeNames.includes(call.instruction)).map(call=>call.instruction),writeNames);
    let previousWrite=-1;
    for(const [index,name] of writeNames.entries()) {
      const end=saves.findIndex((call,offset)=>offset>previousWrite && call.instruction===name);
      const write=saves[end];
      const preview=name==='CreateTemplate'?'GetTemplateCreatePreview':'GetTemplateUpdatePreview';
      assert.equal(write.args.template.title,index===0?'Workshop saved':'Workshop updated');
      assert.equal(write.args.template_id,index===1?first:undefined);
      assert.ok(saves.slice(previousWrite+1,end).some(call=>
        call.instruction===preview && JSON.stringify(call.args)===JSON.stringify(write.args)),`${name} must validate the same payload before writing`);
      previousWrite=end;
    }
    const resolved=await page.evaluate(()=>execute('ReadResource',{address:workshop.template().template_id}));
    assert.equal(JSON.parse(resolved.text).title,'Workshop updated');
    // Opening stays read-only; first conversation creates in the user's My Lineage.
    assert.equal(await page.evaluate(()=>calls.filter(call=>call.instruction==='ApplyTemplate').length),0);
    const assistant=await page.evaluate(()=>chat.prepare());
    const versions=await page.evaluate(()=>calls
      .filter(call=>['GetTemplateApplyPreview','ApplyTemplate'].includes(call.instruction) && call.args.target.kind==='canvas')
      .map(call=>call.args.template_version));
    assert.equal(versions.length,2);
    assert.ok(Number.isInteger(versions[0]) && versions[0]===versions[1]);
    assert.equal(assistant.lineage_id,process.env.WORKSHOP_PERSONAL_LINEAGE);
    assert.notEqual(assistant.lineage_id,process.env.WORKSHOP_TEST_LINEAGE);
    const graph=await page.evaluate(lineage_id=>execute('GetLineage',{lineage_id}),assistant.lineage_id);
    const builtin=await page.evaluate(async()=> (await execute('ListTemplates')).templates.find(t=>t.builtin_key==='workshop_assistant').template_id);
    assert.equal(await page.evaluate(({lineage,builtin})=>LineageTemplateWorkshopChat.findAssistant(lineage,builtin),{lineage:graph.lineage,builtin}),assistant.resident_id);
    assert.ok(graph.lineage.function_blocks.some(block=>block.duty?.holder_id===assistant.resident_id&&block.duty?.category==='fixed'));
    await page.evaluate(()=>chat.prepare());
    assert.equal(await page.evaluate(()=>calls.filter(call=>call.instruction==='ApplyTemplate'&&call.args.target.kind==='canvas').length),1);
    assert.equal(await page.evaluate(()=>calls.filter(call=>call.instruction==='ApplyTemplate'&&call.args.target.kind==='resident').length),1);
    assert.equal(await page.evaluate(()=>calls.filter(call=>call.instruction==='ApplyLineageChanges'&&call.args.duty_changes).length),0);
    assert.equal(await page.evaluate(()=>chat.context().resources[0].address),await page.evaluate(()=>workshop.template().template_id));
    await page.evaluate(()=>chatOptions.submissionContext());
    // Read a real workspace file, and preserve local changes when the user chooses so.
    await page.locator('[data-meta="title"]').fill('My local work');
    await page.evaluate(async()=>{
      const payload={...workshop.template(),title:'Assistant candidate'};
      await execute('GetTemplateCreatePreview',{template:LineageTemplateWorkshopDraft.payload(payload)});
      await execute('UpdateWorkspaceFile',{address:chat.context().context_text.split('工作区文件地址：')[1],content:JSON.stringify(payload)});
    });
    const decline=page.evaluate(()=>chat.readDraft()); decline.catch(()=>{});
    await page.getByRole('button',{name:'保留我的版本',exact:true}).click();
    await decline;
    assert.equal(await page.locator('[data-meta="title"]').inputValue(),'My local work');
    await page.evaluate(async()=>{
      const address=chat.context().context_text.split('工作区文件地址：')[1], previous=await execute('ReadResource',{address});
      await execute('UpdateWorkspaceFile',{address,content:JSON.stringify({...workshop.template(),title:'Assistant replacement'})},{expectedVersion:previous.version});
    });
    const accept=page.evaluate(()=>chatOptions.onDetail({snapshot:{input_states:[{message_id:'assistant-turn',state:'completed'}]}})); accept.catch(()=>{});
    await page.getByRole('button',{name:'使用助手版本',exact:true}).click();
    await accept;
    await page.waitForFunction(()=>document.querySelector('[data-meta="title"]').value==='Assistant replacement');
    assert.equal(await page.locator('[data-meta="title"]').inputValue(),'Assistant replacement');
    assert.equal(await page.evaluate(()=>workshop.dirty()),true);
    assert.ok(await page.evaluate(()=>document.querySelector('#workshopUnsaved').compareDocumentPosition(document.querySelector('#workshopChat .composer')) & Node.DOCUMENT_POSITION_FOLLOWING));
    assert.deepEqual(await page.evaluate(()=>opened),[]);
    // Non-structure modules keep their own editor and accept assistant drafts too.
    await page.evaluate(async()=>{
      chat.destroy();workshop.destroy();
      const prompt=(await execute('CreateTemplate',{template:{kind:'prompt',title:'Prompt recipe',body:{message:'Original'}}})).template;
      window.workshop=LineageTemplateWorkshop.mount({root:document.querySelector('#templateWorkshop'),lineageId:prompt.lineage_id||' ',templateId:prompt.template_id,execute,listLineages:()=>fetch('/lineage/api/lineages').then(r=>r.json())});
      await workshop.load();
      await workshop.acceptDraft({...prompt,title:'Prompt draft',body:{message:'From assistant'}});
    });
    assert.equal(await page.locator('.workshopPromptCard').isVisible(),true);
    assert.equal(await page.locator('.workshopPromptCard .workshopTools').count(),0);
    assert.equal(await page.locator('[data-body-field="message"]').inputValue(),'From assistant');
    assert.equal(await page.evaluate(()=>workshop.dirty()),true);
    for(const kind of ['prompt','familize','review']) {
      await page.evaluate(async kind=>{
        workshop.destroy();
        const list=(await execute('ListTemplates')).templates;
        const review=list.find(t=>t.builtin_key==='family_role_steward').body.duties.find(d=>d.key==='review');
        const payload=kind==='review'?{kind:'structure',targets:['resident'],title:review.title,parameters:review.parameters,body:review.body}:LineageTemplateWorkshopDraft.payload(list.find(t=>t.kind===kind));
        const source=(await execute('CreateTemplate',{template:{...payload,title:'Module '+kind}})).template;
        window.workshop=LineageTemplateWorkshop.mount({root:document.querySelector('#templateWorkshop'),lineageId:'',templateId:source.template_id,execute,listLineages:()=>fetch('/lineage/api/lineages').then(r=>r.json())});
        await workshop.load();
        const draft=structuredClone(source);
        draft.title='Assistant '+kind;
        if (kind==='review') {
          draft.parameters.find(p=>p.name==='review_interval_seconds').default=1800;
          draft.body.duty.memory.prompt='Review only completed business work.';
        }
        await workshop.acceptDraft(draft);
      },kind);
      assert.equal(await page.locator('#workshopTools').isVisible(),true);
      const title=kind==='prompt' ? page.locator('.workshopPromptCard [data-meta="title"]') : page.locator('[data-meta="title"]');
      assert.equal(await title.inputValue(),'Assistant '+kind);
      if(kind==='familize') {
        assert.equal(await page.locator('.hatgNode[data-node-id="router_resident"]').count(),1);
        await page.locator('[data-workshop-info]').click();
        await page.locator('[data-meta="description"]').fill('Choose by relevant expertise.');
        await page.locator('[data-close-template-info]').click();
        await page.locator('[data-workshop-save]').click();
        await page.waitForFunction(()=>!workshop.dirty());
        const saved=await page.evaluate(async()=>(await execute('GetTemplate',{template_id:workshop.template().template_id})).template);
        assert.equal(saved.description,'Choose by relevant expertise.');
        assert.ok(saved.body.role_templates.router);
        const destination=await page.evaluate(async()=>(await execute('ListTemplates')).templates.find(t=>t.builtin_key==='family').template_id);
        await library.locator(`[data-template-id="${destination}"]`).click();
        await page.waitForFunction(id=>workshop.template().template_id===id,destination);
        assert.equal(await page.locator('[data-workshop-save]').isDisabled(),true);
        await page.locator('[data-meta="title"]').fill('Unsaved Family');
        const target=library.getByRole('button',{name:'Parameterized timer',exact:true});
        await target.click();
        await page.getByRole('button',{name:'继续编辑',exact:true}).click();
        assert.equal(await page.locator('[data-meta="title"]').inputValue(),'Unsaved Family');
        await target.click();
        await page.getByRole('button',{name:'放弃修改并切换',exact:true}).click();
        await page.waitForFunction(()=>workshop.template().title==='Parameterized timer');
        // A slow old selection cannot replace a newer selection or fresh typing.
        const other=await page.evaluate(async id=>{
          window.deferTemplateId=id; window.releaseTemplate=null;
          return (await execute('ListTemplates')).templates.find(t=>t.builtin_key==='fixed_reminder').template_id;
        },destination);
        await library.locator(`[data-template-id="${destination}"]`).click();
        await page.waitForFunction(()=>typeof releaseTemplate==='function');
        await library.locator(`[data-template-id="${other}"]`).click();
        await page.waitForFunction(id=>workshop.template().template_id===id,other);
        await page.evaluate(()=>releaseTemplate());
        await page.waitForFunction(id=>lastCompletedGet===id,destination);
        assert.equal(await page.evaluate(()=>workshop.template().template_id),other);
        await page.evaluate(()=>{window.releaseTemplate=null;window.lastCompletedGet='';});
        await library.locator(`[data-template-id="${destination}"]`).click();
        await page.waitForFunction(()=>typeof releaseTemplate==='function');
        await page.locator('[data-meta="title"]').fill('Keep editing while loading');
        await page.evaluate(()=>{window.deferTemplateId='';releaseTemplate();});
        await page.waitForFunction(id=>lastCompletedGet===id,destination);
        assert.equal(await page.locator('[data-meta="title"]').inputValue(),'Keep editing while loading');
      }
      if(kind==='review') {
        await page.locator('[data-workshop-save]').click();
        await page.waitForFunction(()=>!workshop.dirty());
        const saved=await page.evaluate(async()=>(await execute('GetTemplate',{template_id:workshop.template().template_id})).template);
        assert.equal(saved.parameters.find(p=>p.name==='review_interval_seconds').default,1800);
        assert.equal(saved.body.duty.memory.prompt,'Review only completed business work.');
      }
    }
    const builtinOriginal=await page.evaluate(async()=>{
      workshop.destroy();
      const template=(await execute('ListTemplates')).templates.find(item=>item.builtin_key==='fixed_reminder');
      window.workshop=LineageTemplateWorkshop.mount({root:document.querySelector('#templateWorkshop'),lineageId:'',templateId:template.template_id,execute,listLineages:()=>fetch('/lineage/api/lineages').then(r=>r.json())});
      await workshop.load();return {id:template.template_id,title:template.title};
    });
    assert.equal(await page.locator('[data-workshop-save]').isDisabled(),true);
    assert.equal(await page.locator('[data-target]').count(),0);
    assert.equal(await page.locator('[data-meta="category"]').count(),0);
    await page.locator('[data-meta="title"]').fill('My builtin copy');
    await page.locator('[data-action="copy"]').click();
    await page.waitForFunction(()=>workshop.template().created_by==='sample_admin');
    assert.equal(await page.locator('[data-workshop-save]').isDisabled(),false);
    assert.equal((await page.evaluate(id=>execute('GetTemplate',{template_id:id}),builtinOriginal.id)).template.title,builtinOriginal.title);
    // The real lineage listing captured before My Lineage exists disables Chat
    // and prepare cannot create in the source graph as a fallback.
    await page.evaluate(async()=>{
      window.noPersonalBefore=calls.filter(call=>['ApplyTemplate','ApplyLineageChanges'].includes(call.instruction)).length;
      window.chat=LineageTemplateWorkshopChat.mount({root:document.querySelector('#templateWorkshop'),workshop,execute,
        listLineages:()=>fetch('/without-personal').then(response=>response.json())});
      await chat.load();
    });
    assert.ok(await page.locator('#workshopChat').innerText().then(text=>text.includes('当前用户没有 My Lineage')));
    assert.equal(await page.evaluate(async()=>(await chatOptions.resolveResident()).chat_workspace.composer.can_send),false);
    await assert.rejects(page.evaluate(()=>chat.prepare()),/当前用户没有 My Lineage/);
    assert.equal(await page.evaluate(()=>calls.filter(call=>['ApplyTemplate','ApplyLineageChanges'].includes(call.instruction)).length),await page.evaluate(()=>noPersonalBefore));
    // Real package and Workbench lifecycle, with the production Lineage editor
    // descriptor: split, tab, focus, close guard and persisted binding restore.
    await page.evaluate(async templateId=>{
      const sourceLineageId=window.sourceLineageId;
      chat.destroy();workshop.destroy();
      document.body.innerHTML='<main id="cardWorkbench" style="height:100vh"></main>';
      PortalIdentity.peek=()=>({});
      await import("/static/portal_instruction_client.js");
      window.PortalInstructionClient={...window.PortalInstructionClient,execute};
      const deps=Object.fromEntries(PortalLineageWorkbenchEditors.dependencies.map(key=>[key,()=>{}]));
      const editors=PortalLineageWorkbenchEditors.createEditors({...deps,currentNavigation:()=>({lineageId:sourceLineageId,residentId:''}),state:{chatTarget:{lineage_id:sourceLineageId}},lineageSidebarRoots:new Map()});
      PortalWorkbench.registerPanelPackage({type:'workshop-source-fixture',version:1,
        presentation:{title:'HATG source',icon:'network'},sizing:{minWidth:200,minHeight:100},instances:'single',
        capabilities:[],behavior:{canHide:true,canCollapse:true,canMove:true,closable:false},context:{channels:[]},persistence:{schemaVersion:1},
        create:({root})=>{root.textContent='HATG source fixture';return root;}});
      const store={value:null,read(){return this.value||{};},replace(value){this.value=structuredClone(value);}};
      window.makeCards=()=>PortalWorkbench.create({id:'workshop-cards',root:'#cardWorkbench',store,
        initialEditors:[{id:'source',type:'workshop-source-fixture'}],defaultLayout:PortalWorkbench.model.stack(['source']),
        editorTypes:editors.lineageEditorTypes,createEditorDescriptor:editors.lineageEditorDescriptor,
        restorePanel:spec=>editors.lineageEditorDescriptor({instanceId:spec.id,type:spec.type,resource:spec.binding})});
      window.cards=makeCards();
      const componentStore={value:null,read(){return this.value||{};},replace(value){this.value=structuredClone(value);}};
      window.makeComponentCards=()=>PortalWorkbench.create({id:'workshop-components',root:'#cardWorkbench',store:componentStore,
        initialEditors:[{id:'source',type:'workshop-source-fixture'},editors.workshopEditorDescriptor()],
        defaultLayout:PortalWorkbench.model.stack(['source']),editorTypes:editors.lineageEditorTypes,
        resolveEditorResource:editors.currentLineageEditorResource,createEditorDescriptor:editors.lineageEditorDescriptor});
      await PortalTemplateWorkshopLoader.openInWorkbench(cards,{template_id:templateId},'source');
      await cards.getPanelsByType('workshop')[0].ready;
    },first);
    assert.equal(await page.evaluate(()=>cards.getLayout().type),'split');
    const active=page.locator('.workshopPanelHost:visible');
    await active.locator('[data-meta="title"]').fill('Card persisted title');
    await active.locator('[data-workshop-save]').click();
    await page.waitForFunction(()=>cards.getPanelsByType('workshop')[0].target().title==='Card persisted title');
    await page.evaluate(async templateId=>{
      await PortalTemplateWorkshopLoader.openInWorkbench(cards,{template_id:templateId},'source');
      await cards.getPanelsByType('workshop')[1].ready;
    },builtinOriginal.id);
    assert.equal(await page.evaluate(()=>cards.getPanelsByType('workshop').length),2);
    await page.evaluate(async templateId=>PortalTemplateWorkshopLoader.openInWorkbench(cards,{template_id:templateId},'source'),first);
    assert.equal(await page.evaluate(()=>cards.getPanelsByType('workshop').length),2);
    assert.equal(await active.locator('[data-meta="title"]').inputValue(),'Card persisted title');
    await active.locator('[data-meta="title"]').fill('Unsaved card edit');
    const closing=page.evaluate(()=>cards.closePanel(cards.getPanelsByType('workshop')[0].id));closing.catch(()=>{});
    await page.getByRole('button',{name:'取消',exact:true}).click();
    assert.equal(await closing,false);
    await active.locator('[data-meta="title"]').fill('Card persisted title');
    await page.evaluate(async()=>{cards.destroy();window.cards=makeCards();await Promise.all(cards.getPanelsByType('workshop').map(panel=>panel.ready));});
    assert.deepEqual(await page.evaluate(()=>cards.getPanelsByType('workshop').map(panel=>panel.target().template_id).sort()),[first,builtinOriginal.id].sort());
    await page.evaluate(templateId=>cards.focusPanel(cards.getPanelsByType('workshop').find(panel=>panel.target().template_id===templateId).id),first);
    await active.locator('[data-action="delete"]').click();
    await page.getByRole('alertdialog').getByRole('button',{name:'删除',exact:true}).click();
    await active.getByText('该模板已删除或无法读取',{exact:true}).waitFor();
    assert.equal(await page.evaluate(()=>cards.getPanelsByType('workshop').length),2);
    // The default component belongs to the shared hidden rail and layout menu.
    // Hiding preserves the in-memory draft; saving restores its template after reload.
    await page.evaluate(()=>{cards.destroy();window.cards=makeComponentCards();});
    const entry=page.locator('[data-workbench-restore-panel="workshop"]');
    assert.equal(await entry.isVisible(),true);
    assert.equal(await page.locator('.templateWorkshop').count(),0,'hidden component must load lazily');
    await entry.click();
    await page.evaluate(()=>cards.getPanel('workshop').ready);
    assert.equal(await page.evaluate(()=>cards.getPanel('workshop').target().lineage_id),process.env.WORKSHOP_TEST_LINEAGE);
    await active.locator('[data-template-id="workshop_blackboard"]').click();
    await active.locator('[data-meta="title"]').fill('Component draft');
    await page.locator('.portalWorkbenchCustomizeButton').click();
    await page.locator('[data-workbench-panel-toggle="workshop"]').uncheck();
    await page.locator('.portalWorkbenchCustomizeButton').click();
    await entry.click();
    assert.equal(await active.locator('[data-meta="title"]').inputValue(),'Component draft');
    await active.locator('[data-workshop-save]').click();
    await page.waitForFunction(()=>cards.getPanel('workshop').target().template_id);
    await page.evaluate(async()=>{cards.destroy();window.cards=makeComponentCards();await cards.getPanel('workshop').ready;});
    assert.equal(await active.locator('[data-meta="title"]').inputValue(),'Component draft');
    await active.locator('[data-action="delete"]').click();
    await page.getByRole('alertdialog').getByRole('button',{name:'删除',exact:true}).click();
    await active.getByText('该模板已删除或无法读取',{exact:true}).waitFor();
    await active.locator('[data-workshop-new]').click();
    assert.equal(await page.evaluate(()=>Boolean(cards.getPanel('workshop').target().template_id)),false);
    assert.equal(await active.locator('[data-workshop-save]').isDisabled(),true);
    assert.deepEqual(errors,[]);
    await require('./duty_workshop.browser.cjs')(page);
    await require('./effect_workshop.browser.cjs')(page);
    assert.deepEqual(errors,[]);
    console.log('Workshop Chromium layout, inspector, real saves, duty scope, conflicts, assistant drafts passed.');
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
