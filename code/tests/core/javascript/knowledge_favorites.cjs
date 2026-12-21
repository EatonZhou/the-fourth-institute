const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require('node:assert/strict');
const test = require('node:test');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const { JSDOM } = require('jsdom');

const root = path.resolve(__dirname, '../../..');
const source = name => fs.readFileSync(fixtureStaticPath(name), 'utf8');
const extract = (text, start, end) => {
  const from = text.indexOf(start);
  const to = text.indexOf(end, from);
  assert.ok(from >= 0 && to > from);
  return text.slice(from, to);
};
function harness() {
  const dom = new JSDOM(fs.readFileSync(path.join(root, 'knowledge_board_lan/knowledge_board.html'), 'utf8'));
  const { window } = dom;
  window.PortalI18n = { t: value => value, text: (parts, ...values) => String.raw({raw: parts}, ...values) };
  const navigations = [];
  const context = vm.createContext({
    window, document: window.document,
    state: {}, el: Object.fromEntries(['mFavorite', 'mResourceIdentity', 'modal'].map(id => [id, window.document.getElementById(id)])),
    knowledgeBoardShell: { formatDateTime: () => '2026-11-08' },
    openDetail: id => navigations.push(id),
    disposeDetailPreview() {}, resetDetailGraph() {}, resetDetailChat() {},
    detailDocumentSession: null, detailResourceGuest: null, detailHistory: { close() {} },
  });
  vm.runInContext(source('portal_collection_board.js'), context);
  const render = source('knowledge_board_render.js');
  const detail = source('knowledge_board_detail.js');
  vm.runInContext(extract(render, 'function createKnowledgeCard(', 'function getProjectColumnCount(')
    + extract(detail, 'function renderKnowledgeResourceIdentity(', 'function initialKnowledgeItemId(')
    + extract(detail, 'function finalizeDetailClose(', 'function syncDetailButtons('), context);
  return { dom, context, navigations };
}

test('Knowledge cards declare real kb_id before the asynchronous favorites module loads', () => {
  const { dom, context, navigations } = harness();
  try {
    assert.equal(context.window.PortalResourceFavorites, undefined);
    const id = 'concept_123456789abc';
    const card = context.createKnowledgeCard({kb_id: id, id: 'wrong-id', title: '<b>Title</b>'});
    dom.window.document.body.appendChild(card);
    assert.equal(card.querySelector('[data-resource-favorite]').dataset.resourceFavorite, id);
    assert.equal(card.querySelector('.cardTitle').textContent, '<b>Title</b>');
    assert.equal(card.querySelector('.cardTitle b'), null);
    card.querySelector('[data-resource-favorite]').click();
    assert.deepEqual(navigations, []);
    card.querySelector('.portalCardPreview').click();
    assert.deepEqual(navigations, [id]);
    card.remove();
    assert.equal(card.querySelector('[data-resource-favorite]').isConnected, false);
    assert.equal(context.createKnowledgeCard({id: 'wrong-id'}).querySelector('[data-resource-favorite]'), null);
  } finally { dom.window.close(); }
});

test('shared resource groups cycle through three rows, full list and collapsed', () => {
  const { dom } = harness();
  try {
    const w = dom.window;
    w.PortalUIPrimitives = {iconHtml: String};
    const root = w.document.createElement('div');
    const items = Array.from({length: 11}, (_, index) => String(index + 1));
    const render = w.PortalCollectionBoard.createBoard(root, () => {});
    w.innerWidth = 960;
    render([['Group', items]], id => w.PortalCollectionBoard.createCard({id, type: 'skill'}).card);
    const titles = () => Array.from(root.querySelectorAll('.cardTitle'), title => title.textContent);
    const toggle = () => root.querySelector('.portalProjectToggle').click();
    assert.deepEqual(titles(), items.slice(0, 9));
    toggle();
    assert.deepEqual(titles(), items);
    toggle();
    assert.deepEqual(titles(), []);
    toggle();
    assert.deepEqual(titles(), items.slice(0, 9));
  } finally { dom.window.close(); }
});

test('detail favorites replace the old observed container on switching and remove it on closing', () => {
  const { dom, context } = harness();
  try {
    const host = context.el.mFavorite;
    assert.equal(host.closest('.knowledgeDetailActions') !== null, true);
    context.renderKnowledgeResourceIdentity({kb_id: 'concept_123456789abc', id: 'wrong-id'});
    const previous = host.firstElementChild;
    assert.equal(previous.dataset.resourceFavorite, 'concept_123456789abc');
    context.renderKnowledgeResourceIdentity({kb_id: 'insight_abcdef123456'});
    assert.equal(previous.isConnected, false);
    assert.equal(host.querySelectorAll('[data-resource-favorite]').length, 1);
    assert.equal(host.firstElementChild.dataset.resourceFavorite, 'insight_abcdef123456');
    context.finalizeDetailClose();
    assert.equal(host.childElementCount, 0);
    // Direct detail entry uses its actual requested resource address before index loading.
    context.renderKnowledgeResourceIdentity(null, 'plan_123456abcdef');
    assert.equal(host.firstElementChild.dataset.resourceFavorite, 'plan_123456abcdef');
  } finally { dom.window.close(); }
});

test('favorites invalidated off screen are read once when the next star appears', async t => {
  const {nativeScript} = require('../../support/native_fixture_modules.cjs');
  const dom = new JSDOM('<div></div>', {runScripts: 'outside-only'});
  const {window} = dom;
  t.after(() => window.close());
  const address = 'concept_123456789abc';
  const host = window.document.querySelector('div');
  let reads = 0, saved = false, release;
  const flush = () => new Promise(setImmediate);
  window.PortalResourceRoutes = {routes: [{resource_type:'concept', detail_kind:'knowledge'}]};
  window.PortalResourceChips = {resourceTypeFromAddress: () => 'concept'};
  window.PortalUIPrimitives = {registerEnhancer() {}};
  window.PortalI18n = {t: value => value};
  window.PortalInstructionClient = {execute: async () => {
    ++reads;
    const items = saved ? [{address}] : [];
    if (reads === 3) await new Promise(resolve => { release = resolve; });
    return {items};
  }};
  window.eval(nativeScript(fixtureStaticPath('portal_resource_favorites.mjs'), 'PortalResourceFavorites'));
  const favorites = window.PortalResourceFavorites;
  const invalidate = () => window.dispatchEvent(new window.Event('portal:user-navigation-changed'));
  const selected = () => host.firstChild.getAttribute('aria-pressed');
  const unmount = favorites.mountButton(host, address);
  await flush();
  assert.equal(selected(), 'false');
  unmount();
  saved = true;
  invalidate(); invalidate();
  assert.equal(reads, 1);
  const leave = favorites.mountButton(host, address);
  await flush();
  assert.equal(reads, 2);
  assert.equal(selected(), 'true');
  const earlier = favorites.refresh();
  leave();
  saved = false;
  invalidate();
  release();
  await earlier;
  assert.equal(reads, 3);
  favorites.mountButton(host, address);
  await flush();
  assert.equal(reads, 4);
  assert.equal(selected(), 'false');
});
