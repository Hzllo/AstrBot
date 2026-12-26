const bridge = window.AstrBotPluginView;
const el = (id) => document.getElementById(id);
const text = (key) => bridge.t("views.settings." + key, "");
let state;
let busy = false;
let mode = "loading";
let message = "";
let failed = false;

function render() {
  document.documentElement.lang = bridge.getLocale();
  document.title = text("heading");
  document.querySelectorAll("[data-text]").forEach((node) => {
    node.textContent = text(node.dataset.text);
  });
  const ready = Boolean(state?.account);
  const pending = state?.removePending;
  el("status").dataset.ready = String(ready && !state.blocked);
  el("status").textContent = text(!state ? mode : pending ? "pending" : state.blocked ? "blocked" : ready ? "ready" : "empty");
  el("mask").textContent = state?.account || text("pending");
  el("binding").hidden = mode !== "bound";
  el("replace").hidden = pending;
  el("form").hidden = mode !== "edit";
  el("confirmation").hidden = mode !== "confirm";
  el("retry").hidden = mode !== "unavailable";
  el("cancel").hidden = el("warning").hidden = !ready;
  const notice = message || state?.blocked;
  el("message").textContent = notice ? text(notice) || text("unavailable") : "";
  el("message").dataset.error = String(failed || Boolean(state?.blocked));
  document.querySelectorAll("button,input").forEach((control) => {
    control.disabled = busy;
  });
  el("save").disabled = busy || !el("account").value.trim() || !el("password").value.trim();
}

function change(next, focus) {
  mode = next;
  message = "";
  failed = false;
  el("form").reset();
  render();
  if (focus) el(focus).focus();
}

async function load(operation = "status") {
  if (busy) return;
  busy = true;
  failed = false;
  message = operation === "configure" ? "checking" : "";
  render();
  try {
    if (operation === "status") {
      state = await bridge.apiGet("status");
    } else {
      const payload = { revision: state.revision };
      if (operation === "configure") {
        payload.account = el("account").value.trim();
        payload.password = el("password").value;
      }
      el("password").value = "";
      state = await bridge.apiPost(operation, payload);
    }
    if (!state?.revision) throw new Error("unavailable");
    change(state.account || state.removePending ? "bound" : "edit");
    message = operation === "configure" ? "saved" : operation === "clear" ? "cleared" : "";
  } catch (error) {
    failed = true;
    message = error.message || "unavailable";
    el("password").value = "";
    try {
      if (operation === "status") throw error;
      state = await bridge.apiGet("status");
      mode = state.account || state.removePending ? "bound" : "edit";
    } catch {
      state = null;
      mode = "unavailable";
      el("form").reset();
    }
  } finally {
    busy = false;
    render();
  }
}

el("replace").onclick = () => change("edit", "account");
el("cancel").onclick = () => change("bound", "replace");
el("clear").onclick = () => change("confirm", "back");
el("back").onclick = () => change("bound", "clear");
el("remove").onclick = () => load("clear");
el("retry").onclick = () => load();
el("form").oninput = render;
el("form").onsubmit = (event) => {
  event.preventDefault();
  if (!el("save").disabled) load("configure");
};
await bridge.ready();
bridge.onContext(render);
await load();
