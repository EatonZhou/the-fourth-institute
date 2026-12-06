const FIELDS = ["auto_switch_on_quota", "emergency_switch_on_quota"];

function targetResidents(lineage, familyFacadeId) {
  const families = new Map((lineage.function_blocks || []).filter(block => block.family?.facade)
    .map(block => [block.family.facade, block.family]));
  const nodes = new Map((lineage.nodes || []).map(node => [node.resident_id || node.id, node]));
  const targets = new Set();
  const visited = new Set();
  const visit = id => {
    if (!id?.startsWith("resident_") || visited.has(id)) return;
    visited.add(id);
    const family = families.get(id);
    if (family) [family.router, family.steward, ...(family.members || [])].forEach(visit);
    else targets.add(id);
  };
  if (familyFacadeId) {
    if (!families.has(familyFacadeId)) throw new Error(window.PortalI18n.t("Family 已不存在或不可访问。"));
    visit(familyFacadeId);
  } else {
    nodes.forEach((_, id) => visit(id));
  }
  return [...targets].map(id => ({id, title: nodes.get(id)?.title || id}));
}

export default function mountBulkAccountSwitch(host, {lineageId, familyFacadeId = ""}) {
  host.innerHTML = window.PortalI18n.html`<details class="menuRow">
    <summary><strong>批量设置账号切换</strong></summary>
    <form class="menuRowEditor">
      <p class="paneNote">${familyFacadeId ? "应用到当前 Family 的成员、Router、Steward 和子 Family 成员。" : "应用到当前 Lineage 的 Resident，包括各 Family 的运行成员。"}</p>
      <fieldset class="scopeMenuFields">
        <label class="portalField"><span>自动账号切换</span><select name="auto_switch_on_quota">
          <option value="">保持现有设置</option><option value="on">开启</option><option value="off">关闭</option>
        </select></label>
        <label class="portalField"><span>允许切换为不同模型（含跨账号种类）</span><select name="emergency_switch_on_quota">
          <option value="">保持现有设置</option><option value="on">开启</option><option value="off">关闭</option>
        </select></label>
        <button class="portalButton is-compact is-primary" type="submit" disabled>应用到全部成员</button>
      </fieldset>
      <p class="scopeMenuStatus" role="status"></p><ul hidden></ul>
    </form>
  </details>`;
  const form = host.querySelector("form");
  const fields = form.querySelector("fieldset");
  const selects = FIELDS.map(name => form.elements.namedItem(name));
  const button = form.querySelector("button");
  const status = form.querySelector("[role=status]");
  const failures = form.querySelector("ul");
  const updateButton = () => { button.disabled = !selects.some(select => select.value); };
  form.addEventListener("change", updateButton);
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (fields.disabled || button.disabled) return;
    const changes = Object.fromEntries(selects.filter(select => select.value)
      .map(select => [select.name, select.value === "on"]));
    const {execute} = window.PortalInstructionClient;
    fields.disabled = true;
    failures.replaceChildren();
    failures.hidden = true;
    status.textContent = window.PortalI18n.t("正在读取成员并保存设置…");
    status.dataset.tone = "";
    try {
      const {lineage} = await execute("GetLineage", {lineage_id: lineageId});
      if (!lineage) throw new Error(window.PortalI18n.t("Lineage 已不存在或不可访问。"));
      const targets = targetResidents(lineage, familyFacadeId);
      let updated = 0, alreadySet = 0;
      const errors = [];
      for (const {id, title} of targets) {
        try {
          const current = await execute("GetResidentSettings", {resident_id: id});
          if (current.runtime_settings_resident_id !== id || !current.runtime_settings_revision) {
            throw new Error(window.PortalI18n.t("无法读取此成员的运行设置。"));
          }
          if (Object.entries(changes).every(([key, value]) => (current.settings[key] === true) === value)) {
            alreadySet++;
            continue;
          }
          await execute("UpdateResidentSettings", {
            resident_id: id, changes, expected_revision: current.runtime_settings_revision,
          }, {idempotencyKey: `bulk-account-switch:${window.PortalUIPrimitives.randomUUID()}`});
          updated++;
        } catch (error) {
          errors.push({title, message: error.message || String(error)});
          continue;
        }
        window.PortalResidentProjection?.invalidate?.(id);
        window.PortalResidentRuntimeController?.invalidate?.(id);
      }
      status.textContent = targets.length
        ? window.PortalI18n.text`已更新 ${updated} 位，${alreadySet} 位原设置已符合，${errors.length} 位未更新。`
        : window.PortalI18n.t("这个范围内没有可配置的 Resident。");
      for (const {title, message} of errors) {
        const item = document.createElement("li");
        item.textContent = window.PortalI18n.text`${title}：${message}`;
        failures.append(item);
      }
      failures.hidden = errors.length === 0;
      if (errors.length) status.dataset.tone = "error";
    } catch (error) {
      status.textContent = error.message || String(error);
      status.dataset.tone = "error";
    } finally {
      fields.disabled = false;
      updateButton();
    }
  });
}
