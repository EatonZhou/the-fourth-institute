'use strict';
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const {nativeScript} = require('../../support/native_fixture_modules.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');

async function checkAdapter(file) {
  const dom = new JSDOM('<main></main>', {runScripts: 'outside-only'});
  const w = dom.window, root = w.document.querySelector('main');
  const noop = () => {};
  const calls = [];
  let options;
  const writes = [];
  let prepareResult = () => ({chat_workspace: {}});
  const execute = async (name, args, config) => {
    calls.push([name, JSON.parse(JSON.stringify(args))]);
    if (name === 'PrepareKnowledgeChat') {
      writes.push(config?.idempotencyKey);
      return prepareResult();
    }
    return {binding_state: 'unbound', chat_workspace: {}};
  };
  w.PortalInstructionClient = {execute};
  w.PortalI18n = {t: String, text: String.raw};
  let nextKey = 0;
  w.PortalUIPrimitives = {randomUUID: () => 'fixture-' + ++nextKey, iconHtml: () => ''};
  const panel = {workspace: {}, openSurface: async () => ({})};
  w.PortalWorkbench = {
    createPanel(_kind, config) {
      if (config.resourceProjectContext) options = config;
      if (config.root) {
        panel.workspace.root = config.root;
        const actions = w.document.createElement('div');
        actions.className = 'paneHeadActions';
        config.root.append(actions);
      }
      return panel;
    },
    model: {split: noop, stack: noop},
    create({initialEditors}) {
      options = initialEditors.find(editor => editor.id === 'chat').options;
      return {getPanel: () => panel, setVisible: noop};
    },
    createActivityRail: noop,
  };
  try {
    w.eval(nativeScript(staticPath('chat_workspace_surface_binding.mjs'), 'ResidentChatSurface'));
    w.PortalChatWorkspace = {resourceDiscussion: w.ResidentChatSurface.resourceDiscussion};
    w.eval(fs.readFileSync(staticPath(file), 'utf8'));
    if (file === 'article_workspace_chat.js') {
      const host = w.PortalArticleWorkspaceChat;
      const deps = Object.fromEntries(host.dependencies.map(key => [key, noop]));
      await host.createChat({...deps, state: {selectedId: 'fixture'}, $: () => root}).loadArticleChat();
    } else if (file === 'knowledge_board_chat.js') {
      Object.assign(w, {el: {}, state: {}, alertError: noop, createArchiveWorkspace: noop,
        PortalRefreshCoordinator: {create: noop, portalSubscription: noop}});
      w.initChatWorkspaces();
      let updates = 0;
      panel.updateControls = () => { updates += 1; };
      panel.snapshot = () => { throw Error('The chat panel owns status and queue state'); };
      panel.openSurface = async target => { assert.equal(target.kb_id, 'fixture'); };
      await w.loadDetailChat('fixture');
      w.resetDetailChat();
      assert.equal(updates, 2);
      assert.equal(w.state.detailChat, undefined);
    } else {
      w.PortalCommandRegistry = {root: {register: noop}};
      w.PortalRefreshCoordinator = {watchContent: () => noop};
      w.PortalRepositoryPanels = w.PortalSourceEditorPanel = {register: noop};
      w.PortalRepoDevelopment.mount({repoId: 'fixture', root, overview: {},
        runInstruction: execute, writeInstruction: (name, args) =>
          execute(name, args, {idempotencyKey: 'repo:' + name + ':' + w.PortalUIPrimitives.randomUUID()})});
    }
    assert.equal(options.resourceProjectContext, true);
    for (const project_id of [undefined, '项目 &/二', '@none']) {
      const target = {kb_id: 'resource_fixture', ...(project_id ? {project_id} : {})};
      await options.resolveResident(target);
      await options.resolveBeforeSend(target, {plainText: 'question'});
      await options.resolveBeforeSettings(target);
      assert.deepEqual(calls.splice(0), [
        ['GetKnowledgeChat', target],
        ['PrepareKnowledgeChat', {...target, purpose: 'send', message: 'question'}],
        ['PrepareKnowledgeChat', {...target, purpose: 'settings'}],
      ]);
      assert.match(options.initialContext(target, {initial_context: {context_text: 'fresh project summary'}}).context_text, /fresh project summary/);
    }
    const resource = {kb_id: 'resource_fixture'};
    prepareResult = () => ({resident_id: 'resident_fixture'});
    await options.resolveBeforeSend(resource, {text: '', plainText: '', attachments: [{}]});
    assert.deepEqual(calls.shift(), ['PrepareKnowledgeChat', {
      ...resource, purpose: 'send', ...(file === 'knowledge_board_chat.js' ? {message: ''} : {}),
    }]);
    assert.deepEqual(calls.splice(0), file === 'repo_workspace_development.js' ? [['GetKnowledgeChat', resource]] : []);

    const owner = {options, targetRevision: 0, workspace: {
      setBusy: noop, setStatus: noop, setLoading: noop, clearLoading: noop, draftText: () => 'draft',
      root: w.document.createElement('div'), target: () => ({}),
    }, setResident() { this.targetRevision++; }, showState: noop, showError(error) { throw error; }};
    const surface = new w.ResidentChatSurface(owner);
    await surface.open(resource);
    calls.length = 0;
    prepareResult = () => { throw Object.assign(new Error('Load failed'), {name: 'TypeError'}); };
    await assert.rejects(surface.prepare(options.resolveBeforeSend, {text:'draft'}), /Load failed/);
    assert.deepEqual(calls.splice(0).map(([name]) => name), ['PrepareKnowledgeChat']);

    let release;
    prepareResult = () => new Promise(resolve => { release = resolve; });
    const pending = surface.prepare(options.resolveBeforeSend, {text: 'draft'});
    const next = {kb_id: 'resource_next', project_id: 'new'};
    await surface.open(next);
    release({resident_id:'resident_old', chat_workspace:{}});
    assert.equal(await pending, null);
    assert.equal(surface.target.kb_id, next.kb_id);
    assert.deepEqual(calls.map(([name]) => name), ['PrepareKnowledgeChat', 'GetKnowledgeChat']);
    assert.equal(writes.length, new Set(writes).size);
    assert.ok(writes.every(key => key.startsWith(file === 'repo_workspace_development.js'
      ? 'repo:PrepareKnowledgeChat:fixture-' : 'fixture-')));
  } finally {
    dom.window.close();
  }
}

(async () => {
  for (const file of ['article_workspace_chat.js', 'knowledge_board_chat.js', 'repo_workspace_development.js']) {
    await checkAdapter(file);
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
