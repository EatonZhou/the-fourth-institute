const assert = require("node:assert/strict");
const {test} = require("node:test");
const {staticPath} = require("../../support/frontend_fixture_paths.cjs");

test("content subscriptions filter IDs, repair, reload after transport loss and dispose", async () => {
  const timers = new Map();
  let next = 0, reads = 0;
  global.setTimeout = (callback, delay) => { timers.set(++next, {callback, delay}); return next; };
  global.clearTimeout = id => timers.delete(id);
  global.window = Object.assign(new EventTarget(), {
    EventSource: class {}, PortalEvents: {isConnected: () => true},
  });
  global.document = Object.assign(new EventTarget(), {hidden: false});
  require(staticPath("portal_refresh_coordinator.js"));
  const dispatch = (type, detail) => window.dispatchEvent(new CustomEvent(type, {detail}));
  async function fire(delay) {
    const entry = [...timers].find(([, timer]) => timer.delay === delay);
    assert.ok(entry, "missing timer " + delay);
    timers.delete(entry[0]); entry[1].callback();
    await new Promise(setImmediate);
  }
  const stop = window.PortalRefreshCoordinator.watchContent("article_files", () => "A", () => ++reads);
  const delta = id => dispatch("portal:change", {domains: ["projection"], projection_changes: {article_files: {[id]: ["git"]}}});
  delta("B"); assert.deepEqual([...timers.values()].map(t => t.delay), [120000]);
  delta("A"); delta("A"); await fire(100); assert.equal(reads, 1);
  await fire(120000); assert.equal(reads, 2);
  dispatch("portal:events-error", {});
  dispatch("portal:events-ready", {snapshot_required: true});
  await fire(0); assert.equal(reads, 3);
  document.hidden = true; document.dispatchEvent(new Event("visibilitychange"));
  delta("A"); assert.equal(timers.size, 0);
  document.hidden = false; document.dispatchEvent(new Event("visibilitychange"));
  await fire(100); assert.equal(reads, 4);
  stop(); delta("A"); assert.equal(timers.size, 0);
});
