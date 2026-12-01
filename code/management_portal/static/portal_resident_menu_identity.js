// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalResidentMenuIdentity ??= (() => {
  "use strict";



  // The Resident's portrait and avatar editor.

  const DEPENDENCIES = Object.freeze([
    "$id", "menuState", "nodeMenuNotice", "renderNodeSettingsIntake",
  ]);

  function createIdentity(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalResidentMenuIdentity is missing: ${missing.join(", ")}`);
    const {
      $id, menuState, nodeMenuNotice, renderNodeSettingsIntake,
    } = dependencies;

    async function loadNodeMenuIdentity(context) {
      const intakeRevision = context.intakeRevision;
      try {
        const [projection, identity] = await Promise.all([
          window.PortalResidentService.projection({residentId: context.residentId}).then(projection => {
            if (menuState.nodeMenuContext === context) {
              context.canSetIntake = projection.allows?.SetIntakeOpen === true;
              renderNodeSettingsIntake(context.node);
            }
            return projection;
          }),
          menuState.options?.identity || window.PortalInstructionClient.execute("GetResident", {resident_id: context.residentId}),
        ]);
        if (menuState.nodeMenuContext !== context) return;
        const intakeState = context.node.intake_state;
        context.node = {...context.node, ...identity.resident};
        if (menuState.options?.identity || context.intakeBusy || context.intakeRevision !== intakeRevision) context.node.intake_state = intakeState;
        renderNodeSettingsIntake(context.node);
        context.canEditIdentity = projection.allows?.UpdateResident === true;
        $id("nodeMenuName").textContent = context.node.title || context.residentId;
        $id("nodeSettingsName").value = context.node.title || "";
        $id("nodeSettingsDescription").value = context.node.description || "";
        $id("nodeSettingsName").readOnly = !context.canEditIdentity;
        $id("nodeSettingsDescription").readOnly = !context.canEditIdentity;
        $id("nodeIdentitySave").disabled = !context.canEditIdentity;
        $id("nodeMenuRename").disabled = !context.canEditIdentity;
        $id("nodeDescriptionEdit").disabled = !context.canEditIdentity;
        $id("nodeDescriptionText").textContent = context.node.description || "—";
        $id("removeNodeBtn").disabled = projection.allows?.ApplyLineageChanges !== true;
        await mountNodeMenuAvatar(context);
      } catch (error) {
        if (menuState.nodeMenuContext === context) nodeMenuNotice(error.message, () => loadNodeMenuIdentity(context));
      }
    }

    // The portrait shows the saved avatar; 编辑头像 in Settings changes it through UpdateResident.
    async function mountNodeMenuAvatar(context) {
      await window.PortalUIPrimitives.loadAsset("/static/portal_avatar_editor.js", {ready: () => window.PortalAvatarEditor});
      if (menuState.nodeMenuContext !== context) return;
      if (!context.canEditIdentity) {
        const avatar = await window.PortalAvatarEditor.read("resident", context.residentId, {fresh: true});
        if (menuState.nodeMenuContext === context) {
          window.PortalAvatarEditor.paint($id("nodeMenuPortrait"), avatar, {label: context.node.title});
        }
        return;
      }
      context.avatarEditor = window.PortalAvatarEditor.mount($id("nodeMenuAvatar"), {
        portrait: $id("nodeMenuPortrait"), label: context.node.title || context.residentId,
        load: () => window.PortalAvatarEditor.read("resident", context.residentId, {fresh: true}),
        save: async avatar => (await window.PortalInstructionClient.execute("UpdateResident", {
          lineage_id: context.lineageId, resident_id: context.residentId, avatar,
        }, {idempotencyKey: `resident-avatar:${window.PortalUIPrimitives.randomUUID()}`})).resident.avatar,
        onSaved: avatar => window.PortalAvatarEditor.remember("resident", context.residentId, avatar),
      });
    }

    return {
      loadNodeMenuIdentity,
    };
  }

  return Object.freeze({ createIdentity, dependencies: DEPENDENCIES });
})();
