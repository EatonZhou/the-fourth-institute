const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const fs = require('node:fs');
const path = require('node:path');
const { babelParse, traverse } = require("./babel_parse.cjs");

const staticRoot = path.resolve(__dirname, '../../../management_portal/static');
const scripts = new Map();
const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
// The window names the HATG runtime and its page scripts read for native modules.
const fixtureBindings = {
  'portal_json.mjs': 'PortalJSON',
  'lineage_program.mjs': 'PortalLineageProgram',
  'template_store.mjs': 'PortalTemplateStore',
  'lineage_element_fields.mjs': 'PortalLineageElementFields',
  'portal_code_editor.mjs': 'PortalCodeEditor',
  'lineage_primitive_inspector.mjs': 'PortalLineagePrimitiveInspector',
  'lineage_invocation_inspector.mjs': 'PortalLineageInvocationInspector',
  'portal_detail_surface.mjs': 'PortalDetailSurface',
  'portal_resident_menu_memory.mjs': 'PortalResidentMenuMemory',
  'portal_script_runs.mjs': 'PortalScriptRuns',
  'lineage_workbench_controller.mjs': 'PortalLineageWorkbenchController',
  'portal_resident_discovery_service.mjs': 'PortalResidentDiscoveryService',
};

// Native modules whose relative imports lead back to them through an absolute
// /static/ import. A bundle cannot hold that cycle, so their imports read the
// window bindings the page's other scripts register, as in the browser.
const windowLinked = new Set(['template_store.mjs']);

function windowLinkedScript(file, binding) {
  const source = fs.readFileSync(fixtureStaticPath(file), 'utf8');
  const ast = babelParse(source, file);
  const edits = [];
  for (const node of ast.program.body) {
    if (node.type === 'ImportDeclaration') {
      const names = node.specifiers.map(specifier => specifier.local.name);
      edits.push([node.start, node.end, names.map(name => `const ${name} = window.${name};`).join('')]);
    } else if (node.type === 'ExportDefaultDeclaration') {
      edits.push([node.start, node.declaration.start, `window.${binding} ??= `]);
    }
  }
  let text = source;
  for (const [from, to, replacement] of edits.sort((a, b) => b[0] - a[0])) {
    text = text.slice(0, from) + replacement + text.slice(to);
  }
  return `(() => {${text}\n})();`;
}

// Existing VM unit fixtures inject dependencies through their isolated window.
// Real browser tests exercise native linking and import identity.
function vmScript(file) {
  if (scripts.has(file)) return scripts.get(file);
  if (windowLinked.has(file)) {
    const script = windowLinkedScript(file, fixtureBindings[file]);
    scripts.set(file, script);
    return script;
  }
  if (file.endsWith('.mjs')) {
    const bundle = fixtureScript(fixtureStaticPath(file));
    const binding = fixtureBindings[file];
    const script = binding ? bundle + '\nwindow.' + binding + ' = fixtureModule.default;' : bundle;
    scripts.set(file, script);
    return script;
  }
  const source = fs.readFileSync(fixtureStaticPath(file), 'utf8');
  const ast = babelParse(source, file);
  const exported = ast.program.body.find(node => node.type === 'ExportNamedDeclaration'
    && node.declaration?.type === 'VariableDeclaration');
  const edits = [];
  let start = 0, end = source.length;
  if (exported) {
    const {id, init} = exported.declaration.declarations[0];
    const body = init.callee.body;
    const factoryReturn = body.body.at(-1);
    if (factoryReturn.type !== 'ReturnStatement') throw new Error(`${file} does not return its factory API`);
    start = body.start + 1;
    end = body.end - 1;
    edits.push([factoryReturn.start, factoryReturn.argument.start, `window.${id.name} = `]);
  } else {
    const functions = ast.program.body.filter(node => node.type === 'ExportNamedDeclaration'
      && node.declaration?.type === 'FunctionDeclaration');
    if (!functions.length) return source;
    for (const node of ast.program.body.filter(node => node.type === 'ImportDeclaration')) {
      edits.push([node.start, node.end, '']);
    }
    for (const node of functions) edits.push([node.start, node.declaration.start, '']);
    const names = functions.map(node => node.declaration.id.name);
    edits.push([end, end, `\nObject.assign(window, {${names.join(',')}});`]);
  }
  traverse(ast, {
    ImportSpecifier(path) {
      const name = path.node.local.name;
      const fixtureName = name === 'graphGeometry' ? 'PortalGraphGeometry' : name;
      for (const reference of path.scope.getBinding(name).referencePaths) {
        if (reference.parent.type === 'ExportSpecifier' || reference.node.start < start) continue;
        const prefix = reference.parent.shorthand ? `${name}: ` : '';
        edits.push([reference.node.start, reference.node.end, `${prefix}window.${fixtureName}`]);
      }
    },
  });
  let text = source.slice(start, end);
  for (const [from, to, replacement] of edits.sort((a, b) => b[0] - a[0])) {
    text = text.slice(0, from - start) + replacement + text.slice(to - start);
  }
  const jsonDependency = ast.program.body.some(node => node.type === 'ImportDeclaration' && node.source.value.endsWith('/portal_json.mjs'));
  const prelude = jsonDependency ? vmScript('portal_json.mjs') : '';
  const script = `${prelude}\n(() => {"use strict";${text}})();`;
  scripts.set(file, script);
  return script;
}

module.exports = { vmScript };
