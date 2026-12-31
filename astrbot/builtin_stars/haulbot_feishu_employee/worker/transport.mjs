import {
  chmod,
  copyFile,
  lstat,
  mkdir,
  stat,
  rm,
  realpath,
  readFile,
} from "node:fs/promises";
import {
  basename,
  extname,
  isAbsolute,
  join,
  relative,
  resolve,
  sep,
} from "node:path";
import { createHash, randomUUID } from "node:crypto";
import {
  runBufferedProcess,
  terminateAllBufferedProcesses,
} from "./process-runner.mjs";
import { TransportState } from "./transport-state.mjs";
import {
  comparePollingItems,
  messageTime,
  toLarkSearchIso,
  pollFailureDelayMs,
} from "./polling.mjs";
import { planPollWindow } from "./reliability.mjs";
import {
  activateHumanTakeover,
  humanTakeoverStatus,
  evaluateHumanTakeover,
  takeoverReplaysHeldMessages,
} from "./human-takeover.mjs";
import { SerialKeyQueue } from "./serial-key-queue.mjs";
import {
  initializationIdentity,
  collectInitializationPage,
  initializationFailure,
} from "./initialization.mjs";

export const REQUIRED_SCOPES = [
  "offline_access",
  "search:message",
  "im:message",
  "im:message.send_as_user",
  "im:message.p2p_msg:get_as_user",
  "im:message.group_msg:get_as_user",
  "im:resource",
  "im:chat:read",
  "contact:user:search",
];

function fail(code, message) {
  return Object.assign(new Error(message), { code, safe: true });
}

// Exactly one group chat or contact, as CLI target flags.
function toolTarget({ chat_id: chat, user_id: user }) {
  if (chat && !user && /^oc_[\w-]+$/.test(chat)) return ["--chat-id", chat];
  if (user && !chat && /^ou_[\w-]+$/.test(user)) return ["--user-id", user];
  throw fail("INVALID_TARGET", "Choose exactly one group or contact");
}
// Diagnostic summary of a CLI error envelope: structured enums, the Feishu
// numeric code and log ID, plus a truncated server message with IDs, contacts
// and token-like strings removed. CLI-local messages may echo arguments such as
// message text, so only API (server) messages are kept.
export function cliFailureSummary(output) {
  let error;
  try {
    error = JSON.parse(/\{[\s\S]*\}/.exec(String(output))?.[0] ?? "").error;
  } catch {
    return "";
  }
  if (!error || typeof error !== "object") return "";
  const parts = [];
  const kind = [error.type, error.subtype]
    .filter((v) => /^[\w.-]{1,40}$/.test(v ?? ""))
    .join("/");
  if (kind) parts.push(kind);
  if (Number.isInteger(error.code)) parts.push(`code ${error.code}`);
  if (/^--[\w-]{1,40}$/.test(error.param ?? "")) parts.push(error.param);
  if (/^\w{1,64}$/.test(error.log_id ?? "")) parts.push(`log_id ${error.log_id}`);
  if (error.type === "api" && typeof error.message === "string") {
    const message = error.message
      .replace(/\S+@\S+/g, "<redacted>")
      .replace(/\b(?:o[a-z]|cli)_[\w*-]{4,}/gi, "<id>")
      .replace(/[\w.+/=-]{24,}/g, "<redacted>")
      .replace(/\+?\d[\d -]{6,}\d/g, "<redacted>")
      .slice(0, 120);
    if (message) parts.push(message);
  }
  return parts.join(", ");
}
function withSummary(message, output) {
  const summary = cliFailureSummary(output);
  return summary ? `${message} (${summary})` : message;
}
function errorMessage(error) {
  return error.safe === true ? error.message : "Feishu worker operation failed";
}

export function redactCliOutput(value) {
  return String(value || "")
    .replace(/("(?:authorization|proxy[-_]authorization|cookie|set[-_]cookie|(?:access|refresh|app_access|tenant_access|user_access)[_-]?token|app[_-]?secret|client[_-]?secret|password|credential|secret)"\s*:\s*)"(?:[^"\\]|\\.)*"/gi, '$1"<redacted>"')
    .replace(/(\b(?:authorization|proxy-authorization|cookie|set-cookie|(?:access|refresh|app_access|tenant_access|user_access)[_-]?token|app[_-]?secret|client[_-]?secret|password|credential|secret)\s*[:=]\s*)(?:"(?:[^"\\]|\\.)*"|'[^']*'|[^\r\n,;}]+)/gi, "$1<redacted>")
    .replace(/\bBearer\s+[\w.+/=-]+/gi, "Bearer <redacted>")
    .replace(/\b(?:u|t|a)-[\w-]{16,}/g, "<redacted>");
}

function validateRoutes(routes) {
  if (!Array.isArray(routes) || routes.length > 100)
    throw fail("INVALID_CONFIG", "At most 100 employee bot routes are allowed");
  const owners = new Set();
  const targets = new Set();
  const normalized = routes.map((route) => {
    if (
      !route ||
      typeof route.bot_id !== "string" ||
      !route.bot_id.trim() ||
      route.bot_id.length > 128 ||
      /[:!\x00-\x1f\x7f]/.test(route.bot_id) ||
      owners.has(route.bot_id)
    )
      throw fail(
        "INVALID_CONFIG",
        "Each employee bot must have a unique valid ID",
      );
    owners.add(route.bot_id);
    const reply_mode = route.reply_mode ?? "smart";
    if (!["smart", "off", "auto"].includes(reply_mode))
      throw fail("INVALID_CONFIG", "Invalid employee reply mode");
    const reply_delay_seconds = route.reply_delay_seconds ?? 0;
    if (
      !Number.isSafeInteger(reply_delay_seconds) ||
      reply_delay_seconds < 0
    )
      throw fail("INVALID_CONFIG", "Reply delay must be a non-negative number of seconds");
    const result = { bot_id: route.bot_id, reply_mode, reply_delay_seconds };
    for (const [field, prefix] of [
      ["group_chat_ids", "oc_"],
      ["private_user_ids", "ou_"],
    ]) {
      if (
        !Array.isArray(route[field]) ||
        route[field].length > 200 ||
        route[field].some(
          (id) =>
            typeof id !== "string" ||
            !new RegExp(`^${prefix}[\\w-]+$`).test(id),
        )
      )
        throw fail(
          "INVALID_CONFIG",
          "Select valid employee groups and private contacts",
        );
      result[field] = [...route[field]];
      for (const id of result[field]) {
        if (targets.has(id))
          throw fail(
            "INVALID_CONFIG",
            "A group or private contact can belong to only one employee bot",
          );
        targets.add(id);
      }
    }
    if (!result.group_chat_ids.length && !result.private_user_ids.length)
      throw fail(
        "INVALID_CONFIG",
        "Choose at least one target for each enabled employee bot",
      );
    const { unmentioned_group_ids = [] } = route;
    if (
      !Array.isArray(unmentioned_group_ids) ||
      unmentioned_group_ids.length > result.group_chat_ids.length ||
      new Set(unmentioned_group_ids).size !== unmentioned_group_ids.length ||
      unmentioned_group_ids.some(id => reply_mode !== "smart" || !result.group_chat_ids.includes(id))
    )
      throw fail("INVALID_CONFIG", "Only assigned smart groups can receive unmentioned messages");
    result.unmentioned_group_ids = [...unmentioned_group_ids];
    return result;
  });
  if (targets.size > 200)
    throw fail(
      "INVALID_CONFIG",
      "At most 200 employee groups and private contacts are allowed",
    );
  return normalized;
}

export class FeishuWorker {
  constructor(notify, runner = runBufferedProcess) {
    this.notify = notify;
    this.runner = runner;
    this.bindingVersion = randomUUID();
    this.currentStatus = "unauthorized";
    this.account = null;
    this.scope = [];
    this.missingScopes = [];
    this.lastError = null;
    this.config = null;
    this.appReady = false;
    this.initializingApp = false;
    this.running = false;
    this.generation = 0;
    this.timer = null;
    this.quietTimers = new Map();
    this.inflight = new Map();
    this.readQueue = new SerialKeyQueue();
    this.pollDelays = new Map();
    this.sendQueue = new SerialKeyQueue();
    this.sending = new Set();
  }

  status() {
    return {
      status: this.currentStatus,
      app_ready: this.appReady,
      account: this.account,
      scope: this.scope,
      missing_scopes: this.missingScopes,
      last_error: this.lastError,
    };
  }

  bindingStatus() {
    const binding = this.state?.get("binding");
    if (!this.appReady || !this.account || !this.config?.app_id ||
        !binding?.tenant_key || binding.open_id !== this.account.open_id ||
        binding.tenant_key !== this.account.tenant_key) return null;
    return { open_id: binding.open_id, tenant_key: binding.tenant_key,
      app_id: this.config.app_id, version: this.bindingVersion };
  }

  async directCli(params) {
    if (!params || typeof params !== "object" || Array.isArray(params) ||
        Object.keys(params).some((key) => !["argv", "stdin"].includes(key)) ||
        !Array.isArray(params.argv) || !params.argv.length || params.argv.length > 200 ||
        params.argv.some((arg) => typeof arg !== "string" || arg.includes("\0")) ||
        (params.stdin !== undefined && (typeof params.stdin !== "string" || params.stdin.includes("\0"))) ||
        Buffer.byteLength(JSON.stringify(params)) > 1000000)
      throw fail("INVALID_ARGUMENTS", "Provide a bounded CLI argument array and optional text stdin");
    const { argv, stdin } = structuredClone(params);
    // The official CLI falls back to sending a remote URL as text on upload failure.
    if (argv.includes("im") && argv.some(arg => /^--(?:image|file|video|audio|video-cover|markdown|content)(?:=|$)/.test(arg)) &&
        argv.some(arg => ["+messages-send", "+messages-reply", "+messages-edit"].includes(arg)))
      throw fail("INVALID_SEND", "Use the verified message tool for media instead of direct CLI upload");
    for (let i = 0; i < argv.length; i += 1) {
      if (argv[i] === "--" || /^--profile(?:=|$)/.test(argv[i]) ||
          argv[i] === "--as" && argv[i + 1] !== "user" ||
          argv[i].startsWith("--as=") && argv[i] !== "--as=user")
        throw fail("IDENTITY_MISMATCH", "Use this employee's fixed private CLI profile and user identity");
    }
    if (this.authTask || this.authStarting)
      throw fail("BUSY", "Wait for employee authorization before using the CLI");
    const version = this.bindingVersion, config = this.config;
    const assertCurrent = () => {
      if (version !== this.bindingVersion || config !== this.config || !this.bindingStatus())
        throw fail("ACCOUNT_CHANGED", "The employee session changed; do not replay the operation automatically");
    };
    await this.checkAccount({ requireScopes: false });
    assertCurrent();
    if (!["help", "schema", "skills", "--help", "-h", "--version"].includes(argv[0]))
      argv.push("--as", "user");
    const data = await this.cli(argv, { input: stdin, passthrough: true });
    assertCurrent();
    return { data };
  }

  toolFailure(detail, processCode) {
    const kind = initializationFailure(detail, processCode);
    if (kind === "SOURCE_UNAVAILABLE" || /permission[ _-]denied/i.test(detail))
      return fail("RESOURCE_DENIED", "Employee resource access denied");
    if (kind === "AUTH_REQUIRED" || /9999166\d/.test(detail)) {
      this.currentStatus = "unauthorized";
      this.running = false;
      return fail("AUTH_REQUIRED", "Employee authorization is unavailable");
    }
    return fail(processCode || "CLI_FAILED", "Employee CLI command failed");
  }

  async cli(
    args,
    {
      input,
      user = false,
      timeoutMs = 45000,
      initialization = false,
      // Best-effort reads: a failure must not mark the employee unauthorized.
      keepStatus = false,
      tool = false,
      raw = false,
      passthrough = false,
    } = {},
  ) {
    if (!this.config)
      throw fail("NOT_CONFIGURED", "Configure the employee instance first");
    const env = Object.fromEntries(
      Object.entries(process.env).filter(
        ([key]) => !/^(LARK|FEISHU|OPENCLAW|HERMES)/i.test(key),
      ),
    );
    Object.assign(env, {
      LARKSUITE_CLI_CONFIG_DIR: join(this.config.data_dir, "cli"),
      LARKSUITE_CLI_NO_UPDATE_NOTIFIER: "1",
      LARKSUITE_CLI_NO_SKILLS_NOTIFIER: "1",
    });
    let stdout, stderr;
    try {
      ({ stdout, stderr } = await this.runner(
        this.config.cli_path,
        [`--profile=${this.config.profile}`, ...args],
        {
          cwd: this.config.data_dir,
          env,
          input,
          timeoutMs,
          maxStdoutBytes: 8 * 1024 * 1024,
          maxStderrBytes: 1024 * 1024,
        },
      ));
    } catch (error) {
      // CLI output may contain account data or secrets; expose only a category.
      const detail = `${error.stderr || ""} ${error.stdout || ""}`;
      if (user && !tool && error.code === "PROCESS_EXIT" && args.includes("--idempotency-key")) {
        let envelope;
        try { envelope = JSON.parse(detail.trim()); } catch {}
        if (envelope?.ok === false && envelope.error?.code === 99991400)
          throw fail("RATE_LIMITED", "Feishu explicitly rejected the request due to rate limiting");
      }
      if (passthrough) {
        if (error.code === "PROCESS_EXIT" && Number.isInteger(error.exitCode))
          return { stdout: redactCliOutput(error.stdout), stderr: redactCliOutput(error.stderr), exit_code: error.exitCode };
        throw fail(error.code || "CLI_FAILED", "The CLI did not provide a complete process result");
      }
      if (tool) throw this.toolFailure(detail, error.code);
      if (
        initialization &&
        initializationFailure(detail, error.code) !== "AUTH_REQUIRED"
      ) {
        throw fail(
          initializationFailure(detail, error.code),
          "Initialization source could not be read",
        );
      }
      if (
        !keepStatus &&
        /unauthori[sz]ed|token.*expir|not.*logged|invalid.*token|missing.*scope|permission.*denied|230027|9999166\d|access_denied/i.test(
          detail,
        )
      ) {
        this.currentStatus = "unauthorized";
        this.running = false;
        throw fail(
          "AUTH_REQUIRED",
          "Employee authorization or permissions are unavailable",
        );
      }
      throw fail(
        error.code || "CLI_FAILED",
        withSummary("Feishu CLI command failed", error.stderr || error.stdout),
      );
    }
    if (passthrough) return { stdout: redactCliOutput(stdout), stderr: redactCliOutput(stderr), exit_code: 0 };
    if (raw) return stdout;
    let result;
    try {
      result = JSON.parse(stdout);
    } catch {
      throw fail("CLI_INVALID_JSON", "Feishu CLI returned invalid JSON");
    }
    if (result.ok === false) {
      const detail = JSON.stringify(result.error || {});
      if (tool) throw this.toolFailure(detail);
      const code = initialization ? initializationFailure(detail) : "CLI_FAILED";
      if (code === "AUTH_REQUIRED" && !keepStatus) {
        this.currentStatus = "unauthorized";
        this.running = false;
      }
      throw fail(
        code,
        withSummary("Feishu CLI rejected the request", stdout),
      );
    }
    if (user && (result.ok !== true || result.identity !== "user")) {
      throw fail(
        "IDENTITY_MISMATCH",
        "Feishu CLI did not confirm employee identity",
      );
    }
    return result;
  }

  async configure(params) {
    if (
      this.currentStatus === "running" ||
      this.currentStatus === "authorizing" ||
      this.initializingApp
    )
      throw fail("BUSY", "Stop the instance before configuring it");
    if (
      !isAbsolute(params.cli_path || "") ||
      !isAbsolute(params.data_dir || "")
    )
      throw fail("INVALID_CONFIG", "Runtime and data paths must be absolute");
    if (!/^[\w-]{1,64}$/.test(params.profile || ""))
      throw fail("INVALID_CONFIG", "A private CLI profile is required");
    const routes = validateRoutes(params.routes ?? []);
    if (!(await stat(params.cli_path)).isFile())
      throw fail("INVALID_CONFIG", "CLI path must be a file");
    await mkdir(params.data_dir, { recursive: true, mode: 0o700 });
    const configuration = {
      cli_path: params.cli_path,
      data_dir: params.data_dir,
      profile: params.profile,
      routes,
      poll_interval_ms: params.poll_interval_ms ?? 30000,
    };
    if (
      !Number.isInteger(configuration.poll_interval_ms) ||
      configuration.poll_interval_ms < 30 ||
      configuration.poll_interval_ms > 60000
    )
      throw fail("INVALID_CONFIG", "Polling interval is invalid");
    this.bindingVersion = randomUUID();
    this.state?.close();
    this.state = new TransportState(join(params.data_dir, "transport.sqlite"));
    this.config = configuration;
    this.pollDelays.clear();
    this.configureRoutes({ routes });
    await this.loadApplication();
    this.currentStatus = "unauthorized";
    this.account = null;
    this.scope = [];
    this.missingScopes = [];
    this.lastError = null;
    return this.status();
  }

  configureRoutes(params) {
    if (!this.config)
      throw fail("NOT_CONFIGURED", "Configure the employee account first");
    const routes = validateRoutes(params.routes);
    const previous = this.state.get("route_activations", {});
    const activations = {};
    for (const route of routes) {
      for (const id of [...route.group_chat_ids, ...route.private_user_ids]) {
        activations[id] =
          previous[id]?.bot_id === route.bot_id && previous[id].reply_mode === route.reply_mode
            ? { ...previous[id], reply_delay_seconds: route.reply_delay_seconds }
            : {
                bot_id: route.bot_id,
                reply_mode: route.reply_mode,
                reply_delay_seconds: route.reply_delay_seconds,
                activated_at: Date.now(),
              };
        // Opting in must not replay old chatter or reset the existing mention cursor.
        if (route.unmentioned_group_ids.includes(id)) activations[id].unmentioned_at ??= Date.now();
        else delete activations[id].unmentioned_at;
      }
    }
    this.state.configureRoutes(activations, (message) =>
      this.owns(message, activations) && this.acceptsGroupMessage(message, activations),
    );
    for (const key of this.pollDelays.keys())
      if (key && activations[key]?.activated_at !== this.routeActivations?.[key]?.activated_at)
        this.pollDelays.delete(key);
    this.config.routes = routes;
    this.routeActivations = activations;
    for (const [key, id] of this.inflight)
      if (this.state.inboundStatus(id) !== "dispatched")
        this.inflight.delete(key);
    for (const timer of this.quietTimers.values()) clearTimeout(timer);
    this.quietTimers.clear();
    this.drain();
    return this.status();
  }

  async loadApplication() {
    this.appReady = false;
    this.config.app_id = null;
    const profile = this.state.get("configured_profile");
    if (profile && profile !== this.config.profile)
      throw fail(
        "ACCOUNT_CHANGED",
        "This instance's CLI profile cannot be changed",
      );
    let stored;
    try {
      stored = JSON.parse(
        await readFile(
          join(this.config.data_dir, "cli", "config.json"),
          "utf8",
        ),
      );
    } catch (error) {
      if (error.code === "ENOENT") return;
      throw fail(
        "INVALID_CONFIG",
        "The private application configuration could not be loaded",
      );
    }
    const app = stored.apps?.find((item) => item.name === this.config.profile);
    if (!app) return;
    if (!/^cli_[a-f\d]{16}$/i.test(app.appId || "") || !app.appSecret)
      throw fail(
        "INVALID_CONFIG",
        "The private application configuration is incomplete",
      );
    const configuredApp = this.state.get("configured_app_id");
    if (configuredApp && configuredApp !== app.appId)
      throw fail(
        "ACCOUNT_CHANGED",
        "This instance's application identity changed",
      );
    this.state.set("configured_app_id", app.appId);
    this.state.set("configured_profile", this.config.profile);
    this.config.app_id = app.appId;
    this.appReady = true;
  }

  async configureApp(params) {
    if (!this.config)
      throw fail("NOT_CONFIGURED", "Configure the employee instance first");
    if (this.running || this.authTask || this.initializingApp)
      throw fail(
        "BUSY",
        "Stop the instance before configuring its application",
      );
    if (
      !/^cli_[a-f\d]{16}$/i.test(params.app_id || "") ||
      typeof params.app_secret !== "string" ||
      !params.app_secret.trim() ||
      params.app_secret.length > 4096 ||
      /[\r\n]/.test(params.app_secret)
    )
      throw fail(
        "INVALID_CONFIG",
        "Valid application QR credentials are required",
      );
    const configuredApp = this.state.get("configured_app_id");
    const replace = params.replace === true;
    if (configuredApp && configuredApp !== params.app_id && !replace)
      throw fail(
        "ACCOUNT_CHANGED",
        "This instance already has a configured App ID; use its existing application",
      );
    if (configuredApp && configuredApp !== params.app_id) {
      // Explicit reconnect is the only supported application identity replacement.
      this.state.set("configured_app_id", null);
    }
    this.bindingVersion = randomUUID();
    this.initializingApp = true;
    try {
      // Initialization saves the profile before its network probe can fail.
      await this.cli(
        [
          "config",
          "init",
          "--app-id",
          params.app_id,
          "--app-secret-stdin",
          "--brand",
          "feishu",
          "--name",
          this.config.profile,
        ],
        { input: `${params.app_secret}\n` },
      ).finally(() => this.loadApplication());
      if (!this.appReady || this.config.app_id !== params.app_id)
        throw fail(
          "INVALID_CONFIG",
          "Application setup did not save its private profile",
        );
      this.currentStatus = "unauthorized";
      this.account = null;
      this.scope = [];
      this.missingScopes = [];
      this.lastError = null;
      return this.status();
    } finally {
      this.initializingApp = false;
    }
  }

  async checkAccount({ requireScopes = true } = {}) {
    if (!this.appReady) return this.status();
    const status = await this.cli(["auth", "status", "--json"]);
    const user = status.identities?.user;
    if (status.appId !== this.config.app_id || user?.available !== true) {
      this.bindingVersion = randomUUID();
      this.currentStatus = "unauthorized";
      this.account = null;
      this.scope = [];
      this.missingScopes = [];
      this.running = false;
      this.lastError = "Employee authorization is unavailable";
      this.notify("status", this.status());
      return this.status();
    }
    const result = await this.cli(
      [
        "api",
        "GET",
        "/open-apis/authen/v1/user_info",
        "--as",
        "user",
        "--format",
        "json",
      ],
      { user: true },
    );
    const data = result.data;
    if (
      !/^ou_[\w-]+$/.test(data?.open_id || "") ||
      !/^[\w-]{1,128}$/.test(data?.tenant_key || "") ||
      data.open_id !== user.openId
    ) {
      this.bindingVersion = randomUUID();
      this.running = false;
      this.currentStatus = "error";
      this.account = null;
      throw fail(
        "IDENTITY_MISMATCH",
        "Employee identity could not be verified",
      );
    }
    this.scope = String(user.scope || "")
      .split(/\s+/)
      .filter(Boolean);
    this.missingScopes = REQUIRED_SCOPES.filter(
      (scope) => !this.scope.includes(scope),
    );
    const account = {
      open_id: data.open_id,
      tenant_key: data.tenant_key,
      name: String(data.name || "").slice(0, 200),
    };
    const binding = this.state.get("binding");
    if (
      binding &&
      (binding.open_id !== data.open_id ||
        binding.tenant_key !== data.tenant_key)
    ) {
      this.bindingVersion = randomUUID();
      this.running = false;
      this.currentStatus = "error";
      this.account = null;
      throw fail(
        "ACCOUNT_CHANGED",
        "The authorized employee or organization changed; use the account already linked to this installation",
      );
    }
    this.account = account;
    this.state.set("binding", this.account);
    if (this.missingScopes.length) {
      // Checking one tool's identity must not shut down an active listener.
      if (!requireScopes && this.running) return this.status();
      this.running = false;
      this.currentStatus = "unauthorized";
      this.lastError = `Required employee permissions have not been granted: ${this.missingScopes.join(
        ", ",
      )}`;
      if (requireScopes) throw fail("MISSING_SCOPE", this.lastError);
      return this.status();
    }
    if (this.currentStatus !== "running" && this.currentStatus !== "stopped")
      this.currentStatus = "authorized";
    this.lastError = this.state.uncertain()
      ? "Previous processing or delivery is uncertain; manual review is required"
      : null;
    return this.status();
  }

  routeFor(message, activations = this.routeActivations) {
    const id =
      message.chat_type === "group"
        ? message.chat_id
        : message.chat_type === "p2p"
        ? message.peer_id
        : "";
    return activations?.[id] || null;
  }

  owns(message, activations) {
    const route = this.routeFor(message, activations);
    return Boolean(
      route &&
        route.bot_id === message.bot_id &&
        route.activated_at === message.activation_at,
    );
  }

  acceptsGroupMessage(message, activations) {
    // Route changes also recheck outbound records, which have no mention list.
    if (message.chat_type !== "group" || !message.mentions) return true;
    if (message.mentions.length) return message.mentions.some(m => m.id === message.self_id);
    const since = this.routeFor(message, activations)?.unmentioned_at;
    return message.message_type === "text" && since != null && messageTime(message) >= since;
  }

  // One person's or group's display name by ID, for naming recorded sessions.
  // Uses the already checked account (no CLI call per name) and only granted
  // scopes; any failure reads as "no name" and never changes worker state.
  async targetName(params) {
    if (!this.account)
      throw fail("AUTH_REQUIRED", "Authorize the employee before reading names");
    const id = String(params?.id || "");
    const user = params?.kind === "user" && /^ou_[\w-]+$/.test(id);
    if (!user && !(params?.kind === "group" && /^oc_[\w-]+$/.test(id)))
      throw fail("INVALID_TARGET", "Choose exactly one group or contact");
    let name = "";
    try {
      if (user) {
        // The person's own messages in the private chat carry their name.
        const { data } = await this.cli(
          ["im", "+chat-messages-list", "--as", "user", "--user-id", id,
            "--page-size", "50", "--no-reactions", "--format", "json"],
          { user: true, keepStatus: true },
        );
        name = (data?.messages || []).find(
          (message) => message?.sender?.id === id && message.sender.name,
        )?.sender.name;
      } else {
        const { data } = await this.cli(
          ["api", "GET", `/open-apis/im/v1/chats/${encodeURIComponent(id)}`,
            "--as", "user", "--format", "json"],
          { user: true, keepStatus: true },
        );
        name = data?.name;
      }
    } catch {
      name = "";
    }
    return { name: String(name || "").slice(0, 200) };
  }

  async searchTargets(params) {
    const { kind } = params;
    const query = params.query ?? "";
    const token = params.page_token ?? "";
    if (
      !["group", "user"].includes(kind) ||
      typeof query !== "string" ||
      [...query].length > (kind === "user" ? 50 : 64) ||
      typeof token !== "string" ||
      token.length > 4096 ||
      /[\r\n\0]/.test(query + token) ||
      (kind === "user" && token)
    )
      throw fail(
        "INVALID_REQUEST",
        "Choose a target type and a short group or person name",
      );
    if (kind === "user" && !query.trim())
      return { items: [], has_more: false, page_token: "" };
    await this.toolAccount();
    let args;
    if (kind === "user")
      args = ["contact", "+search-user", "--query", query.trim()];
    else if (query.trim())
      args = [
        "im",
        "+chat-search",
        "--query",
        query.trim(),
        "--search-types",
        "private,external,public_joined",
        "--disable-search-by-user",
      ];
    else args = ["im", "+chat-list", "--types", "group"];
    args.push("--as", "user", "--page-size", "30", "--format", "json");
    if (token) args.push("--page-token", token);
    const result = await this.cli(args, { user: true, tool: true });
    const data = result.data;
    const rows = kind === "group" ? data?.chats : data?.users;
    if (!Array.isArray(rows))
      throw fail(
        "CLI_INVALID_RESPONSE",
        "Feishu did not return readable target search results",
      );
    const items = rows
      .filter((row) => row && typeof row === "object")
      .filter((row) =>
        kind === "group"
          ? /^oc_[\w-]+$/.test(row.chat_id || "") &&
            !["dissolved", "dissolved_save"].includes(row.chat_status)
          : /^ou_[\w-]+$/.test(row.open_id || "") &&
            row.open_id !== this.account.open_id,
      )
      .map((row) => ({
        id: kind === "group" ? row.chat_id : row.open_id,
        name: String(
          kind === "group"
            ? row.name || ""
            : row.localized_name === row.open_id
            ? ""
            : row.localized_name || "",
        ).slice(0, 200),
        description: String(
          kind === "group" ? row.description || "" : row.department || "",
        ).slice(0, 500),
      }));
    const next =
      kind === "group" && typeof data.page_token === "string"
        ? data.page_token
        : "";
    if (
      next.length > 4096 ||
      /[\r\n\0]/.test(next) ||
      (kind === "group" && data.has_more && !next)
    )
      throw fail(
        "INCOMPLETE_SEARCH",
        "Group search pagination is incomplete; retry the search",
      );
    return { items, has_more: data.has_more === true, page_token: next };
  }

  // Owner-requested chat tools: any chat the employee can see, not bot routes.
  async toolAccount() {
    // The background bot's full scope set is not required by individual CLI calls.
    await this.checkAccount({ requireScopes: false });
    if (!this.account)
      throw fail("AUTH_REQUIRED", "Authorize the employee before using chats");
  }

  sessionSource({ bot_id, chat_id, thread_id = "" }) {
    const source = this.state.inbound(this.state.threadSource(bot_id, chat_id, thread_id));
    if (!source || !this.owns(source) || source.bot_id !== bot_id)
      throw fail("CHAT_NOT_ALLOWED", "Missing conversation binding");
    return source;
  }

  async readMessages(params, source = null) {
    const target = toolTarget(params);
    const limit = params.limit ?? 20;
    const token = params.page_token ?? "";
    if (
      !Number.isInteger(limit) ||
      limit < 1 ||
      limit > 50 ||
      typeof token !== "string" ||
      token.length > 4096 ||
      /[\r\n\0]/.test(token)
    )
      throw fail("INVALID_REQUEST", "Choose 1 to 50 messages and a valid page");
    if (!source) await this.toolAccount();
    let args;
    if (params.thread_id) {
      const thread = source || this.sessionSource(params);
      args = ["im", "+threads-messages-list", "--as", "user", "--thread", thread.thread_id, "--order", "desc"];
    } else {
      args = ["im", "+chat-messages-list", "--as", "user", ...target];
      if (source) args.push("--order", "desc");
      if (source && params.day) {
        const start = Date.parse(params.day + "T00:00:00+08:00");
        if (!/^\d{4}-\d\d-\d\d$/.test(params.day) || !Number.isFinite(start))
          throw fail("INVALID_REQUEST", "Invalid history date");
        args.push("--start", toLarkSearchIso(new Date(start)), "--end", toLarkSearchIso(new Date(start + 86400000)));
      }
    }
    args.push("--page-size", String(limit), "--no-reactions");
    args.push("--format", "json");
    if (token) args.push("--page-token", token);
    const { data } = await this.cli(args, { user: true, tool: true, timeoutMs: source ? 8000 : 45000 });
    if (!Array.isArray(data?.messages) || data.notice || (source && data.has_more && !data.page_token))
      throw fail("CLI_INVALID_RESPONSE", "Feishu did not return chat messages");
    const items = data.messages
      .filter((message) => message && !message.deleted)
      .filter(row => !source || (
        (!row.chat_id || row.chat_id === source.chat_id) &&
        (!row.thread_id || row.thread_id === source.thread_id) &&
        (source.chat_type !== "p2p" || [source.peer_id, source.self_id].includes(row.sender?.id))))
      .map((message) => {
        const attachments = [];
        let text = String(message.content ?? "")
          .replace(/!\[[^\]]*\]\(img_[\w-]+\)/g, () => {
            attachments.push({ type: "image", name: "" });
            return "";
          })
          .replace(
            /<(file|audio|video|media|folder)\b([^>]*?)\/?>(?:[\s\S]*?<\/\1>)?/g,
            (_, type, attrs) => {
              const name = /\bname="([^"]*)"/.exec(attrs)?.[1] || "";
              attachments.push({ type, name: name.slice(0, 200) });
              return "";
            },
          )
          .trim();
        if (
          ["image", "sticker"].includes(message.msg_type) &&
          !attachments.length
        ) {
          attachments.push({ type: message.msg_type, name: "" });
          text = "";
        }
        const time = messageTime(message);
        return {
          ...(source && {
            day: time ? toLarkSearchIso(new Date(time)).slice(0, 10) : "",
            mine: message.sender?.id === source.self_id,
            same_sender: message.sender?.id === source.sender_id,
            parent: message.parent_id || "",
          }),
          message_id: String(message.message_id || ""),
          sender: String(message.sender?.name || message.sender?.id || ""),
          ...(!source && params.chat_id && !params.peer_id &&
            (!message.chat_id || message.chat_id === params.chat_id) &&
            /^ou_[\w-]+$/.test(message.sender?.id) && { sender_id: message.sender.id }),
          time: time ? new Date(time).toISOString() : "",
          text: text.slice(0, 4000),
          attachments,
        };
      });
    const next =
      data.has_more && typeof data.page_token === "string"
        ? data.page_token
        : "";
    return { items, has_more: Boolean(next), page_token: next };
  }

  async replyContext({ bot_id, message_id, limit, page_token, day }) {
    const source = this.state.inbound(message_id);
    const active = () => this.running && source && this.owns(source) &&
      source.bot_id === bot_id && source.self_id === this.account?.open_id &&
      source.tenant_key === this.account?.tenant_key &&
      this.state.inboundStatus(message_id) === "dispatched";
    if (!active()) throw fail("INBOUND_NOT_ACTIVE", "Message unavailable");
    await this.checkAccount();
    if (!active()) throw fail("INBOUND_NOT_ACTIVE", "Conversation changed");
    const result = await this.readMessages({
      chat_id: source.chat_id, thread_id: source.thread_id, limit, page_token, day,
    }, source);
    if (!active()) throw fail("INBOUND_NOT_ACTIVE", "Conversation changed during read");
    return result;
  }

  async toolSend(params) {
    const target = toolTarget(params);
    if (
      typeof params.text !== "string" ||
      !params.text.trim() ||
      Buffer.byteLength(params.text) > 100000
    )
      throw fail("INVALID_SEND", "A non-empty text message is required");
    const key = params.idempotency_key;
    if (!/^[\w-]{1,50}$/.test(key || ""))
      throw fail("INVALID_SEND", "A stable idempotency key is required");
    const payload = {
      tool: true,
      chat_id: params.chat_id || "",
      peer_id: params.user_id || "",
      kind: "text",
      text: params.text,
    };
    const existing = this.state.outbound(key);
    if (existing && existing.payload !== JSON.stringify(payload))
      throw fail(
        "IDEMPOTENCY_CONFLICT",
        "Idempotency key already belongs to another payload",
      );
    if (existing?.status === "confirmed")
      return {
        message_id: existing.message_id,
        sent_at: new Date(existing.created).toISOString(),
        identity: "user",
      };
    if (existing || this.sending.has(key))
      throw fail("DELIVERY_UNCERTAIN", "This message has already been attempted");
    this.sending.add(key);
    try {
      await this.toolAccount();
      this.state.queueSend(key, payload);
      return await this.sendQueue.run(
        `${payload.chat_id || payload.peer_id}:`,
        async () => {
          const result = await this.cli(
            [
              "im",
              "+messages-send",
              "--as",
              "user",
              ...target,
              "--text",
              "-",
              "--idempotency-key",
              key,
              "--format",
              "json",
            ],
            { user: true, tool: true, input: payload.text },
          );
          const id = result.data?.message_id;
          if (typeof id !== "string" || !id.trim())
            throw fail(
              "DELIVERY_UNCERTAIN",
              "Feishu did not confirm a sent message ID",
            );
          this.state.finishSend(key, "confirmed", id);
          return {
            message_id: id,
            sent_at: new Date().toISOString(),
            identity: "user",
          };
        },
      );
    } catch (error) {
      if (this.state.outbound(key)?.status === "pending")
        this.state.finishSend(key, "uncertain");
      throw error;
    } finally {
      this.sending.delete(key);
    }
  }

  async authorize(params = {}) {
    if (this.authStarting)
      throw fail("BUSY", "Employee authorization is already starting");
    this.authStarting = true;
    try {
      return await this.beginAuthorization(params);
    } finally {
      this.authStarting = false;
    }
  }

  async beginAuthorization(params) {
    if (this.initializingApp)
      throw fail("BUSY", "Application QR setup is still in progress");
    if (!this.appReady)
      throw fail("APP_REQUIRED", "Complete application QR setup first");
    if (this.running)
      throw fail("BUSY", "Stop the instance before authorizing");
    if (this.authTask)
      throw fail("BUSY", "Employee authorization is already in progress");
    if (!params || typeof params !== "object" || Array.isArray(params) ||
        Object.keys(params).some((key) => key !== "scopes") ||
        (params.scopes !== undefined && (!Array.isArray(params.scopes) || params.scopes.length > 100 ||
          params.scopes.some((scope) => typeof scope !== "string" || !/^[\w:./-]{1,160}$/.test(scope)))))
      throw fail("INVALID_AUTHORIZATION", "Provide optional official OAuth scopes through the existing scan entry");
    if (params.scopes?.length) {
      const version = this.bindingVersion;
      await this.checkAccount({ requireScopes: false });
      if (version !== this.bindingVersion || !this.bindingStatus())
        throw fail("AUTH_REQUIRED", "Verify the bound employee before requesting additional OAuth scopes");
    }
    const scopes = [...new Set([...REQUIRED_SCOPES, ...this.scope, ...(params.scopes || [])])];
    this.bindingVersion = randomUUID();
    const authorizationVersion = this.bindingVersion, generation = this.generation, authorizationConfig = this.config;
    const result = await this.cli([
      "auth",
      "login",
      "--scope",
      scopes.join(" "),
      "--no-wait",
      "--json",
    ]);
    if (generation !== this.generation || authorizationVersion !== this.bindingVersion)
      throw fail("ACCOUNT_CHANGED", "Employee authorization was stopped or reconfigured");
    if (
      !result.device_code ||
      !result.verification_url ||
      !Number.isFinite(result.expires_in)
    )
      throw fail(
        "AUTH_INVALID_RESPONSE",
        "Feishu did not return a verification URL",
      );
    const url = new URL(result.verification_url);
    if (
      url.protocol !== "https:" ||
      !["accounts.feishu.cn", "accounts.larksuite.com"].includes(
        url.hostname,
      ) ||
      url.username ||
      url.password ||
      decodeURIComponent(url.href).includes(result.device_code)
    )
      throw fail(
        "AUTH_INVALID_RESPONSE",
        "Feishu returned an unexpected verification URL",
      );
    this.currentStatus = "authorizing";
    this.lastError = null;
    this.authTask = this.cli(
      ["auth", "login", "--device-code", result.device_code, "--json"],
      { timeoutMs: Math.min(600000, result.expires_in * 1000) },
    )
      .then(async () => {
        if (generation !== this.generation || authorizationVersion !== this.bindingVersion) return;
        await this.checkAccount();
        if (generation !== this.generation || authorizationVersion !== this.bindingVersion) return;
        this.notify("status", this.status());
      })
      .catch((error) => {
        if (generation !== this.generation || authorizationConfig !== this.config) return;
        this.currentStatus = "unauthorized";
        this.lastError = errorMessage(error);
        this.notify("status", this.status());
      })
      .finally(() => {
        this.authTask = null;
      });
    return {
      verification_url: url.href,
      user_code: result.user_code || "",
      expires_in: result.expires_in,
    };
  }

  async fetchMessages(startMs, endMs, chat, generation) {
    const messages = new Map();
    const target = chat
      ? ["+chat-messages-list", "--chat-id", chat, "--order", "asc"]
      : ["+messages-search", "--query", "", "--sender-type", "user",
         "--sender", [...this.config.routes.flatMap(r => r.private_user_ids), this.account.open_id].join(","),
         "--chat-type", "p2p"];
    let token = "";
    const seen = new Set();
    do {
      if (!this.running || generation !== this.generation)
        throw fail("NOT_RUNNING", "Employee stopped during the read");
      const args = [
        "im", ...target, "--as", "user",
        "--start", toLarkSearchIso(new Date(startMs)),
        "--end", toLarkSearchIso(new Date(endMs)),
        "--page-size", chat ? "50" : "30", "--no-reactions", "--format", "json",
      ];
      if (token) args.push("--page-token", token);
      const { data } = await this.cli(args, { user: true, keepStatus: Boolean(chat) });
      if (!Array.isArray(data?.messages) || data.notice)
        throw fail("INCOMPLETE_SEARCH", "Incomplete message history; cursor retained");
      for (const row of data.messages) {
        if (!row?.message_id || (chat && ((row.chat_id && row.chat_id !== chat) ||
            row.is_p2p_chat === true || row.chat_type === "p2p")) ||
            (!chat && (row.chat_type === "group" || row.chat_type === "topic")))
          throw fail("INCOMPLETE_MESSAGE_METADATA", "Message metadata does not match this conversation");
        messages.set(row.message_id, chat ? { ...row, chat_id: chat, chat_type: "group" } : row);
      }
      if (!data.has_more) break;
      token = data.page_token;
      if (typeof token !== "string" || !token || seen.has(token) || seen.size >= 100)
        throw fail("INCOMPLETE_SEARCH", "Message pagination did not complete");
      seen.add(token);
    } while (true);
    return [...messages.values()].sort(comparePollingItems);
  }

  async poll(generation, baseline = false) {
    await this.checkAccount();
    if (!this.running || generation !== this.generation) return;
    const now = Date.now();
    const targets = this.config.routes.flatMap(r => r.group_chat_ids);
    if (this.config.routes.some(r => r.private_user_ids.length)) targets.unshift("");
    const due = targets.filter(chat => !(this.pollDelays.get(chat)?.until > now));
    let failure, completed = 0, catchingUp = false;
    // Hold at most three CLI reads concurrently even with hundreds of targets.
    const consume = async () => {
      while (due.length && this.running && generation === this.generation) {
        const chat = due.shift();
        try {
          const result = await this.scan(chat, generation, baseline);
          if (result.catching_up) catchingUp = true;
          completed++;
        } catch (error) {
          if (!this.running || generation !== this.generation) return;
          failure = error;
        }
      }
    };
    await Promise.all(Array.from({ length: Math.min(3, due.length) }, consume));
    if (!this.running || generation !== this.generation) return;
    if (failure && !completed) throw failure;
    if (failure) {
      this.lastError = errorMessage(failure);
      this.notify("status", this.status());
    }
    this.state.set("initialized", true);
    this.drain();
    await this.retryDeliveries();
    return catchingUp;
  }

  async reconcile(params) {
    const { chat_id: chat, bot_id, tenant_key, self_id } = params;
    if (!this.running) throw fail("NOT_RUNNING", "Start the employee before checking history");
    const generation = this.generation;
    await this.checkAccount();
    if (!this.account) throw fail("AUTH_REQUIRED", "Employee account unavailable");
    if (!/^oc_[\w-]+$/.test(chat) || params.thread_id || !bot_id || this.routeActivations[chat]?.bot_id !== bot_id ||
        this.account.tenant_key !== tenant_key || this.account.open_id !== self_id)
      throw fail("CHAT_NOT_ALLOWED", "Group is not assigned to this employee bot");
    return this.scan(chat, generation, false, true);
  }

  scan(chat, generation, baseline, requested = false) {
    const route = this.routeActivations[chat];
    return this.readQueue.run(chat, async () => {
      const active = () => this.running && this.generation === generation &&
        (!chat || (route && this.routeActivations[chat]?.activated_at === route.activated_at &&
          this.routeActivations[chat]?.bot_id === route.bot_id));
      if (!active()) throw fail("CHAT_NOT_ALLOWED", "Employee route changed");
      const now = Date.now();
      if (this.pollDelays.get(chat)?.until > now)
        throw fail("RETRY_LATER", "Message history is backing off after an incomplete read");
      const key = chat ? "group:" + chat : "private";
      const prior = this.state.get(key, {});
      const same = !chat || prior.activation === route.activated_at;
      const cursor = chat
        ? (same ? prior.cursor || prior.since : route.activated_at)
        : Math.max(prior.since || 0, this.state.get("cursor", prior.since || now));
      let since = same ? prior.since || 0 : route.activated_at;
      if (baseline && same && prior.since) baseline = false;
      if (!baseline && !(cursor >= now - 86400000)) {
        const cancelled = this.state.cancelPending(
          "Polling gap exceeded 24 hours; backlog was not replied to", chat);
        this.notify("warning", {
          message: `Feishu polling gap exceeded 24 hours; skipped messages from ${
            Number.isFinite(cursor) ? new Date(cursor).toISOString() : "unknown"
          } to ${new Date(now).toISOString()} and cancelled ${cancelled} pending messages`,
        });
        baseline = true;
      }
      // Persist the cutoff, not a successful cursor, even when a sibling group succeeds first.
      if (baseline) {
        since = now;
        this.state.set(key, { since, activation: route?.activated_at });
      }
      const checked = same ? prior.checked || 0 : 0;
      if (requested && checked && now - checked < this.config.poll_interval_ms)
        return { queued: 0, scanned: 0, catching_up: false, reused: true };
      const window = planPollWindow(cursor, now, {
        overlapMs: 180000, maxCatchupMs: 86400000, maxWindowMs: 900000,
      });
      const audit = chat && window.endMs === now && (requested || now - checked >= 300000);
      if (baseline || audit) {
        window.startMs = now - 900000;
        window.endMs = now;
      }
      const counts = { duplicate: 0, unmentioned: 0, manual: 0, merged: 0 };
      let rows, queued;
      try {
        rows = await this.fetchMessages(window.startMs, window.endMs, chat, generation);
        if (!active()) throw fail("CHAT_NOT_ALLOWED", "Employee route changed during read");
        queued = await this.ingest(rows, generation, baseline, since, counts);
      } catch (error) {
        if (!active()) throw error;
        const count = (this.pollDelays.get(chat)?.count || 0) + 1;
        const delay = pollFailureDelayMs(error, count, { baseIntervalMs: this.config.poll_interval_ms });
        this.pollDelays.set(chat, { count, until: Date.now() + delay });
        if (count === 1 || count % 10 === 0)
          this.notify("warning", { message: "Feishu " + (chat ? "group history" : "private search") +
            " incomplete; cursor retained reason=" + (error.safe ? error.code : "READ_FAILED") +
            " failures=" + count + " retry_ms=" + delay });
        throw error;
      }
      if (!active()) throw fail("CHAT_NOT_ALLOWED", "Employee route changed during intake");
      this.pollDelays.delete(chat);
      if (chat)
        this.state.set(key, { cursor: window.endMs, since, activation: route.activated_at,
          checked: audit || baseline ? now : checked });
      else {
        this.state.set("cursor", window.endMs);
        if (baseline) this.state.set(key, { since });
      }
      if (!baseline && counts.duplicate < rows.length) this.notify("intake", {
        source: chat ? (audit ? "backfill" : "history") : "search",
        scanned: rows.length, queued, window_ms: window.endMs - window.startMs, ...counts,
      });
      return { queued, scanned: rows.length, catching_up: window.endMs < now };
    }).finally(() => this.drain());
  }

  async messageDetail(id, keepStatus = true, timeoutMs = 45000) {
    const { data } = await this.cli([
      "api", "GET", `/open-apis/im/v1/messages/${encodeURIComponent(id)}`,
      "--params", '{"user_id_type":"open_id"}', "--as", "user", "--format", "json",
    ], { user: true, keepStatus, timeoutMs });
    return data?.items?.find(item => item.message_id === id);
  }

  async ingest(rows, generation, baseline, since, counts) {
    const queued = [];
    let previous;
    for (const row of rows) {
      if (!this.running || generation !== this.generation) return;
      if (!row.message_id || !row.chat_id)
        throw fail(
          "INCOMPLETE_MESSAGE_METADATA",
          "Message metadata is incomplete; polling cursor was retained",
        );
      if (this.state.has(row.message_id)) {
        counts.duplicate++;
        continue;
      }
      const chatType =
        row.chat_type === "topic"
          ? "group"
          : row.chat_type ||
            (typeof row.is_p2p_chat === "boolean"
              ? row.is_p2p_chat
                ? "p2p"
                : "group"
              : "");
      if (!["p2p", "group"].includes(chatType))
        throw fail(
          "INCOMPLETE_MESSAGE_METADATA",
          "Message chat metadata is unavailable; polling cursor was retained",
        );
      const senderId = row.sender?.id || "";
      const peerId =
        chatType === "p2p"
          ? row.chat_partner?.open_id ||
            (senderId !== this.account.open_id ? senderId : "")
          : "";
      if (chatType === "p2p" && !/^ou_[\w-]+$/.test(peerId))
        throw fail(
          "INCOMPLETE_MESSAGE_METADATA",
          "Private chat peer metadata is unavailable; polling cursor was retained",
        );
      const source = {
        chat_id: row.chat_id,
        chat_type: chatType,
        peer_id: peerId,
      };
      const route = this.routeFor(source);
      if (!route) continue;
      const earlier = previous;
      previous = null;
      if (baseline || row.deleted) {
        this.state.add(
          {
            ...source,
            message_id: row.message_id,
            bot_id: route.bot_id,
            activation_at: route.activated_at,
          },
          "completed",
        );
        continue;
      }
      const detail = await this.messageDetail(row.message_id, chatType === "group");
      if (detail?.deleted && detail.chat_id === row.chat_id) {
        this.state.add({ ...source, message_id: row.message_id }, "completed");
        continue;
      }
      if (
        !detail ||
        detail.chat_id !== row.chat_id ||
        !detail.sender?.id ||
        typeof detail.body?.content !== "string"
      )
        throw fail("INVALID_MESSAGE", "Message details could not be verified");
      const message = {
        bot_id: route.bot_id,
        activation_at: route.activated_at,
        message_id: detail.message_id,
        chat_id: detail.chat_id,
        chat_type: chatType,
        chat_name: chatType === "group" ? String(row.chat_name || "") : "",
        peer_id: peerId,
        message_type: detail.msg_type,
        content: detail.body.content,
        sender_id: detail.sender.id,
        sender_type: detail.sender.sender_type,
        sender_name: detail.sender.name || row.sender?.name || "",
        create_time: detail.create_time,
        self_id: this.account.open_id,
        tenant_key: this.account.tenant_key,
        thread_id: detail.thread_id || "",
        parent_id: detail.parent_id || "",
        root_id: detail.root_id || "",
        mentions: (detail.mentions || []).map((mention) => ({
          id: mention.id,
          name: mention.name || "",
          key: mention.key || "",
        })),
        attachments: [],
      };
      if (
        chatType === "p2p" &&
        message.sender_id !== this.account.open_id &&
        message.sender_id !== peerId
      )
        throw fail(
          "INVALID_MESSAGE",
          "Private message sender does not match its selected peer",
        );
      if (!this.owns(message)) continue;
      const created = messageTime(message);
      if (!created)
        throw fail(
          "INCOMPLETE_MESSAGE_METADATA",
          "Message creation time is unavailable; polling cursor was retained",
        );
      message.create_time = String(created);
      if (created < Math.max(since, route.activated_at)) {
        this.state.add({ ...source, message_id: row.message_id }, "completed");
        continue;
      }
      if (
        !["p2p", "group"].includes(message.chat_type) ||
        !["text", "post", "image", "file"].includes(message.message_type) ||
        !["user", "bot"].includes(message.sender_type)
      ) {
        this.state.add({ ...source, message_id: row.message_id }, "completed");
        continue;
      }
      if (message.sender_id === this.account.open_id) {
        if (!this.state.isEcho(message)) {
          const current = this.state.get(`takeover:${message.chat_id}`);
          let text = "";
          try {
            text = JSON.parse(message.content).text || "";
          } catch {}
          const control = evaluateHumanTakeover({
            current,
            text,
            authenticatedOwner: true,
            sourceMessageId: message.message_id,
          });
          if (!control.handled) {
            message.manual_reply = true;
            this.state.manualReply(message);
          }
          this.state.set(
            `takeover:${message.chat_id}`,
            control.handled
              ? control.state
              : activateHumanTakeover(current, {
                  sourceMessageId: message.message_id,
                }),
          );
        }
        this.state.add(message, "completed");
        continue;
      }
      const takeover = this.state.get(`takeover:${message.chat_id}`);
      if (this.state.answeredByOwner(message)) {
        counts.manual++;
        this.state.add(message, "answered");
        continue;
      }
      const skipped = !this.acceptsGroupMessage(message);
      if (skipped || (humanTakeoverStatus(takeover).active && !takeoverReplaysHeldMessages(takeover))) {
        if (skipped) counts.unmentioned++;
        else counts.manual++;
        this.state.add(message, "completed");
        continue;
      }
      message.attachments = await this.downloadAttachments(message);
      if (message.parent_id) {
        try {
          const parent = await this.messageDetail(message.parent_id);
          if (!parent?.sender?.id || parent.deleted || parent.chat_id !== message.chat_id ||
              (parent.thread_id && parent.thread_id !== message.thread_id) ||
              typeof parent.body?.content !== "string")
            throw fail("QUOTE_UNAVAILABLE", "Quoted message is unavailable");
          message.reply = {
            message_id: parent.message_id,
            sender_id: parent.sender.id,
            sender_name: parent.sender.name || "",
            content: parent.body.content,
            message_type: parent.msg_type,
          };
        } catch {
          this.lastError = "Quoted message is unavailable";
          this.notify("status", this.status());
        }
      }
      if (
        !this.owns(message) || !this.acceptsGroupMessage(message) ||
        !this.running ||
        generation !== this.generation
      ) {
        await Promise.all(
          message.attachments.map((attachment) =>
            rm(attachment.path, { force: true }),
          ),
        );
        continue;
      }
      const short = chatType === "group" && message.mentions.length && message.message_type === "text" &&
        !message.parent_id && !humanTakeoverStatus(takeover).active &&
        message.content.length <= 500 && message.mentions.every(m => m.id === message.self_id);
      if (short && earlier && earlier.chat_id === message.chat_id &&
          earlier.thread_id === message.thread_id && earlier.sender_id === message.sender_id &&
          created >= messageTime(earlier) && created - messageTime(earlier) <= 3000 &&
          (earlier.preceding?.length || 0) < 2 && this.state.inboundStatus(earlier.message_id) === "pending") {
        message.preceding = [...(earlier.preceding || []), earlier.content];
      }
      if (!this.state.add(message)) continue;
      if (message.preceding) {
        counts.merged++;
        this.state.mark(earlier.message_id, "completed", "Merged with the next mention");
      }
      previous = short ? message : null;
      queued.push(message.message_id);
    }
    return queued.filter(id => this.state.inboundStatus(id) === "pending").length;
  }

  scheduleQuiet(key, delay) {
    const current = this.quietTimers.get(key);
    if (current) clearTimeout(current);
    // setTimeout caps one wait; drain recalculates any remaining longer delay.
    const timer = setTimeout(() => {
      this.quietTimers.delete(key);
      this.drain();
    }, Math.min(delay, 2_147_483_647));
    this.quietTimers.set(key, timer);
  }

  drain() {
    if (!this.running) return;
    for (const message of this.state.pending()) {
      // Another group's completed scan may drain while this group is still seeing manual replies.
      if (this.readQueue.has(message.chat_type === "group" ? message.chat_id : "")) continue;
      const takeover = this.state.get(`takeover:${message.chat_id}`);
      const paused = humanTakeoverStatus(takeover).active;
      // Held in the durable inbox until the owner's automatic pause ends.
      if (paused && takeoverReplaysHeldMessages(takeover) && this.owns(message))
        continue;
      if (!this.owns(message) || paused) {
        this.state.mark(message.message_id, "cancelled");
        continue;
      }
      const key = `${message.chat_id}:${message.thread_id}`;
      if (
        this.inflight.has(key) ||
        this.inflight.size >= 2 ||
        this.state.hasPendingDelivery(message.chat_id, message.thread_id)
      )
        continue;
      const delay = (this.routeFor(message)?.reply_delay_seconds || 0) * 1000;
      const batch = delay > 0 ? this.state.pendingBatch(message) : [message];
      const latest = batch.at(-1) || message;
      const wait = delay - (Date.now() - Number(latest.queued_at || Date.now()));
      if (wait > 0) {
        this.scheduleQuiet(key, wait);
        continue;
      }
      const quietTimer = this.quietTimers.get(key);
      if (quietTimer) {
        clearTimeout(quietTimer);
        this.quietTimers.delete(key);
      }
      this.inflight.set(key, latest.message_id);
      this.notify("inbound", this.state.dispatch(latest, batch));
    }
  }

  schedule(generation, failures = 0, catchingUp = false) {
    if (!this.running || generation !== this.generation) return;
    this.timer = setTimeout(
      async () => {
        try {
          const catchingUp = await this.poll(generation);
          this.schedule(generation, 0, catchingUp);
        } catch (error) {
          if (!this.running || generation !== this.generation) return;
          this.lastError = errorMessage(error);
          if (
            [
              "AUTH_REQUIRED",
              "ACCOUNT_CHANGED",
              "MISSING_SCOPE",
              "IDENTITY_MISMATCH",
            ].includes(error.code)
          )
            this.running = false;
          this.currentStatus = this.running ? "running" : "error";
          this.notify("status", this.status());
          this.schedule(generation, failures + 1);
        }
      },
      failures
        ? pollFailureDelayMs(new Error(this.lastError), failures, {
            baseIntervalMs: this.config.poll_interval_ms,
          })
        : catchingUp
        ? 0
        : this.config.poll_interval_ms,
    );
  }

  async start() {
    if (this.startTask) return this.startTask;
    this.startTask = this.startPolling();
    try {
      return await this.startTask;
    } finally {
      this.startTask = null;
    }
  }

  async startPolling() {
    if (this.running) return this.status();
    if (!this.config || !this.config.routes.length)
      throw fail("CHAT_SCOPE_REQUIRED", "Choose allowed chats before starting");
    const before = this.generation;
    await this.checkAccount();
    if (before !== this.generation)
      throw fail("NOT_RUNNING", "Employee account stopped during startup");
    if (
      !this.account ||
      !["authorized", "stopped"].includes(this.currentStatus)
    )
      throw fail("AUTH_REQUIRED", "Authorize the employee first");
    this.running = true;
    this.pollDelays.clear();
    const generation = ++this.generation;
    let catchingUp;
    try {
      catchingUp = await this.poll(
        generation,
        !this.state.get("initialized", false),
      );
      if (!this.running || generation !== this.generation)
        throw fail("NOT_RUNNING", "Employee account stopped during startup");
    } catch (error) {
      this.running = false;
      throw error;
    }
    this.currentStatus = "running";
    if (this.state.uncertain())
      this.lastError =
        "Previous processing or delivery is uncertain; manual review is required";
    this.schedule(generation, 0, catchingUp);
    return this.status();
  }

  review(params) {
    const source = this.state.inbound(params.message_id);
    const status = this.state.inboundStatus(params.message_id);
    if (!source || source.bot_id !== params.bot_id || !this.owns(source) ||
        !["dispatched", "pending_reply"].includes(status) ||
        source.chat_id !== params.chat_id || source.thread_id !== params.thread_id ||
        source.self_id !== this.account?.open_id || source.tenant_key !== this.account?.tenant_key ||
        this.routeFor(source)?.reply_mode !== "smart")
      throw fail("INBOUND_NOT_ACTIVE", "The original question is no longer available");
    if (status === "dispatched")
      throw fail("INBOUND_NOT_READY", "The original message is still being processed");
    if (params.action === "cancel") {
      this.state.mark(source.message_id, "cancelled");
      return {};
    }
    if (source.review && source.review.revision !== params.revision)
      throw fail("REPLY_CHANGED", "Review the latest changes before answering");
    if (params.action !== "send" || typeof params.text !== "string" || !params.text.trim() ||
        humanTakeoverStatus(this.state.get(`takeover:${source.chat_id}`)).active)
      throw fail("HUMAN_TAKEOVER", "Manual reply is active or the decision is invalid");
    // The destination, thread and idempotency key come only from the durable inbound.
    return this.send({
      bot_id: source.bot_id, chat_id: source.chat_id, thread_id: source.thread_id,
      peer_id: source.peer_id, inbound_id: source.message_id, reply_to: source.message_id,
      text: params.text, kind: "text",
      idempotency_key: createHash("sha256").update("review:" + source.message_id +
        (source.review?.revision || "")).digest("hex").slice(0, 50),
    }, true);
  }

  async send(params, reviewed = false) {
    if (typeof params.bot_id !== "string" || !params.bot_id)
      throw fail("INVALID_SEND", "An employee bot owner is required");
    if (!this.config || !/^oc_[\w-]+$/.test(params.chat_id || ""))
      throw fail(
        "CHAT_NOT_ALLOWED",
        "Chat is outside this employee bot's selected targets",
      );
    if (
      !["text", "image", "file"].includes(params.kind) ||
      (params.kind === "text" &&
        (typeof params.text !== "string" ||
          !params.text.trim() ||
          Buffer.byteLength(params.text) > 100000))
    )
      throw fail("INVALID_SEND", "A supported message payload is required");
    if (!/^[\w-]{1,50}$/.test(params.idempotency_key || ""))
      throw fail(
        "INVALID_SEND",
        "A stable idempotency key of at most 50 characters is required",
      );
    const sourceId =
      params.inbound_id ||
      params.reply_to ||
      this.state.threadSource(
        params.bot_id,
        params.chat_id,
        params.thread_id || "",
      );
    const source = sourceId ? this.state.inbound(sourceId) : null;
    if (
      (params.inbound_id || params.reply_to || params.thread_id) &&
      (!source ||
        source.bot_id !== params.bot_id ||
        !this.owns(source) ||
        source.chat_id !== params.chat_id ||
        (source.thread_id || "") !== (params.thread_id || "") ||
        (params.reply_to && params.reply_to !== source.message_id))
    )
      throw fail(
        "INVALID_SEND",
        "Reply does not match this bot's original inbound conversation",
      );
    const groupRoute = this.routeFor({
      chat_type: "group",
      chat_id: params.chat_id,
    });
    const target =
      source?.chat_type === "p2p"
        ? source
        : groupRoute?.bot_id === params.bot_id
        ? {
            chat_type: "group",
            peer_id: "",
            bot_id: params.bot_id,
            activation_at: groupRoute.activated_at,
          }
        : null;
    if (
      !target ||
      target.bot_id !== params.bot_id ||
      !this.owns({ ...target, chat_id: params.chat_id }) ||
      (params.peer_id != null && params.peer_id !== target.peer_id)
    )
      throw fail(
        "CHAT_NOT_ALLOWED",
        "Chat is outside this employee bot's selected targets",
      );
    if (!this.running)
      throw fail("NOT_RUNNING", "Start the employee account before sending");
    const payload = {
      bot_id: params.bot_id,
      chat_type: target.chat_type,
      peer_id: target.peer_id,
      activation_at: target.activation_at,
      kind: params.kind,
      chat_id: params.chat_id,
      thread_id: params.thread_id || "",
      reply_to:
        params.reply_to || (params.thread_id ? source?.message_id || "" : ""),
      inbound_id: params.inbound_id || "",
      ...(reviewed && { reviewed: true }),
      ...(params.verify_mentions === true && { verify_mentions: true }),
      text: params.kind === "text" ? params.text : "",
      path: params.kind === "text" ? "" : params.path,
    };
    const key = params.idempotency_key;
    const existing = this.state.outbound(key);
    if (existing) {
      const prior = JSON.parse(existing.payload);
      delete prior.staged_path;
      if (JSON.stringify(prior) !== JSON.stringify(payload))
        throw fail(
          "IDEMPOTENCY_CONFLICT",
          "Idempotency key already belongs to another payload",
        );
    }
    if (!existing) {
      if (
        payload.inbound_id &&
        this.state.inboundStatus(payload.inbound_id) !== (reviewed ? "pending_reply" : "dispatched")
      )
        throw fail(
          "INBOUND_NOT_ACTIVE",
          "The original message is no longer being processed",
        );
      if (payload.kind !== "text") {
        if (!isAbsolute(payload.path || ""))
          throw fail("INVALID_SEND", "Attachment path must be absolute");
        const info = await lstat(payload.path);
        if (
          !info.isFile() ||
          info.isSymbolicLink() ||
          !info.size ||
          info.size > 20 * 1024 * 1024
        )
          throw fail(
            "INVALID_SEND",
            "Attachment must be a regular file of at most 20 MB",
          );
        const stage = join(this.config.data_dir, "outbound");
        await mkdir(stage, { recursive: true, mode: 0o700 });
        const filename =
          createHash("sha256").update(key).digest("hex") +
          extname(payload.path)
            .replace(/[^.\w]/g, "")
            .slice(0, 12);
        const stagedPath = join(stage, filename);
        await copyFile(payload.path, stagedPath);
        await chmod(stagedPath, 0o600);
        payload.staged_path = relative(this.config.data_dir, stagedPath);
      }
      this.state.queueSend(key, payload);
      if (reviewed) this.state.mark(payload.inbound_id, "awaiting_delivery");
    }
    return this.deliver(key);
  }

  assertDeliveryActive(key, payload) {
    const current = this.state.outbound(key);
    if (current.status === "cancelled")
      throw fail("DELIVERY_CANCELLED", "Automated delivery was cancelled");
    if (current.status === "uncertain")
      throw fail("DELIVERY_UNCERTAIN", "Delivery requires manual review");
    if (
      payload.inbound_id &&
      !["dispatched", "awaiting_delivery"].includes(
        this.state.inboundStatus(payload.inbound_id),
      )
    ) {
      this.state.finishSend(key, "cancelled");
      throw fail(
        "DELIVERY_CANCELLED",
        "The original message is no longer active",
      );
    }
    if (!this.running) throw fail("NOT_RUNNING", "Employee instance stopped");
    if (!this.owns(payload)) {
      this.state.finishSend(key, "cancelled");
      throw fail(
        "DELIVERY_CANCELLED",
        "This employee bot no longer owns the delivery target",
      );
    }
    if (
      humanTakeoverStatus(this.state.get(`takeover:${payload.chat_id}`)).active
    ) {
      this.state.finishSend(key, "cancelled");
      throw fail(
        "HUMAN_TAKEOVER",
        "The employee is replying manually; automated delivery was cancelled",
      );
    }
  }

  async checkReply(source) {
    const { items } = await this.readMessages({
      chat_id: source.chat_id, thread_id: source.thread_id, limit: 50,
    }, source);
    const index = items.findIndex(m => m.message_id === source.message_id);
    if (index < 0) throw fail("REPLY_CHANGED", "The original message is no longer visible");
    const newer = items.slice(0, index).filter(m =>
      !source.seen?.includes(m.message_id) && !this.state.isConfirmedOutbound(m.message_id));
    if (newer.some(m => m.mine && m.parent === source.message_id)) {
      this.state.mark(source.message_id, "answered");
      throw fail("HUMAN_TAKEOVER", "The employee has responded");
    }
    const changes = newer.filter(m => m.mine || m.same_sender || m.parent === source.message_id);
    if (changes.length) {
      source.seen = items.slice(0, index).map(m => m.message_id);
      source.review = {
        revision: randomUUID(),
        changes: changes.slice(0, 3).map(m => m.text.slice(0, 500)),
      };
      throw fail("REPLY_CHANGED", "New messages require a fresh decision");
    }
  }

  async deliveryReceipt(payload, id) {
    const receipt = { message_id: id, identity: "user" };
    const all = payload.text.includes('<at user_id="all">');
    if (payload.chat_type !== "group" || (!all && !payload.verify_mentions))
      return receipt;
    // A confirmed send is final even when the optional mention readback fails.
    if (all) receipt.mention_all = false;
    if (payload.verify_mentions) receipt.mention_ids = [];
    if (!this.running || !this.owns(payload) || !this.account?.open_id) return receipt;
    try {
      const message = await this.messageDetail(id, true, 5000);
      if (!message || message.deleted || message.chat_id !== payload.chat_id ||
          message.sender?.id !== this.account.open_id) return receipt;
      const mentions = message.mentions || [];
      if (all) receipt.mention_all = mentions.some(m => m.id === "all" || m.key === "@_all");
      if (payload.verify_mentions)
        receipt.mention_ids = mentions.map(m => m.key === "@_all" ? "all" : String(m.id || ""));
    } catch {
      this.notify("warning", { message: "Feishu sent the message but the group mention could not be verified" });
    }
    return receipt;
  }

  async deliver(key) {
    const row = this.state.outbound(key);
    const payload = JSON.parse(row.payload);
    if (row.status === "confirmed")
      return this.deliveryReceipt(payload, row.message_id);
    if (row.status === "cancelled")
      throw fail("DELIVERY_CANCELLED", "Automated delivery was cancelled");
    if (row.status === "uncertain" || Date.now() - row.created >= 3500000) {
      this.state.finishSend(key, "uncertain");
      throw fail(
        "DELIVERY_UNCERTAIN",
        "Delivery exceeded the safe idempotency window; manual review is required",
      );
    }
    return this.sendQueue.run(
      `${payload.chat_id}:${payload.thread_id}`,
      async () => {
        const current = this.state.outbound(key);
        if (current.status === "confirmed")
          return this.deliveryReceipt(payload, current.message_id);
        this.sending.add(key);
        try {
          this.assertDeliveryActive(key, payload);
          await this.checkAccount();
          this.assertDeliveryActive(key, payload);
          if (payload.inbound_id && payload.chat_type === "group") {
            const source = this.state.inbound(payload.inbound_id);
            const revision = source.review?.revision;
            try {
              await this.checkReply(source);
            } catch (error) {
              if (error.code === "HUMAN_TAKEOVER") throw error;
              this.assertDeliveryActive(key, payload);
              if (this.routeFor(source)?.reply_mode === "smart") {
                if (source.review?.revision === revision)
                  source.review = { revision: randomUUID(), changes: [] };
                this.state.holdReply(key, source, payload.reviewed);
                this.drain();
              }
              throw fail("REPLY_CHANGED", "Could not confirm the current discussion");
            }
          }
          const args = [
            "im",
            payload.reply_to ? "+messages-reply" : "+messages-send",
            "--as",
            "user",
          ];
          if (payload.reply_to) args.push("--message-id", payload.reply_to);
          else args.push("--chat-id", payload.chat_id);
          if (payload.thread_id) args.push("--reply-in-thread");
          // stdin: the CLI treats a --text value starting with "@" as a file path.
          if (payload.kind === "text") args.push("--text", "-");
          else
            args.push(
              payload.kind === "image" ? "--image" : "--file",
              payload.staged_path,
            );
          args.push("--idempotency-key", key, "--format", "json");
          this.assertDeliveryActive(key, payload);
          if (!this.state.sending(key)) throw fail("DELIVERY_UNCERTAIN", "Delivery already started");
          const result = await this.cli(args, {
            user: true,
            input: payload.kind === "text" ? payload.text : undefined,
          });
          const id = result.data?.message_id;
          if (typeof id !== "string" || !id.trim())
            throw fail(
              "DELIVERY_UNCERTAIN",
              "Feishu did not confirm a sent message ID",
            );
          this.state.finishSend(key, "confirmed", id);
          const confirmation = await this.deliveryReceipt(payload, id);
          this.notify("delivery", {
            ...confirmation,
            bot_id: payload.bot_id,
            inbound_id: payload.inbound_id,
            idempotency_key: key,
          });
          this.drain();
          return confirmation;
        } catch (error) {
          if (error.code === "RATE_LIMITED" && payload.inbound_id && !payload.reviewed && payload.kind === "text") {
            this.state.sendFailed(key);
          } else if (this.state.outbound(key).status === "sending") {
            this.state.finishSend(key, "uncertain");
          } else if (this.state.outbound(key).status === "pending") {
            this.state.finishSend(key, "cancelled");
          }
          if (
            [
              "AUTH_REQUIRED",
              "IDENTITY_MISMATCH",
              "ACCOUNT_CHANGED",
              "MISSING_SCOPE",
            ].includes(error.code)
          ) {
            this.running = false;
            this.currentStatus = "error";
          }
          this.lastError = errorMessage(error);
          throw error;
        } finally {
          this.sending.delete(key);
          if (payload.staged_path)
            await rm(join(this.config.data_dir, payload.staged_path), { force: true }).catch(() => {});
        }
      },
    );
  }

  async retryDeliveries() {
    for (const row of this.state.dueSends()) {
      if (!this.running || this.sending.has(row.key)) continue;
      const { inbound_id } = JSON.parse(row.payload);
      if (inbound_id && this.state.inboundStatus(inbound_id) === "dispatched") continue;
      try {
        await this.deliver(row.key);
      } catch (error) {
        this.lastError = errorMessage(error);
        this.notify("status", this.status());
      }
    }
  }

  async downloadAttachments(message) {
    let content;
    try {
      content = JSON.parse(message.content);
    } catch {
      throw fail("INVALID_MESSAGE", "Message body is invalid JSON");
    }
    const refs = [];
    if (message.message_type === "image" && content.image_key)
      refs.push({ key: content.image_key, type: "image", name: "image.png" });
    if (message.message_type === "file" && content.file_key)
      refs.push({
        key: content.file_key,
        type: "file",
        name: basename(content.file_name || "attachment"),
      });
    if (message.message_type === "post") {
      const visit = (value) => {
        if (Array.isArray(value)) {
          for (const item of value) visit(item);
        } else if (value && typeof value === "object") {
          if (value.tag === "img" && value.image_key && refs.length < 4)
            refs.push({
              key: value.image_key,
              type: "image",
              name: "image.png",
            });
          for (const child of Object.values(value))
            if (typeof child === "object") visit(child);
        }
      };
      visit(content);
    }
    if (["image", "file"].includes(message.message_type) && !refs.length)
      throw fail("MEDIA_UNAVAILABLE", "Message attachment key is unavailable");
    const attachments = [];
    for (const ref of refs) {
      const dir = join(this.config.data_dir, "media");
      await mkdir(dir, { recursive: true, mode: 0o700 });
      const privateRoot = await realpath(this.config.data_dir);
      const mediaRoot = await realpath(dir);
      const mediaRelative = relative(privateRoot, mediaRoot);
      if (
        mediaRelative === ".." ||
        mediaRelative.startsWith(`..${sep}`) ||
        isAbsolute(mediaRelative)
      )
        throw fail(
          "MEDIA_UNAVAILABLE",
          "Private media directory is outside the instance data directory",
        );
      const filename =
        createHash("sha256")
          .update(`${message.message_id}:${ref.key}`)
          .digest("hex") +
        extname(ref.name)
          .replace(/[^.\w]/g, "")
          .slice(0, 12);
      const path = join(dir, filename);
      let savedPath = path;
      let confined = false;
      try {
        const result = await this.cli(
          [
            "im",
            "+messages-resources-download",
            "--as",
            "user",
            "--message-id",
            message.message_id,
            "--file-key",
            ref.key,
            "--type",
            ref.type,
            "--output",
            relative(this.config.data_dir, path),
            "--format",
            "json",
          ],
          { user: true },
        );
        if (
          typeof result.data?.saved_path !== "string" ||
          !result.data.saved_path
        )
          throw fail(
            "MEDIA_UNAVAILABLE",
            "Feishu CLI did not confirm the downloaded path",
          );
        savedPath = resolve(this.config.data_dir, result.data.saved_path);
        const info = await lstat(savedPath);
        const actualPath = await realpath(savedPath);
        const child = relative(mediaRoot, actualPath);
        if (
          !child ||
          child === ".." ||
          child.startsWith(`..${sep}`) ||
          isAbsolute(child)
        )
          throw fail(
            "MEDIA_UNAVAILABLE",
            "Downloaded attachment is outside the private media directory",
          );
        confined = true;
        if (
          !info.isFile() ||
          info.isSymbolicLink() ||
          !info.size ||
          info.size > 20 * 1024 * 1024
        )
          throw fail(
            "MEDIA_UNAVAILABLE",
            "Downloaded attachment is empty, unsafe, or exceeds 20 MB",
          );
        await chmod(savedPath, 0o600);
      } catch (error) {
        if (confined) await rm(savedPath, { force: true });
        throw error;
      }
      attachments.push({ type: ref.type, path: savedPath, name: ref.name });
    }
    return attachments;
  }

  async dispatch(method, params = {}) {
    switch (method) {
      case "feishu.cli":
        return this.directCli(params);
      case "configure":
        return this.configure(params);
      case "app.configure":
        return this.configureApp(params);
      case "routes.configure":
        return this.configureRoutes(params);
      case "targets.search":
        return this.searchTargets(params);
      case "targets.name":
        return this.targetName(params);
      case "tool.messages":
        return this.readMessages(params);
      case "tool.send":
        return this.toolSend(params);
      case "initialization.identity":
        return initializationIdentity(this);
      case "initialization.collect":
        return collectInitializationPage(this, params);
      case "auth.status": {
        if (!this.authTask) await this.checkAccount({ requireScopes: false });
        return { ...this.status(), app_id: this.config?.app_id || null, binding: this.bindingStatus() };
      }
      case "auth.start":
        return this.authorize(params);
      case "start":
        return this.start();
      case "complete": {
        if (
          !["completed", "failed", "cancelled", "pending_reply"].includes(params.outcome) ||
          typeof params.message_id !== "string" ||
          typeof params.bot_id !== "string"
        )
          throw fail(
            "INVALID_REQUEST",
            "A valid message completion is required",
          );
        const inbound = this.state.inbound(params.message_id);
        if (!inbound || inbound.bot_id !== params.bot_id)
          throw fail(
            "OWNER_MISMATCH",
            "Message completion does not belong to this employee bot",
          );
        const status = this.state.inboundStatus(params.message_id);
        if (
          !this.owns(inbound) ||
          !["dispatched", "answered", "uncertain"].includes(status) ||
          (params.outcome === "pending_reply" && this.routeFor(inbound)?.reply_mode !== "smart")
        )
          throw fail(
            "INBOUND_NOT_ACTIVE",
            "The original message is no longer being processed",
          );
        if (status === "dispatched") this.state.complete(
          params.message_id,
          params.outcome,
          String(params.error || "").slice(0, 500),
        );
        for (const [key, id] of this.inflight)
          if (id === params.message_id) this.inflight.delete(key);
        this.drain();
        return { message_id: params.message_id, outcome: params.outcome };
      }
      case "group.reconcile":
        return this.reconcile(params);
      case "session.target":
        return { peer_id: this.sessionSource(params).peer_id || "" };
      case "reply.states": {
        if (!Array.isArray(params.ids) || params.ids.length > 500)
          throw fail("INVALID_REQUEST", "Invalid review IDs");
        return Object.fromEntries(params.ids.map((id) => {
          const source = this.state.inbound(id);
          if (!source || source.bot_id !== params.bot_id || !this.owns(source))
            return [id, "cancelled"];
          const status = this.state.inboundStatus(id);
          return [id, status === "pending_reply" && source.review ? source.review : status];
        }));
      }
      case "reply.context":
        return this.replyContext(params);
      case "reply.decide":
        return this.review(params);
      case "send":
        return this.send(params);
      case "stop":
      case "shutdown":
        this.bindingVersion = randomUUID();
        this.running = false;
        this.generation += 1;
        clearTimeout(this.timer);
        for (const timer of this.quietTimers.values()) clearTimeout(timer);
        this.quietTimers.clear();
        terminateAllBufferedProcesses();
        this.currentStatus = "stopped";
        return this.status();
      default:
        throw fail("UNKNOWN_METHOD", "Unknown worker method");
    }
  }
}
