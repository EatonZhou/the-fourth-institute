import PortalResidentMenuFrame from "./portal_resident_menu_frame.mjs";
export default (() => {
  "use strict";



  // The Menu of one Resident: opening it (its menu context, name, identity
  // readouts, intake switch, Move button and removal), leaving and
  // disposing it, the status line, saving a new name, switching intake and
  // deleting the Resident.

  const DEPENDENCIES = Object.freeze([
    "$id", "changed", "dialog", "disposeFamilySettings", "disposeNodeEditor", "disposeNodeHarness",
    "disposeNodeMailbox", "leaveNodeEditor", "refreshOverview", "loadNodeMenuIdentity", "renderFamilySettings", "menuState",
    "nodeIntakeState", "nodeResidentId", "renderNodeSettingsTab", "switchNodeSettingsTab",
    "toast", "transferBlocker",
  ]);

  function createResident(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalResidentMenuResident is missing: ${missing.join(", ")}`);
    const {
      $id, changed, dialog, disposeFamilySettings, disposeNodeEditor, disposeNodeHarness, disposeNodeMailbox,
      leaveNodeEditor, refreshOverview, loadNodeMenuIdentity, renderFamilySettings, menuState, nodeIntakeState, nodeResidentId,
      renderNodeSettingsTab, switchNodeSettingsTab, toast, transferBlocker,
    } = dependencies;

    // Only the intake switch needs a confirmed state. Keep the rest of the
    // menu usable while this read is pending, including when it fails.
    async function readState(context) {
      const {residentId} = context;
      const state = await window.PortalResidentProtocol?.liveState?.(residentId);
      if (nodeIntakeState(state) || menuState.nodeMenuContext !== context) return state;
      const result = await window.PortalInstructionClient.execute("ListResidentStates", {
        resident_ids: [residentId], include_viewer_state: false,
      });
      return result.states?.[0]?.state;
    }

    async function loadState(context) {
      context.readingState = true;
      renderNodeSettingsIntake(context.node);
      const state = await readState(context).catch(() => null);
      if (menuState.nodeMenuContext !== context) return;
      context.readingState = false;
      if (state) {
        context.node = {...context.node, intake_state: state.intake_state,
          work_state: state.work_state || context.node.work_state,
          error: state.error ?? context.node.error,
          last_activity_at: state.last_activity_at || context.node.last_activity_at};
        refreshOverview(context);
      }
      renderNodeSettingsIntake(context.node);
    }

    function renderNodeSettingsIntake(node) {
      const panel = $id("nodeSettingsIntake");
      if (!panel) return;
      const available = !!nodeResidentId(node);
      panel.hidden = !available;
      if (!available) return;
      const intakeState = menuState.nodeMenuContext?.pendingIntake ?? nodeIntakeState(node);
      const busy = !!menuState.nodeMenuContext?.intakeBusy;
      const button = $id("nodeSettingsIntakeToggle");
      panel.dataset.state = intakeState;
      if (!intakeState) {
        const pending = !menuState.nodeMenuContext || !!menuState.nodeMenuContext.readingState;
        button.disabled = pending;
        button.removeAttribute("role");
        button.removeAttribute("aria-checked");
        button.setAttribute("aria-busy", String(pending));
        const label = pending ? window.PortalI18n.t("读取中…") : window.PortalI18n.t("重试");
        button.title = $id("nodeSettingsIntakeHint").textContent = pending ? label : window.PortalI18n.t("加载失败");
        button.setAttribute("aria-label", label);
        $id("nodeSettingsIntakeState").textContent = pending ? "—" : label;
        return;
      }
      button.setAttribute("aria-label", window.PortalI18n.t("切换接单状态"));
      $id("nodeSettingsIntakeState").textContent = busy ? window.PortalI18n.t("切换中…") : intakeState.toUpperCase();
      $id("nodeSettingsIntakeHint").textContent = intakeState === "closed"
        ? window.PortalI18n.t("当前工作不会中断；新消息只进入 queue，切回 OPEN 后恢复执行。")
        : window.PortalI18n.t("空闲时会立即执行新消息；设为 CLOSED 后，新消息只进入 queue。");
      button.disabled = busy || menuState.nodeMenuContext?.canSetIntake !== true;
      button.setAttribute("role", "switch");
      button.setAttribute("aria-busy", String(busy));
      button.setAttribute("aria-checked", String(intakeState === "open"));
      button.title = $id("nodeSettingsIntakeHint").textContent;

    }

    function nodeSettingsNode() {
      return menuState.nodeMenuContext?.node || null;
    }

    async function openNodeSettingsModal(requestedNode, tab = "identity") {
      if (menuState.nodeTransferInFlight) {
        toast(window.PortalI18n.t("迁移正在处理，请等待本次操作结束。"), "info");
        return;
      }
      const node = requestedNode;
      if (!node) return;
      disposeNodeEditor();
      disposeNodeMailbox();
      disposeNodeHarness();
      renderNodeSettingsTab("identity");
      $id("nodeSettingsNameLabel").textContent = window.PortalI18n.t("Resident 名称");
      $id("nodeSettingsName").value = node.title || "";
      const family = (menuState.lineage.function_blocks || []).find(block => block.family?.facade === nodeResidentId(node)) || null;
      disposeNodeMenu(Boolean(family));
      menuState.nodeMenuContext = { residentId: nodeResidentId(node), lineageId: menuState.lineage.lineage_id, node, tab, busy: false };
      PortalResidentMenuFrame.fillIdentity($id("nodeSettingsModal"), nodeResidentId(node), node, menuState.lineage);
      menuState.nodeMenuContext.family = family;
      $id("nodeMenuSession").hidden = Boolean(menuState.nodeMenuContext.family);
      $id("nodeMenuFamilySettings").hidden = !menuState.nodeMenuContext.family;
      const extensions = $id("nodeMenuExtensions");
      extensions.replaceChildren(); extensions.hidden = true;
      extensions.dataset.residentId = nodeResidentId(node);
      $id("nodeMenuName").textContent = node.title || nodeResidentId(node);
      $id("nodeSettingsDescription").value = node.description || "";
      $id("nodeIdentitySaveStatus").hidden = true;
      $id("nodeSettingsName").readOnly = true;
      $id("nodeSettingsDescription").readOnly = true;
      $id("nodeIdentitySave").disabled = true;
      $id("nodeMenuRename").disabled = true;
      $id("nodeDescriptionEdit").disabled = true;
      $id("nodeSettingsForm").hidden = true;
      $id("nodeDescriptionReadout").hidden = false;
      $id("nodeMenuStatus").hidden = true;
      $id("nodeMenuPortrait").textContent = (node.title || "R").slice(0, 1);
      $id("nodeJournalRows").replaceChildren();
      $id("nodeMenuReporting").replaceChildren();
      $id("nodeJournalRetry").hidden = true;
      $id("nodeMenuRuntime").textContent = window.PortalI18n.t("正在读取运行设置…");
      $id("nodeMenuSessionId").textContent = window.PortalI18n.t("读取中…");
      $id("nodeMenuCopySession").disabled = true;
      void loadNodeMenuIdentity(menuState.nodeMenuContext);
      $id("nodeSettingsTitle").textContent = window.PortalI18n.t("Menu");
      renderNodeSettingsIdentity(node);
      if (nodeIntakeState(node)) renderNodeSettingsIntake(node);
      else void loadState(menuState.nodeMenuContext);

      const removeButton = $id("removeNodeBtn");
      const transferBlocked = transferBlocker(menuState.lineage, nodeResidentId(node));
      menuState.nodeTransferContext = null;
      $id("nodeTransferFields").hidden = true;
      $id("transferNodeBtn").disabled = Boolean(transferBlocked);
      $id("transferNodeBtn").title = transferBlocked || window.PortalI18n.t("迁移 Resident 身份、成员关系及自有 Workspace");
      $id("transferNodeBtn").setAttribute("aria-expanded", "false");
      removeButton.hidden = Boolean(menuState.nodeMenuContext.family);
      removeButton.disabled = true;
      removeButton.textContent = window.PortalI18n.t("删除节点");
      removeButton.title = window.PortalI18n.t("Resident 将标记为已删除，并移除 Session 和图引用；所属目录及其嵌套对象按资源归属永久删除，共享目录中的其他文件保留；绑定同步解除。对话与运行轨迹保留。");
      dialog.open();
      if (tab === "identity" && menuState.nodeMenuContext.family) renderFamilySettings(menuState.nodeMenuContext);
      if (tab !== "identity") await switchNodeSettingsTab(tab);
    }

    function disposeNodeMenu(keepFamilyView = false) {
      if (!keepFamilyView) disposeFamilySettings();
      menuState.nodeMenuContext?.disposePin?.();
      menuState.nodeMenuContext?.unobserveSession?.();
      menuState.nodeMenuContext?.avatarEditor?.destroy();
      menuState.nodeMenuContext?.runtimeController?.destroy();
      $id("nodeMenuAvatar").replaceChildren();
      menuState.nodeMenuContext = null;

    }

    function removeDeletedResidents(deleted) {
      if (deleted.has(menuState.nodeMenuContext?.residentId)) dialog.close({force: true});
    }

    async function leaveNodeMenu() {
      if (!await leaveNodeEditor()) return false;
      if (!await confirmIdentityLeave()) return false;
      return !menuState.nodeMenuContext?.busy && !menuState.nodeMenuContext?.saving && !menuState.nodeMenuContext?.avatarEditor?.isBusy();
    }

    async function confirmIdentityLeave() {
      const context = menuState.nodeMenuContext;
      const node = context?.node;
      if (!node || !context.canEditIdentity) return true;
      const dirty = $id("nodeSettingsName").value.trim() !== node.title ||
        $id("nodeSettingsDescription").value !== (node.description || "");
      if (dirty) {
        const approved = await window.PortalUI.confirm({
          title: window.PortalI18n.t("放弃未保存的基本信息？"),
          confirmLabel: window.PortalI18n.t("放弃修改"),
        });
        if (!approved || context !== menuState.nodeMenuContext) return false;
      }
      $id("nodeSettingsName").value = node.title || "";
      $id("nodeSettingsDescription").value = node.description || "";
      $id("nodeIdentitySaveStatus").hidden = true;
      $id("nodeSettingsForm").hidden = true;
      $id("nodeDescriptionReadout").hidden = false;
      return true;
    }

    function nodeMenuNotice(message, retry = null) {
      $id("nodeMenuStatus").textContent = message;
      $id("nodeMenuStatus").hidden = !message;
      if (retry) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "portalButton is-compact";
        button.textContent = window.PortalI18n.t("重试");
        button.addEventListener("click", retry);
        $id("nodeMenuStatus").append(button);
      }
    }

    function renderNodeSettingsIdentity(node) {
      if (!node) return;
      $id("nodeLineageIdentityReadout").textContent = [
        menuState.lineage?.title,
        menuState.lineage?.lineage_id,
      ].filter(Boolean).join(" · ");
      $id("nodeResidentIdentityReadout").textContent = nodeResidentId(node);
    }

    async function submitNodeSettings(event) {
      event.preventDefault();
      if (menuState.nodeTransferInFlight || menuState.nodeMenuContext?.saving) return;
      const node = nodeSettingsNode();
      if (!node) return;
      const context = menuState.nodeMenuContext;
      if (!context?.canEditIdentity) return;
      const status = $id("nodeIdentitySaveStatus");
      const title = $id("nodeSettingsName").value.trim();
      const description = $id("nodeSettingsDescription").value;
      const changes = {...(title !== node.title ? {title} : {}),
        ...(description !== (node.description || "") ? {description} : {})};
      if (!Object.keys(changes).length) {
        $id("nodeSettingsForm").hidden = true;
        $id("nodeDescriptionReadout").hidden = false;
        return;
      }
      context.saving = true;
      $id("nodeIdentitySave").disabled = true;
      $id("nodeMenuRenameCancel").disabled = true;
      status.hidden = false;
      status.textContent = window.PortalI18n.t("保存中");
      try {
        const response = await window.PortalInstructionClient.execute("UpdateResident", {
          resident_id: context.residentId, lineage_id: context.lineageId, ...changes,
        }, {idempotencyKey: `resident-identity:${window.PortalUIPrimitives.randomUUID()}`});
        window.PortalResidentProjection?.invalidate?.(context.residentId);
        if (menuState.nodeMenuContext !== context) return;
        context.node = {...context.node, ...changes, ...response.resident};
        $id("nodeMenuName").textContent = context.node.title;
        $id("nodeSettingsName").value = context.node.title;
        $id("nodeSettingsDescription").value = context.node.description || "";
        refreshOverview(context);
        $id("nodeSettingsForm").hidden = true;
        $id("nodeDescriptionReadout").hidden = false;
        $id("nodeDescriptionEdit").focus();
        status.textContent = window.PortalI18n.t("已保存");
        await changed({type: "rename", residentId: context.residentId, lineageId: context.lineageId, result: response});
      } catch (error) {
        if (menuState.nodeMenuContext === context) status.textContent = error.message || String(error);
      } finally {
        context.saving = false;
        if (menuState.nodeMenuContext === context) {
          $id("nodeIdentitySave").disabled = false;
          $id("nodeMenuRenameCancel").disabled = false;
        }
      }
    }

    async function updateIntake(node) {
      const context = menuState.nodeMenuContext;
      if (!context || context.intakeBusy || context.readingState) return;
      if (!nodeIntakeState(node)) return loadState(context);
      if (context.canSetIntake !== true) return;
      const open = nodeIntakeState(node) === "closed";
      context.pendingIntake = open ? "open" : "closed";
      context.intakeBusy = true;
      nodeMenuNotice("");
      renderNodeSettingsIntake(node);
      let result;
      try {
        result = await window.PortalResidentService.setIntake({resident_id: context.residentId, open});
        if (menuState.nodeMenuContext !== context) return;
        const failure = result?.failed?.find(item => item.resident_id === context.residentId);
        if (failure) throw new Error(failure.error || window.PortalI18n.t("接单状态切换失败。"));
        if (!result?.changed_resident_ids?.includes(context.residentId)
            && !result?.unchanged_resident_ids?.includes(context.residentId)) {
          throw new Error(window.PortalI18n.t("服务器未确认接单状态，请重新打开菜单核对。"));
        }
        context.node = {...context.node, intake_state: open ? "open" : "closed"};
      } catch (error) {
        if (menuState.nodeMenuContext === context) nodeMenuNotice(error.message);
        return;
      }
      finally {
        if (menuState.nodeMenuContext === context) {
          delete context.pendingIntake;
          context.intakeBusy = false;
          renderNodeSettingsIntake(context.node);
        }
      }
      void changed({type: "intake", residentId: context.residentId, lineageId: context.lineageId, result})
        .catch(error => { if (menuState.nodeMenuContext === context) nodeMenuNotice(error.message); });
    }

    async function removeResident(node) {
      const context = menuState.nodeMenuContext;
      if (!context || context.busy || context.saving) return;
      if (menuState.options.onDelete) {
        context.busy = true;
        const closeAfterConfirmation = () => {
          if (menuState.nodeMenuContext === context) dialog.close({force: true});
        };
        try {
          if (await menuState.options.onDelete(node, closeAfterConfirmation)) closeAfterConfirmation();
        }
        finally { context.busy = false; }
        return;
      }
      if (!await window.PortalUI.confirm({title: window.PortalI18n.t("删除 Resident？"), message: window.PortalI18n.text`删除「${node.title}」将移除 Session 和图引用；所属目录及其嵌套对象按资源归属永久删除，共享目录中的其他文件保留；绑定同步解除。对话与运行轨迹保留。`, confirmLabel: window.PortalI18n.t("删除"), tone: "danger"}) || menuState.nodeMenuContext !== context) return;
      context.busy = true;
      // The owner continues the formal instruction independently of this menu.
      // Keep observing the result after closing; do not await it to release UI.
      const principal = window.PortalIdentity?.username?.();
      const removal = window.PortalResidentService.remove({resident_id: context.residentId, lineage_id: context.lineageId});
      if (menuState.nodeMenuContext === context) dialog.close({force: true});
      const samePrincipal = () => !principal || principal === window.PortalIdentity?.username?.();
      void removal.then(result => samePrincipal() ? changed({type: "delete", residentId: context.residentId, lineageId: context.lineageId, result}) : undefined)
        .catch(error => { if(samePrincipal()) toast(`${window.PortalI18n.t("删除")}: ${error.message}`, "error"); })
        .finally(() => { context.busy = false; });
    }

    return {
      disposeNodeMenu, confirmIdentityLeave, leaveNodeMenu, nodeMenuNotice, nodeSettingsNode, openNodeSettingsModal, removeResident,
      removeDeletedResidents, submitNodeSettings, updateIntake, renderNodeSettingsIntake,
    };
  }

  return Object.freeze({ createResident, dependencies: DEPENDENCIES });
})();
