(function () {
  const STORAGE_KEY = window.PortalCompatibility.identifier("theme");
  const MODE_NAMES = {
    auto: "Auto",
    light: "Light",
    dark: "Dark",
    deepsea: "Deep Sea",
    scifi: "Sci-Fi",
    moonwalker: "Moon Walker",
    "mist-glass": "Mist Glass",
    "sea-glass": "Sea Glass",
    "liquid-glass": "Liquid Glass",
  };
  const MODES = Object.keys(MODE_NAMES);
  const DARK_MODES = new Set(["dark", "deepsea", "scifi", "moonwalker"]);
  const modeLabel = mode => window.PortalI18n.t(MODE_NAMES[mode]);
  const MOTION_MODES = ["system", "full", "reduced"];
  function normalizeColor(value) {
    const color = typeof value === "string" ? value.trim().toLowerCase() : "";
    return /^#[0-9a-f]{6}$/.test(color) ? color : "";
  }
  function normalizeAutoColors(value = {}) {
    const strength = value?.bubble_intensity;
    return {
      accent: normalizeColor(value?.accent),
      quote_color: normalizeColor(value?.quote_color),
      bubble_intensity: typeof strength === "number" && Number.isFinite(strength)
        ? Math.min(100, Math.max(0, Math.round(strength))) : 18,
    };
  }

  function luminance(rgb) {
    return rgb.reduce((sum, value, index) => {
      const channel = value / 255;
      return sum + (channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4) * [.2126, .7152, .0722][index];
    }, 0);
  }

  const channels = hex => [1, 3, 5].map(start => parseInt(hex.slice(start, start + 2), 16));
  const hexColor = rgb => `#${rgb.map(channel => channel.toString(16).padStart(2, "0")).join("")}`;
  function contrast(a, b) {
    const first = luminance(a), second = luminance(b);
    return (Math.max(first, second) + .05) / (Math.min(first, second) + .05);
  }

  function readableAccent(hex, dark) {
    const original = channels(hex);
    const background = dark ? luminance([14, 19, 26]) : 1;
    let rgb = original;
    for (let step = 0; step <= 100; step++) {
      rgb = original.map(value => Math.round(value + ((dark ? 255 : 0) - value) * step / 100));
      const foreground = luminance(rgb);
      if ((Math.max(foreground, background) + .05) / (Math.min(foreground, background) + .05) >= 5) break;
    }
    const onAccent = (luminance(rgb) + .05) / (luminance([7, 16, 25]) + .05) > 1.05 / (luminance(rgb) + .05) ? "#071019" : "#ffffff";
    return { accent: hexColor(rgb), onAccent };
  }

  function surfaceText(background) {
    const white = [255, 255, 255], ink = [7, 16, 25], black = [0, 0, 0];
    // Prefer softer ink when possible; mid-tone backgrounds may require true black.
    return contrast(ink, background) >= 5 ? ink
      : contrast(white, background) >= contrast(black, background) ? white : black;
  }

  function bubblePalette(accent, strength, dark, quoteColor) {
    const panel = dark ? [14, 19, 26] : [255, 255, 255];
    const color = channels(accent);
    const background = panel.map((channel, index) => Math.round(channel + (color[index] - channel) * strength / 100));
    const text = surfaceText(background);
    const lightText = text[0] === 255;
    const inset = background.map(channel => Math.round(channel + ((lightText ? 0 : 255) - channel) * .06));
    // Quotes need a stronger recessed surface in dark themes and dark filled bubbles.
    const quote = quoteColor ? channels(quoteColor)
      : dark || lightText ? background.map(channel => Math.round(channel * .78)) : inset;
    const link = contrast(color, background) >= 5 && contrast(color, inset) >= 5 ? color : text;
    return { text: hexColor(text), link: hexColor(link), inset: hexColor(inset),
      quote: hexColor(quote), quoteText: hexColor(surfaceText(quote)) };
  }

  // The page and the settings preview share the same color projection.
  // Only Auto's CSS consumes these tokens; explicit themes keep their own palette.
  function paintAutoColors(target, value) {
    const colors = normalizeAutoColors(value);
    for (const [mode, dark] of [["light", false], ["dark", true]]) {
      const palette = colors.accent ? readableAccent(colors.accent, dark) : null;
      const bubble = bubblePalette(palette?.accent || (dark ? "#8ec7ff" : "#0f766e"), colors.bubble_intensity, dark, colors.quote_color);
      for (const [name, color] of [["accent", palette?.accent], ["on-accent", palette?.onAccent],
        ["bubble-text", bubble.text], ["bubble-link", bubble.link], ["bubble-inset", bubble.inset],
        ["quote-background", bubble.quote], ["quote-text", bubble.quoteText]]) {
        const key = `--portal-auto-${name}-${mode}`;
        target.style.setProperty(key, color || "initial");
      }
    }
    target.style.setProperty("--portal-auto-bubble-strength", `${colors.bubble_intensity}%`);
    return colors;
  }

  function applyAppearance(preferences) {
    if (!preferences?.appearance) return;
    applyMotionMode(preferences?.appearance?.motion);
    paintAutoColors(document.documentElement, preferences?.appearance?.auto_colors);
  }

  if (document.currentScript?.hasAttribute("data-portal-first-paint")) {
    paintMode(readMode());
    applyAppearance({appearance: window.__PORTAL_INITIAL_APPEARANCE__});
    return;
  }

  window.PortalTheme = Object.freeze({
    options: () => MODES.map(id => ({id, label: modeLabel(id)})),
    mode: readMode,
    setMode(mode) { writeMode(mode); applyMode(mode); },
    normalizeAutoColors,
    paintAutoColors,
  });
  window.addEventListener("portal:language-changed", () => {
    applyMode(readMode());
  });

  function normalizeMotionMode(mode) {
    return MOTION_MODES.includes(mode) ? mode : "system";
  }

  function applyMotionMode(mode) {
    const next = normalizeMotionMode(mode);
    document.documentElement.dataset.portalMotion = next;
    return next;
  }

  async function syncAppearancePreferences() {
    if (!window.PortalIdentity?.loadPreferences) return;
    try {
      const preferences = await window.PortalIdentity.loadPreferences();
      applyAppearance(preferences);
    } catch {
      // Keep the system preference when identity is temporarily unavailable.
    }
  }

  window.PortalMotion = Object.freeze({
    normalize: normalizeMotionMode,
    apply: applyMotionMode,
    mode: () => normalizeMotionMode(document.documentElement.dataset.portalMotion),
    modes: MOTION_MODES.slice(),
  });

  function readMode() {
    const value = window.PortalState.storage.readText(STORAGE_KEY, "auto");
    return MODES.includes(value) ? value : "auto";
  }

  function writeMode(mode) {
    if (mode === "auto") window.PortalState.storage.remove(STORAGE_KEY);
    else window.PortalState.storage.writeText(STORAGE_KEY, mode);
  }

  // Encode the bevel's inward displacement in red and green for feDisplacementMap.
  // The flat center has no offset. A gradual curve at the rim keeps the
  // projection from folding back onto itself and duplicating the backdrop.
  function glassDisplacementMap(width, height, cornerRadius) {
    const canvas = document.createElement("canvas");
    canvas.width = Math.min(1536, Math.ceil(width / 2));
    canvas.height = Math.min(512, Math.ceil(height / 2));
    const context = canvas.getContext("2d");
    if (!context) return "";
    const pixels = context.createImageData(canvas.width, canvas.height);
    const radius = Math.min(cornerRadius, width / 2, height / 2);
    const straightX = width / 2 - radius;
    const straightY = height / 2 - radius;
    const bevel = Math.min(height <= 44 ? 10 : 14, radius);
    for (let row = 0; row < canvas.height; row++) {
      const y = (row + .5) * height / canvas.height - height / 2;
      for (let column = 0; column < canvas.width; column++) {
        const x = (column + .5) * width / canvas.width - width / 2;
        const edgeX = Math.abs(x) - straightX;
        const edgeY = Math.abs(y) - straightY;
        const normalX = Math.sign(x) * Math.max(0, edgeX);
        const normalY = Math.sign(y) * Math.max(0, edgeY);
        const length = Math.hypot(normalX, normalY) + Math.min(0, Math.max(edgeX, edgeY));
        const depth = radius - length;
        const bend = depth > 0 && depth < bevel
          ? -.18 * (1 - depth / bevel) ** 1.45
          : 0;
        const offset = (row * canvas.width + column) * 4;
        pixels.data[offset] = 128 + 255 * bend * normalX / (length || 1);
        pixels.data[offset + 1] = 128 + 255 * bend * normalY / (length || 1);
        pixels.data[offset + 3] = 255;
      }
    }
    context.putImageData(pixels, 0, 0);
    return canvas.toDataURL("image/png");
  }

  function attachGlassRefraction(svgElement, header, reducedTransparency, signal) {
    const surfaceSelector = [
      ".portalActivityRail",
      ".graphNavigationBar",
      '[data-portal-overlay-layer="popover"]:not(.portalThemeMenu, .portalWorkbenchMenu, .articleProjectMenu)',
      ".portalUserMenuPopover",
      ".portalSecondaryNavPopover",
      ".portalToolbarOverflowPanel",
      ".portalMessageMenuPanel",
      ".filterPopover",
    ].join(", ");
    const MAX_REFRACTION_SURFACES = 10;
    const RESIZE_DEBOUNCE_MS = 80;
    const svg = svgElement("svg");
    svg.setAttribute("class", "portalGlassFilters");
    svg.setAttribute("aria-hidden", "true");
    header.after(svg);
    let nextId = 0;
    let syncFrame = 0;
    const surfaces = new Map();

    function cancelTimer(optics) {
      if (optics.timer) {
        clearTimeout(optics.timer);
        optics.timer = 0;
      }
      if (optics.raf) {
        cancelAnimationFrame(optics.raf);
        optics.raf = 0;
      }
    }

    function isTrackable(target) {
      if (!target || !target.isConnected) return false;
      if (target === header) return true;
      if (target.hidden) return false;
      if (!(target.offsetWidth > 0 && target.offsetHeight > 0)) return false;
      return getComputedStyle(target).display !== "none";
    }

    function applyRebuild(target) {
      const optics = surfaces.get(target);
      if (!optics || !isTrackable(target) || reducedTransparency.matches) return;
      const pane = getComputedStyle(target, target === header ? "::before" : null);
      const rawWidth = target === header ? parseFloat(pane.width) : target.offsetWidth;
      const rawHeight = target === header ? parseFloat(pane.height) : target.offsetHeight;
      const width = Math.round(rawWidth / 2) * 2;
      const height = Math.round(rawHeight / 2) * 2;
      const radius = Math.round(parseFloat(pane.borderTopLeftRadius));
      if (!(width > 0 && height > 0 && radius > 0)) return;
      const size = [width, height, radius].join(":");
      if (optics.size === size) return;
      const map = glassDisplacementMap(width, height, radius);
      if (!map) return;
      optics.size = size;
      optics.image.setAttribute("href", map);
      target.style.setProperty("--liquid-glass-filter", `url("#${optics.filter.id}")`);
    }

    function scheduleRebuild({ target }) {
      const optics = surfaces.get(target);
      if (!optics || reducedTransparency.matches) return;
      cancelTimer(optics);
      if (!optics.size) {
        optics.raf = requestAnimationFrame(() => {
          optics.raf = 0;
          applyRebuild(target);
        });
        return;
      }
      optics.timer = setTimeout(() => {
        optics.timer = 0;
        applyRebuild(target);
      }, RESIZE_DEBOUNCE_MS);
    }
    const resize = new ResizeObserver(entries => entries.forEach(scheduleRebuild));

    function removeSurface(target, optics) {
      cancelTimer(optics);
      resize.unobserve(target);
      target.style.removeProperty("--liquid-glass-filter");
      optics.filter.remove();
      surfaces.delete(target);
    }
    function trackSurfaces() {
      for (const [target, optics] of surfaces) {
        if (!isTrackable(target)) removeSurface(target, optics);
      }
      for (const target of [header, ...document.querySelectorAll(surfaceSelector)]) {
        if (surfaces.has(target) || !isTrackable(target)) continue;
        if (surfaces.size >= MAX_REFRACTION_SURFACES) break;
        const filter = svgElement("filter");
        const image = svgElement("feImage");
        const displacement = svgElement("feDisplacementMap");
        filter.id = `portal-liquid-glass-bevel-${++nextId}`;
        filter.setAttribute("x", "0");
        filter.setAttribute("y", "0");
        filter.setAttribute("width", "1");
        filter.setAttribute("height", "1");
        filter.setAttribute("color-interpolation-filters", "sRGB");
        image.setAttribute("preserveAspectRatio", "none");
        image.setAttribute("result", "bevel");
        displacement.setAttribute("in", "SourceGraphic");
        displacement.setAttribute("in2", "bevel");
        displacement.setAttribute("scale", "22");
        displacement.setAttribute("xChannelSelector", "R");
        displacement.setAttribute("yChannelSelector", "G");
        filter.append(image, displacement);
        svg.append(filter);
        surfaces.set(target, { filter, image, size: "", timer: 0, raf: 0 });
        if (!reducedTransparency.matches) {
          resize.observe(target);
          applyRebuild(target);
        }
      }
    }
    function queueTrackSurfaces() {
      if (syncFrame) return;
      syncFrame = requestAnimationFrame(() => {
        syncFrame = 0;
        trackSurfaces();
      });
    }
    const mounts = new MutationObserver(records => {
      const hasSurface = node => node instanceof Element &&
        (node.matches(surfaceSelector) || node.querySelector(surfaceSelector));
      const changed = records.some(record => (
        record.type === "attributes"
          ? record.target instanceof Element && (surfaces.has(record.target) || record.target.matches(surfaceSelector))
          : [...record.addedNodes, ...record.removedNodes].some(hasSurface)
      ));
      if (changed) queueTrackSurfaces();
    });
    mounts.observe(document.body, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["hidden", "data-portal-overlay-layer", "class"],
    });
    document.addEventListener("portal:overlaychange", queueTrackSurfaces, { signal });
    reducedTransparency.addEventListener("change", () => {
      if (reducedTransparency.matches) {
        resize.disconnect();
        surfaces.forEach((optics, surface) => {
          cancelTimer(optics);
          surface.style.removeProperty("--liquid-glass-filter");
        });
      } else {
        surfaces.forEach((optics, surface) => {
          optics.size = "";
          resize.observe(surface);
          applyRebuild(surface);
        });
      }
    }, { signal });
    trackSurfaces();
    return () => {
      if (syncFrame) {
        cancelAnimationFrame(syncFrame);
        syncFrame = 0;
      }
      mounts.disconnect();
      for (const [target, optics] of surfaces) removeSurface(target, optics);
      svg.remove();
    };
  }

  function createGlassMotion(droplet, reduceMotion) {
    let raf = 0;
    let lastTime = 0;

    let visible = false;
    let curX = 0;
    let curY = 5;
    let curW = 0;
    let curH = 28;
    let vx = 0, vy = 0;

    let targetX = 0;
    let targetY = 5;
    let targetW = 0;
    let targetH = 28;

    const isReducedMotion = () => {
      const motion = window.PortalMotion.mode();
      return motion === "reduced" || (motion === "system" && reduceMotion.matches);
    };

    const clamp = (value, min, max) => Math.max(min, Math.min(max, value));

    const paint = (sx, sy, skew, light) => {
      droplet.style.setProperty("--lg-drop-x", `${curX.toFixed(2)}px`);
      droplet.style.setProperty("--lg-drop-y", `${curY.toFixed(2)}px`);
      droplet.style.setProperty("--lg-drop-w", `${Math.max(0, curW).toFixed(2)}px`);
      droplet.style.setProperty("--lg-drop-h", `${Math.max(0, curH).toFixed(2)}px`);
      droplet.style.setProperty("--lg-drop-sx", sx.toFixed(4));
      droplet.style.setProperty("--lg-drop-sy", sy.toFixed(4));
      droplet.style.setProperty("--lg-drop-skew", `${skew.toFixed(2)}deg`);
      droplet.style.setProperty("--lg-drop-light", `${light.toFixed(1)}%`);
      droplet.style.setProperty("--lg-drop-opacity", visible ? "1" : "0");
    };

    const stopLoop = () => {
      if (raf) {
        cancelAnimationFrame(raf);
        raf = 0;
      }
      lastTime = 0;
    };

    const step = now => {
      raf = 0;
      if (!droplet.isConnected) return;
      if (isReducedMotion()) {
        curX = targetX;
        curY = targetY;
        curW = targetW;
        curH = targetH;
        vx = vy = 0;
        paint(1, 1, 0, 50);
        return;
      }
      const dt = lastTime ? clamp((now - lastTime) / 16.667, 0.35, 2.0) : 1;
      lastTime = now;

      const prevX = curX, prevY = curY;
      const followRate = 0.30;
      const stepAlpha = 1 - Math.exp(-followRate * dt);
      curX += (targetX - curX) * stepAlpha;
      curW += (targetW - curW) * stepAlpha;
      curY += (targetY - curY) * stepAlpha;
      curH += (targetH - curH) * stepAlpha;

      const damping = Math.min(1, 0.48 * dt);
      vx += ((curX - prevX) / dt - vx) * damping;
      vy += ((curY - prevY) / dt - vy) * damping;
      const vertical = Math.abs(vy) > Math.abs(vx);
      const speed = vertical ? vy : vx;
      const stretch = 1 + Math.min(0.28, Math.abs(speed) * 0.0085);
      const squash = 1 / Math.sqrt(stretch);
      const skew = vertical ? 0 : clamp(-vx * 0.28, -9, 9);
      paint(vertical ? squash : stretch, vertical ? stretch : squash, skew, clamp(50 + speed * 1.6, 16, 84));

      const settled = Math.abs(targetX - curX) < 0.08
        && Math.abs(targetW - curW) < 0.08
        && Math.abs(targetY - curY) < 0.08
        && Math.abs(targetH - curH) < 0.08
        && Math.abs(vx) < 0.06 && Math.abs(vy) < 0.06;
      if (!settled) {
        raf = requestAnimationFrame(step);
      } else {
        curX = targetX;
        curY = targetY;
        curW = targetW;
        curH = targetH;
        vx = vy = 0;
        paint(1, 1, 0, 50);
        lastTime = 0;
      }
    };

    const setTargetBox = (box, immediate) => {
      if (!box) {
        if (!visible) return;
        visible = false;
        stopLoop();
        paint(1, 1, 0, 50);
        return;
      }
      const settledTarget = targetX === box.x && targetY === box.y && targetW === box.w && targetH === box.h;
      if (visible && settledTarget && (!raf || (!immediate && !isReducedMotion()))) return;
      targetX = box.x;
      targetY = box.y;
      targetW = box.w;
      targetH = box.h;
      if (!visible || immediate || isReducedMotion()) {
        curX = box.x;
        curY = box.y;
        curW = box.w;
        curH = box.h;
        vx = vy = 0;
        visible = true;
        stopLoop();
        paint(1, 1, 0, 50);
      } else if (!raf) {
        raf = requestAnimationFrame(step);
      }
    };

    return { move: setTargetBox, stop: stopLoop };
  }

  function attachNavGlassDroplet(header, reduceMotion, signal) {
    let nav = null;
    let droplet = null;
    let navController = null;
    let resizeObserver = null;
    let motion = null;
    let pointer = null;
    let keyboardFocus = false;
    let navDragging = false;

    const measureLink = link => {
      if (!nav || !link || !link.isConnected) return null;
      const label = link.querySelector(":scope > .portalModuleLinkLabel") || link;
      const navRect = nav.getBoundingClientRect();
      const rect = label.getBoundingClientRect();
      if (!(rect.width > 0 && rect.height > 0)) return null;
      const padX = 2;
      const padY = 1;
      return {
        x: rect.left - navRect.left + nav.scrollLeft - padX,
        y: rect.top - navRect.top + nav.scrollTop - padY,
        w: rect.width + padX * 2,
        h: rect.height + padY * 2,
      };
    };

    const syncRestingTarget = immediate => {
      if (!nav || !droplet) return;
      // Re-hit-test after scrolling, reordering or layout changes. Keeping a
      // hovered DOM node would leave the lens on an item no longer under the
      // pointer; focus events from a click must not override pointer tracking.
      const hit = pointer ? document.elementFromPoint(pointer.x, pointer.y) : null;
      const hovered = hit?.closest?.(".portalModuleLink[data-module-link]");
      const focused = keyboardFocus ? document.activeElement?.closest?.(".portalModuleLink[data-module-link]") : null;
      const active = (hovered?.parentElement === nav ? hovered : null)
        || (focused?.parentElement === nav ? focused : null)
        || nav.querySelector(":scope > .portalModuleLink.active");
      motion.move(active ? measureLink(active) : null, immediate);
    };

    const unmountNav = () => {
      motion?.stop();
      motion = null;
      navController?.abort();
      navController = null;
      resizeObserver?.disconnect();
      resizeObserver = null;
      if (nav) delete nav.dataset.lgDropletReady;
      droplet?.remove();
      droplet = null;
      nav = null;
      pointer = null;
      keyboardFocus = false;
      navDragging = false;
    };

    const mountNav = candidate => {
      if (!candidate || candidate === nav) return;
      unmountNav();
      nav = candidate;
      droplet = document.createElement("span");
      droplet.className = "portalNavGlassDroplet";
      droplet.setAttribute("aria-hidden", "true");
      // Append at the end so portal_nav.js applyItemOrder(root.firstElementChild)
      // stays completely untouched.
      nav.append(droplet);
      motion = createGlassMotion(droplet, reduceMotion);
      nav.dataset.lgDropletReady = "true";

      navController = new AbortController();
      const passiveOpts = { passive: true, signal: navController.signal };
      const trackPointer = event => {
        if (event.pointerType === "touch") return;
        const hit = document.elementFromPoint(event.clientX, event.clientY);
        const inside = hit && nav.contains(hit);
        const needsSync = inside || pointer || keyboardFocus;
        pointer = inside ? { x: event.clientX, y: event.clientY } : null;
        keyboardFocus = false;
        if (needsSync) syncRestingTarget(false);
      };
      const resetInteraction = () => {
        pointer = null;
        keyboardFocus = false;
        navDragging = false;
        syncRestingTarget(false);
      };
      document.addEventListener("pointermove", trackPointer, passiveOpts);
      document.addEventListener("pointerdown", trackPointer, passiveOpts);
      nav.addEventListener("pointerleave", () => {
        pointer = null;
        syncRestingTarget(false);
      }, passiveOpts);
      document.addEventListener("keydown", event => {
        if (!["Tab", "ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
        pointer = null;
        keyboardFocus = true;
        syncRestingTarget(false);
      }, passiveOpts);
      nav.addEventListener("focusin", () => syncRestingTarget(false), passiveOpts);
      nav.addEventListener("focusout", () => {
        // Wait until focus has reached its destination before choosing a target.
        queueMicrotask(() => { if (nav) syncRestingTarget(false); });
      }, passiveOpts);
      nav.addEventListener("dragstart", event => {
        const link = event.target.closest?.(".portalModuleLink[data-module-link]");
        navDragging = link?.parentElement === nav;
        if (navDragging) trackPointer(event);
      }, passiveOpts);
      document.addEventListener("dragover", event => {
        if (navDragging) trackPointer(event);
      }, passiveOpts);
      const finishDrag = event => {
        if (!navDragging) return;
        navDragging = false;
        trackPointer(event);
      };
      document.addEventListener("dragend", finishDrag, passiveOpts);
      document.addEventListener("drop", finishDrag, passiveOpts);
      window.addEventListener("pointercancel", () => {
        // Native HTML dragging cancels pointer events, then uses dragover.
        if (!navDragging) resetInteraction();
      }, passiveOpts);
      window.addEventListener("blur", resetInteraction, passiveOpts);
      document.addEventListener("visibilitychange", () => {
        if (document.hidden) resetInteraction();
      }, passiveOpts);
      nav.addEventListener("scroll", () => {
        syncRestingTarget(true);
      }, passiveOpts);

      if (window.ResizeObserver) {
        resizeObserver = new ResizeObserver(() => syncRestingTarget(true));
        resizeObserver.observe(nav);
      }

      syncRestingTarget(true);
    };

    const ensureMounted = () => {
      const candidate = header.querySelector(".portalModuleNav");
      if (!candidate) {
        unmountNav();
        return;
      }
      if (candidate !== nav) {
        mountNav(candidate);
      } else {
        if (droplet && !droplet.isConnected) nav.append(droplet);
        syncRestingTarget(false);
      }
    };

    const observer = new MutationObserver(() => ensureMounted());
    observer.observe(header, {
      subtree: true,
      childList: true,
      attributes: true,
      attributeFilter: ["class"],
    });

    reduceMotion.addEventListener("change", () => syncRestingTarget(true), { signal });
    ensureMounted();

    return () => {
      observer.disconnect();
      unmountNav();
    };
  }

  // Use a pseudo-element for controls whose children are managed, reordered or
  // counted by their owner. The lens follows the controls without touching them.
  const glassTracks = [
    ".portalActivityRail", ".portalWorkbenchTabs", ".portalDocumentTabs", ".portalAgentInbox",
    ".portalSectionTabs", ".portalSecondaryNav", ".portalMenuRail",
    ".portalSegmented", ".portalVersionSelector", ".pulse-tabs", ".agent-status-tabs",
  ].join(", ");
  const selectedItem = '.active, .is-active, .selected, [aria-selected="true"], [aria-current="page"], [aria-pressed="true"]';

  function mountGlassTrack(track, reduceMotion) {
    const controller = new AbortController();
    const options = { signal: controller.signal, passive: true };
    // The dock uses both pseudo-elements for its backdrop and flyout bridge.
    const dock = track.matches(".portalAgentInbox");
    const lens = dock ? document.createElement("span") : track;
    if (dock) {
      lens.className = "portalDockGlassDroplet";
      lens.setAttribute("aria-hidden", "true");
      track.append(lens);
    }
    const motion = createGlassMotion(lens, reduceMotion);
    let pointer = null;
    let items = [];
    const itemAt = node => node instanceof Element
      && items.find(item => item.contains(node) && !item.matches(':disabled, [aria-disabled="true"]'));
    const sync = (immediate = false) => {
      if (controller.signal.aborted || items.length < 2 || !track.isConnected) return;
      const item = (pointer && itemAt(document.elementFromPoint(pointer.x, pointer.y)))
        || (document.activeElement?.matches(":focus-visible") && itemAt(document.activeElement))
        || items.find(node => dock ? node.getAttribute("aria-expanded") === "true"
          : node.matches(selectedItem) || node.querySelector(":scope > .portalWorkbenchTab.is-active"));
      const rect = item?.getBoundingClientRect();
      if (!rect?.width || !rect.height) return motion.move(null, true);
      const parent = track.getBoundingClientRect();
      const inset = track.matches(".portalWorkbenchTabs, .portalSectionTabs, .portalDocumentTabs") ? 2 : 0;
      motion.move({
        x: rect.left - parent.left - track.clientLeft + track.scrollLeft + inset,
        y: rect.top - parent.top - track.clientTop + track.scrollTop + inset,
        w: rect.width - 2 * inset, h: rect.height - 2 * inset,
      }, immediate);
    };
    const resize = window.ResizeObserver && new ResizeObserver(() => sync(true));
    resize?.observe(track);
    const refresh = () => {
      const current = Array.from(track.children).filter(node => node.matches(
        ".portalActivityRailView, .portalAgentInboxTrigger, .portalWorkbenchTabSlot, .portalDocumentTab, .portalSectionLink,"
        + " .portalSecondaryNavItem, .nodeSettingsTab, .agent-status-tab, .pulse-tab,"
        + " :is(.portalSegmented, .portalVersionSelector) > button"
      ) && !node.hidden);
      if (items.length !== current.length || current.some((node, i) => node !== items[i])) {
        items.forEach(node => resize?.unobserve(node));
        items = current;
        items.forEach(node => resize?.observe(node));
        track.toggleAttribute("data-lg-track", items.length >= 2);
        if (items.length < 2) motion.move(null, true);
      }
      sync();
    };
    const changes = new MutationObserver(refresh);
    if (dock) {
      // Mailbox message updates inside the flyout do not affect the dock.
      for (const trigger of track.querySelectorAll(":scope > .portalAgentInboxTrigger")) {
        changes.observe(trigger, { attributes: true, attributeFilter: ["aria-expanded", "hidden"] });
      }
    } else {
      changes.observe(track, { subtree: true, childList: true, attributes: true,
        attributeFilter: ["class", "aria-selected", "aria-current", "aria-pressed", "hidden", "disabled"] });
    }
    const follow = event => {
      if (event.pointerType === "touch") return;
      const item = itemAt(event.target);
      if (dock && !item) return;
      const sameItem = pointer?.item === item;
      pointer = { x: event.clientX, y: event.clientY, item };
      if (!sameItem) sync();
    };
    const reset = () => { pointer = null; sync(); };
    track.addEventListener("pointerover", follow, options);
    track.addEventListener("pointermove", follow, options);
    track.addEventListener("dragover", follow, options);
    track.addEventListener("pointerleave", reset, options);
    track.addEventListener("pointercancel", reset, options);
    track.addEventListener("dragend", reset, options);
    track.addEventListener("dragleave", event => {
      if (!(event.relatedTarget instanceof Node) || !track.contains(event.relatedTarget)) reset();
    }, options);
    track.addEventListener("focusin", reset, options);
    track.addEventListener("focusout", () => queueMicrotask(() => sync()), options);
    track.addEventListener("scroll", () => sync(true), options);
    reduceMotion.addEventListener("change", () => sync(true), options);
    refresh();
    return () => {
      controller.abort();
      changes.disconnect();
      resize?.disconnect();
      motion.stop();
      delete track.dataset.lgTrack;
      if (dock) return lens.remove();
      for (const name of ["x", "y", "w", "h", "sx", "sy", "light", "skew", "opacity"]) {
        track.style.removeProperty("--lg-drop-" + name);
      }
    };
  }

  const transparencyQuery = "(prefers-reduced-transparency: reduce), (prefers-contrast: more), (forced-colors: active)";
  let disposeTracks = null;
  function syncGlassTracks(enabled) {
    if (!enabled) {
      disposeTracks?.();
      disposeTracks = null;
      return;
    }
    if (disposeTracks || !window.PortalUIPrimitives?.registerEnhancer) return;
    const tracks = new Map();
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    const reducedTransparency = window.matchMedia(transparencyQuery);
    let unregister;
    const clear = () => {
      unregister?.();
      unregister = null;
      tracks.forEach(dispose => dispose());
      tracks.clear();
    };
    const update = () => {
      if (reducedTransparency.matches) return clear();
      if (unregister) return;
      unregister = window.PortalUIPrimitives.registerEnhancer({
        id: "liquid-glass-tracks", selector: glassTracks,
        enhance(track) {
          if (!tracks.has(track)) tracks.set(track, mountGlassTrack(track, reduceMotion));
        },
        remove(track) {
          tracks.get(track)?.();
          tracks.delete(track);
        },
      });
    };
    update();
    reducedTransparency.addEventListener("change", update);
    disposeTracks = () => {
      reducedTransparency.removeEventListener("change", update);
      clear();
    };
  }

  let disposeGlass = null;
  function syncGlassOptics(mode) {
    const enabled = mode === "liquid-glass" || mode === "mist-glass";
    syncGlassTracks(enabled);
    if (!enabled) {
      disposeGlass?.();
      disposeGlass = null;
      return;
    }
    if (disposeGlass) return;
    const header = document.querySelector(".portalSiteHeader");
    if (!header) return;
    const controller = new AbortController();
    const listener = { passive: true, signal: controller.signal };
    const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
    let lightFrame = 0;
    let pendingClientX = 0;
    const resetLight = () => {
      if (lightFrame) {
        cancelAnimationFrame(lightFrame);
        lightFrame = 0;
      }
      header.style.removeProperty("--liquid-glass-light");
    };
    const flushLight = () => {
      lightFrame = 0;
      const bounds = header.getBoundingClientRect();
      if (bounds.width) {
        const ratio = Math.min(100, Math.max(0, 100 * (pendingClientX - bounds.left) / bounds.width));
        header.style.setProperty("--liquid-glass-light", `${ratio.toFixed(2)}%`);
      }
    };
    header.addEventListener("pointermove", event => {
      const motion = window.PortalMotion.mode();
      if (motion === "reduced" || (motion === "system" && reduceMotion.matches)) {
        resetLight();
        return;
      }
      pendingClientX = event.clientX;
      if (!lightFrame) lightFrame = requestAnimationFrame(flushLight);
    }, listener);
    header.addEventListener("pointerleave", resetLight, listener);
    reduceMotion.addEventListener("change", resetLight, listener);

    const disposeDroplet = attachNavGlassDroplet(header, reduceMotion, controller.signal);

    // Chromium bends the live backdrop. Standard blur and reflections also
    // render in engines where the displacement is ignored.
    const svgElement = name => document.createElementNS("http://www.w3.org/2000/svg", name);
    const reducedTransparency = window.matchMedia(transparencyQuery);
    const disposeRefraction = window.CSS?.supports("backdrop-filter", 'url("#portal-glass-filter")') && window.ResizeObserver
      ? attachGlassRefraction(svgElement, header, reducedTransparency, controller.signal)
      : null;
    disposeGlass = () => {
      controller.abort();
      disposeRefraction?.();
      disposeDroplet?.();
      resetLight();
    };
  }

  // Theme scenery belongs to the shell, independent of page layouts or work state.
  function syncThemeScene(mode) {
    if (!document.body) return;
    const current = document.querySelector("[data-portal-theme-scene]");
    if (mode !== "moonwalker") {
      current?.remove();
      return;
    }
    if (current) return;
    const scene = document.createElement("div");
    scene.className = "portalThemeScene";
    scene.dataset.portalThemeScene = "moonwalker";
    scene.setAttribute("aria-hidden", "true");
    scene.inert = true;
    for (const layer of ["Stars", "Moon", "Dust", "Footsteps"]) {
      const element = document.createElement("span");
      element.className = `portalThemeScene${layer}`;
      scene.append(element);
    }
    document.body.append(scene);
  }

  function paintMode(mode) {
    const next = MODES.includes(mode) ? mode : "auto";
    document.documentElement.dataset.portalTheme = next;
    document.documentElement.style.colorScheme = next === "auto"
      ? "light dark"
      : DARK_MODES.has(next) ? "dark" : "light";
    return next;
  }

  function applyMode(mode) {
    const next = paintMode(mode);
    syncThemeScene(next);
    syncGlassOptics(next);
    const name = modeLabel(next);
    document.querySelectorAll("[data-portal-theme-toggle]").forEach((button) => {
      button.dataset.themeMode = next;
      button.setAttribute("aria-label", window.PortalI18n.text`Theme: ${name}`);
      button.setAttribute("title", window.PortalI18n.text`Theme: ${name}`);
      const icon = button.querySelector("[data-theme-icon]");
      const label = button.querySelector("[data-theme-label]");
      if (icon) {
        icon.dataset.portalIcon = `theme-${next}`;
        window.PortalUIPrimitives?.mountIcon?.(icon);
      }
      if (label) label.textContent = name;
    });
    document.querySelectorAll("[data-portal-theme-option]").forEach((option) => {
      const mode = option.dataset.portalThemeOption;
      const active = mode === next;
      option.setAttribute("aria-checked", active ? "true" : "false");
      const label = option.querySelector("[data-theme-option-label]");
      if (label) label.textContent = modeLabel(mode);
    });
    window.dispatchEvent(new CustomEvent("portal:theme-changed", { detail: { mode: next } }));
  }

  function nextMode(mode) {
    return MODES[(MODES.indexOf(mode) + 1) % MODES.length] || "auto";
  }

  function createButton() {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "portalButton is-compact is-quiet portalThemeButton";
    button.dataset.portalThemeToggle = "1";
    button.setAttribute("aria-haspopup", "menu");
    button.innerHTML = window.PortalI18n.markup('<span data-theme-icon data-portal-icon="theme-auto"></span><span data-theme-label></span>');
    return button;
  }

  function bindThemeMenu(menu, select) {
    const options = Array.from(menu.querySelectorAll("[data-portal-theme-option]"));
    menu.addEventListener("click", event => {
      const option = event.target.closest("[data-portal-theme-option]");
      if (option) select(option);
    });
    menu.addEventListener("keydown", event => {
      const index = options.indexOf(event.target);
      const offsets = { ArrowUp: index - 1, ArrowDown: index + 1, Home: 0, End: options.length - 1 };
      if (!Object.hasOwn(offsets, event.key)) return;
      event.preventDefault();
      options[(offsets[event.key] + options.length) % options.length].focus();
    });
  }

  function createThemePicker() {
    const picker = document.createElement("div");
    picker.className = "portalThemePicker";
    const button = createButton();
    const menu = document.createElement("div");
    menu.className = "portalThemeMenu";
    menu.setAttribute("role", "menu");
    menu.setAttribute("aria-label", window.PortalI18n.t("Theme modes"));
    menu.hidden = true;
    menu.innerHTML = MODES.map((mode) => window.PortalI18n.html`
      <button class="portalThemeOption" data-portal-icon="theme-${mode}" type="button" role="menuitemradio" data-portal-theme-option="${mode}" aria-checked="false">
        <span data-theme-option-label>${modeLabel(mode)}</span>
      </button>
    `).join("");
    bindThemeMenu(menu, target => {
      const mode = target.dataset.portalThemeOption || "auto";
      writeMode(mode);
      applyMode(mode);
      themePopover.close();
    });
    picker.append(button, menu);
    const themePopover = window.PortalOverlay.bindPopover({
      trigger: button,
      panel: menu,
      placement: "bottom-end",
      margin: 8,
      gap: 7,
      portal: true,
    });
    button.addEventListener("click", event => {
      if (readMode() === "liquid-glass") {
        themePopover.open();
        if (event.detail === 0) menu.querySelector('[aria-checked="true"]')?.focus();
        return;
      }
      window.PortalTheme.setMode(nextMode(readMode()));
    });
    let closeTimer = 0;
    let pointerInPicker = false;
    let pointerInMenu = false;
    let pointer = { x: 0, y: 0 };
    const trackPointer = event => {
      pointer = { x: event.clientX, y: event.clientY };
    };
    const rectContains = (rect, x, y, padding = 0) => (
      x >= rect.left - padding
      && x <= rect.right + padding
      && y >= rect.top - padding
      && y <= rect.bottom + padding
    );
    const pointerInHoverBridge = () => {
      if (menu.hidden) return false;
      const buttonRect = button.getBoundingClientRect();
      const menuRect = menu.getBoundingClientRect();
      const x = pointer.x;
      const y = pointer.y;
      if (rectContains(buttonRect, x, y, 2) || rectContains(menuRect, x, y, 2)) return true;
      const bridge = {
        left: Math.min(buttonRect.left, menuRect.left) - 6,
        right: Math.max(buttonRect.right, menuRect.right) + 6,
        top: Math.min(buttonRect.bottom, menuRect.bottom) - 2,
        bottom: Math.max(buttonRect.top, menuRect.top) + 2,
      };
      return bridge.top <= bridge.bottom && rectContains(bridge, x, y);
    };
    const cancelHoverClose = () => {
      if (!closeTimer) return;
      clearTimeout(closeTimer);
      closeTimer = 0;
    };
    const closeAfterHoverGap = () => {
      cancelHoverClose();
      closeTimer = setTimeout(() => {
        closeTimer = 0;
        if (pointerInPicker || pointerInMenu || pointerInHoverBridge()) return;
        themePopover.close();
      }, 140);
    };
    const syncHoverClose = () => {
      if (!themePopover.isOpen()) return;
      if (pointerInPicker || pointerInMenu || pointerInHoverBridge()) {
        cancelHoverClose();
      } else {
        closeAfterHoverGap();
      }
    };
    const eventHitThemeMenu = event => {
      const hit = document.elementFromPoint(event.clientX, event.clientY);
      return !!hit?.closest?.(".portalThemeMenu");
    };
    const closeIfFocusLeft = () => window.requestAnimationFrame(() => {
      if (!picker.contains(document.activeElement) && !menu.contains(document.activeElement)) {
        themePopover.close();
      }
    });
    picker.addEventListener("pointerenter", (event) => {
      trackPointer(event);
      if (eventHitThemeMenu(event)) {
        pointerInMenu = true;
        cancelHoverClose();
        return;
      }
      pointerInPicker = true;
      cancelHoverClose();
      themePopover.open();
    });
    picker.addEventListener("pointerleave", (event) => {
      trackPointer(event);
      pointerInPicker = false;
      syncHoverClose();
    });
    menu.addEventListener("pointerenter", (event) => {
      trackPointer(event);
      pointerInMenu = true;
      cancelHoverClose();
    });
    menu.addEventListener("pointerleave", (event) => {
      trackPointer(event);
      pointerInMenu = false;
      syncHoverClose();
    });
    document.addEventListener("pointermove", (event) => {
      trackPointer(event);
      syncHoverClose();
    }, true);
    picker.addEventListener("focusin", () => {
      cancelHoverClose();
      themePopover.open();
    });
    picker.addEventListener("focusout", closeIfFocusLeft);
    menu.addEventListener("focusout", closeIfFocusLeft);
    return picker;
  }

  function mountToggle() {
    syncThemeScene(readMode());
    syncGlassOptics(readMode());
    // Appearance can initialize even when this optional control's
    // dependency has not loaded successfully yet.
    if (!window.PortalOverlay) return;
    if (document.querySelector("[data-portal-theme-toggle]")) {
      applyMode(readMode());
      return;
    }
    const userArea = document.querySelector(".portalUser");
    const navTop = document.querySelector(".portalNavTop");
    // Before navigation mounts, place the picker inside the host that will adopt it.
    const target = userArea || navTop || document.querySelector("[data-portal-site-header]") || document.querySelector("header");
    if (!target) return;
    target.insertBefore(createThemePicker(), target.querySelector(":scope > [data-portal-user-menu]"));
    applyMode(readMode());
  }

  window.addEventListener("portal:overlay-ready", () => {
    if (document.readyState !== "loading") mountToggle();
  });

  // A publication restarts Web with new assets. When the event stream reaches a
  // Web process started after the one this page met first, the page reloads.
  let serverStartedAt = 0;
  window.addEventListener("portal:events-ready", event => {
    const startedAt = Number(event?.detail?.server_started_at || 0);
    if (!startedAt) return;
    const restarted = serverStartedAt && startedAt > serverStartedAt + 0.001;
    serverStartedAt = Math.max(serverStartedAt, startedAt);
    if (restarted && window.location.pathname !== "/login") window.location.reload();
  });

  applyMode(readMode());
  applyAppearance(window.__PORTAL_IDENTITY_BOOTSTRAP__?.preferences || {appearance: window.__PORTAL_INITIAL_APPEARANCE__});
  window.addEventListener("portal:user-settings-changed", event => {
    applyAppearance(event.detail?.preferences);
  });
  window.addEventListener("portal:identity-changed", event => {
    applyAppearance(event.detail?.identity?.preferences);
  });
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", () => {
      mountToggle();
      syncAppearancePreferences();
    });
  } else {
    mountToggle();
    syncAppearancePreferences();
  }
})();
