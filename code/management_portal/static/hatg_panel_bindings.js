import { default as PortalTemplateStore } from "/static/template_store.mjs";
import { PortalHatgToolbar } from "/static/hatg_toolbar.js";

export const PortalHatgPanelBindings = (() => {
  // Canvas drawers share pointer, keyboard and touch behavior in HATG and the workshop.
  function bindHoverPanel({trigger, panel, open, close, isOpen, keepOpen = () => false}) {
    const abort = new AbortController();
    let timer = 0, pointerType = '';
    const listen = (node, type, handler) => node.addEventListener(type, handler, {signal:abort.signal});
    const cancel = () => { clearTimeout(timer); timer = 0; };
    const contains = node => node instanceof Node && (trigger.contains(node) || panel.contains(node));
    const keyboardFocus = () => contains(document.activeElement) && document.activeElement.matches(':focus-visible');
    const show = () => { cancel(); open(); };
    const hide = () => { cancel(); close(); };
    const leave = () => {
      cancel();
      timer = setTimeout(() => {
        if (!trigger.matches(':hover') && !panel.matches(':hover') && !keyboardFocus() && !keepOpen()) hide();
      }, 160);
    };
    for (const node of [trigger, panel]) {
      listen(node, 'pointerenter', event => { if (event.pointerType !== 'touch') show(); });
      listen(node, 'pointerleave', leave);
      listen(node, 'focusin', () => { if (keyboardFocus()) show(); });
      listen(node, 'focusout', leave);
      listen(node, 'keydown', event => {
        if (event.key !== 'Escape' || !isOpen()) return;
        event.preventDefault(); event.stopPropagation();
        trigger.focus({preventScroll:true}); hide();
      });
    }
    listen(trigger, 'pointerdown', event => { pointerType = event.pointerType; });
    listen(trigger, 'click', () => {
      if (pointerType === 'touch' && isOpen()) hide(); else show();
      pointerType = '';
    });
    listen(document, 'pointerdown', event => { if (!contains(event.target)) hide(); });
    return {open:show, close:hide, destroy() { cancel(); abort.abort(); close(); }};
  }

  function bindLegend(trigger,panel,entries) {
    const legend = document.createDocumentFragment();
    for (const [style,label,mark] of [
      ['program-route','触发线'],['program-target','作用线'],['program-watch','监听线'],['program-attach','黑板连接'],
      ['','阀门','⊣'],['','全部到齐','⋈'],['','由节点挑选','⑂'],['','次数上限','≤'],['','流控判断节点','◇'],
    ]) {
      const row = document.createElement('span'), icon = document.createElement('i');
      icon.className = style ? 'legendLine '+style : 'legendMark';
      icon.textContent = mark || ''; icon.setAttribute('aria-hidden','true');
      row.append(icon,window.PortalI18n.t(label)); legend.append(row);
    }
    entries.replaceChildren(legend);
    const popover = window.PortalOverlay.bindPopover({trigger,panel,placement:'top-start',portal:true,closeOnOutside:true,closeOnEscape:true});
    const hover = bindHoverPanel({trigger,panel,open:()=>popover.open(),close:()=>popover.close(),isOpen:popover.isOpen});
    return {destroy(){hover.destroy();popover.destroy();}};
  }
  // The panel's controls: closing its dialogs, the Escape key, every
  // toolbar button, form and select of the template, the component
  // toolbox drawer, and the canvas observers that follow the toolbar
  // height and keep the Seed inspector next to its Seed.

  const DEPENDENCIES = Object.freeze([
    "$eventRoot", "$id", "$queryAll", "activateHandoffMode", "addHandoffItem", "autoLayoutGraph",
    "batchDeleteCanvasSelection", "bindGraphNodeSearch", "bindPrimitiveLibrary",
    "cancelGraphInteractionMode", "cancelHandoffMode", "changeGraphRelationFilter",
    "clearCanvasSelection", "clone", "closeModal", "closeRelationInspector", "commitLineage",
    "configureBranchProvider", "deleteAbsorbedSourceNode", "deleteCurrentLineage", "focusLineageLeader",
    "handleFamilyUnfamilized", "keepAbsorbedSourceNode", "loadLineages", "loadSubgraphMoveTargets",
    "openBranchModal", "openEditLineageModal", "openFamilize", "openFunctionalize", "openNodeModal",
    "openSeedDismissModal", "openSeedPromoteModal", "openSubgraphMove", "panelHost",
    "positionSeedInspector", "previewSubgraphMove", "reconcileLineageRuntime", "removeEditingEdge",
    "removeHandoffItem", "renderControls", "renderLineageSurface", "renderNodeProviderFields",
    "renewSubgraphMoveIntent", "selectProgramObject", "setGraphViewMode", "setSeedActionChoice",
    "state", "stopAllRunningNodes", "submitBranch", "submitHandoff", "submitLeaderRequest",
    "submitLineageForm", "submitNodeForm", "submitSeedDismissal", "submitSeedPromotion",
    "submitSubgraphMove", "syncHandoffMaterializerFields", "syncHandoffSubmitLabel", "toast",
    "toggleGraphFocusMode", "updateBranchAccountHint", "updateLineageSummary",
  ]);

  function createBindings(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalHatgPanelBindings is missing: ${missing.join(", ")}`);
    const {
      $eventRoot, $id, $queryAll, activateHandoffMode, addHandoffItem, autoLayoutGraph,
      batchDeleteCanvasSelection, bindGraphNodeSearch, bindPrimitiveLibrary, cancelGraphInteractionMode,
      cancelHandoffMode, changeGraphRelationFilter, clearCanvasSelection, clone, closeModal,
      closeRelationInspector, commitLineage, configureBranchProvider, deleteAbsorbedSourceNode,
      deleteCurrentLineage, focusLineageLeader, handleFamilyUnfamilized, keepAbsorbedSourceNode, loadLineages,
      loadSubgraphMoveTargets, openBranchModal, openEditLineageModal, openFamilize, openFunctionalize,
      openNodeModal, openSeedDismissModal, openSeedPromoteModal, openSubgraphMove, panelHost,
      positionSeedInspector, previewSubgraphMove, reconcileLineageRuntime, removeEditingEdge,
      removeHandoffItem, renderControls, renderLineageSurface, renderNodeProviderFields,
      renewSubgraphMoveIntent, selectProgramObject, setGraphViewMode, setSeedActionChoice, state,
      stopAllRunningNodes, submitBranch, submitHandoff, submitLeaderRequest, submitLineageForm,
      submitNodeForm, submitSeedDismissal, submitSeedPromotion, submitSubgraphMove,
      syncHandoffMaterializerFields, syncHandoffSubmitLabel, toast, toggleGraphFocusMode,
      updateBranchAccountHint, updateLineageSummary,
    } = dependencies;

    let stopNavigationMeasurement = null;
    let seedInspectorObserver = null;
    const graphPopovers = [];
    function disconnectGraphObservers() {
      graphPopovers.splice(0).forEach(popover => popover.destroy());
      stopNavigationMeasurement?.();
      stopNavigationMeasurement = null;
      seedInspectorObserver?.disconnect();
      seedInspectorObserver = null;
    }

    function toolboxStoreEntry() {
      const button = document.createElement("button");
      button.type = "button"; button.className = "portalButton is-icon hatgToolboxStoreButton";
      button.title = window.PortalI18n.t("模板商店");
      button.setAttribute("aria-label", window.PortalI18n.t("模板商店"));
      button.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M4 10v10h16V10M3 10l2-6h14l2 6M8 20v-6h8v6M3 10h18"/></svg>';
      return button;
    }

    function bindToolbox() {
      const toggle = $id("hatgToolboxToggle"), drawer = $id("hatgToolbox");
      if (!toggle || !drawer) return;
      for (const [trigger, panel, placement] of [['graphMoreToggle','graphMoreMenu','bottom-end'], ['hatgLegendToggle','hatgLegendPopover','top-start']]) {
        const button = $id(trigger), content = $id(panel);
        if (!button || !content) continue;
        if (trigger === 'hatgLegendToggle') {
          graphPopovers.push(bindLegend(button,content,$id('programGraphLegend')));
        } else {
          const popover = window.PortalOverlay.bindPopover({trigger:button,panel:content,placement,portal:true,closeOnOutside:true,closeOnEscape:true});
          panelHost.pageStateController.listen('panel',button,'click',() => popover.toggle());
          graphPopovers.push(popover);
        }
      }
      const show = open => { drawer.hidden = !open; toggle.setAttribute("aria-expanded", String(open)); };
      const drawerHover = bindHoverPanel({trigger:toggle,panel:drawer,open:() => show(true),close:() => show(false),isOpen:() => !drawer.hidden});
      graphPopovers.push(drawerHover);
      const listen = (node, event, handler) => panelHost.pageStateController.listen("panel", node, event, handler);
      const storeButton = toolboxStoreEntry();
      $id("hatgToolboxStore")?.replaceChildren(storeButton);
      listen(storeButton, 'click', () => {
        drawerHover.close();
        PortalTemplateStore.open({lineageId:state.lineage?.lineage_id || '',
          onOpenWorkshop:resource => panelHost.hatgComponentOptions.emit('workshop-open',{resource})});
      });
      listen(drawer, "portal:template-picked", () => drawerHover.close());
    }
    function bindModals() {
      $queryAll("[data-close-modal]").forEach(button => button.addEventListener("click", () => closeModal(button.dataset.closeModal || "")));
      panelHost.pageStateController.listen("panel", $eventRoot(), "keydown", event => {
        if (event.key !== "Escape") return;
        if (state.handoffMode) cancelHandoffMode();
        else if (state.selectedEdgeId) closeRelationInspector();
      });
    }

    function bindActions() {
      bindToolbox();
      bindPrimitiveLibrary();
      // Resident Menu can be opened from Chat, the canvas or another surface.
      // One panel-owned listener refreshes and reveals the retained member.
      panelHost.pageStateController.listen("panel", window, "portal:resident-menu-changed", event =>
        handleFamilyUnfamilized(event.detail || {}).catch(error => toast(error.message || error, "error")));
      $id("refreshLineagesBtn")?.addEventListener("click", () => loadLineages().catch(error => toast(error.message || error, "error")));
      $id("hatgCollapseBtn")?.addEventListener("click", () => {
        panelHost.hatgComponentOptions.onCollapseRequest?.();
      });
      // The Lineage Menu; project, navigation and deletion stay in the settings dialog it links to.
      $id("lineageSettingsBtn").addEventListener("click", () => {
        if (!state.lineage) return;
        void window.PortalNav.openScopeMenu({
          kind: "lineage", id: state.lineage.lineage_id, record: state.lineage,
          onOpenAdvanced: openEditLineageModal,
        });
      });
      panelHost.pageStateController.listen("panel", window, "portal:scope-menu-changed", event => {
        const detail = event.detail || {};
        if (detail.kind !== "lineage" || detail.id !== state.lineage?.lineage_id) return;
        if (detail.type === "family") {
          commitLineage(detail.lineage);
          return;
        }
        if (detail.type !== "settings") return;
        Object.assign(state.lineage, clone(detail.changes));
        state.localVersion += 1;
        updateLineageSummary();
        renderLineageSurface();
      });
      $id("lineageForm").addEventListener("submit", submitLineageForm);
      $id("deleteLineageBtn").addEventListener("click", deleteCurrentLineage);
      $id("addNodeBtn").addEventListener("click", openNodeModal);
      $id("emptyAddNodeBtn").addEventListener("click", openNodeModal);
      // Registered before the re-render below, so an explicit route choice is kept.
      $id("nodeRouteSelect").addEventListener("change", () => { state.nodeRouteChosen = true; });
      for (const id of ["nodeBackendSelect", "nodeAccountSelection", "nodeRouteSelect", "nodeModelSelect"]) {
        $id(id).addEventListener("change", renderNodeProviderFields);
      }
      $id("nodeForm").addEventListener("submit", submitNodeForm);
      $id("nodeAbsorptionKeepBtn").addEventListener("click", keepAbsorbedSourceNode);
      $id("nodeAbsorptionDeleteBtn").addEventListener("click", deleteAbsorbedSourceNode);
      $id("branchNodeBtn").addEventListener("click", () => openBranchModal());
      $id("branchForm").addEventListener("submit", submitBranch);
      $id("branchAccountInput").addEventListener("change", updateBranchAccountHint);
      $id("branchProviderInput").addEventListener("change", event => configureBranchProvider(event.target.value));
      $id("branchModeChoices").querySelectorAll('input[name="branchMode"]').forEach(input => {
        input.addEventListener("change", () => {
          if (input.value === "new-session" || $id("branchModeChoices").dataset.mode === "new-session") configureBranchProvider();
          else updateBranchAccountHint();
        });
      });
      $id("handoffModeBtn").addEventListener("click", () => {
        state.handoffPreset = "direct";
        activateHandoffMode();
      });
      $id("cancelGraphModeBtn").addEventListener("click", cancelGraphInteractionMode);
      $id("handoffForm").addEventListener("submit", submitHandoff);
      $id("removeEdgeBtn").addEventListener("click", removeEditingEdge);
      $id("handoffSendNowInput").addEventListener("change", syncHandoffSubmitLabel);
      $id("handoffAddItemBtn").addEventListener("click", addHandoffItem);
      $id("handoffItemsEditor").addEventListener("click", event => {
        const removeButton = event.target.closest("[data-remove-handoff-item]");
        if (removeButton) removeHandoffItem(removeButton);
      });
      $id("handoffItemsEditor").addEventListener("change", event => {
        if (event.target.matches('[data-handoff-field="materializer"]')) {
          syncHandoffMaterializerFields(event.target.closest("[data-handoff-item]"));
        }
      });
      $id("stopLineageBtn").addEventListener("click", stopAllRunningNodes);
      $id("autoLayoutBtn").addEventListener("click", autoLayoutGraph);
      $id("graphLeaderJumpBtn").addEventListener("click", focusLineageLeader);
      $id("addTemplateBtn").addEventListener("click", () => panelHost.templateController.newTemplate());
      $id("openTemplateWorkshopBtn").addEventListener("click", () => panelHost.templateController.openWorkshop());
      [["saveSelectionTemplateBtn", false], ["saveSelectionRewriteBtn", true]].forEach(([id, rewrite]) => {
        $id(id).addEventListener("click", async event => {
          const elementIds = [...state.selectedCanvasObjectIds];
          if (!elementIds.length) return;
          event.currentTarget.disabled = true;
          try { await panelHost.templateController.saveSelection(elementIds, { rewrite }); }
          catch (error) { toast(window.PortalI18n.message(error.message || String(error)), "error"); }
          finally { renderControls(); }
        });
      });
      $id("wrapFunctionBlockBtn").addEventListener("click", () => {
        openFunctionalize().catch(error => toast(error.message || String(error), "error"));
      });
      $id("familizeBtn").addEventListener("click", () => {
        openFamilize().catch(error => toast(error.message || String(error), "error"));
      });
      $id("moveSubgraphBtn").addEventListener("click", openSubgraphMove);
      $id("subgraphMoveTarget").addEventListener("change", () => {
        renewSubgraphMoveIntent();
        previewSubgraphMove();
      });
      $id("subgraphMoveProject").addEventListener("change", renewSubgraphMoveIntent);
      $id("subgraphMovePreview").addEventListener("click", () => {
        renewSubgraphMoveIntent();
        loadSubgraphMoveTargets();
      });
      $id("subgraphMoveForm").addEventListener("submit", submitSubgraphMove);
      $id("batchDeleteSelectionBtn").addEventListener(
        "click",
        batchDeleteCanvasSelection,
      );
      $id("cancelCanvasSelectionBtn").addEventListener(
        "click",
        () => clearCanvasSelection(),
      );
      $id("seedPromoteForm").addEventListener("submit", submitSeedPromotion);
      $id("seedDismissBtn").addEventListener("click", () => openSeedDismissModal(state.selectedSeedId));
      $id("seedSettingsBtn")?.addEventListener("click", () => {
        selectProgramObject(state.selectedSeedId).catch(() => {});
      });
      $id("hatgCanvas").addEventListener("hatg:transform", positionSeedInspector);
      const observedCanvas = $id("hatgCanvas");
      seedInspectorObserver = new ResizeObserver(() => {
        if (observedCanvas.isConnected) positionSeedInspector();
      });
      seedInspectorObserver.observe(observedCanvas);
      stopNavigationMeasurement = PortalHatgToolbar.observeNavigationHeight(
        $id("hatgViewport"), $id("graphNavigationBar"),
      );
      $id("seedDismissForm").addEventListener("submit", submitSeedDismissal);
      $queryAll("[data-seed-promote-action]").forEach(button => {
        button.addEventListener("click", () => openSeedPromoteModal(state.selectedSeedId, button.dataset.seedPromoteAction || "custom"));
      });
      $queryAll("[data-seed-action-choice]").forEach(button => {
        button.addEventListener("click", () => setSeedActionChoice(button.dataset.seedActionChoice || "custom"));
      });
      $id("leaderForm").addEventListener("submit", submitLeaderRequest);
      $id("graphFocusModeBtn").addEventListener("click", toggleGraphFocusMode);
      $id("graphContextViewBtn")?.addEventListener("click", () => setGraphViewMode("context"));
      $id("graphWorkspaceViewBtn")?.addEventListener("click", () => setGraphViewMode("workspace"));
    $id("graphFrontierViewBtn")?.addEventListener("click", () => setGraphViewMode("frontier"));
      $id("graphRelationFilter").addEventListener("change", changeGraphRelationFilter);
      $id("reconcileLineageRuntimeBtn")?.addEventListener("click", event => reconcileLineageRuntime({ button: event.currentTarget, notify: true }).catch(() => {}));
      bindGraphNodeSearch();
    }

    return {
      bindActions, bindModals, disconnectGraphObservers,
    };
  }

  return Object.freeze({ createBindings, bindHoverPanel, bindLegend, dependencies: DEPENDENCIES });
})();
