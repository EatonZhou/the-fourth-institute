'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { JSDOM } = require('jsdom');
const { staticPath } = require('../../support/frontend_fixture_paths.cjs');

async function check() {
  const dom = new JSDOM('', { url: 'https://queue.fixture.invalid', runScripts: 'outside-only' });
  const w = dom.window;
  const resident_id = 'resident_111111111111';
  const input = { message_id: 'correction' };
  const other = { message_id: 'other' };
  let items = [input, other];
  let release, started;
  const reading = new Promise(resolve => { started = resolve; });
  const delayed = new Promise(resolve => { release = resolve; });
  let reads = 0;
  w.PortalIdentity = { username: () => 'viewer' };
  w.PortalEvents = { watchResident: () => () => {} };
  w.PortalResidentService = {
    snapshot: async () => {
      const snapshot = { resident: { resident_id }, cursor: 8, messages: [], state: {},
        controls: {}, queue: { items } };
      if (++reads === 2) {
        started();
        await delayed;
      }
      return snapshot;
    },
    injectInput: async () => {
      items = [other];
      return { resident_id, message_id: input.message_id, accepted: true, queue: { items } };
    },
  };
  w.eval(fs.readFileSync(staticPath('resident_protocol.js'), 'utf8'));
  const updates = [];
  const sub = w.PortalResidentProtocol.acquire(resident_id, update => {
    if (update.snapshot) updates.push(Array.from(update.snapshot.queue.items, item => item.message_id));
  }, { load: false });
  try {
    await sub.load();
    const oldRead = sub.load({ force: true });
    await reading;
    await w.PortalResidentProtocol.injectInput({ resident_id, message_id: input.message_id });
    const refresh = sub.load({ force: true });
    release();
    await Promise.all([oldRead, refresh]);
    assert.deepEqual(updates.slice(updates.findIndex(ids => ids.length === 1)), [['other'], ['other']]);
    assert.equal(reads, 3, 'read the committed queue after injection');
  } finally {
    sub.destroy();
    w.close();
  }
}
check().catch(error => { console.error(error); process.exitCode = 1; });
