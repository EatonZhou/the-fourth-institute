// Unit coverage for the fixture observer; native execution is exercised by TAU.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const test = require('node:test');
const {exercise} = require('./linux_release_session_recovery.cjs');

test('aligns a service cycle to original inputs, equal text and completed replies', async t => {
  const base = fs.mkdtempSync(path.join(os.tmpdir(), 'native-counts-'));
  t.after(() => fs.rmSync(base, {recursive: true, force: true}));
  fs.mkdirSync(path.join(base, 'evidence'));
  const resident = {resident_id: 'resident_aaaaaaaaaaaa'};
  const state = {base, name: 'tau-linux-aaaaaaaaaa'};
  const messages = ['first', 'same', 'same'].map((text, i) => ({
    role: 'user', message_id: 'msg_' + String(i).padStart(32, '0'), content_parts: [{type: 'text', text}],
  }));
  const ids = messages.map(row => row.message_id);
  const replies = ids.map(id => ({role: 'assistant', message_id: 'reply-' + id,
    content_parts: [{type: 'text', text: 'done'}]}));
  let history = messages;
  let completed = false;
  const context = {request: {async post(_, {data}) {
    const id = data.arguments.message_id;
    let result;
    switch (data.instruction) {
      case 'GetConversation': result = {resident, messages: history, cursor: 7}; break;
      case 'GetMessage': result = {message: messages.find(row => row.message_id === id)}; break;
      case 'GetInputState':
        result = {input_state: {state: completed ? 'completed' : 'running',
          reply_message_ids: completed ? ['reply-' + id] : []}};
        break;
      default: throw new Error('Unexpected instruction ' + data.instruction);
    }
    return {ok: () => true, status: () => 200, json: async () => ({status: 'committed', result})};
  }}};
  const observe = scenario => exercise({scenario, context, state, origin: 'http://fixture.invalid',
    target: resident.resident_id, messageIds: ids});
  await observe('native-before');
  await assert.rejects(observe('native-after'), {code: 'ENOENT'});
  fs.writeFileSync(path.join(base, 'evidence/society-cycle.json'), JSON.stringify({
    instance: state.name, before: {InvocationID: 'first'}, stopped: {ActiveState: 'inactive'},
    after: {ActiveState: 'active', InvocationID: 'second'},
  }));
  await assert.rejects(observe('native-after'), /original has not completed/);
  completed = true;
  history = [...messages, ...replies];
  const result = await observe('native-after');
  assert.deepEqual(result.observations.map(row => row.count), [1, 1, 1]);
  history = [...messages, ...replies.slice(1)];
  await assert.rejects(observe('native-after'), /missing or duplicate reply/);
  history = [...messages.slice(1), ...replies];
  await assert.rejects(observe('native-after'), /missing original/);
  history = [...messages, ...replies, messages[1]];
  await assert.rejects(observe('native-after'), /duplicate original/);
  history = [...messages, ...replies, {...messages[1], message_id: 'different-id'}];
  await assert.rejects(observe('native-after'), {code: 'ERR_ASSERTION'});
  history = [...messages, ...replies];
  messages[0].content_parts[0].text = 'changed after service recovery';
  await assert.rejects(observe('native-after'), {code: 'ERR_ASSERTION'});
});
