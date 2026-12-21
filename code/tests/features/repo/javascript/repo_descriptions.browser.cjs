"use strict";
const assert = require("node:assert/strict");
const path = require("node:path");
const { chromium } = require("../../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright");

(async () => {
  const browser = await chromium.launch({ headless: true });
  try {
    const page = await browser.newPage();
    for (const file of ["repo_tool.js", "repo_workspace_catalog.js"]) {
      await page.addScriptTag({ path: path.resolve(__dirname, "../../../../management_portal/features/repo/static", file) });
    }
    const result = await page.evaluate(async () => {
      const pending = [];
      window.PortalAPI = { abortRequest: controller => controller?.abort() };
      window.PortalI18n = { text: strings => strings[0], t: s => s };
      window.PortalUIPrimitives = { randomUUID: () => String(pending.length) };
      window.PortalToolClient = {
        async execute(_tool, name, args) {
          if (name === "GenerateRepoDescriptions") {
            return new Promise((resolve, reject) => pending.push({ resolve, reject }));
          }
          if (name === "GetRepoDescriptions") {
            return { data: { repos: args.repo_ids.map(id => ({ id, description: id === "git" ? "已生成" : "" })) } };
          }
          throw new Error(name);
        },
      };
      const state = {
        requestSequence: 0, mode: "board", descriptionAttempted: new Set(),
        descriptionPending: new Set(), descriptionFailed: new Set(),
        automationStatuses: new Map(), automationNames: new Map(),
      };
      const catalog = window.PortalRepoWorkspaceCatalog;
      const deps = Object.fromEntries(catalog.dependencies.map(name => [name, () => {}]));
      const { loadRepos } = catalog.createCatalog({
        ...deps, state, elements: { query: {}, count: {} }, queryState: () => ({}),
        runInstruction: async () => ({ resources: [{ resource_id: "git" }, { resource_id: "tree" }] }),
        readRepo: async () => ({ repos: [] }),
        writeRepo: (...args) => window.PortalRepoTool.mutation(...args)(),
      });
      await loadRepos();
      await loadRepos();
      pending[0].reject(new DOMException("Superseded", "AbortError"));
      await new Promise(resolve => setTimeout(resolve, 0));
      const stillPending = [...state.descriptionPending];
      pending[1].resolve({ receipt: { generated_ids: [], skipped_ids: ["git", "tree"], failed_ids: [] } });
      await new Promise(resolve => setTimeout(resolve, 0));
      const summary = state.records[0].summary;
      const unavailable = [...state.descriptionFailed];
      await loadRepos();
      return { stillPending, summary, unavailable, writes: pending.length };
    });
    assert.deepEqual(result, { stillPending: ["git", "tree"], summary: "已生成", unavailable: ["tree"], writes: 2 });
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
