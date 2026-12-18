export default (() => {
  "use strict";



  // Resident tab navigation and selected-panel lifecycle.

  const DEPENDENCIES = Object.freeze([
    "$id", "changed", "confirmIdentityLeave", "disposeFamilySettings", "prepareTab",
    "refreshOverview", "renderFamilySettings", "menuState", "nodeResidentId", "nodeSettingsNode", "toast",
  ]);

  function createTabs(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalResidentMenuTabs is missing: ${missing.join(", ")}`);
    const {
      $id, changed, confirmIdentityLeave, disposeFamilySettings, prepareTab, refreshOverview, renderFamilySettings, menuState,
      nodeResidentId, nodeSettingsNode, toast,
    } = dependencies;

    let nodeEditorInstance = null;
    let nodeEditorEpoch = 0;
    let nodeEditorTransition = false;

    function disposeNodeEditor() {
      nodeEditorEpoch += 1;
      nodeEditorInstance?.destroy?.();
      nodeEditorInstance = null;
      $id("nodeDetailsPanel")?.replaceChildren();
      $id("nodeToolsEditor")?.replaceChildren();
      $id("nodeMenuPrompt")?.replaceChildren();
      const extensions = $id("nodeMenuExtensions");
      if (extensions) { extensions.replaceChildren(); extensions.hidden = true; }
    }

    async function leaveNodeEditor() {
      if (nodeEditorTransition || menuState.nodeTransferInFlight || menuState.nodeMenuContext?.busy || menuState.nodeMenuContext?.saving || menuState.nodeMenuContext?.intakeBusy || menuState.nodeMenuContext?.extensionBusy) return false;
      if (nodeEditorInstance?.isBusy?.() || nodeHarnessInstance?.isBusy?.()) {
        toast(window.PortalI18n.t(selectedTab() === "tools" ? "工具设置正在保存，请稍后再试。" : "凭证操作正在处理，请稍后再试。"), "info");
        return false;
      }
      const epoch = nodeEditorEpoch;
      nodeEditorTransition = true;
      try {
        if (nodeEditorInstance?.hasUnsavedChanges?.() && !await window.PortalUI.confirm({
          title: window.PortalI18n.t("放弃未保存的修改？"),
          confirmLabel: window.PortalI18n.t("放弃修改"), tone: "danger",
        })) return false;
        return epoch === nodeEditorEpoch && !nodeEditorInstance?.isBusy?.();
      } finally {
        nodeEditorTransition = false;
      }
    }

    // The node dialog's vertical navigation: tab name -> [tab button, panel].
    const tablist = $id("nodeIdentityTab").closest('[role="tablist"]');
    const tabs = new Map(Array.from(tablist.querySelectorAll("[data-resident-tab]"), button => [button.dataset.residentTab, button]));
    const selectedTab = () => Array.from(tabs).find(([, button]) => button.getAttribute("aria-selected") === "true")?.[0] || "identity";
    const panelOf = button => $id(button.getAttribute("aria-controls"));
    let nodeMailboxInstance = null;
    let nodeHarnessInstance = null;

    // The Harness page holds the Resident's Harness settings, moved here from the Chat gear.
    function disposeNodeHarness() {
      nodeHarnessInstance?.destroy?.();
      nodeHarnessInstance = null;
      $id("nodeHarnessContent")?.replaceChildren();
    }

    // The Mailbox tab follows the queue only while it is open.
    function disposeNodeMailbox() {
      nodeMailboxInstance?.destroy?.();
      nodeMailboxInstance = null;
      $id("nodeMailboxPanel")?.replaceChildren();
    }

    function renderNodeSettingsTab(tab) {
      for (const [name, button] of tabs) {
        const selected = name === tab;
        panelOf(button).hidden = !selected;
        button.setAttribute("aria-selected", String(selected));
        button.tabIndex = selected ? 0 : -1;
        button.classList.toggle("active", selected);
      }
      const panels = panelOf(tabs.get(tab)).closest(".nodeSettingsPanels");
      panels.scrollTop = 0;
      panels.closest(".nodeSettingsBody").scrollTop = 0;
    }

    function moveNodeSettingsTab(event) {
      const names = [...tabs.keys()];
      const index = names.indexOf(selectedTab());
      const next = {
        ArrowDown: names[(index + 1) % names.length],
        ArrowUp: names[(index + names.length - 1) % names.length],
        Home: names[0],
        End: names[names.length - 1],
      }[event.key];
      if (!next) return;
      event.preventDefault();
      void switchNodeSettingsTab(next).then(() => tabs.get(selectedTab())?.focus());
    }

    function showRouterLink(tab, panel = panelOf(tabs.get(tab))) {
      const context = menuState.nodeMenuContext;
      const router = context?.family?.family?.router;
      if (!router) return;
      panel.querySelector(".residentMenuRouterLink")?.remove();
      const notice = document.createElement("div");
      notice.className = "residentMenuRouterLink";
      const name = menuState.lineage.nodes?.find(node => nodeResidentId(node) === router)?.title || router;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "portalButton is-compact";
      button.textContent = window.PortalI18n.t("打开 Router 菜单");
      button.onclick = () => window.PortalNav.openResidentMenu({residentId: router, tab})
        .catch(error => toast(error.message, "error"));
      notice.append(window.PortalI18n.text`这些设置属于 Router ${name}`, button);
      panel.prepend(notice);
    }

    function mountWatchboardExtension(host, context) {
      const service = window.PortalResidentService;
      if (!service?.watchboard || !service?.updateWatchboard) return;
      const t = value => window.PortalI18n.t(value);
      const epoch = nodeEditorEpoch;
      const active = () => epoch === nodeEditorEpoch && menuState.nodeMenuContext === context && selectedTab() === "tools";
      const heading = document.createElement("h3");
      heading.textContent = t("扩展");
      const receipt = document.createElement("p");
      receipt.setAttribute("role", "status");
      function control(label, action) {
        const button = document.createElement("button");
        button.type = "button";
        button.className = "portalButton is-compact";
        button.textContent = t(label);
        button.onclick = action;
        return button;
      }
      async function load(message = "") {
        try {
          const result = await service.watchboard(context.residentId);
          if (!active()) return;
          const board = result.watchboard_capabilities;
          if (!board) return;
          const action = board.installed ? "remove" : "add";
          const button = control(board.installed ? "移除 Watchboard" : "安装 Watchboard", async () => {
            if (!active() || context.extensionBusy) return;
            context.extensionBusy = true;
            button.disabled = true;
            try {
              if (action === "remove" && !await window.PortalUI.confirm({title: t("移除 Watchboard？"),
                message: t("只会解除 Portal 挂载，不会删除脚本文件。"), confirmLabel: t("移除")})) return;
              if (!active()) return;
              receipt.textContent = t("保存中");
              const update = await service.updateWatchboard(action, {resident_id: context.residentId});
              window.PortalResidentProjection?.invalidate?.(context.residentId);
              const warning = update.lineageRefreshError?.message;
              await changed({type: "watchboard", residentId: context.residentId, lineageId: context.lineageId, result: update})
                .catch(error => toast(error.message, "warning"));
              await load(warning || t("已保存"));
            } catch (error) {
              if (active()) await load(error.message || String(error));
            } finally {
              context.extensionBusy = false;
              button.disabled = false;
            }
          });
          button.disabled = board.installed ? !board.can_remove : !board.can_install;
          receipt.textContent = message;
          host.replaceChildren(heading, button, receipt);
          host.hidden = false;
        } catch (error) {
          if (!active()) return;
          receipt.textContent = error.message || String(error);
          host.replaceChildren(heading, receipt, control("重试", () => void load()));
          host.hidden = false;
        }
      }
      void load();
    }

    function showOverview() {
      const context = menuState.nodeMenuContext;
      context.tab = "identity";
      refreshOverview(context);
      if (context.family) renderFamilySettings(context);
    }

    async function switchNodeSettingsTab(tab) {
      if (tab === "journal") tab = "memory";
      if (!tabs.has(tab) || selectedTab() === tab) return;
      if (menuState.nodeMenuContext?.avatarEditor?.isBusy()) { toast(window.PortalI18n.t("头像正在保存，请稍后再试。"), "info"); return; }
      if (!await leaveNodeEditor()) return;
      if (selectedTab() === "identity" && !await confirmIdentityLeave()) return;
      // Leaving Settings drops an unsaved avatar choice, and the portrait shows the saved one again.
      menuState.nodeMenuContext?.avatarEditor?.close();
      disposeNodeEditor();
      for (const notice of tablist.closest(".nodeSettingsBody").querySelectorAll(".residentMenuRouterLink")) notice.remove();
      disposeNodeMailbox();
      disposeNodeHarness();
      disposeFamilySettings();
      renderNodeSettingsTab(tab);
      const node = nodeSettingsNode();
      if (!node) return;
      menuState.nodeMenuContext.tab = tab;
      // A tab may be closed or reused for another Resident during a cold import.
      const tabEpoch = nodeEditorEpoch;
      const openingPanel = panelOf(tabs.get(tab));
      openingPanel.hidden = true;
      let controls;
      try {
        controls = await prepareTab(tab);
      } catch (error) {
        if (tabEpoch === nodeEditorEpoch) {
          renderNodeSettingsTab("identity");
          showOverview();
          toast(error.message, "error");
        }
        return;
      }
      if (tabEpoch !== nodeEditorEpoch) return;
      openingPanel.hidden = false;
      if (["tools", "harness"].includes(tab)) showRouterLink(tab);
      if (tab === "mailbox") {
        nodeMailboxInstance = window.PortalMailboxPanel?.mount({
          container: $id("nodeMailboxPanel"),
          residentId: nodeResidentId(node),
          toast,
        }) || null;
        return;
      }
      if (tab === "identity") return showOverview();
      if (tab === "reporting") {
        const context = menuState.nodeMenuContext;
        nodeEditorInstance = controls.mountNodeMenuPrompt(context);
        showRouterLink(tab, $id("nodeMenuPrompt"));
        await controls.loadNodeMenuReporting(context);
        return;
      }
      if (tab === "duties") { await controls.loadNodeDuties(); return; }
      if (tab === "memory") { await Promise.all([controls.loadNodeJournal(), controls.loadNodeMemory()]); return; }
      if (tab === "harness") {
        const residentId = nodeResidentId(node);
        if (!window.PortalChatWorkspace) {
          const epoch = nodeEditorEpoch;
          try { await window.PortalNav.loadChatWorkspace(); }
          catch (error) {
            if (epoch === nodeEditorEpoch) $id("nodeHarnessContent").textContent = window.PortalI18n.message(error.message || error);
            return;
          }
          if (epoch !== nodeEditorEpoch) return;
        }
        $id("nodeHarnessContent").replaceChildren();
        nodeHarnessInstance = window.PortalChatWorkspace?.mountResidentHarnessPanel?.({
          container: $id("nodeHarnessContent"), inline: true,
          residentId,
          onChanged: () => changed({type: "settings", residentId, lineageId: menuState.nodeMenuContext?.lineageId}),
        }) || null;
        return;
      }
      if (tab === "display") {
        const context = menuState.nodeMenuContext;
        if (context.family) {
          nodeEditorInstance = controls.mountBulkAccountSwitch($id("nodeMenuRuntime"), {
            lineageId: context.lineageId, familyFacadeId: context.residentId, scopeTitle: context.node.title,
            onChanged: () => void changed({type: "settings", residentId: context.residentId, lineageId: context.lineageId})
              .catch(error => toast(error.message || String(error), "error")),
          });
        } else {
          await controls.loadNodeMenuRuntime();
        }
        return;
      }
      if (tab === "details") {
        const epoch = nodeEditorEpoch;
        const panel = panelOf(tabs.get(tab));
        const permissionHost = document.createElement("section");
        permissionHost.className = "residentMenuPermissionRequest";
        permissionHost.setAttribute("aria-label", window.PortalI18n.t("任务权限申请"));
        permissionHost.hidden = true;
        const container = document.createElement("div");
        container.textContent = window.PortalI18n.t("正在加载 Package…");
        panel.replaceChildren(permissionHost, container);
        const permissionControl = controls.mountNodeMenuPermissionRequest(permissionHost, menuState.nodeMenuContext);
        nodeEditorInstance = permissionControl;
        try {
          const detailsInstance = await window.PortalNav.mountPrincipalDetails({ container, principalId: nodeResidentId(node) });
          if (epoch !== nodeEditorEpoch) {
            permissionControl?.destroy?.();
            detailsInstance?.destroy?.();
            return;
          }
          nodeEditorInstance = {
            isBusy: () => Boolean(permissionControl?.isBusy?.() || detailsInstance?.isBusy?.()),
            hasUnsavedChanges: () => Boolean(detailsInstance?.hasUnsavedChanges?.()),
            destroy() { permissionControl?.destroy?.(); detailsInstance?.destroy?.(); },
          };
        } catch (error) {
          if (epoch === nodeEditorEpoch) container.textContent = window.PortalI18n.text`Package 加载失败：${error.message || error}`;
        }
        return;
      }
      if (tab !== "tools") return;
      const epoch = nodeEditorEpoch;
      const container = document.createElement("div");
      container.textContent = window.PortalI18n.t("正在加载工具设置…");
      $id("nodeToolsEditor").replaceChildren(container);
      try {
        await window.PortalUIPrimitives.loadAsset("/static/portal_tool_settings.js", {ready: () => window.PortalToolSettings});
        if (epoch !== nodeEditorEpoch) return;
        const extensions = $id("nodeMenuExtensions");
        extensions.replaceChildren();
        extensions.hidden = true;
        menuState.options.renderExtensions?.(extensions, nodeResidentId(node));
        if (!extensions.hidden) {
          const heading = document.createElement("h3");
          heading.textContent = window.PortalI18n.t("扩展");
          extensions.prepend(heading);
        } else if (!menuState.options.renderExtensions) mountWatchboardExtension(extensions, menuState.nodeMenuContext);
        const instance = window.PortalToolSettings.mount(container, {
          residentId: nodeResidentId(node), inline: true,
          projectId: menuState.lineage.project_id || node.project_id,
        });
        if (epoch !== nodeEditorEpoch) {
          instance?.destroy?.();
          return;
        }
        nodeEditorInstance = instance;
      } catch (error) {
        if (epoch === nodeEditorEpoch) container.textContent = window.PortalI18n.text`工具设置加载失败：${error.message || error}`;
      }
    }

    return {
      disposeNodeEditor, disposeNodeHarness, disposeNodeMailbox, leaveNodeEditor, moveNodeSettingsTab,
      renderNodeSettingsTab, switchNodeSettingsTab,
    };
  }

  return Object.freeze({ createTabs, dependencies: DEPENDENCIES });
})();
