"use strict";
const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");


const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const root = path.resolve(__dirname, "../../..");
const originalRoot = process.env.PORTAL_UI_SOURCE_ROOT || root;
const {chromium} = require(process.env.PORTAL_UI_PLAYWRIGHT || path.resolve(__dirname, "../../../management_portal/features/test_framework/tau_runtime/node_modules/playwright"));

(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({viewport: {width: 1440, height: 900}});
    page.setDefaultTimeout(7000);
    const errors = [];
    page.on("pageerror", error => { errors.push(error.message); console.error(error.message); });
    await page.route("http://portal.fixture/**", route => route.fulfill({contentType: "text/html", body:
      fs.readFileSync(path.join(root, "management_portal/web/templates/resource_catalog.html"), "utf8").replace(/<(script|style)\b[^>]*>[\s\S]*?<\/\1>/g, "").replace(/<link\b[^>]*>/g, ""),
    }));
    await page.goto("http://portal.fixture/resource/tool?item=tool_000000000001");
    await page.evaluate(() => {
      const text = (parts, ...values) => parts.reduce((out, part, i) => out + part + (values[i] ?? ""), "");
      const esc = value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;")
        .replaceAll(">", "&gt;").replaceAll('"', "&quot;");
      window.PortalI18n = {t: String, html: text, text};
      window.PortalUIPrimitives = {elementOf: ref => typeof ref === "string" ? document.querySelector(ref) : ref, escapeHtml: esc, objectOf: value => value || {}, asyncStateHtml: value => esc(value.message), randomUUID: () => crypto.randomUUID?.() || String(Math.random())};
      window.PortalResourceRoutes = {routes: []};
      window.PortalCompatibility = {identifier: name => `portal.fixture.${name}`};
      window.PortalSite = {setTitle() {}};
      window.PortalFormControls = {bindFilterDropdown: () => ({open() {}, close() {}})};
      window.PortalComponentRecovery = {create: options => ({
        run: options.onReady, guard: run => run(), isUnavailable: () => false,
      })};
      window.calls = [];
      window.approve = false;


      const builtIn = "tool_000000000001", editable = "tool_000000000002", created = "tool_000000000003";
      const records = new Map([
        [builtIn, {resource_id: builtIn, resource_type: "tool", title: "Built-in", name: "hatg_instruction", description: "<img src=x onerror=alert(1)>", usage: "Use ISA", version: 1, tool_key: "builtin:hatg_instruction",
          capabilities: ["hatg_instruction"], mount: {type: "builtin", name: "hatg_instruction"}}],
        [editable, {resource_id: editable, resource_type: "tool", title: "MCP sample", name: "mcp_sample", description: "Example", usage: "Use sparingly", version: 3,
          mount: {type: "mcp", connection: {transport: {type: "streamable_http", url: "https://fixture.invalid/mcp",
            headers: {Authorization: {ref: "workspace_000000000001/file/old"}}}}}}],
      ]);
      window.externalUpdate = () => { records.get(editable).version++; };
      window.PortalInstructionClient = {async execute(name, args) {
        window.calls.push({name, args});
        if (name === "GetResourceReference") return {address: args.address, capabilities: {download: true}};
        if (name === "GetResourceType") return {installed: true, enabled: true, registerable: true, updatable: true, unregisterable: true};
        if (name === "SearchResources") {
          const rows = [...records.values()].filter(record => record.title.toLowerCase().includes(args.q.toLowerCase()));
          const offset = args.cursor ? 1 : 0;
          return {items: rows.slice(offset, offset + 1).map(({resource_id, title, description, mount}) => ({
            resource_id, resource_type: "tool", title, summary: description, mount_type: mount?.type,
          })), next_cursor: rows.length > offset + 1 ? "next" : "", total: rows.length};
        }
        if (name === "ReadResource") {
          if (!records.has(args.address)) throw new Error("unexpected content read " + args.address);
          return {text: JSON.stringify(records.get(args.address))};
        }
        if (name === "RegisterResource") {
          records.set(created, {...args.fields, resource_id: created, resource_type: "tool", version: 1});
          return {resource_id: created};
        }
        if (name === "UpdateResource") {
          const {expected_version, ...changes} = args.changes;
          const record = records.get(args.resource_id);
          if (expected_version !== String(record.version)) throw Object.assign(new Error("Version conflict"), {status: 409});
          Object.assign(record, changes, {version: record.version + 1});
          return {resource_id: args.resource_id};
        }
        if (name === "UnregisterResource") { records.delete(args.resource_id); return {resource_id: args.resource_id}; }
        throw new Error(name);
      }};
    });
    for (const css of ["portal_design_system.css", "portal_themes.css", "resource_catalog.css"]) {
      await page.addStyleTag({path: fixtureStaticPath(css)});
    }
    for (const script of ["portal_overlay.js", "portal_ui.js"]) {
      await page.addScriptTag({path: fixtureStaticPath(script)});
    }
    await page.evaluate(() => {
      window.PortalUI.confirm = async () => window.approve;
      window.PortalUI.copyText = value => { window.copied = value; };
    });
    await page.addScriptTag({path: path.join(originalRoot, "management_portal/static/portal_resource_detail.js")});
    for (const script of ["resource_catalog_tools.js", "resource_catalog.js"]) {
      await page.addScriptTag({path: fixtureStaticPath(script)});
    }
    const detail = page.locator("#resourceDetail");
    await detail.getByText("Portal 维护，只读").waitFor();
    assert.equal(await detail.locator("img").count(), 0);
    const panel = detail.locator("#resourceDetailPanel");
    assert.ok((await panel.boundingBox()).width < 800 && (await panel.boundingBox()).height < 720);
    await detail.getByText("tool_000000000001", {exact: true}).waitFor();
    await detail.getByRole("button", {name: "复制 Tool ID"}).click();
    assert.equal(await page.evaluate(() => window.copied), "tool_000000000001");
    await detail.getByRole("listitem").filter({hasText: "hatg_instruction"}).waitFor();
    await detail.getByText("Use ISA", {exact: true}).waitFor();
    assert.equal(await detail.getByRole("button", {name: "编辑"}).count(), 0);
    assert.equal(await detail.getByRole("button", {name: "删除"}).count(), 0);
    assert.equal(await page.locator("#resourceFilterToggle").isVisible(), false);
    await page.locator("#resourceDetailClose").click();
    await page.locator("#toolLoadMore").click();
    await page.getByRole("button", {name: "查看 MCP sample"}).click();
    await page.setViewportSize({width: 390, height: 720});
    await detail.getByText("凭据引用名称：Authorization").waitFor();
    await detail.getByText("mcp_sample", {exact: true}).waitFor();
    assert.equal(await detail.getByRole("heading", {name: "能力", exact: true}).count(), 0);
    assert.equal(await detail.getByText(/workspace_.*file\/old/).count(), 0);
    const mobile = await panel.boundingBox();
    assert.ok(mobile.x >= 0 && mobile.x + mobile.width <= 390);
    await detail.getByRole("button", {name: "编辑"}).click();
    const form = page.locator("#toolEditorForm");
    await form.getByText("tool_000000000002", {exact: true}).waitFor();
    async function editDraft() {
      await form.getByLabel("名称", {exact: true}).fill("MCP edited");
      await form.getByLabel("启动超时（秒，可选）").fill("180");
      await form.getByLabel("凭据资源地址").filter({visible: true}).fill("workspace_000000000001/file/new");
      await form.getByLabel("变量或请求头名称").filter({visible: true}).fill("X-Example");
      await form.getByRole("button", {name: "选择资源引用"}).click();
      await form.getByText(/X-Example:/).waitFor();
    }
    await editDraft();
    await page.evaluate(() => window.externalUpdate());
    await form.getByRole("button", {name: "保存"}).click();
    await form.getByText("Version conflict").waitFor();
    assert.equal(await form.getByLabel("名称", {exact: true}).inputValue(), "MCP edited");
    await form.getByRole("button", {name: "取消"}).click();
    await page.locator("#resourceDetailClose").click();
    await page.locator("#resourceReload").click();
    await page.locator("#toolLoadMore").click();
    await page.getByRole("button", {name: "查看 MCP sample"}).click();
    await page.setViewportSize({width: 1440, height: 900});
    const edit = detail.getByRole("button", {name: "编辑"});
    // Focus a second field during opening, before the dialog's initial focus frame.
    await edit.evaluate(button => button.addEventListener("click", () => {
      const timeout = document.querySelector("#toolEditorForm input[type=number]");
      timeout.focus();
      window.editorFocusSettled = new Promise(resolve => requestAnimationFrame(() => {
        resolve(document.activeElement === timeout);
      }));
    }, {once: true}));
    await edit.click();
    assert.equal(await page.evaluate(() => window.editorFocusSettled), true,
      "opening the dialog must preserve the field selected for editing");
    await editDraft();
    await form.getByRole("button", {name: "保存"}).click();
    await detail.getByText("MCP edited").waitFor();
    await detail.getByText("启动超时：180 秒").waitFor();
    await detail.getByRole("button", {name: "删除", exact: true}).click();
    assert.equal(await detail.isVisible(), true);
    await page.evaluate(() => { window.approve = true; });
    await detail.getByRole("button", {name: "删除", exact: true}).click();
    await detail.waitFor({state: "hidden"});
    await page.locator("#toolRegisterOpen").click();
    await form.getByLabel("名称", {exact: true}).fill("CLI sample");
    await form.getByLabel("接入方式", {exact: true}).selectOption("mcp");
    await form.getByLabel("工具名", {exact: true}).fill("cli_sample");
    await form.getByLabel("启动命令", {exact: true}).fill("npx");
    await form.getByLabel("工作目录（可选）").fill("/fixture/project");
    await form.getByLabel("调用超时（秒，可选）").fill("300");
    await form.getByLabel("参数（每行一项）").fill(Array(129).fill("arg").join("\n"));
    assert.equal(await form.getByText(/允许继承|发现能力/).count(), 0);
    await form.getByLabel("使用方式", {exact: true}).fill("用".repeat(87382));
    await form.getByRole("button", {name: "保存"}).click();
    await form.getByText("说明和使用方式合计不得超过 256 KiB。").first().waitFor();
    assert.equal(await page.evaluate(() => calls.filter(call => call.name === "RegisterResource").length), 0);
    await form.getByLabel("说明", {exact: true}).fill("说明");
    await form.getByLabel("使用方式", {exact: true}).fill("x".repeat(17000));
    await form.getByRole("button", {name: "保存"}).click();
    await detail.getByText("CLI sample").waitFor();
    await detail.getByText("调用超时：300 秒").waitFor();
    const calls = await page.evaluate(() => window.calls);
    assert.deepEqual(calls.filter(call => call.name === "UpdateResource").map(call => call.args.changes.expected_version), ["3", "4"]);
    assert.deepEqual(calls.find(call => call.name === "UpdateResource").args.changes.mount.connection.transport.headers["X-Example"],
      {ref: "workspace_000000000001/file/new"});
    const registered = calls.find(call => call.name === "RegisterResource").args.fields;
    assert.equal(registered.name, "cli_sample");
    assert.equal(registered.usage.length, 17000);
    assert.deepEqual(registered.mount, {type: "mcp", connection: {
      tool_timeout_seconds: 300, transport: {type: "stdio", command: "npx", cwd: "/fixture/project",
        args: Array(129).fill("arg"), env: {}}}});
    assert.deepEqual(calls.filter(call => call.name === "UnregisterResource").map(call => call.args), [{resource_id: "tool_000000000002"}]);
    assert.deepEqual(calls.filter(call => call.name === "GetResourceReference").map(call => call.args),
      [{address: "workspace_000000000001/file/new"}, {address: "workspace_000000000001/file/new"}]);
    assert.ok(calls.filter(call => call.name === "ReadResource").every(call => call.args.address.startsWith("tool_")));
    assert.ok(calls.filter(call => call.name === "SearchResources").every(call => Object.keys(call.args).every(key => ["resource_type", "q", "limit", "cursor"].includes(key))));
    assert.deepEqual(errors, []);
    console.log("PASS: Tool Catalog desktop/mobile layout, visible and copyable Tool ID, nested editor, built-in protection and Resource mutations");
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
