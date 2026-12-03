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
    statusHtml: (_, {label, tone}) => `<span class="fixtureStatus" data-tone="${tone}">${label}</span>`,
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

    refresh({ ...overview, restore_guide: {}, daily_dump: {
      local: {status: 'stale', last_success_at: '2026-07-28T07:59:59Z'},
      cloud: {status: 'missing', last_success_at: ''},
    }, daily_files: {local: {status: 'healthy', last_success_at: '2026-07-30T06:00:00Z'},
      cloud: {status: 'stale', last_success_at: '2026-07-26T05:00:00Z'}} });
    const metrics = [...window.document.querySelectorAll('.resourceBackupPanel .resourceBackupHeroMetric')];
    assert.equal(metrics.length, 4);
    assert.match(metrics[2].closest("section").querySelector("h2").textContent, /每日文件备份/);
    assert.match(metrics[2].textContent, /2026-07-30T06:00:00Z/);
    assert.equal(metrics[2].querySelector('[data-tone="warning"]'), null);
    assert.equal(metrics[3].querySelector('[data-tone="warning"]').textContent, '已超过两天');
    assert.match(metrics[0].textContent, /本地最近成功[\s\S]*2026-07-28T07:59:59Z/);
    assert.equal(metrics[0].querySelector('[data-tone="warning"]').textContent, '已超过两天');
    assert.equal(metrics[1].querySelector('[data-tone="warning"]').textContent, '缺少成功记录');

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
    const locations = ["/fixture/primary & <em>disk</em>", "/fixture/secondary"];
    const warning = "已配置的本机备份位置：" + locations.join(", ") + "。";
    refresh({ ...overview, restore_guide: {url: ""}, target_locations: locations, warnings: [
      { title: "本机副本的保护范围", message: warning + "本机副本可用于快速恢复；整机或磁盘损坏时需要异地副本。" },
      { title: "大模型与数据集未纳入", message: warning + "未纳入的大模型与数据集需要另一块磁盘或对象存储。" },
    ] });
    const panel = window.document.getElementById("resourceBackupContent");
    const messages = [...panel.querySelectorAll(".resourceBackupWarning p")].map(node => node.textContent);
    assert.equal(messages.length, 2);
    for (const msg of messages) assert.ok(msg.startsWith("Configured local backup locations: " + locations.join(", ") + "."));
    assert.match(messages[1], /Excluded models and datasets/);
    assert.match(panel.textContent, /Local backup locations/);
    assert.equal(panel.querySelector("em"), null);
    refresh({ ...overview, target_locations: [], restore_guide: {url: ""} });
    assert.match(panel.textContent, /No local path specified/);
    assert.ok(!panel.textContent.includes(locations[0]));
    console.log('actual backup renderer: history and guide retained; manual controls absent even with stale permissions and schedule');
  } finally {
    window.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
