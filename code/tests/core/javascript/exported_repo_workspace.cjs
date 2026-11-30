// Real Repo page/controller and HTTP backend; only the surrounding Portal shell
// is stubbed. Target LAN/authenticated full-page acceptance remains separate.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const root = path.resolve(__dirname, '../../..');

(async () => {
  const [base, repoId, gitId] = process.argv.slice(2);
  const browser = await chromium.launch({headless: true});
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(8000);
    const errors = [], requests = [];
    page.on('pageerror', error => {errors.push(error.message); console.error('Page error:', error.message);});
    page.on('request', request => requests.push(new URL(request.url()).pathname));
    await page.addInitScript(() => {
      const tag = (parts, ...values) => parts.reduce((out, part, i) => out + part + (values[i] ?? ''), '');
      const noop = () => {};
      const history = method => patch => {
        const url = new URL(location.href);
        for (const [key, value] of Object.entries(patch)) value ? url.searchParams.set(key, value) : url.searchParams.delete(key);
        window.history[method]({}, '', url);
      };
      window.PortalI18n = {html: tag, text: tag, t: String, markup: String};
      window.PortalCompatibility = {identifier: name => `repo-fixture:${name}`};
      window.PortalResourceDetail = {
        createDetailHistory: () => ({push: history('pushState'), replace: history('replaceState')}),
        createGuest: () => ({setResource: noop, ready: noop, failed: noop, changed: noop}),
      };
      window.PortalComponentRecovery = {create: ({onReady}) => ({run: onReady, guard: fn => fn(), isUnavailable: () => false})};
      window.PortalFormControls = {
        bindFilterDropdown: () => ({open: noop, close: noop}),
        bindFilterSummary: () => ({sync: noop}),
      };
      const requestJson = async (url, options = {}) => {
        const response = await fetch(url, options); const data = await response.json();
        if (!response.ok) throw Error(data.error || `HTTP ${response.status}`);
        return data;
      };
      window.PortalAPI = {get: requestJson, abortRequest: (controller, reason) => controller?.abort(reason), post: (url, data) => requestJson(url, {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(data),
      })};
      window.PortalUI = {
        createDialogController: () => ({open: noop, close: noop}), toast: noop,
        formatDateTime: value => String(value || ''), formatBytes: value => String(value || 0),
      };
      window.PortalPreviewContract = {normalizeKind: ({path}) => /\.md$/.test(path) ? 'markdown' : 'text'};
      window.PortalWorkbench = {
        model: {split: noop, stack: noop}, create: () => ({destroy: noop}),
        createPanel: (_kind, {root}) => ({destroy: noop, setDocument: async doc => {root.textContent = doc.content;}}),
      };
      window.MD = {registerImagePathResolver: noop, render: String};
    });
    const repoPage = fs.readFileSync(path.join(root, 'management_portal/features/repo/templates/repo_workspace.html'), 'utf8');
    // The Repo page's own scripts (its parts, then the root) in page order.
    const repoScripts = [...repoPage.matchAll(/<script src="\/static\/(repo_workspace[a-z_]*\.js)"/g)]
      .map(match => `<script src="/static/${match[1]}"></script>`).join('');
    // Repo popovers use the shared overlay owner from their initial mount.
    const shellScripts = ['portal_ui_primitives.js', 'portal_overlay.js']
      .map(file => `<script src="/static/${file}"></script>`).join('');
    const html = repoPage.replace(/<script\b[^>]*>[\s\S]*?<\/script>/gi, '').replace('</body>', `${shellScripts}${repoScripts}</body>`);
    await page.route('**/resource/repo?*', route => route.fulfill({contentType: 'text/html', body: html}));
    const workspace = page.locator('#repoWorkspace');
    // A stale Git-only deep link must switch to source before any detail fetch.
    for (const tab of ['commits', 'branches', 'changes', 'settings']) {
      await page.goto(`${base}/resource/repo?item=${repoId}&tab=${tab}`);
      await workspace.locator('[data-open-directory="architecture"]').waitFor().catch(async error => {
        console.error('Workspace:', await workspace.innerHTML()); throw error;
      });
      // Both source browsing and the development workbench support exported
      // trees. Git-only navigation must still be absent.
      assert.deepEqual(await workspace.locator('[data-repo-tab]').evaluateAll(
        tabs => tabs.map(tab => tab.dataset.repoTab)), ['code', 'develop']);
      assert.equal(await workspace.locator('[data-repo-tab="code"]').getAttribute('aria-selected'), 'true');
      assert.equal(await workspace.locator('[data-repo-sync], [data-repo-discard], #repoBranchPicker, [data-repo-action="new-file"]').count(), 0);
      assert.equal(await page.locator('#repoAutoCommitAll').isVisible(), false);
      assert(!await workspace.textContent().then(s => /detached HEAD|尚无提交|工作区干净/.test(s)));
    }
    await workspace.locator('[data-open-directory="architecture"]').click();
    await workspace.locator('[data-open-file="architecture/modules.yaml"]').click();
    await page.waitForFunction(() => document.querySelector('#repoFilePreviewHost')?.textContent === 'modules: []\n');
    assert.equal(await workspace.locator('[data-file-history], [data-file-blame], [data-edit-file], [data-delete-file]').count(), 0);
    await page.keyboard.press('b');
    await page.keyboard.press('t');
    await page.keyboard.press('w');
    await page.waitForTimeout(50);
    assert.equal(await workspace.locator('#repoFilePreviewHost').textContent(), 'modules: []\n');
    assert(!requests.some(url => new RegExp(`/repos/${repoId}/workspace/(commits|credentials|stats|search|blame|diff)$`).test(url)));
    // Browser back and direct file URL preserve source navigation.
    await page.goBack();
    await workspace.locator('[data-open-file="architecture/modules.yaml"]').waitFor();
    await page.goto(`${base}/resource/repo?item=${repoId}&file=architecture%2Fmodules.yaml`);
    await page.waitForFunction(() => document.querySelector('#repoFilePreviewHost')?.textContent === 'modules: []\n');
    // The ordinary Git page still exposes branch/history/edit capabilities.
    await page.goto(`${base}/resource/repo?item=${gitId}`);
    await workspace.locator('#repoBranchPicker').waitFor();
    assert.deepEqual(await workspace.locator('[role="tab"][data-repo-tab]').evaluateAll(
      tabs => tabs.map(tab => tab.dataset.repoTab)),
      ['code', 'develop', 'changes', 'commits', 'branches', 'settings']);
    await workspace.locator('.repoTreeRow[data-open-file="README.txt"]').click();
    await workspace.locator('[data-file-history]').waitFor();
    assert.equal(await workspace.locator('[data-edit-file]').count(), 1);
    // Exercise the real local confirmation and busy-button owner before the
    // real HTTP mutation; a page-wide submit interceptor must not swallow it.
    await page.evaluate(() => {
      delete window.PortalUI;
      window.PortalI18n.message = String;
      document.addEventListener('submit', event => {
        event.preventDefault(); event.stopImmediatePropagation();
      }, true);
    });
    for (const file of ['portal_state.js', 'portal_ui_primitives.js', 'portal_overlay.js', 'portal_ui.js']) {
      await page.addScriptTag({url: `${base}/static/${file}`});
    }
    await workspace.locator('[data-repo-more]').click();
    await workspace.locator('[data-repo-discard]').click();
    const confirmation = page.locator('[data-portal-confirmation]:visible');
    await confirmation.locator('.portalDetailFooter [data-portal-confirm-cancel]').click();
    assert.equal(requests.filter(url => url.endsWith('/workspace/discard')).length, 0);
    await workspace.locator('[data-repo-more]').click();
    await workspace.locator('[data-repo-discard]').click();
    const discarded = page.waitForResponse(response => response.url().endsWith('/workspace/discard') && response.request().method() === 'POST');
    await confirmation.locator('[data-portal-confirm-accept]').click();
    const response = await discarded;
    assert.equal(response.status(), 200);
    assert.equal((await response.json()).workspace.status.changes.length, 0);
    await workspace.locator('[data-open-file="README.txt"]').first().click();
    await page.waitForFunction(() => document.querySelector('#repoFilePreviewHost')?.textContent === 'Git fixture\n');
    assert.equal(requests.filter(url => url.endsWith('/workspace/discard')).length, 1);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify({status:'passed',scope:'isolated Chromium + real Repo HTTP backend',source_navigation:true,git_controls_hidden:true,stale_git_tabs:4,plain_git:true,requests}));
  } finally { await browser.close(); }
})().catch(error => {console.error(error); process.exitCode = 1;});
