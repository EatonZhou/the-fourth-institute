'use strict';
// The lineage page starts as a browser loads it: every script lineage.html
// names runs in order, the workbench creates each of its module parts, and
// the first render shows the Resident list without a page error.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { startWorkbenchPage } = require('./lineage_workbench_modules.cjs');


const RECOMMENDER = 'resident_cccccccccccc', MEMBER = 'resident_aaaaaaaaaaaa', LINEAGE = 'lineage_bbbbbbbbbbbb';

test('the lineage page starts with every workbench module part', async t => {
  let canHandoff = true;
  const page = await startWorkbenchPage({ answers: {
    '/api/me': { username: 'fixture', display_name: 'Fixture' },
  }, instructions: {
    GetResidentSidebar: () => ({
      ready: true,
      residents: [{ resident_id: MEMBER, title: 'Fixture Member', lineage_id: LINEAGE, owner: 'fixture' }],
      lineages: [{ lineage_id: LINEAGE, title: 'Fixture Lineage', owner: 'fixture', allows: {CreateWorkspaceHandoff: canHandoff} }],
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
  const reads = name => page.requests.filter(request => request.body?.instruction === name).length;
  assert.equal(reads('GetResidentSidebar'), 1);
  assert.equal(reads('GetResidentRuntimeCatalog'), 0, 'closed creation forms need no model catalog');
  const {window, document} = page;
  const {lineageAllows} = page.parts.PortalLineageWorkbenchEditors.dependencies;
  assert.equal(lineageAllows(LINEAGE).CreateWorkspaceHandoff, true);
  canHandoff = false;
  for (let i = 0; i < 3; i++) window.dispatchEvent(new window.CustomEvent('portal:change', {
    detail: {domains: ['projection'], projection_changes: {'resident-sidebar': {snapshot: true}}},
  }));
  await page.until(() => lineageAllows(LINEAGE).CreateWorkspaceHandoff === false);
  assert.equal(reads('GetResidentSidebar'), 2, 'one new read for a burst even inside the former cache TTL');
  canHandoff = true;
  window.dispatchEvent(new window.CustomEvent('portal:events-ready', {detail: {snapshot_required: true}}));
  await page.until(() => lineageAllows(LINEAGE).CreateWorkspaceHandoff === true);
  assert.equal(reads('GetResidentSidebar'), 3, 'reconnect reconciles current permissions');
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
    previewIsEditable: () => true, applyPreviewWordWrap() {}, renderPreviewActions() {},
  });
  const old = controller.renderPreviewEditor();
  payload = {path: 'second.txt'};
  await old;
  await controller.renderPreviewEditor();
  assert.deepEqual(mounts, ['second.txt']);
  controller.destroyPreviewCodeEditor();
});

test('workspace metadata belongs to one selection, with no eager reads or late crossovers', async () => {
  const {default: createBinding} = await import('../../../management_portal/static/lineage_workbench_workspace.mjs');
  const requests = [], displayed = [];
  let visible = false;
  const tree = {setResident: value => displayed.push(value)};
  const binding = createBinding({
    visible: () => visible, available: () => true,
    residentService: {workspaces: id => new Promise((resolve, reject) => requests.push({id,resolve,reject}))},
  });
  binding.select({id:'one'});
  binding.select({id:'two'});
  assert.equal(requests.length, 0);
  const link = binding.read();
  visible = true;
  const opening = binding.show(tree);
  assert.deepEqual(requests.map(r => r.id), ['two']);
  binding.select({id:'one'});
  binding.select({id:'two'});
  requests[0].resolve({roots:['old']});
  requests[1].resolve({roots:['other']});
  assert.equal(await link, null);
  await opening;
  assert.ok(!displayed.some(row => row.roots));
  requests[2].reject(new Error('unavailable'));
  await new Promise(resolve => setImmediate(resolve));
  assert.match(displayed.at(-1).error, /unavailable/);
  const retry = binding.show(tree);
  requests[3].resolve({roots:['new']});
  await retry;
  assert.deepEqual(displayed.at(-1), {id:'two', roots:['new']});
  const refresh = binding.refresh();
  binding.destroy();
  requests[4].resolve({roots:['late']});
  await refresh;
  assert.deepEqual(displayed.at(-1).roots, ['new']);
});

test('workspace links resolve against the deepest root without a directory listing', async t => {
  const {default: links} = await import('../../../management_portal/static/lineage_workbench_preview_links.mjs');
  const old = global.window;
  t.after(() => { global.window = old; });
  global.window = {location:new URL('https://portal.invalid/lineage'), PortalPreviewContract:{hasFileShape:()=>true}};
  let lookups = 0;
  const {residentVirtualPathFromLink: resolve} = links.createPreviewLinks({
    ...Object.fromEntries(links.dependencies.map(name => [name, () => assert.fail(name)])),
    normalizeLinkFsPath: String, normalizeJoinedPath: (_, path) => path,
    linkLooksLikeRelativeLocalPath: path => !path.startsWith('/'),
    readResidentWorkspace: async () => {
      lookups++;
      return {primary_directory_id:'w', roots:[{directory_id:'r',path:'/resident'}, {directory_id:'w',path:'/resident/workspace'}]};
    },
  });
  assert.equal(await resolve('https://example.org/a.md'), '');
  assert.equal(lookups, 0);
  assert.equal(await resolve('notes.md'), 'w/notes.md');
  assert.equal(await resolve('/resident/workspace/notes.md'), 'w/notes.md');
  assert.equal(await resolve('/resident/resident.md'), 'r/resident.md');
});
