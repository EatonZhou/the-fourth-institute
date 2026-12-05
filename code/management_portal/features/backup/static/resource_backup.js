(function () {
  "use strict";

  const elements = {
    content: document.getElementById("resourceBackupContent"),
    meta: document.getElementById("resourceBackupMeta"),
    refresh: document.getElementById("resourceBackupRefresh"),
  };

  if (!elements.content) return;

  const esc = value => window.PortalUIPrimitives.escapeHtml(value);
  const state = {
    overview: null,
    loading: true,
    error: "",
  };
  const sharedFetcher = window.PortalRefreshCoordinator.createSharedFetcher(
    window.PortalCompatibility.identifier("backup_refresh_channel"),
  );

  function formatDate(value, fallback = "—") {
    if (!value) return fallback;
    return window.PortalUI.formatDateTime(value, { style: "status" }) || fallback;
  }

  function render() {
    if (state.loading && !state.overview) {
      window.PortalUIPrimitives.renderAsyncState(elements.content, {
        state: "loading",
        title: window.PortalI18n.t("正在读取 Backup Center"),
        message: window.PortalI18n.t("正在读取每日副本状态。"),
      });
      return;
    }
    if (state.error && !state.overview) {
      window.PortalUIPrimitives.renderAsyncState(elements.content, {
        state: "error",
        title: window.PortalI18n.t("无法读取 Backup Center"),
        message: state.error,
        actionLabel: "重试",
        onRetry: () => coordinator.refresh({ force: true }),
      });
      return;
    }

    const overview = state.overview;
    if (!overview) return;
    const guide = overview.restore_guide;
    elements.content.innerHTML = window.PortalI18n.html`
      ${[[overview.daily_dump, "每日数据库转储"], [overview.daily_files, "每日文件备份"]]
        .filter(([copies]) => copies).map(([copies, title]) => window.PortalI18n.html`
        <section class="resourceBackupPanel">
          <header class="resourceBackupPanelHeader"><h2>${esc(window.PortalI18n.t(title))}</h2></header>
          <dl class="resourceBackupHeroMetrics">
            ${[["local", "本地最近成功"], ["cloud", "云端最近成功"]].map(([key, label]) => {
              const copy = copies[key];
              const warning = copy?.status === "stale" ? window.PortalI18n.t("已超过两天")
                : copy?.last_success_at ? "" : window.PortalI18n.t("缺少成功记录");
              return `<div class="resourceBackupHeroMetric"><dt>${esc(window.PortalI18n.t(label))}</dt>
                <dd><strong>${esc(formatDate(copy?.last_success_at, "—"))}</strong>
                ${warning ? window.PortalUIPrimitives.statusHtml("warning", { label: warning, tone: "warning" }) : ""}</dd></div>`;
            }).join("")}
          </dl>
        </section>`).join("")}
      ${guide?.url ? window.PortalI18n.html`<div class="resourceBackupRestore">
        <a class="portalButton is-compact is-quiet" href="${esc(guide.url)}">打开恢复指南</a>
      </div>` : ""}`;
    elements.meta.textContent = window.PortalI18n.text`更新于 ${formatDate(overview.generated_at)}`;
  }

  async function fetchOverview({ force = false, signal } = {}) {
    return sharedFetcher.fetch(
      "resource-backup:overview",
      async () => {
        const { overview } = await window.PortalInstructionClient.execute("GetResourceBackupOverview", {}, { signal });
        return overview;
      },
      { maxAgeMs: force ? 0 : 900, dedupeWindowMs: force ? 100 : 1200 },
    );
  }

  const coordinator = window.PortalRefreshCoordinator.create({
    key: "resource-backup:overview",
    interval: false,
    fetch: fetchOverview,
    apply: payload => {
      state.overview = payload;
      state.loading = false;
      state.error = "";
      render();
    },
    onError: error => {
      state.loading = false;
      state.error = error?.message || "读取状态失败。";
      if (!state.overview) render();
      else {
        elements.meta.textContent = window.PortalI18n.t("状态刷新失败");
        window.PortalUI.toast(window.PortalI18n.text`备份状态刷新失败：${state.error}`, "error", {
          key: "resource-backup-refresh-error",
        });
      }
    },
  });

  elements.refresh.addEventListener("click", () => window.PortalUI.runMutation({
    key: "resource-backup:refresh",
    button: elements.refresh,
    busyLabel: "刷新中…",
    action: "刷新",
    run: () => coordinator.refresh({ force: true }),
    successMessage: "备份状态已刷新。",
    retry: false,
  }));

  window.PortalNav?.mount?.();
  window.PortalToolbar?.mountAll?.();
  let identityReady = false;
  let disposed = false;
  const identityEvent = window.PortalIdentity?.eventName || "portal:identity-changed";
  const reloadForIdentity = () => {
    if (!identityReady || disposed) return;
    coordinator.stop();
    state.overview = null;
    state.loading = true;
    state.error = "";
    elements.meta.textContent = window.PortalI18n.t("正在读取…");
    render();
    coordinator.start();
    coordinator.refresh({ force: true }).catch(() => {});
  };
  window.addEventListener(identityEvent, reloadForIdentity);
  window.PortalUI.loadCurrentUser().then(() => {
    identityReady = true;
    reloadForIdentity();
  });
  window.addEventListener("pagehide", event => {
    if (event.persisted) return;
    disposed = true;
    window.removeEventListener(identityEvent, reloadForIdentity);
    coordinator.destroy();
  }, { once: true });
})();
