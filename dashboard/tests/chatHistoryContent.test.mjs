import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

function historyContext() {
  const source = readFileSync(
    new URL("../src/composables/useMessages.ts", import.meta.url),
    "utf8",
  );
  const ast = ts.createSourceFile(
    "messages.ts",
    source,
    ts.ScriptTarget.Latest,
    true,
  );
  const names = new Set([
    "normalizeHistoryRecord",
    "normalizeMessageParts",
    "normalizePartsInternal",
    "extractReasoningText",
    "messageBlocks",
    "isEmptyPlainPart",
    "isThinkingPart",
  ]);
  const functions = [];
  const visit = (node) => {
    if (ts.isFunctionDeclaration(node) && names.has(node.name?.text)) {
      functions.push(node.getText(ast));
    }
    ts.forEachChild(node, visit);
  };
  visit(ast);
  assert.equal(functions.length, names.size);
  const context = vm.createContext({
    exports: {},
    t: (key, params) => key.split(".").at(-1) + (params ? " " + Object.values(params).join(" ") : ""),
    operationTitle: name => name,
  });
  vm.runInContext(ts.transpile(functions.join("\n")), context);

  return context;
}

test("history pages retain reasoning boundaries and complete tool results", () => {
  const context = historyContext();
  const parts = [
    { type: "think", think: "Before the tool" },
    {
      type: "tool_call",
      tool_calls: [{ id: "tool-1", name: "search", result: "Complete result" }],
    },
    { type: "plain", text: "Intermediate answer" },
    { type: "think", think: "After the tool" },
    { type: "plain", text: "Final answer" },
  ];
  const record = context.normalizeHistoryRecord({
    id: 1,
    content: { type: "bot", message: parts },
  });
  assert.deepEqual(JSON.parse(JSON.stringify(record.content.message)), parts);
  const blocks = context.messageBlocks(record.content);
  assert.deepEqual(JSON.parse(JSON.stringify(blocks)), [
    { kind: "thinking", parts: parts.slice(0, 2) },
    { kind: "content", parts: parts.slice(2, 3) },
    { kind: "thinking", parts: parts.slice(3, 4) },
    { kind: "content", parts: parts.slice(4) },
  ]);
});

test("inbox history separates the private follow-up, executed steps and confirmed reply", () => {
  const { normalizeHistoryRecord, messageBlocks } = historyContext();
  const message = (text, extra) => normalizeHistoryRecord({
    content: { message: text ? [{ type: "plain", text }] : [], ...extra },
  }).content;
  const owner = message("Check before replying", { type: "user", local_only: true });
  assert.match(owner.message[0].text, /localOnly/);
  assert.equal(owner.message[1].text, "Check before replying");
  const review = {
    status: "done",
    steps: [{ name: "lookup", status: "completed" }, { name: "reply", status: "completed" }],
    rule: { condition: "Office hours", action: "auto" },
  };
  const reply = message("At nine", { review });
  assert.deepEqual(Array.from(messageBlocks(reply), b => b.kind), ["thinking", "content"]);
  assert.equal(reply.reasoning, "lookup\n\nreply");
  assert.match(reply.message[1].text, /sentReply At nine/);
  assert.match(reply.message[2].text, /delivered.*savedRule rule_auto Office hours/s);
  const question = message("", { review: { status: "needs_you", note: "Which date?" } });
  assert.match(question.message[0].text, /Which date\?.*notSent/s);
  assert.doesNotMatch(question.message[0].text, /delivered|sentReply/);
  const interrupted = message("", { review: { status: "unknown" } });
  assert.equal(interrupted.message[0].text, "unknown");
});
