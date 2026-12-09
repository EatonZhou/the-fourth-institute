'use strict';
const { isStaticPath, staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const http = require('node:http');
const cases = JSON.parse(fs.readFileSync(0, 'utf8'));
const root = path.resolve(__dirname, "../../../..");
const staticRoot = path.resolve(__dirname, "../../../../management_portal/static");
const { chromium } = require(path.resolve(__dirname, "../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));
const markup = fs.readFileSync(path.resolve(__dirname, "../../../../management_portal/features/article/templates/article_workspace.html"), 'utf8');
const modules = ['portal_state', 'portal_text', 'portal_i18n', 'portal_ui_primitives',
  'portal_refresh_coordinator', 'article_workspace_documents', 'article_workspace_git'];

(async () => {
  const server = http.createServer((req, res) => {
    const pathname = new URL(req.url, 'http://fixture').pathname;
    if (pathname === '/') {
      res.setHeader('Content-Type', 'text/html; charset=utf-8');
      return res.end('<!doctype html><body>' + modules.map(name => `<script src="/static/${name}.js"></script>`).join(''));
    }
    const target = fixtureStaticPath('.' + pathname.slice('/static'.length));
    if (!pathname.startsWith('/static/') || !isStaticPath(target) || !fs.existsSync(target)) {
      res.writeHead(404); return res.end();
    }
    res.setHeader('Content-Type', target.endsWith('.css') ? 'text/css; charset=utf-8' : 'text/javascript; charset=utf-8');
    res.end(fs.readFileSync(target));
  });
  await new Promise(resolve => server.listen(0, '127.0.0.1', resolve));
  let browser;
  try {
    browser = await chromium.launch({ headless: true });
    const page = await browser.newPage({ viewport: { width: 1280, height: 900 } });
    page.setDefaultTimeout(8000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.goto(`http://127.0.0.1:${server.address().port}`);
    await page.addScriptTag({ url: '/static/vendor/monaco/vs/loader.js' });
    await page.evaluate(async ({ markup, cases }) => {
      const template = new DOMParser().parseFromString(markup, 'text/html').getElementById('articleEditorTemplate');
      document.body.append(template.content.cloneNode(true));
      const $ = id => document.getElementById(id);
      $('articleEditorPane').style.cssText = 'display:block';
      $('articleGitDiffEditor').style.cssText = 'width:1100px;height:600px';
      require.config({ paths: { vs: '/static/vendor/monaco/vs' } });
      await new Promise(resolve => require(['vs/editor/editor.main'], resolve));
      window.PortalWorkspaceSurface = (await import('/static/portal_workspace_surface.mjs')).default;
      window.PortalPreview = { configureDownloadLink() {}, dispose() {} };
      const sourceEditor = monaco.editor.create($('articleMonacoEditor'), { model: null });
      const view = { isReady: () => true, getEditor: () => sourceEditor, setChangeSuppressed() {}, restoreViewFor() {} };
      const working = cases[0].modified.join('\n') + '\n';
      window.writes = [];
      const documents = new Map(['main.tex', 'other.tex'].map(path => {
        const source = path === 'main.tex' ? working : 'Another file';
        return [path, { path, source, savedSource: source, revision: 'r1', textDocument: true, editable: true,
          previewDocument: { capabilities: {} } }];
      }));
      window.state = { selectedId: 'fixture', gitDiffSideBySide: true, openTabs: [...documents.keys()],
        documents, openFile: '', editorPreferences: {tabSize: 2} };
      const dependencies = mod => Object.fromEntries(mod.dependencies.map(key => [key, () => {}]));
      const docs = PortalArticleWorkspaceDocuments.createDocuments({ ...dependencies(PortalArticleWorkspaceDocuments),
        $, state, editorView: () => view, editorValue: () => sourceEditor.getValue(),
        monacoApi: () => monaco, languageForPath: () => 'plaintext',
        articleModelUri: path => monaco.Uri.file('/' + path),
        closeArticleGitDiff: key => owner.closeArticleGitDiff(key),
        hideArticleGitDiff: () => owner.hideArticleGitDiff(),
        activateArticleGitDiff: key => owner.activateArticleGitDiff(key),
        loadSemanticIndex: async () => {}, detailResourceGuest: {changed() {}},
        request: async (url, options) => { writes.push(JSON.parse(options.body)); return { revision: 'r2' }; },
      });
      window.docs = docs;
      window.cases = cases;
      window.caseIndex = 0;
      const deps = Object.fromEntries(PortalArticleWorkspaceGit.dependencies.map(key => [key, () => {}]));
      window.owner = PortalArticleWorkspaceGit.createGit({ ...deps, $, state,
        activateDocument: docs.activateDocument, openArticleFile: docs.openArticleFile,
        renderDocumentTabs: docs.renderDocumentTabs, saveOpenFile: () => docs.saveOpenFile({silent:true}),
        ARTICLE_GIT_REFRESH_MS: 60000, esc: PortalUIPrimitives.escapeHtml,
        monacoApi: () => monaco, languageForPath: () => 'plaintext',
        request: async () => cases[caseIndex].payload });
      $('articleGitDiffLayout').onclick = owner.toggleArticleGitDiffLayout;
    }, { markup, cases });
    for (let index = 0; index < cases.length; index++) {
      await page.evaluate(async index => {
        caseIndex = index;
        if (cases[index].kind === 'commit') await owner.openArticleGitCommit(cases[index].payload.commit.sha);
        else await owner.openArticleGitDiff('main.tex', cases[index].kind === 'staged');
        await state.gitDiffEditor.waitForDiff();
      }, index);
      assert.deepEqual(await page.evaluate(() => {
        const models = state.gitDiffEditor.getModel();
        return [models.original.getValue(), models.modified.getValue()];
      }), [cases[index].original, cases[index].modified].map(lines => lines.join('\n') + '\n'), 'both versions preserve every line');
      assert.deepEqual(await page.evaluate(() => {
        const option = monaco.editor.EditorOption.readOnly;
        return [state.gitDiffEditor.getOriginalEditor().getOption(option), state.gitDiffEditor.getModifiedEditor().getOption(option)];
      }), [true, cases[index].kind !== 'working']);
      for (const sideBySide of [true, false]) {
        if (await page.evaluate(() => state.gitDiffSideBySide) !== sideBySide) await page.click('#articleGitDiffLayout');
        // Measure actual rendered positions deep inside unchanged ranges; a folded
        // region maps these lines onto the same position instead of consecutive rows.
        for (const line of [1, 120, 240]) {
          await page.evaluate(line => state.gitDiffEditor.getModifiedEditor().revealLineInCenter(line), line);
          await page.waitForFunction(line => {
            const editor = state.gitDiffEditor.getModifiedEditor();
            const next = Math.min(240, line + 1), previous = next - 1;
            return editor.getTopForLineNumber(next) - editor.getTopForLineNumber(previous) > 10
              && editor.getDomNode().innerText.replace(/\u00a0/g, ' ').includes(`Unchanged manuscript line ${line}`);
          }, line).catch(async error => {
            const rendered = await page.evaluate(line => {
              const editor = state.gitDiffEditor.getModifiedEditor();
              return { line, top: editor.getTopForLineNumber(line),
                height: editor.getLayoutInfo().height, visible: editor.getVisibleRanges(),
                text: editor.getDomNode().innerText.slice(0, 250) };
            }, line);
            throw new Error(`${cases[index].kind}/${sideBySide}: ${JSON.stringify(rendered)}\n${error.message}`);
          });
        }
      }
    }
    const workingTab = page.locator('.articleGitDocumentTab').filter({ hasText: '未暂存' });
    const commitTab = page.locator('.articleGitDocumentTab').last();
    await workingTab.click();
    await page.waitForFunction(() => state.gitDiffEditor?.getModel()?.modified === state.documents.get('main.tex').model);
    await page.evaluate(() => state.gitDiffEditor.getModifiedEditor().focus());
    await page.keyboard.press('Control+End');
    await page.keyboard.type('Diff edit');
    await page.keyboard.press('Control+s');
    await page.waitForFunction(() => writes.length > 0);
    assert.deepEqual(await page.evaluate(() => writes[0]), {path: 'main.tex', expected_revision: 'r1',
      content: cases[0].modified.join('\n') + '\nDiff edit'});
    await page.locator('[data-portal-document-tab="other.tex"]').click();
    assert.equal(await page.locator('#articleGitDiffView').isHidden(), true);
    assert.equal(await page.locator('.articleGitDocumentTab').count(), 3);
    await workingTab.click();
    await page.waitForFunction(() => state.gitDiffEditor?.getModel()?.modified.getValue().endsWith('Diff edit'));
    await commitTab.click();
    assert.equal(await page.evaluate(() => state.gitDiffEditor.getModifiedEditor().getOption(monaco.editor.EditorOption.readOnly)), true);
    await workingTab.locator('..').locator('[data-portal-document-close]').click();
    assert.equal(await workingTab.count(), 0);
    assert.equal(await commitTab.isVisible(), true);
    await page.evaluate(async () => {
      cases[caseIndex].payload.truncated = true;
      await owner.openArticleGitCommit(cases[caseIndex].payload.commit.sha);
    });
    assert.match(await page.locator('#articleGitDiffTitle').textContent(), /仅显示部分内容/);
    assert.deepEqual(errors, []);
    console.log('Article Git: complete working/index/commit versions remain visible in side-by-side and inline views.');
  } finally {
    await browser?.close();
    await new Promise(resolve => server.close(resolve));
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
