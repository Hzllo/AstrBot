import type { InboxItemView } from "@/api/v1";
import type { useModuleI18n } from "@/i18n/composables";

type Translate = ReturnType<typeof useModuleI18n>["tm"];

function previewObject(content: string): Record<string, unknown> {
  try {
    const value = JSON.parse(content);
    if (value && typeof value === "object" && !Array.isArray(value)) return value;
  } catch { /* Long previews may be truncated. */ }
  return {};
}

const operations: Record<string, string> = {
  astrbot_file_read_tool: "readFile",
  astrbot_file_write_tool: "writeFile",
  astrbot_file_edit_tool: "writeFile",
  astrbot_grep_tool: "searchFiles",
  astrbot_upload_file: "uploadFile",
  astrbot_download_file: "downloadFile",
  astrbot_execute_python: "runCode",
  astrbot_execute_ipython: "runCode",
  astrbot_execute_shell: "runCode",
  astrbot_shell_session: "runCode",
  feishu_read_messages: "readMessages",
  feishu_reply_rule: "replyRules",
  feishu_search_targets: "searchContacts",
  feishu_cli: "feishu",
  workbench_preview_app: "previewApp",
  workbench_save_app: "saveApp",
  workbench_run_app_script: "runApp",
};

export function operationTitle(name: string, label: (key: string) => string) {
  if (["send_message", "feishu_send_message", "send_message_to_user"].includes(name)) {
    return label("sendMessage");
  }
  const key = Object.prototype.hasOwnProperty.call(operations, name) ? operations[name]
    : name.startsWith("web_search_") ? "webSearch"
    : name.startsWith("builtin__haulbot_tms__") ? "tms" : "other";
  return label(`business.${key}`);
}

export function inboxPresentation(item: InboxItemView, tm: Translate) {
  const fields: { label: string; value: string }[] = [];
  if (item.kind !== "approval") return { title: item.title, fields, text: item.content };

  const name = item.title;
  const pending = item.status === "needs_you";
  const label = (key: string) => tm(`attention.business.${key}`);
  function add(key: string, value: unknown) {
    if ((typeof value === "string" && value.trim()) || typeof value === "number") {
      fields.push({ label: label(key), value: String(value) });
    }
  }

  // Outgoing text may itself be JSON. Never hide the actual message as tool arguments.
  if (item.target || (!pending && ["send_message", "feishu_send_message", "send_message_to_user"].includes(name))) {
    return { title: tm("attention.sendMessage"), fields, text: item.content };
  }

  const args = item.content ? previewObject(item.content) : {};
  let title: string;
  let more = false;
  if (name === "builtin__haulbot_tms__order_sheet_search" || name === "builtin__haulbot_tms__order_appointment_orders_search") {
    const body = args.body && typeof args.body === "object" && !Array.isArray(args.body)
      ? args.body as Record<string, unknown> : args;
    const unbooked = body.appointmentStatus === "PENDING";
    title = label(unbooked ? "pendingOrders" : "orders");
    const start = body.pickupLocalDateStart;
    const end = body.pickupLocalDateEnd;
    if (start && start === end) add("pickupDate", start);
    else {
      add("pickupFrom", start);
      add("pickupTo", end);
    }
    add("appointment", unbooked ? label("pending") : body.appointmentStatus);
    add("warehouse", body.warehouseName);
    add("page", body.pageNo);
    add("pageSize", body.pageSize);
    const shown = ["pickupLocalDateStart", "pickupLocalDateEnd", "appointmentStatus", "warehouseName", "pageNo", "pageSize"];
    more = Object.keys(body).some(key => !shown.includes(key))
      || (body !== args && Object.keys(args).some(key => key !== "body"));
  } else if (name === "future_task") {
    const action = typeof args.action === "string" ? args.action.trim().toLowerCase() : "";
    title = label(action === "create" ? "schedule" : action === "edit" ? "editSchedule"
      : action === "delete" ? "deleteSchedule" : "manageSchedule");
    add("taskName", action === "delete" ? args.job_id : args.name || args.job_id);
    if (typeof args.run_at === "string") {
      // Keep the requested clock time and offset even when the browser is in another zone.
      add("runAt", args.run_at.replace(/(\d)T(\d)/, "$1 $2").replace(/([+-]\d\d:\d\d)$/, " UTC$1"));
    }
    add("note", args.note);
    more = !!args.cron_expression;
  } else {
    title = operationTitle(name, key => tm(`attention.${key}`));
    if (Object.prototype.hasOwnProperty.call(operations, name)) {
      add("path", args.path);
      add("script", args.script);
    } else if (name.startsWith("web_search_")) {
      add("query", args.query);
    } else if (item.operation_label) title = item.operation_label;
  }

  const text = pending && !fields.length ? label("review") : more ? label("more") : "";
  return { title, fields, text };
}
