import program from "/static/lineage_program.mjs";
import {mountControlInspector} from "/static/hatg_control_settings.js";
import { default as PortalLineageElementFields } from "/static/lineage_element_fields.mjs";
export const PortalHatgProgramInspectorRender = (() => {
  // Drawing the inspector for the open object (Seed, Blackboard, Event Source,
  // Effect or wire) with its listeners, keeping an open
  // draft through redraws, and syncing the Event Source fields.

  const DEPENDENCIES = Object.freeze([
    "$id", "AUTO_LAYOUT_VIEW", "executeHatgInstruction", "applyProgramMutation", "bindProgramInvokeEditor", "bindProgramPrimitiveInspector",
    "bindProgramReferenceControls", "bindProgramTriggerPathObservation", "candidateForkOf", "definitionRevisions",
    "deleteProgramComponent", "deleteProgramWire", "displayNodeById", "displayProgramComponentById",
    "displayProgramWireById", "emitManualProgramEvent", "esc", "formatDate",
    "normalizeOptionalLimit", "openEditLineageModal", "openEffectRecipientsEditor",
    "programComponentSwitchHtml", "programDeliveryWireFieldsHtml",
    "programEffectRuntime", "programEffectRuntimeHtml", "programEventSourceRuntime", "programEventSourceStatus",
    "programExecutionExplanationHtml", "programFeature", "programPrimitiveDefaultType",
    "programPrimitiveInspectorHtml", "programResidentOptions", "programResourceAddressHtml",
    "programTriggerPathObservationHtml", "programWireTargetHint", "programWireTargetLabel",
    "programWireTargetOptions", "programWireTargetPlaceholder", "publishLocation", "refreshFunctionBlockMenu",
    "renderControls", "renderEffectDiagnostics", "renderGraph", "resetProgramEventSource",
    "saveProgramComponentFromInspector", "saveProgramWireFromInspector", "generateCandidates", "setSeedCandidateFork", "societyService",
    "state", "syncManualProgramEventInspectorBusy", "syncProgramComponentSwitch", "syncProgramLeaderGuidance",
    "toast", "toggleProgramComponent",
  ]);

  function syncProgramWireInspectorFields(panel) {
    PortalLineageElementFields.syncDeliveryFields(panel);
  }

  function createRender(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalHatgProgramInspectorRender is missing: ${missing.join(", ")}`);
    const {
      $id, AUTO_LAYOUT_VIEW, executeHatgInstruction, applyProgramMutation, bindProgramInvokeEditor, bindProgramPrimitiveInspector,
      bindProgramReferenceControls, bindProgramTriggerPathObservation, candidateForkOf, definitionRevisions,
      deleteProgramComponent, deleteProgramWire, displayNodeById, displayProgramComponentById, displayProgramWireById,
      emitManualProgramEvent, esc, formatDate, normalizeOptionalLimit,
      openEditLineageModal, openEffectRecipientsEditor, programComponentSwitchHtml,
      programDeliveryWireFieldsHtml, programEffectRuntime, programEffectRuntimeHtml, programEventSourceRuntime,
      programEventSourceStatus, programExecutionExplanationHtml, programFeature, programPrimitiveDefaultType,
      programPrimitiveInspectorHtml, programResidentOptions, programResourceAddressHtml,
      programTriggerPathObservationHtml, programWireTargetHint, programWireTargetLabel, programWireTargetOptions,
      programWireTargetPlaceholder, publishLocation, refreshFunctionBlockMenu, renderControls,
      renderEffectDiagnostics, renderGraph, resetProgramEventSource, saveProgramComponentFromInspector,
      saveProgramWireFromInspector, generateCandidates, setSeedCandidateFork, societyService, state, syncManualProgramEventInspectorBusy,
      syncProgramComponentSwitch, syncProgramLeaderGuidance, toast, toggleProgramComponent,
    } = dependencies;

    const inspectorDisabledBeforeMutation = new WeakMap();

    function syncProgramEventInspectorFields(panel) {
      syncProgramLeaderGuidance(panel);
      const eventType = panel?.querySelector('[name="event_type"]')?.value
        || programPrimitiveDefaultType("event");
      const deliverySubjectKind = panel?.querySelector('[name="delivery_subject_kind"]')?.value || "event_source";
      const datalist = panel?.querySelector("#programEventResidentOptions");
      if (datalist) {
        datalist.innerHTML = programResidentOptions(
          eventType,
          panel?.querySelector('[name="state_domain"]')?.value || "intake",
        );
      }
      const sourceSubjectField = panel?.querySelector(
        '[data-field-path="watch.subject.event_source"]',
      );
      if (sourceSubjectField) {
        sourceSubjectField.hidden = deliverySubjectKind === "wire";
      }
      const wireSubjectField = panel?.querySelector(
        '[data-field-path="watch.subject.wire"]',
      );
      if (wireSubjectField) {
        wireSubjectField.hidden = deliverySubjectKind !== "wire";
      }
      const emit = panel?.querySelector("[data-program-emit]");
      if (emit) emit.hidden = eventType !== "manual.triggered";
    }

    const blackboardView = new Map();

    function renderProgramInspector({ panel = $id("programInspectorPanel"), objectId = state.selectedProgramObjectId, onClose = null, onSaved = null } = {}) {
      if (!panel) return;
      const component = objectId ? displayProgramComponentById(objectId) : null;
      const rawGate = component?.control_kind ? component : objectId && displayNodeById(objectId);
      const gate = rawGate?.control_kind ? program.projectGraph(state.lineage.program, state.lineage.nodes).nodes.find(n => n.id === objectId) || rawGate : rawGate;
      if (gate?.control_kind) {
        const revision = state.lineage.revision, lineageId = state.lineage.lineage_id;
        const card = panel.firstElementChild;
        if (card?.dataset.controlId === objectId && panel.dataset.lineageId === lineageId &&
            (card.dataset.dirty || card.dataset.saving || panel.dataset.revision === String(revision))) return;
        panel.hidden=false;
        panel.setAttribute("aria-hidden","false");
        Object.assign(panel.dataset,{lineageId,revision,componentId:objectId,inspectorKind:"control"});
        async function mutate(instruction,args) {
          if (state.lineage?.lineage_id !== lineageId) throw new Error("已切换 Lineage");
          const response=await applyProgramMutation(()=>executeHatgInstruction(instruction,args,{expectedVersion:revision}),window.PortalI18n.t("设置已保存"));
          if (state.lineage?.lineage_id !== lineageId || !response) return;
          if (state.selectedProgramObjectId === objectId || !state.selectedProgramObjectId) {
            state.selectedProgramObjectId=response.node_id || objectId;
            panel.replaceChildren();
            renderProgramInspector({panel,objectId:state.selectedProgramObjectId,onClose,onSaved});
            onSaved?.(response);
          }
        }
        mountControlInspector(panel,gate,{live:true,apply:state.lineage.can_manage===false ? null :
          (mode,settings,title)=>mutate("ConfigureFlowControl",{node_id:objectId,mode,settings,title}),
          review:(decision,hash)=>mutate(decision==="confirm"?"ConfirmComponentScript":"CancelComponentScriptDraft",{effect_id:objectId,draft_hash:hash}),
          close:()=>{if(onClose){onClose();return;}state.selectedProgramObjectId="";programFeature.clearSelection();publishLocation(lineageId);renderGraph();renderControls();renderProgramInspector();}
        });
        return;
      }
      const wire = objectId ? displayProgramWireById(objectId) : null;
      const readonly = state.programMutationInFlight;
      const openInspectorDraft = panel.querySelector(
        "[data-program-component-form]",
      );
      const draftObjectId = component?.id || "";
      if (
        draftObjectId
        && panel.dataset.componentId === draftObjectId
        && openInspectorDraft?.dataset.programDraftDirty === "true"
      ) {
        openInspectorDraft.querySelectorAll("input, textarea, select, button").forEach(control => {
          if (readonly) {
            if (!inspectorDisabledBeforeMutation.has(control)) {
              inspectorDisabledBeforeMutation.set(control, control.disabled);
            }
            control.disabled = true;
          } else if (inspectorDisabledBeforeMutation.has(control)) {
            control.disabled = inspectorDisabledBeforeMutation.get(control);
            inspectorDisabledBeforeMutation.delete(control);
          }
        });
        syncProgramComponentSwitch(panel, component);
        return;
      }
      // Function Blocks use their shared instance Menu.
      if (!onClose) refreshFunctionBlockMenu();
      panel.hidden = !(component || wire);
      panel.setAttribute("aria-hidden", panel.hidden ? "true" : "false");
      panel.removeAttribute("data-inspector-kind");
      panel.removeAttribute("data-component-id");
      panel.removeAttribute("data-wire-id");
      if (panel.hidden) {
        panel.innerHTML = "";
        return;
      }

      if (component?.kind === "seed") {
        const config = component.config || {};
        panel.dataset.inspectorKind = "seed";
        panel.dataset.componentId = component.id;
        panel.innerHTML = window.PortalI18n.html`<div class="programInspectorHead">
          <span><em>SEED</em><strong>配置候选工作</strong></span>
          <button type="button" data-program-inspector-close aria-label="关闭 Seed 设置" data-portal-icon="close"></button>
        </div>
        <form class="programInspectorForm" data-program-component-form>
          ${programResourceAddressHtml("component", component.id)}
          <label><span>名称</span><input name="title" maxlength="120" value="${esc(component.title || "")}" required${readonly ? " disabled" : ""}></label>
          <label><span>候选类型</span><select name="seed_type"${readonly ? " disabled" : ""}><option value="idea"${config.seed_type === "idea" ? " selected" : ""}>想法</option><option value="plan"${config.seed_type === "plan" ? " selected" : ""}>方案</option><option value="next_step"${config.seed_type === "next_step" ? " selected" : ""}>下一步</option><option value="other"${!["idea", "plan", "next_step"].includes(config.seed_type) ? " selected" : ""}>其他</option></select></label>
          <label><span>候选摘要</span><textarea name="summary" maxlength="800" rows="5"${readonly ? " disabled" : ""}>${esc(config.summary || "")}</textarea></label>
          <label><span>候选文件</span><input name="artifact_path" maxlength="800" value="${esc(config.artifact_path || "")}" placeholder="相对 Lineage 目录的路径（可选）"${readonly ? " disabled" : ""}></label>
          ${seedCandidateForkFieldHtml(component, readonly)}
          ${!readonly && candidateForkOf(component.id)?.source && (config.status || 'active') === 'active' ? `<fieldset data-seed-generation>
            <legend>生成候选</legend><label>生成预设<select data-seed-preset><option value="idea">想法</option><option value="plan">方案</option></select></label>
            <label>候选数量<input type="number" min="1" max="12" value="3" data-seed-count></label>
            <label>任务说明<textarea rows="3" maxlength="8000" data-seed-task>请基于当前目标、已有材料和成果提出互有差异、可验证的候选想法。写清核心判断、所需证据、主要风险和最小验证步骤。你是为这次探索 Fork 出来的 Resident：只做发散与比较，把结果写进指定的候选文件，不改动已有的工作成果。</textarea></label>
            <button type="button" class="portalButton" data-generate-candidates>生成候选</button></fieldset>` : ''}
          <dl class="programInspectorLifecycle"><div><dt>状态</dt><dd>${esc(config.status || "active")}</dd></div><div><dt>身份</dt><dd>Program component（尚非 Resident）</dd></div></dl>

          <div class="programInspectorActions" data-portal-inbox-avoid>
            <button type="button" data-program-delete${readonly ? " disabled" : ""}>删除</button>
            <button type="submit" data-program-save${readonly ? " disabled" : ""}>保存 Seed</button>
          </div>
        </form>`;
        panel.querySelector("[data-program-component-form]")?.addEventListener("submit", event => {
          event.preventDefault();
          saveProgramComponentFromInspector(component.id, event.currentTarget, { onSaved }).catch(() => {});
        });
        const generation = panel.querySelector('[data-seed-generation]');
        if (generation) {
          const task = generation.querySelector('[data-seed-task]');
          generation.querySelector('[data-seed-preset]').onchange = event => {
            if (task.value === task.defaultValue) {
              task.defaultValue = event.target.value === 'plan' ? '请把当前方向展开为可比较、可执行的方案。写清执行步骤、依赖、产物、验收条件和失败后的调整入口；最后给出基于证据的选择建议。你是为这次探索 Fork 出来的 Resident：只做发散与比较，把结果写进指定的候选文件，不改动已有的工作成果。' : '请基于当前目标、已有材料和成果提出互有差异、可验证的候选想法。写清核心判断、所需证据、主要风险和最小验证步骤。你是为这次探索 Fork 出来的 Resident：只做发散与比较，把结果写进指定的候选文件，不改动已有的工作成果。';
              task.value = task.defaultValue;
            }
          };
          generation.querySelector('[data-generate-candidates]').onclick = () => generateCandidates(component.id, generation);
        }
        panel.querySelector("[data-seed-candidate-fork]")?.addEventListener("change", event => {
          setSeedCandidateFork(component.id, event.currentTarget.value).catch(() => {});
        });
        panel.querySelector("[data-program-delete]")?.addEventListener("click", () => {
          deleteProgramComponent(component.id).catch(() => {});
        });
      } else if (component?.kind === "blackboard") {
        const config = component.config || {};
        const attached = (state.lineage?.program?.wires || []).filter(item => item.kind === "attach" && item.target === component.id);
        panel.dataset.inspectorKind = "blackboard";
        panel.dataset.componentId = component.id;
        panel.innerHTML = window.PortalI18n.html`<div class="programInspectorHead">
          <span><em>BLACKBOARD</em><strong>黑板</strong></span>
          <button type="button" data-program-inspector-close aria-label="关闭黑板设置" data-portal-icon="close"></button>
        </div>
        <form class="programInspectorForm" data-program-component-form>
          ${programResourceAddressHtml("component", component.id)}
          <label><span>名称</span><input name="title" maxlength="120" value="${esc(component.title || "")}" required${readonly ? " disabled" : ""}></label>
          ${PortalLineageElementFields.blackboardFieldsHtml(config, readonly)}
          <dl class="programInspectorLifecycle"><div><dt>已连接的 Resident</dt><dd>${attached.length ? attached.map(item => `${esc(item.source)}（${esc(item.config?.access || "read_write")}）`).join("、") : "尚无；从黑板的“连接 Resident”端口拖到 Resident 上"}</dd></div></dl>
          <div class="programInspectorActions" data-portal-inbox-avoid>
            <button type="button" data-program-delete${readonly ? " disabled" : ""}>删除</button>
            <button type="submit" data-program-save${readonly ? " disabled" : ""}>保存黑板</button>
          </div>
        </form>
        <section class="programInspectorForm" data-blackboard-entries aria-label="黑板条目">
          <div class="programInspectorActions" data-portal-inbox-avoid><strong>条目</strong><button type="button" data-blackboard-refresh>刷新</button></div>
          <ol class="programBoardList" data-blackboard-list></ol>
          <label><span>写入条目（以你的身份）</span><textarea name="entry_text" rows="3" maxlength="16384"${readonly ? " disabled" : ""}></textarea></label>
          <label><span>kind（可空）</span><input name="entry_kind" maxlength="32"${readonly ? " disabled" : ""}></label>
          <div class="programInspectorActions" data-portal-inbox-avoid><button type="button" data-blackboard-write${readonly ? " disabled" : ""}>写入</button></div>
        </section>`;
        const lineageId = state.lineage?.lineage_id || "";
        const list = panel.querySelector("[data-blackboard-list]");
        // The inspector is rebuilt on every Lineage refresh; keep the last entry list and the unsent
        // draft per board so a rebuild repaints at once instead of blanking and refetching.
        const view = blackboardView.get(component.id) || { html: "", text: "", kind: "" };
        blackboardView.set(component.id, view);
        const textArea = panel.querySelector('[name="entry_text"]');
        const kindInput = panel.querySelector('[name="entry_kind"]');
        if (textArea) textArea.value = view.text;
        if (kindInput) kindInput.value = view.kind;
        textArea?.addEventListener("input", () => { view.text = textArea.value; });
        kindInput?.addEventListener("input", () => { view.kind = kindInput.value; });
        if (list && view.html) list.innerHTML = view.html;
        const loadEntries = async () => {
          const result = await societyService.listBoardEntries({ lineage_id: lineageId, board_id: component.id });
          if (!list || !panel.contains(list)) return;
          const entries = result?.entries || [];
          const html = entries.length
            ? entries.map(entry => window.PortalI18n.html`<li data-seq="${esc(entry.seq)}"><small>#${esc(entry.seq)} · ${esc(entry.author_id)} · ${esc(formatDate(entry.created_at))}${entry.kind ? ` · ${esc(entry.kind)}` : ""}${entry.retracted ? " · 已撤回" : ""}</small>
              <div>${entry.retracted ? "（已撤回）" : esc(entry.text)}</div>${entry.retracted || readonly ? "" : `<button type="button" data-blackboard-retract="${esc(entry.entry_id)}">撤回</button>`}</li>`).join("")
            : '<li class="programBoardEmpty">还没有条目。</li>';
          view.html = html;
          if (list.innerHTML !== html) list.innerHTML = html;
        };
        panel.querySelector("[data-blackboard-refresh]")?.addEventListener("click", () => loadEntries().catch(error => toast(error.message || String(error), "error")));
        panel.querySelector("[data-blackboard-write]")?.addEventListener("click", async () => {
          const text = String(textArea?.value || "").trim();
          if (!text) return;
          try {
            await societyService.createBoardEntry({
              lineage_id: lineageId, board_id: component.id, text,
              kind: String(kindInput?.value || "").trim() || undefined,
            });
            if (textArea) textArea.value = "";
            view.text = "";
            await loadEntries();
          } catch (error) {
            toast(error.message || String(error), "error");
          }
        });
        list?.addEventListener("click", async event => {
          const entryId = event.target?.closest?.("[data-blackboard-retract]")?.dataset?.blackboardRetract;
          if (!entryId) return;
          try {
            await societyService.deleteBoardEntry({ lineage_id: lineageId, board_id: component.id, entry_id: entryId });
            await loadEntries();
          } catch (error) {
            toast(error.message || String(error), "error");
          }
        });
        loadEntries().catch(() => {});
        panel.querySelector("[data-program-component-form]")?.addEventListener("submit", event => {
          event.preventDefault();
          saveProgramComponentFromInspector(component.id, event.currentTarget, { onSaved }).catch(() => {});
        });
        panel.querySelector("[data-program-delete]")?.addEventListener("click", () => {
          deleteProgramComponent(component.id).catch(() => {});
        });
      } else if (component?.kind === "event_source") {
        const hasCanonicalConfig = Boolean(
          component.config
          && typeof component.config === "object"
          && !Array.isArray(component.config),
        );
        const config = hasCanonicalConfig ? component.config : {};
        const eventType = config.event_type || programPrimitiveDefaultType("event");
        const sourceRuntime = programEventSourceRuntime(component.id);
        const maximum = normalizeOptionalLimit(
          sourceRuntime.max_fires ?? config.max_fires,
          100000,
        );
        const hasMaximum = maximum !== null;
        const occurrenceCount = Math.max(
          0,
          Number(sourceRuntime.occurrence_count || 0),
        );
        const lastDelivery = sourceRuntime.last_delivery || {};
        const deliveryParts = [
          Number(lastDelivery.delivered_count || 0) > 0
            ? `送达 ${Number(lastDelivery.delivered_count)} 条`
            : "",
          Number(lastDelivery.queued_count || 0) > 0
            ? `暂存 ${Number(lastDelivery.queued_count)} 条`
            : "",
          Number(lastDelivery.dropped_count || 0) > 0
            ? `丢弃 ${Number(lastDelivery.dropped_count)} 条`
            : "",
          Number(lastDelivery.failed_count || 0) > 0
            ? `失败 ${Number(lastDelivery.failed_count)} 条`
            : "",
        ].filter(Boolean);
        const deliveryRuntimeRow = Object.keys(lastDelivery).length
          ? window.PortalI18n.html`<div data-event-last-delivery><dt>最近投递</dt><dd title="${esc(lastDelivery.at ? formatDate(lastDelivery.at) : "")}">${esc(deliveryParts.join(" · ") || window.PortalI18n.t("没有匹配的下游"))}</dd></div>`
          : "";
        const lastTriggerPathId = String(lastDelivery.trigger_path_id || "");
        const lastEventId = String(lastDelivery.event_id || "");
        const pathIdentityRows = lastTriggerPathId || lastEventId
          ? `${lastTriggerPathId ? window.PortalI18n.html`<div data-event-last-trigger-path><dt>最近 Trigger Path</dt><dd><code>${esc(lastTriggerPathId)}</code></dd></div>` : ""}
          ${lastEventId ? window.PortalI18n.html`<div data-event-last-event><dt>Event</dt><dd><code>${esc(lastEventId)}</code></dd></div>` : ""}`
          : "";
        const predicateLabel = ({
          "resident.work_duration_exceeded": window.PortalI18n.t("本轮是否超时"),
          "resident.queue_pressure_exceeded": window.PortalI18n.t("当前是否越界"),
          "state.condition_met": window.PortalI18n.t("条件是否成立"),
        })[eventType];
        const predicateRuntimeRow = predicateLabel
          ? window.PortalI18n.html`<div><dt>${predicateLabel}</dt><dd>${sourceRuntime.baseline_established ? (sourceRuntime.condition_met ? window.PortalI18n.t("是") : window.PortalI18n.t("否")) : window.PortalI18n.t("等待首次采样")}</dd></div>`
          : "";
        const exhaustionNote = sourceRuntime.exhausted && config.auto_delete_on_exhaustion
          ? window.PortalI18n.html`<p class="programInspectorNote" data-event-auto-delete-pending>次数已耗尽，相关在途调用处理完后将自动删除此 Event。${maximum > 0 ? window.PortalI18n.t("刷新次数可以取消本轮待删除状态。") : ""}</p>`
          : "";
        panel.dataset.inspectorKind = "event_source";
        panel.dataset.componentId = component.id;
        panel.innerHTML = window.PortalI18n.html`<div class="programInspectorHead">
          <span><em>EVENT SOURCE</em><strong>配置触发事件</strong></span>
          <button type="button" data-program-inspector-close aria-label="关闭原语设置" data-portal-icon="close"></button>
        </div>
        <form class="programInspectorForm" data-program-component-form>
          ${programComponentSwitchHtml(component, readonly)}
          ${programResourceAddressHtml("component", component.id)}
          <label><span>名称</span><input name="title" maxlength="120" value="${esc(component.title || "")}" required${readonly ? " disabled" : ""}></label>
          ${programPrimitiveInspectorHtml(component, "event", eventType, config, readonly)}
          <section class="programInspectorNote" data-event-leader>
            <p data-event-leader-note></p>
            <button type="button" data-event-leader-settings${readonly ? " disabled" : ""}>设置 Leader</button>
          </section>
          ${exhaustionNote}
          ${programExecutionExplanationHtml(component.id)}
          <dl class="programInspectorLifecycle"><div><dt>监听状态</dt><dd data-event-listening-status>${esc([window.PortalI18n.t(programEventSourceStatus(component.id).label), programEventSourceStatus(component.id).reason].filter(Boolean).join(" · "))}</dd></div><div><dt>已触发</dt><dd>${occurrenceCount}${hasMaximum ? ` / ${maximum}` : window.PortalI18n.t(" / 不限")}</dd></div><div><dt>剩余</dt><dd>${hasMaximum ? Math.max(0, maximum - occurrenceCount) : window.PortalI18n.t("不限")}</dd></div>${deliveryRuntimeRow}${pathIdentityRows}${eventType === "residents.all_idle" ? window.PortalI18n.html`<div><dt>当前未完成</dt><dd>${sourceRuntime.baseline_established ? Math.max(0, Number(sourceRuntime.running_count || 0)) : window.PortalI18n.t("等待首次采样")}</dd></div>` : ""}${eventType === "resident.context_pressure_exceeded" ? window.PortalI18n.html`<div><dt>当前压力</dt><dd>${sourceRuntime.baseline_established && sourceRuntime.used_percent !== null && sourceRuntime.used_percent !== undefined ? `${Number(sourceRuntime.used_percent).toFixed(1)}%` : window.PortalI18n.t("等待首次采样")}</dd></div>` : ""}${predicateRuntimeRow}</dl>
          ${programTriggerPathObservationHtml(lastTriggerPathId)}

          <div class="programInspectorActions" data-portal-inbox-avoid>
            <button type="button" data-program-delete${readonly ? " disabled" : ""}>删除</button>
            <button type="button" data-program-event-reset${sourceRuntime.exhausted && maximum !== 0 ? "" : " hidden"}${readonly ? " disabled" : ""}>刷新次数</button>
            <button type="button" data-program-emit${readonly || sourceRuntime.exhausted || sourceRuntime.paused ? " disabled" : ""}>立即触发</button>
            <button type="submit" data-program-save${readonly ? " disabled" : ""}>保存事件</button>
          </div>
        </form>`;
        const eventConfigChanged = () => {
          syncProgramEventInspectorFields(panel);
        };
        bindProgramPrimitiveInspector(
          panel,
          component,
          "event",
          readonly,
          {
            onChange: eventConfigChanged,
            onTypeChange: () => {
              syncProgramEventInspectorFields(panel);
            },
          },
        );
        syncProgramEventInspectorFields(panel);
        panel.querySelector("[data-event-leader-settings]")?.addEventListener("click", () => {
          openEditLineageModal();
          $id("lineageLeaderInput").focus();
        });
        if (!hasCanonicalConfig) {
          const emit = panel.querySelector("[data-program-emit]");
          if (emit) emit.hidden = true;
        }
        panel.querySelector("[data-program-component-form]")?.addEventListener("submit", event => {
          event.preventDefault();
          saveProgramComponentFromInspector(component.id, event.currentTarget, { onSaved }).catch(() => {});
        });
        panel.querySelector("[data-program-delete]")?.addEventListener("click", () => {
          deleteProgramComponent(component.id).catch(() => {});
        });
        panel.querySelector("[data-program-emit]")?.addEventListener("click", event => {
          emitManualProgramEvent(component.id, event.currentTarget).catch(() => {});
        });
        panel.querySelector("[data-program-event-reset]")?.addEventListener("click", event => {
          resetProgramEventSource(component.id, event.currentTarget).catch(() => {});
        });
        bindProgramTriggerPathObservation(panel, lastTriggerPathId);
        syncManualProgramEventInspectorBusy(component.id);
      } else if (component?.kind === "effect") {
        const config = component.config || {};
        panel.dataset.inspectorKind = "effect";
        panel.dataset.componentId = component.id;
        panel.innerHTML = window.PortalI18n.html`<div class="programInspectorHead">
          <span><em>EFFECT</em><strong>运行指令脚本</strong></span>
          <button type="button" data-program-inspector-close aria-label="关闭原语设置" data-portal-icon="close"></button>
        </div>
        <div class="programEffectDiagnostics" data-effect-diagnostics aria-live="polite"></div>
        <form class="programInspectorForm" data-program-component-form>
          ${programComponentSwitchHtml(component, readonly)}
          ${programResourceAddressHtml("component", component.id)}
          <label><span>名称</span><input name="title" maxlength="120" value="${esc(component.title || "")}" required${readonly ? " disabled" : ""}></label>
          ${PortalLineageElementFields.effectFieldsHtml(config, readonly, { effectId: component.id })}
          ${programExecutionExplanationHtml(component.id)}
          ${programEffectRuntimeHtml(component.id)}
          <div class="programInspectorActions" data-portal-inbox-avoid>
            <button type="button" data-program-delete${readonly ? " disabled" : ""}>删除</button>
            <button type="submit" data-program-save${readonly ? " disabled" : ""}>保存动作</button>
          </div>
        </form>`;
        PortalLineageElementFields.bindEffectFields(panel, {
          notify: message => toast(message, "warning", 6200),
        });
        panel.querySelector("[data-effect-recipients-edit]")?.addEventListener("click", () => openEffectRecipientsEditor([component.id]));
        renderEffectDiagnostics(panel, component.id).catch(() => {});
        bindProgramTriggerPathObservation(panel, programEffectRuntime(component.id).trigger_path_id);
        panel.querySelector("[data-program-component-form]")?.addEventListener("submit", event => {
          event.preventDefault();
          saveProgramComponentFromInspector(component.id, event.currentTarget, { onSaved }).catch(() => {});
        });
        panel.querySelector("[data-program-delete]")?.addEventListener("click", () => {
          deleteProgramComponent(component.id).catch(() => {});
        });
      } else if (wire) {
        panel.dataset.inspectorKind = "wire";
        panel.dataset.wireId = wire.id;
        const attachAccess = wire.type === "attach" ? (wire.config?.access || "read_write") : "";
        const attachFieldHtml = wire.type === "attach"
          ? window.PortalI18n.html`<label><span>黑板权限</span><select name="attach_access"${readonly ? " disabled" : ""}><option value="read"${attachAccess === "read" ? " selected" : ""}>只读（read）</option><option value="write"${attachAccess === "write" ? " selected" : ""}>只写（write）</option><option value="read_write"${attachAccess === "read_write" ? " selected" : ""}>读写（read_write）</option></select></label>`
          : "";
        panel.innerHTML = window.PortalI18n.html`<div class="programInspectorHead">
          <span><em>${esc(String(wire.type || "").toUpperCase())} WIRE</em><strong>配置连线</strong></span>
          <button type="button" data-program-inspector-close aria-label="关闭连线设置" data-portal-icon="close"></button>
        </div>
        <form class="programInspectorForm" data-program-wire-form>
          ${programResourceAddressHtml("wire", wire.id)}
          <label><span>标签</span><input name="label" maxlength="120" value="${esc(wire.label || "")}"${readonly ? " disabled" : ""}></label>
          <label><span>${programWireTargetLabel(wire)}</span><input name="target_endpoint_id" list="programWireTargetOptions" maxlength="110" autocomplete="off" spellcheck="false" placeholder="${programWireTargetPlaceholder(wire)}" value="${esc(wire.target)}"${readonly ? " disabled" : ""}><small>${esc(programWireTargetHint(wire))}</small></label>
          <datalist id="programWireTargetOptions">${programWireTargetOptions(wire)}</datalist>
          ${attachFieldHtml}
          ${programDeliveryWireFieldsHtml(wire, readonly)}
          ${programExecutionExplanationHtml(wire.id)}

          <div class="programInspectorActions" data-portal-inbox-avoid>
            <button type="button" data-program-delete${readonly ? " disabled" : ""}>删除连线</button>
            <button type="submit" data-program-save${readonly ? " disabled" : ""}>保存连线</button>
          </div>
        </form>`;
        syncProgramWireInspectorFields(panel);
        bindProgramInvokeEditor(panel, wire, readonly);
        panel.querySelector('[name="unavailable_policy"]')?.addEventListener("change", () => {
          syncProgramWireInspectorFields(panel);
        });
        panel.querySelector("[data-program-wire-form]")?.addEventListener("submit", event => {
          event.preventDefault();
          saveProgramWireFromInspector(wire.id, event.currentTarget).catch(() => {});
        });
        panel.querySelector("[data-program-delete]")?.addEventListener("click", () => {
          deleteProgramWire(wire.id).catch(() => {});
        });
      }
      panel.querySelector("[data-program-component-switch]")?.addEventListener("click", () => {
        toggleProgramComponent(panel, component).catch(() => {});
      });
      const inspectorDraftForm = panel.querySelector(
        "[data-program-component-form]",
      );
      if (inspectorDraftForm && !readonly) {
        inspectorDraftForm.dataset.programDraftDirty = "false";
        const markProgramDraftDirty = () => {
          if (!state.programMutationInFlight) {
            inspectorDraftForm.dataset.programDraftDirty = "true";
          }
        };
        inspectorDraftForm.addEventListener("input", markProgramDraftDirty);
        inspectorDraftForm.addEventListener("change", markProgramDraftDirty);
      }
      panel.querySelectorAll("form").forEach(form => {
        definitionRevisions.set(form, state.lineage.revision);
      });
      panel.querySelector("[data-program-copy-resource]")?.addEventListener("click", async event => {
        const address = String(
          event.currentTarget
            .closest("[data-program-resource-address]")
            ?.dataset.programResourceAddress
          || "",
        ).trim();
        try {
          const copied = await window.PortalUI?.copyText?.(address, "资源地址");
          if (copied) toast(window.PortalI18n.t("已复制资源地址。"), "success");
        } catch (error) {
          toast(window.PortalI18n.text`复制失败：${error.message || error}`, "error");
        }
      });
      bindProgramReferenceControls(panel);
      panel.querySelector("[data-program-inspector-close]")?.addEventListener("click", () => {
        if (onClose) { onClose(); return; }
        state.selectedProgramObjectId = "";
        programFeature.clearSelection();
        publishLocation(state.lineage?.lineage_id || "");
        renderGraph();
        renderControls();
        renderProgramInspector();
        window.requestAnimationFrame(() => state.graphController?.fit?.(AUTO_LAYOUT_VIEW));
      });
    }

    function seedCandidateForkFieldHtml(component, readonly) {
      const sourceId = candidateForkOf(component.id)?.source || "";
      const active = String(component.config?.status || "active") === "active";
      const residents = (state.lineage?.nodes || [])
        .map(node => `<option value="${esc(node.id)}"${node.id === sourceId ? " selected" : ""}>${esc(node.title || node.id)}</option>`)
        .join("");
      return `<label><span>候选 Fork</span><select data-seed-candidate-fork${readonly || !active ? " disabled" : ""}><option value=""${sourceId ? "" : " selected"}>未建立（不能采纳）</option>${residents}</select><small>候选从这个 Resident 的工作出发，采纳时 Fork 它；选择后立即生效。也可以把 Resident 的“+”拖到这个 Seed 上。</small></label>`;
    }

    return {
      renderProgramInspector,
    };
  }

  return Object.freeze({ createRender, dependencies: DEPENDENCIES });
})();
