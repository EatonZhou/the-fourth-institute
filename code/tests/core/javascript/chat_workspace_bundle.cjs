// The chat workspace as one classic script for JSDOM windows and fixture pages.
// The native entry runs first, in its own import order; then every module of
// its graph is also bound on `window` under the name its importer gives it, so
// a case can reach one part (for example PortalChatWorkspaceReadObserver)
// while the page keeps a single instance of each module.
const fs = require('node:fs');
const path = require('node:path');
const {parse} = require('@babel/parser');
const {moduleFiles, fixtureScript} = require('../../support/native_fixture_modules.cjs');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');

const STATIC = path.resolve(__dirname, '../../../management_portal/static');
const ENTRY = 'portal_chat_workspace.mjs';

function importedNames(staticRoot, entry) {
  const names = new Map();
  for (const file of moduleFiles(staticRoot, entry)) {
    if (!file.endsWith('.mjs')) continue;
    const program = parse(fs.readFileSync(path.join(staticRoot, file), 'utf8'), {sourceType: 'module'}).program;
    for (const node of program.body) {
      if (node.type !== 'ImportDeclaration' || !node.source.value.startsWith('./')) continue;
      const target = path.posix.join(path.posix.dirname(file), node.source.value);
      for (const spec of node.specifiers) {
        if (spec.type !== 'ImportDefaultSpecifier') continue;
        const known = names.get(spec.local.name);
        if (known && known !== target) throw new Error(`${spec.local.name} names both ${known} and ${target}`);
        names.set(spec.local.name, target);
      }
    }
  }
  return names;
}

// One bundle of `entry` (default: the chat workspace) with its parts on window.
function chatWorkspaceScript(staticRoot = STATIC, entry = ENTRY) {
  const {buildSync} = require('esbuild');
  const names = [...importedNames(staticRoot, entry)];
  const contents = [`import ${JSON.stringify('./' + entry)};`,
    ...names.map(([name, file]) => `import ${name} from ${JSON.stringify('./' + file)};`),
    ...names.map(([name]) => `window.${name} ??= ${name};`)].join('\n');
  const source = buildSync({stdin: {contents, resolveDir: staticRoot, sourcefile: 'chat_workspace_fixture.mjs', loader: 'js'},
    bundle: true, format: 'iife', write: false, external: ['/static/*']}).outputFiles[0].text;
  // A window without a module loader (JSDOM) may define window.fixtureImport
  // (see staticImports); elsewhere import() runs as written.
  return source.replace(/\bimport\((?=["']\/static\/)/g, '(window.fixtureImport ?? (url => import(url)))(');
}

// Give a JSDOM window the chat workspace's import() of a static native module:
// the module's bundle runs in the window, as a page would load it.
function staticImports(window) {
  const loaded = new Map();
  window.fixtureImport = async url => {
    if (!loaded.has(url)) {
      window.eval(fixtureScript(staticPath(url)));
      loaded.set(url, window.fixtureModule);
    }
    return loaded.get(url);
  };
}

// A fixture page's script by static name: classic files as they are, native
// entries as one classic bundle each, so pages keep their script order.
const pageScripts = new Map();
function pageScript(name) {
  if (!pageScripts.has(name)) pageScripts.set(name, name === ENTRY ? chatWorkspaceScript() : fixtureScript(staticPath(name)));
  return pageScripts.get(name);
}

module.exports = {STATIC, ENTRY, chatWorkspaceScript, pageScript, staticImports};
