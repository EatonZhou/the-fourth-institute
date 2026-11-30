// Inventory authored Portal browser sources for the localization tools.
const fs = require("node:fs");
const path = require("node:path");

function discover(directory, files, generated) {
  if (!fs.existsSync(directory)) return;
  for (const entry of fs.readdirSync(directory, { withFileTypes: true })) {
    if (["vendor", "node_modules", "projection_libraries", "workbench_projections"].includes(entry.name)) continue;
    const file = path.join(directory, entry.name);
    if (file === generated || entry.name === "portal_translation_manifest.js") continue;
    if (entry.isDirectory()) discover(file, files, generated);
    else if (/\.(m?js|html)$/.test(entry.name) &&
             !/^portal_(?:translations|i18n)\./.test(entry.name) &&
             entry.name !== "paper_fullscreen_reader.js") files.push(file);
  }
}

module.exports = function browserSources(root) {
  const portal = path.join(root, "management_portal");
  const features = path.join(portal, "features");
  const files = [];
  const generated = path.join(portal, "static", "translations");
  for (const directory of [path.join(portal, "static"), path.join(portal, "web", "templates"),
                           path.join(root, "knowledge_board_lan")]) discover(directory, files, generated);
  for (const feature of fs.readdirSync(features, { withFileTypes: true })) {
    if (!feature.isDirectory()) continue;
    for (const directory of ["static", "templates", "page"]) {
      discover(path.join(features, feature.name, directory), files, generated);
    }
  }
  return files.sort();
};
