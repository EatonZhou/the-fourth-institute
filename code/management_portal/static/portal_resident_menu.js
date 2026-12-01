// Generated from the matching .mjs by build_portal_classic_scripts.py.
(() => {
  const PortalDetailSurface = window.PortalDetailSurface;
  const PortalResidentMenuTabs = window.PortalResidentMenuTabs;
  const PortalResidentMenuResident = window.PortalResidentMenuResident;
  const PortalResidentMenuTransfer = window.PortalResidentMenuTransfer;
  const PortalResidentMenuFamily = window.PortalResidentMenuFamily;
  const PortalResidentMenuGroup = window.PortalResidentMenuGroup;
  const PortalResidentMenuIdentity = window.PortalResidentMenuIdentity;
  const PortalResidentMenuJournal = window.PortalResidentMenuJournal;
  const PortalResidentMenuDuties = window.PortalResidentMenuDuties;
  const PortalResidentMenuMemory = window.PortalResidentMenuMemory;
  const PortalResidentMenuRuntime = window.PortalResidentMenuRuntime;
  const PortalResidentMenuEvents = window.PortalResidentMenuEvents;

window.PortalResidentMenu ??= (() => {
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
      && !node.deleted_at && node.accessible !== false);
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
  //   portal_resident_menu_tabs.js  the Settings, Harness, Package, Mailbox
  //     and Work Journal tabs and switching between them
  //   portal_resident_menu_resident.js  one Resident's Menu: opening, leaving
  //     and disposing it, the status line, rename, intake and removal
  //   portal_resident_menu_transfer.js  moving the Resident to another Lineage
  //   portal_resident_menu_family.js  a Family facade's settings and members
  //   portal_resident_menu_group.js  a Function Block's Menu and its tabs
  //   portal_resident_menu_identity.js  the pin and the avatar editor
  //   portal_resident_menu_journal.js  the Work Journal tab
  //   portal_resident_menu_duties.js  the Duties tab: the Resident's duties and system duties
  //   portal_resident_menu_memory.js  the Memory tab: what enters its context, by memory level
  //   portal_resident_menu_runtime.js  the Session ID and runtime settings
  //   portal_resident_menu_events.js  the listeners of the dialog's controls
  // createMenu builds the dialog and its controller, holds the state the parts
  // share, creates the parts in that order and returns the Menu; a part that
  // calls a function of a part created after it gets an arrow forwarding the
  // call.


  function createMenu() {
    const host = document.createElement("div");
    const menu = PortalDetailSurface.menu;
    const groups = [
      ["身份", [["identity", "基本信息", "Identity"], ["details", "权限", "Details"]]],
      ["配置", [["display", "运行", "Display"], ["reporting", "指令与汇报", "Reporting"],
        ["tools", "工具与 Skill", "Tools"], ["harness", "Prompt 与 Harness", "Harness"]]],
      ["工作", [["duties", "职责", "Duties"], ["memory", "记忆", "Memory"], ["mailbox", "Mailbox", "Mailbox"]]],
    ];
    const tabs = groups.map(([label, entries]) => window.PortalI18n.html`
      <div class="nodeSettingsTabGroup" role="group" aria-label="${window.PortalI18n.t(label)}">
        <span class="nodeSettingsTabGroupLabel" aria-hidden="true">${window.PortalI18n.t(label)}</span>
        ${menu.tabs(entries.map(([key, label, stem]) => ({
          key, label, id: `node${stem}Tab`, panel: `node${stem}Panel`,
        })), { attribute: "data-resident-tab", active: "identity" })}
      </div>`).join("");
    host.innerHTML = menu.frame({
      titleId: "nodeSettingsTitle", overlayId: "nodeSettingsModal", surfaceClass: "nodeSettingsSurface",
      identity: menu.identity({
        portrait: '<div class="residentMenuPortrait" id="nodeMenuPortrait"></div>',
        name: window.PortalI18n.html`<strong id="nodeMenuName"></strong><button class="portalButton is-icon is-quiet" id="nodeMenuRename" type="button" aria-label="重命名" data-portal-icon="edit"></button>`,
        meta: window.PortalI18n.html`<div class="residentMenuMeta">
                <div class="residentMenuIdRow"><code id="nodeResidentIdentityReadout"></code><section id="nodeSettingsIntake"><span>接单状态</span><button class="portalButton is-compact residentMenuToggle" id="nodeSettingsIntakeToggle" type="button" aria-label="切换接单状态"><span id="nodeSettingsIntakeState">OPEN</span></button><span id="nodeSettingsIntakeHint" class="residentMenuIntakeHint"></span></section></div>
                <div class="residentMenuLineage"><span id="nodeLineageIdentityReadout"></span><button class="portalButton is-compact" id="transferNodeBtn" type="button" aria-expanded="false" aria-controls="nodeTransferFields">移动</button></div>
              </div>`,
      }),
      body: menu.layout({
        layoutClass: "nodeSettingsBody", panelsClass: "nodeSettingsPanels",
        rail: window.PortalI18n.html`<nav class="nodeSettingsTabs residentMenuNavigation" aria-label="菜单分栏">
          ${menu.rail({ label: "模块中的部件", tabs: "", className: "residentMenuGroupTabs", attributes: 'id="nodeMenuGroupTabs" hidden' })}
          ${menu.rail({ label: "节点设置分栏", tabs, className: "nodeSettingsResidentTabs" })}
        </nav>`,
        panels: window.PortalI18n.html`
        <div class="residentMenuGroupPanel" id="nodeMenuGroupPanel" role="tabpanel" hidden></div>
        <p id="nodeMenuStatus" role="status" hidden></p>
        <section id="nodeDutiesPanel" class="nodeDutiesPanel" role="tabpanel" aria-labelledby="nodeDutiesTab" hidden><div id="nodeDutiesRows" aria-live="polite"></div></section>
        <section id="nodeMemoryPanel" class="nodeDutiesPanel" role="tabpanel" aria-labelledby="nodeMemoryTab" hidden><h3>工作摘要</h3><div id="nodeJournalRows" aria-live="polite"></div><button class="portalButton" type="button" id="nodeJournalRetry" hidden>重试</button><h3>进入上下文的内容</h3><div id="nodeMemoryRows" aria-live="polite"></div></section>
        <section id="nodeHarnessPanel" class="nodeHarnessPanel" role="tabpanel" aria-labelledby="nodeHarnessTab" hidden><div id="nodeHarnessContent"></div></section>
        <section id="nodeToolsPanel" role="tabpanel" aria-labelledby="nodeToolsTab" hidden><div id="nodeToolsEditor"></div><section id="nodeMenuExtensions" aria-label="扩展" hidden></section></section>
        <section id="nodeDetailsPanel" role="tabpanel" aria-labelledby="nodeDetailsTab" hidden></section>
        <section id="nodeMailboxPanel" class="nodeMailboxPanel" role="tabpanel" aria-labelledby="nodeMailboxTab" hidden></section>
        <section id="nodeIdentityPanel" role="tabpanel" aria-labelledby="nodeIdentityTab">
          <div id="nodeMenuFamilySettings" hidden></div>
          <section id="nodeMenuAvatar" aria-label="Resident avatar"></section>
          <div class="menuRow residentMenuDescription" id="nodeDescriptionReadout">
            <div class="menuRowCopy"><strong>说明</strong><p id="nodeDescriptionText"></p></div>
            <button class="portalButton is-compact" id="nodeDescriptionEdit" type="button" disabled>编辑</button>
          </div>
          <form id="nodeSettingsForm" class="nodeSettingsForm" hidden>
            <div id="nodeMenuRenameFields">
              <label><span id="nodeSettingsNameLabel">Resident 名称</span><input id="nodeSettingsName" maxlength="120" required autocomplete="off" /></label>
              <label><span>说明</span><textarea id="nodeSettingsDescription" rows="4" maxlength="8000" readonly></textarea></label>
              <button id="nodeIdentitySave" class="portalButton is-primary" type="submit">保存</button>
              <button class="portalButton" type="button" id="nodeMenuRenameCancel">取消</button>
            </div>
          </form>
          <p class="residentMenuSaveStatus" id="nodeIdentitySaveStatus" role="status" hidden></p>
          <div id="nodeTransferFields" hidden><p>转移保留 Resident 身份与会话，并迁移自有 Workspace。未保存的名称不会提交。</p><p id="nodeTransferFamily" hidden></p><label class="portalField"><span>目标 Lineage</span><select id="nodeTransferTarget" disabled><option value="">加载中…</option></select></label><p id="nodeTransferStatus" role="status"></p><button class="portalButton is-primary" id="nodeTransferConfirmBtn" type="button" disabled>确认转移</button></div>
          <section class="menuRow residentMenuDanger"><button class="portalButton is-compact is-danger" id="removeNodeBtn" type="button">删除节点</button></section>
        </section>
        <section id="nodeDisplayPanel" role="tabpanel" aria-labelledby="nodeDisplayTab" hidden>
          <section id="nodeMenuRuntime" aria-label="运行设置"><p>正在读取运行设置…</p></section>
          <div class="residentMenuSession" id="nodeMenuSession"><span>Session ID</span><code id="nodeMenuSessionId" role="status">读取中…</code><button class="portalButton is-icon is-quiet" id="nodeMenuCopySession" type="button" aria-label="复制 Session ID" title="复制当前后端会话的完整 Session ID" data-portal-icon="copy" disabled></button></div>
        </section>
        <section id="nodeReportingPanel" role="tabpanel" aria-labelledby="nodeReportingTab" hidden>
          <section id="nodeMenuPrompt" aria-label="业务指令"></section>
          <section id="nodeMenuReporting" aria-label="汇报设置"></section>
        </section>
        `,
      }),
    });
    const modal = host.firstElementChild;
    document.body.append(modal);
    let loading = false;
    function setLoading(value) {
      loading = value;
      if (!value) modal.querySelector(".nodeSettingsPanels").style.visibility = "";
      modal.querySelector(".nodeSettingsBody").inert = value;
      modal.querySelector(".residentMenuIdentity").inert = value;
    }

    function fillPendingIdentity(residentId, resident, family) {
      const node = {...resident, id: residentId};
      $id("nodeMenuName").textContent = resident?.title || residentId;
      $id("nodeMenuPortrait").textContent = (resident?.title || "R").slice(0, 1);
      $id("nodeResidentIdentityReadout").textContent = residentId;
      $id("nodeLineageIdentityReadout").textContent = menuState.lineage?.title || resident?.lineage_id || "";
      renderNodeSettingsIntake(node);
      if (!resident?.intake_state) $id("nodeSettingsIntakeState").textContent = "—";
      $id("nodeDescriptionText").textContent = resident?.description || "—";
      $id("nodeDescriptionReadout").hidden = !resident;
      $id("removeNodeBtn").hidden = !resident || Boolean(family);
      $id("nodeMenuFamilySettings").hidden = !family;
      if (family) renderFamilySettings({residentId});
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
    const dialog = window.PortalUI.createDialogController({
      modal, openClass: "portalDialogOpen", backdropClose: true, escapeClose: true,
      onOpen: () => { modal.hidden = false; },
      beforeClose: () => {
        const context = menuState.nodeMenuContext;
        if (loading) return true;
        void leaveNodeMenu().then(allowed => { if (allowed && context === menuState.nodeMenuContext) dialog.close({force: true}); });
        return false;
      },
      onClose: () => { openSequence++; openingResidentId = ""; modal.hidden = true; disposeGroupPanel(); disposeNodeMailbox(); disposeNodeHarness(); disposeNodeEditor(); disposeNodeMenu(); menuState.nodeTransferContext = null; },
    });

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

    const { loadNodeMenuIdentity } = PortalResidentMenuIdentity.createIdentity({
      $id, menuState, nodeMenuNotice, renderNodeSettingsIntake,
    });

    const { loadNodeJournal } = PortalResidentMenuJournal.createJournal({ $id, esc, menuState });

    const { focusNodeDuty, loadNodeDuties } = PortalResidentMenuDuties.createDuties({
      $id, changed, esc, menuState, switchNodeSettingsTab, toast,
    });

    const { loadNodeMemory } = PortalResidentMenuMemory.createMemory({
      $id, esc, focusNodeDuty, menuState, switchNodeSettingsTab,
    });

    const { loadNodeMenuRuntime, loadNodeMenuReporting, mountNodeMenuPrompt, renderNodeMenuSession } = PortalResidentMenuRuntime.createRuntime({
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
        if (loading) fillPendingIdentity(residentId, projection.resident, projection.family_facade);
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

  async function open(options = {}, signal) {
    const sequence = ++openSequence;
    const isCurrent = () => sequence === openSequence && !signal?.aborted;
    openingResidentId = String(options.residentId || options.principalId || nodeResidentId(options.node)).trim();
    const active = (options.group?.tabs || []).find(tab => tab.key === options.group.active);
    if (active && !active.residentId) {
      if (!options.lineage) throw new TypeError("lineage is required");
      instance ||= createMenu();
      if (!await instance.open({...options, node: null}, isCurrent)) return null;
      return instance;
    }
    const residentId = String(options.residentId || options.principalId || nodeResidentId(options.node));
    if (!residentId) throw new TypeError("residentId is required");
    instance ||= createMenu();
    const cached = window.PortalResidentProjection?.peek?.(residentId);
    const knownNode = options.node || cached?.resident;
    if ((!knownNode || !options.lineage) && !await instance.waiting(residentId, isCurrent, knownNode, cached?.family_facade, options)) return null;
    try {
      const nodeRead = knownNode || window.PortalResidentProjection.load(residentId).then(result => {
        if (!result.resident) throw new Error("Resident 不存在或不可访问");
        if (isCurrent()) instance.updateLoading(residentId, result);
        return result.resident;
      });
      const readLineage = lineageId => window.PortalInstructionClient.execute("GetLineage", {lineage_id: lineageId}).then(result => result.lineage);
      const [node, lineage, runtime] = await Promise.all([
        nodeRead,
        options.lineage || Promise.resolve(nodeRead).then(node => readLineage(node.lineage_id || options.lineageId)),
        options.node ? null : window.PortalInstructionClient.execute("ListResidentStates", {resident_ids: [residentId], include_viewer_state: false})
          .then(result => result.states?.[0] || null),
      ]);
      if (!isCurrent()) return null;
      openingResidentId = "";
      const menuNode = {...node, id: residentId, backend: node.provider || node.backend,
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
})();
