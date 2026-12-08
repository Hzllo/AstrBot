// Read-only collectors for official larksuite/cli 1.0.100; see source.json.
import { mkdir, readFile, realpath, stat, chmod } from "node:fs/promises";
import { join, relative, isAbsolute, sep } from "node:path";
import { toLarkSearchIso } from "./polling.mjs";
const sources = new Set(["messages", "documents", "meetings"]);

function fail(code, message) {
  return Object.assign(new Error(message), { code, safe: true });
}

export function initializationFailure(detail, processCode = "") {
  if (processCode === "PROCESS_TIMEOUT") return "SOURCE_FAILED";
  if (
    /"subtype"\s*:\s*"(?:missing_scope|permission_denied|token_scope_insufficient|app_scope_not_applied)"/i.test(
      detail,
    )
  )
    return "SOURCE_UNAVAILABLE";
  if (
    /"subtype"\s*:\s*"(?:not_found|invalid_parameters|invalid_argument|invalid_response|protocol|representation_changed)"/i.test(
      detail,
    )
  )
    return "COLLECTION_FAILED";
  // Structured CLI failures outrank words appearing in resource titles or hints.
  if (
    /"subtype"\s*:\s*"(?:rate_limit|server_error|refresh_server_error|timeout|transport|dns|tls)"/i.test(
      detail,
    )
  )
    return "SOURCE_FAILED";
  if (
    /unauthori[sz]ed|token.*expir|credential.*expir|not.*logged|invalid.*token|unauthenticated/i.test(
      detail,
    )
  )
    return "AUTH_REQUIRED";
  if (
    /scope|permission|forbidden|access_denied|230027|9999167[29]/i.test(detail)
  )
    return "SOURCE_UNAVAILABLE";
  if (
    /network|timeout|timed.?out|rate.?limit|too many request|frequency.?limit|server.?error|connection.*(?:reset|refused|closed|abort)|ECONN(?:RESET|REFUSED|ABORTED)|ENOTFOUND|EAI_AGAIN|ETIMEDOUT|\b(?:429|500|502|503|504)\b/i.test(
      detail,
    )
  )
    return "SOURCE_FAILED";
  return "COLLECTION_FAILED";
}

function iso(value) {
  if (!value) return null;
  const number = Number(value);
  const date = new Date(
    Number.isFinite(number) && /^\d+$/.test(String(value))
      ? number * (number < 100_000_000_000 ? 1000 : 1)
      : value,
  );
  return Number.isFinite(date.getTime()) ? date.toISOString() : null;
}

function sourceUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" &&
      !url.username &&
      !url.password &&
      (!url.port || url.port === "443") &&
      /(^|\.)(feishu\.cn|larksuite\.com|larkoffice\.com)$/.test(url.hostname)
      ? url.href
      : null;
  } catch {
    return null;
  }
}

function page() {
  return {
    items: [],
    next_cursor: null,
    issues: [],
    discovered: 0,
    skipped: 0,
    failed: 0,
    // Numeric collection diagnostics only; never content, names or identifiers.
    stats: {},
  };
}

function count(result, key) {
  result.stats[key] = (result.stats[key] || 0) + 1;
}

function advancePage(result, checkpoint, data, field = "page_token") {
  const next = data[field];
  checkpoint.tokens ||= [];
  if (data.has_more === true) {
    if (
      typeof next === "string" &&
      next &&
      next !== checkpoint.page_token &&
      !checkpoint.tokens.includes(next)
    ) {
      checkpoint.tokens.push(next);
      checkpoint.page_token = next;
      return true;
    }
    result.issues.push({ code: "INCOMPLETE_PAGINATION", count: 1 });
  }
  checkpoint.page_token = "";
  checkpoint.tokens = [];
  return false;
}

const read = (worker, args) =>
  worker.cli([...args, "--as", "user", "--format", "json"], {
    user: true,
    initialization: true,
    timeoutMs: 8000,
  });

function issue(result, error) {
  if (
    ["AUTH_REQUIRED", "IDENTITY_MISMATCH", "ACCOUNT_CHANGED"].includes(
      error.code,
    )
  )
    throw error;
  if (
    error.code === "SOURCE_FAILED" ||
    initializationFailure(error.message || "", error.code) === "SOURCE_FAILED"
  )
    throw fail(
      "SOURCE_FAILED",
      "Initialization source temporarily failed; retry unfinished work",
    );
  result.issues.push({
    code:
      error.code === "SOURCE_UNAVAILABLE"
        ? "SOURCE_UNAVAILABLE"
        : "SOURCE_FAILED",
    count: 1,
  });
  result.failed += 1;
  return error.code || initializationFailure(error.message || "");
}

const token = (value) =>
  typeof value === "string" && /^[A-Za-z0-9][\w-]{0,255}$/.test(value);

function queueDocument(state, result, value, origin) {
  if (
    !["docx", "wiki", "doc"].includes(String(value.type).toLowerCase()) ||
    !token(value.token)
  ) {
    result.skipped += 1;
    return;
  }
  // Documents enter the window by last edit; creation time only when no edit time exists.
  // Only the lower bound applies: edits after task creation are fetched at their current version.
  const changed = iso(value.modified_at) || iso(value.created_at);
  if (!changed) {
    result.skipped += 1;
    result.issues.push({ code: "DOCUMENT_UNDATED", count: 1 });
    count(result, `documents_${origin}_undated`);
    return;
  }
  count(result, `documents_${origin}_dated`);
  if (changed < state.start_time) {
    result.skipped += 1;
    result.issues.push({ code: "OUTSIDE_WINDOW", count: 1 });
    count(result, `documents_${origin}_outside_window`);
    return;
  }
  state.document_tokens ||= [];
  if (
    state.document_tokens.includes(value.token) ||
    state.document_ids?.includes(value.token)
  ) {
    result.skipped += 1;
    return;
  }
  state.document_tokens.push(value.token);
  state.pending.push({
    token: value.token,
    title: String(value.title || "Document").replace(/<\/?h[b]?>/g, ""),
    url: sourceUrl(value.url),
    created_at: iso(value.created_at),
    modified_at: iso(value.modified_at),
  });
}

function beginDocumentTree(state) {
  state.has_more = false;
  state.stage = "drive";
  state.page_token = "";
  state.tokens = [];
  state.folders = [{ token: "", page_token: "" }];
  state.visited = [];
}

// Shortcut rows carry the shortcut's own times; one metadata query per folder page
// reads the targets' times. Without them the shortcut's times still apply.
async function shortcutTargetTimes(worker, files, result) {
  const docs = files
    .filter(
      (file) =>
        token(file.shortcut_info?.target_token) &&
        ["docx", "doc", "wiki"].includes(
          String(file.shortcut_info?.target_type).toLowerCase(),
        ),
    )
    .map((file) => ({
      doc_token: file.shortcut_info.target_token,
      doc_type: String(file.shortcut_info.target_type).toLowerCase(),
    }));
  const times = new Map();
  if (!docs.length) return times;
  try {
    const { data } = await read(worker, [
      "api",
      "POST",
      "/open-apis/drive/v1/metas/batch_query",
      "--data",
      JSON.stringify({ request_docs: docs.slice(0, 200) }),
    ]);
    for (const meta of Array.isArray(data?.metas) ? data.metas : [])
      if (meta?.latest_modify_time || meta?.create_time) {
        times.set(meta.doc_token, meta);
        count(result, "documents_drive_shortcut_target_time");
      }
  } catch (error) {
    if (
      ["AUTH_REQUIRED", "IDENTITY_MISMATCH", "ACCOUNT_CHANGED"].includes(
        error.code,
      )
    )
      throw error;
    count(result, "documents_drive_shortcut_target_unavailable");
  }
  return times;
}

async function discoverDocumentTree(worker, state, result) {
  if (state.stage === "drive") {
    const folder = state.folders[0];
    try {
      const { data } = await read(worker, [
        "api",
        "GET",
        "/open-apis/drive/v1/files",
        "--params",
        JSON.stringify({
          folder_token: folder.token,
          page_size: 200,
          ...(folder.page_token ? { page_token: folder.page_token } : {}),
        }),
      ]);
      if (!Array.isArray(data.files))
        throw fail("COLLECTION_FAILED", "Invalid Drive folder response");
      const targets = await shortcutTargetTimes(worker, data.files, result);
      for (const file of data.files) {
        if (file.type === "folder") {
          if (token(file.token) && !state.visited.includes(file.token)) {
            state.visited.push(file.token);
            state.folders.push({ token: file.token, page_token: "" });
          }
        } else {
          result.discovered += 1;
          // A shortcut enters the window by its target's time when Drive returns it.
          const target = targets.get(file.shortcut_info?.target_token);
          queueDocument(
            state,
            result,
            {
              token: file.shortcut_info?.target_token || file.token,
              type: file.shortcut_info?.target_type || file.type,
              title: file.name,
              url: file.url,
              created_at: target ? target.create_time : file.created_time,
              modified_at: target
                ? target.latest_modify_time
                : file.modified_time,
            },
            "drive",
          );
        }
      }
      if (!advancePage(result, folder, data, "next_page_token"))
        state.folders.shift();
    } catch (error) {
      issue(result, error);
      state.folders.shift();
    }
    if (!state.folders.length) {
      state.stage = "wiki_library";
      state.nodes = [];
      state.page_token = "";
    }
  } else if (state.stage === "wiki_library") {
    // Raw node listing needs the personal library's real space_id, as the CLI resolves it.
    try {
      const { data } = await read(worker, [
        "api",
        "GET",
        "/open-apis/wiki/v2/spaces/my_library",
      ]);
      if (!token(data?.space?.space_id))
        throw fail("COLLECTION_FAILED", "Invalid Wiki library response");
      state.nodes.push({
        space_id: data.space.space_id,
        parent: "",
        page_token: "",
      });
    } catch (error) {
      issue(result, error);
    }
    state.stage = "wiki_spaces";
  } else if (state.stage === "wiki_spaces") {
    const args = ["wiki", "+space-list", "--page-size", "50"];
    if (state.page_token) args.push("--page-token", state.page_token);
    try {
      const { data } = await read(worker, args);
      if (!Array.isArray(data.spaces))
        throw fail("COLLECTION_FAILED", "Invalid Wiki space response");
      for (const space of data.spaces)
        if (
          token(space.space_id) &&
          !state.nodes.some((node) => node.space_id === space.space_id)
        )
          state.nodes.push({
            space_id: space.space_id,
            parent: "",
            page_token: "",
          });
      if (!advancePage(result, state, data)) state.stage = "wiki_nodes";
    } catch (error) {
      issue(result, error);
      state.stage = "wiki_nodes";
    }
  } else if (state.stage === "wiki_nodes" && !state.nodes.length) {
    state.stage = "done";
  } else if (state.stage === "wiki_nodes") {
    const node = state.nodes[0];
    // The pinned CLI's `wiki +node-list` drops obj_edit_time/obj_create_time; the raw API keeps them.
    try {
      const { data } = await read(worker, [
        "api",
        "GET",
        `/open-apis/wiki/v2/spaces/${node.space_id}/nodes`,
        "--params",
        JSON.stringify({
          page_size: 50,
          ...(node.parent ? { parent_node_token: node.parent } : {}),
          ...(node.page_token ? { page_token: node.page_token } : {}),
        }),
      ]);
      if (!Array.isArray(data.items))
        throw fail("COLLECTION_FAILED", "Invalid Wiki node response");
      for (const item of data.items) {
        result.discovered += 1;
        queueDocument(
          state,
          result,
          {
            token: item.obj_token,
            type: item.obj_type,
            title: item.title,
            url: item.url,
            created_at: item.obj_create_time,
            modified_at: item.obj_edit_time,
          },
          "wiki",
        );
        const key = `${node.space_id}:${item.node_token}`;
        if (
          item.has_child === true &&
          token(item.node_token) &&
          !state.visited.includes(key)
        ) {
          state.visited.push(key);
          state.nodes.push({
            space_id: node.space_id,
            parent: item.node_token,
            page_token: "",
          });
        }
      }
      if (!advancePage(result, node, data)) state.nodes.shift();
    } catch (error) {
      issue(result, error);
      state.nodes.shift();
    }
    if (!state.nodes.length) state.stage = "done";
  } else throw fail("INVALID_REQUEST", "Invalid document discovery checkpoint");
}

async function collectDocuments(worker, state) {
  const result = page();
  state.pending ||= [];
  state.stage ||= "search";
  if (state.pending.length) {
    const document = state.pending.shift();
    if (!token(document.token))
      throw fail("INVALID_REQUEST", "Invalid document checkpoint");
    try {
      const { data } = await read(worker, [
        "docs",
        "+fetch",
        "--doc",
        document.token,
        "--doc-format",
        "markdown",
      ]);
      const value = data?.document;
      if (typeof value?.content !== "string" || !value.content.trim()) {
        result.skipped += 1;
        result.issues.push({ code: "DOCUMENT_BODY_UNAVAILABLE", count: 1 });
      } else {
        const id = token(value.document_id)
          ? value.document_id
          : document.token;
        state.document_ids ||= [];
        if (state.document_ids.includes(id)) result.skipped += 1;
        else {
          state.document_ids.push(id);
          result.items.push({
            source_id: `documents:${id}`,
            kind: "documents",
            title: document.title,
            text: value.content,
            url: document.url,
            created_at: document.created_at,
            modified_at: document.modified_at,
            sender_id: null,
            owner_authored: false,
            automation: false,
          });
        }
        if (value.tips)
          result.issues.push({ code: "DOCUMENT_PARTIAL", count: 1 });
      }
    } catch (error) {
      issue(result, error);
    }
  } else if (state.stage !== "search") {
    await discoverDocumentTree(worker, state, result);
  } else {
    const args = ["drive", "+search", "--query", "", "--page-size", "20"];
    if (state.page_token) args.push("--page-token", state.page_token);
    try {
      const { data } = await read(worker, args);
      if (!Array.isArray(data.results))
        throw fail(
          "COLLECTION_FAILED",
          "Document discovery returned no readable results",
        );
      result.discovered = data.results.length;
      for (const row of data.results) {
        const meta = row.result_meta || {};
        queueDocument(
          state,
          result,
          {
            token: meta.token,
            type: meta.doc_types || row.doc_type || "",
            title: row.title || row.title_highlighted,
            url: meta.url,
            created_at: meta.create_time,
            modified_at: meta.update_time,
          },
          "search",
        );
      }
      if (data.notice)
        result.issues.push({ code: "SEARCH_INCOMPLETE", count: 1 });
      state.has_more = advancePage(result, state, data);
      if (!state.has_more) beginDocumentTree(state);
    } catch (error) {
      issue(result, error);
      beginDocumentTree(state);
    }
  }
  if (
    state.pending.length ||
    state.has_more ||
    !["search", "done"].includes(state.stage)
  )
    result.next_cursor = state;
  return result;
}

async function initializationDirectory(worker) {
  const directory = join(
    await realpath(worker.config.data_dir),
    "initialization",
  );
  await mkdir(directory, { recursive: true, mode: 0o700 });
  if ((await realpath(directory)) !== directory)
    throw fail(
      "COLLECTION_FAILED",
      "Initialization directory must remain inside private account data",
    );
  return directory;
}

async function transcript(worker, path) {
  if (typeof path !== "string" || !path) return "";
  const root = await initializationDirectory(worker);
  const saved = await realpath(
    isAbsolute(path) ? path : join(worker.config.data_dir, path),
  );
  const local = relative(root, saved);
  if (
    !local ||
    local === ".." ||
    local.startsWith(`..${sep}`) ||
    isAbsolute(local)
  )
    throw fail(
      "COLLECTION_FAILED",
      "Transcript is outside the initialization directory",
    );
  const info = await stat(saved);
  if (!info.isFile() || info.size > 8 * 1024 * 1024)
    throw fail(
      "COLLECTION_FAILED",
      "Transcript is unavailable or exceeds the read limit",
    );
  await chmod(saved, 0o600);
  return readFile(saved, "utf8");
}

function enqueueMeeting(state, candidate) {
  if (!token(candidate.id)) return false;
  const key = `${candidate.type}:${candidate.id}`;
  if (state.seen.includes(key)) return false;
  state.seen.push(key);
  state.pending.push(candidate);
  return true;
}

async function collectMeetings(worker, state) {
  const result = page();
  state.pending ||= [];
  state.seen ||= [];
  state.stage ||= 0;
  if (state.pending.length) {
    const item = state.pending.shift();
    if (
      !token(item.id) ||
      !["minute", "meeting", "note", "document", "unified"].includes(item.type)
    )
      throw fail("INVALID_REQUEST", "Invalid meeting checkpoint");
    let text = "";
    try {
      if (item.type === "minute") {
        await initializationDirectory(worker);
        const { data } = await read(worker, [
          "minutes",
          "+detail",
          "--minute-tokens",
          item.id,
          "--summary",
          "--todo",
          "--chapter",
          "--keyword",
          "--transcript",
          "--output-dir",
          "./initialization",
          "--overwrite",
        ]);
        const minute = data.minutes?.find(
          (value) => value.minute_token === item.id,
        );
        if (minute?.note_id)
          enqueueMeeting(state, {
            type: "note",
            id: minute.note_id,
            title: item.title,
          });
        const artifacts = minute?.artifacts || {};
        const parts = [];
        if (artifacts.summary) parts.push(`AI summary\n${artifacts.summary}`);
        for (const key of ["todos", "chapters", "keywords"])
          if (artifacts[key]?.length)
            parts.push(`${key}\n${JSON.stringify(artifacts[key])}`);
        if (artifacts.transcript_file) {
          try {
            parts.push(
              `Transcript\n${await transcript(
                worker,
                artifacts.transcript_file,
              )}`,
            );
          } catch (error) {
            issue(result, error);
          }
        }
        text = parts.join("\n\n");
        if (minute?.error)
          issue(
            result,
            fail(
              minute.retryable === true
                ? "SOURCE_FAILED"
                : initializationFailure(minute.error),
              "Minute artifact was unavailable",
            ),
          );
        if (minute?.title) item.title = minute.title;
      } else if (item.type === "meeting") {
        const { data } = await read(worker, [
          "api",
          "GET",
          `/open-apis/vc/v1/meetings/${item.id}`,
          "--params",
          '{"query_mode":0,"with_participants":false}',
        ]);
        const meeting = data.meeting || {};
        if (meeting.note_id)
          enqueueMeeting(state, {
            type: "note",
            id: meeting.note_id,
            title: String(meeting.topic || item.title),
            created_at: iso(meeting.start_time),
          });
        for (const id of Object.values(data.related_artifacts || {}))
          enqueueMeeting(state, {
            type: "document",
            id,
            title: item.title,
            created_at: iso(meeting.start_time),
          });
        if (
          !meeting.note_id &&
          !Object.keys(data.related_artifacts || {}).length
        ) {
          result.skipped += 1;
          result.issues.push({
            code: "MEETING_ARTIFACTS_UNAVAILABLE",
            count: 1,
          });
        }
      } else if (item.type === "note") {
        const { data } = await read(worker, [
          "note",
          "+detail",
          "--note-id",
          item.id,
        ]);
        const note = data.note || {};
        const documents = [
          note.note_doc_token,
          ...(note.note_display_type === "normal"
            ? [note.verbatim_doc_token]
            : []),
          ...(note.shared_doc_tokens || []),
        ];
        for (const id of documents)
          enqueueMeeting(state, {
            type: "document",
            id,
            title: item.title,
            created_at: item.created_at || iso(note.create_time),
          });
        if (note.note_display_type === "unified")
          enqueueMeeting(state, {
            type: "unified",
            id: item.id,
            title: item.title,
            created_at: item.created_at,
          });
      } else if (item.type === "document") {
        const { data } = await read(worker, [
          "docs",
          "+fetch",
          "--doc",
          item.id,
          "--doc-format",
          "markdown",
        ]);
        if (typeof data.document?.content === "string")
          text = data.document.content;
      } else {
        await initializationDirectory(worker);
        const { data } = await read(worker, [
          "note",
          "+transcript",
          "--note-id",
          item.id,
          "--output",
          `./initialization/note-${item.id}.md`,
          "--overwrite",
        ]);
        text = await transcript(worker, data.transcript_file);
      }
      if (text.trim())
        result.items.push({
          source_id: `meetings:${item.type}:${item.id}`,
          kind: "meetings",
          title: String(item.title || "Meeting"),
          text,
          url: sourceUrl(item.url),
          created_at: iso(item.created_at),
          modified_at: null,
          sender_id: null,
          owner_authored: false,
          automation: false,
        });
      else if (["minute", "document", "unified"].includes(item.type))
        result.skipped += 1;
    } catch (error) {
      issue(result, error);
    }
  } else {
    const stages = [
      ["minutes", "+search", "--owner-ids", "me"],
      ["minutes", "+search", "--participant-ids", "me"],
      ["vc", "+search", "--participant-ids", state.open_id],
      ["vc", "+search", "--organizer-ids", state.open_id],
    ];
    const args = [
      ...stages[state.stage],
      "--start",
      toLarkSearchIso(new Date(state.start_time)),
      "--end",
      toLarkSearchIso(new Date(state.end_time)),
      "--page-size",
      "30",
    ];
    if (state.page_token) args.push("--page-token", state.page_token);
    try {
      const { data } = await read(worker, args);
      if (!Array.isArray(data.items))
        throw fail(
          "COLLECTION_FAILED",
          "Meeting discovery returned no readable results",
        );
      result.discovered = data.items.length;
      for (const value of data.items) {
        if (
          !enqueueMeeting(state, {
            type: state.stage < 2 ? "minute" : "meeting",
            id: state.stage < 2 ? value.token : value.id,
            title: String(value.display_info || "Meeting").replace(
              /<\/?h[b]?>/g,
              "",
            ),
            url: sourceUrl(value.meta_data?.app_link),
          })
        )
          result.skipped += 1;
      }
      if (data.notice)
        result.issues.push({ code: "SEARCH_INCOMPLETE", count: 1 });
      if (!advancePage(result, state, data)) {
        state.stage += 1;
      }
    } catch (error) {
      // Error type only, so collection diagnostics show whether minutes/vc accept the window.
      count(
        result,
        `meetings_${state.stage < 2 ? "minutes" : "vc"}_search_${issue(
          result,
          error,
        )}`,
      );
      state.stage += 1;
      state.page_token = "";
      state.tokens = [];
    }
  }
  if (state.pending.length || state.stage < 4) result.next_cursor = state;
  return result;
}

export async function initializationIdentity(worker) {
  const unavailable = {
    authorized: false,
    tenant_key: "",
    open_id: "",
    name: "",
  };
  if (!worker.appReady) return unavailable;
  const status = await worker.cli(["auth", "status", "--json"], {
    initialization: true,
    timeoutMs: 8000,
  });
  if (
    status.appId !== worker.config.app_id ||
    status.identities?.user?.available !== true
  )
    return unavailable;
  const { data } = await read(worker, [
    "api",
    "GET",
    "/open-apis/authen/v1/user_info",
  ]);
  const binding = worker.state.get("binding");
  if (
    !/^ou_[\w-]+$/.test(data?.open_id || "") ||
    !/^[\w-]{1,128}$/.test(data?.tenant_key || "") ||
    data.open_id !== status.identities.user.openId ||
    (binding &&
      (binding.open_id !== data.open_id ||
        binding.tenant_key !== data.tenant_key))
  )
    throw fail("IDENTITY_MISMATCH", "The bound employee identity changed");
  return {
    authorized: true,
    tenant_key: data.tenant_key,
    open_id: data.open_id,
    name: String(data.name || "").slice(0, 200),
  };
}

export async function collectInitializationPage(
  worker,
  { source, cursor = null, start_time, end_time },
) {
  const fixed = (value) =>
    typeof value === "string" && /(?:Z|[+-]\d{2}:\d{2})$/.test(value)
      ? iso(value)
      : null;
  const fixedStart = fixed(start_time);
  const fixedEnd = fixed(end_time);
  if (
    !sources.has(source) ||
    !fixedStart ||
    !fixedEnd ||
    fixedStart >= fixedEnd ||
    (cursor !== null &&
      (!cursor || typeof cursor !== "object" || Array.isArray(cursor)))
  )
    throw fail(
      "INVALID_REQUEST",
      "A valid initialization source, cursor and fixed time window are required",
    );
  const identity = await initializationIdentity(worker);
  if (!identity.authorized)
    throw fail(
      "AUTH_REQUIRED",
      "Authorize the bound employee before initialization",
    );
  if (
    cursor &&
    (cursor.source !== source ||
      cursor.open_id !== identity.open_id ||
      cursor.tenant_key !== identity.tenant_key)
  )
    throw fail(
      "IDENTITY_MISMATCH",
      "The initialization cursor belongs to another employee",
    );
  if (
    cursor &&
    (cursor.start_time !== fixedStart || cursor.end_time !== fixedEnd)
  )
    throw fail(
      "INVALID_REQUEST",
      "The initialization time window must remain fixed",
    );
  const state = cursor
    ? structuredClone(cursor)
    : {
        source,
        open_id: identity.open_id,
        tenant_key: identity.tenant_key,
        page_token: "",
      };
  state.start_time = fixedStart;
  state.end_time = fixedEnd;
  const result = page();
  if (source === "documents") return collectDocuments(worker, state);
  if (source === "meetings") return collectMeetings(worker, state);
  if (source !== "messages") return result;
  const args = [
    "im",
    "+messages-search",
    "--query",
    "",
    "--start",
    toLarkSearchIso(new Date(fixedStart)),
    "--end",
    toLarkSearchIso(new Date(fixedEnd)),
    "--page-size",
    "30",
    "--no-reactions",
  ];
  if (state.page_token) args.push("--page-token", state.page_token);
  try {
    const { data } = await read(worker, args);
    if (data.notice)
      result.issues.push({ code: "SEARCH_INCOMPLETE", count: 1 });
    if (!Array.isArray(data.messages)) {
      // The CLI hides mget failures in an ID-only success response.
      if (
        (Array.isArray(data.message_ids) && data.message_ids.length > 0) ||
        data.note === "failed to fetch message details, returning ID list only"
      )
        throw fail("SOURCE_FAILED", "Message details were unavailable");
      result.issues.push({ code: "MESSAGE_BODY_UNAVAILABLE", count: 1 });
      result.failed += 1;
    } else {
      result.discovered = data.messages.length;
      for (const message of data.messages) {
        if (
          !/^om_[\w-]+$/.test(message.message_id || "") ||
          message.deleted ||
          typeof message.content !== "string" ||
          !message.content.trim()
        ) {
          result.skipped += 1;
          continue;
        }
        const sender = message.sender?.id || null;
        // Search output (CLI 1.0.100) carries thread_id, or reply_to when the reply is outside a thread; never root_id.
        const chatType =
          message.chat_type === "topic" ? "group" : message.chat_type;
        result.items.push({
          source_id: `messages:${message.message_id}`,
          kind: source,
          title: String(message.chat_name || "Message"),
          text: message.content,
          url: sourceUrl(message.message_app_link),
          created_at: iso(message.create_time),
          modified_at: iso(message.update_time),
          sender_id: sender,
          owner_authored:
            sender === identity.open_id &&
            message.sender?.sender_type === "user" &&
            message.msg_type !== "merge_forward" &&
            !/<quote\b|<blockquote\b|^>/im.test(message.content),
          automation: worker.state.isConfirmedOutbound(message.message_id),
          context_id: String(message.chat_id || ""),
          chat_type: ["p2p", "group"].includes(chatType) ? chatType : null,
          chat_name: chatType === "group" ? message.chat_name || null : null,
          sender_name: message.sender?.name || null,
          thread_id: message.thread_id || null,
          parent_id: message.reply_to || null,
          peer_id:
            chatType === "p2p" ? message.chat_partner?.open_id || null : null,
        });
      }
    }
    if (advancePage(result, state, data)) result.next_cursor = state;
  } catch (error) {
    issue(result, error);
  }
  return result;
}
