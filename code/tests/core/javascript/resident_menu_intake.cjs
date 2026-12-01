const assert = require("node:assert/strict");
const { test } = require("node:test");

test("permission releases the intake control before identity, and commitment releases it before refresh", async () => {
  const { default: resident } = await import("../../../management_portal/static/portal_resident_menu_resident.mjs");
  const { default: identity } = await import("../../../management_portal/static/portal_resident_menu_identity.mjs");
  const elements = new Map();
  const $id = id => {
    if (!elements.has(id)) elements.set(id, { dataset: {}, setAttribute() {} });
    return elements.get(id);
  };
  const context = { residentId: "resident_test", node: { intake_state: "closed" } };
  const menuState = { nodeMenuContext: context };
  let resolveIdentity, resolveRefresh;
  const refreshed = new Promise(resolve => { resolveRefresh = resolve; });
  const getIdentity = new Promise(resolve => { resolveIdentity = resolve; });
  const requests = [];
  let failed = false;
  global.window = {
    PortalI18n: { t: value => value },
    PortalResidentService: {
      projection: async () => ({ allows: { SetIntakeOpen: true } }),
      setIntake: async request => {
        requests.push(request);
        return failed ? { failed: [{ resident_id: context.residentId, error: "denied" }] }
          : { changed_resident_ids: [context.residentId], unchanged_resident_ids: [], failed: [] };
      },
    },
    PortalInstructionClient: { execute: () => getIdentity },
    PortalUIPrimitives: { loadAsset: async () => {} },
    PortalAvatarEditor: { read: async () => null, paint() {} },
  };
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
  assert.equal($id("nodeSettingsIntakeToggle").disabled, true);
  const reading = loadNodeMenuIdentity(context);
  await new Promise(setImmediate);
  assert.equal($id("nodeSettingsIntakeToggle").disabled, false);
  await part.updateIntake(context.node);
  assert.deepEqual(requests, [{ resident_id: context.residentId, open: true }]);
  assert.equal($id("nodeSettingsIntakeState").textContent, "OPEN");
  assert.equal($id("nodeSettingsIntakeToggle").disabled, false);
  resolveIdentity({ resident: { title: "Resident", intake_state: "closed" } });
  await reading;
  assert.equal($id("nodeSettingsIntakeState").textContent, "OPEN");
  failed = true;
  await part.updateIntake(context.node);
  assert.equal(requests[1].open, false);
  assert.equal($id("nodeMenuStatus").textContent, "denied");
  assert.equal($id("nodeSettingsIntakeState").textContent, "OPEN");
  assert.equal($id("nodeSettingsIntakeToggle").disabled, false);
  resolveRefresh();
});
