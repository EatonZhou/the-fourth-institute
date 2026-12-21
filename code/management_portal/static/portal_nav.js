(function () {
  "use strict";

  if (window.PortalNav) return;

  // The installed features' entries come with the page (web.navigation, frontend_manifest.py):
  // with an order they join the main entries, with a section that entry's secondary menu.
  const FEATURE_NAVIGATION = window.PortalI18n.definition(
    Array.isArray(window.__PORTAL_FRONTEND__?.navigation) ? window.__PORTAL_FRONTEND__.navigation : [],
  ).map(item => ({ id: String(item?.id || ""), label: String(item?.label || ""), href: String(item?.href || ""),
    order: Number(item?.order) || 0, section: String(item?.section || "") })).filter(item => item.id && item.label && item.href);
  const ITEMS = [
    { id: "resource", label: window.PortalI18n.t("Resource"), href: "/resource/knowledge", order: 10 },
    { id: "lineage", label: window.PortalI18n.t("Society"), href: "/lineage", order: 30 },
    { id: "workbenches", label: window.PortalI18n.t("Workbenches"), href: "/workbenches", order: 60 },
    { id: "development", label: window.PortalI18n.t("Portal 开发投影"), href: "/development", builtin: true, order: 70 },
    ...FEATURE_NAVIGATION.filter(item => !item.section).map(({ id, label, href, order }) => ({ id, label, href, order })),
  ].sort((left, right) => left.order - right.order);
  const SECONDARY_NAV_POPOVER_ID = "portalSecondaryNavPopover";
  // A section can cover several types or have a display name distinct from its type.
  const RESOURCE_SECTION_LABELS = {knowledge: "Knowledge", skill: "Skill", repo: "Repo"};
  function resourceSectionItems(types) {
    const sections = new Map();
    const language = window.PortalI18n.locale() === "en" ? "en" : "zh";
    for (const type of types) {
      const id = type.catalog_section;
      if (!id || type.enabled === false || type.installed === false || (type.state && type.state !== "enabled")) continue;
      const order = Number(type.catalog_order) || 0;
      if (sections.has(id) && sections.get(id).order <= order) continue;
      const label = RESOURCE_SECTION_LABELS[id] ? window.PortalI18n.t(RESOURCE_SECTION_LABELS[id])
        : type.title?.[language] || id;
      sections.set(id, {id, label, order, href: `/resource/${encodeURIComponent(id)}`});
    }
    for (const item of FEATURE_NAVIGATION) {
      if (item.section !== "resource" || sections.has(item.id)) continue;
      sections.set(item.id, {...item, order: item.order || Number.MAX_SAFE_INTEGER});
    }
    return [...sections.values()].sort((a, b) => a.order - b.order || a.id.localeCompare(b.id))
      .map(({id, label, href}) => ({id, label, href}));
  }
  const secondaryNavs = new Map([
    ["resource", {
      label: window.PortalI18n.t("Resource sections"),
      items: resourceSectionItems(window.__PORTAL_FRONTEND__?.resource_sections || []),
    }],
  ]);
  const DEPLOYMENT_PREFERENCE_PATH = "/__portal_router/preference";
  const NAV_STATE_PAGE = "portal-nav";
  const USER_SETTINGS_EVENT = "portal:user-settings-changed";
  let pagePathsPromise;

  function pageError(code, message) {
    return Object.assign(new Error(message), { code: `portal.${code}` });
  }

  async function pageTarget(value) {
    if (typeof value !== "string" || !value || value.length > 4096 || /[\s\\\u0000-\u001f\u007f]/.test(value)
        || value.startsWith("//") || !(/^(?:https?:\/\/|\/(?!\/))/.test(value))) {
      throw pageError("page_url", "体验入口必须是当前 Portal 的页面地址");
    }
    let target;
    try { target = new URL(value, location.origin); }
    catch { throw pageError("page_url", "体验入口地址无效"); }
    // Reject ambiguous path encodings before URL normalizes dot segments.
    const rawPath = value.replace(/^https?:\/\/[^/]+/, "").split(/[?#]/, 1)[0];
    if (target.origin !== location.origin || target.username || target.password
        || /%|(?:^|\/)\.{1,2}(?:\/|$)/.test(rawPath)) {
      throw pageError("page_url", "体验入口必须是当前 Portal 的已登记页面");
    }
    if (!pagePathsPromise) {
      pagePathsPromise = window.PortalInstructionClient.execute("ListNavigationPages", {}, {redirect: "error", detectLoginRedirect: false}).then(data => {
        if (!Array.isArray(data?.paths) || !data.paths.every(path => typeof path === "string" && path.startsWith("/"))) {
          throw pageError("page_unavailable", "页面导航目录无效");
        }
        return new Set(data.paths);
      }).catch(error => {
        pagePathsPromise = null;
        throw pageError("page_unavailable", error.status ? "页面导航目录读取失败" : error.message);
      });
    }
    if (!(await pagePathsPromise).has(target.pathname)) throw pageError("page_url", "体验入口不是已登记的 Portal 页面");
    return target;
  }

  async function openPage(value, { handleCurrent } = {}) {
    const target = await pageTarget(value);
    const url = target.pathname + target.search + target.hash;
    // A page owns its mounted view state. false means a layout refusal, never
    // permission to fall through to a destructive full-document navigation.
    const local = handleCurrent ? await handleCurrent(target) : null;
    if (local !== null) return { opened: local === true, mode: "local", url };
    // Give iframe callers a chance to receive their reply before unloading.
    setTimeout(() => location.assign(url), 0);
    return { opened: true, mode: "page", url };
  }
  const DEFAULT_USER_SETTINGS = {
    appearance: { motion: "system", language: "auto" },
  };
  let currentIdentity = window.PortalIdentity?.peek?.() || {};
  let currentUsername = String(currentIdentity.username || "").trim();
  let currentItemOrder = readPersistedItemOrder(currentUsername);
  let currentUserPreferences = normalizeUserPreferences({appearance: window.__PORTAL_INITIAL_APPEARANCE__});
  let currentPortalDeployments = [];
  let navOrderInteracted = false;
  let identityEffectsPromise = null;
  let secondaryPopover = null;
  let secondaryTrigger = null;
  let secondaryModuleId = "";
  let secondaryOpenTimer = 0;
  let secondaryCloseTimer = 0;
  let secondaryOverlayController = null;
  let accountPanelRuntime = null;
  let accountPanelRequest = 0;
  const userMenuPopovers = new WeakMap();

  function esc(value) {
    return window.PortalUIPrimitives.escapeHtml(value);
  }

  function activeIdFor(root) {
    const workbench = ITEMS.find(item => (item.projection || item.builtin) && (secondaryItemIsCurrent(item)
      || (item.workbenchId && location.pathname === "/workbenches/view" && new URLSearchParams(location.search).get("id") === item.workbenchId)));
    if (workbench) return workbench.id;
    return String(root?.dataset?.portalNavActive || "").trim();
  }

  function normalizeSecondaryNav(moduleId, definition = {}) {
    const cleanModuleId = String(moduleId || "").trim();
    const items = (Array.isArray(definition.items) ? definition.items : [])
      .map(item => ({
        id: String(item?.id || "").trim(),
        label: String(item?.label || "").trim(),
        href: String(item?.href || "").trim(),
      }))
      .filter(item => item.id && item.label && item.href);
    if (!cleanModuleId || !items.length) return null;
    return {
      label: String(definition.label || `${cleanModuleId} navigation`).trim(),
      items,
    };
  }

  function secondaryNav(moduleId) {
    return normalizeSecondaryNav(moduleId, secondaryNavs.get(String(moduleId || "").trim()));
  }

  function secondaryItems(moduleId) {
    if (moduleId === "resource") ensureResourceTypes();
    return secondaryNav(moduleId)?.items.map(item => ({ ...item })) || [];
  }

  function clearSecondaryTimers() {
    window.clearTimeout(secondaryOpenTimer);
    window.clearTimeout(secondaryCloseTimer);
    secondaryOpenTimer = 0;
    secondaryCloseTimer = 0;
  }

  function ensureSecondaryPopover() {
    if (secondaryPopover?.isConnected) return secondaryPopover;
    secondaryPopover = document.createElement("div");
    secondaryPopover.id = SECONDARY_NAV_POPOVER_ID;
    secondaryPopover.className = "portalSecondaryNavPopover";
    secondaryPopover.hidden = true;
    secondaryOverlayController = window.PortalOverlay.register(secondaryPopover, {
      kind: "popover",
      closeOnEscape: true,
      onRequestClose: event => closeSecondaryNav({
        restoreFocus: event instanceof KeyboardEvent && event.key === "Escape",
      }),
    });
    secondaryPopover.addEventListener("mouseenter", () => {
      window.clearTimeout(secondaryCloseTimer);
      secondaryCloseTimer = 0;
    });
    secondaryPopover.addEventListener("mouseleave", scheduleSecondaryClose);
    secondaryPopover.addEventListener("focusin", () => {
      window.clearTimeout(secondaryCloseTimer);
      secondaryCloseTimer = 0;
    });
    secondaryPopover.addEventListener("focusout", () => {
      window.setTimeout(() => {
        if (
          secondaryPopover?.contains(document.activeElement)
          || secondaryTrigger === document.activeElement
        ) return;
        closeSecondaryNav();
      }, 0);
    });
    secondaryPopover.addEventListener("click", event => {
      if (event.target.closest(".portalSecondaryNavItem")) closeSecondaryNav();
    });
    document.body.appendChild(secondaryPopover);
    return secondaryPopover;
  }

  function secondaryItemIsCurrent(item) {
    const current = new URL(window.location.href);
    const target = new URL(item.href, window.location.origin);
    if (current.pathname.replace(/\/+$/, "") !== target.pathname.replace(/\/+$/, "")) return false;
    return [...target.searchParams].every(([key, value]) => current.searchParams.get(key) === value);
  }

  function secondaryMarkup(moduleId, definition) {
    return window.PortalI18n.html`
      <nav class="portalSecondaryNav" aria-label="${esc(definition.label)}" data-portal-secondary-nav="${esc(moduleId)}">
        ${definition.items.map(item => {
          const active = secondaryItemIsCurrent(item);
          return window.PortalI18n.html`<a
            class="portalSecondaryNavItem${active ? " active" : ""}"
            href="${esc(item.href)}"
            data-portal-secondary-item="${esc(item.id)}"
            ${active ? 'aria-current="page"' : ""}
          >${esc(item.label)}</a>`;
        }).join("")}
      </nav>`;
  }

  function positionSecondaryPopover() {
    if (!secondaryTrigger || !secondaryPopover || secondaryPopover.hidden) return;
    window.PortalOverlay.positionAnchored(secondaryTrigger, secondaryPopover, {
      placement: "bottom-start",
      margin: 12,
      gap: 9,
    });
  }

  function closeSecondaryNav({ restoreFocus = false } = {}) {
    clearSecondaryTimers();
    const previousTrigger = secondaryTrigger;
    if (previousTrigger) previousTrigger.setAttribute("aria-expanded", "false");
    secondaryTrigger = null;
    secondaryModuleId = "";
    if (secondaryPopover) {
      secondaryOverlayController?.deactivate();
      secondaryPopover.hidden = true;
      secondaryPopover.innerHTML = "";
      secondaryPopover.style.visibility = "";
    }
    if (restoreFocus && previousTrigger) {
      previousTrigger.dataset.portalSecondaryRestoringFocus = "1";
      previousTrigger.focus({ preventScroll: true });
      delete previousTrigger.dataset.portalSecondaryRestoringFocus;
    }
  }

  function openSecondaryNav(trigger, moduleId) {
    if (moduleId === "resource") ensureResourceTypes();
    const definition = secondaryNav(moduleId);
    if (!trigger || !definition) return;
    if (trigger.classList.contains("active")) {
      closeSecondaryNav();
      return;
    }
    clearSecondaryTimers();
    if (secondaryTrigger && secondaryTrigger !== trigger) {
      secondaryTrigger.setAttribute("aria-expanded", "false");
    }
    secondaryTrigger = trigger;
    secondaryModuleId = moduleId;
    const popover = ensureSecondaryPopover();
    popover.innerHTML = secondaryMarkup(moduleId, definition);
    // Focus can open this menu between pointerdown and pointerup. Keep its
    // measurable box out of hit testing until it is anchored below the link;
    // a flex host otherwise places a new fixed popover over the header.
    popover.style.visibility = "hidden";
    popover.hidden = false;
    secondaryOverlayController?.activate();
    trigger.setAttribute("aria-expanded", "true");
    positionSecondaryPopover();
    popover.style.visibility = "";
  }

  function scheduleSecondaryOpen(trigger, moduleId) {
    window.clearTimeout(secondaryCloseTimer);
    secondaryCloseTimer = 0;
    if (secondaryTrigger === trigger && !secondaryPopover?.hidden) return;
    window.clearTimeout(secondaryOpenTimer);
    secondaryOpenTimer = window.setTimeout(() => openSecondaryNav(trigger, moduleId), 90);
  }

  function scheduleSecondaryClose() {
    window.clearTimeout(secondaryOpenTimer);
    secondaryOpenTimer = 0;
    window.clearTimeout(secondaryCloseTimer);
    secondaryCloseTimer = window.setTimeout(() => closeSecondaryNav(), 180);
  }

  function readPersistedItemOrder(username) {
    const value = String(username || "").trim();
    if (!value) return ITEMS.map(item => item.id);
    const saved = window.PortalState?.read?.(NAV_STATE_PAGE, value, {}) || {};
    return normalizedItemOrder(saved.itemOrder);
  }

  function loadIdentity() {
    if (!identityEffectsPromise) {
      identityEffectsPromise = window.PortalIdentity.load()
        .then(data => {
          currentIdentity = data && typeof data === "object" ? data : {};
          const username = String(data?.username || "").trim();
          if (username) currentUsername = username;
          // Identity changes account-only state. Rebuilding navigation here replaces
          // already-focusable links and creates an avoidable click/accessibility race.
          // User-specific ordering is applied incrementally by hydrateItemOrder().
          return data;
        });
    }
    return identityEffectsPromise;
  }

  function normalizedItemOrder(value) {
    const defaults = ITEMS.map(item => item.id);
    const seen = new Set();
    const saved = Array.isArray(value) ? value : [];
    return [...saved, ...defaults]
      .map(item => String(item || "").trim())
      .map(item => item === "knowledge" ? "resource" : item)
      .filter(item => item && !seen.has(item) && seen.add(item));
  }

  function orderedItems() {
    const byId = new Map(ITEMS.map(item => [item.id, item]));
    return normalizedItemOrder(currentItemOrder)
      .map(id => byId.get(id))
      .filter(item => item && (!item.builtin || item.workbenchId));
  }

  function render(root) {
    if (!root) return;
    const activeId = activeIdFor(root);
    const links = new Map(navLinks(root).map(link => [link.dataset.moduleLink, link]));
    const items = orderedItems();
    // Catalog/category reads can settle between pointerdown and pointerup.
    // Keep each entry and label mounted, including their focus and native click.
    items.forEach(item => {
      let link = links.get(item.id);
      if (!link) {
        link = document.createElement("a");
        link.className = "portalModuleLink";
        link.dataset.moduleLink = item.id;
        const label = document.createElement("span");
        label.className = "portalModuleLinkLabel";
        link.appendChild(label);
        root.appendChild(link);
      }
      links.delete(item.id);
      link.dataset.portalPath = item.href;
      link.setAttribute("href", item.href);
      link.draggable = true;
      const active = item.id === activeId;
      link.classList.toggle("active", active);
      if (active) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
      const label = link.querySelector(".portalModuleLinkLabel");
      if (label.textContent !== item.label) label.textContent = item.label;
      if (secondaryNav(item.id)) {
        link.dataset.portalSecondaryTrigger = item.id;
        link.setAttribute("aria-haspopup", "true");
        link.setAttribute("aria-controls", SECONDARY_NAV_POPOVER_ID);
        link.setAttribute("aria-expanded", String(secondaryTrigger === link && !secondaryPopover?.hidden));
      } else {
        if (secondaryTrigger === link) closeSecondaryNav();
        delete link.dataset.portalSecondaryTrigger;
        ["aria-haspopup", "aria-controls", "aria-expanded"].forEach(name => link.removeAttribute(name));
      }
    });
    links.forEach(link => {
      if (secondaryTrigger === link) closeSecondaryNav();
      link.remove();
    });
    applyItemOrder(root, items.map(item => item.id));
    bindNavScrolling(root);
    bindNavOrdering(root);
    bindSecondaryNav(root);
  }

  function navLinks(root) {
    return Array.from(root?.querySelectorAll?.(":scope > .portalModuleLink[data-module-link]") || []);
  }

  function revealNavLink(root, link) {
    if (!link || link.parentElement !== root) return;
    const viewport = root.getBoundingClientRect();
    const bounds = link.getBoundingClientRect();
    const offset = bounds.left < viewport.left
      ? bounds.left - viewport.left
      : Math.max(0, bounds.right - viewport.right);
    root.scrollLeft += offset;
  }

  const navScrollLinks = new WeakSet();
  function bindNavScrolling(root) {
    bindNavOverflow(root);
    navLinks(root).forEach(link => {
      if (navScrollLinks.has(link)) return;
      navScrollLinks.add(link);
      link.addEventListener("focus", () => {
        requestAnimationFrame(() => {
          if (document.activeElement !== link) return;
          revealNavLink(root, link);
        });
      });
    });
  }

  const navOverflowBindings = new WeakMap();
  // The initial scheduled measurement covers ready fonts. Subscribe once for
  // later loads without forcing layout or retaining a detached header.
  document.fonts?.addEventListener?.("loadingdone", () => {
    document.querySelectorAll("[data-portal-nav]").forEach(root => navOverflowBindings.get(root)?.update());
  });
  function navLinkLabelBounds(link) {
    return link.querySelector(":scope > .portalModuleLinkLabel")?.getBoundingClientRect()
      || link.getBoundingClientRect();
  }

  function clippedNavLinks(root) {
    const left = root.getBoundingClientRect().left + root.clientLeft;
    const right = left + root.clientWidth;
    return navLinks(root).filter(link => {
      const bounds = navLinkLabelBounds(link);
      return bounds.width > 0 && (bounds.left < left - 1 || bounds.right > right + 1);
    });
  }

  function bindNavOverflow(root) {
    const existing = navOverflowBindings.get(root);
    if (existing) { existing.update(); return; }
    const button = document.createElement("button");
    button.type = "button";
    button.className = "portalNavOverflowToggle";
    button.textContent = window.PortalI18n.t("更多");
    button.setAttribute("aria-label", window.PortalI18n.t("更多导航"));
    button.setAttribute("aria-haspopup", "true");
    button.setAttribute("aria-expanded", "false");
    button.setAttribute("aria-controls", SECONDARY_NAV_POPOVER_ID);
    button.dataset.portalSecondaryTrigger = "portal-overflow";
    button.hidden = true;
    root.after(button);
    let renderedItems = "";
    const refreshMenu = (open = false) => {
      if (!open && secondaryTrigger !== button) return;
      const definition = {
        label: window.PortalI18n.t("被裁切的导航入口"),
        items: clippedNavLinks(root).map(link => ({
          id: link.dataset.moduleLink, label: link.textContent.trim(), href: link.getAttribute("href"),
        })),
      };
      if (!definition.items.length) {
        if (secondaryTrigger === button) closeSecondaryNav();
        return;
      }
      const signature = JSON.stringify(definition.items);
      if (open || signature !== renderedItems) {
        const focusedId = secondaryPopover?.contains(document.activeElement)
          ? document.activeElement.dataset.portalSecondaryItem : null;
        secondaryNavs.set("portal-overflow", definition);
        openSecondaryNav(button, "portal-overflow");
        renderedItems = signature;
        if (focusedId) {
          const target = Array.from(secondaryPopover.querySelectorAll(".portalSecondaryNavItem"))
            .find(item => item.dataset.portalSecondaryItem === focusedId);
          (target || button).focus({ preventScroll: true });
        }
      } else positionSecondaryPopover();
    };
    button.addEventListener("click", () => {
      if (secondaryTrigger === button && !secondaryPopover?.hidden) closeSecondaryNav();
      else refreshMenu(true);
    });
    button.addEventListener("keydown", event => {
      if (event.key !== "ArrowDown") return;
      event.preventDefault();
      refreshMenu(true);
      secondaryPopover?.querySelector(".portalSecondaryNavItem")?.focus({ preventScroll: true });
    });
    let pending = false;
    const update = () => {
      if (pending) return;
      pending = true;
      requestAnimationFrame(() => {
        pending = false;
        button.hidden = clippedNavLinks(root).length === 0;
        revealNavLink(root, document.activeElement);
        if (button.hidden && secondaryTrigger === button) {
          closeSecondaryNav();
        } else refreshMenu();
      });
    };
    const observer = new ResizeObserver(update);
    observer.observe(root);
    const mutations = new MutationObserver(update);
    mutations.observe(root, { childList: true, subtree: true, characterData: true });
    root.addEventListener("scroll", update, { passive: true });
    navOverflowBindings.set(root, { observer, mutations, update });
    update();
  }

  function applyItemOrder(root, value) {
    if (!root) return;
    const focused = root.contains(document.activeElement) ? document.activeElement : null;
    const links = new Map(navLinks(root).map(link => [String(link.dataset.moduleLink || ""), link]));
    let position = root.firstElementChild;
    normalizedItemOrder(value).forEach(id => {
      const link = links.get(id);
      if (!link) return;
      // Even moving a focused node to its existing position can discard focus.
      if (link !== position) root.insertBefore(link, position);
      position = link.nextElementSibling;
    });
    if (focused?.isConnected && document.activeElement !== focused) focused.focus({ preventScroll: true });
  }

  function syncMountedNavOrder(value) {
    currentItemOrder = normalizedItemOrder(value);
    document.querySelectorAll("[data-portal-nav]").forEach(root => applyItemOrder(root, currentItemOrder));
  }

  async function persistItemOrder() {
    const identity = currentUsername ? { username: currentUsername } : await loadIdentity();
    const username = String(identity?.username || "").trim();
    if (!username) return;
    currentUsername = username;
    window.PortalState?.write?.(NAV_STATE_PAGE, username, { itemOrder: currentItemOrder });
  }

  async function hydrateItemOrder() {
    const identity = await loadIdentity();
    const username = String(identity?.username || "").trim();
    if (!username) return;
    currentUsername = username;
    if (navOrderInteracted) {
      await persistItemOrder();
      return;
    }
    const saved = window.PortalState?.read?.(NAV_STATE_PAGE, username, {}) || {};
    syncMountedNavOrder(saved.itemOrder);
  }

  const navOrderingRoots = new WeakSet();
  function bindNavOrdering(root) {
    if (navOrderingRoots.has(root)) return;
    navOrderingRoots.add(root);
    let draggedLink = null;
    let dropTarget = null;
    let dropAfter = false;
    let suppressClickUntil = 0;

    const clearDropTarget = () => {
      navLinks(root).forEach(link => link.classList.remove("portalNavDropBefore", "portalNavDropAfter"));
      dropTarget = null;
      dropAfter = false;
    };

    const eventLink = event => {
      const link = event.target.closest?.(".portalModuleLink[data-module-link]");
      return link?.parentElement === root ? link : null;
    };
    root.addEventListener("click", event => {
      if (!eventLink(event)) return;
      if (performance.now() >= suppressClickUntil) return;
      event.preventDefault();
      event.stopImmediatePropagation();
    }, true);
    root.addEventListener("dragstart", event => {
      const link = eventLink(event);
      if (!link) return;
      draggedLink = link;
      link.classList.add("portalNavDragging");
      link.setAttribute("aria-grabbed", "true");
      if (event.dataTransfer) {
        event.dataTransfer.effectAllowed = "move";
        event.dataTransfer.setData(window.PortalCompatibility.identifier("nav_transfer"), link.dataset.moduleLink || "");
        event.dataTransfer.setData("text/plain", link.textContent || "");
      }
    });
    root.addEventListener("dragover", event => {
      const link = eventLink(event);
      if (!link) return;
      if (draggedLink?.parentElement !== root || draggedLink === link) return;
      event.preventDefault();
      if (event.dataTransfer) event.dataTransfer.dropEffect = "move";
      const rect = link.getBoundingClientRect();
      const after = event.clientX >= rect.left + rect.width / 2;
      if (dropTarget === link && dropAfter === after) return;
      clearDropTarget();
      dropTarget = link;
      dropAfter = after;
      link.classList.add(after ? "portalNavDropAfter" : "portalNavDropBefore");
    });
    root.addEventListener("dragleave", event => {
      const link = eventLink(event);
      if (!link) return;
      if (event.relatedTarget instanceof Node && link.contains(event.relatedTarget)) return;
      if (dropTarget === link) clearDropTarget();
    });
    root.addEventListener("drop", event => {
      if (draggedLink?.parentElement !== root || dropTarget?.parentElement !== root) return;
      event.preventDefault();
      const reference = dropAfter ? dropTarget.nextElementSibling : dropTarget;
      root.insertBefore(draggedLink, reference);
      currentItemOrder = navLinks(root).map(item => String(item.dataset.moduleLink || "")).filter(Boolean);
      navOrderInteracted = true;
      suppressClickUntil = performance.now() + 250;
      document.querySelectorAll("[data-portal-nav]").forEach(other => {
        if (other !== root) applyItemOrder(other, currentItemOrder);
      });
      persistItemOrder();
      clearDropTarget();
    });
    root.addEventListener("dragend", event => {
      const link = eventLink(event);
      if (!link) return;
      link.classList.remove("portalNavDragging");
      link.removeAttribute("aria-grabbed");
      draggedLink = null;
      clearDropTarget();
    });
  }

  const secondaryNavLinks = new WeakSet();
  function bindSecondaryNav(root) {
    navLinks(root).forEach(link => {
      if (secondaryNavLinks.has(link)) return;
      secondaryNavLinks.add(link);
      const moduleId = () => String(link.dataset.portalSecondaryTrigger || "").trim();
      link.addEventListener("mouseenter", () => {
        if (moduleId() === "resource") ensureResourceTypes();
        if (moduleId()) scheduleSecondaryOpen(link, moduleId());
        else scheduleSecondaryClose();
      });
      link.addEventListener("mouseleave", scheduleSecondaryClose);
      link.addEventListener("focus", () => {
        if (link.dataset.portalSecondaryRestoringFocus === "1") return;
        if (moduleId()) openSecondaryNav(link, moduleId());
        else closeSecondaryNav();
      });
      link.addEventListener("blur", () => {
        window.setTimeout(() => {
          if (secondaryPopover?.contains(document.activeElement)) return;
          scheduleSecondaryClose();
        }, 0);
      });
      link.addEventListener("keydown", event => {
        if (event.key !== "ArrowDown" || !moduleId()) return;
        event.preventDefault();
        openSecondaryNav(link, moduleId());
        secondaryPopover?.querySelector(".portalSecondaryNavItem")?.focus({ preventScroll: true });
      });
    });
  }

  function userInitial(username) {
    return Array.from(String(username || "?").trim())[0]?.toUpperCase() || "?";
  }

  function normalizeUserPreferences(value = {}) {
    const source = value && typeof value === "object" ? value : {};
    const appearance = source.appearance && typeof source.appearance === "object"
      ? source.appearance
      : {};
    const motion = ["system", "full", "reduced"].includes(appearance.motion)
      ? appearance.motion
      : DEFAULT_USER_SETTINGS.appearance.motion;
    return {
      appearance: { motion, language: window.PortalI18n.normalize(appearance.language),
        auto_colors: window.PortalTheme.normalizeAutoColors(appearance.auto_colors) },
    };
  }

  function mergeUserPreferences(current, patch) {
    const next = normalizeUserPreferences(current);
    const preferences = patch && typeof patch === "object" ? patch : {};
    const appearance = preferences.appearance && typeof preferences.appearance === "object"
      ? preferences.appearance
      : {};
    if ("language" in appearance) next.appearance.language = window.PortalI18n.normalize(appearance.language);
    if ("auto_colors" in appearance) {
      next.appearance.auto_colors = window.PortalTheme.normalizeAutoColors({ ...next.appearance.auto_colors, ...appearance.auto_colors });
    }
    if ("motion" in appearance) {
      next.appearance.motion = ["system", "full", "reduced"].includes(appearance.motion)
        ? appearance.motion
        : DEFAULT_USER_SETTINGS.appearance.motion;
    }
    return next;
  }

  function userPreferences() {
    return normalizeUserPreferences(currentUserPreferences);
  }

  function publishUserPreferences() {
    window.dispatchEvent(new CustomEvent(USER_SETTINGS_EVENT, {
      detail: { preferences: userPreferences() },
    }));
  }

  async function saveUserPreferences(menu, patch) {
    const previous = userPreferences();
    currentUserPreferences = mergeUserPreferences(currentUserPreferences, patch);
    publishUserPreferences();
    try {
      const preferences = await window.PortalIdentity.savePreferences(
        patch,
        { immediate: true },
      );
      currentUserPreferences = normalizeUserPreferences(preferences || currentUserPreferences);
      publishUserPreferences();
      return userPreferences();
    } catch (error) {
      currentUserPreferences = previous;
      publishUserPreferences();
      throw error;
    }
  }

  function deploymentLabel(deployment) {
    const normalized = String(deployment || "").toLowerCase();
    const registered = currentPortalDeployments.find(item => item.id === normalized);
    if (registered) return registered.label;
    if (normalized === "dev") return "Dev";
    if (normalized === "release") return "Release";
    return "Portal";
  }

  function normalizePortalDeployments(route = null) {
    const source = Array.isArray(route?.deployments) && route.deployments.length
      ? route.deployments
      : [];
    const seen = new Set();
    return source.map(item => ({
      id: String(item?.id || "").trim().toLowerCase(),
      label: String(item?.label || item?.id || "").trim(),
      kind: String(item?.kind || "exploration").trim().toLowerCase(),
      buildId: String(item?.build_id || "").trim(),
    })).filter(item => {
      if (!item.id || !item.label || seen.has(item.id)) return false;
      seen.add(item.id);
      return true;
    });
  }

  function userMenuPopover(menu) {
    return userMenuPopovers.get(menu)?.element
      || menu?.querySelector("[data-portal-user-popover]")
      || null;
  }

  function userMenuQueryAll(menu, selector) {
    if (!menu) return [];
    const nodes = Array.from(menu.querySelectorAll(selector));
    const popover = userMenuPopover(menu);
    if (!popover || menu.contains(popover)) return nodes;
    if (popover.matches(selector)) nodes.push(popover);
    nodes.push(...popover.querySelectorAll(selector));
    return nodes;
  }

  function userMenuQuery(menu, selector) {
    return userMenuQueryAll(menu, selector)[0] || null;
  }

  function renderPortalDeploymentButtons(menu, route, selectedDeployment) {
    const selector = userMenuQuery(menu, "[data-portal-version-selector]");
    if (!selector) return;
    currentPortalDeployments = normalizePortalDeployments(route);
    selector.innerHTML = currentPortalDeployments.map(item => window.PortalI18n.html`
      <button
        type="button"
        data-portal-deployment="${esc(item.id)}"
        data-portal-deployment-kind="${esc(item.kind)}"
        aria-pressed="${item.id === selectedDeployment ? "true" : "false"}"
      >${esc(item.label)}</button>`).join("");
    selector.querySelectorAll("[data-portal-deployment]").forEach(button => {
      button.addEventListener("click", () => {
        switchPortalDeployment(menu, button.dataset.portalDeployment || "");
      });
    });
  }

  function closeUserMenu(menu) {
    if (!menu) return;
    const controller = userMenuPopovers.get(menu);
    if (controller) {
      controller.close();
      return;
    }
    const trigger = userMenuQuery(menu, "[data-portal-user-trigger]");
    const popover = userMenuPopover(menu);
    trigger?.setAttribute("aria-expanded", "false");
    if (popover) popover.hidden = true;
  }

  function openUserMenu(menu) {
    if (!menu) return;
    document.querySelectorAll("[data-portal-user-menu]").forEach(other => {
      if (other !== menu) closeUserMenu(other);
    });
    userMenuPopovers.get(menu)?.open();
    // Fetch the Menu card's styles while the account menu is open, so Menu opens at full size at once.
    void ensureAccountPanelStyles("settings").catch(() => {});
  }

  function ensureAccountPanelStyles(kind) {
    const paths = ["/static/portal_resident_menu.css", "/static/settings.css"];
    if (kind === "management") paths.push("/static/portal_management.css");
    return Promise.all(paths.map(path => loadNavigationStyle(path)));
  }

  let backpackOpenSequence = 0;

  function loadNavigationStyle(path) {
    return window.PortalUIPrimitives.loadAsset(path);
  }

  async function loadDetailSurfaceAssets() {
    return (await import("/static/portal_detail_navigation.mjs")).default;
  }

  async function loadPrincipalDetails() {
    await Promise.all([
      loadDetailSurfaceAssets(),
      loadNavigationStyle("/static/principal_backpack.css"),
      loadNavigationStyle("/static/portal_resident_avatar.css"),
    ]);
    return (await import("/static/principal_backpack.mjs")).default;
  }

  async function mountPrincipalDetails({ container, principalId }) {
    const backpack = await loadPrincipalDetails();
    if (!container.isConnected) return null;
    container.replaceChildren();
    return backpack.mount({ container, principalId });
  }

  async function mountPermissionManagement({ container, principalId, view = "entries" }) {
    if (!["entries", "schemes"].includes(view)) throw new TypeError("Unknown permission management view");
    const backpack = await loadPrincipalDetails();
    if (!container.isConnected) return null;
    if (view === "schemes") {
      const [, { default: schemes }] = await Promise.all([
        loadNavigationStyle("/static/portal_permission_schemes.css"),
        import("/static/portal_permission_schemes.mjs"),
      ]);
      if (!container.isConnected) return null;
      container.replaceChildren();
      return schemes.mount({ container });
    }
    container.replaceChildren();
    return backpack.mount({ container, principalId, mode: "management", managementView: view });
  }

  async function openPermissionManagement({ principalId, view = "entries", accountId, createAccount = false, createApi = false } = {}) {
    backpackOpenSequence += 1;
    return openAccountPanel("management", document.querySelector("[data-portal-user-menu]"), { principalId, view, accountId, createAccount, createApi });
  }

  async function removeFamily(options = {}) {
    let menu;
    try {
      menu = (await import("/static/portal_resident_menu.mjs")).default;
    } catch (error) {
      window.PortalUI.toast(window.PortalI18n.text`无法加载 Family 操作：${error.message || error}`, "error");
      throw error;
    }
    return menu.removeFamily(options);
  }

  let residentMenuAssets = null;
  let residentMenuModule;

  function loadResidentMenu() {
    residentMenuAssets ||= Promise.all([
      loadDetailSurfaceAssets(),
      loadNavigationStyle("/static/portal_resident_menu.css"),
      // Resolve the menu graph in parallel with the page-level services.
      import("/static/portal_resident_menu_host.mjs"),
      import("/static/portal_resident_menu.mjs").then(module => { residentMenuModule = module.default; }),
    ]).catch(error => {
      residentMenuAssets = null;
      throw error;
    });
    return residentMenuAssets;
  }

  let pendingResidentMenu;

  async function openResidentMenu(options = {}) {
    pendingResidentMenu?.abort();
    const request = new AbortController();
    pendingResidentMenu = request;
    let frame;
    const discard = () => {
      if (!frame) return;
      const {modal, dialog, hooks} = frame;
      frame = null;
      hooks.onClose = null;
      dialog.close({force: true});
      dialog.destroy();
      modal.remove();
    };
    const cancelColdOpen = event => {
      if (event.key === "Escape") request.abort();
    };
    try {
      request.signal.addEventListener("abort", discard, {once: true});
      document.addEventListener("keydown", cancelColdOpen);
      const residentId = options.residentId || options.principalId || options.node?.resident_id;
      let shell;
      if (residentId && !options.group && (!options.tab || options.tab === "identity") &&
          !document.getElementById("nodeSettingsModal")) {
        // Put the visible frame ahead of the editor graph on slow connections.
        shell = Promise.all([
          import("/static/portal_resident_menu_frame.mjs"),
          import("/static/portal_detail_surface.mjs"),
          window.PortalOverlay || import("/static/portal_overlay.js"),
          window.PortalUI?.createDialogController || import("/static/portal_ui.js"),
          loadNavigationStyle("/static/portal_resident_menu.css"),
        ]).then(([{default: layout}]) => {
          if (request.signal.aborted || document.getElementById("nodeSettingsModal")) return;
          frame = layout.create();
          frame.hooks.onClose = () => request.abort();
          frame.modal.querySelector(".nodeSettingsBody").inert = true;
          frame.modal.querySelector(".residentMenuIdentity").inert = true;
          const cached = window.PortalResidentProjection?.peek?.(residentId);
          const resident = options.node || cached?.resident;
          layout.fillIdentity(frame.modal, residentId, resident, options.lineage);
          const family = layout.isFamilyFacade(residentId, options.lineage, cached);
          if (family) {
            const panel = frame.modal.querySelector("#nodeMenuFamilySettings");
            layout.fillFamily(panel);
            panel.hidden = false;
          }
          frame.modal.querySelector("#removeNodeBtn").hidden = !resident || Boolean(family);
          frame.dialog.open();
        });
      }
      await Promise.all([loadResidentMenu(), shell]);
      document.removeEventListener("keydown", cancelColdOpen);
      if (request.signal.aborted) return null;
      const opening = residentMenuModule.open(options, request.signal, frame);
      frame = null; // The menu now owns the same dialog, including its close handler.
      return await opening;
    } catch (error) {
      if (!request.signal.aborted) window.PortalUI.toast(error.message || window.PortalI18n.t("无法打开 Resident Menu"), "error");
      request.abort();
      return null;
    } finally {
      discard();
      request.signal.removeEventListener("abort", discard);
      document.removeEventListener("keydown", cancelColdOpen);
      if (pendingResidentMenu === request) pendingResidentMenu = null;
    }
  }

  // Project and Lineage Menus: openScopeMenu({kind: "project"|"lineage", id, ...}).
  async function openScopeMenu(options = {}) {
    try {
      const [, , { default: scopeMenu }] = await Promise.all([
        loadDetailSurfaceAssets(),
        loadNavigationStyle("/static/portal_resident_menu.css"),
        import("/static/portal_scope_menu.mjs"),
      ]);
      return await scopeMenu.open(options);
    } catch (error) {
      window.PortalUI.toast(error.message || window.PortalI18n.t("无法打开 Menu"), "error");
      return null;
    }
  }

  async function openPrincipalBackpack(options = {}) {
    if (options.mode === "management") return openPermissionManagement(options);
    if (String(options.principalId || "").startsWith("resident_")) return openResidentMenu(options);
    const sequence = ++backpackOpenSequence;
    try {
      const backpack = await loadPrincipalDetails();
      if (sequence !== backpackOpenSequence) return null;
      return backpack.open(options);
    } catch (error) {
      const message = error.message || window.PortalI18n.t("无法打开 Menu");
      if (typeof window.PortalUI?.toast === "function") window.PortalUI.toast(message, "error");
      else window.alert(message);
      return null;
    }
  }

  function accountPanelDefinition(kind) {
    return kind === "management"
      ? { title: window.PortalI18n.t("Portal Management"), load: () => import("/static/portal_management.mjs") }
      : { title: window.PortalI18n.t("Menu"), load: () => import("/static/settings.mjs") };
  }

  async function loadAccountPanelModule(kind) {
    return (await accountPanelDefinition(kind).load()).default;
  }

  function ensureAccountPanelRuntime(detailSurface) {
    if (accountPanelRuntime?.overlay?.isConnected) return accountPanelRuntime;
    const host = document.createElement("div");
    host.innerHTML = detailSurface.menu.frame({
      titleId: "portalAccountPanelTitle", overlayClass: "portalAccountOverlay",
      overlayAttributes: 'data-portal-account-overlay="1"', surfaceClass: "portalAccountSurface",
      surfaceAttributes: "data-portal-account-surface", headerClass: "portalAccountHeader", bodyClass: "portalAccountBody",
      titleAttributes: "data-portal-account-title", closeAttributes: "data-portal-account-close",
      headerExtras: '<p data-portal-account-subtitle hidden></p>',
      body: "",
    });
    const overlay = host.firstElementChild;
    overlay.querySelector("[data-portal-detail-body]").dataset.portalAccountBody = "";
    document.body.appendChild(overlay);
    window.PortalUIPrimitives.mountIcons(overlay);
    const runtime = {
      overlay,
      surface: overlay.querySelector("[data-portal-account-surface]"),
      title: overlay.querySelector("[data-portal-account-title]"),
      subtitle: overlay.querySelector("[data-portal-account-subtitle]"),
      body: overlay.querySelector("[data-portal-account-body]"),
      controller: null,
      instance: null,
      transition: false,
    };
    runtime.controller = window.PortalUI.createDialogController({
      modal: overlay,
      backdropClose: true,
      escapeClose: true,
      initialFocus: runtime.surface,
      beforeClose: () => {
        if (runtime.body.querySelector("dialog[open]")) return false;
        const request = accountPanelRequest;
        void leaveAccountPanel(runtime).then(allowed => {
          if (allowed && request === accountPanelRequest) runtime.controller.close({ force: true });
        });
        return false;
      },
      onClose: () => {
        accountPanelRequest += 1;
        runtime.instance?.destroy?.();
        runtime.instance = null;
        runtime.body.replaceChildren();
        runtime.surface.classList.remove("is-management");
      },
    });
    overlay.querySelector("[data-portal-account-close]").addEventListener("click", () => runtime.controller.close());
    accountPanelRuntime = runtime;
    return runtime;
  }

  async function leaveAccountPanel(runtime) {
    if (runtime.transition || runtime.instance?.isBusy?.()) return false;
    const request = accountPanelRequest;
    runtime.transition = true;
    try {
      if (runtime.instance?.hasUnsavedChanges?.() && !await window.PortalUI.confirm({
        title: window.PortalI18n.t("放弃未保存的修改？"), message: window.PortalI18n.t("关闭 Menu 将丢失尚未保存的修改。"),
        confirmLabel: window.PortalI18n.t("放弃修改"), tone: "danger",
      })) return false;
      return request === accountPanelRequest && !runtime.instance?.isBusy?.();
    } finally {
      runtime.transition = false;
    }
  }

  async function openAccountPanel(kind, menu, options = {}) {
    const cleanKind = kind === "management" ? "management" : "settings";
    const definition = accountPanelDefinition(cleanKind);
    const returnTarget = userMenuQuery(menu, "[data-portal-user-trigger]");
    closeUserMenu(menu);
    returnTarget?.focus?.({ preventScroll: true });

    const detailSurface = await loadDetailSurfaceAssets();
    const runtime = ensureAccountPanelRuntime(detailSurface);
    if (runtime.controller.isOpen() && !await leaveAccountPanel(runtime)) return;
    runtime.instance?.destroy?.();
    runtime.instance = null;
    const request = ++accountPanelRequest;
    runtime.title.textContent = definition.title;
    // The User Menu shows its owner in the identity row, so only management keeps a subtitle.
    runtime.subtitle.hidden = cleanKind !== "management";
    runtime.subtitle.textContent = cleanKind === "management" ? window.PortalI18n.t("Portal administration") : "";
    runtime.surface.classList.toggle("is-management", cleanKind === "management");
    try {
      const [me, module] = await Promise.all([
        loadIdentity(),
        Promise.all([ensureAccountPanelStyles(cleanKind), loadAccountPanelModule(cleanKind)]).then(([, loaded]) => loaded),
      ]);
      if (request !== accountPanelRequest) return;
      const username = String(me?.username || currentIdentity?.username || "").trim();
      if (cleanKind === "management") {
        runtime.subtitle.textContent = window.PortalI18n.text`Portal administration${username ? window.PortalI18n.text` for ${username}` : ""}`;
      }
      const host = document.createElement("div");
      runtime.body.replaceChildren(host);
      const instance = await module.mount(host, { ...options, me: me || currentIdentity, onLayoutReady() {
        if (request === accountPanelRequest) runtime.controller.open();
      } });
      if (request !== accountPanelRequest || !runtime.controller.isOpen()) {
        instance?.destroy?.();
        return;
      }
      runtime.instance = instance;
      return instance;
    } catch (error) {
      if (request !== accountPanelRequest) return;
      runtime.body.replaceChildren();
      const notice = document.createElement("div");
      notice.className = "settingsNotice error";
      notice.setAttribute("role", "alert");
      notice.textContent = error?.message || window.PortalI18n.text`Unable to load ${definition.title}.`;
      runtime.body.append(notice);
      runtime.controller.open();
    }
  }

  const userAvatarRequests = new WeakMap();

  async function renderUserAvatar(menu, username, avatar) {
    const request = (userAvatarRequests.get(menu) || 0) + 1;
    userAvatarRequests.set(menu, request);
    userMenuQueryAll(menu, "[data-portal-user-initial]").forEach(node => { node.textContent = userInitial(username); });
    if (!avatar) return;
    try {
      const [, { default: userAvatar }] = await Promise.all([
        loadNavigationStyle("/static/portal_resident_avatar.css"),
        import("/static/portal_user_avatar.mjs"),
      ]);
      if (userAvatarRequests.get(menu) !== request) return;
      userMenuQueryAll(menu, "[data-portal-user-initial]").forEach(node => {
        node.innerHTML = userAvatar.markup(avatar, { label: username, size: node.classList.contains("portalUserAvatarLarge") ? 40 : 32 });
      });
    } catch {}
  }

  window.addEventListener("portal:user-avatar-changed", event => {
    const { username, avatar } = event.detail || {};
    if (!username || username !== currentIdentity?.username) return;
    currentIdentity.avatar = avatar;
    document.querySelectorAll("[data-portal-user-menu]").forEach(menu => renderUserAvatar(menu, username, avatar));
  });

  const WELCOME_WINDOW_MS = 14 * 24 * 60 * 60 * 1000;
  const WELCOME_RETRY_MS = 60_000;
  let welcomeCard = null;
  let dismissedWelcome = null;

  // The card is a local hint. Save the account preference separately so that
  // a slow or failed write can never block dismissal or bring the hint back.
  async function syncWelcomeDismissal(username, createdAt) {
    const pending = { createdAt, retryAt: Date.now() + WELCOME_RETRY_MS };
    dismissedWelcome = { username, ...pending };
    window.PortalState.write(NAV_STATE_PAGE, username, { welcomeDismissal: pending });
    try {
      const saved = await window.PortalIdentity.savePreferences(
        { onboarding: { welcome_dismissed: true } },
        { immediate: true, keepalive: true },
      );
      if (saved?.onboarding?.welcome_dismissed === true) {
        dismissedWelcome = { username, createdAt };
        window.PortalState.write(NAV_STATE_PAGE, username, { welcomeDismissal: { createdAt } });
      }
    } catch {
      // A later identity load can retry this idempotent preference for the
      // same account. Do not start a poller or interrupt the page.
    }
  }

  // Follow the signed-in account, including history restores, independently of
  // the deployment chooser's slower request and its original identity snapshot.
  function renderWelcomeCallout(data = {}) {
    const username = String(data.username || "").trim();
    const createdAt = Date.parse(String(data.access?.created_at || ""));
    const dismissed = data.preferences?.onboarding?.welcome_dismissed === true;
    if (!username || dismissed || !Number.isFinite(createdAt) || Date.now() - createdAt > WELCOME_WINDOW_MS) {
      welcomeCard?.close();
      return;
    }
    const readDismissal = () => window.PortalState.read(NAV_STATE_PAGE, username, {}).welcomeDismissal;
    const local = readDismissal() || (dismissedWelcome?.username === username ? dismissedWelcome : null);
    if (local?.createdAt === createdAt) {
      welcomeCard?.close();
      if (local.retryAt <= Date.now()) void syncWelcomeDismissal(username, createdAt);
      return;
    }
    if (welcomeCard?.username === username && welcomeCard.createdAt === createdAt) return;
    welcomeCard?.close();
    const card = document.createElement("aside");
    card.className = "portalWelcomeCallout";
    card.dataset.portalWelcome = "";
    card.setAttribute("aria-labelledby", "portalWelcomeTitle");
    card.innerHTML = window.PortalI18n.html`
      <strong id="portalWelcomeTitle">${window.PortalI18n.t("欢迎加入 Portal")}</strong>
      <p>${window.PortalI18n.t("先和个人助手聊聊，或打开指引了解如何加入项目、组建团队。")}</p>
      <div class="portalWelcomeActions">
        <button class="portalButton is-primary is-compact" type="button" data-portal-welcome-assistant>${window.PortalI18n.t("打开个人助手")}</button>
        <a class="portalButton is-compact" href="/guide" target="_blank" rel="noopener" data-portal-welcome-open>${window.PortalI18n.t("新用户指引")}</a>
        <button class="portalButton is-compact" type="button" data-portal-welcome-dismiss>${window.PortalI18n.t("知道了")}</button>
      </div>
      <p role="status" data-portal-welcome-status hidden></p>`;
    const onStorage = () => {
      if (readDismissal()?.createdAt === createdAt) close();
    };
    const close = () => {
      window.removeEventListener("storage", onStorage);
      card.remove();
      welcomeCard = null;
    };
    welcomeCard = { username, createdAt, close };
    window.addEventListener("storage", onStorage);
    const dismiss = () => {
      if (!card.isConnected) return;
      close();
      void syncWelcomeDismissal(username, createdAt);
    };
    const assistant = card.querySelector("[data-portal-welcome-assistant]");
    const status = card.querySelector("[data-portal-welcome-status]");
    const current = () => card.isConnected && window.PortalIdentity.username() === username;
    assistant.hidden = window.top !== window;
    assistant.addEventListener("click", async () => {
      if (!current() || assistant.disabled) return;
      assistant.disabled = true;
      status.hidden = false;
      status.textContent = window.PortalI18n.t("正在读取个人助手…");
      try {
        const { default: inbox } = await loadAgentInbox();
        if (!current()) return;
        const opened = await inbox.openAssistant(username, current);
        if (!current()) return;
        if (opened) return dismiss();
        status.textContent = window.PortalI18n.t("个人助手还没准备好，请稍后重试。");
      } catch {
        if (current()) status.textContent = window.PortalI18n.t("暂时无法打开个人助手，请重试。");
      } finally {
        if (current()) {
          assistant.disabled = false;
          assistant.textContent = window.PortalI18n.t("重试个人助手");
        }
      }
    });
    card.querySelector("[data-portal-welcome-open]").addEventListener("click", dismiss);
    card.querySelector("[data-portal-welcome-dismiss]").addEventListener("click", dismiss);
    document.body.append(card);
  }

  function setUserMenuData(menu, data = {}, route = null) {
    const username = String(data.username || route?.username || "User").trim() || "User";
    const deployment = String(data.portal_deployment || route?.effective_deployment || "").toLowerCase();
    const buildId = String(data.build_id || "").trim();
    // The management page holds accounts and execution settings; show it to whoever may use either.
    const allows = data.access?.allows || {};
    const canManage = [
      "CreateUser", "GetExecutionSettings", "UpdateExecutionSettings",
      "ListResourceTypes", "ListProviders", "RegisterProviderAccount",
    ].some(name => allows[name] === true);
    if (data.preferences?.appearance) currentUserPreferences = normalizeUserPreferences(data.preferences);
    menu.dataset.portalDeployment = deployment;
    renderPortalDeploymentButtons(menu, route, deployment);
    userMenuQueryAll(menu, "[data-portal-user-name]").forEach(node => { node.textContent = username; });
    renderUserAvatar(menu, username, data.avatar);
    userMenuQueryAll(menu, "[data-portal-deployment-label]").forEach(node => { node.textContent = deploymentLabel(deployment); });
    const build = userMenuQuery(menu, "[data-portal-build-id]");
    if (build) {
      build.textContent = buildId && buildId !== "development" ? buildId : deploymentLabel(deployment);
      build.title = buildId || deploymentLabel(deployment);
    }
    userMenuQueryAll(menu, "[data-portal-deployment]").forEach(button => {
      const selected = button.dataset.portalDeployment === deployment;
      button.classList.toggle("selected", selected);
      button.setAttribute("aria-pressed", selected ? "true" : "false");
    });
    userMenuQueryAll(menu, "[data-portal-admin-link]").forEach(link => {
      link.hidden = !canManage;
    });
    userMenuQueryAll(menu, "[data-portal-deployment]").forEach(button => {
      button.disabled = false;
    });
    const note = userMenuQuery(menu, "[data-portal-version-note]");
    if (note) {
      note.hidden = !!route?.ok;
      note.textContent = route?.ok ? "" : String(route?.error || window.PortalI18n.t("Unable to load Portal versions."));
    }
    publishUserPreferences();
  }

  async function loadUserMenu(menu) {
    let data = await loadIdentity();
    let route = { ok: false, error: "Unable to load Portal versions." };
    try {
      const result = await window.PortalAPI.requestStatus(DEPLOYMENT_PREFERENCE_PATH, {
        method: "GET",
        cache: "no-store",
        detectLoginRedirect: false,
      });
      route = result.ok
        ? { ...result.data, ok: true }
        : {
            ok: false,
            error: String(result.data?.error || `Unable to load Portal versions (${result.status}).`),
          };
    } catch (error) {
      route = {
        ok: false,
        error: String(error?.message || "Unable to load Portal versions."),
      };
    }
    setUserMenuData(menu, data, route);
  }

  async function switchPortalDeployment(menu, deployment) {
    const available = new Set(
      userMenuQueryAll(menu, "[data-portal-deployment]")
        .map(button => String(button.dataset.portalDeployment || "")),
    );
    if (!menu || !available.has(deployment)) return;
    if (menu.dataset.portalDeployment === deployment) {
      closeUserMenu(menu);
      return;
    }
    const buttons = userMenuQueryAll(menu, "[data-portal-deployment]");
    const note = userMenuQuery(menu, "[data-portal-version-note]");
    buttons.forEach(button => { button.disabled = true; });
    menu.classList.add("switching");
    if (note) {
      note.hidden = false;
      note.textContent = window.PortalI18n.text`Switching to ${deploymentLabel(deployment)}...`;
    }
    try {
      await window.PortalAPI.post(
        DEPLOYMENT_PREFERENCE_PATH,
        { deployment },
        { detectLoginRedirect: false },
      );
      window.location.reload();
    } catch (error) {
      buttons.forEach(button => { button.disabled = false; });
      menu.classList.remove("switching");
      if (note) {
        note.hidden = false;
        note.textContent = error?.message || window.PortalI18n.t("Unable to switch Portal version.");
      }
    }
  }

  function renderUserMenu(root) {
    if (!root || root.dataset.portalUserMenuMounted === "1") return;
    root.dataset.portalUserMenuMounted = "1";
    const themePicker = root.querySelector(".portalThemePicker");
    root.innerHTML = window.PortalI18n.html`
      <div class="portalUserMenu" data-portal-user-menu>
        <button class="portalUserMenuTrigger" type="button" aria-haspopup="menu" aria-expanded="false" data-portal-user-trigger>
          <span class="portalUserAvatar" aria-hidden="true" data-portal-user-initial>?</span>
          <span class="portalUserMenuTriggerText">
            <span class="portalUsername" id="portalUsername" data-portal-user-name>User</span>
            <span class="portalUserMenuDeployment" data-portal-deployment-label>Portal</span>
          </span>
          <span class="portalUserMenuChevron" aria-hidden="true"></span>
        </button>
        <div class="portalUserMenuPopover" role="menu" data-portal-user-popover hidden>
          <div class="portalUserMenuHeader">
            <span class="portalUserAvatar portalUserAvatarLarge" aria-hidden="true" data-portal-user-initial>?</span>
            <span class="portalUserMenuAccount">
              <strong data-portal-user-name>User</strong>
              <span data-portal-build-id>Portal</span>
            </span>
          </div>
          <div class="portalUserMenuSection">
            <div class="portalUserMenuSectionTitle">Portal version</div>
            <div class="portalVersionSelector" aria-label="Portal version" data-portal-version-selector>
              <button type="button" data-portal-deployment="dev" aria-pressed="false" disabled>Dev</button>
              <button type="button" data-portal-deployment="release" aria-pressed="false" disabled>Release</button>
            </div>
            <div class="portalUserMenuNote" role="status" data-portal-version-note hidden></div>
          </div>
          <div class="portalUserMenuSection">${window.PortalI18n.picker()}</div>
          <div class="portalUserMenuFooter">
            <button type="button" role="menuitem" data-portal-account-panel="settings">Menu</button>
            <button type="button" role="menuitem" data-portal-account-panel="management" data-portal-admin-link hidden>Portal Management</button>
            <a role="menuitem" href="/guide" target="_blank" rel="noopener" data-portal-guide-link>${"Guide"}</a>
            <form method="post" action="/logout"><button type="submit" role="menuitem" data-portal-logout>Log out</button></form>
          </div>
        </div>
      </div>`;
    if (themePicker) root.appendChild(themePicker);
    const languageSelect = root.querySelector("[data-portal-language]");
    if (languageSelect) languageSelect.value = window.PortalI18n.preference();
    const menu = root.querySelector("[data-portal-user-menu]");
    root.appendChild(menu);
    const trigger = menu?.querySelector("[data-portal-user-trigger]");
    const popover = menu?.querySelector("[data-portal-user-popover]");
    if (menu && trigger && popover) {
      const preview = window.PortalUIPrimitives.bindMenuPreview(trigger, popover,
        () => openUserMenu(menu), () => closeUserMenu(menu));
      userMenuPopovers.set(menu, window.PortalOverlay.bindPopover({
        trigger,
        panel: popover,
        placement: "bottom-end",
        margin: 8,
        gap: 7,
        portal: true,
        onClose: preview.reset,
      }));
      trigger.addEventListener("click", event => {
        event.stopPropagation();
        preview.toggle();
      });
    }
    menu?.querySelectorAll("[data-portal-deployment]").forEach(button => {
      button.addEventListener("click", () => switchPortalDeployment(menu, button.dataset.portalDeployment || ""));
    });
    menu?.querySelectorAll("[data-portal-account-panel]").forEach(button => {
      button.addEventListener("click", () => openAccountPanel(button.dataset.portalAccountPanel || "settings", menu));
    });
    menu?.querySelector('form[action="/logout"]')?.addEventListener("submit", async event => {
      event.preventDefault();
      try {
        const response = await window.PortalAPI.raw("/logout", { method: "POST", detectLoginRedirect: false });
        await response.body?.cancel();
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        window.PortalIdentity.clear();
        window.location.assign("/login");
      } catch (error) { window.PortalUI.toast(error.message, "error"); }
    });
    loadUserMenu(menu).catch(error => window.PortalUI.toast(error.message, "error"));
  }

  function renderSiteHeader(root) {
    if (!root || root.dataset.portalSiteHeaderMounted === "1") return;
    const active = String(root.dataset.portalNavActive || "");
    const themePicker = root.querySelector(".portalThemePicker");
    root.dataset.portalSiteHeaderMounted = "1";
    root.innerHTML = window.PortalI18n.html`
      <div class="portalNavShell">
        <div class="portalNavTop">
          <div class="portalNavMain">
            <a class="portalBrand" data-portal-home="1" href="/" data-portal-site-name></a>
            <nav class="portalModuleNav" aria-label="Primary" data-portal-nav></nav>
          </div>
          <div class="portalUser"></div>
        </div>
      </div>`;
    window.PortalSite.apply(root);
    const nav = root.querySelector("[data-portal-nav]");
    if (nav) nav.dataset.portalNavActive = active;
    if (themePicker) root.querySelector(".portalUser")?.appendChild(themePicker);
  }

  function mountSiteHeaders(scope = document) {
    if (scope instanceof Element && scope.matches("[data-portal-site-header]")) {
      renderSiteHeader(scope);
    }
    scope.querySelectorAll?.("[data-portal-site-header]").forEach(renderSiteHeader);
  }

  function loadResourceFavorites() {
    return import("/static/portal_resource_navigation.mjs");
  }

  let mounted = false;
  function mount() {
    if (mounted) return;
    mounted = true;
    mountSiteHeaders();
    document.querySelectorAll("[data-portal-nav]").forEach(render);
    ensureSecondaryPopover();
    document.querySelectorAll(".portalUser").forEach(renderUserMenu);
    if (document.querySelector("[data-portal-user-menu]")) {
      window.addEventListener("portal:identity-changed", event => renderWelcomeCallout(event.detail?.identity));
      renderWelcomeCallout(window.PortalIdentity.peek());
    }
    hydrateItemOrder().catch(console.error);
    void hydrateWorkbenches();
    // The navigation links and menu work without the favorites and inbox
    // extensions. Let the visible page finish its first layout first.
    const mountExtensions = () => {
      loadResourceFavorites().catch(console.error);
      mountAgentInbox();
    };
    if (window.requestIdleCallback) window.requestIdleCallback(mountExtensions, { timeout: 100 });
    else mountExtensions();
    document.querySelectorAll("[data-portal-site-header]").forEach(root => window.PortalPageBoot?.ready(root));
  }

  // The directory can start before DOMContentLoaded or after the header.
  // Pair the two reads by page boot or by the exact identity/permission
  // event. Manual refreshes and filtered lists don't share these results.
  let directoryBoot = {};
  const directoryReads = new WeakMap();
  let workbenchRevision = 0;
  const workbenchActor = () => window.PortalIdentity?.username?.() ?? window.PortalIdentity?.peek?.()?.username ?? "";
  let directoryActor = workbenchActor();
  function workbenchEntries(consumer, reason = directoryBoot) {
    const actor = workbenchActor();
    const shared = directoryReads.get(reason);
    if (shared && shared.consumer !== consumer && shared.actor === actor) {
      directoryReads.delete(reason);
      return shared.request;
    }
    const request = window.PortalInstructionClient.execute("ListWorkbenchEntries");
    const params = new URLSearchParams(location.search);
    if (location.pathname === "/workbenches" && !params.get("id") && !params.get("panel")) {
      directoryReads.set(reason, {actor, consumer, request});
      request.catch(() => {
        if (directoryReads.get(reason)?.request === request) directoryReads.delete(reason);
      });
    }
    return request;
  }
  async function hydrateWorkbenches(reason = directoryBoot) {
    const revision = ++workbenchRevision;
    try {
      const result = await workbenchEntries("header", reason);
      if (revision !== workbenchRevision) return;
      const builtins = result.builtins || {};
      const byPath = new Map(Object.entries(builtins).map(([name, entry]) => [entry.path, name]));
      const installed = new Map();
      const apps = [];
      for (const app of result.workbenches || []) {
        if (app.builtin) installed.set(app.builtin, app.workbench_id);
        else if (app.published_revision && app.navigation !== "hidden") apps.push(app);
      }
      for (const item of ITEMS) {
        const builtin = Object.hasOwn(builtins, item.id) ? item.id : byPath.get(item.href);
        if (!builtin && !item.builtin) continue;
        item.builtin = true;
        item.workbenchId = installed.get(builtin || item.id) || "";
      }
      for (let index = ITEMS.length - 1; index >= 0; index--) if (ITEMS[index].projection) ITEMS.splice(index, 1);
      apps.filter(app => app.navigation === "top").slice(0, 4).forEach(app => ITEMS.push({ id: app.workbench_id, label: app.title, href: app.url, projection: true }));
      secondaryNavs.set("workbenches", { label: window.PortalI18n.t("Workbenches"), items: [{ id: "catalog", label: window.PortalI18n.t("全部工作台"), href: "/workbenches" }, ...apps.map(app => ({ id: app.workbench_id, label: app.title, href: app.url }))] });
      document.querySelectorAll("[data-portal-nav]").forEach(render);
    } catch { }
  }
  function refreshWorkbenches(event) {
    const actor = workbenchActor();
    if (event.type === "portal:identity-changed" && actor === directoryActor) return;
    directoryBoot = {};
    directoryActor = actor;
    if (!mounted) return;
    if (event.type !== "portal:workbenches-changed") {
      // Permission loss must also discard the previous entries if the new read fails.
      for (let i = ITEMS.length - 1; i >= 0; i--) {
        if (ITEMS[i].projection) ITEMS.splice(i, 1);
        else if (ITEMS[i].builtin) ITEMS[i].workbenchId = "";
      }
      secondaryNavs.delete("workbenches");
      document.querySelectorAll("[data-portal-nav]").forEach(render);
    }
    void hydrateWorkbenches(event);
  }
  for (const event of ["portal:identity-changed", "portal:permissions-changed", "portal:workbenches-changed"]) {
    window.addEventListener(event, refreshWorkbenches);
  }

  let resourceTypesRequest = 0;
  let resourceTypesRequested = false;
  function ensureResourceTypes() {
    if (!resourceTypesRequested) void hydrateResourceTypes();
  }

  async function hydrateResourceTypes() {
    resourceTypesRequested = true;
    const request = ++resourceTypesRequest;
    try {
      const result = await window.PortalInstructionClient.execute("ListResourceTypes", {});
      if (request !== resourceTypesRequest) return;
      if (!Array.isArray(result?.types)) { resourceTypesRequested = false; return; }
      const items = resourceSectionItems(result.types);
      const current = secondaryNavs.get("resource").items;
      if (items.length === current.length && items.every(({id, label, href}, index) =>
        current[index].id === id && current[index].label === label && current[index].href === href)) return;
      secondaryNavs.set("resource", {label: window.PortalI18n.t("Resource sections"), items});
      if (secondaryModuleId === "resource" && secondaryTrigger && !secondaryPopover.hidden) {
        const focused = secondaryPopover.contains(document.activeElement)
          ? document.activeElement.dataset.portalSecondaryItem : "";
        openSecondaryNav(secondaryTrigger, "resource");
        if (focused) {
          const links = [...secondaryPopover.querySelectorAll(".portalSecondaryNavItem")];
          (links.find(item => item.dataset.portalSecondaryItem === focused) || links[0] || secondaryTrigger)
            ?.focus({preventScroll: true});
        }
      }
      document.querySelectorAll("[data-portal-nav]").forEach(render);
      window.dispatchEvent(new CustomEvent("portal:resource-sections-changed"));
    } catch {
      if (request === resourceTypesRequest) resourceTypesRequested = false;
    }
  }
  window.addEventListener("portal:resource-types-changed", () => {
    if (resourceTypesRequested) void hydrateResourceTypes();
  });

  let personalAssistantRequest = null;
  function personalAssistantTarget({ signal } = {}) {
    const username = window.PortalIdentity.username?.() || "";
    if (personalAssistantRequest?.username === username && !personalAssistantRequest.signal?.aborted) {
      return personalAssistantRequest.promise;
    }
    const promise = (async () => {
      const associations = await window.PortalIdentity.listUIAssociations("lineage-workbench.personal-assistant");
      const value = associations?.items?.find(item => item.key === "primary")?.value;
      if (!/^resident_[0-9a-f]{12}$/.test(value?.resident_id || "")) return null;
      const target = await window.PortalResidentService.navigationTarget(value.resident_id);
      if (target?.resident_id !== value.resident_id || (value.lineage_id && value.lineage_id !== target.lineage_id)
        || !/^lineage_[0-9a-f]{12}$/.test(target.lineage_id || "")) return null;
      const { lineage } = await window.PortalInstructionClient.execute("GetLineage", {
        lineage_id: target.lineage_id, node_summary: true, node_ids: [target.resident_id],
      });
      const node = lineage?.nodes?.find(item => item.id === target.resident_id);
      if (username !== (window.PortalIdentity.username?.() || "") || node?.accessible === false
        || (Array.isArray(lineage?.nodes) && !node)) return null;
      const facade = String(node?.title || "").trim();
      return { resident_id: target.resident_id, lineage_id: target.lineage_id,
        family_id: value.family_id, title: facade || lineage?.title || target.lineage_id };
    })().finally(() => {
      if (personalAssistantRequest?.promise === promise) personalAssistantRequest = null;
    });
    personalAssistantRequest = { username, signal, promise };
    return promise;
  }

  // Start both large dependency trees on first use. Preloading the modules
  // leaves execution order (including panel registration) to the native entry.
  function preloadChatModule(path) {
    const link = document.createElement("link");
    link.rel = "modulepreload";
    link.href = window.PortalUIPrimitives.moduleUrl(path);
    link.onload = link.onerror = () => link.remove();
    document.head.append(link);
  }

  let chatWorkspaceAssets = null;
  let chatEntryAttempt = 0;
  function importChatEntry() {
    chatEntryAttempt += 1;
    if (chatEntryAttempt === 1) return import("/static/portal_chat_navigation.mjs");
    // A failed or stalled import can remain in the document's module map.
    // Retry just the entry at the same release, sharing its dependencies.
    const url = new URL(window.PortalUIPrimitives.moduleUrl("/static/portal_chat_navigation.mjs"), location.href);
    url.searchParams.set("portal_retry", String(chatEntryAttempt - 1));
    return import(url.href);
  }

  async function loadChatWorkspace({ standalone = false, retry = false } = {}) {
    // The floating assistant uses the page's Chat styles and no Workbench layout.
    if (standalone && window.PortalChatWorkspace?.panelPackage) return;
    if (!chatWorkspaceAssets || retry) {
      if (!window.PortalWorkbench) preloadChatModule("/static/portal_workbench.mjs");
      if (!window.PortalChatWorkspace) preloadChatModule("/static/portal_chat_workspace.mjs");
      const request = importChatEntry().catch(error => {
        if (chatWorkspaceAssets === request) chatWorkspaceAssets = null;
        throw error;
      });
      chatWorkspaceAssets = request;
    }
    if (standalone) await chatWorkspaceAssets;
    else await Promise.all([chatWorkspaceAssets, loadNavigationStyle("/static/portal_workbench.css")]);
  }

  function loadAgentInbox() {
    return import("/static/portal_agent_inbox.mjs");
  }

  async function mountAgentInbox() {
    if (window.top !== window) return;
    try {
      if (!window.PortalConversationStore) throw new Error("PortalConversationStore must load before PortalNav.");
      await Promise.all([
        loadAgentInbox().then(({ default: inbox }) => inbox.mount()),
        import("/static/portal_mailbox_alerts.mjs").then(({ default: alerts }) => alerts.mount()),
      ]);
    } catch (error) { console.error(error); }
  }

  function agentEntryDefaults(source = {}) {
    const url = String(source?.url || "").trim();
    const surface = String(source?.surface || "lineage").trim() || "lineage";
    return {
      url,
      surface,
      kind: String(source?.kind || "resident-main"),
      subtitle: String(source?.subtitle || "Resident"),
      surface_label: surface === "lineage" && source?.kind !== "chatroom"
          ? window.PortalI18n.t("Society")
          : String(source?.surface_label || "Portal"),
    };
  }

  window.PortalNav = {
    openPage,
    workbenchEntries: event => workbenchEntries("directory", event),
    get items() { return ITEMS.slice(); },
    mount,
    render,
    secondaryItems,
    agentEntryDefaults,
    personalAssistantTarget,
    loadChatWorkspace,
    openPrincipalBackpack,
    openResidentMenu,
    removeFamily,
    removeDeletedResidents: ids => residentMenuModule?.removeDeletedResidents(ids),
    openScopeMenu,
    mountPrincipalDetails,
    mountPermissionManagement,
    openPermissionManagement,
    // A main entry's secondary menu and the account menu, opened and closed as
    // their triggers do (the Live shell demonstration drives and restores them).
    secondaryNav: Object.freeze({
      open: openSecondaryNav,
      close: closeSecondaryNav,
      openModule: () => (secondaryPopover && !secondaryPopover.hidden ? secondaryModuleId : ""),
    }),
    userMenu: Object.freeze({ open: openUserMenu, close: closeUserMenu }),
  };
  window.PortalUserSettings = {
    eventName: USER_SETTINGS_EVENT,
    read: userPreferences,
    update: (patch) => saveUserPreferences(document.querySelector("[data-portal-user-menu]"), patch),
  };

  document.addEventListener("click", event => {
    if (
      secondaryTrigger
      && !secondaryTrigger.contains(event.target)
      && !secondaryPopover?.contains(event.target)
    ) closeSecondaryNav();
  });
  document.addEventListener("dragstart", closeSecondaryNav);
  window.addEventListener("resize", positionSecondaryPopover);
  window.addEventListener("scroll", positionSecondaryPopover, true);

  // Page scripts create workbenches before DOMContentLoaded. Discover their
  // header host as the parser inserts it, before those scripts choose a host.
  window.PortalUIPrimitives.registerEnhancer({
    id: "site-headers", selector: "[data-portal-site-header]", enhance: renderSiteHeader,
  });
  mountSiteHeaders();

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", mount);
  else mount();
})();
