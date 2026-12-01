import { matchesCurrentModuleMap } from '../shared/current-module-map.js';
import { REPOSITORY, MAP_REF, EVOLUTION_REF } from '../shared/current-sources.js';
// Architecture relations are evidence associations, never inferred call order.
export { REPOSITORY, MAP_REF, EVOLUTION_REF };
export const MANIFEST_REF = 'workspace_04ad72d24263/file/release-runtime-v1/workspace_13209cb6666b/architecture-evidence/manifest.json';
export const unique = values => [...new Set(values)];
export const key = (type, id) => `${type}:${id}`;

export function sourceAnchors(text) {
  const result = { modules: {}, protocols: {}, directions: {} };
  let section, listIndent;
  String(text).split('\n').forEach((line, index) => {
    const key = line.match(/^([\w.-]+):(?:\s|$)/);
    if (key) {
      section = Object.hasOwn(result, key[1]) ? result[key[1]] : null;
      listIndent = undefined;
      return;
    }
    if (!section) return;
    const row = line.match(/^( *)-\s+(.*)$/);
    if (!row) return;
    listIndent ??= row[1].length;
    if (row[1].length !== listIndent) return;
    const id = row[2].match(/^id:\s*["']?([\w.-]+)["']?\s*(?:#.*)?$/);
    if (id) section[id[1]] = index + 1;
  });
  return result;
}

export function validateMap(map) {
  if (!map || !Array.isArray(map.modules) || !Array.isArray(map.protocols)) throw new Error('模块地图格式不受支持');
  for (const items of [map.modules, map.protocols]) {
    if (items.some(x => !x || typeof x.id !== 'string') || unique(items.map(x => x.id)).length !== items.length) throw new Error('地图包含无效或重复身份');
  }
  const ids = new Set(map.modules.map(m => m.id));
  for (const m of map.modules) {
    if (m.parent && !ids.has(m.parent)) throw new Error('模块父级缺失');
    const chain = new Set([m.id]); let parent = m.parent;
    while (parent) { if (chain.has(parent)) throw new Error('模块父级形成循环'); chain.add(parent); parent = map.modules.find(x => x.id === parent)?.parent; }
  }
  const owned = new Set();
  for (const item of [map.system, ...map.modules, ...map.protocols].filter(Boolean)) {
    if (item.designs == null) continue;
    if (!Array.isArray(item.designs)) throw new Error('Design 主归属列表无效');
    for (const ref of item.designs) {
      if (typeof ref !== 'string' || !ref.trim()) throw new Error('Design 身份无效');
      if (owned.has(ref)) throw new Error('Design 主归属不唯一');
      owned.add(ref);
    }
  }
  return map;
}

// The shared current-map contract checks the authoritative resource identity.
export function evolutionBinding(data) {
  if (!data.evolutionAvailable) return { valid: false, reason: '演化来源不可读或缺失' };
  const binding = data.moduleMap;
  if (!matchesCurrentModuleMap(binding, { ref: MAP_REF })) {
    return { valid: false, reason: '方向模块映射未绑定当前地图，待重新映射' };
  }
  return { valid: true, reason: '' };
}

export function ancestors(modules, id) {
  const out = []; const seen = new Set(); let item = modules.find(m => m.id === id);
  while (item && !seen.has(item.id)) { out.unshift(item.id); seen.add(item.id); item = modules.find(m => m.id === item.parent); }
  return out;
}

export function semanticObject(data, node) {
  if (data.mode !== 'current' || !node?.ref) return null;
  return { ref: node.ref, kind: ['module', 'protocol', 'instruction', 'direction'].includes(node.type) ? `${node.type}:${node.localId}` : node.type,
    status: ['plan', 'direction'].includes(node.type) ? 'proposed' : 'current', source: node.source || data.mapRef, observed_at: data.observedAt };
}

// Lookup is against viewer-authorized facts, independent of camera and expansion.
export function semanticNode(data, type, id) {
  const status = 'current';
  const source = data.mapRef;
  const anchor = (section, localId) => { const line = data.anchors?.[section]?.[localId]; return source + (Number.isInteger(line) && line > 0 ? `#L${line}` : ''); };
  if (type === 'module' || type === 'protocol') {
    const item = data[type === 'module' ? 'modules' : 'protocols']?.find(x => x.id === id);
    if (!item) return null;
    return { id: key(type, id), type, localId: id, label: item.title || id,
      subtitle: type === 'module' ? item.responsibility || '' : item.description || '',
      parent: type === 'module' && item.parent ? key('module', item.parent) : undefined,
      ref: anchor(type === 'module' ? 'modules' : 'protocols', id), source, status, data: item };
  }
  if (type === 'design') {
    const meta = data.designMeta?.[id];
    if (!meta) return null;
    return { id: key(type, id), type, localId: id, label: meta.title || id,
      subtitle: meta.metaness == null ? 'Design · 未分级' : `Design · metaness ${meta.metaness}`,
      ref: id, source, status, data: meta };
  }
  if (type === 'plan') {
    const plan = data.plans?.find(p => p.id === id);
    return plan ? { id: key(type, id), type, localId: id, label: plan.title || id, subtitle: '拟议关联',
      ref: id, source: data.evolutionRef, status: 'proposed', data: plan } : null;
  }
  if (type === 'instruction' && data.mode === 'current') {
    const instruction = data.instructions?.find(i => (i.instruction || i.name) === id);
    const owner = instruction && data.modules.find(m => m.instruction_owners?.includes(instruction.owner));
    return owner ? { id: key(type, id), type, localId: id, label: id, subtitle: `owner · ${instruction.owner}`,
      ref: anchor('modules', owner.id), source, status, data: instruction } : null;
  }
  return null;
}

// v2 directions own their range; Plans are an independent optional association.
export function directionSelection(data, object) {
  if (data.mode !== 'current' || !data.evolutionAvailable || object.source !== data.evolutionRef ||
      object.ref?.split('#')[0] !== data.evolutionRef || !object.kind?.startsWith('direction:')) return null;
  const id = object.kind.slice('direction:'.length);
  const direction = data.directions?.find(d => d.id === id);
  const line = data.evolutionAnchors?.directions[id];
  if (!direction || !line) return null;
  const binding = evolutionBinding(data);
  const plans = data.plans.filter(p => direction.plans?.includes(p.id));
  const declared = unique(direction.modules || []);
  const modules = binding.valid && direction.module_mapping !== 'needs_review' ? declared.filter(id => data.modules.some(m => m.id === id)) : [];
  return { id: key('direction', id), type: 'direction', localId: id, label: direction.title || id,
    subtitle: direction.description || '', status: 'proposed', ref: `${data.evolutionRef}#L${line}`, source: data.evolutionRef,
    data: { ...direction, modules, plans, module_roles: Object.fromEntries(Object.entries(direction.module_roles || {}).filter(([id]) => modules.includes(id))),
      declaredModules: declared, mappingValid: binding.valid, mappingReason: binding.reason, mappingIssue: binding.reason,
      pendingPlans: plans.filter(p => p.module_mapping === 'needs_review'),
      incomplete: !binding.valid || direction.module_mapping === 'needs_review' || declared.some(id => !modules.includes(id)) } };
}

export function auditMatches(snapshot, audit) {
  return !!snapshot && !!audit && audit.commit === snapshot.commit && Object.entries(audit.inputs?.files || {}).length > 0 &&
    Object.entries(audit.inputs.files).every(([path, hash]) => snapshot.files?.[path]?.sha256 === hash);
}

export function impactOf(data, node, expanded = false) {
  const modules = new Set(); const paths = []; const protocols = new Set();
  const add = (id, relation, evidence) => { if (data.modules.some(m => m.id === id)) { modules.add(id); paths.push({ module: id, relation, evidence }); } };
  if (node.type === 'module') add(node.localId, '起点模块', data.mapRef);
  if (node.type === 'design') {
    for (const m of data.modules) if (m.designs?.includes(node.ref)) add(m.id, 'Design 归属', data.mapRef);
    for (const p of data.protocols) {
      if (p.designs?.includes(node.ref)) {
        protocols.add(p.id);
        for (const id of p.modules) add(id, 'Design 归属协议的参与端点', data.mapRef);
      }
      if (p.related_designs?.includes(node.ref)) {
        protocols.add(p.id);
        paths.push({ protocol: p.id, relation: '协议依据（非归属）', evidence: node.ref });
      }
    }
  }
  if (node.type === 'file') for (const match of node.data.module_matches || []) add(match.module_id, '代码路径匹配', data.indexRef);
  if (node.type === 'protocol') {
    if (data.protocols.some(p => p.id === node.localId)) protocols.add(node.localId);
    for (const id of node.data.modules) add(id, '协议参与', data.mapRef);
  }
  const mappingValid = evolutionBinding(data).valid;
  if (node.type === 'plan' && mappingValid && node.data.module_mapping !== 'needs_review') for (const id of node.data.modules) add(id, '拟议影响', data.evolutionRef);
  if (node.type === 'direction' && mappingValid) for (const id of node.data.modules) add(id, '方向声明的已核实模块范围', data.evolutionRef);
  const endpointCovers = (endpoint, id) => ancestors(data.modules, id).includes(endpoint);
  const collect = () => {
    let changed = false;
    for (const p of data.protocols) if (p.modules.some(endpoint => [...modules].some(id => endpointCovers(endpoint, id)))) {
      protocols.add(p.id);
      if (expanded) for (const id of p.modules) if (!modules.has(id) && data.modules.some(m => m.id === id)) { add(id, '协议关联扩展（非调用依赖）', data.mapRef); changed = true; }
    }
    return changed;
  };
  if (expanded) { while (collect()) { /* finite authorized module set */ } } else collect();
  const plans = mappingValid ? data.plans.filter(p => p.module_mapping !== 'needs_review' && p.modules.some(endpoint => [...modules].some(id => endpointCovers(endpoint, id)))) : [];
  return { modules: [...modules], protocols: [...protocols], plans: plans.map(p => p.id), paths,
    unknown: modules.size === 0 && protocols.size === 0, highlighted: new Set([...modules].map(id => key('module', id)).concat([...protocols].map(id => key('protocol', id)), plans.map(p => key('plan', p.id)))) };
}

export { graphForScope as graphForView };

/** Direct children and explicit protocol participation, without inferred calls. */
// Project exact semantic module identities onto the closest visible boundary.
// This adds emphasis only: identities, ownership and the graph remain unchanged.
export function visibleModuleAssociations(data, graph, moduleIds = []) {
  const visible = new Set([...(graph.nodes || []), graph.boundary, ...(graph.context || [])]
    .filter(node => node?.type === 'module').map(node => node.localId));
  const known = new Set(data.modules.map(module => module.id));
  return [...new Set(moduleIds)].filter(id => known.has(id)).flatMap(sourceId => {
    const visibleId = ancestors(data.modules, sourceId).reverse().find(id => visible.has(id));
    return visibleId ? [{ sourceId, visibleId }] : [];
  });
}

export function graphForScope(data, { scopeRoot = null, parentContext = false } = {}) {
  if (!Array.isArray(data?.modules) || !Array.isArray(data?.protocols)) throw new Error('架构来源尚未可读');
  const root = scopeRoot == null ? null : data.modules.find(m => m.id === scopeRoot);
  if (scopeRoot != null && !root) throw new Error('该层级不存在或已不可读');
  const children = data.modules.filter(m => root ? m.parent === root.id : !m.parent);
  const local = new Set(children.map(m => m.id));
  if (root) local.add(root.id);
  const authorized = new Set(data.modules.map(m => m.id));
  const context = new Set();
  const protocolNode = protocol => {
    const node = semanticNode(data, 'protocol', protocol.id);
    return { ...node, data: { ...node.data, modules: [...new Set(protocol.modules || [])].filter(id => authorized.has(id)) } };
  };
  const relation = protocol => {
    const node = protocolNode(protocol), actualMembers = node.data.modules;
    // At system scale a component is represented by its containing runtime boundary.
    // Preserve its real identity; never reuse this roll-up inside a component scope.
    const members = root ? actualMembers : [...new Set(actualMembers.map(id => ancestors(data.modules, id)[0]).filter(id => local.has(id)))];
    if (!members.some(id => local.has(id))) return null;
    const outside = members.filter(id => !local.has(id));
    outside.forEach(id => context.add(id));
    return { ...node,
      participants: members.map(id => key('module', id)),
      actualParticipants: actualMembers.map(id => key('module', id)),
      boundary: !!root && members.includes(root.id),
      context: outside.map(id => key('module', id)),
      relation: 'participation', direction: 'unspecified' };
  };
  const protocols = data.protocols.map(relation).filter(Boolean);
  // Parent context is a separate reading aid, never a relation attached to children.
  const parentProtocols = parentContext && root?.parent
    ? data.protocols.filter(p => p.modules?.includes(root.parent))
      .map(protocolNode) : [];
  return { runtime: true, scopeRoot, boundary: root ? semanticNode(data, 'module', root.id) : null,
    nodes: children.map(m => semanticNode(data, 'module', m.id)), edges: [], protocols,
    context: [...context].map(id => ({ ...semanticNode(data, 'module', id),
      path: ancestors(data.modules, id).map(part => data.modules.find(m => m.id === part).title || part) })),
    parentProtocols, childrenStatus: children.length ? 'registered' : 'not-registered',
    relationsStatus: protocols.length ? 'registered' : 'not-registered' };
}

export class RevisionGuard {
  constructor() { this.generation = 0; this.revision = -1; }
  start() { return ++this.generation; }
  valid(token) { return token === this.generation; }
  receive(revision) { if (!Number.isFinite(revision) || revision <= this.revision) return false; this.revision = revision; return true; }
}
