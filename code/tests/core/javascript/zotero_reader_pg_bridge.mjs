import assert from 'node:assert/strict';
import {createPersistence} from '../../../management_portal/features/paper/reader_app/zotero_prototype/persistence.js';
import {readerOperations} from '../../../management_portal/features/paper/reader_app/reader_operations.js';
const endpoint = process.argv[2];
const document = {paper_id: 'paper_fixture', attachment_id: 'attachment_fixture', attachment_version: 'v1'};
const scope = {actorKey: 'alice', ...document};
let op = 0;
let drop = false;
let lostReceipt;

const client = {
  async execute(tool, operation, args, {idempotencyKey}) {
    const response = await fetch(endpoint + '/api/tools/execute', {
      method: 'POST',
      body: JSON.stringify({tool, operation, arguments: args, idempotency_key: idempotencyKey}),
    });
    const receipt = await response.json();
    if (!response.ok) throw Object.assign(Error(receipt.error.message), {status: response.status});
    if (operation === 'CommitPaperAnnotations' && drop) {
      drop = false;
      lostReceipt = receipt;
      throw Error('lost response');
    }
    if (lostReceipt && receipt.call_id === lostReceipt.call_id) {
      assert(receipt.replayed);
      assert.deepEqual(receipt.result, lostReceipt.result);
      lostReceipt = null;
    }
    return receipt.result;
  },
};
const transport = {actorKey: scope.actorKey, ...readerOperations(scope.actorKey, client)};

const call = (method, body) => transport[method](body);
const session = () => createPersistence({scope, transport, operationId: () => `bridge-${++op}`});
const a = session();
await a.load();
const full = {
  id: 'A', type: 'highlight',
  position: {pageIndex: 0, rects: [[1, 2, 30, 12]], nextPageRects: [[2, 3, 20, 13]]},
  image: 'retained-image', tags: [{name: 'keep'}], text: 'original', comment: 'first',
};
await a.save([full]);
const b = session();
await b.load();
await a.save([{id: 'A', onlyTextOrComment: true, comment: 'changed',
  position: {pageIndex: 9, rects: [[9, 9, 10, 10]]}, tags: []}]);
let view = await transport.read(document);
assert.deepEqual(view.annotations[0].position, full.position);
assert.deepEqual(view.annotations[0].tags, full.tags);
assert.equal(view.annotations[0].image, full.image);

drop = true;
await assert.rejects(a.save([{id: 'A', onlyTextOrComment: true, comment: 'committed but lost'}]), /lost/);
await a.save([{id: 'A', onlyTextOrComment: true, text: 'new text', comment: 'newer edit'}]);
assert.equal(lostReceipt, null);
await assert.rejects(b.save([{...full, comment: 'stale'}]), error => error.status === 409);
assert(b.snapshot().pending);

// Partial updates queued behind a full update use that confirmed geometry.
await Promise.all([
  a.save([{...full, position: {pageIndex: 1, rects: [[2, 3, 9, 11]]}}]),
  a.save([{id: 'A', onlyTextOrComment: true, comment: 'queued comment'}]),
]);
view = await transport.read(document);
assert.equal(view.annotations[0].position.pageIndex, 1);
assert.equal(view.annotations[0].comment, 'queued comment');
assert.equal(view.annotations[0].image, full.image);
await a.remove(['A']);await assert.rejects(a.save([{id:'A',onlyTextOrComment:true,comment:'no baseline'}]),/confirmed full record/);
view=await call('read',Object.fromEntries(Object.entries(scope).filter(([k])=>k!=='actorKey')));assert.equal(view.annotations.length,0);assert.equal(view.deleted_annotations[0].id,'A');
await assert.rejects(call('commit',{owner:'browser-owner'}));
assert.deepEqual(view.deleted_annotations, [{id: 'A', revision: view.revision}]);
console.log('PASS real PG bridge: materialization, queued geometry, delete, lost response/new edit replay, CAS, server-bound authentication');
