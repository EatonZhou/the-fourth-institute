'use strict';
const assert = require('node:assert/strict');
const test = require('node:test');
const vm = require('node:vm');
const { vmScript } = require('./hatg_module_vm.cjs');
const { findHatgFunction, hatgSources, overrideHatgFunctions, startHatgRuntime } = require('./hatg_modules.cjs');

const facade = 'resident_a', member = 'resident_b', peer = 'resident_c';
const lineageId = 'lineage_a';

function fixture() {
  const elements = new Map();
  function element(id) {
    if (id === 'hatgFrontier' || id === 'autoLayoutBtn') return null;
    if (!elements.has(id)) elements.set(id, {
      dataset: {}, style: {}, classList: { toggle() {} }, setAttribute() {},
      getBoundingClientRect: () => ({ width: 800, height: 600 }),
    });
    return elements.get(id);
  }
  const draws = [], patches = [], saves = [], calls = { projections: 0, layouts: 0, programs: 0 };
  let handlers;
  const context = vm.createContext({
    document: { querySelector: () => null, getElementById: element }, CSS: { escape: String },
    localStorage: { getItem: () => null }, requestAnimationFrame: callback => callback(),
    setTimeout: () => 1, clearTimeout() {},
    PortalIdentity: { username: () => 'alice', putUIAssociation: (_, key, value) => saves.push(value) },
    PortalI18n: { t: String, html: String.raw }, PortalUIPrimitives: { escapeHtml: String },
    PortalSocietyService: { createClient: () => ({}) },
    PortalResidentDiscoveryService: { createClient: () => ({}) },
    PortalLineageWorkbenchController: {},
    PortalHatgGraph: {
      computeBranchAwareLayout() { calls.layouts++; return new Map(); },
      createGraph(options) {
        handlers = options;
        return {
          render(model) { draws.push(model); },
          patchSelection(selection) { patches.push(selection); return true; },
        };
      },
    },
  });
  context.window = context;
  for (const file of ['portal_json.mjs', 'lineage_program.mjs']) vm.runInContext(vmScript(file), context);
  const program = context.PortalLineageProgram;
  context.PortalLineageProgram = {
    ...program, projectGraph(...args) { calls.programs++; return program.projectGraph(...args); },
  };
  const sources = hatgSources();
  // Count complete visibility passes without changing projection inputs or output.
  const original = sources['hatg_graph_projection.js'];
  const projection = findHatgFunction({ 'hatg_graph_projection.js': original }, 'graphVisibleModel');
  context.countPass = () => calls.projections++;
  const effects = ['renderControls', 'renderLineageHeader', 'renderProgramInspector',
    'renderRelationInspector', 'renderSeedInspector', 'renderProgramWireHint'];
  const { state, get } = startHatgRuntime(context, overrideHatgFunctions(sources, {
    ...Object.fromEntries(effects.map(name => [name, '() => {}'])),
    graphVisibleModel: '(...args) => { window.countPass(); return (' + projection.source + ')(...args); }',
  }));
  state.lineage = {
    lineage_id: lineageId, revision: 1, nodes: [facade, member, peer].map(id => ({
      id, kind: 'resident', title: id, x: 10, y: 10,
    })),
    function_blocks: [{ id: 'fbi_a', family: { facade, members: [member] }, elements: [] }],
    program: { components: [], wires: [] }, edges: [],
  };
  get('initHatgGraph')();
  return { state, get, handlers, calls, draws, patches, saves, element };
}

test('open, select, expand and select a Family member', async t => {
  const { get, draws, patches, calls, element, state } = fixture();
  get('renderLineageSurface')();
  const open = { ...calls };
  assert.deepEqual(Array.from(draws.at(-1).nodes, n => n.id), [facade, peer]);
  await get('selectNode')(peer, { notifyParent: false });
  const selected = { ...calls };
  assert.equal(element('graphFocusModeBtn').disabled, false);
  state.canvasSelectionAnchorId = peer;
  get('toggleFamilyFacade')({ id: facade });
  const expanded = { ...calls };
  assert.equal(state.canvasSelectionAnchorId, '');
  assert.equal(draws.at(-1).nodes.some(n => n.id === member), true);
  assert.equal(draws.at(-1).nodes.some(n => n.id === peer), false);
  await get('selectNode')(member, { notifyParent: false });
  const focused = { ...calls };
  get('toggleCanvasObjectSelection')(facade);
  t.diagnostic(JSON.stringify({ open, selected, expanded, focused, multi: calls, draws: draws.length }));
  assert.deepEqual(open, { projections: 1, layouts: 0, programs: 1 });
  assert.deepEqual(selected, open);
  assert.deepEqual(expanded, { projections: 2, layouts: 1, programs: 1 });
  assert.deepEqual(focused, expanded);
  assert.equal(patches[1].selectedNodeId, member);
  assert.equal(draws.length, 2);
  assert.deepEqual(calls, { projections: 3, layouts: 1, programs: 1 });
  assert.deepEqual([...state.selectedCanvasObjectIds], [member, facade]);
  get('toggleFamilyFacade')({ id: facade });
  assert.deepEqual([...state.selectedCanvasObjectIds], [facade]);
});

test('spotlight, pigeon links, one-hop navigation and rejected patches still redraw', async () => {
  const { state, get, draws } = fixture();
  const select = id => get('selectNode')(id, { notifyParent: false });
  state.expandedFamilyFacadeIds.add(facade);
  get('renderLineageSurface')();
  await select(facade);
  assert.equal(draws.at(-1).nodes.find(node => node.id === peer)._family_dimmed, true);
  await select(member);
  assert.ok(draws.at(-1).nodes.every(node => !node._family_dimmed));
  await get('selectProgramObject')('fbi_a');
  assert.equal(draws.at(-1).edges.filter(edge => edge.type === 'familyLink').length, 2);
  await select(peer);
  assert.equal(draws.at(-1).edges.length, 0);
  get('toggleGraphFocusMode')();
  await select(member);
  assert.deepEqual(Array.from(draws.at(-1).nodes, node => node.id), [member]);
  get('toggleGraphFocusMode')();
  state.graphController.patchSelection = () => false;
  await select(peer);
  assert.equal(draws.at(-1).selectedNodeId, peer);
});

test('drag invalidates copied coordinates only for a new position', t => {
  const { state, get, handlers, calls } = fixture();
  const node = get('graphVisibleModel')().nodes[0];
  for (const x of [20, 20, 30, 30]) {
    handlers.onNodeMove(node, { x, y: 10 });
    assert.equal(get('graphVisibleModel')().nodes[0].x, x);
  }
  t.diagnostic(JSON.stringify(calls));
  assert.equal(calls.programs, 3);
  state.lineage = { ...state.lineage, nodes: [{ ...node, x: 42 }] };
  assert.equal(get('graphVisibleModel')().nodes[0].x, 42);
});

test('Workspace drag keeps queued saves isolated and avoids per-frame map copies', async t => {
  const { state, get, handlers, saves } = fixture();
  state.graphViewMode = 'workspace';
  const node = { id: member, kind: 'workspace_resident' };
  const positions = () => get('hatgViewPreferences').get(lineageId).workspace_positions;
  get('scheduleHatgViewPreferenceSave')(lineageId, {
    workspace_positions: { [peer]: { x: 10, y: 20 } },
  });
  const pending = get('flushHatgViewPreferenceSave')(lineageId);
  const maps = new Set();
  for (let x = 0; x < 60; ++x) {
    handlers.onNodeMove(node, { x, y: 20 });
    maps.add(positions());
  }
  await pending;
  assert.equal(saves[0].workspace_positions[member], undefined);
  assert.equal(positions()[member].x, 59);
  assert.equal(positions()[peer].x, 10);
  handlers.onNodeMoveEnd({ ...node, x: 59, y: 20 });
  await get('flushHatgViewPreferenceSave')(lineageId);
  assert.equal(saves[1].workspace_positions[member].x, 59);
  t.diagnostic('position maps: ' + maps.size);
  assert.equal(maps.size, 1);
});
