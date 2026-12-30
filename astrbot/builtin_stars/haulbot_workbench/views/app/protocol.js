// Parse plugin API results as the view receives them. The host bridge
// (PluginViewFrame) already unwraps the `{status, data}` envelope, so these
// functions get the handler's payload itself and must not unwrap again.

export function parseApp(appId, result) {
  if (!result?.app || !Array.isArray(result.app.buttons) || typeof result.html !== "string") {
    throw new Error("应用数据无效，无法显示。");
  }
  return {
    app: {
      id: appId, buttons: result.app.buttons,
      ...(result.app.workflows ? { workflows: result.app.workflows } : {}),
    },
    html: result.html,
    data: Array.isArray(result.data) ? result.data : [],
  };
}

export function parseButtonResult(result) {
  if (result?.accepted === true && typeof result.run_id === "string" && result.run_id) {
    return { kind: "background_run", ok: true, run_id: result.run_id, status: result.status || "running" };
  }
  if (result?.kind === "workbench_flow") {
    const required = ["step", "item_key", "input", "output", "error", "reason", "next"];
    if (typeof result.ok !== "boolean" || typeof result.run_id !== "string" || !result.run_id ||
        !required.every((key) => Object.hasOwn(result, key)) ||
        !["string", "number"].includes(typeof result.step) ||
        (result.item_key !== null && typeof result.item_key !== "string") ||
        !["running", "confirm", "success", "skipped", "pending"].includes(result.status) ||
        !Array.isArray(result.events) || !Array.isArray(result.items) ||
        !result.events.every((event) => event && ["running", "confirm", "success", "skipped", "pending"].includes(event.status)) ||
        !result.items.every((item) => item && typeof item.item_key === "string" &&
          ["running", "confirm", "success", "skipped", "pending"].includes(item.status)) ||
        !["success", "skipped", "pending"].every((key) => Number.isInteger(result.summary?.[key]) && result.summary[key] >= 0)) {
      throw new Error("运行结果无效，待核对，请勿重试。");
    }
    const next = result.next;
    if (next !== null && (!next || !["continue", "confirm"].includes(next.type) ||
        typeof next.cursor !== "string" || !next.cursor ||
        (next.type === "confirm" && !["app_id", "action_id", "label"].every(
          (key) => typeof next[key] === "string" && next[key],
        )) || (next.type === "confirm" && !Object.hasOwn(next, "input")))) {
      throw new Error("运行去向无效，待核对，请勿重试。");
    }
    return {
      kind: "workbench_flow", ok: result.ok,
      data: Array.isArray(result.data) ? result.data : [],
      run_id: result.run_id, step: result.step, item_key: result.item_key,
      input: result.input, status: result.status, output: result.output,
      error: result.error, reason: result.reason,
      next: next === null ? null : {
        type: next.type, cursor: next.cursor,
        app_id: next.app_id, action_id: next.action_id, label: next.label,
        confirm: next.confirm, input: next.input,
      },
      events: result.events, items: result.items, summary: result.summary,
    };
  }
  if (!result || typeof result.ok !== "boolean") {
    throw new Error("按钮执行结果无效。");
  }
  return {
    ok: result.ok,
    write_uncertain: result.write_uncertain === true,
    output: result.output ?? null,
    has_new_data: result.has_new_data ?? (result.output != null),
    error: String(result.error || ""),
    data: Array.isArray(result.data) ? result.data : [],
  };
}

// Only the trusted shell owns cursors and confirmation decisions.
export async function continueRun(first, { post, confirm, onStep }) {
  let result = first;
  const consumed = new Set();
  while (true) {
    onStep(result);
    if (result.next === null) return result;
    const { cursor, type } = result.next;
    if (consumed.has(cursor)) throw new Error("运行去向重复，待核对，请勿重试。");
    consumed.add(cursor);
    const body = { run_id: first.run_id, cursor };
    if (type === "confirm") body.confirm = await confirm(result) === true;
    const next = parseButtonResult(await post(body));
    if (next.kind !== "workbench_flow" || next.run_id !== first.run_id) throw new Error("运行标识不一致，待核对，请勿重试。");
    result = next;
  }
}
