// Resolve the public static URL space in test fixtures whose HTTP server
// serves the relocated Web assets directly from disk.
const fs = require("node:fs");
const path = require("node:path");

const portal = path.resolve(__dirname, "../../management_portal");
const core = path.join(portal, "static");
const features = path.join(portal, "features");
const roots = [core, ...fs.readdirSync(features, { withFileTypes: true })
  .filter(entry => entry.isDirectory())
  .map(entry => path.join(features, entry.name, "static"))];

function isStaticPath(file) {
  return roots.some(root => file.startsWith(root + path.sep));
}

function staticPath(...parts) {
  const first = parts[0];
  const name = typeof first === "string" ? first.replace(/^\.?\/static\//, "").replace(/^\.?\//, "") : first;
  const base = path.resolve(core, name || ".", ...parts.slice(1));
  const relative = path.relative(core, base);
  if (!relative || !base.startsWith(core + path.sep)) return base;
  const candidates = roots.map(root => path.join(root, relative))
    .filter(file => fs.statSync(file, { throwIfNoEntry: false })?.isFile());
  if (candidates.length > 1) throw new Error(`Ambiguous Portal static fixture: ${relative}`);
  return candidates[0] || base;
}

// Absolute POSIX inputs for simulated Portal file resources. No disk access.
const fixturePath = (...parts) => path.posix.join("/fixture", ...parts);

module.exports = { fixturePath, isStaticPath, staticPath };
