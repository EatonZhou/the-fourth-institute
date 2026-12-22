(() => {
  "use strict";
  function create({ root, onOpen, onSelection, onChange, onChoose, onClose }) {
    root.classList.add("portalFileView");
    const node = (tag, text) => { const el = document.createElement(tag); if (text) el.textContent = text; return el; };
    const status = node("p"), progress = node("span"), body = node("div"), editor = node("textarea");
    const renderRoot = node("div"); body.append(renderRoot);
    body.className = "portalFileDocument";
    editor.className = "portalFileEditor"; editor.setAttribute("aria-label", "文件草稿"); editor.hidden = true;
    status.className = "portalFilePreviewError"; status.setAttribute("role", "status");
    const failure = node("section"), failureTitle = node("h3"), explanation = node("p"), targetLabel = node("p", "目标文件"), targetAddress = node("code"), details = node("details"), reason = node("p"), recovery = node("div");
    failure.className = "portalFilePreviewFailure"; failure.setAttribute("role", "status"); failure.hidden = true;
    targetLabel.className = "portalFilePreviewTargetLabel"; targetAddress.className = "portalFilePreviewTarget";
    recovery.className = "portalFilePreviewRecovery";
    details.append(node("summary", "查看错误详情"), reason);
    failure.append(failureTitle, explanation, targetLabel, targetAddress, recovery, details);
    progress.className = "portalFileSaveStatus"; progress.setAttribute("role", "status");
    root.append(status, progress, failure, body, editor);
    const button = (title, fn, parent = recovery) => { const el = node("button", title); el.classList.add("portalFileControl"); el.type = "button"; el.onclick = fn; parent.append(el); return el; };
    const identityKey = () => {
      const identity = window.PortalIdentity?.peek?.() || {};
      return JSON.stringify([identity.principal?.kind || "user", identity.principal?.id || identity.username || window.PortalIdentity?.username?.() || ""]);
    };
    const ownerIdentity = identityKey();
    let destroyed = false, presented = true, authorized = false, checking = false, address = "";
    let epoch = 0, controller = null, externalSignal = null, verified = null, accessError = "", accessStatus = 0, editError = "", externalUrl = "", rendered = null, session;
    const source = window.PortalAgentPreviewSource.create({
      apiGet: (url, options = {}) => window.PortalAPI.get(url, { ...options, signal: controller?.signal, cache: "no-store" }),
      apiPost: window.PortalAPI.post,
      resourceLoader: (resource, options = {}) => window.PortalResourceChips.loadPreview(resource, { ...options, allowCached: false, readOnly: false, signal: controller?.signal }),
      linkFileUrl: path => `/api/agent-workbench/link-file?path=${encodeURIComponent(path)}`,
    });
    const readable = () => presented && authorized && !destroyed && identityKey() === ownerIdentity;
    const editable = () => readable() && !!verified && source.canEdit(verified);
    let pendingScrollTop;
    function canPositionReader() {
      return readable() && rendered?.ready && body.clientHeight > 0;
    }
    function readingViewport() {
      return renderRoot.querySelector(":scope > [data-portal-pdf-viewer]") || body;
    }
    function readingScrollTop() {
      return pendingScrollTop ?? (canPositionReader() ? readingViewport().scrollTop : undefined);
    }
    function applyScrollTop() {
      if (pendingScrollTop === undefined || !canPositionReader()) return;
      readingViewport().scrollTop = pendingScrollTop;
      pendingScrollTop = undefined;
    }
    function restoreScrollTop(value) {
      if (!Number.isFinite(value) || value < 0) return;
      pendingScrollTop = value;
      applyScrollTop();
    }
    let wordWrap = true;
    const setEditing = value => {
      clearSelection();
      return value ? session.beginEdit() : session.cancelEdit();
    };
    const saveFile = () => session.save({save:({payload,draft}) => source.save(payload,draft)});
    const editHistory = command => { if (!editable()) return; editor.focus(); document.execCommand(command); session.updateDraft(editor.value); };
    const retry = button("重试访问", () => { void revalidate(); });
    const choose = button("打开其他内容", () => onChoose?.(), recovery); choose.hidden = !onChoose;
    const close = button("关闭此展示", () => onClose?.(), recovery); close.hidden = !onClose;
    const link = node("a", "打开原文件 ↗"); link.target = "_blank"; link.rel = "noopener"; link.hidden = true; recovery.append(link);
    function update(state = session?.snapshot() || {}) {
      if (destroyed) return;
      const allowed = readable(), canEdit = editable();
      editor.hidden = !allowed || !state.editing; body.hidden = !allowed || state.editing;
      editor.disabled = !canEdit || state.saving;
      if (allowed && state.editing && editor.value !== state.draft) editor.value = state.draft;
      link.hidden = !allowed || !source.rawUrl(state.payload || {});
      if (externalUrl && presented && identityKey() === ownerIdentity) { link.href = externalUrl; link.textContent = "在原页面打开 ↗"; link.hidden = false; }
      retry.hidden = !presented || (!accessError && !editError) || checking;
      failure.hidden = !presented || !accessError;
      if (accessError) {
        failureTitle.textContent = accessStatus === 403 ? "暂时无法访问此文件" : accessStatus === 404 ? "找不到这个文件" : "暂时无法展示此文件";
        explanation.textContent = accessStatus === 403
          ? "当前账号未获准读取这个文件。权限或文件地址更新后，可以重试；也可以打开其他内容。"
          : accessStatus === 404 ? "文件可能已移动或删除。请核对下方地址，或打开其他内容。"
            : "读取未完成。可以重试，或打开其他内容继续使用展示区。";
        targetAddress.textContent = address; reason.textContent = accessError;
        recovery.prepend(retry);
      } else {
        root.insertBefore(retry, progress);
      }
      status.textContent = accessError ? "" : state.error || state.readError || editError || "";
      progress.textContent = checking ? "核验中" : state.status === "loading" ? "读取中" : state.saving ? "保存中" : state.dirty ? "未保存" : state.editing ? "已保存" : allowed && !canEdit ? "只读" : "";
      progress.title = checking ? "正在核对当前访问权限" : state.dirty ? "有未保存草稿，切换展示会保留" : progress.textContent;
      progress.hidden = !progress.textContent;
      status.hidden = !status.textContent;
      applyScrollTop();
      onChange?.({ ...state, accessStatus: checking ? "checking" : accessError ? "error" : allowed ? "ready" : "hidden" });
    }
    function disposeView() {
      window.PortalPreview.dispose(renderRoot); renderRoot.replaceChildren(); rendered = null; editor.value = "";
    }
    function render(payload) {
      if (!payload || !readable() || rendered?.payload === payload) return;
      const view = {payload, ready:false};
      rendered = view; link.href = source.rawUrl(payload) || "#";
      const handle = window.PortalPreview.render({ root: renderRoot, document: payload,
        onPreviewRequest: request => { if (readable()) onOpen({ view: "preview", target: { address: request.resourceAddress || request.path || request.href } }); },
      });
      handle.promise.then(() => {
        if (rendered !== view) return;
        view.ready = true;
        applyScrollTop();
      }, error => { if (readable() && rendered === view) session.setReadError(error); });
    }
    session = window.PortalDocumentSession.create({ canEdit: editable, onStateChange: update, onPresent: render });
    editor.addEventListener("input", () => { if (editable()) session.updateDraft(editor.value); });
    let selectedText = "";
    const readSelection = () => {
      if (!readable()) return "";
      if (!editor.hidden) return editor.value.slice(editor.selectionStart, editor.selectionEnd);
      const selected = window.getSelection();
      if (!body.contains(selected?.anchorNode) || !body.contains(selected?.focusNode)) return "";
      return String(selected);
    };
    const clearSelection = () => {
      if (!selectedText) return;
      selectedText = "";
      document.removeEventListener("selectionchange", clearStaleSelection);
      onSelection?.(null);
    };
    const clearStaleSelection = () => {
      if (selectedText && selectedText !== readSelection()) clearSelection();
    };
    const selection = () => {
      if (!onSelection) return;
      const text = readSelection();
      if (!text.trim()) return clearSelection();
      if (selectedText === text) return;
      selectedText = text;
      document.addEventListener("selectionchange", clearStaleSelection);
      onSelection({ address, label: session.snapshot().payload?.title || address, text });
    };
    editor.addEventListener("input", clearSelection);
    root.addEventListener("mouseup", selection); root.addEventListener("keyup", selection);
    function invalidate(clear = false) {
      pendingScrollTop = readingScrollTop();
      epoch++; controller?.abort(); authorized = false; checking = false;
      body.querySelectorAll("video,audio").forEach(media => media.pause());
      clearSelection();
      if (clear) disposeView();
      update();
    }
    async function readInitial() {
      const signal = controller?.signal;
      const resource = window.PortalResourceChips.resourceAddressFromPreviewRequest({ resourceAddress: address, href: address });
      if (resource) {
        const payload = await source.reload({ source: "resource", resource_address: resource });
        if (signal?.aborted) throw signal.reason;
        if (!payload || !/^workspace_[a-f0-9]{12}\/file\//.test(resource)) return payload;
        // Resource content capabilities describe UpdateResource, not the file
        // mutation. Resolve the registered Workspace file and check the exact
        // instruction used by the existing DocumentSession source adapter.
        const resolved = await window.PortalInstructionClient.execute("ResolveResource", { address: resource }, { signal });
        const target = resolved?.target, reference = target?.file_reference;
        if (target?.target_kind !== "file" || target.exists !== true || !/^workspace_[a-f0-9]{12}$/.test(reference?.workspace_id || "")) return payload;
        const prefix = `${reference.workspace_id}/file/`;
        if (!target.address?.startsWith(prefix) || !reference.relative_path) return payload;
        let allowed = false;
        try {
          const identity = window.PortalIdentity?.peek?.() || {};
          const principal = identity.principal?.id || identity.username || window.PortalIdentity?.username?.();
          if (!principal) throw new Error("当前身份尚未就绪");
          const permission = await window.PortalInstructionClient.execute("CheckInstructionPermission", {
            principal_id: principal, instruction: "UpdateWorkspaceFile",
            arguments: { address: target.address, content: "" },
          }, { signal });
          allowed = permission?.allowed === true;
        } catch (error) {
          if (signal?.aborted) throw error;
          editError = `文件可读，但无法核对编辑权限：${error.message || error}`;
        }
        // Keep the authenticated resource URLs for reads. The canonical suffix
        // preserves server address escaping; no filesystem path is inferred.
        return source.normalize({ ...payload, source: "lineage-workspace", previewSource: "lineage-workspace",
          workspace_id: reference.workspace_id, rel_path: target.address.slice(prefix.length),
          allows: { UpdateWorkspaceFile: allowed },
        });
      }
      const local = window.PortalFileLinks.describe(address, { allowAnyLocalPath: true });
      if (local?.path) return source.reload({ source: "workspace_link", path: local.path });
      const url = new URL(address, window.location.href);
      if (["http:", "https:"].includes(url.protocol)) externalUrl = url.href;
      throw new Error("此链接不支持内嵌预览，请从原页面打开");
    }
    async function revalidate() {
      invalidate();
      if (destroyed || !presented || !address || externalSignal?.aborted) return;
      const current = epoch;
      accessStatus = 0;
      if (identityKey() !== ownerIdentity) {
        accessError = "当前身份已变化；原草稿已保留，返回原身份后可重试。";
        disposeView(); update(); return { error: new Error(accessError) };
      }
      controller = new AbortController(); checking = true; accessError = ""; editError = ""; update();
      const valid = () => !destroyed && presented && current === epoch && !externalSignal?.aborted && identityKey() === ownerIdentity;
      try {
        // Re-read through the existing authenticated source, never a cached preview.
        // Retain the editing base/version and draft; reauthorization is not a rebase.
        const cached = session.snapshot().payload;
        const fresh = await readInitial();
        if (!valid()) return;
        if (!fresh) throw new Error("当前资源不可预览或已不可读");
        verified = fresh; authorized = true; checking = false;
        if (!cached) await session.open({ key: address, load: async () => fresh });
        if (!valid()) return;
        render(session.snapshot().payload); update();
        return { payload: session.snapshot().payload };
      } catch (error) {
        if (!valid()) return;
        authorized = false; checking = false; accessError = error.message || String(error); accessStatus = Number(error.status || error.statusCode || 0);
        disposeView(); update(); return { error };
      }
    }
    const abort = () => { invalidate(true); };
    async function show(target, { signal } = {}) {
      if (destroyed) return;
      const next = String(target.address || "");
      if (address && next !== address) throw new Error("每个预览历史条目只绑定一个来源");
      address = next; externalSignal?.removeEventListener("abort", abort); externalSignal = signal;
      externalSignal?.addEventListener("abort", abort, { once: true });
      return revalidate();
    }
    const accessChanged = () => { invalidate(true); if (presented) void revalidate(); };
    const focus = () => { if (presented && !document.hidden) void revalidate(); };
    const visibility = () => { if (document.hidden) invalidate(); else focus(); };
    const events = ["portal:identity-changed", "portal:permissions-changed", "portal:history-restored", "portal:history-restored-error"];
    for (const event of events) window.addEventListener(event, accessChanged);
    window.addEventListener("focus", focus); document.addEventListener("visibilitychange", visibility);
    return { show, handlesReadErrors: true, snapshot: session.snapshot, readingScrollTop, restoreScrollTop,
      toolbar() {
        const state = session.snapshot(), allowed = readable(), canEdit = editable();
        return {document:allowed ? state.payload : null,
          download:allowed && state.payload?.capabilities.download
            ? {url:state.payload.downloadUrl,filename:state.payload.downloadName} : null,
          actions:{
            code:{run:() => setEditing(true),disabled:!canEdit || state.saving,active:state.editing},
            visual:{run:() => setEditing(false),disabled:!allowed || state.saving,active:!state.editing},
            save:{run:saveFile,disabled:!canEdit || !state.dirty || state.saving},
            undo:{run:() => editHistory("undo"),disabled:!canEdit || !state.editing || state.saving},
            redo:{run:() => editHistory("redo"),disabled:!canEdit || !state.editing || state.saving},
            wrap:{run:() => { wordWrap = !wordWrap; editor.wrap = wordWrap ? "soft" : "off"; body.classList.toggle("is-nowrap",!wordWrap); update(); },disabled:!allowed,pressed:wordWrap},
          }};
      }, canClose: () => session.guardDiscard(),
      setPresented(value) {
        const next = !!value;
        if (next === presented || destroyed) return;
        presented = next;
        if (!presented) { invalidate(); return; }
        return revalidate();
      },
      destroy() {
        destroyed = true; epoch++; controller?.abort(); externalSignal?.removeEventListener("abort", abort);
        for (const event of events) window.removeEventListener(event, accessChanged);
        window.removeEventListener("focus", focus); document.removeEventListener("visibilitychange", visibility);
        document.removeEventListener("selectionchange", clearStaleSelection);
        root.removeEventListener("mouseup", selection); root.removeEventListener("keyup", selection);
        root.classList.remove("portalFileView"); session.destroy(); disposeView(); root.replaceChildren();
      },
    };
  }
  window.PortalFilePreview = Object.freeze({ create });
})();
