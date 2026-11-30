const assert = require("node:assert/strict");
const test = require("node:test");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const {JSDOM} = require("jsdom");

test("native identity sends scoped mutations, associations and cancellation on the formal client", async () => {
  const page = new JSDOM("", {url:"https://portal.example/", runScripts:"outside-only"});
  const w = page.window;
  const calls = [];
  w.__PORTAL_IDENTITY_BOOTSTRAP__ = {username:"alice", preferences:{}};
  w.PortalCompatibility = {identifier: key => key};
  w.PortalUIPrimitives = {randomUUID: () => "key-one"};
  w.PortalI18n = {message: value => value};
  w.PortalAPI = {requestResult: async (url, options) => {
    calls.push({url, ...options});
    if (options.signal?.aborted) throw options.signal.reason;
    return {response:{ok:true}, payload:{status:"committed", result:
      options.body.instruction === "UpdatePortalPreferences" ? options.body.arguments : {items:[]}}};
  }};
  try {
    for (const file of ["portal_instruction_client.js", "portal_identity.js"]) {
      w.eval(readFileSync(path.join(__dirname, "../../../management_portal/static", file), "utf8"));
    }
    const saved = await w.PortalIdentity.savePreferences({layout:"compact"}, {immediate:true, keepalive:true});
    assert.equal(saved.layout, "compact");
    await w.PortalIdentity.listUIAssociations(" view ");
    assert.equal(calls[0].url, "/api/instructions/execute");
    assert.equal(calls[0].body.instruction, "UpdatePortalPreferences");
    assert.equal(calls[0].keepalive, true);
    assert.equal(calls[0].body.idempotency_key, "key-one");
    assert.equal(calls[0].credentials, "same-origin");
    assert.equal(calls[1].body.instruction, "ListUIAssociations");
    assert.deepEqual(Object.keys(calls[1].body.arguments), ["namespace"]);
    assert.equal(calls[1].body.arguments.namespace, "view");
    const controller = new w.AbortController();
    controller.abort(new Error("navigation changed"));
    let sent;
    await assert.rejects(w.PortalInstructionClient.execute("ListNavigationPages", {}, {
      signal:controller.signal, onDispatch:id => { sent=id; },
    }), /navigation changed/);
    assert.equal(calls[2].signal, controller.signal);
    assert.equal(calls[2].headers["X-Portal-Request-ID"], sent);
  } finally { w.close(); }
});
