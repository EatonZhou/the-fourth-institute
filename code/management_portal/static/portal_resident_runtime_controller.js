(function () {
  "use strict";
  if (window.PortalResidentRuntimeController) return;

  const active = restart => ["accepted", "submitting", "confirming", "cancelling"].includes(restart?.status);
  const equal = (a, b) => {
    if (a === b) return true;
    if (!a || !b || typeof a !== "object" || typeof b !== "object") return false;
    const keys = Object.keys(a);
    return keys.length === Object.keys(b).length && keys.every(k => Object.hasOwn(b, k) && equal(a[k], b[k]));
  };
  const clone = value => JSON.parse(JSON.stringify(value));
  const routeKey = detail => JSON.stringify([detail?.resident?.backend, detail?.execution_account?.account_id,
    detail?.provider_session?.provider, detail?.provider_session?.account_id]);
  const mayEdit = detail => !!detail?.chat_workspace?.actions?.runtime_settings
    && detail?.allows?.UpdateResidentSettings !== false;
  const settingsOwner = result => result.runtime_settings_access === "available"
    && result.runtime_settings_revision ? result.runtime_settings_resident_id || "" : "";
  const canEditSettings = entry => Boolean(entry.runtimeSettingsResidentId && mayEdit(entry.runtimeDetail));
  const denied = () => new Error(window.PortalI18n.t("无权限"));
  const stale = () => new Error(window.PortalI18n.t("成员的 Backend 或账号已变更，请重新打开设置。"));

  function create({ service: suppliedService, dialogs: suppliedDialogs } = {}) {
    const entries = new Map();
    let identityRevision = 0;
    const service = () => suppliedService || window.PortalResidentService;
    const dialogs = suppliedDialogs || {
      restart: options => window.PortalChatWorkspace.createSessionRestartDialog(options),
      // The same runtime panel, mounted in place (the Resident menu).
      inline: options => {
        const panel = options.runtime.createRuntimePanel({ inline: true, onDone: context => options.onClose?.(context) });
        options.container.replaceChildren(panel.element);
        return { open: (...args) => panel.open(...args), destroy: () => panel.destroy() };
      },
    };
    const state = e => ({ residentId: e.id, detail: e.detail, runtimeDetail: e.runtimeDetail, settings: e.settings, catalog: e.catalog,
      runtimeSettingsResidentId: e.runtimeSettingsResidentId, settings_revision: e.settingsRevision, application: e.application, quotaSwitch: e.quotaSwitch,
      canEdit: canEditSettings(e), canRestart: e.detail?.allows?.RestartSession === true,
      loading: !!e.loading, busy: !!e.saving || !!e.opening, restart: e.restart, restartActive: active(e.restart), error: e.error });
    const notify = e => e.bindings.forEach(b => b.adapters.onState?.(state(e)));
    const releaseIdle = e => {
      // Keep the idempotency key while a write can still need reconciliation.
      if (!e.bindings.size && !e.pendingSave && !e.saving && !e.opening && entries.get(e.id) === e) {
        entries.delete(e.id);
      }
    };
    const changed = (e, result) => {
      window.PortalResidentProjection?.invalidate?.(e.id);
      if (e.runtimeSettingsResidentId && e.runtimeSettingsResidentId !== e.id) {
        window.PortalResidentProjection?.invalidate?.(e.runtimeSettingsResidentId);
      }
      e.bindings.forEach(b => b.adapters.onChanged?.({ ...result, resident_id: e.id }));
    };
    const invalidate = id => {
      const e = entries.get(id);
      if (!e) return;
      e.revision++; e.valid = false;
      if (e.bindings.size) void load(e).catch(() => {});
    };
    const observe = e => {
      if (e.detail?.allows?.RestartSession !== true) { e.stop?.(); e.stop = null; return; }
      if (e.stop) return;
      e.stop = service().observeSessionRestart(e.id, view => {
        const wasActive = active(e.restart);
        e.restart = view.restart;
        notify(e);
        if (wasActive && !active(e.restart)) { invalidate(e.id); changed(e, { restart: e.restart }); }
      });
    };
    async function load(e, readProjection) {
      if (e.loading) { await e.loading; return e.valid || !e.bindings.size ? state(e) : load(e); }
      if (e.valid || !e.bindings.size) return state(e);
      const revision = e.revision;
      const superseded = () => !e.bindings.size || e.revision !== revision;
      e.loading = (async () => {
        const detail = readProjection ? await readProjection(e.id) : await service().projection({ residentId: e.id });
        if (superseded()) return;
        const facade = detail?.resident?.family?.role === "facade" || !!detail?.family_facade?.family_id;
        const allowReadOnly = [...e.bindings].some(binding => binding.adapters.readOnlySettings);
        const result = mayEdit(detail) || facade || allowReadOnly ? await service().runtimeSettings(e.id).catch(error => {
          if (Number(error.status) === 403 || error.code === "instruction.forbidden") return {};
          throw error;
        }) : {};
        if (superseded()) return;
        const runtimeId = settingsOwner(result);
        const runtimeDetail = runtimeId === e.id ? detail
          : runtimeId ? await service().projection({ residentId: runtimeId }) : null;
        if (superseded()) return;
        const editable = runtimeId && mayEdit(runtimeDetail);
        const fields = runtimeDetail?.backend_capabilities?.runtime_capabilities?.settings;
        // A Family label only needs the catalog for default models and tier support.
        const deferCatalog = Boolean(editable && !e.opening && result.settings?.model
          && Array.isArray(fields) && !fields.includes("service_tier")
          && [...e.bindings].every(binding => binding.adapters.familySummary));
        const catalog = editable && !deferCatalog ? await service().runtimeCatalog({ residentId: runtimeId }) : null;
        if (superseded()) return;
        e.deferredCatalog = deferCatalog;
        e.detail = detail; e.runtimeDetail = runtimeDetail; e.runtimeSettingsResidentId = runtimeId;
        e.settings = clone(runtimeId ? result.settings || {} : {});
        if (e.pendingSave && e.pendingSave.residentId === runtimeId
          && Object.entries(e.pendingSave.changes).every(([k, v]) => equal(v, e.settings[k]))) e.pendingSave = null;
        e.settingsRevision = result.runtime_settings_revision; e.application = result.application; e.quotaSwitch = result.quota_switch;
        e.catalog = catalog || (runtimeDetail ? {
          ...(runtimeDetail.backend_capabilities || {}),
          runtime_capabilities: runtimeDetail.backend_capabilities?.runtime_capabilities,
        } : null);
        e.valid = true; e.error = "";
        if (e.bindings.size) observe(e);
      })();
      notify(e);
      try { await e.loading; }
      catch (error) { e.error = error.message; throw error; }
      finally { e.loading = null; notify(e); }
      return e.valid || !e.bindings.size ? state(e) : load(e);
    }
    const onChange = event => {
      const d = event.detail || {};
      for (const [id, entry] of entries) {
        const scopes = [...(d.resident_changes?.[id] || []), ...(d.resident_changes?.[entry.runtimeSettingsResidentId] || [])];
        // "runtime" also covers ordinary work and queue transitions. Settings
        // have their own committed change signal, including for a facade's Router.
        if (d.snapshot_required || scopes.some(s => ["runtime_settings", "identity", "session_restart"].includes(s))) invalidate(id);
      }
    };
    window.addEventListener("portal:change", onChange);
    window.addEventListener("portal:identity-changed", () => {
      identityRevision++;
      entries.forEach(e => invalidate(e.id));
    });

    function bind(residentId, adapters = {}) {
      const id = String(residentId || "").trim();
      if (!id) throw new TypeError("resident_id required");
      if (!entries.has(id)) entries.set(id, { id, bindings: new Set(), revision: 0, settings: {}, valid: false });
      const e = entries.get(id), b = { adapters, disposed: false, generation: 0, dialog: null };
      e.bindings.add(b);
      if (e.deferredCatalog && !adapters.familySummary) e.valid = false;
      const live = token => !b.disposed && token === b.generation;
      const close = () => {
        b.generation++;
        b.dialog?.close?.(); b.dialog?.destroy?.(); b.dialog = null;
        if (e.presentation === b) e.presentation = null;
      };
      const check = (token, identity, allowActive = false) => {
        // Cache refreshes do not change the dialog's authority. The fresh
        // projection below validates the actual route and current permission.
        if (!live(token) || identity !== identityRevision || (!allowActive && active(e.restart))) throw stale();
      };
      const freshDetail = async (token, identity, route, operation = "settings", target = id) => {
        const allowActive = operation === "cancel";
        check(token, identity, allowActive);
        const [detail, current] = await Promise.all([
          service().projection({ residentId: target }),
          operation === "settings" && target !== id ? service().runtimeSettings(id) : null,
        ]);
        check(token, identity, allowActive);
        if (routeKey(detail) !== route || (current && settingsOwner(current) !== target)) {
          invalidate(id); throw stale();
        }
        if (operation === "settings" ? !mayEdit(detail) : detail?.allows?.RestartSession !== true) {
          invalidate(id); throw denied();
        }
      };
      async function save(selected, initial, token, identity, version) {
        check(token, identity);
        const changes = Object.fromEntries(Object.entries(selected).filter(([k, v]) => !equal(v, initial[k])));
        if (!Object.keys(changes).length) return { settings: e.settings };
        if (e.saving) {
          if (version.residentId === e.savingChanges.residentId && equal(changes, e.savingChanges.changes)) return e.saving;
          throw new Error(window.PortalI18n.t("正在保存其他设置，请等待完成后重试。"));
        }
        e.savingChanges = { residentId: version.residentId, changes: clone(changes) };
        e.saving = (async () => {
          const {residentId: target, route, revision} = version;
          if (!target || !revision) throw denied();
          await freshDetail(token, identity, route, "settings", target);
          if (e.pendingSave && (e.pendingSave.residentId !== target || !equal(changes, e.pendingSave.changes))) throw stale();
          e.pendingSave ||= { residentId: target, changes: clone(changes), key: window.PortalUIPrimitives.randomUUID(), revision };
          try {
            const result = await service().updateRuntimeSettings(target, changes, e.pendingSave.key, e.pendingSave.revision);
            e.pendingSave = null;
            if (b.inlineVersion?.residentId === target && b.inlineVersion.revision === revision) {
              b.inlineVersion.revision = result.runtime_settings_revision;
            }
            version.revision = result.runtime_settings_revision;
            // Priority edits don't change the active model, session or catalog.
            // Keep the save receipt local; don't refresh the surrounding page.
            if (Object.keys(changes).every(k => ["quota_account_order", "quota_model_order", "emergency_switch_on_quota"].includes(k))) {
              if (e.valid && !e.loading && e.settingsRevision === revision && e.runtimeSettingsResidentId === target
                  && result.settings && result.runtime_settings_revision) {
                e.settings = clone(result.settings);
                e.settingsRevision = result.runtime_settings_revision;
                e.application = result.application;
              } else {
                invalidate(id);
                await load(e);
              }
              return result;
            }
            invalidate(id); await load(e).catch(() => {}); changed(e, result);
            if (Object.keys(changes).every(key => ["auto_switch_on_quota", "emergency_switch_order",
              "switch_on_quota_close", "quota_alert_percent", "quota_candidate_percent"].includes(key))) {
              window.PortalUI.toast(window.PortalI18n.t("额度自动切换设置已保存。"));
            } else window.PortalChatWorkspace?.notifyRuntimeSettingsSaved?.(result);
            return result;
          } catch (error) {
            if (error.code === "instruction.conflict"
              || (Number(error.status) >= 400 && Number(error.status) < 500 && Number(error.status) !== 408)) e.pendingSave = null;
            throw error;
          }
        })();
        notify(e);
        try { return await e.saving; } finally { e.saving = null; e.savingChanges = null; notify(e); releaseIdle(e); }
      }
      function present(kind, token, focusTarget, config, container, runtime) {
        const identity = identityRevision, route = routeKey(e.detail);
        const version = {residentId: e.runtimeSettingsResidentId, revision: e.settingsRevision,
          route: routeKey(e.runtimeDetail)};
        b.inlineVersion = kind === "inline" ? version : null;
        const onClose = () => {
          b.generation++;
          if (e.presentation === b) e.presentation = null;
          adapters.onClose?.();
          const target = typeof focusTarget === "function" ? focusTarget() : focusTarget;
          if (!b.disposed && target?.isConnected) target.focus();
        };
        b.dialog = dialogs[kind]({ onClose, container, runtime });
        if (kind !== "inline") { e.presentation = b; adapters.onOpen?.(); }
        let submission = null;
        const initial = clone(e.settings);
        b.dialog.open({ ...config, runtime_settings: initial, runtime_catalog: e.catalog,
          quotaEditor: kind === "inline" ? adapters.quotaEditor : null,
          settings_revision: e.settingsRevision, application: e.application,
          resident_id: id, choose_runtime_settings: true, read_only_settings: kind === "inline" && !canEditSettings(e),
          onSave: canEditSettings(e) ? async selected => {
            const result = await save(selected, initial, token, identity, version);
            Object.assign(initial, result?.settings || selected);
            return result;
          } : null,
        }, values => {
          if (submission) return submission;
          submission = (async () => {
            await freshDetail(token, identity, route, "restart");
            const result = await service().restartSession({ ...values, resident_id: id });
            if (!["accepted", "completed"].includes(result?.status)) throw new Error(window.PortalI18n.t("Session 切换结果尚未确认，请刷新查看状态"));
            if (result.status === "completed") { invalidate(id); changed(e, result); }
            return result;
          })();
          return submission.finally(() => { submission = null; });
        }, () => { invalidate(id); return load(e); }, async values => {
          await freshDetail(token, identity, route, "cancel");
          return service().cancelSessionRestart({ resident_id: id, restart_id: values.restart_id });
        });
      }
      async function open(kind, focusTarget, container = null, initialAccountSelection = "") {
        // Progress remains readable during migration; settings and conflicting
        // submissions stay locked, and cancellation retains its own validation.
        if (b.disposed || e.opening || e.saving) return;
        if (!container) {
          const previous = e.presentation;
          previous?.dialog?.close?.(); previous?.dialog?.destroy?.();
          if (previous) previous.dialog = null;
        }
        b.dialog?.destroy?.(); b.dialog = null;
        const token = ++b.generation, identity = identityRevision;
        e.opening = (async () => {
          // Re-check permissions and current Provider even when another entry primed the cache.
          e.valid = false;
          await load(e, container ? adapters.readFreshProjection : undefined);
          if (!live(token) || identity !== identityRevision) return;
          if (container) {
            // In place, the panel shows the account only when this viewer may switch it.
            const canRestart = e.detail?.allows?.RestartSession === true;
            if (!canRestart && !e.runtimeSettingsResidentId) throw denied();
            const config = canRestart ? await service().sessionRestartOptions(id)
              : {source: {provider: e.runtimeDetail?.resident?.backend, account_id: e.runtimeDetail?.execution_account?.account_id}};
            if (!live(token) || identity !== identityRevision) return;
            let runtime = window.PortalChatWorkspace;
            if (!suppliedDialogs && !runtime) {
              const [settings] = await Promise.all([
                import("./chat_workspace_runtime_settings.mjs"), import("./portal_model_api_settings.js"),
              ]);
              runtime = settings.default;
            }
            if (!live(token) || identity !== identityRevision) return;
            present("inline", token, null, config, container, runtime);
            return;
          }
          if (e.detail?.allows?.RestartSession !== true) throw denied();
          const config = {...await service().sessionRestartOptions(id), initial_view: "switch_account",
            initial_account_selection: initialAccountSelection};
          if (!live(token) || identity !== identityRevision) return;
          present(kind, token, focusTarget, config);
        })();
        notify(e);
        try { await e.opening; } finally { e.opening = null; notify(e); releaseIdle(e); }
      }
      const handle = { load: () => {
        if (b.disposed) return Promise.resolve(state(e));
        // A view may have reset its DOM since the previous delivery. Replay a
        // cache hit to this subscriber without rereading or repainting peers.
        if (e.valid && !e.loading) {
          const view = state(e);
          adapters.onState?.(view);
          return Promise.resolve(view);
        }
        return load(e, adapters.readProjection);
      }, state: () => state(e),
        openRestart: (focusTarget, initialAccountSelection) => open("restart", focusTarget, null, initialAccountSelection),
        mount: container => open("inline", null, container),
        async saveSettings(changes) {
          if (b.disposed || e.opening) throw stale();
          await load(e);
          if (!canEditSettings(e)) throw denied();
          return save(changes, clone(e.settings), b.generation, identityRevision,
            {residentId: e.runtimeSettingsResidentId, revision: e.settingsRevision, route: routeKey(e.runtimeDetail)});
        },
        close, destroy() {
          if (b.disposed) return;
          b.disposed = true; close(); e.bindings.delete(b);
          if (!e.bindings.size) {
            e.stop?.(); e.stop = null; e.valid = false; e.revision++;
            releaseIdle(e);
          }
        },
      };
      // Every new view starts with the current snapshot, including an in-flight
      // load or its last error; it must not depend on the next global refresh.
      adapters.onState?.(state(e));
      return handle;
    }
    return { bind, invalidate };
  }
  window.PortalResidentRuntimeController = Object.freeze({ ...create(), create, sessionRestartActive: active });
})();
