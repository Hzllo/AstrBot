import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import vm from "node:vm";
import ts from "typescript";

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
  "startSseStream",
  "stopSession",
  "processStreamPayload",
  "isSessionRunning",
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

for (const scenario of ["missing end", "complete", "aborted", "another run"]) {
  test(`SSE completion reconciles only an interrupted idle session: ${scenario}`, async () => {
    const bot = { content: { type: "bot", message: [] } };
    const connections = {};
    const reloads = [];
    const workbench = scenario === "complete"
      ? { plugin_name: "haulbot_workbench", view_name: "app", instance: "a".repeat(32) } : undefined;
    let body;
    const context = vm.createContext({
      AbortController,
      activeConnections: connections,
      messagesBySession: { session: [bot] },
      deferredBotAnchors: new WeakMap(),
      locale: { value: "en-US" },
      chatApi: { sendStreamUrl: () => "/chat/send" },
      buildChatRequestFlags: () => ({}),
      fetchWithAuth: async (_url, options) => {
        body = JSON.parse(options.body);
        return { ok: true, body: {} };
      },
      readSseStream: async (_body, onPayload) => {
        if (scenario === "complete") onPayload({ type: "end" });
        if (scenario === "aborted") connections.message.abort.abort();
        if (scenario === "another run") {
          connections.other = { sessionId: "session" };
        }
      },
      markMessageStarted: () => {},
      partToPayload: (part) => part,
      loadSessionMessages: async (...args) => reloads.push(args),
      options: { onSessionsChanged: async () => {} },
    });
    vm.runInContext(ts.transpile(functions.join("\n")), context);
    context.startSseStream(
      "session",
      "message",
      [],
      bot,
      undefined,
      true,
      true,
      "",
      "",
      false,
      null,
      workbench,
    );
    assert.deepEqual(body.workbench_context, workbench);
    await new Promise(setImmediate);
    assert.equal(connections.message, undefined);
    assert.deepEqual(
      reloads,
      scenario === "missing end" ? [["session", true, false, true]] : [],
    );
  });
}

test("stopping a session clears the local connection and preserves generated content", async () => {
  const bot = {
    content: {
      type: "bot",
      message: [{ type: "plain", text: "partial reply" }],
      isLoading: true,
    },
  };
  const abort = new AbortController();
  const connection = {
    sessionId: "session",
    messageId: "message",
    transport: "sse",
    abort,
    botRecord: bot,
  };
  const connections = { message: connection };
  const context = vm.createContext({
    AbortController,
    activeConnections: connections,
    chatWebSockets: {},
    closingChatWebSockets: new WeakSet(),
    messagesBySession: { session: [bot] },
    chatApi: {
      stopSession: async () => ({ data: { status: "ok" } }),
    },
    markMessageStarted: (record) => {
      record.content.isLoading = false;
    },
    closeTrackedWebSocket: () => {},
    getWebSocketConnections: () => [],
    options: { onSessionsChanged: async () => {} },
  });
  vm.runInContext(ts.transpile(functions.join("\n")), context);

  await context.stopSession("session");
  assert.equal(connections.message, undefined);
  assert.equal(abort.signal.aborted, true);
  assert.equal(bot.content.isLoading, false);
  assert.deepEqual(bot.content.message, [{ type: "plain", text: "partial reply" }]);
  assert.equal(context.isSessionRunning("session"), false);

  context.processStreamPayload(
    bot,
    { type: "plain", data: "late event" },
    undefined,
    connection,
  );
  assert.deepEqual(bot.content.message, [{ type: "plain", text: "partial reply" }]);
});

test("stopping finalizes a connection already removed by its transport", async () => {
  const bot = {
    content: { type: "bot", message: [], isLoading: true },
  };
  const connection = {
    sessionId: "session",
    messageId: "message",
    transport: "websocket",
    botRecord: bot,
  };
  const connections = { message: connection };
  const context = vm.createContext({
    activeConnections: connections,
    chatWebSockets: {},
    closingChatWebSockets: new WeakSet(),
    messagesBySession: { session: [bot] },
    chatApi: {
      stopSession: async () => {
        delete connections.message;
        return { data: { status: "ok" } };
      },
    },
    markMessageStarted: (record) => {
      record.content.isLoading = false;
    },
    closeTrackedWebSocket: () => {},
    getWebSocketConnections: () => [],
    options: { onSessionsChanged: async () => {} },
  });
  vm.runInContext(ts.transpile(functions.join("\n")), context);

  await context.stopSession("session");
  assert.equal(bot.content.isLoading, false);
  assert.equal(connection.completed, true);
  context.processStreamPayload(
    bot,
    { type: "plain", data: "late event" },
    undefined,
    connection,
  );
  assert.deepEqual(bot.content.message, []);
});

test("failed stop request keeps the active connection", async () => {
  const abort = new AbortController();
  const connection = {
    sessionId: "session",
    messageId: "message",
    transport: "sse",
    abort,
  };
  const connections = { message: connection };
  const context = vm.createContext({
    activeConnections: connections,
    chatWebSockets: {},
    closingChatWebSockets: new WeakSet(),
    chatApi: {
      stopSession: async () => ({ data: { status: "error", message: "busy" } }),
    },
    getWebSocketConnections: () => [],
    closeTrackedWebSocket: () => {},
  });
  vm.runInContext(ts.transpile(functions.find((value) => value.startsWith("async function stopSession"))), context);
  await assert.rejects(context.stopSession("session"), /busy/);
  assert.equal(connections.message, connection);
  assert.equal(abort.signal.aborted, false);
});
