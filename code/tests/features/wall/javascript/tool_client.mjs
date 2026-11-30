import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import test from "node:test";
import vm from "node:vm";

const portal = new URL("../../../../management_portal/", import.meta.url);
const source = await readFile(new URL("features/wall/static/wall.js", portal), "utf8");
const { readWall, changeWall } = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"));
const client = await readFile(new URL("static/portal_instruction_client.js", portal), "utf8");

test("WALL retries the same tool action using one business key", async () => {
  const calls = [];
  const replies = [
    { error: { code: "instruction.in_progress", message: "pending" }, status: "failed" },
    { result: { block: { id: "design.md#1", kind: "design" } }, status: "committed" },
  ];
  globalThis.window = {
    PortalUIPrimitives: { randomUUID: () => "one-action" },
    PortalI18n: { message: message => message },
    PortalAPI: { requestResult: async (url, options) => {
      calls.push({ url, ...options });
      const payload = replies.shift();
      return { response: { ok: payload.status === "committed", status: payload.error ? 409 : 200 }, payload };
    } },
  };
  vm.runInThisContext(client);
  const result = await changeWall("UpdateWallBlock", { project: "p", block: "design.md#1", title: "Updated" });
  assert.equal(result.block.kind, "design");
  assert.deepEqual(calls.map(row => row.body.operation), ["UpdateWallBlock", "UpdateWallBlock"]);
  assert.ok(calls.every(row => row.url === "/api/tools/execute" && row.body.tool === "builtin:wall"));
  assert.equal(calls[0].body.idempotency_key, "one-action");
  assert.deepEqual(calls[0].body, calls[1].body);

});

test("cancelling a WALL read reaches the shared transport", async () => {
  const controller = new AbortController();
  window.dispatchEvent = () => true;
  globalThis.CustomEvent ??= class {};
  window.PortalAPI.requestResult = (_url, { signal }) => new Promise((resolve, reject) => {
    assert.equal(signal, controller.signal);
    signal.addEventListener("abort", () => reject(signal.reason), { once: true });
  });
  const pending = readWall("GetWallBoard", { project: "p", signature: "known" }, { signal: controller.signal });
  controller.abort();
  await assert.rejects(pending, { name: "AbortError" });
});
