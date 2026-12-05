"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");
const tick = () => new Promise(resolve => setImmediate(resolve));

async function main() {
  let selection = "", options, nextRead, submitted;
  const calls = [], streams = [], stored = new Map(), errors = [];
  const input = "msg_" + "1".repeat(32);
  const workspace = {
    draft: "", messages: [],
    applyContract(value) { this.messages = value.messages; },
    setMessages(value) { this.messages = value; },
    restoreDraft() {}, saveDraft() {}, attachments() { return []; },
    setDraftText(value) { this.draft = value; }, draftText() { return this.draft; },
    submit(send, args) { submitted = send(args.payload, {messageIdentity: input}); return submitted; },
  };
  const context = vm.createContext({
    portalUsername: "alice", archiveOpenGeneration: 0, archiveChatWorkspace: workspace,
    document: {body: {dataset: {}}}, el: {archiveChatWorkspace: {}, archiveSub: {}},
    alertError: e => errors.push(e), archiveDialogController: {open() {}, close() {}},
    sessionStorage: {getItem: k => stored.get(k), setItem: (k,v) => stored.set(k,v), removeItem: k => stored.delete(k)},
    window: {
      getSelection: () => selection, PortalI18n: {t: text => text},
      PortalChatWorkspace: {
        createWorkspace(opts) { options = opts; return workspace; },
        composerPayloadContentParts: payload => payload.parts, residentProtocolMessageToWorkspace: item => item,
      },
      PortalInstructionClient: {
        async execute(name, args, transport) {
          calls.push({name,args,transport});
          if (name === "DeliverMessage") return {};
          assert.equal(name, "GetConversation");
          assert.equal(args.input_message_id, input);
          if (nextRead) return nextRead;
          return {cursor: 11, messages: [{message_id: input, content_parts: [{type: "resource_changes", changes: [{resource_id: "plan_123456789abc"}]}]}]};
        },
        watch(name, args, onBatch) {
          assert.equal(name, "WatchConversationEvents");
          assert.equal(args.input_message_id, input);
          const stream = {args,onBatch,done: Promise.resolve(),close() { this.closed = true; }};
          streams.push(stream);
          return stream;
        },
      },
    },
  });
  const source = path.resolve(__dirname, "../../../management_portal/static/knowledge_board_archive.js");
  vm.runInContext(fs.readFileSync(source, "utf8"), context);
  context.createArchiveWorkspace();
  await context.openArchiveModal();
  assert.equal(context.el.archiveChatWorkspace.hidden, true);
  const target = context.document.body.dataset.archiveResident = "resident_123456789abc";
  selection = "材料";
  await context.openArchiveModal();
  assert.equal(workspace.draft, selection);
  assert.equal(calls.length, 0);
  const parts = [{type: "text", text: "材料\n归档要求"}, {type: "file", path: "uploads:input.pdf"}];
  options.onSend({parts}, workspace);
  await submitted; await tick();
  assert.equal(calls[0].args.resident_id, target);
  assert.equal(calls[0].args.context_policy, "fresh");
  assert.deepEqual(calls[0].args.message.content_parts, parts);
  assert.equal(calls[0].transport.idempotencyKey, input);
  assert.equal(workspace.messages[0].content_parts[0].type, "resource_changes");
  assert.equal(streams[0].args.after_cursor, 11);
  const reads = calls.length;
  streams[0].onBatch([{cursor: 11, high_watermark: 11}]);
  streams[0].onBatch([{event: {payload_omitted: true}}]);
  assert.equal(calls.length, reads);
  let finish;
  nextRead = new Promise(resolve => { finish = resolve; });
  streams[0].onBatch([{event: {}}]);
  context.finalizeArchiveClose();
  assert.equal(streams[0].closed, true);
  selection = "另一项归档";
  await context.openArchiveModal();
  finish({cursor: 12, messages: [{message_id: "stale"}]}); await tick();
  assert.equal(workspace.messages.length, 0);
  assert.deepEqual(errors, []);
}
main().catch(error => { console.error(error); process.exitCode = 1; });
