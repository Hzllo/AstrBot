let navigationId = 0;

// Only the built-in workbench shell can forward a link from its nested page.
export function createWorkbenchLinkHandler() {
  const token = crypto.randomUUID?.() ||
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (byte) =>
      byte.toString(16).padStart(2, "0"),
    ).join("");
  let lastId = 0;
  return { token, open(event, frame, view, openBrowser) {
    const message = event.data;
    if (!frame || event.source !== frame.contentWindow ||
        (event.origin !== "null" && event.origin !== window.location.origin) ||
        message?.channel !== "astrbot-plugin-page" || message.kind !== "workbench:open-link" ||
        message.token !== token ||
        view.pluginName !== "haulbot_workbench" || view.pageName !== "app" ||
        message.instance !== (view.instance || null) || message.viewId !== (view.viewId || null) ||
        (!view.instance && !view.viewId) ||
        document.visibilityState !== "visible" || document.activeElement !== frame ||
        !frame.isConnected || !frame.getClientRects().length || !navigator.userActivation?.isActive ||
        !Number.isSafeInteger(message.id) || message.id <= lastId || typeof message.href !== "string") return;
    let url;
    try { url = new URL(message.href); } catch { return; }
    if (url.protocol !== "http:" && url.protocol !== "https:") return;
    lastId = message.id;
    openBrowser({ id: String(++navigationId), url: message.href });
  } };
}
