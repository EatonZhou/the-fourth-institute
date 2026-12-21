const {scriptTag} = require('../../support/native_fixture_modules.cjs');
// Exercise host integration with real DocumentSession and Preview; only transport
// and independently owned adapters are fixtures. Live auth is a separate check.
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const homeAction = require('./home_dialogue_controls.cjs');
const fs = require('node:fs'), path = require('node:path'), http = require('node:http'), assert = require('node:assert/strict');
const root = path.resolve(__dirname, '../../../management_portal');
const homeHtml = require('./home_document_fixture.cjs')();
const scripts = ['portal_state.js','portal_page_state.js','portal_text.js','portal_translations.js','portal_i18n.js','portal_ui_primitives.js',
  'portal_document_statistics.mjs','portal_preview_contract.js','portal_preview_runtime.js','portal_pdf_preview.js','portal_preview_renderers.js',
  'portal_workspace_surface.mjs',
  'portal_agent_preview_source.js','markdown.js','portal_display_protocol.js','home_dialogue_state.js','portal_file_preview.js','home_dialogue.js'];
const server = http.createServer((req,res) => {
  const pathname = new URL(req.url,'http://localhost').pathname;
  if(pathname === '/static/portal_resource_routes.js') {res.setHeader('Content-Type','text/javascript');return res.end('window.PortalResourceRoutes={schema:"tfi.resource-portal-routes.v1",routes:[],text_resource_types:[],identity_parameters:[]};');}
  if(pathname === '/home') {res.setHeader('Content-Type','text/html');return res.end(homeHtml);}
  if(pathname.startsWith('/api/')) {res.setHeader('Content-Type','application/json');return res.end(JSON.stringify(pathname==='/api/me'?{username:'home-fixture',principal:{kind:'user',id:'home-fixture'},access:{allows:{}}}:{items:[],accounts:[],usage:[],result:{},schema:'tfi.hatg-instruction-result.v2',status:'committed'}));}
  if(pathname === '/static/home_report_fixture.js') {
    res.setHeader('Content-Type','text/javascript');
    return res.end('export const create = options => window.createFixtureReport(options);');
  }
  if(pathname === '/') {res.setHeader('Content-Type','text/html'); return res.end('<!doctype html><meta charset="utf-8"><link rel="stylesheet" href="/static/portal_design_system.css"><link rel="stylesheet" href="/static/home_dialogue.css"><style>body{margin:0}#root{height:800px}</style>' + scripts.map(s=>scriptTag(s)).join('')+'<div id="root"></div>');}
  const core = path.join(root,pathname);
  const file = core.startsWith(root + '/static/') && [
    core, ...['notice_board','pulse','home_report'].map(key => path.join(root,'features',key,pathname)),
  ].find(item => fs.existsSync(item));
  if(!file) {res.statusCode=404;return res.end();}
  res.setHeader('Content-Type', file.endsWith('.css')?'text/css':'text/javascript'); res.end(fs.readFileSync(file));
});
async function checkStoredWorkbench(page, errors) {
  // The outgoing page can save its live layout. Seed the fixture after that
  // save and before the incoming document starts its Workbench controllers.
  await page.addInitScript(()=>{
    const pending = sessionStorage.getItem('home-layout-fixture');
    if (!pending) return;
    sessionStorage.removeItem('home-layout-fixture');
    for (const [key,value] of JSON.parse(pending)) localStorage.setItem(key,JSON.stringify(value));
  });
  assert.equal(await page.locator('.homeDialogueChat').count(),0,'optional component stays lazy on first visit');
  const initial = await page.evaluate(()=>PortalWorkbench.get('home').getState());
  assert.ok(initial.hidden.includes('dialogue-display')); assert.ok(initial.hidden.includes('get-me-aligned')); assert.ok(initial.hidden.includes('my-pulse-publish'));
  const storeFixture = await page.evaluate(()=>{
    const key = (id,user='home-fixture')=>PortalState.storage.key(PortalWorkbench.storage.userStorageKey('workbench',id,user));
    const home = PortalWorkbench.get('home').getState();
    const storedAgentStatus = {
      layout: {type:'stack', id:'custom-stack', activePanelId:'scheduled-triggered', children:[
        {type:'panel', id:'custom-accounts', panelId:'agent-accounts'},
        {type:'panel', id:'custom-trigger', panelId:'scheduled-triggered'},
      ]},
      panelIds:['agent-accounts','scheduled-triggered'],
      hidden:['system-resources','storage-resources','usage-attribution'], collapsed:[],
      activeWorkspaceName:'My Agent Status',
    };
    const agent = {...storedAgentStatus, contentSchemaVersion:99};
    // The old outer layout never included Dialogue. Its absence is a default,
    // while a saved visible panel below is a user's explicit preference.
    home.panelIds = home.panelIds.filter(id=>id!=='dialogue-display');
    home.hidden = home.hidden.filter(id=>id!=='dialogue-display');
    home.savedWorkspaces['workspace-fixture'] = {
      id:'workspace-fixture', name:'My Home', layout:home.layout, hidden:home.hidden,
      hostState:{workbenches:{'home-agent-status':storedAgentStatus}},
    };
    sessionStorage.setItem('home-layout-fixture',JSON.stringify([[key('home'),home],
      [key('home-agent-status'),agent],[key('home-agent-status','another-user'),agent]]));
    return agent;
  });
  await page.reload(); await page.waitForFunction(()=>!!window.PortalHome);
  await page.evaluate(()=>PortalIdentity.load());
  assert.equal(await page.evaluate(()=>PortalIdentity.username()),'home-fixture');
  const ownerState = await page.evaluate(()=>{
    const live = PortalWorkbench.get('home-agent-status').getState();
    const stored = PortalWorkbench.storage.createUserStore({kind:'workbench',id:'home-agent-status',user:PortalIdentity.username()}).read();
    return {live:live.activeWorkspaceName,stored:stored.activeWorkspaceName,keys:Object.keys(localStorage).filter(key=>key.includes('home-agent-status'))};
  });
  assert.equal(ownerState.live,'My Agent Status',JSON.stringify(ownerState));
  assert.equal(await page.locator('.homeDialogueChat').count(),0,'old layout does not spontaneously add the new panel');
  const repaired = await page.evaluate(()=>{
    const storage = PortalWorkbench.storage;
    const store = (id,user='home-fixture')=>storage.createUserStore({kind:'workbench',id,user});
    return {
      live:PortalWorkbench.get('home-agent-status').getState(),
      stored:store('home-agent-status').read(),
      nested:store('home').read().savedWorkspaces['workspace-fixture'].hostState.workbenches['home-agent-status'],
      other:store('home-agent-status','another-user').read(),
    };
  });
  for (const record of [repaired.live, repaired.stored, repaired.nested]) {
    assert.equal(record.layout.id,'custom-stack');
    assert.equal(record.layout.activePanelId,'scheduled-triggered');
    assert.equal(record.layout.children[1].id,'custom-trigger');
    assert.equal(record.layout.children[1].panelId,'scheduled-triggered');
    assert.equal(record.hidden.includes('usage-attribution'),true);
  }
  assert.deepEqual(repaired.other,storeFixture,'another account is untouched');
  // Unknown Panel identities never get silently dropped by a later save.
  const unknown = structuredClone(repaired.stored);
  unknown.layout.children[1].panelId = 'unregistered-panel';
  unknown.layout.activePanelId = 'unregistered-panel';
  await page.evaluate(value=>{
    const key=PortalState.storage.key(PortalWorkbench.storage.userStorageKey('workbench','home-agent-status','home-fixture'));
    sessionStorage.setItem('home-layout-fixture',JSON.stringify([[key,value]]));
  },unknown);
  await page.reload(); await page.waitForFunction(()=>!!window.PortalHome);
  await page.evaluate(()=>PortalIdentity.load());
  await page.evaluate(()=>{ const controller=PortalWorkbench.get('home-agent-status'); controller.showPanel('usage-attribution'); controller.hidePanel('usage-attribution'); });
  assert.deepEqual(await page.evaluate(()=>PortalWorkbench.storage.createUserStore({kind:'workbench',id:'home-agent-status',user:'home-fixture'}).read()),unknown,'uninterpretable saved state remains intact');
  await page.evaluate(value=>{
    const key=PortalState.storage.key(PortalWorkbench.storage.userStorageKey('workbench','home-agent-status','home-fixture'));
    sessionStorage.setItem('home-layout-fixture',JSON.stringify([[key,value]]));
  },repaired.stored);
  await page.reload(); await page.waitForFunction(()=>!!window.PortalHome);
  await page.evaluate(()=>PortalIdentity.load());
  await page.evaluate(()=>{
    const home=PortalWorkbench.get('home');
    home.showPanel('dialogue-display');
    const state=home.getState();
    // A visible saved node is sufficient, even without the panelIds inventory.
    delete state.panelIds;
    state.contentSchemaVersion=1;
    const key=PortalState.storage.key(PortalWorkbench.storage.userStorageKey('workbench','home','home-fixture'));
    sessionStorage.setItem('home-layout-fixture',JSON.stringify([[key,state]]));
  });
  await page.reload(); await page.waitForFunction(()=>PortalWorkbench.get('home')?.getState().panelIds.includes('dialogue-display')
    && !PortalWorkbench.get('home').getState().hidden.includes('dialogue-display'));
  await page.waitForSelector('.homeDialoguePreview',{state:'attached'});
  assert.deepEqual(errors,[]);
}
(async()=>{
  await new Promise(r=>server.listen(0,'127.0.0.1',r)); const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage({viewport:{width:1200,height:860},locale:"zh-CN"}); page.setDefaultTimeout(7000); const errors=[]; page.on('pageerror',e=>{errors.push(e.message);console.error('pageerror', e.message);});
    if (process.argv.includes('--status-recovery')) {
      let reads = 0;
      const run = { type:'resident', resident_id:'resident_000000000009', title:'Fixture',
        lineage_id:'lineage_000000000009', account_id:'antigravity_one' };
      await page.clock.install();
      await page.addInitScript(() => {
        window.EventSource = class extends EventTarget { close() {} };
      });
      await page.route('**/api/instructions/execute', async route => {
        const {instruction} = route.request().postDataJSON();
        const reply = result => route.fulfill({json:{schema:'tfi.hatg-instruction-result.v2', status:'committed', result}});
        if (instruction === 'GetAgentStatusSummary') return reply({status:'ok', ready:true,
          accounts:[{account_id:run.account_id, provider:'antigravity', kind:'subscription_login', quota_windows:[{id:'short', applicable:true, summary:true, label_key:'5 小时', remaining_percent:74}]}]});
        if (instruction !== 'GetActiveAgentOverview') return route.continue();
        reads++;
        if (reads <= 3) return reply({status:'loading', ready:false, refreshing:true});
        if (reads === 4) return; // No HTTP response. The activity reader must time out.
        return reply({status:'ok', ready:true, running:1, running_runs:[run],
          account_groups:[{account_id:run.account_id, running:1, running_runs:[run]}]});
      });
      await page.goto(`http://127.0.0.1:${server.address().port}/home`);
      const quota = page.locator('[data-account-limit-account="antigravity_one"]');
      const board = page.locator('[data-agent-status-runboard]');
      await quota.waitFor({state:'visible'});
      await page.evaluate(() => window.dispatchEvent(new CustomEvent('portal:events-open')));
      const stalled = page.waitForRequest(request => request.url().endsWith('/api/instructions/execute')
        && request.postDataJSON().instruction === 'GetActiveAgentOverview' && reads === 3);
      await board.locator('[role="status"]').waitFor({state:'visible'});
      assert.equal(await board.locator('.agent-status-muted').count(), 0);
      await stalled;
      await page.clock.fastForward(10100);
      await board.locator(`[data-agent-status-resident="${run.resident_id}"]`).waitFor({state:'visible'});
      assert.equal(await board.locator('[role="status"]').count(), 0);
      assert.ok(await quota.isVisible());
      assert.deepEqual(errors, []);
      return;
    }
    if (process.argv.includes('--status-visibility')) {
      let loading = true;
      const calls = {accounts:0, activity:0, scheduled:0, states:0};
      let coldReads = null, publishEmpty;
      const emptyReady = new Promise(resolve => { publishEmpty = resolve; });
      await page.addInitScript(() => {
        window.EventSource = class extends EventTarget { close() {} };
      });
      await page.route('**/api/instructions/execute', async route => {
        const {instruction} = route.request().postDataJSON();
        if (instruction === 'ListResidentStates') {
          calls.states++;
          return route.fulfill({status:503, json:{error:'unavailable'}});
        }
        const owner = {GetAgentStatusSummary:'accounts', GetActiveAgentOverview:'activity',
          GetScheduledTriggerOverview:'scheduled'}[instruction];
        if (!owner) return route.continue();
        calls[owner]++;
        if (owner === 'activity' && coldReads !== null) {
          const result = coldReads-- > 0 ? {status:'loading', ready:false, refreshing:true} : await emptyReady;
          return route.fulfill({json:{schema:'tfi.hatg-instruction-result.v2', status:'committed', result}});
        }
        const pending = owner !== 'scheduled' && loading;
        const result = {status:pending ? 'loading' : 'ok', ready:!pending, refreshing:pending,
          accounts:[], items:[], loaded:true};
        if (owner === 'activity' && !loading) {
          result.running = 1;
          result.running_runs = [{type:'resident', resident_id:'resident_000000000009',
            title:'Fixture', lineage_id:'lineage_000000000009'}];
        }
        await route.fulfill({json:{schema:'tfi.hatg-instruction-result.v2', status:'committed', result}});
      });
      await page.goto(`http://127.0.0.1:${server.address().port}/home`);
      await page.waitForFunction(()=>!!window.PortalHome);
      const toggle = (id, show) => page.evaluate(([id,show]) => {
        const host = PortalWorkbench.get(id === 'agent-status' ? 'home' : 'home-agent-status');
        if (show) host.showPanel(id); else host.hidePanel(id);
      }, [id,show]);
      const notify = () => page.evaluate(() => window.dispatchEvent(new CustomEvent('portal:change', {
        detail:{domains:['projection'], projection_changes:{home_status:{accounts:['sample'],scheduled:['schedule']}}}
      })));
      await toggle('scheduled-triggered',true);
      await page.waitForSelector('[data-agent-status-refresh][aria-busy="true"]');
      await page.waitForTimeout(350);
      assert.ok(calls.accounts && calls.activity && calls.scheduled);
      await toggle('agent-accounts',false);
      const hidden = {...calls};
      await page.waitForTimeout(2350);
      assert.equal(calls.accounts,hidden.accounts,'hidden accounts must stop retrying');
      assert.equal(calls.activity,hidden.activity,'hidden activity must stop retrying');
      loading = false;
      await toggle('agent-accounts',true);
      await page.waitForSelector('[data-agent-status-refresh][aria-busy="false"]');
      await page.waitForTimeout(300);
      assert.equal(calls.accounts,hidden.accounts + 1);
      assert.equal(calls.activity,hidden.activity + 1);
      await page.evaluate(()=> PortalWorkbench.get('home').showPanel('get-me-aligned'));
      await toggle('agent-status',false);
      const collapsed = {...calls};
      assert.ok(collapsed.states > 0, 'the activity row started its own state read');
      await notify();
      await page.waitForTimeout(1350);
      assert.deepEqual(calls,collapsed,'no summary reads under hidden parent');
      await toggle('agent-status',true);
      await page.waitForTimeout(500);
      for (const key of Object.keys(calls)) assert.equal(calls[key],collapsed[key]+1,`restore ${key} once`);
      // A view that is already displaying activity can receive several cold
      // responses when the server invalidates the overview during a rebuild.
      const resident = page.locator('[data-agent-status-runboard] [data-agent-status-resident="resident_000000000009"]');
      await resident.waitFor({state:'attached'});
      const initialIcon = await resident.elementHandle();
      const initialReads = calls.activity;
      await page.evaluate(() => {
        for (let i = 0; i < 20; i++) window.dispatchEvent(new CustomEvent('portal:change', {
          detail: {domains: ['resident'], resident_events: [
            {resident_id:'resident_000000000009', event_type:'resident.activity.changed', live:true},
            {resident_id:'resident_000000000009', event_type:'conversation.message.updated'},
          ]},
        }));
      });
      await page.waitForTimeout(1700);
      assert.equal(calls.activity, initialReads, 'streaming progress does not reload the activity overview');
      coldReads = 2;
      const nextSnapshot = page.waitForRequest(request =>
        request.url().endsWith('/api/instructions/execute') && request.method() === 'POST' &&
        request.postDataJSON().instruction === 'GetActiveAgentOverview' && coldReads === 0);
      await page.evaluate(() => window.dispatchEvent(new CustomEvent('portal:change', {
        detail:{domains:['projection'], projection_changes:{'active-agents':{snapshot:['change']}}}
      })));
      await nextSnapshot;
      assert.equal(await initialIcon.evaluate(icon=>icon.isConnected), true, 'cold reads must keep the existing activity icon');
      assert.equal(await page.locator('[data-agent-status-runboard] .agent-status-muted').count(), 0);
      publishEmpty({status:'ok', ready:true, running:0, running_runs:[]});
      await resident.waitFor({state:'detached'});
      assert.deepEqual(errors,[]);
      console.log('Account and scheduled panels stop hidden reads and recover on reveal',calls);
      return;
    }
    if (process.argv.includes('--gpu-status')) {
      const reads = [];
      let state = 'empty', refreshing = false, mixed = false, holdRead, holdQuota;
      let quotaReads = 0, lifetime = 1;
      const committed = result => ({json:{schema:'tfi.hatg-instruction-result.v2', status:'committed', result}});
      // Keep the native refresh coordinator. Deliver projection events explicitly.
      await page.addInitScript(() => {
        window.EventSource = class extends EventTarget { close() {} };
      });
      const change = (fields, repeat = 1) => page.evaluate(({fields, repeat}) => {
        const detail = {domains:['projection'], projection_changes:{home_status:fields}};
        for (let i=0; i<repeat; i++) window.dispatchEvent(new CustomEvent('portal:change', {detail}));
      }, {fields, repeat});
      await page.route('**/api/instructions/execute', async route => {
        const request = route.request().postDataJSON();
        if (request.instruction === 'GetAgentStatusSummary') {
          quotaReads++;
          if (holdQuota) await holdQuota;
          return route.fulfill(committed({status:'ok',accounts:[],refresh_retry_after_seconds:600}));
        }
        if (request.instruction !== 'GetDeviceStatus' || request.arguments?.kind !== 'gpu') {
          return route.continue();
        }
        reads.push(request.arguments);
        if (holdRead) await holdRead;
        const available = ['empty','idle'].includes(state) ? 1 : 0;
        const result = {status:'ok', gpu_count:1, available_gpu_count:available,
          refreshing, refresh_after_seconds:lifetime, servers:[{display_name:'A100', gpu_count:1,
            updated_at:'2026-12-16T04:50:00Z', status:'ok', refreshing, available_gpu_count:available,
            gpus:[{index:4, state, name:'A100', gpu_util_percent:({empty:0,idle:39,busy:100})[state],
              compute_processes_known: state !== 'unknown',
              compute_processes: ['busy','idle'].includes(state) ? [{pid:1234,used_memory_mb:null}] : []}]}]};
        if (mixed) {
          result.servers.push({display_name:'H100', gpu_count:1, status:'ok', available_gpu_count:1,
            refresh_after_seconds:60, gpus:[{index:0, state:'idle', name:'H100'}]});
          result.gpu_count++;
          result.available_gpu_count++;
        }
        await route.fulfill(committed(result));
      });
      await page.goto(`http://127.0.0.1:${server.address().port}/home`);
      await page.waitForFunction(()=>!!window.PortalHome);
      const show = () => page.evaluate(() => {
        PortalWorkbench.get("home").showPanel("agent-status");
        PortalWorkbench.get("home").focusPanel("agent-status");
        PortalWorkbench.get("home-agent-status").showPanel("agent-accounts");
        PortalWorkbench.get("home-agent-status").showPanel("system-resources");
        PortalWorkbench.get("home-agent-status").focusPanel("system-resources");
      });
      await show();
      const row = page.locator('[data-home-component="system-resources"] .agent-status-gpu-row');
      const label = row.locator('.agent-status-gpu-title span:last-child');
      await label.filter({hasText:/^empty$/}).waitFor();
      await page.evaluate(() => window.dispatchEvent(new Event("portal:events-open")));
      assert.equal(reads[0].refresh, undefined);
      const initial = reads.length;
      await change({accounts:['sample']});
      await label.filter({hasText:/^unknown$/}).waitFor();
      await change({accounts:['ready'],disk:['ready']});
      await page.waitForTimeout(350);
      assert.equal(reads.length, initial, 'fresh samples, expiry, summary receipts and disk events do not probe');
      const gpuPanel = page.locator('[data-home-component="system-resources"]');
      assert.equal(await gpuPanel.locator('.agent-status-error').count(), 0, 'expiry is not a failed refresh');
      const beforeQuota = quotaReads;
      let releaseQuota;
      holdQuota = new Promise(resolve => { releaseQuota = resolve; });
      state = 'busy';
      lifetime = 60;
      await change({accounts:['sample']}, 10);
      await label.filter({hasText:/^busy$/}).waitFor();
      assert.equal(reads.length - initial, 1, 'quota change burst should coalesce');
      assert.ok(quotaReads > beforeQuota, 'account read must start alongside GPU');
      releaseQuota();
      const header = page.locator('[data-home-component="system-resources"] .agent-status-gpu-head');
      assert.match(await header.innerText(), /0\/1 可用.*\d+:\d+:\d+/);
      assert.match(await row.innerText(), /pid 1234/);
      state = 'idle';
      await change({gpu:['ready']});
      await label.filter({hasText:/^idle$/}).waitFor();
      assert.match(await header.innerText(), /1\/1 可用/);
      assert.match(await row.innerText(), /pid 1234/);
      state = 'unknown';
      await page.evaluate(() => window.dispatchEvent(new CustomEvent("portal:events-ready", {detail:{snapshot_required:true}})));
      await row.filter({hasText:'计算进程信息暂不可用'}).waitFor();
      assert.doesNotMatch(await row.innerText(), /No process|没有进程/);
      assert.ok(reads.length >= 4);
      assert.ok(reads.every(read => !read.refresh));
      mixed = true;
      state = 'empty';
      lifetime = 0.5;
      await change({gpu:['ready']});
      await label.nth(1).filter({hasText:/^idle$/}).waitFor();
      await page.evaluate(() => PortalWorkbench.get("home-agent-status").hidePanel("system-resources"));
      const count = reads.length;
      await change({gpu:['ready'],accounts:['accounts']});
      await page.waitForTimeout(650);
      assert.equal(reads.length, count);
      mixed = false;
      lifetime = 60;
      refreshing = true;
      let release;
      holdRead = new Promise(resolve => { release = resolve; });
      await show();
      await page.waitForTimeout(150);
      assert.deepEqual(await label.allInnerTexts(), ['unknown','idle'], 'only the expired server is unknown');
      assert.match(await gpuPanel.locator('.agent-status-resource-line').innerText(), /1\/2 可用/);
      release();
      await label.filter({hasText:/^empty$/}).waitFor();
      const pending = reads.length;
      assert.match(await header.innerText(), /刷新中/);
      await page.waitForTimeout(5500);
      assert.equal(reads.length, pending + 1, 'one catch-up for a lost completion');
      assert.doesNotMatch(await header.innerText(), /刷新中/);
      await page.waitForTimeout(5000);
      assert.equal(reads.length, pending + 1, 'no repeat poll while still collecting');
      state = 'busy';
      refreshing = false;
      await change({gpu:['ready']});
      await label.filter({hasText:/^busy$/}).waitFor();
      assert.deepEqual(errors, []);
      console.log('GPU event refresh, idle expiry, quota fanout, reconnection and bounded recovery passed');
      return;
    }
    await page.goto(`http://127.0.0.1:${server.address().port}`);
    await page.evaluate(()=>{
      window.calls=[]; window.pending=[]; window.rejectSave=false; window.previewReads=0; window.denyPreview=false; window.canEditPreview=true;
      window.fixtureIdentity='home-fixture'; window.PortalIdentity={peek:()=>({username:fixtureIdentity})};
      window.PortalUI = {confirm:async()=>true};
      window.PortalAPI = {get:async()=>({}),post:async()=>({})}; window.PortalResidentService={};
      window.workspaceContent='workspace original'; window.failPermission=false;
      window.PortalInstructionClient={execute:async(name,args,options)=>{
        calls.push({name,args,options});
        if(name==='ResolveResource') return {target:{target_kind:'file',exists:true,address:args.address,file_reference:{workspace_id:'workspace_0123456789ab',relative_path:'notes 100%.md'}}};
        if(name==='CheckInstructionPermission') {if(failPermission)throw new Error('权限服务暂不可用'); return {allowed:canEditPreview};}
        if(rejectSave)throw new Error('保存冲突');
        if(name==='UpdateWorkspaceFile') {window.workspaceContent=args.content; return {version:'updated'};}
        return {resource:{content:args.changes.text,version:2}};
      }};
      window.PortalResourceChips={resourceAddressFromPreviewRequest:r=>/^(article|workspace)_/.test(r.resourceAddress)?r.resourceAddress:'',
        loadReference:async address=>({title:'真实目标 '+address.slice(-12)}),
        loadPreview:async (address,options)=>{previewReads++; calls.push({previewOptions:options}); if(window.holdPreview) await new Promise(resolve=>window.finishPreview=resolve); if(denyPreview)throw Object.assign(new Error('当前来源不可读'),{status:403}); const workspace=address.startsWith('workspace_'); return {source:'resource',resource_id:address.split('/')[0],resource_address:address,title:'真实预览契约',kind:'text',content:workspace?workspaceContent:'original',content_url:'/api/resources/content?address='+encodeURIComponent(address),version:1,capabilities:{edit:!workspace&&canEditPreview,save:!workspace&&canEditPreview}};}};
      window.PortalFileLinks={describe:()=>null};
      window.PortalNav={personalAssistantTarget:async()=>window.assistantReady && ({resident_id:'resident_0123456789ab',lineage_id:'lineage_0123456789ab',title:'current facade'})};
      window.PortalChatWorkspace={panelPackage:{create:options=>{window.chatOptions=options; options.root.textContent='Chat transport fixture'; return {workspace:{addReference:value=>calls.push({reference:value})},setPresented:value=>calls.push({chatPresented:value}),destroy:()=>calls.push({chatDestroyed:true})};}}};
      window.__PORTAL_FRONTEND__={modules:{report:'/static/home_report_fixture.js'}};
      window.createFixtureReport=({root,onSelection})=>{window.reportSelection=onSelection; let presented=true; return {show(target){calls.push({reportShowPresented:presented}); root.textContent=target.id; return new Promise(resolve=>pending.push({resolve,target}));},setPresented(value){presented=value; calls.push({reportPresented:value}); if(window.rejectPresentation&&value) return Promise.resolve({error:new Error('地图恢复失败')});},destroy(){calls.push({adapterDestroyed:true});}};};
      window.controller=PortalHomeDialogue.connect({root:document.querySelector('#root'),context:{currentUserReady:Promise.resolve()}});
    });
    const retryAssistant = page.locator('.homeDialogueChat').locator('..').getByRole('button', {name:/重试个人助手|Retry assistant/});
    await retryAssistant.waitFor({state:'visible'});
    assert.match(await page.locator('.homeDialogueChat').locator('..').innerText(), /还没准备好|isn.t ready/);
    await page.evaluate(() => { window.assistantReady = true; });
    await retryAssistant.click();
    await page.waitForFunction(()=>!!window.chatOptions);
    assert.equal(await retryAssistant.isVisible(), false);
    if (process.argv.includes('--tabs-only')) {
      await require('./home_preview_tabs.cjs')(page, assert, homeAction);
      assert.deepEqual(errors, []);
      console.log('Home shared Preview replacement/pinning/dedup/dirty/error/race/history passed');
      return;
    }
    if(process.argv.includes('--local-state')) {
      for (const schemaVersion of [undefined, 'unrecognized-local-label']) {
        const before = await page.evaluate(schemaVersion=>{
          window.controller.destroy();
          const store = PortalPageState.create('home-dialogue-display',{user:()=> 'home-fixture'});
          const state = {entries:[
            {intent:{view:'preview',target:{address:'article_0123456789ab'}},pinned:true},
            {intent:{view:'preview',target:{address:'javascript:alert(1)'}}},
          ]};
          store.replace(schemaVersion === undefined ? state : {...state,schemaVersion});
          window.controller = PortalHomeDialogue.connect({root:document.querySelector('#root'),
            context:{currentUserReady:Promise.resolve({username:'home-fixture'})}});
          return previewReads;
        },schemaVersion);
        await page.waitForFunction(()=>document.querySelectorAll('.homeDialogueEntry').length===1);
        assert.equal(await page.evaluate(()=>previewReads),before,'restoration does not read resources automatically');
        assert.equal(await page.locator('.homeDialoguePreview .portalDocumentTab.is-active').count(),0);
      }
      await page.goto(`http://127.0.0.1:${server.address().port}/home`);
      await page.waitForFunction(()=>!!window.PortalHome);
      await checkStoredWorkbench(page, errors);
      console.log('Home local state browser: label-free deferred restoration, layouts, current panel identities and account isolation passed');
      return;
    }
    // Manual navigation and pinned late result.
    await page.evaluate(()=>PortalPreview.request(PortalDisplayProtocol.previewRequest({view:'report',target:{kind:'lineage',id:'lineage_0123456789ab'}})));
    await page.waitForFunction(()=>pending.length > 0).catch(async error=>{console.error(await page.locator('#root').innerText());console.error(errors);throw error;});
    await page.evaluate(async()=>{
      pending.shift().resolve();
      const failedTarget={resident_id:'resident_0123456789ab'}, sentTarget={resident_id:'resident_0123456789ab'};
      window.failedProtocol=JSON.parse((await chatOptions.submissionContext(failedTarget)).context_text.split('示例结构：')[1].split('\n')[0]);
      window.protocol=JSON.parse((await chatOptions.submissionContext(sentTarget)).context_text.split('示例结构：')[1].split('\n')[0]);
      chatOptions.onAcknowledgement({}, {target:sentTarget});
      chatOptions.onDetail({snapshot:{messages:[{role:'assistant',message_id:'failed-result',content_parts:[{type:'text',text:'```portal-home-display\n'+JSON.stringify({...failedProtocol,target:{kind:'lineage',id:'lineage_abcdefabcdef'}})+'\n```'}]}]}});
    });
    assert.equal(await page.locator('.homeDialogueEntry').count(),1,'failed send is not acknowledged by the next success');
    // Native Preview owns the complete chrome at both desktop and narrow sizes.
    for (const width of [1200,390]) {
      await page.setViewportSize({width,height:860});
      if(width===390) await page.locator('.homeDialogueTabs').getByRole('button',{name:'展示',exact:true}).click();
      assert.equal(await page.locator('.homeDialoguePreview').evaluate(el=>!!el.__portalWorkbenchPreviewPanel),true);
      assert.equal(await page.locator('.homeDialogueDisplayBar').count(),0);
      await page.locator('.homeDialoguePreview [data-portal-preview-path]').click();
      const pathInput=page.locator('.homeDialoguePreview .portalPreviewPathInput');
      await pathInput.press('Escape');
    }
    await page.setViewportSize({width:1200,height:860});
    assert.equal(await page.evaluate(async()=>{
      const before=calls.filter(c=>'reportPresented' in c).length;
      document.querySelector('#root').style.height='780px'; await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
      return calls.filter(c=>'reportPresented' in c).length-before;
    }),0,'resizing an active adapter does not repeat setPresented or reload');
    // Domain reports have no filesystem address. Their reference retains the actual request, focus and sources.
    await page.evaluate(()=>reportSelection({kind:'report',target:{kind:'task',id:'resident_0123456789ab/msg_abcdefabcdef'},focus:'direction-x',label:'任务进展',text:'实际任务状态',sources:[{address:'article_0123456789ab',version:3}]}));
    const quote = page.locator('.homeDialoguePreview .homeDialogueQuote');
    assert.equal(await quote.getAttribute('aria-label'),'引用到输入框');
    assert.ok(await quote.evaluate(el=>{
      const tabs=el.parentElement.querySelector('.portalDocumentTabs');
      return tabs && tabs.getBoundingClientRect().right<=el.getBoundingClientRect().left && getComputedStyle(el).position!=='fixed';
    }),'the selection action has its own space next to the tabs');
    await quote.click();
    const reference=await page.evaluate(()=>calls.find(c=>c.reference).reference);
    assert.equal(reference.path,undefined); assert.ok(reference.text.includes('resident_0123456789ab/msg_abcdefabcdef')); assert.ok(reference.text.includes('article_0123456789ab')); assert.deepEqual(reference.source_message_ids,['msg_abcdefabcdef']);
    await homeAction(page,'固定展示');
    await page.evaluate(()=>{chatOptions.onDetail({snapshot:{messages:[{role:'assistant',message_id:'msg_123456789abc',content_parts:[{type:'text',text:'```portal-home-display\n'+JSON.stringify({...protocol,target:{kind:'lineage',id:'lineage_abcdefabcdef'}})+'\n```'}]}]}});});
    await page.waitForFunction(()=>calls.filter(c=>'reportShowPresented' in c).length===2).catch(async error=>{
      throw new Error(`${error.message}; entry failures: ${await page.locator('.homeDialogueEntryNotice').allTextContents()}`);
    });
    assert.equal(await page.evaluate(()=>calls.filter(c=>'reportShowPresented' in c).at(-1).reportShowPresented),false,'queued report receives hidden state before show');
    assert.ok((await page.locator('.homeDialoguePreview [data-portal-preview-path]').textContent()).includes('0123456789ab'));
    await page.waitForFunction(()=>pending.length > 0).catch(async error=>{console.error(await page.locator('#root').innerText());console.error(errors);throw error;});
    await page.evaluate(()=>pending.shift().resolve());
    assert.ok((await page.locator('.homeDialoguePreview [data-portal-preview-path]').textContent()).includes('0123456789ab'));
    // Existing preview/session editing, failed save, history preservation, then actual save contract.
    await page.evaluate(()=>PortalPreview.request({resourceAddress:'article_0123456789ab'}));
    const previewDoc=page.locator('.homeDialogueEntry:not([hidden]) .portalFileDocument');
    await previewDoc.waitFor();
    assert.ok(!await quote.isVisible(),'no stale report action in a new preview');
    await previewDoc.evaluate(el=>{
      const range=document.createRange(); range.selectNodeContents(el);
      getSelection().removeAllRanges(); getSelection().addRange(range);
      el.dispatchEvent(new MouseEvent('mouseup',{bubbles:true}));
    });
    await quote.waitFor();
    await page.evaluate(()=>getSelection().removeAllRanges());
    await quote.waitFor({state:'hidden'});
    await page.getByRole('button',{name:'编辑当前文件的源码',exact:true}).click(); await page.getByRole('textbox',{name:'文件草稿',exact:true}).fill('draft kept');
    await page.evaluate(()=>{window.rejectSave=true;}); await page.getByRole('button',{name:'保存当前文件',exact:true}).click(); await page.getByText('保存冲突',{exact:true}).waitFor();
    await homeAction(page,'返回上一展示');
    const values=await page.locator('.homeDialoguePreview [data-portal-document-tab]').evaluateAll(options=>options.map(o=>o.dataset.portalDocumentTab));
    await page.locator(`[data-portal-document-tab=${JSON.stringify(values.at(-1))}]`).click(); assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true}).inputValue(),'draft kept');
    await page.evaluate(()=>{window.rejectSave=false;}); await page.getByRole('button',{name:'保存当前文件',exact:true}).click();
    await page.waitForFunction(()=>calls.filter(c=>c.name==='UpdateResource').length===2);
    assert.equal(await page.evaluate(()=>calls.filter(c=>c.name==='UpdateResource').at(-1).args.changes.text),'draft kept');
    await page.evaluate(()=>{window.rejectPresentation=true;}); await page.locator(`[data-portal-document-tab=${JSON.stringify(values[1])}]`).click();
    await page.getByText('地图恢复失败',{exact:true}).waitFor();
    await page.evaluate(()=>{window.rejectPresentation=false;}); await page.locator(`[data-portal-document-tab=${JSON.stringify(values.at(-1))}]`).click(); await page.getByRole('textbox',{name:'文件草稿',exact:true}).waitFor({state:'visible'});
    // Keyboard and pointer resizing; narrow component in a wide desktop viewport.
    const divider=page.getByRole('separator',{name:'调整对话与展示宽度',includeHidden:true});
    await divider.focus(); await divider.press('ArrowRight'); assert.equal(await divider.getAttribute('aria-valuenow'),'45');
    const dividerBox=await divider.boundingBox(); await page.mouse.move(dividerBox.x+4,dividerBox.y+40); await page.mouse.down(); await page.mouse.move(600,dividerBox.y+40); await page.mouse.up();
    const ratio=await divider.getAttribute('aria-valuenow'); assert.equal(ratio,'50');
    const beforeResize=await page.evaluate(()=>calls.filter(c=>'reportPresented' in c).length);
    await page.evaluate(()=>{document.querySelector('#root').style.maxWidth='520px';}); await page.waitForFunction(()=>document.querySelector('#root').dataset.narrow==='true');
    await homeAction(page,'展开'); await page.waitForFunction(()=>document.querySelector('#root').dataset.narrow==='false');
    await homeAction(page,'返回原布局'); await page.waitForFunction(()=>document.querySelector('#root').dataset.narrow==='true');
    assert.equal(await divider.getAttribute('aria-valuenow'),ratio);
    assert.equal(await page.evaluate(()=>calls.filter(c=>'reportPresented' in c).length),beforeResize,'resize does not reload hidden history adapters');
    await page.setViewportSize({width:480,height:800}); await page.locator('.homeDialogueTabs').getByRole('button',{name:'对话',exact:true}).click();
    assert.equal(await page.locator('.homeDialogueDisplay').isVisible(),false);
    await page.locator('.homeDialogueTabs').getByRole('button',{name:'展示',exact:true}).click(); assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true}).inputValue(),'draft kept');
    await page.evaluate(()=>controller.destroy()); assert.equal(await page.locator('#root').textContent(),'');
    // The real host and preview own a single recoverable failure, including restoration.
    await page.setViewportSize({width:945,height:860});
    await page.evaluate(()=>{
      localStorage.clear(); document.querySelector('#root').style.maxWidth=''; window.denyPreview=true;
      window.readsBeforeRestore=previewReads;
      PortalPageState.create('home-dialogue-display',{user:()=> 'home-fixture'}).write({schemaVersion:'unrecognized-local-label',
        entries:[{intent:{view:'preview',target:{address:'article_0123456789ab'}}}],active:0,pane:'display'});
      window.controller=PortalHomeDialogue.connect({root:document.querySelector('#root'),context:{currentUserReady:Promise.resolve({username:'home-fixture'})}});
    });
    await page.waitForFunction(()=>document.querySelectorAll('.homeDialogueEntry').length===1);
    assert.equal(await page.evaluate(()=>previewReads),await page.evaluate(()=>readsBeforeRestore),'saved targets do not trigger a default read');
    assert.equal(await page.locator('.homeDialoguePreview .portalDocumentTab.is-active').count(),0);
    assert.equal(await page.locator('.portalFilePreviewFailure').count(),0,'no default failure or preview adapter');
    if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'preview-idle-945.png')});}
    await page.locator('.homeDialoguePreview [data-portal-document-tab]').first().click();
    const failure=page.locator('.portalFilePreviewFailure');
    await failure.getByRole('heading',{name:'暂时无法访问此文件'}).waitFor();
    assert.equal(await failure.locator('code').textContent(),'article_0123456789ab');
    assert.equal(await page.getByRole('button',{name:'重试访问',exact:true}).count(),1);
    assert.equal(await page.getByRole('button',{name:'重试读取',exact:true}).count(),0);
    // Native tabs omit hover titles; the selected document keeps its failure
    // in the Preview body, with the concrete address and retry checked above.
    assert.equal(await page.locator('.homeDialoguePreview .portalDocumentTab.is-active').getAttribute('aria-selected'),'true');
    const failedTabKey=await page.locator('.homeDialoguePreview .portalDocumentTab.is-active [data-portal-document-tab]').getAttribute('data-portal-document-tab');
    await failure.getByText('查看错误详情',{exact:true}).click();
    assert.equal(await page.getByText('当前来源不可读',{exact:true}).count(),1);
    await failure.getByText('查看错误详情',{exact:true}).click();
    if(process.env.SCREENSHOT_DIR){fs.mkdirSync(process.env.SCREENSHOT_DIR,{recursive:true});await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'preview-denied-945.png')});}
    await page.setViewportSize({width:390,height:844});
    await page.waitForFunction(()=>document.querySelector('#root').dataset.narrow==='true');
    await page.locator('.homeDialogueTabs').getByRole('button',{name:'展示',exact:true}).click();
    await failure.waitFor({state:'visible'});
    assert.ok(await failure.evaluate(el=>el.scrollWidth<=el.clientWidth),'failure card fits narrow display');
    if(process.env.SCREENSHOT_DIR)await page.screenshot({path:path.join(process.env.SCREENSHOT_DIR,'preview-denied-390.png')});
    await page.locator('.homeDialogueTabs').getByRole('button',{name:'对话',exact:true}).click();
    await page.locator('.homeDialogueTabs').getByRole('button',{name:'展示',exact:true}).click();
    await failure.waitFor({state:'visible'});
    assert.equal(await page.getByRole('button',{name:'重试读取',exact:true}).count(),0,'restoring a denied preview does not duplicate the failure');
    await page.evaluate(()=>{window.denyPreview=false;});
    await failure.getByRole('button',{name:'重试访问',exact:true}).click();
    await failure.waitFor({state:'hidden'});
    await page.waitForFunction(()=>document.querySelector('.portalFileDocument').textContent.includes('original'));
    assert.equal(await page.locator('.homeDialoguePreview .portalDocumentTab.is-active [data-portal-document-tab]').getAttribute('data-portal-document-tab'),failedTabKey,'successful internal retry retains the selected document');
    await page.evaluate(()=>{window.denyPreview=true;window.dispatchEvent(new Event('portal:permissions-changed'));});
    await failure.waitFor({state:'visible'});
    assert.equal(await page.locator('.portalFileDocument').textContent(),'','permission loss clears the previously rendered content');
    await failure.getByRole('button',{name:'打开其他内容',exact:true}).click();
    assert.equal(await page.locator('.homeDialoguePreview .portalPreviewPathInput').inputValue(),'article_0123456789ab');
    await page.locator('.homeDialoguePreview .portalPreviewPathInput').press('Escape');
    await failure.getByRole('button',{name:'关闭此展示',exact:true}).click();
    await failure.waitFor({state:'detached'});
    assert.equal(await page.getByRole('button',{name:'重试访问',exact:true}).count(),0);
    await page.evaluate(()=>{controller.destroy();window.denyPreview=false;});
    await page.evaluate(()=>{
      window.mountFilePreview=()=>{
        const root=document.querySelector('#root');root.replaceChildren();
        const pane=document.createElement('div');root.append(pane);
        const preview=PortalWorkspaceSurface.panelPackages.preview.create({root:pane,explorer:false});
        const body=preview.surface.element('preview');body.replaceChildren();
        let alive=true,file;
        const update=()=>{if(!alive||!file)return;const toolbar=file.toolbar();preview.setPresentation({tabs:[],path:file.snapshot().payload?.resource_address || '',document:toolbar.document,download:toolbar.download,actions:toolbar.actions});};
        file=PortalFilePreview.create({root:body,onChange:()=>queueMicrotask(update)});
        return {...file,destroy(){alive=false;file.destroy();preview.destroy();root.replaceChildren();}};
      };
    });
    // Real DocumentSession + Preview access lifecycle. No cached content is revealed before the new read.
    await page.evaluate(()=>{window.access=mountFilePreview(); access.setPresented(false); window.readsBefore=previewReads; return access.show({address:'article_0123456789ab'});});
    assert.equal(await page.evaluate(()=>previewReads),await page.evaluate(()=>readsBefore),'hidden preview does not read');
    await page.evaluate(()=>access.setPresented(true)); await page.getByRole('button',{name:'编辑当前文件的源码',exact:true}).click(); await page.getByRole('textbox',{name:'文件草稿',exact:true}).fill('recoverable draft');
    assert.ok(await page.evaluate(()=>calls.filter(c=>c.previewOptions).every(c=>c.previewOptions.allowCached===false && c.previewOptions.readOnly===false)),'fresh server capabilities determine editing');
    await page.evaluate(()=>{access.setPresented(false); window.denyPreview=true;}); await page.evaluate(()=>access.setPresented(true));
    assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true}).isVisible(),false); assert.equal(await page.locator('.portalFileDocument').textContent(),'');
    assert.equal(await page.evaluate(()=>access.snapshot().draft),'recoverable draft');
    await page.evaluate(()=>{window.denyPreview=false;}); await page.getByRole('button',{name:'重试访问',exact:true}).click(); await page.getByRole('textbox',{name:'文件草稿',exact:true}).waitFor({state:'visible'});
    assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true}).inputValue(),'recoverable draft');
    await page.evaluate(()=>{window.canEditPreview=false; window.dispatchEvent(new CustomEvent('portal:permissions-changed'));});
    await page.waitForFunction(()=>document.querySelector('.portalFileEditor').disabled);
    assert.equal(await page.getByRole('button',{name:'保存当前文件',exact:true}).isEnabled(),false);
    await page.evaluate(()=>{window.fixtureIdentity='other-user'; window.dispatchEvent(new CustomEvent('portal:identity-changed'));});
    assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true}).isVisible(),false); assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true,includeHidden:true}).inputValue(),'');
    await page.evaluate(()=>{window.fixtureIdentity='home-fixture'; window.canEditPreview=true; window.dispatchEvent(new CustomEvent('portal:identity-changed'));}); await page.getByRole('textbox',{name:'文件草稿',exact:true}).waitFor({state:'visible'});
    assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true}).inputValue(),'recoverable draft');
    await page.evaluate(()=>{access.setPresented(false); window.holdPreview=true; window.restoring=access.setPresented(true);});
    assert.equal(await page.getByRole('textbox',{name:'文件草稿',exact:true}).isVisible(),false);
    await page.evaluate(async()=>{access.destroy(); finishPreview(); await restoring;});
    assert.equal(await page.locator('#root').textContent(),'','late authorization completion never recreates a destroyed view');
    // Workspace resources expose no UpdateResource text capability. Use the
    // server-resolved Workspace address and current-actor file permission.
    await page.evaluate(async()=>{
      window.holdPreview=false; window.workspaceAddress='workspace_0123456789ab/file/notes 100%25.md';
      window.filePreview=mountFilePreview();
      await filePreview.show({address:workspaceAddress});
    });
    await page.getByRole('button',{name:'编辑当前文件的源码',exact:true}).click(); await page.getByRole('textbox',{name:'文件草稿',exact:true}).fill('workspace saved');
    await page.getByRole('button',{name:'保存当前文件',exact:true}).click();
    await page.waitForFunction(()=>calls.some(c=>c.name==='UpdateWorkspaceFile'));
    const fileSave=await page.evaluate(()=>calls.find(c=>c.name==='UpdateWorkspaceFile'));
    assert.equal(fileSave.args.address,'workspace_0123456789ab/file/notes 100%25.md'); assert.equal(fileSave.args.content,'workspace saved');
    assert.equal(fileSave.options.expectedVersion[fileSave.args.address],require('node:crypto').createHash('sha256').update('workspace original').digest('hex'));
    assert.deepEqual(await page.evaluate(()=>calls.filter(c=>c.name==='CheckInstructionPermission').at(-1).args),{principal_id:'home-fixture',instruction:'UpdateWorkspaceFile',arguments:{address:'workspace_0123456789ab/file/notes 100%25.md',content:''}});
    await page.evaluate(async()=>{filePreview.destroy(); window.filePreview=mountFilePreview(); await filePreview.show({address:workspaceAddress});});
    assert.equal(await page.evaluate(()=>filePreview.snapshot().payload.content),'workspace saved','fresh read returns saved file content');
    assert.ok((await page.locator('.portalFileDocument').innerText()).includes('workspace saved'));
    await page.evaluate(async()=>{window.canEditPreview=false; filePreview.setPresented(false); await filePreview.setPresented(true);});
    assert.equal(await page.getByRole('button',{name:'编辑当前文件的源码',exact:true}).isEnabled(),false); assert.equal(await page.locator('.portalFileDocument').isVisible(),true,'readable but not writable stays read-only');
    await page.evaluate(async()=>{window.canEditPreview=true; window.failPermission=true; filePreview.setPresented(false); await filePreview.setPresented(true);});
    assert.equal(await page.getByRole('button',{name:'编辑当前文件的源码',exact:true}).isEnabled(),false); await page.getByText('文件可读，但无法核对编辑权限：权限服务暂不可用',{exact:true}).waitFor();
    await page.evaluate(()=>{window.failPermission=false;}); await page.getByRole('button',{name:'重试访问',exact:true}).click(); await page.getByRole('button',{name:'编辑当前文件的源码',exact:true}).waitFor();
    await page.evaluate(()=>filePreview.destroy());
    assert.deepEqual(errors,[]);
    await page.setViewportSize({width:1200,height:860});
    await page.goto(`http://127.0.0.1:${server.address().port}/home`);
    await page.waitForFunction(()=>!!window.PortalHome);
    const quoted=await page.evaluate(async reference=>(await import("/static/chat_workspace_composer.mjs")).default.createConversationSelectionReference(reference),reference);
    assert.equal(quoted.content_type,'text/x-portal-preview-reference'); assert.ok(quoted.reference_text.includes('resident_0123456789ab/msg_abcdefabcdef'));
    await checkStoredWorkbench(page, errors);
    await page.goto(`http://127.0.0.1:${server.address().port}/home?home_component=dialogue-display`);
    await page.waitForSelector('.homeDialoguePreview',{state:'attached'});
    await page.evaluate(()=>PortalPreview.request({resourceAddress:'article_0123456789ab'}));
    const beforeExpand=await page.evaluate(()=>JSON.stringify(PortalWorkbench.get('home').getState().layout));
    await homeAction(page,'展开'); await homeAction(page,'返回原布局');
    assert.equal(await page.evaluate(()=>JSON.stringify(PortalWorkbench.get('home').getState().layout)),beforeExpand);
    console.log('Home dialogue browser: late results, pin, draft/save conflict, history, narrow layout, dispose, defaults, dashboard state restoration, account isolation and deep link passed');
  } finally {await browser.close(); await new Promise(r=>server.close(r));}
})().catch(e=>{console.error(e);process.exitCode=1;});
