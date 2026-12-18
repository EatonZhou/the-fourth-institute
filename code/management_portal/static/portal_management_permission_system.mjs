export default (function () {
  "use strict";



  // The permission system: the scheme in use and activating another one
  // after confirming its effect.

  const DEPENDENCIES = Object.freeze(["executionSection", "executionStatus", "panelState"]);

  function createPermissionSystem(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalManagementPermissionSystem is missing: ${missing.join(", ")}`);
    const {executionSection, executionStatus, panelState} = dependencies;

    // The scheme in use; activating another one brings its saved instance up to date first (ActivatePermissionScheme).
    const schemeSelect = executionSection.querySelector("[data-permission-scheme]");
    let activeScheme = "";
    // The settings read and the scheme list read answer in either order; their failures share the status line.
    const readNotes = {settings: "", schemes: ""};
    const showReadNote = (key, text) => {
      readNotes[key] = text;
      executionStatus.textContent = [readNotes.settings, readNotes.schemes].filter(Boolean).join(" ");
    };
    // Portal 管理员 always list the schemes (8fd7ed6f); anyone else a scheme refuses sees the refusal as it is.
    const readSchemes = () => {
      void window.PortalInstructionClient.execute("ListPermissionSchemes", {}).then(result => {
        if (panelState.destroyed) return;
        const schemes = Array.isArray(result.schemes) ? result.schemes : [];
        activeScheme = schemes.find(item => item.active)?.scheme_id || "";
        schemeSelect.replaceChildren(...schemes.map(item => {
          const option = document.createElement("option");
          option.value = item.scheme_id;
          option.textContent = item.title || item.scheme_id;
          option.selected = item.active === true;
          return option;
        }));
        schemeSelect.disabled = !schemes.length;
        if (readNotes.schemes) showReadNote("schemes", "");
      }).catch(error => { if (!panelState.destroyed) showReadNote("schemes", error.message); });
    };
    // The 授权差 of an activation (b820 §5.12), as rows of the confirmation: the scheme page's wording, with
    // the A levels titled from the scheme's rules when they can be read. It only informs.
    const authDiffRows = async (schemeId, report) => {
      if (!report) return [];
      const t = window.PortalI18n.t;
      try {
        const { default: schemes } = await import("/static/portal_permission_schemes.mjs");
        if (panelState.destroyed) return [];
        // Preview and rule access are independent. The preview already
        // carries the identifiers needed when the rules cannot be read.
        const rules = report.groups?.items?.length || report.remapped?.items?.length
          ? await window.PortalInstructionClient.execute("GetPermissionScheme", {scheme_id: schemeId})
            .then(result => result.rules, () => undefined)
          : undefined;
        const parts = schemes.authDiffParts(report, rules);
        return [
          {label: t("授权差"), value: parts.head}, {label: t("未算完"), value: parts.incomplete},
          ...parts.groups.map(item => ({label: item.kindLabel, value: item.text})), {label: t("其余"), value: parts.more},
          ...parts.remapped.map(item => ({label: t("归类改变"), value: `${item.instruction}：${item.lines.join(t("；"))}`})), {label: t("其余"), value: parts.remappedMore},
        ];
      } catch (_error) {
        return [{label: t("授权差"), value: JSON.stringify(report)}];
      }
    };
    schemeSelect.addEventListener("change", async () => {
      const schemeId = schemeSelect.value;
      if (!schemeId || schemeId === activeScheme) return;
      panelState.pending++;
      schemeSelect.disabled = true;
      try {
        const impact = await window.PortalInstructionClient.execute("GetPermissionSchemeActivationPreview", {scheme_id: schemeId, diff_limit: 8});
        if (panelState.destroyed) return;
        const authRows = await authDiffRows(schemeId, impact.auth_diff);
        if (panelState.destroyed) return;
        const t = window.PortalI18n.t;
        const work = impact.regenerate
          ? t("这份方案还没有按当前规则生成的实例，将按 Portal 现有对象生成：{p0} 个节点、{p1} 条表项。", {p0: impact.added_nodes || 0, p1: impact.added_entries || 0})
          : t("先把这份方案的实例补齐到 Portal 现有对象：新增 {p0} 条、删除 {p1} 条表项，移动 {p2} 个节点；实例中的修改原样保留。",
            {p0: impact.added_entries || 0, p1: impact.removed_entries || 0, p2: impact.moved_nodes || 0});
        const approved = await window.PortalUI.confirm({
          title: t("将「{p0}」设为当前方案？", {p0: impact.title || schemeId}),
          message: [work, t("权限系统开启时才会按此方案检查访问。")].join(" "),
          metadata: authRows, confirmLabel: t("设为当前方案"), tone: "danger",
        });
        if (panelState.destroyed) return;
        if (!approved) { schemeSelect.value = activeScheme; return; }
        executionStatus.textContent = t("正在补齐权限实例…");
        await window.PortalInstructionClient.execute("ActivatePermissionScheme", {scheme_id: schemeId},
          {idempotencyKey: `permission-scheme:${globalThis.PortalUIPrimitives.randomUUID()}`});
        if (panelState.destroyed) return;
        activeScheme = schemeId;
        executionStatus.textContent = t("权限方案已切换。");
      } catch (error) {
        if (!panelState.destroyed) { schemeSelect.value = activeScheme; executionStatus.textContent = error.message; }
      } finally {
        panelState.pending--;
        if (!panelState.destroyed) schemeSelect.disabled = false;
      }
    });

    return {
      readSchemes, showReadNote,
    };
  }

  return Object.freeze({ createPermissionSystem, dependencies: DEPENDENCIES });
})();
