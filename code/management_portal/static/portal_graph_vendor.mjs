// The SDK pins these UMD artifacts. Capture their CommonJS exports locally so
// Monaco's AMD loader and other pages' graph instances remain independent.
const sources = {
  d3: "/static/vendor/d3/d3.v7.9.0.min.js",
  graphGeometry: "/static/projection_libraries/portal-graph/1.0.0/geometry.js",
};
const loaded = new Map();
export let d3;
export let graphGeometry;

function loadBundle(path, assetUrl) {
  if (!loaded.has(path)) {
    const pending = (async () => {
      const url = assetUrl(path);
      const response = await fetch(url, { credentials: "same-origin" });
      if (!response.ok) throw new Error(`无法加载 ${path}（HTTP ${response.status}）`);
      const source = await response.text();
      const node = document.createElement("script");
      // The bundled code is fetched from a fixed, version-aware local URL.
      node.textContent = `(() => { const module = {exports: {}}; const exports = module.exports; const define = undefined;\n${source}\ndocument.currentScript.portalExports = module.exports; })();`;
      document.head.append(node);
      node.remove();
      if (!node.portalExports) throw new Error(`无法初始化 ${path}`);
      return node.portalExports;
    })().catch(error => { loaded.delete(path); throw error; });
    loaded.set(path, pending);
  }
  return loaded.get(path);
}

export async function loadGraphVendor(assetUrl) {
  [d3, graphGeometry] = await Promise.all([
    loadBundle(sources.d3, assetUrl),
    loadBundle(sources.graphGeometry, assetUrl),
  ]);
}
