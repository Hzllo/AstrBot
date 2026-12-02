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
import { createHash } from "node:crypto";
import {
  runBufferedProcess,
  terminateAllBufferedProcesses,
} from "./process-runner.mjs";
import { TransportState } from "./transport-state.mjs";
import {
  comparePollingItems,
  toLarkSearchIso,
  pollFailureDelayMs,
} from "./polling.mjs";
import { planPollWindow } from "./reliability.mjs";
import {
  activateHumanTakeover,
  humanTakeoverStatus,
  evaluateHumanTakeover,
} from "./human-takeover.mjs";
import { SerialKeyQueue } from "./serial-key-queue.mjs";

export const REQUIRED_SCOPES = [
  "offline_access",
  "search:message",
  "im:message",
  "im:message.send_as_user",
  "im:message.p2p_msg:get_as_user",
  "im:message.group_msg:get_as_user",
  "im:resource",
];

function fail(code, message) {
  return Object.assign(new Error(message), { code, safe: true });
}
function errorMessage(error) {
  return error.safe === true ? error.message : "Feishu worker operation failed";
}

export class FeishuWorker {
  constructor(notify, runner = runBufferedProcess) {
    this.notify = notify;
    this.runner = runner;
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
    this.inflight = new Map();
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

  async cli(args, { input, user = false, timeoutMs = 45000 } = {}) {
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
    let stdout;
    try {
      ({ stdout } = await this.runner(
        this.config.cli_path,
        [...args, "--profile", this.config.profile],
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
      if (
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
      throw fail(error.code || "CLI_FAILED", "Feishu CLI command failed");
    }
    let result;
    try {
      result = JSON.parse(stdout);
    } catch {
      throw fail("CLI_INVALID_JSON", "Feishu CLI returned invalid JSON");
    }
    if (result.ok === false)
      throw fail("CLI_FAILED", "Feishu CLI rejected the request");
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
    if (
      !Array.isArray(params.allowed_chat_ids) ||
      params.allowed_chat_ids.length > 200 ||
      params.allowed_chat_ids.some((id) => !/^oc_[\w-]+$/.test(id))
    )
      throw fail(
        "INVALID_CONFIG",
        "Allowed chat IDs must be an explicit list of at most 200 chats",
      );
    if (!(await stat(params.cli_path)).isFile())
      throw fail("INVALID_CONFIG", "CLI path must be a file");
    await mkdir(params.data_dir, { recursive: true, mode: 0o700 });
    const configuration = {
      cli_path: params.cli_path,
      data_dir: params.data_dir,
      profile: params.profile,
      allowed_chat_ids: params.allowed_chat_ids,
      allow_all_chats: params.allow_all_chats === true,
      poll_interval_ms: params.poll_interval_ms ?? 30000,
    };
    if (
      !Number.isInteger(configuration.poll_interval_ms) ||
      configuration.poll_interval_ms < 30 ||
      configuration.poll_interval_ms > 60000
    )
      throw fail("INVALID_CONFIG", "Polling interval is invalid");
    this.state?.close();
    this.state = new TransportState(join(params.data_dir, "transport.sqlite"));
    this.config = configuration;
    await this.loadApplication();
    this.currentStatus = "unauthorized";
    this.account = null;
    this.scope = [];
    this.missingScopes = [];
    this.lastError = null;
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
    if (configuredApp && configuredApp !== params.app_id)
      throw fail(
        "ACCOUNT_CHANGED",
        "This instance already has a configured App ID; use its existing application",
      );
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

  async checkAccount() {
    if (!this.appReady) return this.status();
    const status = await this.cli(["auth", "status", "--json"]);
    const user = status.identities?.user;
    if (status.appId !== this.config.app_id || user?.available !== true) {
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
      this.running = false;
      this.currentStatus = "error";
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
    if (this.missingScopes.length) {
      this.running = false;
      this.currentStatus = "unauthorized";
      this.lastError = `Required employee permissions have not been granted: ${this.missingScopes.join(", ")}`;
      throw fail("MISSING_SCOPE", this.lastError);
    }
    this.account = {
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
      this.running = false;
      this.currentStatus = "error";
      throw fail(
        "ACCOUNT_CHANGED",
        "The authorized employee or tenant changed; create a separate employee instance",
      );
    }
    this.state.set("binding", this.account);
    if (this.currentStatus !== "running" && this.currentStatus !== "stopped")
      this.currentStatus = "authorized";
    this.lastError = this.state.uncertain()
      ? "Previous processing or delivery is uncertain; manual review is required"
      : null;
    return this.status();
  }

  allowed(chatId) {
    return (
      /^oc_[\w-]+$/.test(chatId || "") &&
      (this.config.allow_all_chats ||
        this.config.allowed_chat_ids.includes(chatId))
    );
  }

  async authorize() {
    if (this.initializingApp)
      throw fail("BUSY", "Application QR setup is still in progress");
    if (!this.appReady)
      throw fail("APP_REQUIRED", "Complete application QR setup first");
    if (this.running)
      throw fail("BUSY", "Stop the instance before authorizing");
    if (this.authTask)
      throw fail("BUSY", "Employee authorization is already in progress");
    const result = await this.cli([
      "auth",
      "login",
      "--scope",
      REQUIRED_SCOPES.join(" "),
      "--no-wait",
      "--json",
    ]);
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
    const generation = this.generation;
    this.authTask = this.cli(
      ["auth", "login", "--device-code", result.device_code, "--json"],
      { timeoutMs: Math.min(600000, result.expires_in * 1000) },
    )
      .then(async () => {
        if (generation !== this.generation) return;
        await this.checkAccount();
        this.notify("status", this.status());
      })
      .catch((error) => {
        if (generation !== this.generation) return;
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

  async fetchMessages(startMs, endMs) {
    const messages = [];
    let token = "";
    const seen = new Set();
    do {
      const args = [
        "im",
        "+messages-search",
        "--as",
        "user",
        "--query",
        "",
        "--sender-type",
        "user",
        "--start",
        toLarkSearchIso(new Date(startMs)),
        "--end",
        toLarkSearchIso(new Date(endMs)),
        "--page-size",
        "30",
        "--no-reactions",
        "--format",
        "json",
      ];
      if (!this.config.allow_all_chats)
        args.push("--chat-id", this.config.allowed_chat_ids.join(","));
      if (token) args.push("--page-token", token);
      const result = await this.cli(args, { user: true });
      const data = result.data;
      if (!Array.isArray(data?.messages) || data.notice)
        throw fail(
          "INCOMPLETE_SEARCH",
          "Message search is incomplete; polling cursor was retained",
        );
      messages.push(...data.messages);
      if (!data.has_more) break;
      if (!data.page_token || seen.has(data.page_token))
        throw fail("INCOMPLETE_SEARCH", "Message pagination did not complete");
      token = data.page_token;
      seen.add(token);
      if (seen.size > 100)
        throw fail(
          "INCOMPLETE_SEARCH",
          "Message window exceeded the pagination limit",
        );
    } while (true);
    return messages.sort(comparePollingItems);
  }

  async poll(generation, baseline = false) {
    await this.checkAccount();
    if (!this.running || generation !== this.generation) return;
    const now = Date.now();
    const cursor = this.state.get("cursor", now);
    if (!baseline && cursor < now - 86400000)
      throw fail(
        "POLL_GAP",
        "More than 24 hours of messages require manual review",
      );
    const window = baseline
      ? { startMs: now - 900000, endMs: now }
      : planPollWindow(cursor, now, {
          overlapMs: 180000,
          maxCatchupMs: 86400000,
          maxWindowMs: 900000,
        });
    const rows = await this.fetchMessages(window.startMs, window.endMs);
    for (const row of rows) {
      if (!this.running || generation !== this.generation) return;
      if (!row.message_id || !row.chat_id)
        throw fail(
          "INCOMPLETE_MESSAGE_METADATA",
          "Message metadata is incomplete; polling cursor was retained",
        );
      if (!this.allowed(row.chat_id) || this.state.has(row.message_id))
        continue;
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
      if (baseline) {
        this.state.add({ message_id: row.message_id }, "completed");
        continue;
      }
      const response = await this.cli(
        [
          "api",
          "GET",
          `/open-apis/im/v1/messages/${encodeURIComponent(row.message_id)}`,
          "--params",
          '{"user_id_type":"open_id"}',
          "--as",
          "user",
          "--format",
          "json",
        ],
        { user: true },
      );
      const detail = response.data?.items?.find(
        (item) => item.message_id === row.message_id,
      );
      if (
        !detail ||
        detail.chat_id !== row.chat_id ||
        !detail.sender?.id ||
        typeof detail.body?.content !== "string"
      )
        throw fail("INVALID_MESSAGE", "Message details could not be verified");
      const message = {
        message_id: detail.message_id,
        chat_id: detail.chat_id,
        chat_type: chatType,
        message_type: detail.msg_type,
        content: detail.body.content,
        sender_id: detail.sender.id,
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
        })),
        attachments: [],
      };
      if (
        !["p2p", "group"].includes(message.chat_type) ||
        !["text", "post", "image", "file"].includes(message.message_type) ||
        detail.deleted ||
        detail.sender.sender_type !== "user"
      ) {
        this.state.add(message, "completed");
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
      if (
        humanTakeoverStatus(this.state.get(`takeover:${message.chat_id}`))
          .active ||
        (message.chat_type === "group" &&
          !message.mentions.some(
            (mention) => mention.id === this.account.open_id,
          ))
      ) {
        this.state.add(message, "completed");
        continue;
      }
      message.attachments = await this.downloadAttachments(message);
      if (message.parent_id) {
        try {
          const response = await this.cli(
            [
              "api",
              "GET",
              `/open-apis/im/v1/messages/${encodeURIComponent(message.parent_id)}`,
              "--params",
              '{"user_id_type":"open_id"}',
              "--as",
              "user",
              "--format",
              "json",
            ],
            { user: true },
          );
          const parent = response.data?.items?.find(
            (item) =>
              item.message_id === message.parent_id &&
              item.chat_id === message.chat_id &&
              !item.deleted,
          );
          if (!parent?.sender?.id || typeof parent.body?.content !== "string")
            throw fail("QUOTE_UNAVAILABLE", "Quoted message is unavailable");
          message.reply = {
            message_id: parent.message_id,
            sender_id: parent.sender.id,
            sender_name: parent.sender.name || "",
            content: parent.body.content,
            message_type: parent.msg_type,
          };
        } catch {
          this.lastError = `Quoted message is unavailable: ${message.parent_id}`;
          this.notify("status", this.status());
        }
      }
      this.state.add(message);
    }
    if (!this.running || generation !== this.generation) return;
    this.state.set("cursor", window.endMs);
    this.state.set("initialized", true);
    this.drain();
    await this.retryDeliveries();
  }

  drain() {
    if (!this.running) return;
    for (const message of this.state.pending()) {
      if (
        !this.allowed(message.chat_id) ||
        humanTakeoverStatus(this.state.get(`takeover:${message.chat_id}`))
          .active
      ) {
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
      this.state.mark(message.message_id, "dispatched");
      this.inflight.set(key, message.message_id);
      this.notify("inbound", message);
    }
  }

  schedule(generation, failures = 0) {
    if (!this.running || generation !== this.generation) return;
    this.timer = setTimeout(
      async () => {
        try {
          await this.poll(generation);
          this.schedule(generation);
        } catch (error) {
          if (!this.running || generation !== this.generation) return;
          this.lastError = errorMessage(error);
          if (
            [
              "AUTH_REQUIRED",
              "ACCOUNT_CHANGED",
              "MISSING_SCOPE",
              "IDENTITY_MISMATCH",
              "POLL_GAP",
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
        : this.config.poll_interval_ms,
    );
  }

  async start() {
    if (this.running) return this.status();
    if (
      !this.config ||
      (!this.config.allow_all_chats && !this.config.allowed_chat_ids.length)
    )
      throw fail("CHAT_SCOPE_REQUIRED", "Choose allowed chats before starting");
    await this.checkAccount();
    if (
      !this.account ||
      !["authorized", "stopped"].includes(this.currentStatus)
    )
      throw fail("AUTH_REQUIRED", "Authorize the employee first");
    this.running = true;
    const generation = ++this.generation;
    try {
      await this.poll(generation, !this.state.get("initialized", false));
    } catch (error) {
      this.running = false;
      throw error;
    }
    this.currentStatus = "running";
    if (this.state.uncertain())
      this.lastError =
        "Previous processing or delivery is uncertain; manual review is required";
    this.schedule(generation);
    return this.status();
  }

  async send(params) {
    if (!this.config || !this.allowed(params.chat_id))
      throw fail(
        "CHAT_NOT_ALLOWED",
        "Chat is outside this employee instance scope",
      );
    if (!this.running)
      throw fail("NOT_RUNNING", "Start the employee instance before sending");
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
    const payload = {
      kind: params.kind,
      chat_id: params.chat_id,
      thread_id: params.thread_id || "",
      reply_to: params.reply_to || "",
      inbound_id: params.inbound_id || "",
      text: params.kind === "text" ? params.text : "",
      path: params.kind === "text" ? "" : params.path,
    };
    const inbound =
      payload.inbound_id && this.state.inbound(payload.inbound_id);
    if (
      payload.inbound_id &&
      (!inbound ||
        inbound.chat_id !== payload.chat_id ||
        inbound.thread_id !== payload.thread_id)
    )
      throw fail(
        "INVALID_SEND",
        "Reply does not match its original inbound conversation",
      );
    if (payload.thread_id && !payload.reply_to)
      payload.reply_to =
        inbound?.message_id ||
        this.state.threadSource(payload.chat_id, payload.thread_id) ||
        "";
    if (payload.thread_id && !payload.reply_to)
      throw fail("INVALID_SEND", "A thread reply requires its source message");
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
        this.state.inboundStatus(payload.inbound_id) !== "dispatched"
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
      this.state.cancelSend(key);
      throw fail(
        "DELIVERY_CANCELLED",
        "The original message is no longer active",
      );
    }
    if (!this.running) throw fail("NOT_RUNNING", "Employee instance stopped");
    if (!this.allowed(payload.chat_id))
      throw fail(
        "CHAT_NOT_ALLOWED",
        "Chat is outside this employee instance scope",
      );
    if (
      humanTakeoverStatus(this.state.get(`takeover:${payload.chat_id}`)).active
    ) {
      this.state.cancelSend(key);
      throw fail(
        "HUMAN_TAKEOVER",
        "The employee is replying manually; automated delivery was cancelled",
      );
    }
  }

  async deliver(key) {
    const row = this.state.outbound(key);
    if (row.status === "confirmed")
      return { message_id: row.message_id, identity: "user" };
    if (row.status === "cancelled")
      throw fail("DELIVERY_CANCELLED", "Automated delivery was cancelled");
    if (row.status === "uncertain" || Date.now() - row.created >= 3500000) {
      this.state.uncertainSend(key);
      throw fail(
        "DELIVERY_UNCERTAIN",
        "Delivery exceeded the safe idempotency window; manual review is required",
      );
    }
    const payload = JSON.parse(row.payload);
    return this.sendQueue.run(
      `${payload.chat_id}:${payload.thread_id}`,
      async () => {
        const current = this.state.outbound(key);
        if (current.status === "confirmed")
          return { message_id: current.message_id, identity: "user" };
        this.assertDeliveryActive(key, payload);
        this.sending.add(key);
        try {
          await this.checkAccount();
          const args = [
            "im",
            payload.reply_to ? "+messages-reply" : "+messages-send",
            "--as",
            "user",
          ];
          if (payload.reply_to) args.push("--message-id", payload.reply_to);
          else args.push("--chat-id", payload.chat_id);
          if (payload.thread_id) args.push("--reply-in-thread");
          if (payload.kind === "text") args.push("--text", payload.text);
          else
            args.push(
              payload.kind === "image" ? "--image" : "--file",
              payload.staged_path,
            );
          args.push("--idempotency-key", key, "--format", "json");
          this.assertDeliveryActive(key, payload);
          const result = await this.cli(args, { user: true });
          const id = result.data?.message_id;
          if (!id)
            throw fail(
              "DELIVERY_UNCERTAIN",
              "Feishu did not confirm a sent message ID",
            );
          this.state.sent(key, id);
          const confirmation = { message_id: id, identity: "user" };
          this.notify("delivery", {
            ...confirmation,
            inbound_id: payload.inbound_id,
            idempotency_key: key,
          });
          this.drain();
          return confirmation;
        } catch (error) {
          this.state.sendFailed(key);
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
        }
      },
    );
  }

  async retryDeliveries() {
    for (const row of this.state.dueSends()) {
      if (!this.running || this.sending.has(row.key)) continue;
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
      case "configure":
        return this.configure(params);
      case "app.configure":
        return this.configureApp(params);
      case "auth.status": {
        if (this.authTask) return this.status();
        try {
          return await this.checkAccount();
        } catch (error) {
          if (error.code !== "MISSING_SCOPE") throw error;
          return this.status();
        }
      }
      case "auth.start":
        return this.authorize();
      case "start":
        return this.start();
      case "complete": {
        if (
          !["completed", "failed", "cancelled"].includes(params.outcome) ||
          typeof params.message_id !== "string"
        )
          throw fail(
            "INVALID_REQUEST",
            "A valid message completion is required",
          );
        this.state.complete(
          params.message_id,
          params.outcome,
          String(params.error || "").slice(0, 500),
        );
        for (const [key, id] of this.inflight)
          if (id === params.message_id) this.inflight.delete(key);
        this.drain();
        return { message_id: params.message_id, outcome: params.outcome };
      }
      case "send":
        return this.send(params);
      case "stop":
      case "shutdown":
        this.running = false;
        this.generation += 1;
        clearTimeout(this.timer);
        terminateAllBufferedProcesses();
        this.currentStatus = "stopped";
        return this.status();
      default:
        throw fail("UNKNOWN_METHOD", "Unknown worker method");
    }
  }
}
