const { staticPath: fixtureStaticPath } = require("../../support/frontend_fixture_paths.cjs");
const assert = require("node:assert/strict");
const fs = require("node:fs"), path = require("node:path");
const {JSDOM} = require("jsdom");
const dom = new JSDOM("", {runScripts:"outside-only"});
const w = dom.window;
const render = (s,...v) => s.reduce((out,str,i) => out+str+(v[i]??""),"");
w.PortalI18n={html:render,text:render,t:String};
for (const name of ["portal_model_api_settings","chat_workspace_runtime_settings"]) {
  w.eval(fs.readFileSync(fixtureStaticPath(name+".js"),"utf8"));
}
const {timeoutLimit,create}=w.PortalModelApiSettings;
assert.equal(timeoutLimit({timeout_max: 999999}),259200);
assert.equal(timeoutLimit({timeout_max: 90}),90);
const editor=create(), catalog={api_settings:{timeout_max:90, parameters_by_model:{}}};
editor.open({backend_options:{timeout_seconds:30}},catalog);
const input=editor.element.querySelector("[data-api-timeout]");
assert.equal(input.max,"90");
assert.match(editor.element.querySelector("[data-api-timeout-range]").textContent,/1–90/);
for (const bad of ["0","91",""]) {
  input.value=bad;
  assert.throws(()=>editor.read(),/1–90/);
}
input.value="90";
assert.equal(editor.read().backend_options.timeout_seconds,90);
const rows = w.PortalChatWorkspaceRuntimeSettings.residentRuntimeSettingRows;
const runtimes={default_model:"m",runtime_capabilities:{settings:["service_tier"]},service_tiers_by_model:{m:[{id:"priority",name:"provider-label"}]}};
assert.equal(rows({service_tier:""},runtimes)[0][1],"Standard (default)");
assert.equal(rows({service_tier:"priority"},runtimes)[0][1],"Fast");
dom.window.close();
console.log("PASS timeout bounds in display and save, provider cap, Standard and Fast");
