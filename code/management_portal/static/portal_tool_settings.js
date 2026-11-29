(function () {
  "use strict";
  if (window.PortalToolSettings) return;
  const clone = value => JSON.parse(JSON.stringify(value));
  const t = value => window.PortalI18n.t(value);

  function mount(root, {residentId, inline = false, projectId = ""} = {}) {
    const selected = String(residentId || "").trim();
    if (!selected) throw new Error("Resident is required for tool settings");
    let destroyed = false, generation = 0;
    let data = null, draft = null, baseline = "", saving = false, loading = false, confirming = false;
    const reads = new Set(), discovered = new Map(), discoveries = new Map();
    const selectedTools = new Map(), selectedSkills = new Map(), lookupFailures = new Map();
    let candidates = new Map(), skills = new Map(), cursor = "", skillCursor = "", catalogRead, searching = false, searchTimer, failedSave = false;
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
    const filter = node("label", inline ? "搜索工具与 Skill" : "搜索工具", "portalField");
    const query = node("input"); query.type = "search"; filter.append(query);
    const catalogStatus = node("p"); catalogStatus.setAttribute("role", "status");
    const more = button("加载更多", () => search(cursor, skillCursor));
    more.hidden = true;
    root.replaceChildren(...(inline ? [] : [target]), status, actions, filter, catalogStatus, content, more);
    query.addEventListener("input", () => {
      clearTimeout(searchTimer);
      catalogRead?.abort();
      catalogRead = null;
      cursor = skillCursor = ""; candidates = new Map(); skills = new Map();
      searching = true;
      catalogStatus.textContent = "";
      render();
      searchTimer = setTimeout(() => void search(), 200);
    });
    function notice(text) { if (!destroyed) status.textContent = t(text); }
    function update() {
      save.disabled = !editable() || !dirty();
      save.hidden = inline && !failedSave;
      save.textContent = t(inline ? "重试" : "保存工具设置");
      reload.disabled = saving || loading;
      query.disabled = loading;
      more.hidden = !cursor && !skillCursor;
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
      candidates = new Map(); skills = new Map(); selectedTools.clear(); selectedSkills.clear(); lookupFailures.clear();
      cursor = skillCursor = ""; failedSave = false;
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
        notice(result.resident ? (result.resident.can_edit ? (inline ? "" : "选择工具后请保存。配置保存不表示旧 Session 已装配。") : "此 Resident 的工具设置只读。") : "无法读取此 Resident 的工具设置。");
      } catch (error) { if (current(epoch)) notice(error.message); }
      finally { if (current(epoch)) { loading = false; render(); } }
    }
    async function search(pageCursor = "", skillPageCursor = "") {
      catalogRead?.abort();
      const request = new AbortController();
      catalogRead = request;
      searching = true;
      catalogStatus.textContent = t("正在加载工具目录…");
      update();
      try {
        const q = query.value.trim();
        const more = !!(pageCursor || skillPageCursor);
        const find = (resource_type, filters, cursor) => window.PortalInstructionClient.execute("SearchResources", {
          resource_type, q, limit: 50, ...filters, ...(cursor ? {cursor} : {}),
        }, {signal: request.signal});
        const [result, skillResult] = await Promise.all([
          (!more || pageCursor) && find("tool", {}, pageCursor),
          inline && projectId && (!more || skillPageCursor) && find("skill", {project_id: projectId}, skillPageCursor),
        ]);
        if (catalogRead !== request || destroyed) return;
        if (!more) { candidates = new Map(); skills = new Map(); }
        for (const skill of skillResult?.items || []) {
          skills.set(skill.resource_id, skill);
          if (draft?.skills?.some(item => item.ref === skill.resource_id)) {
            selectedSkills.set(skill.resource_id, skill);
            lookupFailures.delete(skill.resource_id);
          }
        }
        skillCursor = skillResult?.next_cursor || "";
        for (const tool of result?.items || []) {
          candidates.set(tool.resource_id, tool);
          if (entry(tool.resource_id)) {
            selectedTools.set(tool.resource_id, tool);
            lookupFailures.delete(tool.resource_id);
          }
        }
        cursor = result?.next_cursor || "";
        catalogStatus.textContent = candidates.size || skills.size ? "" : t(inline ? "没有匹配的工具或 Skill。" : "没有匹配的工具。");
      } catch (error) {
        if (catalogRead !== request || destroyed) return;
        catalogStatus.replaceChildren(node("span", error.message), button("重试", () => search(pageCursor, skillPageCursor)));
      } finally {
        if (catalogRead === request && !destroyed) {
          catalogRead = null;
          searching = false;
          render();
          void resolveSaved(draft?.tools, selectedTools);
          if (inline) void resolveSaved(draft?.skills, selectedSkills);
        }
      }
    }
    const entry = ref => draft?.tools.find(item => item.ref === ref);
    async function resolveSaved(items, selectedResources) {
      const epoch = generation;
      const missing = (items || []).filter(({ref}) => !selectedResources.has(ref) && !lookupFailures.has(ref));
      // Only persisted selections absent from the current page need a metadata lookup.
      for (const {ref} of missing) {
        if (!current(epoch) || selectedResources.has(ref) || lookupFailures.has(ref)) continue;
        lookupFailures.set(ref, "");
        try {
          const result = await read(signal => window.PortalInstructionClient.execute("ResolveResource", {address: ref}, {signal}));
          if (!current(epoch) || selectedResources.has(ref)) continue;
          const tool = result.resource;
          if (tool) selectedResources.set(ref, {...tool, mount_type: tool.mount_type || tool.mount?.type});
          else lookupFailures.set(ref, "暂时无法读取资源");
        } catch (error) {
          if (current(epoch) && !selectedResources.has(ref)) {
            lookupFailures.set(ref, error.code === "instruction.not_found" ? "已不存在" : "暂时无法读取资源");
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
      persistSelection();
    }
    function persistSelection() {
      if (inline) void saveDraft();
      else { notice("草稿尚未保存。点击保存工具设置后生效。"); render(); }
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
        controls.append(inline ? checkbox("选择", false, locked, () => change(tool, {}))
          : button("选择", () => change(tool, {}), locked));
        return row;
      }
      controls.append(checkbox("启用", item.enabled !== false, locked || !!issue, value => change(tool, {enabled: value})),
        checkbox("标记为必需", !!item.required, locked || !!issue || item.enabled === false, value => change(tool, {required: value})),
        button("移除", () => {
          if (!editable()) return;
          draft.tools = draft.tools.filter(value => value.ref !== ref);
          persistSelection();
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
      if (!inline && runtimeTarget() && runtimeTarget() !== selected) {
        content.append(node("p", window.PortalI18n.text`工具设置属于 ${runtimeTarget()}`, "paneNote"));
      }
      const always = data?.resident?.always_provided_tools || [];
      const fixed = new Set(always.map(tool => tool.ref));
      content.append(node("h3", inline ? "始终提供的工具" : "始终提供"));
      for (const {name, ref} of always) content.append(node("p", name || ref));
      content.append(node("h3", inline ? "可选工具与 Skill" : "可选工具"));
      for (const {ref} of draft?.tools || []) {
        if (!fixed.has(ref)) content.append(renderTool(selectedTools.get(ref) || {resource_id: ref}));
      }
      for (const [ref, tool] of candidates) {
        if (!entry(ref) && !fixed.has(ref)) content.append(renderTool(tool));
      }
      if (inline && draft) {
        const chosen = new Map(draft.skills.map(item => [item.ref, item]));
        for (const ref of new Set([...chosen.keys(), ...skills.keys()])) {
          const item = skills.get(ref) || selectedSkills.get(ref);
          const issue = lookupFailures.get(ref);
          const row = node("div", undefined, "toolSettingsTool");
          row.append(checkbox(item?.title || ref, chosen.has(ref), !editable(), checked => {
            if (!editable()) return;
            if (checked) {
              draft.skills.push({ref, enabled: true, required: false});
              if (item) selectedSkills.set(ref, item);
            }
            else draft.skills = draft.skills.filter(item => item.ref !== ref);
            persistSelection();
          }), node("small", "Skill"));
          if (issue) row.append(node("p", issue));
          content.append(row);
        }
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
      saving = true; failedSave = false; render(); notice("正在保存…");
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
        notice(inline ? "已保存" : "配置已保存；旧 Session 的实际装配状态待确认。新设置按后端应用时机生效。");
      } catch (error) {
        if (current(epoch)) {
          failedSave = error.status !== 409;
          notice(error.status === 409 ? "设置已被其他操作修改，草稿已保留。请重新加载最新设置后重新选择；重新加载前会确认放弃当前草稿。" : error.message);
        }
      } finally { saving = false; if (current(epoch)) render(); }
    }
    void load(true);
    return {isBusy: () => saving, hasUnsavedChanges: dirty,
      destroy() { destroyed = true; generation++; cancelReads(); root.replaceChildren(); },
    };
  }
  window.PortalToolSettings = Object.freeze({mount});
})();
