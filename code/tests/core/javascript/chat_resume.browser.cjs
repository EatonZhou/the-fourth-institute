'use strict';
const assert = require('node:assert/strict');
const path = require('node:path');
module.exports = async ({ page, output }) => {
  await page.evaluate(() => {
    window.PortalIdentity = { load: async () => {}, username: () => 'reader' };
    window.calls = []; window.pending = []; window.gated = false;
    window.PortalResidentProjection = { load: async id => ({ resident: { resident_id: id },
      chat_workspace: { schema: 'portal.chat_workspace.v3', target: { kind: 'resident', id }, composer: { can_send: true } } }), subscribe: () => () => {} };
    window.PortalResidentService = {
      snapshot: async (id, { historyLimit }) => {
        calls.push({ id, historyLimit });
        const running = id === 'resident_222222222222';
        const value = { resident: { resident_id: id }, cursor: 1, state: { work_state: running ? 'running' : 'idle' },
          controls: { can_send: true, can_stop: running },
          messages: Array.from({ length: Math.min(historyLimit, 20) }, (_, n) => ({ message_id: id + '-message' + (n || ''), role: 'user', content_parts: [{ type: 'text', text: '已打开的会话 ' + id + '\n' + '可恢复的阅读位置\n'.repeat(6) }] })),
          input_states: [], queue: { items: [] }, activities: [], next_page_token: id === 'resident_222222222222' ? 'opaque-page' : '' };
        return gated ? new Promise((resolve, reject) => pending.push({ resolve, reject, value })) : value;
      },
      conversationMessages: async (id, { pageToken, limit }) => {
        window.olderRequest = { id, pageToken, limit };
        return { resident_id: id, next_page_token: '', input_states: [], messages: Array.from({ length: limit },
          (_, i) => ({ message_id: 'earlier-' + i, role: 'user', content_parts: [{ type: 'text', text: '更早的消息 ' + i }] })) };
      },
      inputHistory: async () => ({ entries: [] }), runtimeSettings: async () => ({ settings: {} }), runtimeCatalog: async () => ({})
    };
    window.panel = PortalChatWorkspace.panelPackage.create({ root: document.getElementById('chat'), id: 'resume', autoLoad: false, deferReadUntilAttached: true });
    window.open = id => panel.setResident({ resident_id: id }, { load: true });
  });
  await page.evaluate(async () => {
    const reader = PortalChatWorkspace.prepareResidentConversation('resident_111111111111');
    try { await open('resident_111111111111'); } finally { reader.destroy(); }
  });
  assert.deepEqual(await page.evaluate(() => calls), [{ id: 'resident_111111111111', historyLimit: 16 }]);
  const adopted = await page.evaluate(() => {
    const row = panel.root.querySelector('[data-message-key]');
    const original = panel;
    const adopt = () => PortalChatWorkspace.panelPackage.create({ takeOpeningPanel: () => original });
    panel = adopt();
    return [panel === original && adopt() === panel, !!row && panel.root.contains(row), calls.length];
  });
  assert.deepEqual(adopted, [true, true, 1]);
  await page.locator('[data-message-key="resident_111111111111-message8"]').scrollIntoViewIfNeeded();
  await page.locator('.paneBody').first().hover(); await page.mouse.wheel(0, -20); await page.waitForTimeout(100);
  const anchorY = await page.locator('[data-message-key="resident_111111111111-message8"]').evaluate(n => n.getBoundingClientRect().top);
  // Opening the next target must reconcile Stop exactly once per full contract.
  const stop = await page.evaluate(async () => {
    const reconcile = panel.pendingTurnStopCapability;
    let count = 0;
    panel.pendingTurnStopCapability = function (...args) { count++; return reconcile.apply(this, args); };
    try {
      await open('resident_222222222222');
      return [count, panel.workspace.state.composer.can_stop];
    } finally { delete panel.pendingTurnStopCapability; }
  });
  assert.deepEqual(stop, [1, true]);
  assert.equal(await page.evaluate(() => panel.protocol.snapshot().messages.length), 16);
  await page.evaluate(async () => { await panel.loadOlder(); });
  assert.deepEqual(await page.evaluate(() => olderRequest), { id: 'resident_222222222222', pageToken: 'opaque-page', limit: 50 });
  assert.equal(await page.evaluate(() => panel.protocol.snapshot().messages.length), 66);
  await page.evaluate(() => open('resident_333333333333'));
  assert.equal(await page.evaluate(() => panel.workspace.state.composer.can_stop), false);
  const restored = await page.evaluate(async () => {
    gated = true; const start = performance.now(); await open('resident_111111111111');
    return { elapsed: performance.now() - start, cached: panel.protocol.snapshot().cache_restored, calls: calls.length, pending: pending.length };
  });
  assert.equal(restored.cached, true); assert.equal(restored.pending, 1); assert.equal(restored.calls, 4);
  assert.equal(await page.evaluate(() => panel.protocol.snapshot().controls.can_send), false);
  assert(Math.abs(await page.locator('[data-message-key="resident_111111111111-message8"]').evaluate(n => n.getBoundingClientRect().top) - anchorY) < 2);
  assert(await page.locator('[data-message-key="resident_111111111111-message"]').count());
  if (output) await page.screenshot({ path: path.join(output, 'cache-before-network.png') });
  for (const id of ['resident_222222222222', 'resident_333333333333', 'resident_111111111111',
    'resident_222222222222', 'resident_333333333333', 'resident_111111111111']) {
    await page.evaluate(id => open(id), id);
    assert.equal(await page.evaluate(() => panel.protocol.snapshot().cache_restored), true);
    assert.equal(await page.evaluate(() => panel.protocol.snapshot().controls.can_send), false);
  }
  await page.evaluate(() => pending.splice(0, pending.length - 1).forEach(p => p.resolve(p.value)));
  await page.waitForTimeout(50);
  assert.equal(await page.evaluate(() => panel.protocol.snapshot().cache_restored), true, 'abandoned refreshes cannot authorize the current target');
  assert(Math.abs(await page.locator('[data-message-key="resident_111111111111-message8"]').evaluate(n => n.getBoundingClientRect().top) - anchorY) < 2);
  await page.evaluate(() => { const p = pending.shift(); p.value.messages[0].content_parts[0].text = '权威更新后的内容'; p.resolve(p.value); });
  await page.waitForFunction(() => !panel.protocol.snapshot().cache_restored);
  assert((await page.locator('[data-message-key="resident_111111111111-message"]').textContent()).includes('权威更新'));
  // Return to B, then revoke its access during the asynchronous refresh.
  await page.evaluate(() => open('resident_222222222222'));
  await page.evaluate(() => pending.shift().reject(Object.assign(new Error('denied'), { status: 403 })));
  await page.waitForFunction(() => panel.protocol === null);
  assert.equal(await page.locator('[data-message-key="resident_222222222222-message"]').count(), 0);
  // A rejected target must perform a new read, never restore its cached body.
  await page.evaluate(() => { window.reopen = open('resident_222222222222').catch(e => e.message); });
  await page.waitForFunction(() => pending.length === 1);
  assert.equal(await page.evaluate(() => panel.protocol?.snapshot()?.cache_restored || false), false);
  await page.evaluate(() => { const p = pending.shift(); p.resolve(p.value); });
  await page.evaluate(() => reopen);
  await page.evaluate(() => { panel.protocol.destroy(); panel.protocol = null; window.dispatchEvent(new Event('portal:identity-changed')); window.reopen = open('resident_111111111111'); });
  await page.waitForFunction(() => pending.length === 1);
  assert.equal(await page.evaluate(() => panel.protocol?.snapshot()?.cache_restored || false), false);
  await page.evaluate(() => { const p = pending.shift(); p.resolve(p.value); });
  await page.evaluate(() => reopen);
  const boundaries = await page.evaluate(async () => {
    gated = false;
    const acquire = id => PortalResidentProtocol.acquire(id, () => {}, { load: false });
    const first = acquire('private');
    const live = await first.load({ historyLimit: 2 });
    first.destroy();
    live.messages.length = 0;
    const next = acquire('private');
    const resumed = await next.load({ historyLimit: 2, resume: true });
    next.destroy();
    if (!resumed.cache_restored || resumed.messages.length !== 2) throw Error('mutable caller snapshot leaked into cache');
    const original = PortalResidentService.snapshot;
    PortalResidentService.snapshot = async (...args) => ({ ...await original(...args), extra: 'x'.repeat(2_000_001) });
    const large = acquire('large');
    await large.load({ historyLimit: 2 });
    large.destroy();
    PortalResidentService.snapshot = original;
    const retry = acquire('large');
    if ((await retry.load({ historyLimit: 2, resume: true })).cache_restored) throw Error('oversized snapshot retained');
    retry.destroy();
    // Idle snapshots are bounded independently of state-only subscriptions.
    for (let n = 0; n < 10; n++) {
      const sub = acquire('cache-' + n); await sub.load({ historyLimit: 2 }); sub.destroy();
    }
    let before = calls.length;
    let sub = acquire('cache-0'); await sub.load({ resume: true, historyLimit: 2 });
    const evicted = calls.length === before + 1; sub.destroy();
    const now = Date.now; Date.now = () => now() + 6 * 60 * 1000;
    before = calls.length; sub = acquire('cache-9'); await sub.load({ resume: true, historyLimit: 2 });
    const expired = calls.length === before + 1; sub.destroy(); Date.now = now;
    sub = acquire('expiry-repeat'); await sub.load({ historyLimit: 2 }); sub.destroy();
    Date.now = () => now() + 4 * 60 * 1000;
    sub = acquire('expiry-repeat'); await sub.load({ resume: true, historyLimit: 2 }); sub.destroy();
    Date.now = () => now() + 6 * 60 * 1000;
    before = calls.length; sub = acquire('expiry-repeat'); await sub.load({ resume: true, historyLimit: 2 });
    const repeatExpired = calls.length === before + 1; sub.destroy(); Date.now = now;
    // A refresh finishing after navigation cannot replace the new window.
    sub = acquire('late'); await sub.load({ historyLimit: 2 }); sub.destroy();
    sub = acquire('late'); await sub.load({ resume: true, historyLimit: 2 });
    gated = true; const late = sub.load({ force: true }).catch(e => e.name);
    await new Promise(resolve => setTimeout(resolve, 0)); sub.destroy();
    const p = pending.shift(); p.resolve(p.value);
    const result = await late; gated = false;
    return { evicted, expired, repeatExpired, late: result };
  });
  assert.deepEqual(boundaries, { evicted: true, expired: true, repeatExpired: true, late: 'AbortError' });
  // Host visibility and conversation changes are independent. Showing a
  // hidden panel must revalidate progress once, without accumulating observers.
  const visibility = await page.evaluate(async () => {
    let active = 0;
    panel.hide();
    window.PortalConversationStore = {
      entry: () => null,
      subscribe: () => { active++; return () => { active--; }; },
    };
    const before = calls.length;
    panel.show(); panel.show();
    await new Promise(resolve => requestAnimationFrame(resolve));
    const shown = active;
    panel.hide(); panel.hide();
    const hidden = active;
    panel.destroy(); panel.destroy();
    return { shown, hidden, disposed: active, refreshes: calls.length - before };
  });
  assert.deepEqual(visibility, { shown: 1, hidden: 0, disposed: 0, refreshes: 1 });
  console.log(JSON.stringify({ restored, checks: ['A-B-A visible before network', 'one background read', 'fresh body replaces cache', '403 removes body and cache', 'identity clears retained snapshots'] }));
};
