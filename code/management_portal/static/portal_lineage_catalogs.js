(function () {
  "use strict";

  if (window.PortalLineageCatalogs) return;

  const DEFAULT_MAX_AGE_MS = 15000;
  const entries = new Map();

  function normalizeRuntimeCatalog(payload) {
    const data = payload && typeof payload === "object" ? payload : {};
    const defaultModel = String(data.default_model || "").trim();
    const defaultEffort = String(data.default_reasoning_effort || "").trim();
    const models = [...new Set([
      defaultModel,
      ...(Array.isArray(data.models) ? data.models : []),
    ].map(item => String(item || "").trim()).filter(Boolean))];
    return {
      default_model: defaultModel,
      default_reasoning_effort: defaultEffort,
      models,
      service_tiers_by_model: data.service_tiers_by_model || {},
      efforts_by_model: data.efforts_by_model && typeof data.efforts_by_model === "object" ? data.efforts_by_model : {},
      default_efforts_by_model: data.default_efforts_by_model && typeof data.default_efforts_by_model === "object"
        ? data.default_efforts_by_model
        : {},
    };
  }

  function populateCreationEfforts(select, catalog, model, requested = select.value) {
    const efforts = catalog?.efforts_by_model?.[model] || [];
    const defaultEffort = catalog?.default_efforts_by_model?.[model]
      || (model && model === catalog?.default_model ? catalog.default_reasoning_effort : "");
    const label = defaultEffort ? window.PortalI18n.text`${defaultEffort}（默认）`
      : window.PortalI18n.t("默认（Provider 未报告档位）");
    select.replaceChildren(new Option(label, ""), ...efforts.map(value => new Option(value, value)));
    select.value = efforts.includes(requested) ? requested : "";
  }

  function populateServiceTiers(select, catalog, model, fields, requested = select.value) {
    const tiers = fields.includes("service_tier") ? catalog?.service_tiers_by_model?.[model] || [] : [];
    const options = [new Option("Standard (default)", "")];
    for (const tier of tiers) {
      const id = typeof tier === "string" ? tier : tier?.id;
      if (!id) continue;
      const label = id === "priority" ? "Fast" : id === "ultrafast" ? "Ultra-fast" : tier.name || id;
      options.push(new Option(label, id));
    }
    select.replaceChildren(...options);
    select.value = options.some(option => option.value === requested) ? requested : "";
    select.disabled = options.length === 1;
  }

  function clone(value) {
    if (value === undefined || value === null) return value;
    if (typeof structuredClone === "function") {
      try {
        return structuredClone(value);
      } catch (_error) {
        // API payloads are JSON-compatible; use the portable fallback below.
      }
    }
    return JSON.parse(JSON.stringify(value));
  }

  function maxAgeMs(value) {
    const parsed = Number(value);
    return Number.isFinite(parsed) && parsed >= 0 ? parsed : DEFAULT_MAX_AGE_MS;
  }

  function catalogKey(kind, path) {
    const actor = String(window.PortalIdentity?.username?.() || "anonymous").trim().toLowerCase();
    return `${actor || "anonymous"}:${kind}:${path}`;
  }

  function readLoader(kind, cacheKey, loader, options = {}) {
    const key = catalogKey(kind, cacheKey);
    const current = entries.get(key);
    if (current?.promise) return current.promise.then(clone);
    const fresh = current
      && Object.prototype.hasOwnProperty.call(current, "value")
      && Date.now() - Number(current.loadedAt || 0) <= maxAgeMs(options.maxAgeMs);
    if (options.force !== true && fresh) return Promise.resolve(clone(current.value));
    let request;
    request = Promise.resolve(loader()).then(payload => {
      const value = clone(payload);
      if (entries.get(key)?.promise === request) {
        entries.set(key, { kind, path: cacheKey, value, loadedAt: Date.now(), promise: null });
      }
      return value;
    }).catch(error => {
      if (entries.get(key)?.promise === request) entries.delete(key);
      throw error;
    });
    entries.set(key, {
      kind,
      path: cacheKey,
      value: current?.value,
      loadedAt: Number(current?.loadedAt || 0),
      promise: request,
    });
    return request.then(clone);
  }

  function users(options = {}) {
    return readLoader("users", "", () => window.PortalInstructionClient.execute("ListMentionPrincipals").then(result => result.items), options);
  }

  function runtimeCatalog(accountId, options = {}) {
    const id = String(accountId || "");
    return readLoader("agent-runtime", id, () => window.PortalInstructionClient.execute("GetResidentRuntimeCatalog", id ? { account_id: id } : {}), options);
  }

  // The models and efforts of a route.  A Provider that lists its models live
  // (Codex) gives none on its routes: its account's catalog is read once and
  // ``onLoaded`` runs when it arrives.  No Provider borrows another's list.
  function routeRuntimeCatalog(route, onLoaded, onError) {
    if (!route || route.models) return route || {};
    const accountId = String(route.account_id || "");
    if (!accountId) return route;
    const key = catalogKey("agent-runtime", accountId);
    const entry = entries.get(key);
    if (entry && !entry.promise && Date.now() - entry.loadedAt <= DEFAULT_MAX_AGE_MS) {
      return { ...normalizeRuntimeCatalog(entry.value), ...route };
    }
    runtimeCatalog(accountId)
      .then(() => {
        if (entries.has(key) && key === catalogKey("agent-runtime", accountId)) onLoaded?.();
      })
      .catch(error => onError?.(error));
    return route;
  }

  function agentBackends(options = {}) {
    return readLoader("agent-backends", "", () => window.PortalInstructionClient.execute("GetResidentRuntimeCatalog", { include_backends: true }), options);
  }

  function populateBackends(select, catalog) {
    if (!select) return;
    const current = select.value;
    const backends = catalog?.backends || [];
    select.replaceChildren(new Option(window.PortalI18n.t("请选择"), ""), ...backends.map(row => new Option(row.label, row.backend)));
    select.value = backends.some(row => row.backend === current) ? current : "";
  }

  function creationRouteMessage(catalog, definition, selected, mode) {
    if (selected) return "";
    if (catalog && !catalog.backends?.some(row => row.routes?.length)) {
      return window.PortalI18n.t("当前没有可用的执行账号，请联系管理员检查账号配置和使用权限。");
    }
    if (!definition.backend) return "";
    if (!definition.routes?.length) return window.PortalI18n.t("该 Provider 暂无可用账号。");
    return mode.value === "auto"
      ? window.PortalI18n.t("当前没有推荐账号，请切换到固定模式手动选择账号。")
      : window.PortalI18n.t("选择账号");
  }

  function populateCreationRoutes(select, definition, requested, defaultAccount, mode) {
    const routes = definition.routes || [];
    const initial = routes.find(row => defaultAccount && row.account_id?.toLowerCase() === defaultAccount) || routes[0];
    const selected = requested === undefined ? initial : routes.find(row => row.backend_route_id === requested);
    select.replaceChildren(...routes.map(row => new Option(row.label, row.backend_route_id)));
    const automatic = mode.value === "auto";
    const unavailable = automatic && definition.backend && !selected;
    const message = unavailable ? creationRouteMessage(null, definition, selected, mode) : "";
    if (!selected && routes.length) select.prepend(new Option(message || window.PortalI18n.t("选择账号"), ""));
    select.value = selected?.backend_route_id || "";
    select.required = routes.some(row => row.backend_route_id);
    select.disabled = automatic || !select.required;
    mode.setCustomValidity(message);
    return selected;
  }

  function initialReporting(form) {
    const initiative = form.elements.namedItem("initial_reporting_initiative");
    const quality = form.elements.namedItem("initial_reporting_quality");
    const error = form.querySelector("[data-initial-reporting-error]");
    if (Boolean(initiative?.value) !== Boolean(quality?.value)) {
      const missing = initiative?.value ? quality : initiative;
      error.textContent = initiative?.value
        ? window.PortalI18n.t("请选择汇报质量。")
        : window.PortalI18n.t("请选择汇报主动性。");
      error.hidden = false;
      missing?.focus();
      return null;
    }
    if (error) error.hidden = true;
    return initiative?.value ? { initiative: initiative.value, quality: quality.value } : undefined;
  }

  function resetInitialReporting(form) {
    const error = form?.querySelector("[data-initial-reporting-error]");
    if (error) error.hidden = true;
    for (const field of ["initiative", "quality"]) {
      const input = form?.elements?.namedItem(`initial_reporting_${field}`);
      if (input) input.value = "";
    }
  }

  function creationChoiceOwner() {
    return String(window.PortalIdentity?.username?.() || "").trim();
  }

  function creationChoiceKey(owner) {
    return owner ? `portal.resident-create.recent.${encodeURIComponent(owner)}` : "";
  }

  function creationChoice(catalog) {
    const key = creationChoiceKey(creationChoiceOwner());
    const choice = key && window.PortalState.storage.readJson(key, null);
    const backend = catalog?.backends?.find(row => row.backend === choice?.backend);
    if (!backend || (choice.backend_route_id
      && !backend.routes?.some(route => route.backend_route_id === choice.backend_route_id))) return null;
    return choice;
  }

  function rememberCreationChoice(owner, {backend, backend_route_id, model}) {
    const key = creationChoiceKey(owner);
    if (!key || owner !== creationChoiceOwner() || !backend) return;
    window.PortalState.storage.writeJson(key, {
      backend, backend_route_id: backend_route_id || "", model: model || "",
    });
  }

  function populateCreationBackends(select, catalog) {
    populateBackends(select, catalog);
    const choice = creationChoice(catalog);
    select.value = choice?.backend || "";
    return choice;
  }

  // { projects: [{ project_id, status, project_type, ... }], status_vocab } from ListProjects.
  function projectCatalog(options = {}) {
    return readLoader("projects", "ListProjects", () => window.PortalInstructionClient.execute("ListProjects", {}), options);
  }

  // Both Fork forms use the execution catalog, including Model API routes.
  // The source identity is supplied by the opened form, never live selection.
  function renderForkProvider({ catalog, providerSelect, accountSelect, source, detail, provider, account }) {
    const sourceProvider = String(detail?.resident?.backend || source?.backend || "");
    const sourceAccount = String(detail?.execution_account?.backend_route_id || detail?.provider_session?.backend_route_id
      || detail?.resident?.backend_route_id || detail?.account_selection?.source_account_id
      || source?.backend_route_id || "");
    populateBackends(providerSelect, catalog);
    providerSelect.value = provider || sourceProvider;
    const definition = catalog?.backends?.find(row => row.backend === providerSelect.value);
    const routes = definition?.routes || [];
    const sourceRoute = providerSelect.value === sourceProvider
      ? routes.find(row => row.backend_route_id === sourceAccount || row.account_id === sourceAccount)
      : null;
    const selected = account === undefined
      ? sourceRoute || routes.find(row => row.backend_route_id === definition?.default_route) || routes[0]
      : routes.find(row => row.backend_route_id === account);
    accountSelect.replaceChildren(...routes.map(row => new Option(
      `${row.label || row.account_id || definition.label}${row === sourceRoute ? "（来源账号）" : ""}`,
      row.backend_route_id,
    )));
    if (!selected && routes.length) accountSelect.prepend(new Option(window.PortalI18n.t("选择账号"), ""));
    accountSelect.value = selected?.backend_route_id || "";
    accountSelect.dataset.sourceAccount = sourceRoute?.backend_route_id || "";
    accountSelect.disabled = !routes.length;
    return { provider: providerSelect.value, account: accountSelect.value, definition,
      selected: !!selected, available: !!definition && routes.length > 0 };
  }

  function invalidate(targets = null) {
    if (targets === null || targets === undefined) {
      entries.clear();
      return;
    }
    const requested = new Set(
      (Array.isArray(targets) ? targets : [targets])
        .map(value => String(value || "").trim())
        .filter(Boolean),
    );
    for (const [key, entry] of entries) {
      if (requested.has(key) || requested.has(entry.kind) || requested.has(entry.path)) {
        entries.delete(key);
      }
    }
  }

  window.addEventListener(window.PortalIdentity?.eventName || "portal:identity-changed", () => invalidate());

  window.PortalLineageCatalogs = Object.freeze({
    agentBackends,
    populateBackends,
    initialReporting, resetInitialReporting, populateCreationBackends, creationChoice, creationChoiceOwner, rememberCreationChoice,
    creationRouteMessage, populateCreationRoutes,
    populateCreationEfforts,
    populateServiceTiers,
    renderForkProvider,
    invalidate,
    normalizeRuntimeCatalog,
    projectCatalog,
    routeRuntimeCatalog,
    runtimeCatalog,
    users,
  });
})();
