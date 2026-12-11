export async function mount(container) {
  const t = text => window.PortalI18n.t(text);
  let destroyed = false, pending = false, timer = null, stoppingSelf = false, pollingBlocked = false;
  const controller = new AbortController();
  container.innerHTML = window.PortalI18n.html`
    <section class="settingsSection">
      <header><div><h2>Portal 实例</h2>
        <p>管理本机登记的实例。关闭实例会停止它的服务，保留数据和账号。</p></div>
        <button class="portalButton" type="button" data-instance-refresh>刷新实例</button>
      </header>
      <p data-instance-message role="status" aria-live="polite"></p>
      <div data-instance-list></div>
    </section>
    <details class="settingsSection" data-instance-operations>
      <summary>Portal 运维</summary>
      <div data-instance-operations-body></div>
    </details>`;
  const list = container.querySelector("[data-instance-list]");
  const message = container.querySelector("[data-instance-message]");
  const reload = container.querySelector("[data-instance-refresh]");
  const labels = {running: "运行中", stopped: "已关闭", partial: "部分服务运行中", unavailable: "无法读取实例"};
  const busy = record => ["queued", "running"].includes(record?.status);

  async function request(body) {
    const result = await window.PortalInstructionClient.execute(
      body ? "SubmitPortalInstanceAction" : "ListPortalInstances", body || {},
      {signal: controller.signal, timeoutMs: 0},
    );
    return result.administration;
  }
  const element = (tag, text, parent) => {
    const node = document.createElement(tag);
    node.textContent = text;
    parent.append(node);
    return node;
  };
  function render(items) {
    list.replaceChildren();
    if (!items.length) element("p", t("本机尚无登记的实例。"), list);
    for (const item of items) {
      const card = document.createElement("section");
      card.className = "managementInstanceCard";
      list.append(card);
      element("h3", item.name, card);
      element("p", [t(labels[item.status] || item.status), item.current ? t("当前实例") : ""].filter(Boolean).join(" · "), card);
      if (item.error) element("p", item.error, card);
      if (item.stopped_services?.length) element("p", `${t("未运行的服务：")}${item.stopped_services.join(", ")}`, card);
      if (item.start_blocker) element("p", t(item.start_blocker), card);
      if (item.operation?.status === "failed") element("p", item.operation.error || t("实例操作失败"), card);
      if (busy(item.operation)) element("p", t(item.operation.action === "start" ? "正在启动…" : "正在关闭…"), card);
      const links = element("div", "", card);
      links.className = "managementInstanceLinks";
      for (const url of item.urls || []) {
        // The server derives IP addresses from interfaces, never from Host headers.
        const link = element("a", url, links);
        link.href = url; link.target = "_blank"; link.rel = "noopener";
      }
      if (item.local_only && item.urls?.length) element("p", t("此实例目前仅允许服务器本机访问。"), card);
      const actions = element("div", "", card);
      actions.className = "accessActions";
      for (const action of ["start", "stop"]) {
        const button = element("button", t(action === "start" ? "启动实例" : "关闭实例"), actions);
        button.type = "button"; button.className = "portalButton";
        button.disabled = pending || !item[`can_${action}`] || stoppingSelf;
        button.addEventListener("click", () => change(item, action));
      }
    }
  }
  const visible = () => !document.hidden && container.isConnected && !container.closest('[hidden]');
  function scheduleRefresh(delay) {
    clearTimeout(timer); timer = null;
    if (!destroyed && !stoppingSelf && !pollingBlocked && visible()) timer = setTimeout(() => refresh(true), delay);
  }
  async function refresh(automatic = false) {
    if (destroyed || pending || stoppingSelf) return;
    if (automatic === true && (pollingBlocked || !visible())) return;
    if (automatic !== true) pollingBlocked = false;
    clearTimeout(timer);
    pending = true; reload.disabled = true;
    try {
      const value = await request();
      if (destroyed) return;
      pending = false;
      if (value.status === "loading" || value.status === "unavailable") {
        list.replaceChildren();
        message.textContent = value.status === "loading" ? t("正在读取实例表…") : t(value.error || "无法读取实例");
      } else {
        render(value.instances);
        message.textContent = "";
      }
      // Refresh state while the page is open, including changes made by the CLI.
      scheduleRefresh(5000);
    } catch (error) {
      if (!destroyed) { pollingBlocked = [401, 403, 404].includes(Number(error.status)); message.textContent = error.message; }
    } finally { pending = false; reload.disabled = false; }
  }
  async function change(item, action) {
    if (pending || destroyed || stoppingSelf) return;
    pending = true;
    clearTimeout(timer);
    let failed = false;
    try {
      if (action === "stop" && !(await window.PortalUI.confirm({
        title: t("关闭实例"), message: item.current
          ? t("这会关闭当前页面所在的实例，连接将断开。可从另一个运行实例或服务器命令行再次启动。")
          : `${t("关闭实例")} ${item.name}？`,
        confirmLabel: t("关闭实例"), tone: "danger"
      }))) return;
      list.querySelectorAll("button").forEach(button => { button.disabled = true; });
      reload.disabled = true;
      await request({name: item.name, action});
      if (action === "stop" && item.current) {
        stoppingSelf = true;
        message.textContent = t("关闭请求已提交，当前连接即将断开。可使用其他运行实例的地址继续管理。");
        return;
      }
    } catch (error) {
      if (!destroyed) {
        failed = true;
        pollingBlocked = [401, 403, 404].includes(Number(error.status));
        message.textContent = error.message;
      }
    } finally {
      pending = false;
      if (!stoppingSelf && !destroyed) { reload.disabled = false; scheduleRefresh(failed ? 5000 : 500); }
    }
  }
  reload.addEventListener("click", refresh);
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) { clearTimeout(timer); timer = null; }
    else void refresh(true);
  }, {signal: controller.signal});
  const operationsPanel = container.querySelector("[data-instance-operations]");
  const operationsBody = container.querySelector("[data-instance-operations-body]");
  let operations, loadingOperations = false;
  operationsPanel.addEventListener("toggle", async () => {
    if (!operationsPanel.open || operations || loadingOperations || destroyed) return;
    loadingOperations = true;
    try {
      const {mountOperations} = await import("/static/portal_management_operations.js");
      if (destroyed) return;
      operationsBody.textContent = "";
      operations = mountOperations(operationsBody, controller.signal);
    } catch (error) {
      if (!destroyed) operationsBody.textContent = error.message;
    } finally {
      loadingOperations = false;
    }
  }, {signal: controller.signal});
  if (visible()) await refresh();
  return {
    refresh, isBusy: () => pending || operations?.isBusy() === true, hasUnsavedChanges: () => false,
    destroy() { destroyed = true; clearTimeout(timer); controller.abort(); }
  };
}
