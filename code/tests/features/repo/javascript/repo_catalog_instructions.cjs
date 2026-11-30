const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");
const { randomUUID } = require("node:crypto");
const { JSDOM } = require("jsdom");

global.window = new JSDOM("<body>").window;
global.document = window.document;
window.PortalUIPrimitives = { randomUUID };
const portal = path.resolve(__dirname, "../../../../management_portal");
require(path.join(portal, "static/portal_semantic_search.js"));
require(path.join(portal, "features/repo/static/repo_workspace_catalog.js"));
require(path.join(portal, "features/repo/static/repo_workspace_events.js"));

function dependencies(module) {
  return Object.fromEntries(module.dependencies.map(name => [name, () => {}]));
}

test("Repo queries all catalog pages with attributes, project and cancellation", async () => {
  const module = window.PortalRepoWorkspaceCatalog;
  const calls = [];
  const controller = new AbortController();
  const rows = Array.from({length: 501}, (_, i) => ({resource_id: String(i), attributes: {i}}));
  const runInstruction = async (name, args, {signal}) => {
    assert.equal(signal, controller.signal);
    signal.throwIfAborted();
    calls.push([name, args]);
    return {resources: rows.slice(args.offset, args.offset + args.limit), total: rows.length};
  };
  const catalog = module.createCatalog({...dependencies(module), runInstruction});
  const query = {q:"typed", project:"project_a", signal:controller.signal};
  assert.deepEqual(await catalog.queryAllRepoRecords(query), rows);
  assert.deepEqual(calls, [0,500].map(offset => ["QueryResourceCatalog", {
    resource_types:["repo"], include_attributes:true, limit:500, offset, q:"typed", projects:["project_a"],
  }]));
  controller.abort();
  await assert.rejects(catalog.queryAllRepoRecords(query), {name:"AbortError"});
});

test("Repo binds the shared semantic-search operations to its own scope", async () => {
  const module = window.PortalRepoWorkspaceCatalog;
  const calls = [];
  const controller = new AbortController();
  const state = {};
  window.PortalSemanticSearch.create = options => options.operations;
  const catalog = module.createCatalog({...dependencies(module), state, elements:{}, queryState:()=>({}),
    runInstruction: async (...args) => { calls.push(args); }});
  catalog.initializeSemanticSearch();
  await state.semanticSearch.list(controller.signal);
  await state.semanticSearch.start({query:"tree"});
  await state.semanticSearch.refresh({search_id:"s1"});
  await state.semanticSearch.remove({search_id:"s1"});
  assert.deepEqual(calls.map(([name,args])=>[name,args]), [
    ["ListCatalogSemanticSearches",{resource_scope:"repo"}],
    ["StartCatalogSemanticSearch",{resource_scope:"repo",query:"tree"}],
    ["RefreshCatalogSemanticSearch",{resource_scope:"repo",search_id:"s1"}],
    ["DeleteCatalogSemanticSearch",{resource_scope:"repo",search_id:"s1"}],
  ]);
  assert.deepEqual(calls[0][2], {signal:controller.signal});
  const keys = calls.slice(1).map(call=>call[2].idempotencyKey);
  assert.ok(keys.every(Boolean));
  assert.equal(new Set(keys).size, 3);
});

test("reload waits for just the registry adapter; failure preserves the board", async () => {
  const module = window.PortalRepoWorkspaceEvents;
  const reload = document.createElement("button");
  const form = document.createElement("form");
  form.innerHTML = '<input name="placement">';
  const node = document.createElement("div");
  const elements = new Proxy({reload, registerForm:form, editorTabs:[], modeTabs:[]},
    {get:(target,key)=> target[key] ?? node});
  const done = [];
  const calls = [];
  let fail = false;
  window.PortalI18n = {t:s=>s, text:(strings,...args)=>String.raw({raw:strings},...args)};
  module.createEvents({...dependencies(module), elements,
    writeInstruction:async (...args)=>{calls.push(args); if(fail) throw new Error("denied");},
    loadRepos:async options=>done.push(options), showToast:()=>{}});
  reload.click();
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(calls, [["RefreshResourceIndex", {adapters:["resource_registry"], wait:true, timeout:45}]]);
  assert.deepEqual(done,[{keepWorkspace:false}]);
  fail = true;
  reload.click();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(done.length,1);
  assert.equal(reload.disabled,false);
});
