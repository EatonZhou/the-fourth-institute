const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const fs = require('node:fs');
const path = require('node:path');
const { createHash } = require('node:crypto');

const ST = path.resolve(__dirname, '../../../management_portal/static');

function moduleClosure(entry) {
  const visited = new Set();
  const paths = [];
  function visit(url) {
    if (visited.has(url)) return;
    visited.add(url);
    const script = fs.readFileSync(fixtureStaticPath(url.slice(8)), 'utf8');
    for (const [, dependency] of script.matchAll(/^(?:import|export)\s+\{[^}]+\}\s+from "(\/static\/[^"]+)";/gm)) {
      visit(dependency);
    }
    paths.push(url);
  }
  visit(entry);
  return paths;
}

// Simulate the document versioner's output from the fixture's exact bytes.
function lazyModuleMarkup(entries) {
  const graphs = Object.fromEntries(entries.map(entry => [entry, moduleClosure(entry)]));
  const versions = {};
  const imports = {};
  for (const url of new Set(Object.values(graphs).flat())) {
    const bytes = fs.readFileSync(fixtureStaticPath(url.slice(8)));
    const version = 'sha256-' + createHash('sha256').update(bytes).digest('hex');
    versions[url] = version;
    imports[url] = url + '?portal_v=' + version;
  }
  const script = (id, value) => '<script type="application/json" id="' + id + '">'
    + JSON.stringify(value) + '</script>';
  return '<script type="importmap">' + JSON.stringify({ imports }) + '</script>'
    + script('portalStaticAssetVersions', versions) + script('portalLazyModuleGraphs', graphs);
}

module.exports = { moduleClosure, lazyModuleMarkup };
