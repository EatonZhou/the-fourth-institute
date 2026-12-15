export default (function () {
  "use strict";



  // The services and optional features of the execution settings: Telepus,
  // WALL scheduling and the feature switches, each read when the tab opens
  // and switched from its toggle.

  const DEPENDENCIES = Object.freeze([
    "allows", "executionSection", "included", "panelState", "portalAdmin",
  ]);

  function createServices(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalManagementServices is missing: ${missing.join(", ")}`);
    const {
      allows, executionSection, included, panelState, portalAdmin,
    } = dependencies;

    const wallSchedulingSection = executionSection.querySelector("[data-management-wall-scheduling]");
    const wallSchedulingStatus = wallSchedulingSection.querySelector("[data-wall-scheduling-status]");
    wallSchedulingSection.hidden = !portalAdmin;
    const readWallScheduling = async () => {
      if (wallSchedulingSection.hidden || panelState.destroyed) return;
      try {
        await window.PortalInstructionClient.execute("GetPortalWallScheduling", {}, {timeoutMs: 0});
        if (!panelState.destroyed) wallSchedulingStatus.textContent = window.PortalI18n.t("WALL 定时任务已开启。");
      } catch (error) {
        if (!panelState.destroyed) wallSchedulingStatus.textContent = error.message;
      }
    };
    const featureSwitches = [...executionSection.querySelectorAll("[data-management-feature-switch]")].map(section => {
      const name = section.dataset.managementFeatureSwitch;
      const toggle = section.querySelector("[data-feature-switch-enabled]");
      const status = section.querySelector("[data-feature-switch-status]");
      section.hidden = !portalAdmin || (name === "pulse" && !included("pulse"));
      const request = async enabled => {
        const result = await window.PortalInstructionClient.execute(
          enabled === undefined ? "GetPortalFeatureSwitch" : "SetPortalFeatureSwitch",
          enabled === undefined ? {name} : {name, enabled}, {timeoutMs: 0},
        );
        return result.administration;
      };
      const render = result => {
        toggle.checked = result.enabled === true;
        toggle.indeterminate = result.partial === true;
        toggle.disabled = false;
        status.textContent = window.PortalI18n.t(result.partial ? "部分触发源已暂停，请重新切换以统一状态。"
          : result.enabled ? "已开启。" : "已关闭；已有结果保留。");
      };
      const read = async () => {
        if (section.hidden || panelState.destroyed) return;
        try {
          const result = await request();
          if (!panelState.destroyed) render(result);
        } catch (error) {
          if (!panelState.destroyed) { toggle.disabled = true; status.textContent = error.message; }
        }
      };
      toggle.addEventListener("change", async () => {
        const enabled = toggle.checked;
        toggle.disabled = true;
        try { if (!panelState.destroyed) render(await request(enabled)); }
        catch (error) { await read(); status.textContent = error.message; }
      });
      return read;
    });
    const readFeatureSwitches = () => featureSwitches.forEach(read => { void read(); });

    return {
      readFeatureSwitches, readWallScheduling,
    };
  }

  return Object.freeze({ createServices, dependencies: DEPENDENCIES });
})();
