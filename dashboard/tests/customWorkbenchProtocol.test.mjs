import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";

const viewDir = new URL("../../astrbot/builtin_stars/haulbot_workbench/views/app/", import.meta.url);
const source = readFileSync(new URL("protocol.js", viewDir), "utf8");
const { parseApp, parseButtonResult } = await import(
  `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`
);
const frame = readFileSync(new URL("../src/components/plugins/PluginViewFrame.vue", import.meta.url), "utf8");

// What the plugin handlers return through json_response({"status", "data"}).
const getAppBody = {
  status: "ok",
  data: {
    app: { id: "a1", buttons: [{ id: "refresh", script: "collect.py", write: false }] },
    html: "<p>日报</p>",
    data: [],
  },
};
const actionBody = {
  status: "ok",
  data: { ok: true, output: { n: 1 }, error: "", data: [{ date: "2026-12-17", value: { n: 1 } }] },
};
// PluginViewFrame passes `response.data?.data ?? response.data` to the view.
const bridgeResult = (body) => body?.data ?? body;

test("the host bridge unwraps the plugin API envelope exactly once", () => {
  assert.match(frame, /sendBridgeResponse\(requestId, true, response\.data\?\.data \?\? response\.data\)/);
});

test("saved apps load from the bridge result without unwrapping it again", () => {
  const parsed = parseApp("a1", bridgeResult(getAppBody));
  assert.deepEqual(parsed.app, { id: "a1", buttons: getAppBody.data.app.buttons });
  assert.equal(parsed.html, "<p>日报</p>");
  assert.deepEqual(parsed.data, []);
  // Unwrapping a second time reaches the app's data records and must fail loudly.
  const twice = bridgeResult(getAppBody);
  assert.throws(() => parseApp("a1", twice?.data ?? twice), /应用数据无效/);
});

test("button results keep ok, output and refreshed data from the bridge result", () => {
  const parsed = parseButtonResult(bridgeResult(actionBody));
  assert.equal(parsed.ok, true);
  assert.deepEqual(parsed.output, { n: 1 });
  assert.equal(parsed.data.length, 1);
  assert.throws(() => parseButtonResult(bridgeResult(actionBody).data), /结果无效/);
});

test("the view shell uses the shared parsers for both bridge calls", () => {
  const app = readFileSync(new URL("app.js", viewDir), "utf8");
  assert.match(app, /parseApp\(appId, await bridge\.apiGet/);
  assert.match(app, /parseButtonResult\(\s*await bridge\.apiPost/);
  assert.doesNotMatch(app, /response\?\.data \?\? response/);
});
