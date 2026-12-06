'use strict';
const { loadHatgModules } = require('./hatg_browser_modules.cjs');
const {nativeScript} = require('../../support/native_fixture_modules.cjs');
const assert = require('node:assert/strict'), fs = require('node:fs'), path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const portal = path.resolve(__dirname, '../../../management_portal');
const {HATG_PANEL_STYLES} = require('./hatg_panel_styles.cjs');
const {readEffectDiagnosticsReady} = require("../../../management_portal/features/test_framework/tau_effect_diagnostics_evidence");
const prompt=fs.readFileSync(path.resolve(__dirname, "../../../management_portal/features/test_framework/config/tau_runner_prompt.md"),'utf8');
const controls=prompt.match(/```js\n(\/\/ tau-current-controls\n[\s\S]*?)\n```/);
assert.ok(controls);
const currentProgrammingInspectors=new Function('require','frameworkRoot',controls[1]+'; return currentProgrammingInspectors;')(require,path.resolve(__dirname,"../../../management_portal/features/test_framework"));
// The production program inspector draws a saved Effect and reads its
// diagnostics; only the inspector's listed dependencies are provided.
(async () => {
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    const errors = []; page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const name = new URL(route.request().url()).pathname;
      if (name.startsWith('/static/')) return route.fulfill({body: fs.readFileSync(path.join(portal, name)), contentType: name.endsWith('.css') ? 'text/css' : 'text/javascript'});
      return route.fulfill({contentType: 'text/html; charset=utf-8', body: '<!doctype html><meta charset="utf-8"><div class="portalHatgPanelComponent">' + fs.readFileSync(path.resolve(__dirname, "../../../management_portal/web/templates/hatg-panel.html"), 'utf8') + '</div>'});
    });
    await page.goto('http://effect-inspector.fixture.invalid');
    for (const name of ['portal_design_system', 'portal_themes', ...HATG_PANEL_STYLES]) await page.addStyleTag({url: '/static/' + name + '.css'});
    for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_ui_primitives']) await page.addScriptTag({url: '/static/' + name + '.js'});
    await page.addScriptTag({content: nativeScript(path.join(portal, 'static/lineage_element_fields.mjs'), 'PortalLineageElementFields')});
    await loadHatgModules(page, ['hatg_program_inspector', 'hatg_program_inspector_render', 'hatg_program_inspector_observation']);
    await page.addStyleTag({content: 'html,body{margin:0;height:100%}.portalHatgPanelComponent{height:100vh}#agentLineageShell{height:100%;display:block}#hatgPane{height:100%;display:flex;flex-direction:column}'});
    await page.evaluate(() => {
      // The server boundary: the script editor's instruction and user catalogs are empty.
      window.PortalInstructionClient = {execute: async name => (
        name === 'ListInstructions' ? {instructions: []} : name === 'ListUsers' ? {users: []} : {})};
      const panel = document.getElementById('programInspectorPanel');
      const component = {id: 'effect', kind: 'effect', title: 'Saved Effect',
        config: {script: 'DeliverMessage resident_id="${endpoint.target}" text="' + 'long-script-value'.repeat(45) + '"'}};
      const wire={id:'wire_fixture',type:'route',source:'event_fixture',target:'effect',label:'Original Route'};
      const state = {lineage: {lineage_id: 'fixture', program: {components: [component], wires: []}},
        selectedProgramObjectId: component.id, programMutationInFlight: false};
      let diagnosticsRead = Promise.resolve();
      const provided = {
        state, esc: PortalUIPrimitives.escapeHtml, toast: () => {}, definitionRevisions: new WeakMap(),
        displayNodeById: () => null, // The fixture contains no canvas control nodes.
        displayProgramComponentById: id => (id === component.id ? component : null),
        displayProgramWireById: id => id===wire.id?wire:null, refreshFunctionBlockMenu: () => {},
        programComponentSwitchHtml: () => '', programResourceAddressHtml: () => '',
        programExecutionExplanationHtml: () => '', programEffectRuntime: () => ({}),
        programWireTargetLabel:()=> 'Target',programWireTargetPlaceholder:()=> '',programWireTargetHint:()=> '',
        programWireTargetOptions:()=> '',programDeliveryWireFieldsHtml:()=> '',bindProgramInvokeEditor:()=> {},
        isPacketOperatorComponent:()=>false,bindProgramReferenceControls:()=>{},
        executeHatgInstruction: () => (diagnosticsRead = window.deferDiagnostics
          ? new Promise((resolve,reject)=>{window.finishDiagnostics=()=>resolve({diagnostics:window.diagnosticItems||[]});window.failDiagnostics=reject;})
          : Promise.resolve({diagnostics: window.diagnosticItems || []})),
      };
      const module = window.PortalHatgProgramInspector;
      const inspector = module.createProgramInspector(Object.fromEntries(module.dependencies.map(name => [
        name, Object.hasOwn(provided, name) ? provided[name] : () => { throw new Error(`Unexpected use of ${name}`); }])));
      window.inspectSavedScript = async () => {
        inspector.renderProgramInspector({panel, objectId: component.id});
        await diagnosticsRead.catch(() => {}); // The native renderer presents transport failure as unavailable.
        await new Promise(resolve => setTimeout(resolve));
      };
      const renderModule=window.PortalHatgProgramInspectorRender;
      const wireRenderer=renderModule.createRender(Object.fromEntries(renderModule.dependencies.map(name=>[
        name,Object.hasOwn(provided,name)?provided[name]:()=>{throw new Error(`Unexpected wire dependency ${name}`);}])));
      window.inspectOriginalWire=()=>wireRenderer.renderProgramInspector({panel,objectId:wire.id});
    });
    for (const width of [1440, 600, 420]) {
      await page.setViewportSize({width, height: 900});
      await page.evaluate(() => inspectSavedScript());
      const script = page.locator('[data-effect-script]');
      await script.scrollIntoViewIfNeeded();
      await page.evaluate(() => {
        const form = document.querySelector('#programInspectorPanel form');
        form.scrollTop = form.scrollHeight;
      });
      const result = await page.evaluate(() => {
        const p = document.getElementById('programInspectorPanel'), d = p.querySelector('[data-effect-diagnostics]'), s = p.querySelector('[data-effect-script]');
        const pr = p.getBoundingClientRect(), dr = d.getBoundingClientRect();
        return {state: d.dataset.effectDiagnosticsState, visible: dr.top >= pr.top && dr.bottom <= pr.bottom, outsideForm: !d.closest('form'), scriptFits: s.scrollWidth <= s.clientWidth + 1, scriptValue: s.value, formScrolled: p.querySelector('form').scrollTop > 0};
      });
      assert.equal(result.state, 'ok'); assert.ok(result.visible && result.outsideForm && result.scriptFits && result.formScrolled, JSON.stringify({width, ...result}));
      assert.equal((await readEffectDiagnosticsReady(page.locator('#programInspectorPanel'),{componentId:'effect'})).ready,true);
      assert.ok(!result.scriptValue.includes('\n'), 'soft wrapping never changes the submitted script');
    }
    await page.evaluate(() => {window.diagnosticItems = [{item_id: 'effect', level: 'error', code: 'invalid-script', message: 'Saved script rejected'}]; return inspectSavedScript();});
    assert.equal(await page.locator('[data-effect-diagnostics]').getAttribute('data-effect-diagnostics-state'), 'error');
    assert.ok((await page.locator('[data-effect-diagnostics]').innerText()).includes('Saved script rejected'));
    const panel=page.locator('#programInspectorPanel');
    assert.equal((await readEffectDiagnosticsReady(panel,{componentId:'effect'})).ready,false);
    assert.equal((await readEffectDiagnosticsReady(panel,{componentId:'other'})).ready,false);
    await page.evaluate(()=>{window.deferDiagnostics=true;window.pendingInspection=inspectSavedScript();});
    const loading=await readEffectDiagnosticsReady(panel,{componentId:'effect'});
    assert.equal(loading.candidates[0].state,'loading');assert.equal(loading.ready,false);
    // Exercise the absent attribute during replacement, which the old negative
    // predicate accepted, then let the real renderer finish its original request.
    await page.locator('[data-effect-diagnostics]').evaluate(node=>node.removeAttribute('data-effect-diagnostics-state'));
    assert.equal((await readEffectDiagnosticsReady(panel,{componentId:'effect'})).ready,false);
    await page.evaluate(async()=>{window.diagnosticItems=[{item_id:'effect',level:'warning',message:'Review'}];finishDiagnostics();await pendingInspection;});
    assert.equal((await readEffectDiagnosticsReady(panel,{componentId:'effect'})).ready,true);
    await page.evaluate(()=>{window.pendingInspection=inspectSavedScript();});
    await page.evaluate(async()=>{failDiagnostics(new Error('Fixture service unavailable'));await pendingInspection;});
    const unavailable=await readEffectDiagnosticsReady(panel,{componentId:'effect'});
    assert.equal(unavailable.candidates[0].state,'unavailable');assert.equal(unavailable.ready,false);
    const effectIdentity=await currentProgrammingInspectors(page);
    assert.equal(effectIdentity.length,1);assert.equal(effectIdentity[0].component_id,'effect');
    await page.evaluate(()=>inspectOriginalWire());
    const wireIdentity=await currentProgrammingInspectors(page);
    assert.equal(wireIdentity.length,1);
    assert.equal(wireIdentity[0].id,'programInspectorPanel');
    assert.equal(wireIdentity[0].kind,'wire');assert.equal(wireIdentity[0].wire_id,'wire_fixture');
    assert.equal(wireIdentity[0].component_id,null);
    const wirePanel=page.locator('#'+wireIdentity[0].id);
    assert.equal(await wirePanel.locator('input[name="label"]').inputValue(),'Original Route');
    assert.equal(await wirePanel.locator('[data-program-delete]').isVisible(),true);
    assert.equal(await page.locator('#relationInspectorPanel').count(),1);
    assert.equal(await page.locator('#relationInspectorPanel').isVisible(),false,'program wires do not use the Resident relationship Inspector');
    // Render a real Trigger Path association. The service data are fixtures;
    // its DETAILS, SUMMARY and paragraphs come from the production renderer.
    await page.evaluate(() => {
      window.PortalScriptRuns={mount:()=>({destroy(){}})};
      const module=window.PortalHatgProgramInspectorObservation;
      const provided={state:{lineage:{lineage_id:'fixture'}},esc:PortalUIPrimitives.escapeHtml,
        displayNodeById:id=>({title:id}),programComponentById:()=>null,formatDate:x=>x,
        executeHatgInstruction:async()=>({}),programEffectRuntime:()=>({}),
        societyService:{getTriggerPath:async()=>({path:{status:'completed',root_kind:'event',root_node_id:'event',cause_kind:'execution',cause_id:'execution-original',occurred_at:'now'},
          steps:{items:[]},execution_links:{items:[{step_id:'step-original',execution_id:'execution-original'}]},
          executions:{items:[{execution_id:'execution-original',agent_id:'resident_original',status:'completed'}]}})}};
      const view=module.createObservation(provided),panel=document.getElementById('programInspectorPanel');
      panel.innerHTML=view.programTriggerPathObservationHtml('trigger-original');
      view.bindProgramTriggerPathObservation(panel,'trigger-original');
    });
    assert.ok(!prompt.includes('再核对其真实链接与可见内容'),
      'the public contract must not require links absent from the native association');
    const {readTriggerPathExecution}=require("../../../management_portal/features/test_framework/tau_trigger_path_evidence");
    const expected={triggerPathId:'trigger-original',stepId:'step-original',executionId:'execution-original',residentId:'resident_original',status:'completed'};
    await panel.locator('[data-trigger-path-executions]').waitFor({state:'attached'});
    assert.equal((await readTriggerPathExecution(panel,expected)).ready,false,'collapsed text is not visible evidence');
    await panel.locator('details > summary').click();
    const original=await readTriggerPathExecution(panel,expected);
    assert.equal(original.ready,true,JSON.stringify(original));
    assert.equal(await panel.getByRole('link').count(),0,'the native association is text, not a link');
    for (const key of Object.keys(expected))
      assert.equal((await readTriggerPathExecution(panel,{...expected,[key]:'wrong'})).ready,false,key);
    await panel.locator('details > summary').click();
    assert.equal((await readTriggerPathExecution(panel,expected)).ready,false);
    assert.ok(prompt.includes('这里的关联是普通文本，不是可点击链接'));
    assert.ok(!prompt.includes('再核对其真实链接与可见内容'));
    assert.deepEqual(errors, []);
    console.log('Effect diagnostics stay visible while scrolling at wide/narrow widths; long script wraps without changing its value');
  } finally {await browser.close();}
})().catch(error => {console.error(error); process.exitCode = 1;});
