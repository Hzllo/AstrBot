// Trusted shell of a custom workbench app. The AI-written page runs in a nested
// sandboxed iframe without same-origin or network access; it reaches the app
// only through the messages handled here.
const bridge = window.AstrBotPluginView;
const frame = document.getElementById("page");
const notice = document.getElementById("notice");
const CHANNEL = "haulbot-app";
let app = null; // { id, buttons } for a saved app, null in a preview
let instance = null;

function show(kind, text) {
  notice.className = text ? kind : "";
  notice.textContent = text || "";
}

function json(value) {
  return JSON.stringify(value).replace(/</g, "\\u003c");
}

function render(html, data) {
  const runtime = `<script>(() => {
  const listeners = [], pending = new Map(); let seq = 0;
  window.haulbot = {
    data: ${json(data)},
    onData(callback) { listeners.push(callback); },
    run(button, args) {
      return new Promise((resolve, reject) => {
        const id = ++seq;
        pending.set(id, { resolve, reject });
        parent.postMessage({ channel: "${CHANNEL}", type: "run", id, button, args: args || {} }, "*");
      });
    },
  };
  window.addEventListener("message", (event) => {
    const message = event.data || {};
    if (event.source !== parent || message.channel !== "${CHANNEL}") return;
    if (message.type === "data") {
      window.haulbot.data = message.data;
      for (const callback of listeners) { try { callback(message.data); } catch (error) { console.error(error); } }
    } else if (message.type === "result" && pending.has(message.id)) {
      const { resolve, reject } = pending.get(message.id);
      pending.delete(message.id);
      message.ok ? resolve(message.result) : reject(new Error(message.error));
    }
  });
})();<\/script>`;
  // No network or local endpoints from the page itself; data comes from the host.
  const policy = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:">`;
  frame.srcdoc = `<!doctype html><html><head><meta charset="utf-8">${policy}${runtime}</head><body>${html}</body></html>`;
}

function reply(message) {
  frame.contentWindow?.postMessage({ channel: CHANNEL, ...message }, "*");
}

function confirmAction(text) {
  const dialog = document.getElementById("confirm");
  document.getElementById("confirm-text").textContent = text;
  dialog.classList.add("open");
  return new Promise((resolve) => {
    const done = (value) => {
      dialog.classList.remove("open");
      document.getElementById("confirm-ok").onclick = null;
      document.getElementById("confirm-cancel").onclick = null;
      resolve(value);
    };
    document.getElementById("confirm-ok").onclick = () => done(true);
    document.getElementById("confirm-cancel").onclick = () => done(false);
  });
}

async function runButton(message) {
  if (!app) throw new Error("预览中不能执行按钮，保存到自定义工作台后可用。");
  const button = app.buttons.find((item) => item.id === message.button);
  if (!button) throw new Error("按钮不在应用清单中。");
  if (button.write && !(await confirmAction(button.confirm))) throw new Error("已取消。");
  show("info", `正在执行：${button.label}`);
  const response = await bridge.apiPost(`apps/${app.id}/actions`, {
    button: button.id,
    args: message.args && typeof message.args === "object" ? message.args : {},
    confirmed: button.write,
  });
  const result = response?.data ?? response;
  reply({ type: "data", data: result.data });
  if (!result.ok) throw new Error(result.error || "脚本执行失败。");
  show("", "");
  return result.output;
}

window.addEventListener("message", async (event) => {
  const message = event.data || {};
  if (event.source !== frame.contentWindow || message.channel !== CHANNEL) return;
  if (message.type !== "run") return;
  try {
    reply({ type: "result", id: message.id, ok: true, result: await runButton(message) });
  } catch (error) {
    show("error", error.message);
    reply({ type: "result", id: message.id, ok: false, error: error.message });
  }
});

async function load(appId) {
  instance = appId;
  try {
    const response = await bridge.apiGet(`apps/${appId}`);
    const result = response?.data ?? response;
    if (instance !== appId) return;
    app = { id: appId, buttons: result.app.buttons };
    show("", "");
    render(result.html, result.data);
  } catch (error) {
    if (instance === appId) show("error", error.message || "应用加载失败。");
  }
}

const context = await bridge.ready();
if (context.view) {
  show("info", "预览：保存到自定义工作台后，按钮和定时更新才会生效。");
  bridge.view.subscribe(({ data }) => render(String(data?.html || ""), []));
} else {
  bridge.onContext((next) => {
    if (next.instance && next.instance !== instance) load(next.instance);
    else if (!next.instance) show("info", "请从“新工作台”或左侧“自定义工作台”打开一个应用。");
  });
}
