// Transport-only extraction of James/AIPRO src/state.mjs; see source.json.
import { DatabaseSync } from "node:sqlite";
import { messageTime } from "./polling.mjs";

export class TransportState {
  constructor(path) {
    this.db = new DatabaseSync(path);
    this.db
      .exec(`PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL; PRAGMA busy_timeout=5000;
      CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY,value TEXT NOT NULL);
      CREATE TABLE IF NOT EXISTS inbox(id TEXT PRIMARY KEY,payload TEXT NOT NULL,status TEXT NOT NULL,error TEXT NOT NULL DEFAULT '');
      CREATE INDEX IF NOT EXISTS inbox_chat ON inbox(json_extract(payload,'$.chat_id'),json_extract(payload,'$.thread_id'));
      CREATE INDEX IF NOT EXISTS inbox_parent ON inbox(json_extract(payload,'$.parent_id')) WHERE json_extract(payload,'$.manual_reply')=1;
      CREATE TABLE IF NOT EXISTS outbound(key TEXT PRIMARY KEY,payload TEXT NOT NULL,status TEXT NOT NULL,message_id TEXT NOT NULL DEFAULT '',created INTEGER NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,next_at INTEGER NOT NULL DEFAULT 0);
      UPDATE outbound SET status='uncertain' WHERE status='sending' OR (status='pending' AND attempts=0);
      UPDATE inbox SET status='uncertain',error='Worker stopped before host completion; Agent was not replayed' WHERE status='dispatched'
        OR (status='awaiting_delivery' AND id IN (SELECT json_extract(payload,'$.inbound_id') FROM outbound WHERE status='uncertain'));`);
  }
  get(key, fallback = null) {
    const row = this.db
      .prepare("SELECT value FROM settings WHERE key=?")
      .get(key);
    return row ? JSON.parse(row.value) : fallback;
  }
  set(key, value) {
    this.db
      .prepare(
        "INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      )
      .run(key, JSON.stringify(value));
  }
  add(message, status = "pending") {
    const payload = status === "pending" && message.queued_at == null
      ? { ...message, queued_at: Date.now() }
      : message;
    return (
      this.db
        .prepare("INSERT OR IGNORE INTO inbox(id,payload,status) VALUES(?,?,?)")
        .run(payload.message_id, JSON.stringify(payload), status).changes === 1
    );
  }
  has(id) {
    return Boolean(this.db.prepare("SELECT 1 FROM inbox WHERE id=?").get(id));
  }
  mark(id, status, error = "") {
    this.db
      .prepare("UPDATE inbox SET status=?,error=? WHERE id=?")
      .run(status, error, id);
  }
  pending() {
    return this.db
      .prepare(
        "SELECT id,payload FROM inbox WHERE status='pending' ORDER BY rowid",
      )
      .all()
      .map((row) => JSON.parse(row.payload));
  }
  pendingBatch(source) {
    return this.db
      .prepare(`SELECT payload FROM inbox WHERE status='pending'
        AND json_extract(payload,'$.chat_id')=?
        AND json_extract(payload,'$.thread_id')=?
        AND json_extract(payload,'$.bot_id')=?
        AND json_extract(payload,'$.activation_at')=?
        ORDER BY rowid`)
      .all(source.chat_id, source.thread_id, source.bot_id, source.activation_at)
      .map((row) => JSON.parse(row.payload));
  }
  dispatch(source, batch = [source]) {
    if (source.review) {
      // A rate-limited draft became stale. Only request a decision, never regenerate it.
      this.mark(source.message_id, "dispatched");
      return { ...source, attachments: [] };
    }
    // Only verified transport rows from this activation, never local ChatUI turns.
    const rows = this.db.prepare(`SELECT payload FROM inbox
      WHERE json_extract(payload,'$.chat_id')=? AND json_extract(payload,'$.thread_id')=?
        AND json_extract(payload,'$.bot_id')=? AND json_extract(payload,'$.activation_at')=?
        AND json_extract(payload,'$.message_type')='text' AND id<>?
      ORDER BY CAST(json_extract(payload,'$.create_time') AS INTEGER) DESC, rowid DESC LIMIT 8`)
      .all(source.chat_id, source.thread_id, source.bot_id, source.activation_at, source.message_id)
      .map(row => JSON.parse(row.payload)).reverse();
    const recent = [];
    for (const item of rows) {
      let text;
      try { text = JSON.parse(item.content).text; } catch { continue; }
      const created = messageTime(item);
      if (!created || typeof text !== "string" || !text.trim()) continue;
      recent.push({
        message_id: item.message_id, time: new Date(created).toISOString(),
        sender: item.sender_name || "", text: text.slice(0, 600),
        mine: item.sender_id === source.self_id, same_sender: item.sender_id === source.sender_id,
        parent: item.parent_id,
      });
    }
    source.seen = recent.map(row => row.message_id);
    const batchIds = [...new Set(batch.map((item) => item.message_id))];
    source.batch_message_ids = batchIds;
    this.db.exec("BEGIN IMMEDIATE");
    try {
      const placeholders = batchIds.map(() => "?").join(",");
      this.db
        .prepare(`UPDATE inbox SET status='dispatched' WHERE id IN (${placeholders})`)
        .run(...batchIds);
      this.db
        .prepare("UPDATE inbox SET status='dispatched',payload=? WHERE id=?")
        .run(JSON.stringify(source), source.message_id);
      this.db.exec("COMMIT");
    } catch (error) {
      this.db.exec("ROLLBACK");
      throw error;
    }
    return { ...source, recent };
  }
  holdReply(key, source, reviewed) {
    const ids = source.batch_message_ids?.length
      ? source.batch_message_ids
      : [source.message_id];
    const placeholders = ids.map(() => "?").join(",");
    const nextStatus = reviewed ? "pending_reply" : "pending";
    this.db.exec("BEGIN IMMEDIATE");
    try {
      this.db.prepare(`UPDATE inbox SET payload=?,
        status=CASE WHEN status='dispatched' THEN status ELSE ? END
        WHERE id=? AND status IN ('dispatched','awaiting_delivery')`)
        .run(JSON.stringify(source), reviewed ? "pending_reply" : "pending", source.message_id);
      this.db
        .prepare(`UPDATE inbox SET status=? WHERE id IN (${placeholders})
          AND status IN ('awaiting_delivery','pending_reply')`)
        .run(nextStatus, ...ids);
      this.finishSend(key, "cancelled");
      this.db.exec("COMMIT");
    } catch (error) {
      this.db.exec("ROLLBACK");
      throw error;
    }
  }
  answeredByOwner(message) {
    return Boolean(this.db.prepare(`SELECT 1 FROM inbox
      WHERE json_extract(payload,'$.parent_id')=? AND json_extract(payload,'$.chat_id')=?
        AND json_extract(payload,'$.manual_reply')=1`).get(message.message_id, message.chat_id));
  }
  cancelPending(error, chat) {
    return Number(
      this.db
        .prepare(`UPDATE inbox SET status='cancelled',error=? WHERE status='pending' AND
          ((?='' AND json_extract(payload,'$.chat_type')='p2p') OR json_extract(payload,'$.chat_id')=?)`)
        .run(error, chat, chat).changes,
    );
  }
  configureRoutes(activations, isActive) {
    this.db.exec("BEGIN IMMEDIATE");
    try {
      this.set("route_activations", activations);
      // Pin each existing group's starting point before private polling advances the shared cursor.
      if (this.get("initialized")) {
        const shared = this.get("cursor", 0);
        for (const [id, { activated_at: activation }] of Object.entries(activations)) {
          if (id.startsWith("oc_") && this.get("group:" + id)?.activation !== activation)
            this.set("group:" + id, { activation, since: activation, cursor: Math.max(activation, shared) });
        }
      }
      for (const row of this.db
        .prepare(
          "SELECT id,payload FROM inbox WHERE status IN ('pending','dispatched','awaiting_delivery','pending_reply')",
        )
        .all()) {
        if (!isActive(JSON.parse(row.payload))) this.mark(row.id, "cancelled");
      }
      for (const row of this.db
        .prepare("SELECT key,payload FROM outbound WHERE status='pending'")
        .all()) {
        if (!isActive(JSON.parse(row.payload))) this.finishSend(row.key, "cancelled");
      }
      this.db.exec("COMMIT");
    } catch (error) {
      this.db.exec("ROLLBACK");
      throw error;
    }
  }
  uncertain() {
    return Number(
      this.db
        .prepare(
          "SELECT (SELECT count(*) FROM inbox WHERE status='uncertain')+(SELECT count(*) FROM outbound WHERE status='uncertain') AS count",
        )
        .get().count,
    );
  }
  complete(id, outcome, error) {
    if (outcome === "cancelled")
      this.db
        .prepare(
          "UPDATE outbound SET status='cancelled' WHERE json_extract(payload,'$.inbound_id')=? AND status='pending'",
        )
        .run(id);
    const waiting = this.db
      .prepare(
        "SELECT 1 FROM outbound WHERE json_extract(payload,'$.inbound_id')=? AND status IN ('pending','sending')",
      )
      .get(id);
    const source = this.inbound(id);
    const ids = source?.batch_message_ids?.length
      ? source.batch_message_ids
      : [id];
    const status = waiting ? "awaiting_delivery" : outcome;
    const placeholders = ids.map(() => "?").join(",");
    this.db
      .prepare(`UPDATE inbox SET status=?,error=? WHERE id IN (${placeholders})`)
      .run(status, error, ...ids);
  }
  manualReply(message) {
    // An explicit quote wins. Unquoted group chatter cannot identify a question.
    const rows = this.db.prepare(
      "SELECT id,payload FROM inbox WHERE status IN ('pending','dispatched','pending_reply','awaiting_delivery') AND json_extract(payload,'$.chat_id')=?",
    ).all(message.chat_id).filter(({ id, payload }) => {
      if (message.parent_id) return id === message.parent_id;
      const source = JSON.parse(payload);
      return (message.chat_type === "p2p" || message.thread_id) &&
        source.thread_id === message.thread_id && messageTime(source) <= messageTime(message);
    });
    if (rows.length === 1) this.mark(rows[0].id, "answered");
  }
  inbound(id) {
    const row = this.db.prepare("SELECT payload FROM inbox WHERE id=?").get(id);
    return row ? JSON.parse(row.payload) : null;
  }
  inboundStatus(id) {
    return this.db.prepare("SELECT status FROM inbox WHERE id=?").get(id)
      ?.status;
  }
  threadSource(botId, chatId, threadId) {
    return (
      this.db
        .prepare(
          "SELECT id FROM inbox WHERE json_extract(payload,'$.bot_id')=? AND json_extract(payload,'$.chat_id')=? AND coalesce(json_extract(payload,'$.thread_id'),'')=? ORDER BY rowid DESC LIMIT 1",
        )
        .get(botId, chatId, threadId)?.id || ""
    );
  }
  outbound(key) {
    return this.db.prepare("SELECT * FROM outbound WHERE key=?").get(key);
  }
  queueSend(key, payload) {
    this.db
      .prepare(
        "INSERT INTO outbound(key,payload,status,created) VALUES(?,?,'pending',?)",
      )
      .run(key, JSON.stringify(payload), Date.now());
  }
  dueSends() {
    return this.db
      .prepare(
        "SELECT * FROM outbound WHERE status='pending' AND json_extract(payload,'$.tool') IS NULL AND next_at<=? ORDER BY created",
      )
      .all(Date.now());
  }
  sending(key) {
    return this.db.prepare("UPDATE outbound SET status='sending' WHERE key=? AND status='pending'").run(key).changes === 1;
  }
  finishSend(key, status, id = "") {
    // A route change or a reply correction may already own the outer transaction.
    this.db.exec("SAVEPOINT delivery");
    try {
      const row = this.db.prepare(`UPDATE outbound SET status=?,message_id=?
        WHERE key=? AND status IN ('pending','sending')
        RETURNING json_extract(payload,'$.inbound_id') AS inbound`).get(status, id, key);
      if (row?.inbound) {
        const outcome = status === "confirmed" ? "completed" : status;
        const source = this.inbound(row.inbound);
        const ids = source?.batch_message_ids?.length
          ? source.batch_message_ids
          : [row.inbound];
        const placeholders = ids.map(() => "?").join(",");
        this.db.prepare(`UPDATE inbox SET status=? WHERE id IN (${placeholders})
          AND (status='awaiting_delivery' OR (status='dispatched' AND ?='uncertain'))
          AND (?<>'completed' OR NOT EXISTS (
            SELECT 1 FROM outbound WHERE json_extract(payload,'$.inbound_id')=?
              AND status IN ('pending','sending')))`)
          .run(outcome, ...ids, outcome, outcome, row.inbound);
      }
      this.db.exec("RELEASE delivery");
    } catch (error) {
      this.db.exec("ROLLBACK TO delivery; RELEASE delivery");
      throw error;
    }
  }
  hasPendingDelivery(chatId, threadId) {
    return Boolean(
      this.db
        .prepare(
          "SELECT 1 FROM outbound WHERE status IN ('pending','sending') AND json_extract(payload,'$.chat_id')=? AND json_extract(payload,'$.thread_id')=?",
        )
        .get(chatId, threadId),
    );
  }
  sendFailed(key) {
    const row = this.outbound(key);
    this.db
      .prepare("UPDATE outbound SET status='pending',attempts=attempts+1,next_at=? WHERE key=?")
      .run(
        Date.now() + Math.min(60000, 1000 * 2 ** Math.min(row.attempts, 6)),
        key,
      );
  }
  isConfirmedOutbound(messageId) {
    return Boolean(
      this.db
        .prepare(
          "SELECT 1 FROM outbound WHERE message_id=? AND status='confirmed'",
        )
        .get(messageId),
    );
  }
  isEcho(message) {
    if (this.isConfirmedOutbound(message.message_id)) return true;
    let text = "";
    try {
      text = JSON.parse(message.content).text || "";
    } catch {
      return false;
    }
    return Boolean(
      text &&
        this.db
          .prepare(
            "SELECT 1 FROM outbound WHERE created>? AND json_extract(payload,'$.chat_id')=? AND json_extract(payload,'$.text')=?",
          )
          .get(Date.now() - 600000, message.chat_id, text),
    );
  }
  close() {
    this.db.close();
  }
}
