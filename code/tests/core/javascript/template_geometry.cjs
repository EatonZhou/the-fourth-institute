const fs = require("node:fs");
const { chromium } = require("../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");
const { openNativeModulePage, loadNativeGraph } = require("./tau_native_module_page.cjs");

async function main() {
  const body = JSON.parse(fs.readFileSync(0, "utf8"));
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    await openNativeModulePage(page, '<!doctype html><title>Template geometry</title>');
    await page.evaluate(() => {
      window.PortalI18n = { t: String };
      window.PortalCompatibility = { identifier: String };
    });
    await loadNativeGraph(page);
    const layout = await page.evaluate(async template => {
      const { LineageTemplateGraph } = await import("/static/lineage_template_graph.js");
      return LineageTemplateGraph.placement(template).layout;
    }, body);
    console.log(JSON.stringify(layout));
  } finally {
    await browser.close();
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
