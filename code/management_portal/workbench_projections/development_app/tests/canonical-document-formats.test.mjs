import test from 'node:test';
import assert from 'node:assert/strict';
import { fixture, independentFixture, withLessons } from './test_tfi_projection_format_compatibility_architecture_fixtures.mjs';
import { createExplorationLoader } from '../src/architecture/exploration-data.js';
import { readLessonSources } from '../src/architecture/exploration-lessons.js';
import { readCatalogAttachment } from '../src/architecture/instruction-catalog-binding.js';
import { loadDiscoveredBatch } from '../src/architecture/discovery.js';

const labels = tag => [tag.replace(/^tfi\./, 'archive.'), tag + '\n', tag.replace(/\.v\d+$/, '.v999'), null];

test('model, delivery and catalog readers consume the declared content independently of its tag', async () => {
  for (const name of ['portal-architecture-exploration-manifest', 'portal-architecture-exploration',
    'portal-architecture-exploration-development-delivery', 'hatg-instruction-catalog-manifest',
    'hatg-instruction-catalog-snapshot', 'hatg-catalog-attachment']) {
    const tag = `tfi.${name}.v1`;
    for (const schema of labels(tag)) {
      const x = independentFixture({[tag]: schema}), pin = x.seal(), before = [...x.f.texts];
      await assert.doesNotReject(async () => {
        const loader = createExplorationLoader({resources:x.f.resources});
        const batch = name.endsWith('development-delivery') ? await loader.loadDelivery(x.f.delivery) : await loader.loadPair(x.pair);
        if (name.startsWith('hatg-')) await loader.catalog(batch, 'hatg', {catalogAttachment:pin});
      });
      assert.deepEqual([...x.f.texts], before);
    }
  }
});

test('lesson readers read lesson fields with independently changed manifest and body labels', async () => {
  for (const version of [1, 2]) {
    const f = fixture(), bundle = version === 1 ? withLessons(f) : independentFixture();
    const facts = version === 1 ? f : bundle.f;
    const attachment = bundle.seal(), pin = version === 1 ? attachment : bundle.attachment.lesson_sources;
    const read = {json: async ref => JSON.parse(facts.texts.get(ref.address))};
    assert.ok((await readLessonSources({read, pin, instructions:[{instruction:'Example'}]})).lessons.Example);
    for (const [ref, name] of [[pin, 'hatg-lesson-source-supplement-manifest'], [bundle.entry.artifact, 'hatg-lesson-source-supplement']]) {
      const original = facts.texts.get(ref.address), document = JSON.parse(original);
      for (const schema of [...labels(`tfi.${name}.v${version}`), `tfi.${name}.v${version === 1 ? 2 : 1}`]) {
        facts.texts.set(ref.address, JSON.stringify({...document, schema}));
        assert.ok((await readLessonSources({read, pin, instructions:[{instruction:'Example'}]})).lessons.Example);
      }
      facts.texts.set(ref.address, original);
    }
  }
});

test('discovery, evidence and attachment formats use the content addressed by their pointers', async () => {
  const expected = 'tfi.portal-architecture-discovery.v1';
  for (const schema of labels(expected)) {
    const root = {discovery_schema:schema, immutable_discovery:{address:'index'}};
    const readJSON = async () => ({schema, exploration:{status:'missing'}});
    assert.equal((await loadDiscoveredBatch(root,{readJSON})).exploration.status, 'missing');
  }
  for (const schema of labels('tfi.portal-architecture-evidence.v1')) {
    await assert.doesNotReject(loadDiscoveredBatch({immutable_manifest:{address:'evidence'}},
      {readJSON:async () => ({schema,snapshots:[]})}));
  }
  for (const schema of labels('tfi.hatg-catalog-attachment.v1')) {
    await assert.doesNotReject(readCatalogAttachment({pin:{address:'attachment'},
      read:{json:async () => ({schema,catalog_manifest:{address:'catalog'}})}}));
  }
});
