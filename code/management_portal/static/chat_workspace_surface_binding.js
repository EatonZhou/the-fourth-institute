// Generated from the matching .mjs by build_portal_classic_scripts.py.
window.ResidentChatSurface ??= (() => {
  function isInterruptedResidentRequest(error) {
    if (Number(error?.status)) return false;
    return (error?.name === "TypeError" && /fetch|load|network/i.test(error?.message || ""))
      || error?.name === "NetworkError" || error?.name === "TimeoutError";
  }

  // One discussion host resolves and prepares one resource target at a time.
  // The panel owns the installed Resident protocol and its target revision.
  class ResidentChatSurface {
    static resourceDiscussion({
      read = (name, args) => window.PortalInstructionClient.execute(name, args),
      write = (name, args) => window.PortalInstructionClient.execute(name, args, {
        idempotencyKey: window.PortalUIPrimitives.randomUUID(),
      }),
      includeEmptyMessage = false,
      readIncompleteReceipt = false,
    } = {}) {
      const address = target => ({
        kb_id: target.kb_id || "",
        ...(target.project_id ? { project_id: target.project_id } : {}),
      });
      const resolveResident = target => read("GetKnowledgeChat", address(target));
      async function prepare(target, purpose, payload) {
        const args = { ...address(target), purpose };
        const message = payload?.text || payload?.plainText;
        if (message || (payload && includeEmptyMessage)) args.message = message;
        const receipt = await write("PrepareKnowledgeChat", args);
        return readIncompleteReceipt && !receipt.chat_workspace ? resolveResident(target) : receipt;
      }
      return {
        resourceProjectContext: true,
        resolveResident,
        resolveBeforeSend: (target, payload) => prepare(target, "send", payload),
        resolveBeforeSettings: target => prepare(target, "settings"),
      };
    }

    constructor(panel) {
      this.panel = panel;
      this.revision = 0;
      this.target = null;
      this.pending = null;
      this.initialContext = null;
      this.projectContext = null;
      this.selectedProjectId = "";
      this.preparation = null;
      this.disposed = false;
    }

    get preparing() { return this.preparation !== null; }

    invalidate() {
      if (this.preparing && !this.disposed) this.panel.workspace.setBusy(false);
      this.preparation = null;
      this.revision += 1;
      this.target = null;
      this.pending = null;
      this.initialContext = null;
    }

    destroy() {
      this.disposed = true;
      this.invalidate();
      this.projectContextControl?.remove();
    }

    requireProjectSelection() {
      if (this.projectContext?.selection_required && !this.selectedProjectId) {
        this.projectContextControl?.querySelector("select")?.focus();
        throw new Error(window.PortalI18n.t("请选择讨论背景项目，或选择仅当前资源。"));
      }
    }

    projectSurfaceTarget(target) {
      return this.panel.options.resourceProjectContext && this.selectedProjectId
        ? { ...target, project_id: this.selectedProjectId } : target;
    }

    updateProjectContext(context) {
      if (!this.panel.options.resourceProjectContext || this.disposed) return;
      this.projectContext = context || null;
      this.selectedProjectId = String(context?.selected_project_id || "");
      this.renderProjectContext();
    }

    renderProjectContext() {
      if (!this.panel.options.resourceProjectContext || this.disposed) return;
      if (!this.projectContextControl) {
        const label = document.createElement("label");
        label.className = "paneNote";
        label.dataset.resourceProjectContext = "";
        label.append(document.createTextNode(window.PortalI18n.t("讨论背景项目") + " "));
        const select = document.createElement("select");
        select.className = "portalSelect";
        select.setAttribute("aria-label", window.PortalI18n.t("讨论背景项目"));
        select.addEventListener("change", () => {
          if (this.preparing) return;
          this.selectedProjectId = select.value;
        });
        label.append(select);
        this.panel.workspace.root.querySelector(".chatHead")?.after(label);
        this.projectContextControl = label;
      }
      this.projectContextControl.hidden = !this.projectContext;
      const select = this.projectContextControl.querySelector("select");
      const projects = this.projectContext?.projects || [];
      select.replaceChildren();
      const add = (value, title) => {
        const option = document.createElement("option");
        option.value = value; option.textContent = title; select.append(option);
      };
      if (!this.selectedProjectId) add("", window.PortalI18n.t("请选择项目或仅当前资源"));
      projects.forEach(project => add(project.project_id, project.title || project.project_id));
      add("@none", window.PortalI18n.t("仅当前资源"));
      select.value = this.selectedProjectId;
      select.disabled = this.preparing;
    }

    async open(surfaceTarget = {}, options = {}) {
      if (typeof this.panel.options.resolveResident !== "function") {
        throw new Error("ResidentChatPanel surface binding requires resolveResident");
      }
      const requested = Object.freeze({ ...(surfaceTarget || {}) });
      if (
        options.force !== true
        && this.target
        && JSON.stringify(this.target) === JSON.stringify(requested)
        && (this.panel.workspace.target().resident_id || (this.panel.options.resourceProjectContext && this.panel.detail?.binding_state === "unbound"))
      ) {
        return this.panel.detail;
      }
      this.invalidate();
      const revision = this.revision;
      this.updateProjectContext(null);
      void this.panel.setResident("", { load: false });
      const binding = { revision, targetRevision: this.panel.targetRevision };
      this.pending = binding;
      this.panel.workspace.setLoading("正在解析当前页面的 Resident 和对话…");
      const isCurrent = () => revision === this.revision && binding.targetRevision === this.panel.targetRevision;
      try {
        const detail = await this.panel.options.resolveResident(requested, this.panel, options);
        if (!isCurrent()) return null;
        this.updateProjectContext(detail?.project_context);
        const residentId = String(
          detail?.resident_id
          || detail?.resident?.resident_id
          || (detail?.chat_workspace?.target?.kind === "resident" ? detail.chat_workspace.target.id : "")
          || "",
        ).trim();
        if (!residentId) {
          if (detail?.binding_state !== "unbound" || !this.panel.options.resolveBeforeSend) {
            throw new Error("Resident Chat surface did not resolve resident_id");
          }
          this.target = requested;
          this.panel.detail = detail;
          this.initialContext = this.panel.options.initialContext?.(requested, detail) || null;
          this.panel.showState(detail.chat_workspace);
          this.panel.workspace.clearLoading();
          this.panel.options.onDetail?.(detail, this.panel);
          return detail;
        }
        this.target = requested;
        const loading = this.panel.setResident({
          resident_id: residentId,
          lineage_id: String(detail?.lineage_id || detail?.resident?.lineage_id || ""),
        }, {
          ...options,
          load: true,
        });
        binding.targetRevision = this.panel.targetRevision;
        await loading;
        if (!isCurrent()) return null;
        this.initialContext = this.panel.options.initialContext?.(requested, detail) || null;
        return this.panel.detail;
      } catch (error) {
        if (!isCurrent()) return null;
        this.target = null;
        this.panel.workspace.clearLoading();
        this.panel.showError(error);
        throw error;
      } finally {
        if (this.pending === binding) this.pending = null;
      }
    }

    close() {
      this.invalidate();
      this.updateProjectContext(null);
      return this.panel.setResident("", { load: false });
    }

    // Both the first send and explicit settings bind the same discussion. Keep
    // its draft, references and context together while the identity is loaded.
    async prepare(resolve, payload) {
      if (this.disposed || this.preparing) return null;
      const revision = this.panel.targetRevision;
      let preparationRevision = revision;
      let identity = null;
      const initialDraft = this.panel.workspace.draftText();
      const preparation = this.revision;
      this.preparation = preparation;
      this.renderProjectContext();
      this.panel.workspace.setBusy(true);
      this.panel.workspace.setStatus(window.PortalI18n.t("正在准备 Resident…"));
      try {
        const surface = this.projectSurfaceTarget(this.target);
        try {
          identity = await resolve(surface, payload);
        } catch (error) {
          if (revision !== this.panel.targetRevision) return null;
          // Sending a resource discussion requires this POST's fresh context.
          // A GET can confirm identity, but cannot replace send preparation.
          if (this.panel.options.resourceProjectContext && payload) throw error;
          if (!isInterruptedResidentRequest(error) || !this.panel.options.resolveResident) throw error;
          // A lost POST response does not tell us whether preparation committed.
          // Confirm the authenticated surface binding; never repeat the write.
          this.panel.workspace.setStatus(window.PortalI18n.t("连接中断，正在确认 Resident…"));
          const confirmed = await this.panel.options.resolveResident(surface);
          if (revision !== this.panel.targetRevision) return null;
          if (!String(confirmed?.resident_id || "").trim()) throw error;
          identity = confirmed;
        }
        if (revision !== this.panel.targetRevision) return null;
        this.updateProjectContext(identity?.project_context);
        if (!String(identity?.resident_id || "").trim()) throw new Error(window.PortalI18n.t("未能取得对话的 Resident，请重试。"));
        const draft = this.panel.workspace.draftText();
        const attachments = this.panel.workspace.attachments();
        const refs = this.panel.workspace.refs();
        const pendingDraftScope = this.panel.workspace.draftScope();
        try {
          for (let attempt = 0; attempt < 2; attempt += 1) {
            const binding = this.panel.setResident(identity, { force: attempt > 0 });
            preparationRevision = this.panel.targetRevision;
            try {
              await binding;
              break;
            } catch (error) {
              if (preparationRevision !== this.panel.targetRevision) return null;
              if (attempt || !isInterruptedResidentRequest(error)) throw error;
              this.panel.workspace.setStatus(window.PortalI18n.t("Resident 已准备，正在重新加载对话…"));
            }
          }
        } finally {
          if (preparationRevision === this.panel.targetRevision) {
            this.panel.workspace.setDraftText(draft, attachments);
            this.panel.workspace.setRefs(refs);
            this.panel.workspace.saveDraft({ immediate: true });
            if (pendingDraftScope !== this.panel.workspace.draftScope()) {
              this.panel.workspace.clearDraft(pendingDraftScope, { text: draft, attachments, refs });
            }
            this.initialContext = this.panel.options.initialContext?.(surface || identity, surface ? identity : this.panel.detail) || null;
          }
        }
        if (preparationRevision !== this.panel.targetRevision) return null;
        return { draftChanged: draft !== initialDraft };
      } catch (error) {
        if (preparationRevision !== this.panel.targetRevision) return null;
        const message = identity?.resident_id
          ? window.PortalI18n.text`Resident 已准备，但对话加载失败；请重试：${error?.message || window.PortalI18n.t("加载请求未完成")}`
          : window.PortalI18n.text`Resident 准备失败，结果未确认；请重试：${error?.message || window.PortalI18n.t("准备请求未完成")}`;
        this.panel.workspace.setStatus(message);
        throw Object.assign(new Error(message), { cause: error, status: error?.status, code: error?.code });
      } finally {
        if (this.preparation === preparation) {
          this.preparation = null;
          this.renderProjectContext();
          if (preparationRevision === this.panel.targetRevision) this.panel.workspace.setBusy(false);
        }
      }
    }
  }

  return ResidentChatSurface;
})();
