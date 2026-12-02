const assert = require("node:assert/strict");
const { test } = require("node:test");

test("intake responds before projection, rolls back rejection, and respects a known denial", async () => {

  const { JSDOM } = require("jsdom");
  const dom = new JSDOM('<section id="nodeSettingsModal"><p id="nodeDescriptionText"></p><p id="nodeDescriptionSource"></p><div id="nodeOverview"><dl></dl></div><div class="residentMenuDanger"></div></section>');
  global.document = dom.window.document;
  const $id = id => {
    if (!document.getElementById(id)) {
      const element = document.createElement("button");
      element.id = id;
      document.body.append(element);
    }
    return document.getElementById(id);
  };
  const context = { residentId: "resident_test", node: { intake_state: "closed" } };
  const menuState = { nodeMenuContext: context };
  let resolveRefresh, resolveProjection, resolveCommit;
  const projection = new Promise(resolve => { resolveProjection = resolve; });
  const commit = new Promise(resolve => { resolveCommit = resolve; });
  const refreshed = new Promise(resolve => { resolveRefresh = resolve; });
  const requests = [];
  let failed = false;
  global.window = Object.assign(dom.window, {
    PortalI18n: { t: value => value },
    PortalResidentService: {

      setIntake: async request => {
        requests.push(request);
        await commit;
        return failed ? { failed: [{ resident_id: context.residentId, error: "denied" }] }
          : { changed_resident_ids: [context.residentId], unchanged_resident_ids: [], failed: [] };
      },
    },
    PortalResidentProjection: {load: () => projection},
    PortalUIPrimitives: { loadAsset: async () => {} },
    PortalAvatarEditor: { read: async () => null, paint() {} },
  });
  const { default: resident } = await import("../../../management_portal/static/portal_resident_menu_resident.mjs");
  const { default: identity } = await import("../../../management_portal/static/portal_resident_menu_identity.mjs");
  const dependencies = Object.fromEntries(resident.dependencies.map(name => [name, () => {}]));
  const part = resident.createResident({
    ...dependencies, $id, menuState, changed: async () => refreshed,
    nodeResidentId: () => context.residentId, nodeIntakeState: node => node.intake_state,
  });
  const { loadNodeMenuIdentity } = identity.createIdentity({
    $id, menuState, nodeMenuNotice: part.nodeMenuNotice,
    renderNodeSettingsIntake: part.renderNodeSettingsIntake,
  });
  part.renderNodeSettingsIntake(context.node);
  const button = $id("nodeSettingsIntakeToggle");
  assert.equal(button.disabled, true);
  // The cached allow from the last projection enables editing while its refresh is pending.
  context.canSetIntake = true;
  part.renderNodeSettingsIntake(context.node);
  assert.equal(button.disabled, false);
  const reading = loadNodeMenuIdentity(context);
  const saving = part.updateIntake(context.node);
  assert.equal(button.getAttribute("aria-checked"), "true");
  assert.equal(button.getAttribute("aria-busy"), "true");
  assert.equal(context.node.intake_state, "closed");
  await part.updateIntake(context.node);
  resolveCommit();
  await saving;
  resolveProjection({ resident: { title: "Resident", description: "Fixture", intake_state: "closed" }, allows: { SetIntakeOpen: true } });
  assert.deepEqual(requests, [{ resident_id: context.residentId, open: true }]);
  assert.equal($id("nodeSettingsIntakeState").textContent, "OPEN");
  assert.equal($id("nodeSettingsIntakeToggle").disabled, false);
  await reading;
  assert.equal($id("nodeSettingsIntakeState").textContent, "OPEN");
  failed = true;
  await part.updateIntake(context.node);
  assert.equal(requests[1].open, false);
  assert.equal($id("nodeMenuStatus").textContent, "denied");
  assert.equal($id("nodeSettingsIntakeState").textContent, "OPEN");
  assert.equal($id("nodeSettingsIntakeToggle").disabled, false);
  context.canSetIntake = false;
  part.renderNodeSettingsIntake(context.node);
  assert.equal(button.disabled, true);
  await part.updateIntake(context.node);
  assert.equal(requests.length, 2);
  resolveRefresh();
  dom.window.close();
  delete global.document;
  delete global.window;
});
