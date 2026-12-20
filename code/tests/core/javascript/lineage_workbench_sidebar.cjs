'use strict';
// The Resident sidebar on the real lineage page: both the Agent list and the
// favourites list show Which Resident and the personal assistant's facade, never
// the personal AMA itself; the facade follows its Lineage's title and leaves both
// lists when it is no longer reachable.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { startWorkbenchPage } = require('./lineage_workbench_modules.cjs');

const AMA = 'resident_111111111111', FACADE = 'resident_222222222222', RECOMMENDER = 'resident_333333333333';
const LINEAGE = 'lineage_aaaaaaaaaaaa', FAMILY = 'family_444444444444';

test('both lists show Which Resident and the assistant facade, follow its title and drop it when unreachable', async t => {
  const assistant = { title: '我的私人助手', available: true, denied: false, resident_id: FACADE };
  let onSummary;
  let fullReads = 0;
  const summaries = [];
  const page = await startWorkbenchPage({
    answers: {
      '/api/me': { username: 'fixture' },

    },
    instructions: {
      ListUIAssociations: ({namespace}) => {
        if (namespace === 'lineage-workbench.personal-ama') return { items: [{ key: 'primary', value: { resident_id: AMA } }] };
        if (namespace !== 'lineage-workbench.personal-assistant' || !assistant.available) return { items: [] };
        return { items: [{ key: 'primary', value: { resident_id: assistant.resident_id, lineage_id: LINEAGE,
          family_id: FAMILY, presentation: { kind: 'personal-assistant' } } }] };
      },
      GetResidentNavigationTarget: ({resident_id}) => ({resident_id, lineage_id: LINEAGE}),
      GetResident: () => { fullReads++; throw Error("unnecessary full read"); },
      GetResidentShortcuts: () => ({
        residents: [{resident_id: AMA, title: 'Ask Me Anything', lineage_id: LINEAGE}],
        recommendation_resident: {resident_id: RECOMMENDER, title: 'Recommender', lineage_id: 'lineage_bbbbbbbbbbbb'},
        recommendation_status: 'available',
      }),
      GetResidentSidebar: () => ({ ready: true, lineages: [],
        residents: [{ resident_id: AMA, title: 'Ask Me Anything', lineage_id: LINEAGE }],
        recommendation_resident: { resident_id: RECOMMENDER, title: 'Recommender', lineage_id: 'lineage_bbbbbbbbbbbb' },
        recommendation_status: 'available', principal_hierarchy: { projects: [], user_residents: [] } }),
      GetLineage: args => {
        assert.equal(args.lineage_id, LINEAGE);
        summaries.push([args.node_summary, ...Array.from(args.node_ids || [])]);
        if (assistant.denied) throw Object.assign(new Error('permission denied'), { code: 'permission.denied' });
        const response = { lineage: { lineage_id: LINEAGE, title: 'Space', nodes: [{id: FACADE, title: assistant.title}] } };
        onSummary?.();
        return response;
      },
    },
  });
  t.after(page.close);
  const doc = page.document;
  const lists = () => ['agentList', 'favoriteAgentList'].map(id => doc.getElementById(id));
  const facade = list => list?.querySelector('.personalAssistantResident');
  const shows = title => lists().every(list => facade(list)?.querySelector('.portalNavRowLabel')?.textContent === title);
  await page.until(() => shows(assistant.title));
  for (const list of lists()) {
    const entries = list.firstElementChild.firstElementChild;
    assert.ok(entries.matches('.residentEntries.portalNavSection'), 'the standing entries lead the list on one plate');
    assert.deepEqual([...entries.querySelector('.portalNavSectionBody').children].map(node => node.className),
      ['personalAssistantResident', 'whichResidentWrap'], 'the facade leads the plate, Which Resident follows');
    assert.equal(facade(list).querySelector('[data-resident-select]').dataset.residentSelect, FACADE);
    assert.match(facade(list).querySelector('.portalNavRowMeta').textContent, /^(个人助手|Personal assistant)/);
    assert.deepEqual(Object.values((({ avatarKind, avatarId }) => ({ avatarKind, avatarId }))(facade(list).querySelector('.portalNavRowMark').dataset)),
      ['resident', FACADE], 'the entry shows the facade avatar');
    assert.equal(list.querySelector('.whichResidentWrap .portalNavRowMark').textContent, '?');
    assert.equal(list.querySelector(`[data-resident-select="${AMA}"]`), null, 'the personal AMA is reached through its facade');
  }

  const change = detail => page.window.dispatchEvent(new page.window.CustomEvent('portal:change', { detail }));
  const residentChange = scopes => change({changed: {resident: [FACADE]}, resident_changes: {[FACADE]: scopes}});
  const nodes = lists().map(facade);
  const before = summaries.length;
  for (let i = 0; i < 20; i++) {
    residentChange(['conversation', 'runtime', 'projection', 'runtime_settings', 'session_restart', 'family_preferences']);
    change({changed: {lineage: [LINEAGE]}, runtime_only_lineages: [LINEAGE]});
  }
  await new Promise(resolve => setTimeout(resolve, 200));
  assert.equal(summaries.length, before, 'Chat activity does not read the assistant binding and Lineage');
  lists().forEach((list, index) => assert.equal(facade(list), nodes[index], 'keep the mounted sidebar'));

  assistant.title = '新的门面';
  residentChange(['runtime', 'identity', 'conversation']);
  await page.until(() => shows(assistant.title));
  assistant.title = '无范围通知';
  change({changed: {resident: [FACADE]}});
  await page.until(() => shows(assistant.title));

  // A rename of the facade's Lineage reaches both lists.
  assistant.title = '改名后的个人空间';
  change({changed: {lineage: [LINEAGE]}});
  await page.until(() => shows(assistant.title));
  assert.equal(fullReads, 0);
  assert.ok(summaries.length);
  for (const args of summaries) assert.deepEqual(args, [true, FACADE]);

  const sidebar = page.parts.PortalLineageWorkbenchSidebar;
  assert.equal(sidebar.dependencies.state.personalAssistant.family_id, FAMILY, 'the facade keeps its Family');
  // An inaccessible identity is omitted from changed IDs by the event feed.
  const beforeReset = summaries.length;
  onSummary = () => {
    onSummary = null;
    assistant.denied = true;
    // A reset arrives while the last authorized summary is still in flight.
    for (let i = 0; i < 3; i++) change({snapshot_required: true});
  };
  residentChange(['identity']);
  await page.until(() => lists().every(list => !facade(list)));
  assert.equal(summaries.length - beforeReset, 2, 'one read after all in-flight resets');
  assistant.denied = false;
  page.window.dispatchEvent(new page.window.CustomEvent('portal:events-ready', {detail: {snapshot_required: true}}));
  await page.until(() => shows(assistant.title));
  for (const unreachable of [{ available: false }, { available: true, denied: true }, { denied: false, resident_id: 'resident_invalid' }]) {
    Object.assign(assistant, {available: true, denied: false, resident_id: FACADE});
    if (!shows(assistant.title)) {
      change({snapshot_required: true});
      await page.until(() => shows(assistant.title));
    }
    Object.assign(assistant, unreachable);
    change({snapshot_required: true});
    await page.until(() => lists().every(list => !facade(list)));
    assert.ok(lists().every(list => !facade(list) && list.querySelector('.whichResidentWrap')),
      `the facade leaves both lists: ${JSON.stringify(unreachable)}`);
  }
  assert.deepEqual(page.errors, []);
});

test('a Project row keeps only its star and menu; opening and adding a Lineage live in the menu', async t => {
  const project = (digit, fields) => ({ project_id: `project_${digit.repeat(12)}`, lineage_id: `lineage_${digit.repeat(12)}`,
    title: `Project ${digit}`, lineages: [], ...fields });
  const CHILD = { lineage_id: 'lineage_777777777777', project_id: 'project_333333333333', title: 'Child', resident_id: 'resident_777777777777',
    leader_resident_id: 'resident_777777777777', lineage_node_ids: ['resident_777777777777'] };
  let overviewReads = 0;
  const page = await startWorkbenchPage({ instructions: {
    GetActiveAgentOverview: () => {
      if (++overviewReads === 1) return { ready: true, refreshing: true, running_runs: [], account_groups: [] };
      return { ready: true, refreshing: false, running_runs: [{lineage_id: CHILD.lineage_id, status: 'running'}], account_groups: [] };
    },
    GetResidentSidebar: () => ({ ready: true, residents: [], lineages: [CHILD], principal_hierarchy: { user_residents: [], projects: [
      project('3', { accessible: true, resident_id: 'resident_555555555555', lineages: [CHILD] }),
    ] } })}, answers: {
    '/api/me': { username: 'fixture' },


  } });
  t.after(page.close);
  const doc = page.document;
  const row = () => doc.querySelector('#agentList [data-resident-project-group="lineage:project_333333333333"] .portalNavRow');
  await page.until(() => row());
  const actions = [...row().querySelectorAll('.portalNavRowActions > button')];
  assert.deepEqual(actions.map(button => button.hasAttribute('data-agent-favorite') ? 'star' : button.dataset.agentMenu ? 'menu' : '?'),
    ['star', 'menu'], 'the row keeps the star and the menu, in that order');
  assert.equal(row().querySelector('[data-principal-open], [data-project-lineage-create]'), null, 'no standalone open or add buttons');
  assert.equal(row().querySelector('.portalNavRowMark').textContent, 'Pr', 'the mark shows the title glyph');
  const mark = row().querySelector('.portalNavRowMark').dataset;
  assert.deepEqual([mark.avatarKind, mark.avatarId, mark.avatarGlyph], ['project', 'project_333333333333', 'Pr'],
    'the mark stands for the Project avatar, keeping the glyph without one');
  assert.equal(row().querySelector('.portalNavRowActions').dataset.reveal, 'hover', 'star and menu appear on hover');
  assert.ok(row().lastElementChild.classList.contains('portalNavRowCount'), 'the count stays at the right edge, after the actions');

  row().querySelector('[data-resident-project-toggle]').click();
  const child = () => doc.querySelector('#agentList [data-lineage-card="lineage_777777777777"] .principalLineageCard');
  await page.until(() => child()?.querySelector('.portalNavRowStatus.is-running'));
  assert.ok(child().lastElementChild.classList.contains('portalNavRowCount'));
  doc.querySelector('[data-project-display-filter="running"]').click();
  assert.ok(child()?.querySelector('.portalNavRowStatus.is-running'), 'the running range keeps the running Lineage');
  assert.match(doc.getElementById('agentFilterSummary').textContent, /运行中|Running/);
  const runningCard = child();
  const before = overviewReads;
  const activity = events => page.window.dispatchEvent(new page.window.CustomEvent('portal:change', {
    detail: {domains: ['resident'], resident_events: events},
  }));
  for (let i = 0; i < 20; i++) activity([
    {event_type: 'resident.activity.changed', live: true}, {event_type: 'conversation.message.updated'},
  ]);
  await new Promise(resolve => setTimeout(resolve, 1650));
  assert.equal(overviewReads, before, 'progress does not reload the overview');
  activity([{event_type: 'resident.activity.changed', live: true}, {event_type: 'resident.queue.changed'}]);
  await page.until(() => overviewReads === before + 1);
  await new Promise(setImmediate);
  assert.equal(child(), runningCard, 'an unchanged running set keeps the same DOM');
  doc.querySelector('[data-project-display-filter="non-empty"]').click();

  row().querySelector('[data-agent-menu]').click();
  const menuAction = name => doc.querySelector(`#agentFloatingMenu [data-agent-floating-action="${name}"]`);
  await page.until(() => menuAction('open-project') && menuAction('create-lineage'));
  const order = [...doc.querySelectorAll('#agentFloatingMenu [data-agent-floating-action]')].map(button => button.dataset.agentFloatingAction);
  assert.deepEqual(order.slice(0, 2), ['open-project', 'create-lineage'], 'opening and adding come first in the menu');
  assert.equal(menuAction('open-project').disabled, false);
  assert.ok(row().classList.contains('is-menu-open'), 'the row stays highlighted while its menu is open');
  assert.deepEqual(page.errors, []);
});

test('a Project without its conversation is not shown as denied, and only a reachable one opens', async t => {
  // Each Project has its own Lineage, so the default non-empty filter lists it.
  const project = (digit, fields) => ({ project_id: `project_${digit.repeat(12)}`, lineage_id: `lineage_${digit.repeat(12)}`,
    title: `Project ${digit}`, lineages: [], ...fields });
  const page = await startWorkbenchPage({ instructions: {GetResidentSidebar: () => ({ ready: true, residents: [], lineages: [], principal_hierarchy: { user_residents: [], projects: [
      project('1', { accessible: false, can_initialize: true, resident_id: '' }),
      project('2', { accessible: false, can_initialize: false, project_readable: false }),
      project('3', { accessible: true, resident_id: 'resident_555555555555' }),
    ] } })}, answers: {
    '/api/me': { username: 'fixture' },

  } });
  t.after(page.close);
  const card = digit => page.document.querySelector(`#agentList [data-resident-project-group="lineage:project_${digit.repeat(12)}"]`);
  await page.until(() => card('1') && card('2') && card('3'));
  const locked = digit => Boolean(card(digit).querySelector('.principalAccessLock'));
  // Opening the Project conversation is the first action of the Project's menu.
  const opens = async digit => {
    card(digit).querySelector('[data-agent-menu]').click();
    const action = () => page.document.querySelector('#agentFloatingMenu [data-agent-floating-action="open-project"]');
    await page.until(() => card(digit).querySelector('[data-agent-menu]').getAttribute('aria-expanded') === 'true' && action());
    return !action().disabled;
  };
  assert.equal(locked('1'), false, 'a missing conversation binding is not denied access');
  assert.equal(await opens('1'), false, 'absence does not create a chat target');
  assert.equal(locked('2'), true, 'a Project the user may not read is locked');
  assert.equal(card('2').querySelector('[data-agent-menu]').disabled, true);
  assert.equal(locked('3'), false);
  assert.equal(await opens('3'), true);
  assert.deepEqual(page.errors, []);
});

test('sidebar applies each catalog or shortcut change once and defers events during a mutation', () => {
  const {loadWorkbenchModule, createWorkbenchModule} = require('./lineage_workbench_modules.cjs');
  const module = loadWorkbenchModule('lineage_workbench_sidebar_snapshot.mjs', {
    PortalRefreshCoordinator: {create: options => options},
  });
  const state = {lineages: [], sidebarShortcutResidents: [], residentSidebarMutationDepth: 0};
  let renders = 0, chatRefreshes = 0;
  const sidebar = createWorkbenchModule(module, 'createSidebarSnapshot', {
    state, renderAgentList() { renders++; },
    currentAgentChatPanel: () => ({refreshView() { chatRefreshes++; }}),
  });
  const apply = sidebar.residentSidebarRefreshCoordinator.apply;
  const snapshot = allowed => ({
    ready: true, lineages: [{lineage_id: LINEAGE, allows: {edit: allowed}}],
    residents: [{resident_id: AMA, lineage_id: LINEAGE}],
  });
  assert.equal(apply(snapshot(true)), true);
  assert.equal(apply(snapshot(true)), false);
  assert.equal(renders, 1);
  sidebar.beginResidentSidebarMutation();
  apply(snapshot(true));
  apply(snapshot(false));
  assert.equal(renders, 1);
  sidebar.endResidentSidebarMutation();
  assert.equal(state.lineages[0].allows.edit, false);
  assert.equal(apply(snapshot(false)), false);
  assert.equal(renders, 2);
  const shortcuts = {residents: [{resident_id: AMA, title: 'Assistant'}],
    recommendation_resident: {resident_id: RECOMMENDER}, recommendation_status: 'available'};
  sidebar.applyResidentSidebarShortcuts(shortcuts);
  sidebar.applyResidentSidebarShortcuts(shortcuts);
  assert.equal(state.residents.length, 1);
  assert.equal(state.residents[0].lineage_id, LINEAGE);
  assert.equal(state.residents[0].title, 'Assistant');
  assert.equal(renders, 3);
  assert.equal(chatRefreshes, 1);
});

test('sidebar sorts by newest visible member, keeps leaders first and reads each time once per build', () => {
  const {loadWorkbenchModule, createWorkbenchModule} = require('./lineage_workbench_modules.cjs');
  let deleting = true, reads = 0;
  const module = loadWorkbenchModule('lineage_workbench_sidebar_targets.mjs', {
    PortalResidentService: {deletionState: id => ({deletion_pending: deleting && id === FACADE})},
  });
  const other = 'lineage_bbbbbbbbbbbb';
  const state = {query: '', projectFilter: 'all', lineages: [
    {lineage_id: LINEAGE, leader_resident_id: AMA}, {lineage_id: other},
  ], residents: [
    {resident_id: FACADE, lineage_id: LINEAGE, last_interaction_at: 30},
    {resident_id: AMA, lineage_id: LINEAGE, last_interaction_at: 10},
    {resident_id: RECOMMENDER, lineage_id: other, last_interaction_at: 20},
  ]};
  const {lineageSidebarRoots} = createWorkbenchModule(module, 'createSidebarTargets', {
    state, recentTimeMs: time => { reads++; return time; },
    isLineageLeaderResident: item => item.resident_id === AMA,
    residentExactId: item => item.resident_id, lineageIdForResident: item => item.lineage_id,
  });
  assert.equal(lineageSidebarRoots()[0].lineage_id, other);
  assert.equal(reads, 2);
  deleting = false;
  const first = lineageSidebarRoots()[0];
  assert.equal(first.lineage_id, LINEAGE);
  assert.deepEqual(Array.from(first._lineageSidebarResidents, member => member.resident_id), [AMA, FACADE]);
  assert.equal(reads, 5);
});

test('combined navigation and favorites share one grouping and rail update per refresh', async t => {
  const page = await startWorkbenchPage({answers: {'/api/me': {username: 'fixture'}},
    instructions: {GetResidentSidebar: () => ({ready: true, lineages: [], residents: []})}});
  t.after(page.close);
  const dependencies = page.parts.PortalLineageWorkbenchSidebar.dependencies;
  const {state} = dependencies;
  await page.until(() => state.loadAllComplete);
  const child = {lineage_id: LINEAGE, title: 'Shared', leader_resident_id: AMA, resident_id: AMA};
  state.lineages = [child];
  state.residents = [{lineage_id: LINEAGE, resident_id: AMA}];
  state.principalHierarchy = {projects: [{project_id: 'alpha', title: 'Alpha', lineages: [child]}]};
  state.residentProjectGroups['lineage:alpha'] = true;
  state.favoriteAgentIds = new Set(['lineage:' + LINEAGE]);
  let times = 0, rails = 0;
  const {namespace: {default: factory}} = await page.importFeatureModule('/static/lineage_workbench_sidebar.mjs');
  const sidebar = factory.createSidebar({...dependencies,
    recentTimeMs: () => ++times, renderActivityRecentRail: () => { rails++; }});
  sidebar.renderAgentList({includeFavorites: true});
  for (const id of ['agentList', 'favoriteAgentList']) {
    assert.ok(page.document.querySelector('#' + id + ' [data-lineage-card="' + LINEAGE + '"]'));
  }
  assert.equal(times, 1);
  assert.equal(rails, 1);
  state.favoriteAgentIds.clear();
  sidebar.renderFavoriteList();
  assert.equal(times, 1, 'empty favorites need no Lineage grouping');
  assert.equal(rails, 2, 'a standalone render still updates the rail');
});
