const bridge = window.AstrBotPluginView;
const element = id => document.getElementById(id);
const t = key => bridge.t("views.browser." + key);
const address = element("address");
const frame = element("frame");
const keyboard = element("keyboard");
let page;
let navigationId;

function hintFor({ id, state, disconnected, error }, url) {
  if (disconnected) return "disconnected";
  if (!state) return error || "loading";
  if (!state.available) return "RUNTIME_MISSING";
  if (state.installing) return "installing";
  if (!state.installed) return "missing";
  if (url) return "loading";
  return id ? "start" : "address";
}

function render() {
  const { state, disconnected, error } = page;
  const url = state?.url === "about:blank" ? "" : state?.url || "";
  const active = !!url && !!state?.installed && !disconnected;
  const visible = active && frame.hasAttribute("src");
  if (document.activeElement !== address) address.value = url;
  address.disabled = element("go").disabled = disconnected || !state?.available;
  document.title = state?.title || t("title");
  for (const id of ["back", "forward", "reload"]) element(id).disabled = !active;
  element("ownership").hidden = !active;
  element("mode").hidden = element("control").hidden = !page.id;
  element("mode").textContent = t(state?.manual ? "manual" : "automatic");
  element("control").textContent = t(state?.manual ? "release" : "takeover");
  element("intro").hidden = visible;
  frame.hidden = keyboard.hidden = !visible;
  const hint = hintFor(page, url);
  element("hint").textContent = t(hint);
  element("retry").hidden = !disconnected && hint !== "ACTION_FAILED";
  element("install").hidden = disconnected || !state?.available || state.installed || state.installing;
  element("problem").hidden = !error || error === hint || disconnected;
  element("problem").textContent = error ? t(error) : "";
}

function applyState(state) {
  page.error = state.error && !["RUNTIME_MISSING", "INSTALL_FAILED"].includes(state.error)
    ? "ACTION_FAILED" : state.error;
  // A failed worker call can return only an error. Keep the last usable page.
  if (typeof state.available === "boolean") {
    page.state = state;
    if (!state.installed || !state.url || state.url === "about:blank") {
      frame.removeAttribute("src");
      keyboard.value = "";
    }
  }
  render();
}

// Preserve click, text and key ordering even when the bridge is busy.
function post(action, fields = {}) {
  const owner = page;
  if (action !== "scroll") owner.wheel = null;
  owner.pending = owner.pending.then(async () => {
    if (owner !== page) return;
    if (owner.wheel === fields) owner.wheel = null;
    try {
      const state = await bridge.apiPost("action", { session_id: owner.id, action, ...fields });
      if (owner === page) applyState(state);
    } catch {
      if (owner === page) applyState({ error: action === "install" ? "INSTALL_FAILED" : "ACTION_FAILED" });
    }
  });
}

function disconnect() {
  if (page?.subscription) void bridge.unsubscribeSSE(page.subscription);
  page = null;
  frame.removeAttribute("src");
  keyboard.value = address.value = "";
}

async function connect(id) {
  disconnect();
  const owner = { id, pending: Promise.resolve(), disconnected: false };
  page = owner;
  function lost() {
    if (owner !== page) return;
    owner.disconnected = true;
    render();
  }
  try {
    const subscription = await bridge.subscribeSSE("stream", {
      onMessage({ parsed }) {
        if (owner !== page) return;
        if (parsed.type === "state") applyState(parsed);
        if (parsed.type === "frame") {
          frame.src = "data:image/jpeg;base64," + parsed.data;
          if (frame.hidden) render();
        }
      },
      onError: lost,
      onClose: lost,
    }, { session_id: id });
    if (owner === page) owner.subscription = subscription;
    else await bridge.unsubscribeSSE(subscription);
  } catch {
    lost();
  }
}

function navigate(url) {
  address.blur();
  address.value = url;
  post("goto", { url });
}
element("navigation").onsubmit = event => {
  event.preventDefault();
  const url = address.value.trim();
  if (url) navigate(/^[a-z][a-z\d+.-]*:/i.test(url) ? url : "https://" + url);
};
for (const action of ["back", "forward", "reload", "close"]) element(action).onclick = () => post(action);
element("install").onclick = () => {
  element("install").hidden = true;
  post("install");
};
element("control").onclick = () => post(page.state.manual ? "release" : "takeover");
element("retry").onclick = () => {
  void connect(page.id);
  render();
};

function point(event) {
  const { left, top, width, height } = frame.getBoundingClientRect();
  const clamp = n => Math.min(1, Math.max(0, n));
  return { x: clamp((event.clientX - left) / width), y: clamp((event.clientY - top) / height) };
}
frame.onclick = event => {
  // Place the input method's candidate window close to the clicked field.
  keyboard.style.left = "clamp(0px, " + event.clientX + "px, 100vw - 12rem)";
  keyboard.style.top = "clamp(0px, " + (event.clientY + 8) + "px, 100vh - 2rem)";
  keyboard.focus({ preventScroll: true });
  post("click", point(event));
};
frame.onwheel = event => {
  event.preventDefault();
  const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? frame.naturalHeight : 1;
  if (!page.wheel) {
    page.wheel = { ...point(event), dx: 0, dy: 0 };
    post("scroll", page.wheel);
  }
  page.wheel.dx += event.deltaX * unit;
  page.wheel.dy += event.deltaY * unit;
};

function commitText() {
  if (keyboard.value) post("insert", { text: keyboard.value });
  keyboard.value = "";
}
keyboard.oncompositionstart = () => { keyboard.className = "composing"; };
keyboard.oncompositionend = () => {
  keyboard.className = "";
  commitText();
};
keyboard.oninput = event => { if (!event.isComposing) commitText(); };
const specialKeys = new Set(["Enter", "Tab", "Escape", "Backspace", "Delete", "Home", "End",
  "ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight", "PageUp", "PageDown"]);
keyboard.onkeydown = event => {
  if (event.isComposing || event.keyCode === 229) return;
  let key = event.key;
  if ((event.ctrlKey || event.metaKey) && key.toLowerCase() === "a") key = "ControlOrMeta+a";
  else if (!specialKeys.has(key)) return;
  else if (event.shiftKey) key = "Shift+" + key;
  event.preventDefault();
  post("press", { key });
  if (key === "Escape") address.focus();
};

await bridge.ready();
const off = bridge.onContext(({ sessionId, locale, browserNavigation, view }) => {
  document.documentElement.lang = locale;
  if (view) {
    disconnect();
    element("navigation").hidden = element("ownership").hidden = element("problem").hidden = true;
    element("retry").hidden = element("install").hidden = frame.hidden = keyboard.hidden = true;
    element("intro").hidden = false;
    element("hint").textContent = t("workbenchOnly");
    return;
  }
  // The bridge sends theme metadata before the host identifies the chat or standalone view.
  if (sessionId === undefined) return;
  element("navigation").hidden = false;
  for (const id of ["back", "forward", "reload", "go", "keyboard"]) {
    element(id).ariaLabel = element(id).title = t(id);
  }
  address.ariaLabel = address.placeholder = t("address");
  for (const id of ["install", "close", "retry"]) element(id).textContent = t(id);
  const id = sessionId || "";
  if (page?.id !== id) void connect(id);
  render();
  if (browserNavigation?.id && browserNavigation.id !== navigationId) {
    navigationId = browserNavigation.id;
    navigate(browserNavigation.url);
  }
});
window.addEventListener("pagehide", () => {
  off();
  disconnect();
});
