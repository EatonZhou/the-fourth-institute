import PortalResidentAvatar from "./portal_resident_avatar.mjs";
export default window.PortalUserAvatar ??= (() => {
  "use strict";
  // A read avatar stays current this long before a newly bound node asks again.
  const FRESH_MS = 300000;
  // A failed read is retried on these delays, so one restart or dropped request
  // never leaves a message showing its letter for the rest of the page's life.
  const RETRY_MS = [3000, 10000, 30000, 60000];

  function markup(avatar, {label = window.PortalI18n.t("User"), size = 34} = {}) {
    const escape = window.PortalUIPrimitives.escapeHtml;
    const pixels = Number.isFinite(size) ? Math.max(16, Math.min(136, size)) : 34;
    if (avatar?.kind === "upload" && typeof avatar.url === "string" && avatar.url.startsWith("/api/account/avatar/image?")) {
      return window.PortalI18n.html`<img src="${escape(avatar.url)}" alt="${escape(label)}" width="${pixels}" height="${pixels}" style="object-fit:cover;border-radius:8px" />`;
    }
    return PortalResidentAvatar.markup(avatar, {label, size: pixels});
  }

  function initial(label) {
    return Array.from(String(label || ""))[0]?.toUpperCase() || "?";
  }

  // principal -> {at, promise, avatar}; `avatar` is the last avatar read, kept
  // while a newer read is pending or failed so a re-render never falls back to
  // the letter.  `null` means the principal has no avatar to show.
  let portraits = new Map();
  let viewer = window.PortalIdentity?.username?.() || window.__PORTAL_IDENTITY_BOOTSTRAP__?.username || "";
  const MAX_BATCH = 100;

  function readPortraits(principals, cache = portraits) {
    const entries = new Map();
    const unread = [];
    function read(ids) {
      const single = ids.length === 1;
      const args = single ? {id: ids[0]} : {ids};
      const result = window.PortalInstructionClient.execute("GetDisplayAvatar", {kind: "principal", include_title: false, ...args});
      ids.forEach((id, index) => {
        const entry = {at: Date.now(), avatar: cache.get(id)?.avatar};
        entry.promise = result.then(response => {
          if (!single && (!Array.isArray(response?.items) || response.items.length !== ids.length || !response.items[index])) {
            throw new Error("Missing avatar result");
          }
          entry.avatar = (single ? response : response.items[index])?.avatar || null;
          entry.settled = true;
          return entry.avatar;
        }).catch(error => {
          if (single && (error?.status === 400 || error?.status === 404)) {
            entry.settled = true;
            entry.avatar = null;
            return null;
          }
          entry.at = 0;
          throw error;
        });
        entries.set(id, entry);
        cache.set(id, entry);
        if (cache.size > 200) cache.delete(cache.keys().next().value);
      });
    }
    for (const id of principals) {
      const cached = cache.get(id);
      if (cached && Date.now() - cached.at < FRESH_MS) entries.set(id, cached);
      else if (cached?.at === 0) read([id]); // Recover each failed slot with its original single-item semantics.
      else unread.push(id);
    }
    for (let start = 0; start < unread.length; start += MAX_BATCH) read(unread.slice(start, start + MAX_BATCH));
    return entries;
  }

  // Directory refreshes request fresh portraits without modifying Chat's
  // cache or inheriting its failed-slot retries.
  async function readMany(principals) {
    const entries = readPortraits(new Set(principals), new Map());
    return new Map(await Promise.all(Array.from(entries, async ([id, entry]) =>
      [id, await entry.promise.catch(() => null)])));
  }

  function sameAvatar(left, right) {
    return JSON.stringify(left ?? null) === JSON.stringify(right ?? null);
  }

  // The complete message-header avatar.  With a known avatar this is exactly
  // what bind() leaves in the page, so re-rendering a message keeps its node.
  function messageAvatarHtml(principal, label) {
    const escape = window.PortalUIPrimitives.escapeHtml;
    const name = label || principal;
    const head = `<span class="portalUserAvatar messageAuthorAvatar" data-message-avatar-principal="${escape(principal)}" data-message-avatar-label="${escape(label)}" aria-hidden="true"`;
    const avatar = portraits.get(principal)?.avatar;
    if (!avatar) return `${head}>${escape(initial(name))}</span>`;
    return `${head} data-message-avatar-applied="${escape(principal)}">${markup(avatar, {label: name, size: 24})}</span>`;
  }

  const pending = new WeakMap();
  let retryTimer = 0;
  let retryStep = 0;

  function scheduleRetry() {
    if (retryTimer) return;
    const delay = RETRY_MS[Math.min(retryStep, RETRY_MS.length - 1)];
    retryStep += 1;
    retryTimer = window.setTimeout(() => {
      retryTimer = 0;
      bind(document);
    }, delay);
  }

  function showInitial(node, principal) {
    node.textContent = initial(node.dataset.messageAvatarLabel || principal);
    delete node.dataset.messageAvatarApplied;
  }

  function apply(node, principal, avatar) {
    if (!node.isConnected || node.dataset.messageAvatarPrincipal !== principal) return;
    if (!avatar) {
      showInitial(node, principal);
      return;
    }
    node.innerHTML = markup(avatar, {label: node.dataset.messageAvatarLabel || principal, size: 24});
    node.dataset.messageAvatarApplied = principal;
    const image = node.querySelector("img");
    if (!image) retryStep = 0;
    image?.addEventListener("load", () => { retryStep = 0; }, {once: true});
    const owner = portraits;
    image?.addEventListener("error", () => {
      if (portraits !== owner || !node.contains(image)) return;
      if (node.dataset.messageAvatarPrincipal !== principal) return;
      showInitial(node, principal);
      const entry = portraits.get(principal);
      if (entry) entry.at = 0;
      scheduleRetry();
    }, {once: true});
  }

  function bind(root) {
    const nodes = Array.from(root?.querySelectorAll?.("[data-message-avatar-principal]") || []);
    const owner = portraits;
    const entries = readPortraits(new Set(nodes.map(node => node.dataset.messageAvatarPrincipal).filter(Boolean)));
    nodes.forEach(node => {
      const principal = node.dataset.messageAvatarPrincipal;
      if (!principal) return;
      const entry = entries.get(principal);
      const fresh = entry && Date.now() - entry.at < FRESH_MS && entry.settled;
      if (fresh && node.dataset.messageAvatarApplied === principal) return;
      const request = entry.promise;
      if (pending.get(node) === request) return;
      pending.set(node, request);
      const shown = node.dataset.messageAvatarApplied === principal ? entry?.avatar : undefined;
      request.then(avatar => {
        if (portraits !== owner || pending.get(node) !== request) return;
        pending.delete(node);
        if (portraits.has(principal) && portraits.get(principal).promise !== request) return;
        if (shown !== undefined && sameAvatar(shown, avatar)) return;
        apply(node, principal, avatar);
      }, () => {
        if (portraits !== owner || pending.get(node) !== request) return;
        pending.delete(node);
        if (portraits.has(principal) && portraits.get(principal).promise !== request) return;
        scheduleRetry();
      });
    });
  }

  window.addEventListener("portal:identity-changed", event => {
    const next = event.detail?.identity?.username || "";
    if (next === viewer) return;
    viewer = next;
    portraits = new Map();
    window.clearTimeout(retryTimer);
    retryTimer = retryStep = 0;
    document.querySelectorAll("[data-message-avatar-principal]").forEach(node => showInitial(node, node.dataset.messageAvatarPrincipal));
    bind(document);
  });
  window.addEventListener("portal:user-avatar-changed", event => {
    const {username, avatar} = event.detail || {};
    if (!username) return;
    portraits.set(username, {settled: true, at: Date.now(), promise: Promise.resolve(avatar || null), avatar: avatar || null});
    document.querySelectorAll("[data-message-avatar-principal]").forEach(node => {
      if (node.dataset.messageAvatarPrincipal === username) delete node.dataset.messageAvatarApplied;
    });
    bind(document);
  });
  return Object.freeze({markup, bind, messageAvatarHtml, readMany});
})();
