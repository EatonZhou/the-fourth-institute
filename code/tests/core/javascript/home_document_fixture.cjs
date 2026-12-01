'use strict';

const {execFileSync} = require('node:child_process');
const path = require('node:path');

// Render the native Home with the installed panels and the versioned module graph.
module.exports = function homeDocument({withoutPulse = false} = {}) {
  const source = `
import sys
from management_portal.features import registry
from management_portal.web import frontend_assets, frontend_manifest, script_groups
from management_portal.web.http_portal_pages import home_page
from management_portal.web.http_static_files import _version_static_asset_urls
from management_portal.web.page_bootstrap import inject_page_bootstrap

if sys.argv[1] == "without-pulse":
    registry.FEATURES = tuple(feature for feature in registry.FEATURES if feature.key != "pulse")
page = home_page(frontend_assets.ROOT / "web")
document = script_groups.expand_document(page.decode()).encode()
sys.stdout.buffer.write(inject_page_bootstrap(frontend_manifest.inject(_version_static_asset_urls(document))))
`;
  return execFileSync(process.env.TFI_TEST_PYTHON || 'python3', ['-c', source, withoutPulse ? 'without-pulse' : 'all'], {
    cwd:path.resolve(__dirname, '../../..'), encoding:'utf8',
  });
};
