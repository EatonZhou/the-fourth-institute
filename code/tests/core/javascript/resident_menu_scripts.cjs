const fs = require('node:fs');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const {moduleFiles} = require('../../support/native_fixture_modules.cjs');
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

const routed = new WeakSet();
async function loadMenuScript(page, name) {
  const binding = exportsForFixture[name];
  if (!binding) return page.addScriptTag({path: staticPath(name + '.js')});
  const origin = new URL(page.url()).origin;
  const base = origin === 'null' ? 'http://menu.fixture.invalid' : origin;
  if (!routed.has(page)) {
    await page.route(base + '/static/**/*.mjs', route => route.fulfill({
      path: staticPath(new URL(route.request().url()).pathname),
      contentType: 'text/javascript',
      headers: {'Access-Control-Allow-Origin': '*'},
    }));
    routed.add(page);
  }
  await page.evaluate(async ({url, binding}) => {
    window[binding] = (await import(url)).default;
  }, {url: base + '/static/' + name + '.mjs', binding});
}

function residentMenuSource() {
  const root = path.dirname(staticPath('portal_resident_menu.mjs'));
  return moduleFiles(root, 'portal_resident_menu.mjs')
    .filter(file => file.startsWith('portal_resident_menu'))
    .map(file => fs.readFileSync(path.join(root, file), 'utf8')).join('\n');
}

module.exports = {loadMenuScript, residentMenuSource};
