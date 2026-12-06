const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const {JSDOM} = require('jsdom');
const {readHatgModule, createHatgModule} = require('./hatg_modules.cjs');
const {nativeScript} = require('../../support/native_fixture_modules.cjs');

// Execute production owners with controlled inputs. Page journeys cover their DOM;
// these cases isolate request ordering and language-dependent presentation.
// The production Family part of the HATG panel, with the replaced dependencies.
function familyBlocks(window, replaced) {
  vm.runInContext(readHatgModule('hatg_family_blocks.js'), vm.createContext({window, console}));
  return createHatgModule(window.PortalHatgFamilyBlocks, 'createFamilyBlocks', replaced);
}

// Use the feature's module entry to find the scripts that own each operation.
function pageScripts(entry, prefix) {
  const source = fs.readFileSync(fixtureStaticPath(entry), 'utf8');
  return [...source.matchAll(/^import "\.\/([a-z_]+\.js)";/gm)].map(match => match[1])
    .filter(file => file.startsWith(prefix));
}
const ARTICLE_SCRIPTS = pageScripts('article_workspace_page.mjs', 'article_workspace');
const REPO_SCRIPTS = pageScripts('repo_workspace_page.mjs', 'repo_workspace');

// `file` names one static script or a list of them; each function comes from
// the script that declares it.
function owner(file, names, dependencies, importModule) {
  const sources = [].concat(file).map(name => fs.readFileSync(fixtureStaticPath(name), 'utf8'));
  const functions = names.map(name => {
    const pattern = new RegExp(`^( +)(?:async )?function ${name}\\(`, 'm');
    const source = sources.find(text => pattern.test(text)) || '';
    const match = pattern.exec(source);
    if (!match) throw new Error(`Missing request owner ${name}`);
    const end = source.indexOf(`\n${match[1]}}\n`, match.index);
    return source.slice(match.index, end + match[1].length + 3);
  });
  const context = vm.createContext({URLSearchParams, console, ...dependencies});
  vm.runInContext(functions.join('\n'), context, {
    importModuleDynamically: specifier => importModule(specifier, context),
  });
  return context;
}

function favoritesFixture(gate) {
  const steps = [];
  let entry;
  const nav = owner('portal_nav.js', ['loadResourceFavorites'], {steps, gate}, async (specifier, context) => {
    assert.equal(specifier, '/static/portal_resource_navigation.mjs');
    if (!entry) {
      entry = new vm.SourceTextModule(fs.readFileSync(fixtureStaticPath(specifier), 'utf8'), {context});
      const dependencies = {
        './portal_resource_routes.js': "steps.push('routes');",
        './portal_resource_chips.js': "steps.push('chips');",
        './portal_resource_favorites.mjs': "steps.push('favorites'); export default {};",
      };
      await entry.link(async name => {
        if (name === './portal_resource_routes.js') await gate;
        assert.ok(Object.hasOwn(dependencies, name), name);
        return new vm.SourceTextModule(dependencies[name], {context});
      });
      await entry.evaluate();
    }
    return entry;
  });
  return {nav, steps};
}

test('Favorites startup waits for cold resource dependencies on standalone pages', async () => {
  const gate = deferred();
  const {nav, steps} = favoritesFixture(gate.promise);
  const loading = nav.loadResourceFavorites();
  await new Promise(setImmediate);
  assert.deepEqual(steps, []);
  gate.resolve();
  await loading;
  assert.deepEqual(steps, ['routes', 'chips', 'favorites']);
  await nav.loadResourceFavorites();
  assert.equal(steps.length, 3, 'already initialized owners are reused');
});

test('Favorites startup stops before loading consumers when a dependency fails', async () => {
  const gate = deferred();
  const {nav, steps} = favoritesFixture(gate.promise);
  const failure = new Error('resource routes unavailable');
  const loading = nav.loadResourceFavorites();
  gate.reject(failure);
  await assert.rejects(loading, error => error === failure);
  assert.deepEqual(steps, []);
});

test('Workbench navigation follows the readable catalog, including built-in feature links', async () => {
  const ITEMS = [{id: 'resource', href: '/resource/knowledge'},
    {id: 'development', href: '/development', builtin: true}, {id: 'wall', href: '/wall'}];
  let workbenches = [];
  const nav = owner('portal_nav.js', ['hydrateWorkbenches', 'orderedItems', 'normalizedItemOrder'], {
    ITEMS, currentItemOrder: ['wall', 'development', 'resource'], secondaryNavs: new Map(),
    document: {querySelectorAll: () => []}, render: () => {},
    window: {PortalI18n: {t: value => value}, PortalInstructionClient: {execute: async name => {
      assert.equal(name, 'ListWorkbenchEntries');
      return {workbenches,
      builtins: {development: {path: '/development'}, wall: {path: '/wall'}}};}}},
  });
  await nav.hydrateWorkbenches();
  assert.deepEqual(Array.from(nav.orderedItems(), item => item.id), ['resource']);
  workbenches = [{workbench_id: 'workbench_111111111111', builtin: 'wall', published_revision: 1}];
  await nav.hydrateWorkbenches();
  assert.deepEqual(Array.from(nav.orderedItems(), item => item.id), ['wall', 'resource']);
  workbenches = [];
  await nav.hydrateWorkbenches();
  assert.deepEqual(Array.from(nav.orderedItems(), item => item.id), ['resource']);
});
const noop = () => {};
function deferred() {
  let resolve, reject;
  const promise = new Promise((yes, no) => { resolve = yes; reject = no; });
  return { promise, resolve, reject };
}
const i18n = {t: value => value, text: (parts, ...values) => parts.reduce((text, part, i) => text + part + (values[i] ?? ''), '')};

async function familySettingsFixture({runtime = true, restart = true} = {}) {
  const member = 'resident_member', facade = 'resident_facade';
  const calls = [], settingsDialogs = [], sessionDialogs = [], notices = [], listeners = {};
  // The status view renders through a template and replaceChildren, so it gets a real
  // document; the fixture keeps the view's root and its click handler.
  const {document} = new JSDOM('<main></main>').window;
  let root;
  const fixtureDocument = {
    body: document.body,
    addEventListener: document.addEventListener.bind(document),
    removeEventListener: document.removeEventListener.bind(document),
    get activeElement() { return document.activeElement; },
    createElement: tag => {
      const element = document.createElement(tag);
      if (tag === 'section') {
        root = element;
        const add = element.addEventListener.bind(element);
        element.addEventListener = (name, handler, ...rest) => { listeners[name] = handler; add(name, handler, ...rest); };
      }
      return element;
    },
  };
  const snapshot = {state: {work_state: 'idle', intake_state: 'open'},
    runtime_settings: {model: 'model_one', reasoning_effort: 'high', service_tier: ''}, messages: []};
  const detail = {resident: {backend: 'codex'}, allows: {RestartSession: restart, UpdateResidentSettings: runtime},
    runtime_settings: {...snapshot.runtime_settings}, execution_account: {account_id: 'member_account'},
    chat_workspace: {actions: runtime ? {runtime_settings: {
      instruction: 'UpdateResidentSettings', arguments: {resident_id: member},
    }} : {}}};
  const catalog = {models: ['model_one'], service_tiers_by_model: {model_one: ['priority']},
    runtime_capabilities: {settings: ['reasoning_effort', 'service_tier']}};
  const window = {PortalI18n: {...i18n, html: i18n.text, markup: value => value},
    setInterval: () => 1, clearInterval: noop, addEventListener: noop,
    PortalUIPrimitives: {randomUUID: () => "fixture"},
    PortalUI: {toast: (...args) => notices.push(args)},
    // Quota changes arrive through the refresh coordinator; this case sends none.
    PortalRefreshCoordinator: {watchContent: () => noop},
    PortalAPI: {get: async url => {calls.push(['get', url]); return url.includes('agent-runtime-catalog') ? catalog : {accounts: []};}},
    // The status panel reads the caller's Family M/S chat preferences for the facade first.
    PortalInstructionClient: {execute: async (name, args) => {
      assert.deepEqual(JSON.parse(JSON.stringify([name, args])), ['GetFamilyChatPreferences', {resident_id: facade}]);
      return {muted_member_ids: [], solo_member_id: ''};
    }},
    PortalResidentProtocol: {executionGateView: () => ({state: '', text: '', label: ''}), stateView: () => ({status: 'idle', display_work_state: 'idle'}),
      acquire: () => ({destroy: noop, load: async () => snapshot})},
    PortalResidentService: {
      projection: async ({residentId}) => residentId === facade
        ? {family_facade: {title: 'Team', nodes: [{resident_id: member, title: 'Worker'}]}} : detail,
      observeSessionRestart: () => noop,
      sessionRestartOptions: async id => {calls.push(['restartOptions', id]); return {accounts: {}};},
      restartSession: async values => {calls.push(['restart', values]); return {status: 'accepted'};},
    },
  };
  Object.assign(window.PortalResidentService, {
    runtimeSettings: async id => {calls.push(['GetResidentSettings', {resident_id: id}]); return {settings: snapshot.runtime_settings, runtime_settings_access: runtime ? 'available' : 'forbidden', runtime_settings_resident_id: id, runtime_settings_revision: 'runtime-fixture'};},
    runtimeCatalog: async ({residentId}) => {calls.push(['get', `/api/agent-workbench/agent-runtime-catalog?resident_id=${residentId}`]); return catalog;},
    updateRuntimeSettings: async (id, changes) => {
      calls.push(['UpdateResidentSettings', {resident_id: id, changes}]);
      snapshot.runtime_settings = {...snapshot.runtime_settings, ...changes};
      detail.runtime_settings = snapshot.runtime_settings;
      return {settings: snapshot.runtime_settings, runtime_settings_access: runtime ? 'available' : 'forbidden', runtime_settings_resident_id: id, runtime_settings_revision: 'runtime-fixture'};
    },
  });
  // Exercise the production workflow owner, with only transports and dialog rendering isolated.
  vm.runInNewContext(fs.readFileSync(path.resolve(__dirname,
    '../../../management_portal/static/portal_resident_runtime_controller.js'), 'utf8'), {window});
  window.PortalResidentRuntimeController = window.PortalResidentRuntimeController.create({
    service: window.PortalResidentService,
    dialogs: {
      settings: options => ({open: (...args) => settingsDialogs.push(args), close: options.onClose, destroy: noop}),
      restart: options => ({open: (...args) => sessionDialogs.push(args), close: options.onClose, destroy: noop}),
    },
  });
  vm.runInNewContext(nativeScript(path.resolve(__dirname,
    '../../../management_portal/static/chat_workspace_family_status.mjs'), 'PortalChatWorkspaceFamilyStatus'), {
    window, Node: document.defaultView.Node, URLSearchParams, queueMicrotask, requestAnimationFrame: queueMicrotask, document: fixtureDocument, CSS: {escape: value => value},
  });
  const familyStatus = window.PortalChatWorkspaceFamilyStatus.createFamilyStatus({
    escapeHtml: value => String(value ?? ''), footerTime: () => '', sessionRestartActive: () => false,
  });
  // An inline view counts as open while it is in the document.
  const view = familyStatus.createFamilyStatusView(facade, null, null, null, document.body);
  view.open();
  await new Promise(resolve => setImmediate(resolve));
  return {root, view, calls, settingsDialogs, sessionDialogs, notices,
    click: async (entry = 'settings') => { listeners.click({target: {closest: selector =>
      selector === `[data-family-status-${entry}]` ? {dataset: entry === 'settings'
        ? {familyStatusSettings: member} : {familyStatusRuntime: member}} : null}}); await new Promise(resolve => setImmediate(resolve)); }};
}

test('Family Backend/account entry edits the member live without requesting a restart', async () => {
  const fixture = await familySettingsFixture();
  await fixture.click();
  assert.deepEqual(fixture.notices, []);
  assert.equal(fixture.settingsDialogs.length, 0, 'members with Session permission use the unified card');
  assert.equal(fixture.sessionDialogs.length, 1, 'the member card actually opened');
  const [config] = fixture.sessionDialogs[0];
  const {runtime_settings: initial, onSave: save} = config;
  assert.equal(config.resident_id, 'resident_member');
  assert.equal(typeof save, 'function', 'the same card exposes live settings');
  assert.equal(initial.reasoning_effort, 'high');
  assert.match(fixture.calls.find(call => call[0] === 'get' && call[1].includes('agent-runtime-catalog'))[1], /resident_id=resident_member/);
  await save({...initial, reasoning_effort: 'low', service_tier: 'priority'});
  const update = fixture.calls.find(call => call[0] === 'UpdateResidentSettings');
  assert.deepEqual(JSON.parse(JSON.stringify(update[1])), {
    resident_id: 'resident_member', changes: {reasoning_effort: 'low', service_tier: 'priority'},
  });
  assert.equal(fixture.calls.some(call => call[0] === 'restart'), false, 'reading Session options never submits a restart');
  assert.equal(fixture.sessionDialogs.length, 1, 'saving stays in the same card');
  assert.match(fixture.root.innerHTML, /low · Fast 开/);
  await fixture.click('settings');
  const [reopened] = fixture.sessionDialogs[1];
  assert.equal(reopened.runtime_settings.service_tier, 'priority');
  const before = fixture.calls.length;
  await reopened.onSave(reopened.runtime_settings);
  assert.equal(fixture.calls.length, before, 'unchanged settings do not write');
  fixture.view.destroy();
});

test('Family live settings remain available without restart permission', async () => {
  const live = await familySettingsFixture({restart: false});
  await live.click();
  assert.deepEqual(live.notices, []);
  assert.equal(live.settingsDialogs.length, 1);
  assert.equal(live.sessionDialogs.length, 0);
  const [initial, save, options] = live.settingsDialogs[0];
  assert.equal(options.residentId, 'resident_member');
  assert.match(options.hint, /不会重启/);
  await save({...initial, reasoning_effort: 'low'});
  assert.deepEqual(JSON.parse(JSON.stringify(live.calls.find(call => call[0] === 'UpdateResidentSettings')[1])), {
    resident_id: 'resident_member', changes: {reasoning_effort: 'low'},
  });
  assert.equal(live.calls.some(call => call[0].startsWith('restart')), false, 'live settings do not request Session options or a restart');
  live.view.destroy();
});

test('Family read-only providers can migrate only after an explicit Session submission', async () => {
  const migration = await familySettingsFixture({runtime: false});
  await migration.click();
  assert.deepEqual(migration.notices, []);
  assert.equal(migration.settingsDialogs.length, 0);
  assert.equal(migration.sessionDialogs.length, 1);
  const [config, submit] = migration.sessionDialogs[0];
  assert.equal(config.resident_id, 'resident_member');
  assert.equal(config.onSave, null, 'read-only providers cannot live-save settings');
  assert.equal(migration.calls.some(call => ['restart', 'UpdateResidentSettings'].includes(call[0])), false);
  const selected = {target_provider: 'claude', target_account: 'target_account', context_strategy: 'visible'};
  assert.equal((await submit(selected)).status, 'accepted');
  const restarts = migration.calls.filter(call => call[0] === 'restart');
  assert.equal(restarts.length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(restarts[0][1])), {...selected, resident_id: 'resident_member'});
  assert.equal(migration.calls.some(call => call[0] === 'UpdateResidentSettings'), false);
  migration.view.destroy();
});

test('Family canvas actions load the Menu owner before confirming and cancellation never mutates', async () => {
  let confirmed = false;
  const prompts = [], mutations = [], loads = [];
  const window = {PortalI18n: i18n, PortalUI: {confirm: async options => { prompts.push(options); return confirmed; }},
    PortalInstructionClient: {execute: async (...args) => { mutations.push(args); return {done: true}; }}};
  const menu = owner('portal_resident_menu.mjs', ['removeFamily'], {window});
  const nav = owner('portal_nav.js', ['removeFamily'], {window}, async (specifier, context) => {
    loads.push(specifier);
    const module = new vm.SyntheticModule(['default'], function () { this.setExport('default', menu); }, {context});
    await module.link(() => {});
    await module.evaluate();
    return module;
  });
  const options = {family: {id: 'fbi_one', title: 'One'}, lineageId: 'lineage_one', action: 'unfamilize'};
  window.PortalNav = {removeFamily: nav.removeFamily};
  const graph = familyBlocks(window, {
    state: {lineage: {lineage_id: 'lineage_one'}},
    functionBlockInstanceById: () => options.family,
    applyProgramMutation: request => request(), executeHatgInstruction: window.PortalInstructionClient.execute,
    programFeature: {clearSelection: noop},
  });
  assert.equal(await graph.removeFamilyInstance('fbi_one'), undefined);
  assert.equal(prompts[0].title, 'Unfamilize（保留成员）？');
  assert.match(prompts[0].message, /保留成员、子 Family、业务工作流/);
  assert.equal(mutations.length, 0);
  confirmed = true;
  await graph.removeFamilyInstance('fbi_one');
  assert.equal(mutations[0][0], 'Unfamilize');
  assert.deepEqual(JSON.parse(JSON.stringify(mutations[0][1])), {lineage_id: 'lineage_one', family_id: 'fbi_one'});
  await nav.removeFamily({...options, action: 'delete'});
  assert.equal(prompts[2].title, '删除整个 Family？');
  assert.match(prompts[2].message, /所属目录及其嵌套对象按资源归属永久删除/);
  assert.match(prompts[2].message, /共享目录中的其他文件保留/);
  assert.match(prompts[2].message, /对话和运行轨迹保留/);
  assert.match(prompts[2].message, /绑定同步解除/);
  assert.doesNotMatch(prompts[2].message, /仍被引用的 Workspace 保留/);
  assert.equal(mutations[1][0], 'DeleteFamily');
  assert.equal(loads[0], '/static/portal_resident_menu.mjs');
});

function unfamilizeViewportFixture() {
  const frames = [], calls = [];
  const controller = {
    refresh: options => calls.push(['measure', options.measureNodes]),
    ensureNodeVisible: id => calls.push(['reveal', id]),
  };
  const state = {lineage: {lineage_id: 'lineage_one'}, graphController: controller,
    graphViewMode: 'context', selectedNodeId: 'removed_facade'};
  const receipt = {member_resident_ids: ['hidden_worker', 'retained_inner_facade']};
  const window = {requestAnimationFrame: callback => frames.push(callback),
    PortalNav: {removeFamily: async options => options.execute('Unfamilize', {})}};
  const blocks = familyBlocks(window, {
    state, nodeResidentId: node => node.resident_id || node.id,
    graphVisibleModel: () => ({nodes: [{id: 'unrelated'}, {id: 'inner_card', resident_id: 'retained_inner_facade'}]}),
    functionBlockInstanceById: () => ({id: 'outer'}),
    programFeature: {clearSelection: noop}, applyProgramMutation: request => request(),
    executeHatgInstruction: async () => receipt,
  });
  vm.runInContext(readHatgModule('hatg_resident_dialogs.js'), vm.createContext({window, console}));
  const menu = createHatgModule(window.PortalHatgResidentDialogs, 'createResidentDialogs', {
    state, revealUnfamilizedMember: blocks.revealUnfamilizedMember,
    societyService: {loadLineage: async () => {calls.push(['load']); return state.lineage;}},
    commitLineage: () => calls.push(['render']),
  });
  const graph = {removeFamilyInstance: blocks.removeFamilyInstance,
    revealUnfamilizedMember: blocks.revealUnfamilizedMember, residentMenuHandlers: menu.residentMenuHandlers,
    handleFamilyUnfamilized: menu.handleFamilyUnfamilized};
  return {graph, state, frames, calls, receipt};
}

for (const entry of ['canvas', 'menu']) {
  test(`Family ${entry} ungroup reveals a retained nested facade after rendering without changing Chat`, async () => {
    const f = unfamilizeViewportFixture();
    if (entry === 'canvas') await f.graph.removeFamilyInstance('outer');
    else await f.graph.handleFamilyUnfamilized({type: 'unfamilize', lineageId: 'lineage_one',
      residentId: 'removed_facade', result: f.receipt});
    assert.equal(f.calls.some(call => call[0] === 'reveal'), false);
    assert.equal(f.frames.length, 1);
    f.frames.shift()();
    assert.deepEqual(f.calls.slice(-2), [['measure', true], ['reveal', 'inner_card']]);
    assert.equal(f.state.selectedNodeId, 'removed_facade');
    assert.deepEqual(f.receipt.member_resident_ids, ['hidden_worker', 'retained_inner_facade']);
  });
}

test('Family viewport completion cannot move a newer Lineage, controller or workspace view', () => {
  for (const change of [
    state => {state.lineage = {lineage_id: 'lineage_other'};},
    state => {state.graphController = {};},
    state => {state.graphViewMode = 'workspace';},
  ]) {
    const f = unfamilizeViewportFixture();
    f.graph.revealUnfamilizedMember('lineage_one', f.receipt);
    change(f.state);
    f.frames.shift()();
    assert.deepEqual(f.calls, []);
  }
});

test('Unfamilize from Chat Menu reaches the owning HATG panel exactly once', async () => {
  const f = unfamilizeViewportFixture(), listeners = new Map();
  const window = {};
  vm.runInContext(readHatgModule('hatg_panel_bindings.js'), vm.createContext({window}));
  const dependencies = Object.fromEntries(window.PortalHatgPanelBindings.dependencies.map(name => [name, noop]));
  const element = {addEventListener: noop, querySelectorAll: () => []};
  const bindings = owner('hatg_panel_bindings.js', ['bindActions'], {
    ...dependencies, window, state: f.state,
    handleFamilyUnfamilized: f.graph.handleFamilyUnfamilized,
    bindToolbox: noop, $id: () => element, $queryAll: () => [],
    panelHost: {pageStateController: {listen: (_scope, _target, name, handler) => listeners.set(name, handler)}},
    ResizeObserver: class {observe() {}},
    PortalHatgToolbar: {observeNavigationHeight: noop},
  });
  bindings.bindActions();
  assert.ok(listeners.has('portal:resident-menu-changed'), 'Chat-originated Family changes must reach the canvas');
  const detail = {type:'unfamilize', residentId:'removed_facade', lineageId:'lineage_one', result:f.receipt};
  await listeners.get('portal:resident-menu-changed')({detail});
  // A canvas-opened Menu also invokes its local callback after the global event.
  await f.graph.residentMenuHandlers().onChanged(detail);
  assert.deepEqual(f.calls, [['load'], ['render']]);
  assert.equal(f.frames.length, 1);
  f.frames.shift()();
  assert.deepEqual(f.calls.slice(-2), [['measure', true], ['reveal', 'inner_card']]);
  assert.equal(f.state.selectedNodeId, 'removed_facade');
});

test('Family deletion or non-visible retained members never invent a viewport target', async () => {
  const f = unfamilizeViewportFixture();
  await f.graph.residentMenuHandlers().onChanged({type: 'delete-family', lineageId: 'lineage_one',
    residentId: 'removed_facade', result: f.receipt});
  assert.equal(f.frames.length, 0);
  f.graph.revealUnfamilizedMember('lineage_one', {member_resident_ids: []});
  assert.equal(f.frames.length, 0);
  f.graph.revealUnfamilizedMember('lineage_one', {member_resident_ids: ['hidden_worker']});
  f.frames.shift()();
  assert.equal(f.calls.some(call => call[0] === 'reveal'), false);
});

test('Family action load failures show one error without opening a confirmation', async () => {
  const notices = [], failure = new Error('asset unavailable');
  const window = {PortalI18n: i18n, PortalUI: {toast: (...args) => notices.push(args)}};
  const nav = owner('portal_nav.js', ['removeFamily'], {window}, async () => {throw failure;});
  await assert.rejects(nav.removeFamily({}), error => error === failure);
  assert.deepEqual(notices, [['无法加载 Family 操作：asset unavailable', 'error']]);
});

test('Article preflight displays its blocker in the PDF pane and recovers when dependencies arrive', async () => {
  const elements = new Map();
  const $ = id => {
    if (!elements.has(id)) elements.set(id, {dataset: {}, innerHTML: '', textContent: ''});
    return elements.get(id);
  };
  const state = {selectedId: 'A', compilingArticles: new Set(), outputView: 'pdf', openFile: 'main.tex',
    build: {status: 'idle'}, buildPreflight: {status: 'blocked', issues: [
      {severity: 'error', message: 'Missing makecell.sty <file>'},
    ]}};
  const window = {PortalI18n: {...i18n, html: i18n.text}};
  const esc = value => String(value).replaceAll('&', '&amp;').replaceAll('<', '&lt;').replaceAll('>', '&gt;');
  const pdf = owner(ARTICLE_SCRIPTS, ['renderPdf'], {state, window, $, esc, pdfUrl: () => '',
    cancelPdf: noop, updateArticlePdfZoomControls: noop,
    getContext: () => ({view: state.outputView, preflight: state.buildPreflight})});
  const build = owner(ARTICLE_SCRIPTS, ['renderBuildPreflight', 'renderBuildSummary', 'buildCounts'], {
    renderDependencyInstallation: noop,
    state, window, $, esc, renderPdf: pdf.renderPdf, showPdfError: error => {throw error;},
    formatDate: () => '', updateArticlePdfZoomControls: noop, renderLog: noop, updateAllEditorMarkers: noop,
  });
  build.renderBuildPreflight();
  assert.equal($('articleCompile').disabled, true);
  assert.equal($('articleBuildSummary').textContent, '构建条件不完整');
  assert.match($('articlePdfView').innerHTML, /Missing makecell.sty &lt;file&gt;/);
  assert.doesNotMatch($('articlePdfView').innerHTML, /尚无 PDF/);
  state.buildPreflight = {status: 'ready', issues: []};
  build.renderBuildPreflight();
  assert.equal($('articleCompile').disabled, false);
  assert.equal($('articleCompile').title, '');
  assert.equal($('articleBuildSummary').textContent, '尚未编译');
  assert.match($('articlePdfView').innerHTML, /尚无 PDF/);
  assert.doesNotMatch($('articlePdfView').innerHTML, /makecell/);
});

test('Article compile results and controls belong to the initiating Article', async () => {
  const state = {selectedId: 'A', compilingArticles: new Set(), build: {}, queuedCompile: null};
  const pending = new Map(), options = [], views = [];
  const button = {disabled: false, dataset: {}, textContent: 'Compile'};
  const context = owner(ARTICLE_SCRIPTS, ['compileArticle'], {
    state, window: {PortalI18n: i18n, clearTimeout: noop}, $: () => button,
    setPdfCompiling: noop, setCompileMenu: noop, hasDirtyDocuments: () => false, renderBuildSummary: noop,
    renderCompileMenu: noop, renderDependencyInstallation: noop, compileSettingValue: () => 'normal', showToast: noop,
    setOutputView: view => views.push(view), loadArticles: async () => {},
    loadBuild: async () => {}, scheduleAutoCompile: noop,
    writeInstruction: (name, args, opts) => { assert.equal(name, "CompileArticle"); const gate = deferred(); pending.set(args.article_id, gate); options.push(opts); return gate.promise; },
  });
  const first = context.compileArticle();
  state.selectedId = 'B'; state.build = {id: 'B'};
  const second = context.compileArticle();
  assert.equal(pending.size, 2);
  assert.equal(options.every(option => option.timeoutMs > 120000), true);
  pending.get('A').resolve({build: {id: 'A', pdf_url: '/A.pdf'}});
  await first;
  assert.equal(state.build.id, 'B');
  assert.equal(state.compilingArticles.has('B'), true);
  assert.equal(button.disabled, true);
  assert.deepEqual(views, []);
  pending.get('B').resolve({build: {id: 'B', pdf_url: '/B.pdf'}});
  await second;
  assert.equal(state.build.pdf_url, '/B.pdf');
  assert.equal(state.compilingArticles.size, 0);
  assert.equal(button.disabled, false);
});

test('Article dependency button installs once, recompiles on success and ignores switched Articles', async () => {
  const {document} = new JSDOM('<button id="articleInstallDependencies" hidden></button><div id="articleDependencyStatus" hidden></div>').window;
  const $ = id => document.getElementById(id);
  const state = {selectedId: 'A', compilingArticles: new Set(), buildPreflight: {
    status: 'blocked', installation: {available: true, missing_files: ['IEEEtran.cls']}}};
  const requests = [], notices = [], compiled = [];
  const context = owner(ARTICLE_SCRIPTS, ['renderDependencyInstallation', 'installMissingDependencies'], {
    state, $, window: {PortalI18n: i18n}, renderBuildPreflight: noop,
    compileArticle: async () => compiled.push(state.selectedId), showToast: text => notices.push(text),
    writeInstruction: (name, args, options) => {const gate = deferred(); requests.push({name, args, options, ...gate}); return gate.promise;},
  });
  context.renderDependencyInstallation();
  assert.equal($('articleInstallDependencies').hidden, false);
  assert.equal($('articleDependencyStatus').textContent, 'IEEEtran.cls');
  const first = context.installMissingDependencies();
  await context.installMissingDependencies();
  assert.equal(requests.length, 1);
  assert.equal($('articleInstallDependencies').disabled, true);
  assert.equal(requests[0].name, 'InstallArticleDependencies');
  assert.deepEqual({...requests[0].args}, {article_id: 'A'});
  assert.equal(requests[0].options.timeoutMs, 330000);
  requests[0].resolve({installation: {installed_packages: ['ieeetran'], preflight: {status: 'ready', installation: {missing_files: []}}}});
  await first;
  assert.deepEqual(compiled, ['A']);
  assert.equal($('articleInstallDependencies').hidden, true);
  state.buildPreflight = {status: 'blocked', installation: {available: true, missing_files: ['new.sty']}};
  const failed = context.installMissingDependencies();
  requests[1].reject(Object.assign(new Error('network failed'), {details: {log: 'repository unavailable'}}));
  await failed;
  assert.equal($('articleInstallDependencies').disabled, false);
  assert.equal($('articleDependencyStatus').textContent, 'network failed\nrepository unavailable');
  assert.deepEqual(compiled, ['A']);
  const stale = context.installMissingDependencies();
  state.selectedId = 'B';
  state.buildPreflight = {status: 'blocked', installation: {available: false, missing_files: ['other.cls']}};
  context.renderDependencyInstallation();
  requests[2].resolve({installation: {preflight: {status: 'ready'}}});
  await stale;
  assert.equal($('articleDependencyStatus').textContent.includes('other.cls'), true);
  assert.equal($('articleInstallDependencies').disabled, true);
  assert.equal(state.buildPreflight.status, 'blocked');
  assert.deepEqual(compiled, ['A']);
});

function articleSaveFixture() {
  const f = require("../../support/article_autosave_fixture.cjs").articleAutosaveFixture();
  const {window, state, requests, notices, $} = f;
  const documentState = f.doc, views = [];
  f.edit('new');
  state.compilingArticles = new Set(); state.queuedCompile = null;
  const context = owner(ARTICLE_SCRIPTS,
    ['compileArticle', 'scheduleAutoCompile', 'stopCompilation', 'updateCompilePreference', 'updateSettings'], {
    state, window, $, activeDocument: () => documentState,
    updateDirtyState: () => f.syntax.updateDirtyState(),
    setPdfCompiling: noop, setCompileMenu: noop, hasDirtyDocuments: () => false,
    renderBuildSummary: noop, renderCompileMenu: noop, renderSettings: noop, renderDependencyInstallation: noop,
    compileSettingValue: key => state.settings[key], showToast: noop,
    setOutputView: view => views.push(view), loadArticles: async () => {}, loadBuild: async () => {},
    scheduleTexlabSync: noop, loadSemanticIndex: async () => {}, scheduleArticleGitRefresh: noop,
    detailResourceGuest: {changed: value => notices.push(value)},
    writeInstruction: (name, args, options) => {const gate = deferred(); requests.push({name, args, options, ...gate}); return gate.promise;},
  });
  context.saveOpenFile = async options => {
    const previousBuilds = f.builds.length;
    const saved = await f.documents.saveOpenFile(options);
    if (f.builds.length > previousBuilds) void context.compileArticle(f.builds.at(-1));
    return saved;
  };
  return {context, state, documentState, requests, notices, views, edit: f.edit, documents: f.documents};
}

test('Article explicit save waits for persistence then builds even with compile-on-edit off', async () => {
  const f = articleSaveFixture();
  const saved = f.context.saveOpenFile();
  assert.deepEqual(f.requests.map(r => r.url), ['/api/articles/A/file']);
  assert.deepEqual(JSON.parse(f.requests[0].options.body), {path: 'main.tex', content: 'new', expected_revision: 'r1'});
  f.requests[0].resolve({path: 'main.tex', revision: 'saved'});
  assert.equal(await saved, true);
  assert.equal(f.requests[1].name, 'CompileArticle');
  f.requests[1].resolve({build: {pdf_url: '/new.pdf'}});
  await new Promise(setImmediate);
  assert.equal(f.state.build.pdf_url, '/new.pdf');
  assert.deepEqual(f.views, ['pdf']);
  // Ctrl+S on already saved source still refreshes the PDF; read-only previews do not.
  assert.equal(await f.context.saveOpenFile(), true);
  assert.equal(f.requests[2].name, 'CompileArticle');
  f.requests[2].resolve({build: {pdf_url: '/new.pdf'}});
  await new Promise(setImmediate);
  f.documentState.editable = false;
  assert.equal(await f.context.saveOpenFile(), false);
  assert.equal(f.requests.length, 3);
});

test('Article failed save keeps the draft and never starts compilation', async () => {
  const f = articleSaveFixture();
  const saved = f.context.saveOpenFile();
  f.requests[0].reject(new Error('write denied'));
  assert.equal(await saved, false);
  assert.equal(f.requests.length, 1);
  assert.equal(f.documentState.source, 'new');
  assert.equal(f.documentState.source !== f.documentState.savedSource, true);
});

test('Article save response cannot overwrite or compile another selected Article', async () => {
  const f = articleSaveFixture();
  const saved = f.context.saveOpenFile();
  f.state.selectedId = 'B'; f.state.source = 'B draft'; f.state.savedSource = 'B saved';
  f.requests[0].resolve({path: 'main.tex', revision: 'saved'});
  assert.equal(await saved, true);
  assert.equal(f.requests.length, 1);
  assert.equal(f.state.source, 'B draft');
  assert.equal(f.state.savedSource, 'B saved');
  assert.equal(f.notices[0].resourceId, 'A');
});

test('Article repeated saves coalesce into one follow-up build and survive disabling compile-on-edit', async () => {
  const f = articleSaveFixture();
  const building = f.context.compileArticle();
  for (const content of ['second', 'third']) {
    f.edit(content);
    const saved = f.context.saveOpenFile();
    f.requests.at(-1).resolve({path: 'main.tex', revision: 'saved-'+content});
    await saved;
  }
  assert.equal(f.requests.filter(r => r.name === 'CompileArticle').length, 1);
  assert.equal(f.state.queuedCompile.trigger, 'save');
  f.state.settings.auto_compile = true;
  const toggled = f.context.updateCompilePreference({dataset: {compileSetting: 'auto_compile', compileValue: 'false'}});
  f.requests.at(-1).resolve({settings: {auto_compile: false}});
  await toggled;
  assert.equal(f.state.queuedCompile.trigger, 'save');
  f.requests[0].resolve({build: {pdf_url: '/first.pdf'}});
  await building;
  const builds = f.requests.filter(r => r.name === 'CompileArticle');
  assert.equal(builds.length, 2);
  assert.equal(f.documentState.source, 'third');
  builds[1].resolve({build: {pdf_url: '/latest.pdf'}});
  await new Promise(setImmediate);
  assert.equal(f.state.build.pdf_url, '/latest.pdf');
  assert.equal(f.state.queuedCompile, null);
});

test('Article stopped compilation clears the saved follow-up request', async () => {
  const f = articleSaveFixture();
  const building = f.context.compileArticle();
  await f.context.compileArticle({trigger: 'save'});
  const stopping = f.context.stopCompilation();
  f.requests[1].resolve({build: {stop_requested: true}});
  await stopping;
  f.requests[0].reject(new Error('stopped'));
  await building;
  assert.equal(f.requests.filter(r => r.name === 'CompileArticle').length, 1);
  assert.equal(f.state.queuedCompile, null);
});

test('Article compile saves remaining dirty documents once and aborts on their save failure', async () => {
  const f = articleSaveFixture();
  const saving = deferred();
  let saves = 0;
  f.context.hasDirtyDocuments = () => true;
  f.context.saveAllDirtyDocuments = () => {saves++; return saving.promise;};
  const building = f.context.compileArticle({trigger: 'save'});
  await f.context.compileArticle({trigger: 'save'});
  assert.equal(saves, 1);
  assert.equal(f.requests.length, 0);
  saving.resolve(false);
  await building;
  assert.equal(f.requests.length, 0);
  assert.equal(f.state.queuedCompile, null);
  assert.equal(f.state.compilingArticles.size, 0);
});

test('Article compile-on-edit timer cannot build a subsequently selected Article', async () => {
  const f = articleSaveFixture();
  let fire;
  f.state.settings.auto_compile = true;
  f.context.window.setTimeout = callback => {fire = callback; return 1;};
  f.context.scheduleAutoCompile();
  f.state.selectedId = 'B';
  fire();
  assert.equal(f.requests.length, 0);
});

test('Article save-all stops at an Article switch without saving its other files into the new project', async () => {
  const f = articleSaveFixture();
  const documents = new Map([['main.tex', f.documentState], ['refs.bib', f.documentState]]);
  f.state.openTabs = ['main.tex', 'refs.bib']; f.state.documents = documents;
  const saving = f.documents.saveAllDirtyDocuments();
  f.state.selectedId = 'B'; f.state.savedSource = 'B saved';
  f.requests[0].resolve({path: 'main.tex', content: 'new', expected_revision: 'r1'});
  assert.equal(await saving, false);
  assert.equal(f.requests.length, 1);
  assert.equal(f.state.savedSource, 'B saved');
});

function articleUnregisterFixture({confirm = true} = {}) {
  const state = {selectedId: 'A', sideView: 'git', gitHistory: [], gitStatus: null};
  const removal = deferred(), reads = [], writes = [], selections = [], catalogLoads = [];
  const timers = new Map();
  let nextTimer = 0;
  const context = owner(ARTICLE_SCRIPTS, ['unregisterCurrentArticle'], {
    state, AbortController, ARTICLE_GIT_REFRESH_MS: 5000, busyArticles: new Map(), historyLimit: 40, historyHasMore: false,
    PortalUIPrimitives: {randomUUID: () => 'fixture'},
    document: {hidden: false, addEventListener: noop, removeEventListener: noop},
    setTimeout: callback => {const id = ++nextTimer; timers.set(id, callback); return id;},
    clearTimeout: id => timers.delete(id),
    window: {addEventListener: noop, removeEventListener: noop, PortalI18n: i18n,
      PortalUI: {confirm: async () => confirm}, PortalUIPrimitives: {randomUUID: () => 'fixture'},
      PortalInstructionClient: {execute: (instruction, args) => {writes.push({instruction, args}); return removal.promise;}}},
    selectedArticle: () => ({id: state.selectedId}), renderArticleGit: noop, showToast: noop,
    detailResourceGuest: {deleted: noop}, persistArticleSelection: id => selections.push(id), updateUrl: noop,
    loadArticles: async options => catalogLoads.push(options),
    request: (url, {signal}) => {
      const gate = deferred(), read = {url, signal, gate};
      reads.push(read);
      signal.addEventListener('abort', () => gate.reject(Object.assign(new Error('aborted'), {name: 'AbortError'})), {once: true});
      return gate.promise;
    },
  });
  const staticRoot = path.resolve(__dirname, '../../../management_portal/static');
  vm.runInContext(fs.readFileSync(path.join(staticRoot, 'portal_refresh_coordinator.js'), 'utf8'), context);
  const source = ARTICLE_SCRIPTS.map(file => fs.readFileSync(fixtureStaticPath(file), 'utf8'))
    .find(text => text.includes('const unregisteringArticles ='));
  vm.runInContext(source.slice(source.search(/^ +const unregisteringArticles =/m),
    source.search(/^ +async function updateArticleGitStage\(/m)) + '\nglobalThis.refreshOwner = articleGitRefresh;', context);
  return {context, state, removal, reads, writes, selections, catalogLoads};
}
const flushTasks = () => new Promise(resolve => setImmediate(resolve));

test('Article unregister aborts pending Git reads and suppresses refresh until its receipt', async () => {
  const f = articleUnregisterFixture();
  const loading = f.context.loadArticleGit({includeHistory: true});
  await flushTasks();
  assert.equal(f.reads.length, 2);
  const removing = f.context.unregisterCurrentArticle();
  await flushTasks();
  await loading;
  assert.ok(f.reads.every(read => read.signal.aborted));
  f.context.scheduleArticleGitRefresh(0);
  await f.context.loadArticleGit();
  await f.context.unregisterCurrentArticle();
  assert.equal(f.reads.length, 2);
  assert.equal(f.writes.length, 1);
  f.removal.resolve({});
  await removing;
  assert.equal(f.state.selectedId, '');
  assert.deepEqual(f.selections, ['']);
  assert.equal(f.catalogLoads[0].preserve, false);
  f.context.scheduleArticleGitRefresh(0);
  await f.context.loadArticleGit();
  assert.equal(f.reads.length, 2);
  f.context.refreshOwner.destroy();
});

test('Article unregister failure restores the selected Article Git refresh', async () => {
  const f = articleUnregisterFixture();
  const removing = f.context.unregisterCurrentArticle();
  await flushTasks();
  f.removal.reject(new Error('permission denied'));
  await removing;
  const retry = f.context.loadArticleGit({includeHistory: true});
  await flushTasks();
  assert.equal(f.state.selectedId, 'A');
  assert.deepEqual(f.selections, []);
  assert.equal(f.reads.length, 2);
  f.reads.forEach(read => read.gate.resolve({commits: []}));
  await retry;
  assert.equal(f.state.gitStatus.commits.length, 0);
  f.context.refreshOwner.destroy();
});

test('Article unregister receipt cannot clear another Article selected during the request', async () => {
  const f = articleUnregisterFixture();
  const removing = f.context.unregisterCurrentArticle();
  await flushTasks();
  f.state.selectedId = 'B';
  const loading = f.context.loadArticleGit();
  await flushTasks();
  assert.ok(f.reads.every(read => read.url.startsWith('/api/articles/B/')));
  f.reads.forEach(read => read.gate.resolve({commits: []}));
  await loading;
  f.removal.resolve({});
  await removing;
  assert.equal(f.state.selectedId, 'B');
  assert.deepEqual(f.selections, []);
  assert.equal(f.catalogLoads[0].preserve, true);
  assert.equal(f.catalogLoads[0].reloadSelected, false);
  f.context.refreshOwner.destroy();
});

test('Cancelling Article unregister leaves existing Git reads running', async () => {
  const f = articleUnregisterFixture({confirm: false});
  const loading = f.context.loadArticleGit();
  await flushTasks();
  await f.context.unregisterCurrentArticle();
  assert.equal(f.writes.length, 0);
  assert.ok(f.reads.every(read => !read.signal.aborted));
  f.reads.forEach(read => read.gate.resolve({commits: []}));
  await loading;
  assert.equal(f.state.selectedId, 'A');
  f.context.refreshOwner.destroy();
});

test('Repo pagination carries current filters through every page and bulk commit', async () => {
  const reads = [], executions = [];
  const context = owner(REPO_SCRIPTS, ['queryAllRepoRecords', 'startAllRepoAutomation'], {
    REPO_QUERY_LIMIT: 500, state: {automationActive: false, automationNames: new Map()},
    window: {PortalI18n: i18n, PortalUI: {confirm: async () => true}}, queryState: () => ({q: 'needle', project: 'visible'}),
    runInstruction: async (name, filters) => {
      assert.equal(name, 'QueryResourceCatalog');
      reads.push(filters);
      const offset = filters.offset;
      return {total: 501, resources: Array.from({length: offset ? 1 : 500}, (_, i) => ({resource_id: `repo_${offset + i}`}))};
    },
    beginAutomation: noop, showToast: noop, renderAutomationDialog: noop,
    loadAutomationStatuses: async records => records.map(record => ({id: record.resource_id, dirty: true, actionable: true})),
    executeAutomationTargets: async targets => executions.push(targets),
  });
  await context.startAllRepoAutomation();
  assert.deepEqual(reads.map(read => read.offset), [0, 500]);
  assert.equal(reads.every(read => read.q === 'needle' && read.projects?.length === 1 && read.projects[0] === 'visible'), true);
  assert.equal(executions[0].length, 501);
});

for (const name of ['loadCommitList', 'loadCredentials', 'refreshOverview']) {
  test(`Repo ${name} discards replies from a previous workspace`, async () => {
    const state = {selectedId: 'A', workspaceSequence: 1, commitListSequence: 0, credentialsSequence: 0,
      overviewSequence: 0, activeTab: 'commits', commitRevision: 'HEAD', commits: null};
    const gate = deferred();
    const context = owner(REPO_SCRIPTS, [name], {state, readRepo: () => gate.promise,
      renderWorkspace: noop, showToast: noop, queryState: () => ({})});
    const pending = context[name]();
    state.selectedId = 'B'; state.workspaceSequence += 1;
    state.commits = {commits: [{sha: 'B'}]}; state.credentials = {owner: 'B'}; state.overview = {id: 'B'};
    gate.resolve({id: 'A', owner: 'A', commits: [{sha: 'A'}]});
    await pending;
    assert.equal(state.commits.commits[0].sha, 'B');
    assert.equal(state.credentials.owner, 'B');
    assert.equal(state.overview.id, 'B');
  });
}

