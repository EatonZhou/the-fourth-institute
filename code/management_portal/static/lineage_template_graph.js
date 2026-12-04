import loopRecipe from "/static/hatg_loop_recipe.json" with {type:"json"};
import { controlContent, mountControlInspector } from "/static/hatg_control_settings.js";
import { default as PortalJSON } from "/static/portal_json.mjs";
import { default as PortalLineageProgram } from "/static/lineage_program.mjs";
import { bindDutySummaryPopover } from "/static/template_duty_summary.js";
import { PortalHatgGraph } from "/static/lineage_graph.js";

export const LineageTemplateGraph = (() => {
  // The structure editor draws a template's roles, components and wires with the HATG
  // graph engine. Node and wire IDs are the template's local keys; positions live in
  // body.layout, which only this editor reads.
  const t = value => window.PortalI18n.t(value);
  const esc = value => window.PortalUIPrimitives.escapeHtml(String(value ?? ''));
  const PRIMITIVE_MIME = window.PortalCompatibility.identifier("primitive_transfer");
  const ROLE_PREFIX = { target: 'target', new: 'resident' };
  const WIRE_KINDS = ['route', 'target', 'watch'];
  const roleLabels = () => ({ target: t('目标 Resident'), lineage_leader: 'Lineage Leader', new: t('新建 Resident'), fork: 'Fork' });
  const stateLabels = () => ({ keep: t('已有'), update: t('修改'), delete: t('删除') });
  const failures = () => ({
    direction_mismatch: t('请从输出端口连到输入端口'), self_connection: t('不能连到自身'),
    type_mismatch: t('端口类型不匹配'), kind_mismatch: t('这两个节点之间不能用这种连线'),
  });
  const LISTS = ['roles', 'components', 'wires', 'match'];

  // Camera owns transform state. Preserve observer-style microtask batching,
  // but subscribe to that state instead of inferring it from DOM style writes.
  function onCameraChange(root, callback) {
    let queued = false, stopped = false;
    const changed = () => {
      if (queued || stopped) return;
      queued = true;
      queueMicrotask(() => { queued = false; if (!stopped) callback(); });
    };
    root.addEventListener('hatg:transform', changed);
    return () => { stopped = true; root.removeEventListener('hatg:transform', changed); };
  }

  function collections(body) {
    LISTS.forEach(key => { if (!Array.isArray(body[key])) body[key] = []; });
    return body;
  }

  // body.match lists elements the Lineage already has; a found node is a Resident
  // or component, a found wire joins the target, the Leader and found nodes.
  const isWireKind = kind => WIRE_KINDS.includes(kind);
  const foundNodes = body => (body.match || []).filter(item => !isWireKind(item.kind));
  const foundWires = body => (body.match || []).filter(item => isWireKind(item.kind));

  // A found element shows the config it would have after applying: the example
  // config captured with it, overlaid with the update (null clears a field).
  function effectiveConfig(item) {
    const config = { ...(item.config || {}) };
    Object.entries(item.op === 'update' ? item.update?.config || {} : {}).forEach(([key, value]) => {
      if (value === null) delete config[key];
      else config[key] = value;
    });
    return config;
  }

  function nextKey(body, prefix) {
    if (body.organization) return 'part_' + window.PortalUIPrimitives.randomUUID().replaceAll('-', '').slice(0, 12);
    const used = new Set(LISTS.flatMap(list => (body[list] || []).map(item => item.key)));
    let index = 1;
    while (used.has(`${prefix}_${index}`)) index += 1;
    return `${prefix}_${index}`;
  }

  // Removing a node takes its wires along, and a wire takes the Watch wires observing it.
  function removeElement(body, key) {
    collections(body);
    const doomed = new Set([key]);
    let grown = true;
    while (grown) {
      grown = false;
      [...body.wires, ...foundWires(body)].forEach(wire => {
        if (!doomed.has(wire.key) && (doomed.has(wire.source) || doomed.has(wire.target))) { doomed.add(wire.key); grown = true; }
      });
    }
    LISTS.forEach(list => { body[list] = body[list].filter(item => !doomed.has(item.key)); });
    [...body.components, ...body.wires].forEach(item => { if (doomed.has(item.config_from)) delete item.config_from; });
    if (body.layout) doomed.forEach(item => delete body.layout[item]);
  }

  // A renamed key is renamed wherever the body refers to it.
  function renameKey(body, from, to) {
    if (!from || !to || from === to) return;
    collections(body);
    [...body.wires, ...foundWires(body)].forEach(wire => {
      if (wire.source === from) wire.source = to;
      if (wire.target === from) wire.target = to;
    });
    body.roles.forEach(role => { if (role.fork_of === from) role.fork_of = to; });
    [...body.components, ...body.wires].forEach(item => { if (item.config_from === from) item.config_from = to; });
    // Role and found-element tokens can appear in titles, settings, scripts and
    // nested wire config. Preserve whitespace and only replace the complete key.
    const kind = body.roles.some(role => role.key === to) ? 'role' : body.match.some(item => item.key === to) ? 'match' : '';
    const fields = kind === 'role' ? 'id|ids|title' : 'id|title';
    const pattern = new RegExp(`(\\{\\{\\s*${kind}\\.)([A-Za-z_][A-Za-z0-9_]*)(\\.(?:${fields})\\s*\\}\\})`, 'g');
    const renameReferences = value => {
      if (typeof value === 'string') return value.replace(pattern, (token, prefix, key, suffix) => key === from ? `${prefix}${to}${suffix}` : token);
      if (Array.isArray(value)) return value.map(renameReferences);
      if (value && typeof value === 'object') Object.keys(value).forEach(key => { value[key] = renameReferences(value[key]); });
      return value;
    };
    if (kind) renameReferences(body);
    if (body.layout?.[from]) { body.layout[to] = body.layout[from]; delete body.layout[from]; }
  }

  // Without saved places, nodes are laid out in layers from the ones nothing feeds.
  function autoLayout(body) {
    const keys = [...body.roles, ...body.components, ...foundNodes(body), ...(body.organization?.bindings || [])].map(item => item.key);
    const wires = [...body.wires, ...foundWires(body)];
    const wireSources = new Map(wires.map(wire => [wire.key, wire.source]));
    const next = new Map(keys.map(key => [key, []]));
    const fed = new Set();
    wires.forEach(wire => {
      const source = wireSources.get(wire.source) || wire.source;
      if (!next.has(source) || !next.has(wire.target) || source === wire.target) return;
      next.get(source).push(wire.target);
      fed.add(wire.target);
    });
    const depth = new Map();
    for (const root of [...keys.filter(key => !fed.has(key)), ...keys]) {
      if (depth.has(root)) continue;
      depth.set(root, 0);
      const queue = [root];
      for (let index = 0; index < queue.length; index += 1) {
        const key = queue[index];
        next.get(key).forEach(target => {
          if (depth.has(target)) return;
          depth.set(target, depth.get(key) + 1);
          queue.push(target);
        });
      }
    }
    const columns = new Map();
    for (const key of keys) {
      const level = depth.get(key);
      if (!columns.has(level)) columns.set(level, []);
      columns.get(level).push(key);
    }
    const positions = {};
    columns.forEach((column, level) => column.forEach((key, row) => {
      positions[key] = { x: 18 + level * 20, y: 50 + (row - (column.length - 1) / 2) * 16 };
    }));
    return positions;
  }

  // Toolbox/store previews use the editor's collections and topology layout,
  // without creating an interactive graph controller for every small card.
  function thumbnail(source, scope = null) {
    if(source.presentation || source.organization)return recipeThumbnail(source,scope);
    const body = collections(PortalJSON.clone(source));
    const slots = [...body.roles.filter(item => !['new', 'fork'].includes(item.from)), ...foundNodes(body)];
    const slotKeys = new Set(slots.map(item => item.key));
    const nodes = [...body.roles, ...body.components, ...foundNodes(body)];
    const layout = {...autoLayout(body), ...(body.layout || {})};
    const owned = nodes.filter(item => !slotKeys.has(item.key));
    const xs = owned.map(item => layout[item.key]?.x || 50);
    const left = Math.min(...xs, 30) - 22, right = Math.max(...xs, 70) + 22;
    const positions = new Map(nodes.map(item => [item.key, layout[item.key] || {x: 50, y: 50}]));
    const roleSlots = new Set(body.roles);
    const sides = [slots.filter(item => roleSlots.has(item)), slots.filter(item => !roleSlots.has(item))];
    sides.forEach((items, side) => items.forEach((item, index) => positions.set(item.key,
      {x: side ? right : left, y: 50 + (index - (items.length - 1) / 2) * 18})));
    const points = [...positions.values()];
    const minX = Math.min(...points.map(point => point.x), 30) - 9;
    const minY = Math.min(...points.map(point => point.y), 30) - 9;
    const width = Math.max(...points.map(point => point.x), 70) - minX + 9;
    const height = Math.max(...points.map(point => point.y), 70) - minY + 9;
    const wires = [...body.wires, ...foundWires(body)];
    // Watch wires can originate from another wire: use that wire's midpoint.
    for (const wire of wires) {
      const start = positions.get(wire.source), end = positions.get(wire.target);
      if (start && end) positions.set(wire.key, {x: (start.x + end.x) / 2, y: (start.y + end.y) / 2});
    }
    return thumbnailSvg(nodes.map(item=>({id:item.key,title:item.title,kind:item.kind,
      resident:body.roles.includes(item)||item.kind==='resident',slot:slotKeys.has(item.key)})),
      wires,positions,`${minX} ${minY} ${width} ${height}`);
  }

  function thumbnailSvg(nodes,wires,positions,viewBox) {
    const lines=wires.map(wire=>{
      const start=positions.get(wire.source),end=positions.get(wire.target);
      return start&&end ? `<path class="templateThumbnailWire" d="M${start.x} ${start.y}L${end.x} ${end.y}"/>` : '';
    }).join('');
    const marks=nodes.map(node=>{
      const {x,y}=positions.get(node.id);
      const shape=node.resident ? `<circle cx="${x}" cy="${y}" r="5"/>`
        : `<rect x="${x-6}" y="${y-4}" width="12" height="8" rx="${node.kind==='event_source'?4:1}"/>`;
      return `<g class="templateThumbnailNode${node.slot?' is-slot':''}" data-template-slot="${node.slot}"><title>${esc(node.title || node.id)}</title>${shape}</g>`;
    }).join('');
    return `<svg class="templateThumbnail" viewBox="${viewBox}" aria-hidden="true">${lines}${marks}</svg>`;
  }

  function recipeThumbnail(body, scope) {
    const graph=project(body,{scope});
    const folded=!scope && ['role','organization'].includes(body.presentation?.level);
    const layout=arrangeGraph(graph,body.presentation,folded);
    const points=[...layout.values()].map(toPixels);
    if(!points.length)return thumbnailSvg([],[],new Map(),'0 0 100 84');
    const xs=points.map(point=>point.x),ys=points.map(point=>point.y);
    const left=Math.min(...xs),right=Math.max(...xs),top=Math.min(...ys),bottom=Math.max(...ys);
    const scale=Math.min(78/Math.max(1,right-left),62/Math.max(1,bottom-top));
    const positions=new Map([...layout].map(([id,p])=>{
      const {x,y}=toPixels(p);
      return [id,{x:50+(x-(left+right)/2)*scale,y:42+(y-(top+bottom)/2)*scale}];
    }));
    const wires=new Map();
    for(const edge of graph.edges){
      const pair=JSON.stringify([edge.source,edge.target].sort());
      wires.set(pair,edge);
    }
    return thumbnailSvg(graph.nodes.map(node=>({id:node.id,title:node.title,kind:node.kind,
      resident:node.kind==='agent',slot:!!node._template_binding || !!node._template_external})),[...wires.values()],positions,'0 0 100 84');
  }

  function componentDetail(component) {
    const config = component.config || {};
    const program = PortalLineageProgram;
    if (component.kind === 'event_source') return program.manifest.event_types?.[config.event_type]?.title || config.event_type || t('选择系统事件');
    if (component.kind === 'effect') {
      if (config.script_draft) return t(config.script_draft.script ? '待确认候选脚本' : '待编写') + (config.script ? ` · ${t('原脚本继续运行')}` : '');
      return (config.endpoints || []).length ? window.PortalI18n.text`端点：${config.endpoints.join(', ')}` : t('Effect 脚本');
    }
    return program.manifest.component_kinds[component.kind]?.title || component.kind;
  }

  // Both surfaces mount these rules before the graph measures its cards.
  // Protocol wires on live Resident cards keep their own horizontal gutter.
  function mountNodeStyles(root) {
    const style = document.createElement('style');
    style.textContent = `
      @scope {
        :scope .hatgNode:has(> .templateBinding) {
          box-sizing: border-box;
          width: 132px;
          height: 132px;
          padding: 0;
          align-items: center;
          justify-content: center;
        }
        :scope .hatgNode > .templateBinding {
          /* Fit the text box inside the circle's inscribed square. */
          width: 88px;
          min-width: 0;
          min-height: 0;
          max-height: 88px;
          line-height: 1.2;
          overflow: hidden;
        }
        .templateBinding > :is(strong, small) {
          max-width: 100%;
          flex: none;
          white-space: normal;
          overflow-wrap: anywhere;
        }
        .templateBinding > strong {
          display: -webkit-box;
          -webkit-box-orient: vertical;
          -webkit-line-clamp: 2;
          overflow: hidden;
        }
        :scope .hatgNode:has(> .templateRoleTopline) {
          padding-inline: 10px;
        }
        :scope .is-folded-recipe[data-semantic-zoom="overview"] .edgeLabelBtn {
          display: block;
        }
      }`;
    root.append(style);
  }

  function nodeContent(node) {
    if (node.control_kind) return controlContent(node);
    const item = node._template;
    if (node._template_binding) {
      const binding = node._template_binding;
      return `<span class="templateBinding" data-node-drag-handle data-binding-key="${esc(binding.key)}"><strong>${esc(item.title || binding.key)}</strong><small>${esc(binding.type)} · ${esc(t(binding.cardinality === 'many' ? '集合' : '单个'))}</small><small>${esc(t(binding.required ? '必需' : '可选'))} · ${esc(binding.direction)}</small>${node._template_found ? `<small class="templateStatePill" data-template-state="${esc(item.op || 'keep')}">${esc(stateLabels()[item.op || 'keep'])}</small>` : ''}</span>`;
    }
    const state = node._template_found ? `<span class="templateStatePill" data-template-state="${esc(item.op || 'keep')}">${esc(stateLabels()[item.op || 'keep'])}</span>` : '';
    if (node._template_role) {
      const source = node._template_found ? 'Resident' : roleLabels()[item.from] || item.from;
      return `<span class="nodeTopline templateRoleTopline" data-node-drag-handle><span class="nodeIdentity">${esc(item.key)}</span>${state}</span>
        <strong title="${esc(item.title || source)}">${esc(item.title || source)}</strong>
        <span class="nodeFooter"><span class="nodeTypePill" data-role-source="${esc(item.from || 'found')}">${esc(node._template_menu ? t('模板 Resident') : source)}${item.from === 'fork' ? ` · ${esc(item.fork_of || '')}` : ''}</span></span>`;
    }
    if (node.kind === 'blackboard') {
      return window.PortalI18n.html`<strong class="boardHeading" data-node-drag-handle>${esc(node.title || item.key || window.PortalI18n.t('黑板'))}</strong>
        <small class="boardCapacity">${window.PortalI18n.text`最多 ${item.config?.retention?.max_entries ?? 200} 条`}</small>`;
    }
    const definition = PortalLineageProgram.manifest.component_kinds[item.kind] || {};
    const kind = item.kind === 'event_source' ? 'EVENT' : String(item.kind || '').toUpperCase();
    const shown = node._template_found ? { ...item, config: effectiveConfig(item) } : item;
    return `<span class="programNodeTopline" data-node-drag-handle><span class="programNodeGlyph" aria-hidden="true" data-portal-icon="${esc(definition.icon || item.kind)}"></span><span class="programNodeKind">${esc(kind)}</span>${state}</span>
      <strong>${esc(node.title || item.title || item.key)}</strong>
      <span class="programNodeDetail">${esc(readableText(componentDetail(shown)))}</span>`;
  }
  function readableText(value) {
    const labels={target:'目标',role:'角色',max_rounds:'最多轮数',calendar_time:'时间',reminder:'提醒内容',interval_seconds:'间隔秒数'};
    return String(value || '').replace(/\{\{\s*([^{}]+)\s*\}\}/g,(_,token)=>{const parts=token.split('.');const name=parts[0]==='role'?parts[1]:parts.at(-1);return `〈${t(labels[name] || name)}〉`;});
  }

  // Found wires are drawn dashed; deleted ones red and updated ones amber. The
  // graph engine owns the edge markup, so the rules address edges by ID.
  const EDGE_STATES = {
    keep: 'stroke-dasharray:5 4',
    update: 'stroke-dasharray:5 4;stroke:#c58a1c',
    delete: 'stroke-dasharray:5 4;stroke:#c2453b;opacity:.6',
  };

  function edgeStateRules(body) {
    return foundWires(body).map(item => {
      const id = CSS.escape(item.key);
      const state = item.op || 'keep';
      return `.templateGraph .hatgEdge[data-edge-id="${id}"]{${EDGE_STATES[state] || EDGE_STATES.keep}}
        .templateGraph .edgeLabelBtn[data-edge-id="${id}"]{border-style:dashed${state === 'delete' ? ';color:#c2453b;text-decoration:line-through' : state === 'update' ? ';color:#c58a1c' : ''}}`;
    }).join('\n');
  }

  // In the workshop, the slots bound at application (target and Leader roles,
  // found elements) are dimmed. The graph engine owns node markup, so the
  // rules address nodes by ID, like the found-wire rules above.
  function slotRules(body) {
    const slots = [
      ...(body.roles || []).filter(role => role.from === 'target' || role.from === 'lineage_leader'),
      ...foundNodes(body),
    ];
    return slots.filter(item=>!body.presentation?.residents?.[item.key]).map(item => `.templateGraph .hatgNode[data-node-id="${CSS.escape(item.key)}"]{background:transparent;border:0;box-shadow:none}`).join('\n');
  }

  function bindings(body) {
    const result = {...body.presentation?.bindings};
    for(const binding of body.organization?.bindings || []){
      result[binding.key]={...binding,type:binding.kind,direction:'reference',
        cardinality:binding.kind==='resident_set'?'many':'one',required:true};
    }
    const wires = [...(body.wires || []), ...foundWires(body)];
    const inputs = new Set(wires.map(wire => wire.target));
    const outputs = new Set(wires.map(wire => wire.source));
    for (const item of [...(body.roles || []).filter(item=>['target','lineage_leader'].includes(item.from)),...foundNodes(body)]) {
      if (body.presentation?.residents?.[item.key] || result[item.key]) continue;
      const input = inputs.has(item.key), output = outputs.has(item.key);
      result[item.key]={key:item.key,type:item.from ? 'resident' : item.kind,direction:input&&output?'both':input?'in':output?'out':'both',
        cardinality:item.count==='all'?'many':'one',required:true,source:item.from || 'match'};
    }
    return result;
  }

  function residentContexts(body) {
    if(body.presentation)return body.presentation.residents || {};
    return Object.fromEntries((body.roles || []).filter(role=>['new','fork'].includes(role.from)).map(role=>[role.key,
      {key:role.key,title:role.title || role.key,structure:true,duties:[],memories:[],settings:role.settings || {}}]));
  }

  const residentDuties = meta => meta?.duties || [];

  function dutyScope(owner, duty) {
    return [...(owner==='@organization'?[]:[owner]),...(duty.members || []),...(duty.incoming || [])];
  }

  function project(body, {workshop = false, groups = [], scope = null} = {}) {
    const program = PortalLineageProgram;
    const source = collections(PortalJSON.clone(body));
    const saved = source.layout || {};
    const automatic = autoLayout(source);
    const place = key => (saved[key] ? { ...saved[key] } : { ...automatic[key] });
    const found = new Set(source.match.map(item => item.key));
    const roles = [...source.roles, ...foundNodes(source).filter(item => item.kind === 'resident')]
      .map(role => ({ id: role.key, control_kind:role.control_kind, control_settings:role.control_settings, kind: 'agent', title: role.title || role.key, ...place(role.key), _template: role, _template_role: true }));
    roles.forEach(node=>{node.title=readableText(node.title);node._template.title=readableText(node._template.title);});
    const components = [...source.components, ...foundNodes(source).filter(item => item.kind !== 'resident')]
      .map(component => ({ ...component, ...(found.has(component.key) ? { config: effectiveConfig(component) } : {}), id: component.key, ...place(component.key) }));
    const labels = stateLabels();
    const wires = [...source.wires, ...foundWires(source)].map(wire => ({ ...wire, id: wire.key,
      ...(found.has(wire.key) ? { config: effectiveConfig(wire), label: `${labels[wire.op || 'keep']} · ${wire.kind}${wire.count === 'all' ? ` · ${t('全部')}` : ''}` } : {}) }));
    const authored = { components, wires };
    const graph = program.projectGraph(authored, roles);
    const nodesById = new Map(graph.nodes.map(node => [node.id, node]));
    const templates = new Map([...source.roles, ...source.components, ...source.match].map(item => [item.key, item]));
    for (const binding of source.organization?.bindings || []) {
      const key = binding.key;
      const title = ({ref__facade:'门面',ref__members:'成员集合',ref__router:'Router',ref__steward:'Steward',
        member_done:'工作摘要覆盖检查',recovery_timer:'待恢复任务复查'})[key] || key;
      const item = {key,title,kind:binding.kind};
      const node={id:key,kind:binding.kind.startsWith('resident')?'agent':'event_source',title,...place(key)};
      templates.set(key,item);graph.nodes.push(node);nodesById.set(key,node);
    }
    const bindingRows=bindings(source), residents=residentContexts(source);
    graph.nodes.forEach(node => { node._template = templates.get(node.id); node._template_found = found.has(node.id);
      node._template_binding=bindingRows[node.id]; node._template_menu=residents[node.id];
      node.title=readableText(node.title);
      if(node.title==='Family 触发失败')node.title=({router_failed:'Router 触发失败',relay_failed:'转交动作失败',route_failed:'选人任务投递失败',delivery_failed:'成员投递失败'})[node.id] || node.title;
    });
    // A wire without ports is drawn from the first ones that fit, as applying resolves it.
    graph.edges.forEach(edge => {
      const sourceNode = nodesById.get(edge.source);
      const targetNode = nodesById.get(edge.target);
      if (!edge.source_port && sourceNode) edge.source_port = program.portsForNode(sourceNode).find(port => port.direction === 'out' && port.type === edge.type)?.port_id || '';
      if (!edge.target_port && targetNode && ['route'].includes(edge.type)) {
        const ports = program.portsForNode(targetNode).filter(port => port.direction === 'in');
        const wanted = ['invoke', edge.type];
        edge.target_port = wanted.map(type => ports.find(port => port.type === type)).find(Boolean)?.port_id || '';
      }
    });
    graph.edges.push(...(source.presentation?.interactions || []).map(row=>({
      id:row.key,source:row.source,target:row.target,type:row.kind,label:row.label,_template_interaction:true,
      _template_handoff:row.duty,
    })));
    const representative = new Map(), grouped = [];
    if (source.presentation && !scope) for (const [key,owner] of Object.entries(source.presentation.owners)) {
      representative.set(key,owner);
    }
    for (const group of (source.presentation ? [] : groups).filter(group => !group.expanded)) {
      const resident = nodesById.get(group.resident);
      if (!resident) continue;
      for (const key of group.members) representative.set(key, group.key);
      grouped.push({...resident, id:group.key, kind:'function_block', title:group.title,
        manualPreview:Array.from(group.members).some(key => isManualEvent(nodesById.get(key))),
        _template_role:false,_template:{key:group.key,title:group.title}});
    }
    let edges = graph.edges.filter(edge=>!(representative.has(edge.source) && representative.get(edge.source)===(representative.get(edge.target)||edge.target)))
      .map(edge=>({...edge, source:representative.get(edge.source)||edge.source,
        target:representative.get(edge.watch_subject_wire_id)||representative.get(edge.target)||edge.target,
        ...(representative.size && edge.watch_subject_wire_id ? {_template_watch_subject:edge.watch_subject_wire_id,canonical_target:representative.get(edge.watch_subject_wire_id)||representative.get(edge.target)||edge.target,watch_subject_wire_id:''} : {}),
        ...(representative.has(edge.source)?{source_port:''}:{}),...(representative.has(edge.target)?{target_port:''}:{})})).filter(edge=>edge.source!==edge.target);
    if(representative.size){
      const summary=new Map();
      for(const edge of edges){const key=JSON.stringify([edge.type,edge.source,edge.target,edge.label]);const previous=summary.get(key);
        if(previous)previous._template_edges.push(edge.id);else summary.set(key,{...edge,_template_edges:[edge.id]});}
      edges=[...summary.values()];
    }
    let nodes = [...graph.nodes.filter(node=>!representative.has(node.id)),...grouped];
    let visibleEdges=edges;
    if (scope) {
      const selected=new Set(scope), wanted=new Set(scope);
      visibleEdges=edges.filter(edge=>wanted.has(edge.id) || wanted.has(edge.source)&&wanted.has(edge.target) || edge._template_interaction&&wanted.has(edge.source));
      visibleEdges=visibleEdges.map(edge=>edge.id==='watch_facade'
        ? {...edge,source:edge.target,target:edge.source,canonical_target:edge.source,source_port:'',target_port:''} : edge);
      for (const edge of visibleEdges) {selected.add(edge.source);selected.add(edge.target);}
      nodes=nodes.filter(node=>selected.has(node.id));
      nodes.forEach(node=>{node._template_external=!wanted.has(node.id);});
      // A local duty may observe a shared wire outside its ownership. Expose a
      // typed reference, rather than inventing that wire or monitoring its
      // target Resident instead. The full graph retains the actual wire ID.
      const references=new Map();
      const visibleWireIds = new Set(visibleEdges.map(edge => edge.id));
      visibleEdges=visibleEdges.map(edge=>{
        const subject=edge.watch_subject_wire_id;
        if(!subject || visibleWireIds.has(subject))return edge;
        const key=`binding:${subject}`,target=nodesById.get(edge.target);
        if(!references.has(key))references.set(key,{id:key,kind:'event_source',x:(target?.x || 50)+18,y:target?.y || 50,
          _template:{key,title:subject,kind:'wire'},_template_binding:{key:subject,type:'wire',direction:'in',cardinality:'one',required:true}});
        return {...edge,target:key,canonical_target:key,watch_subject_wire_id:'',_template_watch_subject:subject};
      });
      nodes.push(...references.values());
    }
    if (grouped.length) {
      const compact = autoLayout({roles:nodes.map(node=>({key:node.id})),components:[],match:[],
        wires:edges.map(edge=>({...edge,key:edge.id}))});
      nodes = nodes.map(node=>({...node,...compact[node.id]}));
    }
    const visibleIds=new Set(nodes.map(node=>node.id));
    visibleEdges=visibleEdges.filter(edge=>visibleIds.has(edge.source) && visibleIds.has(edge.target));
    const routeScope=!!scope && ['facade_inbox','router','router_resident','route_relay'].every(id=>visibleIds.has(id));
    if(routeScope){
      const bundles=new Map();
      visibleEdges=visibleEdges.flatMap(edge=>{
        if(!edge._template_handoff || edge.target!=='steward_resident')return [edge];
        const key=edge.source;
        const existing=bundles.get(key);
        if(existing){
          existing.label+=' · '+edge.label;
          return [];
        }
        const bundle={...edge,_template_handoff_below:true};
        bundles.set(key,bundle);
        return [bundle];
      });
    }
    if(source.presentation){
      const connected=new Set(visibleEdges.flatMap(edge=>[edge.source,edge.target]));
      nodes=nodes.filter(node=>!node._template_binding || connected.has(node.id));
    }
    if(workshop)visibleEdges.forEach(edge=>{edge._template_inner_route=true;});
    return { nodes, edges:visibleEdges, routeScope, wires: program.normalizeProgram(authored).wires };
  }

  const graphWorld = {width:1280,height:900};
  const toWorld = ({x,y}) => ({x:x*100/graphWorld.width,y:y*100/graphWorld.height});
  const toPixels = ({x,y}) => ({x:x*graphWorld.width/100,y:y*graphWorld.height/100});

  function collapsedRolePositions({nodes,edges},presentation) {
    if(presentation?.level!=='role')return null;
    const holders=nodes.filter(node=>!node._template_binding);
    if(holders.length!==1)return null;
    const holder=holders[0];
    const position=(x,y)=>toWorld({x:graphWorld.width/2+x,y:graphWorld.height/2+y});
    const positions=new Map([[holder.id,position(0,0)]]);
    const ids=new Set(nodes.map(node=>node.id));
    const chain=(presentation.main_chain || []).filter(key=>ids.has(key));
    if(chain.includes(holder.id)){
      chain.forEach((key,i)=>positions.set(key,position((i-chain.indexOf(holder.id))*224,0)));
      nodes.filter(node=>!positions.has(node.id)).forEach((node,i)=>positions.set(node.id,position(i*180,180)));
    }else{
      // A folded holder and its interfaces form a hub, even if the
      // underlying wiring visits several of those interfaces in sequence.
      const inputs=new Set(edges.filter(edge=>edge.target===holder.id && edge.type!=='watch').map(edge=>edge.source));
      const bindings=nodes.filter(node=>node!==holder);
      const columns=[bindings.filter(node=>inputs.has(node.id)),bindings.filter(node=>!inputs.has(node.id))];
      columns.forEach((column,side)=>column.forEach((node,i)=>positions.set(node.id,
        position((side?1:-1)*224,(i-(column.length-1)/2)*172))));
    }
    return positions;
  }

  function arrangeGraph(graph,presentation,folded) {
    if(graph.routeScope){
      // Keep both emitting Effects at the bottom of the main chain so their
      // handoffs reach Steward without passing through a card or the chain.
      const positions={
        facade_resident:[305,260],facade_inbox:[500,260],router:[500,435],
        router_resident:[695,260],route_relay:[695,435],member_resident:[890,435],
        steward_resident:[598,700],
      };
      if(graph.nodes.every(node=>positions[node.id])){
        return new Map(graph.nodes.map(node=>{
          const [x,y]=positions[node.id];
          return [node.id,toWorld({x,y})];
        }));
      }
    }
    const compact=folded && collapsedRolePositions(graph,presentation);
    if(compact)return compact;
    const result=PortalHatgGraph.computeBranchAwareLayout(graph.nodes,graph.edges,{
      horizontalGap:folded?17.5:24,verticalGap:folded?19:22,
      nodeWidth:folded?13:17,nodeHeight:14,feedbackEdgeTypes:['watch','target'],componentGap:folded?19:24
    });
    const chain=presentation?.main_chain?.filter(key=>result.has(key));
    if(chain?.length){
      chain.forEach((key,index)=>result.set(key,{x:12+index*24,y:50}));
      graph.nodes.filter(node=>!chain.includes(node.id)).forEach((node,index)=>result.set(node.id,{x:36+index*25,y:82}));
    }
    return result;
  }

  function routeHandoff(edge,source,target,sourceHalf,targetHalf) {
    if(!edge._template_handoff_below)return null;
    const from={x:source.x,y:source.y+sourceHalf.y+.55};
    const side=Math.sign(source.x-target.x);
    const to={x:target.x+side*targetHalf.x*.33,y:target.y-targetHalf.y-.55};
    const gap=to.y-from.y;
    if(gap<=2)return null;
    const turn=from.y+gap*(side<0?.34:.60);
    return {points:[from,{x:from.x,y:turn},{x:to.x,y:turn+gap*.18},to],
      label:{x:from.x,y:turn}};
  }

  function placement(body) {
    const source=collections(PortalJSON.clone(body));
    const layout={...autoLayout(source),...source.layout};
    const slot=source.roles.find(row=>row.from==='target');
    const points=Object.values(layout);
    const anchor=slot ? layout[slot.key] : {x:points.length ? points.reduce((n,p)=>n+p.x,0)/points.length : 50,
      y:points.length ? points.reduce((n,p)=>n+p.y,0)/points.length : 50};
    return {layout,anchor,slot:slot?.key || ''};
  }

  // A temporary graph uses the same node/port/edge projection and camera as
  // the destination. Its anchor, rather than the browser drag image, is hit-tested.
  function isManualEvent(node) {
    return node?.kind === 'event_source' && node.config?.event_type === 'manual.triggered';
  }

  function previewRunControl(node) {
    if (!isManualEvent(node) && !node.manualPreview) return null;
    return {action:node.manualPreview ? 'trigger-function-block' : 'emit-manual-event',
      presentation:node.manualPreview ? 'corner' : '', run:true, preview:true, disabled:true,
      iconName:'play', label:t('运行'), title:t('施加后可运行')};
  }

  function placementPreview(view, body, onViewportChange) {
    const geometry=placement(body), graph=project(body);
    const bindingIds = new Set(graph.nodes.filter(node => node._template_binding).map(node => node.id));
    const root=document.createElement('div');root.className='hatgCanvas templatePlacementPreview';
    root.setAttribute('aria-hidden','true');
    root.innerHTML='<div class="hatgWorld"><svg class="hatgEdges" viewBox="0 0 100 100" preserveAspectRatio="none"><g data-layer="edges"></g><g data-layer="effects"></g></svg><div class="hatgEdgeLabels"></div><div class="hatgNodes"></div></div>';
    mountNodeStyles(root);
    view.root.append(root);
    const controller=PortalHatgGraph.createGraph({root,world:root.firstElementChild,
      edgeLayer:root.querySelector('[data-layer="edges"]'),effectLayer:root.querySelector('[data-layer="effects"]'),
      labelLayer:root.querySelector('.hatgEdgeLabels'),nodeLayer:root.querySelector('.hatgNodes'),
      worldWidth:1280,worldHeight:900,scaleExtent:[.01,10],nodeContent,nodeControl:previewRunControl,
      portsForNode:node=>PortalLineageProgram.portsForNode(node)});
    controller.render({nodes:graph.nodes,edges:graph.edges,layoutInteractive:false,selectionEnabled:false});
    root.dataset.anchor=geometry.slot;
    root.querySelectorAll('[data-node-id]').forEach(element=>{
      element.classList.add('templatePlacementNode');
      element.classList.toggle('is-template-binding',bindingIds.has(element.dataset.nodeId));
    });
    const anchorNode = geometry.slot && root.querySelector(`[data-node-id="${CSS.escape(geometry.slot)}"]`);
    const worldWidth = Number(root.dataset.worldWidth), worldHeight = Number(root.dataset.worldHeight);
    let lastEvent=null,destroyed=false;
    const stopCamera=onCameraChange(view.root,()=>{if(lastEvent&&!destroyed)onViewportChange(lastEvent);});
    function move(event) {
      lastEvent=event;
      // Live placement offsets the slot for Resident binding. The workshop
      // uses the cursor itself for both the preview and the saved position.
      const offset = view.pointerOffset ?? 28;
      const clientX = event.clientX + offset, clientY = event.clientY + offset;
      const anchor=view.controller.screenToPosition(clientX,clientY);
      let hit=document.elementFromPoint(clientX,clientY)?.closest('[data-node-id]');
      if(!view.root.contains(hit)||!geometry.slot)hit=null;
      const candidate=hit?.dataset.nodeId;
      const resident=candidate && view.residents?.().find(row=>row.id===candidate && row.accessible!==false);
      const bounds=resident ? hit.getBoundingClientRect() : null;
      const target=resident ? view.controller.screenToPosition(bounds.left+bounds.width/2,bounds.top+bounds.height/2) : anchor;
      // Translation preserves the shape of every route. Keep the rendered
      // graph and move its world with the pointer at the host camera's scale.
      const camera = view.controller.getTransform();
      controller.setTransform({
        x: camera.x + (target.x - geometry.anchor.x) * worldWidth * camera.k / 100,
        y: camera.y + (target.y - geometry.anchor.y) * worldHeight * camera.k / 100,
        k: camera.k,
      }, {duration:0});
      root.dataset.boundResident=resident?.id || '';
      if (anchorNode) anchorNode.classList.toggle('templateDropTarget', !!resident);
      return {x:target.x,y:target.y,hit:resident ? hit : null,
        event:{clientX,clientY,target:resident ? hit : view.root}};
    }
    return {move,destroy(){destroyed=true;stopCamera();controller.destroy();root.remove();}};
  }

  function mount({ root, body, workshop = false, readOnly = false, viewState = {}, groups = () => [], scope = () => null, residentInfo = () => null, onOpenResident = () => {}, onOpenDuty = null, isReadonly = () => false, onBeforeChange = () => {}, onChange = () => {}, onSelect = () => {} }) {
    const program = PortalLineageProgram;
    const factory = PortalHatgGraph?.createGraph;
    if (!program || !factory) throw new Error(t('HATG 图形引擎未加载'));
    const minFitScale=workshop ? .6 : .2;
    const scaleExtent=[readOnly ? minFitScale : .2,2];
    let selected = '';
    let wireDraft = null;
    let current = { nodes: [], edges: [], wires: [] };
    let validateWireTarget;
    let currentNodesById = new Map();
    let hintTimer = null;
    root.classList.add('portalHatgOverlayComponent', 'templateGraph');
    root.classList.toggle('is-workshop',workshop);
    root.innerHTML = `<div class="templateGraphPalette" ${workshop ? 'hidden' : ''} role="toolbar" aria-label="${esc(t('添加到结构'))}">
      </div>
      <div class="templateGraphStage">
        <div class="hatgCanvas templateGraphCanvas" tabindex="0" aria-label="${esc(t('模板结构图：拖动节点调整位置，先点输出端口再点输入端口连线'))}">
          <div class="hatgWorld"><svg class="hatgEdges" viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"><defs>${WIRE_KINDS.map(kind => `<marker id="templateGraph-${kind}-arrow" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="5" markerHeight="5" orient="auto-start-reverse"><path d="M 0 0 L 10 5 L 0 10 z" fill="context-stroke"/></marker>`).join('')}</defs><g data-layer="edges"></g><g data-layer="effects"></g></svg>
            <div class="hatgEdgeLabels"></div><div class="hatgNodes"></div></div>
        </div>
        <div class="templateGraphNavigation" role="toolbar" aria-label="${esc(t('画布视图'))}">
          <button type="button" class="portalButton is-icon" data-graph-zoom-out aria-label="${esc(t('缩小'))}" data-portal-icon="minus"></button>
          <output data-graph-zoom aria-label="${esc(t('当前比例'))}"></output>
          <button type="button" class="portalButton is-icon" data-graph-zoom-in aria-label="${esc(t('放大'))}" data-portal-icon="plus"></button>
          <button type="button" class="portalButton is-compact" data-graph-reset aria-label="${esc(t('回到100%'))}" title="${esc(t('回到100%'))}">1:1</button>
          <button type="button" class="portalButton is-icon" data-graph-fit aria-label="${esc(t('适合窗口'))}" title="${esc(t('适合窗口'))}" data-portal-icon="fit-view"></button>
          <button type="button" class="portalButton is-compact" data-graph-arrange>${esc(t('整理'))}</button>
        </div>
        <p class="templateGraphEmpty">${esc(t('从上方添加角色或组件，开始搭建结构。'))}</p>
        <p class="templateGraphHint" data-graph-hint role="status" hidden></p>
      </div>`;
    mountNodeStyles(root);
    const canvas = root.querySelector('.hatgCanvas');
    const summaryBindings = new Map();
    function bindDutySummary(element,nodeId) {
      const dutySummary=document.createElement('aside');
      dutySummary.className='templateDutySummary';dutySummary.hidden=true;dutySummary.tabIndex=0;
      dutySummary.dataset.residentSummary=nodeId;
      dutySummary.setAttribute('role','region');dutySummary.setAttribute('aria-label',t('模板职责清单'));root.append(dutySummary);
      const hide=()=>popover.close();
      let content = '';
      const renderContent=()=>{
        const meta=residentInfo(nodeId) || residentContexts(body())[nodeId] || currentNodesById.get(nodeId)._template_menu;
        const next=`<strong>${esc(meta.title)}</strong><ol>${meta.duties.map(duty=>`<li>${onOpenDuty?`<button type="button" class="portalButton is-quiet is-compact" data-portal-tooltip-opt-out="1" data-summary-duty="${esc(duty.key)}">${esc(duty.title)}</button>`:esc(duty.title)}</li>`).join('')}</ol>${meta.duties.length?'':`<p>${esc(t('暂无职责'))}</p>`}<button type="button" class="portalButton is-compact" data-portal-tooltip-opt-out="1" data-summary-menu>${esc(t('打开模板 Resident 菜单'))}</button>`;
        if (content !== next) {
          dutySummary.innerHTML=next;
          content=next;
          dutySummary.querySelector('[data-summary-menu]').onclick=()=>{hide();onOpenResident(nodeId);};
          dutySummary.querySelectorAll('[data-summary-duty]').forEach(button=>button.onclick=()=>{
            hide();onOpenDuty(nodeId,button.dataset.summaryDuty);
          });
        }
      };
      const popover = bindDutySummaryPopover(element, dutySummary, renderContent, () => !canvas.matches(':active'));
      return popover;
    }
    const states = root.appendChild(document.createElement('style'));
    const hintNode = root.querySelector('[data-graph-hint]');
    const hint = message => {
      clearTimeout(hintTimer);
      hintNode.textContent = message || '';
      hintNode.hidden = !message;
      if (message) hintTimer = setTimeout(() => { hintNode.hidden = true; }, 3600);
    };


    function render() {
      current = project(body(), {workshop,groups:groups(),scope:scope()});
      canvas.classList.toggle('is-folded-recipe',isFoldedRecipe());
      if (readOnly) {
        const positions=viewState.positions ||= {};
        const automatic=arrangedPositions();
        current.nodes.forEach(node=>Object.assign(node,positions[node.id] || automatic.get(node.id)));
      }
      currentNodesById = new Map(current.nodes.map(node => [node.id, node]));
      const selectedEdge = current.edges.some(edge => edge.id === selected);
      validateWireTarget = program.createConnectionValidator({ existingWires: current.wires, nodes: current.nodes });
      states.textContent = edgeStateRules(body()) + (workshop ? slotRules(body()) : '');
      if (selected && !currentNodesById.has(selected) && !selectedEdge) selected = '';
      controller.render({
        nodes: current.nodes, edges: current.edges, layoutInteractive: true, selectionEnabled: false,
        selectedNodeId: currentNodesById.has(selected) ? selected : '',
        selectedEdgeId: selectedEdge ? selected : '',
        wireDraft,
      });
      const summaryCards = new Set();
      canvas.querySelectorAll('[data-node-id]').forEach(element=>{
        const node=currentNodesById.get(element.dataset.nodeId);
        element.classList.toggle('is-template-binding',!!node?._template_binding);
        element.classList.toggle('is-template-external',!!node?._template_external && !node?._template_binding);
        if (!node?._template_menu) return;
        element.tabIndex = 0;
        element.setAttribute('aria-label', `${node.title} · ${t('模板 Resident 菜单')}`);
        element.removeAttribute('title');
        for (const control of element.querySelectorAll('[title],button,[role=button]')) {
          control.removeAttribute('title');
          control.dataset.portalTooltipOptOut = '1';
          control.removeAttribute('data-portal-tooltip');
        }
        summaryCards.add(element);
        if (!summaryBindings.has(element)) summaryBindings.set(element, bindDutySummary(element, node.id));
        summaryBindings.get(element).refresh();
      });
      for (const [element,binding] of summaryBindings) {if(!summaryCards.has(element)){binding.destroy();summaryBindings.delete(element);}}
      canvas.querySelectorAll('[data-node-open-menu]').forEach(button=>{button.dataset.templateResidentMenu=button.dataset.nodeOpenMenu;});
      root.dataset.graphEmpty = String(!current.nodes.length);
    }

    function select(key) {
      selected = key || '';
      render();
      onSelect(selected,currentNodesById.get(selected));
    }

    // `work` edits the body and returns the key to select, or nothing to keep the selection.
    function change(work) {
      if (readOnly) return;
      try { onBeforeChange(); } catch (error) { hint(String(error.message || error)); return; }
      const key = work(collections(body()));
      if (key !== undefined) selected = key;
      render();
      onChange(selected);
      onSelect(selected);
    }

    const point = position => ({ x: Math.round(position.x * 100) / 100, y: Math.round(position.y * 100) / 100 });
    function isFoldedRecipe(){
      return readOnly && !scope() && ['role','organization'].includes(body().presentation?.level);
    }
    function arrangedPositions(){
      return arrangeGraph(current,body().presentation,isFoldedRecipe());
    }
    function moveEnd(moved){
      if(!readOnly){change(keepPlaces);return;}
      const nodes=(Array.isArray(moved)?moved:[moved]).filter(Boolean);
      for(const node of nodes)viewState.positions[node.id]=point(node);
      render();
    }
    function arrange(){
      const positions=Object.fromEntries(arrangedPositions());
      if(readOnly){viewState.positions={};render();}
      else change(source=>{source.layout={...source.layout,...positions};});
      fit();
    }
    const fitOptions={duration:0,maxScale:workshop?1:1.1,minScale:minFitScale,...(workshop?{padding:40}:{})};
    function fit(){controller.fit(fitOptions);}

    // Once anything is placed by hand, every node keeps the place it is drawn at.
    function keepPlaces(source) {
      source.layout = Object.fromEntries(current.nodes.map(node => [node.id, point(node)]));
    }

    // A clicked palette item lands on the first free place near the middle of the view.
    function center() {
      const bounds = controller.getVisibleWorldBounds();
      const middle = { x: (bounds.minX + bounds.maxX) / 2, y: (bounds.minY + bounds.maxY) / 2 };
      const offsets = [[0, 0], [1, 0], [0, 1], [1, 1], [-1, 0], [0, -1], [-1, 1], [1, -1], [-1, -1], [2, 0], [2, 1], [0, 2], [2, 2]];
      const free = offsets.map(([dx, dy]) => ({ x: middle.x + dx * 18, y: middle.y + dy * 14 }))
        .find(spot => current.nodes.every(node => Math.abs(node.x - spot.x) >= 17 || Math.abs(node.y - spot.y) >= 13));
      return free || middle;
    }

    function addComponent(kind, position = center()) {
      const definition = program.manifest.component_kinds[kind];
      if (!program.componentKinds.includes(kind)) return;
      change(source => {
        const key = nextKey(source, kind === 'event_source' ? 'event' : kind);
        keepPlaces(source);
        source.components.push({ key, kind, title: definition.default_title || definition.title || kind, config: PortalJSON.clone(definition.default_config || {}) });
        source.layout[key] = point(position);
        return key;
      });
    }

    function addRole(from, position = center()) {
      if (!Object.hasOwn(ROLE_PREFIX, from)) return;
      change(source => {
        const taken = ['roles', 'components', 'wires'].some(list => source[list].some(item => item.key === ROLE_PREFIX[from]));
        const key = taken ? nextKey(source, ROLE_PREFIX[from]) : ROLE_PREFIX[from];
        keepPlaces(source);
        source.roles.push({ key, from, title: '', ...(from === 'new' ? { provider: 'codex', settings: {} } : {}) });
        source.layout[key] = point(position);
        return key;
      });
    }

    // Delete marks a found element for deletion and a second Delete keeps it again;
    // anything the template creates is removed from the template.
    function addControl(kind, position = center()) {
      change(source => {
        const key = nextKey(source, kind);
        keepPlaces(source);
        if (kind === 'loop') {
          const recipe = PortalJSON.clone(loopRecipe);
          for (const list of ['roles', 'components', 'wires']) {
            for (const row of recipe[list]) {
              const old = row.key;
              row.key = nextKey(source, old);
              renameKey(recipe, old, row.key);
              source[list].push(row);
            }
          }
          const origin = recipe.layout[recipe.roles[0].key];
          for (const [id, p] of Object.entries(recipe.layout)) {
            source.layout[id] = {x:position.x+p.x-origin.x,y:position.y+p.y-origin.y};
          }
          return recipe.roles[0].key;
        }
        source.components.push(controlComponent(kind, key));
        source.layout[key] = point(position);
        return key;
      });
    }
    function insertPrimitive(kind, position) {
      if (Object.hasOwn(program.controlPresets, kind)) return addControl(kind, position);
      if (kind === 'resident') return addRole('new', position);
      return addComponent(kind, position);
    }
    function inspectControl(host, key, reviewId = key) {
      const node = currentNodesById.get(key);
      if (!node?.control_kind) return false;
      host.hidden = false;
      if (host.firstElementChild?.dataset.controlId === key && host.firstElementChild.dataset.dirty) return true;
      mountControlInspector(host, node, {close:()=>select(''), review:(decision,draftHash)=>{
        host.dispatchEvent(new CustomEvent('workshop:review-effect',{bubbles:true,detail:{effectId:reviewId,decision,draftHash}}));
      }, apply:readOnly || isReadonly(key) ? null : (mode, settings, title) => {
        const source = collections(body());
        const id = node.id;
        const wires = source.wires.filter(row => row.source === id || row.target === id);
        if (wires.some(wire => wire.target === id && Number(/^invoke:in_(\d+)$/.exec(wire.target_port)?.[1]) > settings.input_count))
          throw new Error(t('移除输入引脚前请先迁移其连线'));
        if (wires.some(wire => wire.source === id && wire.source_port?.startsWith('output:') &&
          !settings.branches.includes(wire.source_port.slice(7)))) throw new Error(t('移除出口前请先迁移其连线'));
        if ((mode === 'effect') !== (node.kind === 'effect') && wires.some(wire => wire.kind !== 'route')) {
          throw new Error(t('请先移除依赖当前执行类型的绑定线'));
        }
        const card=host.firstElementChild;
        change(source => {
          const oldList = node.kind === 'effect' ? source.components : source.roles;
          const index = oldList.findIndex(row => row.key === id);
          if (index < 0) throw new Error(t('节点已移除'));
          const old = oldList[index];
          if (old.config?.script_draft && mode !== 'effect') throw new Error(t('请先确认或取消候选脚本，再转换执行方式'));
          const list = mode === 'effect' ? source.components : source.roles;
          const record = list === oldList ? old : {key:id, title:old.title};
          if (list !== oldList) {oldList.splice(index, 1); list.push(record);}
          delete card.dataset.dirty;
          Object.assign(record, {title, control_kind:node.control_kind, control_settings:settings});
          if (mode === 'effect') {
            record.kind = 'effect';
            const config = record.config ||= {endpoints:[]};
            if (old.kind === 'effect' && (config.script_draft || settings.program_script !== config.script)) {
              config.script_draft = {...config.script_draft, description:settings.description, script:settings.program_script,
                endpoints:config.script_draft?.endpoints || config.endpoints || [], confirm_by:settings.confirm_by};
            } else config.script = settings.program_script;
          } else {record.from ||= 'new'; record.settings ||= {};}
          for (const wire of wires) Object.assign(wire.config ||= {}, program.controlWireSettings(wire,
            wire.source === id ? record : null, wire.target === id ? record : null));
          return id;
        });
      }});
      return true;
    }
    function deleteSelected() {
      const key = selected;
      if (isReadonly(key)) { hint(t('外部对象只读，请编辑引用它的连线')); return; }
      const item = collections(body()).match.find(row => row.key === key);
      if (item?.kind === 'resident') { hint(t('已有 Resident 不能删除；可在右侧移出查找')); return; }
      change(source => {
        if (!item) { removeElement(source, key); return ''; }
        if (item.op === 'delete') item.op = 'keep';
        else { item.op = 'delete'; delete item.update; }
        return key;
      });
    }

    function connect(port) {
      if (readOnly) return;
      const normalized = program.normalizePort(port);
      if (!normalized?.node_id || (!normalized.port_id && normalized.type !== "object")) return;
      if (!wireDraft) {
        if (normalized.direction !== 'out') { hint(t('请先选择一个输出端口开始连线。')); return; }
        wireDraft = normalized;
        hint(t('选择高亮的卡片或入口完成连接；Esc 或点击空白处取消。'));
        render();
        return;
      }
      if (normalized.node_id === wireDraft.node_id && normalized.port_id === wireDraft.port_id && normalized.direction === wireDraft.direction) {
        wireDraft = null; hint(''); render(); return;
      }
      const validation = program.validateConnection(wireDraft, normalized, { existingWires: current.wires, nodes: current.nodes });
      if (!validation?.ok) { hint(failures()[validation?.reason] || t('无法连接这两个端口')); return; }
      wireDraft = null;
      hint('');
      change(source => {
        const key = nextKey(source, 'wire');
        const wire = { key, kind: validation.type, source: validation.source.node_id, source_port: validation.source.port_id,
          target: validation.target.node_id,
          ...(validation.target.port_id ? { target_port: validation.target.port_id } : {}), config: {},
          };
        wire.config = program.controlWireSettings(wire, currentNodesById.get(wire.source), currentNodesById.get(wire.target));
        source.wires.push(wire);
        return key;
      });
    }

    const controller = factory({
      root: canvas,
      nodeDoubleClickDelay: 240,
      routeEdge: routeHandoff,
      world: canvas.querySelector('.hatgWorld'),
      edgeLayer: canvas.querySelector('[data-layer="edges"]'),
      effectLayer: canvas.querySelector('[data-layer="effects"]'),
      labelLayer: canvas.querySelector('.hatgEdgeLabels'),
      nodeLayer: canvas.querySelector('.hatgNodes'),
      worldWidth: graphWorld.width,
      worldHeight: graphWorld.height,
      scaleExtent,
      zoomValue: root.querySelector('[data-graph-zoom]'),
      zoomInButton: null,
      zoomOutButton: null,
      resetButton: root.querySelector('[data-graph-reset]'),
      fitButton: null,
      fitOptions,
      nodeContent,
      nodeControl: previewRunControl,
      nodeOpenMenu:node=>node._template_menu ? {label:t('打开模板 Resident 菜单')} : null,
      onNodeOpenMenu:node=>onOpenResident(node.id),
      portsForNode: node => program.portsForNode(node),
      connectionTargets: (source, item) => program.connectionTargets(source, item),
      isPortCompatible: (source, target) => validateWireTarget(source, target).ok,
      onPortClick: port => connect(port),
      onWireDraftCancel: () => { wireDraft = null; hint(''); render(); },
      onPrimitiveDrop: insertPrimitive,
      onNodeClick: node => select(node.id),
      onNodeDoubleClick: node => {
        if (node.control_kind) select(node.id);
        else if (node._template_menu) onOpenResident(node.id);
      },
      onEdgeClick: edge => edge.loop_counter ? select(edge.source) : select(edge.id),
      onBackgroundClick: () => { if (selected) select(''); },
      onNodeMoveEnd: moveEnd,
      onNodesMoveEnd: moveEnd,
    });

    const abort = new AbortController();
    const stopCamera=onCameraChange(canvas,()=>{
      if(readOnly){
        viewState.camera=controller.getTransform();
        viewState.foldedCamera=isFoldedRecipe();
      }
    });
    const summaryResize=new ResizeObserver(()=>{
      summaryBindings.forEach(binding=>binding.refresh());
    });
    summaryResize.observe(root);
    root.addEventListener('click', event => {
      if(event.target.closest('[data-graph-arrange]')){arrange();return;}
      if(event.target.closest('[data-graph-fit]')){fit();return;}
      const zoom=event.target.closest('[data-graph-zoom-in],[data-graph-zoom-out]');
      if(zoom){const old=controller.getTransform(),k=Math.max(scaleExtent[0],Math.min(scaleExtent[1],old.k*(zoom.hasAttribute('data-graph-zoom-in')?1.25:.8))),ratio=k/old.k;
        controller.setTransform({x:canvas.clientWidth/2-(canvas.clientWidth/2-old.x)*ratio,y:canvas.clientHeight/2-(canvas.clientHeight/2-old.y)*ratio,k},{duration:0});return;}
    }, { signal: abort.signal });
    const editorTools = workshop || readOnly ? null : mountTools({
      root: root.querySelector('.templateGraphPalette'),
      items: authoringItems({includeResident:true}),
      primitiveDrag: true,
      onInsert: (id, from) => id === 'workshop_resident' ? addRole(from) : insertPrimitive(id.slice('workshop_'.length)),
    });
    canvas.addEventListener('keydown', event => {
      const node=event.target.closest('[data-node-id]');
      if(node && ['Enter','ContextMenu'].includes(event.key) && current.nodes.find(item=>item.id===node.dataset.nodeId)?._template_menu){event.preventDefault();onOpenResident(node.dataset.nodeId);return;}
      if (!['Delete', 'Backspace'].includes(event.key) || !selected || event.target.closest('input, textarea, select')) return;
      event.preventDefault();
      deleteSelected();
    }, { signal: abort.signal });

    render();
    const camera=viewState.camera;
    // Refit cameras saved for the old default coordinates, while keeping
    // deliberately arranged positions and their saved camera.
    const defaultPositions=!Object.keys(viewState.positions || {}).length;
    const oldFoldedCamera=isFoldedRecipe()&&!viewState.foldedCamera&&defaultPositions;
    const oldRouteCamera=current.routeScope&&!viewState.routeLayout&&defaultPositions;
    if(current.routeScope)viewState.routeLayout=true;
    if(readOnly&&camera?.k>=scaleExtent[0]&&!oldFoldedCamera&&!oldRouteCamera){
      controller.setTransform(camera,{duration:0});
    }else fit();
    return Object.freeze({
      render, select, inspectControl, reveal:key=>controller.ensureNodeVisible(key), addComponent, insertionPosition:center,
      position: event => controller.screenToPosition(event.clientX, event.clientY),
      placementView: () => ({root:canvas,controller,pointerOffset:0}),
      selected: () => selected,
      fit, arrange,
      remove: key => { if (!isReadonly(key)) change(source => { removeElement(source, key); return ''; }); },
      destroy() { editorTools?.destroy();stopCamera();summaryResize.disconnect();summaryBindings.forEach(binding=>binding.destroy());clearTimeout(hintTimer); abort.abort(); controller.destroy(); root.replaceChildren(); },
    });
  }

  function controlComponent(kind, key) {
    const preset = PortalLineageProgram.controlPresets[kind];
    return {key, kind:'effect', title:preset.title, control_kind:kind, control_settings:{branches:[...preset.branches],output_count:preset.branches.length}, config:{script:preset.script, endpoints:[]}};
  }
  function authoringItems({includeResident=false} = {}) {
    const items = [], body = (list,row) => ({roles:[],components:[],wires:[],match:[],[list]:[row]});
    const add = (key,title,content,icon) => items.push({template_id:`workshop_${key}`,kind:'structure',title,targets:['canvas'],toolbox_group:'primitives',body:content,icon});
    if(includeResident)add('resident','Resident',body('roles',{key:'resident',from:'new',settings:{}}),'user');
    for (const kind of PortalLineageProgram.componentKinds) {
      const definition = PortalLineageProgram.manifest.component_kinds[kind];
      add(kind,definition.title,body('components',{key:kind,kind,title:definition.default_title || definition.title,config:PortalJSON.clone(definition.default_config || {})}),definition.icon || kind);
    }
    for (const [kind, preset] of Object.entries(PortalLineageProgram.controlPresets)) {
      add(kind, preset.title, kind === 'loop' ? PortalJSON.clone(loopRecipe) : body('components', controlComponent(kind, kind)), preset.icon);
      items.at(-1).toolbox_group = 'flow';
    }
    return items;
  }

  function bindChoiceMenu(button, menu, choose) {
    const abort = new AbortController();
    const listen = (target, type, handler) => target.addEventListener(type, handler, {signal:abort.signal});
    const items = [...menu.querySelectorAll('[data-choice]')];
    const popover = window.PortalOverlay.bindPopover({
      trigger:button, panel:menu, topLayer:true, placement:'bottom-start', gap:4,
    });
    const open = popover.isOpen;
    function close(restoreFocus = false) {
      popover.close();
      if (restoreFocus) button.focus({preventScroll:true});
    }
    function show(last = false) {
      if (button.disabled) return;
      popover.open();
      (last ? items.at(-1) : items.find(item=>item.getAttribute('aria-checked')==='true') || items[0])?.focus({preventScroll:true});
    }
    listen(button,'click',()=>open()?close(true):show());
    listen(button,'keydown',event=>{
      if (!['ArrowDown','ArrowUp'].includes(event.key)) return;
      event.preventDefault();
      show(event.key==='ArrowUp');
    });
    listen(button,'dragstart',()=>close());
    listen(menu,'click',event=>{
      const item=event.target.closest('[data-choice]');
      if(item){close(true);choose(item.dataset.choice);}
    });
    listen(menu,'keydown',event=>{
      if(event.key==='Tab'){close(true);return;}
      const at=items.indexOf(document.activeElement);
      const next={ArrowDown:(at+1)%items.length,ArrowUp:(at+items.length-1)%items.length,Home:0,End:items.length-1}[event.key];
      if(next===undefined && event.key!=='Escape')return;
      event.preventDefault();event.stopPropagation();
      if(event.key==='Escape')close(true);
      else items[next]?.focus({preventScroll:true});
    });
    return {close,destroy(){popover.destroy();abort.abort();}};
  }

  function mountTools({root,items = authoringItems(),onInsert,primitiveDrag = false}) {
    const buttonMarkup = item => {
      const resident=item.template_id==='workshop_resident';
      return `<button type="button" class="portalButton is-icon" data-template-id="${esc(item.template_id)}" draggable="true" aria-label="${esc(t(item.title))}" data-portal-tooltip="${esc(t(item.title))}" title="${esc(t(item.title))}" ${resident?'data-insert-resident aria-haspopup="menu" aria-expanded="false"':''}><span data-portal-icon="${esc(item.icon)}" aria-hidden="true"></span></button>`;
    };
    root.innerHTML = [['primitives','原语'], ['flow','流控']].map(([group,label]) => {
      const buttons = items.filter(item => item.toolbox_group === group).map(buttonMarkup);
      return buttons.length ? `<div class="workshopToolGroup" role="group" aria-label="${esc(t(label))}"><small>${esc(t(label))}</small>${buttons.join('')}</div>` : '';
    }).join('');
    const abort = new AbortController();
    const resident = root.querySelector('[data-insert-resident]');
    let residentMenu;
    if(resident){
      root.insertAdjacentHTML('beforeend',`<div class="workshopChoiceMenu" popover role="menu" aria-label="Resident" data-resident-menu>
        <button type="button" class="portalButton is-quiet is-compact" role="menuitem" tabindex="-1" data-choice="new">${esc(t('新建 Resident'))}</button>
        <button type="button" class="portalButton is-quiet is-compact" role="menuitem" tabindex="-1" data-choice="target">${esc(t('目标 Resident（留空，施加时绑定）'))}</button>
      </div>`);
      residentMenu=bindChoiceMenu(resident,root.querySelector('[data-resident-menu]'),from=>onInsert('workshop_resident',from));
    }
    root.addEventListener('click',event => {
      const button = event.target.closest('[data-template-id]');
      if (button && button!==resident && !button.disabled) onInsert(button.dataset.templateId);
    },{signal:abort.signal});
    if (primitiveDrag) root.addEventListener('dragstart',event => {
      const item = items.find(item=>item.template_id === event.target.closest('[data-template-id]')?.dataset.templateId);
      if (!item) return;
      event.dataTransfer.setData(PRIMITIVE_MIME, item.template_id.slice('workshop_'.length));
      event.dataTransfer.effectAllowed = 'copy';
    },{signal:abort.signal});
    return {
      setEnabled(enabled, hint = t('请切换到图视图后插入')) {
        if (!enabled) residentMenu?.close();
        for (const button of root.querySelectorAll('[data-template-id]')) {
          button.disabled = !enabled;
          button.draggable = enabled;
          button.title = button.dataset.portalTooltip = enabled ? button.getAttribute('aria-label') : hint;
        }
      },
      destroy() { residentMenu?.destroy(); abort.abort(); root.replaceChildren(); },
    };
  }
  return Object.freeze({ mount, project, dutyScope, bindings, residentContexts, residentDuties, placement, placementPreview, thumbnail, removeElement, renameKey, effectiveConfig, isWireKind, authoringItems, mountTools, bindChoiceMenu });
})();
