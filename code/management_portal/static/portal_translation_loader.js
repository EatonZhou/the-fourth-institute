(function () {
  "use strict";
  if (window.PortalTranslationLoader) return;
  const manifest = window.__PORTAL_TRANSLATION_MANIFEST__;
  const catalog = window.__PORTAL_TRANSLATIONS__ ||= {};
  const loaded = new Set();
  const pending = new Map();
  const scopes = new Set();
  function preference() {
    let saved;
    try { saved = localStorage.getItem("tfi.portal.language"); } catch {}
    return window.__PORTAL_LANGUAGE__ || saved || "auto";
  }
  function language(mode) {
    if (mode === "original") return null;
    if (mode === "en" || mode === "zh-CN") return mode;
    for (const value of navigator.languages || [navigator.language]) {
      if (/^en(?:-|$)/i.test(value)) return "en";
      if (/^zh(?:-|$)/i.test(value)) return "zh-CN";
    }
    return "zh-CN";
  }
  function urls(mode) {
    const lang = language(mode);
    return lang && manifest ? [...scopes].map(scope => manifest.catalogs[scope]?.[lang]).filter(Boolean) : [];
  }
  function accept(url, lang, entries) {
    for (const [key, value] of Object.entries(entries)) (catalog[key] ||= {})[lang] = value;
    loaded.add(url);
    window.dispatchEvent(new CustomEvent("portal:translation-catalog"));
  }
  function load(url) {
    if (loaded.has(url)) return Promise.resolve();
    if (!pending.has(url)) {
      const task = new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = url;
        script.onload = () => { script.remove(); loaded.has(url) ? resolve() : reject(new Error("Invalid translation catalog")); };
        script.onerror = () => { script.remove(); reject(new Error("Unable to load translation catalog")); };
        document.head.append(script);
      }).finally(() => pending.delete(url));
      pending.set(url, task);
    }
    return pending.get(url);
  }
  function addSources(sources) {
    for (const source of sources) {
      const path = new URL(source, location.href).pathname;
      const scope = manifest?.assets[path];
      if (scope) scopes.add(scope);
    }
  }
  async function ensure(mode = preference()) {
    if (language(mode) && !manifest) throw new Error("Unable to load translation manifest");
    await Promise.all(urls(mode).map(load));
  }
  async function ensureSources(sources) {
    addSources(sources);
    try { await ensure(window.PortalI18n?.requestLanguage?.() || preference()); }
    catch (error) { console.warn("Portal translation unavailable; displaying original text.", error); }
  }
  function bootstrap(config) {
    for (const scope of config.scopes) scopes.add(scope);
    // Only the parser invokes bootstrap. Blocking catalog scripts settle before
    // classic or module consumers run; failures leave the source-text facade.
    for (const url of urls(preference())) {
      if (!loaded.has(url)) document.write('<script src="' + url + '"><\/script>');
    }
  }
  window.PortalTranslationLoader = Object.freeze({accept, bootstrap, ensure, ensureSources,
    ready: mode => !language(mode) || Boolean(manifest) && urls(mode).every(url => loaded.has(url))});
})();
