'use strict';
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {JSDOM} = require('jsdom');

async function checkAdapter(file) {
  const dom = new JSDOM('<main></main>', {runScripts: 'outside-only'});
  const w = dom.window, root = w.document.querySelector('main');
  const noop = () => {};
  const calls = [];
  let options;
  const execute = async (name, args) => {
    calls.push([name, JSON.parse(JSON.stringify(args))]);
    return {chat_workspace: {}};
  };
  w.PortalInstructionClient = {execute};
  w.PortalI18n = {t: value => value};
  w.PortalUIPrimitives = {randomUUID: () => 'fixture'};
  const panel = {workspace: {}, openSurface: async () => ({})};
  w.PortalWorkbench = {
    createPanel(_kind, config) {
      if (config.resourceProjectContext) options = config;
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
    w.eval(fs.readFileSync(staticPath(file), 'utf8'));
    if (file === 'article_workspace_chat.js') {
      const host = w.PortalArticleWorkspaceChat;
      const deps = Object.fromEntries(host.dependencies.map(key => [key, noop]));
      await host.createChat({...deps, state: {selectedId: 'fixture'}, $: () => root}).loadArticleChat();
    } else if (file === 'knowledge_board_chat.js') {
      Object.assign(w, {el: {}, alertError: noop, renderArchiveWorkspace: noop,
        PortalRefreshCoordinator: {create: noop, portalSubscription: noop}});
      w.initChatWorkspaces();
    } else {
      w.PortalCommandRegistry = {root: {register: noop}};
      w.PortalRepositoryPanels = w.PortalSourceEditorPanel = {register: noop};
      w.PortalRepoDevelopment.mount({repoId: 'fixture', root, overview: {},
        runInstruction: execute, writeInstruction: execute});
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
  } finally {
    dom.window.close();
  }
}

(async () => {
  for (const file of ['article_workspace_chat.js', 'knowledge_board_chat.js', 'repo_workspace_development.js']) {
    await checkAdapter(file);
  }
})().catch(error => {console.error(error); process.exitCode = 1;});
