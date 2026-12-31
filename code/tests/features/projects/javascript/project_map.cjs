'use strict';
const { staticPath: fixtureStaticPath } = require("../../../support/frontend_fixture_paths.cjs");

const installFeatureToolFixture = require("../../../support/optional_feature_tool_fixture.cjs");
// The real research map page and its direction drawer in Chromium.
// Instructions are answered by fixtures and recorded; nothing reaches an instance.
const path = require('node:path'), assert = require('node:assert/strict');
const root = path.resolve(__dirname, "../../../../management_portal");
const { chromium } = require(path.resolve(__dirname, "../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));

const at = '2026-10-28T09:00:00Z';
const direction = (id, title, stance, extra = {}) => ({
  direction_id: id, parent_id: '', title, question: '', approach: '', stance, teams: [], expectation: '', conclusion: null,
  proposed_by: 'weihao', proposal_reason: '', created_at: at, created_by: 'weihao', updated_at: at, updated_by: 'weihao', ...extra,
});
const MAP = {
  project_id: 'Alpha', revision: 7, goal: 'Robots that learn new tasks in a day', layout: {}, layout_revision: 0,
  updated_at: at, updated_by: 'weihao',
  directions: [
    direction('direction_aaaaaaaaaaaa', 'Grasping', 'focus', { question: 'Can one policy grasp any object?', teams: ['lineage_bbbbbbbbbbbb'] }),
    direction('direction_bbbbbbbbbbbb', 'Tactile sensing', 'explore', { parent_id: 'direction_aaaaaaaaaaaa' }),
    direction('direction_cccccccccccc', 'Sim2Real', 'candidate', { proposed_by: 'resident_aaaaaaaaaaaa', proposal_reason: 'Three papers this week' }),
    direction('direction_dddddddddddd', 'Old idea', 'dropped'),
  ],
  relations: [{ from: 'direction_bbbbbbbbbbbb', to: 'direction_cccccccccccc', kind: 'builds_on' }],
  notes: [{ note_id: 'note_1', direction_id: 'direction_aaaaaaaaaaaa', kind: 'progress', text: 'Baseline grasps 80%', refs: [], noted_at: at, noted_by: 'resident_cccccccccccc', revision: 6 }],
  output_counts: { direction_aaaaaaaaaaaa: 54 },
  outputs: { direction_aaaaaaaaaaaa: [{ resource_id: 'decision_aaaaaaaaaaaa', resource_type: 'decision', title: 'Grasp design', url: '/resource/knowledge?item=decision_aaaaaaaaaaaa', modified_at: at }] },
};
const PROJECT = {
  project: { resource_id: 'Alpha', status: 'active', description: 'Alpha study', avatar: null },
  team: { project_resident_id: 'resident_aaaaaaaaaaaa', project_lineage_id: 'lineage_aaaaaaaaaaaa', resident_count: 9, running_resident_count: 1,
    lineages: [{ lineage_id: 'lineage_bbbbbbbbbbbb', title: 'Vision', leader_resident_id: 'resident_cccccccccccc', member_count: 4, running_count: 1 }] },
};
const HISTORY = [
  { revision: 1, goal: 'First goal', changed_at: '2026-10-20T09:00:00Z', changed_by: 'weihao', changes: [{ op: 'add_direction', direction_id: 'direction_aaaaaaaaaaaa', title: 'Grasping', stance: 'explore' }],
    directions: [{ direction_id: 'direction_aaaaaaaaaaaa', parent_id: '', title: 'Grasping', stance: 'explore', teams: [] }] },
  { revision: 2, changed_at: '2026-10-21T09:00:00Z', changed_by: 'resident_aaaaaaaaaaaa', changes: [{ op: 'add_direction', direction_id: 'direction_cccccccccccc', title: 'Sim2Real', stance: 'candidate' }],
    directions: [{ direction_id: 'direction_aaaaaaaaaaaa', parent_id: '', title: 'Grasping', stance: 'explore', teams: [] },
      { direction_id: 'direction_cccccccccccc', parent_id: '', title: 'Sim2Real', stance: 'candidate', teams: [] }] },
  { revision: 3, changed_at: '2026-10-22T09:00:00Z', changed_by: 'weihao', changes: [
    { op: 'update_direction', direction_id: 'direction_aaaaaaaaaaaa', fields: { stance: 'focus' } },
    { op: 'add_note', direction_id: 'direction_aaaaaaaaaaaa', kind: 'decision', text: '设为主攻' }],
    directions: [{ direction_id: 'direction_aaaaaaaaaaaa', parent_id: '', title: 'Grasping', stance: 'focus', teams: [] },
      { direction_id: 'direction_cccccccccccc', parent_id: '', title: 'Sim2Real', stance: 'candidate', teams: [] }] },
];

(async () => {
  const browser = await chromium.launch({ headless: true });
  const errors = [];
  try {
    const page = await browser.newPage({ viewport: { width: 1400, height: 900 } });
    page.on('pageerror', error => errors.push(error.message));
    await page.goto('about:blank');
    await page.addScriptTag({ path: fixtureStaticPath('portal_instruction_client.js') });
    await page.evaluate(({ map, project, history }) => {
      const tag = (parts, ...values) => String.raw({ raw: parts }, ...values);
      window.PortalI18n = { t: x => String(x), text: tag, html: tag, locale: () => 'zh-CN' };
      const escapeHtml = x => String(x ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
      window.PortalUIPrimitives = {
        escapeHtml, mountIcons() {}, randomUUID: () => 'fixture',
        asyncStateHtml: state => `<div class="portalAsyncState" data-state="${state.state}">${escapeHtml(state.title)}</div>`,
      };
      window.f = { calls: [], toasts: [], answers: [], conflict: false };
      window.PortalUI = {
        toast: (message, kind) => f.toasts.push([message, kind]),
        formatDateTime: value => String(value).slice(0, 10),
        prompt: async () => f.answers.shift() ?? null,
        confirm: async () => true,
      };
      window.PortalResourceRoutes = { routes: [{ resource_type: 'decision', detail_kind: 'knowledge' }] };
      window.PortalInstructionClient = { ...window.PortalInstructionClient, execute: async (name, args) => {
        f.calls.push([name, JSON.parse(JSON.stringify(args))]);
        if (f.intercept) {
          const result = await f.intercept(name, args);
          if (result !== undefined) return result;
        }
        if (f.large && name === 'GetProject') return { ...project, team: { lineages: f.large } };
        if (f.large && name === 'GetResearchMap' && args.include_outputs === false) {
          const teams = f.large.map(item => item.lineage_id);
          return { ...map, project_id:args.project_id, outputs:{}, output_counts:{}, notes: [], directions: [{ ...map.directions[0], teams }] };
        }
        if (f.large && args.resident_ids) {
          const resident_id = f.large.at(-1).leader_resident_id;
          const found = args.resident_ids.includes(resident_id);
          if (name === 'ListResidentStates') return { states: found ? [{ resident_id, state: { work_state: 'running' } }] : [] };
          if (name === 'GetResidentSummaries') return { summaries: found ? [{ resident_id, summary: { recent_results: ['Last team'] } }] : [] };
        }
        // f.hold keeps the slow reads (the team and the outputs) back while set.
        if (name === 'GetResearchMap' && args.include_outputs === false) return JSON.parse(JSON.stringify({ ...map, project_id:args.project_id, output_counts: {}, outputs: {} }));
        if (name === 'GetResearchMap' && args.view === 'outputs') {
          await f.hold;
          return { project_id: args.project_id, revision: f.outputRevision ?? map.revision,
            output_counts: map.output_counts, outputs: map.outputs };
        }
        if (name === 'GetProject') { await f.hold; return JSON.parse(JSON.stringify(project)); }
        if (name === 'ListResidentStates') return { states: [{ resident_id: 'resident_cccccccccccc', state: { work_state: 'running' } }] };
        if (name === 'GetResidentSummaries') return { summaries: [{ resident_id: 'resident_cccccccccccc', summary: { current_focus: 'Tuning the gripper', recent_results: [] } }] };
        if (name === 'ListResearchMapChanges') return args.cursor
          ? { changes: history.slice(1) } : { changes: history.slice(0, 1), next_cursor: '1' };
        if (name === 'UpdateResearchMapLayout') return { layout: args.positions, layout_revision: 1 };
        if (name === 'ApplyResearchMapChanges') {
          if (f.conflict) { f.conflict = false; throw Object.assign(new Error('changed'), { code: 'instruction.version_conflict' }); }
          return { revision: 8, created: args.changes.some(change => change.key) ? { [args.changes[0].key]: 'direction_eeeeeeeeeeee' } : {}, applied: args.changes };
        }
        return {};
      } };
    }, { map: MAP, project: PROJECT, history: HISTORY });
    await page.evaluate(installFeatureToolFixture);
    for (const name of ['project_common', 'project_map_layout', 'project_map_drawer', 'project_map']) {
      await page.addScriptTag({ path: fixtureStaticPath(name + '.js') });
    }
    await page.addStyleTag({ path: path.resolve(__dirname, "../../../../management_portal/static/project.css") });
    await page.addStyleTag({ path: path.resolve(__dirname, "../../../../management_portal/static/project_map.css") });
    await page.evaluate(async () => {
      document.body.innerHTML = '<main id="map" style="height:900px"></main>';
      f.selected = [];
      f.hold = new Promise(resolve => { f.release = resolve; });
      window.map = PortalProjectMap.create({ root: document.getElementById('map'), onSelectionChange: item => f.selected.push(item?.direction_id || ''),
        onTeam: team => { f.team = team.project_resident_id; } });
      await map.load('Alpha');
    });
    const applied = () => page.evaluate(() => f.calls.filter(([name]) => name === 'ApplyResearchMapChanges').map(([, args]) => args));
    const lastApplied = async () => (await applied()).at(-1);
    const nodes = () => page.$$eval('[data-node]', items => items.map(item => [item.dataset.node, item.dataset.stance]));
    const quickReads = () => page.evaluate(() => f.calls.filter(([name, args]) => name === 'GetResearchMap' && args.include_outputs === false).length);

    // The directions are drawn at once; the team (GetProject without its resource count) and the outputs follow.
    assert.equal((await nodes()).length, 3);
    assert.equal(await page.$('[data-node="direction_aaaaaaaaaaaa"] .mapNodeCount'), null);
    assert.deepEqual(await page.evaluate(() => f.calls.filter(([name]) => name === 'GetProject').map(([, args]) => args)),
      [{ project_id: 'Alpha', view: 'team' }]);
    assert.deepEqual(await page.evaluate(() => f.calls.filter(([name]) => name === 'GetResearchMap').map(([, args]) => args)),
      [{ project_id: 'Alpha', include_outputs: false }, { project_id: 'Alpha', view: 'outputs' }]);
    await page.evaluate(() => f.release());
    await page.waitForFunction(() => f.team === 'resident_aaaaaaaaaaaa');

    // The map: dropped directions hidden until asked; the team's Leader is live on its direction.
    assert.deepEqual(await nodes(), [
      ['direction_aaaaaaaaaaaa', 'focus'], ['direction_bbbbbbbbbbbb', 'explore'], ['direction_cccccccccccc', 'candidate']]);
    assert.equal(await page.$eval('.mapGoal p', node => node.textContent), 'Robots that learn new tasks in a day');
    assert.equal(await page.$eval('.mapRevision', node => node.textContent.startsWith('修订 7')), true);
    await page.waitForSelector('[data-node="direction_aaaaaaaaaaaa"].is-running');
    await page.waitForSelector('[data-node="direction_aaaaaaaaaaaa"] .mapNodeCount');
    assert.equal(await page.$eval('[data-node="direction_aaaaaaaaaaaa"] .mapNodeCount', node => node.textContent), '54');
    assert.equal(await page.$eval('[data-node="direction_aaaaaaaaaaaa"] .mapNodeLine', node => node.textContent), 'Baseline grasps 80%');
    assert.equal(await page.$$eval('.mapRelation', items => items.length), 1);
    await page.check('[data-map-dropped]');
    assert.equal((await nodes()).length, 4);
    await page.uncheck('[data-map-dropped]');

    // A candidate on the map: accepting makes it explore with a decision; discarding drops it with one.
    await page.click('[data-accept="direction_cccccccccccc"]');
    await page.waitForFunction(() => f.calls.some(([name]) => name === 'ApplyResearchMapChanges'));
    assert.deepEqual(await lastApplied(), { project_id: 'Alpha', expected_revision: 7, changes: [
      { op: 'update_direction', direction_id: 'direction_cccccccccccc', fields: { stance: 'explore' } },
      { op: 'add_note', direction_id: 'direction_cccccccccccc', kind: 'decision', text: '接纳为探索' }] });
    await page.click('[data-node="direction_cccccccccccc"] [data-discard]');
    await page.waitForFunction(() => f.calls.filter(([name]) => name === 'ApplyResearchMapChanges').length === 2);
    assert.deepEqual((await lastApplied()).changes, [
      { op: 'update_direction', direction_id: 'direction_cccccccccccc', fields: { stance: 'dropped' } },
      { op: 'add_note', direction_id: 'direction_cccccccccccc', kind: 'decision', text: '丢弃了这个候选方向' }]);
    assert.equal(await page.isVisible('[data-map-drawer]'), false, 'buttons on a node do not open it');

    // Opening a direction: its question, team with the Leader's focus, and a timeline of notes and outputs.
    await page.click('[data-node="direction_aaaaaaaaaaaa"] .mapNodeTitle');
    await page.waitForSelector('.mapDrawer');
    assert.deepEqual(await page.evaluate(() => f.selected), ['direction_aaaaaaaaaaaa']);
    assert.equal(await page.$eval('.mapDrawer h3', node => node.textContent), 'Grasping');
    assert.equal(await page.$eval('.mapTeamFocus', node => node.textContent), 'Tuning the gripper');
    assert.equal(await page.getAttribute('.mapTeamHead a', 'href'),
      '/lineage?lineage=lineage_bbbbbbbbbbbb&resident=resident_cccccccccccc&open_chat=1');
    assert.deepEqual(await page.$$eval('.mapTimelineItem', items => items.map(item => item.dataset.kind)).then(kinds => kinds.sort()), ['output', 'progress']);

    // The people's stance is one decision on the map.
    await page.click('.mapDrawer [data-stance="watch"]');
    await page.waitForFunction(() => f.calls.filter(([name]) => name === 'ApplyResearchMapChanges').length === 3);
    assert.deepEqual((await lastApplied()).changes, [
      { op: 'update_direction', direction_id: 'direction_aaaaaaaaaaaa', fields: { stance: 'watch' } },
      { op: 'add_note', direction_id: 'direction_aaaaaaaaaaaa', kind: 'decision', text: '设为观望' }]);
    await page.evaluate(() => f.answers.push('One policy grasps 9 of 10 objects'));
    await page.click('.mapDrawer [data-conclude]');
    await page.waitForFunction(() => f.calls.filter(([name]) => name === 'ApplyResearchMapChanges').length === 4);
    assert.deepEqual((await lastApplied()).changes, [
      { op: 'update_direction', direction_id: 'direction_aaaaaaaaaaaa', fields: { stance: 'concluded', conclusion: 'One policy grasps 9 of 10 objects' } },
      { op: 'add_note', direction_id: 'direction_aaaaaaaaaaaa', kind: 'decision', text: '收束：One policy grasps 9 of 10 objects' }]);

    // Editing the direction sends only what changed; a note is one add_note.
    await page.click('.mapDrawer [data-edit]');
    await page.fill('.mapEditForm textarea[name="approach"]', 'Large-scale teleoperation data');
    await page.click('.mapEditForm button[type="submit"]');
    await page.waitForFunction(() => f.calls.filter(([name]) => name === 'ApplyResearchMapChanges').length === 5);
    assert.deepEqual((await lastApplied()).changes, [
      { op: 'update_direction', direction_id: 'direction_aaaaaaaaaaaa', fields: { approach: 'Large-scale teleoperation data' } }]);
    await page.fill('.mapNoteForm input[name="text"]', 'Check the new gripper first');
    await page.click('.mapNoteForm button[type="submit"]');
    await page.waitForFunction(() => f.calls.filter(([name]) => name === 'ApplyResearchMapChanges').length === 6);
    assert.deepEqual((await lastApplied()).changes, [
      { op: 'add_note', direction_id: 'direction_aaaaaaaaaaaa', kind: 'note', text: 'Check the new gripper first' }]);

    await page.waitForFunction(() => document.querySelector('[data-map-reads]').hidden);
    assert.equal(await page.inputValue('.mapNoteForm input'), '', 'the saved note must not be left ready for resubmission');

    // Handing a direction to a team: the map names it and its Leader hears it from the user.
    await page.evaluate(() => map.select('direction_bbbbbbbbbbbb'));
    await page.selectOption('.mapDrawer [data-team-pick]', 'lineage_bbbbbbbbbbbb');
    await page.waitForFunction(() => f.calls.some(([name]) => name === 'DeliverMessage'));
    assert.deepEqual((await lastApplied()).changes, [
      { op: 'update_direction', direction_id: 'direction_bbbbbbbbbbbb', fields: { teams: ['lineage_bbbbbbbbbbbb'] } },
      { op: 'add_note', direction_id: 'direction_bbbbbbbbbbbb', kind: 'decision', text: '交给团队「Vision」' }]);
    const delivered = await page.evaluate(() => f.calls.filter(([name]) => name === 'DeliverMessage').map(([, args]) => args));
    assert.equal(delivered[0].resident_id, 'resident_cccccccccccc');
    assert.equal(delivered[0].business_ref, 'direction_bbbbbbbbbbbb');
    assert.match(delivered[0].message.content_parts[0].text, /研究方向《Tactile sensing》（direction_bbbbbbbbbbbb）.*\/projects\?direction=direction_bbbbbbbbbbbb/);
    assert.match(delivered[0].message.content_parts[0].text, /links\.related/);

    // A new team is the Project Resident's job.
    await page.click('.mapDrawer [data-form-team]');
    await page.waitForFunction(() => f.calls.filter(([name]) => name === 'DeliverMessage').length === 2);
    const formed = await page.evaluate(() => f.calls.filter(([name]) => name === 'DeliverMessage').at(-1)[1]);
    assert.equal(formed.resident_id, 'resident_aaaaaaaaaaaa');
    assert.match(formed.message.content_parts[0].text, /CreateLineage 在项目 Alpha/);

    // Someone else changed the map first: read it again and say so.
    const reads = await quickReads();
    await page.evaluate(() => { f.conflict = true; });
    await page.fill('.mapNoteForm input[name="text"]', 'Late note');
    await page.click('.mapNoteForm button[type="submit"]');
    await page.waitForFunction(() => f.toasts.some(([, kind]) => kind === 'info'));
    assert.equal(await quickReads(), reads + 1);

    assert.equal(await page.inputValue('.mapNoteForm input'), 'Late note', 'a rejected note remains editable');

    // Only the submitted draft is consumed. A second submit while waiting is ignored.
    await page.evaluate(() => {
      f.intercept = name => name === 'ApplyResearchMapChanges'
        ? new Promise(resolve => { f.finishNote = () => resolve({revision:8}); }) : undefined;
      const form = document.querySelector('[data-note-form]');
      form.requestSubmit();
      form.requestSubmit();
      form.elements.text.value = 'Next draft';
    });
    await page.waitForFunction(() => f.finishNote);
    await page.evaluate(() => { f.intercept = null; f.finishNote(); });
    await page.waitForFunction(() => !document.querySelector('[data-note-form] button').disabled);
    assert.equal(await page.inputValue('.mapNoteForm input'), 'Next draft');
    assert.equal((await applied()).filter(a => a.changes.some(c => c.text === 'Late note')).length, 2);

    // A direction dragged keeps its place.
    await page.click('.mapDrawer [data-close]');
    const box = await page.$eval('[data-node="direction_cccccccccccc"] .mapNodeTitle', node => { const rect = node.getBoundingClientRect(); return { x: rect.x + rect.width / 2, y: rect.y + rect.height / 2 }; });
    await page.mouse.move(box.x, box.y);
    await page.mouse.down();
    await page.mouse.move(box.x + 60, box.y + 40, { steps: 4 });
    await page.mouse.up();
    await page.waitForFunction(() => f.calls.some(([name]) => name === 'UpdateResearchMapLayout'));
    const moved = await page.evaluate(() => f.calls.find(([name]) => name === 'UpdateResearchMapLayout')[1]);
    assert.deepEqual(Object.keys(moved.positions), ['direction_cccccccccccc']);

    // Replay: every revision on a timeline; the map shows each in turn and edits nothing.
    await page.click('[data-map-replay]');
    await page.waitForSelector('.mapReplay');
    assert.equal(await page.$$eval('.mapTick', ticks => ticks.length), 3);
    assert.equal(await page.$$eval('.mapTick.is-decision', ticks => ticks.length), 1);
    assert.deepEqual(await nodes(), [['direction_aaaaaaaaaaaa', 'focus'], ['direction_cccccccccccc', 'candidate']]);
    await page.click('[data-replay-index="0"]');
    assert.deepEqual(await nodes(), [['direction_aaaaaaaaaaaa', 'explore']]);
    assert.equal(await page.$eval('.mapGoal p', node => node.textContent), 'First goal');
    assert.equal(await page.$('.mapNodeCount'), null);
    assert.deepEqual(await page.evaluate(() => f.calls.filter(([name]) => name === 'ListResearchMapChanges')
      .map(([, args]) => [args.through_revision, args.cursor || ''])), [[7, ''], [7, '1']]);
    assert.equal(await page.$eval('.mapReplayInfo p', node => node.textContent), '新增「Grasping」（探索）');
    assert.equal(await page.$('[data-map-add]'), null, 'nothing is added while replaying');
    await page.click('[data-map-replay]');
    assert.equal(await page.$('.mapReplay'), null);
    assert.equal((await nodes()).length, 3);

    // A change published by someone else reloads the map.
    const before = await quickReads();
    await page.evaluate(() => window.dispatchEvent(new CustomEvent('portal:change', { detail: { projection_changes: { 'research-map': { Alpha: {} } } } })));
    await page.waitForFunction(count => f.calls.filter(([name, args]) => name === 'GetResearchMap' && args.include_outputs === false).length === count + 1, before);

    // Neither a newer nor an older output projection can replace the current map.
    for (const revision of [8, 6]) {
      await page.evaluate(async revision => { f.outputRevision = revision; await map.load('Alpha'); }, revision);
      assert.equal(await page.$('.mapNodeCount'), null);
      assert.equal(await page.evaluate(() => map.snapshot().map.revision), 7);
    }

    // A leader outside the initial batch can supply both live status and recent work.
    await page.evaluate(async () => {
      delete f.outputRevision;
      f.large = Array.from({ length: 129 }, (_, index) => {
        const id = index.toString(16).padStart(12, '0');
        return { lineage_id: 'lineage_' + id, title: id, leader_resident_id: 'resident_' + id };
      });
      f.batchStart = f.calls.length;
      await map.load('ManyTeams');
    });
    await page.waitForFunction(() => document.querySelector('.mapNodeLive') &&
      document.querySelector('.mapNodeLine')?.textContent === 'Last team');
    for (const name of ['ListResidentStates', 'GetResidentSummaries']) {
      assert.deepEqual(await page.evaluate(n => f.calls.slice(f.batchStart)
        .filter(([key]) => key === n).map(([, args]) => args.resident_ids.length), name), [128, 1]);
    }
    // A failed batch retains the prior snapshot. Its siblings complete once,
    // and a successful empty reply removes only the stale batch's values.
    await page.evaluate(async () => {
      f.busy = () => Object.assign(new Error('busy'), { status:503, retryable:true });
      f.denied = () => Object.assign(new Error('denied'), { status:403, code:'instruction.forbidden' });
      f.batchStart = f.calls.length;
      f.failOnce = new Set(['ListResidentStates','GetResidentSummaries']);
      f.intercept = (name, args) => {
        if (args.resident_ids?.length !== 1) return;
        if (f.failOnce.delete(name)) throw f.busy();
        return name === 'ListResidentStates' ? {states:[]} : {summaries:[]};
      };
      await map.load('ManyTeams');
    });
    const status = () => page.locator('[data-map-reads]').textContent();
    assert.match(await status(), /重试/);
    assert.ok(await page.$('.mapNodeLive'));
    assert.equal(await page.textContent('.mapNodeLine'), 'Last team');
    await page.waitForFunction(() => document.querySelector('[data-map-reads]').hidden);
    assert.equal(await page.$('.mapNodeLive'), null);
    assert.doesNotMatch(await page.textContent('[data-map-world]'), /Last team/);
    for (const name of ['ListResidentStates', 'GetResidentSummaries']) {
      assert.deepEqual(await page.evaluate(n => f.calls.slice(f.batchStart)
        .filter(([key]) => key === n).map(([, args]) => args.resident_ids.length), name), [128, 1, 1]);
    }
    await page.evaluate(async () => {
      delete f.large;
      f.batchStart = f.calls.length;
      f.failOnce = new Set(['GetProject','outputs','ListResidentStates']);
      f.intercept = (name, args) => {
        if (args.view === 'outputs') {
          if (f.failOnce.delete('outputs')) return {};
        } else if (f.failOnce.delete(name)) throw f.busy();
      };
      await map.load('Alpha', {selected:'direction_aaaaaaaaaaaa'});
    });
    assert.match(await status(), /团队.*重试/);
    assert.match(await status(), /产出.*重试/);
    assert.equal(await page.$('.mapNodeCount'), null);
    await page.waitForSelector('.mapTeamLive');
    assert.equal(await page.textContent('.mapNodeCount'), '54');
    assert.equal(await page.textContent('.mapTeamFocus'), 'Tuning the gripper');
    assert.equal(await status(), '');
    assert.deepEqual(await page.evaluate(() => f.calls.slice(f.batchStart)
      .map(([n,a]) => a.view === 'outputs' ? 'outputs' : n).sort()),
      ['GetResearchMap','GetProject','GetProject','outputs','outputs','ListResidentStates','ListResidentStates','GetResidentSummaries'].sort());

    // Transient team and output failures on refresh do not erase known data.
    await page.evaluate(async () => {
      f.failOnce = new Set(['GetProject','outputs']);
      await map.load('Alpha');
    });
    assert.equal(await page.textContent('.mapNodeCount'), '54');
    assert.equal(await page.textContent('.mapTeamFocus'), 'Tuning the gripper');
    assert.ok(await page.$('.mapTeamLive'));
    assert.match(await status(), /重试/);
    await page.fill('.mapNoteForm input[name="text"]', 'Unsent note');
    await page.waitForFunction(() => document.querySelector('[data-map-reads]').hidden);
    assert.equal(await page.inputValue('.mapNoteForm input[name="text"]'), 'Unsent note');

    // A reload supersedes a delayed successful scan even with the same revision.
    await page.evaluate(async () => {
      f.intercept = (_, args) => args.view === 'outputs' ? new Promise(resolve => { f.finishOld = resolve; }) : undefined;
      await map.load('Alpha');
      f.intercept = (_, args) => args.view === 'outputs' ? {revision:7, output_counts:{}, outputs:{}} : undefined;
      await map.load('Alpha');
      f.finishOld({revision:7, output_counts:{direction_aaaaaaaaaaaa:999}, outputs:{}});
    });
    assert.equal(await page.$('.mapNodeCount'), null);
    assert.equal(await status(), '');
    await page.evaluate(async () => {
      f.intercept = null;
      await map.load('Alpha');
      document.querySelector('[data-edit]').click();
      document.querySelector('[name="approach"]').value = 'Keep this draft';
      f.intercept = (name, args) => {
        if (name === 'GetProject' || args.view === 'outputs') throw f.denied();
      };
      await map.load('Alpha');
    });
    assert.equal(await page.evaluate(() => map.team()), null);
    assert.equal(await page.inputValue('[name="approach"]'), 'Keep this draft');
    await page.click('[data-edit-cancel]');
    assert.equal(await page.$('.mapNodeCount, .mapTeamLive, .mapTeamFocus, [data-kind="output"]'), null);
    assert.match(await status(), /读取失败/);
    assert.doesNotMatch(await status(), /重试/);

    // A late team and scheduled output retry must not cross project boundaries.
    await page.evaluate(async () => {
      f.intercept = (name, args) => {
        if (name === 'GetProject') return new Promise(resolve => { f.finishTeam = resolve; });
        if (args.view === 'outputs') throw f.busy();
      };
      await map.load('Alpha');
      f.intercept = null;
      f.batchStart = f.calls.length;
      await map.load('Beta');
      f.finishTeam({project:{},team:{project_resident_id:'old_team',lineages:[]}});
    });
    assert.equal(await page.evaluate(() => map.team().project_resident_id), 'resident_aaaaaaaaaaaa');
    assert.equal(await page.evaluate(() => map.snapshot().map.project_id), 'Beta');

    // A write encountering the same temporary outage must not be retried.
    await page.evaluate(async () => {
      f.intercept = (name, args) => {
        if (name === 'ApplyResearchMapChanges' || args.view === 'outputs') throw f.busy();
      };
      document.querySelector('[data-accept]').click();
    });
    await page.waitForFunction(() => f.toasts.at(-1)?.[0].includes('busy'));
    // Persistent failures stop after the bounded retries. No old Alpha retries
    // or extra writes can be emitted during that time.
    await page.evaluate(async () => {
      await map.load('Beta');
    });
    await page.waitForFunction(() => document.querySelector('[data-map-reads]').textContent === '产出 · 读取失败');
    const recent = await page.evaluate(() => f.calls.slice(f.batchStart));
    assert.equal(recent.filter(([,args]) => args.view === 'outputs').length, 4);
    assert.ok(recent.every(([,args]) => args.project_id !== 'Alpha'));
    assert.deepEqual(recent.map(([name]) => name).filter(name => !/^(Get|List)/.test(name)), ['ApplyResearchMapChanges']);
    assert.equal(await page.textContent('.mapNodeCount'), '54');

    // A service reconnect resumes failed reads without repeating the mutation.
    await page.evaluate(() => {
      f.intercept = () => {};
      f.beforeResume = f.calls.length;
      window.dispatchEvent(new CustomEvent('portal:events-ready', {detail:{reconnected:true}}));
    });
    await page.waitForFunction(() => f.calls.slice(f.beforeResume).some(([,args]) => args.view === 'outputs')
      && document.querySelector('[data-map-reads]').hidden);
    assert.equal(await page.evaluate(() => f.calls.slice(f.beforeResume).some(([name]) => !/^(Get|List)/.test(name))), false);

    // A transient failure of the structure itself recovers without clearing
    // the visible map. Hiding cancels a queued retry until reauthorization.
    await page.evaluate(() => {
      f.failStructure = true;
      f.intercept = (_, args) => {
        if (args.include_outputs === false && f.failStructure) { f.failStructure = false; throw f.busy(); }
      };
      f.recovery = map.load('Beta');
    });
    assert.match(await status(), /研究地图.*重试/);
    assert.ok(await page.$('.mapNodeLive'));
    await page.evaluate(() => f.recovery);
    assert.equal(await status(), '');
    await page.evaluate(async () => {
      f.intercept = (_, args) => { if (args.view === 'outputs') throw f.busy(); };
      await map.load('Beta');
      await map.setPresented(false);
      f.batchStart = f.calls.length;
      f.intercept = null;
    });
    await page.waitForTimeout(800);
    assert.equal(await page.evaluate(() => f.calls.length - f.batchStart), 0);
    await page.evaluate(() => map.setPresented(true));
    await page.waitForSelector('.mapNodeCount');

    for (const eventName of ['portal:identity-changed','portal:permissions-changed']) {
      await page.evaluate(async eventName => {
        f.intercept = (name, args) => args.view === 'outputs' ? new Promise(resolve => { f.finishOld = resolve; }) : undefined;
        await map.load('Alpha');
        window.dispatchEvent(new CustomEvent(eventName));
        f.finishOld({revision:7, output_counts:{direction_aaaaaaaaaaaa:999}, outputs:{}});
      }, eventName);
      assert.equal(await page.evaluate(() => map.snapshot().map), null);
      assert.equal(await page.evaluate(() => map.team()), null);
      assert.equal(await page.$('[data-node], .mapDrawer'), null);
    }
    await page.evaluate(async () => {
      f.intercept = null;
      await map.load('Alpha');
      f.intercept = (name, args) => {
        if (args.include_outputs === false) throw f.denied();
      };
      await map.load('Alpha').catch(error => { if (error.status !== 403) throw error; });
    });
    assert.equal(await page.$('[data-node]'), null);
    assert.equal(await page.evaluate(() => map.snapshot().map), null);
    await page.evaluate(async () => {
      f.intercept = (_, args) => args.view === 'outputs' ? new Promise(resolve => { f.finishOld = resolve; }) : undefined;
      await map.load('Alpha');
      map.destroy();
      f.finishOld({revision:7, output_counts:{direction_aaaaaaaaaaaa:999}, outputs:{}});
      f.intercept = null;
    });
    assert.equal(await page.$('.mapNodeCount'), null);

    // An empty map invites the first direction.
    await page.evaluate(async () => {
      const execute = PortalToolClient.execute;
      PortalToolClient.execute = async (tool, name, args) => name === 'GetResearchMap'
        ? { project_id: args.project_id, revision: 0, goal: '', directions: [], relations: [], layout: {}, layout_revision: 0, notes: [], outputs: {} }
        : execute(tool, name, args);
      document.body.innerHTML = '<main id="empty" style="height:600px"></main>';
      window.empty = PortalProjectMap.create({ root: document.getElementById('empty') });
      await empty.load('Beta');
      f.answers.push({ value: 'World models', choice: 'focus' });
    });
    await page.click('.mapEmpty [data-map-add]');
    await page.waitForFunction(() => f.calls.filter(([name]) => name === 'ApplyResearchMapChanges').at(-1)[1].project_id === 'Beta');
    assert.deepEqual(await lastApplied(), { project_id: 'Beta', expected_revision: 0, changes: [
      { op: 'add_direction', key: 'new', title: 'World models', stance: 'focus' }] });

    // In English the map, the drawer and the replay carry no untranslated Chinese.
    const english = await browser.newPage({ viewport: { width: 1400, height: 900 } });
    english.on('pageerror', error => errors.push(error.message));
    await english.goto('about:blank');
    await english.evaluate(() => { window.__PORTAL_LANGUAGE__ = 'en'; window.PortalCompatibility = { identifier: name => `portal-${name}` }; });
    for (const name of ['portal_text', 'portal_translations', 'portal_i18n', 'portal_instruction_client']) {
      await english.addScriptTag({ path: fixtureStaticPath(name + '.js') });
    }
    await english.evaluate(({ map, project, history }) => {
      const escapeHtml = x => String(x ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
      window.PortalUIPrimitives = { escapeHtml, mountIcons() {}, randomUUID: () => 'fixture', asyncStateHtml: state => `<div>${escapeHtml(state.title)}</div>` };
      window.PortalUI = { toast() {}, formatDateTime: value => String(value).slice(0, 10), prompt: async () => null, confirm: async () => true };
      window.PortalResourceRoutes = { routes: [{ resource_type: 'decision', detail_kind: 'knowledge' }] };
      const answers = { GetResearchMap: map, GetProject: project, ListResearchMapChanges: { changes: history },
        ListResidentStates: { states: [{ resident_id: 'resident_cccccccccccc', state: { work_state: 'running' } }] },
        GetResidentSummaries: { summaries: [] } };
      window.PortalInstructionClient = { ...window.PortalInstructionClient, execute: async name => JSON.parse(JSON.stringify(answers[name] || {})) };
    }, { map: MAP, project: PROJECT,
      history: HISTORY.map(entry => ({ ...entry, changes: entry.changes.map(change => change.op === 'add_note' ? { ...change, text: 'decided' } : change) })) });
    await english.evaluate(installFeatureToolFixture);
    for (const name of ['project_common', 'project_map_layout', 'project_map_drawer', 'project_map']) {
      await english.addScriptTag({ path: fixtureStaticPath(name + '.js') });
    }
    const chinese = () => english.evaluate(() => {
      const found = [];
      const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
      while (walker.nextNode()) if (/[一-鿿]/.test(walker.currentNode.nodeValue)) found.push(walker.currentNode.nodeValue.trim());
      for (const node of document.body.querySelectorAll('[title],[aria-label],[placeholder]')) {
        for (const name of ['title', 'aria-label', 'placeholder']) if (/[一-鿿]/.test(node.getAttribute(name) || '')) found.push(`${name}=${node.getAttribute(name)}`);
      }
      return found;
    });
    await english.evaluate(async () => {
      document.body.innerHTML = '<main id="map" style="height:900px"></main>';
      window.map = PortalProjectMap.create({ root: document.getElementById('map') });
      await map.load('Alpha');
      map.select('direction_aaaaaaaaaaaa');
    });
    await english.waitForSelector('.mapDrawer .mapTeamLive');
    await english.check('[data-map-dropped]');
    assert.deepEqual(await chinese(), []);
    await english.evaluate(() => map.select('direction_cccccccccccc'));
    assert.deepEqual(await chinese(), []);
    await english.click('[data-map-replay]');
    await english.waitForSelector('.mapReplay');
    assert.deepEqual(await chinese(), []);
    assert.deepEqual(errors, []);
    console.log('PASS project map');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
