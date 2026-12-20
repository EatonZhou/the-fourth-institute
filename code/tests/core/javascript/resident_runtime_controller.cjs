const fs=require('fs'),vm=require('vm'),assert=require('node:assert/strict');
const repo=require('node:path').resolve(__dirname,'../../..');const src=repo+'/management_portal/static/portal_resident_runtime_controller.js';
assert(fs.existsSync(src),'four views need a shared resident_id runtime workflow owner');
const listeners={},window={addEventListener:(n,f)=>listeners[n]=f,PortalI18n:{t:s=>s},PortalUI:{toast(){}},PortalUIPrimitives:{randomUUID:()=>String(++serial)}};let serial=0;
vm.runInNewContext(fs.readFileSync(src,'utf8'),{window,console,JSON,Map,Set,Promise,Error});
const calls=[],settings={a:{model:'m',prompt_context:{history:{enabled:true}}},b:{model:'m'}},permissions={a:{edit:true,restart:true},b:{edit:true,restart:true}},watch={};let pending,hold;let runtime,restart;
const detail=id=>({resident:{resident_id:id,backend:'codex'},allows:{RestartSession:permissions[id].restart},execution_account:{account_id:'acct'},chat_workspace:{actions:permissions[id].edit?{runtime_settings:{instruction:'UpdateResidentSettings'}}:{}}});
const service={projection:async({residentId:id})=>{calls.push(['projection',id]);if(hold)await hold;return detail(id)},runtimeSettings:async id=>{calls.push(['read',id]);return {settings:settings[id],runtime_settings_access:"available",runtime_settings_resident_id:id,runtime_settings_revision:"rev-1"}},runtimeCatalog:async()=>({models:['m'],default_model:'m'}),updateRuntimeSettings:async(id,changes)=>{calls.push(['save',id,changes]);settings[id]={...settings[id],...changes};return {settings:settings[id],runtime_settings_access:"available",runtime_settings_resident_id:id,runtime_settings_revision:"rev-1"}},sessionRestartOptions:async id=>({resident_id:id,accounts:{},source:{provider:'codex'}}),observeSessionRestart:(id,fn)=>{watch[id]=fn;return()=>delete watch[id]},restartSession:async values=>{calls.push(['restart',values]);return {status:'accepted'}},cancelSessionRestart:async values=>calls.push(['cancel',values])};
const dialogs={inline:options=>({open:config=>runtime={args:[config.runtime_settings,config.onSave,{residentId:config.resident_id}],options},close:()=>options.onClose(),destroy(){}}),restart:options=>({open:(...a)=>{restart={args:a,options};runtime={args:[a[0].runtime_settings,a[0].onSave,{residentId:a[0].resident_id}],options};},close:()=>options.onClose(),destroy(){}})};
const ctrl=window.PortalResidentRuntimeController.create({service,dialogs});
async function runtimeSubmissionRegressions() {
  const cases = [
    {name: 'runtime refresh keeps restart usable', event: {resident_changes: {a: ['runtime_settings']}}},
    {name: 'snapshot refresh keeps restart usable', event: {snapshot_required: true}},
    {name: 'identity notification with unchanged route keeps restart usable', event: {resident_changes: {a: ['identity']}}},
    {name: 'refresh during validation keeps restart usable', duringRead: true},
    {name: 'runtime refresh keeps settings usable', kind: 'settings', event: {resident_changes: {a: ['runtime_settings']}}},
    {name: 'changed execution account rejects restart', change: d => {d.execution_account.account_id = 'other';}, rejected: true},
    {name: 'changed provider binding rejects restart', change: d => {d.provider_session.account_id = 'other';}, rejected: true},
    {name: 'changed Backend rejects restart', change: d => {d.resident.backend = 'claude';}, rejected: true},
    {name: 'revoked restart permission rejects restart', change: d => {d.allows.RestartSession = false;}, rejected: true},
    {name: 'revoked settings permission rejects save', kind: 'settings', change: d => {d.allows.UpdateResidentSettings = false;}, rejected: true},
    {name: 'login identity change rejects restart', identityChanged: true, rejected: true},
    {name: 'login identity change during validation rejects restart', identityDuringRead: true, rejected: true},
    {name: 'closed dialog rejects restart', close: true, rejected: true},
    {name: 'active migration rejects restart', migration: true, rejected: true},
    {name: 'validation read failure rejects restart', readFailure: true, rejected: true},
    {name: 'double submit shares one restart request', duplicate: true},
  ];
  const failures = [];
  for (const scenario of cases) {
    const events = new EventTarget();
    const testWindow = {
      addEventListener: events.addEventListener.bind(events),
      PortalI18n: {t: value => value},
      PortalUIPrimitives: {randomUUID: () => 'settings-request'},
    };
    vm.runInNewContext(fs.readFileSync(src, 'utf8'), {window: testWindow});
    const current = {
      resident: {resident_id: 'a', backend: 'codex'},
      execution_account: {account_id: 'codex_four'},
      provider_session: {provider: 'codex', account_id: 'four'},
      allows: {RestartSession: true, UpdateResidentSettings: true},
      chat_workspace: {actions: {runtime_settings: {instruction: 'UpdateResidentSettings'}}},
    };
    const emit = (type, detail) => {const event = new Event(type); event.detail = detail; events.dispatchEvent(event);};
    const submitted = [];
    let callback, observer, dialogOptions, readHook;
    const testService = {
      projection: async () => {const hook = readHook; readHook = null; await hook?.(); return structuredClone(current);},
      runtimeSettings: async id => ({settings: {model: 'm'}, runtime_settings_access: 'available', runtime_settings_resident_id: id, runtime_settings_revision: 'rev-1'}),
      runtimeCatalog: async () => ({models: ['m', 'm2']}),
      sessionRestartOptions: async () => ({source: {provider: 'codex', account_id: 'four', has_session: true}}),
      observeSessionRestart: (_id, fn) => {observer = fn; return () => {};},
      restartSession: async payload => {submitted.push(payload); return {status: 'accepted'};},
      updateRuntimeSettings: async (id, changes) => {submitted.push({resident_id: id, changes}); return {settings: changes, runtime_settings_revision: "rev-2"};},
    };
    const dialog = options => {
      dialogOptions = options;
      return {open: (config, submit) => {callback = scenario.kind === "settings" ? config.onSave : submit;}, close: () => options.onClose(), destroy() {}};
    };
    const testController = testWindow.PortalResidentRuntimeController.create({service: testService, dialogs: {inline: dialog, restart: dialog}});
    const handle = testController.bind('a');
    try {
      await (scenario.kind === 'settings' ? handle.mount({}) : handle.openRestart());
      scenario.change?.(current);
      if (scenario.event) {emit('portal:change', scenario.event); await handle.load();}
      if (scenario.identityChanged) emit('portal:identity-changed');
      if (scenario.close) dialogOptions.onClose();
      if (scenario.migration) observer({restart: {status: 'accepted'}});
      if (scenario.duringRead) readHook = () => emit('portal:change', {resident_changes: {a: ['runtime_settings']}});
      if (scenario.identityDuringRead) readHook = () => emit('portal:identity-changed');
      if (scenario.readFailure) readHook = () => {throw new Error('projection unavailable');};
      const values = scenario.kind === 'settings' ? {model: 'm2'} : {target_provider: 'codex', target_account: 'codex_three'};
      if (scenario.rejected) {
        await assert.rejects(() => callback(values));
        assert.equal(submitted.length, 0, scenario.name);
      } else {
        const first = callback(values);
        await (scenario.duplicate ? Promise.all([first, callback(values)]) : first);
        assert.equal(submitted.length, 1, scenario.name);
        assert.equal(submitted[0].resident_id, 'a');
        if (scenario.kind === 'settings') assert.equal(submitted[0].changes.model, 'm2');
        else {
          assert.equal(submitted[0].target_account, 'codex_three');
          assert.equal(Object.hasOwn(submitted[0], 'active_execution_policy'), false);
        }
      }
      console.log(`PASS ${scenario.name}`);
    } catch (error) {
      failures.push(`${scenario.name}: ${error.message}`);
    } finally {
      handle.destroy();
    }
  }
  assert.deepEqual(failures, [], 'runtime submission regressions');
}
async function migrationProgressRegressions() {
  const cases = ['accepted', 'submitting', 'confirming', 'cancelling'].flatMap(status =>
    ['before open', 'during projection', 'during options'].map(at => ({name: `${status} progress ${at}`, status, at})));
  cases.push(
    {name: 'settings entry opens active migration progress', settings: true},
    {name: 'settings entry opens progress arriving during projection', settings: true, at: 'during projection'},
    {name: 'fresh permission denies progress', denied: true},
    {name: 'closing while options load discards progress', closeAt: 'during options'},
    {name: 'destroying while projection loads discards progress', destroyAt: 'during projection'},
    {name: 'login change during options discards progress', identityAt: 'during options'},
    {name: 'login change during projection discards progress', identityAt: 'during projection'},
    {name: 'closing progress keeps migration and blocks stale cancel', closeCancel: true},
    {name: 'login change blocks stale cancel', identityCancel: true},
    {name: 'revoked permission blocks cancel', deniedCancel: true},
    {name: 'cancel retains original restart identity', cancel: true},
    {name: 'double progress click opens one dialog', duplicate: true},
  );
  const failures = [];
  for (const scenario of cases) {
    const events = new EventTarget();
    const testWindow = {addEventListener: events.addEventListener.bind(events), PortalI18n: {t: value => value}};
    vm.runInNewContext(fs.readFileSync(src, 'utf8'), {window: testWindow});
    const current = {
      resident: {resident_id: 'a', backend: 'codex'}, execution_account: {account_id: 'codex_four'},
      provider_session: {provider: 'codex', account_id: 'four'},
      allows: {RestartSession: true, UpdateResidentSettings: true},
      chat_workspace: {actions: {runtime_settings: {instruction: 'UpdateResidentSettings'}}},
    };
    const pendingRestart = {
      status: scenario.status || 'accepted', phase: 'waiting_current_execution',
      restart_id: 'restart_original', request_id: 'request_original',
      source: {provider: 'codex', account_id: 'four'}, target: {provider: 'codex', account_id: 'three'},
    };
    let observer, args, options, reads = 0, opened = 0, hook;
    const mutations = [];
    const emitIdentity = () => events.dispatchEvent(new Event('portal:identity-changed'));
    const runHook = at => {if (hook?.at === at) {const fn = hook.run; hook = null; fn();}};
    const testService = {
      projection: async () => {reads++; runHook('during projection'); return structuredClone(current);},
      runtimeSettings: async id => ({settings: {model: 'm'}, runtime_settings_access: 'available', runtime_settings_resident_id: id, runtime_settings_revision: 'rev-1'}), runtimeCatalog: async () => ({models: ['m']}),
      observeSessionRestart: (_id, fn) => {observer = fn; return () => {};},
      sessionRestartOptions: async () => {
        runHook('during options');
        return {source: {provider: 'codex', account_id: 'four', has_session: true},
          restart: ['submitting', 'confirming'].includes(scenario.status) ? null : pendingRestart};
      },
      restartSession: async payload => {mutations.push(['restart', payload]); return {status: 'accepted'};},
      cancelSessionRestart: async payload => {mutations.push(['cancel', payload]); return {status: 'cancelling'};},
      updateRuntimeSettings: async (id, changes) => {mutations.push(['settings', {id, changes}]); return {settings: changes, runtime_settings_revision: "rev-2"};},
    };
    const dialog = value => {options = value; return {
      open: (...values) => {opened++; args = values;}, close: () => value.onClose(), destroy() {},
    };};
    const testController = testWindow.PortalResidentRuntimeController.create({
      service: testService, dialogs: {inline: dialog, restart: dialog},
    });
    const handle = testController.bind('a');
    try {
      await handle.load();
      const at = scenario.at || scenario.closeAt || scenario.destroyAt || scenario.identityAt || 'before open';
      const update = () => {
        observer({restart: pendingRestart});
        if (scenario.closeAt) handle.close();
        if (scenario.destroyAt) handle.destroy();
        if (scenario.identityAt) emitIdentity();
      };
      if (at === 'before open') update();
      else hook = {at, run: update};
      if (scenario.denied) current.allows.RestartSession = false;
      const open = () => scenario.settings ? handle.mount({}) : handle.openRestart();
      if (scenario.denied) await assert.rejects(open, /无权限/);
      else {
        const first = open();
        await (scenario.duplicate ? Promise.all([first, open()]) : first);
      }
      const blocked = scenario.denied || scenario.closeAt || scenario.destroyAt || scenario.identityAt;
      assert.equal(opened, blocked ? 0 : 1, 'progress presentation must remain available while mutations are locked');
      if (!blocked) {
        assert(reads >= 2, 'opening progress must refresh permission and route');
        assert.equal(args[0].resident_id, 'a');
        assert.equal(args[0].choose_runtime_settings, true);
        await assert.rejects(() => args[1]({target_provider: 'codex', target_account: 'other'}), /变更/);
        if (scenario.closeCancel) options.onClose();
        if (scenario.identityCancel) emitIdentity();
        if (scenario.deniedCancel) current.allows.RestartSession = false;
        if (scenario.closeCancel || scenario.identityCancel || scenario.deniedCancel) {
          await assert.rejects(async () => args[3]({restart_id: 'restart_original'}));
        }
        if (scenario.cancel) {
          await args[3]({restart_id: 'restart_original'});
          assert.deepEqual(JSON.parse(JSON.stringify(mutations)), [
            ['cancel', {resident_id: 'a', restart_id: 'restart_original'}],
          ]);
        }
      }
      if (!scenario.cancel) assert.equal(mutations.length, 0, 'viewing/closing progress must not mutate migration');
      console.log(`PASS ${scenario.name}`);
    } catch (error) {failures.push(`${scenario.name}: ${error.message}`);}
    finally {handle.destroy();}
  }
  assert.deepEqual(failures, [], 'migration progress and authority regressions');
}
if (process.argv.includes('--progress')) {
  migrationProgressRegressions().catch(error => {console.error(error); process.exitCode = 1;});
} else if (process.argv.includes('--save-races')) {
(async () => {
  const a = ctrl.bind('a');
  let updates = [], fail = true;
  service.updateRuntimeSettings = async (id, changes, key) => {
    updates.push({id, changes, key});
    if (fail) throw new TypeError('lost response');
    settings[id] = {...settings[id], ...changes};
    return {settings: settings[id]};
  };
  await a.mount({});
  await assert.rejects(() => runtime.args[1]({model: 'm2'}));
  await assert.rejects(() => runtime.args[1]({model: 'm3'}), /变更/);
  assert.equal(updates.length, 1, 'unknown result cannot be replaced by a different mutation');
  fail = false;
  await runtime.args[1]({model: 'm2'});
  assert.equal(updates.length, 2);
  assert.equal(updates[0].key, updates[1].key);
  assert.equal(updates[0].id, updates[1].id);
  await a.mount({});
  service.updateRuntimeSettings = async (id, changes, key) => {
    updates.push({id, changes, key}); settings[id] = {...settings[id], ...changes};
    throw new TypeError('committed but receipt lost');
  };
  await assert.rejects(() => runtime.args[1]({model: 'm3'}));
  ctrl.invalidate('a'); await a.load();
  await a.mount({});
  service.updateRuntimeSettings = async (id, changes, key) => {
    updates.push({id, changes, key}); settings[id] = {...settings[id], ...changes};
    return {settings: settings[id]};
  };
  await runtime.args[1]({model: 'm4'});
  assert.notEqual(updates.at(-1).key, updates.at(-2).key, 'readback confirms commit and releases old identity');
  await a.mount({});
  const staleSave = runtime.args[1];
  service.projection = async () => ({...detail('a'), execution_account: {account_id: 'different'}});
  const before = updates.length;
  await assert.rejects(() => staleSave({model: 'm5'}), /变更/);
  assert.equal(updates.length, before, 'changed account must not receive stale settings');
  a.destroy();
  // Two views may share a Resident without sharing the user's mutation intent.
  {
    const w={addEventListener(){},PortalI18n:{t:s=>s},PortalUI:{toast(){}},PortalUIPrimitives:{randomUUID:()=> 'concurrent-save'}};
    vm.runInNewContext(fs.readFileSync(src,'utf8'),{window:w});
    let value={model:'m'},revision=3,release,entered;
    const gate=new Promise(resolve=>release=resolve),started=new Promise(resolve=>entered=resolve),writes=[];
    const s={projection:async()=>({resident:{backend:'codex'},execution_account:{account_id:'acct'},allows:{UpdateResidentSettings:true},chat_workspace:{actions:{runtime_settings:true}}}),
      runtimeSettings:async id=>({settings:value,runtime_settings_access:"available",runtime_settings_resident_id:id,runtime_settings_revision:revision}),runtimeCatalog:async()=>({}),
      updateRuntimeSettings:async(id,changes,key,expected)=>{writes.push({id,changes,key,revision:expected});entered();await gate;value={...value,...changes};return{settings:value,runtime_settings_revision:++revision};}};
    const c=w.PortalResidentRuntimeController.create({service:s}),left=c.bind('a'),right=c.bind('a');
    await Promise.all([left.load(),right.load()]);
    const first=left.saveSettings({model:'m2'});await started;
    const different=right.saveSettings({auto_switch_on_quota:false}).then(()=>({status:'resolved'}),error=>({status:'rejected',message:error.message}));
    const same=right.saveSettings({model:'m2'});
    // Settle competing calls before resolving the actual transport.
    await new Promise(resolve=>setImmediate(resolve));release();
    await Promise.all([first,same]);
    const outcome=await different;
    assert.equal(outcome.status,'rejected','different settings must not borrow another save success');
    assert.match(outcome.message,/正在保存其他设置/);
    assert.equal(writes.length,1,'identical in-flight changes still share one mutation');
    assert.equal(writes[0].revision,3,'the original CAS premise is preserved');
    assert.equal(value.auto_switch_on_quota,undefined,'conflicting intent was not submitted');
    await right.saveSettings({auto_switch_on_quota:false});
    assert.equal(writes.length,2,'a later explicit retry is allowed after the first save settles');
    assert.equal(writes[1].revision,4);
    assert.equal(value.auto_switch_on_quota,false);
    left.destroy();right.destroy();
  }
  console.log('unknown save identity, conflicting retry, committed readback and changed account guards passed');
})().catch(e => {console.error(e); process.exitCode=1});
} else if (!process.argv.includes("--split-target")) {
(async()=>{
let viewA,viewB;const a=ctrl.bind('a',{onState:s=>viewA=s}),b=ctrl.bind('a',{onState:s=>viewB=s});
await Promise.all([a.load(),b.load()]);assert.equal(calls.filter(c=>c[0]==='read').length,1);
await a.mount({});await runtime.args[1]({model:'m',prompt_context:{history:{enabled:false}}});assert.equal(calls.filter(c=>c[0]==='save').length,1);assert(!calls.find(c=>c[0]==='save')[2].model);assert.equal(viewB.settings.prompt_context.history.enabled,false);
await b.mount({});const old=runtime.args[1];b.destroy();await assert.rejects(()=>old({model:'m2'}));
permissions.b={edit:false,restart:true};const c=ctrl.bind('b');await c.openRestart();assert(restart);assert.equal(restart.args[0].choose_runtime_settings,true);assert(!calls.some(c=>c[0]==='read'&&c[1]==='b'));
permissions.b.restart=false;ctrl.invalidate('b');await c.load();assert.equal(c.state().canRestart,false);await assert.rejects(()=>c.openRestart());
await a.mount({});const save=runtime.args[1];watch.a({restart:{status:'accepted'}});await assert.rejects(()=>save({model:'m2'}));watch.a({restart:{status:'completed'}});
await a.load();await a.mount({});const stale=runtime.args[1];listeners['portal:identity-changed']();await assert.rejects(()=>stale({model:'m2'}));
const d=ctrl.bind('a');hold=new Promise(r=>pending=r);const opening=d.mount({});d.destroy();pending();hold=null;await opening;assert(!runtime || runtime.args[2].residentId==='a');
a.destroy();c.destroy();console.log('shared cache/delta/object settings/cross-entry/permission/restart-only/migration/stale close passed');
await runtimeSubmissionRegressions();
await migrationProgressRegressions();
await splitSettingsTargetRegressions();
})().catch(e=>{console.error(e);process.exitCode=1});

}

async function splitSettingsTargetRegressions() {
  const calls = [];
  const events = {};
  const w = {addEventListener(name, handle) {events[name] = handle;}, PortalI18n: {t: value => value},
    PortalUIPrimitives: {randomUUID: () => 'split-write'}};
  vm.runInNewContext(fs.readFileSync(process.env.RUNTIME_CONTROLLER_SOURCE || src, 'utf8'), {window: w});
  let router = 'resident_router', readOnly = false, revision = 'runtime-rev1';
  const service = {
    projection: async ({residentId}) => ({
      resident: {resident_id: residentId, backend: 'codex', family: {role: residentId === 'resident_facade' ? 'facade' : 'router'}},
      execution_account: {account_id: 'acct'},
      allows: {UpdateResidentSettings: residentId !== 'resident_facade' && !readOnly, UpdateResidentReporting: residentId === 'resident_facade'},
      chat_workspace: {actions: {runtime_settings: residentId !== 'resident_facade'}},
    }),
    runtimeSettings: async () => ({settings: {model: 'm'}, reporting_revision: 'report-only-rev',
      runtime_settings_access: 'available', runtime_settings_resident_id: router, runtime_settings_revision: revision}),
    runtimeCatalog: async ({residentId}) => {calls.push(['catalog', residentId]); return {};},
    updateRuntimeSettings: async (target, changes, key, expected) => {
      calls.push(['write', target, {...changes}, key, expected]); revision = 'runtime-rev2';
      return {settings: changes, runtime_settings_revision: revision};
    },
  };
  let save;
  const controller = w.PortalResidentRuntimeController.create({service, dialogs: {
    inline: () => ({open(config) {save = config.onSave;}, destroy() {}}),
  }});
  const facade = controller.bind('resident_facade');
  await facade.mount({});
  assert.equal(facade.state().canEdit, true);
  await save({model: 'm2'});
  assert.deepEqual(calls[0], ['catalog', 'resident_router']);
  assert.deepEqual(calls[1], ['write', 'resident_router', {model: 'm2'}, 'split-write', 'runtime-rev1']);
  const reads = calls.length;
  events['portal:change']({detail: {resident_changes: {
    resident_facade: ['runtime'], resident_router: ['runtime'], resident_other: ['runtime_settings'],
  }}});
  await facade.load();
  assert.equal(calls.length, reads, 'the facade ignores work updates and unrelated settings');
  events['portal:change']({detail: {resident_changes: {resident_router: ['runtime_settings']}}});
  await facade.load();
  assert.deepEqual(calls.slice(reads), [['catalog', 'resident_router']], 'the facade follows its Router settings');
  router = 'resident_new_router';
  await assert.rejects(() => save({model: 'm3'}), /变更/);
  assert.equal(calls.filter(([kind]) => kind === 'write').length, 1);
  await facade.load();
  readOnly = true;
  await facade.mount({});
  assert.equal(save, null, 'read-only panel offers no save callback');
  facade.destroy();
  console.log('PASS explicit Router target, independent runtime CAS, changed target and revoked Router permission');
}

if (process.argv.includes('--split-target')) {
  splitSettingsTargetRegressions().catch(error => {console.error(error); process.exitCode = 1;});
}
