import PortalResidentMenuFrame from "./portal_resident_menu_frame.mjs";
export default (() => {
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

    function bindConversationPin(context) {
      const store = window.PortalConversationStore;
      const button = $id("nodeMenuPin");
      const key = `resident:${context.residentId}`;
      let ready = false;
      let saving = false;
      function render() {
        const pinned = ready && Boolean(store?.entry(key)?.pinned);
        button.disabled = !ready || saving;
        button.setAttribute("aria-pressed", String(pinned));
        button.title = window.PortalI18n.t(pinned ? "取消置顶" : "置顶");
        button.setAttribute("aria-label", button.title);
      }
      async function toggle() {
        if (!ready || saving || context.busy || menuState.nodeTransferInFlight) return;
        saving = true;
        render();
        try {
          await store.setPinned(key, !store.entry(key)?.pinned);
        } catch (error) {
          if (menuState.nodeMenuContext === context) nodeMenuNotice(error.message);
        } finally {
          saving = false;
          if (menuState.nodeMenuContext === context) render();
        }
      }
      async function load() {
        try {
          const result = await store.loadPin(context.residentId);
          if (menuState.nodeMenuContext !== context) return;
          ready = Boolean(result);
          render();
        } catch (error) {
          if (menuState.nodeMenuContext === context) nodeMenuNotice(error.message, load);
        }
      }
      render();
      if (!store) return;
      const unsubscribe = store.subscribe(render, {immediate: false});
      button.addEventListener("click", toggle);
      context.disposePin = () => {
        unsubscribe();
        button.removeEventListener("click", toggle);
        ready = false;
        render();
      };
      void load();
    }

    function summarizeIdentity(markdown) {
      const lines = String(markdown || "").trim().split(/\r?\n/);
      const duties = lines.findIndex(line => /^#{1,6}\s+职责/.test(line));
      const title = lines.findIndex(line => /^#\s/.test(line));
      const body = lines.slice((duties >= 0 ? duties : title) + 1);
      const end = body.findIndex(line => /^#{1,6}\s/.test(line));
      const section = duties >= 0 && end >= 0 ? body.slice(0, end) : body;
      const paragraphs = section.join("\n").replace(/^#{1,6}\s+.*$/gm, "\n").trim().split(/\n\s*\n/);
      for (const text of paragraphs) {
        const paragraph = text.replace(/^你是\s*Resident\s+resident_\w+[^。\n]*。\s*/, "").replace(/\s*\n\s*/g, " ").trim();
        if (paragraph) return paragraph.length > 180 ? paragraph.slice(0, 180) + "…" : paragraph;
      }
      return "";
    }

    function refreshOverview(context) {
      const paint = () => PortalResidentMenuFrame.fillOverview($id("nodeSettingsModal"), context.residentId,
        context.node, menuState.lineage, context.projection, context.identitySummary);
      paint();
      // The fallback can download up to 64 KiB. Only the overview shows it.
      if (context.tab !== "identity" || context.node.description?.trim() || context.identityRead) return;
      context.identityRead = true;
      window.PortalInstructionClient.execute("ReadResource", {
        address: context.residentId + "/file/resident.md", preview: true, max_bytes: 65536,
      }).then(result => {
        if (menuState.nodeMenuContext !== context) return;
        context.identitySummary = summarizeIdentity(result.text);
        paint();
      }).catch(() => {});
    }

    async function loadNodeMenuIdentity(context) {
      if (!context.disposePin) bindConversationPin(context);
      try {
        const projection = await window.PortalResidentProjection.load(context.residentId);
        if (menuState.nodeMenuContext !== context) return;
        context.canSetIntake = projection.allows?.SetIntakeOpen === true;
        context.node = {...context.node, ...projection.resident, intake_state: context.node.intake_state};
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
        context.projection = projection;
        refreshOverview(context);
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
      loadNodeMenuIdentity, refreshOverview,
    };
  }

  return Object.freeze({ createIdentity, dependencies: DEPENDENCIES });
})();
