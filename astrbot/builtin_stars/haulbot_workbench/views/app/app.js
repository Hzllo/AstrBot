import { parseApp, parseButtonResult, continueRun } from "./protocol.js";

// Trusted shell of a custom workbench app. The AI-written page runs in a nested
// sandboxed iframe without same-origin access and reaches app data through the
// messages handled here.
const bridge = window.AstrBotPluginView;
const t = key => bridge.t("views.app." + key);
const frame = document.getElementById("page");
const notice = document.getElementById("notice");
const CHANNEL = "haulbot-app";
let app = null;
let instance = null;
let loadSequence = 0;
const uncertainActions = new Set();
let generation = 0;
let htmlOffset = 0;
let linkSequence = 0;
let lastLink = 0;
let linkToken = "";
let eventSubscription = null;
let reconnectTimer = null;
const backgroundRuns = new Map();
const backgroundWaiters = new Map();
let activeBackgroundRunId = null;
const confirmingRuns = new Map();
const queuedConfirmations = new Map();
let translatedNotice = null;

function show(kind, text) {
  translatedNotice = typeof text === "function" ? text : null;
  notice.className = text ? kind : "";
  notice.textContent = translatedNotice ? translatedNotice() : text || "";
}

function json(value) {
  return JSON.stringify(value).replace(/</g, "\\u003c");
}

// Runs inside the opaque iframe. Translate neutral legacy colors once, then
// change only the palette so filters, selections and pending actions survive.
function installTheme(initial) {
  const root = document.documentElement;
  function apply({ dark, colors }) {
    root.dataset.theme = dark ? "dark" : "light";
    root.style.colorScheme = root.dataset.theme;
    for (const [key, value] of Object.entries(colors)) {
      root.style.setProperty("--astrbot-color-" + key, value);
    }
  }
  apply(initial);
  function adapt(style) {
    for (const key of ["background-color", "color", "border-top-color", "border-bottom-color", "border-left-color", "border-right-color"]) {
      let value = style.getPropertyValue(key);
      if (key === "color" && value.startsWith("var(")) {
        const name = value.slice(4).split(/[,)]/)[0].trim();
        if (name.startsWith("--astrbot-color-")) continue;
        value = getComputedStyle(root).getPropertyValue(name).trim();
        if (/^#(?:[\da-f]{3}|[\da-f]{6})$/i.test(value)) {
          const hex = value.length === 4 ? value.slice(1).replace(/./g, "$&$&") : value.slice(1);
          value = "rgb(" + hex.match(/../g).map(pair => parseInt(pair, 16)).join(", ") + ")";
        }
      }
      if (key === "background-color" && value.startsWith("var(")) {
        const color = getComputedStyle(document.documentElement).getPropertyValue(value.slice(4).split(/[,)]/)[0].trim()).trim();
        if (/^(white|#fff(?:fff)?|#f[0-9a-f]f[0-9a-f]f[0-9a-f])$/i.test(color))
          style.setProperty(key, "var(--astrbot-color-surface)", style.getPropertyPriority(key));
      }
      const rgb = /^rgb\((\d+), (\d+), (\d+)\)$/.exec(value);
      const channels = rgb ? rgb.slice(1).map(Number) : value === "white" ? [255] : value === "black" ? [0] : null;
      if (!channels || Math.max(...channels) - Math.min(...channels) > 42) continue;
      const level = Math.max(...channels);
      let token;
      if (key.startsWith("border")) token = "border";
      else if (key === "color") token = level < 100 ? "text" : level < 200 ? "text-secondary" : null;
      else if (level >= 200) token = "surface";
      if (token) style.setProperty(key, "var(--astrbot-color-" + token + ")", style.getPropertyPriority(key));
    }
  }
  function rules(list) {
    for (const rule of list) {
      if (rule.style) adapt(rule.style);
      if (rule.cssRules) rules(rule.cssRules);
    }
  }
  function scan(node) {
    if (node.nodeType !== 1) return;
    if (node.tagName === "STYLE" && node.sheet) rules(node.sheet.cssRules);
    if (node.hasAttribute("style")) adapt(node.style);
    for (const child of node.querySelectorAll("[style],style")) {
      if (child.tagName === "STYLE" && child.sheet) rules(child.sheet.cssRules);
      if (child.style) adapt(child.style);
    }
  }
  document.addEventListener("DOMContentLoaded", () => {
    scan(root);
    new MutationObserver(records => {
      for (const record of records) {
        if (record.type === "attributes") adapt(record.target.style);
        else for (const node of record.addedNodes) scan(node);
      }
    }).observe(root, { childList: true, subtree: true, attributes: true, attributeFilter: ["style"] });
  }, { once: true });
  return apply;
}

function hostTheme() {
  const colors = {};
  for (const name of ["background", "surface", "text", "text-secondary", "border", "primary", "on-primary"]) {
    colors[name] = document.documentElement.style.getPropertyValue("--astrbot-color-" + name);
  }
  return { dark: document.documentElement.dataset.theme === "dark", colors };
}

function render(html, data, theme) {
  generation += 1;
  lastLink = 0;
  linkToken = crypto.randomUUID?.() ||
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
  const runtime = `<script>(() => {
  // Hide the per-render click token before any generated page script runs.
  document.currentScript?.remove();
  function report(kind, error, line, column) {
    const location = typeof error?.stack === "string" && error.stack.match(/about:srcdoc:(\\d+):(\\d+)/);
    const message = String(error?.message || error || "Error").split(/[\\r\\n]/, 1)[0].slice(0, 512);
    parent.postMessage({ channel: "${CHANNEL}", generation: ${generation}, type: "page-error",
      kind, message, line: line || Number(location?.[1]), column: column || Number(location?.[2]) }, "*");
  }
  window.addEventListener("error", event => report("error", event.message, event.lineno, event.colno));
  window.addEventListener("unhandledrejection", event => report("unhandledrejection", event.reason));
  function notify(callback, data) {
    Promise.resolve().then(() => callback(data)).catch(error => report("onData", error));
  }
  const applyTheme = (${installTheme.toString()})(${json(theme || { dark: false, colors: {} })});
  let linkId = 0;
  function openLink(event, anchor) {
    if (!anchor || event.defaultPrevented || (event.type === "click" ? event.button !== 0 : event.button !== 1)) return;
    const href = anchor.getAttribute("href")?.trim();
    let url;
    try { url = new URL(href); } catch { return; }
    if (url.protocol !== "http:" && url.protocol !== "https:") return;
    event.preventDefault();
    if (!event.isTrusted || !navigator.userActivation?.isActive || anchor.hasAttribute("download")) return;
    parent.postMessage({ channel: "${CHANNEL}", generation: ${generation}, token: ${json(linkToken)}, type: "open-link", id: ++linkId, href }, "*");
  }
  function captureLink(event) {
    const anchor = event.target?.closest?.("a[href]");
    if (!anchor) return;
    const path = event.composedPath();
    let finished = false;
    const cleanup = () => {
      finished = true;
      for (const node of path) node.removeEventListener(event.type, finish);
    };
    const finish = (current) => {
      if (finished || current !== event || (!event.cancelBubble && event.currentTarget !== path[path.length - 1])) return;
      cleanup();
      openLink(event, anchor);
    };
    // Settle after existing handlers at the path end or the node stopping bubbling.
    for (const node of path) node.addEventListener(event.type, finish);
    setTimeout(cleanup, 0);
  }
  document.addEventListener("click", captureLink, true);
  document.addEventListener("auxclick", captureLink, true);
  const listeners = [], pending = new Map(); let seq = 0, focusVersion = 0, lastFocused, returning, observer;
  function clearReturn() {
    observer?.disconnect(); observer = null; returning = null;
  }
  document.addEventListener("focusin", ({ target }) => {
    if (target === document.body || target === document.documentElement) return;
    lastFocused = target; focusVersion += 1;
    if (returning && target !== returning.element) clearReturn();
  });
  document.addEventListener("pointerdown", () => { focusVersion += 1; clearReturn(); }, true);
  window.addEventListener("blur", clearReturn);
  function restore(request) {
    if (returning !== request) return;
    const target = request.element, active = document.activeElement;
    if (request.id !== seq || request.version !== focusVersion || !document.hasFocus() ||
        !target?.isConnected || !target.getClientRects().length || target.closest("[inert]") ||
        (active !== document.body && active !== document.documentElement && active !== target)) {
      clearReturn(); return;
    }
    if (target.matches(":disabled, [aria-disabled='true']")) {
      if (!observer) {
        observer = new MutationObserver(() => restore(request));
        observer.observe(document, { subtree: true, childList: true, attributes: true,
          attributeFilter: ["disabled", "aria-disabled", "hidden", "inert"] });
      }
      return;
    }
    observer?.disconnect(); observer = null;
    if (active !== target) target.focus({ preventScroll: true });
    request.version = focusVersion;
  }
  let activeRunId = null;
  function requestHost(type, payload = {}) {
    return new Promise((resolve, reject) => {
      const id = ++seq;
      pending.set(id, { id, element: null, version: focusVersion, resolve, reject });
      parent.postMessage({ channel: "${CHANNEL}", generation: ${generation}, type, id, ...payload }, "*");
    });
  }
  window.haulbot = {
    data: ${json(data)},
    onData(callback) {
      if (listeners.includes(callback)) return;
      listeners.push(callback);
      if (initialized) notify(callback, window.haulbot.data);
    },
    readData(options) {
      return requestHost("read-data", { options: options || {} });
    },
    getSession() {
      return requestHost("session");
    },
    storage: {
      get(key) { return requestHost("storage-get", { key }); },
      set(key, value) { return requestHost("storage-set", { key, value }); },
      remove(key) { return requestHost("storage-remove", { key }); },
    },
    cancel(runId = activeRunId) {
      if (!runId) return Promise.reject(new Error("当前没有正在运行的任务。"));
      return requestHost("cancel", { run_id: runId });
    },
    run(button, args) {
      return new Promise((resolve, reject) => {
        const id = ++seq;
        clearReturn();
        const active = document.activeElement;
        const element = active === document.body || active === document.documentElement
          ? (lastFocused?.matches(":disabled, [aria-disabled='true']") ? lastFocused : null) : active;
        pending.set(id, { id, element, version: focusVersion, resolve, reject });
        parent.postMessage({ channel: "${CHANNEL}", generation: ${generation}, type: "run", id, button, args: args || {} }, "*");
      });
    },
  };
  document.addEventListener("click", event => {
    const control = event.target?.closest?.("button[data-haulbot-action]");
    const action = control?.getAttribute("data-haulbot-action");
    if (!action || !event.isTrusted || event.button !== 0) return;
    const before = seq;
    // Settle after page handlers so cancellation or an explicit run wins.
    setTimeout(() => {
      if (event.defaultPrevented || seq !== before || !control.isConnected ||
          control.disabled || control.getAttribute("aria-disabled") === "true" || control.closest("[inert]")) return;
      window.haulbot.run(action).catch(console.error);
    }, 0);
  }, true);
  let initialized = false;
  document.addEventListener("DOMContentLoaded", () => {
    initialized = true;
    for (const callback of listeners) notify(callback, window.haulbot.data);
  }, { once: true });
  window.addEventListener("message", (event) => {
    const message = event.data || {};
    if (event.source !== parent || message.channel !== "${CHANNEL}" || message.generation !== ${generation}) return;
    if (message.type === "theme") {
      applyTheme(message.theme);
    } else if (message.type === "data") {
      window.haulbot.data = message.data;
      for (const callback of listeners) notify(callback, message.data);
    } else if (message.type === "run-started") {
      activeRunId = message.run_id || null;
    } else if (message.type === "focus" && message.id === seq && pending.has(message.id)) {
      clearReturn(); returning = pending.get(message.id); restore(returning);
    } else if (message.type === "run-finished") {
      if (message.run_id === activeRunId) activeRunId = null;
    } else if ((message.type === "result" || (typeof message.type === "string" && message.type.endsWith("-result"))) && pending.has(message.id)) {
      const request = pending.get(message.id);
      pending.delete(message.id);
      message.ok ? request.resolve(message.result) : request.reject(new Error(message.error));
      if (returning === request) requestAnimationFrame(() => restore(request));
    }
  });
})();<\/script>`;
  const base = `<style>
    html:root, html:root body { background-color: transparent !important; color: var(--astrbot-color-text) !important; }
    :where(input, select, textarea, option) { background-color: var(--astrbot-color-surface); color: var(--astrbot-color-text); border-color: var(--astrbot-color-border); }
    :root :is(button, input[type=submit], input[type=button]):not(:disabled) { background-color: var(--astrbot-color-primary); color: var(--astrbot-color-on-primary); }
    ::placeholder { color: var(--astrbot-color-text-secondary); }
  </style>`;
  const prefix = `<!doctype html><html><head><meta charset="utf-8">${base}${runtime}</head><body>\n`;
  htmlOffset = prefix.split("\n").length - 1;
  frame.srcdoc = `${prefix}${html}</body></html>`;
}

function reply(message) {
  frame.contentWindow?.postMessage({ channel: CHANNEL, generation, ...message }, "*");
}

function waitForBackgroundRun(runId) {
  const current = backgroundRuns.get(runId);
  if (current && ["success", "error", "cancelled"].includes(current.status)) {
    return Promise.resolve(current.result);
  }
  return new Promise((resolve, reject) => {
    backgroundWaiters.set(runId, { resolve, reject });
  });
}

async function confirmBackgroundRun(run, appId, draft = app?.draft) {
  if (!run.result?.next) return;
  const cursor = run.result.next.cursor;
  if (confirmingRuns.has(run.run_id)) {
    if (confirmingRuns.get(run.run_id) === cursor) return;
    queuedConfirmations.set(run.run_id, run);
    return;
  }
  confirmingRuns.set(run.run_id, cursor);
  try {
    const next = run.result.next;
    const confirmed = await confirmAction(
      next.confirm || "请确认实际写操作及参数。",
      `${next.label}（${next.app_id} / ${next.action_id}）`,
      next.input,
    );
    await bridge.apiPost(`apps/${appId}/actions`, {
      background: true,
      run_id: run.run_id,
      cursor: next.cursor,
      confirm: confirmed === true,
      ...(draft || {}),
    });
  } catch (error) {
    uncertainActions.add(`${appId}/${run.result.next.action_id}`);
    show("error", error.message || "后台运行确认失败。");
  } finally {
    confirmingRuns.delete(run.run_id);
    const queued = queuedConfirmations.get(run.run_id);
    if (queued?.result?.next?.cursor === cursor) {
      queuedConfirmations.delete(run.run_id);
    } else if (queued) {
      queuedConfirmations.delete(run.run_id);
      void confirmBackgroundRun(queued, appId, draft);
    }
  }
}

function receiveBackgroundRun(run, appId, updateData = true) {
  if (!run?.run_id) return;
  backgroundRuns.set(run.run_id, run);
  if (updateData && Array.isArray(run.data)) reply({ type: "data", data: run.data });
  if (run.result?.kind === "workbench_flow") renderRun(run.result);
  if (run.status === "confirm") void confirmBackgroundRun(run, appId);
  if (["success", "error", "cancelled"].includes(run.status)) {
    if (run.run_id === activeBackgroundRunId) {
      activeBackgroundRunId = null;
      setCancelVisible(false);
    }
    void bridge.apiPost(`apps/${appId}/actions/ack`, {
      run_id: run.run_id,
      ...(app?.draft || {}),
    }).catch(() => {});
    reply({ type: "run-finished", run_id: run.run_id });
    const waiter = backgroundWaiters.get(run.run_id);
    if (waiter) {
      backgroundWaiters.delete(run.run_id);
      waiter.resolve(run.result);
    }
  }
}

function receiveBackgroundEvent(payload, appId) {
  if (!payload || typeof payload !== "object") return;
  if (payload.type === "tool_error") {
    if (payload.operation === "save") {
      if (payload.saved) {
        notifySaved(appId);
        void load(appId, payload, app.sessionId);
        return;
      }
      setSaveState("saveFailed");
    }
    show("error", payload.error);
  } else if (payload.type === "snapshot") {
    if (Array.isArray(payload.data)) reply({ type: "data", data: payload.data });
    const runs = payload.runs || [];
    for (const run of runs) receiveBackgroundRun(run, appId, false);
    const live = runs.filter((run) => ["running", "confirm"].includes(run.status)).at(-1);
    if (Array.isArray(live?.data)) reply({ type: "data", data: live.data });
  } else if (payload.type === "run") {
    if (Array.isArray(payload.data)) reply({ type: "data", data: payload.data });
    receiveBackgroundRun(payload, appId);
  } else if (payload.type === "progress" && Array.isArray(payload.data)) {
    reply({ type: "data", data: payload.data });
  }
}

function pageParams(sessionId, draft) {
  return draft || (sessionId ? { session_id: sessionId } : undefined);
}

function watchBackgroundEvents(appId, sequence) {
  return subscribeBackgroundEvents(appId, sequence).catch(() => reconnectBackgroundEvents(appId, sequence));
}

async function subscribeBackgroundEvents(appId, sequence) {
  if (sequence !== loadSequence) return;
  if (eventSubscription) {
    await bridge.unsubscribeSSE(eventSubscription);
    if (sequence !== loadSequence) return;
    eventSubscription = null;
  }
  const params = pageParams(app?.sessionId, app?.draft);
  const subscription = await bridge.subscribeSSE(
    `apps/${appId}/events`,
    {
      onMessage(event) {
        if (sequence !== loadSequence) return;
        let payload = event.parsed;
        if (payload === undefined && typeof event.raw === "string") {
          try { payload = JSON.parse(event.raw); } catch { return; }
        }
        receiveBackgroundEvent(payload, appId);
      },
      onError() {
        if (sequence === loadSequence) reconnectBackgroundEvents(appId, sequence);
      },
      onClose() { if (sequence === loadSequence) reconnectBackgroundEvents(appId, sequence); },
    },
    params,
  );
  if (sequence === loadSequence) eventSubscription = subscription;
  else await bridge.unsubscribeSSE(subscription);
}

function reconnectBackgroundEvents(appId, sequence) {
  if (sequence !== loadSequence || reconnectTimer) return;
  eventSubscription = null;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    void watchBackgroundEvents(appId, sequence);
  }, 500);
}

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function detail(parent, title, value) {
  const details = element("details", "wb-run-detail");
  details.append(element("summary", "", title), element("pre", "", JSON.stringify(value ?? null, null, 2)));
  parent.append(details);
}

const statuses = { running: "运行中", confirm: "待确认", success: "成功", skipped: "跳过", pending: "待处理" };

function renderRun(result) {
  const root = document.getElementById("run");
  root.hidden = false;
  root.replaceChildren(element("h2", "", `本次运行 ${result.run_id}`));
  const steps = element("ol", "wb-run-steps");
  for (const event of result.events) {
    const row = element("li", "wb-run-step");
    row.dataset.status = event.status;
    const head = element("header", "wb-run-head");
    head.append(element("span", "wb-run-status", statuses[event.status]),
      element("span", "", `步骤 ${event.step} · ${event.item_key || "批次"}`));
    row.append(head, element("p", "wb-run-reason", `规则 / AI 依据：${event.reason || event.error || "未提供"}`),
      element("p", "wb-run-next", `去向：${event.next ? JSON.stringify(event.next) : event.status === "pending" ? "人工核对" : event.status === "skipped" ? "该项跳过" : "见后续步骤"}`));
    detail(row, "输入、输出与去向", event);
    steps.append(row);
  }
  const destination = result.next === null ? "结束" : result.next.type === "confirm"
    ? `确认 ${result.next.label}（${result.next.app_id} / ${result.next.action_id}）`
    : `继续 ${result.next.label || "下一步"}${result.next.app_id ? `（${result.next.app_id} / ${result.next.action_id}）` : ""}`;
  const last = steps.lastElementChild;
  if (last) last.querySelector(".wb-run-next").textContent = `去向：${destination}`;
  root.append(steps);
  const summary = element("section", "wb-run-summary");
  const counts = result.summary;
  summary.append(element("p", "wb-run-counts", `成功 ${counts.success} · 跳过 ${counts.skipped} · 待处理 ${counts.pending}`));
  const items = element("ul");
  for (const item of result.items) {
    const row = element("li", "wb-run-result");
    row.dataset.status = item.status;
    row.append(element("p", "", `${item.item_key} · ${statuses[item.status]}`),
      element("p", "wb-run-reason", item.reason || (item.status === "success" ? "" : "未提供原因，待核对")));
    if (item.status === "success") {
      row.append(element("p", "", `业务号：${item.business_id || "未提供"}`));
      detail(row, "实际回执", item.output);
    }
    items.append(row);
  }
  summary.append(items);
  root.append(summary);
}

function showUncertain(error) {
  const root = document.getElementById("run");
  root.hidden = false;
  const row = element("li", "wb-run-step");
  row.dataset.status = "pending";
  const head = element("header", "wb-run-head");
  head.append(element("span", "wb-run-status", "待处理"));
  row.append(head, element("p", "wb-run-reason", `执行状态未知，待核对，请勿重试：${error.message}`),
    element("p", "wb-run-next", "去向：人工核对"));
  detail(row, "状态说明", "请求未重发；已展示回执保留，未确认的写操作不会自动继续。");
  let steps = root.querySelector(".wb-run-steps");
  if (!steps) { steps = element("ol", "wb-run-steps"); root.append(steps); }
  steps.append(row);
  const counts = root.querySelector(".wb-run-counts");
  if (counts) {
    counts.textContent = `截至最后回执 ${counts.textContent}`;
    counts.append(element("span", "wb-run-uncertain", "后续执行状态未知，待核对"));
  }
}

function renderPreview(data) {
  const root = document.getElementById("save-preview");
  root.replaceChildren();
  root.hidden = !data?.manifest;
  if (!data?.manifest) return;
  root.append(element("h2", "", "应用详情"));
  detail(root, "应用清单与按钮、脚本、工具、定时任务", data.manifest);
  for (const [button, workflow] of Object.entries(data.manifest.workflows || {})) {
    root.append(element("h3", "", `按钮 ${button} 的 D 引用动作（按执行顺序）`));
    for (const [index, step] of (workflow.steps || []).entries()) {
      root.append(element("p", "", `${index + 1}. ${step.alias || ""} · ${step.app_id} / ${step.action_id} · ${step.write === true ? "写操作" : step.write === false ? "只读" : "读写性质待核对"}`));
      for (const [priority, rule] of (step.sort || []).entries()) {
        root.append(element("p", "", `排序优先级 ${priority + 1} · field: ${rule.field} · direction: ${rule.direction}`));
      }
      detail(root, "字段来源映射、输出类型、关联键、规则排序与 AI 判据", {
        input_mapping: step.input_mapping,
        output_schema: step.output_schema,
        join_key: step.join_key,
        rules: step.rules,
        ai: step.ai,
        receipt_field: step.receipt_field,
        prepare_script: step.prepare_script,
      });
    }
  }
  for (const [name, source] of Object.entries(data.script_sources || {})) {
    const details = element("details", "wb-run-detail");
    details.append(element("summary", "", `自有脚本 ${name}`), element("pre", "", String(source)));
    root.append(details);
  }
}

function confirmAction(text, action, args, returnFocus) {
  const dialog = document.getElementById("confirm");
  const body = document.getElementById("confirm-body");
  const controls = [body, document.getElementById("confirm-cancel"), document.getElementById("confirm-ok")];
  document.getElementById("confirm-text").textContent = text;
  document.getElementById("confirm-action").textContent = action;
  document.getElementById("confirm-args").textContent = JSON.stringify(args ?? null, null, 2);
  const previousFocus = document.activeElement;
  dialog.classList.add("open");
  body.scrollTop = 0;
  body.scrollLeft = 0;
  document.getElementById("confirm-cancel").focus();
  return new Promise((resolve) => {
    let consumed = false;
    const done = (value) => {
      if (consumed) return;
      consumed = true;
      const shouldRestore = dialog.contains(document.activeElement) && document.hasFocus();
      dialog.classList.remove("open");
      dialog.onkeydown = null;
      document.getElementById("confirm-ok").onclick = null;
      document.getElementById("confirm-cancel").onclick = null;
      if (shouldRestore && previousFocus?.isConnected) {
        if (returnFocus) returnFocus(previousFocus);
        else previousFocus.focus();
      }
      resolve(value);
    };
    dialog.onkeydown = (event) => {
      if (event.key === "Escape") { event.preventDefault(); done(false); }
      if (event.key === "Tab") {
        event.preventDefault();
        const current = controls.indexOf(document.activeElement);
        const next = (current + (event.shiftKey ? -1 : 1) + controls.length) % controls.length;
        controls[next].focus();
      }
    };
    document.getElementById("confirm-ok").onclick = () => done(true);
    document.getElementById("confirm-cancel").onclick = () => done(false);
  });
}

async function runButton(message) {
  if (!app) throw new Error("工作台尚未加载。");
  const button = app.buttons.find((item) => item.id === message.button);
  if (!button) throw new Error("按钮不在应用清单中。");
  const actionKey = `${app.id}/${button.id}`;
  if (uncertainActions.has(actionKey)) throw new Error("此动作的写入状态未知，待核对，请勿重试。");
  const args = message.args && typeof message.args === "object" && !Array.isArray(message.args) ? message.args : {};
  const appId = app.id;
  const isFlow = Object.hasOwn(app.workflows || {}, button.id);
  const pageGeneration = generation;
  const returnFocus = (previous) => {
    if (instance === appId && generation === pageGeneration) {
      previous.focus();
      if (document.activeElement === frame) reply({ type: "focus", id: message.id });
    }
  };
  let mayHaveWritten = false;
  const post = (body) => {
    if (instance !== appId || generation !== pageGeneration) throw new Error("应用页面已变化，已停止继续执行。");
    // A flow writes only after a host-issued step confirmation, never on start.
    mayHaveWritten ||= Object.hasOwn(body, "button") ? !isFlow && button.write === true : body.confirm === true;
    return bridge.apiPost(`apps/${appId}/actions`, { ...body, ...app.draft });
  };
  if (button.write && !(await confirmAction(button.confirm, `${button.label}（${appId} / ${button.id}）`, args, returnFocus))) throw new Error("已取消。");
  document.getElementById("run").replaceChildren();
  document.getElementById("run").hidden = true;
  show("info", `正在执行：${button.label}`);
  let result;
  try {
    result = parseButtonResult(
      await post({ button: button.id, args, confirmed: button.write, background: true }),
    );
    if (result.kind === "background_run") {
      const backgroundRunId = result.run_id;
      activeBackgroundRunId = backgroundRunId;
      setCancelVisible(true);
      reply({ type: "run-started", run_id: backgroundRunId });
      try {
        result = await waitForBackgroundRun(backgroundRunId);
      } finally {
        if (activeBackgroundRunId === backgroundRunId) {
          activeBackgroundRunId = null;
          setCancelVisible(false);
        }
      }
    } else if (result.kind === "workbench_flow") {
      result = await continueRun(result, {
        post,
        confirm: ({ next }) => confirmAction(next.confirm || "请确认实际写操作及参数。",
          `${next.label}（${next.app_id} / ${next.action_id}）`, next.input, returnFocus),
        onStep: renderRun,
      });
    }
    if (result.write_uncertain) throw new Error(result.error);
  } catch (error) {
    if (mayHaveWritten) {
      uncertainActions.add(actionKey);
      showUncertain(error);
      throw new Error(`执行状态未知，待核对，请勿重试：${error.message}`);
    }
    throw error;
  }
  if (!result.ok) throw new Error(result.error || "脚本执行失败。");
  if (pageGeneration === generation) {
    if (result.has_new_data === false) {
      show("info", "本次没有新数据");
    } else {
      reply({ type: "data", data: result.data });
      show("info", `${button.label}已完成`);
    }
  }
  return result.output;
}

function reportPageError(message) {
  if (!app || app.id !== instance || !["error", "unhandledrejection", "onData"].includes(message.kind) ||
      typeof message.message !== "string") return;
  const error = {
    kind: message.kind,
    message: message.message.split(/[\r\n]/, 1)[0]
      .replace(/(?<![\w:/])(?:[a-zA-Z]:[\\/]|\\\\|\/)(?=[^\s/'"])[^'"\r\n]+/g, "***")
      .replace(/(?:\bbearer\s+|(?:cookie|authorization|token|password|secret|api[_-]?key|credential|session[_-]?id|密码|密钥)["']?\s*[:=]|\bsk-[\w-]{16,}).*/i, "***")
      .slice(0, 300),
  };
  if (Number.isSafeInteger(message.line) && message.line > htmlOffset) {
    error.line = message.line - htmlOffset;
    if (Number.isSafeInteger(message.column) && message.column > 0) error.column = message.column;
  }
  const key = JSON.stringify(error);
  const page = app;
  if (page.lastError?.key === key) return show("error", page.lastError.describe);
  let undelivered = !page.pageId || page.reportCount >= 5;
  const describe = () => [
    `${t("pageError")} (${error.kind})`,
    error.line && t("line").replace("{n}", error.line),
    error.column && t("column").replace("{n}", error.column),
    error.message,
    undelivered && t("notReported"),
  ].filter(Boolean).join(" ");
  show("error", describe);
  page.lastError = { key, describe };
  if (undelivered) return;
  page.reportCount++;
  const failed = () => {
    undelivered = true;
    if (translatedNotice === describe) show("error", describe);
  };
  // The server stores one diagnostic, so an older request must never finish last.
  page.reporting = page.reporting.then(async () => {
    if (page !== app) return;
    const result = await bridge.apiPost(`apps/${page.id}/page-error`, {
      page_id: page.pageId, session_id: page.sessionId, ...error,
    });
    if (!result?.accepted) failed();
  }).catch(failed);
  return page.reporting;
}

window.addEventListener("message", async (event) => {
  const message = event.data || {};
  if (event.source !== frame.contentWindow || message.channel !== CHANNEL || message.generation !== generation) return;
  if (message.type === "page-error") return reportPageError(message);
  if (message.type === "open-link") {
    if (message.token !== linkToken || event.origin !== "null" || !navigator.userActivation?.isActive ||
        !Number.isSafeInteger(message.id) || message.id <= lastLink || typeof message.href !== "string") return;
    let url;
    try { url = new URL(message.href); } catch { return; }
    if (url.protocol !== "http:" && url.protocol !== "https:") return;
    const context = bridge.getContext();
    if (context.instance && app?.id !== context.instance) return;
    lastLink = message.id;
    parent.postMessage({ channel: "astrbot-plugin-page", kind: "workbench:open-link",
      token: context.workbenchLinkToken, id: ++linkSequence, href: message.href, instance: context.instance || null,
      viewId: context.view?.id || null }, "*");
    return;
  }
  if (["session", "storage-get", "storage-set", "storage-remove", "cancel"].includes(message.type)) {
    const pageGeneration = generation;
    try {
      if (!app) throw new Error("工作台尚未加载。");
      const draft = app.draft || {};
      let result;
      if (message.type === "session") {
        result = await bridge.apiGet(`apps/${app.id}/session`, draft);
      } else if (message.type === "storage-get") {
        result = await bridge.apiGet(`apps/${app.id}/storage/get`, { key: message.key, ...draft });
      } else if (message.type === "storage-set") {
        result = await bridge.apiPost(`apps/${app.id}/storage/set`, { key: message.key, value: message.value, ...draft });
      } else if (message.type === "storage-remove") {
        result = await bridge.apiPost(`apps/${app.id}/storage/remove`, { key: message.key, ...draft });
      } else {
        result = await bridge.apiPost(`apps/${app.id}/actions/cancel`, { run_id: message.run_id, ...draft });
      }
      if (pageGeneration === generation) reply({ type: `${message.type}-result`, id: message.id, ok: true, result });
    } catch (error) {
      if (pageGeneration === generation) reply({ type: `${message.type}-result`, id: message.id, ok: false, error: error.message });
    }
    return;
  }
  if (message.type === "read-data") {
    const pageGeneration = generation;
    try {
      if (!app) throw new Error("工作台尚未加载。");
      const options = message.options && typeof message.options === "object" && !Array.isArray(message.options)
        ? message.options : {};
      const result = await bridge.apiGet(`apps/${app.id}/data`, { ...options, ...(app.draft || {}) });
      if (pageGeneration === generation) reply({ type: "data-result", id: message.id, ok: true, result });
    } catch (error) {
      if (pageGeneration === generation) reply({ type: "data-result", id: message.id, ok: false, error: error.message });
    }
    return;
  }
  if (message.type !== "run") return;
  const pageGeneration = generation;
  try {
    const result = await runButton(message);
    if (pageGeneration === generation) reply({ type: "result", id: message.id, ok: true, result });
  } catch (error) {
    if (pageGeneration === generation) {
      show("error", error.message);
      reply({ type: "result", id: message.id, ok: false, error: error.message });
    }
  }
});

const selection = document.getElementById("action");
const execute = document.getElementById("execute");
const cancel = document.getElementById("cancel");
const setCancelVisible = (visible) => {
  if (cancel) cancel.hidden = !visible;
};
const saveState = document.getElementById("save-state");
const save = document.getElementById("save");
function setSaveState(key, detail) {
  saveState.dataset.state = detail ? "" : key;
  saveState.textContent = detail || t(key);
}

function notifySaved(appId) {
  parent.postMessage({ channel: "astrbot-plugin-page", kind: "workbench:saved",
    token: bridge.getContext().workbenchLinkToken, app_id: appId }, "*");
}

execute.onclick = async () => {
  const pageGeneration = generation;
  try {
    await runButton({ button: selection.value });
  } catch (error) {
    if (generation === pageGeneration) show("error", error.message);
  }
};

if (cancel) cancel.onclick = async () => {
  if (!activeBackgroundRunId || !app) return;
  cancel.disabled = true;
  try {
    await bridge.apiPost(`apps/${app.id}/actions/cancel`, {
      run_id: activeBackgroundRunId,
      ...(app.draft || {}),
    });
  } catch (error) {
    show("error", error.message || "停止失败。");
  } finally {
    cancel.disabled = false;
  }
};

save.onclick = async () => {
  const page = app;
  if (!page) return;
  setSaveState("saving");
  let result;
  try {
    result = await bridge.apiPost(`apps/${page.id}/save`, page.draft || {});
    if (result?.unchanged === true) {
      if (app === page) setSaveState("unchanged");
      return;
    }
    if (result?.saved !== true) throw new Error(t("saveFailed"));
  } catch (error) {
    if (app === page) setSaveState("saveFailed", error.message);
    return;
  }
  notifySaved(page.id);
  if (app !== page) return;
  page.draft = null;
  setSaveState("saved");
  if (result.error) show("error", result.error);
  await watchBackgroundEvents(page.id, loadSequence);
};

async function load(appId, change = {}, sessionId) {
  const sequence = ++loadSequence;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  instance = appId;
  app = null;
  document.getElementById("toolbar").hidden = true;
  try {
    const draft = change.current ? { session_id: sessionId, draft_id: change.draft_id } : null;
    const params = pageParams(sessionId, draft);
    const payload = await bridge.apiGet(`apps/${appId}${draft ? "/current" : ""}`, params);
    if (sequence !== loadSequence) return;
    const result = parseApp(appId, payload);
    app = result.app;
    app.sessionId = sessionId;
    app.pageId = payload.page_id;
    app.reportCount = 0;
    app.reporting = Promise.resolve();
    app.draft = payload.draft === true ? draft : null;
    document.getElementById("toolbar").hidden = false;
    setSaveState(app.draft ? "draft" : "saved");
    selection.replaceChildren();
    for (const button of app.buttons) {
      const option = element("option", "", button.label);
      option.value = button.id;
      selection.append(option);
    }
    selection.hidden = app.buttons.length < 2;
    execute.hidden = !app.buttons.length;
    const status = change.has_new_data === false ? "本次没有新数据" : "运行完成";
    const ran = change.ok && typeof change.saved !== "boolean";
    show(change.ok === false ? "error" : "info", change.error || (ran ? status : ""));
    render(result.html, result.data, hostTheme());
    await watchBackgroundEvents(appId, sequence);
  } catch (error) {
    if (sequence === loadSequence) show("error", error.message || "应用加载失败。");
  }
}

const context = await bridge.ready();
const updateTheme = () => reply({ type: "theme", theme: hostTheme() });
frame.addEventListener("load", updateTheme);
bridge.onContext(() => {
  updateTheme();
  if (translatedNotice) notice.textContent = translatedNotice();
  if (saveState.dataset.state) setSaveState(saveState.dataset.state);
});
if (context.view) {
  bridge.view.subscribe(({ data }) => {
    if (data?.app_id) return;
    renderPreview(data);
    render(String(data?.html || ""), [], hostTheme());
  });
} else {
  let lastChange, lastSession;
  function sync(next) {
    const id = next.instance;
    if (!id) {
      show("info", "请从“新工作台”或左侧“自定义工作台”打开一个应用。");
      return;
    }
    const change = next.workbenchChange?.app_id === id ? next.workbenchChange : undefined;
    if (id === instance && change?.change_id === lastChange && lastSession === next.sessionId) return;
    lastSession = next.sessionId;
    lastChange = change?.change_id;
    return load(id, change, next.sessionId);
  }
  sync(context);
  bridge.onContext(sync);
}
