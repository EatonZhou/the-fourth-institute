const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
// The lineage workbench takes its parts from module scripts through
// workbenchModule("<global>"), and a module script may in turn take its own
// parts from part scripts (previewPart("<global>") and the like). Tests load a
// part's script as lineage.html does and create the part with only the
// dependencies a case replaces.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { createModulePart } = require('./module_parts.cjs');

const PORTAL = path.resolve(__dirname, '../../../management_portal');
const STATIC = path.join(PORTAL, 'static');
const read = file => fs.readFileSync(fixtureStaticPath(file), 'utf8');
const {moduleFiles, fixtureScript} = require('../../support/native_fixture_modules.cjs');
const entry = 'lineage_workbench.mjs';
function workbenchModuleFiles() {
  return moduleFiles(STATIC, entry).filter(file => file !== entry);
}
function workbenchSources() {
  return Object.fromEntries([...workbenchModuleFiles(), entry].map(file => [file, read(file)]));
}
function loadWorkbenchModule(file, window = {}) {
  const context = vm.createContext({window});
  vm.runInContext(fixtureScript(fixtureStaticPath(file)), context);
  return context.fixtureModule.default;
}
function createWorkbenchModule(module, factory, replaced = {}) {
  return createModulePart('workbench', module, factory, replaced);
}

// The declaration of a named function in the workbench closure or in the
// module script that owns it, for cases that run one function by itself. A
// nested helper of the same name never shadows the outermost declaration.
function findWorkbenchFunction(name, sources = workbenchSources()) {
  const { babelParse, traverse } = require('./babel_parse.cjs');
  for (const [file, text] of Object.entries(sources)) {
    let found = null;
    traverse(babelParse(text, file), { FunctionDeclaration(p) {
      if (p.node.id.name !== name) return;
      const depth = p.getAncestry().length;
      if (!found || depth < found.depth) found = { depth, node: p.node };
    } });
    if (found) return { file, node: found.node, source: text.slice(found.node.start, found.node.end) };
  }
  throw new Error(`No workbench function ${name}`);
}

// The lineage page as a browser loads it: lineage.html's DOM and every script
// it names, in order, against a fake Portal server. `answers` maps a request
// path to its JSON body and `instructions` maps an ISA instruction to its
// result; anything else answers an empty object. Every request is recorded,
// and every script, page or console error is collected. Each workbench part's
// factory (and that of each part a module script creates) is wrapped, so
// `parts[global]` holds what the part was passed and what it returned.
// hover: true makes the page a mouse device ((hover: hover) and (pointer: fine) match).
async function startWorkbenchPage({ answers = {}, instructions = {}, url = 'https://portal.fixture.invalid/lineage', hover = false, chatroomModule } = {}) {
  const { JSDOM, VirtualConsole } = require('jsdom');
  const { execFileSync } = require('node:child_process');
  const python = code => execFileSync(process.env.TFI_TEST_PYTHON || 'python3', ['-c', code],
    { cwd: path.dirname(PORTAL), encoding: 'utf8' });
  const html = fs.readFileSync(path.join(PORTAL, "web/templates/lineage.html"), "utf8");
  const scripts = [...html.matchAll(/<script\b([^>]*?)src="\/static\/([^"]+)"([^>]*)>/g)]
    .map(([, before, file, after]) => ({file, module: (before + after).includes('type="module"')}));
  const errors = [], requests = [];
  const log = new VirtualConsole();
  log.on('jsdomError', error => errors.push(String(error?.message || error)));
  log.on('error', (...args) => errors.push(args.map(String).join(' ')));
  const dom = new JSDOM(html.replace(/<script\b[^>]*\bsrc="[^"]*"[^>]*><\/script>/g, ''), {
    url, pretendToBeVisual: true, runScripts: 'outside-only', virtualConsole: log,
  });
  const w = dom.window;
  w.addEventListener('error', event => errors.push(String(event.error?.stack || event.message)));
  w.addEventListener('unhandledrejection', event => errors.push(String(event.reason?.stack || event.reason)));
  // Browser services JSDOM lacks; the page only needs them to exist here.
  const observer = class { observe() {} unobserve() {} disconnect() {} };
  Object.assign(w, {
    ResizeObserver: observer, IntersectionObserver: observer,
    EventSource: class extends w.EventTarget { close() {} },
    CSS: { escape: value => String(value).replace(/[^a-zA-Z0-9_-]/g, char => `\\${char}`), supports: () => false },
    matchMedia: media => Object.assign(new w.EventTarget(), {
      media, matches: hover && /\(hover: hover\)/.test(media), addListener() {}, removeListener() {},
    }),
    // The server injects the site's name and links into each page.
    PortalSite: { apply() {} },
  });
  // The page reads its navigation entry while it starts, before a case could
  // stub one, as a browser's performance lists it; JSDOM's has no entry list.
  w.performance.getEntriesByType ??= () => [];
  let closed = false;
  // A closed page runs no more microtasks; jsdom cannot report their errors.
  w.queueMicrotask = callback => queueMicrotask(() => {
    if (closed) return;
    try { callback(); } catch (error) { errors.push(String(error?.stack || error)); }
  });
  w.fetch = async (input, init = {}) => {
    // A closed page gets no more answers.
    if (closed) return new Promise(() => {});
    const at = new URL(String(input), w.location.href);
    let body = init.body ?? null;
    try { body = typeof body === 'string' ? JSON.parse(body) : body; } catch { /* keep the raw body */ }
    requests.push({ method: init.method || 'GET', path: at.pathname, search: at.search, body });
    let result;
    if (at.pathname === '/api/instructions/execute') {
      // An instruction that throws fails as the server reports a failed instruction.
      try { result = { status: 'committed', result: instructions[body.instruction]?.(body.arguments) ?? {} }; }
      catch (error) { result = { status: 'failed', error: { code: error.code || 'instruction.failed', message: error.message } }; }
    } else {
      result = (typeof answers[at.pathname] === 'function' ? answers[at.pathname](at, body) : answers[at.pathname]) ?? {};
    }
    return new Response(JSON.stringify(result), { status: 200, headers: { 'Content-Type': 'application/json' } });
  };
  // The server publishes the resource route contract as a generated script.
  const routes = python('from management_portal.resources.portal import portal_route_script; print(portal_route_script().decode())');
  const context = dom.getInternalVMContext();
  const chatroomUrl = '/static/portal_chatroom_view.js';
  w.__PORTAL_FRONTEND__ = {modules: {chatroom: chatroomUrl}};
  const modules = new Map();
  const names = new Map();
  for (const file of workbenchModuleFiles().concat(entry).filter(file => file.endsWith('.mjs'))) {
    const {babelParse} = require('./babel_parse.cjs');
    for (const node of babelParse(read(file), file).program.body) {
      const binding = node.type === 'ImportDeclaration' && node.specifiers.find(item => item.type === 'ImportDefaultSpecifier');
      if (binding && binding.local.name.startsWith('PortalLineage')) names.set(path.basename(node.source.value), binding.local.name);
    }
  }
  function sourceFor(file) {
    if (file === '/static/portal_resource_routes.js') return routes;
    const source = read(file);
    const name = names.get(path.basename(file));
    if (!name) return source;
    const {babelParse} = require('./babel_parse.cjs');
    const node = babelParse(source, file).program.body.find(item => item.type === 'ExportDefaultDeclaration').declaration;
    return source.slice(0,node.start) + 'window.capturePart(' + JSON.stringify(name) + ','
      + source.slice(node.start,node.end) + ')' + source.slice(node.end);
  }
  function moduleFor(specifier, parent) {
    const url = new URL(specifier, parent?.identifier || w.location.href);
    const file = url.pathname;
    if (modules.has(file)) return modules.get(file);
    const module = file === chatroomUrl && chatroomModule
      ? new vm.SyntheticModule(['mount'], function () { this.setExport('mount', chatroomModule.mount); }, {context})
      : new vm.SourceTextModule(sourceFor(file), {context, identifier: url.href, importModuleDynamically: importModule});
    modules.set(file, module);
    return module;
  }
  const loads = new Map();
  async function importModule(specifier, parent) {
    const module = moduleFor(specifier, parent);
    if (!loads.has(module)) loads.set(module, (async () => {
      if (module.status === 'unlinked') await module.link(moduleFor);
      await module.evaluate();
      return module;
    })());
    return loads.get(module);
  }
  const parts = {};
  w.capturePart = (name, module) => {
    const factory = Object.keys(module).find(key => key.startsWith('create') && typeof module[key] === 'function');
    if (!factory) return module;
    return Object.freeze({...module, [factory]: dependencies => {
      const exports = module[factory](dependencies);
      parts[name] = {dependencies, exports};
      return exports;
    }});
  };
  for (const {file, module} of scripts) {
    if (file.startsWith('vendor/')) continue;
    if (module) await importModule('/static/' + file);
    else vm.runInContext(file === 'portal_resource_routes.js' ? routes : read(file), context,
      {filename: file, importModuleDynamically: importModule});
  }
  async function until(predicate, timeout = 8000) {
    const end = Date.now() + timeout;
    while (!predicate()) {
      if (Date.now() > end) throw new Error(`The page did not reach the expected state; requests: ${requests.slice(-12).map(r=>r.body?.instruction || r.path)}; errors: ${errors.join('\n')}`);
      await new Promise(resolve => setTimeout(resolve, 20));
    }
  }
  // The page releases its subscriptions on pagehide, as when a browser leaves it.
  async function close() {
    w.dispatchEvent(new w.Event('pagehide'));
    closed = true;
    await new Promise(resolve => setTimeout(resolve, 50));
    w.close();
  }
  return { window: w, document: w.document, requests, errors, parts, until, close, importFeatureModule: importModule };
}

module.exports = {
  STATIC, workbenchModuleFiles, workbenchSources, loadWorkbenchModule, createWorkbenchModule, findWorkbenchFunction,
  startWorkbenchPage,
};
