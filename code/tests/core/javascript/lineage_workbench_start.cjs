'use strict';
// The lineage page starts as a browser loads it: every script lineage.html
// names runs in order, the workbench creates each of its module parts, and
// the first render shows the Resident list without a page error.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { startWorkbenchPage } = require('./lineage_workbench_modules.cjs');


const RECOMMENDER = 'resident_cccccccccccc', MEMBER = 'resident_aaaaaaaaaaaa', LINEAGE = 'lineage_bbbbbbbbbbbb';

test('the lineage page starts with every workbench module part', async t => {
  const page = await startWorkbenchPage({ answers: {
    '/api/me': { username: 'fixture', display_name: 'Fixture' },
  }, instructions: {
    GetResidentSidebar: () => ({
      ready: true,
      residents: [{ resident_id: MEMBER, title: 'Fixture Member', lineage_id: LINEAGE, owner: 'fixture' }],
      lineages: [{ lineage_id: LINEAGE, title: 'Fixture Lineage', owner: 'fixture' }],
      principal_hierarchy: { projects: [], user_residents: [] },
    }),
    // The personal shortcuts read carries the Which Resident recommender.
    GetResidentShortcuts: () => ({
      residents: [],
      recommendation_resident: { resident_id: RECOMMENDER, title: 'Recommender', lineage_id: 'lineage_dddddddddddd' },
      recommendation_status: 'available',
    }),
  } });
  t.after(page.close);
  const which = () => page.document.querySelector(`#agentList .whichResidentWrap [data-resident-card="${RECOMMENDER}"]`);
  await page.until(which);
  assert.match(which().textContent, /Which Resident/, 'the Which Resident part renders the recommender card');
  assert.ok(page.requests.some(request => request.body?.instruction === 'GetResidentSidebar'));
  const {window, document} = page;
  assert.equal(window.PortalWatchboardApplications, undefined);
  assert.equal(window.PortalPersonalWorkspaces, undefined);
  assert.equal(window.PortalCodeEditor, undefined);
  assert.equal(window.PortalProjectCreation, undefined);
  for (let i = 0; i < 2; i++) {
    document.getElementById('projectCreateBtn').click();
    await page.until(() => document.querySelector('[data-project-cancel]'));
    document.querySelector('[data-project-cancel]').click();
    await page.until(() => !document.querySelector('[data-project-cancel]'));
  }
  document.querySelector('[data-side-view="workspaces"]').click();
  await page.until(() => document.getElementById('personalWorkspaces').firstElementChild);
  assert.deepEqual(page.errors, [], 'no script, page or console error');
});

test('only the latest selected Resident mounts a Watchboard after a delayed import', async () => {
  const {default: chat} = await import('../../../management_portal/static/lineage_workbench_chat_detail.mjs');
  let id = 'a', loads = 0, finish;
  const renders = [];
  const board = chat.createWatchboard({selectedResidentId: () => id}, () => {
    loads++;
    return new Promise(resolve => { finish = resolve; });
  });
  const enabled = () => ({watchboard: {enabled: true, resident_id: id}});
  board.render({});
  assert.equal(loads, 0);
  const opening = board.render(enabled());
  id = 'b';
  board.render(enabled());
  assert.equal(loads, 1);
  finish(() => ({render: detail => renders.push(detail), destroy: () => renders.push('closed')}));
  await opening;
  assert.deepEqual(renders, [enabled()]);
  board.render({});
  board.destroy();
  assert.deepEqual(renders, [enabled(), {}, 'closed']);
});

test('Watchboard retries a failed load and ignores a result after leaving', async () => {
  const {default: chat} = await import('../../../management_portal/static/lineage_workbench_chat_detail.mjs');
  const errors = [];
  let attempts = 0, mounts = 0;
  const board = chat.createWatchboard({
    selectedResidentId: () => 'a',
    portalUi: {errorMessage: (_, error) => error.message, toast: text => errors.push(text)},
  }, async () => {
    if (++attempts === 1) throw new Error('offline');
    return () => { mounts++; };
  });
  const detail = {watchboard: {enabled: true}};
  await board.render(detail);
  assert.deepEqual(errors, ['offline']);
  const retry = board.render(detail);
  board.destroy();
  await retry;
  assert.equal(attempts, 2);
  assert.equal(mounts, 0);
});

test('switching Preview documents during a cold editor import skips the stale mount', async t => {
  const page = await startWorkbenchPage({answers: {'/api/me': {username: 'fixture'}}});
  t.after(page.close);
  const {default: editing} = (await page.importFeatureModule('/static/lineage_workbench_preview_editing.mjs')).namespace;
  const box = page.document.body.appendChild(page.document.createElement('div'));
  const mounts = [];
  page.window.PortalCodeEditor = {mount: async options => {
    mounts.push(options.path);
    return {focus() {}, destroy() {}};
  }};
  let payload = {path: 'first.txt'};
  const controller = editing.createPreviewEditing({
    $id: () => box, activePreviewPayload: () => payload, activePreviewSnapshot: () => ({}),
    previewState: {previewController: {snapshot: () => ({payload, editing: true, draft: ''})}},
    previewIsEditable: () => true, applyPreviewWordWrap() {}, loadFolder() {}, renderPreviewActions() {},
  });
  const old = controller.renderPreviewEditor();
  payload = {path: 'second.txt'};
  await old;
  await controller.renderPreviewEditor();
  assert.deepEqual(mounts, ['second.txt']);
  controller.destroyPreviewCodeEditor();
});
