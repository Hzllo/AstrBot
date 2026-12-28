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
    return (
      this.db
        .prepare("INSERT OR IGNORE INTO inbox(id,payload,status) VALUES(?,?,?)")
        .run(message.message_id, JSON.stringify(message), status).changes === 1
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
  dispatch(source) {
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
    this.db.prepare("UPDATE inbox SET status='dispatched',payload=? WHERE id=?")
      .run(JSON.stringify(source), source.message_id);
    return { ...source, recent };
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
        if (!isActive(JSON.parse(row.payload))) this.cancelSend(row.key);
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
    this.mark(id, waiting ? "awaiting_delivery" : outcome, error);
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
  sent(key, id) {
    this.db
      .prepare(
        "UPDATE outbound SET status='confirmed',message_id=? WHERE key=?",
      )
      .run(id, key);
    const inboundId = JSON.parse(this.outbound(key).payload).inbound_id;
    if (
      inboundId &&
      !this.db
        .prepare(
          "SELECT 1 FROM outbound WHERE json_extract(payload,'$.inbound_id')=? AND status IN ('pending','sending')",
        )
        .get(inboundId)
    )
      this.db
        .prepare(
          "UPDATE inbox SET status='completed' WHERE id=? AND status='awaiting_delivery'",
        )
        .run(inboundId);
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
  uncertainSend(key) {
    this.db
      .prepare("UPDATE outbound SET status='uncertain' WHERE key=?")
      .run(key);
  }
  cancelSend(key) {
    this.db
      .prepare("UPDATE outbound SET status='cancelled' WHERE key=?")
      .run(key);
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
