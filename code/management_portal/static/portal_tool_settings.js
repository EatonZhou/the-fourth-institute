(function () {
  "use strict";
  if (window.PortalToolSettings) return;
  const clone = value => JSON.parse(JSON.stringify(value));
  const t = value => window.PortalI18n.t(value);

  function mount(root, {residentId} = {}) {
    const selected = String(residentId || "").trim();
    if (!selected) throw new Error("Resident is required for tool settings");
    let destroyed = false, generation = 0;
    let data = null, draft = null, baseline = "", saving = false, loading = false, confirming = false;
    const reads = new Set(), discovered = new Map(), discoveries = new Map();
    const selectedTools = new Map(), lookupFailures = new Map();
    let candidates = new Map(), cursor = "", catalogRead, searching = false, searchTimer;
    const dirty = () => !!draft && JSON.stringify(draft) !== baseline;
    const current = epoch => !destroyed && epoch === generation;
    const runtimeTarget = () => data?.resident?.runtime_settings_access === "available"
      ? data.resident.runtime_settings_resident_id : "";
    const editable = () => !!runtimeTarget() && !!data?.resident?.can_edit && !!draft && !loading && !saving;
    const node = (tag, text, className) => {
      const el = document.createElement(tag);
      if (text !== undefined) el.textContent = t(text);
      if (className) el.className = className;
      return el;
    };
    function button(text, action, disabled = false) {
      const el = node("button", text, "portalButton is-compact");
      el.type = "button"; el.disabled = disabled; el.addEventListener("click", action); return el;
    }
    root.classList.add("toolSettings");
    const target = node("strong", selected);
    const status = node("p"); status.setAttribute("role", "status"); status.setAttribute("aria-live", "polite");
    const content = node("div");
    const actions = node("div", undefined, "toolSettingsActions");
    const save = button("保存工具设置", saveDraft, true);
    const reload = button("重新加载", () => load());
    actions.append(save, reload);
    const filter = node("label", "搜索工具", "portalField");
    const query = node("input"); query.type = "search"; filter.append(query);
    const catalogStatus = node("p"); catalogStatus.setAttribute("role", "status");
    const more = button("加载更多", () => search(cursor));
    more.hidden = true;
    root.replaceChildren(target, status, actions, filter, catalogStatus, content, more);
    query.addEventListener("input", () => {
      clearTimeout(searchTimer);
      catalogRead?.abort();
      catalogRead = null;
      cursor = ""; candidates = new Map();
      searching = true;
      catalogStatus.textContent = "";
      render();
      searchTimer = setTimeout(() => void search(), 200);
    });
    function notice(text) { if (!destroyed) status.textContent = t(text); }
    function update() {
      save.disabled = !editable() || !dirty();
      reload.disabled = saving || loading;
      query.disabled = loading;
      more.hidden = !cursor;
      more.disabled = searching;
      target.textContent = selected;
    }
    async function read(callback) {
      const controller = new AbortController(); reads.add(controller);
      try { return await callback(controller.signal); } finally { reads.delete(controller); }
    }
    function cancelReads() {
      clearTimeout(searchTimer);
      catalogRead?.abort();
      catalogRead = null;
      searching = false;
      reads.forEach(controller => controller.abort());
      reads.clear();
      discoveries.clear();
    }
    async function discard() {
      if (!dirty()) return true;
      if (confirming) return false;
      confirming = true;
      try { return await window.PortalUI.confirm({title: t("放弃未保存的工具修改？"), message: t("重新加载将清除尚未保存的工具修改。"), confirmLabel: t("放弃修改"), tone: "danger"}); }
      finally { confirming = false; }
    }
    async function load(initial = false) {
      if (destroyed || saving || (!initial && !await discard()) || destroyed) return;
      cancelReads(); const epoch = ++generation;
      loading = true; data = null; draft = null; baseline = ""; discovered.clear();
      candidates = new Map(); selectedTools.clear(); lookupFailures.clear(); cursor = "";
      catalogStatus.replaceChildren();
      content.replaceChildren(); notice("正在加载工具设置…"); update();
      try {
        const result = await read(signal => window.PortalAPI.get(`/api/tool-settings?resident_id=${encodeURIComponent(selected)}`, {signal}));
        if (!current(epoch)) return;
        data = result;
        if (result.resident) {
          const config = result.resident.capability_config;
          if (config) {
            draft = clone({tools: config.tools, skills: config.skills});
            baseline = JSON.stringify(draft);
          }
          for (const ref of result.missing_tool_refs || []) lookupFailures.set(ref, "工具已不存在");
          void search();
        }
        notice(result.resident ? (result.resident.can_edit ? "选择工具后请保存。配置保存不表示旧 Session 已装配。" : "此 Resident 的工具设置只读。") : "无法读取此 Resident 的工具设置。");
      } catch (error) { if (current(epoch)) notice(error.message); }
      finally { if (current(epoch)) { loading = false; render(); } }
    }
    async function search(pageCursor = "") {
      catalogRead?.abort();
      const request = new AbortController();
      catalogRead = request;
      searching = true;
      catalogStatus.textContent = t("正在加载工具目录…");
      update();
      try {
        const q = query.value.trim();
        const result = await window.PortalInstructionClient.execute("SearchResources", {
          resource_type: "tool", q, limit: 50, ...(pageCursor ? {cursor: pageCursor} : {}),
        }, {signal: request.signal});
        if (catalogRead !== request || destroyed) return;
        if (!pageCursor) candidates = new Map();
        for (const tool of result.items || []) {
          candidates.set(tool.resource_id, tool);
          if (entry(tool.resource_id)) {
            selectedTools.set(tool.resource_id, tool);
            lookupFailures.delete(tool.resource_id);
          }
        }
        cursor = result.next_cursor || "";
        catalogStatus.textContent = candidates.size ? "" : t("没有匹配的工具。");
      } catch (error) {
        if (catalogRead !== request || destroyed) return;
        catalogStatus.replaceChildren(node("span", error.message), button("重试", () => search(pageCursor)));
      } finally {
        if (catalogRead === request && !destroyed) {
          catalogRead = null;
          searching = false;
          render();
          void resolveSavedTools();
        }
      }
    }
    const entry = ref => draft?.tools.find(item => item.ref === ref);
    async function resolveSavedTools() {
      const epoch = generation;
      const missing = (draft?.tools || []).filter(({ref}) => !selectedTools.has(ref) && !lookupFailures.has(ref));
      // Only persisted selections absent from the current page need a metadata lookup.
      for (const {ref} of missing) {
        if (!current(epoch) || selectedTools.has(ref) || lookupFailures.has(ref) || !entry(ref)) continue;
        lookupFailures.set(ref, "");
        try {
          const result = await read(signal => window.PortalInstructionClient.execute("ResolveResource", {address: ref}, {signal}));
          if (!current(epoch) || !entry(ref) || selectedTools.has(ref)) continue;
          const tool = result.resource;
          if (tool) selectedTools.set(ref, {...tool, mount_type: tool.mount_type || tool.mount?.type});
          else lookupFailures.set(ref, "暂时无法读取工具");
        } catch (error) {
          if (current(epoch) && entry(ref) && !selectedTools.has(ref)) {
            lookupFailures.set(ref, error.code === "instruction.not_found" ? "工具已不存在" : "暂时无法读取工具");
          }
        }
        if (current(epoch)) render();
      }
    }
    function change(tool, values) {
      if (!editable()) return;
      let item = entry(tool.resource_id);
      if (!item) {
        item = {ref: tool.resource_id, enabled: true, required: false};
        selectedTools.set(item.ref, tool);
        draft.tools.push(item);
      }
      Object.assign(item, values);
      if (!item.enabled) item.required = false;
      notice("草稿尚未保存。点击保存工具设置后生效。");
      render();
    }
    function checkbox(label, checked, disabled, action) {
      const wrapper = node("label"); const input = node("input"); input.type = "checkbox"; input.checked = checked; input.disabled = disabled;
      input.addEventListener("change", () => action(input.checked)); wrapper.append(input, node("span", label)); return wrapper;
    }
    function applicationState(ref) {
      const state = data?.resident?.application?.items?.find(item => item.path === "capability_config.tools" && item.ref === ref)?.status;
      return {disabled: "已保存：停用", pending_session: "等待新 Session", next_turn: "下一轮应用",
        unsupported: "当前 Backend 不支持", unknown: "实际装配待确认",
        pending_compaction_or_session: "等待压缩或新 Session"}[state];
    }
    function renderTool(tool) {
      const ref = tool.resource_id, item = entry(ref), locked = !editable();
      const row = node("section", undefined, "toolSettingsCard");
      row.dataset.toolRef = ref;
      row.append(node("strong", tool.title || ref), node("code", ref));
      if (tool.summary) row.append(node("p", tool.summary));
      const issue = lookupFailures.get(ref);
      if (issue) row.append(node("p", issue));
      const controls = node("div", undefined, "toolSettingsActions");
      row.append(controls);
      if (!item) {
        controls.append(button("选择", () => change(tool, {}), locked));
        return row;
      }
      controls.append(checkbox("启用", item.enabled !== false, locked || !!issue, value => change(tool, {enabled: value})),
        checkbox("标记为必需", !!item.required, locked || !!issue || item.enabled === false, value => change(tool, {required: value})),
        button("移除", () => {
          if (!editable()) return;
          draft.tools = draft.tools.filter(value => value.ref !== ref);
          render();
        }, locked));
      const application = applicationState(ref);
      if (application) row.append(node("small", application));
      const lookup = discovered.get(ref);
      if (tool.mount_type === "mcp") {
        controls.append(button(lookup?.error ? "重试发现" : "发现工具", () => discover(ref),
          locked || discoveries.has(ref)));
      }
      if (lookup?.error) row.append(node("p", lookup.error));
      const capabilities = new Map((lookup?.tools || []).map(value => [value.name, value]));
      for (const name of new Set([...(item.capabilities || []), ...capabilities.keys()])) {
        const option = node("div", undefined, "toolSettingsTool");
        option.append(checkbox(name, !!item.capabilities?.includes(name), locked, checked => {
          const names = new Set(entry(ref)?.capabilities || []);
          if (checked) names.add(name); else names.delete(name);
          change(tool, {capabilities: [...names]});
        }));
        if (capabilities.get(name)?.description) option.append(node("p", capabilities.get(name).description));
        row.append(option);
      }
      return row;
    }
    function render() {
      if (destroyed) return;
      content.replaceChildren();
      if (runtimeTarget() && runtimeTarget() !== selected) {
        content.append(node("p", window.PortalI18n.text`工具设置属于 ${runtimeTarget()}`, "paneNote"));
      }
      const always = data?.resident?.always_provided_tools || [];
      const fixed = new Set(always.map(tool => tool.ref));
      content.append(node("h3", "始终提供"));
      for (const {name, ref} of always) content.append(node("p", name || ref));
      content.append(node("h3", "可选工具"));
      for (const {ref} of draft?.tools || []) {
        if (!fixed.has(ref)) content.append(renderTool(selectedTools.get(ref) || {resource_id: ref}));
      }
      for (const [ref, tool] of candidates) {
        if (!entry(ref) && !fixed.has(ref)) content.append(renderTool(tool));
      }
      update();
    }
    async function discover(ref) {
      if (!editable() || !entry(ref) || discoveries.has(ref)) return;
      const epoch = generation;
      const controller = new AbortController();
      discoveries.set(ref, controller); reads.add(controller);
      render();
      const latest = () => current(epoch) && discoveries.get(ref) === controller;
      try {
        const result = await window.PortalAPI.post("/api/tool-settings/discover", {resident_id: runtimeTarget(), ref}, {signal: controller.signal});
        if (latest() && result.ref === ref) discovered.set(ref, result);
      } catch (error) {
        if (latest()) discovered.set(ref, {...discovered.get(ref), error: error.message});
      } finally {
        reads.delete(controller);
        if (latest()) {
          discoveries.delete(ref);
          render();
        }
      }
    }
    async function saveDraft() {
      if (!editable() || !dirty()) return;
      const epoch = generation, id = runtimeTarget(), sourceId = selected, snapshot = clone(draft);
      saving = true; render(); notice("正在保存…");
      try {
        // Writes complete even if the panel is destroyed. Never cancel a submitted CAS.
        const result = await window.PortalAPI.request("/api/tool-settings", {method: "PUT", body: {resident_id: id, expected_revision: data.resident.settings_revision, capability_config: snapshot}});
        window.PortalResidentProjection?.invalidate?.(id);
        window.PortalResidentRuntimeController?.invalidate?.(id);
        if (sourceId !== id) window.PortalResidentProjection?.invalidate?.(sourceId);
        if (!current(epoch)) return;
        const config = result.settings?.capability_config || snapshot;
        draft = clone({tools: config.tools, skills: config.skills}); baseline = JSON.stringify(draft);
        data.resident.settings_revision = result.settings_revision; data.resident.application = result.application;
        notice("配置已保存；旧 Session 的实际装配状态待确认。新设置按后端应用时机生效。");
      } catch (error) {
        if (current(epoch)) notice(error.status === 409 ? "设置已被其他操作修改，草稿已保留。请重新加载最新设置后重新选择；重新加载前会确认放弃当前草稿。" : error.message);
      } finally { saving = false; if (current(epoch)) render(); }
    }
    void load(true);
    return {isBusy: () => saving, hasUnsavedChanges: dirty,
      destroy() { destroyed = true; generation++; cancelReads(); root.replaceChildren(); },
    };
  }
  window.PortalToolSettings = Object.freeze({mount});
})();
