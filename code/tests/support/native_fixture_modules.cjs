// Keep native graph traversal for source-inspection cases separate from browser loading.
const fs = require('node:fs');
const path = require('node:path');
const {parse} = require('@babel/parser');

function moduleFiles(root, entry) {
  const visited = new Set();
  const files = [];
  function visit(name) {
    if (visited.has(name)) return;
    visited.add(name);
    const source = path.join(root, name);
    if (name.endsWith('.mjs')) {
      const program = parse(fs.readFileSync(source, 'utf8'), {sourceType: 'module'}).program;
      for (const node of program.body) {
        if (node.type === 'ImportDeclaration' && node.source.value.startsWith('./')) {
          visit(path.posix.join(path.posix.dirname(name), node.source.value));
        }
      }
    }
    files.push(name);
  }
  visit(entry);
  return files;
}

// JSDOM's outside-only mode has a synchronous script evaluator. Bundle a native entry
// in memory when a case needs to execute it in that isolated DOM.
function fixtureScript(file) {
  if (!file.endsWith('.mjs')) return fs.readFileSync(file, 'utf8');
  const {buildSync} = require('esbuild');
  return buildSync({entryPoints: [file], bundle: true, format: 'iife', write: false,
    external: ['/static/*'], globalName: 'fixtureModule'}).outputFiles[0].text;
}

// A classic script for a case that evaluates a native module in a JSDOM window
// or a test page. With `name`, the module's default export is also bound to
// that window property for classic page scripts and the case, unless the
// module (or the case, with a stub) already set it.
function nativeScript(file, name = '') {
  const source = fixtureScript(file);
  if (!name) return source;
  return `${source}\nwindow[${JSON.stringify(name)}] ??= fixtureModule.default;\n`;
}

function scriptTag(name) {
  return `<script ${name.endsWith('.mjs') ? 'type="module"' : 'defer'} src="/static/${name}"></script>`;
}

module.exports = {moduleFiles, fixtureScript, nativeScript, scriptTag};
