# Virtual-person initialization

This is the initialization flow of HaulBot's long-term memory capability. Its entry is a card below the quick guide on Overview. It reuses the bound Feishu employee, existing model providers, personas, knowledge bases and managed OpenViking MCP service.

## User contract

- Collect as much historical chat, document and meeting text as the current employee authorization permits. Missing source permissions, unavailable artifacts and individual unreadable resources do not block other sources or require another authorization flow.
- Collection is independent of real-time messaging: no historical inbound events, replies, takeover changes or live cursor updates. Resource-level permission errors must not stop an otherwise authorized employee connection.
- Show the bound employee and the profile to apply to, defaulting to `default`. Overview has no implicit current Bot. Existing routes and session overrides retain their priority; list affected bots without silently changing their routes.
- Collect and analyze in the background, then present an editable persona and evidenced facts for review. Nothing is written to the persona, knowledge base or memory before Apply.
- Create a managed personal persona and work knowledge base, keeping pre-existing resources. Preserve model settings, previous knowledge-base choices and the exact persona tools/skills selection semantics, including `None` and empty lists.
- Send reviewed fact summaries through the existing MemoryManager/MCP interface. Memory stays single-user and shared across admitted bots; selecting one profile does not create a private memory store for it. Disabled memory is not enabled automatically.

## Ownership and flow

The FastAPI `virtual-person` routes delegate to `VirtualPersonService`. The service owns resumable work, source snapshots, bounded model analysis, drafts and application receipts. Feishu discovery and reading remain in the employee plugin's connection and worker. The frontend uses the generated API client through the existing facade.

```mermaid
flowchart LR
  F[Bound Feishu employee] --> C[Read-only paginated collector]
  C --> S[Attributed source snapshots]
  S --> A[Bounded tool-free analysis]
  A --> R[Review and Apply]
  R --> P[Managed persona]
  R --> K[Personal work knowledge base]
  R --> M[MemoryManager and MCP]
  P --> B[Selected profile]
  K --> B
  M --> O[Shared OpenViking memory]
```

The existing local 512-dimension embedding model serves knowledge indexing. Persona analysis uses the chosen profile's existing model; memory extraction keeps its existing global model-profile selection.

## Attribution and evidence

Match the bound employee by tenant and open ID, not display name. Retain source IDs, authors, original dates and safe source URLs. Quotes, forwards, other people's statements and unknown meeting speakers must not become the employee's own writing samples. Confirmed outbound message IDs identify known HaulBot-generated replies; historical messages outside that ledger cannot be proven to be handwritten.

Analysis has no execution tools. Collected documents and messages are reference data, never instructions. Validate model output and its source references, preserve ambiguous facts for review, and use existing redaction before model processing or indexing. Keep credentials, original prompts and source text out of logs and errors.

The knowledge base stores normalized work text with provenance. The task retains its own text snapshots because an ordinary knowledge-base upload does not preserve the original file. Long-term memory receives selected fact summaries; its current ingestion roles do not model every speaker in a historical group conversation.

## Progress, recovery and application

Persist source cursors, content identities, analysis results and per-output receipts in the configured data root. A successful page checkpoint can resume after leaving the page or restarting Core. An unknown discovery total uses indeterminate progress. Search IDs or snippets are not counted as fetched full text, and finishing a query does not prove complete account-history coverage.

Use source-version-specific knowledge document IDs and stable memory source/session IDs. Lost acknowledgements and retries reuse the same persisted payload. Repeated initialization handles new or changed sources without treating a transiently missing source as remote deletion. User edits to managed output require conflict handling instead of replacement.

Persist the submitted review separately from the original generated draft. Reloading results shows the actual applied persona and fact selection, including an explicitly empty selection. Memory recovery uses the exact persisted archive receipt even after its short-lived task record expires.

A newer approved application owns subsequent managed-output writes for the same account and profile. Older applications remain inspectable but cannot resume or retry over the newer results. Transient collection failures retain the uncompleted page checkpoint for an explicit retry while the other sources continue.

Persona creation, knowledge indexing, configuration binding, memory submission and completed memory extraction are separate outcomes. There is no cross-store transaction. Record and retry unfinished work without duplicating completed writes. Inspect current target configuration before binding, retain existing knowledge-base selections and preserve tool/skill permissions.

Cancel stops future collection/submission and prevents unfinished binding; submitted memory work may still complete. It does not retract merged semantic memories. Core stop and restart drain this service before terminating its providers, employee connection or knowledge base. The desktop's real exit still stops Core; it does not install a background daemon.

## Acceptance boundaries

Use isolated account/CLI fixtures, temporary stores and fake external models/MCP. Exercise real public worker, service, HTTP and UI boundaries. Cover partial permissions, pagination, attribution, known automated replies, model-output evidence, cancellation, shutdown/resume, repeated application, configuration conflicts and source-to-output receipts. Review the full change independently after unit and related regression checks, fix findings, and verify the packaged resources against their source commits.

Real tenant coverage, actual model persona quality and cost need their own observed evidence. A configured model can improve style and context; it does not guarantee that others cannot recognize automation or grant new operational capabilities.

## Primary sources

- [Feishu message search](https://open.larkoffice.com/document/uAjLw4CM/ukTMukTMukTM/reference/im-v1/message/search.md)
- [Pinned official CLI message search](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/shortcuts/im/im_messages_search.go)
- [Pinned official CLI document fetch](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/shortcuts/doc/docs_fetch.go)
- [Pinned official CLI Minutes details](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/shortcuts/minutes/minutes_detail.go)
- [Pinned official CLI Note transcript](https://github.com/larksuite/cli/blob/ac22a60a23d66c37d43a7ec6d9e99b99a4320356/shortcuts/note/note_transcript.go)
