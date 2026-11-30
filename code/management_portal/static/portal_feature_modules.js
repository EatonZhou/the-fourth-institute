const loads = new Map();

async function importFeature(source) {
  const map = document.getElementById("portalLazyModuleGraphs");
  const graph = map && JSON.parse(map.textContent)[source];
  await window.PortalTranslationLoader?.ensureSources(graph || [source]);
  // A failed native import stays failed for the life of this page. Check its
  // versioned URLs first so a failed download can be retried on the next open.
  if (graph) {
    await Promise.all(graph.map(async path => {
      const url = window.PortalUIPrimitives.staticAssetUrl(path);
      const response = await fetch(url, {credentials: "same-origin"});
      if (!response.ok) throw new Error("Cannot load " + path + " (HTTP " + response.status + ")");
      await response.arrayBuffer();
    }));
  }
  return import(source);
}

export function loadVersionedModule(source) {
  if (!loads.has(source)) loads.set(source, importFeature(source).catch(error => {
    loads.delete(source);
    throw error;
  }));
  return loads.get(source);
}

export async function loadFeatureModule(key, {optional = false} = {}) {
  const modules = window.__PORTAL_FRONTEND__?.modules;
  const source = modules && Object.hasOwn(modules, key) ? modules[key] : undefined;
  if (source) return loadVersionedModule(source);
  if (optional) return undefined;
  throw new Error("Portal feature unavailable: " + key);
}
