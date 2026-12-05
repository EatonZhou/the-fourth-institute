'use strict';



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
    const overview = { generated_at: '2026-07-30T12:00:00Z' };
    const link = () => window.document.querySelector('.resourceBackupRestore a');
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
  } finally {
    window.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
