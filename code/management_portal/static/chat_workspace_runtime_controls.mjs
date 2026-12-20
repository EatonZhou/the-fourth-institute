import PortalChatWorkspaceRuntimeSettings from "./chat_workspace_runtime_settings.mjs";
export default (() => {
  // One Workspace's runtime controls, for the Resident whose Chat this is
  // (contractResidentId). PortalResidentRuntimeController holds the Resident's
  // settings, catalog and dialogs; this part binds one for the contract's
  // Resident and follows the contract to another Resident. The composer's
  // runtime button shows the settings and opens the Resident Menu; the header
  // button opens the Session restart when the contract offers one and
  // refreshes the Chat otherwise; the header shows a restart in progress. The
  // Chat refreshes when the controller reports a change: a saved setting or a
  // restart that ended. While the host changes the Resident
  // (releaseRuntimeTarget) the controls wait for the next contract;
  // destroyRuntimeControls lets the Resident go.
  const { createSessionRestartProgress, residentRuntimeStatusText, sessionRestartActive } = PortalChatWorkspaceRuntimeSettings;

  function createRuntimeControls({ contractResidentId, contract, els, onRefresh, draftOwner }) {
    let destroyed = false;
    const buttons = new Set();

    const runtimeButton = () => els.composer.querySelector("[data-workspace-runtime-settings-open]");
    const showRuntimeView = view => {
      if (destroyed || runtimeTargetPending) return;
      const button = runtimeButton();
      if (!button) return;
      button.disabled = view.loading || view.busy || sessionRestartActive(view.restart) || (!view.canEdit && !view.canRestart);
      // A reader who may not change the settings gets no catalog; the Backend's
      // declared fields still name them.
      const catalog = view.catalog || { runtime_capabilities: view.detail?.backend_capabilities?.runtime_capabilities };
      const text = residentRuntimeStatusText(view.settings, catalog);
      const label = button.querySelector(".composerRuntimeLabel");
      if (label && label.textContent !== text) label.textContent = text;
      const title = window.PortalI18n.text`切换模型与运行设置：${text}`;
      if (button.title !== title) button.title = title;
    };

    // The binding goes as soon as the contract names another Resident
    // (followContractResident), so what it reports is always about this Chat's
    // Resident.
    let residentRuntime = null, runtimeResidentId = "", runtimeTargetPending = false;
    const releaseResidentRuntime = () => {
      residentRuntime?.destroy(); residentRuntime = null; runtimeResidentId = "";
    };
    const residentRuntimeController = () => {
      if (destroyed || runtimeTargetPending) return null;
      const residentId = contractResidentId();
      if (!residentId) return null;
      if (!residentRuntime) {
        runtimeResidentId = residentId;
        residentRuntime = window.PortalResidentRuntimeController.bind(residentId, {
          // Initial presentation shares the Chat's authorized projection.
          // The controller rechecks the route and permissions for edits.
          readProjection: window.PortalResidentProjection?.load,
          onState: showRuntimeView,
          onChanged: () => { if (!destroyed && !runtimeTargetPending) void onRefresh?.(); },
        });
      }
      return residentRuntime;
    };
    const openResidentRestart = async (initialAccountSelection) => {
      const runtime = residentRuntimeController();
      if (!runtime) return;
      try {
        await runtime.openRestart(runtimeButton, initialAccountSelection);
      } catch (error) {
        if (!destroyed && runtime === residentRuntime) window.PortalUI.toast(error.message, "error");
      }
    };
    const sessionRestartAvailable = () => {
      const action = contract()?.actions?.session_restart;
      return !destroyed && !runtimeTargetPending && !!contractResidentId() && !!(action?.instruction || action?.url);
    };

    // Quota state is a read projection from Society. Only a locally accepted
    // send arms the automatic manual-picker prompt; opening history never does.
    const quotaNotice = document.createElement("div");
    quotaNotice.className = "portalChatQuotaNotice"; quotaNotice.hidden = true;
    quotaNotice.setAttribute("role", "status");
    els.composer.before(quotaNotice);
    const quotaRows = new Map();
    let quotaSubmissionId = "", quotaScope = "", promptedSubmission = "";
    const clearQuotaRows = () => {
      for (const row of quotaRows.values()) { row.binding?.destroy(); row.element.remove(); }
      quotaRows.clear(); quotaNotice.hidden = true;
    };
    const manualQuota = value => value?.state === "manual_required"
      || (value?.state === "disabled" && value.reason === "auto_switch_disabled");
    const chooseQuotaTarget = async row => {
      if (!row.allowed || runtimeTargetPending || quotaRows.get(row.id) !== row) return;
      if (!row.family) { await openResidentRestart("fixed"); return; }
      const scope = quotaScope;
      // Keep this binding separate from the facade's own settings/header.
      row.binding ||= window.PortalResidentRuntimeController.bind(row.id, {
        onChanged: () => { if (quotaScope === scope && quotaRows.get(row.id) === row) onRefresh?.(); },
      });
      try { await row.binding.openRestart(() => row.button, "fixed"); }
      catch (error) { if (quotaScope === scope && quotaRows.get(row.id) === row) window.PortalUI.toast(error.message); }
    };
    const autoRecoverAccount = async row => {
      if (!row.autoAllowed || row.busy || runtimeTargetPending || quotaRows.get(row.id) !== row) return;
      row.busy = true;
      syncQuotaSwitch();
      try {
        row.requestId ||= `portal-session-restart:${globalThis.PortalUIPrimitives.randomUUID()}`;
        await window.PortalResidentService.restartSession({
          resident_id: row.id, auto_recover_account: true, idempotency_key: row.requestId,
        });
        row.requestId = "";
        if (quotaRows.get(row.id) === row) await onRefresh?.();
      } catch (error) {
        if (!error.restartPending) row.requestId = "";
        if (quotaRows.get(row.id) === row) window.PortalUI.toast(error.message, "error");
      } finally {
        row.busy = false;
        if (quotaRows.get(row.id) === row) syncQuotaSwitch();
      }
    };
    const syncQuotaSwitch = () => {
      if (destroyed || runtimeTargetPending) return;
      const id = contractResidentId();
      if (quotaScope !== id) {
        clearQuotaRows(); quotaScope = id; quotaSubmissionId = ""; promptedSubmission = "";
      }
      const currentContract = contract();
      const value = currentContract?.composer?.quota_switch;
      const family = Array.isArray(value?.targets);
      // A facade's completed receipt means relayed, not that its worker finished.
      const terminal = currentContract?.request_progress?.input_states?.some(item =>
        item.message_id === quotaSubmissionId && (item.state === "cancelled" || (!family && item.state === "completed")));
      if (terminal) quotaSubmissionId = "";
      const values = family ? value.targets : [{...value, target_resident_id: id}];
      const visible = values.filter(item => item.target_resident_id && (!family || item.target_resident_id !== id)
        && (manualQuota(item) || ["account_blocked", "switching", "retry_pending"].includes(item.state)));
      const kept = new Set();
      for (const item of visible) {
        const key = item.target_resident_id;
        kept.add(key);
        let row = quotaRows.get(key);
        if (!row) {
          const element = document.createElement("div"); element.className = "portalChatQuotaRow";
          element.dataset.quotaTarget = key;
          const text = document.createElement("span"), button = document.createElement("button");
          button.type = "button"; button.className = "portalButton is-compact";
          button.textContent = window.PortalI18n.t("手动选择 AI 后端");
          const autoButton = document.createElement("button");
          autoButton.type = "button"; autoButton.className = "portalButton is-compact";
          autoButton.textContent = window.PortalI18n.t("自动迁移");
          row = {id: key, element, text, button, autoButton};
          autoButton.onclick = () => void autoRecoverAccount(row);
          button.onclick = () => void chooseQuotaTarget(row);
          element.append(text, button); quotaNotice.append(element); quotaRows.set(key, row);
        }
        row.family = family;
        row.allowed = (manualQuota(item) || item.state === "account_blocked")
          && (family ? item.can_manage === true : sessionRestartAvailable());
        row.autoAllowed = row.allowed && Boolean(item.account_id);
        if (!row.allowed && row.binding) { row.binding.destroy(); row.binding = null; }
        const label = family ? `${item.target_role_label || item.target_role || ""} · ${item.target_title || key}：` : "";
        row.text.textContent = label + window.PortalI18n.t(item.message || (item.state === "switching"
          ? "正在切换 AI 后端" : "当前账号额度不足，请手动选择 AI 后端。"));
        row.button.hidden = !row.allowed; row.button.disabled = !row.allowed || row.busy;
        if (row.autoAllowed && !row.autoButton.parentNode) row.button.before(row.autoButton);
        else if (!row.autoAllowed) row.autoButton.remove();
        row.autoButton.disabled = !row.autoAllowed || row.busy;
      }
      for (const [key, row] of quotaRows) if (!kept.has(key)) {
        row.binding?.destroy(); row.element.remove(); quotaRows.delete(key);
      }
      quotaNotice.hidden = !visible.length;
      // Only a unique, explicitly linked blocker may open automatically.
      const linked = visible.filter(item => !family || item.request_message_ids?.includes(quotaSubmissionId));
      if (quotaSubmissionId && promptedSubmission !== quotaSubmissionId && linked.some(manualQuota)) {
        if (!family || (visible.length === 1 && linked.length === 1)) {
          const item = linked[0], row = quotaRows.get(item.target_resident_id);
          if (row.allowed && !row.autoAllowed) {
            promptedSubmission = quotaSubmissionId;
            if (family || item.state === "disabled") void chooseQuotaTarget(row);
            else window.PortalUI.toast(row.text.textContent, "warning");
          }
        }
      }
    };
    const quotaSubmitted = messageId => {
      if (quotaScope !== contractResidentId()) syncQuotaSwitch();
      quotaSubmissionId = messageId;
      syncQuotaSwitch();
    };

    const restartService = window.PortalResidentService;
    const restartProgress = createSessionRestartProgress({
      compact: true,
      headerIcon: true,
      owner: draftOwner,
      onOpen: () => openResidentRestart(),
      onDismiss: () => els.refresh?.focus(),
    });
    els.status?.closest(".chatTitleLine")?.append(restartProgress.element);
    let restartUnobserve = null;
    let restartResidentId = "";
    // The header follows the restarts of the contract's Resident while the Chat offers them.
    const syncSessionRestartObservation = () => {
      const residentId = sessionRestartAvailable() ? contractResidentId() : "";
      if (residentId === restartResidentId || !restartService) return;
      restartUnobserve?.();
      restartUnobserve = null;
      restartResidentId = residentId;
      restartProgress.update({});
      if (residentId) restartUnobserve = restartService.observeSessionRestart(residentId, view => {
        if (!destroyed && !runtimeTargetPending && restartResidentId === residentId) restartProgress.update(view);
      });
    };

    const handleRefreshClick = event => {
      event.preventDefault();
      if (sessionRestartAvailable()) void openResidentRestart();
      else if (!destroyed) onRefresh?.();
    };
    els.refresh?.addEventListener("click", handleRefreshClick);

    // Every composer draw brings a new runtime button. Its label needs the
    // Resident's catalog, so the Resident's controller paints it at once and
    // keeps it current.
    const openSettings = () => {
      if (destroyed || runtimeTargetPending || !runtimeResidentId || runtimeResidentId !== contractResidentId()) return;
      return window.PortalNav.openResidentMenu({residentId: runtimeResidentId, tab: "display"});
    };
    const bindRuntimeButton = () => {
      if (destroyed) return;
      const button = runtimeButton();
      for (const previous of buttons) {
        if (previous !== button) { previous.removeEventListener("click", openSettings); buttons.delete(previous); }
      }
      if (!button || buttons.has(button)) return;
      buttons.add(button);
      button.addEventListener("click", openSettings);
      const runtime = residentRuntimeController();
      if (!runtime) {
        button.disabled = true;
        return;
      }
      showRuntimeView(runtime.state());
      runtime.load().catch(() => {});
    };
    // A contract names the Resident: the controls stop waiting and leave a previous one.
    const followContractResident = () => {
      if (destroyed) return;
      runtimeTargetPending = false;
      if (runtimeResidentId && runtimeResidentId !== contractResidentId()) releaseResidentRuntime();
      syncSessionRestartObservation();
      syncQuotaSwitch();
    };
    const releaseRuntimeTarget = () => {
      clearQuotaRows(); quotaSubmissionId = ""; promptedSubmission = "";
      releaseResidentRuntime();
      runtimeTargetPending = true;
      syncSessionRestartObservation();
      const button = runtimeButton();
      if (button) button.disabled = true;
    };
    const destroyRuntimeControls = () => {
      if (destroyed) return;
      destroyed = true;
      runtimeTargetPending = true;
      for (const button of buttons) button.removeEventListener("click", openSettings);
      buttons.clear();
      clearQuotaRows();
      releaseResidentRuntime();
      restartUnobserve?.();
      restartProgress.destroy();
      quotaNotice.remove();
      els.refresh?.removeEventListener("click", handleRefreshClick);
    };

    return { quotaSubmitted, sessionRestartAvailable, bindRuntimeButton, followContractResident, releaseRuntimeTarget, destroyRuntimeControls };
  }

  return Object.freeze({ createRuntimeControls });
})();
