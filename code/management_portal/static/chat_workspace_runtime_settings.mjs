import "./portal_ui_primitives.js";
import "./portal_resident_runtime_controller.js";
export default (() => {
  // The Resident runtime panel (account and parameters on one page), shown in
  // a dialog or in place, and the shared parameter editor also used by
  // workspaces that expose settings without Session operations.
  const escapeHtml = value => window.PortalUIPrimitives.escapeHtml(value);

  function speedLabel(id, tiers) {
    if (!id) return "Standard (default)";
    if (id === "priority") return "Fast";
    if (id === "ultrafast") return "Ultra-fast";
    return tiers.find(item => item?.id === id)?.name || id;
  }

  function residentRuntimeSettingRows(settings = {}, catalog = {}) {
    const data = settings && typeof settings === "object" ? settings : {};
    const model = String(data.model || catalog.default_model || window.PortalI18n.t("Provider default")).trim();
    const fields = catalog.runtime_capabilities?.settings || [];
    const rows = fields.includes("model") ? [["Model", model]] : [];
    const effort = data.reasoning_effort
      || (catalog.default_efforts_by_model?.[model] ?? catalog.default_reasoning_effort);
    if (fields.includes("reasoning_effort") && effort) rows.push(["Effort", effort]);
    const modelTiers = catalog.service_tiers_by_model?.[model] || [];
    if (fields.includes("service_tier") && modelTiers.length) rows.push(["Speed", speedLabel(data.service_tier, modelTiers)]);
    if (catalog.runtime_capabilities?.permission_presets?.length) {
      const capabilities = catalog.runtime_capabilities || {};
      const preset = String(data.permission_preset || "").trim();
      const label = preset ? (capabilities.permission_labels?.[preset] || preset) : capabilities.default_permission_label;
      if (label) rows.push(["运行权限预设", label]);
    }
    if (fields.includes("collaboration_mode")) rows.push(["Mode", data.collaboration_mode === "plan" ? "Plan" : window.PortalI18n.t("Default")]);
    if (catalog.api_settings) {
      rows.push(["API 账号", catalog.account_id || catalog.backend_route_id || "—"]);
      rows.push(["上下文", data.prompt_context?.history?.enabled ? window.PortalI18n.t("携带会话历史") : window.PortalI18n.t("单轮独立")]);
      if (catalog.api_settings.view === "jev") rows.push(["Jev 判定", `${Object.keys(data.backend_options?.parameters?.questions || {}).length} ${window.PortalI18n.t("个问题")}`]);
      rows.push(["高级", `${data.backend_options?.timeout_seconds ?? 360}s · ${data.backend_options?.max_retries ?? 0} ${window.PortalI18n.t("次重试")}`]);
    }
    return rows;
  }

  function residentRuntimeStatusText(settings = {}, catalog = {}) {
    return residentRuntimeSettingRows(settings, catalog)
      .filter(([label]) => label !== "Mode" || settings.collaboration_mode === "plan")
      .map(([, value]) => value).join(" · ");
  }

  function notifyRuntimeSettingsSaved(result) {
    const liveUpdate = result?.active_turn_settings_update;
    const changedFields = Array.isArray(result?.next_turn_fields) ? result.next_turn_fields : [];
    if (liveUpdate?.status === "delivered") {
      window.PortalUI?.toast?.("Runtime 设置已保存；Speed 已原生应用到当前 turn 的后续步骤，全部设置从下一条 turn 生效。", "success");
    } else if (liveUpdate?.status === "pending") {
      window.PortalUI?.toast?.("Runtime 设置已保存；Speed 正在应用到当前 turn，全部设置从下一条 turn 生效。", "success");
    } else if (liveUpdate?.status === "failed") {
      window.PortalUI?.toast?.(`Runtime 设置已保存并从下一条 turn 生效；当前 turn 的 Speed 更新失败：${liveUpdate.error || "unknown error"}`, "warning");
    } else if (changedFields.length) {
      window.PortalUI?.toast?.("Runtime 设置已保存，从下一轮生效。", "success");
    }
  }

  async function showResidentBackendNotices(container, residentId, { accountId } = {}) {
    const request = {};
    container.backendNoticeRequest = request;
    container.replaceChildren();
    container.hidden = true;
    if (!residentId) return;
    const current = () => container.isConnected && container.backendNoticeRequest === request;
    const service = window.PortalResidentService;
    try {
      const [boundAccountId, result] = await Promise.all([
        accountId || window.PortalResidentProjection.load(residentId).then(detail => detail.execution_account?.account_id),
        service.runtimeAccounts(),
      ]);
      if (!current()) return;
      const account = result.accounts?.find(row => row.account_id === boundAccountId);
      if (account?.enabled === false) {
        const note = document.createElement("p");
        note.className = "paneNote";
        note.textContent = window.PortalI18n.t("账号已停用");
        container.append(note);
        container.hidden = false;
      }
    } catch (_) {
      if (!current()) return;
      container.textContent = window.PortalI18n.t("账号与角色状态读取失败，请重新打开设置。");
      container.hidden = false;
    }
  }

  const { sessionRestartActive } = window.PortalResidentRuntimeController;

  const pendingSessionHandoff = restart => restart?.status === "completed"
    && restart.configuration_only === true && restart.context_result === "pending_first_input";

  function sessionConfigurationSavedText(restart) {
    if (pendingSessionHandoff(restart)) return window.PortalI18n.t("账号配置已保存，交接材料已冻结；上下文将在首条真实输入时交接，该输入仍需满足目标账号的额度要求。");
    if (restart?.context_result === "preserved") return window.PortalI18n.t("账号配置已保存，上下文已完整保留。");
    if (restart?.context_result === "fresh") return window.PortalI18n.t("账号配置已保存，将在下一条真实输入时创建空白 Session。");
    return window.PortalI18n.t("账号配置已保存，请刷新查看上下文状态。");
  }

  function formatSessionRestartDuration(seconds) {
    const total = Math.max(0, Math.floor(seconds));
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const remainder = total % 60;
    return [hours ? window.PortalI18n.text`${hours} 小时` : "", minutes ? window.PortalI18n.text`${minutes} 分` : "",
      remainder || !total ? window.PortalI18n.text`${remainder} 秒` : ""].filter(Boolean).join(" ");
  }

  function residentRuntimeMetaHtml(settings = {}, options = {}) {
    const label = residentRuntimeStatusText(settings, options.catalog || {});
    if (options.interactive === false) {
      return window.PortalI18n.html`<span class="paneNote composerMeta" title="${escapeHtml(options.title || window.PortalI18n.t("当前会话运行设置"))}">${escapeHtml(label)}</span>`;
    }
    const attribute = String(options.openAttribute || "data-runtime-settings-open").trim();
    const title = options.title || window.PortalI18n.t("切换模型与运行设置");
    return window.PortalI18n.html`<button class="paneNote composerMeta composerRuntimeBtn" type="button" ${escapeHtml(attribute)} aria-haspopup="dialog" title="${escapeHtml(`${title}：${label}`)}"><span class="composerRuntimeLabel">${escapeHtml(label)}</span></button>`;
  }

  function createRuntimeSettingsEditor({menu = false} = {}) {
    const element = document.createElement("fieldset");
    element.className = "portalRuntimeSettingsEditor";
    element.innerHTML = window.PortalI18n.html`        <div class="portalRuntimeSettingsGrid">
        <label class="portalRuntimeSettingsField" hidden><span>API 账号</span><select data-runtime-setting="backend_route_id"></select></label>
        <label class="portalRuntimeSettingsField" hidden><span>账号策略</span><select data-runtime-setting="account_selection" title="自动：同后端、同模型，按可用额度选择账号"><option value="fixed">固定账号</option><option value="auto">按额度自动</option></select></label>
        <label class="portalRuntimeSettingsField"><span>Model</span><select data-runtime-setting="model"></select></label>
        <label class="portalRuntimeSettingsField"><span>Mode</span><select data-runtime-setting="collaboration_mode"><option value="default">Default · 默认执行</option><option value="plan">Plan · 先制定计划</option></select></label>
        <label class="portalRuntimeSettingsField"><span>Effort</span><select data-runtime-setting="reasoning_effort"></select></label>
        <label class="portalRuntimeSettingsField"><span>Speed</span><select data-runtime-setting="service_tier"></select></label>
        <label class="portalRuntimeSettingsField"><span>运行权限预设</span><select data-runtime-setting="permission_preset"></select></label>
      </div>
      <p class="portalRuntimeSettingsHint" data-runtime-settings-hint>设置从下一轮生效。</p>
`;
    if (menu) {
      const grid = element.querySelector(".portalRuntimeSettingsGrid");
      const section = document.createElement("section");
      section.className = "portalRuntimeSection";
      section.innerHTML = window.PortalI18n.html`<header class="residentMenuSectionHeading"><h3>运行权限</h3>
        <button class="portalButton is-quiet is-compact" type="button" data-runtime-permission-help aria-label="运行权限说明">?</button></header>
        <p hidden>运行权限控制后端程序访问文件和执行命令的方式。Portal 访问权限见权限页签。</p>`;
      const help = section.querySelector("[data-runtime-permission-help]");
      help.setAttribute("aria-expanded", "false");
      help.onclick = () => {
        const note = section.querySelector("p");
        note.hidden = !note.hidden;
        help.setAttribute("aria-expanded", String(!note.hidden));
      };
      const labels = {model: "模型", reasoning_effort: "推理强度", collaboration_mode: "协作模式",
        service_tier: "服务等级", permission_preset: "运行权限"};
      for (const [key, label] of Object.entries(labels)) {
        grid.querySelector(`[data-runtime-setting="${key}"]`).previousElementSibling.textContent = window.PortalI18n.t(label);
      }
      const subagents = document.createElement("label");
      subagents.className = "portalRuntimeSettingsField chatSessionSwitch portalRuntimeToolSwitch";
      subagents.innerHTML = window.PortalI18n.html`<span class="chatSessionSwitchText">允许子 Agent</span><input type="checkbox" role="switch" data-runtime-setting="allow_subagents"><span class="chatSessionSwitchTrack" aria-hidden="true"></span>`;
      const sleep = document.createElement("label");
      sleep.className = subagents.className;
      sleep.hidden = true;
      sleep.innerHTML = window.PortalI18n.html`<span class="chatSessionSwitchText"><strong>允许 Codex 休眠</strong><small>开启后，Codex 可调用 clock.sleep，普通消息可能要等到下一轮。</small></span><input type="checkbox" role="switch" data-runtime-setting="sleep_tool"><span class="chatSessionSwitchTrack" aria-hidden="true"></span>`;
      grid.append(subagents, sleep);
      const permission = grid.querySelector('[data-runtime-setting="permission_preset"]');
      permission.setAttribute("aria-label", window.PortalI18n.t("运行权限"));
      permission.previousElementSibling.remove();
      section.append(permission.closest("label"));
      grid.after(section);
    }
    const apiFields = window.PortalModelApiSettings.create({includePrompt: !menu});
    element.querySelector(".portalRuntimeSettingsGrid").after(apiFields.element);
    const accountSelection = element.querySelector('[data-runtime-setting="account_selection"]');
    const model = element.querySelector('[data-runtime-setting="model"]');
    const apiAccount = element.querySelector('[data-runtime-setting="backend_route_id"]');
    let apiRoutes = [], initialApiRoute = "";
    const mode = element.querySelector('[data-runtime-setting="collaboration_mode"]');
    const effort = element.querySelector('[data-runtime-setting="reasoning_effort"]');
    const tier = element.querySelector('[data-runtime-setting="service_tier"]');
    const permissions = element.querySelector('[data-runtime-setting="permission_preset"]');
    const subagents = element.querySelector('[data-runtime-setting="allow_subagents"]');
    const sleep = element.querySelector('[data-runtime-setting="sleep_tool"]');
    const setOptions = (select, values, current, defaultLabel) => {
      const choices = [...new Set(["", ...values, current].filter(value => value !== undefined && value !== null).map(value => String(value)))];
      select.innerHTML = choices.map(value => window.PortalI18n.html`<option value="${escapeHtml(value)}">${escapeHtml(value || defaultLabel)}</option>`).join("");
      select.value = String(current || "");
    };
    let currentSettings = {};
    let initialSettings = {};
    let providerCatalog = null, showAccountSelection = true, modelOnly = false;
    let boundCatalog = null, additionalCatalog = null;
    const syncModelControls = () => {
      accountSelection.closest(".portalRuntimeSettingsField").hidden = !showAccountSelection || providerCatalog?.account_selection?.enabled !== true;
      if (!providerCatalog) return;
      const selectedModel = model.value || providerCatalog.default_model;
      const knownModel = providerCatalog.models.includes(selectedModel);
      model.title = knownModel ? "" : window.PortalI18n.t("Provider 目录未返回此模型的能力信息");
      const efforts = providerCatalog.efforts_by_model?.[selectedModel] || [];
      const currentEffort = currentSettings.reasoning_effort || "";
      const defaultEffort = providerCatalog.default_efforts_by_model?.[selectedModel] || providerCatalog.default_reasoning_effort || "默认";
      setOptions(effort, efforts, currentEffort, `${defaultEffort} (default)`);
      for (const option of effort.options) {
        if (!efforts.includes(option.value || defaultEffort)) option.title = knownModel ? window.PortalI18n.t("Provider 未声明此模型支持该 Effort") : window.PortalI18n.t("Provider 目录未返回此模型的能力信息");
      }
      effort.closest(".portalRuntimeSettingsField").hidden = !providerCatalog.runtime_capabilities?.settings?.includes("reasoning_effort") || (knownModel && !efforts.length && !currentEffort);
      const tiers = providerCatalog.service_tiers_by_model?.[selectedModel] || [];
      const tierIds = tiers.map(item => typeof item === "string" ? item : item.id).filter(Boolean);
      const currentTier = String(currentSettings.service_tier || "").toLowerCase();
      const sameModel = selectedModel === (initialSettings.model || providerCatalog.default_model);
      const selectedTier = sameModel || tierIds.includes(currentTier) ? currentTier : "";
      const tierField = tier.closest(".portalRuntimeSettingsField");
      setOptions(tier, tierIds, selectedTier, "Standard (default)");
      for (const option of tier.options) {
        option.textContent = speedLabel(option.value, tiers);
        if (option.value && !tierIds.includes(option.value)) {
          option.textContent += " (saved; unavailable)";
          option.disabled = true;
        }
      }
      tier.disabled = !tierIds.length;
      tierField.hidden = !providerCatalog.runtime_capabilities?.settings?.includes("service_tier") || !tierIds.length;
      tierField.title = tierIds.length
        ? ""
        : knownModel
          ? window.PortalI18n.t("Provider 未声明此模型支持 Speed")
          : window.PortalI18n.text`当前账号${providerCatalog.account_id ? ` ${providerCatalog.account_id}` : ""}的 Provider 目录未返回 ${selectedModel}，无法确定 Speed 能力`;
    };
    model.addEventListener("change", () => {
      if (additionalCatalog) providerCatalog = additionalCatalog.models.includes(model.value) && !boundCatalog.models.includes(model.value)
        ? additionalCatalog : boundCatalog;
      currentSettings = { ...currentSettings, reasoning_effort: effort.value, service_tier: tier.value };
      syncModelControls();
      apiFields.syncModel(model.value);
    });
    apiAccount.addEventListener("change", () => {
      const route = apiRoutes.find(item => item.backend_route_id === apiAccount.value);
      if (!route) return;
      providerCatalog = route;
      currentSettings = apiAccount.value === initialApiRoute ? {...initialSettings} : {
        ...initialSettings, model: route.default_model,
        backend_options: {parameters: {}, timeout_seconds: Math.min(initialSettings.backend_options?.timeout_seconds ?? 360, window.PortalModelApiSettings.timeoutLimit(route.api_settings)), max_retries: initialSettings.backend_options?.max_retries ?? 0},
      };
      setOptions(model, route.models, currentSettings.model, `${route.default_model || "Provider"} (default)`);
      apiFields.open(currentSettings, route);
      syncModelControls();
    });
    return {
      element, model,
      // Only selecting a model absent from the bound account needs a handoff.
      needsAccount() {
        return providerCatalog === additionalCatalog && Boolean(additionalCatalog);
      },
      offerAdditionalModels(catalog) {
        if (additionalCatalog === catalog) return;
        const previous = model.value;
        additionalCatalog = catalog;
        const choices = [...boundCatalog.models, ...(catalog?.models || [])];
        setOptions(model, choices, initialSettings.model || "", `${boundCatalog.default_model || "Provider"} (default)`);
        if (choices.includes(previous) || !previous) model.value = previous;
        if (providerCatalog !== boundCatalog) {
          providerCatalog = boundCatalog;
          syncModelControls();
        }
      },
      read({complete = false} = {}) {
        // A new provider session needs a concrete model; ordinary edits may inherit its default.
        const selected = { model: String(model.value || (complete ? providerCatalog?.default_model : "") || "").trim() };
        if (providerCatalog?.account_selection?.enabled === true && accountSelection.value !== (initialSettings.account_selection || "fixed")) selected.account_selection = accountSelection.value;
        const modelChanged = selected.model !== String(initialSettings.model || "");
        const effortChanged = effort.value !== String(initialSettings.reasoning_effort || "");
        if (!mode.closest(".portalRuntimeSettingsField").hidden) {
          selected.collaboration_mode = mode.value;
        }
        if (modelChanged && !model.closest(".portalRuntimeSettingsField").hidden && providerCatalog && model.value && !providerCatalog.models.includes(model.value)) {
          throw new Error("当前模型未出现在此账号的 Provider 能力列表中，请选择可用模型。");
        }
        {
          if (!permissions.closest(".portalRuntimeSettingsField").hidden
            && (complete || permissions.value !== String(initialSettings.permission_preset
              || providerCatalog?.runtime_capabilities?.default_permission_preset || ""))) {
            selected.permission_preset = String(permissions.value || "").trim();
          }
          if (providerCatalog && (complete || modelChanged || effortChanged)) {
            const selectedModel = model.value || providerCatalog.default_model;
            if (!providerCatalog.models.includes(selectedModel)) throw new Error("默认模型未出现在此账号的 Provider 能力列表中，请选择可用模型。");
            const selectedEffort = effort.value || providerCatalog.default_efforts_by_model?.[selectedModel] || providerCatalog.default_reasoning_effort;
            const supported = providerCatalog.efforts_by_model?.[selectedModel] || [];
            if (selectedEffort && !effort.closest(".portalRuntimeSettingsField").hidden && !supported.includes(selectedEffort)) {
              throw new Error(`Provider 未声明当前模型支持 ${selectedEffort}，请选择可用的 Effort；原设置未修改。`);
            }
          }
          if (!effort.closest(".portalRuntimeSettingsField").hidden) selected.reasoning_effort = String(effort.value || "").trim();
          if (!tier.disabled && !tier.closest(".portalRuntimeSettingsField").hidden
            && (complete || modelChanged || tier.value !== String(initialSettings.service_tier || ""))) {
            selected.service_tier = tier.value;
          } else if (modelChanged && !modelOnly && providerCatalog?.runtime_capabilities?.settings?.includes("service_tier") && initialSettings.service_tier) {
            selected.service_tier = "";
          }
        }
        if (!modelOnly) Object.assign(selected, apiFields.read());
        if (subagents && !subagents.closest("label").hidden && subagents.checked !== Boolean(initialSettings.allow_subagents)) {
          selected.allow_subagents = subagents.checked;
        }
        if (sleep && !sleep.closest("label").hidden && sleep.checked !== (initialSettings.backend_options?.sleep_tool === true)) {
          selected.backend_options = {...initialSettings.backend_options, sleep_tool: sleep.checked};
        }
        if (initialApiRoute && apiAccount.value !== initialApiRoute) selected.backend_route_id = apiAccount.value;
        return selected;
      },
      open(settings = {}, dialogOptions = {}) {
        modelOnly = dialogOptions.modelOnly === true;
        currentSettings = settings && typeof settings === "object" ? settings : {};
        initialSettings = { ...currentSettings };
        accountSelection.value = currentSettings.account_selection || "fixed";
        providerCatalog = dialogOptions.catalog || null;
        boundCatalog = providerCatalog;
        additionalCatalog = null;
        showAccountSelection = dialogOptions.showAccountSelection !== false;
        apiFields.open(currentSettings, providerCatalog);
        if (modelOnly) apiFields.element.hidden = true;
        if (dialogOptions.modelOnly) providerCatalog = {...providerCatalog, runtime_capabilities: {...providerCatalog?.runtime_capabilities, settings: ["model", "reasoning_effort"]}};
        apiRoutes = providerCatalog?.api_settings ? providerCatalog.api_routes || [providerCatalog] : [];
        initialApiRoute = providerCatalog?.api_settings ? providerCatalog.backend_route_id || providerCatalog.account_id : "";
        apiAccount.closest(".portalRuntimeSettingsField").hidden = dialogOptions.showApiAccount === false || !apiRoutes.length;
        apiAccount.replaceChildren(...apiRoutes.map(route => new Option(route.account_id || route.backend_route_id, route.backend_route_id || route.account_id)));
        apiAccount.value = initialApiRoute;
        model.title = "";
        const models = Array.isArray(dialogOptions.models) && dialogOptions.models.length
          ? dialogOptions.models.map(item => Array.isArray(item) ? item[0] : item)
          : providerCatalog?.models || [];
        setOptions(model, models, currentSettings.model || "", dialogOptions.defaultModelLabel || `${providerCatalog?.default_model || "Provider"} (default)`);
        setOptions(effort, dialogOptions.efforts || [], currentSettings.reasoning_effort || "", "Provider default");
        tier.disabled = false;
        tier.closest(".portalRuntimeSettingsField").title = "";
        // Only the Provider's presets: an unset preset selects the actual default, the one option marked default.
        const permissionCapabilities = providerCatalog?.runtime_capabilities || {};
        const permissionPresets = permissionCapabilities.permission_presets || [];
        const defaultPermission = permissionCapabilities.default_permission_preset || "";
        const currentPermission = String(currentSettings.permission_preset || defaultPermission);
        permissions.replaceChildren(...[...new Set([...permissionPresets, currentPermission].filter(Boolean))].map(value => {
          const label = permissionCapabilities.permission_labels?.[value] || value;
          return new Option(value === defaultPermission ? `${label} (default)` : label, value);
        }));
        permissions.value = currentPermission;
        mode.value = currentSettings.collaboration_mode === "plan" ? "plan" : "default";
        syncModelControls();
        if (subagents) {
          subagents.closest("label").hidden = dialogOptions.switching || !providerCatalog?.runtime_capabilities?.harness_capabilities?.includes("subagents");
          subagents.checked = !!currentSettings.allow_subagents;
        }
        if (sleep) {
          sleep.closest("label").hidden = !!dialogOptions.switching || permissionCapabilities.sleep_tool !== true;
          sleep.checked = currentSettings.backend_options?.sleep_tool === true;
        }
        const fields = providerCatalog?.runtime_capabilities?.settings || [];
        for (const [control, field] of [[mode, "collaboration_mode"], [effort, "reasoning_effort"], [tier, "service_tier"], [permissions, "permission_preset"]]) {
          const modelUnavailable = control === effort && !(providerCatalog?.efforts_by_model?.[model.value || providerCatalog?.default_model] || []).length
            || control === tier && !(providerCatalog?.service_tiers_by_model?.[model.value || providerCatalog?.default_model] || []).length;
          control.closest(".portalRuntimeSettingsField").hidden = (control === permissions ? !permissionPresets.length : !fields.includes(field)) || modelUnavailable;
        }
        element.querySelector("[data-runtime-settings-hint]").textContent = dialogOptions.hint ?? window.PortalI18n.t("设置从下一轮生效。");
      },
    };
  }

  // Page-wide acknowledgement, keyed by reader and Resident. Timers and DOM
  // listeners still belong to each progress instance and are destroyed there.
  const acknowledgedSessionRestarts = new Map();

  function createSessionRestartProgress(options = {}) {
    const compact = !!options.compact;
    const element = document.createElement("div");
    element.className = "portalSessionRestartProgress";
    element.classList.toggle("is-compact", compact);
    element.classList.toggle("is-header-icon", compact && !!options.headerIcon);
    element.hidden = true;
    const heading = document.createElement("div");
    heading.setAttribute("role", "status");
    heading.setAttribute("aria-live", "polite");
    const timing = document.createElement("div");
    timing.className = "paneNote";
    const message = document.createElement("div");
    message.className = "paneNote";
    const diagnostics = document.createElement("details");
    diagnostics.className = "portalSessionRestartDiagnostics";
    const summary = document.createElement("summary");
    summary.textContent = window.PortalI18n.t("技术诊断");
    const technicalError = document.createElement("pre");
    diagnostics.append(summary, technicalError);
    if (compact) element.append(heading);
    else element.append(heading, timing, message, diagnostics);
    const detailsButton = document.createElement("button");
    detailsButton.type = "button";
    detailsButton.className = "portalButton is-compact";
    detailsButton.dataset.sessionRestartProgressOpen = "1";
    detailsButton.addEventListener("click", () => options.onOpen?.());
    const dismissButton = document.createElement("button");
    dismissButton.type = "button";
    dismissButton.className = "portalButton is-compact";
    dismissButton.textContent = window.PortalI18n.t("已知悉");
    dismissButton.setAttribute("aria-label", window.PortalI18n.t("已知悉，关闭本次操作失败提示"));
    dismissButton.dataset.sessionRestartDismiss = "1";
    if (compact) element.append(detailsButton, dismissButton);
    let current = {};
    let timer = null;
    const acknowledgementKey = () => {
      const residentId = current.config?.resident_id;
      const owner = typeof options.owner === "function" ? options.owner() : options.owner;
      return residentId ? ["portal.sessionRestartAcknowledged.v1", owner || "anonymous", residentId]
        .map(part => encodeURIComponent(part)).join(":") : "";
    };
    const labels = {
      submitting: window.PortalI18n.t("正在提交，等待受理回执"), confirming: window.PortalI18n.t("受理结果待确认，请勿重复提交"),
      accepted: window.PortalI18n.t("已受理，正在准备"), queued: window.PortalI18n.t("已受理，等待调度"), waiting_current_execution: window.PortalI18n.t("等待当前工作完成"),
      waiting: window.PortalI18n.t("等待当前工作完成"), preparing: window.PortalI18n.t("正在准备会话"), verifying: window.PortalI18n.t("正在核对上下文与能力"), committing: window.PortalI18n.t("正在提交绑定"),
      waiting_quota_reserve: window.PortalI18n.t("已受理，等待额度"), waiting_capacity: window.PortalI18n.t("已受理，等待执行容量"),
      waiting_dispatch_interval: window.PortalI18n.t("已受理，等待调度间隔"), waiting_session_binding: window.PortalI18n.t("已受理，等待 Session 空闲"),
      creating_session: window.PortalI18n.t("正在创建新 Session"), initializing: window.PortalI18n.t("正在初始化交接"),
      switching: window.PortalI18n.t("正在切换绑定"), cancelling: window.PortalI18n.t("正在取消迁移"),
      completed: window.PortalI18n.t("已完成"), failed: window.PortalI18n.t("失败"), cancelled: window.PortalI18n.t("已取消"),
    };
    const render = () => {
      const restart = current.restart;
      const pendingHandoff = pendingSessionHandoff(restart);
      const failed = restart?.status === "failed";
      const key = compact ? acknowledgementKey() : "";
      const acknowledged = key && (acknowledgedSessionRestarts.get(key) || window.PortalState.storage.readText(key, ""));
      element.dataset.restartStatus = restart?.status || "";
      element.hidden = !restart?.status || (restart.status === "completed" && !pendingHandoff) || restart.status === "cancelled"
        || !!(failed && restart.restart_id && acknowledged === restart.restart_id);
      if (element.hidden) return;
      detailsButton.textContent = failed ? window.PortalI18n.t("查看详情") : window.PortalI18n.t(pendingHandoff ? "查看交接状态" : "查看操作进度");
      dismissButton.hidden = !failed || !key || !restart.restart_id;
      const label = endpoint => endpoint?.account_id || endpoint?.provider || window.PortalI18n.t("当前 Session");
      const phase = restart.status === "accepted" ? restart.phase || "accepted" : restart.status;
      const operation = window.PortalI18n.t(pendingHandoff || restart.operation === "switch_account" ? "账号切换" : restart.operation === "restart" ? "重新开始会话" : "会话操作");
      const endpoints = (pendingHandoff || restart.operation !== "restart") && label(restart.source) !== label(restart.target)
        ? `${label(restart.source)} → ${label(restart.target)}` : label(restart.source);
      heading.textContent = window.PortalI18n.text`${operation}：${endpoints} · ${pendingHandoff ? window.PortalI18n.t("账号配置已保存，等待首条真实输入交接") : labels[phase] || phase || window.PortalI18n.t("进行中")}`;
      if (failed && restart.submitted_at) heading.textContent += ` · ${new Date(restart.submitted_at).toLocaleString()}`;
      const started = Date.parse(restart.submitted_at || "");
      const ended = Date.parse(restart.restarted_at || restart.configured_at || "");
      const end = Number.isFinite(ended) ? ended : sessionRestartActive(restart) ? Date.now() : NaN;
      timing.textContent = Number.isFinite(started) && Number.isFinite(end)
        ? `${failed ? window.PortalI18n.t("耗时") : window.PortalI18n.t("已耗时")} ${formatSessionRestartDuration((end - started) / 1000)}`
        : failed ? window.PortalI18n.t("耗时未记录") : "";
      if (current.lastSyncedAt && sessionRestartActive(restart)) {
        timing.textContent += window.PortalI18n.text` · 最近同步 ${formatSessionRestartDuration((Date.now() - current.lastSyncedAt) / 1000)}前`;
      }
      message.textContent = failed
        ? (restart.previous_session_retained === true
          ? window.PortalI18n.text`操作未完成，仍使用 ${label(restart.source)}，原会话已保留。`
          : window.PortalI18n.t("操作未完成，请在诊断中核对当前绑定和原错误。"))
        : current.error ? window.PortalI18n.t("暂时无法同步迁移状态，请稍后查看；请勿重复提交。") : sessionRestartActive(restart)
        ? (restart.status === "cancelling" ? window.PortalI18n.t("取消请求已受理，原会话将继续保留。") : window.PortalI18n.t("关闭窗口不会取消操作；需要终止时请使用“取消操作”。"))
        : restart.configuration_only ? sessionConfigurationSavedText(restart) : window.PortalI18n.t("迁移已结束。");
      technicalError.textContent = String(restart.error || current.error || "");
      diagnostics.hidden = !technicalError.textContent;
      if (compact && options.headerIcon) {
        detailsButton.textContent = failed || current.error ? "!" : pendingHandoff ? "…" : "↻";
        const description = [heading.textContent, message.textContent, technicalError.textContent].filter(Boolean).join("\n");
        detailsButton.title = description;
        detailsButton.setAttribute("data-portal-tooltip", description);
        detailsButton.setAttribute("aria-label", description);
        dismissButton.textContent = "×";
        dismissButton.title = dismissButton.getAttribute("aria-label");
      }
    };
    dismissButton.addEventListener("click", () => {
      const key = acknowledgementKey();
      if (!key || current.restart?.status !== "failed" || !current.restart.restart_id) return;
      acknowledgedSessionRestarts.set(key, current.restart.restart_id);
      window.PortalState.storage.writeText(key, current.restart.restart_id);
      window.dispatchEvent(new CustomEvent("portal-session-restart-acknowledged"));
      options.onDismiss?.();
    });
    const syncAcknowledgement = event => {
      if (!event.key || event.key === window.PortalState.storage.key(acknowledgementKey())) acknowledgedSessionRestarts.delete(acknowledgementKey());
      render();
    };
    if (compact) {
      window.addEventListener("portal-session-restart-acknowledged", render);
      window.addEventListener("storage", syncAcknowledgement);
    }
    return {
      element,
      update(view) {
        if (current.restart?.restart_id !== view?.restart?.restart_id) diagnostics.open = false;
        current = view || {};
        clearInterval(timer);
        render();
        if (sessionRestartActive(current.restart)) timer = setInterval(render, 1000);
      },
      destroy() {
        clearInterval(timer);
        window.removeEventListener("portal-session-restart-acknowledged", render);
        window.removeEventListener("storage", syncAcknowledgement);
        element.remove();
      },
    };
  }

  function createRuntimePanel(options = {}) {
    const inline = !!options.inline;
    // In place the panel sits inside the host page's own form, so it is not
    // a form itself and its primary button does not submit the host.
    const element = document.createElement(inline ? "div" : "form");
    element.className = "portalRuntimePanel portalRuntimeSettingsForm";
    element.classList.toggle("is-inline", inline);
    element.dataset.sessionRestartForm = "1";
    element.innerHTML = '<div class="portalRuntimeSettingsBody">' +
      '<div data-resident-backend-notices role="status" hidden></div>' +
      '<section class="portalRuntimeSection" data-runtime-section="account">' +
      '<div class="portalRuntimeSettingsGrid portalRuntimeAccountGrid">' +
      '<label class="portalRuntimeSettingsField"><span>AI 后端</span><select data-session-backend></select></label>' +
      '<label class="portalRuntimeSettingsField" data-session-policy-field><span>账号策略</span><select data-session-policy><option value="fixed">固定账号</option><option value="auto">按额度自动</option></select></label>' +
      '<label class="portalRuntimeSettingsField" data-session-account-field><span>账号</span><select data-session-target></select></label></div>' +
      '<p class="portalRuntimeSettingsHint" data-session-policy-hint hidden>在所选后端内，按模型支持情况和可用额度自动选择账号，无需指定账号。</p>' +
      '<label class="portalRuntimeSettingsField"><span>记忆交接</span><select data-memory-method></select></label>' +
      '<p class="portalRuntimeSettingsHint" data-switch-context-status role="status"></p>' +
      '<p class="portalRuntimeSettingsHint" data-switch-context-description role="status"></p></section>' +
      '<section class="portalRuntimeSection" data-runtime-section="initialization" hidden>' +
      '<p class="portalRuntimeSettingsHint">继续当前初始化，保留继承的上下文及已排队的消息。credits 确认只适用于这次初始化及它创建的 Session。</p></section>' +
      '<section class="portalRuntimeSection" data-runtime-section="parameters"><p class="portalRuntimeSettingsHint" data-target-catalog-status role="status" hidden></p><div data-runtime-editor-host></div><div data-target-editor-host hidden></div></section>' +
      '<label class="portalRuntimeSettingsField portalRuntimeCredits" data-session-credits-confirmation hidden><span data-session-credits-description></span>' +
      '<span><input type="checkbox" data-session-credits-consent> 我明确授权本次目标 Session 使用该账号的付费 credits；不授权后续新建、重置或迁移的会话。</span></label>' +
      '<p class="portalRuntimeSettingsHint" data-runtime-save-hint role="status"></p>' +
      '</div>' +
      '<div class="portalDetailFooter portalRuntimePanelFooter"><button class="portalButton is-danger" data-session-restart-cancel type="button" hidden>取消操作</button>' +
      '<button class="portalButton" data-runtime-panel-reset type="button">' + (inline ? "还原" : "取消") + '</button>' +
      '<button class="portalButton is-primary" data-session-restart-submit type="' + (inline ? "button" : "submit") + '">保存</button></div>';
    const find = selector => element.querySelector(selector);
    const target = find("[data-session-target]"), backend = find("[data-session-backend]");
    const policy = find("[data-session-policy]");
    const submit = find("[data-session-restart-submit]"), cancel = find("[data-session-restart-cancel]");
    const reset = find("[data-runtime-panel-reset]"), saveHint = find("[data-runtime-save-hint]");
    const creditsConsent = find("[data-session-credits-consent]");
    const memoryMethod = find("[data-memory-method]");
    const editor = createRuntimeSettingsEditor({menu: inline}), targetEditor = createRuntimeSettingsEditor({menu: inline});
    editor.element.dataset.runtimeEditor = "current"; targetEditor.element.dataset.runtimeEditor = "target";
    find("[data-runtime-editor-host]").replaceWith(editor.element);
    find("[data-target-editor-host]").append(targetEditor.element);
    const menuStatus = document.createElement("p");
    menuStatus.setAttribute("role", "status");
    menuStatus.className = "residentMenuSaveStatus";
    menuStatus.hidden = true;
    if (inline) {
      for (const [kind, label] of [["account", "后端与账号"], ["parameters", "模型与运行参数"]]) {
        const heading = document.createElement("h3");
        heading.textContent = window.PortalI18n.t(label);
        find(`[data-runtime-section="${kind}"]`).prepend(heading);
      }
      find('[data-runtime-section="parameters"]').append(menuStatus);
    }
    const progress = createSessionRestartProgress();
    find("[data-resident-backend-notices]").after(progress.element);
    let current = {}, restart, cancelRestart, unobserve, lastOpen = [];
    let requestKey, submitting = false, tracking = false, restartView = {}, catalogRevision = 0, targetReady = false;
    let finished = false;
    let baseline = "", targetCatalog = null, catalogStatus = "";
    const restartService = window.PortalResidentService;
    const initializing = () => Boolean(current.initialization?.initialization_id)
      && ["pending", "running", "failed"].includes(current.initialization.status);
    const requestId = () => "portal-session-restart:" + globalThis.PortalUIPrimitives.randomUUID();
    const automatic = () => policy.value === "auto" && backend.value !== "provider_api";
    const selected = () => {
      if (automatic()) return [backend.value, crossProvider()
        ? targetCatalog?.account_id || targetCatalog?.backend_route_id || "" : current.source?.account_id];
      try { return JSON.parse(target.value); } catch (_) { return [backend.value, ""]; }
    };
    const canonicalAccount = (provider, account) => {
      const row = current.accounts?.[provider]?.find(item => item.id === account || item.account_id === account);
      return row?.account_id || account;
    };
    const sameAccount = () => {
      const [provider, account] = selected();
      return provider === current.source?.provider && canonicalAccount(provider, account) === canonicalAccount(provider, current.source?.account_id);
    };
    const crossProvider = () => Boolean(backend.value) && backend.value !== current.source?.provider;
    const canSwitch = () => Boolean(restart) && (current.providers || []).length > 0;
    const switching = () => canSwitch() && !initializing() && (crossProvider() || (!automatic() && Boolean(target.value) && !sameAccount()));
    const policyEnabled = () => ((crossProvider() ? targetCatalog : current.runtime_catalog)?.account_selection
      || current.providers?.find(row => row.id === backend.value)?.account_selection)?.enabled === true;
    const readParameters = () => ({...editor.read(), ...(policyEnabled() ? {account_selection: policy.value} : {})});
    const targetContextOptions = () => {
      const [provider, account] = selected();
      const options = current.accounts?.[provider]?.find(row => row.id === account || row.account_id === account)?.context_options || [];
      return options.filter(row => row.id === "preserve");
    };
    // Account switching retains the full canonical Fork context.
    const contextChoice = () => targetContextOptions().find(row => row.id === memoryMethod.value && row.enabled) || targetContextOptions().find(row => row.enabled);
    // With a single preservation method there is nothing to choose,
    // so the field and its texts stay out
    // of the card and its size does not change while the account is picked.
    const contextSelectable = () => targetContextOptions().filter(row => row.enabled).length > 1;
    const readEditor = () => { try { return JSON.stringify(readParameters()); } catch (_) { return "invalid"; } };
    const parametersChanged = () => Boolean(current.onSave) && readEditor() !== baseline;
    const quotaChanged = () => Boolean(current.onSave && Object.keys(current.quotaEditor?.read() || {}).length);
    const renderContext = () => {
      const choice = contextChoice();
      const status = find("[data-switch-context-status]");
      status.textContent = window.PortalI18n.t(!canSwitch() || initializing() || (!automatic() && !selected()[1]) ? ""
        : !switching() || !targetReady ? ""
        : choice ? (contextSelectable() ? choice.description || "" : "")
        : "目标账号交接能力暂不可用，请刷新后重试。");
      status.hidden = !status.textContent;
    };
    const update = () => {
      const choices = targetContextOptions();
      const signature = JSON.stringify(choices);
      if (memoryMethod.dataset.options !== signature) {
        memoryMethod.replaceChildren(...choices.map(row => {const option = new Option(row.label, row.id); option.disabled = !row.enabled; return option;}));
        memoryMethod.value = choices.find(row => row.enabled)?.id || "";
        memoryMethod.dataset.options = signature;
      }
      const locked = submitting || tracking;
      const retry = restartView.restart?.status === "confirming";
      const init = initializing(), switchingAccount = switching();
      find('[data-runtime-section="account"]').hidden = (!canSwitch() && !inline) || init;
      find('[data-runtime-section="initialization"]').hidden = !init;
      editor.element.hidden = switchingAccount || (!current.onSave && !current.read_only_settings);
      find('[data-runtime-section="parameters"]').hidden = !switchingAccount && !current.onSave && !current.read_only_settings;
      find("[data-target-editor-host]").hidden = !switchingAccount || !targetReady;
      const catalogNotice = find("[data-target-catalog-status]");
      catalogNotice.hidden = targetReady || !catalogStatus;
      catalogNotice.textContent = window.PortalI18n.t(catalogStatus);
      find("[data-session-policy-field]").hidden = !policyEnabled();
      find("[data-session-account-field]").hidden = automatic();
      find("[data-session-policy-hint]").hidden = inline || !automatic();
      const showCredits = current.credits_confirmation?.allowed === true && init
        && current.source?.provider === "codex" && Boolean(current.source?.account_id);
      find("[data-session-credits-confirmation]").hidden = !showCredits;
      creditsConsent.disabled = locked || !showCredits;
      find("[data-session-credits-description]").textContent = showCredits
        ? window.PortalI18n.t("本次目标账号：") + canonicalAccount(current.source.provider, current.source.account_id)
        : "";
      target.disabled = locked || automatic() || !canSwitch(); backend.disabled = locked || !canSwitch();
      policy.disabled = locked || !current.onSave;
      // Hidden editors can still participate in native form validation.
      // The account's editor only contributes when its controls are active.
      editor.element.disabled = locked || editor.element.hidden || current.read_only_settings;
      targetEditor.element.disabled = locked || !switchingAccount || !targetReady;
      const choice = contextChoice();
      memoryMethod.closest("label").hidden = !switchingAccount || !choice || !contextSelectable();
      memoryMethod.disabled = locked || !choice || (switchingAccount && !targetReady);
      const contextDescription = find("[data-switch-context-description]");
      contextDescription.textContent = window.PortalI18n.t(switchingAccount && contextSelectable() ? choice?.description || "" : "");
      contextDescription.hidden = !contextDescription.textContent;
      const changed = !switchingAccount && (quotaChanged() || parametersChanged());
      const handoff = !switchingAccount && editor.needsAccount();
      let label = "保存", disabled = locked || !changed || current.quotaEditor?.invalid();
      if (retry) { label = "重试同一请求"; disabled = submitting; }
      else if (init) { label = "继续当前初始化"; disabled = locked || !restart; }
      else if (switchingAccount) {
        label = "切换账号";
        disabled = locked || !choice || !selected()[1] || !targetReady;
      }
      else if (handoff) { label = "切换账号"; disabled = locked || !restart; }
      const choosingFixedAccount = current.runtime_settings?.account_selection === "auto" && policy.value === "fixed";
      if (!retry && !init && choosingFixedAccount && canSwitch() && !selected()[1]) disabled = true;
      submit.disabled = disabled;
      submit.textContent = window.PortalI18n.t(submitting ? "正在提交…" : label);
      saveHint.hidden = inline && !switchingAccount && !handoff && !init && !retry;
      saveHint.textContent = window.PortalI18n.t(tracking || retry || init ? ""
        : handoff ? "等待正在运行的工作完成后切换；切换失败时保留原会话。"
        : switchingAccount ? (choice ? (!automatic()
          ? "等待正在运行的工作完成后保存配置；此步骤不调用模型，不按目标额度阻塞。首条真实输入仍受额度限制。"
          : "等待正在运行的工作完成后切换；切换失败时保留原会话。") : "")
        : changed ? "参数从下一轮生效，不会重新开始会话。" : "");
      reset.disabled = submitting || (inline && !switchingAccount && !changed);
      cancel.hidden = !tracking; cancel.disabled = submitting || restartView.restart?.status === "cancelling";
      renderContext();
    };
    memoryMethod.addEventListener("change", update);
    // Seed only choices offered by the destination. The editor also lists saved
    // values absent from its catalog, which would leak source-only models here.
    const targetSettings = catalog => {
      if (crossProvider()) return {};
      const source = {...current.runtime_settings, ...(parametersChanged() ? editor.read() : {})};
      const model = catalog.models.includes(source.model) ? source.model : "";
      if (catalog.api_settings) return {
        model, prompt_context: source.prompt_context,
        backend_options: {
          timeout_seconds: Math.min(source.backend_options?.timeout_seconds ?? 360, window.PortalModelApiSettings.timeoutLimit(catalog.api_settings)),
          max_retries: source.backend_options?.max_retries ?? 0,
        },
      };
      const effective = model || catalog.default_model;
      const efforts = catalog.efforts_by_model?.[effective] || [];
      const tiers = catalog.service_tiers_by_model?.[effective] || [];
      return {
        model, collaboration_mode: source.collaboration_mode,
        permission_preset: source.permission_preset,
        reasoning_effort: efforts.includes(source.reasoning_effort) ? source.reasoning_effort : "",
        service_tier: tiers.some(row => (row.id || row) === source.service_tier) ? source.service_tier : "",
      };
    };
    const loadTarget = async () => {
      const revision = ++catalogRevision;
      const extendCurrent = automatic() && !crossProvider() && canSwitch() && !initializing()
        && current.runtime_catalog?.account_kind === "subscription_login";
      if (!extendCurrent) editor.offerAdditionalModels(null);
      targetReady = false; targetCatalog = null;
      catalogStatus = switching() ? "正在读取所选后端的模型…" : ""; update();
      if (!switching() && !extendCurrent) return;
      const [provider, account] = selected();
      if (provider === "provider_api" && !account) {
        catalogStatus = "请先选择 API 账号，再配置模型。"; update(); return;
      }
      try {
        const catalog = await restartService.runtimeCatalog({backend: provider,
          ...(automatic() ? {residentId: current.resident_id} : account ? {accountId: canonicalAccount(provider, account)} : {})});
        if (revision !== catalogRevision || !element.isConnected) return;
        if (!catalog?.models?.length) throw new Error(window.PortalI18n.t("没有可用模型"));
        if (extendCurrent) {
          editor.offerAdditionalModels(catalog);
          return;
        }
        targetCatalog = catalog;
        if (!policyEnabled()) policy.value = "fixed";
        targetEditor.open(targetSettings(catalog), {catalog, switching: true, showApiAccount: false, showAccountSelection: false,
          hint: window.PortalI18n.t("请选择目标后端的模型。")});
        targetReady = true; renderContext();
      } catch (error) {
        if (revision === catalogRevision) {
          catalogStatus = window.PortalUI.errorMessage("读取目标模型", error);
          if (!extendCurrent) window.PortalUI.toast(catalogStatus, "error");
        }
      } finally { if (revision === catalogRevision) update(); }
    };
    const detach = () => { catalogRevision++; unobserve?.(); unobserve = null; };
    const done = context => { if (finished) return; finished = true; detach(); options.onDone?.(context); };
    const complete = result => {
      if (finished || !element.isConnected) return;
      if (result?.configuration_only === true) window.PortalUI.toast(sessionConfigurationSavedText(result), "success");
      done({accepted: true});
    };
    const fillAccounts = (provider, backendChanged = false) => {
      const choices = (current.accounts?.[provider] || []).map(row =>
        new Option(row.label || row.account_id || row.id, JSON.stringify([provider, row.id])));
      target.replaceChildren(new Option(window.PortalI18n.t("选择账号"), ""), ...choices);
      const sourceAccount = provider === current.source?.provider
        && current.accounts?.[provider]?.find(row => row.id === current.source.account_id || row.account_id === current.source.account_id);
      const recommended = current.providers?.find(row => row.id === provider)?.recommended_route;
      const route = backendChanged ? recommended : sourceAccount?.id;
      target.value = route ? JSON.stringify([provider, route]) : "";
    };
    element.addEventListener("change", event => {
      if (event.target === backend) {
        fillAccounts(backend.value, true);
        if (backend.value === "provider_api") policy.value = "fixed";
      }
      if (event.target === target || event.target === backend || event.target === policy) {
        creditsConsent.checked = false; requestKey = requestId(); renderContext(); void loadTarget();
        if (inline && event.target === policy && !quotaChanged() && !switching() && !initializing()) void submitPanel();
        return;
      }
      if (event.target === creditsConsent) { requestKey = requestId(); return; }
      update();
      if (inline && event.target.matches("select, input[type=checkbox]") && !quotaChanged() && !switching() && !editor.needsAccount() && !initializing()) {
        void submitPanel();
      }
    });
    reset.addEventListener("click", () => {
      if (reset.disabled) return;
      if (inline) {
        current.quotaEditor?.clear({reset: true});
        panel.open(...lastOpen);
      }
      else done({source: "button"});
    });
    cancel.addEventListener("click", async () => {
      const restartId = restartView.restart?.restart_id || current.restart?.restart_id;
      if (!restartId || !cancelRestart || cancel.disabled) return;
      submitting = true; update();
      try {
        const result = await cancelRestart({restart_id: restartId});
        restartView.restart = result; tracking = sessionRestartActive(result); progress.update(restartView);
      } catch (error) {window.PortalUI.toast(window.PortalUI.errorMessage("取消操作", error), "error");}
      finally {submitting = false; update();}
    });
    const submitPanel = async () => {
      if (submit.disabled) return;
      const retry = restartView.restart?.status === "confirming";
      try {
        if (retry || initializing() || switching() || editor.needsAccount()) {
          if (!restart) return;
          const [provider, account] = initializing() || !switching() ? [current.source?.provider, current.source?.account_id] : selected();
          const useTarget = !retry && switching();
          const runtime = {...(useTarget ? targetEditor.read({complete: true})
            : editor.needsAccount() ? editor.read({complete: true}) : {}),
            ...(policyEnabled() ? {account_selection: policy.value} : {})};
          if (useTarget && !runtime.model) throw new Error("请选择目标 Provider 的模型。");
          // Only edits made in the source editor may be saved against that account.
          const parameters = useTarget && !crossProvider() && parametersChanged() ? readParameters() : null;
          if (useTarget && !crossProvider() && !targetCatalog.api_settings) {
            const source = {...current.runtime_settings, ...parameters};
            if (runtime.model === source.model) {
              if ((runtime.reasoning_effort || "") === (source.reasoning_effort || "")) {
                delete runtime.model;
                delete runtime.reasoning_effort;
              }
              if (runtime.service_tier === (source.service_tier || "")) delete runtime.service_tier;
            }
            if (runtime.collaboration_mode === (source.collaboration_mode || "default")) delete runtime.collaboration_mode;
            if (runtime.permission_preset === (source.permission_preset || targetCatalog.runtime_capabilities?.default_permission_preset)) {
              delete runtime.permission_preset;
            }
          }
          const consent = initializing() && creditsConsent.checked && !creditsConsent.disabled
            ? {account_id: canonicalAccount(provider, account), confirmed: true} : null;
          submitting = true; update();
          if (!retry && initializing()) {
            await restartService.retryResidentInitialization(current.resident_id, {
              expected_initialization_id: current.initialization.initialization_id,
              ...(consent ? {credits_consent: consent} : {}), idempotency_key: requestKey,
            });
            await restartService.refreshSessionRestart?.(current.resident_id);
            done({accepted: true});
            return;
          }
          if (parameters) {
            const saved = await current.onSave(parameters);
            current.runtime_settings = {...current.runtime_settings, ...parameters, ...(saved?.settings || {})};
          }
          const result = retry
            ? await restartService.retrySessionRestart(current.resident_id)
            : await restart({target_provider: provider, ...(!automatic() ? {target_account: account} : {}),
              ...runtime, idempotency_key: requestKey});
          current.restart = result; restartView.restart = result;
          tracking = sessionRestartActive(result); progress.update(restartView);
          if (result?.status === "completed") complete(result);
          return;
        }
        const values = quotaChanged()
          ? {...(parametersChanged() ? readParameters() : {}), ...current.quotaEditor.read()}
          : readParameters();
        submitting = true; update();
        if (inline) { menuStatus.hidden = false; menuStatus.textContent = window.PortalI18n.t("保存中"); }
        const result = await current.onSave(values);
        if (inline) {
          current.runtime_settings = {...current.runtime_settings, ...values, ...result?.settings};
          lastOpen[0] = {...lastOpen[0], runtime_settings: current.runtime_settings};
          current.quotaEditor?.clear();
          editor.open(current.runtime_settings, {catalog: current.runtime_catalog, showApiAccount: false, showAccountSelection: false, hint: ""});
          baseline = readEditor();
          void loadTarget();
          menuStatus.textContent = window.PortalI18n.t("已保存");
        } else done({accepted: true});
      } catch (error) {
        tracking = sessionRestartActive(restartView.restart);
        if (!error.restartPending) {
          if (!initializing()) requestKey = requestId();
          const message = window.PortalUI.errorMessage(switching() ? "切换账号" : "保存运行参数", error);
          if (inline) {
            const retry = document.createElement("button");
            retry.className = "portalButton is-compact";
            retry.type = "button";
            retry.textContent = window.PortalI18n.t("重试");
            retry.onclick = () => void submitPanel();
            menuStatus.hidden = false;
            menuStatus.replaceChildren(message, retry);
          } else window.PortalUI.toast(message, "error");
        }
      } finally {submitting = false; if (element.isConnected) update();}
    };
    if (inline) submit.addEventListener("click", () => void submitPanel());
    else element.addEventListener("submit", event => { event.preventDefault(); void submitPanel(); });
    const panel = {
      element, detach,
      focusTarget: () => (current.initial_view === "parameters" && current.onSave) || !canSwitch() ? editor.model : backend,
      open(config = {}, onRestart = null, onReload = null, onCancel = null) {
        lastOpen = [config, onRestart, onReload, onCancel];
        detach();
        current = {...config};
        if (current.quotaEditor) current.quotaEditor.onChange = () => {
          menuStatus.hidden = true;
          update();
        };
        restart = onRestart; cancelRestart = onCancel; requestKey = requestId();
        finished = false; submitting = false; tracking = sessionRestartActive(config.restart); restartView = {restart: config.restart};
        creditsConsent.checked = false;
        const providers = (current.providers || []).filter(provider => (current.accounts?.[provider.id] || []).length);
        backend.replaceChildren(...providers.map(provider => new Option(provider.label || provider.id, provider.id)));
        backend.value = providers.some(provider => provider.id === current.source?.provider) ? current.source.provider : providers[0]?.id || "";
        fillAccounts(backend.value);
        if (inline && !providers.length && current.source?.provider) {
          backend.replaceChildren(new Option(current.source.provider, current.source.provider));
          if (current.source.account_id) target.replaceChildren(new Option(current.source.account_id, current.source.account_id));
        }
        policy.value = current.initial_account_selection || current.runtime_settings?.account_selection || "fixed";
        if (backend.value === "provider_api") policy.value = "fixed";
        targetCatalog = null; targetReady = false; renderContext();
        editor.open(current.runtime_settings || {}, {catalog: current.runtime_catalog, showApiAccount: false, showAccountSelection: false, hint: ""});
        baseline = readEditor();
        progress.update(restartView);
        void showResidentBackendNotices(find("[data-resident-backend-notices]"), current.resident_id, {accountId: current.source?.account_id});
        update(); void loadTarget();
        if (current.resident_id && restartService && restart) {
          unobserve = restartService.observeSessionRestart(current.resident_id, value => {
            const wasTracking = tracking;
            if (value.config?.initialization && value.config.initialization.initialization_id !== current.initialization?.initialization_id) {
              creditsConsent.checked = false; requestKey = requestId();
            }
            if (value.config?.initialization) current.initialization = value.config.initialization;
            restartView = value; tracking = sessionRestartActive(value.restart);
            const endpoint = tracking ? value.restart?.target : null;
            const row = endpoint && current.accounts?.[endpoint.provider]?.find(item => item.id === endpoint.account_id || item.account_id === endpoint.account_id);
            if (row) {
              const selectedValue = JSON.stringify([endpoint.provider, row.id]);
              if (target.value !== selectedValue) {
                if (backend.value !== endpoint.provider) {backend.value = endpoint.provider; fillAccounts(endpoint.provider);}
                target.value = selectedValue; renderContext();
              }
            }
            progress.update(value); update();
            if (wasTracking && value.restart?.status === "completed") complete(value.restart);
            else if (wasTracking && value.restart?.status === "cancelled") done({accepted: true});
          });
        }
      },
      destroy() { finished = true; detach(); progress.destroy(); element.remove(); },
    };
    return panel;
  }

  function createSessionRestartDialog(options = {}) {
    const id = String(options.id || "portalSessionRestart_" + Math.random().toString(16).slice(2));
    const overlay = document.createElement("div");
    overlay.className = "portalDetailOverlay portalRuntimeSettingsOverlay portalSessionRestartOverlay";
    overlay.hidden = true;
    overlay.dataset.portalDetailOverlay = "1";
    overlay.innerHTML = '<div class="portalDetailSurface portalRuntimeSettingsSurface" data-portal-detail-surface role="dialog" aria-modal="true" aria-labelledby="' + escapeHtml(id) + 'Title">' +
      '<div class="portalDetailHeader" data-portal-detail-header><div class="portalRuntimeSettingsTitle" id="' + escapeHtml(id) + 'Title">运行设置</div>' +
      '<button class="portalDetailClose" data-portal-icon="close" data-session-restart-close type="button" aria-label="关闭"></button></div></div>';
    document.body.append(overlay);
    let dialog = null;
    const panel = createRuntimePanel({onDone: context => dialog?.close(context)});
    panel.element.classList.add("portalDetailForm");
    panel.element.querySelector(".portalRuntimeSettingsBody").dataset.portalDetailBody = "";
    panel.element.querySelector(".portalRuntimePanelFooter").dataset.portalDetailFooter = "";
    overlay.querySelector("[data-portal-detail-surface]").append(panel.element);
    dialog = window.PortalUI.createDialogController({
      modal: overlay, manageHidden: true, escapeClose: true, backdropClose: true,
      initialFocus: () => panel.focusTarget(),
      onClose: context => {panel.detach(); options.onClose?.(context);},
    });
    const close = context => dialog.close(context);
    overlay.querySelector("[data-session-restart-close]").addEventListener("click", () => close({source: "button"}));
    return {
      open(...args) { panel.open(...args); dialog.open({focusTarget: panel.focusTarget()}); },
      close,
      destroy() {panel.destroy(); dialog.destroy(); overlay.remove();},
    };
  }

  return Object.freeze({
    residentRuntimeSettingRows, residentRuntimeStatusText, residentRuntimeMetaHtml,
    notifyRuntimeSettingsSaved, showResidentBackendNotices, createRuntimeSettingsEditor,
    sessionRestartActive, createSessionRestartProgress, createRuntimePanel, createSessionRestartDialog,
  });
})();
