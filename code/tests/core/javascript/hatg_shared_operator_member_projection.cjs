const { vmScript } = require('./hatg_module_vm.cjs');
const assert = require('node:assert/strict');
const vm = require('node:vm');

const context = {window: {PortalI18n: {t: value => value}}, structuredClone};
for (const file of ['portal_json.mjs', 'lineage_program.mjs']) vm.runInNewContext(vmScript(file), context);
const program = context.window.PortalLineageProgram;
const leader = {id: 'resident_aaaaaaaaaaaa', title: 'Ordinary Leader'};
const dedicated = {id: 'resident_bbbbbbbbbbbb', operator_executor: {component_id: 'reducer_cccccccccccc'}};
const components = [
  {id: 'filter_aaaaaaaaaaaa', kind: 'filter', config: {operator_implementation: 'resident', resident_executor_id: leader.id}},
  {id: 'selector_bbbbbbbbbbbb', kind: 'selector', config: {operator_implementation: 'resident', resident_executor_id: leader.id}},
  {id: 'reducer_cccccccccccc', kind: 'reducer', config: {operator_implementation: 'resident', resident_executor_id: dedicated.id}},
  {id: 'event_source_dddddddddddd', kind: 'event_source', config: {event_type: 'resident.work_finished'}},
];
const watch = {id: 'wire_eeeeeeeeeeee', kind: 'watch', source: components[3].id, source_port: 'watch', target: leader.id};
for (const retained of [components, components.slice(1)]) {
  const graph = program.projectGraph({components: retained, wires: [watch]}, [leader, dedicated]);
  assert.equal(graph.nodes.filter(node => node.id === leader.id).length, 1,
    'a shared ordinary member remains a graph node, including after one operator is deleted');
  assert.deepEqual(Array.from(graph.components,c=>c.kind), ['event_source']);
  assert.equal(graph.nodes.find(node => node.id === leader.id).primitive_kind, 'agent');
  assert.equal(graph.nodes.some(node => node.id === dedicated.id), true,
    'Resident identities remain visible without an operator projection');
  assert.equal(graph.edges.some(edge => edge.id === watch.id && edge.target === leader.id), true,
    'passive references to the ordinary Leader retain their target');
}
assert.equal(leader.operator_executor, undefined, 'projection does not assign dedicated ownership');
console.log('Shared ordinary operator members retain graph identity and references; retired operators are absent');
