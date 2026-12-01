import "./portal_ui_primitives.js";

const loads = new Map();

export function loadVersionedModule(source) {
  const assets = window.PortalUIPrimitives;
  const key = assets.moduleUrl(source);
  if (!loads.has(key)) loads.set(key, assets.loadModuleGraph(source).catch(error => {
    loads.delete(key);
    throw error;
  }));
  return loads.get(key);
}

export async function loadFeatureModule(key, {optional = false} = {}) {
  const modules = window.__PORTAL_FRONTEND__?.modules;
  const source = modules && Object.hasOwn(modules, key) ? modules[key] : undefined;
  if (source) return loadVersionedModule(source);
  if (optional) return undefined;
  throw new Error("Portal feature unavailable: " + key);
}
