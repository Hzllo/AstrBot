// Parse plugin API results as the view receives them. The host bridge
// (PluginViewFrame) already unwraps the `{status, data}` envelope, so these
// functions get the handler's payload itself and must not unwrap again.

export function parseApp(appId, result) {
  if (!result?.app || !Array.isArray(result.app.buttons) || typeof result.html !== "string") {
    throw new Error("应用数据无效，无法显示。");
  }
  return {
    app: { id: appId, buttons: result.app.buttons },
    html: result.html,
    data: Array.isArray(result.data) ? result.data : [],
  };
}

export function parseButtonResult(result) {
  if (!result || typeof result.ok !== "boolean") {
    throw new Error("按钮执行结果无效。");
  }
  return {
    ok: result.ok,
    output: result.output ?? null,
    error: String(result.error || ""),
    data: Array.isArray(result.data) ? result.data : [],
  };
}
