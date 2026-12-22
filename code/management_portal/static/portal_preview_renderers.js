(() => {
  "use strict";

  if (window.PortalPreviewRenderers) return;
  if (!window.PortalPreview || !window.PortalPdfPreview) {
    throw new Error("Preview runtime and PDF renderer must load before portal_preview_renderers.js");
  }

  const registrations = [];
  const esc = value => window.PortalUIPrimitives.escapeHtml(value);

  function versionedUrl(url, document) {
    const clean = String(url || "").trim();
    const version = String(document.version || "").trim();
    const refresh = String(document.previewRefreshId || "").trim();
    if (!clean || (!version && !refresh)) return clean;
    const hash = clean.indexOf("#");
    const base = hash < 0 ? clean : clean.slice(0, hash);
    const query = new URLSearchParams();
    if (version) query.set("_preview_version", version);
    if (refresh) query.set("_preview_refresh", refresh);
    return `${base}${base.includes("?") ? "&" : "?"}${query}${hash < 0 ? "" : clean.slice(hash)}`;
  }

  function previewUrl(document, context) {
    return versionedUrl(
      document.previewUrl
      || document.rawUrl
      || context.rawUrl?.(document)
      || "",
      document,
    );
  }

  function copyDocumentAppearance(sourceDocument, targetDocument) {
    targetDocument.documentElement.className = sourceDocument.documentElement.className;
    targetDocument.body.className = sourceDocument.body.className;
    for (const source of [sourceDocument.documentElement, sourceDocument.body]) {
      for (const attribute of source.attributes) {
        if (attribute.name.startsWith("data-")) {
          const target = source === sourceDocument.body ? targetDocument.body : targetDocument.documentElement;
          target.setAttribute(attribute.name, attribute.value);
        }
      }
    }
    sourceDocument.head.querySelectorAll('link[rel~="stylesheet"], style').forEach(node => {
      const clone = targetDocument.importNode(node, true);
      if (clone.tagName === "LINK") clone.href = node.href;
      targetDocument.head.append(clone);
    });
  }

  function openRenderedDocument(root, options = {}) {
    if (!(root instanceof Element)) return false;
    const target = window.open("about:blank", "_blank");
    if (!target) return false;
    try { target.opener = null; } catch (_error) { /* Browser policy may already isolate it. */ }

    const targetDocument = target.document;
    targetDocument.head.replaceChildren();
    targetDocument.body.replaceChildren();
    copyDocumentAppearance(document, targetDocument);
    targetDocument.title = String(options.title || document.title || window.PortalI18n.t("预览"));

    const main = targetDocument.createElement("main");
    main.className = "portalPreviewLargeView";
    const content = targetDocument.createElement("div");
    const show = node => {
      const preview = targetDocument.importNode(node, true);
      preview.removeAttribute("id");
      preview.classList.add("portalPreviewSurface");
      content.replaceChildren(preview);
    };
    let structuredView;
    target.addEventListener("pagehide", () => structuredView?.dispose(), {once:true});
    const showDocument = payload => {
      if (payload && window.PortalPreviewContract.structuredFormat(payload)) {
        const node = targetDocument.createElement("div");
        content.replaceChildren(node);
        structuredView = renderStructured(node, { ...payload, previewRefreshId: window.PortalUIPrimitives.randomUUID() });
        return;
      }
      if (!payload || !window.PortalPreviewContract.isTextDocument(payload)) {
        throw new Error(window.PortalI18n.t("当前文件没有可用的预览地址。"));
      }
      const node = document.createElement("div");
      renderText(node, { ...payload, previewRefreshId: window.PortalUIPrimitives.randomUUID() }, {});
      show(node);
    };
    if (options.reload) {
      const refresh = targetDocument.createElement("button");
      refresh.className = "portalButton";
      refresh.textContent = window.PortalI18n.t("刷新");
      const read = async () => {
        refresh.disabled = true;
        structuredView?.dispose();
        content.textContent = window.PortalI18n.t("正在加载文档预览…");
        try {
          const payload = await options.reload();
          if (main.isConnected && !target.closed) showDocument(payload);
        } catch (error) {
          content.textContent = window.PortalI18n.text`预览失败：${error?.message || error}`;
        } finally {
          refresh.disabled = false;
        }
      };
      refresh.addEventListener("click", read);
      main.append(refresh);
      main.append(content);
      targetDocument.body.append(main);
      read();
    } else {
      if (options.draft || options.structured) showDocument(options.draft || options.structured);
      else show(root);
      main.append(content);
      targetDocument.body.append(main);
    }
    target.focus?.();
    return true;
  }

  function contentText(document) {
    if (document.contentKind !== "json") return String(document.content || "");
    try { return JSON.stringify(JSON.parse(document.content || ""), null, 2); } catch (_error) { return String(document.content || ""); }
  }

  const CODE_KEYWORDS = Object.freeze({
    python: new Set("and as assert async await break class continue def del elif else except False finally for from global if import in is lambda None nonlocal not or pass raise return True try while with yield".split(" ")),
    shell: new Set("case coproc do done elif else esac fi for function if in select then time until while".split(" ")),
    json: new Set(["false", "null", "true"]),
    jsonl: new Set(["false", "null", "true"]),
    yaml: new Set(["false", "null", "true", "yes", "no", "on", "off"]),
  });

  function codeLanguage(document) {
    if (document.contentKind === "json" || document.contentKind === "jsonl") return document.contentKind;
    const aliases = { yml: "yaml", ndjson: "jsonl", "x-ndjson": "jsonl" };
    const explicitValue = String(document.language || "").trim().toLowerCase();
    const explicit = aliases[explicitValue] || explicitValue;
    if (explicit) return explicit;
    const mediaType = String(document.mediaType || "").split(";", 1)[0].trim().toLowerCase();
    if (mediaType === "application/xml" || mediaType === "text/xml" || mediaType.endsWith("+xml")) return "xml";
    if (["application/yaml", "application/x-yaml", "text/yaml", "text/x-yaml"].includes(mediaType)) return "yaml";
    const path = String(document.path || document.title || "").toLowerCase();
    if (path.endsWith(".json")) return "json";
    if (path.endsWith(".jsonl") || path.endsWith(".ndjson")) return "jsonl";
    if ([".xml", ".xsd", ".xsl", ".xslt"].some(extension => path.endsWith(extension))) return "xml";
    if (path.endsWith(".yaml") || path.endsWith(".yml")) return "yaml";
    if (path.endsWith(".py")) return "python";
    if (path.endsWith(".sh")) return "shell";
    return "plain";
  }

  function codeToken(className, value) {
    return window.PortalI18n.html`<span class="${className}">${esc(value)}</span>`;
  }

  function highlightGenericLine(line, language) {
    const source = String(line || "");
    const keywords = CODE_KEYWORDS[language] || new Set();
    let output = "";
    let index = 0;
    while (index < source.length) {
      const character = source[index];
      if (character === "#" && ["python", "shell", "yaml"].includes(language)) {
        output += codeToken("codeTokenComment", source.slice(index));
        break;
      }
      if (character === '"' || character === "'") {
        const triple = language === "python" && source.slice(index, index + 3) === character.repeat(3);
        const delimiter = triple ? character.repeat(3) : character;
        let end = index + delimiter.length;
        while (end < source.length) {
          if (source[end] === "\\") {
            end += 2;
            continue;
          }
          if (source.slice(end, end + delimiter.length) === delimiter) {
            end += delimiter.length;
            break;
          }
          end += 1;
        }
        const tokenClass = ["json", "jsonl"].includes(language) && /^\s*:/.test(source.slice(end))
          ? "codeTokenProperty"
          : "codeTokenString";
        output += codeToken(tokenClass, source.slice(index, end));
        index = end;
        continue;
      }
      if (language === "shell" && character === "$") {
        const variable = source.slice(index).match(/^\$(?:\{[^}]*\}|[A-Za-z_][A-Za-z0-9_]*|[0-9@*#?$!_-])/);
        if (variable) {
          output += codeToken("codeTokenProperty", variable[0]);
          index += variable[0].length;
          continue;
        }
      }
      if (/[A-Za-z_]/.test(character)) {
        const identifier = source.slice(index).match(/^[A-Za-z_][A-Za-z0-9_]*/)?.[0] || character;
        output += keywords.has(identifier) ? codeToken("codeTokenKeyword", identifier) : esc(identifier);
        index += identifier.length;
        continue;
      }
      if (/\d/.test(character) || (character === "-" && /\d/.test(source[index + 1] || ""))) {
        const number = source.slice(index).match(/^-?(?:0[xob][0-9A-Fa-f_]+|\d[\d_]*(?:\.\d[\d_]*)?(?:[eE][+-]?\d+)?)/)?.[0] || character;
        output += codeToken("codeTokenNumber", number);
        index += number.length;
        continue;
      }
      output += esc(character);
      index += 1;
    }
    return output;
  }

  function commentIndex(source, marker) {
    let quote = "";
    for (let index = 0; index < source.length; index += 1) {
      const character = source[index];
      if (quote) {
        if (character === "\\") index += 1;
        else if (character === quote) quote = "";
        continue;
      }
      if (character === '"' || character === "'") quote = character;
      else if (source.startsWith(marker, index)) return index;
    }
    return -1;
  }

  function highlightYamlLine(line) {
    const source = String(line || "");
    const commentAt = commentIndex(source, "#");
    const body = commentAt >= 0 ? source.slice(0, commentAt) : source;
    const comment = commentAt >= 0 ? source.slice(commentAt) : "";
    const keyMatch = body.match(/^(\s*(?:-\s+)?)([^'"{}\[\],][^:]*?)(\s*:)(.*)$/);
    const rendered = keyMatch && keyMatch[2].trim()
      ? esc(keyMatch[1]) + codeToken("codeTokenProperty", keyMatch[2]) + esc(keyMatch[3]) + highlightGenericLine(keyMatch[4], "yaml")
      : highlightGenericLine(body, "yaml");
    return rendered + (comment ? codeToken("codeTokenComment", comment) : "");
  }

  function highlightXmlTag(tag) {
    if (tag.startsWith("<!--")) return codeToken("codeTokenComment", tag);
    if (tag.startsWith("<![CDATA[")) return codeToken("codeTokenString", tag);
    let output = "";
    let index = 0;
    let tagNameSeen = false;
    while (index < tag.length) {
      const character = tag[index];
      if (character === '"' || character === "'") {
        let end = index + 1;
        while (end < tag.length && tag[end] !== character) end += tag[end] === "\\" ? 2 : 1;
        end = Math.min(tag.length, end + 1);
        output += codeToken("codeTokenString", tag.slice(index, end));
        index = end;
        continue;
      }
      if (/[A-Za-z_:]/.test(character)) {
        const identifier = tag.slice(index).match(/^[A-Za-z_:][A-Za-z0-9_.:-]*/)?.[0] || character;
        output += codeToken(tagNameSeen ? "codeTokenProperty" : "codeTokenTag", identifier);
        tagNameSeen = true;
        index += identifier.length;
        continue;
      }
      output += esc(character);
      index += 1;
    }
    return output;
  }

  function highlightXmlLine(line) {
    const source = String(line || "");
    let output = "";
    let index = 0;
    const tags = /<!--[\s\S]*?-->|<!\[CDATA\[[\s\S]*?\]\]>|<[^>]*>/g;
    for (const match of source.matchAll(tags)) {
      output += esc(source.slice(index, match.index));
      output += highlightXmlTag(match[0]);
      index = Number(match.index) + match[0].length;
    }
    return output + esc(source.slice(index));
  }

  function highlightCodeLine(line, language) {
    if (language === "xml") return highlightXmlLine(line);
    if (language === "yaml") return highlightYamlLine(line);
    return highlightGenericLine(line, language);
  }

  function lineRowsHtml(document, context) {
    const source = contentText(document) || window.PortalI18n.t("（空文件）");
    const basePath = document.path || "";
    const language = ["code", "json", "jsonl"].includes(document.contentKind) ? codeLanguage(document) : "";
    const rows = source.split("\n").map((line, index) => {
      const number = index + 1;
      const body = document.contentKind === "markdown"
        ? (String(line).trim() ? (context.renderMarkdown?.(line, { basePath }) || window.MD?.render?.(line, { basePath }) || esc(line)) : "&nbsp;")
        : language
          ? (highlightCodeLine(line, language) || "&nbsp;")
          : esc(line) || "&nbsp;";
      return window.PortalI18n.html`<div class="previewLine" data-preview-line="${number}" tabindex="-1"><div class="previewLineNo" aria-hidden="true">${number}</div><div class="previewLineContent">${body}</div></div>`;
    }).join("");
    return window.PortalI18n.html`<div class="previewLineTable${document.contentKind === "markdown" ? " previewMarkdownLines markdownBody" : ""}" data-preview-line-content${language ? ` data-preview-language="${esc(language)}"` : ""}>${rows}</div>`;
  }

  function splitMarkdownFrontMatter(content) {
    const source = String(content || "");
    const match = source.match(/^\uFEFF?---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/);
    if (!match) return { body: source, metadata: "" };
    return {
      body: source.slice(match[0].length).replace(/^\r?\n/, ""),
      metadata: match[1],
    };
  }

  function markdownVisualHtml(document, context) {
    const source = splitMarkdownFrontMatter(document.content);
    const markdownOptions = {
      basePath: document.basePath || document.path,
      resolveImagePath: resourceImagePathResolver(document),
    };
    const renderMarkdown = value => context.renderMarkdown?.(value, markdownOptions)
      || window.MD?.render?.(value, markdownOptions)
      || esc(value);
    const body = `<article class="markdownBody">${renderMarkdown(source.body || window.PortalI18n.t("（空文件）"))}</article>`;
    if (!source.metadata) return body;
    const knowledgeMetadata = /^\s*kb_id\s*:/m.test(source.metadata);
    const metadata = source.metadata.split("\n").map(highlightYamlLine).join("\n");
    return `<details class="previewFrontMatter" data-preview-front-matter>
      <summary><span>${window.PortalI18n.t(knowledgeMetadata ? "知识库文件信息" : "文件信息")}</span><span class="previewFrontMatterType">YAML</span></summary>
      <pre class="previewFrontMatterContent"><code data-preview-language="yaml">${metadata}</code></pre>
    </details>${body}`;
  }

  function resourceImagePathResolver(document = {}) {
    const links = document.attributes?.links || document.links || {};
    const candidates = Object.values(links).flatMap(value => Array.isArray(value) ? value : [value]);
    const paths = [...new Set(candidates.map(value => window.PortalFileLinks?.describe?.(value)?.path || "")
      .filter(path => path.startsWith("/") || /^[A-Za-z]:[\\/]/.test(path)))];
    return rawPath => {
      const raw = String(rawPath || "").trim().replace(/^\.\//, "");
      if (!raw) return "";
      if (raw.startsWith("/") || /^[A-Za-z]:[\\/]/.test(raw)) return raw;
      const exact = paths.filter(path => path === raw || path.endsWith(`/${raw}`));
      if (exact.length === 1) return exact[0];
      const basename = raw.split("/").at(-1);
      const byName = paths.filter(path => path.split("/").at(-1) === basename);
      return byName.length === 1 ? byName[0] : "";
    };
  }

  function enhanceRenderedText(root, document, context) {
    window.PortalResourceChips?.enhance?.(root, {
      ...(context.resourceChipOptions || {}),
      onResourcePreview: context.onResourcePreview || context.onPreviewRequest,
    });
    context.bindLinks?.(root, document);
    return {};
  }

  function register(renderer) {
    registrations.push(window.PortalPreview.registerRenderer(renderer));
  }

  function explanationAddress(document) {
    const address = String(document.resource_address || document.address || "");
    if (document.source !== "resource" || document.contentKind !== "json"
      || !/^workspace_[0-9a-f]{12}\/file\/.+/.test(address)) return "";
    try {
      const value = JSON.parse(document.content);
      return value && Number.isSafeInteger(value.revision) && value.revision > 0
      && typeof value.title === "string" && value.title.trim() && value.title.length <= 300
      && [value.video, value.video_plan, value.interaction, value.supplement].some(ref =>
        typeof ref?.address === "string" && /^workspace_[0-9a-f]{12}\/file\/.+/.test(ref.address)
        && typeof ref.sha256 === "string" && /^[a-f0-9]{64}$/.test(ref.sha256)) ? address : "";
    } catch (_) { return ""; }
  }

  const asset = (name, global) => window.PortalUIPrimitives.loadAsset(`/static/${name}`, global ? {ready:()=>Boolean(window[global])} : {});
  for (const [kind, script, global, css] of [
    ["preview", "portal_file_preview.js", "PortalFilePreview", "portal_file_preview.css"],
    ["explanation", "home_explanation.js", "PortalHomeExplanationView", "home_explanation.css"],
    ["map", "home_map_view.js", "PortalHomeMapView", "project_map.css"],
    ["frontier", "home_map_view.js", "PortalHomeMapView", "project_map.css"],
  ]) window.PortalPreview.registerPresentation(kind, async options => {
    options.signal?.throwIfAborted();
    await asset("portal_display_protocol.js", "PortalDisplayProtocol");
    if (kind === "map" || kind === "frontier") {
      for (const [file, name] of [["project_common.js","PortalProjectCommon"],["project_map_layout.js","PortalProjectMapLayout"],
        ["project_map_drawer.js","PortalProjectMapDrawer"],["project_map.js","PortalProjectMap"]]) await asset(file, name);
    }
    if (kind === "explanation") await Promise.all([asset("markdown.js", "MD"),
      asset("portal_instruction_client.js", "PortalInstructionClient")]);
    await Promise.all([asset(css), asset(script, global)]);
    // Loading assets is shared; mounting belongs only to the live request.
    options.signal?.throwIfAborted();
    return window[global].create(options);
  });

  window.PortalPreview.registerPresentation("report", async options => {
    const {loadFeatureModule} = await import("/static/portal_feature_modules.js");
    await asset("portal_display_protocol.js", "PortalDisplayProtocol");
    await asset("markdown.js", "MD");
    const presenter = await loadFeatureModule("report");
    await asset("home_report.css");
    options.signal?.throwIfAborted();
    return presenter.create(options);
  });

  // These descriptors contain an intent, not trusted HTML or permission. Each
  // presenter performs its normal authorized, version-pinned source reads.
  register({id:"display", priority:110, accepts:document => document.source === "display" && !!document.displayIntent,
    render(root, document, context) {
      const controller = new AbortController(); let view;
      root.className = "previewBox";
      const promise = (async () => {
        const intent = window.PortalDisplayProtocol.normalizeIntent(document.displayIntent);
        view = await window.PortalPreview.createPresentation(intent.view, {root, signal:controller.signal,
          onOpen: value => context.onPreviewRequest(window.PortalDisplayProtocol.previewRequest(value)),
        });
        if (controller.signal.aborted) { view.destroy(); return; }
        const origin = document.messageOrigin;
        const originKey = origin && intent.view === "report" ? await window.PortalDisplayProtocol.messageOriginKey(origin,intent) : undefined;
        return view.show(intent.target, {view:intent.view, quality:intent.quality, signal:controller.signal,
          readOnly:intent.target?.kind === "report", originKey,
          ...(origin ? {originContext:{resident_id:origin.residentId,message_id:origin.messageId,fence_index:origin.fenceIndex}} : {})});
      })();
      return {promise, dispose() {controller.abort();view?.destroy();}};
    },
  });

  register({
    id: "explanation",
    priority: 86,
    accepts: document => Boolean(explanationAddress(document)),
    render(root, document, context) {
      const controller = new AbortController();
      let view;
      root.className = "previewBox";
      root.textContent = window.PortalI18n.t("正在读取解释页…");
      const promise = (async () => {
        const {sha256} = await import("/static/portal_sha256.js");
        const digest = await sha256(new TextEncoder().encode(document.content));
        if (controller.signal.aborted) return;
        view = await window.PortalPreview.createPresentation("explanation", {root, signal:controller.signal,
          onOpen: value => context.onPreviewRequest?.(window.PortalDisplayProtocol.previewRequest(value))});
        if (controller.signal.aborted) {view.destroy();return;}
        await view.show({ address: explanationAddress(document), sha256: digest }, { signal: controller.signal });
      })();
      return { promise, dispose() { controller.abort(); view?.destroy(); } };
    },
  });

  // A formal report is JSON for reading/export, but its visual presentation is
  // owned by the report component. Do not interpret arbitrary JSON as a report.
  function reportAddress(document) {
    if (document.source !== "resource" || document.resource_type !== "report") return null;
    return /^(report_[0-9a-f]{12})(?:\/revision\/([1-9][0-9]*))?$/.exec(
      String(document.resource_address || document.address || document.path || ""),
    );
  }

  register({
    id: "report",
    priority: 85,
    accepts: document => Boolean(reportAddress(document)),
    render(root, document) {
      const address = reportAddress(document);
      const snapshot = JSON.parse(document.content);
      const revision = snapshot?.revision;
      if (!snapshot || snapshot.report_id !== address[1]
        || !Number.isSafeInteger(revision) || revision < 1
        || (address[2] && String(revision) !== address[2])) {
        throw new Error(window.PortalI18n.t("汇报版本与资源地址不一致，请刷新后重试。"));
      }
      const controller = new AbortController(); let view;
      root.className = "previewBox reportPreview";
      const promise = (async () => {
        view = await window.PortalPreview.createPresentation("report", {root, signal:controller.signal,
          onOpen:value => window.PortalPreview.request(window.PortalDisplayProtocol.previewRequest(value))});
        if (controller.signal.aborted) {view.destroy();return;}
        return view.show({kind:"report",id:address[1],revision}, {view:"report",readOnly:true,signal:controller.signal});
      })();
      return {promise, dispose() {controller.abort();view?.destroy();}};
    },
  });

  register({
    id: "remote-link",
    priority: 100,
    accepts: document => document.contentKind === "remote-link" || document.source === "remote_link_card",
    render(root, document) {
      const href = String(document.href || document.path || "").trim();
      const label = String(document.title || "").trim();
      let target = "";
      try {
        const resolved = new URL(href, window.location.href);
        if (["http:", "https:", "mailto:"].includes(resolved.protocol)) target = resolved.href;
      } catch (_error) {}
      let display = target || href;
      try { display = decodeURI(display); } catch (_error) {}
      const canOpen = Boolean(target);
      root.className = "previewBox markdownBody";
      root.innerHTML = window.PortalI18n.html`<div class="linkPreviewCard">
        <div class="linkPreviewLabel">Link</div>
        ${label && label !== display ? window.PortalI18n.html`<div>${esc(label)}</div>` : ""}
        <div class="linkPreviewUrl">${esc(display || window.PortalI18n.t("（空链接）"))}</div>
        <div class="linkPreviewHint">这是网页链接；Portal 保持当前工作区并允许单独打开。</div>
        <div class="linkPreviewActions">
          ${canOpen ? '<button class="portalButton is-primary" type="button" data-preview-link-open>Open</button>' : ""}
          <button class="portalButton" type="button" data-preview-link-copy>Copy</button>
        </div>
      </div>`;
      root.querySelector("[data-preview-link-copy]")?.addEventListener("click", () => window.PortalUI.copyText(target || href, "Link"));
      root.querySelector("[data-preview-link-open]")?.addEventListener("click", () => window.open(target, "_blank", "noopener,noreferrer"));
    },
  });

  register({
    id: "directory",
    priority: 90,
    accepts: document => document.contentKind === "directory",
    render(root, document) {
      root.className = "previewBox";
      const children = Array.isArray(document.children) ? document.children : [];
      root.innerHTML = window.PortalI18n.html`<pre>${esc(children.length ? children.map(child => {
        const kind = child.type || child.kind || "";
        const path = child.path || child.rel_path || child.name || "";
        return `${kind}  ${path}${child.size ? `  ${child.size}` : ""}`;
      }).join("\n") : window.PortalI18n.t("目录为空。"))}</pre>`;
    },
  });

  register({
    id: "pdf",
    priority: 80,
    accepts: document => document.contentKind === "pdf" || (document.contentKind === "office" && Boolean(document.previewUrl)),
    render(root, document, context) {
      const url = previewUrl(document, context);
      root.className = String(context.pdfRootClass || "previewBox pdfPreview");
      root.innerHTML = window.PortalI18n.html`<div class="${esc(context.pdfViewerClass || "previewPdfViewer")}" data-portal-pdf-viewer></div>`;
      const viewer = root.querySelector("[data-portal-pdf-viewer]");
      if (!url) {
        viewer.textContent = window.PortalI18n.t("当前文件没有可用的预览地址。");
        return {};
      }
      const controller = window.PortalPdfPreview.render({
        root: viewer,
        url,
        title: document.title || document.path,
        loadingMessage: window.PortalPreviewContract.supportsOfficePreview(document)
          ? window.PortalI18n.t("正在加载文档预览…") : "",
        errorMessage: window.PortalPreviewContract.supportsOfficePreview(document)
          ? window.PortalI18n.t("文档预览失败，请稍后重试或下载原文件查看。") : "",
        timeoutMessage: window.PortalPreviewContract.supportsOfficePreview(document)
          ? window.PortalI18n.t("文档转换超时，请下载原文件查看。") : "",
        version: document.version,
        statusClass: context.pdfStatusClass || "previewPdfStatus",
        pageClass: context.pdfPageClass || "previewPdfPage",
        textLayerClass: context.pdfTextLayerClass || "textLayer",
        // Zoom is relative to fit. Absolute floors can clip wide slides even at 100%.
        minPageWidth: context.pdfMinPageWidth ?? 1,
        maxPageWidth: context.pdfMaxPageWidth,
        minScale: context.pdfMinScale ?? 0,
        maxScale: context.pdfMaxScale ?? 4,
        scaleMultiplier: 1,
        horizontalPadding: context.pdfHorizontalPadding,
        outputScale: context.pdfOutputScale,
        onPage: context.onPdfPage,
        onReady: context.onPdfReady,
        onError: context.onPdfError,
      });
      const zoom = window.PortalPreview.mountZoom({
        root,
        viewport: viewer,
        min: context.previewZoomMin ?? 0.5,
        max: context.previewZoomMax ?? 4,
        step: context.previewZoomStep ?? 0.1,
        enabled: false,
        captureAnchor: point => controller.captureAnchor(point),
        retargetAnchor: (anchor, point) => controller.retargetAnchor(anchor, point),
        restoreAnchor: anchor => controller.restoreAnchor(anchor),
        restoreOnChange: false,
        onChange: (value, { point, anchor }) => controller.previewGestureScale({
          scaleMultiplier: value,
          point,
          anchor,
        }),
        onCommit: async (value, { anchor, restoreAnchor }) => {
          controller.commitGestureScale({ scaleMultiplier: value });
          if (anchor) restoreAnchor(anchor);
          await controller.redraw();
        },
        onError: context.onPdfError,
      });
      let resizeTimer;
      let width = viewer.clientWidth;
      const resizeObserver = typeof ResizeObserver === "function" ? new ResizeObserver(() => {
        if (!viewer.clientWidth || viewer.clientWidth === width) return;
        clearTimeout(resizeTimer);
        resizeTimer = setTimeout(() => {
          if (!viewer.clientWidth || viewer.clientWidth === width) return;
          width = viewer.clientWidth;
          const anchor = controller.captureAnchor();
          if (!controller.previewScale({ scaleMultiplier: zoom.zoom() })) return;
          if (anchor) controller.restoreAnchor(anchor);
          controller.redraw().catch(error => context.onPdfError?.(error));
        }, 120);
      }) : null;
      const promise = controller.promise.then(pdf => {
        zoom.setEnabled(Boolean(pdf));
        if (pdf) resizeObserver?.observe(viewer);
        return pdf;
      });
      return {
        dispose() {
          resizeObserver?.disconnect();
          clearTimeout(resizeTimer);
          zoom.dispose();
          controller.cancel();
        },
        promise,
      };
    },
  });

  register({
    id: "media",
    priority: 70,
    accepts: document => ["image", "video", "audio"].includes(document.contentKind),
    render(root, document, context) {
      const url = previewUrl(document, context);
      root.className = "previewBox mediaPreview";
      if (!url) {
        root.textContent = window.PortalI18n.t("当前媒体文件没有可用的预览地址。");
        return;
      }
      if (document.contentKind === "image") {
        // Standalone media follows the zoom stage, not inline Markdown size limits.
        root.innerHTML = window.PortalI18n.html`<div class="portalPreviewZoomViewport" data-preview-zoom-viewport><div class="portalPreviewImageStage" data-preview-image-stage><img class="previewMedia" src="${esc(url)}" alt="${esc(document.title)}" title="${esc(document.title)}" data-portal-preview-image="${esc(url)}" /></div></div>`;
        const viewport = root.querySelector("[data-preview-zoom-viewport]");
        const stage = root.querySelector("[data-preview-image-stage]");
        const image = root.querySelector("[data-portal-preview-image]");
        let imageReady = false;
        let activeZoom = 1;
        const stableCssPixel = value => Math.round(Math.max(1, value) * 64) / 64;
        const applyScale = value => {
          activeZoom = value;
          if (!imageReady || !image.naturalWidth || !image.naturalHeight) return false;
          const viewportBounds = viewport.getBoundingClientRect();
          const availableWidth = Math.max(1, viewportBounds.width);
          const availableHeight = Math.max(1, viewportBounds.height);
          const fitScale = Math.min(
            1,
            availableWidth / image.naturalWidth,
            availableHeight / image.naturalHeight,
          );
          const nextWidth = `${stableCssPixel(image.naturalWidth * fitScale * value)}px`;
          const nextHeight = `${stableCssPixel(image.naturalHeight * fitScale * value)}px`;
          const changed = stage.style.width !== nextWidth || stage.style.height !== nextHeight;
          if (stage.style.width !== nextWidth) stage.style.width = nextWidth;
          if (stage.style.height !== nextHeight) stage.style.height = nextHeight;
          return changed;
        };
        const zoom = window.PortalPreview.mountZoom({
          root,
          viewport,
          min: context.previewZoomMin ?? 0.25,
          max: context.previewZoomMax ?? 6,
          step: context.previewZoomStep ?? 0.1,
          enabled: false,
          onChange: applyScale,
        });
        const resizeFrames = window.PortalPreview.createFrameCoalescer(
          () => applyScale(activeZoom),
        );
        const markReady = () => {
          if (imageReady) return;
          imageReady = true;
          zoom.setEnabled(true);
          applyScale(activeZoom);
        };
        image.addEventListener("load", markReady, { once: true });
        if (image.complete && image.naturalWidth) markReady();
        const resizeObserver = typeof ResizeObserver === "function"
          ? new ResizeObserver(() => resizeFrames.schedule(activeZoom))
          : null;
        if (resizeObserver) {
          try {
            resizeObserver.observe(viewport, { box: "border-box" });
          } catch (_error) {
            resizeObserver.observe(viewport);
          }
        }
        window.PortalImageEditor?.bind(root, { title: document.title, editable: false });
        return {
          dispose() {
            image.removeEventListener("load", markReady);
            resizeObserver?.disconnect?.();
            resizeFrames.dispose();
            zoom.dispose();
          },
        };
      } else if (document.contentKind === "video") {
        root.innerHTML = window.PortalI18n.html`<video class="previewMedia previewVideo" src="${esc(url)}" controls playsinline preload="metadata"></video>`;
        const video = root.querySelector("video");
        return {
          dispose() {
            video.pause();
            video.removeAttribute("src");
            video.load();
          },
        };
      } else {
        root.innerHTML = window.PortalI18n.html`<audio class="previewMedia previewAudio" src="${esc(url)}" controls preload="metadata"></audio>`;
      }
    },
  });

  register({
    id: "step",
    priority: 65,
    accepts: document => document.contentKind === "step",
    render(root, document, context) {
      const controller = new AbortController();
      let view;
      root.className = "previewBox";
      root.textContent = window.PortalI18n.t("正在加载 3D 预览…");
      const promise = Promise.all([
        asset("portal_step_preview.js", "PortalStepPreview"),
        asset("portal_step_preview.css"),
      ]).then(() => {
        if (controller.signal.aborted) return;
        view = window.PortalStepPreview.mount(root, {
          url: versionedUrl(document.rawUrl || context.rawUrl?.(document), document),
          filename: document.downloadName,
          downloadUrl: document.downloadUrl,
        });
        return view.promise;
      });
      return { promise, dispose() { controller.abort(); view?.dispose(); } };
    },
  });

  function renderStructured(root, document, context = {}) {
    const controller = new AbortController();
    const format = window.PortalPreviewContract.structuredFormat(document);
    const inline = window.PortalPreviewContract.isTextDocument(document)
      && ["csv", "tsv", "jsonl", "notebook", "patch", "mermaid"].includes(format);
    const grid = !["notebook", "patch", "mermaid"].includes(format);
    const style = grid ? "portal_sheet_preview.css" : "portal_structured_preview.css";
    root.className = grid ? "previewBox sheetPreview" : "previewBox structuredPreview";
    root.textContent = window.PortalI18n.t("正在加载文档预览…");
    const owner = root.ownerDocument;
    if (owner !== window.document && !owner.head.querySelector(`link[href*="${style}"]`)) {
      const link = owner.createElement("link");
      link.rel = "stylesheet";
      link.href = new URL("/static/" + style, window.location.href).href;
      owner.head.append(link);
    }
    const assets = [asset("portal_structured_preview.js", "PortalStructuredPreview"), asset(style)];
    if (grid) assets.push(asset("portal_sheet_preview.js", "PortalSheetPreview"));
    if (format === "notebook" || format === "mermaid") assets.push(asset("markdown.js", "MD"));
    const promise = Promise.all(assets).then(() => {
      if (controller.signal.aborted) return;
      return window.PortalStructuredPreview.mount(root, {
        format, content: inline ? document.content : undefined,
        url: versionedUrl(document.rawUrl || context.rawUrl?.(document) || document.downloadUrl, document),
        truncated: inline && document.truncated, signal: controller.signal,
        basePath: document.basePath || document.path,
        source: (node, content) => renderText(node, {...document, content,
          contentKind: format === "jsonl" ? "jsonl" : "text"}, context),
      });
    }).catch(() => {
      if (!controller.signal.aborted) root.textContent = window.PortalI18n.t("无法读取预览，请下载原文件查看。");
    });
    return { promise, dispose() { controller.abort(); } };
  }

  register({
    id: "structured",
    priority: 82,
    accepts: document => Boolean(window.PortalPreviewContract.structuredFormat(document)),
    render: renderStructured,
  });

  function renderText(root, document, context) {
    const language = ["code", "json", "jsonl"].includes(document.contentKind) ? codeLanguage(document) : "";
    root.className = document.contentKind === "markdown"
      ? "previewBox markdownBody"
      : language
        ? "previewBox codePreview"
        : "previewBox";
    if (language) root.dataset.previewLanguage = language;
    if (document.contentKind === "markdown" && context.markdownLayout !== "lines") {
      const html = markdownVisualHtml(document, context);
      if (!document.previewRefreshId) {
        root.innerHTML = html;
      } else {
        // Figures can change independently of the Markdown. Set both URLs before
        // inserting the image, so the thumbnail and its zoom view use the same bytes.
        const template = root.ownerDocument.createElement("template");
        template.innerHTML = html;
        for (const image of template.content.querySelectorAll("img[data-portal-preview-image]")) {
          const src = image.getAttribute("src") || "";
          if (!/^\/api\/(?:resources\/content|agent-workbench\/link-file-raw)\?/.test(src)) continue;
          const url = versionedUrl(src, { previewRefreshId: document.previewRefreshId });
          image.setAttribute("src", url);
          image.dataset.portalPreviewImage = url;
        }
        root.replaceChildren(template.content);
      }
    } else {
      root.innerHTML = lineRowsHtml(document, context);
    }
    return enhanceRenderedText(root, document, context);
  }

  register({
    id: "text",
    priority: 50,
    accepts: document => window.PortalPreviewContract.isTextDocument(document),
    render: renderText,
  });

  register({
    id: "unsupported",
    priority: -1000,
    accepts: () => true,
    render(root, document, context) {
      root.className = "previewBox";
      const url = document.downloadUrl || document.rawUrl || context.rawUrl?.(document) || "";
      const message = document.previewUnavailableReason
        || document.preview_unavailable_reason
        || context.unsupportedText
        || window.PortalI18n.t("当前文件种类不支持预览。");
      const size = Number(document.size ?? document.size_bytes);
      const details = [document.mediaType, Number.isFinite(size) && size >= 0 ? `${size.toLocaleString()} B` : ""].filter(Boolean).join(" · ");
      root.innerHTML = window.PortalI18n.html`<div class="previewWelcome"><span data-portal-icon="file" aria-hidden="true"></span><strong>${esc(document.name || document.downloadName || document.title)}</strong><span>${esc(details)}</span><span>${esc(message)}</span>${url ? window.PortalI18n.html`<a class="portalButton">下载文件</a>` : ""}</div>`;
      if (url) window.PortalPreview.configureDownloadLink(root.querySelector("a"), { url, filename: document.downloadName });
    },
  });

  window.PortalPreviewRenderers = Object.freeze({
    dispose() {
      registrations.splice(0).forEach(unregister => unregister());
    },
    openRenderedDocument,
    previewUrl,
  });
})();
