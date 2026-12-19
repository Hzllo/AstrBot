import { parseApp, parseButtonResult, continueRun } from "./protocol.js";

// Trusted shell of a custom workbench app. The AI-written page runs in a nested
// sandboxed iframe without same-origin or network access; it reaches the app
// only through the messages handled here.
const bridge = window.AstrBotPluginView;
const frame = document.getElementById("page");
const notice = document.getElementById("notice");
const CHANNEL = "haulbot-app";
let app = null; // { id, buttons, workflows? } for a saved app, null in a preview
let instance = null;
let preview = null;
let saving = false;
let saveAttempted = false;
let busy = false;
const uncertainActions = new Set();
let generation = 0;
let linkSequence = 0;
let lastLink = 0;
let linkToken = "";

function show(kind, text) {
  notice.className = text ? kind : "";
  notice.textContent = text || "";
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
      const value = style.getPropertyValue(key);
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

function render(html, data, theme, draft = false) {
  generation += 1;
  lastLink = 0;
  linkToken = crypto.randomUUID?.() ||
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
  const runtime = `<script>(() => {
  // Hide the per-render click token before any generated page script runs.
  document.currentScript?.remove();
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
  window.haulbot = {
    data: ${json(data)},
    onData(callback) { listeners.push(callback); },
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
  if (${draft}) document.addEventListener("DOMContentLoaded", () => {
    for (const callback of listeners) {
      try { callback(window.haulbot.data); } catch (error) { console.error(error); }
    }
  }, { once: true });
  window.addEventListener("message", (event) => {
    const message = event.data || {};
    if (event.source !== parent || message.channel !== "${CHANNEL}" || message.generation !== ${generation}) return;
    if (message.type === "theme") {
      applyTheme(message.theme);
    } else if (message.type === "data") {
      window.haulbot.data = message.data;
      for (const callback of listeners) { try { callback(message.data); } catch (error) { console.error(error); } }
    } else if (message.type === "focus" && message.id === seq && pending.has(message.id)) {
      clearReturn(); returning = pending.get(message.id); restore(returning);
    } else if (message.type === "result" && pending.has(message.id)) {
      const request = pending.get(message.id);
      pending.delete(message.id);
      message.ok ? request.resolve(message.result) : request.reject(new Error(message.error));
      if (returning === request) requestAnimationFrame(() => restore(request));
    }
  });
})();<\/script>`;
  // No network or local endpoints from the page itself; data comes from the host.
  const policy = `<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data: blob:; font-src data:">`;
  const base = `<style>
    html:root, html:root body { background-color: var(--astrbot-color-background) !important; color: var(--astrbot-color-text) !important; }
    :where(input, select, textarea, option) { background-color: var(--astrbot-color-surface); color: var(--astrbot-color-text); border-color: var(--astrbot-color-border); }
    :root :is(button, input[type=submit], input[type=button]):not(:disabled) { background-color: var(--astrbot-color-primary); color: var(--astrbot-color-on-primary); }
    ::placeholder { color: var(--astrbot-color-text-secondary); }
  </style>`;
  frame.srcdoc = `<!doctype html><html><head><meta charset="utf-8">${policy}${base}${runtime}</head><body>${html}</body></html>`;
}

function reply(message) {
  frame.contentWindow?.postMessage({ channel: CHANNEL, generation, ...message }, "*");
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
  if (counts) counts.textContent += "（截至最后回执；后续执行状态未知，待核对）";
}

function renderPreview(data) {
  const root = document.getElementById("save-preview");
  root.replaceChildren();
  root.hidden = !data?.manifest;
  if (!data?.manifest) return;
  root.append(element("h2", "", "保存前确认"));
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

function trialPassed(trial) {
  return trial?.ok === true && !trial.error && Array.isArray(trial.data) &&
    Array.isArray(trial.steps) && trial.steps.every(step => step?.ok === true);
}

function displayDraft(snapshot) {
  const { data } = snapshot;
  const changed = !preview || preview.data.draft_id !== data.draft_id || preview.data.html !== data.html;
  preview = snapshot;
  if (changed) saveAttempted = false;
  renderPreview(data);
  const root = document.getElementById("save-preview");
  const trial = data.trial;
  const last = data.last_action;
  const passed = trialPassed(trial);
  const error = data.save_error || (last && !last.ok && (last.error || "模拟操作失败。")) ||
    (trial && !passed && (trial.error || trial.steps?.find?.(step => step?.error)?.error || "试跑结果无效，请修正后重新试跑。"));
  if (error) show("error", error);
  else if (data.saved) show("info", "已保存到自定义工作台：" + data.saved.name);
  else show("info", passed ? "草稿试跑通过 · 写入均为模拟，未启动定时任务。" : "静态预览 · 请先生成完整草稿并试跑。");
  if (trial) {
    root.hidden = false;
    const heading = root.querySelector("h2");
    if (heading) heading.textContent = passed ? "草稿试跑结果" : "草稿试跑失败";
    if (last) detail(root, "模拟操作 · " + last.button, last.ok ? last.output : last.error);
    detail(root, trial.mode === "sample" ? "样例数据试跑明细" : "试跑明细", trial.steps);
    if (passed && data.draft_id && data.manifest && !data.saved && !error && !saveAttempted) {
      const save = element("button", "", "确认保存");
      save.type = "button";
      save.onclick = async (event) => {
        if (!event.isTrusted || preview !== snapshot || saving || busy || saveAttempted) return;
        saving = saveAttempted = save.disabled = true;
        show("info", "正在保存已试跑的草稿…");
        try {
          await bridge.view.action("save", { confirmed: true });
          if (preview.data.draft_id === data.draft_id && !preview.data.saved && !preview.data.save_error)
            show("error", "未收到保存回执，请核对工作台。");
        } catch (error) {
          if (preview.data.draft_id === data.draft_id) show("error", error.message);
        } finally {
          saving = false;
        }
      };
      root.prepend(save);
    }
  }
  if (changed) {
    frame.hidden = Boolean(trial && !passed);
    render(frame.hidden ? "" : String(data.html || ""), last?.data ?? trial?.data ?? [], hostTheme(), passed);
  }
}

async function simulate(message) {
  const before = preview;
  const data = before?.data;
  if (data?.last_action?.ok === false) throw new Error(data.last_action.error || "请修正草稿后重新试跑。");
  if (!data?.draft_id || !trialPassed(data.trial) || data.saved || data.save_error || saving || saveAttempted)
    throw new Error("当前草稿不可试跑。");
  if (!data.manifest?.buttons?.some(button => button.id === message.button))
    throw new Error("按钮不在草稿清单中。");
  const args = message.args && typeof message.args === "object" && !Array.isArray(message.args) ? message.args : {};
  const save = document.getElementById("save-preview").querySelector("button");
  if (save) save.disabled = true;
  await bridge.view.action("simulate", { button: message.button, args });
  const last = preview.data.last_action;
  if (preview.data.draft_id !== data.draft_id || !(preview.revision > before.revision) || last?.button !== message.button)
    throw new Error("未收到本次模拟操作的回执。");
  if (last.ok !== true) throw new Error(last.error || "模拟操作失败。");
  if (Array.isArray(last.data)) reply({ type: "data", data: last.data });
  show("info", "模拟完成，未执行正式写入。");
  return last.output;
}

async function runButton(message) {
  if (!app) return simulate(message);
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
    return bridge.apiPost(`apps/${appId}/actions`, body);
  };
  if (button.write && !(await confirmAction(button.confirm, `${button.label}（${appId} / ${button.id}）`, args, returnFocus))) throw new Error("已取消。");
  document.getElementById("run").replaceChildren();
  document.getElementById("run").hidden = true;
  show("info", `正在执行：${button.label}`);
  let result;
  try {
    result = parseButtonResult(
      await post({ button: button.id, args, confirmed: button.write }),
    );
    if (result.kind === "workbench_flow") {
      result = await continueRun(result, {
        post,
        confirm: ({ next }) => confirmAction(next.confirm || "请确认实际写操作及参数。",
          `${next.label}（${next.app_id} / ${next.action_id}）`, next.input, returnFocus),
        onStep: renderRun,
      });
    }
  } catch (error) {
    if (mayHaveWritten) {
      uncertainActions.add(actionKey);
      showUncertain(error);
      throw new Error(`执行状态未知，待核对，请勿重试：${error.message}`);
    }
    throw error;
  }
  if (pageGeneration === generation) reply({ type: "data", data: result.data });
  if (!result.ok) throw new Error(result.error || "脚本执行失败。");
  show("", "");
  return result.output;
}

window.addEventListener("message", async (event) => {
  const message = event.data || {};
  if (event.source !== frame.contentWindow || message.channel !== CHANNEL || message.generation !== generation) return;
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
  if (message.type !== "run") return;
  if (busy) {
    reply({ type: "result", id: message.id, ok: false, error: "已有动作执行中。" });
    return;
  }
  busy = true;
  const pageGeneration = generation;
  try {
    const result = await runButton(message);
    if (pageGeneration === generation) reply({ type: "result", id: message.id, ok: true, result });
  } catch (error) {
    if (pageGeneration === generation) {
      show("error", error.message);
      reply({ type: "result", id: message.id, ok: false, error: error.message });
    }
  } finally {
    busy = false;
  }
});

async function load(appId) {
  instance = appId;
  try {
    const result = parseApp(appId, await bridge.apiGet(`apps/${appId}`));
    if (instance !== appId) return;
    app = result.app;
    show("", "");
    render(result.html, result.data, hostTheme());
  } catch (error) {
    if (instance === appId) show("error", error.message || "应用加载失败。");
  }
}

const context = await bridge.ready();
const updateTheme = () => reply({ type: "theme", theme: hostTheme() });
frame.addEventListener("load", updateTheme);
bridge.onContext(updateTheme);
if (context.view) {
  bridge.view.subscribe(displayDraft);
} else {
  bridge.onContext((next) => {
    if (next.instance && next.instance !== instance) load(next.instance);
    else if (!next.instance) show("info", "请从“新工作台”或左侧“自定义工作台”打开一个应用。");
  });
}
