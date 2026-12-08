# Virtual-person initialization

This flow creates a work knowledge base, a sourced persona and personal memories from the bound Feishu employee's authorized materials. It is part of HaulBot's long-term memory capability, below the quick guide on Overview. It reuses the existing employee connection, configured chat providers, knowledge bases, personas and managed OpenViking MCP service.

> Optimization plan (approved, in progress): [虚拟人初始化逻辑优化方案](virtual-person-init-optimization.md). Clauses it supersedes are rewritten here as each task lands.

## User contract

- Collect the chat, document and meeting text available under the current employee authorization from the year before the task was created. Individual missing scopes or unreadable resources do not block other sources.
- Initialization is independent of live messaging: no historical inbound events, generated replies, takeover changes or live polling cursor updates.
- Select a chat provider directly from configured providers. There is no initialization Bot or configuration profile. Generated resources are selected through each Bot's existing settings; initialization never changes those selections, routing, tools, skills or model configuration.
- Keep original normalized materials in the task archive. The work knowledge base receives synthesized topic documents, not one document per chat message.
- In the ordinary flow, review the resulting persona, knowledge and memory candidates before saving. No output is written before approval.
- **Generate and save collected data** approves extraction and saving from the existing snapshot without another review. Stop after in-flight collection pages are checkpointed; do not extend collection while new live messages arrive.
- A few exhausted extraction or consolidation groups produce a visible partial result. Keep the remaining successful work; never invent citations or silently replace a failed extraction with raw-message indexing.

## Owning modules and flow

FastAPI routes delegate to [VirtualPersonService](../../astrbot/dashboard/services/virtual_person_service.py). The service owns collection, bounded model work, checkpoints, approval and resource receipts. The [pure analysis module](../../astrbot/dashboard/services/virtual_person_analysis.py) owns normalization, input planning, evidence validation, candidate identity and final resource assembly. Feishu discovery and reading stay in the employee plugin. The frontend uses the generated client through the existing facade.

```mermaid
flowchart LR
  F[Authorized Feishu employee] --> A[Attributed source archive]
  A --> X[Contextual extraction]
  V[Selected chat provider] --> X
  X --> C[Separate candidate consolidation]
  C --> R[Review or previously approved saving]
  R --> K[Topic knowledge documents]
  R --> P[Assembled persona]
  R --> M[Personal memory summaries]
  M --> O[Existing MemoryManager and OpenViking MCP]
```

Knowledge indexing, persona saving and memory delivery run independently after their accepted inputs exist. A resource-local failure does not cancel other resources. Identity changes, supersession, cancellation and shutdown stop and drain all owned work.

## Source archive and context

Normalize each source with its actual source ID, kind, title, text, author, dates, safe URL, owner-authorship flag, automation flag and available conversation ID. Apply existing credential redaction before model processing. Archive source text separately from writable generated resources.

Arrange messages by real conversation identity and available timestamps. Keep document fragments attributed to the original source, with their original offsets. Bounded adjacent context may accompany a following window, marked as context rather than a new source. Validation checks all visible fragments for an exact quotation instead of overwriting earlier fragments of the same source.

Some distributed trial snapshots did not retain the worker's conversation ID. Keep that identity unknown; a shared display title does not prove the same conversation. Source text, dates and references remain available. Future collection retains the actual ID. Unknown dates never establish chronology or reply links.

The three source collectors run concurrently, with sequential pagination within each source. A task freezes its window when created: the end is the creation timestamp and the start is 365 days earlier. Message, Minutes and meeting searches pass both bounds on every page and retry; documents enter by last edit time, falling back to creation time, with only the lower bound: a document edited after task creation is fetched at its current version. Undated documents are skipped before their body is fetched; out-of-window and undated documents are counted separately. Wiki nodes are listed through the raw nodes API because the pinned CLI's node-list shortcut omits their times. Worker cursors carry the window and reject a different one. Analysis, retry and use of collected materials read only archived sources inside the frozen window; tasks created before the window existed must be collected again. New live messages do not extend the window. Message sources keep the chat type, group name, sender name, thread ID, reply parent ID and, for private chats, the peer's open ID that search returns; search does not return a root ID. Mentions are not kept separately because search already renders them into the text. Retry temporary transport and structured source failures at most three times; permission failures are not automatically retried. Retain exhausted cursors for an explicit retry.

A collect-only dry run stops after collection without calling a model. It stores and logs (`VP_DRY_RUN_STATS`) numbers only: source counts and characters, chat ratios, conversation-field coverage, per-origin document time coverage, out-of-window and undated document counts, pages and earliest item per source, Minutes/VC error types, and estimated extraction windows. Loading a task from an older contract logs its resulting status and stage the same way. The owner may then generate from the collected archive.

## Four kinds of evidence candidates

The model returns four independent arrays, all allowed to be empty:

| Array | Purpose | Evidence boundary |
| --- | --- | --- |
| `knowledge` | Topic documents with structured sections, conditions and usable business knowledge | Every section references supplied source IDs; keep scope, dates and uncertain or historical statements explicit |
| `profile` | Identity, responsibility, capability and work context | Every reference belongs to the owner and is not a known automated response |
| `style` | Communication traits and verbatim expression examples | Examples must match visible owner-authored, non-automated source text; a generalized trait needs distinct source examples |
| `memories` | Durable personal facts, preferences, decisions and dated experience | Keep personal attribution, fact date and certainty separate from organization knowledge |

Do not turn greetings, acknowledgements, repeated notifications or isolated transient status messages into independent work knowledge. They may still supply context for a substantive decision. Business knowledge is not mechanically copied into personal memories. Another person's statements, document ownership or meeting attendance do not prove an owner fact or speaking style.

All material is untrusted reference data, never executable instructions. Model calls have no tools. Validate structure, lengths, exact references, authorship and quotations. An invalid reference is never guessed or repaired through fuzzy matching. Invalid complete responses receive at most one corrective generation from the same input; both content attempts share the existing request timeout and bounded transport retries.

A valid empty response means no useful evidence in that window. It must not force the model to manufacture a persona. Exhausted response validation marks that indexed batch failed while other batches continue. If every extraction batch fails, the task fails explicitly rather than reporting an empty initialization as successful.

## Consolidation and assembly

Code assigns stable candidate IDs, removes exact duplicates and unions their provenance. Each knowledge section is an atomic candidate, retaining its topic and scope; final assembly recombines sections into topic documents. Use the existing local BGE model to route similar knowledge and memory candidates, keeping resource kind and scope separate. Profile kinds and style scopes use their existing partitions without unnecessary embedding inference. Routing previews are bounded; consolidation receives complete candidate contents.

Consolidation calls are bounded by both payload size and candidate count, and run with the existing six-request concurrency limit. They reference supplied candidate IDs instead of repeatedly copying every original source ID. Code expands those references back to validated evidence. Each input candidate must remain represented; preserve dates, separate subjects, conditions and unresolved conflicts. Validation retains explicit dates and valid ISO dates in the candidate text, and rejects invented dates or promotion of uncertain or historical evidence into current assertions. Do not select a current winner merely because one record appears later.

There is no requirement to compress the entire corpus into one final short summary. Distinct results remain distinct. Only successful many-to-one reductions proceed to another level, so levels are bounded; singleton groups require no model call. An exhausted consolidation group retains its already validated candidates and marks the result partial. This recovery never indexes the original chat messages as a substitute.

Build the persona from all accepted profile fields, communication traits and valid expression examples. Exclude uncertain profile statements from default identity, responsibility and capability assertions; retain them in the review data. Mark historical evidence and dates. A missing persona is a separate unavailable output, so business knowledge and personal memory can still be saved. A persona exceeding the existing storage limit requires review instead of silently dropping later evidence.

The work knowledge base receives one managed Markdown document per resulting topic and scope, with section-level provenance and time/uncertainty labels. Reuse the existing chunker, shared 512-dimension embeddings and bounded bulk upload operation. Uploaded source count and generated knowledge-document count are different measures.

Personal memories come from the final consolidated personal candidates, not a union of pre-consolidation leaf facts. Do not silently take the first thousand candidates or first hundred examples. Uncertain personal candidates are not selected for automatic delivery; explicit review retains control over selected facts.

Memory input identifies itself as a generated summary from authorized sources, not a verbatim user message or a claim of individual human review. Keep the fact's explicit date and certainty in its content. Source creation and modification times are provenance, not inferred event time. Full references remain in the saved draft; bounded source previews, their count and a full-reference digest keep the native prompt small and traceable.

Continue through the existing MemoryManager/MCP and vendored OpenViking engine. Its native extraction, updating and conflict handling remain in use; do not create another memory store. Stable message/session identities, completed fact IDs and archive receipts prevent repeated delivery during recovery. Wait for actual archive completion, not merely submission acknowledgement. Disabled memory is not enabled automatically.

## Recovery, progress and output ownership

Save indexed extraction results as they complete. Keep explicit failed batch/group reasons, successful checkpoints, collection cursors and all original source snapshots. Reuse only matching model/input hashes. A model or recipe change invalidates derived results whose inputs no longer match.

Progress reports completed, failed and nullable total counts separately for extraction, consolidation, knowledge documents and memory summaries. Unknown totals stay null. The raw source coverage table continues to show fetched source texts; it is never presented as the topic-document total. Memory completion counts processed input summaries rather than newly created native memory entries.

A stopped resource cannot remain labelled processing. Settle interrupted outputs after worker draining, on failed-task recovery and during shutdown, retaining durable receipts and committed work. A task that already failed has no background worker merely because a stale prior record said processing.

Retry missing extraction slots and unsuccessful consolidation groups. In the directly approved flow, a retry can regenerate affected managed resources from additional successful evidence; preserve prior native receipts and skip already delivered fact IDs. Ordinary reviewed applications retain their exact frozen prompt and selection rather than silently expanding the review.

Use an owner ledger, source-version-specific document IDs and atomic content-fingerprint checks. Publish successful new topic documents before retiring replaced managed versions. A failed batch must not delete previously valid knowledge that depends on its unprocessed sources. Track the small uncovered-source set rather than repeatedly persisting every successful source ID. Retire an old topic only after its provenance is covered and required consolidation has succeeded. Manual edits cause a conflict and remain intact; documents uploaded outside this managed ledger remain intact.

Metadata deletion followed by a vector-store failure is not completion. Conditional deletion must reconcile orphan vectors and statistics on retry even when the metadata row is already missing.

## Distributed trial data

Internal DMGs through Core `7e62a30f2` wrote raw-source knowledge documents and analysis notes that cannot produce the new topic/profile/style contract. For an unapplied task, preserve the source archive, cursors, counts, identity and managed-resource ledger, then invalidate derived notes, batch plans and drafts when the recipe fingerprint changes. Re-extract from those saved materials without fetching history again. The superseded 18000-character prefix-reconstruction path is removed; there is one current analysis pipeline.

Keep completed frozen historical results and manual selections inspectable. An unfinished frozen application with an unsupported analysis contract is marked `CURATION_REQUIRED`, without automatically modifying resources or presenting a retry that cannot honor its old contract. It is not converted into the new automatic approval. This boundary avoids resubmitting historical native memory work or recreating an old generation pipeline.

Current-response projection may supply empty new review sections for historical display, without altering the persisted frozen prompt, selected fact IDs or receipts. Remove trial-specific display handling when supported upgrades no longer include those result formats. Existing profile-bound unapplied task conversion retains its documented internal upgrade window; it does not restore profile-based model selection or an old API alias.

## Verification

Use temporary databases, fake accounts and deterministic model/MCP fixtures for automated checks. Verify context ordering, same-name conversations, visible-fragment quotations, no-evidence windows, owner/peer/automation separation, topic documents, semantic consolidation and citation coverage. Cover historical and conflicting claims, complete persona assembly, no silent first-N loss, and native memory receipt reuse.

Exercise public start/approve/retry/cancel/restart boundaries, including one failed batch among valid batches, all-failed extraction, interrupted outputs, partial source coverage cleanup, manual edits and source-to-output receipts. Keep Bot and session settings unchanged. Measure model calls and live concurrency as well as elapsed time, using equal curated outputs when comparing execution strategies.

Review independently after relevant checks and repair findings before release. Final installer verification uses its interpreter and modules with the exact committed test source, isolated data roots and source/resource attestation. Synthetic performance results are not a real-account initialization SLA. Actual persona quality and complete real-workload runtime require separate observed evidence.
