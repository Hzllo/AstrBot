# Virtual-person initialization

This is the initialization flow of HaulBot's long-term memory capability. Its entry is a card below the quick guide on Overview. It reuses the bound Feishu employee, existing model providers, personas, knowledge bases and managed OpenViking MCP service.

## User contract

- Collect as much historical chat, document and meeting text as the current employee authorization permits. Missing source permissions, unavailable artifacts and individual unreadable resources do not block other sources or require another authorization flow.
- Collection is independent of real-time messaging: no historical inbound events, replies, takeover changes or live cursor updates. Resource-level permission errors must not stop an otherwise authorized employee connection.
- Show the bound employee and a single analysis-model selector populated directly from configured chat providers. Initialization has no target Bot or configuration profile. It creates persona, work knowledge base and memory resources; each Bot chooses resources through its existing settings.
- Collect and analyze in the background, then present an editable persona and evidenced facts for review. The normal flow writes nothing to the persona, knowledge base or memory before **Save reviewed resources**.
- **Generate and save collected data** explicitly approves analysis and saving of retrieved materials without another review. It requires saved materials, the same authorized employee and a configured chat model. A different selected model rebuilds analysis checkpoints while retaining collected sources. Frozen saves keep their original model.
- Create a managed personal persona and work knowledge base while retaining existing resources. Never bind the generated resources to a Bot or modify configuration, routing, model or tool/skill selections as part of initialization.
- Send selected, evidenced fact summaries through the existing MemoryManager/MCP interface. Memory stays single-user and shared across admitted bots. Disabled memory is not enabled automatically.

## Ownership and flow

The FastAPI `virtual-person` routes delegate to `VirtualPersonService`. The service owns resumable work, source snapshots, bounded model analysis, drafts and application receipts. Feishu discovery and reading remain in the employee plugin's connection and worker. The frontend uses the generated API client through the existing facade.

```mermaid
flowchart LR
  F[Bound Feishu employee] --> C[Read-only paginated collector]
  C --> S[Attributed source snapshots]
  V[Selected chat provider] --> A[Bounded tool-free analysis]
  S --> A
  A --> R[Review and save or explicitly save directly]
  R --> P[Managed persona]
  R --> K[Personal work knowledge base]
  R --> M[MemoryManager and MCP]
  P -. Manually select .-> B[Each Bot's existing configuration]
  K -. Manually select .-> B
  M --> O[Shared OpenViking memory]
```

The existing local 512-dimension embedding model serves knowledge indexing. Persona analysis uses the explicitly selected chat provider; later memory extraction keeps its existing global model selection.

## Attribution and evidence

Match the bound employee by tenant and open ID, not display name. Retain source IDs, authors, original dates and safe source URLs. Quotes, forwards, other people's statements and unknown meeting speakers must not become the employee's own writing samples. Confirmed outbound message IDs identify known HaulBot-generated replies; historical messages outside that ledger cannot be proven to be handwritten.

Analysis has no execution tools. Collected documents and messages are reference data, never instructions. Validate model output and its source references, preserve ambiguous facts for review, and use existing redaction before model processing or indexing. Keep credentials, original prompts and source text out of logs and errors.

Both batch analysis and summary merging accept a single complete JSON object with a nonblank persona summary, optionally enclosed in one JSON Markdown fence. Invalid JSON, structure, length or fact references trigger at most one corrective generation from the same input within the existing 120-second budget; the rejected output is not sent back to the model. Transport failures, timeouts and cancellation do not trigger this content retry. Log only the task, phase, attempt, fixed rejection category and output length. Exhausted validation remains a failure, retaining collected sources and successful analysis/merge checkpoints for explicit retry.

The knowledge base stores normalized work text with provenance. The task retains its own text snapshots because an ordinary knowledge-base upload does not preserve the original file. Long-term memory receives selected fact summaries; its current ingestion roles do not model every speaker in a historical group conversation.

## Progress, recovery and application

Persist source cursors, content identities, analysis results and per-output receipts in the configured data root. A successful page checkpoint can resume after leaving the page or restarting Core. An unknown discovery total uses indeterminate progress. Search IDs or snippets are not counted as fetched full text, and finishing a query does not prove complete account-history coverage.

Historical message search uses the task's fixed `created_at` timestamp as `end_time` on every page and retry. The worker passes this cutoff through the pinned CLI's `--end` option; new messages do not extend the task's search window. Existing source snapshots remain intact.

Status exposes `providers: [{id, name, model}]`; tasks expose `provider_id` rather than a configuration profile. Starting a task and `POST /api/v1/virtual-person/tasks/{task_id}/use-collected` both require `{provider_id}`. Review saving keeps the draft's provider and accepts only the reviewed prompt, fact IDs and revision. A model selection different from the draft's provider prevents manual saving; select the original provider to review that draft, or explicitly regenerate and save collected data with the new model.

The use-collected endpoint persists approval as `use_collected`. Its `can_use_collected` flag allows tasks with saved materials and no frozen save, including cancelled, paused and failed tasks. An in-flight collection page finishes snapshots, counters and its cursor checkpoint before collection stops; the worker starts no further pages. Analysis, restart recovery and automatic saving retain approval, including a saved `ready` checkpoint. Repeated requests for the approved provider do not repeat completed outputs; attempts to change a frozen provider fail. Cancelling keeps saved materials. Retry uses the task's provider and resumes only analysis or unfinished writes in this mode; ordinary Retry still resumes unfinished collection. Source failures and untouched cursors remain visible, and early saving is marked partial when collection is unfinished.

Previously distributed internal trial builds retained profile-bound collection tasks with no frozen `_application` and no output writes. The internal-trial upgrade window converts only these verified unapplied records: remove `profile_id` and `_base_persona`, set `provider_id` to null and require explicit model selection. Keep task IDs, source snapshots, cursors and counts. Retire this conversion when supported upgrades no longer include that task format. There is no old-profile API alias or automatic configuration binding in the final implementation.

Use source-version-specific knowledge document IDs and stable memory source/session IDs. Lost acknowledgements and retries reuse the same persisted payload. Repeated initialization handles new or changed sources without treating a transiently missing source as remote deletion. User edits to managed output require conflict handling instead of replacement.

Persist the submitted review separately from the original generated draft. Reloading results shows the actual applied persona and fact selection, including an explicitly empty selection. Memory recovery uses the exact persisted archive receipt even after its short-lived task record expires.

A newer approved save owns subsequent managed-output writes for the same employee identity. Older results remain inspectable but cannot resume over newer resources. Transient collection failures retain the uncompleted page checkpoint for an explicit retry while other sources continue.

Persona creation, knowledge indexing, memory submission and completed memory extraction are separate outcomes. There is no cross-store transaction. Record and retry unfinished work without duplicating completed writes. Resource conflict checks preserve manual edits. Bot and session configurations remain outside this saving flow.

Cancel stops future collection/submission; submitted memory work may still complete. It does not retract merged semantic memories. Core stop and restart drain this service before terminating its providers, employee connection or knowledge base. The desktop's real exit still stops Core; it does not install a background daemon.

## Acceptance boundaries

Use isolated account/CLI fixtures, temporary stores and fake external models/MCP. Exercise real public worker, service, HTTP and UI boundaries. Cover partial permissions, pagination, attribution, known automated replies, model-output evidence, cancellation, shutdown/resume, model selection and changes, repeated saves, resource conflicts and source-to-output receipts. Assert that Bot and session configurations remain unchanged. Review independently after unit and related regression checks, fix findings, and verify packaged resources against their source commits.

Real tenant coverage, actual model persona quality and cost need their own observed evidence. A configured model can improve style and context; it does not guarantee that others cannot recognize automation or grant new operational capabilities.

## Primary sources

- [Feishu message search](https://open.larkoffice.com/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/search.md)
- [Pinned official CLI message search](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/shortcuts/im/im_messages_search.go)
- [Pinned official CLI document fetch](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/shortcuts/doc/docs_fetch.go)
- [Pinned official CLI Minutes details](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/shortcuts/minutes/minutes_detail.go)
- [Pinned official CLI Note transcript](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/shortcuts/note/note_transcript.go)
