"use strict";

const assert = require("node:assert/strict");
const path = require("node:path");
const root = path.resolve(__dirname, "../../..");
const {chromium} = require(process.env.PORTAL_UI_PLAYWRIGHT || path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));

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
      window.PortalToolClient = {list: async () => ({tools: [
        {resource_id: "tool_000000000003", capabilities: [{name: "GetPulse"}, {name: "PublishPulseItem"}]},
      ]})};
      window.PortalUIPrimitives = {randomUUID: () => "fixture-key"};
      const settingsFixture = {
        get: async () => ({
          resident: {
            runtime_settings_access: "available", runtime_settings_resident_id: "resident_000000000002",
            can_edit: !window.readOnly, settings_revision: "r1",
            always_provided_tools: [{ref: "tool_000000000001", name: "hatg_instruction"}],
            capability_config: {tools: [
              {ref: "tool_000000000002", enabled: true, required: true},
              {ref: "tool_000000000005", enabled: true, required: false},
              ...(window.readOnly ? [{ref: "tool_000000000003", enabled: true, required: false}] : [])
            ], skills: [{ref: "skill_000000000001", enabled: true, required: false}]},
          },
          missing_tool_refs: ["tool_000000000005"],
        }),
        request: async body => {
          if (window.conflict) { window.conflict = false; throw Object.assign(new Error("Conflict"), {status: 409}); }
          return {settings: {capability_config: body.capability_config}, settings_revision: "r2"};
        },
      };
      window.PortalInstructionClient = {
        execute: async (name, args) => {
          window.calls.push({name, args});
          if (name === "GetResidentToolSettings") return settingsFixture.get();
          if (name === "UpdateResidentSettings") return settingsFixture.request(args.changes);
          if (name === "ReadResource") return {text: "{}"};
          if (args.resource_type === "skill") return {items: [{resource_id: "skill_000000000001", title: "20260226__skill__Introduction写作__skill_1c6e8f2a9b3d.md"}]};
          const mcp = {resource_id: "tool_000000000002", title: "Example MCP", mount_type: "mcp"};
          if (name === "ResolveResource") return {resource: args.address === "tool_000000000003"
            ? {resource_id: args.address, title: "Pulse", mount_type: "builtin"} : mcp};
          if (args.cursor) return {items: [{resource_id: "tool_000000000003", title: "Pulse", mount_type: "builtin"}]};
          return args.q ? {items: []} : {items: [mcp], next_cursor: "second"};
        },
      };
    });
    await page.addScriptTag({path: path.join(root, "management_portal/static/portal_tool_settings.js")});
    await page.evaluate(() => { window.panel = PortalToolSettings.mount(document.querySelector("#host"), {residentId: "resident_000000000001"}); });
    await page.getByText("hatg_instruction", {exact: true}).waitFor();
    await page.getByText("工具已不存在", {exact: true}).waitFor();
    await page.getByRole("button", {name: "加载更多"}).click();
    await page.getByText("Pulse", {exact: true}).waitFor();
    const mcp = page.locator('[data-tool-ref="tool_000000000002"]');
    const gone = page.locator('[data-tool-ref="tool_000000000005"]');
    assert.equal(await mcp.getByRole("checkbox").count(), 2); // Enabled and required only.
    const pulse = page.locator('[data-tool-ref="tool_000000000003"]');
    await pulse.getByRole("button", {name: "选择", exact: true}).click();
    assert.equal(await pulse.getByRole("checkbox", {name: "GetPulse"}).isChecked(), true);
    assert.equal(await pulse.getByRole("checkbox", {name: "PublishPulseItem"}).isChecked(), true);
    await pulse.getByRole("checkbox", {name: "PublishPulseItem"}).uncheck();
    await gone.getByRole("button", {name: "移除"}).click();
    await page.getByRole("button", {name: "保存工具设置"}).click();
    await page.getByText(/草稿已保留/).waitFor();
    await page.getByRole("button", {name: "重新加载"}).click();
    assert.equal(await page.evaluate(() => panel.hasUnsavedChanges()), true);
    await page.getByRole("button", {name: "保存工具设置"}).click();
    await page.getByText(/配置已保存/).waitFor();
    const calls = await page.evaluate(() => window.calls);
    const writes = calls.filter(call => call.name === "UpdateResidentSettings");
    assert.equal(writes.length, 2);
    assert.deepEqual(writes[1].args, {
      resident_id: "resident_000000000002", expected_revision: "r1",
      changes: {capability_config: {
        tools: [
          {ref: "tool_000000000002", enabled: true, required: true},
          {ref: "tool_000000000003", enabled: true, required: false, capabilities: ["GetPulse"]},
        ],
        skills: [{ref: "skill_000000000001", enabled: true, required: false}],
      }},
    });
    await page.evaluate(() => {
      panel.destroy();
      window.readOnly = true;
      window.panel = PortalToolSettings.mount(document.querySelector("#host"), {residentId: "resident_000000000001"});
    });
    await page.getByText("hatg_instruction", {exact: true}).waitFor();
    assert.equal(await page.getByRole("button", {name: "保存工具设置"}).isDisabled(), true);
    await mcp.getByRole("checkbox", {name: "启用"}).waitFor();
    assert.equal(await mcp.getByRole("checkbox", {name: "启用"}).isDisabled(), true);
    await pulse.getByRole("checkbox", {name: "GetPulse"}).waitFor();
    assert.equal(await pulse.getByRole("checkbox", {name: "GetPulse"}).isChecked(), false);
    await page.addStyleTag({path: path.join(root, "management_portal/static/portal_design_system.css")});
    await page.addStyleTag({path: path.join(root, "management_portal/static/portal_resident_menu.css")});
    await page.setViewportSize({width: 320, height: 700});
    await page.evaluate(() => {
      panel.destroy();
      window.panel = PortalToolSettings.mount(document.querySelector("#host"), {residentId: "member", projectId: "project", inline: true});
    });
    const skill = page.getByRole("checkbox", {name: /Introduction写作/});
    await skill.waitFor();
    assert.ok(await skill.isChecked());
    assert.ok(await skill.isDisabled());
    assert.ok(await skill.evaluate(input => {
      const row = input.closest("li");
      return row.scrollWidth <= row.clientWidth && row.getBoundingClientRect().height >= 40;
    }));
    assert.deepEqual(errors, []);
    console.log("PASS: Tool Settings pagination, built-in capability defaults and subset, MCP selection, missing refs, CAS draft, router and read-only");
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
