const {moduleFiles} = require('../../support/native_fixture_modules.cjs');
const fs = require('node:fs');
const path = require('node:path');

const STATIC = path.resolve(__dirname, '../../../management_portal/static');
const ROOT_SCRIPT = 'portal_workbench.mjs';

function portalWorkbenchScripts() {
  return [ROOT_SCRIPT];
}

// The workbench's scripts, by file name.
function portalWorkbenchSources(staticRoot = STATIC) {
  return Object.fromEntries(moduleFiles(staticRoot, ROOT_SCRIPT).map(file => [
    file, fs.readFileSync(path.join(staticRoot, file), 'utf8'),
  ]));
}

module.exports = { STATIC, ROOT_SCRIPT, portalWorkbenchScripts, portalWorkbenchSources };
