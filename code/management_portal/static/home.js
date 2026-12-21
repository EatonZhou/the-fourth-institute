(() => {
const ACTIVE_AGENT_STATUS_LOADING_RETRY_MS = 750;
const ACTIVE_AGENT_STATUS_REQUEST_TIMEOUT_MS = 10000;
const ACTIVE_AGENT_STATUS_RETRY_BASE_MS = 1000;
const ACTIVE_AGENT_STATUS_RETRY_MAX_MS = 30000;
let portalUsername = "anonymous";
// Scheduler settings belong to each AI backend: a row says whether the reader manages it.
let canRegisterAccount = false;
let canCreateModelApi = false;
let agentStatusData = null;
function canSetScheduler(accountId) {
  // Without an account: whether the reader manages any backend shown here.
  const rows = Array.isArray(agentStatusData?.accounts) ? agentStatusData.accounts : [];
  const manages = row => row?.aibackend?.manage === true;
  if (accountId === undefined) return rows.some(manages);
  // A model API row stands for every execution route billed to it.
  return rows.some(row => manages(row) && (row.account_id === accountId || (row.execution_account_ids || []).includes(accountId)));
}
let agentStatusSummaryLoaded = false;
let agentStatusRefresh = null;
let diskStatusRefresh = null;
let diskStatusData = null;
let gpuStatusData = null;
let gpuStatusRefresh = null;
let activeAgentStatus = null;
let activeResidentStateCollection = null;
let activeResidentStateSignature = "";
let activeResidentStateFrame = 0;
let activeAgentStatusRefresh = null;
let activeAgentStatusRetryAttempt = 0;
let activeAgentColdReads = 0;
let agentStatusRunboardHtml = "";
const homeRoute = window.PortalHomeComponents.resolveRoute(window.location.search);

// The installed feature supplies its panel host. Its code can wait for visibility.
const hasPulse = Boolean(document.querySelector('[data-home-component="my-pulse-publish"]'));
const hasStorage = Boolean(document.querySelector('[data-home-component="storage-resources"]'));
const resourceTabs = hasStorage ? ["system-resources", "storage-resources"] : ["system-resources"];
let loadDailyNews;
let pulsePanel;

const {
  driveMetricsHtml, driveStorageHtml, gpuResourceHtml, gpuDetailsHtml, diskResourceHtml, diskDetailsHtml, renderLocalDiskWarning,
} = window.PortalHomeSystemResources.createSystemResources({
  esc, formatDateTime,
});

const {
  executionAccounts, staleExecutionAccounts, refreshAccountQuotaWindows, accountRows,
  accountManagementActions, accountEmptyState, syncAccountDetailsButtons, destroyAccountDetails,
} = window.PortalHomeAccounts.createAccounts({
  currentActiveAgentStatusRefresh: () => activeAgentStatusRefresh,
  currentAgentStatusData: () => agentStatusData, currentCanRegisterAccount: () => canRegisterAccount, currentCanCreateModelApi: () => canCreateModelApi,
  currentCanSetScheduler: canSetScheduler, esc, formatDateTime, loadAgentStatus,
});

const {
  connectUsageAttribution,
} = window.PortalHomeUsage.createUsage({
  currentPortalUsername: () => portalUsername, esc, formatDateTime,
  isUsageVisible: () => !document.hidden && homeController.isComponentVisible("usage-attribution"),
});

const {
  setScheduledTriggeredTarget, renderScheduledTriggeredStatus, loadScheduledTriggeredStatus,
  connectScheduledTriggered, currentScheduledTriggeredStatus,
} = window.PortalHomeScheduledTriggered.createScheduledTriggered({
  currentAgentStatusData: () => agentStatusData, currentHomeController: () => homeController,
  displayDateTime, esc, listen, renderAgentStatus,
});

const {
  agentStatusRunboard, updateAgentStatusRunboard, focusedResidentIcon, restoreResidentIconFocus, bindAgentStatusResidentMenu,
} = window.PortalHomeActivity.createActivity({
  currentAgentStatusData: () => agentStatusData, ensureActiveAgentStatusRefresh, esc, executionAccounts,
  listen,
});

function formatPortalTime(value) {
  return window.PortalUI.formatDateTime(value, { style: "compact" });
}

function esc(value) {
  return window.PortalUIPrimitives.escapeHtml(value);
}

function formatDateTime(value) {
  return window.PortalUI.formatDateTime(value, { style: "status", invalidFallback: false });
}

function displayDateTime(value) {
  const formatted = formatDateTime(value);
  return formatted || String(value || "").trim();
}

function ensureAgentStatusComponentHosts(node) {
  const required = ["agent-accounts", "system-resources", "scheduled-triggered", "usage-attribution"];
  const hosts = Object.fromEntries(required.map(id => [id, node?.querySelector?.(`[data-home-component="${id}"]`)]));
  const missing = required.filter(id => !hosts[id]);
  if (missing.length) {
    throw new Error(`Agent Status Workbench is missing component hosts: ${missing.join(", ")}`);
  }
  return hosts;
}

function renderAgentStatus(data) {
  const summary = {...(data || {})};
  delete summary.active_agents;
  delete summary.token_usage;
  agentStatusData = {
    ...summary,
    disk: diskStatusData,
    gpu: gpuStatusData,
    scheduled_triggered: currentScheduledTriggeredStatus(),
    active_agents: activeAgentStatus || {},
  };
  data = agentStatusData;
  const node = document.querySelector('[data-home-component="agent-status"]');
  if (!node) return;
  const componentHosts = ensureAgentStatusComponentHosts(node);
  const accountHost = componentHosts["agent-accounts"];
  const currentRunboard = accountHost.querySelector("[data-agent-status-runboard]");
  const focusedResident = focusedResidentIcon(currentRunboard);
  const gpu = data?.gpu || {};
  const disk = data?.disk || {};
  const accounts = executionAccounts(data);
  const refreshRetry = Number(data?.refresh_retry_after_seconds || 0);
  const refreshNote = refreshRetry > 0 && !data?.refreshing
    ? window.PortalI18n.html`<div class="agent-status-muted">余额和账号资料刷新有间隔限制，请在 ${Math.ceil(refreshRetry / 60)} 分钟后重试。</div>`
    : "";
  const statusRefreshing = data?.refreshing === true;
  const runboardHtml = activeRunboardHtml(activeAgentStatus);
  // Refresh the controls and quota rows without detaching the icon strip.
  if (!currentRunboard) {
    accountHost.innerHTML = window.PortalI18n.html`<div class="agent-status-head"><div data-agent-status-runboard>${runboardHtml}</div></div>`;
  } else {
    if (agentStatusRunboardHtml !== runboardHtml) updateAgentStatusRunboard(currentRunboard, runboardHtml);
    for (const anchor of [currentRunboard, currentRunboard.parentElement]) {
      while (anchor.nextSibling) anchor.nextSibling.remove();
    }
  }
  const head = accountHost.querySelector(".agent-status-head");
  head.insertAdjacentHTML("beforeend", window.PortalI18n.html`
        ${accountManagementActions(accounts.length > 0)}
        <button
          class="portalButton agent-status-refresh${statusRefreshing ? " is-refreshing" : ""}"
          type="button"
          data-agent-status-refresh
          data-portal-icon="refresh"
          aria-busy="${statusRefreshing ? "true" : "false"}"
          ${statusRefreshing ? "disabled" : ""}
        ><span data-agent-status-refresh-label>${statusRefreshing ? window.PortalI18n.t("刷新中…") : window.PortalI18n.t("刷新")}</span></button>
  `);
  accountHost.insertAdjacentHTML("beforeend", window.PortalI18n.html`
      <div class="agent-status-limit-list">

        ${accounts.length
          ? accountRows(accounts)
          : accountEmptyState(agentStatusSummaryLoaded ? data : {status: "loading"})}
      </div>
      ${refreshNote}
      ${data?.accounts_refresh_error || data?.accounts_error ? window.PortalI18n.html`<div class="agent-status-error" role="alert" data-account-refresh-error>Agent status unavailable: ${esc(data.accounts_refresh_error || data.accounts_error)}</div>` : ""}
  `);
  componentHosts["system-resources"].innerHTML = window.PortalI18n.html`<div class="agent-status-resource-line">${gpuResourceHtml(gpu)}</div>${gpuDetailsHtml(gpu)}`;
  const diskHost = node.querySelector("[data-home-disks]");
  if (diskHost) {
    const diskSummary = disk?.resources?.length ? "" : window.PortalI18n.html`<div class="agent-status-resource-line">${diskResourceHtml(disk)}</div>`;
    diskHost.innerHTML = diskSummary + diskDetailsHtml(disk);
  }
  renderScheduledTriggeredStatus(componentHosts["scheduled-triggered"]);
  restoreResidentIconFocus(componentHosts["agent-accounts"], focusedResident);
  agentStatusRunboardHtml = runboardHtml;
  const refreshButton = node.querySelector("[data-agent-status-refresh]");
  if (refreshButton) {
    refreshButton.addEventListener("click", async () => {
      const reads = [];
      if (homeController.isComponentVisible("agent-accounts")) reads.push(loadAgentStatus(true));
      if (homeController.isComponentVisible("system-resources")) reads.push(loadGpuStatus());
      if ((diskHost || driveStatusRefresh) && homeController.isComponentVisible("storage-resources")) {
        if (diskHost) reads.push(loadDiskStatus());
        if (driveStatusRefresh) reads.push(driveStatusRefresh.refresh());
      }
      if (homeController.isComponentVisible("scheduled-triggered")) reads.push(loadScheduledTriggeredStatus());
      await Promise.allSettled(reads);
    });
  }
  syncAccountDetailsButtons();
  window.PortalButtonTooltips?.enhance?.(node);
  refreshAccountQuotaWindows();
  }

async function fetchActiveAgentStatus({ signal }) {
  const data = await window.PortalResidentService.activeAgents({
    signal, timeoutMs: ACTIVE_AGENT_STATUS_REQUEST_TIMEOUT_MS,
  });
  // Two quick retries are enough for a normal cold build. A busy service
  // must not keep the panel in its initial loading state indefinitely.
  if (data?.status === "loading" && (activeAgentColdReads >= 2 || activeAgentStatusRetryAttempt)) {
    throw new Error(window.PortalI18n.t("读取失败，正在重试…"));
  }
  return data;
}

function activeAgentStatusNextDelay(data, error) {
  if (error || data?.error) {
    const delay = Math.min(
      ACTIVE_AGENT_STATUS_RETRY_BASE_MS * (2 ** activeAgentStatusRetryAttempt),
      ACTIVE_AGENT_STATUS_RETRY_MAX_MS,
    );
    activeAgentStatusRetryAttempt += 1;
    return delay;
  }
  activeAgentStatusRetryAttempt = 0;
  activeAgentColdReads = data?.ready === false ? activeAgentColdReads + 1 : 0;
  if (activeAgentColdReads === 1) return 150;
  // A pending read can leave the displayed snapshot intact. Retry based on
  // that read, independently of the snapshot currently on screen.
  return data?.ready === false || data?.refreshing || data?.status === "loading"
    ? ACTIVE_AGENT_STATUS_LOADING_RETRY_MS : null;
}

function activeRunboardHtml(active) {
  if (active?.error && active.ready === false) {
    bindActiveResidentStates([]);
    return window.PortalI18n.html`<span class="agent-status-error" role="status">Agent status unavailable: ${esc(active.error)}</span>`;
  }
  if (!active || active.status === "loading") {
    bindActiveResidentStates([]);
    return window.PortalI18n.html`<span class="agent-status-muted">Loading agent status…</span>`;
  }
  const visibleResidents = new Set();
  const html = agentStatusRunboard(active, visibleResidents);
  if (html !== agentStatusRunboardHtml || (visibleResidents.size && !activeResidentStateCollection)) {
    bindActiveResidentStates([...visibleResidents].sort());
  }
  return html;
}

function renderActiveAgentStatus(active) {
  // A cold response contains no activity data. Keep the current icons and
  // their subscriptions until the next snapshot, including a ready empty one.
  if (active?.status === "loading" && activeAgentStatus?.ready === true) return;
  activeAgentStatus = active || {};
  if (!agentStatusData) {
    renderAgentStatus(agentStatusData);
    return;
  }
  const nextData = {
    ...agentStatusData,
    active_agents: activeAgentStatus,
  };
  const node = document.querySelector('[data-home-component="agent-status"]');
  const runboard = node?.querySelector?.("[data-agent-status-runboard]");
  if (!runboard) {
    renderAgentStatus(nextData);
    return;
  }
  agentStatusData = nextData;
  const nextHtml = activeRunboardHtml(nextData.active_agents);
  if (nextHtml === agentStatusRunboardHtml) return;
  const focusedResident = focusedResidentIcon(runboard);
  updateAgentStatusRunboard(runboard, nextHtml);
  restoreResidentIconFocus(runboard, focusedResident);
  agentStatusRunboardHtml = nextHtml;
}

function bindActiveResidentStates(residentIds) {
  if (residentIds.length && !homeController.isComponentVisible("agent-accounts")) return;
  const signature = JSON.stringify([portalUsername, residentIds]);
  if (signature === activeResidentStateSignature) return;
  activeResidentStateSignature = signature;
  const previousCollection = activeResidentStateCollection;
  activeResidentStateCollection = null;
  if (!residentIds.length) {
    previousCollection?.destroy();
    return;
  }
  activeResidentStateCollection = window.PortalResidentProtocol.acquireStates(residentIds, () => {
    if (activeResidentStateFrame) return;
    activeResidentStateFrame = window.requestAnimationFrame(() => {
      activeResidentStateFrame = 0;
      if (activeAgentStatus) renderActiveAgentStatus(activeAgentStatus);
    });
  }, { delivery: "notification" });
  previousCollection?.destroy();
}

function ensureAgentStatusRefresh() {
  if (agentStatusRefresh) return agentStatusRefresh;
  const fetchAgentStatus = ({ force = false } = {}) => {
    return window.PortalInstructionClient.execute(force ? "RefreshAgentStatusSummary" : "GetAgentStatusSummary");
  };
  agentStatusRefresh = window.PortalRefreshCoordinator.create({
    key: () => `home-agent-status:${portalUsername || "anonymous"}`,
    ...window.PortalRefreshCoordinator.contentOptions("home_status", () => "accounts"),
    fetch: fetchAgentStatus,
    nextDelay: data => data?.status === "loading" || data?.refreshing ? 2000 : null,
    apply: data => {
      agentStatusSummaryLoaded = true;
      renderAgentStatus(data);
    },
      onError: err => {
        agentStatusSummaryLoaded = true;
        renderAgentStatus({...agentStatusData, accounts: staleExecutionAccounts(executionAccounts(agentStatusData)),
          refreshing: false, accounts_refresh_error: err?.message || String(err)});
      },
  });
  return agentStatusRefresh;
}

function ensureActiveAgentStatusRefresh() {
  if (activeAgentStatusRefresh) return activeAgentStatusRefresh;
  activeAgentStatusRefresh = window.PortalRefreshCoordinator.create({
    keepInvalidationDeadline: true,
    key: () => `home-active-agents:${portalUsername || "anonymous"}`,
    interval: 300000,
    pauseWhenHidden: true,
    fetch: fetchActiveAgentStatus,
    apply: renderActiveAgentStatus,
    onError: error => renderActiveAgentStatus({...activeAgentStatus, ready: activeAgentStatus?.ready === true,
      status: "error", refreshing: false, error: error?.name === "TimeoutError"
        ? window.PortalI18n.t("读取失败，正在重试…") : error?.message || String(error)}),
    nextDelay: activeAgentStatusNextDelay,
    subscribe: window.PortalResidentService.activeAgentsSubscription(),
  });
  return activeAgentStatusRefresh;
}

async function loadAgentStatus(force = false) {
  const node = document.querySelector('[data-home-component="agent-status"]');
  const button = node?.querySelector?.("[data-agent-status-refresh]");
  if (button) {
    button.disabled = true;
    button.classList.add("is-refreshing");
    button.setAttribute("aria-busy", "true");
    const label = button.querySelector("[data-agent-status-refresh-label]");
    if (label) label.textContent = window.PortalI18n.t("刷新中…");
  }
  const loadingTarget = node?.querySelector?.('[data-home-component="agent-accounts"]');
  if (loadingTarget && !loadingTarget.textContent.trim()) {
    loadingTarget.innerHTML = window.PortalI18n.html`<div class="agent-status-muted">Loading agent status…</div>`;
  }
  const coordinator = ensureAgentStatusRefresh();
  const activeCoordinator = ensureActiveAgentStatusRefresh();
  coordinator.start();
  activeCoordinator.start();
  await Promise.allSettled([
    coordinator.refresh({ force }),
    activeCoordinator.refresh({ force }),
  ]);
}

function loadGpuStatus() {
  return gpuStatusRefresh?.refresh({force: true});
}

function ensureDiskStatusRefresh() {
  if (diskStatusRefresh) return diskStatusRefresh;
  diskStatusRefresh = window.PortalRefreshCoordinator.create({
    key: () => `home-disk-status:${portalUsername || "anonymous"}`,
    ...window.PortalRefreshCoordinator.contentOptions("home_status", () => "disk"),
    pauseWhenHidden: true,
    fetch: ({ force, signal }) => window.PortalInstructionClient.execute("GetDeviceStatus", force ? { kind: "disk", refresh: true } : { kind: "disk" }, { signal }),
    apply: disk => {
      diskStatusData = disk;
      renderAgentStatus(agentStatusData);
    },
    onError: err => {
      const previous = diskStatusData || {};
      diskStatusData = {...previous, stale: true, refresh_error: err?.message || String(err)};
      renderAgentStatus(agentStatusData);
    },
  });
  return diskStatusRefresh;
}

async function loadDiskStatus() {
  diskStatusData = {...(diskStatusData || {}), refreshing: true};
  renderAgentStatus(agentStatusData);
  await ensureDiskStatusRefresh().refresh({ force: true });
}
function listen(target, type, listener, signal) {
  target?.addEventListener?.(type, listener, { signal });
}

function connectHomeShell({ context, signal }) {
  const banner = document.getElementById("homeDiskWarning");
  let devices = [];
  const capacity = banner && window.PortalRefreshCoordinator.create({
    key: () => `home-local-disk-capacity:${portalUsername}`,
    ...window.PortalRefreshCoordinator.contentOptions("home_status", () => "disk"),
    pauseWhenHidden: true,
    fetch: ({ signal }) => window.PortalInstructionClient.execute("GetDeviceStatus", { kind: "local_disk_capacity" }, { signal }),
    apply: result => {
      devices = result.devices;
      renderLocalDiskWarning(banner, devices);
    },
    onError: () => renderLocalDiskWarning(banner, devices, true),
  });
  context.currentUserReady = window.PortalUI.loadCurrentUser()
    .then(({ username, data }) => {
      portalUsername = username || "anonymous";
      canCreateModelApi = data?.access?.allows?.CreateModelApi === true;
      canRegisterAccount = data?.access?.allows?.RegisterProviderAccount === true;
      if (data && !signal.aborted) capacity?.start();
      return { username: portalUsername, data };
    });
  return () => capacity?.destroy();
}

async function connectDailyNews({signal}) {
  const {createDailyNews} = await import("/static/home_daily_news.js");
  if (signal.aborted) return;
  loadDailyNews ??= createDailyNews({esc, formatPortalTime});
  return loadDailyNews();
}

async function connectPulse({signal}) {
  const {loadFeatureModule} = await import("/static/portal_feature_modules.js");
  const pulse = await loadFeatureModule("pulse", {optional: true});
  if (signal.aborted || !pulse) return;
  pulsePanel ??= pulse.createPulse({esc, formatPortalTime});
  return pulsePanel.loadPortalPulseOnce();
}

function connectAgentStatus({ root, context, signal }) {
  const destroyResidentMenu = bindAgentStatusResidentMenu(signal);
  context.currentUserReady.catch(() => {}).then(() => {
    if (signal.aborted) return;
    let active = false;
    const syncVisibility = () => {
      const visible = homeController.isComponentVisible("agent-accounts");
      if (active === visible || (visible && document.hidden)) return;
      active = visible;
      if (visible) {
        renderAgentStatus(agentStatusData);
        loadAgentStatus();
      } else {
        agentStatusRefresh?.stop();
        activeAgentStatusRefresh?.stop();
        bindActiveResidentStates([]);
      }
    };
    listen(root, "portal:home-panel-lifecycle", syncVisibility, signal);
    listen(document.querySelector('[data-home-component="agent-status"]'),
      "portal:home-panel-lifecycle", syncVisibility, signal);
    listen(document, "visibilitychange", syncVisibility, signal);
    syncVisibility();
  });
  return () => {
    destroyResidentMenu();
    destroyAccountDetails();
    agentStatusRefresh?.destroy?.();
    activeAgentStatusRefresh?.destroy?.();
    activeResidentStateCollection?.destroy();
    activeResidentStateCollection = null;
    activeResidentStateSignature = "";
    if (activeResidentStateFrame) window.cancelAnimationFrame(activeResidentStateFrame);
    activeResidentStateFrame = 0;
    agentStatusRunboardHtml = "";
    agentStatusRefresh = null;
    activeAgentStatus = null;
    activeAgentColdReads = 0;
    activeAgentStatusRetryAttempt = 0;
    agentStatusData = null;
    agentStatusSummaryLoaded = false;
    activeAgentStatusRefresh = null;
  };
}

function connectSystemResources({ root, context, signal }) {
  let ready = false;
  let active = false;
  const render = data => {
    gpuStatusData = data;
    root.innerHTML = window.PortalI18n.html`<div class="agent-status-resource-line">${gpuResourceHtml(data)}</div>${gpuDetailsHtml(data)}`;
  };
  let receivedAt = 0;
  let expiresAt = 0;
  let expiryTimer = null;
  let checkedPending = false;
  // Expiry changes only the display. The next external event can request a new sample.
  const showSnapshot = data => {
    clearTimeout(expiryTimer);
    const now = Date.now();
    // After the one catch-up read, show the last observation until an event arrives.
    const waiting = data.refreshing && !checkedPending;
    const deadline = item => receivedAt + 1000 * (item.refresh_after_seconds ?? data.refresh_after_seconds ?? data.ttl_seconds ?? 60);
    let next = Infinity;
    let expired = 0;
    let unknown = 0;
    const servers = (data.servers || []).map(item => {
      const server = item.refreshing && !waiting ? {...item, refreshing: false} : item;
      if (server.stale || server.status !== "ok") return server;
      const due = deadline(server);
      if (due > now) {
        next = Math.min(next, due);
        return server;
      }
      expired += server.available_gpu_count || 0;
      unknown += (server.gpu_count || 0) - (server.unknown_gpu_count || 0);
      return {...server, stale: true, available_gpu_count: 0, unknown_gpu_count: server.gpu_count};
    });
    if (Number.isFinite(next)) {
      expiryTimer = setTimeout(() => showSnapshot(data), Math.ceil(next - now));
    }
    render({...data, servers, refreshing: waiting, stale: data.stale || unknown > 0,
      available_gpu_count: (data.available_gpu_count || 0) - expired,
      unknown_gpu_count: (data.unknown_gpu_count || 0) + unknown});
  };
  const updates = window.PortalRefreshCoordinator.create({
    key: () => `home-gpu-status:${portalUsername || "anonymous"}`,
    interval: false,
    repairInterval: false,
    shouldRefresh: () => active,
    subscribe: window.PortalRefreshCoordinator.portalSubscription({
      domains: ["projection"],
      refreshOnAttach: false,
      matches: detail => {
        const changes = detail.projection_changes?.home_status;
        if (detail.snapshot_required || changes?.gpu) return true;
        // Share the quota trigger, not the acknowledgement produced by reading its summary.
        const fields = changes?.accounts;
        return fields && Date.now() >= expiresAt && (!fields.length || fields.some(field => field !== "ready"));
      },
    }),
    fetch: ({force, signal}) => {
      if (force) checkedPending = false;
      return window.PortalInstructionClient.execute(
        "GetDeviceStatus", force ? {kind: "gpu", refresh: true} : {kind: "gpu"}, {signal});
    },
    apply: data => {
      receivedAt = Date.now();
      expiresAt = receivedAt + 1000 * (data.refresh_after_seconds ?? data.ttl_seconds ?? 60);
      showSnapshot(data);
    },
    // A probe already in progress gets one catch-up read if its completion event is lost.
    nextDelay: data => {
      if (!data?.refreshing) { checkedPending = false; return null; }
      if (checkedPending) return null;
      checkedPending = true;
      return 5000;
    },
    onError: (error, info) => {
      if (info?.source !== "refresh") return;
      clearTimeout(expiryTimer);
      expiresAt = 0;
      const message = error?.message || String(error);
      render({...gpuStatusData, status: "error", refreshing: false, stale: true, error: message, refresh_error: message,
        servers: (gpuStatusData?.servers || []).map(server => ({...server, stale: true, refreshing: false}))});
    },
  });
  const suspend = () => {
    active = false;
    clearTimeout(expiryTimer);
    updates.stop();
  };
  const resume = () => {
    if (active || !ready || signal.aborted || document.hidden || !homeController.isComponentVisible("system-resources")) return;
    active = true;
    checkedPending = false;
    // The panel may have been hidden across some, but not all, server deadlines.
    if (gpuStatusData) showSnapshot(gpuStatusData);
    updates.start();
    updates.refresh().catch(() => {});
  };
  gpuStatusRefresh = updates;
  const visibilityChanged = () => {
    if (homeController.isComponentVisible("system-resources")) resume();
    else suspend();
  };
  listen(root, "portal:home-panel-lifecycle", visibilityChanged, signal);
  listen(document.querySelector('[data-home-component="agent-status"]'),
    "portal:home-panel-lifecycle", visibilityChanged, signal);
  listen(document, "visibilitychange", () => document.hidden ? suspend() : resume(), signal);
  signal.addEventListener("abort", () => {
    clearTimeout(expiryTimer);
    updates.destroy();
    if (gpuStatusRefresh === updates) gpuStatusRefresh = null;
  }, {once: true});
  context.currentUserReady.then(() => { ready = true; resume(); });
}

let driveStatusRefresh = null;
function showDriveLogin(node, open) {
  const login = node.querySelector("[data-drive-login]");
  if (!login) return;
  login.setAttribute("aria-expanded", String(open));
  node.querySelector("#home-drive-login-panel").hidden = !open;
}

function connectStorageResources({ context, signal }) {
  context.currentUserReady.catch(() => {}).then(() => {
    if (signal.aborted) return;
    const disk = document.querySelector("[data-home-disks]") && ensureDiskStatusRefresh();
    disk?.start();
    const node = document.querySelector("[data-home-drive]");
    if (!node) {
      if (disk) Promise.allSettled([disk.refresh()]);
      return;
    }
    driveStatusRefresh = window.PortalRefreshCoordinator.create({
      key: () => `home-drive:${portalUsername}`,
      ...window.PortalRefreshCoordinator.contentOptions("home_status", () => "drive"),
      pauseWhenHidden: true,
      fetch: ({signal, force}) => window.PortalInstructionClient.execute("GetDeviceStatus", {kind: "drive_storage", refresh: !!force}, {signal}),
      apply: report => {
        const device = report.devices?.[0];
        const field = node.querySelector(".drive-login-command");
        if (field && field.value === device?.login_command) {
          node.querySelector(".home-drive-metrics").innerHTML = driveMetricsHtml(device);
        } else {
          node.innerHTML = driveStorageHtml(device);
        }
      },
      onError: () => {
        node.innerHTML = window.PortalI18n.html`<div class="agent-status-gpu-card">云盘状态暂不可用
          <button type="button" class="portalButton is-compact" data-drive-recheck>重试</button></div>`;
      },
    });
    node.addEventListener("click", async event => {
      if (event.target.closest("[data-drive-copy]")) {
        if (await window.PortalUI.copyText(node.querySelector(".drive-login-command").value)) {
          window.PortalUI.toast(window.PortalI18n.t("登录命令已复制"));
        }
        return;
      }
      const login = event.target.closest("[data-drive-login]");
      if (login) showDriveLogin(node, login.getAttribute("aria-expanded") !== "true");
      const button = event.target.closest("[data-drive-recheck]");
      if (button) {
        button.disabled = true;
        const label = button.textContent;
        button.textContent = window.PortalI18n.t("正在检查…");
        button.setAttribute("aria-busy", "true");
        try {
          const report = await driveStatusRefresh.refresh({force: true});
          if (!report || signal.aborted) return;
          const device = report.devices?.[0];
          if (device?.status === "online" && !device.stale) {
            window.PortalUI.toast(window.PortalI18n.t("已连接 Google Drive，容量已更新。"));
          } else {
            window.PortalUI.toast(device ? window.PortalI18n.t("未取得最新容量，请检查采集服务和云盘授权。")
              : window.PortalI18n.t("当前无法查看此云盘。"), "warning");
          }
        } catch {
          if (!signal.aborted) window.PortalUI.toast(window.PortalI18n.t("检查请求失败，请重试。"), "error");
        } finally {
          button.disabled = false;
          button.removeAttribute("aria-busy");
          button.textContent = label;
        }
      }
    }, {signal});
    driveStatusRefresh.start();
    Promise.allSettled([disk?.refresh(), driveStatusRefresh.refresh()]);
  });
  return () => {
    driveStatusRefresh?.destroy();
    driveStatusRefresh = null;
    diskStatusRefresh?.destroy();
    diskStatusRefresh = null;
    diskStatusData = null;
  };
}

// Installed features add panels to the Home groups (web.home_panel, PortalHomeComponents.registerPanel);
// their order places them among the group's own panels.
function groupPanels(group, panels) {
  return [...panels, ...window.PortalHomeComponents.panels(group)].sort((left, right) => left.order - right.order);
}
const homeGroupPanels = {
  "get-me-aligned": groupPanels("get-me-aligned", [
    { id: "daily-news", order: 20, title: window.PortalI18n.t("Daily News"), icon: "file-text", source: '[data-home-component="daily-news"]', connect: connectDailyNews },
  ]),
  "my-pulse-publish": groupPanels("my-pulse-publish", [
    { id: "knowledge-pulse", order: 10, title: window.PortalI18n.t("Knowledge Pulse"), icon: "pulse", source: '[data-home-component="knowledge-pulse"]', connect: connectPulse },
    { id: "personal-pulse", order: 20, title: window.PortalI18n.t("Personal Pulse"), icon: "user", source: '[data-home-component="personal-pulse"]', connect: connectPulse },
  ]),
  "agent-status": groupPanels("agent-status", [
    { id: "agent-accounts", order: 10, title: "AI Activity & Accounts", icon: "pulse", source: '[data-home-component="agent-accounts"]', connect: connectAgentStatus },
    { id: "system-resources", order: 20, title: window.PortalI18n.t("GPU"), icon: "server", source: '[data-home-component="system-resources"]', connect: connectSystemResources },
    ...(hasStorage ? [{ id: "storage-resources", order: 21, title: window.PortalI18n.t("磁盘"), icon: "archive", source: '[data-home-component="storage-resources"]', connect: connectStorageResources }] : []),
    { id: "scheduled-triggered", order: 30, title: window.PortalI18n.t("定时与自动触发"), icon: "bot", source: '[data-home-component="scheduled-triggered"]', connect: connectScheduledTriggered },
    { id: "usage-attribution", order: 40, title: window.PortalI18n.t("Usage Attribution"), icon: "list", source: '[data-home-component="usage-attribution"]', connect: connectUsageAttribution },
  ]),
};
// The nested workbench that shows each group's panels.
const HOME_GROUP_WORKBENCHES = { "get-me-aligned": "home-get-me-aligned", "my-pulse-publish": "home-my-pulse", "agent-status": "home-agent-status" };
const groupComponents = group => homeGroupPanels[group].map(({ id, source, connect }) => ({ id, root: source, connect }));
const groupWorkbenchPanels = group => homeGroupPanels[group].map(({ id, title, icon, source }) => ({ id, title, icon, source }));
const groupPanelIds = group => homeGroupPanels[group].map(panel => panel.id);

const homeComponentTree = Object.freeze({
  id: "home-shell",
  root: "#homeRoot",
  loadPolicy: "eager",
  connect: connectHomeShell,
  children: [
    {
      id: "dialogue-display",
      root: '[data-home-component="dialogue-display"]',
      connect: options => window.PortalHomeDialogue.connect(options),
    },
    {
      id: "get-me-aligned",
      root: "#homeOverviewCard",
      children: groupComponents("get-me-aligned"),
    },
    ...(hasPulse ? [{
      id: "my-pulse-publish",
      root: '[data-home-component="my-pulse-publish"]',
      children: groupComponents("my-pulse-publish"),
    }] : []),
    {
      id: "agent-status",
      root: '[data-home-component="agent-status"]',
      children: groupComponents("agent-status"),
    },
  ],
});

const { split: homeSplit, stack: homeStack } = window.PortalWorkbench.model;
const getMeAlignedLayout = homeSplit("horizontal", [
  homeStack(["notice-board"]), homeStack(["daily-news"]),
], [1, 1]);
const myPulseLayout = homeSplit("vertical", [
  homeStack(["knowledge-pulse"]),
  homeStack(["personal-pulse"]),
], [1, 1]);
const agentStatusLayout = homeSplit("vertical", [
  homeSplit("horizontal", [homeStack(["agent-accounts"]), homeStack(resourceTabs)], [3, 2]),
  homeSplit("horizontal", [homeStack(["scheduled-triggered"]), homeStack(["usage-attribution"])], [1, 2]),
], [1, 1]);
const agentStatusAccountsUsageLayout = homeSplit("vertical", [
  homeStack(["agent-accounts"]),
  homeStack(["usage-attribution"]),
], [1, 2]);
const homeMainLayout = homeSplit("vertical", [
  homeSplit("horizontal", [homeStack(["get-me-aligned"]), homeStack(["my-pulse-publish"])], [2, 1]),
  homeStack(["agent-status"]),
], [5, 6]);
const homeVerticalLayout = homeSplit("vertical", [
  homeStack(["get-me-aligned"]),
  homeStack(["my-pulse-publish"]),
  homeStack(["agent-status"]),
], [1, 1, 2]);

const homeWorkbench = window.PortalHomeComponents.createWorkbenchComposition({
  workbenches: [
    {
      id: "home-get-me-aligned",
      root: "#getMeAlignedWorkbench",
      staging: "#getMeAlignedStaging",
      label: window.PortalI18n.t("Get Me Aligned"),
      toolbarPlacement: "tabs",
      showSingleTabHeader: true,
      panels: groupWorkbenchPanels("get-me-aligned"),
      defaultLayout: getMeAlignedLayout,
      presets: [
        { id: "overview", name: window.PortalI18n.t("概览"), layout: getMeAlignedLayout },
        { id: "tabs", name: window.PortalI18n.t("标签组"), layout: homeStack(groupPanelIds("get-me-aligned")) },
      ],
      defaultPreset: "overview",
    },
    ...(hasPulse ? [{
      id: "home-my-pulse",
      root: "#myPulseWorkbench",
      staging: "#myPulseStaging",
      label: window.PortalI18n.t("My Pulse / Publish"),
      toolbarPlacement: "tabs",
      showSingleTabHeader: true,
      panels: groupWorkbenchPanels("my-pulse-publish"),
      defaultLayout: myPulseLayout,
      presets: [
        { id: "stacked", name: window.PortalI18n.t("上下排列"), layout: myPulseLayout },
        { id: "tabs", name: window.PortalI18n.t("标签组"), layout: homeStack(groupPanelIds("my-pulse-publish")) },
      ],
      defaultPreset: "stacked",
    }] : []),
    {
      id: "home-agent-status",
      root: "#agentStatusWorkbench",
      staging: "#agentStatusStaging",
      label: window.PortalI18n.t("Agent Status"),
      toolbarPlacement: "tabs",
      showSingleTabHeader: true,
      panels: groupWorkbenchPanels("agent-status"),
      defaultTabPeers: hasStorage ? { "storage-resources": "system-resources", "system-resources": "storage-resources" } : {},
      defaultLayout: agentStatusLayout,
      presets: [
        { id: "overview", name: window.PortalI18n.t("运行概览"), layout: agentStatusLayout },
        { id: "tabs", name: window.PortalI18n.t("标签组"), layout: homeStack(groupPanelIds("agent-status")) },
      ],
      defaultPreset: "overview",
    },
    {
      id: "home",
      root: "#homeWorkbenchRoot",
      staging: "#homeWorkbenchStaging",
      // Reclaim the outer header row for both single and grouped components.
      // Workbench reveals the controls inside this stack, below navigation.
      autoHideTabHeader: true,
      label: window.PortalI18n.t("Home Workbench"),
      panels: [
        { id: "dialogue-display", defaultHidden: true, title: window.PortalI18n.t("对话与展示"), icon: "chat", source: '[data-home-component="dialogue-display"]', minHeight: 440 },
        { id: "get-me-aligned", title: window.PortalI18n.t("Get Me Aligned"), icon: "semantic", source: '#homeOverviewCard', minHeight: 320 },
        ...(hasPulse ? [{ id: "my-pulse-publish", title: window.PortalI18n.t("My Pulse / Publish"), icon: "send", source: '[data-home-component="my-pulse-publish"]', minHeight: 240 }] : []),
        { id: "agent-status", title: window.PortalI18n.t("Agent Status"), icon: "pulse", source: '[data-home-component="agent-status"]', minHeight: 420 },
      ],
      defaultLayout: homeMainLayout,
      presets: [
        {
          id: "daily-overview",
          name: window.PortalI18n.t("每日概览"),
          layout: homeMainLayout,
          workbenches: {
            "home-get-me-aligned": {
              id: "daily-overview",
              name: window.PortalI18n.t("每日概览"),
              layout: homeSplit("horizontal", [homeStack(["notice-board"]), homeStack(["daily-news"])], [1, 1]),
            },
            "home-my-pulse": {
              id: "daily-overview",
              name: window.PortalI18n.t("每日概览"),
              layout: myPulseLayout,
            },
            "home-agent-status": {
              id: "daily-overview",
              name: window.PortalI18n.t("每日概览"),
              layout: homeSplit("vertical", [homeStack(["agent-accounts"]), homeStack(["scheduled-triggered"])], [1, 1]),
              hidden: [...resourceTabs, "usage-attribution"],
            },
          },
        },
        { id: "overview", name: window.PortalI18n.t("概览"), layout: homeMainLayout },
        { id: "vertical", name: window.PortalI18n.t("从上到下"), layout: homeVerticalLayout },
        {
          id: "accounts-usage",
          name: window.PortalI18n.t("账号与用量"),
          layout: homeStack(["agent-status"]),
          hidden: ["get-me-aligned", "my-pulse-publish"],
          workbenches: {
            "home-agent-status": {
              id: "accounts-usage",
              name: window.PortalI18n.t("账号与用量"),
              layout: agentStatusAccountsUsageLayout,
              hidden: [...resourceTabs, "scheduled-triggered"],
            },
          },
        },
        { id: "tabs", name: window.PortalI18n.t("标签组"), layout: homeStack(["get-me-aligned", "my-pulse-publish", "agent-status"]) },
      ].map(preset => ({ ...preset, hidden: [...(preset.hidden || []), "dialogue-display"] })),
      defaultPreset: "accounts-usage",
      mobilePrimaryPanelId: "get-me-aligned",
    },
  ],
});

const homeController = window.PortalHomeComponents.create({
  id: "home",
  root: "#homeRoot",
  context: {},
  ready: context => context.currentUserReady.catch(() => {}),
  tree: homeComponentTree,
});

window.PortalHome = Object.freeze({
  mount() {
    if (homeController.snapshot().mounted) return;
    homeWorkbench.mount();
    if (new URLSearchParams(window.location.search).get("home_component") === "dialogue-display") {
      window.PortalWorkbench.get("home").focusPanel("dialogue-display");
    }
    // An explicit deep link is an open request, even if the saved layout hides
    // its host. Ordinary visits never expand panels as a side effect of loading.
    for (const panel of window.PortalHomeComponents.panels().filter(item => item.requested)) {
      window.PortalWorkbench.get("home").focusPanel(panel.group);
      window.PortalWorkbench.get(HOME_GROUP_WORKBENCHES[panel.group]).focusPanel(panel.id);
    }
    if (homeRoute.scheduledTriggeredId) {
      window.PortalWorkbench.get("home").focusPanel("agent-status");
      window.PortalWorkbench.get("home-agent-status").focusPanel("scheduled-triggered");
    }
    homeController.mount();
  },
  destroy() {
    homeController.destroy();
    homeWorkbench.destroy();
  },
  snapshot: () => Object.freeze({
    ...homeController.snapshot(),
    ...homeWorkbench.snapshot(),
  }),
  tree: homeComponentTree,
});

setScheduledTriggeredTarget(homeRoute.scheduledTriggeredId);
window.PortalHome.mount();
// BFCache retains this document and its component instances. Only a final
// unload disposes them; restoring the cached page must not clear view history.
window.addEventListener("pagehide", event => {
  if (!event.persisted) window.PortalHome.destroy();
});
window.addEventListener("pageshow", event => {
  if (event.persisted) window.PortalHome.mount();
});

})();
