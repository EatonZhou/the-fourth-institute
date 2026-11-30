// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.PortalResidentMenuEvents ??= (() => {
  "use strict";



  // The dialog's controls: closing, the name form, the group and Resident
  // tabs, Move, the intake switch, journal retry, pin, copying the Session
  // ID, renaming and removal.

  const DEPENDENCIES = Object.freeze([
    "$id", "dialog", "loadNodeJournal", "menuState", "moveNodeSettingsTab", "nodeMenuNotice", "nodeSettingsNode",
    "openNodeTransfer", "removeResident", "submitNodeSettings", "submitNodeTransfer", "switchGroupTab",
    "switchNodeSettingsTab", "toast", "updateIntake",
  ]);

  function createEvents(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalResidentMenuEvents is missing: ${missing.join(", ")}`);
    const {
      $id, dialog, loadNodeJournal, menuState, moveNodeSettingsTab, nodeMenuNotice, nodeSettingsNode,
      openNodeTransfer, removeResident, submitNodeSettings, submitNodeTransfer, switchGroupTab, switchNodeSettingsTab,
      toast, updateIntake,
    } = dependencies;

    $id("nodeSettingsModal").querySelector("[data-portal-detail-close]").addEventListener("click", () => dialog.close());
    $id("nodeSettingsForm").addEventListener("submit", submitNodeSettings);
    $id("nodeMenuGroupTabs").addEventListener("click", event => {
      const button = event.target.closest("[data-group-tab]");
      if (button) void switchGroupTab(button.dataset.groupTab).catch(error => toast(error.message || String(error), "error"));
    });
    $id("nodeMenuGroupTabs").addEventListener("keydown", event => {
      const tabs = menuState.options.group?.tabs || [];
      const index = tabs.findIndex(tab => tab.key === event.target.closest("[data-group-tab]")?.dataset.groupTab);
      if (index < 0) return;
      const next = { ArrowDown: (index + 1) % tabs.length, ArrowUp: (index + tabs.length - 1) % tabs.length, Home: 0, End: tabs.length - 1 }[event.key];
      if (next === undefined) return;
      event.preventDefault();
      void switchGroupTab(tabs[next].key).then(() => $id("nodeMenuGroupTabs").querySelector("[aria-selected='true']")?.focus())
        .catch(error => toast(error.message || String(error), "error"));
    });
    const residentTabs = $id("nodeIdentityTab").closest('[role="tablist"]');
    residentTabs.addEventListener("click", event => {
      const button = event.target.closest("[data-resident-tab]");
      if (button) void switchNodeSettingsTab(button.dataset.residentTab).catch(error => toast(error.message, "error"));
    });
    residentTabs.addEventListener("keydown", moveNodeSettingsTab);
    const move = async () => {
      await switchNodeSettingsTab("identity");
      if (!$id("nodeIdentityPanel").hidden) await openNodeTransfer();
    };
    $id("transferNodeBtn").addEventListener("click", move);
    $id("nodeTransferConfirmBtn").addEventListener("click", submitNodeTransfer);
    $id("nodeTransferTarget").addEventListener("change", () => {
      $id("nodeTransferConfirmBtn").disabled = !menuState.nodeTransferContext || menuState.nodeTransferContext.busy || !$id("nodeTransferTarget").value;
    });
    $id("nodeSettingsIntakeToggle").addEventListener("click", () => {
      const node = nodeSettingsNode();
      if (node) updateIntake(node);
    });
    $id("nodeJournalRetry").addEventListener("click", () => loadNodeJournal());
    $id("nodeMenuCopySession").addEventListener("click", () => {
      if (menuState.nodeMenuContext?.sessionId) {
        void window.PortalUI.copyText(menuState.nodeMenuContext.sessionId, window.PortalI18n.t("Session ID")).catch(error => nodeMenuNotice(error.message));
      }
    });
    const editIdentity = async (field) => {
      await switchNodeSettingsTab("identity");
      if ($id("nodeIdentityPanel").hidden || $id("nodeMenuRename").disabled) return;
      $id("nodeSettingsForm").hidden = false;
      $id("nodeDescriptionReadout").hidden = true;
      $id("nodeIdentitySaveStatus").hidden = true;
      $id(field).focus();
    };
    $id("nodeMenuRename").addEventListener("click", () => void editIdentity("nodeSettingsName"));
    $id("nodeDescriptionEdit").addEventListener("click", () => void editIdentity("nodeSettingsDescription"));
    $id("nodeMenuRenameCancel").addEventListener("click", () => {
      $id("nodeSettingsName").value = nodeSettingsNode()?.title || "";
      $id("nodeSettingsDescription").value = nodeSettingsNode()?.description || "";
      $id("nodeIdentitySaveStatus").hidden = true;
      $id("nodeSettingsForm").hidden = true;
      $id("nodeDescriptionReadout").hidden = false;
      $id("nodeDescriptionEdit").focus();
    });
    $id("removeNodeBtn").addEventListener("click", () => {
      const node = nodeSettingsNode();
      if (node) removeResident(node);
    });
  }

  return Object.freeze({ createEvents, dependencies: DEPENDENCIES });
})();
