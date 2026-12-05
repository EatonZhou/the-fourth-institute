import assert from 'node:assert/strict';
import {translateSelection} from '../../../../management_portal/features/paper/reader_app/translation_client.js';
const calls=[];
const operations = {
  translate: async request => {
    calls.push(request.operation_id);
    return {task_id:'bound',status:'queued',cache:'miss'};
  },
  translation: async id => {
    calls.push(id);
    return {task_id:'unexpected',status:'running'};
  },
};
await assert.rejects(translateSelection({
  selection:{text:'synthetic',document:{}}, mode:'auto', operationId:'one', principal:'fixture',
  operations, signal:new AbortController().signal,
}),/任务编号发生变化/);
assert.deepEqual(calls,['one','bound']);
