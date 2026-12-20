"use strict";

const assert = require("node:assert/strict");
const test = require("node:test");

async function inspector(run) {
  const {default: check} = await import("../../../management_portal/static/portal_permission_schemes_check.mjs");
  const {default: editor} = await import("../../../management_portal/static/portal_permission_schemes_editor_events.mjs");
  const events = {};
  const state = {
    current: {active: true}, draft: {trees: {A: {nodes: [{id: "@read"}]}}}, vocabulary: {},
    checkInput: {principal: "alice", instruction: "@read", arguments: {resource_id: "Demo"}},
  };
  const deps = Object.fromEntries(editor.dependencies.map(key => [key, () => {}]));
  const root = {addEventListener: (key, fn) => { events[key] = fn; }};
  editor.createEditorEvents({...deps, state, root});
  return {state, input: (dataset, value) => events.input({target: {dataset, value}}),
    ...check.createCheck({...deps, state, dirty: () => false, render() {}, instructionNames: () => [],
      elementsOf: () => [], t: x => x, tx: x => x, esc: x => String(x).replaceAll("<", "&lt;"), run})};
}

test("permission inspector shows the evaluated paths and switches modes without carrying arguments", async () => {
  const calls = [];
  const ui = await inspector(async (name, args) => {
    calls.push([name, args]);
    return {allowed: true, requests: [{allowed: true, p_path: ["@users", "alice"], a_path: ["@full", "@read"],
      r_path: ["@projects", "<Demo>"], permit: {p: "alice", a: "@full", r: "Demo", entry_id: "row1"}}]};
  });
  await ui.tryDecide();
  const html = ui.checkHtml();
  for (const text of ["@users → alice", "@full → @read", "@projects → &lt;Demo>", "alice · @full · Demo · row1"]) {
    assert.ok(html.includes(text), text);
  }
  ui.input({check: "instruction"}, "GetPortalStatus");
  assert.equal(ui.state.checkResult, null);
  await ui.tryDecide();
  assert.deepEqual(calls, [
    ["CheckPermission", {principal_id: "alice", a: "@read", resource_id: "Demo"}],
    ["CheckInstructionPermission", {principal_id: "alice", instruction: "GetPortalStatus", arguments: {}}],
  ]);
});

test("editing a target discards late decisions and late errors", async () => {
  for (const fail of [false, true]) {
    const ui = await inspector(async () => {
      if (fail) throw new Error("old result");
      return {allowed: true};
    });
    const pending = ui.tryDecide();
    ui.input({checkArgument: "resource_id"}, "Other");
    await pending;
    assert.equal(ui.state.checkResult, null);
    assert.equal(ui.state.checking, false);
  }
});
