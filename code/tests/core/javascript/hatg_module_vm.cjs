const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const fs = require('node:fs');
const path = require('node:path');
const { babelParse, traverse } = require("./babel_parse.cjs");

const staticRoot = path.resolve(__dirname, '../../../management_portal/static');
const scripts = new Map();

// Existing VM unit fixtures inject dependencies through their isolated window.
// Real browser tests exercise native linking and import identity.
function vmScript(file) {
  if (scripts.has(file)) return scripts.get(file);
  const source = fs.readFileSync(fixtureStaticPath(file), 'utf8');
  const ast = babelParse(source, file);
  const exported = ast.program.body.find(node => node.type === 'ExportNamedDeclaration'
    && node.declaration?.type === 'VariableDeclaration');
  if (!exported) return source;
  const {id, init} = exported.declaration.declarations[0];
  const body = init.callee.body;
  const factoryReturn = body.body.at(-1);
  if (factoryReturn.type !== 'ReturnStatement') throw new Error(`${file} does not return its factory API`);
  const edits = [[factoryReturn.start, factoryReturn.argument.start, `window.${id.name} = `]];
  traverse(ast, {
    ImportSpecifier(path) {
      const name = path.node.local.name;
      const fixtureName = name === 'graphGeometry' ? 'PortalGraphGeometry' : name;
      for (const reference of path.scope.getBinding(name).referencePaths) {
        if (reference.parent.type === 'ExportSpecifier' || reference.node.start < body.start) continue;
        const prefix = reference.parent.shorthand ? `${name}: ` : '';
        edits.push([reference.node.start, reference.node.end, `${prefix}window.${fixtureName}`]);
      }
    },
  });
  let text = source.slice(body.start + 1, body.end - 1);
  for (const [start, end, replacement] of edits.sort((a, b) => b[0] - a[0])) {
    text = text.slice(0, start - body.start - 1) + replacement + text.slice(end - body.start - 1);
  }
  const jsonDependency = ast.program.body.some(node => node.type === 'ImportDeclaration' && node.source.value.endsWith('/portal_json.mjs'));
  const prelude = jsonDependency ? fs.readFileSync(fixtureStaticPath('portal_json.js'), 'utf8') : '';
  const script = `${prelude}\n(() => {"use strict";${text}})();`;
  scripts.set(file, script);
  return script;
}

module.exports = { vmScript };
