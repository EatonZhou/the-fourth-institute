const {test} = require('node:test');
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const {nativeScript} = require('../../support/native_fixture_modules.cjs');

test('Family settings keep member management and delegate quota choices to individual Residents', () => {
  const dom = new JSDOM('<section id="nodeMenuFamilySettings"></section>', {runScripts:'outside-only'});
  const w = dom.window;
  try {
    const root = w.document.querySelector('section');
    w.PortalI18n = {html:(parts, ...values) => String.raw({raw:parts}, ...values)};
    // The Family part imports the shared menu frame.
    w.eval(nativeScript(staticPath('portal_resident_menu_family.mjs'), 'PortalResidentMenuFamily'));
    let mounts = 0, releases = 0;
    w.PortalChatWorkspace = {mountFamilyStatus(id, host) {
      assert.equal(id, 'resident_facade');
      assert.equal(host, root.querySelector('[data-family-members]'));
      mounts++;
      return {destroy() { releases++; }};
    }};
    const context = {residentId:'resident_facade'};
    const module = w.PortalResidentMenuFamily;
    const deps = Object.fromEntries(module.dependencies.map(name => [name, assert.fail]));
    const settings = module.createFamily({...deps, $id:id => w.document.getElementById(id), menuState:{nodeMenuContext:context}});
    settings.renderFamilySettings(context);
    settings.renderFamilySettings(context);
    assert.equal(mounts, 1);
    assert.ok(root.querySelector('[data-family-add]'));
    assert.ok(root.querySelector('[data-family-members]'));
    assert.equal(root.querySelector('[data-family-auto-migrate], [data-family-priority]'), null);
    settings.disposeFamilySettings();
    assert.equal(releases, 1);
    assert.equal(root.childElementCount, 0);
  } finally { w.close(); }
});
