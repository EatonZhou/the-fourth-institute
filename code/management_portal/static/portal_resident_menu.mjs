import PortalResidentMenuFrame from "./portal_resident_menu_frame.mjs";
import PortalDetailSurface from "./portal_detail_surface.mjs";
import PortalResidentMenuTabs from "./portal_resident_menu_tabs.mjs";
import PortalResidentMenuResident from "./portal_resident_menu_resident.mjs";
import PortalResidentMenuTransfer from "./portal_resident_menu_transfer.mjs";
import PortalResidentMenuFamily from "./portal_resident_menu_family.mjs";
import PortalResidentMenuGroup from "./portal_resident_menu_group.mjs";
import PortalResidentMenuIdentity from "./portal_resident_menu_identity.mjs";
import PortalResidentMenuJournal from "./portal_resident_menu_journal.mjs";
import PortalResidentMenuDuties from "./portal_resident_menu_duties.mjs";
import PortalResidentMenuMemory from "./portal_resident_menu_memory.mjs";
import PortalResidentMenuRuntime from "./portal_resident_menu_runtime.mjs";
import PortalResidentMenuEvents from "./portal_resident_menu_events.mjs";
export default (() => {
  "use strict";
  const esc = value => window.PortalUIPrimitives.escapeHtml(value);
  const nodeResidentId = node => String(node?.resident_id || node?.id || "");
  const nodeIntakeState = node => node?.intake_state === "closed" ? "closed" : "open";
  const familyBlocks = lineage => (lineage?.function_blocks || []).filter(block => block.family);
  // A Family member leaves its Family when it moves; the Family's own roles and
  // the personal assistant's default AMA stay with it (decision_44cf587c1721).
  function transferBlocker(lineage, residentId) {
    if (residentId === lineage?.leader_resident_id) return window.PortalI18n.t("请先指定新的 Leader，再转移此 Resident。");
    for (const block of familyBlocks(lineage)) {
      if (["facade", "router", "steward"].some(role => block.family[role] === residentId)) {
        return window.PortalI18n.t("Family 的门面、Router 和 steward 随 Family 一起存在，不能单独迁移。");
      }
      if (block.family.personal_ama_id === residentId) return window.PortalI18n.t("这是个人助手的默认 AMA，不能迁出私人 Lineage。");
    }
    return "";
  }
  const memberFamily = (lineage, residentId) => familyBlocks(lineage).find(block => (block.family.members || []).includes(residentId)) || null;
  function familyMemberCandidates(lineage, family) {
    const blocks = familyBlocks(lineage);
    const excluded = new Set([family.family.facade, ...blocks.flatMap(block => [
      block.family.router, block.family.steward, ...(block.family.members || []),
      ...(block.family.lineage_scope ? [block.family.facade] : []),
    ])]);
    // A parent's facade cannot be adopted by its descendant.
    let parent = memberFamily(lineage, family.family.facade);
    const visited = new Set();
    while (parent && !visited.has(parent.id)) {
      visited.add(parent.id);
      excluded.add(parent.family.facade);
      parent = memberFamily(lineage, parent.family.facade);
    }
    return (lineage.nodes || []).filter(node => nodeResidentId(node) && !excluded.has(nodeResidentId(node))
      && node.accessible !== false);
  }
  const toast = (message, kind = "success", timeout = 3600) => window.PortalUI.toast(message, kind, {duration: timeout});
  let instance = null;
  let openSequence = 0;
  let openingResidentId = "";

  function removeDeletedResidents(residentIds) {
    const deleted = new Set(residentIds.map(id => String(id || "").trim()).filter(Boolean));
    if (deleted.has(openingResidentId)) {
      instance?.closeLoading();
      openSequence += 1;
      openingResidentId = "";
    }
    instance?.removeDeletedResidents(deleted);
  }

  async function removeFamily({family, lineageId, action, execute = (name, args) => window.PortalInstructionClient.execute(name, args)}) {
    if (!["unfamilize", "delete"].includes(action)) throw new TypeError("Unknown Family action");
    const deleting = action === "delete";
    const confirmed = await window.PortalUI.confirm({
      title: deleting ? window.PortalI18n.t("删除整个 Family？") : window.PortalI18n.t("Unfamilize（保留成员）？"),
      message: deleting
        ? window.PortalI18n.text`删除「${family.title || "Family"}」及其内部全部对象：门面、Router、Steward、所有成员、子 Family 和工作流。正在运行的 Session 会停止，相关图引用会移除；所属目录及其嵌套对象按资源归属永久删除，共享目录中的其他文件保留；绑定同步解除。对话和运行轨迹保留。所在 Lineage 和 Family 外的成员保留。`
        : window.PortalI18n.text`解除「${family.title || "Family"}」的组合，保留成员、子 Family、业务工作流及其会话和工作区；删除门面、Router、Steward 与自动生成的协作结构，并将领导职责和门面连线交还成员。`,
      confirmLabel: deleting ? window.PortalI18n.t("删除整个 Family") : window.PortalI18n.t("Unfamilize · 保留成员"),
      tone: "danger",
    });
    if (!confirmed) return null;
    return execute(deleting ? "DeleteFamily" : "Unfamilize", {lineage_id: lineageId, family_id: family.family?.resource_id || family.id});
  }

  // createMenu builds the Resident Menu's dialog. Its parts live in module
  // scripts that load before the Menu opens; menuPart(name) returns what a
  // script registers:
  //   portal_resident_menu_tabs.mjs  the Settings, Harness, Package, Mailbox
  //     and Work Journal tabs and switching between them
  //   portal_resident_menu_resident.mjs  one Resident's Menu: opening, leaving
  //     and disposing it, the status line, rename, intake and removal
  //   portal_resident_menu_transfer.mjs  moving the Resident to another Lineage
  //   portal_resident_menu_family.mjs  a Family facade's settings and members
  //   portal_resident_menu_group.mjs  a Function Block's Menu and its tabs
  //   portal_resident_menu_identity.mjs  the pin and the avatar editor
  //   portal_resident_menu_journal.mjs  the Work Journal tab
  //   portal_resident_menu_duties.mjs  the Duties tab: the Resident's duties and system duties
  //   portal_resident_menu_memory.mjs  the Memory tab: what enters its context, by memory level
  //   portal_resident_menu_runtime.mjs  the Session ID and runtime settings
  //   portal_resident_menu_events.mjs  the listeners of the dialog's controls
  // createMenu builds the dialog and its controller, holds the state the parts
  // share, creates the parts in that order and returns the Menu; a part that
  // calls a function of a part created after it gets an arrow forwarding the
  // call.


  function createMenu(frame = PortalResidentMenuFrame.create()) {
    const {modal, dialog, hooks} = frame;
    let loading = false;
    function setLoading(value) {
      loading = value;
      if (!value) modal.querySelector(".nodeSettingsPanels").style.visibility = "";
      modal.querySelector(".nodeSettingsBody").inert = value;
      modal.querySelector(".residentMenuIdentity").inert = value;
    }

    function fillPendingIdentity(residentId, resident, family) {
      const node = {...resident, id: residentId};
      PortalResidentMenuFrame.fillIdentity(modal, residentId, resident, menuState.lineage);
      renderNodeSettingsIntake(node);
      if (!resident?.intake_state) $id("nodeSettingsIntakeState").textContent = "—";
      $id("nodeDescriptionReadout").hidden = false;
      $id("removeNodeBtn").hidden = !resident || Boolean(family);
      $id("nodeMenuFamilySettings").hidden = !family;
      // Reuse the same roster on confirmation, including its in-flight
      // subscriptions. The waiting panel remains inert until authorization.
      if (family && (menuState.options.tab || "identity") === "identity") {
        renderFamilySettings({residentId});
      }
    }
    const $id = id => modal.id === id ? modal : modal.querySelector(`#${CSS.escape(id)}`);
    const societyService = window.PortalSocietyService.createClient();
    // The state the parts share: the Lineage and options the Menu was opened
    // with, the Move in progress, the open Resident's menu context and the
    // group panel's cleanup. Each part keeps the rest of its state to itself.
    const menuState = {
      lineage: null, options: {}, nodeTransferContext: null, nodeTransferInFlight: false, nodeMenuContext: null,
      groupPanelCleanup: null,
    };
    const surface = PortalDetailSurface.mount(modal.querySelector("[data-portal-detail-surface]"));
    const changed = async detail => {
      window.dispatchEvent(new CustomEvent("portal:resident-menu-changed", {detail}));
      await menuState.options.onChanged?.(detail);
    };
    // The dialog controller exists before the parts, which open and close it;
    // it calls them only when the Menu opens or closes.
    hooks.beforeClose = () => {
      const context = menuState.nodeMenuContext;
      if (loading) return true;
      void leaveNodeMenu().then(allowed => { if (allowed && context === menuState.nodeMenuContext) dialog.close({force: true}); });
      return false;
    };
    hooks.onClose = () => { openSequence++; openingResidentId = ""; modal.hidden = true; disposeGroupPanel(); disposeNodeMailbox(); disposeNodeHarness(); disposeNodeEditor(); disposeNodeMenu(); menuState.nodeTransferContext = null; };

    const {
      disposeNodeEditor, disposeNodeHarness, disposeNodeMailbox, leaveNodeEditor, moveNodeSettingsTab,
      renderNodeSettingsTab, switchNodeSettingsTab,
    } = PortalResidentMenuTabs.createTabs({
      $id, changed, disposeFamilySettings: (...args) => disposeFamilySettings(...args),
      loadNodeDuties: (...args) => loadNodeDuties(...args),
      loadNodeJournal: (...args) => loadNodeJournal(...args),
      loadNodeMemory: (...args) => loadNodeMemory(...args),
      confirmIdentityLeave: (...args) => confirmIdentityLeave(...args),
      loadNodeMenuRuntime: (...args) => loadNodeMenuRuntime(...args),
      loadNodeMenuReporting: (...args) => loadNodeMenuReporting(...args),
      mountNodeMenuPermissionRequest: (...args) => mountNodeMenuPermissionRequest(...args),
      mountNodeMenuPrompt: (...args) => mountNodeMenuPrompt(...args),
      renderFamilySettings: (...args) => renderFamilySettings(...args), menuState, nodeResidentId,
      nodeSettingsNode: (...args) => nodeSettingsNode(...args), toast,
    });

    const {
      disposeNodeMenu, confirmIdentityLeave, leaveNodeMenu, nodeMenuNotice, nodeSettingsNode, openNodeSettingsModal, removeResident,
      removeDeletedResidents, submitNodeSettings, updateIntake, renderNodeSettingsIntake,
    } = PortalResidentMenuResident.createResident({
      $id, changed, dialog, disposeFamilySettings: (...args) => disposeFamilySettings(...args), disposeNodeEditor,
      disposeNodeHarness, disposeNodeMailbox, leaveNodeEditor,
      refreshOverview: (...args) => refreshOverview(...args),
      loadNodeMenuIdentity: (...args) => loadNodeMenuIdentity(...args),
      renderFamilySettings: (...args) => renderFamilySettings(...args), menuState, nodeIntakeState, nodeResidentId,
      renderNodeMenuSession: (...args) => renderNodeMenuSession(...args), renderNodeSettingsTab,
      switchNodeSettingsTab, toast, transferBlocker,
    });

    const { openNodeTransfer, submitNodeTransfer } = PortalResidentMenuTransfer.createTransfer({
      $id, changed, dialog, memberFamily, menuState, nodeResidentId, nodeSettingsNode, societyService, toast,
      transferBlocker,
    });

    const { disposeFamilySettings, renderFamilySettings } = PortalResidentMenuFamily.createFamily({
      $id, changed, dialog, esc, familyBlocks, familyMemberCandidates, menuState,
      nodeMenuNotice, nodeResidentId, removeFamily, toast,
    });

    const {
      disposeGroupPanel, groupTab, renderGroupTabs, setGroupPanelMode, switchGroupTab,
    } = PortalResidentMenuGroup.createGroup({ $id, esc, leaveNodeMenu, menuState, modal, open });

    const { loadNodeMenuIdentity, refreshOverview } = PortalResidentMenuIdentity.createIdentity({
      $id, menuState, nodeMenuNotice, renderNodeSettingsIntake,
    });

    const { loadNodeJournal } = PortalResidentMenuJournal.createJournal({ $id, esc, menuState });

    const { focusNodeDuty, loadNodeDuties } = PortalResidentMenuDuties.createDuties({
      $id, changed, esc, menuState, switchNodeSettingsTab, toast,
    });

    const { loadNodeMemory } = PortalResidentMenuMemory.createMemory({
      $id, esc, focusNodeDuty, menuState, switchNodeSettingsTab,
    });

    const { loadNodeMenuRuntime, loadNodeMenuReporting, mountNodeMenuPermissionRequest, mountNodeMenuPrompt, renderNodeMenuSession } = PortalResidentMenuRuntime.createRuntime({
      $id, changed, esc, menuState, nodeMenuNotice,
    });

    PortalResidentMenuEvents.createEvents({
      $id, dialog, loadNodeJournal, menuState, moveNodeSettingsTab, nodeMenuNotice, nodeSettingsNode,
      openNodeTransfer, removeResident, submitNodeSettings, submitNodeTransfer, switchGroupTab, switchNodeSettingsTab,
      toast, updateIntake,
    });

    window.PortalUIPrimitives.mountIcons(modal);
    return {
      async waiting(residentId, isCurrent, resident, family, options) {
        if (!await leaveNodeMenu() || !isCurrent()) return false;
        disposeGroupPanel();
        disposeNodeEditor();
        disposeNodeMailbox();
        disposeNodeHarness();
        disposeNodeMenu();
        menuState.options = options;
        menuState.lineage = options.lineage || null;
        renderGroupTabs();
        setGroupPanelMode(false);
        const tab = options.tab || "identity";
        renderNodeSettingsTab(tab);
        // A reused editor may still contain data for the previous Resident.
        if (tab !== "identity") modal.querySelector(".nodeSettingsPanels").style.visibility = "hidden";
        for (const id of ["nodeMenuStatus", "nodeSettingsForm", "nodeTransferFields", "nodeIdentitySaveStatus"]) $id(id).hidden = true;
        setLoading(true);
        dialog.open();
        fillPendingIdentity(residentId, resident, family);
        return true;
      },
      updateLoading(residentId, projection) {
        if (loading) fillPendingIdentity(residentId, projection.resident, PortalResidentMenuFrame.isFamilyFacade(residentId, menuState.lineage, projection));
      },
      closeLoading() { if (loading) dialog.close({force: true}); },
      async open(next, isCurrent) {
        if (!await leaveNodeMenu() || !isCurrent()) return false;
        setLoading(false);
        menuState.options = next;
        menuState.lineage = next.lineage;
        disposeGroupPanel();
        renderGroupTabs();
        const tab = groupTab();
        setGroupPanelMode(Boolean(tab && !tab.residentId));
        if (tab && !tab.residentId) {
          disposeNodeEditor();
          disposeNodeMailbox();
          disposeNodeHarness();
          disposeNodeMenu();
          $id("nodeSettingsTitle").textContent = window.PortalI18n.t("Menu");
          menuState.groupPanelCleanup = menuState.options.group.render?.(tab.key, $id("nodeMenuGroupPanel"), {
            close: () => dialog.close(),
            setLabel: label => {
              if (groupTab(tab.key) !== tab || tab.label === label) return;
              tab.label = label;
              renderGroupTabs();
            },
          }) || null;
          window.PortalUIPrimitives.mountIcons($id("nodeMenuGroupPanel"));
          dialog.open();
          // A reused dialog may still be scrolled from another block or tab.
          // Start at its identity before the user begins editing.
          $id("nodeMenuGroupPanel").closest(".portalMenuPanels").scrollTop = 0;
          return true;
        }
        await openNodeSettingsModal(next.node, next.tab || "identity");
        return true;
      },
      removeDeletedResidents,
      destroy() { dialog.close({force: true}); dialog.destroy(); surface?.destroy(); modal.remove(); },
    };
  }

  async function open(options = {}, signal, frame) {
    const sequence = ++openSequence;
    const isCurrent = () => sequence === openSequence && !signal?.aborted;
    openingResidentId = String(options.residentId || options.principalId || nodeResidentId(options.node)).trim();
    const active = (options.group?.tabs || []).find(tab => tab.key === options.group.active);
    if (active && !active.residentId) {
      if (!options.lineage) throw new TypeError("lineage is required");
      instance ||= createMenu(frame);
      if (!await instance.open({...options, node: null}, isCurrent)) return null;
      return instance;
    }
    const residentId = String(options.residentId || options.principalId || nodeResidentId(options.node));
    if (!residentId) throw new TypeError("residentId is required");
    instance ||= createMenu(frame);
    const cached = window.PortalResidentProjection?.peek?.(residentId);
    const knownNode = options.node || cached?.resident;
    if ((!knownNode || !options.lineage) && !await instance.waiting(residentId, isCurrent, knownNode, PortalResidentMenuFrame.isFamilyFacade(residentId, options.lineage, cached), options)) return null;
    try {
      const nodeRead = knownNode || window.PortalResidentProjection.load(residentId).then(result => {
        if (!result.resident) throw new Error("Resident 不存在或不可访问");
        if (isCurrent()) instance.updateLoading(residentId, result);
        return result.resident;
      });
      const readLineage = lineageId => window.PortalInstructionClient.execute("GetLineage", {
        lineage_id: lineageId, resident_menu_id: residentId,
      }).then(result => result.lineage);
      const readState = async () => {
        const state = await window.PortalResidentProtocol?.liveState?.(residentId);
        if (state) return {state};
        const result = await window.PortalInstructionClient.execute("ListResidentStates", {
          resident_ids: [residentId], include_viewer_state: false,
        });
        return result.states?.[0] || null;
      };
      const [node, lineage, runtime] = await Promise.all([
        nodeRead,
        options.lineage || Promise.resolve(nodeRead).then(node => readLineage(node.lineage_id || options.lineageId)),
        options.node ? null : readState(),
      ]);
      if (!isCurrent()) return null;
      openingResidentId = "";
      const menuNode = {...node, id: residentId, backend: node.provider || node.backend,
        work_state: runtime?.state?.work_state || node.work_state,
        error: runtime?.state?.error ?? node.error,
        last_activity_at: runtime?.state?.last_activity_at || node.last_activity_at,
        intake_state: runtime?.state?.intake_state || node.intake_state};
      if (!await instance.open({...options, node: menuNode, lineage}, isCurrent)) return null;
    } catch (error) {
      if (!isCurrent()) return null;
      instance.closeLoading();
      throw error;
    }
    return instance;
  }
  return Object.freeze({open, removeFamily, removeDeletedResidents});
})();
