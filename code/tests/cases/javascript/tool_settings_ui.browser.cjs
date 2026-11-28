"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const root = path.resolve(__dirname, "../../..");
const {chromium} = require(process.env.PORTAL_UI_PLAYWRIGHT || path.join(root, "management_portal/test_framework/tau_runtime/node_modules/playwright"));

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.setContent('<main id="host"></main>');
    await page.evaluate(() => {
      window.PortalI18n = {t: String, text: (parts, ...values) => parts.reduce((out, part, i) => out + part + (values[i] ?? ""), "")};
      window.PortalUI = {confirm: async () => false};
      window.calls = [];
      window.readOnly = false;
      window.conflict = true;
      window.failDiscovery = true;
      window.PortalAPI = {
        get: async () => ({
          resident: {
            runtime_settings_access: "available", runtime_settings_resident_id: "resident_000000000002",
            can_edit: !window.readOnly, settings_revision: "r1",
            always_provided_tools: [{ref: "tool_000000000001", name: "hatg_instruction"}],
            capability_config: {tools: [
              {ref: "tool_000000000002", enabled: true, required: true, capabilities: ["old"]},
              {ref: "tool_000000000005", enabled: true, required: false}
            ], skills: [{ref: "skill_000000000001", enabled: true, required: false}]},
          },
          missing_tool_refs: ["tool_000000000005"],
        }),
        post: async (url, body) => {
          window.calls.push({url, body});
          if (window.failDiscovery) { window.failDiscovery = false; throw new Error("MCP unavailable"); }
          return {ref: body.ref, title: "Example MCP", transport_type: "stdio", tools: [{name: "new"}]};
        },
        request: async (url, {body}) => {
          window.calls.push({url, body});
          if (window.conflict) { window.conflict = false; throw Object.assign(new Error("Conflict"), {status: 409}); }
          return {settings: {capability_config: body.capability_config}, settings_revision: "r2"};
        },
      };
      window.PortalInstructionClient = {
        execute: async (name, args) => {
          window.calls.push({name, args});
          const mcp = {resource_id: "tool_000000000002", title: "Example MCP", mount_type: "mcp"};
          if (name === "ResolveResource") return {resource: mcp};
          if (args.cursor) return {items: [{resource_id: "tool_000000000003", title: "More tools"}]};
          return args.q ? {items: []} : {items: [mcp], next_cursor: "second"};
        },
      };
    });
    await page.addScriptTag({path: path.join(root, "management_portal/static/portal_tool_settings.js")});
    await page.evaluate(() => { window.panel = PortalToolSettings.mount(document.querySelector("#host"), {residentId: "resident_000000000001"}); });
    await page.getByText("hatg_instruction", {exact: true}).waitFor();
    await page.getByText("工具已不存在", {exact: true}).waitFor();
    await page.getByRole("button", {name: "加载更多"}).click();
    await page.getByText("More tools", {exact: true}).waitFor();
    const mcp = page.locator('[data-tool-ref="tool_000000000002"]');
    const gone = page.locator('[data-tool-ref="tool_000000000005"]');
    await mcp.getByRole("button", {name: "发现工具"}).click();
    await mcp.getByText("MCP unavailable").waitFor();
    await mcp.getByRole("button", {name: "重试发现"}).click();
    await mcp.getByRole("checkbox", {name: "new"}).waitFor();
    assert.equal(await mcp.getByRole("checkbox", {name: "new"}).isChecked(), false);
    await mcp.getByRole("checkbox", {name: "old"}).click();
    await gone.getByRole("button", {name: "移除"}).click();
    await page.getByRole("button", {name: "保存工具设置"}).click();
    await page.getByText(/草稿已保留/).waitFor();
    await page.getByRole("button", {name: "重新加载"}).click();
    assert.equal(await page.evaluate(() => panel.hasUnsavedChanges()), true);
    await page.getByRole("button", {name: "保存工具设置"}).click();
    await page.getByText(/配置已保存/).waitFor();
    const calls = await page.evaluate(() => window.calls);
    const writes = calls.filter(call => call.url === "/api/tool-settings");
    assert.equal(writes.length, 2);
    assert.deepEqual(writes[1].body, {
      resident_id: "resident_000000000002", expected_revision: "r1",
      capability_config: {
        tools: [{ref: "tool_000000000002", enabled: true, required: true, capabilities: []}],
        skills: [{ref: "skill_000000000001", enabled: true, required: false}],
      },
    });
    assert.deepEqual(calls.find(call => call.url?.endsWith("/discover")).body, {
      resident_id: "resident_000000000002", ref: "tool_000000000002",
    });
    await page.evaluate(() => {
      panel.destroy();
      window.readOnly = true;
      window.panel = PortalToolSettings.mount(document.querySelector("#host"), {residentId: "resident_000000000001"});
    });
    await page.getByText("hatg_instruction", {exact: true}).waitFor();
    assert.equal(await page.getByRole("button", {name: "保存工具设置"}).isDisabled(), true);
    await mcp.getByRole("button", {name: "发现工具"}).waitFor();
    assert.equal(await mcp.getByRole("button", {name: "发现工具"}).isDisabled(), true);
    assert.deepEqual(errors, []);
    console.log("PASS: Tool Settings pagination, explicit discovery/retry, missing refs, CAS draft, router and read-only");
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
