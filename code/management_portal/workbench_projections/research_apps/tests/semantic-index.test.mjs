import test from 'node:test';
import assert from 'node:assert/strict';
import { readExplorationIndex } from '../src/semantic/view.js';

const lineage = 'lineage_111111111111';
const workbench = 'workbench_222222222222';
const source = 'experiment_333333333333';
const markdown = index => ['```semantic-exploration-index', JSON.stringify(index), '```'].join('\n');

test('index identity precedes source authorization, independent of the format label', async () => {
  const index = { lineage_id: lineage, workbench_id: workbench, cells: {}, sources: { [source]: {} } };
  const calls = [];
  const session = { readable: async refs => { calls.push(refs); return new Set(); } };
  for (const schema of [undefined, 'another-label']) {
    const result = await readExplorationIndex(markdown({ ...index, schema }), session, lineage, workbench);
    assert.deepEqual(result.sources, {});
  }
  for (const override of [{ lineage_id: 'other' }, { workbench_id: 'other' }, { cells: [] }]) {
    assert.throws(() => readExplorationIndex(markdown({ ...index, ...override }), session, lineage, workbench));
  }
  assert.deepEqual(calls, [[source], [source]]);
});
