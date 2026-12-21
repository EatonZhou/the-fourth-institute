'use strict';
const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PORTAL_PLAYWRIGHT_MODULE || "../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const root = path.resolve(__dirname, "../../../..");
const html = fs.readFileSync(path.resolve(__dirname, "../../../../management_portal/features/article/templates/article_workspace.html"), 'utf8')
  .replace(/<script\b[^>]*>[\s\S]*?<\/script>/g, '').replace(/<link\b[^>]*>/g, '');
const article = {id: 'article_123456789abc', title: '可打开的稿件',
  compiled_pdf: {available: true, size: 517, modified_at: '2026-01-01T12:00:00Z', url: '/fixture.pdf'}};
const missingId = 'article_abcdef123456';
// ResolveResource returns resource/target, not the legacy flat HTTP document.
const resolvedArticle = {
  schema: 'tfi.resource_resolution.v2', resource_type: 'article', root_id: missingId,
  target_kind: 'article', exists: true,
  record: {resource_id: missingId, title: '部分恢复的稿件', primary_file: 'main.md'},
};

(async () => {
  const browser = await chromium.launch({headless: true});
  const errors = [];
  let list = [], failList = false, releaseList, pendingList;
  const calls = [];
  let mutationFailures = 0;
  let resolution = {status: 404, json: {error: 'Article 不存在或无法读取'}};
  try {
    const page = await browser.newPage();
    page.setDefaultTimeout(5000);
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', async route => {
      const url = new URL(route.request().url());
      if (url.pathname === '/resource/article') return route.fulfill({contentType: 'text/html', body: html});
      if (url.pathname === '/login') return route.fulfill({contentType:'text/html',body:'<h1>Login</h1>'});
      if (url.pathname === '/api/instructions/execute') {
        const call=route.request().postDataJSON();calls.push(call);
        if (call.instruction === 'ListArticles') {
          assert.deepEqual(call, {schema: 'tfi.hatg-instruction', instruction: 'ListArticles', arguments: {}});
          if (pendingList) await pendingList;
          return route.fulfill(failList
            ? {status: 503, json: {status: 'failed', error: {message: '暂时无法读取列表'}}}
            : {json: {status: 'committed', result: {articles: list}}});
        }
        if (call.instruction === 'SearchArticleFiles') {
          assert.deepEqual(call, {schema: 'tfi.hatg-instruction', instruction: 'SearchArticleFiles', arguments: {article_id: article.id, query: 'Needle'}});
          return route.fulfill({json: {status: 'committed', result: {id: article.id, query: 'Needle', truncated: false,
            results: [{path: 'main.tex', line: 3, column: 2, preview: ' Needle here'}]}}});
        }
        if (call.instruction === 'UnregisterResource') {
          if (mutationFailures-- > 0) return route.fulfill({status:503,json:{status:'failed',error:{code:'instruction.projection_pending',message:'projection pending',retryable:true,commit_state:'committed',details:{unchanged:'business'}}}});
          return route.fulfill({json:{status:'committed',result:{}}});
        }
        assert.equal(call.instruction,'ResolveResource');
        assert.deepEqual(call.arguments,{address:missingId});
        assert.equal(call.idempotency_key,undefined,'read does not manufacture mutation identity');
        const status=resolution.status || 200;
        return route.fulfill({status,json:status<400?{status:'committed',result:resolution.json}:{status:'failed',error:{code:status===404?'instruction.not_found':'instruction.forbidden',message:resolution.json.error,params:{resource_id:missingId},details:{reason:'fixture'},retryable:false,commit_state:'not_committed'}}});
      }
      return route.abort();
    });
    async function setup(search = '') {
      await page.goto('http://article.test/resource/article' + search);
      await page.evaluate(() => {
        // The normal workbench mounts these panel templates. This catalog-only
        // fixture mounts their DOM without starting unrelated panel owners.
        for (const template of document.querySelectorAll('template')) {
          document.body.append(template.content.cloneNode(true));
        }
        window.PortalCompatibility={identifier:String};
        window.PortalI18n = {message: String, requestLanguage:()=> 'original', locale:()=> 'en', t: text => text,
          text: (parts, ...values) => String.raw({raw: parts}, ...values),
          html: (parts, ...values) => String.raw({raw: parts}, ...values)};
        window.PortalSite = {setTitle() {}};
        window.PortalIdentity = {savePreferences: async () => {}};
      });
      for (const name of ['portal_ui_primitives.js', 'portal_api.js', 'portal_instruction_client.js', 'portal_resource_header.js', 'portal_collection_board.js', 'article_workspace_catalog.js', 'article_workspace_registration.js', 'article_workspace_search.js']) {
        await page.addScriptTag({path: fixtureStaticPath(name)});
      }
      await page.evaluate(() => {
        const $ = id => document.getElementById(id), noop = () => {};
        window.state = {articles: [], selectedId: '', lastSelectedId: '', openFile: '',
          collapsedSearchFiles: new Set(), compilingArticles: new Set(), filesByPath: new Map(), texlabVersion: 0};
        window.guestFailures = [];
        window.restoredDocuments = [];
        window.chatLoads = []; window.gitLoads = [];
        window.catalog = PortalArticleWorkspaceCatalog.createCatalog({
          ...Object.fromEntries(PortalArticleWorkspaceCatalog.dependencies.map(name => [name, noop])), $, state,
          selectedArticle: () => state.articles.find(item => item.id === state.selectedId),
          articleProjects: () => [], articleStateHtml: text => text, esc: PortalUIPrimitives.escapeHtml,
          clearEditor: () => { state.openFile = ''; $('articleEditorState').textContent = ''; },
          queryState: () => new URLSearchParams(location.search),
          updateUrl: id => history.replaceState(null, '', '/resource/article' + (id ? '?item=' + id : '')),
          detailHistory: {open: id => history.pushState(null, '', '?item=' + id)},
          detailResourceGuest: {failed: error => guestFailures.push(error), ready: noop, setResource: noop},
          readingPosition: {persist: noop, prepare: noop,
            restoreDocuments: async (id, primary) => { restoredDocuments.push({id, primary}); }},
          loadBuild: async () => {}, loadArticleGit: async options => { gitLoads.push(options); },
          loadArticleChat: async () => { chatLoads.push(state.selectedId); },
          request: (url, options) => PortalAPI.request(url, options),
        });
        window.startLoad = options => {
          window.lastLoadError = null;
          window.loadDone = catalog.loadArticles(options).then(() => '', error => {
            window.lastLoadError = error;
            return error.message;
          });
        };
      });
    }
    const title = () => page.locator('#articleProjectTitle').innerText();
    const busy = () => page.locator('#articleProjectButton').getAttribute('aria-busy');

    async function verifyResolutionErrorContract() {
      resolution = {json: {target: resolvedArticle, resource: {...resolvedArticle.record, resource_id: article.id}}};
      await setup('?item=' + missingId);
      await page.evaluate(() => startLoad());
      assert.equal(await page.evaluate(() => loadDone), '这个地址不是可打开的 Article。');
      assert.equal(await page.evaluate(() => state.selectedId), '');
      assert.deepEqual(await page.evaluate(() => restoredDocuments), []);

      resolution = {status: 403, json: {error: '无权读取 Article'}};
      await setup('?item=' + missingId);
      await page.evaluate(() => startLoad());
      assert.equal(await page.evaluate(() => loadDone), '无权读取 Article');
      const observed = await page.evaluate(() => ({
        status: lastLoadError.status, code: lastLoadError.code,
        message: lastLoadError.message, details: lastLoadError.details, body: lastLoadError.body,
      }));
      assert.deepEqual(observed, {
        status: 403, code: 'instruction.forbidden', message: '无权读取 Article', details: {reason: 'fixture'},
        body: {status: 'failed', error: {
          code: 'instruction.forbidden', message: '无权读取 Article', params: {resource_id: missingId},
          details: {reason: 'fixture'}, retryable: false, commit_state: 'not_committed',
        }},
      });
      if (process.env.G5_EVIDENCE) {
        fs.writeFileSync(path.join(process.env.G5_EVIDENCE, 'article-error-contract.json'), JSON.stringify({
          browser: browser.version(), observed, calls,
          resourceIdentityMismatchRejected: true, restoredDocuments: await page.evaluate(() => restoredDocuments),
        }, null, 2));
      }
    }

    if (process.env.G5_CONTRACT_ONLY) {
      await verifyResolutionErrorContract();
      assert.deepEqual(errors, []);
      console.log('PASS: normal Article catalog rejects mismatched resource identity and preserves ISA status/code/params/details/body');
      return;
    }

    if (process.env.G5_401_ONLY) {
      resolution={status:401,json:{error:'login expired'}};
      await setup('?item='+missingId);await page.evaluate(()=>startLoad());
      await page.waitForURL('**/login');
      assert.equal(calls.at(-1).instruction,'ResolveResource');
      console.log('PASS: normal Article catalog → ResolveResource → shared 401 redirect');
      return;
    }

    await setup();
    assert.equal(await title(), '选择 Article', 'static empty shell must not claim a request is running');
    pendingList = new Promise(resolve => { releaseList = resolve; });
    await page.evaluate(() => startLoad());
    assert.equal(await title(), '正在加载 Article…');
    assert.equal(await busy(), 'true');
    releaseList(); pendingList = null;
    assert.equal(await page.evaluate(() => loadDone), '');
    assert.equal(await title(), 'Select an Article project');
    assert.equal(await busy(), 'false');
    assert.equal(await page.locator('#articleCompile').isDisabled(), true);

    failList = true;
    await setup();
    await page.evaluate(() => startLoad());
    assert.equal(await page.evaluate(() => loadDone), '暂时无法读取列表');
    assert.equal(await title(), 'Article 列表加载失败');
    assert.equal(await busy(), 'false');
    assert.match(await page.locator('#articleEditorState').innerText(), /暂时无法读取列表/);
    failList = false;
    await page.evaluate(() => startLoad());
    await page.evaluate(() => loadDone);
    assert.equal(await title(), 'Select an Article project', 'successful retry clears the error');

    resolution = {json: {resource:resolvedArticle.record,target:resolvedArticle}};
    await setup('?item=' + missingId);
    await page.evaluate(() => startLoad());
    assert.equal(await page.evaluate(() => loadDone), '', 'formal ISA resolution opens an Article absent from the list');
    assert.equal(await title(), resolvedArticle.record.title);
    assert.equal(await page.evaluate(() => state.selectedId), missingId);
    assert.deepEqual(await page.evaluate(() => restoredDocuments), [{id: missingId, primary: 'main.md'}]);
    assert.deepEqual(await page.evaluate(() => guestFailures), []);
    assert.equal(await page.locator('#articleCompile').isDisabled(), false);

    for (const invalid of [
      {...resolvedArticle, resource_type: 'repo'},
      {...resolvedArticle, root_id: article.id},
      {...resolvedArticle, target_kind: 'file'},
      {...resolvedArticle, exists: false},
      null,
    ]) {
      resolution = {json: invalid ? {target:invalid,resource:resolvedArticle.record} : resolvedArticle};
      await setup('?item=' + missingId);
      await page.evaluate(() => startLoad());
      assert.equal(await page.evaluate(() => loadDone), '这个地址不是可打开的 Article。');
      assert.equal(await page.evaluate(() => state.selectedId), '');
      assert.deepEqual(await page.evaluate(() => restoredDocuments), []);
      assert.equal(await page.evaluate(() => guestFailures.length), 1);
    }
    await verifyResolutionErrorContract();
    resolution = {status: 403, json: {error: '无权读取 Article'}};
    await setup('?item=' + missingId);
    await page.evaluate(() => startLoad());
    assert.equal(await page.evaluate(() => loadDone), '无权读取 Article');
    assert.equal(await page.evaluate(() => state.selectedId), '');
    assert.deepEqual(await page.evaluate(() => restoredDocuments), []);

    resolution = {status: 404, json: {error: 'Article 不存在或无法读取'}};
    list = [article];
    await setup('?item=' + missingId);
    await page.evaluate(() => startLoad());
    assert.equal(await page.evaluate(() => loadDone), 'Article 不存在或无法读取');
    assert.equal(await title(), '无法打开 Article');
    assert.equal(await busy(), 'false');
    assert.equal(await page.evaluate(() => state.selectedId), '');
    assert.match(page.url(), new RegExp(missingId + '$'), 'keep the failed explicit address');
    assert.equal(await page.locator('#articleMenuList [data-article-select]').count(), 1);
    assert.equal(await page.evaluate(() => guestFailures.length), 1);
    await page.evaluate(id => {
      state.sideView = 'files';
      state.visibleTools = new Set(['chat', 'git', 'files']);
      return catalog.selectArticle(id);
    }, article.id);
    assert.equal(await title(), article.title, 'another available Article can still be opened');
    assert.deepEqual(await page.evaluate(() => state.articles[0].compiled_pdf), article.compiled_pdf);
    assert.equal(await page.locator('#articleCompile').isDisabled(), false);
    assert.equal(await page.locator('#articleEditorState').innerText(), '');
    assert.equal(await page.evaluate(() => chatLoads.at(-1)), article.id, 'detached Chat follows Article changes while Files is selected');
    assert.equal(await page.evaluate(() => gitLoads.at(-1).includeHistory), true, 'detached Git refreshes its graph');

    failList = true;
    await page.evaluate(() => {
      state.openFile = 'main.tex';
      document.getElementById('articleEditorState').textContent = '未保存修改';
      startLoad({reloadSelected: false});
    });
    await page.evaluate(() => loadDone);
    assert.equal(await title(), article.title, 'refresh failure retains an already open Article');
    assert.equal(await busy(), 'false');
    assert.equal(await page.evaluate(() => state.openFile), 'main.tex');
    assert.equal(await page.locator('#articleEditorState').innerText(), '未保存修改');
    await page.evaluate(async () => {
      const $ = id => document.getElementById(id);
      const search = PortalArticleWorkspaceSearch.createSearch({$, state, esc: PortalUIPrimitives.escapeHtml, articleStateHtml: String});
      $('articleGlobalSearchInput').value = ' Needle ';
      await search.searchProject({preventDefault() {}});
    });
    const hit = page.locator('[data-search-file="main.tex"][data-search-line="3"][data-search-column="2"]');
    assert.equal(await hit.locator('mark').textContent(), 'Needle');
    assert.deepEqual(errors, []);
    // Existing normal mutation path uses the same business key across a
    // pending-projection retry. No real resource is unregistered by this fixture.
    await setup('?item=' + missingId);
    mutationFailures=1;
    await page.evaluate(async id => {
      const noop=()=>{};window.PortalUI={confirm:async()=>true};
      state.selectedId=id;window.deleted=[];
      const registration=PortalArticleWorkspaceRegistration.createRegistration({
        ...Object.fromEntries(PortalArticleWorkspaceRegistration.dependencies.map(name=>[name,noop])),
        state,unregisteringArticles:new Set(),selectedArticle:()=>({id,title:'Fixture'}),
        articleGitRefresh:{stop:noop},detailResourceGuest:{deleted:v=>deleted.push(v)},loadArticles:async()=>{},
      });
      await registration.unregisterCurrentArticle();
    },missingId);
    const mutations=calls.filter(c=>c.instruction==='UnregisterResource');
    assert.equal(mutations.length,2);assert.ok(mutations[0].idempotency_key);
    assert.equal(mutations[0].idempotency_key,mutations[1].idempotency_key);
    assert.deepEqual(mutations[0].arguments,{resource_id:missingId});
    assert.equal(await page.evaluate(()=>deleted.length),1);
    const folder=process.env.G5_EVIDENCE;
    if(folder) {await page.screenshot({path:path.join(folder,'article-isa.png')});fs.writeFileSync(path.join(folder,'article-calls.json'),JSON.stringify(calls,null,2));}
    failList=false;resolution={status:401,json:{error:'login expired'}};
    await setup('?item='+missingId);await page.evaluate(()=>startLoad());
    await page.waitForURL('**/login');
    console.log('PASS: formal ISA resolution, strict target identity, normal catalog loading, denied/missing, dirty-document preservation, mutation same-key retry and 401 login');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
