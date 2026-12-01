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
function moduleName(file) {
  const native = fixtureStaticPath(file.replace(/\.js$/, '.mjs'));
  return fs.existsSync(native) && fs.readFileSync(native, 'utf8').match(/^\/\/ @classic (\w+)$/m)?.[1];
}
const nativeFiles = JSON.parse(fs.readFileSync(path.join(PORTAL, 'script_groups.json'), 'utf8'))['lineage-workbench']
  .map(source => path.basename(source));

function modulePartFiles(file, visited = new Set()) {
  const source = read(file.replace(/\.js$/, '.mjs'));
  const peers = [...source.matchAll(/^import [A-Za-z_$][\w$]* from "\.\/([a-z_]+)\.mjs";$/gm)]
    .map(match => match[1] + '.js');
  const files = [];
  for (const peer of peers) {
    if (visited.has(peer)) continue;
    visited.add(peer);
    files.push(...modulePartFiles(peer, visited), peer);
  }
  return files;
}

function workbenchModuleFiles() {
  return nativeFiles.filter(file => file !== 'lineage_workbench.js');
}

// The workbench and its module scripts, by file name.
function workbenchSources() {
  return Object.fromEntries(['lineage_workbench.js', ...workbenchModuleFiles()].map(file => [file, read(file)]));
}

// Run a module script, after the part scripts it creates its parts from, with
// `window` as their global object and return what the module script registers.
function loadWorkbenchModule(file, window = {}) {
  const name = moduleName(file);
  const context = vm.createContext({ window });
  for (const script of [...modulePartFiles(file), file]) vm.runInContext(read(script), context, { filename: script });
  return window[name];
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
function startWorkbenchPage({ answers = {}, instructions = {}, url = 'https://portal.fixture.invalid/lineage', hover = false, chatroomModule } = {}) {
  const { JSDOM, VirtualConsole } = require('jsdom');
  const { execFileSync } = require('node:child_process');
  const python = code => execFileSync(process.env.TFI_TEST_PYTHON || 'python3', ['-c', code],
    { cwd: path.dirname(PORTAL), encoding: 'utf8' });
  // lineage.html as the server sends it, with its script groups expanded.
  let html = python('import sys; from management_portal.web import script_groups; '
    + 'sys.stdout.write(script_groups.expand_document(open("management_portal/web/templates/lineage.html", encoding="utf-8").read()))');
  // JSDOM has no HTML module-script execution. Legacy DOM-only suites
  // exercise the classic files generated from the same entry closure.
  const loaded = new Set();
  const scripts = [];
  function visit(file) {
    if (loaded.has(file)) return;
    loaded.add(file);
    if (file.endsWith('.mjs')) {
      const source = read(file);
      const { babelParse } = require('./babel_parse.cjs');
      for (const node of babelParse(source, file).program.body) {
        if (node.type === 'ImportDeclaration') visit(path.posix.join(path.posix.dirname(file), node.source.value));
      }
      if (!/^\/\/ @classic\b/m.test(source)) return;
      file = file.replace(/\.mjs$/, '.js');
      if (loaded.has(file)) return;
      loaded.add(file);
    }
    scripts.push(file);
  }
  for (const [, file] of html.matchAll(/<script\b[^>]*\bsrc="\/static\/([^"]+)"/g)) visit(file);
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
  function moduleFor(specifier, parent) {
    const url = new URL(specifier, parent?.identifier || w.location.href);
    const file = url.pathname;
    if (modules.has(file)) return modules.get(file);
    const module = file === chatroomUrl && chatroomModule
      ? new vm.SyntheticModule(['mount'], function () { this.setExport('mount', chatroomModule.mount); }, {context})
      : new vm.SourceTextModule(file === '/static/portal_resource_routes.js' ? routes : read(file), {context, identifier: url.href, importModuleDynamically: importModule});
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
  const partFiles = new Set(workbenchModuleFiles());
  const parts = {};
  for (const file of scripts) {
    if (file.startsWith('vendor/')) continue;
    try {
      vm.runInContext(file === 'portal_resource_routes.js' ? routes : read(file), context,
        {filename: file, importModuleDynamically: importModule});
    }
    catch (error) { throw new Error(`Loading ${file}`, { cause: error }); }
    if (!partFiles.has(file)) continue;
    const name = moduleName(file);
    if (!name) continue;
    const module = w[name];
    const factory = Object.keys(module).find(key => key.startsWith('create') && typeof module[key] === 'function');
    if (!factory) continue;
    w[name] = Object.freeze({ ...module, [factory]: dependencies => {
      const exports = module[factory](dependencies);
      parts[name] = { dependencies, exports };
      return exports;
    } });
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
