const {test} = require('node:test');
const assert = require('node:assert/strict');
const {JSDOM} = require('jsdom');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');
const {nativeScript} = require('../../support/native_fixture_modules.cjs');

test('Family identity mounts member management without runtime editing', () => {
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
    assert.equal(root.querySelector('[data-family-bulk-account-switch]'), null);
    assert.equal(root.querySelector('[data-family-auto-migrate], [data-family-priority]'), null);
    settings.disposeFamilySettings();
    assert.equal(releases, 1);
    assert.equal(root.childElementCount, 0);
  } finally { w.close(); }
});

test('batch scope resolves nested Family roles once and reports partial updates', async () => {
  const dom = new JSDOM('<div id="family"></div><div id="lineage"></div>', {runScripts:'outside-only'});
  const w = dom.window;
  try {
    const ids = ['facade', 'router', 'steward', 'worker', 'sub', 'subrouter', 'subworker', 'outside', 'readonly'];
    const lineage = {
      nodes: ids.map(id => ({id: `resident_${id}`, title: id})),
      function_blocks: [
        {family: {facade: 'resident_facade', router: 'resident_router', steward: 'resident_steward',
          members: ['resident_worker', 'resident_sub']}},
        {family: {facade: 'resident_sub', router: 'resident_subrouter', members: ['resident_subworker']}},
      ],
    };
    let seq = 0;
    const writes = [];
    w.PortalI18n = {html:String.raw, text:String.raw, t:text => text};
    w.PortalUIPrimitives = {randomUUID:() => String(++seq), escapeHtml: String};
    const settings = new Map(ids.map(id => [`resident_${id}`, {
      auto_switch_on_quota: id === 'worker', emergency_switch_on_quota: true,
    }]));
    w.PortalInstructionClient = {async execute(name, args) {
      if (name === 'GetLineage') {
        assert.equal(args.lineage_id, 'lineage_target');
        return {lineage};
      }
      const id = args.resident_id;
      if (name === 'GetResidentSettings') return {
        runtime_settings_resident_id: id, runtime_settings_revision: `revision:${id}`,
        allows: {UpdateResidentSettings: id !== 'resident_readonly'},
        settings: {...settings.get(id)},
      };
      assert.equal(name, 'UpdateResidentSettings');
      assert.equal(args.expected_revision, `revision:${id}`);
      writes.push({id, changes: {...args.changes}});
      if (id === 'resident_steward') throw new Error('无权修改');
      Object.assign(settings.get(id), args.changes);
      return {};
    }};
    w.eval(nativeScript(staticPath('portal_bulk_account_switch.mjs'), 'mountBulkAccountSwitch'));
    const apply = async (host, field, value, member) => {
      const form = host.querySelector('form');
      const button = form.querySelector('button');
      await new Promise(resolve => setImmediate(resolve));
      if (member) {
        const checkbox = host.querySelector(`[data-resident="${member}"] [data-select]`);
        checkbox.click();
      } else {
        assert.ok([...host.querySelectorAll('[data-select]')].every(checkbox => !checkbox.checked));
      }
      form.elements.namedItem(field).value = value;
      form.elements.namedItem(field).dispatchEvent(new w.Event('change', {bubbles:true}));
      assert.equal(button.disabled, false);
      assert.equal(button.textContent, member ? '应用到所选成员' : '应用到全部可编辑成员');
      button.click();
      await new Promise(resolve => setImmediate(resolve));
      return host.querySelector('[role=status]').textContent;
    };
    const family = w.document.querySelector('#family');
    w.mountBulkAccountSwitch(family, {lineageId:'lineage_target', familyFacadeId:'resident_facade'});
    assert.match(await apply(family, 'auto_switch_on_quota', 'on'), /已更新 3 位，1 位原设置已符合，1 位未确认更新/);
    assert.match(family.querySelector('li').textContent, /steward：无权修改/);
    assert.deepEqual(writes.map(entry => entry.id), ['resident_router', 'resident_steward', 'resident_subrouter', 'resident_subworker']);
    assert.ok(writes.every(entry => Object.keys(entry.changes).join() === 'auto_switch_on_quota'));
    writes.length = 0;
    const all = w.document.querySelector('#lineage');
    w.mountBulkAccountSwitch(all, {lineageId:'lineage_target'});
    assert.match(await apply(all, 'emergency_switch_on_quota', 'off'), /已更新 5 位，0 位原设置已符合，1 位未确认更新/);
    assert.deepEqual(writes.map(entry => entry.id), ['resident_router', 'resident_steward', 'resident_worker',
      'resident_subrouter', 'resident_subworker', 'resident_outside']);
    assert.ok(writes.every(entry => Object.keys(entry.changes).join() === 'emergency_switch_on_quota'
      && entry.changes.emergency_switch_on_quota === false));
    writes.length = 0;
    assert.match(await apply(all, 'emergency_switch_on_quota', 'on', 'resident_outside'), /共 1 位，已更新 1 位/);
    assert.deepEqual(writes, [{id:'resident_outside', changes:{emergency_switch_on_quota:true}}]);
  } finally { w.close(); }
});
