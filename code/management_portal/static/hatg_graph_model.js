import { default as PortalLineageElementFields } from "/static/lineage_element_fields.mjs";
import { default as PortalLineageProgram } from "/static/lineage_program.mjs";
import { PortalHatgWorkspaceProjection } from "/static/hatg_workspace_projection.js";

export const PortalHatgGraphModel = (() => {
  // Lookups over the Lineage the HATG panel shows: its objects by ID in the stored
  // graph and in the authored program, Seeds and their candidate forks, the object
  // the canvas selection points at, relation families, a node's Workspace bindings
  // and its run status. Every other part reads the Lineage through these.
  const DEPENDENCIES = Object.freeze([
    "esc", "state",
  ]);

  const RELATION_FAMILY = Object.freeze({
    inheritance: "context",
    absorption: "context",
    candidate_fork: "context",
    handoff: "workspace",
  });

  function isPacketOperatorComponent(node) {
    return PortalLineageElementFields.isOperatorKind(node?.kind);
  }

  function isOperatorExecutorNode(node) {
    return Boolean(node?.operator_executor?.component_id);
  }

  function packetOperatorImplementation(config, kind = "") {
    return PortalLineageElementFields.operatorImplementation(config, kind);
  }

  function lineageEdgeReferencesResident(edge, residentId) {
    const normalizedId = String(residentId || "");
    if (!edge || !normalizedId) return false;
    return edge.source === normalizedId || edge.target === normalizedId;
  }

  function relationFamily(edgeOrType) {
    const type = typeof edgeOrType === "string" ? edgeOrType : edgeOrType?.type;
    return RELATION_FAMILY[type] || "context";
  }

  function relationVisibleInView(edge, mode) {
    if (mode === "context") {
      return relationFamily(edge) === "context" || edge?.type === "handoff";
    }
    return relationFamily(edge) === mode;
  }

  function nodeResidentId(node) {
    return String(node?.id || "").trim();
  }

  function nodeIsDerived(node) {
    return Boolean(String(node?.source_resident_id || "").trim());
  }

  function createGraphModel(dependencies) {
    const missing = DEPENDENCIES.filter(name => dependencies?.[name] === undefined);
    if (missing.length) throw new Error(`PortalHatgGraphModel is missing: ${missing.join(", ")}`);
    const {
      esc, state,
    } = dependencies;

    const RELATION_LABEL = Object.freeze({
      inheritance: window.PortalI18n.t("Fork 继承"),
      absorption: window.PortalI18n.t("节点吸收"),
      candidate_fork: window.PortalI18n.t("候选 Fork"),
      handoff: window.PortalI18n.t("Workspace Handoff"),
    });

    const emptyRows = [];
    const indexes = new WeakMap();

    function objectIndex(rows = emptyRows) {
      let index = indexes.get(rows);
      if (!index) {
        index = new Map();
        rows.forEach((item, order) => {
          if (!item) return;
          const id = item.id;
          if (!index.has(id)) index.set(id, { item, order });
        });
        indexes.set(rows, index);
      }
      return index;
    }

    function lineageObjectsOf(collection, ids) {
      const rows = collection === "nodes" ? state.lineage?.nodes : state.lineage?.program?.[collection];
      const index = objectIndex(rows);
      // A Function Block's displays follow authoritative collection order.
      return [...ids].map(id => index.get(id)).filter(Boolean)
        .sort((a, b) => a.order - b.order).map(row => row.item);
    }

    function currentNode() {
      return nodeById(state.selectedNodeId);
    }

    let displayedProgramCache = null;

    function displayedProgramIndex() {
      const source = state.lineage?.program;
      const localVersion = state.localVersion;
      // A committed definition replaces the source; local layout edits advance
      // localVersion. Selection and presentation reads share this read-only
      // projection instead of cloning Program once for every identity query.
      if (!displayedProgramCache || displayedProgramCache.source !== source
          || displayedProgramCache.localVersion !== localVersion) {
        const program = PortalLineageProgram?.authoredProgram?.(source || {})
          || { components: [], wires: [] };
        displayedProgramCache = { source, localVersion, program,
          components: new Map(program.components.map(item => [item.id, item])),
          wires: new Map(program.wires.map(item => [item.id, item])),
        };
      }
      return displayedProgramCache;
    }

    function displayedProgram() {
      return displayedProgramIndex().program;
    }

    function currentProgram() {
      return PortalLineageProgram?.normalizeProgram?.(
        state.lineage?.program || {},
      ) || { components: [], wires: [] };
    }

    function displayProgramComponentById(componentId) {
      return displayedProgramIndex().components.get(componentId) || null;
    }

    function functionBlockInstanceById(instanceId) {
      return objectIndex(state.lineage?.function_blocks).get(instanceId)?.item || null;
    }

    function programResourceAddress(namespace, itemId, lineage = state.lineage) {
      const lineageId = String(lineage?.lineage_id || "").trim();
      const localId = String(itemId || "").trim();
      if (
        !lineageId
        || !localId
        || !["component", "wire"].includes(namespace)
      ) return "";
      return `${lineageId}/program/${namespace}/${localId}`;
    }

    function inspectorResourceAddressHtml(address, label = "资源地址") {
      if (!address) return "";
      return window.PortalI18n.html`<div class="programInspectorResource" data-program-resource-address="${esc(address)}">
      <span>${esc(label)}</span>
      <div>
        <code title="${esc(address)}">${esc(address)}</code>
        <button type="button" data-program-copy-resource aria-label="复制资源地址" title="复制资源地址">复制</button>
      </div>
    </div>`;
    }

    function programResourceAddressHtml(namespace, itemId) {
      return inspectorResourceAddressHtml(
        programResourceAddress(namespace, itemId),
        "嵌套资源地址",
      );
    }

    function programComponentById(componentId) {
      return objectIndex(state.lineage?.program?.components).get(componentId)?.item || null;
    }

    function displayProgramWireById(wireId) {
      return displayedProgramIndex().wires.get(wireId) || null;
    }

    function isProgramComponent(node) {
      return Boolean(
        !isFunctionBlockInstance(node)
        && (
          node?._program_component
          || PortalLineageProgram?.componentKinds?.includes(
            String(node?.kind || ""),
          )
        )
      );
    }

    function isFunctionBlockInstance(node) {
      return Boolean(
        node?._function_block
        || String(node?.kind || "") === "function_block"
        || (node?.id && functionBlockInstanceById(node.id))
      );
    }

    // A Seed's source is its candidate fork, a relation of the Lineage
    // (decision_4adcc1ff2f2c); a Seed view carries it as source_resident_id.
    const candidateForkIndexes = new WeakMap();
    function candidateForkOf(seedId, lineage = state.lineage) {
      const edges = lineage?.edges || emptyRows;
      let index = candidateForkIndexes.get(edges);
      if (!index) {
        index = new Map();
        for (const edge of edges) {
          if (edge?.type === "candidate_fork" && !index.has(edge.target)) index.set(edge.target, edge);
        }
        candidateForkIndexes.set(edges, index);
      }
      return index.get(seedId) || null;
    }

    function seedView(component, lineage = state.lineage) {
      return {
        ...component,
        ...(component.config || {}),
        source_resident_id: candidateForkOf(component.id, lineage)?.source || "",
      };
    }

    function activeSeeds(lineage = state.lineage) {
      return (lineage?.program?.components || [])
        .filter(component => component?.kind === "seed")
        .map(component => seedView(component, lineage))
        .filter(seed => String(seed.status || "active") === "active");
    }

    function displaySeedById(seedId) {
      const seed = seedById(seedId);
      return seed && String(seed.status || "active") === "active" ? seed : null;
    }

    function seedById(seedId) {
      const component = programComponentById(seedId);
      return component?.kind === "seed" ? seedView(component) : null;
    }

    function graphSelectedId() {
      const programObjectId = state.selectedProgramObjectId;
      if (programObjectId) {
        const wire = displayProgramWireById(programObjectId);
        if (wire) return wire.source;
        if (
          displayProgramComponentById(programObjectId)
          || functionBlockInstanceById(programObjectId)
          || displayNodeById(programObjectId)
        ) return programObjectId;
      }
      return state.selectedSeedId || state.selectedNodeId;
    }

    function graphSelectedEdgeId() {
      return displayProgramWireById(state.selectedProgramObjectId)?.id
        || displayProgramWireById(state.programReferenceFeedbackWireId)?.id
        || state.selectedEdgeId;
    }

    function displayGraphItemById(itemId) {
      return displayNodeById(itemId)
        || displaySeedById(itemId)
        || functionBlockInstanceById(itemId)
        || displayProgramComponentById(itemId);
    }

    function graphItemById(itemId) {
      // Layout edits must update the stored graph objects. Seed and Function Block
      // display views are copies and cannot own position changes.
      return nodeById(itemId)
        || functionBlockInstanceById(itemId)
        || programComponentById(itemId);
    }

    function nodeById(nodeId) {
      return objectIndex(state.lineage?.nodes).get(nodeId)?.item || null;
    }

    function edgeById(edgeId) {
      return objectIndex(state.lineage?.edges).get(edgeId)?.item || null;
    }

    const displayNodeById = nodeById;
    const displayEdgeById = edgeById;

    function manualProgramEventKey(componentId, lineageId = state.lineage?.lineage_id) {
      return `${String(lineageId || "")}:${String(componentId || "")}`;
    }

    function programEventSourceRuntime(componentId) {
      return state.lineage?.program_event_source_runtime?.[componentId] || {};
    }

    function programEffectRuntime(componentId) {
      return state.lineage?.program_effect_runtime?.[componentId] || {};
    }

    function programExecutionExplanation(objectId) {
      const projection = state.lineage?.program_execution_explanations || {};
      return projection.nodes?.[objectId] || projection.wires?.[objectId] || null;
    }

    function runningLineageNodes() {
      return (state.lineage?.nodes || []).filter(
        node => effectiveNodeStatus(node) === "running",
      );
    }

    function workspaceBindingForNode(nodeId) {
      return state.workspaceGraphBindings.get(nodeId) || null;
    }

    function boundWorkspacesForNode(nodeId) {
      return PortalHatgWorkspaceProjection.workspaces(workspaceBindingForNode(nodeId));
    }

    function fillWorkspaceSelect(select, nodeId, selectedDirectoryId = "") {
      const workspaces = boundWorkspacesForNode(nodeId);
      select.innerHTML = workspaces.length
        ? workspaces.map(workspace => {
          const directoryId = String(workspace.workspace_id || "");
          const suffix = workspace.is_default_cwd ? " · default cwd" : "";
          return window.PortalI18n.html`<option value="${esc(directoryId)}">${esc(workspace.label || "Workspace")}${esc(suffix)} · ${esc(workspace.path)}</option>`;
        }).join("")
        : window.PortalI18n.markup('<option value="">没有可交接的 Workspace</option>');
      const preferred = selectedDirectoryId
        ? workspaces.find(item => item.workspace_id === selectedDirectoryId)
        : workspaces.find(item => item.is_default_cwd) || workspaces[0];
      if (preferred) select.value = String(preferred.workspace_id || "");
      return workspaces;
    }

    function selectedBoundWorkspace(select, nodeId) {
      const directoryId = String(select?.value || "");
      return boundWorkspacesForNode(nodeId).find(item => (
        directoryId === String(item.workspace_id || "")
      )) || null;
    }

    function effectiveNodeStatus(node) {
      if (node?.status === "unknown") return "unknown";
      return state.runtimeStatus.get(node?.id) || node?.status || "idle";
    }

    function setNodeRuntimeStatus(nodeId, status) {
      if (!nodeId) return;
      state.runtimeStatus.set(nodeId, status);
    }

    return Object.freeze({
      RELATION_LABEL, currentNode, displayedProgram, currentProgram, displayProgramComponentById,
      functionBlockInstanceById, programResourceAddressHtml, programComponentById, lineageObjectsOf,
      displayProgramWireById, isProgramComponent, isFunctionBlockInstance, candidateForkOf,
      activeSeeds, displaySeedById, seedById, graphSelectedId, graphSelectedEdgeId,
      displayGraphItemById, graphItemById, displayNodeById, displayEdgeById, nodeById, edgeById,
      isPacketOperatorComponent, isOperatorExecutorNode, packetOperatorImplementation,
      lineageEdgeReferencesResident, manualProgramEventKey, programEventSourceRuntime,
      programEffectRuntime, programExecutionExplanation, relationFamily, relationVisibleInView,
      fillWorkspaceSelect, selectedBoundWorkspace, effectiveNodeStatus, setNodeRuntimeStatus,
      nodeResidentId, nodeIsDerived, runningLineageNodes,
    });
  }

  return Object.freeze({
    createGraphModel, dependencies: DEPENDENCIES, isPacketOperatorComponent,
    isOperatorExecutorNode, packetOperatorImplementation, lineageEdgeReferencesResident,
    relationFamily, relationVisibleInView, nodeResidentId, nodeIsDerived,
  });
})();
