const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
// Use the native menu entry to identify the parts required by classic fixtures.
const fs = require('node:fs');

function menuParts(name, found = new Set()) {
  if (found.has(name)) return found;
  const source = fs.readFileSync(fixtureStaticPath(name + '.mjs'), 'utf8');
  for (const [, child] of source.matchAll(/^import .* from ["']\.\/(portal_resident_menu_[a-z_]+)\.mjs["'];/gm)) {
    menuParts(child, found);
  }
  found.add(name);
  return found;
}
const RESIDENT_MENU_SCRIPTS = Object.freeze([...menuParts('portal_resident_menu')]);

// The Menu's sources joined in load order, for cases that read a function
// from whichever script declares it.
function residentMenuSource() {
  return RESIDENT_MENU_SCRIPTS.map(name => fs.readFileSync(fixtureStaticPath(`${name}.js`), 'utf8')).join('\n');
}

module.exports = { RESIDENT_MENU_SCRIPTS, residentMenuSource };
