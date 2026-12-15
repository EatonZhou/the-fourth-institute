export default (() => {
  "use strict";

  const knowledgeTypes = new Set(window.PortalResourceRoutes.routes
    .filter(route => route.detail_kind === "knowledge").map(route => route.resource_type));
  const isKnowledge = address => knowledgeTypes.has(window.PortalResourceChips.resourceTypeFromAddress(address));
  const isArticle = address => /^article_[0-9a-f]{12}$/.test(address || "");
  const isResident = address => /^resident_[0-9a-f]{12}$/.test(address || "");
  const groups = {
    resident: { matches: isResident, title: "Residents", empty: "暂无内容" },
    knowledge: { matches: isKnowledge, title: "Knowledge", empty: "暂无知识收藏。在知识条目或其文件旁点击星标即可添加。" },
    article: { matches: isArticle, title: "收藏的 Article", empty: "暂无 Article 收藏。点击当前文章旁的星标即可添加。" },
  };
  const groupFor = root => groups[root.dataset.resourceFavorites] || groups.knowledge;
  const buttons = new Map(), lists = new Map(), pending = new Set();
  const text = value => window.PortalI18n.t(value);
  let items = [], loaded = false, loading = null, error = "", revision = 0, identity = 0;
  const channel = typeof BroadcastChannel === "function" ? new BroadcastChannel("portal-resource-favorites") : null;
  const node = (tag, className, value) => {
    const result = document.createElement(tag); result.className = className || "";
    if (value) result.textContent = value;
    return result;
  };
  const notifyError = error => window.PortalUI?.toast?.(error.message || String(error), "error");
  const contains = address => items.some(item => item.address === address);

  function syncButtons() {
    for (const [container, button] of buttons) {
      const address = container.dataset.resourceFavorite;
      const selected = contains(address);
      const label = container.hasAttribute("data-workspace-favorite")
        ? (selected ? "取消收藏" : "收藏")
        : selected ? "取消收藏此资源" : isArticle(address) ? "收藏此 Article" : "收藏此资源到 My Favorite";
      button.textContent = selected ? "★" : "☆";
      const type = container.hasAttribute("data-workspace-favorite")
        ? window.PortalResourceChips.resourceTypeFromAddress(address) : "";
      const scope = { lineage: "Lineage", resident: "Resident" }[type];
      const description = scope ? `${text(label)} · ${scope}` : text(label);
      button.title = description; button.setAttribute("aria-label", description);
      button.setAttribute("aria-pressed", String(selected));
      button.disabled = pending.has(address) || (!loaded && !!loading);
    }
  }

  let retryTimer = 0, needsRecovery = false, refreshAgain = false;
  function rejected(failure) {
    const status = Number(failure?.status || failure?.http_status || 0);
    return (status >= 400 && status < 500 && ![408, 429].includes(status))
      || /forbidden|permission|unauthenticated|not_found|invalid_arguments/.test(failure?.code);
  }
  function transient(failure) {
    const status = Number(failure?.status || failure?.http_status || 0);
    if (rejected(failure)) return false;
    return failure?.retryable || failure?.code === "instruction.owner_unavailable" || [408, 429].includes(status) || status >= 500
      || (!status && (failure instanceof TypeError || failure?.name === "TimeoutError"));
  }

  function refresh(attempt = 0) {
    if (loading) return loading;
    refreshAgain = false;
    window.clearTimeout(retryTimer);
    const current = ++revision;
    const recover = () => {
      needsRecovery = true;
      const delay = [600, 1800][attempt];
      if (delay && !document.hidden) retryTimer = window.setTimeout(() => {
        if (current === revision && !document.hidden && (buttons.size || lists.size)) void refresh(attempt + 1);
      }, delay);
    };
    loading = window.PortalInstructionClient.execute("ListResourceFavorites").then(payload => {
      if (current !== revision) return false;
      // A missing or partial response cannot confirm an empty collection or a removal.
      if (!Array.isArray(payload?.items) || payload.items.some(item => typeof item?.address !== "string" || !item.address)) {
        throw Object.assign(new Error(text("读取失败")), { retryable: true });
      }
      items = payload.items; loaded = true; error = ""; needsRecovery = false;
      if (items.some(item => item.status === "unavailable")) recover();
      return true;
    }).catch(failure => {
      if (current !== revision) return false;
      error = failure.message || String(failure);
      needsRecovery = false;
      if (transient(failure)) recover();
      else { items = []; loaded = false; }
      return false;
    }).finally(() => {
      if (current !== revision) return;
      loading = null; render();
      if (refreshAgain && (buttons.size || lists.size)) void refresh();
    });
    syncButtons();
    return loading;
  }

  async function set(address, favorite) {
    if (pending.has(address)) return;
    pending.add(address); syncButtons();
    const owner = identity;
    try {
      const result = await window.PortalInstructionClient.execute("SetResourceFavorite", { address, favorite }, { idempotencyKey: window.PortalUIPrimitives.randomUUID() });
      if (owner !== identity) return;
      // Invalidate earlier list reads; only server-committed state is shown.
      revision++; loading = null;
      if (!favorite) items = items.filter(item => item.address !== result.address);
      else if (!contains(result.address)) items.push({ address: result.address, status: "available" });
      render(); channel?.postMessage("changed");
      window.dispatchEvent(new CustomEvent("portal:resource-favorite-changed", { detail: result }));
      await refresh();
    } catch (failure) {
      if (owner !== identity) return;
      if ((!transient(failure) && failure?.commit_state !== "unknown")
          || failure?.commit_state === "not_committed" || rejected(failure)) throw failure;
      // A lost response may follow a committed change. Read after this attempt;
      // a request already in flight could describe the earlier state.
      revision++; loading = null;
      const confirmed = await refresh();
      if (owner !== identity) return;
      if (!confirmed || contains(address) !== favorite) throw failure;
      channel?.postMessage("changed");
      window.dispatchEvent(new CustomEvent("portal:resource-favorite-changed", { detail: { address, favorite } }));
    } finally {
      if (owner === identity) { pending.delete(address); syncButtons(); }
    }
  }

  function mountButton(container, address = container.dataset.resourceFavorite) {
    if (container.dataset.resourceFavorite !== address) container.dataset.resourceFavorite = address;
    container.hidden = !(isKnowledge(address) || isArticle(address)
      || (isResident(address) && container.closest('[data-resource-favorites="resident"]'))
      || (container.hasAttribute("data-workspace-favorite") && window.PortalResourceChips.isRootId(address)));
    if (container.hidden) {
      removeButton(container); container.replaceChildren();
      return () => removeButton(container);
    }
    if (buttons.has(container)) { syncButtons(); return () => removeButton(container); }
    const button = node("button", "portalButton is-icon is-quiet resourceFavoriteButton");
    button.type = "button";
    button.addEventListener("click", async event => {
      event.preventDefault(); event.stopPropagation();
      const owner = identity;
      const target = container.dataset.resourceFavorite;
      try {
        if (!loaded) { await refresh(); if (!loaded) throw new Error(error); }
        if (owner !== identity || target !== container.dataset.resourceFavorite || !container.isConnected) return;
        await set(target, !contains(target));
      } catch (error) { notifyError(error); }
    });
    // Keep a search result selected while using its star.
    button.addEventListener("pointerdown", event => event.stopPropagation());
    container.replaceChildren(button); buttons.set(container, button);
    if (!loaded) void refresh();
    syncButtons();
    return () => removeButton(container);
  }
  function removeButton(container) { buttons.delete(container); }

  async function open(address) {
    const owner = identity;
    const reference = await window.PortalInstructionClient.execute("GetResourceReference", { address });
    if (owner !== identity) return;
    if (window.PortalResourceChips?.resourceSupportsPreview(address)
      && await window.PortalPreview?.request({ resourceAddress: address, title: reference.title, source: "resource", mode: "new-tab" })) return;
    if (owner !== identity) return;
    if (!reference.url) throw new Error(text("此资源没有可打开的页面"));
    const destination = new URL(reference.url, window.location.href);
    if (isResident(address)) destination.searchParams.set("open_chat", "1");
    window.location.assign(destination.href);
  }

  function renderList(root, body) {
    const group = groupFor(root);
    const favorites = items.filter(item => {
      if (!group.matches(item.address)) return false;
      if (group !== groups.resident) return true;
      const deletion = window.PortalResidentService?.deletionState?.(item.address);
      return !deletion?.deletion_pending && !deletion?.deleted;
    });
    const count = root.querySelector("[data-resource-favorite-count]");
    count.textContent = String(favorites.length);
    count.hidden = !favorites.length;
    body.replaceChildren();
    if (error || !favorites.length) {
      const hint = node("div", "residentEmpty", error || text(loading ? "正在加载收藏…" : group.empty));
      body.append(hint);
      if (error) {
        const retry = node("button", "portalButton is-quiet", text("重试"));
        retry.type = "button"; retry.onclick = () => void refresh(); body.append(retry);
      }
      if (!favorites.length) return;
    }
    for (const item of favorites) {
      const row = node("div", "portalNavRow resourceFavoriteRow");
      if (group === groups.resident) {
        row.dataset.favoriteResident = item.address;
        row.classList.toggle("is-active", root.dataset.activeResident === item.address);
      }
      const button = node("button", "portalNavRowMain resourceFavoriteOpen"); button.type = "button";
      const title = item.title || item.address;
      const status = item.status === "denied" ? text("无访问权限") : item.status === "missing" ? text("资源不存在")
        : item.status === "unavailable" ? text("暂时无法确认状态") : "";
      button.append(node("span", "portalNavRowLabel resourceFavoriteTitle", status ? `${status} · ${title}` : title));
      const resourceType = item.resource_type || window.PortalResourceChips?.resourceTypeFromAddress?.(item.address);
      const meta = [resourceType, item.project || item.project_id, status].filter(Boolean).join(" · ");
      button.title = [title, meta, item.address].filter(Boolean).join("\n");
      button.disabled = !!status;
      button.addEventListener("click", () => {
        if (group === groups.resident) {
          const request = { entry: { surface: "lineage", url: `/lineage?resident=${item.address}&open_chat=1` }, handled: false };
          window.dispatchEvent(new CustomEvent("portal:agent-conversation-open", { detail: request }));
          if (request.handled) return;
        }
        open(item.address).catch(notifyError);
      });
      const star = node("span"); star.dataset.resourceFavorite = item.address;
      row.append(button, star); body.append(row);
    }
  }
  function mountList(root) {
    if (lists.has(root)) return;
    const section = node("details", "residentSection favoriteDisclosure portalNavSection resourceFavorites"); section.open = true;
    const summary = node("summary", "residentGroupHead portalNavSectionHead");
    summary.append(node("span", "residentGroupName portalNavSectionLabel", text(groupFor(root).title)));
    const count = node("span", "portalNavSectionCount"); count.dataset.resourceFavoriteCount = "";
    summary.append(count);
    const body = node("div", "residentGroupBody portalNavSectionBody"); section.append(summary, body); root.replaceChildren(section);
    lists.set(root, body); renderList(root, body); void refresh();
  }
  function render() { syncButtons(); for (const [root, body] of lists) renderList(root, body); }
  const enhancer = window.PortalUIPrimitives.registerEnhancer;
  enhancer({ id: "resource-favorite-buttons", selector: "[data-resource-favorite]", attributes: ["data-resource-favorite"], enhance: mountButton, remove: removeButton });
  enhancer({ id: "resource-favorite-lists", selector: "[data-resource-favorites]", enhance: mountList, remove: root => lists.delete(root) });
  const reload = () => { if (buttons.size || lists.size) void refresh(); };
  function invalidate() {
    // A read started before this change may return a valid but obsolete snapshot.
    if (loading) refreshAgain = true;
    else reload();
  }
  channel?.addEventListener("message", invalidate);
  window.addEventListener("focus", reload);
  window.addEventListener("portal:history-restored", reload);
  window.addEventListener("portal:events-ready", event => {
    if (event.detail?.reconnected || event.detail?.snapshot_required || needsRecovery) invalidate();
  });
  const resume = () => { if (!document.hidden && needsRecovery) reload(); };
  window.addEventListener("online", resume);
  document.addEventListener("visibilitychange", resume);
  window.addEventListener("portal:user-navigation-changed", invalidate);
  window.addEventListener("portal:paper-favorite-changed", () => { channel?.postMessage("changed"); invalidate(); });
  function resetAccess() {
    window.clearTimeout(retryTimer);
    refreshAgain = needsRecovery = false;
    identity++; revision++; loading = null; loaded = false; items = []; error = ""; pending.clear(); render(); reload();
  }
  window.addEventListener("portal:identity-changed", resetAccess);
  window.addEventListener("portal:permissions-changed", resetAccess);
  document.addEventListener("click", event => { if (event.target.closest("#favoriteRefreshBtn")) reload(); });
  return Object.freeze({ mountButton, refresh, set, open });
})();
