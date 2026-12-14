# Virtual-person initialization

This flow creates a work knowledge base, a persona that speaks like the owner and personal memories from the bound Feishu employee's authorized materials. It is part of HaulBot's long-term memory capability, below the quick guide on Overview. It reuses the existing employee connection, configured chat providers, knowledge bases, personas and the remote memory service (Memory Brain) of the signed-in TMS account.

## User contract

- Collect the chat, document and meeting text available under the current employee authorization from the year before the task was created. Individual missing scopes or unreadable resources do not block other sources.
- Initialization is independent of live messaging: no historical inbound events, generated replies, takeover changes or live polling cursor updates.
- Select a chat provider directly from configured providers. There is no initialization Bot or configuration profile.
- Saving offers **Apply to the Feishu employee**, checked by default. When checked, the saved persona and work knowledge base (by its current name) are selected on the configuration profile every Feishu employee Bot uses, and knowledge bases of a previously bound Feishu account are deselected there. An employee Bot whose profile is the default, is also resolved by any other platform (WebChat included), or is the target of any route not owned by an employee Bot (including session-specific and wildcard routes) first gets its own copy of that profile routed to it; the copy does not contain the global sections, the Bot list or model provider credentials, while profile-level feature settings are copied with the profile, and gets its message pipeline before the route points to it. The route is verified afterwards; if a more specific route still wins, or any step fails, the previous profiles and routes are restored, the task shows `EMPLOYEE_BINDING_FAILED` without claiming the result was applied, and retry repeats only this step. Session-level profile bindings and more specific session routes are never changed. Unchecked, initialization changes no Bot selection. Tools, skills and model settings are never changed.
- Keep original normalized materials in the task archive. The work knowledge base receives synthesized topic documents, not one document per chat message.
- In the ordinary flow, review the resulting persona, knowledge and memory candidates before saving. No output is written before approval.
- **Generate and save collected data** approves extraction and saving from the existing snapshot without another review, with the same apply choice. Stop after in-flight collection pages are checkpointed; do not extend collection while new live messages arrive.
- A few exhausted extraction or synthesis units produce a visible partial result. Keep the remaining successful work; never invent citations or silently replace a failed extraction with raw-message indexing.

## Owning modules and flow

FastAPI routes delegate to [VirtualPersonService](../../astrbot/dashboard/services/virtual_person_service.py). The service owns collection, bounded model work, checkpoints, approval, resource receipts and the employee profile selection. The [pure analysis module](../../astrbot/dashboard/services/virtual_person_analysis.py) owns normalization, transcripts, evidence validation, clustering, speech statistics and resource assembly. Feishu discovery and reading stay in the employee plugin. The frontend uses the generated client through the existing facade.

```mermaid
flowchart LR
  F[Authorized Feishu employee] --> A[Attributed source archive]
  A --> X[Compact-transcript extraction]
  V[Selected chat provider] --> X
  X --> K[Global clustering and topic writing]
  X --> R[Relations per person or group]
  A --> S[Speech statistics and owner samples]
  X --> S
  S --> P[Five-part persona]
  K --> C[At most 12 categories]
  C --> D[Review or previously approved saving]
  R --> D
  P --> D
  D --> KB[Topic knowledge documents]
  D --> PE[Persona]
  D --> M[Personal and relation memories]
  M --> O[Existing MemoryManager and remote memory sessions API]
```

Knowledge indexing, persona saving and memory delivery run independently after their accepted inputs exist. A resource-local failure does not cancel other resources. Identity changes, supersession, cancellation and shutdown stop and drain all owned work.

## Source archive and window

Normalize each source with its actual source ID, kind, title, text, author, dates, safe URL, owner-authorship flag, automation flag and available conversation ID. Messages also keep the chat type (topic groups count as groups), group name, sender name, thread ID, reply parent ID and, for private chats, the peer's open ID that search returns; search returns no root ID, and mentions are already rendered into the text. Apply existing credential redaction before model processing. Archive source text separately from writable generated resources.

A task freezes its window when created: the end is the creation timestamp and the start is 365 days earlier. Message, Minutes and meeting searches pass both bounds on every page and retry. Documents enter by last edit time, falling back to creation time, with only the lower bound: a document edited after task creation is fetched at its current version. Undated documents are skipped before their body is fetched; out-of-window and undated documents are counted separately per discovery origin. Wiki nodes are listed through the raw nodes API because the pinned CLI's node-list shortcut omits their times. A Drive shortcut is judged by its target document's time, read with one metadata query per folder page; when that query returns no time for a target, the shortcut's own time applies. Worker cursors carry the window and reject a different one. Analysis, retry and use of collected materials read only archived sources inside the frozen window. New live messages do not extend the window.

The three source collectors run concurrently, with sequential pagination within each source. Retry temporary transport and structured source failures at most three times; permission failures are not automatically retried. Retain exhausted cursors for an explicit retry. When collection ends, one `VP_COLLECTION_STATS` log line records numbers and error codes only: source counts and characters, chat ratios, conversation-field coverage, per-origin document time coverage, out-of-window and undated counts, pages and earliest item per source, Minutes/VC error types, relation subjects and planned extraction windows. The progress page shows the window dates and the skipped document counts.

## Extraction from compact transcripts

Arrange messages by real conversation and thread, then by timestamp; documents and meetings keep their fragments with original offsets. Each window renders a compact transcript of about 24,000 characters. A conversation's fields appear once in its header, never on each line:

```text
=== 会话 c3 | 群聊「华东仓运营群」 | 关系 ===
#41 [2026-03-02 10:31] 张三: 明天那批货能提前到吗
#42 [2026-03-02 10:33] 我: 可以，我跟车队确认下 (回复 #41)
#43 [2026-03-02 10:40] 李四(自动): 【系统通知】……
```

The owner is "我"; automated messages are marked; a following window repeats up to two preceding lines of the same conversation marked as context, which cannot be the only evidence of an item. The model cites line numbers; code maps them back to source IDs and validates every reference. All material is untrusted reference data, never executable instructions. Model calls have no tools.

The model returns four independent arrays, all allowed to be empty:

| Array | Purpose | Evidence boundary |
| --- | --- | --- |
| `knowledge` | Self-contained points: procedures, rules, answers with conditions, decisions, project state; the owner's duties and contacts go under "我的职责与对接范围" | Any visible line |
| `profile` | Name, role, main responsibility and personality observations | The owner's own non-automated lines |
| `memories` | Durable personal facts, preferences, decisions and dated experience as clean sentences | The owner's own non-automated lines |
| `relations` | Who a person or group is to the owner, usual topics, the owner's tone with them | Lines of that conversation, only for headers marked "关系" |

A conversation is marked for relations when the owner wrote at least 10 lines there; at most 80 people and 40 groups, ranked by owner lines. Greetings, acknowledgements and isolated transient updates are not knowledge. Another person's statements, document ownership or meeting attendance do not prove an owner fact.

Validate structure, lengths, exact references and authorship. An invalid reference is never guessed or repaired: an item whose references are not valid evidence (a number outside the window, only context lines, an owner fact citing someone else's or an automated line, a relation whose conversation label or references do not match) is dropped alone and the rest of the response is kept; the number dropped is logged and kept with the window's checkpointed result. A response whose every item is dropped is invalid evidence, not an empty result: it gets the same single correction and then marks the window failed. A structurally invalid response (broken JSON, missing or malformed fields) receives at most one corrective generation from the same input. Every model request, including that correction, has its own 300-second timeout (or the provider's configured timeout when longer) and bounded transport retries. An extraction window that outlives the whole deadline is not repeated at the same size: it is split once into two halves that keep its leading chat context, each run once in turn within the same concurrency slot, and their results form the window's result; a half that still times out marks the window failed; the chat provider's client default stays unchanged for other Bots. A valid empty response means no useful evidence. Exhausted validation marks that window failed while others continue. If every extraction window fails, the task fails explicitly.

## Synthesis

There is no general multi-level merge.

- **Knowledge.** Exact duplicates are merged with their provenance. The local BGE model embeds every point and clusters them globally at cosine 0.78, without partitions by a model-written scope; a cluster above the writing budget is split. Each multi-point cluster gets one topic-writing call: title, scope and points labelled current, historical or uncertain. Every input must be cited and every input date must survive in the points written; a point citing an unknown input, an unsupported date or a promoted uncertain or historical input is dropped alone, and an input only it carried keeps its validated point. A single point becomes its own topic without a call. One classification call then places every topic title in at most 12 categories.
- **Relations.** Notes are grouped by person or group. A subject with several notes gets one combining call; one note is used directly. Code renders one clean memory per subject with its last contact date; its identity follows its content, so a later initialization delivers the updated description.
- **Persona.** Code computes the owner's speaking habits separately for private and group chats: message counts, median length and length distribution, emoji, particle, sentence-ending, mixed-language and burst shares. It samples up to 60 owner messages stratified by chat type, conversation and length, and ranks identity observations after merging near-duplicates. One persona call returns a fixed structure that code renders into five sections: who I am (at most 60 characters), personality (3–5 traits), how I reply (length, tone and wording, addressing people, group versus private, when unsure), up to five examples quoted verbatim from the samples, and fixed rules appended by code. The rendered persona is at most 3,000 characters. Over the limit, the model is corrected once; still over, the persona is marked `PERSONA_TOO_LONG` and is never truncated. Without owner messages the persona is `NO_PERSONA_EVIDENCE`. Knowledge and memories are saved either way.

Synthesis units run with the existing six-request concurrency limit. A failed topic keeps its validated points as separate topics; a failed relation combination keeps its most cited note; a failed classification leaves topics uncategorized and reports `CATEGORIZATION_FAILED`. These failures are counted, shown and retryable. An example quote that does not match its sample is dropped rather than failing the persona; when none remains, one owner sample becomes the example so the five sections stay. A failed persona leaves the employee on the previously saved persona. The completion log records knowledge points, clusters, single-point clusters and the largest cluster.

## Resources

The work knowledge base receives one managed Markdown document per topic named `category｜title`. Its first line repeats the category and title so every chunk retrieves with its subject; sections list current points, the history of changes and open questions, each with its date, then the source count. Source IDs and URLs stay in the reviewed draft and the owner ledger, not in retrieved chunks. Reuse the existing chunker, shared 512-dimension embeddings and bounded bulk upload operation.

Memory input is the clean fact sentence with its date and certainty label. Full references remain in the saved draft under the fact ID. Uncertain personal candidates are not selected for automatic delivery; explicit review retains control over selected facts. Deliver through the existing MemoryManager to the remote memory service's session API under the account's own memory user. Its native extraction, updating and conflict handling remain in use; do not create another memory store. The owner ledger records the memory user its delivered facts belong to; after an account or service change those facts count as undelivered. With no selected fact the memory output is `empty` with a reason code instead of `completed`. Stable message/session identities, completed fact IDs and archive receipts prevent repeated delivery during recovery. Wait for actual archive completion, not merely submission acknowledgement. Disabled memory is not enabled automatically.

## Replies from the Feishu employee

The employee adapter sets the group name on group events and writes a retrieval query extension on each inbound event: the speaker's line first (up to about 400 characters), then the group name and up to two recent rounds of the session from newest to oldest, each of these context lines at most 150 characters and the whole query about 500, so the embedding model reads the current line. A speaker without a name appears as "对方". Recent lines are kept in memory for the latest 500 sessions. Core knowledge-base and memory retrieval use that extension when an event carries one and the request prompt otherwise, so other platforms retrieve exactly as before; the model still sees only the original message. The employee plugin adds the speaker's name and group name to the reply prompt for its own events unless the profile's identifier or group-name switches already add them; other Bots keep their configured prompts. The persona's fixed rules ask for ordinary chat replies that use the attached knowledge and memories naturally.

## Recovery, progress and output ownership

Save indexed extraction and synthesis results as they complete. Keep explicit failed window and unit reasons, successful checkpoints, collection cursors and all original source snapshots. Reuse only matching model/input hashes. The recipe fingerprint includes the prompts, transcript format and window rule; a change invalidates derived results.

Progress reports completed, failed and nullable total counts separately for extraction windows, synthesis calls, knowledge documents and selected memory facts. Unknown totals stay null. The raw source coverage table continues to show fetched source texts; it is never presented as the topic-document total. Memory completion counts delivered facts rather than newly created native memory entries.

A stopped resource cannot remain labelled processing. Settle interrupted outputs after worker draining, on failed-task recovery and during shutdown, retaining durable receipts and committed work. A task that already failed has no background worker merely because a stale prior record said processing.

In the directly approved flow the owner can stop extraction from the progress view: the remaining windows are recorded as unfinished (`ANALYSIS_STOPPED`), synthesis runs on the completed windows, and the result is saved and applied as approved. The stop survives a restart until synthesis completes.

Retry missing extraction windows, including stopped ones, and unsuccessful synthesis units. In the directly approved flow, a retry can regenerate affected managed resources from additional successful evidence; preserve prior native receipts and skip already delivered fact IDs. Ordinary reviewed applications retain their exact frozen prompt, selection and apply choice rather than silently expanding the review.

Use an owner ledger, source-version-specific document IDs and atomic content-fingerprint checks. Topics sharing a category and title are one document. Publish successful new topic documents before retiring replaced managed versions. A failed window must not delete previously valid knowledge that depends on its unprocessed sources. Track the small uncovered-source set rather than repeatedly persisting every successful source ID. Retire an old topic when every one of its sources present in this round was covered and no topic document failed to be written; persona, relation or classification failures do not hold retirement back. After a complete collection and with no failed window, a cited source absent from this round, such as one now outside the window, counts as covered. A collection is complete when every source is marked finished without a failure code or pending retry, has no failed items, and reported no incomplete pagination, incomplete search or invalid source; out-of-window and undated documents are ordinary skips. Otherwise an old topic waits for all its cited sources, so after a collection problem it stays one more round. Manual edits cause a conflict and remain intact; documents uploaded outside this managed ledger remain intact.

Metadata deletion followed by a vector-store failure is not completion. Conditional deletion must reconcile orphan vectors and statistics on retry even when the metadata row is already missing.

## Earlier data

Earlier data is not carried forward. A stored data version runs one cleanup per installation: it deletes every stored task, the source archives, the employee worker's initialization transcripts and the removed local memory runtime directory, and logs only the removed directories. Owner ledgers stay so the next round replaces the same persona and knowledge base in place; their delivered-fact list and application claim are cleared. A later task whose recipe fingerprint differs from the current one is deleted with its archive at startup instead of being adapted. A round whose model is no longer available cannot be retried; the owner starts a new initialization. Starting one discards the same employee's idle ready draft whose model is offline, with its archive; running work, another employee's task and a draft whose model is still enabled keep blocking a new round as before.

## Verification

Use temporary databases, fake accounts and deterministic model/MCP fixtures for automated checks. Verify window bounds, transcript headers and number mapping, owner/peer/automation separation, relation thresholds, global clustering and topic coverage, classification limits, persona structure and length handling, clean memory bodies and relation memories. Exercise public start/approve/retry/cancel/restart boundaries, including one failed window among valid windows, all-failed extraction, interrupted outputs, partial source coverage cleanup, manual edits, source-to-output receipts and the employee profile selection that leaves other Bots unchanged. Verify retrieval uses the request prompt when no extension is set.

Acceptance with the owner's account:

| Item | Standard |
| --- | --- |
| Window | No archived source earlier than the start |
| Persona | At most 3,000 characters; the five sections present; at most 5 verbatim examples; no business detail from the topics |
| Knowledge | Roughly 30–150 topics in at most 12 categories |
| Recall | Of 20 owner questions (10 business, 5 colleagues or projects, 5 preferences), at least 16 have their key point in the top 5 knowledge results or the recalled memory |
| Tone | 20 typical incoming messages scored 1–5 for "sounds like me", average at least 3.5; at most 2 replies with document formatting, "according to the knowledge base", "as an AI" or more than three times the owner's median private reply length |
| Runtime | Analysis within 2 hours; at most 5% failed windows, visible in progress |

Review independently after relevant checks and repair findings before release. Final installer verification uses its interpreter and modules with the exact committed test source, isolated data roots and source/resource attestation. Synthetic performance results are not a real-account initialization SLA. Actual persona quality and complete real-workload runtime require separate observed evidence.
