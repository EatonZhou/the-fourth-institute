const {fixtureScript} = require('../../support/native_fixture_modules.cjs');
const { fixturePath, staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { test } = require('node:test');

test('Resident Menu awaits shared file links before opening dynamically loaded Chat', async () => {
  const root = path.resolve(__dirname, '../../../management_portal/static');
  const loaded = [];
  let releaseFileLinks;
  let opened = false;
  const document = {
    readyState: 'loading', addEventListener() {}, removeEventListener() {}, getElementById() { return null; }, querySelectorAll: () => [], querySelector: () => null,
    body: { append() {} },
    createElement: () => ({ setAttribute() {}, append() {}, addEventListener() {}, showModal() { this.open = true; }, close() { this.open = false; }, remove() {} }),
    documentElement: { dataset: {}, style: { setProperty() {} } },
  };
  const window = {
    addEventListener() {},
    dispatchEvent() {},
    PortalState: { storage: { readText: (_key, fallback) => fallback } },
    PortalCompatibility: { identifier: name => `portal-${name}` },
    PortalI18n: { locale: () => 'zh-CN', t: text => text, definition: value => value, normalize: language => language || 'original' },
    PortalUI: { toast: message => { throw new Error(message); } },
    PortalResidentMenu: { open() {
      opened = true;
      assert.equal(window.PortalFileLinks.kindForPath('photo.png'), 'image');
      return window.PortalFileLinks.imagePreviewUrl(fixturePath('uploads/upload_0123456789ab/photo.png'));
    } },
    PortalUIPrimitives: {
      registerEnhancer() {},
      async loadAsset() {},
    },
  };
  const context = vm.createContext({ window, document, Element: class {}, CustomEvent: class {}, AbortController, URL, console });
  // Link the actual Resident Menu host entry and preview/file-link sources. Other UI modules
  // are leaves here so the fixture can hold the file-link import in flight.
  const modules = new Map();
  async function resolveModule(specifier) {
    const name = path.posix.basename(specifier);
    if (!modules.has(name)) {
      modules.set(name, (async () => {
        if (name === 'portal_file_links.js') {
          loaded.push(name);
          await new Promise(resolve => { releaseFileLinks = resolve; });
        }
        if (['portal_resident_menu_host.mjs', 'portal_file_links.js', 'portal_preview_contract.js'].includes(name)) {
          return new vm.SourceTextModule(fs.readFileSync(fixtureStaticPath(name), 'utf8'), { context, identifier: name });
        }
        return new vm.SyntheticModule(['default'], function () {
          this.setExport('default', name === 'portal_resident_menu.mjs' ? window.PortalResidentMenu : {});
        }, { context, identifier: name });
      })());
    }
    return modules.get(name);
  }
  async function importModule(specifier) {
    const module = await resolveModule(specifier);
    await module.link(resolveModule);
    await module.evaluate();
    return module;
  }
  vm.runInContext(fs.readFileSync(path.join(root, 'portal_theme.js'), 'utf8'), context);
  vm.runInContext(fs.readFileSync(path.join(root, 'portal_nav.js'), 'utf8'), context, { importModuleDynamically: importModule });
  const opening = window.PortalNav.openResidentMenu({tab: "tools", residentId: 'resident_0123456789ab' });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(typeof releaseFileLinks, 'function', 'the dynamic Chat entry must request file links');
  assert.equal(opened, false, 'the component must wait for its shared dependencies');
  releaseFileLinks();
  assert.equal(await opening, '/api/uploads/upload_0123456789ab');
  await window.PortalNav.openResidentMenu({tab: "tools", residentId: 'resident_0123456789ab' });
  assert.deepEqual(loaded, ['portal_file_links.js']);
});

test('file links and Workspace preview share local-file metadata and content requests', async () => {
  const root = path.resolve(__dirname, '../../../management_portal/static');
  const file = fixturePath('文档/a b?#&.md');
  const calls = [];
  const execute = async (instruction, args) => {
    assert.equal(instruction, 'ReadLinkedWorkspaceFile');
    calls.push({...args});
    return { path: file, kind: 'markdown', text: '# Local', allows: { UpdateWorkspaceFile: false } };
  };
  const window = { PortalInstructionClient: {execute}, PortalResidentService: {}, PortalI18n: { t: value => value } };
  const context = vm.createContext({ window, URL, URLSearchParams, console });
  for (const file of ['portal_preview_contract.js', 'portal_file_links.js', 'portal_agent_preview_source.js']) {
    vm.runInContext(fixtureScript(fixtureStaticPath(file)), context);
  }
  const links = window.PortalFileLinks;
  const preview = window.PortalAgentPreviewSource.create({
    apiGet: () => { throw new Error('unexpected HTTP read'); }, apiPost: () => { throw new Error('read-only fixture'); },
  });
  const document = { path: file, source: 'workspace_link' };
  await links.probe(file);
  await preview.fetchMeta(document);
  await links.load(file);
  const result = await preview.reload(document);
  assert.deepEqual(calls, [true, true, false, false].map(meta_only => ({path: file, meta_only})));
  assert.equal(result.path, file);
  assert.equal(result.source, 'workspace_link');
  assert.equal(preview.canEdit(result), false, 'shared URL ownership must not grant write access');
});

test('a denied preview identifies only the requested path and never retries through another reader', async () => {
  const file = '/tmp/example-figure-1.png';
  const denied = Object.assign(new Error('file access denied'), {code: 'instruction.forbidden', status: 403});
  const calls = [];
  const window = { PortalI18n: { t: value => value }, PortalInstructionClient: {
    execute: async (name, args) => { calls.push([name, args.path]); throw denied; },
  } };
  const context = vm.createContext({window, URL, URLSearchParams});
  vm.runInContext(fixtureScript(fixtureStaticPath('portal_file_links.js')), context);
  await assert.rejects(window.PortalFileLinks.load(file), error =>
    error === denied && error.status === 403 && error.message.includes(file) && error.message.includes('工作区链接'));
  assert.deepEqual(calls, [['ReadLinkedWorkspaceFile', file]]);
  const missing = Object.assign(new Error('file not found'), {code: 'instruction.not_found', status: 404});
  window.PortalInstructionClient.execute = async () => { throw missing; };
  await assert.rejects(window.PortalFileLinks.load(file), error =>
    error === missing && error.message.includes(file) && error.message.includes('找不到'));
});

test('Windows markdown paths reach permission-checked Preview without allowing arbitrary schemes', async () => {
  const root = path.resolve(__dirname, '../../../management_portal/static');
  const escapeHtml = text => String(text).replace(/[&<>"']/g, ch => ({'&':'&amp;', '<':'&lt;', '>':'&gt;', '"':'&quot;', "'":'&#39;'}[ch]));
  const requests = [];
  const window = {
    location: new URL('https://portal.invalid/'),
    PortalUIPrimitives: { escapeHtml },
    PortalInstructionClient: { execute: async (instruction, args) => {
      requests.push([instruction, {...args}]);
      throw new Error('Permission denied');
    } },
  };
  const context = vm.createContext({ window, URL, URLSearchParams, console });
  for (const file of ['portal_preview_contract.js', 'portal_file_links.js', 'markdown.js']) {
    vm.runInContext(fixtureScript(fixtureStaticPath(file)), context);
  }
  const links = window.PortalFileLinks;
  for (const [raw, expected, locator] of [
    ['C:/Users/example/workspace/draft.md', 'C:/Users/example/workspace/draft.md', ''],
    [String.raw`C:\Users\example\workspace\draft.md:12:3`, 'C:/Users/example/workspace/draft.md', ':12:3'],
    ['d:/Users/用户/共用 规则.md#L12-L14', 'd:/Users/用户/共用 规则.md', '#L12-L14'],
    [String.raw`D:\Users\用户\共用 规则.md#L8`, 'D:/Users/用户/共用 规则.md', '#L8'],
    ['C:/Users/a%20b/plan.md', 'C:/Users/a b/plan.md', ''],
    ['file:///C:/Users/a%20b/plan.md#L3', 'C:/Users/a b/plan.md', '#L3'],
  ]) {
    const html = window.MD.render(`[draft](<${raw}>)`);
    assert.match(html, /<a /);
    const href = html.match(/data-portal-preview-link="([^"]+)"/)[1];
    assert.match(href, /^file:\/\/\/[a-z]:\//i);
    for (const value of [raw, href]) {
      assert.equal(links.classifyLocator(value).kind, 'local');
      const descriptor = links.describe(value, {basePath: '/different/base.md'});
      assert.equal(descriptor.path, expected);
      assert.equal(descriptor.locator, locator);
    }
    // Exercise the real shared click handler, not just the URL classifier.
    const listeners = {};
    const node = {
      dataset: {portalPreviewLink: href}, tagName: 'A', textContent: 'draft',
      matches: () => true, querySelectorAll: () => [], closest: () => null,
      classList: { add() {} }, addEventListener: (name, callback) => { listeners[name] = callback; },
    };
    let prevented = false, opened;
    links.bind(node, {target: {}, onOpen: request => { opened = request; }});
    await listeners.click({button: 0, preventDefault: () => { prevented = true; }, stopPropagation() {}});
    assert.equal(prevented, true);
    assert.equal(opened.path, expected);
    assert.equal(opened.locator, locator);
    await assert.rejects(links.load(opened.path), /Permission denied/);
    assert.deepEqual(requests.at(-1), ['ReadLinkedWorkspaceFile', {path: expected, meta_only: false}]);
  }
  assert.equal(links.normalizePath('C:/../../draft.md'), 'C:/draft.md');
  assert.equal(links.normalizePath('../draft.md', {basePath: 'C:/work/sub/file.md'}), 'C:/work/draft.md');
  assert.equal(links.describe(fixturePath('workspace/draft.md')).path, fixturePath('workspace/draft.md'));
  for (const raw of ['javascript:alert(1)', 'javascript:/evil', 'data:text/html,evil', 'vbscript:evil', 'shell:evil', 'C:relative.md', 'https://example.com/draft.md']) {
    assert.equal(links.describe(raw), null);
    if (!raw.startsWith('https:')) assert.doesNotMatch(window.MD.render(`[bad](<${raw}>)`), /<a /);
  }
  assert.doesNotMatch(window.MD.render('[bad](<C:/bad\u0001.md>)'), /<a /);
});

test('mixed references preserve the editor caret and original controls across repeated enhancement', async () => {
  const {chromium} = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await page.setContent('<main>/tmp/test.md <code>/tmp/code.md</code> plan_0123456789ab <code>plan_abcdef012345</code>' +
      '<a href="#existing">/tmp/already.md</a><div contenteditable>plan_0123456789ab <code>/tmp/edit.md</code></div></main>');
    await page.evaluate(() => {
      window.PortalResourceRoutes = {routes: [], text_resource_types: [], identity_parameters: []};
    });
    for (const name of ['portal_text','portal_ui_primitives','portal_preview_contract','portal_resource_chips','portal_file_links']) {
      await page.addScriptTag({path: fixtureStaticPath(name + '.js')});
    }
    const result = await page.evaluate(() => {
      const root = document.querySelector('main'), editor = root.querySelector('[contenteditable]');
      const anchor = root.querySelector('a'), text = editor.firstChild;
      editor.focus();
      getSelection().collapse(text, 3);
      for (let pass = 0; pass < 2; pass++) {
        PortalResourceChips.enhance(root);
        PortalFileLinks.enhance(root, {onOpen: request => window.openedFile = request.path});
      }
      return [root.querySelectorAll('.portalFileLink').length, root.querySelectorAll('.portalResourceChip').length,
        root.querySelectorAll('button button, a button, button a, a a').length, anchor.isConnected,
        getSelection().anchorNode === text && getSelection().anchorOffset === 3];
    });
    assert.deepEqual(result, [2, 2, 0, true, true]);
    await page.locator('.portalFileInlineLink').press('Enter');
    assert.equal(await page.evaluate(() => window.openedFile), '/tmp/code.md');
  } finally { await browser.close(); }
});
