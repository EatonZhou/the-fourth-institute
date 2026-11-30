'use strict';
const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");


const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

async function main() {
  const templateFile = path.resolve(__dirname, '../../../../management_portal/features/backup/templates/resource_backup.html');
  const dom = new JSDOM(fs.readFileSync(templateFile, 'utf8'), {
    url: 'https://backup.fixture.invalid/', runScripts: 'outside-only',
  });
  const { window } = dom;
  window.PortalCompatibility = { identifier: name => `portal-${name}` };
  const template = (parts, ...values) => parts.reduce((out, part, i) => out + part + (values[i] ?? ''), '');
  window.PortalI18n = { t: text => text, html: template, text: template };
  window.PortalUIPrimitives = {
    escapeHtml(value) {
      const element = window.document.createElement('div');
      element.textContent = String(value ?? '');
      return element.innerHTML.replace(/"/g, '&quot;');
    },
    renderAsyncState() {},
    asyncStateHtml: () => '<div class="fixtureEmptyState"></div>',
    statusHtml: () => '<span class="fixtureStatus"></span>',
  };
  window.PortalUI = {
    createDialogController: () => ({ close() {} }),
    loadCurrentUser: () => Promise.resolve({ id: 'fixture' }),
    formatBytes: value => String(value ?? '—'),
    formatDateTime: value => String(value ?? ''),
  };
  let refresh;
  window.PortalRefreshCoordinator = {
    createSharedFetcher: () => ({}),
    create(options) {
      refresh = options.apply;
      return { start() {}, stop() {}, destroy() {}, refresh: () => Promise.resolve() };
    },
  };
  const source = path.resolve(__dirname, '../../../../management_portal/features/backup/static/resource_backup.js');
  try {
    window.eval(fs.readFileSync(source, 'utf8'));
    await Promise.resolve();
    const overview = {
      health: { status: 'healthy' }, target: {},
      policy: { profiles: [], retention: {}, verification: {} },
      coverage: [], warnings: [], recent_runs: [],
      permissions: { can_run: false, can_verify: false },
    };
    assert.doesNotMatch(fs.readFileSync(source, 'utf8'), /StartResourceBackup|\/api\/resource-backup\/(runs|verifications)/);
    const link = () => window.document.querySelector('.resourceBackupRestore a');
    refresh({ ...overview, restore_guide: { resource_id: '', url: '' } });
    assert.equal(link(), null, 'unconfigured guide must not navigate to the current page');
    for (const id of ['Critical', 'Verify', 'Run']) {
      assert.equal(window.document.getElementById('resourceBackup' + id), null);
    }
    assert.ok(window.document.getElementById('resourceBackupRefresh'));
    refresh({ ...overview, policy:{...overview.policy, profiles:[{id:'old', next_run_at:'2099-12-31T00:00:00Z'}]},
      permissions:{can_run:true, can_verify:true}, restore_guide:{url:''} });
    assert.doesNotMatch(window.document.body.textContent, /2099|下次自动同步|条自动策略生效/);
    assert.equal(window.document.querySelector('#resourceBackupRun, #resourceBackupCritical, #resourceBackupVerify'), null);

    const url = '/resource/knowledge?item=info_777777777777';
    refresh({ ...overview, restore_guide: { resource_id: 'info_777777777777', url } });
    assert.equal(link().getAttribute('href'), url);
    assert.equal(link().textContent.trim(), '打开恢复指南');

    refresh({ ...overview, restore_guide: { resource_id: '', url: '' } });
    assert.equal(link(), null, 'refresh removes a previously configured link');
    assert.match(window.document.querySelector('.resourceBackupRestore').textContent, /Backup Center/);
    window.__PORTAL_LANGUAGE__ = 'en';
    window.__PORTAL_TRANSLATIONS__ = {
      ...JSON.parse(fs.readFileSync(fixtureStaticPath('portal_translations.json'), 'utf8')),
      ...JSON.parse(fs.readFileSync(path.join(path.dirname(source), '../translations.json'), 'utf8')),
    };
    for (const file of ['portal_text.js', 'portal_i18n.js']) {
      window.eval(fs.readFileSync(fixtureStaticPath(file), 'utf8'));
    }
    refresh({ ...overview,
      restore_guide: { resource_id: '', url: '' },
      health: { status: 'healthy', label: '备份健康', summary: '关键状态和 Resource 内容都有可用恢复点。' },
      target: { label: '加密 Restic 仓库', name: 'Internal repository name' },
      policy: { ...overview.policy, profiles: [{ id: 'custom', label: '用户配置的策略', description: '用户说明', status: 'healthy' }] },
      recent_runs: [{ run_id: 'fixture-run', profile_label: '仓库校验', summary: '校验已完成', status: 'completed' }],
    });
    const rendered = window.document.getElementById('resourceBackupContent').textContent;
    assert.match(rendered, /Backup health/);
    assert.match(rendered, /Recovery points are available/);
    assert.match(rendered, /Encrypted Restic repository/);
    assert.match(rendered, /Repository verification/);
    assert.match(rendered, /Verification complete/);
    assert.match(rendered, /用户配置的策略/);
    assert.match(rendered, /用户说明/);
    console.log('actual backup renderer: history and guide retained; manual controls absent even with stale permissions and schedule');
  } finally {
    window.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
