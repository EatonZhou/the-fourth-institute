'use strict';
// Native ESM consumers with real runtime/Harness DOM and controlled service replies.
// No Workspace entry or optional backend package is loaded by this host.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const {PORTAL_COMPONENTS_STYLES} = require('./portal_components_styles.cjs');

(async () => {
  const browser = await chromium.launch({headless: true, ...(process.env.PORTAL_TEST_CHROMIUM ? {executablePath: process.env.PORTAL_TEST_CHROMIUM} : {})});
  const errors = [], requests = [];
  let page;
  try {
    page = await browser.newPage({viewport: {width: 1000, height: 850}, locale: 'zh-CN'});
    page.setDefaultTimeout(5000);
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => {
      const url = new URL(route.request().url());
      requests.push(url.pathname);
      if (url.hostname !== 'ownership.fixture.invalid') return route.abort();
      if (url.pathname.startsWith('/static/')) return route.fulfill({body: fs.readFileSync(staticPath(url.pathname.slice(8))), contentType: url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript'});
      return route.fulfill({contentType: 'text/html; charset=utf-8', body: '<!doctype html><html lang="zh-CN"><meta charset="utf-8"><body><main style="display:flex;gap:24px;padding:16px"><section style="width:44%"><h2>可编辑的 A</h2><div id="a"></div></section><section style="width:44%"><h2>只读的 B</h2><div id="b"></div></section></main><div id="pending"></div><div id="overlap"></div></body></html>'});
    });
    await page.goto('http://ownership.fixture.invalid');
    for (const name of [...PORTAL_COMPONENTS_STYLES, 'portal_workbench', 'portal_design_system', 'portal_themes', 'portal_resident_menu']) await page.addStyleTag({url: `/static/${name}.css`});
    for (const name of ['portal_text', 'portal_state', 'portal_translations', 'portal_i18n', 'portal_overlay', 'portal_ui', 'portal_detail_surface.mjs', 'portal_model_api_settings']) {
      await page.addScriptTag(name.endsWith('.mjs') ? {url: `/static/${name}`, type: 'module'} : {url: `/static/${name}.js`});
    }
    await page.evaluate(async () => {
      window.runtime = (await import('/static/chat_workspace_runtime_settings.mjs')).default;
      window.harness = (await import('/static/chat_workspace_harness_panel.mjs')).default;
      window.controlsApi = (await import('/static/chat_workspace_runtime_controls.mjs')).default;
      window.deferred = () => {let resolve, reject; const promise = new Promise((a,b) => {resolve=a;reject=b;}); return {promise,resolve,reject};};
      window.toasts = []; PortalUI.toast = text => toasts.push(String(text));
      window.reads = []; window.writes = []; window.projections = []; window.changes = []; window.invalidations = [];
      window.pendingRead = deferred(); window.pendingSave = deferred(); window.oldRead = deferred(); window.overlapReads = 0;
      window.readResult = (id, mode = 'manual') => ({settings: {agent_harness: {mode}}, runtime_settings_access: 'available', runtime_settings_resident_id: id, runtime_settings_revision: 'rev-'+id});
      window.PortalInstructionClient = {execute: async (instruction, args, options) => {
        if (instruction === 'GetResidentSettings') {
          reads.push(args.resident_id);
          if (args.resident_id === 'pending') return pendingRead.promise;
          if (args.resident_id === 'overlap' && ++overlapReads === 1) return oldRead.promise;
          return readResult(args.resident_id);
        }
        if (instruction === 'UpdateResidentSettings') {writes.push({args,options}); return pendingSave.promise;}
        throw new Error('unexpected instruction '+instruction);
      }};
      window.PortalResidentProjection = {
        load: async id => {projections.push(id); return {allows: {UpdateResidentSettings: id !== 'b'}, agent_harness_defaults: {
          tool_output_offloading: {enabled:true,timing:'both',offload_trigger_bytes:8192}, inline_media_history: {enabled:true,trigger_inline_media_bytes:2097152,keep_recent_images:4},
          tool_call_granularity:{enabled:false}, artifact_search_and_slice:{enabled:false}, hash_aware_read_dedup:{enabled:false,min_output_tokens:400},
          unified_resource_recall:{enabled:false},early_context_compaction:{enabled:false},native_tool_loop_governor:{enabled:false,checkpoint_interval:12,max_checkpoints:3},provider_error_continue:{enabled:false},
        }, backend_capabilities: {runtime_capabilities: {harness_features:['tool_output_offloading']}}};},
        invalidate: id => invalidations.push(id),
      };
      window.panels = Object.fromEntries(['a','b','pending','overlap'].map(id => [id,harness.mountResidentHarnessPanel({container:document.getElementById(id),residentId:id,onChanged:()=>changes.push(id)})]));
    });
    const feature = id => page.locator(`#${id} [data-agent-harness-feature-toggle="tool_output_offloading"]`);
    await feature('a').waitFor({state:'attached'}); await feature('b').waitFor({state:'attached'});
    assert.equal(await feature('a').isEnabled(), true);
    assert.equal(await feature('b').isDisabled(), true, 'read-only capabilities remain read-only');
    assert.equal(await page.locator('#a [data-agent-harness-feature-toggle="inline_media_history"]').isDisabled(), true, 'unsupported feature remains disabled');
    if (process.env.RUNTIME_OWNERSHIP_EVIDENCE) await page.screenshot({path:path.join(process.env.RUNTIME_OWNERSHIP_EVIDENCE,'runtime-capabilities.png'),fullPage:true});
    await page.evaluate(async () => {
      panels.pending.destroy(); pendingRead.resolve(readResult('pending'));
      await panels.overlap.reload(); oldRead.resolve(readResult('overlap','auto'));
    });
    await page.waitForFunction(() => overlapReads === 2);
    assert.equal(await page.locator('#overlap [data-agent-harness-mode-toggle]').isChecked(), false, 'late old load cannot replace the newer manual settings');
    assert.equal(await page.evaluate(() => projections.includes('pending')), false, 'destroyed mount does not start a projection read');
    await feature('a').locator('..').click();
    await page.waitForFunction(() => writes.length === 1);
    assert.equal(await feature('a').isDisabled(), true, 'in-flight write locks only its own panel');
    const saved = await page.evaluate(() => writes[0]);
    assert.equal(saved.args.resident_id, 'a'); assert.equal(saved.args.expected_revision, 'rev-a');
    assert.ok(saved.options.idempotencyKey); assert.equal(saved.args.changes.agent_harness.features.tool_output_offloading.enabled, false);
    await page.evaluate(() => {panels.a.destroy(); pendingSave.resolve({});});
    await page.waitForFunction(() => !panels.a.isBusy());
    assert.deepEqual(await page.evaluate(() => changes), [], 'completion does not notify a destroyed host');
    assert.equal(await page.locator('#a').innerText(), '');
    assert.equal(await feature('b').isChecked(), true, 'another mount keeps its settings');
    await page.evaluate(() => {panels.overlap.destroy();});

    // Reopen the same runtime dialog while an older save is still pending.
    await page.evaluate(() => {
      window.firstSave = deferred(); window.dialogWrites = []; window.runtimeCloseEvents = [];
      window.catalog = {models:['small','large'],default_model:'small',runtime_capabilities:{settings:['model']}};
      window.dialog = runtime.createRuntimeSettingsDialog({onClose: context=>runtimeCloseEvents.push(context)});
      dialog.open({model:'small'}, value=>{dialogWrites.push(value);return firstSave.promise;}, {catalog});
    });
    const model = page.locator('.portalRuntimeSettingsOverlay [data-runtime-setting="model"]');
    await model.selectOption('large');
    await page.locator('[data-runtime-settings-submit]').click();
    await page.waitForFunction(() => dialogWrites.length === 1);
    await page.evaluate(() => dialog.open({model:'small'}, value=>dialogWrites.push(value), {catalog}));
    assert.equal(await model.isEnabled(), true, 'a new dialog edit is not locked by an old save');
    await page.evaluate(() => firstSave.reject(new Error('old save failure')));
    assert.equal(await page.locator('.portalRuntimeSettingsOverlay').isVisible(), true);
    await model.selectOption('large'); await page.locator('[data-runtime-settings-submit]').click();
    await page.waitForFunction(() => dialogWrites.length === 2);
    assert.equal(await page.locator('.portalRuntimeSettingsOverlay').isVisible(), false);
    assert.equal(await page.evaluate(() => runtimeCloseEvents.length), 1, 'only the live submission closes');
    await page.evaluate(() => {
      window.destroyedSave = deferred(); dialog.open({model:'small'},()=>destroyedSave.promise,{catalog});
    });
    await page.locator('[data-runtime-settings-submit]').click();
    await page.evaluate(() => {dialog.destroy(); destroyedSave.reject(new Error('destroyed save failure'));});

    // Two runtime controls own separate listener bindings and restart subscriptions.
    await page.evaluate(() => {
      window.bindings = []; window.restartListeners = []; window.refreshes = []; window.opens = [];
      window.PortalResidentRuntimeController = {bind:(id,callbacks)=>{
        const state = {settings:{model:id},catalog:{},canEdit:true,canRestart:true};
        const binding = {id,callbacks,disposed:false,state:()=>state,load:async()=>state,openSettings:async()=>opens.push(id),destroy:()=>binding.disposed=true};
        bindings.push(binding); return binding;
      }};
      window.PortalResidentService = {observeSessionRestart:(id,callback)=>{const sub={id,callback,disposed:false};restartListeners.push(sub);return()=>sub.disposed=true;}};
      window.instances = ['a','b'].map(id=>{
        const el=document.createElement('section');el.innerHTML='<div class="chatTitleLine"><span data-status></span></div><button data-refresh>刷新</button><div data-composer><button data-workspace-runtime-settings-open><span class="composerRuntimeLabel"></span></button></div>';document.body.append(el);
        const controls=controlsApi.createRuntimeControls({contractResidentId:()=>id,contract:()=>({actions:{session_restart:{instruction:'RestartSession'}}}),draftOwner:id,els:{composer:el.querySelector('[data-composer]'),status:el.querySelector('[data-status]'),refresh:el.querySelector('[data-refresh]')},onRefresh:()=>refreshes.push(id)});
        controls.followContractResident(); controls.bindRuntimeButton();return {el,controls};
      });
      instances[0].controls.destroyRuntimeControls();
      bindings[0].callbacks.onChanged(); bindings[1].callbacks.onChanged();
      instances[0].el.querySelector('[data-workspace-runtime-settings-open]').click();
    });
    assert.deepEqual(await page.evaluate(() => refreshes), ['b']);
    assert.deepEqual(await page.evaluate(() => opens), []);
    await page.locator('section').filter({has:page.locator('[data-composer]')}).nth(1).locator('[data-workspace-runtime-settings-open]').click();
    assert.deepEqual(await page.evaluate(() => opens), ['b']);
    await page.evaluate(() => instances[1].controls.releaseRuntimeTarget());
    assert.deepEqual(await page.evaluate(() => restartListeners.map(x=>x.disposed)), [true,true]);
    assert.deepEqual(await page.evaluate(() => bindings.map(x=>x.disposed)), [true,true]);
    await page.evaluate(() => {instances.forEach(x=>{x.controls.destroyRuntimeControls();x.el.remove();});});
    assert.deepEqual(await page.evaluate(() => toasts), []);
    assert.deepEqual(errors, []);
    assert.equal(requests.some(x=>/portal_chat_workspace|portal_model_api_service|chat_workspace_composer/.test(x)), false, 'standalone host does not pull the Workspace or optional Model API service');
    if (process.env.RUNTIME_OWNERSHIP_EVIDENCE) {
      const dir=process.env.RUNTIME_OWNERSHIP_EVIDENCE;fs.mkdirSync(dir,{recursive:true});
      await page.screenshot({path:path.join(dir,'runtime-ownership.png'),fullPage:true});
      fs.writeFileSync(path.join(dir,'runtime-ownership.json'),JSON.stringify({errors,requests,capabilityWrites:await page.evaluate(()=>writes),hostNotifications:await page.evaluate(()=>refreshes),optionalPackagesLoaded:false},null,2));
    }
    console.log('PASS native standalone runtime/Harness, capability guards, stale reads/saves and two-owner teardown');
  } catch (error) {
    console.error(JSON.stringify({errors,body:page ? (await page.locator('body').innerText()).slice(0,2000) : ''}));
    throw error;
  } finally {await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
