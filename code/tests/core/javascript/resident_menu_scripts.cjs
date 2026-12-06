const fs = require('node:fs');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const {moduleFiles} = require('../../support/native_fixture_modules.cjs');
const {parse} = require('@babel/parser');
const path = require('node:path');

const exportsForFixture = {
  chat_workspace_family_status: 'PortalChatWorkspaceFamilyStatus',
  chat_workspace_harness_panel: 'PortalChatWorkspaceHarnessPanel',
  chat_workspace_runtime_settings: 'PortalChatWorkspaceRuntimeSettings',
  lineage_element_fields: 'PortalLineageElementFields',
  lineage_program: 'PortalLineageProgram',
  portal_detail_surface: 'PortalDetailSurface',
  portal_json: 'PortalJSON',
  portal_resident_avatar: 'PortalResidentAvatar',
  portal_resident_menu: 'PortalResidentMenu',
};

// The modules an entry imports, each with the name its importer gives the
// default export. Cases address the parts (PortalResidentMenuRuntime, ...)
// by those names, as the page's own modules do.
function importedBindings(name) {
  const root = path.dirname(staticPath(name + '.mjs')), bindings = [];
  for (const file of moduleFiles(root, name + '.mjs')) {
    const program = parse(fs.readFileSync(path.join(root, file), 'utf8'), {sourceType: 'module'}).program;
    for (const node of program.body) {
      if (node.type !== 'ImportDeclaration' || !node.source.value.startsWith('./')) continue;
      const local = node.specifiers.find(spec => spec.type === 'ImportDefaultSpecifier')?.local.name;
      if (local) bindings.push({file: path.posix.join(path.posix.dirname(file), node.source.value), local});
    }
  }
  return bindings;
}

// Per page: the classic files that loaded entries import. The page's module
// loader fetches every `.mjs` file and these; other requests stay with the
// case's own routes.
const routed = new WeakMap();
async function loadMenuScript(page, name) {
  const binding = exportsForFixture[name];
  if (!binding) return page.addScriptTag({path: staticPath(name + '.js')});
  const origin = new URL(page.url()).origin;
  const base = origin === 'null' ? 'http://menu.fixture.invalid' : origin;
  if (!routed.has(page)) {
    const imported = new Set();
    routed.set(page, imported);
    await page.route(base + '/static/**', route => {
      const pathname = new URL(route.request().url()).pathname;
      if (!pathname.endsWith('.mjs') && !imported.has(pathname)) return route.fallback();
      return route.fulfill({
        path: staticPath(pathname),
        contentType: 'text/javascript',
        headers: {'Access-Control-Allow-Origin': '*'},
      });
    });
  }
  const root = path.dirname(staticPath(name + '.mjs'));
  for (const file of moduleFiles(root, name + '.mjs')) if (file.endsWith('.js')) routed.get(page).add('/static/' + file);
  await page.evaluate(async ({url, binding, parts}) => {
    window[binding] = (await import(url)).default;
    // Already evaluated by the entry's import; this only reads each instance.
    for (const part of parts) window[part.local] ??= (await import(part.url)).default;
  }, {url: base + '/static/' + name + '.mjs', binding,
    parts: importedBindings(name).map(part => ({url: base + '/static/' + part.file, local: part.local}))});
}

function residentMenuSource() {
  const root = path.dirname(staticPath('portal_resident_menu.mjs'));
  return moduleFiles(root, 'portal_resident_menu.mjs')
    .filter(file => file.startsWith('portal_resident_menu'))
    .map(file => fs.readFileSync(path.join(root, file), 'utf8')).join('\n');
}

module.exports = {loadMenuScript, residentMenuSource};
