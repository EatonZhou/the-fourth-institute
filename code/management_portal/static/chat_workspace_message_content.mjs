export default (() => {
  // What a chat message shows besides its text: Resident handoff cards and
  // forwarded references, the runtime status of a reply and its response sources,
  // attachment and resource references in Markdown, deferred images, and link
  // and image previews.
  const DEPENDENCIES = Object.freeze([
    "escapeHtml", "resourceChips",
  ]);

  const MESSAGE_ATTACHMENT_REF_RE = /\[(image|file):\s*([^\]]+)\]/g;
  const MESSAGE_REFERENCE_REF_RE = /\[引用[:：]\s*([^\]\n]+)\]/g;
  const MARKDOWN_IMAGE_RE = /!\[[^\]]*\]\((<[^>]+>|[^)\s]+)(?:\s+["'][^"']*["'])?\)/g;

  const FORWARD_MESSAGE_TAG_RE = /^<\s*(\/?)\s*forward(?:[\s_-]+)message\s*>$/i;
  const FORWARD_REFERENCE_SPEAKER_RE = /^([A-Za-z][A-Za-z0-9_. -]{0,79}):[ \t]*(.*)$/;
  // Receipt/pending state covers the gap before the authoritative snapshot arrives.
  const handoffDeliveries = new Map();

  // Keep provider envelopes out of plain text. Preview actions belong to
  // the rendered message only, never to quotes, copied Markdown or forwards.
  const visualizationFiles = Symbol("visualizationFiles");
  // Same display contract as message_projection, including C0 separators and BOM.
  const CARD_CONTENT = /[^\p{White_Space}\u001C-\u001F\uFEFF]/u;
  const CARD_TOKEN = /(`+)[^\n]*?\1|\n|[\uE000-\uF8FF](genui|visualize)/.source + "(?:" + [
    /\uE202([^\uE200-\uE202]*)\uE201/.source,
    // A cut-off object can include JSON continuation lines, but not the next paragraph.
    /\uE202((?:[^}\n\uE200-\uE202]*\n(?=[ \t\r]*["{}:,\n]))*[^\n\uE200-\uE202]*)/.source,
    /[\uE000-\uF8FF]([^\uE000-\uF8FF]*)[\uE000-\uF8FF]/.source,
  ].join("|") + ")|(<[pP][aA][cC][kK][eE][tT]>)";

  function cardFallback(kind) {
    if (kind === "packet") return window.PortalI18n.t("内部协作消息");
    if (kind === "visualize") return window.PortalI18n.t("预览");
    return kind === "automation" ? window.PortalI18n.t("此处无法显示自动化卡片。")
      : window.PortalI18n.t("此处无法显示这张卡片。");
  }

  // Local decoding remains for previews and older messages without a projection.
  function cardLabel(payload) {
    try {
      const data = JSON.parse(payload);
      const automationId = data?.display_automation?.automation_id;
      if (typeof automationId === "string" && automationId) return cardFallback("automation");
      const entries = Object.entries(data);
      if (entries.length !== 1) return "";
      const [kind, fields] = entries[0];
      if (!kind.startsWith("display_")) return "";
      const ids = Object.entries(fields);
      if (!ids.length || !ids.every(([key, id]) => key.endsWith("_id") && typeof id === "string" && id)) return "";
      return cardFallback("card");
    } catch {
      return "";
    }
  }

  function collectVisualization(files, payload) {
    if (!files) return;
    try {
      const path = JSON.parse(payload)?.path;
      if (typeof path !== "string" || !/^(?:\/(?![\\/])|[a-z]:[\\/])/i.test(path)
          || /[\x00-\x1f?#]/.test(path) || !/\.html?$/i.test(path)) return;
      files.add(path);
    } catch {
      // Malformed envelopes cannot provide a file action.
    }
  }

  // Previews and old excerpts have no server projection. Find the JSON
  // boundary before checking the tag, since a message may quote </packet>.
  function packetEnd(text, start, partial) {
    const offset = text.slice(start).search(/\S/);
    if (offset < 0) return partial ? text.length : 0;
    const begin = start + offset;
    if (text[begin] !== "{") return 0;
    let quoted = false, depth = 0;
    for (let i = begin; i < text.length; i++) {
      const ch = text[i];
      if (quoted && ch === "\\") { i++; continue; }
      if (ch === '"') quoted = !quoted;
      if (quoted) continue;
      if (ch === "{") depth++;
      if (ch !== "}") continue;
      depth--;
      if (depth) continue;
      let packet;
      try { packet = JSON.parse(text.slice(begin, i + 1)); } catch { return 0; }
      const msg = packet.message;
      if (typeof packet.key !== "string" || !packet.key.trim() || !msg) return 0;
      const hasData = msg.data && typeof msg.data === "object" && !Array.isArray(msg.data);
      if (typeof msg.text !== "string" && !hasData && !Array.isArray(msg.content_parts)) return 0;
      const closing = /\s*(?:<\/packet>|$)/iy;
      closing.lastIndex = i + 1;
      if (closing.test(text)) return closing.lastIndex;
      if (partial && "</packet>".startsWith(text.slice(i + 1).trimStart().toLowerCase())) return text.length;
      return 0;
    }
    return partial ? text.length : 0;
  }

  function agentDisplayText(text, streaming = false, files = null, excerpt = false) {
    const partial = streaming || excerpt;
    if (typeof text !== "string" || !(partial ? /[<\uE000-\uF8FF]/ : /[\uE000-\uF8FF](?:genui|visualize)|<packet>/i).test(text)) return text;
    // Match whole payloads before breaking at LF, as in message_projection.
    // Only the legacy format terminates on an arbitrary private-use glyph.
    const token = new RegExp(CARD_TOKEN, "g");
    let fence = null;
    let label = "";
    const visible = [];
    for (let base = 0, end; base <= text.length; base = end + 1) {
      end = text.indexOf("\n", base);
      if (end < 0) end = text.length;
      const line = text.slice(base, end);
      const marker = line.match(/^ {0,3}(`{3,}|~{3,})([^\n]*)$/);
      if (marker || fence) {
        if (!fence) fence = marker[1];
        else if (marker?.[1].startsWith(fence) && !CARD_CONTENT.test(marker[2])) fence = null;
        visible.push(line);
        continue;
      }
      let cleaned = "", cursor = base;
      token.lastIndex = base;
      let match;
      while ((match = token.exec(text)) && match[0] !== "\n") {
        const [, code, kind, standard, cut, legacy, packet] = match;
        if (code) continue;
        if (packet) {
          const end = packetEnd(text, token.lastIndex, partial);
          if (!end) continue;
          token.lastIndex = end;
          label = cardFallback("packet");
        } else if (cut !== undefined) {
          // A saved excerpt or stream can be cut anywhere in multiline JSON.
          // For a completed message, never swallow a following paragraph.
          if (partial && !/[\uE200-\uE202]/.test(text.slice(token.lastIndex))) token.lastIndex = text.length;
          if (kind === "genui" && !partial) continue;
          label = cardFallback(kind);
        } else if (kind === "visualize") {
          collectVisualization(files, standard ?? legacy);
          label = cardFallback(kind);
        } else {
          const card = cardLabel(standard ?? legacy);
          if (!card) continue;
          label = card;
        }
        cleaned += text.slice(cursor, match.index);
        cursor = token.lastIndex;
      }
      end = match?.index ?? text.length;
      cleaned += text.slice(cursor, end);
      // A stream or a previously saved excerpt can stop inside the name.
      if (partial && end === text.length) {
        cleaned = cleaned.replace(/<[a-z]{0,6}$/i, value => "<packet>".startsWith(value.toLowerCase()) ? "" : value)
          .replace(/[\uE000-\uF8FF](?:genui|visualize)[\uE000-\uF8FF][^\uE000-\uF8FF]*$/, "")
          .replace(/\uE200([a-z]{0,9})$/, (value, prefix) =>
          "genui".startsWith(prefix) || "visualize".startsWith(prefix) ? "" : value);
      }
      if ((cursor === base && cleaned === line) || CARD_CONTENT.test(cleaned)) visible.push(cleaned);
    }
    const result = visible.join("\n");
    return !streaming && label && !CARD_CONTENT.test(result) ? label : result;
  }

  // Saved quotes and pins predate the current projection and carry an author ID, not a role.
  function displayQuote(quote) {
    if (!/^resident_[0-9a-f]{12}$/.test(quote?.author_id || "")) return quote;
    const text = agentDisplayText(quote.text, false, null, true);
    return text === quote.text ? quote : { ...quote, text };
  }

  function agentDisplayMessage(item) {
    if (item?.role !== "agent" && item?.role !== "assistant") return item;
    const parts = item.content_parts;
    let files;
    const targets = raw => typeof raw === "string" && raw.includes("visualize") ? (files ||= new Set()) : null;
    const content = agentDisplayText(item.content, false, targets(item.content));
    const text = agentDisplayText(item.text, false, targets(item.text));
    let updated = parts;
    if (Array.isArray(parts) && parts.some(part => part?.type === "text" && /[<\uE000-\uF8FF]/.test(part.text))) {
      const result = [];
      const projection = item.chat_text_projection;
      let run = 0;
      for (let i = 0; i < parts.length; i++) {
        const part = parts[i];
        if (part?.type !== "text") { result.push(part); continue; }
        // Adjacent text nodes can split both a fence and a widget.
        const start = i;
        let raw = part.text;
        while (parts[i + 1]?.type === "text") raw += parts[++i].text;
        const replacement = projection?.[run];
        let value = raw;
        if (replacement?.start === start && replacement.end === i + 1) {
          // The wire indexes Unicode code points, including astral characters.
          const points = Array.from(raw);
          const slice = ([a, b]) => points.slice(a, b).join("");
          value = replacement.fallback ? cardFallback(replacement.fallback) : replacement.keep.map(slice).join("");
          for (const span of replacement.visualizations || []) collectVisualization(targets(raw), slice(span));
          run++;
        }
        // Older servers projected only genui, sometimes in the same run.
        if (!Array.isArray(projection) || (item.chat_text_projection_version !== 2 && value.includes("visualize"))) {
          value = agentDisplayText(value, false, targets(value));
        }
        if (value === raw) result.push(...parts.slice(start, i + 1));
        else {
          result.push({ ...part, text: value });
          updated = result;
        }
      }
    }
    if (content === item.content && text === item.text && updated === parts) return item;
    const displayed = { ...item };
    if (files?.size) displayed[visualizationFiles] = [...files];
    if (content !== item.content) displayed.content = content;
    if (text !== item.text) displayed.text = text;
    if (updated !== parts) {
      displayed.content_parts = updated;
      delete displayed.chat_text_projection;
      delete displayed.chat_text_projection_version;
    }
    return displayed;
  }

  // Providers may serialize an event kind as JSON or Python's str(dict).
  // Recognize only data: never evaluate provider text as JavaScript/Python.
  function readableRuntimeText(value) {
    let data = value;
    if (typeof value === "string") {
      const text = value.trim();
      if (text === "[object Object]") return window.PortalI18n.t("活动");
      if (!/^[\[{]/.test(text)) return text;
      try { data = JSON.parse(text); } catch {
        if (!/^(?:\{\s*["'}]|\[\s*\{)/.test(text)) return text;
        const type = text.match(/["']type["']\s*:\s*["']([\w-]+)["']/i)?.[1];
        data = { type };
      }
    }
    if (!data || typeof data !== "object") return value == null ? "" : String(value);
    const kind = typeof data.type === "string" ? data.type.toLowerCase() : "";
    const labels = { update: "更新文件", add: "创建文件", create: "创建文件", delete: "删除文件", move: "移动文件", rename: "移动文件" };
    return window.PortalI18n.t(Object.hasOwn(labels, kind) ? labels[kind] : "活动");
  }

  function residentHandoffCards(value) {
    let parsed;
    try { parsed = JSON.parse(value); } catch { return []; }
    return (Array.isArray(parsed) ? parsed : [parsed]).filter(item => item && typeof item === "object"
      && /^resident_[0-9a-f]{12}$/.test(item.resident_id || "")).map(item => ({
      resident_id: item.resident_id,
      lineage_id: /^lineage_[0-9a-f]{12}$/.test(item.lineage_id || "") ? item.lineage_id : "",
      title: typeof item.title === "string" && item.title.trim() ? item.title.trim() : item.resident_id,
      lineage_title: typeof item.lineage_title === "string" ? item.lineage_title : "",
      reason: typeof item.reason === "string" ? item.reason : "",
      recommended_action: item.recommended_action === "ask" ? "ask" : "open",
      ask_message: typeof item.ask_message === "string" ? item.ask_message.trim() : "",
    }));
  }

  // Only complete, top-level fences are actionable; examples inside other fences stay code.
  function residentHandoffParts(content) {
    const lines = String(content || "").split("\n");
    const parts = [];
    let start = 0;
    for (let index = 0; index < lines.length; index += 1) {
      const opening = lines[index].match(/^ {0,3}(`{3,}|~{3,})([^\n]*)$/);
      if (!opening) continue;
      const close = new RegExp(`^ {0,3}${opening[1][0]}{${opening[1].length},}\\s*$`);
      let end = index + 1;
      while (end < lines.length && !close.test(lines[end])) end += 1;
      if (end === lines.length) break;
      if (opening[2].trim() === "portal-resident-handoff") {
        const cards = residentHandoffCards(lines.slice(index + 1, end).join("\n"));
        if (cards.length) {
          parts.push({ text: lines.slice(start, index).join("\n") }, { cards });
          start = end + 1;
        }
      }
      index = end;
    }
    parts.push({ text: lines.slice(start).join("\n") });
    return parts;
  }

  function parseForwardReferenceEntries(reference) {
    const entries = [];
    let current = null;
    for (const line of String(reference || "").split("\n")) {
      const match = line.match(FORWARD_REFERENCE_SPEAKER_RE);
      if (match) {
        current = { speaker: match[1].trim(), content: match[2] || "" };
        entries.push(current);
      } else if (current) {
        current.content += `${current.content ? "\n" : ""}${line}`;
      }
    }
    return entries.map(entry => ({
      ...entry,
      content: entry.content.trim(),
    })).filter(entry => entry.speaker && entry.content);
  }

  function parseForwardReference(text) {
    const source = String(text || "").replace(/\r\n?/g, "\n");
    const lines = source.split("\n");
    const openingIndex = lines.findIndex(line => String(line || "").trim());
    if (openingIndex < 0) return null;
    const opening = lines[openingIndex].trim().match(FORWARD_MESSAGE_TAG_RE);
    if (!opening || opening[1]) return null;
    let closingIndex = -1;
    for (let index = lines.length - 1; index > openingIndex; index -= 1) {
      if (lines[index].trim().match(FORWARD_MESSAGE_TAG_RE)) {
        closingIndex = index;
        break;
      }
    }
    if (closingIndex < 0) return null;
    const reference = lines.slice(openingIndex + 1, closingIndex).join("\n").trim();
    if (!reference) return null;
    return {
      reference,
      entries: parseForwardReferenceEntries(reference),
      note: lines.slice(closingIndex + 1).join("\n").trim(),
    };
  }

  function runtimeStatusLabel(status) {
    const value = String(status || "").trim();
    return value === "in_progress" ? "running" : value;
  }

  function runtimeActivityPhase(details, live = false, requestedPhase = "") {
    const requested = String(requestedPhase || "").trim().toLowerCase();
    const canonicalPhase = ["starting_session", "waiting_capacity", "waiting_dispatch", "waiting_quota", "finalizing", "stopping", "family_routing", "family_waiting"].includes(requested)
      ? requested
      : "";
    if (!live || canonicalPhase === "stopping" || canonicalPhase === "finalizing") return canonicalPhase;
    const items = Array.isArray(details) ? details : [];
    const latest = items.length && items[items.length - 1] && typeof items[items.length - 1] === "object"
      ? items[items.length - 1]
      : null;
    const phase = String(latest?.phase || "").trim().toLowerCase();
    const kind = String(latest?.kind || "").trim().toLowerCase();
    const status = runtimeStatusLabel(latest?.status || "").toLowerCase();
    const isActive = ["running", "inprogress"].includes(status.replaceAll("_", ""));
    if (phase === "reconnecting" && isActive) {
      return "reconnecting";
    }
    if (kind === "compact" && isActive) {
      return "compacting";
    }
    return canonicalPhase;
  }

  function requestWorkspacePreview(request = {}) {
    if (!window.PortalPreview) return Promise.resolve(false);
    return window.PortalPreview.request(request);
  }

  function bindResponseSourcePaths(root, options = {}) {
    root?.querySelectorAll?.("[data-portal-source-path]").forEach(node => {
      if (node.dataset.portalSourcePathBound === "1") return;
      node.dataset.portalSourcePathBound = "1";
      node.addEventListener("click", event => {
        event.preventDefault();
        event.stopPropagation();
        const path = String(node.dataset.portalSourcePath || "").trim();
        if (!path) return;
        const request = {
          href: path,
          path,
          title: node.textContent?.trim() || window.PortalI18n.t("来源"),
          node,
          source: "response-source",
          target: root,
        };
        if (typeof options.onLinkPreview === "function") options.onLinkPreview(request);
        else requestWorkspacePreview(request);
      });
    });
  }

  function extractAttachedFileRefs(text) {
    const refs = [];
    String(text || "").replace(/<attached_files>\s*([\s\S]*?)\s*<\/attached_files>/gi, (_match, body) => {
      for (const line of String(body || "").split(/\r?\n/)) {
        const match = line.match(/^\s*(image|file)(?:\s+\d+)?\s*:\s*(.+?)\s*$/i);
        if (match) refs.push({ kind: match[1].toLowerCase(), path: match[2] });
      }
      return "";
    });
    return refs;
  }

  function splitReferenceLocator(value) {
    const raw = String(value || "").trim();
    const match = raw.match(/^(.*?)(#L(\d+)(?:-L(\d+))?)$/);
    if (!match) return { path: raw, lineLabel: "" };
    const start = match[3] || "";
    const end = match[4] || "";
    return {
      path: String(match[1] || "").trim(),
      lineLabel: start ? (end && end !== start ? `${start}-${end}` : start) : "",
    };
  }

  function referenceAttachmentLabel(path) {
    const ref = splitReferenceLocator(path);
    const raw = String(ref.path || path || "").trim();
    const base = raw.split("/").filter(Boolean).pop() || raw || window.PortalI18n.t("引用");
    return ref.lineLabel ? `${base} L${ref.lineLabel}` : base;
  }

  function cleanMarkdownImageUrl(value) {
    return String(value || "").trim().replace(/^<([\s\S]*)>$/, "$1").trim();
  }

  function loadDeferredImage(image) {
    if (!image || image.hasAttribute("src")) return;
    const source = String(image.dataset.portalDeferredImage || "").trim();
    if (source) image.setAttribute("src", source);
  }

  function closeImagePreview() {
    return window.PortalImageEditor?.close(document.getElementById("portalImageEditorLightbox"));
  }

  function bindLinkPreview(root, options = {}) {
    window.PortalFileLinks?.enhance?.(root, {
      basePath: options.basePath || "",
      source: "chat",
      onOpen: request => {
        if (typeof options.onLinkPreview === "function") return options.onLinkPreview(request);
        return requestWorkspacePreview(request);
      },
    });
    root?.querySelectorAll("[data-portal-preview-link]").forEach(node => {
      if (
        node.dataset.portalPreviewLinkBound === "1"
        || node.dataset.portalFileLinkBound === "1"
        || node.dataset.portalResourceLinkBound === "1"
      ) return;
      node.dataset.portalPreviewLinkBound = "1";
      node.addEventListener("contextmenu", event => {
        const href = node.dataset.portalPreviewLink || node.getAttribute("href") || "";
        if (/^(?:https?:|#)/i.test(href)) return;
        window.PortalPreview?.openFileMenu?.({
          event, trigger: node,
          request: { href, path: href, title: node.textContent?.trim() || "", node, source: "chat", target: root },
          onOpen: request => typeof options.onLinkPreview === "function"
            ? options.onLinkPreview(request) : requestWorkspacePreview(request),
        });
      });
      node.addEventListener("click", event => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        event.stopPropagation();
        const href = node.dataset.portalPreviewLink || node.getAttribute("href") || "";
        const title = node.textContent?.trim() || node.getAttribute("title") || window.PortalI18n.t("链接预览");
        const request = { href, path: href, title, node, source: "chat", target: root };
        if (typeof options.onLinkPreview === "function") options.onLinkPreview(request);
        else requestWorkspacePreview(request);
      });
    });
  }

  // A draft restored after a reload keeps its upload but not the page's own
  // blob preview, so an uploaded attachment falls back to the upload itself.
  function attachmentPreviewUrl(item) {
    return String(item?.preview_url || item?.data_url || item?.url || "").trim() || mediaPartPath(item);
  }

  function attachmentKind(item) {
    const kind = String(item?.kind || "").toLowerCase();
    if (kind === "file") return "file";
    const type = String(item?.content_type || item?.mime || "").toLowerCase();
    return type && !type.startsWith("image/") ? "file" : "image";
  }

  function mediaPartPath(part) {
    const upload = window.PortalFileLinks?.describe(part?.file_reference || { upload_id: part?.upload_id });
    if (upload) return upload.path;
    const source = String(part?.source || part?.path || part?.url || "").trim();
    return window.PortalFileLinks?.describe(source)?.path || source;
  }

  function createMessageContent(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalChatWorkspaceMessageContent is missing: ${missing.join(", ")}`);
    const {
      escapeHtml, resourceChips,
    } = dependencies;

    function residentHandoffHtml(card, item, index, options) {
      const params = new URLSearchParams({ resident: card.resident_id });
      if (card.lineage_id) params.set("lineage", card.lineage_id);
      const recommended = card.ask_message ? card.recommended_action : "open";
      const source = String(item?.message_id || item?.id || "");
      const entry = item?.content_parts?.find(part => part.type === "resident_handoff_cards")?.cards?.find(value => value.card_index === index);
      const key = `${source}:${index}`;
      const receipt = handoffDeliveries.get(key);
      const submitted = entry?.submitted || receipt === "accepted"
        || (options.handoffMessages || []).some(message => !message.local_delivery && message.content_parts?.some(part => part.type === "resident_handoff_selection" && part.source_message_id === source && part.card_index === index))
        || (options.handoffInputStates?.() || []).some(state => state.message_id === entry?.selection_message_id);
      const sending = receipt === "sending";
      const label = submitted ? "已选择：替我问一下" : sending ? "发送中…" : receipt === "failed" ? "发送失败，重试" : "替我问一下";
      return `<section class="portalResidentHandoff" data-resident-handoff="${escapeHtml(card.resident_id)}">
      <strong>${escapeHtml(card.title)}</strong><small>${escapeHtml(card.lineage_title || card.lineage_id)}</small>
      <p>${escapeHtml(card.reason)}</p><div class="portalResidentHandoffActions">
      <a href="/lineage?${escapeHtml(params.toString())}" class="${recommended === "open" ? "recommended" : ""}">${window.PortalI18n.t("打开对话")}${recommended === "open" ? window.PortalI18n.t("（推荐）") : ""}</a>
      ${card.ask_message ? `<button type="button" class="${recommended === "ask" ? "recommended" : ""}" data-portal-message-action="resident-handoff-ask" data-handoff-index="${index}" data-handoff-message-id="${escapeHtml(entry?.selection_message_id || "")}" data-handoff-card="${escapeHtml(JSON.stringify(card))}" ${submitted || sending ? "disabled" : ""}>${window.PortalI18n.t(label)}${!submitted && !sending && recommended === "ask" ? window.PortalI18n.t("（推荐）") : ""}</button>` : ""}
      </div></section>`;
    }

    function renderResidentHandoffs(content, render, item = {}, options = {}) {
      let index = 0;
      return residentHandoffParts(content).map(part => part.cards
        ? part.cards.map(card => residentHandoffHtml(card, item, index++, options)).join("") : render(part.text)).join("");
    }

    let imageEditorLoad = null;

    async function requireImageEditor() {
      if (window.PortalImageEditor?.open) return window.PortalImageEditor;
      if (!imageEditorLoad) {
        const { loadAsset } = window.PortalUIPrimitives;
        void loadAsset("/static/portal_image_editor.css").catch(() => {});
        imageEditorLoad = loadAsset("/static/portal_image_editor.js", { ready: () => window.PortalImageEditor?.open })
          .then(() => {
            if (!window.PortalImageEditor?.open) throw new Error("图片查看器初始化失败");
            return window.PortalImageEditor;
          }, () => { throw new Error("图片查看器加载失败，请重试"); })
          .catch(error => { imageEditorLoad = null; throw error; });
      }
      return imageEditorLoad;
    }

    const RUNTIME_PHASE_STATUS = Object.freeze({
      starting_session: { label: window.PortalI18n.t("正在启动 Session"), className: "startingSession" },
      waiting_capacity: { label: window.PortalI18n.t("等待 Worker/账号并发容量"), className: "waitingCapacity" },
      waiting_dispatch: { label: window.PortalI18n.t("等待账号派发间隔"), className: "waitingCapacity" },
      waiting_quota: { label: window.PortalI18n.t("自动任务已暂停：账号额度已用尽、达到配置的保护阈值或尚未确认"), className: "waitingCapacity" },
      finalizing: { label: window.PortalI18n.t("正在保存结果"), className: "finalizing" },
      stopping: { label: window.PortalI18n.t("正在停止当前任务"), className: "stopping" },
      reconnecting: { label: window.PortalI18n.t("正在重新连接"), className: "reconnecting" },
      compacting: { label: window.PortalI18n.t("正在压缩上下文"), className: "compacting" },
      // A Family facade (decision_44cf587c1721) works through its members.
      family_routing: { label: window.PortalI18n.t("Family Router 正在选择成员"), className: "startingSession" },
      family_waiting: { label: window.PortalI18n.t("已转交成员，等待成员开始处理"), className: "waitingCapacity" },
    });

    const STATUS_ONLY_RUNTIME_PHASES = new Set([
      "starting_session",
      "waiting_capacity",
      "waiting_dispatch",
      "waiting_quota",
      "finalizing",
      "family_routing",
      "family_waiting",
    ]);

    function runtimePhaseStatusHtml(phase) {
      const status = RUNTIME_PHASE_STATUS[String(phase || "")];
      if (!status) return "";
      return window.PortalI18n.html`<div class="chatRuntimeStatus ${status.className}" data-message-key="__runtime_phase__" role="status" aria-live="polite">
      <span class="chatRuntimeStatusDot" aria-hidden="true"></span>
      <span>${escapeHtml(status.label)}</span>
    </div>`;
    }

    function runtimeDetailsHtml(details, options = {}) {
      const items = Array.isArray(details) ? details : [];
      const isLive = !!options.live;
      if (!items.length) return isLive && options.emptyLiveHtml ? String(options.emptyLiveHtml) : "";
      // These are historical events: a start row keeps its original running status.
      // Summarize the last displayed event, including its status, just like the expanded list.
      const latest = isLive ? items[items.length - 1] : null;
      const activityContent = detail => readableRuntimeText(
        ["assistant_preview", "update"].includes(detail?.kind)
          ? agentDisplayText(detail.content || "", detail.kind === "assistant_preview")
          : detail?.content || "",
      );
      const latestExcerpt = latest ? activityContent(latest).split("\n")[0].slice(0, 80) : "";
      const latestStatus = runtimeStatusLabel(latest?.status || "");
      const latestLabel = latest
        ? ` · ${readableRuntimeText(latest.title || latest.kind || window.PortalI18n.t("活动"))}${latestStatus ? ` · ${latestStatus}` : ""}${latestExcerpt ? ` · ${latestExcerpt}` : ""}`
        : "";
      const summary = isLive ? window.PortalI18n.text`${options.assistantName || "Agent"} 活动${latestLabel}` : window.PortalI18n.text`活动 · ${items.length}`;
      const rows = items.map((detail) => {
        const title = readableRuntimeText(detail?.title || detail?.kind || window.PortalI18n.t("活动"));
        const status = runtimeStatusLabel(detail?.status || "");
        const activityTime = detail?.updated_at || detail?.started_at || detail?.created_at || "";
        const created = options.formatTime ? options.formatTime(activityTime) : String(activityTime);
        const meta = [status, created].filter(Boolean).join(" · ");
        const content = activityContent(detail);
        return window.PortalI18n.html`<div class="${options.itemClass || "runtimeDetailItem"}">
        <div class="${options.kindClass || "runtimeDetailKind"}" title="${escapeHtml(title)}">${escapeHtml(title)}</div>
        <div class="${options.textClass || "runtimeDetailText"}">
          ${content ? window.PortalI18n.html`<div>${escapeHtml(content)}</div>` : ""}
          ${meta ? window.PortalI18n.html`<div class="${options.metaClass || "runtimeDetailMeta"}">${escapeHtml(meta)}</div>` : ""}
        </div>
      </div>`;
      }).join("");
      return window.PortalI18n.html`<details class="${options.rootClass || "messageRuntimeDetails"}">
      <summary>${escapeHtml(summary)}</summary>
      <div class="${options.listClass || "runtimeDetailList"}">${rows}</div>
    </details>`;
    }

    function responseSourcesHtml(rawSources) {
      const sources = rawSources && typeof rawSources === "object" ? rawSources : {};
      const groups = [
        { key: "tools", label: window.PortalI18n.t("工具") },
        { key: "mcps", label: "MCP" },
        { key: "skills", label: window.PortalI18n.t("技能") },
        { key: "knowledge", label: window.PortalI18n.t("知识") },
      ].map(group => ({
        ...group,
        items: (() => {
          const items = Array.isArray(sources[group.key])
            ? sources[group.key].filter(item => item && typeof item === "object")
            : [];
          if (group.key !== "knowledge") return items;
          const byResourceId = new Map();
          items.forEach(item => {
            const resourceId = String(item.resource_id || item.address || "").trim();
            if (!resourceChips.isRootId(resourceId)) return;
            const existing = byResourceId.get(resourceId);
            if (existing) {
              existing.count += Math.max(1, Number(item.count || 1));
              return;
            }
            byResourceId.set(resourceId, {
              ...item,
              name: resourceId,
              resource_id: resourceId,
              count: Math.max(1, Number(item.count || 1)),
            });
          });
          return [...byResourceId.values()];
        })(),
      })).filter(group => group.items.length);
      if (!groups.length) return "";
      const skillGroup = groups.find(group => group.key === "skills");
      const otherGroups = groups.filter(group => group.key !== "skills");
      const skillUsage = skillGroup ? window.PortalI18n.html`<div class="messageSkillUsage">
      <span class="messageSkillUsageLabel">Skills</span>
      <span class="messageSkillUsageChips">${skillGroup.items.map(item => {
        const count = Math.max(1, Number(item.count || 1));
        const suffix = count > 1 ? ` ×${count}` : "";
        const name = String(item.name || window.PortalI18n.t("技能"));
        const path = String(item.path || "").trim();
        const description = String(item.description || "").trim();
        const title = description || window.PortalI18n.t("暂无技能说明");
        return path
          ? window.PortalI18n.html`<button class="messageSkillChip" type="button" data-portal-source-path="${escapeHtml(path)}" title="${escapeHtml(title)}">${escapeHtml(name + suffix)}</button>`
          : window.PortalI18n.html`<span class="messageSkillChip" title="${escapeHtml(title)}">${escapeHtml(name + suffix)}</span>`;
      }).join("")}</span>
      <span class="messageSkillUsageHint">Hover a Skill to see its description.</span>
    </div>` : "";
      if (!otherGroups.length) return skillUsage;
      const summary = otherGroups.map(group => {
        const count = group.key === "knowledge"
          ? group.items.length
          : group.items.reduce((total, item) => total + Math.max(1, Number(item.count || 1)), 0);
        return `${group.label} ${count}`;
      }).join(" · ");
      const rows = otherGroups.map(group => {
        if (group.key === "knowledge") {
          const chips = group.items.map(item => {
            const resourceId = String(item.resource_id || "").trim();
            return resourceChips.resourceChipHtml(resourceId, "messageKnowledgeResourceChip");
          }).join("");
          return window.PortalI18n.html`<div class="messageSourceGroup">
          <span class="messageSourceKind">${escapeHtml(group.label)}</span>
          <span class="messageSourceChips">${chips}</span>
        </div>`;
        }
        const chips = group.items.map(item => {
          const count = Math.max(1, Number(item.count || 1));
          const suffix = count > 1 ? ` ×${count}` : "";
          const namespace = String(item.server || item.namespace || "").replace(/^mcp__/, "").replace(/_+$/, "");
          const name = String(item.name || group.label);
          const label = namespace ? `${namespace} · ${name}${suffix}` : `${name}${suffix}`;
          const path = String(item.path || "").trim();
          if (path) {
            return window.PortalI18n.html`<button class="messageSourceChip path" type="button" data-portal-source-path="${escapeHtml(path)}" title="${escapeHtml(path)}">${escapeHtml(label)}</button>`;
          }
          return window.PortalI18n.html`<span class="messageSourceChip" title="${escapeHtml(label)}">${escapeHtml(label)}</span>`;
        }).join("");
        return window.PortalI18n.html`<div class="messageSourceGroup">
        <span class="messageSourceKind">${escapeHtml(group.label)}</span>
        <span class="messageSourceChips">${chips}</span>
      </div>`;
      }).join("");
      return window.PortalI18n.html`${skillUsage}<details class="messageResponseSources" data-message-disclosure="response-sources">
      <summary><span>Used</span><span>${escapeHtml(summary)}</span></summary>
      <div class="messageSourceList">${rows}</div>
    </details>`;
    }

    function messageAttachmentRefHtml(kind, path, options = {}) {
      const attachmentKind = String(kind || "") === "file" ? "file" : "image";
      const attachmentPath = String(path || "").trim();
      const previewUrl = attachmentKind === "image" && options.previewUrlForPath
        ? options.previewUrlForPath(attachmentPath)
        : "";
      const name = options.attachmentNameForPath?.(attachmentPath);
      const label = String(options.label || name || referenceAttachmentLabel(attachmentPath) || attachmentKind);
      const title = String(name || options.title || attachmentPath);
      return window.PortalI18n.html`<button class="${options.buttonClass || "composerImageRef messageImageRef"}" type="button" data-message-attachment-kind="${escapeHtml(attachmentKind)}" data-message-attachment-path="${escapeHtml(attachmentPath)}" ${options.referencePath ? `data-message-attachment-reference="${escapeHtml(options.referencePath)}"` : ""} ${previewUrl ? `data-portal-preview-image="${escapeHtml(previewUrl)}" aria-label="${escapeHtml(window.PortalI18n.text`查看图片：${title}`)}"` : ""} title="${escapeHtml(title)}">
      ${previewUrl ? window.PortalI18n.html`<img class="${options.thumbClass || "composerImageRefThumb"}" data-portal-deferred-image="${escapeHtml(previewUrl)}" alt="" loading="lazy" decoding="async" fetchpriority="low" />` : ""}
      ${previewUrl ? "" : window.PortalI18n.html`<span class="${options.iconClass || "composerFileRefIcon"}">${attachmentKind === "file" ? "F" : "I"}</span>`}
      ${previewUrl ? "" : window.PortalI18n.html`<span class="${options.labelClass || "composerImageRefLabel"}">${escapeHtml(label)}</span>`}
    </button>`;
    }

    function resourceSupportsTextPreview(address) {
      return resourceChips.resourceSupportsTextPreview(address);
    }

    async function loadResourcePreview(address, options = {}) {
      return resourceChips.loadPreview(address, options);
    }

    function bindResourceChips(root, options = {}) {
      const previewOptions = {
        ...options,
        onResourceLabelError({ node, error }) {
          // Keep historical authors visible when their resource cannot be resolved.
          // Transport failures do not establish that a Resident is unavailable.
          if (error?.status !== 404 || error?.data?.code !== "resource_not_found") return;
          const link = node.closest(".messageAuthorLink");
          if (!link) return;
          const author = document.createElement("span");
          author.className = "messageAuthor messageAuthorUnavailable";
          author.title = window.PortalI18n.t("Resident 暂不可用");
          author.append(...link.childNodes);
          link.replaceWith(author);
        },
        onResourcePreview: typeof options.onResourcePreview === "function"
          ? options.onResourcePreview
          : context => requestWorkspacePreview({
            ...context,
            resourceAddress: context.address,
            path: context.address,
            title: context.node?.textContent?.trim() || context.address,
            source: "chat",
            target: root,
          }),
      };
      resourceChips.bindResourceLinks(root, previewOptions);
      return resourceChips.bind(root, previewOptions);
    }

    function linkifyResourceAddresses(html) {
      return resourceChips.linkifyHtml(html);
    }

    function renderMarkdownWithAttachmentRefs(text, options = {}) {
      return renderMarkdownReferences(text, options, true);
    }

    function renderMarkdownReferences(text, options, legacy) {
      const refs = [];
      function stashAttachmentRef(html) {
        // Markdown can linkify resources before attachments are restored. Object
        // replacement characters keep this token outside a neighboring address.
        const token = `\uFFFCPORTAL_ATTACHMENT_REF_${refs.length}\uFFFC`;
        refs.push({ token, html });
        return token;
      }
      let source = String(text || "");
      if (legacy) source = source.replace(MESSAGE_ATTACHMENT_REF_RE, (_match, kind, path) => {
        return stashAttachmentRef(messageAttachmentRefHtml(kind, path, options));
      });
      source = source.replace(MARKDOWN_IMAGE_RE, (match, rawPath) => {
        const path = cleanMarkdownImageUrl(rawPath);
        const previewUrl = options.previewUrlForPath ? options.previewUrlForPath(path) : "";
        if (!previewUrl) return match;
        return stashAttachmentRef(messageAttachmentRefHtml("image", path, options));
      });
      source = source.replace(MESSAGE_REFERENCE_REF_RE, (match, rawPath) => {
        const path = cleanMarkdownImageUrl(rawPath);
        const ref = splitReferenceLocator(path);
        const previewUrl = options.previewUrlForPath ? options.previewUrlForPath(ref.path) : "";
        const title = [ref.path, ref.lineLabel ? `L${ref.lineLabel}` : ""].filter(Boolean).join(" ");
        return stashAttachmentRef(previewUrl
            ? messageAttachmentRefHtml("image", ref.path, { ...options, title, referencePath: path })
            : messageAttachmentRefHtml("file", ref.path, { ...options, label: referenceAttachmentLabel(path), title, referencePath: path }));
      });
      const attachedRefs = !legacy || options.includeAttachedFiles === false ? [] : extractAttachedFileRefs(source);
      if (legacy) source = source.replace(/<attached_files>\s*[\s\S]*?\s*<\/attached_files>/gi, "");
      // Semantic fence extensions need the original indentation: trimming an
      // indented example would otherwise turn it into a standalone action.
      if (!options.preserveWhitespace) source = source.trim();
      for (const ref of attachedRefs) {
        const token = stashAttachmentRef(messageAttachmentRefHtml(ref.kind, ref.path, options));
        source = `${source}${source ? "\n\n" : ""}${token}`;
      }
      // Adjacent file tokens form one wrapping run, even when the provider's
      // text projection puts each token in a separate paragraph.
      source = source.replace(/(\uFFFCPORTAL_ATTACHMENT_REF_\d+\uFFFC)\s+(?=\uFFFCPORTAL_ATTACHMENT_REF_\d+\uFFFC)/g, "$1 ");
      const renderMarkdown = options.renderMarkdown || ((value) => escapeHtml(value).replace(/\n/g, "<br>"));
      const markdownOptions = options.markdownOptions
        || (options.basePath ? { basePath: options.basePath } : undefined);
      let html = renderMarkdown(source, markdownOptions);
      refs.forEach((item) => {
        html = html.split(item.token).join(item.html);
      });
      return linkifyResourceAddresses(options.renderMentions ? options.renderMentions(html) : html);
    }

    function orderedMessageParts(item) {
      const parts = item?.content_parts;
      if (!Array.isArray(parts) || parts.some(part => part?.type === "turn_review")) return null;
      return parts.some(part => ["text", "file", "image"].includes(part?.type)) ? parts : null;
    }

    function renderMessageContent(item, options = {}) {
      const body = renderMessageBody(item, options);
      const files = item?.[visualizationFiles];
      if (!files?.length) return body;
      // File attachments also work in panels with Markdown link previews off.
      const links = files.map(path => {
        const name = path.split(/[\\/]/).pop();
        return messageAttachmentRefHtml("file", path, { label: name, title: name });
      });
      return body + `<div>${links.join(" ")}</div>`;
    }

    function renderMessageBody(item, options) {
      const parts = orderedMessageParts(item);
      if (!parts) return renderMarkdownWithAttachmentRefs(item?.content || item?.text || "", options);
      // Keep Markdown continuous across text/media boundaries. Slots carry the
      // already-rendered node, never a file path to be parsed back into a node.
      const text = parts.filter(part => part?.type === "text").map(part => String(part.text || "")).join("");
      let prefix = "\uFFFCPORTAL_MEDIA_NODE_";
      while (text.includes(prefix)) prefix += "_";
      const nodes = [];
      const source = parts.map(part => {
        if (part?.type === "text") return String(part.text || "");
        if (!["file", "image"].includes(part?.type)) return "";
        if (part.type === "image" && part.generated && part.file_id) return "";
        const path = mediaPartPath(part);
        if (!path) return "";
        const token = `${prefix}${nodes.length}\uFFFC`;
        nodes.push({ token, html: messageAttachmentRefHtml(part.type, path, {
          ...options, label: part.name, title: part.name,
        }) });
        return token;
      }).join("");
      let html = renderMarkdownReferences(source, { ...options, preserveWhitespace: true }, false);
      for (const node of nodes) html = html.split(node.token).join(node.html);
      return html;
    }

    const deferredImageObservers = new WeakMap();

    // Navigation previews use the same reference markup as the message body.
    // Build only for an opened preview; no hidden historical media DOM is kept.
    function messagePreviewText(item) {
      item = agentDisplayMessage(item);
      const parts = orderedMessageParts(item);
      if (parts) return parts.filter(part => part?.type === "text").map(part => String(part.text || "")).join("").trim();
      return String(item.content || item.text || "")
        .replace(MESSAGE_ATTACHMENT_REF_RE, "").replace(MARKDOWN_IMAGE_RE, "")
        .replace(MESSAGE_REFERENCE_REF_RE, "")
        .replace(/<attached_files>\s*[\s\S]*?\s*<\/attached_files>/gi, "").trim();
    }

    function messageAttachmentCatalog(item) {
      // Compatibility for messages predating ordered content_parts. Their body
      // and sidecar media can contain several aliases for the same attachment.
      const extra = [...(item.input_media || []), ...(item.context_refs?.attachments || []), ...(item.attachments || [])];
      const canonical = path => window.PortalFileLinks?.describe(path)?.path || path;
      const aliases = new Map();
      const names = new Map();
      for (const part of extra) {
        const path = mediaPartPath(part), name = String(part.name || part.filename || "").trim();
        if (!path) continue;
        for (const alias of [path, part.source, part.path, part.url]) {
          if (typeof alias === "string" && alias) aliases.set(canonical(alias), path);
        }
        if (name && !names.has(path)) names.set(path, name);
      }
      const referenceKey = path => {
        const ref = splitReferenceLocator(path);
        const key = aliases.get(canonical(ref.path)) || canonical(ref.path);
        return key + (ref.lineLabel ? `#L${ref.lineLabel}` : "");
      };
      return { extra, referenceKey, names };
    }

    // Generated files are reply attachments, independent of Markdown layout
    // (including a trailing code fence) and of the text folding threshold.
    function generatedImageHtml(html, parts) {
      const images = parts.filter(part => part?.type === "image" && part.generated && part.file_id);
      if (!images.length) return html;
      const shown = new Set();
      if (html.includes("<img")) {
        const body = document.createElement("template");
        body.innerHTML = html;
        for (const image of body.content.querySelectorAll("img")) {
          const src = image.dataset.portalDeferredImage || image.getAttribute("src");
          if (!src) continue;
          try {
            const url = new URL(src, location.href);
            if (url.origin === location.origin && url.pathname === "/api/agent-workbench/chat-attachments/image") {
              shown.add(url.searchParams.get("file_id"));
            }
          } catch { /* unrelated Markdown image */ }
        }
      }
      for (const part of images) {
        if (shown.has(part.file_id)) continue;
        shown.add(part.file_id);
        const src = "/api/agent-workbench/chat-attachments/image?file_id=" + encodeURIComponent(part.file_id);
        const title = escapeHtml(part.name || "image");
        html += window.PortalI18n.html`<button type="button" class="messageGeneratedImage" data-portal-preview-image="${escapeHtml(src)}" title="${title}" aria-label="${escapeHtml(window.PortalI18n.text`查看图片：${part.name}`)}">
          <img data-portal-deferred-image="${escapeHtml(src)}" alt="${title}" loading="lazy" decoding="async" />
        </button>`;
      }
      return html;
    }

    // The body projection and media metadata describe the same attachments.
    // Keep the first inline occurrence, enrich it with its filename, then add
    // only media not already represented. Do not merge distinct line ranges.
    function renderMessageAttachments(html, item, options = {}) {
      // An ordered message already owns every occurrence, including intentional
      // repeats. Only legacy unstructured messages reconcile sidecar metadata.
      if (Array.isArray(item?.content_parts)) return generatedImageHtml(html, item.content_parts);
      const { extra, referenceKey, names } = messageAttachmentCatalog(item);
      if (!extra.length && !html.includes("data-message-attachment-path")) return html;
      const body = document.createElement("div");
      body.innerHTML = html;
      const seen = new Set();
      body.querySelectorAll("[data-message-attachment-path]").forEach(node => {
        const path = node.dataset.messageAttachmentPath;
        const ref = node.dataset.messageAttachmentReference || path;
        const key = referenceKey(ref);
        if (seen.has(key)) { node.remove(); return; }
        seen.add(key);
        const name = names.get(referenceKey(path));
        if (name) {
          const range = splitReferenceLocator(ref).lineLabel;
          const label = range ? `${name} L${range}` : name;
          const labelNode = node.querySelector(".composerImageRefLabel");
          if (labelNode) labelNode.textContent = label;
          node.title = label;
          if (node.hasAttribute("aria-label")) node.setAttribute("aria-label", label);
        }
      });
      const tray = document.createElement("div");
      tray.className = "composerImageTray messageAttachmentTray";
      for (const part of extra) {
        const path = mediaPartPath(part);
        if (!path || seen.has(referenceKey(path))) continue;
        seen.add(referenceKey(path));
        tray.insertAdjacentHTML("beforeend", messageAttachmentRefHtml(attachmentKind({ ...part,
          kind: part.kind || part.type, content_type: part.content_type || part.mime_type || part.media_type || part.type,
        }), path, { ...options, attachmentNameForPath: path => names.get(referenceKey(path)) }));
      }
      if (tray.childElementCount) body.append(tray);
      return body.innerHTML;
    }

    function messagePreviewContent(item, options = {}) {
      item = agentDisplayMessage(item);
      if (orderedMessageParts(item)) {
        const body = document.createElement("div");
        body.innerHTML = renderMessageContent(item, { ...options, renderMarkdown: escapeHtml });
        const references = document.createElement("div");
        references.className = "composerImageTray messageAttachmentTray";
        body.querySelectorAll("[data-message-attachment-path],.portalResourceChip").forEach(node => references.append(node));
        return { text: body.textContent.trim(), references };
      }
      const { extra, referenceKey, names } = messageAttachmentCatalog(item);
      const referenceOptions = { ...options, attachmentNameForPath: path => names.get(referenceKey(path)) };
      const body = document.createElement("div");
      body.innerHTML = renderMarkdownWithAttachmentRefs(item.content || item.text || "", { ...referenceOptions, renderMarkdown: escapeHtml });
      const references = document.createElement("div");
      references.className = "composerImageTray messageAttachmentTray";
      const seen = new Set();
      const append = node => {
        const path = node.dataset.messageAttachmentReference || node.dataset.messageAttachmentPath || node.dataset.resourceAddress || node.dataset.navigationReference;
        const key = referenceKey(path);
        node.remove();
        if (!seen.has(key)) { seen.add(key); references.append(node); }
      };
      body.querySelectorAll("[data-message-attachment-path],.portalResourceChip").forEach(append);
      for (const part of extra) {
        const path = mediaPartPath(part);
        if (!path || seen.has(referenceKey(path))) continue;
        const holder = document.createElement("div");
        holder.innerHTML = messageAttachmentRefHtml(attachmentKind({ ...part,
          kind: part.kind || part.type, content_type: part.content_type || part.mime_type || part.media_type || (part.type === "image" ? "image/" : part.type),
        }), path, referenceOptions);
        append(holder.firstElementChild);
      }
      return { text: body.textContent.trim(), references };
    }

    function releaseDeferredImages(root) {
      deferredImageObservers.get(root)?.disconnect();
      deferredImageObservers.delete(root);
    }

    function bindDeferredImages(root) {
      const images = [...(root?.querySelectorAll?.("img[data-portal-deferred-image]:not([src])") || [])];
      deferredImageObservers.get(root)?.disconnect?.();
      if (!images.length) {
        deferredImageObservers.delete(root);
        return;
      }
      if (!("IntersectionObserver" in window)) {
        images.forEach(loadDeferredImage);
        return;
      }
      const observer = new IntersectionObserver(entries => {
        entries.forEach(entry => {
          if (!entry.isIntersecting) return;
          loadDeferredImage(entry.target);
          observer.unobserve(entry.target);
        });
      }, {
        root: root?.nodeType === 1 ? root : null,
        rootMargin: "320px 0px",
      });
      deferredImageObservers.set(root, observer);
      images.forEach(image => observer.observe(image));
    }

    function bindAttachmentRefs(root, options = {}) {
      bindDeferredImages(root);
      root?.querySelectorAll("[data-message-attachment-path]").forEach((btn) => {
        if (btn.dataset.portalAttachmentBound === "1") return;
        btn.dataset.portalAttachmentBound = "1";
        btn.addEventListener("click", (event) => {
          event.preventDefault();
          event.stopPropagation();
          const kind = btn.dataset.messageAttachmentKind || "";
          const path = btn.dataset.messageAttachmentPath || "";
          if (options.onOpen) {
            options.onOpen(kind, path, btn);
            return;
          }
          const previewUrl = kind === "image" && options.previewUrlForPath ? options.previewUrlForPath(path) : "";
          if (previewUrl) openImagePreview(previewUrl, path);
          else void window.PortalUI.copyText(path, window.PortalI18n.t("附件路径"));
        });
      });
      bindImagePreview(root, options);
    }

    function openImagePreview(src, title = "", options = {}) {
      const show = editor => editor.open(src, title || "image", {
        ...options,
        editable: options.editable === true,
        onSave: options.onSave,
      });
      if (window.PortalImageEditor) return show(window.PortalImageEditor);
      return requireImageEditor().then(show).catch(error => window.PortalUI.toast(error.message, "error"));
    }

    function bindImagePreview(root, options = {}) {
      if (window.PortalImageEditor) return window.PortalImageEditor.bind(root, options);
      return requireImageEditor().then(editor => editor.bind(root, options))
        .catch(error => window.PortalUI.toast(error.message, "error"));
    }

    return Object.freeze({
      residentHandoffCards, residentHandoffParts, renderResidentHandoffs, parseForwardReference,
      requireImageEditor, runtimeStatusLabel, RUNTIME_PHASE_STATUS, STATUS_ONLY_RUNTIME_PHASES,
      runtimeActivityPhase, runtimePhaseStatusHtml, runtimeDetailsHtml, responseSourcesHtml,
      requestWorkspacePreview, bindResponseSourcePaths, messageAttachmentRefHtml,
      resourceSupportsTextPreview, loadResourcePreview, bindResourceChips,
      linkifyResourceAddresses, renderMarkdownWithAttachmentRefs, renderMessageContent, bindAttachmentRefs,
      messagePreviewContent, messagePreviewText, renderMessageAttachments, releaseDeferredImages,
      openImagePreview, closeImagePreview, bindLinkPreview, bindImagePreview,
      attachmentPreviewUrl, attachmentKind, mediaPartPath,
    });
  }

  return Object.freeze({
    readableRuntimeText, agentDisplayText, agentDisplayMessage, displayQuote,
    handoffDeliveries,
    createMessageContent, dependencies: DEPENDENCIES, residentHandoffCards, residentHandoffParts,
    parseForwardReference, runtimeStatusLabel, runtimeActivityPhase, requestWorkspacePreview,
    bindResponseSourcePaths, closeImagePreview, bindLinkPreview, attachmentPreviewUrl,
    attachmentKind, mediaPartPath,
  });
})();
