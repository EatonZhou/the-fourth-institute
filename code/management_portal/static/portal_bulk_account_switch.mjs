const FIELDS = [
  ["auto_switch_on_quota", "自动账号切换"],
  ["switch_on_quota_close", "额度暂停时换号"],
  ["emergency_switch_on_quota", "允许跨模型／账号种类"],
];

function targetResidents(lineage, familyFacadeId) {
  const families = new Map((lineage.function_blocks || []).filter(block => block.family?.facade)
    .map(block => [block.family.facade, { ...block.family, title: block.title }]));
  const nodes = new Map((lineage.nodes || []).map(node => [node.resident_id || node.id, node]));
  const targets = new Map();
  const visited = new Set();
  const visit = (id, role = "成员", familyTitle = "") => {
    if (!id?.startsWith("resident_") || visited.has(id)) return;
    visited.add(id);
    const family = families.get(id);
    if (family) {
      const title = family.title || nodes.get(id)?.title || id;
      visit(family.router, "Router", title);
      visit(family.steward, "Steward", title);
      for (const member of family.members || []) visit(member, "成员", title);
    } else if (nodes.has(id)) {
      targets.set(id, {id, title: nodes.get(id).title || id, role, familyTitle});
    }
  };
  if (familyFacadeId) {
    if (!families.has(familyFacadeId)) throw new Error(window.PortalI18n.t("Family 已不存在或不可访问。"));
    visit(familyFacadeId);
  } else {
    families.forEach((_, id) => visit(id));
    nodes.forEach((_, id) => visit(id, "Resident"));
  }
  return [...targets.values()];
}

export default function mountBulkAccountSwitch(host, {lineageId, familyFacadeId = "", scopeTitle = "", onChanged}) {
  const {t, text, html} = window.PortalI18n;
  const esc = value => window.PortalUIPrimitives.escapeHtml(value);
  const run = (name, args, options) => window.PortalInstructionClient.execute(name, args, options);
  const scope = familyFacadeId ? "Family" : "Lineage";
  const options = value => html`<option value="on"${value === true ? " selected" : ""}>开启</option><option value="off"${value === false ? " selected" : ""}>关闭</option>`;
  host.innerHTML = html`<div class="scopeRuntime">
    <header class="scopeRuntimeHeader"><div><h3>成员运行设置</h3><p class="scopeMenuNote">${esc(scopeTitle ? scope + " · " + scopeTitle : scope)}</p></div>
      <button class="portalButton is-compact" type="button" data-reload>刷新</button></header>
    <form class="scopeRuntimeBatch">
      <fieldset>
        <legend data-selection>已选择 0 位</legend>
        ${FIELDS.map(([key, label]) => html`<label class="portalField"><span>${t(label)}</span><select name="${key}">
          <option value="">保持现有设置</option>${options()}</select></label>`).join("")}
        <button class="portalButton is-compact is-primary" type="submit" disabled>应用到全部可编辑成员</button>
      </fieldset>
    </form>
    <p class="scopeMenuStatus" role="status"></p><ul class="scopeRuntimeFailures" hidden></ul>
    <div class="scopeRuntimeScroll" role="region" aria-label="成员设置表" tabindex="0"><table class="scopeRuntimeTable">
      <thead><tr><th><input type="checkbox" data-all aria-label="选择所有可编辑成员" disabled></th><th>成员</th>
        ${FIELDS.map(([,label]) => `<th scope="col">${esc(t(label))}</th>`).join("")}<th>操作</th>
      </tr></thead><tbody></tbody></table></div>
  </div>`;
  const find = selector => host.querySelector(selector);
  const form = find("form"), body = find("tbody"), selectAll = find("[data-all]");
  const reload = find("[data-reload]"), status = find("[role=status]"), failures = find("ul");
  const button = form.querySelector("button");
  const selected = new Set();
  const rows = new Map();
  let busy = false, saving = false, disposed = false;
  const isCurrent = () => !disposed && host.contains(body);
  const line = (message, tone = "") => { status.textContent = message; status.dataset.tone = tone; };
  const reason = error => error?.message || String(error);
  const controls = container => [...container.querySelectorAll("select")];
  const patch = container => Object.fromEntries(controls(container).filter(select => select.value)
    .map(select => [select.name, select.value === "on"]));
  const editable = row => row.current && row.current.allows?.UpdateResidentSettings !== false
    && row.current.runtime_settings_access !== "read_only";
  const batchTargets = () => [...rows.values()].filter(row =>
    editable(row) && (!selected.size || selected.has(row.id)));
  const same = (settings, key, value) => (settings[key] === true) === value;
  const rowPatch = row => Object.fromEntries(Object.entries(patch(row.element))
    .filter(([key, value]) => !same(row.current.settings, key, value)));

  function syncControls() {
    const eligible = [...rows.values()].filter(editable).length;
    selectAll.checked = eligible > 0 && selected.size === eligible;
    selectAll.indeterminate = selected.size > 0 && selected.size < eligible;
    selectAll.disabled = busy || eligible === 0;
    find("[data-selection]").textContent = selected.size
      ? text`已选择 ${selected.size} 位，共 ${rows.size} 位`
      : text`全部可编辑成员（${eligible} 位）`;
    form.querySelector("fieldset").disabled = busy;
    button.textContent = t(selected.size ? "应用到所选成员" : "应用到全部可编辑成员");
    button.disabled = busy || !batchTargets().length || !Object.keys(patch(form)).length;
    reload.disabled = busy;
    for (const row of rows.values()) {
      const writable = editable(row);
      row.element.querySelector("[data-select]").disabled = busy || !writable;
      controls(row.element).forEach(control => { control.disabled = busy || !writable; });
      row.element.querySelector("[data-save]").disabled = busy || !writable || !Object.keys(rowPatch(row)).length;
      row.element.querySelector("[data-details]").disabled = busy;
    }
  }

  function renderRow(row) {
    const element = row.element;
    const title = esc(row.title);
    element.innerHTML = html`<td><input type="checkbox" data-select aria-label="${esc(text`选择 ${row.title}`)}"${selected.has(row.id) ? " checked" : ""}></td>
      <th scope="row"><strong title="${title}">${title}</strong><small>${esc(t(row.role))}${row.familyTitle ? " · " + esc(row.familyTitle) : ""}</small>
        <small data-row-error hidden></small></th>
      ${FIELDS.map(([key, label]) => row.current ? `<td><select name="${key}" aria-label="${esc(row.title + " · " + t(label))}">${options(row.current.settings[key] === true)}</select></td>` : "<td>—</td>").join("")}
      <td><div class="scopeRuntimeActions"><button class="portalButton is-compact" type="button" data-save>保存</button>
      <button class="portalButton is-quiet is-compact" type="button" data-details>详情</button></div></td>`;
    if (row.error) {
      const error = element.querySelector("[data-row-error]");
      error.textContent = row.error;
      error.hidden = false;
    }
  }

  async function getSettings(id) {
    const current = await run("GetResidentSettings", {resident_id: id});
    if (current.runtime_settings_resident_id !== id || !current.runtime_settings_revision || !current.settings) {
      throw new Error(t("无法读取此成员的运行设置。"));
    }
    return current;
  }

  async function getTargets() {
    if (!lineageId) throw new Error(t("无法确定此运行设置所属的 Lineage。"));
    const {lineage} = await run("GetLineage", {lineage_id: lineageId});
    if (!lineage) throw new Error(t("Lineage 已不存在或不可访问。"));
    return targetResidents(lineage, familyFacadeId);
  }

  // Limit concurrent settings reads/writes when the Lineage has a large roster.
  async function eachRow(items, action) {
    const pending = items.values();
    await Promise.all(Array.from({length: Math.min(6, items.length)}, async () => {
      for (const row of pending) {
        if (!isCurrent()) return;
        await action(row);
      }
    }));
  }

  async function load() {
    busy = true;
    syncControls();
    line(t("正在读取成员运行设置…"));
    failures.replaceChildren();
    failures.hidden = true;
    try {
      const targets = await getTargets();
      if (!isCurrent()) return;
      const entries = targets.map(target => ({...target, current: null, error: "", element: document.createElement("tr")}));
      rows.clear();
      selected.clear();
      for (const row of entries) {
        row.element.dataset.resident = row.id;
        rows.set(row.id, row);
        renderRow(row);
      }
      body.replaceChildren(...entries.map(row => row.element));
      syncControls();
      await eachRow(entries, async row => {
        try { row.current = await getSettings(row.id); }
        catch (error) { row.error = reason(error); }
        if (isCurrent()) renderRow(row);
      });
      if (isCurrent()) line(entries.length ? "" : t("这个范围内没有可配置的 Resident。"));
    } catch (error) {
      if (isCurrent()) line(reason(error), "error");
    } finally {
      busy = false;
      if (isCurrent()) syncControls();
    }
  }

  async function save(entries, changesFor) {
    if (busy || !entries.length) return;
    busy = true;
    saving = true;
    syncControls();
    failures.replaceChildren();
    failures.hidden = true;
    line(text`正在保存 ${entries.length} 位成员的设置…`);
    let updated = 0, alreadySet = 0;
    const errors = new Map();
    try {
      const stillInScope = new Set((await getTargets()).map(row => row.id));
      if (!isCurrent()) return;
      await eachRow(entries, async row => {
        try {
          if (!stillInScope.has(row.id)) throw new Error(t("成员已不在此范围。"));
          const changes = changesFor(row);
          const current = await getSettings(row.id);
          if (!isCurrent()) return;
          row.current = current;
          const diff = Object.fromEntries(Object.entries(changes).filter(([key, value]) => !same(current.settings, key, value)));
          if (!Object.keys(diff).length) { row.current = current; alreadySet++; return; }
          await run("UpdateResidentSettings", {resident_id: row.id, changes: diff, expected_revision: current.runtime_settings_revision},
            {idempotencyKey: `scope-runtime:${window.PortalUIPrimitives.randomUUID()}`});
          window.PortalResidentProjection?.invalidate?.(row.id);
          window.PortalResidentRuntimeController?.invalidate?.(row.id);
          row.current = null;
          row.current = await getSettings(row.id);
          if (Object.entries(diff).some(([key, value]) => !same(row.current.settings, key, value))) {
            throw new Error(t("回读值与提交值不一致，请刷新后核对。"));
          }
          updated++;
        } catch (error) {
          errors.set(row.id, reason(error));
          if (!row.current) selected.delete(row.id);
        } finally {
          row.error = errors.get(row.id) || "";
          if (isCurrent()) { renderRow(row); syncControls(); }
        }
      });
      if (!isCurrent()) return;
      for (const row of entries) {
        if (!errors.has(row.id)) continue;
        const item = document.createElement("li");
        item.textContent = text`${row.title}：${errors.get(row.id)}`;
        failures.append(item);
      }
      failures.hidden = !errors.size;
      if (alreadySet === entries.length) {
        line(text`${alreadySet} 位成员的设置均已符合，无需更新。`, "success");
      } else {
        const outcomes = [
          updated && text`已更新 ${updated} 位`,
          alreadySet && text`${alreadySet} 位原设置已符合`,
          errors.size && text`${errors.size} 位未确认更新`,
        ].filter(Boolean);
        line(text`${outcomes.join(t("，"))}。`, errors.size ? "error" : "success");
      }
      if (updated) onChanged?.();
    } catch (error) {
      if (isCurrent()) line(reason(error), "error");
    } finally {
      busy = false;
      saving = false;
      if (isCurrent()) syncControls();
    }
  }

  body.addEventListener("change", event => {
    const id = event.target.closest("tr")?.dataset.resident;
    if (event.target.matches("[data-select]")) {
      if (event.target.checked) selected.add(id);
      else selected.delete(id);
    }
    syncControls();
  });
  body.addEventListener("click", event => {
    const row = rows.get(event.target.closest("tr")?.dataset.resident);
    if (!row) return;
    if (event.target.closest("[data-save]")) {
      const changes = rowPatch(row);
      void save([row], () => changes);
    } else if (!busy && event.target.closest("[data-details]")) {
      void window.PortalNav.openResidentMenu({residentId: row.id, tab: "display"})
        .catch(error => line(reason(error), "error"));
    }
  });
  selectAll.addEventListener("change", () => {
    selected.clear();
    for (const row of rows.values()) {
      const checked = selectAll.checked && editable(row);
      if (checked) selected.add(row.id);
      row.element.querySelector("[data-select]").checked = checked;
    }
    syncControls();
  });
  form.addEventListener("change", syncControls);
  form.addEventListener("submit", event => {
    event.preventDefault();
    if (button.disabled) return;
    const changes = patch(form);
    void save(batchTargets(), () => changes);
  });
  reload.addEventListener("click", () => void load());
  void load();
  return {destroy() { disposed = true; host.replaceChildren(); }, isBusy: () => saving};
}
