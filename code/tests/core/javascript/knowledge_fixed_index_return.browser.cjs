'use strict';

const assert = require('node:assert/strict');
const {chromium} = require('../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright');
const {staticPath} = require('../../support/frontend_fixture_paths.cjs');

const items = Array.from({length: 13}, (_, i) => ({
  kb_id: 'decision_' + (i + 1).toString(16).padStart(12, '0'),
  title: i === 12 ? 'Unrelated' : 'HATG ISA ' + i,
  project: 'Fixture', type: 'decision', mtime: 100 - i,
}));

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 320}});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', async route => {
      const pathname = new URL(route.request().url()).pathname;
      if (pathname === '/resource/knowledge') return route.fulfill({path: process.argv[2]});
      if (pathname === '/static/portal_resource_routes.js') return route.fulfill({contentType: 'application/javascript', body: 'window.PortalResourceRoutes = {routes: [], text_resource_types: [], identity_parameters: []};'});
      if (pathname.startsWith('/static/')) return route.fulfill({path: staticPath(pathname)});
      if (pathname === '/api/instructions/execute') {
        const {instruction, arguments: args} = route.request().postDataJSON();
        let result = {items: []};
        if (instruction === 'ListCatalogSemanticSearches' && args.include_search_id) {
          result = {searches: [{search_id: args.include_search_id, status: 'done', query: 'semantic', result_count: 1}]};
        }
        if (instruction === 'GetKnowledgeIndex') {
          result = {items, allowed_types: ['decision', 'idea'], generated_at: 'fixed'};
          if (args.semantic) result = {...result, items: items.slice(0, 1), semantic_search: {query: 'semantic'}};
          if (new URL(route.request().frame().url()).searchParams.get('project') === 'Later') {
            result = args.offset
              ? {...result, items: [{...items[12], project: 'Later', status: 'obsolete'}]}
              : {...result, items: items.slice(0, 12), page: {has_more: true, next_offset: 12, total: 13}};
          }
        }
        if (instruction === 'GetKnowledgeDetail') {
          const item = items.find(entry => entry.kb_id === args.kb_id);
          result = {...item, text: 'Fixture body ' + item.title};
        }
        return route.fulfill({json: {status: 'committed', result}});
      }
      return route.fulfill({json: {}});
    });
    await page.goto('http://knowledge.test/resource/knowledge');
    await page.locator('.cardTitle').first().waitFor();
    await page.locator('#q').fill('HATG ISA');
    await page.waitForFunction(() => state.query === 'HATG ISA');
    const target = page.getByText(items[9].title, {exact: true}).first();
    await target.evaluate(node => node.scrollIntoView({block: 'center'}));
    const snapshot = () => page.evaluate(() => ({
      query: document.querySelector('#q').value,
      y: scrollY,
      ids: [...document.querySelectorAll('.cardResourceId')].map(node => node.title),
      targetY: document.querySelectorAll('.cardTitle')[9].getBoundingClientRect().top,
    }));
    const before = await snapshot();
    assert.deepEqual(before.ids, items.slice(0, 12).map(item => item.kb_id));
    assert.equal(before.query, 'HATG ISA');
    assert.ok(before.y > 0);
    await target.click();
    await page.locator('#mText').getByText('Fixture body ' + items[9].title).waitFor();
    await page.mouse.move(0, 0);
    await page.goto('http://knowledge.test/resource/knowledge?item=' + items[0].kb_id);
    await page.locator('#mText').getByText('Fixture body ' + items[0].title, {exact: true}).waitFor();
    await page.goBack();
    await page.locator('#mText').getByText('Fixture body ' + items[9].title, {exact: true}).waitFor();
    await page.goBack();
    await page.locator('#modal').waitFor({state: 'hidden'});
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    const after = await snapshot();
    assert.deepEqual(after.ids, before.ids);
    assert.equal(after.query, before.query);
    assert.equal(after.y, before.y);
    assert.ok(Math.abs(after.targetY - before.targetY) <= 1);
    // A project link must win over previous local and semantic searches, even
    // when the project only appears after the first page.
    await page.evaluate(() => writeKnowledgeUiState({
      query: 'HATG ISA', view: 'map', activeSemanticSearchId: 'search_777777777777',
      filter: {type: 'idea', projects: ['Fixture'], status: 'done', date: '2d', importance: 5},
      projectDisplays: {Later: 'collapsed'},
    }));
    await page.goto('http://knowledge.test/resource/knowledge?type=decision&project=Later');
    await page.getByText('Unrelated', {exact: true}).first().waitFor();
    assert.deepEqual(await page.locator('.cardTitle').allTextContents(), ['Unrelated']);
    assert.equal(await page.locator('#q').inputValue(), '');
    assert.equal(await page.evaluate(() => readKnowledgeUiState().query), 'HATG ISA');
    await page.goto('http://knowledge.test/resource/knowledge?type=decision&project=Missing');
    await page.locator('#empty').waitFor();
    assert.equal(await page.locator('.cardTitle').count(), 0);
    await page.locator('#q').fill('no matches');
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('portal:knowledge-filter-request', {
      cancelable: true, detail: {type: 'decision', project: 'Fixture'},
    })));
    await page.locator('.cardTitle').first().waitFor();
    assert.equal(await page.locator('#q').inputValue(), '');
    assert.equal(new URL(page.url()).searchParams.get('project'), 'Fixture');
    const searchUrl = 'http://knowledge.test/resource/knowledge?semantic=search_888888888888';
    await page.goto(searchUrl);
    await page.locator('.cardTitle').first().waitFor();
    assert.deepEqual(await page.locator('.cardTitle').allTextContents(), [items[0].title]);
    await page.locator('#q').fill('Unrelated');
    await page.getByText('Unrelated', {exact: true}).first().waitFor();
    assert.equal(new URL(page.url()).searchParams.has('semantic'), false);
    await page.goto(searchUrl);
    await page.locator('.cardTitle').first().waitFor();
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('portal:knowledge-filter-request', {
      cancelable: true, detail: {type: 'decision', project: 'Fixture'},
    })));
    await page.getByText('Unrelated', {exact: true}).first().waitFor();
    assert.equal(new URL(page.url()).searchParams.has('semantic'), false);
    assert.deepEqual(errors, []);
    console.log(JSON.stringify(before));
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
