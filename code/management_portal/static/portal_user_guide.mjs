import "./portal_state.js";
import "./portal_overlay.js";
import "./portal_api.js";
import "./portal_identity.js";
import "./portal_text.js";
import "./portal_translations.js";
import "./portal_i18n.js";
import "./portal_ui_primitives.js";
import "./portal_theme.js";

(() => {
  const tabs = [...document.querySelectorAll("[data-guide-tab]")];
  const panels = [...document.querySelectorAll("[data-guide-panel]")];
  if (window.__PORTAL_IDENTITY_BOOTSTRAP__?.username) {
    const enter = document.querySelector("[data-guide-enter]");
    enter.href = "/";
    enter.textContent = window.PortalI18n?.t("返回 Portal") || "返回 Portal";
  }
  function panelFor(hash) {
    const id = decodeURIComponent(String(hash || "").replace(/^#/, ""));
    if (!id || panels.some(panel => panel.dataset.guidePanel === id)) return id;
    const target = document.getElementById(id);
    return target?.closest("[data-guide-panel]")?.dataset.guidePanel || "";
  }
  function show(name) {
    const current = panels.some(panel => panel.dataset.guidePanel === name) ? name : panels[0]?.dataset.guidePanel;
    for (const panel of panels) panel.hidden = panel.dataset.guidePanel !== current;
    for (const tab of tabs) tab.setAttribute("aria-selected", String(tab.dataset.guideTab === current));
  }
  function sync() {
    const name = panelFor(location.hash);
    show(name);
    const id = decodeURIComponent(location.hash.slice(1));
    if (id && id !== name) document.getElementById(id)?.scrollIntoView();
    else window.scrollTo(0, 0);
  }
  window.addEventListener("hashchange", sync);
  window.addEventListener("portal:language-changed", event => {
    const language = event.detail.locale;
    if (language === document.documentElement.dataset.guideLanguage) return;
    const url = new URL(location.href);
    url.searchParams.set("lang", language);
    location.replace(url);
  });
  sync();
})();
