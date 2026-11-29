import test from 'node:test';
import assert from 'node:assert/strict';
import { matchesCurrentModuleMap } from '../src/shared/current-module-map.js';

test('map identity and modeling generation bind independently of document labels', () => {
  const map = {ref:'current-map', modelVersion:2};
  for (const schema of [undefined, 'archive.map.v1', 'unknown']) {
    assert.ok(matchesCurrentModuleMap({ref:map.ref, model_version:2, schema}, map));
  }
  assert.equal(matchesCurrentModuleMap({ref:'other-map', model_version:2}, map), false);
  assert.equal(matchesCurrentModuleMap({ref:map.ref, model_version:1}, map), false);
});
