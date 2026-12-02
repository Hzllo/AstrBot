# Bundled official knowledge base

Core ships read-only business documents in
[`astrbot/core/knowledge_base/official_documents/`](../astrbot/core/knowledge_base/official_documents/).
Keep their relative paths and original bytes. Exclude `.DS_Store`; do not turn document
content into development or runtime instructions. New bundles may replace files or add nested
directories and formats supported by the existing document parsers.

After Core finishes its startup hooks, the owned background task creates or reuses
`官方知识库`. It requires `haulbot_local_embedding` and uses the existing
`KBHelper.upload_document` parser, chunker, vector store and index with chunk size 512,
overlap 50, batch size 32 and three embedding tasks. A missing local model leaves the
application running and the import retryable. It needs no chat model or remote LLM.

The task never changes chat retrieval settings or another library's model bindings. A
same-name library using another embedding provider blocks synchronization and produces an
explicit binding-conflict log. Unregistered manual documents are preserved even when their
names match a bundled file; the importer cannot prove original bytes from a manual index.

Source receipts use the existing preference store, scoped to the knowledge-base ID. Each
relative path records its content SHA-256 and managed document ID. The importer records
pending intent before upload and derives a stable document ID from library, path and hash.
After an interrupted acknowledgement or a post-commit metadata failure, it finalizes that
existing document instead of generating duplicate vectors. Failed work remains retryable.

New content must be committed before the previous managed ID is deleted. A later bundle's
removed paths delete only their registered IDs and pending managed replacements. Other
manual documents are preserved. A missing source directory is an error, not an instruction
to clear the library. Once a startup sync succeeds, its task ends; it retries failed work
every minute. Shutdown drains the current import before providers and KB storage close.

Knowledge-base writes share one lock across helper replacement. Upload, deletion, metadata
finalization and clearing cannot overwrite an index loaded by another writer. Retired helpers
reject new writes. This changes resource ownership, without changing manual upload results.

Desktop records `officialKnowledgeBase = {name, path, files: [{path, sha256}]}` in its
runtime manifest. The top-level path is
`app/astrbot/core/knowledge_base/official_documents`; each file path is relative to that
directory. Core also works from source using the module's adjacent document directory.

Run focused behavior and affected lifecycle/storage regressions using the repository test
environment. Tests use temporary databases, actual parsers and FAISS, and a fixture embedding
provider; they must not write to a user's installed application or data directory.

```sh
uv run pytest tests/unit/test_official_knowledge_base.py tests/unit/test_kb_manager_resilience.py tests/unit/test_kb_upload_atomicity.py tests/unit/test_kb_document_cleanup.py tests/unit/test_core_lifecycle.py tests/test_local_embedding.py
```
