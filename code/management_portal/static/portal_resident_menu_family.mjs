import PortalResidentMenuFrame from "./portal_resident_menu_frame.mjs";
export default (() => {
  "use strict";



  // A Family facade's settings: member expansion, the members' status, adding members, and Unfamilize or
  // deleting the Family.

  const DEPENDENCIES = Object.freeze([
    "$id", "changed", "dialog", "esc", "familyBlocks", "familyMemberCandidates", "menuState",
    "nodeMenuNotice", "nodeResidentId", "removeFamily", "toast",
  ]);

  function createFamily(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalResidentMenuFamily is missing: ${missing.join(", ")}`);
    const {
      $id, changed, dialog, esc, familyBlocks, familyMemberCandidates, menuState,
      nodeMenuNotice, nodeResidentId, removeFamily, toast,
    } = dependencies;

    let familySettingsView = null;

    let mountedResidentId;

    function disposeFamilySettings() {
      familySettingsView?.destroy();
      familySettingsView = null;
      mountedResidentId = null;
      $id("nodeMenuFamilySettings").replaceChildren();
    }

    function renderFamilySettings(context) {
      if (mountedResidentId === context.residentId) {
        // The inert preview mounts the roster with only a resident ID.
        // Bind the authorized Family without restarting its subscriptions.
        if (context.family) bindExpansion($id("nodeMenuFamilySettings"), context);
        return;
      }
      disposeFamilySettings();
      mountedResidentId = context.residentId;
      const root = $id("nodeMenuFamilySettings");
      PortalResidentMenuFrame.fillFamily(root);
      if (context.family) bindExpansion(root, context);
      const members = root.querySelector("[data-family-members]");
      const mountMembers = surface => {
        if (root.contains(members)) familySettingsView = surface.mountFamilyStatus(context.residentId, members);
      };
      if (window.PortalChatWorkspace) mountMembers(window.PortalChatWorkspace);
      // Settings can open on a page without a conversation or a workbench.
      else Promise.all([
        import("./chat_workspace_family_status.mjs"), import("./chat_workspace_runtime_settings.mjs"),
        import("./resident_protocol.js"),
      ]).then(([{default: status}, {default: runtime}]) => {
        mountMembers(status.createFamilyStatus({
          escapeHtml: esc, sessionRestartActive: runtime.sessionRestartActive,
          footerTime: value => window.PortalUI?.formatDateTime?.(value, {style: "compact"}) || String(value || ""),
        }));
      }).catch(error => {
        if (root.contains(members)) members.textContent = window.PortalI18n.message(error.message || error);
      });
      root.querySelector("[data-family-add]").addEventListener("click", () => openFamilyMemberPicker(menuState.nodeMenuContext));
      root.querySelectorAll("[data-family-action]").forEach(button => button.addEventListener("click", () => changeFamily(button.dataset.familyAction)));
    }

    function bindExpansion(root, context) {
      const controls = root.querySelector("[data-family-expansion]");
      const error = controls.querySelector("[role=alert]");
      const refresh = () => {
        const policy = context.family?.family?.member_expansion;
        for (const radio of controls.querySelectorAll("input")) radio.checked = radio.value === policy?.mode;
        controls.querySelector("[data-inherited]").hidden = !!policy?.mode;
        const pending = controls.querySelector("[data-proposal]");
        const proposal = policy?.proposal;
        pending.hidden = !proposal;
        if (proposal) {
          pending.querySelector("strong").textContent = proposal.title;
          pending.querySelector("p").textContent = proposal.responsibility;
          pending.querySelector("small").textContent = proposal.reason;
        }
      };
      async function submit(update) {
        if (context.busy || context.saving) { refresh(); return; }
        const current = () => menuState.nodeMenuContext === context && root.contains(controls);
        const block = context.family;
        const actions = [...root.querySelectorAll("[data-family-add], [data-family-action]")];
        context.busy = controls.disabled = true;
        actions.forEach(button => { button.disabled = true; });
        error.hidden = true;
        try {
          const result = await window.PortalInstructionClient.execute("UpdateFamily", {
            lineage_id: context.lineageId, family_id: block.family.resource_id || block.id, ...update,
          });
          window.PortalResidentProjection.invalidate(context.residentId);
          if (!current()) return;
          context.family = result.function_block;
          menuState.lineage = {...menuState.lineage, function_blocks: (menuState.lineage.function_blocks || [])
            .map(item => item.id === block.id ? result.function_block : item)};
          refresh();
          toast(window.PortalI18n.t("成员自动扩展已更新。"));
          if (update.member_decision?.action === "accept") {
            disposeFamilySettings();
            renderFamilySettings(context);
          }
          try {
            await changed({type: "family-members", residentId: context.residentId, lineageId: context.lineageId, result});
          } catch (err) {
            if (menuState.nodeMenuContext === context) nodeMenuNotice(err.message);
          }
        } catch (err) {
          if (current()) {
            refresh();
            error.textContent = err.message;
            error.hidden = false;
          }
        } finally {
          context.busy = controls.disabled = false;
          actions.forEach(button => { button.disabled = false; });
        }
      }
      controls.onchange = event => void submit({member_expansion_mode: event.target.value});
      for (const button of controls.querySelectorAll("[data-decision]")) {
        button.onclick = () => void submit({member_decision: {
          id: context.family.family.member_expansion.proposal.id, action: button.dataset.decision,
        }});
      }
      refresh();
    }

    async function openFamilyMemberPicker(context) {
      if (menuState.nodeMenuContext !== context || context.busy || context.saving) return;
      const root = $id("nodeMenuFamilySettings");
      const button = root.querySelector("[data-family-add]");
      const panel = root.querySelector("#familyMemberPicker");
      if (!panel.hidden) { panel.querySelector("input")?.focus(); return; }
      const request = {};
      context.memberPickerRequest = request;
      panel.hidden = false;
      button.setAttribute("aria-expanded", "true");
      const close = () => { context.memberPickerRequest = null; panel.hidden = true; panel.replaceChildren(); button.setAttribute("aria-expanded", "false"); button.focus(); };
      const current = () => menuState.nodeMenuContext === context && context.memberPickerRequest === request && panel.isConnected && !panel.hidden;
      panel.innerHTML = window.PortalI18n.html`<p role="status">正在读取可添加的成员…</p><button class="portalButton is-compact" type="button" data-member-cancel>取消</button>`;
      panel.querySelector("[data-member-cancel]").onclick = close;
      let snapshot, family;
      try {
        const result = await window.PortalInstructionClient.execute("GetLineage", {lineage_id: context.lineageId});
        if (!current()) return;
        snapshot = result.lineage;
        family = familyBlocks(snapshot).find(block => block.id === context.family.id);
        if (!family) throw new Error(window.PortalI18n.t("Family 已不存在，请重新打开 Menu。"));
      } catch (error) {
        if (!current()) return;
        panel.innerHTML = window.PortalI18n.html`<p role="alert">${esc(error.message)}</p><button class="portalButton is-compact" type="button" data-member-retry>重试</button><button class="portalButton is-compact" type="button" data-member-cancel>取消</button>`;
        panel.querySelector("[data-member-retry]").onclick = () => { close(); void openFamilyMemberPicker(context); };
        panel.querySelector("[data-member-cancel]").onclick = close;
        return;
      }
      const candidates = familyMemberCandidates(snapshot, family);
      const selected = new Set();
      panel.innerHTML = window.PortalI18n.html`<form data-member-form>
        <p class="paneNote">选择同一 Lineage 中已有的 Resident 加入当前 Family。</p>
        <fieldset><input type="search" data-member-search aria-label="搜索名称或 Resident ID" placeholder="搜索名称或 Resident ID" autocomplete="off" />
        <div class="residentMenuMemberOptions" data-member-options></div>
        <p class="paneNote" data-member-empty hidden></p>
        <p class="residentMenuMemberError" role="alert" data-member-error hidden></p>
        <div class="residentMenuMemberActions"><button class="portalButton is-compact" type="button" data-member-cancel>取消</button><button class="portalButton is-primary is-compact" type="submit" data-member-submit disabled>添加所选</button></div>
        </fieldset></form>`;
      const search = panel.querySelector("[data-member-search]");
      const submit = panel.querySelector("[data-member-submit]");
      const errorLine = panel.querySelector("[data-member-error]");
      const draw = () => {
        const query = search.value.trim().toLocaleLowerCase();
        const matches = candidates.filter(node => `${node.title || ""} ${nodeResidentId(node)}`.toLocaleLowerCase().includes(query));
        panel.querySelector("[data-member-options]").innerHTML = matches.map(node => {
          const id = nodeResidentId(node);
          return `<label class="residentMenuMemberOption"><input type="checkbox" value="${esc(id)}"${selected.has(id) ? " checked" : ""} /><span><strong>${esc(node.title || id)}</strong><code>${esc(id)}</code></span></label>`;
        }).join("");
        const empty = panel.querySelector("[data-member-empty]");
        empty.hidden = matches.length > 0;
        empty.textContent = window.PortalI18n.t(candidates.length ? "没有匹配的 Resident。" : "暂无可添加的成员。当前成员、已加入其他 Family 的 Resident 和内部角色不会列出。");
      };
      search.addEventListener("input", draw);
      panel.querySelector("[data-member-options]").addEventListener("change", event => {
        const checkbox = event.target.closest('input[type="checkbox"]');
        if (!checkbox) return;
        if (checkbox.checked) selected.add(checkbox.value); else selected.delete(checkbox.value);
        submit.disabled = !selected.size;
        submit.textContent = window.PortalI18n.text`添加所选（${selected.size}）`;
      });
      panel.querySelector("[data-member-cancel]").onclick = close;
      panel.querySelector("form").onsubmit = async event => {
        event.preventDefault();
        if (!current() || context.busy || !selected.size) return;
        context.busy = true;
        const actions = [...root.querySelectorAll("[data-family-action], [data-family-add]")];
        actions.forEach(action => { action.disabled = true; });
        panel.querySelector("fieldset").disabled = true;
        errorLine.hidden = true;
        let result;
        try {
          result = await window.PortalInstructionClient.execute("UpdateFamily", {
            lineage_id: context.lineageId, family_id: family.family?.resource_id || family.id, add_member_ids: [...selected],
          }, {expectedVersion: snapshot.revision});
        } catch (error) {
          if (current()) { errorLine.textContent = error.message; errorLine.hidden = false; }
        } finally {
          context.busy = false;
          actions.forEach(action => { action.disabled = false; });
          panel.querySelector("fieldset").disabled = false;
        }
        if (!result || !current()) return;
        context.family = result.function_block;
        menuState.lineage = {...menuState.lineage, function_blocks: (menuState.lineage.function_blocks || []).map(block => block.id === family.id ? result.function_block : block)};
        window.PortalResidentProjection.invalidate(context.residentId);
        disposeFamilySettings();
        renderFamilySettings(context);
        root.querySelector("[data-family-add]").focus();
        toast(window.PortalI18n.text`已添加 ${selected.size} 位成员。`);
        try {
          await changed({type: "family-members", residentId: context.residentId, lineageId: context.lineageId, result});
        } catch (error) {
          if (menuState.nodeMenuContext === context) nodeMenuNotice(window.PortalI18n.text`成员已添加，刷新失败：${error.message}`);
        }
      };
      draw(); search.focus();
    }

    async function changeFamily(action) {
      const context = menuState.nodeMenuContext;
      if (!context?.family || context.busy || context.saving) return;
      context.busy = true;
      const buttons = [...$id("nodeMenuFamilySettings").querySelectorAll("[data-family-action]")];
      buttons.forEach(button => {button.disabled = true;});
      try {
        const result = await removeFamily({family: context.family, lineageId: context.lineageId, action});
        if (!result) return;
        if (menuState.nodeMenuContext === context) dialog.close({force: true});
        await changed({type: action === "delete" ? "delete-family" : "unfamilize", residentId: context.residentId,
          lineageId: context.lineageId, result});
      } catch (error) { if (menuState.nodeMenuContext === context) nodeMenuNotice(error.message); }
      finally { context.busy = false; buttons.forEach(button => {button.disabled = false;}); }
    }

    return {
      disposeFamilySettings, renderFamilySettings,
    };
  }

  return Object.freeze({ createFamily, dependencies: DEPENDENCIES });
})();
