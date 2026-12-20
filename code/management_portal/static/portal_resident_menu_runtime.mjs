export default (() => {
  "use strict";



  // Resident runtime settings and separately owned reporting policy.
  const orderKey = settings => JSON.stringify([settings.quota_account_order, settings.quota_model_order]);

  const DEPENDENCIES = Object.freeze([
    "$id", "changed", "esc", "menuState", "nodeMenuNotice",
  ]);

  function createRuntime(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalResidentMenuRuntime is missing: ${missing.join(", ")}`);
    const {
      $id, changed, esc, menuState, nodeMenuNotice,
    } = dependencies;

    function renderNodeMenuSession(context, {detail, error}) {
      if (menuState.nodeMenuContext !== context) return;
      if (!error) {
        const backend = String(detail?.resident?.backend || "").trim();
        if (backend && backend !== context.node.backend) {
          context.node = {...context.node, backend};
        }
        context.sessionId = String(detail?.provider_session?.id || "").trim();
        $id("nodeMenuSessionId").textContent = context.sessionId || window.PortalI18n.t("尚未创建");
        $id("nodeMenuCopySession").disabled = !context.sessionId;
      } else {
        context.sessionId = "";
        $id("nodeMenuSessionId").textContent = window.PortalI18n.text`读取失败：${error.message}`;
        $id("nodeMenuCopySession").disabled = true;
      }
    }

    async function loadNodeMenuSession({force = false} = {}) {
      const context = menuState.nodeMenuContext;
      if (!context) return;
      try {
        const detail = await window.PortalResidentProjection.load(context.residentId, {force});
        renderNodeMenuSession(context, {detail});
      } catch (error) {
        renderNodeMenuSession(context, {error});
      }
    }

    async function loadNodeMenuRuntime() {
      const context = menuState.nodeMenuContext;
      if (!context) return;
      if (!context.family && !context.unobserveSession) {
        // Share the panel's fresh projection with the Session subscription.
        // Invalidating here would detach an in-flight read of the same Resident.
        context.unobserveSession = window.PortalResidentProjection.subscribe(context.residentId,
          update => renderNodeMenuSession(context, update));
      }
      // The menu shows the same runtime panel as the dialog, in place: the
      // account and the parameters on one page, then the quota switch.
      const root = $id("nodeMenuRuntime");
      const mountPanel = async () => {
        if (menuState.nodeMenuContext !== context || !context.runtimePanelHost) return;
        try {
          context.runtimeExtrasKey = null;
          await context.runtimeController.mount(context.runtimePanelHost);
          const account = context.runtimePanelHost.querySelector('[data-runtime-section="account"]');
          if (account) account.append(context.runtimeExtras);
        }
        catch (error) {
          if (menuState.nodeMenuContext === context) context.runtimePanelHost.textContent = window.PortalI18n.text`运行设置读取失败：${error.message}`;
        }
      };
      if (!context.runtimeController) {
        context.runtimePanelHost = document.createElement("div");
        context.runtimePanelHost.className = "residentMenuRuntimePanel";
        context.runtimeExtras = document.createElement("div");
        context.runtimeExtras.className = "residentMenuRuntimeExtras";
        // The containing model editor also auto-submits checkbox changes.
        context.runtimeExtras.addEventListener("change", event => event.stopPropagation());
        root.replaceChildren(context.runtimePanelHost, context.runtimeExtras);
        context.runtimeController = window.PortalResidentRuntimeController.bind(context.residentId, {
          readOnlySettings: true,
          readFreshProjection: id => window.PortalResidentProjection.load(id, {force: true}),
          onState: view => {
            if (menuState.nodeMenuContext !== context) return;
            context.runtimeBusy = view.loading;
            context.runtimeSaving = view.busy;
            context.saving = view.busy || context.reportingSaving;
            const extras = context.runtimeExtras;
            extras.inert = view.busy;
            if (view.loading || view.busy) return;
            const disabled = !view.canEdit || ["accepted", "submitting", "confirming", "cancelling"].includes(view.restart?.status);
            const showMessages = !context.family && view.runtimeSettingsResidentId === context.residentId;
            const showQuota = typeof view.quotaSwitch?.auto_switch_on_quota === "boolean" && !!view.runtimeSettingsResidentId;
            const detail = view.runtimeDetail;
            const scope = JSON.stringify([view.runtimeSettingsResidentId, detail?.execution_account?.account_id,
              detail?.provider_session?.account_id, view.settings?.model]);
            if (context.quotaScope !== scope) {
              context.quotaScope = scope;
              context.quotaDraft = {};
              context.quotaStatus = "";
            }
            const settings = {...view.settings, ...context.quotaDraft};
            const key = JSON.stringify(showMessages || showQuota ? [
              showMessages, settings.auto_merge, settings.auto_inject, showQuota,
              view.runtimeSettingsResidentId, disabled, detail?.execution_account?.account_id,
              detail?.execution_account?.backend_route_id, detail?.execution_account?.provider,
              detail?.provider_session?.provider, detail?.provider_session?.account_id, detail?.resident?.backend,
              settings.model, settings.switch_on_quota_close, settings.auto_switch_on_quota, settings.emergency_switch_on_quota,
              settings.quota_alert_percent, settings.quota_candidate_percent,
            ] : null);
            if (key === context.runtimeExtrasKey && context.quotaOrderKey === orderKey(settings)) return;
            context.runtimeExtrasKey = key;
            context.quotaOrderKey = orderKey(settings);
            extras.replaceChildren();
            if (showMessages || showQuota) {
              renderRuntimeExtras(extras, context, {...view, settings}, disabled, {showMessages, showQuota});
            }
          },
          onChanged: () => {
            if (menuState.nodeMenuContext !== context) return;
            void loadNodeMenuSession({force: true});
            void changed({type: "settings", residentId: context.residentId, lineageId: context.lineageId})
              .catch(error => { if (menuState.nodeMenuContext === context) nodeMenuNotice(error.message); });
          },
          // A saved change or a finished switch closes the panel; show it again
          // with the values now in effect.
          onClose: () => { void mountPanel(); },
        });
      }
      if (context.runtimePanelHost.parentElement !== root) root.replaceChildren(context.runtimePanelHost, context.runtimeExtras);
      await mountPanel();
    }

    function renderRuntimeExtras(root, context, view, disabled, {showMessages, showQuota}) {
      const settings = view.settings || {};
      const t = value => window.PortalI18n.t(value);
      const status = document.createElement("p");
      status.className = "residentMenuSaveStatus";
      status.setAttribute("role", "status");
      const paintStatus = () => {
        const state = context.extrasSaveState;
        status.replaceChildren(state?.message || "");
        status.hidden = !state;
        if (state?.retry) {
          const retry = document.createElement("button");
          retry.type = "button";
          retry.className = "portalButton is-compact";
          retry.textContent = t("重试");
          retry.onclick = state.retry;
          status.append(retry);
        }
      };
      context.paintExtrasStatus = paintStatus;
      const save = async changes => {
        context.extrasSaveState = {message: t("保存中")};
        paintStatus();
        try {
          await context.runtimeController.saveSettings(changes);
          context.extrasSaveState = {message: t("已保存")};
        } catch (error) {
          context.extrasSaveState = {message: error.message, retry: () => save(changes)};
        }
        context.paintExtrasStatus?.();
      };
      root.append(status);
      paintStatus();
      function heading(label) {
        const title = document.createElement("h3");
        title.textContent = t(label);
        root.append(title);
      }
      function switchRow(key, label, help, marker, immediate = false) {
        const row = document.createElement("div");
        row.className = immediate ? "menuRow" : "familyAutoMigrateSetting";
        const title = document.createElement(immediate ? "strong" : "span");
        title.textContent = t(label);
        const button = document.createElement("button");
        button.type = "button";
        button.className = "portalButton residentMenuToggle";
        button.dataset[marker] = "1";
        button.setAttribute("role", "switch");
        button.setAttribute("aria-label", title.textContent);
        button.setAttribute("aria-checked", String(settings[key] === true));
        button.disabled = disabled;
        button.onclick = () => {
          if (immediate) return save({[key]: settings[key] !== true});
          stage(key, settings[key] !== true);
          void context.runtimeController.load();
        };
        if (immediate) {
          const copy = document.createElement("div");
          copy.className = "menuRowCopy";
          const description = document.createElement("small");
          description.textContent = t(help);
          button.setAttribute("aria-description", description.textContent);
          copy.append(title, description);
          row.append(copy, button);
        } else {
          row.append(title, button);
          button.title = t(help);
        }
        root.append(row);
      }
      if (showMessages) {
        heading("消息处理");
        switchRow("auto_merge", "自动合并", "新消息排队时，自动合并所有可一起处理的等待消息，包括不同用户和 HATG 的消息。", "menuAutoMerge", true);
        switchRow("auto_inject", "自动 Inject", "工作进行中，尝试将普通新消息送入当前轮。无法注入时仍会排队。", "menuAutoInject", true);
      }
      if (!showQuota) return;
      heading("额度切换");
      const actions = document.createElement("div");
      actions.className = "residentQuotaActions";
      const feedback = document.createElement("span");
      feedback.setAttribute("role", "status");
      const submit = document.createElement("button");
      submit.type = "button";
      submit.className = "portalButton is-compact";
      submit.textContent = t("保存");
      actions.append(feedback, submit);
      root.append(actions);
      const draft = context.quotaDraft;
      function paintDraft() {
        const dirty = Object.keys(draft).length > 0;
        submit.disabled = disabled || !dirty || !!root.querySelector("input:invalid");
        feedback.textContent = context.quotaStatus || (dirty ? t("未保存") : "");
      }
      function stage(key, value) {
        settings[key] = draft[key] = value;
        context.quotaOrderKey = orderKey(settings);
        context.quotaStatus = "";
        paintDraft();
      }
      submit.onclick = async () => {
        if (submit.disabled || context.saving) return;
        submit.disabled = true;
        context.quotaStatus = feedback.textContent = t("保存中");
        try {
          await context.runtimeController.saveSettings({...draft});
          if (context.quotaDraft !== draft) return;
          for (const key of Object.keys(draft)) delete draft[key];
          context.quotaStatus = t("已保存");
          paintDraft();
          await context.runtimeController.load();
        } catch (error) {
          if (context.quotaDraft !== draft) return;
          context.quotaStatus = error.message;
          paintDraft();
        }
      };
      paintDraft();
      switchRow("auto_switch_on_quota", "自动账号切换", "自动账号切换", "menuQuotaSwitch");
      if (!settings.auto_switch_on_quota) return;
      switchRow("switch_on_quota_close", "因额度不足暂停接单时自动换号",
        "额度暂停时，仅有正在运行的任务也准备换号。已有排队或额度失败的请求由自动账号切换总开关控制。", "menuQuotaCloseSwitch");
      function percent(key, description, fallback) {
        const row = document.createElement("label");
        row.className = "residentQuotaPercent";
        const input = document.createElement("input");
        Object.assign(input, {type: "number", min: "0", max: "100", step: "1", required: true,
          value: settings[key] ?? fallback, disabled});
        input.oninput = () => {
          if (input.validity.valid) stage(key, input.valueAsNumber);
          else paintDraft();
        };
        input.onchange = () => {
          if (input.reportValidity() && key === "quota_candidate_percent") refreshLists?.();
        };
        row.append(t(description), input, "%");
        root.append(row);
      }
      percent("quota_alert_percent", "提醒 Steward 评估换号的剩余额度下限", 3);
      percent("quota_candidate_percent", "候选账号剩余额度必须高于", 15);
      const peers = document.createElement("section");
      root.append(peers);
      switchRow("emergency_switch_on_quota", "允许切换为不同模型",
        "同类同模型无合格账号时使用备用顺序", "menuEmergencySwitch");
      const backups = document.createElement("section");
      if (settings.emergency_switch_on_quota) root.append(backups);

      let refreshLists;
      function orderedList(host, title, field, entries) {
        const list = document.createElement("ol");
        list.className = "residentQuotaOrder";
        list.setAttribute("aria-label", title);
        const label = document.createElement("h4");
        label.textContent = title;
        host.append(label);
        if (!entries.length) {
          host.append(t("暂无可选项"));
          return;
        }
        const saved = (settings[field] || []).filter(value => typeof value === "string" || value.model);
        const key = value => typeof value === "string" ? value : JSON.stringify([value.kind, value.model]);
        const byKey = new Map(entries.map(entry => [key(entry.value), entry]));
        const order = [...new Set([...saved.map(key), ...byKey.keys()])].filter(id => byKey.has(id));
        function persist() {
          // Keep preferences for other account types and temporarily absent routes.
          const visible = order.map(id => byKey.get(id).value);
          let index = 0;
          const merged = saved.map(value => byKey.has(key(value)) ? visible[index++] : value);
          stage(field, [...merged, ...visible.slice(index)]);
        }
        function move(from, to, focus) {
          if (disabled || from === to || to < 0 || to >= order.length) return;
          const item = list.children[from];
          const anchor = list.children[to + (from < to ? 1 : 0)] || null;
          order.splice(to, 0, ...order.splice(from, 1));
          list.insertBefore(item, anchor);
          // The moved row and the old/new endpoints can change arrow availability.
          for (const index of new Set([0, 1, order.length - 2, order.length - 1, to])) {
            const [up, down] = list.children[index].querySelectorAll("button");
            up.disabled = index === 0;
            down.disabled = index === order.length - 1;
          }
          if (focus) (focus.disabled ? item.querySelector("button:enabled") : focus)?.focus({preventScroll: true});
          persist();
        }
        if (field === "quota_model_order") {
          label.className = "residentQuotaBulk";
          for (const [caption, enabled] of [["全选", true], ["全不选", false]]) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "portalButton is-compact";
            button.textContent = t(caption);
            button.disabled = disabled;
            button.onclick = () => {
              for (const [index, id] of order.entries()) {
                const entry = byKey.get(id);
                entry.value = {...entry.value, enabled};
                list.children[index].querySelector("input").checked = enabled;
              }
              persist();
            };
            label.append(button);
          }
        }
        let dragging = null;
        for (const [index, id] of order.entries()) {
          const item = document.createElement("li");
          const {label: name, value} = byKey.get(id);
          if (typeof value === "object") {
            const check = document.createElement("input");
            check.type = "checkbox";
            check.setAttribute("aria-label", name);
            check.checked = value.enabled !== false;
            check.disabled = disabled;
            check.onchange = () => {
              byKey.get(id).value = {...value, enabled: check.checked};
              persist();
            };
            item.append(check);
          }
          const caption = document.createElement("span");
          caption.className = "residentQuotaName";
          caption.textContent = name;
          item.append(caption);
          item.draggable = !disabled && order.length > 1;
          item.ondragstart = event => {
            dragging = id;
            event.dataTransfer.effectAllowed = "move";
            event.dataTransfer.setData("text/plain", name);
          };
          item.ondragend = () => { dragging = null; };
          item.ondragover = event => { if (dragging !== null) event.preventDefault(); };
          item.ondrop = event => {
            if (dragging === null) return;
            event.preventDefault();
            move(order.indexOf(dragging), order.indexOf(id));
            dragging = null;
          };
          for (const [offset, glyph, direction] of [[-1, "↑", "上移"], [1, "↓", "下移"]]) {
            const button = document.createElement("button");
            button.type = "button";
            button.className = "residentQuotaMove";
            button.textContent = glyph;
            button.setAttribute("aria-label", t(direction) + " " + name);
            button.disabled = disabled || index + offset < 0 || index + offset >= order.length;
            button.onclick = () => {
              const from = order.indexOf(id);
              move(from, from + offset, button);
            };
            item.append(button);
          }
          list.append(item);
        }
        host.append(list);
      }
      const detail = view.runtimeDetail;
      const bound = detail?.execution_account || {};
      const provider = detail?.provider_session?.provider || bound.provider || detail?.resident?.backend;
      const route = bound.backend_route_id || detail?.provider_session?.account_id;
      const compare = (a, b) => a < b ? -1 : a > b ? 1 : 0;
      if (view.loading || view.busy) return;
      context.quotaDirectoryRequest ||= window.PortalResidentService.runtimeAccounts()
        .finally(() => { context.quotaDirectoryRequest = null; });
      context.quotaDirectoryRequest.then(({accounts, quota_model_defaults: defaults = []}) => {
        if (!root.contains(peers)) return;
        const current = bound.account_id ? accounts.find(a => a.account_id === bound.account_id)
          : route && accounts.find(a => a.provider === provider && a.backend_route_id === route);
        if (!current?.migration_type) {
          peers.textContent = t("无法确定当前绑定账号");
          return;
        }
        const kind = current.migration_type.id;
        const model = settings.model || current.selection_catalog?.default_model;
        const candidates = () => accounts.filter(a => a.account_id !== current.account_id && a.migration_type?.id
          && a.enabled !== false && !["logged_out", "login_expired"].includes(a.login_state))
          .filter(account => {
            const quota = account.quota_reserve;
            if (!quota?.fresh || quota.status !== "available" || quota.complete === false || quota.used_up
                || (quota.close_threshold?.metric ?? "percent") !== "percent") return false;
            const valid = value => Number.isFinite(value) && value >= 0 && value <= 100;
            const values = (quota.windows || []).map(window => window.remaining_percent);
            if (!values.every(valid)) return false;
            if (valid(quota.remaining)) values.push(quota.remaining);
            return values.length > 0 && Math.min(...values) > (settings.quota_candidate_percent ?? 15);
          });
        refreshLists = () => {
          peers.replaceChildren();
          backups.replaceChildren();
          const rows = candidates();
          const accountEntries = rows.filter(a => a.migration_type.id === kind)
            .sort((a, b) => compare(a.account_id, b.account_id)).map(a => ({
              value: a.account_id, label: a.registration?.label || a.label || a.account_id,
            }));
          orderedList(peers, t("同类账号优先级（保持当前模型）"), "quota_account_order", accountEntries);
          if (!settings.emergency_switch_on_quota) return;
          const kinds = new Map();
          for (const account of rows) {
            const type = account.migration_type;
            if (!kinds.has(type.id)) kinds.set(type.id, {label: type.label, models: new Set()});
            if (account.selection_catalog?.fresh !== true) continue;
            for (const choice of account.selection_catalog.models || []) {
              if (type.id !== kind || choice !== model) kinds.get(type.id).models.add(choice);
            }
          }
          const selected = new Map((settings.quota_model_order || []).map(row =>
            [JSON.stringify([row.kind, row.model]), row]));
          const sameProvider = row => row.kind.split(":")[0] === current.provider;
          const entries = defaults.filter(row => kinds.get(row.kind)?.models.has(row.model))
            .sort((a, b) => Number(sameProvider(b)) - Number(sameProvider(a)))
            .map(row => ({
              label: kinds.get(row.kind).label + " · " + row.model,
              value: selected.get(JSON.stringify([row.kind, row.model])) || {...row,
                enabled: row.enabled && (row.kind === kind || row.kind.endsWith(":subscription_login"))},
            }));
          orderedList(backups, t("备用顺序"), "quota_model_order", entries);
        };
        refreshLists();
      }).catch(error => { if (root.contains(peers)) peers.textContent = error.message; });
    }

    function mountNodeMenuPrompt(context) {
      const host = $id("nodeMenuPrompt");
      host.innerHTML = window.PortalI18n.html`<h3>业务指令</h3>
        <form class="residentMenuPromptForm">
          <label><span>系统提示词</span><textarea rows="5" maxlength="200000" readonly></textarea></label>
          <label data-resident-prompt-preset hidden><span>预设消息（JSON 数组）</span><textarea rows="4" spellcheck="false" readonly></textarea></label>
          <button class="portalButton is-primary" type="submit" disabled>保存</button>
          <p class="residentMenuSaveStatus" role="status"></p>
        </form>`;
      const form = host.querySelector("form");
      const [text, presets] = form.querySelectorAll("textarea");
      const button = form.querySelector("button");
      const status = form.querySelector("[role=status]");
      const t = value => window.PortalI18n.t(value);
      const service = window.PortalResidentService;
      let result, original = {}, serverId, writable = false, disposed = false, saving = false;
      let priorAttempt = null;
      const active = () => !disposed && menuState.nodeMenuContext === context;
      const presetValue = () => JSON.stringify(original.messages || [], null, 2);
      const dirty = () => writable && (text.value !== (original.system_prompt || "") ||
        (!presets.closest("label").hidden && presets.value !== presetValue()));
      function statusWithRetry(error, retry) {
        const control = document.createElement("button");
        control.type = "button";
        control.className = "portalButton is-compact";
        control.textContent = t("重试");
        control.onclick = retry;
        status.replaceChildren(error.message || String(error), control);
      }
      async function load() {
        status.textContent = t("正在读取业务指令…");
        try {
          const loaded = await service.runtimeSettings(context.residentId);
          if (!active()) return;
          serverId = loaded.runtime_settings_resident_id;
          if (!serverId || loaded.runtime_settings_access !== "available") throw new Error(t("运行设置不可读"));
          const projection = await service.projection({residentId: serverId});
          if (!active()) return;
          result = loaded;
          original = loaded.settings?.prompt_context || {};
          writable = projection.allows?.UpdateResidentSettings === true;
          text.value = original.system_prompt || "";
          presets.value = presetValue();
          presets.closest("label").hidden = !Array.isArray(original.messages)
            && projection.resident?.backend !== "provider_api";
          text.readOnly = presets.readOnly = !writable;
          button.disabled = !writable;
          status.textContent = "";
        } catch (error) {
          if (active()) statusWithRetry(error, load);
        }
      }
      async function save(event) {
        event?.preventDefault();
        if (!active() || saving || !dirty()) return;
        saving = true;
        text.readOnly = presets.readOnly = button.disabled = true;
        status.textContent = t("保存中");
        try {
          const promptContext = {...original, system_prompt: text.value};
          if (!presets.closest("label").hidden) {
            const messages = JSON.parse(presets.value || "[]");
            if (!Array.isArray(messages)) throw new Error(t("预设消息必须是 JSON 数组。"));
            promptContext.messages = messages;
          }
          if (context.residentId !== serverId) {
            const fresh = await service.runtimeSettings(context.residentId);
            if (fresh.runtime_settings_resident_id !== serverId) throw new Error(t("运行设置的所属 Resident 已变更，请重新打开设置。"));
          }
          const args = {resident_id: serverId, changes: {prompt_context: promptContext},
            expected_revision: result.runtime_settings_revision};
          const fingerprint = JSON.stringify(args);
          if (priorAttempt?.fingerprint !== fingerprint) priorAttempt = {fingerprint, key: window.PortalUIPrimitives.randomUUID()};
          const saved = await window.PortalInstructionClient.execute("UpdateResidentSettings", args,
            {idempotencyKey: priorAttempt.key});
          window.PortalResidentRuntimeController?.invalidate?.(serverId);
          if (!active()) return;
          result = saved;
          original = saved.settings?.prompt_context || promptContext;
          text.value = original.system_prompt || "";
          presets.value = presetValue();
          status.textContent = t("已保存");
          priorAttempt = null;
        } catch (error) {
          if (active()) {
            if (error.code === "instruction.conflict" || error.status === 409) {
              status.textContent = t("运行设置已发生变化，请离开后重新打开并核对。");
            } else statusWithRetry(error, save);
          }
        } finally {
          saving = false;
          if (active()) text.readOnly = presets.readOnly = button.disabled = !writable;
        }
      }
      form.addEventListener("submit", save);
      void load();
      return {isBusy: () => saving, hasUnsavedChanges: dirty, destroy() { disposed = true; }};
    }

    async function loadNodeMenuReporting(context) {
      const root = $id("nodeMenuReporting");
      if (!root || menuState.nodeMenuContext !== context || context.reportingLoading || context.reportingSaving) return;
      // Keep an edited form intact when the Settings tab is revisited.
      if (context.reportingForm && context.reportingForm === root.querySelector("form")) return;
      root.dataset.residentId = context.residentId;
      root.textContent = window.PortalI18n.t("正在读取汇报设置…");
      context.reportingLoading = true;
      try {
        const [result, detail] = await Promise.all([
          window.PortalResidentService.runtimeSettings(context.residentId),
          window.PortalResidentService.projection({residentId: context.residentId}),
        ]);
        if (menuState.nodeMenuContext !== context) return;
        const reporting = result.reporting;
        if (!reporting || !result.reporting_revision) throw new Error(window.PortalI18n.t("汇报设置暂不可用，请重试。"));
        const canEdit = detail.allows?.UpdateResidentReporting === true;
        context.reportingRevision = result.reporting_revision;
        context.reportingCommitted = false;
        const choice = (name, value, label, accessibleLabel = label) => `<label class="residentReportingChoice">
          <input type="radio" name="${name}" value="${value}" ${accessibleLabel !== label ? `aria-label="${esc(window.PortalI18n.t(accessibleLabel))}"` : ""} ${canEdit ? "" : "disabled"}>
          <strong>${esc(window.PortalI18n.t(label))}</strong>
        </label>`;
        root.innerHTML = window.PortalI18n.html`<form class="residentMenuReportingForm">
          <header class="residentReportingHeader"><h3>汇报设置</h3><span class="residentReportingAutosave">选择后自动保存</span></header>
          <fieldset class="residentReportingInitiative" aria-describedby="resident-reporting-initiative-note">
            <legend>汇报主动性</legend>
            <div class="residentReportingRow">
              <span class="residentReportingLabel" aria-hidden="true">汇报主动性</span>
              <div class="residentReportingLevels">
                ${choice("initiative", "off", "不开启")}${choice("initiative", "low", "低")}${choice("initiative", "medium", "中")}${choice("initiative", "high", "高")}
              </div>
              <button class="residentReportingHelp" type="button" aria-label="汇报主动性说明" aria-controls="resident-reporting-initiative-note" aria-expanded="false">?</button>
            </div>
            <p class="residentReportingNote" id="resident-reporting-initiative-note" hidden>不开启时，该 Resident 不生成汇报，无论收到什么消息。开启后按所选主动性与任务需要决定是否生成；质量档位决定成果要求。</p>
          </fieldset>
          <fieldset class="residentReportingQuality">
            <legend>汇报质量</legend>
            <div class="residentReportingRow">
              <span class="residentReportingLabel" aria-hidden="true">汇报质量</span>
              <div class="residentReportingFormats">
                ${choice("quality", "low", "低")}${choice("quality", "medium", "中")}${choice("quality", "high", "高")}
              </div>
              <button class="residentReportingHelp" type="button" aria-label="汇报质量说明" aria-controls="resident-reporting-quality-note" aria-expanded="false">?</button>
            </div>
            <div class="residentReportingNote" id="resident-reporting-quality-note" hidden>
              <p><strong>低</strong> · <span>直接输出 Markdown</span></p>
              <p><strong>中</strong> · <span>使用网页交互模板</span></p>
              <p><strong>高</strong> · <span>独立 Resident 审查与修改直至达标</span></p>
            </div>
          </fieldset>
          <div data-reporting-conflict hidden></div>
          <p class="residentReportingStatus" role="status" data-reporting-status></p>
          <button class="portalButton is-compact" type="button" data-reporting-retry hidden>重试保存</button>
        </form>`;
        const form = root.querySelector("form");
        const retrySave = form.querySelector("[data-reporting-retry]");
        retrySave.addEventListener("click", () => form.requestSubmit());
        form.addEventListener("change", event => {
          if (event.target.matches('input[type="radio"]')) form.requestSubmit();
        });
        form.querySelectorAll(".residentReportingHelp").forEach(button => {
          button.addEventListener("click", () => {
            const note = form.querySelector(`#${button.getAttribute("aria-controls")}`);
            note.hidden = !note.hidden;
            button.setAttribute("aria-expanded", String(!note.hidden));
          });
        });
        context.reportingForm = form;
        form.elements.initiative.value = reporting.initiative;
        form.elements.quality.value = reporting.quality;
        const conflictRoot = form.querySelector("[data-reporting-conflict]");
        const refreshConflict = async () => {
          const current = () => menuState.nodeMenuContext === context && context.reportingForm === form;
          if (!current()) return;
          conflictRoot.hidden = false;
          conflictRoot.replaceChildren();
          const note = document.createElement("p");
          note.textContent = window.PortalI18n.t("编辑已保留，正在读取最新汇报设置…");
          conflictRoot.append(note);
          try {
            const latest = await window.PortalResidentService.runtimeSettings(context.residentId);
            if (!current()) return;
            if (!latest.reporting || !latest.reporting_revision) throw new Error(window.PortalI18n.t("汇报设置暂不可用，请重试。"));
            const names = {off: "不开启", low: "低", medium: "中", high: "高"};
            note.textContent = window.PortalI18n.text`当前已保存：主动性 ${window.PortalI18n.t(names[latest.reporting.initiative])}；质量 ${window.PortalI18n.t(names[latest.reporting.quality])}。请核对后选择。`;
            const choose = (label, apply) => {
              const button = document.createElement("button");
              button.type = "button"; button.className = "residentQuotaMove";
              button.textContent = window.PortalI18n.t(label);
              button.onclick = () => {
                if (!current() || context.reportingSaving) return;
                context.reportingRevision = latest.reporting_revision;
                context.reportingConflict = false;
                conflictRoot.replaceChildren(); conflictRoot.hidden = true;
                apply();
              };
              conflictRoot.append(button);
            };
            choose("加载最新设置，替换当前编辑", () => {
              form.elements.initiative.value = latest.reporting.initiative;
              form.elements.quality.value = latest.reporting.quality;
              form.querySelector("[data-reporting-status]").textContent = window.PortalI18n.t("已加载当前保存的设置。");
            });
            choose("保留当前编辑，按最新版本重试保存", () => form.requestSubmit());
          } catch (error) {
            if (!current()) return;
            note.textContent = error.message;
            const retry = document.createElement("button"); retry.type = "button"; retry.className = "portalButton is-compact";
            retry.textContent = window.PortalI18n.t("重新读取最新设置"); retry.onclick = refreshConflict;
            conflictRoot.append(retry);
          }
        };
        if (!canEdit) form.querySelector("[data-reporting-status]").textContent = window.PortalI18n.t("无权限");
        form.addEventListener("submit", async event => {
          event.preventDefault();
          if (!canEdit || context.reportingSaving || context.reportingConflict || menuState.nodeMenuContext !== context) return;
          const selected = {initiative: form.elements.initiative.value, quality: form.elements.quality.value};
          const status = form.querySelector("[data-reporting-status]");
          retrySave.hidden = true;
          status.textContent = window.PortalI18n.t("正在保存…");
          context.reportingSaving = true;
          context.saving = true;
          form.querySelectorAll("input, button").forEach(control => { control.disabled = true; });
          try {
            if (!context.reportingCommitted) {
              const signature = JSON.stringify(selected);
              if (context.reportingPending && signature !== context.reportingPending.signature) {
                throw new Error(window.PortalI18n.t("上次保存结果待确认，请先重试原设置。"));
              }
              context.reportingPending ||= {signature, key: window.PortalUIPrimitives.randomUUID()};
              await window.PortalResidentService.updateReporting(context.residentId,
                selected, context.reportingPending.key, context.reportingRevision);
              context.reportingCommitted = true;
              context.reportingPending = null;
            }
            const saved = await window.PortalResidentService.runtimeSettings(context.residentId);
            if (menuState.nodeMenuContext !== context) return;
            context.reportingRevision = saved.reporting_revision;
            form.elements.initiative.value = saved.reporting.initiative;
            form.elements.quality.value = saved.reporting.quality;
            context.reportingCommitted = false;
            window.PortalResidentProjection?.invalidate?.(context.residentId);
            status.textContent = window.PortalI18n.t("汇报设置已保存。");
          } catch (error) {
            const conflict = Number(error.status) === 409 || ["instruction.version_conflict", "instruction.conflict"].includes(error.code);
            if (conflict || (Number(error.status) >= 400 && Number(error.status) < 500 && Number(error.status) !== 408)) context.reportingPending = null;
            if (menuState.nodeMenuContext === context) status.textContent = context.reportingCommitted
              ? window.PortalI18n.t("设置已提交，暂时无法确认结果，请重试读取。")
              : context.reportingPending ? window.PortalI18n.t("保存结果待确认，请重试原设置。") : window.PortalI18n.text`汇报设置未保存：${error.message}`;
            if (!context.reportingCommitted && conflict) {
              context.reportingConflict = true;
              await refreshConflict();
            }
            retrySave.hidden = Boolean(context.reportingConflict);
            retrySave.textContent = window.PortalI18n.t(context.reportingCommitted ? "重试读取" : "重试保存");
          } finally {
            context.reportingSaving = false;
            context.saving = Boolean(context.runtimeSaving);
            if (menuState.nodeMenuContext === context) {
              form.querySelectorAll("input, button").forEach(control => {
                control.disabled = Boolean(context.reportingCommitted || context.reportingPending) && control.tagName === "INPUT";
              });
            }
          }
        });
      } catch (error) {
        if (menuState.nodeMenuContext !== context) return;
        root.replaceChildren();
        const status = document.createElement("p"); status.setAttribute("role", "alert"); status.textContent = error.message;
        const retry = document.createElement("button"); retry.type = "button"; retry.className = "portalButton is-compact";
        retry.textContent = window.PortalI18n.t("重试"); retry.onclick = () => loadNodeMenuReporting(context);
        root.append(status, retry);
      } finally { context.reportingLoading = false; }
    }

    function mountNodeMenuPermissionRequest(host, context) {
      if (!host || !context || context.family) {
        if (host) host.hidden = true;
        return {isBusy: () => false, destroy() {}};
      }
      const t = value => window.PortalI18n.t(value);
      const service = window.PortalResidentService;
      let result = null, writable = false, disposed = false, saving = false;
      let priorAttempt = null;
      const active = () => !disposed && menuState.nodeMenuContext === context;
      host.innerHTML = window.PortalI18n.html`
        <div class="menuRow residentMenuPermissionSwitchRow">
          <div class="menuRowCopy">
            <strong>自动申请发送方权限</strong>
            <small>打开后，该 Resident 在这条消息触发的工作期间可申请发送方持有的任意权限；关闭时走问答卡片。</small>
          </div>
          <button type="button" class="portalButton residentMenuToggle" data-menu-request-permission-switch="1"
            role="switch" aria-label="自动申请发送方权限" aria-checked="true" disabled></button>
        </div>
        <p class="residentMenuSaveStatus" role="status" hidden></p>`;
      const button = host.querySelector("[data-menu-request-permission-switch]");
      const status = host.querySelector("[role=status]");
      function showStatus(text, retry = null) {
        status.replaceChildren(text || "");
        status.hidden = !text;
        if (retry) {
          const control = document.createElement("button");
          control.type = "button";
          control.className = "portalButton is-compact";
          control.textContent = t("重试");
          control.onclick = retry;
          status.append(control);
        }
      }
      function paint() {
        const enabled = result?.settings?.allow_request_permission !== false;
        button.setAttribute("aria-checked", String(enabled));
        button.disabled = saving || !writable || !result;
      }
      async function load() {
        try {
          const [loaded, projection] = await Promise.all([
            service.runtimeSettings(context.residentId),
            service.projection({residentId: context.residentId}),
          ]);
          if (!active()) return;
          if (loaded.runtime_settings_access !== "available" || loaded.runtime_settings_resident_id !== context.residentId) {
            host.hidden = true;
            return;
          }
          result = loaded;
          writable = projection.allows?.UpdateResidentSettings === true;
          host.hidden = false;
          showStatus("");
          paint();
        } catch (error) {
          if (!active()) return;
          host.hidden = false;
          result = null;
          paint();
          showStatus(error.message || String(error), load);
        }
      }
      async function toggle() {
        if (!active() || saving || !writable || !result) return;
        const next = result.settings?.allow_request_permission === false;
        saving = true;
        paint();
        showStatus(t("保存中"));
        try {
          const args = {
            resident_id: context.residentId,
            changes: {allow_request_permission: next},
            expected_revision: result.runtime_settings_revision,
          };
          const fingerprint = JSON.stringify(args);
          if (priorAttempt?.fingerprint !== fingerprint) priorAttempt = {fingerprint, key: window.PortalUIPrimitives.randomUUID()};
          const saved = await window.PortalInstructionClient.execute("UpdateResidentSettings", args,
            {idempotencyKey: priorAttempt.key});
          window.PortalResidentRuntimeController?.invalidate?.(context.residentId);
          if (!active()) return;
          result = saved;
          priorAttempt = null;
          showStatus(t("已保存"));
          void changed({type: "settings", residentId: context.residentId, lineageId: context.lineageId})
            .catch(error => { if (active()) nodeMenuNotice(error.message); });
        } catch (error) {
          if (active()) {
            if (error.code === "instruction.conflict" || error.status === 409) {
              priorAttempt = null;
              showStatus(t("运行设置已发生变化，请离开后重新打开并核对。"), load);
            } else showStatus(error.message || String(error), toggle);
          }
        } finally {
          saving = false;
          if (active()) paint();
        }
      }
      button.onclick = () => { void toggle(); };
      void load();
      return {isBusy: () => saving, destroy() { disposed = true; }};
    }

    return {
      loadNodeMenuRuntime, loadNodeMenuReporting, mountNodeMenuPermissionRequest, mountNodeMenuPrompt,
    };
  }

  return Object.freeze({ createRuntime, dependencies: DEPENDENCIES });
})();
