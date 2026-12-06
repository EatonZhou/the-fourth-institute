'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
const {JSDOM} = require('jsdom');
const {nativeScript} = require('../../support/native_fixture_modules.cjs');
const dom = new JSDOM('<main></main>', {runScripts: 'outside-only'});
const w = dom.window;
const tick = () => new Promise(resolve => setImmediate(resolve));
const deferred = () => { let resolve, reject; const promise = new Promise((a, b) => { resolve = a; reject = b; }); return {promise, resolve, reject}; };
const empty = () => ({muted_member_ids: [], solo_member_id: ''});
let policy = empty(), save, snapshot, delayedRead;
const watchers = new Set(), errors = [];
let writes = 0, reads = 0, snapshotReads = 0;
w.PortalUI = {toast: error => errors.push(error)};
w.PortalResidentProjection = {
  subscribe: (_, fn) => { watchers.add(fn); queueMicrotask(() => fn({detail: {}})); return () => watchers.delete(fn); },
  invalidate: () => watchers.forEach(fn => fn({detail: {}})),
};
w.PortalInstructionClient = {execute: async (name, args) => {
  if (name === 'GetLineage') return {lineage: {function_blocks: [{id: 'family', family: {facade: 'facade', members: ['member']}}]}};
  if (name === 'GetFamilyChatPreferences') {
    reads++;
    if (delayedRead && !delayedRead.used) {
      delayedRead.used = true;
      return delayedRead.promise;
    }
    return structuredClone(policy);
  }
  assert.equal(name, 'UpdateFamilyChatPreferences'); writes++;
  await save.promise;
  if (args.control === 'solo') policy.solo_member_id = args.enabled ? args.member_id : '';
  else {
    assert.equal(args.control, 'mute');
    const field = 'muted_member_ids';
    policy[field] = policy[field].filter(id => id !== args.member_id);
    if (args.enabled) policy[field].push(args.member_id);
  }
  return structuredClone(policy);
}};
w.PortalResidentProtocol = {loadSnapshot: () => { snapshotReads++; return snapshot.promise; }};
w.eval(nativeScript(path.resolve(__dirname, '../../../management_portal/static/chat_workspace_family_status.mjs'), 'PortalChatWorkspaceFamilyStatus'));
const api = w.PortalChatWorkspaceFamilyStatus.createFamilyStatus({escapeHtml: String, footerTime: String, sessionRestartActive: () => false});
const family = () => ({members: [{resident_id: 'member', title: 'Member'}], chat_preferences: structuredClone(policy)});
const root = w.document.createElement('div'); root.innerHTML = '<div data-family-reply-member="member"><span data-speaker-title="Member" data-family-reply-controls data-family-reply-chain=\'["member"]\'></span></div>';
w.document.body.append(root);
const reply = api.createFamilyReplyControls('facade', root);
reply.update(family());
const own = w.document.createElement('div'); w.document.body.append(own);
own.innerHTML = root.innerHTML;
const member = api.createFamilyReplyControls('facade', own);
member.update(family());
const button = host => host.querySelector('[data-family-mix="solo"]');
(async () => {
  await tick(); await tick();
  const original = button(root), ownOriginal = button(own), stale = family();
  // A read already in flight before the click must never overwrite the save.
  delayedRead = deferred(); w.PortalResidentProjection.invalidate(); await tick();
  save = deferred(); snapshot = deferred(); original.click(); await tick();
  assert.equal(button(root), original, 'pending save preserves the button DOM');
  assert.equal(button(own), ownOriginal, 'other views preserve their buttons too');
  ownOriginal.click(); assert.equal(writes, 1, 'pending writes are serialized across views');
  save.resolve(); await tick();
  assert.equal(button(root).getAttribute('aria-pressed'), 'true');
  assert.equal(button(own).getAttribute('aria-pressed'), 'true', 'all mounted controls share the saved state');
  reply.update(stale); await tick();
  assert.equal(button(root).getAttribute('aria-pressed'), 'true', 'old conversation projection cannot undo the save');
  delayedRead.resolve(empty()); delayedRead = null; await tick();
  assert.equal(button(own).getAttribute('aria-pressed'), 'true', 'pre-save read cannot undo the save');
  assert.equal(button(root).disabled, false, 'the save receipt unlocks Solo while history is still loading');
  const firstSnapshot = snapshot;
  snapshot = deferred();
  const readsWhileBlocked = snapshotReads;
  save = deferred();
  button(root).click();
  save.resolve(); await tick();
  assert.equal(button(root).getAttribute('aria-pressed'), 'false', 'a second save succeeds while history is blocked');
  assert.equal(snapshotReads, readsWhileBlocked, 'history reads stay serialized');
  firstSnapshot.resolve(); await tick();
  assert.equal(snapshotReads, readsWhileBlocked + 1, 'the second save gets a fresh history read');
  snapshot.resolve(); await tick();
  assert.equal(button(root).disabled, false);
  assert.equal(button(root), original);
  assert.equal(button(own), ownOriginal);
  // A rejected save keeps the last confirmed selection and allows retry.
  save = deferred(); snapshot = deferred(); original.click(); save.reject(new Error('save failed')); await tick();
  assert.equal(button(root).getAttribute('aria-pressed'), 'false');
  assert.equal(button(root).disabled, false);
  assert.deepEqual(errors, ['save failed']);
  save = deferred(); original.click(); save.resolve(); snapshot.resolve(); await tick();
  assert.equal(button(root).getAttribute('aria-pressed'), 'true');
  // The server has merged legacy excluded preferences into Mute.
  policy = {...empty(), muted_member_ids: ['member']};
  w.PortalResidentProjection.invalidate(); await tick();
  const mode = name => root.querySelector(`[data-family-mix="${name}"]`);
  const pressed = name => mode(name).getAttribute('aria-pressed');
  assert.equal(pressed('mute'), 'true');
  assert.equal(mode('exclude'), null, 'there is no independent Exclude control');
  assert.equal(root.querySelectorAll('[data-family-mix]').length, 2);
  assert.match(mode('mute').title, /隐藏.*排除后续自动路由.*Mailbox 通知不变/);
  assert.equal(mode('solo').disabled, false, 'Mute cannot restrict Solo');
  const change = async name => {
    save = deferred(); snapshot = deferred(); mode(name).click();
    save.resolve(); snapshot.resolve(); await tick();
  };
  await change('solo');
  assert.equal(pressed('solo'), 'true', 'muted member can be selected for Solo');
  await change('mute');
  assert.equal(pressed('mute'), 'false');
  assert.equal(pressed('solo'), 'true', 'Mute never clears Solo');
  await change('mute');
  await change('solo');
  assert.equal(pressed('solo'), 'false');
  assert.equal(pressed('mute'), 'true', 'exiting Solo preserves Mute');
  // Fresh external changes remain observable after our mutation has finished.
  policy = {...empty(), solo_member_id: 'member'};
  w.PortalResidentProjection.invalidate(); await tick();
  assert.equal(button(root).getAttribute('aria-pressed'), 'true');
  // Unfamilize removes the facade while mounted reply controls may still
  // receive old conversation snapshots. The projection owns availability.
  delayedRead = deferred(); w.PortalResidentProjection.invalidate(); await tick();
  const beforeUnavailable = reads, errorCount = errors.length;
  for (const fn of watchers) fn({error: Object.assign(new Error('resident not found'), {status:404})});
  delayedRead.reject(Object.assign(new Error('resident not found'), {status:404}));
  delayedRead = null;
  reply.update({...family(), chat_preferences:null});
  for (const fn of watchers) fn({error: Object.assign(new Error('Resident has been deleted'), {code:'resident.deleted'})});
  await tick();
  assert.equal(reads, beforeUnavailable, 'unavailable projection must not dispatch more preference reads');
  assert.equal(errors.length, errorCount, 'late reads must not toast over the unavailable Chat');
  assert.equal(own.querySelector('[data-family-reply-controls]').hidden, true);
  // A recovered projection (for example after a transient read failure) can
  // restore the controls; an HTTP error alone is not a permanent tombstone.
  w.PortalResidentProjection.invalidate(); await tick();
  assert.equal(own.querySelector('[data-family-reply-controls]').hidden, false);
  assert.equal(reads, beforeUnavailable + 1);
  save = deferred(); snapshot = deferred(); original.click(); await tick();
  for (const fn of watchers) fn({error: Object.assign(new Error('Resident has been deleted'), {code:'resident.deleted'})});
  save.resolve(); await tick();
  assert.equal(own.querySelector('[data-family-reply-controls]').hidden, true, 'late preference save cannot revive a deleted facade');
  reply.destroy(); member.destroy(); assert.equal(watchers.size, 0);
  dom.window.close(); console.log('PASS: stable M/S nodes, shared saves, stale reads, rollback, external refresh, cleanup');
})().catch(error => { console.error(error); dom.window.close(); process.exitCode = 1; });
