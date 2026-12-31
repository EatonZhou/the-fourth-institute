const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const {babelParse} = require('./babel_parse.cjs');
const {workbenchModuleFiles} = require('./lineage_workbench_modules.cjs');
const {chatWorkspaceSources} = require('./chat_workspace_modules.cjs');
const {STATIC: SURFACE_STATIC, ROOT_SCRIPT: SURFACE_ENTRY} = require('./portal_workspace_surface_scripts.cjs');
const {moduleFiles, fixtureScript} = require('../../support/native_fixture_modules.cjs');
const noop = () => {};
const i18n = {t: s => s, text: (parts, ...values) => parts.reduce((s, p, i) => s + p + (values[i] ?? ''), '')};
// The named declarations in one script, or in any of several scripts.
function declarations(files, names) {
  const found = {};
  for (const file of [].concat(files)) {
    const source = fs.readFileSync(fixtureStaticPath(file), 'utf8');
    const visit = node => {
      if (!node || typeof node !== 'object') return;
      const name = node.type === 'ClassMethod' ? node.key?.name : node.id?.name;
      if (names.includes(name)) {
        const fragment = source.slice(node.start, node.end);
        found[name] = node.type === 'VariableDeclarator' ? `const ${fragment};`
          : node.type === 'ClassMethod' ? `const ${name} = ({${fragment}}).${name};` : fragment;
      }
      for (const child of Object.values(node)) {
        if (Array.isArray(child)) child.forEach(visit);
        else if (child && typeof child === 'object') visit(child);
      }
    };
    visit(babelParse(source, file));
  }
  return names.map(name => found[name]).join('\n')
    + '\n' + names.map(name => `this.${name} = ${name};`).join('\n');
}
// A native entry's module files, its dependencies first and the entry last,
// with the name each importer binds a module's default export to.
function nativeModuleGraph(root, entry) {
  const files = moduleFiles(root, entry), bindings = {};
  for (const file of files) {
    for (const node of babelParse(fs.readFileSync(path.join(root, file), 'utf8'), file).program.body) {
      if (node.type !== 'ImportDeclaration' || !node.source.value.startsWith('./')) continue;
      const local = node.specifiers.find(spec => spec.type === 'ImportDefaultSpecifier')?.local.name;
      if (local) bindings[path.posix.join(path.posix.dirname(file), node.source.value)] = local;
    }
  }
  return {files, bindings};
}
function deferred() {let resolve, reject; const promise = new Promise((a, b) => {resolve = a; reject = b;}); return {promise, resolve, reject};}

function deletionFixture() {
  const target = {id: 'resident_deleted', kind: 'resident', key: 'resident:resident_deleted', lineage_id: 'lineage_one', title: 'Known title'};
  const state = {chatTarget: target, residents: [{resident_id: target.id, title: target.title}]};
  const removal = deferred(), historyRead = deferred(), calls = [], notices = [];
  const location = new URL(`https://portal.test/lineage?resident=${target.id}`);
  const shared = vm.createContext({window: {PortalI18n: i18n,
    PortalResidentService: {inputHistory: id => {calls.push(['history', id]); return historyRead.promise;}}},
    residentProtocolMessageToWorkspace: message => message,
    RESIDENT_CHAT_WORKSPACE_SCHEMA: 'portal.chat_workspace.v3', newMessageIdentity: () => 'notice'});
  vm.runInContext(declarations(Object.keys(chatWorkspaceSources()),
    ['normalizeResidentTarget', 'residentSessionScope', 'rejectUnavailableTarget', 'showError', 'loadInputHistory']), shared);
  const workspaceMethods = vm.runInNewContext(
    declarations('chat_workspace_resident_workspace.mjs', ['sessionScope', 'inputHistoryScope'])
      + '\n({sessionScope, inputHistoryScope})',
    {residentSessionScope: shared.residentSessionScope},
  );
  function panel(id) {
    const identity = {resident_id: id, title: 'Known title'};
    const workspace = {target: () => identity, residentTarget: identity, historyTarget: identity, ...workspaceMethods};
    return {target: () => identity, workspace, options: {}, questions: {reset: noop},
      targetRevision: 0, protocol: {destroy: () => calls.push(['detach', id])},
      rejectUnavailableTarget: shared.rejectUnavailableTarget, showError: shared.showError,
      loadInputHistory: shared.loadInputHistory,
      showState(contract) {this.contract = contract;}, currentDetail: () => null,
      closeSurface: () => {throw Error('must not erase identity');}};
  }
  const primary = panel(target.id), secondary = panel(target.id), other = panel('resident_other');
  const ctx = vm.createContext({window: {location, PortalI18n: i18n,
      PortalUI: {toast: (...args) => notices.push(args), errorMessage: (label, err) => `${label}: ${err.message}`},
      PortalConversationStore: {discardResident: id => calls.push(['discard', id])}},
    URL, history: {state: {}, replaceState: (_a, _b, url) => {location.href = new URL(url, location).href;}},
    state, pendingResidentDeletions: new Set(), unavailableResidentBindings: new Set(),
    agentFloatingMenuOverlay: null, agentChatPanel: primary,
    lineageWorkbench: {getPanelsByType: () => [primary, secondary, other]},
    currentAgentChatPanel: () => ctx.agentChatPanel, currentLineageWorkbench: () => ctx.lineageWorkbench,
    currentPreviewTabsController: () => null, currentPersonalWorkspaces: () => null,
    residentService: {remove: () => {calls.push(['remove']); return removal.promise;}},
    currentChatTarget: () => state.chatTarget, selectedResidentId: () => state.chatTarget?.id || '',
    currentResident: () => state.residents.find(r => r.resident_id === state.chatTarget?.id),
    commitChatTarget: t => {state.chatTarget = t;}, beginChatWorkspaceNavigation: noop,
    writeLineageUiState: noop, resetChatRenderState: noop, dismissRecentAgentSession: noop, recentAgentSessionKey: x => x.resident_id,
    renderAgentList: noop, renderFavoriteList: noop, syncSelectedResidentSurface: noop,
    refreshResidentSidebarIfDue: async () => {}, syncLineageHatgPanel: async () => {},
    activeChatTargetId: () => state.chatTarget?.key, activeLineageId: () => 'lineage_one',
    writeLastSelection: noop, syncChatTargetLocation: noop, stopPreviewRefresh: noop,
    firstAvailableResidentChatTarget: () => null,
    previousChatWorkspaceFromInterfaceHistory: () => null,
    selectResident: async (id, options) => {
      calls.push(['select', id]);
      state.chatTarget = {id, key: 'resident:' + id, lineage_id: options.lineageId};
    },
  });
  vm.runInContext(declarations(['lineage_workbench.mjs', ...workbenchModuleFiles()], ['deleteResidentFromWorkbench', 'onResidentDeletionPending', 'removeDeletedResidentSurfaces',
    'clearUnavailableHatgResident', 'clearDeletedResidentLocation', 'loadDetail']), ctx);
  return {ctx, target, state, removal, historyRead, calls, notices, primary, secondary, other, location};
}

test('a locally deleted Resident detaches Chat and does not suggest waiting for service recovery', () => {
  const f = deletionFixture();
  const panel = f.primary;
  const error = Object.assign(new Error('Resident has been deleted'), {code:'resident.deleted'});
  assert.equal(panel.rejectUnavailableTarget(error), true);
  assert.equal(error.status, undefined, 'a local lifecycle error is not a fabricated HTTP 404');
  assert.equal(panel.protocol, null);
  assert.equal(panel.contract.subtitle, 'Resident 不可用');
  assert.equal(panel.contract.composer.meta, '请打开其他 Resident。');
  assert.equal(panel.contract.composer.can_send, false);
  assert.equal(panel.contract.composer.can_edit, false);
  assert.equal(f.other.contract, undefined);
});

test('history for a deleted Resident uses the unavailable Chat state instead of a global error', async () => {
  const f = deletionFixture();
  const pending = f.primary.loadInputHistory(f.primary.workspace.inputHistoryScope());
  f.historyRead.reject(Object.assign(Error('resident not found'), {status: 404}));
  assert.equal(await pending, null);
  assert.equal(f.primary.target().resident_id, f.target.id);
  assert.equal(f.primary.contract.subtitle, 'Resident 不可用');
  assert.equal(f.primary.contract.composer.can_send, false);
  assert.equal(f.primary.protocol, null);
  assert.equal(f.other.contract, undefined);
});

test('late history results cannot affect a new Chat binding, including a reload of the same Resident', async () => {
  for (const outcome of ['missing', 'deleted', 'success']) {
    for (const sameResident of [true, false]) {
      const f = deletionFixture();
      const pending = f.primary.loadInputHistory(f.primary.workspace.inputHistoryScope());
      assert.deepEqual(f.calls.at(-1), ['history', f.target.id]);
      f.primary.targetRevision++;
      if (!sameResident) f.primary.target().resident_id = 'resident_other';
      if (outcome === 'missing') f.historyRead.reject(Object.assign(Error('resident not found'), {status: 404}));
      else if (outcome === 'deleted') f.historyRead.reject(Object.assign(Error('Resident has been deleted'), {code: 'resident.deleted'}));
      else f.historyRead.resolve({messages: [{message_id: 'old-message'}]});
      assert.equal(await pending, null);
      assert.equal(f.primary.contract, undefined);
      assert.ok(f.primary.protocol);
    }
  }
});

test('history rejected by local deletion detaches only its current Chat binding', async () => {
  const f = deletionFixture();
  const pending = f.primary.loadInputHistory(f.primary.workspace.inputHistoryScope());
  const error = Object.assign(Error('Resident has been deleted'), {code: 'resident.deleted'});
  f.historyRead.reject(error);
  assert.equal(await pending, null);
  assert.equal(error.status, undefined);
  assert.equal(f.primary.contract.subtitle, 'Resident 不可用');
  assert.equal(f.primary.contract.composer.can_send, false);
  assert.equal(f.primary.protocol, null);
  assert.equal(f.other.contract, undefined);
});

test('history-specific permission and service errors still reach the error handler', async () => {
  for (const status of [403, 500]) {
    const f = deletionFixture();
    const pending = f.primary.loadInputHistory(f.primary.workspace.inputHistoryScope());
    const error = Object.assign(Error('history unavailable'), {status});
    f.historyRead.reject(error);
    await assert.rejects(pending, value => value === error);
    assert.equal(f.primary.contract, undefined);
    assert.ok(f.primary.protocol);
  }
});

test('successful deletion keeps every matching Chat identity with a disabled composer', async () => {
  const f = deletionFixture();
  const pending = f.ctx.deleteResidentFromWorkbench({residentId: f.target.id});
  assert.equal(f.state.chatTarget, f.target, 'pending mutation keeps identity');
  f.removal.resolve({resident_id: f.target.id});
  assert.ok(await pending);
  assert.equal(f.state.chatTarget.id, f.target.id);
  assert.equal(f.location.searchParams.get('resident'), f.target.id);
  assert.equal(f.state.residents.length, 0);
  for (const panel of [f.primary, f.secondary]) {
    assert.equal(panel.target().resident_id, f.target.id);
    assert.equal(panel.contract.title, 'Known title');
    assert.equal(panel.contract.subtitle, 'Resident 不可用');
    assert.equal(panel.contract.composer.can_send, false);
    assert.equal(panel.contract.composer.can_edit, false);
    assert.equal(panel.protocol, null);
  }
  assert.equal(f.other.contract, undefined);
  await f.ctx.loadDetail(true);
  assert.deepEqual(f.notices.map(notice => notice[1]), ['info', 'success']);
});

test('failed deletion and navigation while deletion is pending preserve the current selection', async () => {
  for (const fail of [true, false]) {
    const f = deletionFixture();
    const pending = f.ctx.deleteResidentFromWorkbench({residentId: f.target.id});
    const next = {id: 'resident_other', key: 'resident:resident_other'};
    f.state.chatTarget = next;
    f.ctx.loadDetail = async () => {};
    if (fail) f.removal.reject(Error('permission denied')); else f.removal.resolve({resident_id: f.target.id});
    const result = await pending;
    assert.equal(Boolean(result), !fail);
    assert.equal(f.state.chatTarget, next);
    assert.equal(f.primary.contract !== undefined, !fail);
  }
});

test('explicit parent fallback works and a post-delete refresh failure never rebinds the deleted Resident', async () => {
  for (const refreshFails of [true, false]) {
    const f = deletionFixture();
    const parent = {id: 'resident_parent', key: 'resident:resident_parent'};
    f.ctx.loadDetail = async () => {};
    if (refreshFails) f.ctx.refreshResidentSidebarIfDue = async () => {throw Error('sidebar unavailable');};
    const pending = f.ctx.deleteResidentFromWorkbench({residentId: f.target.id, fallbackTarget: parent});
    f.removal.resolve({resident_id: f.target.id});
    assert.ok(await pending);
    assert.equal(f.state.chatTarget.id, parent.id);
    if (refreshFails) assert.match(f.notices.at(-1)[0], /刷新删除结果/);
  }
});

test('confirming deletion navigates to the previous Resident before the write resolves', async () => {
  const f = deletionFixture();
  f.state.previousChatWorkspace = { kind: 'resident', id: 'resident_other', lineage_id: 'lineage_one' };
  const pending = f.ctx.deleteResidentFromWorkbench({residentId: f.target.id});
  assert.equal(f.state.chatTarget.id, 'resident_other');
  assert.deepEqual(f.calls.slice(0, 2), [['remove'], ['select', 'resident_other']]);
  assert.equal(f.state.residents.length, 1, 'the page does not mark the identity deleted before the server');
  f.removal.reject(Object.assign(Error('denied'), {commit_state: 'not_committed'}));
  assert.equal(await pending, null);
  assert.equal(f.state.chatTarget.id, 'resident_other', 'failure keeps the active conversation');
  assert.equal(f.state.residents.length, 1);
  assert.match(f.notices.at(-1)[0], /denied/);
});

test('HATG pending deletion leaves the target before any receipt, and cleanup preserves the new Chat', async () => {
  const f = deletionFixture();
  f.ctx.window.PortalResidentService = {deletionState: () => ({deleted: false, deletion_pending: false})};
  f.state.previousChatWorkspace = {kind: 'resident', id: 'resident_other', lineage_id: 'lineage_one'};
  f.ctx.onResidentDeletionPending({detail: {resident_id: f.target.id, phase: 'pending'}});
  assert.equal(f.state.chatTarget.id, 'resident_other');
  let saved = { lineageId: 'lineage_one', residentId: f.target.id, programItemId: 'wire' };
  const hatg = {snapshot: () => saved, restore: value => {saved = value;}};
  const panels = f.ctx.lineageWorkbench.getPanelsByType;
  f.ctx.lineageWorkbench.getPanelsByType = type => type === 'hatg' ? [hatg] : panels(type);
  await f.ctx.removeDeletedResidentSurfaces([f.target.id]);
  assert.equal(f.secondary.contract.composer.meta, '请打开其他 Resident。');
  assert.deepEqual({...saved}, {lineageId: 'lineage_one', residentId: '', programItemId: 'wire'});
  assert.equal(f.state.chatTarget.id, 'resident_other');
  assert.equal(f.other.contract, undefined);
});

test('HATG pending deletion with no selectable Resident clears the old chat target', () => {
  const f = deletionFixture();
  f.ctx.onResidentDeletionPending({detail: {resident_id: f.target.id, phase: 'pending'}});
  assert.equal(f.state.chatTarget, null);
});

function previewFixture({restoreDocument, onEmpty, onPending} = {}) {
  const emptySnapshots = [], rendered = [], saved = [];
  const ctx = vm.createContext({window: {PortalI18n: i18n, PortalPreview: {dispose: noop}}, console,
    options: {emit: event => {
      assert.equal(event, 'persistence-change');
      saved.push({binding: {...ctx.binding}, tabs: JSON.parse(JSON.stringify(tabs.persistenceSnapshot()))});
    }}, destroyed: false, persistenceScheduled: false,
    tabControllers: new Set(), restoredTabSnapshots: [], ownDocumentSession: x => x,
    resolveRoot: () => null, previewRoot: {textContent: '', setAttribute: noop, removeAttribute: noop}, requestRevision: 0, binding: {},
    documentValue: null, navigationHistory: [], pendingBindingRestore: {path: 'old'}, previewRender: null,
    surface: {setDocumentStatistics: noop, setDownload: noop, setPath: noop, setState: noop},
    updateDocumentHeader: noop, updateBackAction: noop, hasPreviewTarget: x => Boolean(x?.path),
    focusInitialPreviewLine: noop, rememberPreviousResource: noop,
    renderDocument: async doc => {ctx.documentValue = doc; rendered.push(doc); return doc;},
  });
  // The part scripts register their factories on the fixture's window, and the
  // Preview panel's shared state is the context itself, so cases read it as globals.
  const surface = nativeModuleGraph(SURFACE_STATIC, SURFACE_ENTRY), surfaceScripts = surface.files;
  for (const file of surfaceScripts.slice(0, -1)) {
    vm.runInContext(fixtureScript(path.join(SURFACE_STATIC, file)), ctx);
    if (surface.bindings[file]) ctx.window[surface.bindings[file]] ??= ctx.fixtureModule.default;
  }
  Object.assign(ctx, ctx.window);
  ctx.previewPanelState = ctx;
  vm.runInContext(fixtureScript(fixtureStaticPath('portal_agent_preview_source.js')), ctx);
  vm.runInContext(declarations(surfaceScripts, ['renderDocumentTabs', 'createDocumentSession', 'createDocumentTabsController', 'createOwnedTabsController', 'clearPreview', 'openResource', 'notifyPersistence']), ctx);
  let dirty = false;
  const errors = [];
  const tabs = ctx.createOwnedTabsController({
    onPending,
    createSession: document => {
      const session = ctx.createDocumentSession({onPresent: payload => {
        if (tabs.isActive(document.key)) void ctx.openResource({path: document.path, document: payload});
      }});
      return {...session, guardDiscard: async () => !dirty,
        open: request => session.open({...request, load: request.load || (async () => request.document)})};
    },
    onActivate: (document, snapshot) => {if (snapshot.payload) void ctx.openResource({path: document.path, document: snapshot.payload});},
    onError: error => errors.push(error.message),
    serializeDocument: doc => ({path: doc.path}),
    restoreDocument,
    onEmpty,
    onChange: snapshot => {if (!snapshot.documents.length) emptySnapshots.push({...ctx.binding});},
  });
  return {ctx, tabs, rendered, emptySnapshots, errors, saved, setDirty: value => {dirty = value;}};
}

test('Preview shows a missing file in plain language when opening, switching and restoring tabs', async () => {
  const {ctx} = previewFixture();
  const notices = [], previewState = {}, elements = {};
  Object.assign(ctx.window, {
    PortalFileLinks: {apiUrl: noop}, PortalCompatibility: {identifier: x => x},
    PortalUI: {toast: message => notices.push(message)},
  });
  const panel = {
    createDocumentSession: ctx.createDocumentSession,
    createDocumentTabsController: config => ctx.createDocumentTabsController({...config, onPending: noop}),
    setNavigationAdapter: noop, createDocumentEditorTools: noop, createPreviewSelectionController: noop,
  };
  const loadModule = name => {
    vm.runInContext(fixtureScript(fixtureStaticPath(`lineage_workbench_preview_${name}.mjs`)), ctx);
    return ctx.fixtureModule.default;
  };
  const documents = loadModule('documents'), files = loadModule('files');
  const missing = Object.assign(vm.runInContext("new Error('指令对象不存在：workspace_0123456789ab/file/旁白.txt')", ctx),
    {code:'instruction.not_found', status:404});
  const dependencies = {
    ...Object.fromEntries([...documents.dependencies, ...files.dependencies].map(key => [key, noop])),
    previewState, $id: id => elements[id] ??= {}, fileBaseName: path => path.split('/').pop(),
    currentLineageWorkbench: () => ({getPanel: () => panel, isLayoutLocked: () => false}),
    selectedResidentId: () => 'resident_000000000001',
    residentFileParts: path => ({directoryId:'workspace_0123456789ab', relPath:path}),
    residentService: {file: async () => {throw missing;}},
    previewPersistenceLocator: request => request,
    loadResidentFileDocument: async () => {throw missing;},
  };
  const view = documents.createPreviewDocuments(dependencies);
  view.initPreviewController();
  const {loadResidentFile} = files.createPreviewFiles({...dependencies, ...view});
  await loadResidentFile('旁白.txt');
  assert.equal(elements.previewBox.textContent, '文件不存在');
  assert.equal(view.activePreviewSnapshot().error, '文件不存在');
  await view.openAgentPreviewDocument({key:'ok', path:'ok.txt', load:async () => ({content:'kept'})});
  await loadResidentFile('另一份旁白.txt');
  assert.deepEqual(notices, ['文件不存在']);
  assert.equal(view.activePreviewPayload().content, 'kept');
  const key = 'resident:missing';
  await previewState.previewTabsController.restorePersistence({schemaVersion:1, activeKey:key,
    documents:[{key, value:{key, sourceType:'resident', residentId:'resident_000000000001', path:'旁白.txt'}}]});
  assert.equal(elements.previewBox.textContent, '文件不存在');
  assert.equal(notices.at(-1), '文件不存在');
  assert.equal(missing.code, 'instruction.not_found');
  assert.match(missing.message, /workspace_0123456789ab/);
  const message = ctx.window.PortalAgentPreviewSource.readErrorMessage;
  assert.equal(message(missing, {sourceType:'resource', path:'decision_000000000001'}), '资源不存在');
  assert.equal(message({status:403}, {sourceType:'resident'}), '无权读取此文件');
  assert.equal(message(new Error('网络连接中断')), '网络连接中断');
});

test('Preview save conflict explains failure and keeps the draft on its document', async () => {
  const f = previewFixture(), notices = [], renderedErrors = [];
  const session = f.ctx.createDocumentSession({});
  session.present({content: 'version one', path: 'notes.txt'});
  session.beginEdit();
  session.updateDraft('my unsaved changes');
  f.ctx.window.PortalUI = {toast: message => notices.push(message), errorMessage: (_action, error) => error.message};
  f.ctx.previewState = {previewController: session, agentPreviewSource: {
    save: async () => {throw new Error('文件版本冲突，请重新读取后再保存');},
  }, agentPreviewPanelComponent: {setReadError: noop, setSaveError: value => renderedErrors.push(value), setDownload: noop, setPath: noop}};
  vm.runInContext(declarations('lineage_workbench_preview_editing.mjs', ['savePreviewEdit']), f.ctx);
  const result = await f.ctx.savePreviewEdit();
  assert.ok(result.error);
  assert.deepEqual(notices, ['文件版本冲突，请重新读取后再保存']);
  assert.equal(session.snapshot().draft, 'my unsaved changes');
  assert.equal(session.snapshot().dirty, true);

  const element = () => ({classList: {toggle: noop}, setAttribute: noop});
  Object.assign(f.ctx, {$id: element, activePreviewSnapshot: () => session.snapshot(),
    activePreviewPayload: () => session.snapshot().payload, previewIsEditable: () => true,
    previewDownloadUrl: () => '', previewExternalUrl: () => '', previewRefreshKey: () => '',
    previewUsesTextLayout: () => true, applyPreviewWordWrap: noop});
  vm.runInContext(declarations('lineage_workbench_preview_rendering.mjs', ['renderPreviewActions']), f.ctx);
  f.ctx.renderPreviewActions();
  assert.equal(renderedErrors.at(-1), notices[0]);
  // Switching to another tab clears its notice; returning keeps the first
  // session's failure, without copying either tab's draft or error.
  const other = f.ctx.createDocumentSession({});
  other.present({content: 'another document'});
  f.ctx.activePreviewSnapshot = () => other.snapshot();
  f.ctx.renderPreviewActions();
  assert.equal(renderedErrors.at(-1), '');
  f.ctx.activePreviewSnapshot = () => session.snapshot();
  f.ctx.renderPreviewActions();
  assert.equal(renderedErrors.at(-1), notices[0]);
  await session.save({save: async () => ({content: 'my unsaved changes'})});
  f.ctx.renderPreviewActions();
  assert.equal(renderedErrors.at(-1), '');
  assert.equal(session.snapshot().dirty, false);
});

test('Preview commits, tab choices and closes save locators without a layout edit', async () => {
  const f = previewFixture();
  const settle = () => new Promise(resolve => setImmediate(resolve));
  await f.tabs.open({key: 'A', path: '/A', document: {path: '/A', content: 'private body'}});
  await settle();
  assert.equal(f.saved.at(-1).binding.path, '/A');
  f.tabs.togglePin();
  await settle();
  assert.equal(f.saved.at(-1).tabs.documents[0].pinned, true);
  await f.tabs.open({key: 'B', path: '/B', document: {path: '/B'}, mode: 'new-tab'});
  f.tabs.activate('A');
  await settle();
  assert.equal(f.saved.at(-1).tabs.activeKey, 'A');
  assert.equal(f.saved.at(-1).binding.path, '/A');
  const saved = f.saved.length;
  f.setDirty(true);
  assert.equal(await f.tabs.close('A'), false);
  await settle();
  assert.equal(f.saved.length, saved, 'cancelled close does not save a new locator');
  f.setDirty(false);
  await f.tabs.close('A');
  await f.tabs.close('B');
  await settle();
  assert.equal(f.saved.at(-1).tabs.documents.length, 0);
  assert.deepEqual(f.saved.at(-1).binding, {});
  assert.equal(JSON.stringify(f.saved.map(value => value.tabs)).includes('private body'), false);
});

test('Preview restoration never saves a partially restored tab collection', async () => {
  const read = deferred();
  const f = previewFixture({restoreDocument: value => ({
    key: value.path, path: value.path,
    load: () => value.path === '/B' ? read.promise : Promise.resolve({path: value.path}),
  })});
  const pending = f.tabs.restorePersistence({schemaVersion: 99, activeKey: '/A', documents: [
    {key: '/A', pinned: true, value: {path: '/A'}},
    {key: '/B', pinned: true, value: {path: '/B'}},
  ]});
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.tabs.isRestoring(), true);
  assert.equal(f.ctx.binding.path, '/A');
  assert.equal(f.saved.length, 0, 'restored first file must not replace the full saved set');
  read.resolve({path: '/B'});
  await pending;
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(f.tabs.isRestoring(), false);
  assert.equal(f.saved.at(-1).binding.path, '/A');
  assert.deepEqual(f.saved.at(-1).tabs.documents.map(d => d.value.path), ['/A', '/B']);
});

test('Preview leaves mounted tabs and persistence alone for an unknown tab structure', async () => {
  const f = previewFixture({restoreDocument: value => value.path ? {key: value.path, path: value.path} : null});
  await f.tabs.open({key: '/A', path: '/A', load: async () => ({path: '/A'})});
  await new Promise(resolve => setImmediate(resolve));
  const before = f.saved.length;
  await f.tabs.restorePersistence({schemaVersion: 1, documents: [{key: '/unknown', data: {path: '/unknown'}}]});
  assert.equal(f.tabs.snapshot().activeKey, '/A');
  assert.equal(f.saved.length, before);
  assert.equal(f.errors.length, 1);
  await f.tabs.restorePersistence({documents: [{key: '/unknown', value: {legacyPath: '/unknown'}}]});
  assert.equal(f.tabs.snapshot().activeKey, '/A');
  assert.equal(f.saved.length, before);
  assert.equal(f.errors.length, 2);
});

test('unreadable restored Preview explains the failed file without retaining its content', async () => {
  const f = previewFixture({
    restoreDocument: value => ({key: value.path, path: value.path, load: async () => {throw Error('403 file access denied');}}),
    onEmpty: meta => f.ctx.resetAgentPreviewToEmpty(meta),
  });
  const elements = new Map();
  Object.assign(f.ctx, {
    previewAuxiliaryController: null, previewState: {},
    createAgentPreviewSession: () => f.ctx.createDocumentSession({}),
    stopPreviewRefresh: noop, setPreviewTitle: noop, setPreviewOpenInput: noop, renderPreviewActions: noop,
    $id: id => {if (!elements.has(id)) elements.set(id, {}); return elements.get(id);},
  });
  vm.runInContext(declarations('lineage_workbench_preview_documents.mjs', ['resetAgentPreviewToEmpty']), f.ctx);
  await f.tabs.restorePersistence({schemaVersion: 1, activeKey: '/denied.txt', documents: [
    {key: '/denied.txt', value: {path: '/denied.txt'}},
  ]});
  assert.equal(f.tabs.snapshot().documents.length, 0);
  assert.equal(f.ctx.previewState.previewController.snapshot().payload, null);
  assert.equal(elements.get('previewPath').textContent, '/denied.txt');
  assert.match(elements.get('previewBox').textContent, /403 file access denied/);
  assert.equal(f.ctx.previewState.previewController.snapshot().status, 'error');
  f.ctx.resetAgentPreviewToEmpty();
  assert.equal(elements.get('previewPath').textContent, '');
  assert.equal(elements.get('previewBox').textContent, '选择文件后显示内容。');
});

test('last Preview tab clears its persistent binding before observers run; cancelled closes keep it', async () => {
  const f = previewFixture();
  await f.tabs.open({key: 'A', path: '/A', document: {path: '/A'}});
  await f.tabs.open({key: 'B', path: '/B', document: {path: '/B'}, mode: 'new-tab'});
  await f.tabs.close('A');
  assert.equal(f.ctx.binding.path, '/B');
  f.setDirty(true);
  assert.equal(await f.tabs.close('B'), false);
  assert.equal(f.ctx.binding.path, '/B');
  f.setDirty(false);
  await f.tabs.close('B');
  assert.equal(Object.keys(f.ctx.binding).length, 0);
  assert.equal(f.ctx.documentValue, null);
  assert.equal(f.ctx.pendingBindingRestore, null);
  assert.equal(f.tabs.persistenceSnapshot().documents.length, 0);
  assert.deepEqual(f.emptySnapshots, [{}]);
});

test('a late Preview read cannot revive a closed document, and a new open still works', async () => {
  const f = previewFixture(), read = deferred();
  const pending = f.tabs.open({key: 'A', path: '/A', load: () => read.promise});
  await f.tabs.close('A');
  read.resolve({path: '/A'});
  await pending;
  assert.equal(f.rendered.length, 0);
  assert.equal(Object.keys(f.ctx.binding).length, 0);
  await f.tabs.open({key: 'B', path: '/B', document: {path: '/B'}});
  assert.equal(f.ctx.binding.path, '/B');
  assert.equal(f.rendered.length, 1);
});

test('the Preview shows the selected path before reading and ignores a superseded response', async () => {
  const f = previewFixture();
  const headings = [], downloads = [];
  f.ctx.updateDocumentHeader = doc => headings.push(doc?.title);
  f.ctx.surface.setDownload = url => downloads.push(url);
  const slow = deferred();
  await f.ctx.openResource({ path: '/old', document: { path: '/old', content: 'old content' } });
  const pending = f.ctx.openResource({ path: '/slow', title: 'Slow file', load: () => slow.promise });
  assert.equal(headings.at(-1), 'Slow file');
  assert.equal(downloads.at(-1), '');
  assert.equal(f.ctx.documentValue, null);
  await f.ctx.openResource({ path: '/new', document: { path: '/new', content: 'new content' } });
  slow.resolve({ path: '/slow', content: 'late' });
  assert.equal(await pending, null);
  assert.equal(f.ctx.documentValue.content, 'new content');
});

test('a late canonical display location cannot select over a newer file', async () => {
  const shown = new Set();
  const f = previewFixture({onPending: request => {
    shown.add(request.path);
    return () => shown.delete(request.path);
  }});
  const report = deferred();
  const pending = f.tabs.open({key: 'report', path: '/report', prepare: () => report.promise});
  assert.deepEqual([...shown], ['/report']);
  await f.tabs.open({key: 'file', path: '/file', document: {path: '/file', content: 'current'}});
  assert.equal(shown.size, 0);
  report.resolve({key: 'fixed', path: '/fixed', document: {path: '/fixed', content: 'old'}});
  assert.equal((await pending).stale, true);
  assert.equal(f.tabs.active().key, 'file');
});

test('unreadable replacement keeps the prior session, document and persisted locator', async () => {
  const f = previewFixture();
  await f.tabs.open({key: 'B', path: '/B', document: {path: '/B', content: 'kept'}});
  const previous = f.tabs.active();
  const pendingRead = deferred();
  const pending = f.tabs.open({key: 'A', path: '/A', load: () => pendingRead.promise,
    onLoading: () => {throw Error('pending request must not replace visible document');},
    onError: () => {throw Error('failed request must not replace visible document');}});
  await Promise.resolve();
  assert.equal(f.tabs.active(), previous);
  assert.equal(f.tabs.persistenceSnapshot().documents[0].value.path, '/B');
  pendingRead.reject(Error('404 unreadable'));
  const result = await pending;
  assert.match(result.error.message, /404/);
  assert.equal(f.tabs.active(), previous);
  assert.equal(f.ctx.binding.path, '/B');
  assert.equal(f.ctx.documentValue.content, 'kept');
  assert.equal(f.tabs.snapshot().documents.length, 1);
  assert.deepEqual(f.errors, ['404 unreadable']);
});

test('replacement cancellation and racing reads never discard current edits or restore stale tabs', async () => {
  const f = previewFixture();
  await f.tabs.open({key: 'B', path: '/B', document: {path: '/B', content: 'kept'}});
  f.setDirty(true);
  const cancelled = await f.tabs.open({key: 'A', path: '/A', load: () => {throw Error('cancelled read');}});
  assert.equal(cancelled.accepted, false);
  assert.equal(f.ctx.binding.path, '/B');
  f.setDirty(false);
  const read = deferred();
  const pending = f.tabs.open({key: 'A', path: '/A', load: () => read.promise});
  await Promise.resolve();
  await f.tabs.open({key: 'C', path: '/C', document: {path: '/C'}});
  read.resolve({path: '/A'});
  assert.equal((await pending).stale, true);
  assert.equal(f.tabs.active().key, 'C');
  assert.equal(f.ctx.binding.path, '/C');
  assert.deepEqual(Array.from(f.tabs.snapshot().tabs), ['C']);
});

test('conversation snapshots restore current entry fields and preserve unknown bytes', () => {
  const entry = {key: 'resident:resident_000000000001', kind: 'resident',
    resident_id: 'resident_000000000001', status: 'running'};
  let raw = JSON.stringify({schema_version: 99, entries: [entry], revision: 6});
  const writes = [];
  const state = {};
  const ctx = vm.createContext({state, PAGE_SIZE: 50, SNAPSHOT_SCHEMA_VERSION: 1, SNAPSHOT_STORAGE_PREFIX: 'snapshot',
    storageKey: () => 'installation:reader:snapshot',
    readStored: (_key, fallback) => { try { return JSON.parse(raw) || fallback; } catch { return fallback; } },
    writeStored: (...args) => writes.push(args),
    window: {PortalState: {storage: {readText: () => raw}}},
    sortEntries: entries => entries, uniqueEntries: entries => entries, acceptEntries: noop,
    residentCursorMap: () => new Map([[entry.resident_id, 0]]),
  });
  vm.runInContext(declarations('portal_conversation_store.js', ['hasSnapshotShape', 'persistSnapshot', 'restoreSnapshot']), ctx);
  assert.equal(ctx.restoreSnapshot(), true);
  assert.equal(state.entries[0].status, 'idle');
  assert.equal(state.revision, 6);
  assert.equal(state.unverifiedResidentIds.has(entry.resident_id), true);
  for (const old of ['{"entries":[{"legacy_id":"keep"}]}', 'bad-json']) {
    raw = old;
    assert.equal(ctx.restoreSnapshot(), false);
    ctx.persistSnapshot();
    assert.equal(raw, old);
  }
  assert.deepEqual(writes, []);
  raw = null;
  ctx.persistSnapshot();
  assert.equal(writes[0][0], 'installation:reader:snapshot');
});

test('round rail reads explicit icons across labels while unknown markers stay invalid', () => {
  let raw = '{"version":27,"markers":[{"id":"x","icon":"star"}]}';
  const ctx = vm.createContext({localStorage: {getItem: () => raw, setItem: (_key,value) => { raw = value; }},
    storageKey: () => 'isolated', markerPaths: {star: '', flag: ''}, markerKind: value => value,
    resetScope: noop, requestFor: () => 'x', identity: () => 'reader',
    flags: new Map(), notice: {}, t: value => value, window: {}, schedule: noop, statusDirty: false});
  vm.runInContext(declarations('chat_workspace_round_rail.mjs', ['readFlags', 'setMarker']), ctx);
  assert.equal(ctx.readFlags().get('x'), 'star');
  raw = '["x"]';
  assert.equal(ctx.readFlags().get('x'), 'flag');
  raw = '{"markers":[{"id":"x","icon":"unknown"}]}';
  assert.equal(ctx.readFlags(), null);
  const before = raw;
  assert.equal(ctx.setMarker("x", "flag"), false);
  assert.equal(raw, before);
});

test('TAU target accepts an optional format label and keeps loopback and build checks', () => {
  const os = require('node:os');
  const target = require('../../../management_portal/features/test_framework/dev_target.js');
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'portal-tau-structure-'));
  const file = path.join(dir, 'target.json');
  const oldPath = process.env.PORTAL_TEST_TARGET_FILE;
  const deployment = {kind: 'release', label: 'Test', id: 'release', origin: 'http://127.0.0.1:28000', build_id: 'build-1'};
  process.env.PORTAL_TEST_TARGET_FILE = file;
  try {
    for (const label of [{}, {schema: 'different-format-label'}]) {
      fs.writeFileSync(file, JSON.stringify({...label, deployment}));
      assert.equal(target.resolveTestTarget().origin, deployment.origin);
    }
    for (const patch of [{origin: 'https://example.invalid'}, {build_id: ''}]) {
      fs.writeFileSync(file, JSON.stringify({deployment: {...deployment, ...patch}}));
      assert.throws(() => target.resolveTestTarget());
    }
  } finally {
    if (oldPath === undefined) delete process.env.PORTAL_TEST_TARGET_FILE;
    else process.env.PORTAL_TEST_TARGET_FILE = oldPath;
    fs.rmSync(dir, {recursive: true});
  }
});
